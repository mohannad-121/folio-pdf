"""Developer platform: webhook signing secret, a signed test delivery and API facts for /developers.

* ``GET  /api/developer/info`` - webhook contract (header names, retries, timeout), file TTL and
  whether API keys / a server-wide webhook secret exist. Public: the /developers page reads it.
* ``GET  /api/developer/webhook-secret`` - whether the caller has a secret (masked preview).
* ``PUT  /api/developer/webhook-secret`` - set ``{"secret": "..."}`` or ``{"generate": true}``;
  the full secret is returned once in the response.
* ``DELETE /api/developer/webhook-secret`` - remove it (deliveries fall back to
  ``FOLIO_WEBHOOK_SECRET``, or go unsigned).
* ``POST /api/developer/webhook-test`` - send one signed ``job.test`` event to ``{"url"}`` with the
  same SSRF rules as real job webhooks, and report the attempt.

Secrets are stored per owner (the principal subject) in ``app.models.webhooks``; they are used by
:func:`app.jobs.capture_callback` when a job request has a ``callback_url`` but no
``callback_secret``.
"""

from __future__ import annotations

import json
import secrets
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import jobs as jobs_mod
from ..auth import Principal, get_principal
from ..config import settings
from ..db import session_scope
from ..models.webhooks import WebhookSecret

router = APIRouter(prefix="/api/developer", tags=["developer"])

SECRET_PREFIX = "whsec_"


def _owner(principal: Principal = Depends(get_principal)) -> str:
    """Signed-in user when accounts are on; the caller's subject on a self-hosted server."""
    if settings.accounts_enabled and principal.user is None:
        raise HTTPException(
            status_code=401, detail={"code": "login_required", "message": "Please sign in to continue."}
        )
    return principal.subject


def _preview(secret: str) -> str:
    return secret[: len(SECRET_PREFIX) + 4] + "…" + secret[-4:] if len(secret) > 14 else "…" + secret[-2:]


def _secret_out(row: WebhookSecret | None, reveal: bool = False) -> dict:
    if row is None:
        return {"configured": False, "preview": None, "updated_at": None, "secret": None}
    return {
        "configured": True,
        "preview": _preview(row.secret),
        "updated_at": row.updated_at.isoformat(timespec="seconds") + "Z" if row.updated_at else None,
        "secret": row.secret if reveal else None,
    }


class WebhookSecretIn(BaseModel):
    secret: str | None = Field(default=None, min_length=16, max_length=200)
    generate: bool = False


class WebhookTestIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    # Optional override; defaults to the stored secret, then FOLIO_WEBHOOK_SECRET.
    secret: str | None = Field(default=None, max_length=200)


@router.get("/info")
def info():
    return {
        "webhooks": {
            "signature_header": jobs_mod.SIGNATURE_HEADER,
            "signature_format": "sha256=<hex HMAC-SHA256 of the raw request body>",
            "event_header": "X-Folio-Event",
            "events": ["job.done", "job.error", "job.test"],
            "headers": ["X-Folio-Event", "X-Folio-Job-Id", "X-Folio-Delivery", "X-Folio-Timestamp"],
            "retries": jobs_mod.WEBHOOK_RETRIES,
            "backoff_seconds": list(jobs_mod.WEBHOOK_BACKOFF),
            "timeout_seconds": jobs_mod.WEBHOOK_TIMEOUT,
            "server_secret_configured": bool(jobs_mod.server_webhook_secret()),
        },
        "file_ttl_seconds": settings.file_ttl_seconds,
        "accounts_enabled": settings.accounts_enabled,
        "billing_enabled": settings.billing_enabled,
        "api_keys": settings.accounts_enabled,
        "api_key_plan": "max" if settings.billing_enabled else None,
    }


@router.get("/webhook-secret")
def get_secret(owner: str = Depends(_owner)):
    with session_scope() as s:
        return _secret_out(s.get(WebhookSecret, owner))


@router.put("/webhook-secret")
def put_secret(body: WebhookSecretIn, owner: str = Depends(_owner)):
    if body.generate:
        value = SECRET_PREFIX + secrets.token_urlsafe(32)
    elif body.secret and body.secret.strip():
        value = body.secret.strip()
        if len(value) < 16:
            raise HTTPException(status_code=400, detail="The secret must be at least 16 characters")
    else:
        raise HTTPException(status_code=400, detail="Send a secret (16+ characters) or generate: true")
    with session_scope() as s:
        row = s.get(WebhookSecret, owner)
        if row is None:
            row = WebhookSecret(owner=owner, secret=value)
            s.add(row)
        else:
            row.secret = value
        s.flush()
        s.refresh(row)
        return _secret_out(row, reveal=True)


@router.delete("/webhook-secret", status_code=204)
def delete_secret(owner: str = Depends(_owner)):
    with session_scope() as s:
        row = s.get(WebhookSecret, owner)
        if row is not None:
            s.delete(row)
    return Response(status_code=204)


@router.post("/webhook-test")
def webhook_test(body: WebhookTestIn, owner: str = Depends(_owner)):
    try:
        url = jobs_mod.validate_callback_url(body.url)
    except HTTPException as e:
        raise HTTPException(status_code=400, detail=str(e.detail).replace("callback_url: ", "")) from e
    with session_scope() as s:
        stored = s.scalar(select(WebhookSecret.secret).where(WebhookSecret.owner == owner))
    secret = (body.secret or "").strip() or stored or jobs_mod.server_webhook_secret() or None
    job_id = "test_" + uuid.uuid4().hex[:12]
    payload = {
        "job_id": job_id,
        "state": "done",
        "progress": 1.0,
        "message": "This is a test delivery from Folio PDF",
        "result": {"outputs": [], "data": {"test": True}, "warnings": []},
        "error": None,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode()
    headers = {
        "X-Folio-Event": "job.test",
        "X-Folio-Job-Id": job_id,
        "X-Folio-Delivery": uuid.uuid4().hex,
        "X-Folio-Timestamp": str(int(time.time())),
    }
    rec = jobs_mod.send_webhook(url, raw, secret, headers)
    rec["attempt"] = 1
    rec["signed"] = bool(secret)
    return rec
