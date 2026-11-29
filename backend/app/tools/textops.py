"""Text operations: find, find & replace, spell check and spelling corrections.

How a replacement works (there is no reflow in PDF, so this is glyph surgery):

1. ``page.get_text("rawdict")`` gives every character with its bounding box, baseline origin and the
   span (font, size, flags, colour, alpha) it belongs to. Lines of one block are joined with ``"\\n"``
   so a search can also hit text that wraps onto the next line; consecutive blocks whose lines
   continue each other (MuPDF sometimes splits one paragraph) are merged first.
2. Each match is redacted with a *transparent* redaction annotation that touches exactly the matched
   glyphs (see ``_redact_rects``). ``apply_redactions`` with ``PDF_REDACT_IMAGE_NONE`` /
   ``PDF_REDACT_LINE_ART_NONE`` deletes only those glyphs from the content stream; images, vector
   art and the rest of the text stay in place. Redaction annotations the user had already placed on
   the page are parked under a private subtype while this happens, so they are *not* applied.
3. The replacement is written at the original baseline origin and direction in the original font
   when the document embeds a reusable program for it that has every glyph (subset fonts get a
   Unicode cmap rebuilt from the text they already show), else an installed copy of the same family
   (see :mod:`app.fontmatch`), else a base-14 font
   picked from the original span's flags (serif / sans / mono, bold, italic), in the original size,
   colour and visibility (invisible OCR text stays invisible). When it is wider than the hole it
   shrinks (``shrink_to_fit``). Characters outside Latin-1 embed the base-14 face's full program
   (Nimbus), or a Unicode fallback; text no available font can draw is reported as unresolved and
   the original is left alone.
4. A match that spans two or more lines cannot be patched in place: the involved lines are redacted
   whole and re-typeset into their combined box with ``insert_textbox`` (reported as a warning).
"""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import pymupdf
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from .. import fontmatch
from ..pdfutil import file_out, open_pdf, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import StoredFile, store
from .edit import font_kwargs, hex_to_rgb, int_to_hex

router = APIRouter(prefix="/api/textops", tags=["textops"])

# ---- plan gating (merged into app.plans at import time) ------------------------------------

TOOL_TIERS: dict[str, str] = {
    "find": "free",
    "find-replace": "plus",
    "spell-check": "plus",
    "spell-check-fix": "plus",
}
TOOL_LABELS: dict[str, str] = {
    "find": "Find text",
    "find-replace": "Find and replace",
    "spell-check": "Spell check",
    "spell-check-fix": "Spelling corrections",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/textops/find"): "find",
    ("POST", "/api/textops/replace"): "find-replace",
    ("POST", "/api/textops/spellcheck"): "spell-check",
    ("POST", "/api/textops/spellcheck/fix"): "spell-check-fix",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = {"find", "spell-check"}
FEATURES: dict[str, list[str]] = {
    "plus": ["Find and replace text across a whole document, and spell check with one-click corrections"],
}

MIN_FONT_SIZE = 4.0
MAX_FIND_MATCHES = 10_000
MAX_MISSPELLINGS = 500
MAX_OCCURRENCES = 50
MAX_UNRESOLVED = 200
SPELL_LANGUAGES = ("en", "es", "fr", "pt", "de", "it", "ru", "ar", "nl", "eu", "lv", "fa")
_HELD_SUBTYPE = "/FolioHeldRedact"

# rawdict without ligature preservation: "ﬁ" comes back as "f" + "i" (same bbox), so searches match
# what the user types.
_RAW_FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP


# ---- request models --------------------------------------------------------------------------


class _Base(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = None
    password: str | None = None

    def fid(self) -> str:
        ids = list(self.file_ids or [])
        if self.file_id and self.file_id not in ids:
            ids.insert(0, self.file_id)
        if not ids:
            raise HTTPException(status_code=400, detail="Provide file_id")
        return ids[0]


class FindRequest(_Base):
    find: str = Field(min_length=1)
    regex: bool = False
    case_sensitive: bool = False
    whole_word: bool = False
    pages: str = "all"


class ReplaceRequest(FindRequest):
    replace: str = ""
    max_replacements: int | None = Field(default=None, ge=1)
    keep_font_size: bool = True
    shrink_to_fit: bool = True
    color: str | None = None


class Correction(BaseModel):
    """One spelling fix: by exact position (``rect`` in unrotated page points) or by word."""

    page: int | None = Field(default=None, ge=1, description="1-based page; omit with ``word`` to fix everywhere")
    word: str | None = None
    rect: list[float] | None = Field(default=None, min_length=4, max_length=4)
    replacement: str


_CORRECTION_LINE = re.compile(r"^(?:(?:p(?:age)?\s*)?(\d+)\s*:\s*)?(.+?)\s*(?:=>|->|→|=)\s*(.*?)\s*$", re.IGNORECASE)


def _parse_corrections(text: str) -> list[dict[str, Any]]:
    """``"teh = the"`` / ``"2: recieve -> receive"`` lines (one per correction) -> Correction dicts."""
    out: list[dict[str, Any]] = []
    for n, raw in enumerate(re.split(r"[\r\n;]+", text), start=1):
        line = raw.strip()
        if not line:
            continue
        m = _CORRECTION_LINE.match(line)
        if not m or not m.group(2).strip():
            raise ValueError(f"Correction {n} ('{line}') must look like 'wrong = right' or '2: wrong = right'")
        item: dict[str, Any] = {"word": m.group(2).strip(), "replacement": m.group(3)}
        if m.group(1):
            item["page"] = int(m.group(1))
        out.append(item)
    return out


class FixRequest(_Base):
    corrections: list[Correction] = Field(
        min_length=1,
        description="Correction objects, or text with one 'wrong = right' (or '2: wrong = right') per line",
    )
    case_sensitive: bool = False
    match_case: bool = Field(default=True, description="Capitalise a lowercase replacement like the word it fixes")
    keep_font_size: bool = True
    shrink_to_fit: bool = True
    color: str | None = None

    @field_validator("corrections", mode="before")
    @classmethod
    def _text_corrections(cls, v: Any) -> Any:
        return _parse_corrections(v) if isinstance(v, str) else v


class SpellRequest(_Base):
    language: str = "en"
    ignore_words: list[str] | str | None = None
    pages: str = "all"
    ignore_uppercase: bool = True
    ignore_capitalized: bool = False
    max_suggestions: int = Field(default=5, ge=1, le=10)


# ---- text model ------------------------------------------------------------------------------


@dataclass
class _Span:
    font: str
    size: float
    flags: int
    color: int
    alpha: int = 255  # 0 for invisible text (render mode 3, e.g. an OCR layer)


@dataclass
class _Char:
    c: str
    bbox: pymupdf.Rect
    origin: pymupdf.Point
    span: _Span


@dataclass
class _Line:
    chars: list[_Char]
    direction: tuple[float, float]
    text: str = ""

    def rect(self, start: int | None = None, end: int | None = None) -> pymupdf.Rect:
        boxes = [ch.bbox for ch in self.chars[start:end]]
        if not boxes:
            return pymupdf.Rect()
        return pymupdf.Rect(
            min(b.x0 for b in boxes), min(b.y0 for b in boxes), max(b.x1 for b in boxes), max(b.y1 for b in boxes)
        )

    def size(self) -> float:
        return max(self.chars[0].span.size, 1.0)


@dataclass
class _Block:
    lines: list[_Line]
    text: str = ""  # lines joined with "\n"
    offsets: list[int] = field(default_factory=list)  # start offset of each line in ``text``

    def index(self) -> None:
        self.offsets, pos = [], 0
        for line in self.lines:
            self.offsets.append(pos)
            pos += len(line.text) + 1
        self.text = "\n".join(line.text for line in self.lines)

    def locate(self, pos: int) -> tuple[int, int]:
        """Offset in ``text`` -> (line index, char index in that line)."""
        li = 0
        for i, off in enumerate(self.offsets):
            if off <= pos:
                li = i
        return li, pos - self.offsets[li]


def _adjacent(a: _Line, b: _Line) -> bool:
    """Whether ``b`` is the next line after ``a`` in the same paragraph (works for any writing angle).

    The line advance is measured along the normal of the writing direction (down for horizontal text,
    to the right for text rotated 90°, ...), and the two lines must overlap along the direction.
    """
    (dx, dy), (ex, ey) = a.direction, b.direction
    if dx * ex + dy * ey < 0.99:
        return False
    nx, ny = -dy, dx
    ra, rb = a.rect(), b.rect()
    ca, cb = (ra.tl + ra.br) / 2, (rb.tl + rb.br) / 2
    size = max(a.size(), b.size())
    perp = (cb.x - ca.x) * nx + (cb.y - ca.y) * ny
    if not size * 0.3 < perp < size * 2.6:
        return False

    def extent(r: pymupdf.Rect) -> tuple[float, float]:
        vals = [p.x * dx + p.y * dy for p in (r.tl, r.tr, r.bl, r.br)]
        return min(vals), max(vals)

    (a0, a1), (b0, b1) = extent(ra), extent(rb)
    return min(a1, b1) > max(a0, b0)


def _extract(page: pymupdf.Page) -> list[_Block]:
    """Character-level text model of a page, in unrotated page coordinates."""
    blocks: list[_Block] = []
    raw = page.get_text("rawdict", flags=_RAW_FLAGS)
    for b in raw.get("blocks", []):
        if b.get("type", 0) != 0:
            continue
        lines: list[_Line] = []
        for ln in b.get("lines", []):
            chars: list[_Char] = []
            for sp in ln.get("spans", []):
                span = _Span(
                    font=str(sp.get("font", "")),
                    size=float(sp.get("size", 0) or 0),
                    flags=int(sp.get("flags", 0)),
                    color=int(sp.get("color", 0)),
                    alpha=int(sp.get("alpha", 255)),
                )
                for ch in sp.get("chars", []):
                    c = ch.get("c", "")
                    if not c:
                        continue
                    chars.append(_Char(c, pymupdf.Rect(ch["bbox"]), pymupdf.Point(ch["origin"]), span))
            if not chars:
                continue
            line = _Line(chars, tuple(ln.get("dir", (1.0, 0.0))))
            line.text = "".join(ch.c for ch in chars)
            lines.append(line)
        if not lines:
            continue
        # MuPDF splits some paragraphs (notably rotated ones) into several blocks: re-join them so
        # a phrase that wraps over the split is still found.
        if blocks and _adjacent(blocks[-1].lines[-1], lines[0]):
            blocks[-1].lines.extend(lines)
        else:
            blocks.append(_Block(lines))
    for blk in blocks:
        blk.index()
    return blocks


# ---- matching --------------------------------------------------------------------------------


def _compile(find: str, regex: bool, case_sensitive: bool, whole_word: bool) -> re.Pattern:
    if regex:
        body = find
    else:
        # A run of whitespace matches any run of spaces or the line break between two wrapped lines
        # (PDF producers often emit double spaces, and a phrase may wrap).
        parts = re.split(r"(\s+)", find)
        body = "".join(r"[ \t\n]+" if p.isspace() else re.escape(p) for p in parts if p)
    if whole_word:
        body = rf"(?<!\w)(?:{body})(?!\w)"
    # Lines of a paragraph are joined with "\n", so MULTILINE makes ^ and $ match per line.
    flags = re.UNICODE | re.MULTILINE | (0 if case_sensitive else re.IGNORECASE)
    try:
        return re.compile(body, flags)
    except re.error as e:
        raise HTTPException(status_code=400, detail=f"Invalid regular expression: {e}") from e


def _pages(spec: str | None, page_count: int) -> list[int]:
    try:
        return parse_page_spec(spec or "all", page_count)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


def _rect_list(r: pymupdf.Rect) -> list[float]:
    return [round(v, 2) for v in (r.x0, r.y0, r.x1, r.y1)]


def _short(text: str, n: int = 40) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= n else text[: n - 1] + "…"


def _match_rect(blk: _Block, start: int, end: int) -> pymupdf.Rect:
    """Union of the character boxes covered by ``text[start:end]`` (may span lines)."""
    l0, c0 = blk.locate(start)
    l1, c1 = blk.locate(end - 1)
    r = pymupdf.Rect()
    for li in range(l0, l1 + 1):
        a = c0 if li == l0 else 0
        b = c1 + 1 if li == l1 else None
        r |= blk.lines[li].rect(a, b)
    return r


def _spans_lines(blk: _Block, start: int, end: int) -> tuple[int, int] | None:
    """(first line, last line) of a match, or None when the match joins lines that are not wrapped text."""
    l0, _ = blk.locate(start)
    l1, _ = blk.locate(end - 1)
    for li in range(l0, l1):
        if not _adjacent(blk.lines[li], blk.lines[li + 1]):
            return None
    return l0, l1


_JOINED_REASON = "the match joins text from separate lines or columns that are not one paragraph"


def _context(text: str, start: int, end: int, pad: int = 40) -> str:
    a, b = max(0, start - pad), min(len(text), end + pad)
    s = text[a:b].replace("\n", " ")
    return ("…" if a > 0 else "") + s + ("…" if b < len(text) else "")


@router.post("/find", response_model=ToolResult)
def find(req: FindRequest):
    """Locate text. Rects are PDF points in unrotated page space; pages are 1-based."""
    pat = _compile(req.find, req.regex, req.case_sensitive, req.whole_word)
    doc = open_pdf(req.fid(), req.password)
    matches: list[dict[str, Any]] = []
    truncated = False
    try:
        for pno in _pages(req.pages, doc.page_count):
            for blk in _extract(doc[pno]):
                for m in pat.finditer(blk.text):
                    if m.end() <= m.start():
                        continue
                    span = _spans_lines(blk, m.start(), m.end())
                    if span is None:
                        continue
                    if len(matches) >= MAX_FIND_MATCHES:
                        truncated = True
                        break
                    l0, l1 = span
                    matches.append(
                        {
                            "page": pno + 1,
                            "text": m.group(0).replace("\n", " "),
                            "context": _context(blk.text, m.start(), m.end()),
                            "rect": _rect_list(_match_rect(blk, m.start(), m.end())),
                            "lines": l1 - l0 + 1,
                        }
                    )
                if truncated:
                    break
            if truncated:
                break
    finally:
        doc.close()
    data: dict[str, Any] = {"total": len(matches), "matches": matches}
    if truncated:
        data["truncated"] = True
    warnings = [f"Stopped after {MAX_FIND_MATCHES} matches"] if truncated else []
    return ToolResult(outputs=[], data=data, warnings=warnings)


# ---- fonts -----------------------------------------------------------------------------------


@dataclass
class _Edit:
    block: int
    start: int
    end: int
    text: str


@dataclass
class _Style:
    keep_font_size: bool = True
    shrink_to_fit: bool = True
    color: tuple[float, float, float] | None = None


@dataclass
class _FontChoice:
    kwargs: dict[str, Any]  # fontname / fontfile for insert_text
    font: pymupdf.Font  # for measuring
    embed: bytes | None = None  # font program to register on the page under kwargs["fontname"]


def _base14(span: _Span) -> str:
    """Closest base-14 font to the span: family from flags/name, plus bold and italic variants."""
    return fontmatch.base14_for(span.font, span.flags)


_BASE14_NAMES = re.compile(r"(?i)^(helvetica|arial|times|courier|symbol|zapfdingbats)")


class _PageFonts:
    """The original fonts of a page's spans, for reuse by replacements (see :mod:`app.fontmatch`)."""

    def __init__(self, page: pymupdf.Page, fonts: fontmatch.EmbeddedFonts) -> None:
        self.table = fontmatch.page_font_table(page)
        self.fonts = fonts

    def preload(self, spans: list[_Span]) -> None:
        """Read the embedded programs before redactions remove the glyphs they are rebuilt from."""
        for sp in spans:
            entry = fontmatch.lookup_font(self.table, sp.font)
            if entry and entry[1] in fontmatch.REUSABLE_FONT_EXTS:
                self.fonts.load(entry[0])

    def choose(self, text: str, span: _Span) -> _FontChoice | None:
        """The span's own embedded font, or an installed copy of its family, when it draws ``text``."""
        visible = "".join(c for c in text if not c.isspace())
        if not visible:
            return None
        entry = fontmatch.lookup_font(self.table, span.font)
        if entry is None:
            return None
        xref, ext, _ftype = entry
        if ext in fontmatch.REUSABLE_FONT_EXTS:
            lf = self.fonts.load(xref)
            if lf is not None and not fontmatch.missing_glyphs(lf.font, visible):
                return _FontChoice({"fontname": f"FolioE{xref}"}, lf.font, embed=lf.buffer)
        elif _BASE14_NAMES.match(fontmatch.strip_subset(span.font)):
            return None  # a standard font that is not embedded: the base-14 face is the right match
        sub = self.fonts.substitute(xref, visible, span.flags)
        if sub is None:
            return None
        tag = re.sub(r"[^A-Za-z0-9]", "", sub.label)[:18] + ("B" if sub.bold else "") + ("I" if sub.italic else "")
        return _FontChoice({"fontname": f"FolioM{tag}"}, sub.font, embed=sub.font.buffer)


@lru_cache(maxsize=32)
def _font(name: str | None = None, fontfile: str | None = None) -> pymupdf.Font:
    return pymupdf.Font(fontfile=fontfile) if fontfile else pymupdf.Font(name)


def _is_rtl(ch: str) -> bool:
    o = ord(ch)
    return 0x0590 <= o <= 0x08FF or 0xFB1D <= o <= 0xFDFF or 0xFE70 <= o <= 0xFEFF


def _choose_font(text: str, base: str) -> _FontChoice | str:
    """A font that can draw every character of ``text``, or the reason none can.

    Non-embedded base-14 fonts only encode Latin-1, so other characters use the same face's full
    program (embedded), then a Unicode fallback. Right-to-left scripts are refused: ``insert_text``
    does not shape or reorder them, so the result would be wrong.
    """
    visible = [c for c in text if not c.isspace()]
    if any(_is_rtl(c) for c in visible):
        return "right-to-left text cannot be shaped in place"
    if all(ord(c) <= 0xFF for c in text):
        return _FontChoice({"fontname": base}, _font(base))
    face = _font(base)
    if all(face.has_glyph(ord(c)) for c in visible):
        return _FontChoice({"fontname": f"FolioT{base}"}, face, embed=face.buffer)
    fk = font_kwargs(text, base)
    fallback = _font(fontfile=fk["fontfile"]) if "fontfile" in fk else _font(fk["fontname"])
    missing = "".join(dict.fromkeys(c for c in visible if not fallback.has_glyph(ord(c))))
    if missing:
        return f"no available font has glyphs for {ascii(missing[:8])}"
    return _FontChoice(fk, fallback)


def _visibility(span: _Span) -> dict[str, Any]:
    """Keep invisible (OCR layer) text invisible and semi-transparent text semi-transparent."""
    if span.alpha <= 0:
        return {"render_mode": 3}
    if span.alpha < 255:
        return {"fill_opacity": round(span.alpha / 255, 3)}
    return {}


def _rgb(span: _Span, style: _Style) -> tuple[float, float, float]:
    if style.color is not None:
        return style.color
    return hex_to_rgb(int_to_hex(span.color)) or (0, 0, 0)


def _fit_size(text: str, fc: _FontChoice, span: _Span, avail: float, style: _Style, warnings: list[str]) -> float:
    """Font size for ``text`` in a hole ``avail`` points wide, honouring keep_font_size / shrink_to_fit."""
    size = span.size or 10.0
    width = fc.font.text_length(text, fontsize=size)
    if width <= 0:
        return size
    if not style.keep_font_size:
        # Fill the hole: grow or shrink so the text is exactly as wide as the original run.
        return max(MIN_FONT_SIZE, min(size * avail / width, size * 1.5))
    if width > avail + 0.5:
        if style.shrink_to_fit:
            fitted = max(MIN_FONT_SIZE, size * avail / width)
            if fc.font.text_length(text, fontsize=fitted) > avail + 0.5:
                warnings.append(f"'{_short(text)}' is still wider than the original text at {MIN_FONT_SIZE:g} pt")
            return fitted
        warnings.append(f"'{_short(text)}' is wider than the original text and may overlap what follows")
    return size


def _morph(line: _Line, origin: pymupdf.Point):
    dx, dy = line.direction
    angle = -math.degrees(math.atan2(dy, dx))
    if abs(angle) < 0.01:
        return None
    return (origin, pymupdf.Matrix(angle))


def _hole_width(line: _Line, start: int, end: int) -> float:
    """Length of the matched run along the line's writing direction."""
    dx, dy = line.direction
    if abs(dx) > 0.999 or abs(dy) > 0.999:
        r = line.rect(start, end)
        return r.width if abs(dx) >= abs(dy) else r.height
    a, b = line.chars[start], line.chars[end - 1]
    adv = b.span.size * 0.5 if b.c.isspace() else max(b.bbox.width, b.bbox.height) * 0.6
    return math.hypot(b.origin.x - a.origin.x, b.origin.y - a.origin.y) + adv


def _redact_rects(line: _Line, start: int | None = None, end: int | None = None) -> list[pymupdf.Rect]:
    """Redaction rects that touch exactly a run of glyphs.

    MuPDF removes every glyph whose box overlaps a redaction, and line boxes (ascender to descender)
    of tightly set paragraphs overlap their neighbours. For horizontal or vertical text a band
    around the glyphs' centre line, slightly inset at the ends, hits every matched glyph but never
    the lines above and below or the characters touching the run. Text at any other angle has
    axis-aligned glyph boxes that overlap each other, so each glyph gets a tiny square at its centre.
    """
    dx, dy = line.direction
    if abs(dx) > 0.999 or abs(dy) > 0.999:
        r = line.rect(start, end)
        if abs(dx) >= abs(dy):
            c, d, ins = (r.y0 + r.y1) / 2, r.height * 0.12, min(0.3, r.width * 0.05)
            return [pymupdf.Rect(r.x0 + ins, c - d, r.x1 - ins, c + d)]
        c, d, ins = (r.x0 + r.x1) / 2, r.width * 0.12, min(0.3, r.height * 0.05)
        return [pymupdf.Rect(c - d, r.y0 + ins, c + d, r.y1 - ins)]
    out = []
    for ch in line.chars[start:end]:
        ctr = (ch.bbox.tl + ch.bbox.br) / 2
        h = max(0.25, ch.span.size * 0.03)
        out.append(pymupdf.Rect(ctr.x - h, ctr.y - h, ctr.x + h, ctr.y + h))
    return out


# ---- replacement engine ------------------------------------------------------------------------


def _hold_redactions(page: pymupdf.Page) -> list[int]:
    """Park the page's pending Redact annotations so ``apply_redactions`` leaves them alone."""
    xrefs = [a.xref for a in page.annots(types=[pymupdf.PDF_ANNOT_REDACT])]
    for x in xrefs:
        page.parent.xref_set_key(x, "Subtype", _HELD_SUBTYPE)
    return xrefs


def _release_redactions(doc: pymupdf.Document, xrefs: list[int]) -> None:
    for x in xrefs:
        doc.xref_set_key(x, "Subtype", "/Redact")


def _add_redactions(page: pymupdf.Page, rects: list[pymupdf.Rect]) -> None:
    """One transparent Redact annotation whose /QuadPoints hold every rect (unrotated page space).

    ``add_redact_annot`` per rect costs O(annotations) each, which is quadratic on dense pages;
    MuPDF redacts by the quads when they are present, so one annotation does the same job.
    """
    rot = page.rotation
    if rot:
        page.set_rotation(0)
    to_pdf = ~page.transformation_matrix  # unrotated page space -> PDF user space
    if rot:
        page.set_rotation(rot)
    union = pymupdf.Rect()
    nums: list[float] = []
    for r in rects:
        union |= r
        q = r.quad * to_pdf
        for p in (q.ul, q.ur, q.ll, q.lr):
            nums += [p.x, p.y]
    annot = page.add_redact_annot(union, fill=False, cross_out=False)
    page.parent.xref_set_key(annot.xref, "QuadPoints", "[" + " ".join(f"{v:.3f}" for v in nums) + "]")


def _apply_edits(
    page: pymupdf.Page,
    blocks: list[_Block],
    edits: list[_Edit],
    style: _Style,
    pno: int,
    fonts: fontmatch.EmbeddedFonts | None = None,
) -> tuple[int, list[dict[str, Any]], list[str]]:
    """Redact the edited runs, then write their replacements. Returns (applied, unresolved, warnings).

    ``fonts`` (one per document) lets replacements reuse the original embedded fonts."""
    warnings: list[str] = []
    pf = _PageFonts(page, fonts) if fonts is not None else None

    def choose(text: str, span: _Span) -> _FontChoice | str:
        if any(_is_rtl(c) for c in text if not c.isspace()):
            return "right-to-left text cannot be shaped in place"
        own = pf.choose(text, span) if pf is not None else None
        return own if own is not None else _choose_font(text, _base14(span))

    if pf is not None:
        pf.preload([ch.span for e in edits for ch in _edit_chars(blocks[e.block], e)])
    unresolved: list[dict[str, Any]] = []
    precise: list[tuple[_Line, int, int, str, _FontChoice | None]] = []
    # block, first line, last line, new text, count, font
    fallbacks: list[tuple[_Block, int, int, str, int, _FontChoice]] = []

    by_block: dict[int, list[_Edit]] = {}
    for e in edits:
        by_block.setdefault(e.block, []).append(e)

    for bi, items in by_block.items():
        blk = blocks[bi]
        items.sort(key=lambda e: e.start)
        # Line ranges that need the whole-line fallback (matches crossing a line break).
        groups: list[list[int]] = []
        for e in items:
            l0, _ = blk.locate(e.start)
            l1, _ = blk.locate(e.end - 1)
            if l1 > l0:
                groups.append([l0, l1])
        groups.sort()
        merged: list[list[int]] = []
        for g in groups:
            if merged and g[0] <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], g[1])
            else:
                merged.append(g)
        for e in items:
            l0, c0 = blk.locate(e.start)
            l1, c1 = blk.locate(e.end - 1)
            if any(g[0] <= l0 <= g[1] for g in merged):
                continue  # handled by the fallback re-typeset below
            line = blk.lines[l0]
            fc: _FontChoice | str | None = choose(e.text, line.chars[c0].span) if e.text else None
            if isinstance(fc, str):
                unresolved.append({"page": pno + 1, "text": line.text[c0 : c1 + 1], "reason": fc})
                continue
            precise.append((line, c0, c1 + 1, e.text, fc))
        for g0, g1 in merged:
            a, b = blk.offsets[g0], blk.offsets[g1] + len(blk.lines[g1].text)
            inside = [e for e in items if a <= e.start and e.end <= b]
            out, pos = [], a
            for e in inside:
                out.append(blk.text[pos : e.start])
                out.append(e.text)
                pos = e.end
            out.append(blk.text[pos:b])
            new_text = " ".join("".join(out).split("\n"))
            original = blk.text[a:b].replace("\n", " ")
            fc = choose(new_text, blk.lines[g0].chars[0].span)
            if isinstance(fc, str):
                for e in inside:
                    unresolved.append({"page": pno + 1, "text": _short(blk.text[e.start : e.end], 80), "reason": fc})
                continue
            fallbacks.append((blk, g0, g1, new_text, len(inside), fc))
            warnings.append(f'Page {pno + 1}: a match spanned {g1 - g0 + 1} lines; re-typeset "{_short(original, 60)}"')

    if not precise and not fallbacks:
        return 0, unresolved, warnings

    # 1) transparent redactions over exactly the glyphs we replace; the user's own pending
    #    redactions are parked so they are not applied as a side effect
    doc = page.parent
    held = _hold_redactions(page)
    try:
        rects = [r for line, s, e, _text, _fc in precise for r in _redact_rects(line, s, e)]
        for blk, g0, g1, *_rest in fallbacks:
            for li in range(g0, g1 + 1):
                rects += _redact_rects(blk.lines[li])
        _add_redactions(page, rects)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
    finally:
        _release_redactions(doc, held)

    applied = 0
    embedded: set[str] = set()

    def register(fc: _FontChoice) -> None:
        name = fc.kwargs["fontname"]
        if fc.embed is not None and name not in embedded:
            page.insert_font(fontname=name, fontbuffer=fc.embed)
            embedded.add(name)

    # 2) in-place replacements at the original baseline, written as one content stream
    shape = page.new_shape()
    for line, s, e, text, fc in precise:
        applied += 1
        if not text or fc is None:
            continue
        first = line.chars[s]
        span = first.span
        size = _fit_size(text, fc, span, _hole_width(line, s, e), style, warnings)
        try:
            register(fc)
            shape.insert_text(
                first.origin,
                text,
                fontsize=size,
                color=_rgb(span, style),
                morph=_morph(line, first.origin),
                **_visibility(span),
                **fc.kwargs,
            )
        except Exception as ex:  # noqa: BLE001
            applied -= 1
            unresolved.append({"page": pno + 1, "text": line.text[s:e], "reason": f"could not write replacement: {ex}"})
    shape.commit()

    # 3) whole-line fallback: re-typeset the involved lines into their combined box
    for blk, g0, g1, text, n, fc in fallbacks:
        box = pymupdf.Rect()
        for li in range(g0, g1 + 1):
            box |= blk.lines[li].rect()
        span = blk.lines[g0].chars[0].span
        register(fc)
        size = span.size or 10.0
        kw = {"color": _rgb(span, style), "align": 0, **_visibility(span), **fc.kwargs}
        box = pymupdf.Rect(box.x0, box.y0 - size * 0.15, box.x1 + size * 0.5, box.y1 + size * 0.4)
        rc = -1.0
        while True:
            rc = page.insert_textbox(box, text, fontsize=size, **kw)
            if rc >= 0 or not style.shrink_to_fit or size - 0.5 < MIN_FONT_SIZE:
                break
            size -= 0.5
        if rc < 0:
            # Last resort: let it run past the bottom of the box rather than lose the text.
            tall = pymupdf.Rect(box.x0, box.y0, box.x1, box.y1 + size * 3)
            if page.insert_textbox(tall, text, fontsize=size, **kw) < 0:
                unresolved.append({"page": pno + 1, "text": _short(text, 80), "reason": "re-typeset text did not fit"})
                continue
            warnings.append(f"Page {pno + 1}: re-typeset text overflowed its lines")
        applied += n
    return applied, unresolved, warnings


def _edit_chars(blk: _Block, e: _Edit) -> list[_Char]:
    """The characters an edit replaces (first one of each line it touches)."""
    l0, c0 = blk.locate(e.start)
    l1, _ = blk.locate(max(e.start, e.end - 1))
    out = [blk.lines[l0].chars[min(c0, len(blk.lines[l0].chars) - 1)]]
    out += [blk.lines[li].chars[0] for li in range(l0 + 1, l1 + 1) if blk.lines[li].chars]
    return out


def _style_of(req: ReplaceRequest | FixRequest) -> _Style:
    try:
        color = hex_to_rgb(req.color) if req.color else None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return _Style(req.keep_font_size, req.shrink_to_fit, color)


def _save(doc: pymupdf.Document, name: str, password: str | None, warnings: list[str]) -> StoredFile:
    """Save the result, keeping password protection when the input needed a password to open."""
    encrypted = bool((doc.metadata or {}).get("encryption"))
    if encrypted and doc.needs_pass and password:
        warnings.append("The output is protected (AES-256) with the password you supplied")
        return save_doc(
            doc,
            name,
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=password,
            owner_pw=password,
            permissions=doc.permissions,
        )
    if encrypted:
        warnings.append("The input's permission restrictions were not carried over; re-apply them with Protect")
    return save_doc(doc, name)


def _cap_unresolved(unresolved: list[dict[str, Any]], warnings: list[str]) -> list[dict[str, Any]]:
    if len(unresolved) > MAX_UNRESOLVED:
        warnings.append(f"{len(unresolved)} matches could not be replaced; showing the first {MAX_UNRESOLVED}")
        return unresolved[:MAX_UNRESOLVED]
    return unresolved


@router.post("/replace", response_model=ToolResult)
def replace(req: ReplaceRequest):
    """Find & replace. Matched glyphs are redacted and the replacement is drawn in a matching font."""
    pat = _compile(req.find, req.regex, req.case_sensitive, req.whole_word)
    style = _style_of(req)
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    fonts = fontmatch.EmbeddedFonts(doc)
    total = 0
    touched: list[int] = []
    unresolved: list[dict[str, Any]] = []
    warnings: list[str] = []
    budget = req.max_replacements
    try:
        for pno in _pages(req.pages, doc.page_count):
            if budget is not None and budget <= 0:
                break
            page = doc[pno]
            blocks = _extract(page)
            edits: list[_Edit] = []
            for bi, blk in enumerate(blocks):
                for m in pat.finditer(blk.text):
                    if m.end() <= m.start():
                        continue
                    if budget is not None and len(edits) >= budget:
                        break
                    if _spans_lines(blk, m.start(), m.end()) is None:
                        unresolved.append({"page": pno + 1, "text": _short(m.group(0), 80), "reason": _JOINED_REASON})
                        continue
                    try:
                        new = m.expand(req.replace) if req.regex else req.replace
                    except (re.error, IndexError) as e:
                        raise HTTPException(status_code=400, detail=f"Invalid replacement: {e}") from e
                    edits.append(_Edit(bi, m.start(), m.end(), new))
            if not edits:
                continue
            n, unres, warns = _apply_edits(page, blocks, edits, style, pno, fonts)
            total += n
            if budget is not None:
                budget -= len(edits)
            unresolved.extend(unres)
            warnings.extend(warns)
            if n:
                touched.append(pno + 1)
        if total == 0 and not unresolved:
            raise HTTPException(status_code=404, detail=f"'{_short(req.find, 80)}' was not found in the selected pages")
        if total == 0:
            reasons = "; ".join(dict.fromkeys(u["reason"] for u in unresolved))
            raise HTTPException(status_code=422, detail=f"No match could be replaced: {reasons}")
        sf = _save(doc, with_suffix(store.get(fid).name, "-replaced"), req.password, warnings)
        page_count = doc.page_count
    finally:
        doc.close()
    data = {"replacements": total, "pages": touched, "unresolved": _cap_unresolved(unresolved, warnings)}
    return ToolResult(outputs=[file_out(sf, page_count)], data=data, warnings=warnings)


# ---- spell check -----------------------------------------------------------------------------


@lru_cache(maxsize=4)
def _checker(language: str):
    from spellchecker import SpellChecker

    try:
        return SpellChecker(language=language, distance=2)
    except ValueError as e:
        raise HTTPException(
            status_code=400, detail=f"Unsupported language '{language}'. Available: {', '.join(SPELL_LANGUAGES)}"
        ) from e


# SpellChecker instances are cached and shared between threadpool requests, and suggestions need
# their (mutable) edit distance set per word.
_SPELL_LOCK = threading.Lock()
_TOKEN = re.compile(r"\S+")
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)
_APOSTROPHES = "'’‘`´"


def _ignore_list(v: list[str] | str | None) -> set[str]:
    if not v:
        return set()
    items = v if isinstance(v, list) else re.split(r"[\s,;]+", v)
    return {w.strip().lower() for w in items if w and w.strip()}


def _line_words(text: str) -> list[tuple[int, int, str]]:
    """(start, end, word) of the words worth checking in one line of text.

    Tokens are split at punctuation, so "well-knwon" yields "well" and "knwon" with their own
    positions. E-mail addresses, URLs and anything containing digits are skipped.
    """
    out = []
    for tok in _TOKEN.finditer(text):
        t = tok.group()
        low = t.lower()
        if "@" in t or "://" in t or low.startswith("www."):
            continue
        for w in _WORD.finditer(t):
            word = w.group()
            if len(word) < 2 or any(ch.isdigit() for ch in word):
                continue
            out.append((tok.start() + w.start(), tok.start() + w.end(), word))
    return out


def _suggestions(spell, word: str, limit: int) -> list[str]:
    with _SPELL_LOCK:
        spell.distance = 1 if len(word) > 12 else 2
        cands = spell.candidates(word) or set()
        best = spell.correction(word)
        ranked = sorted((c for c in cands if c != word.lower()), key=lambda c: -spell.word_usage_frequency(c))
    if best and best != word.lower() and best in ranked:
        ranked.remove(best)
        ranked.insert(0, best)
    return ranked[:limit]


@router.post("/spellcheck", response_model=ToolResult)
def spellcheck(req: SpellRequest):
    """List misspelled words with positions and suggestions (pyspellchecker word-frequency dictionaries).

    Each ``rect`` covers exactly the misspelled word (not the whole hyphenated token), so it can be
    passed straight back to ``/spellcheck/fix``.
    """
    lang = (req.language or "en").strip().lower()
    spell = _checker(lang)
    ignore = _ignore_list(req.ignore_words)
    doc = open_pdf(req.fid(), req.password)
    occurrences: dict[str, dict[str, Any]] = {}
    words_checked = 0
    try:
        for pno in _pages(req.pages, doc.page_count):
            seen_on_page: list[tuple[str, pymupdf.Rect]] = []
            for blk in _extract(doc[pno]):
                for line in blk.lines:
                    for a, b, w in _line_words(line.text):
                        if w.lower() in ignore:
                            continue
                        if req.ignore_uppercase and w.isupper():
                            continue
                        if req.ignore_capitalized and w[:1].isupper() and w[1:].islower():
                            continue
                        seen_on_page.append((w, line.rect(a, b)))
            words_checked += len(seen_on_page)
            unknown = spell.unknown({w for w, _ in seen_on_page})
            for w, rect in seen_on_page:
                if w.lower() not in unknown:
                    continue
                entry = occurrences.get(w.lower())
                if entry is None:
                    if len(occurrences) >= MAX_MISSPELLINGS:
                        continue
                    entry = occurrences[w.lower()] = {
                        "word": w,
                        "page": pno + 1,
                        "rect": _rect_list(rect),
                        "count": 0,
                        "suggestions": [],
                        "occurrences": [],
                    }
                entry["count"] += 1
                if len(entry["occurrences"]) < MAX_OCCURRENCES:
                    entry["occurrences"].append({"page": pno + 1, "rect": _rect_list(rect)})
    finally:
        doc.close()
    for key, entry in occurrences.items():
        entry["suggestions"] = _suggestions(spell, key, req.max_suggestions)
    misspellings = list(occurrences.values())
    warnings = []
    if len(occurrences) >= MAX_MISSPELLINGS:
        warnings.append(f"Showing the first {MAX_MISSPELLINGS} distinct misspellings")
    data = {
        "language": lang,
        "words_checked": words_checked,
        "misspelled": len(misspellings),
        "misspellings": misspellings,
    }
    return ToolResult(outputs=[], data=data, warnings=warnings)


def _is_word_char(c: str) -> bool:
    return c.isalnum() or c in _APOSTROPHES


def _word_at(blk: _Block, rect: pymupdf.Rect, expected: str | None, case_sensitive: bool) -> tuple[int, int] | None:
    """(start, end) in ``blk.text`` of the word under ``rect``.

    With ``expected``, the occurrence of that word overlapping ``rect`` the most (so a rect that
    covers a whole hyphenated token still finds the right part); otherwise the word containing the
    character with the largest overlap.
    """
    if expected:
        best, best_area = None, 0.0
        for m in _compile(expected, False, case_sensitive, True).finditer(blk.text):
            area = (_match_rect(blk, m.start(), m.end()) & rect).get_area()
            if area > best_area:
                best, best_area = (m.start(), m.end()), area
        return best
    hit, hit_area = None, 0.0
    for li, line in enumerate(blk.lines):
        for ci, ch in enumerate(line.chars):
            inter = ch.bbox & rect
            if not inter.is_empty and inter.get_area() > hit_area:
                hit, hit_area = (li, ci), inter.get_area()
    if hit is None:
        return None
    li, ci = hit
    text = blk.lines[li].text
    if not _is_word_char(text[ci]):
        return None
    a = ci
    while a > 0 and _is_word_char(text[a - 1]):
        a -= 1
    b = ci + 1
    while b < len(text) and _is_word_char(text[b]):
        b += 1
    return blk.offsets[li] + a, blk.offsets[li] + b


def _match_case(found: str, replacement: str) -> str:
    """Give a lowercase replacement the capitalisation of the word it replaces ("Teh" -> "The")."""
    if not replacement or replacement != replacement.lower() or not any(c.isalpha() for c in found):
        return replacement
    if len(found) > 1 and found.isupper():
        return replacement.upper()
    if found[:1].isupper():
        return replacement[:1].upper() + replacement[1:]
    return replacement


@router.post("/spellcheck/fix", response_model=ToolResult)
def spellcheck_fix(req: FixRequest):
    """Apply spelling corrections (by position or by word) with the find & replace mechanics."""
    style = _style_of(req)
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    fonts = fontmatch.EmbeddedFonts(doc)
    total = 0
    touched: list[int] = []
    unresolved: list[dict[str, Any]] = []
    warnings: list[str] = []

    def fixed(found: str, c: Correction) -> str:
        return _match_case(found, c.replacement) if req.match_case else c.replacement

    try:
        for c in req.corrections:
            if c.page is not None and c.page > doc.page_count:
                raise HTTPException(status_code=400, detail=f"Page {c.page} does not exist")
            if not c.word and c.rect is None:
                raise HTTPException(status_code=400, detail="Each correction needs a word or a rect")
            if c.rect is not None and c.page is None:
                raise HTTPException(status_code=400, detail="A rect correction needs its page")
        pages = sorted({c.page - 1 for c in req.corrections if c.page is not None})
        if any(c.page is None for c in req.corrections):
            pages = list(range(doc.page_count))
        for pno in pages:
            page = doc[pno]
            blocks = _extract(page)
            edits: list[_Edit] = []
            taken: set[tuple[int, int, int]] = set()
            for c in req.corrections:
                if c.page is not None and c.page - 1 != pno:
                    continue
                if c.rect is not None:
                    rect = pymupdf.Rect(*c.rect)
                    hit = None
                    for bi, blk in enumerate(blocks):
                        pos = _word_at(blk, rect, c.word, req.case_sensitive)
                        if pos is not None:
                            hit = (bi, *pos)
                            break
                    if hit is None:
                        reason = f"'{c.word}' is not at that position" if c.word else "no word at that position"
                        unresolved.append({"page": pno + 1, "text": c.word or "", "reason": reason})
                        continue
                    bi, s, e = hit
                    if hit not in taken:
                        taken.add(hit)
                        edits.append(_Edit(bi, s, e, fixed(blocks[bi].text[s:e], c)))
                    continue
                pat = _compile(c.word or "", False, req.case_sensitive, True)
                for bi, blk in enumerate(blocks):
                    for m in pat.finditer(blk.text):
                        key = (bi, m.start(), m.end())
                        if m.end() > m.start() and key not in taken:
                            taken.add(key)
                            edits.append(_Edit(bi, m.start(), m.end(), fixed(m.group(0), c)))
            if not edits:
                continue
            n, unres, warns = _apply_edits(page, blocks, edits, style, pno, fonts)
            total += n
            unresolved.extend(unres)
            warnings.extend(warns)
            if n:
                touched.append(pno + 1)
        if total == 0:
            raise HTTPException(status_code=404, detail="None of the corrections matched the document text")
        sf = _save(doc, with_suffix(store.get(fid).name, "-corrected"), req.password, warnings)
        page_count = doc.page_count
    finally:
        doc.close()
    data = {"replacements": total, "pages": touched, "unresolved": _cap_unresolved(unresolved, warnings)}
    return ToolResult(outputs=[file_out(sf, page_count)], data=data, warnings=warnings)
