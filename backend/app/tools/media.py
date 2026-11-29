"""Rich media: embed or link video and audio, list, extract, re-configure and remove multimedia.

How a PDF carries multimedia (ISO 32000-2 13.6/13.7, Adobe Extension Level 3):

* **RichMedia annotations** (``/Subtype /RichMedia``) are what Acrobat's "Add Video/Sound" tools
  write. ``/RichMediaContent`` holds an ``/Assets`` name tree (name -> ``/Filespec`` whose ``/EF``
  points at the embedded media stream, or a URL filespec ``/FS /URL``), ``/Configurations`` (each
  with ``/Instances`` pointing at one asset, ``/Subtype /Video`` or ``/Sound``) and ``/Views``.
  ``/RichMediaSettings`` decides when the player starts and stops (``/Activation /Condition``
  ``/XA`` click, ``/PO`` page open, ``/PV`` page visible; ``/Deactivation`` ``/XD`` click,
  ``/PC`` page close, ``/PI`` page invisible) and how it is shown (``/Presentation /Style``
  ``/Embedded`` in the annotation rectangle or ``/Windowed`` in a floating window, ``/Toolbar``).
  Playback flags (autoplay, loop, volume, controls) go into the instance's ``/Params /FlashVars``,
  the query-string convention Acrobat's player reads.
* **Screen annotations** (``/Subtype /Screen``) with a ``/Rendition`` action are the PDF 1.5
  multimedia model. We optionally add one as a legacy fallback: a ``/MediaClip`` whose ``/D`` is
  the same file spec, played by a ``/Rendition`` action on click (``/A``) or a page trigger
  (``/AA /PO`` or ``/PV``) and stopped by ``/AA /PC`` or ``/PI``.
* **Movie** and **Sound** annotations are PDF 1.2 relics; we list, extract and remove them.

Every annotation gets a normal appearance stream (``/AP /N``) that shows the poster image, which is
also all that pdf.js (and therefore Folio's own viewer) will display: it does not play media.
All writes go through pikepdf (qpdf), so the rest of the document is copied through untouched.
"""

from __future__ import annotations

import io
import math
import struct
import tempfile
import uuid
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlparse

import pikepdf
from fastapi import APIRouter, Depends, HTTPException, Query
from pikepdf import Array, Dictionary, Name
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..auth import Principal, get_principal
from ..config import settings
from ..pdfutil import file_out, find_binary, require_pdf, run, with_suffix
from ..schemas import ToolResult
from ..storage import StoredFile, sanitize_filename, store

router = APIRouter(prefix="/api/media", tags=["media"])

# ---- plan metadata (merged into app.plans by routers.register_all) --------------------------

TOOL_TIERS: dict[str, str] = {
    "embed-media": "pro",
    "link-media": "pro",
    "list-media": "pro",
    "remove-media": "pro",
    "extract-media": "pro",
    "media-settings": "pro",
    "media-poster": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "embed-media": "Embedding video and audio",
    "link-media": "Linking streaming media",
    "list-media": "Listing multimedia",
    "remove-media": "Removing multimedia",
    "extract-media": "Extracting embedded media",
    "media-settings": "Media playback settings",
    "media-poster": "Media poster images",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/media/embed"): "embed-media",
    ("POST", "/api/media/link"): "link-media",
    ("POST", "/api/media/list"): "list-media",
    ("GET", "/api/media/{file_id}"): "list-media",
    ("POST", "/api/media/remove"): "remove-media",
    ("POST", "/api/media/extract"): "extract-media",
    ("POST", "/api/media/settings"): "media-settings",
    ("POST", "/api/media/poster"): "media-poster",
}
NON_TASK_TOOLS: set[str] = {"list-media"}
FEATURES: dict[str, list[str]] = {
    "pro": ["Rich media: embed or stream video and audio with posters and playback settings"],
}

VIEWER_NOTE = (
    "Folio's built-in viewer (pdf.js) shows the poster image but does not play RichMedia or Screen "
    "media. Open the PDF in Adobe Acrobat or Acrobat Reader to play it."
)


class MediaSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    ffmpeg_bin: str = ""


media_settings = MediaSettings()

# extension -> (kind, MIME type, container family for the magic check)
MEDIA_TYPES: dict[str, tuple[str, str, str]] = {
    ".mp4": ("video", "video/mp4", "isobmff"),
    ".m4v": ("video", "video/x-m4v", "isobmff"),
    ".mov": ("video", "video/quicktime", "isobmff"),
    ".webm": ("video", "video/webm", "webm"),
    ".mp3": ("audio", "audio/mpeg", "mp3"),
    ".m4a": ("audio", "audio/mp4", "isobmff"),
    ".wav": ("audio", "audio/wav", "wav"),
}
AUDIO_MIME_FOR = {".webm": "audio/webm", ".mp4": "audio/mp4"}

Kind = Literal["auto", "video", "audio"]
Activation = Literal["click", "page-open", "page-visible"]
Deactivation = Literal["click", "page-close", "page-invisible"]
PosterMode = Literal["auto", "auto-placeholder", "frame", "none"]

ACTIVATION_CODES = {"click": "/XA", "page-open": "/PO", "page-visible": "/PV"}
DEACTIVATION_CODES = {"click": "/XD", "page-close": "/PC", "page-invisible": "/PI"}
ACTIVATION_NAMES = {v: k for k, v in ACTIVATION_CODES.items()}
DEACTIVATION_NAMES = {v: k for k, v in DEACTIVATION_CODES.items()}
MEDIA_SUBTYPES = ("/RichMedia", "/Screen", "/Movie", "/Sound")
FALLBACK_SUFFIX = "-fallback"


# ---- small helpers ---------------------------------------------------------------------------


def _str(v: Any) -> str:
    try:
        return str(v) if v is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _num(v: Any, default: float | None = None) -> float | None:
    try:
        return float(v)
    except Exception:  # noqa: BLE001
        return default


def _bool(v: Any) -> bool | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("true", "1", "yes", "on"):
        return True
    if s in ("false", "0", "no", "off"):
        return False
    return None


def _xref(obj: Any) -> int:
    try:
        return obj.objgen[0] if obj.is_indirect else 0
    except Exception:  # noqa: BLE001
        return 0


def parse_rect(value: Any) -> list[float] | None:
    """``"72, 100, 372, 269"`` or ``[72, 100, 372, 269]`` -> four floats (None when absent)."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        parts = [p for p in value.replace(";", ",").replace(" ", ",").split(",") if p.strip()]
    else:
        parts = list(value)
    try:
        nums = [float(p) for p in parts]
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=422, detail="rect must be four numbers: x0, y0, x1, y1") from e
    if len(nums) != 4 or not all(math.isfinite(n) for n in nums):
        raise HTTPException(status_code=422, detail="rect must be four numbers: x0, y0, x1, y1")
    x0, y0, x1, y1 = nums
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def parse_xrefs(value: Any) -> list[int]:
    """``"12, 15"`` / ``[12, 15]`` / ``12`` -> ``[12, 15]``."""
    if value is None or value == "":
        return []
    if isinstance(value, int | float):
        items: list[Any] = [value]
    elif isinstance(value, str):
        items = [p for p in value.replace(";", ",").replace(" ", ",").split(",") if p.strip()]
    else:
        items = list(value)
    out: list[int] = []
    for it in items:
        try:
            n = int(str(it).strip())
        except ValueError as e:
            raise HTTPException(status_code=422, detail=f"Invalid xref {it!r}") from e
        if n <= 0:
            raise HTTPException(status_code=422, detail=f"Invalid xref {it!r}")
        if n not in out:
            out.append(n)
    return out


def _pdf_date(dt: datetime | None = None) -> str:
    now = (dt or datetime.now()).astimezone()
    off = now.utcoffset() or timedelta()
    sign = "-" if off < timedelta() else "+"
    off = abs(off)
    return now.strftime("D:%Y%m%d%H%M%S") + f"{sign}{off.seconds // 3600:02d}'{(off.seconds // 60) % 60:02d}'"


def media_file_limit(principal: Principal) -> int:
    """Largest media file (bytes) this caller may embed: the plan's per-file cap within the server cap."""
    cap = settings.max_upload_bytes
    if settings.billing_enabled:
        from .. import plans

        cap = min(cap, plans.limits_for(principal.tier)["max_file_mb"] * 1024 * 1024)
    return cap


# ---- media validation --------------------------------------------------------------------------


def sniff_family(head: bytes) -> str | None:
    """Container family from the leading bytes: isobmff (MP4/MOV/M4A), webm, mp3, wav."""
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if len(head) >= 8 and head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        return "isobmff"
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "mp3"
    return None


def validate_media(name: str, head: bytes, kind: str, allow_unverified: bool) -> tuple[str, str, list[str]]:
    """Check extension + magic bytes. Returns (kind, mime, warnings)."""
    ext = Path(name).suffix.lower()
    if ext not in MEDIA_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"{name}: unsupported media type. Use MP4, M4V, MOV, WebM (video) or MP3, M4A, WAV (audio).",
        )
    ext_kind, mime, family = MEDIA_TYPES[ext]
    warnings: list[str] = []
    found = sniff_family(head)
    if found != family:
        if found is not None:
            raise HTTPException(
                status_code=400,
                detail=f"{name} has a {ext} extension but its contents look like a {found} file; rename it correctly.",
            )
        if not allow_unverified:
            raise HTTPException(
                status_code=400,
                detail=f"{name} does not look like a valid {ext} file (unrecognised header). "
                "Set allow_unverified to embed it anyway.",
            )
        warnings.append(f"{name}: the file header was not recognised as {ext}; it was embedded unverified.")
    final_kind = ext_kind if kind == "auto" else kind
    if final_kind == "audio" and ext_kind == "video":
        mime = AUDIO_MIME_FOR.get(ext, mime)
        if ext in (".mov", ".m4v"):
            warnings.append(f"{name} is a video container; it will be played as audio only.")
    if final_kind == "video" and ext_kind == "audio":
        raise HTTPException(status_code=400, detail=f"{name} is an audio file and cannot be embedded as video")
    return final_kind, mime, warnings


def kind_from_url(url: str, kind: str) -> tuple[str, str]:
    """Guess (kind, mime) of a linked stream from its URL path."""
    ext = Path(unquote(urlparse(url).path)).suffix.lower()
    ext_kind, mime, _ = MEDIA_TYPES.get(ext, ("video", "", ""))
    if ext == ".m3u8":
        ext_kind, mime = "video", "application/vnd.apple.mpegurl"
    final = ext_kind if kind == "auto" else kind
    if final == "audio" and ext_kind == "video":
        mime = AUDIO_MIME_FOR.get(ext, mime) if mime else ""
    return final, mime or ("audio/mpeg" if final == "audio" else "video/mp4")


# ---- PDF access -----------------------------------------------------------------------------


def open_pike(file_id: str, password: str | None) -> tuple[pikepdf.Pdf, StoredFile]:
    sf = require_pdf(file_id)
    try:
        return pikepdf.open(sf.fs_path, password=password or ""), sf
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except pikepdf.PdfError as e:
        raise HTTPException(status_code=400, detail=f"Could not open {sf.name}: {e}") from e


def mark_extension(pdf: pikepdf.Pdf) -> None:
    """Declare Adobe Extension Level 3 (RichMedia) in the catalog for PDF 1.7 files."""
    try:
        if float(pdf.pdf_version) >= 2.0:
            return
    except ValueError:
        pass
    ext = pdf.Root.get("/Extensions")
    if not isinstance(ext, Dictionary):
        ext = Dictionary()
        pdf.Root.Extensions = ext
    adbe = ext.get("/ADBE")
    if isinstance(adbe, Dictionary) and int(_num(adbe.get("/ExtensionLevel"), 0) or 0) >= 3:
        return
    ext.ADBE = Dictionary(Type=Name.DeveloperExtensions, BaseVersion=Name("/1.7"), ExtensionLevel=3)


def save_pike(pdf: pikepdf.Pdf, name: str, warnings: list[str]) -> StoredFile:
    """Save into the store (PDF 1.7 minimum for RichMedia), keeping encryption when possible."""
    file_id, path = store.output_path(name)
    kwargs: dict[str, Any] = {"min_version": "1.7", "object_stream_mode": pikepdf.ObjectStreamMode.generate}
    if pdf.is_encrypted:
        try:
            pdf.save(path, encryption=True, **kwargs)
            return store.register_output(file_id, path, "application/pdf")
        except Exception:  # noqa: BLE001 - fall back to an unencrypted copy
            warnings.append("The original encryption could not be kept; the output is not password protected.")
    pdf.save(path, **kwargs)
    return store.register_output(file_id, path, "application/pdf")


def _inherited(page: Dictionary, key: str) -> Any:
    node: Any = page
    for _ in range(64):
        if node is None or not isinstance(node, Dictionary):
            return None
        v = node.get(key)
        if v is not None:
            return v
        node = node.get("/Parent")
    return None


class PageGeom:
    """Displayed (rotated, cropbox-relative, top-left origin) <-> PDF user space for one page.

    Rects in this API use the same convention as the rest of Folio: points, origin at the top-left
    of the page as displayed. The unrotated frame is the cropbox with y flipped, and ``/Rotate``
    turns the page clockwise for display.
    """

    def __init__(self, page: Dictionary) -> None:
        box = _inherited(page, "/CropBox") or _inherited(page, "/MediaBox") or [0, 0, 612, 792]
        x0, y0, x1, y1 = (float(v) for v in list(box)[:4])
        self.llx, self.lly, self.urx, self.ury = min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)
        self.w, self.h = self.urx - self.llx, self.ury - self.lly
        self.rotation = int(_num(_inherited(page, "/Rotate"), 0) or 0) % 360
        if self.rotation % 90:
            self.rotation = 0

    @property
    def display_size(self) -> tuple[float, float]:
        return (self.h, self.w) if self.rotation in (90, 270) else (self.w, self.h)

    def _d2u(self, dx: float, dy: float) -> tuple[float, float]:
        r, w, h = self.rotation, self.w, self.h
        if r == 90:
            return dy, h - dx
        if r == 180:
            return w - dx, h - dy
        if r == 270:
            return w - dy, dx
        return dx, dy

    def _u2d(self, ux: float, uy: float) -> tuple[float, float]:
        r, w, h = self.rotation, self.w, self.h
        if r == 90:
            return h - uy, ux
        if r == 180:
            return w - ux, h - uy
        if r == 270:
            return uy, w - ux
        return ux, uy

    def to_pdf(self, rect: list[float]) -> list[float]:
        pts = [self._d2u(rect[0], rect[1]), self._d2u(rect[2], rect[3])]
        xs = [self.llx + p[0] for p in pts]
        ys = [self.ury - p[1] for p in pts]
        return [min(xs), min(ys), max(xs), max(ys)]

    def to_display(self, rect: list[float]) -> list[float]:
        pts = [self._u2d(rect[0] - self.llx, self.ury - rect[1]), self._u2d(rect[2] - self.llx, self.ury - rect[3])]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]


def _page(pdf: pikepdf.Pdf, page: int) -> Dictionary:
    if page < 1 or page > len(pdf.pages):
        raise HTTPException(status_code=404, detail=f"Page {page} out of range (1-{len(pdf.pages)})")
    return pdf.pages[page - 1].obj


def placement_rect(
    geom: PageGeom, rect: list[float] | None, kind: str, warnings: list[str] | None = None
) -> list[float]:
    """Validated displayed rect; defaults to a centred 16:9 (video) or 4:1 (audio) box.

    A rect that runs past the page edge is clipped to the page (with a warning), so the
    annotation can never be larger than the page it sits on.
    """
    dw, dh = geom.display_size
    if rect is None:
        w = dw * (0.6 if kind == "video" else 0.5)
        h = w * (9 / 16 if kind == "video" else 0.25)
        x0, y0 = (dw - w) / 2, (dh - h) / 2
        return [x0, y0, x0 + w, y0 + h]
    x0, y0, x1, y1 = rect
    if x1 - x0 < 8 or y1 - y0 < 8:
        raise HTTPException(status_code=422, detail="rect is too small (at least 8 x 8 points)")
    if x1 <= 0 or y1 <= 0 or x0 >= dw or y0 >= dh:
        raise HTTPException(status_code=422, detail=f"rect lies outside the page ({dw:.0f} x {dh:.0f} points)")
    clipped = [max(0.0, x0), max(0.0, y0), min(dw, x1), min(dh, y1)]
    if clipped != [x0, y0, x1, y1]:
        if clipped[2] - clipped[0] < 8 or clipped[3] - clipped[1] < 8:
            raise HTTPException(
                status_code=422, detail="rect barely overlaps the page (at least 8 x 8 points must be on it)"
            )
        if warnings is not None:
            warnings.append(
                f"The media rectangle ran past the page edge and was clipped to the page ({dw:.0f} x {dh:.0f} points)."
            )
    return clipped


# ---- posters -----------------------------------------------------------------------------------


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for name in ("DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf", "LiberationSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def placeholder_poster(width_pt: float, height_pt: float, kind: str, title: str | None) -> Image.Image:
    """A play-button poster at 2x the annotation size: dark gradient, round play button, title.

    Audio posters get an equaliser motif so they read as sound at a glance.
    """
    aspect = max(width_pt, 1) / max(height_pt, 1)
    w = int(max(320, min(1280, round(width_pt * 2))))
    h = int(max(64, min(1280, round(w / aspect))))
    img = Image.new("RGB", (w, h))
    top, bottom = (38, 44, 58), (12, 14, 20)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(h - 1, 1)
        draw.line([(0, y), (w, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=True)))
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    if kind == "audio":
        bars = 28
        gap = w / (bars * 2 + 1)
        for i in range(bars):
            amp = 0.25 + 0.6 * abs(math.sin(i * 0.9) * math.cos(i * 0.37))
            bh = h * 0.55 * amp
            x = gap + i * 2 * gap
            od.rectangle([x, (h - bh) / 2, x + gap, (h + bh) / 2], fill=(110, 140, 255, 90))
    r = max(14, min(w, h) * 0.2)
    cx, cy = w / 2, h / 2
    od.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, 235))
    tr = r * 0.48
    od.polygon(
        [(cx - tr * 0.6, cy - tr), (cx - tr * 0.6, cy + tr), (cx + tr * 1.0, cy)],
        fill=(20, 24, 32, 255),
    )
    label = "AUDIO" if kind == "audio" else "VIDEO"
    fs = max(11, round(h * 0.06))
    od.text((fs, fs * 0.8), label, font=_font(fs), fill=(255, 255, 255, 150))
    if title:
        tsize = max(12, round(h * 0.075))
        tf = _font(tsize)
        text, cut = title.strip(), False
        while text and od.textlength(text + ("…" if cut else ""), font=tf) > w - 2 * fs:
            text, cut = text[:-1].rstrip(), True
        if text:
            od.text((fs, h - fs * 0.8 - tsize), text + ("…" if cut else ""), font=tf, fill=(255, 255, 255, 230))
    img.paste(overlay, (0, 0), overlay)
    return img


def png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def ffmpeg_bin() -> str | None:
    return find_binary(media_settings.ffmpeg_bin, "ffmpeg")


def ffmpeg_frame(media_path: Path, time_s: float) -> Image.Image | None:
    """Grab one video frame with ffmpeg (None when ffmpeg is absent or the grab fails)."""
    exe = ffmpeg_bin()
    if not exe:
        return None
    with tempfile.TemporaryDirectory(prefix="folio-media-") as td:
        out = Path(td) / "frame.png"
        for t in (time_s, 0.0):
            cmd = [exe, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", str(media_path),
                   "-frames:v", "1", "-f", "image2", str(out)]
            try:
                proc = run(cmd, timeout=60)
            except (HTTPException, OSError):  # timed out or could not start: fall back to a placeholder
                return None
            if proc.returncode == 0 and out.exists() and out.stat().st_size > 0:
                with Image.open(out) as im:
                    im.load()
                    return im.copy()
    return None


def load_image(file_id: str) -> Image.Image:
    sf = store.get(file_id)
    try:
        with Image.open(sf.fs_path) as im:
            im.load()
            return im.copy()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"{sf.name} is not a readable image") from e


def _image_xobject(pdf: pikepdf.Pdf, img: Image.Image, lossless: bool) -> pikepdf.Stream:
    """Image XObject from a Pillow image (alpha composited on black, max 1600 px)."""
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (0, 0, 0))
        bg.paste(img, (0, 0), img)
        img = bg
    else:
        img = img.convert("RGB")
    if max(img.size) > 1600:
        img.thumbnail((1600, 1600))
    w, h = img.size
    if lossless:
        data, filt = zlib.compress(img.tobytes(), 9), Name.FlateDecode
    else:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88, optimize=True)
        data, filt = buf.getvalue(), Name.DCTDecode
    return pikepdf.Stream(
        pdf, data, Type=Name.XObject, Subtype=Name.Image, Width=w, Height=h,
        ColorSpace=Name.DeviceRGB, BitsPerComponent=8, Filter=filt,
    )


def _f(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".") or "0"


def poster_form(
    pdf: pikepdf.Pdf, disp_w: float, disp_h: float, rotation: int, image: pikepdf.Stream | None
) -> pikepdf.Stream:
    """Normal appearance: black letterbox with the poster image fitted in, upright on rotated pages.

    The form is drawn in displayed orientation (BBox = displayed size); its ``/Matrix`` rotates it
    by the page's ``/Rotate`` so it stays upright once the viewer turns the page.
    """
    ops = [f"q 0 0 0 rg 0 0 {_f(disp_w)} {_f(disp_h)} re f Q"]
    resources = Dictionary()
    if image is not None:
        iw, ih = int(image.Width), int(image.Height)
        s = min(disp_w / iw, disp_h / ih)
        dw, dh = iw * s, ih * s
        x, y = (disp_w - dw) / 2, (disp_h - dh) / 2
        ops.append(f"q {_f(dw)} 0 0 {_f(dh)} {_f(x)} {_f(y)} cm /Im0 Do Q")
        resources.XObject = Dictionary(Im0=image)
    else:  # vector play triangle
        r = min(disp_w, disp_h) * 0.18
        cx, cy = disp_w / 2, disp_h / 2
        ops.append(
            f"q 1 1 1 rg {_f(cx - r * 0.6)} {_f(cy - r)} m {_f(cx - r * 0.6)} {_f(cy + r)} l "
            f"{_f(cx + r)} {_f(cy)} l h f Q"
        )
    ops.append(f"q 0.5 0.5 0.5 RG 0.5 w 0.25 0.25 {_f(disp_w - 0.5)} {_f(disp_h - 0.5)} re S Q")
    a = math.radians(rotation)
    c, s_ = round(math.cos(a)), round(math.sin(a))
    return pikepdf.Stream(
        pdf, "\n".join(ops).encode(), Type=Name.XObject, Subtype=Name.Form,
        BBox=[0, 0, disp_w, disp_h], Matrix=[c, s_, -s_, c, 0, 0], Resources=resources,
    )


def build_poster(
    pdf: pikepdf.Pdf,
    geom: PageGeom,
    disp_rect: list[float],
    *,
    kind: str,
    title: str | None,
    poster: Any,
    poster_image_file_id: str | None,
    poster_time_s: float,
    media_path: Path | None,
    warnings: list[str],
) -> tuple[pikepdf.Stream, dict[str, Any]]:
    """Resolve the requested poster into an appearance form. Returns (form, info for the response)."""
    dw, dh = disp_rect[2] - disp_rect[0], disp_rect[3] - disp_rect[1]
    image_id = poster_image_file_id or (poster.image_file_id if isinstance(poster, PosterSpec) else None)
    mode = poster if isinstance(poster, str) else ("image" if image_id else "auto")
    info: dict[str, Any] = {"poster": mode}
    img: Image.Image | None = None
    lossless = False
    if image_id:
        img = load_image(image_id)
        info["poster"] = "image"
    elif mode in ("auto", "frame"):
        if kind == "video" and media_path is not None:
            img = ffmpeg_frame(media_path, poster_time_s)
            if img is not None:
                info["poster"] = "frame"
                info["poster_time_s"] = poster_time_s
        if img is None:
            if mode == "frame":
                if kind != "video":
                    warnings.append("Audio has no video frame to use; a placeholder poster was generated.")
                elif not ffmpeg_bin():
                    warnings.append(
                        "Extracting a poster frame needs ffmpeg (install it and set FOLIO_FFMPEG_BIN); "
                        "a placeholder poster was generated instead."
                    )
                elif media_path is None:
                    warnings.append("The media is not embedded, so no frame could be taken; a placeholder was used.")
                else:
                    warnings.append("ffmpeg could not read a frame from the media; a placeholder poster was used.")
            img, lossless = placeholder_poster(dw, dh, kind, title), True
            info["poster"] = "placeholder"
    elif mode == "auto-placeholder":
        img, lossless = placeholder_poster(dw, dh, kind, title), True
        info["poster"] = "placeholder"
    xobj = _image_xobject(pdf, img, lossless) if img is not None else None
    if xobj is not None:
        info["poster_size"] = [int(xobj.Width), int(xobj.Height)]
    return poster_form(pdf, dw, dh, geom.rotation, xobj), info


# ---- building annotations -----------------------------------------------------------------------


def embedded_filespec(pdf: pikepdf.Pdf, data: bytes, name: str, mime: str, desc: str | None) -> Dictionary:
    """``/Filespec`` with an ``/EmbeddedFile`` stream (MIME in /Subtype, /Params /Size /CheckSum)."""
    import hashlib

    now = _pdf_date()
    ef = pikepdf.Stream(pdf, data)
    ef.Type = Name.EmbeddedFile
    ef.Subtype = Name("/" + mime)
    ef.Params = Dictionary(
        Size=len(data), CheckSum=pikepdf.String(hashlib.md5(data).digest()),  # noqa: S324 - spec mandates MD5
        CreationDate=pikepdf.String(now), ModDate=pikepdf.String(now),
    )
    ef_ref = pdf.make_indirect(ef)
    spec = Dictionary(
        Type=Name.Filespec, F=pikepdf.String(name), UF=pikepdf.String(name),
        EF=Dictionary(F=ef_ref, UF=ef_ref), Desc=pikepdf.String(desc or name),
    )
    return pdf.make_indirect(spec)


def url_filespec(pdf: pikepdf.Pdf, url: str) -> Dictionary:
    return pdf.make_indirect(Dictionary(Type=Name.Filespec, FS=Name.URL, F=pikepdf.String(url), UF=pikepdf.String(url)))


class Playback(BaseModel):
    """Resolved playback settings for one media annotation."""

    activation: Activation = "click"
    deactivation: Deactivation = "page-close"
    controls: bool = True
    autoplay: bool = False
    loop: bool = False
    volume: int = 100
    floating_window: bool = False
    window_width: float = 640
    window_height: float = 360


def flashvars(asset_name: str, pb: Playback, extra: dict[str, str] | None = None) -> str:
    vals = dict(extra or {})
    vals.update({
        "source": asset_name,
        "autoPlay": "true" if pb.autoplay else "false",
        "loop": "true" if pb.loop else "false",
        "volume": _f(pb.volume / 100),
        "controls": "true" if pb.controls else "false",
    })
    return urlencode(vals, quote_via=quote)


def presentation(pb: Playback) -> Dictionary:
    pres = Dictionary(
        Type=Name.RichMediaPresentation,
        Style=Name.Windowed if pb.floating_window else Name.Embedded,
        Toolbar=pb.controls, NavigationPane=False, Transparent=False, PassContextClick=False,
    )
    if pb.floating_window:
        ww, wh = float(pb.window_width), float(pb.window_height)
        pres.Window = Dictionary(
            Type=Name.RichMediaWindow,
            Width=Dictionary(Default=ww, Max=ww, Min=ww),
            Height=Dictionary(Default=wh, Max=wh, Min=wh),
            Position=Dictionary(
                Type=Name.RichMediaPosition, HAlign=Name.Center, VAlign=Name.Center, HOffset=0, VOffset=0
            ),
        )
    return pres


def apply_richmedia_settings(annot: Dictionary, pb: Playback) -> None:
    """(Re)write ``/RichMediaSettings`` and the instance FlashVars from ``pb``."""
    content = annot.get("/RichMediaContent")
    configs = content.get("/Configurations") if isinstance(content, Dictionary) else None
    config = configs[0] if isinstance(configs, Array) and len(configs) else None
    settings_ = annot.get("/RichMediaSettings")
    if not isinstance(settings_, Dictionary):
        settings_ = Dictionary(Type=Name.RichMediaSettings)
        annot.RichMediaSettings = settings_
    act = settings_.get("/Activation")
    if not isinstance(act, Dictionary):
        act = Dictionary(Type=Name.RichMediaActivation)
        settings_.Activation = act
    act.Condition = Name(ACTIVATION_CODES[pb.activation])
    act.Presentation = presentation(pb)
    if config is not None:
        act.Configuration = config
    deact = settings_.get("/Deactivation")
    if not isinstance(deact, Dictionary):
        deact = Dictionary(Type=Name.RichMediaDeactivation)
        settings_.Deactivation = deact
    deact.Condition = Name(DEACTIVATION_CODES[pb.deactivation])
    if config is None:
        return
    for inst in config.get("/Instances") or []:
        if not isinstance(inst, Dictionary):
            continue
        asset = inst.get("/Asset")
        aname = _str(asset.get("/UF") or asset.get("/F")) if isinstance(asset, Dictionary) else ""
        params = inst.get("/Params")
        if not isinstance(params, Dictionary):
            params = Dictionary(Type=Name.RichMediaParams, Binding=Name("/None"))
            inst.Params = params
        old = dict(parse_qsl(_str(params.get("/FlashVars")))) if params.get("/FlashVars") is not None else {}
        params.FlashVars = pikepdf.String(flashvars(old.get("source") or aname, pb, old))


def rendition_action(
    pdf: pikepdf.Pdf, screen: Dictionary, spec: Dictionary, mime: str, title: str, pb: Playback, op: int
) -> Dictionary:
    """``/Rendition`` action playing (OP 0) or stopping (OP 1) a media clip in ``screen``."""
    action = Dictionary(Type=Name.Action, S=Name.Rendition, OP=op, AN=screen)
    if op == 0:
        action.R = rendition(spec, mime, title, pb)
    return action


def rendition(spec: Dictionary, mime: str, title: str, pb: Playback) -> Dictionary:
    clip = Dictionary(
        Type=Name.MediaClip, S=Name.MCD, N=pikepdf.String(title), CT=pikepdf.String(mime), D=spec,
        P=Dictionary(Type=Name.MediaPermissions, TF=pikepdf.String("TEMPACCESS")),
        Alt=Array([pikepdf.String(""), pikepdf.String(title)]),
    )
    screen_be = Dictionary(W=0 if pb.floating_window else 3)
    if pb.floating_window:
        screen_be.F = Dictionary(
            Type=Name.FWParams, D=[int(pb.window_width), int(pb.window_height)], RT=0, P=4, T=True, UC=True, R=0,
        )
    return Dictionary(
        Type=Name.Rendition, S=Name.MR, N=pikepdf.String(title), C=clip,
        P=Dictionary(
            Type=Name.MediaPlayParams,
            BE=Dictionary(V=int(pb.volume), C=pb.controls, A=pb.autoplay, RC=0 if pb.loop else 1),
        ),
        SP=Dictionary(Type=Name.MediaScreenParams, BE=screen_be),
    )


def apply_screen_settings(pdf: pikepdf.Pdf, screen: Dictionary, pb: Playback) -> None:
    """Rewrite a Screen annotation's play/stop triggers and play parameters from ``pb``."""
    found = _screen_rendition(screen)
    if found is None:
        return
    rend = found
    clip = rend.get("/C")
    spec = clip.get("/D") if isinstance(clip, Dictionary) else None
    if spec is None:
        return
    mime = _str(clip.get("/CT"))
    title = _str(rend.get("/N")) or _str(screen.get("/T")) or "Media"
    play = rendition_action(pdf, screen, spec, mime, title, pb, 0)
    stop = rendition_action(pdf, screen, spec, mime, title, pb, 1)
    aa = Dictionary()
    if pb.activation == "click":
        screen.A = play
    else:
        if "/A" in screen:
            del screen.A
        aa[ACTIVATION_CODES[pb.activation]] = play
    if "/PO" not in aa:
        # Legacy players expect a page-open rendition trigger on the Screen annotation. When playback
        # is not meant to start on page open it is present but disabled: OP 1 (stop) only resets the
        # screen, so nothing plays until the real trigger (click or page-visible) fires.
        aa.PO = stop
    if pb.deactivation != "click":
        aa[DEACTIVATION_CODES[pb.deactivation]] = stop
    if len(aa):
        screen.AA = aa
    elif "/AA" in screen:
        del screen.AA


def add_media(
    pdf: pikepdf.Pdf,
    page_no: int,
    rect: list[float] | None,
    *,
    kind: str,
    mime: str,
    asset_name: str,
    spec: Dictionary,
    title: str,
    pb: Playback,
    poster_kwargs: dict[str, Any],
    fallback: bool,
    warnings: list[str],
) -> tuple[str, dict[str, Any]]:
    """Add a RichMedia annotation (plus an optional Screen fallback) to a page. Returns (NM, poster info)."""
    page = _page(pdf, page_no)
    geom = PageGeom(page)
    disp = placement_rect(geom, rect, kind, warnings)
    pdf_rect = geom.to_pdf(disp)
    form, pinfo = build_poster(pdf, geom, disp, kind=kind, title=title, warnings=warnings, **poster_kwargs)
    form = pdf.make_indirect(form)
    sub = Name.Video if kind == "video" else Name.Sound
    instance = Dictionary(
        Type=Name.RichMediaInstance, Subtype=sub, Asset=spec,
        Params=Dictionary(
            Type=Name.RichMediaParams, Binding=Name("/None"), FlashVars=pikepdf.String(flashvars(asset_name, pb))
        ),
    )
    config = pdf.make_indirect(Dictionary(
        Type=Name.RichMediaConfiguration, Subtype=sub, Name=pikepdf.String(title), Instances=Array([instance]),
    ))
    content = Dictionary(
        Type=Name.RichMediaContent,
        Assets=Dictionary(Names=Array([pikepdf.String(asset_name), spec])),
        Configurations=Array([config]),
        Views=Array(),
    )
    nm = f"folio-media-{uuid.uuid4().hex[:12]}"
    annot = pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name.RichMedia, Rect=pdf_rect, F=4, P=page,
        NM=pikepdf.String(nm), Contents=pikepdf.String(title), M=pikepdf.String(_pdf_date()),
        AP=Dictionary(N=form), RichMediaContent=content,
    ))
    apply_richmedia_settings(annot, pb)
    new = [annot]
    if fallback:
        screen = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Screen, Rect=pdf_rect, F=4, P=page,
            T=pikepdf.String(title), NM=pikepdf.String(nm + FALLBACK_SUFFIX), Contents=pikepdf.String(title),
            AP=Dictionary(N=form), MK=Dictionary(R=geom.rotation),
        ))
        screen.A = rendition_action(pdf, screen, spec, mime, title, pb, 0)
        apply_screen_settings(pdf, screen, pb)
        new.append(screen)
    annots = page.get("/Annots")
    if not isinstance(annots, Array):
        page.Annots = Array(new)
    else:
        for a in new:
            annots.append(a)
    return nm, pinfo


# ---- reading ----------------------------------------------------------------------------------


def _names(tree: Any) -> list[tuple[str, Any]]:
    """Flatten a name tree (``/Names`` and ``/Kids``) into (key, value) pairs."""
    out: list[tuple[str, Any]] = []
    if not isinstance(tree, Dictionary):
        return out
    try:
        for k, v in pikepdf.NameTree(tree).items():
            out.append((str(k), v))
        return out
    except Exception:  # noqa: BLE001 - malformed tree: read /Names directly
        names = tree.get("/Names")
        if isinstance(names, Array):
            for i in range(0, len(names) - 1, 2):
                out.append((_str(names[i]), names[i + 1]))
    return out


def _ef_stream(spec: Any) -> pikepdf.Stream | None:
    if not isinstance(spec, Dictionary):
        return None
    ef = spec.get("/EF")
    if not isinstance(ef, Dictionary):
        return None
    s = ef.get("/UF") or ef.get("/F")
    return s if isinstance(s, pikepdf.Stream) else None


def asset_info(name: str, spec: Any) -> dict[str, Any]:
    """Name, source (embedded/url/external), MIME and size of one media file spec."""
    row: dict[str, Any] = {"asset": name, "source": "external", "mime": "", "size": None, "url": None}
    if isinstance(spec, pikepdf.String):
        row["asset"] = row["asset"] or _str(spec)
        return row
    if not isinstance(spec, Dictionary):
        return row
    fname = _str(spec.get("/UF") or spec.get("/F"))
    row["asset"] = name or fname
    if spec.get("/FS") == Name.URL:
        row.update(source="url", url=fname)
        return row
    stream = _ef_stream(spec)
    if stream is None:
        return row
    row["source"] = "embedded"
    sub = stream.get("/Subtype")
    row["mime"] = str(sub)[1:] if isinstance(sub, Name) else ""
    params = stream.get("/Params")
    size = _num(params.get("/Size")) if isinstance(params, Dictionary) else None
    if size is None:
        try:
            size = len(stream.read_bytes())
        except Exception:  # noqa: BLE001
            size = None
    row["size"] = int(size) if size is not None else None
    row["xref_asset"] = _xref(stream)
    return row


def _screen_rendition(screen: Dictionary) -> Dictionary | None:
    """First media rendition played by a Screen annotation's /A or /AA actions."""
    actions: list[Any] = []
    if isinstance(screen.get("/A"), Dictionary):
        actions.append(screen.A)
    aa = screen.get("/AA")
    if isinstance(aa, Dictionary):
        actions.extend(v for v in aa.values() if isinstance(v, Dictionary))
    for act in actions:
        if act.get("/S") != Name.Rendition:
            continue
        r = act.get("/R")
        if isinstance(r, Dictionary):
            if r.get("/S") == Name.SR:  # selector rendition: take the first media rendition
                for sub in r.get("/R") or []:
                    if isinstance(sub, Dictionary) and isinstance(sub.get("/C"), Dictionary):
                        return sub
            elif isinstance(r.get("/C"), Dictionary):
                return r
    return None


def _screen_triggers(screen: Dictionary) -> tuple[str | None, str | None]:
    act = "click" if isinstance(screen.get("/A"), Dictionary) and screen.A.get("/S") == Name.Rendition else None
    deact = "click"
    aa = screen.get("/AA")
    if isinstance(aa, Dictionary):
        for key, v in aa.items():
            if not isinstance(v, Dictionary) or v.get("/S") != Name.Rendition:
                continue
            op = int(_num(v.get("/OP"), 0) or 0)
            if op == 0 and key in ("/PO", "/PV") and act is None:
                act = ACTIVATION_NAMES[key]
            elif op == 1 and key in ("/PC", "/PI"):
                deact = DEACTIVATION_NAMES[key]
    return act, deact


_KIND_BY_SUBTYPE = {"/Video": "video", "/Sound": "audio", "/Flash": "flash", "/3D": "3d"}
_PLAYER_EXTS = (".swf", ".js", ".xml")
_MEDIA_EXTS = {".mp4", ".m4v", ".mov", ".webm", ".flv", ".f4v", ".mp3", ".m4a", ".wav", ".aac", ".ogg"}


def _base(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _is_player(name: str, spec: Any) -> bool:
    """True for a player/skin asset (VideoPlayer.swf, skins, configs) rather than the media itself."""
    if _base(name).endswith(_PLAYER_EXTS):
        return True
    st = _ef_stream(spec)
    return st is not None and _str(st.get("/Subtype")).lower() in ("/application#2fx-shockwave-flash",
                                                                     "/application/x-shockwave-flash")


def _same_spec(a: Any, b: Any) -> bool:
    if not isinstance(a, Dictionary) or not isinstance(b, Dictionary):
        return False
    if a.is_indirect and b.is_indirect:
        return a.objgen == b.objgen
    return _str(a.get("/UF") or a.get("/F")) == _str(b.get("/UF") or b.get("/F"))


def _primary_asset(content: Dictionary) -> tuple[str | None, Any, str]:
    """(asset name, file spec, kind) of the media a RichMedia annotation actually plays.

    Folio writes the media as the instance's ``/Asset``. Acrobat's own "Add Video/Sound" instead
    writes a ``/Video`` (or ``/Sound``) configuration whose instance is ``/Flash`` with ``/Asset``
    pointing at a player (VideoPlayer.swf / AudioPlayer.swf); the media is a second asset that the
    player finds through the FlashVars ``source=`` key. So: configuration subtype wins for kind, a
    player instance is resolved through FlashVars ``source``, and player/skin assets are skipped.
    """
    named = _names(content.get("/Assets"))
    configs = content.get("/Configurations")
    cfg = configs[0] if isinstance(configs, Array) and len(configs) and isinstance(configs[0], Dictionary) else None
    cfg_sub = _str(cfg.get("/Subtype")) if cfg is not None else ""
    inst = None
    if cfg is not None and isinstance(cfg.get("/Instances"), Array) and len(cfg.Instances):
        inst = cfg.Instances[0] if isinstance(cfg.Instances[0], Dictionary) else None
    inst_sub = _str(inst.get("/Subtype")) if inst is not None else ""
    kind = _KIND_BY_SUBTYPE.get(cfg_sub) or _KIND_BY_SUBTYPE.get(inst_sub, "unknown")

    asset = inst.get("/Asset") if inst is not None else None
    direct = next(((n, s) for n, s in named if _same_spec(s, asset)), None)
    if direct is not None and not _is_player(*direct):
        return direct[0], direct[1], kind
    # A player instance: follow FlashVars source=... to the media asset.
    fv: dict[str, str] = {}
    params = inst.get("/Params") if inst is not None else None
    if isinstance(params, Dictionary) and params.get("/FlashVars") is not None:
        fv = dict(parse_qsl(_str(params.FlashVars)))
    source = fv.get("source") or fv.get("src") or fv.get("file") or ""
    if source:
        want = _base(unquote(source))
        for n, s in named:
            if _base(n) == want or (isinstance(s, Dictionary) and _base(_str(s.get("/UF") or s.get("/F"))) == want):
                return n, s, kind
        if urlparse(source).scheme in ("http", "https", "rtmp", "rtsp"):
            return source, pikepdf.String(source), kind
    media = [(n, s) for n, s in named if not _is_player(n, s)]
    by_ext = [(n, s) for n, s in media if Path(_base(n)).suffix in _MEDIA_EXTS]
    pick = (by_ext or media or ([direct] if direct else []) or named[:1])
    if pick:
        return pick[0][0], pick[0][1], kind
    return None, None, kind


def _richmedia_assets(annot: Dictionary) -> tuple[list[dict[str, Any]], str | None, str]:
    """(assets, primary asset name, kind) for a RichMedia annotation."""
    content = annot.get("/RichMediaContent")
    if not isinstance(content, Dictionary):
        return [], None, "unknown"
    assets = [asset_info(n, s) for n, s in _names(content.get("/Assets"))]
    primary, spec, kind = _primary_asset(content)
    if primary is not None and not any(a["asset"] == primary for a in assets):
        row = asset_info(primary, spec)  # FlashVars source that is a URL, not an asset
        if isinstance(spec, pikepdf.String) and urlparse(primary).scheme:
            row.update(source="url", url=primary)
        assets.append(row)
    return assets, primary, kind


def media_entry(page_no: int, geom: PageGeom, annot: Dictionary) -> dict[str, Any]:
    """One row describing a media annotation (flat, so it renders as a table)."""
    sub = _str(annot.get("/Subtype"))
    rect = [float(v) for v in list(annot.get("/Rect") or [0, 0, 0, 0])[:4]]
    row: dict[str, Any] = {
        "xref": _xref(annot),
        "page": page_no,
        "type": sub.lstrip("/"),
        "kind": "unknown",
        "title": _str(annot.get("/Contents") or annot.get("/T")),
        "rect": geom.to_display(rect),
        "asset": None,
        "source": None,
        "mime": "",
        "size": None,
        "url": None,
        "activation": None,
        "deactivation": None,
        "presentation": None,
        "controls": None,
        "autoplay": None,
        "loop": None,
        "volume": None,
        "nm": _str(annot.get("/NM")) or None,
    }
    if sub == "/RichMedia":
        assets, primary, kind = _richmedia_assets(annot)
        row["kind"] = kind
        row["assets"] = len(assets)
        main = next((a for a in assets if a["asset"] == primary), assets[0] if assets else None)
        if main:
            row.update({k: main[k] for k in ("asset", "source", "mime", "size", "url")})
        st = annot.get("/RichMediaSettings")
        if isinstance(st, Dictionary):
            act, deact = st.get("/Activation"), st.get("/Deactivation")
            if isinstance(act, Dictionary):
                row["activation"] = ACTIVATION_NAMES.get(_str(act.get("/Condition")), "click")
                pres = act.get("/Presentation")
                if isinstance(pres, Dictionary):
                    row["presentation"] = "floating window" if pres.get("/Style") == Name.Windowed else "embedded"
                    row["controls"] = _bool(pres.get("/Toolbar"))
                    win = pres.get("/Window")
                    if isinstance(win, Dictionary):
                        wd, hd = win.get("/Width"), win.get("/Height")
                        row["window"] = [
                            _num(wd.get("/Default")) if isinstance(wd, Dictionary) else None,
                            _num(hd.get("/Default")) if isinstance(hd, Dictionary) else None,
                        ]
            else:
                row["activation"] = "click"
            cond = _str(deact.get("/Condition")) if isinstance(deact, Dictionary) else ""
            row["deactivation"] = DEACTIVATION_NAMES.get(cond, "click")
        fv = _richmedia_flashvars(annot)
        if fv:
            row["autoplay"] = _bool(fv.get("autoPlay"))
            row["loop"] = _bool(fv.get("loop"))
            vol = _num(fv.get("volume"))
            row["volume"] = round(vol * 100) if vol is not None else None
            if row["controls"] is None:
                row["controls"] = _bool(fv.get("controls"))
    elif sub == "/Screen":
        rend = _screen_rendition(annot)
        act, deact = _screen_triggers(annot)
        row["activation"], row["deactivation"] = act, deact
        if rend is not None:
            clip = rend.C
            spec = clip.get("/D")
            info = asset_info(_str(clip.get("/N")) if not isinstance(spec, Dictionary) else "", spec)
            row.update({k: info[k] for k in ("asset", "source", "mime", "size", "url")})
            row["mime"] = _str(clip.get("/CT")) or row["mime"]
            row["kind"] = "audio" if row["mime"].startswith("audio/") else "video"
            be = rend.get("/P").get("/BE") if isinstance(rend.get("/P"), Dictionary) else None
            if isinstance(be, Dictionary):
                row["controls"] = _bool(be.get("/C"))
                row["autoplay"] = _bool(be.get("/A"))
                rc = _num(be.get("/RC"))
                row["loop"] = rc == 0 if rc is not None else None
                v = _num(be.get("/V"))
                row["volume"] = int(v) if v is not None else None
            sp = rend.get("/SP")
            sbe = sp.get("/BE") if isinstance(sp, Dictionary) else None
            if isinstance(sbe, Dictionary):
                row["presentation"] = {0: "floating window", 1: "full screen", 2: "hidden", 3: "embedded"}.get(
                    int(_num(sbe.get("/W"), 3) or 0), "embedded"
                )
        if row["nm"] and row["nm"].endswith(FALLBACK_SUFFIX):
            row["fallback_for"] = row["nm"][: -len(FALLBACK_SUFFIX)]
    elif sub == "/Movie":
        row["kind"] = "video"
        movie = annot.get("/Movie")
        if isinstance(movie, Dictionary):
            spec = movie.get("/F")
            info = asset_info(_str(spec) if isinstance(spec, pikepdf.String) else "", spec)
            row.update({k: info[k] for k in ("asset", "source", "mime", "size", "url")})
        a = annot.get("/A")
        if isinstance(a, Dictionary):
            row["controls"] = _bool(a.get("/ShowControls"))
            row["loop"] = _str(a.get("/Mode")) in ("/Repeat", "/Palindrome")
            v = _num(a.get("/Volume"))
            row["volume"] = round(v * 100) if v is not None else None
        row["activation"] = "click"
    elif sub == "/Sound":
        row["kind"] = "audio"
        snd = annot.get("/Sound")
        if isinstance(snd, pikepdf.Stream):
            try:
                n = len(snd.read_bytes())
            except Exception:  # noqa: BLE001
                n = None
            row.update(asset=f"sound-{_xref(snd) or row['xref']}.wav", source="embedded", mime="audio/wav", size=n)
            row["sample_rate"] = _num(snd.get("/R"))
        row["activation"] = "click"
    return row


def _richmedia_flashvars(annot: Dictionary) -> dict[str, str]:
    content = annot.get("/RichMediaContent")
    configs = content.get("/Configurations") if isinstance(content, Dictionary) else None
    if not isinstance(configs, Array) or not len(configs):
        return {}
    for inst in configs[0].get("/Instances") or []:
        params = inst.get("/Params") if isinstance(inst, Dictionary) else None
        if isinstance(params, Dictionary) and params.get("/FlashVars") is not None:
            return dict(parse_qsl(_str(params.FlashVars)))
    return {}


def iter_media(pdf: pikepdf.Pdf):
    """Yield (page number, PageGeom, page dict, annotation) for every multimedia annotation."""
    for i, p in enumerate(pdf.pages):
        page = p.obj
        annots = page.get("/Annots")
        if not isinstance(annots, Array):
            continue
        geom = PageGeom(page)
        for a in annots:
            if isinstance(a, Dictionary) and _str(a.get("/Subtype")) in MEDIA_SUBTYPES:
                yield i + 1, geom, page, a


def list_media(pdf: pikepdf.Pdf) -> list[dict[str, Any]]:
    return [media_entry(n, g, a) for n, g, _p, a in iter_media(pdf)]


def find_media(pdf: pikepdf.Pdf, xref: int) -> tuple[int, PageGeom, Dictionary, Dictionary]:
    for n, g, p, a in iter_media(pdf):
        if _xref(a) == xref:
            return n, g, p, a
    # say whether the xref exists at all, to make the error useful
    try:
        obj = pdf.get_object((xref, 0))
        sub = None if obj is None else (_str(obj.get("/Subtype")) if isinstance(obj, Dictionary) else "")
    except Exception:  # noqa: BLE001
        sub = None
    if sub is None:
        raise HTTPException(status_code=404, detail=f"No object {xref} in this PDF")
    what = sub or "not an annotation"
    raise HTTPException(status_code=422, detail=f"Object {xref} is not a media annotation on a page ({what})")


def find_partner(pdf: pikepdf.Pdf, annot: Dictionary) -> Dictionary | None:
    """The Screen fallback paired with a RichMedia annotation (or vice versa), matched by /NM."""
    nm = _str(annot.get("/NM"))
    if not nm.startswith("folio-media-"):
        return None
    target = nm[: -len(FALLBACK_SUFFIX)] if nm.endswith(FALLBACK_SUFFIX) else nm + FALLBACK_SUFFIX
    for _n, _g, _p, a in iter_media(pdf):
        if _str(a.get("/NM")) == target:
            return a
    return None


def _result_rows(pdf_path: Path, password: str | None, nms: set[str] | None = None) -> list[dict[str, Any]]:
    """Re-read the saved output so reported xrefs match the file the client now holds."""
    with pikepdf.open(pdf_path, password=password or "") as out:
        rows = list_media(out)
    if nms is not None:
        rows = [r for r in rows if r.get("nm") in nms or (r.get("fallback_for") in nms)]
    return rows


# ---- request models --------------------------------------------------------------------------


class PosterSpec(BaseModel):
    image_file_id: str


class _PlacementRequest(BaseModel):
    file_id: str
    password: str | None = None
    page: int = Field(default=1, ge=1)
    rect: list[float] | str | None = Field(
        default=None, description="Displayed page points, top-left origin: x0, y0, x1, y1. Default: centred."
    )
    title: str | None = Field(default=None, max_length=300)
    poster: PosterMode | PosterSpec | None = "auto"
    poster_image_file_id: str | None = None
    poster_time_s: float = Field(default=1.0, ge=0, le=86400)
    activation: Activation = "click"
    deactivation: Deactivation = "page-close"
    controls: bool = True
    autoplay: bool = False
    loop: bool = False
    volume: int = Field(default=100, ge=0, le=100)
    floating_window: bool = False
    window_width: float = Field(default=640, ge=64, le=4096)
    window_height: float = Field(default=360, ge=64, le=4096)
    fallback: bool = False
    kind: Kind = "auto"

    def playback(self) -> Playback:
        return Playback(
            activation=self.activation, deactivation=self.deactivation, controls=self.controls,
            autoplay=self.autoplay, loop=self.loop, volume=self.volume, floating_window=self.floating_window,
            window_width=self.window_width, window_height=self.window_height,
        )


class EmbedRequest(_PlacementRequest):
    media_file_id: str
    allow_unverified: bool = False


class LinkRequest(_PlacementRequest):
    url: str = Field(min_length=1, max_length=4000)
    mime: str | None = Field(default=None, max_length=100)

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        v = v.strip()
        u = urlparse(v)
        if u.scheme.lower() not in ("http", "https", "rtmp", "rtsp") or not u.netloc:
            raise ValueError("url must be an absolute http(s), rtmp or rtsp address")
        if any(ord(c) < 32 for c in v):
            raise ValueError("url contains control characters")
        return v


class ListRequest(BaseModel):
    file_id: str
    password: str | None = None


class RemoveRequest(BaseModel):
    file_id: str
    password: str | None = None
    xrefs: list[int] | str | int | None = None
    remove_all: bool = False
    include_fallback: bool = True


class ExtractRequest(BaseModel):
    file_id: str
    password: str | None = None
    xref: int | str
    asset: str | None = None


class SettingsRequest(BaseModel):
    file_id: str
    password: str | None = None
    xref: int | str
    activation: Activation | None = None
    deactivation: Deactivation | None = None
    controls: bool | None = None
    autoplay: bool | None = None
    loop: bool | None = None
    volume: int | None = Field(default=None, ge=0, le=100)
    floating_window: bool | None = None
    window_width: float | None = Field(default=None, ge=64, le=4096)
    window_height: float | None = Field(default=None, ge=64, le=4096)
    title: str | None = Field(default=None, max_length=300)


class PosterRequest(BaseModel):
    file_id: str
    password: str | None = None
    xref: int | str
    image_file_id: str | None = None
    poster: PosterMode | PosterSpec | None = None
    poster_time_s: float = Field(default=1.0, ge=0, le=86400)


def _one_xref(v: int | str) -> int:
    xs = parse_xrefs(v)
    if len(xs) != 1:
        raise HTTPException(status_code=422, detail="Give exactly one xref")
    return xs[0]


def _response(sf: StoredFile, rows: list[dict[str, Any]], warnings: list[str], **extra: Any) -> ToolResult:
    data: dict[str, Any] = {**extra, "media": rows, "viewer_note": VIEWER_NOTE}
    return ToolResult(outputs=[file_out(sf)], data=data, warnings=warnings)


# ---- endpoints ---------------------------------------------------------------------------------


@router.post("/embed", response_model=ToolResult)
def embed(req: EmbedRequest, principal: Principal = Depends(get_principal)):
    """Embed a video or audio file as a RichMedia annotation with a poster appearance."""
    if req.media_file_id == req.file_id:
        raise HTTPException(status_code=400, detail="Choose a video or audio file to embed, not the PDF itself")
    msf = store.get(req.media_file_id)
    limit = media_file_limit(principal)
    if msf.size > limit:
        raise HTTPException(
            status_code=413,
            detail={
                "code": "file_too_large",
                "max_mb": int(limit / (1024 * 1024)),
                "message": f"{msf.name} is too large to embed: the limit is {limit / (1024 * 1024):.0f} MB.",
            },
        )
    if msf.size == 0:
        raise HTTPException(status_code=400, detail=f"{msf.name} is empty")
    with msf.fs_path.open("rb") as fh:
        head = fh.read(64)
    kind, mime, warnings = validate_media(msf.name, head, req.kind, req.allow_unverified)
    rect = parse_rect(req.rect)
    pdf, sf = open_pike(req.file_id, req.password)
    with pdf:
        asset_name = sanitize_filename(msf.name, "media" + Path(msf.name).suffix.lower())
        title = (req.title or Path(msf.name).stem).strip() or "Media"
        spec = embedded_filespec(pdf, msf.fs_path.read_bytes(), asset_name, mime, title)
        pb = req.playback()
        _playback_warnings(pb, warnings)
        nm, pinfo = add_media(
            pdf, req.page, rect, kind=kind, mime=mime, asset_name=asset_name, spec=spec, title=title, pb=pb,
            poster_kwargs={"poster": req.poster, "poster_image_file_id": req.poster_image_file_id,
                           "poster_time_s": req.poster_time_s, "media_path": msf.fs_path},
            fallback=req.fallback, warnings=warnings,
        )
        mark_extension(pdf)
        out = save_pike(pdf, with_suffix(sf.name, "-media"), warnings)
    rows = _result_rows(out.fs_path, req.password, {nm})
    return _response(out, rows, warnings, kind=kind, mime=mime, asset=asset_name, size=msf.size, page=req.page, **pinfo)


@router.post("/link", response_model=ToolResult)
def link(req: LinkRequest):
    """Add streaming media from a URL: a RichMedia asset with a URL file spec (nothing is embedded)."""
    kind, mime = kind_from_url(req.url, req.kind)
    if req.mime:
        mime = req.mime.strip()
    rect = parse_rect(req.rect)
    warnings: list[str] = []
    if req.poster in ("frame",):
        warnings.append("A poster frame cannot be taken from linked media; a placeholder poster was generated.")
    pdf, sf = open_pike(req.file_id, req.password)
    with pdf:
        path_name = Path(unquote(urlparse(req.url).path)).name
        asset_name = path_name or urlparse(req.url).netloc
        title = (req.title or Path(path_name).stem or urlparse(req.url).netloc).strip() or "Media"
        spec = url_filespec(pdf, req.url)
        pb = req.playback()
        _playback_warnings(pb, warnings)
        poster = "auto-placeholder" if req.poster in ("auto", "frame") else req.poster
        nm, pinfo = add_media(
            pdf, req.page, rect, kind=kind, mime=mime, asset_name=asset_name, spec=spec, title=title, pb=pb,
            poster_kwargs={"poster": poster, "poster_image_file_id": req.poster_image_file_id,
                           "poster_time_s": req.poster_time_s, "media_path": None},
            fallback=req.fallback, warnings=warnings,
        )
        mark_extension(pdf)
        out = save_pike(pdf, with_suffix(sf.name, "-media"), warnings)
    warnings.append("Linked media plays only while the viewer can reach the URL.")
    rows = _result_rows(out.fs_path, req.password, {nm})
    return _response(out, rows, warnings, kind=kind, mime=mime, url=req.url, page=req.page, **pinfo)


def _playback_warnings(pb: Playback, warnings: list[str]) -> None:
    if not pb.controls and not pb.autoplay:
        warnings.append("Controls are off and autoplay is off: viewers will have no way to start playback.")


def _list(file_id: str, password: str | None) -> ToolResult:
    pdf, _sf = open_pike(file_id, password)
    with pdf:
        rows = list_media(pdf)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["type"]] = counts.get(r["type"], 0) + 1
    return ToolResult(data={"count": len(rows), "by_type": counts, "media": rows, "viewer_note": VIEWER_NOTE})


@router.get("/{file_id}", response_model=ToolResult)
def get_media(file_id: str, password: str | None = Query(default=None)):
    """List RichMedia, Screen, Movie and Sound annotations with their assets and settings."""
    return _list(file_id, password)


@router.post("/list", response_model=ToolResult)
def post_list(req: ListRequest):
    """Same as ``GET /api/media/{file_id}``, for the generic tool form (and passwords in the body)."""
    return _list(req.file_id, req.password)


def _asset_refs(annot: Dictionary) -> set[tuple[int, int]]:
    """objgens of every embedded media stream an annotation references."""
    refs: set[tuple[int, int]] = set()
    specs: list[Any] = []
    sub = _str(annot.get("/Subtype"))
    if sub == "/RichMedia":
        content = annot.get("/RichMediaContent")
        if isinstance(content, Dictionary):
            specs.extend(s for _n, s in _names(content.get("/Assets")))
    elif sub == "/Screen":
        rend = _screen_rendition(annot)
        if rend is not None:
            specs.append(rend.C.get("/D"))
    elif sub == "/Movie" and isinstance(annot.get("/Movie"), Dictionary):
        specs.append(annot.Movie.get("/F"))
    elif sub == "/Sound" and isinstance(annot.get("/Sound"), pikepdf.Stream):
        if annot.Sound.is_indirect:
            refs.add(annot.Sound.objgen)
    for s in specs:
        st = _ef_stream(s)
        if st is not None and st.is_indirect:
            refs.add(st.objgen)
    return refs


def _doc_attachment_refs(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    names = pdf.Root.get("/Names")
    tree = names.get("/EmbeddedFiles") if isinstance(names, Dictionary) else None
    refs = set()
    for _n, s in _names(tree):
        st = _ef_stream(s)
        if st is not None and st.is_indirect:
            refs.add(st.objgen)
    return refs


@router.post("/remove", response_model=ToolResult)
def remove(req: RemoveRequest):
    """Remove media annotations; embedded media no longer referenced anywhere is dropped from the file."""
    xrefs = parse_xrefs(req.xrefs)
    if not xrefs and not req.remove_all:
        raise HTTPException(
            status_code=422, detail="Give the xrefs of the media to remove (see the media list), or set remove_all"
        )
    pdf, sf = open_pike(req.file_id, req.password)
    warnings: list[str] = []
    with pdf:
        targets: dict[tuple[int, int], Dictionary] = {}
        if req.remove_all:
            for _n, _g, _p, a in iter_media(pdf):
                targets[a.objgen] = a
        for x in xrefs:
            _n, _g, _p, a = find_media(pdf, x)
            targets[a.objgen] = a
            if req.include_fallback:
                partner = find_partner(pdf, a)
                if partner is not None:
                    targets[partner.objgen] = partner
        removed = [media_entry(n, g, a) for n, g, _p, a in iter_media(pdf) if a.objgen in targets]
        candidate_assets: set[tuple[int, int]] = set()
        for a in targets.values():
            candidate_assets |= _asset_refs(a)
        for p in pdf.pages:
            annots = p.obj.get("/Annots")
            if not isinstance(annots, Array):
                continue
            keep = [a for a in annots if not (isinstance(a, Dictionary) and a.is_indirect and a.objgen in targets)]
            if len(keep) != len(annots):
                if keep:
                    p.obj.Annots = Array(keep)
                else:
                    del p.obj.Annots
        still: set[tuple[int, int]] = _doc_attachment_refs(pdf)
        for _n, _g, _p, a in iter_media(pdf):
            still |= _asset_refs(a)
        kept = candidate_assets & still
        if kept:
            warnings.append(f"{len(kept)} media file(s) are still used elsewhere in the document and were kept.")
        out = save_pike(pdf, with_suffix(sf.name, "-no-media" if req.remove_all else "-media-removed"), warnings)
    return ToolResult(
        outputs=[file_out(out)],
        data={
            "removed": len(removed),
            "assets_deleted": len(candidate_assets - kept),
            "assets_kept": len(kept),
            "removed_media": [{k: r[k] for k in ("xref", "page", "type", "kind", "title", "asset")} for r in removed],
            "remaining": len(_result_rows(out.fs_path, req.password)),
            "viewer_note": VIEWER_NOTE,
        },
        warnings=warnings,
    )


def _sound_to_wav(stream: pikepdf.Stream) -> bytes:
    """Wrap a PDF ``/Sound`` stream's samples (big-endian, /Raw /Signed /muLaw /ALaw) in a WAV header."""
    data = stream.read_bytes()
    rate = int(_num(stream.get("/R"), 8000) or 8000)
    ch = int(_num(stream.get("/C"), 1) or 1)
    bits = int(_num(stream.get("/B"), 8) or 8)
    enc = _str(stream.get("/E")) or "/Raw"
    fmt = 1
    if enc == "/muLaw":
        fmt, bits = 7, 8
    elif enc == "/ALaw":
        fmt, bits = 6, 8
    elif bits == 8 and enc == "/Signed":
        data = bytes((b + 128) & 0xFF for b in data)
    elif bits == 16:
        n = len(data) // 2
        vals = struct.unpack(f">{n}{'h' if enc == '/Signed' else 'H'}", data[: n * 2])
        if enc != "/Signed":
            vals = tuple(v - 32768 for v in vals)
        data = struct.pack(f"<{n}h", *vals)
    block = ch * bits // 8
    hdr = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE"
    hdr += b"fmt " + struct.pack("<IHHIIHH", 16, fmt, ch, rate, rate * block, block, bits)
    return hdr + b"data" + struct.pack("<I", len(data)) + data


@router.post("/extract", response_model=ToolResult)
def extract(req: ExtractRequest):
    """Save a media annotation's embedded file (byte-identical) as a new output."""
    xref = _one_xref(req.xref)
    pdf, _sf = open_pike(req.file_id, req.password)
    with pdf:
        _n, _g, _p, annot = find_media(pdf, xref)
        sub = _str(annot.get("/Subtype"))
        if sub == "/Sound":
            snd = annot.get("/Sound")
            if not isinstance(snd, pikepdf.Stream):
                raise HTTPException(status_code=422, detail="This sound annotation has no sound data")
            out = store.save_bytes(_sound_to_wav(snd), f"sound-{xref}.wav", "audio/wav")
            data = {"xref": xref, "asset": out.name, "mime": "audio/wav", "size": out.size, "viewer_note": VIEWER_NOTE}
            return ToolResult(outputs=[file_out(out)], data=data)
        specs: list[tuple[str, Any]] = []
        if sub == "/RichMedia":
            content = annot.get("/RichMediaContent")
            if isinstance(content, Dictionary):
                specs = _names(content.get("/Assets"))
                if not req.asset:
                    pname, pspec, _kind = _primary_asset(content)
                    if pname is not None:
                        specs = [(pname, pspec)]
        elif sub == "/Screen":
            rend = _screen_rendition(annot)
            if rend is not None:
                d = rend.C.get("/D")
                specs = [(_str(d.get("/UF") or d.get("/F")) if isinstance(d, Dictionary) else _str(d), d)]
        elif sub == "/Movie" and isinstance(annot.get("/Movie"), Dictionary):
            f = annot.Movie.get("/F")
            specs = [(_str(f.get("/UF") or f.get("/F")) if isinstance(f, Dictionary) else _str(f), f)]
        if req.asset:
            specs = [s for s in specs if s[0] == req.asset]
            if not specs:
                raise HTTPException(status_code=404, detail=f"No asset named {req.asset!r} in media {xref}")
        if not specs:
            raise HTTPException(status_code=422, detail=f"Media {xref} has no media file")
        name, spec = specs[0]
        info = asset_info(name, spec)
        if info["source"] == "url" or (isinstance(spec, pikepdf.String) and urlparse(name).scheme):
            info["url"] = info["url"] or name
            raise HTTPException(status_code=422, detail=f"Media {xref} is linked from {info['url']}, not embedded")
        stream = _ef_stream(spec)
        if stream is None:
            raise HTTPException(
                status_code=422,
                detail=f"Media {xref} refers to an external file ({info['asset']}) that is not embedded",
            )
        data = stream.read_bytes()
    fname = sanitize_filename(Path(str(info["asset"]).replace("\\", "/")).name, f"media-{xref}")
    out = store.save_bytes(data, fname, info["mime"] or None)
    return ToolResult(
        outputs=[file_out(out)],
        data={
            "xref": xref, "asset": info["asset"], "mime": info["mime"], "size": len(data), "viewer_note": VIEWER_NOTE,
        },
    )


def _current_playback(annot: Dictionary, geom: PageGeom) -> Playback:
    row = media_entry(0, geom, annot)
    win = row.get("window") or [None, None]
    return Playback(
        activation=row["activation"] or "click",
        deactivation=row["deactivation"] or "page-close",
        controls=True if row["controls"] is None else row["controls"],
        autoplay=bool(row["autoplay"]),
        loop=bool(row["loop"]),
        volume=100 if row["volume"] is None else max(0, min(100, int(row["volume"]))),
        floating_window=row["presentation"] == "floating window",
        window_width=win[0] or 640,
        window_height=win[1] or 360,
    )


@router.post("/settings", response_model=ToolResult)
def update_settings(req: SettingsRequest):
    """Change activation/deactivation, controls, autoplay, loop, volume or window of existing media."""
    xref = _one_xref(req.xref)
    changes = req.model_dump(exclude_none=True, exclude={"file_id", "password", "xref", "title"})
    if not changes and req.title is None:
        raise HTTPException(status_code=422, detail="Nothing to change: give at least one setting")
    pdf, sf = open_pike(req.file_id, req.password)
    warnings: list[str] = []
    with pdf:
        _n, geom, _p, annot = find_media(pdf, xref)
        sub = _str(annot.get("/Subtype"))
        if sub == "/Sound":
            raise HTTPException(status_code=422, detail="Legacy Sound annotations have no playback settings to change")
        pb = _current_playback(annot, geom).model_copy(update=changes)
        _playback_warnings(pb, warnings)
        targets = [annot]
        partner = find_partner(pdf, annot)
        if partner is not None:
            targets.append(partner)
        for a in targets:
            s = _str(a.get("/Subtype"))
            if s == "/RichMedia":
                apply_richmedia_settings(a, pb)
            elif s == "/Screen":
                apply_screen_settings(pdf, a, pb)
            elif s == "/Movie":
                act = a.get("/A")
                if not isinstance(act, Dictionary):
                    act = Dictionary()
                    a.A = act
                act.ShowControls = pb.controls
                act.Mode = Name.Repeat if pb.loop else Name.Once
                act.Volume = round(pb.volume / 100, 3)
                if pb.floating_window:
                    act.FWScale = [1, 1]
                if req.activation or req.deactivation or req.autoplay is not None:
                    warnings.append("Movie annotations only support click activation; trigger settings were ignored.")
            if req.title is not None:
                a.Contents = pikepdf.String(req.title)
                if s == "/Screen":
                    a.T = pikepdf.String(req.title)
            a.M = pikepdf.String(_pdf_date())
        nms = {_str(t.get("/NM")) for t in targets if t.get("/NM") is not None}
        out = save_pike(pdf, with_suffix(sf.name, "-media"), warnings)
    rows = _result_rows(out.fs_path, req.password, nms) if nms else _result_rows(out.fs_path, req.password)
    changed = sorted(changes) + (["title"] if req.title is not None else [])
    return _response(out, rows, warnings, xref=xref, changed=changed)


@router.post("/poster", response_model=ToolResult)
def update_poster(req: PosterRequest):
    """Replace the poster (normal appearance) of a media annotation and its fallback."""
    xref = _one_xref(req.xref)
    if not req.image_file_id and req.poster is None:
        raise HTTPException(
            status_code=422, detail="Give image_file_id or a poster mode (auto-placeholder, frame, none)"
        )
    pdf, sf = open_pike(req.file_id, req.password)
    warnings: list[str] = []
    with pdf:
        _n, geom, _p, annot = find_media(pdf, xref)
        row = media_entry(0, geom, annot)
        kind = row["kind"] if row["kind"] in ("video", "audio") else "video"
        disp = geom.to_display([float(v) for v in list(annot.Rect)[:4]])
        media_tmp: Path | None = None
        with tempfile.TemporaryDirectory(prefix="folio-media-") as td:
            wants_frame = not req.image_file_id and req.poster in ("frame", "auto") and kind == "video"
            if wants_frame and row["source"] == "embedded" and ffmpeg_bin():
                try:
                    media_tmp = Path(td) / sanitize_filename(Path(str(row["asset"])).name, "media.mp4")
                    _write_asset(annot, media_tmp)
                except HTTPException:
                    media_tmp = None
            form, pinfo = build_poster(
                pdf, geom, disp, kind=kind, title=row["title"] or None, poster=req.poster or "auto",
                poster_image_file_id=req.image_file_id, poster_time_s=req.poster_time_s,
                media_path=media_tmp, warnings=warnings,
            )
        form = pdf.make_indirect(form)
        targets = [annot]
        partner = find_partner(pdf, annot)
        if partner is not None:
            targets.append(partner)
        for a in targets:
            a.AP = Dictionary(N=form)
            a.M = pikepdf.String(_pdf_date())
        nms = {_str(t.get("/NM")) for t in targets if t.get("/NM") is not None}
        out = save_pike(pdf, with_suffix(sf.name, "-poster"), warnings)
    rows = _result_rows(out.fs_path, req.password, nms) if nms else _result_rows(out.fs_path, req.password)
    return _response(out, rows, warnings, xref=xref, **pinfo)


def _write_asset(annot: Dictionary, path: Path) -> None:
    content = annot.get("/RichMediaContent")
    specs: list[Any] = []
    if isinstance(content, Dictionary):
        _pn, pspec, _kind = _primary_asset(content)
        specs = [pspec] if pspec is not None else []
    elif _str(annot.get("/Subtype")) == "/Screen":
        rend = _screen_rendition(annot)
        if rend is not None:
            specs = [rend.C.get("/D")]
    for s in specs:
        st = _ef_stream(s)
        if st is not None:
            path.write_bytes(st.read_bytes())
            return
    raise HTTPException(status_code=422, detail="No embedded media to sample")
