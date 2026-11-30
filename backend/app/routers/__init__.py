"""Router discovery.

``app.routers.files`` is the core API. Every module in ``app.tools`` that
exposes a module-level ``router`` (an ``APIRouter``) is auto-registered, so
adding a tool means adding one file — nothing else to wire up.

Tool routers are included with the :func:`app.entitlements.enforce_tool` dependency, so plan
gating applies to every tool (including new ones) without touching the tool modules. The
:func:`app.jobs.capture_callback` dependency likewise lets every job-returning endpoint accept an
optional ``callback_url`` (job webhooks).
"""

from __future__ import annotations

import importlib
import logging
import pkgutil

from fastapi import APIRouter, Depends, FastAPI

from .. import auth, billing, plans, trial
from ..entitlements import enforce_tool
from ..jobs import capture_callback
from . import files

log = logging.getLogger("folio")


def register_all(app: FastAPI) -> list[str]:
    app.include_router(files.router)
    app.include_router(auth.router)
    app.include_router(billing.router)
    app.include_router(plans.router)
    app.include_router(trial.router)
    registered = ["files", "auth", "billing", "plans", "trial"]

    from .. import tools as tools_pkg

    for mod_info in pkgutil.iter_modules(tools_pkg.__path__):
        if mod_info.name.startswith("_"):
            continue
        try:
            mod = importlib.import_module(f"{tools_pkg.__name__}.{mod_info.name}")
        except Exception as e:  # noqa: BLE001 - a broken optional dependency must not take the API down
            log.warning("Tool module %s failed to import and was skipped: %s", mod_info.name, e)
            continue
        _merge_plan_metadata(mod)
        router = getattr(mod, "router", None)
        if isinstance(router, APIRouter):
            # Unmapped POSTs under any tool area fall back to the paid default tier, not free.
            parts = router.prefix.strip("/").split("/")
            if len(parts) >= 2 and parts[0] == "api" and parts[1] not in plans.GATED_AREAS:
                plans.GATED_AREAS = (*plans.GATED_AREAS, parts[1])
            app.include_router(router, dependencies=[Depends(enforce_tool), Depends(capture_callback)])
            registered.append(mod_info.name)
    return registered


def _merge_plan_metadata(mod) -> None:
    """Let a tool module declare its own plan gating without editing ``app.plans``.

    A module may define any of these module-level names; they are merged into the
    matching table in :mod:`app.plans` at import time:

    * ``TOOL_TIERS: dict[str, Tier]`` - tool id -> minimum tier
    * ``TOOL_LABELS: dict[str, str]`` - tool id -> human label for upgrade prompts
    * ``ROUTE_TOOLS: dict[tuple[str, str], str]`` - ("POST", "/api/x/y") -> tool id
    * ``MULTI_INPUT_TOOLS: set[str]`` - tools that legitimately take several files
    * ``NON_TASK_TOOLS: set[str]`` - POST endpoints that do not count as a daily task
    * ``FEATURES: dict[str, list[str]]`` - tier -> extra bullet points for the pricing page
    """
    for name in ("TOOL_TIERS", "TOOL_LABELS", "ROUTE_TOOLS"):
        extra = getattr(mod, name, None)
        if isinstance(extra, dict):
            getattr(plans, name).update(extra)
    for name in ("MULTI_INPUT_TOOLS", "NON_TASK_TOOLS"):
        extra = getattr(mod, name, None)
        if extra:
            target = getattr(plans, name)
            if isinstance(target, set):
                target.update(extra)
            else:  # tuple / frozenset: rebind
                setattr(plans, name, type(target)(tuple(target) + tuple(x for x in extra if x not in target)))
    feats = getattr(mod, "FEATURES", None)
    if isinstance(feats, dict):
        for tier, items in feats.items():
            plans.FEATURES.setdefault(tier, []).extend(i for i in items if i not in plans.FEATURES.get(tier, []))
