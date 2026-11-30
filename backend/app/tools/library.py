"""Document Library: persistent per-owner document storage (Acrobat Home + Document Cloud).

Uploads in :data:`app.storage.store` expire after the TTL; the library keeps documents for good,
with folders, stars, tags, a version history, a trash and per-plan storage quotas. Every tool and
the viewer keep working on plain store files: ``POST /documents/{id}/open`` copies a version into
the store and returns a ``FileOut``, and saving an edited document posts the new store file back
as a version (``POST /documents/{id}/versions``).

Storage layout: ``<data_dir>/library/<owner-hash>/<doc_id>/v<n>.<ext>``. The owner hash is a
sha256 prefix of the owner id and the doc id is a server-generated uuid, so no user-controlled text
ever becomes a path component. The upload-store sweep only removes top-level 32-hex folders, so it
never touches ``library/``.

Owners: the signed-in user's id. When accounts are disabled (single-user self-host / desktop)
everyone is the one local owner ``"local"``. With accounts enabled an anonymous caller gets 401.

Quotas (sum of every stored version, trash included): free 100 MB, plus 2 GB, pro 20 GB,
max 100 GB, overridable with ``FOLIO_LIBRARY_QUOTA_<TIER>_MB``. Exceeding it is a 413 with
``detail.code == "quota_exceeded"``. Trash older than ``FOLIO_LIBRARY_TRASH_DAYS`` (default 30)
is purged by a background sweep that the router schedules lazily (at most once per
``FOLIO_LIBRARY_SWEEP_SECONDS``, on the first library request after the interval).

Public Python service API for other modules (stable; import ``from app.tools.library import service``)::

    service.get_document(db, owner, doc_id) -> LibraryDocument          # 404 HTTPException if not the owner's
    service.document_path(doc, version=None) -> Path                    # file of a version (current by default)
    service.import_bytes(db, owner, data, name, mime, folder_id=None, source="upload") -> LibraryDocument
    service.add_version(db, owner, doc_id, data, source, note) -> LibraryVersion
    service.materialize(doc, version=None) -> StoredFile                # copy into the upload store
    service.usage(db, owner) -> dict                                    # {bytes_used, quota_bytes, documents}
    service.purge_trash(db, now=None, owner=None) -> int                # permanently delete expired trash
    owner_of(principal) -> str                                          # owner id for a request principal

``import_bytes`` / ``add_version`` enforce the owner's quota (413 ``quota_exceeded``) and accept an
optional ``tier=`` keyword (otherwise the owner's plan is looked up). The quota check reserves
the bytes until the caller's transaction ends, so concurrent writers cannot overshoot it.
``source`` is one of ``upload``, ``save``, ``restore``, ``copy``, ``share``, ``esign`` or
``tool:<tool-id>``; over HTTP a client may only claim ``upload``, ``save`` or ``tool:<id>``, so
``share`` / ``esign`` provenance is trustworthy. The caller's session commits (FastAPI's
``get_db`` or :func:`app.db.session_scope`).

Other notes: trashed documents are read-only (409 ``trashed``) until restored; names and tags are
stripped of control and bidi-override characters; downloads only render inline for PDF, raster
images and plain text (everything else is an attachment with ``nosniff`` and a sandbox CSP);
``GET /documents/{id}/thumbnail`` renders page 1 straight from library storage.

Webhooks: ``library.document.created`` / ``.versioned`` / ``.deleted`` (``permanent`` false for the
trash) are sent through :func:`app.tools.webhooks.emit` after the session commits.
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import pymupdf
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import event, func, or_, select
from sqlalchemy.orm import Session, object_session

from ..auth import Principal, effective_tier, get_principal
from ..config import settings
from ..db import User, get_db, iso, session_scope, utcnow, valid_uuid
from ..entitlements import UploadLimit, upload_limit
from ..models.library import LibraryDocument, LibraryFolder, LibraryVersion
from ..pdfutil import file_out
from ..schemas import FileOut
from ..storage import StoredFile, sanitize_filename, store

log = logging.getLogger("folio.library")

MB = 1024 * 1024


class LibrarySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_LIBRARY_", env_file=".env", extra="ignore")

    trash_days: int = 30
    sweep_seconds: int = 3600
    quota_free_mb: int = 100
    quota_plus_mb: int = 2 * 1024
    quota_pro_mb: int = 20 * 1024
    quota_max_mb: int = 100 * 1024
    max_folder_depth: int = 32
    max_tags: int = 30


library_settings = LibrarySettings()


# ---- plan gating ------------------------------------------------------------------------------

TOOL_TIERS: dict[str, str] = {"library": "free"}
TOOL_LABELS: dict[str, str] = {"library": "Document library"}
_P = "/api/library"
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    (m, _P + p): "library"
    for m, p in [
        ("POST", "/documents/import"),
        ("POST", "/documents/upload"),
        ("POST", "/documents/bulk"),
        ("PATCH", "/documents/{doc_id}"),
        ("DELETE", "/documents/{doc_id}"),
        ("POST", "/documents/{doc_id}/open"),
        ("POST", "/documents/{doc_id}/versions"),
        ("POST", "/documents/{doc_id}/versions/{version}/restore"),
        ("POST", "/documents/{doc_id}/copy"),
        ("POST", "/documents/{doc_id}/restore"),
        ("DELETE", "/documents/{doc_id}/permanent"),
        ("POST", "/trash/empty"),
        ("POST", "/folders"),
        ("PATCH", "/folders/{folder_id}"),
        ("DELETE", "/folders/{folder_id}"),
        ("POST", "/folders/{folder_id}/restore"),
        ("DELETE", "/folders/{folder_id}/permanent"),
    ]
}
NON_TASK_TOOLS: set[str] = {"library"}
FEATURES: dict[str, list[str]] = {
    "free": ["Document library with 100 MB of storage, folders, versions and trash"],
    "plus": ["2 GB of document library storage"],
    "pro": ["20 GB of document library storage"],
    "max": ["100 GB of document library storage"],
}

QUOTA_TIERS = ("free", "plus", "pro", "max")


# ---- owners / errors --------------------------------------------------------------------------


def owner_of(principal: Principal) -> str:
    if principal.user is not None:
        return principal.user.id
    return "local" if not settings.accounts_enabled else principal.subject


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def library_owner(principal: Principal = Depends(get_principal)) -> str:
    """FastAPI dependency: the library owner for this request (401 for anonymous with accounts on)."""
    if settings.accounts_enabled and principal.user is None:
        raise _err(401, "login_required", "Please sign in to use your document library.")
    return owner_of(principal)


def _tier_of_owner(db: Session, owner: str) -> str:
    if not settings.billing_enabled:
        return "max"
    if settings.desktop_plans and owner == "local":
        from ..desktop_plan import active_tier

        return active_tier()
    uid = valid_uuid(owner)
    user = db.get(User, uid) if uid else None
    return effective_tier(user)


# ---- validation helpers -----------------------------------------------------------------------

# C0/C1 controls plus the bidi embedding/override/isolate characters and directional marks that
# can make a name render differently from what it is (``evil\u202egpj.pdf`` shows as ``evilfdp.jpg``).
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_EXT = re.compile(r"^[a-z0-9]{1,10}$")
_SOURCE = re.compile(r"^(upload|save|restore|copy|share|esign|tool:[a-z0-9][a-z0-9_.-]{0,50})$")
# Provenance a client may claim over HTTP. ``share`` / ``esign`` / ``copy`` / ``restore`` are only
# recorded by the server itself (the service API or the dedicated endpoints).
_HTTP_SOURCE = re.compile(r"^(upload|save|tool:[a-z0-9][a-z0-9_.-]{0,50})$")
# Types that are safe to show inline on the API origin; everything else is always an attachment.
_INLINE_SAFE = {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "text/plain"}


def clean_name(name: str, what: str = "Name") -> str:
    name = _CTRL.sub("", name or "").strip()
    if not name:
        raise _err(400, "invalid_name", f"{what} cannot be empty.")
    if len(name) > 255:
        raise _err(400, "invalid_name", f"{what} is too long (255 characters at most).")
    return name


def clean_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    for t in tags:
        t = _CTRL.sub("", str(t)).strip()[:50]
        if t and t.lower() not in (x.lower() for x in out):
            out.append(t)
    if len(out) > library_settings.max_tags:
        raise _err(400, "too_many_tags", f"A document can have at most {library_settings.max_tags} tags.")
    return out


def _ext_for(name: str, mime: str | None) -> str:
    ext = Path(name or "").suffix.lower().lstrip(".")
    if _EXT.match(ext):
        return ext
    guessed = mimetypes.guess_extension(mime or "") or ""
    guessed = guessed.lstrip(".").lower()
    return guessed if _EXT.match(guessed) else "bin"


def _sniff_mime(head: bytes, name: str, mime: str | None) -> str:
    if b"%PDF" in head[:1024]:
        return "application/pdf"
    if mime and mime != "application/octet-stream":
        return mime[:127]
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _page_count(path: Path, mime: str) -> int | None:
    if mime != "application/pdf":
        return None
    try:
        with pymupdf.open(path) as d:
            return d.page_count
    except Exception:  # noqa: BLE001 - damaged PDFs are still storable
        return None


def _escape_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---- the service --------------------------------------------------------------------------------


class LibraryService:
    """Storage + bookkeeping used by the HTTP layer and by other feature modules."""

    # -- paths
    def root(self) -> Path:
        d = (settings.data_dir / "library").resolve()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def owner_dir(self, owner: str) -> Path:
        return self.root() / hashlib.sha256(owner.encode("utf-8")).hexdigest()[:32]

    def doc_dir(self, doc: LibraryDocument) -> Path:
        did = valid_uuid(doc.id)
        if did is None:
            raise ValueError("bad document id")
        return self.owner_dir(doc.owner) / did

    def document_path(self, doc: LibraryDocument, version: int | None = None) -> Path:
        v = doc.current_version if version is None else int(version)
        d = self.doc_dir(doc)
        for p in d.glob(f"v{v}.*"):
            if p.is_file():
                return p
        raise HTTPException(status_code=404, detail=f"Version {v} of this document is not available")

    # -- lookups
    def get_document(self, db: Session, owner: str, doc_id: str) -> LibraryDocument:
        did = valid_uuid(doc_id)
        doc = db.get(LibraryDocument, did) if did else None
        if doc is None or doc.owner != owner:
            raise _err(404, "not_found", "Document not found.")
        return doc

    def get_folder(self, db: Session, owner: str, folder_id: str, *, allow_trashed: bool = False) -> LibraryFolder:
        fid = valid_uuid(folder_id)
        f = db.get(LibraryFolder, fid) if fid else None
        if f is None or f.owner != owner or (f.trashed_at is not None and not allow_trashed):
            raise _err(404, "folder_not_found", "Folder not found.")
        return f

    def target_folder(self, db: Session, owner: str, folder_id: str | None) -> str | None:
        if not folder_id or folder_id == "root":
            return None
        return self.get_folder(db, owner, folder_id).id

    # -- quota
    def bytes_used(self, db: Session, owner: str) -> int:
        q = (
            select(func.coalesce(func.sum(LibraryVersion.size), 0))
            .join(LibraryDocument, LibraryDocument.id == LibraryVersion.doc_id)
            .where(LibraryDocument.owner == owner)
        )
        return int(db.scalar(q) or 0)

    def quota_bytes(self, db: Session, owner: str, tier: str | None = None) -> int:
        tier = tier or _tier_of_owner(db, owner)
        if tier not in QUOTA_TIERS:
            tier = "free"
        return int(getattr(library_settings, f"quota_{tier}_mb")) * MB

    def check_quota(self, db: Session, owner: str, extra: int, tier: str | None = None) -> None:
        """Check ``extra`` more bytes against the owner's quota and reserve them.

        Concurrent requests each see only committed rows, so the check is serialised per process
        and the bytes stay reserved until this session's transaction ends (commit, rollback or
        close). Used = rows visible to this session (committed + its own flushed rows) + bytes
        reserved by *other* open sessions. Run one backend process per data dir (the default).
        """
        quota = self.quota_bytes(db, owner, tier)
        with _quota_lock:
            own = sum(n for o, n in db.info.get(_RESERVED_KEY, []) if o == owner)
            used = self.bytes_used(db, owner) + max(0, _reserved.get(owner, 0) - own)
            if used + extra <= quota:
                _reserved[owner] = _reserved.get(owner, 0) + extra
                db.info.setdefault(_RESERVED_KEY, []).append((owner, extra))
                return
        if used + extra > quota:
            raise _err(
                413,
                "quota_exceeded",
                f"Your library is full ({_fmt(used)} of {_fmt(quota)} used). "
                "Delete documents, empty the trash or upgrade for more storage.",
                bytes_used=used,
                quota_bytes=quota,
                needed_bytes=extra,
            )

    def usage(self, db: Session, owner: str, tier: str | None = None) -> dict:
        docs = db.scalar(select(func.count()).select_from(LibraryDocument).where(LibraryDocument.owner == owner))
        trashed = db.scalar(
            select(func.count())
            .select_from(LibraryDocument)
            .where(LibraryDocument.owner == owner, LibraryDocument.trashed_at.is_not(None))
        )
        return {
            "bytes_used": self.bytes_used(db, owner),
            "quota_bytes": self.quota_bytes(db, owner, tier),
            "documents": int(docs or 0) - int(trashed or 0),
            "trashed_documents": int(trashed or 0),
        }

    # -- writing versions
    def _write_file(self, target: Path, data: bytes | Path) -> tuple[int, str]:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{uuid.uuid4().hex}.tmp")
        h = hashlib.sha256()
        size = 0
        try:
            with tmp.open("wb") as out:
                if isinstance(data, Path):
                    with data.open("rb") as src:
                        while chunk := src.read(MB):
                            h.update(chunk)
                            size += len(chunk)
                            out.write(chunk)
                else:
                    h.update(data)
                    size = len(data)
                    out.write(data)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
        return size, h.hexdigest()

    @staticmethod
    def _size_and_head(data: bytes | Path) -> tuple[int, bytes]:
        if isinstance(data, Path):
            with data.open("rb") as f:
                return data.stat().st_size, f.read(1024)
        return len(data), data[:1024]

    @staticmethod
    def _sha(data: bytes | Path) -> str:
        h = hashlib.sha256()
        if isinstance(data, Path):
            with data.open("rb") as f:
                while chunk := f.read(MB):
                    h.update(chunk)
        else:
            h.update(data)
        return h.hexdigest()

    def import_bytes(
        self,
        db: Session,
        owner: str,
        data: bytes | Path,
        name: str,
        mime: str | None = None,
        folder_id: str | None = None,
        source: str = "upload",
        *,
        note: str = "",
        tags: list[str] | None = None,
        tier: str | None = None,
    ) -> LibraryDocument:
        """Create a document from bytes (or a file path) with version 1."""
        if not _SOURCE.match(source):
            raise ValueError(f"bad version source {source!r}")
        name = clean_name(name)
        size, head = self._size_and_head(data)
        self.check_quota(db, owner, size, tier)
        mime = _sniff_mime(head, name, mime)
        folder = self.target_folder(db, owner, folder_id)
        now = utcnow()
        doc = LibraryDocument(
            id=str(uuid.uuid4()),
            owner=owner,
            folder_id=folder,
            name=name,
            mime=mime,
            size=size,
            current_version=1,
            starred=False,
            tags=clean_tags(tags or []),
            created=now,
            updated=now,
        )
        target = self.doc_dir(doc) / f"v1.{_ext_for(name, mime)}"
        size, sha = self._write_file(target, data)
        doc.size, doc.sha256 = size, sha
        doc.page_count = _page_count(target, mime)
        db.add(doc)
        db.add(
            LibraryVersion(
                doc_id=doc.id, version=1, size=size, sha256=sha, created=now, note=note[:2000], source=source
            )
        )
        db.flush()
        queue_event(db, owner, "library.document.created", {"document": event_doc(doc), "source": source})
        return doc

    def add_version(
        self,
        db: Session,
        owner: str,
        doc_id: str,
        data: bytes | Path,
        source: str = "save",
        note: str = "",
        *,
        name: str | None = None,
        tier: str | None = None,
    ) -> LibraryVersion:
        """Append a version to an owner's document and make it current."""
        if not _SOURCE.match(source):
            raise ValueError(f"bad version source {source!r}")
        doc = self.get_document(db, owner, doc_id)
        if doc.trashed_at is not None:
            raise _err(409, "trashed", "Restore the document from the trash before saving a new version.")
        size, head = self._size_and_head(data)
        self.check_quota(db, owner, size, tier)
        latest = db.scalar(select(func.max(LibraryVersion.version)).where(LibraryVersion.doc_id == doc.id)) or 0
        v = int(latest) + 1
        guess = mimetypes.guess_type(name)[0] if name else None
        mime = _sniff_mime(head, name or doc.name, guess or doc.mime)
        target = self.doc_dir(doc) / f"v{v}.{_ext_for(name or doc.name, mime)}"
        size, sha = self._write_file(target, data)
        now = utcnow()
        ver = LibraryVersion(
            doc_id=doc.id, version=v, size=size, sha256=sha, created=now, note=(note or "")[:2000], source=source
        )
        db.add(ver)
        doc.current_version, doc.size, doc.sha256, doc.mime, doc.updated = v, size, sha, mime, now
        doc.page_count = _page_count(target, mime)
        db.flush()
        queue_event(
            db, owner, "library.document.versioned", {"document": event_doc(doc), "version": v, "source": source}
        )
        return ver

    # -- reading
    def download_name(self, doc: LibraryDocument, path: Path) -> str:
        name = sanitize_filename(doc.name, "document")
        if Path(name).suffix.lower() != path.suffix.lower():
            name = f"{name}{path.suffix}"
        return name

    def materialize(self, doc: LibraryDocument, version: int | None = None) -> StoredFile:
        """Copy a version into the upload store so every tool / the viewer can use it."""
        src = self.document_path(doc, version)
        file_id, target = store.output_path(self.download_name(doc, src))
        shutil.copyfile(src, target)
        return store.register_output(file_id, target, doc.mime)

    # -- deleting
    def delete_document(self, db: Session, doc: LibraryDocument) -> None:
        queue_event(db, doc.owner, "library.document.deleted", {"document": event_doc(doc), "permanent": True})
        db.query(LibraryVersion).filter(LibraryVersion.doc_id == doc.id).delete(synchronize_session=False)
        path = self.doc_dir(doc)
        db.delete(doc)
        db.flush()
        shutil.rmtree(path, ignore_errors=True)

    def descendants(self, db: Session, owner: str, folder_id: str) -> list[str]:
        """Ids of every folder below ``folder_id`` (not including it)."""
        rows = db.execute(select(LibraryFolder.id, LibraryFolder.parent_id).where(LibraryFolder.owner == owner)).all()
        children: dict[str | None, list[str]] = {}
        for fid, pid in rows:
            children.setdefault(pid, []).append(fid)
        out: list[str] = []
        stack = list(children.get(folder_id, []))
        while stack:
            fid = stack.pop()
            if fid in out:
                continue
            out.append(fid)
            stack.extend(children.get(fid, []))
        return out

    def delete_folder(self, db: Session, folder: LibraryFolder) -> int:
        ids = [folder.id, *self.descendants(db, folder.owner, folder.id)]
        n = 0
        for doc in db.scalars(
            select(LibraryDocument).where(LibraryDocument.owner == folder.owner, LibraryDocument.folder_id.in_(ids))
        ).all():
            self.delete_document(db, doc)
            n += 1
        db.query(LibraryFolder).filter(LibraryFolder.owner == folder.owner, LibraryFolder.id.in_(ids)).delete(
            synchronize_session=False
        )
        db.flush()
        return n

    def purge_trash(
        self, db: Session, now: datetime | None = None, owner: str | None = None, *, all_trash: bool = False
    ) -> int:
        """Permanently delete trash older than the retention period (or all trash). Returns docs removed."""
        cutoff = (now or utcnow()) - timedelta(days=library_settings.trash_days)
        dq = select(LibraryDocument).where(LibraryDocument.trashed_at.is_not(None))
        fq = select(LibraryFolder).where(LibraryFolder.trashed_at.is_not(None))
        if not all_trash:
            dq = dq.where(LibraryDocument.trashed_at < cutoff)
            fq = fq.where(LibraryFolder.trashed_at < cutoff)
        if owner is not None:
            dq = dq.where(LibraryDocument.owner == owner)
            fq = fq.where(LibraryFolder.owner == owner)
        n = 0
        for f in db.scalars(fq).all():
            if db.get(LibraryFolder, f.id) is not None:
                n += self.delete_folder(db, f)
        for doc in db.scalars(dq).all():
            if db.get(LibraryDocument, doc.id) is not None:
                self.delete_document(db, doc)
                n += 1
        return n


# ---- quota reservations (see LibraryService.check_quota) -----------------------------------------

_quota_lock = threading.Lock()
_reserved: dict[str, int] = {}
_RESERVED_KEY = "folio_library_reserved"


@event.listens_for(Session, "after_transaction_end")
def _release_reservations(session: Session, transaction) -> None:
    if transaction.parent is not None:
        return
    items = session.info.pop(_RESERVED_KEY, None)
    if not items:
        return
    with _quota_lock:
        for owner, n in items:
            left = _reserved.get(owner, 0) - n
            if left > 0:
                _reserved[owner] = left
            else:
                _reserved.pop(owner, None)


def _fmt(n: int) -> str:
    if n >= 1024 * MB:
        return f"{n / (1024 * MB):.1f} GB"
    return f"{n / MB:.1f} MB"


# ---- account-event webhooks (app.tools.webhooks) -------------------------------------------------
#
# Events are queued on the session and only sent once its transaction commits, so a rolled-back
# import (quota exceeded, a failing request) never announces a document that does not exist.

_EVENTS_KEY = "folio_library_events"


def event_doc(doc: LibraryDocument) -> dict:
    return {
        "id": doc.id,
        "name": doc.name,
        "mime": doc.mime,
        "size": doc.size,
        "page_count": doc.page_count,
        "current_version": doc.current_version,
        "folder_id": doc.folder_id,
    }


def queue_event(db: Session, owner: str, name: str, data: dict) -> None:
    db.info.setdefault(_EVENTS_KEY, []).append((owner, name, data))


@event.listens_for(Session, "after_commit")
def _send_events(session: Session) -> None:
    items = session.info.pop(_EVENTS_KEY, None)
    if not items:
        return
    try:
        from . import webhooks
    except Exception:  # noqa: BLE001 - webhooks are optional
        return
    for owner, name, data in items:
        webhooks.emit(owner, name, data)


@event.listens_for(Session, "after_rollback")
def _drop_events(session: Session) -> None:
    session.info.pop(_EVENTS_KEY, None)


service = LibraryService()


# ---- lazy trash sweep ----------------------------------------------------------------------------

_sweep_lock = threading.Lock()
_last_sweep = 0.0


def _run_sweep() -> None:
    try:
        with session_scope() as s:
            n = service.purge_trash(s)
        if n:
            log.info("Purged %d expired library documents from the trash", n)
    except Exception:  # noqa: BLE001 - a failed sweep retries next interval
        log.exception("Library trash sweep failed")


def lazy_sweep() -> None:
    """Router dependency: start a background trash purge at most once per sweep interval."""
    global _last_sweep
    now = time.monotonic()
    if _last_sweep and now - _last_sweep < library_settings.sweep_seconds:
        return
    with _sweep_lock:
        if _last_sweep and now - _last_sweep < library_settings.sweep_seconds:
            return
        _last_sweep = now
    threading.Thread(target=_run_sweep, name="library-sweep", daemon=True).start()


router = APIRouter(prefix="/api/library", tags=["library"], dependencies=[Depends(lazy_sweep)])


# ---- serialisation --------------------------------------------------------------------------------


def doc_out(doc: LibraryDocument) -> dict:
    return {
        "id": doc.id,
        "name": doc.name,
        "folder_id": doc.folder_id,
        "mime": doc.mime,
        "is_pdf": doc.mime == "application/pdf",
        "size": doc.size,
        "page_count": doc.page_count,
        "current_version": doc.current_version,
        "starred": bool(doc.starred),
        "tags": list(doc.tags or []),
        "created": iso(doc.created),
        "updated": iso(doc.updated),
        "last_opened": iso(doc.last_opened),
        "trashed_at": iso(doc.trashed_at),
        "sha256": doc.sha256,
    }


def folder_out(f: LibraryFolder, doc_count: int = 0, folder_count: int = 0) -> dict:
    return {
        "id": f.id,
        "name": f.name,
        "parent_id": f.parent_id,
        "created": iso(f.created),
        "trashed_at": iso(f.trashed_at),
        "document_count": doc_count,
        "folder_count": folder_count,
    }


def version_out(v: LibraryVersion, current: int) -> dict:
    return {
        "version": v.version,
        "size": v.size,
        "sha256": v.sha256,
        "created": iso(v.created),
        "note": v.note,
        "source": v.source,
        "current": v.version == current,
    }


# ---- documents ----------------------------------------------------------------------------------


class ImportIn(BaseModel):
    file_id: str = Field(min_length=32, max_length=32)
    folder_id: str | None = None
    name: str | None = Field(default=None, max_length=255)
    note: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=100)
    dedupe: bool = False
    source: str = Field(default="upload", max_length=64)


def _find_duplicate(db: Session, owner: str, sha: str) -> LibraryDocument | None:
    return db.scalar(
        select(LibraryDocument)
        .where(LibraryDocument.owner == owner, LibraryDocument.sha256 == sha, LibraryDocument.trashed_at.is_(None))
        .limit(1)
    )


@router.post("/documents/import")
def import_document(
    body: ImportIn,
    owner: str = Depends(library_owner),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    if not _HTTP_SOURCE.match(body.source):
        raise _err(400, "invalid_source", "Unknown version source.")
    sf = store.get(body.file_id)
    if body.dedupe:
        dup = _find_duplicate(db, owner, service._sha(sf.fs_path))
        if dup is not None:
            return {**doc_out(dup), "deduplicated": True}
    doc = service.import_bytes(
        db,
        owner,
        sf.fs_path,
        body.name or sf.name,
        sf.content_type,
        body.folder_id,
        body.source,
        note=body.note,
        tags=body.tags,
        tier=principal.tier,
    )
    return {**doc_out(doc), "deduplicated": False}


@router.post("/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
    folder_id: str | None = Form(default=None),
    note: str = Form(default="", max_length=2000),
    dedupe: bool = Form(default=False),
    owner: str = Depends(library_owner),
    principal: Principal = Depends(get_principal),
    limit: UploadLimit | None = Depends(upload_limit),
    db: Session = Depends(get_db),
):
    if limit is None:
        sf = await store.save_upload(file)
    else:
        sf = await store.save_upload(file, max_bytes=limit.max_bytes, too_large_detail=limit.detail)
    try:
        if dedupe:
            dup = _find_duplicate(db, owner, service._sha(sf.fs_path))
            if dup is not None:
                return {**doc_out(dup), "deduplicated": True}
        doc = service.import_bytes(
            db,
            owner,
            sf.fs_path,
            file.filename or sf.name,
            sf.content_type,
            folder_id,
            "upload",
            note=note,
            tier=principal.tier,
        )
        return {**doc_out(doc), "deduplicated": False}
    finally:
        store.delete(sf.file_id)


SortKey = Literal["name", "updated", "size", "opened", "created"]


@router.get("/documents")
def list_documents(
    folder_id: str | None = Query(default=None, description="Folder id, 'root' for top level; omit for all"),
    q: str | None = Query(default=None, max_length=200),
    starred: bool | None = None,
    trashed: bool = False,
    sort: SortKey = "updated",
    order: Literal["asc", "desc"] | None = None,
    page: int = Query(default=1, ge=1, le=100000),
    page_size: int = Query(default=50, ge=1, le=200),
    owner: str = Depends(library_owner),
    db: Session = Depends(get_db),
):
    D = LibraryDocument
    query = select(D).where(D.owner == owner)
    query = query.where(D.trashed_at.is_not(None) if trashed else D.trashed_at.is_(None))
    if folder_id == "root":
        query = query.where(D.folder_id.is_(None))
    elif folder_id:
        query = query.where(D.folder_id == service.get_folder(db, owner, folder_id, allow_trashed=trashed).id)
    elif trashed:
        # Trash shows items trashed on their own; documents inside a trashed folder appear with it.
        trashed_folders = select(LibraryFolder.id).where(
            LibraryFolder.owner == owner, LibraryFolder.trashed_at.is_not(None)
        )
        query = query.where(or_(D.folder_id.is_(None), D.folder_id.not_in(trashed_folders)))
    if starred is not None:
        query = query.where(D.starred.is_(starred))
    if q and q.strip():
        needle = q.strip().lower()
        like = f"%{_escape_like(needle)}%"
        # Tags live in a JSON column; match tag values (not the JSON text, whose brackets, quotes and
        # commas would match everything, and whose escaping would miss non-ASCII tags).
        tagged = select(D.id, D.tags).where(D.owner == owner, D.tags.is_not(None))
        tag_hits = [
            did
            for did, tags in db.execute(tagged).all()
            if isinstance(tags, list) and any(needle in str(t).lower() for t in tags)
        ]
        name_match = func.lower(D.name).like(like, escape="\\")
        query = query.where(or_(name_match, D.id.in_(tag_hits)) if tag_hits else name_match)
    col = {
        "name": func.lower(D.name),
        "updated": D.updated,
        "size": D.size,
        "opened": D.last_opened,
        "created": D.created,
    }[sort]
    desc = (order or ("asc" if sort == "name" else "desc")) == "desc"
    if sort == "opened":
        query = query.order_by(D.last_opened.is_(None), col.desc() if desc else col.asc(), D.id)
    else:
        query = query.order_by(col.desc() if desc else col.asc(), D.id)
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    rows = db.scalars(query.offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [doc_out(d) for d in rows], "total": int(total or 0), "page": page, "page_size": page_size}


@router.get("/documents/{doc_id}")
def get_document(doc_id: str, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    return doc_out(service.get_document(db, owner, doc_id))


class DocPatch(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    folder_id: str | None = None
    starred: bool | None = None
    tags: list[str] | None = Field(default=None, max_length=100)


@router.patch("/documents/{doc_id}")
def patch_document(doc_id: str, body: DocPatch, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    doc = _live(service.get_document(db, owner, doc_id))
    if body.name is not None:
        doc.name = clean_name(body.name)
    if "folder_id" in body.model_fields_set:
        doc.folder_id = service.target_folder(db, owner, body.folder_id)
    if body.starred is not None:
        doc.starred = body.starred
    if body.tags is not None:
        doc.tags = clean_tags(body.tags)
    if body.model_fields_set - {"starred"}:
        doc.updated = utcnow()
    db.flush()
    return doc_out(doc)


@router.post("/documents/{doc_id}/open", response_model=FileOut)
def open_document(
    doc_id: str,
    version: int | None = Query(default=None, ge=1),
    track: bool = Query(default=True, description="Record the open in Recent (false for thumbnails)"),
    owner: str = Depends(library_owner),
    db: Session = Depends(get_db),
):
    doc = _live(service.get_document(db, owner, doc_id))
    sf = service.materialize(doc, version)
    if track:
        doc.last_opened = utcnow()
        db.flush()
    same = version is None or version == doc.current_version
    return file_out(sf, page_count=doc.page_count if same and doc.page_count is not None else None)


@router.get("/documents/{doc_id}/download")
def download_document(
    doc_id: str,
    version: int | None = Query(default=None, ge=1),
    inline: bool = False,
    owner: str = Depends(library_owner),
    db: Session = Depends(get_db),
):
    doc = service.get_document(db, owner, doc_id)
    path = service.document_path(doc, version)
    # Library files are long-lived and their type comes from the uploader: never let HTML, SVG or
    # scripts render on the API origin. Unsafe types are always attachments, and nothing sniffs.
    safe = doc.mime in _INLINE_SAFE
    return FileResponse(
        path,
        media_type=doc.mime if safe else "application/octet-stream",
        filename=service.download_name(doc, path),
        content_disposition_type="inline" if inline and safe else "attachment",
        headers=_FILE_HEADERS,
    )


_FILE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "Cache-Control": "private, no-store",
}
_THUMB_WIDTHS = (96, 160, 240, 320, 480)


@router.get("/documents/{doc_id}/thumbnail")
def document_thumbnail(
    doc_id: str,
    width: int = Query(default=240, ge=32, le=800),
    owner: str = Depends(library_owner),
    db: Session = Depends(get_db),
):
    """PNG preview of page 1 of the current version, rendered straight from library storage.

    Cached next to the versions as ``thumb-v<n>-<width>.png`` (not counted towards the quota), so a
    grid of thumbnails never copies documents into the upload store.
    """
    doc = service.get_document(db, owner, doc_id)
    if doc.mime != "application/pdf":
        raise _err(415, "no_preview", "Previews are only available for PDF documents.")
    w = next((x for x in _THUMB_WIDTHS if x >= width), _THUMB_WIDTHS[-1])
    cached = service.doc_dir(doc) / f"thumb-v{int(doc.current_version)}-{w}.png"
    headers = {"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"}
    if cached.is_file():
        return FileResponse(cached, media_type="image/png", headers=headers)
    src = service.document_path(doc)
    try:
        with pymupdf.open(src) as pdf:
            if pdf.needs_pass or pdf.page_count < 1:
                raise _err(415, "no_preview", "This document has no preview.")
            page = pdf[0]
            zoom = min(w / max(page.rect.width, 1), 4.0)
            png = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - damaged PDFs simply have no preview
        raise _err(415, "no_preview", "This document has no preview.") from e
    for old in cached.parent.glob("thumb-*.png"):
        if old.name != cached.name and not old.name.startswith(f"thumb-v{int(doc.current_version)}-"):
            old.unlink(missing_ok=True)
    tmp = cached.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(png)
        os.replace(tmp, cached)
    except OSError:
        tmp.unlink(missing_ok=True)
    return Response(content=png, media_type="image/png", headers=headers)


class VersionIn(BaseModel):
    file_id: str = Field(min_length=32, max_length=32)
    note: str = Field(default="", max_length=2000)
    source: str = Field(default="save", max_length=64)


@router.post("/documents/{doc_id}/versions")
def add_document_version(
    doc_id: str,
    body: VersionIn,
    owner: str = Depends(library_owner),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    if not _HTTP_SOURCE.match(body.source):
        raise _err(400, "invalid_source", "Unknown version source.")
    sf = store.get(body.file_id)
    ver = service.add_version(db, owner, doc_id, sf.fs_path, body.source, body.note, name=sf.name, tier=principal.tier)
    doc = service.get_document(db, owner, doc_id)
    return {"version": version_out(ver, doc.current_version), "document": doc_out(doc)}


@router.get("/documents/{doc_id}/versions")
def list_versions(doc_id: str, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    doc = service.get_document(db, owner, doc_id)
    rows = db.scalars(
        select(LibraryVersion).where(LibraryVersion.doc_id == doc.id).order_by(LibraryVersion.version.desc())
    ).all()
    return [version_out(v, doc.current_version) for v in rows]


@router.post("/documents/{doc_id}/versions/{version}/restore")
def restore_version(
    doc_id: str,
    version: int,
    owner: str = Depends(library_owner),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    doc = service.get_document(db, owner, doc_id)
    old = db.scalar(select(LibraryVersion).where(LibraryVersion.doc_id == doc.id, LibraryVersion.version == version))
    if old is None:
        raise _err(404, "version_not_found", f"Version {version} not found.")
    src = service.document_path(doc, version)
    ver = service.add_version(
        db,
        owner,
        doc.id,
        src,
        "restore",
        f"Restored from version {version}",
        name=f"x{src.suffix}",
        tier=principal.tier,
    )
    return {"version": version_out(ver, doc.current_version), "document": doc_out(doc)}


class CopyIn(BaseModel):
    folder_id: str | None = None
    name: str | None = Field(default=None, max_length=255)


@router.post("/documents/{doc_id}/copy")
def copy_document(
    doc_id: str,
    body: CopyIn | None = None,
    owner: str = Depends(library_owner),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    body = body or CopyIn()
    doc = _live(service.get_document(db, owner, doc_id))
    src = service.document_path(doc)
    if body.name:
        name = body.name
    else:
        p = Path(doc.name)
        name = f"{p.stem} (copy){p.suffix}"[:255]
    if "folder_id" in body.model_fields_set:
        folder = body.folder_id
    else:
        current = db.get(LibraryFolder, doc.folder_id) if doc.folder_id else None
        folder = current.id if current is not None and current.trashed_at is None else None
    new = service.import_bytes(
        db,
        owner,
        src,
        name,
        doc.mime,
        folder,
        "copy",
        note=f"Copied from {doc.name}",
        tags=list(doc.tags or []),
        tier=principal.tier,
    )
    return doc_out(new)


def _live(doc: LibraryDocument) -> LibraryDocument:
    """Only documents outside the trash can be changed, copied or opened."""
    if doc.trashed_at is not None:
        raise _err(409, "trashed", "This document is in the trash. Restore it first.")
    return doc


def _trash_doc(doc: LibraryDocument, now: datetime) -> None:
    if doc.trashed_at is None:
        doc.trashed_at = now
        db = object_session(doc)
        if db is not None:
            queue_event(db, doc.owner, "library.document.deleted", {"document": event_doc(doc), "permanent": False})


def _restore_doc(db: Session, doc: LibraryDocument) -> None:
    doc.trashed_at = None
    if doc.folder_id:
        f = db.get(LibraryFolder, doc.folder_id)
        if f is None or f.owner != doc.owner or f.trashed_at is not None:
            doc.folder_id = None


@router.delete("/documents/{doc_id}")
def trash_document(doc_id: str, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    doc = service.get_document(db, owner, doc_id)
    _trash_doc(doc, utcnow())
    db.flush()
    return doc_out(doc)


@router.post("/documents/{doc_id}/restore")
def restore_document(doc_id: str, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    doc = service.get_document(db, owner, doc_id)
    _restore_doc(db, doc)
    db.flush()
    return doc_out(doc)


@router.delete("/documents/{doc_id}/permanent")
def delete_document_permanently(doc_id: str, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    doc = service.get_document(db, owner, doc_id)
    service.delete_document(db, doc)
    return {"deleted": True, "id": doc_id}


class BulkIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)
    action: Literal["move", "star", "unstar", "trash", "restore", "delete"]
    folder_id: str | None = None


@router.post("/documents/bulk")
def bulk_documents(body: BulkIn, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    target = service.target_folder(db, owner, body.folder_id) if body.action == "move" else None
    now = utcnow()
    done: list[str] = []
    missing: list[str] = []
    skipped: list[str] = []
    for raw in dict.fromkeys(body.ids):
        did = valid_uuid(raw)
        doc = db.get(LibraryDocument, did) if did else None
        if doc is None or doc.owner != owner:
            missing.append(raw)
            continue
        if body.action in ("move", "star", "unstar") and doc.trashed_at is not None:
            skipped.append(doc.id)
            continue
        if body.action == "move":
            doc.folder_id, doc.updated = target, now
        elif body.action in ("star", "unstar"):
            doc.starred = body.action == "star"
        elif body.action == "trash":
            _trash_doc(doc, now)
        elif body.action == "restore":
            _restore_doc(db, doc)
        elif body.action == "delete":
            service.delete_document(db, doc)
        done.append(doc.id if body.action != "delete" else raw)
    db.flush()
    return {"action": body.action, "updated": len(done), "ids": done, "missing": missing, "skipped": skipped}


@router.post("/trash/empty")
def empty_trash(owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    n = service.purge_trash(db, owner=owner, all_trash=True)
    return {"deleted": n}


@router.get("/recent")
def recent_documents(
    limit: int = Query(default=20, ge=1, le=100), owner: str = Depends(library_owner), db: Session = Depends(get_db)
):
    D = LibraryDocument
    rows = db.scalars(
        select(D)
        .where(D.owner == owner, D.trashed_at.is_(None), D.last_opened.is_not(None))
        .order_by(D.last_opened.desc())
        .limit(limit)
    ).all()
    return [doc_out(d) for d in rows]


@router.get("/usage")
def library_usage(
    owner: str = Depends(library_owner), principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    tier = principal.tier
    return {**service.usage(db, owner, tier), "tier": tier}


# ---- folders ------------------------------------------------------------------------------------


def _folder_counts(db: Session, owner: str) -> tuple[dict[str, int], dict[str, int]]:
    docs = dict(
        db.execute(
            select(LibraryDocument.folder_id, func.count())
            .where(
                LibraryDocument.owner == owner,
                LibraryDocument.trashed_at.is_(None),
                LibraryDocument.folder_id.is_not(None),
            )
            .group_by(LibraryDocument.folder_id)
        ).all()
    )
    subs = dict(
        db.execute(
            select(LibraryFolder.parent_id, func.count())
            .where(
                LibraryFolder.owner == owner, LibraryFolder.trashed_at.is_(None), LibraryFolder.parent_id.is_not(None)
            )
            .group_by(LibraryFolder.parent_id)
        ).all()
    )
    return docs, subs


@router.get("/folders")
def list_folders(
    parent_id: str | None = Query(default=None, description="'root' for top level; omit for every folder"),
    trashed: bool = False,
    owner: str = Depends(library_owner),
    db: Session = Depends(get_db),
):
    F = LibraryFolder
    query = select(F).where(F.owner == owner)
    if trashed:
        # Top-level trashed folders only (their contents come back with them).
        trashed_ids = select(F.id).where(F.owner == owner, F.trashed_at.is_not(None))
        query = query.where(F.trashed_at.is_not(None), or_(F.parent_id.is_(None), F.parent_id.not_in(trashed_ids)))
    else:
        query = query.where(F.trashed_at.is_(None))
    if parent_id == "root":
        query = query.where(F.parent_id.is_(None))
    elif parent_id:
        query = query.where(F.parent_id == service.get_folder(db, owner, parent_id).id)
    rows = db.scalars(query.order_by(func.lower(F.name), F.id)).all()
    docs, subs = _folder_counts(db, owner)
    return [folder_out(f, docs.get(f.id, 0), subs.get(f.id, 0)) for f in rows]


class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    parent_id: str | None = None


def _depth(db: Session, owner: str, folder_id: str | None) -> int:
    depth, cur, seen = 0, folder_id, set()
    while cur and cur not in seen:
        seen.add(cur)
        f = db.get(LibraryFolder, cur)
        if f is None or f.owner != owner:
            break
        depth += 1
        cur = f.parent_id
    return depth


def _check_unique(db: Session, owner: str, parent: str | None, name: str, exclude: str | None = None) -> None:
    F = LibraryFolder
    q = select(F.id).where(F.owner == owner, F.trashed_at.is_(None), func.lower(F.name) == name.lower())
    q = q.where(F.parent_id.is_(None) if parent is None else F.parent_id == parent)
    if exclude:
        q = q.where(F.id != exclude)
    if db.scalar(q.limit(1)):
        raise _err(409, "folder_exists", f'A folder named "{name}" already exists here.')


@router.post("/folders")
def create_folder(body: FolderIn, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    name = clean_name(body.name, "Folder name")
    parent = service.target_folder(db, owner, body.parent_id)
    if _depth(db, owner, parent) >= library_settings.max_folder_depth:
        raise _err(400, "too_deep", "Folders cannot be nested that deeply.")
    _check_unique(db, owner, parent, name)
    f = LibraryFolder(id=str(uuid.uuid4()), owner=owner, parent_id=parent, name=name, created=utcnow())
    db.add(f)
    db.flush()
    return folder_out(f)


class FolderPatch(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    parent_id: str | None = None


@router.patch("/folders/{folder_id}")
def patch_folder(folder_id: str, body: FolderPatch, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    f = service.get_folder(db, owner, folder_id)
    name = clean_name(body.name, "Folder name") if body.name is not None else f.name
    parent = f.parent_id
    if "parent_id" in body.model_fields_set:
        parent = service.target_folder(db, owner, body.parent_id)
        if parent is not None and (parent == f.id or parent in service.descendants(db, owner, f.id)):
            raise _err(400, "folder_cycle", "A folder cannot be moved into itself or one of its subfolders.")
        subtree = 1 + max(
            (_depth(db, owner, d) - _depth(db, owner, f.id) for d in service.descendants(db, owner, f.id)), default=0
        )
        if _depth(db, owner, parent) + subtree > library_settings.max_folder_depth:
            raise _err(400, "too_deep", "Folders cannot be nested that deeply.")
    if name != f.name or parent != f.parent_id:
        _check_unique(db, owner, parent, name, exclude=f.id)
    f.name, f.parent_id = name, parent
    db.flush()
    docs, subs = _folder_counts(db, owner)
    return folder_out(f, docs.get(f.id, 0), subs.get(f.id, 0))


@router.delete("/folders/{folder_id}")
def trash_folder(folder_id: str, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    f = service.get_folder(db, owner, folder_id)
    now = utcnow()
    ids = [f.id, *service.descendants(db, owner, f.id)]
    for sub in db.scalars(select(LibraryFolder).where(LibraryFolder.owner == owner, LibraryFolder.id.in_(ids))).all():
        if sub.trashed_at is None:
            sub.trashed_at = now
    n = 0
    for doc in db.scalars(
        select(LibraryDocument).where(LibraryDocument.owner == owner, LibraryDocument.folder_id.in_(ids))
    ).all():
        if doc.trashed_at is None:
            doc.trashed_at = now
            n += 1
    db.flush()
    return {"trashed": True, "id": f.id, "folders": len(ids), "documents": n}


@router.post("/folders/{folder_id}/restore")
def restore_folder(folder_id: str, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    f = service.get_folder(db, owner, folder_id, allow_trashed=True)
    when = f.trashed_at
    if when is None:
        return folder_out(f)
    ids = [f.id, *service.descendants(db, owner, f.id)]
    for sub in db.scalars(select(LibraryFolder).where(LibraryFolder.owner == owner, LibraryFolder.id.in_(ids))).all():
        if sub.trashed_at is not None and sub.trashed_at >= when:
            sub.trashed_at = None
    for doc in db.scalars(
        select(LibraryDocument).where(LibraryDocument.owner == owner, LibraryDocument.folder_id.in_(ids))
    ).all():
        if doc.trashed_at is not None and doc.trashed_at >= when:
            doc.trashed_at = None
    if f.parent_id:
        parent = db.get(LibraryFolder, f.parent_id)
        if parent is None or parent.trashed_at is not None:
            f.parent_id = None
    try:
        _check_unique(db, owner, f.parent_id, f.name, exclude=f.id)
    except HTTPException:
        f.name = f"{f.name} (restored)"[:255]
    db.flush()
    return folder_out(f)


@router.delete("/folders/{folder_id}/permanent")
def delete_folder_permanently(folder_id: str, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    f = service.get_folder(db, owner, folder_id, allow_trashed=True)
    n = service.delete_folder(db, f)
    return {"deleted": True, "id": folder_id, "documents": n}


@router.get("/folders/{folder_id}/path")
def folder_path(folder_id: str, owner: str = Depends(library_owner), db: Session = Depends(get_db)):
    f = service.get_folder(db, owner, folder_id, allow_trashed=True)
    chain: list[dict] = []
    seen: set[str] = set()
    cur: LibraryFolder | None = f
    while cur is not None and cur.id not in seen and len(chain) <= library_settings.max_folder_depth + 1:
        seen.add(cur.id)
        chain.append({"id": cur.id, "name": cur.name})
        nxt = db.get(LibraryFolder, cur.parent_id) if cur.parent_id else None
        cur = nxt if nxt is not None and nxt.owner == owner else None
    return list(reversed(chain))
