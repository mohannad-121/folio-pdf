"""Shared plumbing for the cloud storage connectors (Google Drive, Dropbox, OneDrive/SharePoint, Box).

Every provider implements :class:`Provider`: OAuth 2.0 authorization-code + PKCE, account info,
folder listing, search, download (with a size cap) and upload (simple for small files, a resumable
or session upload above :data:`SESSION_THRESHOLD`). The HTTP layer is :class:`Http`, a thin wrapper
around ``httpx.Client`` with timeouts, streamed size-capped downloads and a host allow-list for any
URL a provider hands back (pre-signed download URLs, upload sessions), so a provider response can
never steer the server at an internal address.

Tests replace :data:`transport` with an ``httpx.MockTransport``.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, ClassVar, Literal
from urllib.parse import urlencode

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Tests inject an ``httpx.MockTransport`` here; ``None`` = real network.
transport: httpx.BaseTransport | None = None

#: Uploads larger than this use the provider's resumable / session upload.
SESSION_THRESHOLD = 4 * 1024 * 1024
#: Chunk size for session uploads (a multiple of 320 KiB, which also satisfies Google's 256 KiB rule).
CHUNK_SIZE = 320 * 1024 * 16  # 5 MiB
#: Largest JSON body we read from a provider API (listings are paged, so this is generous).
MAX_JSON_BYTES = 16 * 1024 * 1024

Kind = Literal["folder", "file"]

PDF_MIME = "application/pdf"
#: File types AM PDF Editor can convert to PDF (Office, images, text, HTML) - shown with ``filter=pdf``.
CONVERTIBLE_EXTS = {
    ".pdf",
    ".doc",
    ".docx",
    ".odt",
    ".rtf",
    ".xls",
    ".xlsx",
    ".ods",
    ".csv",
    ".ppt",
    ".pptx",
    ".odp",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".webp",
    ".heic",
    ".txt",
    ".md",
    ".html",
    ".htm",
}


class ConnectorSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    google_client_id: str = ""
    google_client_secret: str = ""
    dropbox_app_key: str = ""
    dropbox_app_secret: str = ""
    ms_client_id: str = ""
    ms_client_secret: str = ""
    ms_tenant: str = "common"
    box_client_id: str = ""
    box_client_secret: str = ""
    # Public base URL of the backend (the OAuth redirect URI is <this>/api/connectors/<id>/callback).
    # Empty = derived from the incoming request.
    public_api_url: str = ""
    # Secret the token-encryption and state-signing keys are derived from (else a 0600 key file).
    connector_key: str = ""
    # Require the browser that started an OAuth flow to finish it (cookie check on the callback).
    connector_bind_browser: bool = True
    # Allow the "external" flow (consent in the system browser, the app polls for the result) used by
    # the desktop app. "auto": only for loopback requests on a server without accounts.
    connector_external_flow: Literal["auto", "always", "never"] = "auto"
    # Network timeouts (seconds).
    connector_timeout: float = 30.0
    connector_transfer_timeout: float = 300.0


connector_settings = ConnectorSettings()


# ---- errors -------------------------------------------------------------------------------------


class ProviderError(Exception):
    """A provider call failed. ``status`` is the HTTP status AM PDF Editor should answer with."""

    def __init__(self, message: str, status: int = 502, code: str = "provider_error") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class AuthExpired(ProviderError):
    """The access token was rejected (HTTP 401): refresh it and retry once."""

    def __init__(self, message: str = "The access token was rejected") -> None:
        super().__init__(message, status=401, code="auth_expired")


class ReconnectRequired(ProviderError):
    """The refresh token is gone or revoked: the user must connect the account again."""

    def __init__(self, message: str = "The connection has expired. Connect the account again.") -> None:
        super().__init__(message, status=409, code="reconnect_required")


class TooLarge(ProviderError):
    def __init__(self, limit: int) -> None:
        mb = max(1, limit // (1024 * 1024))
        super().__init__(f"The file is larger than the {mb} MB limit", status=413, code="file_too_large")
        self.limit = limit


# ---- data shapes ---------------------------------------------------------------------------------


@dataclass
class TokenSet:
    access_token: str
    refresh_token: str | None = None
    expires_at: float | None = None  # unix seconds
    scope: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_response(cls, data: dict, previous: TokenSet | None = None, now: float | None = None) -> TokenSet:
        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            raise ProviderError("The provider did not return an access token")
        now = datetime.now(UTC).timestamp() if now is None else now
        expires_in = data.get("expires_in")
        try:
            expires_at = now + float(expires_in) if expires_in is not None else None
        except (TypeError, ValueError):
            expires_at = None
        refresh = data.get("refresh_token") or (previous.refresh_token if previous else None)
        return cls(token, refresh, expires_at, data.get("scope") or (previous.scope if previous else None))

    def to_json(self) -> bytes:
        return json.dumps(asdict(self)).encode("utf-8")

    @classmethod
    def from_json(cls, raw: bytes) -> TokenSet:
        d = json.loads(raw.decode("utf-8"))
        return cls(d["access_token"], d.get("refresh_token"), d.get("expires_at"), d.get("scope"), d.get("extra") or {})


@dataclass
class Account:
    id: str
    email: str | None = None
    name: str | None = None


@dataclass
class Item:
    id: str
    name: str
    kind: Kind
    mime: str | None = None
    size: int | None = None
    modified: str | None = None
    path: str | None = None
    icon: str = "file"
    web_url: str | None = None
    exportable: bool = False  # a native Google Doc/Sheet/Slides file that is exported as PDF

    def out(self) -> dict:
        return asdict(self)


@dataclass
class Listing:
    items: list[Item]
    next_page_token: str | None = None
    folder: Item | None = None


@dataclass
class Download:
    name: str
    data: bytes
    mime: str | None = None


# ---- helpers -------------------------------------------------------------------------------------


def icon_for(name: str, mime: str | None, kind: Kind) -> str:
    """A short icon key the UI maps to an icon: folder, pdf, doc, sheet, slides, image, text, file."""
    if kind == "folder":
        return "folder"
    low = (name or "").lower()
    m = (mime or "").lower()
    if m == PDF_MIME or low.endswith(".pdf"):
        return "pdf"
    if "spreadsheet" in m or "excel" in m or low.endswith((".xls", ".xlsx", ".ods", ".csv")):
        return "sheet"
    if "presentation" in m or "powerpoint" in m or low.endswith((".ppt", ".pptx", ".odp")):
        return "slides"
    if "document" in m or "word" in m or low.endswith((".doc", ".docx", ".odt", ".rtf")):
        return "doc"
    if m.startswith("image/") or low.endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")):
        return "image"
    if m.startswith("text/") or low.endswith((".txt", ".md", ".html", ".htm")):
        return "text"
    return "file"


def is_convertible(item: Item) -> bool:
    if item.kind == "folder" or item.exportable:
        return True
    name = item.name.lower()
    dot = name.rfind(".")
    return (dot >= 0 and name[dot:] in CONVERTIBLE_EXTS) or (item.mime or "") == PDF_MIME


def apply_filter(items: Iterable[Item], mode: str) -> list[Item]:
    items = list(items)
    if mode == "all":
        return items
    return [i for i in items if is_convertible(i)]


def iso_time(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt.isoformat(timespec="seconds") + "Z"


def as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def split_name(name: str) -> tuple[str, str]:
    dot = name.rfind(".")
    if dot <= 0:
        return name, ""
    return name[:dot], name[dot:]


def numbered_name(name: str, n: int) -> str:
    stem, ext = split_name(name)
    return f"{stem} ({n}){ext}"


def unique_name(name: str, taken: Iterable[str]) -> str:
    """``name`` or ``name (2).ext`` ... so it does not collide (case-insensitively) with ``taken``."""
    used = {t.lower() for t in taken}
    if name.lower() not in used:
        return name
    for n in range(2, 1000):
        cand = numbered_name(name, n)
        if cand.lower() not in used:
            return cand
    raise ProviderError("Could not find a free file name in that folder", status=409, code="name_conflict")


_ID_RE = re.compile(r"^[A-Za-z0-9_\-.:!|=%+]{1,512}$")


def check_id(value: str, what: str = "item id") -> str:
    """Provider ids go into URLs and queries: allow only the characters real ids use."""
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ProviderError(f"Invalid {what}", status=400, code="invalid_id")
    return value


def clean_filename(name: str) -> str:
    name = (name or "").strip().replace("\\", "_").replace("/", "_")
    name = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "_", name)
    # Bidi overrides/isolates and other invisible format characters: "a‮fdp.exe" would display
    # as a spoofed extension in the provider's UI.
    name = "".join(ch for ch in name if unicodedata.category(ch) != "Cf").strip(" .")
    if not name:
        raise ProviderError("A file name is required", status=400, code="invalid_name")
    return name[:200]


# ---- HTTP -----------------------------------------------------------------------------------------


class Http:
    """``httpx.Client`` wrapper: bearer auth, timeouts, JSON size cap, error mapping, host allow-list."""

    def __init__(self, allowed_hosts: tuple[str, ...], token: str | None = None) -> None:
        self.allowed_hosts = allowed_hosts
        self.token = token
        self.client = httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(
                connector_settings.connector_timeout, read=connector_settings.connector_transfer_timeout
            ),
            follow_redirects=False,
            headers={"User-Agent": "FolioPDF-Connectors/1.0"},
        )

    def __enter__(self) -> Http:
        return self

    def __exit__(self, *exc: object) -> None:
        self.client.close()

    # -- url safety --
    def check_url(self, url: str) -> str:
        """Only https URLs on the provider's own hosts may be requested (pre-signed links included)."""
        try:
            u = httpx.URL(url)
        except Exception as e:  # noqa: BLE001
            raise ProviderError("The provider returned an invalid URL") from e
        host = (u.host or "").lower().rstrip(".")
        if u.scheme != "https" or u.userinfo or not host:
            raise ProviderError("The provider returned an unsafe URL")
        if not any(host == h or host.endswith("." + h) for h in self.allowed_hosts):
            raise ProviderError(f"The provider returned a URL on an unexpected host ({host})")
        return url

    def _headers(self, headers: dict | None, auth: bool) -> dict:
        h = dict(headers or {})
        if auth and self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def request(
        self,
        method: str,
        url: str,
        *,
        auth: bool = True,
        headers: dict | None = None,
        params: dict | None = None,
        json_body: Any = None,
        data: Any = None,
        content: bytes | None = None,
        files: Any = None,
        ok: tuple[int, ...] = (),
    ) -> httpx.Response:
        self.check_url(url)
        kw: dict[str, Any] = {"headers": self._headers(headers, auth), "params": params}
        if json_body is not None:
            kw["json"] = json_body
        if data is not None:
            kw["data"] = data
        if content is not None:
            kw["content"] = content
        if files is not None:
            kw["files"] = files
        try:
            resp = self.client.request(method, url, **kw)
        except httpx.TimeoutException as e:
            raise ProviderError("The storage provider timed out", status=504, code="provider_timeout") from e
        except httpx.HTTPError as e:
            raise ProviderError(f"Could not reach the storage provider: {type(e).__name__}") from e
        if resp.status_code in ok:
            return resp
        if resp.status_code == 401 and auth:
            raise AuthExpired()
        if resp.status_code >= 400:
            raise provider_error_from(resp)
        return resp

    def json(self, method: str, url: str, **kw: Any) -> Any:
        resp = self.request(method, url, **kw)
        return read_json(resp)

    def download(
        self,
        method: str,
        url: str,
        limit: int,
        *,
        auth: bool = True,
        headers: dict | None = None,
        params: dict | None = None,
        redirects: int = 3,
    ) -> tuple[bytes, httpx.Response]:
        """Stream a response body, refusing more than ``limit`` bytes. Follows redirects on allowed hosts
        (the Authorization header is only sent to the first URL)."""
        for _ in range(redirects + 1):
            self.check_url(url)
            req = self.client.build_request(method, url, headers=self._headers(headers, auth), params=params)
            try:
                resp = self.client.send(req, stream=True)
            except httpx.TimeoutException as e:
                raise ProviderError("The storage provider timed out", status=504, code="provider_timeout") from e
            except httpx.HTTPError as e:
                raise ProviderError(f"Could not reach the storage provider: {type(e).__name__}") from e
            try:
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                    url = str(resp.url.join(resp.headers["location"]))
                    method, auth, params = "GET", False, None
                    headers = {k: v for k, v in (headers or {}).items() if k.lower() == "range"}
                    continue
                if resp.status_code == 401 and auth:
                    raise AuthExpired()
                if resp.status_code >= 400:
                    resp.read()
                    raise provider_error_from(resp)
                declared = as_int(resp.headers.get("content-length"))
                if declared is not None and declared > limit:
                    raise TooLarge(limit)
                buf = bytearray()
                for chunk in resp.iter_bytes(1024 * 1024):
                    buf.extend(chunk)
                    if len(buf) > limit:
                        raise TooLarge(limit)
                return bytes(buf), resp
            finally:
                resp.close()
        raise ProviderError("Too many redirects from the storage provider")


def read_json(resp: httpx.Response) -> Any:
    if len(resp.content) > MAX_JSON_BYTES:
        raise ProviderError("The provider response was too large")
    if not resp.content:
        return {}
    try:
        return resp.json()
    except ValueError as e:
        raise ProviderError("The provider returned an invalid response") from e


def provider_error_from(resp: httpx.Response) -> ProviderError:
    msg = ""
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message") or err.get("code") or "")
        elif isinstance(err, str):
            msg = str(body.get("error_description") or body.get("error_summary") or err)
        msg = msg or str(body.get("message") or body.get("error_summary") or "")
    msg = msg[:300] or f"HTTP {resp.status_code}"
    status = resp.status_code
    if status == 404:
        return ProviderError(f"Not found at the storage provider: {msg}", status=404, code="not_found")
    if status == 403:
        return ProviderError(f"The storage provider refused access: {msg}", status=403, code="forbidden")
    if status == 409:
        return ProviderError(f"Conflict at the storage provider: {msg}", status=409, code="conflict")
    if status == 429:
        return ProviderError("The storage provider is rate limiting requests; try again shortly", 429, "rate_limited")
    if status == 413:
        return ProviderError("The storage provider rejected the file size", status=413, code="file_too_large")
    return ProviderError(f"The storage provider returned an error: {msg}", status=502)


# ---- provider interface --------------------------------------------------------------------------


class Provider:
    """One cloud storage service. Subclasses fill the class attributes and override the methods."""

    id: ClassVar[str]
    name: ClassVar[str]
    auth_url: ClassVar[str]
    token_url: ClassVar[str]
    scopes: ClassVar[tuple[str, ...]] = ()
    allowed_hosts: ClassVar[tuple[str, ...]] = ()
    env_vars: ClassVar[tuple[str, ...]] = ()
    console_url: ClassVar[str] = ""
    #: Uploads at or above this size use the session API.
    session_threshold: ClassVar[int] = SESSION_THRESHOLD
    supports_revoke: ClassVar[bool] = False
    # revoke() needs a valid access token (refresh it first) rather than the refresh token.
    revoke_with_access_token: ClassVar[bool] = False

    # -- configuration --
    @property
    def client_id(self) -> str:  # pragma: no cover - overridden
        raise NotImplementedError

    @property
    def client_secret(self) -> str:  # pragma: no cover - overridden
        raise NotImplementedError

    @property
    def configured(self) -> bool:
        return bool(self.client_id.strip() and self.client_secret.strip())

    def http(self, token: str | None = None) -> Http:
        return Http(self.allowed_hosts, token)

    # -- OAuth --
    def authorize_params(self) -> dict[str, str]:
        return {}

    def authorize_url(self, redirect_uri: str, state: str, code_challenge: str) -> str:
        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        if self.scopes:
            params["scope"] = " ".join(self.scopes)
        params.update(self.authorize_params())
        return f"{self.auth_url}?{urlencode(params)}"

    def _token_request(self, form: dict[str, str], previous: TokenSet | None = None) -> TokenSet:
        form = {**form, "client_id": self.client_id, "client_secret": self.client_secret}
        with self.http() as h:
            resp = h.request("POST", self.token_url, auth=False, data=form, ok=(400, 401))
            body = read_json(resp)
        if resp.status_code in (400, 401):
            err = body.get("error") if isinstance(body, dict) else None
            desc = body.get("error_description") if isinstance(body, dict) else None
            if err in ("invalid_grant", "invalid_token", "unauthorized_client") or previous is not None:
                raise ReconnectRequired(f"The provider refused the authorization ({desc or err or 'invalid_grant'})")
            raise ProviderError(f"The provider refused the authorization code ({desc or err or 'error'})", 400)
        if not isinstance(body, dict):
            raise ProviderError("The provider returned an invalid token response")
        return TokenSet.from_response(body, previous)

    def exchange_code(self, code: str, redirect_uri: str, verifier: str) -> TokenSet:
        return self._token_request(
            {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier}
        )

    def refresh(self, tokens: TokenSet) -> TokenSet:
        if not tokens.refresh_token:
            raise ReconnectRequired()
        return self._token_request({"grant_type": "refresh_token", "refresh_token": tokens.refresh_token}, tokens)

    def revoke(self, tokens: TokenSet) -> None:  # noqa: B027 - optional hook
        """Revoke the grant at the provider (best effort; not every provider supports it)."""

    # -- API --
    def account(self, token: str) -> Account:  # pragma: no cover - overridden
        raise NotImplementedError

    def list(self, token: str, folder_id: str, page_token: str | None) -> Listing:  # pragma: no cover
        raise NotImplementedError

    def search(self, token: str, q: str, page_token: str | None) -> Listing:  # pragma: no cover
        raise NotImplementedError

    def download(self, token: str, item_id: str, limit: int) -> Download:  # pragma: no cover
        raise NotImplementedError

    def upload(self, token: str, folder_id: str, name: str, data: bytes, conflict: str) -> Item:  # pragma: no cover
        raise NotImplementedError


ProviderFactory = Callable[[], Provider]
