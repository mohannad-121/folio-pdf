"""Print production: page boxes, printer's marks, output preview (separations, ink coverage,
object inspector), ink manager and stored trap presets.

PDF mechanics in one place:

* The five page boxes live as ``/MediaBox``, ``/CropBox``, ``/BleedBox``, ``/TrimBox`` and
  ``/ArtBox`` arrays on the page dictionary (MediaBox and CropBox may also be inherited from a
  ``/Pages`` ancestor). They are read and written here as raw PDF objects in PDF user space
  (origin bottom-left, y up), which keeps the page content untouched: changing a box never
  moves anything, it only changes what viewers and RIPs consider the page.
* Marks are drawn with PyMuPDF shapes using four-component colours, which PyMuPDF writes as
  ``k``/``K`` operators, so registration marks really are 100/100/100/100 and print on every plate.
* Separations are computed from a DeviceCMYK rendering (MuPDF converts every colour, including
  Separation/DeviceN through their alternate space); Ghostscript's ``tiffsep`` device is used
  instead when it is installed and the page carries spot colours, since only a RIP can keep a
  spot ink on its own plate.
* Spot inks are discovered by walking the page resources (``/ColorSpace``, shadings, images and
  form XObjects) with pikepdf; remapping a spot to process rewrites the content streams that use
  it, evaluating the Separation's tint transform (PDF function types 0, 2, 3 and 4).
"""

from __future__ import annotations

import base64
import html
import io
import json
import math
import re
import shutil
import struct
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pikepdf
import pymupdf
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import Principal, get_principal
from ..db import get_db, iso
from ..models.production import FlattenerPreset, TrapPreset
from ..pdfutil import file_out, open_pdf, run, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import store

router = APIRouter(prefix="/api/production", tags=["production"])

# ---- plan gating (merged into app.plans at import time) -------------------------------------

TOOL_TIERS: dict[str, str] = {
    "page-boxes": "pro",
    "printer-marks": "pro",
    "output-preview": "pro",
    "object-inspector": "pro",
    "ink-manager": "pro",
    "ink-remap": "pro",
    "trap-presets": "pro",
    "trap-presets-save": "pro",
    "flattener-preview": "pro",
    "flattener-presets": "pro",
    "flatten-transparency": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "page-boxes": "Page boxes (trim, bleed, art)",
    "printer-marks": "Printer's marks",
    "output-preview": "Output preview and separations",
    "object-inspector": "Object inspector",
    "ink-manager": "Ink manager",
    "ink-remap": "Spot to process conversion",
    "trap-presets": "Trap presets",
    "trap-presets-save": "Trap presets",
    "flattener-preview": "Flattener Preview",
    "flattener-presets": "Flattener presets",
    "flatten-transparency": "Flatten transparency",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/production/boxes"): "page-boxes",
    ("POST", "/api/production/marks"): "printer-marks",
    ("POST", "/api/production/separations"): "output-preview",
    ("POST", "/api/production/objects"): "object-inspector",
    ("POST", "/api/production/inks"): "ink-manager",
    ("POST", "/api/production/inks/remap"): "ink-remap",
    ("POST", "/api/production/trap-presets"): "trap-presets-save",
    ("POST", "/api/production/trap-presets/assign"): "trap-presets",
    ("POST", "/api/production/colorspace-objects"): "output-preview",
    ("POST", "/api/production/flattener-preview"): "flattener-preview",
    ("POST", "/api/production/flattener-presets"): "flattener-presets",
    ("POST", "/api/production/flattener-presets/apply"): "flatten-transparency",
    ("GET", "/api/production/flattener-presets"): "flattener-presets",
    ("DELETE", "/api/production/flattener-presets/{preset_id}"): "flattener-presets",
    # Read-only and housekeeping routes of this pro feature are gated too (they never count as tasks).
    ("GET", "/api/production/boxes/{file_id}"): "page-boxes",
    ("GET", "/api/production/inks/{file_id}"): "ink-manager",
    ("GET", "/api/production/trap-presets"): "trap-presets-save",
    ("DELETE", "/api/production/trap-presets/{preset_id}"): "trap-presets-save",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = {
    "output-preview", "object-inspector", "ink-manager", "trap-presets-save", "flattener-preview", "flattener-presets",
}
FEATURES: dict[str, list[str]] = {
    "pro": [
        "Print production: page boxes, printer's marks, separations preview, ink manager and trap presets",
        "Output Preview with plate toggles, ink readout, rich-black and total-ink warnings, overprint simulation; "
        "Flattener Preview and region-only transparency flattening",
    ],
}


class ProductionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    gs_bin: str = ""  # FOLIO_GS_BIN: explicit Ghostscript binary


psettings = ProductionSettings()

PT_PER_MM = 72.0 / 25.4
PT_PER_IN = 72.0
UNIT_PT: dict[str, float] = {"pt": 1.0, "mm": PT_PER_MM, "in": PT_PER_IN}
BOX_KEYS: dict[str, str] = {
    "media": "MediaBox",
    "crop": "CropBox",
    "bleed": "BleedBox",
    "trim": "TrimBox",
    "art": "ArtBox",
}
REGISTRATION = (1.0, 1.0, 1.0, 1.0)
BLACK = (0.0, 0.0, 0.0, 1.0)
PROCESS_NAMES = ("Cyan", "Magenta", "Yellow", "Black")
MAX_PAGE_SIDE = 14400.0  # PDF implementation limit for a page side (200 in), Annex C of ISO 32000
MAX_COORD = 32767.0  # largest coordinate readers are required to handle in box arrays
_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


# ---- generic helpers --------------------------------------------------------------------------


def _finite_input(data: Any) -> Any:
    """Turn NaN/Infinity floats into strings before validation.

    ``allow_inf_nan=False`` then rejects them with a 422 whose echoed ``input`` is JSON-safe (a raw
    ``inf`` in the error body would make the response itself fail to serialise).
    """
    if isinstance(data, dict):
        return {k: _finite_input(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_finite_input(v) for v in data]
    if isinstance(data, float) and not math.isfinite(data):
        return str(data)
    return data


class _Finite(BaseModel):
    """Base for request bodies: NaN/Infinity would be written as broken PDF numbers."""

    model_config = ConfigDict(allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def _no_non_finite(cls, data: Any) -> Any:
        return _finite_input(data)


class _Base(_Finite):
    file_id: str
    password: str | None = None


def _pages(spec: str | None, page_count: int) -> list[int]:
    try:
        return parse_page_spec(spec or "all", page_count)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


def _page(doc: pymupdf.Document, page: int) -> pymupdf.Page:
    if page < 1 or page > doc.page_count:
        raise HTTPException(status_code=404, detail=f"Page {page} out of range (1-{doc.page_count})")
    return doc[page - 1]


def ghostscript_bin() -> str | None:
    """Ghostscript binary (FOLIO_GS_BIN or PATH) or None. Nothing here *requires* it."""
    if psettings.gs_bin:
        if Path(psettings.gs_bin).exists():
            return psettings.gs_bin
        return shutil.which(psettings.gs_bin)
    for c in ("gs", "gswin64c", "gswin32c"):
        found = shutil.which(c)
        if found:
            return found
    return None


def _fmt(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def _rect_dict(r: pymupdf.Rect | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {
        "x0": round(r.x0, 3),
        "y0": round(r.y0, 3),
        "x1": round(r.x1, 3),
        "y1": round(r.y1, 3),
        "width_pt": round(r.width, 3),
        "height_pt": round(r.height, 3),
        "width_mm": round(r.width / PT_PER_MM, 2),
        "height_mm": round(r.height / PT_PER_MM, 2),
        "width_in": round(r.width / PT_PER_IN, 3),
        "height_in": round(r.height / PT_PER_IN, 3),
    }


# ---- page boxes: raw read / write -----------------------------------------------------------


def _parse_rect(text: str) -> pymupdf.Rect | None:
    nums = [float(n) for n in _NUM.findall(text)]
    if len(nums) < 4:
        return None
    x0, y0, x1, y1 = nums[:4]
    return pymupdf.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _raw_box(doc: pymupdf.Document, xref: int, key: str, inherit: bool) -> pymupdf.Rect | None:
    """Read ``/key`` from a page object as a PDF-space rect, following ``/Parent`` when inheritable."""
    cur = xref
    for _ in range(64):
        try:
            typ, val = doc.xref_get_key(cur, key)
        except Exception:  # noqa: BLE001 - damaged object: behave as if the key was absent
            typ, val = "null", "null"
        if typ == "array":
            return _parse_rect(val)
        if typ == "xref":
            try:
                return _parse_rect(doc.xref_object(int(val.split()[0])))
            except Exception:  # noqa: BLE001
                return None
        if not inherit:
            return None
        ptyp, pval = doc.xref_get_key(cur, "Parent")
        if ptyp != "xref":
            return None
        cur = int(pval.split()[0])
    return None


def page_boxes(doc: pymupdf.Document, page: pymupdf.Page, clip: bool = True) -> dict[str, Any]:
    """All five boxes of a page in absolute PDF user-space points, with PDF defaults applied.

    CropBox defaults to MediaBox; Bleed/Trim/ArtBox default to CropBox. Boxes are clipped to the
    MediaBox as the spec requires viewers to do (``clip=False`` keeps the raw values, which is
    what the nesting check needs). ``explicit`` lists the keys really present.
    """
    xref = page.xref
    media = _raw_box(doc, xref, "MediaBox", True)
    if media is None or media.is_empty:
        media = pymupdf.Rect(0, 0, 612, 792)  # PDF default letter when the file is damaged
    explicit: list[str] = ["media"] if _raw_box(doc, xref, "MediaBox", True) is not None else []
    crop = _raw_box(doc, xref, "CropBox", True)
    if crop is not None:
        explicit.append("crop")
        if clip:
            crop = crop & media
            if crop.is_empty:
                crop = media
    else:
        crop = pymupdf.Rect(media)
    out: dict[str, Any] = {"media": media, "crop": crop}
    for name in ("bleed", "trim", "art"):
        r = _raw_box(doc, xref, BOX_KEYS[name], False)
        if r is not None:
            explicit.append(name)
            if clip:
                r = r & media
                if r.is_empty:
                    r = pymupdf.Rect(crop)
        else:
            r = pymupdf.Rect(crop)
        out[name] = r
    out["explicit"] = explicit
    out["rotation"] = page.rotation
    return out


def _write_box(doc: pymupdf.Document, xref: int, name: str, rect: pymupdf.Rect | None) -> None:
    key = BOX_KEYS[name]
    if rect is None:
        doc.xref_set_key(xref, key, "null")
    else:
        doc.xref_set_key(xref, key, f"[{_fmt(rect.x0)} {_fmt(rect.y0)} {_fmt(rect.x1)} {_fmt(rect.y1)}]")


def _boxes_out(doc: pymupdf.Document, page: pymupdf.Page, number: int) -> dict[str, Any]:
    b = page_boxes(doc, page)
    row: dict[str, Any] = {"page": number, "rotation": b["rotation"], "explicit": b["explicit"]}
    for name in BOX_KEYS:
        row[name] = _rect_dict(b[name])
    return row


@router.get("/boxes/{file_id}")
def read_boxes(file_id: str, password: str | None = None):
    """Per-page MediaBox/CropBox/BleedBox/TrimBox/ArtBox in absolute points (inheritance resolved)."""
    doc = open_pdf(file_id, password)
    try:
        pages = [_boxes_out(doc, doc[i], i + 1) for i in range(doc.page_count)]
    finally:
        doc.close()
    return {
        "page_count": len(pages),
        "units": {
            "pt_per_mm": PT_PER_MM,
            "pt_per_in": PT_PER_IN,
            "mm_per_pt": 1 / PT_PER_MM,
            "in_per_pt": 1 / PT_PER_IN,
        },
        "pages": pages,
    }


# ---- page boxes: set ------------------------------------------------------------------------

BoxName = Literal["media", "crop", "bleed", "trim", "art"]
BoxMode = Literal["inspect", "absolute", "margins", "offset-from", "remove", "center-page-size", "add-bleed"]


class BoxesRequest(_Base):
    pages: str = "all"
    box: BoxName = "trim"
    mode: BoxMode = "inspect"
    unit: Literal["pt", "mm", "in"] = Field(default="mm", description="Unit of x0..y1 and top..left")
    # absolute
    x0: float | None = Field(default=None, ge=-MAX_COORD, le=MAX_COORD)
    y0: float | None = Field(default=None, ge=-MAX_COORD, le=MAX_COORD)
    x1: float | None = Field(default=None, ge=-MAX_COORD, le=MAX_COORD)
    y1: float | None = Field(default=None, ge=-MAX_COORD, le=MAX_COORD)
    # margins (relative to the MediaBox; negative values grow the box outward)
    top: float = Field(default=0, ge=-MAX_COORD, le=MAX_COORD)
    right: float = Field(default=0, ge=-MAX_COORD, le=MAX_COORD)
    bottom: float = Field(default=0, ge=-MAX_COORD, le=MAX_COORD)
    left: float = Field(default=0, ge=-MAX_COORD, le=MAX_COORD)
    # offset-from
    from_box: BoxName = "trim"
    offset_mm: float = Field(default=0, ge=-5080, le=5080)
    # center-page-size
    width_mm: float | None = Field(default=None, gt=0, le=5080)
    height_mm: float | None = Field(default=None, gt=0, le=5080)
    # add-bleed
    bleed_mm: float = Field(default=3.0, gt=0, le=100)
    force: bool = Field(default=False, description="Skip the trim ⊆ bleed ⊆ media nesting check")


def _contains(outer: pymupdf.Rect, inner: pymupdf.Rect, tol: float = 0.01) -> bool:
    return (
        inner.x0 >= outer.x0 - tol
        and inner.y0 >= outer.y0 - tol
        and inner.x1 <= outer.x1 + tol
        and inner.y1 <= outer.y1 + tol
    )


def _check_nesting(b: dict[str, Any], page_no: int) -> None:
    """trim ⊆ bleed ⊆ media (and crop/art inside media) - the prepress sanity rule."""
    media, bleed, trim, crop, art = b["media"], b["bleed"], b["trim"], b["crop"], b["art"]
    problems = []
    if not _contains(media, bleed):
        problems.append("BleedBox exceeds MediaBox")
    if not _contains(bleed, trim):
        problems.append("TrimBox exceeds BleedBox")
    if not _contains(media, crop):
        problems.append("CropBox exceeds MediaBox")
    if not _contains(media, art):
        problems.append("ArtBox exceeds MediaBox")
    for name in ("bleed", "trim", "art", "crop"):
        if b[name].is_empty or b[name].width <= 0 or b[name].height <= 0:
            problems.append(f"{BOX_KEYS[name]} is empty")
    if problems:
        raise HTTPException(
            status_code=422,
            detail=f"Page {page_no}: {'; '.join(problems)}. Fix the values or set force=true to write them anyway.",
        )


def _target_rect(req: BoxesRequest, b: dict[str, Any], page_no: int) -> pymupdf.Rect | None:
    f = UNIT_PT[req.unit]
    media: pymupdf.Rect = b["media"]
    if req.mode == "absolute":
        if None in (req.x0, req.y0, req.x1, req.y1):
            raise HTTPException(status_code=400, detail="absolute mode needs x0, y0, x1 and y1")
        r = pymupdf.Rect(req.x0 * f, req.y0 * f, req.x1 * f, req.y1 * f)  # type: ignore[operator]
        r.normalize()
    elif req.mode == "margins":
        r = pymupdf.Rect(
            media.x0 + req.left * f, media.y0 + req.bottom * f, media.x1 - req.right * f, media.y1 - req.top * f
        )
    elif req.mode == "offset-from":
        src: pymupdf.Rect = b[req.from_box]
        d = req.offset_mm * PT_PER_MM
        r = pymupdf.Rect(src.x0 - d, src.y0 - d, src.x1 + d, src.y1 + d)
    elif req.mode == "center-page-size":
        if not req.width_mm or not req.height_mm:
            raise HTTPException(status_code=400, detail="center-page-size mode needs width_mm and height_mm")
        w, h = req.width_mm * PT_PER_MM, req.height_mm * PT_PER_MM
        cx, cy = (media.x0 + media.x1) / 2, (media.y0 + media.y1) / 2
        r = pymupdf.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    elif req.mode == "remove":
        if req.box == "media":
            raise HTTPException(status_code=400, detail="The MediaBox is required and cannot be removed")
        return None
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported mode {req.mode}")
    if r.is_empty or r.width <= 0 or r.height <= 0:
        raise HTTPException(status_code=422, detail=f"Page {page_no}: the resulting {BOX_KEYS[req.box]} is empty")
    _check_limits(r, BOX_KEYS[req.box], page_no, sides=req.box == "media")
    return r


def _check_limits(r: pymupdf.Rect, what: str, page_no: int, sides: bool = True) -> None:
    """Keep boxes inside the PDF implementation limits (coordinates and page size); RIPs reject more."""
    if not all(math.isfinite(v) and abs(v) <= MAX_COORD for v in r):
        raise HTTPException(
            status_code=422, detail=f"Page {page_no}: {what} coordinates must lie within ±{MAX_COORD:.0f} pt"
        )
    if sides and (r.width > MAX_PAGE_SIDE or r.height > MAX_PAGE_SIDE):
        raise HTTPException(
            status_code=422,
            detail=f"Page {page_no}: {what} would be {r.width:.0f}×{r.height:.0f} pt; "
            f"page sides must be at most {MAX_PAGE_SIDE:.0f} pt (200 in)",
        )


@router.post("/boxes", response_model=ToolResult)
def set_boxes(req: BoxesRequest):
    """Set, derive or remove a page box on the selected pages; ``inspect`` only reads them."""
    doc = open_pdf(req.file_id, req.password)
    name = store.get(req.file_id).name
    idx = _pages(req.pages, doc.page_count)
    if req.mode == "inspect":
        try:
            rows = [_boxes_out(doc, doc[i], i + 1) for i in idx]
        finally:
            doc.close()
        return ToolResult(outputs=[], data={"pages": rows, "units": "pt (PDF user space, origin bottom-left)"})

    warnings: list[str] = []
    rows = []
    try:
        for i in idx:
            page = doc[i]
            before = page_boxes(doc, page)
            xref = page.xref
            if req.mode == "add-bleed":
                # Content stays put: the MediaBox grows outward and the old media extent becomes the trim.
                d = req.bleed_mm * PT_PER_MM
                old = before["media"]
                grown = pymupdf.Rect(old.x0 - d, old.y0 - d, old.x1 + d, old.y1 + d)
                _check_limits(grown, "the MediaBox with bleed", i + 1)
                _write_box(doc, xref, "media", grown)
                _write_box(doc, xref, "crop", grown)
                _write_box(doc, xref, "bleed", grown)
                _write_box(doc, xref, "trim", old)
                if "art" in before["explicit"] and not _contains(old, before["art"]):
                    warnings.append(f"Page {i + 1}: ArtBox was outside the new TrimBox")
            else:
                target = _target_rect(req, before, i + 1)
                if req.box == "media" and target is not None:
                    # Keep an explicit CropBox valid: clip it to the new media.
                    if "crop" in before["explicit"]:
                        c = before["crop"] & target
                        _write_box(doc, xref, "crop", c if not c.is_empty else target)
                _write_box(doc, xref, req.box, target)
            page = doc.reload_page(page)
            if not req.force:
                _check_nesting(page_boxes(doc, page, clip=False), i + 1)
            rows.append(_boxes_out(doc, page, i + 1))
        sf = save_doc(doc, with_suffix(name, "-boxes"))
        n = doc.page_count
    finally:
        doc.close()
    return ToolResult(
        outputs=[file_out(sf, n)],
        data={
            "mode": req.mode,
            "box": BOX_KEYS[req.box] if req.mode != "add-bleed" else "MediaBox+CropBox+BleedBox+TrimBox",
            "pages": rows,
        },
        warnings=warnings,
    )


# ---- printer's marks ------------------------------------------------------------------------


class MarkSet(BaseModel):
    crop: bool = True
    bleed: bool = False
    registration: bool = True
    color_bars: bool = False
    page_info: bool = False


class MarksRequest(_Base):
    pages: str = "all"
    marks: MarkSet = Field(default_factory=MarkSet)
    # Flat aliases so the generic options form can drive the tool without a nested object.
    crop_marks: bool | None = None
    bleed_marks: bool | None = None
    registration_marks: bool | None = None
    color_bars: bool | None = None
    page_info: bool | None = None
    style: Literal["default", "inx", "japanese"] = "default"
    line_weight_pt: float | None = Field(default=None, gt=0, le=5)
    offset_pt: float | None = Field(default=None, ge=0, le=144)
    length_pt: float | None = Field(default=None, gt=0, le=144)
    color: Literal["registration", "black"] = "registration"
    extend_media: bool = True
    bleed_mm: float = Field(
        default=3.0, ge=0, le=100, description="Bleed distance assumed when the page has no BleedBox"
    )

    def mark_set(self) -> MarkSet:
        m = self.marks.model_copy()
        for flat, attr in (
            ("crop_marks", "crop"),
            ("bleed_marks", "bleed"),
            ("registration_marks", "registration"),
            ("color_bars", "color_bars"),
            ("page_info", "page_info"),
        ):
            v = getattr(self, flat)
            if v is not None:
                setattr(m, attr, v)
        return m


# style presets: (line weight, offset from trim, mark length) in points
_STYLE_DEFAULTS = {"default": (0.25, 9.0, 18.0), "inx": (0.25, 6.0, 20.0), "japanese": (0.25, 0.0, 20.0)}


class _Pen:
    """Draws in absolute PDF user space on a page whose rotation is temporarily 0.

    PyMuPDF shape coordinates are CropBox-relative with y down; the conversion is
    ``(x - crop.x0, crop.y1 - y)``. Colours are CMYK 4-tuples so marks print on every plate.
    """

    def __init__(self, page: pymupdf.Page, crop: pymupdf.Rect, color: tuple, width: float) -> None:
        self.page = page
        self.crop = crop
        self.color = color
        self.width = width
        self.shape = page.new_shape()

    def pt(self, x: float, y: float) -> pymupdf.Point:
        return pymupdf.Point(x - self.crop.x0, self.crop.y1 - y)

    def line(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self.shape.draw_line(self.pt(x0, y0), self.pt(x1, y1))
        self.shape.finish(color=self.color, width=self.width, closePath=False)

    def circle(self, cx: float, cy: float, r: float) -> None:
        self.shape.draw_circle(self.pt(cx, cy), r)
        self.shape.finish(color=self.color, width=self.width)

    def rect(self, x0: float, y0: float, x1: float, y1: float, fill: tuple, stroke: bool = False) -> None:
        r = pymupdf.Rect(self.pt(x0, y1), self.pt(x1, y0))
        self.shape.draw_rect(r)
        self.shape.finish(color=self.color if stroke else None, fill=fill, width=self.width)

    @staticmethod
    def text_width(s: str, size: float) -> float:
        return pymupdf.get_text_length(s, fontname="helv", fontsize=size)

    def text(self, x: float, y: float, s: str, size: float, max_width: float) -> None:
        """One line of Helvetica, shortened with "..." (WinAnsi-safe) when it does not fit."""
        if self.text_width(s, size) > max_width:
            while s and self.text_width(s + "...", size) > max_width:
                s = s[:-1]
            s = s.rstrip() + "..." if s else ""
        if s:
            self.shape.insert_text(self.pt(x, y), s, fontname="helv", fontsize=size, color=self.color)

    def commit(self) -> None:
        self.shape.commit(overlay=True)


def _crop_marks(pen: _Pen, r: pymupdf.Rect, off: float, ln: float) -> None:
    """Eight corner ticks: horizontal and vertical lines starting ``off`` outside each corner."""
    for x, sx in ((r.x0, -1), (r.x1, 1)):
        for y, sy in ((r.y0, -1), (r.y1, 1)):
            pen.line(x + sx * off, y, x + sx * (off + ln), y)
            pen.line(x, y + sy * off, x, y + sy * (off + ln))


def _japanese_marks(pen: _Pen, trim: pymupdf.Rect, bleed_d: float, ln: float) -> None:
    """Tombo: double L-shaped corner marks (trim and bleed) plus centre marks on every side."""
    for x, sx in ((trim.x0, -1), (trim.x1, 1)):
        for y, sy in ((trim.y0, -1), (trim.y1, 1)):
            # outer L at the bleed extent
            bx, by = x + sx * bleed_d, y + sy * bleed_d
            pen.line(bx, by, bx, by + -sy * (ln + bleed_d))
            pen.line(bx, by, bx + -sx * (ln + bleed_d), by)
            # inner ticks at the trim extent, outside the trim area
            pen.line(x + sx * bleed_d, y, x + sx * (bleed_d + ln), y)
            pen.line(x, y + sy * bleed_d, x, y + sy * (bleed_d + ln))
    cx, cy = (trim.x0 + trim.x1) / 2, (trim.y0 + trim.y1) / 2
    for x, sx in ((trim.x0, -1), (trim.x1, 1)):
        pen.line(x + sx * bleed_d, cy, x + sx * (bleed_d + ln), cy)
        pen.line(x + sx * (bleed_d + ln / 2), cy - ln / 3, x + sx * (bleed_d + ln / 2), cy + ln / 3)
    for y, sy in ((trim.y0, -1), (trim.y1, 1)):
        pen.line(cx, y + sy * bleed_d, cx, y + sy * (bleed_d + ln))
        pen.line(cx - ln / 3, y + sy * (bleed_d + ln / 2), cx + ln / 3, y + sy * (bleed_d + ln / 2))


def _registration_targets(pen: _Pen, r: pymupdf.Rect, off: float, ln: float) -> None:
    rad = ln / 4
    cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
    for x, y in (
        (cx, r.y0 - off - ln / 2),
        (cx, r.y1 + off + ln / 2),
        (r.x0 - off - ln / 2, cy),
        (r.x1 + off + ln / 2, cy),
    ):
        pen.circle(x, y, rad)
        pen.line(x - rad * 2, y, x + rad * 2, y)
        pen.line(x, y - rad * 2, x, y + rad * 2)


_SOLIDS: list[tuple] = [
    (1, 0, 0, 0),
    (0, 1, 0, 0),
    (0, 0, 1, 0),
    (0, 0, 0, 1),
    (0, 1, 1, 0),
    (1, 0, 1, 0),
    (1, 1, 0, 0),
]


def _tints(channel: int) -> list[tuple]:
    out = []
    for i in range(1, 11):
        c = [0.0, 0.0, 0.0, 0.0]
        c[channel] = i / 10
        out.append(tuple(c))
    return out


def _color_bars(pen: _Pen, r: pymupdf.Rect, off: float, ln: float) -> None:
    """Solid C/M/Y/K + R/G/B and K tints along the bottom, C/M tints on the left, Y tints on the right."""
    cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
    gap = ln  # keep clear of the corner ticks and the centre registration targets

    def run_h(colors: list[tuple], xa: float, xb: float, y_top: float) -> None:
        if xb - xa < 4:
            return
        s = min(ln, (xb - xa) / len(colors))
        for i, c in enumerate(colors):
            x = xa + i * s
            pen.rect(x, y_top - s, x + s, y_top, fill=c, stroke=True)

    def run_v(colors: list[tuple], ya: float, yb: float, x_right: float) -> None:
        if yb - ya < 4:
            return
        s = min(ln, (yb - ya) / len(colors))
        for i, c in enumerate(colors):
            y = ya + i * s
            pen.rect(x_right - s, y, x_right, y + s, fill=c, stroke=True)

    y_top = r.y0 - off
    run_h(_SOLIDS, r.x0 + gap, cx - gap, y_top)
    run_h(_tints(3), cx + gap, r.x1 - gap, y_top)
    run_v(_tints(0), r.y0 + gap, cy - gap, r.x0 - off)
    run_v(_tints(1), cy + gap, r.y1 - gap, r.x0 - off)
    run_v(_tints(2), r.y0 + gap, cy - gap, r.x1 + off + min(ln, (cy - gap - r.y0 - gap) / 10))


def _page_info(pen: _Pen, r: pymupdf.Rect, off: float, ln: float, parts: list[str], around_target: bool) -> None:
    """The slug line above the top edge, across the whole trim width.

    When a registration target sits at the top centre, the line is split around it: the parts
    that fit go left of the target, the rest continue on its right.
    """
    size = min(7.0, max(4.0, ln / 2.6))
    y = r.y1 + off + ln / 2 - size / 3
    sep = "   "
    xa, xb = r.x0 + ln, r.x1 - ln
    if not around_target:
        pen.text(xa, y, sep.join(parts), size, max(0.0, xb - xa))
        return
    cx = (r.x0 + r.x1) / 2
    left_end, right_start = cx - ln * 0.75, cx + ln * 0.75
    left: list[str] = []
    rest = list(parts)
    while rest and pen.text_width(sep.join([*left, rest[0]]), size) <= left_end - xa:
        left.append(rest.pop(0))
    if not left and rest:  # a single long first part: let it be shortened on the left
        left.append(rest.pop(0))
    pen.text(xa, y, sep.join(left), size, max(0.0, left_end - xa))
    if rest:
        pen.text(right_start, y, sep.join(rest), size, max(0.0, xb - right_start))


@router.post("/marks", response_model=ToolResult)
def add_marks(req: MarksRequest):
    """Draw printer's marks around the TrimBox (CropBox when there is none) of the selected pages."""
    marks = req.mark_set()
    if not any((marks.crop, marks.bleed, marks.registration, marks.color_bars, marks.page_info)):
        raise HTTPException(status_code=400, detail="Select at least one kind of mark")
    weight, offset, length = _STYLE_DEFAULTS[req.style]
    weight = req.line_weight_pt if req.line_weight_pt is not None else weight
    offset = req.offset_pt if req.offset_pt is not None else offset
    length = req.length_pt if req.length_pt is not None else length
    color = REGISTRATION if req.color == "registration" else BLACK
    doc = open_pdf(req.file_id, req.password)
    name = store.get(req.file_id).name
    idx = _pages(req.pages, doc.page_count)
    warnings: list[str] = []
    spots = sorted({s["name"] for s in _spot_inks_in_doc(store.path(req.file_id), req.password)})
    plates = list(PROCESS_NAMES) + spots
    today = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    rows = []
    try:
        for i in idx:
            page = doc[i]
            b = page_boxes(doc, page)
            trim: pymupdf.Rect = b["trim"] if "trim" in b["explicit"] else b["crop"]
            bleed: pymupdf.Rect | None = b["bleed"] if "bleed" in b["explicit"] else None
            bleed_d = req.bleed_mm * PT_PER_MM
            if bleed is None and marks.bleed and bleed_d > 0:
                bleed = pymupdf.Rect(trim.x0 - bleed_d, trim.y0 - bleed_d, trim.x1 + bleed_d, trim.y1 + bleed_d)
            if req.style == "japanese" and bleed is not None:
                bleed_d = max(bleed.x1 - trim.x1, bleed.y1 - trim.y1, 0.0)
            # how far marks reach beyond the trim
            reach = offset + length + weight + 1
            if req.style == "japanese":
                reach = bleed_d + length + weight + 1
            outer = bleed if bleed is not None else trim
            reach = max(reach, (outer.x1 - trim.x1) + offset + length + weight + 1)
            need = pymupdf.Rect(trim.x0 - reach, trim.y0 - reach, trim.x1 + reach, trim.y1 + reach)
            xref = page.xref
            grew = False
            # Marks are visible only inside the CropBox, so that is what must cover them; the
            # MediaBox grows too when the sheet itself is too small.
            if req.extend_media and not _contains(b["crop"], need):
                new_media = b["media"] | need
                new_crop = b["crop"] | need
                if new_media.width > MAX_PAGE_SIDE or new_media.height > MAX_PAGE_SIDE:
                    warnings.append(
                        f"Page {i + 1}: the sheet cannot grow to {new_media.width:.0f}×{new_media.height:.0f} pt "
                        f"(PDF limit {MAX_PAGE_SIDE:.0f} pt); marks outside the page are clipped"
                    )
                else:
                    explicit = b["explicit"]
                    art, old_bleed = b["art"], b["bleed"]
                    if not _contains(b["media"], need):
                        _write_box(doc, xref, "media", new_media)
                    _write_box(doc, xref, "crop", new_crop)
                    _write_box(doc, xref, "trim", trim)  # the trim must survive the larger sheet
                    if bleed is not None:
                        _write_box(doc, xref, "bleed", bleed)
                    elif "bleed" not in explicit:
                        _write_box(doc, xref, "bleed", old_bleed)  # the default would follow the new CropBox
                    if "art" not in explicit:
                        _write_box(doc, xref, "art", art)
                    page = doc.reload_page(page)
                    b = page_boxes(doc, page)
                    grew = True
            elif not _contains(b["crop"], need):
                warnings.append(f"Page {i + 1}: some marks fall outside the visible page; enable extend_media")
            rot = page.rotation
            if rot:
                page.set_rotation(0)
            pen = _Pen(page, b["crop"], color, weight)
            if req.style == "japanese":
                _japanese_marks(pen, trim, bleed_d, length)
            else:
                if marks.crop:
                    _crop_marks(pen, trim, offset, length)
                if marks.bleed and bleed is not None:
                    _crop_marks(
                        pen,
                        bleed,
                        offset - min(offset, bleed.x1 - trim.x1) if req.style == "inx" else offset,
                        length * 0.6,
                    )
            if marks.registration:
                _registration_targets(pen, outer, offset, length)
            if marks.color_bars:
                _color_bars(pen, outer, offset, length)
            if marks.page_info:
                label = page.get_label() or str(i + 1)
                parts = [name, f"Page {label} ({i + 1}/{doc.page_count})", today, f"Plates: {', '.join(plates)}"]
                _page_info(pen, outer, offset, length, parts, around_target=marks.registration)
            pen.commit()
            if rot:
                page.set_rotation(rot)
            rows.append(
                {
                    "page": i + 1,
                    "trim": _rect_dict(trim),
                    "media": _rect_dict(b["media"]),
                    "crop": _rect_dict(b["crop"]),
                    "media_extended": grew,
                }
            )
        sf = save_doc(doc, with_suffix(name, "-marks"))
        n = doc.page_count
    finally:
        doc.close()
    data = {
        "style": req.style,
        "line_weight_pt": weight,
        "offset_pt": offset,
        "length_pt": length,
        "color": "registration (C100 M100 Y100 K100)" if req.color == "registration" else "black (K100)",
        "plates": plates,
        "pages": rows,
    }
    return ToolResult(outputs=[file_out(sf, n)], data=data, warnings=warnings)


# ---- PDF functions (tint transforms) ---------------------------------------------------------


def _floats(obj, default: list[float] | None = None) -> list[float]:
    if obj is None:
        return list(default or [])
    try:
        return [float(x) for x in obj]
    except TypeError:
        return [float(obj)]


def _interp(x: float, a0: float, a1: float, b0: float, b1: float) -> float:
    if a1 == a0:
        return b0
    return b0 + (x - a0) * (b1 - b0) / (a1 - a0)


class _PsCalc:
    """Minimal PostScript calculator (PDF function type 4) interpreter."""

    _BIN = {
        "add": lambda a, b: a + b,
        "sub": lambda a, b: a - b,
        "mul": lambda a, b: a * b,
        "div": lambda a, b: a / b if b else 0.0,
        "idiv": lambda a, b: float(int(a) // int(b)) if int(b) else 0.0,
        "mod": lambda a, b: float(math.fmod(int(a), int(b))) if int(b) else 0.0,
        "exp": lambda a, b: a**b,
        "atan": lambda a, b: math.degrees(math.atan2(a, b)) % 360,
        "eq": lambda a, b: a == b,
        "ne": lambda a, b: a != b,
        "gt": lambda a, b: a > b,
        "ge": lambda a, b: a >= b,
        "lt": lambda a, b: a < b,
        "le": lambda a, b: a <= b,
        "and": lambda a, b: (bool(a) and bool(b)) if isinstance(a, bool) else float(int(a) & int(b)),
        "or": lambda a, b: (bool(a) or bool(b)) if isinstance(a, bool) else float(int(a) | int(b)),
        "xor": lambda a, b: (bool(a) != bool(b)) if isinstance(a, bool) else float(int(a) ^ int(b)),
        "bitshift": lambda a, b: float(int(a) << int(b)) if b >= 0 else float(int(a) >> int(-b)),
    }
    _UN = {
        "neg": lambda a: -a,
        "abs": abs,
        "ceiling": lambda a: float(math.ceil(a)),
        "floor": lambda a: float(math.floor(a)),
        "round": lambda a: float(math.floor(a + 0.5)),
        "truncate": lambda a: float(math.trunc(a)),
        "sqrt": lambda a: math.sqrt(max(a, 0.0)),
        "sin": lambda a: math.sin(math.radians(a)),
        "cos": lambda a: math.cos(math.radians(a)),
        "ln": lambda a: math.log(a) if a > 0 else 0.0,
        "log": lambda a: math.log10(a) if a > 0 else 0.0,
        "cvi": lambda a: float(int(a)),
        "cvr": float,
        "not": lambda a: (not a) if isinstance(a, bool) else float(~int(a)),
    }

    def __init__(self, source: bytes) -> None:
        tokens = re.findall(rb"\{|\}|[^\s{}]+", source)
        self.prog = self._parse(iter(tokens))
        if len(self.prog) == 1 and isinstance(self.prog[0], list):
            self.prog = self.prog[0]

    def _parse(self, it) -> list:
        out: list = []
        for tok in it:
            if tok == b"{":
                out.append(self._parse(it))
            elif tok == b"}":
                return out
            else:
                s = tok.decode("latin-1")
                try:
                    out.append(float(s))
                except ValueError:
                    out.append(s)
        return out

    def __call__(self, inputs: list[float]) -> list[float]:
        st: list = list(inputs)
        self._exec(self.prog, st, 0)
        return [float(v) for v in st]

    def _exec(self, prog: list, st: list, depth: int) -> None:
        if depth > 100:
            raise ValueError("PostScript function nests too deeply")
        i = 0
        while i < len(prog):
            tok = prog[i]
            i += 1
            if isinstance(tok, float):
                st.append(tok)
            elif isinstance(tok, list):
                # procedure(s) followed by if / ifelse
                if i < len(prog) and prog[i] == "if":
                    i += 1
                    if st.pop():
                        self._exec(tok, st, depth + 1)
                elif i + 1 < len(prog) and isinstance(prog[i], list) and prog[i + 1] == "ifelse":
                    other = prog[i]
                    i += 2
                    self._exec(tok if st.pop() else other, st, depth + 1)
                else:
                    self._exec(tok, st, depth + 1)
            elif tok in self._BIN:
                b, a = st.pop(), st.pop()
                st.append(self._BIN[tok](a, b))
            elif tok in self._UN:
                st.append(self._UN[tok](st.pop()))
            elif tok == "true":
                st.append(True)
            elif tok == "false":
                st.append(False)
            elif tok == "dup":
                st.append(st[-1])
            elif tok == "pop":
                st.pop()
            elif tok == "exch":
                st[-1], st[-2] = st[-2], st[-1]
            elif tok == "copy":
                n = int(st.pop())
                if n > 0:
                    st.extend(st[-n:])
            elif tok == "index":
                n = int(st.pop())
                st.append(st[-1 - n])
            elif tok == "roll":
                j = int(st.pop())
                n = int(st.pop())
                if n > 0:
                    j %= n
                    part = st[-n:]
                    del st[-n:]
                    st.extend(part[-j:] + part[:-j] if j else part)
            else:
                raise ValueError(f"Unsupported PostScript operator {tok}")


def _sample_reader(data: bytes, bps: int):
    maxv = float((1 << bps) - 1)
    if bps == 8:
        return lambda i: data[i] / maxv
    if bps == 16:
        return lambda i: struct.unpack_from(">H", data, i * 2)[0] / maxv
    if bps == 32:
        return lambda i: struct.unpack_from(">I", data, i * 4)[0] / maxv

    def bits(i: int) -> float:
        start = i * bps
        val = 0
        for k in range(bps):
            byte = data[(start + k) >> 3]
            val = (val << 1) | ((byte >> (7 - ((start + k) & 7))) & 1)
        return val / maxv

    return bits


def make_function(fn: pikepdf.Object):
    """Compile a PDF function object into ``f(inputs: list[float]) -> list[float]``.

    Types 2 (exponential), 3 (stitching), 4 (PostScript) and 0 (sampled, 1-D) are supported.
    """
    if isinstance(fn, pikepdf.Array):
        parts = [make_function(f) for f in fn]
        return lambda xs: [v for p in parts for v in p(xs)]
    ftype = int(fn.get("/FunctionType", -1))
    domain = _floats(fn.get("/Domain"), [0.0, 1.0])
    rng = _floats(fn.get("/Range")) or None

    def clamp(xs: list[float]) -> list[float]:
        return [
            min(max(x, domain[2 * i]), domain[2 * i + 1]) if 2 * i + 1 < len(domain) else x for i, x in enumerate(xs)
        ]

    def clamp_out(ys: list[float]) -> list[float]:
        if not rng:
            return ys
        return [min(max(y, rng[2 * i]), rng[2 * i + 1]) if 2 * i + 1 < len(rng) else y for i, y in enumerate(ys)]

    if ftype == 2:
        c0 = _floats(fn.get("/C0"), [0.0])
        c1 = _floats(fn.get("/C1"), [1.0])
        n = float(fn.get("/N", 1))
        return lambda xs: clamp_out([a + (clamp(xs)[0] ** n) * (b - a) for a, b in zip(c0, c1, strict=False)])
    if ftype == 3:
        funcs = [make_function(f) for f in fn.Functions]
        bounds = _floats(fn.get("/Bounds"))
        enc = _floats(fn.get("/Encode"), [v for _ in funcs for v in (0.0, 1.0)])

        def stitch(xs: list[float]) -> list[float]:
            x = clamp(xs)[0]
            k = 0
            while k < len(bounds) and x >= bounds[k]:
                k += 1
            lo = domain[0] if k == 0 else bounds[k - 1]
            hi = domain[1] if k == len(bounds) else bounds[k]
            e = _interp(x, lo, hi, enc[2 * k], enc[2 * k + 1])
            return clamp_out(funcs[k]([e]))

        return stitch
    if ftype == 4:
        calc = _PsCalc(fn.read_bytes())
        return lambda xs: clamp_out(calc(clamp(xs)))
    if ftype == 0:
        size = [int(s) for s in fn.Size]
        if len(size) != 1 or not rng:
            raise ValueError("Only one-dimensional sampled functions are supported")
        bps = int(fn.BitsPerSample)
        n_out = len(rng) // 2
        data = fn.read_bytes()
        read = _sample_reader(data, bps)
        enc = _floats(fn.get("/Encode"), [0.0, float(size[0] - 1)])
        dec = _floats(fn.get("/Decode"), rng)

        def sampled(xs: list[float]) -> list[float]:
            x = clamp(xs)[0]
            e = min(max(_interp(x, domain[0], domain[1], enc[0], enc[1]), 0.0), float(size[0] - 1))
            i0 = int(math.floor(e))
            i1 = min(i0 + 1, size[0] - 1)
            t = e - i0
            out = []
            for j in range(n_out):
                s0 = read(i0 * n_out + j)
                s1 = read(i1 * n_out + j)
                s = s0 + (s1 - s0) * t
                out.append(dec[2 * j] + s * (dec[2 * j + 1] - dec[2 * j]))
            return clamp_out(out)

        return sampled
    raise ValueError(f"Unsupported function type {ftype}")


# ---- colour spaces --------------------------------------------------------------------------


def _cs_family(cs: pikepdf.Object | None, resources: pikepdf.Object | None = None, depth: int = 0) -> tuple[str, int]:
    """(family name, component count) of a colour space object, resolving named resources."""
    if cs is None or depth > 8:
        return ("unknown", 0)
    if isinstance(cs, pikepdf.Name):
        n = str(cs)
        if n in ("/DeviceGray", "/G", "/CalGray"):
            return ("DeviceGray", 1)
        if n in ("/DeviceRGB", "/RGB", "/CalRGB"):
            return ("DeviceRGB", 3)
        if n in ("/DeviceCMYK", "/CMYK"):
            return ("DeviceCMYK", 4)
        if n == "/Pattern":
            return ("Pattern", 1)
        if n in ("/Indexed", "/I"):
            return ("Indexed", 1)
        if resources is not None:
            try:
                named = resources.ColorSpace[n]
            except (KeyError, AttributeError, TypeError):
                return (n.lstrip("/"), 0)
            return _cs_family(named, None, depth + 1)
        return (n.lstrip("/"), 0)
    if isinstance(cs, pikepdf.Array) and len(cs) > 0:
        fam = str(cs[0])
        if fam == "/ICCBased":
            try:
                n = int(cs[1].get("/N", 0))
            except (AttributeError, TypeError):
                n = 0
            return (f"ICCBased({n})", n)
        if fam in ("/CalRGB", "/Lab"):
            return (fam.lstrip("/"), 3)
        if fam == "/CalGray":
            return ("CalGray", 1)
        if fam == "/Indexed" or fam == "/I":
            base, _ = _cs_family(cs[1], resources, depth + 1) if len(cs) > 1 else ("unknown", 0)
            return (f"Indexed({base})", 1)
        if fam == "/Separation":
            return (f"Separation({_pdf_name_text(cs[1]) if len(cs) > 1 else '?'})", 1)
        if fam == "/DeviceN":
            try:
                names = [_pdf_name_text(x) for x in cs[1]]
            except (TypeError, IndexError):
                names = []
            return (f"DeviceN({', '.join(names)})", len(names) or 1)
        if fam == "/Pattern":
            return ("Pattern", 1)
        if fam in ("/DeviceGray", "/DeviceRGB", "/DeviceCMYK"):
            return _cs_family(cs[0], resources, depth + 1)
        return (fam.lstrip("/"), 0)
    return ("unknown", 0)


def _pdf_name_text(obj) -> str:
    return str(obj).lstrip("/") if isinstance(obj, pikepdf.Name) else str(obj)


def _to_cmyk(values: list[float], family: str, n: int) -> tuple[float, float, float, float]:
    """Alternate-space output -> CMYK (naive conversions for RGB/Gray alternates)."""
    v = [min(max(float(x), 0.0), 1.0) for x in values]
    if n == 4 or family == "DeviceCMYK":
        v = (v + [0.0] * 4)[:4]
        return (v[0], v[1], v[2], v[3])
    if n == 3:
        r, g, b = (v + [0.0] * 3)[:3]
        k = 1 - max(r, g, b)
        if k >= 1:
            return (0.0, 0.0, 0.0, 1.0)
        return ((1 - r - k) / (1 - k), (1 - g - k) / (1 - k), (1 - b - k) / (1 - k), k)
    g = v[0] if v else 0.0
    return (0.0, 0.0, 0.0, 1 - g)


def _cmyk_hex(c: tuple[float, float, float, float]) -> str:
    r, g, b = ((1 - x) * (1 - c[3]) for x in c[:3])
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


def _spot_from_cs(cs: pikepdf.Object, where: str) -> list[dict[str, Any]]:
    """Spot ink descriptors for a Separation/DeviceN colour space (empty for process spaces)."""
    if not isinstance(cs, pikepdf.Array) or len(cs) < 3:
        return []
    fam = str(cs[0])
    if fam not in ("/Separation", "/DeviceN"):
        if fam in ("/Indexed", "/I", "/Pattern") and len(cs) > 1:
            return _spot_from_cs(cs[1], where)
        return []
    alt_family, alt_n = _cs_family(cs[2])
    tint = cs[3] if len(cs) > 3 else None
    fn = None
    fn_type = None
    if tint is not None:
        try:
            fn_type = int(tint.get("/FunctionType", -1)) if not isinstance(tint, pikepdf.Array) else 0
            fn = make_function(tint)
        except Exception:  # noqa: BLE001 - unsupported transform: we still list the ink
            fn = None
    names = [_pdf_name_text(cs[1])] if fam == "/Separation" else [_pdf_name_text(x) for x in cs[1]]
    out = []
    for k, nm in enumerate(names):
        if nm in ("None",):
            continue
        preview = None
        cmyk = None
        if fn is not None:
            try:
                inputs = [1.0] if fam == "/Separation" else [1.0 if j == k else 0.0 for j in range(len(names))]
                cmyk = _to_cmyk(fn(inputs), alt_family, alt_n)
                preview = _cmyk_hex(cmyk)
            except Exception:  # noqa: BLE001
                preview = None
        out.append(
            {
                "name": nm,
                "kind": "Separation" if fam == "/Separation" else "DeviceN",
                "alternate": alt_family,
                "tint_transform": {2: "exponential", 3: "stitching", 4: "PostScript", 0: "sampled"}.get(
                    fn_type, "unknown"
                ),
                "preview": preview,
                "cmyk": [round(v * 100, 1) for v in cmyk] if cmyk else None,
                "where": where,
            }
        )
    return out


def _walk_resources(res: pikepdf.Object | None, visit, seen: set[int], depth: int = 0) -> None:
    """Call ``visit(colorspace_obj, where)`` for every colour space reachable from a resources dict."""
    if res is None or depth > 12:
        return
    try:
        ident = res.objgen if res.is_indirect else id(res)
    except Exception:  # noqa: BLE001
        ident = id(res)
    if ident in seen:
        return
    seen.add(ident)
    try:
        for _k, cs in (res.get("/ColorSpace") or {}).items():
            visit(cs, "fill/stroke")
    except Exception:  # noqa: BLE001
        pass
    try:
        for _k, sh in (res.get("/Shading") or {}).items():
            if sh.get("/ColorSpace") is not None:
                visit(sh.ColorSpace, "shading")
    except Exception:  # noqa: BLE001
        pass
    try:
        for _k, pat in (res.get("/Pattern") or {}).items():
            if pat.get("/Shading") is not None and pat.Shading.get("/ColorSpace") is not None:
                visit(pat.Shading.ColorSpace, "shading")
            if pat.get("/Resources") is not None:
                _walk_resources(pat.Resources, visit, seen, depth + 1)
    except Exception:  # noqa: BLE001
        pass
    try:
        for _k, xo in (res.get("/XObject") or {}).items():
            st = str(xo.get("/Subtype", ""))
            if st == "/Image":
                if xo.get("/ColorSpace") is not None:
                    visit(xo.ColorSpace, "image")
            elif st == "/Form":
                _walk_resources(xo.get("/Resources"), visit, seen, depth + 1)
    except Exception:  # noqa: BLE001
        pass
    try:
        for _k, font in (res.get("/Font") or {}).items():
            if str(font.get("/Subtype", "")) == "/Type3" and font.get("/Resources") is not None:
                _walk_resources(font.Resources, visit, seen, depth + 1)
    except Exception:  # noqa: BLE001
        pass


def _open_pike(path: Path, password: str | None) -> pikepdf.Pdf:
    try:
        return pikepdf.open(path, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Could not parse the PDF structure: {e}") from e


def _page_spots(pdf: pikepdf.Pdf, pno: int) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}

    def visit(cs, where):
        for spot in _spot_from_cs(cs, where):
            cur = found.get(spot["name"])
            if cur is None:
                spot["where"] = [where]
                found[spot["name"]] = spot
            elif where not in cur["where"]:
                cur["where"].append(where)

    seen: set = set()
    page = pdf.pages[pno]
    _walk_resources(page.obj.get("/Resources"), visit, seen)
    try:
        for annot in page.obj.get("/Annots") or []:
            ap = annot.get("/AP")
            if ap is not None and ap.get("/N") is not None and ap.N.get("/Resources") is not None:
                _walk_resources(ap.N.Resources, visit, seen)
    except Exception:  # noqa: BLE001
        pass
    return list(found.values())


def _spot_inks_in_doc(path: Path, password: str | None, pages: list[int] | None = None) -> list[dict[str, Any]]:
    """Every spot ink in the document with the (1-based) pages that use it."""
    try:
        pdf = _open_pike(path, password)
    except HTTPException:
        return []
    inks: dict[str, dict[str, Any]] = {}
    with pdf:
        idx = pages if pages is not None else range(len(pdf.pages))
        for i in idx:
            for spot in _page_spots(pdf, i):
                cur = inks.get(spot["name"])
                if cur is None:
                    cur = dict(spot)
                    cur["pages"] = []
                    inks[spot["name"]] = cur
                if i + 1 not in cur["pages"]:
                    cur["pages"].append(i + 1)
                for w in spot["where"]:
                    if w not in cur["where"]:
                        cur["where"].append(w)
    return sorted(inks.values(), key=lambda s: s["name"].lower())


# ---- separations / output preview -----------------------------------------------------------


class SeparationsRequest(_Base):
    page: int = Field(default=1, ge=1)
    dpi: int = Field(default=72, ge=18, le=150)
    simulate_overprint: bool = Field(
        default=False, description="Simulate overprint on the plates (needs Ghostscript: -dOverprint=/simulate)"
    )
    simulate: Literal["cmyk"] = "cmyk"
    tac_threshold: float = Field(default=300.0, ge=100, le=400, description="Total area coverage limit in percent")
    inline_png: bool = Field(
        default=True, description="Embed the plate and heatmap PNGs as data URLs in `data` (they are also output files)"
    )
    engine: Literal["auto", "mupdf", "ghostscript"] = "auto"


def _png_data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _gray_png(arr) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(arr, "L").save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _rgb_png(arr) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(arr, "RGB").save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _plates_mupdf(page: pymupdf.Page, dpi: int):
    """(plate name -> ink array 0..255) from a DeviceCMYK render; spot colours fold into their alternates."""
    import numpy as np

    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csCMYK, alpha=False, annots=True)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    plates = {name: arr[..., k] for k, name in enumerate(PROCESS_NAMES)}
    return plates, pix.width, pix.height


def _plates_ghostscript(gs: str, path: Path, pno: int, dpi: int, workdir: Path, password: str | None = None,
                        overprint: bool = False):
    """Real separations with Ghostscript's tiffsep device: one TIFF per colorant, spots included."""
    import numpy as np
    from PIL import Image

    out = workdir / "sep.tif"
    cmd = [
        gs,
        "-dNOPAUSE",
        "-dBATCH",
        "-dSAFER",
        "-dQUIET",
        "-sDEVICE=tiffsep",
        f"-r{dpi}",
        f"-dFirstPage={pno + 1}",
        f"-dLastPage={pno + 1}",
        "-dMaxSpots=28",
        f"-sOutputFile={out}",
    ]
    if overprint:
        cmd.insert(5, "-dOverprint=/simulate")
    if password:
        cmd.append(f"-sPDFPassword={password}")
    cmd.append(str(path))
    proc = run(cmd, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip()[-400:] or "Ghostscript failed")
    plates = {}
    width = height = 0
    for f in sorted(workdir.glob("sep(*).tif")):
        name = f.stem[len("sep(") : -1]
        with Image.open(f) as im:
            gray = np.asarray(im.convert("L"))
        # tiffsep plates are stored like a printing plate: 255 = paper, 0 = solid ink
        plates[name] = (255 - gray).astype(np.uint8)
        height, width = gray.shape
    if not plates:
        raise RuntimeError("Ghostscript produced no separation files")
    return plates, width, height


@router.post("/separations", response_model=ToolResult)
def separations(req: SeparationsRequest):
    """Per-plate ink coverage with plate previews and a TAC (total area coverage) heatmap."""
    import numpy as np

    doc = open_pdf(req.file_id, req.password)
    path = store.path(req.file_id)
    base = Path(store.get(req.file_id).name).stem
    warnings: list[str] = []
    try:
        page = _page(doc, req.page)
        spots = _spot_inks_in_doc(path, req.password, [req.page - 1])
        gs = ghostscript_bin()
        use_gs = req.engine == "ghostscript" or (
            req.engine == "auto" and gs is not None and (bool(spots) or req.simulate_overprint))
        if req.simulate_overprint and gs is None:
            warnings.append("Overprint simulation needs Ghostscript (install it or set FOLIO_GS_BIN); the plates "
                            "show the knockout result instead.")
        if req.engine == "ghostscript" and gs is None:
            raise HTTPException(
                status_code=501,
                detail="True spot-colour separations require Ghostscript; install it and set FOLIO_GS_BIN.",
            )
        engine = "mupdf"
        plates = None
        if use_gs and gs is not None:
            import tempfile

            with tempfile.TemporaryDirectory(prefix="folio-sep-") as td:
                try:
                    plates, width, height = _plates_ghostscript(gs, path, req.page - 1, req.dpi, Path(td), req.password,
                                                                overprint=req.simulate_overprint)
                    engine = "ghostscript"
                except Exception as e:  # noqa: BLE001 - fall back to the MuPDF render
                    warnings.append(f"Ghostscript separations failed ({e}); showing a DeviceCMYK simulation instead.")
        if plates is None:
            plates, width, height = _plates_mupdf(page, req.dpi)
            if spots:
                warnings.append(
                    "Spot colours were converted through their alternate CMYK values; "
                    "install Ghostscript for true spot plates."
                )
        page_rect = page.rect
        boxes = _preview_boxes(page)
    finally:
        doc.close()

    outputs = []
    rows = []
    spot_info = {s["name"]: s for s in spots}
    tac = np.zeros((height, width), dtype=np.float32)
    for name, ink in plates.items():
        ink_f = ink.astype(np.float32)
        tac += ink_f / 255.0 * 100.0
        coverage = float(ink_f.mean() / 255.0 * 100.0)
        png = _gray_png((255 - ink).astype(np.uint8))
        sf = store.save_bytes(png, f"{base}-p{req.page}-plate-{name.replace(' ', '_')}.png", "image/png")
        outputs.append(file_out(sf))
        row: dict[str, Any] = {
            "name": name,
            "type": "process" if name in PROCESS_NAMES else "spot",
            "coverage_percent": round(coverage, 2),
            "solid_percent": round(float((ink >= 250).mean() * 100.0), 2),
            "file": sf.name,
            "cmyk": list(PROCESS_CMYK[name]) if name in PROCESS_CMYK else (spot_info.get(name) or {}).get("cmyk"),
            "rgb": PROCESS_RGB.get(name) or (spot_info.get(name) or {}).get("preview") or "#808080",
        }
        if req.inline_png:
            row["png"] = _png_data_url(png)
        rows.append(row)
    over = tac > req.tac_threshold
    max_tac = float(tac.max()) if tac.size else 0.0
    percent_over = float(over.mean() * 100.0) if tac.size else 0.0
    shade = (255 - np.clip(tac / 4.0, 0, 255)).astype(np.uint8)  # 400% TAC -> black
    heat = np.stack([shade, shade, shade], axis=-1)
    heat[over] = (220, 30, 30)
    heat_png = _rgb_png(heat)
    sf = store.save_bytes(heat_png, f"{base}-p{req.page}-tac-heatmap.png", "image/png")
    outputs.append(file_out(sf))
    tac_data: dict[str, Any] = {
        "threshold_percent": req.tac_threshold,
        "max_tac_percent": round(max_tac, 1),
        "percent_over": round(percent_over, 3),
        "status": "pass" if percent_over == 0 else ("warn" if percent_over < 1 else "fail"),
        "file": sf.name,
    }
    if req.inline_png:
        tac_data["png"] = _png_data_url(heat_png)
    data = {
        "page": req.page,
        "engine": engine,
        "simulate": req.simulate,
        "dpi": req.dpi,
        "pixels": {"width": width, "height": height},
        "page_size_pt": [round(page_rect.width, 2), round(page_rect.height, 2)],
        "plates": rows,
        "tac": tac_data,
        "spot_colors": [{k: v for k, v in s.items() if k != "pages"} for s in spots],
        "boxes": boxes,
        "overprint_simulated": bool(req.simulate_overprint and engine == "ghostscript"),
    }
    return ToolResult(outputs=outputs, data=data, warnings=warnings)


PROCESS_CMYK: dict[str, tuple[float, float, float, float]] = {
    "Cyan": (100.0, 0.0, 0.0, 0.0), "Magenta": (0.0, 100.0, 0.0, 0.0), "Yellow": (0.0, 0.0, 100.0, 0.0),
    "Black": (0.0, 0.0, 0.0, 100.0),
}
PROCESS_RGB: dict[str, str] = {"Cyan": "#00aeef", "Magenta": "#ec008c", "Yellow": "#fff200", "Black": "#231f20"}


def _preview_boxes(page: pymupdf.Page) -> dict[str, list[float] | None]:
    """Media/crop/bleed/trim/art boxes in the displayed (rotated) page coordinates, for overlays."""
    out: dict[str, list[float] | None] = {}
    rm = page.rotation_matrix
    for key in ("mediabox", "cropbox", "bleedbox", "trimbox", "artbox"):
        try:
            r = getattr(page, key)
        except Exception:  # noqa: BLE001
            r = None
        if r is None or r.is_empty:
            out[key.replace("box", "")] = None
            continue
        rr = (pymupdf.Rect(r) - (page.cropbox.x0, page.cropbox.y0, page.cropbox.x0, page.cropbox.y0)) * rm
        rr.normalize()
        out[key.replace("box", "")] = [round(v, 2) for v in rr]
    return out


# ---- colour-space objects (Output Preview object filter) --------------------------------------------


class ColorspaceObjectsRequest(_Base):
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=3000, ge=1, le=20000)


@router.post("/colorspace-objects", response_model=ToolResult)
def colorspace_objects(req: ColorspaceObjectsRequest):
    """Objects of one page grouped by colour space (DeviceRGB, DeviceCMYK, DeviceGray, Spot, ICC, Lab),
    with boxes in the displayed page's coordinates, from the preflight content scan (forms included)."""
    from . import preflight

    doc = open_pdf(req.file_id, req.password)
    path = store.path(req.file_id)
    try:
        page = _page(doc, req.page)
        tm = page.transformation_matrix
        rect = page.rect
        with _open_pike(path, req.password) as pdf:
            scan = preflight._Scanner().scan_page(pdf.pages[req.page - 1])
    finally:
        doc.close()
    groups: dict[str, int] = {}
    items: list[dict[str, Any]] = []
    for what, family, model, calibrated, spots, bbox in scan.objects:
        cat = preflight.colorspace_category(family, model, calibrated)
        groups[cat] = groups.get(cat, 0) + 1
        if bbox is None or len(items) >= req.limit:
            continue
        r = pymupdf.Rect(bbox) * tm
        r.normalize()
        r &= rect
        if r.is_empty:
            continue
        items.append({"kind": what, "colorspace": cat, "family": family, "spots": list(spots),
                      "bbox": [round(v, 2) for v in r]})
    data = {"page": req.page, "page_size_pt": [round(rect.width, 2), round(rect.height, 2)], "counts": groups,
            "objects": items, "truncated": sum(groups.values()) > len(items)}
    if scan.errors:
        data["notes"] = scan.errors[:10]
    return ToolResult(outputs=[], data=data)


# ---- object inspector ------------------------------------------------------------------------


class ObjectsRequest(_Base):
    page: int = Field(default=1, ge=1)
    filter: Literal["all", "images", "text", "vector", "shadings"] = "all"
    limit: int = Field(default=500, ge=1, le=5000)


_PAINT_OPS = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"}
_TEXT_OPS = {"Tj", "TJ", "'", '"'}


def _scan_content(pdf_page: pikepdf.Page) -> dict[str, Any]:
    """Walk the page content stream once, recording the colour space in force at each paint.

    Returns ``{"paths": [(fill_cs, stroke_cs), ...], "texts": [(fill_cs, render_mode, fill_values), ...]}``;
    only the top-level stream is scanned (form XObjects are not expanded), so callers align it
    with PyMuPDF's lists only when the counts agree.
    """
    res = pdf_page.obj.get("/Resources")
    paths: list[tuple[str, str]] = []
    texts: list[tuple[str, int, tuple]] = []
    fill, stroke, tr = "DeviceGray", "DeviceGray", 0
    fill_vals: tuple = (0.0,)
    stack: list[tuple[str, str, int, tuple]] = []
    try:
        ops = list(pikepdf.parse_content_stream(pdf_page))
    except Exception:  # noqa: BLE001
        return {"paths": paths, "texts": texts, "ok": False}
    for operands, op in ops:
        o = str(op)
        if o == "q":
            stack.append((fill, stroke, tr, fill_vals))
        elif o == "Q":
            if stack:
                fill, stroke, tr, fill_vals = stack.pop()
        elif o in ("g", "rg", "k", "G", "RG", "K"):
            fam = {"g": "DeviceGray", "rg": "DeviceRGB", "k": "DeviceCMYK"}[o.lower()]
            if o.islower():
                fill = fam
                fill_vals = _operand_values(operands)
            else:
                stroke = fam
        elif o in ("cs", "CS") and operands:
            fam, _n = _cs_family(operands[0], res)
            if o == "cs":
                fill = fam
                fill_vals = ()
            else:
                stroke = fam
        elif o in ("sc", "scn"):
            fill_vals = _operand_values(operands)
        elif o == "Tr" and operands:
            try:
                tr = int(operands[0])
            except (TypeError, ValueError):
                pass
        elif o in _PAINT_OPS:
            paths.append((fill, stroke))
        elif o in _TEXT_OPS:
            texts.append((fill, tr, fill_vals))
    return {"paths": paths, "texts": texts, "ok": True}


def _operand_values(operands) -> tuple:
    out = []
    for v in operands:
        try:
            out.append(round(float(v), 4))
        except (TypeError, ValueError):
            out.append(str(v))
    return tuple(out)


def _runs(items: list) -> list[tuple[Any, int]]:
    """Collapse consecutive equal items: [(item, count), ...]."""
    out: list[tuple[Any, int]] = []
    for it in items:
        if out and out[-1][0] == it:
            out[-1] = (it, out[-1][1] + 1)
        else:
            out.append((it, 1))
    return out


def _span_colorspaces(spans: list[dict], texts: list[tuple]) -> list[str | None]:
    """Fill colour space per texttrace span, aligned with the content stream's text-showing operators.

    MuPDF reports span colours already converted to RGB, so the source colour space comes from the
    content scan. A span boundary happens wherever the fill colour changes, so the runs of equal
    (colour space, colour values) in the stream line up one-to-one with the runs of equal span
    colours. When they do not (text in form XObjects, Type 3 glyphs), None is returned per span.
    """
    if not spans or not texts:
        return [None] * len(spans)
    op_runs = _runs([(t[0], t[2]) for t in texts])
    span_runs = _runs([tuple(round(float(c), 3) for c in (sp.get("color") or ())) for sp in spans])
    if len(op_runs) != len(span_runs):
        return [None] * len(spans)
    out: list[str | None] = []
    for (key, _n), (_c, count) in zip(op_runs, span_runs, strict=True):
        out.extend([key[0]] * count)
    return out


def _rgb_hex(c) -> str | None:
    if c is None:
        return None
    try:
        if isinstance(c, int):
            return f"#{c:06x}"
        r, g, b = (round(min(max(float(v), 0), 1) * 255) for v in c[:3])
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:  # noqa: BLE001
        return None


_RENDER_MODES = {
    0: "fill",
    1: "stroke",
    2: "fill+stroke",
    3: "invisible",
    4: "fill+clip",
    5: "stroke+clip",
    6: "fill+stroke+clip",
    7: "clip",
}


@router.post("/objects", response_model=ToolResult)
def objects(req: ObjectsRequest):
    """List the images, text spans, vector paths and shadings of one page with their colour data."""
    doc = open_pdf(req.file_id, req.password)
    path = store.path(req.file_id)
    try:
        page = _page(doc, req.page)
        scan: dict[str, Any] = {"paths": [], "texts": [], "ok": False}
        try:
            with _open_pike(path, req.password) as pdf:
                scan = _scan_content(pdf.pages[req.page - 1])
                shading_defs = _shading_defs(pdf.pages[req.page - 1])
        except HTTPException:
            shading_defs = []
        rows: dict[str, list[dict[str, Any]]] = {"images": [], "text": [], "vectors": [], "shadings": []}
        want = req.filter
        if want in ("all", "images"):
            for info in page.get_image_info(xrefs=True):
                bbox = pymupdf.Rect(info["bbox"])
                a, b, c, d = info["transform"][:4]
                disp_w = math.hypot(a, b) or bbox.width or 1
                disp_h = math.hypot(c, d) or bbox.height or 1
                xref = info.get("xref") or 0
                filt = None
                if xref:
                    t, v = doc.xref_get_key(xref, "Filter")
                    filt = v.strip("[]/ ").replace("/", " ") if t != "null" else "none"
                rows["images"].append(
                    {
                        "type": "image",
                        "bbox": [round(v, 2) for v in bbox],
                        "pixels": f"{info['width']}×{info['height']}",
                        "ppi": round(min(info["width"] * 72 / disp_w, info["height"] * 72 / disp_h), 1),
                        "colorspace": info.get("cs-name")
                        or {1: "DeviceGray", 3: "DeviceRGB", 4: "DeviceCMYK"}.get(info.get("colorspace"), "unknown"),
                        "bpc": info.get("bpc"),
                        "filter": filt,
                        "has_mask": bool(info.get("has-mask")),
                        "size_kb": round((info.get("size") or 0) / 1024, 1),
                        "xref": xref or None,
                    }
                )
        if want in ("all", "text"):
            spans = page.get_texttrace()
            text_cs = scan["texts"] if scan["ok"] else []
            cs_set = sorted({t[0] for t in text_cs})
            uniform_cs = cs_set[0] if len(cs_set) == 1 else None
            per_span = _span_colorspaces(spans, text_cs) if not uniform_cs else [uniform_cs] * len(spans)
            for k, sp in enumerate(spans):
                txt = "".join(chr(ch[0]) for ch in sp.get("chars", []) if ch[0] >= 32)
                rows["text"].append(
                    {
                        "type": "text",
                        "text": (txt[:60] + "…") if len(txt) > 60 else txt,
                        "font": sp.get("font"),
                        "size": round(float(sp.get("size", 0)), 2),
                        "render_mode": _RENDER_MODES.get(int(sp.get("type", 0)), str(sp.get("type"))),
                        "fill_colorspace": per_span[k] or ("one of: " + ", ".join(cs_set) if cs_set else "unknown"),
                        "color": _rgb_hex(sp.get("color")),
                        "stroke_width": round(float(sp.get("linewidth", 0)), 2)
                        if int(sp.get("type", 0)) in (1, 2, 5, 6)
                        else None,
                        "opacity": round(float(sp.get("opacity", 1)), 2),
                        "bbox": [round(v, 2) for v in sp.get("bbox", (0, 0, 0, 0))],
                    }
                )
        if want in ("all", "vector"):
            drawings = page.get_drawings()
            aligned = scan["ok"] and len(scan["paths"]) == len(drawings)
            cs_set = sorted({c for pair in scan["paths"] for c in pair}) if scan["ok"] else []
            for k, d in enumerate(drawings):
                kind = {"f": "fill", "s": "stroke", "fs": "fill+stroke"}.get(d.get("type", ""), d.get("type", ""))
                if aligned:
                    fill_cs, stroke_cs = scan["paths"][k]
                else:
                    fill_cs = stroke_cs = (
                        ("mixed: " + ", ".join(cs_set)) if len(cs_set) > 1 else (cs_set[0] if cs_set else "unknown")
                    )
                rows["vectors"].append(
                    {
                        "type": "vector",
                        "kind": kind,
                        "segments": len(d.get("items", [])),
                        "stroke_width": round(float(d.get("width") or 0), 3) if d.get("color") is not None else None,
                        "stroke_colorspace": stroke_cs if d.get("color") is not None else None,
                        "stroke_color": _rgb_hex(d.get("color")),
                        "fill_colorspace": fill_cs if d.get("fill") is not None else None,
                        "fill_color": _rgb_hex(d.get("fill")),
                        "opacity": round(float(min(d.get("fill_opacity", 1) or 1, d.get("stroke_opacity", 1) or 1)), 2),
                        "bbox": [round(v, 2) for v in d.get("rect", (0, 0, 0, 0))],
                    }
                )
        if want in ("all", "shadings"):
            boxes = [b for b in page.get_bboxlog() if b[0] in ("fill-shade", "stroke-shade")]
            for k, (typ, rect) in enumerate(boxes):
                sd = shading_defs[k] if k < len(shading_defs) else {}
                rows["shadings"].append(
                    {
                        "type": "shading",
                        "paint": typ.replace("-shade", ""),
                        "shading_type": sd.get("shading_type"),
                        "colorspace": sd.get("colorspace"),
                        "bbox": [round(v, 2) for v in rect],
                    }
                )
            for sd in shading_defs[len(boxes) :]:
                rows["shadings"].append({"type": "shading", "paint": "resource", **sd, "bbox": None})
        total = sum(len(v) for v in rows.values())
        for key in rows:
            rows[key] = rows[key][: req.limit]
    finally:
        doc.close()
    data: dict[str, Any] = {
        "page": req.page,
        "filter": req.filter,
        "summary": {
            "images": len(rows["images"]),
            "text_spans": len(rows["text"]),
            "vector_paths": len(rows["vectors"]),
            "shadings": len(rows["shadings"]),
            "total": total,
        },
    }
    if not scan["ok"]:
        data["note"] = "The content stream could not be parsed, so colour spaces are reported from the rendering only."
    for key, val in rows.items():
        if val:
            data[key] = val
    return ToolResult(outputs=[], data=data)


_SHADING_TYPES = {
    1: "function",
    2: "axial",
    3: "radial",
    4: "free-form triangle mesh",
    5: "lattice mesh",
    6: "Coons patch",
    7: "tensor patch",
}


def _shading_defs(pdf_page: pikepdf.Page) -> list[dict[str, Any]]:
    out = []
    res = pdf_page.obj.get("/Resources")
    if res is None:
        return out
    seen: set = set()

    def add(sh, name):
        try:
            key = sh.objgen if sh.is_indirect else id(sh)
        except Exception:  # noqa: BLE001
            key = id(sh)
        if key in seen:
            return
        seen.add(key)
        fam, _n = _cs_family(sh.get("/ColorSpace"), res)
        out.append(
            {"name": name, "shading_type": _SHADING_TYPES.get(int(sh.get("/ShadingType", 0)), "?"), "colorspace": fam}
        )

    try:
        for k, sh in (res.get("/Shading") or {}).items():
            add(sh, str(k).lstrip("/"))
        for k, pat in (res.get("/Pattern") or {}).items():
            if pat.get("/Shading") is not None:
                add(pat.Shading, str(k).lstrip("/"))
    except Exception:  # noqa: BLE001
        pass
    return out


# ---- ink manager -----------------------------------------------------------------------------


def _process_usage(doc: pymupdf.Document, idx: list[int]) -> dict[str, list[int]]:
    """Which process plates each page actually paints on, from a coarse DeviceCMYK render."""
    import numpy as np

    used: dict[str, list[int]] = {n: [] for n in PROCESS_NAMES}
    for i in idx:
        pix = doc[i].get_pixmap(dpi=24, colorspace=pymupdf.csCMYK, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        for k, name in enumerate(PROCESS_NAMES):
            if int(arr[..., k].max()) > 2:
                used[name].append(i + 1)
    return used


def _list_inks(file_id: str, password: str | None, pages: str | None) -> dict[str, Any]:
    doc = open_pdf(file_id, password)
    try:
        idx = _pages(pages, doc.page_count)
        process = _process_usage(doc, idx)
        page_count = doc.page_count
    finally:
        doc.close()
    spots = _spot_inks_in_doc(store.path(file_id), password, idx)
    inks: list[dict[str, Any]] = []
    for k, name in enumerate(PROCESS_NAMES):
        c = [0.0, 0.0, 0.0, 0.0]
        c[k] = 1.0
        inks.append(
            {
                "name": name,
                "type": "process",
                "pages": process[name],
                "preview": _cmyk_hex(tuple(c)),
                "alternate": None,
                "kind": "DeviceCMYK",
            }
        )
    for s in spots:
        inks.append(
            {
                "name": s["name"],
                "type": "spot",
                "pages": s["pages"],
                "preview": s["preview"],
                "alternate": s["alternate"],
                "kind": s["kind"],
                "tint_transform": s["tint_transform"],
                "used_in": ", ".join(s["where"]),
            }
        )
    return {
        "page_count": page_count,
        "plates": len([i for i in inks if i["pages"]]),
        "spot_count": len(spots),
        "inks": inks,
        "ghostscript": ghostscript_bin() is not None,
    }


@router.get("/inks/{file_id}")
def list_inks(file_id: str, password: str | None = None, pages: str | None = None):
    """Process and spot inks in the document, with the pages that use each."""
    return _list_inks(file_id, password, pages)


class InksRequest(_Base):
    pages: str = "all"


@router.post("/inks", response_model=ToolResult)
def list_inks_post(req: InksRequest):
    return ToolResult(outputs=[], data=_list_inks(req.file_id, req.password, req.pages))


class RemapRequest(_Base):
    spot_name: str = Field(min_length=1)
    target: str = Field(default="cmyk", description="'cmyk' or the name of another spot ink")
    pages: str = "all"
    remap: dict[str, str] | None = Field(default=None, description="Several spots at once: {spot: 'cmyk' | spot}")

    def mapping(self) -> dict[str, str]:
        m = dict(self.remap or {})
        if self.spot_name:
            m.setdefault(self.spot_name, self.target)
        return {k.strip(): v.strip() for k, v in m.items() if k.strip()}


def _device_op(cmyk: tuple[float, float, float, float], stroke: bool) -> tuple[list, pikepdf.Operator]:
    return ([pikepdf.Object.parse(_fmt(v).encode()) for v in cmyk], pikepdf.Operator("K" if stroke else "k"))


def _rewrite_stream(ops: list, res: pikepdf.Object | None, targets: dict[str, Any]) -> tuple[list, int]:
    """Replace ``/Name cs … scn`` sequences for the targeted Separation resources with ``k`` operators."""
    out: list = []
    fill_name = stroke_name = None
    stack: list[tuple] = []
    replaced = 0
    for operands, op in ops:
        o = str(op)
        if o == "q":
            stack.append((fill_name, stroke_name))
        elif o == "Q":
            if stack:
                fill_name, stroke_name = stack.pop()
        if o in ("cs", "CS") and operands:
            nm = str(operands[0])
            if nm in targets:
                if o == "cs":
                    fill_name = nm
                else:
                    stroke_name = nm
                # The initial colour of a freshly selected Separation space is tint 1.0.
                out.append(_device_op(targets[nm]["fn"](1.0), o == "CS"))
                replaced += 1
                continue
            if o == "cs":
                fill_name = None
            else:
                stroke_name = None
        elif o in ("g", "rg", "k"):
            fill_name = None
        elif o in ("G", "RG", "K"):
            stroke_name = None
        elif o in ("sc", "scn", "SC", "SCN"):
            nm = fill_name if o.islower() else stroke_name
            if nm is not None and operands and not isinstance(operands[-1], pikepdf.Name):
                try:
                    tint = float(operands[0])
                except (TypeError, ValueError):
                    tint = 1.0
                out.append(_device_op(targets[nm]["fn"](tint), o.isupper()))
                replaced += 1
                continue
        out.append((operands, op))
    return out, replaced


def _remap_targets(
    res: pikepdf.Object | None, mapping: dict[str, str], warnings: list[str], page_no: int
) -> dict[str, Any]:
    """Resource names (e.g. ``/CS0``) whose Separation is mapped to process, with a tint -> CMYK function."""
    targets: dict[str, Any] = {}
    if res is None or res.get("/ColorSpace") is None:
        return targets
    for key, cs in res.ColorSpace.items():
        if not (isinstance(cs, pikepdf.Array) and len(cs) >= 4 and str(cs[0]) == "/Separation"):
            continue
        nm = _pdf_name_text(cs[1])
        if mapping.get(nm) != "cmyk":
            continue
        alt_family, alt_n = _cs_family(cs[2])
        try:
            fn = make_function(cs[3])
        except Exception as e:  # noqa: BLE001
            warnings.append(f"Page {page_no}: {nm} has an unsupported tint transform ({e}); left as a spot")
            continue
        targets[str(key)] = {"name": nm, "fn": lambda t, fn=fn, f=alt_family, n=alt_n: _to_cmyk(fn([t]), f, n)}
    return targets


def _rename_separations(
    res: pikepdf.Object | None, mapping: dict[str, str], renamed: set[str], seen: set, depth: int = 0
) -> None:
    """Spot -> spot aliasing: change the colorant name inside every matching Separation array."""
    if res is None or depth > 12:
        return
    try:
        key = res.objgen if res.is_indirect else id(res)
    except Exception:  # noqa: BLE001
        key = id(res)
    if key in seen:
        return
    seen.add(key)

    def fix(cs):
        if isinstance(cs, pikepdf.Array) and len(cs) >= 2 and str(cs[0]) == "/Separation":
            nm = _pdf_name_text(cs[1])
            tgt = mapping.get(nm)
            if tgt and tgt != "cmyk" and tgt != nm:
                cs[1] = pikepdf.Name("/" + tgt)
                renamed.add(nm)
        elif isinstance(cs, pikepdf.Array) and len(cs) >= 2 and str(cs[0]) == "/DeviceN":
            names = cs[1]
            for i in range(len(names)):
                nm = _pdf_name_text(names[i])
                tgt = mapping.get(nm)
                if tgt and tgt != "cmyk" and tgt != nm:
                    names[i] = pikepdf.Name("/" + tgt)
                    renamed.add(nm)

    try:
        for _k, cs in (res.get("/ColorSpace") or {}).items():
            fix(cs)
        for _k, sh in (res.get("/Shading") or {}).items():
            fix(sh.get("/ColorSpace"))
        for _k, pat in (res.get("/Pattern") or {}).items():
            if pat.get("/Shading") is not None:
                fix(pat.Shading.get("/ColorSpace"))
            _rename_separations(pat.get("/Resources"), mapping, renamed, seen, depth + 1)
        for _k, xo in (res.get("/XObject") or {}).items():
            st = str(xo.get("/Subtype", ""))
            if st == "/Image":
                fix(xo.get("/ColorSpace"))
            elif st == "/Form":
                _rename_separations(xo.get("/Resources"), mapping, renamed, seen, depth + 1)
    except Exception:  # noqa: BLE001
        pass


def _res_key(res: pikepdf.Object, owner: tuple) -> tuple:
    """Identity of a resource dictionary: its object number, or its owner's when it is direct."""
    try:
        if res.is_indirect:
            return ("obj", *res.objgen)
    except Exception:  # noqa: BLE001
        pass
    return ("direct", *owner)


def _objgen(obj: pikepdf.Object) -> tuple:
    try:
        if obj.is_indirect:
            return tuple(obj.objgen)
    except Exception:  # noqa: BLE001
        pass
    return (id(obj), 0)


# (resource dict, resource key, colour space name) whose deletion waits for the final usage scan
_Pending = list[tuple[pikepdf.Object, tuple, str]]


def _convert_forms(
    res: pikepdf.Object | None,
    res_key: tuple,
    mapping: dict[str, str],
    warnings: list[str],
    page_no: int,
    seen: set,
    pending: _Pending,
    depth: int = 0,
) -> int:
    """Rewrite the content of form XObjects (recursively) that paint with a remapped Separation."""
    if res is None or depth > 12 or res.get("/XObject") is None:
        return 0
    replaced = 0
    for _k, xo in res.XObject.items():
        try:
            if str(xo.get("/Subtype", "")) != "/Form":
                continue
            own = xo.get("/Resources")
            sub = own if own is not None else res
            sub_key = _res_key(own, _objgen(xo)) if own is not None else res_key
            mark = (_objgen(xo), sub_key)
            if mark in seen:
                continue
            seen.add(mark)
            targets = _remap_targets(sub, mapping, warnings, page_no)
            if targets:
                ops = list(pikepdf.parse_content_stream(xo))
                new_ops, n = _rewrite_stream(ops, sub, targets)
                if n:
                    xo.write(pikepdf.unparse_content_stream(new_ops))
                    replaced += n
                    pending.extend((sub, sub_key, key_name) for key_name in targets)
            replaced += _convert_forms(sub, sub_key, mapping, warnings, page_no, seen, pending, depth + 1)
        except Exception as e:  # noqa: BLE001
            warnings.append(f"Page {page_no}: a form XObject could not be converted ({e})")
    return replaced


def _cs_names_in(stream_owner) -> set[str]:
    """Colour-space resource names selected by ``cs``/``CS`` in one content stream (``*`` = unreadable)."""
    names: set[str] = set()
    try:
        for operands, op in pikepdf.parse_content_stream(stream_owner):
            o = str(op)
            if o in ("cs", "CS") and operands:
                names.add(str(operands[0]))
            elif o == "INLINE IMAGE" and operands:
                obj = getattr(operands[0], "obj", None)
                cs = obj.get("/ColorSpace") if obj is not None else None
                if isinstance(cs, pikepdf.Name):
                    names.add(str(cs))
    except Exception:  # noqa: BLE001 - unparsable stream: assume it may use anything
        names.add("*")
    return names


def _colorspace_usage(pdf: pikepdf.Pdf) -> dict[tuple, dict[str, set[int]]]:
    """For every resource dict in the document: colour-space name -> pages whose content selects it."""
    used: dict[tuple, dict[str, set[int]]] = {}

    def note(key: tuple, names: set[str], page_no: int) -> None:
        bucket = used.setdefault(key, {})
        for n in names:
            bucket.setdefault(n, set()).add(page_no)

    def forms(res: pikepdf.Object | None, key: tuple, page_no: int, seen: set, depth: int) -> None:
        if res is None or depth > 12 or res.get("/XObject") is None:
            return
        for _k, xo in res.XObject.items():
            try:
                if str(xo.get("/Subtype", "")) != "/Form":
                    continue
                own = xo.get("/Resources")
                sub = own if own is not None else res
                sub_key = _res_key(own, _objgen(xo)) if own is not None else key
                mark = (_objgen(xo), sub_key)
                if mark in seen:
                    continue
                seen.add(mark)
                note(sub_key, _cs_names_in(xo), page_no)
                forms(sub, sub_key, page_no, seen, depth + 1)
            except Exception:  # noqa: BLE001
                continue

    for i, page in enumerate(pdf.pages):
        res = page.obj.get("/Resources")
        if res is None:
            continue
        key = _res_key(res, _objgen(page.obj))
        note(key, _cs_names_in(page), i + 1)
        forms(res, key, i + 1, set(), 0)
    return used


@router.post("/inks/remap", response_model=ToolResult)
def remap_inks(req: RemapRequest):
    """Convert spot inks to process (evaluating their tint transforms) or alias one spot to another.

    Content streams are rewritten first (``/CS0 cs 0.5 scn`` becomes ``c m y k k``); the Separation
    entries are removed from ``/ColorSpace`` only afterwards, and only when no content anywhere in
    the document still selects them: pages often share one resource dictionary, so a page outside
    the selection may still need the spot.
    """
    mapping = req.mapping()
    if not mapping:
        raise HTTPException(status_code=400, detail="Provide spot_name and target (or a remap dictionary)")
    doc = open_pdf(req.file_id, req.password)
    try:
        idx = _pages(req.pages, doc.page_count)
    finally:
        doc.close()
    path = store.path(req.file_id)
    name = store.get(req.file_id).name
    before = {s["name"]: s for s in _spot_inks_in_doc(path, req.password, idx)}
    missing = [k for k in mapping if k not in before]
    if missing:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Spot ink(s) not found on the selected pages: {', '.join(missing)}. "
                f"Known: {', '.join(before) or 'none'}"
            ),
        )
    unsupported = [k for k, v in mapping.items() if v == "cmyk" and before[k]["kind"] == "DeviceN"]
    if unsupported:
        gs = ghostscript_bin()
        raise HTTPException(
            status_code=501,
            detail=(
                f"{', '.join(unsupported)} is a DeviceN colorant; converting DeviceN to process needs a RIP "
                + (
                    "(Ghostscript is installed: run the PDF through it with -sColorConversionStrategy=CMYK)."
                    if gs
                    else "(install Ghostscript and set FOLIO_GS_BIN)."
                )
            ),
        )
    warnings: list[str] = []
    replaced = 0
    renamed: set[str] = set()
    pending: _Pending = []
    with _open_pike(path, req.password) as pdf:
        # Pass 1: rewrite every selected page (and its forms) while all resources are still intact.
        for i in idx:
            page = pdf.pages[i]
            res = page.obj.get("/Resources")
            res_key = _res_key(res, _objgen(page.obj)) if res is not None else ("none",)
            targets = _remap_targets(res, mapping, warnings, i + 1)
            if targets:
                try:
                    page.contents_coalesce()
                    ops = list(pikepdf.parse_content_stream(page))
                except Exception as e:  # noqa: BLE001
                    raise HTTPException(
                        status_code=422, detail=f"Page {i + 1}: content stream could not be parsed ({e})"
                    ) from e
                new_ops, n = _rewrite_stream(ops, res, targets)
                if n:
                    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
                    replaced += n
                    pending.extend((res, res_key, key_name) for key_name in targets)
            replaced += _convert_forms(res, res_key, mapping, warnings, i + 1, set(), pending)
            # Images / shadings painted in a Separation cannot be re-encoded here.
            for spot in _page_spots(pdf, i):
                if mapping.get(spot["name"]) == "cmyk" and any(w in ("image", "shading") for w in spot["where"]):
                    warnings.append(
                        f"Page {i + 1}: {spot['name']} is also used by an image or shading, which stays a spot "
                        "(a RIP or Ghostscript -sColorConversionStrategy=CMYK converts those)."
                    )
        # Pass 2: drop the Separation resources that nothing selects any more.
        usage = _colorspace_usage(pdf) if pending else {}
        done: set[tuple] = set()
        for res, res_key, key_name in pending:
            if (res_key, key_name) in done:
                continue
            done.add((res_key, key_name))
            users = usage.get(res_key, {})
            still = users.get(key_name, set()) | users.get("*", set())
            if key_name not in res.ColorSpace:
                continue
            if still:
                spot = _pdf_name_text(res.ColorSpace[key_name][1])
                pages_txt = ", ".join(str(p) for p in sorted(still))
                warnings.append(
                    f"{spot} stays defined because page(s) {pages_txt} share these resources and still use it; "
                    "include them in the page selection to convert them too."
                )
            else:
                del res.ColorSpace[key_name]
        # Spot -> spot aliasing renames the colorant in place.
        for i in idx:
            _rename_separations(pdf.pages[i].obj.get("/Resources"), mapping, renamed, set())
        fid, out_path = store.output_path(with_suffix(name, "-inks"))
        pdf.save(out_path)
    sf = store.register_output(fid, out_path, "application/pdf")
    after = _spot_inks_in_doc(out_path, req.password, idx)
    after_names = {s["name"] for s in after}
    cmyk_done = [k for k, v in mapping.items() if v == "cmyk" and k not in after_names]
    if not replaced and not renamed:
        warnings.append("Nothing was converted: the selected inks are only used by images or shadings.")
    data = {
        "mapping": mapping,
        "color_operators_rewritten": replaced,
        "converted_to_process": cmyk_done,
        "still_defined": [k for k, v in mapping.items() if v == "cmyk" and k in after_names],
        "renamed": sorted(renamed),
        "remaining_spots": [s["name"] for s in after],
        "pages": [i + 1 for i in idx],
    }
    return ToolResult(outputs=[file_out(sf)], data=data, warnings=warnings)


# ---- trap presets ----------------------------------------------------------------------------

JoinStyle = Literal["miter", "round", "bevel"]
EndStyle = Literal["miter", "overlap"]


class TrapPresetIn(_Finite):
    """Trap parameters as a RIP (or Acrobat's trap presets) understands them."""

    name: str = Field(default="Default", min_length=1, max_length=100)
    width_pt: float = Field(default=0.25, gt=0, le=8, description="Trap width for colours other than black")
    black_width_pt: float = Field(default=0.5, gt=0, le=8, description="Trap width into solid black")
    join_style: JoinStyle = "miter"
    end_style: EndStyle = "miter"
    step_threshold: float = Field(default=10.0, ge=1, le=100, description="Colour change (%) that triggers a trap")
    black_color_limit: float = Field(default=100.0, ge=0, le=100, description="Ink % treated as black")
    black_density_limit: float = Field(default=1.6, ge=0.001, le=10)
    sliding_trap_limit: float = Field(default=70.0, ge=0, le=100)
    trap_color_reduction: float = Field(default=100.0, ge=0, le=100)
    image_trap_placement: Literal["center", "choke", "neutral-density", "spread"] = "center"
    trap_objects_to_images: bool = True
    trap_images_to_images: bool = True
    trap_images_internally: bool = False
    trap_1bit_images: bool = True


def _preset_out(p: TrapPreset) -> dict[str, Any]:
    return {
        "id": p.id,
        "name": p.name,
        "width_pt": p.width_pt,
        "black_width_pt": p.black_width_pt,
        "join_style": p.join_style,
        "end_style": p.end_style,
        "step_threshold": p.step_threshold,
        "black_color_limit": p.black_color_limit,
        "black_density_limit": p.black_density_limit,
        "sliding_trap_limit": p.sliding_trap_limit,
        "trap_color_reduction": p.trap_color_reduction,
        **(json.loads(p.extra) if p.extra else {}),
        "created_at": iso(p.created_at),
        "updated_at": iso(p.updated_at),
    }


_EXTRA_FIELDS = (
    "image_trap_placement",
    "trap_objects_to_images",
    "trap_images_to_images",
    "trap_images_internally",
    "trap_1bit_images",
)


def _apply_preset(row: TrapPreset, body: TrapPresetIn) -> None:
    row.name = body.name.strip()
    row.width_pt = body.width_pt
    row.black_width_pt = body.black_width_pt
    row.join_style = body.join_style
    row.end_style = body.end_style
    row.step_threshold = body.step_threshold
    row.black_color_limit = body.black_color_limit
    row.black_density_limit = body.black_density_limit
    row.sliding_trap_limit = body.sliding_trap_limit
    row.trap_color_reduction = body.trap_color_reduction
    row.extra = json.dumps({k: getattr(body, k) for k in _EXTRA_FIELDS})


def _own_presets(db: Session, owner: str) -> list[TrapPreset]:
    return list(db.scalars(select(TrapPreset).where(TrapPreset.owner == owner).order_by(TrapPreset.name)))


@router.get("/trap-presets")
def list_trap_presets(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return {"presets": [_preset_out(p) for p in _own_presets(db, principal.subject)]}


class TrapPresetSave(TrapPresetIn):
    id: str | None = None


@router.post("/trap-presets", status_code=201)
def save_trap_preset(
    body: TrapPresetSave, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Create a preset, or update it when ``id`` (or an existing ``name``) is given."""
    owner = principal.subject
    row = None
    if body.id:
        row = db.get(TrapPreset, body.id)
        if row is None or row.owner != owner:
            raise HTTPException(status_code=404, detail="Trap preset not found")
    else:
        row = db.scalar(select(TrapPreset).where(TrapPreset.owner == owner, TrapPreset.name == body.name.strip()))
    if row is None:
        if len(_own_presets(db, owner)) >= 100:
            raise HTTPException(status_code=400, detail="Too many trap presets (limit 100); delete one first")
        row = TrapPreset(id=str(uuid.uuid4()), owner=owner)
        db.add(row)
    _apply_preset(row, body)
    db.flush()
    db.refresh(row)
    return _preset_out(row)


@router.delete("/trap-presets/{preset_id}", status_code=204)
def delete_trap_preset(preset_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row = db.get(TrapPreset, preset_id)
    if row is None or row.owner != principal.subject:
        raise HTTPException(status_code=404, detail="Trap preset not found")
    db.delete(row)
    return None


class TrapAssignRequest(TrapPresetIn):
    file_id: str
    password: str | None = None
    preset_id: str | None = Field(default=None, description="Use this stored preset instead of the inline values")
    use_saved: bool = Field(default=False, description="Load the stored preset with the same name, if any")
    save_preset: bool = Field(default=False, description="Also store the inline values as a preset")
    pages: str = "all"


XMP_NS = "https://foliopdf.app/ns/trap/1.0/"


def _pdf_text_string(text: str) -> str:
    """A PDF text string: printable ASCII as a literal, anything else as UTF-16BE with a BOM.

    Readers decode a string without the FE FF BOM as PDFDocEncoding, so raw UTF-8 would garble.
    """
    if text.isascii() and text.isprintable():
        return "(" + text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"
    return "<FEFF" + text.encode("utf-16-be").hex().upper() + ">"


def _trap_xmp_description(payload: dict[str, Any]) -> str:
    props = "".join(
        f"<folio:{k}>{html.escape(str(v))}</folio:{k}>" for k, v in payload.items() if not isinstance(v, (dict, list))
    )
    pages = "".join(f"<rdf:li>{p}</rdf:li>" for p in payload.get("pages", []))
    return (
        f'<rdf:Description rdf:about="" xmlns:folio="{XMP_NS}">{props}'
        f"<folio:pages><rdf:Seq>{pages}</rdf:Seq></folio:pages></rdf:Description>"
    )


def _merge_xmp(existing: str, description: str) -> str:
    """Insert a description into an XMP packet (replacing an earlier AM PDF Editor trap description)."""
    existing = re.sub(r'<rdf:Description[^>]*xmlns:folio="[^"]*"[^>]*>.*?</rdf:Description>', "", existing, flags=re.S)
    if "</rdf:RDF>" in existing:
        return existing.replace("</rdf:RDF>", description + "</rdf:RDF>", 1)
    return (
        '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        + description
        + '</rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    )


@router.post("/trap-presets/assign", response_model=ToolResult)
def assign_trap_preset(
    req: TrapAssignRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Record a trap preset in the PDF (Info ``/FolioTrapPreset`` + XMP) for the RIP operator.

    AM PDF Editor does not trap: trapping is done by the RIP at output time. This stamps the chosen
    parameters into the document so prepress can read them (``/Trapped`` is left untouched).
    """
    owner = principal.subject
    preset = TrapPresetIn(**req.model_dump(include=set(TrapPresetIn.model_fields)))
    source = "inline"
    if req.preset_id:
        row = db.get(TrapPreset, req.preset_id)
        if row is None or row.owner != owner:
            raise HTTPException(status_code=404, detail="Trap preset not found")
        preset = TrapPresetIn(**{k: v for k, v in _preset_out(row).items() if k in TrapPresetIn.model_fields})
        source = f"preset {row.id}"
    elif req.use_saved:
        row = db.scalar(select(TrapPreset).where(TrapPreset.owner == owner, TrapPreset.name == req.name.strip()))
        if row is not None:
            preset = TrapPresetIn(**{k: v for k, v in _preset_out(row).items() if k in TrapPresetIn.model_fields})
            source = f"preset {row.id}"
    saved_id = None
    if req.save_preset and source == "inline":
        row = db.scalar(select(TrapPreset).where(TrapPreset.owner == owner, TrapPreset.name == preset.name.strip()))
        if row is None:
            row = TrapPreset(id=str(uuid.uuid4()), owner=owner)
            db.add(row)
        _apply_preset(row, preset)
        db.flush()
        saved_id = row.id

    doc = open_pdf(req.file_id, req.password)
    name = store.get(req.file_id).name
    try:
        idx = _pages(req.pages, doc.page_count)
        payload: dict[str, Any] = {
            **preset.model_dump(),
            "pages": [i + 1 for i in idx],
            "generator": "AM PDF Editor",
            "assigned_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "note": "Trap parameters for the RIP; the document itself is not trapped.",
        }
        encoded = json.dumps(payload, separators=(",", ":"))
        typ, val = doc.xref_get_key(-1, "Info")
        if typ != "xref":
            doc.set_metadata({**doc.metadata, "producer": doc.metadata.get("producer") or "AM PDF Editor"})
            typ, val = doc.xref_get_key(-1, "Info")
        if typ != "xref":
            raise HTTPException(
                status_code=422, detail="The document has no Info dictionary and one could not be created"
            )
        info_xref = int(val.split()[0])
        doc.xref_set_key(info_xref, "FolioTrapPreset", "<" + encoded.encode("utf-8").hex() + ">")
        doc.set_xml_metadata(_merge_xmp(doc.get_xml_metadata() or "", _trap_xmp_description(payload)))
        for i in idx:
            # Per-page marker so imposition tools that split the file keep the assignment.
            doc.xref_set_key(doc[i].xref, "FolioTrapPreset", _pdf_text_string(preset.name))
        sf = save_doc(doc, with_suffix(name, "-trap"))
        n = doc.page_count
    finally:
        doc.close()
    data = {
        "preset": preset.model_dump(),
        "source": source,
        "saved_preset_id": saved_id,
        "pages": [i + 1 for i in idx],
        "written": [
            "Info /FolioTrapPreset (JSON)",
            f"XMP rdf:Description xmlns:folio={XMP_NS}",
            "page /FolioTrapPreset (name)",
        ],
        "note": "Actual trapping is performed by the RIP at output; this records the parameters it should use.",
    }
    return ToolResult(outputs=[file_out(sf, n)], data=data)


# ---- transparency flattener: presets, preview and apply --------------------------------------------


class FlattenSettings(_Finite):
    """Flattener settings (Acrobat's Flattener Preview panel); see app.flattener."""

    raster_dpi: int = Field(default=300, ge=36, le=1200, description="Raster / image regions (ppi)")
    line_art_dpi: int = Field(default=1200, ge=72, le=2400, description="Regions with line art and text (ppi)")
    gradient_dpi: int = Field(default=300, ge=36, le=1200, description="Regions with gradients and meshes (ppi)")
    convert_text_to_outlines: bool = Field(default=False, description="Text in flattened regions becomes artwork")
    clip_complex_regions: bool = Field(default=True, description="Separate regions per cluster (False: one box)")
    raster_colorspace: Literal["auto", "rgb", "cmyk"] = Field(
        default="auto", description="auto: the page blending space (group /CS, CMYK output intent or CMYK-only)")


def _builtin_flatten(preset: str) -> FlattenSettings:
    from ..flattener import FLATTENER_PRESETS

    return FlattenSettings(**FLATTENER_PRESETS[preset]["settings"])


def _flatten_owner(principal: Principal) -> str:
    """The user, or one local owner on a server without accounts (anonymous visitors by address)."""
    if principal.user is not None:
        return principal.user.id
    from ..config import settings as app_settings

    return "local" if not app_settings.accounts_enabled else principal.subject


def _flatten_preset_out(row: FlattenerPreset) -> dict[str, Any]:
    try:
        cfg = FlattenSettings(**json.loads(row.settings or "{}")).model_dump()
    except Exception:  # noqa: BLE001 - an old row with invalid values still lists
        cfg = FlattenSettings().model_dump()
    return {"id": row.id, "name": row.name, "builtin": False, "settings": cfg,
            "created_at": iso(row.created_at), "updated_at": iso(row.updated_at)}


def _resolve_flatten(db: Session, principal: Principal, preset: str | None,
                     overrides: FlattenSettings | None) -> tuple[FlattenSettings, str]:
    from ..flattener import FLATTENER_PRESETS

    pid = (preset or "high").strip()
    if pid in FLATTENER_PRESETS:
        base, label = _builtin_flatten(pid), FLATTENER_PRESETS[pid]["name"]
    else:
        row = db.get(FlattenerPreset, pid)
        if row is None or row.owner != _flatten_owner(principal):
            raise HTTPException(status_code=404, detail="Flattener preset not found")
        base, label = FlattenSettings(**json.loads(row.settings or "{}")), row.name
    if overrides is not None:
        base = base.model_copy(update=overrides.model_dump(exclude_unset=True))
    return base, label


@router.get("/flattener-presets")
def list_flattener_presets(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Built-in (low, medium, high) and the caller's saved flattener presets."""
    from ..flattener import FLATTENER_PRESETS

    builtin = [{"id": k, "name": v["name"], "description": v["description"], "builtin": True,
                "settings": _builtin_flatten(k).model_dump()} for k, v in FLATTENER_PRESETS.items()]
    owner = _flatten_owner(principal)
    rows = db.scalars(select(FlattenerPreset).where(FlattenerPreset.owner == owner).order_by(FlattenerPreset.name))
    return {"presets": builtin + [_flatten_preset_out(r) for r in rows], "default": "high"}


class FlattenerPresetSave(FlattenSettings):
    id: str | None = None
    name: str = Field(min_length=1, max_length=100)


@router.post("/flattener-presets", status_code=201)
def save_flattener_preset(body: FlattenerPresetSave, principal: Principal = Depends(get_principal),
                          db: Session = Depends(get_db)):
    """Create a preset, or update it when ``id`` (or an existing ``name``) is given."""
    from ..flattener import FLATTENER_PRESETS

    owner = _flatten_owner(principal)
    name = body.name.strip()
    reserved = {k.lower() for k in FLATTENER_PRESETS} | {v["name"].strip().lower() for v in FLATTENER_PRESETS.values()}
    if not name or name.lower() in reserved:
        raise HTTPException(status_code=422, detail="Choose a name that differs from the built-in presets")
    if body.id:
        row = db.get(FlattenerPreset, body.id)
        if row is None or row.owner != owner:
            raise HTTPException(status_code=404, detail="Flattener preset not found")
    else:
        row = db.scalar(select(FlattenerPreset).where(FlattenerPreset.owner == owner, FlattenerPreset.name == name))
    if row is None:
        count = len(list(db.scalars(select(FlattenerPreset.id).where(FlattenerPreset.owner == owner))))
        if count >= 100:
            raise HTTPException(status_code=400, detail="Too many flattener presets (limit 100); delete one first")
        row = FlattenerPreset(id=str(uuid.uuid4()), owner=owner)
        db.add(row)
    row.name = name
    fields = set(FlattenSettings.model_fields)
    row.settings = json.dumps(FlattenSettings(**body.model_dump(include=fields)).model_dump())
    db.flush()
    db.refresh(row)
    return _flatten_preset_out(row)


@router.delete("/flattener-presets/{preset_id}", status_code=204)
def delete_flattener_preset(preset_id: str, principal: Principal = Depends(get_principal),
                            db: Session = Depends(get_db)):
    row = db.get(FlattenerPreset, preset_id)
    if row is None or row.owner != _flatten_owner(principal):
        raise HTTPException(status_code=404, detail="Flattener preset not found")
    db.delete(row)
    return None


class FlattenerPreviewRequest(_Base):
    page: int = Field(default=1, ge=1)
    preset: str = "high"
    settings: FlattenSettings | None = Field(default=None, description="Overrides on top of the preset")
    highlight: Literal["transparent-objects", "affected-objects", "rasterized-regions", "text-outlined"] = (
        "transparent-objects")
    dpi: int = Field(default=96, ge=24, le=200)
    inline_png: bool = True


@router.post("/flattener-preview", response_model=ToolResult)
def flattener_preview(req: FlattenerPreviewRequest, principal: Principal = Depends(get_principal),
                      db: Session = Depends(get_db)):
    """Flattener Preview: the page with transparent objects, affected objects, rasterised regions or
    outlined text highlighted, plus the count of each."""
    from ..flattener import FlattenOptions, preview_page

    doc = open_pdf(req.file_id, req.password)
    try:
        _page(doc, req.page)
    finally:
        doc.close()
    cfg, label = _resolve_flatten(db, principal, req.preset, req.settings)
    sf = store.get(req.file_id)
    try:
        png, info = preview_page(sf.fs_path, req.password, req.page, FlattenOptions.from_dict(cfg.model_dump()),
                                 req.highlight, req.dpi)
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    out = store.save_bytes(png, f"{Path(sf.name).stem}-p{req.page}-flattener-{req.highlight}.png", "image/png")
    data: dict[str, Any] = {**info, "highlight": req.highlight, "preset": label, "settings": cfg.model_dump()}
    if req.inline_png:
        data["png"] = _png_data_url(png)
    warnings = []
    if not info["analysis_ok"]:
        warnings.append(f"Region detection failed ({info['note']}); flattening would rasterise the whole page.")
    return ToolResult(outputs=[file_out(out)], data=data, warnings=warnings)


class FlattenApplyRequest(_Base):
    preset: str = "high"
    settings: FlattenSettings | None = None
    pages: str = "all"


@router.post("/flattener-presets/apply", response_model=ToolResult)
def apply_flattener(req: FlattenApplyRequest, principal: Principal = Depends(get_principal),
                    db: Session = Depends(get_db)):
    """Flatten transparency on the chosen pages with a flattener preset ('Apply to pages')."""
    import tempfile

    from ..flattener import FlattenOptions, flatten_file

    doc = open_pdf(req.file_id, req.password)
    try:
        idx = _pages(req.pages, doc.page_count)
        n = doc.page_count
    finally:
        doc.close()
    cfg, label = _resolve_flatten(db, principal, req.preset, req.settings)
    beyond = [int(x) for x in re.findall(r"\d+", req.pages or "") if int(x) > n]
    sf = store.get(req.file_id)
    with tempfile.TemporaryDirectory(prefix="folio-flatten-") as td:
        dst = Path(td) / "flat.pdf"
        try:
            rep = flatten_file(sf.fs_path, req.password, dst, FlattenOptions.from_dict(cfg.model_dump()), pages=idx)
        except pikepdf.PasswordError as e:
            raise HTTPException(status_code=401, detail="PDF is password protected") from e
        out = store.save_bytes(dst.read_bytes(), with_suffix(sf.name, "-flattened"), "application/pdf")
    warnings = list(rep["warnings"])
    if beyond:
        warnings.append(f"The document has {n} page(s); page numbers beyond {n} in '{req.pages}' were ignored.")
    if not rep["flattened"]:
        warnings.append("No transparency was found on the chosen pages; the file is unchanged apart from clean-up.")
    data = {"preset": label, "settings": cfg.model_dump(), "pages": rep["pages"], "flattened": rep["flattened"]}
    return ToolResult(outputs=[file_out(out, n)], data=data, warnings=warnings)
