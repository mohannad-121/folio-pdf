"""Paid plans in the desktop app: entitlements signed by the hosted server.

The desktop app runs its own copy of this backend on 127.0.0.1 and uses the same AM PDF Editor
account as the website. Two halves live here:

* **Hosted server** (``FOLIO_ENTITLEMENT_SIGNING_KEY`` set): ``GET /api/auth/entitlement`` takes the
  user's Supabase access token and answers ``{tier, plan_status, expires_at, token}``. ``token`` is
  a JWT signed with Ed25519 (``EdDSA``) over the user id, the effective tier (own plan, trial or
  team seat, exactly what the website enforces) and an expiry ``FOLIO_ENTITLEMENT_TTL_DAYS`` ahead.
* **Desktop engine** (``FOLIO_ENTITLEMENT_URL`` set, see ``settings.desktop_plans``): billing and
  gating are on. A request with a Supabase bearer token is resolved to the signed-in account; the
  engine forwards that token to the hosted endpoint (at most every
  ``FOLIO_ENTITLEMENT_REFRESH_SECONDS``), verifies the answer with the shipped public key
  (``FOLIO_ENTITLEMENT_PUBLIC_KEY``) and caches it in ``<data dir>/desktop-entitlement.json``. The
  tier of a request is the tier of a *valid* cached entitlement whose subject is that account;
  anything else (signed out, never checked, expired, tampered, signed by another key) is Free. The
  engine never needs the Supabase secret key nor the hosted database, and local data stays local.

Threat model. The goal is "not trivially bypassable", not DRM; the user owns the machine.
- Editing the cache file cannot raise the tier: only tokens that verify against the Ed25519 public
  key count, and only the hosted server holds the private key. The desktop ships the public key only.
- Pointing ``FOLIO_ENTITLEMENT_URL`` at a fake server does not help either: its answers must still
  verify against the shipped public key.
- A token is bound to one account (``sub``) and expires (7 days by default), so the offline grace
  period is bounded and a copied cache only unlocks that account, on top of having its session.
- Not covered: patching the shipped code or replacing the public key in the installed app, and
  winding the system clock back to stretch the offline window. Those need a modified install and
  are accepted risks of any client-side check.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from . import plans
from .config import settings
from .db import iso, valid_uuid

log = logging.getLogger("folio.desktop_plan")

ALGORITHM = "EdDSA"
ISSUER = "am-pdf-editor"
AUDIENCE = "am-pdf-editor-desktop"
CACHE_FILE = "desktop-entitlement.json"
# The hosted API may be asleep (free hosting plans spin down when idle and need up to ~60 s to wake),
# so the read timeout is generous; the engine also wakes it at start-up (warm_up()).
FETCH_TIMEOUT = httpx.Timeout(75.0, connect=15.0)
RETRY_AFTER_FAILURE_SECONDS = 20  # offline: don't retry the hosted server on every request
FORCED_REFRESH_MIN_SECONDS = 5  # "Refresh plan" / window focus spam
LEEWAY_SECONDS = 60


class EntitlementError(Exception):
    """A token that must not be trusted (bad signature, expired, wrong account...)."""


class EntitlementUnavailable(Exception):
    """The hosted server cannot sign entitlements (no signing key configured)."""


class EntitlementOffline(Exception):
    """The hosted server could not be reached or answered with an error."""


class EntitlementRejected(Exception):
    """The hosted server says the session is not valid (401/403)."""


# ---- keys ------------------------------------------------------------------------------------


def _key_bytes(raw: str) -> bytes:
    # Tolerate a pasted trailing comment ("<key>   # note") and surrounding whitespace/quotes.
    raw = raw.split("#", 1)[0].strip().strip("\"'")
    text = "".join(raw.split())
    if len(text) == 64:  # hex of 32 bytes (also valid base64, so try it first)
        try:
            return bytes.fromhex(text)
        except ValueError:
            pass
    padded = text + "=" * (-len(text) % 4)
    for alt in (None, b"-_"):
        try:
            return base64.b64decode(padded, altchars=alt, validate=True)
        except (binascii.Error, ValueError):
            continue
    raise ValueError("not base64, hex or PEM")


def _pem(raw: str) -> bytes | None:
    text = raw.strip()
    if not text.startswith("-----BEGIN"):
        return None
    return text.replace("\\n", "\n").encode()  # env vars often carry PEM with literal \n


@lru_cache(maxsize=4)
def load_private_key(raw: str) -> Ed25519PrivateKey:
    pem = _pem(raw)
    key = (
        serialization.load_pem_private_key(pem, password=None)
        if pem
        else Ed25519PrivateKey.from_private_bytes(_key_bytes(raw))
    )
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("not an Ed25519 private key")
    return key


@lru_cache(maxsize=4)
def load_public_key(raw: str) -> Ed25519PublicKey:
    pem = _pem(raw)
    key = serialization.load_pem_public_key(pem) if pem else Ed25519PublicKey.from_public_bytes(_key_bytes(raw))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("not an Ed25519 public key")
    return key


def public_key_b64(key: Ed25519PublicKey) -> str:
    return base64.b64encode(key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


def generate_key_pair() -> tuple[str, str]:
    """(private, public) as base64 of the raw 32-byte keys."""
    key = Ed25519PrivateKey.generate()
    priv = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    return base64.b64encode(priv).decode(), public_key_b64(key.public_key())


def _signing_key() -> Ed25519PrivateKey:
    raw = settings.entitlement_signing_key
    if not raw.strip():
        raise EntitlementUnavailable("FOLIO_ENTITLEMENT_SIGNING_KEY is not set on this server")
    try:
        return load_private_key(raw)
    except ValueError as e:
        log.error("FOLIO_ENTITLEMENT_SIGNING_KEY is not a usable Ed25519 private key: %s", e)
        raise EntitlementUnavailable("FOLIO_ENTITLEMENT_SIGNING_KEY is not a valid Ed25519 private key") from e


def _verify_key() -> Ed25519PublicKey:
    raw = settings.entitlement_public_key
    if not raw.strip():
        raise EntitlementError("FOLIO_ENTITLEMENT_PUBLIC_KEY is not set")
    try:
        return load_public_key(raw)
    except ValueError as e:
        raise EntitlementError("FOLIO_ENTITLEMENT_PUBLIC_KEY is not a valid Ed25519 public key") from e


# ---- hosted: signing -------------------------------------------------------------------------


def sign_entitlement(user: Any, tier: str, *, now: float | None = None, ttl_seconds: int | None = None) -> dict:
    """Sign ``tier`` for ``user`` (a ``db.User``). Raises ``EntitlementUnavailable``."""
    key = _signing_key()
    issued = int(now if now is not None else time.time())
    ttl = ttl_seconds if ttl_seconds is not None else max(1, settings.entitlement_ttl_days) * 86400
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": user.id,
        "tier": tier if tier in plans.TIERS else "free",
        "email": user.email,
        "name": user.name,
        "plan_status": user.plan_status,
        "plan_interval": user.plan_interval,
        "trial_ends_at": iso(user.trial_ends_at),
        "current_period_end": iso(user.current_period_end),
        "cancel_at": iso(user.cancel_at),
        "trial_used": bool(user.trial_used),
        "iat": issued,
        "exp": issued + ttl,
        "jti": secrets.token_hex(8),
    }
    token = jwt.encode(claims, key, algorithm=ALGORITHM)
    return {
        "user_id": user.id,
        "tier": claims["tier"],
        "plan_status": user.plan_status,
        "issued_at": _iso_ts(issued),
        "expires_at": _iso_ts(issued + ttl),
        "token": token,
    }


def _iso_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


# ---- desktop: verification -------------------------------------------------------------------


@dataclass
class Entitlement:
    user_id: str
    tier: str
    issued_at: int
    expires_at: int
    token: str
    claims: dict = field(default_factory=dict)

    @property
    def plan_status(self) -> str | None:
        return self.claims.get("plan_status")


def verify_entitlement(token: str, *, user_id: str | None = None) -> Entitlement:
    """Check signature, issuer, audience, expiry and (optionally) the account against the configured
    public key. Raises ``EntitlementError``."""
    return _verify(token, _verify_key(), user_id)


def verify_entitlement_with(token: str, public_key: str, *, user_id: str | None = None) -> Entitlement:
    """``verify_entitlement`` with an explicit public key (base64 raw or PEM)."""
    try:
        key = load_public_key(public_key)
    except ValueError as e:
        raise EntitlementError("not a valid Ed25519 public key") from e
    return _verify(token, key, user_id)


def _verify(token: str, key: Ed25519PublicKey, user_id: str | None) -> Entitlement:
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            issuer=ISSUER,
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError as e:
        raise EntitlementError(str(e)) from e
    sub = valid_uuid(claims.get("sub"))
    if sub is None:
        raise EntitlementError("entitlement has no valid subject")
    if user_id is not None and sub != user_id:
        raise EntitlementError("entitlement belongs to another account")
    tier = claims.get("tier")
    if tier not in plans.TIERS:
        raise EntitlementError(f"unknown tier {tier!r}")
    return Entitlement(sub, tier, int(claims["iat"]), int(claims["exp"]), token, claims)


# ---- desktop: on-disk cache ------------------------------------------------------------------
#
# {"active": "<user id>", "accounts": {"<user id>": {"token": "<jwt>", "checked_at": 1700000000.0}}}
# Only ``token`` is trusted (re-verified on every read); ``checked_at`` only schedules refreshes.

_lock = threading.RLock()
_fetch_lock = threading.Lock()
_last_attempt: dict[str, float] = {}
_last_error: dict[str, str] = {}

# Tests inject an ``httpx.MockTransport`` here.
_transport: httpx.BaseTransport | None = None


def cache_path() -> Path:
    return settings.data_dir / CACHE_FILE


def _read() -> dict:
    try:
        data = json.loads(cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    path = cache_path()
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        log.warning("Could not save the plan cache: %s", e)


def _accounts(data: dict) -> dict:
    acc = data.get("accounts")
    return acc if isinstance(acc, dict) else {}


def cached_entry(user_id: str) -> tuple[Entitlement | None, float]:
    """The cached, still valid entitlement of ``user_id`` and when it was last checked (0 = never)."""
    with _lock:
        entry = _accounts(_read()).get(user_id)
    if not isinstance(entry, dict) or not isinstance(entry.get("token"), str):
        return None, 0.0
    checked = entry.get("checked_at")
    checked_at = float(checked) if isinstance(checked, int | float) else 0.0
    try:
        return verify_entitlement(entry["token"], user_id=user_id), checked_at
    except EntitlementError as e:
        log.info("Ignoring the cached plan of %s: %s", user_id, e)
        return None, checked_at


def store(ent: Entitlement, *, checked_at: float | None = None) -> None:
    with _lock:
        data = _read()
        accounts = _accounts(data)
        accounts[ent.user_id] = {
            "token": ent.token,
            "checked_at": checked_at if checked_at is not None else time.time(),
        }
        data["accounts"] = accounts
        data["active"] = ent.user_id
        _write(data)


def forget(user_id: str) -> None:
    with _lock:
        data = _read()
        accounts = _accounts(data)
        accounts.pop(user_id, None)
        data["accounts"] = accounts
        if data.get("active") == user_id:
            data.pop("active", None)
        _write(data)
        _last_error.pop(user_id, None)


def mark_active(user_id: str) -> None:
    with _lock:
        data = _read()
        if data.get("active") != user_id and user_id in _accounts(data):
            data["active"] = user_id
            _write(data)


def active_tier() -> str:
    """Tier of the account last used on this machine (for owner-level limits of the ``local`` owner)."""
    uid = _read().get("active")
    if not isinstance(uid, str):
        return "free"
    ent, _ = cached_entry(uid)
    return ent.tier if ent else "free"


def reset() -> None:
    """Tests: drop the in-memory throttles."""
    with _lock:
        _last_attempt.clear()
        _last_error.clear()


# ---- desktop: talking to the hosted server ----------------------------------------------------


def fetch_token(access_token: str) -> str:
    """Ask the hosted server for a signed entitlement with the user's own Supabase token."""
    base = settings.entitlement_url.strip().rstrip("/")
    try:
        with httpx.Client(timeout=FETCH_TIMEOUT, transport=_transport) as client:
            resp = client.get(
                f"{base}/api/auth/entitlement",
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
    except httpx.HTTPError as e:
        raise EntitlementOffline(f"could not reach {base}: {e}") from e
    if resp.status_code in (401, 403):
        raise EntitlementRejected(f"{resp.status_code}: {resp.text[:200]}")
    if resp.status_code >= 400:
        raise EntitlementOffline(f"{base} answered {resp.status_code}: {resp.text[:200]}")
    try:
        token = resp.json().get("token")
    except (ValueError, AttributeError) as e:
        raise EntitlementOffline("the plan server sent an unreadable answer") from e
    if not isinstance(token, str) or not token:
        raise EntitlementOffline("the plan server sent no token")
    return token


def warm_up() -> None:
    """Wake the hosted API (it may be asleep) as soon as the desktop engine starts, so the first plan
    check after sign-in answers quickly. Best effort: errors are ignored."""
    base = settings.entitlement_url.strip().rstrip("/")
    if not base:
        return
    try:
        with httpx.Client(timeout=httpx.Timeout(90.0, connect=15.0), transport=_transport) as client:
            client.get(f"{base}/api/health")
    except httpx.HTTPError:
        pass


def entitlement_for(user_id: str, access_token: str | None, *, force: bool = False) -> Entitlement | None:
    """The valid entitlement of ``user_id``: refreshed from the hosted server when it is stale (and
    ``access_token`` is known to be valid), else the cached one; None = Free."""
    cached, checked_at = cached_entry(user_id)
    if not access_token:
        return cached
    now = time.time()
    stale = cached is None or now - checked_at >= max(30, settings.entitlement_refresh_seconds)
    if not (stale or force):
        mark_active(user_id)
        return cached
    with _fetch_lock:
        # Another request may have refreshed it while we waited.
        cached, checked_at = cached_entry(user_id)
        now = time.time()
        if cached is not None and not force and now - checked_at < max(30, settings.entitlement_refresh_seconds):
            return cached
        # Throttles: automatic retries once a minute while offline; "Refresh plan" / window focus
        # at most every few seconds (tracked separately so an explicit refresh is never swallowed).
        slot = f"{user_id}:forced" if force else user_id
        gap = FORCED_REFRESH_MIN_SECONDS if force else RETRY_AFTER_FAILURE_SECONDS
        if now - _last_attempt.get(slot, 0.0) < gap:
            return cached
        _last_attempt[slot] = now
        _last_attempt[user_id] = now
        try:
            ent = verify_entitlement(fetch_token(access_token), user_id=user_id)
        except EntitlementRejected as e:
            log.info("The plan server rejected the session of %s: %s", user_id, e)
            forget(user_id)
            _last_error[user_id] = "rejected"
            return None
        except EntitlementOffline as e:
            log.info("Plan check failed (using the cached plan): %s", e)
            _last_error[user_id] = "offline"
            return cached
        except EntitlementError as e:
            log.warning("The plan server sent an entitlement that does not verify: %s", e)
            _last_error[user_id] = "invalid"
            return cached
        _last_error.pop(user_id, None)
        store(ent, checked_at=now)
        return ent


def status(user_id: str | None, ent: Entitlement | None) -> dict:
    """What /api/auth/me reports about the desktop plan (for the "Refresh plan" UI)."""
    checked_at = None
    if user_id:
        _, ts = cached_entry(user_id)
        checked_at = _iso_ts(ts) if ts else None
    return {
        "web_url": settings.hosted_web_url.strip().rstrip("/"),
        "verified": ent is not None,
        "checked_at": checked_at,
        "expires_at": _iso_ts(ent.expires_at) if ent else None,
        "last_error": _last_error.get(user_id) if user_id else None,
        "configured": bool(settings.entitlement_public_key.strip()),
    }


def unverified_claims(token: str) -> dict | None:
    """Claims of a Supabase token we cannot verify right now (offline / expired). Only used to find
    the account whose *signed* cached entitlement applies; never trusted for the tier itself."""
    try:
        claims = jwt.decode(token, options={"verify_signature": False, "verify_exp": False, "verify_aud": False})
    except jwt.PyJWTError:
        return None
    return claims if isinstance(claims, dict) else None


if __name__ == "__main__":  # python -m app.desktop_plan  -> a fresh key pair
    private, public = generate_key_pair()
    print("# Hosted server only (keep secret): set on the API host")
    print(f"FOLIO_ENTITLEMENT_SIGNING_KEY={private}")
    print("# Public: desktop/src/hosted-config.json -> entitlementPublicKey")
    print(f"FOLIO_ENTITLEMENT_PUBLIC_KEY={public}")
