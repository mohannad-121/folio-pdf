"""Editing tools: interactive viewer endpoints (``/apply`` and the read-only
inspectors it needs) plus the form-based tools watermark, page numbers,
header/footer, background, metadata, bookmarks, crop, resize.

Coordinate contract
-------------------
Every coordinate the client sends or receives is in PDF points, top-left
origin, in the page's *displayed* (rotated) space -- the space of ``page.rect``
and of the rendered page images. Pages are 1-based.

PyMuPDF itself works in the *unrotated* page space for text insertion,
annotations, widgets, images, redactions, ``get_text()`` and ``search_for()``
(only ``page.rect``, pixmaps and ``get_links()`` are in displayed space). So
every rect/point crossing the API boundary goes through :func:`to_page_space`
(displayed -> unrotated) or :func:`from_page_space` (unrotated -> displayed),
and inserted text/images get ``rotate=page.rotation`` so they appear upright.
"""

from __future__ import annotations

import datetime as _dt
import html
import io
import json
import os
import re
import statistics
from pathlib import Path
from typing import Annotated, Any, Literal

import pymupdf
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, model_validator

from .. import plans
from ..pdfutil import file_out, open_pdf, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import store

router = APIRouter(prefix="/api/edit", tags=["edit"])

# Ops added here after app.plans was written: measurement comments are annotations like the other
# markup ops (free). Without this they fall back to DEFAULT_OP_TIER and a Save that mixes them
# with free edits would be refused as a whole.
plans.OP_TIERS.setdefault("measure", "free")
plans.OP_LABELS.setdefault("measure", "Measurement comments")
# Form designer ops (Prepare Form in the viewer): same tier as creating form fields.
for _op in ("update_field", "delete_field"):
    plans.OP_TIERS.setdefault(_op, plans.TOOL_TIERS.get("create-form", "plus"))
    plans.OP_LABELS.setdefault(_op, "Editing form fields")

Rect4 = tuple[float, float, float, float]
Point2 = tuple[float, float]

LATIN_LIMIT = 0x2FF  # chars above this need a fallback (CJK/Arabic/Cyrillic) font
UNICODE_TTF_CANDIDATES = [
    "arial.ttf",
    "segoeui.ttf",
    "DejaVuSans.ttf",
    "NotoSans-Regular.ttf",
    "LiberationSans-Regular.ttf",
    "FreeSans.ttf",
]
_FONT_DIRS = [
    Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
    Path("/usr/share/fonts"),
    Path("/usr/local/share/fonts"),
    Path.home() / ".fonts",
]


# ---- colour / geometry helpers ------------------------------------------------------


def hex_to_rgb(s: str | None) -> tuple[float, float, float] | None:
    """``"#rrggbb"`` (or ``"rgb"``) -> ``(r, g, b)`` floats in 0..1. ``None``/empty -> ``None``."""
    if not s:
        return None
    s = s.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        raise ValueError(f"Bad color: {s!r}")
    return tuple(int(s[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def rgb_to_hex(c) -> str | None:
    if not c:
        return None
    try:
        vals = [max(0, min(255, round(float(v) * 255))) for v in list(c)[:3]]
    except (TypeError, ValueError):
        return None
    if len(vals) == 1:
        vals = vals * 3
    if len(vals) != 3:
        return None
    return f"#{vals[0]:02x}{vals[1]:02x}{vals[2]:02x}"


def int_to_hex(c: int) -> str:
    return f"#{int(c) & 0xFFFFFF:06x}"


def _geo(obj):
    if isinstance(obj, (pymupdf.Rect, pymupdf.IRect, pymupdf.Point, pymupdf.Quad)):
        return obj
    if len(obj) == 4:
        return pymupdf.Rect(*obj)
    if len(obj) == 2:
        return pymupdf.Point(*obj)
    raise ValueError("Expected a rect [x0,y0,x1,y1] or point [x,y]")


def to_page_space(page: pymupdf.Page, obj):
    """Displayed (rotated, ``page.rect``) space -> PyMuPDF's unrotated page space.

    Accepts a ``Rect``/``Point``/``Quad`` or a plain sequence of 4 or 2 numbers. Rects come back normalized;
    quads keep their point order (so highlight quads follow the displayed text direction)."""
    geo = _geo(obj)
    if page.rotation == 0:
        return geo
    out = geo * page.derotation_matrix
    return out.normalize() if isinstance(out, pymupdf.Rect) else out


def from_page_space(page: pymupdf.Page, obj):
    """Unrotated page space -> displayed space (inverse of :func:`to_page_space`)."""
    geo = _geo(obj)
    if page.rotation == 0:
        return geo
    out = geo * page.rotation_matrix
    return out.normalize() if isinstance(out, pymupdf.Rect) else out


def disp_list(page: pymupdf.Page, rect) -> list[float]:
    return list(from_page_space(page, pymupdf.Rect(rect)))


def unrot_page_rect(page: pymupdf.Page) -> pymupdf.Rect:
    """The full page in unrotated coordinates (what ``page.rect`` is for an unrotated page)."""
    return to_page_space(page, page.rect)


def text_rotation(page: pymupdf.Page, extra: int = 0) -> int:
    """``rotate`` argument that makes inserted text/images appear upright on a rotated page."""
    return (page.rotation + int(extra)) % 360


def R(r) -> pymupdf.Rect:
    return pymupdf.Rect(*r).normalize()


def P(p) -> pymupdf.Point:
    return pymupdf.Point(*p)


def get_page(doc: pymupdf.Document, page: int) -> pymupdf.Page:
    if page < 1 or page > doc.page_count:
        raise ValueError(f"Page {page} out of range (1-{doc.page_count})")
    return doc[page - 1]


def pages_of(doc: pymupdf.Document, spec: str | None) -> list[int]:
    try:
        return parse_page_spec(spec or "all", doc.page_count)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


def align_code(a: str | int | None) -> int:
    if isinstance(a, int):
        return a
    return {"left": 0, "center": 1, "right": 2, "justify": 3}.get((a or "left").lower(), 0)


# ---- fonts -----------------------------------------------------------------------------


def find_font_file(names: list[str]) -> Path | None:
    """First existing font file among ``names`` in the usual system font folders."""
    for name in names:
        for base in _FONT_DIRS:
            if not base.exists():
                continue
            direct = base / name
            if direct.exists():
                return direct
            if base != _FONT_DIRS[0]:
                for hit in base.rglob(name):
                    return hit
    return None


def font_for(name: str | None) -> str:
    return (name or "helv").strip() or "helv"


# Base-14 families and their (regular, bold, italic, bold-italic) PyMuPDF short names.
BASE14_STYLES: dict[str, tuple[str, str, str, str]] = {
    "helv": ("helv", "hebo", "heit", "hebi"),
    "tiro": ("tiro", "tibo", "tiit", "tibi"),
    "cour": ("cour", "cobo", "coit", "cobi"),
}
_BASE14_FAMILY = {v: fam for fam, variants in BASE14_STYLES.items() for v in variants}
# FreeText rich-text (CSS) family for each base-14 family.
_CSS_FAMILY = {"helv": "Helvetica,sans-serif", "tiro": "Times,serif", "cour": "Courier,monospace"}


def font_style(name: str | None) -> tuple[str, bool, bool]:
    """``(family, bold, italic)`` of a base-14 short name (unknown names count as Helvetica)."""
    n = font_for(name).lower()
    fam = _BASE14_FAMILY.get(n, "helv")
    idx = BASE14_STYLES[fam].index(n) if n in BASE14_STYLES[fam] else 0
    return fam, idx in (1, 3), idx in (2, 3)


def styled_font(name: str | None, bold: bool | None = None, italic: bool | None = None) -> str:
    """Base-14 variant of ``name`` with bold/italic switched on or off (``None`` keeps the name's own style).

    ``styled_font("tiro", bold=True) == "tibo"``, ``styled_font("hebi", italic=False) == "hebo"``. Names
    outside the three base-14 families are returned unchanged when no style is requested."""
    n = font_for(name)
    if bold is None and italic is None:
        return n
    fam, b, i = font_style(n)
    b = b if bold is None else bold
    i = i if italic is None else italic
    return BASE14_STYLES[fam][(1 if b else 0) + (2 if i else 0)]


def needs_fallback_font(text: str) -> bool:
    return any(ord(ch) > LATIN_LIMIT for ch in text)


def _has_rtl(text: str) -> bool:
    return any(0x0590 <= ord(ch) <= 0x08FF for ch in text)


def font_kwargs(text: str, fontname: str) -> dict[str, Any]:
    """``fontname``/``fontfile`` kwargs for ``insert_text``/``insert_textbox`` able to render ``text``."""
    if not needs_fallback_font(text):
        return {"fontname": font_for(fontname)}
    if _has_rtl(text):
        ttf = find_font_file(UNICODE_TTF_CANDIDATES)
        if ttf is not None:
            return {"fontname": "FolioUni", "fontfile": str(ttf)}
    return {"fontname": "china-s"}  # Droid Sans Fallback: CJK, Cyrillic, Greek, ...


# Font programs PyMuPDF can re-embed for new text (Type 1 and Type 3 fonts are not reused).
REUSABLE_FONT_EXTS = {"ttf", "otf", "cff"}
_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")


def _strip_subset(name: str) -> str:
    return _SUBSET_PREFIX.sub("", name or "")


def page_font_table(page: pymupdf.Page) -> dict[str, tuple[int, str, str]]:
    """``{font name without subset prefix: (xref, ext, type)}`` for the fonts a page uses."""
    out: dict[str, tuple[int, str, str]] = {}
    for item in page.get_fonts(full=True):
        xref, ext, ftype, basefont = item[0], item[1], item[2], item[3]
        key = _strip_subset(basefont)
        # prefer an embedded program when the same name appears twice
        if key not in out or (out[key][1] not in REUSABLE_FONT_EXTS and ext in REUSABLE_FONT_EXTS):
            out[key] = (xref, ext, ftype)
    return out


def lookup_font(table: dict[str, tuple[int, str, str]], span_font: str) -> tuple[int, str, str] | None:
    """Entry of :func:`page_font_table` for a span's font name. MuPDF truncates long names (31 chars,
    counting the subset prefix), so a unique prefix match is accepted as well."""
    name = _strip_subset(span_font)
    if name in table:
        return table[name]
    if len(name) < 6:
        return None
    hits = [v for k, v in table.items() if k.startswith(name)]
    return hits[0] if len(hits) == 1 else None


def embedded_font_buffer(doc: pymupdf.Document, xref: int) -> tuple[str, bytes] | None:
    """``(font name, font program)`` of an embedded TrueType/OpenType/CFF font, or ``None``."""
    try:
        name, ext, ftype, buf = doc.extract_font(xref)
    except Exception:  # noqa: BLE001 - not a font / broken object
        return None
    if ftype == "Type3" or ext not in REUSABLE_FONT_EXTS or not buf:
        return None
    return _strip_subset(name), buf


def missing_glyphs(font: pymupdf.Font, text: str) -> list[str]:
    """Characters of ``text`` (line breaks aside) that ``font`` has no glyph for."""
    return sorted({ch for ch in text if ch not in "\r\n\t" and not font.has_glyph(ord(ch))})


def _same_font_name(trace_name: str, font_name: str) -> bool:
    """MuPDF truncates font names in text traces; accept a prefix match either way."""
    a, b = _strip_subset(trace_name), _strip_subset(font_name)
    if not a or not b:
        return False
    return a == b or (len(a) >= 6 and b.startswith(a)) or (len(b) >= 6 and a.startswith(b))


def shown_glyph_map(doc: pymupdf.Document, xref: int, font_name: str, max_pages: int = 200) -> dict[int, int]:
    """``{unicode: glyph id}`` of the characters the document already shows in font ``xref``.

    Subset fonts (Type0 / Identity-H) are usually embedded without a Unicode cmap, so their glyphs
    cannot be looked up by character; the text trace pairs each shown character with its glyph."""
    umap: dict[int, int] = {}
    scanned = 0
    for page in doc:
        if scanned >= max_pages:
            break
        if not any(f[0] == xref for f in page.get_fonts()):
            continue
        scanned += 1
        try:
            trace = page.get_texttrace()
        except Exception:  # noqa: BLE001 - damaged content stream
            continue
        for span in trace:
            if not _same_font_name(span.get("font", ""), font_name):
                continue
            for ch in span.get("chars", ()):
                ucs, gid = int(ch[0]), int(ch[1])
                if ucs >= 32 and ucs != 0xFFFD and gid > 0:
                    umap.setdefault(ucs, gid)
    return umap


def font_with_cmap(buf: bytes, umap: dict[int, int]) -> bytes | None:
    """``buf`` (TrueType / OpenType) with a Unicode cmap built from ``umap`` merged into its own,
    or ``None`` when the font program cannot be rewritten."""
    try:
        from fontTools.ttLib import TTFont, newTable
        from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
    except ImportError:  # pragma: no cover - fontTools ships with the requirements
        return None
    try:
        tt = TTFont(io.BytesIO(buf), lazy=False)
        order = tt.getGlyphOrder()
        mapping: dict[int, str] = {}
        if "cmap" in tt:
            mapping.update(tt["cmap"].getBestCmap() or {})
        for ucs, gid in umap.items():
            if gid < len(order):
                mapping.setdefault(ucs, order[gid])
        if not mapping:
            return None
        cmap = newTable("cmap")
        cmap.tableVersion = 0
        bmp = CmapSubtable.newSubtable(4)
        bmp.platformID, bmp.platEncID, bmp.language = 3, 1, 0
        bmp.cmap = {u: g for u, g in mapping.items() if u <= 0xFFFF}
        cmap.tables = [bmp]
        if any(u > 0xFFFF for u in mapping):
            full = CmapSubtable.newSubtable(12)
            full.platformID, full.platEncID, full.language = 3, 10, 0
            full.cmap = dict(mapping)
            cmap.tables.append(full)
        tt["cmap"] = cmap
        out = io.BytesIO()
        tt.save(out)
        return out.getvalue()
    except Exception:  # noqa: BLE001 - unusual / damaged font program
        return None


def insert_fitted_text(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    text: str,
    size: float,
    fontname: str,
    rgb,
    align: int = 0,
    rotate: int = 0,
    min_size: float = 6.0,
    shrink: bool = False,
    overlay: bool = True,
    fk: dict[str, Any] | None = None,
    lineheight: float | None = None,
) -> tuple[float, list[str]]:
    """Insert ``text`` into ``rect`` (displayed space), optionally shrinking until it fits.

    ``fk`` overrides the font kwargs (e.g. a font already registered on the page with ``insert_font``);
    ``lineheight`` is the line distance as a factor of the font size (``None``: the font's own).
    Returns ``(used_size, warnings)``. Falls back to an unclipped ``insert_text`` at the box origin when the
    text still does not fit (and says so in the warnings)."""
    warnings: list[str] = []
    if fk is None:
        fk = font_kwargs(text, fontname)
        if "fontfile" in fk or fk["fontname"] != font_for(fontname):
            warnings.append(f"used fallback font {fk['fontname']} for non-Latin text")
    ur = to_page_space(page, rect)
    rot = text_rotation(page, rotate)
    lh: dict[str, Any] = {"lineheight": lineheight} if lineheight else {}
    s = size
    while True:
        rc = page.insert_textbox(ur, text, fontsize=s, color=rgb, align=align, rotate=rot, overlay=overlay, **fk, **lh)
        if rc >= 0:
            return s, warnings
        if shrink and s - 0.5 >= min_size:
            s -= 0.5 if s <= 12 else 1
            continue
        break
    start = to_page_space(page, pymupdf.Point(rect.x0, rect.y0 + s))
    page.insert_text(start, text, fontsize=s, color=rgb, rotate=rot, overlay=overlay, **fk, **lh)
    warnings.append("text overflowed its box; inserted unclipped at the box origin")
    return s, warnings


# ---- images ----------------------------------------------------------------------------


def image_bytes_with_opacity(path: Path, opacity: float, rotation: float = 0) -> bytes:
    """Load an image with Pillow, apply opacity (and optional rotation) and return PNG bytes."""
    from PIL import Image

    img = Image.open(path).convert("RGBA")
    if rotation:
        img = img.rotate(rotation, expand=True, resample=Image.BICUBIC)
    if opacity < 1:
        alpha = img.getchannel("A").point(lambda v: int(v * max(0.0, min(1.0, opacity))))
        img.putalpha(alpha)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def place_image(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    path: Path | None = None,
    *,
    stream: bytes | None = None,
    rotate: int = 0,
    keep: bool = True,
    overlay: bool = True,
) -> None:
    """Insert a raster or SVG image into ``rect`` given in displayed space, upright on rotated pages."""
    ur = to_page_space(page, rect)
    rot = text_rotation(page, rotate)
    if path is not None and path.suffix.lower() == ".svg":
        svg = pymupdf.open(path)
        pdf = pymupdf.open("pdf", svg.convert_to_pdf())
        page.show_pdf_page(ur, pdf, 0, keep_proportion=keep, overlay=overlay, rotate=rot)
        pdf.close()
        svg.close()
        return
    kw: dict[str, Any] = {"filename": str(path)} if path is not None else {"stream": stream}
    page.insert_image(ur, rotate=rot, keep_proportion=keep, overlay=overlay, **kw)


# ---- editing existing images ------------------------------------------------------------------

_IMAGE_MEDIA = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "jpx": "image/jp2",
    "jp2": "image/jp2",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "bmp": "image/bmp",
    "gif": "image/gif",
}


def image_pil(doc: pymupdf.Document, xref: int):
    """``(PIL image, has_alpha, original ext)`` for an image xref, its SMask applied as the alpha channel."""
    from PIL import Image

    info = doc.extract_image(xref)
    if not info:
        raise ValueError(f"xref {xref} is not an image")
    pix = pymupdf.Pixmap(doc, xref)
    if pix.colorspace is None:
        raise ValueError(f"image xref {xref} is a stencil mask and cannot be edited")
    if pix.colorspace.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    img = Image.open(io.BytesIO(pix.tobytes("png")))
    img.load()
    has_alpha = img.mode in ("LA", "RGBA")
    smask = int(info.get("smask") or 0)
    if smask > 0 and not has_alpha:
        mpix = pymupdf.Pixmap(doc, smask)
        if mpix.colorspace is not None and mpix.colorspace.n != 1:
            mpix = pymupdf.Pixmap(pymupdf.csGRAY, mpix)
        mask = Image.open(io.BytesIO(mpix.tobytes("png"))).convert("L")
        if mask.size != img.size:
            mask = mask.resize(img.size, Image.Resampling.BILINEAR)
        img = img.convert("RGBA")
        img.putalpha(mask)
        has_alpha = True
    return img, has_alpha, str(info.get("ext") or "png").lower()


def image_placements(page: pymupdf.Page, xref: int) -> list[pymupdf.Matrix]:
    """Matrices mapping the image's unit square (pixel row 0 at the top) to *displayed* page space,
    one per placement of ``xref`` on ``page``, in content-stream order."""
    try:
        hits = page.get_image_rects(xref, transform=True)
    except Exception:  # noqa: BLE001 - "bad xref" for objects that do not exist
        hits = []
    return [pymupdf.Matrix(h[1]) * page.rotation_matrix for h in hits]


def _pick_placement(mats: list[pymupdf.Matrix], bbox: pymupdf.Rect | None) -> int:
    """Index of the placement whose displayed rect overlaps ``bbox`` the most (the first without one)."""
    if bbox is None or len(mats) < 2:
        return 0
    best, best_score = 0, -1.0
    for i, m in enumerate(mats):
        r = (pymupdf.Rect(0, 0, 1, 1) * m).normalize()
        inter = r & bbox
        common = 0.0 if inter.is_empty else inter.get_area()
        union = r.get_area() + bbox.get_area() - common
        score = common / union if union > 0 else 0.0
        if score > best_score:
            best, best_score = i, score
    return best


def image_display_matrix(page: pymupdf.Page, xref: int, bbox: pymupdf.Rect | None = None) -> pymupdf.Matrix:
    """Display matrix of the placement of ``xref`` on ``page`` nearest ``bbox`` (see :func:`image_placements`)."""
    mats = image_placements(page, xref)
    if not mats:
        raise ValueError(f"image xref {xref} is not shown on page {page.number + 1}")
    return mats[_pick_placement(mats, bbox)]


def remove_image_placement(page: pymupdf.Page, xref: int, index: int) -> bool:
    """Remove only the ``index``-th placement (content-stream order) of image ``xref`` from ``page``,
    keeping its other placements. ``False`` when it is not drawn directly by the page content
    (e.g. from inside a form XObject) and so cannot be told apart."""
    items = [it for it in page.get_images(full=True) if it[0] == xref]
    if not items or any(it[9] != 0 for it in items):
        return False
    names = sorted({it[7] for it in items if it[7]}, key=len, reverse=True)
    if not names:
        return False
    count = len(page.get_image_rects(xref))
    doc = page.parent
    page.clean_contents()
    streams = page.get_contents()
    if len(streams) != 1:
        return False
    data = doc.xref_stream(streams[0])
    alt = b"|".join(re.escape(n.encode("latin-1")) for n in names)
    pat = re.compile(rb"/(?:" + alt + rb")\s+Do(?![A-Za-z0-9])")
    hits = list(pat.finditer(data))
    if len(hits) != count or not 0 <= index < count:
        return False
    m = hits[index]
    doc.update_stream(streams[0], data[: m.start()] + data[m.end() :])
    return True


def orientation_ops(t: pymupdf.Matrix) -> list:
    """PIL transposes turning the stored pixels into what the page shows (axis flips / swap).

    Apply them in order to go from stored to displayed orientation; in reverse order to go back."""
    from PIL import Image

    tp = Image.Transpose
    o = pymupdf.Point(0, 0) * t
    ex = pymupdf.Point(1, 0) * t - o
    ey = pymupdf.Point(0, 1) * t - o
    ops = []
    if abs(ex.x) >= abs(ex.y):  # stored x axis runs horizontally on screen
        if ex.x < 0:
            ops.append(tp.FLIP_LEFT_RIGHT)
        if ey.y < 0:
            ops.append(tp.FLIP_TOP_BOTTOM)
    else:  # quarter-turned: swap the axes first
        ops.append(tp.TRANSPOSE)
        if ey.x < 0:
            ops.append(tp.FLIP_LEFT_RIGHT)
        if ex.y < 0:
            ops.append(tp.FLIP_TOP_BOTTOM)
    return ops


def adjust_image(img, brightness: float = 1.0, contrast: float = 1.0, grayscale: float = 0.0):
    """CSS-filter-equivalent ``brightness() contrast() grayscale()`` on the colour channels (alpha kept)."""
    from PIL import Image, ImageOps

    if brightness == 1 and contrast == 1 and grayscale <= 0:
        return img
    alpha = img.getchannel("A") if img.mode in ("RGBA", "LA") else None
    rgb = img.convert("RGB")
    if brightness != 1 or contrast != 1:
        lut = [max(0, min(255, round((v * brightness - 127.5) * contrast + 127.5))) for v in range(256)]
        rgb = rgb.point(lut * 3)
    if grayscale > 0:
        gray = ImageOps.grayscale(rgb).convert("RGB")
        rgb = Image.blend(rgb, gray, min(1.0, grayscale))
    if alpha is not None:
        rgb.putalpha(alpha)
    return rgb


def encode_image(img, has_alpha: bool, ext: str) -> bytes:
    """PNG when there is transparency (becomes an SMask again) or the source was lossless, else JPEG."""
    buf = io.BytesIO()
    if has_alpha:
        img.convert("RGBA").save(buf, "PNG", optimize=True)
    elif ext in ("jpeg", "jpg", "jpx", "jp2"):
        img.convert("L" if img.mode in ("L", "LA") else "RGB").save(buf, "JPEG", quality=92)
    else:
        img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ---- annotation / widget helpers -----------------------------------------------------------


def find_annot(page: pymupdf.Page, xref: int) -> pymupdf.Annot:
    for a in page.annots():
        if a.xref == xref:
            return a
    raise ValueError(f"No annotation with xref {xref} on page {page.number + 1}")


def find_widget(doc: pymupdf.Document, name: str) -> list[pymupdf.Widget]:
    """All widgets of a field. Each widget keeps a strong ref to its page (PyMuPDF only holds a weakref)."""
    out = []
    for page in doc:
        for w in page.widgets():
            if w.field_name == name:
                w._folio_page = page
                out.append(w)
    return out


def set_widget_value(widgets: list[pymupdf.Widget], value: Any) -> None:
    if not widgets:
        raise ValueError("field not found")
    kind = widgets[0].field_type
    if kind == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
        on = value is True or str(value).lower() in ("yes", "on", "true", "1", "checked")
        for w in widgets:
            w.field_value = w.on_state() if on else False
            w.update()
    elif kind == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
        sval = str(value)
        for w in widgets:
            w.field_value = w.on_state() == sval or (value is True and len(widgets) == 1)
            w.update()
    elif kind == pymupdf.PDF_WIDGET_TYPE_LISTBOX and isinstance(value, list):
        for w in widgets:
            w.field_value = [str(v) for v in value]
            w.update()
    else:
        for w in widgets:
            w.field_value = "" if value is None else str(value)
            w.update()


# ---- read-only inspectors used by the viewer -----------------------------------------------


def _disp_vertices(page: pymupdf.Page, verts):
    if verts and isinstance(verts[0], (list, tuple)) and verts[0] and isinstance(verts[0][0], (list, tuple)):
        return [[list(from_page_space(page, p)) for p in path] for path in verts]
    return [list(from_page_space(page, p)) for p in verts]


@router.get("/annotations/{file_id}")
def list_annotations(file_id: str, password: str | None = None):
    doc = open_pdf(file_id, password)
    out = []
    try:
        for pno, page in enumerate(doc, start=1):
            for a in page.annots():
                colors = a.colors or {}
                color = rgb_to_hex(colors.get("stroke")) or rgb_to_hex(colors.get("fill"))
                info = a.info or {}
                item = {
                    "page": pno,
                    "xref": a.xref,
                    "type": a.type[1],
                    "rect": disp_list(page, a.rect),
                    "contents": info.get("content", ""),
                    "author": info.get("title", ""),
                    "color": color,
                    "fill": rgb_to_hex(colors.get("fill")),
                    "opacity": 1.0 if a.opacity is None or a.opacity < 0 else a.opacity,
                    "created": info.get("creationDate", ""),
                    "modified": info.get("modDate", ""),
                    "has_popup": bool(a.has_popup),
                }
                verts = a.vertices
                if verts:
                    item["vertices"] = _disp_vertices(page, verts)
                out.append(item)
    finally:
        doc.close()
    return out


@router.get("/text-spans/{file_id}/{page}")
def text_spans(file_id: str, page: int, password: str | None = None):
    doc = open_pdf(file_id, password)
    try:
        pg = get_page(doc, page)
        d = pg.get_text("dict")
        fonts = page_font_table(pg)
        blocks = []
        for b in d.get("blocks", []):
            if b.get("type") != 0:
                continue
            lines = []
            for ln in b.get("lines", []):
                spans = []
                for sp in ln.get("spans", []):
                    flags = int(sp.get("flags", 0))
                    fname = sp.get("font", "")
                    low = fname.lower()
                    finfo = lookup_font(fonts, fname)
                    spans.append(
                        {
                            "bbox": disp_list(pg, sp["bbox"]),
                            "text": sp.get("text", ""),
                            "font": fname,
                            "size": sp.get("size", 0),
                            "color": int_to_hex(sp.get("color", 0)),
                            "flags": flags,
                            "bold": bool(flags & 16) or "bold" in low or "black" in low or "heavy" in low,
                            "italic": bool(flags & 2) or "italic" in low or "oblique" in low,
                            # xref of the PDF font object, and whether its font program is embedded
                            # and reusable for edited text (TrueType / OpenType / CFF, not Type 3)
                            "font_xref": finfo[0] if finfo else None,
                            "embedded": bool(finfo and finfo[1] in REUSABLE_FONT_EXTS),
                        }
                    )
                lines.append({"bbox": disp_list(pg, ln["bbox"]), "spans": spans})
            blocks.append({"bbox": disp_list(pg, b["bbox"]), "lines": lines})
        return {"width": pg.rect.width, "height": pg.rect.height, "rotation": pg.rotation, "blocks": blocks}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    finally:
        doc.close()


@router.get("/images/{file_id}/{page}")
def page_images(file_id: str, page: int, password: str | None = None):
    doc = open_pdf(file_id, password)
    try:
        pg = get_page(doc, page)
        out = []
        for info in pg.get_image_info(xrefs=True):
            out.append(
                {
                    "xref": info.get("xref", 0),
                    "bbox": disp_list(pg, info["bbox"]),
                    "width": info.get("width"),
                    "height": info.get("height"),
                    "colorspace": info.get("cs-name"),
                    "bpc": info.get("bpc"),
                }
            )
        return out
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    finally:
        doc.close()


def _link_kind(kind: int) -> str:
    return {
        pymupdf.LINK_URI: "uri",
        pymupdf.LINK_GOTO: "goto",
        pymupdf.LINK_GOTOR: "gotor",
        pymupdf.LINK_LAUNCH: "launch",
        pymupdf.LINK_NAMED: "named",
    }.get(kind, "none")


@router.get("/image/{file_id}/{page}/{xref}")
def image_data(file_id: str, page: int, xref: int, original: bool = False, password: str | None = None):
    """An image of a page: as displayed (upright PNG with its transparency) or, with ``original``, the
    stored image file as a download."""
    doc = open_pdf(file_id, password)
    try:
        pg = get_page(doc, page)
        if original:
            if not any(it[0] == xref for it in pg.get_images(full=True)):
                raise ValueError(f"image xref {xref} is not shown on page {page}")
            info = doc.extract_image(xref)
            if not info:
                raise ValueError(f"xref {xref} is not an image")
            ext = str(info.get("ext") or "bin").lower()
            return Response(
                info["image"],
                media_type=_IMAGE_MEDIA.get(ext, "application/octet-stream"),
                headers={"Content-Disposition": f'attachment; filename="image-p{page}-{xref}.{ext}"'},
            )
        t = image_display_matrix(pg, xref)
        img, _, _ = image_pil(doc, xref)
        for step in orientation_ops(t):
            img = img.transpose(step)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "private, max-age=600"})
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    finally:
        doc.close()


@router.get("/links/{file_id}")
def list_links(file_id: str, password: str | None = None):
    doc = open_pdf(file_id, password)
    out = []
    try:
        for pno, page in enumerate(doc, start=1):
            for ln in page.get_links():  # get_links() already reports displayed-space rects
                item = {
                    "page": pno,
                    "xref": ln.get("xref", 0),
                    "rect": list(pymupdf.Rect(ln["from"]).normalize()),
                    "kind": _link_kind(ln.get("kind", 0)),
                }
                if "uri" in ln:
                    item["uri"] = ln["uri"]
                if "page" in ln and ln["page"] is not None and ln["page"] >= 0:
                    item["target_page"] = ln["page"] + 1
                if "file" in ln:
                    item["file"] = ln["file"]
                if "name" in ln:
                    item["name"] = ln["name"]
                out.append(item)
    finally:
        doc.close()
    return out


MAX_DRAWING_SEGMENTS = 20_000


def _drawing_segments(page: pymupdf.Page, limit: int = MAX_DRAWING_SEGMENTS) -> tuple[list[list[float]], bool]:
    """Vector paths of a page as straight segments in displayed space (for snapping).

    Lines stay as they are, rectangles and quads become their four edges and Bezier curves are
    flattened into four chords, so endpoints, midpoints and intersections can be found client side.
    Zero-length and duplicate segments are dropped; ``truncated`` tells when ``limit`` was hit."""
    out: list[list[float]] = []
    seen: set[tuple[float, ...]] = set()

    def add(a, b) -> bool:
        pa = from_page_space(page, pymupdf.Point(a))
        pb = from_page_space(page, pymupdf.Point(b))
        seg = (round(pa.x, 2), round(pa.y, 2), round(pb.x, 2), round(pb.y, 2))
        if seg[:2] == seg[2:]:
            return True
        key = seg if seg[:2] <= seg[2:] else (seg[2], seg[3], seg[0], seg[1])
        if key in seen:
            return True
        seen.add(key)
        out.append(list(seg))
        return len(out) < limit

    def bezier(p0, c1, c2, p3, t: float) -> pymupdf.Point:
        u = 1 - t
        return p0 * (u**3) + c1 * (3 * u * u * t) + c2 * (3 * u * t * t) + p3 * (t**3)

    for path in page.get_drawings():
        for item in path.get("items", []):
            kind = item[0]
            ok = True
            if kind == "l":
                ok = add(item[1], item[2])
            elif kind == "c":
                p0, c1, c2, p3 = (pymupdf.Point(x) for x in item[1:5])
                pts = [bezier(p0, c1, c2, p3, t / 4) for t in range(5)]
                for a, b in zip(pts, pts[1:], strict=False):
                    ok = add(a, b) and ok
            elif kind == "re":
                r = pymupdf.Rect(item[1])
                ok = add(r.tl, r.tr) and add(r.tr, r.br) and add(r.br, r.bl) and add(r.bl, r.tl)
            elif kind == "qu":
                q = item[1]
                ok = add(q.ul, q.ur) and add(q.ur, q.lr) and add(q.lr, q.ll) and add(q.ll, q.ul)
            if not ok:
                return out, True
    return out, False


@router.get("/drawings/{file_id}/{page}")
def page_drawings(file_id: str, page: int, password: str | None = None):
    """Simplified vector geometry of a page (segments in displayed points) for measurement snapping."""
    doc = open_pdf(file_id, password)
    try:
        pg = get_page(doc, page)
        segments, truncated = _drawing_segments(pg)
        return {"width": pg.rect.width, "height": pg.rect.height, "segments": segments, "truncated": truncated}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    finally:
        doc.close()


# ---- form designer: everything the Prepare Form properties show ------------------------------

_JS_STR = r'"((?:[^"\\]|\\.)*)"'
_AF_NUMBER = re.compile(
    r"AFNumber_Format\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*" + _JS_STR + r"\s*,\s*(true|false)\s*\)"
)
_AF_PERCENT = re.compile(r"AFPercent_Format\(\s*(\d+)\s*,\s*(\d+)")
_AF_DATE = re.compile(r"AFDate_FormatEx\(\s*" + _JS_STR + r"\s*\)")
_AF_DATE_OLD = re.compile(r"AFDate_Format\(\s*(\d+)\s*\)")
_AF_TIME = re.compile(r"AFTime_FormatEx\(\s*" + _JS_STR + r"\s*\)")
_AF_TIME_OLD = re.compile(r"AFTime_Format\(\s*(\d+)\s*\)")
_AF_SPECIAL = re.compile(r"AFSpecial_Format\(\s*(\d)\s*\)")
_AF_MASK = re.compile(r"AFSpecial_KeystrokeEx\(\s*" + _JS_STR + r"\s*\)")
_AF_CALC = re.compile(r'AFSimple_Calculate\(\s*"(\w+)"\s*,\s*new\s+Array\((.*)\)\s*\)', re.S)
_AF_RANGE = re.compile(r"AFRange_Validate\(\s*(true|false)\s*,\s*([-\d.eE]+)\s*,\s*(true|false)\s*,\s*([-\d.eE]+)\s*\)")
# legacy AFDate_Format / AFTime_Format indexes (Acrobat's built-in lists)
_AF_DATE_FORMATS = [
    "m/d", "m/d/yy", "mm/dd/yy", "mm/yy", "d-mmm", "d-mmm-yy", "dd-mmm-yy", "yy-mm-dd", "mmm-yy", "mmmm-yy",
    "mmm d, yyyy", "mmmm d, yyyy", "m/d/yy h:MM tt", "m/d/yy HH:MM",
]
_AF_TIME_FORMATS = ["HH:MM", "h:MM tt", "HH:MM:ss", "h:MM:ss tt"]
_SPECIAL = {0: "zip", 1: "zip4", 2: "phone", 3: "ssn"}
_CALC_OPS = {"SUM": "sum", "PRD": "product", "AVG": "average", "MIN": "min", "MAX": "max"}


def _js_unescape(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def _script_of(doc: pymupdf.Document, xref: int, path: str) -> str | None:
    """JavaScript of an action (``A`` or ``AA/F`` ...) on ``xref``; the /JS may be a string or a stream."""
    t, v = doc.xref_get_key(xref, f"{path}/JS")
    if t == "string":
        return v
    if t == "xref":
        try:
            return doc.xref_stream(int(v.split()[0])).decode("latin-1")
        except Exception:  # noqa: BLE001
            return None
    return None


def _aa_script(doc: pymupdf.Document, widget_xref: int, field_xref: int, trigger: str) -> str | None:
    for x in (widget_xref, field_xref):
        s = _script_of(doc, x, f"AA/{trigger}")
        if s:
            return s
    return None


def parse_format(script: str | None, keystroke: str | None) -> dict[str, Any] | None:
    """The Acrobat ``AF*`` format behind a field's format script (``kind: custom`` otherwise)."""
    if not script and not keystroke:
        return None
    s = script or ""
    if m := _AF_NUMBER.search(s):
        return {
            "kind": "number", "decimals": int(m[1]), "separator_style": int(m[2]), "negative_style": int(m[3]),
            "currency_symbol": _js_unescape(m[5]), "currency_prepend": m[6] == "true",
        }
    if m := _AF_PERCENT.search(s):
        return {"kind": "percent", "decimals": int(m[1]), "separator_style": int(m[2])}
    if m := _AF_DATE.search(s):
        return {"kind": "date", "date_format": _js_unescape(m[1])}
    if (m := _AF_DATE_OLD.search(s)) and int(m[1]) < len(_AF_DATE_FORMATS):
        return {"kind": "date", "date_format": _AF_DATE_FORMATS[int(m[1])]}
    if m := _AF_TIME.search(s):
        return {"kind": "time", "time_format": _js_unescape(m[1])}
    if (m := _AF_TIME_OLD.search(s)) and int(m[1]) < len(_AF_TIME_FORMATS):
        return {"kind": "time", "time_format": _AF_TIME_FORMATS[int(m[1])]}
    if (m := _AF_SPECIAL.search(s)) and int(m[1]) in _SPECIAL:
        return {"kind": _SPECIAL[int(m[1])]}
    if m := _AF_MASK.search(s or keystroke or ""):
        return {"kind": "mask", "mask": _js_unescape(m[1])}
    return {"kind": "custom", "format_script": script, "keystroke_script": keystroke}


_SFN_SCRIPT = re.compile(r"^\s*event\.value\s*=\s*(.*?);?\s*$", re.S)
_SFN_FIELD = re.compile(r"\(\+this\.getField\(" + _JS_STR + r"\)\.value \|\| 0\)")
_SFN_IDENT = re.compile(r"[A-Za-z_]\w*")
# What may remain of a simplified-notation script once its field references are taken out.
_SFN_REST = re.compile(r"^(?:\s|\d|\.|[-+*/()%,eE]|Math\.(?:min|max|abs|round|floor|ceil|sqrt|pow)\b|@@\d+@@)*$")


def _parse_sfn(script: str) -> str | None:
    """The simplified field notation a ``forms-pro`` sfn calculation was generated from."""
    m = _SFN_SCRIPT.match(script)
    if not m or "getField" not in m[1]:
        return None
    names: list[str] = []

    def take(fm: re.Match) -> str:
        names.append(_js_unescape(fm[1]))
        return f"@@{len(names) - 1}@@"

    body = _SFN_FIELD.sub(take, m[1])
    if not names or not _SFN_REST.match(body):
        return None

    def name_of(i: int) -> str:
        n = names[i]
        if _SFN_IDENT.fullmatch(n) and n not in ("min", "max", "abs", "round", "floor", "ceil", "sqrt", "pow", "Math"):
            return n
        return '"' + n.replace("\\", "\\\\").replace('"', '\\"') + '"'

    body = re.sub(r"Math\.(\w+)", r"\1", body)
    return re.sub(r"@@(\d+)@@", lambda x: name_of(int(x[1])), body).strip()


def parse_calculation(script: str | None) -> dict[str, Any] | None:
    if not script:
        return None
    if m := _AF_CALC.search(script):
        names = [_js_unescape(x) for x in re.findall(_JS_STR, m[2])]
        return {"kind": "predefined", "op": _CALC_OPS.get(m[1].upper(), "sum"), "fields": names, "script": script}
    if (expr := _parse_sfn(script)) is not None:
        return {"kind": "sfn", "expression": expr, "script": script}
    return {"kind": "custom", "script": script}


def parse_validation(script: str | None) -> dict[str, Any] | None:
    if not script:
        return None
    if m := _AF_RANGE.search(script):
        return {
            "kind": "range",
            "min": float(m[2]) if m[1] == "true" else None,
            "max": float(m[4]) if m[3] == "true" else None,
            "script": script,
        }
    return {"kind": "custom", "script": script}


def _button_action(doc: pymupdf.Document, xref: int, page_of: dict[int, int]) -> dict[str, Any] | None:
    t, s = doc.xref_get_key(xref, "A/S")
    if t != "name":
        return None
    kind = s.lstrip("/")
    if kind == "SubmitForm":
        url = doc.xref_get_key(xref, "A/F/F")
        if url[0] != "string":
            url = doc.xref_get_key(xref, "A/F")
        flags_t, flags_v = doc.xref_get_key(xref, "A/Flags")
        flags = int(flags_v) if flags_t == "int" else 0
        fmt = "html" if flags & 4 else "xfdf" if flags & 32 else "pdf" if flags & 256 else "fdf"
        return {"type": "submit", "url": url[1] if url[0] == "string" else None, "format": fmt}
    if kind == "ResetForm":
        return {"type": "reset"}
    if kind == "JavaScript":
        js = _script_of(doc, xref, "A") or ""
        if "buttonImportIcon" in js:
            return {"type": "import-image"}
        return {"type": "javascript", "script": js}
    if kind == "URI":
        v = doc.xref_get_key(xref, "A/URI")
        return {"type": "uri", "url": v[1] if v[0] == "string" else None}
    if kind == "GoTo":
        v = doc.xref_get_key(xref, "A/D")[1]
        m = re.match(r"\[\s*(\d+)\s+0\s+R", v or "")
        return {"type": "goto", "page": page_of.get(int(m[1])) if m else None}
    return {"type": "other", "action": kind}


def _hex(c) -> str | None:
    if not c:
        return None
    try:
        return rgb_to_hex(c)
    except Exception:  # noqa: BLE001
        return None


@router.get("/field-details/{file_id}")
def field_details(file_id: str, password: str | None = None):
    """Every widget with the properties the viewer's form designer edits (appearance, flags,
    options with export values, visibility, format / validate / calculate scripts parsed into
    their ``AF*`` settings, button actions) plus each page's tab order and the calculation order."""
    from . import forms_advanced as fa

    doc = open_pdf(file_id, password)
    try:
        page_of = {doc.page_xref(i): i + 1 for i in range(doc.page_count)}
        counts: dict[str, int] = {}
        fields: list[dict[str, Any]] = []
        tabs: dict[str, str | None] = {}
        for pno, page in enumerate(doc, start=1):
            order = fa._page_annot_xrefs(doc, page)
            t, v = doc.xref_get_key(page.xref, "Tabs")
            tabs[str(pno)] = {"/R": "rows", "/C": "columns", "/S": "structure"}.get(v) if t == "name" else None
            widgets = list(page.widgets())
            pos = {x: i for i, x in enumerate(x for x in order if x in {w.xref for w in widgets})}
            for w in widgets:
                name = w.field_name or ""
                idx = counts.get(name, 0)
                counts[name] = idx + 1
                fx = fa._field_xref(doc, w.xref)
                ff = int(w.field_flags or 0)
                ft, fv = doc.xref_get_key(w.xref, "F")
                aflags = int(fv) if ft == "int" else 0
                q = fa._inherited(doc, w.xref, "Q")[1]
                kind = _FIELD_KINDS.get(w.field_type, "unknown")
                if kind == "button" and not ff & fa.FF_PUSHBUTTON:
                    kind = "unknown"
                info: dict[str, Any] = {
                    "name": name,
                    "widget": idx,
                    "xref": w.xref,
                    "type": kind,
                    "page": pno,
                    "rect": disp_list(page, w.rect),
                    "value": w.field_value if not isinstance(w.field_value, bytes) else None,
                    "tooltip": w.field_label or "",
                    "required": bool(ff & FIELD_REQUIRED),
                    "readonly": bool(ff & FIELD_READONLY),
                    "multiline": bool(ff & FIELD_MULTILINE),
                    "max_len": w.text_maxlen or None,
                    "visibility": "hidden" if aflags & ANNOT_HIDDEN else "noview" if aflags & ANNOT_NOVIEW
                    else "visible" if aflags & ANNOT_PRINT else "noprint",
                    "font": FIELD_FONT_KEYS.get(w.text_font or "", "helv"),
                    "font_size": float(w.text_fontsize or 0),
                    "text_color": _hex(w.text_color) or "#000000",
                    "border_color": _hex(w.border_color),
                    "fill_color": _hex(w.fill_color),
                    "border_width": float(w.border_width or 0),
                    "border_style": {"S": "solid", "D": "dashed", "B": "beveled", "I": "inset", "U": "underline"}.get(
                        (w.border_style or "S")[:1].upper(), "solid"),
                    "align": {"1": "center", "2": "right"}.get(q, "left"),
                    "tab_index": pos.get(w.xref),
                }
                if w.field_type in (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX):
                    opts = []
                    for o in w.choice_values or []:
                        if isinstance(o, (list, tuple)) and len(o) >= 2:
                            opts.append({"value": str(o[0]), "label": str(o[1])})
                        else:
                            opts.append({"value": str(o), "label": str(o)})
                    info["options"] = opts
                if w.field_type in (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON):
                    try:
                        info["export_value"] = str(w.on_state())
                    except Exception:  # noqa: BLE001
                        info["export_value"] = "Yes"
                if w.field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE:
                    info["signed"] = doc.xref_get_key(fx, "V")[0] != "null"
                if kind == "button":
                    info["caption"] = w.button_caption or ""
                    info["action"] = _button_action(doc, w.xref, page_of)
                    bt, bv = doc.xref_get_key(w.xref, fa.BARCODE_KEY)
                    if bt == "string":
                        info["type"] = "barcode"
                        try:
                            info["barcode"] = json.loads(bv)
                        except ValueError:
                            info["barcode"] = None
                    elif doc.xref_get_key(w.xref, "MK/TP")[1] == "1":
                        info["type"] = "image"
                fmt = _aa_script(doc, w.xref, fx, "F")
                key = _aa_script(doc, w.xref, fx, "K")
                info["format"] = parse_format(fmt, key)
                info["validate"] = parse_validation(_aa_script(doc, w.xref, fx, "V"))
                info["calculate"] = parse_calculation(_aa_script(doc, w.xref, fx, "C"))
                fields.append(info)
        by_field_xref = {fa._field_xref(doc, f["xref"]): f["name"] for f in fields}
        calc_order = [by_field_xref[x] for x in fa._current_calc_order(doc) if x in by_field_xref]
        return {"fields": fields, "tabs": tabs, "calc_order": calc_order, "count": len(fields)}
    finally:
        doc.close()


_FIELD_KINDS = {
    pymupdf.PDF_WIDGET_TYPE_TEXT: "text",
    pymupdf.PDF_WIDGET_TYPE_CHECKBOX: "checkbox",
    pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON: "radio",
    pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "combobox",
    pymupdf.PDF_WIDGET_TYPE_LISTBOX: "listbox",
    pymupdf.PDF_WIDGET_TYPE_SIGNATURE: "signature",
    pymupdf.PDF_WIDGET_TYPE_BUTTON: "button",
}


# ---- /apply -------------------------------------------------------------------------------


class _PageOp(BaseModel):
    page: int = Field(ge=1)


class MarkupOp(_PageOp):
    type: Literal["highlight", "underline", "strikeout", "squiggly"]
    rects: list[Rect4]
    color: str = "#ffff00"
    opacity: float = 1.0
    author: str | None = None
    contents: str | None = None


class InkOp(_PageOp):
    type: Literal["ink"]
    paths: list[list[Point2]]
    color: str = "#ff0000"
    width: float = 2.0
    opacity: float = 1.0
    author: str | None = None


class ShapeOp(_PageOp):
    type: Literal["rect", "ellipse"]
    rect: Rect4
    stroke: str | None = "#ff0000"
    fill: str | None = None
    width: float = 1.5
    opacity: float = 1.0
    author: str | None = None


class LineOp(_PageOp):
    type: Literal["line", "arrow"]
    from_: Point2 = Field(alias="from")
    to: Point2
    stroke: str = "#ff0000"
    width: float = 1.5
    opacity: float = 1.0

    model_config = {"populate_by_name": True}


class PolyOp(_PageOp):
    type: Literal["polygon", "polyline"]
    points: list[Point2]
    stroke: str = "#ff0000"
    fill: str | None = None
    width: float = 1.5
    opacity: float = 1.0


class NoteOp(_PageOp):
    type: Literal["note"]
    point: Point2
    contents: str
    author: str | None = None
    icon: str = "Note"


class FreeTextOp(_PageOp):
    type: Literal["freetext"]
    rect: Rect4
    text: str
    font_size: float = 12
    color: str = "#000000"
    font: str = "helv"
    align: str = "left"
    border_color: str | None = None
    fill_color: str | None = None
    opacity: float = 1.0
    bold: bool | None = None
    italic: bool | None = None
    underline: bool = False
    strike: bool = False


class TextOp(_PageOp):
    type: Literal["text"]
    rect: Rect4
    text: str
    font_size: float = 12
    color: str = "#000000"
    font: str = "helv"
    align: str = "left"
    rotate: int = 0
    bold: bool | None = None
    italic: bool | None = None
    underline: bool = False
    strike: bool = False


class ImageOp(_PageOp):
    type: Literal["image", "signature"]
    rect: Rect4
    image_file_id: str
    rotate: int = 0
    keep_proportion: bool = True


class StampOp(_PageOp):
    """A rubber stamp (e.g. APPROVED / PAID) baked into the page: rounded double border, bold label and
    an optional second line such as the date and name. ``rotate`` tilts it (degrees, clockwise)."""

    type: Literal["stamp"]
    rect: Rect4
    text: str = Field(min_length=1, max_length=60)
    subtext: str | None = Field(default=None, max_length=120)
    color: str = "#dc2626"
    opacity: float = Field(default=0.9, ge=0.05, le=1)
    rotate: float = Field(default=0, ge=-45, le=45)


class DeleteImageOp(_PageOp):
    type: Literal["delete_image"]
    xref: int


class ReplaceImageOp(_PageOp):
    type: Literal["replace_image"]
    xref: int
    image_file_id: str


class LinkOp(_PageOp):
    type: Literal["link"]
    rect: Rect4
    uri: str | None = None
    target_page: int | None = Field(default=None, ge=1)
    remove_xref: int | None = None


class DeleteLinkOp(_PageOp):
    type: Literal["delete_link"]
    xref: int


class RedactOp(_PageOp):
    type: Literal["redact"]
    rects: list[Rect4]
    fill: str = "#000000"
    text: str | None = None
    remove_images: bool = True


class EraseOp(_PageOp):
    type: Literal["erase"]
    rect: Rect4


class ReplaceTextOp(_PageOp):
    type: Literal["replace_text"]
    rect: Rect4
    text: str
    font_size: float | None = None
    color: str | None = None
    font: str = "helv"
    align: str = "left"
    background: str = "#ffffff"
    bold: bool | None = None
    italic: bool | None = None
    underline: bool = False
    strike: bool = False
    # xref of the span's embedded font: reuse that typeface for the new text when it has every glyph
    font_xref: int | None = Field(default=None, ge=1)
    # line distance as a factor of the font size, for multi-line (block) replacements
    line_height: float | None = Field(default=None, ge=0.5, le=4)
    # where the new text is laid out when it needs more room than the erased ``rect`` (an edited
    # paragraph that gained lines); ``rect`` alone is erased, so neighbouring content is kept
    box: Rect4 | None = None


class EditImageOp(_PageOp):
    """Edit an existing image in place. ``crop`` is relative (0-1) to the image as displayed on the page;
    then the image is flipped, rotated clockwise and colour-adjusted (``brightness``/``contrast`` are
    factors like CSS filters, ``grayscale`` 0-1). The SMask (transparency) is transformed with it."""

    type: Literal["edit_image"]
    xref: int = Field(ge=1)
    crop: Rect4 | None = None
    rotate: Literal[0, 90, 180, 270] = 0
    flip_h: bool = False
    flip_v: bool = False
    brightness: float = Field(default=1.0, ge=0, le=3)
    contrast: float = Field(default=1.0, ge=0, le=3)
    grayscale: float = Field(default=0.0, ge=0, le=1)
    # displayed rect of the placement the user selected (an image can be shown several times)
    bbox: Rect4 | None = None
    # where the edited image goes (displayed space), when it was resized; default: its own footprint
    rect: Rect4 | None = None

    @model_validator(mode="after")
    def _check_crop(self) -> EditImageOp:
        if self.crop is not None:
            x0, y0, x1, y1 = self.crop
            if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
                raise ValueError("crop must be a relative rect within [0, 1] with x0 < x1 and y0 < y1")
            if (x0, y0, x1, y1) == (0, 0, 1, 1):
                self.crop = None
        return self


class DeleteAnnotOp(_PageOp):
    type: Literal["delete_annot"]
    xref: int


class UpdateAnnotOp(_PageOp):
    type: Literal["update_annot"]
    xref: int
    contents: str | None = None
    color: str | None = None
    fill: str | None = None
    opacity: float | None = None
    rect: Rect4 | None = None
    author: str | None = None


class RotatePageOp(_PageOp):
    type: Literal["rotate_page"]
    angle: int


class DeletePageOp(_PageOp):
    type: Literal["delete_page"]


class InsertBlankPageOp(BaseModel):
    type: Literal["insert_blank_page"]
    after_page: int = Field(default=0, ge=0)
    width: float | None = None
    height: float | None = None


class MovePageOp(_PageOp):
    type: Literal["move_page"]
    to: int = Field(ge=1)


class ReorderPagesOp(BaseModel):
    """New page order, as original (1-based) page numbers. Applied after every other op and after
    page deletions, so all other ops keep addressing pages by their original numbers."""

    type: Literal["reorder_pages"]
    order: list[int] = Field(min_length=1)


class FormValueOp(BaseModel):
    type: Literal["form_value"]
    field_name: str
    value: Any = None


class CropPageOp(_PageOp):
    type: Literal["crop_page"]
    rect: Rect4


FieldFont = Literal["helv", "hebo", "tiro", "tibo", "cour", "cobo"]
FIELD_FONTS = {"helv": "Helv", "hebo": "HeBo", "tiro": "TiRo", "tibo": "TiBo", "cour": "Cour", "cobo": "CoBo"}
FIELD_FONT_KEYS = {v: k for k, v in FIELD_FONTS.items()}


class FieldAction(BaseModel):
    """Push-button action (same vocabulary as ``/api/forms-pro/add-fields``)."""

    type: Literal["submit", "reset", "javascript", "goto", "uri", "import-image", "none"] = "none"
    url: str | None = Field(default=None, max_length=2000)
    format: Literal["html", "fdf", "xfdf", "pdf"] = "fdf"
    fields: list[str] | None = None
    script: str | None = Field(default=None, max_length=20000)
    page: int | None = Field(default=None, ge=1)


class UpdateFieldOp(BaseModel):
    """Change an existing form field (Acrobat's Prepare Form properties).

    The widget is addressed as the ``widget``-th widget (0-based, document order) of the field
    *as named in the file being edited*: renames and deletions in the same request are applied
    after every other op, so all ops keep using the original names. Field-level properties
    (name, tooltip, flags, options, max length) apply to the whole field; geometry, colours,
    font, visibility, caption and action apply to the addressed widget."""

    type: Literal["update_field"]
    page: int | None = Field(default=None, ge=1)
    field_name: str = Field(min_length=1)
    widget: int = Field(default=0, ge=0)
    rect: Rect4 | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    tooltip: str | None = Field(default=None, max_length=2000)
    required: bool | None = None
    readonly: bool | None = None
    visibility: Literal["visible", "hidden", "noprint", "noview"] | None = None
    border_color: str | None = None  # "#rrggbb" or "none"
    fill_color: str | None = None
    text_color: str | None = None
    border_width: float | None = Field(default=None, ge=0, le=12)
    border_style: Literal["solid", "dashed", "beveled", "inset", "underline"] | None = None
    font: FieldFont | None = None
    font_size: float | None = Field(default=None, ge=0, le=144)  # 0 = auto
    align: Literal["left", "center", "right"] | None = None
    multiline: bool | None = None
    max_len: int | None = Field(default=None, ge=0, le=100000)  # 0 removes the limit
    # choice fields: labels, or [export value, label] pairs
    options: list[str | tuple[str, str]] | None = Field(default=None, max_length=500)
    caption: str | None = Field(default=None, max_length=200)
    action: FieldAction | None = None


class DeleteFieldOp(BaseModel):
    """Remove a form field's widget (``widget`` index) or the whole field (``widget`` omitted)."""

    type: Literal["delete_field"]
    page: int | None = Field(default=None, ge=1)
    field_name: str = Field(min_length=1)
    widget: int | None = Field(default=None, ge=0)


MEASURE_PT_PER_UNIT = {"pt": 1.0, "in": 72.0, "mm": 72 / 25.4, "cm": 72 / 2.54}


def _fmt_num(v: float, digits: int = 6) -> str:
    return f"{v:.{digits}f}".rstrip("0").rstrip(".") or "0"


class MeasureScale(BaseModel):
    """Calibration ``doc_value doc_unit = real_value real_unit`` (e.g. 1 in = 10 ft)."""

    doc_value: float = Field(default=1.0, gt=0, le=1_000_000)
    doc_unit: Literal["pt", "in", "mm", "cm"] = "in"
    real_value: float = Field(default=1.0, gt=0, le=1_000_000_000)
    real_unit: Literal["pt", "in", "ft", "yd", "mi", "mm", "cm", "m", "km"] = "in"
    precision: int = Field(default=2, ge=0, le=6)

    def factor(self) -> float:
        """Real units per PDF point."""
        return self.real_value / (self.doc_value * MEASURE_PT_PER_UNIT[self.doc_unit])

    def ratio(self) -> str:
        return f"{_fmt_num(self.doc_value)} {self.doc_unit} = {_fmt_num(self.real_value)} {self.real_unit}"


class MeasureOp(_PageOp):
    """A measurement comment (Acrobat's Measure tool): a Line (distance), PolyLine (perimeter) or
    Polygon (area) annotation with a ``/Measure`` dictionary and the measured value as its text."""

    type: Literal["measure"]
    kind: Literal["distance", "perimeter", "area"]
    points: list[Point2] = Field(min_length=2, max_length=500)
    scale: MeasureScale = Field(default_factory=MeasureScale)
    stroke: str = "#e11d48"
    fill: str | None = None
    width: float = Field(default=1.0, ge=0.1, le=20)
    opacity: float = Field(default=1.0, ge=0, le=1)
    label: str | None = Field(default=None, max_length=500)
    author: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _enough_points(self):
        if self.kind == "distance" and len(self.points) != 2:
            raise ValueError("a distance measurement needs exactly 2 points")
        if self.kind != "distance" and len(self.points) < 3:
            raise ValueError(f"a {self.kind} measurement needs at least 3 points")
        return self


class SetMetadataOp(BaseModel):
    type: Literal["set_metadata"]
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None


EditOp = Annotated[
    MarkupOp
    | InkOp
    | ShapeOp
    | LineOp
    | PolyOp
    | NoteOp
    | FreeTextOp
    | TextOp
    | ImageOp
    | StampOp
    | DeleteImageOp
    | ReplaceImageOp
    | EditImageOp
    | LinkOp
    | DeleteLinkOp
    | RedactOp
    | EraseOp
    | ReplaceTextOp
    | DeleteAnnotOp
    | UpdateAnnotOp
    | RotatePageOp
    | DeletePageOp
    | InsertBlankPageOp
    | MovePageOp
    | ReorderPagesOp
    | FormValueOp
    | UpdateFieldOp
    | DeleteFieldOp
    | CropPageOp
    | MeasureOp
    | SetMetadataOp,
    Field(discriminator="type"),
]


class ApplyRequest(BaseModel):
    file_id: str
    password: str | None = None
    ops: list[EditOp]
    flatten: bool = False
    strict: bool = False
    output_name: str | None = None


class _Ctx:
    def __init__(self, doc: pymupdf.Document) -> None:
        self.doc = doc
        self.warnings: list[str] = []
        self.pending_redact_pages: set[int] = set()
        self.redact_image_mode: dict[int, int] = {}
        self.deleted_pages: set[int] = set()
        self.signatures = 0
        self.original_page_count = doc.page_count
        self.page_order: list[int] | None = None
        self.page_count_changed = False  # pages inserted/moved by other ops: original numbers no longer line up
        # embedded fonts reused for replaced text: xref -> (name, buffer, Font) or False when unusable
        self.embedded_fonts: dict[int, Any] = {}
        self.page_fonts: set[tuple[int, int]] = set()  # (page index, font xref) already inserted
        # form designer: applied after every other op so all ops address fields by their original names
        self.field_renames: list[tuple[int, str, str]] = []  # (field dict xref, old full name, new full name)
        self.field_deletes: list[tuple[int, int]] = []  # (page index, widget xref)
        self.fields_changed = False

    def page(self, no: int) -> pymupdf.Page:
        return get_page(self.doc, no)

    def flush_redactions(self, pno: int) -> None:
        if pno in self.pending_redact_pages:
            self._apply_redactions(pno)

    def flush_all(self) -> None:
        for pno in sorted(self.pending_redact_pages):
            self._apply_redactions(pno)

    def _apply_redactions(self, pno: int) -> None:
        page = self.page(pno)
        images = self.redact_image_mode.get(pno, pymupdf.PDF_REDACT_IMAGE_PIXELS)
        page.apply_redactions(images=images, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
        self.pending_redact_pages.discard(pno)
        self.redact_image_mode.pop(pno, None)


def _finish_annot(
    a: pymupdf.Annot, stroke=None, fill=None, opacity: float = 1.0, author=None, contents=None, width=None
):
    if stroke is not None or fill is not None:
        kw = {}
        if stroke is not None:
            kw["stroke"] = stroke
        if fill is not None:
            kw["fill"] = fill
        a.set_colors(**kw)
    if width is not None:
        a.set_border(width=width)
    if opacity is not None and opacity < 1:
        a.set_opacity(opacity)
    info = {}
    if author:
        info["title"] = author
    if contents:
        info["content"] = contents
    if info:
        a.set_info(**info)
    a.update()
    return a


def _pt(page: pymupdf.Page, p) -> pymupdf.Point:
    return to_page_space(page, P(p))


def _op_markup(ctx: _Ctx, op: MarkupOp):
    page = ctx.page(op.page)
    quads = [to_page_space(page, R(r).quad) for r in op.rects]
    fn = {
        "highlight": page.add_highlight_annot,
        "underline": page.add_underline_annot,
        "strikeout": page.add_strikeout_annot,
        "squiggly": page.add_squiggly_annot,
    }[op.type]
    a = fn(quads=quads)
    _finish_annot(a, stroke=hex_to_rgb(op.color), opacity=op.opacity, author=op.author, contents=op.contents)


def _op_ink(ctx: _Ctx, op: InkOp):
    page = ctx.page(op.page)
    paths = [[tuple(_pt(page, p)) for p in path] for path in op.paths]
    a = page.add_ink_annot(paths)
    _finish_annot(a, stroke=hex_to_rgb(op.color), opacity=op.opacity, author=op.author, width=op.width)


def _op_shape(ctx: _Ctx, op: ShapeOp):
    page = ctx.page(op.page)
    fn = page.add_rect_annot if op.type == "rect" else page.add_circle_annot
    a = fn(to_page_space(page, R(op.rect)))
    _finish_annot(
        a,
        stroke=hex_to_rgb(op.stroke) or (),
        fill=hex_to_rgb(op.fill) or (),
        opacity=op.opacity,
        author=op.author,
        width=op.width,
    )


def _op_line(ctx: _Ctx, op: LineOp):
    page = ctx.page(op.page)
    a = page.add_line_annot(_pt(page, op.from_), _pt(page, op.to))
    if op.type == "arrow":
        a.set_line_ends(pymupdf.PDF_ANNOT_LE_NONE, pymupdf.PDF_ANNOT_LE_OPEN_ARROW)
    _finish_annot(a, stroke=hex_to_rgb(op.stroke), opacity=op.opacity, width=op.width)


def _op_poly(ctx: _Ctx, op: PolyOp):
    page = ctx.page(op.page)
    pts = [_pt(page, p) for p in op.points]
    a = page.add_polygon_annot(pts) if op.type == "polygon" else page.add_polyline_annot(pts)
    _finish_annot(a, stroke=hex_to_rgb(op.stroke), fill=hex_to_rgb(op.fill) or (), opacity=op.opacity, width=op.width)


def _op_note(ctx: _Ctx, op: NoteOp):
    page = ctx.page(op.page)
    a = page.add_text_annot(_pt(page, op.point), op.contents, icon=op.icon)
    _finish_annot(a, author=op.author)


_RC_BODY = (
    '<?xml version="1.0"?><body xmlns="http://www.w3.org/1999/xhtml" '
    'xmlns:xfa="http://www.xfa.org/schema/xfa-data/1.0/" xfa:contentType="text/html" '
    'xfa:APIVersion="Acrobat:8.0.0" xfa:spec="2.4"><p style="text-align:{align}">{text}</p></body>'
)


def _freetext_rich(page: pymupdf.Page, rect: pymupdf.Rect, op: FreeTextOp, fontname: str) -> pymupdf.Annot:
    """FreeText annotation with rich text (/RC + /DS) so bold, italic, underline and strike-through survive
    in every viewer (the plain /DA form only knows the regular Helv/TiRo/Cour faces)."""
    fam, bold, italic = font_style(fontname)
    deco = " ".join(d for d, on in (("underline", op.underline), ("line-through", op.strike)) if on) or "none"
    style = (
        f"font-family:{_CSS_FAMILY[fam]};font-size:{op.font_size:g}pt;font-weight:{'bold' if bold else 'normal'};"
        f"font-style:{'italic' if italic else 'normal'};text-decoration:{deco};color:{op.color or '#000000'}"
    )
    a = page.add_freetext_annot(
        rect,
        op.text,
        fontsize=op.font_size,
        fill_color=hex_to_rgb(op.fill_color),
        border_color=hex_to_rgb(op.border_color),
        align=align_code(op.align),
        rotate=text_rotation(page),
        richtext=True,
        style=style,
    )
    # PyMuPDF wraps the text in an indented XML template whose whitespace renders as an extra
    # (underlined) blank line; write a compact body instead, one <br/> per line break.
    body = "<br/>".join(html.escape(line) for line in op.text.splitlines() or [""])
    align = {"center": "center", "right": "right", "justify": "justify"}.get((op.align or "left").lower(), "left")
    page.parent.xref_set_key(a.xref, "RC", pymupdf.get_pdf_str(_RC_BODY.format(align=align, text=body)))
    page.parent.xref_set_key(a.xref, "Contents", pymupdf.get_pdf_str(op.text))
    return next(x for x in page.annots() if x.xref == a.xref)


def _op_freetext(ctx: _Ctx, op: FreeTextOp):
    page = ctx.page(op.page)
    fontname = styled_font(op.font, op.bold, op.italic)
    rect = to_page_space(page, R(op.rect))
    if op.underline or op.strike or fontname not in ("helv", "tiro", "cour"):
        a = _freetext_rich(page, rect, op, fontname)
    else:
        a = page.add_freetext_annot(
            rect,
            op.text,
            fontsize=op.font_size,
            fontname=fontname,
            text_color=hex_to_rgb(op.color),
            fill_color=hex_to_rgb(op.fill_color),
            border_color=hex_to_rgb(op.border_color),
            align=align_code(op.align),
            rotate=text_rotation(page),
        )
    if op.opacity < 1:
        a.set_opacity(op.opacity)
    a.update()


def _line_keys(page: pymupdf.Page, clip: pymupdf.Rect) -> set[tuple]:
    out = set()
    for b in page.get_text("dict", clip=clip).get("blocks", []):
        for ln in b.get("lines", []):
            text = "".join(sp.get("text", "") for sp in ln.get("spans", []))
            out.add((tuple(round(v, 1) for v in ln["bbox"]), text))
    return out


def _decorate_new_lines(
    page: pymupdf.Page, clip: pymupdf.Rect, before: set[tuple], underline: bool, strike: bool, rgb
) -> None:
    """Draw underline / strike-through strokes for the text lines that appeared in ``clip`` (unrotated
    space) since ``before`` was taken -- i.e. the lines just inserted -- in the page content."""
    if not (underline or strike):
        return
    for b in page.get_text("dict", clip=clip).get("blocks", []):
        for ln in b.get("lines", []):
            spans = [sp for sp in ln.get("spans", []) if sp.get("text", "").strip()]
            text = "".join(sp.get("text", "") for sp in ln.get("spans", []))
            if not spans or (tuple(round(v, 1) for v in ln["bbox"]), text) in before:
                continue
            dx, dy = ln.get("dir", (1, 0))
            nx, ny = -dy, dx  # unit normal pointing "down" from the baseline
            size = max(float(sp.get("size", 0)) for sp in spans)
            start = pymupdf.Point(spans[0]["origin"])
            # extent of the line along its direction
            last = pymupdf.Rect(spans[-1]["bbox"])
            length = max((c.x - start.x) * dx + (c.y - start.y) * dy for c in (last.tl, last.tr, last.bl, last.br))
            end = start + pymupdf.Point(dx, dy) * length
            width = max(0.5, size * 0.06)
            for on, off in ((underline, size * 0.12), (strike, -size * 0.28)):
                if on:
                    shift = pymupdf.Point(nx, ny) * off
                    page.draw_line(start + shift, end + shift, color=rgb, width=width)


def _op_text(ctx: _Ctx, op: TextOp):
    ctx.flush_redactions(op.page)
    page = ctx.page(op.page)
    clip = to_page_space(page, R(op.rect))
    before = _line_keys(page, clip) if op.underline or op.strike else set()
    rgb = hex_to_rgb(op.color)
    _, warns = insert_fitted_text(
        page,
        R(op.rect),
        op.text,
        op.font_size,
        styled_font(op.font, op.bold, op.italic),
        rgb,
        align_code(op.align),
        op.rotate,
    )
    ctx.warnings.extend(warns)
    _decorate_new_lines(page, clip, before, op.underline, op.strike, rgb)


def _op_image(ctx: _Ctx, op: ImageOp):
    ctx.flush_redactions(op.page)
    page = ctx.page(op.page)
    place_image(page, R(op.rect), store.path(op.image_file_id), rotate=op.rotate, keep=op.keep_proportion)
    if op.type == "signature":
        ctx.signatures += 1


def _stamp_line(page: pymupdf.Page, text: str, cx: float, base: float, size: float, rgb, opacity: float) -> None:
    """One centred line of stamp text with its baseline at ``base``. Right-to-left scripts go through
    ``insert_htmlbox`` (HarfBuzz shaping + bidi); everything else through ``insert_text``."""
    if _has_rtl(text):
        from html import escape

        hexcol = "#" + "".join(f"{round(v * 255):02x}" for v in rgb)
        box = pymupdf.Rect(0, base - size * 1.05, page.rect.width, base + size * 0.45)
        css = f"margin:0;text-align:center;font-weight:bold;font-size:{size:.2f}px;color:{hexcol}"
        html = f'<p style="{css}">{escape(text)}</p>'
        page.insert_htmlbox(box, html, opacity=opacity)
        return
    fk = font_kwargs(text, "hebo")
    tl = _text_length(text, fk, size)
    page.insert_text((cx - tl / 2, base), text, fontsize=size, color=rgb, fill_opacity=opacity, **fk)


def _stamp_size(text: str, avail_w: float, cap_h: float) -> float:
    if _has_rtl(text):
        return min(cap_h, avail_w / max(len(text) * 0.55, 1))  # htmlbox shrinks it further if needed
    return min(cap_h, avail_w / max(_text_length(text, font_kwargs(text, "hebo"), 1), 0.01))


def draw_stamp(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    text: str,
    subtext: str | None = None,
    color: str = "#dc2626",
    opacity: float = 0.9,
    tilt: float = 0,
) -> None:
    """Draw a rubber stamp filling ``rect`` (displayed space), tilted ``tilt`` degrees clockwise.

    The stamp is drawn upright on a scratch page of the stamp's size, then placed with
    ``show_pdf_page``, which handles the tilt and the target page's rotation in one go. Text is sized
    to fit the box, so any label length works."""
    rgb = hex_to_rgb(color) or (0.86, 0.15, 0.15)
    w, h = rect.width, rect.height
    if w < 8 or h < 8:
        raise ValueError("stamp is too small")
    src = pymupdf.open()
    try:
        sp = src.new_page(width=w, height=h)
        bw = max(1.0, min(w, h) * 0.045)
        shape = sp.new_shape()
        shape.draw_rect(pymupdf.Rect(bw / 2, bw / 2, w - bw / 2, h - bw / 2), radius=0.18)
        shape.finish(color=rgb, width=bw, stroke_opacity=opacity)
        inner = pymupdf.Rect(bw * 2.4, bw * 2.4, w - bw * 2.4, h - bw * 2.4)
        if not inner.is_empty:
            shape.draw_rect(inner, radius=0.14)
            shape.finish(color=rgb, width=bw * 0.45, stroke_opacity=opacity)
        shape.commit()

        label = text.strip().upper()
        sub = (subtext or "").strip()
        pad = bw * 4.5
        avail_w, avail_h = max(4.0, w - 2 * pad), max(4.0, h - 2 * pad)
        size = _stamp_size(label, avail_w, avail_h * (0.58 if sub else 0.8))
        sub_size = min(size * 0.45, _stamp_size(sub, avail_w, avail_h * 0.24)) if sub else 0.0
        cap = 0.72  # cap height as a fraction of the font size
        gap = sub_size * 0.75
        block = size * cap + (gap + sub_size * cap if sub else 0)
        base = h / 2 - block / 2 + size * cap
        _stamp_line(sp, label, w / 2, base, size, rgb, opacity)
        if sub:
            _stamp_line(sp, sub, w / 2, base + gap + sub_size * cap, sub_size, rgb, opacity)

        # Target = the tilted stamp's bounding box, centred on the requested rect; show_pdf_page scales
        # the rotated source to fit it exactly. Its rotate is counter-clockwise, ours clockwise.
        import math

        a = math.radians(tilt)
        bw_, bh_ = w * abs(math.cos(a)) + h * abs(math.sin(a)), w * abs(math.sin(a)) + h * abs(math.cos(a))
        c = (rect.tl + rect.br) / 2
        target = pymupdf.Rect(c.x - bw_ / 2, c.y - bh_ / 2, c.x + bw_ / 2, c.y + bh_ / 2)
        page.show_pdf_page(to_page_space(page, target), src, 0, rotate=page.rotation - tilt, overlay=True)
    finally:
        src.close()


def _op_stamp(ctx: _Ctx, op: StampOp):
    ctx.flush_redactions(op.page)
    draw_stamp(ctx.page(op.page), R(op.rect), op.text, op.subtext, op.color, op.opacity, op.rotate)


def _op_delete_image(ctx: _Ctx, op: DeleteImageOp):
    ctx.page(op.page).delete_image(op.xref)


def _op_replace_image(ctx: _Ctx, op: ReplaceImageOp):
    ctx.page(op.page).replace_image(op.xref, filename=str(store.path(op.image_file_id)))


def _op_edit_image(ctx: _Ctx, op: EditImageOp):
    from PIL import Image

    tp = Image.Transpose
    ctx.flush_redactions(op.page)
    page = ctx.page(op.page)
    mats = image_placements(page, op.xref)
    if not mats:
        raise ValueError(f"image xref {op.xref} is not shown on page {op.page}")
    index = _pick_placement(mats, R(op.bbox) if op.bbox else None)
    t = mats[index]
    img, has_alpha, ext = image_pil(ctx.doc, op.xref)
    orient = orientation_ops(t)
    for step in orient:
        img = img.transpose(step)
    # all edits happen in displayed orientation, exactly as the viewer previews them
    if op.crop is not None:
        w, h = img.size
        x0, y0, x1, y1 = op.crop
        left, top = min(round(x0 * w), w - 1), min(round(y0 * h), h - 1)
        img = img.crop((left, top, max(round(x1 * w), left + 1), max(round(y1 * h), top + 1)))
    if op.flip_h:
        img = img.transpose(tp.FLIP_LEFT_RIGHT)
    if op.flip_v:
        img = img.transpose(tp.FLIP_TOP_BOTTOM)
    if op.rotate:
        img = img.transpose({90: tp.ROTATE_270, 180: tp.ROTATE_180, 270: tp.ROTATE_90}[op.rotate])
    img = adjust_image(img, op.brightness, op.contrast, op.grayscale)

    # other placements of the same image (on this page or others) keep the original pixels
    others = len(mats) - 1
    other_pages = [
        p.number + 1
        for p in ctx.doc
        if p.number != page.number and any(it[0] == op.xref for it in p.get_images(full=True))
    ]
    shared = bool(others or other_pages)
    same_footprint = op.crop is None and op.rotate in (0, 180) and op.rect is None

    def swap_in_place() -> None:
        nonlocal img
        for step in reversed(orient):
            img = img.transpose(step)
        page.replace_image(op.xref, stream=encode_image(img, has_alpha, ext))

    if same_footprint and not shared:
        swap_in_place()  # keeps the xref, its stacking order and its matrix
        return

    # place the edited image upright in its (new) display rect
    disp = (pymupdf.Rect(0, 0, 1, 1) * t).normalize()
    new = pymupdf.Rect(disp)
    if op.crop is not None:
        x0, y0, x1, y1 = op.crop
        new = pymupdf.Rect(
            disp.x0 + x0 * disp.width, disp.y0 + y0 * disp.height, disp.x0 + x1 * disp.width, disp.y0 + y1 * disp.height
        )
    if op.rotate in (90, 270):
        c = (new.tl + new.br) / 2
        new = pymupdf.Rect(c.x - new.height / 2, c.y - new.width / 2, c.x + new.height / 2, c.y + new.width / 2)
    if op.rect is not None:
        new = R(op.rect)
        if new.is_empty:
            raise ValueError("rect must have a positive width and height")

    if not shared:
        page.delete_image(op.xref)
    elif not remove_image_placement(page, op.xref, index):
        where = []
        if others:
            where.append(f"{others} more time(s) on page {op.page}")
        if other_pages:
            where.append("on page(s) " + ", ".join(map(str, other_pages[:10])))
        if same_footprint:
            # this placement cannot be singled out: edit the shared image, which changes every copy
            swap_in_place()
            shown = " and ".join(where)
            ctx.warnings.append(f"image xref {op.xref} is also shown {shown}; the edit changed those copies too")
            return
        page.delete_image(op.xref)
        ctx.warnings.append(f"image xref {op.xref} was also shown {' and '.join(where)}; it was removed there too")
    place_image(page, new, stream=encode_image(img, has_alpha, ext), keep=False)


def _delete_link_xref(page: pymupdf.Page, xref: int) -> bool:
    for ln in page.get_links():
        if ln.get("xref") == xref:
            page.delete_link(ln)
            return True
    return False


def _op_link(ctx: _Ctx, op: LinkOp):
    page = ctx.page(op.page)
    if op.remove_xref is not None and not _delete_link_xref(page, op.remove_xref):
        ctx.warnings.append(f"link xref {op.remove_xref} not found on page {op.page}")
    link: dict[str, Any] = {"from": to_page_space(page, R(op.rect))}
    if op.uri:
        link.update(kind=pymupdf.LINK_URI, uri=op.uri)
    elif op.target_page:
        if op.target_page > ctx.doc.page_count:
            raise ValueError(f"target_page {op.target_page} out of range")
        link.update(kind=pymupdf.LINK_GOTO, page=op.target_page - 1)
    else:
        raise ValueError("link needs uri or target_page")
    page.insert_link(link)


def _op_delete_link(ctx: _Ctx, op: DeleteLinkOp):
    if not _delete_link_xref(ctx.page(op.page), op.xref):
        raise ValueError(f"link xref {op.xref} not found")


def _queue_redact(ctx: _Ctx, pno: int, rects, fill, text=None, remove_images=True):
    page = ctx.page(pno)
    for r in rects:
        kw: dict[str, Any] = {"fill": fill}
        if text:
            kw.update(text=text, text_color=(1, 1, 1) if fill != (1, 1, 1) else (0, 0, 0), fontsize=10)
        page.add_redact_annot(to_page_space(page, R(r)), **kw)
    mode = pymupdf.PDF_REDACT_IMAGE_PIXELS if remove_images else pymupdf.PDF_REDACT_IMAGE_NONE
    prev = ctx.redact_image_mode.get(pno)
    if prev is None or mode == pymupdf.PDF_REDACT_IMAGE_PIXELS:
        ctx.redact_image_mode[pno] = mode
    ctx.pending_redact_pages.add(pno)


def _op_redact(ctx: _Ctx, op: RedactOp):
    _queue_redact(ctx, op.page, op.rects, hex_to_rgb(op.fill) or (0, 0, 0), op.text, op.remove_images)


def _op_erase(ctx: _Ctx, op: EraseOp):
    _queue_redact(ctx, op.page, [op.rect], (1, 1, 1), None, True)


def _span_under(page: pymupdf.Page, rect: pymupdf.Rect) -> tuple[dict | None, tuple[float, float]]:
    """The span overlapping ``rect`` (unrotated space) the most, and its line's writing direction."""
    best, best_dir, best_area = None, (1.0, 0.0), 0.0
    for b in page.get_text("dict").get("blocks", []):
        for ln in b.get("lines", []):
            for sp in ln.get("spans", []):
                inter = pymupdf.Rect(sp["bbox"]) & rect
                if not inter.is_empty and inter.get_area() > best_area:
                    best, best_area = sp, inter.get_area()
                    best_dir = tuple(ln.get("dir") or (1.0, 0.0))
    return best, best_dir


def _span_style_under(page: pymupdf.Page, rect: pymupdf.Rect) -> tuple[float | None, str | None]:
    """Font size and colour of the span that overlaps ``rect`` (unrotated space) the most."""
    best, _ = _span_under(page, rect)
    if best is None:
        return None, None
    return float(best.get("size", 0)) or None, int_to_hex(best.get("color", 0))


def _text_turn_under(page: pymupdf.Page, rect: pymupdf.Rect) -> int:
    """Quarter turns (degrees, relative to the displayed page) of the text under ``rect``: 0 for text
    that reads left to right on screen, 90 / 270 for text running up / down a rotated page."""
    import math

    best, (dx, dy) = _span_under(page, rect)
    if best is None:
        return 0
    angle = round(math.degrees(math.atan2(-dy, dx)) / 90) * 90 % 360  # insert_text's rotate, unrotated space
    return (angle - page.rotation) % 360


def _load_embedded_font(ctx: _Ctx, xref: int) -> Any:
    """Cache entry ``(name, font program, Font)`` for embedded font ``xref``, or ``False`` (with a warning).

    Call it before any redaction removes text: subset fonts without a Unicode cmap get one built from the
    characters the document shows in that font, so ``has_glyph`` and text insertion work on them."""
    cached = ctx.embedded_fonts.get(xref)
    if cached is not None:
        return cached
    got = embedded_font_buffer(ctx.doc, xref)
    if got is None:
        ctx.embedded_fonts[xref] = False
        ctx.warnings.append(f"font xref {xref} is not an embedded TrueType/CFF font; used a standard font instead")
        return False
    name, buf = got
    try:
        font = pymupdf.Font(fontbuffer=buf)
    except Exception as e:  # noqa: BLE001 - damaged font program
        ctx.embedded_fonts[xref] = False
        ctx.warnings.append(f"embedded font {name} could not be loaded ({e}); used a standard font instead")
        return False
    umap = shown_glyph_map(ctx.doc, xref, name)
    if umap and any(not font.has_glyph(u) for u in umap):
        patched = font_with_cmap(buf, umap)
        if patched is not None:
            try:
                font, buf = pymupdf.Font(fontbuffer=patched), patched
            except Exception:  # noqa: BLE001 - keep the original program
                pass
    cached = ctx.embedded_fonts[xref] = (name, buf, font)
    return cached


def _embedded_font_kwargs(ctx: _Ctx, page: pymupdf.Page, xref: int, text: str) -> dict[str, Any] | None:
    """Font kwargs that write ``text`` with the document's own embedded font ``xref`` (registered on
    ``page`` under a unique name), or ``None`` with a warning when that font cannot be reused."""
    cached = _load_embedded_font(ctx, xref)
    if cached is False:
        return None
    name, buf, font = cached
    missing = missing_glyphs(font, text)
    if missing:
        shown = "".join(missing[:10])
        ctx.warnings.append(f"embedded font {name} lacks glyphs for {shown!r}; used a standard font instead")
        return None
    fontname = f"FolioE{xref}"
    if (page.number, xref) not in ctx.page_fonts:
        page.insert_font(fontname=fontname, fontbuffer=buf)
        ctx.page_fonts.add((page.number, xref))
    return {"fontname": fontname}


def _op_replace_text(ctx: _Ctx, op: ReplaceTextOp):
    page = ctx.page(op.page)
    rect = R(op.rect)
    size, color = op.font_size, op.color
    if size is None or color is None:
        s, c = _span_style_under(page, to_page_space(page, rect))
        size = size or s or min(12.0, max(6.0, rect.height * 0.8))
        color = color or c or "#000000"
    # keep the writing direction of the replaced text (e.g. a line running up the displayed page)
    turn = _text_turn_under(page, to_page_space(page, rect))
    if turn in (90, 270) and rect.height < rect.width:
        turn = 0  # a horizontal box was drawn: write horizontally
    _queue_redact(ctx, op.page, [rect], hex_to_rgb(op.background) or (1, 1, 1), None, False)
    ctx.flush_redactions(op.page)
    page = ctx.page(op.page)
    fk = _embedded_font_kwargs(ctx, page, op.font_xref, op.text) if op.font_xref else None
    # a little slack so descenders fit after the redaction removed the old glyphs
    area = R(op.box) | rect if op.box else rect
    box = pymupdf.Rect(area.x0, area.y0 - 1, area.x1 + 2, area.y1 + 2)
    if turn:
        box = pymupdf.Rect(area.x0 - 2, area.y0 - 2, area.x1 + 2, area.y1 + 2)
    if len(op.text.splitlines()) > 1 and not turn:
        # a block: leave room for the line spacing of the last line as well
        box.y1 += size * 0.25
    clip = to_page_space(page, box)
    before = _line_keys(page, clip) if op.underline or op.strike else set()
    rgb = hex_to_rgb(color)
    _, warns = insert_fitted_text(
        page,
        box,
        op.text,
        size,
        styled_font(op.font, op.bold, op.italic),
        rgb,
        align_code(op.align),
        rotate=turn,
        shrink=True,
        min_size=min(6.0, size),
        fk=fk,
        lineheight=op.line_height,
    )
    ctx.warnings.extend(warns)
    _decorate_new_lines(page, clip, before, op.underline, op.strike, rgb)


def _op_delete_annot(ctx: _Ctx, op: DeleteAnnotOp):
    page = ctx.page(op.page)
    page.delete_annot(find_annot(page, op.xref))


def _op_update_annot(ctx: _Ctx, op: UpdateAnnotOp):
    page = ctx.page(op.page)
    a = find_annot(page, op.xref)
    if op.rect is not None:
        a.set_rect(to_page_space(page, R(op.rect)))
    kw = {}
    if op.color is not None:
        kw["stroke"] = hex_to_rgb(op.color)
    if op.fill is not None:
        kw["fill"] = hex_to_rgb(op.fill) or ()
    if kw:
        a.set_colors(**kw)
    if op.opacity is not None:
        a.set_opacity(op.opacity)
    info = {}
    if op.contents is not None:
        info["content"] = op.contents
    if op.author is not None:
        info["title"] = op.author
    if info:
        a.set_info(**info)
    a.update()


def _op_rotate_page(ctx: _Ctx, op: RotatePageOp):
    if op.angle % 90:
        raise ValueError("angle must be a multiple of 90")
    ctx.page(op.page).set_rotation(op.angle % 360)


def _op_delete_page(ctx: _Ctx, op: DeletePageOp):
    ctx.page(op.page)  # validate
    ctx.deleted_pages.add(op.page)


def _op_insert_blank(ctx: _Ctx, op: InsertBlankPageOp):
    doc = ctx.doc
    if op.after_page > doc.page_count:
        raise ValueError("after_page out of range")
    ref = doc[op.after_page - 1] if op.after_page >= 1 else (doc[0] if doc.page_count else None)
    w = op.width or (ref.rect.width if ref else 595)
    h = op.height or (ref.rect.height if ref else 842)
    doc.new_page(pno=op.after_page if op.after_page < doc.page_count else -1, width=w, height=h)
    ctx.page_count_changed = True


def _op_move_page(ctx: _Ctx, op: MovePageOp):
    doc = ctx.doc
    ctx.page(op.page)
    if op.to > doc.page_count:
        raise ValueError("target position out of range")
    src, dst = op.page - 1, op.to - 1
    if src == dst:
        return
    doc.move_page(src, dst if dst < src else dst + 1)
    ctx.page_count_changed = True


def _op_reorder_pages(ctx: _Ctx, op: ReorderPagesOp):
    n = ctx.original_page_count
    if sorted(op.order) != list(range(1, n + 1)):
        raise ValueError(f"order must list each of the {n} pages exactly once")
    ctx.page_order = op.order  # applied at the end, see _apply_page_order


def _apply_page_order(ctx: _Ctx, deleted: set[int]) -> None:
    """Rearrange pages into ``ctx.page_order`` (original numbers), skipping deleted pages."""
    if not ctx.page_order:
        return
    if ctx.page_count_changed:
        ctx.warnings.append("page order not applied: save inserted or moved pages first, then reorder")
        return
    kept = [p for p in range(1, ctx.original_page_count + 1) if p not in deleted]
    index = {p: i for i, p in enumerate(kept)}  # original number -> index after deletions
    new = [index[p] for p in ctx.page_order if p in index]
    if new != list(range(len(new))):
        ctx.doc.select(new)


def _op_form_value(ctx: _Ctx, op: FormValueOp):
    ws = find_widget(ctx.doc, op.field_name)
    if not ws:
        raise ValueError(f"form field {op.field_name!r} not found")
    set_widget_value(ws, op.value)


# annotation /F bits and field /Ff bits used by the form designer
ANNOT_HIDDEN, ANNOT_PRINT, ANNOT_NOVIEW = 2, 4, 32
FIELD_READONLY, FIELD_REQUIRED, FIELD_MULTILINE = 1, 2, 1 << 12
_VISIBILITY_BITS = {
    "visible": (ANNOT_PRINT, ANNOT_HIDDEN | ANNOT_NOVIEW),
    "hidden": (ANNOT_HIDDEN, ANNOT_NOVIEW),
    "noprint": (0, ANNOT_PRINT | ANNOT_HIDDEN | ANNOT_NOVIEW),
    "noview": (ANNOT_NOVIEW | ANNOT_PRINT, ANNOT_HIDDEN),
}
_BORDER_STYLES = {"solid": "S", "dashed": "D", "beveled": "B", "inset": "I", "underline": "U"}


def _field_widget(ctx: _Ctx, name: str, index: int) -> pymupdf.Widget:
    ws = find_widget(ctx.doc, name)
    if not ws:
        raise ValueError(f"form field {name!r} not found")
    if index >= len(ws):
        raise ValueError(f"form field {name!r} has {len(ws)} widget(s), not {index + 1}")
    return ws[index]


def _color_or_none(v: str) -> tuple[float, float, float] | None:
    if v.strip().lower() in ("", "none", "transparent"):
        return None
    rgb = hex_to_rgb(v)
    if rgb is None:
        raise ValueError(f"invalid colour {v!r}")
    return rgb


def _op_update_field(ctx: _Ctx, op: UpdateFieldOp):
    from . import forms_advanced as fa

    doc = ctx.doc
    w = _field_widget(ctx, op.field_name, op.widget)
    fx = fa._field_xref(doc, w.xref)
    is_text = w.field_type == pymupdf.PDF_WIDGET_TYPE_TEXT
    is_choice = w.field_type in (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX)
    is_button = w.field_type == pymupdf.PDF_WIDGET_TYPE_BUTTON
    ctx.fields_changed = True

    # /DA (font, size, colour) first: update() regenerates the appearance from it but does not rewrite it.
    if op.font is not None or op.font_size is not None or op.text_color is not None:
        da = fa._inherited(doc, w.xref, "DA")[1]
        rgb = None
        if op.text_color is not None:
            rgb = _color_or_none(op.text_color) or (0.0, 0.0, 0.0)
        new_da = fa.rewrite_da(None if da == "null" else da, op.font_size, rgb)
        if op.font is not None:
            new_da = re.sub(r"/[^\s/]+(\s+-?[\d.]+\s+Tf)", "/" + FIELD_FONTS[op.font] + r"\1", new_da)
        targets = {fx, w.xref}
        for x in targets:
            if x == fx or doc.xref_get_key(x, "DA")[0] != "null":
                doc.xref_set_key(x, "DA", fa._pdf_string(new_da))
        w = _field_widget(ctx, op.field_name, op.widget)

    if op.align is not None:
        doc.xref_set_key(fx, "Q", str({"left": 0, "center": 1, "right": 2}[op.align]))
        if fx != w.xref and doc.xref_get_key(w.xref, "Q")[0] != "null":
            doc.xref_set_key(w.xref, "Q", str({"left": 0, "center": 1, "right": 2}[op.align]))

    # field flags
    set_bits = clear_bits = 0
    for flag, bit in ((op.required, FIELD_REQUIRED), (op.readonly, FIELD_READONLY)):
        if flag is True:
            set_bits |= bit
        elif flag is False:
            clear_bits |= bit
    if op.multiline is not None:
        if not is_text:
            raise ValueError("multiline applies to text fields")
        if op.multiline:
            set_bits |= FIELD_MULTILINE
        else:
            clear_bits |= FIELD_MULTILINE
    if set_bits or clear_bits:
        fa._set_flags(doc, w.xref, set_bits, clear_bits)
        w = _field_widget(ctx, op.field_name, op.widget)

    if op.max_len is not None:
        if not is_text:
            raise ValueError("max_len applies to text fields")
        doc.xref_set_key(fx, "MaxLen", str(op.max_len) if op.max_len > 0 else "null")
        w = _field_widget(ctx, op.field_name, op.widget)

    redraw = False
    if op.font is not None:
        w.text_font = FIELD_FONTS[op.font]
        redraw = True
    if op.font_size is not None:
        w.text_fontsize = op.font_size
        redraw = True
    if op.text_color is not None:
        w.text_color = _color_or_none(op.text_color) or (0.0, 0.0, 0.0)
        redraw = True
    if op.border_color is not None:
        c = _color_or_none(op.border_color)
        w.border_color = c
        if c is None:
            w.border_width = 0
        elif not w.border_width:
            w.border_width = 1
        redraw = True
    if op.border_width is not None:
        w.border_width = op.border_width
        redraw = True
    if op.border_style is not None:
        w.border_style = _BORDER_STYLES[op.border_style]
        redraw = True
    if op.fill_color is not None:
        w.fill_color = _color_or_none(op.fill_color)
        redraw = True
    if op.options is not None:
        if not is_choice:
            raise ValueError("options apply to dropdown and list box fields")
        w.choice_values = [o if isinstance(o, str) else (o[0], o[1]) for o in op.options]
        redraw = True
    if op.caption is not None:
        if not is_button:
            raise ValueError("caption applies to push buttons")
        w.button_caption = op.caption
        redraw = True
    if op.align is not None or set_bits or clear_bits or op.max_len is not None:
        redraw = True
    if redraw:
        w.update()
    if op.options is not None:
        # PyMuPDF does not always rewrite /Opt on update(): write it on the field dict
        items = " ".join(
            _pdf_text(o) if isinstance(o, str) else f"[{_pdf_text(o[0])} {_pdf_text(o[1])}]" for o in op.options
        )
        doc.xref_set_key(fx, "Opt", f"[{items}]")
        if fx != w.xref and doc.xref_get_key(w.xref, "Opt")[0] != "null":
            doc.xref_set_key(w.xref, "Opt", "null")
    # PyMuPDF keeps /MK colour entries it was told to drop; remove them explicitly.
    if op.border_color is not None and _color_or_none(op.border_color) is None:
        doc.xref_set_key(w.xref, "MK/BC", "null")
    if op.fill_color is not None and _color_or_none(op.fill_color) is None:
        doc.xref_set_key(w.xref, "MK/BG", "null")

    if op.rect is not None:
        rect = R(op.rect)
        if rect.is_empty or rect.width < 2 or rect.height < 2:
            raise ValueError("field rect is too small")
        w = _field_widget(ctx, op.field_name, op.widget)
        fa._set_disp_rect(w, rect)

    if op.tooltip is not None:
        doc.xref_set_key(fx, "TU", fa._pdf_string(op.tooltip) if op.tooltip else "null")

    if op.visibility is not None:
        t, v = doc.xref_get_key(w.xref, "F")
        flags = int(v) if t == "int" else 0
        on, off = _VISIBILITY_BITS[op.visibility]
        doc.xref_set_key(w.xref, "F", str((flags | on) & ~off))

    if op.action is not None:
        if not is_button or w.field_flags & fa.FF_PUSHBUTTON == 0:
            raise ValueError("actions apply to push buttons")
        try:
            body = fa._action_dict(doc, fa.ButtonAction.model_validate(op.action.model_dump()))
        except HTTPException as e:
            raise ValueError(str(e.detail)) from e
        doc.xref_set_key(w.xref, "A", body or "null")

    if op.name is not None and op.name != op.field_name:
        ctx.field_renames.append((fx, op.field_name, op.name))


def _op_delete_field(ctx: _Ctx, op: DeleteFieldOp):
    ws = find_widget(ctx.doc, op.field_name)
    if not ws:
        raise ValueError(f"form field {op.field_name!r} not found")
    if op.widget is not None:
        if op.widget >= len(ws):
            raise ValueError(f"form field {op.field_name!r} has {len(ws)} widget(s), not {op.widget + 1}")
        ws = [ws[op.widget]]
    ctx.fields_changed = True
    for w in ws:
        ctx.field_deletes.append((w._folio_page.number, w.xref))


def _finish_fields(ctx: _Ctx) -> None:
    """Deletions, then renames, queued by the form-designer ops."""
    doc = ctx.doc
    for pno, xref in ctx.field_deletes:
        page = doc[pno]
        for w in page.widgets():
            if w.xref == xref:
                page.delete_widget(w)
                break
    names = {w.field_name for p in doc for w in p.widgets()}
    for fx, old, new in ctx.field_renames:
        prefix, _, _leaf = old.rpartition(".")
        if prefix and not new.startswith(prefix + "."):
            ctx.warnings.append(f"rename {old!r}: the new name must keep the parent {prefix!r}")
            continue
        leaf = new[len(prefix) + 1 :] if prefix else new
        if "." in leaf:
            ctx.warnings.append(f"rename {old!r}: field names cannot add '.' levels")
            continue
        if new in names:
            ctx.warnings.append(f"rename {old!r}: a field named {new!r} already exists")
            continue
        try:
            doc.xref_set_key(fx, "T", _pdf_text(leaf))
        except Exception as e:  # noqa: BLE001
            ctx.warnings.append(f"rename {old!r}: {e}")
            continue
        names.discard(old)
        names.add(new)


def _pdf_text(s: str) -> str:
    try:
        s.encode("latin-1")
    except UnicodeEncodeError:
        return "<FEFF" + s.encode("utf-16-be").hex().upper() + ">"
    return "(" + s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


def set_cropbox_unrotated(page: pymupdf.Page, unrot: pymupdf.Rect) -> None:
    """Set the crop box from a rect in unrotated page coordinates (``set_cropbox`` wants mediabox-relative)."""
    offset = page.cropbox.tl
    page.set_cropbox(pymupdf.Rect(unrot.x0 + offset.x, unrot.y0 + offset.y, unrot.x1 + offset.x, unrot.y1 + offset.y))


def set_cropbox_display(page: pymupdf.Page, rect: pymupdf.Rect) -> None:
    """Set the crop box from a rect given in displayed (rotated) coordinates."""
    rect = rect & page.rect
    if rect.is_empty:
        raise ValueError("crop rect is outside the page")
    set_cropbox_unrotated(page, to_page_space(page, rect))


def _op_crop_page(ctx: _Ctx, op: CropPageOp):
    set_cropbox_display(ctx.page(op.page), R(op.rect))


def _op_set_metadata(ctx: _Ctx, op: SetMetadataOp):
    md = dict(ctx.doc.metadata or {})
    for k in ("title", "author", "subject", "keywords"):
        v = getattr(op, k)
        if v is not None:
            md[k] = v
    ctx.doc.set_metadata(md)


def measure_value(op: MeasureOp) -> float:
    """Measured distance / perimeter (real units) or area (square real units) of a measure op."""
    pts = op.points
    f = op.scale.factor()
    if op.kind == "area":
        acc = 0.0
        for i in range(len(pts)):
            x0, y0 = pts[i]
            x1, y1 = pts[(i + 1) % len(pts)]
            acc += x0 * y1 - x1 * y0
        return abs(acc) / 2 * f * f
    return sum(((pts[i + 1][0] - pts[i][0]) ** 2 + (pts[i + 1][1] - pts[i][1]) ** 2) ** 0.5
               for i in range(len(pts) - 1)) * f


_MEASURE_INTENTS = {"distance": "LineDimension", "perimeter": "PolyLineDimension", "area": "PolygonDimension"}
_MEASURE_SUBJECTS = {"distance": "Distance Measurement", "perimeter": "Perimeter Measurement",
                     "area": "Area Measurement"}


def _op_measure(ctx: _Ctx, op: MeasureOp):
    page = ctx.page(op.page)
    pts = [_pt(page, p) for p in op.points]
    if op.kind == "distance":
        a = page.add_line_annot(pts[0], pts[1])
        a.set_line_ends(pymupdf.PDF_ANNOT_LE_BUTT, pymupdf.PDF_ANNOT_LE_BUTT)
    elif op.kind == "perimeter":
        a = page.add_polyline_annot(pts)
    else:
        a = page.add_polygon_annot(pts)
    sc = op.scale
    unit = sc.real_unit if op.kind != "area" else f"sq {sc.real_unit}"
    text = op.label or f"{measure_value(op):.{sc.precision}f} {unit}"
    fill = hex_to_rgb(op.fill) if op.kind == "area" and op.fill else None
    _finish_annot(a, stroke=hex_to_rgb(op.stroke), fill=fill or (), opacity=op.opacity, author=op.author,
                  contents=text, width=op.width)
    a.set_info(subject=_MEASURE_SUBJECTS[op.kind])
    doc = ctx.doc
    xref = a.xref
    denom = 10**sc.precision
    ru = pymupdf.get_pdf_str(sc.real_unit)
    au = pymupdf.get_pdf_str(f"sq {sc.real_unit}")
    measure = (
        f"<</Type/Measure/Subtype/RL/R {pymupdf.get_pdf_str(sc.ratio())}"
        f"/X[<</Type/NumberFormat/U {ru}/C {_fmt_num(sc.factor(), 10)}/D {denom}/F/D/SS()>>]"
        f"/D[<</Type/NumberFormat/U {ru}/C 1/D {denom}/F/D>>]"
        f"/A[<</Type/NumberFormat/U {au}/C 1/D {denom}/F/D>>]>>"
    )
    doc.xref_set_key(xref, "Measure", measure)
    doc.xref_set_key(xref, "IT", "/" + _MEASURE_INTENTS[op.kind])
    if op.kind == "distance":
        doc.xref_set_key(xref, "Cap", "true")
        doc.xref_set_key(xref, "CP", "/Top")


_HANDLERS = {
    "highlight": _op_markup,
    "underline": _op_markup,
    "strikeout": _op_markup,
    "squiggly": _op_markup,
    "ink": _op_ink,
    "rect": _op_shape,
    "ellipse": _op_shape,
    "line": _op_line,
    "arrow": _op_line,
    "polygon": _op_poly,
    "polyline": _op_poly,
    "note": _op_note,
    "freetext": _op_freetext,
    "text": _op_text,
    "image": _op_image,
    "signature": _op_image,
    "stamp": _op_stamp,
    "delete_image": _op_delete_image,
    "replace_image": _op_replace_image,
    "edit_image": _op_edit_image,
    "link": _op_link,
    "delete_link": _op_delete_link,
    "redact": _op_redact,
    "erase": _op_erase,
    "replace_text": _op_replace_text,
    "delete_annot": _op_delete_annot,
    "update_annot": _op_update_annot,
    "rotate_page": _op_rotate_page,
    "delete_page": _op_delete_page,
    "insert_blank_page": _op_insert_blank,
    "move_page": _op_move_page,
    "reorder_pages": _op_reorder_pages,
    "form_value": _op_form_value,
    "update_field": _op_update_field,
    "delete_field": _op_delete_field,
    "crop_page": _op_crop_page,
    "measure": _op_measure,
    "set_metadata": _op_set_metadata,
}


@router.post("/apply", response_model=ToolResult)
def apply(req: ApplyRequest):
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    ctx = _Ctx(doc)
    applied = failed = 0
    try:
        # read embedded fonts while all of their text is still on the pages (replacements redact it)
        for op in req.ops:
            if isinstance(op, ReplaceTextOp) and op.font_xref:
                try:
                    _load_embedded_font(ctx, op.font_xref)
                except Exception:  # noqa: BLE001 - reported by the op itself
                    ctx.embedded_fonts.pop(op.font_xref, None)
        for i, op in enumerate(req.ops, start=1):
            try:
                _HANDLERS[op.type](ctx, op)
                applied += 1
            except Exception as e:  # noqa: BLE001 - per-op isolation
                failed += 1
                msg = f"op #{i} ({op.type}): {type(e).__name__}: {e}"
                if req.strict:
                    raise HTTPException(status_code=422, detail=msg) from e
                ctx.warnings.append(msg)
        try:
            ctx.flush_all()
        except Exception as e:  # noqa: BLE001
            ctx.warnings.append(f"redaction failed: {e}")
        if ctx.field_deletes or ctx.field_renames:
            _finish_fields(ctx)
        deleted: set[int] = set()
        if ctx.deleted_pages:
            if len(ctx.deleted_pages) >= doc.page_count:
                ctx.warnings.append("refusing to delete every page")
            else:
                for pno in sorted(ctx.deleted_pages, reverse=True):
                    doc.delete_page(pno - 1)
                deleted = set(ctx.deleted_pages)
        _apply_page_order(ctx, deleted)
        if req.flatten:
            doc.bake(annots=True, widgets=True)
        name = req.output_name or with_suffix(sf.name, "-edited")
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        barcode_values = None
        if ctx.fields_changed and not req.flatten:
            from . import forms_advanced as fa

            # widget updates regenerate /AP, which would blank barcode images: re-render them
            barcode_values = fa.collect_values_pro(doc) if fa._has_barcodes(doc) else None
        out = save_doc(doc, name)
    finally:
        doc.close()
    if barcode_values is not None:
        from . import forms_advanced as fa

        fa.render_barcode_widgets(out.fs_path, barcode_values)
        out = store.register_output(out.file_id, out.fs_path, "application/pdf")
    data = {"applied": applied, "failed": failed, "signatures": ctx.signatures}
    return ToolResult(outputs=[file_out(out)], data=data, warnings=ctx.warnings)


# ---- watermark -------------------------------------------------------------------------


class WatermarkRequest(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = None
    password: str | None = None
    text: str | None = None
    image_file_id: str | None = None
    opacity: float = Field(default=0.3, ge=0, le=1)
    rotation: float = 45
    font_size: float = 60
    color: str = "#ff0000"
    position: Literal["center", "tile", "top", "bottom"] = "center"
    under: bool = False
    pages: str = "all"
    font: str = "helv"
    image_scale: float = Field(default=0.5, gt=0, le=1)  # fraction of page width for image watermarks


def _ids(req) -> list[str]:
    ids = list(req.file_ids or [])
    if req.file_id and req.file_id not in ids:
        ids.insert(0, req.file_id)
    if not ids:
        raise HTTPException(status_code=422, detail="file_id or file_ids required")
    return ids


def _text_length(text: str, fk: dict[str, Any], size: float) -> float:
    if "fontfile" in fk:
        return pymupdf.Font(fontfile=fk["fontfile"]).text_length(text, fontsize=size)
    try:
        return pymupdf.get_text_length(text, fontname=fk["fontname"], fontsize=size)
    except Exception:  # noqa: BLE001
        return pymupdf.Font(fk["fontname"]).text_length(text, fontsize=size)


def _stamp_text(page: pymupdf.Page, text: str, cx: float, cy: float, size: float, angle: float, fk, rgb, opacity, ov):
    """Draw one line of text centred on displayed point (cx, cy), rotated by ``angle`` degrees.

    Uses ``insert_text`` at a computed baseline rather than ``insert_textbox``: a textbox silently draws
    nothing when the font's line height does not fit the box, which left watermarks blank."""
    tl = _text_length(text, fk, size)
    # Baseline sits ~0.35em below the centre so the cap height is vertically centred on (cx, cy).
    start = to_page_space(page, pymupdf.Point(cx - tl / 2, cy + size * 0.35))
    morph = (to_page_space(page, pymupdf.Point(cx, cy)), pymupdf.Matrix(angle)) if angle % 360 else None
    page.insert_text(
        start,
        text,
        fontsize=size,
        color=rgb,
        fill_opacity=opacity,
        rotate=text_rotation(page),
        morph=morph,
        overlay=ov,
        **fk,
    )


def _text_watermark(page: pymupdf.Page, req: WatermarkRequest) -> None:
    rgb = hex_to_rgb(req.color) or (1, 0, 0)
    fk = font_kwargs(req.text or "", req.font)
    size = req.font_size
    pr = page.rect
    ov = not req.under
    if req.position == "tile":
        tl = _text_length(req.text, fk, size)
        step_x, step_y = tl + size, size * 2.5
        y, row = step_y / 2, 0
        while y < pr.height + step_y / 2:
            x = step_x / 2 if row % 2 == 0 else 0
            while x < pr.width + step_x / 2:
                _stamp_text(page, req.text, x, y, size, req.rotation, fk, rgb, req.opacity, ov)
                x += step_x
            y += step_y
            row += 1
        return
    cx, cy = {
        "top": (pr.width / 2, size),
        "bottom": (pr.width / 2, pr.height - size),
        "center": (pr.width / 2, pr.height / 2),
    }[req.position]
    _stamp_text(page, req.text, cx, cy, size, req.rotation, fk, rgb, req.opacity, ov)


def _image_watermark(page: pymupdf.Page, req: WatermarkRequest, png: bytes, iw: int, ih: int) -> None:
    pr = page.rect
    w = pr.width * req.image_scale
    h = w * ih / iw
    if h > pr.height * 0.9:
        h = pr.height * 0.9
        w = h * iw / ih

    def rect_at(cx, cy):
        return pymupdf.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)

    if req.position == "tile":
        y = h / 2
        while y < pr.height + h:
            x = w / 2
            while x < pr.width + w:
                r = rect_at(x, y) & pr
                if not r.is_empty:
                    place_image(page, r, stream=png, overlay=not req.under)
                x += w * 1.5
            y += h * 1.5
        return
    cy = {"top": h / 2 + 20, "bottom": pr.height - h / 2 - 20, "center": pr.height / 2}[req.position]
    place_image(page, rect_at(pr.width / 2, cy), stream=png, overlay=not req.under)


@router.post("/watermark", response_model=ToolResult)
def watermark(req: WatermarkRequest):
    if not req.text and not req.image_file_id:
        raise HTTPException(status_code=422, detail="Provide watermark text or an image")
    png = None
    iw = ih = 0
    if req.image_file_id:
        from PIL import Image

        rotation = req.rotation if req.rotation % 360 else 0
        png = image_bytes_with_opacity(store.path(req.image_file_id), req.opacity, rotation)
        with Image.open(io.BytesIO(png)) as im:
            iw, ih = im.size
    outputs = []
    warnings: list[str] = []
    for fid in _ids(req):
        doc = open_pdf(fid, req.password)
        sf = store.get(fid)
        try:
            for i in pages_of(doc, req.pages):
                page = doc[i]
                if req.text:
                    _text_watermark(page, req)
                if png:
                    _image_watermark(page, req, png, iw, ih)
            outputs.append(file_out(save_doc(doc, with_suffix(sf.name, "-watermarked"))))
        finally:
            doc.close()
    return ToolResult(outputs=outputs, data={"count": len(outputs)}, warnings=warnings)


# ---- page numbers / header-footer ----------------------------------------------------------

_ROMAN = [
    (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"),
    (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
]  # fmt: skip


def to_roman(n: int) -> str:
    out = ""
    for v, s in _ROMAN:
        while n >= v:
            out += s
            n -= v
    return out


def to_alpha(n: int) -> str:
    out = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def fill_placeholders(fmt: str, n: int, total: int, extra: dict[str, str] | None = None) -> str:
    s = fmt.replace("{n}", str(n)).replace("{total}", str(total))
    s = s.replace("{roman}", to_roman(n).lower()).replace("{ROMAN}", to_roman(n)).replace("{alpha}", to_alpha(n))
    for k, v in (extra or {}).items():
        s = s.replace("{" + k + "}", v)
    return s


def draw_slot_text(page: pymupdf.Page, text: str, where: str, size: float, rgb, margin: float, fontname: str) -> None:
    """``where`` is ``"top-left"`` ... ``"bottom-right"`` (displayed space)."""
    if not text:
        return
    vert, horiz = where.split("-", 1)
    pr = page.rect
    fk = font_kwargs(text, fontname)
    tl = _text_length(text, fk, size)
    x = {"left": margin, "center": (pr.width - tl) / 2, "right": pr.width - margin - tl}[horiz]
    y = margin + size if vert == "top" else pr.height - margin
    page.insert_text(to_page_space(page, (x, y)), text, fontsize=size, color=rgb, rotate=text_rotation(page), **fk)


class PageNumbersRequest(BaseModel):
    file_id: str
    password: str | None = None
    position: str = "bottom-center"
    format: str = "{n}"
    start: int = 1
    font_size: float = 11
    pages: str = "all"
    color: str = "#000000"
    margin: float = 28
    font: str = "helv"


@router.post("/page-numbers", response_model=ToolResult)
def page_numbers(req: PageNumbersRequest):
    if req.position not in {f"{v}-{h}" for v in ("top", "bottom") for h in ("left", "center", "right")}:
        raise HTTPException(status_code=422, detail="Bad position")
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        idx = pages_of(doc, req.pages)
        total = len(idx)
        rgb = hex_to_rgb(req.color)
        for k, i in enumerate(idx):
            n = req.start + k
            text = fill_placeholders(req.format, n, total)
            draw_slot_text(doc[i], text, req.position, req.font_size, rgb, req.margin, font_for(req.font))
        out = save_doc(doc, with_suffix(sf.name, "-numbered"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"numbered": total})


class HeaderFooterRequest(BaseModel):
    file_id: str
    password: str | None = None
    header_left: str | None = None
    header_center: str | None = None
    header_right: str | None = None
    footer_left: str | None = None
    footer_center: str | None = None
    footer_right: str | None = None
    font_size: float = 10
    color: str = "#000000"
    margin: float = 28
    bates_start: int | None = None
    bates_digits: int = 6
    bates_prefix: str = ""
    pages: str = "all"
    font: str = "helv"


@router.post("/header-footer", response_model=ToolResult)
def header_footer(req: HeaderFooterRequest):
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        idx = pages_of(doc, req.pages)
        total = len(idx)
        rgb = hex_to_rgb(req.color)
        now = _dt.datetime.now()
        base = {
            "date": now.date().isoformat(),
            "datetime": now.strftime("%Y-%m-%d %H:%M"),
            "title": (doc.metadata or {}).get("title") or "",
            "filename": sf.name,
        }
        slots = {
            "top-left": req.header_left,
            "top-center": req.header_center,
            "top-right": req.header_right,
            "bottom-left": req.footer_left,
            "bottom-center": req.footer_center,
            "bottom-right": req.footer_right,
        }
        for k, i in enumerate(idx):
            extra = dict(base)
            if req.bates_start is not None:
                extra["bates"] = f"{req.bates_prefix}{req.bates_start + k:0{req.bates_digits}d}"
            else:
                extra["bates"] = ""
            for where, fmt in slots.items():
                if fmt:
                    text = fill_placeholders(fmt, k + 1, total, extra)
                    draw_slot_text(doc[i], text, where, req.font_size, rgb, req.margin, font_for(req.font))
        out = save_doc(doc, with_suffix(sf.name, "-stamped"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"pages": total})


# ---- background ------------------------------------------------------------------------


class BackgroundRequest(BaseModel):
    file_id: str
    password: str | None = None
    color: str | None = "#fff8e1"
    image_file_id: str | None = None
    opacity: float = Field(default=1.0, ge=0, le=1)
    pages: str = "all"
    fit: Literal["cover", "contain", "stretch"] = "cover"


def _fit_rect(pr: pymupdf.Rect, iw: int, ih: int, mode: str) -> tuple[pymupdf.Rect, bool]:
    if mode == "stretch":
        return pr, False
    if mode == "contain":
        return pr, True
    # cover: scale so the image covers the page, centred (overflow is clipped by the page)
    scale = max(pr.width / iw, pr.height / ih)
    w, h = iw * scale, ih * scale
    cx, cy = pr.width / 2, pr.height / 2
    return pymupdf.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), False


@router.post("/background", response_model=ToolResult)
def background(req: BackgroundRequest):
    if not req.color and not req.image_file_id:
        raise HTTPException(status_code=422, detail="Provide a colour or an image")
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    png = None
    iw = ih = 0
    if req.image_file_id:
        from PIL import Image

        png = image_bytes_with_opacity(store.path(req.image_file_id), req.opacity)
        with Image.open(io.BytesIO(png)) as im:
            iw, ih = im.size
    try:
        rgb = hex_to_rgb(req.color) if req.color else None
        for i in pages_of(doc, req.pages):
            page = doc[i]
            if rgb and not png:
                page.draw_rect(unrot_page_rect(page), color=None, fill=rgb, fill_opacity=req.opacity, overlay=False)
            if png:
                rect, keep = _fit_rect(page.rect, iw, ih, req.fit)
                place_image(page, rect, stream=png, keep=keep, overlay=False)
        out = save_doc(doc, with_suffix(sf.name, "-background"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)])


# ---- metadata --------------------------------------------------------------------------


class MetadataRequest(BaseModel):
    file_id: str
    password: str | None = None
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    creator: str | None = None
    producer: str | None = None
    strip: bool = False


def _metadata_payload(doc: pymupdf.Document) -> dict[str, Any]:
    has_xml = False
    try:
        has_xml = bool(doc.xref_xml_metadata() > 0)
    except Exception:  # noqa: BLE001
        pass
    return {"metadata": doc.metadata or {}, "xml_metadata": has_xml, "page_count": doc.page_count}


@router.post("/metadata", response_model=ToolResult)
def set_metadata(req: MetadataRequest):
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        if req.strip:
            doc.set_metadata({})
            try:
                doc.del_xml_metadata()
            except Exception:  # noqa: BLE001
                pass
        md = {} if req.strip else dict(doc.metadata or {})
        for k in ("title", "author", "subject", "keywords", "creator", "producer"):
            v = getattr(req, k)
            if v is not None:
                md[k] = v
        md.pop("format", None)
        md.pop("encryption", None)
        doc.set_metadata(md)
        data = _metadata_payload(doc)
        out = save_doc(doc, with_suffix(sf.name, "-metadata"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data=data)


@router.get("/metadata/{file_id}")
def get_metadata(file_id: str, password: str | None = None):
    doc = open_pdf(file_id, password)
    try:
        return _metadata_payload(doc)
    finally:
        doc.close()


# ---- bookmarks -------------------------------------------------------------------------


class OutlineItem(BaseModel):
    level: int = Field(ge=1)
    title: str
    page: int = Field(ge=1)


class BookmarksRequest(BaseModel):
    file_id: str
    password: str | None = None
    outline: str | list[OutlineItem] | None = None
    auto: bool = False


def parse_outline_text(text: str) -> list[list]:
    toc = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip(" \t"))
        level = indent // 2 + 1 if raw.startswith(" ") else (indent + 1 if raw.startswith("\t") else 1)
        body = raw.strip()
        if "|" in body:
            title, pg = body.rsplit("|", 1)
            try:
                page = int(pg.strip())
            except ValueError as e:
                raise HTTPException(status_code=422, detail=f"Bad outline line: {raw!r}") from e
        else:
            title, page = body, 1
        toc.append([level, title.strip(), page])
    return toc


def normalize_toc(toc: list[list], page_count: int) -> list[list]:
    """Clamp pages and make levels strictly hierarchical (a level may only grow by one)."""
    out: list[list] = []
    prev = 0
    for level, title, page in toc:
        level = max(1, min(level, prev + 1))
        out.append([level, title, max(1, min(int(page), page_count))])
        prev = level
    return out


def detect_headings(doc: pymupdf.Document, max_levels: int = 3) -> list[list]:
    sizes: list[float] = []
    lines: list[tuple[int, float, str]] = []  # (page, size, text)
    for pno, page in enumerate(doc, start=1):
        for b in page.get_text("dict").get("blocks", []):
            if b.get("type") != 0:
                continue
            for ln in b.get("lines", []):
                spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
                if not spans:
                    continue
                text = " ".join(s["text"].strip() for s in spans)
                size = max(s["size"] for s in spans)
                for s in spans:
                    sizes.extend([round(s["size"], 1)] * max(1, len(s["text"].strip())))
                lines.append((pno, round(size, 1), text))
    if not sizes:
        return []
    body = statistics.median(sizes)
    heads = [ln for ln in lines if ln[1] > body * 1.3 and 2 <= len(ln[2]) <= 120]
    if not heads:
        return []
    ranks = sorted({h[1] for h in heads}, reverse=True)[:max_levels]
    toc: list[list] = []
    seen: set[tuple[str, int]] = set()
    for pno, size, text in heads:
        if size not in ranks:
            continue
        key = (text.lower(), pno)
        if key in seen:
            continue
        seen.add(key)
        toc.append([ranks.index(size) + 1, text, pno])
    return toc


@router.post("/bookmarks", response_model=ToolResult)
def set_bookmarks(req: BookmarksRequest):
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    warnings: list[str] = []
    try:
        if isinstance(req.outline, str) and req.outline.strip():
            toc = parse_outline_text(req.outline)
        elif isinstance(req.outline, list) and req.outline:
            toc = [[o.level, o.title, o.page] for o in req.outline]
        else:
            toc = detect_headings(doc)
            if not toc:
                warnings.append("no headings detected; outline left unchanged")
                toc = doc.get_toc(simple=True)
        toc = normalize_toc(toc, doc.page_count)
        doc.set_toc(toc)
        out = save_doc(doc, with_suffix(sf.name, "-bookmarks"))
        data = {"toc": [{"level": lv, "title": t, "page": p} for lv, t, p in toc]}
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data=data, warnings=warnings)


@router.get("/bookmarks/{file_id}")
def get_bookmarks(file_id: str, password: str | None = None):
    doc = open_pdf(file_id, password)
    try:
        return [{"level": lv, "title": t, "page": max(1, p)} for lv, t, p in doc.get_toc(simple=True)]
    finally:
        doc.close()


# ---- crop --------------------------------------------------------------------------------


class CropRequest(BaseModel):
    file_id: str
    password: str | None = None
    pages: str = "all"
    top: float = 0
    right: float = 0
    bottom: float = 0
    left: float = 0
    auto: bool = False
    rect: Rect4 | None = None
    padding: float = 10


def content_bbox(page: pymupdf.Page) -> pymupdf.Rect:
    """Union of everything drawn on the page, in unrotated coordinates."""
    bbox = pymupdf.Rect()
    for _, r in page.get_bboxlog():
        rr = pymupdf.Rect(r)
        if not rr.is_empty and not rr.is_infinite:
            bbox |= rr
    for b in page.get_text("blocks"):
        bbox |= pymupdf.Rect(b[:4])
    for info in page.get_image_info():
        bbox |= pymupdf.Rect(info["bbox"])
    return bbox & unrot_page_rect(page)


@router.post("/crop", response_model=ToolResult)
def crop(req: CropRequest):
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    warnings: list[str] = []
    try:
        for i in pages_of(doc, req.pages):
            page = doc[i]
            pr = page.rect
            if req.rect is not None:
                rect = R(req.rect)
            elif req.auto:
                cb = content_bbox(page)
                if cb.is_empty:
                    warnings.append(f"page {i + 1}: no content found, left unchanged")
                    continue
                pad = req.padding
                cb = pymupdf.Rect(cb.x0 - pad, cb.y0 - pad, cb.x1 + pad, cb.y1 + pad) & unrot_page_rect(page)
                set_cropbox_unrotated(page, cb)
                continue
            else:
                rect = pymupdf.Rect(pr.x0 + req.left, pr.y0 + req.top, pr.x1 - req.right, pr.y1 - req.bottom)
            if rect.is_empty or rect.width < 1 or rect.height < 1:
                warnings.append(f"page {i + 1}: crop box would be empty, left unchanged")
                continue
            set_cropbox_display(page, rect)
        out = save_doc(doc, with_suffix(sf.name, "-cropped"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], warnings=warnings)


# ---- resize ---------------------------------------------------------------------------


class ResizeRequest(BaseModel):
    file_id: str
    password: str | None = None
    size: str = "A4"
    width: float | None = None
    height: float | None = None
    landscape: bool = False
    mode: Literal["fit", "fill", "stretch"] = "fit"
    pages: str = "all"


def show_page_upright(target: pymupdf.Page, rect: pymupdf.Rect, src: pymupdf.Document, pno: int, keep: bool = True):
    """``show_pdf_page`` that honours the *source* page's /Rotate (which PyMuPDF ignores)."""
    rot = (-src[pno].rotation) % 360
    target.show_pdf_page(rect, src, pno, keep_proportion=keep, rotate=rot)


@router.post("/resize", response_model=ToolResult)
def resize(req: ResizeRequest):
    if req.size.lower() == "custom":
        if not req.width or not req.height:
            raise HTTPException(status_code=422, detail="custom size needs width and height")
        tw, th = float(req.width), float(req.height)
    else:
        r = pymupdf.paper_rect(req.size)
        if r.is_empty or r.width <= 0:
            raise HTTPException(status_code=422, detail=f"Unknown paper size {req.size!r}")
        tw, th = r.width, r.height
    if req.landscape and tw < th:
        tw, th = th, tw
    src = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    out_doc = pymupdf.open()
    try:
        idx = set(pages_of(src, req.pages))
        for i in range(src.page_count):
            if i not in idx:
                out_doc.insert_pdf(src, from_page=i, to_page=i)
                continue
            sp = src[i]
            np_ = out_doc.new_page(width=tw, height=th)
            target = np_.rect
            if req.mode == "fill":
                scale = max(tw / sp.rect.width, th / sp.rect.height)
                w, h = sp.rect.width * scale, sp.rect.height * scale
                target = pymupdf.Rect((tw - w) / 2, (th - h) / 2, (tw + w) / 2, (th + h) / 2)
            show_page_upright(np_, target, src, i, keep=req.mode != "stretch")
        out = save_doc(out_doc, with_suffix(sf.name, "-resized"))
    finally:
        out_doc.close()
        src.close()
    return ToolResult(outputs=[file_out(out)], data={"width": tw, "height": th})


# ---- annotations: remove / flatten ---------------------------------------------------------


class RemoveAnnotsRequest(BaseModel):
    file_id: str
    password: str | None = None
    types: list[str] | None = None
    pages: str = "all"


@router.post("/remove-annotations", response_model=ToolResult)
def remove_annotations(req: RemoveAnnotsRequest):
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    removed = 0
    try:
        wanted = {t.lower() for t in req.types} if req.types else None
        for i in pages_of(doc, req.pages):
            page = doc[i]
            xrefs = [a.xref for a in page.annots() if wanted is None or a.type[1].lower() in wanted]
            for xref in xrefs:
                page.delete_annot(find_annot(page, xref))
                removed += 1
        out = save_doc(doc, with_suffix(sf.name, "-no-annots"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"removed": removed})


class FileRequest(BaseModel):
    file_id: str
    password: str | None = None


@router.post("/flatten-annotations", response_model=ToolResult)
def flatten_annotations(req: FileRequest):
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        doc.bake(annots=True, widgets=False)
        out = save_doc(doc, with_suffix(sf.name, "-flat"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)])
