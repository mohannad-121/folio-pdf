"""Legal tools: Bates numbering across document sets, Bates stamp removal and Bates search.

Bates stamps are written as real page text, so they are searchable and selectable in any viewer.
Every stamp is drawn into its *own* page content stream, and that stream's dictionary is tagged
with a private ``/FolioBates (<record id>)`` key. Removal simply drops the tagged streams from the
page's ``/Contents`` array: nothing else on the page is touched, it works after pages were
inserted or reordered, and text that already sat underneath the stamp survives.

AM PDF Editor also records what it stamped in two custom keys of the document information dictionary:

* ``FolioBates``     - ``"<prefix>|<first>|<last>"`` of the most recent stamp (human readable)
* ``FolioBatesSpec`` - a JSON list with one record per stamp run: style, position, margin, font
  size, pages, number range, date/extra text and the label exactly as text extraction returns it

When the tagged streams are gone (another tool merged the page contents), removal falls back to
finding the recorded label in the extracted text of the header/footer band and deleting just those
glyphs with redactions applied in text-only mode (``PDF_REDACT_IMAGE_NONE``/``LINE_ART_NONE``).
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import re._constants as _sre_c
import re._parser as _sre_p
import time
import unicodedata
import uuid
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

import pymupdf
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..pdfutil import file_out, open_pdf, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import store
from .edit import (
    UNICODE_TTF_CANDIDATES,
    find_font_file,
    font_for,
    from_page_space,
    hex_to_rgb,
    text_rotation,
    to_alpha,
    to_page_space,
)

router = APIRouter(prefix="/api/legal", tags=["legal"])

# ---- plan gating (merged into app.plans by the router loader) -------------------------------

TOOL_TIERS: dict[str, str] = {"bates-numbering": "pro", "bates-remove": "pro", "bates-search": "pro"}
TOOL_LABELS: dict[str, str] = {
    "bates-numbering": "Bates numbering",
    "bates-remove": "Bates stamp removal",
    "bates-search": "Bates search",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/legal/bates"): "bates-numbering",
    ("POST", "/api/legal/bates/remove"): "bates-remove",
    ("POST", "/api/legal/bates/search"): "bates-search",
}
MULTI_INPUT_TOOLS: set[str] = {"bates-numbering", "bates-remove", "bates-search"}
NON_TASK_TOOLS: set[str] = {"bates-search"}
FEATURES: dict[str, list[str]] = {
    "pro": ["Bates numbering across whole document sets, with exhibit labels, stamp removal and Bates search"],
}

INFO_KEY = "FolioBates"
SPEC_KEY = "FolioBatesSpec"
STREAM_KEY = "FolioBates"  # private key in the dictionary of each stamp content stream

Position = Literal["top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right"]
Style = Literal["bates", "page-of-total", "exhibit"]
FontName = Literal["helv", "tiro", "cour"]

MAX_PAGES_PER_SET = 50_000
MAX_RECORDS = 20  # stamp runs remembered per document
SEARCH_BUDGET_S = 8.0  # wall-clock budget for one custom-regex search
SEARCH_LINE_CAP = 500  # characters of each text line a custom regex is run against


# ---- request plumbing -----------------------------------------------------------------------


class _Base(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = None
    password: str | None = None

    def ids(self) -> list[str]:
        ids = list(self.file_ids or [])
        if self.file_id and self.file_id not in ids:
            ids.insert(0, self.file_id)
        if not ids:
            raise HTTPException(status_code=400, detail="Provide file_id or file_ids")
        return ids


def _open(file_id: str, password: str | None) -> pymupdf.Document:
    """``open_pdf`` that turns a damaged file into a 400 instead of an unhandled MuPDF error."""
    try:
        return open_pdf(file_id, password)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - pymupdf.FileDataError and friends
        name = store.get(file_id).name
        raise HTTPException(status_code=400, detail=f"{name} could not be opened as a PDF: {e}") from e


def _save(doc: pymupdf.Document, name: str, **kwargs):
    """Save into the store, keeping the input's encryption (a production set must not lose it)."""
    if doc.metadata and doc.metadata.get("encryption"):
        kwargs.setdefault("encryption", pymupdf.PDF_ENCRYPT_KEEP)
    return save_doc(doc, name, **kwargs)


def _pages(spec: str | None, page_count: int) -> list[int]:
    try:
        return parse_page_spec(spec or "all", page_count)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


def _single_line(value: str, what: str) -> str:
    """Reject line breaks and control characters: a stamp is one line of text."""
    for ch in value:
        if ch in "\n\r\t\v\f" or unicodedata.category(ch) in ("Cc", "Zl", "Zp"):
            raise HTTPException(status_code=400, detail=f"{what} must be a single line without control characters")
    return value


def _rgb(color: str | None) -> tuple[float, float, float]:
    try:
        return hex_to_rgb(color) or (0.0, 0.0, 0.0)
    except ValueError as e:
        raise HTTPException(status_code=400, detail="color must be a hex colour like #000000") from e


def _page_spec(idx: list[int]) -> str:
    """0-based page indexes -> compact 1-based spec such as ``"1-3,5,8-10"``."""
    parts: list[str] = []
    i = 0
    while i < len(idx):
        j = i
        while j + 1 < len(idx) and idx[j + 1] == idx[j] + 1:
            j += 1
        parts.append(str(idx[i] + 1) if i == j else f"{idx[i] + 1}-{idx[j] + 1}")
        i = j + 1
    return ",".join(parts)


def _spec_count(spec: str | None) -> int:
    """Number of pages in a compact spec written by :func:`_page_spec`."""
    total = 0
    for part in (spec or "").split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            if a.isdigit() and b.isdigit():
                total += int(b) - int(a) + 1
        elif part.isdigit():
            total += 1
    return total


def _from_alpha(s: str) -> int:
    n = 0
    for ch in s:
        n = n * 26 + (ord(ch) - 64)
    return n


def format_core(style: str, n: int, digits: int, total: int) -> str:
    """The variable part of a label: ``000042``, ``Page 3 of 10`` or ``AA``."""
    if style == "page-of-total":
        return f"Page {n} of {total}"
    if style == "exhibit":
        return to_alpha(max(1, n))
    return f"{n:0{digits}d}"


_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_name_part(s: str) -> str:
    """Make a label usable as a file name on every OS without dropping any of it."""
    return _UNSAFE_NAME.sub("_", s)


# ---- fonts: every character in a font that round-trips through text extraction --------------


@dataclass
class _Run:
    text: str
    font: pymupdf.Font
    rtl: bool = False


@lru_cache(maxsize=8)
def _font(name: str) -> pymupdf.Font:
    if name == "uni":
        ttf = find_font_file(UNICODE_TTF_CANDIDATES)
        return pymupdf.Font(fontfile=str(ttf)) if ttf else pymupdf.Font("china-s")
    return pymupdf.Font(name)


def _is_latin(ch: str) -> bool:
    """Characters the base-14 fonts encode (WinAnsi); these extract exactly as typed."""
    try:
        ch.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


def _is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (
        0x2E80 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF or o > 0xFFFF
    )


def _is_rtl(ch: str) -> bool:
    return unicodedata.bidirectional(ch) in ("R", "AL")


def _char_font(ch: str) -> tuple[str, bool]:
    """``(font key, right-to-left)`` for one non-Latin character, or 400 when no font has it."""
    o = ord(ch)
    uni, cjk = _font("uni"), _font("china-s")
    if _is_rtl(ch) and uni.has_glyph(o):
        return "uni", True
    if _is_cjk(ch) and cjk.has_glyph(o):
        return "china-s", False
    if uni.has_glyph(o):
        return "uni", _is_rtl(ch)
    if cjk.has_glyph(o):
        return "china-s", False
    raise HTTPException(status_code=400, detail=f"No available font can draw the character {ch!r} (U+{o:04X})")


def label_runs(text: str, base: str) -> list[_Run] | None:
    """Split a label into font runs, or ``None`` when the whole label fits a base-14 font.

    Latin characters (digits, hyphens, spaces...) always use the chosen base-14 font so they extract
    exactly; other scripts use a Unicode TrueType (right-to-left scripts are written reversed so they
    read correctly) or the CJK fallback. Spaces and punctuation between two right-to-left characters
    stay inside the right-to-left run so multi-word Arabic/Hebrew keeps its word order."""
    if all(_is_latin(ch) for ch in text):
        return None
    keys: list[tuple[str, bool]] = []
    for ch in text:
        keys.append(("base", False) if _is_latin(ch) and not _is_rtl(ch) else _char_font(ch))

    # neutral characters sandwiched between RTL characters join the RTL run
    def neutral(j: int) -> bool:
        return keys[j][0] == "base" and unicodedata.bidirectional(text[j]) in ("WS", "ON", "CS")

    for i, ch in enumerate(text):
        if not neutral(i) or not _font("uni").has_glyph(ord(ch)):
            continue
        p = i - 1
        while p >= 0 and neutral(p):
            p -= 1
        n = i + 1
        while n < len(text) and neutral(n):
            n += 1
        if p >= 0 and n < len(text) and keys[p][1] and keys[n][1]:
            keys[i] = ("uni", True)
    runs: list[_Run] = []
    for ch, key in zip(text, keys, strict=True):
        font = _font(font_for(base)) if key[0] == "base" else _font(key[0])
        if runs and runs[-1].font is font and runs[-1].rtl == key[1]:
            runs[-1].text += ch
        else:
            runs.append(_Run(ch, font, key[1]))
    return runs


def _label_width(text: str, runs: list[_Run] | None, base: str, size: float) -> float:
    if runs is None:
        return pymupdf.get_text_length(text, fontname=font_for(base), fontsize=size)
    return sum(r.font.text_length(r.text, fontsize=size) for r in runs)


def _write_label(page: pymupdf.Page, point, text: str, runs: list[_Run] | None, base: str, size: float, rgb) -> None:
    rot = text_rotation(page)
    if runs is None:
        page.insert_text(point, text, fontsize=size, color=rgb, rotate=rot, fontname=font_for(base))
        return
    tw = pymupdf.TextWriter(page.rect)
    pos = pymupdf.Point(point)
    for run in runs:
        _, pos = tw.append(pos, run.text, font=run.font, fontsize=size, right_to_left=run.rtl)
    tw.write_text(page, color=rgb, morph=(pymupdf.Point(point), pymupdf.Matrix(rot)) if rot else None)


def stamp_text(
    page: pymupdf.Page,
    text: str,
    position: str,
    margin: float,
    size: float,
    rgb,
    fontname: str,
    record_id: str | None = None,
    runs: list[_Run] | None = None,
) -> bool:
    """Write one line of text in a page corner/edge, upright even on rotated pages.

    ``position`` is ``"top-left"`` ... ``"bottom-right"`` in displayed space; the text sits ``margin``
    points from the page edge (baseline for the bottom row, cap height for the top row). A label that
    would leave the page is pulled back inside. The new content stream is tagged with ``record_id``.
    Returns whether the label fitted on the page as requested."""
    vert, horiz = position.split("-", 1)
    pr = page.rect
    tl = _label_width(text, runs, fontname, size)
    x = {"left": margin, "center": (pr.width - tl) / 2, "right": pr.width - margin - tl}[horiz]
    y = margin + size if vert == "top" else pr.height - margin
    fits = 0 <= x and x + tl <= pr.width and size <= y <= pr.height
    x = min(max(x, 0.0), max(0.0, pr.width - tl))
    y = min(max(y, size * 0.8), pr.height - size * 0.25)
    if not page.is_wrapped:
        page.wrap_contents()  # balance q/Q first, so the only new stream is the stamp itself
    before = set(page.get_contents())
    _write_label(page, to_page_space(page, (x, y)), text, runs, fontname, size, rgb)
    if record_id:
        for xref in page.get_contents():
            if xref not in before:
                page.parent.xref_set_key(xref, STREAM_KEY, pymupdf.get_pdf_str(record_id))
    return fits


# ---- text lines with per-character boxes ----------------------------------------------------


def _along(r: pymupdf.Rect, dx: float, dy: float, far: bool) -> float:
    """Near or far edge of ``r`` projected on the writing direction ``(dx, dy)``."""
    vals = [r.x0 * dx + r.y0 * dy, r.x1 * dx + r.y1 * dy]
    return max(vals) if far else min(vals)


def text_lines(page: pymupdf.Page) -> list[tuple[str, list[pymupdf.Rect]]]:
    """Extracted lines as ``(text, char rects)``, with consecutive lines on the same baseline merged.

    A stamp drawn in several fonts can come back as several extraction lines; merging them by
    baseline gives the same string as the trial rendering in :func:`_extracted_template`."""
    out: list[tuple[str, list[pymupdf.Rect], tuple[float, float], float]] = []
    for block in page.get_text("rawdict").get("blocks", []):
        for line in block.get("lines", []):
            chars = [c for span in line.get("spans", []) for c in span.get("chars", [])]
            if not chars:
                continue
            dx, dy = (round(v, 2) for v in line.get("dir", (1, 0)))
            ox, oy = chars[0]["origin"]
            perp = oy * dx - ox * dy
            text = "".join(c["c"] for c in chars)
            rects = [pymupdf.Rect(c["bbox"]) for c in chars]
            if out and out[-1][2] == (dx, dy) and abs(out[-1][3] - perp) < 1.0:
                prev = out[-1]
                gap = _along(rects[0], dx, dy, False) - _along(prev[1][-1], dx, dy, True)
                if -0.5 <= gap <= 1.0:  # abutting runs of one label
                    out[-1] = (prev[0] + text, prev[1] + rects, prev[2], prev[3])
                else:  # separate text on the same baseline: keep a word boundary
                    out[-1] = (prev[0] + " " + text, [*prev[1], pymupdf.Rect(), *rects], prev[2], prev[3])
            else:
                out.append((text, rects, (dx, dy), perp))
    return [(t, r) for t, r, _, _ in out]


def _extracted_template(text: str, core: str, runs, base: str, size: float) -> tuple[str, str] | None:
    """How text extraction returns ``text``: ``(before core, after core)`` from a trial rendering.

    Some fonts map glyphs back to other code points (Arabic to presentation forms, reversed RTL
    runs); matching the extracted form keeps search and removal exact."""
    scratch = pymupdf.open()
    try:
        page = scratch.new_page(width=max(600.0, _label_width(text, runs, base, size) + 100), height=200)
        _write_label(page, (20, 100), text, runs, base, size, (0, 0, 0))
        got = "".join(t for t, _ in text_lines(page))
    finally:
        scratch.close()
    i = got.find(core)
    if i < 0:
        return None
    return got[:i], got[i + len(core) :]


# ---- Info dictionary bookkeeping -------------------------------------------------------------


def _info_xref(doc: pymupdf.Document, create: bool = False) -> int | None:
    """xref of the trailer's /Info dictionary, created on demand."""
    kind, value = doc.xref_get_key(-1, "Info")
    if kind == "xref":
        return int(value.split()[0])
    if not create:
        return None
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.xref_set_key(-1, "Info", f"{xref} 0 R")
    return xref


def read_info_key(doc: pymupdf.Document, key: str) -> str | None:
    xref = _info_xref(doc)
    if xref is None:
        return None
    try:
        kind, value = doc.xref_get_key(xref, key)
    except Exception:  # noqa: BLE001 - damaged Info dict
        return None
    return value if kind == "string" and value else None


def write_info_key(doc: pymupdf.Document, key: str, value: str | None) -> None:
    """Set (or with ``None`` delete) a custom Info key. PyMuPDF deletes keys by writing ``null``."""
    xref = _info_xref(doc, create=value is not None)
    if xref is None:
        return
    doc.xref_set_key(xref, key, pymupdf.get_pdf_str(value) if value is not None else "null")


def load_records(doc: pymupdf.Document) -> list[dict[str, Any]]:
    """All recorded stamp runs, oldest first (also reads the single-dict v1 format)."""
    raw = read_info_key(doc, SPEC_KEY)
    if raw:
        try:
            spec = json.loads(raw)
        except ValueError:
            spec = None
        if isinstance(spec, dict):
            return [spec]
        if isinstance(spec, list):
            return [s for s in spec if isinstance(s, dict)]
    summary = read_info_key(doc, INFO_KEY)
    if summary and summary.count("|") >= 2:
        prefix, first, last = summary.rsplit("|", 2)
        spec = {"style": "bates", "prefix": prefix, "suffix": "", "pages": "all"}
        if first.isdigit() and last.isdigit():
            spec["first"], spec["last"], spec["digits"] = int(first), int(last), len(first)
        return [spec]
    return []


def save_records(doc: pymupdf.Document, records: list[dict[str, Any]]) -> None:
    if not records:
        write_info_key(doc, INFO_KEY, None)
        write_info_key(doc, SPEC_KEY, None)
        return
    last = records[-1]
    write_info_key(doc, INFO_KEY, f"{last.get('prefix', '')}|{last.get('first')}|{last.get('last')}")
    write_info_key(doc, SPEC_KEY, json.dumps(records[-MAX_RECORDS:], ensure_ascii=True, separators=(",", ":")))


# ---- Bates numbering -------------------------------------------------------------------------


class BatesRequest(_Base):
    style: Style = "bates"
    prefix: str = Field(default="", max_length=64)
    suffix: str = Field(default="", max_length=64)
    start: int = Field(default=1, ge=0, le=999_999_999_999)
    digits: int = Field(default=6, ge=1, le=12)
    position: Position = "bottom-right"
    margin_pt: float = Field(default=36.0, ge=0, le=400)
    font: FontName = "helv"
    font_size: float = Field(default=10.0, ge=4, le=72)
    color: str = "#000000"
    pages: str = "all"
    skip_first_pages: int = Field(default=0, ge=0)
    also_rename: bool = False
    date: bool = False
    date_format: str = Field(default="%Y-%m-%d", max_length=40)
    extra_text: str = Field(default="", max_length=200)


def _stamp_label(core: str, date_text: str, extra: str) -> str:
    return "  ".join(part for part in (core, date_text, extra) if part)


def _output_name(req: BatesRequest, name: str, first_core: str | None, last_core: str | None) -> str:
    if not req.also_rename or first_core is None or req.style == "page-of-total":
        return with_suffix(name, "-bates" if req.style == "bates" else "-numbered")
    prefix = _safe_name_part(req.prefix)
    if first_core == last_core:
        return f"{prefix}{first_core}.pdf"
    return f"{prefix}{first_core}-{last_core}.pdf"


@router.post("/bates", response_model=ToolResult)
def bates(req: BatesRequest):
    """Stamp sequential Bates numbers (or exhibit letters / "Page x of y") across one or many PDFs.

    Numbers run continuously across the files in the order given; each input yields one output.
    Exhibit style labels each *document* with one letter (A, B, ... Z, AA) on every selected page."""
    ids = req.ids()
    prefix = _single_line(req.prefix, "prefix")
    suffix = _single_line(req.suffix, "suffix")
    extra = _single_line(req.extra_text, "extra_text").strip()
    _single_line(req.date_format, "date_format")
    if req.style == "exhibit" and req.start < 1:
        raise HTTPException(status_code=400, detail="Exhibit labels start at 1 (= A)")
    rgb = _rgb(req.color)
    date_text = ""
    if req.date:
        try:
            date_text = _single_line(_dt.date.today().strftime(req.date_format), "date_format").strip()
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Bad date_format: {e}") from e

    counter = req.start
    outputs = []
    ranges: list[dict[str, Any]] = []
    warnings: list[str] = []
    total_stamped = 0
    for k, fid in enumerate(ids):
        doc = _open(fid, req.password)
        name = store.get(fid).name
        try:
            idx = [i for i in _pages(req.pages, doc.page_count) if i >= req.skip_first_pages]
            if total_stamped + len(idx) > MAX_PAGES_PER_SET:
                raise HTTPException(status_code=400, detail=f"A Bates set is limited to {MAX_PAGES_PER_SET} pages")
            records = load_records(doc)
            if records:
                last = records[-1]
                warnings.append(
                    f"{name} already carries an AM PDF Editor Bates stamp ({last.get('prefix', '')}{last.get('first')}"
                    f"-{last.get('last')}); both are recorded and can be removed"
                )
            record_id = uuid.uuid4().hex[:12]
            total = len(idx)
            first_n = last_n = None
            first_core = last_core = None
            template: tuple[str, str] | None = None
            unfit = 0
            for j, i in enumerate(idx):
                if req.style == "exhibit":
                    n = req.start + k
                elif req.style == "page-of-total":
                    n = req.start + j
                else:
                    n = counter
                    counter += 1
                core = format_core(req.style, n, req.digits, req.start + total - 1)
                text = _stamp_label(f"{prefix}{core}{suffix}", date_text, extra)
                runs = label_runs(text, req.font)
                if j == 0:
                    template = _extracted_template(text, core, runs, req.font, req.font_size)
                    norm = unicodedata.normalize("NFKC", "".join(template)) if template else ""
                    want = unicodedata.normalize("NFKC", text.replace(core, "", 1))
                    if template is None or re.sub(r"\s+", "", norm) != re.sub(r"\s+", "", want):
                        warnings.append(
                            f"{name}: some characters of the label are extracted differently by PDF readers; "
                            "AM PDF Editor records the extracted form so search and removal still work"
                        )
                if not stamp_text(
                    doc[i], text, req.position, req.margin_pt, req.font_size, rgb, req.font, record_id, runs
                ):
                    unfit += 1
                if first_n is None:
                    first_n, first_core = n, core
                last_n, last_core = n, core
            if unfit:
                warnings.append(
                    f"{name}: the label did not fit {unfit} page(s) at the requested position and was moved "
                    "inside the page (it may be clipped on very small pages)"
                )
            if total:
                record: dict[str, Any] = {
                    "v": 2,
                    "id": record_id,
                    "style": req.style,
                    "prefix": prefix,
                    "suffix": suffix,
                    "digits": req.digits,
                    "position": req.position,
                    "margin": req.margin_pt,
                    "font_size": req.font_size,
                    "pages": _page_spec(idx),
                    "count": total,
                    "first": first_n,
                    "last": last_n,
                    "total": req.start + total - 1,
                    "date": date_text,
                    "extra": extra,
                }
                if template is not None:
                    record["before"], record["after"] = template
                save_records(doc, records + [record])
            else:
                warnings.append(f"{name}: no pages matched the selection, nothing was stamped")
            out_name = _output_name(req, name, first_core, last_core)
            sf = _save(doc, out_name)
            outputs.append(file_out(sf, doc.page_count))
            ranges.append(
                {
                    "file": name,
                    "output": sf.name,
                    "first": f"{prefix}{first_core}{suffix}" if first_core is not None else None,
                    "last": f"{prefix}{last_core}{suffix}" if last_core is not None else None,
                    "first_number": first_n,
                    "last_number": last_n,
                    "count": total,
                    "pages": _page_spec(idx) or None,
                }
            )
            total_stamped += total
        finally:
            doc.close()

    if req.style == "exhibit":
        next_number = req.start + len(ids)
    elif req.style == "page-of-total":
        next_number = req.start
    else:
        next_number = counter
    next_label = None
    if req.style != "page-of-total":
        next_label = f"{prefix}{format_core(req.style, next_number, req.digits, next_number)}{suffix}"
    data = {
        "style": req.style,
        "ranges": ranges,
        "next_number": next_number,
        "next_label": next_label,
        "pages_stamped": total_stamped,
    }
    return ToolResult(outputs=outputs, data=data, warnings=warnings)


# ---- matching recorded stamps ----------------------------------------------------------------


def _digits_group(digits: Any) -> str:
    """Capture group for the Bates number: at least ``digits`` digits when the padding is known."""
    if isinstance(digits, int) and digits > 0:
        return r"(\d{" + str(digits) + r",})"
    return r"(\d+)"


def _core_regex(spec: dict[str, Any]) -> str:
    style = spec.get("style") or "bates"
    if style == "page-of-total":
        return r"Page (\d+) of \d+"
    if style == "exhibit":
        return r"([A-Z]{1,4})"
    return _digits_group(spec.get("digits"))


def _flex(literal: str) -> str:
    """Escape ``literal`` for a regex, letting any whitespace run match any whitespace (or none)."""
    return r"\s*".join(re.escape(part) for part in re.split(r"\s+", literal))


def label_pattern(spec: dict[str, Any]) -> re.Pattern[str]:
    """Regex that matches a whole stamp line produced from ``spec`` (whitespace-delimited)."""
    core = _core_regex(spec)
    if "before" in spec or "after" in spec:
        before = _flex(str(spec.get("before") or "").lstrip())
        after = _flex(str(spec.get("after") or "").rstrip())
        return re.compile(r"(?<!\S)" + before + core + after + r"(?!\S)")
    prefix = re.escape(str(spec.get("prefix") or ""))
    suffix = re.escape(str(spec.get("suffix") or ""))
    tail = ""
    for extra_key in ("date", "extra"):
        v = spec.get(extra_key)
        if v:
            tail += r"(?:\s+" + _flex(str(v)) + ")?"
    return re.compile(r"(?<!\S)" + prefix + core + suffix + tail + r"(?!\S)")


def _in_band(page: pymupdf.Page, rect: pymupdf.Rect, spec: dict[str, Any]) -> bool:
    """Whether a text rect lies in the header/footer band where the stamp was placed."""
    shown = from_page_space(page, rect)
    margin = float(spec.get("margin") if spec.get("margin") is not None else 36.0)
    size = float(spec.get("font_size") or 10.0)
    band = margin + size * 2.5 + 2
    position = spec.get("position") or "auto"
    top_ok = shown.y1 <= band
    bottom_ok = shown.y0 >= page.rect.height - band
    if position.startswith("top"):
        return top_ok
    if position.startswith("bottom"):
        return bottom_ok
    return top_ok or bottom_ok


def _match_number(m: re.Match[str], style: str | None) -> int | None:
    if not m.groups() or m.group(1) is None:
        run = re.search(r"\d+", m.group(0))
        return int(run.group(0)) if run else None
    g = m.group(1)
    if g.isdigit():
        return int(g)
    if style == "exhibit" and g.isalpha() and g.isupper():
        return _from_alpha(g)
    return None


def _number_ok(m: re.Match[str], spec: dict[str, Any]) -> bool:
    first, last = spec.get("first"), spec.get("last")
    if not (isinstance(first, int) and isinstance(last, int)):
        return True
    style = spec.get("style") or "bates"
    if style == "page-of-total":
        first, last = 1, spec.get("total") if isinstance(spec.get("total"), int) else last
    n = _match_number(m, style)
    return n is None or first <= n <= last


def find_stamps(page: pymupdf.Page, spec: dict[str, Any]) -> list[tuple[str, int | None, list[pymupdf.Rect]]]:
    """``(matched text, number, char rects in page space)`` of each stamp-like run on ``page``."""
    pattern = label_pattern(spec)
    hits: list[tuple[str, int | None, list[pymupdf.Rect]]] = []
    for text, rects in text_lines(page):
        for m in pattern.finditer(text):
            if not _number_ok(m, spec):
                continue
            chars = [r for r in rects[m.start() : m.end()] if not r.is_empty and not r.is_infinite]
            if not chars:
                continue
            union = pymupdf.Rect()
            for r in chars:
                union |= r
            if not _in_band(page, union, spec):
                continue
            hits.append((m.group(0), _match_number(m, spec.get("style")), chars))
    return hits


def _glyph_core(r: pymupdf.Rect) -> pymupdf.Rect:
    """The middle of a glyph box: redacting only this spares neighbouring text the stamp overlapped."""
    cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
    hw, hh = min(r.width * 0.1, 0.5), min(r.height * 0.1, 0.5)
    return pymupdf.Rect(cx - hw, cy - hh, cx + hw, cy + hh)


def _drop_tagged_streams(doc: pymupdf.Document, page: pymupdf.Page, ids: set[str] | None) -> dict[str, int]:
    """Remove this page's stamp content streams (all, or those of the given record ids)."""
    keep: list[int] = []
    dropped: dict[str, int] = {}
    contents = page.get_contents()
    for xref in contents:
        kind, value = doc.xref_get_key(xref, STREAM_KEY)
        if kind == "string" and (ids is None or value in ids):
            dropped[value] = dropped.get(value, 0) + 1
        else:
            keep.append(xref)
    if dropped:
        doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in keep) + "]")
    return dropped


# ---- Bates removal ---------------------------------------------------------------------------


class BatesRemoveRequest(_Base):
    """``latest_only`` removes just the most recent stamp run. The stamp description fields are a
    fallback, used only when a document carries no AM PDF Editor record (a stamp made by another tool)."""

    latest_only: bool = False
    style: Style = "bates"
    prefix: str | None = Field(default=None, max_length=64)
    suffix: str = Field(default="", max_length=64)
    digits: int | None = Field(default=None, ge=1, le=12)
    position: Literal["auto", "top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right"] = (
        "auto"
    )
    pages: str = "all"


def _redact_matches(doc: pymupdf.Document, idx: list[int], spec: dict[str, Any]) -> list[int]:
    """Text-only redaction of the stamp glyphs matching ``spec`` on the given pages; pages hit."""
    hit_pages: list[int] = []
    for i in idx:
        page = doc[i]
        hits = find_stamps(page, spec)
        if not hits:
            continue
        for _, _, chars in hits:
            for r in chars:
                page.add_redact_annot(_glyph_core(r), fill=False, cross_out=False)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
        )
        hit_pages.extend([i] * len(hits))
    return hit_pages


@router.post("/bates/remove", response_model=ToolResult)
def bates_remove(req: BatesRemoveRequest):
    """Delete Bates stamps that AM PDF Editor added, leaving every other object on the page intact.

    First the tagged stamp streams are dropped from each page's ``/Contents`` (exact, on every page,
    whatever happened to the page order). Stamps whose streams were merged away by another tool are
    then found by their recorded label in the header/footer band and redacted glyph by glyph in
    text-only mode. A record is cleared only when its stamps were actually found."""
    ids = req.ids()
    fallback: dict[str, Any] | None = None
    if req.prefix is not None:
        fallback = {
            "style": req.style,
            "prefix": _single_line(req.prefix, "prefix"),
            "suffix": _single_line(req.suffix, "suffix"),
            "digits": req.digits,
            "position": req.position,
            "margin": 72.0,
            "font_size": 12.0,
            "pages": req.pages,
        }
    outputs = []
    files: list[dict[str, Any]] = []
    warnings: list[str] = []
    removed_total = 0
    for fid in ids:
        doc = _open(fid, req.password)
        name = store.get(fid).name
        try:
            records = load_records(doc)
            originals = records[-1:] if req.latest_only else list(records)
            targets = list(originals)
            source = "recorded"
            if not records:
                if fallback is None:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"{name} carries no AM PDF Editor Bates record. "
                            "Describe the stamp (prefix, digits, position) to remove it anyway."
                        ),
                    )
                targets, source = [fallback], "pattern"
            elif fallback is not None and req.position != "auto":
                targets = [{**t, "position": req.position} for t in targets]

            all_pages = list(range(doc.page_count))
            removed_by: dict[int, int] = {}  # target index -> stamps removed
            pages_hit: set[int] = set()
            if source == "recorded":
                # all runs: drop every AM PDF Editor stamp stream, even one whose record was lost
                wanted = {str(t["id"]) for t in targets if t.get("id")} if req.latest_only else None
                id_index = {str(t.get("id")): n for n, t in enumerate(targets) if t.get("id")}
                for i in all_pages:
                    dropped = _drop_tagged_streams(doc, doc[i], wanted)
                    for rid, cnt in dropped.items():
                        if rid in id_index:
                            removed_by[id_index[rid]] = removed_by.get(id_index[rid], 0) + cnt
                            pages_hit.add(i)
            for n, t in enumerate(targets):
                expected = t.get("count") or _spec_count(t.get("pages")) or None
                if expected is not None and removed_by.get(n, 0) >= expected:
                    continue  # every stamp of this run was a tagged stream
                scan = all_pages if source == "recorded" else _pages(t.get("pages") or "all", doc.page_count)
                hits = _redact_matches(doc, scan, t)
                removed_by[n] = removed_by.get(n, 0) + len(hits)
                pages_hit.update(hits)

            removed = sum(removed_by.values())
            kept: list[dict[str, Any]] = [r for r in records if r not in originals] if source == "recorded" else []
            for n, t in enumerate(targets):
                got = removed_by.get(n, 0)
                expected = t.get("count") or _spec_count(t.get("pages"))
                label = f"{t.get('prefix', '')}{t.get('first')}-{t.get('last')}"
                if source == "pattern":
                    if not got:
                        warnings.append(f"{name}: no text matching the described stamp was found")
                elif not got:
                    warnings.append(f"{name}: no stamp of the recorded run {label} was found; its record was kept")
                    kept.append(originals[n])
                elif expected and got < expected:
                    warnings.append(f"{name}: only {got} of {expected} stamps of the run {label} were found")
            if source == "recorded":
                kept.sort(key=records.index)
                save_records(doc, kept)
            base = re.sub(r"-(bates|numbered)(?=\.pdf$)", "", name, flags=re.IGNORECASE)
            sf = _save(doc, with_suffix(base, "-unstamped"), garbage=4)
            outputs.append(file_out(sf, doc.page_count))
            files.append(
                {
                    "file": name,
                    "removed": removed,
                    "pages": _page_spec(sorted(pages_hit)) or None,
                    "source": source,
                    "records_left": len(kept),
                }
            )
            removed_total += removed
        finally:
            doc.close()
    return ToolResult(outputs=outputs, data={"removed": removed_total, "files": files}, warnings=warnings)


# ---- Bates search ----------------------------------------------------------------------------


class BatesSearchRequest(_Base):
    pattern: str | None = Field(
        default=None, max_length=200, description="Regex; group 1 (or the first digit run) is the number"
    )
    prefix: str | None = Field(default=None, max_length=64)
    suffix: str = Field(default="", max_length=64)
    digits: int | None = Field(default=None, ge=1, le=12)
    number_from: int | None = Field(default=None, ge=0)
    number_to: int | None = Field(default=None, ge=0)
    pages: str = "all"
    max_hits: int = Field(default=2000, ge=1, le=20000)


_REPEATS = {_sre_c.MAX_REPEAT, _sre_c.MIN_REPEAT, getattr(_sre_c, "POSSESSIVE_REPEAT", None)} - {None}


def _check_regex_safety(parsed, inside_repeat: bool = False, counter: list[int] | None = None) -> None:
    """Reject regex constructs that can backtrack catastrophically (ReDoS).

    Nested quantifiers (``(a+)+``), alternation under a quantifier (``(a|aa)*``), backreferences and
    more than two unbounded quantifiers are refused; together with the line-length cap and the time
    budget this keeps a user-supplied search pattern polynomial and short."""
    counter = counter if counter is not None else [0]
    for op, av in parsed:
        if op in _REPEATS:
            lo, hi, sub = av
            many = hi is _sre_c.MAXREPEAT or hi > 50
            if inside_repeat and (hi is _sre_c.MAXREPEAT or hi > 1):
                raise HTTPException(status_code=400, detail="Nested quantifiers are not allowed in a search pattern")
            if many:
                counter[0] += 1
                if counter[0] > 2:
                    raise HTTPException(
                        status_code=400, detail="A search pattern may use at most two unbounded quantifiers"
                    )
            _check_regex_safety(sub, inside_repeat or hi is _sre_c.MAXREPEAT or hi > 1, counter)
        elif op is _sre_c.BRANCH:
            if inside_repeat:
                raise HTTPException(status_code=400, detail="Alternation inside a quantifier is not allowed")
            for branch in av[1]:
                _check_regex_safety(branch, inside_repeat, counter)
        elif op is _sre_c.SUBPATTERN:
            _check_regex_safety(av[-1], inside_repeat, counter)
        elif op in (_sre_c.ASSERT, _sre_c.ASSERT_NOT):
            _check_regex_safety(av[1], inside_repeat, counter)
        elif op in (_sre_c.GROUPREF, _sre_c.GROUPREF_EXISTS):
            raise HTTPException(status_code=400, detail="Backreferences are not allowed in a search pattern")
        elif op is getattr(_sre_c, "ATOMIC_GROUP", None):
            _check_regex_safety(av, inside_repeat, counter)


def compile_user_regex(pattern: str) -> re.Pattern[str]:
    try:
        compiled = re.compile(pattern)
        _check_regex_safety(_sre_p.parse(pattern))
    except re.error as e:
        raise HTTPException(status_code=400, detail=f"Invalid regular expression: {e}") from e
    return compiled


def _prefix_pattern(prefix: str, suffix: str, digits: int | None) -> re.Pattern[str]:
    prefix = unicodedata.normalize("NFKC", prefix)
    suffix = unicodedata.normalize("NFKC", suffix)
    return re.compile(r"(?<!\S)" + re.escape(prefix) + _digits_group(digits) + re.escape(suffix) + r"(?!\S)")


@router.post("/bates/search", response_model=ToolResult)
def bates_search(req: BatesSearchRequest):
    """Find which file and page carries which Bates number, by regex over the extracted page text.

    With a ``pattern`` (regex) or ``prefix`` the whole page text is searched. With neither, each
    document's recorded stamp runs are looked up in the header/footer band where they were placed."""
    ids = req.ids()
    if req.number_from is not None and req.number_to is not None and req.number_to < req.number_from:
        raise HTTPException(status_code=400, detail="number_to must not be smaller than number_from")
    user_re = compile_user_regex(req.pattern) if req.pattern else None
    if req.prefix is not None:
        _single_line(req.prefix, "prefix")
    deadline = time.monotonic() + SEARCH_BUDGET_S
    hits: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    pages_scanned = 0
    truncated = False

    def in_range(n: int | None) -> bool:
        if req.number_from is not None and (n is None or n < req.number_from):
            return False
        return not (req.number_to is not None and (n is None or n > req.number_to))

    for fid in ids:
        doc = _open(fid, req.password)
        name = store.get(fid).name
        try:
            records = load_records(doc)
            mode = "regex" if user_re else "prefix" if req.prefix is not None else "recorded"
            if mode == "recorded" and not records:
                raise HTTPException(
                    status_code=400,
                    detail=f"Provide a regex pattern or a Bates prefix ({name} carries no AM PDF Editor Bates record)",
                )
            plain = None if mode != "prefix" else _prefix_pattern(req.prefix or "", req.suffix, req.digits)
            file_hits = 0
            numbers: list[int] = []
            for i in _pages(req.pages, doc.page_count):
                if time.monotonic() > deadline:
                    raise HTTPException(
                        status_code=400, detail="The search took too long; use a simpler pattern or fewer pages"
                    )
                pages_scanned += 1
                found: list[tuple[str, int | None]] = []
                if mode == "recorded":
                    seen: set[tuple[str, int | None]] = set()
                    for spec in records:
                        for text, n, _ in find_stamps(doc[i], spec):
                            if (text, n) not in seen:
                                seen.add((text, n))
                                found.append((text, n))
                else:
                    text = doc[i].get_text("text")
                    for line in text.splitlines():
                        if mode == "prefix":
                            line = unicodedata.normalize("NFKC", line)
                            found.extend((m.group(0), _match_number(m, "bates")) for m in plain.finditer(line))
                        else:
                            found.extend(
                                (m.group(0), _match_number(m, None)) for m in user_re.finditer(line[:SEARCH_LINE_CAP])
                            )
                for match, n in found:
                    if not in_range(n):
                        continue
                    file_hits += 1
                    if n is not None:
                        numbers.append(n)
                    if len(hits) >= req.max_hits:
                        truncated = True
                        continue
                    hits.append({"file": name, "page": i + 1, "match": match, "number": n})
            files.append(
                {
                    "file": name,
                    "pages": doc.page_count,
                    "hits": file_hits,
                    "lowest": min(numbers) if numbers else None,
                    "highest": max(numbers) if numbers else None,
                    "recorded": read_info_key(doc, INFO_KEY),
                }
            )
        finally:
            doc.close()
    data = {
        "count": sum(f["hits"] for f in files),
        "files": files,
        "hits": hits,
        "pages_scanned": pages_scanned,
        "truncated": truncated,
    }
    warnings = [f"Only the first {req.max_hits} matches are listed"] if truncated else []
    return ToolResult(outputs=[], data=data, warnings=warnings)
