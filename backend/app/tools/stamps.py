"""Stamp library (Acrobat's Stamp tool): built-in business, dynamic and Sign Here stamps, custom
stamps made from images or PDF pages, user categories, an identity for dynamic stamps, applying
stamps as real Stamp annotations or burned into the page, and flattening Stamp annotations.

PDF mechanics:

* Built-in stamps are drawn as vector art on a one-page scratch PDF (shape, border, label and the
  optional dynamic sub-text) with PyMuPDF; previews and raster placements render that page.
* ``as_annotation`` adds a ``/Subtype /Stamp`` annotation whose normal appearance (``/AP /N``) is
  our own Form XObject. PyMuPDF's ``add_stamp_annot`` only knows its 14 text stamps, so we let it
  create the annotation dictionary and then point ``/AP /N`` at a Form XObject built from a scratch
  page (the page's content stream + resources, BBox = the annotation size). Viewers show that
  appearance and the stamp stays a movable, deletable comment with author/subject/opacity.
* Burned stamps go straight into the page content (``insert_image``, or ``show_pdf_page`` for crisp
  vector output) so they can no longer be moved.
* Flattening uses QPDF's appearance placement (``Annotation.get_page_content_for_appearance``) via
  pikepdf: the appearance Form XObject is added to the page resources and drawn at the annotation
  rectangle (honouring ``/Matrix`` and ``/CA``), then the annotation and its popup are removed.
"""

from __future__ import annotations

import datetime as _dt
import functools
import hashlib
import html
import io
import json
import logging
import math
import os
import re
import string
import threading
import uuid
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

from ..auth import Principal, get_principal
from ..config import settings
from ..db import get_db, iso
from ..models.stamps import CUSTOM_STAMP_ADDED_COLUMNS, CustomStamp, StampCategory, StampIdentity
from ..pdfutil import file_out, open_pdf, require_pdf, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import sanitize_filename, store

router = APIRouter(prefix="/api/stamps", tags=["stamps"])
log = logging.getLogger("folio.stamps")


class StampSettings(BaseSettings):
    """``FOLIO_STAMPS_DIR`` moves the custom stamp folder (default ``<data_dir>-stamps``, see stamps_root)."""

    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    stamps_dir: Path | None = None
    max_custom_stamps: int = 500
    max_stamp_categories: int = 100


stamp_settings = StampSettings()

# ---- small geometry / colour helpers (local, so this module does not depend on edit.py) ----------


def hex_to_rgb(s: str | None) -> tuple[float, float, float] | None:
    """``"#rrggbb"`` (or ``"rgb"``) -> ``(r, g, b)`` floats in 0..1; ``None``/empty -> ``None``."""
    if not s:
        return None
    s = s.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        raise ValueError(f"Bad color: {s!r}")
    return (int(s[0:2], 16) / 255, int(s[2:4], 16) / 255, int(s[4:6], 16) / 255)


def to_page_space(page: pymupdf.Page, rect: pymupdf.Rect) -> pymupdf.Rect:
    """Displayed (rotated, ``page.rect``) space -> PyMuPDF's unrotated page space."""
    rect = pymupdf.Rect(rect)
    if page.rotation == 0:
        return rect
    return (rect * page.derotation_matrix).normalize()


# ---- plan gating ------------------------------------------------------------------------------

TOOL_TIERS: dict[str, str] = {
    "stamp-library": "plus",
    "stamp-flatten": "plus",
    "stamp-custom": "plus",
    "stamp-categories": "plus",
    "stamp-identity": "plus",
    "stamp-annotations": "plus",
}
TOOL_LABELS: dict[str, str] = {
    "stamp-library": "Stamp library",
    "stamp-flatten": "Flatten stamps",
    "stamp-custom": "Custom stamps",
    "stamp-categories": "Stamp categories",
    "stamp-identity": "Stamp identity",
    "stamp-annotations": "List stamp comments",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/stamps/apply"): "stamp-library",
    ("POST", "/api/stamps/flatten"): "stamp-flatten",
    ("POST", "/api/stamps/custom"): "stamp-custom",
    ("PUT", "/api/stamps/custom/{stamp_id}"): "stamp-custom",
    ("DELETE", "/api/stamps/custom/{stamp_id}"): "stamp-custom",
    ("POST", "/api/stamps/custom/{stamp_id}/duplicate"): "stamp-custom",
    ("POST", "/api/stamps/categories"): "stamp-categories",
    ("POST", "/api/stamps/identity"): "stamp-identity",
    ("POST", "/api/stamps/annotations"): "stamp-annotations",
}
NON_TASK_TOOLS: set[str] = {"stamp-custom", "stamp-categories", "stamp-identity", "stamp-annotations"}
FEATURES: dict[str, list[str]] = {
    "plus": [
        "Stamp library: business, dynamic and Sign Here stamps, plus custom stamps from your images",
        "Dynamic custom stamps with your name, e-mail, date and time, and stamps shared by your organization",
    ],
}

# ---- built-in catalog -------------------------------------------------------------------------

CAT_STANDARD = "Standard Business"
CAT_DYNAMIC = "Dynamic"
CAT_SIGN_HERE = "Sign Here"
BUILTIN_CATEGORIES = (CAT_STANDARD, CAT_DYNAMIC, CAT_SIGN_HERE)
DEFAULT_CUSTOM_CATEGORY = "Custom"

GREEN = "#1B7A3A"
RED = "#C0262D"
BLUE = "#1F4FA3"
ORANGE = "#E2531D"

Shape = Literal["rounded-rect", "rect", "oval", "none"]

FONTS: dict[str, tuple[str, str]] = {
    # style.font -> (label font, sub-text font), PDF Base-14 codes understood by PyMuPDF.
    "helvetica-bold": ("hebo", "helv"),
    "times-bold": ("tibo", "tiro"),
    "courier-bold": ("cobo", "cour"),
}
CAP_HEIGHT = {"hebo": 0.72, "tibo": 0.66, "cobo": 0.6}


@dataclass(frozen=True)
class BuiltinStamp:
    id: str
    category: str
    label: str
    color: str
    shape: str = "rounded-rect"
    border: float = 2.4
    border_style: str = "double"  # "double" | "single" | "none"
    fill: str = "tint"  # "tint" | "solid" | "none"
    text_color: str | None = None
    font: str = "helvetica-bold"
    rotation: float = 0.0
    sub_text: str | None = None
    arrow: str | None = None  # Sign Here pointer: "left" | "right" (the outline becomes an arrow)

    @property
    def dynamic(self) -> bool:
        return bool(self.sub_text and "{" in self.sub_text)

    @property
    def pdf_name(self) -> str:
        """Annotation ``/Name``: Acrobat's CamelCase names (``NotApproved``), ``#D`` prefix for dynamic."""
        camel = "".join(w.capitalize() for w in re.split(r"[^A-Za-z0-9]+", self.label) if w)
        return ("#D" + camel) if self.dynamic else camel

    def style(self) -> dict[str, Any]:
        return {
            "shape": self.shape,
            "color": self.color,
            "border": self.border,
            "border_style": self.border_style,
            "fill": self.fill,
            "text_color": self.text_color or (("#FFFFFF") if self.fill == "solid" else self.color),
            "font": self.font,
            "rotation": self.rotation,
            "sub_text": self.sub_text,
            "arrow": self.arrow,
        }


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


_STANDARD_SPECS: list[tuple[str, str, str]] = [
    ("Approved", GREEN, "rounded-rect"),
    ("Not Approved", RED, "rounded-rect"),
    ("Draft", BLUE, "rounded-rect"),
    ("Final", GREEN, "rounded-rect"),
    ("Completed", GREEN, "rounded-rect"),
    ("Confidential", RED, "rounded-rect"),
    ("For Comment", BLUE, "rounded-rect"),
    ("For Public Release", GREEN, "rounded-rect"),
    ("Not For Public Release", RED, "rounded-rect"),
    ("Information Only", BLUE, "rounded-rect"),
    ("Preliminary Results", BLUE, "rounded-rect"),
    ("Void", RED, "rect"),
    ("Experimental", BLUE, "rounded-rect"),
    ("Expired", RED, "rounded-rect"),
    ("Departmental", BLUE, "rounded-rect"),
    ("Received", GREEN, "oval"),
    ("Reviewed", GREEN, "rounded-rect"),
    ("Revised", BLUE, "rounded-rect"),
    ("Sign Here", ORANGE, "rounded-rect"),
    ("Witness", ORANGE, "rounded-rect"),
    ("Initial Here", ORANGE, "rounded-rect"),
    ("Top Secret", RED, "rect"),
    ("Urgent", RED, "rect"),
    ("Copy", BLUE, "rect"),
    ("Original", GREEN, "oval"),
    ("Paid", GREEN, "oval"),
    ("Faxed", BLUE, "rect"),
    ("Scanned", BLUE, "rect"),
]
_DYNAMIC_SPECS: list[tuple[str, str]] = [
    ("Approved", GREEN),
    ("Received", GREEN),
    ("Reviewed", GREEN),
    ("Revised", BLUE),
    ("Confidential", RED),
]
DYNAMIC_TEMPLATE = "By {name} at {date} {time}"
_SIGN_HERE_SPECS: list[tuple[str, str]] = [
    ("Sign Here", ORANGE),
    ("Initial Here", ORANGE),
    ("Witness", ORANGE),
    ("Accepted", GREEN),
    ("Rejected", RED),
]


def _build_catalog() -> dict[str, BuiltinStamp]:
    out: list[BuiltinStamp] = []
    for label, color, shape in _STANDARD_SPECS:
        out.append(BuiltinStamp(id=f"std-{_slug(label)}", category=CAT_STANDARD, label=label, color=color, shape=shape))
    for label, color in _DYNAMIC_SPECS:
        out.append(
            BuiltinStamp(
                id=f"dyn-{_slug(label)}",
                category=CAT_DYNAMIC,
                label=label,
                color=color,
                sub_text=DYNAMIC_TEMPLATE,
            )
        )
    for label, color in _SIGN_HERE_SPECS:
        for side in ("right", "left"):
            out.append(
                BuiltinStamp(
                    id=f"sh-{_slug(label)}-{side}",
                    category=CAT_SIGN_HERE,
                    label=label,
                    color=color,
                    shape="rect",
                    arrow=side,
                    border=1.2,
                    border_style="single",
                    fill="solid",
                )
            )
    return {s.id: s for s in out}


BUILTINS: dict[str, BuiltinStamp] = _build_catalog()
CUSTOM_PREFIX = "custom-"

# ---- artwork ----------------------------------------------------------------------------------

LABEL_SIZE = 20.0
SUB_SIZE = 8.5


def _rgb(color: str) -> tuple[float, float, float]:
    try:
        c = hex_to_rgb(color)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return c or (0.0, 0.0, 0.0)


CSS_FAMILY = {"helvetica-bold": "sans-serif", "times-bold": "serif", "courier-bold": "monospace"}


def is_winansi(text: str) -> bool:
    """True when the Base-14 fonts (WinAnsi encoding) can show every character of ``text``."""
    try:
        text.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return True


def _html_line(text: str, size: float, family: str, bold: bool, align: str, color: str = "#000000") -> str:
    css = (
        f"margin:0;padding:0;white-space:nowrap;text-align:{align};font-family:{family};"
        f"font-weight:{'bold' if bold else 'normal'};font-size:{size:.3f}px;line-height:1.2;color:{color}"
    )
    return f'<p style="{css}">{html.escape(text)}</p>'


@functools.lru_cache(maxsize=512)
def measure_unicode_line(text: str, size: float, family: str, bold: bool = False) -> tuple[float, float]:
    """(advance width, baseline offset from the box top) of ``text`` laid out by MuPDF's HTML engine.

    Non-WinAnsi text (Arabic, Hebrew, Cyrillic, Greek, CJK, Polish ``Ł``...) is drawn with
    ``insert_htmlbox``: HarfBuzz shaping, bidi reordering and MuPDF's built-in Noto / Droid fallback
    fonts, embedded as subsets. The line is laid out once on a scratch page to measure it."""
    scratch = pymupdf.open()
    try:
        page = scratch.new_page(width=5000, height=size * 6)
        page.insert_htmlbox(page.rect, _html_line(text, size, family, bold, "left"), scale_low=1)
        x1, base = 0.0, None
        for block in page.get_text("rawdict")["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    x1 = max(x1, span["bbox"][2])
                    if base is None:
                        base = span["origin"][1]
        return x1, (base if base is not None else size * 0.95)
    finally:
        scratch.close()


def text_width(text: str, base14: str, family: str, bold: bool, size: float) -> float:
    if is_winansi(text):
        return pymupdf.Font(base14).text_length(text, size)
    return measure_unicode_line(text, size, family, bold)[0]


def draw_text_line(
    page: pymupdf.Page,
    text: str,
    cx: float,
    baseline: float,
    *,
    base14: str,
    family: str,
    bold: bool,
    size: float,
    rgb: tuple[float, float, float],
    opacity: float,
) -> None:
    """One line of text centred on ``cx`` with its baseline at ``baseline``."""
    if is_winansi(text):
        w = pymupdf.Font(base14).text_length(text, size)
        page.insert_text((cx - w / 2, baseline), text, fontname=base14, fontsize=size, color=rgb, fill_opacity=opacity)
        return
    w, base_off = measure_unicode_line(text, size, family, bold)
    color = "#" + "".join(f"{round(v * 255):02x}" for v in rgb)
    top = baseline - base_off
    box = pymupdf.Rect(cx - w / 2 - 4, top, cx + w / 2 + 4, top + size * 6)
    page.insert_htmlbox(box, _html_line(text, size, family, bold, "center", color), opacity=opacity, scale_low=1)


def render_builtin_art(stamp: BuiltinStamp, sub_lines: list[str], opacity: float = 1.0) -> pymupdf.Document:
    """Draw a built-in stamp as vector art on a one-page PDF sized exactly to the artwork."""
    label_code, sub_code = FONTS.get(stamp.font, FONTS["helvetica-bold"])
    family = CSS_FAMILY.get(stamp.font, "sans-serif")
    label = stamp.label.upper()
    color = _rgb(stamp.color)
    text_color = _rgb(stamp.style()["text_color"])
    sub_lines = [s for s in sub_lines if s.strip()]

    label_w = text_width(label, label_code, family, True, LABEL_SIZE)
    sub_ws = [text_width(s, sub_code, family, False, SUB_SIZE) for s in sub_lines]
    cap = CAP_HEIGHT.get(label_code, 0.7) * LABEL_SIZE
    bw = stamp.border if stamp.border_style != "none" and stamp.shape != "none" else 0.0
    pad_x, pad_top, gap, line_h = 12.0 + bw, 9.0 + bw, 5.0, SUB_SIZE * 1.25
    pad_bottom = (7.0 if sub_lines else 9.0) + bw
    inner_w = max([label_w, *sub_ws])
    box_w = inner_w + 2 * pad_x
    box_h = pad_top + cap + ((gap + len(sub_lines) * line_h) if sub_lines else 0.0) + pad_bottom

    # Outer page size per shape; ``body`` is where the text block is centred.
    m = bw / 2 + 0.5  # keep strokes inside the page
    if stamp.arrow in ("left", "right"):
        tip = box_h * 0.45
        page_w, page_h = box_w + tip + 2 * m, box_h + 2 * m
        body = (
            pymupdf.Rect(m, m, m + box_w, m + box_h)
            if stamp.arrow == "right"
            else pymupdf.Rect(m + tip, m, m + tip + box_w, m + box_h)
        )
    elif stamp.shape == "oval":
        page_w, page_h = box_w * 1.2 + 2 * m, box_h * 1.45 + 2 * m
        body = pymupdf.Rect(0, 0, page_w, page_h)
    else:
        page_w, page_h = box_w + 2 * m, box_h + 2 * m
        body = pymupdf.Rect(m, m, m + box_w, m + box_h)

    art = pymupdf.open()
    page = art.new_page(width=page_w, height=page_h)
    outline = pymupdf.Rect(m, m, page_w - m, page_h - m)
    fill_color = color if stamp.fill in ("tint", "solid") else None
    fill_opacity = (0.12 if stamp.fill == "tint" else 1.0) * opacity
    stroke = color if bw > 0 else None

    if stamp.shape != "none":
        sh = page.new_shape()
        radius = min(0.5, 7.0 / max(1.0, min(outline.width, outline.height)))
        if stamp.arrow in ("left", "right"):
            tip = outline.height * 0.45
            x0, y0, x1, y1 = outline.x0, outline.y0, outline.x1, outline.y1
            ym = (y0 + y1) / 2
            if stamp.arrow == "right":
                pts = [(x0, y0), (x1 - tip, y0), (x1, ym), (x1 - tip, y1), (x0, y1), (x0, y0)]
            else:
                pts = [(x0 + tip, y0), (x1, y0), (x1, y1), (x0 + tip, y1), (x0, ym), (x0 + tip, y0)]
            sh.draw_polyline([pymupdf.Point(*p) for p in pts])
        elif stamp.shape == "rounded-rect":
            sh.draw_rect(outline, radius=radius)
        elif stamp.shape == "rect":
            sh.draw_rect(outline)
        elif stamp.shape == "oval":
            sh.draw_oval(outline)
        sh.finish(
            color=stroke,
            fill=fill_color,
            width=bw or 0,
            fill_opacity=fill_opacity,
            stroke_opacity=opacity,
            closePath=True,
            lineJoin=1,
        )
        if stamp.border_style == "double" and bw > 0 and not stamp.arrow:
            inset = bw + 1.6
            inner = pymupdf.Rect(outline.x0 + inset, outline.y0 + inset, outline.x1 - inset, outline.y1 - inset)
            if not inner.is_empty:
                if stamp.shape == "rounded-rect":
                    sh.draw_rect(inner, radius=min(0.5, max(0.01, 5.0 / max(1.0, min(inner.width, inner.height)))))
                elif stamp.shape == "rect":
                    sh.draw_rect(inner)
                elif stamp.shape == "oval":
                    sh.draw_oval(inner)
                sh.finish(color=color, width=0.8, stroke_opacity=opacity)
        sh.commit()

    # Text block, vertically centred in ``body``.
    block_h = cap + ((gap + len(sub_lines) * line_h - (line_h - SUB_SIZE * 0.95)) if sub_lines else 0.0)
    top = body.y0 + (body.height - block_h) / 2
    baseline = top + cap
    cx = body.x0 + body.width / 2
    common: dict[str, Any] = {"family": family, "rgb": text_color, "opacity": opacity}
    draw_text_line(page, label, cx, baseline, base14=label_code, bold=True, size=LABEL_SIZE, **common)
    y = baseline + gap + SUB_SIZE * 0.95
    for s in sub_lines:
        draw_text_line(page, s, cx, y, base14=sub_code, bold=False, size=SUB_SIZE, **common)
        y += line_h
    return art


def _bbox_size(w: float, h: float, deg: float) -> tuple[float, float]:
    """Axis-aligned size of a w x h box rotated by ``deg``."""
    a = math.radians(deg % 360)
    c, s = abs(math.cos(a)), abs(math.sin(a))
    if c < 1e-9:
        c = 0.0
    if s < 1e-9:
        s = 0.0
    return w * c + h * s, w * s + h * c


# ---- dynamic text -----------------------------------------------------------------------------


class _SafeFormat(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def resolve_tz(name: str | None) -> _dt.tzinfo | None:
    """IANA zone (``Europe/Berlin``), ``UTC`` or a fixed offset (``+03:00``); None = server local."""
    if not name or not name.strip():
        return None
    name = name.strip()
    if name.upper() in ("UTC", "Z", "GMT"):
        return _dt.UTC
    m = re.fullmatch(r"(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?", name, flags=re.I)
    if m:
        hours, minutes = int(m.group(2)), int(m.group(3) or 0)
        if hours > 14 or minutes > 59:
            raise HTTPException(status_code=422, detail=f"Bad UTC offset: {name}")
        delta = timedelta(hours=hours, minutes=minutes)
        return timezone(delta if m.group(1) == "+" else -delta)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise HTTPException(status_code=422, detail=f"Unknown time zone: {name}") from e


def _strftime(now: _dt.datetime, fmt: str, what: str) -> str:
    try:
        return now.strftime(fmt)
    except (ValueError, OverflowError) as e:
        raise HTTPException(status_code=422, detail=f"Bad {what} format {fmt!r}: {e}") from e


def expand_template(
    template: str | None,
    *,
    name: str,
    title: str = "",
    organization: str = "",
    email: str = "",
    date_format: str = "%b %d, %Y",
    time_format: str = "%I:%M %p",
    tz: str | None = None,
    now: _dt.datetime | None = None,
) -> list[str]:
    """Fill ``{name} {title} {organization} {email} {date} {time} {datetime} {tz}`` placeholders."""
    if not template:
        return []
    zone = resolve_tz(tz)
    now = now or (_dt.datetime.now(zone) if zone else _dt.datetime.now().astimezone())
    date_s = _strftime(now, date_format, "date")
    time_s = _strftime(now, time_format, "time")
    values = _SafeFormat(
        name=name,
        title=title,
        organization=organization,
        email=email,
        date=date_s,
        time=time_s,
        datetime=f"{date_s} {time_s}",
        tz=now.tzname() or "",
    )
    text = _substitute(template, values)
    return [line.strip() for line in text.splitlines() if line.strip()]


_PLACEHOLDER_RE = re.compile(r"\{\{|\}\}|\{([A-Za-z_]+)\}")


def _substitute(template: str, values: dict[str, str]) -> str:
    """Plain placeholder substitution - never ``str.format``.

    ``format_map`` would evaluate attribute/index traversal (``{name.__doc__}``) and nested,
    value-controlled format specs (``{name:{title}}`` -> unbounded padding), so only bare
    ``{field}`` names are replaced; ``{{``/``}}`` are literal braces and anything else is left as is.
    """

    def repl(m: re.Match[str]) -> str:
        tok = m.group(0)
        if tok == "{{":
            return "{"
        if tok == "}}":
            return "}"
        key = m.group(1)
        return values[key] if key in _TEMPLATE_FIELDS else tok

    return _PLACEHOLDER_RE.sub(repl, template)


# ---- custom stamp storage ---------------------------------------------------------------------


def default_stamps_dir() -> Path:
    """``<data_dir>-stamps`` next to the data folder: ``FileStore.sweep`` deletes every top-level
    folder of ``data_dir`` older than the upload TTL, so persistent artwork must live outside it."""
    data = settings.data_dir.resolve()
    return data.parent / f"{data.name}-stamps"


def stamps_root() -> Path:
    root = (stamp_settings.stamps_dir or default_stamps_dir()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if root.parent == store.root:
        # A configured folder inside the store root would be swept by mtime; keep it fresh.
        try:
            os.utime(root)
        except OSError:
            pass
    return root


def owner_dir(owner: str) -> Path:
    d = stamps_root() / hashlib.sha256(owner.encode()).hexdigest()[:24]
    d.mkdir(parents=True, exist_ok=True)
    return d


def custom_png(row: CustomStamp) -> bytes:
    """The stamp's PNG; re-created from the database copy when the file went missing."""
    path = owner_dir(row.owner) / row.filename
    if path.exists():
        return path.read_bytes()
    if row.image_png:
        path.write_bytes(row.image_png)
        return row.image_png
    raise HTTPException(status_code=410, detail=f"The image for stamp '{row.name}' is missing")


def _custom_id(row: CustomStamp) -> str:
    return CUSTOM_PREFIX + row.id


_schema_checked: set[int] = set()
_schema_lock = threading.Lock()


def ensure_stamp_schema(db: Session) -> None:
    """Add the dynamic-stamp columns to a ``custom_stamps`` table created by an older version."""
    bind = db.get_bind()
    key = id(getattr(bind, "engine", bind))
    if key in _schema_checked:
        return
    with _schema_lock:
        if key in _schema_checked:
            return
        table = CustomStamp.__table__
        try:
            have = {c["name"] for c in inspect(bind).get_columns(table.name, schema=table.schema)}
        except Exception:  # noqa: BLE001 - no table yet (create_all makes it with every column)
            have = None
        if have:
            for name, ddl in CUSTOM_STAMP_ADDED_COLUMNS:
                if name not in have:
                    db.execute(text(f"ALTER TABLE {table.fullname} ADD COLUMN {name} {ddl}"))
            db.commit()
        _schema_checked.add(key)


def _shared_custom(db: Session, principal: Principal, raw_id: str) -> CustomStamp | None:
    """A custom stamp shared with the caller's organization (read-only use), or None."""
    if principal.user is None:
        return None
    from . import teams  # noqa: PLC0415 - optional feature module, imported lazily to avoid cycles

    if teams.can_use_shared(db, principal.user, "stamp", raw_id) is None:
        return None
    return db.get(CustomStamp, raw_id)


def _usable_custom(db: Session, principal: Principal, stamp_id: str) -> tuple[CustomStamp, bool]:
    """(row, shared) for a custom stamp the caller owns or that their organization shares."""
    raw = stamp_id[len(CUSTOM_PREFIX) :] if stamp_id.startswith(CUSTOM_PREFIX) else stamp_id
    try:
        return _get_custom(db, principal.subject, stamp_id), False
    except HTTPException:
        row = _shared_custom(db, principal, raw) if re.fullmatch(r"[0-9a-f-]{36}", raw) else None
        if row is None:
            raise
        return row, True


DYNAMIC_FONTS: dict[str, tuple[str, str]] = {
    # editor font -> (Base-14 code, CSS family for non-WinAnsi text)
    "helvetica": ("helv", "sans-serif"),
    "helvetica-bold": ("hebo", "sans-serif"),
    "times": ("tiro", "serif"),
    "times-bold": ("tibo", "serif"),
    "courier": ("cour", "monospace"),
    "courier-bold": ("cobo", "monospace"),
}
CUSTOM_NAT_W = 144.0  # natural width of a custom stamp, points
DEFAULT_TEXT_RECT = (0.06, 0.55, 0.94, 0.95)


def _text_rect_of(row: CustomStamp) -> tuple[float, float, float, float]:
    try:
        r = json.loads(row.text_rect or "null")
        if isinstance(r, list) and len(r) == 4:
            x0, y0, x1, y1 = (float(v) for v in r)
            if 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1:
                return x0, y0, x1, y1
    except (TypeError, ValueError):
        pass
    return DEFAULT_TEXT_RECT


def render_dynamic_custom(row: CustomStamp, png: bytes, lines: list[str], opacity: float = 1.0) -> pymupdf.Document:
    """The custom stamp's image with the expanded template lines drawn into its text box.

    One-page document of the stamp's natural size (144 pt wide). Lines are centred in the box; the
    font size starts at ``row.size`` and shrinks until every line fits its width and the block fits
    the box height.
    """
    nat_h = CUSTOM_NAT_W * row.height_px / max(1, row.width_px)
    doc = pymupdf.open()
    page = doc.new_page(width=CUSTOM_NAT_W, height=nat_h)
    page.insert_image(page.rect, stream=png, keep_proportion=False)
    if not lines:
        return doc
    fx0, fy0, fx1, fy1 = _text_rect_of(row)
    box = pymupdf.Rect(fx0 * CUSTOM_NAT_W, fy0 * nat_h, fx1 * CUSTOM_NAT_W, fy1 * nat_h)
    base14, family = DYNAMIC_FONTS.get(row.font or "helvetica", DYNAMIC_FONTS["helvetica"])
    bold = base14 in ("hebo", "tibo", "cobo")
    rgb = _rgb(row.colour or "#1F4FA3")
    size = float(row.size or 9.0)
    lead = 1.2
    while size > 3:
        widest = max(text_width(t, base14, family, bold, size) for t in lines)
        if widest <= box.width and size * lead * len(lines) <= box.height:
            break
        size -= 0.25
    block_h = size * lead * len(lines)
    top = box.y0 + max(0.0, (box.height - block_h) / 2)
    cx = (box.x0 + box.x1) / 2
    for i, t in enumerate(lines):
        baseline = top + size * (i * lead + 0.95)
        draw_text_line(page, t, cx, baseline, base14=base14, family=family, bold=bold, size=size, rgb=rgb,
                       opacity=opacity)  # fmt: skip
    return doc


def _expand_for(row: CustomStamp, ident: dict[str, Any], **kw: Any) -> list[str]:
    return expand_template(
        row.dynamic_template,
        name=(kw.get("name") or ident.get("name") or "Unknown").strip(),
        title=(kw.get("title") if kw.get("title") is not None else ident.get("title")) or "",
        organization=(kw.get("organization") if kw.get("organization") is not None else ident.get("organization"))
        or "",
        email=ident.get("email") or "",
        date_format=kw.get("date_format") or "%b %d, %Y",
        time_format=kw.get("time_format") or "%I:%M %p",
        tz=kw.get("tz"),
    )


def _get_custom(db: Session, owner: str, stamp_id: str) -> CustomStamp:
    raw = stamp_id[len(CUSTOM_PREFIX) :] if stamp_id.startswith(CUSTOM_PREFIX) else stamp_id
    row = db.get(CustomStamp, raw) if re.fullmatch(r"[0-9a-f-]{36}", raw) else None
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail=f"Custom stamp {stamp_id} not found")
    return row


def _custom_by_name(db: Session, owner: str, name: str) -> CustomStamp | None:
    """A custom stamp by its (case-insensitive) name; ``Category/Name`` picks one when names repeat."""
    name = re.sub(r"\s+", " ", name.strip())
    cat_name, _, stamp_name = name.rpartition("/")
    stamp_name = stamp_name.strip()
    q = select(CustomStamp).where(CustomStamp.owner == owner, func.lower(CustomStamp.name) == stamp_name.lower())
    rows = list(db.scalars(q))
    if cat_name.strip():
        cat = _find_category(db, owner, cat_name.strip())
        rows = [r for r in rows if cat is not None and r.category_id == cat.id]
    if len(rows) > 1:
        detail = f"Several custom stamps are named '{stamp_name}'; use Category/Name or the stamp id"
        raise HTTPException(status_code=409, detail=detail)
    return rows[0] if rows else None


def _categories(db: Session, owner: str) -> list[StampCategory]:
    return list(db.scalars(select(StampCategory).where(StampCategory.owner == owner).order_by(StampCategory.name)))


def _clean_category_name(name: str) -> str:
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name:
        raise HTTPException(status_code=422, detail="Category name is required")
    if len(name) > 100:
        raise HTTPException(status_code=422, detail="Category name is too long (max 100 characters)")
    if name.lower() in {c.lower() for c in BUILTIN_CATEGORIES}:
        raise HTTPException(status_code=422, detail=f"'{name}' is a built-in category; choose another name")
    return name


def _find_category(db: Session, owner: str, name: str) -> StampCategory | None:
    return db.scalar(
        select(StampCategory).where(StampCategory.owner == owner, func.lower(StampCategory.name) == name.lower())
    )


def _ensure_category(db: Session, owner: str, name: str) -> StampCategory:
    name = _clean_category_name(name)
    row = _find_category(db, owner, name)
    if row is None:
        if len(_categories(db, owner)) >= stamp_settings.max_stamp_categories:
            raise HTTPException(status_code=422, detail="Too many stamp categories")
        row = StampCategory(id=str(uuid.uuid4()), owner=owner, name=name)
        db.add(row)
        db.flush()
    return row


def _custom_dict(row: CustomStamp, category: str) -> dict[str, Any]:
    sid = _custom_id(row)
    return {
        "id": sid,
        "category": category,
        "category_id": row.category_id,
        "label": row.name,
        "custom": True,
        "dynamic": bool(row.dynamic_template),
        "dynamic_template": row.dynamic_template,
        "text_rect": list(_text_rect_of(row)) if row.dynamic_template else None,
        "font": row.font or "helvetica",
        "size": row.size or 9.0,
        "colour": row.colour or "#1F4FA3",
        "source": row.source_kind,
        "source_name": row.source_name,
        "width_px": row.width_px,
        "height_px": row.height_px,
        "keep_aspect": row.keep_aspect,
        "created_at": iso(row.created_at),
        "preview_url": f"/api/stamps/preview/{sid}",
    }


def _builtin_dict(s: BuiltinStamp) -> dict[str, Any]:
    return {
        "id": s.id,
        "category": s.category,
        "label": s.label,
        "custom": False,
        "dynamic": s.dynamic,
        "style": s.style(),
        "preview_url": f"/api/stamps/preview/{s.id}",
    }


# ---- identity ---------------------------------------------------------------------------------


def _identity(db: Session, principal: Principal) -> dict[str, Any]:
    row = db.scalar(select(StampIdentity).where(StampIdentity.owner == principal.subject))
    if row is not None:
        return {
            "name": row.name,
            "title": row.title,
            "organization": row.organization,
            "email": row.email,
            "saved": True,
        }
    user = principal.user
    return {
        "name": (getattr(user, "name", None) or getattr(user, "email", None) or "") if user else "",
        "title": "",
        "organization": "",
        "email": (getattr(user, "email", None) or "") if user else "",
        "saved": False,
    }


class IdentityIn(BaseModel):
    name: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=200)
    organization: str = Field(default="", max_length=200)
    email: str = Field(default="", max_length=320)


def _save_identity(db: Session, owner: str, body: IdentityIn) -> StampIdentity:
    row = db.scalar(select(StampIdentity).where(StampIdentity.owner == owner))
    if row is None:
        row = StampIdentity(id=str(uuid.uuid4()), owner=owner)
        db.add(row)
    row.name, row.title = body.name.strip(), body.title.strip()
    row.organization, row.email = body.organization.strip(), body.email.strip()
    db.flush()
    return row


@router.get("/identity")
def get_identity(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return _identity(db, principal)


@router.post("/identity")
def set_identity(body: IdentityIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    _save_identity(db, principal.subject, body)
    return _identity(db, principal)


# ---- library ----------------------------------------------------------------------------------


@router.get("/library")
def library(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Built-in categories with their stamps, then the caller's custom categories and stamps."""
    cats: list[dict[str, Any]] = []
    for cat in BUILTIN_CATEGORIES:
        stamps = [_builtin_dict(s) for s in BUILTINS.values() if s.category == cat]
        cats.append({"id": _slug(cat), "name": cat, "builtin": True, "stamps": stamps})
    owner = principal.subject
    ensure_stamp_schema(db)
    rows = list(db.scalars(select(CustomStamp).where(CustomStamp.owner == owner).order_by(CustomStamp.name)))
    custom_count = 0
    for c in _categories(db, owner):
        stamps = [_custom_dict(r, c.name) for r in rows if r.category_id == c.id]
        custom_count += len(stamps)
        cats.append({"id": c.id, "name": c.name, "builtin": False, "stamps": stamps})
    shared = organization_stamps(db, principal)
    if shared:
        cats.append({"id": "organization", "name": "Organization", "builtin": False, "shared": True, "stamps": shared})
    return {
        "categories": cats,
        "builtin_count": len(BUILTINS),
        "custom_count": custom_count,
        "shared_count": len(shared),
        "identity": _identity(db, principal),
        "positions": list(POSITIONS),
    }


def organization_stamps(db: Session, principal: Principal) -> list[dict[str, Any]]:
    """Custom stamps shared with the caller's organizations (read-only; ``Duplicate`` copies one)."""
    if principal.user is None:
        return []
    from . import teams  # noqa: PLC0415 - optional feature module, imported lazily to avoid cycles

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ref in teams.shared_refs(db, principal.user, "stamp"):
        raw = str(ref.get("ref_id") or "")
        if raw in seen or not re.fullmatch(r"[0-9a-f-]{36}", raw):
            continue
        row = db.get(CustomStamp, raw)
        if row is None or row.owner == principal.subject:
            continue
        if teams.can_use_shared(db, principal.user, "stamp", raw) is None:
            continue
        seen.add(raw)
        d = _custom_dict(row, "Organization")
        d.update(
            shared=True,
            read_only=True,
            org_id=ref.get("org_id"),
            org_name=ref.get("org_name"),
            shared_label=ref.get("label"),
        )
        out.append(d)
    return out


@router.get("/categories")
def list_categories(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return {"categories": _category_list(db, principal.subject)}


def _category_list(db: Session, owner: str) -> list[dict[str, Any]]:
    counts = dict(
        db.execute(
            select(CustomStamp.category_id, func.count())
            .where(CustomStamp.owner == owner)
            .group_by(CustomStamp.category_id)
        ).all()
    )
    out: list[dict[str, Any]] = [
        {"id": _slug(c), "name": c, "builtin": True, "count": sum(1 for s in BUILTINS.values() if s.category == c)}
        for c in BUILTIN_CATEGORIES
    ]
    out += [
        {"id": c.id, "name": c.name, "builtin": False, "count": int(counts.get(c.id, 0))}
        for c in _categories(db, owner)
    ]
    return out


class CategoryRequest(BaseModel):
    action: Literal["create", "rename", "delete"] = "create"
    name: str = Field(min_length=1, max_length=100)  # the category to create / rename / delete
    new_name: str | None = Field(default=None, max_length=100)
    stamps: Literal["move", "delete"] = "move"  # delete: what happens to the category's stamps
    move_to: str | None = Field(default=None, max_length=100)  # target category (created if missing)


@router.post("/categories")
def manage_categories(
    req: CategoryRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    owner = principal.subject
    data: dict[str, Any] = {"action": req.action}
    if req.action == "create":
        name = _clean_category_name(req.name)
        if _find_category(db, owner, name):
            raise HTTPException(status_code=409, detail=f"Category '{name}' already exists")
        row = _ensure_category(db, owner, name)
        data["category"] = {"id": row.id, "name": row.name}
    else:
        row = _find_category(db, owner, req.name.strip())
        if row is None:
            raise HTTPException(status_code=404, detail=f"Category '{req.name}' not found")
        if req.action == "rename":
            new_name = _clean_category_name(req.new_name or "")
            other = _find_category(db, owner, new_name)
            if other is not None and other.id != row.id:
                raise HTTPException(status_code=409, detail=f"Category '{new_name}' already exists")
            row.name = new_name
            db.flush()
            data["category"] = {"id": row.id, "name": row.name}
        else:
            members = list(
                db.scalars(select(CustomStamp).where(CustomStamp.owner == owner, CustomStamp.category_id == row.id))
            )
            if req.stamps == "delete":
                for m in members:
                    _delete_custom_files(m)
                    db.delete(m)
                data["deleted_stamps"] = len(members)
            elif members:
                target_name = (req.move_to or DEFAULT_CUSTOM_CATEGORY).strip()
                if target_name.lower() == row.name.lower():
                    raise HTTPException(status_code=422, detail="move_to must be a different category")
                target = _ensure_category(db, owner, target_name)
                for m in members:
                    m.category_id = target.id
                data["moved_stamps"] = len(members)
                data["moved_to"] = target.name
            db.delete(row)
            db.flush()
    data["categories"] = _category_list(db, owner)
    return data


# ---- custom stamps ----------------------------------------------------------------------------

MAX_STAMP_PX = 2400
MAX_SOURCE_PIXELS = 60_000_000
DynamicFont = Literal["helvetica", "helvetica-bold", "times", "times-bold", "courier", "courier-bold"]
_TEMPLATE_FIELDS = {"name", "title", "organization", "email", "date", "time", "datetime", "tz"}


def _valid_text_rect(v):
    if v is None:
        return v
    x0, y0, x1, y1 = (float(c) for c in v)
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise ValueError("text_rect is [x0, y0, x1, y1] in fractions of the image (0-1) with x0 < x1 and y0 < y1")
    if (x1 - x0) < 0.02 or (y1 - y0) < 0.02:
        raise ValueError("text_rect is too small")
    return (x0, y0, x1, y1)


def _valid_template(v):
    if v is None:
        return v
    v = v.strip()
    if not v:
        return None
    allowed = ", ".join(sorted(_TEMPLATE_FIELDS))
    try:
        parts = list(string.Formatter().parse(v))
    except ValueError as e:
        raise ValueError(f"Bad template: {e}; use {{field}} placeholders ({allowed}) and {{{{ }}}} for braces") from e
    for _literal, field, spec, conversion in parts:
        if field is None:
            continue
        if field not in _TEMPLATE_FIELDS:
            raise ValueError(f"Unknown placeholder {{{field}}}; use {allowed}")
        if spec or conversion:
            raise ValueError(f"Placeholder {{{field}}} cannot have a format spec or conversion")
    return v


def _blank_frame_png(colour: str) -> tuple[bytes, int, int]:
    """A transparent 600 x 220 px canvas with a rounded frame, for text-only dynamic stamps."""
    from PIL import Image, ImageDraw

    rgb = tuple(round(c * 255) for c in _rgb(colour))
    img = Image.new("RGBA", (600, 220), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((6, 6, 593, 213), radius=28, outline=(*rgb, 255), width=10)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), 600, 220


class CustomStampRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    category: str = Field(default=DEFAULT_CUSTOM_CATEGORY, max_length=100)
    image_file_id: str | None = None
    pdf_file_id: str | None = None
    file_id: str | None = None  # generic form: a PDF or an image, detected by content
    page: int = Field(default=1, ge=1)
    password: str | None = None
    keep_aspect: bool = True
    trim: bool = True  # crop transparent margins
    remove_white_background: bool = False  # make (near-)white pixels transparent, e.g. scanned signatures
    dpi: int = Field(default=200, ge=72, le=600)
    # Dynamic text drawn over the image at placement ({name} {date} {time} {email} {title} {organization}).
    # Without an image, a text-only stamp (a coloured frame) is created.
    dynamic_template: str | None = Field(default=None, max_length=300)
    text_rect: tuple[float, float, float, float] | None = None
    font: DynamicFont = "helvetica-bold"
    size: float = Field(default=9.0, ge=3, le=72)
    colour: str = Field(default="#1F4FA3", pattern=r"^#[0-9A-Fa-f]{6}$")

    @field_validator("text_rect")
    @classmethod
    def _check_rect(cls, v):
        return _valid_text_rect(v)

    @field_validator("dynamic_template")
    @classmethod
    def _check_template(cls, v):
        return _valid_template(v)


def _image_rgba(data: bytes, name: str):
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = MAX_SOURCE_PIXELS
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Could not read image {name}: {e}") from e
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGBA", "LA") and "transparency" in img.info:
        img = img.convert("RGBA")
    return img.convert("RGBA")


def _remove_white(img):
    """Fade near-white pixels to transparent (soft edge between 200 and 250 lightness)."""
    import numpy as np
    from PIL import Image

    a = np.asarray(img).astype(np.float32)
    light = a[..., :3].min(axis=2)
    keep = np.clip((250.0 - light) / 50.0, 0.0, 1.0)
    a[..., 3] = a[..., 3] * keep
    return Image.fromarray(a.clip(0, 255).astype(np.uint8), "RGBA")


def _finish_png(img, trim: bool) -> tuple[bytes, int, int]:
    from PIL import Image

    if trim:
        box = img.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()
        if box is None:
            raise HTTPException(status_code=422, detail="The stamp image is completely transparent")
        img = img.crop(box)
    if max(img.size) > MAX_STAMP_PX:
        img.thumbnail((MAX_STAMP_PX, MAX_STAMP_PX), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), img.width, img.height


def _source_png(req: CustomStampRequest) -> tuple[bytes, int, int, str, str]:
    """Return (png, w, h, source_kind, source_name) for the request's image or PDF page."""
    from PIL import Image

    fid = req.image_file_id or req.pdf_file_id or req.file_id
    if not fid:
        raise HTTPException(status_code=400, detail="Provide image_file_id, or pdf_file_id and page")
    sf = store.get(fid)
    with sf.fs_path.open("rb") as f:
        head = f.read(1024)
    is_pdf = b"%PDF" in head
    if req.image_file_id and is_pdf:
        raise HTTPException(status_code=400, detail=f"{sf.name} is a PDF; pass it as pdf_file_id")
    if req.pdf_file_id and not is_pdf:
        raise HTTPException(status_code=400, detail=f"{sf.name} is not a PDF")
    if is_pdf:
        doc = open_pdf(fid, req.password)
        try:
            if req.page > doc.page_count:
                raise HTTPException(status_code=422, detail=f"Page {req.page} out of range (1-{doc.page_count})")
            page = doc[req.page - 1]
            longest = max(page.rect.width, page.rect.height) or 1.0
            dpi = min(req.dpi, int(MAX_STAMP_PX * 72 / longest) or 72)
            # alpha=True renders onto a transparent background, so unpainted areas stay see-through.
            pix = page.get_pixmap(dpi=max(dpi, 36), alpha=True, annots=True)
            img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGBA")
        finally:
            doc.close()
        kind = "pdf"
    else:
        img = _image_rgba(sf.fs_path.read_bytes(), sf.name)
        kind = "image"
    if req.remove_white_background:
        img = _remove_white(img)
    png, w, h = _finish_png(img, req.trim)
    return png, w, h, kind, sf.name


def _delete_custom_files(row: CustomStamp) -> None:
    try:
        (owner_dir(row.owner) / row.filename).unlink(missing_ok=True)
    except OSError:
        log.warning("Could not delete custom stamp file %s", row.filename)


@router.post("/custom", response_model=ToolResult)
def create_custom(
    req: CustomStampRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Create a custom stamp from an image or a PDF page (rendered with a transparent background)."""
    owner = principal.subject
    count = db.scalar(select(func.count()).select_from(CustomStamp).where(CustomStamp.owner == owner)) or 0
    if count >= stamp_settings.max_custom_stamps:
        raise HTTPException(status_code=422, detail="Too many custom stamps; delete some first")
    name = re.sub(r"\s+", " ", req.name.strip())
    if not name:
        raise HTTPException(status_code=422, detail="Stamp name is required")
    ensure_stamp_schema(db)
    if not (req.image_file_id or req.pdf_file_id or req.file_id) and req.dynamic_template:
        png, w, h = _blank_frame_png(req.colour)
        kind, source_name = "text", "dynamic text"
    else:
        png, w, h, kind, source_name = _source_png(req)
    cat = _ensure_category(db, owner, req.category or DEFAULT_CUSTOM_CATEGORY)
    sid = str(uuid.uuid4())
    filename = f"{sid}.png"
    (owner_dir(owner) / filename).write_bytes(png)
    row = CustomStamp(
        id=sid,
        owner=owner,
        category_id=cat.id,
        name=name,
        filename=filename,
        source_kind=kind,
        source_name=source_name[:255],
        width_px=w,
        height_px=h,
        keep_aspect=req.keep_aspect,
        image_png=png,
        dynamic_template=req.dynamic_template,
        text_rect=json.dumps(list(req.text_rect or DEFAULT_TEXT_RECT)) if req.dynamic_template else None,
        font=req.font,
        size=req.size,
        colour=req.colour,
    )
    db.add(row)
    db.flush()
    preview = store.save_bytes(png, sanitize_filename(f"{name}.png", "stamp.png"), "image/png")
    return ToolResult(
        outputs=[file_out(preview)],
        data={"stamp": _custom_dict(row, cat.name), "message": f"Stamp '{name}' added to '{cat.name}'"},
    )


class CustomStampUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    category: str | None = Field(default=None, min_length=1, max_length=100)
    keep_aspect: bool | None = None
    # Dynamic text; an empty template turns the stamp back into a plain image stamp.
    dynamic_template: str | None = Field(default=None, max_length=300)
    text_rect: tuple[float, float, float, float] | None = None
    font: DynamicFont | None = None
    size: float | None = Field(default=None, ge=3, le=72)
    colour: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")

    @field_validator("text_rect")
    @classmethod
    def _check_rect(cls, v):
        return _valid_text_rect(v)

    @field_validator("dynamic_template")
    @classmethod
    def _check_template(cls, v):
        if v is not None and not v.strip():
            return ""
        return _valid_template(v)


@router.put("/custom/{stamp_id}")
def update_custom(
    stamp_id: str, body: CustomStampUpdate, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Rename a custom stamp, move it to another category (created if missing) or change keep_aspect."""
    owner = principal.subject
    row = _get_custom(db, owner, stamp_id)
    if body.name is not None:
        name = re.sub(r"\s+", " ", body.name.strip())
        if not name:
            raise HTTPException(status_code=422, detail="Stamp name is required")
        row.name = name
    if body.category is not None:
        row.category_id = _ensure_category(db, owner, body.category).id
    if body.keep_aspect is not None:
        row.keep_aspect = body.keep_aspect
    if body.dynamic_template is not None:
        row.dynamic_template = body.dynamic_template or None
        if row.dynamic_template and not row.text_rect:
            row.text_rect = json.dumps(list(DEFAULT_TEXT_RECT))
    if body.text_rect is not None:
        row.text_rect = json.dumps(list(body.text_rect))
    if body.font is not None:
        row.font = body.font
    if body.size is not None:
        row.size = body.size
    if body.colour is not None:
        row.colour = body.colour
    db.flush()
    cat = db.get(StampCategory, row.category_id)
    return {"stamp": _custom_dict(row, cat.name if cat else DEFAULT_CUSTOM_CATEGORY)}


class DuplicateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    category: str = Field(default=DEFAULT_CUSTOM_CATEGORY, min_length=1, max_length=100)


@router.post("/custom/{stamp_id}/duplicate")
def duplicate_custom(
    stamp_id: str,
    body: DuplicateRequest | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Copy one of your custom stamps, or one your organization shares, into your own library."""
    body = body or DuplicateRequest()
    owner = principal.subject
    ensure_stamp_schema(db)
    src, shared = _usable_custom(db, principal, stamp_id)
    count = db.scalar(select(func.count()).select_from(CustomStamp).where(CustomStamp.owner == owner)) or 0
    if count >= stamp_settings.max_custom_stamps:
        raise HTTPException(status_code=422, detail="Too many custom stamps; delete some first")
    png = custom_png(src)
    cat = _ensure_category(db, owner, body.category)
    sid = str(uuid.uuid4())
    filename = f"{sid}.png"
    (owner_dir(owner) / filename).write_bytes(png)
    name = re.sub(r"\s+", " ", (body.name or (src.name if shared else f"{src.name} (copy)")).strip())[:100]
    row = CustomStamp(
        id=sid,
        owner=owner,
        category_id=cat.id,
        name=name,
        filename=filename,
        source_kind=src.source_kind,
        source_name=src.source_name,
        width_px=src.width_px,
        height_px=src.height_px,
        keep_aspect=src.keep_aspect,
        image_png=png,
        dynamic_template=src.dynamic_template,
        text_rect=src.text_rect,
        font=src.font,
        size=src.size,
        colour=src.colour,
    )
    db.add(row)
    db.flush()
    return {"stamp": _custom_dict(row, cat.name)}


@router.delete("/custom/{stamp_id}")
def delete_custom(stamp_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row = _get_custom(db, principal.subject, stamp_id)
    _delete_custom_files(row)
    db.delete(row)
    db.flush()
    return {"deleted": _custom_id(row)}


# ---- preview ----------------------------------------------------------------------------------


def _png_resize(png: bytes, width: int) -> bytes:
    from PIL import Image

    img = Image.open(io.BytesIO(png))
    if img.width != width:
        h = max(1, round(img.height * width / img.width))
        img = img.resize((width, h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@router.get("/preview/{stamp_id}")
def preview(
    stamp_id: str,
    name: str | None = Query(default=None, max_length=200),
    w: int = Query(default=240, ge=16, le=2000),
    format: Literal["png", "svg"] = "png",  # noqa: A002 - public query parameter name
    timezone_: str | None = Query(default=None, alias="timezone", max_length=64),
    raw: bool = Query(default=False, description="Custom dynamic stamps: the image without its text"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Render a stamp to PNG (``w`` pixels wide) or SVG. Dynamic stamps use ``name`` or the identity."""
    if stamp_id.startswith(CUSTOM_PREFIX):
        ensure_stamp_schema(db)
        row, _shared = _usable_custom(db, principal, stamp_id)
        png = custom_png(row)
        if format == "svg":
            raise HTTPException(status_code=422, detail="Custom stamps are images; request format=png")
        if row.dynamic_template and not raw:
            ident = _identity(db, principal)
            art = render_dynamic_custom(row, png, _expand_for(row, ident, name=name, tz=timezone_))
            try:
                page = art[0]
                zoom = w / page.rect.width
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True)
                return Response(pix.tobytes("png"), media_type="image/png", headers={"Cache-Control": "no-cache"})
            finally:
                art.close()
        return Response(_png_resize(png, w), media_type="image/png", headers={"Cache-Control": "private, max-age=60"})
    stamp = BUILTINS.get(stamp_id)
    if stamp is None:
        raise HTTPException(status_code=404, detail=f"Unknown stamp {stamp_id}")
    ident = _identity(db, principal)
    sub = expand_template(
        stamp.sub_text,
        name=name or ident["name"] or "Your Name",
        title=ident["title"],
        organization=ident["organization"],
        email=ident["email"],
        tz=timezone_,
    )
    art = render_builtin_art(stamp, sub)
    try:
        page = art[0]
        if format == "svg":
            return Response(
                page.get_svg_image(text_as_path=True), media_type="image/svg+xml", headers={"Cache-Control": "no-cache"}
            )
        zoom = w / page.rect.width
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True)
        cache = "no-cache" if stamp.dynamic else "public, max-age=3600"
        return Response(pix.tobytes("png"), media_type="image/png", headers={"Cache-Control": cache})
    finally:
        art.close()


# ---- apply ------------------------------------------------------------------------------------

POSITIONS = (
    "top-left",
    "top-center",
    "top-right",
    "middle-left",
    "center",
    "middle-right",
    "bottom-left",
    "bottom-center",
    "bottom-right",
    "custom",
)


class CustomPosition(BaseModel):
    x: float
    y: float


class StampPlacement(BaseModel):
    """One stamp to place. Coordinates are PDF points in the page as displayed, origin top-left."""

    stamp_id: str | None = Field(default=None, max_length=210)  # built-in id, custom-<uuid> or custom name
    pages: str = "1"
    position: str | CustomPosition = "top-right"
    x: float | None = None  # custom position: left edge of the stamp's bounding box
    y: float | None = None  # custom position: top edge
    margin_pt: float = Field(default=36.0, ge=0, le=1000)
    width_pt: float | None = Field(default=None, gt=4, le=5000)
    height_pt: float | None = Field(default=None, gt=4, le=5000)
    rotation_deg: float | None = Field(default=None, ge=-360, le=360)  # counter-clockwise
    opacity: float = Field(default=1.0, ge=0.05, le=1.0)
    name: str | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=200)
    organization: str | None = Field(default=None, max_length=200)
    date_format: str = Field(default="%b %d, %Y", max_length=64)
    time_format: str = Field(default="%I:%M %p", max_length=64)
    timezone: str | None = Field(default=None, max_length=64)
    sub_text: str | None = Field(default=None, max_length=300)  # override the dynamic template
    as_annotation: bool = True
    render: Literal["auto", "vector", "image"] = "auto"
    author: str | None = Field(default=None, max_length=200)
    subject: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=2000)  # comment text shown in the popup
    locked: bool = False

    @field_validator("position")
    @classmethod
    def _check_position(cls, v):
        if isinstance(v, str) and v not in POSITIONS:
            raise ValueError(f"position must be one of {', '.join(POSITIONS)} or {{x, y}}")
        return v


PLACEMENT_FIELDS = set(StampPlacement.model_fields)


class ApplyRequest(StampPlacement):
    file_id: str
    password: str | None = None
    custom_stamp_id: str | None = Field(default=None, max_length=210)  # generic form: id or name, overrides stamp_id
    stamps: list[StampPlacement] | None = Field(default=None, max_length=200)
    remember_identity: bool = False


@dataclass
class _Art:
    """Resolved artwork for one placement."""

    label: str
    pdf_name: str
    vector: pymupdf.Document | None  # built-in vector art
    png: bytes | None  # raster art (custom stamps)
    nat_w: float
    nat_h: float
    rotation: float
    keep_aspect: bool
    contents: str

    def close(self) -> None:
        if self.vector is not None:
            self.vector.close()


@dataclass
class _Job:
    idx: int  # placement number (1-based)
    pno: int
    art: _Art
    pl: StampPlacement
    w: float
    h: float
    theta: float  # rotation in unrotated page space (stamp rotation + page /Rotate)
    rect_u: pymupdf.Rect  # unrotated page space (PyMuPDF coordinates)
    rect_d: pymupdf.Rect  # displayed page space
    raster: bool
    form_xref: int = 0


def _resolve_art(pl: StampPlacement, db: Session, principal: Principal, ident: dict[str, Any]) -> _Art:
    sid = (pl.stamp_id or "").strip()
    if not sid:
        raise HTTPException(status_code=422, detail="stamp_id is required")
    row = None
    ensure_stamp_schema(db)
    if sid.startswith(CUSTOM_PREFIX):
        row, _shared = _usable_custom(db, principal, sid)
    elif sid not in BUILTINS:
        row = _custom_by_name(db, principal.subject, sid)
    if row is not None:
        png = custom_png(row)
        nat_w = CUSTOM_NAT_W
        nat_h = nat_w * row.height_px / max(1, row.width_px)
        if row.dynamic_template:
            # Expanded now, at placement: who is stamping and when.
            lines = _expand_for(
                row,
                ident,
                name=pl.name,
                title=pl.title,
                organization=pl.organization,
                date_format=pl.date_format,
                time_format=pl.time_format,
                tz=pl.timezone,
            )
            bake = pl.opacity if (not pl.as_annotation and pl.render == "vector") else 1.0
            art = render_dynamic_custom(row, png, lines, bake)
            contents = " - ".join([row.name, *lines]) if lines else row.name
            return _Art(row.name, "Custom", art, None, nat_w, nat_h, 0.0, row.keep_aspect, contents)
        return _Art(row.name, "Custom", None, png, nat_w, nat_h, 0.0, row.keep_aspect, row.name)
    stamp = BUILTINS.get(sid)
    if stamp is None:
        raise HTTPException(status_code=404, detail=f"Unknown stamp {sid}")
    template = pl.sub_text if pl.sub_text is not None else stamp.sub_text
    sub = expand_template(
        template,
        name=(pl.name or ident["name"] or "Unknown").strip(),
        title=(pl.title if pl.title is not None else ident["title"]) or "",
        organization=(pl.organization if pl.organization is not None else ident["organization"]) or "",
        email=ident.get("email") or "",
        date_format=pl.date_format,
        time_format=pl.time_format,
        tz=pl.timezone,
    )
    # Vector burns carry their opacity in the drawing; annotations use /CA, rasters the alpha channel.
    bake = pl.opacity if (not pl.as_annotation and pl.render == "vector") else 1.0
    art = render_builtin_art(stamp, sub, bake)
    r = art[0].rect
    contents = " - ".join([stamp.label, *sub]) if sub else stamp.label
    return _Art(stamp.label, stamp.pdf_name, art, None, r.width, r.height, stamp.rotation, True, contents)


def _place_rect(page: pymupdf.Page, pl: StampPlacement, bw: float, bh: float) -> pymupdf.Rect:
    """Bounding box (displayed space) for a ``bw`` x ``bh`` stamp at the requested position."""
    pr = page.rect
    m = pl.margin_pt
    pos = pl.position
    if isinstance(pos, CustomPosition) or pos == "custom":
        x = pos.x if isinstance(pos, CustomPosition) else pl.x
        y = pos.y if isinstance(pos, CustomPosition) else pl.y
        if x is None or y is None:
            raise HTTPException(status_code=422, detail="Custom position needs x and y")
        return pymupdf.Rect(pr.x0 + x, pr.y0 + y, pr.x0 + x + bw, pr.y0 + y + bh)
    vert, _, horiz = pos.partition("-") if pos != "center" else ("middle", "", "center")
    if pos in ("middle-left", "middle-right"):
        vert, horiz = "middle", pos.split("-")[1]
    x = {"left": pr.x0 + m, "center": pr.x0 + (pr.width - bw) / 2, "right": pr.x1 - m - bw}[horiz]
    y = {"top": pr.y0 + m, "middle": pr.y0 + (pr.height - bh) / 2, "bottom": pr.y1 - m - bh}[vert]
    return pymupdf.Rect(x, y, x + bw, y + bh)


def _raster_png(art: _Art, w: float, h: float, theta: float, opacity: float) -> bytes:
    """Rasterise the art at ~300 dpi for a ``w`` x ``h`` pt placement, rotated by ``theta`` (CCW)."""
    from PIL import Image

    scale = 300 / 72
    tw, th = max(1, round(w * scale)), max(1, round(h * scale))
    if max(tw, th) > 3000:
        k = 3000 / max(tw, th)
        tw, th = max(1, round(tw * k)), max(1, round(th * k))
    if art.vector is not None:
        page = art.vector[0]
        pix = page.get_pixmap(matrix=pymupdf.Matrix(tw / page.rect.width, th / page.rect.height), alpha=True)
        img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGBA")
    else:
        img = Image.open(io.BytesIO(art.png or b"")).convert("RGBA")
    if img.size != (tw, th):
        img = img.resize((tw, th), Image.Resampling.LANCZOS)
    if opacity < 1:
        alpha = img.getchannel("A").point(lambda v: round(v * opacity))
        img.putalpha(alpha)
    if theta % 360:
        img = img.rotate(theta, resample=Image.Resampling.BICUBIC, expand=True)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _draw(page: pymupdf.Page, rect: pymupdf.Rect, job: _Job, opacity: float) -> None:
    """Draw the job's art filling ``rect`` (unrotated page space) on ``page``."""
    if job.raster:
        page.insert_image(rect, stream=_raster_png(job.art, job.w, job.h, job.theta, opacity), keep_proportion=False)
    else:
        # Vector art already carries its opacity (baked in by ``_resolve_art`` for vector burns).
        assert job.art.vector is not None
        page.show_pdf_page(rect, job.art.vector, 0, rotate=job.theta % 360, keep_proportion=True, overlay=True)


def _form_from_scratch(doc: pymupdf.Document, job: _Job) -> int:
    """Build the Form XObject used as the annotation's ``/AP /N``; returns its xref.

    The art is drawn on a scratch page (left for later deletion) whose content + resources become
    an inner form. Opacity is part of the appearance itself: the outer form sets an ExtGState with
    ``/CA`` and ``/ca`` and then paints the inner form, so every renderer (MuPDF ignores the
    annotation-level ``/CA`` for an existing appearance) and flattening show the same result."""
    w, h = job.rect_u.width, job.rect_u.height
    bbox = f"/BBox[0 0 {w:.4f} {h:.4f}]"
    scratch = doc.new_page(width=w, height=h)
    _draw(scratch, scratch.rect, job, 1.0)
    content = scratch.read_contents()
    kind, res = doc.xref_get_key(scratch.xref, "Resources")
    if kind == "null":
        res = "<<>>"
    inner = doc.get_new_xref()
    doc.update_object(inner, f"<</Type/XObject/Subtype/Form/FormType 1{bbox}/Resources {res}>>")
    doc.update_stream(inner, content)
    opacity = job.pl.opacity
    if opacity >= 1:
        return inner
    gs = doc.get_new_xref()
    doc.update_object(gs, f"<</Type/ExtGState/CA {opacity:.4f}/ca {opacity:.4f}>>")
    outer = doc.get_new_xref()
    doc.update_object(
        outer,
        f"<</Type/XObject/Subtype/Form/FormType 1{bbox}"
        f"/Resources<</ExtGState<</FolioGS {gs} 0 R>>/XObject<</FolioArt {inner} 0 R>>>>>>",
    )
    doc.update_stream(outer, b"q /FolioGS gs /FolioArt Do Q")
    return outer


def _encode_name(name: str) -> str:
    """A PDF name object: ``#`` and anything outside a safe ASCII set become ``#xx`` escapes."""
    out = []
    for ch in name:
        if re.fullmatch(r"[A-Za-z0-9_.\-]", ch):
            out.append(ch)
        elif ord(ch) < 128:
            out.append(f"#{ord(ch):02X}")
    return "/" + ("".join(out) or "Custom")


def _decode_name(raw: str) -> str:
    """Name value as returned by MuPDF (already unescaped) -> display string without the slash."""
    raw = raw[1:] if raw.startswith("/") else ""
    return raw.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _pdf_string(s: str) -> str:
    """A PDF text string literal (UTF-16BE hex when not plain ASCII)."""
    if all(32 <= ord(c) < 127 for c in s):
        return "(" + s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"
    return "<FEFF" + s.encode("utf-16-be").hex().upper() + ">"


def _encryption_kwargs(doc: pymupdf.Document, password: str | None) -> tuple[dict[str, Any], str | None]:
    """``save`` options that keep an encrypted input encrypted (AES-256 with the password used to open
    it, same permission bits), plus a warning describing what changed, if anything."""
    if not (doc.metadata or {}).get("encryption"):
        return {}, None
    if password:
        kwargs = {
            "encryption": pymupdf.PDF_ENCRYPT_AES_256,
            "user_pw": password,
            "owner_pw": password,
            "permissions": doc.permissions,
        }
        return kwargs, "The output is encrypted with AES-256 using the password you supplied to open the PDF"
    return {}, "The input's owner-password restrictions were removed; re-apply them with Protect PDF if needed"


def _map_output_xrefs(path: Path, password: str | None, placed: list[dict[str, Any]]) -> None:
    """Fill ``xref`` for every annotation placement from the *saved* file.

    ``save(garbage=3)`` renumbers objects, so in-memory annotation xrefs are meaningless in the
    output; each stamp carries a unique ``/NM`` that we look up after saving."""
    wanted = {p["nm"]: p for p in placed if p.get("nm")}
    if not wanted:
        return
    doc = pymupdf.open(path)
    try:
        if doc.needs_pass:
            doc.authenticate(password or "")
        for page in doc:
            for a in page.annots(types=[pymupdf.PDF_ANNOT_STAMP]):
                entry = wanted.get(a.info.get("id") or "")
                if entry is not None:
                    entry["xref"] = a.xref
    finally:
        doc.close()


@router.post("/apply", response_model=ToolResult)
def apply(req: ApplyRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Apply one or many stamps, as Stamp annotations (comments) or burned into the page content."""
    base = req.model_dump(include=PLACEMENT_FIELDS, exclude_unset=True)
    if req.custom_stamp_id and req.custom_stamp_id.strip():
        base["stamp_id"] = req.custom_stamp_id.strip()
    if req.stamps:
        placements = [StampPlacement(**{**base, **p.model_dump(exclude_unset=True)}) for p in req.stamps]
    else:
        placements = [StampPlacement(**base)]
    if req.remember_identity and (req.name or req.title or req.organization):
        current = _identity(db, principal)
        _save_identity(
            db,
            principal.subject,
            IdentityIn(
                name=req.name if req.name is not None else current["name"],
                title=req.title if req.title is not None else current["title"],
                organization=req.organization if req.organization is not None else current["organization"],
                email=current["email"],
            ),
        )
    ident = _identity(db, principal)

    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    arts: list[_Art] = []
    warnings: list[str] = []
    try:
        jobs: list[_Job] = []
        for idx, pl in enumerate(placements, start=1):
            art = _resolve_art(pl, db, principal, ident)
            arts.append(art)
            try:
                pnos = parse_page_spec(pl.pages or "1", doc.page_count)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=f"Stamp #{idx}: invalid pages: {e}") from e
            w = pl.width_pt or art.nat_w
            h = w * art.nat_h / art.nat_w
            if pl.height_pt:
                if art.keep_aspect:  # fit inside width x height, keeping the aspect ratio
                    k = min(w / art.nat_w, pl.height_pt / art.nat_h)
                    w, h = art.nat_w * k, art.nat_h * k
                else:
                    h = pl.height_pt
            stamp_rot = pl.rotation_deg if pl.rotation_deg is not None else art.rotation
            raster = art.vector is None or pl.render == "image" or (pl.render == "auto" and not pl.as_annotation)
            for pno in pnos:
                page = doc[pno]
                bw, bh = _bbox_size(w, h, stamp_rot)
                rect_d = _place_rect(page, pl, bw, bh)
                if not rect_d.intersects(page.rect):
                    warnings.append(f"Stamp #{idx} on page {pno + 1} is outside the visible page")
                rect_u = to_page_space(page, rect_d)
                jobs.append(_Job(idx, pno, art, pl, w, h, (stamp_rot + page.rotation) % 360, rect_u, rect_d, raster))

        # Appearance streams first: scratch pages are appended and removed in one go, because
        # deleting pages invalidates PyMuPDF page objects.
        n_pages = doc.page_count
        cache: dict[tuple, int] = {}
        for job in jobs:
            if not job.pl.as_annotation:
                continue
            key = (
                id(job.art),
                round(job.rect_u.width, 2),
                round(job.rect_u.height, 2),
                round(job.theta, 3),
                job.raster,
                round(job.pl.opacity, 4),
            )
            if key not in cache:
                cache[key] = _form_from_scratch(doc, job)
            job.form_xref = cache[key]
        if doc.page_count > n_pages:
            doc.delete_pages(n_pages, doc.page_count - 1)

        placed: list[dict[str, Any]] = []
        now = _dt.datetime.now(_dt.UTC).strftime("D:%Y%m%d%H%M%SZ")
        for job in jobs:
            page = doc[job.pno]
            pl = job.pl
            entry: dict[str, Any] = {
                "stamp": job.idx,
                "stamp_id": pl.stamp_id,
                "label": job.art.label,
                "page": job.pno + 1,
                "rect": [round(v, 2) for v in job.rect_d],
            }
            if pl.as_annotation:
                annot = page.add_stamp_annot(job.rect_u, stamp=0)
                author = pl.author if pl.author is not None else (ident["name"] or "")
                annot.set_info(
                    title=author,
                    subject=pl.subject if pl.subject is not None else job.art.label,
                    content=pl.note if pl.note is not None else job.art.contents,
                )
                annot.update()
                x = annot.xref
                pdf_rect = job.rect_u * ~page.transformation_matrix
                doc.xref_set_key(
                    x, "Rect", f"[{pdf_rect.x0:.4f} {pdf_rect.y0:.4f} {pdf_rect.x1:.4f} {pdf_rect.y1:.4f}]"
                )
                doc.xref_set_key(x, "AP", f"<</N {job.form_xref} 0 R>>")
                doc.xref_set_key(x, "Name", _encode_name(job.art.pdf_name or "Custom"))
                doc.xref_set_key(x, "F", str(4 | (128 if pl.locked else 0)))  # Print (+ Locked)
                # Opacity lives in the appearance stream (see _form_from_scratch); an extra /CA
                # would be applied on top of it by Acrobat, pdf.js and our flatten.
                doc.xref_set_key(x, "CA", "null")
                doc.xref_set_key(x, "C", "null")
                nm = f"folio-stamp-{uuid.uuid4()}"
                doc.xref_set_key(x, "NM", _pdf_string(nm))
                doc.xref_set_key(x, "CreationDate", _pdf_string(now))
                doc.xref_set_key(x, "M", _pdf_string(now))
                entry.update(mode="annotation", nm=nm, opacity=pl.opacity)
            else:
                _draw(page, job.rect_u, job, pl.opacity)
                entry.update(mode="burned")
            placed.append(entry)
        save_kwargs, enc_warning = _encryption_kwargs(doc, req.password)
        if enc_warning:
            warnings.append(enc_warning)
        out = save_doc(doc, with_suffix(sf.name, "-stamped"), **save_kwargs)
    finally:
        for a in arts:
            a.close()
        doc.close()
    _map_output_xrefs(out.fs_path, req.password, placed)
    data = {
        "applied": len(placed),
        "annotations": sum(1 for p in placed if p["mode"] == "annotation"),
        "burned": sum(1 for p in placed if p["mode"] == "burned"),
        "placements": placed,
    }
    return ToolResult(outputs=[file_out(out)], data=data, warnings=warnings)


# ---- stamp annotations: list + flatten -----------------------------------------------------------


class AnnotationsRequest(BaseModel):
    file_id: str
    password: str | None = None


@router.get("/annotations")
def list_stamp_annotations(file_id: str):
    """Stamp annotations in an unencrypted PDF; password-protected files use the POST form, so the
    password never ends up in a URL (access logs, browser history)."""
    return _list_stamps(file_id, None)


@router.post("/annotations")
def list_stamp_annotations_post(req: AnnotationsRequest):
    """Stamp annotations in a PDF (xref, /NM, page, rect, author, subject) - the input for flatten."""
    return _list_stamps(req.file_id, req.password)


def _list_stamps(file_id: str, password: str | None) -> dict[str, Any]:
    doc = open_pdf(file_id, password)
    try:
        items = []
        for page in doc:
            for a in page.annots(types=[pymupdf.PDF_ANNOT_STAMP]):
                ap_kind, _ = doc.xref_get_key(a.xref, "AP/N")
                items.append(
                    {
                        "xref": a.xref,
                        "nm": a.info.get("id", ""),
                        "page": page.number + 1,
                        "rect": [round(v, 2) for v in a.rect],
                        "name": _decode_name(doc.xref_get_key(a.xref, "Name")[1]),
                        "author": a.info.get("title", ""),
                        "subject": a.info.get("subject", ""),
                        "contents": a.info.get("content", ""),
                        "has_appearance": ap_kind == "xref",
                    }
                )
    finally:
        doc.close()
    return {"count": len(items), "stamps": items}


class FlattenRequest(BaseModel):
    file_id: str
    password: str | None = None
    xrefs: list[int] | str | None = None  # limit to these annotation object numbers ("12, 15" accepted)
    names: list[str] | None = Field(default=None, max_length=5000)  # or to these /NM ids (from apply)
    pages: str | None = None

    def xref_set(self) -> set[int] | None:
        if self.xrefs is None or self.xrefs == "" or self.xrefs == []:
            return None
        if isinstance(self.xrefs, str):
            try:
                return {int(p) for p in re.split(r"[\s,;]+", self.xrefs.strip()) if p}
            except ValueError as e:
                raise HTTPException(status_code=422, detail="xrefs must be numbers, e.g. 12, 15") from e
        return set(self.xrefs)


@router.post("/flatten", response_model=ToolResult)
def flatten(req: FlattenRequest):
    """Draw Stamp annotations' appearances into the page content and remove the annotations."""
    import pikepdf

    sf = require_pdf(req.file_id)
    wanted = req.xref_set()
    wanted_nm = {n for n in (req.names or []) if n} or None
    try:
        pdf = pikepdf.open(sf.fs_path, password=req.password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except pikepdf.PdfError as e:
        raise HTTPException(status_code=400, detail=f"Could not read {sf.name}: {e}") from e
    warnings: list[str] = []
    flattened = 0
    hidden = 0
    pages_changed: list[int] = []
    try:
        try:
            selected = set(parse_page_spec(req.pages or "all", len(pdf.pages)))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=f"Invalid pages: {e}") from e
        found: set[int] = set()
        found_nm: set[str] = set()
        for pno, page in enumerate(pdf.pages):
            annots = page.obj.get("/Annots")
            if pno not in selected or not isinstance(annots, pikepdf.Array) or len(annots) == 0:
                continue
            rotate = int(page.obj.get("/Rotate", 0) or 0) % 360
            drop: set[tuple[int, int]] = set()
            content = b""
            for a in annots:
                if not isinstance(a, pikepdf.Dictionary) or a.get("/Subtype") != pikepdf.Name.Stamp:
                    continue
                num = a.objgen[0]
                nm = str(a.get("/NM", ""))
                if wanted is not None or wanted_nm is not None:
                    if not ((wanted and num in wanted) or (wanted_nm and nm in wanted_nm)):
                        continue
                found.add(num)
                if nm:
                    found_nm.add(nm)
                flags = int(a.get("/F", 0) or 0)
                popup = a.get("/Popup")
                if flags & (2 | 32):  # Hidden / NoView: nothing visible to keep
                    drop.add(a.objgen)
                    if isinstance(popup, pikepdf.Dictionary):
                        drop.add(popup.objgen)
                    hidden += 1
                    continue
                ann = pikepdf.Annotation(a)
                ap = ann.get_appearance_stream(pikepdf.Name.N)
                if ap is None:
                    warnings.append(f"Stamp {num} on page {pno + 1} has no appearance stream and was left as is")
                    continue
                name = page.add_resource(ap, pikepdf.Name.XObject, prefix="FolioStamp")
                piece = ann.get_page_content_for_appearance(name, rotate, 0, 0)
                if not piece.strip():
                    warnings.append(f"Stamp {num} on page {pno + 1} has an empty placement and was left as is")
                    continue
                ca = a.get("/CA")
                if ca is not None and float(ca) < 1:
                    gs = pikepdf.Dictionary(Type=pikepdf.Name.ExtGState, CA=float(ca), ca=float(ca))
                    gs_name = page.add_resource(pdf.make_indirect(gs), pikepdf.Name.ExtGState, prefix="FolioGS")
                    piece = b"q " + gs_name.unparse() + b" gs\n" + piece + b"\nQ\n"
                content += piece + b"\n"
                drop.add(a.objgen)
                if isinstance(popup, pikepdf.Dictionary):
                    drop.add(popup.objgen)
                flattened += 1
            if not drop:
                continue
            if content:
                page.contents_add(b"q\n", prepend=True)
                page.contents_add(b"Q\n" + content, prepend=False)
            keep = [a for a in annots if not (isinstance(a, pikepdf.Dictionary) and a.objgen in drop)]
            # Popups whose parent stamp was flattened are dropped as well.
            keep = [
                a
                for a in keep
                if not (
                    isinstance(a, pikepdf.Dictionary)
                    and isinstance(a.get("/Parent"), pikepdf.Dictionary)
                    and a.get("/Parent").objgen in drop
                )
            ]
            if keep:
                page.obj.Annots = pikepdf.Array(keep)
            else:
                del page.obj["/Annots"]
            pages_changed.append(pno + 1)
        if wanted is not None:
            missing = sorted(wanted - found)
            if missing:
                warnings.append("No Stamp annotation with xref " + ", ".join(map(str, missing)))
        if wanted_nm is not None and wanted_nm - found_nm:
            warnings.append(f"{len(wanted_nm - found_nm)} requested stamp name(s) were not found")
        if not flattened and not hidden:
            raise HTTPException(status_code=422, detail="No Stamp annotations to flatten")
        out_id, out_path = store.output_path(with_suffix(sf.name, "-flattened"))
        encryption: pikepdf.Encryption | bool = False
        if pdf.is_encrypted:
            if req.password:
                encryption = pikepdf.Encryption(owner=req.password, user=req.password, R=6, allow=pdf.allow)
                warnings.append("The output is encrypted with AES-256 using the password you supplied")
            else:
                warnings.append("The input's owner-password restrictions were removed")
        pdf.save(out_path, encryption=encryption)
    finally:
        pdf.close()
    out = store.register_output(out_id, out_path, "application/pdf")
    data = {"flattened": flattened, "hidden_removed": hidden, "pages": pages_changed}
    return ToolResult(outputs=[file_out(out)], data=data, warnings=warnings)
