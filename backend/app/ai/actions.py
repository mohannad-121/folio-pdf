"""Natural-language PDF actions: plan with Claude tool use, confirm, then execute in-process.

The planner offers Claude a fixed whitelist of intents (edit/find/restyle text, compress, organize
pages, convert, headers and footers, watermarks, page numbers, bookmarks, flatten, OCR, redact PII or
redact what the user describes, protect, highlight, share). Each intent maps to an AM PDF Editor tool endpoint that must
be present in the live OpenAPI catalog (:func:`app.tools.actions.build_catalog`), so a server without
that tool never offers it. Tools are declared ``strict: true`` with ``tool_choice: auto``; the model's
calls come back as a *proposal* only. ``execute`` re-validates every step against the whitelist and
runs it through the Action Wizard runner (in-process ASGI calls with the caller's identity and
headers), so plan gating, quotas and batch rules apply exactly as if the user called each tool.

Several documents: the planner gets a short digest of each, intents that depend on one document's
content (highlight, restyle, reorder) are not offered, and every step runs once per document
(``input_mode`` ``each``).

``redact_requested`` is a two-stage step: the plan carries the user's description; the client runs
``/api/ai/redact-suggest`` for it, the user confirms the found spans, and the step is executed as
``/api/security/redact`` with those ``regions``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pymupdf

from .. import pdfutil
from ..config import settings
from ..storage import store

PAGES_DESC = 'Pages to apply to: "all", or one-based numbers and ranges like "1-3,5".'


@dataclass
class Intent:
    name: str
    endpoint: str | None  # None: a suggestion handled by the frontend
    description: str
    properties: dict[str, Any]
    compile: Callable[[dict[str, Any], str], tuple[str | None, dict[str, Any], list[str]]]
    label: str
    # depends on one document's content (rectangles, page order): not offered for several documents
    per_file: bool = False
    # plan-step kind for a step with no endpoint: "suggestion" (client action) or "redact_request"
    kind: str = "tool"


def _pages(v: Any) -> str:
    s = str(v or "all").strip() or "all"
    return s if re.fullmatch(r"all|[0-9,\-\s]+|last", s) else "all"


def _bool(v: Any) -> bool:
    return bool(v) and str(v).lower() not in ("false", "0", "no")


def _c_replace(a: dict[str, Any], _fid: str):
    find = str(a.get("find") or "")
    if not find:
        raise ValueError("Nothing to find")
    return (
        "/api/textops/replace",
        {
            "find": find[:500],
            "replace": str(a.get("replace") or "")[:2000],
            "case_sensitive": _bool(a.get("case_sensitive")),
            "whole_word": _bool(a.get("whole_word")),
            "pages": _pages(a.get("pages")),
        },
        [],
    )


def _c_find(a: dict[str, Any], _fid: str):
    find = str(a.get("find") or "")
    if not find:
        raise ValueError("Nothing to find")
    return (
        "/api/textops/find",
        {"find": find[:500], "pages": _pages(a.get("pages")), "case_sensitive": _bool(a.get("case_sensitive"))},
        [],
    )


def _c_compress(a: dict[str, Any], _fid: str):
    level = a.get("level") if a.get("level") in ("low", "medium", "high", "extreme") else "medium"
    return "/api/optimize/compress", {"level": level}, []


def _c_rotate(a: dict[str, Any], _fid: str):
    angle = int(a.get("angle") or 90)
    angle = angle if angle in (90, 180, 270) else 90
    return "/api/organize/rotate", {"angle": angle, "pages": _pages(a.get("pages"))}, []


def _c_delete(a: dict[str, Any], _fid: str):
    return "/api/organize/delete", {"pages": _pages(a.get("pages"))}, []


def _c_extract(a: dict[str, Any], _fid: str):
    return "/api/organize/extract", {"pages": _pages(a.get("pages"))}, []


def _c_reorder(a: dict[str, Any], fid: str):
    order = [int(x) for x in (a.get("order") or []) if isinstance(x, (int, float)) and int(x) >= 1]
    if not order:
        raise ValueError("No page order given")
    n = _page_count(fid)
    order = list(dict.fromkeys(p for p in order if not n or p <= n))
    if not order:
        raise ValueError("The page order refers to pages that do not exist")
    return "/api/organize/reorder", {"pages": [{"source_page": p} for p in order]}, []


def _c_crop(a: dict[str, Any], _fid: str):
    vals = {k: max(0.0, float(a.get(k) or 0)) for k in ("top", "right", "bottom", "left")}
    return "/api/edit/crop", {**vals, "auto": _bool(a.get("auto")), "pages": _pages(a.get("pages"))}, []


CONVERT = {
    "docx": "/api/convert/pdf-to-docx",
    "xlsx": "/api/convert/pdf-to-xlsx",
    "pptx": "/api/convert/pdf-to-pptx",
    "images": "/api/convert/pdf-to-images",
    "html": "/api/convert/pdf-to-html",
    "text": "/api/convert/pdf-to-text",
    "markdown": "/api/convert/pdf-to-markdown",
    "pdfa": "/api/convert/pdf-to-pdfa",
}


def _c_convert(a: dict[str, Any], _fid: str):
    fmt = str(a.get("format") or "")
    if fmt not in CONVERT:
        raise ValueError(f"Unsupported format {fmt!r}")
    return CONVERT[fmt], {}, []


def _c_redact(a: dict[str, Any], _fid: str):
    terms = [str(t)[:200] for t in (a.get("terms") or []) if str(t).strip()][:50]
    opts = {k: _bool(a.get(k)) for k in ("emails", "phones", "ssn", "credit_cards", "iban")}
    if not terms and not any(opts.values()):
        raise ValueError("Nothing to redact")
    return "/api/security/redact", {**opts, "terms": terms or None, "pages": _pages(a.get("pages"))}, []


def _c_protect(a: dict[str, Any], _fid: str):
    pw = str(a.get("password") or "")
    warnings = []
    if not pw:
        warnings.append("Set a password before running this step.")
    return (
        "/api/security/protect",
        {
            "user_password": pw or None,
            "allow_print": _bool(a.get("allow_print", True)),
            "allow_copy": _bool(a.get("allow_copy", True)),
        },
        warnings,
    )


def _c_highlight(a: dict[str, Any], fid: str):
    text = str(a.get("text") or "").strip()
    if not text:
        raise ValueError("Nothing to highlight")
    color = str(a.get("color") or "#ffff00")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = "#ffff00"
    ops: list[dict[str, Any]] = []
    try:
        doc = pymupdf.open(store.path(fid))
    except Exception:  # noqa: BLE001
        raise ValueError("Could not read the document") from None
    try:
        wanted = _page_set(_pages(a.get("pages")), doc.page_count)
        for i, page in enumerate(doc):
            if i + 1 not in wanted:
                continue
            hits = page.search_for(text)
            if hits:
                ops.append(
                    {
                        "type": "highlight",
                        "page": i + 1,
                        "color": color,
                        "rects": [[r.x0, r.y0, r.x1, r.y1] for r in hits[:200]],
                    }
                )
    finally:
        doc.close()
    warnings = [] if ops else [f'"{text}" was not found in the document.']
    return "/api/edit/apply", {"ops": ops}, warnings


def _color(v: Any, default: str | None = None) -> str | None:
    c = str(v or "").strip()
    return c if re.fullmatch(r"#[0-9a-fA-F]{6}", c) else default


def _num(v: Any, lo: float, hi: float, default: float | None) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _c_style(a: dict[str, Any], fid: str):
    text = str(a.get("text") or "").strip()
    if not text:
        raise ValueError("No text to restyle")
    color = _color(a.get("color"))
    size = _num(a.get("font_size"), 4, 96, None) if a.get("font_size") else None
    style = {
        "bold": True if _bool(a.get("bold")) else None,
        "italic": True if _bool(a.get("italic")) else None,
        "underline": _bool(a.get("underline")),
    }
    if color is None and size is None and not any(style.values()):
        raise ValueError("No style change was given")
    ops: list[dict[str, Any]] = []
    try:
        doc = pymupdf.open(store.path(fid))
    except Exception:  # noqa: BLE001
        raise ValueError("Could not read the document") from None
    try:
        wanted = _page_set(_pages(a.get("pages")), doc.page_count)
        for i, page in enumerate(doc):
            if i + 1 not in wanted:
                continue
            for r in page.search_for(text)[:200]:
                found = re.sub(r"\s+", " ", page.get_textbox(r)).strip() or text
                # get_textbox may return a neighbouring glyph; keep it only when it matches the query
                if found.lower() != text.lower():
                    found = text
                op: dict[str, Any] = {
                    "type": "replace_text",
                    "page": i + 1,
                    "rect": [r.x0, r.y0, r.x1, r.y1],
                    "text": found,
                }
                if color:
                    op["color"] = color
                if size:
                    op["font_size"] = size
                op.update({k: v for k, v in style.items() if v})
                ops.append(op)
            if len(ops) >= 500:
                break
    finally:
        doc.close()
    if not ops:
        raise ValueError(f'"{text}" was not found in the document')
    return "/api/edit/apply", {"ops": ops}, []


def _placeholders(text: str) -> str:
    """Accept the common spellings of the page-count placeholder ({N}, {pages}) as AM PDF Editor's {total}."""
    return text.replace("{N}", "{total}").replace("{pages}", "{total}")


def _c_header_footer(a: dict[str, Any], _fid: str):
    slots = ("header_left", "header_center", "header_right", "footer_left", "footer_center", "footer_right")
    opts: dict[str, Any] = {k: _placeholders(str(a.get(k))[:300]) for k in slots if str(a.get(k) or "").strip()}
    if not opts:
        raise ValueError("No header or footer text was given")
    size = _num(a.get("font_size"), 5, 48, None)
    if size:
        opts["font_size"] = size
    color = _color(a.get("color"))
    if color:
        opts["color"] = color
    opts["pages"] = _pages(a.get("pages"))
    return "/api/edit/header-footer", opts, []


def _c_watermark(a: dict[str, Any], _fid: str):
    text = str(a.get("text") or "").strip()
    if not text:
        raise ValueError("No watermark text was given")
    position = a.get("position") if a.get("position") in ("center", "tile", "top", "bottom") else "center"
    return (
        "/api/edit/watermark",
        {
            "text": text[:200],
            "opacity": _num(a.get("opacity"), 0.05, 1, 0.3),
            "rotation": _num(a.get("rotation"), -360, 360, 45),
            "font_size": _num(a.get("font_size"), 6, 300, 60),
            "color": _color(a.get("color"), "#ff0000"),
            "position": position,
            "pages": _pages(a.get("pages")),
        },
        [],
    )


_NUMBER_POSITIONS = {f"{v}-{h}" for v in ("top", "bottom") for h in ("left", "center", "right")}


def _c_page_numbers(a: dict[str, Any], _fid: str):
    pos = str(a.get("position") or "bottom-center")
    fmt = _placeholders(str(a.get("format") or "{n}")[:60])
    if "{n}" not in fmt:
        fmt = "{n}"
    try:
        start = max(0, min(100000, int(a.get("start") or 1)))
    except (TypeError, ValueError):
        start = 1
    return (
        "/api/edit/page-numbers",
        {
            "position": pos if pos in _NUMBER_POSITIONS else "bottom-center",
            "format": fmt,
            "start": start,
            "pages": _pages(a.get("pages")),
        },
        [],
    )


def _c_bookmarks(a: dict[str, Any], fid: str):
    n = _page_count(fid)
    items = []
    for it in a.get("items") or []:
        if not isinstance(it, dict) or not str(it.get("title") or "").strip():
            continue
        try:
            page = int(it.get("page") or 1)
            level = int(it.get("level") or 1)
        except (TypeError, ValueError):
            continue
        if n and not 1 <= page <= n:
            continue
        items.append({"title": str(it["title"]).strip()[:200], "page": max(1, page), "level": max(1, min(6, level))})
    if items:
        # a valid outline starts at level 1 and never skips a level
        prev = 0
        for it in items:
            it["level"] = min(it["level"], prev + 1)
            prev = it["level"]
        return "/api/edit/bookmarks", {"outline": items[:500]}, []
    return "/api/edit/bookmarks", {"auto": True}, ["No bookmarks were listed; they will be created from the headings."]


def _c_flatten(_a: dict[str, Any], _fid: str):
    return "/api/optimize/flatten", {}, []


def _c_ocr(a: dict[str, Any], _fid: str):
    if not pdfutil.find_binary(settings.tesseract_bin, "tesseract"):
        raise ValueError("Tesseract not installed: OCR is not available on this server")
    lang = str(a.get("language") or "").strip()
    opts: dict[str, Any] = {"deskew": True, "rotate": True}
    if re.fullmatch(r"[a-z]{3}(_[a-z]+)?(\+[a-z]{3}(_[a-z]+)?)*", lang):
        opts["language"] = lang
    return "/api/ocr/pdf", opts, []


def _c_redact_requested(a: dict[str, Any], _fid: str):
    what = str(a.get("description") or "").strip()
    if not what:
        raise ValueError("Describe what should be redacted")
    return None, {"instruction": what[:2000]}, ["Review the spans found for this description before redacting."]


def _c_share(a: dict[str, Any], _fid: str):
    return None, {"action": "open-share-dialog", "message": str(a.get("message") or "")[:500]}, []


def _page_count(fid: str) -> int:
    try:
        with pymupdf.open(store.path(fid)) as d:
            return d.page_count
    except Exception:  # noqa: BLE001
        return 0


def _page_set(spec: str, n: int) -> set[int]:
    if spec in ("all", ""):
        return set(range(1, n + 1))
    if spec == "last":
        return {n}
    out: set[int] = set()
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            try:
                lo, hi = int(a or 1), int(b or n)
            except ValueError:
                continue
            out.update(range(max(1, lo), min(n, hi) + 1))
        else:
            try:
                p = int(part)
            except ValueError:
                continue
            if 1 <= p <= n:
                out.add(p)
    return out


_S = {"type": "string"}
_B = {"type": "boolean"}
_PAGES = {"type": "string", "description": PAGES_DESC}

INTENTS: list[Intent] = [
    Intent(
        "replace_text",
        "/api/textops/replace",
        "Find text in the PDF and replace it (edits the page text).",
        {"find": _S, "replace": _S, "case_sensitive": _B, "whole_word": _B, "pages": _PAGES},
        _c_replace,
        "Edit text",
    ),
    Intent(
        "find_text",
        "/api/textops/find",
        "Find every occurrence of a word or phrase and report where it is.",
        {"find": _S, "case_sensitive": _B, "pages": _PAGES},
        _c_find,
        "Find text",
    ),
    Intent(
        "compress",
        "/api/optimize/compress",
        "Reduce the file size. level: low (lossless) to extreme.",
        {"level": {"type": "string", "enum": ["low", "medium", "high", "extreme"]}},
        _c_compress,
        "Compress",
    ),
    Intent(
        "rotate_pages",
        "/api/organize/rotate",
        "Rotate pages clockwise by 90, 180 or 270 degrees.",
        {"angle": {"type": "integer", "enum": [90, 180, 270]}, "pages": _PAGES},
        _c_rotate,
        "Rotate pages",
    ),
    Intent(
        "delete_pages",
        "/api/organize/delete",
        "Delete pages from the document.",
        {"pages": _PAGES},
        _c_delete,
        "Delete pages",
    ),
    Intent(
        "extract_pages",
        "/api/organize/extract",
        "Keep only the given pages, as a new PDF.",
        {"pages": _PAGES},
        _c_extract,
        "Extract pages",
    ),
    Intent(
        "reorder_pages",
        "/api/organize/reorder",
        "Reorder pages. order lists the original one-based page numbers in their new order; pages left out are "
        "removed.",
        {"order": {"type": "array", "items": {"type": "integer"}}},
        _c_reorder,
        "Reorder pages",
        per_file=True,
    ),
    Intent(
        "crop_pages",
        "/api/edit/crop",
        "Crop page margins (points; 72 points = 1 inch), or auto-crop to the content with auto=true.",
        {
            "top": {"type": "number"},
            "right": {"type": "number"},
            "bottom": {"type": "number"},
            "left": {"type": "number"},
            "auto": _B,
            "pages": _PAGES,
        },
        _c_crop,
        "Crop pages",
    ),
    Intent(
        "convert",
        "/api/convert/pdf-to-docx",
        "Convert the PDF to another format.",
        {"format": {"type": "string", "enum": sorted(CONVERT)}},
        _c_convert,
        "Convert",
    ),
    Intent(
        "redact_pii",
        "/api/security/redact",
        "Permanently redact personal data: e-mail addresses, phone numbers, US SSNs, credit card numbers, IBANs "
        "and/or specific terms.",
        {
            "emails": _B,
            "phones": _B,
            "ssn": _B,
            "credit_cards": _B,
            "iban": _B,
            "terms": {"type": "array", "items": _S},
            "pages": _PAGES,
        },
        _c_redact,
        "Redact",
    ),
    Intent(
        "protect",
        "/api/security/protect",
        "Password-protect the PDF (AES-256). Use the password the user gave; leave it empty if none was given.",
        {"password": _S, "allow_print": _B, "allow_copy": _B},
        _c_protect,
        "Password-protect",
    ),
    Intent(
        "highlight_text",
        "/api/edit/apply",
        "Highlight every occurrence of a phrase. color is #rrggbb.",
        {"text": _S, "color": _S, "pages": _PAGES},
        _c_highlight,
        "Highlight",
        per_file=True,
    ),
    Intent(
        "set_text_style",
        "/api/edit/apply",
        "Change how a phrase looks wherever it appears: colour (#rrggbb), bold, italic, underline and/or font size "
        "in points. Leave a field empty (or false) to keep it.",
        {
            "text": _S,
            "color": _S,
            "bold": _B,
            "italic": _B,
            "underline": _B,
            "font_size": {"type": "number"},
            "pages": _PAGES,
        },
        _c_style,
        "Restyle text",
        per_file=True,
    ),
    Intent(
        "header_footer",
        "/api/edit/header-footer",
        "Add header and/or footer text. Placeholders: {n} page number, {total} page count, {date}. Leave unused slots "
        "empty.",
        {
            "header_left": _S,
            "header_center": _S,
            "header_right": _S,
            "footer_left": _S,
            "footer_center": _S,
            "footer_right": _S,
            "font_size": {"type": "number"},
            "color": _S,
            "pages": _PAGES,
        },
        _c_header_footer,
        "Header & footer",
    ),
    Intent(
        "watermark",
        "/api/edit/watermark",
        "Stamp a text watermark on pages. opacity 0-1, rotation in degrees, color #rrggbb.",
        {
            "text": _S,
            "opacity": {"type": "number"},
            "rotation": {"type": "number"},
            "font_size": {"type": "number"},
            "color": _S,
            "position": {"type": "string", "enum": ["center", "tile", "top", "bottom"]},
            "pages": _PAGES,
        },
        _c_watermark,
        "Watermark",
    ),
    Intent(
        "page_numbers",
        "/api/edit/page-numbers",
        'Number the pages. format uses {n} for the number and {total} for the page count, e.g. "Page {n} of {total}".',
        {
            "position": {"type": "string", "enum": sorted(_NUMBER_POSITIONS)},
            "format": _S,
            "start": {"type": "integer"},
            "pages": _PAGES,
        },
        _c_page_numbers,
        "Page numbers",
    ),
    Intent(
        "add_bookmarks",
        "/api/edit/bookmarks",
        "Create bookmarks (the document outline). List them with one-based pages and levels (1 = top); pass an "
        "empty list to generate them from the document's headings.",
        {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"title": _S, "page": {"type": "integer"}, "level": {"type": "integer"}},
                    "required": ["title", "page", "level"],
                    "additionalProperties": False,
                },
            }
        },
        _c_bookmarks,
        "Bookmarks",
    ),
    Intent(
        "flatten",
        "/api/optimize/flatten",
        "Flatten annotations and form fields into the page content so they can no longer be edited.",
        {},
        _c_flatten,
        "Flatten",
    ),
    Intent(
        "ocr",
        "/api/ocr/pdf",
        "Make scanned pages searchable with OCR. language: Tesseract codes such as eng, deu or eng+fra.",
        {"language": _S},
        _c_ocr,
        "OCR",
    ),
    Intent(
        "redact_requested",
        "/api/security/redact",
        "Redact content the user describes in words (names of people, an address, a project, amounts ...) rather "
        "than a fixed pattern. description restates what to remove; the user reviews the found spans first.",
        {"description": _S},
        _c_redact_requested,
        "Redact (review first)",
        per_file=True,
        kind="redact_request",
    ),
    Intent(
        "share_document",
        None,
        "Open the share dialog so the user can share the document with others.",
        {"message": _S},
        _c_share,
        "Share",
        kind="suggestion",
    ),
]
BY_NAME = {i.name: i for i in INTENTS}
ALLOWED_ENDPOINTS = {i.endpoint for i in INTENTS if i.endpoint} | set(CONVERT.values())


def available_intents(catalog: dict[str, Any], multi: bool = False) -> list[Intent]:
    out = []
    for i in INTENTS:
        if multi and i.per_file:
            continue
        if (
            i.endpoint is None
            or i.endpoint in catalog
            or (i.name == "convert" and any(e in catalog for e in CONVERT.values()))
        ):
            out.append(i)
    return out


def tool_defs(intents: list[Intent], catalog: dict[str, Any]) -> list[dict[str, Any]]:
    tools = []
    for i in intents:
        desc = i.description
        entry = catalog.get(i.endpoint or "") or {}
        if entry.get("summary"):
            desc += f" (AM PDF Editor tool: {entry['summary']})"
        tools.append(
            {
                "name": i.name,
                "description": desc,
                "input_schema": {
                    "type": "object",
                    "properties": {
                        **i.properties,
                        "explanation": {
                            "type": "string",
                            "description": "One sentence telling the user what this step does.",
                        },
                    },
                    "required": [*i.properties, "explanation"],
                    "additionalProperties": False,
                },
            }
        )
    return sorted(tools, key=lambda t: t["name"])


def document_digest(fid: str, max_pages: int = 60, chars: int = 240) -> str:
    try:
        doc = pymupdf.open(store.path(fid))
    except Exception:  # noqa: BLE001
        return ""
    try:
        lines = [f"The document has {doc.page_count} pages."]
        for i, page in enumerate(doc):
            if i >= max_pages:
                lines.append(f"... ({doc.page_count - max_pages} more pages)")
                break
            t = re.sub(r"\s+", " ", page.get_text("text")).strip()
            w, h = page.rect.width, page.rect.height
            lines.append(
                f"Page {i + 1} ({'landscape' if w > h else 'portrait'}, rotation {page.rotation}): "
                f"{t[:chars] or '[no text]'}"
            )
        return "\n".join(lines)
    finally:
        doc.close()


def documents_digest(fids: list[str]) -> str:
    """Digest of one document, or a shorter digest of each of several (``<document index=...>``)."""
    if len(fids) == 1:
        return f"<document>\n{document_digest(fids[0])}\n</document>"
    per = max(3, 60 // len(fids))
    parts = []
    for n, fid in enumerate(fids, 1):
        try:
            name = store.get(fid).name
        except Exception:  # noqa: BLE001
            name = f"document {n}"
        safe = re.sub(r'["<>]', "", name)[:120]
        parts.append(
            f'<document index="{n}" name="{safe}">\n{document_digest(fid, max_pages=per, chars=160)}\n</document>'
        )
    return (
        f"The request applies to each of these {len(fids)} documents; every step runs once per document.\n\n"
        + "\n\n".join(parts)
    )


def compile_calls(
    calls: list[Any], fid: str, catalog: dict[str, Any], multi: bool = False
) -> tuple[list[dict[str, Any]], list[str]]:
    """Turn the model's tool calls into plan steps (only whitelisted, available intents)."""
    allowed = {i.name for i in available_intents(catalog, multi)}
    steps: list[dict[str, Any]] = []
    warnings: list[str] = []
    for n, call in enumerate(calls[:12]):
        intent = BY_NAME.get(call.name)
        if intent is None or call.name not in allowed:
            warnings.append(f"Ignored an unsupported step ({call.name}).")
            continue
        args = call.input if isinstance(call.input, dict) else {}
        try:
            endpoint, options, w = intent.compile(args, fid)
        except (ValueError, TypeError) as e:
            warnings.append(f"Skipped '{intent.label}': {e}")
            continue
        if endpoint is not None and (endpoint not in ALLOWED_ENDPOINTS or endpoint not in catalog):
            warnings.append(f"Skipped '{intent.label}': not available on this server.")
            continue
        steps.append(
            {
                "id": n + 1,
                "intent": intent.name,
                "label": intent.label,
                "kind": "tool" if endpoint else (intent.kind if intent.kind != "tool" else "suggestion"),
                "endpoint": endpoint,
                "input_mode": "each",
                "options": options,
                "explanation": str(args.get("explanation") or intent.description)[:500],
                "warnings": w,
                "tier": (catalog.get(endpoint or intent.endpoint or "") or {}).get("tier"),
            }
        )
    return steps, warnings
