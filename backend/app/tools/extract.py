"""Structured extraction API: document structure JSON, table/figure renditions, text boxes, file info.

This is AM PDF Editor's counterpart to Adobe's PDF Extract API. ``POST /api/extract/structure`` returns a
zip with ``structuredData.json`` plus ``tables/`` (CSV/XLSX) and ``figures/`` (PNG) renditions.

How the structure is recovered
------------------------------
* **Tagged PDFs** (``/MarkInfo /Marked true`` + ``/StructTreeRoot``): the structure tree is walked
  (pdfplumber's parser, honouring ``/RoleMap``) and every structure element's marked-content IDs
  (MCIDs, the ``/MCID`` operand of ``BDC`` in the page content) are mapped back to the glyphs that
  were painted inside them. Element types (``H1``, ``P``, ``L``/``LI``, ``Table``/``TR``/``TH``/``TD``,
  ``Figure`` with its ``/Alt`` text, ...) are then the author's, not a guess.
* **Untagged PDFs** use layout analysis on PyMuPDF's ``get_text('dict')`` lines:
  - lines are grouped into paragraphs (vertical gap, indentation, font change, short last line),
    joining lines with hyphenation repair (``co-`` + ``operate`` -> ``cooperate``);
  - headings come from font-size clustering: the char-weighted body size is the mode, and larger
    (or bold, short) paragraphs are ranked by (size, boldness) into ``H1``..``H6``;
  - list items start with a bullet glyph or a numbering label; consecutive items become one ``L``;
  - tables come from ``page.find_tables()`` (ruling lines or text alignment); the cell grid is
    rebuilt from the distinct cell edges so merged cells get ``rowspan``/``colspan``;
  - figures are image XObject placements (``get_image_info``) plus clusters of vector paths
    (``cluster_drawings``) that are not table rulings, rules or text frames; each is rendered with
    ``page.get_pixmap(clip=bbox)``;
  - running headers/footers (repeated text or page numbers in the page margins), footnotes (small
    text at the bottom with a note marker) and captions (``Figure 3``/``Table 1`` next to a figure
    or table) get their own types;
  - reading order is a recursive XY-cut that prefers column (vertical) cuts, so a two-column page
    reads left column then right column; headers come first and footnotes/footers last.

Output schema (``structuredData.json``)
---------------------------------------
Coordinates are PDF points in PyMuPDF's convention: origin at the **top-left** of the (unrotated)
page's CropBox, y grows downwards. Rotated pages are analysed with ``/Rotate`` removed, so
``bounds`` and ``pages[].width/height`` are unrotated; ``pages[].rotation`` is the original
``/Rotate`` and figure PNGs are rendered upright as displayed. ``bounds`` is ``[x0, y0, x1, y1]``. Pages are 1-based.

.. code-block:: text

    {
      "version": "1.0",
      "source": {"name", "pages", "pages_extracted": [1, 2], "tagged", "mode": "tagged"|"layout",
                 "language", "coordinate_system": "top-left, points"},
      "pages": [{"page", "width", "height", "rotation"}],
      "elements": [{
        "id": "e1", "path": "//Document/H1", "type": "H1"|"H2"..|"P"|"L"|"LI"|"Table"|"TR"|"TH"|"TD"|
                    "Figure"|"Caption"|"Header"|"Footer"|"Footnote"|"Title",
        "page": 1, "bounds": [x0, y0, x1, y1], "text": "...", "reading_order_index": 0,
        "parent": "e7",                                    # children of Table/TR/L only
        "font": {"name", "size", "weight", "italic", "color": "#rrggbb"},   # include_styling
        "chars": [[x0, y0, x1, y1], ...],                  # include_char_bounds; one per non-space glyph
        "table": {"rows", "cols", "header_rows", "cells": [{"r", "c", "rowspan", "colspan", "text",
                  "bounds", "header"}], "csv_path": "tables/table_1.csv", "xlsx_path": "tables/table_1.xlsx"},
        "figure": {"image_path": "figures/figure_1.png", "dpi", "width", "height", "kind": "raster"|"vector",
                   "alt_text", "text"},
        "list": {"ordered": bool, "items": ["..."]},
        "label": "1.",                                      # LI only: the bullet or number
        "level": 1                                          # headings only
      }],
      "tables_count", "figures_count", "elements_count"
    }

Other endpoints: ``/tables`` (tables only, CSV/XLSX/JSON), ``/figures`` (PNGs + JSON),
``/text-blocks`` (blocks/lines/words/chars with boxes, for the viewer and AI features) and
``GET /info/{file_id}`` (a lightweight API-oriented file summary; review.py's ``/inspect`` is the
human-oriented deep dive) and ``GET /structure-blocks/{file_id}`` (the tagged structure as reading
blocks for the viewer's Liquid Mode: headings, paragraphs, lists, tables with cells and figures).
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pymupdf
from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from ..jobs import ProgressFn, jobs
from ..pdfutil import file_out, open_pdf, with_suffix
from ..schemas import JobOut, ToolResult, parse_page_spec
from ..storage import store

router = APIRouter(prefix="/api/extract", tags=["extract"])

# ---- plan metadata (merged into app.plans by routers.register_all) --------------------------

TOOL_TIERS: dict[str, str] = {
    "extract-structure": "pro",
    "extract-tables": "pro",
    "extract-figures": "pro",
    "extract-text-blocks": "pro",
    "pdf-info": "pro",
    "structure-blocks": "free",
}
TOOL_LABELS: dict[str, str] = {
    "extract-structure": "Structured extraction (headings, lists, tables, figures)",
    "extract-tables": "Extracting tables",
    "extract-figures": "Extracting figures",
    "extract-text-blocks": "Extracting text with positions",
    "pdf-info": "File information API",
    "structure-blocks": "Liquid Mode reading view (tagged structure)",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/extract/structure"): "extract-structure",
    ("POST", "/api/extract/tables"): "extract-tables",
    ("POST", "/api/extract/figures"): "extract-figures",
    ("POST", "/api/extract/text-blocks"): "extract-text-blocks",
    ("POST", "/api/extract/info"): "pdf-info",
    ("GET", "/api/extract/info/{file_id}"): "pdf-info",  # read-only, but the same pro data as POST /info
    # the viewer's Liquid Mode: reading a document's own tags is free and never a daily task
    ("GET", "/api/extract/structure-blocks/{file_id}"): "structure-blocks",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = {"pdf-info", "structure-blocks"}
FEATURES: dict[str, list[str]] = {
    "pro": ["Structured extraction API: headings, lists, tables (CSV/XLSX) and figures (PNG) as JSON"],
}

SCHEMA_VERSION = "1.0"
DATA_LIMIT = 1_000_000  # bytes of JSON attached to ToolResult.data
MAX_FIGURE_PIXELS = 40_000_000
COORDINATES = (
    "points, [x0, y0, x1, y1], origin top-left of the unrotated page (PyMuPDF); pages[].width/height are "
    "the unrotated size and pages[].rotation the /Rotate applied when the page is displayed"
)

_TEXT_FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_PRESERVE_LIGATURES | pymupdf.TEXT_MEDIABOX_CLIP
_BULLETS = set("•·◦▪▫‣⁃●○■□►▸▹➢➤✓✔❖◆◇♦➔→")
_BULLET_RE = re.compile(r"^\s*([•·◦▪▫‣⁃●○■□►▸▹➢➤✓✔❖◆◇♦➔→]|[-–—*](?=\s))\s*")
_NUMBER_RE = re.compile(
    r"^\s*(\(?(?:\d{1,3}(?:\.\d{1,3})*|[a-zA-Z]|[ivxlcdmIVXLCDM]{1,6})[.)]|\d{1,3}(?:\.\d{1,3})+)\s+"
)
_CAPTION_RE = re.compile(
    r"^\s*(fig(ure)?|table|tab|chart|exhibit|image|photo|plate|diagram|graph|map)\.?\s*[\dA-Z]", re.I
)
_PAGE_NO_RE = re.compile(r"^\s*(page\s*)?[-–(]?\s*\d{1,4}\s*[-–)]?(\s*(of|/)\s*\d{1,4})?\s*$", re.I)
_NOTE_RE = re.compile(r"^\s*([0-9]{1,3}|[*†‡§¶]+)[\s.)]")
_SUBSET_RE = re.compile(r"^[A-Z]{6}\+")
_LANG_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$")
_NO_SPACE_LANGS = ("zh", "ja", "th", "lo", "km", "my")
_RTL_LANGS = ("ar", "he", "fa", "ur", "ps", "yi", "dv")


# ---- request models ------------------------------------------------------------------------


def _split_list(v: Any) -> Any:
    """Accept ``["a", "b"]`` or ``"a,b"`` (the generic tool form sends selects as strings)."""
    if isinstance(v, str):
        return [s.strip().lower() for s in v.split(",") if s.strip()]
    return v


class _Base(BaseModel):
    file_id: str
    password: str | None = None
    pages: str = "all"


class StructureRequest(_Base):
    elements: list[Literal["text", "tables", "figures"]] = Field(default_factory=lambda: ["text", "tables", "figures"])
    include_char_bounds: bool = False
    include_styling: bool = True
    table_format: list[Literal["csv", "xlsx"]] = Field(default_factory=lambda: ["csv"])
    figure_format: Literal["png"] = "png"
    figure_dpi: int = Field(default=150, ge=36, le=600)
    reading_order: Literal["auto", "xy-cut", "raw"] = "auto"
    detect_headings: bool = True
    detect_lists: bool = True
    merge_hyphenation: bool = True
    language: str | None = None
    use_tags: bool = True
    table_strategy: Literal["lines", "text"] = "lines"
    min_figure_size: float = Field(default=24, ge=1, le=5000)

    _split = field_validator("elements", "table_format", mode="before")(_split_list)

    @field_validator("language", mode="before")
    @classmethod
    def _lang(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        if not isinstance(v, str) or not _LANG_RE.match(v.strip()):
            raise ValueError("language must be a BCP 47 tag such as 'en' or 'de-CH'")
        return v.strip()


class TablesRequest(_Base):
    format: Literal["csv", "xlsx", "json"] = "csv"
    strategy: Literal["lines", "text"] = "lines"


class FiguresRequest(_Base):
    min_size_pt: float = Field(default=24, ge=1, le=5000)
    dpi: int = Field(default=150, ge=36, le=600)
    include_vector: bool = True


class TextBlocksRequest(_Base):
    granularity: Literal["blocks", "lines", "words", "chars"] = "words"
    include_styling: bool = False


class InfoRequest(BaseModel):
    file_id: str
    password: str | None = None


# ---- small helpers -------------------------------------------------------------------------

Box = tuple[float, float, float, float]


def _pages(spec: str | None, page_count: int) -> list[int]:
    try:
        return parse_page_spec(spec or "all", page_count)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


def _r(b: Any) -> list[float]:
    return [round(float(v), 2) for v in tuple(b)[:4]]


def _union(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _inter(a: Box, b: Box) -> float:
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def _center_in(b: Box, outer: Box, pad: float = 1.0) -> bool:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return outer[0] - pad <= cx <= outer[2] + pad and outer[1] - pad <= cy <= outer[3] + pad


def _clean_font(name: str) -> str:
    return _SUBSET_RE.sub("", name or "")


def _weight(font: str, flags: int = 0) -> int:
    n = (font or "").lower()
    if re.search(r"black|heavy|ultrabold|extrabold", n):
        return 900 if "black" in n or "heavy" in n else 800
    if re.search(r"semibold|demibold|demi", n):
        return 600
    if flags & pymupdf.TEXT_FONT_BOLD or "bold" in n:
        return 700
    if "medium" in n:
        return 500
    if re.search(r"light|thin|hairline", n):
        return 300
    return 400


def _italic(font: str, flags: int = 0) -> bool:
    return bool(flags & pymupdf.TEXT_FONT_ITALIC) or bool(re.search(r"italic|oblique", (font or "").lower()))


def _hex(color: Any) -> str:
    """sRGB int (PyMuPDF) or a gray/RGB/CMYK tuple (pdfplumber) as ``#rrggbb``."""
    if isinstance(color, int):
        return f"#{color & 0xFFFFFF:06x}"
    if isinstance(color, (list, tuple)) and color:
        try:
            c = [float(x) for x in color]
        except (TypeError, ValueError):
            return "#000000"
        if len(c) == 1:
            rgb = (c[0], c[0], c[0])
        elif len(c) == 3:
            rgb = (c[0], c[1], c[2])
        elif len(c) == 4:
            k = c[3]
            rgb = ((1 - c[0]) * (1 - k), (1 - c[1]) * (1 - k), (1 - c[2]) * (1 - k))
        else:
            return "#000000"
        return "#" + "".join(f"{max(0, min(255, round(v * 255))):02x}" for v in rgb)
    return "#000000"


def _join_lines(lines: list[str], merge_hyphenation: bool, no_space: bool = False) -> str:
    """Join line texts into running text, repairing words hyphenated across a line break."""
    out = ""
    for raw in lines:
        t = re.sub(r"\s+", " ", raw).strip()
        if not t:
            continue
        if not out:
            out = t
            continue
        if merge_hyphenation and out.endswith("­"):
            out = out[:-1] + t
        elif merge_hyphenation and re.search(r"[^\W\d_][-‐]$", out) and t[:1].islower():
            out = out[:-1] + t
        elif no_space:
            out += t
        else:
            out += " " + t
    return out.replace("­", "")


def _edges(vals: list[float], tol: float = 2.0) -> list[float]:
    out: list[float] = []
    for v in sorted(vals):
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def _nearest(edges: list[float], v: float) -> int:
    return min(range(len(edges)), key=lambda i: abs(edges[i] - v))


def _open(file_id: str, password: str | None) -> pymupdf.Document:
    """``open_pdf`` with damaged files reported as 400 instead of an unhandled MuPDF error."""
    try:
        return open_pdf(file_id, password)
    except (pymupdf.FileDataError, pymupdf.EmptyFileError) as exc:
        raise HTTPException(status_code=400, detail="The file could not be read as a PDF (it may be damaged)") from exc


def _unrotate(doc: pymupdf.Document, pages: list[int]) -> dict[int, tuple[int, pymupdf.Matrix]]:
    """Drop ``/Rotate`` on the selected pages of the in-memory document (never saved).

    PyMuPDF reports text, images and drawings in *unrotated* page space, but ``find_tables`` finds
    nothing on a rotated page and ``get_pixmap(clip=...)``/``page.rect`` use *rotated* space. With
    the rotation removed every API agrees on one coordinate space, which is the one ``bounds`` use.
    Returns ``{pno: (original rotation, derotation matrix)}`` for the pages that were rotated; the
    matrix maps rotated (as displayed) coordinates back into unrotated ones.
    """
    rotated: dict[int, tuple[int, pymupdf.Matrix]] = {}
    for p in pages:
        page = doc[p]
        if page.rotation:
            rotated[p] = (page.rotation, pymupdf.Matrix(page.derotation_matrix))
            page.set_rotation(0)
    return rotated


def _check_file(file_id: str, password: str | None) -> tuple[str, Path, list[int]]:
    """Open once up-front so bad input fails fast (400/401/404) before a job is queued."""
    sf = store.get(file_id)
    doc = _open(file_id, password)
    count = doc.page_count
    doc.close()
    return sf.name, sf.fs_path, list(range(count))


# ---- layout primitives ---------------------------------------------------------------------


@dataclass
class _Line:
    bbox: Box
    text: str
    size: float
    font: str
    flags: int
    color: int
    bold: bool
    italic: bool
    block: int
    order: int
    chars: list[list[float]] = field(default_factory=list)
    first_span_symbol: bool = False
    second_span_x: float | None = None

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]


@dataclass
class _El:
    type: str
    page: int  # 0-based
    bbox: Box
    text: str = ""
    lines: list[_Line] = field(default_factory=list)
    font: dict | None = None
    chars: list[list[float]] | None = None
    table: dict | None = None
    figure: dict | None = None
    list_info: dict | None = None
    children: list[_El] = field(default_factory=list)
    extra: dict = field(default_factory=dict)
    order: float = 0.0  # content-stream position (for reading_order='raw')
    path: str | None = None  # tagged mode: the real structure path
    label: str | None = None  # list item label
    marker_x: float | None = None  # list item: x where the item's text starts

    @property
    def size(self) -> float:
        return _dominant(self.lines).size if self.lines else 0.0

    @property
    def bold(self) -> bool:
        return _dominant(self.lines).bold if self.lines else False


def _dominant(lines: list[_Line]) -> _Line:
    return max(lines, key=lambda ln: len(ln.text.strip()))


def _page_lines(page: pymupdf.Page, want_chars: bool) -> list[_Line]:
    """Text lines in content-stream order, each with its dominant span's style."""
    kind = "rawdict" if want_chars else "dict"
    d = page.get_text(kind, flags=_TEXT_FLAGS)
    out: list[_Line] = []
    order = 0
    for bno, b in enumerate(d.get("blocks", [])):
        if b.get("type") != 0:
            continue
        for ln in b.get("lines", []):
            spans = ln.get("spans", [])
            texts, chars = [], []
            for s in spans:
                if want_chars:
                    t = "".join(c["c"] for c in s.get("chars", []))
                    chars += [_r(c["bbox"]) for c in s.get("chars", []) if not c["c"].isspace()]
                else:
                    t = s.get("text", "")
                texts.append(t)
            text = "".join(texts)
            if not text.strip():
                continue
            styled = [(s, t) for s, t in zip(spans, texts, strict=False) if t.strip()]
            dom, _ = max(styled, key=lambda st: len(st[1].strip()))
            font = _clean_font(dom.get("font", ""))
            flags = int(dom.get("flags", 0))
            first, first_t = styled[0]
            symbol = len(first_t.strip()) == 1 and bool(
                re.search(r"symbol|wingding|dingbat", first.get("font", ""), re.I) or first_t.strip() in _BULLETS
            )
            second_x = styled[1][0]["bbox"][0] if len(styled) > 1 else None
            out.append(
                _Line(
                    bbox=tuple(ln["bbox"]),
                    text=text,
                    size=round(float(dom.get("size", 0)), 2),
                    font=font,
                    flags=flags,
                    color=int(dom.get("color", 0)),
                    bold=_weight(font, flags) >= 600,
                    italic=_italic(font, flags),
                    block=bno,
                    order=order,
                    chars=chars,
                    first_span_symbol=symbol,
                    second_span_x=second_x,
                )
            )
            order += 1
    return out


def _marker(ln: _Line) -> tuple[str, bool] | None:
    """``(label, ordered)`` if the line starts a list item."""
    t = ln.text
    if ln.first_span_symbol:
        return t.strip()[:1], False
    m = _BULLET_RE.match(t)
    if m:
        return m.group(1), False
    m = _NUMBER_RE.match(t)
    if m:
        return m.group(1), True
    return None


def _strip_marker(text: str) -> str:
    t = _BULLET_RE.sub("", text, count=1)
    if t == text:
        t = _NUMBER_RE.sub("", text, count=1)
    return t.strip()


def _continues(cur: _El, ln: _Line, detect_lists: bool) -> bool:
    """Does line ``ln`` continue paragraph ``cur``?"""
    last = cur.lines[-1]
    size = max(last.size, ln.size, 1.0)
    # same baseline, to the right: a line split into several pieces (e.g. a bold word)
    v_overlap = min(last.bbox[3], ln.bbox[3]) - max(last.bbox[1], ln.bbox[1])
    if v_overlap > 0.5 * min(last.height, ln.height) and 0 <= ln.bbox[0] - last.bbox[2] + 1 < 1.5 * size:
        return abs(ln.size - last.size) <= max(0.6, 0.15 * size)
    if detect_lists and _marker(ln):
        return False
    if abs(ln.size - last.size) > max(0.6, 0.12 * size):
        return False
    if ln.bold != last.bold:
        return False
    gap = ln.bbox[1] - last.bbox[3]
    if gap > 0.75 * size or gap < -0.5 * last.height:
        return False
    x0 = min(c.bbox[0] for c in cur.lines)
    in_item = cur.marker_x is not None and abs(ln.bbox[0] - cur.marker_x) < 1.5 * size
    if not (x0 - 1.5 * size <= ln.bbox[0] <= x0 + 1.5 * size or in_item):
        return False
    if len(cur.lines) >= 2:
        widest = max(c.width for c in cur.lines)
        if last.width < 0.7 * widest and re.search(r"[.!?:;\"”')]\s*$", last.text):
            return False
    return True


def _paragraphs(lines: list[_Line], page_no: int, detect_lists: bool) -> list[_El]:
    paras: list[_El] = []
    cur: _El | None = None
    for ln in lines:
        if cur is not None and _continues(cur, ln, detect_lists):
            cur.lines.append(ln)
            continue
        cur = _El(type="P", page=page_no, bbox=ln.bbox, lines=[ln], order=ln.order)
        mk = _marker(ln) if detect_lists else None
        if mk:
            cur.label = mk[0]
            cur.extra["ordered"] = mk[1]
            if ln.first_span_symbol and ln.second_span_x is not None:
                cur.marker_x = ln.second_span_x
            else:
                n_marker = len(ln.text) - len(ln.text.lstrip()) + len(mk[0]) + 1
                cur.marker_x = ln.bbox[0] + ln.width * min(1.0, n_marker / max(1, len(ln.text)))
        paras.append(cur)
    for p in paras:
        p.bbox = _union([ln.bbox for ln in p.lines])
    return paras


def _finish_text(el: _El, opts: StructureRequest) -> None:
    """Compose text, font and char boxes of a paragraph-like element from its lines."""
    no_space = bool(opts.language and opts.language.lower().startswith(_NO_SPACE_LANGS))
    # lines on one baseline are pieces of one visual line: join them with a space first
    visual: list[list[_Line]] = []
    for ln in el.lines:
        if visual:
            prev = visual[-1][-1]
            ov = min(prev.bbox[3], ln.bbox[3]) - max(prev.bbox[1], ln.bbox[1])
            if ov > 0.5 * min(prev.height, ln.height) and ln.bbox[0] >= prev.bbox[2] - 1:
                visual[-1].append(ln)
                continue
        visual.append([ln])
    texts = [" ".join(p.text.strip() for p in v) for v in visual]
    text = _join_lines(texts, opts.merge_hyphenation, no_space)
    if el.label and el.type in ("LI", "P") and el.extra.get("strip_label"):
        text = _strip_marker(text)
    el.text = text
    if opts.include_styling and el.lines:
        d = _dominant(el.lines)
        el.font = {
            "name": d.font,
            "size": d.size,
            "weight": _weight(d.font, d.flags),
            "italic": d.italic,
            "color": _hex(d.color),
        }
    if opts.include_char_bounds:
        el.chars = [c for ln in el.lines for c in ln.chars]


# ---- tables --------------------------------------------------------------------------------


def _find_tables(page: pymupdf.Page, strategy: str) -> list[Any]:
    try:
        tabs = page.find_tables(strategy=strategy)
    except Exception:  # noqa: BLE001 - a malformed page must not fail the whole extraction
        return []
    out = []
    for t in tabs.tables:
        if t.row_count * t.col_count < 2:
            continue
        out.append(t)
    return out


def _words(page: pymupdf.Page) -> list[tuple]:
    return page.get_text("words", flags=_TEXT_FLAGS)


def _cell_text(words: list[tuple], bbox: Box, merge_hyphenation: bool) -> str:
    inside = [w for w in words if _center_in(w[:4], bbox, pad=0.5)]
    inside.sort(key=lambda w: (w[5], w[6], w[7]))
    lines: dict[tuple[int, int], list[str]] = {}
    for w in inside:
        lines.setdefault((w[5], w[6]), []).append(w[4])
    return _join_lines([" ".join(v) for v in lines.values()], merge_hyphenation)


Rulings = tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]


def _rulings(page: pymupdf.Page) -> Rulings:
    """Horizontal ``(y, x0, x1)`` and vertical ``(x, y0, y1)`` ruling segments drawn on the page."""
    hs: list[tuple[float, float, float]] = []
    vs: list[tuple[float, float, float]] = []
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001
        return hs, vs
    for d in drawings:
        for it in d.get("items", []):
            if it[0] == "l":
                p1, p2 = it[1], it[2]
                if abs(p1.y - p2.y) < 1:
                    hs.append((p1.y, min(p1.x, p2.x), max(p1.x, p2.x)))
                elif abs(p1.x - p2.x) < 1:
                    vs.append((p1.x, min(p1.y, p2.y), max(p1.y, p2.y)))
            elif it[0] == "re":
                r = pymupdf.Rect(it[1])
                if r.height < 3:
                    hs.append(((r.y0 + r.y1) / 2, r.x0, r.x1))
                elif r.width < 3:
                    vs.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
                else:
                    hs += [(r.y0, r.x0, r.x1), (r.y1, r.x0, r.x1)]
                    vs += [(r.x0, r.y0, r.y1), (r.x1, r.y0, r.y1)]
    return hs, vs


def _snap(edges: list[float], segs: list[tuple[float, float, float]], span: tuple[float, float], reach: float = 15.0):
    """Move the outer grid edges onto ruling lines just outside them (MuPDF trims tables to their text)."""
    if len(edges) < 2 or not segs:
        return edges
    lo, hi = span
    need = 0.5 * (hi - lo)
    reach = max(reach, 1.5 * max(b - a for a, b in zip(edges, edges[1:], strict=False)))

    def covering(pos_ok) -> list[float]:
        return [s[0] for s in segs if pos_ok(s[0]) and min(hi, s[2]) - max(lo, s[1]) >= need]

    first = covering(lambda v: edges[0] - reach <= v <= edges[0] + 0.5)
    last = covering(lambda v: edges[-1] - 0.5 <= v <= edges[-1] + reach)
    out = list(edges)
    for i in range(1, len(out) - 1):  # interior edges: onto the ruling they were derived from
        near = [s[0] for s in segs if abs(s[0] - out[i]) <= 2.5 and min(hi, s[2]) - max(lo, s[1]) > 0]
        if near:
            out[i] = min(near, key=lambda v: abs(v - out[i]))
    if first and (len(out) < 2 or min(first) < out[1]):
        out[0] = min(first)
    if last and max(last) > out[-2]:
        out[-1] = max(last)
    return out


def _covered(segs: list[tuple[float, float, float]], pos: float, lo: float, hi: float, frac: float = 0.6) -> bool:
    """Is there a ruling at ``pos`` covering at least ``frac`` of ``[lo, hi]``?"""
    need = frac * max(hi - lo, 0.1)
    return any(abs(s[0] - pos) <= 1.5 and min(hi, s[2]) - max(lo, s[1]) >= need for s in segs)


def _merge_spans(cells: list[dict], xs: list[float], ys: list[float], rulings: Rulings) -> list[dict]:
    """Merge neighbouring cells whose shared border is not drawn, although that grid line is drawn elsewhere.

    MuPDF splits a merged (spanning) cell along the grid of the other rows; in a ruled table a
    missing border between two cells is what marks them as one cell with ``colspan``/``rowspan``.
    """
    hs, vs = rulings
    col_drawn = [any(abs(s[0] - x) <= 1.5 and s[2] > ys[0] and s[1] < ys[-1] for s in vs) for x in xs]
    row_drawn = [any(abs(s[0] - y) <= 1.5 and s[2] > xs[0] and s[1] < xs[-1] for s in hs) for y in ys]
    at = {(c["r"], c["c"]): c for c in cells}

    def absorb(a: dict, b: dict) -> None:
        a["text"] = " ".join(t for t in (a["text"], b["text"]) if t)
        a["bounds"] = _r(_union([tuple(a["bounds"]), tuple(b["bounds"])]))
        at.pop((b["r"], b["c"]), None)

    changed = True
    while changed:
        changed = False
        for c in sorted(at.values(), key=lambda c: (c["r"], c["c"])):
            if (c["r"], c["c"]) not in at:
                continue
            ci = c["c"] + c["colspan"]
            nb = at.get((c["r"], ci))
            y0, y1 = ys[c["r"]], ys[c["r"] + c["rowspan"]]
            if nb and nb["rowspan"] == c["rowspan"] and col_drawn[ci] and not _covered(vs, xs[ci], y0, y1, 0.4):
                c["colspan"] += nb["colspan"]
                absorb(c, nb)
                changed = True
                continue
            ri = c["r"] + c["rowspan"]
            nb = at.get((ri, c["c"]))
            x0, x1 = xs[c["c"]], xs[c["c"] + c["colspan"]]
            if nb and nb["colspan"] == c["colspan"] and row_drawn[ri] and not _covered(hs, ys[ri], x0, x1, 0.4):
                c["rowspan"] += nb["rowspan"]
                absorb(c, nb)
                changed = True
    return list(at.values())


def _table_model(
    tab: Any, words: list[tuple], lines: list[_Line], merge_hyphenation: bool, rulings: Rulings | None = None
) -> dict:
    """Rebuild a cell grid from PyMuPDF's cell boxes; merged cells span several grid edges."""
    boxes = []
    seen = set()
    for c in tab.cells:
        if c is None:
            continue
        key = tuple(round(v, 1) for v in c)
        if key in seen:
            continue
        seen.add(key)
        boxes.append(tuple(c))
    xs = _edges([b[0] for b in boxes] + [b[2] for b in boxes])
    ys = _edges([b[1] for b in boxes] + [b[3] for b in boxes])
    raw_xs, raw_ys = list(xs), list(ys)
    if rulings:
        xs = _snap(xs, rulings[1], (ys[0], ys[-1]))
        ys = _snap(ys, rulings[0], (xs[0], xs[-1]))
    rows, cols = max(1, len(ys) - 1), max(1, len(xs) - 1)
    cells = []
    for b in boxes:
        c0, c1 = _nearest(raw_xs, b[0]), _nearest(raw_xs, b[2])
        r0, r1 = _nearest(raw_ys, b[1]), _nearest(raw_ys, b[3])
        if c1 <= c0 or r1 <= r0:
            continue
        b = (xs[c0], ys[r0], xs[c1], ys[r1])
        cells.append(
            {
                "r": r0,
                "c": c0,
                "rowspan": r1 - r0,
                "colspan": c1 - c0,
                "text": _cell_text(words, b, merge_hyphenation),
                "bounds": _r(b),
                "header": False,
            }
        )
    if rulings:
        cells = _merge_spans(cells, xs, ys, rulings)
    cells.sort(key=lambda c: (c["r"], c["c"]))
    # header row: every non-empty first-row cell is set in a bold face
    first = [c for c in cells if c["r"] == 0 and c["text"]]
    header_rows = 0
    if first and rows > 1:
        bold = []
        for c in first:
            ls = [ln for ln in lines if _center_in(ln.bbox, tuple(c["bounds"]))]
            bold.append(bool(ls) and all(ln.bold for ln in ls))
        if all(bold):
            header_rows = 1
            for c in cells:
                if c["r"] == 0:
                    c["header"] = True
    return {
        "rows": rows,
        "cols": cols,
        "header_rows": header_rows,
        "cells": cells,
        "_row_edges": ys,
        "_bbox": (xs[0], ys[0], xs[-1], ys[-1]),
    }


def _grid(table: dict) -> list[list[str]]:
    g = [["" for _ in range(table["cols"])] for _ in range(table["rows"])]
    for c in table["cells"]:
        if c["r"] < table["rows"] and c["c"] < table["cols"]:
            g[c["r"]][c["c"]] = c["text"]
    return g


def _csv_bytes(table: dict) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerows(_grid(table))
    return ("﻿" + buf.getvalue()).encode("utf-8")  # BOM so Excel detects UTF-8


def _xlsx_add_sheet(wb: Any, table: dict, title: str) -> None:
    from openpyxl.styles import Alignment, Font

    ws = wb.create_sheet(title=title[:31])
    for c in table["cells"]:
        cell = ws.cell(row=c["r"] + 1, column=c["c"] + 1, value=c["text"])
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        if c.get("header"):
            cell.font = Font(bold=True)
        if c["rowspan"] > 1 or c["colspan"] > 1:
            ws.merge_cells(
                start_row=c["r"] + 1,
                start_column=c["c"] + 1,
                end_row=c["r"] + c["rowspan"],
                end_column=c["c"] + c["colspan"],
            )


def _xlsx_bytes(tables: list[tuple[str, dict]]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    wb.remove(wb.active)
    for title, t in tables:
        _xlsx_add_sheet(wb, t, title)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _table_element(tab_bbox: Box, model: dict, page_no: int, order: float) -> _El:
    el = _El(type="Table", page=page_no, bbox=tab_bbox, order=order)
    ys = model.pop("_row_edges", None)
    el.table = model
    rows: dict[int, _El] = {}
    for r in range(model["rows"]):
        y0 = ys[r] if ys else tab_bbox[1]
        y1 = ys[r + 1] if ys and r + 1 < len(ys) else tab_bbox[3]
        rows[r] = _El(type="TR", page=page_no, bbox=(tab_bbox[0], y0, tab_bbox[2], y1), order=order)
    for c in model["cells"]:
        kind = "TH" if c["header"] else "TD"
        cell = _El(type=kind, page=page_no, bbox=tuple(c["bounds"]), text=c["text"], order=order)
        cell.extra = {"r": c["r"], "c": c["c"], "rowspan": c["rowspan"], "colspan": c["colspan"]}
        rows[c["r"]].children.append(cell)
    el.children = [rows[r] for r in sorted(rows) if rows[r].children]
    el.text = ""
    return el


# ---- figures -------------------------------------------------------------------------------


def _raster_figures(page: pymupdf.Page, min_size: float) -> list[dict]:
    out, seen = [], set()
    prect = page.rect
    for info in page.get_image_info(xrefs=True):
        r = pymupdf.Rect(info["bbox"]) & prect
        if r.is_empty or r.width < min_size or r.height < min_size:
            continue
        key = tuple(round(v) for v in r)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "bbox": tuple(r),
                "kind": "raster",
                "xref": info.get("xref", 0),
                "image_width": info.get("width"),
                "image_height": info.get("height"),
                "background": r.get_area() > 0.85 * prect.get_area(),
            }
        )
    return out


def _vector_figures(
    page: pymupdf.Page, min_size: float, exclude: list[Box], lines: list[_Line], rasters: list[dict]
) -> list[dict]:
    """Clusters of vector paths that look like drawings (not table rulings, rules or text frames)."""
    prect = page.rect
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001
        return []
    keep = []
    for d in drawings:
        r = pymupdf.Rect(d["rect"])
        if any(_inter(tuple(r), ex) >= 0.9 * max(_area(tuple(r)), 1e-6) for ex in exclude):
            continue  # table rulings / cell shading
        if r.get_area() > 0.9 * prect.get_area() and len(d.get("items", [])) <= 1:
            continue  # page background
        if d.get("fill") in ((1.0, 1.0, 1.0), [1.0, 1.0, 1.0]) and not d.get("color"):
            continue  # white knock-out boxes
        keep.append(d)
    if not keep:
        return []
    try:
        clusters = page.cluster_drawings(drawings=keep, x_tolerance=4, y_tolerance=4)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for cr in clusters:
        b = tuple(pymupdf.Rect(cr) & prect)
        if _area(b) <= 0 or b[2] - b[0] < min_size or b[3] - b[1] < min_size:
            continue
        if any(_inter(b, tuple(r["bbox"])) > 0.5 * _area(b) for r in rasters):
            continue
        if any(_inter(b, ex) > 0.5 * _area(b) for ex in exclude):
            continue
        members = [d for d in keep if _inter(tuple(pymupdf.Rect(d["rect"])), b) > 0]
        kinds = Counter(it[0] for d in members for it in d.get("items", []))
        only_boxes = set(kinds) <= {"re", "qu", "l"} and len(members) <= 2
        text_area = sum(_inter(ln.bbox, b) for ln in lines)
        if only_boxes and text_area > 0.02 * _area(b):
            continue  # a frame or shading behind text, not a figure
        out.append({"bbox": b, "kind": "vector", "paths": len(members)})
    return out


def _render_png(page: pymupdf.Page, bbox: Box, dpi: int, rotation: int = 0) -> tuple[bytes, int, int, int]:
    """Render ``bbox`` (unrotated page space) as PNG, upright as the page is displayed.

    ``rotation`` is the page's original ``/Rotate`` (removed by ``_unrotate``); it is put back for the
    render and the clip is mapped into rotated space with ``page.rotation_matrix``.
    """
    r = pymupdf.Rect(bbox)
    px = r.width * r.height * (dpi / 72) ** 2
    if px > MAX_FIGURE_PIXELS:
        dpi = max(36, int(dpi * (MAX_FIGURE_PIXELS / px) ** 0.5))
    if not rotation:
        pix = page.get_pixmap(clip=r, dpi=dpi, alpha=False)
        return pix.tobytes("png"), pix.width, pix.height, dpi
    page.set_rotation(rotation)
    try:
        clip = (r * page.rotation_matrix).normalize()
        pix = page.get_pixmap(clip=clip, dpi=dpi, alpha=False)
    finally:
        page.set_rotation(0)
    return pix.tobytes("png"), pix.width, pix.height, dpi


# ---- layout analysis (untagged) ------------------------------------------------------------


def _layout_page(page: pymupdf.Page, pno: int, opts: StructureRequest) -> tuple[list[_El], list[_Line]]:
    want = set(opts.elements)
    lines = _page_lines(page, opts.include_char_bounds)
    els: list[_El] = []
    zones: list[Box] = []  # tables whose text is emitted as cells, not paragraphs
    table_zones: list[Box] = []  # every table area: its rulings are never a figure
    if want & {"tables", "figures"}:
        words = _words(page) if "tables" in want else []
        rulings = _rulings(page)
        for tab in _find_tables(page, opts.table_strategy):
            model = _table_model(tab, words, lines, opts.merge_hyphenation, rulings)
            bbox = model.pop("_bbox")
            table_zones.append(bbox)
            if "tables" not in want or not any(c["text"] for c in model["cells"]):
                continue
            inside = [ln.order for ln in lines if _center_in(ln.bbox, bbox)]
            els.append(_table_element(bbox, model, pno, min(inside) - 0.5 if inside else -1))
            zones.append(bbox)
    figs: list[dict] = []
    if "figures" in want:
        rasters = _raster_figures(page, opts.min_figure_size)
        figs = rasters + _vector_figures(page, opts.min_figure_size, table_zones, lines, rasters)
    body = [ln for ln in lines if not any(_center_in(ln.bbox, z) for z in zones)]
    for f in figs:
        el = _El(type="Figure", page=pno, bbox=f["bbox"])
        el.figure = {"kind": f["kind"]}
        if f["kind"] == "vector":
            labels = [ln for ln in body if _center_in(ln.bbox, f["bbox"])]
            body = [ln for ln in body if ln not in labels]
            if labels:
                el.figure["text"] = _join_lines([ln.text for ln in labels], False)
        if f.get("background"):
            el.figure["background"] = True
        later = [ln.order for ln in body if ln.bbox[1] >= f["bbox"][1]]
        el.order = (min(later) - 0.5) if later else 1e9
        els.append(el)
    if "text" in want:
        # Segment in geometric order (columns first), not content-stream order: interleaved
        # columns or late-drawn lines would otherwise break paragraphs apart.
        if opts.reading_order != "raw":
            body = [body[i] for i in _xy_cut([(ln.bbox, i) for i, ln in enumerate(body)])]
        els += _paragraphs(body, pno, opts.detect_lists)
    return els, lines


def _classify(pages: dict[int, list[_El]], page_rects: dict[int, pymupdf.Rect], opts: StructureRequest) -> None:
    """Assign heading / header / footer / footnote / caption / list-item types to paragraphs."""
    paras = [e for els in pages.values() for e in els if e.type == "P"]
    if not paras:
        return
    weights: Counter = Counter()
    for p in paras:
        for ln in p.lines:
            weights[round(ln.size * 2) / 2] += len(ln.text.strip())
    body = weights.most_common(1)[0][0] if weights else 10.0

    # running headers / footers: repeated (digits normalised) or page numbers in the margins
    def _norm(t: str) -> str:
        return re.sub(r"\d+", "#", t.strip().lower())

    margin_texts: Counter = Counter()
    for pno, els in pages.items():
        h = page_rects[pno].height
        for e in els:
            if e.type == "P" and (e.bbox[3] <= 0.08 * h or e.bbox[1] >= 0.92 * h):
                margin_texts[_norm(" ".join(ln.text for ln in e.lines))] += 1
    multi = len(pages) > 1
    for pno, els in pages.items():
        h = page_rects[pno].height
        for e in els:
            if e.type != "P":
                continue
            raw = " ".join(ln.text for ln in e.lines).strip()
            top, bottom = e.bbox[3] <= 0.08 * h, e.bbox[1] >= 0.92 * h
            if (top or bottom) and len(raw) <= 150:
                if _PAGE_NO_RE.match(raw) or (multi and margin_texts[_norm(raw)] >= 2):
                    e.type = "Header" if top else "Footer"
                    continue
            if (
                e.bbox[1] >= 0.7 * h
                and e.size <= 0.85 * body
                and (_NOTE_RE.match(raw) or e.lines[0].flags & pymupdf.TEXT_FONT_SUPERSCRIPT)
            ):
                e.type = "Footnote"
                continue

    # captions next to figures/tables
    for els in pages.values():
        anchors = [e for e in els if e.type in ("Figure", "Table")]
        for e in els:
            if e.type != "P" or not anchors:
                continue
            raw = " ".join(ln.text for ln in e.lines).strip()
            if not _CAPTION_RE.match(raw) or len(raw) > 400:
                continue
            for a in anchors:
                h_overlap = min(a.bbox[2], e.bbox[2]) - max(a.bbox[0], e.bbox[0])
                gap = min(abs(e.bbox[1] - a.bbox[3]), abs(a.bbox[1] - e.bbox[3]))
                if h_overlap > 0 and gap <= max(24.0, 2.5 * e.size):
                    e.type = "Caption"
                    break

    # headings by size clustering + boldness
    if opts.detect_headings:
        cands = []
        for e in paras:
            if e.type != "P" or e.label is not None:
                continue
            raw = " ".join(ln.text for ln in e.lines).strip()
            if not raw or len(raw) > 200 or len(e.lines) > 4 or not re.search(r"[^\W\d_]", raw):
                continue
            size = e.size
            run_in = e.bold and size >= body * 0.95 and len(e.lines) == 1 and len(raw) <= 80
            if size >= body * 1.18 or (run_in and not raw.endswith((".", ",", ";"))):
                cands.append(e)
        styles = sorted({(round(e.size * 2) / 2, e.bold) for e in cands}, key=lambda s: (-s[0], not s[1]))
        rank = {s: min(6, i + 1) for i, s in enumerate(styles)}
        for e in cands:
            lvl = rank[(round(e.size * 2) / 2, e.bold)]
            e.type = f"H{lvl}"
            e.extra["level"] = lvl


def _group_lists(els: list[_El]) -> list[_El]:
    """Turn runs of list-item paragraphs into ``L`` elements with ``LI`` children."""
    out: list[_El] = []
    run: list[_El] = []

    def flush() -> None:
        if not run:
            return
        ordered = bool(run[0].extra.get("ordered"))
        if ordered and len(run) < 2:
            out.extend(run)  # a lone "1." is more likely a numbered paragraph than a list
        else:
            lst = _El(type="L", page=run[0].page, bbox=_union([r.bbox for r in run]), order=run[0].order)
            for r in run:
                r.type = "LI"
            lst.children = list(run)
            lst.list_info = {"ordered": ordered}
            out.append(lst)
        run.clear()

    for e in els:
        if e.type == "P" and e.label is not None:
            if run and (
                bool(e.extra.get("ordered")) != bool(run[0].extra.get("ordered"))
                or abs(e.bbox[0] - run[0].bbox[0]) > 2 * max(e.size, 1)
            ):
                flush()
            run.append(e)
        else:
            flush()
            out.append(e)
    flush()
    return out


# ---- tagged structure tree ----------------------------------------------------------------

_GROUPING = {
    "Document", "DocumentFragment", "Part", "Art", "Sect", "Div", "NonStruct", "Private", "TOC", "Index",
    "BlockQuote", "Aside", "THead", "TBody", "TFoot", "Annot", "Form",
}  # fmt: skip
_BLOCK = {
    "P": "P", "Title": "Title", "Caption": "Caption", "Note": "Footnote", "FENote": "Footnote",
    "Footnote": "Footnote", "Endnote": "Footnote", "Header": "Header", "Footer": "Footer", "H": "H1",
    "TOCI": "P", "Quote": "P", "Code": "P", "Span": "P", "Link": "P", "Reference": "P", "BibEntry": "P",
    "Lbl": "P", "LBody": "P", "Sub": "P", "Em": "P", "Strong": "P",
}  # fmt: skip


class _Tagged:
    """Maps a pdfplumber structure tree onto AM PDF Editor elements, glyphs found through their MCIDs."""

    def __init__(
        self,
        path: Path,
        password: str | None,
        doc: pymupdf.Document,
        pages: list[int],
        opts: Any,
        derotate: dict[int, pymupdf.Matrix] | None = None,
    ):
        import pdfplumber
        from pdfplumber.structure import PDFStructTree

        self.opts = opts
        self.doc = doc
        self.pages = set(pages)
        self.derotate = derotate or {}  # pdfplumber reports rotated pages in displayed (rotated) space
        self.pdf = pdfplumber.open(path, password=password or "")
        self.tree = PDFStructTree(self.pdf)
        self._chars: dict[int, dict[int, list[dict]]] = {}
        self._objs: dict[int, dict[int, list[dict]]] = {}
        self.elements: list[_El] = []

    def close(self) -> None:
        self.pdf.close()

    # pdfplumber pages are 1-based; ours 0-based
    def _index(self, pno: int) -> tuple[dict[int, list[dict]], dict[int, list[dict]]]:
        if pno not in self._chars:
            pg = self.pdf.pages[pno]
            ox, oy = pg.bbox[0], pg.bbox[1]
            chars: dict[int, list[dict]] = defaultdict(list)
            objs: dict[int, list[dict]] = defaultdict(list)
            mat = self.derotate.get(pno)

            def box(o: dict) -> Box:
                b = (o["x0"] - ox, o["top"] - oy, o["x1"] - ox, o["bottom"] - oy)
                return tuple((pymupdf.Rect(b) * mat).normalize()) if mat is not None else b

            def placed(o: dict) -> dict:
                b = box(o)
                if mat is None:
                    return {**o, "_box": b}
                # _text compares x0/x1/top between glyphs: give it the unrotated geometry too
                return {**o, "_box": b, "x0": b[0], "top": b[1], "x1": b[2], "bottom": b[3]}

            for c in pg.chars:
                if c.get("mcid") is not None:
                    chars[c["mcid"]].append(placed(c))
            for kind in ("image", "rect", "line", "curve"):
                for o in pg.objects.get(kind, []):
                    if o.get("mcid") is not None:
                        objs[o["mcid"]].append(placed(o))
            self._chars[pno], self._objs[pno] = chars, objs
        return self._chars[pno], self._objs[pno]

    def _mcids(self, el: Any, page_number: int | None) -> list[tuple[int, int]]:
        out = []
        for pn, mcid in el.all_mcids():
            pn = pn if pn is not None else page_number
            if pn is None:
                continue
            if pn - 1 in self.pages:
                out.append((pn - 1, mcid))
        return out

    def _content(self, el: Any, page_number: int | None) -> tuple[int | None, list[dict], list[dict]]:
        mc = self._mcids(el, page_number)
        if not mc:
            return None, [], []
        pno = mc[0][0]
        chars, objs = [], []
        for p, m in mc:
            if p != pno:
                continue
            ci, oi = self._index(p)
            chars += ci.get(m, [])
            objs += oi.get(m, [])
        return pno, chars, objs

    def _text(self, el: Any, chars: list[dict]) -> str:
        if el.actual_text:
            return el.actual_text.strip()
        lines: list[str] = []
        cur, prev = "", None
        for ch in chars:
            if prev is not None:
                if abs(ch["top"] - prev["top"]) > 0.5 * max(prev["size"], 1):
                    lines.append(cur)
                    cur = ""
                elif ch["x0"] - prev["x1"] > 0.2 * max(ch["size"], 1) and not cur.endswith(" ") and ch["text"] != " ":
                    cur += " "
            cur += ch["text"]
            prev = ch
        lines.append(cur)
        no_space = bool(self.opts.language and self.opts.language.lower().startswith(_NO_SPACE_LANGS))
        return _join_lines(lines, self.opts.merge_hyphenation, no_space)

    def _style(self, chars: list[dict]) -> dict | None:
        if not chars or not self.opts.include_styling:
            return None
        c = Counter((ch["fontname"], round(ch["size"], 2), tuple(ch.get("non_stroking_color") or ())) for ch in chars)
        (font, size, color), _ = c.most_common(1)[0]
        name = _clean_font(font)
        return {"name": name, "size": size, "weight": _weight(name), "italic": _italic(name), "color": _hex(color)}

    def _make(self, etype: str, el: Any, page_number: int | None, path: str) -> _El | None:
        pno, chars, objs = self._content(el, page_number)
        if pno is None:
            return None
        boxes = [c["_box"] for c in chars if c["text"].strip()] + [o["_box"] for o in objs]
        bbox = self._attr_bbox(el, pno) or (_union(boxes) if boxes else None)
        if bbox is None:
            return None
        first = min(m for _, m in self._mcids(el, page_number))
        out = _El(type=etype, page=pno, bbox=bbox, path=path, order=pno * 1e6 + float(first))
        out.text = self._text(el, chars) if etype != "Figure" else ""
        out.font = self._style(chars) if etype != "Figure" else None
        if self.opts.include_char_bounds and etype != "Figure":
            out.chars = [_r(c["_box"]) for c in chars if c["text"].strip()]
        if el.lang:
            out.extra["lang"] = el.lang
        return out

    def _attr_bbox(self, el: Any, pno: int) -> Box | None:
        bb = el.attributes.get("BBox") if el.attributes else None
        if not bb or len(bb) != 4:
            return None
        try:
            r = pymupdf.Rect(*[float(v) for v in bb]) * self.doc[pno].transformation_matrix
        except Exception:  # noqa: BLE001
            return None
        r.normalize()
        return tuple(r)

    def walk(self) -> list[_El]:
        counts: Counter = Counter()
        for child in self.tree.children:
            self._walk(child, "/", None, counts)
        return self.elements

    def _seg(self, t: str, counts: Counter) -> str:
        counts[t] += 1
        return t if counts[t] == 1 else f"{t}[{counts[t]}]"

    def _walk(self, el: Any, parent_path: str, page_number: int | None, counts: Counter) -> None:
        t = (el.type or "NonStruct").split(":")[-1]
        page_number = el.page_number or page_number
        path = f"{parent_path}/{self._seg(t, counts)}"
        if re.fullmatch(r"H[1-6]", t) or t in _BLOCK:
            etype = t if re.fullmatch(r"H[1-6]", t) else _BLOCK[t]
            e = self._make(etype, el, page_number, path)
            if e is not None and (e.text or etype in ("Figure",)):
                if etype.startswith("H"):
                    e.extra["level"] = int(etype[1])
                self.elements.append(e)
            return
        if t in ("Figure", "Formula"):
            e = self._make("Figure", el, page_number, path)
            if e is not None:
                e.figure = {"kind": "tagged", "alt_text": el.alt_text}
                if t == "Formula":
                    e.figure["formula"] = True
                self.elements.append(e)
            return
        if t == "Table":
            self._table(el, path, page_number)
            return
        if t == "L":
            self._list(el, path, page_number)
            return
        child_counts: Counter = Counter()
        for c in el.children:
            self._walk(c, path, page_number, child_counts)
        if not el.children and el.mcids:  # content directly under a grouping element
            e = self._make("P", el, page_number, path)
            if e is not None and e.text:
                self.elements.append(e)

    def _rows(self, el: Any) -> list[Any]:
        out = []
        for c in el.children:
            t = (c.type or "").split(":")[-1]
            if t == "TR":
                out.append(c)
            elif t in ("THead", "TBody", "TFoot"):
                out += self._rows(c)
        return out

    def _table(self, el: Any, path: str, page_number: int | None) -> None:
        occupied: set[tuple[int, int]] = set()
        cells, cell_els, row_els = [], [], []
        pno_t: int | None = None
        for r, tr in enumerate(self._rows(el)):
            row_path = f"{path}/TR" + (f"[{r + 1}]" if r else "")
            tr_el = _El(type="TR", page=0, bbox=(0, 0, 0, 0), path=row_path)
            c = 0
            seen: Counter = Counter()
            for cell in (x for x in tr.children if (x.type or "").split(":")[-1] in ("TH", "TD")):
                ct = cell.type.split(":")[-1]
                seen[ct] += 1
                cell_path = f"{row_path}/{ct}" + (f"[{seen[ct]}]" if seen[ct] > 1 else "")
                while (r, c) in occupied:
                    c += 1
                attrs = cell.attributes or {}
                rs, cs = int(attrs.get("RowSpan", 1) or 1), int(attrs.get("ColSpan", 1) or 1)
                for dr in range(rs):
                    for dc in range(cs):
                        occupied.add((r + dr, c + dc))
                ce = self._make(ct, cell, tr.page_number or el.page_number or page_number, cell_path)
                pno = ce.page if ce else pno_t
                box = ce.bbox if ce else None
                text = ce.text if ce else ""
                pno_t = pno if pno_t is None else pno_t
                cells.append(
                    {"r": r, "c": c, "rowspan": rs, "colspan": cs, "text": text, "bounds": _r(box) if box else None,
                     "header": ct == "TH"}
                )  # fmt: skip
                if ce is not None:
                    ce.extra = {"r": r, "c": c, "rowspan": rs, "colspan": cs}
                    tr_el.children.append(ce)
                    cell_els.append(ce)
                c += cs
            if tr_el.children:
                tr_el.page = tr_el.children[0].page
                tr_el.bbox = _union([x.bbox for x in tr_el.children])
                tr_el.order = min(x.order for x in tr_el.children)
                row_els.append(tr_el)
        if not cell_els or pno_t is None:
            return
        rows = max(c["r"] + c["rowspan"] for c in cells)
        cols = max(c["c"] + c["colspan"] for c in cells)
        header_rows = 0
        while header_rows < rows and all(c["header"] for c in cells if c["r"] == header_rows):
            header_rows += 1
        bbox = self._attr_bbox(el, pno_t) or _union([x.bbox for x in cell_els])
        t = _El(type="Table", page=pno_t, bbox=bbox, path=path, order=min(x.order for x in cell_els))
        t.table = {"rows": rows, "cols": cols, "header_rows": header_rows, "cells": cells}
        t.children = row_els
        self.elements.append(t)

    def _list(self, el: Any, path: str, page_number: int | None) -> None:
        items: list[_El] = []
        ordered_hint = str((el.attributes or {}).get("ListNumbering", "")).strip("/")
        n = 0
        for c in el.children:
            ct = (c.type or "").split(":")[-1]
            if ct == "L":  # nested list: flatten into this list's items
                self._list(c, f"{path}/L", page_number)
                continue
            if ct != "LI":
                continue
            n += 1
            li_path = f"{path}/LI" + (f"[{n}]" if n > 1 else "")
            lbl = next((x for x in c.children if (x.type or "").endswith("Lbl")), None)
            body = next((x for x in c.children if (x.type or "").endswith("LBody")), None)
            li = self._make("LI", body or c, c.page_number or page_number, li_path)
            if li is None:
                continue
            whole = self._make("LI", c, c.page_number or page_number, li_path)
            if whole is not None:
                li.bbox = whole.bbox
            if lbl is not None:
                _, lchars, _ = self._content(lbl, c.page_number or page_number)
                li.label = self._text(lbl, lchars) or None
            elif li.text:
                mk = _BULLET_RE.match(li.text) or _NUMBER_RE.match(li.text)
                if mk:
                    li.label = mk.group(1)
                    li.text = _strip_marker(li.text)
            items.append(li)
        if not items:
            return
        ordered = ordered_hint not in ("", "None", "Disc", "Circle", "Square") or bool(
            items[0].label and re.match(r"\(?[\dA-Za-z]+[.)]?$", items[0].label) and items[0].label not in _BULLETS
        )
        lst = _El(type="L", page=items[0].page, bbox=_union([i.bbox for i in items]), path=path, order=items[0].order)
        lst.children = items
        lst.list_info = {"ordered": ordered}
        self.elements.append(lst)


def _tag_coverage(els: list[_El], pages: list[pymupdf.Page]) -> float:
    """Share of the pages' visible glyphs that the structure tree reaches (1.0 when there is no text)."""

    def size(e: _El) -> int:
        own = len(re.sub(r"\s", "", e.text or ""))
        return own + sum(size(c) for c in e.children)

    total = sum(len(re.sub(r"\s", "", pg.get_text("text", flags=_TEXT_FLAGS))) for pg in pages)
    if total == 0:
        return 1.0
    return min(1.0, sum(size(e) for e in els) / total)


# ---- reading order -------------------------------------------------------------------------


def _split_axis(items: list[tuple[Box, int]], axis: int, min_gap: float) -> list[list[tuple[Box, int]]]:
    lo, hi = axis, axis + 2
    s = sorted(items, key=lambda t: t[0][lo])
    groups = [[s[0]]]
    reach = s[0][0][hi]
    for it in s[1:]:
        if it[0][lo] >= reach + min_gap:
            groups.append([it])
        else:
            groups[-1].append(it)
        reach = max(reach, it[0][hi])
    return groups


def _xy_cut(items: list[tuple[Box, int]], rtl: bool = False, depth: int = 0) -> list[int]:
    """Recursive XY-cut: split on the widest whitespace, trying column (x) cuts first."""
    if len(items) <= 1 or depth > 60:
        return [i for _, i in sorted(items, key=lambda t: (round(t[0][1], 1), t[0][0]))]
    for axis, gap in ((0, 8.0), (1, -0.5)):
        groups = _split_axis(items, axis, gap)
        if len(groups) > 1:
            if axis == 0 and rtl:
                groups.reverse()
            return [i for g in groups for i in _xy_cut(g, rtl, depth + 1)]
    return [i for _, i in sorted(items, key=lambda t: (round(t[0][1], 1), t[0][0]))]


def _order_page(els: list[_El], mode: str, rtl: bool) -> list[_El]:
    if mode == "raw":
        return sorted(els, key=lambda e: e.order)
    head = sorted([e for e in els if e.type == "Header"], key=lambda e: (e.bbox[1], e.bbox[0]))
    tail_types = ("Footnote", "Footer")
    tail = sorted([e for e in els if e.type in tail_types], key=lambda e: (e.type == "Footer", e.bbox[1], e.bbox[0]))
    body = [e for e in els if e.type != "Header" and e.type not in tail_types]
    order = _xy_cut([(e.bbox, i) for i, e in enumerate(body)], rtl) if body else []
    return head + [body[i] for i in order] + tail


# ---- serialisation -------------------------------------------------------------------------


def _serialise(
    ordered: list[_El],
    opts: StructureRequest,
    page_map: dict[int, pymupdf.Page],
    tagged_mode: bool,
    rotations: dict[int, int] | None = None,
) -> tuple[list[dict], list[tuple[str, bytes]]]:
    """Flatten elements (parents before children), give ids/paths/reading order, render renditions."""
    out: list[dict] = []
    files: list[tuple[str, bytes]] = []
    counts: Counter = Counter()
    n_table = n_fig = 0
    xlsx_tables: list[tuple[str, dict]] = []

    def emit(e: _El, path: str, parent: str | None) -> str:
        eid = f"e{len(out) + 1}"
        d: dict[str, Any] = {
            "id": eid,
            "path": path,
            "type": e.type,
            "page": e.page + 1,
            "bounds": _r(e.bbox),
            "text": e.text,
            "reading_order_index": len(out),
        }
        if parent:
            d["parent"] = parent
        if e.font:
            d["font"] = e.font
        if e.chars is not None:
            d["chars"] = e.chars
        if "level" in e.extra:
            d["level"] = e.extra["level"]
        if "lang" in e.extra:
            d["lang"] = e.extra["lang"]
        if e.type in ("TD", "TH"):
            d.update({k: e.extra[k] for k in ("r", "c", "rowspan", "colspan") if k in e.extra})
        if e.label is not None and e.type == "LI":
            d["label"] = e.label
        out.append(d)
        return eid

    for e in ordered:
        seg = e.type
        counts[seg] += 1
        path = e.path or f"//Document/{seg}" + (f"[{counts[seg]}]" if counts[seg] > 1 else "")
        if e.path and not e.path.startswith("//"):
            path = "/" + e.path
        if e.type == "Table" and e.table is not None:
            n_table += 1
            t = e.table
            if "csv" in opts.table_format:
                t["csv_path"] = f"tables/table_{n_table}.csv"
                files.append((t["csv_path"], _csv_bytes(t)))
            if "xlsx" in opts.table_format:
                t["xlsx_path"] = f"tables/table_{n_table}.xlsx"
                files.append((t["xlsx_path"], _xlsx_bytes([(f"Table {n_table}", t)])))
                xlsx_tables.append((f"Table {n_table}", t))
            eid = emit(e, path, None)
            out[-1]["table"] = {k: v for k, v in t.items() if not k.startswith("_")}
            for ri, tr in enumerate(e.children):
                tr_path = tr.path or f"{path}/TR" + (f"[{ri + 1}]" if ri else "")
                tr_id = emit(tr, tr_path if tr_path.startswith("//") else "/" + tr_path, eid)
                cc: Counter = Counter()
                for cell in tr.children:
                    cc[cell.type] += 1
                    cp = cell.path or f"{tr_path}/{cell.type}" + (f"[{cc[cell.type]}]" if cc[cell.type] > 1 else "")
                    emit(cell, cp if cp.startswith("//") else "/" + cp, tr_id)
            continue
        if e.type == "Figure":
            n_fig += 1
            fig = dict(e.figure or {})
            page = page_map[e.page]
            try:
                png, w, h, dpi = _render_png(page, e.bbox, opts.figure_dpi, (rotations or {}).get(e.page, 0))
                fig.update({"image_path": f"figures/figure_{n_fig}.png", "dpi": dpi, "width": w, "height": h})
                files.append((fig["image_path"], png))
            except Exception as exc:  # noqa: BLE001 - an unrenderable clip leaves the element without image
                fig["error"] = f"could not render: {exc}"
            if fig.get("kind") == "tagged":
                fig["kind"] = (
                    "raster"
                    if page.get_images()
                    and any(
                        _inter(tuple(pymupdf.Rect(i["bbox"])), e.bbox) > 0.5 * _area(e.bbox)
                        for i in page.get_image_info()
                    )
                    else "vector"
                )
            emit(e, path, None)
            out[-1]["figure"] = fig
            continue
        if e.type == "L":
            eid = emit(e, path, None)
            ordered = bool((e.list_info or {}).get("ordered"))
            out[-1]["list"] = {"ordered": ordered, "items": [c.text for c in e.children]}
            out[-1]["text"] = "\n".join(c.text for c in e.children)
            for i, li in enumerate(e.children):
                lp = li.path or f"{path}/LI" + (f"[{i + 1}]" if i else "")
                emit(li, lp if lp.startswith("//") else "/" + lp, eid)
            continue
        emit(e, path, None)
    return out, files


# ---- structure endpoint --------------------------------------------------------------------


def _structure(fid: str, opts: StructureRequest, progress: ProgressFn) -> ToolResult:
    sf = store.get(fid)
    doc = _open(fid, opts.password)
    warnings: list[str] = []
    try:
        pages = _pages(opts.pages, doc.page_count)
        rotated = _unrotate(doc, pages)
        rotations = {p: rot for p, (rot, _) in rotated.items()}
        cat = doc.pdf_catalog()
        tagged = _is_tagged(doc, cat)
        lang = opts.language or _catalog_lang(doc, cat)
        rtl = bool(lang and lang.lower().startswith(_RTL_LANGS))
        page_map = {p: doc[p] for p in pages}
        page_rects = {p: page_map[p].rect for p in pages}
        per_page: dict[int, list[_El]] = {p: [] for p in pages}
        mode = "layout"

        if tagged and opts.use_tags:
            progress(0.1, "Reading the structure tree")
            try:
                tg = _Tagged(sf.fs_path, opts.password, doc, pages, opts, {p: m for p, (_, m) in rotated.items()})
                try:
                    els = tg.walk()
                finally:
                    tg.close()
                want = set(opts.elements)
                keep = {"Table", "TR", "TD", "TH"} if "tables" in want else set()
                keep |= {"Figure"} if "figures" in want else set()
                all_els = els
                els = [e for e in els if e.type in keep or ("text" in want and e.type not in ("Table", "Figure"))]
                coverage = _tag_coverage(all_els, [page_map[p] for p in pages])
                if any(e.text or e.type in ("Figure", "Table") for e in els) and coverage >= 0.5:
                    mode = "tagged"
                    for e in els:
                        per_page.setdefault(e.page, []).append(e)
                elif coverage < 0.5:
                    warnings.append(
                        f"The tags cover only {round(coverage * 100)}% of the text; used layout analysis instead."
                    )
                else:
                    warnings.append("The structure tree has no marked content; used layout analysis instead.")
            except Exception as exc:  # noqa: BLE001 - broken tags: fall back to layout analysis
                warnings.append(f"The structure tree could not be read ({type(exc).__name__}); used layout analysis.")

        if mode == "layout":
            for i, p in enumerate(pages):
                progress(0.1 + 0.6 * i / max(1, len(pages)), f"Analysing page {p + 1}")
                els, _ = _layout_page(page_map[p], p, opts)
                per_page[p] = els
            # composed text first (classification uses it), then types, then lists
            for els in per_page.values():
                for e in els:
                    if e.type == "P":
                        e.extra["strip_label"] = False
                        _finish_text(e, opts)
            _classify(per_page, page_rects, opts)
            for p, els in per_page.items():
                for e in els:
                    if e.label is not None and e.type == "P":
                        e.extra["strip_label"] = True
                        _finish_text(e, opts)
                per_page[p] = _group_lists(els) if opts.detect_lists else els
                for e in per_page[p]:
                    if e.label is not None and e.type == "P":  # lone numbered paragraph: keep its number
                        e.extra["strip_label"] = False
                        _finish_text(e, opts)

        progress(0.75, "Ordering and rendering")
        ordered: list[_El] = []
        order_mode = opts.reading_order
        for p in pages:
            els = per_page.get(p, [])
            if mode == "tagged" and order_mode == "auto":
                ordered += els  # the structure tree order is the author's reading order
            else:
                ordered += _order_page(els, "xy-cut" if order_mode == "auto" else order_mode, rtl)
        elements, files = _serialise(ordered, opts, page_map, mode == "tagged", rotations)
        result = {
            "version": SCHEMA_VERSION,
            "source": {
                "name": sf.name,
                "pages": doc.page_count,
                "pages_extracted": [p + 1 for p in pages],
                "tagged": tagged,
                "mode": mode,
                "language": lang,
                "coordinate_system": COORDINATES,
            },
            "pages": [
                {
                    "page": p + 1,
                    "width": round(page_rects[p].width, 2),
                    "height": round(page_rects[p].height, 2),
                    "rotation": rotations.get(p, 0),
                }
                for p in pages
            ],
            "elements": elements,
            "tables_count": sum(1 for e in elements if e["type"] == "Table"),
            "figures_count": sum(1 for e in elements if e["type"] == "Figure"),
            "elements_count": len(elements),
        }
    finally:
        doc.close()

    progress(0.9, "Writing the zip")
    blob = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
    out_id, out_path = store.output_path(with_suffix(sf.name, "-structure", ".zip"))
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("structuredData.json", blob)
        for name, data in files:
            z.writestr(name, data)
    zsf = store.register_output(out_id, out_path, "application/zip")
    if not elements:
        warnings.append("No content was found on the selected pages (is it a scan? run OCR first).")
    return ToolResult(outputs=[file_out(zsf)], data=_cap_data(result), warnings=warnings)


def _cap_data(result: dict, key: str = "elements") -> dict:
    """The result as ``ToolResult.data``, trimmed to ~1 MB with ``truncated`` set when it had to be."""
    size = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
    if size <= DATA_LIMIT:
        return {**result, "truncated": False}
    data = dict(result)
    items = [{k: v for k, v in it.items() if k != "chars"} for it in result.get(key, [])]
    total = len(items)
    while items and len(json.dumps({**data, key: items}, ensure_ascii=False).encode("utf-8")) > DATA_LIMIT:
        items = items[: max(0, int(len(items) * 0.8))]
    data[key] = items
    data.update({"truncated": True, f"{key}_total": total, f"{key}_shown": len(items)})
    return data


@router.post("/structure", response_model=JobOut)
def structure(req: StructureRequest):
    if not req.elements:
        raise HTTPException(status_code=400, detail="Choose at least one of: text, tables, figures")
    if "tables" in req.elements and not req.table_format:
        req.table_format = ["csv"]
    _, _, all_pages = _check_file(req.file_id, req.password)
    _pages(req.pages, len(all_pages))

    def work(progress: ProgressFn) -> ToolResult:
        return _structure(req.file_id, req, progress)

    return jobs.submit(work)


# ---- tables endpoint -----------------------------------------------------------------------


@router.post("/tables", response_model=ToolResult)
def tables(req: TablesRequest):
    sf = store.get(req.file_id)
    doc = _open(req.file_id, req.password)
    found: list[dict] = []
    try:
        sel = _pages(req.pages, doc.page_count)
        _unrotate(doc, sel)
        for p in sel:
            page = doc[p]
            words = _words(page)
            lines = _page_lines(page, False)
            rulings = _rulings(page)
            for t in _find_tables(page, req.strategy):
                model = _table_model(t, words, lines, True, rulings)
                model.pop("_row_edges", None)
                bbox = model.pop("_bbox")
                if not any(c["text"] for c in model["cells"]):
                    continue
                found.append({"index": len(found) + 1, "page": p + 1, "bounds": _r(bbox), **model})
    finally:
        doc.close()
    if not found:
        return ToolResult(
            data={"tables_count": 0, "tables": []},
            warnings=["No tables were found. Try the 'text' strategy for tables without ruling lines."],
        )
    stem = Path(sf.name).stem
    outputs = []
    if req.format == "csv":
        blobs = [(f"{stem}-p{t['page']}-table{t['index']}.csv", _csv_bytes(t)) for t in found]
        if len(blobs) <= 20:
            outputs += [file_out(store.save_bytes(b, n, "text/csv")) for n, b in blobs]
        if len(blobs) > 1:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for n, b in blobs:
                    z.writestr(n, b)
            outputs.insert(0, file_out(store.save_bytes(buf.getvalue(), f"{stem}-tables.zip", "application/zip")))
    elif req.format == "xlsx":
        data = _xlsx_bytes([(f"p{t['page']} table {t['index']}", t) for t in found])
        ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        outputs.append(file_out(store.save_bytes(data, f"{stem}-tables.xlsx", ctype)))
    else:
        blob = json.dumps({"tables": found}, ensure_ascii=False, indent=2).encode("utf-8")
        outputs.append(file_out(store.save_bytes(blob, f"{stem}-tables.json", "application/json")))
    result = {"tables_count": len(found), "tables": found}
    return ToolResult(outputs=outputs, data=_cap_data(result, "tables"))


# ---- figures endpoint ----------------------------------------------------------------------


@router.post("/figures", response_model=ToolResult)
def figures(req: FiguresRequest):
    sf = store.get(req.file_id)
    doc = _open(req.file_id, req.password)
    figs: list[dict] = []
    buf = io.BytesIO()
    try:
        sel = _pages(req.pages, doc.page_count)
        rotations = {p: rot for p, (rot, _) in _unrotate(doc, sel).items()}
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sel:
                page = doc[p]
                rasters = _raster_figures(page, req.min_size_pt)
                found = list(rasters)
                if req.include_vector:
                    rulings = _rulings(page)
                    zones = [_table_model(t, [], [], True, rulings)["_bbox"] for t in _find_tables(page, "lines")]
                    found += _vector_figures(page, req.min_size_pt, zones, _page_lines(page, False), rasters)
                found.sort(key=lambda f: (round(f["bbox"][1]), f["bbox"][0]))
                for f in found:
                    n = len(figs) + 1
                    png, w, h, dpi = _render_png(page, f["bbox"], req.dpi, rotations.get(p, 0))
                    path = f"figures/figure_{n}.png"
                    z.writestr(path, png)
                    entry = {"index": n, "page": p + 1, "kind": f["kind"], "bounds": _r(f["bbox"]),
                             "image_path": path, "width": w, "height": h, "dpi": dpi,
                             "page_rotation": rotations.get(p, 0)}  # fmt: skip
                    if f["kind"] == "raster":
                        entry.update({"xref": f["xref"], "native_width": f["image_width"],
                                      "native_height": f["image_height"]})  # fmt: skip
                    else:
                        entry["paths"] = f["paths"]
                    figs.append(entry)
            if figs:
                z.writestr("figures.json", json.dumps({"figures": figs}, indent=2))
    finally:
        doc.close()
    if not figs:
        return ToolResult(data={"figures_count": 0, "figures": []}, warnings=["No figures were found on those pages."])
    out = store.save_bytes(buf.getvalue(), with_suffix(sf.name, "-figures", ".zip"), "application/zip")
    return ToolResult(outputs=[file_out(out)], data=_cap_data({"figures_count": len(figs), "figures": figs}, "figures"))


# ---- text blocks endpoint ------------------------------------------------------------------


@router.post("/text-blocks", response_model=ToolResult)
def text_blocks(req: TextBlocksRequest):
    sf = store.get(req.file_id)
    doc = _open(req.file_id, req.password)
    pages_out = []
    count = 0
    try:
        sel = _pages(req.pages, doc.page_count)
        rotations = {p: rot for p, (rot, _) in _unrotate(doc, sel).items()}
        for p in sel:
            page = doc[p]
            items: list[dict] = []
            if req.granularity == "words":
                for w in page.get_text("words", flags=_TEXT_FLAGS):
                    items.append({"text": w[4], "bounds": _r(w[:4]), "block": w[5], "line": w[6], "word": w[7]})
            elif req.granularity == "blocks":
                for b in page.get_text("blocks", flags=_TEXT_FLAGS):
                    if b[6] != 0 or not b[4].strip():
                        continue
                    items.append({"text": b[4].strip(), "bounds": _r(b[:4]), "block": b[5]})
            else:
                kind = "rawdict" if req.granularity == "chars" else "dict"
                d = page.get_text(kind, flags=_TEXT_FLAGS)
                for bno, b in enumerate(d.get("blocks", [])):
                    if b.get("type") != 0:
                        continue
                    for lno, ln in enumerate(b.get("lines", [])):
                        if req.granularity == "lines":
                            text = "".join(s.get("text", "") for s in ln["spans"])
                            if not text.strip():
                                continue
                            it: dict[str, Any] = {"text": text.strip(), "bounds": _r(ln["bbox"]), "block": bno,
                                                  "line": lno, "dir": _r(ln.get("dir", (1, 0)))[:2]}  # fmt: skip
                            if req.include_styling and ln["spans"]:
                                s = max(ln["spans"], key=lambda s: len(s.get("text", "")))
                                f = _clean_font(s.get("font", ""))
                                it["font"] = {"name": f, "size": round(s["size"], 2), "weight": _weight(f, s["flags"]),
                                              "italic": _italic(f, s["flags"]), "color": _hex(s["color"])}  # fmt: skip
                            items.append(it)
                            continue
                        for s in ln.get("spans", []):
                            f = _clean_font(s.get("font", ""))
                            for ch in s.get("chars", []):
                                it = {"text": ch["c"], "bounds": _r(ch["bbox"]), "block": bno, "line": lno}
                                if req.include_styling:
                                    it["font"] = {"name": f, "size": round(s["size"], 2), "color": _hex(s["color"])}
                                items.append(it)
            count += len(items)
            pages_out.append(
                {"page": p + 1, "width": round(page.rect.width, 2), "height": round(page.rect.height, 2),
                 "rotation": rotations.get(p, 0), "items": items}
            )  # fmt: skip
    finally:
        doc.close()
    result = {"granularity": req.granularity, "count": count, "pages": pages_out,
              "coordinate_system": COORDINATES}  # fmt: skip
    blob = json.dumps(result, ensure_ascii=False).encode("utf-8")
    out = store.save_bytes(blob, with_suffix(sf.name, f"-{req.granularity}", ".json"), "application/json")
    data = result
    if len(blob) > DATA_LIMIT:  # keep whole pages while they fit
        kept, size = [], 200
        for pg in pages_out:
            s = len(json.dumps(pg, ensure_ascii=False).encode("utf-8"))
            if size + s > DATA_LIMIT:
                break
            kept.append(pg)
            size += s
        data = {**result, "pages": kept, "truncated": True, "pages_total": len(pages_out), "pages_shown": len(kept)}
    else:
        data = {**result, "truncated": False}
    warnings = [] if count else ["No text was found on those pages (is it a scan? run OCR first)."]
    return ToolResult(outputs=[file_out(out)], data=data, warnings=warnings)


# ---- info endpoint -------------------------------------------------------------------------


def _is_tagged(doc: pymupdf.Document, cat: int) -> bool:
    try:
        has_tree = doc.xref_get_key(cat, "StructTreeRoot")[0] != "null"
        mi = doc.markinfo or {}
        return bool(has_tree and mi.get("Marked"))
    except Exception:  # noqa: BLE001
        return False


def _catalog_lang(doc: pymupdf.Document, cat: int) -> str | None:
    try:
        t, v = doc.xref_get_key(cat, "Lang")
    except Exception:  # noqa: BLE001
        return None
    if t == "string" and v.strip():
        return v.strip()
    return None


def _xmp_summary(xml: str) -> dict[str, Any]:
    def grab(pattern: str) -> str | None:
        m = re.search(pattern, xml, re.S)
        return m.group(1).strip() if m else None

    def prop(ns: str, name: str) -> str | None:
        return grab(rf"<{ns}:{name}>\s*([^<]+?)\s*</{ns}:{name}>") or grab(rf'{ns}:{name}\s*=\s*"([^"]*)"')

    title = grab(r"<dc:title>.*?<rdf:li[^>]*>([^<]*)</rdf:li>")
    creator = grab(r"<dc:creator>.*?<rdf:li[^>]*>([^<]*)</rdf:li>")
    return {
        "present": bool(xml.strip()),
        "size": len(xml.encode("utf-8")),
        "title": title,
        "creator": creator,
        "creator_tool": prop("xmp", "CreatorTool"),
        "producer": prop("pdf", "Producer"),
        "create_date": prop("xmp", "CreateDate"),
        "modify_date": prop("xmp", "ModifyDate"),
        "pdfa_part": prop("pdfaid", "part"),
        "pdfa_conformance": prop("pdfaid", "conformance"),
        "pdfua_part": prop("pdfuaid", "part"),
        "pdfx_version": prop("pdfx", "GTS_PDFXVersion") or prop("pdfxid", "GTS_PDFXVersion"),
    }


_ENC_NAMES = {"aesv3": "AES-256", "aesv2": "AES-128", "aes": "AES-128", "rc4": "RC4", "none": "none"}
_JS_KEYS = re.compile(r"/S\s*/JavaScript|/JS\s*[(<\[\d]|/JavaScript\s")


def _info(file_id: str, password: str | None) -> dict[str, Any]:
    import pikepdf

    sf = store.get(file_id)
    doc = _open(file_id, password)
    try:
        cat = doc.pdf_catalog()
        meta = {k: v for k, v in (doc.metadata or {}).items() if v and k not in ("format", "encryption")}
        try:
            xml = doc.get_xml_metadata() or ""
        except Exception:  # noqa: BLE001
            xml = ""
        xmp = _xmp_summary(xml)
        fonts: dict[int, dict] = {}
        image_xrefs: set[int] = set()
        sizes: dict[tuple, list[int]] = defaultdict(list)
        annots = widgets = file_annots = 0
        signatures = signed = 0
        for i, page in enumerate(doc):
            r = page.rect
            sizes[(round(r.width, 1), round(r.height, 1), page.rotation)].append(i + 1)
            for f in page.get_fonts(full=True):
                if f[0] <= 0 or f[0] in fonts:
                    continue
                fonts[f[0]] = {
                    "name": _clean_font(f[3]) or f[4],
                    "type": f[2],
                    "encoding": f[5],
                    "embedded": f[1] not in ("n/a", "", None),
                    "subset": bool(_SUBSET_RE.match(f[3] or "")),
                }
            image_xrefs.update(im[0] for im in page.get_images(full=True))
            for a in page.annots() or []:
                annots += 1
                if a.type[0] == pymupdf.PDF_ANNOT_FILE_ATTACHMENT:
                    file_annots += 1
            for w in page.widgets() or []:
                widgets += 1
                if w.field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE:
                    signatures += 1
                    try:
                        if doc.xref_get_key(w.xref, "V")[0] != "null":
                            signed += 1
                    except Exception:  # noqa: BLE001
                        pass
        has_js = False
        for xref in range(1, min(doc.xref_length(), 50000)):
            try:
                if _JS_KEYS.search(doc.xref_object(xref, compressed=True)):
                    has_js = True
                    break
            except Exception:  # noqa: BLE001
                continue
        acro = doc.xref_get_key(cat, "AcroForm")
        xfa = False
        if acro[0] != "null":
            try:
                if acro[0] == "xref":
                    xfa = doc.xref_get_key(int(acro[1].split()[0]), "XFA")[0] != "null"
                else:
                    xfa = "/XFA" in acro[1]
            except Exception:  # noqa: BLE001
                pass
        output_intents = doc.xref_get_key(cat, "OutputIntents")[0] != "null"
        ocgs = doc.get_ocgs() or {}
        info: dict[str, Any] = {
            "name": sf.name,
            "file_size": sf.size,
            "page_count": doc.page_count,
            "pdf_version": (doc.metadata or {}).get("format", "").replace("PDF ", "") or None,
            "tagged": _is_tagged(doc, cat),
            "language": _catalog_lang(doc, cat),
            "metadata": meta,
            "xmp": xmp,
            "fonts_count": len(fonts),
            "fonts": sorted(fonts.values(), key=lambda f: f["name"].lower()),
            "images_count": len(image_xrefs),
            "annotations_count": annots,
            "forms": {"present": bool(widgets) or acro[0] != "null", "fields": widgets, "xfa": xfa},
            "signatures": {"present": signatures > 0, "fields": signatures, "signed": signed},
            "standards": {
                "pdfa": f"PDF/A-{xmp['pdfa_part']}{(xmp['pdfa_conformance'] or '').lower()}"
                if xmp["pdfa_part"]
                else None,
                "pdfua": f"PDF/UA-{xmp['pdfua_part']}" if xmp["pdfua_part"] else None,
                "pdfx": xmp["pdfx_version"],
                "output_intents": output_intents,
            },
            "page_sizes": [
                {"width": w, "height": h, "rotation": rot, "count": len(pg), "pages": _compact_pages(pg)}
                for (w, h, rot), pg in sorted(sizes.items(), key=lambda kv: kv[1][0])
            ],
            "has_javascript": has_js,
            "attachments_count": doc.embfile_count() + file_annots,
            "outline_items": len(doc.get_toc(simple=True)),
            "layers_count": len(ocgs),
        }
    finally:
        doc.close()
    try:
        with pikepdf.open(sf.fs_path, password=password or "") as pdf:
            info["pdf_version"] = pdf.pdf_version
            info["linearized"] = bool(pdf.is_linearized)
            enc = pdf.is_encrypted
            perms: dict[str, bool] = {}
            if enc:
                a = pdf.allow
                perms = {
                    "print": bool(a.print_lowres),
                    "print_high_quality": bool(a.print_highres),
                    "modify": bool(a.modify_other),
                    "assemble": bool(a.modify_assembly),
                    "fill_forms": bool(a.modify_form),
                    "annotate": bool(a.modify_annotation),
                    "extract": bool(a.extract),
                    "accessibility": bool(a.accessibility),
                }
            ei = pdf.encryption if enc else None
            info["encrypted"] = bool(enc)
            info["encryption"] = (
                {"method": _ENC_NAMES.get(m, m), "bits": ei.bits, "revision": ei.R}
                if ei and (m := str(ei.stream_method).split(".")[-1])
                else None
            )
            info["permissions"] = perms or None
    except Exception:  # noqa: BLE001 - pikepdf is a bonus; MuPDF already validated the file
        info.setdefault("linearized", None)
        info.setdefault("encrypted", None)
        info.setdefault("permissions", None)
    return info


def _compact_pages(pages: list[int]) -> str:
    parts, start, prev = [], pages[0], pages[0]
    for p in pages[1:]:
        if p == prev + 1:
            prev = p
            continue
        parts.append(f"{start}-{prev}" if prev > start else str(start))
        start = prev = p
    parts.append(f"{start}-{prev}" if prev > start else str(start))
    return ",".join(parts)


@router.get("/info/{file_id}")
def info_get(
    file_id: str,
    password: str | None = Query(default=None, description="Deprecated: prefer the X-PDF-Password header"),
    x_pdf_password: str | None = Header(default=None),
) -> dict[str, Any]:
    """API-oriented file summary (JSON). Send the password in ``X-PDF-Password`` to keep it out of logs."""
    return _info(file_id, x_pdf_password or password)


@router.post("/info", response_model=ToolResult)
def info_post(req: InfoRequest):
    return ToolResult(data=_info(req.file_id, req.password))


# ---- structure blocks (viewer Liquid Mode) -------------------------------------------------

STRUCTURE_BLOCKS_MAX_PAGES = 500
_BLOCK_KIND = {
    "Title": "heading",
    "P": "paragraph",
    "Caption": "caption",
    "Footnote": "note",
    "Quote": "quote",
    "Code": "code",
    "Header": "paragraph",
    "Footer": "paragraph",
}


def _table_rows(table: dict) -> list[list[dict]]:
    rows: list[list[dict]] = [[] for _ in range(int(table.get("rows") or 0))]
    for cell in sorted(table.get("cells") or [], key=lambda c: (c.get("r", 0), c.get("c", 0))):
        r = int(cell.get("r", 0))
        while r >= len(rows):
            rows.append([])
        rows[r].append(
            {
                "text": cell.get("text") or "",
                "header": bool(cell.get("header")),
                "rowspan": int(cell.get("rowspan") or 1),
                "colspan": int(cell.get("colspan") or 1),
            }
        )
    return [r for r in rows if r]


def structure_blocks(doc: pymupdf.Document, path: Path, password: str | None, pages: list[int]) -> dict[str, Any]:
    """Reading blocks from the structure tree of a tagged PDF (``tagged: False`` otherwise).

    Blocks are in structure-tree (reading) order. ``bbox`` uses the same unrotated top-left space
    as ``/structure``; ``pages[].rotation`` tells the viewer how the page is displayed.
    """
    cat = doc.pdf_catalog()
    tagged = _is_tagged(doc, cat)
    lang = _catalog_lang(doc, cat)
    rotated = _unrotate(doc, pages)
    info: dict[str, Any] = {
        "tagged": tagged,
        "mode": "untagged",
        "language": lang,
        "rtl": bool(lang and lang.lower().startswith(_RTL_LANGS)),
        "page_count": doc.page_count,
        "pages": [
            {
                "page": p + 1,
                "width": round(doc[p].rect.width, 2),
                "height": round(doc[p].rect.height, 2),
                "rotation": rotated.get(p, (0, None))[0],
            }
            for p in pages
        ],
        "blocks": [],
        "warnings": [],
    }
    if not tagged:
        return info
    opts = StructureRequest(file_id="-", include_styling=False, table_format=["csv"])
    try:
        tg = _Tagged(path, password, doc, pages, opts, {p: m for p, (_, m) in rotated.items()})
        try:
            els = tg.walk()
        finally:
            tg.close()
    except Exception as exc:  # noqa: BLE001 - broken tags: the viewer falls back to its own layout
        info["warnings"].append(f"The structure tree could not be read ({type(exc).__name__}).")
        return info
    coverage = _tag_coverage(els, [doc[p] for p in pages])
    if coverage < 0.5 or not any(e.text or e.type in ("Figure", "Table") for e in els):
        info["warnings"].append(f"The tags cover only {round(coverage * 100)}% of the text.")
        return info
    blocks: list[dict[str, Any]] = []
    wanted = set(pages)
    for e in els:
        if e.page not in wanted:
            continue
        b: dict[str, Any] = {"id": f"b{len(blocks) + 1}", "type": e.type, "page": e.page + 1, "bbox": _r(e.bbox)}
        if re.fullmatch(r"H[1-6]", e.type) or e.type == "Title":
            b.update(kind="heading", level=int(e.extra.get("level") or 1), text=e.text)
        elif e.type == "Figure":
            fig = e.figure or {}
            b.update(kind="figure", alt=fig.get("alt_text") or "", text=e.text or "")
        elif e.type == "Table" and e.table is not None:
            b.update(kind="table", rows=_table_rows(e.table), header_rows=int(e.table.get("header_rows") or 0))
        elif e.type == "L":
            b.update(
                kind="list",
                ordered=bool((e.list_info or {}).get("ordered")),
                items=[c.text for c in e.children],
                labels=[c.label for c in e.children],
            )
        elif e.type in ("TR", "TD", "TH", "LI"):
            continue  # already part of their table / list
        else:
            if not e.text:
                continue
            b.update(kind=_BLOCK_KIND.get(e.type, "paragraph"), text=e.text)
        blocks.append(b)
    info["mode"] = "tagged"
    info["blocks"] = blocks
    return info


@router.get("/structure-blocks/{file_id}")
def structure_blocks_get(
    file_id: str,
    pages: str = Query(default="all", max_length=200),
    x_pdf_password: str | None = Header(default=None),
) -> dict[str, Any]:
    """Headings, paragraphs, lists, tables (with cells) and figures (with bbox) of a tagged PDF.

    Used by the viewer's Liquid Mode; ``tagged`` is false (and ``blocks`` empty) for untagged PDFs,
    which the viewer reflows with its own font-size heuristics. Send the password in
    ``X-PDF-Password``. At most ``STRUCTURE_BLOCKS_MAX_PAGES`` pages are read per request.
    """
    sf = store.get(file_id)
    doc = _open(file_id, x_pdf_password)
    try:
        sel = _pages(pages, doc.page_count)
        truncated = len(sel) > STRUCTURE_BLOCKS_MAX_PAGES
        sel = sel[:STRUCTURE_BLOCKS_MAX_PAGES]
        out = structure_blocks(doc, sf.fs_path, x_pdf_password, sel)
    finally:
        doc.close()
    out["truncated"] = truncated
    if truncated:
        out["warnings"].append(f"Only the first {STRUCTURE_BLOCKS_MAX_PAGES} selected pages were read.")
    return out
