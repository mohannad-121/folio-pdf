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
* ``GET  /api/developer/openapi-v2`` - a Swagger 2.0 document for a curated set of operations
  (upload, convert, merge, OCR, compress, extract structure, generate document, run a saved action,
  get a job, download) with ``apiKey`` security on the ``Authorization`` header, for Microsoft
  Power Automate / Logic Apps custom connectors and UiPath. ``?host=`` overrides the host name.

Account-event webhooks (share views, library changes, e-sign...) live in ``app.tools.webhooks``.

Secrets are stored per owner (the principal subject) in ``app.models.webhooks``; they are used by
:func:`app.jobs.capture_callback` when a job request has a ``callback_url`` but no
``callback_secret``.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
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


def _account_events() -> list[str]:
    try:
        from .webhooks import EVENTS
    except Exception:  # noqa: BLE001 - optional module
        return []
    return list(EVENTS)


@router.get("/info")
def info():
    return {
        "webhooks": {
            "signature_header": jobs_mod.SIGNATURE_HEADER,
            "signature_format": "sha256=<hex HMAC-SHA256 of the raw request body>",
            "event_header": "X-Folio-Event",
            "events": ["job.done", "job.error", "job.test"],
            "account_events": _account_events(),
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
        "message": "This is a test delivery from AM PDF Editor",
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


# ---- Swagger 2.0 export (Power Automate / Logic Apps / UiPath) --------------------------------------

# (method, path, operationId, summary). Paths missing on this server are skipped.
CURATED_OPERATIONS: list[tuple[str, str, str, str]] = [
    ("post", "/api/files", "UploadFile", "Upload a file"),
    ("get", "/api/files/{file_id}/download", "DownloadFile", "Download a file"),
    ("post", "/api/convert/any-to-pdf", "ConvertToPdf", "Convert a document or image to PDF"),
    ("post", "/api/convert/pdf-to-docx", "ConvertPdfToWord", "Convert a PDF to Word"),
    ("post", "/api/organize/merge", "MergePdfs", "Merge PDFs"),
    ("post", "/api/ocr/pdf", "OcrPdf", "Make a scanned PDF searchable (OCR)"),
    ("post", "/api/optimize/compress", "CompressPdf", "Compress a PDF"),
    ("post", "/api/extract/structure", "ExtractStructure", "Extract the document structure as JSON"),
    ("post", "/api/create/generate", "GenerateDocument", "Generate a document from a template and data"),
    ("post", "/api/actions/{action_id}/run", "RunSavedAction", "Run a saved action (workflow)"),
    ("get", "/api/jobs/{job_id}", "GetJob", "Get the status and result of a job"),
]

_REF3 = "#/components/schemas/"
_DROP_KEYS = {"const", "prefixItems", "contentMediaType", "contentEncoding", "$schema", "examples", "discriminator"}
_HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}(:\d{1,5})?$")


def _def_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def _schema2(schema, refs: set[str]):
    """OpenAPI 3.x (JSON Schema 2020-12 flavoured) schema -> Swagger 2.0 schema."""
    if isinstance(schema, list):
        return [_schema2(x, refs) for x in schema]
    if not isinstance(schema, dict):
        return schema
    s = dict(schema)
    ref = s.get("$ref")
    if isinstance(ref, str) and ref.startswith(_REF3):
        name = ref[len(_REF3) :]
        refs.add(name)
        return {"$ref": "#/definitions/" + _def_name(name)}
    out: dict = {}
    for variant_key in ("anyOf", "oneOf"):
        variants = s.pop(variant_key, None)
        if isinstance(variants, list):
            non_null = [v for v in variants if not (isinstance(v, dict) and v.get("type") == "null")]
            if len(non_null) < len(variants):
                out["x-nullable"] = True
            if non_null:
                picked = _schema2(non_null[0], refs)
                if "$ref" in picked:
                    # Swagger 2 ignores siblings of $ref; keep the flag through allOf.
                    return {"allOf": [picked], **out} if out else picked
                out.update(picked)
    if "const" in s:
        out["enum"] = [s["const"]]
    if isinstance(s.get("type"), list):
        types = [t for t in s["type"] if t != "null"]
        if len(types) < len(s["type"]):
            out["x-nullable"] = True
        s["type"] = types[0] if types else "string"
    if s.pop("nullable", False):
        out["x-nullable"] = True
    for k in ("exclusiveMinimum", "exclusiveMaximum"):
        v = s.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            s.pop(k)
            out["minimum" if k == "exclusiveMinimum" else "maximum"] = v
            out[k] = True
    for k, v in s.items():
        if k in _DROP_KEYS:
            continue
        if k == "properties" and isinstance(v, dict):
            out[k] = {pk: _schema2(pv, refs) for pk, pv in v.items()}
        elif k in ("items", "additionalProperties", "not") and isinstance(v, dict):
            out[k] = _schema2(v, refs)
        elif k == "allOf" and isinstance(v, list):
            out[k] = [_schema2(x, refs) for x in v]
        elif k not in out:
            out[k] = v
    if out.get("additionalProperties") is True:
        out.pop("additionalProperties")
    return out


def _resolve3(schema: dict, spec: dict) -> dict:
    s = schema
    for _ in range(5):
        if isinstance(s, dict) and isinstance(s.get("$ref"), str) and s["$ref"].startswith(_REF3):
            s = (spec.get("components") or {}).get("schemas", {}).get(s["$ref"][len(_REF3) :], {})
        else:
            break
    return s if isinstance(s, dict) else {}


def _flat_param(schema: dict, spec: dict) -> dict:
    """A non-body parameter must be a primitive: resolve refs and nullable unions."""
    s = _resolve3(schema, spec)
    for _ in range(3):
        variants = s.get("anyOf") or s.get("oneOf")
        if not isinstance(variants, list):
            break
        vs = [v for v in variants if not (isinstance(v, dict) and v.get("type") == "null")]
        keep = {k: v for k, v in s.items() if k in ("default", "description")}
        s = {**_resolve3(vs[0] if vs else {"type": "string"}, spec), **keep}
    typ = s.get("type") if isinstance(s.get("type"), str) else "string"
    out: dict = {"type": "string" if typ == "object" else typ}
    for k in ("format", "enum", "default", "minimum", "maximum", "maxLength", "minLength", "pattern", "description"):
        if k in s:
            out[k] = s[k]
    if out["type"] == "array":
        items = s.get("items") if isinstance(s.get("items"), dict) else {}
        it = items.get("type")
        out["items"] = {"type": it if isinstance(it, str) and it not in ("object", "array") else "string"}
        out["collectionFormat"] = "multi"
    return out


def _is_binary(s: dict) -> bool:
    # OpenAPI 3.0 says format: binary; 3.1 (newer FastAPI) says contentMediaType.
    return s.get("format") == "binary" or "contentMediaType" in s


def _form_params(schema: dict, spec: dict) -> list[dict]:
    s = _resolve3(schema, spec)
    required = set(s.get("required") or [])
    params = []
    for name, prop in (s.get("properties") or {}).items():
        items = prop.get("items") if isinstance(prop.get("items"), dict) else {}
        is_file = _is_binary(prop) or (prop.get("type") == "array" and _is_binary(items))
        if is_file:
            p = {"name": name, "in": "formData", "type": "file", "required": name in required}
            if prop.get("type") == "array":
                p["description"] = "The file to upload (repeat the field to send several)."
        else:
            p = {"name": name, "in": "formData", "required": name in required, **_flat_param(prop, spec)}
        params.append(p)
    return params


def _operation2(op: dict, operation_id: str, summary: str, spec: dict, refs: set[str]) -> dict:
    out: dict = {
        "operationId": operation_id,
        "summary": summary,
        "description": (op.get("description") or op.get("summary") or summary)[:1000],
        "produces": ["application/json"],
        "parameters": [],
        "responses": {},
        "x-ms-visibility": "important",
    }
    for p in op.get("parameters") or []:
        if p.get("in") not in ("path", "query", "header"):
            continue
        q = {"name": p["name"], "in": p["in"], "required": bool(p.get("required") or p["in"] == "path")}
        q.update(_flat_param(p.get("schema") or {}, spec))
        if p.get("description"):
            q["description"] = p["description"]
        out["parameters"].append(q)
    body = (op.get("requestBody") or {}).get("content") or {}
    if "application/json" in body:
        out["consumes"] = ["application/json"]
        out["parameters"].append(
            {
                "name": "body",
                "in": "body",
                "required": bool((op.get("requestBody") or {}).get("required")),
                "schema": _schema2(body["application/json"].get("schema") or {"type": "object"}, refs),
            }
        )
    elif "multipart/form-data" in body:
        out["consumes"] = ["multipart/form-data"]
        out["parameters"].extend(_form_params(body["multipart/form-data"].get("schema") or {}, spec))
    for code, resp in (op.get("responses") or {}).items():
        r2: dict = {"description": resp.get("description") or "Response"}
        content = resp.get("content") or {}
        if "application/json" in content and content["application/json"].get("schema"):
            r2["schema"] = _schema2(content["application/json"]["schema"], refs)
        elif content and str(code).startswith("2"):
            r2["schema"] = {"type": "file"}
            out["produces"] = sorted(content)
        out["responses"][str(code)] = r2
    if operation_id == "DownloadFile":
        out["produces"] = ["application/octet-stream"]
        out["responses"]["200"] = {"description": "The file", "schema": {"type": "file"}}
    if not out["responses"]:
        out["responses"]["200"] = {"description": "OK"}
    return out


def to_swagger2(spec: dict, host: str, scheme: str, title: str = "AM PDF Editor") -> dict:
    """Convert the curated operations of an OpenAPI 3 document to a Swagger 2.0 document."""
    refs: set[str] = set()
    paths: dict = {}
    for method, path, operation_id, summary in CURATED_OPERATIONS:
        op = (spec.get("paths") or {}).get(path, {}).get(method)
        if not op:
            continue
        paths.setdefault(path, {})[method] = _operation2(op, operation_id, summary, spec, refs)
    components = (spec.get("components") or {}).get("schemas") or {}
    definitions: dict = {}
    pending = set(refs)
    while pending:
        name = pending.pop()
        if _def_name(name) in definitions or name not in components:
            continue
        found: set[str] = set()
        definitions[_def_name(name)] = _schema2(copy.deepcopy(components[name]), found)
        pending |= {n for n in found if _def_name(n) not in definitions}
    info = spec.get("info") or {}
    return {
        "swagger": "2.0",
        "info": {
            "title": title,
            "description": "AM PDF Editor actions: convert, merge, OCR, compress, extract and generate PDFs. "
            "Slow tools return a job; poll GetJob until state is done, then download the output.",
            "version": str(info.get("version") or "1.0"),
            "contact": {"name": "AM PDF Editor", "url": "https://github.com/mohannad-121/folio-pdf"},
        },
        "host": host,
        "basePath": "/",
        "schemes": [scheme],
        "consumes": ["application/json"],
        "produces": ["application/json"],
        "securityDefinitions": {
            "apiKey": {
                "type": "apiKey",
                "in": "header",
                "name": "Authorization",
                "description": "Bearer followed by an AM PDF Editor API key, e.g. 'Bearer folio_xxx'.",
            }
        },
        "security": [{"apiKey": []}],
        "paths": paths,
        "definitions": dict(sorted(definitions.items())),
    }


@router.get("/openapi-v2")
def openapi_v2(request: Request, host: str | None = Query(default=None, max_length=260)):
    if host is not None and not _HOST_RE.match(host):
        raise HTTPException(status_code=400, detail="host must be a host name (optionally with :port)")
    spec = request.app.openapi()
    if host:
        return to_swagger2(spec, host, "https")
    # Never reflect the request's Host header into a definition admins download and import: use
    # the configured public URL (FOLIO_PUBLIC_API_URL, else FOLIO_PUBLIC_URL) instead.
    netloc, scheme = _configured_host()
    return to_swagger2(spec, netloc, scheme)


def _configured_host() -> tuple[str, str]:
    import os
    from urllib.parse import urlsplit

    for raw in (os.environ.get("FOLIO_PUBLIC_API_URL", ""), settings.public_url):
        parts = urlsplit((raw or "").strip())
        if parts.scheme in ("http", "https") and parts.netloc and _HOST_RE.match(parts.netloc):
            return parts.netloc, parts.scheme
    return "localhost", "http"
