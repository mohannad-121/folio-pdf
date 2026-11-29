"""The single ``/api/esign`` router every e-sign route module registers on.

Routes must be registered directly on this router (not on nested sub-routers): plan gating looks up
``request.scope["route"].path``, which is only the full ``/api/esign/...`` path for direct routes.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import APIRouter
from starlette.concurrency import run_in_threadpool

from .core import esign_settings

log = logging.getLogger("folio.esign")

PREFIX = "/api/esign"


async def _sweeper() -> None:
    from . import flow

    interval = max(30, esign_settings.sweep_seconds)
    while True:
        await asyncio.sleep(interval)
        try:
            res: Any = await run_in_threadpool(flow.run_sweep)
            if res.get("expired") or res.get("reminded"):
                log.info("E-sign sweep: %s", res)
        except Exception:  # noqa: BLE001
            log.exception("E-sign sweep failed")


@asynccontextmanager
async def lifespan(app: Any):
    """Run the reminder / expiry sweep in the background for the app's lifetime."""
    task = asyncio.create_task(_sweeper())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task


router = APIRouter(prefix=PREFIX, tags=["esign"], lifespan=lifespan)
