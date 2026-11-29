"""Mobile document capture (Adobe Scan parity): camera photos -> flattened, filtered, searchable PDF,
and business cards -> contacts (vCard).

The phone does the interactive part (live edge detection, corner editing, filter preview on a
downscaled frame). The server re-does the expensive part at full resolution:

* ``POST /api/capture/finalize`` - perspective-warps every photo with its four corners (OpenCV),
  applies the chosen filter (original / auto colour / grayscale / black & white / whiteboard),
  builds a PDF and, when asked and Tesseract is installed, adds an invisible OCR text layer.
* ``POST /api/capture/detect`` - server-side page-quad detection for photos picked from the
  gallery (the client's live detector only sees camera frames).
* ``POST /api/capture/business-card`` - OCR a card photo, parse name / title / company /
  phones / e-mails / websites / address and return the contact plus a vCard 3.0 file.
* ``POST /api/capture/vcard`` - rebuild the .vcf after the user edited the parsed fields.
* ``GET /api/capture/status`` - which optional engines (Tesseract) this server has.

Corners are given per image as four ``[x, y]`` points in any order, either normalised to 0..1
(the default, independent of the preview resolution) or in pixels of the EXIF-rotated photo.
"""

from __future__ import annotations

import io
import re
from typing import Annotated, Any, Literal

import cv2
import numpy as np
import pymupdf
from fastapi import APIRouter, HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .. import pdfutil
from ..config import settings
from ..jobs import ProgressFn, jobs
from ..pdfutil import file_out, save_doc
from ..schemas import JobOut, ToolResult
from ..storage import sanitize_filename, store

router = APIRouter(prefix="/api/capture", tags=["capture"])


class CaptureSettings(BaseSettings):
    """``FOLIO_CAPTURE_*`` environment overrides."""

    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    capture_max_pages: int = 100
    capture_max_input_pixels: int = 60_000_000  # per photo (a 50 MP phone camera fits)
    capture_max_long_side: int = 4200  # output pixels on the long side (A4 at ~360 dpi)
    capture_jpeg_quality: int = 85


capture_settings = CaptureSettings()

# ---- plan metadata (merged into app.plans by routers.register_all) --------------------------

TOOL_TIERS: dict[str, str] = {
    "camera-scan": "plus",
    "camera-scan-detect": "free",
    "business-card": "pro",
    "business-card-vcard": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "camera-scan": "Camera scan to PDF",
    "camera-scan-detect": "Page edge detection",
    "business-card": "Business card to contact",
    "business-card-vcard": "Saving a contact card",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/capture/finalize"): "camera-scan",
    ("POST", "/api/capture/detect"): "camera-scan-detect",
    ("POST", "/api/capture/business-card"): "business-card",
    ("POST", "/api/capture/vcard"): "business-card-vcard",
}
MULTI_INPUT_TOOLS: set[str] = {"camera-scan"}
NON_TASK_TOOLS: set[str] = {"camera-scan-detect", "business-card-vcard"}
FEATURES: dict[str, list[str]] = {
    "plus": ["Mobile camera scanning: auto edge detection, perspective correction, filters and OCR"],
    "pro": ["Business card scanning to phone contacts (vCard)"],
}

FilterName = Literal["original", "auto", "gray", "bw", "whiteboard"]
_LANG_RE = re.compile(r"^[A-Za-z_]{3,16}(\+[A-Za-z_]{3,16}){0,4}$")
_ID_RE = re.compile(r"^[0-9a-f]{32}$")

Point = Annotated[list[float], Field(min_length=2, max_length=2)]
Quad = Annotated[list[Point], Field(min_length=4, max_length=4)]


def _check_language(v: str) -> str:
    v = (v or "eng").strip()
    if not _LANG_RE.match(v):
        raise ValueError("language must look like 'eng' or 'eng+deu'")
    return v


def _check_id(v: str) -> str:
    if not isinstance(v, str) or not _ID_RE.match(v):
        raise ValueError("invalid file id")
    return v


# ---- request models -------------------------------------------------------------------------


class FinalizeRequest(BaseModel):
    images: list[str] = Field(min_length=1)
    corners: list[Quad | None] | None = None
    corners_space: Literal["normalized", "pixels"] = "normalized"
    filter: FilterName = "auto"
    filters: list[FilterName | None] | None = None  # per-page override
    rotations: list[int | None] | None = None  # per-page clockwise rotation, multiples of 90
    page_size: Literal["fit", "a4", "letter"] = "fit"
    ocr: bool = False
    language: str = "eng"
    output: Literal["pdf"] = "pdf"
    name: str | None = Field(None, max_length=120)

    @field_validator("language")
    @classmethod
    def _lang(cls, v: str) -> str:
        return _check_language(v)

    @field_validator("images")
    @classmethod
    def _ids(cls, v: list[str]) -> list[str]:
        if len(v) > capture_settings.capture_max_pages:
            raise ValueError(f"At most {capture_settings.capture_max_pages} pages per scan")
        return [_check_id(x) for x in v]

    @field_validator("rotations")
    @classmethod
    def _rot(cls, v: list[int | None] | None) -> list[int | None] | None:
        for r in v or []:
            if r is not None and r % 90 != 0:
                raise ValueError("rotations must be multiples of 90")
        return v

    @model_validator(mode="after")
    def _lengths(self) -> FinalizeRequest:
        n = len(self.images)
        for key in ("corners", "filters", "rotations"):
            val = getattr(self, key)
            if val is not None and len(val) != n:
                raise ValueError(f"{key} must have one entry per image ({n})")
        return self


class DetectRequest(BaseModel):
    file_id: str

    @field_validator("file_id")
    @classmethod
    def _id(cls, v: str) -> str:
        return _check_id(v)


class BusinessCardRequest(BaseModel):
    file_id: str
    language: str = "eng"
    corners: Quad | None = None
    corners_space: Literal["normalized", "pixels"] = "normalized"

    @field_validator("file_id")
    @classmethod
    def _id(cls, v: str) -> str:
        return _check_id(v)

    @field_validator("language")
    @classmethod
    def _lang(cls, v: str) -> str:
        return _check_language(v)


class Phone(BaseModel):
    type: Literal["work", "cell", "fax", "home", "other"] = "work"
    number: str = Field(max_length=40)


class Contact(BaseModel):
    name: str = Field("", max_length=200)
    given_name: str = Field("", max_length=100)
    family_name: str = Field("", max_length=100)
    title: str = Field("", max_length=200)
    company: str = Field("", max_length=200)
    phones: list[Phone] = Field(default_factory=list, max_length=10)
    emails: list[Annotated[str, Field(max_length=254)]] = Field(default_factory=list, max_length=10)
    websites: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=10)
    address: str = Field("", max_length=500)
    note: str = Field("", max_length=2000)


class VCardRequest(BaseModel):
    contact: Contact


# ---- image helpers --------------------------------------------------------------------------


def load_image(file_id: str) -> np.ndarray:
    """Decode an uploaded photo as an 8-bit BGR array, honouring EXIF orientation."""
    sf = store.get(file_id)
    try:
        with Image.open(sf.fs_path) as im:
            if im.width * im.height > capture_settings.capture_max_input_pixels:
                raise HTTPException(status_code=413, detail=f"{sf.name} is too large ({im.width}x{im.height} pixels)")
            im = ImageOps.exif_transpose(im) or im
            rgb = im.convert("RGB")
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise HTTPException(
            status_code=400, detail=f"{sf.name} is not a supported image (use JPEG, PNG or WebP)"
        ) from e
    return cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)


def order_corners(pts: np.ndarray) -> np.ndarray:
    """Order four points as top-left, top-right, bottom-right, bottom-left."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    c = pts.mean(axis=0)
    ang = np.arctan2(pts[:, 1] - c[1], pts[:, 0] - c[0])
    pts = pts[np.argsort(ang)]  # clockwise in image (y-down) space, starting near -pi (left)
    # rotate so the point with the smallest x+y (top-left) comes first
    start = int(np.argmin(pts.sum(axis=1)))
    return np.roll(pts, -start, axis=0)


def _quad_ok(q: np.ndarray, w: int, h: int) -> bool:
    if not np.all(np.isfinite(q)):
        return False
    area = abs(cv2.contourArea(q.astype(np.float32)))
    if area < 0.002 * w * h or area < 64:
        return False
    return bool(cv2.isContourConvex(q.astype(np.float32).reshape(-1, 1, 2)))


def to_pixels(quad: list[list[float]], space: str, w: int, h: int) -> np.ndarray:
    q = np.asarray(quad, dtype=np.float64).reshape(4, 2)
    if space == "normalized":
        if np.any(q < -0.05) or np.any(q > 1.05):
            raise HTTPException(status_code=400, detail="Normalised corners must be between 0 and 1")
        q = q * np.array([w, h], dtype=np.float64)
    q[:, 0] = np.clip(q[:, 0], 0, w)
    q[:, 1] = np.clip(q[:, 1], 0, h)
    q = order_corners(q)
    if not _quad_ok(q, w, h):
        raise HTTPException(status_code=400, detail="Corners must form a convex four-sided area")
    return q.astype(np.float32)


def _shape_ok(quad: list[list[float]], space: str) -> bool:
    """Size-independent pre-check (before the photo is decoded): range, convexity, non-degenerate."""
    q = np.asarray(quad, dtype=np.float64).reshape(4, 2)
    if not np.all(np.isfinite(q)) or np.any(q < (-0.05 if space == "normalized" else 0)):
        return False
    if space == "normalized" and np.any(q > 1.05):
        return False
    q = order_corners(q)
    span = np.ptp(q, axis=0)
    area = abs(cv2.contourArea(q.astype(np.float32)))
    if span.min() <= 0 or area < 0.05 * span[0] * span[1] or (space == "pixels" and area < 64):
        return False
    return bool(cv2.isContourConvex(q.astype(np.float32).reshape(-1, 1, 2)))


def warp_quad(img: np.ndarray, quad: np.ndarray, max_long_side: int | None = None) -> np.ndarray:
    """Perspective-correct the area inside ``quad`` (tl, tr, br, bl) to a rectangle."""
    tl, tr, br, bl = quad
    width = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    height = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    limit = max_long_side or capture_settings.capture_max_long_side
    scale = min(1.0, limit / max(width, height, 1))
    w = max(1, int(round(width * scale)))
    h = max(1, int(round(height * scale)))
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    return cv2.warpPerspective(img, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def limit_size(img: np.ndarray, max_long_side: int | None = None) -> np.ndarray:
    limit = max_long_side or capture_settings.capture_max_long_side
    h, w = img.shape[:2]
    s = limit / max(h, w)
    if s >= 1:
        return img
    return cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)


def rotate(img: np.ndarray, degrees: int | None) -> np.ndarray:
    d = (degrees or 0) % 360
    if d == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if d == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if d == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return img


def _stretch(channel: np.ndarray, lo_pct: float = 1.0, hi_pct: float = 99.0) -> np.ndarray:
    lo, hi = np.percentile(channel, (lo_pct, hi_pct))
    if hi - lo < 8:
        return channel
    out = (channel.astype(np.float32) - lo) * (255.0 / (hi - lo))
    return np.clip(out, 0, 255).astype(np.uint8)


def _flatten_background(gray: np.ndarray) -> np.ndarray:
    """Divide by a blurred background estimate: removes shadows and uneven lighting."""
    h, w = gray.shape[:2]
    k = min(255, max(15, (min(h, w) // 20) | 1))  # odd
    bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
    bg = cv2.medianBlur(bg, k)
    return cv2.divide(gray, bg, scale=255)


def apply_filter(img: np.ndarray, name: str) -> np.ndarray:
    """Return the filtered image: BGR for colour filters, single-channel for gray / bw."""
    if name == "original":
        return img
    if name == "gray":
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        return _stretch(g, 0.5, 99.5)
    if name == "bw":
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        flat = _flatten_background(g)
        flat = cv2.GaussianBlur(flat, (3, 3), 0)
        _, bw = cv2.threshold(flat, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        # Otsu on an almost-blank page would split paper noise; keep light pixels white.
        if float(np.std(flat)) < 6:
            bw = np.full_like(flat, 255)
        return bw
    if name == "whiteboard":
        planes = [_flatten_background(c) for c in cv2.split(img)]
        wb = cv2.merge(planes)
        hsv = cv2.cvtColor(wb, cv2.COLOR_BGR2HSV)
        hsv[..., 1] = cv2.convertScaleAbs(hsv[..., 1], alpha=1.6)
        wb = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        return cv2.convertScaleAbs(wb, alpha=1.1, beta=-12)
    # "auto": white balance (per-channel stretch) + local contrast on lightness
    balanced = cv2.merge([_stretch(c) for c in cv2.split(img)])
    lab = cv2.cvtColor(balanced, cv2.COLOR_BGR2LAB)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    lab[..., 0] = clahe.apply(lab[..., 0])
    out = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
    return cv2.addWeighted(out, 1.4, cv2.GaussianBlur(out, (0, 0), 2), -0.4, 0)


def detect_quad(img: np.ndarray) -> tuple[np.ndarray | None, float]:
    """Find the page outline. Returns (corners tl,tr,br,bl in pixels | None, confidence 0..1)."""
    h, w = img.shape[:2]
    s = 640 / max(h, w)
    small = cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA) if s < 1 else img
    s = min(s, 1.0)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    sh, sw = gray.shape
    best: tuple[np.ndarray | None, float] = (None, 0.0)
    v = float(np.median(gray))
    for lo, hi in ((int(max(0, 0.66 * v)), int(min(255, 1.33 * v))), (30, 100), (60, 180)):
        edges = cv2.Canny(gray, lo, max(hi, lo + 10))
        edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
            area = cv2.contourArea(c)
            if area < 0.1 * sw * sh:
                break
            hull = cv2.convexHull(c)
            peri = cv2.arcLength(hull, True)
            approx = None
            for eps in (0.02, 0.03, 0.05):
                a = cv2.approxPolyDP(hull, eps * peri, True)
                if len(a) == 4:
                    approx = a
                    break
            if approx is None:
                continue
            q = order_corners(approx.reshape(4, 2).astype(np.float32))
            conf = min(1.0, cv2.contourArea(q) / (sw * sh) * 1.5)
            if conf > best[1] and cv2.isContourConvex(q.reshape(-1, 1, 2)):
                best = (q / s, conf)
        if best[0] is not None:
            break
    return best


# ---- OCR helpers ----------------------------------------------------------------------------


def _tesseract_cmd() -> str:
    """Path to Tesseract, or 501 with an install hint."""
    return pdfutil.tesseract()


def ocr_available() -> bool:
    return pdfutil.find_binary(settings.tesseract_bin, "tesseract") is not None


def _pytesseract(cmd: str):
    import pytesseract

    pytesseract.pytesseract.tesseract_cmd = cmd
    return pytesseract


def _ocr_error(e: Exception) -> HTTPException:
    msg = str(e)
    if "Failed loading language" in msg or "Error opening data file" in msg:
        return HTTPException(status_code=400, detail="That OCR language is not installed on this server")
    return HTTPException(status_code=500, detail=f"OCR failed: {type(e).__name__}: {msg[:300]}")


def add_text_layer(page: pymupdf.Page, img: np.ndarray, language: str, cmd: str) -> int:
    """OCR ``img`` (which fills ``page``) and write the words as invisible text. Returns word count."""
    pt = _pytesseract(cmd)
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB) if img.ndim == 3 else img
    data = pt.image_to_data(Image.fromarray(rgb), lang=language, output_type=pt.Output.DICT)
    h, w = img.shape[:2]
    sx = page.rect.width / w
    sy = page.rect.height / h
    count = 0
    shape = page.new_shape()
    for i, word in enumerate(data.get("text", [])):
        word = (word or "").strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not word or conf < 0:
            continue
        x, y, bw, bh = (data[k][i] for k in ("left", "top", "width", "height"))
        if bw <= 0 or bh <= 0:
            continue
        size = max(1.0, bh * sy * 0.92)
        origin = pymupdf.Point(x * sx, (y + bh) * sy - bh * sy * 0.12)
        tl = pymupdf.get_text_length(word, fontname="helv", fontsize=size)
        stretch = (bw * sx) / tl if tl > 0 else 1.0
        try:
            shape.insert_text(
                origin, word, fontsize=size, fontname="helv", render_mode=3, morph=(origin, pymupdf.Matrix(stretch, 1))
            )
            count += 1
        except Exception:  # noqa: BLE001 - glyphs outside the base font are skipped
            continue
    shape.commit()
    return count


# ---- PDF building ---------------------------------------------------------------------------

_PAGE_SIZES = {"a4": (595.28, 841.89), "letter": (612.0, 792.0)}


def _encode(img: np.ndarray, quality: int, bilevel: bool = False) -> bytes:
    if bilevel and img.ndim == 2:
        # black & white: a 1-bit PNG is tiny and lossless
        buf = io.BytesIO()
        Image.fromarray(img).convert("1").save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality, cv2.IMWRITE_JPEG_OPTIMIZE, 1])
    if not ok:
        raise HTTPException(status_code=500, detail="Could not encode page image")
    return enc.tobytes()


def page_rect_for(img: np.ndarray, page_size: str) -> tuple[pymupdf.Rect, pymupdf.Rect]:
    """(page rect, image rect) in points."""
    h, w = img.shape[:2]
    if page_size in _PAGE_SIZES:
        pw, ph = _PAGE_SIZES[page_size]
        if w > h:
            pw, ph = ph, pw
        s = min(pw / w, ph / h)
        iw, ih = w * s, h * s
        x0, y0 = (pw - iw) / 2, (ph - ih) / 2
        return pymupdf.Rect(0, 0, pw, ph), pymupdf.Rect(x0, y0, x0 + iw, y0 + ih)
    # fit: the page has the photo's aspect, long side = A4 long side
    s = 841.89 / max(w, h)
    r = pymupdf.Rect(0, 0, w * s, h * s)
    return r, r


def process_page(file_id: str, quad: list[list[float]] | None, space: str, filt: str, rot: int | None) -> np.ndarray:
    img = load_image(file_id)
    h, w = img.shape[:2]
    if quad is not None:
        img = warp_quad(img, to_pixels(quad, space, w, h))
    else:
        img = limit_size(img)
    img = rotate(img, rot)
    return apply_filter(img, filt)


# ---- vCard / business-card parsing ----------------------------------------------------------

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}")
_URL_RE = re.compile(
    r"(?:(?:https?://)?(?:www\.)[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+(?:/[^\s,;]*)?)"
    r"|(?:https?://[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+(?:/[^\s,;]*)?)"
    r"|(?:\b[A-Za-z0-9\-]{2,63}\.(?:com|net|org|io|co|ai|dev|app|biz|info|tech|us|uk|de|fr|es|it|nl|ca|au|in|jo|ae|sa|eu|me)"
    r"(?:\.[a-z]{2})?\b(?:/[^\s,;]*)?)",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?:\+|\b)\d[\d\s().\-/]{5,}\d")
_PHONE_LABELS = [
    ("fax", re.compile(r"\b(fax|f)\s*[:.]", re.I)),
    ("cell", re.compile(r"\b(mob(ile)?|cell|m|gsm|handy)\s*[:.]?", re.I)),
    ("home", re.compile(r"\bhome\b", re.I)),
    ("work", re.compile(r"\b(tel|phone|ph|t|office|direct|work|p)\s*[:.]?", re.I)),
]
_TITLE_WORDS = re.compile(
    r"\b(ceo|cto|cfo|coo|cmo|cio|vp|svp|evp|chief|president|founder|co-founder|cofounder|owner|partner|director|"
    r"manager|head|lead|engineer|developer|designer|architect|consultant|specialist|analyst|officer|executive|"
    r"coordinator|assistant|associate|representative|advisor|adviser|attorney|lawyer|counsel|accountant|agent|"
    r"broker|realtor|scientist|researcher|professor|dr\.?|doctor|nurse|editor|writer|producer|administrator|"
    r"supervisor|technician|sales|marketing|recruiter|strategist|principal|chairman|chairwoman|secretary|"
    r"treasurer|intern|trainer|coach|photographer|artist|chef)\b",
    re.I,
)
_COMPANY_WORDS = re.compile(
    r"\b(inc|inc\.|llc|l\.l\.c\.|ltd|ltd\.|limited|gmbh|ag|corp|corp\.|corporation|co\.|company|group|plc|s\.a\.|"
    r"sa|sarl|bv|b\.v\.|pty|pvt|holdings|technologies|technology|solutions|systems|labs|studio|studios|partners|"
    r"agency|consulting|associates|enterprises|industries|international|bank|university|institute|foundation|"
    r"llp|law|clinic|hospital|media|software|services)\b",
    re.I,
)
_ADDRESS_WORDS = re.compile(
    r"\b(street|st\.?|avenue|ave\.?|road|rd\.?|boulevard|blvd\.?|lane|ln\.?|drive|dr\.?|way|court|ct\.?|place|pl\.?|"
    r"square|sq\.?|suite|ste\.?|floor|fl\.?|building|bldg\.?|p\.?\s?o\.?\s?box|highway|hwy|parkway|pkwy|plaza|"
    r"strasse|straße|str\.|rue|via|calle|avenida|city|district|zip|postcode)\b",
    re.I,
)
_POSTAL_RE = re.compile(r"\b(\d{5}(?:-\d{4})?|[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}|[A-Z]\d[A-Z]\s?\d[A-Z]\d)\b")
_FREE_MAIL = {
    "gmail",
    "yahoo",
    "hotmail",
    "outlook",
    "live",
    "icloud",
    "me",
    "aol",
    "proton",
    "protonmail",
    "gmx",
    "mail",
}


def _clean_line(s: str) -> str:
    s = s.replace("\u2014", "-").replace("\u2013", "-")
    s = re.sub(r"[|•·]+", " ", s)
    return re.sub(r"\s+", " ", s).strip(" \t-_,;:")


def _phone_type(line: str, start: int) -> str:
    prefix = line[:start]
    for kind, rx in _PHONE_LABELS:
        if rx.search(prefix[-14:] if len(prefix) > 14 else prefix):
            return kind
    return "work"


def _format_phone(raw: str) -> str:
    s = re.sub(r"[^\d+()\-\s.]", "", raw).strip()
    return re.sub(r"\s+", " ", s)


def _is_name(line: str) -> bool:
    words = line.split()
    if not 2 <= len(words) <= 4:
        return False
    if any(ch.isdigit() for ch in line) or "@" in line:
        return False
    letters = [w.strip(".,") for w in words]
    if not all(re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ'\-]+\.?", w) for w in letters if w):
        return False
    return all(w[:1].isupper() for w in letters if w)


def parse_business_card(text: str) -> Contact:
    """Heuristic extraction of contact fields from OCR text of a business card."""
    raw_lines = [_clean_line(x) for x in (text or "").splitlines()]
    lines = [x for x in raw_lines if x and len(x) > 1]

    emails: list[str] = []
    websites: list[str] = []
    phones: list[Phone] = []
    used: set[int] = set()

    for i, line in enumerate(lines):
        found = False
        for m in _EMAIL_RE.finditer(line):
            e = m.group(0).strip(".").lower()
            if e not in emails:
                emails.append(e)
            found = True
        no_email = _EMAIL_RE.sub(" ", line)
        for m in _URL_RE.finditer(no_email):
            u = m.group(0).rstrip(".,;")
            if "@" in u:
                continue
            key = re.sub(r"^https?://", "", u.lower()).rstrip("/")
            if key not in {re.sub(r"^https?://", "", w.lower()).rstrip("/") for w in websites}:
                websites.append(u)
            found = True
        for m in _PHONE_RE.finditer(no_email):
            digits = re.sub(r"\D", "", m.group(0))
            if not 7 <= len(digits) <= 15:
                continue
            if _POSTAL_RE.fullmatch(m.group(0).strip()):
                continue
            number = _format_phone(m.group(0))
            if all(re.sub(r"\D", "", p.number) != digits for p in phones):
                phones.append(Phone(type=_phone_type(no_email, m.start()), number=number))  # type: ignore[arg-type]
            found = True
        if found:
            used.add(i)

    # address: lines with street words / postal codes (contiguous block)
    addr_idx = [
        i
        for i, line in enumerate(lines)
        if i not in used and (_ADDRESS_WORDS.search(line) and re.search(r"\d", line) or _POSTAL_RE.search(line))
    ]
    if addr_idx:
        block = [addr_idx[0]]
        for i in addr_idx[1:]:
            if i - block[-1] <= 2:
                block.append(i)
        # a city/country line right after the block (no digits needed)
        nxt = block[-1] + 1
        if nxt < len(lines) and nxt not in used:
            tail = lines[nxt]
            if "," in tail and len(tail.split()) <= 4 and not _TITLE_WORDS.search(tail) and not _is_name(tail):
                block.append(nxt)
        address = ", ".join(lines[i] for i in block)
        used.update(block)
    else:
        address = ""

    title = ""
    company = ""
    for i, line in enumerate(lines):
        if i in used:
            continue
        if not company and _COMPANY_WORDS.search(line):
            company = line
            used.add(i)
        elif not title and _TITLE_WORDS.search(line) and len(line.split()) <= 8:
            title = line
            used.add(i)

    # name: a capitalised 2-4 word line, preferring one that matches the e-mail local part
    local = emails[0].split("@")[0].lower() if emails else ""
    candidates = [i for i, line in enumerate(lines) if i not in used and _is_name(line)]
    name = ""
    if candidates:

        def score(i: int) -> tuple[int, int]:
            parts = [p.lower().strip(".") for p in lines[i].split()]
            hit = sum(1 for p in parts if len(p) > 1 and p in local)
            return (hit, -i)

        best = max(candidates, key=score)
        name = lines[best]
        used.add(best)
    if not name and local and re.fullmatch(r"[a-z]+[._][a-z]+", local):
        name = " ".join(p.capitalize() for p in re.split(r"[._]", local))

    if not company and emails:
        domain = emails[0].split("@")[1].split(".")[0]
        if domain not in _FREE_MAIL:
            company = domain.replace("-", " ").title()
    if not title:
        # an otherwise unused short line just below the name often is the title
        for i, line in enumerate(lines):
            if i not in used and 1 <= len(line.split()) <= 6 and not re.search(r"\d", line) and line != company:
                title = line if _TITLE_WORDS.search(line) else ""
                if title:
                    break

    given, family = "", ""
    if name:
        parts = [p for p in name.split() if p.lower().strip(".") not in {"mr", "mrs", "ms", "dr", "prof"}]
        if parts:
            given = parts[0]
            family = " ".join(parts[1:]) if len(parts) > 1 else ""

    return Contact(
        name=name,
        given_name=given,
        family_name=family,
        title=title,
        company=company,
        phones=phones[:10],
        emails=emails[:10],
        websites=websites[:10],
        address=address[:500],
    )


def _vescape(s: str) -> str:
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", s or "")
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Fold a content line at 75 octets (RFC 2425), never splitting a UTF-8 sequence."""
    out: list[str] = []
    cur = ""
    cur_len = 0
    limit = 75
    for ch in line:
        n = len(ch.encode("utf-8"))
        if cur_len + n > limit:
            out.append(cur)
            cur, cur_len, limit = " ", 1, 75
        cur += ch
        cur_len += n
    out.append(cur)
    return "\r\n".join(out)


def to_vcard(c: Contact) -> str:
    """Serialise a contact as vCard 3.0 (CRLF line endings, escaped, folded)."""
    fn = (
        c.name
        or " ".join(x for x in (c.given_name, c.family_name) if x)
        or c.company
        or (c.emails[0] if c.emails else "Contact")
    )
    given = c.given_name
    family = c.family_name
    if not (given or family) and c.name:
        parts = c.name.split()
        given, family = parts[0], " ".join(parts[1:])
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"N:{_vescape(family)};{_vescape(given)};;;", f"FN:{_vescape(fn)}"]
    if c.company:
        lines.append(f"ORG:{_vescape(c.company)}")
    if c.title:
        lines.append(f"TITLE:{_vescape(c.title)}")
    tel_types = {"work": "WORK,VOICE", "cell": "CELL,VOICE", "fax": "WORK,FAX", "home": "HOME,VOICE", "other": "VOICE"}
    for p in c.phones:
        # Keep only dial characters; whitespace (incl. CR/LF from edited fields) collapses to one space.
        num = " ".join(re.sub(r"[^\d+()\-\s.]", "", p.number).split())
        if num:
            lines.append(f"TEL;TYPE={tel_types.get(p.type, 'VOICE')}:{num}")
    for e in c.emails:
        if _EMAIL_RE.fullmatch(e.strip()):
            lines.append(f"EMAIL;TYPE=INTERNET,WORK:{_vescape(e.strip())}")
    for u in c.websites:
        u = u.strip()
        if not u:
            continue
        if not re.match(r"^https?://", u, re.I):
            u = "https://" + u
        lines.append(f"URL:{_vescape(u)}")
    if c.address:
        lines.append(f"ADR;TYPE=WORK:;;{_vescape(c.address)};;;;")
        lines.append(f"LABEL;TYPE=WORK:{_vescape(c.address)}")
    if c.note:
        lines.append(f"NOTE:{_vescape(c.note)}")
    lines.append("END:VCARD")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"


def _save_vcard(c: Contact) -> Any:
    base = sanitize_filename(c.name or c.company or "contact", "contact")
    base = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", base)[:80] or "contact"
    return store.save_bytes(to_vcard(c).encode("utf-8"), f"{base}.vcf", "text/vcard")


# ---- endpoints ------------------------------------------------------------------------------


@router.get("/status")
def status():
    """Optional engines available to the capture flow."""
    return {
        "ocr": ocr_available(),
        "max_pages": capture_settings.capture_max_pages,
        "filters": ["original", "auto", "gray", "bw", "whiteboard"],
    }


@router.post("/detect")
def detect(req: DetectRequest):
    """Detect the page outline in an uploaded photo (normalised corners tl, tr, br, bl)."""
    img = load_image(req.file_id)
    h, w = img.shape[:2]
    quad, conf = detect_quad(img)
    corners = None
    if quad is not None:
        corners = [[round(float(x) / w, 5), round(float(y) / h, 5)] for x, y in quad]
    return {"corners": corners, "confidence": round(conf, 3), "width": w, "height": h}


def _check_ocr_languages(cmd: str, language: str) -> None:
    """400 when a requested Tesseract language is not installed (checked before queueing)."""
    try:
        have = set(_pytesseract(cmd).get_languages(config=""))
    except Exception:  # noqa: BLE001 - old Tesseract without --list-langs: let OCR report it
        return
    missing = [x for x in language.split("+") if x not in have]
    if missing and have:
        raise HTTPException(
            status_code=400,
            detail=f"OCR language not installed on this server: {', '.join(missing)}. "
            f"Available: {', '.join(sorted(have - {'osd'})) or 'none'}",
        )


@router.post("/finalize", response_model=JobOut)
def finalize(req: FinalizeRequest):
    """Warp, filter and assemble captured photos into one PDF (optionally OCR'd)."""
    for fid in req.images:
        store.get(fid)  # 404 early, before queueing
    for i, quad in enumerate(req.corners or []):
        if quad is not None and not _shape_ok(quad, req.corners_space):
            raise HTTPException(status_code=400, detail=f"Page {i + 1}: corners must form a convex four-sided area")
    warnings: list[str] = []
    tess: str | None = None
    if req.ocr:
        if ocr_available():
            tess = _tesseract_cmd()
            _check_ocr_languages(tess, req.language)
        else:
            warnings.append(
                "OCR skipped: Tesseract is not installed on this server, so the PDF is not searchable. "
                "Use the Docker image or set FOLIO_TESSERACT_BIN."
            )
    name = sanitize_filename(req.name or "Scan", "Scan")
    name = re.sub(r"\.pdf$", "", name, flags=re.I)[:100] + ".pdf"

    def work(progress: ProgressFn) -> ToolResult:
        doc = pymupdf.open()
        words = 0
        ocr_pages = 0
        n = len(req.images)
        try:
            for i, fid in enumerate(req.images):
                progress(0.05 + 0.85 * i / n, f"Processing page {i + 1} of {n}")
                quad = req.corners[i] if req.corners else None
                filt = (req.filters[i] if req.filters else None) or req.filter
                rot = req.rotations[i] if req.rotations else None
                img = process_page(fid, quad, req.corners_space, filt, rot)
                page_rect, img_rect = page_rect_for(img, req.page_size)
                page = doc.new_page(width=page_rect.width, height=page_rect.height)
                page.insert_image(img_rect, stream=_encode(img, capture_settings.capture_jpeg_quality, filt == "bw"))
                if tess:
                    try:
                        words += _ocr_into_rect(page, img, img_rect, req.language, tess)
                        ocr_pages += 1
                    except Exception as e:  # noqa: BLE001 - keep the scan, report the OCR problem
                        warnings.append(f"OCR failed on page {i + 1}: {_ocr_error(e).detail}")
            doc.set_metadata({"title": name[:-4], "creator": "AM PDF Editor camera scan", "producer": "AM PDF Editor"})
            progress(0.95, "Saving")
            out = save_doc(doc, name)
        finally:
            doc.close()
        data = {"pages": n, "ocr": ocr_pages > 0, "words": words, "filter": req.filter, "page_size": req.page_size}
        return ToolResult(outputs=[file_out(out, page_count=n)], data=data, warnings=warnings)

    return jobs.submit(work)


def _ocr_into_rect(page: pymupdf.Page, img: np.ndarray, rect: pymupdf.Rect, language: str, cmd: str) -> int:
    """Add the invisible OCR text for ``img`` drawn at ``rect`` on ``page``."""
    if rect == page.rect:
        return add_text_layer(page, img, language, cmd)
    tmp = pymupdf.open()
    try:
        tp = tmp.new_page(width=rect.width, height=rect.height)
        n = add_text_layer(tp, img, language, cmd)
        page.show_pdf_page(rect, tmp, 0)
    finally:
        tmp.close()
    return n


@router.post("/business-card", response_model=ToolResult)
def business_card(req: BusinessCardRequest):
    """OCR a business card photo and extract a contact (JSON + vCard 3.0 file)."""
    cmd = _tesseract_cmd()  # 501 with an install hint when missing
    img = load_image(req.file_id)
    h, w = img.shape[:2]
    if req.corners is not None:
        img = warp_quad(img, to_pixels(req.corners, req.corners_space, w, h), 2400)
    else:
        quad, conf = detect_quad(img)
        if quad is not None and conf > 0.25:
            img = warp_quad(img, quad, 2400)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if max(gray.shape) < 1400:  # Tesseract likes ~300 dpi text
        f = 1400 / max(gray.shape)
        gray = cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
    gray = _stretch(_flatten_background(gray), 0.5, 99.5)
    pt = _pytesseract(cmd)
    try:
        text = pt.image_to_string(Image.fromarray(gray), lang=req.language, config="--psm 4")
        if len(text.strip()) < 8:
            text = pt.image_to_string(Image.fromarray(gray), lang=req.language, config="--psm 11")
    except Exception as e:  # noqa: BLE001
        raise _ocr_error(e) from e
    contact = parse_business_card(text)
    sf = _save_vcard(contact)
    warnings = (
        []
        if (contact.name or contact.emails or contact.phones)
        else ["Little text was recognised. Retake the photo in good light, filling the frame with the card."]
    )
    return ToolResult(
        outputs=[file_out(sf)],
        data={"contact": contact.model_dump(), "text": text[:5000], "vcard": to_vcard(contact)},
        warnings=warnings,
    )


@router.post("/vcard", response_model=ToolResult)
def vcard(req: VCardRequest):
    """Build a .vcf from (edited) contact fields."""
    c = req.contact
    if not (c.name or c.given_name or c.family_name or c.company or c.emails or c.phones):
        raise HTTPException(status_code=400, detail="Add at least a name, company, e-mail or phone number")
    sf = _save_vcard(c)
    return ToolResult(outputs=[file_out(sf)], data={"vcard": to_vcard(c)})


__all__ = [
    "apply_filter",
    "detect_quad",
    "order_corners",
    "parse_business_card",
    "router",
    "to_vcard",
    "warp_quad",
]
