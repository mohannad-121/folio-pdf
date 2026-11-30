"""Action Wizard: reusable multi-step actions run over many files, import/export, watched folders.

An *action* is an ordered list of tool calls ("steps"). Each step names an AM PDF Editor tool endpoint
(``/api/organize/rotate``), the options to send, and an input mode:

* ``each`` - the endpoint is called once per current file; a step that returns several files
  (split, pdf-to-images) fans out, and every output continues through the remaining steps.
* ``all``  - the endpoint is called once with every current file (``file_ids``), e.g. merge or
  Bates numbering across a set; its outputs replace the current set.

A step that returns no files (a check or report) passes its inputs through unchanged, so
"autotag -> check" or "summarise -> compress" chains work. Steps run *in-process*: the runner calls
the FastAPI app through ``httpx.ASGITransport`` with the caller's identity injected into the request
state (and the caller's ``Authorization`` / ``X-Forwarded-For`` headers forwarded), so plan gating,
batch rules and daily usage apply to every step exactly as if the user had called the tool. Tools
that answer with a job are polled until they finish.

Every finished run (saved, ad hoc, resumed or from a watched folder) fires the ``watch.run.completed``
webhook event for its owner.

Steps may also be *instructions*: a message shown while a step-wise run (``pause_at_instructions``)
waits for the person to continue (``POST /runs/resume``); unattended runs skip them. Steps marked
``prompt_user`` have their options asked before each run (sent back as ``overrides``). Actions shared
with an organization (``teams.shared_refs``) are listed read-only and can be run or duplicated.

Watched folders (self-hosted / desktop) poll a directory, wait until a new file's size is stable for
two polls, copy it into the store, run the folder's action and write the outputs to ``output_path``.
They are configured with ``FOLIO_WATCH_FOLDERS`` (a JSON list) or, when that is empty, from the UI
(rows in ``action_watch_folders``). Every run is logged to ``data_dir/watch.log`` (JSON lines).
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import hmac
import json
import logging
import re
import secrets
import shutil
import threading
import time
import zipfile
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import Principal, get_principal
from ..config import settings
from ..db import User, get_db, iso, session_scope, valid_uuid
from ..jobs import JobManager, jobs
from ..models.actions import SavedAction, WatchFolder
from ..pdfutil import file_out
from ..schemas import JobOut, ToolResult
from ..storage import sanitize_filename, store

log = logging.getLogger("folio.actions")

# ---- plan gating ---------------------------------------------------------------------------

TOOL_TIERS: dict[str, str] = {"action-wizard": "pro", "run-action": "pro", "watch-folders": "pro"}
TOOL_LABELS: dict[str, str] = {
    "action-wizard": "The Action Wizard",
    "run-action": "Running actions",
    "watch-folders": "Watched folders",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/actions"): "action-wizard",
    ("PUT", "/api/actions/{action_id}"): "action-wizard",
    ("DELETE", "/api/actions/{action_id}"): "action-wizard",
    ("POST", "/api/actions/{action_id}/duplicate"): "action-wizard",
    ("POST", "/api/actions/samples/{sample_id}/install"): "action-wizard",
    ("POST", "/api/actions/import"): "action-wizard",
    ("POST", "/api/actions/{action_id}/run"): "run-action",
    ("POST", "/api/actions/run-adhoc"): "run-action",
    ("POST", "/api/actions/runs/resume"): "run-action",
    ("POST", "/api/actions/runs/discard"): "run-action",
    ("POST", "/api/actions/watch/folders"): "watch-folders",
    ("PUT", "/api/actions/watch/folders/{folder_id}"): "watch-folders",
    ("DELETE", "/api/actions/watch/folders/{folder_id}"): "watch-folders",
    ("POST", "/api/actions/watch/scan"): "watch-folders",
}
MULTI_INPUT_TOOLS: set[str] = {"run-action"}
# Managing actions is not a task, and a run is not one either: every step it executes is a tool
# call that is gated and counted on its own.
NON_TASK_TOOLS: set[str] = {"action-wizard", "run-action", "watch-folders"}
FEATURES: dict[str, list[str]] = {
    "pro": ["Action Wizard: reusable multi-step actions, batch runs over many files and watched folders"],
}


# ---- settings -----------------------------------------------------------------------------


class WatchFolderConfig(BaseModel):
    """One watched folder from ``FOLIO_WATCH_FOLDERS``."""

    path: str
    action_id: str  # a saved action id, or "sample:<id>" for a built-in sample
    owner: str | None = None  # principal subject the steps run as (None = local / admin)
    output_path: str
    delete_source: bool = False
    poll_seconds: int = Field(default=10, ge=1, le=86400)
    pattern: str = "*.pdf"


class ActionsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    # JSON list of watched folders; when set it is authoritative and UI configuration is disabled.
    watch_folders: list[WatchFolderConfig] = []
    # Optional allow-list of base directories for UI-configured folders. Required to allow UI
    # configuration on a server with billing enabled (a hosted multi-user server).
    watch_roots: list[str] = []
    # Start the background poller with the app.
    watch_enabled: bool = True
    # Threads that orchestrate action runs (separate from the tool job pool so a run waiting on a
    # step's job can never starve the pool that job needs).
    action_workers: int = 2
    # Give up on one step call (including polling its job) after this many seconds.
    action_step_timeout: int = 1800
    # Most files one run accepts.
    action_max_files: int = 500


def _load_settings() -> tuple[ActionsSettings, str | None]:
    try:
        return ActionsSettings(), None
    except ValidationError as e:  # a malformed FOLIO_WATCH_FOLDERS must not take the module down
        log.error("Invalid Action Wizard settings (FOLIO_WATCH_FOLDERS?): %s", e)
        return ActionsSettings.model_construct(
            watch_folders=[],
            watch_roots=[],
            watch_enabled=False,
            action_workers=2,
            action_step_timeout=1800,
            action_max_files=500,
        ), f"Invalid watched-folder configuration: {e.errors()[0].get('msg', 'parse error')}"


actions_settings, _settings_error = _load_settings()

# Run orchestration gets its own threads but shares the global job table, so the client polls
# ``GET /api/jobs/{id}`` as for any other tool and the sweeper expires finished runs.
_run_jobs = JobManager(workers=max(1, actions_settings.action_workers))
_run_jobs._jobs = jobs._jobs
_run_jobs._created = jobs._created
_run_jobs._lock = jobs._lock

# The app the runner calls in-process. Captured from requests / the lifespan; falls back to the
# module-level app (imported lazily: ``app.main`` imports this module while registering routers).
_APP: Any = None


def _the_app(request: Request | None = None) -> Any:
    global _APP
    if request is not None:
        _APP = request.app
    if _APP is None:
        from ..main import app  # noqa: PLC0415 - lazy to avoid a circular import

        _APP = app
    return _APP


# ---- request / response models --------------------------------------------------------------

_RESERVED_PREFIXES = (
    "/api/actions",
    "/api/files",
    "/api/jobs",
    "/api/auth",
    "/api/account",
    "/api/billing",
    "/api/plans",
    "/api/health",
)
_ENDPOINT_RE = re.compile(r"^/api/[a-z0-9][a-z0-9_\-]*(/[A-Za-z0-9_\-]+)+$")
_FILE_KEYS = ("file_id", "file_ids")
MAX_STEPS = 50


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _check_template(template: str) -> str:
    try:
        template.format_map(_SafeDict(name="a", action="b", index=1, n=1, date="d", time="t", output="o"))
    except (ValueError, IndexError, AttributeError, KeyError) as e:
        raise ValueError(f"Invalid naming template: {e}") from e
    return template


class StepIn(BaseModel):
    """One step of an action: a tool call, or an instruction shown to the person running it."""

    kind: Literal["tool", "instruction"] = "tool"
    endpoint: str = Field(default="", max_length=200, description="Tool endpoint, e.g. /api/organize/rotate")
    options: dict[str, Any] = Field(default_factory=dict)
    input_mode: Literal["each", "all"] = "each"
    stop_on_error: bool = True
    label: str | None = Field(default=None, max_length=120)
    enabled: bool = True
    # Ask for this step's options before every run (pre-filled with the saved ones).
    prompt_user: bool = False
    # Instruction steps: the message shown while the run pauses (skipped in watched folders).
    message: str = Field(default="", max_length=4000)

    @field_validator("endpoint")
    @classmethod
    def _endpoint(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not v:
            return v
        if not _ENDPOINT_RE.fullmatch(v):
            raise ValueError("endpoint must be an AM PDF Editor tool path such as /api/organize/rotate")
        if any(v == p or v.startswith(p + "/") for p in _RESERVED_PREFIXES):
            raise ValueError(f"{v} cannot be used as an action step")
        return v

    @field_validator("options")
    @classmethod
    def _options(cls, v: dict[str, Any]) -> dict[str, Any]:
        clean = {k: val for k, val in v.items() if k not in _FILE_KEYS}
        if len(json.dumps(clean, default=str)) > 64_000:
            raise ValueError("step options are too large")
        return clean

    @model_validator(mode="after")
    def _by_kind(self) -> StepIn:
        if self.kind == "instruction":
            self.message = self.message.strip()
            if not self.message:
                raise ValueError("an instruction step needs a message")
            self.endpoint, self.options, self.prompt_user = "", {}, False
        elif len(self.endpoint) < 6:
            raise ValueError("endpoint is required for a tool step, e.g. /api/organize/rotate")
        return self


class OutputSpec(BaseModel):
    """How final outputs are named and packaged."""

    naming: str = Field(
        default="{name}_{action}",
        max_length=200,
        description="Output name template: {name} {action} {index} {date} {time} {output}. Empty keeps tool names.",
    )
    zip: bool = False
    zip_name: str = Field(default="{action}", max_length=120)

    @field_validator("naming", "zip_name")
    @classmethod
    def _template(cls, v: str) -> str:
        return _check_template(v.strip())


class ActionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    steps: list[StepIn] = Field(min_length=1, max_length=MAX_STEPS)
    output: OutputSpec = Field(default_factory=OutputSpec)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name is required")
        return v


class ActionOut(BaseModel):
    id: str
    name: str
    description: str
    steps: list[StepIn]
    output: OutputSpec
    source: str | None = None
    created: str | None = None
    updated: str | None = None
    warnings: list[str] = Field(default_factory=list)
    # Set for an action shared with one of the caller's organizations (read-only for them).
    shared: dict[str, Any] | None = None
    read_only: bool = False


class _FilesIn(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = None

    def ids(self) -> list[str]:
        ids = list(self.file_ids or [])
        if self.file_id and self.file_id not in ids:
            ids.insert(0, self.file_id)
        if not ids:
            raise HTTPException(status_code=400, detail="Provide file_id or file_ids")
        if len(ids) > actions_settings.action_max_files:
            raise HTTPException(
                status_code=400, detail=f"An action run accepts at most {actions_settings.action_max_files} files"
            )
        for fid in ids:
            store.get(fid)  # 400 / 404 before the job starts
        return ids


class RunRequest(_FilesIn):
    # step index -> options merged over that step's saved options for this run only
    overrides: dict[int, dict[str, Any]] = Field(default_factory=dict)
    # Stop at each enabled instruction step and return a resume token (step-wise run). When False,
    # instruction steps are skipped (as in watched folders).
    pause_at_instructions: bool = False


class ResumeRequest(BaseModel):
    resume_token: str = Field(min_length=20, max_length=200)


class AdhocRunRequest(RunRequest):
    """Run steps without saving them (``steps`` may be a JSON string, for the generic tool form)."""

    steps: list[StepIn] | str | None = None
    action_id: str | None = None
    name: str = Field(default="action", max_length=120)
    output: OutputSpec | None = None
    naming: str | None = Field(default=None, max_length=200)
    zip: bool | None = None


class ImportRequest(BaseModel):
    json_file_id: str | None = None
    action: dict[str, Any] | None = None
    name: str | None = Field(default=None, max_length=120)


class WatchFolderIn(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    action_id: str = Field(min_length=1, max_length=60)
    output_path: str = Field(min_length=1, max_length=1024)
    pattern: str = Field(default="*.pdf", min_length=1, max_length=120)
    delete_source: bool = False
    poll_seconds: int = Field(default=10, ge=2, le=86400)
    enabled: bool = True


# ---- catalog (derived from the app's OpenAPI) -------------------------------------------------

_catalog_cache: tuple[int, dict[str, dict[str, Any]]] | None = None


def _deref(node: Any, components: dict[str, Any], depth: int = 0) -> Any:
    """Inline ``$ref``s from ``components.schemas`` (depth-limited; schemas may be recursive)."""
    if depth > 8:
        return {}
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            target = components.get(ref.rsplit("/", 1)[-1], {})
            merged = {**_deref(target, components, depth + 1), **{k: v for k, v in node.items() if k != "$ref"}}
            return merged
        return {k: _deref(v, components, depth + 1) for k, v in node.items()}
    if isinstance(node, list):
        return [_deref(v, components, depth + 1) for v in node]
    return node


def _field(name: str, prop: dict[str, Any], required: bool) -> dict[str, Any]:
    """A flat description of one request property, easy for a form renderer."""
    nullable = False
    p = prop
    variants = prop.get("anyOf") or prop.get("oneOf")
    if isinstance(variants, list):
        non_null = [v for v in variants if not (isinstance(v, dict) and v.get("type") == "null")]
        nullable = len(non_null) < len(variants)
        if len(non_null) == 1:
            p = {**non_null[0], **{k: v for k, v in prop.items() if k not in ("anyOf", "oneOf")}}
    out: dict[str, Any] = {
        "name": name,
        "title": prop.get("title") or name.replace("_", " ").capitalize(),
        "required": required,
        "nullable": nullable,
    }
    if "default" in prop:
        out["default"] = prop["default"]
    if prop.get("description"):
        out["description"] = prop["description"]
    if "enum" in p:
        out["kind"] = "enum"
        out["options"] = list(p["enum"])
    elif name.endswith("_file_id") and p.get("type") == "string":
        out["kind"] = "file"
    elif p.get("type") in ("string", "integer", "number", "boolean"):
        out["kind"] = p["type"]
    else:
        out["kind"] = "json"
    for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength", "pattern"):
        if k in p:
            out[k] = p[k]
    if out["kind"] == "json":
        out["schema"] = p
    return out


def _is_job_response(op: dict[str, Any]) -> bool:
    schema = op.get("responses", {}).get("200", {}).get("content", {}).get("application/json", {}).get("schema", {})
    return "JobOut" in json.dumps(schema)


def build_catalog(app: Any) -> dict[str, dict[str, Any]]:
    """Every chainable endpoint: POST under /api/* whose JSON body has ``file_id`` or ``file_ids``."""
    global _catalog_cache
    spec = app.openapi()
    if _catalog_cache is not None and _catalog_cache[0] == id(spec):
        return _catalog_cache[1]
    from .. import plans  # noqa: PLC0415 - read the merged tables at call time

    components = spec.get("components", {}).get("schemas", {})
    entries: dict[str, dict[str, Any]] = {}
    for path, ops in sorted(spec.get("paths", {}).items()):
        op = ops.get("post")
        if not op or not path.startswith("/api/") or "{" in path:
            continue
        if any(path == p or path.startswith(p + "/") for p in _RESERVED_PREFIXES):
            continue
        body = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
        if not body:
            continue
        schema = _deref(body, components)
        props: dict[str, Any] = schema.get("properties") or {}
        single, multiple = "file_id" in props, "file_ids" in props
        if not (single or multiple):
            continue
        required = set(schema.get("required") or [])
        tool_id = plans.ROUTE_TOOLS.get(("POST", path))
        label = plans.TOOL_LABELS.get(tool_id or "") or op.get("summary") or path.rsplit("/", 1)[-1]
        entries[path] = {
            "endpoint": path,
            "area": path.split("/")[2],
            "tool_id": tool_id,
            "label": label,
            "summary": op.get("summary") or "",
            "description": (op.get("description") or "").strip(),
            "tier": plans.tool_tier(tool_id) if tool_id else None,
            "accepts": {"single": single, "multiple": multiple},
            "input_modes": [m for m, ok in (("each", single or multiple), ("all", multiple)) if ok],
            "async": _is_job_response(op),
            "fields": [_field(k, v, k in required) for k, v in props.items() if k not in _FILE_KEYS],
            "required": sorted(required - set(_FILE_KEYS)),
            "schema": {k: v for k, v in schema.items() if k != "title"},
        }
    _catalog_cache = (id(spec), entries)
    return entries


def _step_warnings(steps: list[StepIn], catalog: dict[str, dict[str, Any]]) -> list[str]:
    warnings: list[str] = []
    for i, s in enumerate(steps, 1):
        if s.kind == "instruction":
            continue
        entry = catalog.get(s.endpoint)
        if entry is None:
            warnings.append(f"Step {i}: {s.endpoint} is not available on this server")
        elif s.input_mode == "all" and not entry["accepts"]["multiple"]:
            warnings.append(f"Step {i}: {s.endpoint} takes one file at a time; it will fail in 'all' mode")
        elif s.input_mode == "each" and entry["required"]:
            missing = [k for k in entry["required"] if k not in s.options]
            if missing:
                warnings.append(f"Step {i}: required option(s) not set: {', '.join(missing)}")
    return warnings


# ---- the runner -----------------------------------------------------------------------------

ProgressFn = Callable[[float, str], None]


class StepError(Exception):
    pass


@dataclass
class _Item:
    file_id: str
    name: str
    source: int  # index of the input file it came from; -1 once several inputs were combined
    produced: bool = False  # False while it is still an untouched input


@dataclass
class _Run:
    steps: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    aborted: bool = False


def _error_text(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return f"HTTP {r.status_code}: {r.text[:300]}"
    detail = body.get("detail", body) if isinstance(body, dict) else body
    if isinstance(detail, str):
        return detail
    if isinstance(detail, dict):
        return str(detail.get("message") or detail.get("code") or json.dumps(detail))
    if isinstance(detail, list):
        msgs = []
        for d in detail:
            if isinstance(d, dict):
                loc = ".".join(str(x) for x in d.get("loc", [])[1:] if x != "body")
                msgs.append(f"{loc}: {d.get('msg')}" if loc else str(d.get("msg")))
        return "; ".join(msgs) or f"HTTP {r.status_code}"
    return f"HTTP {r.status_code}"


def _drop_bundles(outs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop a convenience ``.zip`` that only bundles the step's other outputs (split, to-images).

    Chaining continues with the individual files; the final output step can zip them again.
    """
    singles = {o.get("name") for o in outs if not str(o.get("name", "")).lower().endswith(".zip")}
    if not singles:
        return outs
    kept = []
    for o in outs:
        name = str(o.get("name", ""))
        if name.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(store.path(o["file_id"])) as zf:
                    members = {Path(n).name for n in zf.namelist() if not n.endswith("/")}
                if members and members <= singles:
                    continue
            except (HTTPException, OSError, zipfile.BadZipFile):
                pass
        kept.append(o)
    return kept


def _as_principal_app(app: Any, principal: Principal | None) -> Any:
    """Wrap the ASGI app so every in-process request resolves to ``principal``.

    ``auth.get_principal`` caches the caller in ``request.state.folio_principal``, which lives in the
    ASGI scope's ``state`` dict. Pre-seeding it means a long run keeps the identity (and plan) it was
    started with even after the caller's access token expires; it cannot be forged from outside.
    """
    if principal is None:
        return app

    async def wrapped(scope, receive, send):  # noqa: ANN001 - ASGI signature
        if scope.get("type") == "http":
            scope = dict(scope)
            scope["state"] = {**(scope.get("state") or {}), "folio_principal": principal}
        await app(scope, receive, send)

    return wrapped


class _Runner:
    def __init__(
        self,
        app: Any,
        principal: Principal | None,
        headers: dict[str, str],
        progress: ProgressFn,
        catalog: dict[str, dict[str, Any]],
    ) -> None:
        self.app = app
        self.principal = principal
        self.headers = headers
        self.progress = progress
        self.catalog = catalog
        self.timeout = max(5, actions_settings.action_step_timeout)

    async def _call(self, client: httpx.AsyncClient, endpoint: str, body: dict[str, Any], tick: ProgressFn) -> dict:
        deadline = time.monotonic() + self.timeout
        try:
            r = await client.post(endpoint, json=body)
        except Exception as e:  # noqa: BLE001 - transport-level failure inside the app
            raise StepError(f"{type(e).__name__}: {e}") from e
        if r.status_code >= 400:
            raise StepError(_error_text(r))
        try:
            payload = r.json()
        except ValueError as e:
            raise StepError("The endpoint did not return JSON") from e
        if isinstance(payload, dict) and "job_id" in payload and "state" in payload:
            job = payload
            while job.get("state") in ("queued", "running"):
                if time.monotonic() > deadline:
                    raise StepError(f"Timed out after {self.timeout} s waiting for the job")
                tick(float(job.get("progress") or 0.0), str(job.get("message") or ""))
                await asyncio.sleep(0.25)
                jr = await client.get(f"/api/jobs/{job['job_id']}")
                if jr.status_code >= 400:
                    raise StepError(_error_text(jr))
                job = jr.json()
            if job.get("state") == "error":
                raise StepError(str(job.get("error") or "Job failed"))
            payload = job.get("result") or {}
        if not isinstance(payload, dict):
            raise StepError("Unexpected response from the endpoint")
        return payload

    def _body(self, step: StepIn, options: dict[str, Any], ids: list[str], mode: str) -> dict[str, Any]:
        entry = self.catalog.get(step.endpoint)
        if entry is None:
            raise StepError(f"{step.endpoint} is not available on this server")
        accepts = entry["accepts"]
        body = dict(options)
        if mode == "all":
            if not accepts["multiple"]:
                raise StepError(f"{step.endpoint} takes one file at a time; set this step's input mode to 'each'")
            body["file_ids"] = ids
        elif accepts["single"]:
            body["file_id"] = ids[0]
        else:
            body["file_ids"] = ids
        return body

    async def run(
        self,
        steps: list[StepIn],
        items: list[_Item],
        overrides: dict[int, dict[str, Any]],
        *,
        start: int = 0,
        state: _Run | None = None,
        per_file_errors: dict[int, list[str]] | None = None,
        pause: bool = False,
    ) -> tuple:
        """Run ``steps[start:]``. Returns ``(items, state, per_file_errors, paused_index)``.

        With ``pause`` the run stops *at* the next enabled instruction step (``paused_index`` is its
        index and its record has status ``paused``); otherwise instruction steps are skipped.
        """
        transport = httpx.ASGITransport(
            app=_as_principal_app(self.app, self.principal),
            raise_app_exceptions=False,
            client=((self.principal.ip if self.principal else None) or "127.0.0.1", 0),
        )
        state = state or _Run()
        per_file_errors = per_file_errors if per_file_errors is not None else {}
        n = len(steps)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://folio.internal", headers=self.headers, timeout=None
        ) as client:
            for idx in range(start, n):
                step = steps[idx]
                if step.kind == "instruction":
                    rec_i: dict[str, Any] = {
                        "index": idx + 1,
                        "step": step.label or "Instruction",
                        "endpoint": "",
                        "kind": "instruction",
                        "mode": step.input_mode,
                        "status": "skipped",
                        "duration_ms": 0,
                        "calls": 0,
                        "outputs": [],
                        "error": None,
                        "message": step.message,
                    }
                    state.steps.append(rec_i)
                    if state.aborted:
                        rec_i["error"] = "Not run: an earlier step failed"
                    elif not step.enabled:
                        rec_i["error"] = "Step disabled"
                    elif not items:
                        rec_i["error"] = "No files left to process"
                    elif not pause:
                        rec_i["error"] = "Instruction skipped (unattended run)"
                    else:
                        rec_i["status"] = "paused"
                        self.progress(min(0.99, idx / n), f"Step {idx + 1}/{n}: waiting for you to continue")
                        return items, state, per_file_errors, idx
                    continue
                label = step.label or (self.catalog.get(step.endpoint) or {}).get("label") or step.endpoint
                rec: dict[str, Any] = {
                    "index": idx + 1,
                    "step": label,
                    "endpoint": step.endpoint,
                    "mode": step.input_mode,
                    "status": "skipped",
                    "duration_ms": 0,
                    "calls": 0,
                    "outputs": [],
                    "error": None,
                }
                state.steps.append(rec)
                if state.aborted:
                    rec["error"] = "Not run: an earlier step failed"
                    continue
                if not step.enabled:
                    rec["error"] = "Step disabled"
                    continue
                if not items:
                    rec["error"] = "No files left to process"
                    continue
                options = {
                    **step.options,
                    **{k: v for k, v in (overrides.get(idx) or {}).items() if k not in _FILE_KEYS},
                }
                t0 = time.perf_counter()
                groups = [items] if step.input_mode == "all" else [[it] for it in items]
                new_items: list[_Item] = []
                errors: list[str] = []
                data_blobs: list[Any] = []
                for gi, group in enumerate(groups):
                    base = (idx + gi / len(groups)) / n

                    def tick(
                        frac: float,
                        msg: str,
                        _base: float = base,
                        _span: float = 1 / (n * len(groups)),
                        _title: str = f"Step {idx + 1}/{n}: {label}",
                    ) -> None:
                        self.progress(min(0.99, _base + _span * frac), _title + (f" - {msg}" if msg else ""))

                    tick(0.0, group[0].name if len(group) == 1 else f"{len(group)} files")
                    try:
                        body = self._body(step, options, [it.file_id for it in group], step.input_mode)
                        rec["calls"] += 1
                        payload = await self._call(client, step.endpoint, body, tick)
                    except StepError as e:
                        msg = str(e)
                        errors.append(msg if len(group) > 1 else f"{group[0].name}: {msg}")
                        for it in group:
                            per_file_errors.setdefault(it.source, []).append(f"Step {idx + 1} ({label}): {msg}")
                        if step.stop_on_error:
                            state.aborted = True
                            break
                        new_items.extend(group)  # keep going with the unchanged input
                        continue
                    outs = _drop_bundles(payload.get("outputs") or [])
                    for w in payload.get("warnings") or []:
                        state.warnings.append(f"Step {idx + 1} ({label}): {w}")
                    if payload.get("data"):
                        data_blobs.append(payload["data"])
                    if not outs:
                        new_items.extend(group)  # report-only step: pass the files through
                        continue
                    sources = {it.source for it in group}
                    src = sources.pop() if len(sources) == 1 else -1
                    for o in outs:
                        new_items.append(_Item(o["file_id"], o.get("name") or "output", src, True))
                        rec["outputs"].append(o.get("name") or o["file_id"])
                rec["duration_ms"] = int((time.perf_counter() - t0) * 1000)
                if errors:
                    rec["error"] = "; ".join(errors)[:2000]
                    rec["status"] = (
                        "fail" if state.aborted or not new_items or len(errors) == len(groups) else "partial"
                    )
                else:
                    rec["status"] = "pass"
                if data_blobs:
                    blob = data_blobs[0] if len(data_blobs) == 1 else data_blobs
                    if len(json.dumps(blob, default=str)) <= 20_000:
                        rec["data"] = blob
                if state.aborted:
                    items = []  # the remaining steps are reported as skipped
                    continue
                items = new_items
        return items, state, per_file_errors, None


def _slug(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return s[:60] or "action"


def _unique(name: str, taken: set[str]) -> str:
    if name.lower() not in taken:
        taken.add(name.lower())
        return name
    p = Path(name)
    i = 2
    while f"{p.stem} ({i}){p.suffix}".lower() in taken:
        i += 1
    out = f"{p.stem} ({i}){p.suffix}"
    taken.add(out.lower())
    return out


def _render(template: str, values: dict[str, Any]) -> str:
    try:
        return template.format_map(_SafeDict(values))
    except (ValueError, IndexError, AttributeError, KeyError):
        return str(values.get("name", "output"))


def _finalize(
    items: list[_Item], inputs: list[_Item], definition: ActionIn
) -> tuple[list[Any], list[dict[str, Any]], dict[int, list[str]]]:
    """Copy final files under their output names (and zip them when asked)."""
    now = datetime.now()
    action_slug = _slug(definition.name)
    finals = [it for it in items if it.produced]
    by_source: dict[int, list[_Item]] = {}
    for it in finals:
        by_source.setdefault(it.source, []).append(it)
    taken: set[str] = set()
    renamed: list[tuple[_Item, Any]] = []
    names_by_source: dict[int, list[str]] = {}
    template = definition.output.naming
    for src, group in by_source.items():
        src_stem = Path(inputs[src].name).stem if src >= 0 else Path(inputs[0].name).stem if inputs else "output"
        for i, it in enumerate(group, 1):
            ext = Path(it.name).suffix
            if template:
                stem = _render(
                    template,
                    {
                        "name": src_stem,
                        "action": action_slug,
                        "index": i,
                        "n": len(group),
                        "date": now.strftime("%Y-%m-%d"),
                        "time": now.strftime("%H%M%S"),
                        "output": Path(it.name).stem,
                    },
                )
                if len(group) > 1 and "{index}" not in template and "{output}" not in template:
                    stem = f"{stem}_{i}"
                if ext and stem.lower().endswith(ext.lower()):
                    stem = stem[: -len(ext)]
                name = sanitize_filename(stem + ext, default=f"output{ext}")
            else:
                name = it.name
            name = _unique(name, taken)
            sf = store.get(it.file_id)
            if name != sf.name:
                fid, path = store.output_path(name)
                shutil.copyfile(sf.fs_path, path)
                sf = store.register_output(fid, path, sf.content_type)
            renamed.append((it, sf))
            names_by_source.setdefault(src, []).append(sf.name)
    outputs: list[Any] = []
    if definition.output.zip and renamed:
        zip_stem = _render(
            definition.output.zip_name or "{action}",
            {
                "action": action_slug,
                "name": Path(inputs[0].name).stem if inputs else "files",
                "date": now.strftime("%Y-%m-%d"),
                "time": now.strftime("%H%M%S"),
            },
        )
        fid, path = store.output_path(sanitize_filename(f"{zip_stem}.zip", default="action.zip"))
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for _it, sf in renamed:
                zf.write(sf.fs_path, arcname=sf.name)
        outputs.append(file_out(store.register_output(fid, path, "application/zip")))
    else:
        outputs = [file_out(sf) for _it, sf in renamed]
    files = [{"name": sf.name, "size": sf.size, "file_id": sf.file_id} for _it, sf in renamed]
    return outputs, files, names_by_source


@dataclass
class _PausedRun:
    """A step-wise run waiting at an instruction step (kept in memory; see :func:`_park`)."""

    owner: str
    definition: ActionIn
    inputs: list[_Item]
    items: list[_Item]
    state: _Run
    per_file_errors: dict[int, list[str]]
    overrides: dict[int, dict[str, Any]]
    index: int
    elapsed_ms: int
    created: float = field(default_factory=time.monotonic)


# Paused runs live in this process's memory (they hold live upload-store items and closures). This
# matches the rest of the run machinery (the watcher poller is per process too): AM PDF Editor's server is
# one uvicorn worker. Behind several workers, resume must be routed to the same worker (sticky
# sessions); otherwise POST /runs/resume answers 404 and the client restarts the run.
PAUSE_TTL_SECONDS = 3600
MAX_PAUSED_RUNS = 500
_paused: dict[str, _PausedRun] = {}
_paused_lock = threading.Lock()


def _token_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _park(run: _PausedRun) -> str:
    """Store a paused run under a fresh unguessable token (only its sha256 is kept)."""
    token = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _paused_lock:
        for k in [k for k, r in _paused.items() if now - r.created > PAUSE_TTL_SECONDS]:
            _paused.pop(k, None)
        while len(_paused) >= MAX_PAUSED_RUNS:
            _paused.pop(min(_paused, key=lambda k: _paused[k].created), None)
        _paused[_token_key(token)] = run
    return token


def _take(token: str, owner: str) -> _PausedRun:
    """Remove and return the paused run for ``token`` if ``owner`` started it (404 otherwise)."""
    key = _token_key(token)
    with _paused_lock:
        run = _paused.get(key)
        if run is None or not hmac.compare_digest(run.owner.encode(), owner.encode()):
            raise HTTPException(status_code=404, detail="This paused run was not found; start the action again")
        _paused.pop(key, None)
    if time.monotonic() - run.created > PAUSE_TTL_SECONDS:
        raise HTTPException(status_code=410, detail="This paused run expired; start the action again")
    return run


def _segment(
    definition: ActionIn,
    inputs: list[_Item],
    items: list[_Item],
    *,
    principal: Principal | None,
    headers: dict[str, str] | None,
    progress: ProgressFn | None,
    overrides: dict[int, dict[str, Any]],
    app: Any,
    start: int = 0,
    state: _Run | None = None,
    per_file_errors: dict[int, list[str]] | None = None,
    elapsed_ms: int = 0,
    pause: bool = False,
) -> ToolResult:
    app = app or _the_app()
    progress = progress or (lambda _f, _m: None)
    catalog = build_catalog(app)
    runner = _Runner(app, principal, headers or {}, progress, catalog)
    t0 = time.perf_counter()
    items, state, per_file_errors, paused = asyncio.run(
        runner.run(
            definition.steps,
            list(items),
            overrides,
            start=start,
            state=state,
            per_file_errors=per_file_errors,
            pause=pause,
        )
    )
    elapsed = elapsed_ms + int((time.perf_counter() - t0) * 1000)
    if paused is not None:
        step = definition.steps[paused]
        token = _park(
            _PausedRun(
                owner=principal.subject if principal else "",
                definition=definition,
                inputs=inputs,
                items=items,
                state=state,
                per_file_errors=per_file_errors,
                overrides=overrides,
                index=paused,
                elapsed_ms=elapsed,
            )
        )
        current = []
        for it in items:
            with suppress(HTTPException):
                current.append(file_out(store.get(it.file_id)).model_dump())
        data = {
            "action": definition.name,
            "status": "paused",
            "paused_at": paused,
            "step_number": paused + 1,
            "step_count": len(definition.steps),
            "label": step.label or "Instruction",
            "instruction": step.message,
            "resume_token": token,
            "expires_in": PAUSE_TTL_SECONDS,
            "files_in": len(inputs),
            "files_out": 0,
            "duration_ms": elapsed,
            "zipped": False,
            "steps": state.steps,
            "per_file": [],
            "files": [],
            "current": current,
        }
        return ToolResult(outputs=[], data=data, warnings=list(state.warnings))
    progress(0.99, "Writing outputs")
    outputs, files, names_by_source = _finalize(items, inputs, definition)
    per_file: list[dict[str, Any]] = []
    for it in inputs:
        errs = per_file_errors.get(it.source, [])
        outs = names_by_source.get(it.source, [])
        per_file.append(
            {
                "source": it.name,
                "status": "fail" if errs and not outs else "partial" if errs else "pass",
                "outputs": outs,
                "error": "; ".join(errs) or None,
            }
        )
    if -1 in names_by_source:
        per_file.append({"source": "(combined)", "status": "pass", "outputs": names_by_source[-1], "error": None})
    failed = [s for s in state.steps if s["status"] == "fail"]
    partial = [s for s in state.steps if s["status"] == "partial"]
    status = "fail" if state.aborted or (failed and not outputs) else "partial" if failed or partial else "pass"
    warnings = list(state.warnings)
    for s in failed + partial:
        warnings.append(f"Step {s['index']} ({s['step']}) failed: {s['error']}")
    if not outputs and status == "pass":
        warnings.append("No step produced a file; see the step results for reports.")
    data = {
        "action": definition.name,
        "status": status,
        "files_in": len(inputs),
        "files_out": len(files),
        "duration_ms": elapsed,
        "zipped": bool(definition.output.zip and files),
        "steps": state.steps,
        "per_file": per_file,
        "files": files,
    }
    return ToolResult(outputs=outputs, data=data, warnings=warnings)


def execute(
    definition: ActionIn,
    file_ids: list[str],
    *,
    principal: Principal | None,
    headers: dict[str, str] | None = None,
    progress: ProgressFn | None = None,
    overrides: dict[int, dict[str, Any]] | None = None,
    app: Any = None,
    pause_at_instructions: bool = False,
) -> ToolResult:
    """Run ``definition`` over ``file_ids`` (blocking; call from a worker thread).

    With ``pause_at_instructions`` the run stops at the first enabled instruction step and the result
    has ``data.status == "paused"`` with a ``resume_token`` for :func:`resume`; without it (watched
    folders, AI actions) instruction steps are skipped.
    """
    inputs = [_Item(fid, store.get(fid).name, i) for i, fid in enumerate(file_ids)]
    return _segment(
        definition,
        inputs,
        list(inputs),
        principal=principal,
        headers=headers,
        progress=progress,
        overrides=overrides or {},
        app=app,
        pause=pause_at_instructions,
    )


def resume(
    run: _PausedRun,
    *,
    principal: Principal | None,
    headers: dict[str, str] | None = None,
    progress: ProgressFn | None = None,
    app: Any = None,
) -> ToolResult:
    """Confirm the instruction ``run`` waits at and run on to the next one (or the end)."""
    rec = next((r for r in run.state.steps if r.get("index") == run.index + 1 and r.get("status") == "paused"), None)
    if rec is not None:
        rec["status"], rec["error"], rec["confirmed"] = "pass", None, True
    return _segment(
        run.definition,
        run.inputs,
        run.items,
        principal=principal,
        headers=headers,
        progress=progress,
        overrides=run.overrides,
        app=app,
        start=run.index + 1,
        state=run.state,
        per_file_errors=run.per_file_errors,
        elapsed_ms=run.elapsed_ms,
        pause=True,
    )


def _forward_headers(request: Request) -> dict[str, str]:
    out: dict[str, str] = {}
    for h in ("authorization", "x-forwarded-for", "x-am-device", "x-am-fp", "cookie"):
        v = request.headers.get(h)
        if v:
            out[h] = v
    if "x-forwarded-for" not in out and request.client:
        out["x-forwarded-for"] = request.client.host
    return out


def _check_overrides(overrides: dict[int, dict[str, Any]], n_steps: int) -> None:
    bad = [i for i in overrides if i < 0 or i >= n_steps]
    if bad:
        raise HTTPException(
            status_code=422, detail=f"overrides refer to step index {bad[0]}; the action has {n_steps} steps (0-based)"
        )


def _webhook_owner(subject: str | None) -> str | None:
    """The webhook owner for a principal subject (mirrors ``webhooks.owner_of``)."""
    if subject and not subject.startswith("ip:"):
        return subject
    return "local" if not settings.accounts_enabled else subject


def emit_run_completed(subject: str | None, data: dict[str, Any]) -> None:
    """Fire ``watch.run.completed`` to the owner's webhooks (best effort; never raises)."""
    owner = _webhook_owner(subject)
    if not owner:
        return
    try:
        from . import webhooks  # noqa: PLC0415 - optional module, read-only use

        webhooks.emit(owner, "watch.run.completed", data)
    except Exception:  # noqa: BLE001
        log.debug("Could not emit watch.run.completed", exc_info=True)


def _run_summary(result: ToolResult, source: str, **extra: Any) -> dict[str, Any]:
    d = result.data or {}
    return {
        "source": source,
        "action": d.get("action"),
        "status": d.get("status"),
        "files_in": d.get("files_in"),
        "files_out": d.get("files_out"),
        "duration_ms": d.get("duration_ms"),
        "outputs": [{"name": o.name, "file_id": o.file_id, "size": o.size} for o in result.outputs],
        **extra,
    }


def _check_override_steps(overrides: dict[int, dict[str, Any]], definition: ActionIn) -> None:
    for i in overrides:
        if definition.steps[i].kind == "instruction":
            raise HTTPException(status_code=422, detail=f"Step {i + 1} is an instruction; it has no options")


def _submit_run(
    request: Request,
    principal: Principal,
    definition: ActionIn,
    ids: list[str],
    overrides: dict[int, dict[str, Any]],
    pause: bool = False,
) -> JobOut:
    _check_overrides(overrides, len(definition.steps))
    _check_override_steps(overrides, definition)
    app = _the_app(request)
    headers = _forward_headers(request)

    def work(progress: ProgressFn) -> ToolResult:
        progress(0.0, f"Starting {definition.name}")
        result = execute(
            definition,
            ids,
            principal=principal,
            headers=headers,
            progress=progress,
            overrides=overrides,
            app=app,
            pause_at_instructions=pause,
        )
        if (result.data or {}).get("status") != "paused":
            emit_run_completed(principal.subject, _run_summary(result, "run"))
        return result

    return _run_jobs.submit(work)


# ---- samples --------------------------------------------------------------------------------

SAMPLES: list[dict[str, Any]] = [
    {
        "id": "archive",
        "name": "Archive (OCR → PDF/A → compress)",
        "description": "Make scans searchable, convert to PDF/A-2b for long-term archiving, then compress losslessly.",
        "steps": [
            {"endpoint": "/api/ocr/pdf", "options": {"language": "eng", "deskew": True, "rotate": True}},
            {"endpoint": "/api/convert/pdf-to-pdfa", "options": {"level": "2b"}},
            {"endpoint": "/api/optimize/compress", "options": {"level": "low"}},
        ],
        "output": {"naming": "{name}_archived", "zip": False},
    },
    {
        "id": "publish",
        "name": "Publish (compress → watermark → protect)",
        "description": "Shrink for the web, stamp a light copyright watermark and lock editing with a permissions "
        "password.",
        "steps": [
            {"endpoint": "/api/optimize/compress", "options": {"level": "medium"}},
            {
                "endpoint": "/api/edit/watermark",
                "options": {
                    "text": "© Your Company",
                    "opacity": 0.15,
                    "font_size": 48,
                    "rotation": 45,
                    "color": "#808080",
                },
            },
            {
                "endpoint": "/api/security/protect",
                "options": {
                    "owner_password": "change-me",
                    "allow_print": True,
                    "allow_copy": False,
                    "allow_modify": False,
                },
                "label": "Protect (change the permissions password!)",
            },
        ],
        "output": {"naming": "{name}_published", "zip": False},
    },
    {
        "id": "legal-production",
        "name": "Legal production (Bates → flatten → sanitize)",
        "description": "Bates-number the whole set continuously, flatten annotations and form fields, then strip "
        "hidden data.",
        "steps": [
            {
                "endpoint": "/api/legal/bates",
                "options": {"prefix": "PROD", "digits": 6, "start": 1},
                "input_mode": "all",
            },
            {"endpoint": "/api/optimize/flatten", "options": {}},
            {
                "endpoint": "/api/security/sanitize",
                "options": {"metadata": True, "javascript": True, "attachments": True},
            },
        ],
        "output": {"naming": "{name}_{action}", "zip": True, "zip_name": "production_{date}"},
    },
    {
        "id": "clean-scan",
        "name": "Clean scan (enhance → OCR)",
        "description": "Deskew, despeckle and boost contrast of scanned pages, then add a searchable OCR text layer.",
        "steps": [
            {
                "endpoint": "/api/scan/enhance",
                "alternatives": ["/api/scan/clean", "/api/scan/enhance-pages"],
                "options": {},
            },
            {"endpoint": "/api/ocr/pdf", "options": {"language": "eng", "deskew": True, "clean": True}},
        ],
        "output": {"naming": "{name}_clean", "zip": False},
    },
    {
        "id": "accessible",
        "name": "Accessible (autotag → check)",
        "description": "Add a tag structure for screen readers, then run the accessibility checker and report the "
        "result.",
        "steps": [
            {
                "endpoint": "/api/accessibility/autotag",
                "alternatives": ["/api/accessibility/auto-tag", "/api/accessibility-fix/autotag", "/api/a11y/autotag"],
                "options": {},
            },
            {
                "endpoint": "/api/accessibility/check",
                "alternatives": ["/api/accessibility/full-check", "/api/review/accessibility"],
                "options": {},
            },
        ],
        "output": {"naming": "{name}_accessible", "zip": False},
    },
]
_SAMPLES_BY_ID = {s["id"]: s for s in SAMPLES}


def _resolve_sample(sample: dict[str, Any], catalog: dict[str, dict[str, Any]]) -> tuple[ActionIn, list[bool]]:
    steps, available = [], []
    for s in sample["steps"]:
        candidates = [s["endpoint"], *s.get("alternatives", [])]
        chosen = next((c for c in candidates if c in catalog), s["endpoint"])
        available.append(chosen in catalog)
        steps.append({k: v for k, v in s.items() if k != "alternatives"} | {"endpoint": chosen})
    definition = ActionIn.model_validate({**sample, "steps": steps})
    return definition, available


# ---- persistence helpers ----------------------------------------------------------------------


def _out(row: SavedAction, warnings: list[str] | None = None) -> ActionOut:
    return ActionOut(
        id=row.id,
        name=row.name,
        description=row.description or "",
        steps=[StepIn.model_validate(s) for s in row.steps or []],
        output=OutputSpec.model_validate(row.output or {}),
        source=row.source,
        created=iso(row.created_at),
        updated=iso(row.updated_at),
        warnings=warnings or [],
    )


def _dump(definition: ActionIn) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return [s.model_dump() for s in definition.steps], definition.output.model_dump()


def _owned(db: Session, action_id: str, principal: Principal) -> SavedAction:
    row = db.get(SavedAction, action_id) if valid_uuid(action_id) else None
    if row is None or row.owner != principal.subject:
        raise HTTPException(status_code=404, detail="Action not found")
    return row


def _org_refs(db: Session, principal: Principal) -> list[dict[str, Any]]:
    """Actions shared with the caller's organizations (``teams.shared_refs``; [] without teams)."""
    if principal.user is None or not settings.accounts_enabled:
        return []
    try:
        from . import teams  # noqa: PLC0415 - optional module; read-only use
    except Exception:  # noqa: BLE001
        return []
    try:
        return list(teams.shared_refs(db, principal.user, "action"))
    except Exception as e:  # noqa: BLE001 - a broken teams module must not hide the user's own actions
        log.warning("Could not read organization-shared actions: %s", e)
        return []


def _shared_info(ref: dict[str, Any]) -> dict[str, Any]:
    return {
        "org_id": ref.get("org_id"),
        "org_name": ref.get("org_name"),
        "shared_by": str(ref.get("shared_by") or ""),
        "label": ref.get("label"),
    }


def _same_user(a: Any, b: Any) -> bool:
    """User ids may come back as uuid strings with or without dashes (SQLite CHAR(32))."""
    na, nb = valid_uuid(str(a or "")), valid_uuid(str(b or ""))
    return bool(na and nb and na == nb)


def _shared_row(db: Session, action_id: str, principal: Principal) -> tuple[SavedAction, dict[str, Any]] | None:
    """The action if it is shared with one of the caller's orgs and still belongs to its sharer."""
    if not valid_uuid(action_id):
        return None
    for ref in _org_refs(db, principal):
        if str(ref.get("ref_id")) != action_id:
            continue
        row = db.get(SavedAction, action_id)
        if row is not None and _share_still_valid(db, principal, row, ref):
            return row, ref
    return None


def _share_still_valid(db: Session, principal: Principal, row: SavedAction, ref: dict[str, Any]) -> bool:
    """Whether an org share of ``row`` still grants the caller access.

    The sharer must still own the action (it may have been deleted or reassigned) and must still be
    a member of the organization it was shared with. ``teams.can_use_shared`` checks both; the local
    owner check is kept as a second guard (and as the whole check if teams lacks the helper).
    """
    if not _same_user(row.owner, ref.get("shared_by")):
        return False
    try:
        from . import teams  # noqa: PLC0415 - optional module; read-only use
    except Exception:  # noqa: BLE001
        return False
    check = getattr(teams, "can_use_shared", None)
    if check is None:
        return True
    try:
        share = check(db, principal.user, "action", row.id)
    except Exception as e:  # noqa: BLE001 - fail closed
        log.warning("Could not verify an organization share: %s", e)
        return False
    if share is None:
        return False
    # can_use_shared returns one valid share; accept this ref only if it is for that org (another
    # ref of the same action, for an org the sharer is still in, is checked on its own turn).
    org = str(ref.get("org_id") or "")
    return not org or str(getattr(share, "org_id", "")) == org


def _readable(db: Session, action_id: str, principal: Principal) -> tuple[SavedAction, dict[str, Any] | None]:
    """An action the caller owns, or one shared with their organization (read-only). 404 otherwise."""
    row = db.get(SavedAction, action_id) if valid_uuid(action_id) else None
    if row is not None and row.owner == principal.subject:
        return row, None
    shared = _shared_row(db, action_id, principal)
    if shared is None:
        raise HTTPException(status_code=404, detail="Action not found")
    return shared


def _out_shared(row: SavedAction, ref: dict[str, Any] | None) -> ActionOut:
    out = _out(row)
    if ref is not None:
        out.shared = _shared_info(ref)
        out.read_only = True
    return out


def _definition(row: SavedAction) -> ActionIn:
    return ActionIn.model_validate(
        {"name": row.name, "description": row.description or "", "steps": row.steps, "output": row.output or {}}
    )


def _save_new(db: Session, owner: str, definition: ActionIn, source: str | None = None) -> SavedAction:
    steps, output = _dump(definition)
    row = SavedAction(
        owner=owner, name=definition.name, description=definition.description, steps=steps, output=output, source=source
    )
    db.add(row)
    db.flush()
    return row


# ---- routes: catalog & samples (static paths first) --------------------------------------------


@asynccontextmanager
async def _lifespan(app: Any):
    """Start the watched-folder poller with the app (merged into the app lifespan by include_router)."""
    global _APP
    _APP = app
    task = asyncio.create_task(_poller()) if actions_settings.watch_enabled else None
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task


router = APIRouter(prefix="/api/actions", tags=["actions"], lifespan=_lifespan)


@router.get("/catalog")
def catalog(request: Request):
    """Chainable tool endpoints with their option schemas, for the action builder."""
    entries = build_catalog(_the_app(request))
    return {"steps": list(entries.values()), "count": len(entries)}


@router.get("/samples")
def samples(request: Request):
    cat = build_catalog(_the_app(request))
    out = []
    for s in SAMPLES:
        definition, available = _resolve_sample(s, cat)
        steps = [d.model_dump() | {"available": ok} for d, ok in zip(definition.steps, available, strict=True)]
        out.append(
            {
                "id": s["id"],
                "name": definition.name,
                "description": definition.description,
                "steps": steps,
                "output": definition.output.model_dump(),
                "available": all(available),
            }
        )
    return {"samples": out}


@router.post("/samples/{sample_id}/install", response_model=ActionOut)
def install_sample(
    sample_id: str, request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    sample = _SAMPLES_BY_ID.get(sample_id)
    if sample is None:
        raise HTTPException(status_code=404, detail="Sample action not found")
    cat = build_catalog(_the_app(request))
    definition, _available = _resolve_sample(sample, cat)
    row = _save_new(db, principal.subject, definition, source=sample_id)
    return _out(row, _step_warnings(definition.steps, cat))


# ---- routes: import / ad-hoc run --------------------------------------------------------------

_EXPORT_FORMAT = "folio-action"


def _parse_import(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("actions"), list):
        items = payload["actions"]
    elif isinstance(payload, list):
        items = payload
    else:
        items = [payload]
    out = []
    for it in items:
        if not isinstance(it, dict):
            raise HTTPException(status_code=422, detail="Each imported action must be a JSON object")
        if isinstance(it.get("action"), dict):  # {"format": ..., "action": {...}}
            it = it["action"]
        fmt = it.get("format")
        if fmt not in (None, _EXPORT_FORMAT):
            raise HTTPException(status_code=422, detail=f"Unsupported action format {fmt!r}")
        out.append({k: it[k] for k in ("name", "description", "steps", "output") if k in it})
    if not out:
        raise HTTPException(status_code=422, detail="The file contains no actions")
    if len(out) > 100:
        raise HTTPException(status_code=422, detail="Import at most 100 actions at a time")
    return out


@router.post("/import")
def import_actions(
    req: ImportRequest, request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Import actions exported by AM PDF Editor (one action, a list, or ``{"actions": [...]}``)."""
    if req.action is not None:
        payload: Any = req.action
    elif req.json_file_id:
        sf = store.get(req.json_file_id)
        if sf.size > 2 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Action files must be smaller than 2 MB")
        try:
            payload = json.loads(sf.fs_path.read_text(encoding="utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as e:
            raise HTTPException(status_code=422, detail=f"{sf.name} is not a valid action JSON file: {e}") from e
    else:
        raise HTTPException(status_code=400, detail="Provide json_file_id (an uploaded .json file) or action")
    raw_items = _parse_import(payload)
    definitions: list[ActionIn] = []
    for i, raw in enumerate(raw_items, 1):
        if req.name and len(raw_items) == 1:
            raw["name"] = req.name
        try:
            definitions.append(ActionIn.model_validate(raw))
        except ValidationError as e:
            first = e.errors()[0]
            loc = ".".join(str(x) for x in first.get("loc", []))
            raise HTTPException(status_code=422, detail=f"Action {i}: {loc}: {first.get('msg')}") from e
    cat = build_catalog(_the_app(request))
    imported = []
    for d in definitions:
        row = _save_new(db, principal.subject, d)
        imported.append(_out(row, _step_warnings(d.steps, cat)))
    return {"imported": imported, "count": len(imported)}


@router.post("/run-adhoc", response_model=JobOut)
def run_adhoc(
    req: AdhocRunRequest, request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Run steps (or a saved action by ``action_id``) without saving anything. Returns a job."""
    if req.action_id:
        definition = _definition(_readable(db, req.action_id, principal)[0])
    else:
        raw_steps: Any = req.steps
        if isinstance(raw_steps, str):
            try:
                raw_steps = json.loads(raw_steps) if raw_steps.strip() else None
            except ValueError as e:
                raise HTTPException(status_code=422, detail=f"steps is not valid JSON: {e}") from e
        if isinstance(raw_steps, dict) and "steps" in raw_steps:  # a pasted exported action
            raw_steps = raw_steps["steps"]
        if not raw_steps:
            raise HTTPException(status_code=400, detail="Provide steps or action_id")
        output = req.output or OutputSpec()
        try:
            definition = ActionIn.model_validate(
                {"name": req.name or "action", "steps": raw_steps, "output": output.model_dump()}
            )
        except ValidationError as e:
            first = e.errors()[0]
            loc = ".".join(str(x) for x in first.get("loc", []))
            raise HTTPException(status_code=422, detail=f"{loc}: {first.get('msg')}") from e
    # Flat overrides from the generic tool form. For a saved action an empty name template or an
    # unticked "zip" box means "keep the action's own setting".
    saved = bool(req.action_id)
    set_naming = req.naming is not None and (bool(req.naming.strip()) or not saved)
    set_zip = req.zip is not None and (req.zip or not saved)
    if set_naming or set_zip:
        out = definition.output.model_copy()
        if set_naming and req.naming is not None:
            try:
                out.naming = _check_template(req.naming.strip())
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e)) from e
        if set_zip and req.zip is not None:
            out.zip = req.zip
        definition = definition.model_copy(update={"output": out})
    return _submit_run(request, principal, definition, req.ids(), req.overrides, req.pause_at_instructions)


@router.post("/runs/resume", response_model=JobOut)
def resume_run(req: ResumeRequest, request: Request, principal: Principal = Depends(get_principal)):
    """Continue a step-wise run past the instruction it paused at. Returns a job like ``/run``."""
    run = _take(req.resume_token, principal.subject)
    app = _the_app(request)
    headers = _forward_headers(request)

    def work(progress: ProgressFn) -> ToolResult:
        progress(run.index / max(1, len(run.definition.steps)), f"Continuing {run.definition.name}")
        result = resume(run, principal=principal, headers=headers, progress=progress, app=app)
        if (result.data or {}).get("status") != "paused":
            emit_run_completed(principal.subject, _run_summary(result, "run"))
        return result

    return _run_jobs.submit(work)


@router.post("/runs/discard")
def discard_run(req: ResumeRequest, principal: Principal = Depends(get_principal)):
    """Stop a paused run (its intermediate files expire with the file store)."""
    _take(req.resume_token, principal.subject)
    return {"discarded": True}


# ---- routes: watched folders ------------------------------------------------------------------

STABLE_POLLS = 2
_SKIP_SUFFIXES = (".tmp", ".part", ".crdownload", ".partial", ".download")


@dataclass
class _Folder:
    id: str
    origin: Literal["env", "db"]
    owner: str | None
    path: str
    action_id: str
    output_path: str
    pattern: str = "*.pdf"
    delete_source: bool = False
    poll_seconds: int = 10
    enabled: bool = True

    @property
    def key(self) -> str:
        return f"{self.origin}:{self.id}"

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "origin": self.origin,
            "path": self.path,
            "action_id": self.action_id,
            "output_path": self.output_path,
            "pattern": self.pattern,
            "delete_source": self.delete_source,
            "poll_seconds": self.poll_seconds,
            "enabled": self.enabled,
        }


def _env_folders() -> list[_Folder]:
    return [
        _Folder(
            id=f"env-{i + 1}",
            origin="env",
            owner=c.owner,
            path=c.path,
            action_id=c.action_id,
            output_path=c.output_path,
            pattern=c.pattern,
            delete_source=c.delete_source,
            poll_seconds=c.poll_seconds,
        )
        for i, c in enumerate(actions_settings.watch_folders)
    ]


def _db_folder(r: WatchFolder) -> _Folder:
    return _Folder(
        id=r.id,
        origin="db",
        owner=r.owner,
        path=r.path,
        action_id=r.action_id,
        output_path=r.output_path,
        pattern=r.pattern or "*.pdf",
        delete_source=r.delete_source,
        poll_seconds=r.poll_seconds,
        enabled=r.enabled,
    )


def effective_folders() -> list[_Folder]:
    """The env list when configured, otherwise every enabled UI-configured folder."""
    env = _env_folders()
    if env:
        return env
    with session_scope() as s:
        return [_db_folder(r) for r in s.scalars(select(WatchFolder)).all()]


def _runtime_config_allowed() -> tuple[bool, str]:
    if actions_settings.watch_folders:
        return False, "Watched folders are configured by FOLIO_WATCH_FOLDERS on this server."
    if settings.multi_tenant and not actions_settings.watch_roots:
        return False, "Watched folders are available on self-hosted and desktop installs (or set FOLIO_WATCH_ROOTS)."
    return True, ""


def _within_roots(p: Path) -> bool:
    roots = actions_settings.watch_roots
    if not roots:
        return True
    for r in roots:
        try:
            p.relative_to(Path(r).expanduser().resolve())
            return True
        except ValueError:
            continue
    return False


def _validate_folder(body: WatchFolderIn, principal: Principal, db: Session) -> WatchFolderIn:
    src = Path(body.path).expanduser()
    dst = Path(body.output_path).expanduser()
    if not src.is_absolute() or not dst.is_absolute():
        raise HTTPException(status_code=422, detail="Use absolute paths for the watched folder and the output folder")
    src, dst = src.resolve(), dst.resolve()
    if not src.is_dir():
        raise HTTPException(status_code=422, detail=f"Watched folder {src} does not exist")
    if src == dst:
        raise HTTPException(status_code=422, detail="The output folder must differ from the watched folder")
    if not (_within_roots(src) and _within_roots(dst)):
        raise HTTPException(status_code=403, detail="Folders must be inside one of the configured FOLIO_WATCH_ROOTS")
    try:
        dst.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise HTTPException(status_code=422, detail=f"Cannot create the output folder: {e}") from e
    if body.action_id.startswith("sample:"):
        if body.action_id[7:] not in _SAMPLES_BY_ID:
            raise HTTPException(status_code=404, detail="Sample action not found")
    else:
        _owned(db, body.action_id, principal)
    return body.model_copy(update={"path": str(src), "output_path": str(dst)})


class _Watcher:
    """Polls watched folders. :meth:`scan_once` is the unit the background task repeats."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: deque[dict[str, Any]] = deque(maxlen=200)
        self.pending: dict[str, dict[str, tuple[str, int]]] = {}
        self.last_scan: dict[str, float] = {}
        self.errors: dict[str, str] = {}
        self._processed: dict[str, dict[str, str]] | None = None
        # Number of live poller tasks. Several app lifespans can overlap (e.g. two TestClients, or an
        # app restarted in-process); the poller counts as running while any of them is alive.
        self.pollers = 0

    @property
    def running(self) -> bool:
        return self.pollers > 0

    # -- persistence --
    @property
    def state_path(self) -> Path:
        return store.root / "watch_state.json"

    @property
    def log_path(self) -> Path:
        return store.root / "watch.log"

    def processed(self) -> dict[str, dict[str, str]]:
        if self._processed is None:
            try:
                self._processed = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._processed = {}
        return self._processed

    def _save_state(self) -> None:
        try:
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.processed()), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            log.exception("Could not write the watched-folder state")

    def log_event(self, event: dict[str, Any]) -> None:
        self.events.appendleft(event)
        try:
            if self.log_path.exists() and self.log_path.stat().st_size > 5 * 1024 * 1024:
                self.log_path.replace(self.log_path.with_suffix(".log.1"))
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, default=str) + "\n")
        except OSError:
            log.exception("Could not write watch.log")

    def recent(self, limit: int = 200) -> list[dict[str, Any]]:
        if self.events:
            return list(self.events)[:limit]
        try:  # after a restart, show the tail of the log
            lines = self.log_path.read_text(encoding="utf-8").splitlines()[-limit:]
        except OSError:
            return []
        out = []
        for line in reversed(lines):
            with suppress(ValueError):
                out.append(json.loads(line))
        return out

    # -- scanning --
    def scan_once(self, folders: list[_Folder] | None = None, *, force: bool = False) -> list[dict[str, Any]]:
        """Scan due folders once; process files whose size and mtime were stable for two polls.

        Returns the events produced by this scan. ``folders`` (and ``force``) let callers scan an
        explicit list regardless of each folder's poll interval.
        """
        with self.lock:
            explicit = folders is not None
            folders = folders if explicit else effective_folders()
            now = time.monotonic()
            produced: list[dict[str, Any]] = []
            for f in folders:
                if not f.enabled:
                    continue
                if not (force or explicit) and now - self.last_scan.get(f.key, 0.0) < f.poll_seconds:
                    continue
                self.last_scan[f.key] = now
                try:
                    produced.extend(self._scan_folder(f))
                    self.errors.pop(f.key, None)
                except Exception as e:  # noqa: BLE001 - one broken folder must not stop the others
                    msg = f"{type(e).__name__}: {e}"
                    if self.errors.get(f.key) != msg:
                        self.errors[f.key] = msg
                        self.log_event(self._event(f, None, "fail", error=msg))
            return produced

    def _event(self, f: _Folder, name: str | None, status: str, **extra: Any) -> dict[str, Any]:
        return {
            "time": datetime.now().isoformat(timespec="seconds"),
            "folder_id": f.id,
            "folder": f.path,
            "owner": f.owner,
            "file": name,
            "status": status,
            **extra,
        }

    def _scan_folder(self, f: _Folder) -> list[dict[str, Any]]:
        root = Path(f.path)
        if not root.is_dir():
            raise FileNotFoundError(f"Watched folder {root} does not exist")
        done = self.processed().setdefault(f.key, {})
        pending = self.pending.setdefault(f.key, {})
        ready: list[tuple[Path, str]] = []
        seen: set[str] = set()
        pattern = (f.pattern or "*").lower()
        for entry in sorted(root.iterdir()):
            name = entry.name
            low = name.lower()
            if low.startswith((".", "~$")) or low.endswith(_SKIP_SUFFIXES) or not entry.is_file():
                continue
            if not any(fnmatch.fnmatch(low, p.strip()) for p in pattern.split(";") if p.strip()):
                continue
            seen.add(name)
            st = entry.stat()
            sig = f"{st.st_size}:{st.st_mtime_ns}"
            if done.get(name) == sig:
                continue
            prev = pending.get(name)
            count = prev[1] + 1 if prev and prev[0] == sig else 1
            pending[name] = (sig, count)
            if count >= STABLE_POLLS and st.st_size > 0:
                ready.append((entry, sig))
        for name in list(pending):
            if name not in seen:
                pending.pop(name, None)
        events = []
        for entry, sig in ready:
            events.append(self._process(f, entry))
            pending.pop(entry.name, None)
            done[entry.name] = sig
            self._save_state()
        for name in list(done):  # forget files that were removed
            if name not in seen:
                done.pop(name, None)
        return events

    def _process(self, f: _Folder, entry: Path) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            with entry.open("rb"):
                pass  # still locked by the writer (Windows) -> retried on a later poll via the error path
            definition = _folder_action(f)
            sf = store.register_existing(entry)
            result = execute(definition, [sf.file_id], principal=_folder_principal(f.owner))
            out_dir = Path(f.output_path)
            out_dir.mkdir(parents=True, exist_ok=True)
            taken = {p.name.lower() for p in out_dir.iterdir()}
            written = []
            for o in result.outputs:
                src = store.get(o.file_id)
                name = _unique(src.name, taken)
                shutil.copyfile(src.fs_path, out_dir / name)
                written.append(name)
            status = str(result.data.get("status", "pass"))
            if f.delete_source and status == "pass":
                with suppress(OSError):
                    entry.unlink()
            failed = [s for s in result.data.get("steps", []) if s.get("status") in ("fail", "partial")]
            event = self._event(
                f,
                entry.name,
                status,
                outputs=written,
                duration_ms=int((time.perf_counter() - t0) * 1000),
                error="; ".join(str(s.get("error")) for s in failed) or None,
            )
            emit_run_completed(
                f.owner,
                _run_summary(result, "watch", folder_id=f.id, file=entry.name, written=written, error=event["error"]),
            )
        except Exception as e:  # noqa: BLE001
            detail = e.detail if isinstance(e, HTTPException) else f"{type(e).__name__}: {e}"
            event = self._event(
                f, entry.name, "fail", outputs=[], duration_ms=int((time.perf_counter() - t0) * 1000), error=str(detail)
            )
        self.log_event(event)
        return event


watcher = _Watcher()


def _folder_action(f: _Folder) -> ActionIn:
    if f.action_id.startswith("sample:"):
        sample = _SAMPLES_BY_ID.get(f.action_id[7:])
        if sample is None:
            raise HTTPException(status_code=404, detail=f"Sample action {f.action_id} not found")
        return _resolve_sample(sample, build_catalog(_the_app()))[0]
    with session_scope() as s:
        row = s.get(SavedAction, f.action_id) if valid_uuid(f.action_id) else None
        if row is None or (f.owner is not None and row.owner != f.owner):
            raise HTTPException(status_code=404, detail=f"Action {f.action_id} not found")
        return _definition(row)


def _folder_principal(owner: str | None) -> Principal:
    """The identity a watched folder's steps run as."""
    if owner and owner.startswith("ip:"):
        return Principal(user=None, ip=owner[3:] or "127.0.0.1", via="watch")
    uid = valid_uuid(owner) if owner else None
    if uid:
        with session_scope() as s:
            user = s.get(User, uid)
            if user is not None:
                s.expunge(user)
                return Principal(user=user, ip="127.0.0.1", via="watch")
    return Principal(user=None, ip="127.0.0.1", via="watch")


async def _poller() -> None:
    watcher.pollers += 1
    try:
        while True:
            tick = 30.0
            try:
                folders = await asyncio.to_thread(effective_folders)
                active = [f for f in folders if f.enabled]
                if active:
                    await asyncio.to_thread(watcher.scan_once, None)
                    tick = float(max(1, min(10, min(f.poll_seconds for f in active))))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Watched-folder scan failed")
            await asyncio.sleep(tick)
    finally:
        watcher.pollers = max(0, watcher.pollers - 1)


def _visible(f: _Folder, principal: Principal) -> bool:
    if f.owner == principal.subject:
        return True
    return f.owner is None and not settings.multi_tenant


@router.get("/watch/status")
def watch_status(principal: Principal = Depends(get_principal)):
    allowed, reason = _runtime_config_allowed()
    try:
        folders = [f for f in effective_folders() if _visible(f, principal)]
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Could not read watched folders: {e}") from e
    keys = {f.id for f in folders}
    rows = []
    for f in folders:
        rows.append(
            f.public()
            | {
                "pending": len(watcher.pending.get(f.key, {})),
                "processed": len(watcher.processed().get(f.key, {})),
                "error": watcher.errors.get(f.key),
            }
        )
    events = [e for e in watcher.recent() if e.get("folder_id") in keys]
    return {
        "enabled": actions_settings.watch_enabled,
        "poller_running": watcher.running,
        "source": "env" if actions_settings.watch_folders else "db",
        "runtime_config": allowed,
        "runtime_config_reason": reason or None,
        "settings_error": _settings_error,
        "log_path": str(watcher.log_path),
        "folders": rows,
        "events": events[:100],
    }


@router.get("/watch/folders")
def list_watch_folders(principal: Principal = Depends(get_principal)):
    return {"folders": [f.public() for f in effective_folders() if _visible(f, principal)]}


def _ensure_runtime_allowed() -> None:
    allowed, reason = _runtime_config_allowed()
    if not allowed:
        raise HTTPException(status_code=409 if actions_settings.watch_folders else 403, detail=reason)


@router.post("/watch/folders")
def create_watch_folder(
    body: WatchFolderIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    _ensure_runtime_allowed()
    body = _validate_folder(body, principal, db)
    row = WatchFolder(owner=principal.subject, **body.model_dump())
    db.add(row)
    db.flush()
    return _db_folder(row).public()


def _owned_folder(db: Session, folder_id: str, principal: Principal) -> WatchFolder:
    row = db.get(WatchFolder, folder_id) if valid_uuid(folder_id) else None
    if row is None or row.owner != principal.subject:
        raise HTTPException(status_code=404, detail="Watched folder not found")
    return row


@router.put("/watch/folders/{folder_id}")
def update_watch_folder(
    folder_id: str, body: WatchFolderIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    _ensure_runtime_allowed()
    row = _owned_folder(db, folder_id, principal)
    body = _validate_folder(body, principal, db)
    for k, v in body.model_dump().items():
        setattr(row, k, v)
    db.flush()
    return _db_folder(row).public()


@router.delete("/watch/folders/{folder_id}")
def delete_watch_folder(folder_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    _ensure_runtime_allowed()
    row = _owned_folder(db, folder_id, principal)
    db.delete(row)
    with watcher.lock:
        watcher.processed().pop(f"db:{folder_id}", None)
        watcher.pending.pop(f"db:{folder_id}", None)
    return {"deleted": folder_id}


@router.post("/watch/scan")
def scan_now(principal: Principal = Depends(get_principal)):
    """Scan the caller's watched folders immediately (files still need two stable polls)."""
    folders = [f for f in effective_folders() if _visible(f, principal)]
    events = watcher.scan_once(folders, force=True)
    return {"scanned": len(folders), "events": events}


# ---- routes: action CRUD (parametrised paths last) ----------------------------------------------


@router.get("")
def list_actions(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """The caller's actions, then actions shared with their organizations (tagged ``shared``)."""
    rows = db.scalars(
        select(SavedAction).where(SavedAction.owner == principal.subject).order_by(SavedAction.updated_at.desc())
    ).all()
    own_ids = {r.id for r in rows}
    shared: list[ActionOut] = []
    seen: set[str] = set()
    for ref in _org_refs(db, principal):
        rid = str(ref.get("ref_id") or "")
        if rid in own_ids or rid in seen or not valid_uuid(rid):
            continue
        row = db.get(SavedAction, rid)
        if row is None or not _share_still_valid(db, principal, row, ref):
            continue
        seen.add(rid)
        try:
            shared.append(_out_shared(row, ref))
        except ValidationError:  # a stored action that no longer validates is skipped, not fatal
            continue
    return {"actions": [_out(r) for r in rows] + shared, "shared_count": len(shared)}


@router.post("", response_model=ActionOut)
def create_action(
    body: ActionIn, request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    row = _save_new(db, principal.subject, body)
    return _out(row, _step_warnings(body.steps, build_catalog(_the_app(request))))


@router.get("/{action_id}", response_model=ActionOut)
def get_action(action_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row, ref = _readable(db, action_id, principal)
    return _out_shared(row, ref)


@router.put("/{action_id}", response_model=ActionOut)
def update_action(
    action_id: str,
    body: ActionIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    row = _owned(db, action_id, principal)
    row.name, row.description = body.name, body.description
    row.steps, row.output = _dump(body)
    db.flush()
    return _out(row, _step_warnings(body.steps, build_catalog(_the_app(request))))


@router.delete("/{action_id}")
def delete_action(action_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row = _owned(db, action_id, principal)
    in_use = db.scalars(select(WatchFolder).where(WatchFolder.action_id == action_id)).first()
    if in_use is not None:
        raise HTTPException(
            status_code=409, detail=f"A watched folder ({in_use.path}) uses this action; remove it first"
        )
    db.delete(row)
    return {"deleted": action_id}


@router.post("/{action_id}/duplicate", response_model=ActionOut)
def duplicate_action(action_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Copy one of your actions, or an organization-shared one into your own actions ("Duplicate to mine")."""
    src, ref = _readable(db, action_id, principal)
    definition = _definition(src)
    name = definition.name if ref is not None else f"{definition.name} (copy)"
    copy = definition.model_copy(update={"name": name[:120]})
    return _out(_save_new(db, principal.subject, copy, source=src.source))


@router.get("/{action_id}/export")
def export_action(action_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Download the action as JSON (AM PDF Editor's equivalent of an Acrobat ``.sequ`` file)."""
    row, _ref = _readable(db, action_id, principal)
    definition = _definition(row)
    doc = {
        "format": _EXPORT_FORMAT,
        "version": 1,
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        **definition.model_dump(),
    }
    filename = sanitize_filename(f"{_slug(row.name)}.folio-action.json", default="action.folio-action.json")
    return Response(
        content=json.dumps(doc, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/{action_id}/run", response_model=JobOut)
def run_action(
    action_id: str,
    req: RunRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Run a saved (or organization-shared) action over ``file_ids``. Returns a job; poll ``GET /api/jobs/{id}``.

    ``overrides`` replaces options of single steps for this run (the answers to prompt steps);
    ``pause_at_instructions`` stops at instruction steps (continue with ``POST /runs/resume``).
    """
    row, _ref = _readable(db, action_id, principal)
    definition = _definition(row)
    return _submit_run(request, principal, definition, req.ids(), req.overrides, req.pause_at_instructions)
