"""Shared e-sign plumbing: settings, owners, tokens, hashing, the audit hash chain and rate limits."""

from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import inspect
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import Principal, client_ip, get_principal
from ..config import settings
from ..db import iso, utcnow, valid_uuid
from ..models.esign import EsignAgreement, EsignAuditEntry

log = logging.getLogger("folio.esign")


class EsignSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_ESIGN_", env_file=".env", extra="ignore")

    sender_name: str = ""  # FOLIO_ESIGN_SENDER_NAME: shown as sender when accounts are disabled
    sender_email: str = ""  # FOLIO_ESIGN_SENDER_EMAIL: gets completion emails when accounts are disabled
    secret: str = ""  # FOLIO_ESIGN_SECRET: HMAC key for recipient links (else a key file in data_dir)
    consent_text: str = ""  # FOLIO_ESIGN_CONSENT_TEXT overrides the default disclosure
    seal_id: str = ""  # FOLIO_ESIGN_SEAL_ID: a stored digital ID (certificates module) used as org seal
    seal_password: str = ""  # FOLIO_ESIGN_SEAL_PASSWORD
    plus_monthly_limit: int = 5
    bulk_cap_pro: int = 100
    bulk_cap_max: int = 1000
    sweep_seconds: int = 900
    session_minutes: int = 120
    otp_minutes: int = 10
    otp_attempts: int = 5
    otp_resend_seconds: int = 30
    max_auth_failures: int = 10
    max_participants: int = 50
    max_fields: int = 500
    attachment_max_mb: int = 10
    email_attachment_max_mb: int = 10
    max_document_mb: int = 100
    link_days_after_end: int = 30


class SmsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_SMS_", env_file=".env", extra="ignore")

    webhook_url: str = ""  # FOLIO_SMS_WEBHOOK_URL: POST {to, text}
    webhook_secret: str = ""  # optional HMAC secret (X-Folio-Signature)


esign_settings = EsignSettings()
sms_settings = SmsSettings()

DEFAULT_CONSENT = (
    'Consent to do business electronically. By selecting "I agree" you consent to receive this document '
    "and related notices electronically and to sign it with an electronic signature. You agree that your "
    "electronic signature, and any initials or other marks you apply, are the legal equivalent of your "
    "handwritten signature and are as binding as a signature on paper (U.S. Electronic Signatures in Global "
    "and National Commerce Act (ESIGN) and the Uniform Electronic Transactions Act (UETA); a simple electronic "
    "signature under Regulation (EU) No 910/2014 (eIDAS)). You can ask the sender for a paper copy, and you may "
    "withdraw this consent at any time before you finish by declining to sign. To view and keep the document you "
    "need a current web browser and a PDF reader."
)


def consent_text() -> str:
    return (esign_settings.consent_text or "").strip() or DEFAULT_CONSENT


# ---- time (tests travel through time by replacing ``now``) ------------------------------------


def now() -> datetime:
    return utcnow()


# ---- errors / owners ----------------------------------------------------------------------------


def err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def owner_of(principal: Principal) -> str:
    if principal.user is not None:
        return principal.user.id
    return "local" if not settings.accounts_enabled else principal.subject


def esign_owner(principal: Principal = Depends(get_principal)) -> str:
    """Sender-side dependency: accounts on -> must be signed in; accounts off -> the local owner."""
    if settings.accounts_enabled and principal.user is None:
        raise err(401, "login_required", "Please sign in to send documents for signature.")
    return owner_of(principal)


def request_meta(request: Request) -> dict:
    return {
        "ip": client_ip(request)[:64],
        "user_agent": (request.headers.get("user-agent") or "")[:400],
    }


# ---- secrets ------------------------------------------------------------------------------------

_key_lock = threading.Lock()
_key_cache: dict[str, bytes] = {}


def _key() -> bytes:
    if esign_settings.secret:
        return hashlib.sha256(("folio-esign:" + esign_settings.secret).encode()).digest()
    path = settings.data_dir / "esign" / ".link-key"
    cache_key = str(path.resolve())
    with _key_lock:
        if cache_key in _key_cache:
            return _key_cache[cache_key]
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and len(path.read_bytes()) >= 32:
            key = path.read_bytes()[:32]
        else:
            key = secrets.token_bytes(32)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(key)
        _key_cache[cache_key] = key
        return key


def _mac(*parts: str) -> bytes:
    return hmac.new(_key(), "\x1f".join(parts).encode(), hashlib.sha256).digest()


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def new_nonce() -> str:
    return secrets.token_hex(16)


def participant_token(participant_id: str, nonce: str) -> str:
    """The recipient link token: an HMAC of (participant, nonce); recomputable for reminders, never stored."""
    return base64.urlsafe_b64encode(_mac("sign", participant_id, nonce)).rstrip(b"=").decode()


def token_hash(token: str) -> str:
    return sha256_hex(token)


TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,100}$")


def valid_token(token: str) -> bool:
    return bool(token) and bool(TOKEN_RE.match(token))


def new_session() -> str:
    return secrets.token_urlsafe(32)


def otp_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def otp_hash(ref: str, code: str) -> str:
    return _mac("otp", ref, code).hex()


def hash_secret(value: str) -> str:
    """Salted scrypt hash for access codes and web form passwords."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(value.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def check_secret(value: str, stored: str) -> bool:
    try:
        scheme, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
    except (ValueError, TypeError):
        return False
    dk = hashlib.scrypt((value or "").encode(), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
    return hmac.compare_digest(dk, expected)


def same(a: str, b: str) -> bool:
    return hmac.compare_digest((a or "").encode(), (b or "").encode())


# ---- storage --------------------------------------------------------------------------------------


def root() -> Path:
    d = (settings.data_dir / "esign").resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def owner_dir(owner: str) -> Path:
    return root() / hashlib.sha256(owner.encode("utf-8")).hexdigest()[:32]


def agreement_dir(ag: EsignAgreement) -> Path:
    aid = valid_uuid(ag.id)
    if aid is None:
        raise ValueError("bad agreement id")
    d = owner_dir(ag.owner) / aid
    d.mkdir(parents=True, exist_ok=True)
    return d


def file_key_ok(key: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{32}\.(png|bin)", key or ""))


# ---- audit chain ----------------------------------------------------------------------------------


def _canonical(entry: dict) -> str:
    return json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _entry_payload(e: EsignAuditEntry) -> dict:
    return {
        "agreement_id": e.agreement_id,
        "seq": e.seq,
        "event": e.event,
        "actor": e.actor or "",
        "email": e.email or "",
        "ip": e.ip or "",
        "user_agent": e.user_agent or "",
        "at": e.at.isoformat(timespec="microseconds") if e.at else "",
        "data": e.data or {},
    }


def chain_hash(prev: str, e: EsignAuditEntry) -> str:
    return sha256_hex((prev or "") + _canonical(_entry_payload(e)))


def audit(
    db: Session,
    ag: EsignAgreement,
    event: str,
    *,
    actor: str = "",
    email: str = "",
    ip: str = "",
    user_agent: str = "",
    data: dict | None = None,
) -> EsignAuditEntry:
    """Append one event to the agreement's hash chain (hash = sha256(prev_hash + canonical event json))."""
    e = EsignAuditEntry(
        agreement_id=ag.id,
        seq=(ag.audit_seq or 0) + 1,
        event=event[:48],
        actor=(actor or "")[:200],
        email=(email or "")[:320],
        ip=(ip or "")[:64],
        user_agent=(user_agent or "")[:400],
        at=now(),
        data=json.loads(json.dumps(data or {}, default=str)),
        prev_hash=ag.chain_head or "",
    )
    e.hash_chain = chain_hash(e.prev_hash, e)
    ag.audit_seq = e.seq
    ag.chain_head = e.hash_chain
    db.add(e)
    db.flush()
    return e


def audit_entries(db: Session, agreement_id: str) -> list[EsignAuditEntry]:
    return list(
        db.scalars(
            select(EsignAuditEntry).where(EsignAuditEntry.agreement_id == agreement_id).order_by(EsignAuditEntry.seq)
        )
    )


def verify_chain(db: Session, ag: EsignAgreement) -> dict:
    """Recompute the chain. Any edited, removed or reordered event breaks it."""
    prev = ""
    entries = audit_entries(db, ag.id)
    for i, e in enumerate(entries, start=1):
        if e.seq != i or not same(e.prev_hash, prev) or not same(e.hash_chain, chain_hash(prev, e)):
            return {"valid": False, "entries": len(entries), "broken_at": e.seq, "head": ag.chain_head}
        prev = e.hash_chain
    if not same(prev, ag.chain_head or ""):
        return {"valid": False, "entries": len(entries), "broken_at": len(entries) + 1, "head": ag.chain_head}
    return {"valid": True, "entries": len(entries), "broken_at": None, "head": ag.chain_head}


def audit_out(e: EsignAuditEntry) -> dict:
    return {
        "seq": e.seq,
        "event": e.event,
        "actor": e.actor,
        "email": e.email,
        "ip": e.ip,
        "user_agent": e.user_agent,
        "at": iso(e.at),
        "data": e.data or {},
        "hash": e.hash_chain,
    }


# ---- rate limiting (public endpoints) ---------------------------------------------------------


class RateLimiter:
    """Sliding-window limiter keyed by caller (per process; run one backend process per data dir)."""

    def __init__(self, limit: int, window_seconds: float) -> None:
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> None:
        t = time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= t - self.window:
                q.popleft()
            if len(q) >= self.limit:
                retry = max(1, int(self.window - (t - q[0])))
                raise err(
                    429, "rate_limited", "Too many requests. Please wait a moment and try again.", retry_after=retry
                )
            q.append(t)
            if len(self._hits) > 50_000:  # bound memory under a flood of distinct keys
                for k in [k for k, v in self._hits.items() if not v][:10_000]:
                    self._hits.pop(k, None)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


public_limiter = RateLimiter(240, 60)  # every public e-sign request, per IP
auth_limiter = RateLimiter(20, 600)  # code / password checks, per IP
otp_limiter = RateLimiter(8, 3600)  # one-time codes sent, per recipient


def month_start(dt: datetime) -> datetime:
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def plus_days(dt: datetime, days: float) -> datetime:
    return dt + timedelta(days=days)


def new_id() -> str:
    return str(uuid.uuid4())


# ---- per-agreement serialisation -------------------------------------------------------------------

_ag_locks: dict[str, threading.Lock] = {}
_ag_locks_guard = threading.Lock()
CONFLICT_MESSAGE = "Someone else changed this agreement at the same moment. Please try again."


def agreement_lock(key: str) -> threading.Lock:
    with _ag_locks_guard:
        lk = _ag_locks.get(key)
        if lk is None:
            if len(_ag_locks) > 4096:  # bound memory: drop locks nobody holds
                for k in [k for k, v in _ag_locks.items() if not v.locked()]:
                    _ag_locks.pop(k, None)
            lk = _ag_locks[key] = threading.Lock()
        return lk


def _lock_key(db: Session | None, kwargs: dict) -> str | None:
    aid = kwargs.get("agreement_id")
    if isinstance(aid, str) and valid_uuid(aid):
        return aid
    token = kwargs.get("token")
    if db is not None and isinstance(token, str) and valid_token(token):
        from ..models.esign import EsignParticipant

        found = db.scalar(select(EsignParticipant.agreement_id).where(EsignParticipant.token_hash == token_hash(token)))
        db.rollback()  # end the read so the endpoint sees what the previous lock holder committed
        return found
    return None


def _is_race(e: Exception) -> bool:
    from sqlalchemy.exc import IntegrityError, OperationalError

    if isinstance(e, IntegrityError):
        return True
    return isinstance(e, OperationalError) and ("locked" in str(e).lower() or "deadlock" in str(e).lower())


def serialised(fn):
    """Run state changes for one agreement one at a time; a race that still slips through (another worker
    process) is rolled back and reported as 409 instead of a server error."""

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def awrapper(*args, **kwargs):
            db = kwargs.get("db")
            try:
                return await fn(*args, **kwargs)
            except Exception as e:
                if not _is_race(e):
                    raise
                if db is not None:
                    db.rollback()
                raise err(409, "conflict", CONFLICT_MESSAGE) from None

        return awrapper

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        db = kwargs.get("db")
        key = _lock_key(db, kwargs)
        lock = agreement_lock(key) if key else None
        if lock is not None and not lock.acquire(timeout=60):
            raise err(409, "conflict", CONFLICT_MESSAGE)
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            if not _is_race(e):
                raise
            if db is not None:
                db.rollback()
            raise err(409, "conflict", CONFLICT_MESSAGE) from None
        finally:
            if lock is not None:
                lock.release()

    return wrapper
