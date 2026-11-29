"""Scan enhancement and OCR text correction (Acrobat "Enhance scans" / "Correct recognized text").

Enhancement works on page *images*: every selected scanned page (or uploaded photo) is rendered
to pixels, cleaned up with OpenCV (perspective warp, orientation, deskew, auto-crop, descreen,
background flattening, despeckle, contrast, sharpen, punch-hole removal, binarisation) and written
back as a single image XObject on the *same* page object, so outlines, links, labels and page
references keep working. Pages with real vector content are left untouched unless ``force``.

Every geometric step is tracked as a 3x3 matrix in pixel space. The composed matrix is used to
move an existing invisible OCR text layer (render mode 3), annotations and links to where their
content ended up, so a deskewed page stays searchable.

Black & white output is encoded as CCITT Group 4 (``/CCITTFaxDecode``): the raw G4 strip that
Pillow/libtiff produces is embedded directly, which is typically 10-30x smaller than a grey JPEG.

OCR correction edits the invisible text layer: the old word is redacted with
``PDF_REDACT_IMAGE_NONE`` (the scan image is untouched) and the new text is inserted with
``render_mode=3`` over the same box, horizontally scaled to the original width.
"""

from __future__ import annotations

import base64
import io
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Literal

import cv2
import numpy as np
import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from PIL import Image, ImageOps, ImageSequence
from pydantic import BaseModel, Field, model_validator

from .. import entitlements, pdfutil, plans
from ..auth import get_principal
from ..config import settings
from ..jobs import ProgressFn, jobs
from ..pdfutil import file_out, save_doc, with_suffix
from ..pdfutil import open_pdf as _open_stored_pdf
from ..schemas import JobOut, ToolResult, parse_page_spec
from ..storage import store

router = APIRouter(prefix="/api/scan", tags=["scan"])


def open_pdf(file_id: str, password: str | None = None) -> pymupdf.Document:
    """``pdfutil.open_pdf`` that reports a corrupt or truncated PDF as 400 instead of a 500."""
    try:
        return _open_stored_pdf(file_id, password)
    except HTTPException:
        raise
    except (pymupdf.FileDataError, RuntimeError, ValueError) as e:
        name = store.get(file_id).name
        raise HTTPException(status_code=400, detail=f"{name} is damaged or not a readable PDF") from e

# ---- plan metadata (merged into app.plans by routers.register_all) --------------------------

TOOL_TIERS: dict[str, str] = {
    "enhance-scan": "pro",
    "enhance-scan-preview": "pro",
    "append-scan": "pro",
    "fix-ocr-text": "plus",
    "ocr-region": "pro",
    "ocr-quality": "plus",
}
TOOL_LABELS: dict[str, str] = {
    "enhance-scan": "Enhancing scans",
    "enhance-scan-preview": "Scan enhancement preview",
    "append-scan": "Appending enhanced scans",
    "fix-ocr-text": "Correcting recognised text",
    "ocr-region": "Re-recognising a region",
    "ocr-quality": "OCR quality report",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/scan/enhance"): "enhance-scan",
    ("POST", "/api/scan/preview"): "enhance-scan-preview",
    ("POST", "/api/scan/append"): "append-scan",
    ("POST", "/api/scan/ocr-words"): "fix-ocr-text",
    ("POST", "/api/scan/ocr-words/re-run"): "ocr-region",
    ("POST", "/api/scan/ocr-quality"): "ocr-quality",
}
MULTI_INPUT_TOOLS: set[str] = {"enhance-scan", "append-scan"}
NON_TASK_TOOLS: set[str] = {"enhance-scan-preview", "ocr-quality"}
FEATURES: dict[str, list[str]] = {
    "plus": ["Correct recognised (OCR) text and get a per-page OCR quality report"],
    "pro": ["Enhance scans: perspective, deskew, auto-crop, despeckle, background removal and 1-bit G4 output"],
}

MAX_PIXELS = 64_000_000  # per page; larger renders are scaled down
MAX_SKEW = 15.0
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".gif", ".pnm", ".pgm", ".ppm"}

_REDACT_IMAGE_NONE = getattr(pymupdf, "PDF_REDACT_IMAGE_NONE", 0)
_REDACT_LINE_ART_NONE = getattr(pymupdf, "PDF_REDACT_LINE_ART_NONE", 0)
_REDACT_TEXT_REMOVE = getattr(pymupdf, "PDF_REDACT_TEXT_REMOVE", 0)


def _gate(tool: str):
    """Dependency enforcing ``tool``'s plan tier on a read-only GET route.

    ``entitlements.enforce_tool`` maps exact paths (and POSTs) to tools, so GETs with path
    parameters are never gated by it; these routes return the same content as gated POSTs.
    Reads do not count against the daily task cap.
    """

    def dep(request: Request) -> None:
        if not settings.billing_enabled:
            return
        required = plans.tool_tier(tool)
        if not plans.tier_at_least(get_principal(request).tier, required):
            raise entitlements.upgrade_required(required, tool)

    return dep


# ---- request models -------------------------------------------------------------------------


class ScanOps(BaseModel):
    """Enhancement operations, applied in a fixed, sensible order."""

    auto_rotate: bool = False
    deskew: bool = True
    auto_crop: bool = False
    crop_margin_mm: float = Field(5.0, ge=0, le=50)
    perspective: Literal["auto", "none"] = "none"
    despeckle: int = Field(1, ge=0, le=3)
    descreen: bool = False
    background: Literal["none", "whiten", "adaptive"] = "none"
    contrast: Literal["none", "auto", "strong"] = "auto"
    output_mode: Literal["color", "gray", "bw"] = "gray"
    dpi: int | None = Field(None, ge=72, le=600)
    sharpen: int = Field(0, ge=0, le=2)
    remove_punch_holes: bool = False
    quality: int = Field(80, ge=30, le=95)  # JPEG quality for colour/grey output


_OP_KEYS = set(ScanOps.model_fields)


def _merge_flat(values: Any, key: str) -> Any:
    """Move flat operation keys (as the generic tool form posts them) into ``values[key]``."""
    if not isinstance(values, dict):
        return values
    values = dict(values)
    nested = dict(values.get(key) or {})
    for k in list(values):
        if k in _OP_KEYS:
            v = values.pop(k)
            if v is not None and v != "":
                nested.setdefault(k, v)
    values[key] = nested
    return values


class _OpsCarrier(BaseModel):
    """Accepts ``operations: {...}`` and also the same keys flat (as the generic tool form posts them)."""

    operations: ScanOps = Field(default_factory=ScanOps)

    @model_validator(mode="before")
    @classmethod
    def _flat_ops(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        return _merge_flat(values, "operations")


class EnhanceRequest(_OpsCarrier):
    file_id: str | None = None
    file_ids: list[str] | None = None
    password: str | None = None
    pages: str | None = "all"
    keep_text_layer: bool = True
    force: bool = False
    combine: bool = True

    def ids(self) -> list[str]:
        ids = list(self.file_ids or [])
        if self.file_id and self.file_id not in ids:
            ids.insert(0, self.file_id)
        if not ids:
            raise HTTPException(status_code=400, detail="Provide file_id or file_ids")
        return ids


class PreviewRequest(_OpsCarrier):
    file_id: str
    password: str | None = None
    page: int = Field(1, ge=1)
    preview_dpi: int = Field(100, ge=36, le=200)
    force: bool = False


class AppendRequest(BaseModel):
    file_id: str
    password: str | None = None
    # The scans to add. ``file_ids`` is the preferred spelling (the shared per-request file-count
    # check sees it); ``scan_file_ids`` / ``scan_file_id`` are accepted too.
    file_ids: list[str] | None = None
    scan_file_id: str | None = None
    scan_file_ids: list[str] | None = None
    position: str = "end"  # 'end' | 'start' | 'after page N' | 'after'
    after_page: int | None = Field(None, ge=0)
    enhance: ScanOps = Field(default_factory=ScanOps)
    enhance_scans: bool = True  # off: insert the scans as they are
    keep_text_layer: bool = True

    @model_validator(mode="before")
    @classmethod
    def _flat_ops(cls, values: Any) -> Any:
        return _merge_flat(values, "enhance")

    def scan_ids(self) -> list[str]:
        ids: list[str] = []
        for fid in [*(self.file_ids or []), *(self.scan_file_ids or []), self.scan_file_id]:
            if fid and fid not in ids:
                ids.append(fid)
        if not ids:
            raise HTTPException(status_code=400, detail="Provide scan_file_ids (the scans to append)")
        return ids


class WordRef(BaseModel):
    """Identifies one OCR word: by ``index`` (from GET ocr-words), ``bbox`` (page points) or ``text``."""

    page: int = Field(ge=1)
    index: int | None = Field(None, ge=0)
    bbox: list[float] | None = None
    text: str | None = None


class WordEdit(WordRef):
    new_text: str


class OcrEditRequest(BaseModel):
    file_id: str
    password: str | None = None
    edits: list[WordEdit] = Field(default_factory=list)
    delete: list[WordRef] = Field(default_factory=list)
    corrections: str | None = None  # "wrong => right" per line, applied to every matching OCR word
    pages: str | None = "all"  # scope for ``corrections``
    match_case: bool = True


class RerunRequest(BaseModel):
    file_id: str
    password: str | None = None
    page: int = Field(1, ge=1)
    rect: list[float] | None = None  # page points (unrotated); None = whole page
    # True: ``rect`` is in points of the page as displayed (after /Rotate), as a UI draws it
    visible_rect: bool = False
    lang: str = settings.ocr_languages or "eng"
    dpi: int = Field(300, ge=100, le=600)


class QualityRequest(BaseModel):
    file_id: str
    password: str | None = None
    pages: str | None = "all"
    language: str = "en"


# ---- image helpers --------------------------------------------------------------------------


def _odd(n: float, minimum: int = 3) -> int:
    n = max(minimum, int(round(n)))
    return n if n % 2 else n + 1


def _gray(img: np.ndarray) -> np.ndarray:
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)


def _downscale(img: np.ndarray, max_side: int) -> tuple[np.ndarray, float]:
    h, w = img.shape[:2]
    f = min(1.0, max_side / max(h, w))
    if f >= 1.0:
        return img, 1.0
    return cv2.resize(img, (max(1, int(w * f)), max(1, int(h * f))), interpolation=cv2.INTER_AREA), f


def _paper_color(img: np.ndarray) -> tuple[int, ...]:
    """Estimate the paper colour as a high percentile of the image (per channel)."""
    sample = img[::4, ::4]
    if sample.ndim == 2:
        return (int(np.percentile(sample, 92)),)
    return tuple(int(np.percentile(sample[..., c], 92)) for c in range(sample.shape[2]))


def _border(img: np.ndarray) -> tuple[int, ...] | int:
    pc = _paper_color(img)
    return pc[0] if img.ndim == 2 else tuple(pc)


def _ink_mask(gray: np.ndarray) -> np.ndarray:
    """Binary ink mask (255 = ink) from Otsu on a lightly blurred copy."""
    g = cv2.GaussianBlur(gray, (3, 3), 0)
    thr, m = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    paper = float(np.percentile(g[::2, ::2], 90))
    if paper - thr < 25:  # nearly blank page: Otsu splits paper noise, keep only clearly dark pixels
        _, m = cv2.threshold(g, max(0, paper - 60), 255, cv2.THRESH_BINARY_INV)
    return m


def _text_components(mask: np.ndarray) -> np.ndarray:
    """Drop blobs that are not text-like (scanner borders, photos, very tall shapes)."""
    h, w = mask.shape
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n <= 1:
        return mask
    keep = np.zeros(n, dtype=bool)
    bw, bh, area = stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT], stats[:, cv2.CC_STAT_AREA]
    keep[1:] = (bh[1:] < 0.08 * h) & (area[1:] < 0.01 * h * w) & (area[1:] >= 2) & (bw[1:] < 0.9 * w)
    return np.where(keep[labels], 255, 0).astype(np.uint8)


def _profile_score(mask: np.ndarray, angle: float) -> float:
    h, w = mask.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    r = cv2.warpAffine(mask, m, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
    prof = r.sum(axis=1, dtype=np.float64)
    total = prof.sum()
    return float((prof**2).sum() / (total * total)) if total else 0.0


def estimate_skew(img: np.ndarray, limit: float = MAX_SKEW) -> float:
    """Correction angle in degrees (OpenCV convention: positive = counter-clockwise) that levels text.

    Text lines are found with a projection profile: the binarised text mask is rotated over
    candidate angles and the angle whose horizontal profile is the sharpest (sum of squared row
    sums) wins. A coarse 0.5 deg sweep over +-limit is refined in 0.05 deg steps.
    Returns 0 when the page has too little text to decide.
    """
    small, _ = _downscale(_gray(img), 1400)
    mask = _text_components(_ink_mask(small))
    if cv2.countNonZero(mask) < 0.0008 * mask.size:
        return 0.0
    coarse = np.arange(-limit, limit + 1e-6, 0.5)
    scores = np.array([_profile_score(mask, a) for a in coarse])
    if scores.max() < 1.02 * float(np.median(scores)):
        return 0.0
    best = float(coarse[int(scores.argmax())])
    fine = np.arange(best - 0.5, best + 0.5 + 1e-6, 0.05)
    fs = [_profile_score(mask, a) for a in fine]
    angle = float(fine[int(np.argmax(fs))])
    return round(max(-limit, min(limit, angle)), 2)


def measure_skew(img: np.ndarray) -> float:
    """Absolute residual skew of a page image in degrees (for verification)."""
    return abs(estimate_skew(img))


def _line_bands(prof: np.ndarray) -> list[tuple[int, int]]:
    thr = 0.08 * prof.max() if prof.size and prof.max() > 0 else 1
    on = prof > thr
    bands, start = [], None
    for i, v in enumerate(on):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start >= 4:
                bands.append((start, i))
            start = None
    if start is not None and len(on) - start >= 4:
        bands.append((start, len(on)))
    return bands


def _upright_votes(mask: np.ndarray) -> float:
    """Ascender vs descender ink balance; > 0 means upright Latin text, < 0 upside down."""
    prof = mask.sum(axis=1, dtype=np.float64)
    above = below = 0.0
    for a, b in _line_bands(prof):
        band = prof[a:b]
        core = np.nonzero(band >= 0.5 * band.max())[0]
        if core.size == 0:
            continue
        top, bot = int(core[0]), int(core[-1])
        above += float(band[:top].sum())
        below += float(band[bot + 1 :].sum())
    total = above + below
    return (above - below) / total if total else 0.0


def _lineness(mask: np.ndarray) -> float:
    """How strongly ink forms horizontal lines (higher = horizontal text)."""
    prof = mask.sum(axis=1, dtype=np.float64)
    if prof.sum() == 0:
        return 0.0
    return float(prof.std() / (prof.mean() + 1e-9))


def _tesseract_osd(img: np.ndarray) -> int | None:
    """Rotation (degrees clockwise to apply) from Tesseract OSD, or None when unavailable."""
    tess = pdfutil.find_binary(settings.tesseract_bin, "tesseract")
    if not tess:
        return None
    try:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = tess
        small, _ = _downscale(_gray(img), 2000)
        osd = pytesseract.image_to_osd(Image.fromarray(small), config="--psm 0")
        m = re.search(r"Rotate:\s*(\d+)", osd)
        return int(m.group(1)) % 360 if m else None
    except Exception:  # noqa: BLE001 - OSD data missing, too little text...
        return None


def detect_orientation(img: np.ndarray) -> int:
    """Clockwise rotation (0/90/180/270) that makes the page upright.

    Uses Tesseract OSD when installed. Otherwise: text lines are horizontal when the row
    projection profile is much spikier than the column profile; up vs down is decided by
    ascenders (b, d, h, k, l, t and capitals) outnumbering descenders (g, j, p, q, y).
    """
    osd = _tesseract_osd(img)
    if osd is not None:
        return osd
    small, _ = _downscale(_gray(img), 1200)
    mask = _text_components(_ink_mask(small))
    if cv2.countNonZero(mask) < 0.001 * mask.size:
        return 0
    horiz, vert = _lineness(mask), _lineness(mask.T)
    if vert > 1.25 * horiz:
        cw = cv2.rotate(mask, cv2.ROTATE_90_CLOCKWISE)
        return 90 if _upright_votes(cw) >= 0 else 270
    return 180 if _upright_votes(mask) < -0.12 else 0


def _rotate_quarter(img: np.ndarray, cw: int) -> tuple[np.ndarray, np.ndarray]:
    """Rotate by a multiple of 90 deg clockwise; returns image and the 3x3 pixel matrix."""
    h, w = img.shape[:2]
    cw %= 360
    if cw == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE), np.array([[0, -1, h], [1, 0, 0], [0, 0, 1]], float)
    if cw == 180:
        return cv2.rotate(img, cv2.ROTATE_180), np.array([[-1, 0, w], [0, -1, h], [0, 0, 1]], float)
    if cw == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE), np.array([[0, 1, 0], [-1, 0, w], [0, 0, 1]], float)
    return img, np.eye(3)


def _rotate_small(img: np.ndarray, angle: float) -> tuple[np.ndarray, np.ndarray]:
    """Rotate about the centre keeping the canvas (page) size; corners are filled with paper colour."""
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    out = cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                         borderValue=_border(img))
    return out, np.vstack([m, [0, 0, 1]])


def _order_quad(pts: np.ndarray) -> np.ndarray:
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], dtype=np.float32)


def find_page_quad(img: np.ndarray) -> np.ndarray | None:
    """Corners (tl, tr, br, bl) of the largest quadrilateral page outline in a photo, or None.

    The page is usually the largest bright region; it is segmented with Otsu (and Canny edges
    as a fallback), the outer contour is simplified with approxPolyDP and accepted when it has
    four convex corners covering at least 20% of the frame.
    """
    small, f = _downscale(_gray(img), 900)
    h, w = small.shape
    blur = cv2.GaussianBlur(small, (5, 5), 0)
    _, th = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    edges = cv2.dilate(cv2.Canny(blur, 40, 140), np.ones((3, 3), np.uint8), iterations=2)
    for src in (th, edges):
        contours, _ = cv2.findContours(src, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
            area = cv2.contourArea(c)
            if area < 0.2 * w * h:
                break
            hull = cv2.convexHull(c)
            peri = cv2.arcLength(hull, True)
            for eps in (0.02, 0.03, 0.04, 0.06):
                approx = cv2.approxPolyDP(hull, eps * peri, True)
                if len(approx) == 4 and cv2.isContourConvex(approx):
                    quad = _order_quad(approx) / f
                    # The whole frame (already a flat scan) needs no warp.
                    full = np.array([[0, 0], [img.shape[1], 0], [img.shape[1], img.shape[0]], [0, img.shape[0]]])
                    if np.abs(quad - full).max() < 0.015 * max(img.shape[:2]):
                        return None
                    return quad
    return None


def _warp_quad(img: np.ndarray, quad: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    tl, tr, br, bl = quad
    width = int(round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))))
    height = int(round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))))
    dst = np.array([[0, 0], [width, 0], [width, height], [0, height]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    out = cv2.warpPerspective(img, m, (width, height), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return out, m.astype(float)


def find_content_box(img: np.ndarray, dpi: float, margin_mm: float = 5.0) -> tuple[int, int, int, int] | None:
    """Crop box (x0, y0, x1, y1) that drops dark scanner borders and empty margins.

    1. Rows/columns at the edges that are mostly dark (scanner lid, shadows) are trimmed.
    2. Inside, ink is found by thresholding against the paper colour; specks smaller than
       about 0.1 mm^2 and thin streaks hugging the border are ignored.
    3. The ink bounding box is grown by ``margin_mm`` and clipped to the trimmed area.
    Returns None when nothing would change.
    """
    gray = _gray(img)
    small, f = _downscale(gray, 1500)
    h, w = small.shape
    rows, cols = small.mean(axis=1), small.mean(axis=0)
    dark = 100.0

    def trim(profile: np.ndarray) -> tuple[int, int]:
        a, b = 0, len(profile)
        while a < b and profile[a] < dark:
            a += 1
        while b > a and profile[b - 1] < dark:
            b -= 1
        return a, b

    y0, y1 = trim(rows)
    x0, x1 = trim(cols)
    if y1 - y0 < 0.2 * h or x1 - x0 < 0.2 * w:
        return None
    inner = small[y0:y1, x0:x1]
    paper = float(np.percentile(inner[::2, ::2], 90))
    ink = (inner < paper - 45).astype(np.uint8) * 255
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    sdpi = dpi * f
    min_area = max(2, int((sdpi / 25.4) ** 2 * 0.1))
    ih, iw = ink.shape
    boxes = []
    for i in range(1, n):
        bx, by, bw_, bh_, area = stats[i]
        if area < min_area:
            continue
        touches = bx <= 1 or by <= 1 or bx + bw_ >= iw - 1 or by + bh_ >= ih - 1
        if touches and (min(bw_, bh_) <= max(3, 0.02 * min(iw, ih)) or area > 0.5 * iw * ih):
            continue  # border streak or edge shadow
        boxes.append((bx, by, bx + bw_, by + bh_))
    if boxes:
        bx0 = min(b[0] for b in boxes)
        by0 = min(b[1] for b in boxes)
        bx1 = max(b[2] for b in boxes)
        by1 = max(b[3] for b in boxes)
        m = margin_mm / 25.4 * sdpi
        cx0, cy0 = max(0, x0 + bx0 - m), max(0, y0 + by0 - m)
        cx1, cy1 = min(x0 + iw, x0 + bx1 + m), min(y0 + ih, y0 + by1 + m)
    else:
        cx0, cy0, cx1, cy1 = x0, y0, x1, y1
    box = (int(cx0 / f), int(cy0 / f), int(math.ceil(cx1 / f)), int(math.ceil(cy1 / f)))
    H, W = gray.shape
    box = (max(0, box[0]), max(0, box[1]), min(W, box[2]), min(H, box[3]))
    if box[2] - box[0] < 16 or box[3] - box[1] < 16:
        return None
    if box[0] <= 0.005 * W and box[1] <= 0.005 * H and box[2] >= 0.995 * W and box[3] >= 0.995 * H:
        return None
    return box


def _remove_specks(img: np.ndarray, max_area: int) -> tuple[np.ndarray, int]:
    """Paint isolated dark specks (connected components <= max_area px) with the paper colour."""
    gray = _gray(img)
    paper = float(np.percentile(gray[::4, ::4], 90))
    ink = (gray < paper - 50).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    if n <= 1:
        return img, 0
    small = np.zeros(n, dtype=bool)
    small[1:] = stats[1:, cv2.CC_STAT_AREA] <= max_area
    count = int(small.sum())
    if not count:
        return img, 0
    sel = small[labels]
    out = img.copy()
    out[sel] = _paper_color(img) if img.ndim == 3 else int(paper)
    return out, count


def despeckle(img: np.ndarray, level: int, dpi: float) -> np.ndarray:
    """Level 1: 3x3 median. 2/3: plus removal of isolated specks up to ~0.05/0.15 mm^2."""
    if level <= 0:
        return img
    out = cv2.medianBlur(img, 3)
    if level >= 2:
        s = (dpi / 300.0) ** 2
        out, _ = _remove_specks(out, max(2, int((6 if level == 2 else 18) * s)))
    return out


def descreen(img: np.ndarray, dpi: float) -> np.ndarray:
    """Kill halftone moire: Gaussian low-pass at the screen frequency, then unsharp mask the edges back."""
    sigma = max(0.8, 1.2 * dpi / 300.0)
    blur = cv2.GaussianBlur(img, (0, 0), sigma)
    soft = cv2.GaussianBlur(blur, (0, 0), sigma * 2)
    return cv2.addWeighted(blur, 1.6, soft, -0.6, 0)


def _illumination(gray: np.ndarray, dpi: float) -> np.ndarray:
    """Estimate the paper illumination by removing ink (dilation) and blurring heavily."""
    small, f = _downscale(gray, 800)
    k = _odd(max(3, dpi * f / 25.4 * 1.5))  # ~1.5 mm: wider than strokes
    bg = cv2.dilate(small, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    bg = cv2.medianBlur(bg, _odd(k * 3))
    bg = cv2.GaussianBlur(bg, (0, 0), k)
    return cv2.resize(bg, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_LINEAR)


def remove_background(img: np.ndarray, mode: str, dpi: float) -> np.ndarray:
    """'whiten': scale so the paper colour becomes white. 'adaptive': divide by the local illumination.

    Both then push near-white tones to pure white so stains and shading vanish.
    """
    if mode == "none":
        return img
    lut_hi = np.clip((np.arange(256) - 0) * 255.0 / 235.0, 0, 255).astype(np.uint8)
    if mode == "whiten":
        pc = np.array(_paper_color(img), dtype=np.float32)
        pc = np.maximum(pc, 64)
        out = np.clip(img.astype(np.float32) * (255.0 / pc), 0, 255).astype(np.uint8)
        return cv2.LUT(out, lut_hi)
    bg = _illumination(_gray(img), dpi).astype(np.float32)
    bg = np.maximum(bg, 16)
    if img.ndim == 3:
        bg = bg[..., None]
    out = np.clip(img.astype(np.float32) * (255.0 / bg), 0, 255).astype(np.uint8)
    return cv2.LUT(out, lut_hi)


def adjust_contrast(img: np.ndarray, mode: str) -> np.ndarray:
    """'auto': 0.5/99.5 percentile stretch. 'strong': CLAHE on lightness, then the stretch."""
    if mode == "none":
        return img
    out = img
    if mode == "strong":
        clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
        if out.ndim == 2:
            out = clahe.apply(out)
        else:
            lab = cv2.cvtColor(out, cv2.COLOR_RGB2LAB)
            lab[..., 0] = clahe.apply(lab[..., 0])
            out = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
    g = _gray(out)[::2, ::2]
    lo, hi = np.percentile(g, 0.5), np.percentile(g, 99.5)
    if hi - lo < 10:
        return out
    lut = np.clip((np.arange(256) - lo) * 255.0 / (hi - lo), 0, 255).astype(np.uint8)
    return cv2.LUT(out, lut)


def sharpen(img: np.ndarray, level: int, dpi: float) -> np.ndarray:
    if level <= 0:
        return img
    sigma = max(0.7, dpi / 300.0)
    amount = 0.6 if level == 1 else 1.2
    blur = cv2.GaussianBlur(img, (0, 0), sigma)
    return cv2.addWeighted(img, 1 + amount, blur, -amount, 0)


def remove_punch_holes(img: np.ndarray, dpi: float) -> tuple[np.ndarray, int]:
    """Fill dark, round blobs 4-10 mm across that sit near a page edge with the local paper colour."""
    gray = _gray(img)
    h, w = gray.shape
    dark = (gray < min(110, float(np.percentile(gray[::4, ::4], 90)) * 0.55)).astype(np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labels, stats, cents = cv2.connectedComponentsWithStats(dark, connectivity=8)
    dmin, dmax = 4 / 25.4 * dpi, 10 / 25.4 * dpi
    out = img.copy()
    count = 0
    for i in range(1, n):
        x, y, bw_, bh_, area = stats[i]
        if not (dmin <= bw_ <= dmax and dmin <= bh_ <= dmax and 0.75 <= bw_ / bh_ <= 1.33):
            continue
        if area / (math.pi / 4 * bw_ * bh_) < 0.75:
            continue
        cx, cy = cents[i]
        if not (cx < 0.15 * w or cx > 0.85 * w or cy < 0.15 * h or cy > 0.85 * h):
            continue
        pad = int(max(bw_, bh_) * 0.4) + 2
        x0, y0, x1, y1 = max(0, x - pad), max(0, y - pad), min(w, x + bw_ + pad), min(h, y + bh_ + pad)
        blob = (labels[y0:y1, x0:x1] == i).astype(np.uint8)
        blob = cv2.dilate(blob, np.ones((5, 5), np.uint8)).astype(bool)
        ring = ~blob
        region = out[y0:y1, x0:x1]
        if ring.sum() == 0:
            continue
        fill = np.median(region[ring], axis=0)
        region[blob] = fill.astype(np.uint8)
        count += 1
    return out, count


def binarize(gray: np.ndarray, dpi: float) -> np.ndarray:
    """Adaptive (local Gaussian) threshold OR clearly-dark-globally; returns uint8 0/255."""
    block = _odd(max(15, 31 * dpi / 300.0))
    local = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 15)
    otsu, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    solid = gray < otsu * 0.6
    out = local.copy()
    out[solid] = 0
    return out


# ---- the pipeline ---------------------------------------------------------------------------


@dataclass
class Processed:
    img: np.ndarray  # uint8, RGB / L, or L with 0/255 for bw
    mode: str  # color | gray | bw
    matrix: np.ndarray  # 3x3: source pixels -> output pixels
    info: dict[str, Any] = field(default_factory=dict)


def process_image(img: np.ndarray, dpi: float, ops: ScanOps) -> Processed:
    """Run the enhancement pipeline on one page image rendered at ``dpi``."""
    mat = np.eye(3)
    info: dict[str, Any] = {"angle": 0.0, "rotation": 0, "cropped": False, "perspective": False, "ops": []}
    done: list[str] = info["ops"]
    if ops.output_mode != "color":
        img = _gray(img)
    if ops.perspective == "auto":
        quad = find_page_quad(img)
        if quad is not None:
            img, m = _warp_quad(img, quad)
            mat = m @ mat
            info["perspective"] = True
            done.append("perspective")
    if ops.auto_rotate:
        rot = detect_orientation(img)
        if rot:
            img, m = _rotate_quarter(img, rot)
            mat = m @ mat
            info["rotation"] = rot
            done.append(f"rotate {rot}")
    if ops.deskew:
        angle = estimate_skew(img)
        if abs(angle) >= 0.05:
            img, m = _rotate_small(img, angle)
            mat = m @ mat
            info["angle"] = angle
            done.append("deskew")
    if ops.auto_crop:
        box = find_content_box(img, dpi, ops.crop_margin_mm)
        if box:
            x0, y0, x1, y1 = box
            img = np.ascontiguousarray(img[y0:y1, x0:x1])
            mat = np.array([[1, 0, -x0], [0, 1, -y0], [0, 0, 1]], float) @ mat
            info["cropped"] = True
            info["crop_box_px"] = [x0, y0, x1, y1]
            done.append("crop")
    if ops.remove_punch_holes:
        img, n = remove_punch_holes(img, dpi)
        if n:
            info["punch_holes"] = n
            done.append("punch holes")
    if ops.descreen:
        img = descreen(img, dpi)
        done.append("descreen")
    if ops.background != "none":
        img = remove_background(img, ops.background, dpi)
        done.append(f"background {ops.background}")
    if ops.despeckle:
        img = despeckle(img, ops.despeckle, dpi)
        done.append(f"despeckle {ops.despeckle}")
    if ops.contrast != "none":
        img = adjust_contrast(img, ops.contrast)
        done.append(f"contrast {ops.contrast}")
    if ops.sharpen:
        img = sharpen(img, ops.sharpen, dpi)
        done.append(f"sharpen {ops.sharpen}")
    if ops.output_mode == "bw":
        img = binarize(_gray(img), dpi)
        if ops.despeckle:  # thresholding leaves salt noise of its own
            img, _ = _remove_specks(img, max(1, int((2 + 4 * ops.despeckle) * (dpi / 300.0) ** 2)))
        done.append("bw")
    return Processed(img=img, mode=ops.output_mode, matrix=mat, info=info)


# ---- encoding and page writing --------------------------------------------------------------


@dataclass
class Encoded:
    data: bytes
    width: int
    height: int
    filter: str | None  # "/DCTDecode", "/CCITTFaxDecode" or None (flate)
    colorspace: str
    bpc: int
    decode_parms: str | None = None


def encode_image(p: Processed, quality: int = 80) -> Encoded:
    """Encode for direct embedding: JPEG for colour/grey, CCITT G4 (or packed flate) for 1-bit."""
    h, w = p.img.shape[:2]
    if p.mode == "bw":
        bits = p.img > 127
        buf = io.BytesIO()
        try:
            Image.fromarray(bits).save(buf, "TIFF", compression="group4", strip_size=2**31 - 1)
            tif = Image.open(io.BytesIO(buf.getvalue()))
            offsets, counts = tif.tag_v2.get(273), tif.tag_v2.get(279)
            if offsets and counts and len(offsets) == 1:
                raw = buf.getvalue()[offsets[0] : offsets[0] + counts[0]]
                black_is_1 = "false" if tif.tag_v2.get(262, 1) == 0 else "true"
                parms = f"<</K -1/Columns {w}/Rows {h}/BlackIs1 {black_is_1}>>"
                return Encoded(raw, w, h, "/CCITTFaxDecode", "/DeviceGray", 1, parms)
        except Exception:  # noqa: BLE001 - libtiff without G4: fall back to packed bits
            pass
        packed = np.packbits(bits, axis=1).tobytes()  # 1 = white in DeviceGray
        return Encoded(packed, w, h, None, "/DeviceGray", 1)
    pil = Image.fromarray(p.img, "L" if p.img.ndim == 2 else "RGB")
    buf = io.BytesIO()
    pil.save(buf, "JPEG", quality=quality, optimize=True)
    return Encoded(buf.getvalue(), w, h, "/DCTDecode", "/DeviceGray" if p.img.ndim == 2 else "/DeviceRGB", 8)


def _image_xref(doc: pymupdf.Document, enc: Encoded) -> int:
    xref = doc.get_new_xref()
    doc.update_object(
        xref,
        f"<</Type/XObject/Subtype/Image/Width {enc.width}/Height {enc.height}"
        f"/ColorSpace{enc.colorspace}/BitsPerComponent {enc.bpc}>>",
    )
    doc.update_stream(xref, enc.data, compress=enc.filter is None)
    if enc.filter:
        doc.xref_set_key(xref, "Filter", enc.filter)
        doc.xref_set_key(xref, "DecodeParms", enc.decode_parms or "null")
    return xref


def _fmt(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".")


def write_scan_page(doc: pymupdf.Document, page: pymupdf.Page, enc: Encoded, w_pt: float, h_pt: float) -> pymupdf.Page:
    """Make ``page`` show only ``enc`` at w_pt x h_pt (rotation 0). The page object itself is kept."""
    img = _image_xref(doc, enc)
    cont = doc.get_new_xref()
    doc.update_object(cont, "<<>>")
    doc.update_stream(cont, f"q {_fmt(w_pt)} 0 0 {_fmt(h_pt)} 0 0 cm /FolioScan Do Q\n".encode(), compress=True)
    x = page.xref
    doc.xref_set_key(x, "Rotate", "0")
    for key in ("CropBox", "TrimBox", "BleedBox", "ArtBox", "UserUnit"):
        doc.xref_set_key(x, key, "null")
    doc.xref_set_key(x, "MediaBox", f"[0 0 {_fmt(w_pt)} {_fmt(h_pt)}]")
    doc.xref_set_key(x, "Resources", f"<</XObject<</FolioScan {img} 0 R>>>>")
    doc.xref_set_key(x, "Contents", f"{cont} 0 R")
    try:
        return doc.reload_page(page)
    except AssertionError:  # another Python reference pins the old page object
        return doc.load_page(page.number)


_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _nums(v: str) -> list[float]:
    return [float(x) for x in _NUM.findall(v)]


def _pdf_array(vals: list[float]) -> str:
    return "[" + " ".join(_fmt(v) for v in vals) + "]"


def _map_pairs(vals: list[float], fn) -> list[float]:
    out: list[float] = []
    for i in range(0, len(vals) - 1, 2):
        out.extend(fn(vals[i], vals[i + 1]))
    return out


def move_annotations(doc: pymupdf.Document, page_xref: int, fn) -> int:
    """Apply a point mapping (old PDF space -> new PDF space) to every annotation of a page.

    Works on the raw dictionaries so it covers links, widgets, markup and drawn annotations
    alike: /Rect (re-boxed from its mapped corners), /QuadPoints, /Vertices, /InkList, /L and
    /CL. Appearance streams follow automatically because they are fitted to /Rect.
    """
    kind, val = doc.xref_get_key(page_xref, "Annots")
    if kind == "xref":
        val = doc.xref_object(int(val.split()[0]), compressed=True)
    elif kind != "array":
        return 0
    moved = 0
    for ref in re.findall(r"(\d+)\s+0\s+R", val):
        xref = int(ref)
        k, rect = doc.xref_get_key(xref, "Rect")
        if k != "array":
            continue
        r = _nums(rect)
        if len(r) != 4:
            continue
        corners = _map_pairs([r[0], r[1], r[2], r[1], r[2], r[3], r[0], r[3]], fn)
        xs, ys = corners[0::2], corners[1::2]
        doc.xref_set_key(xref, "Rect", _pdf_array([min(xs), min(ys), max(xs), max(ys)]))
        for key in ("QuadPoints", "Vertices", "L", "CL"):
            k, v = doc.xref_get_key(xref, key)
            if k == "array":
                doc.xref_set_key(xref, key, _pdf_array(_map_pairs(_nums(v), fn)))
        k, v = doc.xref_get_key(xref, "InkList")
        if k == "array":
            strokes = re.findall(r"\[([^\[\]]*)\]", v)
            doc.xref_set_key(xref, "InkList", "[" + " ".join(_pdf_array(_map_pairs(_nums(st), fn))
                                                             for st in strokes) + "]")
        moved += 1
    return moved


def _font_for(text: str) -> str:
    try:
        text.encode("cp1252")
        return "helv"
    except UnicodeEncodeError:
        return "china-s"


def _text_len(text: str, fontname: str, size: float) -> float:
    try:
        return pymupdf.get_text_length(text, fontname=fontname, fontsize=size)
    except Exception:  # noqa: BLE001
        return len(text) * size * 0.55


@dataclass
class Run:
    """A run of invisible text to (re)insert: baseline origin, direction, size and target width."""

    text: str
    origin: tuple[float, float]
    direction: tuple[float, float]  # unit vector along the baseline (PyMuPDF y-down)
    size: float
    width: float


def insert_invisible(page: pymupdf.Page, runs: list[Run]) -> int:
    """Insert runs as render-mode-3 text, each stretched to its width along its baseline direction."""
    if not runs:
        return 0
    shape = page.new_shape()
    n = 0
    for r in runs:
        text = r.text.strip("\n")
        if not text.strip() or r.size <= 0.5 or r.width <= 0.5:
            continue
        font = _font_for(text)
        natural = _text_len(text, font, r.size)
        sx = r.width / natural if natural > 0 else 1.0
        sx = max(0.05, min(sx, 20.0))
        ang = math.degrees(math.atan2(r.direction[1], r.direction[0]))
        # morph matrices act in PDF (y-up) space, so a y-down angle is negated
        m = pymupdf.Matrix(sx, 0, 0, 1, 0, 0) * pymupdf.Matrix(-ang)
        origin = pymupdf.Point(*r.origin)
        try:
            shape.insert_text(origin, text, fontsize=r.size, fontname=font, render_mode=3, morph=(origin, m))
            n += 1
        except Exception:  # noqa: BLE001 - glyph not encodable in the fallback font
            continue
    shape.commit()
    return n


class _Mapper:
    """Maps unrotated page points of the source page to points of the rewritten page."""

    def __init__(self, rotmat: pymupdf.Matrix, sx: float, sy: float, mat: np.ndarray, kx: float, ky: float):
        self.rot = rotmat
        self.sx, self.sy = sx, sy
        self.mat = mat
        self.kx, self.ky = kx, ky

    def point(self, x: float, y: float) -> tuple[float, float]:
        p = pymupdf.Point(x, y) * self.rot
        v = self.mat @ np.array([p.x * self.sx, p.y * self.sy, 1.0])
        return float(v[0] / v[2] / self.kx), float(v[1] / v[2] / self.ky)

    def rect(self, r: pymupdf.Rect) -> pymupdf.Rect:
        pts = [self.point(r.x0, r.y0), self.point(r.x1, r.y0), self.point(r.x1, r.y1), self.point(r.x0, r.y1)]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return pymupdf.Rect(min(xs), min(ys), max(xs), max(ys))

    def is_identity(self, page_rect: pymupdf.Rect, out_w: float, out_h: float) -> bool:
        c = self.rect(pymupdf.Rect(0, 0, 100, 100))
        return (
            abs(c.x0) < 0.5 and abs(c.y0) < 0.5 and abs(c.x1 - 100) < 0.5 and abs(c.y1 - 100) < 0.5
            and abs(page_rect.width - out_w) < 1 and abs(page_rect.height - out_h) < 1
        )


def text_runs(page: pymupdf.Page) -> list[dict[str, Any]]:
    """Spans of the page as dicts (unrotated coords) with text, origin, dir, size and bbox."""
    out = []
    d = page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE)
    for b in d.get("blocks", []):
        for line in b.get("lines", []):
            for s in line.get("spans", []):
                if not s.get("text", "").strip():
                    continue
                out.append({"text": s["text"], "origin": s["origin"], "dir": line.get("dir", (1, 0)),
                            "size": s["size"], "bbox": s["bbox"]})
    return out


def _span_width(span: dict[str, Any]) -> float:
    dx, dy = span["dir"]
    x0, y0, x1, y1 = span["bbox"]
    return abs(x1 - x0) if abs(dx) >= abs(dy) else abs(y1 - y0)


def _map_runs(spans: list[dict[str, Any]], mp: _Mapper) -> list[Run]:
    runs = []
    for s in spans:
        ox, oy = s["origin"]
        dx, dy = s["dir"]
        width = _span_width(s)
        o2 = mp.point(ox, oy)
        e2 = mp.point(ox + dx * width, oy + dy * width)
        u2 = mp.point(ox + dy * s["size"], oy - dx * s["size"])  # "up" vector (y-down coords)
        vx, vy = e2[0] - o2[0], e2[1] - o2[1]
        new_w = math.hypot(vx, vy)
        new_size = math.hypot(u2[0] - o2[0], u2[1] - o2[1])
        if new_w <= 0 or new_size <= 0:
            continue
        runs.append(Run(s["text"], o2, (vx / new_w, vy / new_w), new_size, new_w))
    return runs


# ---- page classification and rendering ------------------------------------------------------


def classify_page(page: pymupdf.Page) -> dict[str, Any]:
    """Is the page a scan (one big image, no visible text, almost no vector art)?"""
    area = page.rect.get_area() or 1.0
    coverage = 0.0
    best: dict[str, Any] | None = None
    try:
        for info in page.get_image_info():
            r = pymupdf.Rect(info["bbox"]) & page.rect
            c = r.get_area() / area
            if c > coverage:
                coverage, best = c, info
    except Exception:  # noqa: BLE001
        pass
    visible = invisible = 0
    try:
        for span in page.get_texttrace():
            n = len(span.get("chars", ()))
            if span.get("type") == 3 or span.get("opacity", 1) == 0:
                invisible += n
            else:
                visible += n
    except Exception:  # noqa: BLE001
        visible = len(page.get_text("text").strip())
    try:
        drawings = len(page.get_drawings())
    except Exception:  # noqa: BLE001
        drawings = 0
    native_dpi = None
    if best and best.get("width"):
        bw = pymupdf.Rect(best["bbox"]).width or 1
        bh = pymupdf.Rect(best["bbox"]).height or 1
        native_dpi = max(best["width"] / (bw / 72), best["height"] / (bh / 72))
    scanned = coverage >= 0.5 and visible <= 3 and drawings <= 8
    return {
        "scanned": scanned,
        "image_coverage": round(coverage, 3),
        "visible_chars": visible,
        "invisible_chars": invisible,
        "drawings": drawings,
        "native_dpi": round(native_dpi) if native_dpi else None,
    }


def _clamp_dpi(dpi: float, w_pt: float, h_pt: float) -> float:
    dpi = max(72.0, min(600.0, dpi))
    px = (w_pt * dpi / 72) * (h_pt * dpi / 72)
    if px > MAX_PIXELS:
        dpi *= math.sqrt(MAX_PIXELS / px)
    return dpi


def render_page(page: pymupdf.Page, dpi: float, color: bool) -> tuple[np.ndarray, float, float]:
    """Render the visible page (rotation applied, annotations excluded). Returns image, sx, sy."""
    pix = page.get_pixmap(dpi=int(round(dpi)), colorspace=pymupdf.csRGB if color else pymupdf.csGRAY,
                          alpha=False, annots=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)
    n = pix.n
    arr = arr[:, : pix.width * n].reshape(pix.height, pix.width, n) if n > 1 else arr[:, : pix.width]
    rect = page.rect
    return np.ascontiguousarray(arr), pix.width / rect.width, pix.height / rect.height


def _high_bit_depth_to_l(im: Image.Image) -> Image.Image:
    """16/32-bit integer or float grey (flatbed scanner PNG/TIFF) to 8-bit 'L'.

    Pillow cannot autocontrast or convert mode I / I;16 / F images sensibly, so the samples are
    read with numpy and scaled to 0-255: 16-bit data by its nominal range, anything else (32-bit,
    float) by the actual min/max of the image.
    """
    arr = np.asarray(im)
    if arr.ndim == 3:
        arr = arr[..., :3].mean(axis=2)
    arr = arr.astype(np.float64)
    lo_v, hi_v = (float(arr.min()), float(arr.max())) if arr.size else (0.0, 0.0)
    if im.mode.startswith("I;16") or (lo_v >= 0 and 255 < hi_v <= 65535):
        out = arr / 257.0
    elif lo_v >= 0 and hi_v <= 255 and im.mode != "F":
        out = arr  # 8-bit samples stored as mode I
    else:
        lo, hi = (float(arr.min()), float(arr.max())) if arr.size else (0.0, 1.0)
        out = (arr - lo) * (255.0 / (hi - lo)) if hi > lo else np.zeros_like(arr)
    return Image.fromarray(np.clip(np.rint(out), 0, 255).astype(np.uint8), "L")


def _pil_to_array(im: Image.Image, color: bool) -> np.ndarray:
    if im.mode in ("RGBA", "LA", "P", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)
    if im.mode.startswith("I") or im.mode == "F" or im.mode in ("RGB;16", "RGBA;16"):
        im = _high_bit_depth_to_l(im)
    im = im.convert("RGB" if color else "L")
    return np.asarray(im).copy()


def load_images(file_id: str, color: bool) -> list[tuple[np.ndarray, float, bool]]:
    """Frames of an uploaded image as (array, dpi, dpi_known); EXIF orientation is applied."""
    sf = store.get(file_id)
    try:
        im = Image.open(sf.fs_path)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"{sf.name} is not a PDF or a readable image") from e
    frames = []
    with im:
        for frame in ImageSequence.Iterator(im):
            fr = ImageOps.exif_transpose(frame) or frame
            dpi_info = frame.info.get("dpi") or im.info.get("dpi")
            dpi = float(dpi_info[0]) if dpi_info and dpi_info[0] else 0.0
            known = dpi >= 100
            arr = _pil_to_array(fr, color)
            if not known:
                dpi = max(arr.shape[:2]) / 11.69  # treat the long side as A4
            frames.append((arr, dpi, known))
    if not frames:
        raise HTTPException(status_code=400, detail=f"{sf.name} has no image frames")
    return frames


def _resample(img: np.ndarray, src_dpi: float, dst_dpi: float) -> np.ndarray:
    if abs(src_dpi - dst_dpi) < 1:
        return img
    f = dst_dpi / src_dpi
    h, w = img.shape[:2]
    interp = cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC
    return cv2.resize(img, (max(1, int(round(w * f))), max(1, int(round(h * f)))), interpolation=interp)


def _is_pdf(file_id: str) -> bool:
    with store.get(file_id).fs_path.open("rb") as f:
        return b"%PDF" in f.read(1024)


# ---- page enhancement ------------------------------------------------------------------------


def enhance_pdf_page(
    doc: pymupdf.Document, pno: int, ops: ScanOps, keep_text: bool, force: bool
) -> tuple[dict[str, Any], list[str]]:
    """Enhance one page of ``doc`` in place. Returns (page info, warnings)."""
    page = doc[pno]
    cls = classify_page(page)
    entry: dict[str, Any] = {"page": pno + 1, "processed": False}
    if not cls["scanned"] and not force:
        entry["skipped"] = "vector content" if cls["visible_chars"] or cls["drawings"] else "not an image page"
        return entry, [f"Page {pno + 1} is not a scanned image page; left untouched (enable force to process it)."]
    warnings: list[str] = []
    src_dpi = float(ops.dpi or cls["native_dpi"] or 300)
    rect = page.rect
    dpi = _clamp_dpi(src_dpi, rect.width, rect.height)
    color = ops.output_mode == "color"
    img, sx, sy = render_page(page, dpi, color)
    rotmat = pymupdf.Matrix(page.rotation_matrix)
    page.set_rotation(0)
    spans = text_runs(page) if keep_text else []
    pdf_to_old = pymupdf.Matrix(page.transformation_matrix)  # PDF space -> PyMuPDF (rotation 0)

    proc = process_image(img, dpi, ops)
    enc = encode_image(proc, ops.quality)
    out_scale = dpi / 72.0
    ih, iw = img.shape[:2]
    if (enc.width, enc.height) == (iw, ih):  # same canvas: keep the exact page size
        w_pt, h_pt = rect.width, rect.height
    elif (enc.width, enc.height) == (ih, iw):  # quarter turn
        w_pt, h_pt = rect.height, rect.width
    else:
        w_pt, h_pt = enc.width / out_scale, enc.height / out_scale
    mp = _Mapper(rotmat, sx, sy, proc.matrix, enc.width / w_pt, enc.height / h_pt)

    def pdf_point(x: float, y: float) -> tuple[float, float]:
        q = pymupdf.Point(x, y) * pdf_to_old
        nx, ny = mp.point(q.x, q.y)
        return nx, h_pt - ny  # the new page has MediaBox [0 0 w h], so y flips about h

    moved_annots = 0
    if not mp.is_identity(rect, w_pt, h_pt):
        moved_annots = move_annotations(doc, page.xref, pdf_point)
    page = write_scan_page(doc, page, enc, w_pt, h_pt)
    inserted = insert_invisible(page, _map_runs(spans, mp)) if spans else 0
    entry.update(
        processed=True,
        dpi=round(dpi),
        width_pt=round(w_pt, 2),
        height_pt=round(h_pt, 2),
        text_spans=inserted,
        annotations_moved=moved_annots,
        encoding=(enc.filter or "/FlateDecode").lstrip("/"),
        **proc.info,
    )
    if keep_text is False and cls["invisible_chars"]:
        warnings.append(f"Page {pno + 1}: the OCR text layer was dropped (keep_text_layer is off).")
    return entry, warnings


def add_image_pages(doc: pymupdf.Document, file_id: str, ops: ScanOps, at: int | None = None) -> list[dict[str, Any]]:
    """Enhance an uploaded image (all frames) and insert one page per frame at ``at`` (None = end)."""
    entries = []
    name = store.get(file_id).name
    for n, (arr, dpi, known) in enumerate(load_images(file_id, ops.output_mode == "color")):
        h, w = arr.shape[:2]
        work_dpi = dpi
        if ops.dpi:
            arr = _resample(arr, dpi, ops.dpi)
            work_dpi = float(ops.dpi)
        if arr.shape[0] * arr.shape[1] > MAX_PIXELS:
            f = math.sqrt(MAX_PIXELS / (arr.shape[0] * arr.shape[1]))
            arr = _resample(arr, 1.0, f)
            work_dpi *= f
        proc = process_image(arr, work_dpi, ops)
        enc = encode_image(proc, ops.quality)
        page_dpi = work_dpi if known or ops.dpi else max(72.0, max(enc.width, enc.height) / 11.69)
        w_pt, h_pt = enc.width * 72 / page_dpi, enc.height * 72 / page_dpi
        pno = doc.page_count if at is None else at + len(entries)
        page = doc.new_page(pno=pno, width=w_pt, height=h_pt)
        write_scan_page(doc, page, enc, w_pt, h_pt)
        entries.append({
            "page": pno + 1, "source": name if n == 0 else f"{name} #{n + 1}", "processed": True,
            "dpi": round(page_dpi), "width_pt": round(w_pt, 2), "height_pt": round(h_pt, 2),
            "encoding": (enc.filter or "/FlateDecode").lstrip("/"), "source_px": [w, h], **proc.info,
        })
    return entries


def _pages(spec: str | None, n: int) -> list[int]:
    try:
        return parse_page_spec(spec or "all", n)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


def _validate_inputs(ids: list[str], password: str | None) -> None:
    for fid in ids:
        sf = store.get(fid)
        if _is_pdf(fid):
            open_pdf(fid, password).close()
        elif sf.fs_path.suffix.lower() not in IMAGE_EXTS and not sf.content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail=f"{sf.name} is not a PDF or an image")


# ---- endpoints: enhancement -----------------------------------------------------------------


@router.post("/enhance", response_model=JobOut)
def enhance(req: EnhanceRequest):
    """Enhance scanned pages / photos. One combined PDF (``combine``) or one PDF per input."""
    ids = req.ids()
    _validate_inputs(ids, req.password)
    ops = req.operations
    for fid in ids:
        if _is_pdf(fid):
            with open_pdf(fid, req.password) as d:
                _pages(req.pages, d.page_count)

    def work(progress: ProgressFn) -> ToolResult:
        result = ToolResult()
        per_page: list[dict[str, Any]] = []
        combined: pymupdf.Document | None = None
        single_pdf = len(ids) == 1 and _is_pdf(ids[0])
        if req.combine and not single_pdf:
            combined = pymupdf.open()
        for n, fid in enumerate(ids):
            sf = store.get(fid)
            base, span = n / len(ids), 1 / len(ids)
            if _is_pdf(fid):
                doc = open_pdf(fid, req.password)
                idx = _pages(req.pages, doc.page_count)
                for k, pno in enumerate(idx):
                    progress(base + span * (k / max(1, len(idx))) * 0.95, f"{sf.name}: page {pno + 1}")
                    entry, warns = enhance_pdf_page(doc, pno, ops, req.keep_text_layer, req.force)
                    entry["source"] = sf.name
                    per_page.append(entry)
                    result.warnings += warns
                if combined is not None:
                    offset = combined.page_count
                    combined.insert_pdf(doc)
                    for e in per_page[-len(idx):]:
                        e["output_page"] = offset + e["page"]
                    doc.close()
                else:
                    out = save_doc(doc, with_suffix(sf.name, "-enhanced"))
                    result.outputs.append(file_out(out, doc.page_count))
                    doc.close()
            else:
                progress(base + span * 0.1, f"Enhancing {sf.name}")
                target = combined if combined is not None else pymupdf.open()
                entries = add_image_pages(target, fid, ops)
                for e in entries:
                    e["output_page"] = e["page"]
                per_page += entries
                if combined is None:
                    out = save_doc(target, with_suffix(sf.name, "-enhanced", new_ext=".pdf"))
                    result.outputs.append(file_out(out, target.page_count))
                    target.close()
        if combined is not None:
            progress(0.97, "Saving")
            first = store.get(ids[0]).name
            name = with_suffix(first, "-enhanced", new_ext=".pdf") if len(ids) == 1 else "enhanced-scans.pdf"
            out = save_doc(combined, name)
            result.outputs.append(file_out(out, combined.page_count))
            combined.close()
        processed = sum(1 for p in per_page if p.get("processed"))
        result.data = {
            "pages_processed": processed,
            "pages_skipped": len(per_page) - processed,
            "output_mode": ops.output_mode,
            "pages": [_summary(p) for p in per_page],
        }
        if not processed:
            result.warnings.append("No page was enhanced.")
        return result

    return jobs.submit(work)


def _summary(p: dict[str, Any]) -> dict[str, Any]:
    """Flatten a page entry for the generic table view."""
    return {
        "source": p.get("source"),
        "page": p.get("output_page", p.get("page")),
        "status": "pass" if p.get("processed") else "warn",
        "angle": p.get("angle", 0.0),
        "rotation": p.get("rotation", 0),
        "cropped": p.get("cropped", False),
        "perspective": p.get("perspective", False),
        "dpi": p.get("dpi"),
        "ops": ", ".join(p.get("ops", [])) or p.get("skipped", ""),
    }


def _png_data_url(img: np.ndarray, max_side: int = 1100) -> str:
    small, _ = _downscale(img, max_side)
    pil = Image.fromarray(small, "L" if small.ndim == 2 else "RGB")
    if pil.mode == "L" and set(np.unique(small[::7, ::7]).tolist()) <= {0, 255}:
        pil = pil.convert("1", dither=Image.Dither.NONE)
    buf = io.BytesIO()
    pil.save(buf, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


@router.post("/preview", response_model=ToolResult)
def preview(req: PreviewRequest):
    """Before/after PNGs of one page (or image) at low resolution for interactive tuning."""
    ops = req.operations.model_copy(update={"dpi": None})
    color = ops.output_mode == "color"
    warnings: list[str] = []
    if _is_pdf(req.file_id):
        with open_pdf(req.file_id, req.password) as doc:
            if req.page > doc.page_count:
                raise HTTPException(status_code=400, detail=f"Page {req.page} does not exist")
            page = doc[req.page - 1]
            cls = classify_page(page)
            if not cls["scanned"] and not req.force:
                warnings.append("This page is not a scanned image page; enhancement would skip it unless forced.")
            dpi = float(req.preview_dpi)
            before, _, _ = render_page(page, dpi, True)
    else:
        frames = load_images(req.file_id, True)
        if req.page > len(frames):
            raise HTTPException(status_code=400, detail=f"Frame {req.page} does not exist")
        arr, src_dpi, _ = frames[req.page - 1]
        dpi = float(req.preview_dpi)
        before = _resample(arr, src_dpi, dpi)
    proc = process_image(before if color else _gray(before), dpi, ops)
    return ToolResult(
        data={
            "before": _png_data_url(before),
            "after": _png_data_url(proc.img),
            "page": req.page,
            "dpi": round(dpi),
            "angle": proc.info["angle"],
            "rotation": proc.info["rotation"],
            "cropped": proc.info["cropped"],
            "perspective": proc.info["perspective"],
            "ops": proc.info["ops"],
            "size_px": [int(proc.img.shape[1]), int(proc.img.shape[0])],
        },
        warnings=warnings,
    )


def _insert_position(req: AppendRequest, page_count: int) -> int:
    """0-based insertion index from 'end' | 'start' | 'after page N' | 'after' + after_page."""
    pos = (req.position or "end").strip().lower()
    if pos in ("end", "last", ""):
        return page_count
    if pos in ("start", "beginning", "first", "before page 1"):
        return 0
    m = re.fullmatch(r"after(?:\s+page)?\s*(\d+)?", pos)
    if m:
        n = int(m.group(1)) if m.group(1) else req.after_page
        if n is None:
            raise HTTPException(status_code=400, detail="Give the page to insert after (after_page)")
        if n > page_count:
            raise HTTPException(status_code=400, detail=f"The document has only {page_count} pages")
        return n
    raise HTTPException(status_code=400, detail="position must be 'end', 'start' or 'after page N'")


@router.post("/append", response_model=JobOut)
def append(req: AppendRequest):
    """Append (or insert) scanned pages/photos into an existing PDF, enhancing them first."""
    scan_ids = req.scan_ids()
    with open_pdf(req.file_id, req.password) as d:
        at = _insert_position(req, d.page_count)
    _validate_inputs(scan_ids, None)

    def work(progress: ProgressFn) -> ToolResult:
        sf = store.get(req.file_id)
        doc = open_pdf(req.file_id, req.password)
        ops = req.enhance if req.enhance_scans else None
        cursor = at
        entries: list[dict[str, Any]] = []
        warnings: list[str] = []
        for n, fid in enumerate(scan_ids):
            progress(0.05 + 0.9 * n / len(scan_ids), f"Adding {store.get(fid).name}")
            if _is_pdf(fid):
                with open_pdf(fid) as src:
                    count = src.page_count
                    doc.insert_pdf(src, start_at=cursor)
                for pno in range(cursor, cursor + count):
                    if ops is not None:
                        entry, warns = enhance_pdf_page(doc, pno, ops, req.keep_text_layer, False)
                        warnings += warns
                    else:
                        entry = {"page": pno + 1, "processed": False, "skipped": "no enhancement"}
                    entry["source"] = store.get(fid).name
                    entries.append(entry)
                cursor += count
            else:
                ent = add_image_pages(doc, fid, ops or ScanOps(deskew=False, despeckle=0, contrast="none",
                                                               output_mode="color"), at=cursor)
                cursor += len(ent)
                entries += ent
        progress(0.97, "Saving")
        out = save_doc(doc, with_suffix(sf.name, "-scans-added"))
        count = doc.page_count
        doc.close()
        return ToolResult(
            outputs=[file_out(out, count)],
            data={"inserted_at": at + 1, "pages_added": cursor - at, "page_count": count,
                  "pages": [_summary(e) for e in entries]},
            warnings=warnings,
        )

    return jobs.submit(work)


# ---- OCR text layer: words, confidence proxy, corrections -----------------------------------


_COMMON_PUNCT = set(".,;:!?'\"()[]{}-–—/&%$€£#@*+=<>«»“”‘’…°§_|\\")
_ORDINAL = re.compile(r"^\d+(st|nd|rd|th|s|x|k|m|mm|cm|km|kg|g|h|am|pm|px|pt)?$", re.I)
_CODE_LIKE = re.compile(r"^[A-Z]{1,4}-?\d+[A-Z]?$|^\d+[A-Z]{1,3}$")


def _spell(language: str):
    """A pyspellchecker instance (via textops when available) or None."""
    try:
        from .textops import _checker  # type: ignore[attr-defined]

        return _checker(language)
    except Exception:  # noqa: BLE001
        try:
            from spellchecker import SpellChecker

            return SpellChecker(language=language)
        except Exception:  # noqa: BLE001
            return None


def word_confidence(text: str, spell=None) -> tuple[float, list[str]]:
    """Heuristic confidence 0..1 for an OCR word (real engine confidences do not survive in PDFs).

    Penalised: letters and digits interleaved (``l0ve``, ``2O24``), unusual symbols, noise
    repetitions, odd capitalisation, lone junk characters and words a dictionary does not know.
    """
    reasons: list[str] = []
    core = text.strip().strip("".join(_COMMON_PUNCT))
    if not core:
        return (0.6, ["punctuation only"]) if len(text.strip()) > 3 else (1.0, [])
    conf = 1.0
    letters = sum(ch.isalpha() for ch in core)
    digits = sum(ch.isdigit() for ch in core)
    if letters and digits and not _ORDINAL.match(core) and not _CODE_LIKE.match(core):
        if re.search(r"[A-Za-z]\d+[A-Za-z]|\d[A-Za-z]+\d", core) or letters > digits:
            conf -= 0.45
            reasons.append("letters and digits mixed")
    odd = [ch for ch in core if not (ch.isalnum() or ch in _COMMON_PUNCT or ch in "'’")]
    if odd:
        conf -= 0.4
        reasons.append("unusual characters")
    elif any(unicodedata.category(ch).startswith(("S", "C")) for ch in core):
        conf -= 0.2
        reasons.append("symbols inside word")
    scripts = {unicodedata.name(ch, "?").split()[0] for ch in core if ch.isalpha()}
    if len(scripts - {"?"}) > 1:
        conf -= 0.35
        reasons.append("mixed scripts")
    if re.search(r"(.)\1{3,}", core):
        conf -= 0.35
        reasons.append("repeated characters")
    if letters >= 3 and re.search(r"[a-z][A-Z]", core[1:]) and not re.fullmatch(r"(?:[A-Z]?[a-z]+)+", core):
        conf -= 0.25
        reasons.append("odd capitalisation")
    if len(core) == 1 and core.isalpha() and core not in "aAIiOo&":
        conf -= 0.3
        reasons.append("isolated letter")
    if spell is not None and letters == len(core) and len(core) >= 3 and core.isalpha() and not core.isupper():
        try:
            if spell.unknown([core.lower()]):
                conf -= 0.45
                reasons.append("not in dictionary")
        except Exception:  # noqa: BLE001
            pass
    return max(0.0, round(conf, 2)), reasons


def _invisible_rects(page: pymupdf.Page) -> list[pymupdf.Rect]:
    rects = []
    try:
        for span in page.get_texttrace():
            if span.get("type") == 3 or span.get("opacity", 1) == 0:
                rects.append(pymupdf.Rect(span["bbox"]))
    except Exception:  # noqa: BLE001
        pass
    return rects


def page_words(page: pymupdf.Page, spell=None) -> list[dict[str, Any]]:
    """Words of the page (unrotated coordinates) with invisibility flag and confidence proxy."""
    inv = _invisible_rects(page)
    out = []
    for i, w in enumerate(page.get_text("words", sort=False)):
        r = pymupdf.Rect(w[:4])
        c = (r.tl + r.br) / 2
        invisible = any(c in ir for ir in inv)
        conf, reasons = word_confidence(w[4], spell)
        out.append({
            "index": i, "text": w[4], "bbox": [round(v, 2) for v in w[:4]], "block": w[5], "line": w[6],
            "word": w[7], "invisible": invisible, "confidence": conf, "suspicious": conf < 0.6, "reasons": reasons,
        })
    return out


def _quality(words: list[dict[str, Any]], scanned: bool) -> dict[str, Any]:
    n = len(words)
    sus = sum(1 for w in words if w["suspicious"])
    if not n:
        score = 0 if scanned else 100
    else:
        avg = sum(w["confidence"] for w in words) / n
        score = round(100 * (0.5 * avg + 0.5 * (1 - sus / n)))
    status = "pass" if score >= 85 else "warn" if score >= 60 else "fail"
    return {"words": n, "suspicious": sus, "score": score, "status": status}


def _open_page(file_id: str, page: int, password: str | None) -> tuple[pymupdf.Document, pymupdf.Page]:
    doc = open_pdf(file_id, password)
    if page < 1 or page > doc.page_count:
        doc.close()
        raise HTTPException(status_code=404, detail=f"Page {page} does not exist")
    return doc, doc[page - 1]


@router.get("/ocr-words/{file_id}/{page}", dependencies=[Depends(_gate("fix-ocr-text"))])
def ocr_words(
    file_id: str,
    page: int,
    password: str | None = None,
    language: str = "en",
    dpi: int = Query(110, ge=36, le=300),
    image: bool = True,
):
    """Words of the OCR text layer of one page with bbox, confidence proxy and a page image.

    ``bbox`` is in unrotated page points (what edits take); ``bbox_px`` is in pixels of ``image``
    (the visible, rotated page), so a UI can overlay boxes directly.
    """
    doc, pg = _open_page(file_id, page, password)
    with doc:
        spell = _spell(language)
        words = page_words(pg, spell)
        cls = classify_page(pg)
        scale = dpi / 72.0
        m = pg.rotation_matrix * pymupdf.Matrix(scale, scale)
        for w in words:
            r = pymupdf.Rect(w["bbox"]) * m
            w["bbox_px"] = [round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)]
        data: dict[str, Any] = {
            "page": page,
            "page_count": doc.page_count,
            "rotation": pg.rotation,
            "page_size": [round(pg.rect.width, 2), round(pg.rect.height, 2)],
            "words": words,
            "has_text_layer": any(w["invisible"] for w in words),
            "scanned": cls["scanned"],
            "dictionary": spell is not None,
        }
        q = _quality(words, cls["scanned"])
        data.update(score=q["score"], status=q["status"], suspicious=q["suspicious"])
        if image:
            pix = pg.get_pixmap(dpi=dpi, alpha=False)
            data["image"] = "data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode()
            data["image_size"] = [pix.width, pix.height]
        return data


def _find_word(words: list[dict[str, Any]], ref: WordRef) -> dict[str, Any] | None:
    if ref.index is not None:
        return words[ref.index] if ref.index < len(words) else None
    if ref.bbox and len(ref.bbox) == 4:
        target = pymupdf.Rect(ref.bbox)
        best, best_iou = None, 0.0
        for w in words:
            r = pymupdf.Rect(w["bbox"])
            inter = (r & target).get_area()
            union = r.get_area() + target.get_area() - inter
            iou = inter / union if union else 0
            if iou > best_iou:
                best, best_iou = w, iou
        return best if best_iou >= 0.3 else None
    if ref.text is not None:
        return next((w for w in words if w["text"] == ref.text), None)
    return None


def _parse_corrections(text: str | None) -> list[tuple[str, str]]:
    pairs = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^(.+?)\s*(?:=>|->|→|=)\s*(.*)$", line)
        if not m:
            raise HTTPException(status_code=422, detail=f"Cannot read correction '{line}'. Use: wrong => right")
        pairs.append((m.group(1).strip(), m.group(2).strip()))
    return pairs


def _span_for(page_spans: list[dict[str, Any]], r: pymupdf.Rect) -> dict[str, Any] | None:
    c = (r.tl + r.br) / 2
    for s in page_spans:
        if c in pymupdf.Rect(s["bbox"]):
            return s
    return None


def _run_for_word(word: dict[str, Any], new_text: str, spans: list[dict[str, Any]]) -> Run:
    """A replacement run occupying the old word's box, on the old baseline and size when known."""
    r = pymupdf.Rect(word["bbox"])
    s = _span_for(spans, r)
    if s is not None:
        dx, dy = s["dir"]
        size = s["size"]
        ox, oy = s["origin"]
        if abs(dx) >= abs(dy):
            origin = (r.x0 if dx >= 0 else r.x1, oy)
            width = r.width
        else:
            origin = (ox, r.y1 if dy < 0 else r.y0)
            width = r.height
        return Run(new_text, origin, (dx, dy), size, width)
    size = max(1.0, r.height / 1.15)
    return Run(new_text, (r.x0, r.y1 - r.height * 0.22), (1.0, 0.0), size, r.width)


def _shrink(r: pymupdf.Rect) -> pymupdf.Rect:
    """Inset so the redaction hits the word's glyphs but not its neighbours."""
    dx = min(1.0, r.width * 0.1)
    dy = r.height * 0.25
    return pymupdf.Rect(r.x0 + dx, r.y0 + dy, r.x1 - dx, r.y1 - dy)


def rebuild_text_layer(
    page: pymupdf.Page,
    replace: dict[int, str | None],
    region_runs: list[Run] | None = None,
    region_words: set[int] | None = None,
) -> int:
    """Rewrite the page's whole invisible text layer in its original content-stream order.

    Appending only the corrected word would put it in a new text object at the end of the
    content stream, so text extraction would read it after everything else and phrase search
    across it would break. Instead every invisible word is redacted (``PDF_REDACT_IMAGE_NONE``:
    the scan image and line art are untouched) and the layer is re-inserted word by word, in the
    original order, on each word's own baseline and width, with ``replace`` applied (index ->
    new text, or None to delete). ``region_runs`` (re-recognised words) take the place of the
    ``region_words`` indices, at the position of the first of them. The page must be unrotated.
    Returns the number of words written.
    """
    words = [w for w in page_words(page) if w["invisible"]]
    if not words:
        if region_runs:
            return insert_invisible(page, region_runs)
        return 0
    spans = text_runs(page)
    region_words = region_words or set()
    runs: list[Run] = []
    placed = False
    for w in words:
        idx = w["index"]
        if idx in region_words:
            if not placed:
                runs.extend(region_runs or [])
                placed = True
            continue
        text = replace[idx] if idx in replace else w["text"]
        if text:
            runs.append(_run_for_word(w, text, spans))
    if region_runs and not placed:
        runs.extend(region_runs)
    # Redact whole invisible spans (so their space characters go too) unless a visible word
    # shares the box; then only the invisible words themselves.
    visible = [pymupdf.Rect(w["bbox"]) for w in page_words(page) if not w["invisible"]]
    covered: list[pymupdf.Rect] = []
    for sr in _invisible_rects(page):
        if sr.is_empty or any(sr.contains((v.tl + v.br) / 2) for v in visible):
            continue
        box = pymupdf.Rect(sr.x0 - 0.5, sr.y0, sr.x1 + 0.5, sr.y1)
        if sr.width >= sr.height:
            box.y0, box.y1 = sr.y0 + sr.height * 0.25, sr.y1 - sr.height * 0.25
        else:
            box = pymupdf.Rect(sr.x0 + sr.width * 0.25, sr.y0 - 0.5, sr.x1 - sr.width * 0.25, sr.y1 + 0.5)
        page.add_redact_annot(box, fill=False, cross_out=False)
        covered.append(sr)
    for w in words:
        r = pymupdf.Rect(w["bbox"])
        if not any(c.contains((r.tl + r.br) / 2) for c in covered):
            page.add_redact_annot(_shrink(r), fill=False, cross_out=False)
    page.apply_redactions(images=_REDACT_IMAGE_NONE, graphics=_REDACT_LINE_ART_NONE, text=_REDACT_TEXT_REMOVE)
    return insert_invisible(page, runs)


def rewrite_words(
    doc: pymupdf.Document, pno: int, changes: list[tuple[dict[str, Any], str | None]]
) -> int:
    """Replace (new text) or delete (None) invisible words on one page. Returns how many changed."""
    page = doc[pno]
    rot = page.rotation
    if rot:
        page.set_rotation(0)
    try:
        rebuild_text_layer(page, {w["index"]: t for w, t in changes})
    finally:
        if rot:
            page.set_rotation(rot)
    return len(changes)


@router.post("/ocr-words", response_model=ToolResult)
def edit_ocr_words(req: OcrEditRequest):
    """Correct or delete words of the invisible OCR text layer (the scan image is not touched)."""
    pairs = _parse_corrections(req.corrections)
    if not req.edits and not req.delete and not pairs:
        raise HTTPException(status_code=400, detail="Nothing to change: give edits, delete or corrections")
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    warnings: list[str] = []
    plan: dict[int, list[tuple[dict[str, Any], str | None]]] = {}
    cache: dict[int, list[dict[str, Any]]] = {}

    def words_of(pno: int) -> list[dict[str, Any]]:
        if pno not in cache:
            cache[pno] = page_words(doc[pno])
        return cache[pno]

    def queue(ref: WordRef, new_text: str | None) -> None:
        if ref.page > doc.page_count:
            raise HTTPException(status_code=400, detail=f"Page {ref.page} does not exist")
        w = _find_word(words_of(ref.page - 1), ref)
        if w is None:
            raise HTTPException(status_code=404, detail=f"No OCR word matches that reference on page {ref.page}")
        if not w["invisible"]:
            warnings.append(f"Page {ref.page}: '{w['text']}' is visible text, not OCR; use Find & Replace instead.")
            return
        lst = plan.setdefault(ref.page - 1, [])
        if any(x[0]["index"] == w["index"] for x in lst):
            return
        lst.append((w, new_text))

    try:
        for e in req.edits:
            queue(e, e.new_text)
        for d in req.delete:
            queue(d, None)
        if pairs:
            for pno in _pages(req.pages, doc.page_count):
                for w in words_of(pno):
                    for wrong, right in pairs:
                        t = w["text"]
                        hit = t == wrong if req.match_case else t.lower() == wrong.lower()
                        stripped = t.strip(".,;:!?)(\"'")
                        if not hit and stripped and (stripped == wrong or (not req.match_case
                                                                           and stripped.lower() == wrong.lower())):
                            hit = True
                            right = t.replace(stripped, right, 1)
                        if hit and w["invisible"]:
                            lst = plan.setdefault(pno, [])
                            if not any(x[0]["index"] == w["index"] for x in lst):
                                lst.append((w, right))
                            break
        changed = 0
        for pno, changes in sorted(plan.items()):
            changed += rewrite_words(doc, pno, changes)
        if not changed:
            warnings.append("No OCR words matched; the document is unchanged.")
        out = save_doc(doc, with_suffix(sf.name, "-ocr-fixed"))
        count = doc.page_count
    finally:
        doc.close()
    return ToolResult(
        outputs=[file_out(out, count)],
        data={"changed": changed, "pages": [p + 1 for p in sorted(plan)],
              "changes": [{"page": p + 1, "old": w["text"], "new": t if t is not None else "(deleted)"}
                          for p, lst in sorted(plan.items()) for w, t in lst]},
        warnings=warnings,
    )


@router.post("/ocr-words/re-run", response_model=ToolResult)
def rerun_ocr(req: RerunRequest):
    """Re-recognise a region with Tesseract and replace the invisible words inside it."""
    tess = pdfutil.tesseract()  # 501 when not installed
    import pytesseract

    pytesseract.pytesseract.tesseract_cmd = tess
    doc, page = _open_page(req.file_id, req.page, req.password)
    sf = store.get(req.file_id)
    try:
        if req.rect is not None and len(req.rect) != 4:
            raise HTTPException(status_code=422, detail="rect must be [x0, y0, x1, y1]")
        rect = pymupdf.Rect(req.rect) if req.rect else None
        if rect is not None:
            rect.normalize()
            if req.visible_rect:
                rect = rect * page.derotation_matrix  # displayed -> unrotated page space
                rect.normalize()
        rot = page.rotation
        if rot:
            page.set_rotation(0)
        clip = rect & page.rect if rect is not None else page.rect
        if clip.is_empty or clip.width < 2 or clip.height < 2:
            raise HTTPException(status_code=400, detail="The region is empty or outside the page")
        pix = page.get_pixmap(dpi=req.dpi, clip=clip, alpha=False, annots=False)
        img = Image.frombytes("RGB" if pix.n >= 3 else "L", (pix.width, pix.height), pix.samples)
        lang = "+".join(x for x in re.split(r"[+,\s]+", req.lang) if x) or "eng"
        try:
            data = pytesseract.image_to_data(img, lang=lang, output_type=pytesseract.Output.DICT)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"Tesseract failed: {str(e)[:300]}") from e
        k = 72.0 / req.dpi
        runs: list[Run] = []
        recognised = []
        for i, text in enumerate(data.get("text", [])):
            text = (text or "").strip()
            conf = float(data["conf"][i]) if str(data["conf"][i]).lstrip("-").replace(".", "").isdigit() else -1
            if not text or conf < 0:
                continue
            x0 = clip.x0 + data["left"][i] * k
            y0 = clip.y0 + data["top"][i] * k
            w, h = data["width"][i] * k, data["height"][i] * k
            runs.append(Run(text, (x0, y0 + h * 0.8), (1.0, 0.0), max(1.0, h), w))
            recognised.append({"text": text, "confidence": round(conf / 100, 2),
                               "bbox": [round(x0, 2), round(y0, 2), round(x0 + w, 2), round(y0 + h, 2)]})
        old = [w for w in page_words(page) if w["invisible"] and pymupdf.Rect(w["bbox"]).intersects(clip)]
        rebuild_text_layer(page, {}, runs, {w["index"] for w in old})
        if rot:
            page.set_rotation(rot)
        out = save_doc(doc, with_suffix(sf.name, "-ocr-fixed"))
        count = doc.page_count
    finally:
        doc.close()
    return ToolResult(
        outputs=[file_out(out, count)],
        data={"page": req.page, "removed": len(old), "words": recognised},
    )


def _quality_report(file_id: str, password: str | None, pages: str | None, language: str) -> dict[str, Any]:
    with open_pdf(file_id, password) as doc:
        spell = _spell(language)
        rows = []
        total_words = total_sus = 0
        for pno in _pages(pages, doc.page_count):
            page = doc[pno]
            cls = classify_page(page)
            words = [w for w in page_words(page, spell) if w["invisible"] or not cls["scanned"]]
            q = _quality(words, cls["scanned"])
            total_words += q["words"]
            total_sus += q["suspicious"]
            rows.append({
                "page": pno + 1, "status": q["status"], "score": q["score"], "words": q["words"],
                "suspicious": q["suspicious"], "scanned": cls["scanned"],
                "text_layer": bool(cls["invisible_chars"]),
                "note": "needs OCR" if cls["scanned"] and not q["words"] else "",
            })
        scores = [r["score"] for r in rows]
        overall = round(sum(scores) / len(scores)) if scores else 0
        return {
            "score": overall,
            "words": total_words,
            "suspicious_words": total_sus,
            "dictionary": spell is not None,
            "pages": rows,
        }


@router.get("/ocr-quality/{file_id}", dependencies=[Depends(_gate("ocr-quality"))])
def ocr_quality(file_id: str, password: str | None = None, pages: str | None = "all", language: str = "en"):
    """Per-page heuristic OCR quality score and suspicious word count (for a heatmap)."""
    return _quality_report(file_id, password, pages, language)


@router.post("/ocr-quality", response_model=ToolResult)
def ocr_quality_post(req: QualityRequest):
    """Same report as the GET endpoint, shaped as a tool result for the generic tool page."""
    return ToolResult(data=_quality_report(req.file_id, req.password, req.pages, req.language))
