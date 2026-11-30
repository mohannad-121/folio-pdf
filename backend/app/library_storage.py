"""Where Document Library files are kept: the local disk, or Supabase Storage.

The library service (``app.tools.library``) always works on files on the local disk under
``<data_dir>/library/<owner-hash>/<doc-id>/v<n>.<ext>``. With the ``supabase`` backend that folder
is only a cache: every version is also uploaded to a PRIVATE Supabase Storage bucket at the same
relative path (``<owner-hash>/<doc-id>/v<n>.<ext>``), a cache miss downloads it again, and deleting
a document deletes its objects. This keeps hosted libraries alive on hosts without a persistent
disk (Render's free plan wipes the disk on every restart and deploy).

Selection (``FOLIO_LIBRARY_STORAGE``):

* ``local``: disk only (desktop app, self-hosted, tests).
* ``supabase``: Supabase Storage; needs ``FOLIO_SUPABASE_URL`` and ``FOLIO_SUPABASE_SECRET_KEY``.
* empty / ``auto`` (default): ``supabase`` when both of those are set, else ``local``.

The bucket (``FOLIO_LIBRARY_BUCKET``, default ``am-library``) is created private on first use when
it does not exist. Only the server talks to Storage, with the secret key; browsers never get an
object URL, every download goes through the API and its owner checks. Object names are built
from a sha256 prefix of the owner id, the server-generated document uuid and the version number,
so nothing a user typed ever becomes part of a path.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx

from .config import settings

log = logging.getLogger("folio.library.storage")

# Tests inject an ``httpx.MockTransport`` here.
_transport: httpx.BaseTransport | None = None

TIMEOUT = httpx.Timeout(120.0, connect=15.0)
LIST_PAGE = 1000

# <owner hash>/<doc uuid>/<file>, the only shapes we ever send.
_OWNER = r"[0-9a-f]{32}"
_DOC = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_KEY = re.compile(rf"^{_OWNER}/{_DOC}/v[0-9]{{1,9}}\.[a-z0-9]{{1,10}}$")
_PREFIX = re.compile(rf"^{_OWNER}(/{_DOC})?$")


class StorageError(Exception):
    """Storage could not be reached or refused the request."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ObjectNotFound(StorageError):
    """The object does not exist."""


class ObjectTooLarge(StorageError):
    """Storage refused the object because of its size (Supabase's per-file upload limit)."""


def check_key(key: str) -> str:
    if not _KEY.match(key):
        raise ValueError(f"bad storage key {key!r}")
    return key


def check_prefix(prefix: str) -> str:
    if not _PREFIX.match(prefix):
        raise ValueError(f"bad storage prefix {prefix!r}")
    return prefix


class SupabaseStorage:
    """Minimal Supabase Storage REST client (server side, secret key)."""

    name = "supabase"

    def __init__(self, base_url: str, key: str, bucket: str) -> None:
        self.base = f"{base_url.rstrip('/')}/storage/v1"
        self.key = key
        self.bucket = bucket
        self._bucket_ready = False
        self._lock = threading.Lock()

    # -- http
    def _headers(self) -> dict[str, str]:
        # New-style secret keys (sb_secret_...) go in the apikey header only; legacy service_role
        # JWTs must also be sent as the bearer token.
        h = {"apikey": self.key}
        if self.key.startswith("eyJ"):
            h["Authorization"] = f"Bearer {self.key}"
        return h

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=self.base, headers=self._headers(), timeout=TIMEOUT, transport=_transport)

    @staticmethod
    def _fail(resp: httpx.Response, what: str) -> StorageError:
        text = resp.text[:300]
        status = resp.status_code
        # Storage answers 400 with {"statusCode": "404"} for a missing object or bucket.
        inner = ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                inner = str(body.get("statusCode") or body.get("error") or "")
        except ValueError:
            pass
        if status == 404 or inner == "404" or "not found" in text.lower():
            return ObjectNotFound(f"{what}: not found", 404)
        if status == 413 or inner == "413" or "maximum allowed size" in text.lower():
            return ObjectTooLarge(f"{what}: too large", 413)
        return StorageError(f"{what} -> {status}: {text}", status)

    def _bucket_path(self, key: str) -> str:
        return f"/object/{quote(self.bucket, safe='')}/{quote(key, safe='/')}"

    # -- bucket
    def ensure_bucket(self) -> None:
        if self._bucket_ready:
            return
        with self._lock:
            if self._bucket_ready:
                return
            try:
                with self._client() as c:
                    r = c.get(f"/bucket/{quote(self.bucket, safe='')}")
                    if r.status_code == 200:
                        info = r.json() if r.content else {}
                        if isinstance(info, dict) and info.get("public"):
                            # Never serve library files publicly.
                            u = c.put(
                                f"/bucket/{quote(self.bucket, safe='')}", json={"id": self.bucket, "public": False}
                            )
                            if u.status_code >= 400:
                                raise self._fail(u, "make bucket private")
                    elif r.status_code in (401, 403):
                        raise self._fail(r, "read bucket")
                    else:
                        cr = c.post("/bucket", json={"id": self.bucket, "name": self.bucket, "public": False})
                        if cr.status_code >= 400 and cr.status_code != 409 and "already exists" not in cr.text.lower():
                            raise self._fail(cr, "create bucket")
                        log.info("Created the private Supabase Storage bucket %r for the library", self.bucket)
            except httpx.HTTPError as e:
                raise StorageError(f"Supabase Storage unreachable: {e}") from e
            self._bucket_ready = True

    # -- objects
    def upload(self, key: str, path: Path, content_type: str = "application/octet-stream") -> None:
        check_key(key)
        self.ensure_bucket()
        try:
            with self._client() as c, path.open("rb") as f:
                r = c.post(
                    self._bucket_path(key),
                    content=f,
                    headers={
                        "Content-Type": content_type or "application/octet-stream",
                        "x-upsert": "true",
                        "Cache-Control": "no-store",
                        "Content-Length": str(path.stat().st_size),
                    },
                )
        except httpx.HTTPError as e:
            raise StorageError(f"Supabase Storage unreachable: {e}") from e
        if r.status_code >= 400:
            raise self._fail(r, f"upload {key}")

    def download(self, key: str, dest: Path) -> None:
        check_key(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{uuid.uuid4().hex}.part")
        try:
            with self._client() as c, c.stream("GET", self._bucket_path(key)) as r:
                if r.status_code >= 400:
                    r.read()
                    raise self._fail(r, f"download {key}")
                with tmp.open("wb") as out:
                    for chunk in r.iter_bytes(1024 * 1024):
                        out.write(chunk)
            os.replace(tmp, dest)
        except httpx.HTTPError as e:
            raise StorageError(f"Supabase Storage unreachable: {e}") from e
        finally:
            tmp.unlink(missing_ok=True)

    def list(self, prefix: str) -> list[dict]:
        """Entries directly below ``prefix`` (files and sub-folders), all pages."""
        check_prefix(prefix)
        out: list[dict] = []
        offset = 0
        try:
            with self._client() as c:
                while True:
                    r = c.post(
                        f"/object/list/{quote(self.bucket, safe='')}",
                        json={
                            "prefix": prefix,
                            "limit": LIST_PAGE,
                            "offset": offset,
                            "sortBy": {"column": "name", "order": "asc"},
                        },
                    )
                    if r.status_code >= 400:
                        err = self._fail(r, f"list {prefix}")
                        if isinstance(err, ObjectNotFound):
                            return out
                        raise err
                    items = r.json() if r.content else []
                    if not isinstance(items, list):
                        break
                    out.extend(i for i in items if isinstance(i, dict) and isinstance(i.get("name"), str))
                    if len(items) < LIST_PAGE:
                        break
                    offset += LIST_PAGE
        except httpx.HTTPError as e:
            raise StorageError(f"Supabase Storage unreachable: {e}") from e
        return out

    def delete(self, keys: list[str]) -> None:
        keys = [check_key(k) for k in keys]
        if not keys:
            return
        try:
            with self._client() as c:
                for i in range(0, len(keys), 500):
                    r = c.request(
                        "DELETE", f"/object/{quote(self.bucket, safe='')}", json={"prefixes": keys[i : i + 500]}
                    )
                    if r.status_code >= 400 and r.status_code != 404:
                        raise self._fail(r, "delete objects")
        except httpx.HTTPError as e:
            raise StorageError(f"Supabase Storage unreachable: {e}") from e

    def delete_prefix(self, prefix: str) -> None:
        """Delete every object directly below ``<owner>/<doc>``."""
        check_prefix(prefix)
        names = [f"{prefix}/{i['name']}" for i in self.list(prefix) if i.get("id") is not None or "." in i["name"]]
        self.delete([n for n in names if _KEY.match(n)])


# ---- selection --------------------------------------------------------------------------------

_cached: tuple[tuple[str, str, str], SupabaseStorage] | None = None
_warned = False


def backend_name(mode: str) -> str:
    """``local`` or ``supabase`` for the configured ``FOLIO_LIBRARY_STORAGE`` value."""
    global _warned
    mode = (mode or "auto").strip().lower()
    has_creds = bool(settings.supabase_url.strip() and settings.supabase_secret_key.strip())
    if mode == "local":
        return "local"
    if mode == "supabase":
        if not has_creds:
            if not _warned:
                _warned = True
                log.error(
                    "FOLIO_LIBRARY_STORAGE=supabase needs FOLIO_SUPABASE_URL and FOLIO_SUPABASE_SECRET_KEY; "
                    "library files stay on the local disk."
                )
            return "local"
        return "supabase"
    return "supabase" if has_creds and not settings.desktop_plans else "local"


def remote_backend(mode: str, bucket: str) -> SupabaseStorage | None:
    """The Storage client for the configured mode, or None for local-only storage."""
    global _cached
    if backend_name(mode) != "supabase":
        return None
    sig = (settings.supabase_base, settings.supabase_secret_key.strip(), bucket)
    if _cached is None or _cached[0] != sig:
        _cached = (sig, SupabaseStorage(sig[0], sig[1], sig[2]))
    return _cached[1]


def reset() -> None:
    """Tests: forget the cached client (and its bucket check)."""
    global _cached, _warned
    _cached = None
    _warned = False
