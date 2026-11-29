"""Preflight: profiles of checks, fixups and a PDF report, plus Fix Hairlines and Convert Colors.

PDF mechanics in one place:

* Most checks read the file twice, once with PyMuPDF (fonts, text spans with their effective size,
  render mode and colour, placed images with their transform, rendering for ink coverage and blank
  pages) and once with pikepdf (raw objects: page boxes, colour spaces, ExtGState, actions, the
  structure tree, Optional Content).
* Colour, transparency, overprint and stroke-width facts come from walking every content stream
  (page contents, then each form XObject and tiling pattern it invokes) while tracking the
  graphics state: ``q``/``Q``, ``cm`` (the CTM), ``w`` and ``gs`` (line width, overprint, soft
  masks, blend modes, constant alpha), the fill/stroke colour spaces set by ``cs``/``CS``/``g``/
  ``rg``/``k`` and friends, and the painting operators that actually use them. A stroke's width on
  paper is ``w`` times the CTM's scale at the moment the path is stroked.
* Fix Hairlines rewrites those streams with ``parse_content_stream``/``unparse_content_stream``:
  for every stroke thinner than the minimum, the ``w`` operator (or ``gs`` with ``/LW``) that set
  the width in force is raised so the stroke reaches the minimum under the CTM in force; forms are
  rewritten once each. Nothing else in the stream changes.
* Hidden-layer removal drops ``/OC ... BDC``/``EMC`` sections and ``Do`` of XObjects whose Optional
  Content group (or membership dictionary) is OFF in the default configuration.
* Convert Colors uses Ghostscript's ``pdfwrite`` colour conversion when Ghostscript is installed;
  without it pages are rendered to the target colour space and the original text is kept on top
  as an invisible (render mode 3) layer, so the page stays searchable.
"""

from __future__ import annotations

import html
import io
import json
import math
import re
import shutil
import struct
import tempfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pikepdf
import pymupdf
from fastapi import APIRouter, Depends, HTTPException
from pikepdf import Array, Dictionary, Name, Operator
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import Principal, get_principal
from ..db import get_db, iso
from ..models.preflight import PreflightProfile
from ..pdfutil import file_out, open_pdf, require_pdf, run, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import store

router = APIRouter(prefix="/api/preflight", tags=["preflight"])

# ---- plan gating (merged into app.plans at import time) -------------------------------------

TOOL_TIERS: dict[str, str] = {
    "preflight": "pro",
    "preflight-fix": "pro",
    "preflight-fix-profile": "pro",
    "fix-hairlines": "pro",
    "convert-colors": "pro",
    "preflight-report": "pro",
    "preflight-profiles": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "preflight": "Preflight",
    "preflight-fix": "Preflight fixups",
    "preflight-fix-profile": "Fix with a preflight profile",
    "fix-hairlines": "Fix hairlines",
    "convert-colors": "Convert colors",
    "preflight-report": "Preflight report",
    "preflight-profiles": "Custom preflight profiles",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/preflight/run"): "preflight",
    ("POST", "/api/preflight/fix"): "preflight-fix",
    ("POST", "/api/preflight/fix-profile"): "preflight-fix-profile",
    ("POST", "/api/preflight/fix-hairlines"): "fix-hairlines",
    ("POST", "/api/preflight/convert-colors"): "convert-colors",
    ("POST", "/api/preflight/report"): "preflight-report",
    ("POST", "/api/preflight/profiles"): "preflight-profiles",
    ("PUT", "/api/preflight/profiles/{profile_id}"): "preflight-profiles",
    ("DELETE", "/api/preflight/profiles/{profile_id}"): "preflight-profiles",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = {"preflight-profiles"}
FEATURES: dict[str, list[str]] = {
    "pro": [
        "Preflight with print, PDF/A, PDF/X and PDF/UA profiles, one-click fixups, hairline fixing, "
        "colour conversion and PDF reports",
        "Preflight: 60+ checks with page highlights, fixups linked to checks, PDF/X conversion and "
        "vector-preserving colour conversion with ICC profiles",
    ],
}


class PreflightSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    gs_bin: str = ""  # FOLIO_GS_BIN: explicit Ghostscript binary
    icc_fogra39: str = ""  # FOLIO_ICC_FOGRA39: path to a FOGRA39 (ISO Coated v2) ICC profile


pfsettings = PreflightSettings()

HIT_CAP = 200
MAX_CUSTOM_PROFILES = 100
PT_PER_MM = 72.0 / 25.4
PROCESS_INKS = {"Cyan", "Magenta", "Yellow", "Black"}
_IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_HEX = re.compile(r"#([0-9A-Fa-f]{2})")
_SUBSET = re.compile(r"^[A-Z]{6}\+")
_LANG = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$")

PAPER_MM: dict[str, tuple[float, float]] = {
    "A0": (841, 1189), "A1": (594, 841), "A2": (420, 594), "A3": (297, 420), "A4": (210, 297),
    "A5": (148, 210), "A6": (105, 148), "B4": (250, 353), "B5": (176, 250),
    "LETTER": (215.9, 279.4), "LEGAL": (215.9, 355.6), "TABLOID": (279.4, 431.8), "LEDGER": (431.8, 279.4),
    "EXECUTIVE": (184.2, 266.7),
}


def ghostscript_bin() -> str | None:
    """Ghostscript binary (FOLIO_GS_BIN or PATH) or None."""
    if pfsettings.gs_bin:
        if Path(pfsettings.gs_bin).exists():
            return pfsettings.gs_bin
        return shutil.which(pfsettings.gs_bin)
    for c in ("gs", "gswin64c", "gswin32c"):
        found = shutil.which(c)
        if found:
            return found
    return None


# ---- small helpers --------------------------------------------------------------------------


def _pages(spec: str | None, page_count: int) -> list[int]:
    try:
        return parse_page_spec(spec or "all", page_count)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


def _name(obj: Any) -> str:
    """A PDF name without the slash and with ``#xx`` escapes decoded (``/PANTONE#20185#20C``)."""
    s = str(obj)
    if s.startswith("/"):
        s = s[1:]
    return _HEX.sub(lambda m: chr(int(m.group(1), 16)), s)


def _f(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _is_dict(obj: Any) -> bool:
    return isinstance(obj, Dictionary | pikepdf.Stream)


def _get(d: Any, key: str, default: Any = None) -> Any:
    if not _is_dict(d):
        return default
    try:
        v = d.get(key)
    except Exception:  # noqa: BLE001 - broken references read as missing
        return default
    return default if v is None else v


def _key(obj: Any) -> tuple[int, int] | None:
    try:
        return obj.objgen if obj.is_indirect else None
    except Exception:  # noqa: BLE001
        return None


def _inherited(page_obj: Any, key: str) -> Any:
    """Inheritable page attribute (/Resources, /MediaBox, /CropBox, /Rotate) via /Parent."""
    node, hops = page_obj, 0
    while _is_dict(node) and hops < 64:
        v = _get(node, key)
        if v is not None:
            return v
        node, hops = _get(node, "/Parent"), hops + 1
    return None


def _mul(m: tuple[float, ...], n: tuple[float, ...]) -> tuple[float, ...]:
    """Matrix product ``m x n`` (apply m, then n), PDF row-vector convention."""
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D, e * A + f * C + E, e * B + f * D + F)


def _scale(m: tuple[float, ...]) -> float:
    """Average linear scale of a matrix (what a line width is multiplied by)."""
    return math.sqrt(abs(m[0] * m[3] - m[1] * m[2]))


def _apply(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    return (x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5])


def _matrix(obj: Any) -> tuple[float, ...]:
    try:
        vals = tuple(_f(v) for v in obj)
        return vals if len(vals) == 6 else _IDENT
    except TypeError:
        return _IDENT


def _appearance_streams(annot: Any) -> list[Any]:
    """The normal appearance stream(s) of a visible annotation (one per state for check boxes etc.)."""
    if not _is_dict(annot) or int(_f(_get(annot, "/F"), 0)) & 2:  # Hidden flag
        return []
    n = _get(_get(annot, "/AP"), "/N")
    if isinstance(n, pikepdf.Stream):
        return [n]
    if _is_dict(n):
        return [n[k] for k in n.keys() if isinstance(n[k], pikepdf.Stream)]
    return []


def _appearance_ctm(annot: Any, ap: Any) -> tuple[float, ...]:
    """Matrix from appearance-stream space to page space (PDF 32000 12.5.5).

    The form's BBox, transformed by its /Matrix, is fitted onto the annotation /Rect.
    """
    m = _matrix(_get(ap, "/Matrix", _IDENT))
    bbox, rect = _box(_get(ap, "/BBox")), _box(_get(annot, "/Rect"))
    if bbox is None or rect is None:
        return m
    pts = [_apply(m, x, y) for x, y in ((bbox[0], bbox[1]), (bbox[2], bbox[1]), (bbox[0], bbox[3]),
                                        (bbox[2], bbox[3]))]
    bx0, by0 = min(p[0] for p in pts), min(p[1] for p in pts)
    bw, bh = max(p[0] for p in pts) - bx0, max(p[1] for p in pts) - by0
    sx = (rect[2] - rect[0]) / bw if bw > 1e-9 else 1.0
    sy = (rect[3] - rect[1]) / bh if bh > 1e-9 else 1.0
    return _mul(m, (sx, 0.0, 0.0, sy, rect[0] - bx0 * sx, rect[1] - by0 * sy))


def _box(obj: Any) -> tuple[float, float, float, float] | None:
    try:
        x0, y0, x1, y1 = (_f(v) for v in obj)
    except (TypeError, ValueError):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _rect_out(bbox: Any, tm: pymupdf.Matrix | None = None) -> list[float] | None:
    """A PDF-space bbox mapped into PyMuPDF page coordinates (top-left origin), rounded."""
    if bbox is None:
        return None
    r = pymupdf.Rect(bbox)
    if tm is not None:
        r = r * tm
    return [round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)]


MAX_RASTER_PIXELS = 64_000_000  # per page for Convert Colors (about A0 at 200 dpi; 256 MB as CMYK)
MAX_CHECK_PIXELS = 16_000_000  # per page for rendering-based checks


def _capped_dpi(page: pymupdf.Page, dpi: int, max_pixels: int) -> int:
    """``dpi``, lowered so that rendering ``page`` stays within ``max_pixels`` pixels."""
    r = page.rect
    sq_in = max(r.width * r.height, 1.0) / (72.0 * 72.0)
    return max(1, min(int(dpi), int((max_pixels / sq_in) ** 0.5)))


def _mm(pt: float) -> float:
    return round(pt / PT_PER_MM, 1)


def _page_list(pages: Iterable[int]) -> str:
    """``[0, 1, 2, 5]`` -> ``"1-3, 6"`` (1-based)."""
    nums = sorted({p + 1 for p in pages})
    out: list[str] = []
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ", ".join(out)


def _version_tuple(v: str) -> tuple[int, int]:
    try:
        a, b = str(v).strip().split(".", 1)
        return int(a), int(b[:1] or 0)
    except ValueError:
        return (1, 7)


# ---- colour spaces --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Cs:
    """What a colour space paints with. ``model``: gray | rgb | cmyk | lab | spot | pattern | none."""

    family: str
    model: str
    families: frozenset[str]
    spots: tuple[str, ...] = ()
    calibrated: bool = False  # ICC-based or CIE-based (CalRGB/CalGray/Lab)


def _dev(name: str, model: str) -> _Cs:
    return _Cs(name, model, frozenset({name}))


GRAY, RGB, CMYK = _dev("DeviceGray", "gray"), _dev("DeviceRGB", "rgb"), _dev("DeviceCMYK", "cmyk")
PATTERN, UNKNOWN = _dev("Pattern", "pattern"), _dev("Unknown", "none")


def _resolve_cs(obj: Any, resources: Any, cache: dict, depth: int = 0) -> _Cs:
    """Classify a colour space object (name, resource name or array)."""
    if depth > 8 or obj is None:
        return UNKNOWN
    if isinstance(obj, Name):
        n = str(obj)
        if n in ("/DeviceGray", "/G"):
            return GRAY
        if n in ("/DeviceRGB", "/RGB"):
            return RGB
        if n in ("/DeviceCMYK", "/CMYK"):
            return CMYK
        if n == "/Pattern":
            return PATTERN
        sub = _get(_get(resources, "/ColorSpace"), n)
        return _resolve_cs(sub, resources, cache, depth + 1) if sub is not None else UNKNOWN
    if not isinstance(obj, Array) or len(obj) == 0:
        return UNKNOWN
    key = _key(obj)
    if key and key in cache:
        return cache[key]
    fam = _name(obj[0])
    cs: _Cs
    if fam == "ICCBased":
        n = int(_f(_get(obj[1], "/N"), 3)) if len(obj) > 1 else 3
        model = {1: "gray", 3: "rgb", 4: "cmyk"}.get(n, "none")
        cs = _Cs("ICCBased", model, frozenset({"ICCBased"}), calibrated=True)
    elif fam in ("CalRGB", "CalGray", "Lab"):
        cs = _Cs(fam, {"CalRGB": "rgb", "CalGray": "gray", "Lab": "lab"}[fam], frozenset({fam}), calibrated=True)
    elif fam in ("Indexed", "I"):
        base = _resolve_cs(obj[1], resources, cache, depth + 1) if len(obj) > 1 else UNKNOWN
        cs = _Cs("Indexed", base.model, base.families | {"Indexed"}, base.spots, base.calibrated)
    elif fam == "Separation":
        ink = _name(obj[1]) if len(obj) > 1 else ""
        if ink in PROCESS_INKS:
            cs = _Cs("Separation", "cmyk", frozenset({"Separation"}))
        elif ink in ("All", "None"):
            cs = _Cs("Separation", "none", frozenset({"Separation"}))
        else:
            cs = _Cs("Separation", "spot", frozenset({"Separation"}), (ink,))
    elif fam == "DeviceN":
        inks = [_name(x) for x in obj[1]] if len(obj) > 1 and isinstance(obj[1], Array) else []
        spots = tuple(i for i in inks if i not in PROCESS_INKS and i not in ("None", "All"))
        fams = {"DeviceN"}
        if len(obj) > 4 and _name(_get(obj[4], "/Subtype", "")) == "NChannel":
            fams.add("NChannel")
        cs = _Cs("DeviceN", "spot" if spots else "cmyk", frozenset(fams), spots)
    elif fam == "Pattern":
        cs = PATTERN
    elif fam in ("DeviceGray", "DeviceRGB", "DeviceCMYK", "G", "RGB", "CMYK"):
        cs = _resolve_cs(Name("/" + fam), resources, cache, depth + 1)
    else:
        cs = UNKNOWN
    if key:
        cache[key] = cs
    return cs


# ---- content stream scanner (checks) ----------------------------------------------------------


def _is_white_value(cs: _Cs, vals: tuple) -> bool:
    """True when ``vals`` in ``cs`` paints paper white (no ink)."""
    if not vals:
        return False
    try:
        v = [float(x) for x in vals]
    except (TypeError, ValueError):
        return False
    if cs.model == "gray":
        return v[0] >= 0.999
    if cs.model == "rgb":
        return len(v) >= 3 and all(x >= 0.999 for x in v[:3])
    if cs.model in ("cmyk", "spot"):
        return all(x <= 0.001 for x in v)
    return False


def colorspace_category(family: str, model: str, calibrated: bool) -> str:
    """Output Preview's object filter categories."""
    if model == "spot":
        return "Spot"
    if model == "lab":
        return "Lab"
    if calibrated:
        return "ICC"
    return {"rgb": "DeviceRGB", "cmyk": "DeviceCMYK", "gray": "DeviceGray"}.get(model, family or "Other")


@dataclass
class _GState:
    ctm: tuple[float, ...] = _IDENT
    lw: float = 1.0
    fill: _Cs = GRAY
    stroke: _Cs = GRAY
    tr: int = 0
    fill_vals: tuple = (0.0,)
    stroke_vals: tuple = (0.0,)
    op_fill: bool = False
    op_stroke: bool = False
    alpha: bool = False
    # text state (for text bounding boxes)
    font: Any = None
    fs: float = 0.0
    tc: float = 0.0
    tw: float = 0.0
    tz: float = 1.0
    tl: float = 0.0
    ts: float = 0.0


@dataclass
class _PageScan:
    """Facts about one page collected from its content streams."""

    paints: Counter = field(default_factory=Counter)  # model -> painting operations
    families: Counter = field(default_factory=Counter)  # colour space family -> painting operations
    spots: Counter = field(default_factory=Counter)  # spot ink -> painting operations
    rgb: list[tuple[str, bool, Any]] = field(default_factory=list)  # (what, calibrated, pdf bbox)
    cmyk: list[tuple[str, Any]] = field(default_factory=list)
    strokes: list[tuple[float, Any]] = field(default_factory=list)  # thin strokes: (width pt, pdf bbox)
    annot_strokes: list[tuple[float, Any, str]] = field(default_factory=list)  # (width, bbox, annotation type)
    overprint: list[str] = field(default_factory=list)
    transparency: list[str] = field(default_factory=list)
    images: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    #: every painting operation: (what, family, model, calibrated, spots, pdf bbox)
    objects: list[tuple] = field(default_factory=list)
    #: text runs: {"cs", "model", "family", "vals", "size", "bbox", "overprint", "tr", "font", "spots"}
    texts: list[dict[str, Any]] = field(default_factory=list)
    white_overprint: list[tuple[str, Any]] = field(default_factory=list)  # (what, pdf bbox)
    transparency_boxes: list[tuple[str, Any]] = field(default_factory=list)  # (reason, pdf bbox)
    form_groups: list[tuple[str, Any, bool]] = field(default_factory=list)  # (form name, pdf bbox, knockout)


THIN_STROKE_LIMIT = 2.0  # strokes thinner than this are remembered for the hairline check
_FILL_OPS = {"f", "F", "f*", "B", "B*", "b", "b*"}
_STROKE_OPS = {"S", "s", "B", "B*", "b", "b*"}
_PAINT_OPS = _FILL_OPS | _STROKE_OPS | {"n"}
_TEXT_SHOW = {"Tj", "TJ", "'", '"'}


class _Scanner:
    """Walks content streams of a pikepdf document and records colour/transparency/stroke facts."""

    def __init__(self) -> None:
        self.cs_cache: dict = {}
        self.form_cache: dict = {}  # parsed form XObject streams, shared across pages
        self.max_records = 5000
        self.form_walks = 0
        self.max_form_walks = 20000
        self.font_cache: dict = {}

    def scan_page(self, page: pikepdf.Page) -> _PageScan:
        ps = _PageScan()
        self.form_walks = 0
        self.patterns_seen: set = set()
        res = _inherited(page.obj, "/Resources")
        if _name(_get(_get(page.obj, "/Group"), "/S", "")) == "Transparency":
            ps.transparency.append("page has a transparency group")
        try:
            instrs = pikepdf.parse_content_stream(page)
        except Exception as e:  # noqa: BLE001
            ps.errors.append(f"content stream could not be parsed: {e}")
            return ps
        self._walk(instrs, res, _GState(), ps, set(), 0)
        self._scan_annotations(page, res, ps)
        return ps

    def _scan_annotations(self, page: pikepdf.Page, res: Any, ps: _PageScan) -> None:
        """Thin strokes in annotation appearance streams (they print like page content)."""
        for annot in _get(page.obj, "/Annots", []):
            sub = _name(_get(annot, "/Subtype", "")) or "annotation"
            for ap in _appearance_streams(annot):
                try:
                    instrs = list(pikepdf.parse_content_stream(ap))
                except Exception as e:  # noqa: BLE001
                    ps.errors.append(f"{sub} appearance could not be parsed: {e}")
                    continue
                tmp = _PageScan()
                self._walk(instrs, _get(ap, "/Resources", res), _GState(ctm=_appearance_ctm(annot, ap)), tmp,
                           {_key(ap)}, 1)
                room = self.max_records - len(ps.annot_strokes)
                ps.annot_strokes.extend((w, b, sub) for w, b in tmp.strokes[:max(room, 0)])

    # -- recording --
    def _paint(self, ps: _PageScan, cs: _Cs, what: str, bbox: Any, vals: tuple | None = None,
               overprint: bool = False) -> None:
        if len(ps.objects) < self.max_records * 2:
            ps.objects.append((what, cs.family, cs.model, cs.calibrated, cs.spots, bbox))
        if overprint and vals is not None and _is_white_value(cs, vals) and len(ps.white_overprint) < self.max_records:
            ps.white_overprint.append((what, bbox))
        ps.paints[cs.model] += 1
        for fam in cs.families:
            ps.families[fam] += 1
        for s in cs.spots:
            ps.spots[s] += 1
        if cs.model == "rgb" and len(ps.rgb) < self.max_records:
            ps.rgb.append((f"{what} ({cs.family})", cs.calibrated, bbox))
        elif cs.model == "cmyk" and len(ps.cmyk) < self.max_records:
            ps.cmyk.append((f"{what} ({cs.family})", bbox))

    def _extgstate(self, gs_dict: Any, name: str, st: _GState, ps: _PageScan) -> None:
        if not _is_dict(gs_dict):
            return
        lw = _get(gs_dict, "/LW")
        if lw is not None:
            st.lw = _f(lw, st.lw)
        big, small = _get(gs_dict, "/OP"), _get(gs_dict, "/op")
        if isinstance(big, bool):
            st.op_stroke = big
            if not isinstance(small, bool):
                st.op_fill = big
        if isinstance(small, bool):
            st.op_fill = small
        if _get(gs_dict, "/OP") is True or _get(gs_dict, "/op") is True:
            ps.overprint.append(f"ExtGState {name} turns overprint on (OPM {int(_f(_get(gs_dict, '/OPM'), 0))})")
        ca, CA = _get(gs_dict, "/ca"), _get(gs_dict, "/CA")
        if ca is not None:
            st.alpha = _f(ca, 1) < 1
        if ca is not None and _f(ca, 1) < 1:
            ps.transparency.append(f"ExtGState {name}: fill opacity {_f(ca):.2f}")
        if CA is not None and _f(CA, 1) < 1:
            ps.transparency.append(f"ExtGState {name}: stroke opacity {_f(CA):.2f}")
        bm = _get(gs_dict, "/BM")
        if bm is not None:
            modes = [_name(m) for m in bm] if isinstance(bm, Array) else [_name(bm)]
            if modes and modes[0] not in ("Normal", "Compatible"):
                ps.transparency.append(f"ExtGState {name}: blend mode {modes[0]}")
        sm = _get(gs_dict, "/SMask")
        if sm is not None and not (isinstance(sm, Name) and str(sm) == "/None"):
            ps.transparency.append(f"ExtGState {name}: soft mask")

    def _image(self, xobj: Any, name: str, st: _GState, res: Any, ps: _PageScan, inline: bool = False) -> None:
        mask = _get(xobj, "/ImageMask") is True
        cs = st.fill if mask else _resolve_cs(_get(xobj, "/ColorSpace"), res, self.cs_cache)
        filt = _get(xobj, "/Filter")
        filters = [_name(f) for f in filt] if isinstance(filt, Array) else ([_name(filt)] if filt is not None else [])
        corners = [_apply(st.ctm, x, y) for x, y in ((0, 0), (1, 0), (0, 1), (1, 1))]
        xs, ys = [c[0] for c in corners], [c[1] for c in corners]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        if not _get(xobj, "/ColorSpace") and "JPXDecode" in filters:
            cs = _Cs("JPX", "none", frozenset({"JPX embedded"}))
        self._paint(ps, cs, "inline image" if inline else f"image {name}", bbox)
        if _get(xobj, "/SMask") is not None:
            ps.transparency.append(f"image {name} has a soft mask (alpha channel)")
            ps.transparency_boxes.append((f"image {name} has a soft mask", bbox))
        if _get(xobj, "/SMaskInData") not in (None, 0):
            ps.transparency.append(f"image {name} carries alpha in its JPEG 2000 data")
        ps.images.append({
            "name": name, "inline": inline, "filters": filters, "bbox": bbox, "cs_obj": _get(xobj, "/ColorSpace"),
            "interpolate": _get(xobj, "/Interpolate") is True, "alt": _get(xobj, "/Alternates") is not None,
            "model": cs.model, "calibrated": cs.calibrated,
            "width": int(_f(_get(xobj, "/Width"), 0)), "height": int(_f(_get(xobj, "/Height"), 0)),
            "bpc": int(_f(_get(xobj, "/BitsPerComponent"), 1 if mask else 8)), "cs": cs.family, "mask": mask,
        })

    # -- the walk --
    def _walk(self, instrs: list, res: Any, st: _GState, ps: _PageScan, visiting: set, depth: int) -> None:
        stack: list[_GState] = []
        path: list[tuple[float, float]] = []
        st = replace(st)
        tm = tlm = _IDENT
        for ins in instrs:
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                try:
                    self._image(ins.iimage.obj, "inline", st, res, ps, inline=True)
                except Exception:  # noqa: BLE001
                    pass
                continue
            op = str(ins.operator)
            a = ins.operands
            if op == "q":
                stack.append(replace(st))
            elif op == "Q":
                if stack:
                    st = stack.pop()
            elif op == "cm" and len(a) == 6:
                st.ctm = _mul(tuple(_f(v) for v in a), st.ctm)
            elif op == "w" and a:
                st.lw = _f(a[0], st.lw)
            elif op == "gs" and a:
                self._extgstate(_get(_get(res, "/ExtGState"), str(a[0])), _name(a[0]), st, ps)
            elif op in ("m", "l") and len(a) >= 2:
                path.append(_apply(st.ctm, _f(a[0]), _f(a[1])))
            elif op in ("c", "v", "y") and len(a) >= 4:
                for i in range(0, len(a) - 1, 2):
                    path.append(_apply(st.ctm, _f(a[i]), _f(a[i + 1])))
            elif op == "re" and len(a) == 4:
                x, y, w, h = (_f(v) for v in a)
                path.extend(_apply(st.ctm, px, py) for px, py in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)))
            elif op in _PAINT_OPS:
                bbox = None
                if path:
                    xs, ys = [p[0] for p in path], [p[1] for p in path]
                    bbox = (min(xs), min(ys), max(xs), max(ys))
                if op in _FILL_OPS:
                    self._paint(ps, st.fill, "fill", bbox, st.fill_vals, st.op_fill)
                if op in _STROKE_OPS:
                    self._paint(ps, st.stroke, "stroke", bbox, st.stroke_vals, st.op_stroke)
                    width = st.lw * _scale(st.ctm)
                    if width < THIN_STROKE_LIMIT and len(ps.strokes) < self.max_records * 4:
                        ps.strokes.append((width, bbox))
                if st.alpha and op in _FILL_OPS and len(ps.transparency_boxes) < self.max_records:
                    ps.transparency_boxes.append(("transparent fill", bbox))
                path = []
            elif op in ("g", "rg", "k", "G", "RG", "K"):
                cs = {"g": GRAY, "rg": RGB, "k": CMYK}[op.lower()]
                vals = tuple(_f(v) for v in a)
                if op.islower():
                    st.fill, st.fill_vals = cs, vals
                else:
                    st.stroke, st.stroke_vals = cs, vals
            elif op in ("cs", "CS") and a:
                cs = _resolve_cs(a[0], res, self.cs_cache)
                initial = (0.0, 0.0, 0.0, 1.0) if cs.model == "cmyk" else ((1.0,) if cs.model == "spot" else (0.0,))
                if op == "cs":
                    st.fill, st.fill_vals = cs, initial
                else:
                    st.stroke, st.stroke_vals = cs, initial
            elif op in ("sc", "SC", "scn", "SCN") and a and not isinstance(a[-1], Name):
                vals = tuple(_f(v) for v in a)
                if op.islower():
                    st.fill_vals = vals
                else:
                    st.stroke_vals = vals
            elif op in ("scn", "SCN") and a and isinstance(a[-1], Name):
                pat = _get(_get(res, "/Pattern"), str(a[-1]))
                cs = self._pattern(pat, res, st, ps, visiting, depth)
                if op == "scn":
                    st.fill = cs
                else:
                    st.stroke = cs
            elif op == "Tr" and a:
                st.tr = int(_f(a[0], 0))
            elif op == "BT":
                tm = tlm = _IDENT
            elif op == "Tf" and len(a) >= 2:
                st.font = _get(_get(res, "/Font"), str(a[0]))
                st.fs = _f(a[1])
            elif op in ("Tc", "Tw", "TL", "Ts") and a:
                setattr(st, op.lower(), _f(a[0]))
            elif op == "Tz" and a:
                st.tz = _f(a[0], 100) / 100.0
            elif op in ("Td", "TD") and len(a) >= 2:
                if op == "TD":
                    st.tl = -_f(a[1])
                tlm = _mul((1, 0, 0, 1, _f(a[0]), _f(a[1])), tlm)
                tm = tlm
            elif op == "Tm" and len(a) == 6:
                tlm = tm = tuple(_f(v) for v in a)
            elif op == "T*":
                tlm = _mul((1, 0, 0, 1, 0, -st.tl), tlm)
                tm = tlm
            elif op in _TEXT_SHOW:
                if op in ("'", '"'):
                    if op == '"' and len(a) >= 3:
                        st.tw, st.tc = _f(a[0]), _f(a[1])
                    tlm = _mul((1, 0, 0, 1, 0, -st.tl), tlm)
                    tm = tlm
                bbox, tm, size = self._text_box(op, a, st, tm)
                if st.tr in (0, 2, 4, 6):
                    self._paint(ps, st.fill, "text", bbox, st.fill_vals, st.op_fill)
                if st.tr in (1, 2, 5, 6):
                    self._paint(ps, st.stroke, "text outline", bbox, st.stroke_vals, st.op_stroke)
                if st.tr != 7 and len(ps.texts) < self.max_records:
                    stroke_only = st.tr in (1, 5)
                    cs, vals = (st.stroke, st.stroke_vals) if stroke_only else (st.fill, st.fill_vals)
                    ps.texts.append({"cs": cs.family, "model": cs.model, "calibrated": cs.calibrated,
                                     "spots": cs.spots, "vals": vals, "size": size, "bbox": bbox,
                                     "overprint": st.op_stroke if stroke_only else st.op_fill, "tr": st.tr,
                                     "font": _name(_get(st.font, "/BaseFont", "")) if st.font is not None else ""})
            elif op == "sh" and a:
                sh = _get(_get(res, "/Shading"), str(a[0]))
                self._paint(ps, _resolve_cs(_get(sh, "/ColorSpace"), res, self.cs_cache), "shading", None)
            elif op == "Do" and a:
                self._do(_get(_get(res, "/XObject"), str(a[0])), _name(a[0]), res, st, ps, visiting, depth)

    def _text_box(self, op: str, a: list, st: _GState, tm: tuple) -> tuple[Any, tuple, float]:
        """(pdf bbox, new text matrix, effective size in pt) of one text-showing operator."""
        from ..flattener import _FontInfo

        key = _key(st.font) if st.font is not None else None
        fi = self.font_cache.get(key) if key else None
        if fi is None:
            fi = _FontInfo(st.font)
            if key:
                self.font_cache[key] = fi
        fs = st.fs
        items = list(a[0]) if op == "TJ" and a and isinstance(a[0], Array) else ([a[-1]] if a else [])
        x = 0.0
        for it in items:
            if isinstance(it, pikepdf.String):
                for code in fi.codes(bytes(it)):
                    adv = fi.width(code) * fs + st.tc + (st.tw if not fi.two_byte and code == 32 else 0.0)
                    x += adv * st.tz
            else:
                x -= _f(it) / 1000.0 * fs * st.tz
        trm = _mul(tm, st.ctm)
        h = abs(fs) or 1.0
        pts = [_apply(trm, px, py) for px, py in ((min(0.0, x), st.ts - 0.25 * h), (max(0.0, x), st.ts - 0.25 * h),
                                                   (min(0.0, x), st.ts + 0.95 * h), (max(0.0, x), st.ts + 0.95 * h))]
        bbox = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
        size = abs(fs) * math.sqrt(abs(trm[0] * trm[3] - trm[1] * trm[2])) if fs else 0.0
        return bbox, _mul((1, 0, 0, 1, x, 0), tm), size

    def _pattern(self, pat: Any, res: Any, st: _GState, ps: _PageScan, visiting: set, depth: int) -> _Cs:
        if not _is_dict(pat):
            return PATTERN
        if int(_f(_get(pat, "/PatternType"), 1)) == 2:
            sh = _get(pat, "/Shading")
            gs = _get(pat, "/ExtGState")
            if gs is not None:
                self._extgstate(gs, "(pattern)", replace(st), ps)
            return _resolve_cs(_get(sh, "/ColorSpace"), res, self.cs_cache)
        key = _key(pat)
        if isinstance(pat, pikepdf.Stream) and depth < 12 and key not in visiting and key not in self.patterns_seen:
            self.patterns_seen.add(key)  # a tiling pattern is reported once per page, however often it is used
            visiting.add(key)
            try:
                instrs = pikepdf.parse_content_stream(pat)
                pst = _GState(ctm=_matrix(_get(pat, "/Matrix", _IDENT)))
                self._walk(instrs, _get(pat, "/Resources", res), pst, ps, visiting, depth + 1)
            except Exception as e:  # noqa: BLE001
                ps.errors.append(f"pattern could not be parsed: {e}")
            finally:
                visiting.discard(key)
        return PATTERN

    def _do(self, xobj: Any, name: str, res: Any, st: _GState, ps: _PageScan, visiting: set, depth: int) -> None:
        if not isinstance(xobj, pikepdf.Stream):
            return
        sub = _name(_get(xobj, "/Subtype", ""))
        if sub == "Image":
            self._image(xobj, name, st, res, ps)
            return
        if sub != "Form" or depth >= 12:
            return
        key = _key(xobj)
        if key in visiting or self.form_walks > self.max_form_walks:
            return  # a form drawing itself, or a page drawing thousands of forms
        self.form_walks += 1
        if _name(_get(_get(xobj, "/Group"), "/S", "")) == "Transparency":
            ps.transparency.append(f"form {name} is a transparency group")
            fb = _box(_get(xobj, "/BBox"))
            fm = _mul(_matrix(_get(xobj, "/Matrix", _IDENT)), st.ctm)
            gbox = None
            if fb is not None:
                pts = [_apply(fm, x, y) for x, y in ((fb[0], fb[1]), (fb[2], fb[1]), (fb[0], fb[3]), (fb[2], fb[3]))]
                gbox = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
            ps.form_groups.append((name, gbox, _get(_get(xobj, "/Group"), "/K") is True))
        instrs = self.form_cache.get(key) if key else None
        if instrs is None:
            try:
                instrs = list(pikepdf.parse_content_stream(xobj))
            except Exception as e:  # noqa: BLE001
                ps.errors.append(f"form {name} could not be parsed: {e}")
                return
            if key:
                self.form_cache[key] = instrs
        fst = replace(st, ctm=_mul(_matrix(_get(xobj, "/Matrix", _IDENT)), st.ctm))
        visiting.add(key)
        try:
            self._walk(instrs, _get(xobj, "/Resources", res), fst, ps, visiting, depth + 1)
        finally:
            visiting.discard(key)


# ---- check context ------------------------------------------------------------------------------


class _Ctx:
    """Everything a check may look at, opened once per run; expensive facts are cached."""

    def __init__(self, path: Path, name: str, password: str | None, pages: str | None) -> None:
        self.path, self.name = path, name
        self.doc = pymupdf.open(path)
        if self.doc.needs_pass and (not password or not self.doc.authenticate(password)):
            self.doc.close()
            raise HTTPException(status_code=401, detail="PDF is password protected")
        try:
            self.pdf = pikepdf.open(path, password=password or "")
        except pikepdf.PasswordError as e:
            self.doc.close()
            raise HTTPException(status_code=401, detail="PDF is password protected") from e
        except pikepdf.PdfError as e:
            self.doc.close()
            raise HTTPException(status_code=400, detail=f"Could not read PDF: {e}") from e
        self.idx = _pages(pages, self.doc.page_count)
        self._scans: dict[int, _PageScan] = {}
        self._scanner = _Scanner()
        self._fonts: list[dict[str, Any]] | None = None
        self._traces: dict[int, list[dict]] = {}

    def close(self) -> None:
        self.doc.close()
        self.pdf.close()

    def scan(self, i: int) -> _PageScan:
        if i not in self._scans:
            self._scans[i] = self._scanner.scan_page(self.pdf.pages[i])
        return self._scans[i]

    def tm(self, i: int) -> pymupdf.Matrix:
        return self.doc[i].transformation_matrix

    def trace(self, i: int) -> list[dict]:
        if i not in self._traces:
            try:
                self._traces[i] = self.doc[i].get_texttrace()
            except Exception:  # noqa: BLE001
                self._traces[i] = []
        return self._traces[i]

    def fonts(self) -> list[dict[str, Any]]:
        """Unique fonts used on the selected pages: xref, name, type, ext, pages."""
        if self._fonts is None:
            by_key: dict[Any, dict[str, Any]] = {}
            for i in self.idx:
                try:
                    entries = self.doc[i].get_fonts(full=True)
                except Exception:  # noqa: BLE001
                    continue
                for xref, ext, ftype, basefont, *_rest in entries:
                    k = xref or (basefont, ftype)
                    f = by_key.setdefault(k, {"xref": xref, "name": basefont or "(unnamed)", "type": ftype,
                                              "ext": ext, "pages": set()})
                    f["pages"].add(i)
            self._fonts = list(by_key.values())
        return self._fonts


# ---- check catalogue ----------------------------------------------------------------------------

Severity = Literal["error", "warning", "info"]


@dataclass
class _Param:
    kind: str  # number | int | bool | str | list
    default: Any
    label: str
    min: float | None = None
    max: float | None = None
    choices: tuple[str, ...] | None = None


@dataclass
class _Finding:
    hits: list[dict[str, Any]]
    fail: str
    ok: str
    count: int | None = None


@dataclass
class _Check:
    id: str
    label: str
    description: str
    group: str
    severity: Severity
    fn: Callable[[_Ctx, dict[str, Any]], _Finding]
    params: dict[str, _Param] = field(default_factory=dict)
    page_level: bool = True


CHECKS: dict[str, _Check] = {}


def _check(cid: str, label: str, description: str, group: str, severity: Severity,
           params: dict[str, _Param] | None = None, page_level: bool = True):
    def deco(fn: Callable[[_Ctx, dict[str, Any]], _Finding]):
        CHECKS[cid] = _Check(cid, label, description, group, severity, fn, params or {}, page_level)
        return fn

    return deco


def _hit(page: int | None, detail: str, rect: list[float] | None = None) -> dict[str, Any]:
    h: dict[str, Any] = {"page": None if page is None else page + 1, "detail": detail}
    if rect is not None:
        h["rect"] = rect
        h["bbox"] = rect  # [x0, y0, x1, y1] in the displayed page's coordinates (pt, top-left origin)
    return h


# -- fonts --


@_check("fonts_not_embedded", "Fonts not embedded", "Fonts the printer or viewer has to substitute.", "fonts", "error")
def _c_fonts_not_embedded(ctx: _Ctx, p: dict) -> _Finding:
    hits = [
        _hit(min(f["pages"]), f"{f['name']} ({f['type']}) is not embedded; used on pages {_page_list(f['pages'])}")
        for f in ctx.fonts() if f["ext"] in ("n/a", "", None) and f["type"] != "Type3"
    ]
    return _Finding(hits, f"{len(hits)} font(s) are not embedded", "All fonts are embedded")


@_check("fonts_not_subset", "Fonts not subset", "Embedded fonts carried in full instead of as subsets.", "fonts",
        "info")
def _c_fonts_not_subset(ctx: _Ctx, p: dict) -> _Finding:
    hits = [
        _hit(min(f["pages"]), f"{f['name']} ({f['type']}) is embedded in full")
        for f in ctx.fonts()
        if f["ext"] not in ("n/a", "", None) and f["type"] != "Type3" and not _SUBSET.match(f["name"] or "")
    ]
    return _Finding(hits, f"{len(hits)} embedded font(s) are not subset", "All embedded fonts are subsets")


@_check("type3_fonts", "Type 3 fonts", "Fonts drawn with PDF operators; they often print poorly.", "fonts", "warning")
def _c_type3(ctx: _Ctx, p: dict) -> _Finding:
    hits = [_hit(min(f["pages"]), f"{f['name']} is a Type 3 font; pages {_page_list(f['pages'])}")
            for f in ctx.fonts() if f["type"] == "Type3"]
    return _Finding(hits, f"{len(hits)} Type 3 font(s) used", "No Type 3 fonts")


# -- text --


@_check("small_text", "Text too small", "Text set below a minimum point size (after scaling).", "text", "warning",
        {"min_size_pt": _Param("number", 6.0, "Minimum text size (pt)", 0.5, 72)})
def _c_small_text(ctx: _Ctx, p: dict) -> _Finding:
    hits: list[dict] = []
    smallest = None
    for i in ctx.idx:
        for s in ctx.trace(i):
            size = _f(s.get("size"), 0)
            if s.get("type") == 3 or size <= 0 or size >= p["min_size_pt"]:
                continue
            text = "".join(chr(c[0]) for c in s.get("chars", ()) if c[0] >= 32)[:40].strip()
            if not text:
                continue
            smallest = size if smallest is None else min(smallest, size)
            hits.append(_hit(i, f"'{text}' at {size:.2f} pt", _rect_out(s.get("bbox"))))
    msg = f"{len(hits)} text run(s) smaller than {p['min_size_pt']:g} pt"
    if smallest is not None:
        msg += f" (smallest {smallest:.2f} pt)"
    return _Finding(hits, msg, f"No text smaller than {p['min_size_pt']:g} pt")


def _is_white(cs: int, color: Any) -> bool:
    try:
        vals = [float(c) for c in color]
    except (TypeError, ValueError):
        return False
    if not vals:
        return False
    if cs == 4 or len(vals) == 4:
        return all(v <= 0.01 for v in vals)
    return all(v >= 0.99 for v in vals)


@_check("invisible_text", "White or invisible text",
        "Text in render mode 3 (invisible), fully transparent, or white text on a white background.", "text", "info",
        {"include_render_mode_3": _Param("bool", True, "Report render mode 3 (e.g. OCR layers)")})
def _c_invisible_text(ctx: _Ctx, p: dict) -> _Finding:
    hits: list[dict] = []
    for i in ctx.idx:
        page = ctx.doc[i]
        checked = 0
        for s in ctx.trace(i):
            text = "".join(chr(c[0]) for c in s.get("chars", ()) if c[0] >= 32)[:40].strip()
            if not text:
                continue
            bbox = s.get("bbox")
            if s.get("type") == 3:
                if p["include_render_mode_3"]:
                    hits.append(_hit(i, f"'{text}' is invisible (render mode 3)", _rect_out(bbox)))
            elif _f(s.get("opacity"), 1) <= 0.0:
                hits.append(_hit(i, f"'{text}' is fully transparent", _rect_out(bbox)))
            elif s.get("type") in (0, 2) and _is_white(s.get("colorspace", 3), s.get("color")) and checked < 500:
                checked += 1
                try:
                    clip = pymupdf.Rect(bbox) & page.rect
                    if clip.is_empty:
                        continue
                    pix = page.get_pixmap(clip=clip, dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
                    if min(pix.samples, default=255) >= 250:
                        hits.append(_hit(i, f"'{text}' is white on a white background", _rect_out(bbox)))
                except Exception:  # noqa: BLE001
                    continue
    return _Finding(hits, f"{len(hits)} invisible or white-on-white text run(s)", "No invisible text")


# -- images --


def _placed_images(ctx: _Ctx, i: int) -> list[dict[str, Any]]:
    try:
        infos = ctx.doc[i].get_image_info(xrefs=True)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for info in infos:
        a, b, c, d, _e, _f2 = info.get("transform") or (0, 0, 0, 0, 0, 0)
        sx, sy = math.hypot(a, b), math.hypot(c, d)
        w, h = info.get("width") or 0, info.get("height") or 0
        if sx < 0.5 or sy < 0.5 or not w or not h:
            continue
        ppi = min(w * 72.0 / sx, h * 72.0 / sy)
        bitmap = (info.get("bpc") or 8) == 1
        out.append({"ppi": ppi, "bitmap": bitmap, "w": w, "h": h, "bbox": info.get("bbox"),
                    "cs": info.get("cs-name") or "", "xref": info.get("xref") or 0})
    return out


def _img_label(im: dict) -> str:
    kind = "1-bit" if im["bitmap"] else (im["cs"].split("(")[0] or "image")
    return f"{im['w']}x{im['h']} px {kind} image at {im['ppi']:.0f} ppi"


@_check("image_low_res", "Image resolution too low", "Images whose effective resolution on the page is too low.",
        "images", "warning",
        {"min_ppi": _Param("number", 150.0, "Minimum ppi (colour and grey)", 1, 4800),
         "min_ppi_bitmap": _Param("number", 550.0, "Minimum ppi (1-bit bitmap)", 1, 9600)})
def _c_image_low(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for i in ctx.idx:
        for im in _placed_images(ctx, i):
            limit = p["min_ppi_bitmap"] if im["bitmap"] else p["min_ppi"]
            if im["ppi"] < limit - 0.5:
                hits.append(_hit(i, f"{_img_label(im)} (minimum {limit:g})", _rect_out(im["bbox"])))
    return _Finding(hits, f"{len(hits)} image(s) below the minimum resolution",
                    f"All images reach {p['min_ppi']:g} ppi ({p['min_ppi_bitmap']:g} ppi for bitmaps)")


@_check("image_high_res", "Image resolution too high", "Over-resolved images that only add file size.",
        "images", "info",
        {"max_ppi": _Param("number", 450.0, "Maximum ppi (colour and grey)", 1, 9600),
         "max_ppi_bitmap": _Param("number", 2400.0, "Maximum ppi (1-bit bitmap)", 1, 19200)})
def _c_image_high(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for i in ctx.idx:
        for im in _placed_images(ctx, i):
            limit = p["max_ppi_bitmap"] if im["bitmap"] else p["max_ppi"]
            if im["ppi"] > limit + 0.5:
                hits.append(_hit(i, f"{_img_label(im)} (maximum {limit:g})", _rect_out(im["bbox"])))
    return _Finding(hits, f"{len(hits)} image(s) above the maximum resolution", "No over-resolved images")


@_check("image_compression", "Image compression", "Images compressed with filters a workflow may not accept.",
        "images", "warning",
        {"filters": _Param("list", ["JPXDecode", "JBIG2Decode", "LZWDecode"], "Filters to flag",
                           choices=("JPXDecode", "JBIG2Decode", "LZWDecode", "DCTDecode", "CCITTFaxDecode",
                                    "FlateDecode", "RunLengthDecode"))})
def _c_image_compression(ctx: _Ctx, p: dict) -> _Finding:
    flagged = set(p["filters"])
    hits = []
    names = {"JPXDecode": "JPEG 2000", "JBIG2Decode": "JBIG2", "LZWDecode": "LZW"}
    for i in ctx.idx:
        tm = ctx.tm(i)
        for im in ctx.scan(i).images:
            bad = [f for f in im["filters"] if f in flagged]
            if bad:
                what = ", ".join(names.get(f, f) for f in bad)
                hits.append(_hit(i, f"{'Inline image' if im['inline'] else 'Image ' + im['name']} "
                                    f"({im['width']}x{im['height']}) uses {what}", _rect_out(im["bbox"], tm)))
    return _Finding(hits, f"{len(hits)} image(s) use {', '.join(sorted(flagged))}", "No flagged image compression")


# -- colour --


@_check("rgb_used", "RGB colour used", "Objects painted in RGB (a problem for CMYK print workflows).", "color", "error",
        {"allow_icc": _Param("bool", False, "Allow ICC-based / calibrated RGB")})
def _c_rgb(ctx: _Ctx, p: dict) -> _Finding:
    hits, total = [], 0
    for i in ctx.idx:
        tm = ctx.tm(i)
        for what, calibrated, bbox in ctx.scan(i).rgb:
            if p["allow_icc"] and calibrated:
                continue
            total += 1
            hits.append(_hit(i, f"RGB {what}", _rect_out(bbox, tm)))
    return _Finding(hits, f"{total} object(s) painted in RGB", "No RGB objects")


@_check("cmyk_used", "CMYK colour used", "Objects painted in CMYK (colours shift on screen).", "color", "info")
def _c_cmyk(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for i in ctx.idx:
        tm = ctx.tm(i)
        hits.extend(_hit(i, f"CMYK {what}", _rect_out(bbox, tm)) for what, bbox in ctx.scan(i).cmyk)
    return _Finding(hits, f"{len(hits)} object(s) painted in CMYK", "No CMYK objects")


@_check("colorspaces", "Special colour spaces", "Lists Lab, ICC-based, Indexed, Separation and DeviceN usage.",
        "color", "info",
        {"families": _Param("list", ["Lab", "ICCBased", "Indexed", "Separation", "DeviceN"], "Families to list",
                            choices=("Lab", "ICCBased", "Indexed", "Separation", "DeviceN", "CalRGB", "CalGray",
                                     "DeviceRGB", "DeviceCMYK", "DeviceGray"))})
def _c_colorspaces(ctx: _Ctx, p: dict) -> _Finding:
    wanted = set(p["families"])
    hits = []
    for i in ctx.idx:
        sc = ctx.scan(i)
        for fam, n in sorted(sc.families.items()):
            if fam in wanted:
                detail = f"{fam}: {n} painting operation(s)"
                if fam in ("Separation", "DeviceN") and sc.spots:
                    detail += f"; inks {', '.join(sorted(sc.spots))}"
                hits.append(_hit(i, detail))
    return _Finding(hits, f"{', '.join(sorted(wanted))} colour spaces in use on {len({h['page'] for h in hits})} "
                          "page(s)", "None of the listed colour spaces are used")


@_check("spot_colors", "Too many spot colours", "More spot (Separation/DeviceN) inks than the job allows.", "color",
        "warning", {"max_spots": _Param("int", 2, "Maximum spot colours", 0, 64)}, page_level=True)
def _c_spots(ctx: _Ctx, p: dict) -> _Finding:
    where: dict[str, set[int]] = {}
    for i in ctx.idx:
        for s in ctx.scan(i).spots:
            where.setdefault(s, set()).add(i)
    names = sorted(where)
    if len(names) <= p["max_spots"]:
        ok = f"{len(names)} spot colour(s)" + (f": {', '.join(names)}" if names else "") + f" (limit {p['max_spots']})"
        return _Finding([], "", ok)
    hits = [_hit(min(where[n]), f"{n} on pages {_page_list(where[n])}") for n in names]
    return _Finding(hits, f"{len(names)} spot colours used (limit {p['max_spots']}): {', '.join(names)}", "",
                    count=len(names))


@_check("ink_coverage", "Total ink coverage", "Maximum C+M+Y+K per pixel on a CMYK rendering of the page.", "color",
        "warning", {"max_tac": _Param("number", 300.0, "Maximum total area coverage (%)", 100, 400),
                    "dpi": _Param("int", 36, "Rendering resolution (dpi)", 12, 150)})
def _c_ink(ctx: _Ctx, p: dict) -> _Finding:
    import numpy as np

    hits = []
    worst = 0.0
    over_pages, failed = 0, 0
    for i in ctx.idx:
        page = ctx.doc[i]
        dpi = _capped_dpi(page, int(p["dpi"]), MAX_CHECK_PIXELS)
        try:
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csCMYK, alpha=False, annots=False)
        except Exception as e:  # noqa: BLE001
            failed += 1
            hits.append(_hit(i, f"page could not be rendered, so its ink coverage was not checked ({e})"))
            continue
        arr = np.frombuffer(pix.samples_mv, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        tac = arr[:, :, :4].sum(axis=2, dtype=np.uint16) * (100.0 / 255.0)
        mx = float(tac.max()) if tac.size else 0.0
        worst = max(worst, mx)
        if mx > p["max_tac"] + 0.5:
            over_pages += 1
            over = tac > p["max_tac"]
            ys, xs = np.nonzero(over)
            # pixel rect in the rendered (rotated) page, mapped back to unrotated page space like other hits
            zx, zy = page.rect.width / pix.width, page.rect.height / pix.height
            r = pymupdf.Rect(xs.min() * zx, ys.min() * zy, (xs.max() + 1) * zx, (ys.max() + 1) * zy)
            if page.rotation % 360:
                r = r * page.derotation_matrix
            share = 100.0 * over.sum() / over.size
            note = f", checked at {dpi} dpi" if dpi < int(p["dpi"]) else ""
            hits.append(_hit(i, f"max {mx:.0f}% ink (limit {p['max_tac']:g}%), {share:.1f}% of the page over{note}",
                             _rect_out(r)))
    msg = f"Ink coverage above {p['max_tac']:g}% on {over_pages} page(s), max {worst:.0f}%"
    if failed:
        msg = (msg + "; " if over_pages else "") + f"{failed} page(s) could not be checked"
    return _Finding(hits, msg, f"Ink coverage stays within {p['max_tac']:g}% (max {worst:.0f}%)")


@_check("transparency", "Transparency used",
        "Soft masks, constant alpha, blend modes and transparency groups (flattened by older RIPs).",
        "color", "warning", {"include_page_groups": _Param("bool", False, "Count page-level transparency groups")})
def _c_transparency(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for i in ctx.idx:
        for reason in dict.fromkeys(ctx.scan(i).transparency):
            if reason.startswith("page has") and not p["include_page_groups"]:
                continue
            hits.append(_hit(i, reason))
    return _Finding(hits, f"Transparency on {len({h['page'] for h in hits})} page(s)", "No transparency")


@_check("overprint", "Overprint set", "Graphics states that switch overprint on.", "color", "info")
def _c_overprint(ctx: _Ctx, p: dict) -> _Finding:
    hits = [_hit(i, r) for i in ctx.idx for r in dict.fromkeys(ctx.scan(i).overprint)]
    return _Finding(hits, f"Overprint is set on {len({h['page'] for h in hits})} page(s)", "No overprint")


@_check("hairlines", "Hairlines", "Strokes thinner than a minimum width on paper, including 0-width lines.",
        "graphics", "warning", {"min_width_pt": _Param("number", 0.25, "Minimum line width (pt)", 0.01, 2.0)})
def _c_hairlines(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    thinnest = None
    pages = set()
    for i in ctx.idx:
        tm = ctx.tm(i)
        scan = ctx.scan(i)
        strokes = [(w, b, "") for w, b in scan.strokes] + [(w, b, f" in a {s} annotation") for w, b, s in
                                                             scan.annot_strokes]
        for width, bbox, where in strokes:
            if width >= p["min_width_pt"] - 1e-6:
                continue
            thinnest = width if thinnest is None else min(thinnest, width)
            pages.add(i)
            label = "0-width stroke (thinnest the device can draw)" if width == 0 else f"{width:.3f} pt stroke"
            hits.append(_hit(i, label + where, _rect_out(bbox, tm)))
    msg = f"{len(hits)} stroke(s) thinner than {p['min_width_pt']:g} pt on {len(pages)} page(s)"
    if thinnest is not None:
        msg += f" (thinnest {thinnest:.3f} pt)"
    return _Finding(hits, msg, f"No strokes thinner than {p['min_width_pt']:g} pt")


# -- pages and boxes --


def _trim_size(ctx: _Ctx, i: int) -> tuple[float, float]:
    page = ctx.doc[i]
    r = page.trimbox
    w, h = r.width, r.height
    return (h, w) if page.rotation % 180 else (w, h)


@_check("page_size_uniform", "Page size not uniform", "Pages whose size differs from the first page.", "pages",
        "warning", {"tolerance_pt": _Param("number", 1.0, "Tolerance (pt)", 0, 72)})
def _c_uniform(ctx: _Ctx, p: dict) -> _Finding:
    if not ctx.idx:
        return _Finding([], "", "No pages")
    w0, h0 = _trim_size(ctx, ctx.idx[0])
    hits = []
    for i in ctx.idx[1:]:
        w, h = _trim_size(ctx, i)
        if abs(w - w0) > p["tolerance_pt"] or abs(h - h0) > p["tolerance_pt"]:
            hits.append(_hit(i, f"{w:.1f} x {h:.1f} pt differs from page {ctx.idx[0] + 1} ({w0:.1f} x {h0:.1f} pt)"))
    return _Finding(hits, f"{len(hits)} page(s) differ in size", "All pages have the same size")


def _parse_size(s: str) -> tuple[str, float, float]:
    t = s.strip().upper().replace(" ", "")
    if t in PAPER_MM:
        w, h = PAPER_MM[t]
        return s.strip(), w * PT_PER_MM, h * PT_PER_MM
    m = re.fullmatch(r"([\d.]+)[X*]([\d.]+)(MM|PT|IN)?", t)
    if not m:
        raise ValueError(f"Unknown page size '{s}' (use A4, Letter, ... or WxH in mm, e.g. 210x297)")
    unit = {"MM": PT_PER_MM, "PT": 1.0, "IN": 72.0}[m.group(3) or "MM"]
    return s.strip(), float(m.group(1)) * unit, float(m.group(2)) * unit


@_check("page_size_allowed", "Page size not allowed", "Trim (or crop) size not in the list of allowed sizes.",
        "pages", "warning",
        {"sizes": _Param("list", ["A4", "Letter"], "Allowed sizes (names or WxH mm)"),
         "tolerance_mm": _Param("number", 1.0, "Tolerance (mm)", 0, 50)})
def _c_size_allowed(ctx: _Ctx, p: dict) -> _Finding:
    sizes = [_parse_size(s) for s in p["sizes"]]
    tol = p["tolerance_mm"] * PT_PER_MM
    hits = []
    for i in ctx.idx:
        w, h = _trim_size(ctx, i)
        ok = any((abs(w - sw) <= tol and abs(h - sh) <= tol) or (abs(w - sh) <= tol and abs(h - sw) <= tol)
                 for _n, sw, sh in sizes)
        if not ok:
            hits.append(_hit(i, f"{_mm(w)} x {_mm(h)} mm is not one of {', '.join(n for n, _w, _h in sizes)}"))
    return _Finding(hits, f"{len(hits)} page(s) have a size that is not allowed", "All page sizes are allowed")


def _pike_box(page_obj: Any, key: str) -> tuple[float, float, float, float] | None:
    v = _inherited(page_obj, key) if key in ("/MediaBox", "/CropBox") else _get(page_obj, key)
    return _box(v) if v is not None else None


@_check("trim_box_missing", "TrimBox missing", "Pages without a TrimBox (the finished size).", "pages", "error",
        {"trim_inset_mm": _Param("number", 0.0, "Fixup: TrimBox inset from MediaBox (mm)", 0, 100)})
def _c_trim(ctx: _Ctx, p: dict) -> _Finding:
    hits = [_hit(i, "no TrimBox") for i in ctx.idx if _get(ctx.pdf.pages[i].obj, "/TrimBox") is None]
    return _Finding(hits, f"{len(hits)} page(s) have no TrimBox", "Every page has a TrimBox")


@_check("bleed", "Bleed missing or too small", "BleedBox missing, or extending less than N mm beyond the trim.",
        "pages", "error", {"min_bleed_mm": _Param("number", 3.0, "Minimum bleed (mm)", 0, 50)})
def _c_bleed(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    need = p["min_bleed_mm"] * PT_PER_MM - 0.01
    for i in ctx.idx:
        po = ctx.pdf.pages[i].obj
        bleed = _pike_box(po, "/BleedBox")
        if bleed is None:
            hits.append(_hit(i, "no BleedBox"))
            continue
        trim = _pike_box(po, "/TrimBox") or _pike_box(po, "/CropBox") or _pike_box(po, "/MediaBox")
        if trim is None:
            continue
        sides = (trim[0] - bleed[0], trim[1] - bleed[1], bleed[2] - trim[2], bleed[3] - trim[3])
        if min(sides) < need:
            hits.append(_hit(i, f"bleed {_mm(min(sides))} mm (needs {p['min_bleed_mm']:g} mm); "
                                f"left {_mm(sides[0])}, bottom {_mm(sides[1])}, right {_mm(sides[2])}, "
                                f"top {_mm(sides[3])} mm"))
    return _Finding(hits, f"{len(hits)} page(s) lack {p['min_bleed_mm']:g} mm bleed",
                    f"Every page has at least {p['min_bleed_mm']:g} mm bleed")


def _inside(inner: tuple, outer: tuple, tol: float = 0.01) -> bool:
    return (inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol and inner[2] <= outer[2] + tol
            and inner[3] <= outer[3] + tol)


@_check("boxes_not_nested", "Page boxes not nested", "TrimBox must sit inside BleedBox, inside MediaBox.", "pages",
        "error")
def _c_nested(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for i in ctx.idx:
        po = ctx.pdf.pages[i].obj
        media = _pike_box(po, "/MediaBox")
        crop = _pike_box(po, "/CropBox")
        bleed, trim, art = _pike_box(po, "/BleedBox"), _pike_box(po, "/TrimBox"), _pike_box(po, "/ArtBox")
        problems = []
        if media is None:
            problems.append("no MediaBox")
        else:
            for nm, b in (("CropBox", crop), ("BleedBox", bleed), ("TrimBox", trim), ("ArtBox", art)):
                if b is not None and not _inside(b, media):
                    problems.append(f"{nm} extends beyond the MediaBox")
        if trim is not None and bleed is not None and not _inside(trim, bleed):
            problems.append("TrimBox extends beyond the BleedBox")
        if art is not None and bleed is not None and not _inside(art, bleed):
            problems.append("ArtBox extends beyond the BleedBox")
        hits.extend(_hit(i, pr) for pr in problems)
    return _Finding(hits, f"Box nesting problems on {len({h['page'] for h in hits})} page(s)",
                    "Page boxes are correctly nested")


@_check("page_rotation", "Page rotation", "Pages with a /Rotate other than 0.", "pages", "info")
def _c_rotation(ctx: _Ctx, p: dict) -> _Finding:
    hits = [_hit(i, f"rotated {ctx.doc[i].rotation} degrees") for i in ctx.idx if ctx.doc[i].rotation % 360]
    return _Finding(hits, f"{len(hits)} rotated page(s)", "No rotated pages")


@_check("empty_pages", "Empty pages", "Pages with no content, or content that renders completely white.", "pages",
        "warning")
def _c_empty(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for i in ctx.idx:
        page = ctx.doc[i]
        try:
            log = page.get_bboxlog()
        except Exception:  # noqa: BLE001
            log = None
        if log is not None and not log:
            hits.append(_hit(i, "page has no content"))
            continue
        try:
            pix = page.get_pixmap(dpi=_capped_dpi(page, 36, MAX_CHECK_PIXELS), colorspace=pymupdf.csGRAY,
                                  alpha=False, annots=False)
            if pix.samples and min(pix.samples) == 255:
                hits.append(_hit(i, "page content renders blank (white only)"))
        except Exception as e:  # noqa: BLE001
            hits.append(_hit(i, f"page could not be rendered, so it was not checked for blank content ({e})"))
    return _Finding(hits, f"{len(hits)} empty page(s)", "No empty pages")


@_check("page_count_parity", "Page count", "Page count not a multiple of N (e.g. 4 for saddle-stitched booklets).",
        "pages", "info", {"multiple_of": _Param("int", 2, "Page count multiple", 1, 64)}, page_level=False)
def _c_parity(ctx: _Ctx, p: dict) -> _Finding:
    n, m = ctx.doc.page_count, p["multiple_of"]
    if n % m:
        return _Finding([_hit(None, f"{n} pages; {m - n % m} blank page(s) needed to reach a multiple of {m}")],
                        f"{n} pages is not a multiple of {m}", "")
    return _Finding([], "", f"{n} pages is a multiple of {m}")


# -- document --


@_check("encryption", "Encryption", "The file is encrypted (RIPs and archives reject encrypted PDFs).", "document",
        "error", page_level=False)
def _c_encryption(ctx: _Ctx, p: dict) -> _Finding:
    if not ctx.pdf.is_encrypted:
        return _Finding([], "", "Not encrypted")
    enc = ctx.pdf.encryption
    detail = f"encrypted (R{getattr(enc, 'R', '?')}, {getattr(enc, 'bits', '?')}-bit)"
    return _Finding([_hit(None, detail)], "The document is encrypted", "")


def _action_has_js(action: Any, depth: int = 0) -> bool:
    if depth > 16:
        return False
    if isinstance(action, Array):
        return any(_action_has_js(a, depth + 1) for a in action)
    if not _is_dict(action):
        return False
    s = _name(_get(action, "/S", ""))
    if s == "JavaScript" or (s == "Rendition" and _get(action, "/JS") is not None):
        return True
    return _action_has_js(_get(action, "/Next"), depth + 1)


def _aa_has_js(aa: Any) -> list[str]:
    if not _is_dict(aa):
        return []
    return [_name(k) for k in aa.keys() if _action_has_js(aa[k])]


def _name_tree_count(node: Any, depth: int = 0) -> int:
    if not _is_dict(node) or depth > 32:
        return 0
    n = len(_get(node, "/Names", [])) // 2
    for kid in _get(node, "/Kids", []):
        n += _name_tree_count(kid, depth + 1)
    return n


def _iter_outlines(root: Any) -> Iterable[Any]:
    """Every bookmark (outline item) in the /Outlines tree, guarded against cycles."""
    first = _get(_get(root, "/Outlines"), "/First")
    stack, seen = ([first] if first is not None else []), set()
    while stack and len(seen) < 100_000:
        item = stack.pop()
        while _is_dict(item):
            k = _key(item)
            if k is not None:
                if k in seen:
                    break
                seen.add(k)
            yield item
            kid = _get(item, "/First")
            if kid is not None:
                stack.append(kid)
            item = _get(item, "/Next")


def _outline_title(item: Any) -> str:
    try:
        return str(_get(item, "/Title", ""))[:60] or "(untitled)"
    except Exception:  # noqa: BLE001
        return "(untitled)"


def _iter_fields(acro: Any) -> Iterable[Any]:
    stack, seen = list(_get(acro, "/Fields", [])), set()
    while stack:
        f = stack.pop()
        k = _key(f)
        if k in seen or not _is_dict(f):
            continue
        if k:
            seen.add(k)
        yield f
        stack.extend(_get(f, "/Kids", []))


@_check("javascript", "JavaScript", "Document, page, link, bookmark and form-field JavaScript actions.",
        "document", "error", page_level=False)
def _c_js(ctx: _Ctx, p: dict) -> _Finding:
    root = ctx.pdf.Root
    hits = []
    n = _name_tree_count(_get(_get(root, "/Names"), "/JavaScript"))
    if n:
        hits.append(_hit(None, f"{n} document-level script(s)"))
    if _action_has_js(_get(root, "/OpenAction")):
        hits.append(_hit(None, "open action runs JavaScript"))
    for trig in _aa_has_js(_get(root, "/AA")):
        hits.append(_hit(None, f"document action /{trig} runs JavaScript"))
    for i, page in enumerate(ctx.pdf.pages):
        for trig in _aa_has_js(_get(page.obj, "/AA")):
            hits.append(_hit(i, f"page action /{trig} runs JavaScript"))
        for annot in _get(page.obj, "/Annots", []):
            sub = _name(_get(annot, "/Subtype", ""))
            if _action_has_js(_get(annot, "/A")):
                hits.append(_hit(i, f"{sub} annotation action runs JavaScript"))
            for trig in _aa_has_js(_get(annot, "/AA")):
                hits.append(_hit(i, f"{sub} annotation /{trig} runs JavaScript"))
    for f in _iter_fields(_get(root, "/AcroForm")):
        if _get(f, "/Subtype") is None:  # pure field node (widgets were covered above)
            for trig in _aa_has_js(_get(f, "/AA")):
                hits.append(_hit(None, f"field '{_field_name(f)}' /{trig} runs JavaScript"))
    for item in _iter_outlines(root):
        if _action_has_js(_get(item, "/A")):
            hits.append(_hit(None, f"bookmark '{_outline_title(item)}' runs JavaScript"))
    return _Finding(hits, f"{len(hits)} JavaScript action(s)", "No JavaScript")


def _field_name(f: Any) -> str:
    parts, node, hops = [], f, 0
    while _is_dict(node) and hops < 32:
        t = _get(node, "/T")
        if t is not None:
            parts.append(str(t))
        node, hops = _get(node, "/Parent"), hops + 1
    return ".".join(reversed(parts)) or "(unnamed)"


@_check("annotations", "Annotations and form fields",
        "Comments, markup and form fields, split into printable and non-printable.", "document", "warning",
        {"include_links": _Param("bool", False, "Include link annotations"),
         "printable_only": _Param("bool", False, "Only report printable ones")})
def _c_annots(ctx: _Ctx, p: dict) -> _Finding:
    hits, printable, hidden = [], 0, 0
    for i in ctx.idx:
        for annot in _get(ctx.pdf.pages[i].obj, "/Annots", []):
            sub = _name(_get(annot, "/Subtype", ""))
            if sub == "Popup" or (sub == "Link" and not p["include_links"]):
                continue
            flags = int(_f(_get(annot, "/F"), 0))
            prints = bool(flags & 4) and not flags & 2
            if p["printable_only"] and not prints:
                continue
            printable += prints
            hidden += not prints
            label = f"form field '{_field_name(annot)}'" if sub == "Widget" else f"{sub} annotation"
            rect = _box(_get(annot, "/Rect")) if _get(annot, "/Rect") is not None else None
            hits.append(_hit(i, f"{label} ({'printable' if prints else 'not printable'})",
                             _rect_out(rect, ctx.tm(i))))
    return _Finding(hits, f"{len(hits)} annotation(s)/field(s): {printable} printable, {hidden} not printable",
                    "No annotations or form fields")


def _ocg_off(pdf: pikepdf.Pdf) -> tuple[dict[tuple, Any], set[tuple]]:
    """All OCGs (objgen -> object) and the objgens that are OFF in the default configuration."""
    ocp = _get(pdf.Root, "/OCProperties")
    ocgs = {_key(o): o for o in _get(ocp, "/OCGs", []) if _key(o)}
    d = _get(ocp, "/D")
    on = {_key(o) for o in _get(d, "/ON", [])}
    off = {_key(o) for o in _get(d, "/OFF", [])}
    if _name(_get(d, "/BaseState", "ON")) == "OFF":
        return ocgs, {k for k in ocgs if k not in on}
    return ocgs, {k for k in ocgs if k in off}


@_check("hidden_layers", "Hidden layers", "Optional content groups that are off by default.", "document", "warning",
        page_level=False)
def _c_hidden_layers(ctx: _Ctx, p: dict) -> _Finding:
    ocgs, off = _ocg_off(ctx.pdf)
    hits = [_hit(None, f"layer '{_get(ocgs[k], '/Name', '(unnamed)')}' is hidden") for k in ocgs if k in off]
    return _Finding(hits, f"{len(hits)} hidden layer(s)", f"No hidden layers ({len(ocgs)} layer(s) in total)")


@_check("pdf_version", "PDF version too new", "File version above the maximum the workflow accepts.", "document",
        "warning", {"max_version": _Param("str", "1.7", "Maximum PDF version",
                                          choices=("1.3", "1.4", "1.5", "1.6", "1.7", "2.0"))}, page_level=False)
def _c_version(ctx: _Ctx, p: dict) -> _Finding:
    v = str(ctx.pdf.pdf_version)
    if _version_tuple(v) > _version_tuple(p["max_version"]):
        return _Finding([_hit(None, f"PDF {v} (maximum {p['max_version']})")], f"PDF {v} is newer than "
                        f"{p['max_version']}", "")
    return _Finding([], "", f"PDF {v}")


def _output_intents(pdf: pikepdf.Pdf) -> list[dict[str, Any]]:
    out = []
    for oi in _get(pdf.Root, "/OutputIntents", []):
        prof = _get(oi, "/DestOutputProfile")
        out.append({
            "subtype": _name(_get(oi, "/S", "")),
            "identifier": str(_get(oi, "/OutputConditionIdentifier", "")),
            "info": str(_get(oi, "/Info", "")),
            "profile_components": int(_f(_get(prof, "/N"), 0)) if prof is not None else None,
        })
    return out


@_check("output_intent_missing", "Output intent missing", "No output intent (the target printing condition).",
        "document", "warning",
        {"subtype": _Param("str", "", "Required subtype", choices=("", "GTS_PDFX", "GTS_PDFA1", "ISO_PDFE1"))},
        page_level=False)
def _c_output_intent(ctx: _Ctx, p: dict) -> _Finding:
    intents = _output_intents(ctx.pdf)
    want = p["subtype"]
    good = [oi for oi in intents if not want or oi["subtype"] == want]
    if good:
        return _Finding([], "", "Output intent: " + ", ".join(f"{oi['subtype']} {oi['identifier']}" for oi in good))
    detail = f"no {want + ' ' if want else ''}output intent"
    return _Finding([_hit(None, detail)], f"Missing {want + ' ' if want else ''}output intent", "")


def _title(pdf: pikepdf.Pdf) -> str:
    try:
        t = str(_get(pdf.docinfo, "/Title", "") or "").strip()
    except Exception:  # noqa: BLE001
        t = ""
    if t:
        return t
    try:
        meta = pdf.open_metadata()
        return str(meta.get("dc:title", "") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


@_check("title_missing", "Document title missing", "No title in the document information or XMP metadata.",
        "document", "warning",
        {"require_display_doc_title": _Param("bool", False, "Also require DisplayDocTitle (PDF/UA)")}, page_level=False)
def _c_title(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    title = _title(ctx.pdf)
    if not title:
        hits.append(_hit(None, "no document title"))
    display = _get(_get(ctx.pdf.Root, "/ViewerPreferences"), "/DisplayDocTitle")
    if p["require_display_doc_title"] and display is not True:
        hits.append(_hit(None, "ViewerPreferences /DisplayDocTitle is not true"))
    return _Finding(hits, "Document title problems", f"Title: {title}")


@_check("xmp_missing", "XMP metadata missing", "No XMP metadata stream in the catalog (required by PDF/A and PDF/X).",
        "document", "warning", page_level=False)
def _c_xmp(ctx: _Ctx, p: dict) -> _Finding:
    if isinstance(_get(ctx.pdf.Root, "/Metadata"), pikepdf.Stream):
        return _Finding([], "", "XMP metadata present")
    return _Finding([_hit(None, "no /Metadata stream")], "No XMP metadata", "")


def _tagged(pdf: pikepdf.Pdf) -> bool:
    return _get(_get(pdf.Root, "/MarkInfo"), "/Marked") is True and _get(pdf.Root, "/StructTreeRoot") is not None


@_check("not_tagged", "Document not tagged", "No logical structure (MarkInfo /Marked and a structure tree).",
        "accessibility", "warning", page_level=False)
def _c_tagged(ctx: _Ctx, p: dict) -> _Finding:
    if _tagged(ctx.pdf):
        return _Finding([], "", "Tagged PDF")
    missing = []
    if _get(_get(ctx.pdf.Root, "/MarkInfo"), "/Marked") is not True:
        missing.append("MarkInfo /Marked is not true")
    if _get(ctx.pdf.Root, "/StructTreeRoot") is None:
        missing.append("no structure tree")
    return _Finding([_hit(None, m) for m in missing], "The document is not tagged", "")


def _figures(pdf: pikepdf.Pdf) -> list[tuple[int | None, bool]]:
    """(page index, has alternate text) for every Figure structure element."""
    root = _get(pdf.Root, "/StructTreeRoot")
    rolemap = _get(root, "/RoleMap")
    page_index = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}
    out: list[tuple[int | None, bool]] = []
    stack: list[tuple[Any, int | None]] = [(_get(root, "/K"), None)]
    seen: set = set()
    visited = 0
    while stack and visited < 200_000:
        node, pg = stack.pop()
        visited += 1
        if isinstance(node, Array):
            stack.extend((k, pg) for k in node)
            continue
        if not _is_dict(node):
            continue
        k = _key(node)
        if k in seen:
            continue
        if k:
            seen.add(k)
        page_ref = _get(node, "/Pg")
        if page_ref is not None and _key(page_ref) in page_index:
            pg = page_index[_key(page_ref)]
        s = _get(node, "/S")
        if s is None:
            continue
        role, hops = _name(s), 0
        while rolemap is not None and _get(rolemap, "/" + role) is not None and hops < 8 and role != "Figure":
            role, hops = _name(rolemap["/" + role]), hops + 1
        if role == "Figure":
            alt = _get(node, "/Alt") or _get(node, "/ActualText")
            out.append((pg, bool(alt is not None and str(alt).strip())))
        kids = _get(node, "/K")
        if kids is not None:
            stack.append((kids, pg))
    return out


@_check("images_without_alt", "Images without alternate text", "Figures with no /Alt text (screen readers skip them).",
        "accessibility", "warning")
def _c_alt(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    if _tagged(ctx.pdf):
        selected = set(ctx.idx)
        for pg, has_alt in _figures(ctx.pdf):
            if not has_alt and (pg is None or pg in selected):
                hits.append(_hit(pg, "Figure without alternate text"))
    else:
        for i in ctx.idx:
            n = len(_placed_images(ctx, i))
            if n:
                hits.append(_hit(i, f"{n} image(s) on an untagged page (no alternate text possible)"))
    what = "figure(s) without alternate text" if _tagged(ctx.pdf) else "untagged page(s) with images"
    return _Finding(hits, f"{len(hits)} {what}", "All figures have alternate text")


@_check("language_missing", "Language not set", "No document language (/Lang) for screen readers.", "accessibility",
        "warning", page_level=False)
def _c_lang(ctx: _Ctx, p: dict) -> _Finding:
    lang = str(_get(ctx.pdf.Root, "/Lang", "") or "").strip()
    if lang:
        return _Finding([], "", f"Language: {lang}")
    return _Finding([_hit(None, "no /Lang in the catalog")], "Document language is not set", "")


@_check("file_size", "Large file size", "File larger than a maximum size.", "document", "warning",
        {"max_mb": _Param("number", 50.0, "Maximum size (MB)", 0.01, 10000)}, page_level=False)
def _c_size(ctx: _Ctx, p: dict) -> _Finding:
    mb = ctx.path.stat().st_size / (1024 * 1024)
    if mb > p["max_mb"]:
        return _Finding([_hit(None, f"{mb:.2f} MB (maximum {p['max_mb']:g} MB)")], f"File is {mb:.2f} MB", "")
    return _Finding([], "", f"File is {mb:.2f} MB")


@_check("embedded_files", "Embedded files", "File attachments (document-level and attachment annotations).",
        "document", "info", page_level=False)
def _c_embedded(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    try:
        for n in ctx.doc.embfile_names():
            hits.append(_hit(None, f"attached file '{n}'"))
    except Exception:  # noqa: BLE001
        pass
    for i in range(ctx.doc.page_count):
        for annot in _get(ctx.pdf.pages[i].obj, "/Annots", []):
            if _name(_get(annot, "/Subtype", "")) == "FileAttachment":
                fs = _get(annot, "/FS")
                fname = str(_get(fs, "/UF", "") or _get(fs, "/F", "") or "file")
                hits.append(_hit(i, f"file attachment annotation '{fname}'"))
    return _Finding(hits, f"{len(hits)} embedded file(s)", "No embedded files")


# -- print production colour checks (content scan) --


def _scan_hits(ctx: _Ctx, rows: Iterable[tuple[int, str, Any]]) -> list[dict[str, Any]]:
    return [_hit(i, detail, _rect_out(bbox, ctx.tm(i))) for i, detail, bbox in rows]


def _cmyk_vals(t: dict[str, Any]) -> tuple[float, float, float, float] | None:
    v = t["vals"]
    if t["model"] == "cmyk" and len(v) >= 4 and not t["spots"]:
        return tuple(_f(x) for x in v[:4])  # type: ignore[return-value]
    if t["model"] == "gray" and len(v) >= 1 and t["cs"] == "DeviceGray":
        return (0.0, 0.0, 0.0, 1.0 - _f(v[0]))
    return None


def _text_label(t: dict[str, Any]) -> str:
    font = _SUBSET.sub("", t.get("font") or "") or "text"
    return f"{font} at {t['size']:.1f} pt"


@_check("text_rgb_or_spot", "RGB or spot-colour text", "Text painted in RGB or in a spot colour.", "color", "warning",
        {"flag_rgb": _Param("bool", True, "Flag RGB text"), "flag_spot": _Param("bool", True, "Flag spot-colour text"),
         "allow_icc": _Param("bool", False, "Allow ICC-based RGB")})
def _c_text_rgb_spot(ctx: _Ctx, p: dict) -> _Finding:
    rows = []
    for i in ctx.idx:
        for t in ctx.scan(i).texts:
            if t["model"] == "rgb" and p["flag_rgb"] and not (p["allow_icc"] and t["calibrated"]):
                rows.append((i, f"RGB text ({t['cs']}): {_text_label(t)}", t["bbox"]))
            elif t["model"] == "spot" and p["flag_spot"]:
                rows.append((i, f"spot-colour text ({', '.join(t['spots'])}): {_text_label(t)}", t["bbox"]))
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} text run(s) in RGB or spot colours", "No RGB or spot text")


@_check("rich_black_text", "Rich black text", "Small text in black built from C, M and Y as well as K "
        "(it blurs when plates misregister).", "color", "warning",
        {"max_size_pt": _Param("number", 12.0, "Only text up to this size (pt)", 1, 200),
         "min_k": _Param("number", 80.0, "K at least (%)", 1, 100),
         "max_cmy": _Param("number", 10.0, "C+M+Y above (%)", 0, 300)})
def _c_rich_black_text(ctx: _Ctx, p: dict) -> _Finding:
    rows = []
    for i in ctx.idx:
        for t in ctx.scan(i).texts:
            c = _cmyk_vals(t)
            if c is None or t["size"] > p["max_size_pt"]:
                continue
            if c[3] * 100 >= p["min_k"] and (c[0] + c[1] + c[2]) * 100 > p["max_cmy"]:
                rows.append((i, f"rich black {_cmyk_label(c)}: {_text_label(t)}", t["bbox"]))
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} small rich-black text run(s)", "No small rich-black text")


def _cmyk_label(c: tuple) -> str:
    return "C{:.0f} M{:.0f} Y{:.0f} K{:.0f}".format(*(v * 100 for v in c))


def _is_pure_black(c: tuple | None) -> bool:
    return c is not None and c[3] >= 0.999 and max(c[:3]) <= 0.001


@_check("black_text_not_overprinting", "Small black text not overprinting",
        "100% K text below a size that knocks out instead of overprinting (white gaps when plates shift).", "color",
        "warning", {"max_size_pt": _Param("number", 12.0, "Text up to this size (pt)", 1, 200)})
def _c_black_no_op(ctx: _Ctx, p: dict) -> _Finding:
    rows = []
    for i in ctx.idx:
        for t in ctx.scan(i).texts:
            if t["tr"] in (3, 7) or t["size"] > p["max_size_pt"] or t["overprint"]:
                continue
            if _is_pure_black(_cmyk_vals(t)) and t["model"] == "cmyk":
                rows.append((i, f"black text knocks out: {_text_label(t)}", t["bbox"]))
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} small black text run(s) do not overprint",
                    "Small black text overprints")


@_check("white_overprint", "White overprint", "White objects set to overprint (they disappear on press).", "color",
        "error")
def _c_white_op(ctx: _Ctx, p: dict) -> _Finding:
    rows = [(i, f"white {what} set to overprint", bbox) for i in ctx.idx for what, bbox in ctx.scan(i).white_overprint]
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} white object(s) overprint", "No white overprint")


_IMAGE_CS = ("DeviceRGB", "DeviceCMYK", "DeviceGray", "ICCBased", "CalRGB", "CalGray", "Lab", "Indexed", "Separation",
             "DeviceN", "JPX")


@_check("image_colorspace", "Image colour space", "Colour and greyscale images in colour spaces the workflow does "
        "not accept.", "images", "warning",
        {"color_allowed": _Param("list", ["DeviceCMYK", "ICCBased", "Separation", "DeviceN", "Indexed"],
                                 "Allowed for colour images", choices=_IMAGE_CS),
         "gray_allowed": _Param("list", ["DeviceGray", "ICCBased", "Separation", "Indexed"],
                                "Allowed for greyscale images", choices=_IMAGE_CS)})
def _c_image_cs(ctx: _Ctx, p: dict) -> _Finding:
    rows = []
    for i in ctx.idx:
        for im in ctx.scan(i).images:
            if im["mask"] or im["bpc"] == 1:
                continue
            kind = "gray" if im["model"] == "gray" else "color"
            allowed = set(p["gray_allowed"] if kind == "gray" else p["color_allowed"])
            fam = im["cs"]
            if fam not in allowed:
                rows.append((i, f"{'greyscale' if kind == 'gray' else 'colour'} image {im['name']} "
                                f"({im['width']}x{im['height']}) uses {fam}", im["bbox"]))
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} image(s) in a colour space that is not allowed",
                    "All images use allowed colour spaces")


@_check("image_16bit", "16-bit images", "Images with 16 bits per component (PDF 1.5+, rejected by older RIPs).",
        "images", "warning")
def _c_16bit(ctx: _Ctx, p: dict) -> _Finding:
    rows = [(i, f"image {im['name']} ({im['width']}x{im['height']}) has 16 bits per component", im["bbox"])
            for i in ctx.idx for im in ctx.scan(i).images if im["bpc"] == 16]
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} 16-bit image(s)", "No 16-bit images")


@_check("jpx_used", "JPEG 2000 used", "Images compressed with JPEG 2000 (not allowed in PDF/X-1a and X-3, and "
        "PDF/A-1).", "images", "warning")
def _c_jpx(ctx: _Ctx, p: dict) -> _Finding:
    rows = [(i, f"image {im['name']} ({im['width']}x{im['height']}) is JPEG 2000", im["bbox"])
            for i in ctx.idx for im in ctx.scan(i).images if "JPXDecode" in im["filters"]]
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} JPEG 2000 image(s)", "No JPEG 2000")


def _icc_streams(pdf: pikepdf.Pdf) -> list[tuple[Any, str, str]]:
    """(stream, version 'major.minor', description) of every embedded ICC profile."""
    out = []
    for o in pdf.objects:
        if not isinstance(o, pikepdf.Stream) or _get(o, "/N") is None or _get(o, "/Subtype") is not None:
            continue
        try:
            data = o.read_bytes()
        except Exception:  # noqa: BLE001
            continue
        if len(data) < 128 or data[36:40] != b"acsp":
            continue
        desc = data[16:20].decode("ascii", "replace").strip()
        out.append((o, f"{data[8]}.{data[9] >> 4}", desc))
    return out


@_check("icc_version", "ICC profile version", "Embedded ICC profiles newer than the workflow supports (v4 needs "
        "PDF 1.7 and PDF/X-4 or later).", "color", "warning",
        {"max_version": _Param("str", "2", "Highest ICC major version", choices=("2", "4", "5"))},
        page_level=False)
def _c_icc_version(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    limit = int(p["max_version"])
    for _o, ver, space in _icc_streams(ctx.pdf):
        if int(ver.split(".")[0]) > limit:
            hits.append(_hit(None, f"ICC profile version {ver} ({space}) is newer than v{limit}"))
    return _Finding(hits, f"{len(hits)} ICC profile(s) newer than v{limit}", f"All ICC profiles are v{limit} or older")


@_check("lab_used", "Lab colour used", "Objects in the CIE L*a*b* colour space.", "color", "info")
def _c_lab(ctx: _Ctx, p: dict) -> _Finding:
    rows = [(i, f"Lab {what}", bbox) for i in ctx.idx for what, fam, model, *_r, bbox in ctx.scan(i).objects
            if model == "lab"]
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} object(s) in Lab", "No Lab colour")


def _pdfx_claim(pdf: pikepdf.Pdf) -> str:
    claim = ""
    try:
        claim = str(_get(pdf.docinfo, "/GTS_PDFXVersion", "") or "")
        if not claim:
            meta = pdf.open_metadata()
            claim = str(meta.get("pdfxid:GTS_PDFXVersion") or meta.get("pdfx:GTS_PDFXVersion") or "")
    except Exception:  # noqa: BLE001
        pass
    return claim


@_check("transparency_pdfx", "Transparency in PDF/X-1a or X-3", "Transparency is not allowed in PDF/X-1a and PDF/X-3; "
        "flatten it first.", "color", "error",
        {"only_if_claimed": _Param("bool", False, "Only when the file claims PDF/X-1a or X-3")})
def _c_transp_x(ctx: _Ctx, p: dict) -> _Finding:
    claim = _pdfx_claim(ctx.pdf)
    if p["only_if_claimed"] and not re.search(r"X-1|X-3", claim):
        return _Finding([], "", "The file does not claim PDF/X-1a or PDF/X-3")
    rows = []
    for i in ctx.idx:
        sc = ctx.scan(i)
        boxes = [(r, b) for r, b in sc.transparency_boxes] + [(f"form {n} is a transparency group", b)
                                                            for n, b, _k in sc.form_groups]
        rows.extend((i, r, b) for r, b in boxes)
        if not boxes:
            rows.extend((i, r, None) for r in dict.fromkeys(sc.transparency) if not r.startswith("page has"))
    msg = f"Transparency on {len({r[0] for r in rows})} page(s)" + (f" of a file claiming {claim}" if claim else "")
    return _Finding(_scan_hits(ctx, rows), msg, "No transparency")


@_check("ocg_used", "Layers (optional content)", "Optional content groups (not allowed in PDF/X-1a, X-3 and PDF/A-1).",
        "document", "warning", page_level=False)
def _c_ocg(ctx: _Ctx, p: dict) -> _Finding:
    ocgs, off = _ocg_off(ctx.pdf)
    hits = [_hit(None, f"layer '{_get(o, '/Name', '?')}'" + (" (hidden)" if k in off else ""))
            for k, o in ocgs.items()]
    return _Finding(hits, f"{len(hits)} layer(s) defined", "No layers")


@_check("form_transparency_group", "Form XObjects with a transparency group",
        "Forms drawn as transparency groups (isolated or knockout), which older RIPs flatten.", "graphics", "info")
def _c_form_group(ctx: _Ctx, p: dict) -> _Finding:
    rows = [(i, f"form {n} is a {'knockout ' if k else ''}transparency group", b)
            for i in ctx.idx for n, b, k in ctx.scan(i).form_groups]
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} form XObject(s) with a transparency group",
                    "No form transparency groups")


@_check("annotations_in_trim", "Annotations inside the trim area", "Comments, fields and other annotations that "
        "would print over the finished page.", "pages", "warning",
        {"include_links": _Param("bool", False, "Include links"),
         "printable_only": _Param("bool", True, "Only annotations with the Print flag")})
def _c_annots_trim(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    skip = {"PrinterMark", "TrapNet", "Popup"} | (set() if p["include_links"] else {"Link"})
    for i in ctx.idx:
        po = ctx.pdf.pages[i].obj
        trim = _pike_box(po, "/TrimBox") or _pike_box(po, "/CropBox") or _pike_box(po, "/MediaBox")
        tm = ctx.tm(i)
        for a in _get(po, "/Annots", []):
            sub = _name(_get(a, "/Subtype", ""))
            if sub in skip or (p["printable_only"] and not int(_f(_get(a, "/F"), 0)) & 4):
                continue
            r = _box(_get(a, "/Rect"))
            if r is None or trim is None:
                continue
            if r[0] < trim[2] and trim[0] < r[2] and r[1] < trim[3] and trim[1] < r[3]:
                hits.append(_hit(i, f"{sub} annotation inside the trim", _rect_out(r, tm)))
    return _Finding(hits, f"{len(hits)} annotation(s) inside the trim area", "No annotations inside the trim")


def _page_fonts(ctx: _Ctx) -> list[tuple[int, str, Any]]:
    """(page, resource name, font dict) for fonts in the selected pages' resources (forms included)."""
    out, seen = [], set()
    for i in ctx.idx:
        stack = [_inherited(ctx.pdf.pages[i].obj, "/Resources")]
        depth = 0
        while stack and depth < 500:
            depth += 1
            res = stack.pop()
            fonts = _get(res, "/Font")
            for k in list(fonts.keys()) if _is_dict(fonts) else []:
                f = fonts[k]
                key = _key(f) or id(f)
                if key not in seen and _is_dict(f):
                    seen.add(key)
                    out.append((i, k, f))
            xos = _get(res, "/XObject")
            for k in list(xos.keys()) if _is_dict(xos) else []:
                xo = xos[k]
                if _name(_get(xo, "/Subtype", "")) == "Form" and (_key(xo) or id(xo)) not in seen:
                    seen.add(_key(xo) or id(xo))
                    stack.append(_get(xo, "/Resources"))
    return out


@_check("missing_glyphs", "Missing glyphs or Unicode", "Characters drawn with .notdef (missing glyph) or that cannot "
        "be mapped to Unicode (no ToUnicode), so text cannot be searched or copied.", "fonts", "warning",
        {"check_tounicode": _Param("bool", True, "Also flag fonts without a ToUnicode map")})
def _c_missing_glyphs(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for i in ctx.idx:
        for s in ctx.trace(i):
            chars = s.get("chars", ())
            notdef = sum(1 for c in chars if len(c) > 1 and c[1] == 0 and c[0] not in (32, 160))
            unmapped = sum(1 for c in chars if c[0] == 0xFFFD)
            if notdef or unmapped:
                what = []
                if notdef:
                    what.append(f"{notdef} missing glyph(s)")
                if unmapped:
                    what.append(f"{unmapped} character(s) without Unicode")
                hits.append(_hit(i, f"{s.get('font', '?')}: {', '.join(what)}", _rect_out(s.get("bbox"))))
    if p["check_tounicode"]:
        for i, _k, f in _page_fonts(ctx):
            st = _name(_get(f, "/Subtype", ""))
            if _get(f, "/ToUnicode") is not None:
                continue
            desc = _get(f, "/FontDescriptor")
            if st == "Type0":
                d = _get(f, "/DescendantFonts")
                desc = _get(d[0], "/FontDescriptor") if isinstance(d, Array) and len(d) else None
                enc = _name(_get(f, "/Encoding", ""))
                ordering = str(_get(_get(d[0] if isinstance(d, Array) and len(d) else None, "/CIDSystemInfo"),
                                    "/Ordering", ""))
                if enc.startswith("Identity") and ordering in ("Identity", ""):
                    hits.append(_hit(i, f"{_name(_get(f, '/BaseFont', '?'))} (Type0, Identity) has no ToUnicode map"))
            elif st == "Type3" or int(_f(_get(desc, "/Flags"), 0)) & 4:
                if _get(f, "/Encoding") is None or st == "Type3":
                    hits.append(_hit(i, f"{_name(_get(f, '/BaseFont', st))} ({st}, symbolic) has no ToUnicode map"))
    return _Finding(hits, f"{len(hits)} missing-glyph or Unicode problem(s)", "Every glyph is present and mapped")


@_check("invalid_fonts", "Invalid fonts", "Embedded font programs that are damaged, or font dictionaries with "
        "inconsistent widths.", "fonts", "error")
def _c_invalid_fonts(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for f in ctx.fonts():
        if not f["xref"] or f["ext"] in ("n/a", "", None) or f["type"] == "Type3":
            continue
        try:
            _n, ext, _t, buf = ctx.doc.extract_font(f["xref"])
        except Exception as e:  # noqa: BLE001
            hits.append(_hit(min(f["pages"]), f"{f['name']}: font could not be read ({e})"))
            continue
        if not buf:
            hits.append(_hit(min(f["pages"]), f"{f['name']}: embedded font program is empty"))
            continue
        try:
            font = pymupdf.Font(fontbuffer=buf)
            if font.glyph_count <= 1:
                hits.append(_hit(min(f["pages"]), f"{f['name']}: embedded font has no glyphs"))
        except Exception as e:  # noqa: BLE001
            hits.append(_hit(min(f["pages"]), f"{f['name']} ({ext}): embedded font program is damaged ({e})"))
    for i, _k, fd in _page_fonts(ctx):
        st = _name(_get(fd, "/Subtype", ""))
        if st in ("Type1", "TrueType", "MMType1") and _get(fd, "/Widths") is not None:
            fc, lc = int(_f(_get(fd, "/FirstChar"), 0)), int(_f(_get(fd, "/LastChar"), -1))
            n = len(_get(fd, "/Widths"))
            if lc >= fc and n != lc - fc + 1:
                hits.append(_hit(i, f"{_name(_get(fd, '/BaseFont', '?'))}: {n} widths for codes {fc}-{lc}"))
    return _Finding(hits, f"{len(hits)} invalid font(s)", "All fonts are valid")


@_check("type1_fonts", "Type 1 fonts", "PostScript Type 1 fonts: Adobe ended Type 1 support in 2023 and many "
        "editing workflows reject them.", "fonts", "info",
        {"include_cff": _Param("bool", False, "Also flag Type 1 fonts in CFF (Type1C) form")})
def _c_type1(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for f in ctx.fonts():
        if f["type"] not in ("Type1", "MMType1"):
            continue
        if f["ext"] == "cff" and not p["include_cff"]:
            continue
        state = "not embedded" if f["ext"] in ("n/a", "", None) else f"embedded as {f['ext']}"
        hits.append(_hit(min(f["pages"]), f"{f['name']} is a Type 1 font ({state})"))
    return _Finding(hits, f"{len(hits)} Type 1 font(s)", "No Type 1 fonts")


@_check("postscript_xobjects", "PostScript XObjects", "Embedded PostScript (PS XObjects or forms with Subtype2 /PS), "
        "forbidden in PDF/A and PDF/X.", "graphics", "error", page_level=False)
def _c_ps(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for o in ctx.pdf.objects:
        if not isinstance(o, pikepdf.Stream):
            continue
        if _name(_get(o, "/Subtype", "")) == "PS":
            hits.append(_hit(None, f"PostScript XObject (object {o.objgen[0]})"))
        elif _name(_get(o, "/Subtype2", "")) == "PS":
            hits.append(_hit(None, f"form XObject with /Subtype2 /PS (object {o.objgen[0]})"))
    return _Finding(hits, f"{len(hits)} PostScript XObject(s)", "No PostScript XObjects")


@_check("weak_encryption", "Weak encryption", "Encryption below the minimum strength (RC4 and 40-bit keys are "
        "broken; AES-256 is current).", "document", "warning",
        {"minimum": _Param("str", "AES-256", "Minimum", choices=("AES-128", "AES-256"))}, page_level=False)
def _c_weak_enc(ctx: _Ctx, p: dict) -> _Finding:
    if not ctx.pdf.is_encrypted:
        return _Finding([], "", "The file is not encrypted")
    enc = ctx.pdf.encryption
    method = str(getattr(enc, "stream_method", "")).lower()
    bits = int(getattr(enc, "bits", 0) or 0)
    label = "AES-256" if "aesv3" in method else ("AES-128" if "aes" in method else f"RC4 {bits}-bit")
    weak = "rc4" in method or "none" in method or bits < 128 or (p["minimum"] == "AES-256" and label != "AES-256")
    if not weak:
        return _Finding([], "", f"Encrypted with {label}")
    return _Finding([_hit(None, f"encrypted with {label} (minimum {p['minimum']})")], f"Weak encryption: {label}", "")


_PDFA_FORBIDDEN_ACTIONS = {"Launch", "Sound", "Movie", "ResetForm", "ImportData", "JavaScript", "Hide",
                           "SetOCGState", "Rendition", "Trans", "GoTo3DView"}
_PDFA_NAMED_OK = {"NextPage", "PrevPage", "FirstPage", "LastPage"}


@_check("pdfa_forbidden_actions", "PDF/A: forbidden actions", "Launch, sound, movie, JavaScript, reset/import form "
        "and other actions PDF/A forbids, and named actions other than page navigation.", "pdfa", "error",
        page_level=False)
def _c_pdfa_actions(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for o in ctx.pdf.objects:
        if not isinstance(o, Dictionary) or _name(_get(o, "/Type", "Action")) != "Action":
            continue
        s = _get(o, "/S")
        if not isinstance(s, Name):
            continue
        kind = _name(s)
        if kind in _PDFA_FORBIDDEN_ACTIONS:
            hits.append(_hit(None, f"{kind} action"))
        elif kind == "Named" and _name(_get(o, "/N", "")) not in _PDFA_NAMED_OK:
            hits.append(_hit(None, f"named action {_name(_get(o, '/N', ''))}"))
    return _Finding(hits, f"{len(hits)} action(s) forbidden in PDF/A", "No forbidden actions")


@_check("pdfa_annotation_flags", "PDF/A: annotation flags", "Annotations must have the Print flag and must not be "
        "hidden, invisible or NoView.", "pdfa", "error")
def _c_pdfa_flags(ctx: _Ctx, p: dict) -> _Finding:
    hits = []
    for i in ctx.idx:
        tm = ctx.tm(i)
        for a in _get(ctx.pdf.pages[i].obj, "/Annots", []):
            sub = _name(_get(a, "/Subtype", ""))
            if sub == "Popup":
                continue
            flags = int(_f(_get(a, "/F"), 0))
            problems = []
            if not flags & 4:
                problems.append("no Print flag")
            if flags & (1 | 2 | 32 | 256):
                problems.append("hidden, invisible or NoView")
            if problems:
                hits.append(_hit(i, f"{sub} annotation: {', '.join(problems)}", _rect_out(_box(_get(a, "/Rect")), tm)))
    return _Finding(hits, f"{len(hits)} annotation(s) with flags PDF/A forbids", "Annotation flags are valid")


@_check("pdfa_interpolate", "PDF/A: image interpolation", "Images with /Interpolate true (forbidden in PDF/A).",
        "pdfa", "error")
def _c_pdfa_interp(ctx: _Ctx, p: dict) -> _Finding:
    rows = [(i, f"image {im['name']} asks for interpolation", im["bbox"]) for i in ctx.idx
            for im in ctx.scan(i).images if im.get("interpolate")]
    return _Finding(_scan_hits(ctx, rows), f"{len(rows)} interpolated image(s)", "No interpolated images")


@_check("pdfa_file_id", "PDF/A: file identifier", "The trailer /ID that PDF/A requires.", "pdfa", "error",
        page_level=False)
def _c_pdfa_id(ctx: _Ctx, p: dict) -> _Finding:
    if _get(ctx.pdf.trailer, "/ID") is None:
        return _Finding([_hit(None, "no /ID in the trailer")], "File identifier missing", "")
    return _Finding([], "", "File identifier present")


@_check("pdfa_lzw", "PDF/A: LZW compression", "Streams compressed with LZW (forbidden in PDF/A).", "pdfa", "error",
        page_level=False)
def _c_pdfa_lzw(ctx: _Ctx, p: dict) -> _Finding:
    n = 0
    for o in ctx.pdf.objects:
        if isinstance(o, pikepdf.Stream):
            flt = _get(o, "/Filter")
            names = [_name(x) for x in flt] if isinstance(flt, Array) else ([_name(flt)] if flt is not None else [])
            if "LZWDecode" in names or "LZW" in names:
                n += 1
    hits = [_hit(None, f"{n} stream(s) use LZWDecode")] if n else []
    return _Finding(hits, f"{n} LZW-compressed stream(s)", "No LZW compression")


@_check("pdfa_identification", "PDF/A: identification", "The XMP pdfaid:part and pdfaid:conformance properties a "
        "PDF/A file must carry.", "pdfa", "error", page_level=False)
def _c_pdfa_ident(ctx: _Ctx, p: dict) -> _Finding:
    try:
        meta = ctx.pdf.open_metadata()
        part, conf = meta.get("pdfaid:part"), meta.get("pdfaid:conformance")
    except Exception:  # noqa: BLE001
        part = conf = None
    if part and (conf or str(part) == "4"):
        return _Finding([], "", f"Identifies as PDF/A-{part}{(conf or '').lower()}")
    missing = "pdfaid:part" if not part else "pdfaid:conformance"
    return _Finding([_hit(None, f"XMP {missing} is missing")], "No PDF/A identification", "")


# ---- fixups linked to checks --------------------------------------------------------------------------------

#: fixup id -> (label, description, function(check params) -> FixRequest fields)
FIXUPS: dict[str, tuple[str, str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "fix_hairlines": ("Thicken hairlines", "Raise strokes to the minimum width.",
                      lambda p: {"fix_hairlines": True, "hairline_min_width_pt": p.get("min_width_pt", 0.25)}),
    "remove_javascript": ("Remove JavaScript", "Delete every JavaScript action.",
                          lambda p: {"remove_javascript": True}),
    "remove_annotations": ("Remove annotations", "Delete comments and markups (links kept).",
                           lambda p: {"remove_annotations": True, "keep_links": not p.get("include_links", False)}),
    "flatten_form_fields": ("Flatten form fields", "Merge fields into the page.",
                            lambda p: {"flatten_form_fields": True}),
    "set_trim_from_crop": ("Set TrimBox from CropBox", "Add a missing TrimBox.",
                           lambda p: {"set_trim_from_crop": True}),
    "set_trim_from_media": ("Set TrimBox from MediaBox", "TrimBox = MediaBox minus N mm.",
                            lambda p: {"set_trim_from_media": True,
                                       "trim_inset_mm": float(p.get("trim_inset_mm", 0.0) or 0.0)}),
    "set_bleed_from_trim": ("Set BleedBox from TrimBox", "BleedBox = TrimBox plus the bleed.",
                            lambda p: {"set_bleed_from_trim": True, "bleed_mm": p.get("min_bleed_mm", 3.0)}),
    "set_pdf_version": ("Set PDF version", "Lower the version number.",
                        lambda p: {"set_pdf_version": p.get("max_version", "1.7")}),
    "set_output_intent": ("Embed an output intent", "FOGRA39 (or generic CMYK) for print, sRGB for PDF/A.",
                          lambda p: {"set_output_intent": "sRGB" if p.get("subtype") == "GTS_PDFA1" else "FOGRA39",
                                     "output_intent_subtype": p.get("subtype") or ""}),
    "embed_fonts": ("Embed fonts", "Re-distill with every font embedded (Ghostscript).",
                    lambda p: {"embed_fonts": True}),
    "set_document_title_from_filename": ("Set title", "Use the file name as the title.",
                                         lambda p: {"set_document_title_from_filename": True}),
    "remove_hidden_layers_content": ("Delete hidden layers", "Remove hidden layers and their content.",
                                     lambda p: {"remove_hidden_layers_content": True}),
    "downsample_images": ("Downsample images", "Downsample images over the maximum resolution.",
                          lambda p: {"downsample_images": True,
                                     "downsample_above_ppi": p.get("max_ppi", 450.0),
                                     "downsample_target_ppi": max(72.0, min(p.get("max_ppi", 450.0), 300.0))}),
    "recompress_images": ("Recompress images", "Re-encode JPEG 2000, LZW and JBIG2 images as JPEG or Flate.",
                          lambda p: {"recompress_images": True}),
    "flatten_transparency": ("Flatten transparency", "Rasterise only the transparent regions (high resolution).",
                             lambda p: {"flatten_transparency": True}),
    "convert_colors_cmyk": ("Convert colours to CMYK", "Convert RGB, grey and (optionally) spots to CMYK.",
                            lambda p: {"convert_colors": "cmyk"}),
    "convert_colors_gray": ("Convert colours to grey", "Convert every colour to greyscale.",
                            lambda p: {"convert_colors": "gray"}),
    "spots_to_process": ("Convert spots to process", "Convert spot colours to CMYK with their tint transforms.",
                         lambda p: {"convert_colors": "cmyk", "convert_spots_to_process": True}),
    "remove_white_overprint": ("Remove white overprint", "Switch overprint off for white objects.",
                               lambda p: {"remove_white_overprint": True}),
    "set_black_text_overprint": ("Overprint black text", "Set small 100% K text to overprint.",
                                 lambda p: {"set_black_text_overprint": True,
                                            "black_text_max_size_pt": p.get("max_size_pt", 12.0)}),
    "convert_to_pdfx": ("Convert to PDF/X-4", "Write the PDF/X-4 identification and output intent.",
                        lambda p: {"convert_to_pdfx": "x-4"}),
    "remove_embedded_files": ("Remove embedded files", "Delete attachments.",
                              lambda p: {"remove_embedded_files": True}),
    "remove_metadata": ("Remove metadata", "Delete XMP metadata and document information.",
                        lambda p: {"remove_metadata": True}),
    "remove_interpolation": ("Remove image interpolation", "Clear /Interpolate on images.",
                             lambda p: {"remove_interpolation": True}),
}

#: sensible default links (used when a profile does not choose its own)
DEFAULT_FIXUPS: dict[str, list[str]] = {
    "hairlines": ["fix_hairlines"], "javascript": ["remove_javascript"], "trim_box_missing": ["set_trim_from_crop"],
    "bleed": ["set_bleed_from_trim"], "image_high_res": ["downsample_images"], "transparency": ["flatten_transparency"],
    "transparency_pdfx": ["flatten_transparency"], "rgb_used": ["convert_colors_cmyk"],
    "text_rgb_or_spot": ["convert_colors_cmyk"], "spot_colors": ["spots_to_process"],
    "white_overprint": ["remove_white_overprint"], "black_text_not_overprinting": ["set_black_text_overprint"],
    "embedded_files": ["remove_embedded_files"], "output_intent_missing": ["set_output_intent"],
    "hidden_layers": ["remove_hidden_layers_content"], "title_missing": ["set_document_title_from_filename"],
    "pdf_version": ["set_pdf_version"], "fonts_not_embedded": ["embed_fonts"], "pdfa_interpolate":
        ["remove_interpolation"], "jpx_used": ["recompress_images"], "pdfa_lzw": ["recompress_images"],
    "pdfa_forbidden_actions": ["remove_javascript"],
}


# ---- profiles -------------------------------------------------------------------------------------


def _c(check: str, severity: Severity | None = None, **params: Any) -> dict[str, Any]:
    return {"check": check, "severity": severity or CHECKS[check].severity, "params": params}


BUILTIN_PROFILES: dict[str, dict[str, Any]] = {
    "digital-print": {
        "name": "Digital printing (RGB ok)",
        "description": "Toner and inkjet presses that accept RGB: embedded fonts, usable images, no tiny strokes.",
        "checks": [
            _c("fonts_not_embedded", "error"), _c("type3_fonts", "info"), _c("small_text", "warning", min_size_pt=5),
            _c("invisible_text", "info", include_render_mode_3=False),
            _c("image_low_res", "warning", min_ppi=150, min_ppi_bitmap=300),
            _c("image_high_res", "info", max_ppi=600, max_ppi_bitmap=2400),
            _c("hairlines", "warning", min_width_pt=0.25), _c("encryption", "error"), _c("javascript", "warning"),
            _c("annotations", "warning", printable_only=True), _c("page_rotation", "info"),
            _c("page_size_uniform", "warning"), _c("empty_pages", "warning"), _c("trim_box_missing", "info"),
            _c("embedded_files", "info"), _c("transparency", "info"),
        ],
    },
    "sheetfed-offset": {
        "name": "Sheetfed offset CMYK",
        "description": "Coated paper, CMYK plus up to two spot colours, 3 mm bleed and 320% total ink.",
        "checks": [
            _c("fonts_not_embedded", "error"), _c("fonts_not_subset", "info"), _c("type3_fonts", "warning"),
            _c("small_text", "warning", min_size_pt=5), _c("invisible_text", "info", include_render_mode_3=False),
            _c("image_low_res", "warning", min_ppi=300, min_ppi_bitmap=1200),
            _c("image_high_res", "info", max_ppi=600, max_ppi_bitmap=2400), _c("image_compression", "warning"),
            _c("rgb_used", "error"), _c("colorspaces", "info"), _c("spot_colors", "warning", max_spots=2),
            _c("ink_coverage", "error", max_tac=320), _c("transparency", "warning"), _c("overprint", "info"),
            _c("hairlines", "warning", min_width_pt=0.25), _c("page_size_uniform", "warning"),
            _c("trim_box_missing", "error"), _c("bleed", "error", min_bleed_mm=3), _c("boxes_not_nested", "error"),
            _c("page_rotation", "info"), _c("encryption", "error"), _c("javascript", "error"),
            _c("annotations", "warning", printable_only=True), _c("hidden_layers", "warning"),
            _c("empty_pages", "warning"), _c("output_intent_missing", "info"), _c("embedded_files", "info"),
        ],
    },
    "web-screen": {
        "name": "Web / screen",
        "description": "Small files for screens: no over-resolved images, RGB colour, sensible metadata.",
        "checks": [
            _c("fonts_not_embedded", "warning"), _c("image_high_res", "warning", max_ppi=150, max_ppi_bitmap=300),
            _c("image_low_res", "info", min_ppi=72, min_ppi_bitmap=150), _c("cmyk_used", "warning"),
            _c("file_size", "warning", max_mb=10), _c("pdf_version", "info", max_version="1.7"),
            _c("javascript", "info"), _c("title_missing", "info"), _c("language_missing", "info"),
            _c("embedded_files", "info"),
        ],
    },
    "pdfa-2b": {
        "name": "PDF/A-2b readiness",
        "description": "What blocks a PDF/A-2b conversion or validation (ISO 19005-2, level B).",
        "checks": [
            _c("fonts_not_embedded", "error"), _c("encryption", "error"), _c("javascript", "error"),
            _c("image_compression", "error", filters=["LZWDecode"]),
            _c("output_intent_missing", "warning", subtype="GTS_PDFA1"), _c("xmp_missing", "error"),
            _c("embedded_files", "warning"), _c("pdf_version", "error", max_version="1.7"),
            _c("annotations", "info"), _c("hidden_layers", "info"), _c("title_missing", "info"),
        ],
    },
    "pdfx-1a": {
        "name": "PDF/X-1a readiness",
        "description": "Blind exchange in CMYK and spot only (ISO 15930-4): no RGB, no ICC, no transparency.",
        "checks": [
            _c("fonts_not_embedded", "error"), _c("rgb_used", "error", allow_icc=False),
            _c("colorspaces", "error", families=["Lab", "ICCBased", "CalRGB", "CalGray"]),
            _c("transparency", "error"), _c("image_compression", "error", filters=["JPXDecode"]),
            _c("output_intent_missing", "error", subtype="GTS_PDFX"), _c("trim_box_missing", "error"),
            _c("boxes_not_nested", "error"), _c("encryption", "error"), _c("javascript", "error"),
            _c("annotations", "warning", printable_only=True), _c("pdf_version", "error", max_version="1.4"),
            _c("embedded_files", "error"), _c("hidden_layers", "error"), _c("xmp_missing", "warning"),
            _c("title_missing", "warning"),
        ],
    },
    "pdfx-4": {
        "name": "PDF/X-4 readiness",
        "description": "Colour-managed exchange with live transparency (ISO 15930-7).",
        "checks": [
            _c("fonts_not_embedded", "error"), _c("rgb_used", "error", allow_icc=True),
            _c("transparency", "info"), _c("output_intent_missing", "error", subtype="GTS_PDFX"),
            _c("trim_box_missing", "error"), _c("boxes_not_nested", "error"), _c("encryption", "error"),
            _c("javascript", "error"), _c("annotations", "warning", printable_only=True),
            _c("pdf_version", "error", max_version="1.6"), _c("embedded_files", "error"),
            _c("xmp_missing", "warning"), _c("title_missing", "warning"),
        ],
    },
    "pdfua": {
        "name": "PDF/UA basics",
        "description": "The machine-checkable basics of ISO 14289-1: tags, title, language, alternate text.",
        "checks": [
            _c("not_tagged", "error"), _c("title_missing", "error", require_display_doc_title=True),
            _c("language_missing", "error"), _c("images_without_alt", "error"), _c("fonts_not_embedded", "error"),
            _c("encryption", "warning"), _c("javascript", "info"), _c("invisible_text", "info"),
        ],
    },
    "magazine-ads": {
        "name": "Magazine ads",
        "description": "Ad delivery for coated magazines: CMYK only, 300% ink, 3 mm bleed, no spot colours.",
        "checks": [
            _c("fonts_not_embedded", "error"), _c("type3_fonts", "warning"), _c("rgb_used", "error"),
            _c("spot_colors", "error", max_spots=0), _c("ink_coverage", "error", max_tac=300),
            _c("image_low_res", "error", min_ppi=250, min_ppi_bitmap=800), _c("image_high_res", "info", max_ppi=600),
            _c("hairlines", "error", min_width_pt=0.25), _c("small_text", "warning", min_size_pt=6),
            _c("transparency", "warning"), _c("trim_box_missing", "error"), _c("bleed", "error", min_bleed_mm=3),
            _c("boxes_not_nested", "error"), _c("encryption", "error"), _c("javascript", "error"),
            _c("annotations", "error"), _c("hidden_layers", "error"), _c("output_intent_missing", "warning"),
            _c("pdf_version", "warning", max_version="1.6"), _c("empty_pages", "error"),
        ],
    },
    "newspaper-ads": {
        "name": "Newspaper ads",
        "description": "Uncoated newsprint: 240% ink, coarser screens, thicker minimum lines and text.",
        "checks": [
            _c("fonts_not_embedded", "error"), _c("rgb_used", "error"), _c("spot_colors", "error", max_spots=0),
            _c("ink_coverage", "error", max_tac=240), _c("image_low_res", "error", min_ppi=150, min_ppi_bitmap=600),
            _c("image_high_res", "info", max_ppi=400), _c("hairlines", "error", min_width_pt=0.5),
            _c("small_text", "warning", min_size_pt=7), _c("transparency", "warning"), _c("encryption", "error"),
            _c("javascript", "error"), _c("annotations", "error"), _c("trim_box_missing", "info"),
            _c("page_size_uniform", "warning"),
        ],
    },
    "large-format": {
        "name": "Large format",
        "description": "Posters, banners and signage viewed from a distance: low image resolution is fine.",
        "checks": [
            _c("fonts_not_embedded", "error"), _c("image_low_res", "warning", min_ppi=100, min_ppi_bitmap=200),
            _c("image_high_res", "info", max_ppi=300, max_ppi_bitmap=1200),
            _c("hairlines", "warning", min_width_pt=0.5), _c("file_size", "info", max_mb=500),
            _c("encryption", "error"), _c("javascript", "warning"), _c("annotations", "info"),
            _c("trim_box_missing", "info"), _c("bleed", "info", min_bleed_mm=5), _c("page_rotation", "info"),
        ],
    },
}
BUILTIN_PROFILES["custom"] = {
    "name": "Custom",
    "description": "Every check with its default parameters; copy it to build and save your own profile.",
    "checks": [_c(cid) for cid in CHECKS],
}
DEFAULT_PROFILE = "digital-print"


class CheckSpec(BaseModel):
    check: str
    severity: Severity | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    #: fixups to run when this check fails ("Fix" on a profile); None = the check's default fixups
    fixups: list[str] | None = None


def _norm_param(cid: str, key: str, spec: _Param, value: Any) -> Any:
    bad = HTTPException(status_code=422, detail=f"{cid}.{key}: invalid value {value!r}")
    if spec.kind == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false", "1", "0"):
            return value.lower() in ("true", "1")
        raise bad
    if spec.kind in ("number", "int"):
        if isinstance(value, bool):
            raise bad
        try:
            v = float(value)
        except (TypeError, ValueError) as e:
            raise bad from e
        if not math.isfinite(v) or (spec.min is not None and v < spec.min) or (spec.max is not None and v > spec.max):
            raise HTTPException(status_code=422, detail=f"{cid}.{key} must be between {spec.min:g} and {spec.max:g}")
        return int(round(v)) if spec.kind == "int" else v
    if spec.kind == "str":
        v = "" if value is None else str(value).strip()
        if spec.choices and v not in spec.choices:
            raise HTTPException(status_code=422, detail=f"{cid}.{key} must be one of {', '.join(spec.choices)}")
        return v
    # list of strings (accepts a comma-separated string)
    if isinstance(value, str):
        value = [s for s in (x.strip() for x in value.split(",")) if s]
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value) or len(value) > 64:
        raise bad
    if spec.choices:
        unknown = [x for x in value if x not in spec.choices]
        if unknown:
            raise HTTPException(status_code=422, detail=f"{cid}.{key}: unknown value(s) {', '.join(unknown)}")
    if cid == "page_size_allowed":
        for s in value:
            try:
                _parse_size(s)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e)) from e
    return list(value)


def _normalize(specs: list[CheckSpec] | list[dict]) -> list[dict[str, Any]]:
    """Validate check ids, severities and parameters; fill in defaults."""
    out = []
    if len(specs) > 200:
        raise HTTPException(status_code=422, detail="A profile can hold at most 200 checks")
    for raw in specs:
        spec = raw if isinstance(raw, CheckSpec) else CheckSpec.model_validate(raw)
        chk = CHECKS.get(spec.check)
        if chk is None:
            raise HTTPException(status_code=422, detail=f"Unknown check '{spec.check}'. Known: {', '.join(CHECKS)}")
        unknown = set(spec.params) - set(chk.params)
        if unknown:
            raise HTTPException(status_code=422,
                                detail=f"{spec.check}: unknown parameter(s) {', '.join(sorted(unknown))}")
        params = {k: _norm_param(spec.check, k, ps, spec.params.get(k, ps.default)) for k, ps in chk.params.items()}
        fixups = DEFAULT_FIXUPS.get(spec.check, []) if spec.fixups is None else list(dict.fromkeys(spec.fixups))
        bad = [f for f in fixups if f not in FIXUPS]
        if bad:
            raise HTTPException(status_code=422, detail=f"{spec.check}: unknown fixup(s) {', '.join(bad)}")
        out.append({"check": spec.check, "severity": spec.severity or chk.severity, "params": params,
                    "fixups": fixups})
    return out


def _profile_out(pid: str, name: str, description: str | None, checks: list[dict], builtin: bool,
                 **extra: Any) -> dict[str, Any]:
    return {"id": pid, "name": name, "description": description or "", "builtin": builtin,
            "checks": [{**c, "label": CHECKS[c["check"]].label} for c in checks if c["check"] in CHECKS], **extra}


def _catalog() -> list[dict[str, Any]]:
    return [
        {
            "id": c.id, "label": c.label, "description": c.description, "group": c.group,
            "default_severity": c.severity, "scope": "page" if c.page_level else "document",
            "params": [{"key": k, "type": p.kind, "default": p.default, "label": p.label, "min": p.min, "max": p.max,
                        "choices": list(p.choices) if p.choices else None} for k, p in c.params.items()],
            "default_fixups": DEFAULT_FIXUPS.get(c.id, []),
        }
        for c in CHECKS.values()
    ]


def _fixup_catalog() -> list[dict[str, Any]]:
    return [{"id": k, "label": v[0], "description": v[1]} for k, v in FIXUPS.items()]


def _parse_checks_field(v: Any) -> Any:
    """Inline checks may come as a JSON string (the generic tool form posts a textarea)."""
    if isinstance(v, str):
        if not v.strip():
            return None
        try:
            v = json.loads(v)
        except json.JSONDecodeError as e:
            raise ValueError(f"checks is not valid JSON: {e.msg}") from e
    if isinstance(v, dict):
        v = v.get("checks", v)
    return v


def _resolve_profile(db: Session, owner: str, profile_id: str | None, profile_name: str | None,
                     checks: list[CheckSpec] | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(profile summary, normalized checks) for a run: inline checks win, then a saved name, then an id."""
    if checks:
        return {"id": "inline", "name": "Inline checks"}, _normalize(checks)
    if profile_name and profile_name.strip():
        row = db.scalar(select(PreflightProfile).where(PreflightProfile.owner == owner,
                                                       PreflightProfile.name == profile_name.strip()))
        if row is None:
            raise HTTPException(status_code=404, detail=f"No saved profile named '{profile_name.strip()}'")
        return {"id": row.id, "name": row.name}, _normalize(json.loads(row.checks or "[]"))
    pid = (profile_id or DEFAULT_PROFILE).strip()
    if pid in BUILTIN_PROFILES:
        prof = BUILTIN_PROFILES[pid]
        return {"id": pid, "name": prof["name"]}, _normalize(prof["checks"])
    row = db.get(PreflightProfile, pid)
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail=f"Unknown preflight profile '{pid}'")
    return {"id": row.id, "name": row.name}, _normalize(json.loads(row.checks or "[]"))


# ---- running checks --------------------------------------------------------------------------------


def _document_info(ctx: _Ctx) -> dict[str, Any]:
    sizes: dict[str, list[int]] = {}
    for i in range(ctx.doc.page_count):
        w, h = _trim_size(ctx, i)
        label = f"{w:.1f} x {h:.1f} pt ({_mm(w)} x {_mm(h)} mm)"
        for nm, (sw, sh) in PAPER_MM.items():
            if abs(w / PT_PER_MM - sw) <= 1 and abs(h / PT_PER_MM - sh) <= 1:
                label += f" {nm.title() if len(nm) > 2 else nm}"
                break
            if abs(w / PT_PER_MM - sh) <= 1 and abs(h / PT_PER_MM - sw) <= 1:
                label += f" {nm.title() if len(nm) > 2 else nm} landscape"
                break
        sizes.setdefault(label, []).append(i)
    standards: list[str] = []
    try:
        meta = ctx.pdf.open_metadata()
        part, conf = meta.get("pdfaid:part"), meta.get("pdfaid:conformance")
        if part:
            standards.append(f"PDF/A-{part}{(conf or '').lower()}")
        ua = meta.get("pdfuaid:part")
        if ua:
            standards.append(f"PDF/UA-{ua}")
        x = meta.get("pdfxid:GTS_PDFXVersion")
        if x:
            standards.append(str(x))
        e = meta.get("pdfe:ISO_PDFEVersion")
        if e:
            standards.append(str(e))
    except Exception:  # noqa: BLE001
        pass
    try:
        x = str(_get(ctx.pdf.docinfo, "/GTS_PDFXVersion", "") or "")
        if x and x not in standards:
            standards.append(x)
    except Exception:  # noqa: BLE001
        pass
    return {
        "pdf_version": str(ctx.pdf.pdf_version) + (f" (extension level {ctx.pdf.extension_level})"
                                                    if ctx.pdf.extension_level else ""),
        "page_count": ctx.doc.page_count,
        "pages_checked": _page_list(ctx.idx) if len(ctx.idx) != ctx.doc.page_count else "all",
        "file_size": ctx.path.stat().st_size,
        "page_sizes": [{"size": k, "pages": _page_list(v)} for k, v in sizes.items()],
        "output_intent": _output_intents(ctx.pdf),
        "standards_claimed": standards,
        "encrypted": bool(ctx.pdf.is_encrypted),
        "tagged": _tagged(ctx.pdf),
    }


def _run_checks(ctx: _Ctx, checks: list[dict[str, Any]]) -> dict[str, Any]:
    results = []
    summary = {"errors": 0, "warnings": 0, "infos": 0, "passed": 0}
    for spec in checks:
        chk = CHECKS[spec["check"]]
        try:
            fnd = chk.fn(ctx, spec["params"])
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - one broken check must not sink the report
            fnd = _Finding([_hit(None, f"check could not run: {e}")], "Check failed to run", "")
        count = fnd.count if fnd.count is not None else len(fnd.hits)
        sev = spec["severity"]
        if not fnd.hits:
            status, message = "pass", fnd.ok or chk.label + ": OK"
            summary["passed"] += 1
        else:
            status = {"error": "fail", "warning": "warn", "info": "info"}[sev]
            summary[{"error": "errors", "warning": "warnings", "info": "infos"}[sev]] += 1
            message = fnd.fail
        row: dict[str, Any] = {"check": chk.id, "name": chk.label, "severity": sev, "status": status,
                               "message": message, "count": count, "hits": fnd.hits[:HIT_CAP]}
        if len(fnd.hits) > HIT_CAP:
            row["hits_truncated"] = True
            row["message"] += f" (showing the first {HIT_CAP} of {len(fnd.hits)})"
        results.append(row)
    order = {"fail": 0, "warn": 1, "info": 2, "pass": 3}
    results.sort(key=lambda r: order[r["status"]])
    return {"summary": summary, "results": results, "document": _document_info(ctx)}


def _preflight_path(path: Path, name: str, password: str | None, pages: str | None,
                    checks: list[dict[str, Any]], profile: dict[str, Any]) -> dict[str, Any]:
    ctx = _Ctx(path, name, password, pages)
    try:
        out = _run_checks(ctx, checks)
    finally:
        ctx.close()
    summary = out["summary"]
    verdict = "fail" if summary["errors"] else ("warn" if summary["warnings"] else "pass")
    return {"profile": profile, "verdict": verdict, **out}


class _FileReq(BaseModel):
    file_id: str
    password: str | None = None
    pages: str | None = None


class RunRequest(_FileReq):
    profile_id: str | None = None
    profile_name: str | None = None  # a saved custom profile, by name
    checks: list[CheckSpec] | None = None  # inline checks override the profile

    @field_validator("checks", mode="before")
    @classmethod
    def _checks(cls, v: Any) -> Any:
        return _parse_checks_field(v)


@router.post("/run", response_model=ToolResult)
def run_preflight(req: RunRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    sf = require_pdf(req.file_id)
    profile, checks = _resolve_profile(db, principal.subject, req.profile_id, req.profile_name, req.checks)
    if not checks:
        raise HTTPException(status_code=400, detail="The profile has no checks")
    data = _preflight_path(sf.fs_path, sf.name, req.password, req.pages, checks, profile)
    return ToolResult(outputs=[], data=data)


# ---- profile CRUD ----------------------------------------------------------------------------------


class ProfileSave(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=400)
    checks: list[CheckSpec] | None = None
    based_on: str | None = None  # copy the checks of a built-in or saved profile

    @field_validator("checks", mode="before")
    @classmethod
    def _checks(cls, v: Any) -> Any:
        return _parse_checks_field(v)


def _own_profiles(db: Session, owner: str) -> list[PreflightProfile]:
    return list(db.scalars(select(PreflightProfile).where(PreflightProfile.owner == owner)
                           .order_by(PreflightProfile.name)))


def _row_out(row: PreflightProfile) -> dict[str, Any]:
    return _profile_out(row.id, row.name, row.description, json.loads(row.checks or "[]"), False,
                        created_at=iso(row.created_at), updated_at=iso(row.updated_at))


@router.get("/profiles")
def list_profiles(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    builtin = [_profile_out(pid, p["name"], p["description"], _normalize(p["checks"]), True)
               for pid, p in BUILTIN_PROFILES.items()]
    return {"profiles": builtin + [_row_out(r) for r in _own_profiles(db, principal.subject)],
            "checks": _catalog(), "fixups": _fixup_catalog(), "default": DEFAULT_PROFILE}


@router.get("/checks")
def list_checks():
    return {"checks": _catalog(), "fixups": _fixup_catalog()}


def _checks_for_save(db: Session, owner: str, body: ProfileSave) -> list[dict[str, Any]]:
    if body.checks:
        return _normalize(body.checks)
    if body.based_on:
        _p, checks = _resolve_profile(db, owner, body.based_on, None, None)
        return checks
    raise HTTPException(status_code=422, detail="Provide checks or based_on")


@router.post("/profiles")
def create_profile(body: ProfileSave, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    owner, name = principal.subject, body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Profile name is required")
    if db.scalar(select(PreflightProfile).where(PreflightProfile.owner == owner, PreflightProfile.name == name)):
        raise HTTPException(status_code=409, detail=f"You already have a profile named '{name}'")
    if len(_own_profiles(db, owner)) >= MAX_CUSTOM_PROFILES:
        raise HTTPException(status_code=400, detail=f"You can save at most {MAX_CUSTOM_PROFILES} profiles")
    checks = _checks_for_save(db, owner, body)
    row = PreflightProfile(owner=owner, name=name, description=body.description, checks=json.dumps(checks))
    db.add(row)
    db.flush()
    return _row_out(row)


def _own_row(db: Session, owner: str, profile_id: str) -> PreflightProfile:
    if profile_id in BUILTIN_PROFILES:
        raise HTTPException(status_code=400, detail="Built-in profiles cannot be changed; save a copy instead")
    row = db.get(PreflightProfile, profile_id)
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail="Profile not found")
    return row


@router.put("/profiles/{profile_id}")
def update_profile(profile_id: str, body: ProfileSave, principal: Principal = Depends(get_principal),
                   db: Session = Depends(get_db)):
    owner = principal.subject
    row = _own_row(db, owner, profile_id)
    name = body.name.strip()
    clash = db.scalar(select(PreflightProfile).where(PreflightProfile.owner == owner, PreflightProfile.name == name))
    if clash is not None and clash.id != row.id:
        raise HTTPException(status_code=409, detail=f"You already have a profile named '{name}'")
    row.name, row.description = name, body.description
    if body.checks or body.based_on:
        row.checks = json.dumps(_checks_for_save(db, owner, body))
    db.flush()
    return _row_out(row)


@router.delete("/profiles/{profile_id}")
def delete_profile(profile_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row = _own_row(db, principal.subject, profile_id)
    db.delete(row)
    return {"deleted": profile_id}


# ---- fixups -------------------------------------------------------------------------------------------


def _num(v: float) -> Decimal:
    return Decimal(f"{v:.4f}").normalize()


def _parse(obj: Any) -> list | None:
    try:
        return list(pikepdf.parse_content_stream(obj))
    except Exception:  # noqa: BLE001
        return None


def _set_page_content(pdf: pikepdf.Pdf, page: pikepdf.Page, instrs: list) -> None:
    page.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(instrs))


class _HairlineFixer:
    """Raises stroke widths below ``min_w`` (in points on the page) to ``min_w``.

    For each stroke the width in force is traced back to the instruction that set it: a ``w``
    operator is raised in place, a ``gs`` with ``/LW`` gets a ``w`` right after it, and a width
    inherited at stream start gets a ``w`` prepended (pages, tiling patterns and annotation
    appearances, which all start from the default state). A form XObject inherits the width of
    its caller, so a too-thin inherited width is fixed at the call site by wrapping the ``Do`` in
    ``q <w> w ... Q``. Forms and patterns are analysed at every invocation and rewritten once at
    the end, so the smallest scale they are drawn at decides the new width.
    """

    def __init__(self, pdf: pikepdf.Pdf, min_w: float) -> None:
        self.pdf, self.min_w = pdf, min_w
        self.streams: dict[Any, tuple[Any, list, dict]] = {}  # objgen -> (stream, instrs, need)
        self.bad: set = set()
        self.walks, self.max_walks = 0, 50_000
        self.strokes_fixed = 0
        self.streams_changed = 0
        self.annots_changed = 0
        self.failed: list[str] = []

    def fix_page(self, page: pikepdf.Page) -> None:
        res = _inherited(page.obj, "/Resources")
        instrs = _parse(page)
        if instrs is None:
            self.failed.append("a page content stream could not be parsed")
        else:
            need: dict[tuple, float] = {}
            start = self._scan(instrs, res, _IDENT, 1.0, need, set(), 0)
            if start:
                need[("start", -1)] = max(need.get(("start", -1), 0.0), start)
            if need:
                _set_page_content(self.pdf, page, self._rewrite(instrs, need))
                self.streams_changed += 1
        for annot in _get(page.obj, "/Annots", []):
            aps = _appearance_streams(annot)
            for ap in aps:
                self._stream(ap, _appearance_ctm(annot, ap), 1.0, res, set(), 0, inherit=False)
            self._fix_border(annot)

    def _fix_border(self, annot: Any) -> None:
        """Raise a thin /BS /W or /Border width so a regenerated appearance stays fixed."""
        changed = False
        bs = _get(annot, "/BS")
        w = _f(_get(bs, "/W"), 0) if _is_dict(bs) else 0
        if 0 < w < self.min_w:
            bs.W = _num(self.min_w)
            changed = True
        border = _get(annot, "/Border")
        if isinstance(border, Array) and len(border) >= 3 and 0 < _f(border[2], 0) < self.min_w:
            border[2] = _num(self.min_w)
            changed = True
        self.annots_changed += changed

    def finish(self) -> None:
        """Write every form XObject / pattern / appearance stream that needs wider strokes."""
        for xo, instrs, need in self.streams.values():
            if need:
                xo.write(pikepdf.unparse_content_stream(self._rewrite(instrs, need)))
                self.streams_changed += 1

    def _stream(self, xo: Any, ctm: tuple, lw: float, res: Any, visiting: set, depth: int,
                inherit: bool) -> float:
        """Analyse one invocation of a form/pattern/appearance stream drawn with ``ctm``.

        Returns the width the caller must set before the call (only for inheriting forms).
        """
        k = _key(xo) or ("direct", id(xo))
        if k in visiting or k in self.bad or depth >= 12 or self.walks > self.max_walks:
            return 0.0
        self.walks += 1
        entry = self.streams.get(k)
        if entry is None:
            instrs = _parse(xo)
            if instrs is None:
                self.bad.add(k)
                self.failed.append("a form XObject or pattern could not be parsed")
                return 0.0
            entry = self.streams[k] = (xo, instrs, {})
        start = self._scan(entry[1], _get(xo, "/Resources", res), ctm, lw if inherit else 1.0, entry[2],
                           visiting | {k}, depth + 1)
        if start and not inherit:
            entry[2][("start", -1)] = max(entry[2].get(("start", -1), 0.0), start)
            return 0.0
        return start

    def _scan(self, instrs: list, res: Any, ctm0: tuple, lw0: float, need: dict, visiting: set,
              depth: int) -> float:
        """Record required widths in ``need``; return the width needed for the inherited state."""
        stack: list[tuple] = []
        ctm, lw, src = ctm0, lw0, ("start", -1)
        start_need = 0.0

        def require(source: tuple, width: float) -> None:
            nonlocal start_need
            if source == ("start", -1):
                start_need = max(start_need, width)
            else:
                need[source] = max(need.get(source, 0.0), width)

        for idx, ins in enumerate(instrs):
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                continue
            op, a = str(ins.operator), ins.operands
            if op == "q":
                stack.append((ctm, lw, src))
            elif op == "Q":
                if stack:
                    ctm, lw, src = stack.pop()
            elif op == "cm" and len(a) == 6:
                ctm = _mul(tuple(_f(v) for v in a), ctm)
            elif op == "w" and a:
                lw, src = _f(a[0], lw), ("w", idx)
            elif op == "gs" and a:
                g = _get(_get(res, "/ExtGState"), str(a[0]))
                if _get(g, "/LW") is not None:
                    lw, src = _f(g["/LW"], lw), ("gs", idx)
            elif op in _STROKE_OPS:
                sc = _scale(ctm)
                if sc > 0 and lw * sc < self.min_w - 1e-9:
                    require(src, self.min_w / sc)
                    self.strokes_fixed += 1
            elif op in ("scn", "SCN") and a and isinstance(a[-1], Name):
                pat = _get(_get(res, "/Pattern"), str(a[-1]))
                if isinstance(pat, pikepdf.Stream) and int(_f(_get(pat, "/PatternType"), 1)) == 1:
                    self._stream(pat, _matrix(_get(pat, "/Matrix", _IDENT)), 1.0, res, visiting, depth,
                                 inherit=False)
            elif op == "Do" and a:
                xo = _get(_get(res, "/XObject"), str(a[0]))
                if isinstance(xo, pikepdf.Stream) and _name(_get(xo, "/Subtype", "")) == "Form":
                    fctm = _mul(_matrix(_get(xo, "/Matrix", _IDENT)), ctm)
                    want = self._stream(xo, fctm, lw, res, visiting, depth, inherit=True)
                    if want and lw < want - 1e-9:
                        need[("do", idx)] = max(need.get(("do", idx), 0.0), want)
        return start_need

    @staticmethod
    def _rewrite(instrs: list, need: dict) -> list:
        out: list = []
        if ("start", -1) in need:
            out.append(([_num(need[("start", -1)])], Operator("w")))
        for idx, ins in enumerate(instrs):
            if ("w", idx) in need:
                out.append(([_num(max(_f(ins.operands[0]), need[("w", idx)]))], Operator("w")))
                continue
            if ("do", idx) in need:
                out.extend([([], Operator("q")), ([_num(need[("do", idx)])], Operator("w")), ins,
                            ([], Operator("Q"))])
                continue
            out.append(ins)
            if ("gs", idx) in need:
                out.append(([_num(need[("gs", idx)])], Operator("w")))
        return out


def _strip_js_action(action: Any, depth: int = 0) -> Any:
    """The action with JavaScript removed from it and its /Next chain; None if nothing is left."""
    if depth > 16:
        return action
    if isinstance(action, Array):
        kept = [x for x in (_strip_js_action(a, depth + 1) for a in action) if x is not None]
        return Array(kept) if kept else None
    if not _is_dict(action):
        return action
    nxt = _get(action, "/Next")
    if nxt is not None:
        cleaned = _strip_js_action(nxt, depth + 1)
        if cleaned is None:
            del action["/Next"]
        else:
            action.Next = cleaned
    if _name(_get(action, "/S", "")) == "JavaScript":
        return _get(action, "/Next")
    return action


def _strip_aa(holder: Any) -> int:
    aa = _get(holder, "/AA")
    if not _is_dict(aa):
        return 0
    removed = 0
    for k in list(aa.keys()):
        if _action_has_js(aa[k]):
            cleaned = _strip_js_action(aa[k])
            if cleaned is None:
                del aa[k]
            else:
                aa[k] = cleaned
            removed += 1
    if len(aa.keys()) == 0:
        del holder["/AA"]
    return removed


def _remove_js(pdf: pikepdf.Pdf) -> int:
    root, n = pdf.Root, 0
    names = _get(root, "/Names")
    if _get(names, "/JavaScript") is not None:
        n += max(1, _name_tree_count(names.JavaScript))
        del names["/JavaScript"]
    oa = _get(root, "/OpenAction")
    if _action_has_js(oa):
        cleaned = _strip_js_action(oa)
        if cleaned is None:
            del root["/OpenAction"]
        else:
            root.OpenAction = cleaned
        n += 1
    n += _strip_aa(root)
    for page in pdf.pages:
        n += _strip_aa(page.obj)
        for annot in _get(page.obj, "/Annots", []):
            a = _get(annot, "/A")
            if _action_has_js(a):
                cleaned = _strip_js_action(a)
                if cleaned is None:
                    del annot["/A"]
                else:
                    annot.A = cleaned
                n += 1
            n += _strip_aa(annot)
    for f in _iter_fields(_get(root, "/AcroForm")):
        n += _strip_aa(f)
    for item in _iter_outlines(root):
        a = _get(item, "/A")
        if _action_has_js(a):
            cleaned = _strip_js_action(a)
            if cleaned is None:
                del item["/A"]
            else:
                item.A = cleaned
            n += 1
    return n


def _remove_annots(pdf: pikepdf.Pdf, idx: list[int], keep_links: bool) -> int:
    n = 0
    for i in idx:
        po = pdf.pages[i].obj
        annots = _get(po, "/Annots")
        if not isinstance(annots, Array):
            continue
        keep = []
        for a in annots:
            sub = _name(_get(a, "/Subtype", ""))
            if sub == "Widget" or (keep_links and sub == "Link"):
                keep.append(a)
            else:
                n += sub != "Popup"
        if keep:
            po.Annots = Array(keep)
        else:
            del po["/Annots"]
    return n


def _oc_visible(oc: Any, off: set, depth: int = 0) -> bool:
    """Default visibility of an OCG or OCMD (policy /P or visibility expression /VE)."""
    if depth > 16 or not _is_dict(oc):
        return True
    if _name(_get(oc, "/Type", "")) == "OCG" or (_get(oc, "/Name") is not None and _get(oc, "/OCGs") is None):
        return _key(oc) not in off
    ve = _get(oc, "/VE")
    if isinstance(ve, Array):
        return _ve(ve, off, depth + 1)
    groups = _get(oc, "/OCGs")
    groups = list(groups) if isinstance(groups, Array) else ([groups] if groups is not None else [])
    if not groups:
        return True
    states = [_key(g) not in off for g in groups]
    policy = _name(_get(oc, "/P", "AnyOn"))
    return {"AllOn": all(states), "AnyOff": not all(states), "AllOff": not any(states)}.get(policy, any(states))


def _ve(expr: Any, off: set, depth: int) -> bool:
    if depth > 16:
        return True
    if not isinstance(expr, Array):
        return _key(expr) not in off if _is_dict(expr) else True
    if not len(expr):
        return True
    op = _name(expr[0])
    vals = [_ve(e, off, depth + 1) for e in list(expr)[1:]]
    if op == "Not":
        return not vals[0] if vals else True
    if op == "And":
        return all(vals)
    return any(vals)


class _HiddenRemover:
    """Deletes content in OFF optional-content sections and the hidden layers themselves."""

    def __init__(self, pdf: pikepdf.Pdf, off: set) -> None:
        self.pdf, self.off = pdf, off
        self.done: set = set()
        self.removed = 0

    def _hidden(self, res: Any, operands: list) -> bool:
        if len(operands) < 2 or _name(operands[0]) != "OC":
            return False
        prop = operands[1]
        if isinstance(prop, Name):
            prop = _get(_get(res, "/Properties"), str(prop))
        return not _oc_visible(prop, self.off)

    def process(self, instrs: list, res: Any, depth: int = 0) -> list | None:
        out: list = []
        skip = 0
        changed = False
        for ins in instrs:
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                if not skip:
                    out.append(ins)
                continue
            op = str(ins.operator)
            if skip:
                if op in ("BDC", "BMC"):
                    skip += 1
                elif op == "EMC":
                    skip -= 1
                continue
            if op == "BDC" and self._hidden(res, list(ins.operands)):
                skip, changed = 1, True
                self.removed += 1
                continue
            if op == "Do" and ins.operands:
                xo = _get(_get(res, "/XObject"), str(ins.operands[0]))
                if isinstance(xo, pikepdf.Stream):
                    if _get(xo, "/OC") is not None and not _oc_visible(xo["/OC"], self.off):
                        changed = True
                        self.removed += 1
                        continue
                    if _name(_get(xo, "/Subtype", "")) == "Form" and _key(xo) not in self.done and depth < 12:
                        self.done.add(_key(xo))
                        sub = _parse(xo)
                        if sub is not None:
                            new = self.process(sub, _get(xo, "/Resources", res), depth + 1)
                            if new is not None:
                                xo.write(pikepdf.unparse_content_stream(new))
            out.append(ins)
        return out if changed else None


def _remove_hidden_layers(pdf: pikepdf.Pdf, idx: list[int], all_pages: bool) -> tuple[int, int]:
    ocgs, off = _ocg_off(pdf)
    if not off:
        return 0, 0
    rm = _HiddenRemover(pdf, off)
    for i in idx:
        page = pdf.pages[i]
        instrs = _parse(page)
        if instrs is not None:
            new = rm.process(instrs, _inherited(page.obj, "/Resources"))
            if new is not None:
                _set_page_content(pdf, page, new)
        annots = _get(page.obj, "/Annots")
        if isinstance(annots, Array):
            keep = [a for a in annots if _get(a, "/OC") is None or _oc_visible(a["/OC"], off)]
            if len(keep) != len(annots):
                rm.removed += len(annots) - len(keep)
                page.obj.Annots = Array(keep)
    layers = 0
    if all_pages:
        ocp = pdf.Root.OCProperties

        def prune(arr: Any) -> Array:
            res = []
            for x in arr:
                if isinstance(x, Array):
                    res.append(prune(x))
                elif _key(x) not in off:
                    res.append(x)
            return Array(res)

        ocp.OCGs = Array([o for o in ocp.OCGs if _key(o) not in off])
        layers = len(off)
        configs = [ocp.D] + list(_get(ocp, "/Configs", []))
        for cfg in configs:
            for k in ("/ON", "/OFF", "/Locked", "/Order", "/RBGroups"):
                if _get(cfg, k) is not None:
                    cfg[k] = prune(cfg[k])
            for usage in _get(cfg, "/AS", []):
                if _get(usage, "/OCGs") is not None:
                    usage.OCGs = prune(usage.OCGs)
        if not len(ocp.OCGs):
            del pdf.Root["/OCProperties"]
    return rm.removed, layers


def _icc_profile(kind: str) -> tuple[bytes, int, str, str] | None:
    """(ICC bytes, components, condition identifier, info) or None when not configured."""
    if kind == "sRGB":
        from PIL import ImageCms

        data = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        return data, 3, "sRGB IEC61966-2.1", "sRGB IEC61966-2.1"
    path = pfsettings.icc_fogra39
    if not path or not Path(path).is_file():
        return None
    return Path(path).read_bytes(), 4, "FOGRA39", "Coated FOGRA39 (ISO 12647-2:2004)"


def _set_output_intent(pdf: pikepdf.Pdf, kind: str, subtype: str) -> None:
    prof = _icc_profile(kind)
    assert prof is not None
    data, n, ident, info = prof
    stream = pdf.make_stream(data)
    stream.N = n
    intent = pdf.make_indirect(Dictionary(
        Type=Name.OutputIntent, S=Name("/" + subtype), OutputConditionIdentifier=pikepdf.String(ident),
        OutputCondition=pikepdf.String(info), Info=pikepdf.String(info),
        RegistryName=pikepdf.String("http://www.color.org"), DestOutputProfile=stream,
    ))
    existing = [oi for oi in _get(pdf.Root, "/OutputIntents", []) if _name(_get(oi, "/S", "")) != subtype]
    pdf.Root.OutputIntents = Array([*existing, intent])


class _OverprintFixer:
    """Switches overprint off for white objects and/or on for small pure-black text.

    Around each affected painting operation an ExtGState that sets ``/OP``/``/op`` is applied, and one
    restoring the overprint state in force is applied straight after (``gs`` is allowed inside text
    objects; for paths it goes before the path construction starts). Forms are rewritten once each.
    """

    def __init__(self, pdf: pikepdf.Pdf, white: bool, black_text: bool, max_size: float) -> None:
        self.pdf, self.white, self.black_text, self.max_size = pdf, white, black_text, max_size
        self.done: set = set()
        self.cs_cache: dict = {}
        self.white_fixed = self.black_fixed = 0
        self._gs: dict[tuple, Any] = {}

    def _gs_name(self, res: Any, op_fill: bool, op_stroke: bool, opm: bool) -> Name:
        key = (op_fill, op_stroke, opm)
        if key not in self._gs:
            d = Dictionary(Type=Name.ExtGState, OP=op_stroke, op=op_fill)
            if opm:
                d.OPM = 1
            self._gs[key] = self.pdf.make_indirect(d)
        egs = _get(res, "/ExtGState")
        if not _is_dict(egs):
            res.ExtGState = egs = Dictionary()
        name = f"/FolioOP{int(op_fill)}{int(op_stroke)}{int(opm)}"
        egs[name] = self._gs[key]
        return Name(name)

    def process(self, instrs: list, res: Any, depth: int = 0) -> tuple[list, bool]:
        out: list = []
        changed = False
        st = _GState()
        stack: list[_GState] = []
        path_start: int | None = None
        tm = tlm = _IDENT
        for ins in instrs:
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                out.append(ins)
                continue
            op, a = str(ins.operator), ins.operands
            if op == "q":
                stack.append(replace(st))
            elif op == "Q" and stack:
                st = stack.pop()
            elif op == "cm" and len(a) == 6:
                st.ctm = _mul(tuple(_f(v) for v in a), st.ctm)
            elif op == "gs" and a:
                gsd = _get(_get(res, "/ExtGState"), str(a[0]))
                big, small = _get(gsd, "/OP"), _get(gsd, "/op")
                if isinstance(big, bool):
                    st.op_stroke = big
                    if not isinstance(small, bool):
                        st.op_fill = big
                if isinstance(small, bool):
                    st.op_fill = small
            elif op in ("g", "rg", "k", "G", "RG", "K"):
                cs = {"g": GRAY, "rg": RGB, "k": CMYK}[op.lower()]
                vals = tuple(_f(v) for v in a)
                if op.islower():
                    st.fill, st.fill_vals = cs, vals
                else:
                    st.stroke, st.stroke_vals = cs, vals
            elif op in ("cs", "CS") and a:
                cs = _resolve_cs(a[0], res, self.cs_cache)
                initial = (0.0, 0.0, 0.0, 1.0) if cs.model == "cmyk" else ((1.0,) if cs.model == "spot" else (0.0,))
                if op == "cs":
                    st.fill, st.fill_vals = cs, initial
                else:
                    st.stroke, st.stroke_vals = cs, initial
            elif op in ("sc", "SC", "scn", "SCN") and a and not isinstance(a[-1], Name):
                if op.islower():
                    st.fill_vals = tuple(_f(v) for v in a)
                else:
                    st.stroke_vals = tuple(_f(v) for v in a)
            elif op in ("m", "l", "c", "v", "y", "h", "re"):
                if path_start is None:
                    path_start = len(out)
            elif op in _PAINT_OPS:
                start, path_start = path_start, None
                if self.white and op != "n" and start is not None:
                    white_fill = op in _FILL_OPS and st.op_fill and _is_white_value(st.fill, st.fill_vals)
                    white_stroke = op in _STROKE_OPS and st.op_stroke and _is_white_value(st.stroke, st.stroke_vals)
                    if white_fill or white_stroke:
                        off = self._gs_name(res, st.op_fill and not white_fill, st.op_stroke and not white_stroke,
                                            False)
                        back = self._gs_name(res, st.op_fill, st.op_stroke, False)
                        out.insert(start, ([off], Operator("gs")))
                        out.append(ins)
                        out.append(([back], Operator("gs")))
                        self.white_fixed += 1
                        changed = True
                        continue
            elif op == "BT":
                tm = tlm = _IDENT
            elif op == "Tf" and len(a) >= 2:
                st.fs = _f(a[1])
            elif op in ("Td", "TD") and len(a) >= 2:
                tlm = _mul((1, 0, 0, 1, _f(a[0]), _f(a[1])), tlm)
                tm = tlm
            elif op == "Tm" and len(a) == 6:
                tlm = tm = tuple(_f(v) for v in a)
            elif op == "Tr" and a:
                st.tr = int(_f(a[0], 0))
            elif op in _TEXT_SHOW:
                fill_text = st.tr in (0, 2, 4, 6)
                if self.white and st.op_fill and fill_text and _is_white_value(st.fill, st.fill_vals):
                    out += [([self._gs_name(res, False, st.op_stroke, False)], Operator("gs")), ins,
                            ([self._gs_name(res, st.op_fill, st.op_stroke, False)], Operator("gs"))]
                    self.white_fixed += 1
                    changed = True
                    continue
                trm = _mul(tm, st.ctm)
                size = abs(st.fs) * math.sqrt(abs(trm[0] * trm[3] - trm[1] * trm[2]))
                black = (st.fill.model == "cmyk" and not st.fill.spots and len(st.fill_vals) >= 4
                         and st.fill_vals[3] >= 0.999 and max(st.fill_vals[:3]) <= 0.001) or (
                    st.fill.family == "DeviceGray" and st.fill_vals and st.fill_vals[0] <= 0.001)
                if self.black_text and fill_text and black and not st.op_fill and size <= self.max_size:
                    out += [([self._gs_name(res, True, st.op_stroke, True)], Operator("gs")), ins,
                            ([self._gs_name(res, st.op_fill, st.op_stroke, False)], Operator("gs"))]
                    self.black_fixed += 1
                    changed = True
                    continue
            elif op == "Do" and a and depth < 12:
                xo = _get(_get(res, "/XObject"), str(a[0]))
                if isinstance(xo, pikepdf.Stream) and _name(_get(xo, "/Subtype", "")) == "Form" and \
                        _key(xo) not in self.done:
                    self.done.add(_key(xo))
                    sub = _parse(xo)
                    if sub is not None:
                        fres = _get(xo, "/Resources")
                        if not _is_dict(fres):
                            xo.Resources = fres = Dictionary({k: res[k] for k in res.keys()}) if _is_dict(res) \
                                else Dictionary()
                        new, ch = self.process(sub, fres, depth + 1)
                        if ch:
                            xo.write(pikepdf.unparse_content_stream(new))
            out.append(ins)
        return out, changed

    def page(self, page: pikepdf.Page) -> None:
        instrs = _parse(page)
        if instrs is None:
            return
        res = _inherited(page.obj, "/Resources")
        if not _is_dict(res):
            page.obj.Resources = res = Dictionary()
        elif "/Resources" not in page.obj:
            page.obj.Resources = res = Dictionary({k: res[k] for k in res.keys()})
        new, changed = self.process(instrs, res)
        if changed:
            _set_page_content(self.pdf, page, new)


def _remove_embedded_files(pdf: pikepdf.Pdf) -> int:
    n = 0
    names = _get(pdf.Root, "/Names")
    ef = _get(names, "/EmbeddedFiles")
    if ef is not None:
        n += max(_name_tree_count(ef), 1)
        del names["/EmbeddedFiles"]
    for key in ("/AF",):
        if key in pdf.Root:
            del pdf.Root[key]
    for page in pdf.pages:
        annots = _get(page.obj, "/Annots")
        if isinstance(annots, Array):
            keep = [a for a in annots if _name(_get(a, "/Subtype", "")) != "FileAttachment"]
            if len(keep) != len(annots):
                n += len(annots) - len(keep)
                page.obj.Annots = Array(keep)
        if "/AF" in page.obj:
            del page.obj["/AF"]
    return n


def _remove_metadata(pdf: pikepdf.Pdf) -> int:
    n = 0
    if "/Metadata" in pdf.Root:
        del pdf.Root["/Metadata"]
        n += 1
    info = pdf.trailer.get("/Info")
    if info is not None:
        n += len(list(info.keys()))
        del pdf.trailer["/Info"]
    for o in pdf.objects:
        if isinstance(o, Dictionary | pikepdf.Stream):
            for key in ("/Metadata", "/PieceInfo"):
                if key in o:
                    del o[key]
                    n += 1
    return n


def _pdfx_intent(name: str) -> tuple[Any, dict[str, str], list[str]]:
    """IccProfile + identification for convert_to_pdfx; generic CMYK when FOGRA39/SWOP is not installed."""
    from . import standards

    if name == "sRGB":
        return standards.srgb_profile(), dict(standards.INTENT_PRESETS["sRGB"]), []
    data, label, real = press_icc(name)
    prof = standards.parse_icc(data)
    if real:
        return prof, dict(standards.INTENT_PRESETS[name]), []
    prof.description = prof.description or label
    return prof, {"identifier": "Custom", "condition": label, "info": label, "registry": ""}, [
        f"No {name} ICC profile is installed (FOLIO_ICC_DIR), so the PDF/X output intent uses the generic CMYK "
        "profile; replace it with your printer's profile before delivery."]


# ---- ICC profiles: bundled-or-generated ----------------------------------------------------------------------


def _s15(v: float) -> bytes:
    return struct.pack(">i", int(round(v * 65536)))


def _icc_tag_desc(text: str) -> bytes:
    a = text.encode("ascii", "replace") + b"\0"
    return b"desc\0\0\0\0" + struct.pack(">I", len(a)) + a + struct.pack(">IIHB", 0, 0, 0, 0) + b"\0" * 67


def _icc_tag_text(text: str) -> bytes:
    return b"text\0\0\0\0" + text.encode("ascii", "replace") + b"\0"


def _icc_tag_xyz(x: float, y: float, z: float) -> bytes:
    return b"XYZ \0\0\0\0" + _s15(x) + _s15(y) + _s15(z)


def _icc_lut16(inp: int, out: int, grid: int, clut: Any) -> bytes:
    head = b"mft2\0\0\0\0" + struct.pack(">BBBB", inp, out, grid, 0)
    head += b"".join(_s15(v) for v in (1, 0, 0, 0, 1, 0, 0, 0, 1)) + struct.pack(">HH", 2, 2)
    return head + struct.pack(">HH", 0, 65535) * inp + clut.astype(">u2").tobytes() + struct.pack(">HH", 0, 65535) * out


def _icc_build(cls: bytes, space: bytes, pcs: bytes, tags: list[tuple[str, bytes]]) -> bytes:
    entries, data = [], b""
    offset = 128 + 4 + 12 * len(tags)
    for sig, body in tags:
        while (offset + len(data)) % 4:
            data += b"\0"
        entries.append((sig, offset + len(data), len(body)))
        data += body
    while len(data) % 4:
        data += b"\0"
    hdr = struct.pack(">I", offset + len(data)) + b"lcms" + struct.pack(">I", 0x02100000) + cls + space + pcs
    hdr += struct.pack(">6H", 2026, 1, 1, 0, 0, 0) + b"acsp" + b"MSFT" + b"\0" * 20
    hdr += struct.pack(">I", 0) + _s15(0.9642) + _s15(1.0) + _s15(0.8249) + b"lcms"
    hdr += b"\0" * (128 - len(hdr))
    table = struct.pack(">I", len(tags)) + b"".join(s.encode() + struct.pack(">II", o, n) for s, o, n in entries)
    return hdr + table + data


_ICC_CACHE: dict[str, bytes] = {}
_PAPER_FLOOR = 0.06  # darkest printable value (paper and ink density) in the generic CMYK model


def generic_cmyk_icc() -> bytes:
    """A generated CMYK output profile (lut16 A2B0/B2A0 through sRGB, 320% total ink, GCR black).

    Used when no FOGRA39/SWOP profile is installed. It is a plausible coated-paper model, not a
    characterised printing condition; install FOGRA39 (FOLIO_ICC_FOGRA39 or FOLIO_ICC_DIR) for press.
    """
    if "cmyk" in _ICC_CACHE:
        return _ICC_CACHE["cmyk"]
    import numpy as np
    from PIL import Image, ImageCms

    srgb, lab = ImageCms.createProfile("sRGB"), ImageCms.createProfile("LAB")
    to_lab = ImageCms.buildTransform(srgb, lab, "RGB", "LAB")
    to_rgb = ImageCms.buildTransform(lab, srgb, "LAB", "RGB")
    g = 9
    lin = np.linspace(0, 1, g)
    C, M, Y, K = (a.ravel() for a in np.meshgrid(lin, lin, lin, lin, indexing="ij"))
    r = (1 - np.minimum(1, C + 0.08 * M)) * (1 - K)
    gg = (1 - np.minimum(1, M + 0.12 * C + 0.05 * Y)) * (1 - K)
    b = (1 - np.minimum(1, Y + 0.1 * M + 0.05 * C)) * (1 - K)
    rgb = np.stack([_PAPER_FLOOR + (1 - _PAPER_FLOOR) * v for v in (r, gg, b)], -1)
    img = Image.fromarray((np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8).reshape(1, -1, 3), "RGB")
    labv = np.asarray(ImageCms.applyTransform(img, to_lab)).reshape(-1, 3).astype(np.float64)
    a_, b_ = np.where(labv[:, 1] > 127, labv[:, 1] - 256, labv[:, 1]), np.where(labv[:, 2] > 127, labv[:, 2] - 256,
                                                                                    labv[:, 2])
    enc = np.stack([labv[:, 0] / 255 * 65280, (a_ + 128) * 256, (b_ + 128) * 256], -1)
    a2b = np.clip(enc + 0.5, 0, 65535).astype(np.uint16)
    g2 = 17
    idx = np.linspace(0, 65535, g2)
    Li, ai, bi = (x.ravel() for x in np.meshgrid(idx, idx, idx, indexing="ij"))
    Lv, av, bv = np.clip(Li / 65280 * 100, 0, 100), ai / 256 - 128, bi / 256 - 128
    lab8 = np.stack([Lv / 100 * 255, np.where(av < 0, av + 256, av), np.where(bv < 0, bv + 256, bv)], -1)
    limg = Image.fromarray(np.clip(lab8 + 0.5, 0, 255).astype(np.uint8).reshape(1, -1, 3), "LAB")
    rgb2 = np.asarray(ImageCms.applyTransform(limg, to_rgb)).reshape(-1, 3) / 255.0
    rgb2 = np.clip((rgb2 - _PAPER_FLOOR) / (1 - _PAPER_FLOOR), 0, 1)
    k = 1 - rgb2.max(axis=1)
    d = np.where(k < 1, 1 - k, 1)
    c, m, y = ((1 - rgb2[:, j] - k) / d for j in range(3))
    tot = c + m + y
    scale = np.where(tot + k > 3.2, (3.2 - k) / np.maximum(tot, 1e-6), 1)
    b2a = (np.clip(np.stack([c * scale, m * scale, y * scale, k], -1), 0, 1) * 65535 + 0.5).astype(np.uint16)
    tags = [("desc", _icc_tag_desc("AM PDF Editor Generic CMYK (coated, 320% TAC)")),
            ("cprt", _icc_tag_text("No copyright, generated by AM PDF Editor")),
            ("wtpt", _icc_tag_xyz(0.9642, 1.0, 0.8249)), ("A2B0", _icc_lut16(4, 3, g, a2b)),
            ("B2A0", _icc_lut16(3, 4, g2, b2a)), ("A2B1", _icc_lut16(4, 3, g, a2b)),
            ("B2A1", _icc_lut16(3, 4, g2, b2a))]
    _ICC_CACHE["cmyk"] = _icc_build(b"prtr", b"CMYK", b"Lab ", tags)
    return _ICC_CACHE["cmyk"]


def gray22_icc() -> bytes:
    """Gray Gamma 2.2 (a D50 grey profile with a 2.2 tone curve)."""
    if "gray" not in _ICC_CACHE:
        tags = [("desc", _icc_tag_desc("AM PDF Editor Gray Gamma 2.2")), ("cprt", _icc_tag_text("No copyright")),
                ("wtpt", _icc_tag_xyz(0.9642, 1.0, 0.8249)),
                ("kTRC", b"curv\0\0\0\0" + struct.pack(">IH", 1, int(round(2.2 * 256))))]
        _ICC_CACHE["gray"] = _icc_build(b"mntr", b"GRAY", b"XYZ ", tags)
    return _ICC_CACHE["gray"]


def srgb_icc() -> bytes:
    if "srgb" not in _ICC_CACHE:
        from PIL import ImageCms

        _ICC_CACHE["srgb"] = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    return _ICC_CACHE["srgb"]


def press_icc(name: str) -> tuple[bytes, str, bool]:
    """(profile bytes, label, is_real) for FOGRA39 or SWOP: the installed profile, else generic CMYK."""
    from . import standards

    path = standards._find_icc_file(name)
    if path is None and name == "FOGRA39" and pfsettings.icc_fogra39 and Path(pfsettings.icc_fogra39).is_file():
        path = Path(pfsettings.icc_fogra39)
    if path is not None:
        return path.read_bytes(), name, True
    return generic_cmyk_icc(), "AM PDF Editor Generic CMYK", False


# ---- native colour conversion --------------------------------------------------------------------------------

_INTENTS = {"perceptual": 0, "relative": 1, "saturation": 2, "absolute": 3}
_MODEL_MODE = {"gray": "L", "rgb": "RGB", "cmyk": "CMYK"}
_TARGET_NAME = {"gray": Name.DeviceGray, "rgb": Name.DeviceRGB, "cmyk": Name.DeviceCMYK}
_SET_OPS = {"gray": ("g", "G"), "rgb": ("rg", "RG"), "cmyk": ("k", "K")}


class _Cms:
    """Colour transforms from the device spaces to one destination profile (PIL.ImageCms / LittleCMS)."""

    def __init__(self, target: str, dest: bytes, intent: str, preserve_black: bool, cmyk_source: bytes) -> None:
        from PIL import ImageCms

        self.target, self.preserve_black = target, preserve_black
        self.intent = _INTENTS.get(intent, 1)
        self.dest = ImageCms.ImageCmsProfile(io.BytesIO(dest))
        self.src = {"rgb": ImageCms.ImageCmsProfile(io.BytesIO(srgb_icc())),
                    "gray": ImageCms.ImageCmsProfile(io.BytesIO(gray22_icc())),
                    "cmyk": ImageCms.ImageCmsProfile(io.BytesIO(cmyk_source))}
        self._tx: dict[str, Any] = {}
        self._cache: dict[tuple, tuple[float, ...]] = {}

    def transform(self, model: str) -> Any:
        from PIL import ImageCms

        if model not in self._tx:
            self._tx[model] = ImageCms.buildTransform(self.src[model], self.dest, _MODEL_MODE[model],
                                                      _MODEL_MODE[self.target], renderingIntent=self.intent)
        return self._tx[model]

    @staticmethod
    def is_black(model: str, vals: tuple[float, ...]) -> bool:
        if model == "gray":
            return vals[0] <= 0.001
        if model == "rgb":
            return max(vals[:3]) <= 0.001
        if model == "cmyk":
            return vals[3] >= 0.999 and max(vals[:3]) <= 0.001
        return False

    def black(self) -> tuple[float, ...]:
        return {"gray": (0.0,), "rgb": (0.0, 0.0, 0.0), "cmyk": (0.0, 0.0, 0.0, 1.0)}[self.target]

    def color(self, model: str, vals: tuple[float, ...]) -> tuple[float, ...]:
        from PIL import Image, ImageCms

        n = {"gray": 1, "rgb": 3, "cmyk": 4}[model]
        vals = tuple(min(1.0, max(0.0, _f(v))) for v in (tuple(vals) + (0.0,) * n)[:n])
        if self.preserve_black and self.is_black(model, vals):
            return self.black()
        key = (model, tuple(round(v, 4) for v in vals))
        if key not in self._cache:
            px = tuple(int(round(v * 255)) for v in vals)
            img = Image.new(_MODEL_MODE[model], (1, 1), px[0] if n == 1 else px)
            out = ImageCms.applyTransform(img, self.transform(model)).getpixel((0, 0))
            out = (out,) if isinstance(out, int) else tuple(out)
            self._cache[key] = tuple(round(v / 255.0, 4) for v in out)
        return self._cache[key]

    def image(self, img: Any, model: str) -> Any:
        from PIL import ImageCms

        return ImageCms.applyTransform(img.convert(_MODEL_MODE[model]), self.transform(model))


@dataclass(frozen=True)
class _Side:
    kind: str
    csobj: Any
    orig: list
    conv: list | None
    cs_converted: bool


@dataclass
class _ConvOpts:
    target: str
    text: bool = True
    vector: bool = True
    images: bool = True
    shadings: bool = True
    spots_to_process: bool = False
    raster_dpi: int = 150


class _NativeConverter:
    """Rewrites colour operators, images and shadings of pages (and their forms, patterns and annotation
    appearances) into the destination colour space."""

    def __init__(self, pdf: pikepdf.Pdf, cms: _Cms, opts: _ConvOpts, mdoc: pymupdf.Document | None) -> None:
        self.pdf, self.cms, self.o, self.mdoc = pdf, cms, opts, mdoc
        self.done: set = set()
        self.cs_cache: dict = {}
        self.stats = Counter()
        self.warnings: list[str] = []
        self.page_index = 0

    # -- colour spaces --
    def _cs_info(self, obj: Any, res: Any) -> tuple[str, Any]:
        """('gray'|'rgb'|'cmyk'|'spot'|'pattern'|'other', colour-space object)."""
        if isinstance(obj, Name):
            n = str(obj)
            if n in ("/DeviceGray", "/G"):
                return "gray", obj
            if n in ("/DeviceRGB", "/RGB"):
                return "rgb", obj
            if n in ("/DeviceCMYK", "/CMYK"):
                return "cmyk", obj
            if n == "/Pattern":
                return "pattern", obj
            sub = _get(_get(res, "/ColorSpace"), n)
            if sub is None or (isinstance(sub, Name) and str(sub) == n):
                return "other", obj
            return self._cs_info(sub, res)
        if isinstance(obj, Array) and len(obj):
            fam = _name(obj[0])
            if fam == "ICCBased":
                n = int(_f(_get(obj[1], "/N"), 3)) if len(obj) > 1 else 3
                return {1: "gray", 3: "rgb", 4: "cmyk"}.get(n, "other"), obj
            if fam in ("CalRGB", "CalGray"):
                return ("rgb" if fam == "CalRGB" else "gray"), obj
            if fam in ("Separation", "DeviceN"):
                return "spot", obj
            if fam == "Pattern":
                return "pattern", obj
            if fam in ("DeviceGray", "DeviceRGB", "DeviceCMYK"):
                return self._cs_info(Name("/" + fam), res)
        return "other", obj

    def _spot_to_model(self, cs: Any, vals: tuple) -> tuple[str, tuple] | None:
        from .production import _cs_family, make_function

        try:
            fn = make_function(cs[3])
            alt_family, n = _cs_family(cs[2])
            out = tuple(fn(list(vals)))
        except Exception:  # noqa: BLE001
            return None
        model = {1: "gray", 3: "rgb", 4: "cmyk"}.get(n)
        return (model, out) if model else None

    # -- operators --
    def _set_ops(self, model: str, vals: tuple, stroke: bool) -> list:
        op = _SET_OPS[self.cms.target][1 if stroke else 0]
        return [([_num(v) for v in vals], Operator(op))]

    def _convert_set(self, kind: str, cs: Any, vals: tuple, stroke: bool) -> list | None:
        """Converted colour-setting instructions, or None to keep the original."""
        if kind in ("gray", "rgb", "cmyk"):
            if kind == self.cms.target and isinstance(cs, Name):
                return None
            self.stats["colors"] += 1
            return self._set_ops(kind, self.cms.color(kind, vals), stroke)
        if kind == "spot" and self.o.spots_to_process:
            conv = self._spot_to_model(cs, vals)
            if conv is None:
                return None
            self.stats["spots"] += 1
            return self._set_ops(conv[0], self.cms.color(*conv), stroke)
        return None

    def rewrite(self, instrs: list, res: Any, ctm: tuple, depth: int = 0) -> list:
        """Rewrite one content stream. Each side (fill, stroke) remembers the original colour-setting
        instructions and their converted form, so objects of an unselected type can be painted with their
        original colour (restored before, converted colour re-applied after)."""
        out: list = []
        fill = _Side("gray", Name.DeviceGray, [([0], Operator("g"))], None, False)
        stroke = _Side("gray", Name.DeviceGray, [([0], Operator("G"))], None, False)
        stack: list = []
        path_start: int | None = None
        last_path: tuple | None = None
        clip: tuple | None = None
        target = self.cms.target
        for ins in instrs:
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                self.stats["inline_images"] += 1
                out.append(ins)
                continue
            op, a = str(ins.operator), list(ins.operands)
            is_stroke = op.isupper() or op in ("CS", "SC", "SCN")
            if op == "q":
                stack.append((fill, stroke, ctm, clip))
            elif op == "Q" and stack:
                fill, stroke, ctm, clip = stack.pop()
            elif op == "cm" and len(a) == 6:
                ctm = _mul(tuple(_f(v) for v in a), ctm)
            elif op in ("g", "rg", "k", "G", "RG", "K"):
                kind = {"g": "gray", "rg": "rgb", "k": "cmyk"}[op.lower()]
                conv = self._convert_set(kind, _TARGET_NAME[kind], tuple(_f(v) for v in a), is_stroke)
                side = _Side(kind, _TARGET_NAME[kind], [ins], conv, False)
                if is_stroke:
                    stroke = side
                else:
                    fill = side
                out.extend(conv if conv is not None else [ins])
                continue
            elif op in ("cs", "CS") and a:
                kind, csobj = self._cs_info(a[0], res)
                convert = (kind in ("gray", "rgb", "cmyk") and not (kind == target and isinstance(csobj, Name))) or (
                    kind == "spot" and self.o.spots_to_process)
                conv = [([_TARGET_NAME[target]], Operator(op))] if convert else None
                side = _Side(kind, csobj, [ins], conv, convert)
                if is_stroke:
                    stroke = side
                else:
                    fill = side
                out.extend(conv if conv is not None else [ins])
                continue
            elif op in ("sc", "scn", "SC", "SCN") and a and not isinstance(a[-1], Name):
                side = stroke if is_stroke else fill
                if side.cs_converted:
                    vals = tuple(_f(v) for v in a)
                    setter = self._convert_set(side.kind, side.csobj, vals, is_stroke)
                    if setter is not None:
                        sc = (setter[0][0], Operator("SC" if is_stroke else "sc"))
                        side = _Side(side.kind, side.csobj, [side.orig[0], ins], [side.conv[0], sc], True)
                        if is_stroke:
                            stroke = side
                        else:
                            fill = side
                        out.append(sc)
                        continue
                side = _Side(side.kind, side.csobj, [side.orig[0], ins], None if not side.conv else
                             [side.conv[0], ins], side.cs_converted)
                if is_stroke:
                    stroke = side
                else:
                    fill = side
            elif op in ("scn", "SCN") and a and isinstance(a[-1], Name):
                self._pattern(_get(_get(res, "/Pattern"), str(a[-1])), res, depth)
            elif op in ("m", "l", "c", "v", "y", "h", "re"):
                if path_start is None:
                    path_start = len(out)
                if op == "re" and len(a) == 4:
                    x, y, w, h = (_f(v) for v in a)
                    pts = [_apply(ctm, px, py) for px, py in ((x, y), (x + w, y), (x, y + h), (x + w, y + h))]
                    last_path = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts),
                                 max(p[1] for p in pts))
            elif op in ("W", "W*"):
                if last_path is not None:
                    clip = last_path
            elif op in _PAINT_OPS:
                start, path_start, last_path = path_start, None, None
                if not self.o.vector and op != "n" and start is not None:
                    restore = (fill.orig if op in _FILL_OPS and fill.conv else []) + (
                        stroke.orig if op in _STROKE_OPS and stroke.conv else [])
                    reapply = (fill.conv if op in _FILL_OPS and fill.conv else []) + (
                        stroke.conv if op in _STROKE_OPS and stroke.conv else [])
                    if restore:
                        out[start:start] = restore
                        out.append(ins)
                        out.extend(reapply)
                        continue
            elif op in _TEXT_SHOW and not self.o.text and (fill.conv or stroke.conv):
                out.extend((fill.orig if fill.conv else []) + (stroke.orig if stroke.conv else []))
                out.append(ins)
                out.extend((fill.conv or []) + (stroke.conv or []))
                continue
            elif op == "sh" and a:
                sh = _get(_get(res, "/Shading"), str(a[0]))
                if self.o.shadings and not self._shading(sh):
                    repl = self._raster_shading(sh, ctm, clip)
                    if repl is not None:
                        out.extend(repl(res))
                        continue
            elif op == "Do" and a:
                xo = _get(_get(res, "/XObject"), str(a[0]))
                if isinstance(xo, pikepdf.Stream):
                    sub = _name(_get(xo, "/Subtype", ""))
                    if sub == "Image" and self.o.images:
                        self._image(xo)
                    elif sub == "Form" and depth < 12:
                        self._form(xo, res, _mul(_matrix(_get(xo, "/Matrix", _IDENT)), ctm), depth + 1)
            out.append(ins)
        return out

    # -- forms, patterns, annotations --
    def _form(self, xo: Any, parent_res: Any, ctm: tuple, depth: int) -> None:
        k = _key(xo)
        if k in self.done:
            return
        self.done.add(k)
        instrs = _parse(xo)
        if instrs is None:
            self.warnings.append("a form XObject could not be parsed and was left unchanged")
            return
        res = _get(xo, "/Resources", parent_res)
        xo.write(pikepdf.unparse_content_stream(self.rewrite(instrs, res, ctm, depth)))
        self.stats["forms"] += 1

    def _pattern(self, pat: Any, res: Any, depth: int) -> None:
        if not _is_dict(pat) or _key(pat) in self.done:
            return
        if int(_f(_get(pat, "/PatternType"), 1)) == 2:
            self.done.add(_key(pat))
            if self.o.shadings and not self._shading(_get(pat, "/Shading")):
                self.stats["shadings_kept"] += 1
                self.warnings.append("A shading pattern uses a function or mesh that cannot be converted exactly; it "
                                     "kept its colours.")
        elif isinstance(pat, pikepdf.Stream) and int(_f(_get(pat, "/PaintType"), 1)) == 1 and depth < 12:
            self._form(pat, res, _IDENT, depth + 1)

    # -- shadings --
    def _convert_fn(self, fn: Any, model: str) -> bool:
        ft = int(_f(_get(fn, "/FunctionType"), -1))
        if ft == 2:
            n = {"gray": 1, "rgb": 3, "cmyk": 4}[model]
            c0 = tuple(_f(v) for v in _get(fn, "/C0", Array([0.0] * n)))
            c1 = tuple(_f(v) for v in _get(fn, "/C1", Array([1.0] * n)))
            fn.C0 = Array([_num(v) for v in self.cms.color(model, c0)])
            fn.C1 = Array([_num(v) for v in self.cms.color(model, c1)])
            return True
        if ft == 3:
            fns = _get(fn, "/Functions")
            return isinstance(fns, Array) and all(self._convert_fn(f, model) for f in fns)
        return False

    def _shading(self, sh: Any) -> bool:
        """Convert a shading in place (axial/radial/function types with exponential or stitching
        functions). Returns False when it needs rasterising."""
        if not _is_dict(sh):
            return True
        k = _key(sh)
        if k in self.done:
            return True
        kind, _cs = self._cs_info(_get(sh, "/ColorSpace"), None)
        if kind not in ("gray", "rgb", "cmyk") or kind == self.cms.target:
            self.done.add(k)
            return True
        st = int(_f(_get(sh, "/ShadingType"), 0))
        fn = _get(sh, "/Function")
        if st not in (1, 2, 3) or fn is None or isinstance(fn, Array):
            return False
        try:
            if not self._convert_fn(fn, kind):
                return False
        except Exception:  # noqa: BLE001
            return False
        sh.ColorSpace = _TARGET_NAME[self.cms.target]
        bg = _get(sh, "/Background")
        if isinstance(bg, Array):
            sh.Background = Array([_num(v) for v in self.cms.color(kind, tuple(_f(v) for v in bg))])
        self.done.add(k)
        self.stats["shadings"] += 1
        return True

    def _raster_shading(self, sh: Any, ctm: tuple, clip: tuple | None) -> Callable[[Any], list] | None:
        """Render one shading alone in the target colour space and return a builder of the replacement
        instructions (an image covering the clip in force)."""
        if not _is_dict(sh):
            return None
        page = self.pdf.pages[self.page_index]
        media = _box(_inherited(page.obj, "/MediaBox")) or (0, 0, 612, 792)
        bbox = clip
        shb = _box(_get(sh, "/BBox"))
        if shb is not None:
            pts = [_apply(ctm, x, y) for x, y in ((shb[0], shb[1]), (shb[2], shb[1]), (shb[0], shb[3]),
                                                  (shb[2], shb[3]))]
            sbox = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
            bbox = sbox if bbox is None else (max(bbox[0], sbox[0]), max(bbox[1], sbox[1]), min(bbox[2], sbox[2]),
                                               min(bbox[3], sbox[3]))
        if bbox is None:
            bbox = media
        bbox = (max(bbox[0], media[0]), max(bbox[1], media[1]), min(bbox[2], media[2]), min(bbox[3], media[3]))
        if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            return None
        inv = _inv_matrix(ctm)
        if inv is None:
            return None
        try:
            tmp = pikepdf.new()
            tp = tmp.add_blank_page(page_size=(media[2] - media[0], media[3] - media[1]))
            tp.obj.MediaBox = Array([_num(v) for v in media])
            src_sh = sh if sh.is_indirect else self.pdf.make_indirect(sh)
            tp.obj.Resources = Dictionary(Shading=Dictionary(Sh0=tmp.copy_foreign(src_sh)))
            tp.obj.Contents = tmp.make_stream(
                b"q " + b" ".join(str(_num(v)).encode() for v in ctm) + b" cm /Sh0 sh Q")
            buf = io.BytesIO()
            tmp.save(buf)
            with pymupdf.open(stream=buf.getvalue(), filetype="pdf") as d:
                mp = d[0]
                clip_r = pymupdf.Rect(bbox) * mp.transformation_matrix
                clip_r.normalize()
                csp = {"gray": pymupdf.csGRAY, "rgb": pymupdf.csRGB, "cmyk": pymupdf.csCMYK}[self.cms.target]
                pix = mp.get_pixmap(dpi=self.o.raster_dpi, clip=clip_r, colorspace=csp, alpha=False)
                zoom = self.o.raster_dpi / 72.0
                cov = pymupdf.Rect(pix.x / zoom, pix.y / zoom, (pix.x + pix.width) / zoom,
                                   (pix.y + pix.height) / zoom) * ~mp.transformation_matrix
                cov.normalize()
                data, w, h = zlib.compress(pix.samples, 6), pix.width, pix.height
        except Exception as e:  # noqa: BLE001
            self.warnings.append(f"A shading could not be rasterised ({e}); it kept its colours.")
            return None
        img = self.pdf.make_stream(data)
        img.Type, img.Subtype, img.Width, img.Height = Name.XObject, Name.Image, w, h
        img.BitsPerComponent, img.ColorSpace, img.Filter = 8, _TARGET_NAME[self.cms.target], Name.FlateDecode
        self.stats["shadings_rasterized"] += 1

        def build(res: Any) -> list:
            xos = _get(res, "/XObject")
            if not _is_dict(xos):
                res.XObject = xos = Dictionary()
            name = f"/FolioSh{self.stats['shadings_rasterized']}"
            while name in xos:
                name += "x"
            xos[name] = img
            return [([], Operator("q")), ([_num(v) for v in inv], Operator("cm")),
                    ([_num(cov.width), 0, 0, _num(cov.height), _num(cov.x0), _num(cov.y0)], Operator("cm")),
                    ([Name(name)], Operator("Do")), ([], Operator("Q"))]

        return build

    # -- images --
    def _image(self, xo: Any) -> None:
        from PIL import Image

        k = _key(xo)
        if k in self.done or _get(xo, "/ImageMask") is True:
            return
        self.done.add(k)
        cs = _get(xo, "/ColorSpace")
        kind, csobj = self._cs_info(cs, None) if cs is not None else ("other", None)
        target = self.cms.target
        try:
            if isinstance(cs, Array) and _name(cs[0]) in ("Indexed", "I") and len(cs) >= 4:
                base_kind, _b = self._cs_info(cs[1], None)
                if base_kind not in ("gray", "rgb", "cmyk") or (base_kind == target and isinstance(cs[1], Name)):
                    return
                n = {"gray": 1, "rgb": 3, "cmyk": 4}[base_kind]
                lut = cs[3]
                raw = lut.read_bytes() if isinstance(lut, pikepdf.Stream) else bytes(lut)
                entries = [tuple(raw[j:j + n]) for j in range(0, len(raw) - n + 1, n)]
                pal = Image.new(_MODEL_MODE[base_kind], (len(entries), 1))
                pal.putdata([e[0] if n == 1 else e for e in entries])
                conv = self.cms.image(pal, base_kind)
                xo.ColorSpace = Array([Name.Indexed, _TARGET_NAME[target], cs[2], pikepdf.String(conv.tobytes())])
                self.stats["images"] += 1
                return
            if kind not in ("gray", "rgb", "cmyk") or (kind == target and isinstance(cs, Name)):
                return
            filters = _get(xo, "/Filter")
            fl = [_name(f) for f in filters] if isinstance(filters, Array) else (
                [_name(filters)] if filters is not None else [])
            img = pikepdf.PdfImage(xo).as_pil_image()
            if img.mode in ("RGBA", "LA", "PA", "P"):
                img = img.convert("RGB" if kind != "gray" else "L")
            if kind == "cmyk" and "DCTDecode" in fl and _get(xo, "/Decode") is not None:
                return  # inverted Adobe CMYK JPEG: leave it
            out = self.cms.image(img, kind)
            buf = io.BytesIO()
            if fl and fl[-1] == "DCTDecode":
                out.save(buf, format="JPEG", quality=90)
                xo.write(buf.getvalue(), filter=Name.DCTDecode)
            else:
                xo.write(zlib.compress(out.tobytes(), 6), filter=Name.FlateDecode)
            for key in ("/DecodeParms", "/Decode"):
                if key in xo:
                    del xo[key]
            xo.ColorSpace = _TARGET_NAME[target]
            xo.BitsPerComponent = 8
            xo.Width, xo.Height = out.width, out.height
            self.stats["images"] += 1
        except Exception as e:  # noqa: BLE001
            self.stats["images_failed"] += 1
            if self.stats["images_failed"] <= 3:
                self.warnings.append(f"An image could not be converted and kept its colours ({str(e)[:120]}).")

    # -- pages --
    def page(self, i: int) -> None:
        self.page_index = i
        page = self.pdf.pages[i]
        instrs = _parse(page)
        if instrs is None:
            self.warnings.append(f"Page {i + 1}: the content could not be parsed and was left unchanged")
            return
        res = _inherited(page.obj, "/Resources")
        if not _is_dict(res):
            page.obj.Resources = res = Dictionary()
        elif "/Resources" not in page.obj:
            page.obj.Resources = res = Dictionary({k: res[k] for k in res.keys()})
        new = self.rewrite(instrs, res, _IDENT)
        _set_page_content(self.pdf, page, new)
        pats = _get(res, "/Pattern")
        for k in list(pats.keys()) if _is_dict(pats) else []:
            self._pattern(pats[k], res, 0)
        for annot in _get(page.obj, "/Annots", []):
            for ap in _appearance_streams(annot):
                self._form(ap, res, _IDENT, 1)


def _inv_matrix(m: tuple) -> tuple | None:
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return None
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, ic, id_, -(e * ia + f * ic), -(e * ib + f * id_))


def _validate_icc(data: bytes, target: str, intent: str) -> None:
    """Parse an uploaded destination profile and build every transform the converter needs, so a malformed
    profile is a 422 here rather than a LittleCMS error halfway through the conversion."""
    try:
        cms = _Cms(target, data, intent, False, press_icc("FOGRA39")[0])
        for model in ("rgb", "gray", "cmyk"):
            cms.transform(model)
    except Exception as e:  # noqa: BLE001 - PyCMSError, OSError, ValueError from a malformed profile
        raise HTTPException(status_code=422,
                            detail="The uploaded ICC profile could not be used as a destination "
                                   "(it is damaged or not an output profile)") from e


def _destination(req: Any) -> tuple[bytes, str, list[str]]:
    """(ICC bytes, label, warnings) for a Convert Colors destination."""
    warnings: list[str] = []
    dest = (req.destination or "auto").lower()
    if dest == "auto":
        dest = {"cmyk": "fogra39", "gray": "gray22", "rgb": "srgb"}[req.target]
    if dest == "custom":
        if not req.icc_file_id:
            raise HTTPException(status_code=422, detail="Upload an ICC profile (icc_file_id) for a custom destination")
        data = store.get(req.icc_file_id).fs_path.read_bytes()
        if len(data) < 132 or data[36:40] != b"acsp":
            raise HTTPException(status_code=422, detail="The uploaded file is not an ICC profile")
        space = data[16:20].decode("ascii", "replace").strip().upper()
        want = {"cmyk": "CMYK", "gray": "GRAY", "rgb": "RGB"}[req.target]
        if space != want:
            raise HTTPException(status_code=422, detail=f"The ICC profile is {space}, but the target is {want}")
        _validate_icc(data, req.target, getattr(req, "intent", "relative"))
        return data, "custom ICC profile", warnings
    if dest in ("fogra39", "swop"):
        if req.target != "cmyk":
            raise HTTPException(status_code=422, detail=f"{dest.upper()} is a CMYK destination; set target to cmyk")
        data, label, real = press_icc(dest.upper())
        if not real:
            warnings.append(f"No {dest.upper()} ICC profile is installed (set FOLIO_ICC_DIR, or FOLIO_ICC_FOGRA39), so "
                            "the built-in generic CMYK profile was used.")
        return data, label, warnings
    if dest == "srgb":
        if req.target != "rgb":
            raise HTTPException(status_code=422, detail="sRGB is an RGB destination; set target to rgb")
        return srgb_icc(), "sRGB IEC61966-2.1", warnings
    if dest == "gray22":
        if req.target != "gray":
            raise HTTPException(status_code=422, detail="Gray Gamma 2.2 is a grey destination; set target to gray")
        return gray22_icc(), "Gray Gamma 2.2", warnings
    raise HTTPException(status_code=422, detail=f"Unknown destination '{req.destination}'")


def convert_native(src: Path, password: str | None, idx: list[int], target: str, dest_icc: bytes,
                   intent: str = "relative", preserve_black: bool = True, spots_to_process: bool = False,
                   text: bool = True, vector: bool = True, images: bool = True,
                   shadings: bool = True) -> tuple[bytes, dict, list[str]]:
    """Vector-preserving colour conversion without Ghostscript. Returns (pdf bytes, stats, warnings)."""
    cmyk_src, _l, _r = press_icc("FOGRA39")
    cms = _Cms(target, dest_icc, intent, preserve_black, cmyk_src)
    opts = _ConvOpts(target, text, vector, images, shadings, spots_to_process)
    try:
        pdf = pikepdf.open(src, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    mdoc = None
    with pdf:
        conv = _NativeConverter(pdf, cms, opts, mdoc)
        for i in idx:
            conv.page(i)
        buf = io.BytesIO()
        pdf.save(buf, encryption=False, compress_streams=True)
    warnings = list(dict.fromkeys(conv.warnings))
    if conv.stats["inline_images"]:
        warnings.append(f"{conv.stats['inline_images']} inline image(s) kept their colours.")
    if conv.stats["shadings_rasterized"]:
        warnings.append(f"{conv.stats['shadings_rasterized']} shading(s) could not be converted as vectors and were "
                        f"rasterised at {opts.raster_dpi} dpi in {target.upper()}.")
    return buf.getvalue(), dict(conv.stats), warnings


class FixRequest(_FileReq):
    fix_hairlines: bool = False
    hairline_min_width_pt: float = Field(default=0.25, gt=0, le=2.0)
    remove_javascript: bool = False
    remove_annotations: bool = False
    keep_links: bool = True
    flatten_form_fields: bool = False
    set_trim_from_crop: bool = False
    set_bleed_from_trim: bool = False
    bleed_mm: float = Field(default=3.0, ge=0, le=25)
    set_pdf_version: Literal["", "1.3", "1.4", "1.5", "1.6", "1.7", "2.0"] | None = None
    set_output_intent: Literal["", "sRGB", "FOGRA39"] | None = None
    output_intent_subtype: Literal["", "GTS_PDFX", "GTS_PDFA1"] | None = None
    embed_fonts: bool = False
    set_document_title_from_filename: bool = False
    set_language: str | None = None
    remove_hidden_layers_content: bool = False
    set_trim_from_media: bool = False
    trim_inset_mm: float = Field(default=0.0, ge=0, le=100, description="TrimBox = MediaBox minus this on each side")
    downsample_images: bool = False
    downsample_above_ppi: float = Field(default=450.0, ge=9, le=9600)
    downsample_target_ppi: float = Field(default=300.0, ge=9, le=4800)
    image_quality: int = Field(default=85, ge=1, le=100)
    recompress_images: bool = False  # JPEG 2000 -> JPEG (LZW streams are recompressed with Flate on save)
    flatten_transparency: bool = False
    flatten_preset: Literal["low", "medium", "high"] = "high"
    convert_colors: Literal["", "cmyk", "gray", "rgb"] | None = None
    convert_spots_to_process: bool = False
    color_destination: Literal["auto", "fogra39", "swop", "srgb", "gray22"] = "auto"
    remove_white_overprint: bool = False
    set_black_text_overprint: bool = False
    black_text_max_size_pt: float = Field(default=12.0, ge=1, le=500)
    convert_to_pdfx: Literal["", "x-1a", "x-3", "x-4"] | None = None
    pdfx_intent: Literal["FOGRA39", "SWOP", "sRGB"] = "FOGRA39"
    remove_embedded_files: bool = False
    remove_metadata: bool = False
    remove_interpolation: bool = False
    # which checks to re-run afterwards (default: the checks the chosen fixups address)
    profile_id: str | None = None
    profile_name: str | None = None

    @field_validator("set_language")
    @classmethod
    def _lang(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not _LANG.fullmatch(v):
            raise ValueError("language must be a BCP 47 tag such as en, en-US or de-CH")
        return v or None


def _verification_checks(req: FixRequest) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    if req.fix_hairlines:
        specs.append(_c("hairlines", "error", min_width_pt=req.hairline_min_width_pt))
    if req.remove_javascript:
        specs.append(_c("javascript", "error"))
    if req.remove_annotations or req.flatten_form_fields:
        specs.append(_c("annotations", "warning", include_links=not req.keep_links))
    if req.set_trim_from_crop:
        specs.append(_c("trim_box_missing", "error"))
    if req.set_bleed_from_trim:
        specs.append(_c("bleed", "error", min_bleed_mm=req.bleed_mm))
        specs.append(_c("boxes_not_nested", "error"))
    if req.set_pdf_version:
        specs.append(_c("pdf_version", "error", max_version=req.set_pdf_version))
    if req.set_output_intent:
        specs.append(_c("output_intent_missing", "error"))
    if req.embed_fonts:
        specs.append(_c("fonts_not_embedded", "error"))
    if req.set_document_title_from_filename:
        specs.append(_c("title_missing", "error"))
    if req.set_language:
        specs.append(_c("language_missing", "error"))
    if req.remove_hidden_layers_content:
        specs.append(_c("hidden_layers", "error"))
    if req.set_trim_from_media:
        specs.append(_c("trim_box_missing", "error"))
    if req.downsample_images:
        specs.append(_c("image_high_res", "error", max_ppi=req.downsample_above_ppi))
    if req.recompress_images:
        specs.append(_c("jpx_used", "error"))
    if req.flatten_transparency:
        specs.append(_c("transparency", "error"))
    if req.convert_colors == "cmyk":
        specs.append(_c("rgb_used", "error"))
    if req.remove_white_overprint:
        specs.append(_c("white_overprint", "error"))
    if req.set_black_text_overprint:
        specs.append(_c("black_text_not_overprinting", "error", max_size_pt=req.black_text_max_size_pt))
    if req.convert_to_pdfx:
        specs.append(_c("output_intent_missing", "error", subtype="GTS_PDFX"))
        if req.convert_to_pdfx in ("x-1a", "x-3"):
            specs.append(_c("transparency_pdfx", "error"))
    if req.remove_embedded_files:
        specs.append(_c("embedded_files", "error"))
    if req.remove_interpolation:
        specs.append(_c("pdfa_interpolate", "error"))
    for sp in specs:
        sp["fixups"] = []
    return _normalize(specs)


def _embed_fonts_gs(gs: str, src: Path, dst: Path, password: str | None) -> None:
    """Re-distill with Ghostscript pdfwrite so every font is embedded (colour and images left alone)."""
    cmd = [gs, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite", "-dPDFSETTINGS=/prepress",
           "-dEmbedAllFonts=true", "-dSubsetFonts=true", "-dAutoRotatePages=/None",
           "-sColorConversionStrategy=LeaveColorUnchanged", "-dDownsampleColorImages=false",
           "-dDownsampleGrayImages=false", "-dDownsampleMonoImages=false", "-dPassThroughJPEGImages=true",
           "-dPassThroughJPXImages=true", f"-sOutputFile={dst}"]
    if password:
        cmd.append(f"-sPDFPassword={password}")
    cmd.append(str(src))
    proc = run(cmd, timeout=900)
    if proc.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        raise HTTPException(status_code=500, detail=f"Ghostscript failed: {(proc.stderr or proc.stdout)[-400:]}")


@router.post("/fix", response_model=ToolResult)
def fix(req: FixRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    sf = require_pdf(req.file_id)
    flags = [req.fix_hairlines, req.remove_javascript, req.remove_annotations, req.flatten_form_fields,
             req.set_trim_from_crop, req.set_bleed_from_trim, bool(req.set_pdf_version), bool(req.set_output_intent),
             req.embed_fonts, req.set_document_title_from_filename, bool(req.set_language),
             req.remove_hidden_layers_content, req.set_trim_from_media, req.downsample_images, req.recompress_images,
             req.flatten_transparency, bool(req.convert_colors), req.remove_white_overprint,
             req.set_black_text_overprint, bool(req.convert_to_pdfx), req.remove_embedded_files, req.remove_metadata,
             req.remove_interpolation]
    if not any(flags):
        raise HTTPException(status_code=400, detail="Choose at least one fixup")
    if req.profile_id or req.profile_name:
        rerun_profile, rerun = _resolve_profile(db, principal.subject, req.profile_id, req.profile_name, None)
    else:
        rerun_profile, rerun = {"id": "fixups", "name": "Checks for the applied fixups"}, _verification_checks(req)
    warnings: list[str] = []
    applied: list[dict[str, Any]] = []
    password = req.password

    with tempfile.TemporaryDirectory(prefix="folio-preflight-") as tmp:
        src = sf.fs_path
        # stage 1: Ghostscript (re-distill) for font embedding
        if req.embed_fonts:
            gs = ghostscript_bin()
            if gs is None:
                warnings.append("Embed fonts skipped: it requires Ghostscript; install it and set FOLIO_GS_BIN.")
            else:
                dst = Path(tmp) / "fonts.pdf"
                _embed_fonts_gs(gs, src, dst, password)
                src, password = dst, None
                applied.append({"fixup": "embed_fonts", "changed": 1, "detail": "re-distilled with all fonts embedded"})
        if req.flatten_transparency or req.convert_colors:
            try:
                with pikepdf.open(src, password=password or "") as pk:
                    n_pages = len(pk.pages)
            except pikepdf.PasswordError as e:
                raise HTTPException(status_code=401, detail="PDF is password protected") from e
            sel = _pages(req.pages, n_pages)
        if req.flatten_transparency:
            from ..flattener import flatten_file, preset_options

            dst = Path(tmp) / "flattened.pdf"
            # render the flattened regions in CMYK when the document is being converted to CMYK anyway
            space = {"raster_colorspace": "cmyk"} if req.convert_colors == "cmyk" else None
            rep_f = flatten_file(src, password, dst, preset_options(req.flatten_preset, space), pages=sel)
            src, password = dst, None
            done_pages = [r for r in rep_f["pages"] if r["mode"] in ("regions", "full-page")]
            applied.append({"fixup": "flatten_transparency", "changed": len(done_pages),
                            "detail": f"{len(done_pages)} page(s) flattened ({req.flatten_preset} resolution); "
                                      f"{sum(r['regions'] for r in done_pages)} region(s) rasterised"})
            warnings.extend(rep_f["warnings"])
        if req.convert_colors:
            dest_req = ConvertColorsRequest(file_id=req.file_id, target=req.convert_colors,
                                            destination=req.color_destination
                                            if req.color_destination != "auto" else "auto")
            dest_icc, dest_label, w = _destination(dest_req)
            warnings.extend(w)
            data_c, stats_c, w = convert_native(src, password, sel, req.convert_colors, dest_icc,
                                                spots_to_process=req.convert_spots_to_process)
            warnings.extend(w)
            dst = Path(tmp) / "colors.pdf"
            dst.write_bytes(data_c)
            src, password = dst, None
            applied.append({"fixup": "convert_colors", "changed": stats_c.get("colors", 0) + stats_c.get("images", 0),
                            "detail": f"to {req.convert_colors.upper()} ({dest_label}): {stats_c.get('colors', 0)} "
                                      f"colour(s), {stats_c.get('images', 0)} image(s), "
                                      f"{stats_c.get('shadings', 0)} shading(s)"})
        # stage 2: PyMuPDF for form flattening
        if req.flatten_form_fields:
            doc = pymupdf.open(src)
            if doc.needs_pass and not doc.authenticate(password or ""):
                doc.close()
                raise HTTPException(status_code=401, detail="PDF is password protected")
            n = sum(len(list(p.widgets())) for p in doc)
            if n:
                doc.bake(annots=False, widgets=True)
                dst = Path(tmp) / "flat.pdf"
                doc.save(dst, garbage=1, deflate=True)
                src, password = dst, None
            doc.close()
            applied.append({"fixup": "flatten_form_fields", "changed": n,
                            "detail": f"{n} form field widget(s) merged into the page content"})
        # stage 3: pikepdf for everything structural
        dpis: dict[int, float] = {}
        if req.downsample_images or req.recompress_images:
            from . import optimizer as opt

            dpis = opt._display_dpi(src, password)
        try:
            pdf = pikepdf.open(src, password=password or "")
        except pikepdf.PasswordError as e:
            raise HTTPException(status_code=401, detail="PDF is password protected") from e
        except pikepdf.PdfError as e:
            raise HTTPException(status_code=400, detail=f"Could not read PDF: {e}") from e
        with pdf:
            idx = _pages(req.pages, len(pdf.pages))
            all_pages = len(idx) == len(pdf.pages)
            if req.fix_hairlines:
                fx = _HairlineFixer(pdf, req.hairline_min_width_pt)
                for i in idx:
                    fx.fix_page(pdf.pages[i])
                fx.finish()
                warnings.extend(f"Hairlines: {m}" for m in dict.fromkeys(fx.failed))
                detail = (f"{fx.strokes_fixed} stroke(s) raised to {req.hairline_min_width_pt:g} pt "
                          f"in {fx.streams_changed} content stream(s)")
                if fx.annots_changed:
                    detail += f"; border width raised on {fx.annots_changed} annotation(s)"
                applied.append({"fixup": "fix_hairlines", "changed": fx.strokes_fixed, "detail": detail})
            if req.remove_javascript:
                n = _remove_js(pdf)
                applied.append({"fixup": "remove_javascript", "changed": n,
                                "detail": f"{n} JavaScript action(s) removed"})
            if req.remove_annotations:
                n = _remove_annots(pdf, idx, req.keep_links)
                applied.append({"fixup": "remove_annotations", "changed": n,
                                "detail": f"{n} annotation(s) removed" + (" (links kept)" if req.keep_links else "")})
            if req.set_trim_from_crop:
                n = 0
                for i in idx:
                    po = pdf.pages[i].obj
                    if _get(po, "/TrimBox") is None:
                        crop = _pike_box(po, "/CropBox") or _pike_box(po, "/MediaBox")
                        if crop is not None:
                            po.TrimBox = Array([_num(v) for v in crop])
                            n += 1
                applied.append({"fixup": "set_trim_from_crop", "changed": n, "detail": f"TrimBox set on {n} page(s)"})
            if req.set_bleed_from_trim:
                n, clipped = 0, 0
                d = req.bleed_mm * PT_PER_MM
                for i in idx:
                    po = pdf.pages[i].obj
                    trim = _pike_box(po, "/TrimBox") or _pike_box(po, "/CropBox") or _pike_box(po, "/MediaBox")
                    media = _pike_box(po, "/MediaBox")
                    if trim is None or media is None:
                        continue
                    want = (trim[0] - d, trim[1] - d, trim[2] + d, trim[3] + d)
                    got = (max(want[0], media[0]), max(want[1], media[1]), min(want[2], media[2]),
                           min(want[3], media[3]))
                    clipped += got != want
                    po.BleedBox = Array([_num(v) for v in got])
                    n += 1
                applied.append({"fixup": "set_bleed_from_trim", "changed": n,
                                "detail": f"BleedBox = TrimBox + {req.bleed_mm:g} mm on {n} page(s)"})
                if clipped:
                    warnings.append(f"{clipped} page(s): the MediaBox is too small for {req.bleed_mm:g} mm bleed, so "
                                    "the BleedBox was limited to the MediaBox (extend the artwork and MediaBox in "
                                    "the layout application).")
            if req.remove_hidden_layers_content:
                removed, layers = _remove_hidden_layers(pdf, idx, all_pages)
                applied.append({"fixup": "remove_hidden_layers_content", "changed": removed + layers,
                                "detail": f"{removed} hidden section(s) removed" +
                                          (f", {layers} hidden layer(s) deleted" if layers else "")})
                if not all_pages and removed:
                    warnings.append("Hidden layers were kept in the layer list because only some pages were processed.")
            if req.set_output_intent:
                subtype = req.output_intent_subtype or ("GTS_PDFA1" if req.set_output_intent == "sRGB" else "GTS_PDFX")
                if _icc_profile(req.set_output_intent) is None:
                    warnings.append("FOGRA39 output intent skipped: it requires an ICC profile; set FOLIO_ICC_FOGRA39 "
                                    "to the path of a FOGRA39 (ISO Coated v2) .icc file.")
                else:
                    _set_output_intent(pdf, req.set_output_intent, subtype)
                    applied.append({"fixup": "set_output_intent", "changed": 1,
                                    "detail": f"{req.set_output_intent} output intent ({subtype}) embedded"})
            if req.set_trim_from_media:
                n = 0
                d = req.trim_inset_mm * PT_PER_MM
                for i in idx:
                    po = pdf.pages[i].obj
                    media = _pike_box(po, "/MediaBox")
                    if media is None or media[2] - media[0] <= 2 * d or media[3] - media[1] <= 2 * d:
                        continue
                    po.TrimBox = Array([_num(v) for v in (media[0] + d, media[1] + d, media[2] - d, media[3] - d)])
                    n += 1
                applied.append({"fixup": "set_trim_from_media", "changed": n,
                                "detail": f"TrimBox = MediaBox - {req.trim_inset_mm:g} mm on {n} page(s)"})
            if req.downsample_images or req.recompress_images:
                from . import optimizer as opt

                olog = opt._Log()
                total_down = total_re = 0
                if req.downsample_images:
                    tgt = int(req.downsample_target_ppi)
                    above = int(req.downsample_above_ppi)
                    io_ = opt.ImageOptions(color_dpi=tgt, gray_dpi=tgt, mono_dpi=None, color_above_dpi=above,
                                           gray_above_dpi=int(req.downsample_above_ppi), color_compression="keep",
                                           jpeg_quality=req.image_quality, mono_compression="keep")
                    st_ = opt._process_images(pdf, dpis, io_, olog, lambda f, m: None)
                    total_down = st_.downsampled
                    applied.append({"fixup": "downsample_images", "changed": st_.downsampled,
                                    "detail": f"{st_.downsampled} image(s) above {req.downsample_above_ppi:g} ppi "
                                              f"downsampled to {req.downsample_target_ppi:g} ppi"})
                if req.recompress_images:
                    jpx = {}
                    for xref, eff in dpis.items():
                        try:
                            o = pdf.get_object((xref, 0))
                        except Exception:  # noqa: BLE001
                            continue
                        flt = _get(o, "/Filter")
                        names = [_name(x) for x in flt] if isinstance(flt, Array) else [_name(flt)] if flt else []
                        if "JPXDecode" in names:
                            jpx[xref] = eff
                    io_ = opt.ImageOptions(color_dpi=None, gray_dpi=None, mono_dpi=None, color_compression="jpeg",
                                           jpeg_quality=req.image_quality, mono_compression="keep",
                                           skip_if_larger=False)
                    st_ = opt._process_images(pdf, jpx, io_, olog, lambda f, m: None)
                    total_re = st_.recompressed + st_.downsampled
                    applied.append({"fixup": "recompress_images", "changed": total_re,
                                    "detail": f"{total_re} JPEG 2000 image(s) re-encoded as JPEG; LZW streams "
                                              "recompressed with Flate"})
                warnings.extend(olog.warnings)
                del total_down
            if req.remove_white_overprint or req.set_black_text_overprint:
                ofx = _OverprintFixer(pdf, req.remove_white_overprint, req.set_black_text_overprint,
                                      req.black_text_max_size_pt)
                for i in idx:
                    ofx.page(pdf.pages[i])
                if req.remove_white_overprint:
                    applied.append({"fixup": "remove_white_overprint", "changed": ofx.white_fixed,
                                    "detail": f"overprint switched off for {ofx.white_fixed} white object(s)"})
                if req.set_black_text_overprint:
                    applied.append({"fixup": "set_black_text_overprint", "changed": ofx.black_fixed,
                                    "detail": f"{ofx.black_fixed} black text run(s) up to "
                                              f"{req.black_text_max_size_pt:g} pt set to overprint"})
            if req.remove_embedded_files:
                n = _remove_embedded_files(pdf)
                applied.append({"fixup": "remove_embedded_files", "changed": n, "detail": f"{n} attachment(s) removed"})
            if req.remove_interpolation:
                n = 0
                for o in pdf.objects:
                    if isinstance(o, pikepdf.Stream) and _get(o, "/Interpolate") is True:
                        del o["/Interpolate"]
                        n += 1
                applied.append({"fixup": "remove_interpolation", "changed": n,
                                "detail": f"interpolation removed from {n} image(s)"})
            if req.set_document_title_from_filename:
                title = Path(sf.name).stem.replace("_", " ").strip() or sf.name
                pdf.docinfo["/Title"] = pikepdf.String(title)
                try:
                    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
                        meta["dc:title"] = title
                except Exception as e:  # noqa: BLE001
                    warnings.append(f"XMP title not updated: {e}")
                vp = _get(pdf.Root, "/ViewerPreferences")
                if not _is_dict(vp):
                    pdf.Root.ViewerPreferences = vp = Dictionary()
                vp.DisplayDocTitle = True
                applied.append({"fixup": "set_document_title_from_filename", "changed": 1,
                                "detail": f"title '{title}'"})
            if req.set_language:
                pdf.Root.Lang = pikepdf.String(req.set_language)
                applied.append({"fixup": "set_language", "changed": 1, "detail": f"language {req.set_language}"})
            save_kw: dict[str, Any] = {"compress_streams": True}
            if req.set_pdf_version:
                v = req.set_pdf_version
                save_kw["force_version"] = v
                if _version_tuple(v) < (1, 5):
                    save_kw["object_stream_mode"] = pikepdf.ObjectStreamMode.disable
                if _version_tuple(v) < _version_tuple(str(pdf.pdf_version)):
                    warnings.append(f"The version number was lowered to {v}; features newer than PDF {v} (e.g. "
                                    "transparency or JPEG 2000) are not removed by this.")
                applied.append({"fixup": "set_pdf_version", "changed": 1, "detail": f"PDF {pdf.pdf_version} -> {v}"})
            if req.remove_metadata:
                n = _remove_metadata(pdf)
                applied.append({"fixup": "remove_metadata", "changed": n,
                                "detail": f"{n} metadata entr{'y' if n == 1 else 'ies'} removed (XMP, document "
                                          "information, private application data)"})
            if pdf.is_encrypted:
                save_kw["encryption"] = False
                warnings.append("The output is not encrypted (encryption was removed when the file was rewritten).")
            file_id, out_path = store.output_path(with_suffix(sf.name, "-fixed"))
            pdf.save(Path(tmp) / "pre-x.pdf" if req.convert_to_pdfx else out_path, **save_kw)
        if req.convert_to_pdfx:
            from . import standards

            prof, ident, w = _pdfx_intent(req.pdfx_intent)
            if req.convert_to_pdfx in ("x-1a", "x-3") and prof.n != 4:
                raise HTTPException(status_code=422, detail="PDF/X-1a and X-3 need a CMYK output intent")
            warnings.extend(w)
            warnings.extend(standards.apply_pdfx(Path(tmp) / "pre-x.pdf", out_path, req.convert_to_pdfx, prof, ident,
                                                 None, False))
            applied.append({"fixup": "convert_to_pdfx", "changed": 1,
                            "detail": f"{standards.PDFX_VERSION[req.convert_to_pdfx]} identification and "
                                      f"{ident.get('condition') or ident.get('identifier')} output intent written"})
            if req.convert_to_pdfx in ("x-1a", "x-3") and not (req.flatten_transparency and req.convert_colors):
                warnings.append("PDF/X-1a and X-3 also need flattened transparency and CMYK-only colour; run "
                                "'Flatten transparency' and 'Convert colours' too, or check the re-run results.")
        out = store.register_output(file_id, out_path, "application/pdf")

    data = {
        "fixes": applied,
        "preflight": _preflight_path(out.fs_path, out.name, None, req.pages, rerun, rerun_profile) if rerun else None,
    }
    return ToolResult(outputs=[file_out(out)], data=data, warnings=warnings)


class FixProfileRequest(_FileReq):
    profile_id: str | None = None
    profile_name: str | None = None
    checks: list[CheckSpec] | None = None
    include_warnings: bool = Field(default=True, description="Also fix checks that only warn")

    @field_validator("checks", mode="before")
    @classmethod
    def _checks(cls, v: Any) -> Any:
        return _parse_checks_field(v)


_MAX_KEYS = {"hairline_min_width_pt", "downsample_target_ppi", "bleed_mm"}
_MIN_KEYS = {"downsample_above_ppi", "black_text_max_size_pt"}


@router.post("/fix-profile", response_model=ToolResult)
def fix_profile(req: FixProfileRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Preflight with a profile, then run only the fixups linked to the checks that failed (and warned),
    and re-check with the same profile."""
    sf = require_pdf(req.file_id)
    profile, checks = _resolve_profile(db, principal.subject, req.profile_id, req.profile_name, req.checks)
    if not checks:
        raise HTTPException(status_code=400, detail="The profile has no checks")
    before = _preflight_path(sf.fs_path, sf.name, req.password, req.pages, checks, profile)
    bad = {"fail", "warn"} if req.include_warnings else {"fail"}
    failing = {r["check"] for r in before["results"] if r["status"] in bad}
    fields: dict[str, Any] = {}
    linked: list[dict[str, str]] = []
    for spec in checks:
        if spec["check"] not in failing:
            continue
        for fx in spec.get("fixups") or []:
            for k, v in FIXUPS[fx][2](spec["params"]).items():
                if k in fields and k in _MAX_KEYS:
                    fields[k] = max(fields[k], v)
                elif k in fields and k in _MIN_KEYS:
                    fields[k] = min(fields[k], v)
                elif isinstance(v, bool):
                    fields[k] = fields.get(k, False) or v
                else:
                    fields.setdefault(k, v)
            linked.append({"check": spec["check"], "fixup": fx, "label": FIXUPS[fx][0]})
    if not fields:
        msg = ("No failing check has a linked fixup." if failing else "Every check passed; nothing to fix.")
        return ToolResult(outputs=[], data={"before": before, "linked": [], "fixes": [], "preflight": before},
                          warnings=[msg])
    recheck = {} if profile["id"] == "inline" else {"profile_id": profile["id"]}
    try:
        fr = FixRequest(file_id=req.file_id, password=req.password, pages=req.pages, **recheck, **fields)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"Linked fixups could not be combined: {e}") from e
    res = fix(fr, principal, db)
    data = dict(res.data or {})
    data.update(before=before, linked=linked)
    return ToolResult(outputs=res.outputs, data=data, warnings=res.warnings)


class FixHairlinesRequest(_FileReq):
    min_width_pt: float = Field(default=0.25, gt=0, le=2.0)


@router.post("/fix-hairlines", response_model=ToolResult)
def fix_hairlines(req: FixHairlinesRequest, principal: Principal = Depends(get_principal),
                  db: Session = Depends(get_db)):
    """Fix Hairlines: the hairline fixup alone, followed by a hairline re-check."""
    full = FixRequest(file_id=req.file_id, password=req.password, pages=req.pages, fix_hairlines=True,
                      hairline_min_width_pt=req.min_width_pt)
    return fix(full, principal, db)


# ---- convert colors -----------------------------------------------------------------------------------


class ConvertColorsRequest(_FileReq):
    target: Literal["gray", "cmyk", "rgb"] = "gray"
    method: Literal["auto", "ghostscript", "native", "rasterize"] = "auto"
    preserve_black: bool = True
    dpi: int = Field(default=200, ge=50, le=600)
    flatten_annotations: bool = False  # rasterize method: convert annotations/fields into the page image
    # native method (vector-preserving, no Ghostscript)
    destination: Literal["auto", "fogra39", "swop", "srgb", "gray22", "custom"] = "auto"
    icc_file_id: str | None = None
    intent: Literal["perceptual", "relative", "saturation", "absolute"] = "relative"
    convert_text: bool = True
    convert_vector: bool = True
    convert_images: bool = True
    convert_shadings: bool = True
    spots_to_process: bool = False


class _TextOnly:
    """Rewrites content so only text remains, in render mode 3 (invisible but searchable)."""

    def __init__(self, shared_forms: set) -> None:
        self.shared = shared_forms
        self.done: set = set()
        self.dropped_shared = 0
        self.kept_forms: set = set()

    def process(self, instrs: list, res: Any, depth: int = 0) -> list:
        out: list = []
        for ins in instrs:
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                continue
            op, a = str(ins.operator), ins.operands
            if op in _FILL_OPS or op in _STROKE_OPS:
                out.append(([], Operator("n")))
                continue
            if op in ("sh", "d0", "d1"):
                continue
            if op == "Tr":
                mode = int(_f(a[0], 0)) if a else 0
                out.append(([7 if mode >= 4 else 3], Operator("Tr")))
                continue
            if op == "Do" and a:
                xo = _get(_get(res, "/XObject"), str(a[0]))
                if not isinstance(xo, pikepdf.Stream) or _name(_get(xo, "/Subtype", "")) != "Form" or depth >= 12:
                    continue
                k = _key(xo)
                if k in self.shared:
                    self.dropped_shared += 1
                    continue
                if depth == 0:
                    self.kept_forms.add(str(a[0]))
                if k not in self.done:
                    self.done.add(k)
                    sub = _parse(xo)
                    if sub is None:
                        continue
                    xo.write(pikepdf.unparse_content_stream(self.process(sub, _get(xo, "/Resources", res), depth + 1)))
            out.append(ins)
            if op == "BT":
                out.append(([3], Operator("Tr")))
        return out


def _without_images(res: Any, kept_forms: set) -> Dictionary:
    """A shallow copy of a page's resources whose /XObject keeps only the forms still drawn."""
    out = Dictionary({k: res[k] for k in res.keys()}) if _is_dict(res) else Dictionary()
    xos = _get(out, "/XObject")
    if _is_dict(xos):
        out.XObject = Dictionary({k: xos[k] for k in xos.keys() if k in kept_forms})
    return out


def _forms_of(pdf: pikepdf.Pdf, pages: Iterable[int]) -> set:
    """Objgens of every form XObject reachable from the given pages' resources."""
    found: set = set()
    stack = [_inherited(pdf.pages[i].obj, "/Resources") for i in pages]
    while stack:
        res = stack.pop()
        xos = _get(res, "/XObject")
        if not _is_dict(xos):
            continue
        for k in xos.keys():
            xo = xos[k]
            key = _key(xo)
            if isinstance(xo, pikepdf.Stream) and _name(_get(xo, "/Subtype", "")) == "Form" and key not in found:
                found.add(key)
                stack.append(_get(xo, "/Resources"))
    return found


def _convert_gs(gs: str, src: Path, dst: Path, req: ConvertColorsRequest) -> None:
    strategy, model = {"gray": ("Gray", "DeviceGray"), "cmyk": ("CMYK", "DeviceCMYK"), "rgb": ("RGB", "DeviceRGB")}[
        req.target]
    cmd = [gs, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.7",
           f"-sColorConversionStrategy={strategy}", f"-dProcessColorModel=/{model}", "-dAutoRotatePages=/None",
           "-dDownsampleColorImages=false", "-dDownsampleGrayImages=false", "-dDownsampleMonoImages=false",
           "-dEmbedAllFonts=true"]
    if req.target == "cmyk":
        if pfsettings.icc_fogra39 and Path(pfsettings.icc_fogra39).is_file():
            cmd.append(f"-sOutputICCProfile={pfsettings.icc_fogra39}")
        if req.preserve_black:
            cmd += ["-dDeviceGrayToK=true", "-dKPreserve=1"]
    if req.password:
        cmd.append(f"-sPDFPassword={req.password}")
    cmd += [f"-sOutputFile={dst}", str(src)]
    proc = run(cmd, timeout=900)
    if proc.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        raise HTTPException(status_code=500, detail=f"Ghostscript failed: {(proc.stderr or proc.stdout)[-400:]}")


def _render(page: pymupdf.Page, target: str, dpi: int, preserve_black: bool, annots: bool) -> pymupdf.Pixmap:
    """Render the unrotated page in the target colour space.

    For CMYK with ``preserve_black`` a 1-byte-per-pixel mask of pure black (from an RGB render,
    freed straight away) is applied to the CMYK pixmap in place, so those pixels become 0/0/0/100
    instead of four-colour rich black. Peak memory stays about 5 bytes per pixel.
    """
    cs = {"gray": pymupdf.csGRAY, "cmyk": pymupdf.csCMYK, "rgb": pymupdf.csRGB}[target]
    mask = None
    if target == "cmyk" and preserve_black:
        import numpy as np

        rgb = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False, annots=annots)
        mask = np.frombuffer(rgb.samples_mv, dtype=np.uint8).reshape(rgb.height, rgb.width, 3).max(axis=2) <= 10
        del rgb
    pix = page.get_pixmap(dpi=dpi, colorspace=cs, alpha=False, annots=annots)
    if mask is not None and mask.shape == (pix.height, pix.width) and mask.any():
        import numpy as np

        arr = np.frombuffer(pix.samples_mv, dtype=np.uint8).reshape(pix.height, pix.width, 4)
        arr[mask] = (0, 0, 0, 255)
    return pix


def _convert_rasterize(sf_path: Path, req: ConvertColorsRequest, idx: list[int]) -> tuple[bytes, list[str]]:
    warnings: list[str] = []
    try:
        pdf = pikepdf.open(sf_path, password=req.password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    with pdf:
        others = [i for i in range(len(pdf.pages)) if i not in set(idx)]
        rw = _TextOnly(_forms_of(pdf, others))
        for i in idx:
            page = pdf.pages[i]
            instrs = _parse(page)
            res = _inherited(page.obj, "/Resources")
            new = rw.process(instrs, res) if instrs is not None else []
            _set_page_content(pdf, page, new)
            page.obj.Resources = _without_images(res, rw.kept_forms)
        if rw.dropped_shared:
            warnings.append("Text inside artwork shared with unconverted pages is not part of the invisible "
                            "text layer.")
        buf = io.BytesIO()
        pdf.save(buf, encryption=False)
    src = pymupdf.open(sf_path)
    if src.needs_pass:
        src.authenticate(req.password or "")
    out = pymupdf.open("pdf", buf.getvalue())
    reduced: dict[int, int] = {}
    live_annots, flattened = 0, 0
    try:
        for i in idx:
            sp, op = src[i], out[i]
            rot = sp.rotation
            sp.set_rotation(0)
            n_annots = len(list(sp.annots())) + len(list(sp.widgets()))
            dpi = _capped_dpi(sp, req.dpi, MAX_RASTER_PIXELS)
            if dpi < req.dpi:
                reduced[i] = dpi
            try:
                pix = _render(sp, req.target, dpi, req.preserve_black, annots=req.flatten_annotations)
            except Exception as e:  # noqa: BLE001 - MuPDF size/memory limits
                raise HTTPException(status_code=422, detail=f"Page {i + 1} could not be rasterised at {dpi} dpi "
                                                            f"({e}); try a lower resolution.") from e
            op.set_rotation(0)
            op.wrap_contents()
            op.insert_image(op.rect, pixmap=pix, overlay=False)
            del pix
            if req.flatten_annotations:
                # their converted appearance is now part of the page image; links stay clickable
                for annot in list(op.annots()):
                    if annot.type[0] == pymupdf.PDF_ANNOT_POPUP:
                        continue  # removed together with its parent
                    op.delete_annot(annot)
                    flattened += 1
                for widget in list(op.widgets()):
                    op.delete_widget(widget)
                    flattened += 1
            else:
                live_annots += n_annots
            op.set_rotation(rot)
        data = out.tobytes(garbage=3, deflate=True)
    finally:
        src.close()
        out.close()
    if reduced:
        lo = min(reduced.values())
        warnings.append(f"{len(reduced)} page(s) are too large to rasterise at {req.dpi} dpi and were rendered at "
                        f"{lo}{'' if len(set(reduced.values())) == 1 else ' or more'} dpi "
                        f"(page(s) {_page_list(reduced)}).")
    if live_annots and req.target != "rgb":
        warnings.append(f"{live_annots} annotation(s) and form field(s) were kept live with their original colours; "
                        "turn on 'Flatten annotations' to convert them into the page as well.")
    if flattened:
        warnings.append(f"{flattened} annotation(s) and form field(s) were converted and flattened into the page "
                        "(links are kept).")
    return data, warnings


def _splice(original: Path, converted: Path, idx: list[int], password: str | None) -> bytes:
    """Take the converted pages ``idx`` from ``converted``, everything else from ``original``."""
    out = pymupdf.open(original)
    if out.needs_pass:
        out.authenticate(password or "")
    conv = pymupdf.open(converted)
    try:
        for i in idx:
            out.insert_pdf(conv, from_page=i, to_page=i, start_at=i)
            out.delete_page(i + 1)
        return out.tobytes(garbage=3, deflate=True)
    finally:
        out.close()
        conv.close()


@router.post("/convert-colors", response_model=ToolResult)
def convert_colors(req: ConvertColorsRequest):
    sf = require_pdf(req.file_id)
    doc = open_pdf(req.file_id, req.password)
    n = doc.page_count
    doc.close()
    idx = _pages(req.pages, n)
    warnings: list[str] = []
    gs = ghostscript_bin()
    method = req.method
    if method == "ghostscript" and gs is None:
        raise HTTPException(status_code=501, detail="Colour conversion with Ghostscript requires Ghostscript; "
                                                    "install it and set FOLIO_GS_BIN (or use method 'rasterize').")
    if method == "auto":
        custom = (req.destination not in ("auto",) or not (req.convert_text and req.convert_vector
                                                            and req.convert_images and req.convert_shadings)
                  or req.spots_to_process)
        method = "ghostscript" if gs and not custom else "native"
    if method == "native":
        dest_icc, dest_label, w = _destination(req)
        warnings.extend(w)
        data, stats, w = convert_native(sf.fs_path, req.password, idx, req.target, dest_icc, req.intent,
                                        req.preserve_black, req.spots_to_process, req.convert_text,
                                        req.convert_vector, req.convert_images, req.convert_shadings)
        warnings.extend(w)
        out = store.save_bytes(data, with_suffix(sf.name, f"-{req.target}"), "application/pdf")
        return ToolResult(
            outputs=[file_out(out, n)],
            data={"target": req.target, "method": "native", "pages_converted": len(idx), "destination": dest_label,
                  "intent": req.intent, "preserve_black": req.preserve_black, "spots_to_process": req.spots_to_process,
                  "converted": {"colors": stats.get("colors", 0), "spots": stats.get("spots", 0),
                                "images": stats.get("images", 0), "shadings": stats.get("shadings", 0),
                                "shadings_rasterized": stats.get("shadings_rasterized", 0),
                                "forms": stats.get("forms", 0)}},
            warnings=warnings,
        )
    if method == "ghostscript":
        assert gs is not None
        with tempfile.TemporaryDirectory(prefix="folio-colors-") as tmp:
            dst = Path(tmp) / "converted.pdf"
            _convert_gs(gs, sf.fs_path, dst, req)
            data = dst.read_bytes() if len(idx) == n else _splice(sf.fs_path, dst, idx, req.password)
        if req.target == "cmyk" and not pfsettings.icc_fogra39:
            warnings.append("CMYK conversion used Ghostscript's default CMYK profile; set FOLIO_ICC_FOGRA39 for "
                            "FOGRA39.")
    else:
        data, w = _convert_rasterize(sf.fs_path, req, idx)
        warnings.extend(w)
        if method == "rasterize" and req.method == "rasterize":
            warnings.append(f"Pages were rasterised at up to {req.dpi} dpi; text is kept as an invisible, searchable "
                            "layer.")
    out = store.save_bytes(data, with_suffix(sf.name, f"-{req.target}"), "application/pdf")
    return ToolResult(
        outputs=[file_out(out, n)],
        data={"target": req.target, "method": method, "pages_converted": len(idx),
              "preserve_black": req.preserve_black, **({"dpi": req.dpi} if method == "rasterize" else {})},
        warnings=warnings,
    )


# ---- report ------------------------------------------------------------------------------------------------

_REPORT_CSS = """
* { font-family: sans-serif; }
body { font-size: 9pt; color: #1f2328; }
h1 { font-size: 20pt; margin: 0 0 4pt 0; }
h2 { font-size: 12pt; margin: 14pt 0 4pt 0; }
p { margin: 2pt 0; }
.muted { color: #6b7280; }
table { border-collapse: collapse; width: 100%; }
th { text-align: left; background-color: #f3f4f6; font-size: 8pt; }
td, th { border: 1px solid #d1d5db; padding: 3pt 4pt; vertical-align: top; }
.fail { color: #b91c1c; font-weight: bold; }
.warn { color: #b45309; font-weight: bold; }
.info { color: #1d4ed8; font-weight: bold; }
.pass { color: #15803d; font-weight: bold; }
.hit { margin: 0 0 1pt 10pt; font-size: 8pt; }
"""


def _story_pages(writer: pymupdf.DocumentWriter, html_text: str) -> None:
    story = pymupdf.Story(html=html_text, user_css=_REPORT_CSS)
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (42, 48, -42, -48)
    more = 1
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()


def _report_pdf(name: str, data: dict[str, Any]) -> bytes:
    e = html.escape
    s, docinfo = data["summary"], data["document"]
    label = {"fail": "FAIL", "warn": "WARNING", "info": "INFO", "pass": "PASS"}
    verdict = {"fail": "Errors found", "warn": "Warnings found", "pass": "No problems found"}[data["verdict"]]
    rows = "".join(
        f"<tr><td>{e(r['name'])}</td><td class='{r['status']}'>{label[r['status']]}</td>"
        f"<td>{r['count']}</td><td>{e(r['message'])}</td></tr>" for r in data["results"]
    )
    sizes = "; ".join(f"{e(ps['size'])} (pages {e(ps['pages'])})" for ps in docinfo["page_sizes"])
    intents = ", ".join(f"{e(o['subtype'])} {e(o['identifier'])}" for o in docinfo["output_intent"]) or "none"
    title = f"""
    <h1>Preflight report</h1>
    <p class="muted">{e(name)} &#183; profile: {e(data['profile']['name'])}</p>
    <h2 class="{data['verdict']}">{verdict}</h2>
    <table><tr><th>Errors</th><th>Warnings</th><th>Info</th><th>Passed</th></tr>
    <tr><td class="fail">{s['errors']}</td><td class="warn">{s['warnings']}</td><td class="info">{s['infos']}</td>
    <td class="pass">{s['passed']}</td></tr></table>
    <h2>Document</h2>
    <table>
    <tr><td>PDF version</td><td>{e(docinfo['pdf_version'])}</td></tr>
    <tr><td>Pages</td><td>{docinfo['page_count']} (checked: {e(docinfo['pages_checked'])})</td></tr>
    <tr><td>File size</td><td>{docinfo['file_size'] / 1024:.1f} KB</td></tr>
    <tr><td>Page sizes</td><td>{sizes}</td></tr>
    <tr><td>Output intent</td><td>{intents}</td></tr>
    <tr><td>Standards claimed</td><td>{e(', '.join(docinfo['standards_claimed']) or 'none')}</td></tr>
    <tr><td>Tagged</td><td>{'yes' if docinfo['tagged'] else 'no'}</td></tr>
    </table>
    <h2>Summary</h2>
    <table><tr><th>Check</th><th>Result</th><th>Count</th><th>Message</th></tr>{rows}</table>
    """
    parts = []
    for r in data["results"]:
        if not r["hits"]:
            continue
        lines = "".join(
            f"<p class='hit'>{'p. ' + str(h['page']) if h.get('page') else 'document'} &#8212; {e(h['detail'])}</p>"
            for h in r["hits"]
        )
        more = f"<p class='hit muted'>... {r['count'] - len(r['hits'])} more</p>" if r.get("hits_truncated") else ""
        parts.append(f"<h2><span class='{r['status']}'>{label[r['status']]}</span> {e(r['name'])}</h2>"
                     f"<p class='muted'>{e(r['message'])}</p>{lines}{more}")
    findings = "<h1>Findings</h1>" + ("".join(parts) or "<p>No findings.</p>")
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    _story_pages(writer, title)
    _story_pages(writer, findings)
    writer.close()
    doc = pymupdf.open("pdf", buf.getvalue())
    try:
        total = doc.page_count
        for i, page in enumerate(doc):
            page.insert_text((42, page.rect.height - 24), f"AM PDF Editor preflight - {name} - page {i + 1} of {total}",
                             fontsize=7, color=(0.45, 0.45, 0.45))
        doc.set_metadata({"title": f"Preflight report: {name}", "creator": "AM PDF Editor"})
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


class ReportRequest(RunRequest):
    pass


@router.post("/report", response_model=ToolResult)
def report(req: ReportRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    sf = require_pdf(req.file_id)
    profile, checks = _resolve_profile(db, principal.subject, req.profile_id, req.profile_name, req.checks)
    if not checks:
        raise HTTPException(status_code=400, detail="The profile has no checks")
    data = _preflight_path(sf.fs_path, sf.name, req.password, req.pages, checks, profile)
    pdf_bytes = _report_pdf(sf.name, data)
    out = store.save_bytes(pdf_bytes, with_suffix(sf.name, "-preflight-report"), "application/pdf")
    return ToolResult(outputs=[file_out(out)], data=data)

