"""Translate a whole PDF in place: every text block is replaced by its translation.

Text blocks come from PyMuPDF's ``get_text("dict")`` (unrotated page space). Their text is
translated in batches through the provider's structured-output call, then each block's text is
removed with a text-only redaction (images and vector graphics untouched, no fill) and the
translation is written into the same rectangle with :func:`app.tools.edit.insert_fitted_text`
(auto-shrink, Unicode fallback fonts for CJK / Cyrillic / RTL scripts via ``font_kwargs``).
The bilingual option puts each original page next to its translation on a double-width page.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pymupdf

from ..pdfutil import file_out, save_doc, with_suffix
from ..schemas import ToolResult
from ..storage import store
from .actions import _page_set
from .prompts import TRANSLATE_SYSTEM, translate_schema
from .providers import AiError, Provider, Usage

BATCH_CHARS = 12_000
_LETTER_RE = re.compile(r"[^\W\d_]", re.U)


@dataclass
class _Block:
    id: int
    page: int  # 0-based
    bbox: pymupdf.Rect  # unrotated page space
    text: str
    size: float
    color: tuple[float, float, float]
    align: int


def _rgb(c: int) -> tuple[float, float, float]:
    return ((c >> 16) & 255) / 255, ((c >> 8) & 255) / 255, (c & 255) / 255


def collect_blocks(doc: pymupdf.Document, pages: set[int]) -> list[_Block]:
    out: list[_Block] = []
    for pno in range(doc.page_count):
        if pno + 1 not in pages:
            continue
        page = doc[pno]
        for b in page.get_text("dict").get("blocks", []):
            if b.get("type") != 0:
                continue
            lines, sizes, color = [], [], 0
            for ln in b.get("lines", []):
                spans = ln.get("spans", [])
                t = "".join(s.get("text", "") for s in spans)
                if t.strip():
                    lines.append(t.strip())
                for s in spans:
                    if s.get("text", "").strip():
                        sizes.append(float(s.get("size") or 11))
                        color = int(s.get("color") or 0)
            text = " ".join(lines).strip()
            if not text or not _LETTER_RE.search(text):
                continue
            size = sorted(sizes)[len(sizes) // 2] if sizes else 11.0
            out.append(_Block(len(out), pno, pymupdf.Rect(b["bbox"]), text, size, _rgb(color), 0))
    return out


def _batches(blocks: list[_Block]) -> list[list[_Block]]:
    batches: list[list[_Block]] = []
    cur: list[_Block] = []
    n = 0
    for b in blocks:
        if cur and n + len(b.text) > BATCH_CHARS:
            batches.append(cur)
            cur, n = [], 0
        cur.append(b)
        n += len(b.text)
    if cur:
        batches.append(cur)
    return batches


def translate_texts(provider: Provider, items: list[tuple[int, str]], target: str, usage: Usage) -> dict[int, str]:
    payload = json.dumps([{"id": i, "text": t} for i, t in items], ensure_ascii=False)
    prompt = (
        f"Translate each block into {target}. Return one entry per id, in the same order.\n"
        f"<blocks>\n{payload}\n</blocks>"
    )
    data, u = provider.json(TRANSLATE_SYSTEM, [], prompt, translate_schema(), effort="medium", fast=True)
    usage.add(u)
    out: dict[int, str] = {}
    for t in data.get("translations") or []:
        if isinstance(t, dict) and isinstance(t.get("id"), int) and isinstance(t.get("text"), str):
            out[t["id"]] = t["text"]
    return out


def translate_document(
    provider: Provider,
    file_id: str,
    target_language: str,
    pages: str,
    bilingual: bool,
    password: str | None,
    progress: Callable[[float, str], None],
    usage: Usage,
) -> ToolResult:
    from ..tools.edit import from_page_space, insert_fitted_text  # noqa: PLC0415 - heavy module, lazy

    sf = store.get(file_id)
    doc = pymupdf.open(sf.fs_path)
    if doc.needs_pass and not doc.authenticate(password or ""):
        doc.close()
        raise AiError(400, "password_required", "This PDF is password protected; provide its password")
    warnings: list[str] = []
    try:
        wanted = _page_set(pages or "all", doc.page_count)
        blocks = collect_blocks(doc, wanted)
        if not blocks:
            raise AiError(400, "no_text", "No translatable text was found. Run OCR on scanned documents first.")
        translations: dict[int, str] = {}
        batches = _batches(blocks)
        for i, batch in enumerate(batches):
            progress(0.05 + 0.75 * i / len(batches), f"Translating ({i + 1}/{len(batches)})")
            got = translate_texts(provider, [(b.id, b.text) for b in batch], target_language, usage)
            translations.update(got)
        missing = [b.id for b in blocks if b.id not in translations]
        if missing:
            warnings.append(f"{len(missing)} text block(s) could not be translated and were left as they were.")
        progress(0.85, "Writing the translated pages")
        original = pymupdf.open(sf.fs_path) if bilingual else None
        if original is not None and original.needs_pass:
            original.authenticate(password or "")
        by_page: dict[int, list[_Block]] = {}
        for b in blocks:
            if b.id in translations:
                by_page.setdefault(b.page, []).append(b)
        overflow = 0
        for pno, items in by_page.items():
            page = doc[pno]
            for b in items:
                page.add_redact_annot(b.bbox, fill=False)
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
            for b in items:
                rect = from_page_space(page, b.bbox)
                rect = pymupdf.Rect(rect.x0, rect.y0, rect.x1 + 2, rect.y1 + max(2.0, b.size * 0.4))
                _, w = insert_fitted_text(
                    page, rect, translations[b.id], b.size, "helv", b.color, align=b.align, min_size=4.0, shrink=True
                )
                if any("overflowed" in x for x in w):
                    overflow += 1
        if overflow:
            warnings.append(f"{overflow} translated block(s) were longer than the original and may overlap.")
        stem_lang = re.sub(r"[^A-Za-z0-9]+", "-", target_language).strip("-").lower()[:20] or "translated"
        if original is not None:
            out = pymupdf.open()
            for pno in range(doc.page_count):
                if pno + 1 not in wanted:
                    continue
                r = original[pno].rect
                p = out.new_page(width=r.width * 2 + 24, height=r.height)
                p.show_pdf_page(pymupdf.Rect(0, 0, r.width, r.height), original, pno)
                p.show_pdf_page(pymupdf.Rect(r.width + 24, 0, r.width * 2 + 24, r.height), doc, pno)
                p.draw_line((r.width + 12, 12), (r.width + 12, r.height - 12), color=(0.8, 0.8, 0.8), width=0.5)
            original.close()
            result = save_doc(out, with_suffix(sf.name, f"-bilingual-{stem_lang}"))
            pages_out = out.page_count
            out.close()
        else:
            result = save_doc(doc, with_suffix(sf.name, f"-{stem_lang}"))
            pages_out = doc.page_count
        data: dict[str, Any] = {
            "blocks": len(blocks),
            "translated": len(blocks) - len(missing),
            "target_language": target_language,
            "bilingual": bilingual,
            "usage": usage.as_dict(),
        }
        return ToolResult(outputs=[file_out(result, pages_out)], data=data, warnings=warnings)
    finally:
        doc.close()
