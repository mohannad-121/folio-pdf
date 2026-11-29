"""Catalog: full-text indexes across many PDFs (Acrobat "Catalog" + "Advanced Search").

How it is stored
----------------
* The main database only describes each index (:class:`app.models.catalog.CatalogIndex`).
* Every owner gets one SQLite file, ``<data_dir>/catalog/<owner-hash>.sqlite``. It holds a
  ``documents`` table (one row per indexed PDF: checksum, metadata, counters, removed flag) and one
  FTS5 virtual table per index, ``fts_<index-hex>``, whose rows are *segments*: the text of one
  page, one comment, one bookmark title, one form field, the document metadata or an attachment
  name, tagged with its scope, page number and (for comments) author. Word positions are left to
  FTS5's own compact posting lists; we only keep the text needed for snippets.
* The PDFs themselves are copied to ``<data_dir>/catalog/<owner-hash>/<doc_id>.pdf`` so an index
  keeps working after the upload sweep removed the original upload.

The tokenizer (Porter stemming or plain ``unicode61``) is fixed when an FTS5 table is created, so
changing it marks the index *needs rebuild*. Removing a document only hides it (like Acrobat);
*purge* drops removed documents for good and VACUUMs the file.

The "embedded index" helpers store a gzip-compressed per-page word list inside a single PDF as the
attachment ``FolioIndex.json.gz`` and answer queries from it, reading only candidate pages.
"""

from __future__ import annotations

import bisect
import csv
import gzip
import hashlib
import html
import io
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import plans
from ..auth import Principal, get_principal
from ..config import settings
from ..db import get_db, iso, session_scope, utcnow
from ..jobs import jobs
from ..models.catalog import CatalogIndex
from ..pdfutil import file_out, find_binary, open_pdf, require_pdf, with_suffix
from ..schemas import JobOut, ToolResult
from ..storage import sanitize_filename, store

router = APIRouter(prefix="/api/catalog", tags=["catalog"])

# ---- plan gating ------------------------------------------------------------------------------

TOOL_TIERS: dict[str, str] = {
    "catalog-search": "pro",
    "catalog-index": "pro",
    "catalog-build": "pro",
    "catalog-embed": "pro",
    "catalog-search-embedded": "pro",
    "catalog-embed-remove": "free",
}
TOOL_LABELS: dict[str, str] = {
    "catalog-search": "Searching your PDF library",
    "catalog-index": "Managing search indexes",
    "catalog-build": "Indexing PDFs for search",
    "catalog-embed": "Embedding a search index in a PDF",
    "catalog-search-embedded": "Searching an embedded index",
    "catalog-embed-remove": "Removing an embedded search index",
}
_IDX = "/api/catalog/indexes/{index_id}"
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/catalog/indexes"): "catalog-index",
    ("PUT", _IDX): "catalog-index",
    ("DELETE", _IDX): "catalog-index",
    ("POST", f"{_IDX}/remove"): "catalog-index",
    ("POST", f"{_IDX}/purge"): "catalog-index",
    ("POST", f"{_IDX}/add"): "catalog-build",
    ("POST", f"{_IDX}/update"): "catalog-build",
    ("POST", f"{_IDX}/rebuild"): "catalog-build",
    ("POST", "/api/catalog/search"): "catalog-search",
    ("POST", "/api/catalog/search/export"): "catalog-search",
    ("POST", "/api/catalog/embed"): "catalog-embed",
    ("POST", "/api/catalog/search-embedded"): "catalog-search-embedded",
    ("POST", "/api/catalog/embed/remove"): "catalog-embed-remove",
}
MULTI_INPUT_TOOLS: set[str] = {"catalog-build"}
NON_TASK_TOOLS: set[str] = {"catalog-index", "catalog-search", "catalog-search-embedded"}
FEATURES: dict[str, list[str]] = {
    "pro": [
        "Catalog: full-text search across your whole PDF library, including comments, bookmarks, "
        "form fields, metadata, attachment names, accessibility tags, signatures and XMP/EXIF metadata",
    ],
}


class CatalogSettings(BaseSettings):
    """``FOLIO_CATALOG_DIR`` moves the index folder (default ``<data_dir>/catalog``)."""

    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    catalog_dir: Path | None = None
    # Documents per index (active + removed-but-not-purged).
    catalog_max_docs: int = 10_000
    # Matching segments read per index and query before grouping (bounds a pathological query).
    catalog_max_rows: int = 20_000


catalog_settings = CatalogSettings()

Scope = Literal[
    "text", "comments", "bookmarks", "fields", "metadata", "attachments", "tags", "signatures", "custom", "xmp"
]
ALL_SCOPES: tuple[str, ...] = (
    "text",
    "comments",
    "bookmarks",
    "fields",
    "metadata",
    "attachments",
    "tags",
    "signatures",
    "custom",
    "xmp",
)
_SCOPE_ORDER = {s: i for i, s in enumerate(ALL_SCOPES)}

EMBED_NAME = "FolioIndex.json.gz"
EMBED_FORMAT = "folio-index"

_TEXT_FLAGS = pymupdf.TEXTFLAGS_TEXT | pymupdf.TEXT_DEHYPHENATE
_MARK_ON, _MARK_OFF = "\x02", "\x03"
_TEN_YEARS = 10 * 365 * 24 * 3600

STOP_WORDS = frozenset(
    """a about above after again against all am an and any are as at be because been before being below
    between both but by can could did do does doing down during each few for from further had has have
    having he her here hers herself him himself his how i if in into is it its itself just me more most
    my myself no nor not now of off on once only or other our ours ourselves out over own same she should
    so some such than that the their theirs them themselves then there these they this those through to
    too under until up very was we were what when where which while who whom why will with would you your
    yours yourself yourselves""".split()
)


# =============================================================================================
# Storage: per-owner SQLite file + document copies
# =============================================================================================


def catalog_root() -> Path:
    root = (catalog_settings.catalog_dir or (settings.data_dir / "catalog")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    _pin(root)
    return root


def _pin(root: Path) -> None:
    """Keep the file store's TTL sweep away from the catalog folder.

    The sweep removes top-level folders of ``data_dir`` whose mtime is older than the TTL. The index
    must outlive idle periods, so we set the folder's mtime ten years ahead after every operation
    (each SQLite write touches the folder again, hence the call after closing connections).
    """
    try:
        now = time.time()
        os.utime(root, (now, now + _TEN_YEARS))
    except OSError:
        pass


def owner_key(owner: str) -> str:
    return hashlib.sha256(owner.encode()).hexdigest()[:24]


def owner_docs_dir(owner: str) -> Path:
    d = catalog_root() / owner_key(owner)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _doc_path(owner: str, doc_id: str) -> Path:
    return owner_docs_dir(owner) / f"{doc_id}.pdf"


def _fts_table(index_id: str) -> str:
    """FTS5 table name for an index (derived from the uuid, so it is always a safe identifier)."""
    try:
        return "fts_" + uuid.UUID(index_id).hex
    except ValueError as e:
        raise HTTPException(status_code=404, detail="Index not found") from e


_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY,
    index_id TEXT NOT NULL,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    page_count INTEGER NOT NULL DEFAULT 0,
    title TEXT, author TEXT, subject TEXT, keywords TEXT, creator TEXT, producer TEXT,
    created TEXT, modified TEXT,
    added_at TEXT NOT NULL,
    indexed_at TEXT,
    deleted INTEGER NOT NULL DEFAULT 0,
    deleted_at TEXT,
    encrypted INTEGER NOT NULL DEFAULT 0,
    segments INTEGER NOT NULL DEFAULT 0,
    text_pages INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',
    note TEXT NOT NULL DEFAULT '',
    last_file_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_documents_index ON documents(index_id, deleted);
CREATE INDEX IF NOT EXISTS ix_documents_checksum ON documents(index_id, checksum);
"""


@contextmanager
def _connect(owner: str) -> Iterator[sqlite3.Connection]:
    root = catalog_root()
    conn = sqlite3.connect(root / f"{owner_key(owner)}.sqlite", timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
        _pin(root)


def _create_fts(conn: sqlite3.Connection, table: str, stemming: str) -> None:
    tokenizer = "porter unicode61 remove_diacritics 2" if stemming == "porter" else "unicode61 remove_diacritics 2"
    conn.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING fts5("
        f"content, doc_id UNINDEXED, page UNINDEXED, scope UNINDEXED, author UNINDEXED, tokenize='{tokenizer}')"
    )


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone() is not None


# ---- busy locks ------------------------------------------------------------------------------

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _index_lock(owner: str, index_id: str) -> threading.Lock:
    key = f"{owner_key(owner)}:{index_id}"
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _acquire(owner: str, index_id: str, wait: float = 5.0) -> threading.Lock:
    lock = _index_lock(owner, index_id)
    if not lock.acquire(timeout=wait):
        raise HTTPException(
            status_code=409, detail="This index is busy (an indexing job is running). Try again shortly."
        )
    return lock


# =============================================================================================
# Request models
# =============================================================================================


class IndexOptions(BaseModel):
    include_comments: bool = True
    include_bookmarks: bool = True
    include_form_fields: bool = True
    include_metadata: bool = True
    include_attachments_names: bool = True
    # Alternate text and /ActualText of structure elements (tagged PDFs).
    include_tags: bool = True
    # Signer name, reason, location and signing date of every signature field.
    include_signatures: bool = True
    # Non-standard Info dictionary keys plus EXIF metadata of embedded JPEG images.
    include_custom_metadata: bool = True
    # Fields of the XMP metadata packet.
    include_xmp: bool = True
    stemming: Literal["porter", "none"] = "porter"
    # Ignore common English words (the, and, of ...) in queries.
    stop_words: bool = False
    # OCR pages without a text layer while indexing (needs Tesseract; skipped with a warning otherwise).
    ocr_missing_text: bool = False


# Options that change what is stored in the FTS table (so a change needs a rebuild).
_BUILD_OPTIONS = (
    "include_comments",
    "include_bookmarks",
    "include_form_fields",
    "include_metadata",
    "include_attachments_names",
    "include_tags",
    "include_signatures",
    "include_custom_metadata",
    "include_xmp",
    "stemming",
    "ocr_missing_text",
)


class IndexIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    options: IndexOptions = Field(default_factory=IndexOptions)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name must not be blank")
        return v


class IndexPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    options: IndexOptions | None = None


class FilesIn(BaseModel):
    file_ids: list[str] = Field(default_factory=list, max_length=500)
    file_id: str | None = None
    password: str | None = None
    # ``update`` only: pair each file with the document it replaces (same order as file_ids).
    doc_ids: list[str] | None = None

    def ids(self) -> list[str]:
        ids = list(self.file_ids)
        if self.file_id and self.file_id not in ids:
            ids.insert(0, self.file_id)
        if not ids:
            raise HTTPException(status_code=400, detail="Provide file_ids to index")
        return ids


class DocIdsIn(BaseModel):
    doc_ids: list[str] = Field(min_length=1, max_length=10_000)


class RebuildIn(BaseModel):
    password: str | None = None


class SearchFilters(BaseModel):
    author: str | None = Field(default=None, max_length=200)
    modified_after: date | None = None
    modified_before: date | None = None
    title_contains: str | None = Field(default=None, max_length=200)

    @field_validator("modified_after", "modified_before", "author", "title_contains", mode="before")
    @classmethod
    def _blank_is_none(cls, v: Any) -> Any:
        return None if isinstance(v, str) and not v.strip() else v


class SearchRequest(BaseModel):
    index_ids: list[str] | Literal["all"] = "all"
    q: str = Field(min_length=1, max_length=1000)
    scope: list[Scope] = Field(default_factory=lambda: list(ALL_SCOPES))
    filters: SearchFilters = Field(default_factory=SearchFilters)
    match_case: bool = False
    whole_words: bool = True
    proximity: int = Field(default=0, ge=0, le=100)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=200)
    max_hits_per_doc: int = Field(default=50, ge=1, le=1000)
    sort: Literal["relevance", "name", "modified"] = "relevance"


class EmbedRequest(BaseModel):
    file_id: str
    password: str | None = None
    min_word_length: int = Field(default=2, ge=1, le=20)
    include_numbers: bool = True


class EmbeddedSearchRequest(BaseModel):
    file_id: str
    q: str = Field(min_length=1, max_length=500)
    password: str | None = None
    match_case: bool = False
    max_hits: int = Field(default=200, ge=1, le=5000)
    # Only report the candidate pages from the word lists (the viewer confirms hits itself).
    candidates_only: bool = False


class EmbedRemoveRequest(BaseModel):
    file_id: str
    password: str | None = None


# =============================================================================================
# Index rows (main database)
# =============================================================================================


def _options(row: CatalogIndex) -> IndexOptions:
    try:
        return IndexOptions.model_validate_json(row.options_json or "{}")
    except ValueError:
        return IndexOptions()


def _public_index(row: CatalogIndex) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "options": _options(row).model_dump(),
        "doc_count": row.doc_count,
        "page_count": row.page_count,
        "deleted_count": row.deleted_count,
        "size_bytes": row.size_bytes,
        "needs_rebuild": bool(row.needs_rebuild),
        "created": iso(row.created_at),
        "updated": iso(row.updated_at),
        "built": iso(row.built_at),
    }


def _get_index(db: Session, owner: str, index_id: str) -> CatalogIndex:
    row = db.get(CatalogIndex, index_id)
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail="Index not found")
    return row


def _counts(conn: sqlite3.Connection, index_id: str) -> dict:
    active = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(page_count), 0), COALESCE(SUM(size), 0) FROM documents "
        "WHERE index_id = ? AND deleted = 0",
        (index_id,),
    ).fetchone()
    deleted = conn.execute("SELECT COUNT(*) FROM documents WHERE index_id = ? AND deleted = 1", (index_id,)).fetchone()
    return {"doc_count": active[0], "page_count": active[1], "size_bytes": active[2], "deleted_count": deleted[0]}


def _apply_counts(row: CatalogIndex, counts: dict, touch: bool = True) -> None:
    """Copy counters onto the index row; ``touch`` marks it updated (off for read-only refreshes)."""
    row.doc_count = counts["doc_count"]
    row.page_count = counts["page_count"]
    row.size_bytes = counts["size_bytes"]
    row.deleted_count = counts["deleted_count"]
    if touch:
        row.updated_at = utcnow()


def _sync_counts_new_session(
    index_id: str, counts: dict, built: bool = False, clear_rebuild: bool = False
) -> dict | None:
    """Store counters on the index row from a job thread (its own session)."""
    with session_scope() as s:
        row = s.get(CatalogIndex, index_id)
        if row is None:
            return None
        _apply_counts(row, counts)
        if built:
            row.built_at = utcnow()
        if clear_rebuild:
            row.needs_rebuild = False
        s.flush()
        return _public_index(row)


# =============================================================================================
# Extraction
# =============================================================================================


@dataclass
class Extracted:
    segments: list[tuple[str, int, str, str | None]] = field(default_factory=list)  # content, page, scope, author
    meta: dict[str, str | None] = field(default_factory=dict)
    text_pages: int = 0
    ocr_pages: int = 0
    warnings: list[str] = field(default_factory=list)


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


_PDF_DATE = re.compile(r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?")


def pdf_date_iso(value: str | None) -> str | None:
    """``D:20240131120000+01'00'`` -> ``2024-01-31T12:00:00`` (time zone ignored)."""
    m = _PDF_DATE.match((value or "").strip())
    if not m:
        return None
    y, mo, d, h, mi, s = (m.group(i) for i in range(1, 7))
    try:
        return (
            f"{int(y):04d}-{int(mo or 1):02d}-{int(d or 1):02d}T{int(h or 0):02d}:{int(mi or 0):02d}:{int(s or 0):02d}"
        )
    except ValueError:
        return None


class _Ocr:
    """Resolves Tesseract once per job; OCRs pages that have no text layer."""

    def __init__(self) -> None:
        self.resolved = False
        self.tessdata: str | None = None
        self.available = False
        self.warned = False

    def text(self, page: pymupdf.Page, warnings: list[str]) -> str:
        if not self.resolved:
            self.resolved = True
            tess = find_binary(settings.tesseract_bin, "tesseract")
            if tess:
                try:
                    from .ocr import _tessdata_dir  # noqa: PLC0415 - sibling helper, only needed with OCR

                    self.tessdata = _tessdata_dir(tess)
                    self.available = bool(self.tessdata)
                except Exception:  # noqa: BLE001
                    self.available = False
        if not self.available:
            if not self.warned:
                warnings.append(
                    "Pages without text were not OCRed: Tesseract is not installed (set FOLIO_TESSERACT_BIN)."
                )
                self.warned = True
            return ""
        try:
            tp = page.get_textpage_ocr(language=settings.ocr_languages, dpi=300, full=True, tessdata=self.tessdata)
            return page.get_text("text", textpage=tp)
        except Exception as e:  # noqa: BLE001
            if not self.warned:
                warnings.append(f"OCR failed on some pages: {e}")
                self.warned = True
            return ""


# ---- tags, signatures, custom metadata, XMP ---------------------------------------------------

_REF = re.compile(r"(\d+)\s+0\s+R")
_MAX_STRUCT_NODES = 200_000
_MAX_EXIF_IMAGES = 200
_MAX_EXIF_BYTES = 40 * 1024 * 1024
_STANDARD_INFO = frozenset(
    {"Title", "Author", "Subject", "Keywords", "Creator", "Producer", "CreationDate", "ModDate", "Trapped"}
)
_EXIF_TAGS = {
    0x010E: "Description",
    0x010F: "Camera make",
    0x0110: "Camera model",
    0x0131: "Software",
    0x0132: "Date taken",
    0x013B: "Artist",
    0x8298: "Copyright",
    0x9C9B: "Title",
    0x9C9C: "Comment",
    0x9C9D: "Author",
    0x9C9E: "Keywords",
    0x9C9F: "Subject",
}
_XMP_SKIP = re.compile(r"(ID|Instance|History|Derived|Ingredients|Manifest|Pantry|Thumbnail)$", re.IGNORECASE)


def _key_text(doc: pymupdf.Document, xref: int, key: str) -> str:
    kind, value = doc.xref_get_key(xref, key)
    return _clean(value) if kind in ("string", "name") else ""


def _key_ref(doc: pymupdf.Document, xref: int, key: str) -> int:
    if not xref:
        return 0
    kind, value = doc.xref_get_key(xref, key)
    if kind == "xref":
        m = _REF.match(value)
        return int(m.group(1)) if m else 0
    return 0


def extract_tags(doc: pymupdf.Document) -> list[tuple[str, int]]:
    """``(text, page)`` for every structure element with ``/Alt``, ``/ActualText`` or ``/E``.

    The structure tree is walked through the object table: children are the indirect references
    in ``/K`` that are themselves structure elements (have ``/S``), so marked-content and object
    references are skipped. Pages come from ``/Pg``, inherited from the parent element.
    """
    try:
        root = _key_ref(doc, doc.pdf_catalog(), "StructTreeRoot")
    except Exception:  # noqa: BLE001
        return []
    if not root:
        return []
    page_of = {doc[i].xref: i + 1 for i in range(doc.page_count)}
    out: list[tuple[str, int]] = []
    seen: set[int] = {root}
    stack: list[tuple[int, int]] = [(root, 0)]
    xref_len = doc.xref_length()
    while stack and len(seen) < _MAX_STRUCT_NODES:
        xref, page = stack.pop()
        pg = _key_ref(doc, xref, "Pg")
        if pg in page_of:
            page = page_of[pg]
        texts: list[str] = []
        for key in ("Alt", "ActualText", "E"):
            t = _key_text(doc, xref, key)
            if t and t not in texts:
                texts.append(t)
        if texts:
            role = _key_text(doc, xref, "S").lstrip("/")
            body = " - ".join(texts)
            out.append((f"{role}: {body}" if role else body, page))
        kind, value = doc.xref_get_key(xref, "K")
        if kind not in ("xref", "array"):
            continue
        kids: list[int] = []
        for m in _REF.finditer(value):
            child = int(m.group(1))
            if 0 < child < xref_len and child not in seen and child not in page_of:
                kids.append(child)
        for child in reversed(kids):
            seen.add(child)
            try:
                if doc.xref_get_key(child, "S")[0] == "name":
                    stack.append((child, page))
            except Exception:  # noqa: BLE001
                continue
    out.sort(key=lambda t: t[1])
    return out


def extract_signatures(doc: pymupdf.Document) -> list[tuple[str, int, str | None]]:
    """``(text, page, signer)`` for every signed signature field (from its ``/V`` signature dict)."""
    out: list[tuple[str, int, str | None]] = []
    done: set[int] = set()
    for pno, page in enumerate(doc):
        for w in page.widgets(types=[pymupdf.PDF_WIDGET_TYPE_SIGNATURE]) or []:
            sig = _key_ref(doc, w.xref, "V") or _key_ref(doc, _key_ref(doc, w.xref, "Parent"), "V")
            if not sig or sig in done:
                continue
            done.add(sig)
            name = _key_text(doc, sig, "Name")
            when = pdf_date_iso(_key_text(doc, sig, "M"))
            parts = [f"Field: {_clean(w.field_name)}" if w.field_name else ""]
            for label, value in (
                ("Signed by", name),
                ("Reason", _key_text(doc, sig, "Reason")),
                ("Location", _key_text(doc, sig, "Location")),
                ("Contact", _key_text(doc, sig, "ContactInfo")),
                ("Date", when.replace("T", " ") if when else ""),
            ):
                if value:
                    parts.append(f"{label}: {value}")
            body = " | ".join(p for p in parts if p)
            if body:
                out.append((body, pno + 1, name or None))
    return out


def extract_custom_info(doc: pymupdf.Document) -> list[str]:
    """``Key: value`` for every non-standard key of the document Info dictionary."""
    try:
        info = _key_ref(doc, -1, "Info")
        if not info:
            return []
        keys = doc.xref_get_keys(info)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for key in keys:
        if key in _STANDARD_INFO:
            continue
        value = _key_text(doc, info, key)
        if value:
            out.append(f"{key}: {value}")
    return out


def _exif_value(v: Any) -> str:
    if isinstance(v, bytes):
        try:
            v = v.decode("utf-16-le") if v[1:2] == b"\x00" else v.decode("utf-8")
        except UnicodeDecodeError:
            return ""
    return _clean(str(v).replace("\x00", ""))


def extract_image_exif(doc: pymupdf.Document) -> list[tuple[str, int]]:
    """``(text, page)`` with the EXIF fields (camera, date, author, copyright...) of embedded JPEGs."""
    try:
        from PIL import Image  # noqa: PLC0415 - Pillow is only needed for this scope
    except ImportError:
        return []
    out: list[tuple[str, int]] = []
    seen: set[int] = set()
    read = 0
    for pno, page in enumerate(doc):
        for img in page.get_images(full=True):
            xref = img[0]
            if xref in seen or len(seen) >= _MAX_EXIF_IMAGES or read > _MAX_EXIF_BYTES:
                continue
            seen.add(xref)
            if "DCT" not in str(img[8] if len(img) > 8 else "") and "DCT" not in doc.xref_get_key(xref, "Filter")[1]:
                continue
            try:
                raw = doc.xref_stream_raw(xref) or b""
                read += len(raw)
                with Image.open(io.BytesIO(raw)) as im:
                    exif = im.getexif()
            except Exception:  # noqa: BLE001
                continue
            parts = []
            for tag, label in _EXIF_TAGS.items():
                value = _exif_value(exif.get(tag)) if tag in exif else ""
                if value:
                    parts.append(f"{label}: {value}")
            if parts:
                out.append(("Image " + " | ".join(parts), pno + 1))
    return out


def extract_xmp(doc: pymupdf.Document) -> list[str]:
    """``field: value`` for the leaf values of the XMP packet (ids and history are skipped)."""
    try:
        packet = doc.get_xml_metadata() or ""
    except Exception:  # noqa: BLE001
        return []
    if not packet.strip() or len(packet) > 4_000_000 or "<!DOCTYPE" in packet or "<!ENTITY" in packet:
        return []  # no packet, oversized, or entity declarations (never expanded)
    import xml.etree.ElementTree as ElementTree  # noqa: PLC0415

    body = packet.strip().strip("\x00")
    body = re.sub(r"<\?xpacket[^>]*\?>", "", body).strip()
    try:
        tree = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return []

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].split(":")[-1]

    rdf_structure = {"RDF", "Description", "Alt", "Bag", "Seq", "li", "xmpmeta"}
    values: dict[str, list[str]] = {}

    def walk(el, owner: str | None, depth: int) -> None:
        if depth > 40:
            return
        name = local(el.tag)
        if name == "Description":
            for attr, val in el.attrib.items():
                key = local(attr)
                if key != "about" and _clean(val):
                    values.setdefault(key, []).append(_clean(val))
        key = owner if name in rdf_structure else name
        children = list(el)
        if not children:
            text = _clean(el.text)
            if text and key and key not in rdf_structure:
                values.setdefault(key, []).append(text)
            return
        for c in children:
            walk(c, key, depth + 1)

    walk(tree, None, 0)
    out = []
    for key, vals in values.items():
        if _XMP_SKIP.search(key):
            continue
        out.append(f"{key}: {', '.join(dict.fromkeys(vals))}")
    return out


def extract(doc: pymupdf.Document, opts: IndexOptions, ocr: _Ocr | None = None) -> Extracted:
    """Collect every searchable segment of a PDF according to the index options.

    Page text comes from PyMuPDF's text extraction (de-hyphenated, whitespace collapsed). Comments
    are the ``/Contents`` (plus ``/Subj``) of markup annotations with their ``/T`` author; bookmark
    titles are attributed to their target page; form fields are indexed as ``name: value``; the
    Info dictionary becomes one metadata segment; attachment names come from the EmbeddedFiles name
    tree and from file-attachment annotations. Tagged PDFs add the alternate / actual text of
    their structure elements, signed fields add the signer, reason, location and date, and the
    ``custom`` and ``xmp`` scopes hold non-standard Info keys, JPEG EXIF fields and XMP values.
    """
    out = Extracted()
    md = doc.metadata or {}
    out.meta = {
        "title": _clean(md.get("title")) or None,
        "author": _clean(md.get("author")) or None,
        "subject": _clean(md.get("subject")) or None,
        "keywords": _clean(md.get("keywords")) or None,
        "creator": _clean(md.get("creator")) or None,
        "producer": _clean(md.get("producer")) or None,
        "created": pdf_date_iso(md.get("creationDate")),
        "modified": pdf_date_iso(md.get("modDate")),
    }
    seen_attachments: set[str] = set()
    for pno, page in enumerate(doc):
        pn = pno + 1
        text = page.get_text("text", flags=_TEXT_FLAGS)
        if not text.strip() and opts.ocr_missing_text and ocr is not None and page.get_images():
            text = ocr.text(page, out.warnings)
            if text.strip():
                out.ocr_pages += 1
        text = _clean(text)
        if text:
            out.segments.append((text, pn, "text", None))
            out.text_pages += 1
        if opts.include_comments or opts.include_attachments_names:
            for annot in page.annots() or []:
                kind = annot.type[1]
                if kind in ("Popup", "Link", "Widget"):
                    continue
                info = annot.info or {}
                author = _clean(info.get("title")) or None
                if kind == "FileAttachment" and opts.include_attachments_names:
                    try:
                        finfo = annot.file_info or {}
                    except Exception:  # noqa: BLE001
                        finfo = {}
                    label = _clean(
                        " ".join(x for x in (finfo.get("filename"), finfo.get("description") or finfo.get("desc")) if x)
                    )
                    if label:
                        out.segments.append((label, pn, "attachments", author))
                        seen_attachments.add(_clean(finfo.get("filename")))
                if not opts.include_comments:
                    continue
                content = _clean(info.get("content"))
                subject = _clean(info.get("subject"))
                parts = [content]
                if subject and subject.lower() not in (kind.lower(), content.lower()):
                    parts.insert(0, subject)
                body = " - ".join(p for p in parts if p)
                if body:
                    out.segments.append((body, pn, "comments", author))
        if opts.include_form_fields:
            for w in page.widgets() or []:
                name = _clean(w.field_name)
                if w.field_type == pymupdf.PDF_WIDGET_TYPE_BUTTON:
                    continue
                value = w.field_value
                if isinstance(value, (list, tuple)):
                    value = ", ".join(str(v) for v in value)
                value = _clean(str(value)) if value not in (None, False) else ""
                label = _clean(w.field_label)
                pieces = [f"{name}: {value}" if value else name]
                if label and label != name:
                    pieces.append(f"({label})")
                body = " ".join(p for p in pieces if p)
                if body:
                    out.segments.append((body, pn, "fields", None))
    if opts.include_bookmarks:
        for _lvl, title, pg, *_ in doc.get_toc(simple=True):
            title = _clean(title)
            if title:
                out.segments.append((title, max(int(pg), 0), "bookmarks", None))
    if opts.include_metadata:
        labels = (
            ("Title", "title"),
            ("Author", "author"),
            ("Subject", "subject"),
            ("Keywords", "keywords"),
            ("Creator", "creator"),
            ("Producer", "producer"),
        )
        body = " | ".join(f"{lab}: {out.meta[key]}" for lab, key in labels if out.meta.get(key))
        if body:
            out.segments.append((body, 0, "metadata", out.meta.get("author")))
    if opts.include_attachments_names:
        try:
            names = doc.embfile_names()
        except Exception:  # noqa: BLE001
            names = []
        for n in names:
            if n == EMBED_NAME:
                continue
            try:
                info = doc.embfile_info(n)
            except Exception:  # noqa: BLE001
                info = {}
            fname = _clean(info.get("filename") or info.get("ufilename") or n)
            if fname in seen_attachments:
                continue
            body = _clean(" ".join(x for x in (fname, info.get("description") or info.get("desc")) if x))
            if body:
                out.segments.append((body, 0, "attachments", None))
    if opts.include_tags:
        out.segments.extend((text, pn, "tags", None) for text, pn in extract_tags(doc))
    if opts.include_signatures:
        out.segments.extend((text, pn, "signatures", signer) for text, pn, signer in extract_signatures(doc))
    if opts.include_custom_metadata:
        custom = extract_custom_info(doc)
        if custom:
            out.segments.append((" | ".join(custom), 0, "custom", None))
        out.segments.extend((text, pn, "custom", None) for text, pn in extract_image_exif(doc))
    if opts.include_xmp:
        xmp = extract_xmp(doc)
        if xmp:
            out.segments.append((" | ".join(xmp), 0, "xmp", None))
    return out


# =============================================================================================
# Indexing (runs inside jobs)
# =============================================================================================


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _open_path(path: Path, password: str | None) -> tuple[pymupdf.Document, bool]:
    doc = pymupdf.open(path)
    encrypted = bool(doc.needs_pass)
    if doc.needs_pass and (not password or not doc.authenticate(password)):
        doc.close()
        raise HTTPException(status_code=401, detail="password protected (provide the password)")
    return doc, encrypted


def _insert_segments(conn: sqlite3.Connection, table: str, doc_id: str, ex: Extracted) -> None:
    conn.executemany(
        f"INSERT INTO {table}(content, doc_id, page, scope, author) VALUES (?, ?, ?, ?, ?)",
        [(content, doc_id, page, scope, author) for content, page, scope, author in ex.segments],
    )


def _write_doc_row(
    conn: sqlite3.Connection,
    doc_id: str,
    index_id: str,
    name: str,
    checksum: str,
    size: int,
    page_count: int,
    ex: Extracted,
    encrypted: bool,
    replace: bool,
) -> None:
    now = iso(utcnow())
    m = ex.meta
    values = (
        name,
        checksum,
        size,
        page_count,
        m.get("title"),
        m.get("author"),
        m.get("subject"),
        m.get("keywords"),
        m.get("creator"),
        m.get("producer"),
        m.get("created"),
        m.get("modified"),
        now,
        int(encrypted),
        len(ex.segments),
        ex.text_pages,
        "ok",
        "; ".join(ex.warnings),
    )
    if replace:
        conn.execute(
            "UPDATE documents SET name=?, checksum=?, size=?, page_count=?, title=?, author=?, subject=?, keywords=?, "
            "creator=?, producer=?, created=?, modified=?, indexed_at=?, encrypted=?, segments=?, text_pages=?, "
            "status=?, "
            "note=?, deleted=0, deleted_at=NULL, last_file_id=NULL WHERE doc_id=?",
            (*values, doc_id),
        )
    else:
        conn.execute(
            "INSERT INTO documents(name, checksum, size, page_count, title, author, subject, keywords, creator, "
            "producer, "
            "created, modified, indexed_at, encrypted, segments, text_pages, status, note, doc_id, index_id, added_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (*values, doc_id, index_id, now),
        )


@dataclass
class _Source:
    file_id: str
    name: str
    path: Path
    size: int


def _sources(file_ids: list[str], principal: Principal) -> list[_Source]:
    """Validate uploads (must be PDFs within the plan's file-size limit)."""
    limit_mb = plans.limits_for(principal.tier)["max_file_mb"] if settings.billing_enabled else None
    out: list[_Source] = []
    for fid in dict.fromkeys(file_ids):
        sf = require_pdf(fid)
        if limit_mb is not None and sf.size > limit_mb * 1024 * 1024:
            raise HTTPException(
                status_code=413, detail=f"{sf.name} is larger than your plan's {limit_mb} MB file limit"
            )
        out.append(_Source(fid, sf.name, sf.fs_path, sf.size))
    return out


def _index_one(
    conn: sqlite3.Connection,
    owner: str,
    index_id: str,
    table: str,
    opts: IndexOptions,
    src: _Source,
    password: str | None,
    ocr: _Ocr,
    doc_id: str | None = None,
    checksum: str | None = None,
) -> dict:
    """Extract one PDF into the index; ``doc_id`` given = replace that document in place."""
    checksum = checksum or _sha256(src.path)
    doc, encrypted = _open_path(src.path, password)
    try:
        ex = extract(doc, opts, ocr)
        page_count = doc.page_count
    finally:
        doc.close()
    replace = doc_id is not None
    doc_id = doc_id or uuid.uuid4().hex
    target = _doc_path(owner, doc_id)
    tmp = target.with_suffix(".tmp")
    shutil.copyfile(src.path, tmp)
    os.replace(tmp, target)
    if replace:
        conn.execute(f"DELETE FROM {table} WHERE doc_id = ?", (doc_id,))
    _insert_segments(conn, table, doc_id, ex)
    _write_doc_row(conn, doc_id, index_id, src.name, checksum, src.size, page_count, ex, encrypted, replace)
    conn.commit()
    return {
        "doc_id": doc_id,
        "name": src.name,
        "pages": page_count,
        "segments": len(ex.segments),
        "text_pages": ex.text_pages,
        "ocr_pages": ex.ocr_pages,
        "warnings": ex.warnings,
    }


def _check_capacity(owner: str, index_id: str, adding: int) -> None:
    with _connect(owner) as conn:
        n = conn.execute("SELECT COUNT(*) FROM documents WHERE index_id = ?", (index_id,)).fetchone()[0]
    if n + adding > catalog_settings.catalog_max_docs:
        raise HTTPException(
            status_code=400,
            detail=f"An index holds at most {catalog_settings.catalog_max_docs} documents (it has {n}). "
            "Purge it or create another index.",
        )


def _run_locked(lock: threading.Lock, work):
    """Wrap a job so the index lock taken by the request is released when the job ends."""

    def run(progress):
        try:
            return work(progress)
        finally:
            lock.release()

    return run


def _submit(lock: threading.Lock, work) -> JobOut:
    try:
        return jobs.submit(_run_locked(lock, work))
    except Exception:
        lock.release()
        raise


# =============================================================================================
# Index CRUD
# =============================================================================================


@router.post("/indexes")
def create_index(body: IndexIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Create an empty index (its FTS5 table uses the chosen tokenizer)."""
    row = CatalogIndex(
        id=str(uuid.uuid4()),
        owner=principal.subject,
        name=body.name,
        description=body.description.strip(),
        options_json=body.options.model_dump_json(),
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"An index named {body.name!r} already exists") from e
    with _connect(principal.subject) as conn:
        _create_fts(conn, _fts_table(row.id), body.options.stemming)
    return {"index": _public_index(row)}


@router.get("/indexes")
def list_indexes(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    rows = db.scalars(select(CatalogIndex).where(CatalogIndex.owner == principal.subject).order_by(CatalogIndex.name))
    return {"indexes": [_public_index(r) for r in rows]}


def _public_doc(r: sqlite3.Row) -> dict:
    return {
        "doc_id": r["doc_id"],
        "name": r["name"],
        "pages": r["page_count"],
        "size": r["size"],
        "title": r["title"],
        "author": r["author"],
        "created": r["created"],
        "modified": r["modified"],
        "added": r["added_at"],
        "indexed": r["indexed_at"],
        "segments": r["segments"],
        "text_pages": r["text_pages"],
        "encrypted": bool(r["encrypted"]),
        "status": "removed" if r["deleted"] else r["status"],
        "note": r["note"],
        "checksum": r["checksum"],
    }


@router.get("/indexes/{index_id}")
def get_index(index_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Index statistics: counters, per-scope segment counts, file size and the document list."""
    row = _get_index(db, principal.subject, index_id)
    table = _fts_table(row.id)
    with _connect(principal.subject) as conn:
        docs = conn.execute(
            "SELECT * FROM documents WHERE index_id = ? ORDER BY name COLLATE NOCASE", (row.id,)
        ).fetchall()
        scope_counts = {s: 0 for s in ALL_SCOPES}
        if _has_table(conn, table):
            for scope, n in conn.execute(
                f"SELECT {table}.scope, COUNT(*) FROM {table} JOIN documents d ON d.doc_id = {table}.doc_id "
                f"WHERE d.deleted = 0 GROUP BY {table}.scope"
            ):
                scope_counts[scope] = n
        counts = _counts(conn, row.id)
    _apply_counts(row, counts, touch=False)
    db_file = catalog_root() / f"{owner_key(principal.subject)}.sqlite"
    return {
        "index": _public_index(row),
        "segments": scope_counts,
        "database_bytes": db_file.stat().st_size if db_file.exists() else 0,
        "documents": [_public_doc(d) for d in docs],
    }


@router.put("/indexes/{index_id}")
def update_index(
    index_id: str, body: IndexPatch, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Rename / re-describe an index or change its options (content options need a rebuild)."""
    row = _get_index(db, principal.subject, index_id)
    warnings: list[str] = []
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="Name must not be blank")
        row.name = name
    if body.description is not None:
        row.description = body.description.strip()
    if body.options is not None:
        old = _options(row)
        if (
            any(getattr(old, k) != getattr(body.options, k) for k in _BUILD_OPTIONS)
            and row.doc_count + row.deleted_count
        ):
            row.needs_rebuild = True
            warnings.append("Indexing options changed: rebuild the index to apply them to existing documents.")
        row.options_json = body.options.model_dump_json()
    row.updated_at = utcnow()
    try:
        db.flush()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"An index named {row.name!r} already exists") from e
    return {"index": _public_index(row), "warnings": warnings}


@router.delete("/indexes/{index_id}")
def delete_index(index_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Delete an index, its FTS table and its stored document copies."""
    owner = principal.subject
    row = _get_index(db, owner, index_id)
    lock = _acquire(owner, row.id)
    try:
        with _connect(owner) as conn:
            ids = [r[0] for r in conn.execute("SELECT doc_id FROM documents WHERE index_id = ?", (row.id,))]
            conn.execute(f"DROP TABLE IF EXISTS {_fts_table(row.id)}")
            conn.execute("DELETE FROM documents WHERE index_id = ?", (row.id,))
        for doc_id in ids:
            _doc_path(owner, doc_id).unlink(missing_ok=True)
        db.delete(row)
    finally:
        lock.release()
    return {"deleted": index_id, "documents_removed": len(ids)}


# =============================================================================================
# Add / update / remove / rebuild / purge
# =============================================================================================


@router.post("/indexes/{index_id}/add", response_model=JobOut)
def add_documents(
    index_id: str, req: FilesIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Index uploaded PDFs (a job). Identical files already in the index are skipped."""
    owner = principal.subject
    row = _get_index(db, owner, index_id)
    srcs = _sources(req.ids(), principal)
    _check_capacity(owner, row.id, len(srcs))
    opts, table = _options(row), _fts_table(row.id)
    password = req.password
    lock = _acquire(owner, row.id)

    def work(progress) -> ToolResult:
        added: list[dict] = []
        skipped: list[dict] = []
        warnings: list[str] = []
        ocr = _Ocr()
        with _connect(owner) as conn:
            _create_fts(conn, table, opts.stemming)
            known = {
                r[0]: r[1]
                for r in conn.execute(
                    "SELECT checksum, name FROM documents WHERE index_id = ? AND deleted = 0", (row.id,)
                )
            }
            for i, src in enumerate(srcs):
                progress(i / max(len(srcs), 1), f"Indexing {src.name}")
                checksum = _sha256(src.path)
                if checksum in known:
                    skipped.append({"name": src.name, "reason": f"already indexed as {known[checksum]}"})
                    continue
                try:
                    info = _index_one(conn, owner, row.id, table, opts, src, password, ocr, checksum=checksum)
                except HTTPException as e:
                    skipped.append({"name": src.name, "reason": str(e.detail)})
                    continue
                except Exception as e:  # noqa: BLE001 - one broken PDF must not abort the batch
                    skipped.append({"name": src.name, "reason": f"could not be read: {e}"})
                    continue
                known[checksum] = src.name
                warnings.extend(f"{src.name}: {w}" for w in info.pop("warnings"))
                added.append(info)
            counts = _counts(conn, row.id)
        index = _sync_counts_new_session(row.id, counts, built=True)
        warnings.extend(f"{s['name']} was skipped: {s['reason']}" for s in skipped)
        return ToolResult(
            data={"index": index, "added": added, "skipped": skipped}, warnings=list(dict.fromkeys(warnings))
        )

    return _submit(lock, work)


@router.post("/indexes/{index_id}/update", response_model=JobOut)
def update_documents(
    index_id: str, req: FilesIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Re-index changed documents (a job).

    Each upload is matched to an indexed document (by ``doc_ids`` when given, else by file name).
    When the SHA-256 checksum differs, the stored copy and its segments are replaced; unchanged
    files are left alone and unmatched files are added.
    """
    owner = principal.subject
    row = _get_index(db, owner, index_id)
    srcs = _sources(req.ids(), principal)
    if req.doc_ids is not None and len(req.doc_ids) != len(srcs):
        raise HTTPException(status_code=400, detail="doc_ids must pair one document with each file")
    opts, table = _options(row), _fts_table(row.id)
    password, pairs = req.password, req.doc_ids
    with _connect(owner) as conn:
        docs = conn.execute(
            "SELECT doc_id, name, checksum, deleted FROM documents WHERE index_id = ?", (row.id,)
        ).fetchall()
    by_id = {d["doc_id"]: d for d in docs}
    if pairs:
        unknown = [d for d in pairs if d not in by_id]
        if unknown:
            raise HTTPException(status_code=404, detail=f"Document {unknown[0]} is not in this index")
    new_docs = sum(
        1 for i, s in enumerate(srcs) if not (pairs and pairs[i]) and not any(d["name"] == s.name for d in docs)
    )
    _check_capacity(owner, row.id, new_docs)
    lock = _acquire(owner, row.id)

    def work(progress) -> ToolResult:
        updated: list[dict] = []
        unchanged: list[dict] = []
        added: list[dict] = []
        skipped: list[dict] = []
        warnings: list[str] = []
        ocr = _Ocr()
        with _connect(owner) as conn:
            _create_fts(conn, table, opts.stemming)
            by_name: dict[str, sqlite3.Row] = {}
            for d in docs:  # prefer active documents when names repeat
                if d["name"] not in by_name or not d["deleted"]:
                    by_name[d["name"]] = d
            for i, src in enumerate(srcs):
                progress(i / max(len(srcs), 1), f"Checking {src.name}")
                target = by_id.get(pairs[i]) if pairs else by_name.get(src.name)
                checksum = _sha256(src.path)
                if target is not None and target["checksum"] == checksum and not target["deleted"]:
                    unchanged.append({"doc_id": target["doc_id"], "name": src.name})
                    continue
                try:
                    info = _index_one(
                        conn,
                        owner,
                        row.id,
                        table,
                        opts,
                        src,
                        password,
                        ocr,
                        doc_id=target["doc_id"] if target is not None else None,
                        checksum=checksum,
                    )
                except HTTPException as e:
                    skipped.append({"name": src.name, "reason": str(e.detail)})
                    continue
                except Exception as e:  # noqa: BLE001
                    skipped.append({"name": src.name, "reason": f"could not be read: {e}"})
                    continue
                warnings.extend(f"{src.name}: {w}" for w in info.pop("warnings"))
                (updated if target is not None else added).append(info)
            counts = _counts(conn, row.id)
        index = _sync_counts_new_session(row.id, counts, built=True)
        warnings.extend(f"{s['name']} was skipped: {s['reason']}" for s in skipped)
        return ToolResult(
            data={"index": index, "updated": updated, "unchanged": unchanged, "added": added, "skipped": skipped},
            warnings=list(dict.fromkeys(warnings)),
        )

    return _submit(lock, work)


@router.post("/indexes/{index_id}/remove")
def remove_documents(
    index_id: str, req: DocIdsIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Mark documents as removed: they vanish from search at once and are dropped by *purge*."""
    owner = principal.subject
    row = _get_index(db, owner, index_id)
    lock = _acquire(owner, row.id)
    try:
        with _connect(owner) as conn:
            known = {r[0] for r in conn.execute("SELECT doc_id FROM documents WHERE index_id = ?", (row.id,))}
            missing = [d for d in req.doc_ids if d not in known]
            if missing:
                raise HTTPException(status_code=404, detail=f"Document {missing[0]} is not in this index")
            now = iso(utcnow())
            conn.executemany(
                "UPDATE documents SET deleted = 1, deleted_at = ? WHERE doc_id = ? AND deleted = 0",
                [(now, d) for d in dict.fromkeys(req.doc_ids)],
            )
            counts = _counts(conn, row.id)
    finally:
        lock.release()
    _apply_counts(row, counts)
    return {"index": _public_index(row), "removed": len(set(req.doc_ids))}


@router.post("/indexes/{index_id}/rebuild", response_model=JobOut)
def rebuild_index(
    index_id: str,
    req: RebuildIn | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Rebuild the FTS table from the stored copies with the current options (a job).

    The new table is filled beside the old one and swapped in at the end, so searches keep working
    during the rebuild. Removed documents are purged on the way.
    """
    owner = principal.subject
    row = _get_index(db, owner, index_id)
    opts, table = _options(row), _fts_table(row.id)
    password = req.password if req else None
    lock = _acquire(owner, row.id)

    def work(progress) -> ToolResult:
        warnings: list[str] = []
        failed: list[dict] = []
        ocr = _Ocr()
        new_table = table + "_new"
        rebuilt = 0
        with _connect(owner) as conn:
            purged = _purge_deleted(conn, owner, row.id, table)
            conn.execute(f"DROP TABLE IF EXISTS {new_table}")
            _create_fts(conn, new_table, opts.stemming)
            docs = conn.execute("SELECT * FROM documents WHERE index_id = ? ORDER BY name", (row.id,)).fetchall()
            for i, d in enumerate(docs):
                progress(i / max(len(docs), 1), f"Re-indexing {d['name']}")
                path = _doc_path(owner, d["doc_id"])
                try:
                    if not path.exists():
                        raise HTTPException(status_code=404, detail="stored copy is missing")
                    pdf, encrypted = _open_path(path, password)
                    try:
                        ex = extract(pdf, opts, ocr)
                        pages = pdf.page_count
                    finally:
                        pdf.close()
                except Exception as e:  # noqa: BLE001 - keep going; the document keeps its old segments
                    reason = str(e.detail) if isinstance(e, HTTPException) else f"could not be read: {e}"
                    status = "needs_password" if isinstance(e, HTTPException) and e.status_code == 401 else "error"
                    failed.append({"doc_id": d["doc_id"], "name": d["name"], "reason": reason})
                    conn.execute(
                        "UPDATE documents SET status = ?, note = ? WHERE doc_id = ?", (status, reason, d["doc_id"])
                    )
                    if _has_table(conn, table):
                        conn.execute(
                            f"INSERT INTO {new_table}(content, doc_id, page, scope, author) "
                            f"SELECT content, doc_id, page, scope, author FROM {table} WHERE doc_id = ?",
                            (d["doc_id"],),
                        )
                    continue
                _insert_segments(conn, new_table, d["doc_id"], ex)
                _write_doc_row(
                    conn, d["doc_id"], row.id, d["name"], d["checksum"], d["size"], pages, ex, encrypted, replace=True
                )
                warnings.extend(f"{d['name']}: {w}" for w in ex.warnings)
                rebuilt += 1
            conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.execute(f"ALTER TABLE {new_table} RENAME TO {table}")
            conn.execute(f"INSERT INTO {table}({table}) VALUES ('optimize')")
            counts = _counts(conn, row.id)
        index = _sync_counts_new_session(row.id, counts, built=True, clear_rebuild=True)
        warnings.extend(f"{f['name']} could not be re-indexed: {f['reason']}" for f in failed)
        return ToolResult(
            data={"index": index, "rebuilt": rebuilt, "failed": failed, "purged": purged},
            warnings=list(dict.fromkeys(warnings)),
        )

    return _submit(lock, work)


def _purge_deleted(conn: sqlite3.Connection, owner: str, index_id: str, table: str) -> int:
    ids = [r[0] for r in conn.execute("SELECT doc_id FROM documents WHERE index_id = ? AND deleted = 1", (index_id,))]
    if not ids:
        return 0
    if _has_table(conn, table):
        conn.executemany(f"DELETE FROM {table} WHERE doc_id = ?", [(d,) for d in ids])
    conn.executemany("DELETE FROM documents WHERE doc_id = ?", [(d,) for d in ids])
    conn.commit()
    for d in ids:
        _doc_path(owner, d).unlink(missing_ok=True)
    return len(ids)


@router.post("/indexes/{index_id}/purge")
def purge_index(index_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Drop removed documents (segments, rows and stored copies), merge FTS segments and VACUUM."""
    owner = principal.subject
    row = _get_index(db, owner, index_id)
    table = _fts_table(row.id)
    db_file = catalog_root() / f"{owner_key(owner)}.sqlite"
    lock = _acquire(owner, row.id)
    try:
        with _connect(owner) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            before = db_file.stat().st_size if db_file.exists() else 0
            purged = _purge_deleted(conn, owner, row.id, table)
            if _has_table(conn, table):
                conn.execute(f"INSERT INTO {table}({table}) VALUES ('optimize')")
            conn.commit()
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            counts = _counts(conn, row.id)
        after = db_file.stat().st_size if db_file.exists() else 0
    finally:
        lock.release()
    _apply_counts(row, counts)
    return {
        "index": _public_index(row),
        "purged": purged,
        "database_bytes_before": before,
        "database_bytes_after": after,
    }


# =============================================================================================
# Search
# =============================================================================================

_TOKEN = re.compile(r'"[^"]*"\*?|\(|\)|[^\s()"]+')
_BAREWORD = re.compile(r"^[A-Za-z0-9_\u0080-\U0010ffff]+$")
_OPERATORS = ("AND", "OR", "NOT")


@dataclass
class ParsedQuery:
    fts: str
    literals: list[str]  # positive words/phrases (no wildcards), for match-case checks
    dropped: list[str]
    notes: list[str] = field(default_factory=list)  # user-facing warnings about the rewrite


def _quote(word: str) -> str:
    return '"' + word.replace('"', '""') + '"'


def build_fts_query(q: str, *, whole_words: bool = True, stop_words: bool = False, proximity: int = 0) -> ParsedQuery:
    """Turn a user query into a safe FTS5 MATCH expression.

    Phrases (``"..."``), ``AND`` / ``OR`` / ``NOT``, parentheses, ``prefix*`` and ``NEAR(...)`` keep
    their FTS5 meaning. Words with punctuation are quoted (``e-mail`` -> ``"e-mail"``), stop words are
    dropped on request, *whole words off* turns words into prefix searches and a proximity turns
    a plain list of terms into ``NEAR(a b c, N)``.
    """
    q = q.strip()
    if "NEAR(" in q:  # hand-written NEAR groups are passed through untouched
        literals = [phrase or word for phrase, word in re.findall(r'"([^"]+)"|(\w+)', q)]
        return ParsedQuery(q, [w for w in literals if w and w != "NEAR" and not w.isdigit()], [])
    out: list[str] = []
    literals: list[str] = []
    dropped: list[str] = []
    negate = False
    for tok in _TOKEN.findall(q):
        if tok in ("(", ")"):
            out.append(tok)
            continue
        if tok in _OPERATORS:
            out.append(tok)
            negate = tok == "NOT"
            continue
        if tok == "*" and out and out[-1] not in ("(", ")", *_OPERATORS):
            out[-1] += "*"
            continue
        if tok.startswith('"'):
            prefix = tok.endswith("*")
            inner = tok.rstrip("*")[1:-1].strip()
            if not inner:
                continue
            out.append(_quote(inner) + ("*" if prefix else ""))
            if not negate and not prefix:
                literals.append(inner)
            negate = False
            continue
        prefix = tok.endswith("*")
        word = tok.rstrip("*")
        if not word:
            continue
        if stop_words and not prefix and word.lower() in STOP_WORDS:
            dropped.append(word)
            continue
        term = word if _BAREWORD.match(word) else _quote(word)
        if not whole_words or prefix:
            term += "*"
        elif not negate:
            literals.append(word)
        out.append(term)
        negate = False
    # Drop operators left dangling by removed stop words / stray punctuation.
    cleaned: list[str] = []
    for tok in out:
        if tok in _OPERATORS and (not cleaned or cleaned[-1] in (*_OPERATORS, "(")):
            continue
        if tok == ")" and cleaned and cleaned[-1] in _OPERATORS:
            cleaned.pop()
        if tok == ")" and cleaned and cleaned[-1] == "(":
            cleaned.pop()
            continue
        cleaned.append(tok)
    while cleaned and cleaned[-1] in (*_OPERATORS, "("):
        cleaned.pop()
    cleaned = _balance_parens(cleaned)
    terms = [t for t in cleaned if t not in ("(", ")", *_OPERATORS)]
    if not terms:
        raise HTTPException(
            status_code=400, detail="The query has no searchable words" + (" (only stop words)" if dropped else "")
        )
    notes: list[str] = []
    if proximity and len(terms) > 1:
        if len(terms) == len(cleaned):
            return ParsedQuery(f"NEAR({' '.join(terms)}, {proximity})", literals, dropped)
        notes.append(
            "Proximity only applies to a plain list of words; it was ignored because the query uses operators."
        )
    return ParsedQuery(" ".join(_explicit_and(cleaned)), literals, dropped, notes)


def _balance_parens(tokens: list[str]) -> list[str]:
    """Drop unmatched ``)`` and close any ``(`` left open, so FTS5 sees balanced groups."""
    out: list[str] = []
    depth = 0
    for tok in tokens:
        if tok == "(":
            depth += 1
        elif tok == ")":
            if depth == 0:
                continue
            depth -= 1
        out.append(tok)
    return out + [")"] * depth


def _explicit_and(tokens: list[str]) -> list[str]:
    """Insert ``AND`` between adjacent operands.

    FTS5 accepts implicit AND between plain terms (``a b``) but rejects it next to a parenthesised
    group (``(a OR b) c`` is a syntax error), so every implicit AND is spelled out.
    """
    out: list[str] = []
    for tok in tokens:
        starts_operand = tok not in (")", *_OPERATORS)
        if out and starts_operand and out[-1] not in ("(", *_OPERATORS):
            out.append("AND")
        out.append(tok)
    return out


_QUERY_KEYWORDS = {"AND", "OR", "NOT", "NEAR"}


def _literal_query(q: str) -> str:
    """Fallback for unparsable queries: every word is required, operator keywords are dropped."""
    words = [w for w in re.findall(r"\w+", q) if w not in _QUERY_KEYWORDS]
    if "NEAR" in q:  # the distance argument of a broken NEAR(...) is not a search word
        words = [w for w in words if not w.isdigit()]
    if not words:
        raise HTTPException(status_code=400, detail="The query has no searchable words")
    return " ".join(_quote(w) for w in words)


def _ci_contains(value: str | None, needle: str | None) -> int:
    """SQL ``folio_contains(value, needle)``: Unicode-aware case-insensitive substring test."""
    if not value or not needle:
        return 0
    return int(needle.casefold() in value.casefold())


def _case_regexes(literals: list[str], whole_words: bool) -> list[re.Pattern]:
    out = []
    for lit in literals:
        body = r"\W+".join(re.escape(p) for p in lit.split())
        out.append(re.compile(rf"\b{body}\b" if whole_words else body))
    return out


def _render_snippet(raw: str) -> str:
    """Escape a snippet for HTML and turn the FTS5 match markers into ``<mark>``."""
    return html.escape(raw or "").replace(_MARK_ON, "<mark>").replace(_MARK_OFF, "</mark>")


def _plain_snippet(raw: str) -> str:
    return (raw or "").replace(_MARK_ON, "").replace(_MARK_OFF, "")


@dataclass
class _DocHits:
    doc_id: str
    index_id: str
    index_name: str
    name: str
    title: str | None
    author: str | None
    modified: str | None
    pages: int
    score: float = 0.0
    hits: list[dict] = field(default_factory=list)


def _run_search(req: SearchRequest, owner: str, db: Session, max_rows: int) -> tuple[list[_DocHits], dict]:
    t0 = time.perf_counter()
    if req.index_ids == "all":
        rows = list(db.scalars(select(CatalogIndex).where(CatalogIndex.owner == owner).order_by(CatalogIndex.name)))
    else:
        rows = [_get_index(db, owner, i) for i in dict.fromkeys(req.index_ids)]
    scopes = list(dict.fromkeys(req.scope)) or list(ALL_SCOPES)
    warnings: list[str] = []
    # Stop words are an index option, so each index gets the query parsed with its own setting.
    parsed_by_stop: dict[bool, ParsedQuery | None] = {}
    stop_only: list[HTTPException] = []

    def parsed_for(row: CatalogIndex) -> ParsedQuery | None:
        stop = _options(row).stop_words
        if stop not in parsed_by_stop:
            try:
                pq = build_fts_query(req.q, whole_words=req.whole_words, stop_words=stop, proximity=req.proximity)
            except HTTPException as e:
                if not stop:
                    raise
                # Only stop words: indexes that ignore them have nothing to search for.
                stop_only.append(e)
                parsed_by_stop[stop] = None
                return None
            parsed_by_stop[stop] = pq
            if pq.dropped:
                warnings.append(
                    f"Ignored common words in {row.name}: " + ", ".join(dict.fromkeys(pq.dropped))
                    if len(rows) > 1
                    else "Ignored common words: " + ", ".join(dict.fromkeys(pq.dropped))
                )
            warnings.extend(pq.notes)
            if req.match_case and not pq.literals:
                warnings.append(
                    "Match case only applies to whole words and phrases; wildcard terms were matched ignoring case."
                )
        return parsed_by_stop[stop]

    if not rows:  # still validate the query so a bad one reports the same error with no indexes
        parsed_by_stop[False] = build_fts_query(req.q, whole_words=req.whole_words, proximity=req.proximity)
    if any(r.needs_rebuild for r in rows):
        warnings.append("Some indexes have changed options and should be rebuilt.")

    where = ["d.deleted = 0", f"{{t}}.scope IN ({','.join('?' * len(scopes))})"]
    params: list[Any] = [*scopes]
    f = req.filters
    # LIKE folds case for ASCII only; folio_contains() casefolds in Python (Zoë == ZOË).
    if f.author:
        where.append("folio_contains(d.author, ?)")
        params.append(f.author.strip())
    if f.title_contains:
        where.append("(folio_contains(d.title, ?) OR folio_contains(d.name, ?))")
        params += [f.title_contains.strip()] * 2
    if f.modified_after:
        where.append("COALESCE(d.modified, d.created, d.added_at) >= ?")
        params.append(f.modified_after.isoformat())
    if f.modified_before:
        where.append("COALESCE(d.modified, d.created, d.added_at) < ?")
        params.append((f.modified_before + timedelta(days=1)).isoformat())

    by_doc: dict[str, _DocHits] = {}
    effective: str | None = None
    with _connect(owner) as conn:
        conn.create_function("folio_contains", 2, _ci_contains, deterministic=True)
        for row in rows:
            table = _fts_table(row.id)
            parsed = parsed_for(row)
            if parsed is None:
                continue
            case_res = _case_regexes(parsed.literals, req.whole_words) if req.match_case else []
            if effective is None:
                effective = parsed.fts
            if not _has_table(conn, table):
                continue
            want_content = ", {t}.content" if case_res else ""
            sql = (
                "SELECT {t}.doc_id, {t}.page, {t}.scope, {t}.author, bm25({t}) AS score, "
                "snippet({t}, 0, ?, ?, ?, 24) AS snip" + want_content + ", "
                "d.name, d.title, d.author AS doc_author, d.modified, d.created, d.page_count "
                "FROM {t} JOIN documents d ON d.doc_id = {t}.doc_id "
                "WHERE {t} MATCH ? AND " + " AND ".join(where) + " ORDER BY bm25({t}) LIMIT ?"
            ).format(t=table)
            args = [_MARK_ON, _MARK_OFF, "…", parsed.fts, *params, max_rows + 1]
            try:
                found = conn.execute(sql, args).fetchall()
            except sqlite3.OperationalError as e:
                msg = str(e).lower()
                if not any(
                    k in msg
                    for k in ("fts5", "syntax", "no such column", "unterminated", "malformed", "unknown special query")
                ):
                    raise
                try:
                    effective = _literal_query(req.q)
                    args[3] = effective
                    if case_res:
                        literal_words = [w.strip('"') for w in effective.split()]
                        case_res = _case_regexes(literal_words, req.whole_words)
                    found = conn.execute(sql, args).fetchall()
                except sqlite3.OperationalError as e2:
                    raise HTTPException(status_code=400, detail=f"Invalid search query: {e}") from e2
                warnings.append("The query syntax was not understood, so its words were searched literally.")
            if len(found) > max_rows:
                found = found[:max_rows]
                warnings.append(f"Showing the best {max_rows} matches in {row.name}; refine the query to see others.")
            for r in found:
                if case_res and not any(rx.search(r["content"]) for rx in case_res):
                    continue
                dh = by_doc.get(r["doc_id"])
                if dh is None:
                    dh = by_doc[r["doc_id"]] = _DocHits(
                        r["doc_id"],
                        row.id,
                        row.name,
                        r["name"],
                        r["title"],
                        r["doc_author"],
                        r["modified"] or r["created"],
                        r["page_count"],
                    )
                s = -float(r["score"])
                dh.score += s
                dh.hits.append(
                    {
                        "page": r["page"] or None,
                        "scope": r["scope"],
                        "snippet": _render_snippet(r["snip"]),
                        "text": _plain_snippet(r["snip"]),
                        "author": r["author"],
                        "score": round(s, 4),
                    }
                )
    if stop_only and all(v is None for v in parsed_by_stop.values()):
        raise stop_only[0]
    docs = list(by_doc.values())
    if req.sort == "name":
        docs.sort(key=lambda d: d.name.lower())
    elif req.sort == "modified":
        docs.sort(key=lambda d: d.modified or "", reverse=True)
    else:
        docs.sort(key=lambda d: (-d.score, d.name.lower()))
    for d in docs:
        d.hits.sort(key=lambda h: (h["page"] or 0, _SCOPE_ORDER.get(h["scope"], 9)))
    meta = {
        "query": effective if effective is not None else next(v.fts for v in parsed_by_stop.values() if v),
        "warnings": list(dict.fromkeys(warnings)),
        "took_ms": round((time.perf_counter() - t0) * 1000, 1),
        "indexes_searched": len(rows),
    }
    return docs, meta


@router.post("/search")
def search(req: SearchRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Search one, several or all indexes; results are grouped by document, best first."""
    docs, meta = _run_search(req, principal.subject, db, catalog_settings.catalog_max_rows)
    best = max((d.score for d in docs), default=0.0) or 1.0
    start = (req.page - 1) * req.page_size
    results = [
        {
            "doc_id": d.doc_id,
            "index_id": d.index_id,
            "index_name": d.index_name,
            "name": d.name,
            "title": d.title,
            "author": d.author,
            "modified": d.modified,
            "pages": d.pages,
            "score": round(d.score, 4),
            "relevance": round(100 * d.score / best),
            "total_hits": len(d.hits),
            "hits": [{k: v for k, v in h.items() if k != "text"} for h in d.hits[: req.max_hits_per_doc]],
        }
        for d in docs[start : start + req.page_size]
    ]
    return {
        "results": results,
        "total_docs": len(docs),
        "total_hits": sum(len(d.hits) for d in docs),
        "page": req.page,
        "page_size": req.page_size,
        "pages": max(1, -(-len(docs) // req.page_size)),
        **meta,
    }


@router.post("/search/export", response_model=ToolResult)
def export_search(req: SearchRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Every hit of a search as CSV (UTF-8 with BOM so Excel opens it correctly)."""
    docs, meta = _run_search(req, principal.subject, db, max(catalog_settings.catalog_max_rows, 50_000))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        ["index", "document", "doc_id", "title", "doc_author", "page", "scope", "comment_author", "snippet", "score"]
    )
    n = 0
    for d in docs:
        for h in d.hits:
            w.writerow(
                [
                    d.index_name,
                    d.name,
                    d.doc_id,
                    d.title or "",
                    d.author or "",
                    h["page"] or "",
                    h["scope"],
                    h["author"] or "",
                    h["text"],
                    h["score"],
                ]
            )
            n += 1
    sf = store.save_bytes(("﻿" + buf.getvalue()).encode("utf-8"), "catalog-search.csv", "text/csv")
    return ToolResult(
        outputs=[file_out(sf)],
        data={"query": meta["query"], "rows": n, "total_docs": len(docs), "took_ms": meta["took_ms"]},
        warnings=meta["warnings"],
    )


@router.get("/documents/{doc_id}/download")
def download_document(
    doc_id: str,
    page: int | None = Query(default=None, ge=1),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Put an indexed document back into the file store so the viewer can open it on a hit page."""
    owner = principal.subject
    if not re.fullmatch(r"[0-9a-f]{32}", doc_id):
        raise HTTPException(status_code=404, detail="Document not found")
    with _connect(owner) as conn:
        d = conn.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    if d is None:
        raise HTTPException(status_code=404, detail="Document not found")
    _get_index(db, owner, d["index_id"])  # the index must still exist and be ours
    src = _doc_path(owner, doc_id)
    if not src.exists():
        raise HTTPException(status_code=404, detail="The stored copy of this document is missing; add it again")
    sf = None
    if d["last_file_id"] and store.exists(d["last_file_id"]):
        cached = store.get(d["last_file_id"])
        if cached.size == src.stat().st_size:
            sf = cached
    if sf is None:
        fid, target = store.output_path(sanitize_filename(d["name"], "document.pdf"))
        shutil.copyfile(src, target)
        sf = store.register_output(fid, target, "application/pdf")
        with _connect(owner) as conn:
            conn.execute("UPDATE documents SET last_file_id = ? WHERE doc_id = ?", (sf.file_id, doc_id))
    pg = min(max(page or 1, 1), max(d["page_count"], 1))
    return {
        "file": file_out(sf, d["page_count"]),
        "doc_id": doc_id,
        "name": d["name"],
        "page": pg,
        "viewer_url": f"/view/{sf.file_id}?page={pg}",
    }


# =============================================================================================
# Embedded index (inside one PDF)
# =============================================================================================

_WORD = re.compile(r"\w+")
_EMBED_DESC = "AM PDF Editor full-text index (per-page word list, gzip JSON)"


def _page_words(text: str, min_len: int, numbers: bool) -> set[str]:
    return {w for w in (m.lower() for m in _WORD.findall(text)) if len(w) >= min_len and (numbers or not w.isdigit())}


def _text_digest(doc: pymupdf.Document) -> str:
    """SHA-256 of every page's extracted text: the digest a stale-index check compares."""
    digest = hashlib.sha256()
    for page in doc:
        digest.update(page.get_text("text", flags=_TEXT_FLAGS).encode("utf-8", "replace"))
    return digest.hexdigest()


def _read_embedded(doc: pymupdf.Document) -> dict:
    if EMBED_NAME not in doc.embfile_names():
        raise HTTPException(
            status_code=422, detail="This PDF has no embedded AM PDF Editor index. Run 'Embed search index' first."
        )
    try:
        payload = json.loads(gzip.decompress(doc.embfile_get(EMBED_NAME)))
        if not isinstance(payload.get("words"), dict):
            raise TypeError("words")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        detail = "The embedded AM PDF Editor index is damaged; embed it again"
        raise HTTPException(status_code=422, detail=detail) from e
    return payload


def embedded_staleness(doc: pymupdf.Document, payload: dict) -> bool:
    """True when the PDF's text no longer matches the text the embedded index was built from.

    The page count and the cheap content-stream fingerprint answer most cases; only when the
    content streams changed is the text re-extracted and compared with the stored text digest
    (so re-saving a PDF without touching its text does not raise a false alarm).
    """
    if payload.get("page_count") != doc.page_count:
        return True
    if payload.get("content_fingerprint") and payload["content_fingerprint"] == _content_fingerprint(doc):
        return False
    stored = payload.get("text_digest") or payload.get("fingerprint")
    if not stored:
        return True
    return stored != _text_digest(doc)


def _content_fingerprint(doc: pymupdf.Document) -> str:
    """Cheap fingerprint of every page's content streams (xref numbers and /Length values).

    It reads only object dictionaries, never stream data, so a search can tell whether the page
    content changed since the index was embedded without extracting any text.
    """
    h = hashlib.sha256()
    for page in doc:
        h.update(b"P")
        for xref in page.get_contents():
            kind, length = doc.xref_get_key(xref, "Length")
            if kind == "xref":  # indirect length object: "12 0 R"
                try:
                    length = doc.xref_object(int(length.split()[0]), compressed=True)
                except (ValueError, IndexError):
                    pass
            h.update(f"{xref}:{length};".encode())
    return h.hexdigest()


@router.post("/embed", response_model=ToolResult)
def embed_index(req: EmbedRequest):
    """Store a compact per-page word index inside the PDF as the attachment ``FolioIndex.json.gz``.

    The index maps every lower-cased word to the pages it occurs on. It is gzip-compressed JSON, so
    a later search reads one small stream and then only the candidate pages. Page content is left
    untouched; an existing AM PDF Editor index is replaced.
    """
    doc = open_pdf(req.file_id, req.password)
    try:
        if doc.page_count == 0:
            raise HTTPException(status_code=400, detail="The PDF has no pages")
        postings: dict[str, list[int]] = {}
        digest = hashlib.sha256()
        empty_pages = 0
        for pno, page in enumerate(doc):
            text = page.get_text("text", flags=_TEXT_FLAGS)
            digest.update(text.encode("utf-8", "replace"))
            words = _page_words(text, req.min_word_length, req.include_numbers)
            if not words:
                empty_pages += 1
            for w in words:
                postings.setdefault(w, []).append(pno + 1)
        payload = {
            "format": EMBED_FORMAT,
            "version": 2,
            "generator": "AM PDF Editor",
            "created": iso(utcnow()),
            "page_count": doc.page_count,
            "min_word_length": req.min_word_length,
            "include_numbers": req.include_numbers,
            "fingerprint": digest.hexdigest(),
            "text_digest": digest.hexdigest(),
            "content_fingerprint": "",  # filled in after saving (saving renumbers objects)
            "words": dict(sorted(postings.items())),
        }
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        packed = gzip.compress(raw, compresslevel=9)
        replaced = EMBED_NAME in doc.embfile_names()
        if replaced:
            doc.embfile_del(EMBED_NAME)
        doc.embfile_add(
            EMBED_NAME,
            packed,
            filename=EMBED_NAME,
            ufilename=EMBED_NAME,
            desc=_EMBED_DESC,
        )
        name = require_pdf(req.file_id).name
        fid, target = store.output_path(with_suffix(name, "-indexed"))
        # Keep the input's password protection (an authenticated doc would otherwise save in clear).
        doc.save(target, garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
        pages = doc.page_count
    finally:
        doc.close()
    # Second pass on the saved file: record the content fingerprint of the final object layout,
    # then update only the attachment with an incremental save (page objects stay untouched).
    out = pymupdf.open(target)
    try:
        if out.needs_pass:
            out.authenticate(req.password or "")
        payload["content_fingerprint"] = _content_fingerprint(out)
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        packed = gzip.compress(raw, compresslevel=9)
        out.embfile_del(EMBED_NAME)  # embfile_upd() mishandles bytes in this PyMuPDF version
        out.embfile_add(EMBED_NAME, packed, filename=EMBED_NAME, ufilename=EMBED_NAME, desc=_EMBED_DESC)
        out.saveIncr()
    finally:
        out.close()
    sf = store.register_output(fid, target, "application/pdf")
    warnings = []
    if empty_pages == pages:
        warnings.append("No page has a text layer, so the index is empty. Run OCR first.")
    elif empty_pages:
        warnings.append(f"{empty_pages} page(s) have no text layer and are not searchable (run OCR to fix).")
    return ToolResult(
        outputs=[file_out(sf, pages)],
        data={
            "attachment": EMBED_NAME,
            "words": len(postings),
            "pages": pages,
            "index_bytes": len(raw),
            "compressed_bytes": len(packed),
            "replaced_existing": replaced,
        },
        warnings=warnings,
    )


@dataclass
class _Term:
    text: str
    kind: Literal["word", "prefix", "phrase"]
    negate: bool = False


def _parse_simple(q: str) -> list[list[_Term]]:
    """``a b OR "c d" NOT e*`` -> OR-groups of AND-ed terms."""
    groups: list[list[_Term]] = [[]]
    negate = False
    for tok in re.findall(r'"[^"]*"|\S+', q):
        if tok == "OR":
            groups.append([])
            continue
        if tok == "AND":
            continue
        if tok == "NOT":
            negate = True
            continue
        if tok.startswith('"'):
            inner = _clean(tok.strip('"'))
            if inner:
                groups[-1].append(_Term(inner, "phrase", negate))
        else:
            word = tok.strip(".,;:!?()[]{}'")
            if word.endswith("*") and len(word) > 1:
                groups[-1].append(_Term(word.rstrip("*"), "prefix", negate))
            elif word and word != "*":
                groups[-1].append(_Term(word, "word", negate))
        negate = False
    groups = [g for g in groups if any(not t.negate for t in g)]
    if not groups:
        raise HTTPException(status_code=400, detail="The query has no searchable words")
    return groups


def _term_regex(t: _Term, match_case: bool) -> re.Pattern:
    flags = 0 if match_case else re.IGNORECASE
    if t.kind == "prefix":
        return re.compile(rf"\b{re.escape(t.text)}\w*", flags)
    body = r"\W+".join(re.escape(p) for p in t.text.split())
    return re.compile(rf"\b{body}\b", flags)


@router.post("/search-embedded", response_model=ToolResult)
def search_embedded(req: EmbeddedSearchRequest):
    """Search a PDF through its embedded ``FolioIndex.json.gz``.

    Candidate pages come from the word lists alone (AND within a group, OR between groups, NOT
    excludes); only those pages are opened to confirm phrases / case and build snippets.
    """
    t0 = time.perf_counter()
    doc = open_pdf(req.file_id, req.password)
    try:
        payload = _read_embedded(doc)
        postings: dict[str, list[int]] = payload["words"]
        keys = sorted(postings)
        all_pages = set(range(1, doc.page_count + 1))
        min_len = int(payload.get("min_word_length") or 1)
        numbers = bool(payload.get("include_numbers", True))
        unindexed: list[str] = []

        def indexed(word: str) -> bool:
            return len(word) >= min_len and (numbers or not word.isdigit())

        def pages_for(t: _Term, negated: bool = False) -> set[int] | None:
            """Candidate pages for a term; ``None`` means the index cannot tell (scan every page)."""
            if t.kind == "prefix":
                p = t.text.lower()
                if len(p) < min_len:
                    unindexed.append(t.text + "*")
                    return None
                i = bisect.bisect_left(keys, p)
                found: set[int] = set()
                while i < len(keys) and keys[i].startswith(p):
                    found.update(postings[keys[i]])
                    i += 1
                return found
            words = [w.lower() for w in _WORD.findall(t.text)]
            if not words:
                return set()
            known = [w for w in words if indexed(w)]
            unindexed.extend(w for w in words if not indexed(w))
            if not known:
                return None
            if negated and len(known) < len(words):
                return None  # a partly indexed phrase cannot safely exclude pages
            return set.intersection(*(set(postings.get(w, ())) for w in known))

        groups = _parse_simple(req.q)
        candidates: set[int] = set()
        for g in groups:
            pos = [ps for ps in (pages_for(t) for t in g if not t.negate) if ps is not None]
            pages = set.intersection(*pos) if pos else set(all_pages)
            for t in g:
                if t.negate:
                    excl = pages_for(t, negated=True)
                    if excl is not None:
                        pages -= excl
            candidates |= pages
        candidates = {p for p in candidates if isinstance(p, int) and 1 <= p <= doc.page_count}
        hits: list[dict] = []
        for pn in sorted(candidates):
            if req.candidates_only or len(hits) >= req.max_hits:
                break
            text = _clean(doc[pn - 1].get_text("text", flags=_TEXT_FLAGS))
            match = None
            for g in groups:
                ms = [_term_regex(t, req.match_case).search(text) for t in g if not t.negate]
                excluded = any(_term_regex(t, req.match_case).search(text) for t in g if t.negate)
                if ms and all(ms) and not excluded:
                    match = ms[0]
                    break
            if match is None:
                continue
            a, b = match.span()
            start, end = max(0, a - 80), min(len(text), b + 80)
            snippet = ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
            hits.append({"page": pn, "match": match.group(0), "snippet": snippet})
        stale = embedded_staleness(doc, payload)
        page_count = doc.page_count
    finally:
        doc.close()
    warnings = ["The embedded index was built for a different version of this PDF; embed it again."] if stale else []
    if unindexed:
        why = f"shorter than {min_len} characters" + ("" if numbers else " or numbers")
        warnings.append(
            "Not in the embedded index ("
            + why
            + "), so pages were scanned directly: "
            + ", ".join(dict.fromkeys(unindexed))
        )
    return ToolResult(
        data={
            "query": req.q,
            "pages_with_hits": len(hits),
            "candidate_pages": len(candidates),
            "candidates": sorted(candidates),
            "page_count": page_count,
            "stale": stale,
            "text_digest": payload.get("text_digest") or payload.get("fingerprint"),
            "created": payload.get("created"),
            "hits": hits,
            "indexed_words": len(keys),
            "took_ms": round((time.perf_counter() - t0) * 1000, 1),
        },
        warnings=warnings,
    )


@router.post("/embed/remove", response_model=ToolResult)
def remove_embedded_index(req: EmbedRemoveRequest):
    """Delete the ``FolioIndex.json.gz`` attachment (other attachments and page content are kept)."""
    doc = open_pdf(req.file_id, req.password)
    try:
        if EMBED_NAME not in doc.embfile_names():
            raise HTTPException(status_code=422, detail="This PDF has no embedded AM PDF Editor index to remove")
        doc.embfile_del(EMBED_NAME)
        name = require_pdf(req.file_id).name
        fid, target = store.output_path(with_suffix(name, "-noindex"))
        doc.save(target, garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
        pages = doc.page_count
    finally:
        doc.close()
    sf = store.register_output(fid, target, "application/pdf")
    return ToolResult(outputs=[file_out(sf, pages)], data={"removed": EMBED_NAME, "pages": pages})
