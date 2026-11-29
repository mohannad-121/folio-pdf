"""Account-event webhooks: subscriptions that POST signed JSON when something happens in an account.

Routes (all scoped to the caller; another owner's subscription is a 404):

* ``GET    /api/developer/webhooks/events``          the event catalogue
* ``GET    /api/developer/webhooks``                 list subscriptions
* ``POST   /api/developer/webhooks``                 create ``{url, events, description?, active?}``;
  the signing secret is returned in full once
* ``GET    /api/developer/webhooks/{id}``            one subscription
* ``PATCH  /api/developer/webhooks/{id}``            change url / events / description / active
* ``DELETE /api/developer/webhooks/{id}``            remove it
* ``POST   /api/developer/webhooks/{id}/test``       send a signed ``webhook.test`` event now
* ``POST   /api/developer/webhooks/{id}/rotate-secret``  new secret (returned once)

Python API for other modules::

    from app.tools.webhooks import emit
    emit(owner, "share.viewed", {"link_id": ..., "document": ...})   # fire-and-forget, never raises

``owner`` is the library-style owner id (``principal.user.id``, or ``"local"`` when accounts are
disabled; see :func:`owner_of`). Deliveries run in a small thread pool through
:func:`app.jobs.send_webhook`, so they get the same SSRF protection (resolved and pinned public IP,
no redirects) and the ``X-Folio-Signature: sha256=<hmac>`` header keyed by the subscription
secret. Each delivery is retried with the job-webhook backoff on network errors, timeouts, 5xx,
408, 425 and 429. A subscription that fails ``FOLIO_WEBHOOKS_DISABLE_AFTER`` times in a row is
switched off.

Body: ``{"id": "evt_...", "event": "share.viewed", "created_at": "...Z", "data": {...}}``.
Headers: ``X-Folio-Event``, ``X-Folio-Delivery`` (the event id), ``X-Folio-Timestamp``,
``X-Folio-Webhook-Id``, ``X-Folio-Signature`` (``sha256=<hmac(body)>``) and
``X-Folio-Signature-V2`` (``t=<timestamp>,v1=<hmac("<timestamp>.<body>")>``, which also covers the
timestamp; verify this one to reject replays).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import unicodedata
import uuid
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import jobs as jobs_mod
from .. import netsafety
from ..auth import Principal, get_principal
from ..config import settings
from ..db import get_db, iso, session_scope, utcnow
from ..models.webhooks import WebhookSubscription

log = logging.getLogger("folio.webhooks")


class WebhooksSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_WEBHOOKS_", env_file=".env", extra="ignore")

    max_subscriptions: int = 25
    tests_per_minute: int = 10
    disable_after: int = 50
    workers: int = 16
    # Attempts in flight per subscription, and how many more may wait behind them.
    per_endpoint_concurrency: int = 2
    per_endpoint_queue: int = 1000


webhooks_settings = WebhooksSettings()

router = APIRouter(prefix="/api/developer", tags=["developer"])

# ---- plan gating ------------------------------------------------------------------------------

TOOL_TIERS: dict[str, str] = {"webhooks": "pro"}
TOOL_LABELS: dict[str, str] = {"webhooks": "Account event webhooks"}
_P = "/api/developer/webhooks"
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", _P): "webhooks",
    ("PATCH", _P + "/{sub_id}"): "webhooks",
    ("DELETE", _P + "/{sub_id}"): "webhooks",
    ("POST", _P + "/{sub_id}/test"): "webhooks",
    ("POST", _P + "/{sub_id}/rotate-secret"): "webhooks",
}
NON_TASK_TOOLS: set[str] = {"webhooks"}
FEATURES: dict[str, list[str]] = {
    "pro": ["Account event webhooks: share views, form responses, library changes and e-sign status"],
}

# ---- events -----------------------------------------------------------------------------------

EVENTS: dict[str, str] = {
    "share.viewed": "A share link was opened",
    "share.downloaded": "A shared document was downloaded",
    "share.commented": "Someone commented on a shared document",
    "share.link.created": "A share link was created",
    "share.link.revoked": "A share link was revoked",
    "form.response.received": "A distributed form received a response",
    "library.document.created": "A document was added to the library",
    "library.document.versioned": "A new version of a library document was saved",
    "library.document.deleted": "A library document was moved to the trash or deleted",
    "watch.run.completed": "A watched-folder or saved action run finished",
    "esign.envelope.sent": "An e-sign request was sent",
    "esign.envelope.viewed": "A signer opened an e-sign request",
    "esign.recipient.signed": "A signer completed their part",
    "esign.envelope.completed": "Everyone signed; the final document is ready",
    "esign.envelope.declined": "A signer declined",
    "esign.envelope.voided": "The sender cancelled the request",
    "esign.envelope.expired": "The request expired",
}
TEST_EVENT = "webhook.test"
SECRET_PREFIX = "whsec_"
# Also signs X-Folio-Timestamp (``t=<ts>,v1=<hmac("<ts>.<body>")>``), so receivers can reject
# replays; X-Folio-Signature (body only) stays for existing integrations.
SIGNATURE_V2_HEADER = "X-Folio-Signature-V2"


def _known_prefixes() -> set[str]:
    out: set[str] = set()
    for name in EVENTS:
        parts = name.split(".")
        for i in range(1, len(parts)):
            out.add(".".join(parts[:i]))
    return out


def valid_pattern(p: str) -> bool:
    if p == "*" or p in EVENTS:
        return True
    return p.endswith(".*") and p[:-2] in _known_prefixes()


def matches(pattern: str, event: str) -> bool:
    """``*`` matches everything, ``esign.*`` every event under ``esign.``, otherwise exact."""
    if pattern == "*" or pattern == event:
        return True
    return pattern.endswith(".*") and event.startswith(pattern[:-1])


# ---- owners -----------------------------------------------------------------------------------


def owner_of(principal: Principal) -> str:
    if principal.user is not None:
        return principal.user.id
    return "local" if not settings.accounts_enabled else principal.subject


def webhook_owner(principal: Principal = Depends(get_principal)) -> str:
    """Signed-in user (401 otherwise) when accounts are on; the one local owner when they are off."""
    if settings.accounts_enabled and principal.user is None:
        raise _err(401, "login_required", "Please sign in to manage webhooks.")
    return owner_of(principal)


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


# ---- schemas ----------------------------------------------------------------------------------


class SubscriptionIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    events: list[str] = Field(min_length=1, max_length=50)
    description: str = Field(default="", max_length=200)
    active: bool = True


class SubscriptionPatch(BaseModel):
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    events: list[str] | None = Field(default=None, min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=200)
    active: bool | None = None


def _preview(secret: str) -> str:
    return secret[: len(SECRET_PREFIX) + 4] + "…" + secret[-4:]


def sub_out(row: WebhookSubscription, reveal: bool = False) -> dict:
    return {
        "id": row.id,
        "url": row.url,
        "description": row.description or "",
        "events": list(row.events or []),
        "active": bool(row.active),
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
        "last_status": row.last_status,
        "last_delivery_at": iso(row.last_delivery_at),
        "failure_count": int(row.failure_count or 0),
        "secret_preview": _preview(row.secret),
        "secret": row.secret if reveal else None,
    }


def _clean_events(events: list[str]) -> list[str]:
    out: list[str] = []
    for raw in events:
        e = (raw or "").strip()
        if not valid_pattern(e):
            raise _err(400, "invalid_event", f"Unknown event: {e[:80]!r}. GET {_P}/events lists them.")
        if e not in out:
            out.append(e)
    return out


def _check_url(raw: str) -> str:
    url = raw.strip()
    try:
        netsafety.check_url(url, resolve=lambda h: jobs_mod._resolve_host(h))
    except netsafety.UnsafeURL as e:
        raise _err(400, "invalid_url", f"Webhook URL refused: {e}") from e
    return url


def _clean_description(raw: str) -> str:
    """Drop control and format characters (bidi overrides, zero-width marks); collapse whitespace."""
    kept = "".join(ch for ch in raw if ch in "\t\n\r" or unicodedata.category(ch)[0] != "C")
    return " ".join(kept.split())[:200]


def _get(db: Session, owner: str, sub_id: str) -> WebhookSubscription:
    row = db.get(WebhookSubscription, sub_id) if len(sub_id) <= 36 else None
    if row is None or row.owner != owner:
        raise _err(404, "not_found", "Webhook not found.")
    return row


# ---- delivery ---------------------------------------------------------------------------------
#
# Every (subscription, attempt) is its own short pool task: a retry is scheduled on a timer instead
# of sleeping in a worker, and each subscription has at most ``per_endpoint_concurrency`` attempts in
# flight (the rest wait in that subscription's bounded queue). A slow or failing endpoint therefore
# ties up at most that many workers for at most WEBHOOK_TIMEOUT each, and never delays the events of
# other subscriptions or owners.

_pool = ThreadPoolExecutor(max_workers=max(1, webhooks_settings.workers), thread_name_prefix="folio-events")
# Tests replace this with ``lambda fn: fn()`` to deliver synchronously.
_dispatch: Callable[[Callable[[], None]], object] = _pool.submit
_sleep: Callable[[float], None] = time.sleep


def _timer(delay: float, fn: Callable[[], None]) -> None:
    t = threading.Timer(max(0.0, delay), fn)
    t.daemon = True
    t.start()


# Runs ``fn`` after ``delay`` seconds without holding a worker. Tests replace it to run inline.
_schedule: Callable[[float, Callable[[], None]], None] = _timer


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _payload(event: str, data: dict) -> tuple[str, bytes]:
    evt_id = "evt_" + uuid.uuid4().hex
    body = {"id": evt_id, "event": event, "created_at": _now_iso(), "data": data}
    return evt_id, json.dumps(body, separators=(",", ":"), default=str).encode()


def sign_v2(secret: str, timestamp: str, body: bytes) -> str:
    """``t=<unix>,v1=<hex hmac-sha256 of "<t>.<body>">``: binds the timestamp so it cannot be replayed."""
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={mac}"


class _Delivery:
    __slots__ = ("sub_id", "url", "secret", "event", "evt_id", "raw", "attempt", "retries")

    def __init__(self, sub_id: str, url: str, secret: str, event: str, data: dict, retries: int | None):
        self.sub_id, self.url, self.secret, self.event = sub_id, url, secret, event
        self.evt_id, self.raw = _payload(event, data)
        self.attempt = 0
        self.retries = jobs_mod.WEBHOOK_RETRIES if retries is None else max(0, retries)


def _attempt(d: _Delivery) -> dict:
    d.attempt += 1
    ts = str(int(time.time()))
    headers = {
        "X-Folio-Event": d.event,
        "X-Folio-Delivery": d.evt_id,
        "X-Folio-Timestamp": ts,
        "X-Folio-Webhook-Id": d.sub_id,
        SIGNATURE_V2_HEADER: sign_v2(d.secret, ts, d.raw),
    }
    try:
        return jobs_mod.send_webhook(d.url, d.raw, d.secret, headers)
    except Exception as e:  # noqa: BLE001 - send_webhook never raises, but be defensive
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "retryable": False, "status_code": None}


def _backoff(attempt: int) -> float:
    backoff = jobs_mod.WEBHOOK_BACKOFF
    return float(backoff[min(attempt - 1, len(backoff) - 1)]) if backoff else 1.0


def _status(d: _Delivery, rec: dict) -> dict:
    return {
        "event": d.event,
        "delivery": d.evt_id,
        "ok": bool(rec.get("ok")),
        "status_code": rec.get("status_code"),
        "error": rec.get("error"),
        "attempts": d.attempt,
        "at": _now_iso(),
    }


def _finish(d: _Delivery, rec: dict) -> dict:
    status = _status(d, rec)
    _record(d.sub_id, status)
    return status


def _done(d: _Delivery, rec: dict) -> bool:
    return bool(rec.get("ok")) or not rec.get("retryable") or d.attempt > d.retries


def deliver(sub_id: str, url: str, secret: str, event: str, data: dict, *, retries: int | None = None) -> dict:
    """Send one event to one endpoint now, in the calling thread (the test button). Never raises."""
    d = _Delivery(sub_id, url, secret, event, data, retries)
    while True:
        rec = _attempt(d)
        if _done(d, rec):
            return _finish(d, rec)
        _sleep(_backoff(d.attempt))


_q_lock = threading.Lock()
_queues: dict[str, deque[_Delivery]] = {}
_inflight: dict[str, int] = {}


def _enqueue(d: _Delivery) -> None:
    """Run ``d`` now if its subscription has a free slot, else park it in that subscription's queue."""
    with _q_lock:
        if _inflight.get(d.sub_id, 0) < max(1, webhooks_settings.per_endpoint_concurrency):
            _inflight[d.sub_id] = _inflight.get(d.sub_id, 0) + 1
            action = "run"
        else:
            q = _queues.setdefault(d.sub_id, deque())
            if len(q) >= webhooks_settings.per_endpoint_queue:
                action = "drop"
            else:
                q.append(d)
                action = "wait"
    if action == "drop":
        log.warning("Webhook %s queue is full: dropped %s %s", d.sub_id, d.event, d.evt_id)
        _finish(d, {"ok": False, "error": "Dropped: too many pending deliveries for this endpoint"})
    elif action == "run":
        _submit(d)


def _submit(d: _Delivery) -> None:
    try:
        _dispatch(lambda: _run(d))
    except Exception:  # noqa: BLE001 - pool shut down: free the slot so nothing is stuck
        log.exception("Could not dispatch webhook delivery %s", d.evt_id)
        _release(d.sub_id)


def _release(sub_id: str) -> None:
    with _q_lock:
        q = _queues.get(sub_id)
        nxt = q.popleft() if q else None
        if q is not None and not q:
            _queues.pop(sub_id, None)
        if nxt is None:
            left = _inflight.get(sub_id, 1) - 1
            if left > 0:
                _inflight[sub_id] = left
            else:
                _inflight.pop(sub_id, None)
    if nxt is not None:
        _submit(nxt)


def _run(d: _Delivery) -> None:
    """One attempt; a retry is re-queued after the backoff on a timer (the worker is freed now)."""
    retry = False
    try:
        rec = _attempt(d)
        if _done(d, rec):
            _finish(d, rec)
        else:
            retry = True
    except Exception:  # noqa: BLE001
        log.exception("Webhook delivery %s failed", d.evt_id)
    finally:
        _release(d.sub_id)
    if retry:
        try:
            _schedule(_backoff(d.attempt), lambda: _enqueue(d))
        except Exception:  # noqa: BLE001
            log.exception("Could not schedule a retry of webhook delivery %s", d.evt_id)


def _record(sub_id: str, status: dict) -> None:
    try:
        with session_scope() as s:
            row = s.get(WebhookSubscription, sub_id)
            if row is None:
                return
            row.last_status = status
            row.last_delivery_at = utcnow()
            if status["ok"]:
                row.failure_count = 0
            elif status["event"] != TEST_EVENT:
                row.failure_count = int(row.failure_count or 0) + 1
                if row.failure_count >= webhooks_settings.disable_after:
                    row.active = False
                    log.warning("Webhook %s disabled after %d failed deliveries", sub_id, row.failure_count)
    except Exception:  # noqa: BLE001
        log.exception("Could not record the delivery status of webhook %s", sub_id)


def _deliver_all(owner: str, event: str, data: dict) -> None:
    try:
        with session_scope() as s:
            rows = s.scalars(
                select(WebhookSubscription).where(
                    WebhookSubscription.owner == owner, WebhookSubscription.active.is_(True)
                )
            ).all()
            targets = [(r.id, r.url, r.secret) for r in rows if any(matches(p, event) for p in (r.events or []))]
    except Exception:  # noqa: BLE001 - a missing table must never break the caller
        log.exception("Could not load webhook subscriptions for %s", owner)
        return
    for sub_id, url, secret in targets:
        _enqueue(_Delivery(sub_id, url, secret, event, data, None))


def emit(owner: str, event: str, data: dict) -> None:
    """Fire-and-forget: deliver ``event`` to every matching subscription of ``owner``. Never raises."""
    try:
        if not owner or not isinstance(event, str) or not event:
            return
        payload = dict(data or {})
        _dispatch(lambda: _deliver_all(owner, event, payload))
    except Exception:  # noqa: BLE001
        log.exception("Could not queue webhook event %s", event)


# ---- test rate limit --------------------------------------------------------------------------

_test_lock = threading.Lock()
_test_hits: dict[str, list[float]] = {}


def _limit_tests(owner: str) -> None:
    now = time.monotonic()
    with _test_lock:
        hits = [t for t in _test_hits.get(owner, []) if now - t < 60]
        if len(hits) >= webhooks_settings.tests_per_minute:
            raise HTTPException(
                status_code=429,
                detail={"code": "rate_limited", "message": "Too many test deliveries. Try again in a minute."},
                headers={"Retry-After": "60"},
            )
        hits.append(now)
        _test_hits[owner] = hits


# ---- routes -----------------------------------------------------------------------------------


@router.get("/webhooks/events")
def list_events():
    return [{"name": k, "description": v} for k, v in EVENTS.items()]


@router.get("/webhooks")
def list_subscriptions(owner: str = Depends(webhook_owner), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(WebhookSubscription).where(WebhookSubscription.owner == owner).order_by(WebhookSubscription.created_at)
    ).all()
    return [sub_out(r) for r in rows]


@router.post("/webhooks", status_code=201)
def create_subscription(body: SubscriptionIn, owner: str = Depends(webhook_owner), db: Session = Depends(get_db)):
    events = _clean_events(body.events)
    url = _check_url(body.url)
    count = db.scalar(select(func.count()).select_from(WebhookSubscription).where(WebhookSubscription.owner == owner))
    if int(count or 0) >= webhooks_settings.max_subscriptions:
        raise _err(409, "too_many", f"You can have at most {webhooks_settings.max_subscriptions} webhooks.")
    row = WebhookSubscription(
        id=str(uuid.uuid4()),
        owner=owner,
        url=url,
        description=_clean_description(body.description),
        events=events,
        secret=SECRET_PREFIX + secrets.token_urlsafe(32),
        active=body.active,
        failure_count=0,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return sub_out(row, reveal=True)


@router.get("/webhooks/{sub_id}")
def get_subscription(sub_id: str, owner: str = Depends(webhook_owner), db: Session = Depends(get_db)):
    return sub_out(_get(db, owner, sub_id))


@router.patch("/webhooks/{sub_id}")
def patch_subscription(
    sub_id: str, body: SubscriptionPatch, owner: str = Depends(webhook_owner), db: Session = Depends(get_db)
):
    row = _get(db, owner, sub_id)
    if body.url is not None:
        row.url = _check_url(body.url)
    if body.events is not None:
        row.events = _clean_events(body.events)
    if body.description is not None:
        row.description = _clean_description(body.description)
    if body.active is not None:
        row.active = body.active
        if body.active:
            row.failure_count = 0
    db.commit()
    db.refresh(row)
    return sub_out(row)


@router.delete("/webhooks/{sub_id}", status_code=204)
def delete_subscription(sub_id: str, owner: str = Depends(webhook_owner), db: Session = Depends(get_db)):
    row = _get(db, owner, sub_id)
    db.delete(row)
    db.commit()
    return Response(status_code=204)


@router.post("/webhooks/{sub_id}/rotate-secret")
def rotate_secret(sub_id: str, owner: str = Depends(webhook_owner), db: Session = Depends(get_db)):
    row = _get(db, owner, sub_id)
    row.secret = SECRET_PREFIX + secrets.token_urlsafe(32)
    db.commit()
    db.refresh(row)
    return sub_out(row, reveal=True)


@router.post("/webhooks/{sub_id}/test")
def test_subscription(sub_id: str, owner: str = Depends(webhook_owner), db: Session = Depends(get_db)):
    row = _get(db, owner, sub_id)
    _limit_tests(owner)
    sid, url, secret = row.id, row.url, row.secret
    db.close()
    return deliver(
        sid,
        url,
        secret,
        TEST_EVENT,
        {"message": "This is a test delivery from AM PDF Editor", "subscription_id": sid},
        retries=0,
    )
