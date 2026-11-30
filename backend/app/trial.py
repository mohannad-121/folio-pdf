"""Anonymous free trial on the hosted website: edit and download ONE PDF per device per window.

Applies only when ``settings.anonymous_trial`` (accounts + billing on, not a desktop engine) and the
caller is not signed in. It replaces the Free plan's daily tasks for anonymous visitors there.

Device signals (all stored only as keyed HMAC-SHA256 hashes, see ``_hash``):

* **device id**: issued by :class:`DeviceIdMiddleware` in a long-lived httpOnly cookie and echoed in
  the ``X-AM-Device`` response header; the frontend mirrors it (localStorage + IndexedDB) and sends
  it back as ``X-AM-Device`` (the frontend and API are different sites, so the cookie may never
  arrive). Header and cookie are both checked when they differ.
* **browser fingerprint**: ``X-AM-FP``, a SHA-256 the browser computes (frontend/src/lib/device.ts).
* **IP address**: a soft limit (shared networks): at most ``trial_per_ip`` trials per window.

A trial is refused when the same device id or fingerprint used one within ``trial_window_days``,
or the network reached its limit.

What uses the trial: uploading and viewing are free. A tool POST binds the request to the
visitor's trial (:func:`begin`); the binding lives in a context variable that follows the request
into background jobs, and the store hook (:func:`_on_new_file`) acts when the tool *registers an
output*: the first output creates the grant (root = the request's main input), later outputs join
the chain. So a request that fails, or only reads (word count, signature check...), never uses up
the trial; and when the visitor may not produce anything, the output is refused (403) at that
point. Requests that clearly produce a document are refused up front instead.

Inside the session (``trial_session_hours`` from the first output) the visitor may run any tool as
Max on a file of the chain; secondary inputs (merge, insert pages, stamp images) may also be fresh
uploads. Downloads of chain outputs are allowed while the session lasts (``check_download``).
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import delete, or_, select
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import plans
from .config import settings
from .db import iso, session_scope, utcnow
from .models.trial import TrialFile, TrialFileHash, TrialGrant, TrialSecret
from .storage import StoredFile, add_new_file_hook, store

log = logging.getLogger("folio.trial")

DEVICE_COOKIE = "am_device"
DEVICE_HEADER = "x-am-device"
FP_HEADER = "x-am-fp"
COOKIE_MAX_AGE = 400 * 24 * 3600  # the longest lifetime browsers accept

_DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_FP_RE = re.compile(r"^[0-9a-f]{64}$")
_FILE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_MAX_SCANNED_IDS = 64

# Core tools that always produce a document: refused before any work is done. Every other tool POST
# (read-only analyses, plug-in tools) is refused only if it tries to register an output. Snapshot of
# the core table, taken before tool modules merge their own routes into it.
_READ_ONLY_TOOLS = frozenset({"inspect", "word-count", "measure", "verify-signatures", "accessibility", "compare"})
_OUTPUT_TOOLS = frozenset(plans.ROUTE_TOOLS.values()) - _READ_ONLY_TOOLS - plans.NON_TASK_TOOLS


def applies() -> bool:
    return settings.anonymous_trial


def applies_to(principal) -> bool:  # noqa: ANN001 - auth.Principal (import cycle)
    return applies() and principal.user is None and principal.account is None


# ---- hashing ---------------------------------------------------------------------------------

_secret_cache: bytes | None = None
_secret_lock = threading.Lock()


def _key() -> bytes:
    global _secret_cache
    configured = settings.trial_secret.strip()
    if configured:
        return configured.encode()
    with _secret_lock:
        if _secret_cache is None:
            value = _stored_secret()
            if value is None:
                value = _file_secret()
                log.warning(
                    "FOLIO_TRIAL_SECRET is not set and the database could not hold a generated key: using %s. "
                    "Set FOLIO_TRIAL_SECRET, or every restart resets the free-trial limits.",
                    settings.data_dir / ".trial_secret",
                )
            _secret_cache = value.encode()
        return _secret_cache


def _stored_secret() -> str | None:
    """The generated key, kept in the database so restarts (and server disks being wiped) keep it."""
    from sqlalchemy.exc import IntegrityError  # noqa: PLC0415

    try:
        with session_scope() as s:
            row = s.get(TrialSecret, "trial")
            if row is not None and len(row.value) >= 32:
                return row.value
        try:
            with session_scope() as s:
                s.add(TrialSecret(name="trial", value=secrets.token_hex(32)))
        except IntegrityError:
            pass  # another worker stored one first
        with session_scope() as s:
            row = s.get(TrialSecret, "trial")
            return row.value if row is not None else None
    except Exception:  # noqa: BLE001 - fall back to the file
        log.warning("trial: could not read or store the trial key in the database", exc_info=True)
        return None


def _file_secret() -> str:
    path = settings.data_dir / ".trial_secret"
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if len(value) < 32:
        value = secrets.token_hex(32)
        try:
            path.write_text(value, encoding="utf-8")
        except OSError as e:
            log.warning("Could not save the trial secret to %s: %s", path, e)
    return value


def _hash(kind: str, value: str) -> str:
    return hmac.new(_key(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


# ---- signals ---------------------------------------------------------------------------------


def _ip_value(raw: str | None) -> str | None:
    """A public client address (IPv6 reduced to its /64), else None (private, proxy-internal, junk)."""
    if not raw:
        return None
    raw = raw.strip().strip('"')
    if raw.startswith("[") and "]" in raw:  # [v6]:port
        raw = raw[1 : raw.index("]")]
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        if raw.count(":") == 1:  # v4:port
            try:
                addr = ipaddress.ip_address(raw.split(":", 1)[0])
            except ValueError:
                return None
        else:
            return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if not addr.is_global:
        return None
    if isinstance(addr, ipaddress.IPv6Address):
        # One subscriber usually gets a whole /64 and can rotate addresses inside it.
        return str(ipaddress.IPv6Network(f"{addr}/64", strict=False))
    return str(addr)


def client_ip(request: Request) -> str | None:
    """The visitor's public address for the soft per-network limit.

    Behind a trusted proxy (``FOLIO_TRUST_PROXY``): ``FOLIO_CLIENT_IP_HEADER`` when the proxy sets
    one, else the X-Forwarded-For entry ``FOLIO_TRUSTED_PROXY_HOPS`` places from the right (each
    trusted proxy appends the address it received from, so entries to the left of that one can be
    forged by the client). Without a trusted proxy: the socket peer. A private or proxy-internal
    address yields None (the IP limit then does not apply rather than lumping everyone together).
    """
    if settings.trust_proxy:
        name = settings.client_ip_header.strip().lower()
        if name:
            value = _ip_value(request.headers.get(name))
            if value:
                return value
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            parts = [p.strip() for p in fwd.split(",") if p.strip()]
            if parts:
                hops = max(1, settings.trusted_proxy_hops)
                return _ip_value(parts[-hops] if len(parts) >= hops else parts[0])
    return _ip_value(request.client.host if request.client else None)


def _valid_device(value: str | None) -> str | None:
    value = (value or "").strip()
    return value if _DEVICE_RE.match(value) else None


def _cookie_device(cookie_header: str | None) -> str | None:
    if not cookie_header:
        return None
    try:
        jar = SimpleCookie()
        jar.load(cookie_header)
    except Exception:  # noqa: BLE001 - malformed cookie header
        return None
    morsel = jar.get(DEVICE_COOKIE)
    return _valid_device(morsel.value) if morsel else None


@dataclass
class Signals:
    devices: list[str] = field(default_factory=list)  # hashes, header first
    fp: str | None = None
    ip: str | None = None


def signals(request: Request) -> Signals:
    ids: list[str] = []
    for raw in (
        _valid_device(request.headers.get(DEVICE_HEADER)),
        _cookie_device(request.headers.get("cookie")),
        getattr(request.state, "am_device_issued", None),
    ):
        if raw and raw not in ids:
            ids.append(raw)
    fp = (request.headers.get(FP_HEADER) or "").strip().lower()
    ip = client_ip(request)
    return Signals(
        devices=[_hash("device", d) for d in ids[:2]],
        fp=_hash("fp", fp) if _FP_RE.match(fp) else None,
        ip=_hash("ip", ip) if ip else None,
    )


# ---- status ----------------------------------------------------------------------------------


@dataclass
class Status:
    state: str  # available | active | used
    grant: TrialGrant | None = None
    retry_after: datetime | None = None
    reason: str | None = None  # used: "device" | "network"


def status_for(sig: Signals, now: datetime | None = None) -> Status:
    now = now or utcnow()
    with session_scope() as s:
        conds = []
        if sig.devices:
            conds += [TrialGrant.device_hash.in_(sig.devices), TrialGrant.device_hash2.in_(sig.devices)]
        if sig.fp and settings.trial_match_fingerprint:
            conds.append(TrialGrant.fp_hash == sig.fp)
        mine: list[TrialGrant] = []
        if conds:
            mine = list(
                s.scalars(
                    select(TrialGrant)
                    .where(TrialGrant.expires_at > now, or_(*conds))
                    .order_by(TrialGrant.created_at.desc())
                )
            )
        for g in mine:
            s.expunge(g)
        active = [g for g in mine if g.session_ends_at > now]
        if active:
            return Status("active", grant=active[0])
        if mine:
            return Status("used", retry_after=max(g.expires_at for g in mine), reason="device")
        cap = settings.trial_per_ip
        if sig.ip and cap > 0:
            ends = list(
                s.scalars(
                    select(TrialGrant.expires_at)
                    .where(TrialGrant.ip_hash == sig.ip, TrialGrant.expires_at > now)
                    .order_by(TrialGrant.expires_at.asc())
                )
            )
            if len(ends) >= cap:
                return Status("used", retry_after=ends[len(ends) - cap], reason="network")
    return Status("available")


def _chain(grant_id: str) -> dict[str, str]:
    with session_scope() as s:
        rows = s.execute(select(TrialFile.file_id, TrialFile.kind).where(TrialFile.grant_id == grant_id)).all()
    return {fid: kind for fid, kind in rows}


def status_json(st: Status) -> dict:
    out: dict = {
        "enabled": True,
        "state": st.state,
        "reason": st.reason,
        "retry_after": iso(st.retry_after),
        "session_ends_at": None,
        "root_file_id": None,
        "file_ids": [],
        "window_days": settings.trial_window_days,
        "session_hours": settings.trial_session_hours,
    }
    if st.grant is not None:
        chain = _chain(st.grant.id)
        out["session_ends_at"] = iso(st.grant.session_ends_at)
        out["root_file_id"] = st.grant.root_file_id
        out["file_ids"] = [f for f, k in chain.items() if k in ("root", "output")][:500]
    return out


# ---- errors ----------------------------------------------------------------------------------

MESSAGES = {
    "trial_used": "You've used your free PDF on this device. Create a free account to keep going.",
    "trial_other_document": "Your free trial covers one PDF. Create a free account to work on more documents.",
    "trial_unavailable": "The free trial needs a browser that allows a device check. "
    "Create a free account to keep going.",
}


def trial_error(code: str, retry_after: datetime | None = None, reason: str | None = None) -> HTTPException:
    message = MESSAGES[code]
    if code == "trial_used" and retry_after is not None:
        message = message[:-1] + f", or come back on {retry_after.strftime('%B')} {retry_after.day}."
    return HTTPException(
        status_code=403,
        detail={"code": code, "message": message, "retry_after": iso(retry_after), "reason": reason, "signup": True},
    )


def check_download(file_id: str) -> None:
    """Anonymous download of ``file_id``: a trial output can be downloaded while its session lasts.

    Uploads (the visitor's own files) and files outside any trial are not restricted.
    """
    now = utcnow()
    with session_scope() as s:
        grant_ids = list(
            s.scalars(select(TrialFile.grant_id).where(TrialFile.file_id == file_id, TrialFile.kind == "output"))
        )
        if not grant_ids:
            return
        grants = list(s.scalars(select(TrialGrant).where(TrialGrant.id.in_(grant_ids))))
    if not grants or any(g.session_ends_at > now for g in grants):
        return
    raise trial_error("trial_used", max(g.expires_at for g in grants), "device")


# ---- binding a tool request -------------------------------------------------------------------


@dataclass
class TrialRun:
    """How the outputs of one tool request relate to the visitor's trial (see ``_on_new_file``)."""

    signals: Signals
    mode: str  # chain | fresh | noinput | deny
    grant_id: str | None = None
    root: str | None = None
    extras: list[str] = field(default_factory=list)
    deny: dict | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


_current: contextvars.ContextVar[TrialRun | None] = contextvars.ContextVar("folio_trial_run", default=None)
_grant_lock = threading.Lock()


def activate(run: TrialRun | None) -> None:
    """Bind the current request (and the jobs it submits) to ``run``. Call from the request's task."""
    _current.set(run)


def _scan_ids(value, out: list[str], depth: int = 0) -> None:  # noqa: ANN001
    if len(out) >= _MAX_SCANNED_IDS or depth > 6:
        return
    if isinstance(value, str):
        if _FILE_ID_RE.match(value) and value not in out:
            out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _scan_ids(v, out, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _scan_ids(v, out, depth + 1)


def input_files(tool: str, path_params: dict, body: dict) -> tuple[str | None, list[str], list[str]]:
    """(main input, other batch inputs, secondary inputs) among the stored files a request names."""
    primary: str | None = None
    batch: list[str] = []
    secondary: list[str] = []
    pid = path_params.get("file_id")
    if isinstance(pid, str) and _FILE_ID_RE.match(pid):
        primary = pid
    fid = body.get("file_id")
    if primary is None and isinstance(fid, str) and _FILE_ID_RE.match(fid):
        primary = fid
    raw_list = body.get("file_ids")
    listed = [x for x in raw_list if isinstance(x, str)] if isinstance(raw_list, list) else []
    if primary is None and listed:
        primary = listed[0]
    multi = tool in plans.MULTI_INPUT_TOOLS
    for x in listed:
        if x != primary and _FILE_ID_RE.match(x) and x not in batch and x not in secondary:
            (secondary if multi else batch).append(x)
    rest: list[str] = []
    _scan_ids(list(path_params.values()), rest)
    _scan_ids({k: v for k, v in body.items() if k not in ("file_id", "file_ids")}, rest)
    for x in rest:
        if x != primary and x not in batch and x not in secondary:
            secondary.append(x)
    # Only real stored files count (job ids, uuids and other hex strings are ignored).
    batch = [x for x in batch if store.exists(x)]
    secondary = [x for x in secondary if store.exists(x)]
    if primary is not None and not store.exists(primary):
        primary = None
    if primary is None and secondary:
        primary = secondary.pop(0)
    return primary, batch, secondary


def begin(request: Request, tool: str, body: dict, required_tier: str) -> TrialRun | None:
    """Decide how an anonymous tool request relates to the trial. Raises 403 when it is clearly refused.

    Returns None when the request is not a trial action (read-only GET helpers, upload-like
    helpers); the caller then lets it through as Max.
    """
    if request.method != "POST" or tool in plans.NON_TASK_TOOLS:
        return None
    sig = signals(request)
    st = status_for(sig)
    produces = tool in _OUTPUT_TOOLS

    def refuse(code: str, retry_after: datetime | None = None, reason: str | None = None) -> TrialRun:
        err = trial_error(code, retry_after, reason)
        # A paid read-only feature is refused up front as well: the visitor is back on Free.
        if produces or not plans.tier_at_least("free", required_tier):
            raise err
        return TrialRun(signals=sig, mode="deny", deny=err.detail)

    if st.state == "used":
        return refuse("trial_used", st.retry_after, st.reason)
    primary, batch, secondary = input_files(tool, dict(request.path_params), body)
    if st.state == "active":
        g = st.grant
        assert g is not None
        if primary is None:
            return TrialRun(signals=sig, mode="noinput", grant_id=g.id)
        chain = _adopt_copies(g.id, _chain(g.id), [primary, *batch])
        if chain.get(primary) not in ("root", "output") or any(chain.get(x) not in ("root", "output") for x in batch):
            return refuse("trial_other_document")
        # Files merged into the trial document: already in the chain, or uploaded around the session.
        since = g.created_at.replace(tzinfo=UTC).timestamp() - settings.trial_session_hours * 3600
        extras: list[str] = []
        for x in secondary:
            if x in chain:
                continue
            created = _created_at(x)
            if created is None or created < since:
                return refuse("trial_other_document")
            extras.append(x)
        return TrialRun(signals=sig, mode="chain", grant_id=g.id, root=g.root_file_id, extras=extras)
    # available
    if sig.fp is None:
        return refuse("trial_unavailable")
    if primary is None:
        return TrialRun(signals=sig, mode="noinput")
    if batch:
        return refuse("trial_other_document")
    return TrialRun(signals=sig, mode="fresh", root=primary, extras=secondary)


def _created_at(file_id: str) -> float | None:
    """Unix time the stored file was registered (grant times are naive UTC datetimes)."""
    try:
        return store.get(file_id).created_at
    except HTTPException:
        return None


def _is_pdf(sf: StoredFile) -> bool:
    ctype = (sf.content_type or "").split(";")[0].strip().lower()
    return ctype == "application/pdf" or sf.name.lower().endswith(".pdf")


def _create_grant(run: TrialRun, root: str, files: list[tuple[str, str]]) -> str:
    now = utcnow()
    devices = run.signals.devices
    g = TrialGrant(
        device_hash=devices[0] if devices else None,
        device_hash2=devices[1] if len(devices) > 1 else None,
        fp_hash=run.signals.fp,
        ip_hash=run.signals.ip,
        root_file_id=root,
        created_at=now,
        session_ends_at=now + timedelta(hours=settings.trial_session_hours),
        expires_at=now + timedelta(days=settings.trial_window_days),
    )
    with session_scope() as s:
        s.add(g)
        s.flush()
        seen: set[str] = set()
        for fid, kind in files:
            if fid not in seen:
                seen.add(fid)
                s.add(TrialFile(grant_id=g.id, file_id=fid, kind=kind))
        return g.id


def _add_files(grant_id: str, files: list[tuple[str, str]]) -> None:
    with session_scope() as s:
        have = set(s.scalars(select(TrialFile.file_id).where(TrialFile.grant_id == grant_id)))
        for fid, kind in files:
            if fid not in have:
                have.add(fid)
                s.add(TrialFile(grant_id=grant_id, file_id=fid, kind=kind))


def _sha256(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _record_hashes(grant_id: str, paths: list[Path]) -> None:
    """Remember the content of chain documents so a re-uploaded copy is recognised (best effort)."""
    try:
        digests = {d for d in (_sha256(p) for p in paths) if d}
        if not digests:
            return
        with session_scope() as s:
            have = set(s.scalars(select(TrialFileHash.sha256).where(TrialFileHash.grant_id == grant_id)))
            for d in digests - have:
                s.add(TrialFileHash(grant_id=grant_id, sha256=d))
    except Exception:  # noqa: BLE001 - the trial itself must not fail on this
        log.warning("trial: could not record document hashes", exc_info=True)


def _adopt_copies(grant_id: str, chain: dict[str, str], file_ids: list[str]) -> dict[str, str]:
    """Files not in the chain whose content equals a chain document join it (as outputs).

    That is the browser's own copy of the trial document, uploaded again after the server lost its
    files (a restart on a host without a persistent disk). Returns the updated chain.
    """
    missing = [x for x in dict.fromkeys(file_ids) if x and chain.get(x) not in ("root", "output")]
    if not missing:
        return chain
    with session_scope() as s:
        known = set(s.scalars(select(TrialFileHash.sha256).where(TrialFileHash.grant_id == grant_id)))
    if not known:
        return chain
    adopted: list[tuple[str, str]] = []
    for x in missing:
        try:
            digest = _sha256(store.get(x).fs_path)
        except HTTPException:
            continue
        if digest in known:
            adopted.append((x, "output"))
    if adopted:
        _add_files(grant_id, adopted)
        chain = {**chain, **dict(adopted)}
    return chain


def _refuse_output(run: TrialRun, detail: dict) -> None:
    run.mode, run.deny = "deny", detail
    raise HTTPException(status_code=403, detail=detail)


def _on_new_file(sf: StoredFile) -> None:
    """Store hook: bind (or refuse) an output registered while a trial request is running."""
    run = _current.get()
    if run is None:
        return
    with run.lock:
        if run.mode == "deny":
            raise HTTPException(status_code=403, detail=run.deny)
        if run.mode == "chain":
            files = [(x, "extra") for x in run.extras] + [(sf.file_id, "output")]
            run.extras = []
            _add_files(run.grant_id, files)
            _record_hashes(run.grant_id, [sf.fs_path])
            return
        with _grant_lock:
            # Re-check: another request from this device may have started the trial meanwhile.
            st = status_for(run.signals)
            if st.state == "used":
                _refuse_output(run, trial_error("trial_used", st.retry_after, st.reason).detail)
            if run.mode == "noinput":
                if not _is_pdf(sf):
                    return  # helper outputs (signature images, certificates) are not documents
                if st.state == "active":
                    _refuse_output(run, trial_error("trial_other_document").detail)
                run.grant_id = _create_grant(run, sf.file_id, [(sf.file_id, "output")])
                run.mode = "chain"
                _record_hashes(run.grant_id, [sf.fs_path])
                return
            # fresh
            if st.state == "active":
                assert st.grant is not None
                if st.grant.root_file_id != run.root and _chain(st.grant.id).get(run.root) not in ("root", "output"):
                    _refuse_output(run, trial_error("trial_other_document").detail)
                run.grant_id, run.mode = st.grant.id, "chain"
                _add_files(run.grant_id, [(x, "extra") for x in run.extras] + [(sf.file_id, "output")])
                run.extras = []
                _record_hashes(run.grant_id, [sf.fs_path])
                return
            files = [(run.root, "root")] + [(x, "extra") for x in run.extras] + [(sf.file_id, "output")]
            run.grant_id = _create_grant(run, run.root, files)
            run.mode, run.extras = "chain", []
            root_paths = [store.get(run.root).fs_path] if store.exists(run.root) else []
            _record_hashes(run.grant_id, [*root_paths, sf.fs_path])


add_new_file_hook(_on_new_file)


def upload_cap_mb(request: Request) -> int | None:
    """Per-file upload cap (MB) for an anonymous visitor while the trial is still open, else None."""
    if status_for(signals(request)).state == "used":
        return None
    return settings.trial_max_file_mb


# ---- maintenance -----------------------------------------------------------------------------


def sweep() -> int:
    """Delete grants whose window has passed. Returns how many were removed."""
    now = utcnow()
    with session_scope() as s:
        ids = list(s.scalars(select(TrialGrant.id).where(TrialGrant.expires_at <= now)))
        if not ids:
            return 0
        s.execute(delete(TrialFile).where(TrialFile.grant_id.in_(ids)))
        s.execute(delete(TrialFileHash).where(TrialFileHash.grant_id.in_(ids)))
        s.execute(delete(TrialGrant).where(TrialGrant.id.in_(ids)))
    return len(ids)


# ---- device id middleware --------------------------------------------------------------------


def new_device_id() -> str:
    return secrets.token_urlsafe(24)


class DeviceIdMiddleware:
    """Issue / re-sync the trial device id on API responses (hosted website only).

    The id the client should keep is returned in ``X-AM-Device`` (header first, then cookie, else a
    new one) and set as an httpOnly cookie when the request carried none. The cookie is
    ``SameSite=None; Secure; Partitioned`` because the frontend calls the API from another site:
    a Lax cookie would never be sent on those requests. A newly issued id is put on the request
    state so the very first request is already bound to it.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") == "OPTIONS"
            or not str(scope.get("path", "")).startswith("/api/")
            or not applies()
        ):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        from_header = _valid_device(headers.get(DEVICE_HEADER))
        from_cookie = _cookie_device(headers.get("cookie"))
        issued = None if (from_header or from_cookie) else new_device_id()
        scope.setdefault("state", {})["am_device_issued"] = issued
        effective = from_header or from_cookie or issued

        async def send_with_device(message: Message) -> None:
            if message["type"] == "http.response.start":
                mh = MutableHeaders(scope=message)
                mh["X-AM-Device"] = effective
                if not from_cookie:
                    mh.append(
                        "set-cookie",
                        f"{DEVICE_COOKIE}={effective}; Max-Age={COOKIE_MAX_AGE}; Path=/; Secure; HttpOnly; "
                        "SameSite=None; Partitioned",
                    )
            await send(message)

        await self.app(scope, receive, send_with_device)


# ---- routes ----------------------------------------------------------------------------------

router = APIRouter(prefix="/api/trial", tags=["trial"])


@router.get("/status")
def trial_status(request: Request):
    """The caller's free-trial state: available | active (session_ends_at, file_ids) | used (retry_after)."""
    from .auth import get_principal

    if not applies_to(get_principal(request)):
        return {"enabled": False, "state": None}
    return status_json(status_for(signals(request)))
