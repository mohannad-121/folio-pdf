"""PDF Portfolios: many files of any type packaged in one PDF, with a cover sheet and a file browser.

A portfolio (PDF 1.7, ISO 32000-1 §12.3.5 "Collections") is an ordinary PDF whose catalog carries a
``/Collection`` dictionary. The files themselves are document-level embedded files: each one is a
``/Filespec`` in the catalog's ``/Names/EmbeddedFiles`` name tree, pointing at an ``/EmbeddedFile``
stream (``/Subtype`` = MIME type, ``/Params`` with ``/Size``, ``/CreationDate``, ``/ModDate`` and
an MD5 ``/CheckSum``).

The ``/Collection`` dictionary tells Acrobat/Reader how to present those files:

* ``/Schema`` - the columns of the file list. Each ``/CollectionField`` has a ``/Subtype``: ``/F``
  (file name), ``/Desc`` (the filespec's description), ``/Size``, ``/ModDate`` and ``/CreationDate``
  are read from the filespec/stream itself; ``/S`` (text), ``/D`` (date) and ``/N`` (number) are
  custom fields whose values live in each filespec's ``/CI`` collection-item dictionary. We add a
  custom ``FileType`` text field ("PDF document", "PNG image", ...).
* ``/View`` - ``/D`` details list, ``/T`` tiles, ``/H`` hidden (the cover is shown, files sit in
  the attachments pane). ``/Sort`` names the schema field(s) to sort by and the direction.
* ``/D`` - the name-tree key of the document to open first; absent means the container's own pages
  (the *cover sheet*) are shown first.
* ``/Folders`` (Adobe Extension Level 3) - a tree of ``/Folder`` dictionaries (``/ID``, ``/Name``,
  ``/Parent``, ``/Child``, ``/Next``; the root also has ``/Free`` ID ranges). A file belongs to a
  folder when its name-tree key is prefixed with ``<ID>``, e.g. ``<3>budget.xlsx``.

The container's pages are the cover sheet that any non-portfolio viewer shows. We generate a styled
cover listing every file with PyMuPDF's HTML ``Story`` engine, or use a PDF the user supplies. All
structural edits go through pikepdf (qpdf), so the cover pages and every embedded file are copied
through untouched.
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import mimetypes
import re
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pikepdf
import pymupdf
from fastapi import APIRouter, HTTPException, Query
from pikepdf import Array, Dictionary, Name, String
from pydantic import BaseModel, Field, field_validator

from ..config import settings
from ..pdfutil import file_out, find_binary, require_pdf, save_doc, with_suffix
from ..schemas import ToolResult
from ..storage import StoredFile, store

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])

# ---- plan metadata (merged into app.plans by routers.register_all) --------------------------

TOOL_TIERS: dict[str, str] = {
    "create-portfolio": "plus",
    "portfolio-details": "plus",
    "extract-portfolio": "plus",
    "portfolio-add": "plus",
    "portfolio-remove": "plus",
    "portfolio-update": "plus",
    "portfolio-view": "plus",
    "portfolio-to-pdf": "plus",
}
TOOL_LABELS: dict[str, str] = {
    "create-portfolio": "Creating PDF Portfolios",
    "portfolio-details": "Browsing a PDF Portfolio",
    "extract-portfolio": "Extracting files from a portfolio",
    "portfolio-add": "Adding files to a portfolio",
    "portfolio-remove": "Removing files from a portfolio",
    "portfolio-update": "Editing portfolio files",
    "portfolio-view": "Portfolio layout and cover",
    "portfolio-to-pdf": "Converting a portfolio to one PDF",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/portfolio/create"): "create-portfolio",
    ("POST", "/api/portfolio/list"): "portfolio-details",
    ("POST", "/api/portfolio/extract"): "extract-portfolio",
    ("POST", "/api/portfolio/add"): "portfolio-add",
    ("POST", "/api/portfolio/remove"): "portfolio-remove",
    ("POST", "/api/portfolio/update"): "portfolio-update",
    ("POST", "/api/portfolio/folders"): "portfolio-update",
    ("POST", "/api/portfolio/view"): "portfolio-view",
    ("POST", "/api/portfolio/convert-to-merged"): "portfolio-to-pdf",
}
MULTI_INPUT_TOOLS: set[str] = {"create-portfolio", "portfolio-add"}
NON_TASK_TOOLS: set[str] = {"portfolio-details"}
FEATURES: dict[str, list[str]] = {
    "plus": ["PDF Portfolios: bundle files of any type in one PDF with a cover sheet, folders and extraction"],
}

View = Literal["details", "tiles", "hidden"]
SortBy = Literal["name", "size", "modified", "type"]
SortOrder = Literal["asc", "desc"]

_VIEW_NAMES = {"details": "/D", "tiles": "/T", "hidden": "/H"}
_VIEW_FROM_NAME = {v: k for k, v in _VIEW_NAMES.items()}
# sort option -> (schema field subtype, our default field key)
_SORT_FIELDS: dict[str, tuple[str, str]] = {
    "name": ("/F", "FileName"),
    "size": ("/Size", "Size"),
    "modified": ("/ModDate", "Modified"),
    "type": ("/S", "FileType"),
}
_PIECE_KEY = "/FolioPDF"  # catalog /PieceInfo entry carrying our private portfolio settings
_MAX_FOLDER_DEPTH = 32
_HEX_ID = re.compile(r"[0-9a-f]{32}")
_FOLDER_KEY = re.compile(r"^<(\d+)>(.*)$", re.S)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_PDF_DATE = re.compile(
    r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?(?:([+\-Z])(\d{2})?'?(\d{2})?'?)?"
)

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".gif", ".pnm", ".pgm", ".ppm", ".jxr", ".jpx", ".jp2",
}
OFFICE_EXTS = {
    ".doc", ".docx", ".docm", ".dot", ".dotx", ".odt", ".ott", ".rtf",
    ".xls", ".xlsx", ".xlsm", ".ods", ".ots",
    ".ppt", ".pptx", ".pptm", ".odp", ".otp", ".odg",
}

# Windows' mimetypes consults the registry, which maps e.g. ``.csv`` to Excel; pin the common types.
_MIME_OVERRIDES = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".xml": "application/xml",
    ".html": "text/html",
    ".htm": "text/html",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".zip": "application/zip",
    ".eml": "message/rfc822",
}

_TYPE_LABELS = {
    ".pdf": "PDF document",
    ".txt": "Text document",
    ".md": "Markdown document",
    ".rtf": "Rich text document",
    ".csv": "CSV data",
    ".tsv": "TSV data",
    ".json": "JSON data",
    ".xml": "XML document",
    ".html": "Web page",
    ".htm": "Web page",
    ".doc": "Word document",
    ".docx": "Word document",
    ".docm": "Word document",
    ".odt": "OpenDocument text",
    ".xls": "Excel workbook",
    ".xlsx": "Excel workbook",
    ".xlsm": "Excel workbook",
    ".ods": "OpenDocument spreadsheet",
    ".ppt": "PowerPoint presentation",
    ".pptx": "PowerPoint presentation",
    ".odp": "OpenDocument presentation",
    ".svg": "SVG drawing",
    ".zip": "ZIP archive",
    ".7z": "7-Zip archive",
    ".eml": "Email message",
    ".msg": "Outlook message",
    ".mp3": "Audio",
    ".wav": "Audio",
    ".mp4": "Video",
    ".mov": "Video",
    ".dwg": "CAD drawing",
    ".dxf": "CAD drawing",
}


# ---- small helpers ---------------------------------------------------------------------------


def safe_name(name: str | None, default: str = "file") -> str:
    """Strip path components and control characters from a member file name (Unicode is kept)."""
    s = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    s = _CONTROL.sub("", s).strip(" .")
    if len(s) > 200:
        stem, ext = Path(s).stem, Path(s).suffix
        s = stem[: 200 - len(ext)] + ext
    return s or default


def norm_folder(path: str | None) -> str:
    """``" /Contracts\\2024/ "`` -> ``"Contracts/2024"``; ``.``/``..`` and empty segments are dropped."""
    if not path:
        return ""
    parts = []
    for seg in re.split(r"[\\/]+", str(path)):
        seg = _CONTROL.sub("", seg).strip()
        if seg and seg not in (".", ".."):
            parts.append(seg[:120])
    if len(parts) > _MAX_FOLDER_DEPTH:
        raise HTTPException(status_code=400, detail=f"Folder path {path!r} is nested too deeply")
    return "/".join(parts)


def guess_mime(name: str, declared: str | None = None) -> str:
    ext = Path(name).suffix.lower()
    guess = _MIME_OVERRIDES.get(ext) or mimetypes.guess_type(name)[0]
    if guess:
        return guess
    if declared and declared != "application/octet-stream":
        return declared
    return "application/octet-stream"


def type_label(name: str, mime: str = "") -> str:
    """Human file-type label for the ``FileType`` column."""
    ext = Path(name).suffix.lower()
    if ext in _TYPE_LABELS:
        return _TYPE_LABELS[ext]
    if ext in IMAGE_EXTS or mime.startswith("image/"):
        return f"{(ext.lstrip('.') or 'image').upper()} image"
    if mime.startswith("text/"):
        return "Text document"
    if mime.startswith("audio/"):
        return "Audio"
    if mime.startswith("video/"):
        return "Video"
    return f"{ext.lstrip('.').upper()} file" if ext else "File"


def human_size(n: int | None) -> str:
    if n is None:
        return ""
    size = float(n)
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} bytes" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} bytes"


def pdf_date(dt: datetime) -> str:
    """A datetime as a PDF date string ``D:YYYYMMDDHHmmSS+HH'mm'``."""
    dt = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    off = dt.utcoffset() or timedelta()
    sign = "-" if off < timedelta() else "+"
    off = abs(off)
    return dt.strftime("D:%Y%m%d%H%M%S") + f"{sign}{off.seconds // 3600:02d}'{(off.seconds // 60) % 60:02d}'"


def parse_pdf_date(value: Any) -> datetime | None:
    """``D:20240131120000+01'00'`` -> aware datetime (None when absent or unparseable)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    m = _PDF_DATE.match(str(value).strip())
    if not m:
        return None
    y, mo, d, h, mi, sec, sign, oh, om = m.groups()
    try:
        tz = UTC
        if sign in ("+", "-"):
            off = timedelta(hours=int(oh or 0), minutes=int(om or 0))
            tz = timezone(-off if sign == "-" else off)
        return datetime(int(y), int(mo or 1), int(d or 1), int(h or 0), int(mi or 0), int(sec or 0), tzinfo=tz)
    except ValueError:
        return None


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _str(v: Any) -> str:
    try:
        return str(v) if v is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _is_pdf_bytes(data: bytes) -> bool:
    """True when the bytes start with a PDF header (``%PDF-``), ignoring leading whitespace."""
    return data[:1024].lstrip().startswith(b"%PDF-")


def _as_list(v: list[str] | str | None) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        # Newlines only: member names may legitimately contain commas ("Smith, John.pdf").
        return [s.strip() for s in v.splitlines() if s.strip()]
    return [s for s in (str(x).strip() for x in v) if s]


def _unique(name: str, taken: set[str]) -> str:
    """``report.pdf`` -> ``report (2).pdf`` until it is not in ``taken`` (case-insensitive)."""
    if name.lower() not in taken:
        return name
    stem, ext = Path(name).stem, Path(name).suffix
    i = 2
    while f"{stem} ({i}){ext}".lower() in taken:
        i += 1
    return f"{stem} ({i}){ext}"


# ---- mapping options ("name: value" lines, JSON-ish dicts or positional lists) ---------------


def resolve_mapping(
    raw: dict[str, str] | list[str] | str | None, names: list[str], what: str, warnings: list[str]
) -> dict[int, str]:
    """Map an option onto member positions.

    Accepts a dict ``{file name: value}``, a list (one value per file, in order) or text: one line
    per file, either ``file name: value`` / ``file name = value`` or just ``value`` (positional).
    Returns ``{index in names: value}``.
    """
    out: dict[int, str] = {}
    if raw is None or raw == "" or raw == {} or raw == []:
        return out
    lookup: dict[str, int] = {}
    for i, n in enumerate(names):
        lookup.setdefault(n.lower(), i)
        lookup.setdefault(Path(n).stem.lower(), i)

    def named(key: str, value: str) -> None:
        idx = lookup.get(key.strip().lower())
        if idx is None:
            warnings.append(f"{what}: no file named {key.strip()!r}; ignored")
        else:
            out[idx] = value.strip()

    if isinstance(raw, dict):
        for k, v in raw.items():
            named(str(k), _str(v))
        return out
    lines = raw if isinstance(raw, list) else [ln for ln in str(raw).splitlines() if ln.strip()]
    pos = 0
    for line in lines:
        line = str(line)
        m = re.match(r"^\s*(.+?)\s*[:=]\s*(.*)$", line)
        if m and m.group(1).strip().lower() in lookup:
            named(m.group(1), m.group(2))
            continue
        while pos in out:
            pos += 1
        if pos >= len(names):
            warnings.append(f"{what}: more lines than files; {line.strip()[:40]!r} ignored")
            continue
        out[pos] = line.strip()
        pos += 1
    return out


# ---- reading a portfolio ---------------------------------------------------------------------


@dataclass
class Member:
    """One file in a portfolio: its name-tree key, folder path and filespec object."""

    key: str
    filename: str
    folder: str
    spec: Any  # pikepdf.Dictionary (the /Filespec)

    @property
    def path(self) -> str:
        return f"{self.folder}/{self.filename}" if self.folder else self.filename


@dataclass
class Portfolio:
    is_portfolio: bool
    members: list[Member]
    folders: list[str]  # every folder path, including empty ones
    view: str = "details"
    sort_by: str = "name"
    sort_order: str = "asc"
    initial_document: str | None = None
    auto_cover: bool = False
    schema: list[dict[str, Any]] = field(default_factory=list)


def open_pike(file_id: str, password: str | None) -> pikepdf.Pdf:
    """Open a stored PDF with pikepdf (qpdf), handling encryption."""
    sf = require_pdf(file_id)
    try:
        return pikepdf.open(sf.fs_path, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except pikepdf.PdfError as e:
        raise HTTPException(status_code=400, detail=f"Could not open {sf.name}: {e}") from e


def _folder_paths(coll: Any) -> dict[int, str]:
    """Walk the ``/Folders`` tree (Child/Next sibling lists) -> ``{folder ID: "a/b"}``. Root is ``""``."""
    out: dict[int, str] = {}
    root = coll.get("/Folders") if coll is not None else None
    if not isinstance(root, Dictionary):
        return out
    try:
        out[int(root.get("/ID", 0))] = ""
    except (TypeError, ValueError):
        out[0] = ""
    budget = [10000]  # guards against cyclic /Next or /Child links in damaged files

    def walk(node: Any, path: str, depth: int) -> None:
        child = node.get("/Child")
        while isinstance(child, Dictionary) and budget[0] > 0 and depth <= _MAX_FOLDER_DEPTH:
            budget[0] -= 1
            name = _str(child.get("/Name")) or "Folder"
            p = f"{path}/{name}" if path else name
            try:
                out.setdefault(int(child.get("/ID")), p)
            except (TypeError, ValueError):
                pass
            walk(child, p, depth + 1)
            child = child.get("/Next")

    walk(root, "", 0)
    return out


def _spec_filename(key: str, spec: Any) -> str:
    for k in ("/UF", "/F"):
        v = spec.get(k) if isinstance(spec, Dictionary) else None
        if v is not None and _str(v):
            return safe_name(_str(v))
    m = _FOLDER_KEY.match(key)
    return safe_name(m.group(2) if m else key)


def read_portfolio(pdf: pikepdf.Pdf) -> Portfolio:
    """Parse the catalog's ``/Collection`` and ``EmbeddedFiles`` name tree into a :class:`Portfolio`."""
    root = pdf.Root
    coll = root.get("/Collection")
    is_portfolio = isinstance(coll, Dictionary)
    folders = _folder_paths(coll) if is_portfolio else {}
    members: list[Member] = []
    names = root.get("/Names")
    ef = names.get("/EmbeddedFiles") if isinstance(names, Dictionary) else None
    if isinstance(ef, Dictionary):
        try:
            entries = list(pikepdf.NameTree(ef).items())
        except Exception:  # noqa: BLE001 - damaged name tree: show nothing rather than fail
            entries = []
        for key, spec in entries:
            if not isinstance(spec, Dictionary):
                continue
            folder = ""
            m = _FOLDER_KEY.match(key)
            if m and folders:
                folder = folders.get(int(m.group(1)), "")
            members.append(Member(key=key, filename=_spec_filename(key, spec), folder=folder, spec=spec))
    pf = Portfolio(
        is_portfolio=is_portfolio,
        members=members,
        folders=sorted({p for p in folders.values() if p}),
    )
    if not is_portfolio:
        return pf
    pf.view = _VIEW_FROM_NAME.get(_str(coll.get("/View", Name.D)), "details")
    d = coll.get("/D")
    pf.initial_document = _str(d) if d is not None else None
    schema = coll.get("/Schema")
    by_key: dict[str, str] = {}
    if isinstance(schema, Dictionary):
        for k, f in schema.items():
            if not isinstance(f, Dictionary) or k == "/Type":
                continue
            sub = _str(f.get("/Subtype"))
            by_key[k] = sub
            pf.schema.append(
                {
                    "key": k.lstrip("/"),
                    "label": _str(f.get("/N")) or k.lstrip("/"),
                    "subtype": sub.lstrip("/"),
                    "order": _int(f.get("/O"), 0),
                    "visible": bool(f.get("/V", True)),
                    "editable": bool(f.get("/E", False)),
                }
            )
        pf.schema.sort(key=lambda r: r["order"])
    sort = coll.get("/Sort")
    if isinstance(sort, Dictionary):
        s = sort.get("/S")
        first = s[0] if isinstance(s, Array) and len(s) else s
        sub = by_key.get(_str(first), "")
        for opt, (subtype, _key) in _SORT_FIELDS.items():
            if sub == subtype:
                pf.sort_by = opt
                break
        a = sort.get("/A", True)
        a = a[0] if isinstance(a, Array) and len(a) else a
        pf.sort_order = "asc" if bool(a) else "desc"
    piece = root.get("/PieceInfo")
    folio = piece.get(_PIECE_KEY) if isinstance(piece, Dictionary) else None
    priv = folio.get("/Private") if isinstance(folio, Dictionary) else None
    pf.auto_cover = isinstance(priv, Dictionary) and _str(priv.get("/Cover")) == "/Auto"
    return pf


def _ef_stream(spec: Any) -> Any:
    ef = spec.get("/EF") if isinstance(spec, Dictionary) else None
    if not isinstance(ef, Dictionary):
        return None
    for k in ("/UF", "/F"):
        s = ef.get(k)
        if isinstance(s, pikepdf.Stream):
            return s
    return None


def member_bytes(m: Member) -> bytes:
    s = _ef_stream(m.spec)
    if s is None:
        raise HTTPException(status_code=422, detail=f"{m.path} has no embedded data")
    try:
        return s.read_bytes()
    except pikepdf.PdfError as e:
        raise HTTPException(status_code=422, detail=f"Could not decode {m.path}: {e}") from e


def _ci_value(spec: Any, key: str) -> str:
    ci = spec.get("/CI") if isinstance(spec, Dictionary) else None
    if not isinstance(ci, Dictionary):
        return ""
    v = ci.get(key)
    if isinstance(v, Dictionary):  # collection subitem: /D value with optional /P prefix
        v = v.get("/D")
    return _str(v)


_CUSTOM_SUBTYPES = ("/S", "/N", "/D")
_FIELD_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")


def custom_fields(m: Member) -> dict[str, Any]:
    """Values of the member's custom collection fields (``/CI``), keyed by schema field key.

    Numbers stay numbers, PDF dates become ISO strings, everything else is text. Our own
    ``FileType`` column is reported as ``type`` instead.
    """
    ci = m.spec.get("/CI") if isinstance(m.spec, Dictionary) else None
    if not isinstance(ci, Dictionary):
        return {}
    out: dict[str, Any] = {}
    for k, v in ci.items():
        key = k.lstrip("/")
        if key in ("Type", "FileType"):
            continue
        if isinstance(v, Dictionary):  # collection subitem: /D value with optional /P prefix
            v = v.get("/D")
        if isinstance(v, bool):
            out[key] = v
        elif isinstance(v, int):
            out[key] = v
        elif isinstance(v, Decimal):
            out[key] = float(v)
        else:
            text = _str(v)
            out[key] = (_iso(parse_pdf_date(text)) or text) if text.startswith("D:") else text
    return out


def member_info(m: Member, detailed: bool = True) -> dict[str, Any]:
    """One row of the portfolio file list."""
    s = _ef_stream(m.spec)
    params = s.get("/Params") if s is not None else None
    params = params if isinstance(params, Dictionary) else Dictionary()
    mime = _str(s.get("/Subtype")).lstrip("/").replace("#2F", "/") if s is not None else ""
    declared = _int(params.get("/Size"), -1)
    size: int | None = declared if declared >= 0 else None
    checksum = None
    # The declared /Params/Size is enough for sorting; the detailed row decodes the stream for the
    # real size and a checksum (and copes with writers that omit or misstate /Size).
    if s is not None and (detailed or size is None):
        try:
            data = s.read_bytes()
            size = len(data)
            checksum = hashlib.sha256(data).hexdigest()
        except Exception:  # noqa: BLE001 - damaged stream: keep the declared size
            pass
    modified = parse_pdf_date(_str(params.get("/ModDate")) or None)
    created = parse_pdf_date(_str(params.get("/CreationDate")) or None)
    row: dict[str, Any] = {
        "name": m.filename,
        "folder": m.folder,
        "type": _ci_value(m.spec, "/FileType") or type_label(m.filename, mime),
        "size": size,
        "size_label": human_size(size),
        "modified": _iso(modified),
        "description": _str(m.spec.get("/Desc")),
    }
    if detailed:
        row.update(
            {
                "key": m.key,
                "path": m.path,
                "mime": mime or guess_mime(m.filename),
                "created": _iso(created),
                "sha256": checksum,
                "fields": custom_fields(m),
            }
        )
    return row


def sorted_members(pf: Portfolio) -> list[Member]:
    """Members in the portfolio's display order: folder by folder, then by the sort field."""

    def sort_key(m: Member) -> Any:
        info = member_info(m, detailed=False)
        if pf.sort_by == "size":
            return info["size"] or 0
        if pf.sort_by == "modified":
            return info["modified"] or ""
        if pf.sort_by == "type":
            return (info["type"].lower(), m.filename.lower())
        return m.filename.lower()

    ordered = sorted(pf.members, key=sort_key, reverse=pf.sort_order == "desc")
    # Stable second pass groups by folder (root files first) while keeping the sort inside folders.
    return sorted(ordered, key=lambda m: (m.folder != "", m.folder.lower()))


def listing(pdf: pikepdf.Pdf, file_name: str) -> dict[str, Any]:
    pf = read_portfolio(pdf)
    rows = [member_info(m) for m in sorted_members(pf)]
    total = sum(r["size"] or 0 for r in rows)
    out: dict[str, Any] = {
        "file": file_name,
        "is_portfolio": pf.is_portfolio,
        "count": len(rows),
        "total_size": total,
        "total_size_label": human_size(total),
        "cover_pages": len(pdf.pages),
        "title": _str(pdf.docinfo.get("/Title")) if pdf.trailer.get("/Info") is not None else "",
    }
    if pf.is_portfolio:
        out.update(
            {
                "initial_view": pf.view,
                "sort_by": pf.sort_by,
                "sort_order": pf.sort_order,
                "initial_document": pf.initial_document,
                "cover": "auto" if pf.auto_cover else "custom",
                "folders": pf.folders,
                "schema": pf.schema,
            }
        )
    out["files"] = rows
    return out


# ---- writing a portfolio ---------------------------------------------------------------------


@dataclass
class NewFile:
    """A file about to be embedded."""

    data: bytes
    filename: str
    mime: str
    description: str = ""
    folder: str = ""
    created: datetime | None = None
    modified: datetime | None = None


def _pdf_dates(data: bytes) -> tuple[datetime | None, datetime | None]:
    """Creation/modification dates from a PDF member's Info dictionary."""
    try:
        with pymupdf.open("pdf", data) as d:
            meta = d.metadata or {}
        return parse_pdf_date(meta.get("creationDate") or None), parse_pdf_date(meta.get("modDate") or None)
    except Exception:  # noqa: BLE001 - unreadable PDF members are still embedded as-is
        return None, None


def load_upload(sf: StoredFile) -> NewFile:
    """Read an uploaded file to embed (name sanitised, MIME guessed, dates from the PDF if any)."""
    if sf.size == 0:
        raise HTTPException(status_code=400, detail=f"{sf.name} is empty")
    data = sf.fs_path.read_bytes()
    name = safe_name(sf.name)
    uploaded = datetime.fromtimestamp(sf.created_at, tz=UTC).astimezone()
    created = modified = None
    if _is_pdf_bytes(data):
        created, modified = _pdf_dates(data)
        suffix = Path(name).suffix.lower()
        # Only label it .pdf when the name carries no meaningful type of its own.
        if suffix != ".pdf" and (not suffix or mimetypes.guess_type(name)[0] is None):
            name = f"{name}.pdf"
    return NewFile(
        data=data,
        filename=name,
        mime=guess_mime(name, sf.content_type),
        created=created or modified or uploaded,
        modified=modified or created or uploaded,
    )


def make_filespec(pdf: pikepdf.Pdf, nf: NewFile) -> Any:
    """Build a spec-complete ``/Filespec`` + ``/EmbeddedFile`` stream, with a ``/CI`` collection item."""
    stream = pikepdf.Stream(pdf, nf.data)
    stream.Type = Name.EmbeddedFile
    stream.Subtype = Name("/" + nf.mime)
    stream.Params = Dictionary(
        Size=len(nf.data),
        CreationDate=String(pdf_date(nf.created or datetime.now(UTC))),
        ModDate=String(pdf_date(nf.modified or datetime.now(UTC))),
        CheckSum=String(hashlib.md5(nf.data).digest()),  # noqa: S324 - PDF spec mandates MD5 here
    )
    stream = pdf.make_indirect(stream)
    spec = Dictionary(
        Type=Name.Filespec,
        F=String(nf.filename),
        UF=String(nf.filename),
        EF=Dictionary(F=stream, UF=stream),
        CI=pdf.make_indirect(Dictionary(Type=Name.CollectionItem, FileType=String(type_label(nf.filename, nf.mime)))),
        AFRelationship=Name.Unspecified,
    )
    if nf.description:
        spec.Desc = String(nf.description)
    return pdf.make_indirect(spec)


def _new_member(pdf: pikepdf.Pdf, nf: NewFile) -> Member:
    return Member(key=nf.filename, filename=nf.filename, folder=nf.folder, spec=make_filespec(pdf, nf))


def _set_filename(spec: Any, filename: str) -> None:
    spec.F = String(filename)
    spec.UF = String(filename)


def default_schema() -> Dictionary:
    """The file-list columns: Name, Description, Type (custom), Size, Modified, Created (hidden)."""

    def fld(sub: str, label: str, order: int, visible: bool = True, editable: bool = False) -> Dictionary:
        return Dictionary(Type=Name.CollectionField, Subtype=Name(sub), N=String(label), O=order, V=visible, E=editable)

    return Dictionary(
        Type=Name.CollectionSchema,
        FileName=fld("/F", "Name", 0, editable=True),
        Description=fld("/Desc", "Description", 1, editable=True),
        FileType=fld("/S", "Type", 2),
        Size=fld("/Size", "Size", 3),
        Modified=fld("/ModDate", "Modified", 4),
        Created=fld("/CreationDate", "Created", 5, visible=False),
    )


def _schema_key(schema: Dictionary, sort_by: str) -> str:
    """The schema field key to sort by, adding our standard field when a foreign schema lacks it."""
    subtype, default_key = _SORT_FIELDS[sort_by]
    for k, f in schema.items():
        if not isinstance(f, Dictionary):
            continue
        if sort_by == "type":
            if k == "/FileType":
                return k
        elif _str(f.get("/Subtype")) == subtype:
            return k
    std = default_schema()
    schema[f"/{default_key}"] = std[f"/{default_key}"]
    return f"/{default_key}"


def apply_settings(
    pdf: pikepdf.Pdf,
    view: str | None = None,
    sort_by: str | None = None,
    sort_order: str | None = None,
    initial_document: str | None = None,
    clear_initial: bool = False,
) -> None:
    """Create or update ``/Collection`` (schema, view, sort, initial document)."""
    root = pdf.Root
    coll = root.get("/Collection")
    if not isinstance(coll, Dictionary):
        coll = pdf.make_indirect(Dictionary(Type=Name.Collection, Schema=default_schema(), View=Name.D))
        root.Collection = coll
        sort_by = sort_by or "name"
    schema = coll.get("/Schema")
    if not isinstance(schema, Dictionary):
        schema = default_schema()
        coll.Schema = schema
    if view:
        coll.View = Name(_VIEW_NAMES[view])
    if sort_by or sort_order:
        current = read_portfolio(pdf)
        by = sort_by or current.sort_by
        order = sort_order or current.sort_order
        coll.Sort = Dictionary(Type=Name.CollectionSort, S=Name(_schema_key(schema, by)), A=order == "asc")
    if clear_initial and "/D" in coll:
        del coll["/D"]
    if initial_document:
        coll.D = String(initial_document)
    # Viewers without portfolio support should at least open the attachments pane.
    root.PageMode = Name.UseAttachments


def _mark_cover(pdf: pikepdf.Pdf, auto: bool) -> None:
    """Remember (in catalog ``/PieceInfo``, the spec's slot for app-private data) how the cover was made."""
    root = pdf.Root
    piece = root.get("/PieceInfo")
    if not isinstance(piece, Dictionary):
        piece = Dictionary()
        root.PieceInfo = piece
    piece[_PIECE_KEY] = Dictionary(
        LastModified=String(pdf_date(datetime.now(UTC))),
        Private=Dictionary(Cover=Name.Auto if auto else Name.Custom),
    )


def write_members(pdf: pikepdf.Pdf, members: list[Member], folders: list[str], warnings: list[str]) -> list[Member]:
    """Rebuild the ``EmbeddedFiles`` name tree and the ``/Folders`` tree from ``members``.

    Folder IDs are reassigned (1..n, root = 0) and each key is re-derived as ``<ID>filename``, so
    moving, renaming or deleting files can never leave dangling prefixes. Duplicate names within a
    folder are renamed ``name (2).ext``. Returns the members with their new keys.
    """
    root = pdf.Root
    coll = root.get("/Collection")
    all_folders: set[str] = set()
    for p in [*folders, *(m.folder for m in members)]:
        parts = p.split("/") if p else []
        for i in range(1, len(parts) + 1):
            all_folders.add("/".join(parts[:i]))
    ordered = sorted(all_folders, key=lambda p: [s.lower() for s in p.split("/")])
    ids = {p: i + 1 for i, p in enumerate(ordered)}

    if isinstance(coll, Dictionary):
        if ordered:
            title = _str(pdf.docinfo.get("/Title")) if pdf.trailer.get("/Info") is not None else ""
            folder_root = pdf.make_indirect(
                Dictionary(
                    Type=Name.Folder,
                    ID=0,
                    Name=String(title or "Portfolio"),
                    Free=Array([len(ordered) + 1, 2147483647]),
                )
            )
            nodes: dict[str, Any] = {"": folder_root}
            now = String(pdf_date(datetime.now(UTC)))
            for p in ordered:
                parent_path = p.rsplit("/", 1)[0] if "/" in p else ""
                node = pdf.make_indirect(
                    Dictionary(
                        Type=Name.Folder,
                        ID=ids[p],
                        Name=String(p.rsplit("/", 1)[-1]),
                        Parent=nodes[parent_path],
                        CreationDate=now,
                        ModDate=now,
                    )
                )
                nodes[p] = node
            # Link children: parent.Child = first child, child.Next = next sibling (sorted by name).
            children: dict[str, list[str]] = {}
            for p in ordered:
                children.setdefault(p.rsplit("/", 1)[0] if "/" in p else "", []).append(p)
            for parent, kids in children.items():
                nodes[parent].Child = nodes[kids[0]]
                for a, b in zip(kids, kids[1:], strict=False):
                    nodes[a].Next = nodes[b]
            coll.Folders = folder_root
            ext = root.get("/Extensions")
            if not isinstance(ext, Dictionary):
                ext = Dictionary()
                root.Extensions = ext
            ext.ADBE = Dictionary(BaseVersion=Name("/1.7"), ExtensionLevel=3)
        elif "/Folders" in coll:
            del coll["/Folders"]
    elif ordered:
        warnings.append("Folders need a portfolio; files were kept flat")
        ids = {}

    tree = pikepdf.NameTree.new(pdf)
    taken: dict[str, set[str]] = {}
    out: list[Member] = []
    for m in members:
        folder = m.folder if m.folder in ids else ""
        used = taken.setdefault(folder, set())
        fname = _unique(m.filename, used)
        if fname != m.filename:
            warnings.append(f"{m.path} already exists; saved as {fname}")
            _set_filename(m.spec, fname)
        used.add(fname.lower())
        key = f"<{ids[folder]}>{fname}" if folder else fname
        tree[key] = m.spec
        out.append(Member(key=key, filename=fname, folder=folder, spec=m.spec))
    names = root.get("/Names")
    if not isinstance(names, Dictionary):
        names = Dictionary()
        root.Names = names
    names.EmbeddedFiles = tree.obj
    # Keep /D pointing at a file that still exists.
    if isinstance(coll, Dictionary) and "/D" in coll:
        keys = {m.key for m in out}
        if _str(coll.get("/D")) not in keys:
            del coll["/D"]
    return out


def save_portfolio(pdf: pikepdf.Pdf, name: str) -> StoredFile:
    """Save as PDF 1.7 (plus Adobe extension level 3 when folders are used)."""
    file_id, path = store.output_path(name)
    has_folders = isinstance(pdf.Root.get("/Collection"), Dictionary) and "/Folders" in pdf.Root.Collection
    pdf.save(
        path,
        min_version=("1.7", 3) if has_folders else "1.7",
        object_stream_mode=pikepdf.ObjectStreamMode.generate,
    )
    return store.register_output(file_id, path, "application/pdf")


# ---- cover sheet -----------------------------------------------------------------------------

_COVER_CSS = """
body { font-family: sans-serif; font-size: 9pt; color: #1f2937; }
.band { background-color: #1e3a8a; color: #ffffff; padding: 16pt 18pt; }
.kicker { font-size: 7.5pt; color: #bfdbfe; margin: 0; }
h1 { font-size: 20pt; margin: 3pt 0 3pt 0; color: #ffffff; }
.desc { margin: 0; color: #e0e7ff; }
.meta { color: #6b7280; margin: 10pt 0 8pt 0; }
table { width: 100%; border-collapse: collapse; }
th { background-color: #eef2ff; color: #1e3a8a; text-align: left; padding: 4pt; font-size: 8pt;
     border-bottom: 1pt solid #c7d2fe; }
td { padding: 4pt; border-bottom: 0.5pt solid #e5e7eb; vertical-align: top; }
.r { text-align: right; }
.n { color: #9ca3af; }
.sub { color: #6b7280; font-size: 7.5pt; }
.empty { color: #6b7280; padding: 12pt 0; }
.foot { color: #6b7280; font-size: 8pt; margin-top: 14pt; }
"""


_MAX_COVER_PAGES = 2000


def render_cover(title: str, description: str, rows: list[dict[str, Any]]) -> bytes:
    """Render the cover sheet (A4, flows onto more pages for long lists) with PyMuPDF's HTML Story."""
    e = html.escape
    total = sum(r.get("size") or 0 for r in rows)
    has_folders = any(r.get("folder") for r in rows)
    body_rows = []
    for i, r in enumerate(rows, 1):
        folder = f"<br/><span class='sub'>{e(r['folder'])}</span>" if r.get("folder") else ""
        mod = (r.get("modified") or "")[:10]
        body_rows.append(
            f"<tr><td class='n'>{i}</td><td><b>{e(r['name'])}</b>{folder}</td><td>{e(r.get('type') or '')}</td>"
            f"<td class='r'>{e(r.get('size_label') or '')}</td><td>{e(mod)}</td>"
            f"<td>{e(r.get('description') or '')}</td></tr>"
        )
    table = (
        "<table><thead><tr><th>#</th><th>Name</th><th>Type</th><th class='r'>Size</th><th>Modified</th>"
        f"<th>Description</th></tr></thead><tbody>{''.join(body_rows)}</tbody></table>"
        if rows
        else "<p class='empty'>This portfolio is empty.</p>"
    )
    count = f"{len(rows)} file{'s' if len(rows) != 1 else ''}"
    folders = " &#183; organised in folders" if has_folders else ""
    created = datetime.now().astimezone().strftime("%Y-%m-%d")
    doc_html = (
        f"<div class='band'><p class='kicker'>PDF PORTFOLIO</p><h1>{e(title or 'Portfolio')}</h1>"
        + (f"<p class='desc'>{e(description)}</p>" if description else "")
        + f"</div><p class='meta'>{count} &#183; {human_size(total)}{folders} &#183; updated {created}</p>"
        + table
        + "<p class='foot'>This PDF is a portfolio: the files listed above are embedded inside it. Open it in "
        "Adobe Acrobat or Reader to browse them, or use the attachments panel of any PDF viewer (or AM PDF Editor's "
        "Extract Portfolio Files tool) to open or save each file.</p>"
    )
    story = pymupdf.Story(html=doc_html, user_css=_COVER_CSS)
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (40, 48, -40, -56)
    more = True
    pages = 0
    while more:
        if pages >= _MAX_COVER_PAGES:
            writer.close()
            raise HTTPException(
                status_code=422,
                detail=f"The cover sheet would need more than {_MAX_COVER_PAGES} pages; use cover 'none' instead",
            )
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
        pages += 1
    writer.close()
    doc = pymupdf.open("pdf", buf.getvalue())
    try:
        doc.set_metadata({"title": title or "Portfolio", "subject": description or "", "creator": "AM PDF Editor"})
        if doc.page_count > 1:
            for i, page in enumerate(doc):
                label = f"Page {i + 1} of {doc.page_count}"
                x = page.rect.width - 40 - pymupdf.get_text_length(label, fontsize=7.5)
                page.insert_text((x, page.rect.height - 30), label, fontsize=7.5, color=(0.42, 0.45, 0.5))
        try:
            # Story embeds whole fonts (megabytes once a CJK fallback is pulled in); keep only used glyphs.
            doc.subset_fonts()
        except Exception:  # noqa: BLE001 - subsetting is an optimisation; a full font is still valid
            pass
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


def _notice_page(title: str) -> bytes:
    """A minimal container page for portfolios created with ``cover: none`` (a PDF needs one page)."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_textbox(
        pymupdf.Rect(60, 380, 535, 470),
        f"{title or 'Portfolio'}\n\nThis PDF is a portfolio. Open it in a portfolio-aware viewer to browse its files.",
        fontsize=11,
        align=pymupdf.TEXT_ALIGN_CENTER,
        color=(0.35, 0.38, 0.42),
    )
    data = doc.tobytes()
    doc.close()
    return data


def replace_pages(pdf: pikepdf.Pdf, new_pages_pdf: bytes) -> pikepdf.Pdf:
    """Swap the container's pages for the pages of ``new_pages_pdf``. Returns the source (keep it open until save)."""
    src = pikepdf.open(io.BytesIO(new_pages_pdf))
    old = len(pdf.pages)
    pdf.pages.extend(src.pages)
    for _ in range(old):
        del pdf.pages[0]
    # Outlines and named destinations pointed at the old cover pages; they no longer apply.
    for key in ("/Outlines", "/OpenAction"):
        if key in pdf.Root:
            del pdf.Root[key]
    return src


def cover_rows(pdf: pikepdf.Pdf) -> list[dict[str, Any]]:
    pf = read_portfolio(pdf)
    return [member_info(m, detailed=False) for m in sorted_members(pf)]


def _title_desc(pdf: pikepdf.Pdf) -> tuple[str, str]:
    if pdf.trailer.get("/Info") is None:
        return "", ""
    return _str(pdf.docinfo.get("/Title")), _str(pdf.docinfo.get("/Subject"))


def refresh_cover(pdf: pikepdf.Pdf, keep: list[Any]) -> int:
    """Regenerate the auto cover so its file table matches the members. Returns the cover page count."""
    title, desc = _title_desc(pdf)
    keep.append(replace_pages(pdf, render_cover(title, desc, cover_rows(pdf))))
    _mark_cover(pdf, auto=True)
    return len(pdf.pages)


# ---- requests --------------------------------------------------------------------------------

Mapping = dict[str, str] | list[str] | str | None


class _Base(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = None
    password: str | None = None

    def host(self) -> str:
        if self.file_id:
            return self.file_id
        if self.file_ids:
            return self.file_ids[0]
        raise HTTPException(status_code=400, detail="Provide file_id (the portfolio PDF)")


class CreateRequest(_Base):
    title: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=4000)
    cover: str = Field(default="auto", description="'auto', 'none', 'file' (with cover_file_id) or a file_id")
    cover_file_id: str | None = None
    initial_view: View = "details"
    sort_by: SortBy = "name"
    sort_order: SortOrder = "asc"
    initial_document: str | None = Field(default=None, description="File name to open first instead of the cover")
    descriptions: Mapping = None
    folders: Mapping = None


class ListRequest(_Base):
    pass


class ExtractRequest(_Base):
    names: list[str] | str | None = Field(default=None, description="Names, folder/name paths or folders; empty = all")
    as_zip: bool = False


class AddRequest(_Base):
    add_file_ids: list[str] | None = None
    descriptions: Mapping = None
    folders: Mapping = None
    folder: str | None = Field(default=None, description="Folder for every added file without its own mapping")
    overwrite: bool = False
    refresh_cover: bool = True

    def split_inputs(self) -> tuple[str, list[str]]:
        """The generic tool page posts everything in ``file_ids``: the first portfolio is the host."""
        ids = list(self.file_ids or [])
        host = self.file_id
        if host is None:
            for fid in ids:
                sf = store.get(fid)
                with sf.fs_path.open("rb") as f:
                    head = f.read(1024)
                if b"%PDF" not in head:
                    continue
                try:
                    with pikepdf.open(sf.fs_path, password=self.password or "") as p:
                        if isinstance(p.Root.get("/Collection"), Dictionary):
                            host = fid
                            break
                except pikepdf.PdfError:
                    continue
            if host is None:
                raise HTTPException(status_code=400, detail="Include the portfolio PDF to add files to")
        adds = [fid for fid in ids if fid != host] + list(self.add_file_ids or [])
        seen: set[str] = set()
        adds = [a for a in adds if not (a in seen or seen.add(a))]
        if not adds:
            raise HTTPException(status_code=400, detail="Add at least one file to put in the portfolio")
        return host, adds


class RemoveRequest(_Base):
    names: list[str] | str
    refresh_cover: bool = True


class UpdateRequest(_Base):
    name: str = Field(min_length=1)
    new_name: str | None = None
    description: str | None = None
    folder: str | None = Field(default=None, description="Move to this folder ('/' = top level)")
    file_type: str | None = Field(default=None, max_length=200)
    # Custom collection fields (``/CI``): key -> text / number / ISO date; None or "" clears a value.
    # Unknown keys become new text columns of the portfolio schema.
    fields: dict[str, str | float | None] | None = Field(default=None, max_length=50)
    refresh_cover: bool = True

    @field_validator("fields", mode="before")
    @classmethod
    def _fields_from_text(cls, v: Any) -> Any:
        """The generic tool form posts the fields as JSON text."""
        if isinstance(v, str):
            if not v.strip():
                return None
            try:
                v = json.loads(v)
            except ValueError as e:
                raise ValueError('fields must be a JSON object such as {"Owner": "Ada"}') from e
        return v


class FolderRequest(_Base):
    action: Literal["create", "rename"]
    path: str = Field(min_length=1, max_length=1000, description="Folder path, e.g. 'Finance/2024'")
    new_path: str | None = Field(default=None, max_length=1000, description="rename: the new folder path")


class ViewRequest(_Base):
    initial_view: View | None = None
    sort_by: SortBy | None = None
    sort_order: SortOrder | None = None
    initial_document: str | None = Field(default=None, description="File to open first; '-' shows the cover")
    title: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=4000)
    regenerate_cover: bool = False


class MergeRequest(_Base):
    include_cover: bool = True
    keep_attachments: bool = Field(default=True, description="Keep files that cannot become pages as attachments")
    convert_office: bool = Field(default=True, description="Convert Office files with LibreOffice when installed")


# ---- shared endpoint plumbing ----------------------------------------------------------------


def _open_portfolio(file_id: str, password: str | None) -> tuple[pikepdf.Pdf, Portfolio, StoredFile]:
    sf = require_pdf(file_id)
    pdf = open_pike(file_id, password)
    pf = read_portfolio(pdf)
    if not pf.is_portfolio:
        pdf.close()
        raise HTTPException(
            status_code=400, detail=f"{sf.name} is not a PDF Portfolio. Create one with Create Portfolio."
        )
    return pdf, pf, sf


def match_members(pf: Portfolio, token: str) -> list[Member]:
    """Members a user-supplied token refers to: key, file name, ``folder/name`` path or a folder."""
    t = token.strip()
    tl = t.lower()
    folder = norm_folder(t).lower()
    exact = [m for m in pf.members if m.key == t or m.path.lower() == tl]
    if exact:
        return exact
    by_name = [m for m in pf.members if m.filename.lower() == tl]
    if by_name:
        return by_name
    if folder:
        return [m for m in pf.members if m.folder.lower() == folder or m.folder.lower().startswith(folder + "/")]
    return []


def _one_member(pf: Portfolio, token: str) -> Member:
    hits = [m for m in match_members(pf, token) if m.filename.lower() == token.strip().lower()
            or m.path.lower() == token.strip().lower() or m.key == token.strip()]
    if not hits:
        raise HTTPException(status_code=404, detail=f"No file named {token!r} in this portfolio")
    if len(hits) > 1:
        paths = ", ".join(m.path for m in hits)
        raise HTTPException(status_code=409, detail=f"{token!r} is ambiguous ({paths}); use the folder/name path")
    return hits[0]


def _result(sf: StoredFile, pdf: pikepdf.Pdf, warnings: list[str], extra: dict[str, Any] | None = None) -> ToolResult:
    data = listing(pdf, sf.name)
    if extra:
        data = {**extra, **data}
    if pdf.is_encrypted and not any("encryption" in w for w in warnings):
        warnings.append("The password protection was removed; protect the PDF again if it needs it")
    return ToolResult(outputs=[file_out(sf, len(pdf.pages))], data=data, warnings=warnings)


def _resolve_initial(pf_members: list[Member], token: str | None, warnings: list[str]) -> str | None:
    if not token:
        return None
    t = token.strip().lower()
    for m in pf_members:
        if t in (m.key.lower(), m.path.lower(), m.filename.lower()):
            return m.key
    warnings.append(f"Initial document {token!r} is not in the portfolio; the cover opens first")
    return None


# ---- endpoints -------------------------------------------------------------------------------


@router.post("/create", response_model=ToolResult)
def create_portfolio(req: CreateRequest):
    """Bundle files of any type into a new portfolio PDF."""
    ids = list(req.file_ids or [])
    if req.file_id and req.file_id not in ids:
        ids.insert(0, req.file_id)
    cover_id = req.cover_file_id
    mode = (req.cover or "auto").strip().lower()
    if _HEX_ID.fullmatch(mode):
        cover_id, mode = mode, "file"
    elif mode not in ("auto", "none", "file"):
        raise HTTPException(status_code=400, detail="cover must be 'auto', 'none', 'file' or a file id")
    warnings: list[str] = []
    if cover_id and mode == "none":
        warnings.append("A cover file was given but cover is 'none'; it was ignored")
        cover_id = None
    if mode == "file" and not cover_id:
        raise HTTPException(status_code=400, detail="Upload the cover PDF (cover_file_id) or choose cover 'auto'")
    if cover_id:
        mode = "file"
        ids = [i for i in ids if i != cover_id] if len(ids) > 1 else ids
    if not ids:
        raise HTTPException(status_code=400, detail="Add the files to put in the portfolio (file_ids)")

    files = [load_upload(store.get(fid)) for fid in ids]
    names = [f.filename for f in files]
    for i, v in resolve_mapping(req.descriptions, names, "descriptions", warnings).items():
        files[i].description = v[:4000]
    for i, v in resolve_mapping(req.folders, names, "folders", warnings).items():
        files[i].folder = norm_folder(v)
    title = (req.title or "").strip() or (Path(names[0]).stem if len(names) == 1 else "Portfolio")
    description = (req.description or "").strip()

    keep: list[Any] = []
    if mode == "file":
        csf = store.get(cover_id or "")
        cdata = csf.fs_path.read_bytes()
        if _is_pdf_bytes(cdata):
            try:
                pdf = pikepdf.open(csf.fs_path, password=req.password or "")
            except pikepdf.PasswordError as e:
                raise HTTPException(status_code=401, detail="The cover PDF is password protected") from e
            except pikepdf.PdfError as e:
                raise HTTPException(status_code=400, detail=f"Could not open cover {csf.name}: {e}") from e
            if pdf.is_encrypted:
                warnings.append("The cover PDF's encryption was removed in the portfolio")
            if isinstance(pdf.Root.get("/Collection"), Dictionary):
                warnings.append("The cover PDF was already a portfolio; its files were kept")
        elif csf.fs_path.suffix.lower() in IMAGE_EXTS or csf.content_type.startswith("image/"):
            try:
                with pymupdf.open(csf.fs_path) as img:
                    pdf = pikepdf.open(io.BytesIO(img.convert_to_pdf()))
            except Exception as e:  # noqa: BLE001
                raise HTTPException(status_code=400, detail=f"Could not read cover image {csf.name}: {e}") from e
        else:
            raise HTTPException(status_code=400, detail=f"The cover {csf.name} must be a PDF or an image")
    else:
        pdf = pikepdf.new()

    try:
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
            meta["dc:title"] = title
            if description:
                meta["dc:description"] = description
        pdf.docinfo["/Title"] = String(title)
        if description:
            pdf.docinfo["/Subject"] = String(description)
        pdf.docinfo["/Creator"] = String("AM PDF Editor")

        existing = read_portfolio(pdf)
        if existing.is_portfolio:
            del pdf.Root["/Collection"]
        apply_settings(pdf, req.initial_view, req.sort_by, req.sort_order)
        members = list(existing.members)
        members += [_new_member(pdf, f) for f in files]
        members = write_members(pdf, members, existing.folders, warnings)

        initial = _resolve_initial(members, req.initial_document, warnings)
        if mode == "none" and not initial and members and req.initial_view != "hidden":
            initial = sorted_members(read_portfolio(pdf))[0].key
        if initial:
            apply_settings(pdf, initial_document=initial)

        if mode == "auto":
            keep.append(replace_pages(pdf, render_cover(title, description, cover_rows(pdf))))
            _mark_cover(pdf, auto=True)
        elif mode == "none":
            keep.append(replace_pages(pdf, _notice_page(title)))
            _mark_cover(pdf, auto=False)
        else:
            _mark_cover(pdf, auto=False)
        out_name = f"{safe_name(title, 'portfolio')}.pdf" if title != "Portfolio" else "portfolio.pdf"
        sf = save_portfolio(pdf, out_name)
        return _result(sf, pdf, warnings)
    finally:
        pdf.close()
        for k in keep:
            k.close()


@router.get("/{file_id}")
def get_portfolio(file_id: str, password: str | None = Query(default=None)):
    """Detect a portfolio and list its files (works for plain PDFs with attachments too)."""
    sf = require_pdf(file_id)
    with open_pike(file_id, password) as pdf:
        return listing(pdf, sf.name)


@router.post("/list", response_model=ToolResult)
def list_portfolio(req: ListRequest):
    """The file browser as a tool: portfolio settings plus one row per file."""
    fid = req.host()
    sf = require_pdf(fid)
    with open_pike(fid, req.password) as pdf:
        data = listing(pdf, sf.name)
    warnings = [] if data["is_portfolio"] else ["This PDF is not a portfolio; its attachments are listed instead"]
    return ToolResult(data=data, warnings=warnings)


@router.post("/extract", response_model=ToolResult)
def extract(req: ExtractRequest):
    """Save member files out of the portfolio byte-for-byte, one by one or as a ZIP keeping folders."""
    fid = req.host()
    sf = require_pdf(fid)
    with open_pike(fid, req.password) as pdf:
        pf = read_portfolio(pdf)
        if not pf.members:
            raise HTTPException(status_code=404, detail=f"{sf.name} has no embedded files")
        tokens = _as_list(req.names)
        if not tokens or [t.lower() for t in tokens] == ["all"]:
            chosen = sorted_members(pf)
        else:
            chosen = []
            missing = []
            for t in tokens:
                hits = match_members(pf, t)
                if not hits:
                    missing.append(t)
                chosen += [h for h in hits if h not in chosen]
            if missing:
                raise HTTPException(status_code=404, detail=f"Not in this portfolio: {', '.join(missing)}")
        payloads = [(m, member_bytes(m)) for m in chosen]

    files = [
        {"name": m.filename, "folder": m.folder, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()}
        for m, b in payloads
    ]
    if req.as_zip:
        buf = io.BytesIO()
        used: set[str] = set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for m, b in payloads:
                arc = _unique(m.path, used)
                used.add(arc.lower())
                zf.writestr(arc, b)
        out = store.save_bytes(buf.getvalue(), with_suffix(sf.name, "-files", ".zip"), "application/zip")
        return ToolResult(outputs=[file_out(out)], data={"count": len(files), "files": files})
    outs = []
    for m, b in payloads:
        out = store.save_bytes(b, m.filename, guess_mime(m.filename))
        outs.append(file_out(out))
    return ToolResult(outputs=outs, data={"count": len(files), "files": files})


@router.post("/add", response_model=ToolResult)
def add_files(req: AddRequest):
    """Embed more files in an existing portfolio (optionally into folders)."""
    host, add_ids = req.split_inputs()
    pdf, pf, sf = _open_portfolio(host, req.password)
    keep: list[Any] = []
    try:
        warnings: list[str] = []
        files = [load_upload(store.get(fid)) for fid in add_ids]
        names = [f.filename for f in files]
        default_folder = norm_folder(req.folder)
        for f in files:
            f.folder = default_folder
        for i, v in resolve_mapping(req.descriptions, names, "descriptions", warnings).items():
            files[i].description = v[:4000]
        for i, v in resolve_mapping(req.folders, names, "folders", warnings).items():
            files[i].folder = norm_folder(v)
        members = list(pf.members)
        replaced = 0
        for f in files:
            if req.overwrite:
                same = [m for m in members if m.folder == f.folder and m.filename.lower() == f.filename.lower()]
                if same:
                    replaced += len(same)
                    members = [m for m in members if m not in same]
            members.append(_new_member(pdf, f))
        write_members(pdf, members, pf.folders, warnings)
        if req.refresh_cover and pf.auto_cover:
            refresh_cover(pdf, keep)
        sf_out = save_portfolio(pdf, sf.name)
        return _result(sf_out, pdf, warnings, {"added": len(files), "replaced": replaced})
    finally:
        pdf.close()
        for k in keep:
            k.close()


@router.post("/remove", response_model=ToolResult)
def remove_files(req: RemoveRequest):
    """Delete files (or whole folders) from a portfolio."""
    tokens = _as_list(req.names)
    if not tokens:
        raise HTTPException(status_code=400, detail="List the files to remove")
    pdf, pf, sf = _open_portfolio(req.host(), req.password)
    keep: list[Any] = []
    try:
        warnings: list[str] = []
        doomed: list[Member] = []
        missing: list[str] = []
        removed_folders: list[str] = []
        for t in tokens:
            hits = match_members(pf, t)
            folder = norm_folder(t)
            if folder and folder.lower() in {p.lower() for p in pf.folders}:
                removed_folders.append(folder.lower())
            if not hits and not (folder and folder.lower() in {p.lower() for p in pf.folders}):
                missing.append(t)
            doomed += [h for h in hits if h not in doomed]
        if missing:
            raise HTTPException(status_code=404, detail=f"Not in this portfolio: {', '.join(missing)}")
        members = [m for m in pf.members if m not in doomed]
        folders = [
            p for p in pf.folders if not any(p.lower() == r or p.lower().startswith(r + "/") for r in removed_folders)
        ]
        write_members(pdf, members, folders, warnings)
        if not members:
            warnings.append("The portfolio is now empty")
        if req.refresh_cover and pf.auto_cover:
            refresh_cover(pdf, keep)
        sf_out = save_portfolio(pdf, sf.name)
        return _result(sf_out, pdf, warnings, {"removed": [m.path for m in doomed]})
    finally:
        pdf.close()
        for k in keep:
            k.close()


@router.post("/update", response_model=ToolResult)
def update_file(req: UpdateRequest):
    """Rename a member, edit its description or type label, or move it to another folder."""
    pdf, pf, sf = _open_portfolio(req.host(), req.password)
    keep: list[Any] = []
    try:
        warnings: list[str] = []
        m = _one_member(pf, req.name)
        changed: list[str] = []
        new_name = m.filename
        if req.new_name is not None and req.new_name.strip():
            new_name = safe_name(req.new_name)
            if Path(new_name).suffix == "" and Path(m.filename).suffix:
                new_name += Path(m.filename).suffix
        new_folder = norm_folder(req.folder) if req.folder is not None else m.folder
        if new_name != m.filename or new_folder != m.folder:
            # Refuse instead of letting write_members de-duplicate, which could rename the *other* file.
            clash = next(
                (
                    x
                    for x in pf.members
                    if x is not m and x.folder == new_folder and x.filename.lower() == new_name.lower()
                ),
                None,
            )
            if clash is not None:
                raise HTTPException(status_code=409, detail=f"{clash.path} already exists in this portfolio")
        if new_name != m.filename:
            _set_filename(m.spec, new_name)
            m.filename = new_name
            changed.append("name")
        if req.description is not None:
            if req.description.strip():
                m.spec.Desc = String(req.description.strip()[:4000])
            elif "/Desc" in m.spec:
                del m.spec["/Desc"]
            changed.append("description")
        if req.file_type is not None and req.file_type.strip():
            ci = m.spec.get("/CI")
            if not isinstance(ci, Dictionary):
                ci = pdf.make_indirect(Dictionary(Type=Name.CollectionItem))
                m.spec.CI = ci
            ci.FileType = String(req.file_type.strip())
            changed.append("type")
        if new_folder != m.folder:
            m.folder = new_folder
            changed.append("folder")
        if req.fields:
            _set_custom_fields(pdf, m, req.fields)
            changed.append("fields")
        if not changed:
            raise HTTPException(
                status_code=400, detail="Nothing to change: give new_name, description, folder, file_type or fields"
            )
        was_initial = pf.initial_document == m.key
        members = write_members(pdf, pf.members, pf.folders, warnings)
        if was_initial:
            apply_settings(pdf, initial_document=next(x.key for x in members if x.spec.objgen == m.spec.objgen))
        if req.refresh_cover and pf.auto_cover:
            refresh_cover(pdf, keep)
        sf_out = save_portfolio(pdf, sf.name)
        return _result(sf_out, pdf, warnings, {"updated": m.path, "changed": changed})
    finally:
        pdf.close()
        for k in keep:
            k.close()


def _set_custom_fields(pdf: pikepdf.Pdf, m: Member, fields: dict[str, str | float | None]) -> None:
    coll = pdf.Root.get("/Collection")
    if not isinstance(coll, Dictionary):
        raise HTTPException(status_code=400, detail="This PDF is not a portfolio")
    schema = coll.get("/Schema")
    if not isinstance(schema, Dictionary):
        schema = default_schema()
        coll.Schema = schema
    ci = m.spec.get("/CI")
    if not isinstance(ci, Dictionary):
        ci = pdf.make_indirect(Dictionary(Type=Name.CollectionItem))
        m.spec.CI = ci
    order = max((_int(f.get("/O"), 0) for f in schema.values() if isinstance(f, Dictionary)), default=0)
    for key, value in fields.items():
        if not _FIELD_KEY.match(key) or key in ("Type", "FileType"):
            raise HTTPException(status_code=422, detail=f"Invalid field name {key!r}")
        name = f"/{key}"
        field_def = schema.get(name)
        if isinstance(field_def, Dictionary):
            sub = _str(field_def.get("/Subtype"))
            if sub not in _CUSTOM_SUBTYPES:
                raise HTTPException(status_code=422, detail=f"{key!r} is a built-in column and cannot be set here")
        else:
            order += 1
            sub = "/N" if isinstance(value, (int, float)) else "/S"
            schema[name] = Dictionary(
                Type=Name.CollectionField, Subtype=Name(sub), N=String(key), O=order, V=True, E=True
            )
        if value is None or (isinstance(value, str) and not value.strip()):
            if name in ci:
                del ci[name]
            continue
        if sub == "/N":
            try:
                num = float(value)
            except (TypeError, ValueError) as e:
                raise HTTPException(status_code=422, detail=f"{key!r} must be a number") from e
            ci[name] = int(num) if num.is_integer() else num
        elif sub == "/D":
            text = str(value).strip()
            try:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError as e:
                raise HTTPException(status_code=422, detail=f"{key!r} must be an ISO date") from e
            ci[name] = String(pdf_date(dt))
        else:
            ci[name] = String(str(value).strip()[:4000])


@router.post("/folders", response_model=ToolResult)
def manage_folder(req: FolderRequest):
    """Create an empty folder or rename / move a folder (with everything inside it)."""
    pdf, pf, sf = _open_portfolio(req.host(), req.password)
    keep: list[Any] = []
    try:
        warnings: list[str] = []
        path = norm_folder(req.path)
        if not path:
            raise HTTPException(status_code=400, detail="Give a folder path")
        if len([p for p in path.split("/") if p]) > _MAX_FOLDER_DEPTH:
            raise HTTPException(status_code=400, detail=f"Folders nest at most {_MAX_FOLDER_DEPTH} levels deep")
        existing = {f.lower(): f for f in pf.folders}
        folders = list(pf.folders)
        if req.action == "create":
            if path.lower() in existing:
                raise HTTPException(status_code=409, detail=f"Folder {existing[path.lower()]} already exists")
            folders.append(path)
            result: dict[str, Any] = {"created": path}
        else:
            if path.lower() not in existing:
                raise HTTPException(status_code=404, detail=f"No folder {path} in this portfolio")
            new_path = norm_folder(req.new_path)
            if not new_path:
                raise HTTPException(status_code=400, detail="Give new_path for the renamed folder")
            old = existing[path.lower()]
            low = old.lower()
            if new_path.lower() == low or new_path.lower().startswith(low + "/"):
                raise HTTPException(status_code=400, detail="A folder cannot be moved into itself")
            if new_path.lower() in existing:
                raise HTTPException(status_code=409, detail=f"Folder {existing[new_path.lower()]} already exists")

            def moved(f: str) -> str:
                if f.lower() == low:
                    return new_path
                if f.lower().startswith(low + "/"):
                    return new_path + f[len(old) :]
                return f

            folders = [moved(f) for f in folders]
            for m in pf.members:
                if m.folder:
                    m.folder = moved(m.folder)
            result = {"renamed": old, "to": new_path}
        write_members(pdf, pf.members, folders, warnings)
        if pf.auto_cover:
            refresh_cover(pdf, keep)
        sf_out = save_portfolio(pdf, sf.name)
        return _result(sf_out, pdf, warnings, result)
    finally:
        pdf.close()
        for k in keep:
            k.close()


@router.post("/view", response_model=ToolResult)
def set_view(req: ViewRequest):
    """Change the layout (details/tiles/hidden), sort order, first document, title or cover sheet."""
    fid = req.host()
    sf = require_pdf(fid)
    pdf = open_pike(fid, req.password)
    keep: list[Any] = []
    try:
        warnings: list[str] = []
        pf = read_portfolio(pdf)
        if not pf.is_portfolio:
            if not pf.members:
                raise HTTPException(status_code=400, detail=f"{sf.name} is not a portfolio and has no embedded files")
            warnings.append("The PDF's attachments were turned into a portfolio")
        if req.title is not None and req.title.strip():
            pdf.docinfo["/Title"] = String(req.title.strip())
        if req.description is not None:
            if req.description.strip():
                pdf.docinfo["/Subject"] = String(req.description.strip())
            elif "/Subject" in pdf.docinfo:
                del pdf.docinfo["/Subject"]
        token = (req.initial_document or "").strip()
        initial = None if token in ("", "-") else _resolve_initial(pf.members, token, warnings)
        apply_settings(pdf, req.initial_view, req.sort_by, req.sort_order, initial, clear_initial=token == "-")
        if not pf.is_portfolio:
            write_members(pdf, pf.members, [], warnings)
        reorders = bool(req.sort_by or req.sort_order or req.title or req.description is not None)
        if req.regenerate_cover or (pf.auto_cover and reorders):
            refresh_cover(pdf, keep)
        sf_out = save_portfolio(pdf, sf.name)
        return _result(sf_out, pdf, warnings)
    finally:
        pdf.close()
        for k in keep:
            k.close()


def _soffice_available() -> bool:
    return find_binary(settings.soffice_bin, "soffice", "libreoffice") is not None


def _member_as_pdf(m: Member, data: bytes, convert_office: bool, warnings: list[str]) -> pymupdf.Document | None:
    """Turn one member into PDF pages, or None when it has to stay an attachment."""
    ext = Path(m.filename).suffix.lower()
    mime = guess_mime(m.filename)
    if _is_pdf_bytes(data):
        try:
            doc = pymupdf.open("pdf", data)
        except Exception as e:  # noqa: BLE001
            warnings.append(f"{m.path} is a damaged PDF ({e}); kept as an attachment")
            return None
        if doc.needs_pass:
            doc.close()
            warnings.append(f"{m.path} is password protected; kept as an attachment")
            return None
        return doc
    if ext in IMAGE_EXTS or (mime.startswith("image/") and mime != "image/svg+xml"):
        try:
            import img2pdf

            return pymupdf.open("pdf", img2pdf.convert(data))
        except Exception:  # noqa: BLE001 - img2pdf refuses alpha channels and some formats; PyMuPDF handles them
            pass
        try:
            with pymupdf.open(stream=data, filetype=ext.lstrip(".") or "png") as img:
                return pymupdf.open("pdf", img.convert_to_pdf())
        except Exception as e:  # noqa: BLE001
            warnings.append(f"{m.path} could not be read as an image ({e}); kept as an attachment")
            return None
    if ext == ".svg" or mime == "image/svg+xml":
        try:
            with pymupdf.open(stream=data, filetype="svg") as svg:
                return pymupdf.open("pdf", svg.convert_to_pdf())
        except Exception as e:  # noqa: BLE001
            warnings.append(f"{m.path} could not be rendered ({e}); kept as an attachment")
            return None
    if ext in OFFICE_EXTS and convert_office:
        if not _soffice_available():
            warnings.append(
                f"{m.path}: Office conversion needs LibreOffice (set FOLIO_SOFFICE_BIN); kept as an attachment"
            )
            return None
        from .convert import office_to_pdf_file

        tmp = store.save_bytes(data, m.filename)
        try:
            pdf_sf = office_to_pdf_file(tmp.file_id)
            doc = pymupdf.open("pdf", pdf_sf.fs_path.read_bytes())
            store.delete(pdf_sf.file_id)
            return doc
        except HTTPException as e:
            warnings.append(f"{m.path}: {e.detail}; kept as an attachment")
            return None
        finally:
            store.delete(tmp.file_id)
    return None


@router.post("/convert-to-merged", response_model=ToolResult)
def convert_to_merged(req: MergeRequest):
    """Flatten a portfolio into one ordinary PDF: cover + every member's pages, bookmarked per file.

    Images become pages (img2pdf keeps JPEG/JPEG 2000 data unrecompressed), PDFs keep their own
    outlines nested under their file bookmark, folders become parent bookmarks, and files that cannot
    be turned into pages are carried over as regular attachments.
    """
    fid = req.host()
    sf = require_pdf(fid)
    with open_pike(fid, req.password) as pdf:
        pf = read_portfolio(pdf)
        if not pf.members:
            raise HTTPException(status_code=400, detail=f"{sf.name} has no files to merge")
        ordered = sorted_members(pf)
        payloads = [(m, member_bytes(m), _str(m.spec.get("/Desc"))) for m in ordered]
        title, _desc = _title_desc(pdf)

    warnings: list[str] = []
    out = pymupdf.open()
    toc: list[list[Any]] = []
    attachments: list[tuple[Member, bytes, str]] = []
    pages_per_file: list[dict[str, Any]] = []
    try:
        if req.include_cover:
            with pymupdf.open(sf.fs_path) as cover:
                if cover.needs_pass:
                    cover.authenticate(req.password or "")
                out.insert_pdf(cover)
            toc.append([1, "Cover", 1])
        prev_parts: list[str] = []
        for m, data, desc in payloads:
            doc = _member_as_pdf(m, data, req.convert_office, warnings)
            if doc is None:
                attachments.append((m, data, desc))
                pages_per_file.append({"name": m.path, "pages": 0, "as": "attachment"})
                continue
            try:
                start = out.page_count
                out.insert_pdf(doc)
                parts = m.folder.split("/") if m.folder else []
                common = 0
                while common < min(len(parts), len(prev_parts)) and parts[common] == prev_parts[common]:
                    common += 1
                for depth in range(common, len(parts)):
                    toc.append([depth + 1, parts[depth], start + 1])
                prev_parts = parts
                level = len(parts) + 1
                toc.append([level, Path(m.filename).stem, start + 1])
                for lvl, t, pg, *_rest in doc.get_toc(simple=True):
                    toc.append([level + lvl, t, start + max(1, min(pg, doc.page_count))])
                pages_per_file.append({"name": m.path, "pages": doc.page_count, "as": "pages"})
            finally:
                doc.close()
        if out.page_count == 0:
            raise HTTPException(status_code=422, detail="None of the portfolio's files can be turned into pages")
        try:
            out.set_toc(_valid_toc(toc))
        except Exception:  # noqa: BLE001 - a malformed member outline must not fail the merge
            out.set_toc([e for e in toc if e[0] == 1])
            warnings.append("Some member bookmarks could not be kept")
        if attachments:
            if req.keep_attachments:
                used: set[str] = set()
                for m, data, desc in attachments:
                    key = _unique(m.path, used)
                    used.add(key.lower())
                    out.embfile_add(key, data, filename=m.filename, ufilename=m.filename, desc=desc or "")
                warnings.append(f"{len(attachments)} file(s) could not become pages and were kept as attachments")
            else:
                warnings.append(f"{len(attachments)} file(s) could not become pages and were left out")
        meta = out.metadata or {}
        meta.update({"title": title or Path(sf.name).stem, "creator": "AM PDF Editor"})
        out.set_metadata(meta)
        result_sf = save_doc(out, with_suffix(sf.name, "-merged"))
        page_count = out.page_count
    finally:
        out.close()
    return ToolResult(
        outputs=[file_out(result_sf, page_count)],
        data={
            "page_count": page_count,
            "files": pages_per_file,
            "attachments": [m.path for m, _d, _s in attachments] if req.keep_attachments else [],
        },
        warnings=warnings,
    )


def _valid_toc(toc: list[list[Any]]) -> list[list[Any]]:
    """PyMuPDF requires each level to be at most one deeper than the previous entry."""
    out: list[list[Any]] = []
    prev = 0
    for lvl, title, page in toc:
        lvl = max(1, min(int(lvl), prev + 1))
        out.append([lvl, str(title) or "Untitled", int(page)])
        prev = lvl
    return out

