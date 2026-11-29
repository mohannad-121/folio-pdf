"""Advanced document comparison (Acrobat Pro "Compare Files").

Pipeline, all on PyMuPDF:

1. **Extract** every selected page: words with boxes (in displayed, rotation-aware space), block/line
   numbers, a low-resolution grayscale thumbnail and, on demand, spans (font/size/colour), images
   (``get_image_info`` digests) and vector paths (``get_drawings``).
2. **Detect the document type** (``mode='auto'``) from a sample of pages: scanned (little text, mostly image),
   spreadsheet (grid lines + numeric tokens), drawing (many vector paths), presentation (landscape,
   few words), otherwise text and graphics.
3. **Align pages**: a similarity matrix from word 3-gram shingles (Jaccard) and thumbnail
   correlation is solved with Needleman-Wunsch (a gap = an inserted or deleted page). Unaligned
   pages that still look alike become *moved* pages; leftovers inside the same gap are paired as
   heavily edited pages by a second alignment on word-sequence (LCS) similarity.
4. **Diff each pair**: a word-level ``difflib`` diff on normalised words mapped back to boxes (adjacent
   words merged into regions), formatting changes on equal words, image digests and vector path
   signatures, and a pixel diff with connected components for whatever the object diff cannot
   explain (everything, for scanned pages). The ``content-flow`` mode instead diffs the words of
   all pages as one stream, so re-paginated (reflowed) text is not reported as changed.
5. **Report**: a side-by-side PDF (cover summary, one landscape sheet per pair with numbered,
   colour-coded change marks, and a change list), a JSON report, or an annotated copy of the new
   document (``/annotate``) with real Highlight / Square / Caret / Text annotations.
"""

from __future__ import annotations

import difflib
import html
import json
import math
import re
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import pymupdf
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from ..jobs import jobs
from ..pdfutil import file_out, open_pdf, save_doc, with_suffix
from ..schemas import JobOut, ToolResult, parse_page_spec
from ..storage import store
from .edit import disp_list, show_page_upright, to_page_space

router = APIRouter(prefix="/api/comparison", tags=["comparison"])

# ---- plan metadata (merged into app.plans) ---------------------------------------------------

TOOL_TIERS: dict[str, str] = {"compare-pro": "pro", "compare-annotate": "pro"}
TOOL_LABELS: dict[str, str] = {
    "compare-pro": "Compare Files (advanced)",
    "compare-annotate": "Compare and mark up",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/comparison/compare"): "compare-pro",
    ("POST", "/api/comparison/annotate"): "compare-annotate",
}
MULTI_INPUT_TOOLS: set[str] = {"compare-pro", "compare-annotate"}
NON_TASK_TOOLS: set[str] = set()
FEATURES: dict[str, list[str]] = {
    "pro": ["Advanced compare: page matching, text, formatting and graphics diff, side-by-side report"],
}

# ---- constants -------------------------------------------------------------------------------

Mode = Literal[
    "auto", "text", "content-flow", "text-and-graphics", "scanned", "presentation", "drawing", "spreadsheet"
]

MODES: list[dict[str, str]] = [
    {
        "value": "auto",
        "label": "Automatic",
        "description": "Detect the document type from its pages and pick the best method.",
    },
    {
        "value": "text",
        "label": "Text only",
        "description": "Word-level text and formatting differences; graphics are ignored.",
    },
    {
        "value": "content-flow",
        "label": "Content flow (reflowed text)",
        "description": "Compares the text as one continuous stream, so text that moved to another page after "
        "re-pagination is not reported; headers and footers shifted at page breaks are ignored.",
    },
    {
        "value": "text-and-graphics",
        "label": "Text and graphics",
        "description": "Text, formatting, images and vector art, plus a visual check of everything else.",
    },
    {
        "value": "scanned",
        "label": "Scanned documents",
        "description": "Pixel comparison with registration correction; uses an OCR text layer when both have one.",
    },
    {
        "value": "presentation",
        "label": "Presentations / slides",
        "description": "Slide-aware matching, moved text boxes, images and shapes.",
    },
    {
        "value": "drawing",
        "label": "Drawings / plans",
        "description": "Vector-path comparison for CAD and engineering drawings, with label text.",
    },
    {
        "value": "spreadsheet",
        "label": "Spreadsheets / reports",
        "description": "Row-by-row cell comparison for tables and financial statements.",
    },
]

CHANGE_TYPES = [
    "text-insert",
    "text-delete",
    "text-replace",
    "formatting",
    "image-added",
    "image-removed",
    "image-changed",
    "vector-changed",
    "page-inserted",
    "page-deleted",
    "page-moved",
]

ChangeType = Literal[
    "text-insert",
    "text-delete",
    "text-replace",
    "formatting",
    "image-added",
    "image-removed",
    "image-changed",
    "vector-changed",
    "page-inserted",
    "page-deleted",
    "page-moved",
]

TYPE_LABELS = {
    "text-insert": "Text inserted",
    "text-delete": "Text deleted",
    "text-replace": "Text replaced",
    "formatting": "Formatting",
    "image-added": "Image added",
    "image-removed": "Image removed",
    "image-changed": "Image changed",
    "vector-changed": "Graphics changed",
    "page-inserted": "Page inserted",
    "page-deleted": "Page deleted",
    "page-moved": "Page moved",
}

RED = (0.85, 0.15, 0.15)
GREEN = (0.10, 0.62, 0.25)
AMBER = (0.96, 0.62, 0.04)
BLUE = (0.20, 0.42, 0.90)
PURPLE = (0.58, 0.32, 0.82)
GRAY = (0.45, 0.45, 0.45)

# (colour on the old side, colour on the new side)
TYPE_COLORS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "text-insert": (GREEN, GREEN),
    "text-delete": (RED, RED),
    "text-replace": (AMBER, AMBER),
    "formatting": (PURPLE, PURPLE),
    "image-added": (GREEN, GREEN),
    "image-removed": (RED, RED),
    "image-changed": (AMBER, AMBER),
    "vector-changed": (AMBER, AMBER),
    "page-inserted": (GREEN, GREEN),
    "page-deleted": (RED, RED),
    "page-moved": (BLUE, BLUE),
}

MAX_DATA_CHANGES = 2000
MAX_REPORT_CHANGES = 10000
MAX_ALIGN_CELLS = 4_000_000
MAX_FLOW_WORDS = 400_000  # words per document in content-flow mode (one diff over the whole stream)
FLOW_BAND = 0.06  # top/bottom fraction of a page treated as header/footer at page breaks (content flow)
MAX_PATHS_PER_PAGE = 20000
MAX_COMPONENTS_PER_PAGE = 300
ASYNC_PAGE_THRESHOLD = 30  # total selected pages above which a request runs as a background job
MAX_DIFF_PIXELS = 6_000_000  # per rendered page in the pixel diff
GAP_RATIO = 0.4  # minimum word-sequence similarity for pairing heavily edited pages
EXCERPT = 300
AUTHOR = "AM PDF Editor Compare"


@dataclass(frozen=True)
class ModeParams:
    text: bool
    graphics: bool
    pixel: bool
    w_text: float  # weight of text similarity in page alignment
    geometric: bool = False  # order words by rows (spreadsheets) instead of content order
    blocks: bool = False  # detect moved text boxes (presentations)
    grid: float = 0.5  # vector coordinate rounding, points
    shift: bool = False  # search a small registration shift before pixel diff (scans)
    thresholds: tuple[float, float, float] = (0.3, 0.55, 0.2)  # align, moved, gap-fill


MODE_PARAMS: dict[str, ModeParams] = {
    "text": ModeParams(text=True, graphics=False, pixel=False, w_text=0.85),
    "content-flow": ModeParams(text=True, graphics=False, pixel=False, w_text=0.85),
    "text-and-graphics": ModeParams(text=True, graphics=True, pixel=True, w_text=0.8),
    "scanned": ModeParams(text=True, graphics=False, pixel=True, w_text=0.5, shift=True, thresholds=(0.5, 0.7, 0.35)),
    "presentation": ModeParams(text=True, graphics=True, pixel=True, w_text=0.6, blocks=True),
    "drawing": ModeParams(text=True, graphics=True, pixel=True, w_text=0.4, grid=1.0, thresholds=(0.35, 0.6, 0.25)),
    "spreadsheet": ModeParams(text=True, graphics=True, pixel=True, w_text=0.8, geometric=True),
}

# ---- request models --------------------------------------------------------------------------


class IgnoreRegion(BaseModel):
    """A rectangle (displayed page space, points, top-left origin) excluded from the comparison."""

    page: int | None = Field(default=None, ge=1, description="1-based page in that document; omit for every page")
    rect: tuple[float, float, float, float]
    doc: Literal["old", "new", "both"] = "both"

    @field_validator("rect")
    @classmethod
    def _valid_rect(cls, v: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        x0, y0, x1, y1 = v
        if x1 <= x0 or y1 <= y0:
            raise ValueError("rect must be [x0, y0, x1, y1] with x1 > x0 and y1 > y0")
        return v


_REGION_RE = re.compile(
    r"^\s*(?:(?P<doc>old|new|both)\s*:)?\s*(?:(?P<page>\d+|\*)\s*:)?\s*"
    r"(?P<r>-?[\d.]+\s*[, ]\s*-?[\d.]+\s*[, ]\s*-?[\d.]+\s*[, ]\s*-?[\d.]+)\s*$",
    re.IGNORECASE,
)


def parse_regions(text: str) -> list[dict[str, Any]]:
    """Parse ``"1: 0,0,595,60; new:*:0,790,595,842"`` into region dicts (``[doc:][page|*:]x0,y0,x1,y1``)."""
    out: list[dict[str, Any]] = []
    for part in re.split(r"[;\n]+", text or ""):
        if not part.strip():
            continue
        m = _REGION_RE.match(part)
        if not m:
            raise ValueError(f"Bad ignore region {part.strip()!r}; use [old:|new:][page:]x0,y0,x1,y1")
        nums = [float(x) for x in re.split(r"[,\s]+", m.group("r").strip()) if x]
        page = m.group("page")
        out.append(
            {
                "doc": (m.group("doc") or "both").lower(),
                "page": None if page in (None, "*") else int(page),
                "rect": nums,
            }
        )
    return out


class CompareOptions(BaseModel):
    ignore_case: bool = False
    ignore_whitespace: bool = False
    ignore_punctuation: bool = False
    ignore_headers_footers: bool = False
    ignore_regions: list[IgnoreRegion] = Field(default_factory=list)
    match_moved_pages: bool = True
    detect_formatting: bool = True
    visual_dpi: int = Field(default=60, ge=24, le=100)
    pixel_threshold: int = Field(default=48, ge=1, le=255)
    min_change_area_pt: float = Field(default=6.0, ge=0, le=1_000_000)

    @field_validator("ignore_regions", mode="before")
    @classmethod
    def _regions_from_text(cls, v: Any) -> Any:
        if v is None:
            return []
        if isinstance(v, str):
            return parse_regions(v)
        return v


_OPTION_KEYS = set(CompareOptions.model_fields)


class CompareRequest(BaseModel):
    file_ids: list[str] | None = Field(default=None, description="[old, new]")
    old_file_id: str | None = None
    new_file_id: str | None = None
    password: str | None = None
    old_password: str | None = None
    new_password: str | None = None
    swap: bool = False
    old_pages: str = "all"
    new_pages: str = "all"
    mode: Mode = "auto"
    options: CompareOptions = Field(default_factory=CompareOptions)
    report: Literal["pdf", "json", "both"] = "pdf"
    include_unchanged_pages: bool = True
    # Change types written to the PDF / JSON report and the annotated copy (None = all of them).
    # The on-screen change list in ``data.changes`` always holds every change.
    report_types: list[ChangeType] | None = Field(default=None, max_length=len(CHANGE_TYPES))
    background: bool | None = Field(default=None, description="Run as a job; default: automatic for big documents")

    @model_validator(mode="before")
    @classmethod
    def _lift_flat_options(cls, data: Any) -> Any:
        """The generic tool form posts options flat; fold them into ``options``."""
        if not isinstance(data, dict):
            return data
        flat = {k: data[k] for k in list(data) if k in _OPTION_KEYS}
        if not flat:
            return data
        data = {k: v for k, v in data.items() if k not in _OPTION_KEYS}
        opts = dict(data.get("options") or {})
        for k, v in flat.items():
            if v is not None and v != "" or k == "ignore_regions":
                opts.setdefault(k, v)
        data["options"] = opts
        return data

    def resolve(self) -> tuple[str, str, str | None, str | None]:
        ids = list(self.file_ids or [])
        old_id = self.old_file_id or (ids[0] if ids else None)
        new_id = self.new_file_id or (ids[1] if len(ids) > 1 else None)
        if self.file_ids is not None and len(ids) not in (0, 2) and not (self.old_file_id and self.new_file_id):
            raise HTTPException(status_code=400, detail="file_ids must hold exactly two files: [old, new]")
        if not old_id or not new_id:
            raise HTTPException(
                status_code=400, detail="Provide two PDFs: file_ids [old, new] or old_file_id and new_file_id"
            )
        old_pw = self.old_password or self.password
        new_pw = self.new_password or self.password
        if self.swap:
            return new_id, old_id, new_pw, old_pw
        return old_id, new_id, old_pw, new_pw


# ---- extraction ------------------------------------------------------------------------------

_TRANSLATE = str.maketrans(
    {"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201c": '"', "\u201d": '"', "\u201e": '"',
     "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-",
     "\u00a0": " ", "\u00ad": ""}
)  # fmt: skip
_NUMERIC = re.compile(r"^[(\-+$\u20ac\u00a3\u00a5]*\d[\d.,]*%?\)?$")
_SUBSET = re.compile(r"^[A-Z]{6}\+")


def normalize(text: str, opts: CompareOptions) -> str:
    """Comparison key for one word: NFKC, typographic quotes/dashes unified, optional case/punctuation folding."""
    t = unicodedata.normalize("NFKC", text).translate(_TRANSLATE)
    if opts.ignore_case:
        t = t.casefold()
    if opts.ignore_punctuation:
        t = "".join(ch for ch in t if not unicodedata.category(ch).startswith(("P", "S")) or ch.isalnum())
    return t.strip()


@dataclass(slots=True)
class Word:
    rect: tuple[float, float, float, float]  # displayed space
    text: str
    norm: str
    block: int
    line: int


@dataclass
class PageData:
    doc: str  # "old" | "new"
    pno: int  # 0-based page index in its document
    width: float
    height: float
    rotation: int
    raw: list[Word]
    words: list[Word] = field(default_factory=list)
    ignore_rects: list[tuple[float, float, float, float]] = field(default_factory=list)
    shingles: set[int] = field(default_factory=set)
    thumb: np.ndarray | None = None

    @property
    def number(self) -> int:
        return self.pno + 1

    @property
    def rect(self) -> list[float]:
        return [0.0, 0.0, round(self.width, 2), round(self.height, 2)]


def _r(rect) -> tuple[float, float, float, float]:
    return (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))


def _round_rect(r) -> list[float]:
    return [round(float(v), 2) for v in r]


def _union(a, b) -> tuple[float, float, float, float]:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _intersects(a, b, tol: float = 0.0) -> bool:
    return a[0] - tol < b[2] and b[0] - tol < a[2] and a[1] - tol < b[3] and b[1] - tol < a[3]


def _center_in(r, region) -> bool:
    cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
    return region[0] <= cx <= region[2] and region[1] <= cy <= region[3]


def _area(r) -> float:
    return max(r[2] - r[0], 1.0) * max(r[3] - r[1], 1.0)


def _extract_words(page: pymupdf.Page, opts: CompareOptions) -> list[Word]:
    out = []
    for w in page.get_text("words"):
        if not w[4].strip():
            continue
        rect = _r(disp_list(page, w[:4]))
        out.append(Word(rect, w[4], normalize(w[4], opts), int(w[5]), int(w[6])))
    return out


def _thumb(page: pymupdf.Page) -> np.ndarray:
    """32x44 grayscale thumbnail, mean-centred and unit-normalised (all zeros for a blank page)."""
    from PIL import Image

    zoom = min(0.3, 140 / max(page.rect.width, page.rect.height, 1))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False, annots=False)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    arr = np.asarray(img.resize((32, 44), Image.Resampling.BOX), dtype=np.float32).ravel()
    arr = arr - arr.mean()
    n = float(np.linalg.norm(arr))
    return arr / n if n > 1e-3 else np.zeros_like(arr)


def _order_geometric(words: list[Word]) -> list[Word]:
    """Order words by visual rows (y-centre clustering), then x; rewrite block/line as row numbers."""
    ws = sorted(words, key=lambda w: ((w.rect[1] + w.rect[3]) / 2, w.rect[0]))
    rows: list[list[Word]] = []
    cy_row = None
    for w in ws:
        cy, h = (w.rect[1] + w.rect[3]) / 2, max(w.rect[3] - w.rect[1], 1.0)
        if cy_row is None or abs(cy - cy_row) > h * 0.5:
            rows.append([])
            cy_row = cy
        rows[-1].append(w)
    out = []
    for i, row in enumerate(rows):
        for w in sorted(row, key=lambda w: w.rect[0]):
            out.append(Word(w.rect, w.text, w.norm, 0, i))
    return out


def _lines(words: list[Word]) -> dict[tuple[int, int], tuple[str, tuple[float, float, float, float]]]:
    acc: dict[tuple[int, int], list[Word]] = defaultdict(list)
    for w in words:
        acc[(w.block, w.line)].append(w)
    out = {}
    for key, ws in acc.items():
        r = ws[0].rect
        for w in ws[1:]:
            r = _union(r, w.rect)
        out[key] = (" ".join(w.text for w in sorted(ws, key=lambda w: w.rect[0])), r)
    return out


def _header_footer_lines(pages: list[PageData], band: float = 0.1) -> dict[int, list[tuple[int, int]]]:
    """Lines in the top/bottom band whose text (digits folded) repeats on at least half the pages."""
    if len(pages) < 2:
        return {}
    counts: Counter = Counter()
    per_page: dict[int, dict[tuple[int, int], tuple]] = {}
    for pd in pages:
        keys = {}
        for key, (txt, r) in _lines(pd.raw).items():
            if r[3] <= pd.height * band:
                zone = "top"
            elif r[1] >= pd.height * (1 - band):
                zone = "bottom"
            else:
                continue
            keys[key] = (zone, re.sub(r"\d+", "#", unicodedata.normalize("NFKC", txt).casefold().strip()))
        per_page[pd.pno] = keys
        counts.update(set(keys.values()))
    need = max(2, math.ceil(0.5 * len(pages)))
    return {pno: [k for k, v in keys.items() if counts[v] >= need] for pno, keys in per_page.items()}


def _prepare(pages: list[PageData], opts: CompareOptions, params: ModeParams) -> None:
    """Filter ignored words, order them, build shingles. Mutates ``pages``."""
    hf = _header_footer_lines(pages) if opts.ignore_headers_footers else {}
    for pd in pages:
        regions = [
            _r(rg.rect)
            for rg in opts.ignore_regions
            if rg.doc in (pd.doc, "both") and (rg.page is None or rg.page == pd.number)
        ]
        hf_keys = set(hf.get(pd.pno, []))
        if hf_keys:
            lines = _lines(pd.raw)
            for k in hf_keys:
                x0, y0, x1, y1 = lines[k][1]
                regions.append((x0 - 1, y0 - 1, x1 + 1, y1 + 1))
        pd.ignore_rects = regions
        words = [
            w
            for w in pd.raw
            if w.norm and (w.block, w.line) not in hf_keys and not any(_center_in(w.rect, rg) for rg in regions)
        ]
        if params.geometric:
            words = _order_geometric(words)
        else:
            words.sort(key=lambda w: (w.block, w.line, w.rect[0]))
        pd.words = words
        norms = [w.norm for w in words]
        k = 3 if len(norms) >= 3 else 1
        pd.shingles = {hash(tuple(norms[i : i + k])) for i in range(len(norms) - k + 1)}


# ---- document type detection -----------------------------------------------------------------


def _page_stats(page: pymupdf.Page, words: list[Word]) -> dict[str, float]:
    area = max(page.rect.width * page.rect.height, 1.0)
    img_area = 0.0
    for info in page.get_image_info():
        b = pymupdf.Rect(info["bbox"]) & page.rect
        if b.is_valid and not b.is_empty:
            img_area += b.width * b.height
    paths = h_lines = v_lines = 0
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001 - broken content streams must not stop detection
        drawings = []
    for p in drawings:
        paths += 1
        for it in p["items"]:
            if it[0] == "l":
                a, b = it[1], it[2]
                if abs(a.y - b.y) < 0.5 and abs(a.x - b.x) > 15:
                    h_lines += 1
                elif abs(a.x - b.x) < 0.5 and abs(a.y - b.y) > 8:
                    v_lines += 1
            elif it[0] == "re":
                r = it[1]
                if r.height < 1.5 and r.width > 15:
                    h_lines += 1
                elif r.width < 1.5 and r.height > 8:
                    v_lines += 1
                elif r.width > 8 and r.height > 5 and not p.get("fill"):
                    h_lines += 2
                    v_lines += 2
    chars = sum(len(w.text) for w in words)
    numeric = sum(1 for w in words if _NUMERIC.match(w.text))
    return {
        "words": len(words),
        "chars": chars,
        "image_cover": min(1.0, img_area / area),
        "paths": paths,
        "h_lines": h_lines,
        "v_lines": v_lines,
        "numeric": numeric / len(words) if words else 0.0,
        "landscape": 1.0 if page.rect.width > page.rect.height * 1.05 else 0.0,
    }


def detect_mode(docs: list[tuple[pymupdf.Document, list[int]]], sample: int = 6) -> tuple[str, str]:
    """Pick a comparison mode from a sample of pages of both documents. Returns (mode, reason)."""
    stats = []
    opts = CompareOptions()
    for doc, idxs in docs:
        step = max(1, len(idxs) // sample)
        for i in idxs[::step][:sample]:
            page = doc[i]
            stats.append(_page_stats(page, _extract_words(page, opts)))
    if not stats:
        return "text-and-graphics", "no pages to sample"

    def avg(k: str) -> float:
        return sum(s[k] for s in stats) / len(stats)

    chars, words, cover = avg("chars"), avg("words"), avg("image_cover")
    if chars < 40:
        if avg("paths") >= 150:
            return "drawing", f"almost no text ({chars:.0f} characters/page) and {avg('paths'):.0f} vector paths/page"
        # a scan is mostly picture; a born-digital page with one short line of text is still a text page
        if cover >= 0.3 or not any(s["words"] for s in stats):
            return "scanned", f"almost no text ({chars:.0f} characters/page); images cover {cover:.0%} of the page"
        return "text-and-graphics", f"short text document ({chars:.0f} characters/page, images cover {cover:.0%})"
    if avg("h_lines") >= 8 and avg("v_lines") >= 4 and avg("numeric") >= 0.3:
        return "spreadsheet", f"table grid lines and {avg('numeric'):.0%} numeric tokens"
    if avg("paths") >= 300 and words < 400:
        return "drawing", f"{avg('paths'):.0f} vector paths/page with little text"
    if avg("landscape") >= 0.5 and words < 150:
        return "presentation", f"landscape pages with {words:.0f} words/page"
    return "text-and-graphics", f"text document ({words:.0f} words/page)"


# ---- page alignment --------------------------------------------------------------------------


TEXT_RICH = 40  # shingles per page above which text dominates page matching in every mode


def similarity_matrix(old: list[PageData], new: list[PageData], params: ModeParams, scanned: bool) -> np.ndarray:
    """Per-pair similarity in [0, 1]: weighted text-shingle Jaccard + rescaled thumbnail correlation."""
    a = np.stack([p.thumb for p in old]) if old else np.zeros((0, 1408), np.float32)
    b = np.stack([p.thumb for p in new]) if new else np.zeros((0, 1408), np.float32)
    corr = a @ b.T
    blank_a = np.array([not p.thumb.any() for p in old])
    blank_b = np.array([not p.thumb.any() for p in new])
    corr = np.clip((corr - 0.3) / 0.7, 0.0, 1.0)
    corr[np.ix_(blank_a, blank_b)] = 1.0
    S = np.zeros((len(old), len(new)), dtype=np.float64)
    for i, po in enumerate(old):
        for j, pn in enumerate(new):
            img = float(corr[i, j])
            sa, sb = po.shingles, pn.shingles
            enough = len(sa) >= 20 and len(sb) >= 20 if scanned else bool(sa and sb)
            if enough:
                inter = len(sa & sb)
                jac = inter / (len(sa) + len(sb) - inter)
                # text-rich pages: trust the words over the layout whatever the mode, otherwise unrelated
                # pages with the same layout (slides, plans, forms) outscore the real match
                w = params.w_text if scanned or min(len(sa), len(sb)) < TEXT_RICH else max(params.w_text, 0.8)
                S[i, j] = w * jac + (1 - w) * img
            elif (sa or sb) and not scanned:
                S[i, j] = (1 - params.w_text) * img
            else:
                S[i, j] = img
    return S


def lcs_ratio(a: list[str], b: list[str]) -> float:
    """``2 * LCS / (len(a) + len(b))`` over word sequences, with the bit-parallel LCS of Hyyrö (2004).

    Unlike ``difflib.SequenceMatcher.ratio`` (longest-block heuristic) this is the true longest common
    subsequence, so a page where every other word changed still scores 0.5. Python big ints make each
    step one O(len(b)/64) operation."""
    if not a or not b:
        return 0.0
    pos: dict[str, int] = {}
    for k, t in enumerate(b):
        pos[t] = pos.get(t, 0) | (1 << k)
    mask = (1 << len(b)) - 1
    v = mask
    for t in a:
        u = v & pos.get(t, 0)
        v = ((v + u) | (v - u)) & mask
    lcs = len(b) - v.bit_count()
    return 2 * lcs / (len(a) + len(b))


def needleman_wunsch(S: np.ndarray, threshold: float) -> list[tuple[int | None, int | None]]:
    """Global alignment of old (rows) vs new (columns) pages.

    Match score is ``similarity - threshold`` (so poor matches lose to gaps), gaps cost nothing.
    Returns the alignment in order as (old, new) index pairs, ``None`` on the gap side.
    """
    n, m = S.shape
    sim = S.tolist()
    score = [[0.0] * (m + 1) for _ in range(n + 1)]
    back = [[0] * (m + 1) for _ in range(n + 1)]  # 0 diag, 1 up (old gap), 2 left (new gap)
    for i in range(1, n + 1):
        back[i][0] = 1
    for j in range(1, m + 1):
        back[0][j] = 2
    for i in range(1, n + 1):
        row, prev, brow, srow = score[i], score[i - 1], back[i], sim[i - 1]
        for j in range(1, m + 1):
            d = prev[j - 1] + srow[j - 1] - threshold
            u = prev[j]
            lft = row[j - 1]
            if d >= u and d >= lft and srow[j - 1] >= threshold:
                row[j], brow[j] = d, 0
            elif u >= lft:
                row[j], brow[j] = u, 1
            else:
                row[j], brow[j] = lft, 2
    out: list[tuple[int | None, int | None]] = []
    i, j = n, m
    while i > 0 or j > 0:
        b = back[i][j]
        if i > 0 and j > 0 and b == 0:
            out.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif i > 0 and (b == 1 or j == 0):
            out.append((i - 1, None))
            i -= 1
        else:
            out.append((None, j - 1))
            j -= 1
    out.reverse()
    return out


def align_pages(
    S: np.ndarray,
    params: ModeParams,
    match_moved: bool,
    gap_score: Callable[[int, int], float] | None = None,
) -> list[dict[str, Any]]:
    """Alignment -> ordered entries {old, new, status, similarity} (old/new are list indexes).

    ``gap_score(i, j)`` is a finer (costlier) similarity used only for pages left unaligned between two
    anchors, so heavily edited pages are still paired instead of reported as deleted + inserted."""
    t_align, t_moved, t_gap = params.thresholds
    seq: list[dict[str, Any]] = [
        {
            "old": i,
            "new": j,
            "status": "matched" if i is not None and j is not None else ("deleted" if j is None else "inserted"),
        }
        for i, j in needleman_wunsch(S, t_align)
    ]
    if match_moved:
        olds = [e for e in seq if e["status"] == "deleted"]
        news = [e for e in seq if e["status"] == "inserted"]
        cands = sorted(
            ((S[o["old"], n["new"]], k, li) for k, o in enumerate(olds) for li, n in enumerate(news)),
            key=lambda c: -c[0],
        )
        used_o: set[int] = set()
        used_n: set[int] = set()
        for s, k, li in cands:
            if s < t_moved:
                break
            if k in used_o or li in used_n:
                continue
            used_o.add(k)
            used_n.add(li)
            news[li].update(old=olds[k]["old"], status="moved")
            olds[k]["status"] = "drop"
        seq = [e for e in seq if e["status"] != "drop"]
    # pair leftovers inside the same gap (between two anchors) as heavily edited pages
    out: list[dict[str, Any]] = []
    gap: list[dict[str, Any]] = []

    def flush() -> None:
        dels = [e for e in gap if e["status"] == "deleted"]
        ins = [e for e in gap if e["status"] == "inserted"]
        if not dels or not ins:
            out.extend(dels + ins)
            gap.clear()
            return
        G = np.array(
            [
                [max(float(S[d["old"], n["new"]]), gap_score(d["old"], n["new"]) if gap_score else 0.0) for n in ins]
                for d in dels
            ]
        )
        # a second, order-preserving alignment inside the gap; deletions are listed before insertions
        run: list[dict[str, Any]] = []
        for a, b in needleman_wunsch(G, t_gap):
            if a is not None and b is not None:
                out.extend(sorted(run, key=lambda e: e["status"] != "deleted"))
                run.clear()
                out.append({"old": dels[a]["old"], "new": ins[b]["new"], "status": "matched"})
            else:
                run.append(dels[a] if a is not None else ins[b])  # type: ignore[index]
        out.extend(sorted(run, key=lambda e: e["status"] != "deleted"))
        gap.clear()

    for e in seq:
        if e["status"] in ("deleted", "inserted"):
            gap.append(e)
        else:
            flush()
            out.append(e)
    flush()
    for e in out:
        e["similarity"] = (
            round(float(S[e["old"], e["new"]]), 4) if e["old"] is not None and e["new"] is not None else 0.0
        )
    return out


# ---- per-pair diff ---------------------------------------------------------------------------


def _merge_word_rects(words: list[Word]) -> list[list[float]]:
    """Merge consecutive words of the same line that sit next to each other into one region."""
    out: list[tuple[float, float, float, float]] = []
    cur = None
    key = None
    for w in words:
        r = w.rect
        h = max(r[3] - r[1], 1.0)
        if cur is not None and key == (w.block, w.line) and -h < r[0] - cur[2] < 1.5 * h:
            cur = _union(cur, r)
        else:
            if cur is not None:
                out.append(cur)
            cur, key = r, (w.block, w.line)
    if cur is not None:
        out.append(cur)
    return [_round_rect(r) for r in out]


def _excerpt(words: list[Word]) -> str:
    s = " ".join(w.text for w in words)
    return s if len(s) <= EXCERPT else s[: EXCERPT - 1] + "\u2026"


def _new_change(type_: str, po: PageData | None, pn: PageData | None, **kw: Any) -> dict[str, Any]:
    ch = {
        "type": type_,
        "old_page": po.number if po else None,
        "new_page": pn.number if pn else None,
        "old_rects": [],
        "new_rects": [],
        "old_text": None,
        "new_text": None,
        "anchor": None,  # point on the new page where an old-only change belongs
    }
    ch.update(kw)
    return ch


def _span_styles(page: pymupdf.Page) -> dict[int, list[tuple[tuple[float, float, float, float], tuple]]]:
    """Spans bucketed by 20pt bands of their displayed y: (rect, (font, size, colour, bold, italic))."""
    bands: dict[int, list] = defaultdict(list)
    d = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)
    for b in d.get("blocks", []):
        for ln in b.get("lines", []):
            for s in ln.get("spans", []):
                if not s.get("text", "").strip():
                    continue
                r = _r(disp_list(page, s["bbox"]))
                font = _SUBSET.sub("", s.get("font", ""))
                flags = int(s.get("flags", 0))
                bold = bool(flags & 16) or "bold" in font.lower()
                italic = bool(flags & 2) or "italic" in font.lower() or "oblique" in font.lower()
                style = (font, round(float(s.get("size", 0)) * 2) / 2, int(s.get("color", 0)), bold, italic)
                for band in range(int(r[1] // 20), int(r[3] // 20) + 1):
                    bands[band].append((r, style))
    return bands


def _style_of(bands: dict[int, list], w: Word) -> tuple | None:
    cx, cy = (w.rect[0] + w.rect[2]) / 2, (w.rect[1] + w.rect[3]) / 2
    for r, style in bands.get(int(cy // 20), []):
        if r[0] - 0.5 <= cx <= r[2] + 0.5 and r[1] - 0.5 <= cy <= r[3] + 0.5:
            return style
    return None


def _style_diff(a: tuple, b: tuple) -> str:
    parts = []
    if a[0] != b[0]:
        parts.append(f"font {a[0]} \u2192 {b[0]}")
    if a[1] != b[1]:
        parts.append(f"size {a[1]:g} \u2192 {b[1]:g}pt")
    if a[2] != b[2]:
        parts.append(f"colour #{a[2]:06x} \u2192 #{b[2]:06x}")
    if a[3] != b[3]:
        parts.append("bold" if b[3] else "not bold")
    if a[4] != b[4]:
        parts.append("italic" if b[4] else "not italic")
    return ", ".join(parts)


def text_changes(
    po: PageData,
    pn: PageData,
    page_o: pymupdf.Page,
    page_n: pymupdf.Page,
    opts: CompareOptions,
    params: ModeParams,
) -> tuple[list[dict[str, Any]], int]:
    """Word diff of one page pair. Returns (changes, number of equal words)."""
    a, b = po.words, pn.words
    sm = difflib.SequenceMatcher(None, [w.norm for w in a], [w.norm for w in b], autojunk=False)
    changes: list[dict[str, Any]] = []
    equal = 0
    equal_runs: list[tuple[int, int, int]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            equal += i2 - i1
            equal_runs.append((i1, j1, i2 - i1))
            continue
        if tag == "replace" and opts.ignore_whitespace:
            if "".join(w.norm for w in a[i1:i2]) == "".join(w.norm for w in b[j1:j2]):
                equal += max(i2 - i1, j2 - j1)
                continue
        anchor = None
        if j1 == j2:
            if j1 < len(b):
                anchor = [round(b[j1].rect[0], 2), round(b[j1].rect[1], 2)]
            elif j1 > 0:
                anchor = [round(b[j1 - 1].rect[2], 2), round(b[j1 - 1].rect[1], 2)]
            else:
                anchor = [36.0, 36.0]
        type_ = {"replace": "text-replace", "delete": "text-delete", "insert": "text-insert"}[tag]
        changes.append(
            _new_change(
                type_,
                po,
                pn,
                old_rects=_merge_word_rects(a[i1:i2]),
                new_rects=_merge_word_rects(b[j1:j2]),
                old_text=_excerpt(a[i1:i2]) if i2 > i1 else None,
                new_text=_excerpt(b[j1:j2]) if j2 > j1 else None,
                anchor=anchor,
            )
        )
    if opts.detect_formatting and equal_runs:
        changes.extend(_formatting_changes(po, pn, page_o, page_n, equal_runs))
    if params.blocks:
        changes.extend(_moved_blocks(po, pn))
    return changes, equal


def _formatting_changes(
    po: PageData, pn: PageData, page_o: pymupdf.Page, page_n: pymupdf.Page, runs: list[tuple[int, int, int]]
) -> list[dict[str, Any]]:
    """Equal words whose font, size, colour or weight changed, grouped into runs with one description."""
    bo, bn = _span_styles(page_o), _span_styles(page_n)
    out: list[dict[str, Any]] = []
    cur_o: list[Word] = []
    cur_n: list[Word] = []
    cur_desc = ""

    def flush() -> None:
        nonlocal cur_o, cur_n, cur_desc
        if cur_o:
            out.append(
                _new_change(
                    "formatting",
                    po,
                    pn,
                    old_rects=_merge_word_rects(cur_o),
                    new_rects=_merge_word_rects(cur_n),
                    old_text=_excerpt(cur_o),
                    new_text=f"{_excerpt(cur_n)} ({cur_desc})",
                )
            )
        cur_o, cur_n, cur_desc = [], [], ""

    for i1, j1, size in runs:
        for k in range(size):
            wo, wn = po.words[i1 + k], pn.words[j1 + k]
            so, sn = _style_of(bo, wo), _style_of(bn, wn)
            desc = _style_diff(so, sn) if so and sn and so != sn else ""
            if desc and desc == cur_desc:
                cur_o.append(wo)
                cur_n.append(wn)
                continue
            flush()
            if desc:
                cur_o, cur_n, cur_desc = [wo], [wn], desc
        flush()
    return out


def _moved_blocks(po: PageData, pn: PageData, tol: float = 3.0) -> list[dict[str, Any]]:
    """Text boxes with identical text that moved on the page (presentation mode)."""

    def blocks(words: list[Word]) -> dict[str, list[tuple[float, float, float, float]]]:
        acc: dict[int, list[Word]] = defaultdict(list)
        for w in words:
            acc[w.block].append(w)
        out: dict[str, list] = defaultdict(list)
        for ws in acc.values():
            r = ws[0].rect
            for w in ws[1:]:
                r = _union(r, w.rect)
            out[" ".join(w.norm for w in ws)].append(r)
        return out

    bo, bn = blocks(po.words), blocks(pn.words)
    out = []
    for text, rs in bo.items():
        rn = bn.get(text)
        if len(rs) != 1 or not rn or len(rn) != 1 or len(text) < 2:
            continue
        a, b = rs[0], rn[0]
        dx, dy = b[0] - a[0], b[1] - a[1]
        if abs(dx) > tol or abs(dy) > tol:
            short = text if len(text) <= 80 else text[:79] + "\u2026"
            out.append(
                _new_change(
                    "formatting",
                    po,
                    pn,
                    old_rects=[_round_rect(a)],
                    new_rects=[_round_rect(b)],
                    old_text=short,
                    new_text=f"{short} (text box moved {dx:+.0f}, {dy:+.0f} pt)",
                )
            )
    return out


# graphics ---------------------------------------------------------------------------------------


def _images(page: pymupdf.Page, ignore: list) -> list[dict[str, Any]]:
    out = []
    for info in page.get_image_info(hashes=True):
        bbox = pymupdf.Rect(info["bbox"])
        if not bbox.is_valid or bbox.is_empty or bbox.is_infinite:
            continue
        r = _r(disp_list(page, bbox))
        if any(_center_in(r, rg) for rg in ignore):
            continue
        digest = info.get("digest") or b""
        out.append({"rect": r, "digest": digest.hex() if isinstance(digest, bytes) else str(digest),
                    "w": info.get("width"), "h": info.get("height")})  # fmt: skip
    return out


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = _area(a) + _area(b) - inter
    return inter / u if u > 0 else 0.0


def image_changes(po: PageData, pn: PageData, page_o: pymupdf.Page, page_n: pymupdf.Page) -> list[dict[str, Any]]:
    """Match images by content digest, then by overlap; report moved/resized, replaced, added, removed."""
    io_, in_ = _images(page_o, po.ignore_rects), _images(page_n, pn.ignore_rects)
    out: list[dict[str, Any]] = []
    rest_n = list(in_)
    rest_o = []
    for im in io_:
        same = [x for x in rest_n if x["digest"] == im["digest"]]
        if not same:
            rest_o.append(im)
            continue
        best = min(same, key=lambda x: abs(x["rect"][0] - im["rect"][0]) + abs(x["rect"][1] - im["rect"][1]))
        rest_n.remove(best)
        if max(abs(p - q) for p, q in zip(im["rect"], best["rect"], strict=True)) > 1.5:
            out.append(_new_change("image-changed", po, pn, old_rects=[_round_rect(im["rect"])],
                                   new_rects=[_round_rect(best["rect"])], old_text="Image",
                                   new_text="Same image, moved or resized"))  # fmt: skip
    for im in rest_o:
        best = max(rest_n, key=lambda x: _iou(x["rect"], im["rect"]), default=None)
        if best is not None and _iou(best["rect"], im["rect"]) > 0.3:
            rest_n.remove(best)
            out.append(_new_change("image-changed", po, pn, old_rects=[_round_rect(im["rect"])],
                                   new_rects=[_round_rect(best["rect"])], old_text=f"Image {im['w']}x{im['h']} px",
                                   new_text=f"Replaced by image {best['w']}x{best['h']} px"))  # fmt: skip
        else:
            r = _round_rect(im["rect"])
            out.append(_new_change("image-removed", po, pn, old_rects=[r], old_text=f"Image {im['w']}x{im['h']} px",
                                   anchor=[r[0], r[1]]))  # fmt: skip
    for im in rest_n:
        out.append(_new_change("image-added", po, pn, new_rects=[_round_rect(im["rect"])],
                               new_text=f"Image {im['w']}x{im['h']} px"))  # fmt: skip
    return out


def _color_key(c) -> tuple | None:
    return tuple(round(float(v), 2) for v in c) if c else None


def _paths(page: pymupdf.Page, grid: float, ignore: list) -> list[tuple[int, tuple[float, float, float, float]]] | None:
    """(signature, displayed bbox) per painted vector path; ``None`` when the page has too many to diff."""
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001
        return None
    if len(drawings) > MAX_PATHS_PER_PAGE:
        return None
    out = []
    for p in drawings:
        if not p.get("fill") and not p.get("color"):
            continue
        r = _r(disp_list(page, p["rect"]))
        if any(_center_in(r, rg) for rg in ignore):
            continue
        parts = []
        for it in p["items"]:
            nums: list[float] = []
            for v in it[1:]:
                if isinstance(v, pymupdf.Point):
                    nums += [v.x, v.y]
                elif isinstance(v, pymupdf.Rect):
                    nums += [v.x0, v.y0, v.x1, v.y1]
                elif isinstance(v, pymupdf.Quad):
                    for q in (v.ul, v.ur, v.ll, v.lr):
                        nums += [q.x, q.y]
            parts.append((it[0], tuple(round(x / grid) for x in nums)))
        sig = hash(
            (
                tuple(parts),
                _color_key(p.get("fill")),
                _color_key(p.get("color")),
                round(float(p.get("width") or 0) * 4),
                round(float(p.get("fill_opacity") or 1), 2),
                round(float(p.get("stroke_opacity") or 1), 2),
                bool(p.get("even_odd")),
            )
        )
        out.append((sig, r))
    return out


def _cluster(items: list[tuple[str, tuple[float, float, float, float]]], tol: float = 3.0) -> list[list[int]]:
    """Union-find over rects that touch (within ``tol``), bucketed on a 50pt grid."""
    parent = list(range(len(items)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    for k, (_, r) in enumerate(items):
        for gx in range(int((r[0] - tol) // 50), int((r[2] + tol) // 50) + 1):
            for gy in range(int((r[1] - tol) // 50), int((r[3] + tol) // 50) + 1):
                for other in buckets[(gx, gy)]:
                    if _intersects(items[other][1], r, tol):
                        ra, rb = find(other), find(k)
                        if ra != rb:
                            parent[ra] = rb
                buckets[(gx, gy)].append(k)
    groups: dict[int, list[int]] = defaultdict(list)
    for k in range(len(items)):
        groups[find(k)].append(k)
    return list(groups.values())


def vector_changes(
    po: PageData, pn: PageData, page_o: pymupdf.Page, page_n: pymupdf.Page, params: ModeParams, min_area: float
) -> tuple[list[dict[str, Any]], bool]:
    """Multiset diff of path signatures, clustered into regions. Returns (changes, skipped_too_complex)."""
    pa = _paths(page_o, params.grid, po.ignore_rects)
    pb = _paths(page_n, params.grid, pn.ignore_rects)
    if pa is None or pb is None:
        return [], True
    remaining = Counter(sig for sig, _ in pb)
    removed = []
    for sig, r in pa:
        if remaining[sig] > 0:
            remaining[sig] -= 1
        else:
            removed.append(("old", r))
    have = Counter(sig for sig, _ in pa)
    added = []
    for sig, r in pb:
        if have[sig] > 0:
            have[sig] -= 1
        else:
            added.append(("new", r))
    items = removed + added
    out = []
    for group in _cluster(items):
        old_r = new_r = None
        n_old = n_new = 0
        for k in group:
            side, r = items[k]
            if side == "old":
                old_r = r if old_r is None else _union(old_r, r)
                n_old += 1
            else:
                new_r = r if new_r is None else _union(new_r, r)
                n_new += 1
        region = old_r if new_r is None else (new_r if old_r is None else _union(old_r, new_r))
        if _area(region) < min_area:
            continue
        out.append(
            _new_change(
                "vector-changed",
                po,
                pn,
                old_rects=[_round_rect(old_r)] if old_r else [],
                new_rects=[_round_rect(new_r)] if new_r else [],
                old_text=f"{n_old} path(s) removed" if n_old else None,
                new_text=f"{n_new} path(s) added" if n_new else None,
                anchor=[round(old_r[0], 2), round(old_r[1], 2)] if old_r and not new_r else None,
            )
        )
    return out, False


# pixels -----------------------------------------------------------------------------------------


def _render_gray(page: pymupdf.Page, z: float) -> np.ndarray:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z), colorspace=pymupdf.csGRAY, alpha=False, annots=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)
    return arr[:, : pix.width]


def _best_shift(a: np.ndarray, b: np.ndarray, thr: int, radius: int) -> tuple[int, int]:
    """Small (dx, dy) registration offset of ``b`` that minimises differing pixels (for scans)."""
    h, w = a.shape
    best, best_n = (0, 0), None
    ai = a.astype(np.int16)
    bi = b.astype(np.int16)
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            ya, yb = max(0, -dy), max(0, dy)
            xa, xb = max(0, -dx), max(0, dx)
            hh, ww = h - abs(dy), w - abs(dx)
            n = int((np.abs(ai[ya : ya + hh, xa : xa + ww] - bi[yb : yb + hh, xb : xb + ww]) > thr).sum())
            if best_n is None or n < best_n:
                best, best_n = (dx, dy), n
    return best


def _components(grid: np.ndarray) -> list[tuple[int, int, int, int]]:
    """8-connected components of a boolean cell grid -> list of (cx0, cy0, cx1, cy1) inclusive."""
    h, w = grid.shape
    seen = np.zeros_like(grid, dtype=bool)
    out = []
    ys, xs = np.nonzero(grid)
    for y0, x0 in zip(ys.tolist(), xs.tolist(), strict=True):
        if seen[y0, x0]:
            continue
        stack = [(y0, x0)]
        seen[y0, x0] = True
        minx = maxx = x0
        miny = maxy = y0
        while stack:
            y, x = stack.pop()
            minx, maxx, miny, maxy = min(minx, x), max(maxx, x), min(miny, y), max(maxy, y)
            for ny in (y - 1, y, y + 1):
                if ny < 0 or ny >= h:
                    continue
                for nx in (x - 1, x, x + 1):
                    if 0 <= nx < w and grid[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        out.append((minx, miny, maxx, maxy))
    return out


def pixel_regions(
    page_o: pymupdf.Page,
    page_n: pymupdf.Page,
    opts: CompareOptions,
    params: ModeParams,
    mask_old: list,
    mask_new: list,
) -> tuple[list[tuple[float, float, float, float]], float]:
    """Changed regions (displayed points, new-page space) and the changed-pixel fraction."""
    dpi = opts.visual_dpi
    # cap the raster size: a 200 x 200 inch page at 100 dpi would otherwise need gigabytes of arrays
    biggest = max(page_o.rect.width * page_o.rect.height, page_n.rect.width * page_n.rect.height, 1.0)
    z = min(dpi / 72, math.sqrt(MAX_DIFF_PIXELS / biggest))
    dpi = max(1, round(z * 72))
    a = _render_gray(page_o, z)
    b = _render_gray(page_n, z)
    h, w = max(a.shape[0], b.shape[0]), max(a.shape[1], b.shape[1])
    pa = np.full((h, w), 255, np.uint8)
    pb = np.full((h, w), 255, np.uint8)
    pa[: a.shape[0], : a.shape[1]] = a
    pb[: b.shape[0], : b.shape[1]] = b
    dx = dy = 0
    if params.shift:
        dx, dy = _best_shift(pa, pb, opts.pixel_threshold, max(1, round(dpi / 25)))
        if dx or dy:
            pb = np.roll(pb, (-dy, -dx), axis=(0, 1))
    diff = np.abs(pa.astype(np.int16) - pb.astype(np.int16)) > opts.pixel_threshold

    def clear(rects: list, ox: float = 0.0, oy: float = 0.0) -> None:
        for r in rects:
            x0, y0 = max(0, int((r[0] - ox) * z) - 1), max(0, int((r[1] - oy) * z) - 1)
            x1, y1 = min(w, int(math.ceil((r[2] - ox) * z)) + 1), min(h, int(math.ceil((r[3] - oy) * z)) + 1)
            if x1 > x0 and y1 > y0:
                diff[y0:y1, x0:x1] = False

    clear(mask_old)
    clear(mask_new, dx / z, dy / z)
    changed = float(diff.mean()) if diff.size else 0.0
    if not diff.any():
        return [], 0.0
    cell = max(2, round(dpi / 18))
    gh, gw = math.ceil(h / cell), math.ceil(w / cell)
    padded = np.zeros((gh * cell, gw * cell), bool)
    padded[:h, :w] = diff
    grid = padded.reshape(gh, cell, gw, cell).any(axis=(1, 3))
    dil = grid.copy()
    dil[1:, :] |= grid[:-1, :]
    dil[:-1, :] |= grid[1:, :]
    dil[:, 1:] |= grid[:, :-1]
    dil[:, :-1] |= grid[:, 1:]
    comps = _components(dil)
    regions = []
    for cx0, cy0, cx1, cy1 in comps:
        sub = grid[cy0 : cy1 + 1, cx0 : cx1 + 1]
        if not sub.any():
            continue
        ys, xs = np.nonzero(sub)
        x0, x1 = (cx0 + xs.min()) * cell / z, (cx0 + xs.max() + 1) * cell / z
        y0, y1 = (cy0 + ys.min()) * cell / z, (cy0 + ys.max() + 1) * cell / z
        r = (x0 + dx / z, y0 + dy / z, min(x1 + dx / z, page_n.rect.width), min(y1 + dy / z, page_n.rect.height))
        if _area(r) >= max(opts.min_change_area_pt, 1.0):
            regions.append(r)
    if len(regions) > MAX_COMPONENTS_PER_PAGE:
        r = regions[0]
        for x in regions[1:]:
            r = _union(r, x)
        regions = [r]
    return regions, changed


# ---- the comparison --------------------------------------------------------------------------

ProgressFn = Callable[[float, str], None]


def _noop(_f: float, _m: str = "") -> None:
    return None


class Comparison:
    """Runs the whole pipeline on two open documents and holds the results."""

    def __init__(
        self,
        da: pymupdf.Document,
        db: pymupdf.Document,
        old_idx: list[int],
        new_idx: list[int],
        mode: str,
        opts: CompareOptions,
        progress: ProgressFn = _noop,
    ) -> None:
        self.da, self.db = da, db
        self.opts = opts
        self.warnings: list[str] = []
        if len(old_idx) * len(new_idx) > MAX_ALIGN_CELLS:
            raise HTTPException(
                status_code=422,
                detail=f"Too many pages to align ({len(old_idx)} x {len(new_idx)}); compare smaller page ranges",
            )
        if mode == "auto":
            self.mode, self.mode_reason = detect_mode([(da, old_idx), (db, new_idx)])
        else:
            self.mode, self.mode_reason = mode, "chosen by the user"
        self.params = MODE_PARAMS[self.mode]
        progress(0.05, "Reading pages")
        self.old = self._load(da, old_idx, "old", opts)
        progress(0.15, "Reading pages")
        self.new = self._load(db, new_idx, "new", opts)
        # content flow: running heads and page numbers repeat at every page break, so they are
        # never part of the text stream
        prep_opts = opts.model_copy(update={"ignore_headers_footers": True}) if self.mode == "content-flow" else opts
        _prepare(self.old, prep_opts, self.params)
        _prepare(self.new, prep_opts, self.params)
        progress(0.25, "Matching pages")
        S = similarity_matrix(self.old, self.new, self.params, self.mode == "scanned")
        self.entries = align_pages(S, self.params, opts.match_moved_pages, self._gap_score)
        self.changes: list[dict[str, Any]] = []
        self.pairs: list[dict[str, Any]] = []
        self.equal_tokens = 0
        self.total_tokens = sum(len(p.words) for p in self.old) + sum(len(p.words) for p in self.new)
        self.visual: list[float] = []
        self._diff_all(progress)

    @staticmethod
    def _load(doc: pymupdf.Document, idxs: list[int], side: str, opts: CompareOptions) -> list[PageData]:
        out = []
        for i in idxs:
            page = doc[i]
            pd = PageData(side, i, page.rect.width, page.rect.height, page.rotation, _extract_words(page, opts))
            pd.thumb = _thumb(page)
            out.append(pd)
        return out

    def _diff_all(self, progress: ProgressFn) -> None:
        if self.mode == "content-flow":
            self._diff_flow(progress)
            return
        n = len(self.entries)
        for k, e in enumerate(self.entries):
            progress(0.3 + 0.6 * k / max(n, 1), f"Comparing page {k + 1} of {n}")
            po = self.old[e["old"]] if e["old"] is not None else None
            pn = self.new[e["new"]] if e["new"] is not None else None
            pair_changes = self._diff_pair(po, pn, e["status"])
            pair_changes.sort(key=self._sort_key)
            self.pairs.append(
                {
                    "old_page": po.number if po else None,
                    "new_page": pn.number if pn else None,
                    "status": e["status"],
                    "similarity": e["similarity"],
                    "changes": len(pair_changes),
                }
            )
            for ch in pair_changes:
                ch["pair"] = k
                self.changes.append(ch)
        for i, ch in enumerate(self.changes, 1):
            ch["id"] = i

    def _diff_flow(self, progress: ProgressFn) -> None:
        """Content-flow mode: one word diff over the whole text of each document.

        The words of every selected page are concatenated in page order, difflib runs once over
        the two streams and each opcode is mapped back to per-page word rectangles (a change that
        crosses a page break is split per page). Text that only moved to another page through
        re-pagination is therefore equal. Repeating headers and footers are left out of the stream,
        insert/delete runs that sit entirely in the top or bottom band of their page (page furniture
        shifted at a page break) are suppressed, as are replacements that only re-hyphenate a word
        across a break.
        """
        a = [(pd, w) for pd in self.old for w in pd.words]
        b = [(pd, w) for pd in self.new for w in pd.words]
        if len(a) > MAX_FLOW_WORDS or len(b) > MAX_FLOW_WORDS:
            raise HTTPException(
                status_code=422,
                detail=f"Too much text for a content-flow comparison (over {MAX_FLOW_WORDS} words); "
                "compare smaller page ranges",
            )
        progress(0.35, "Comparing the text flow")
        self.pairs = [
            {
                "old_page": self.old[e["old"]].number if e["old"] is not None else None,
                "new_page": self.new[e["new"]].number if e["new"] is not None else None,
                "status": e["status"],
                "similarity": e["similarity"],
                "changes": 0,
            }
            for e in self.entries
        ]
        by_both = {(p["old_page"], p["new_page"]): k for k, p in enumerate(self.pairs)}
        by_new = {p["new_page"]: k for k, p in enumerate(self.pairs) if p["new_page"] is not None}
        by_old = {p["old_page"]: k for k, p in enumerate(self.pairs) if p["old_page"] is not None}

        def pair_of(op: int | None, np_: int | None) -> int:
            if (op, np_) in by_both:
                return by_both[(op, np_)]
            if np_ in by_new:
                return by_new[np_]
            return by_old.get(op, 0)

        def in_band(items: list[tuple[PageData, Word]]) -> bool:
            return bool(items) and all(
                w.rect[3] <= pd.height * FLOW_BAND or w.rect[1] >= pd.height * (1 - FLOW_BAND) for pd, w in items
            )

        def by_page(items: list[tuple[PageData, Word]]) -> list[tuple[PageData, list[Word]]]:
            out: list[tuple[PageData, list[Word]]] = []
            for pd, w in items:
                if out and out[-1][0] is pd:
                    out[-1][1].append(w)
                else:
                    out.append((pd, [w]))
            return out

        sm = difflib.SequenceMatcher(None, [w.norm for _, w in a], [w.norm for _, w in b], autojunk=False)
        changes: list[dict[str, Any]] = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                self.equal_tokens += i2 - i1
                continue
            old_items, new_items = a[i1:i2], b[j1:j2]
            joined_o = "".join(w.norm for _, w in old_items)
            joined_n = "".join(w.norm for _, w in new_items)
            if tag == "replace" and (
                (self.opts.ignore_whitespace and joined_o == joined_n)
                or (joined_o.replace("-", "") == joined_n.replace("-", "") and joined_o)
            ):
                self.equal_tokens += max(i2 - i1, j2 - j1)
                continue
            # running heads / page numbers that moved with a page break
            if (tag == "delete" and in_band(old_items)) or (tag == "insert" and in_band(new_items)):
                continue
            if tag == "replace" and in_band(old_items) and in_band(new_items):
                continue
            type_ = {"replace": "text-replace", "delete": "text-delete", "insert": "text-insert"}[tag]
            old_parts, new_parts = by_page(old_items), by_page(new_items)
            if tag == "delete":
                # anchor on the new page where the deleted text belonged
                if j1 < len(b):
                    anchor_pd, anchor_w = b[j1]
                    anchor = [round(anchor_w.rect[0], 2), round(anchor_w.rect[1], 2)]
                elif b:
                    anchor_pd, anchor_w = b[-1]
                    anchor = [round(anchor_w.rect[2], 2), round(anchor_w.rect[1], 2)]
                else:
                    anchor_pd, anchor = None, [36.0, 36.0]
                for po, ws in old_parts:
                    changes.append(
                        _new_change(type_, po, anchor_pd, old_rects=_merge_word_rects(ws), old_text=_excerpt(ws),
                                    anchor=anchor)  # fmt: skip
                    )
                continue
            if tag == "insert":
                ctx_pd = a[i1][0] if i1 < len(a) else (a[-1][0] if a else None)
                for pn, ws in new_parts:
                    changes.append(
                        _new_change(type_, ctx_pd, pn, new_rects=_merge_word_rects(ws), new_text=_excerpt(ws))
                    )
                continue
            for k in range(max(len(old_parts), len(new_parts))):
                po, ows = old_parts[k] if k < len(old_parts) else (old_parts[-1][0], [])
                pn, nws = new_parts[k] if k < len(new_parts) else (new_parts[-1][0], [])
                changes.append(
                    _new_change(
                        type_,
                        po,
                        pn,
                        old_rects=_merge_word_rects(ows),
                        new_rects=_merge_word_rects(nws),
                        old_text=_excerpt(ows) if ows else None,
                        new_text=_excerpt(nws) if nws else None,
                    )
                )
        progress(0.85, "Mapping changes to pages")
        for ch in changes:
            k = pair_of(ch["old_page"], ch["new_page"])
            ch["pair"] = k
            self.pairs[k]["changes"] += 1
        changes.sort(key=lambda ch: (ch["pair"], *self._sort_key(ch)))
        self.changes = changes
        for i, ch in enumerate(self.changes, 1):
            ch["id"] = i

    @staticmethod
    def _sort_key(ch: dict[str, Any]) -> tuple:
        if ch["type"].startswith("page-"):
            return (0, 0.0, 0.0)
        r = (ch["new_rects"] or ch["old_rects"] or [[0, 0, 0, 0]])[0]
        return (1, round(r[1] / 4), r[0])

    def _diff_pair(self, po: PageData | None, pn: PageData | None, status: str) -> list[dict[str, Any]]:
        if po is None and pn is not None:
            return [_new_change("page-inserted", None, pn, new_rects=[pn.rect], new_text=self._page_excerpt(pn))]
        if pn is None and po is not None:
            return [_new_change("page-deleted", po, None, old_rects=[po.rect], old_text=self._page_excerpt(po))]
        assert po is not None and pn is not None
        out: list[dict[str, Any]] = []
        if status == "moved":
            out.append(
                _new_change(
                    "page-moved",
                    po,
                    pn,
                    old_text=f"Old page {po.number}",
                    new_text=f"Now page {pn.number} (similarity {self._sim(po, pn):.0%})",
                )
            )
        if abs(po.width - pn.width) > 1 or abs(po.height - pn.height) > 1:
            out.append(
                _new_change(
                    "formatting",
                    po,
                    pn,
                    old_text=f"Page size {po.width:.0f} x {po.height:.0f} pt",
                    new_text=f"Page size {pn.width:.0f} x {pn.height:.0f} pt",
                )
            )
        page_o, page_n = self.da[po.pno], self.db[pn.pno]
        p = self.params
        scanned = self.mode == "scanned"
        # scans: diff the (OCR or born-digital) text layer whenever both pages have one
        use_text = p.text and (not scanned or (bool(po.words) and bool(pn.words)))
        if use_text:
            tc, eq = text_changes(po, pn, page_o, page_n, self.opts, p)
            out.extend(tc)
            self.equal_tokens += eq
        if p.graphics:
            out.extend(image_changes(po, pn, page_o, page_n))
            vc, skipped = vector_changes(po, pn, page_o, page_n, p, self.opts.min_change_area_pt)
            out.extend(vc)
            if skipped:
                self.warnings.append(
                    f"New page {pn.number}: too many vector paths for an object diff; used the visual diff only"
                )
        if p.pixel:
            mask_old = list(po.ignore_rects)
            mask_new = list(pn.ignore_rects)
            if not scanned or use_text:
                # text is handled by the word diff; only look for what the object diff cannot explain
                mask_old += [_inflate(w.rect, 1) for w in po.raw]
                mask_new += [_inflate(w.rect, 1) for w in pn.raw]
            for ch in out:
                mask_old += [_inflate(r, 2) for r in ch["old_rects"]]
                mask_new += [_inflate(r, 2) for r in ch["new_rects"]]
                mask_old += [_inflate(r, 2) for r in ch["new_rects"]]
                mask_new += [_inflate(r, 2) for r in ch["old_rects"]]
            regions, frac = pixel_regions(page_o, page_n, self.opts, p, mask_old, mask_new)
            self.visual.append(1.0 - frac)
            img_rects = [im["rect"] for im in _images(page_n, [])] if not scanned else []
            for r in regions:
                is_img = scanned or any(_intersects(r, ir) for ir in img_rects)
                rr = _round_rect(r)
                out.append(
                    _new_change(
                        "image-changed" if is_img else "vector-changed",
                        po,
                        pn,
                        old_rects=[rr],
                        new_rects=[rr],
                        old_text="Visual difference",
                        new_text="Visual difference",
                    )
                )
        return out

    def _gap_score(self, i: int, j: int) -> float:
        """Word-sequence similarity (LCS ratio) blended with the thumbnail correlation.

        Survives edits that break every shingle (e.g. every other word changed) while unrelated pages,
        whose word sequences share little in order (about 0.2-0.3 for prose), stay low."""
        po, pn = self.old[i], self.new[j]
        a, b = [w.norm for w in po.words], [w.norm for w in pn.words]
        if not a or not b or self.mode == "scanned":
            return 0.0
        if 2 * min(len(a), len(b)) / (len(a) + len(b)) < GAP_RATIO:
            return 0.0
        ratio = lcs_ratio(a, b)
        if ratio < GAP_RATIO:
            return 0.0
        img = 1.0 if not po.thumb.any() and not pn.thumb.any() else max(0.0, float(po.thumb @ pn.thumb))
        return 0.6 * ratio + 0.4 * img

    def _sim(self, po: PageData, pn: PageData) -> float:
        for e in self.entries:
            if e["old"] is not None and self.old[e["old"]] is po and e["new"] is not None and self.new[e["new"]] is pn:
                return e["similarity"]
        return 0.0

    @staticmethod
    def _page_excerpt(pd: PageData) -> str:
        return _excerpt(pd.words[:60]) if pd.words else f"Page {pd.number} (no text)"

    # ---- outputs ----------------------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        by_type = Counter(c["type"] for c in self.changes)
        statuses = Counter(p["status"] for p in self.pairs)
        if self.total_tokens:
            sim = 200.0 * self.equal_tokens / self.total_tokens
        elif self.visual:
            n_unpaired = statuses["inserted"] + statuses["deleted"]
            sim = 100.0 * sum(self.visual) / (len(self.visual) + n_unpaired)
        else:
            sim = 100.0 if not self.changes else 0.0
        return {
            "total": len(self.changes),
            "by_type": {t: by_type[t] for t in CHANGE_TYPES if by_type[t]},
            "pages_changed": sum(1 for p in self.pairs if p["changes"]),
            "pages_matched": statuses["matched"] + statuses["moved"],
            "pages_moved": statuses["moved"],
            "pages_inserted": statuses["inserted"],
            "pages_deleted": statuses["deleted"],
            "similarity_percent": round(min(100.0, sim), 2),
            "old_pages": len(self.old),
            "new_pages": len(self.new),
            "mode": self.mode,
        }

    def flat_changes(self, limit: int | None = None) -> list[dict[str, Any]]:
        """UI shape (ResultsStep compare view): type/page/old/new strings plus navigation boxes."""
        out = []
        for c in self.changes[:limit]:
            out.append(
                {
                    "id": c["id"],
                    "type": c["type"],
                    "page": c["new_page"] if c["new_page"] is not None else c["old_page"],
                    "old": c["old_text"],
                    "new": c["new_text"],
                    "old_page": c["old_page"],
                    "new_page": c["new_page"],
                    "old_rects": c["old_rects"],
                    "new_rects": c["new_rects"],
                }
            )
        return out

    def nested_changes(self) -> list[dict[str, Any]]:
        """JSON report shape: {id, type, old: {page, rects, text}, new: {page, rects, text}}."""
        return [
            {
                "id": c["id"],
                "type": c["type"],
                "old": {"page": c["old_page"], "rects": c["old_rects"], "text": c["old_text"]},
                "new": {"page": c["new_page"], "rects": c["new_rects"], "text": c["new_text"], "anchor": c["anchor"]},
            }
            for c in self.changes
        ]


def _inflate(r, d: float) -> tuple[float, float, float, float]:
    return (r[0] - d, r[1] - d, r[2] + d, r[3] + d)


# ---- report PDF ------------------------------------------------------------------------------

SHEET_W, SHEET_H = 1190.0, 842.0
A4_W, A4_H = 595.0, 842.0
LIST_TOP = 92.0
LIST_BOTTOM = 52.0
LIST_CELL_CHARS = 160


def _pdf_text(s: Any) -> str:
    """Text safe for the built-in Helvetica (WinAnsi); only used for strings we write ourselves."""
    t = str(s if s is not None else "").replace("→", "->").replace("…", "...")
    return t.encode("cp1252", "replace").decode("cp1252")


def _clip(s: Any, n: int) -> str:
    t = _pdf_text(s).replace("\n", " ")
    return t if len(t) <= n else t[: n - 3] + "..."


def _winansi(t: str) -> bool:
    try:
        t.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return True


def _hex(c) -> str:
    return "#" + "".join(f"{round(255 * v):02x}" for v in c)


_CSS = "* {font-family: sans-serif;} "


def _utext(
    pg: pymupdf.Page,
    x: float,
    y: float,
    text: Any,
    fontsize: float,
    color=(0, 0, 0),
    width: float = 480.0,
    bold: bool = False,
) -> None:
    """One line of user text (file names, excerpts) at baseline ``(x, y)``.

    WinAnsi text goes straight to Helvetica; anything else (Cyrillic, Greek, CJK, Arabic...) is laid out
    by MuPDF's HTML engine, which embeds subsets of its built-in Noto / Droid fallback fonts."""
    t = " ".join(str(text if text is not None else "").split())
    n = max(8, int(width / (fontsize * 0.5)))
    t = t if len(t) <= n else t[: n - 1] + "…"
    if _winansi(t.replace("…", "...")):
        t = t.replace("…", "...")
        while len(t) > 4 and pymupdf.get_text_length(t, "hebo" if bold else "helv", fontsize) > width:
            t = t[:-4] + "..."
        pg.insert_text((x, y), t, fontsize=fontsize, color=color, fontname="hebo" if bold else "helv")
        return
    weight = "bold" if bold else "normal"
    body = (f"<div style='font-size:{fontsize}pt;color:{_hex(color)};font-weight:{weight};white-space:nowrap'>"
            f"{html.escape(t)}</div>")  # fmt: skip
    pg.insert_htmlbox(pymupdf.Rect(x, y - fontsize * 1.1, x + width, y + fontsize * 0.7), body, css=_CSS)


def _place(slot: pymupdf.Rect, w: float, h: float) -> tuple[pymupdf.Rect, float]:
    s = min(slot.width / max(w, 1), slot.height / max(h, 1))
    pw, ph = w * s, h * s
    x0 = slot.x0 + (slot.width - pw) / 2
    return pymupdf.Rect(x0, slot.y0, x0 + pw, slot.y0 + ph), s


def _cover(report: pymupdf.Document, cmp: Comparison, names: tuple[str, str], summary: dict[str, Any]) -> None:
    pg = report.new_page(width=A4_W, height=A4_H)
    m = 48
    pg.insert_text((m, 72), "Document comparison report", fontsize=22, fontname="hebo")
    pg.insert_text((m, 92), time.strftime("Generated %Y-%m-%d %H:%M"), fontsize=9, color=GRAY)
    y = 124
    rows = [
        ("Old document", f"{names[0]}  ({cmp.da.page_count} pages, {summary['old_pages']} compared)"),
        ("New document", f"{names[1]}  ({cmp.db.page_count} pages, {summary['new_pages']} compared)"),
        ("Method", f"{cmp.mode}  ({cmp.mode_reason})"),
    ]
    keys = ("ignore_case", "ignore_whitespace", "ignore_punctuation", "ignore_headers_footers")
    flags = [k.replace("_", " ") for k in keys if getattr(cmp.opts, k)]
    if cmp.opts.ignore_regions:
        flags.append(f"{len(cmp.opts.ignore_regions)} ignored region(s)")
    rows.append(("Options", ", ".join(flags) or "none"))
    for k, v in rows:
        pg.insert_text((m, y), k, fontsize=10, fontname="hebo")
        _utext(pg, m + 110, y, v, 10, width=A4_W - 2 * m - 110)
        y += 18
    y += 14
    pg.insert_text((m, y), "Summary", fontsize=14, fontname="hebo")
    y += 10
    srows = [
        ("Total changes", summary["total"]),
        ("Similarity", f"{summary['similarity_percent']:.1f}%"),
        ("Page pairs", len(cmp.pairs)),
        ("Pages matched", summary["pages_matched"]),
        ("Pages moved", summary["pages_moved"]),
        ("Pages inserted", summary["pages_inserted"]),
        ("Pages deleted", summary["pages_deleted"]),
        ("Pages with changes", summary["pages_changed"]),
    ]
    y = _table(pg, m, y, [("Measure", 300), ("Value", 199)], [[a, str(b)] for a, b in srows])
    y += 24
    pg.insert_text((m, y), "Changes by type", fontsize=14, fontname="hebo")
    y += 10
    by = summary["by_type"]
    trows = [[TYPE_LABELS[t], str(by.get(t, 0))] for t in CHANGE_TYPES]
    y0 = y
    y = _table(pg, m, y, [("Type", 300), ("Count", 199)], trows)
    shape = pg.new_shape()
    for i, t in enumerate(CHANGE_TYPES):
        ry = y0 + 18 * (i + 1) + 5
        shape.draw_rect(pymupdf.Rect(m + 286, ry, m + 296, ry + 8))
        shape.finish(color=TYPE_COLORS[t][1], fill=TYPE_COLORS[t][1], fill_opacity=0.5, width=0.5)
    shape.commit()
    y += 22
    pg.insert_textbox(
        pymupdf.Rect(m, y, A4_W - m, y + 60),
        "Each following sheet shows the old page on the left and the new page on the right. Deletions are red on "
        "the old page, insertions green on the new page, replacements amber on both, formatting purple and moved "
        "pages blue. Numbers match the change list at the end of the report.",
        fontsize=9,
        color=GRAY,
    )


def _table(pg: pymupdf.Page, x: float, y: float, cols: list[tuple[str, float]], rows: list[list[str]]) -> float:
    rh = 18.0
    width = sum(w for _, w in cols)
    shape = pg.new_shape()
    shape.draw_rect(pymupdf.Rect(x, y, x + width, y + rh))
    shape.finish(color=None, fill=(0.93, 0.93, 0.95))
    for i in range(len(rows) + 1):
        shape.draw_line((x, y + rh * (i + 1)), (x + width, y + rh * (i + 1)))
    shape.finish(color=(0.8, 0.8, 0.82), width=0.5)
    shape.commit()
    cx = x
    for name, w in cols:
        pg.insert_text((cx + 6, y + 12.5), name, fontsize=9, fontname="hebo")
        cx += w
    for r, row in enumerate(rows):
        cx = x
        for c, (_, w) in enumerate(cols):
            pg.insert_text((cx + 6, y + rh * (r + 1) + 12.5), _clip(row[c], int(w / 5)), fontsize=9)
            cx += w
    return y + rh * (len(rows) + 1)


_LABEL_FONT = pymupdf.Font("hebo")


class _Marks:
    """Change marks of one sheet, grouped by colour so each group is a single path with one fill.

    Drawing (and labelling) thousands of marks one ``draw_rect``/``finish``/``insert_text`` at a time made
    sheets with many changes take seconds, so the ``re`` operators are written straight into the shape's
    content (report sheets are unrotated, so PDF y = height - y) and labels share one TextWriter."""

    def __init__(self, page_rect: pymupdf.Rect) -> None:
        self.height = page_rect.height
        self.rects: dict[tuple, list[tuple[float, float, float, float]]] = defaultdict(list)
        self.boxes: dict[tuple, list[tuple[float, float, float, float]]] = defaultdict(list)
        self.tw = pymupdf.TextWriter(page_rect)

    def add(self, rects: list, place: pymupdf.Rect, scale: float, color, label: str | None) -> None:
        """Outline ``rects`` (source page points) inside ``place`` and queue the numbered label."""
        first = None
        px0, py0, px1, py1 = place.x0, place.y0, place.x1, place.y1
        for r in rects:
            x0, y0 = max(px0, px0 + r[0] * scale), max(py0, py0 + r[1] * scale)
            x1, y1 = min(px1, px0 + r[2] * scale), min(py1, py0 + r[3] * scale)
            if x1 <= x0 or y1 <= y0:  # outside the page slot
                continue
            x1, y1 = max(x1, x0 + 2), max(y1, y0 + 2)
            self.rects[tuple(color)].append((x0, y0, x1, y1))
            first = first or (x0, y0)
        if first is not None and label:
            w = 4 + 3.6 * len(label)
            lx = max(px0, min(first[0], px1 - w))
            ly = max(py0, first[1] - 8.5)
            self.boxes[tuple(color)].append((lx, ly, lx + w, ly + 8.5))
            self.tw.append((lx + 2, ly + 6.8), label, font=_LABEL_FONT, fontsize=6.5)

    def _path(self, shape, rects: list[tuple[float, float, float, float]]) -> None:
        h = self.height
        ops = (f"{x0:.2f} {h - y1:.2f} {x1 - x0:.2f} {y1 - y0:.2f} re\n" for x0, y0, x1, y1 in rects)
        shape.draw_cont += "".join(ops)
        shape.updateRect(
            (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))
        )

    def commit(self, pg: pymupdf.Page) -> None:
        shape = pg.new_shape()
        for color, rects in self.rects.items():
            self._path(shape, rects)
            shape.finish(color=color, fill=color, fill_opacity=0.25, width=0.6)
        for color, rects in self.boxes.items():
            self._path(shape, rects)
            shape.finish(color=color, fill=color, width=0.3)
        shape.commit()
        if self.boxes:
            self.tw.write_text(pg, color=(1, 1, 1))


def _sheet(
    report: pymupdf.Document, cmp: Comparison, k: int, pair: dict[str, Any], changes: list, names, total: int
) -> None:
    pg = report.new_page(width=SHEET_W, height=SHEET_H)
    m, gut, head, foot = 28.0, 24.0, 62.0, 22.0
    slot_w = (SHEET_W - 2 * m - gut) / 2
    left = pymupdf.Rect(m, head, m + slot_w, SHEET_H - foot - 8)
    right = pymupdf.Rect(m + slot_w + gut, head, SHEET_W - m, SHEET_H - foot - 8)
    st = pair["status"]
    title = {
        "matched": f"Old page {pair['old_page']}  vs  new page {pair['new_page']}",
        "moved": f"Page moved: old page {pair['old_page']} is now page {pair['new_page']}",
        "inserted": f"Page inserted: new page {pair['new_page']}",
        "deleted": f"Page deleted: old page {pair['old_page']}",
    }[st]
    pg.insert_text((m, 26), title, fontsize=13, fontname="hebo")
    sim = f"  -  similarity {pair['similarity']:.0%}" if st in ("matched", "moved") else ""
    pg.insert_text((m, 40), f"{pair['changes']} change(s){sim}", fontsize=9, color=GRAY)
    _utext(pg, left.x0, head - 4, f"OLD: {names[0]}", 8, RED, width=slot_w)
    _utext(pg, right.x0, head - 4, f"NEW: {names[1]}", 8, GREEN, width=slot_w)
    places: dict[str, tuple[pymupdf.Rect, float] | None] = {"old": None, "new": None}
    for side, slot, doc, pno in (("old", left, cmp.da, pair["old_page"]), ("new", right, cmp.db, pair["new_page"])):
        if pno is None:
            pg.draw_rect(slot, color=(0.8, 0.8, 0.8), fill=(0.96, 0.96, 0.96), width=0.5, dashes="[3 3] 0")
            msg = "No matching page (inserted in the new document)" if side == "old" else "No matching page (deleted)"
            pg.insert_textbox(pymupdf.Rect(slot.x0, slot.y0 + slot.height / 2 - 10, slot.x1, slot.y1),
                              msg, fontsize=11, color=GRAY, align=pymupdf.TEXT_ALIGN_CENTER)  # fmt: skip
            continue
        src = doc[pno - 1]
        place, scale = _place(slot, src.rect.width, src.rect.height)
        show_page_upright(pg, place, doc, pno - 1)
        border = {"inserted": GREEN, "deleted": RED, "moved": BLUE}.get(st, (0.7, 0.7, 0.7))
        pg.draw_rect(place, color=border, width=1.5 if st != "matched" else 0.5)
        places[side] = (place, scale)
    marks = _Marks(pg.rect)
    for ch in changes:
        if ch["type"].startswith("page-"):
            continue
        c_old, c_new = TYPE_COLORS[ch["type"]]
        label = str(ch["id"])
        if places["old"] and ch["old_rects"]:
            marks.add(ch["old_rects"], *places["old"], c_old, label)
        if places["new"] and ch["new_rects"]:
            marks.add(ch["new_rects"], *places["new"], c_new, label)
    marks.commit(pg)
    pg.insert_text((m, SHEET_H - 12), f"AM PDF Editor Compare  -  sheet {k + 1} of {total}", fontsize=7.5, color=GRAY)


_LIST_CSS = (
    "* {font-family: sans-serif; font-size: 7pt;} table {border-collapse: collapse;} "
    "td, th {border-bottom: 0.4pt solid #dcdce0; padding: 2.5pt 3pt; vertical-align: top; text-align: left;} "
    "th {background-color: #ededf2; font-weight: bold; font-size: 7.5pt; white-space: nowrap;} "
    "p.none {font-size: 11pt; color: #737373;}"
)
# MuPDF's HTML tables size columns from their content (width hints are ignored), so the excerpt columns
# simply take whatever room the short ones leave
_LIST_COLS = ["&#160;", "#", "Type", "Old p.", "New p.", "Old", "New"]


def _cell(s: Any) -> str:
    t = " ".join(str(s if s is not None else "").split())
    if len(t) > LIST_CELL_CHARS:
        t = t[: LIST_CELL_CHARS - 1] + "…"
    return html.escape(t)


def _change_list(report: pymupdf.Document, changes: list[dict[str, Any]], truncated: int) -> int:
    """Append the change list: one HTML table laid out and paginated by MuPDF's Story engine.

    Story handles any script (fallback fonts), wraps excerpts and sizes rows, and is roughly 25x faster
    than one ``insert_textbox`` per cell. Returns the number of pages added."""
    if changes:
        head = "".join(f"<th>{n}</th>" for n in _LIST_COLS)
        rows = [
            f"<tr><td class='sw' style='background-color:{_hex(TYPE_COLORS[ch['type']][1])}'>&#160;</td>"
            f"<td>{ch['id']}</td><td>{TYPE_LABELS[ch['type']]}</td><td>{ch['old_page'] or '-'}</td>"
            f"<td>{ch['new_page'] or '-'}</td><td>{_cell(ch['old_text'])}</td><td>{_cell(ch['new_text'])}</td></tr>"
            for ch in changes
        ]
        body = f"<table><tr>{head}</tr>{''.join(rows)}</table>"
    else:
        body = "<p class='none'>No differences found.</p>"
    story = pymupdf.Story(body, user_css=_LIST_CSS)
    page_rect = pymupdf.Rect(0, 0, A4_W, A4_H)
    where = pymupdf.Rect(36, LIST_TOP - 18, A4_W - 36, A4_H - LIST_BOTTOM)
    laid = story.write_with_links(lambda _n, _filled: (page_rect, where, None))
    start = report.page_count
    try:
        report.insert_pdf(laid)
    finally:
        laid.close()
    pages = report.page_count - start
    for p in range(pages):
        pg = report[start + p]
        title = "List of changes" + (f" (continued, {p + 1}/{pages})" if p else "")
        pg.insert_text((36, 56), title, fontsize=16, fontname="hebo")
        if truncated and p == pages - 1:
            pg.insert_text((36, A4_H - 34), f"{truncated} further change(s) are listed in the JSON report.",
                           fontsize=8, color=GRAY)  # fmt: skip
    return pages


def filter_changes(changes: list[dict[str, Any]], report_types: Iterable[str] | None) -> list[dict[str, Any]]:
    """Changes whose type is in ``report_types`` (all of them when it is None)."""
    if report_types is None:
        return list(changes)
    keep = set(report_types)
    return [c for c in changes if c["type"] in keep]


def build_report(
    cmp: Comparison,
    names: tuple[str, str],
    include_unchanged: bool = True,
    report_types: Iterable[str] | None = None,
) -> pymupdf.Document:
    """Cover + one side-by-side sheet per pair + change list (only ``report_types`` when given)."""
    report = pymupdf.open()
    changes = filter_changes(cmp.changes, report_types)
    summary = cmp.summary()
    if report_types is not None:
        summary = {**summary, **_filtered_summary(changes)}
    _cover(report, cmp, names, summary)
    by_pair: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for ch in changes:
        by_pair[ch["pair"]].append(ch)
    shown = [(k, p) for k, p in enumerate(cmp.pairs) if include_unchanged or by_pair.get(k)]
    for n, (k, pair) in enumerate(shown):
        _sheet(report, cmp, n, {**pair, "changes": len(by_pair.get(k, []))}, by_pair.get(k, []), names, len(shown))
    listed = changes[:MAX_REPORT_CHANGES]
    _change_list(report, listed, len(changes) - len(listed))
    report.set_metadata(
        {"title": f"Comparison: {names[0]} vs {names[1]}", "creator": "AM PDF Editor", "producer": "AM PDF Editor"}
    )
    return report


def _filtered_summary(changes: list[dict[str, Any]]) -> dict[str, Any]:
    by_type = Counter(c["type"] for c in changes)
    return {
        "total": len(changes),
        "by_type": {t: by_type[t] for t in CHANGE_TYPES if by_type[t]},
        "pages_changed": len({c["pair"] for c in changes}),
    }


# ---- annotated copy --------------------------------------------------------------------------


def annotate_new(doc: pymupdf.Document, cmp: Comparison, report_types: Iterable[str] | None = None) -> Counter:
    """Add review annotations for every change (of ``report_types``, when given) to ``doc`` (the new
    document). Returns counts by annot type."""
    counts: Counter = Counter()
    deleted_before: dict[int, list[int]] = defaultdict(list)
    pending: list[int] = []
    wanted = set(report_types) if report_types is not None else set(CHANGE_TYPES)
    for e in cmp.pairs if "page-deleted" in wanted else []:
        if e["status"] == "deleted":
            pending.append(e["old_page"])
        elif e["new_page"] is not None and pending:
            deleted_before[e["new_page"]].extend(pending)
            pending = []
    if pending and cmp.new:
        deleted_before[cmp.new[-1].number].extend(-p for p in pending)  # negative: deleted after this page

    def info(annot, ch: dict[str, Any] | None, contents: str, subject: str) -> None:
        annot.set_info(title=AUTHOR, content=contents, subject=subject)
        annot.update()

    for ch in cmp.changes:
        if ch["new_page"] is None or ch["type"] not in wanted:
            continue
        page = doc[ch["new_page"] - 1]
        t = ch["type"]
        color = TYPE_COLORS[t][1]
        desc = _describe(ch)
        if t in ("text-insert", "text-replace", "formatting") and ch["new_rects"]:
            quads = [to_page_space(page, pymupdf.Rect(r).quad) for r in ch["new_rects"]]
            a = page.add_highlight_annot(quads=quads)
            a.set_colors(stroke=color)
            info(a, ch, desc, TYPE_LABELS[t])
            counts["Highlight"] += 1
        elif t in ("image-added", "image-changed", "vector-changed") and ch["new_rects"]:
            for r in ch["new_rects"]:
                a = page.add_rect_annot(to_page_space(page, _inflate(r, 1.5)))
                a.set_colors(stroke=color)
                a.set_border(width=1.2)
                info(a, ch, desc, TYPE_LABELS[t])
                counts["Square"] += 1
        elif t in ("image-removed", "vector-changed") and ch["old_rects"]:
            r = pymupdf.Rect(_inflate(ch["old_rects"][0], 1.5)) & page.rect
            if r.is_empty:
                continue
            a = page.add_rect_annot(to_page_space(page, r))
            a.set_colors(stroke=RED)
            a.set_border(width=1.0, dashes=[3, 2])
            info(a, ch, desc, TYPE_LABELS[t])
            counts["Square"] += 1
        elif t == "text-delete":
            x, y = ch["anchor"] or [36.0, 36.0]
            pt = to_page_space(page, pymupdf.Point(max(0, x - 2), max(0, y)))
            a = page.add_caret_annot(pt)
            a.set_colors(stroke=RED)
            info(a, ch, desc, TYPE_LABELS[t])
            counts["Caret"] += 1
        elif t == "page-inserted":
            a = page.add_rect_annot(to_page_space(page, pymupdf.Rect(4, 4, page.rect.width - 4, page.rect.height - 4)))
            a.set_colors(stroke=GREEN)
            a.set_border(width=2)
            info(a, ch, desc, TYPE_LABELS[t])
            counts["Square"] += 1
        elif t in ("page-moved",) or (t == "formatting" and not ch["new_rects"]):
            a = page.add_text_annot(
                to_page_space(page, pymupdf.Point(12, 12 + 20 * counts["_note" + str(page.number)])), desc
            )
            a.set_colors(stroke=color)
            counts["_note" + str(page.number)] += 1
            info(a, ch, desc, TYPE_LABELS[t])
            counts["Text"] += 1
    for new_page, olds in deleted_before.items():
        page = doc[new_page - 1]
        after = any(p < 0 for p in olds)
        nums = ", ".join(str(abs(p)) for p in olds)
        msg = f"Old page(s) {nums} deleted {'after' if after else 'before'} this page"
        a = page.add_text_annot(to_page_space(page, pymupdf.Point(page.rect.width - 32, 12)), msg, icon="Note")
        a.set_colors(stroke=RED)
        info(a, None, msg, TYPE_LABELS["page-deleted"])
        counts["Text"] += 1
    return Counter({k: v for k, v in counts.items() if not k.startswith("_")})


def _describe(ch: dict[str, Any]) -> str:
    label = TYPE_LABELS[ch["type"]]
    parts = [f"#{ch['id']} {label}"]
    if ch["old_text"]:
        parts.append(f"Old: {ch['old_text']}")
    if ch["new_text"]:
        parts.append(f"New: {ch['new_text']}")
    if ch["old_page"] and ch["new_page"] and ch["old_page"] != ch["new_page"]:
        parts.append(f"(old page {ch['old_page']})")
    return "\n".join(parts)


# ---- endpoints -------------------------------------------------------------------------------


def _pages(spec: str, doc: pymupdf.Document, label: str) -> list[int]:
    try:
        return parse_page_spec(spec or "all", doc.page_count)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid {label} page selection: {e}") from e


def _open_one(file_id: str, password: str | None, label: str) -> pymupdf.Document:
    try:
        return open_pdf(file_id, password)
    except HTTPException:
        raise
    except (pymupdf.FileDataError, RuntimeError, ValueError) as e:
        name = store.get(file_id).name
        raise HTTPException(status_code=422, detail=f"The {label} document {name!r} is not a readable PDF: {e}") from e


def _open_pair(req: CompareRequest):
    old_id, new_id, old_pw, new_pw = req.resolve()
    sa, sb = store.get(old_id), store.get(new_id)
    da = _open_one(old_id, old_pw, "old")
    try:
        db = _open_one(new_id, new_pw, "new")
    except Exception:
        da.close()
        raise
    if da.page_count == 0 or db.page_count == 0:
        da.close()
        db.close()
        raise HTTPException(status_code=400, detail="Both documents need at least one page")
    return sa, sb, da, db, new_id, new_pw


def _run(req: CompareRequest, progress: ProgressFn, annotate: bool) -> ToolResult:
    sa, sb, da, db, new_id, new_pw = _open_pair(req)
    try:
        cmp = Comparison(da, db, _pages(req.old_pages, da, "old"), _pages(req.new_pages, db, "new"), req.mode,
                         req.options, progress)  # fmt: skip
        summary = cmp.summary()
        warnings = list(dict.fromkeys(cmp.warnings))
        data: dict[str, Any] = {
            "summary": summary,
            "mode": cmp.mode,
            "mode_reason": cmp.mode_reason,
            "files": {"old": sa.name, "new": sb.name},
            "pairs": cmp.pairs,
            "report_types": req.report_types,
        }
        if len(cmp.changes) > MAX_DATA_CHANGES:
            notice = f"Showing the first {MAX_DATA_CHANGES} of {len(cmp.changes)} changes"
            warnings.append(notice + ("; download the JSON report for all of them" if not annotate else ""))
            data["changes_notice"] = notice
        data["changes"] = cmp.flat_changes(MAX_DATA_CHANGES)
        outputs = []
        progress(0.92, "Writing results")
        if annotate:
            out = open_pdf(new_id, new_pw)
            try:
                counts = annotate_new(out, cmp, req.report_types)
                sf = save_doc(out, with_suffix(sb.name, "-compared"))
                outputs.append(file_out(sf, out.page_count))
            finally:
                out.close()
            data["annotations"] = dict(counts)
            data["annotations_added"] = sum(counts.values())
        else:
            if req.report in ("pdf", "both"):
                report = build_report(cmp, (sa.name, sb.name), req.include_unchanged_pages, req.report_types)
                try:
                    sf = save_doc(report, "comparison-report.pdf")
                    outputs.append(file_out(sf, report.page_count))
                    data["report_pages"] = report.page_count
                finally:
                    report.close()
            if req.report in ("json", "both"):
                nested = cmp.nested_changes()
                if req.report_types is not None:
                    keep = set(req.report_types)
                    nested = [c for c in nested if c["type"] in keep]
                payload = {
                    "files": data["files"],
                    "mode": cmp.mode,
                    "mode_reason": cmp.mode_reason,
                    "options": req.options.model_dump(),
                    "report_types": req.report_types,
                    "summary": summary
                    if req.report_types is None
                    else {**summary, **_filtered_summary(filter_changes(cmp.changes, req.report_types))},
                    "pairs": cmp.pairs,
                    "changes": nested,
                }
                sj = store.save_bytes(json.dumps(payload, indent=2).encode("utf-8"), "comparison-report.json",
                                      "application/json")  # fmt: skip
                outputs.append(file_out(sj))
    finally:
        da.close()
        db.close()
    return ToolResult(outputs=outputs, data=data, warnings=warnings)


def _dispatch(req: CompareRequest, annotate: bool) -> ToolResult | JobOut:
    # validate everything (ids, passwords, readable PDFs, page selections) before deciding or queueing,
    # so a background request fails with the same 4xx as a synchronous one
    _, _, da, db, _, _ = _open_pair(req)
    try:
        n_old, n_new = len(_pages(req.old_pages, da, "old")), len(_pages(req.new_pages, db, "new"))
        if n_old * n_new > MAX_ALIGN_CELLS:
            raise HTTPException(
                status_code=422, detail=f"Too many pages to align ({n_old} x {n_new}); compare smaller page ranges"
            )
        total = n_old + n_new
    finally:
        da.close()
        db.close()
    background = req.background if req.background is not None else total > ASYNC_PAGE_THRESHOLD
    if background:
        return jobs.submit(lambda progress: _run(req, progress, annotate))
    return _run(req, _noop, annotate)


@router.post("/compare", response_model=ToolResult | JobOut)
def compare(req: CompareRequest):
    """Compare two PDFs: page matching, text/formatting/graphics diff, side-by-side report."""
    return _dispatch(req, annotate=False)


@router.post("/annotate", response_model=ToolResult | JobOut)
def annotate(req: CompareRequest):
    """Copy of the NEW document with every change marked up as review annotations by 'AM PDF Editor Compare'."""
    return _dispatch(req, annotate=True)


@router.get("/modes")
def modes() -> dict[str, Any]:
    """Comparison modes with descriptions (for the UI select) and the change types they can report."""
    return {"modes": MODES, "change_types": [{"value": t, "label": TYPE_LABELS[t]} for t in CHANGE_TYPES]}
