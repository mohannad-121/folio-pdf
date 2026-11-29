"""AM PDF Editor - small, hand-written Python helpers for the REST API.

    from folio_pdf import FolioClient, verify_webhook_signature

    client = FolioClient("https://folio.example.com", api_key="folio_...")
    [doc] = client.upload("scan.pdf")
    result = client.run_tool("/api/ocr/pdf", {"file_id": doc["file_id"], "language": "eng"})
    paths = client.download_outputs(result, "out/")

Every tool is ``POST /api/<area>/<tool>`` with a JSON body that references uploaded files by
``file_id``. Fast tools answer with a result (``{"outputs": [...], "data": ..., "warnings": [...]}``);
slow ones answer with a job (``{"job_id": ..., "state": "queued"}``) that :meth:`FolioClient.wait_for_job`
polls until it is done. :meth:`FolioClient.run_tool` does both.

For a full generated client (every endpoint, typed models) see ``sdk/README.md``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import random
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

__all__ = [
    "FolioClient",
    "FolioError",
    "JobFailed",
    "sign_webhook_body",
    "sign_webhook_v2",
    "verify_webhook_signature",
]
__version__ = "1.0.0"

SIGNATURE_HEADER = "X-Folio-Signature"
SIGNATURE_V2_HEADER = "X-Folio-Signature-V2"


class FolioError(Exception):
    """An API call failed. ``status`` is the HTTP status, ``detail`` the server's ``detail`` field."""

    def __init__(self, message: str, status: int | None = None, detail: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail

    @property
    def code(self) -> str | None:
        return self.detail.get("code") if isinstance(self.detail, dict) else None


class JobFailed(FolioError):
    """A job finished with ``state == "error"`` (``job`` holds the final job object)."""

    def __init__(self, job: Mapping[str, Any]) -> None:
        super().__init__(f"Job {job.get('job_id')} failed: {job.get('error') or 'unknown error'}")
        self.job = dict(job)


# ---- webhooks ---------------------------------------------------------------------------------


def sign_webhook_body(secret: str, body: bytes) -> str:
    """The ``X-Folio-Signature`` value AM PDF Editor sends for ``body``: ``sha256=<hex hmac>``."""
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def sign_webhook_v2(secret: str, timestamp: str | int, body: bytes) -> str:
    """The ``X-Folio-Signature-V2`` value: ``t=<timestamp>,v1=<hex hmac of "<timestamp>.<body>">``."""
    t = str(timestamp)
    return f"t={t},v1=" + hmac.new(secret.encode(), t.encode() + b"." + body, hashlib.sha256).hexdigest()


def verify_webhook_signature(
    body: bytes | str,
    signature: str | None,
    secret: str,
    *,
    timestamp: str | int | None = None,
    tolerance_seconds: int | None = None,
) -> bool:
    """Check a webhook delivery. The comparison is constant-time; ``body`` must be the raw body.

    ``signature`` is either the ``X-Folio-Signature-V2`` header (recommended:
    ``t=<ts>,v1=<hmac>``, which signs the timestamp too, so a replay with a rewritten timestamp
    fails) or the legacy ``X-Folio-Signature`` header (``sha256=<hmac>``, body only). With
    ``tolerance_seconds``, deliveries older than that are rejected; for V2 the signed ``t`` is used,
    for the legacy header pass ``timestamp`` (the unsigned ``X-Folio-Timestamp`` header).
    """
    if not secret or not signature or not isinstance(signature, str):
        return False
    raw = body.encode() if isinstance(body, str) else bytes(body)
    sig = signature.strip()
    if sig.startswith("t="):
        parts = dict(p.split("=", 1) for p in sig.split(",") if "=" in p)
        ts_raw, mac = parts.get("t", ""), parts.get("v1", "")
        if not ts_raw.isdigit() or not mac:
            return False
        if not hmac.compare_digest(sign_webhook_v2(secret, ts_raw, raw).encode(), f"t={ts_raw},v1={mac}".encode()):
            return False
        timestamp = ts_raw
    elif not hmac.compare_digest(sign_webhook_body(secret, raw).encode(), sig.encode()):
        return False
    if tolerance_seconds is not None:
        try:
            ts = int(str(timestamp))
        except (TypeError, ValueError):
            return False
        if abs(time.time() - ts) > tolerance_seconds:
            return False
    return True


# ---- client -----------------------------------------------------------------------------------


class FolioClient:
    """A thin synchronous client. ``api_key`` defaults to ``$FOLIO_API_KEY``; ``base_url`` to ``$FOLIO_URL``."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        timeout: float = 120.0,
        transport: Any = None,
    ) -> None:
        import httpx  # imported here so verify_webhook_signature works without httpx

        base = (base_url or os.environ.get("FOLIO_URL") or "http://127.0.0.1:8000").rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise ValueError("base_url must be an http(s) URL")
        key = api_key if api_key is not None else os.environ.get("FOLIO_API_KEY")
        headers = {"Accept": "application/json", "User-Agent": f"folio-pdf-python/{__version__}"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        self.base_url = base
        self._http = httpx.Client(base_url=base, headers=headers, timeout=timeout, transport=transport)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> FolioClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- plumbing
    def _check(self, r) -> Any:
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = r.text[:500]
            msg = detail.get("message") if isinstance(detail, dict) else detail
            raise FolioError(f"HTTP {r.status_code}: {msg or r.reason_phrase}", r.status_code, detail)
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    def get(self, path: str, **params: Any) -> Any:
        return self._check(self._http.get(path, params=params or None))

    def post(self, path: str, body: Mapping[str, Any] | None = None) -> Any:
        return self._check(self._http.post(path, json=dict(body or {})))

    # -- helpers
    def upload(self, *files: str | os.PathLike | tuple[str, bytes]) -> list[dict]:
        """Upload files (paths, or ``(name, bytes)`` pairs). Returns one FileOut per file."""
        parts = []
        handles = []
        try:
            for f in files:
                if isinstance(f, tuple):
                    name, data = f
                    parts.append(("files", (name, data)))
                else:
                    fh = open(f, "rb")  # noqa: SIM115 - closed below
                    handles.append(fh)
                    parts.append(("files", (Path(f).name, fh)))
            return self._check(self._http.post("/api/files", files=parts))
        finally:
            for fh in handles:
                fh.close()

    def run_tool(self, path: str, body: Mapping[str, Any], *, wait: bool = True, timeout: float = 600.0) -> dict:
        """POST a tool. With ``wait`` a job is polled until it finishes and its ``result`` returned."""
        if not path.startswith("/"):
            path = "/api/" + path
        out = self.post(path, body)
        if wait and isinstance(out, dict) and "job_id" in out and "state" in out:
            return self.wait_for_job(out["job_id"], timeout=timeout).get("result") or {}
        return out

    def wait_for_job(
        self, job_id: str, *, timeout: float = 600.0, initial_delay: float = 0.5, max_delay: float = 5.0
    ) -> dict:
        """Poll ``GET /api/jobs/{id}`` with exponential backoff (and jitter) until done or error."""
        deadline = time.monotonic() + timeout
        delay = initial_delay
        while True:
            job = self.get(f"/api/jobs/{job_id}")
            state = job.get("state")
            if state == "done":
                return job
            if state == "error":
                raise JobFailed(job)
            if time.monotonic() + delay > deadline:
                raise TimeoutError(f"Job {job_id} did not finish within {timeout:g}s (last state: {state})")
            time.sleep(delay * (0.8 + 0.4 * random.random()))
            delay = min(max_delay, delay * 1.6)

    def download(self, file: Mapping[str, Any] | str, dest: str | os.PathLike) -> Path:
        """Download one file (a FileOut or a file id) to ``dest`` (a directory or a file path)."""
        file_id = file if isinstance(file, str) else file["file_id"]
        name = None if isinstance(file, str) else file.get("name")
        target = Path(dest)
        if target.is_dir() or str(dest).endswith(("/", os.sep)):
            target.mkdir(parents=True, exist_ok=True)
            target = target / _safe_name(name or file_id)
        with self._http.stream("GET", f"/api/files/{file_id}/download") as r:
            if r.status_code >= 400:
                r.read()
                self._check(r)
            with open(target, "wb") as out:
                out.writelines(r.iter_bytes())
        return target

    def download_outputs(self, result: Mapping[str, Any], dest: str | os.PathLike = ".") -> list[Path]:
        """Download every ``outputs`` entry of a tool result (or a finished job) into ``dest``."""
        res = result.get("result") if "job_id" in result else result
        outputs: Iterable[Mapping[str, Any]] = (res or {}).get("outputs") or []
        folder = Path(dest)
        folder.mkdir(parents=True, exist_ok=True)
        return [self.download(o, folder) for o in outputs]


def _safe_name(name: str) -> str:
    base = os.path.basename(name.replace("\\", "/")) or "download"
    return "".join(c if c.isalnum() or c in "._- ()" else "_" for c in base)[:200]
