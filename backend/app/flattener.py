"""Transparency flattener shared by the PDF Optimizer, Print Production and Preflight.

How it works (Acrobat's flattener in miniature):

1. **Region detection.** Each page's content stream is walked with pikepdf while tracking the
   graphics state (CTM, constant alpha ``ca``/``CA``, soft masks, blend modes, the clip and the
   text state). Every painting operation gets a bounding box in default user space: paths from
   their points, images and inline images from the unit square, form XObjects from their
   ``/BBox``, shadings from the clip in force, and text from the font's glyph widths. An object
   is *transparent* when it is painted under ``ca``/``CA`` < 1, a soft mask or a non-Normal blend
   mode, is an image with ``/SMask``/``/SMaskInData``, a pattern with transparency, or a form
   XObject that contains transparency or is a knockout group.
2. **Rasterising only the regions.** The bounding boxes of the transparent objects are merged
   into regions. PyMuPDF renders the original page clipped to each region (at the line-art,
   gradient or raster resolution, depending on what the region holds) and the image is placed
   under the page content.
3. **Keeping vectors.** The transparent objects are removed from the content stream. Opaque
   paths, images, shadings and forms that overlap a region are drawn inside an even-odd clip that
   excludes the regions, so outside the regions everything stays vector and inside the regions the
   rendered composite shows. Opaque text painted above the transparency stays live vector text;
   text that sat under or inside transparency (or every text in a region with *convert text to
   outlines*) is switched to render mode 3, so it stays extractable and searchable in its original
   font while its pixels come from the raster.
4. **Clean-up.** The page's transparency group is removed and its ExtGStates lose their alpha,
   soft masks and blend modes; resources that are no longer drawn are dropped from the page.

Pages whose content cannot be analysed fall back to full-page rasterisation with the words laid
back on as invisible text.
"""

from __future__ import annotations

import io
import math
import re
import zlib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pikepdf
import pymupdf
from pikepdf import Array, Dictionary, Name, Operator

Highlight = Literal["transparent-objects", "affected-objects", "rasterized-regions", "text-outlined"]
HIGHLIGHTS: tuple[str, ...] = ("transparent-objects", "affected-objects", "rasterized-regions", "text-outlined")


# ---- options and presets --------------------------------------------------------------------------


@dataclass
class FlattenOptions:
    raster_dpi: int = 300  # images and other raster-like regions
    line_art_dpi: int = 1200  # regions holding text or strokes
    gradient_dpi: int = 300  # regions holding shadings
    convert_text_to_outlines: bool = False  # text inside regions becomes part of the raster
    clip_complex_regions: bool = True  # separate regions per cluster (False: one box per page)
    #: colour space of the rasterised regions; "auto" = the page's blending space (the page group /CS, else
    #: a CMYK output intent, else CMYK when the page paints only CMYK/grey colour), like Acrobat
    raster_colorspace: Literal["auto", "rgb", "cmyk"] = "auto"
    max_region_pixels: int = 40_000_000

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> FlattenOptions:
        d = d or {}
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__ and v is not None}
        return cls(**known)


FLATTENER_PRESETS: dict[str, dict[str, Any]] = {
    "low": {
        "name": "Low resolution",
        "description": "Small files for screen proofs: 150 ppi rasters, 300 ppi line art, text in flattened areas "
                       "becomes artwork.",
        "settings": {"raster_dpi": 150, "line_art_dpi": 300, "gradient_dpi": 150, "convert_text_to_outlines": True,
                     "clip_complex_regions": False},
    },
    "medium": {
        "name": "Medium resolution",
        "description": "Desktop and office printing: 300 ppi rasters, 600 ppi line art, live text.",
        "settings": {"raster_dpi": 300, "line_art_dpi": 600, "gradient_dpi": 150, "convert_text_to_outlines": False,
                     "clip_complex_regions": True},
    },
    "high": {
        "name": "High resolution",
        "description": "Press output: 300 ppi rasters, 1200 ppi line art and text, 300 ppi gradients, live text, "
                       "precise region clipping.",
        "settings": {"raster_dpi": 300, "line_art_dpi": 1200, "gradient_dpi": 300, "convert_text_to_outlines": False,
                     "clip_complex_regions": True},
    },
}


def preset_options(preset: str | None, overrides: dict[str, Any] | None = None) -> FlattenOptions:
    base = dict(FLATTENER_PRESETS.get(preset or "high", FLATTENER_PRESETS["high"])["settings"])
    base.update({k: v for k, v in (overrides or {}).items() if v is not None})
    return FlattenOptions.from_dict(base)


# ---- small helpers -------------------------------------------------------------------------------

_IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
Box = tuple[float, float, float, float]


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _is_dict(o: Any) -> bool:
    return isinstance(o, Dictionary | pikepdf.Stream)


def _get(d: Any, key: str, default: Any = None) -> Any:
    if not _is_dict(d):
        return default
    try:
        v = d.get(key)
    except Exception:  # noqa: BLE001 - broken references read as missing
        return default
    return default if v is None else v


def _nm(o: Any) -> str:
    s = str(o) if o is not None else ""
    return s[1:] if s.startswith("/") else s


def _key(o: Any) -> Any:
    try:
        return o.objgen if o.is_indirect else id(o)
    except Exception:  # noqa: BLE001
        return id(o)


def _mul(m: tuple[float, ...], n: tuple[float, ...]) -> tuple[float, ...]:
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D, e * A + f * C + E, e * B + f * D + F)


def _inv(m: tuple[float, ...]) -> tuple[float, ...] | None:
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return None
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, ic, id_, -(e * ia + f * ic), -(e * ib + f * id_))


def _apply(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    return (x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5])


def _matrix(o: Any) -> tuple[float, ...]:
    try:
        vals = tuple(_f(v) for v in o)
        return vals if len(vals) == 6 else _IDENT
    except TypeError:
        return _IDENT


def _bbox_of(points: list[tuple[float, float]]) -> Box | None:
    if not points:
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _xform_box(m: tuple[float, ...], box: Box) -> Box:
    x0, y0, x1, y1 = box
    return _bbox_of([_apply(m, x, y) for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))])  # type: ignore[return-value]


def _box(o: Any) -> Box | None:
    try:
        x0, y0, x1, y1 = (_f(v) for v in o)
    except (TypeError, ValueError):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _intersect(a: Box | None, b: Box | None) -> Box | None:
    if a is None:
        return b
    if b is None:
        return a
    r = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return r if r[2] > r[0] and r[3] > r[1] else None


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _pad(b: Box, d: float) -> Box:
    return (b[0] - d, b[1] - d, b[2] + d, b[3] + d)


def _union(a: Box, b: Box) -> Box:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _inherited(page_obj: Any, key: str) -> Any:
    node, hops = page_obj, 0
    while _is_dict(node) and hops < 64:
        v = _get(node, key)
        if v is not None:
            return v
        node, hops = _get(node, "/Parent"), hops + 1
    return None


def _num(v: float) -> Decimal:
    return Decimal(f"{v:.6f}").normalize() if abs(v) >= 1e-9 else Decimal(0)


def merge_boxes(boxes: list[Box], gap: float = 0.5) -> list[Box]:
    """Merge overlapping (or nearly touching) boxes until no two overlap."""
    out = [tuple(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        res: list[Box] = []
        for b in out:
            for k, r in enumerate(res):
                if _overlaps(_pad(b, gap), r):
                    res[k] = _union(r, b)
                    changed = True
                    break
            else:
                res.append(b)  # type: ignore[arg-type]
        out = res
    return out  # type: ignore[return-value]


# ---- transparency in resources -------------------------------------------------------------------


def gs_transparency(gs: Any) -> list[str]:
    """Reasons an ExtGState dictionary makes painting transparent (empty when it does not)."""
    out = []
    if not _is_dict(gs):
        return out
    for k, what in (("/ca", "fill opacity"), ("/CA", "stroke opacity")):
        v = _get(gs, k)
        if v is not None and _f(v, 1.0) < 1.0:
            out.append(f"{what} {_f(v):.2f}")
    sm = _get(gs, "/SMask")
    if sm is not None and not (isinstance(sm, Name) and str(sm) == "/None"):
        out.append("soft mask")
    bm = _get(gs, "/BM")
    if isinstance(bm, Array) and len(bm):
        bm = bm[0]
    if bm is not None and _nm(bm) not in ("Normal", "Compatible", ""):
        out.append(f"blend mode {_nm(bm)}")
    return out


def resources_use_transparency(res: Any, seen: set | None = None, depth: int = 0) -> bool:
    """True when a resource dictionary (recursively, through forms, patterns and Type 3 fonts) uses
    constant alpha, soft masks, blend modes, knockout groups or images with alpha."""
    seen = set() if seen is None else seen
    if not _is_dict(res) or depth > 16:
        return False
    k = _key(res)
    if k in seen:
        return False
    seen.add(k)
    for gk in list((_get(res, "/ExtGState") or Dictionary()).keys()):
        if gs_transparency(_get(_get(res, "/ExtGState"), gk)):
            return True
    xos = _get(res, "/XObject")
    for xk in list(xos.keys()) if _is_dict(xos) else []:
        xo = _get(xos, xk)
        st = _nm(_get(xo, "/Subtype"))
        if st == "Image":
            if _get(xo, "/SMask") is not None or int(_f(_get(xo, "/SMaskInData"), 0)) > 0:
                return True
        elif st == "Form":
            if _get(_get(xo, "/Group"), "/K") is True:
                return True
            if resources_use_transparency(_get(xo, "/Resources"), seen, depth + 1):
                return True
    pats = _get(res, "/Pattern")
    for pk in list(pats.keys()) if _is_dict(pats) else []:
        pat = _get(pats, pk)
        if gs_transparency(_get(pat, "/ExtGState")):
            return True
        if resources_use_transparency(_get(pat, "/Resources"), seen, depth + 1):
            return True
    fonts = _get(res, "/Font")
    for fk in list(fonts.keys()) if _is_dict(fonts) else []:
        f = _get(fonts, fk)
        if _nm(_get(f, "/Subtype")) == "Type3" and resources_use_transparency(_get(f, "/Resources"), seen, depth + 1):
            return True
    return False


def page_uses_transparency(page: pikepdf.Page) -> bool:
    return resources_use_transparency(_inherited(page.obj, "/Resources"))


def transparent_pages(pdf: pikepdf.Pdf) -> list[int]:
    return [i for i, p in enumerate(pdf.pages) if page_uses_transparency(p)]


# ---- text widths -----------------------------------------------------------------------------------


class _FontInfo:
    """Glyph widths of a font dictionary, in text space units per 1 pt of font size."""

    def __init__(self, font: Any) -> None:
        self.two_byte = False
        self.widths: dict[int, float] = {}
        self.default = 0.5
        self.scale = 0.001
        sub = _nm(_get(font, "/Subtype"))
        try:
            if sub == "Type0":
                self.two_byte = True
                desc = _get(font, "/DescendantFonts")
                d0 = desc[0] if isinstance(desc, Array) and len(desc) else None
                self.default = _f(_get(d0, "/DW"), 1000.0) / 1000.0
                w = _get(d0, "/W")
                if isinstance(w, Array):
                    i = 0
                    items = list(w)
                    while i < len(items) - 1:
                        first = int(_f(items[i]))
                        nxt = items[i + 1]
                        if isinstance(nxt, Array):
                            for j, v in enumerate(nxt):
                                self.widths[first + j] = _f(v) / 1000.0
                            i += 2
                        elif i + 2 < len(items):
                            last, v = int(_f(nxt)), _f(items[i + 2]) / 1000.0
                            for c in range(first, min(last, first + 65536) + 1):
                                self.widths[c] = v
                            i += 3
                        else:
                            break
            else:
                if sub == "Type3":
                    fm = _matrix(_get(font, "/FontMatrix"))
                    self.scale = abs(fm[0]) or 0.001
                first = int(_f(_get(font, "/FirstChar"), 0))
                ws = _get(font, "/Widths")
                if isinstance(ws, Array):
                    for j, v in enumerate(ws):
                        self.widths[first + j] = _f(v) * self.scale
                miss = _get(_get(font, "/FontDescriptor"), "/MissingWidth")
                self.default = _f(miss) * self.scale if miss is not None and _f(miss) > 0 else (
                    0.6 if not self.widths else sum(self.widths.values()) / max(len(self.widths), 1))
        except Exception:  # noqa: BLE001 - unusual font dictionaries fall back to an average width
            self.widths = {}

    def codes(self, data: bytes) -> list[int]:
        if self.two_byte:
            return [(data[i] << 8) | (data[i + 1] if i + 1 < len(data) else 0) for i in range(0, len(data), 2)]
        return list(data)

    def width(self, code: int) -> float:
        return self.widths.get(code, self.default)


# ---- analysis ---------------------------------------------------------------------------------------


@dataclass
class PaintObject:
    """One painting operation at the top level of a page's content stream."""

    index: int  # instruction index of the painting operator
    start: int  # first instruction of the object (path construction start, or the operator itself)
    kind: str  # path | stroke | text | image | inline-image | shading | form
    bbox: Box | None
    transparent: bool
    reasons: list[str] = field(default_factory=list)
    clip_path: bool = False  # the path is also used as a clip (W/W*): never wrapped
    ctm: tuple[float, ...] = _IDENT
    tr: int = 0
    stroke: bool = False
    shading: bool = False


@dataclass
class PageAnalysis:
    ok: bool
    objects: list[PaintObject] = field(default_factory=list)
    regions: list[Box] = field(default_factory=list)
    error: str | None = None
    page_box: Box = (0.0, 0.0, 612.0, 792.0)

    @property
    def transparent(self) -> list[PaintObject]:
        return [o for o in self.objects if o.transparent]

    def affected(self) -> list[PaintObject]:
        return [o for o in self.objects if not o.transparent and o.bbox and o.kind != "text"
                and any(_overlaps(o.bbox, r) for r in self.regions)]

    def outlined_text(self, opts: FlattenOptions) -> list[PaintObject]:
        return [o for o in self.objects if o.kind == "text" and _text_hidden(o, self, opts)]


@dataclass
class _GS:
    ctm: tuple[float, ...] = _IDENT
    fill_t: tuple[str, ...] = ()
    stroke_t: tuple[str, ...] = ()
    all_t: tuple[str, ...] = ()  # soft mask / blend mode (both fill and stroke)
    fill_pat_t: tuple[str, ...] = ()
    stroke_pat_t: tuple[str, ...] = ()
    clip: Box | None = None
    # text state
    font: Any = None
    fs: float = 0.0
    tc: float = 0.0
    tw: float = 0.0
    tz: float = 1.0
    tl: float = 0.0
    ts: float = 0.0
    tr: int = 0


_FILL_OPS = {"f", "F", "f*", "B", "B*", "b", "b*"}
_STROKE_OPS = {"S", "s", "B", "B*", "b", "b*"}
_PAINT_OPS = _FILL_OPS | _STROKE_OPS | {"n"}
_PATH_OPS = {"m", "l", "c", "v", "y", "h", "re"}
_TEXT_SHOW = {"Tj", "TJ", "'", '"'}


def _copy(st: _GS) -> _GS:
    return _GS(**st.__dict__)


class _Analyzer:
    def __init__(self, pdf_page: pikepdf.Page) -> None:
        self.page = pdf_page
        self.res = _inherited(pdf_page.obj, "/Resources")
        self.fonts: dict[Any, _FontInfo] = {}
        self.form_t: dict[Any, list[str]] = {}

    def _font(self, font: Any) -> _FontInfo:
        k = _key(font)
        if k not in self.fonts:
            self.fonts[k] = _FontInfo(font)
        return self.fonts[k]

    def _pattern_t(self, name: Any) -> tuple[str, ...]:
        pat = _get(_get(self.res, "/Pattern"), str(name))
        if not _is_dict(pat):
            return ()
        reasons = gs_transparency(_get(pat, "/ExtGState"))
        if resources_use_transparency(_get(pat, "/Resources")):
            reasons.append("pattern with transparency")
        return tuple(f"pattern: {r}" for r in reasons)

    def _form_t(self, xo: Any) -> list[str]:
        k = _key(xo)
        if k not in self.form_t:
            r = []
            if _get(_get(xo, "/Group"), "/K") is True:
                r.append("knockout group")
            if resources_use_transparency(_get(xo, "/Resources")):
                r.append("form XObject containing transparency")
            self.form_t[k] = r
        return self.form_t[k]

    def run(self, instrs: list) -> list[PaintObject]:
        objs: list[PaintObject] = []
        st = _GS()
        stack: list[_GS] = []
        path: list[tuple[float, float]] = []
        path_start: int | None = None
        clip_pending = False
        tm = tlm = _IDENT
        for i, ins in enumerate(instrs):
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                reasons = list(st.fill_t + st.all_t)
                bbox = _xform_box(st.ctm, (0, 0, 1, 1))
                objs.append(PaintObject(i, i, "inline-image", bbox, bool(reasons), reasons, ctm=st.ctm))
                continue
            op = str(ins.operator)
            a = ins.operands
            if op == "q":
                stack.append(_copy(st))
            elif op == "Q":
                if stack:
                    st = stack.pop()
            elif op == "cm" and len(a) == 6:
                st.ctm = _mul(tuple(_f(v) for v in a), st.ctm)
            elif op == "gs" and a:
                gsd = _get(_get(self.res, "/ExtGState"), str(a[0]))
                if _is_dict(gsd):
                    for key, attr in (("/ca", "fill_t"), ("/CA", "stroke_t")):
                        v = _get(gsd, key)
                        if v is not None:
                            setattr(st, attr, (f"{'fill' if key == '/ca' else 'stroke'} opacity {_f(v):.2f}",)
                                    if _f(v, 1) < 1 else ())
                    other = []
                    sm = _get(gsd, "/SMask")
                    if sm is not None:
                        if not (isinstance(sm, Name) and str(sm) == "/None"):
                            other.append("soft mask")
                    else:
                        other.extend(r for r in st.all_t if r == "soft mask")
                    bm = _get(gsd, "/BM")
                    if isinstance(bm, Array) and len(bm):
                        bm = bm[0]
                    if bm is not None:
                        if _nm(bm) not in ("Normal", "Compatible"):
                            other.append(f"blend mode {_nm(bm)}")
                    else:
                        other.extend(r for r in st.all_t if r.startswith("blend"))
                    st.all_t = tuple(other)
            elif op in _PATH_OPS:
                if path_start is None:
                    path_start = i
                if op in ("m", "l") and len(a) >= 2:
                    path.append(_apply(st.ctm, _f(a[0]), _f(a[1])))
                elif op in ("c", "v", "y") and len(a) >= 4:
                    for j in range(0, len(a) - 1, 2):
                        path.append(_apply(st.ctm, _f(a[j]), _f(a[j + 1])))
                elif op == "re" and len(a) == 4:
                    x, y, w, h = (_f(v) for v in a)
                    path.extend(_apply(st.ctm, px, py) for px, py in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)))
            elif op in ("W", "W*"):
                clip_pending = True
            elif op in _PAINT_OPS:
                bbox = _bbox_of(path)
                if op in _STROKE_OPS and bbox is not None:
                    bbox = _pad(bbox, 2.0)  # line width and joins reach past the path points
                if op != "n":
                    reasons: list[str] = []
                    if op in _FILL_OPS:
                        reasons += list(st.fill_t + st.fill_pat_t)
                    if op in _STROKE_OPS:
                        reasons += list(st.stroke_t + st.stroke_pat_t)
                    reasons += list(st.all_t)
                    vis = _intersect(bbox, st.clip) if bbox else None
                    objs.append(PaintObject(i, path_start if path_start is not None else i,
                                            "stroke" if op in ("S", "s") else "path", vis or bbox,
                                            bool(reasons), list(dict.fromkeys(reasons)), clip_path=clip_pending,
                                            ctm=st.ctm, stroke=op in _STROKE_OPS))
                if clip_pending and bbox is not None:
                    st.clip = _intersect(st.clip, bbox) or (0.0, 0.0, 0.0, 0.0)
                path, path_start, clip_pending = [], None, False
            elif op in ("cs", "sc", "g", "rg", "k"):
                st.fill_pat_t = ()
            elif op in ("CS", "SC", "G", "RG", "K"):
                st.stroke_pat_t = ()
            elif op in ("scn", "SCN"):
                t = self._pattern_t(a[-1]) if a and isinstance(a[-1], Name) else ()
                if op == "scn":
                    st.fill_pat_t = t
                else:
                    st.stroke_pat_t = t
            elif op == "sh" and a:
                sh = _get(_get(self.res, "/Shading"), str(a[0]))
                bbox = st.clip
                shb = _box(_get(sh, "/BBox"))
                if shb is not None:
                    bbox = _intersect(bbox, _xform_box(st.ctm, shb)) if bbox else _xform_box(st.ctm, shb)
                reasons = list(st.fill_t + st.all_t)
                objs.append(PaintObject(i, i, "shading", bbox, bool(reasons), reasons, ctm=st.ctm, shading=True))
            elif op == "Do" and a:
                xo = _get(_get(self.res, "/XObject"), str(a[0]))
                if not isinstance(xo, pikepdf.Stream):
                    continue
                sub = _nm(_get(xo, "/Subtype"))
                if sub == "Image":
                    reasons = list(st.fill_t + st.all_t)
                    if _get(xo, "/SMask") is not None:
                        reasons.append("image with a soft mask (alpha channel)")
                    if int(_f(_get(xo, "/SMaskInData"), 0)) > 0:
                        reasons.append("JPEG 2000 image with alpha")
                    bbox = _intersect(_xform_box(st.ctm, (0, 0, 1, 1)), st.clip) or _xform_box(st.ctm, (0, 0, 1, 1))
                    objs.append(PaintObject(i, i, "image", bbox, bool(reasons), reasons, ctm=st.ctm))
                elif sub == "Form":
                    fm = _mul(_matrix(_get(xo, "/Matrix", _IDENT)), st.ctm)
                    fb = _box(_get(xo, "/BBox")) or (0, 0, 0, 0)
                    bbox = _intersect(_xform_box(fm, fb), st.clip) or _xform_box(fm, fb)
                    reasons = list(self._form_t(xo))
                    if reasons:
                        reasons += list(st.fill_t + st.stroke_t + st.all_t)
                    elif st.fill_t or st.stroke_t or st.all_t:
                        reasons = list(st.fill_t + st.stroke_t + st.all_t)
                    objs.append(PaintObject(i, i, "form", bbox, bool(reasons), list(dict.fromkeys(reasons)),
                                            ctm=st.ctm))
            # ---- text ----
            elif op == "BT":
                tm = tlm = _IDENT
            elif op == "Tf" and len(a) >= 2:
                st.font = _get(_get(self.res, "/Font"), str(a[0]))
                st.fs = _f(a[1])
            elif op == "Tc" and a:
                st.tc = _f(a[0])
            elif op == "Tw" and a:
                st.tw = _f(a[0])
            elif op == "Tz" and a:
                st.tz = _f(a[0], 100) / 100.0
            elif op == "TL" and a:
                st.tl = _f(a[0])
            elif op == "Ts" and a:
                st.ts = _f(a[0])
            elif op == "Tr" and a:
                st.tr = int(_f(a[0]))
            elif op in ("Td", "TD") and len(a) >= 2:
                tx, ty = _f(a[0]), _f(a[1])
                if op == "TD":
                    st.tl = -ty
                tlm = _mul((1, 0, 0, 1, tx, ty), tlm)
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
                bbox, tm = self._show(op, a, st, tm)
                reasons: list[str] = []
                if st.tr in (0, 2, 4, 6):
                    reasons += list(st.fill_t + st.fill_pat_t)
                if st.tr in (1, 2, 5, 6):
                    reasons += list(st.stroke_t + st.stroke_pat_t)
                if st.tr not in (3, 7):
                    reasons += list(st.all_t)
                vis = _intersect(bbox, st.clip) if bbox else None
                objs.append(PaintObject(i, i, "text", vis or bbox, bool(reasons) and st.tr not in (3, 7),
                                        list(dict.fromkeys(reasons)), ctm=st.ctm, tr=st.tr))
        return objs

    def _show(self, op: str, a: list, st: _GS, tm: tuple[float, ...]) -> tuple[Box | None, tuple[float, ...]]:
        fi = self._font(st.font) if st.font is not None else _FontInfo(None)
        fs = st.fs or 0.0
        items: list[Any]
        if op == "TJ":
            items = list(a[0]) if a and isinstance(a[0], Array) else []
        else:
            items = [a[-1]] if a else []
        x = 0.0
        for it in items:
            if isinstance(it, pikepdf.String):
                data = bytes(it)
                for code in fi.codes(data):
                    adv = fi.width(code) * fs + st.tc
                    if not fi.two_byte and code == 32:
                        adv += st.tw
                    x += adv * st.tz
            else:
                x -= _f(it) / 1000.0 * fs * st.tz
        trm = _mul(tm, st.ctm)
        h = abs(fs) if fs else 1.0
        box = _xform_box(trm, (min(0.0, x), st.ts - 0.3 * h, max(0.0, x), st.ts + 1.05 * h))
        new_tm = _mul((1, 0, 0, 1, x, 0), tm)
        return _pad(box, 0.5), new_tm


def _page_box(page_obj: Any) -> Box:
    media = _box(_inherited(page_obj, "/MediaBox")) or (0.0, 0.0, 612.0, 792.0)
    crop = _box(_inherited(page_obj, "/CropBox"))
    return _intersect(media, crop) or media if crop else media


def analyze_page(page: pikepdf.Page, opts: FlattenOptions | None = None) -> PageAnalysis:
    """Find the transparent objects of a page and the regions to rasterise."""
    opts = opts or FlattenOptions()
    pbox = _page_box(page.obj)
    try:
        instrs = list(pikepdf.parse_content_stream(page))
    except Exception as e:  # noqa: BLE001
        return PageAnalysis(False, error=f"content stream could not be parsed: {e}", page_box=pbox)
    try:
        objs = _Analyzer(page).run(instrs)
    except Exception as e:  # noqa: BLE001 - analysis must never sink the job
        return PageAnalysis(False, error=f"content could not be analysed: {e}", page_box=pbox)
    boxes: list[Box] = []
    unknown = False
    for o in objs:
        if not o.transparent:
            continue
        if o.bbox is None:
            unknown = True
            continue
        b = _intersect(_pad(o.bbox, 1.0), pbox)
        if b is not None:
            boxes.append(b)
    if unknown:
        boxes.append(pbox)
    regions = merge_boxes(boxes)
    if regions and not opts.clip_complex_regions:
        u = regions[0]
        for r in regions[1:]:
            u = _union(u, r)
        regions = [u]
    if len(regions) > 400:
        return PageAnalysis(False, objs, regions, "too many separate transparent regions", pbox)
    return PageAnalysis(True, objs, regions, None, pbox)


def _text_hidden(o: PaintObject, an: PageAnalysis, opts: FlattenOptions) -> bool:
    """Text whose pixels come from the raster: transparent, under later transparency, or outlined."""
    if o.kind != "text" or o.tr in (3, 7) or o.bbox is None:
        return False
    if o.transparent:
        return True
    if not any(_overlaps(o.bbox, r) for r in an.regions):
        return False
    if opts.convert_text_to_outlines:
        return True
    return any(t.index > o.index and t.bbox is not None and _overlaps(t.bbox, o.bbox) for t in an.transparent)


# ---- rewriting -------------------------------------------------------------------------------------


def _clip_ops(regions: list[Box], page_box: Box, ctm: tuple[float, ...]) -> list | None:
    inv = _inv(ctm)
    if inv is None:
        return None
    big = _pad(page_box, 10.0)
    ops: list = [([], Operator("q")), ([_num(v) for v in inv], Operator("cm"))]
    for x0, y0, x1, y1 in [big, *regions]:
        ops.append(([_num(x0), _num(y0), _num(x1 - x0), _num(y1 - y0)], Operator("re")))
    ops += [([], Operator("W*")), ([], Operator("n")), ([_num(v) for v in ctm], Operator("cm"))]
    return ops


def _region_dpi(region: Box, an: PageAnalysis, opts: FlattenOptions) -> int:
    dpi = opts.raster_dpi
    for o in an.objects:
        if o.bbox is None or not _overlaps(o.bbox, region):
            continue
        if o.kind in ("text", "stroke") or o.stroke:
            dpi = max(dpi, opts.line_art_dpi)
        elif o.kind == "shading":
            dpi = max(dpi, opts.gradient_dpi)
    w_in, h_in = (region[2] - region[0]) / 72.0, (region[3] - region[1]) / 72.0
    cap = int(math.sqrt(opts.max_region_pixels / max(w_in * h_in, 1e-6)))
    return max(36, min(dpi, cap))


def _render_region(mpage: pymupdf.Page, region: Box, dpi: int, cs: str) -> tuple[bytes, int, int, Box, str]:
    """Render the PDF-space ``region`` of the unrotated page; returns (flate data, w, h, covered box, cs)."""
    tm = mpage.transformation_matrix
    clip = pymupdf.Rect(region) * tm
    clip.normalize()
    colorspace = pymupdf.csCMYK if cs == "cmyk" else pymupdf.csRGB
    pix = mpage.get_pixmap(dpi=dpi, clip=clip, annots=False, alpha=False, colorspace=colorspace)
    zoom = dpi / 72.0
    covered_mu = pymupdf.Rect(pix.x / zoom, pix.y / zoom, (pix.x + pix.width) / zoom, (pix.y + pix.height) / zoom)
    covered = covered_mu * ~tm
    covered.normalize()
    data = zlib.compress(pix.samples, 6)
    return data, pix.width, pix.height, (covered.x0, covered.y0, covered.x1, covered.y1), cs


def _sanitize_extgstates(pdf: pikepdf.Pdf, res: Dictionary) -> None:
    egs = _get(res, "/ExtGState")
    if not _is_dict(egs):
        return
    new = Dictionary()
    for k in list(egs.keys()):
        gs = egs[k]
        if _is_dict(gs) and gs_transparency(gs):
            drop = ("/ca", "/CA", "/SMask", "/BM", "/AIS", "/TK")
            cp = Dictionary({kk: gs[kk] for kk in gs.keys() if kk not in drop})
            new[k] = pdf.make_indirect(cp)
        else:
            new[k] = gs
    res.ExtGState = new


def _names_used(instrs: list) -> set[str]:
    used: set[str] = set()
    for ins in instrs:
        if isinstance(ins, pikepdf.ContentStreamInlineImage):
            continue
        operands = ins.operands if hasattr(ins, "operands") else ins[0]
        for v in operands:
            if isinstance(v, Name):
                used.add(str(v))
            elif isinstance(v, Array):
                used.update(str(x) for x in v if isinstance(x, Name))
    return used


def _prune(res: Dictionary, used: set[str]) -> None:
    for cat in ("/XObject", "/Pattern", "/Shading", "/ExtGState"):
        d = _get(res, cat)
        if not _is_dict(d):
            continue
        keep = Dictionary({k: d[k] for k in d.keys() if k in used})
        res[cat] = keep


def _strip_groups(res: Any, seen: set, depth: int = 0) -> None:
    """Drop transparency groups from forms reachable from the page (they paint opaque content now)."""
    xos = _get(res, "/XObject")
    if not _is_dict(xos) or depth > 12:
        return
    for k in list(xos.keys()):
        xo = xos[k]
        if not isinstance(xo, pikepdf.Stream) or _nm(_get(xo, "/Subtype")) != "Form":
            continue
        kk = _key(xo)
        if kk in seen:
            continue
        seen.add(kk)
        if _nm(_get(_get(xo, "/Group"), "/S")) == "Transparency" and not resources_use_transparency(
                _get(xo, "/Resources")):
            del xo["/Group"]
        _strip_groups(_get(xo, "/Resources"), seen, depth + 1)


@dataclass
class PageResult:
    page: int
    mode: str  # regions | full-page | none | failed
    regions: int = 0
    transparent_objects: int = 0
    text_kept_vector: int = 0
    text_hidden: int = 0
    dpi: list[int] = field(default_factory=list)
    note: str = ""


def _space_components(cs: Any) -> int | None:
    """Number of colour components of a page-group / output-intent colour space (None if unknown)."""
    try:
        if isinstance(cs, Name):
            return {"/DeviceCMYK": 4, "/DeviceRGB": 3, "/DeviceGray": 1, "/CalRGB": 3, "/CalGray": 1}.get(str(cs))
        if isinstance(cs, Array) and len(cs) >= 2:
            fam = str(cs[0])
            if fam == "/ICCBased":
                return int(cs[1].get("/N", 0)) or None
            if fam in ("/CalRGB", "/Lab"):
                return 3
            if fam == "/CalGray":
                return 1
    except Exception:  # noqa: BLE001
        return None
    return None


_RGB_OPS = re.compile(rb"(?<![A-Za-z])(rg|RG)(?![A-Za-z])")
_CMYK_OPS = re.compile(rb"(?<![A-Za-z])(k|K)(?![A-Za-z])")


def blending_space(pdf: pikepdf.Pdf, page: pikepdf.Page) -> Literal["rgb", "cmyk"]:
    """The space flattened regions are rendered in: the page group's /CS, else a CMYK output intent,
    else CMYK when the page content sets CMYK colours and no RGB ones."""
    n = _space_components(_get(_get(page.obj, "/Group"), "/CS"))
    if n == 4:
        return "cmyk"
    if n == 3:
        return "rgb"
    try:
        for oi in _get(pdf.Root, "/OutputIntents") or []:
            prof = _get(oi, "/DestOutputProfile")
            if isinstance(prof, pikepdf.Stream) and int(prof.get("/N", 0)) == 4:
                return "cmyk"
    except Exception:  # noqa: BLE001
        pass
    try:
        raw = page.obj.Contents.read_bytes() if isinstance(_get(page.obj, "/Contents"), pikepdf.Stream) else b"".join(
            c.read_bytes() for c in (_get(page.obj, "/Contents") or []))
    except Exception:  # noqa: BLE001
        return "rgb"
    if _CMYK_OPS.search(raw) and not _RGB_OPS.search(raw):
        return "cmyk"
    return "rgb"


def flatten_page_regions(pdf: pikepdf.Pdf, page: pikepdf.Page, mpage: pymupdf.Page, an: PageAnalysis,
                         opts: FlattenOptions) -> PageResult:
    """Rewrite one page in ``pdf`` using rendering from ``mpage`` (the same page, original content)."""
    instrs = list(pikepdf.parse_content_stream(page))
    by_start: dict[int, PaintObject] = {}
    by_index: dict[int, PaintObject] = {}
    for o in an.objects:
        by_index[o.index] = o
        by_start.setdefault(o.start, o)
    res = _inherited(page.obj, "/Resources")
    res = Dictionary({k: res[k] for k in res.keys()}) if _is_dict(res) else Dictionary()
    xobjs = _get(res, "/XObject")
    xobjs = Dictionary({k: xobjs[k] for k in xobjs.keys()}) if _is_dict(xobjs) else Dictionary()

    # rasters under everything
    head: list = []
    dpis = []
    space = blending_space(pdf, page) if opts.raster_colorspace == "auto" else opts.raster_colorspace
    for n, region in enumerate(an.regions):
        dpi = _region_dpi(region, an, opts)
        dpis.append(dpi)
        data, w, h, cov, cs = _render_region(mpage, region, dpi, space)
        img = pdf.make_stream(data)
        img.Type, img.Subtype = Name.XObject, Name.Image
        img.Width, img.Height, img.BitsPerComponent = w, h, 8
        img.ColorSpace = Name.DeviceCMYK if cs == "cmyk" else Name.DeviceRGB
        img.Filter = Name.FlateDecode
        name = f"/FolioFlat{n}"
        while name in xobjs:
            name += "x"
        xobjs[name] = img
        x0, y0, x1, y1 = cov
        head += [([], Operator("q")),
                 ([_num(x1 - x0), 0, 0, _num(y1 - y0), _num(x0), _num(y0)], Operator("cm")),
                 ([Name(name)], Operator("Do")), ([], Operator("Q"))]
    res.XObject = xobjs

    out: list = list(head)
    hidden = kept = 0
    i = 0
    n_ins = len(instrs)
    pending_close: set[int] = set()
    while i < n_ins:
        ins = instrs[i]
        o = by_start.get(i)
        if o is not None and o.kind != "text":
            if o.transparent:
                if o.kind in ("path", "stroke"):
                    # keep path construction (and any clip) but paint nothing
                    for j in range(o.start, o.index):
                        out.append(instrs[j])
                    out.append(([], Operator("n")))
                    i = o.index + 1
                    continue
                i += 1  # image, inline image, shading, form: dropped
                continue
            if o.bbox is not None and not o.clip_path and any(_overlaps(o.bbox, r) for r in an.regions):
                clip = _clip_ops(an.regions, an.page_box, o.ctm)
                if clip is not None:
                    out.extend(clip)
                    pending_close.add(o.index)
        out.append(ins)
        if i in pending_close:
            out.append(([], Operator("Q")))
        if o is None and i in by_index:
            o = by_index[i]
        if o is not None and o.kind == "text" and o.index == i:
            if _text_hidden(o, an, opts):
                hidden += 1
                out.pop()
                mode = 7 if o.tr >= 4 else 3
                out += [([mode], Operator("Tr")), ins, ([o.tr], Operator("Tr"))]
            elif o.bbox is not None and any(_overlaps(o.bbox, r) for r in an.regions):
                kept += 1
        i += 1

    _sanitize_extgstates(pdf, res)
    _prune(res, _names_used(out))
    _strip_groups(res, set())
    page.obj.Resources = res
    page.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(out))
    if "/Group" in page.obj:
        del page.obj["/Group"]
    return PageResult(page=0, mode="regions", regions=len(an.regions), transparent_objects=len(an.transparent),
                      text_kept_vector=kept, text_hidden=hidden, dpi=dpis)


# ---- full-page fallback ------------------------------------------------------------------------------

_FALLBACK_FONTS: dict[str, pymupdf.Font] = {}


def _font_for(text: str) -> pymupdf.Font:
    if "helv" not in _FALLBACK_FONTS:
        _FALLBACK_FONTS["helv"] = pymupdf.Font("helv")
    helv = _FALLBACK_FONTS["helv"]
    if all(helv.has_glyph(ord(c)) for c in text):
        return helv
    if "cjk" not in _FALLBACK_FONTS:
        try:
            _FALLBACK_FONTS["cjk"] = pymupdf.Font("cjk")
        except Exception:  # noqa: BLE001
            _FALLBACK_FONTS["cjk"] = helv
    return _FALLBACK_FONTS["cjk"]


def flatten_page_full(doc: pymupdf.Document, page: pymupdf.Page, dpi: int) -> int:
    """Rasterise a whole page at ``dpi`` and lay the words back on as invisible text; returns words kept."""
    rot = page.rotation
    if rot:
        page.set_rotation(0)
    r = page.rect
    cap = int(math.sqrt(60_000_000 / max(r.width * r.height / 5184.0, 1e-6)))
    dpi = max(36, min(dpi, cap))
    words = page.get_text("words")
    pix = page.get_pixmap(dpi=dpi, annots=False, alpha=False)
    for xref in page.get_contents():
        doc.update_stream(xref, b" ")
    doc.xref_set_key(page.xref, "Resources", "<<>>")
    if doc.xref_get_key(page.xref, "Group")[0] != "null":
        doc.xref_set_key(page.xref, "Group", "null")
    page.insert_image(page.rect, pixmap=pix)
    m, cbp, mb, rect = page.transformation_matrix, page.cropbox_position, page.mediabox, page.rect
    ox = -m.e - cbp.x
    oy = rect.height + cbp.y + mb.y0 - m.f
    tw = pymupdf.TextWriter(page.rect)
    n = 0
    for x0, y0, x1, y1, word, *_ in words:
        h, w = y1 - y0, x1 - x0
        if h <= 0 or w <= 0 or not word.strip():
            continue
        font = _font_for(word)
        fs = max(1.0, h * 0.82)
        length = font.text_length(word, fontsize=fs)
        if length > w * 1.05 and length > 0:
            fs = max(1.0, fs * w / length)
        try:
            tw.append((x0 + ox, y1 - h * 0.22 + oy), word, font=font, fontsize=fs)
            n += 1
        except Exception:  # noqa: BLE001 - unencodable glyphs are skipped
            continue
    if n:
        tw.write_text(page, render_mode=3)
    if rot:
        page.set_rotation(rot)
    return n


# ---- document-level entry points ----------------------------------------------------------------------


def flatten_file(src: Path, password: str | None, dst: Path, opts: FlattenOptions,
                 pages: list[int] | None = None, only_transparent: bool = True) -> dict[str, Any]:
    """Flatten transparency on ``pages`` (0-based; default all) of ``src`` into ``dst``.

    Returns ``{"pages": [PageResult...], "warnings": [...], "flattened": n}``.
    """
    warnings: list[str] = []
    results: list[PageResult] = []
    full: list[int] = []
    mdoc = pymupdf.open(src)
    if mdoc.needs_pass:
        mdoc.authenticate(password or "")
    pdf = pikepdf.open(src, password=password or "")
    try:
        idx = list(range(len(pdf.pages))) if pages is None else [p for p in pages if 0 <= p < len(pdf.pages)]
        for i in idx:
            page = pdf.pages[i]
            if only_transparent and not page_uses_transparency(page) and "/Group" not in page.obj:
                continue
            an = analyze_page(page, opts)
            if an.ok and not an.transparent:
                if "/Group" in page.obj:
                    del page.obj["/Group"]
                results.append(PageResult(i + 1, "none", note="no transparent objects are painted"))
                continue
            if an.ok:
                mp = mdoc[i]
                rot = mp.rotation
                if rot:
                    mp.set_rotation(0)
                try:
                    r = flatten_page_regions(pdf, page, mp, an, opts)
                    r.page = i + 1
                    results.append(r)
                    if any(d < max(opts.line_art_dpi, opts.raster_dpi) for d in r.dpi) and r.dpi:
                        low = min(r.dpi)
                        if low < opts.raster_dpi:
                            warnings.append(f"Page {i + 1}: a large region was rendered at {low} ppi to stay within "
                                            "the memory limit.")
                    continue
                except Exception as e:  # noqa: BLE001 - fall back to the whole page
                    an = PageAnalysis(False, error=f"region flattening failed: {e}")
                finally:
                    if rot:
                        mp.set_rotation(rot)
            full.append(i)
            results.append(PageResult(i + 1, "full-page", note=an.error or ""))
            warnings.append(f"Page {i + 1}: {an.error}; the whole page was rasterised (text kept as invisible text).")
        buf = io.BytesIO()
        pdf.save(buf, encryption=False)
    finally:
        pdf.close()
        mdoc.close()
    out = pymupdf.open(stream=buf.getvalue(), filetype="pdf")
    try:
        for i in full:
            words = flatten_page_full(out, out[i], opts.raster_dpi)
            for r in results:
                if r.page == i + 1:
                    r.text_hidden = words
        out.save(dst, garbage=3, deflate=True)
    finally:
        out.close()
    return {"pages": [r.__dict__ for r in results], "warnings": warnings,
            "flattened": sum(1 for r in results if r.mode in ("regions", "full-page"))}


# ---- preview --------------------------------------------------------------------------------------------

_COLORS = {
    "transparent-objects": (220, 38, 38),
    "affected-objects": (234, 179, 8),
    "rasterized-regions": (37, 99, 235),
    "text-outlined": (192, 38, 211),
}


def preview_page(src: Path, password: str | None, page_no: int, opts: FlattenOptions, highlight: str,
                 dpi: int = 96) -> tuple[bytes, dict[str, Any]]:
    """PNG of one page with the chosen flattener highlight, and counts for every highlight kind."""
    from PIL import Image, ImageDraw

    pdf = pikepdf.open(src, password=password or "")
    try:
        if not 1 <= page_no <= len(pdf.pages):
            raise ValueError(f"page {page_no} is out of range (1-{len(pdf.pages)})")
        an = analyze_page(pdf.pages[page_no - 1], opts)
    finally:
        pdf.close()
    doc = pymupdf.open(src)
    try:
        if doc.needs_pass:
            doc.authenticate(password or "")
        mp = doc[page_no - 1]
        mp.set_rotation(0)
        tm = mp.transformation_matrix
        r = mp.rect
        dpi = max(24, min(dpi, int(math.sqrt(12_000_000 / max(r.width * r.height / 5184.0, 1e-6)))))
        pix = mp.get_pixmap(dpi=dpi, alpha=False, annots=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    finally:
        doc.close()
    zoom = dpi / 72.0
    groups: dict[str, list[Box]] = {
        "transparent-objects": [o.bbox for o in an.transparent if o.bbox],
        "affected-objects": [o.bbox for o in an.affected() if o.bbox],
        "rasterized-regions": list(an.regions) if an.ok else [an.page_box],
        "text-outlined": [o.bbox for o in an.outlined_text(opts) if o.bbox],
    }
    counts = {k: len(v) for k, v in groups.items()}
    boxes = groups.get(highlight, [])
    if boxes:
        img = img.convert("L").convert("RGB")  # grey page, coloured highlights (Acrobat style)
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        col = _COLORS.get(highlight, (220, 38, 38))
        for b in boxes:
            rr = pymupdf.Rect(b) * tm
            rr.normalize()
            xy = [rr.x0 * zoom, rr.y0 * zoom, rr.x1 * zoom, rr.y1 * zoom]
            draw.rectangle(xy, fill=(*col, 90), outline=(*col, 230), width=2)
        img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    info = {
        "page": page_no,
        "dpi": dpi,
        "pixels": {"width": img.width, "height": img.height},
        "counts": counts,
        "analysis_ok": an.ok,
        "note": an.error,
        "regions": [[round(v, 2) for v in b] for b in (an.regions if an.ok else [an.page_box])],
        "reasons": sorted({r for o in an.transparent for r in o.reasons}),
        "transparent_kinds": dict(_count_kinds(an.transparent)),
    }
    return buf.getvalue(), info


def _count_kinds(objs: list[PaintObject]) -> dict[str, int]:
    out: dict[str, int] = {}
    for o in objs:
        out[o.kind] = out.get(o.kind, 0) + 1
    return out
