"""Create PDFs from nothing (or almost nothing): blank pages, the clipboard, templates, DOCX mail-merge,
PostScript/EPS/XPS and whole-website captures.

PDF mechanics:

* **Blank PDF** - the ruling/background (grid, lines, dots, colour) is drawn once on a scratch page
  and placed on every page with ``show_pdf_page``, so all pages share one Form XObject and a
  1000-page notebook stays small. Page numbers are real text drawn per page.
* **Clipboard** - plain text and Markdown are laid out with PyMuPDF's ``Story`` (MuPDF's HTML
  engine) which paginates, wraps, falls back to Noto fonts for non-Latin scripts and keeps links.
  Pasted HTML goes through WeasyPrint when its native libraries exist (with an SSRF-guarded URL
  fetcher) and through ``Story`` otherwise. Images keep their original PNG/JPEG bytes (no
  re-encoding). ``/clipboard/insert`` splices the new pages into an existing PDF with
  ``insert_pdf`` so the original pages, bookmarks and links are untouched.
* **Templates** - PDF templates are copied and filled through PyMuPDF widgets (the AcroForm
  ``/V`` values plus regenerated appearance streams); built-in starters are drawn on the fly.
* **Generate document** - DOCX templates are rendered with docxtpl (Jinja2 inside Word XML, run in
  a sandboxed environment), then converted with LibreOffice when it is installed.
* **PostScript / EPS** - Ghostscript's ``pdfwrite`` device (what ``ps2pdf`` runs). **XPS / OXPS** -
  MuPDF's own XPS interpreter (the engine behind ``mutool convert``), GhostXPS as a fallback.
* **Web capture** - a breadth-first crawler (httpx, robots.txt, same-site scope, size and time
  caps, every hop vetted against private addresses) renders each page with WeasyPrint (or ``Story``
  as a fallback), merges them with one bookmark per page (nested under it: the page's headings),
  and rewrites ``/URI`` links that point at captured pages into ``/GoTo`` links.
"""

from __future__ import annotations

import base64
import binascii
import csv
import fnmatch
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
import pymupdf
from fastapi import APIRouter, Depends, HTTPException
from PIL import Image
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from .. import pdfutil
from ..auth import Principal, get_principal
from ..config import settings
from ..db import get_db, iso
from ..jobs import ProgressFn, jobs
from ..models.create import TEMPLATE_ADDED_COLUMNS, DocumentTemplate
from ..pdfutil import file_out, open_pdf, save_doc, with_suffix
from ..schemas import JobOut, ToolResult
from ..storage import StoredFile, sanitize_filename, store
from .edit import hex_to_rgb
from .forms import fill_values, widget_info

router = APIRouter(prefix="/api/create", tags=["create"])
log = logging.getLogger("folio.create")


class CreateSettings(BaseSettings):
    """``FOLIO_*`` settings of the create module."""

    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    # Where saved templates live (default ``<data_dir>/templates``).
    templates_dir: Path | None = None
    max_template_bytes: int = 25 * 1024 * 1024
    max_templates: int = 200
    # Ghostscript / GhostXPS binaries (empty = search PATH).
    gs_bin: str = ""
    gxps_bin: str = ""
    # Web capture: allow loopback/private hosts (tests, intranet deployments). Off by default.
    web_capture_allow_local: bool = False
    web_capture_page_bytes: int = 5 * 1024 * 1024
    web_capture_asset_bytes: int = 10 * 1024 * 1024
    web_capture_total_bytes: int = 150 * 1024 * 1024
    web_capture_timeout: float = 15.0
    web_capture_budget_seconds: float = 600.0


create_settings = CreateSettings()

# ---- plan gating ------------------------------------------------------------------------------

TOOL_TIERS: dict[str, str] = {
    "blank-pdf": "free",
    "clipboard-to-pdf": "free",
    "pdf-templates": "plus",
    "pdf-template-library": "plus",
    "generate-document": "pro",
    "postscript-to-pdf": "plus",
    "xps-to-pdf": "plus",
    "web-capture": "pro",
    "batch-data-preview": "plus",
}
TOOL_LABELS: dict[str, str] = {
    "blank-pdf": "Blank PDF",
    "clipboard-to-pdf": "Clipboard to PDF",
    "pdf-templates": "Create from template",
    "pdf-template-library": "Template library",
    "generate-document": "Generate documents from Word templates",
    "postscript-to-pdf": "PostScript / EPS to PDF",
    "xps-to-pdf": "XPS to PDF",
    "web-capture": "Web capture",
    "batch-data-preview": "Previewing CSV / Excel batch data",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/create/blank"): "blank-pdf",
    ("POST", "/api/create/clipboard"): "clipboard-to-pdf",
    ("POST", "/api/create/clipboard/insert"): "clipboard-to-pdf",
    ("POST", "/api/create/templates"): "pdf-template-library",
    ("DELETE", "/api/create/templates/{template_id}"): "pdf-template-library",
    ("POST", "/api/create/from-template"): "pdf-templates",
    ("POST", "/api/create/generate"): "generate-document",
    ("POST", "/api/create/postscript"): "postscript-to-pdf",
    ("POST", "/api/create/xps"): "xps-to-pdf",
    ("POST", "/api/create/web-capture"): "web-capture",
    ("POST", "/api/create/batch-preview"): "batch-data-preview",
}
NON_TASK_TOOLS: set[str] = {"pdf-template-library", "batch-data-preview"}
FEATURES: dict[str, list[str]] = {
    "plus": ["Document templates, plus PostScript, EPS and XPS to PDF"],
    "pro": [
        "Generate documents from Word templates and data, and capture whole websites to PDF",
        "Batch-fill PDF forms and Word templates from CSV or Excel, as a ZIP or one merged PDF",
    ],
}

# ---- paper ------------------------------------------------------------------------------------

MM = 72.0 / 25.4
MAX_PT = 14400.0  # PDF implementation limit (200 in)
PAPER_MM: dict[str, tuple[float, float]] = {
    "a4": (210.0, 297.0),
    "letter": (215.9, 279.4),
    "legal": (215.9, 355.6),
    "a3": (297.0, 420.0),
    "a5": (148.0, 210.0),
    "tabloid": (279.4, 431.8),
}
PAPER_LABEL = {"a4": "A4", "letter": "Letter", "legal": "Legal", "a3": "A3", "a5": "A5", "tabloid": "Tabloid"}
GS_PAPER = {"a4": "a4", "letter": "letter", "legal": "legal", "a3": "a3", "a5": "a5", "tabloid": "11x17"}

PaperName = Literal["A4", "Letter", "Legal", "A3", "A5", "Tabloid"]
Orientation = Literal["portrait", "landscape"]


def paper_pt(name: str, orientation: str = "portrait") -> tuple[float, float]:
    """(width, height) in points of a named paper size, rotated for ``landscape``."""
    key = (name or "a4").strip().lower()
    if key not in PAPER_MM:
        raise HTTPException(
            status_code=422, detail=f"Unknown paper size '{name}'. Use one of: {', '.join(PAPER_LABEL.values())}"
        )
    w, h = (v * MM for v in PAPER_MM[key])
    if orientation == "landscape":
        w, h = h, w
    return w, h


def _rgb(value: str | None, what: str) -> tuple[float, float, float] | None:
    try:
        return hex_to_rgb(value)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"Bad {what}: {value!r} (use #rrggbb)") from e


def _parse_json(value: Any, what: str) -> Any:
    """Accept JSON either as a real object or as a string (the generic tool form sends text)."""
    if isinstance(value, str):
        if not value.strip():
            return None
        try:
            return json.loads(value)
        except json.JSONDecodeError as e:
            raise HTTPException(status_code=422, detail=f"{what} is not valid JSON: {e.msg} (line {e.lineno})") from e
    return value


def _clean_title(title: str | None, default: str) -> str:
    t = re.sub(r"\s+", " ", (title or "").strip())[:200]
    return t or default


def _save_bytes(name: str, data: bytes, content_type: str | None = None) -> StoredFile:
    file_id, path = store.output_path(name)
    path.write_bytes(data)
    return store.register_output(file_id, path, content_type)


def _zip(name: str, files: list[StoredFile]) -> StoredFile:
    file_id, path = store.output_path(name)
    seen: set[str] = set()
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for sf in files:
            arc = sf.name
            n = 2
            while arc in seen:
                arc = f"{Path(sf.name).stem}-{n}{Path(sf.name).suffix}"
                n += 1
            seen.add(arc)
            zf.write(sf.fs_path, arcname=arc)
    return store.register_output(file_id, path, "application/zip")


def _set_metadata(doc: pymupdf.Document, title: str | None, subject: str = "", keywords: str = "") -> None:
    now = pymupdf.get_pdf_now()
    doc.set_metadata(
        {
            "title": title or "",
            "subject": subject,
            "keywords": keywords,
            "creator": "AM PDF Editor",
            "producer": f"AM PDF Editor (PyMuPDF {pymupdf.VersionBind})",
            "creationDate": now,
            "modDate": now,
        }
    )


def _open_pdf(file_id: str, password: str | None) -> pymupdf.Document:
    """``pdfutil.open_pdf`` that answers 422 (not 500) when the file is damaged beyond MuPDF's repair."""
    try:
        return open_pdf(file_id, password)
    except HTTPException:
        raise
    except (pymupdf.FileDataError, RuntimeError, ValueError) as e:
        name = store.get(file_id).name
        raise HTTPException(status_code=422, detail=f"{name} is damaged and cannot be opened as a PDF") from e


# =============================================================================================
# Blank PDF
# =============================================================================================


class BlankRequest(BaseModel):
    size: Literal["A4", "Letter", "Legal", "A3", "A5", "Tabloid", "custom"] = "A4"
    width_mm: float | None = Field(default=None, ge=10, le=5080)
    height_mm: float | None = Field(default=None, ge=10, le=5080)
    orientation: Orientation = "portrait"  # named sizes only; a custom size is used exactly as given
    pages: int = Field(default=1, ge=1, le=2000)
    margins_mm: float = Field(default=10, ge=0, le=200)
    background: Literal["white", "grid", "lined", "dotted", "color"] = "white"
    background_color: str | None = "#FFF8E1"
    line_color: str | None = "#B9C6D3"
    spacing_mm: float | None = Field(default=None, ge=2, le=50)
    page_numbers: bool = False
    number_format: str = Field(default="{n}", max_length=60)
    title: str | None = Field(default=None, max_length=200)


DEFAULT_SPACING_MM = {"grid": 5.0, "lined": 8.0, "dotted": 5.0}


def _blank_size(req: BlankRequest) -> tuple[float, float]:
    if req.size == "custom":
        if not req.width_mm or not req.height_mm:
            raise HTTPException(status_code=422, detail="A custom size needs width_mm and height_mm")
        # Width and height are taken literally: orientation only rotates the named paper sizes.
        return min(req.width_mm * MM, MAX_PT), min(req.height_mm * MM, MAX_PT)
    return paper_pt(req.size, req.orientation)


def draw_background(page: pymupdf.Page, kind: str, margin: float, spacing: float, line_rgb, fill_rgb) -> None:
    """Draw a ruling pattern (or a solid colour) on ``page``; the content box is inset by ``margin``."""
    r = page.rect
    box = pymupdf.Rect(r.x0 + margin, r.y0 + margin, r.x1 - margin, r.y1 - margin)
    if box.is_empty:
        box = pymupdf.Rect(r)
    shape = page.new_shape()
    if kind == "color":
        shape.draw_rect(r)
        shape.finish(color=None, fill=fill_rgb or (1, 1, 1), width=0)
        shape.commit()
        return
    line_rgb = line_rgb or (0.73, 0.78, 0.83)
    if kind == "grid":
        minor, major = [], []
        n = 0
        x = box.x0
        while x <= box.x1 + 0.01:
            (major if n % 5 == 0 else minor).append(((x, box.y0), (x, box.y1)))
            x += spacing
            n += 1
        n = 0
        y = box.y0
        while y <= box.y1 + 0.01:
            (major if n % 5 == 0 else minor).append(((box.x0, y), (box.x1, y)))
            y += spacing
            n += 1
        for p1, p2 in minor:
            shape.draw_line(p1, p2)
        shape.finish(color=line_rgb, width=0.25, stroke_opacity=0.8)
        for p1, p2 in major:
            shape.draw_line(p1, p2)
        shape.finish(color=line_rgb, width=0.6)
    elif kind == "lined":
        y = box.y0 + spacing
        while y <= box.y1 + 0.01:
            shape.draw_line((box.x0, y), (box.x1, y))
            y += spacing
        shape.finish(color=line_rgb, width=0.4)
        # Notebook margin rule, 20 mm in from the content box.
        mx = box.x0 + min(20 * MM, box.width / 4)
        shape.draw_line((mx, box.y0), (mx, box.y1))
        shape.finish(color=(0.86, 0.36, 0.36), width=0.5)
    elif kind == "dotted":
        # One dashed line per row: a zero-length dash with round caps paints a dot every ``spacing``
        # points, so the content stream grows with the number of rows, not the number of dots.
        x_end = box.x0 + int((box.width + 0.01) // spacing) * spacing + 0.01
        y = box.y0
        while y <= box.y1 + 0.01:
            shape.draw_line((box.x0, y), (x_end, y))
            y += spacing
        shape.finish(color=line_rgb, width=1.2, lineCap=1, dashes=f"[0 {spacing:.3f}] 0")
    shape.commit()


_NUMBER_TOKEN = re.compile(r"\{(n|total)\}")


def _format_number(fmt: str, n: int, total: int) -> str:
    """Substitute the literal ``{n}`` / ``{total}`` tokens. Deliberately not ``str.format``: format specs
    such as ``{n:>99999999}`` would let a short request build huge strings."""
    rest = _NUMBER_TOKEN.sub("", fmt)
    if "{" in rest or "}" in rest:
        raise HTTPException(status_code=422, detail="number_format may only use {n} and {total}")
    return _NUMBER_TOKEN.sub(lambda m: str(n if m.group(1) == "n" else total), fmt)


def _stamp_number(page: pymupdf.Page, text: str, margin: float) -> None:
    fs = 9
    width = pymupdf.get_text_length(text, fontname="helv", fontsize=fs)
    y = page.rect.height - max(margin / 2, fs) + fs / 3
    page.insert_text(((page.rect.width - width) / 2, y), text, fontname="helv", fontsize=fs, color=(0.35, 0.35, 0.35))


@router.post("/blank", response_model=ToolResult)
def blank_pdf(req: BlankRequest):
    w, h = _blank_size(req)
    margin = req.margins_mm * MM
    if 2 * margin >= min(w, h):
        raise HTTPException(status_code=422, detail="The margins leave no room on the page")
    spacing = (req.spacing_mm or DEFAULT_SPACING_MM.get(req.background, 5.0)) * MM
    line_rgb = _rgb(req.line_color, "line_color")
    fill_rgb = _rgb(req.background_color, "background_color")
    _format_number(req.number_format, 1, 1)

    doc = pymupdf.open()
    tpl: pymupdf.Document | None = None
    if req.background != "white":
        tpl = pymupdf.open()
        draw_background(tpl.new_page(width=w, height=h), req.background, margin, spacing, line_rgb, fill_rgb)
    for i in range(req.pages):
        page = doc.new_page(width=w, height=h)
        if tpl is not None:
            page.show_pdf_page(page.rect, tpl, 0)  # one shared Form XObject for every page
        if req.page_numbers:
            _stamp_number(page, _format_number(req.number_format, i + 1, req.pages), margin)
    if tpl is not None:
        tpl.close()
    title = _clean_title(req.title, "")
    _set_metadata(doc, title)
    name = sanitize_filename(f"{title}.pdf", "blank.pdf") if title else "blank.pdf"
    out = save_doc(doc, name)
    doc.close()
    label = "custom" if req.size == "custom" else req.size
    return ToolResult(
        outputs=[file_out(out, req.pages)],
        data={
            "pages": req.pages,
            "size": label,
            "orientation": "landscape" if w > h else "portrait",
            "width_mm": round(w / MM, 1),
            "height_mm": round(h / MM, 1),
            "background": req.background,
        },
    )


# =============================================================================================
# Clipboard
# =============================================================================================

_STORY_CSS = """
body{font-family:sans-serif;line-height:1.4}
h1{font-size:1.8em;margin:0.6em 0 0.3em}h2{font-size:1.45em;margin:0.6em 0 0.3em}
h3{font-size:1.2em;margin:0.5em 0 0.25em}h4,h5,h6{font-size:1.05em;margin:0.5em 0 0.2em}
p{margin:0 0 0.55em}pre{font-family:monospace;font-size:0.9em;background:#f3f3f3;padding:6px}
code{font-family:monospace;font-size:0.9em}
table{border-collapse:collapse;margin:0.4em 0}td,th{border:1px solid #999;padding:3px 6px}th{background:#eee}
blockquote{border-left:3px solid #bbb;margin:0.4em 0;padding-left:10px;color:#444}
ul,ol{margin:0 0 0.5em}a{color:#1a56db}
.plain{white-space:pre-wrap;margin:0}
"""

_MD_HINTS = re.compile(
    r"(^|\n)\s{0,3}(#{1,6}\s|[-*+]\s|\d+\.\s|>\s|```|\|.*\|)|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\([^)\s]+\)"
)
_DATA_URL = re.compile(r"^data:(image/[a-z0-9.+-]+)?(;[a-z0-9=._-]+)*;base64,", re.I)
MAX_CLIP_IMAGE = 60 * 1024 * 1024
MAX_CLIP_TEXT = 5_000_000


class ClipboardRequest(BaseModel):
    text: str | None = Field(default=None, max_length=MAX_CLIP_TEXT)
    format: Literal["auto", "plain", "markdown"] = "auto"
    html: str | None = Field(default=None, max_length=MAX_CLIP_TEXT)
    image_data_url: str | None = Field(default=None, max_length=MAX_CLIP_IMAGE * 4 // 3 + 200)
    image_file_id: str | None = None
    paper: str = "A4"  # a paper name, "fit" (page = image size) or, for insert, "match"
    orientation: Literal["auto", "portrait", "landscape"] = "auto"
    font_size: float = Field(default=11, ge=5, le=72)
    margins_mm: float = Field(default=18, ge=0, le=100)
    title: str | None = Field(default=None, max_length=200)


class ClipboardInsertRequest(ClipboardRequest):
    file_id: str
    password: str | None = None
    after_page: int | None = Field(default=None, ge=0)  # 0 = before page 1; None = at the end
    paper: str = "match"


def looks_like_markdown(text: str) -> bool:
    return bool(_MD_HINTS.search(text[:20000]))


def _break_long_tokens(text: str, limit: int = 60) -> str:
    """Insert zero-width spaces into very long unbroken runs so they can wrap."""

    def cut(m: re.Match) -> str:
        s = m.group(0)
        return "\u200b".join(s[i : i + limit // 2] for i in range(0, len(s), limit // 2))

    return re.sub(r"\S{" + str(limit) + ",}", cut, text)


def text_to_html(text: str, fmt: str = "auto") -> tuple[str, str]:
    """(body HTML, detected format) for clipboard text."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    kind = fmt if fmt != "auto" else ("markdown" if looks_like_markdown(text) else "plain")
    if kind == "markdown":
        import markdown as mdlib

        return mdlib.markdown(text, extensions=["tables", "fenced_code", "sane_lists", "nl2br"]), kind
    return f'<p class="plain">{escape(_break_long_tokens(text))}</p>', kind


def story_pdf(body_html: str, width: float, height: float, margin: float, font_size: float = 11) -> tuple[bytes, list]:
    """Paginate HTML with MuPDF's Story; returns (PDF bytes, element positions). Links are kept."""
    mediabox = pymupdf.Rect(0, 0, width, height)
    where = mediabox + (margin, margin, -margin, -margin)
    if where.is_empty or where.width < 36 or where.height < 36:
        raise HTTPException(status_code=422, detail="The margins leave no room for text")
    story = pymupdf.Story(html=f"<html><body>{body_html}</body></html>", user_css=_STORY_CSS, em=font_size)
    positions: list = []

    def rectfn(rect_num: int, filled):  # noqa: ANN001
        if rect_num > 5000:
            raise HTTPException(status_code=422, detail="The content is too long (over 5000 pages)")
        return mediabox, where, None

    doc = story.write_with_links(rectfn, positionfn=positions.append)
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return data, positions


def _decode_data_url(value: str) -> bytes:
    m = _DATA_URL.match(value.strip())
    if not m:
        raise HTTPException(
            status_code=422, detail="image_data_url must be a base64 data URL (data:image/png;base64,...)"
        )
    try:
        data = base64.b64decode(value.strip()[m.end() :], validate=False)
    except (binascii.Error, ValueError) as e:
        raise HTTPException(status_code=422, detail="image_data_url is not valid base64") from e
    if not data or len(data) > MAX_CLIP_IMAGE:
        raise HTTPException(status_code=422, detail="The pasted image is empty or too large")
    return data


def _prepare_image(data: bytes) -> tuple[bytes, int, int, float]:
    """(bytes PyMuPDF can embed losslessly, width px, height px, dpi). PNG/JPEG pass through untouched."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            fmt = (im.format or "").upper()
            w, h = im.size
            dpi_info = im.info.get("dpi")
            if fmt in ("PNG", "JPEG") and im.mode in ("RGB", "RGBA", "L", "LA", "P", "1", "CMYK"):
                out = data
            else:
                frame = im.convert("RGBA") if im.mode not in ("RGB", "L") else im
                buf = io.BytesIO()
                frame.save(buf, "PNG", optimize=True)
                out = buf.getvalue()
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"The image could not be read: {e}") from e
    dpi = 96.0  # screenshots carry no DPI; 96 is what screens use
    try:
        if dpi_info and 30 <= float(dpi_info[0]) <= 2400:
            dpi = float(dpi_info[0])
    except (TypeError, ValueError, IndexError):
        pass
    return out, w, h, dpi


def image_pdf(data: bytes, paper: str, orientation: str, margin: float) -> bytes:
    """One page holding the image: at its natural size (``fit``) or scaled down onto paper, top-centred."""
    img, wpx, hpx, dpi = _prepare_image(data)
    nat_w, nat_h = wpx * 72.0 / dpi, hpx * 72.0 / dpi
    doc = pymupdf.open()
    if paper.lower() == "fit":
        k = min(1.0, MAX_PT / max(nat_w, nat_h))
        page = doc.new_page(width=max(nat_w * k, 1), height=max(nat_h * k, 1))
        page.insert_image(page.rect, stream=img, keep_proportion=True)
    else:
        orient = orientation if orientation != "auto" else ("landscape" if nat_w > nat_h else "portrait")
        pw, ph = paper_pt(paper, orient)
        page = doc.new_page(width=pw, height=ph)
        box = pymupdf.Rect(margin, margin, pw - margin, ph - margin)
        if box.is_empty:
            box = page.rect
        k = min(1.0, box.width / nat_w, box.height / nat_h)  # never upscale (keeps screenshots crisp)
        w, h = nat_w * k, nat_h * k
        x0 = box.x0 + (box.width - w) / 2
        page.insert_image(pymupdf.Rect(x0, box.y0, x0 + w, box.y0 + h), stream=img, keep_proportion=True)
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out


# ---- guarded HTML rendering (WeasyPrint with fallback) ---------------------------------------


@cache
def weasyprint_or_none():
    """The WeasyPrint module, or None when its native libraries (Pango/GObject) are missing."""
    try:
        import weasyprint

        return weasyprint
    except (ImportError, OSError):
        return None


def _make_url_fetcher(wp, fetcher: SafeFetcher):  # noqa: ANN001
    """A WeasyPrint URL fetcher that only loads data: URLs and vetted public http(s) URLs."""
    urls = wp.urls

    def load(url: str) -> tuple[bytes, str, str]:
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError(f"Blocked resource URL: {url[:80]}")
        resp = fetcher.get(url, create_settings.web_capture_asset_bytes)
        if resp.status >= 400:
            raise ValueError(f"HTTP {resp.status} for {url[:80]}")
        return resp.data, resp.content_type, resp.url

    if hasattr(urls, "URLFetcher"):  # WeasyPrint >= 66

        class GuardedFetcher(urls.URLFetcher):
            def fetch(self, url, headers=None):  # noqa: ANN001
                if url.lower().startswith("data:"):
                    return super().fetch(url, headers)
                data, ctype, final = load(url)
                return urls.URLFetcherResponse(final, data, {"Content-Type": ctype or "application/octet-stream"}, 200)

        try:
            return GuardedFetcher(fail_on_errors=False)
        except TypeError:  # older URLFetcher signature
            return GuardedFetcher()

    def legacy(url: str) -> dict:
        if url.lower().startswith("data:"):
            return urls.default_url_fetcher(url)
        data, ctype, final = load(url)
        return {"string": data, "mime_type": (ctype or "").split(";")[0] or None, "redirected_url": final}

    return legacy


@dataclass
class Rendered:
    pdf: bytes
    anchors: dict[str, tuple[int, float]] = field(default_factory=dict)  # id -> (page index, y)
    toc: list[list] = field(default_factory=list)  # [[level, title, page(1-based)], ...]
    engine: str = "weasyprint"


def render_html(
    html_src: str,
    base_url: str | None,
    width: float,
    height: float,
    margin: float,
    *,
    media: str = "print",
    fetcher: SafeFetcher | None = None,
    font_size: float = 11,
    force_fallback: bool = False,
) -> Rendered:
    """Render HTML to PDF with WeasyPrint (full CSS, remote assets via ``fetcher``) or MuPDF's Story."""
    wp = None if force_fallback else weasyprint_or_none()
    if wp is not None:
        css = wp.CSS(string=f"@page{{size:{width:.2f}pt {height:.2f}pt;margin:{margin:.2f}pt}}")
        url_fetcher = _make_url_fetcher(wp, fetcher or SafeFetcher(local_ok=False))
        try:
            document = wp.HTML(string=html_src, base_url=base_url, url_fetcher=url_fetcher, media_type=media).render(
                stylesheets=[css]
            )
            anchors: dict[str, tuple[int, float]] = {}
            for i, page in enumerate(document.pages):
                for name, pos in (page.anchors or {}).items():
                    anchors.setdefault(name, (i, float(pos[1]) * 0.75))  # CSS px -> pt
            pdf = document.write_pdf()
        except OSError as e:  # native library failure at render time
            log.warning("WeasyPrint failed, using the built-in engine: %s", e)
        else:
            with pymupdf.open("pdf", pdf) as d:
                toc = d.get_toc(simple=True)
            return Rendered(pdf, anchors, toc, "weasyprint")
    body = simplify_html(html_src, base_url)
    pdf, positions = story_pdf(body, width, height, margin, font_size)
    anchors = {}
    toc: list[list] = []
    for p in positions:
        pid = getattr(p, "id", None)
        page_no = int(getattr(p, "page_num", 1) or 1) - 1
        y = float(p.rect[1]) if getattr(p, "rect", None) else 0.0
        if pid and getattr(p, "open_close", 1) & 1:
            anchors.setdefault(pid, (page_no, y))
        level = int(getattr(p, "heading", 0) or 0)
        text = (getattr(p, "text", "") or "").strip()
        if level and text and getattr(p, "open_close", 1) & 1:
            toc.append([level, text[:200], page_no + 1])
    return Rendered(pdf, anchors, _normalize_toc(toc), "story")


def _normalize_toc(toc: list[list]) -> list[list]:
    """Make heading levels a valid outline (first item level 1, no jumps of more than one level)."""
    out: list[list] = []
    prev = 0
    for level, title, page in toc:
        level = max(1, min(level, prev + 1))
        out.append([level, title, page])
        prev = level
    return out


_DROP_TAGS = (
    "script",
    "style",
    "noscript",
    "template",
    "iframe",
    "object",
    "embed",
    "svg",
    "canvas",
    "video",
    "audio",
    "form",
    "button",
    "input",
    "select",
    "textarea",
    "link",
    "meta",
    "head",
    "nav",
)


def simplify_html(html_src: str, base_url: str | None) -> str:
    """Body HTML that MuPDF's Story can lay out: no scripts/styles/forms, absolute links, images as alt text."""
    try:
        import lxml.html
    except ImportError:  # pragma: no cover - lxml ships with python-docx
        return f'<p class="plain">{escape(re.sub(r"<[^>]+>", " ", html_src))}</p>'
    try:
        root = lxml.html.document_fromstring(html_src or "<p></p>")
    except Exception:  # noqa: BLE001 - lxml raises several parser errors on junk
        return f'<p class="plain">{escape(html_src)}</p>'
    for el in root.xpath("|".join(f"//{t}" for t in _DROP_TAGS)):
        if el.getparent() is not None:
            el.drop_tree()
    for img in root.xpath("//img"):
        alt = (img.get("alt") or "").strip()
        if alt:
            img.tail = f"[{alt}]" + (img.tail or "")
        img.drop_tree()
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for attr in [a for a in el.attrib if a not in ("href", "id", "colspan", "rowspan", "class", "name")]:
            del el.attrib[attr]
        if el.tag == "a" and el.get("name") and not el.get("id"):
            el.set("id", el.get("name"))
    if base_url:
        try:
            root.make_links_absolute(base_url, resolve_base_href=True)
        except ValueError:
            pass
    body = root.find("body")
    target = body if body is not None else root
    inner = (target.text or "") + "".join(lxml.html.tostring(c, encoding="unicode") for c in target)
    return inner or "<p></p>"


def _clipboard_parts(
    req: ClipboardRequest, width: float, height: float, margin: float, warnings: list[str]
) -> tuple[pymupdf.Document, dict]:
    """Build the clipboard document (text, then HTML, then image) and a summary."""
    out = pymupdf.open()
    summary: dict[str, Any] = {"parts": []}
    if req.text and req.text.strip():
        body, kind = text_to_html(req.text, req.format)
        pdf, _ = story_pdf(body, width, height, margin, req.font_size)
        with pymupdf.open("pdf", pdf) as d:
            summary["parts"].append(
                {"part": "text", "format": kind, "pages": d.page_count, "characters": len(req.text)}
            )
            out.insert_pdf(d)
    if req.html and req.html.strip():
        r = render_html(
            req.html, None, width, height, margin, fetcher=SafeFetcher(local_ok=False), font_size=req.font_size
        )
        if r.engine == "story":
            warnings.append(
                "WeasyPrint is not available, so the HTML was laid out with the built-in engine "
                "(simplified styling, no remote images)."
            )
        with pymupdf.open("pdf", r.pdf) as d:
            summary["parts"].append({"part": "html", "engine": r.engine, "pages": d.page_count})
            out.insert_pdf(d)
    image: bytes | None = None
    if req.image_data_url:
        image = _decode_data_url(req.image_data_url)
    elif req.image_file_id:
        sf = store.get(req.image_file_id)
        if sf.size > MAX_CLIP_IMAGE:
            raise HTTPException(status_code=422, detail="The image is too large")
        image = sf.fs_path.read_bytes()
    if image is not None:
        if req.paper.strip().lower() == "match":  # same size as the surrounding pages
            pdf = _image_on_size(image, width, height, margin)
        else:
            pdf = image_pdf(image, req.paper.strip(), req.orientation, margin)
        with pymupdf.open("pdf", pdf) as d:
            summary["parts"].append({"part": "image", "pages": d.page_count})
            out.insert_pdf(d)
    if out.page_count == 0:
        out.close()
        raise HTTPException(status_code=400, detail="The clipboard is empty: provide text, html or an image")
    summary["pages"] = out.page_count
    return out, summary


def _image_on_size(data: bytes, width: float, height: float, margin: float) -> bytes:
    img, wpx, hpx, dpi = _prepare_image(data)
    nat_w, nat_h = wpx * 72.0 / dpi, hpx * 72.0 / dpi
    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    box = pymupdf.Rect(margin, margin, width - margin, height - margin)
    if box.is_empty:
        box = page.rect
    k = min(1.0, box.width / nat_w, box.height / nat_h)
    w, h = nat_w * k, nat_h * k
    x0 = box.x0 + (box.width - w) / 2
    page.insert_image(pymupdf.Rect(x0, box.y0, x0 + w, box.y0 + h), stream=img, keep_proportion=True)
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out


def _clip_page_size(req: ClipboardRequest, ref: tuple[float, float] | None = None) -> tuple[float, float]:
    paper = req.paper.strip().lower()
    if paper == "match" and ref:
        return ref
    if paper in ("fit", "match"):
        return paper_pt("a4", "landscape" if req.orientation == "landscape" else "portrait")
    return paper_pt(paper, "landscape" if req.orientation == "landscape" else "portrait")


@router.post("/clipboard", response_model=ToolResult)
def clipboard_to_pdf(req: ClipboardRequest):
    warnings: list[str] = []
    width, height = _clip_page_size(req)
    doc, summary = _clipboard_parts(req, width, height, req.margins_mm * MM, warnings)
    title = _clean_title(req.title, "")
    _set_metadata(doc, title)
    out = save_doc(doc, sanitize_filename(f"{title}.pdf", "clipboard.pdf") if title else "clipboard.pdf")
    n = doc.page_count
    doc.close()
    return ToolResult(outputs=[file_out(out, n)], data=summary, warnings=warnings)


@router.post("/clipboard/insert", response_model=ToolResult)
def clipboard_insert(req: ClipboardInsertRequest):
    warnings: list[str] = []
    doc = _open_pdf(req.file_id, req.password)
    try:
        if doc.page_count == 0:
            raise HTTPException(status_code=400, detail="The PDF has no pages")
        after = doc.page_count if req.after_page is None else req.after_page
        if after > doc.page_count:
            raise HTTPException(status_code=422, detail=f"after_page must be between 0 and {doc.page_count}")
        ref_page = doc[max(after - 1, 0)]
        width, height = _clip_page_size(req, (ref_page.rect.width, ref_page.rect.height))
        clip, summary = _clipboard_parts(req, width, height, req.margins_mm * MM, warnings)
        added = clip.page_count
        doc.insert_pdf(clip, start_at=after)  # original pages, outline and links stay as they are
        clip.close()
        out = save_doc(doc, with_suffix(store.get(req.file_id).name, "-clipboard"))
        total = doc.page_count
    finally:
        doc.close()
    summary.update({"inserted_pages": added, "inserted_at": after + 1, "page_count": total})
    return ToolResult(outputs=[file_out(out, total)], data=summary, warnings=warnings)


# =============================================================================================
# Templates
# =============================================================================================

BUILTIN_PREFIX = "builtin:"


def templates_root() -> Path:
    root = (create_settings.templates_dir or (settings.data_dir / "templates")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    # The file store sweeps old top-level folders of data_dir by mtime; keep ours fresh.
    try:
        os.utime(root)
    except OSError:
        pass
    return root


def owner_dir(owner: str) -> Path:
    d = templates_root() / hashlib.sha256(owner.encode()).hexdigest()[:24]
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---- built-in starters -------------------------------------------------------------------------

INK = (0.13, 0.16, 0.22)
MUTED = (0.42, 0.46, 0.52)
BRAND = (0.12, 0.23, 0.37)
RULE = (0.82, 0.85, 0.89)


def _label(
    page: pymupdf.Page, x: float, y: float, text: str, size: float = 8.5, bold: bool = False, color=MUTED
) -> None:
    page.insert_text((x, y), text, fontname="hebo" if bold else "helv", fontsize=size, color=color)


def _field(
    page: pymupdf.Page,
    name: str,
    rect: tuple[float, float, float, float],
    *,
    kind: str = "text",
    multiline: bool = False,
    tooltip: str = "",
    options: list[str] | None = None,
    fontsize: float = 10,
) -> None:
    w = pymupdf.Widget()
    w.field_name = name
    w.field_label = tooltip or name.replace("_", " ").capitalize()
    w.rect = pymupdf.Rect(rect)
    w.border_color = RULE
    w.border_width = 0.6
    w.fill_color = (0.97, 0.98, 1.0)
    w.text_color = INK
    w.text_font = "Helv"
    w.text_fontsize = fontsize
    if kind == "checkbox":
        w.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
        w.field_value = False
    elif kind == "combobox":
        w.field_type = pymupdf.PDF_WIDGET_TYPE_COMBOBOX
        w.choice_values = options or []
        w.field_value = (options or [""])[0]
    else:
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        if multiline:
            w.field_flags |= 1 << 12
        w.field_value = ""
    page.add_widget(w)


def _labelled(page: pymupdf.Page, x0: float, y: float, x1: float, label: str, name: str, h: float = 18, **kw) -> float:
    _label(page, x0, y, label.upper(), 7.5, True)
    _field(page, name, (x0, y + 4, x1, y + 4 + h), **kw)
    return y + 4 + h + 14


def _invoice() -> pymupdf.Document:
    doc = pymupdf.open()
    page = doc.new_page(width=595.28, height=841.89)
    W = page.rect.width
    page.draw_rect(pymupdf.Rect(0, 0, W, 96), color=None, fill=BRAND)
    page.insert_text((40, 58), "INVOICE", fontname="hebo", fontsize=28, color=(1, 1, 1))
    for i, (label, name) in enumerate((("Invoice #", "invoice_number"), ("Date", "invoice_date"), ("Due", "due_date"))):
        y = 22 + i * 24
        page.insert_text((330, y + 12), label, fontname="helv", fontsize=9, color=(0.85, 0.9, 1))
        _field(page, name, (390, y, 555, y + 18))
    y = 124
    _labelled(page, 40, y, 285, "From", "from_details", 66, multiline=True, fontsize=9.5)
    _labelled(page, 310, y, 555, "Bill to", "bill_to", 66, multiline=True, fontsize=9.5)
    y = 230
    page.draw_rect(pymupdf.Rect(40, y, 555, y + 20), color=None, fill=(0.93, 0.95, 0.98))
    cols = ((44, "DESCRIPTION"), (345, "QTY"), (405, "UNIT PRICE"), (485, "AMOUNT"))
    for x, t in cols:
        _label(page, x, y + 13.5, t, 7.5, True, INK)
    y += 24
    for n in range(1, 9):
        _field(page, f"item_{n}_description", (40, y, 338, y + 20), fontsize=9.5)
        _field(page, f"item_{n}_qty", (342, y, 398, y + 20), fontsize=9.5)
        _field(page, f"item_{n}_unit_price", (402, y, 478, y + 20), fontsize=9.5)
        _field(page, f"item_{n}_amount", (482, y, 555, y + 20), fontsize=9.5)
        y += 24
    y += 8
    for label, name in (("Subtotal", "subtotal"), ("Tax", "tax"), ("Total", "total")):
        bold = name == "total"
        page.insert_text((402, y + 14), label, fontname="hebo" if bold else "helv", fontsize=10, color=INK)
        _field(page, name, (482, y, 555, y + 20), fontsize=10.5 if bold else 9.5)
        y += 26
    y += 10
    _labelled(page, 40, y, 555, "Notes / payment terms", "notes", 70, multiline=True, fontsize=9.5)
    page.draw_line((40, 790), (555, 790), color=RULE, width=0.6)
    _label(page, 40, 806, "Thank you for your business.", 9, False, MUTED)
    return doc


def _letterhead() -> pymupdf.Document:
    doc = pymupdf.open()
    page = doc.new_page(width=595.28, height=841.89)
    page.draw_rect(pymupdf.Rect(0, 0, 8, 841.89), color=None, fill=BRAND)
    _field(page, "company_name", (48, 36, 360, 64), fontsize=20)
    _field(page, "tagline", (48, 66, 360, 82), fontsize=9)
    _field(page, "company_address", (380, 36, 547, 82), multiline=True, fontsize=8)
    page.draw_line((48, 96), (547, 96), color=BRAND, width=1.2)
    y = 116
    y = _labelled(page, 48, y, 250, "Date", "date")
    y = _labelled(page, 48, y, 320, "Recipient", "recipient", 58, multiline=True, fontsize=10)
    y = _labelled(page, 48, y, 547, "Subject", "subject")
    y = _labelled(page, 48, y, 547, "Letter", "body", 360, multiline=True, fontsize=10.5)
    page.insert_text((48, y + 4), "Sincerely,", fontname="helv", fontsize=10.5, color=INK)
    _field(page, "sender_name", (48, y + 40, 300, y + 58))
    _field(page, "sender_title", (48, y + 60, 300, y + 76), fontsize=9)
    page.draw_line((48, 796), (547, 796), color=RULE, width=0.6)
    _field(page, "footer_text", (48, 802, 547, 818), fontsize=7.5)
    return doc


def _meeting_notes() -> pymupdf.Document:
    doc = pymupdf.open()
    page = doc.new_page(width=595.28, height=841.89)
    page.insert_text((40, 58), "Meeting notes", fontname="hebo", fontsize=24, color=BRAND)
    page.draw_line((40, 70), (555, 70), color=BRAND, width=1)
    y = 88
    _labelled(page, 40, y, 360, "Meeting", "meeting_title")
    _labelled(page, 372, y, 555, "Date", "date")
    y += 36
    _labelled(page, 40, y, 200, "Time", "time")
    _labelled(page, 212, y, 380, "Location", "location")
    _labelled(page, 392, y, 555, "Facilitator", "facilitator")
    y += 36
    y = _labelled(page, 40, y, 555, "Attendees", "attendees", 34, multiline=True, fontsize=9.5)
    y = _labelled(page, 40, y, 555, "Agenda", "agenda", 70, multiline=True, fontsize=9.5)
    y = _labelled(page, 40, y, 555, "Notes", "notes", 180, multiline=True, fontsize=9.5)
    y = _labelled(page, 40, y, 555, "Decisions", "decisions", 50, multiline=True, fontsize=9.5)
    _label(page, 40, y, "ACTION ITEMS", 7.5, True)
    _label(page, 338, y, "OWNER", 7.5, True)
    _label(page, 460, y, "DUE", 7.5, True)
    y += 4
    for n in range(1, 6):
        _field(page, f"action_{n}", (40, y, 330, y + 18), fontsize=9)
        _field(page, f"action_{n}_owner", (338, y, 452, y + 18), fontsize=9)
        _field(page, f"action_{n}_due", (460, y, 555, y + 18), fontsize=9)
        y += 22
    _labelled(page, 40, y + 6, 300, "Next meeting", "next_meeting")
    return doc


def _simple_form() -> pymupdf.Document:
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((48, 60), "Registration form", fontname="hebo", fontsize=22, color=BRAND)
    page.insert_text(
        (48, 80), "Please complete every field and sign at the bottom.", fontname="helv", fontsize=9.5, color=MUTED
    )
    y = 104
    _labelled(page, 48, y, 330, "Full name", "full_name")
    _labelled(page, 342, y, 564, "Date of birth", "date_of_birth")
    y += 40
    _labelled(page, 48, y, 330, "Email", "email")
    _labelled(page, 342, y, 564, "Phone", "phone")
    y += 40
    y = _labelled(page, 48, y, 564, "Address", "address", 46, multiline=True)
    y = _labelled(
        page,
        48,
        y,
        300,
        "Department",
        "department",
        kind="combobox",
        options=["Sales", "Engineering", "Support", "Finance", "Other"],
    )
    _field(page, "newsletter", (48, y, 62, y + 14), kind="checkbox", tooltip="Subscribe to the newsletter")
    page.insert_text((70, y + 11), "Send me the monthly newsletter", fontname="helv", fontsize=10, color=INK)
    y += 24
    _field(page, "agree_terms", (48, y, 62, y + 14), kind="checkbox", tooltip="I agree to the terms")
    page.insert_text((70, y + 11), "I agree to the terms and conditions", fontname="helv", fontsize=10, color=INK)
    y += 34
    y = _labelled(page, 48, y, 564, "Comments", "comments", 110, multiline=True)
    _labelled(page, 48, y, 330, "Signature (type your name)", "signature_name")
    _labelled(page, 342, y, 564, "Date signed", "date_signed")
    return doc


BUILTINS: dict[str, tuple[str, str, Any]] = {
    "invoice": ("Invoice", "A one-page invoice with eight line items, totals and payment notes.", _invoice),
    "letterhead": ("Letterhead", "A business letter with company header, recipient block and signature.", _letterhead),
    "meeting-notes": ("Meeting notes", "Agenda, attendees, notes, decisions and an action-item table.", _meeting_notes),
    "simple-form": (
        "Simple form with fields",
        "A registration form with text fields, a dropdown and checkboxes.",
        _simple_form,
    ),
}


@cache
def builtin_pdf(key: str) -> bytes:
    """The starter template ``key`` as PDF bytes (drawn once per process)."""
    title, _desc, build = BUILTINS[key]
    doc = build()
    _set_metadata(doc, title, "AM PDF Editor starter template")
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return data


def pdf_fields(doc: pymupdf.Document) -> list[dict[str, Any]]:
    fields: dict[str, dict[str, Any]] = {}
    for pno, page in enumerate(doc, start=1):
        for w in page.widgets():
            if not w.field_name or w.field_name in fields:
                continue
            info = widget_info(w, pno, page)
            keep = {k: info[k] for k in ("name", "type", "page", "value", "required", "tooltip") if k in info}
            for k in ("options", "multiline", "on_state"):
                if k in info:
                    keep[k] = info[k]
            fields[w.field_name] = keep
    return list(fields.values())


@cache
def _builtin_fields(key: str) -> tuple[int, str]:
    with pymupdf.open("pdf", builtin_pdf(key)) as d:
        return d.page_count, json.dumps(pdf_fields(d))


def _builtin_out(key: str) -> dict[str, Any]:
    title, desc, _ = BUILTINS[key]
    pages, fields = _builtin_fields(key)
    return {
        "id": BUILTIN_PREFIX + key,
        "name": title,
        "description": desc,
        "kind": "pdf",
        "builtin": True,
        "page_count": pages,
        "fields": json.loads(fields),
        "size": len(builtin_pdf(key)),
        "created_at": None,
    }


def _row_out(row: DocumentTemplate) -> dict[str, Any]:
    try:
        fields = json.loads(row.fields_json or "[]")
    except ValueError:
        fields = []
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "kind": row.kind,
        "builtin": False,
        "page_count": row.page_count,
        "fields": fields,
        "size": row.size,
        "source_name": row.source_name,
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
        "shared": bool(row.shared),
        "org_id": row.org_id,
    }


def _sniff_template(sf: StoredFile) -> str:
    with sf.fs_path.open("rb") as f:
        head = f.read(1024)
    if b"%PDF" in head:
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(sf.fs_path) as zf:
                if "word/document.xml" in zf.namelist():
                    return "docx"
        except zipfile.BadZipFile:
            pass
    raise HTTPException(status_code=400, detail=f"{sf.name} is not a PDF or a Word (.docx) document")


def docx_placeholders(path: Path) -> list[dict[str, Any]]:
    """Top-level variables a docxtpl template uses (``{{ name }}``, loop sources, condition names)."""
    from docxtpl import DocxTemplate

    try:
        tpl = DocxTemplate(str(path))
        names = sorted(tpl.get_undeclared_template_variables(jinja_env=_jinja_env()))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"The Word template could not be parsed: {_jinja_error(e)}") from e
    return [{"name": n, "type": "variable"} for n in names]


def _get_row(db: Session, owner: str, template_id: str) -> DocumentTemplate:
    row = db.get(DocumentTemplate, template_id) if re.fullmatch(r"[0-9a-f-]{36}", template_id or "") else None
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail=f"Template {template_id} not found")
    return row


def template_bytes(row: DocumentTemplate) -> bytes:
    """The template file; re-created from the database copy when the disk copy went missing."""
    path = owner_dir(row.owner) / row.filename
    if path.exists():
        return path.read_bytes()
    if row.content:
        path.write_bytes(row.content)
        return row.content
    raise HTTPException(status_code=410, detail=f"The file for template '{row.name}' is missing")


_schema_checked: set[int] = set()
_schema_lock = threading.Lock()


def ensure_template_schema(db: Session) -> None:
    """Add the sharing columns to a ``create_templates`` table created by an older version."""
    bind = db.get_bind()
    key = id(getattr(bind, "engine", bind))
    if key in _schema_checked:
        return
    with _schema_lock:
        if key in _schema_checked:
            return
        table = DocumentTemplate.__table__
        try:
            have = {c["name"] for c in inspect(bind).get_columns(table.name, schema=table.schema)}
        except Exception:  # noqa: BLE001 - no table yet (create_all makes it with every column)
            have = None
        if have:
            for name, ddl in TEMPLATE_ADDED_COLUMNS:
                if name not in have:
                    db.execute(text(f"ALTER TABLE {table.fullname} ADD COLUMN {name} {ddl}"))
            db.commit()
        _schema_checked.add(key)


def _shared_row(db: Session, principal: Principal | None, template_id: str) -> DocumentTemplate | None:
    """A template an organization of the caller shares with them (read-only use), or None."""
    if principal is None or principal.user is None or not re.fullmatch(r"[0-9a-f-]{36}", template_id or ""):
        return None
    from . import teams  # noqa: PLC0415 - optional feature module, imported lazily to avoid cycles

    if teams.can_use_shared(db, principal.user, "template", template_id) is None:
        return None
    return db.get(DocumentTemplate, template_id)


def resolve_template(
    db: Session, owner: str, template_id: str, principal: Principal | None = None
) -> tuple[str, str, bytes]:
    """(kind, display name, file bytes) for a built-in, saved or organization-shared template id."""
    if template_id.startswith(BUILTIN_PREFIX):
        key = template_id[len(BUILTIN_PREFIX) :]
        if key not in BUILTINS:
            raise HTTPException(status_code=404, detail=f"Template {template_id} not found")
        return "pdf", BUILTINS[key][0], builtin_pdf(key)
    try:
        row = _get_row(db, owner, template_id)
    except HTTPException:
        row = _shared_row(db, principal, template_id)
        if row is None:
            raise
    return row.kind, row.name, template_bytes(row)


def organization_templates(db: Session, principal: Principal) -> list[dict[str, Any]]:
    """Templates shared with the caller's organizations by other members (read-only)."""
    if principal.user is None:
        return []
    from . import teams  # noqa: PLC0415 - optional feature module, imported lazily to avoid cycles

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ref in teams.shared_refs(db, principal.user, "template"):
        rid = str(ref.get("ref_id") or "")
        if rid in seen or not re.fullmatch(r"[0-9a-f-]{36}", rid):
            continue
        row = db.get(DocumentTemplate, rid)
        if row is None or row.owner == principal.subject:
            continue
        if teams.can_use_shared(db, principal.user, "template", rid) is None:
            continue
        seen.add(rid)
        out.append(
            {
                **_row_out(row),
                "shared": True,
                "read_only": True,
                "org_id": ref.get("org_id"),
                "org_name": ref.get("org_name"),
                "shared_by_me": False,
            }
        )
    return out


def _sync_share_flags(db: Session, rows: list[DocumentTemplate]) -> None:
    """Refresh ``shared`` / ``org_id`` of the caller's own rows from the teams sharing registry."""
    if not rows:
        return
    try:
        from ..models.teams import SharedResource  # noqa: PLC0415 - optional feature module
    except ImportError:
        return
    shares = db.execute(
        select(SharedResource.ref_id, SharedResource.org_id)
        .where(SharedResource.kind == "template", SharedResource.ref_id.in_([r.id for r in rows]))
        .order_by(SharedResource.created)
    ).all()
    first: dict[str, str] = {}
    for ref_id, org_id in shares:
        first.setdefault(str(ref_id), str(org_id))
    for r in rows:
        org = first.get(r.id)
        if bool(r.shared) != bool(org) or (r.org_id or None) != org:
            r.shared, r.org_id = bool(org), org


class TemplateCreate(BaseModel):
    file_id: str
    name: str | None = Field(default=None, max_length=120)
    description: str = Field(default="", max_length=500)
    password: str | None = None


@router.get("/templates")
def list_templates(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Starter templates, the caller's own templates, then templates their organizations share."""
    ensure_template_schema(db)
    rows = list(
        db.scalars(
            select(DocumentTemplate)
            .where(DocumentTemplate.owner == principal.subject)
            .order_by(DocumentTemplate.created_at)
        )
    )
    _sync_share_flags(db, rows)
    shared = organization_templates(db, principal)
    templates = [_builtin_out(k) for k in BUILTINS] + [_row_out(r) for r in rows] + shared
    return {"templates": templates, "count": len(templates), "shared_count": len(shared)}


@router.get("/templates/{template_id}")
def get_template(template_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if template_id.startswith(BUILTIN_PREFIX):
        key = template_id[len(BUILTIN_PREFIX) :]
        if key not in BUILTINS:
            raise HTTPException(status_code=404, detail=f"Template {template_id} not found")
        return _builtin_out(key)
    ensure_template_schema(db)
    try:
        return _row_out(_get_row(db, principal.subject, template_id))
    except HTTPException:
        row = _shared_row(db, principal, template_id)
        if row is None:
            raise
        return {**_row_out(row), "shared": True, "read_only": True}


@router.post("/templates")
def save_template(req: TemplateCreate, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    ensure_template_schema(db)
    sf = store.get(req.file_id)
    if sf.size > create_settings.max_template_bytes:
        raise HTTPException(
            status_code=413, detail=f"Templates are limited to {create_settings.max_template_bytes // (1024 * 1024)} MB"
        )
    owner = principal.subject
    count = len(list(db.scalars(select(DocumentTemplate.id).where(DocumentTemplate.owner == owner))))
    if count >= create_settings.max_templates:
        raise HTTPException(status_code=409, detail=f"You can keep up to {create_settings.max_templates} templates")
    kind = _sniff_template(sf)
    page_count: int | None = None
    if kind == "pdf":
        doc = _open_pdf(req.file_id, req.password)
        try:
            fields = pdf_fields(doc)
            page_count = doc.page_count
            data = doc.tobytes(garbage=1, deflate=True, encryption=pymupdf.PDF_ENCRYPT_NONE)  # saved unlocked
        finally:
            doc.close()
    else:
        fields = docx_placeholders(sf.fs_path)
        data = sf.fs_path.read_bytes()
    name = re.sub(r"\s+", " ", (req.name or Path(sf.name).stem)).strip()[:120] or "Template"
    filename = f"{uuid.uuid4().hex}.{kind}"
    (owner_dir(owner) / filename).write_bytes(data)
    row = DocumentTemplate(
        owner=owner,
        name=name,
        description=req.description.strip(),
        kind=kind,
        filename=filename,
        source_name=sf.name,
        size=len(data),
        page_count=page_count,
        fields_json=json.dumps(fields),
        content=data,
    )
    db.add(row)
    db.flush()
    return _row_out(row)


@router.delete("/templates/{template_id}")
def delete_template(template_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if template_id.startswith(BUILTIN_PREFIX):
        raise HTTPException(status_code=400, detail="Built-in templates cannot be deleted")
    row = _get_row(db, principal.subject, template_id)
    try:
        (owner_dir(row.owner) / row.filename).unlink(missing_ok=True)
    except OSError:
        pass
    db.delete(row)
    return {"deleted": template_id}


class FromTemplateRequest(BaseModel):
    template_id: str
    fill: dict[str, Any] | str | None = None
    flatten: bool = False
    title: str | None = Field(default=None, max_length=200)


@router.post("/from-template", response_model=ToolResult)
def from_template(
    req: FromTemplateRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    ensure_template_schema(db)
    kind, name, data = resolve_template(db, principal.subject, req.template_id, principal)
    if kind != "pdf":
        raise HTTPException(
            status_code=400,
            detail="This is a Word template: use Generate document (/api/create/generate) with template_id to fill it",
        )
    fill = _parse_json(req.fill, "fill") or {}
    if not isinstance(fill, dict):
        raise HTTPException(status_code=422, detail="fill must be an object of field name -> value")
    doc = pymupdf.open("pdf", data)
    try:
        filled, missing, warnings = fill_values(doc, fill) if fill else (0, [], [])
        if req.flatten:
            doc.bake(annots=False, widgets=True)
        title = _clean_title(req.title, name)
        meta = doc.metadata or {}
        _set_metadata(doc, title, meta.get("subject") or "", meta.get("keywords") or "")
        out = save_doc(doc, sanitize_filename(f"{title}.pdf", "document.pdf"))
        pages = doc.page_count
    finally:
        doc.close()
    return ToolResult(
        outputs=[file_out(out, pages)],
        data={
            "template": name,
            "template_id": req.template_id,
            "filled": filled,
            "missing": missing,
            "flattened": req.flatten,
        },
        warnings=warnings,
    )


# =============================================================================================
# Generate documents from DOCX templates
# =============================================================================================

MAX_BATCH = 500
SYNC_BATCH = 20  # larger batches (and any LibreOffice conversion) run as a job


# Budgets for one template render (a document, or a filename_pattern). Jinja's sandbox blocks attribute
# escapes but not resource exhaustion: nested loops, ``"x" * 10**9``, ``"%99999999d" % 1`` or a namespace
# string doubled in a loop. Operators and size-taking filters/methods are capped in the environment; loops
# and concatenation are caught by a line tracer (deadline, executed-line budget, memory growth).
RENDER_SECONDS = 15.0
RENDER_LINES = 1_000_000
RENDER_MEMORY_BYTES = 512 * 1024 * 1024
MAX_RENDER_ITEMS = 1_000_000  # longest string/list one operation may build
MAX_INT_BITS = 4096
_WIDE_PRINTF = re.compile(r"%[-+ #0]*(\*|\d{5,})|%[-+ #0]*\d*\.(\*|\d{5,})")
_WIDE_FORMAT = re.compile(r"\{[^{}]*:[^{}]*?\d{5,}[^{}]*\}|\{[^{}]*:[^{}]*\{")
_SIZED_STR_METHODS = {"center", "ljust", "rjust", "zfill", "expandtabs"}
_SIZED_FILTERS = ("center", "indent", "wordwrap", "truncate", "slice", "batch")


class TemplateBudgetError(RuntimeError):
    """A template render exceeded its time, size or memory budget."""


def _check_size(n: Any) -> None:
    if isinstance(n, int) and not isinstance(n, bool) and abs(n) > MAX_RENDER_ITEMS:
        raise TemplateBudgetError(f"a size of {n} is too large (limit {MAX_RENDER_ITEMS})")


def _check_format(fmt: Any, printf: bool) -> None:
    if isinstance(fmt, str) and (_WIDE_PRINTF if printf else _WIDE_FORMAT).search(fmt):
        raise TemplateBudgetError("format widths of 10000 or more (or computed widths) are not allowed")


@cache
def _budget_env_class() -> type:
    from jinja2.sandbox import SandboxedEnvironment

    class BudgetSandbox(SandboxedEnvironment):
        """SandboxedEnvironment that refuses operations building huge strings, lists or integers."""

        intercepted_binops = frozenset({"*", "**", "%", "+"})

        def call_binop(self, context, operator, left, right):  # noqa: ANN001
            if operator == "*":
                seq, n = (left, right) if isinstance(right, int) else (right, left)
                if isinstance(seq, (str, list, tuple, bytes)) and isinstance(n, int):
                    _check_size(len(seq) * n)
                elif isinstance(left, int) and isinstance(right, int):
                    if left.bit_length() + right.bit_length() > MAX_INT_BITS:
                        raise TemplateBudgetError("integer result too large")
            elif operator == "**" and isinstance(left, int) and isinstance(right, int) and abs(left) > 1:
                if right > 0 and right * left.bit_length() > MAX_INT_BITS:
                    raise TemplateBudgetError("integer result too large")
            elif operator == "%" and isinstance(left, str):
                _check_format(left, printf=True)
            elif operator == "+" and isinstance(left, (str, list, tuple)) and isinstance(right, (str, list, tuple)):
                _check_size(len(left) + len(right))
            return super().call_binop(context, operator, left, right)

        def getattr(self, obj, attribute):  # noqa: ANN001
            return self._guard_attr(obj, attribute, super().getattr(obj, attribute))

        def getitem(self, obj, argument):  # noqa: ANN001
            # ``"x"["center"]`` falls back to attribute lookup inside the sandbox, so guard it the same way.
            return self._guard_attr(obj, argument, super().getitem(obj, argument))

        def _guard_attr(self, obj, attribute, value):  # noqa: ANN001
            if not isinstance(attribute, str):
                return value
            if isinstance(obj, str) and attribute in ("format", "format_map"):
                _check_format(obj, printf=False)
            elif isinstance(obj, str) and attribute in _SIZED_STR_METHODS and callable(value):
                method = value

                def sized(*args: Any, **kwargs: Any) -> Any:
                    for a in (*args, *kwargs.values()):
                        _check_size(a)
                    return method(*args, **kwargs)

                return sized
            return value

    return BudgetSandbox


def _sized_filter(func: Any, name: str) -> Any:
    """Wrap a filter so numeric size arguments (widths, slice counts) stay within MAX_RENDER_ITEMS."""

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if name == "format" and args:
            _check_format(args[0], printf=True)
        for a in (*args[1:], *kwargs.values()):
            _check_size(a)
        return func(*args, **kwargs)

    if hasattr(func, "jinja_pass_arg"):  # keep pass_context / pass_environment working
        wrapper.jinja_pass_arg = func.jinja_pass_arg  # type: ignore[attr-defined]
    return wrapper


def _jinja_env():
    env = _budget_env_class()(autoescape=False)
    for name in (*_SIZED_FILTERS, "format"):
        if name in env.filters:
            env.filters[name] = _sized_filter(env.filters[name], name)
    env.globals.pop("lipsum", None)  # lipsum(n=10**6) builds megabytes of text from one call
    return env


class _RenderGuard:
    """Line tracer for compiled template code (``<template>`` frames) enforcing a deadline, an executed-line
    budget and a cap on process memory growth. Only template frames are line-traced, so Python helpers
    (docxtpl, the jinja runtime) are not slowed down."""

    def __init__(self, seconds: float = RENDER_SECONDS, lines: int = RENDER_LINES) -> None:
        self.seconds, self.lines = seconds, lines
        try:
            import psutil

            self._proc: Any = psutil.Process()
        except Exception:  # noqa: BLE001 - psutil is optional
            self._proc = None

    def _rss(self) -> int:
        return self._proc.memory_info().rss if self._proc is not None else 0

    def __enter__(self) -> _RenderGuard:
        self.deadline = time.monotonic() + self.seconds
        self.left = self.lines
        self.base = self._rss()
        self.prev = sys.gettrace()
        sys.settrace(self._call)
        return self

    def __exit__(self, *exc: object) -> None:
        sys.settrace(self.prev)

    def _call(self, frame, event, arg):  # noqa: ANN001
        return self._line if frame.f_code.co_filename == "<template>" else None

    def _line(self, frame, event, arg):  # noqa: ANN001
        if event == "line":
            self.left -= 1
            if self.left <= 0:
                raise TemplateBudgetError("the template ran too many loop iterations")
            if time.monotonic() > self.deadline:
                raise TemplateBudgetError(f"the template took longer than {self.seconds:.0f} s to render")
            if self._proc is not None and self._rss() - self.base > RENDER_MEMORY_BYTES:
                raise TemplateBudgetError("the template used too much memory")
        return self._line


def _budget_message(e: TemplateBudgetError) -> str:
    return f"The template exceeded its rendering budget: {e}"


def _jinja_error(e: Exception) -> str:
    line = getattr(e, "lineno", None)
    msg = getattr(e, "message", None) or str(e)
    return f"{msg} (line {line})" if line else msg


class GenerateRequest(BaseModel):
    template_docx_file_id: str | None = None
    file_id: str | None = None  # same as template_docx_file_id (what the generic tool form sends)
    template_id: str | None = None
    data: dict[str, Any] | str | None = None
    batch: list[dict[str, Any]] | str | None = None
    # CSV (UTF-8 with or without BOM, or Windows-1252; comma / semicolon / tab) or XLSX (first sheet,
    # header row first): one document per row, each merged over ``data``.
    batch_file_id: str | None = None
    output: Literal["pdf", "docx", "both"] = "pdf"
    # PDF-form templates only: a ZIP of the filled PDFs, or one merged PDF (fields flattened).
    pdf_output: Literal["zip", "merged"] = "zip"
    flatten: bool = False
    # ``{last}_{first}.pdf`` (column names, case-insensitive) or a Jinja expression ``{{ name|upper }}``.
    filename_pattern: str | None = Field(default=None, max_length=200)


class BatchPreviewRequest(BaseModel):
    file_id: str
    rows: int = Field(default=10, ge=1, le=100)


MAX_BATCH_ROWS = 5000  # rows read from a CSV / XLSX batch file
MAX_BATCH_FILE = 25 * 1024 * 1024


def _cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, datetime):
        return v.date().isoformat() if (v.hour, v.minute, v.second) == (0, 0, 0) else v.isoformat(sep=" ")
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v).strip()


def _headers(raw: list[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for i, h in enumerate(raw, start=1):
        name = re.sub(r"\s+", " ", _cell_text(h)).strip()[:100] or f"column_{i}"
        base, k = name, 2
        while name.lower() in seen:
            name = f"{base}_{k}"
            k += 1
        seen.add(name.lower())
        out.append(name)
    return out


def load_batch_rows(file_id: str) -> tuple[list[str], list[dict[str, str]]]:
    """Columns and rows of a CSV or XLSX batch file (header row first; empty rows skipped).

    CSV is decoded as UTF-8 (a BOM is dropped) or, failing that, Windows-1252; the delimiter is
    sniffed among comma, semicolon, tab and pipe. XLSX reads the first sheet's cell values. More than
    ``MAX_BATCH_ROWS`` data rows is refused.
    """
    sf = store.get(file_id)
    if sf.size > MAX_BATCH_FILE:
        raise HTTPException(status_code=413, detail=f"Batch files are limited to {MAX_BATCH_FILE // (1024 * 1024)} MB")
    raw = sf.fs_path.read_bytes()
    rows: list[list[Any]] = []
    too_many = HTTPException(status_code=422, detail=f"The batch file has more than {MAX_BATCH_ROWS} rows")
    if raw[:4] == b"PK\x03\x04":
        try:
            from openpyxl import load_workbook  # noqa: PLC0415 - only needed for Excel batches

            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"{sf.name} is not a readable Excel workbook") from e
        try:
            ws = wb.worksheets[0] if wb.worksheets else None
            for values in ws.iter_rows(values_only=True) if ws is not None else []:
                if any(v not in (None, "") for v in values):
                    rows.append(list(values))
                    if len(rows) > MAX_BATCH_ROWS + 1:
                        raise too_many
        finally:
            wb.close()
    else:
        head = raw[:4096]
        binary = sum(b < 9 or 13 < b < 32 for b in head) > 8
        if b"\x00" in head or head.lstrip().startswith(b"%PDF") or binary:
            raise HTTPException(status_code=422, detail=f"{sf.name} is not a CSV or Excel (.xlsx) file")
        try:
            decoded = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            decoded = raw.decode("cp1252", errors="replace")
        try:
            dialect: Any = csv.Sniffer().sniff(decoded[:20000], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        for values in csv.reader(io.StringIO(decoded, newline=""), dialect):
            if any(v.strip() for v in values):
                rows.append(values)
                if len(rows) > MAX_BATCH_ROWS + 1:
                    raise too_many
    if not rows:
        raise HTTPException(status_code=422, detail=f"{sf.name} has no rows")
    columns = _headers(rows[0])
    out: list[dict[str, str]] = []
    for values in rows[1:]:
        cells = [_cell_text(v) for v in values]
        out.append({c: (cells[i] if i < len(cells) else "") for i, c in enumerate(columns)})
    return columns, out


@router.post("/batch-preview")
def batch_preview(req: BatchPreviewRequest):
    """Columns, the first rows and the row count of a CSV / XLSX batch file (for the template UI)."""
    columns, rows = load_batch_rows(req.file_id)
    return {"columns": columns, "rows": rows[: req.rows], "total": len(rows), "max_rows": MAX_BATCH_ROWS}


def _soffice_or_none() -> str | None:
    return pdfutil.find_binary(settings.soffice_bin, "soffice", "libreoffice")


def _image_for(tpl, spec: dict, tmp: Path):  # noqa: ANN001
    from docx.shared import Mm
    from docxtpl import InlineImage

    fid = spec.get("__image__")
    if not isinstance(fid, str):
        raise HTTPException(status_code=422, detail="__image__ must be an uploaded image file id")
    sf = store.get(fid)
    try:
        with Image.open(sf.fs_path) as im:
            fmt = (im.format or "").upper()
            if fmt in ("PNG", "JPEG", "GIF", "BMP"):
                path = sf.fs_path
            else:
                path = tmp / f"{uuid.uuid4().hex}.png"
                (im.convert("RGBA") if im.mode not in ("RGB", "L") else im).save(path, "PNG")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"{sf.name} is not a readable image") from e

    def mm(key: str) -> Any:
        v = spec.get(key)
        if v is None:
            return None
        try:
            f = float(v)
        except (TypeError, ValueError) as e:
            raise HTTPException(status_code=422, detail=f"{key} must be a number of millimetres") from e
        if not 1 <= f <= 1000:
            raise HTTPException(status_code=422, detail=f"{key} must be between 1 and 1000 mm")
        return Mm(f)

    return InlineImage(tpl, str(path), width=mm("width_mm"), height=mm("height_mm"))


def build_context(tpl, value: Any, tmp: Path, depth: int = 0) -> Any:  # noqa: ANN001
    """Turn the JSON data into a docxtpl context: ``{"__image__": id}`` objects become InlineImages."""
    if depth > 30:
        raise HTTPException(status_code=422, detail="data is nested too deeply")
    if isinstance(value, dict):
        if "__image__" in value:
            return _image_for(tpl, value, tmp)
        return {str(k): build_context(tpl, v, tmp, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [build_context(tpl, v, tmp, depth + 1) for v in value]
    return value


def render_docx(template: bytes, data: dict[str, Any], out_path: Path) -> list[str]:
    """Render one document with docxtpl into ``out_path``; returns the placeholders missing from ``data``."""
    from docxtpl import DocxTemplate

    env = _jinja_env()
    with tempfile.TemporaryDirectory(prefix="folio-docxtpl-") as tmp:
        tmp_p = Path(tmp)
        src = tmp_p / "template.docx"
        src.write_bytes(template)
        tpl = DocxTemplate(str(src))
        try:
            used = tpl.get_undeclared_template_variables(jinja_env=env)
            tpl = DocxTemplate(str(src))  # fresh copy: the scan above patches the XML in place
            context = build_context(tpl, data, tmp_p)
            with _RenderGuard():
                tpl.render(context, jinja_env=env, autoescape=True)
        except HTTPException:
            raise
        except TemplateBudgetError as e:
            raise HTTPException(status_code=422, detail=_budget_message(e)) from e
        except Exception as e:  # noqa: BLE001 - jinja/docx raise many error types
            raise HTTPException(status_code=422, detail=f"Could not render the Word template: {_jinja_error(e)}") from e
        tpl.save(str(out_path))
    return sorted(n for n in used if n not in data)


_SIMPLE_FIELD = re.compile(r"\{([^{}]{1,80})\}")
_OUTPUT_EXT = re.compile(r"\.(pdf|docx|zip)$", re.IGNORECASE)


def _render_name(pattern: str | None, data: dict[str, Any], default: str) -> str:
    """File name (without extension) for one batch item.

    ``{last}_{first}.pdf`` style patterns substitute column / data values by name (case-insensitive;
    an unknown name becomes empty). Patterns with ``{{ }}`` or ``{% %}`` are Jinja templates. The
    result is sanitised: path separators and control characters cannot escape the output name.
    """
    if not pattern:
        return default
    if "{{" not in pattern and "{%" not in pattern:
        lookup = {str(k).strip().lower(): v for k, v in data.items()}

        def sub(m: re.Match) -> str:
            v = lookup.get(m.group(1).strip().lower())
            return "" if v is None or isinstance(v, (dict, list)) else _cell_text(v)

        name = _SIMPLE_FIELD.sub(sub, pattern)
        name = _OUTPUT_EXT.sub("", re.sub(r"\s+", " ", name).strip()).replace("/", "-").replace("\\", "-")
        name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip(" .")
        return _finish_name(sanitize_filename(name, default), default) if name.strip("_- ") else default
    try:
        compiled = _jinja_env().from_string(pattern)
        with _RenderGuard(seconds=2.0, lines=200_000):
            name = compiled.render(**{k: v for k, v in data.items() if isinstance(k, str)})
    except TemplateBudgetError as e:
        raise HTTPException(status_code=422, detail=f"filename_pattern: {_budget_message(e)}") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"filename_pattern: {_jinja_error(e)}") from e
    name = _OUTPUT_EXT.sub("", re.sub(r"\s+", " ", name).strip()).replace("/", "-").replace("\\", "-")
    return _finish_name(sanitize_filename(name, default), default) if name else default


# Device names Windows refuses as a file stem (with any extension), e.g. ``CON.pdf`` or ``com1.tar``.
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.I)


def _finish_name(name: str, default: str) -> str:
    """Tidy a sanitised output stem: no leading/trailing separators or dots (``-..-boot`` -> ``boot``)
    and never a Windows reserved device name (``CON`` -> ``CON_``), so zips extract on Windows."""
    name = re.sub(r"^[\s._-]+|[\s._-]+$", "", name)
    if not name:
        return default
    if _WINDOWS_RESERVED.match(name):
        head, dot, rest = name.partition(".")
        name = f"{head}_{dot}{rest}"
    return name


def _template_source(
    req: GenerateRequest, db: Session, owner: str, principal: Principal | None = None
) -> tuple[str, bytes]:
    if req.template_id:
        kind, name, data = resolve_template(db, owner, req.template_id, principal)
        if kind != "docx":
            raise HTTPException(
                status_code=400, detail="This is a PDF template: use /api/create/from-template to fill it"
            )
        return name, data
    fid = req.template_docx_file_id or req.file_id
    if not fid:
        raise HTTPException(status_code=400, detail="Provide template_docx_file_id (an uploaded .docx) or template_id")
    sf = store.get(fid)
    if _sniff_template(sf) != "docx":
        raise HTTPException(status_code=400, detail=f"{sf.name} is not a Word (.docx) template")
    return Path(sf.name).stem, sf.fs_path.read_bytes()


def _pdf_form_batch(
    name: str, template: bytes, items: list[dict[str, Any]], req: GenerateRequest
) -> ToolResult | JobOut:
    """Fill a PDF form once per batch item (fields matched by name); a ZIP or one merged PDF."""
    stem = Path(name).stem or "document"

    def work(progress: ProgressFn) -> ToolResult:
        files: list[StoredFile] = []
        used: set[str] = set()
        unknown: set[str] = set()
        filled_total = 0
        warnings: list[str] = []
        merged = pymupdf.open() if req.pdf_output == "merged" else None
        toc: list[list[Any]] = []
        try:
            for n, data in enumerate(items, start=1):
                progress((n - 1) / max(1, len(items)), f"Filling document {n} of {len(items)}")
                default = f"{stem}-{n:03d}" if len(items) > 1 else stem
                fname = _render_name(req.filename_pattern, data, default)
                candidate, k = fname, 2
                while candidate.lower() in used:
                    candidate = f"{fname}-{k}"
                    k += 1
                used.add(candidate.lower())
                doc = pymupdf.open("pdf", template)
                try:
                    values = {
                        str(key): v for key, v in data.items() if v is not None and not isinstance(v, (dict, list))
                    }
                    filled, missing, _w = fill_values(doc, values) if values else (0, [], [])
                    filled_total += filled
                    unknown.update(missing)
                    if req.flatten or merged is not None:
                        doc.bake(annots=False, widgets=True)
                    _set_metadata(doc, candidate)
                    if merged is not None:
                        toc.append([1, candidate, merged.page_count + 1])
                        merged.insert_pdf(doc)
                    else:
                        files.append(save_doc(doc, f"{candidate}.pdf"))
                finally:
                    doc.close()
            if unknown:
                warnings.append("Columns with no matching form field: " + ", ".join(sorted(unknown)[:30]))
            if merged is not None:
                merged.set_toc(toc)
                _set_metadata(merged, f"{stem} (merged)")
                out = save_doc(merged, sanitize_filename(f"{stem}-merged.pdf", "merged.pdf"))
                outputs = [file_out(out, merged.page_count)]
            else:
                outputs = [file_out(f) for f in files]
                if len(files) > 1:
                    outputs.append(file_out(_zip(f"{stem}-documents.zip", files)))
        finally:
            if merged is not None:
                merged.close()
        data_out = {
            "documents": len(items),
            "template": stem,
            "kind": "pdf",
            "filled_fields": filled_total,
            "unknown_columns": sorted(unknown),
            "merged": req.pdf_output == "merged",
            "names": sorted(used),
        }
        return ToolResult(outputs=outputs, data=data_out, warnings=warnings)

    if len(items) > SYNC_BATCH:
        return jobs.submit(work)
    return work(lambda _frac, _msg="": None)


@router.post("/generate")
def generate_document(
    req: GenerateRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    ensure_template_schema(db)
    pdf_template: tuple[str, bytes] | None = None
    if req.template_id:
        kind, tname, tdata = resolve_template(db, principal.subject, req.template_id, principal)
        if kind == "pdf":
            pdf_template = (tname, tdata)
    elif req.template_docx_file_id or req.file_id:
        sf = store.get(req.template_docx_file_id or req.file_id)
        if _sniff_template(sf) == "pdf":
            pdf_template = (sf.name, sf.fs_path.read_bytes())
    if pdf_template is None:
        stem, template = _template_source(req, db, principal.subject, principal)
    base = _parse_json(req.data, "data") or {}
    if not isinstance(base, dict):
        raise HTTPException(status_code=422, detail="data must be a JSON object")
    batch = _parse_json(req.batch, "batch")
    if batch is not None and not isinstance(batch, list):
        raise HTTPException(status_code=422, detail="batch must be a JSON array of objects")
    if req.batch_file_id:
        _columns, file_rows = load_batch_rows(req.batch_file_id)
        if not file_rows:
            raise HTTPException(status_code=422, detail="The batch file has a header row but no data rows")
        batch = [*(batch or []), *file_rows]
    items: list[dict[str, Any]] = []
    for n, item in enumerate(batch or [None]):
        if item is not None and not isinstance(item, dict):
            raise HTTPException(status_code=422, detail=f"batch item {n + 1} is not an object")
        items.append({**base, **(item or {})})
    if pdf_template is not None:
        probe = pymupdf.open("pdf", pdf_template[1])
        try:
            has_fields = any(True for page in probe for _w in page.widgets())
        finally:
            probe.close()
        if not has_fields:
            raise HTTPException(
                status_code=400,
                detail="This PDF has no form fields to fill; use a PDF form or a Word (.docx) template",
            )
        if len(items) > MAX_BATCH_ROWS:
            raise HTTPException(status_code=422, detail=f"A batch can hold at most {MAX_BATCH_ROWS} documents")
        return _pdf_form_batch(pdf_template[0], pdf_template[1], items, req)
    if len(items) > MAX_BATCH:
        raise HTTPException(status_code=422, detail=f"A Word batch can hold at most {MAX_BATCH} documents")

    want_pdf = req.output in ("pdf", "both")
    soffice = _soffice_or_none() if want_pdf else None
    with tempfile.TemporaryDirectory(prefix="folio-docxtpl-") as tmp:  # fail fast on template syntax errors
        check = Path(tmp) / "template.docx"
        check.write_bytes(template)
        docx_placeholders(check)
    docx_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    def work(progress: ProgressFn) -> ToolResult:
        docx_files: list[StoredFile] = []
        missing: set[str] = set()
        used_names: set[str] = set()
        steps = len(items) * (2 if soffice else 1)
        for n, data in enumerate(items, start=1):
            progress((n - 1) / steps, f"Rendering document {n} of {len(items)}")
            default = f"{stem}-{n:03d}" if len(items) > 1 else stem
            name = _render_name(req.filename_pattern, data, default)
            candidate, k = name, 2
            while candidate.lower() in used_names:
                candidate = f"{name}-{k}"
                k += 1
            used_names.add(candidate.lower())
            file_id, path = store.output_path(f"{candidate}.docx")
            missing.update(render_docx(template, data, path))
            docx_files.append(store.register_output(file_id, path, docx_type))

        warnings: list[str] = []
        if missing:
            warnings.append("No value given for: " + ", ".join(sorted(missing)[:30]) + " (rendered empty)")
        data_out: dict[str, Any] = {"documents": len(items), "template": stem, "missing_values": sorted(missing)}
        files: list[StoredFile] = docx_files
        if want_pdf and not soffice:
            warnings.append(
                "PDF output needs LibreOffice, which is not installed (set FOLIO_SOFFICE_BIN or use the Docker "
                "image), so the Word documents are returned instead."
            )
        if soffice:
            from .convert import office_to_pdf_file

            pdfs: list[StoredFile] = []
            for n, sf in enumerate(docx_files):
                progress((len(items) + n) / steps, f"Converting {sf.name} to PDF")
                pdfs.append(office_to_pdf_file(sf.file_id))
            files = pdfs + (docx_files if req.output == "both" else [])
        data_out["pdf"] = bool(soffice)
        if len(files) > 1:
            files = files + [_zip(f"{stem}-documents.zip", files)]
        return ToolResult(outputs=[file_out(f) for f in files], data=data_out, warnings=warnings)

    if soffice or len(items) > SYNC_BATCH:
        return jobs.submit(work)  # LibreOffice and big batches run in the background
    return work(lambda _frac, _msg="": None)


# =============================================================================================
# PostScript / EPS / XPS
# =============================================================================================

EPS_BINARY_MAGIC = b"\xc5\xd0\xd3\xc6"


def ghostscript_or_none() -> str | None:
    if create_settings.gs_bin:
        return (
            create_settings.gs_bin
            if Path(create_settings.gs_bin).exists() or shutil.which(create_settings.gs_bin)
            else None
        )
    for c in ("gs", "gswin64c", "gswin32c"):
        found = shutil.which(c)
        if found:
            return found
    return None


def gxps_or_none() -> str | None:
    if create_settings.gxps_bin:
        return (
            create_settings.gxps_bin
            if Path(create_settings.gxps_bin).exists() or shutil.which(create_settings.gxps_bin)
            else None
        )
    for c in ("gxps", "gxpswin64", "gxpswin32"):
        found = shutil.which(c)
        if found:
            return found
    return None


def sniff_ps(path: Path) -> str | None:
    """'eps', 'ps', 'xps' or None from the file's first bytes."""
    with path.open("rb") as f:
        head = f.read(2048)
    if head.startswith(EPS_BINARY_MAGIC):
        return "eps"
    stripped = head.lstrip(b"\x04\r\n\t ")  # Windows printer drivers sometimes prefix ^D or blank lines
    if stripped.startswith(b"\x1b%-12345X"):  # PJL header in front of PostScript
        return "ps" if b"%!PS" in head else None
    if stripped.startswith(b"%!"):
        first = stripped.split(b"\n", 1)[0]
        return "eps" if b"EPSF" in first else "ps"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as zf:
                names = {n.lower() for n in zf.namelist()}
        except zipfile.BadZipFile:
            return None
        if any(n.endswith((".fdseq", ".fdoc", ".fpage")) for n in names):
            return "xps"
    return None


class PostScriptRequest(BaseModel):
    file_id: str
    paper: Literal["auto", "A4", "Letter", "Legal", "A3", "A5", "Tabloid"] = "auto"
    eps_crop: bool = True
    fit_to_page: bool = True


def _gs_convert(gs: str, src: Path, dst: Path, kind: str, req: PostScriptRequest) -> None:
    cmd = [
        gs,
        "-dSAFER",
        "-dBATCH",
        "-dNOPAUSE",
        "-dQUIET",
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.7",
        "-dAutoRotatePages=/PageByPage",
        "-dPDFSETTINGS=/default",
    ]
    if kind == "eps" and req.eps_crop:
        cmd.append("-dEPSCrop")
    if req.paper != "auto":
        cmd += [f"-sPAPERSIZE={GS_PAPER[req.paper.lower()]}", "-dFIXEDMEDIA"]
        if req.fit_to_page:
            cmd.append("-dPDFFitPage")
    cmd += [f"-sOutputFile={dst}", str(src)]
    cp = pdfutil.run(cmd, timeout=600)
    if cp.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        msg = (cp.stderr or cp.stdout or "").strip()[-600:]
        raise HTTPException(status_code=422, detail=f"Ghostscript could not convert the file: {msg or 'no output'}")


@router.post("/postscript")
def postscript_to_pdf(req: PostScriptRequest):
    sf = store.get(req.file_id)
    kind = sniff_ps(sf.fs_path)
    if kind is None:
        raise HTTPException(status_code=400, detail=f"{sf.name} is not a PostScript (.ps), EPS or XPS file")
    if kind == "xps":
        return xps_to_pdf(XpsRequest(file_id=req.file_id))
    gs = ghostscript_or_none()
    if not gs:
        raise HTTPException(
            status_code=501,
            detail=(
                "PostScript and EPS conversion requires Ghostscript; install it and set FOLIO_GS_BIN "
                "(or use the Docker image)."
            ),
        )

    def work(progress: ProgressFn) -> ToolResult:
        progress(0.1, f"Ghostscript: {sf.name}")
        out_id, out_path = store.output_path(with_suffix(sf.name, "", new_ext=".pdf"))
        with tempfile.TemporaryDirectory(prefix="folio-gs-") as tmp:
            src = Path(tmp) / ("input.eps" if kind == "eps" else "input.ps")
            shutil.copyfile(sf.fs_path, src)
            _gs_convert(gs, src, out_path, kind, req)
        out = store.register_output(out_id, out_path, "application/pdf")
        return ToolResult(
            outputs=[file_out(out)],
            data={"input": kind, "engine": "ghostscript", "eps_crop": req.eps_crop and kind == "eps"},
        )

    return jobs.submit(work)


class XpsRequest(BaseModel):
    file_id: str


def xps_with_mupdf(path: Path) -> pymupdf.Document:
    """Convert XPS/OXPS with MuPDF's interpreter, carrying over the outline and links."""
    src = pymupdf.open(str(path), filetype="xps")
    try:
        if src.page_count == 0:
            raise ValueError("no pages")
        pdf = pymupdf.open("pdf", src.convert_to_pdf())
        toc = src.get_toc(simple=False)
        if toc:
            pdf.set_toc([[t[0], t[1], t[2]] for t in toc if 1 <= t[2] <= pdf.page_count], collapse=1)
        for pno in range(src.page_count):
            for link in src[pno].get_links():
                link = {k: v for k, v in link.items() if k != "xref"}
                if link.get("kind") in (pymupdf.LINK_URI, pymupdf.LINK_GOTO):
                    try:
                        pdf[pno].insert_link(link)
                    except Exception:  # noqa: BLE001 - skip links MuPDF cannot express in PDF
                        pass
        return pdf
    finally:
        src.close()


@router.post("/xps", response_model=ToolResult)
def xps_to_pdf(req: XpsRequest):
    sf = store.get(req.file_id)
    if sniff_ps(sf.fs_path) != "xps" and Path(sf.name).suffix.lower() not in (".xps", ".oxps"):
        raise HTTPException(status_code=400, detail=f"{sf.name} is not an XPS or OpenXPS document")
    name = with_suffix(sf.name, "", new_ext=".pdf")
    try:
        doc = xps_with_mupdf(sf.fs_path)
    except Exception as e:  # noqa: BLE001
        gxps = gxps_or_none()
        if not gxps:
            raise HTTPException(
                status_code=422 if sniff_ps(sf.fs_path) == "xps" else 501,
                detail=f"The XPS file could not be read ({e}). GhostXPS (gxps) can convert files MuPDF cannot; "
                "install it and set FOLIO_GXPS_BIN.",
            ) from e
        out_id, out_path = store.output_path(name)
        cp = pdfutil.run(
            [gxps, "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite", f"-sOutputFile={out_path}", str(sf.fs_path)]
        )
        if cp.returncode != 0 or not out_path.exists():
            raise HTTPException(
                status_code=422, detail=f"GhostXPS could not convert the file: {(cp.stderr or '')[-400:]}"
            ) from e
        out = store.register_output(out_id, out_path, "application/pdf")
        return ToolResult(outputs=[file_out(out)], data={"input": "xps", "engine": "gxps"})
    try:
        _set_metadata(doc, Path(sf.name).stem)
        out = save_doc(doc, name)
        pages = doc.page_count
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out, pages)], data={"input": "xps", "engine": "mupdf", "pages": pages})


# =============================================================================================
# Web capture
# =============================================================================================

USER_AGENT = "FolioPDF-WebCapture/1.0"
ROBOTS_AGENT = "FolioPDF"
_REDIRECTS = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5
HTML_TYPES = ("text/html", "application/xhtml+xml")


def allow_local() -> bool:
    """``FOLIO_WEB_CAPTURE_ALLOW_LOCAL=1`` lets the crawler reach loopback/private hosts (off by default)."""
    env = os.environ.get("FOLIO_WEB_CAPTURE_ALLOW_LOCAL", "").strip().lower()
    return create_settings.web_capture_allow_local or env in ("1", "true", "yes", "on")


def is_public_ip(ip: str) -> bool:
    """True for globally routable unicast addresses (mirrors ``routers.files.is_public_address``).

    ``is_global`` also rules out ranges ``is_private`` misses, notably carrier-grade NAT 100.64.0.0/10
    (home of some cloud metadata endpoints such as 100.100.100.200).
    """
    try:
        addr = ipaddress.ip_address(ip.split("%")[0].strip("[]"))
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        elif addr.sixtofour is not None:
            addr = addr.sixtofour
        elif addr.teredo is not None:
            addr = addr.teredo[1]
    return addr.is_global and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or (isinstance(addr, ipaddress.IPv6Address) and addr.is_site_local)
    )


class FetchError(Exception):
    """A URL could not (or must not) be fetched; ``reason`` is user-facing."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def vet_url(raw: str, local_ok: bool) -> tuple[httpx.URL, str]:
    """Validate ``raw`` for server-side fetching. Returns (URL, IP to connect to). Raises FetchError."""
    try:
        url = httpx.URL(raw.strip())
    except Exception as e:  # noqa: BLE001 - httpx raises several error types
        raise FetchError("invalid URL") from e
    if url.scheme not in ("http", "https") or not url.host:
        raise FetchError("only http:// and https:// URLs can be captured")
    if url.userinfo:
        raise FetchError("URLs with credentials are not allowed")
    host = url.host.strip("[]")
    try:
        ipaddress.ip_address(host)
        ips = [host]
    except ValueError:
        low = host.lower()
        if not local_ok and (low == "localhost" or low.endswith((".localhost", ".local", ".internal"))):
            raise FetchError("URLs pointing at local or private hosts are not allowed") from None
        try:
            infos = socket.getaddrinfo(
                host, url.port or (443 if url.scheme == "https" else 80), type=socket.SOCK_STREAM
            )
        except OSError as e:
            raise FetchError(f"could not resolve {host}") from e
        ips = sorted({str(i[4][0]) for i in infos})
    if not ips:
        raise FetchError(f"could not resolve {host}")
    if not local_ok and not all(is_public_ip(ip) for ip in ips):
        raise FetchError("URLs pointing at local or private hosts are not allowed")
    return url, ips[0]


@dataclass
class FetchResult:
    url: str
    status: int
    content_type: str
    data: bytes


class SafeFetcher:
    """httpx GETs where every redirect hop is vetted and the connection is pinned to the vetted IP."""

    def __init__(
        self, local_ok: bool | None = None, timeout: float | None = None, total_bytes: int | None = None
    ) -> None:
        self.local_ok = local_ok if local_ok is not None else allow_local()
        self.timeout = timeout or create_settings.web_capture_timeout
        self.total_left = total_bytes or create_settings.web_capture_total_bytes
        self.deadline: float | None = None  # optional overall time.monotonic() deadline for every get()
        self._client: httpx.Client | None = None

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout, follow_redirects=False, trust_env=False)
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def get(self, raw: str, max_bytes: int, accept: str = "*/*", deadline: float | None = None) -> FetchResult:
        """GET ``raw``. ``deadline`` (time.monotonic) bounds the whole fetch, including slow-drip bodies:
        httpx's own timeout only limits the gap between reads."""
        current = raw
        deadline = deadline if deadline is not None else self.deadline
        for _hop in range(MAX_REDIRECTS + 1):
            if deadline is not None and time.monotonic() > deadline:
                raise FetchError("timed out")
            url, ip = vet_url(current, self.local_ok)
            target = url.copy_with(host=ip)
            headers = {"Host": url.netloc.decode("ascii"), "User-Agent": USER_AGENT, "Accept": accept}
            try:
                with self._http().stream("GET", target, headers=headers, extensions={"sni_hostname": url.host}) as r:
                    if r.status_code in _REDIRECTS and r.headers.get("location"):
                        current = str(url.join(r.headers["location"]))
                        continue
                    ctype = r.headers.get("content-type", "")
                    length = r.headers.get("content-length")
                    if length and length.isdigit() and int(length) > max_bytes:
                        raise FetchError(f"larger than {max_bytes // (1024 * 1024)} MB")
                    buf = bytearray()
                    if r.status_code < 400:
                        for chunk in r.iter_bytes():
                            buf += chunk
                            if deadline is not None and time.monotonic() > deadline:
                                raise FetchError("timed out")
                            if len(buf) > max_bytes:
                                raise FetchError(f"larger than {max_bytes // (1024 * 1024)} MB")
                    self.total_left -= len(buf)
                    if self.total_left < 0:
                        raise FetchError("the capture reached its total download limit")
                    return FetchResult(str(url), r.status_code, ctype, bytes(buf))
            except httpx.TimeoutException as e:
                raise FetchError("timed out") from e
            except httpx.HTTPError as e:
                raise FetchError(f"could not connect ({e.__class__.__name__})") from e
        raise FetchError("too many redirects")


# ---- links & scope ---------------------------------------------------------------------------


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.base: str | None = None
        self.title_parts: list[str] = []
        self.links: list[str] = []
        self.nofollow = False
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "base" and a.get("href") and self.base is None:
            self.base = a["href"].strip()
        elif tag in ("a", "area") and a.get("href"):
            if "nofollow" not in a.get("rel", "").lower().split():
                self.links.append(a["href"].strip())
        elif tag == "title":
            self._in_title = True
        elif tag == "meta" and a.get("name", "").lower() == "robots" and "nofollow" in a.get("content", "").lower():
            self.nofollow = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)


def normalize_url(url: str) -> str:
    """Canonical form used to recognise the same page: no fragment, lower-case host, no default port."""
    url, _frag = urldefrag(url.strip())
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    port = p.port
    netloc = host if port is None or (p.scheme, port) in (("http", 80), ("https", 443)) else f"{host}:{port}"
    return urlunsplit((p.scheme.lower(), netloc, p.path or "/", p.query, ""))


def extract_links(html_src: str, page_url: str) -> tuple[str, list[str], bool]:
    """(title, absolute de-duplicated http(s) links in document order, nofollow) of an HTML page."""
    parser = _PageParser()
    try:
        parser.feed(html_src)
        parser.close()
    except Exception:  # noqa: BLE001 - HTMLParser is lenient but be safe on junk
        pass
    base = urljoin(page_url, parser.base) if parser.base else page_url
    seen: set[str] = set()
    links: list[str] = []
    for href in parser.links:
        if href.lower().startswith(("javascript:", "mailto:", "tel:", "data:", "#")):
            continue
        try:
            absolute = urljoin(base, href)
        except ValueError:
            continue
        if urlsplit(absolute).scheme not in ("http", "https"):
            continue
        norm = normalize_url(absolute)
        if norm not in seen:
            seen.add(norm)
            links.append(norm)
    title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()
    return title, links, parser.nofollow


def _site(host: str) -> str:
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


def _patterns(value: list[str] | str | None) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, list) else re.split(r"[\n,]+", value)
    return [s.strip() for s in items if s and s.strip()]


def pattern_match(url: str, pattern: str) -> bool:
    """``re:<regex>``, a glob with ``*``/``?``, or a plain substring."""
    if pattern.startswith("re:"):
        try:
            return re.search(pattern[3:], url) is not None
        except re.error:
            return False
    if any(c in pattern for c in "*?["):
        return fnmatch.fnmatchcase(url, pattern) or fnmatch.fnmatchcase(urlsplit(url).path, pattern)
    return pattern in url


def in_scope(url: str, start: str, same_domain_only: bool, include: list[str], exclude: list[str]) -> str | None:
    """None when ``url`` may be captured, else the reason it is skipped."""
    if same_domain_only and _site(urlsplit(url).hostname or "") != _site(urlsplit(start).hostname or ""):
        return "outside the start site"
    if include and not any(pattern_match(url, p) for p in include):
        return "not matched by include patterns"
    if exclude and any(pattern_match(url, p) for p in exclude):
        return "matched an exclude pattern"
    path = urlsplit(url).path.lower()
    if re.search(
        r"\.(pdf|zip|gz|tgz|rar|7z|exe|dmg|msi|iso|png|jpe?g|gif|webp|svg|mp[34]|mov|avi|woff2?|ttf|css|js|json|xml)$",
        path,
    ):
        return "not an HTML page"
    return None


class RobotsCache:
    """robots.txt per origin, fetched with the same SSRF rules. Unreachable robots.txt = allowed."""

    def __init__(self, fetcher: SafeFetcher) -> None:
        self.fetcher = fetcher
        self._cache: dict[str, RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        p = urlsplit(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self._cache:
            rp: RobotFileParser | None = RobotFileParser()
            try:
                res = self.fetcher.get(origin + "/robots.txt", 512 * 1024, accept="text/plain,*/*")
                if res.status in (401, 403):
                    rp.disallow_all = True  # type: ignore[union-attr]
                elif res.status >= 400:
                    rp = None
                else:
                    rp.parse(res.data.decode("utf-8", errors="replace").splitlines())  # type: ignore[union-attr]
            except FetchError:
                rp = None
            self._cache[origin] = rp
        rp = self._cache[origin]
        return True if rp is None else rp.can_fetch(ROBOTS_AGENT, url)


def _decode_html(data: bytes, content_type: str) -> str:
    m = re.search(r"charset=([\w.-]+)", content_type or "", re.I)
    enc = m.group(1) if m else None
    if not enc:
        meta = re.search(rb"<meta[^>]+charset=[\"']?([\w.-]+)", data[:4096], re.I)
        enc = meta.group(1).decode("ascii", "ignore") if meta else "utf-8"
    try:
        return data.decode(enc, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


@dataclass
class CapturedPage:
    url: str
    html: str
    title: str = ""
    depth: int = 0
    links: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)  # URLs that redirected here
    first_page: int = 0
    page_count: int = 0
    rendered: Rendered | None = None


class WebCaptureRequest(BaseModel):
    url: str | None = Field(default=None, max_length=4000)
    file_id: str | None = None  # an uploaded HTML file (rendered on its own, links are not followed)
    depth: int = Field(default=0, ge=0, le=3)
    max_pages: int = Field(default=10, ge=1, le=50)
    same_domain_only: bool = True
    include_patterns: list[str] | str | None = None
    exclude_patterns: list[str] | str | None = None
    paper: PaperName = "A4"
    landscape: bool = False
    margins_mm: float = Field(default=12, ge=0, le=50)
    media: Literal["screen", "print"] = "screen"
    preserve_links: bool = True
    add_bookmarks_per_page: bool = True
    header_with_url: bool = False

    @field_validator("include_patterns", "exclude_patterns")
    @classmethod
    def _limit(cls, v):  # noqa: ANN001
        if isinstance(v, list) and len(v) > 50:
            raise ValueError("at most 50 patterns")
        return v


def crawl(
    start: str,
    opts: WebCaptureRequest,
    fetcher: SafeFetcher,
    progress: ProgressFn | None = None,
    deadline: float | None = None,
) -> tuple[list[CapturedPage], list[dict[str, str]]]:
    """Breadth-first crawl from ``start`` up to ``opts.depth`` link hops and ``opts.max_pages`` pages."""
    include, exclude = _patterns(opts.include_patterns), _patterns(opts.exclude_patterns)
    robots = RobotsCache(fetcher)
    start = normalize_url(start)
    queue: deque[tuple[str, int]] = deque([(start, 0)])
    queued = {start}
    pages: list[CapturedPage] = []
    skipped: list[dict[str, str]] = []
    while queue and len(pages) < opts.max_pages:
        if deadline and time.monotonic() > deadline:
            skipped.extend({"url": u, "reason": "time limit reached"} for u, _ in queue)
            break
        url, depth = queue.popleft()
        if progress:
            progress(0.05 + 0.45 * len(pages) / opts.max_pages, f"Fetching {url[:90]}")
        if not robots.allowed(url):
            skipped.append({"url": url, "reason": "blocked by robots.txt"})
            continue
        try:
            res = fetcher.get(
                url, create_settings.web_capture_page_bytes, accept="text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"
            )
        except FetchError as e:
            if url == start:
                raise HTTPException(status_code=400, detail=f"Could not capture {url}: {e.reason}") from e
            skipped.append({"url": url, "reason": e.reason})
            continue
        if res.status >= 400:
            if url == start:
                raise HTTPException(status_code=400, detail=f"The server answered {res.status} for {url}")
            skipped.append({"url": url, "reason": f"HTTP {res.status}"})
            continue
        ctype = res.content_type.split(";", 1)[0].strip().lower()
        if ctype and ctype not in HTML_TYPES:
            if url == start:
                raise HTTPException(status_code=400, detail=f"{url} is not an HTML page ({ctype})")
            skipped.append({"url": url, "reason": f"not HTML ({ctype})"})
            continue
        final = normalize_url(res.url)
        if final != url:
            known = next((p for p in pages if p.url == final), None)
            if known is not None:  # a redirect onto a page we already have: remember the alias for links
                known.aliases.append(url)
                continue
        html_src = _decode_html(res.data, res.content_type)
        title, links, nofollow = extract_links(html_src, res.url)
        page = CapturedPage(url=final, html=html_src, title=title or final, depth=depth, links=links)
        if final != url:
            page.aliases.append(url)
        pages.append(page)
        queued.add(final)
        if depth >= opts.depth or nofollow:
            continue
        for link in links:
            if link in queued:
                continue
            reason = in_scope(link, start, opts.same_domain_only, include, exclude)
            queued.add(link)
            if reason:
                skipped.append({"url": link, "reason": reason})
                continue
            queue.append((link, depth + 1))
    for url, _d in queue:
        skipped.append({"url": url, "reason": "page limit reached"})
    return pages, skipped


def _header(page: pymupdf.Page, url: str, stamp: str, margin: float) -> None:
    """Small grey "URL ... captured <date>" line in the top margin (like Acrobat's web capture header)."""
    fs = 7
    y = max(margin / 2, fs + 2) + fs / 3
    sw = pymupdf.get_text_length(stamp, fontname="helv", fontsize=fs)
    room = page.rect.width - 2 * max(margin, 18) - sw - 12
    text = url
    while text and pymupdf.get_text_length(text, fontname="helv", fontsize=fs) > room:
        text = text[: max(len(text) - 8, 0)]
    if text != url:
        text = text[:-3] + "..."
    x0 = max(margin, 18)
    page.insert_text((x0, y), text, fontname="helv", fontsize=fs, color=(0.4, 0.4, 0.4))
    page.insert_text((page.rect.width - x0 - sw, y), stamp, fontname="helv", fontsize=fs, color=(0.4, 0.4, 0.4))


def assemble_capture(
    pages: list[CapturedPage],
    opts: WebCaptureRequest,
    fetcher: SafeFetcher | None = None,
    progress: ProgressFn | None = None,
    force_fallback: bool = False,
) -> tuple[pymupdf.Document, list[str], dict]:
    """Render every captured page, merge them, add bookmarks/headers and turn cross-page links into GoTo links."""
    width, height = paper_pt(opts.paper, "landscape" if opts.landscape else "portrait")
    margin = opts.margins_mm * MM
    warnings: list[str] = []
    out = pymupdf.open()
    toc: list[list] = []
    engines: set[str] = set()
    for n, cap in enumerate(pages):
        if progress:
            progress(0.5 + 0.4 * n / max(len(pages), 1), f"Rendering {cap.url[:90]}")
        base = cap.url if cap.url.startswith(("http://", "https://")) else None
        r = render_html(
            cap.html, base, width, height, margin, media=opts.media, fetcher=fetcher, force_fallback=force_fallback
        )
        engines.add(r.engine)
        cap.rendered = r
        cap.first_page = out.page_count
        with pymupdf.open("pdf", r.pdf) as d:
            cap.page_count = d.page_count
            out.insert_pdf(d, links=opts.preserve_links, annots=True)
        if opts.add_bookmarks_per_page:
            toc.append([1, cap.title[:200] or cap.url, cap.first_page + 1])
            toc.extend([lvl + 1, t, cap.first_page + p] for lvl, t, p in r.toc if 1 <= p <= cap.page_count and lvl < 6)
    if "story" in engines:
        warnings.append(
            "WeasyPrint is not available, so pages were rendered with the built-in HTML engine "
            "(simplified layout, no stylesheets or images). Use the Docker image for full-fidelity captures."
        )

    rewritten = 0
    if opts.preserve_links:
        by_url = {alias: cap for cap in pages for alias in cap.aliases}
        by_url.update({cap.url: cap for cap in pages})
        for page in out:
            for link in page.get_links():
                if link.get("kind") != pymupdf.LINK_URI or not link.get("uri"):
                    continue
                target, frag = urldefrag(link["uri"])
                try:
                    cap = by_url.get(normalize_url(target))
                except ValueError:
                    cap = None
                if cap is None:
                    continue
                pidx, y = (cap.rendered.anchors.get(frag) if cap.rendered and frag else None) or (0, 0.0)
                new = {
                    "kind": pymupdf.LINK_GOTO,
                    "from": link["from"],
                    "page": cap.first_page + min(pidx, max(cap.page_count - 1, 0)),
                    "to": pymupdf.Point(0, max(y - 6, 0)),
                    "zoom": 0,
                }
                page.delete_link(link)
                page.insert_link(new)
                rewritten += 1
    else:
        for page in out:
            for link in page.get_links():
                page.delete_link(link)

    if opts.header_with_url:
        stamp = "Captured " + datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        for cap in pages:
            for pno in range(cap.first_page, cap.first_page + cap.page_count):
                _header(out[pno], cap.url, stamp, margin)
    if toc:
        out.set_toc(_normalize_toc(toc), collapse=1)
    first = pages[0] if pages else None
    _set_metadata(
        out, first.title if first else "Web capture", f"Web capture of {first.url}" if first else "", "web capture"
    )
    info = {"engine": sorted(engines), "links_rewritten": rewritten}
    return out, warnings, info


@router.post("/web-capture", response_model=JobOut)
def web_capture(req: WebCaptureRequest):
    if not req.url and not req.file_id:
        raise HTTPException(status_code=400, detail="Provide the url to capture (or an uploaded HTML file)")
    local_ok = allow_local()
    start: str | None = None
    if req.url:
        raw = req.url.strip()
        if "://" not in raw:
            raw = "https://" + raw
        try:
            vet_url(raw, local_ok)
        except FetchError as e:
            raise HTTPException(status_code=400, detail=f"Cannot capture this URL: {e.reason}") from e
        start = raw
    elif req.file_id:
        store.get(req.file_id)

    def work(progress: ProgressFn) -> ToolResult:
        fetcher = SafeFetcher(local_ok=local_ok)
        deadline = time.monotonic() + create_settings.web_capture_budget_seconds
        fetcher.deadline = deadline
        try:
            if start:
                pages, skipped = crawl(start, req, fetcher, progress, deadline)
            else:
                sf = store.get(req.file_id or "")
                html_src = sf.fs_path.read_bytes().decode("utf-8", errors="replace")
                title, links, _ = extract_links(html_src, "about:blank")
                pages, skipped = (
                    [CapturedPage(url=sf.name, html=html_src, title=title or Path(sf.name).stem, links=links)],
                    [],
                )
            doc, warnings, info = assemble_capture(pages, req, fetcher, progress)
        finally:
            fetcher.close()
        progress(0.95, "Saving")
        host = urlsplit(pages[0].url).hostname if start else None
        name = (host.replace(".", "-") if host else Path(pages[0].url).stem) + ".pdf"
        out = save_doc(doc, sanitize_filename(name, "web-capture.pdf"))
        total = doc.page_count
        doc.close()
        if skipped:
            warnings.append(f"{len(skipped)} linked URL(s) were not captured (see skipped).")
        data = {
            "start_url": start or pages[0].url,
            "captured": len(pages),
            "page_count": total,
            "pages": [
                {
                    "url": p.url,
                    "title": p.title,
                    "depth": p.depth,
                    "first_page": p.first_page + 1,
                    "pages": p.page_count,
                }
                for p in pages
            ],
            "skipped": skipped[:200],
            **info,
        }
        return ToolResult(outputs=[file_out(out, total)], data=data, warnings=warnings)

    return jobs.submit(work)
