"""Cloud storage connectors: Google Drive, Dropbox, OneDrive/SharePoint and Box.

Connect an account with OAuth 2.0 (authorization code + PKCE), browse and search it, import files
into AM PDF Editor (Google Docs/Sheets/Slides arrive as PDF) and save AM PDF Editor results back.

Security model:

* Connections belong to an owner (the signed-in user, or ``local`` on a single-user server without
  accounts); every request resolves the connection by ``(owner, provider)`` so one user can never use
  another user's tokens.
* OAuth tokens are encrypted at rest with Fernet (key derived from ``FOLIO_CONNECTOR_KEY``, else a
  0600 key file in the data directory) and never leave the server.
* The ``state`` parameter is random, HMAC-signed over (nonce, expiry, provider, owner), stored hashed
  in the database, single-use and valid for 10 minutes. The browser that started the flow also gets
  a short-lived HttpOnly cookie that the callback checks, so a victim cannot be tricked into
  finishing an attacker's authorization (``FOLIO_CONNECTOR_BIND_BROWSER``).
* The desktop app cannot keep the consent screen inside its window (it opens the system browser), so
  it uses the *external* flow: ``/authorize?mode=external`` returns a ``flow_id``, the callback skips
  the browser cookie and shows a "you can return to AM PDF Editor" page, and the app polls
  ``/{provider}/flow/{flow_id}``. That flow is only offered to loopback requests on a server without
  accounts (``FOLIO_CONNECTOR_EXTERNAL_FLOW``), where the person starting it owns the machine.
* Provider HTTP goes only to the provider's own https hosts (see ``app.connectors.base.Http``) with
  timeouts and size caps. The public callback is rate limited per IP.

Provider apps are configured with ``FOLIO_GOOGLE_CLIENT_ID``/``_SECRET``, ``FOLIO_DROPBOX_APP_KEY``/
``_SECRET``, ``FOLIO_MS_CLIENT_ID``/``_SECRET``/``FOLIO_MS_TENANT`` and ``FOLIO_BOX_CLIENT_ID``/``_SECRET``.
Register ``<public api url>/api/connectors/<provider>/callback`` as the redirect URI.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import plans
from ..auth import Principal, client_ip, get_principal
from ..config import settings
from ..connectors import PROVIDERS, Provider
from ..connectors.base import (
    AuthExpired,
    ProviderError,
    ReconnectRequired,
    TokenSet,
    apply_filter,
    clean_filename,
    connector_settings,
    split_name,
)
from ..db import get_db, iso, session_scope, utcnow
from ..models.connectors import CloudAuthState, CloudConnection
from ..pdfutil import file_out
from ..storage import store

log = logging.getLogger("folio.connectors")

router = APIRouter(prefix="/api/connectors", tags=["connectors"])

TOOL_TIERS: dict[str, str] = {"cloud-import": "free", "cloud-export": "free"}
TOOL_LABELS: dict[str, str] = {
    "cloud-import": "Importing from cloud storage",
    "cloud-export": "Saving to cloud storage",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/connectors/{provider}/import"): "cloud-import",
    ("POST", "/api/connectors/{provider}/export"): "cloud-export",
}
# Moving a file in or out is like an upload / download, not a processing task.
NON_TASK_TOOLS: set[str] = {"cloud-import", "cloud-export"}
FEATURES: dict[str, list[str]] = {
    "free": ["Cloud storage: open from and save to Google Drive, Dropbox, OneDrive/SharePoint and Box"],
}

STATE_TTL = timedelta(minutes=10)
REFRESH_SKEW = 60  # refresh tokens that expire within this many seconds
MAX_IMPORT_ITEMS = 50
COOKIE_PREFIX = "folio_cx_"
EXTERNAL_PREFIX = "external:"  # CloudAuthState.return_to marker for the external (desktop) flow
_FLOW_ID = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_RETURN_PATH = re.compile(r"^/[A-Za-z0-9/_\-.]{0,200}$")


# ---- at-rest encryption + state signing -----------------------------------------------------------


class _Vault:
    """Fernet key (tokens) and HMAC key (state) derived from ``FOLIO_CONNECTOR_KEY`` or a key file."""

    def __init__(self) -> None:
        self._cache: tuple[str, Any, str, bytes] | None = None
        self._lock = threading.Lock()

    def key_path(self) -> Path:
        return Path(settings.data_dir) / ".connector.key"

    def _secret(self) -> bytes:
        if connector_settings.connector_key:
            return connector_settings.connector_key.encode("utf-8")
        path = self.key_path()
        with self._lock:
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                return path.read_bytes().strip()
            with os.fdopen(fd, "wb") as f:
                f.write(base64.urlsafe_b64encode(os.urandom(32)))
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        return path.read_bytes().strip()

    def _keys(self) -> tuple[Any, str, bytes]:
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        secret = self._secret()
        tag = hashlib.sha256(secret).hexdigest()
        if self._cache and self._cache[0] == tag:
            return self._cache[1], self._cache[2], self._cache[3]
        raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"folio-connectors", info=b"fernet-v1").derive(secret)
        mac = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"folio-connectors", info=b"state-hmac-v1").derive(secret)
        f = Fernet(base64.urlsafe_b64encode(raw))
        key_id = hashlib.sha256(raw).hexdigest()[:16]
        self._cache = (tag, f, key_id, mac)
        return f, key_id, mac

    def key_id(self) -> str:
        return self._keys()[1]

    def encrypt(self, data: bytes) -> tuple[bytes, str]:
        f, key_id, _ = self._keys()
        return f.encrypt(data), key_id

    def decrypt(self, token: bytes, key_id: str) -> bytes:
        from cryptography.fernet import InvalidToken

        f, current, _ = self._keys()
        if key_id != current:
            raise ReconnectRequired(
                "The stored connection was encrypted with a different FOLIO_CONNECTOR_KEY or key file. Connect again."
            )
        try:
            return f.decrypt(token)
        except InvalidToken as e:
            raise ReconnectRequired("The stored connection could not be decrypted. Connect again.") from e

    def sign(self, message: str) -> str:
        _, _, mac = self._keys()
        return hmac.new(mac, message.encode("utf-8"), hashlib.sha256).hexdigest()


vault = _Vault()


# ---- owners, providers, helpers --------------------------------------------------------------------


def owner_of(principal: Principal) -> str:
    """The connection owner: the user, or one local owner on a server without accounts."""
    if principal.user is not None:
        return principal.user.id
    return "local" if not settings.accounts_enabled else principal.subject


def get_owner(principal: Principal = Depends(get_principal)) -> str:
    if principal.user is None and settings.accounts_enabled:
        raise HTTPException(
            status_code=401, detail={"code": "login_required", "message": "Please sign in to continue."}
        )
    return owner_of(principal)


def _provider(provider: str, require_configured: bool = True) -> Provider:
    prov = PROVIDERS.get(provider)
    if prov is None:
        raise HTTPException(status_code=404, detail="Unknown storage provider")
    if require_configured and not prov.configured:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "not_configured",
                "message": f"{prov.name} is not configured on this server. Set {' and '.join(prov.env_vars[:2])}.",
            },
        )
    return prov


def _api_base(request: Request) -> str:
    if connector_settings.public_api_url.strip():
        return connector_settings.public_api_url.strip().rstrip("/")
    return str(request.base_url).rstrip("/")


def redirect_uri(request: Request, provider: str) -> str:
    return f"{_api_base(request)}/api/connectors/{provider}/callback"


def _origin(url: str) -> str | None:
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    if p.scheme not in ("http", "https", "app", "tauri") or not p.netloc or "@" in p.netloc:
        return None
    return f"{p.scheme}://{p.netloc}".lower()


def _allowed_origins(request: Request) -> set[str]:
    out = {_origin(settings.public_url), _origin(str(request.base_url)), _origin(_api_base(request))}
    out.update(_origin(o) for o in settings.cors_origins)
    return {o for o in out if o}


def _return_url(request: Request, return_to: str | None, return_path: str | None) -> str:
    origin = _origin(return_to) if return_to else _origin(settings.public_url)
    if not origin or origin not in _allowed_origins(request):
        raise HTTPException(status_code=400, detail="return_to must be this site's origin")
    path = return_path or "/connectors"
    if not _RETURN_PATH.fullmatch(path) or path.startswith("//") or ".." in path:
        raise HTTPException(status_code=400, detail="Invalid return_path")
    return origin + path


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = _b64(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _cookie_value(state: str) -> str:
    return vault.sign(f"browser|{state}")[:48]


def _now_ts() -> float:
    return datetime.now(UTC).timestamp()


def _max_bytes(principal: Principal) -> int:
    cap = settings.max_upload_bytes
    if settings.billing_enabled:
        cap = min(cap, plans.limits_for(principal.tier)["max_file_mb"] * 1024 * 1024)
    return cap


def _http_error(e: ProviderError, prov: Provider | None = None) -> HTTPException:
    status = e.status if 400 <= e.status < 600 and e.status != 401 else 502
    detail: dict[str, Any] = {"code": e.code, "message": str(e)}
    if prov is not None:
        detail["provider"] = prov.id
    return HTTPException(status_code=status, detail=detail)


class _RateLimiter:
    def __init__(self, limit: int, window: float) -> None:
        self.limit, self.window = limit, window
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> None:
        if not self.allow(key):
            raise HTTPException(
                status_code=429,
                detail={"code": "rate_limited", "message": "Too many requests. Try again in a minute."},
            )

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            if len(self._hits) > 10_000:  # forget idle keys
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] > self.window][:5000]:
                    self._hits.pop(k, None)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


callback_limiter = _RateLimiter(30, 60.0)
authorize_limiter = _RateLimiter(20, 60.0)
_refresh_locks: dict[str, threading.Lock] = {}
_refresh_locks_guard = threading.Lock()


def _lock_for(conn_id: str) -> threading.Lock:
    with _refresh_locks_guard:
        return _refresh_locks.setdefault(conn_id, threading.Lock())


# ---- external (system browser) flows -----------------------------------------------------------------


class _Flows:
    """Results of external flows, polled by the app that started them (in memory, short-lived)."""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _sweep(self, now: float) -> None:
        for k in [k for k, v in self._items.items() if v["expires"] < now]:
            self._items.pop(k, None)

    def start(self, owner: str, provider: str) -> str:
        flow_id = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._sweep(now)
            if len(self._items) > 5_000:
                raise HTTPException(status_code=429, detail="Too many pending connections")
            self._items[flow_id] = {
                "owner": owner,
                "provider": provider,
                "status": "pending",
                "error": None,
                "expires": now + STATE_TTL.total_seconds() + 300,
            }
        return flow_id

    def finish(self, flow_id: str, status: str, error: str | None = None) -> None:
        with self._lock:
            item = self._items.get(flow_id)
            if item is not None:
                item["status"], item["error"] = status, error

    def get(self, flow_id: str, owner: str, provider: str) -> dict[str, Any] | None:
        with self._lock:
            self._sweep(time.monotonic())
            item = self._items.get(flow_id)
        if item is None or not hmac.compare_digest(item["owner"], owner) or item["provider"] != provider:
            return None
        return {"status": item["status"], "error": item["error"]}

    def reset(self) -> None:
        with self._lock:
            self._items.clear()


flows = _Flows()
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host")


def external_flow_allowed(request: Request) -> bool:
    """The external flow skips the browser-binding cookie, so a consent link could be forwarded to
    someone else. Only offer it where the initiator owns the machine: a loopback request (not through
    a proxy) on a server without accounts, e.g. the desktop app."""
    mode = connector_settings.connector_external_flow
    if mode == "never":
        return False
    if mode == "always" or not connector_settings.connector_bind_browser:
        return True
    host = (request.client.host if request.client else "") or ""
    if host.startswith("::ffff:"):
        host = host[7:]
    proxied = any(request.headers.get(h) for h in _PROXY_HEADERS)
    return not settings.accounts_enabled and host in _LOOPBACK and not proxied


# ---- token storage -----------------------------------------------------------------------------------


def _connection(db: Session, owner: str, provider: str) -> CloudConnection | None:
    return db.scalar(
        select(CloudConnection).where(CloudConnection.owner == owner, CloudConnection.provider == provider)
    )


def _require_connection(db: Session, owner: str, prov: Provider) -> CloudConnection:
    row = _connection(db, owner, prov.id)
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_connected", "message": f"{prov.name} is not connected.", "provider": prov.id},
        )
    return row


def _persist(conn_id: str, tokens: TokenSet | None = None, *, needs_reconnect: bool | None = None) -> None:
    """Write token changes in their own transaction, so a later error in the request cannot roll back a
    refresh (Box rotates refresh tokens: losing the new one would break the connection)."""
    with session_scope() as s:
        row = s.get(CloudConnection, conn_id)
        if row is None:
            return
        if tokens is not None:
            row.token_enc, row.key_id = vault.encrypt(tokens.to_json())
            row.expires_at = (
                datetime.fromtimestamp(tokens.expires_at, UTC).replace(tzinfo=None) if tokens.expires_at else None
            )
            row.scope = tokens.scope
            row.needs_reconnect = False
        if needs_reconnect is not None:
            row.needs_reconnect = needs_reconnect
        row.last_used_at = utcnow()


def _load_tokens(row: CloudConnection) -> TokenSet:
    return TokenSet.from_json(vault.decrypt(row.token_enc, row.key_id))


def _refresh(row: CloudConnection, prov: Provider, stale: TokenSet) -> TokenSet:
    with _lock_for(row.id):
        # Another request may have refreshed while we waited for the lock.
        with session_scope() as s:
            fresh_row = s.get(CloudConnection, row.id)
            if fresh_row is None:
                raise ReconnectRequired("The connection was removed")
            current = _load_tokens(fresh_row)
        if current.access_token != stale.access_token:
            return current
        try:
            tokens = prov.refresh(current)
        except ReconnectRequired:
            _persist(row.id, needs_reconnect=True)
            raise
        _persist(row.id, tokens)
        return tokens


def with_token[T](row: CloudConnection, prov: Provider, fn: Callable[[str], T]) -> T:
    """Run ``fn(access_token)``, refreshing first when the token is (about to be) expired, and once
    more when the provider answers 401."""
    try:
        tokens = _load_tokens(row)
    except ReconnectRequired:
        _persist(row.id, needs_reconnect=True)
        raise
    if tokens.expires_at is not None and tokens.expires_at - REFRESH_SKEW <= _now_ts():
        tokens = _refresh(row, prov, tokens)
    try:
        return fn(tokens.access_token)
    except AuthExpired:
        tokens = _refresh(row, prov, tokens)
        try:
            return fn(tokens.access_token)
        except AuthExpired as e:
            _persist(row.id, needs_reconnect=True)
            raise ReconnectRequired() from e


def _run[T](db: Session, owner: str, prov: Provider, fn: Callable[[str], T]) -> T:
    row = _require_connection(db, owner, prov)
    # End the read transaction: token updates are written from their own session (SQLite would
    # otherwise wait on this connection's shared lock).
    db.commit()
    try:
        result = with_token(row, prov, fn)
    except ProviderError as e:
        raise _http_error(e, prov) from e
    _persist(row.id)
    return result


# ---- schemas ---------------------------------------------------------------------------------------------


class ImportIn(BaseModel):
    item_ids: list[str] = Field(min_length=1, max_length=MAX_IMPORT_ITEMS)
    save_to_library: bool = False


class ExportIn(BaseModel):
    file_id: str = Field(min_length=32, max_length=32)
    folder_id: str = Field(default="", max_length=600)
    name: str | None = Field(default=None, max_length=200)
    conflict: Literal["rename", "overwrite"] = "rename"


# ---- endpoints -------------------------------------------------------------------------------------------


def _provider_out(request: Request, prov: Provider, row: CloudConnection | None) -> dict:
    return {
        "id": prov.id,
        "name": prov.name,
        "configured": prov.configured,
        "connected": row is not None,
        "needs_reconnect": bool(row and row.needs_reconnect),
        "account_email": row.account_email if row else None,
        "account_name": row.account_name if row else None,
        "connected_at": iso(row.created_at) if row else None,
        "redirect_uri": redirect_uri(request, prov.id),
        "env_vars": list(prov.env_vars),
        "console_url": prov.console_url,
    }


@router.get("/providers")
def list_providers(request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    signed_out = principal.user is None and settings.accounts_enabled
    rows: dict[str, CloudConnection] = {}
    if not signed_out:
        owner = owner_of(principal)
        rows = {r.provider: r for r in db.scalars(select(CloudConnection).where(CloudConnection.owner == owner))}
    return {
        "login_required": signed_out,
        "providers": [_provider_out(request, p, rows.get(p.id)) for p in PROVIDERS.values()],
    }


@router.get("/{provider}/authorize")
def authorize(
    provider: str,
    request: Request,
    return_to: str | None = Query(default=None, max_length=300),
    return_path: str | None = Query(default=None, max_length=200),
    mode: Literal["redirect", "external"] = Query(default="redirect"),
    owner: str = Depends(get_owner),
    db: Session = Depends(get_db),
):
    prov = _provider(provider)
    authorize_limiter.hit(owner)
    flow_id: str | None = None
    if mode == "external":
        if not external_flow_allowed(request):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "external_not_allowed",
                    "message": "Connecting in another browser is only available in the desktop app.",
                },
            )
        flow_id = flows.start(owner, prov.id)
        target = EXTERNAL_PREFIX + flow_id
    else:
        target = _return_url(request, return_to, return_path)
    db.execute(delete(CloudAuthState).where(CloudAuthState.expires_at < utcnow()))
    verifier, challenge = _pkce()
    expires = utcnow() + STATE_TTL
    nonce = secrets.token_urlsafe(32)
    exp = str(int(expires.replace(tzinfo=UTC).timestamp()))
    sig = vault.sign(f"{nonce}.{exp}.{prov.id}.{owner}")
    state = f"{nonce}.{exp}.{sig}"
    redirect = redirect_uri(request, prov.id)
    venc, _ = vault.encrypt(verifier.encode("ascii"))
    db.add(
        CloudAuthState(
            state_hash=_hash(state),
            owner=owner,
            provider=prov.id,
            verifier_enc=venc,
            redirect_uri=redirect,
            return_to=target,
            expires_at=expires,
        )
    )
    url = prov.authorize_url(redirect, state, challenge)
    if flow_id is not None:
        return JSONResponse({"url": url, "redirect_uri": redirect, "flow_id": flow_id})
    resp = JSONResponse({"url": url, "redirect_uri": redirect})
    resp.set_cookie(
        COOKIE_PREFIX + prov.id,
        _cookie_value(state),
        max_age=int(STATE_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/api/connectors",
    )
    return resp


def _page(title: str, heading: str, message: str, status: int, link: bool = True) -> HTMLResponse:
    back = (
        f"<p><a href='{escape(settings.public_url.rstrip('/'))}/connectors'>Back to Cloud storage</a></p>"
        if link
        else ""
    )
    body = (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{escape(title)}</title>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<style>body{font:15px/1.5 system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 1rem;color:#1f2937}"
        "@media(prefers-color-scheme:dark){body{background:#0b0f17;color:#e5e7eb}}</style></head><body>"
        f"<h1 style='font-size:1.25rem'>{escape(heading)}</h1><p>{escape(message)}</p>{back}</body></html>"
    )
    return HTMLResponse(
        body, status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    )


def _state_error(message: str, status: int = 400, link: bool = True) -> HTMLResponse:
    return _page("Connection failed", "Could not finish connecting", message, status, link)


_EXTERNAL_ERRORS = {
    "access_denied": "Access was not granted. Go back to AM PDF Editor and connect again to approve the request.",
    "exchange_failed": "The provider did not accept the sign-in. Go back to AM PDF Editor and try again.",
    "not_configured": "This provider is not configured on the AM PDF Editor server.",
    "missing_code": "The sign-in did not complete. Go back to AM PDF Editor and try again.",
}


def _back(target: str, **params: str) -> RedirectResponse:
    sep = "&" if "?" in target else "?"
    resp = RedirectResponse(f"{target}{sep}{urlencode(params)}", status_code=303)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@router.get("/{provider}/callback")
def callback(
    provider: str,
    request: Request,
    code: str | None = Query(default=None, max_length=4096),
    state: str | None = Query(default=None, max_length=512),
    error: str | None = Query(default=None, max_length=200),
    db: Session = Depends(get_db),
):
    if not callback_limiter.allow(client_ip(request)):
        resp = _state_error("Too many sign-in attempts from this address. Wait a minute and try again.", 429)
        resp.headers["Retry-After"] = "60"
        return resp
    prov = PROVIDERS.get(provider)
    if prov is None:
        return _state_error("Unknown storage provider.", 404)
    if not state:
        return _state_error("The sign-in response did not include a state value. Start the connection again.")
    row = db.get(CloudAuthState, _hash(state))
    parts = state.split(".")
    valid = row is not None and len(parts) == 3 and row.provider == prov.id
    if valid:
        nonce, exp, sig = parts
        expected = vault.sign(f"{nonce}.{exp}.{row.provider}.{row.owner}")
        valid = (
            hmac.compare_digest(sig, expected)
            and exp.isdigit()
            and int(exp) >= _now_ts()
            and row.expires_at >= utcnow()
        )
    if not valid or row is None:
        return _state_error(
            "This sign-in link is invalid or has expired. Start the connection again from AM PDF Editor."
        )
    owner, target, redirect = row.owner, row.return_to, row.redirect_uri
    state_hash = row.state_hash
    external = target.startswith(EXTERNAL_PREFIX)
    flow_id = target[len(EXTERNAL_PREFIX) :] if external else ""
    if connector_settings.connector_bind_browser and not external:
        cookie = request.cookies.get(COOKIE_PREFIX + prov.id) or ""
        if not hmac.compare_digest(cookie, _cookie_value(state)):
            db.execute(delete(CloudAuthState).where(CloudAuthState.state_hash == state_hash))
            db.commit()
            return _state_error(
                "The connection was started in a different browser or the session expired. "
                "Start the connection again from AM PDF Editor in this browser."
            )
    try:
        verifier = vault.decrypt(row.verifier_enc, vault.key_id()).decode("ascii")
    except ProviderError:
        verifier = ""
    # Single use, atomically: of concurrent callbacks with the same state only the one whose DELETE
    # matched the row may talk to the provider.
    db.expunge(row)
    consumed = db.execute(delete(CloudAuthState).where(CloudAuthState.state_hash == state_hash)).rowcount
    db.commit()
    if consumed != 1:
        return _state_error("This sign-in link was already used. Start the connection again from AM PDF Editor.")
    if not verifier:
        if external:
            flows.finish(flow_id, "error", "key_changed")
        return _state_error("The connection key changed during sign-in. Start the connection again.")

    def done(resp: RedirectResponse) -> RedirectResponse:
        resp.delete_cookie(COOKIE_PREFIX + prov.id, path="/api/connectors")
        return resp

    def fail(code_: str) -> HTMLResponse | RedirectResponse:
        if external:
            flows.finish(flow_id, "error", code_)
            msg = _EXTERNAL_ERRORS.get(code_, "The provider reported an error. Go back to AM PDF Editor and try again.")
            return _state_error(msg, link=False)
        return done(_back(target, error=code_, provider=prov.id))

    if error or not code:
        return fail(re.sub(r"[^A-Za-z0-9_.\-]", "", error or "missing_code")[:60] or "error")
    if not prov.configured:
        return fail("not_configured")
    try:
        tokens = prov.exchange_code(code, redirect, verifier)
        account = prov.account(tokens.access_token)
    except ProviderError as e:
        log.info("OAuth exchange with %s failed: %s", prov.id, e)
        return fail("exchange_failed")
    enc, key_id = vault.encrypt(tokens.to_json())
    expires_at = datetime.fromtimestamp(tokens.expires_at, UTC).replace(tzinfo=None) if tokens.expires_at else None
    conn = _connection(db, owner, prov.id)
    if conn is None:
        conn = CloudConnection(owner=owner, provider=prov.id, token_enc=enc, key_id=key_id)
        db.add(conn)
    conn.token_enc, conn.key_id, conn.expires_at, conn.scope = enc, key_id, expires_at, tokens.scope
    conn.account_id = (account.id or "")[:320] or None
    conn.account_email = (account.email or "")[:320] or None
    conn.account_name = (account.name or "")[:320] or None
    conn.needs_reconnect = False
    conn.created_at = utcnow()
    try:
        db.commit()
    except IntegrityError:  # connected twice at once: keep the other row
        db.rollback()
    if external:
        flows.finish(flow_id, "connected")
        who = account.email or account.name
        return _page(
            "Connected",
            f"{prov.name} is connected",
            f"AM PDF Editor can now use {who}. You can close this window and go back to AM PDF Editor."
            if who
            else "You can close this window and go back to AM PDF Editor.",
            200,
            link=False,
        )
    return done(_back(target, connected=prov.id))


@router.get("/{provider}/flow/{flow_id}")
def flow_status(provider: str, flow_id: str, owner: str = Depends(get_owner)):
    """Poll an external flow: ``pending``, ``connected`` or ``error`` (with the provider error code)."""
    prov = _provider(provider, require_configured=False)
    item = flows.get(flow_id, owner, prov.id) if _FLOW_ID.fullmatch(flow_id) else None
    if item is None:
        raise HTTPException(status_code=404, detail={"code": "unknown_flow", "message": "Unknown or expired sign-in."})
    return item


@router.delete("/{provider}")
def disconnect(provider: str, owner: str = Depends(get_owner), db: Session = Depends(get_db)):
    prov = _provider(provider, require_configured=False)
    row = _require_connection(db, owner, prov)
    revoked = False
    db.commit()  # token refreshes below are written from their own session
    if prov.supports_revoke and prov.configured:
        try:
            if prov.revoke_with_access_token:
                # Refresh an expired access token first: revoking with a dead token proves nothing.
                with_token(row, prov, lambda t: prov.revoke(replace(_load_tokens(row), access_token=t)))
            else:
                prov.revoke(_load_tokens(row))
            revoked = True
        except Exception as e:  # noqa: BLE001 - revocation is best effort; the local grant is deleted anyway
            log.info("Revoking the %s grant failed: %s", prov.id, e)
    db.execute(delete(CloudConnection).where(CloudConnection.id == row.id))
    return {"ok": True, "revoked": revoked}


def _listing_out(listing, mode: str, folder_id: str) -> dict:  # noqa: ANN001
    return {
        "folder_id": folder_id,
        "folder": listing.folder.out() if listing.folder else None,
        "items": [i.out() for i in apply_filter(listing.items, mode)],
        "next_page_token": listing.next_page_token,
    }


@router.get("/{provider}/list")
def list_items(
    provider: str,
    folder_id: str = Query(default="", max_length=600),
    q: str = Query(default="", max_length=200),
    page_token: str | None = Query(default=None, max_length=4096),
    filter: Literal["pdf", "all"] = Query(default="pdf"),  # noqa: A002 - public query name
    owner: str = Depends(get_owner),
    db: Session = Depends(get_db),
):
    prov = _provider(provider)
    if q.strip():
        listing = _run(db, owner, prov, lambda t: prov.search(t, q.strip(), page_token))
    else:
        listing = _run(db, owner, prov, lambda t: prov.list(t, folder_id, page_token))
    return _listing_out(listing, filter, folder_id)


@router.get("/{provider}/search")
def search_items(
    provider: str,
    q: str = Query(min_length=1, max_length=200),
    page_token: str | None = Query(default=None, max_length=4096),
    filter: Literal["pdf", "all"] = Query(default="pdf"),  # noqa: A002
    owner: str = Depends(get_owner),
    db: Session = Depends(get_db),
):
    prov = _provider(provider)
    listing = _run(db, owner, prov, lambda t: prov.search(t, q.strip(), page_token))
    return _listing_out(listing, filter, "")


def _save_to_library(db: Session, owner: str, tier: str, file_ids: list[str]) -> dict:
    """Also keep imported files in the document library (``app.tools.library``) when it is installed."""
    try:
        service = importlib.import_module("app.tools.library").service
    except Exception:  # noqa: BLE001 - optional feature
        return {"saved": False, "count": 0, "documents": [], "reason": "The document library is not available."}
    docs: list[str] = []
    reason = None
    for fid in file_ids:
        sf = store.get(fid)
        try:
            with db.begin_nested():
                doc = service.import_bytes(
                    db, owner, sf.fs_path, sf.name, sf.content_type, None, "tool:cloud-import", tier=tier
                )
            docs.append(doc.id)
        except HTTPException as e:
            reason = e.detail.get("message") if isinstance(e.detail, dict) else str(e.detail)
            break  # quota exceeded: the rest would fail too
        except Exception as e:  # noqa: BLE001
            log.info("Saving %s to the library failed: %s", fid, e)
            reason = "Some files could not be added to the library."
    return {"saved": bool(docs), "count": len(docs), "documents": docs, "reason": reason}


@router.post("/{provider}/import")
def import_items(
    provider: str,
    body: ImportIn,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(get_owner),
    db: Session = Depends(get_db),
):
    prov = _provider(provider)
    limit = _max_bytes(principal)
    ids = list(dict.fromkeys(body.item_ids))
    files = []
    errors = []
    for item_id in ids:
        try:
            dl = _run(db, owner, prov, lambda t, i=item_id: prov.download(t, i, limit))
        except HTTPException as e:
            if e.status_code in (401, 409) or len(ids) == 1:
                raise
            msg = e.detail.get("message") if isinstance(e.detail, dict) else str(e.detail)
            errors.append({"item_id": item_id, "message": msg})
            continue
        sf = store.save_bytes(dl.data, dl.name or "document", dl.mime)
        files.append(file_out(sf))
    if not files and errors:
        raise HTTPException(
            status_code=502, detail={"code": "import_failed", "message": errors[0]["message"], "errors": errors}
        )
    library = _save_to_library(db, owner, principal.tier, [f.file_id for f in files]) if body.save_to_library else None
    return {"files": [f.model_dump() for f in files], "errors": errors, "library": library}


@router.post("/{provider}/export")
def export_item(
    provider: str,
    body: ExportIn,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(get_owner),
    db: Session = Depends(get_db),
):
    prov = _provider(provider)
    sf = store.get(body.file_id)
    limit = _max_bytes(principal)
    if sf.size > limit:
        raise HTTPException(
            status_code=413, detail={"code": "file_too_large", "message": "The file is too large to save."}
        )
    try:
        name = clean_filename(body.name or sf.name)
    except ProviderError as e:
        raise _http_error(e, prov) from e
    _, ext = split_name(sf.name)
    if ext and not name.lower().endswith(ext.lower()):
        name += ext
    data = sf.fs_path.read_bytes()
    item = _run(db, owner, prov, lambda t: prov.upload(t, body.folder_id, name, data, body.conflict))
    return {"provider": prov.id, "item": item.out()}
