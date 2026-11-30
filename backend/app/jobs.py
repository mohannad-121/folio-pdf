"""Tiny background job manager.

Long-running tools (OCR, Office conversion, big compressions) run in a thread
pool and report progress. The client polls ``GET /api/jobs/{job_id}``.

Usage inside a router::

    from ..jobs import jobs

    @router.post("/ocr")
    async def ocr(req: OcrRequest):
        def work(progress):
            progress(0.1, "Rendering pages")
            ...
            return ToolResult(outputs=[...])
        return jobs.submit(work)

Webhooks
--------
Any endpoint that returns a ``JobOut`` accepts two optional JSON body fields, with no change to
the tool module: ``callback_url`` and ``callback_secret``. :func:`capture_callback` (a router-level
dependency, installed next to plan enforcement in ``routers.register_all``) reads them from the
cached request body and stashes them on ``request.state.folio_callback`` and in a context
variable that :meth:`JobManager.submit` picks up. When the job finishes (``done`` or ``error``) the
final ``JobOut`` JSON is POSTed to the URL:

* ``X-Folio-Signature: sha256=<hex>`` - HMAC-SHA256 of the raw request body; the key is
  ``callback_secret``, else the owner's stored secret (``PUT /api/developer/webhook-secret``),
  else ``FOLIO_WEBHOOK_SECRET``. No key -> no signature header.
* ``X-Folio-Event`` (``job.done`` / ``job.error``), ``X-Folio-Job-Id``, ``X-Folio-Delivery``,
  ``X-Folio-Timestamp``.
* Up to ``WEBHOOK_RETRIES`` retries with exponential backoff on network errors, timeouts, 5xx,
  408, 425 and 429; ``WEBHOOK_TIMEOUT`` (10 s) per attempt; redirects are not followed.
* SSRF protection (:mod:`app.netsafety`): the host is resolved before *every* attempt, must be a
  public address, and the connection is pinned to the vetted IP.

``GET /api/jobs/{job_id}/deliveries`` lists the attempts.
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import netsafety
from .config import settings
from .schemas import JobOut, ToolResult

ProgressFn = Callable[[float, str], None]
WorkFn = Callable[[ProgressFn], ToolResult]

log = logging.getLogger("folio.webhooks")

# ---- webhook settings (module-level so tests can shrink them) -----------------------------

WEBHOOK_TIMEOUT = 10.0
WEBHOOK_RETRIES = 3
WEBHOOK_BACKOFF: tuple[float, ...] = (1.0, 4.0, 16.0)  # seconds before retry 1, 2, 3
SIGNATURE_HEADER = "X-Folio-Signature"
USER_AGENT = "FolioPDF-Webhook/1.0"
_RETRY_STATUSES = {408, 425, 429}

# Tests inject an ``httpx.MockTransport`` and a fake resolver here.
_transport: httpx.BaseTransport | None = None
_resolve_host: netsafety.Resolver = netsafety.resolve_host


@dataclass(frozen=True)
class Callback:
    url: str
    secret: str | None = None


_current_callback: contextvars.ContextVar[Callback | None] = contextvars.ContextVar("folio_callback", default=None)


def server_webhook_secret() -> str:
    return os.environ.get("FOLIO_WEBHOOK_SECRET", "").strip()


def sign(secret: str, body: bytes) -> str:
    """The ``X-Folio-Signature`` value for ``body``: ``sha256=<hex hmac>``."""
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def owner_webhook_secret(owner: str | None) -> str | None:
    """The secret stored with ``PUT /api/developer/webhook-secret`` for ``owner``, if any."""
    if not owner:
        return None
    try:
        from sqlalchemy import select

        from .db import session_scope
        from .models.webhooks import WebhookSecret

        with session_scope() as s:
            return s.scalar(select(WebhookSecret.secret).where(WebhookSecret.owner == owner))
    except Exception:  # noqa: BLE001 - a missing table must never break job submission
        log.exception("Could not read the webhook secret for %s", owner)
        return None


def validate_callback_url(raw: object) -> str:
    """Syntactic check done at submit time (the address itself is vetted before each attempt)."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 2048:
        raise HTTPException(status_code=400, detail="callback_url must be an http(s) URL")
    try:
        netsafety.parse_url(raw)
    except netsafety.UnsafeURL as e:
        raise HTTPException(status_code=400, detail=f"callback_url: {e}") from e
    return raw.strip()


async def capture_callback(request: Request) -> None:
    """Router dependency: read ``callback_url`` / ``callback_secret`` from a JSON body.

    Mirrors :func:`app.entitlements.enforce_tool`: Starlette caches the body, so the endpoint still
    receives it. The callback is stashed on ``request.state.folio_callback`` and in a context
    variable that :meth:`JobManager.submit` reads (contextvars flow into sync endpoints, which
    Starlette runs in a worker thread with a copy of the request's context).
    """
    if request.method not in ("POST", "PUT", "PATCH"):
        return
    if "application/json" not in request.headers.get("content-type", ""):
        return
    try:
        data = json.loads(await request.body() or b"{}")
    except (ValueError, RuntimeError):
        return
    if not isinstance(data, dict) or not data.get("callback_url"):
        return
    url = validate_callback_url(data["callback_url"])
    secret = data.get("callback_secret")
    if not isinstance(secret, str) or not secret:
        from .auth import get_principal

        try:
            principal = await run_in_threadpool(get_principal, request)
            secret = await run_in_threadpool(owner_webhook_secret, principal.subject)
        except HTTPException:
            secret = None
    cb = Callback(url=url, secret=secret or None)
    request.state.folio_callback = cb
    _current_callback.set(cb)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def send_webhook(url: str, body: bytes, secret: str | None, headers: dict[str, str]) -> dict:
    """One delivery attempt (SSRF-checked, pinned to the vetted IP). Never raises."""
    started = time.monotonic()
    rec: dict = {"at": _now_iso(), "url": url, "status_code": None, "ok": False, "error": None, "retryable": False}
    try:
        target_url, ip = netsafety.check_url(url, resolve=lambda h: _resolve_host(h))
    except netsafety.UnsafeURL as e:
        rec["error"] = f"Blocked: {e}"
        rec["duration_ms"] = 0
        return rec
    target, host_header, ext = netsafety.pinned_request_args(target_url, ip)
    hdrs = {"Content-Type": "application/json", "User-Agent": USER_AGENT, **headers, **host_header}
    if secret:
        hdrs[SIGNATURE_HEADER] = sign(secret, body)
    try:
        with httpx.Client(transport=_transport, timeout=WEBHOOK_TIMEOUT, follow_redirects=False, trust_env=False) as c:
            r = c.post(target, content=body, headers=hdrs, extensions=ext)
        rec["status_code"] = r.status_code
        if 200 <= r.status_code < 300:
            rec["ok"] = True
        elif 300 <= r.status_code < 400:
            rec["error"] = f"Redirects are not followed (HTTP {r.status_code})"
        else:
            rec["error"] = f"HTTP {r.status_code}"
            rec["retryable"] = r.status_code >= 500 or r.status_code in _RETRY_STATUSES
    except httpx.TimeoutException:
        rec["error"] = f"Timed out after {WEBHOOK_TIMEOUT:g}s"
        rec["retryable"] = True
    except httpx.HTTPError as e:
        rec["error"] = f"{type(e).__name__}: {e}"
        rec["retryable"] = True
    rec["duration_ms"] = round((time.monotonic() - started) * 1000)
    return rec


class JobManager:
    def __init__(self, workers: int | None = None) -> None:
        self._pool = ThreadPoolExecutor(max_workers=workers or settings.job_workers, thread_name_prefix="folio-job")
        self._hooks = ThreadPoolExecutor(max_workers=4, thread_name_prefix="folio-webhook")
        self._jobs: dict[str, JobOut] = {}
        self._created: dict[str, float] = {}
        self._callbacks: dict[str, Callback] = {}
        self._deliveries: dict[str, dict] = {}
        self._lock = threading.Lock()

    def submit(self, work: WorkFn, callback_url: str | None = None, callback_secret: str | None = None) -> JobOut:
        """Queue ``work``. ``callback_url`` defaults to the one captured from the request body."""
        if callback_url:
            cb: Callback | None = Callback(validate_callback_url(callback_url), callback_secret or None)
        else:
            cb = _current_callback.get()
        job_id = uuid.uuid4().hex
        job = JobOut(job_id=job_id, state="queued")
        with self._lock:
            self._jobs[job_id] = job
            self._created[job_id] = time.time()
            if cb is not None:
                self._callbacks[job_id] = cb
                self._deliveries[job_id] = {"callback_url": cb.url, "status": "pending", "attempts": []}

        def progress(frac: float, message: str = "") -> None:
            with self._lock:
                j = self._jobs[job_id]
                j.progress = max(0.0, min(1.0, frac))
                if message:
                    j.message = message

        def run() -> None:
            with self._lock:
                self._jobs[job_id].state = "running"
            try:
                result = work(progress)
                with self._lock:
                    j = self._jobs[job_id]
                    j.state = "done"
                    j.progress = 1.0
                    j.result = result
            except HTTPException as e:  # tool-raised user error
                with self._lock:
                    j = self._jobs[job_id]
                    j.state = "error"
                    # Structured errors (gating codes) stay machine-readable for the client.
                    j.error = json.dumps(e.detail) if isinstance(e.detail, dict) else str(e.detail)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                with self._lock:
                    j = self._jobs[job_id]
                    j.state = "error"
                    j.error = f"{type(e).__name__}: {e}"
            finally:
                if cb is not None:
                    self._hooks.submit(self._deliver, job_id)

        # Run with a copy of the submitting request's context, so request-scoped state (e.g. the
        # anonymous trial binding outputs to its document, app.trial) follows the work.
        self._pool.submit(contextvars.copy_context().run, run)
        return job

    def get(self, job_id: str) -> JobOut:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job

    # ---- webhooks ---------------------------------------------------------------------------

    def _deliver(self, job_id: str) -> None:
        with self._lock:
            cb = self._callbacks.get(job_id)
            job = self._jobs.get(job_id)
            record = self._deliveries.get(job_id)
            if cb is None or job is None or record is None:
                return
            body = job.model_dump_json().encode()
            state = job.state
        secret = cb.secret or server_webhook_secret() or None
        headers = {
            "X-Folio-Event": f"job.{state}",
            "X-Folio-Job-Id": job_id,
            "X-Folio-Delivery": uuid.uuid4().hex,
            "X-Folio-Timestamp": str(int(time.time())),
        }
        for attempt in range(1, WEBHOOK_RETRIES + 2):
            rec = send_webhook(cb.url, body, secret, headers)
            rec["attempt"] = attempt
            rec["signed"] = bool(secret)
            with self._lock:
                record["attempts"].append(rec)
            if rec["ok"]:
                log.info("Webhook for job %s delivered to %s (HTTP %s)", job_id, cb.url, rec["status_code"])
                with self._lock:
                    record["status"] = "delivered"
                return
            last = attempt > WEBHOOK_RETRIES or not rec["retryable"]
            log.warning(
                "Webhook for job %s to %s failed (attempt %d): %s%s",
                job_id,
                cb.url,
                attempt,
                rec["error"],
                "" if last else "; retrying",
            )
            if last:
                break
            if WEBHOOK_BACKOFF:
                time.sleep(WEBHOOK_BACKOFF[min(attempt - 1, len(WEBHOOK_BACKOFF) - 1)])
        with self._lock:
            record["status"] = "failed"

    def deliveries(self, job_id: str) -> dict:
        """Webhook delivery log for a job: ``{job_id, callback_url, status, attempts}``."""
        with self._lock:
            if job_id not in self._jobs:
                raise HTTPException(status_code=404, detail="Job not found")
            rec = self._deliveries.get(job_id)
            if rec is None:
                return {"job_id": job_id, "callback_url": None, "status": "none", "attempts": []}
            return {
                "job_id": job_id,
                "callback_url": rec["callback_url"],
                "status": rec["status"],
                "attempts": [dict(a) for a in rec["attempts"]],
            }

    def sweep(self, ttl_seconds: int = 6 * 3600) -> None:
        cutoff = time.time() - ttl_seconds
        with self._lock:
            for jid, created in list(self._created.items()):
                if created < cutoff and self._jobs[jid].state in ("done", "error"):
                    if self._deliveries.get(jid, {}).get("status") == "pending":
                        continue  # still retrying a webhook
                    self._jobs.pop(jid, None)
                    self._created.pop(jid, None)
                    self._callbacks.pop(jid, None)
                    self._deliveries.pop(jid, None)


jobs = JobManager()
