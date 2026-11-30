from __future__ import annotations

import asyncio
import logging
import re
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import UploadFile
from starlette.responses import FileResponse, RedirectResponse

from . import __version__
from .config import settings
from .db import init_db
from .entitlements import upload_limit
from .jobs import jobs
from .routers import register_all
from .storage import store
from .trial import DeviceIdMiddleware

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("folio")


async def _sweeper() -> None:
    while True:
        await asyncio.sleep(600)
        try:
            removed = store.sweep()
            jobs.sweep()
            if settings.anonymous_trial:
                from . import trial

                trial.sweep()
            if removed:
                log.info("Swept %d expired files", removed)
        except Exception:  # noqa: BLE001
            log.exception("Sweep failed")


# ---- PWA share target ---------------------------------------------------------------------------
#
# The manifest's share_target POSTs multipart/form-data to /share-target. public/sw.js answers it
# when a service worker is active; without one (first visit, SW disabled, desktop shells) the
# request reaches the server, which stores the files exactly like POST /api/files and redirects:
# one PDF -> /view/<id>; anything else -> /capture/received?ids=a,b (images go to the scanner);
# a shared link without files -> /view?url=...; nothing usable -> /capture/received?error=...

SHARE_MAX_FILES = 20
_LINK_RE = re.compile(r"https?://\S+")


JPEG_MAGIC = bytes([0xFF, 0xD8, 0xFF])
PNG_MAGIC = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])


def _share_kind(head: bytes) -> str | None:
    """'pdf' / 'image' from the first bytes (the same types the manifest accepts), else None."""
    # Readers accept a few junk bytes before the header, but never markup: an HTML file that merely
    # contains "%PDF-" somewhere must not be treated (and redirected to the viewer) as a PDF.
    idx = head.find(b"%PDF-", 0, 1024)
    if idx == 0 or (idx > 0 and not any(c in head[:idx] for c in b"<>&")):
        return "pdf"
    if head[:3] == JPEG_MAGIC or head[:8] == PNG_MAGIC or head[:6] in (b"GIF87a", b"GIF89a"):
        return "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"heif", b"avif"):
        return "image"
    return None


def _received(query: str) -> RedirectResponse:
    return RedirectResponse(f"/capture/received?{query}", status_code=303)


async def share_target(request: Request):
    try:
        form = await request.form(max_files=SHARE_MAX_FILES + 1)
    except Exception:  # noqa: BLE001 - malformed multipart / too many parts
        return _received("error=invalid")
    files = [f for f in form.getlist("file") if isinstance(f, UploadFile) and (f.filename or f.size)]
    if not files:
        text = " ".join(str(form.get(k) or "") for k in ("url", "text"))[:4000]
        m = _LINK_RE.search(text)
        if m:
            return RedirectResponse(f"/view?url={quote(m.group(0), safe='')}", status_code=303)
        return _received("error=empty")
    if len(files) > SHARE_MAX_FILES:
        return _received("error=too_many")
    limit = upload_limit(request)
    saved: list[tuple[str, str]] = []
    try:
        for f in files:
            head = await f.read(2048)
            await f.seek(0)
            kind = _share_kind(head)
            if kind is None:
                continue
            if limit is None:
                sf = await store.save_upload(f)
            else:
                sf = await store.save_upload(f, max_bytes=limit.max_bytes, too_large_detail=limit.detail)
            saved.append((sf.file_id, kind))
    except HTTPException as e:
        for fid, _ in saved:
            store.delete(fid)
        return _received("error=too_large" if e.status_code == 413 else "error=invalid")
    finally:
        await form.close()
    if not saved:
        return _received("error=unsupported")
    if len(saved) == 1 and saved[0][1] == "pdf":
        return RedirectResponse(f"/view/{saved[0][0]}", status_code=303)
    return _received("ids=" + ",".join(fid for fid, _ in saved))


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_sweeper())
    try:  # single-user installs: a starter set of fonts, downloaded in the background when online
        from .tools import fonts as _fonts

        _fonts.start_local_starter()
    except Exception:  # noqa: BLE001 - optional module; never blocks start-up
        pass
    if settings.desktop_plans:  # desktop app: wake the hosted plan server before the user signs in
        from . import desktop_plan

        threading.Thread(target=desktop_plan.warm_up, name="plan-warm-up", daemon=True).start()
    yield
    task.cancel()


def create_app() -> FastAPI:
    app = FastAPI(title="AM PDF Editor API", version=__version__, lifespan=lifespan)
    # Startup progress, so a host that kills a slow or failing start still shows how far it got.
    log.info("Starting AM PDF Editor API %s: connecting to the database", __version__)
    init_db()
    log.info("Database ready; loading tools")
    # Free-trial device id (hosted website only; a no-op elsewhere). Added before CORS so CORS wraps it.
    app.add_middleware(DeviceIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # A frontend on another origin (e.g. Vercel in front of the API host) can only read these
        # response headers when they are exposed: download file names and share-link permissions.
        expose_headers=["Content-Disposition", "X-Folio-Download", "X-Folio-Print", "X-Folio-Version", "X-AM-Device"],
    )
    registered = register_all(app)
    log.info("Registered tool routers: %s", ", ".join(registered))
    app.add_api_route("/share-target", share_target, methods=["POST"], include_in_schema=False)

    # Serve the built frontend if present (single-container deploys).
    dist = settings.static_dir or Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if dist.exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa(full_path: str):
            # An unknown API route is a 404 in JSON, never the app's index.html (the client would
            # otherwise report "this server does not provide that endpoint" for a typo or stale build).
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not Found")
            candidate = dist / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    return app


app = create_app()
