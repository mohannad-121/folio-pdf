"""Automatic two-way Document Library sync between the desktop app and the signed-in account.

Only active on a desktop engine with plans (``settings.desktop_plans``) while a user is signed in.
The website, self-hosted servers and signed-out desktop users are unaffected.

Data flow::

    desktop UI --(bearer = user's Supabase token)--> local engine  POST /api/library/sync/run
    local engine worker --(same token)--> hosted API  GET  /api/library/sync/manifest
                                                       POST /api/library/documents/upload
                                                       POST /api/library/documents/{id}/versions/upload
                                                       GET  /api/library/documents/{id}/download?version=n
                                                       PATCH/DELETE/restore documents and folders

The token is only kept in memory (never written to disk). The UI calls ``/run`` on sign-in, at
start-up, on window focus and every 5 minutes, so the worker always has a fresh token; the worker
also runs on its own 5 seconds after local library changes and every 5 minutes, and backs off
(30 s ... 10 min) while the hosted API is unreachable or still waking up.

State (local SQLite, :mod:`app.models.library_sync`): one ``LibrarySyncAccount`` per account that
synced on this machine, and ``LibrarySyncLink`` rows mapping local <-> cloud documents and folders
per account with the version numbers, sha256 and metadata (name, folder, star, tags, trash) both
sides agreed on at the last sync. Each run compares both sides against that base:

* content: only one side changed -> its new versions are copied to the other side (versions
  added locally are pushed one by one, cloud versions are downloaded one by one). Both changed to
  different bytes -> conflict: keep both. The cloud document keeps the original name (and is
  downloaded as a new local document), the local one is renamed
  "<name> (conflict copy from this computer)" and uploaded as a new cloud document.
* metadata: per field, the side that changed wins; when both changed, the cloud wins.
* new documents/folders on one side are created on the other (identical bytes are linked
  instead of copied); a permanent delete on one side moves the other copy to the trash (unless
  it was edited since, then it is copied back instead).
* the cloud quota is respected: a document that does not fit stays local-only and is listed in
  the status ("N not synced (storage full)"); it is retried on every run.

Accounts: the local library has one owner. The first account that signs in on a machine gets
the existing local documents uploaded. When the machine was already synced with another account,
documents that belong to that account (or existed before this account first signed in) are only
uploaded after the user agreed ("Upload these N local documents to <email>?" ->
``POST /api/library/sync/confirm``); declining remembers it per document. Signing out stops the
worker; local files stay.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from ..auth import get_principal
from ..config import settings
from ..db import iso, session_scope, utcnow, valid_uuid
from ..desktop_plan import FETCH_TIMEOUT
from ..models.library import LibraryDocument, LibraryFolder, LibraryVersion
from ..models.library_sync import LibrarySyncAccount, LibrarySyncLink
from . import library as lib

log = logging.getLogger("folio.library.sync")

OWNER = "local"
SYNC_INTERVAL = 300.0  # seconds between automatic runs
DEBOUNCE = 5.0  # after a local library change
BACKOFF = (30.0, 60.0, 120.0, 300.0, 600.0)  # offline / hosted API asleep
CONFLICT_SUFFIX = " (conflict copy from this computer)"
NOTE_PULL = "Synced from your AM PDF Editor account"
NOTE_PUSH = "Synced from the AM PDF Editor desktop app"
_INTERNAL = "folio_library_sync_internal"
_CHANGED = "folio_library_sync_changed"

# Tests inject an ``httpx.MockTransport`` here.
_transport: httpx.BaseTransport | None = None

ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/library/sync/run"): "library",
    ("POST", "/api/library/sync/confirm"): "library",
}
NON_TASK_TOOLS: set[str] = {"library"}


class SyncOffline(Exception):
    """The hosted API could not be reached, timed out or answered 5xx (asleep, deploying...)."""


class SyncAuthError(Exception):
    """The hosted API rejected the session (expired token)."""


class RemoteError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message


# ---- hosted API client ----------------------------------------------------------------------------


class RemoteLibrary:
    """The signed-in account's library on the hosted API."""

    def __init__(self, base_url: str, token: str) -> None:
        self.base = base_url.rstrip("/")
        self._client = httpx.Client(
            base_url=self.base,
            timeout=FETCH_TIMEOUT,
            transport=_transport,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> RemoteLibrary:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            r = self._client.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise SyncOffline(f"could not reach {self.base}: {e}") from e
        return self._check(r)

    @staticmethod
    def _check(r: httpx.Response) -> httpx.Response:
        if r.status_code in (401, 403):
            raise SyncAuthError(f"{r.status_code}: {r.text[:200]}")
        if r.status_code >= 500 or r.status_code in (408, 425, 429):
            raise SyncOffline(f"the AM PDF Editor service answered {r.status_code}")
        if r.status_code >= 400:
            code, message = "error", r.text[:300]
            try:
                d = r.json().get("detail")
                if isinstance(d, dict):
                    code, message = str(d.get("code") or code), str(d.get("message") or message)
                elif isinstance(d, str):
                    message = d
            except (ValueError, AttributeError):
                pass
            raise RemoteError(r.status_code, code, message)
        return r

    def _json(self, method: str, path: str, **kw) -> dict:
        try:
            data = self._req(method, path, **kw).json()
        except ValueError as e:
            raise SyncOffline("the AM PDF Editor service sent an unreadable answer") from e
        return data if isinstance(data, dict) else {"items": data}

    def manifest(self) -> dict:
        m = self._json("GET", "/api/library/sync/manifest")
        if not isinstance(m.get("documents"), list) or not isinstance(m.get("folders"), list):
            raise SyncOffline("the AM PDF Editor service does not support library sync yet")
        return m

    def upload(self, path: Path, name: str, mime: str, folder_id: str | None) -> dict:
        with path.open("rb") as f:
            data = {"folder_id": folder_id} if folder_id else {}
            return self._json("POST", "/api/library/documents/upload", files={"file": (name, f, mime)}, data=data)

    def push_version(self, doc_id: str, path: Path, name: str, mime: str) -> dict:
        with path.open("rb") as f:
            out = self._json(
                "POST",
                f"/api/library/documents/{doc_id}/versions/upload",
                files={"file": (name, f, mime)},
                data={"note": NOTE_PUSH, "source": "save"},
            )
        return out.get("document") or {}

    def download(self, doc_id: str, version: int, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._client.stream(
                "GET", f"/api/library/documents/{doc_id}/download", params={"version": version}
            ) as r:
                if r.status_code >= 400:
                    r.read()
                    self._check(r)
                with dest.open("wb") as out:
                    for chunk in r.iter_bytes(1024 * 1024):
                        out.write(chunk)
        except httpx.HTTPError as e:
            raise SyncOffline(f"download interrupted: {e}") from e

    def patch_doc(self, doc_id: str, body: dict) -> dict:
        return self._json("PATCH", f"/api/library/documents/{doc_id}", json=body)

    def trash_doc(self, doc_id: str) -> None:
        self._req("DELETE", f"/api/library/documents/{doc_id}")

    def restore_doc(self, doc_id: str) -> None:
        self._req("POST", f"/api/library/documents/{doc_id}/restore")

    def create_folder(self, name: str, parent_id: str | None) -> dict:
        return self._json("POST", "/api/library/folders", json={"name": name, "parent_id": parent_id})

    def patch_folder(self, folder_id: str, body: dict) -> None:
        self._req("PATCH", f"/api/library/folders/{folder_id}", json=body)

    def trash_folder(self, folder_id: str) -> None:
        self._req("DELETE", f"/api/library/folders/{folder_id}")

    def restore_folder(self, folder_id: str) -> None:
        self._req("POST", f"/api/library/folders/{folder_id}/restore")


# ---- helpers --------------------------------------------------------------------------------------


@contextlib.contextmanager
def _local() -> Iterator[Session]:
    """A local transaction whose library changes do not schedule another sync."""
    with session_scope() as s:
        s.info[_INTERNAL] = True
        yield s


def conflict_name(name: str) -> str:
    p = Path(name)
    suffix = p.suffix if 0 < len(p.suffix) <= 10 else ""
    stem = name[: -len(suffix)] if suffix else name
    return f"{stem}{CONFLICT_SUFFIX}{suffix}"[:255]


def merge3(local: dict, remote: dict, base: dict) -> tuple[dict, dict, dict]:
    """Three-way merge per field: (merged, changes for the local side, changes for the cloud side).

    The side that changed since ``base`` wins; when both changed differently, the cloud wins."""
    merged: dict = {}
    to_local: dict = {}
    to_remote: dict = {}
    for k in local:
        lv, rv = local[k], remote.get(k)
        if lv == rv:
            merged[k] = lv
        elif k in base and lv == base[k]:
            merged[k] = to_local[k] = rv
        elif k in base and rv == base[k]:
            merged[k] = to_remote[k] = lv
        else:
            merged[k] = to_local[k] = rv
    return merged, to_local, to_remote


def _tmp_dir() -> Path:
    d = settings.data_dir / "library-sync-tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class _Doc:
    id: str
    name: str
    folder_id: str | None
    starred: bool
    tags: list
    trashed: bool
    sha256: str
    current_version: int
    mime: str
    size: int
    created: datetime | None = None
    available: bool = True


@dataclass
class _Folder:
    id: str
    name: str
    parent_id: str | None
    trashed: bool


def _local_docs(s: Session) -> dict[str, _Doc]:
    rows = s.scalars(select(LibraryDocument).where(LibraryDocument.owner == OWNER)).all()
    return {
        d.id: _Doc(
            d.id,
            d.name,
            d.folder_id,
            bool(d.starred),
            list(d.tags or []),
            d.trashed_at is not None,
            d.sha256,
            int(d.current_version),
            d.mime,
            int(d.size or 0),
            d.created,
        )
        for d in rows
    }


def _local_folders(s: Session) -> dict[str, _Folder]:
    rows = s.scalars(select(LibraryFolder).where(LibraryFolder.owner == OWNER)).all()
    return {f.id: _Folder(f.id, f.name, f.parent_id, f.trashed_at is not None) for f in rows}


def _remote_docs(man: dict) -> dict[str, _Doc]:
    out: dict[str, _Doc] = {}
    for d in man.get("documents") or []:
        did = valid_uuid(d.get("id")) if isinstance(d, dict) else None
        if not did:
            continue
        out[did] = _Doc(
            did,
            str(d.get("name") or "document"),
            valid_uuid(d.get("folder_id")),
            bool(d.get("starred")),
            list(d.get("tags") or []),
            bool(d.get("trashed_at")),
            str(d.get("sha256") or ""),
            int(d.get("current_version") or 1),
            str(d.get("mime") or "application/octet-stream"),
            int(d.get("size") or 0),
            None,
            bool(d.get("available", True)),
        )
    return out


def _remote_folders(man: dict) -> dict[str, _Folder]:
    out: dict[str, _Folder] = {}
    for f in man.get("folders") or []:
        fid = valid_uuid(f.get("id")) if isinstance(f, dict) else None
        if fid:
            out[fid] = _Folder(
                fid, str(f.get("name") or "Folder"), valid_uuid(f.get("parent_id")), bool(f.get("trashed_at"))
            )
    return out


def _depth(folders: dict[str, _Folder], fid: str) -> int:
    n, cur, seen = 0, folders.get(fid), set()
    while cur is not None and cur.parent_id and cur.id not in seen:
        seen.add(cur.id)
        n += 1
        cur = folders.get(cur.parent_id)
    return n


# ---- one sync run --------------------------------------------------------------------------------


@dataclass
class SyncResult:
    uploaded: int = 0
    downloaded: int = 0
    versions_pushed: int = 0
    versions_pulled: int = 0
    conflicts: int = 0
    metadata_pushed: int = 0
    metadata_pulled: int = 0
    trashed: int = 0
    folders_created: int = 0
    not_synced: list[dict] = field(default_factory=list)  # [{id, name, reason}]
    errors: list[dict] = field(default_factory=list)  # [{id, name, message}]
    pending: list[str] = field(default_factory=list)  # local ids waiting for consent
    email: str = ""

    def as_dict(self) -> dict:
        return {
            "uploaded": self.uploaded,
            "downloaded": self.downloaded,
            "versions_pushed": self.versions_pushed,
            "versions_pulled": self.versions_pulled,
            "conflicts": self.conflicts,
            "metadata_pushed": self.metadata_pushed,
            "metadata_pulled": self.metadata_pulled,
            "trashed": self.trashed,
            "folders_created": self.folders_created,
            "not_synced": self.not_synced,
            "errors": self.errors,
            "needs_confirmation": {"count": len(self.pending), "email": self.email} if self.pending else None,
        }


class _Run:
    def __init__(self, account_id: str, email: str, remote: RemoteLibrary, manifest: dict) -> None:
        self.acct = account_id
        self.email = email
        self.remote = remote
        self.rdocs = _remote_docs(manifest)
        self.rfolders = _remote_folders(manifest)
        usage = manifest.get("usage") or {}
        self.r_used = int(usage.get("bytes_used") or 0)
        quota = usage.get("quota_bytes")
        self.r_quota = int(quota) if isinstance(quota, int | float) else None
        self.res = SyncResult(email=email)
        self.l2r: dict[str, str] = {}  # local folder id -> remote folder id
        self.r2l: dict[str, str] = {}
        self.own: set[str] = set()  # local docs that were linked to this account during this run

    # -- account
    def _account(self) -> LibrarySyncAccount:
        with _local() as s:
            row = s.get(LibrarySyncAccount, self.acct)
            if row is None:
                others = s.scalar(
                    select(LibrarySyncAccount.account_id).where(LibrarySyncAccount.account_id != self.acct).limit(1)
                ) or s.scalar(select(LibrarySyncLink.id).where(LibrarySyncLink.account_id != self.acct).limit(1))
                row = LibrarySyncAccount(
                    account_id=self.acct, email=self.email, first_seen=utcnow(), needs_consent=bool(others)
                )
                s.add(row)
            elif self.email and row.email != self.email:
                row.email = self.email
            s.flush()
            s.expunge(row)
            return row

    def execute(self) -> SyncResult:
        self.account = self._account()
        self._folders()
        self._docs()
        with _local() as s:
            row = s.get(LibrarySyncAccount, self.acct)
            if row is not None:
                row.last_sync_at = utcnow()
                row.last_error = ""
        return self.res

    def _error(self, item_id: str, name: str, e: Exception) -> None:
        if isinstance(e, SyncOffline | SyncAuthError):
            raise e
        log.warning("Library sync: %s (%s) failed: %s", name, item_id, e)
        msg = e.message if isinstance(e, RemoteError) else (e.detail if isinstance(e, HTTPException) else str(e))
        if isinstance(msg, dict):
            msg = msg.get("message") or str(msg)
        self.res.errors.append({"id": item_id, "name": name, "message": str(msg)[:300]})

    # -- links
    def _links(self, kind: str) -> list[LibrarySyncLink]:
        with _local() as s:
            rows = s.scalars(
                select(LibrarySyncLink).where(LibrarySyncLink.account_id == self.acct, LibrarySyncLink.kind == kind)
            ).all()
            for r in rows:
                s.expunge(r)
            return list(rows)

    def _save_link(self, kind: str, local_id: str, remote_id: str | None, **values) -> None:
        with _local() as s:
            row = s.scalar(
                select(LibrarySyncLink).where(
                    LibrarySyncLink.account_id == self.acct,
                    LibrarySyncLink.kind == kind,
                    LibrarySyncLink.local_id == local_id,
                )
            )
            if row is None:
                row = LibrarySyncLink(id=str(uuid.uuid4()), account_id=self.acct, kind=kind, local_id=local_id)
                s.add(row)
            row.remote_id = remote_id
            row.state = values.pop("state", "linked")
            for k, v in values.items():
                setattr(row, k, v)
            row.updated_at = utcnow()

    def _drop_link(self, kind: str, local_id: str) -> None:
        with _local() as s:
            s.query(LibrarySyncLink).filter(
                LibrarySyncLink.account_id == self.acct,
                LibrarySyncLink.kind == kind,
                LibrarySyncLink.local_id == local_id,
            ).delete(synchronize_session=False)

    # ---- folders ---------------------------------------------------------------------------------

    def _fvals_local(self, f: _Folder) -> dict:
        return {"name": f.name, "parent": self.l2r.get(f.parent_id) if f.parent_id else None, "trashed": f.trashed}

    @staticmethod
    def _fvals_remote(f: _Folder) -> dict:
        return {"name": f.name, "parent": f.parent_id, "trashed": f.trashed}

    def _folders(self) -> None:
        with _local() as s:
            lf = _local_folders(s)
        rf = self.rfolders
        live: list[LibrarySyncLink] = []
        for link in self._links("folder"):
            lo, ro = lf.get(link.local_id), rf.get(link.remote_id or "")
            if lo is not None and ro is not None:
                self.l2r[lo.id], self.r2l[ro.id] = ro.id, lo.id
                live.append(link)
                continue
            try:
                if lo is None and ro is not None and not ro.trashed:
                    self.remote.trash_folder(ro.id)
                elif ro is None and lo is not None and not lo.trashed:
                    with _local() as s:
                        lib.trash_folder(folder_id=lo.id, owner=OWNER, db=s)
                self._drop_link("folder", link.local_id)
            except (RemoteError, HTTPException) as e:
                self._error(link.local_id, (lo or ro).name if (lo or ro) else "folder", e)

        # New local folders, parents first: link a cloud folder with the same name and parent, or create one.
        for lo in sorted(
            (f for f in lf.values() if f.id not in self.l2r and not f.trashed), key=lambda f: _depth(lf, f.id)
        ):
            parent = self.l2r.get(lo.parent_id) if lo.parent_id else None
            match = next(
                (
                    r
                    for r in rf.values()
                    if r.id not in self.r2l
                    and not r.trashed
                    and r.parent_id == parent
                    and r.name.casefold() == lo.name.casefold()
                ),
                None,
            )
            try:
                if match is None:
                    created = self.remote.create_folder(lo.name, parent)
                    match = _Folder(str(created["id"]), str(created.get("name") or lo.name), parent, False)
                    rf[match.id] = match
                    self.res.folders_created += 1
                self.l2r[lo.id], self.r2l[match.id] = match.id, lo.id
                self._save_link("folder", lo.id, match.id, base={"name": lo.name, "parent": parent, "trashed": False})
            except (RemoteError, KeyError) as e:
                self._error(lo.id, lo.name, e)

        # New cloud folders: create them locally.
        for ro in sorted(
            (f for f in rf.values() if f.id not in self.r2l and not f.trashed), key=lambda f: _depth(rf, f.id)
        ):
            parent = self.r2l.get(ro.parent_id) if ro.parent_id else None
            try:
                with _local() as s:
                    name = self._free_folder_name(s, parent, ro.name)
                    f = LibraryFolder(id=str(uuid.uuid4()), owner=OWNER, parent_id=parent, name=name, created=utcnow())
                    s.add(f)
                    s.flush()
                    lf[f.id] = _Folder(f.id, name, parent, False)
                self.l2r[f.id], self.r2l[ro.id] = ro.id, f.id
                self._save_link("folder", f.id, ro.id, base={"name": name, "parent": ro.parent_id, "trashed": False})
                self.res.folders_created += 1
            except (HTTPException, ValueError) as e:
                self._error(ro.id, ro.name, e)

        for link in live:
            lo, ro = lf[link.local_id], rf[link.remote_id or ""]
            merged, to_local, to_remote = merge3(self._fvals_local(lo), self._fvals_remote(ro), dict(link.base or {}))
            try:
                if to_remote:
                    self._apply_folder_remote(ro, to_remote)
                    self.res.metadata_pushed += 1
                if to_local:
                    self._apply_folder_local(lo, to_local)
                    self.res.metadata_pulled += 1
                self._save_link("folder", lo.id, ro.id, base=merged)
            except (RemoteError, HTTPException) as e:
                self._error(lo.id, lo.name, e)

    @staticmethod
    def _free_folder_name(s: Session, parent: str | None, name: str) -> str:
        F = LibraryFolder
        taken = {
            n.casefold()
            for n in s.scalars(
                select(F.name).where(
                    F.owner == OWNER,
                    F.trashed_at.is_(None),
                    F.parent_id.is_(None) if parent is None else F.parent_id == parent,
                )
            ).all()
        }
        if name.casefold() not in taken:
            return name
        for i in range(2, 1000):
            cand = f"{name} ({i})"[:255]
            if cand.casefold() not in taken:
                return cand
        return f"{name} ({uuid.uuid4().hex[:6]})"[:255]

    def _apply_folder_remote(self, ro: _Folder, ch: dict) -> None:
        if ch.get("trashed") is False:
            self.remote.restore_folder(ro.id)
        body = {}
        if "name" in ch:
            body["name"] = ch["name"]
        if "parent" in ch:
            body["parent_id"] = ch["parent"]
        if body:
            self.remote.patch_folder(ro.id, body)
        if ch.get("trashed") is True:
            self.remote.trash_folder(ro.id)

    def _apply_folder_local(self, lo: _Folder, ch: dict) -> None:
        with _local() as s:
            if ch.get("trashed") is False:
                lib.restore_folder(folder_id=lo.id, owner=OWNER, db=s)
            f = s.get(LibraryFolder, lo.id)
            if f is None:
                return
            if "name" in ch:
                f.name = lib.clean_name(ch["name"], "Folder name")
            if "parent" in ch:
                parent = self.r2l.get(ch["parent"]) if ch["parent"] else None
                if parent is not None and (parent == f.id or parent in lib.service.descendants(s, OWNER, f.id)):
                    parent = f.parent_id
                f.parent_id = parent
            s.flush()
            if ch.get("trashed") is True:
                lib.trash_folder(folder_id=lo.id, owner=OWNER, db=s)

    # ---- documents -------------------------------------------------------------------------------

    def _dvals_local(self, d: _Doc) -> dict:
        return {
            "name": d.name,
            "folder": self.l2r.get(d.folder_id) if d.folder_id else None,
            "starred": d.starred,
            "tags": list(d.tags),
            "trashed": d.trashed,
        }

    @staticmethod
    def _dvals_remote(d: _Doc) -> dict:
        return {"name": d.name, "folder": d.folder_id, "starred": d.starred, "tags": list(d.tags), "trashed": d.trashed}

    def _docs(self) -> None:
        with _local() as s:
            ld = _local_docs(s)
        rd = self.rdocs
        linked_remote: set[str] = set()
        for link in self._links("doc"):
            if link.state != "linked" or not link.remote_id:
                continue
            lo, ro = ld.get(link.local_id), rd.get(link.remote_id)
            if ro is not None:
                linked_remote.add(ro.id)
            try:
                if lo is None and ro is None:
                    self._drop_link("doc", link.local_id)
                elif lo is None:
                    # Deleted for good on this computer: trash the cloud copy unless it was edited since.
                    if not ro.trashed and ro.sha256 == link.sha256:
                        self.remote.trash_doc(ro.id)
                        self.res.trashed += 1
                    else:
                        linked_remote.discard(ro.id)  # edited in the cloud: it comes back as a new document
                    self._drop_link("doc", link.local_id)
                elif ro is None:
                    if not lo.trashed and lo.sha256 == link.sha256:
                        with _local() as s:
                            doc = s.get(LibraryDocument, lo.id)
                            if doc is not None:
                                lib._trash_doc(doc, utcnow())
                        self.res.trashed += 1
                    else:
                        self.own.add(lo.id)  # edited here: uploaded again as a new document
                    self._drop_link("doc", link.local_id)
                else:
                    self.own.add(lo.id)
                    self._pair(link, lo, ro)
            except (RemoteError, HTTPException, OSError) as e:
                self._error(link.local_id, (lo or ro).name if (lo or ro) else "document", e)

        # Fresh view of the local side (conflict copies were renamed and unlinked above).
        with _local() as s:
            ld = _local_docs(s)
            links = s.scalars(select(LibrarySyncLink).where(LibrarySyncLink.kind == "doc")).all()
            mine = {lk.local_id: lk.state for lk in links if lk.account_id == self.acct}
            others = {lk.local_id for lk in links if lk.account_id != self.acct and lk.state == "linked"}
        linked_local = {k for k, v in mine.items() if v == "linked"}

        new_remote = [r for r in rd.values() if r.id not in linked_remote and not r.trashed and r.available]
        by_sha: dict[str, _Doc] = {}
        for r in new_remote:
            if r.sha256 and r.sha256 not in by_sha:
                by_sha[r.sha256] = r
        claimed: set[str] = set()

        new_local = sorted(
            (d for d in ld.values() if d.id not in linked_local and not d.trashed),
            key=lambda d: (d.created or utcnow(), d.id),
        )
        uploads: list[_Doc] = []
        for lo in new_local:
            twin = by_sha.get(lo.sha256)
            if twin is not None and twin.id in claimed:
                twin = None
            if twin is not None:
                # The same bytes are already here: never download a duplicate, whatever happens below.
                claimed.add(twin.id)
            if mine.get(lo.id) == "excluded":
                continue
            foreign = lo.id not in self.own and (
                lo.id in others
                or (self.account.needs_consent and lo.created is not None and lo.created < self.account.first_seen)
            )
            if foreign and mine.get(lo.id) != "approved":
                self.res.pending.append(lo.id)
                continue
            if twin is not None:
                try:
                    self._link_twin(lo, twin)
                except (RemoteError, HTTPException) as e:
                    self._error(lo.id, lo.name, e)
                continue
            uploads.append(lo)

        for ro in new_remote:
            if ro.id in claimed:
                continue
            try:
                self._download_new(ro)
            except (RemoteError, HTTPException, OSError) as e:
                self._error(ro.id, ro.name, e)

        for lo in uploads:
            try:
                self._upload_new(lo)
            except (RemoteError, HTTPException, OSError) as e:
                self._error(lo.id, lo.name, e)

    def _fits(self, size: int) -> bool:
        return self.r_quota is None or self.r_used + size <= self.r_quota

    def _not_synced(self, lo: _Doc, reason: str) -> None:
        self.res.not_synced.append({"id": lo.id, "name": lo.name, "reason": reason})

    def _pair(self, link: LibrarySyncLink, lo: _Doc, ro: _Doc) -> None:
        l_changed = lo.sha256 != link.sha256
        r_changed = ro.sha256 != link.sha256
        if l_changed and r_changed and lo.sha256 != ro.sha256:
            self._conflict(link, lo, ro)
            return
        base = dict(link.base or {})
        merged, to_local, to_remote = merge3(self._dvals_local(lo), self._dvals_remote(ro), base)
        if to_remote:
            skipped = self._apply_doc_remote(ro, to_remote, merged["trashed"])
            for k in skipped:
                merged[k] = self._dvals_remote(ro)[k]
            self.res.metadata_pushed += 1
        if to_local:
            self._apply_doc_local(lo.id, to_local)
            self.res.metadata_pulled += 1
        values: dict = {"base": merged}
        if not merged["trashed"]:
            if l_changed and not r_changed:
                values.update(self._push_versions(link, lo, ro))
            elif r_changed and not l_changed and ro.available:
                values.update(self._pull_versions(link, lo, ro))
            elif l_changed and r_changed:  # same bytes on both sides
                values.update(sha256=lo.sha256, local_version=lo.current_version, remote_version=ro.current_version)
        self._save_link("doc", lo.id, ro.id, **values)

    def _apply_doc_remote(self, ro: _Doc, ch: dict, trashed: bool) -> list[str]:
        """Send metadata changes to the cloud. Returns fields that could not be applied (the cloud
        copy stays in the trash, where it cannot be edited)."""
        if ch.get("trashed") is False:
            self.remote.restore_doc(ro.id)
        body = {}
        for k, api in (("name", "name"), ("folder", "folder_id"), ("starred", "starred"), ("tags", "tags")):
            if k in ch:
                body[api] = ch[k]
        skipped: list[str] = []
        if body:
            if trashed and ro.trashed:
                skipped = [k for k in ("name", "folder", "starred", "tags") if k in ch]
            else:
                try:
                    self.remote.patch_doc(ro.id, body)
                except RemoteError as e:
                    if e.code != "folder_not_found" or "folder_id" not in body:
                        raise
                    body.pop("folder_id")
                    skipped.append("folder")
                    if body:
                        self.remote.patch_doc(ro.id, body)
        if ch.get("trashed") is True:
            self.remote.trash_doc(ro.id)
        return skipped

    def _apply_doc_local(self, local_id: str, ch: dict) -> None:
        with _local() as s:
            doc = s.get(LibraryDocument, local_id)
            if doc is None:
                return
            if ch.get("trashed") is False:
                lib._restore_doc(s, doc)
            if "name" in ch:
                doc.name = lib.clean_name(ch["name"])
            if "folder" in ch:
                fid = self.r2l.get(ch["folder"]) if ch["folder"] else None
                f = s.get(LibraryFolder, fid) if fid else None
                doc.folder_id = f.id if f is not None and f.trashed_at is None else None
            if "starred" in ch:
                doc.starred = bool(ch["starred"])
            if "tags" in ch:
                doc.tags = lib.clean_tags(list(ch["tags"] or []))
            if ch.keys() - {"starred"}:
                doc.updated = utcnow()
            if ch.get("trashed") is True:
                lib._trash_doc(doc, utcnow())

    def _local_versions(self, local_id: str, after: int, current: int) -> list[tuple[int, str]]:
        with _local() as s:
            rows = s.execute(
                select(LibraryVersion.version, LibraryVersion.sha256)
                .where(LibraryVersion.doc_id == local_id)
                .order_by(LibraryVersion.version)
            ).all()
        vs = [(int(v), sha) for v, sha in rows]
        newer = [x for x in vs if x[0] > after] if after > 0 else []
        return newer or [x for x in vs if x[0] == current]

    def _push_versions(self, link: LibrarySyncLink, lo: _Doc, ro: _Doc) -> dict:
        values: dict = {}
        for v, sha in self._local_versions(lo.id, link.local_version, lo.current_version):
            with _local() as s:
                doc = s.get(LibraryDocument, lo.id)
                path = lib.service.document_path(doc, v)
            size = path.stat().st_size
            if not self._fits(size):
                self._not_synced(lo, "quota_exceeded")
                break
            try:
                rdoc = self.remote.push_version(ro.id, path, lo.name, lo.mime)
            except RemoteError as e:
                if e.status == 413:
                    self._not_synced(lo, e.code)
                    break
                raise
            self.r_used += size
            self.res.versions_pushed += 1
            values = {
                "sha256": sha,
                "local_version": v,
                "remote_version": int(rdoc.get("current_version") or ro.current_version + 1),
            }
            # Keep progress even if a later version fails.
            self._save_link("doc", lo.id, ro.id, **values)
        return values

    def _pull_versions(self, link: LibrarySyncLink, lo: _Doc, ro: _Doc) -> dict:
        after = link.remote_version
        versions = (
            list(range(after + 1, ro.current_version + 1)) if 0 < after < ro.current_version else [ro.current_version]
        )
        values: dict = {}
        for v in versions:
            tmp = _tmp_dir() / f"{uuid.uuid4().hex}.part"
            try:
                self.remote.download(ro.id, v, tmp)
                with _local() as s:
                    lib.service.add_version(s, OWNER, lo.id, tmp, "save", NOTE_PULL, name=ro.name, enforce_quota=False)
                    doc = s.get(LibraryDocument, lo.id)
                    values = {"sha256": doc.sha256, "local_version": int(doc.current_version), "remote_version": v}
            finally:
                tmp.unlink(missing_ok=True)
            self.res.versions_pulled += 1
            self._save_link("doc", lo.id, ro.id, **values)
        return values

    def _conflict(self, link: LibrarySyncLink, lo: _Doc, ro: _Doc) -> None:
        """Both sides changed: keep both. The cloud copy keeps the name and replaces the link; the
        local copy is renamed and uploaded as a new document."""
        with _local() as s:
            doc = s.get(LibraryDocument, lo.id)
            if doc is not None:
                doc.name = conflict_name(lo.name)
                doc.updated = utcnow()
        self._drop_link("doc", lo.id)
        self.own.add(lo.id)
        self.res.conflicts += 1
        if not ro.trashed and ro.available:
            self._download_new(ro)

    def _link_twin(self, lo: _Doc, ro: _Doc) -> None:
        """Identical bytes already in the cloud: link them, the cloud's metadata wins."""
        rv = self._dvals_remote(ro)
        _, to_local, _ = merge3(self._dvals_local(lo), rv, self._dvals_local(lo))
        to_local.pop("trashed", None)
        if to_local:
            self._apply_doc_local(lo.id, to_local)
        self._save_link(
            "doc",
            lo.id,
            ro.id,
            base=rv,
            sha256=ro.sha256,
            local_version=lo.current_version,
            remote_version=ro.current_version,
        )

    def _download_new(self, ro: _Doc) -> None:
        tmp = _tmp_dir() / f"{uuid.uuid4().hex}.part"
        try:
            self.remote.download(ro.id, ro.current_version, tmp)
            with _local() as s:
                fid = self.r2l.get(ro.folder_id) if ro.folder_id else None
                f = s.get(LibraryFolder, fid) if fid else None
                folder = f.id if f is not None and f.trashed_at is None else None
                doc = lib.service.import_bytes(
                    s,
                    OWNER,
                    tmp,
                    ro.name,
                    ro.mime,
                    folder,
                    "upload",
                    note=NOTE_PULL,
                    tags=ro.tags,
                    enforce_quota=False,
                )
                doc.starred = ro.starred
                local_id, sha, cur = doc.id, doc.sha256, int(doc.current_version)
        finally:
            tmp.unlink(missing_ok=True)
        self.own.add(local_id)
        self._save_link(
            "doc",
            local_id,
            ro.id,
            base=self._dvals_remote(ro),
            sha256=sha,
            local_version=cur,
            remote_version=ro.current_version,
        )
        self.res.downloaded += 1

    def _upload_new(self, lo: _Doc) -> None:
        with _local() as s:
            doc = s.get(LibraryDocument, lo.id)
            if doc is None or doc.trashed_at is not None:
                return
            path = lib.service.document_path(doc)
        size = path.stat().st_size
        if not self._fits(size):
            self._not_synced(lo, "quota_exceeded")
            return
        folder = self.l2r.get(lo.folder_id) if lo.folder_id else None
        try:
            rdoc = self.remote.upload(path, lo.name, lo.mime, folder)
        except RemoteError as e:
            if e.status == 413:
                self._not_synced(lo, e.code)
                return
            raise
        self.r_used += size
        rid = str(rdoc["id"])
        if lo.starred or lo.tags:
            rdoc = self.remote.patch_doc(rid, {"starred": lo.starred, "tags": lo.tags})
        base = {
            "name": str(rdoc.get("name") or lo.name),
            "folder": rdoc.get("folder_id"),
            "starred": bool(rdoc.get("starred")),
            "tags": list(rdoc.get("tags") or []),
            "trashed": False,
        }
        self._save_link(
            "doc",
            lo.id,
            rid,
            base=base,
            sha256=str(rdoc.get("sha256") or lo.sha256),
            local_version=lo.current_version,
            remote_version=int(rdoc.get("current_version") or 1),
        )
        self.res.uploaded += 1


def sync_account(account_id: str, email: str, token: str, *, base_url: str | None = None) -> SyncResult:
    """One full two-way sync of the local library with ``account_id``'s cloud library."""
    base = (base_url or settings.entitlement_url).strip().rstrip("/")
    if not base:
        raise SyncOffline("no AM PDF Editor service is configured")
    with RemoteLibrary(base, token) as remote:
        manifest = remote.manifest()
        return _Run(account_id, email, remote, manifest).execute()


# ---- consent --------------------------------------------------------------------------------------


def decide(account_id: str, ids: list[str], upload: bool) -> int:
    """Record the answer to "Upload these N local documents to <email>?" for ``ids``."""
    n = 0
    with _local() as s:
        for lid in ids:
            row = s.scalar(
                select(LibrarySyncLink).where(
                    LibrarySyncLink.account_id == account_id,
                    LibrarySyncLink.kind == "doc",
                    LibrarySyncLink.local_id == lid,
                )
            )
            if row is not None and row.state == "linked":
                continue
            if row is None:
                row = LibrarySyncLink(id=str(uuid.uuid4()), account_id=account_id, kind="doc", local_id=lid)
                s.add(row)
            row.remote_id = None
            row.state = "approved" if upload else "excluded"
            row.updated_at = utcnow()
            n += 1
    return n


# ---- background worker ----------------------------------------------------------------------------


def _token_expired(token: str, leeway: float = 30.0) -> bool:
    try:
        exp = jwt.decode(token, options={"verify_signature": False}).get("exp")
    except jwt.PyJWTError:
        return True
    return not isinstance(exp, int | float) or exp < time.time() + leeway


class SyncWorker:
    """Runs sync for the signed-in account: on request, after local changes, periodically, with
    backoff while offline. ``run_cycle`` does one attempt synchronously (the thread and tests)."""

    def __init__(
        self,
        runner: Callable[[str, str, str], SyncResult] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runner = runner
        self._clock = clock
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.account_id: str | None = None
        self.email = ""
        self.token: str | None = None
        self.failures = 0
        self.due: float | None = None
        self.debounce_due: float | None = None
        self.status: dict = {"state": "signed_out"}
        self.pending_ids: list[str] = []
        self.autostart = True

    # -- inputs
    def set_session(self, account_id: str, email: str, token: str | None) -> None:
        with self._lock:
            if account_id != self.account_id:
                self.account_id, self.failures, self.pending_ids = account_id, 0, []
                self.status = {"state": "idle"}
                self.due = self.debounce_due = None
            self.email = email or self.email
            if token:
                self.token = token

    def request(self, delay: float = 0.0) -> None:
        with self._lock:
            if self.account_id is None:
                return
            due = self._clock() + delay
            if self.due is None or due < self.due:
                self.due = due
        self._kick()

    def local_changed(self) -> None:
        with self._lock:
            if self.account_id is None:
                return
            self.debounce_due = self._clock() + DEBOUNCE
        self._kick()

    def sign_out(self, account_id: str | None = None) -> None:
        with self._lock:
            if account_id is not None and account_id != self.account_id:
                return
            self.account_id, self.token, self.email = None, None, ""
            self.due = self.debounce_due = None
            self.failures, self.pending_ids = 0, []
            self.status = {"state": "signed_out"}

    # -- status
    def snapshot(self, account_id: str | None) -> dict:
        with self._lock:
            if account_id is None or account_id != self.account_id:
                return {"state": "signed_out"}
            out = dict(self.status)
            now = self._clock()
            nxt = min(x for x in (self.due, self.debounce_due, 1e18) if x is not None)
            out["next_run_in"] = max(0, round(nxt - now)) if nxt < 1e17 else None
            return out

    # -- running
    def _schedule(self, delay: float) -> None:
        """Next automatic run in ``delay`` seconds, unless one was requested sooner (during the run)."""
        due = self._clock() + delay
        if self.due is None or due < self.due:
            self.due = due

    def next_due(self) -> float | None:
        with self._lock:
            vals = [x for x in (self.due, self.debounce_due) if x is not None]
            return min(vals) if vals else None

    def run_cycle(self) -> dict:
        with self._lock:
            acct, email, token = self.account_id, self.email, self.token
            if acct is None:
                return {"state": "signed_out"}
            self.due = self.debounce_due = None
            if not token or _token_expired(token):
                # Wait for the app to hand over a fresh session (it calls /run every few minutes).
                self.status = {**self.status, "state": "waiting"}
                self.due = self._clock() + SYNC_INTERVAL
                return dict(self.status)
            self.status = {**self.status, "state": "syncing"}
        runner = self._runner or (lambda a, e, t: sync_account(a, e, t))
        try:
            result = runner(acct, email, token)
        except SyncOffline as e:
            with self._lock:
                if acct != self.account_id:
                    return {"state": "signed_out"}
                self.failures += 1
                delay = BACKOFF[min(self.failures, len(BACKOFF)) - 1]
                self._schedule(delay)
                self.status = {**self.status, "state": "offline", "message": str(e)[:200]}
                log.info("Library sync offline (retry in %.0f s): %s", delay, e)
                return dict(self.status)
        except SyncAuthError as e:
            with self._lock:
                if acct == self.account_id:
                    self.token = None
                    self.status = {**self.status, "state": "waiting", "message": "session expired"}
                    self._schedule(SYNC_INTERVAL)
                log.info("Library sync: the session was rejected (%s); waiting for a new one", e)
                return dict(self.status)
        except Exception as e:  # noqa: BLE001 - a bug must not kill the worker
            log.exception("Library sync failed")
            with self._lock:
                self.failures += 1
                self._schedule(BACKOFF[min(self.failures, len(BACKOFF)) - 1])
                self.status = {**self.status, "state": "error", "message": str(e)[:200]}
                return dict(self.status)
        with self._lock:
            if acct != self.account_id:
                return {"state": "signed_out"}
            self.failures = 0
            self.pending_ids = list(result.pending)
            r = result.as_dict()
            self.status = {
                "state": "synced",
                "last_sync": iso(utcnow()),
                "message": None,
                **r,
            }
            self._schedule(SYNC_INTERVAL)
            return dict(self.status)

    def _kick(self) -> None:
        if not self.autostart:
            return
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="library-sync", daemon=True)
                self._thread.start()
        self._wake.set()

    def _loop(self) -> None:
        while True:
            due = self.next_due()
            timeout = None if due is None else max(0.0, due - self._clock())
            self._wake.wait(timeout)
            self._wake.clear()
            due = self.next_due()
            if due is not None and due <= self._clock():
                self.run_cycle()


worker = SyncWorker()


# ---- local change hook (desktop engine) ------------------------------------------------------------

_WATCHED = ("name", "folder_id", "starred", "tags", "trashed_at", "current_version", "sha256", "parent_id")


@event.listens_for(Session, "after_flush")
def _note_changes(session: Session, _ctx) -> None:
    if not settings.desktop_plans or session.info.get(_INTERNAL) or session.info.get(_CHANGED):
        return
    for obj in (*session.new, *session.deleted):
        if isinstance(obj, LibraryDocument | LibraryFolder | LibraryVersion):
            session.info[_CHANGED] = True
            return
    for obj in session.dirty:
        if isinstance(obj, LibraryDocument | LibraryFolder):
            attrs = inspect(obj).attrs
            if any(k in attrs.keys() and attrs[k].history.has_changes() for k in _WATCHED):
                session.info[_CHANGED] = True
                return


@event.listens_for(Session, "after_commit")
def _changes_committed(session: Session) -> None:
    if session.info.pop(_CHANGED, False):
        worker.local_changed()


@event.listens_for(Session, "after_rollback")
def _changes_dropped(session: Session) -> None:
    session.info.pop(_CHANGED, None)


# ---- API (desktop engine) ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/library/sync", tags=["library"])


@dataclass
class _Caller:
    account_id: str
    email: str
    token: str | None  # None when it could not be verified (offline)


def _caller(request: Request) -> _Caller | None:
    if not settings.desktop_plans:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Not available on this server."})
    principal = get_principal(request)
    if principal.via != "desktop" or not principal.account:
        return None
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    return _Caller(principal.account["id"], principal.account.get("email") or "", token if principal.claims else None)


class RunIn(BaseModel):
    reason: str = "manual"


@router.post("/run")
def run_sync(request: Request, body: RunIn | None = None):
    """Hand the engine the current session and sync now (sign-in, start-up, focus, "Sync now")."""
    who = _caller(request)
    if who is None:
        return {"enabled": True, "state": "signed_out"}
    worker.set_session(who.account_id, who.email, who.token)
    worker.request(0)
    return {"enabled": True, **worker.snapshot(who.account_id), "account": {"id": who.account_id, "email": who.email}}


@router.get("/status")
def sync_status(request: Request):
    who = _caller(request)
    if who is None:
        return {"enabled": True, "state": "signed_out"}
    if worker.account_id is None and who.token:
        # The engine restarted: pick the session up again.
        worker.set_session(who.account_id, who.email, who.token)
        worker.request(0)
    return {"enabled": True, **worker.snapshot(who.account_id), "account": {"id": who.account_id, "email": who.email}}


class ConfirmIn(BaseModel):
    upload: bool


@router.post("/confirm")
def confirm_upload(body: ConfirmIn, request: Request):
    """Answer "Upload these N local documents to <email>?"."""
    who = _caller(request)
    if who is None or who.account_id != worker.account_id:
        raise HTTPException(
            status_code=409, detail={"code": "not_signed_in", "message": "Sign in to sync your library."}
        )
    n = decide(who.account_id, list(worker.pending_ids), body.upload)
    with worker._lock:
        worker.pending_ids = []
        worker.status = {**worker.status, "needs_confirmation": None}
    worker.set_session(who.account_id, who.email, who.token)
    worker.request(0)
    return {"decided": n, "upload": body.upload, **worker.snapshot(who.account_id)}


def sign_out(account_id: str | None) -> None:
    """Called when the desktop user signs out: stop syncing (local files stay)."""
    worker.sign_out(account_id)
