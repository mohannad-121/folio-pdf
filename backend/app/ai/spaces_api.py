"""PDF Spaces HTTP API (mounted under ``/api/ai/spaces`` by :mod:`app.tools.ai`)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import mailer
from ..auth import Principal, client_ip
from ..config import settings
from ..db import User, get_db, iso, utcnow
from ..models.ai import (
    AiConversation,
    AiMessage,
    AiSpace,
    AiSpaceAccessRequest,
    AiSpaceAssistant,
    AiSpaceComment,
    AiSpaceEvent,
    AiSpaceMember,
    AiSpaceNote,
    AiSpaceOrgShare,
    AiSpaceShareLink,
    AiSpaceSource,
)
from ..pdfutil import file_out
from ..storage import store
from .chat import ChatRequest, chat_or_http, stream_chat
from .common import (
    RateLimiter,
    check_quota,
    display_name,
    http_error,
    owner_of,
    record_usage,
    require_account,
    tier_of_owner,
    wants_sse,
)
from .docs import prepare
from .prompts import JSON_SYSTEM, PREBUILT_ASSISTANTS, compare_schema, overview_schema
from .providers import AiError, get_provider
from .spaces import (
    ROLE_RANK,
    access,
    add_library,
    add_text_source,
    add_upload,
    add_url,
    loaded_sources,
    log_event,
    member_row,
    org_share_role,
    remove_space_files,
    source_out,
    source_pdf,
    space_dir,
    user_org_ids,
    valid_id,
)

log = logging.getLogger("folio.ai")

spaces = APIRouter(prefix="/spaces")

join_limiter = RateLimiter(30, 60.0)  # per IP: link previews / joins
password_limiter = RateLimiter(10, 600.0)  # per IP + link: wrong passwords
request_limiter = RateLimiter(10, 3600.0)  # per user: access requests
invite_limiter = RateLimiter(60, 3600.0)  # per owner: invitation e-mails
comment_limiter = RateLimiter(120, 3600.0)  # per user: comments (mention e-mails)

Role = Literal["viewer", "reviewer", "contributor"]
_EMAIL_RE = re.compile(r"@([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})")


def _text(v: str) -> str:
    return v.strip()


Name = Annotated[str, AfterValidator(_text)]


def _link(path: str) -> str:
    return settings.public_url.rstrip("/") + path


def _require_owner(db: Session, space_id: str, principal: Principal) -> AiSpace:
    space, _ = access(db, space_id, principal, "owner")
    return space


def _space_out(space: AiSpace, role: str, db: Session, detail: bool = False) -> dict[str, Any]:
    n_sources = db.scalar(select(func.count(AiSpaceSource.id)).where(AiSpaceSource.space_id == space.id)) or 0
    n_members = db.scalar(select(func.count(AiSpaceMember.id)).where(AiSpaceMember.space_id == space.id)) or 0
    n_orgs = db.scalar(select(func.count(AiSpaceOrgShare.id)).where(AiSpaceOrgShare.space_id == space.id)) or 0
    out: dict[str, Any] = {
        "id": space.id,
        "name": space.name,
        "description": space.description,
        "theme": space.theme or {},
        "role": role,
        "owner_name": space.owner_name,
        "owner_email": space.owner_email if role != "viewer" else None,
        "sources": n_sources,
        "members": n_members,
        "created": iso(space.created_at),
        "updated": iso(space.updated_at),
        "shared": n_members > 0 or n_orgs > 0,
        "org_shared": n_orgs > 0,
    }
    if detail:
        srcs = db.scalars(
            select(AiSpaceSource).where(AiSpaceSource.space_id == space.id).order_by(AiSpaceSource.created_at)
        ).all()
        out["source_list"] = [source_out(s) for s in srcs]
        out["overview"] = space.overview or {}
        out["permissions"] = {
            "comment": ROLE_RANK[role] >= ROLE_RANK["reviewer"],
            "contribute": ROLE_RANK[role] >= ROLE_RANK["contributor"],
            "manage": role == "owner",
        }
    return out


# ---- spaces CRUD --------------------------------------------------------------------------------


class SpaceIn(BaseModel):
    name: Name = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    theme: dict[str, str] = Field(default_factory=dict)


def _theme(t: dict[str, str]) -> dict[str, str]:
    out = {}
    if re.fullmatch(r"#[0-9a-fA-F]{6}", str(t.get("color") or "")):
        out["color"] = t["color"]
    if re.fullmatch(r"[a-z0-9\-]{1,40}", str(t.get("icon") or "")):
        out["icon"] = t["icon"]
    return out


@spaces.get("")
def list_spaces(principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    owner = owner_of(principal)
    rows = db.scalars(select(AiSpace).where(AiSpace.owner == owner).order_by(AiSpace.updated_at.desc())).all()
    return {"spaces": [_space_out(s, "owner", db) for s in rows]}


@spaces.post("")
def create_space(body: SpaceIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    owner = owner_of(principal)
    count = db.scalar(select(func.count(AiSpace.id)).where(AiSpace.owner == owner)) or 0
    if count >= 500:
        raise HTTPException(status_code=400, detail="You have reached the maximum number of spaces")
    space = AiSpace(
        id=str(uuid.uuid4()),
        owner=owner,
        owner_email=(principal.email or None),
        owner_name=display_name(principal)[:200],
        name=body.name,
        description=body.description,
        theme=_theme(body.theme),
        overview={},
    )
    db.add(space)
    db.flush()
    return _space_out(space, "owner", db, detail=True)


@spaces.get("/shared-with-me")
def shared_with_me(principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    if principal.user is None:
        return {"spaces": []}
    email = (principal.email or "").lower()
    conds = [AiSpaceMember.user_id == principal.user.id]
    if email:
        conds.append(AiSpaceMember.email == email)
    members = db.scalars(select(AiSpaceMember).where(or_(*conds))).all()
    out = []
    for m in members:
        space = db.get(AiSpace, m.space_id)
        if space is None or space.owner == owner_of(principal):
            continue
        role = m.role
        org_role = org_share_role(db, space.id, principal)
        if org_role and ROLE_RANK[org_role] > ROLE_RANK.get(role, 0):
            role = org_role
        item = _space_out(space, role, db)
        item["invited_at"] = iso(m.invited_at)
        item["accepted"] = m.accepted_at is not None
        out.append(item)
    seen = {s["id"] for s in out}
    orgs = user_org_ids(db, principal.user.id)
    if orgs:
        for share in db.scalars(select(AiSpaceOrgShare).where(AiSpaceOrgShare.org_id.in_(orgs))).all():
            if share.space_id in seen:
                continue
            space = db.get(AiSpace, share.space_id)
            if space is None or space.owner == owner_of(principal):
                continue
            role = org_share_role(db, space.id, principal)
            if role is None:  # e.g. the owner has left the organization since sharing
                continue
            item = _space_out(space, role, db)
            item["invited_at"] = iso(share.created_at)
            item["accepted"] = True
            item["via_org"] = share.org_name
            out.append(item)
            seen.add(space.id)
    return {"spaces": out}


@spaces.get("/assistants/prebuilt")
def prebuilt_assistants():
    return {"assistants": PREBUILT_ASSISTANTS}


@spaces.get("/{space_id}")
def get_space(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space, role = access(db, space_id, principal)
    log_event(db, space.id, principal, "view")
    return _space_out(space, role, db, detail=True)


class SpacePatch(BaseModel):
    name: Name | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    theme: dict[str, str] | None = None


@spaces.put("/{space_id}")
def update_space(
    space_id: str, body: SpacePatch, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space = _require_owner(db, space_id, principal)
    if body.name is not None:
        space.name = body.name
    if body.description is not None:
        space.description = body.description
    if body.theme is not None:
        space.theme = _theme(body.theme)
    space.updated_at = utcnow()
    return _space_out(space, "owner", db, detail=True)


@spaces.delete("/{space_id}")
def delete_space(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space = _require_owner(db, space_id, principal)
    for model in (
        AiSpaceSource,
        AiSpaceNote,
        AiSpaceMember,
        AiSpaceComment,
        AiSpaceShareLink,
        AiSpaceAccessRequest,
        AiSpaceAssistant,
        AiSpaceEvent,
        AiSpaceOrgShare,
    ):
        for row in db.scalars(select(model).where(model.space_id == space.id)).all():
            db.delete(row)
    for conv in db.scalars(select(AiConversation).where(AiConversation.space_id == space.id)).all():
        for m in db.scalars(select(AiMessage).where(AiMessage.conversation_id == conv.id)).all():
            db.delete(m)
        db.delete(conv)
    db.delete(space)
    db.flush()
    remove_space_files(space.id)
    return {"deleted": True}


# ---- sources ------------------------------------------------------------------------------------


class SourceIn(BaseModel):
    kind: Literal["upload", "library-doc", "url", "text", "note", "connector"]
    file_id: str | None = None
    # kind "connector": import a file from connected cloud storage (/api/connectors/{provider})
    provider: str | None = Field(default=None, max_length=20, pattern=r"^[a-z]+$")
    item_id: str | None = Field(default=None, max_length=1024)
    doc_id: str | None = Field(default=None, max_length=100)
    url: str | None = Field(default=None, max_length=4096)
    text: str | None = Field(default=None, max_length=2_000_000)
    title: str | None = Field(default=None, max_length=300)
    password: str | None = None


@spaces.post("/{space_id}/sources")
def add_source(
    space_id: str, body: SourceIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, _ = access(db, space_id, principal, "contributor")
    if body.kind == "upload":
        if not body.file_id:
            raise HTTPException(status_code=400, detail="Provide file_id")
        src = add_upload(db, space, principal, body.file_id, body.title, body.password)
    elif body.kind == "library-doc":
        if not body.doc_id:
            raise HTTPException(status_code=400, detail="Provide doc_id")
        src = add_library(db, space, principal, body.doc_id)
    elif body.kind == "url":
        if not body.url:
            raise HTTPException(status_code=400, detail="Provide url")
        src = add_url(db, space, principal, body.url, body.title)
    elif body.kind == "connector":
        if not body.provider or not body.item_id:
            raise HTTPException(status_code=400, detail="Provide provider and item_id")
        src = _add_connector(db, space, principal, body.provider, body.item_id, body.title, body.password)
    else:
        if not (body.text or "").strip():
            raise HTTPException(status_code=400, detail="Provide text")
        title = body.title or (body.text or "").strip().splitlines()[0][:80]
        src = add_text_source(db, space, principal, body.text or "", title, body.kind)
    space.updated_at = utcnow()
    db.flush()
    return source_out(src)


def _add_connector(
    db: Session,
    space: AiSpace,
    principal: Principal,
    provider: str,
    item_id: str,
    title: str | None,
    password: str | None,
) -> AiSpaceSource:
    """Download one file through the caller's own cloud connection and add it as a source.

    Uses the connector module's own helpers (owner-scoped connection lookup, token refresh, size caps);
    nothing in that module is modified.
    """
    try:
        from ..tools import connectors as cx  # noqa: PLC0415 - optional module, read-only use
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="Cloud storage connectors are not available on this server") from e
    prov = cx._provider(provider)
    owner = cx.owner_of(principal)
    limit = cx._max_bytes(principal)
    dl = cx._run(db, owner, prov, lambda token: prov.download(token, item_id, limit))
    sf = store.save_bytes(dl.data, dl.name or "document", dl.mime)
    try:
        return add_upload(
            db, space, principal, sf.file_id, title or sf.name, password, kind="connector", ref=f"{prov.id}:{item_id}"
        )
    finally:
        store.delete(sf.file_id)


def _source(db: Session, space: AiSpace, source_id: str) -> AiSpaceSource:
    src = db.get(AiSpaceSource, valid_id(source_id))
    if src is None or src.space_id != space.id:
        raise HTTPException(status_code=404, detail="Source not found")
    return src


class SourcePatch(BaseModel):
    title: Name = Field(min_length=1, max_length=300)


@spaces.patch("/{space_id}/sources/{source_id}")
def rename_source(
    space_id: str,
    source_id: str,
    body: SourcePatch,
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    space, _ = access(db, space_id, principal, "contributor")
    src = _source(db, space, source_id)
    src.title = body.title
    return source_out(src)


@spaces.delete("/{space_id}/sources/{source_id}")
def remove_source(
    space_id: str, source_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, _ = access(db, space_id, principal, "contributor")
    src = _source(db, space, source_id)
    d = space_dir(space.id)
    for name in (src.text_cache, src.stored_file):
        if name:
            (d / name).unlink(missing_ok=True)
    db.delete(src)
    space.updated_at = utcnow()
    return {"deleted": True}


@spaces.post("/{space_id}/sources/{source_id}/open")
def open_source(
    space_id: str, source_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    """Copy a PDF source into the upload store so the viewer can open it (returns a file_id)."""
    space, _ = access(db, space_id, principal, "viewer")
    src = _source(db, space, source_id)
    path = source_pdf(src)
    if path is None:
        raise HTTPException(status_code=400, detail="This source is not a PDF")
    name = src.title if src.title.lower().endswith(".pdf") else f"{src.title}.pdf"
    fid, target = store.output_path(name)
    shutil.copyfile(path, target)
    return file_out(store.register_output(fid, target, "application/pdf"))


@spaces.get("/{space_id}/sources/{source_id}/text")
def source_text(
    space_id: str,
    source_id: str,
    page: int = Query(default=1, ge=1),
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    from .spaces import source_pages  # noqa: PLC0415

    space, _ = access(db, space_id, principal, "viewer")
    src = _source(db, space, source_id)
    pages = source_pages(src)
    if page > max(1, len(pages)):
        raise HTTPException(status_code=404, detail="Page not found")
    return {"source": source_out(src), "page": page, "pages": len(pages), "text": pages[page - 1] if pages else ""}


# ---- ask / overview / compare -----------------------------------------------------------------------


def _assistant(db: Session, space: AiSpace, assistant_id: str | None) -> dict[str, str] | None:
    if not assistant_id:
        return None
    for a in PREBUILT_ASSISTANTS:
        if a["id"] == assistant_id:
            return {"name": a["name"], "instructions": a["instructions"]}
    row = db.get(AiSpaceAssistant, valid_id(assistant_id))
    if row is None or row.space_id != space.id:
        raise HTTPException(status_code=404, detail="Assistant not found")
    return {"name": row.name, "instructions": row.instructions}


def build_space_chat(
    db: Session,
    principal: Principal,
    space_id: str,
    message: str,
    conversation_id: str | None,
    selection: dict | None,
    language: str | None,
    assistant_id: str | None,
    source_ids: list[str] | None = None,
) -> ChatRequest:
    if settings.accounts_enabled and principal.user is None:
        raise HTTPException(
            status_code=401, detail={"code": "login_required", "message": "Please sign in to continue."}
        )
    space, _ = access(db, space_id, principal, "viewer")
    pairs = loaded_sources(db, space.id, source_ids)
    if not pairs:
        raise HTTPException(status_code=400, detail="Add a source to this space first")
    log_event(db, space.id, principal, "ask")
    assistant = _assistant(db, space, assistant_id)
    return ChatRequest(
        loaded=[ld for _, ld in pairs],
        message=message,
        conv_owner=owner_of(principal),
        quota_owner=space.owner,
        quota_tier=tier_of_owner(space.owner, principal.tier),
        conversation_id=conversation_id,
        selection=selection,
        language=language,
        assistant=assistant,
        space_id=space.id,
    )


class AskIn(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    conversation_id: str | None = Field(default=None, max_length=36)
    language: str | None = Field(default=None, max_length=40, pattern=r"^[\w \-()'.,]{1,40}$")
    assistant_id: str | None = Field(default=None, max_length=60)
    source_ids: list[str] | None = Field(default=None, max_length=100)


@spaces.post("/{space_id}/ask")
def ask(
    space_id: str,
    body: AskIn,
    request: Request,
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    req = build_space_chat(
        db,
        principal,
        space_id,
        body.message,
        body.conversation_id,
        None,
        body.language,
        body.assistant_id,
        body.source_ids,
    )
    db.commit()
    if wants_sse(request.headers.get("accept")):
        return StreamingResponse(
            stream_chat(req),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    return chat_or_http(req)


def _space_json(db: Session, principal: Principal, space: AiSpace, prompt: str, schema: dict, kind: str):
    provider = get_provider()
    tier = tier_of_owner(space.owner, principal.tier)
    check_quota(space.owner, tier)
    pairs = loaded_sources(db, space.id)
    if not pairs:
        raise HTTPException(status_code=400, detail="Add a source to this space first")
    prepared = prepare([ld for _, ld in pairs], prompt)
    data, usage = provider.json(JSON_SYSTEM, prepared.docs, prompt, schema, effort="high")
    record_usage(space.owner, usage)
    log_event(db, space.id, principal, kind)
    # documents are numbered 1..n in the prompt in prepared order
    index_to_source = {}
    for i, d in enumerate(prepared.docs, 1):
        src, _ = pairs[d.key.get("_di", i - 1)]
        index_to_source[i] = src
    return data, usage, index_to_source


def _item_id() -> str:
    return uuid.uuid4().hex[:12]


@spaces.post("/{space_id}/overview")
def generate_overview(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space, _ = access(db, space_id, principal, "contributor")
    prompt = (
        "Create the overview page of this workspace: a title, a summary of all sources together, 3-6 key "
        "themes (with the indexes of the documents that discuss each), a one-paragraph summary of every "
        "document (by its index) and 4-6 suggested questions."
    )
    try:
        data, usage, idx = _space_json(db, principal, space, prompt, overview_schema(), "overview")
    except AiError as e:
        raise http_error(e) from e
    items: list[dict[str, Any]] = [
        {
            "id": _item_id(),
            "kind": "summary",
            "title": str(data.get("title") or space.name)[:200],
            "body": str(data.get("summary") or ""),
        },
    ]
    for t in data.get("themes") or []:
        if isinstance(t, dict) and t.get("title"):
            items.append(
                {
                    "id": _item_id(),
                    "kind": "theme",
                    "title": str(t["title"])[:200],
                    "body": str(t.get("description") or ""),
                    "source_ids": [idx[i].id for i in t.get("sources") or [] if i in idx],
                }
            )
    for s in data.get("source_summaries") or []:
        if isinstance(s, dict) and s.get("source") in idx:
            src = idx[s["source"]]
            items.append(
                {
                    "id": _item_id(),
                    "kind": "source",
                    "title": src.title,
                    "body": str(s.get("summary") or ""),
                    "source_ids": [src.id],
                }
            )
    qs = [str(q)[:300] for q in data.get("questions") or [] if str(q).strip()][:8]
    if qs:
        items.append({"id": _item_id(), "kind": "questions", "title": "Suggested questions", "questions": qs})
    space.overview = {"items": items, "generated_at": iso(utcnow()), "logo": (space.overview or {}).get("logo")}
    space.updated_at = utcnow()
    return {"overview": space.overview, "usage": usage.as_dict()}


class AudioLine(BaseModel):
    speaker: Literal["A", "B"] = "A"
    text: str = Field(min_length=1, max_length=4000)


class OverviewItem(BaseModel):
    id: str | None = Field(default=None, max_length=40)
    kind: Literal["summary", "theme", "source", "questions", "text", "note", "logo", "audio"]
    title: str = Field(default="", max_length=300)
    body: str = Field(default="", max_length=20000)
    questions: list[str] = Field(default_factory=list, max_length=20)
    source_ids: list[str] = Field(default_factory=list, max_length=100)
    # kind "audio": the podcast script, and an MP3 stored with the space (``audio_key``). To attach a new
    # rendering, pass ``audio_file_id`` (an upload-store MP3, e.g. from /api/ai/audio-overview/render).
    lines: list[AudioLine] = Field(default_factory=list, max_length=400)
    audio_key: str | None = Field(default=None, max_length=60)
    audio_file_id: str | None = Field(default=None, max_length=40)
    duration_seconds: int | None = Field(default=None, ge=0, le=36000)


class OverviewIn(BaseModel):
    items: list[OverviewItem] = Field(max_length=200)
    logo_file_id: str | None = None
    remove_logo: bool = False


@spaces.put("/{space_id}/overview")
def edit_overview(
    space_id: str, body: OverviewIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, _ = access(db, space_id, principal, "contributor")
    ov = dict(space.overview or {})
    d = space_dir(space.id)
    items = []
    for it in body.items:
        item = {**it.model_dump(exclude={"audio_file_id"}), "id": it.id or _item_id()}
        item["questions"] = [q[:300] for q in it.questions]
        if it.kind == "audio":
            key = it.audio_key if it.audio_key and _AUDIO_KEY_RE.fullmatch(it.audio_key) else None
            if key and not (d / key).exists():
                key = None
            if it.audio_file_id:
                key = _import_audio(space.id, it.audio_file_id)
            item["audio_key"] = key
            if not item["lines"] and not key:
                raise HTTPException(status_code=400, detail="An audio overview needs a script or an MP3 file")
        else:
            item.pop("lines", None)
            item.pop("audio_key", None)
            item.pop("duration_seconds", None)
        items.append(item)
    ov["items"] = items
    # audio files no item refers to any more are removed
    keep = {i.get("audio_key") for i in items if i.get("kind") == "audio"}
    for f in d.glob("audio-*.mp3"):
        if f.name not in keep:
            f.unlink(missing_ok=True)
    if body.remove_logo:
        for p in space_dir(space.id).glob("logo.*"):
            p.unlink(missing_ok=True)
        ov["logo"] = None
    if body.logo_file_id:
        sf = store.get(body.logo_file_id)
        try:
            from PIL import Image  # noqa: PLC0415

            with Image.open(sf.fs_path) as im:
                fmt = (im.format or "").lower()
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="The logo must be a PNG, JPEG or WebP image") from e
        ext = {"png": "png", "jpeg": "jpg", "webp": "webp"}.get(fmt)
        if ext is None:
            raise HTTPException(status_code=400, detail="The logo must be a PNG, JPEG or WebP image")
        for p in space_dir(space.id).glob("logo.*"):
            p.unlink(missing_ok=True)
        shutil.copyfile(sf.fs_path, space_dir(space.id) / f"logo.{ext}")
        ov["logo"] = f"logo.{ext}"
    ov["edited_at"] = iso(utcnow())
    space.overview = ov
    space.updated_at = utcnow()
    return {"overview": ov}


_AUDIO_KEY_RE = re.compile(r"audio-[0-9a-f]{32}\.mp3")
MAX_AUDIO_BYTES = 80 * 1024 * 1024


def _import_audio(space_id: str, file_id: str) -> str:
    """Copy an MP3 from the upload store into the space folder; returns its key."""
    sf = store.get(file_id)
    if sf.size > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio files must be smaller than 80 MB")
    with sf.fs_path.open("rb") as fh:
        head = fh.read(3)
    if not (head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)):
        raise HTTPException(status_code=400, detail="The audio overview must be an MP3 file")
    key = f"audio-{uuid.uuid4().hex}.mp3"
    shutil.copyfile(sf.fs_path, space_dir(space_id) / key)
    return key


@spaces.get("/{space_id}/audio/{key}")
def space_audio(
    space_id: str, key: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    """Play an audio overview stored with the space (viewer access)."""
    space, _ = access(db, space_id, principal, "viewer")
    if not _AUDIO_KEY_RE.fullmatch(key):
        raise HTTPException(status_code=404, detail="Audio not found")
    if not any(i.get("audio_key") == key for i in (space.overview or {}).get("items") or []):
        raise HTTPException(status_code=404, detail="Audio not found")
    path = space_dir(space.id) / key
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio not found")
    return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=300"})


@spaces.get("/{space_id}/logo")
def space_logo(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space, _ = access(db, space_id, principal, "viewer")
    name = (space.overview or {}).get("logo")
    if not name or not re.fullmatch(r"logo\.(png|jpg|webp)", name):
        raise HTTPException(status_code=404, detail="No logo")
    path = space_dir(space.id) / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="No logo")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=300"})


class CompareIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=2000)


def _md_cell(s: str) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


@spaces.post("/{space_id}/compare")
def compare(
    space_id: str, body: CompareIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, _ = access(db, space_id, principal, "viewer")
    prompt = (
        f"<comparison>\n{body.instruction}\n</comparison>\nBuild a comparison table: 'columns' are the "
        "attributes compared (do not include a column for the document name), one row per document (by its "
        "index) with one cell per column ('not stated' when missing) and the pages the values come from. "
        "End with a short summary of the differences."
    )
    try:
        data, usage, idx = _space_json(db, principal, space, prompt, compare_schema(), "compare")
    except AiError as e:
        raise http_error(e) from e
    columns = [str(c)[:120] for c in data.get("columns") or []][:20]
    rows = []
    for r in data.get("rows") or []:
        if not isinstance(r, dict) or r.get("source") not in idx:
            continue
        src = idx[r["source"]]
        cells = [str(c)[:1000] for c in (r.get("cells") or [])][: len(columns)]
        cells += ["not stated"] * (len(columns) - len(cells))
        pages = [int(p) for p in r.get("pages") or [] if isinstance(p, int) and 1 <= p <= max(1, src.pages)][:10]
        rows.append({"source_id": src.id, "source": src.title, "cells": cells, "pages": pages})
    md = ["| Source | " + " | ".join(_md_cell(c) for c in columns) + " |", "|" + " --- |" * (len(columns) + 1)]
    md += ["| " + _md_cell(r["source"]) + " | " + " | ".join(_md_cell(c) for c in r["cells"]) + " |" for r in rows]
    summary = str(data.get("summary") or "")
    markdown = (
        (f"## {data.get('title')}\n\n" if data.get("title") else "")
        + "\n".join(md)
        + (f"\n\n{summary}" if summary else "")
    )
    return {
        "title": str(data.get("title") or "Comparison"),
        "columns": columns,
        "rows": rows,
        "summary": summary,
        "markdown": markdown,
        "usage": usage.as_dict(),
    }


# ---- notes ----------------------------------------------------------------------------------------


class NoteIn(BaseModel):
    title: str = Field(default="", max_length=300)
    body: str = Field(min_length=1, max_length=50_000)
    origin: Literal["user", "ai"] = "user"
    citations: list[dict[str, Any]] = Field(default_factory=list, max_length=100)


def _note_out(n: AiSpaceNote) -> dict[str, Any]:
    return {
        "id": n.id,
        "title": n.title,
        "body": n.body,
        "origin": n.origin,
        "citations": n.citations or [],
        "author": n.author_name,
        "created": iso(n.created_at),
        "updated": iso(n.updated_at),
    }


def _clean_citations(c: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keep = ("page", "cited_text", "source_id", "file_id", "document", "rects", "index")
    return [{k: v for k, v in x.items() if k in keep} for x in c if isinstance(x, dict)][:100]


@spaces.get("/{space_id}/notes")
def list_notes(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space, _ = access(db, space_id, principal, "viewer")
    rows = db.scalars(
        select(AiSpaceNote).where(AiSpaceNote.space_id == space.id).order_by(AiSpaceNote.created_at.desc())
    ).all()
    return {"notes": [_note_out(n) for n in rows]}


@spaces.post("/{space_id}/notes")
def create_note(
    space_id: str, body: NoteIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, _ = access(db, space_id, principal, "contributor")
    n = AiSpaceNote(
        space_id=space.id,
        title=body.title.strip() or body.body.strip()[:80],
        body=body.body,
        origin=body.origin,
        citations=_clean_citations(body.citations),
        author=owner_of(principal),
        author_name=display_name(principal)[:200],
    )
    db.add(n)
    db.flush()
    return _note_out(n)


def _note(db: Session, space: AiSpace, note_id: str) -> AiSpaceNote:
    n = db.get(AiSpaceNote, valid_id(note_id))
    if n is None or n.space_id != space.id:
        raise HTTPException(status_code=404, detail="Note not found")
    return n


@spaces.put("/{space_id}/notes/{note_id}")
def update_note(
    space_id: str,
    note_id: str,
    body: NoteIn,
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    space, _ = access(db, space_id, principal, "contributor")
    n = _note(db, space, note_id)
    n.title, n.body = body.title.strip() or n.title, body.body
    n.updated_at = utcnow()
    return _note_out(n)


@spaces.delete("/{space_id}/notes/{note_id}")
def delete_note(
    space_id: str, note_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, role = access(db, space_id, principal, "contributor")
    n = _note(db, space, note_id)
    if role != "owner" and n.author != owner_of(principal):
        raise HTTPException(status_code=403, detail="Only the author or the owner can delete this note")
    db.delete(n)
    return {"deleted": True}


# ---- assistants -------------------------------------------------------------------------------


class AssistantIn(BaseModel):
    name: Name = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    instructions: str = Field(min_length=1, max_length=4000)


@spaces.get("/{space_id}/assistants")
def list_assistants(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space, _ = access(db, space_id, principal, "viewer")
    rows = db.scalars(
        select(AiSpaceAssistant).where(AiSpaceAssistant.space_id == space.id).order_by(AiSpaceAssistant.created_at)
    ).all()
    return {
        "prebuilt": PREBUILT_ASSISTANTS,
        "custom": [
            {"id": a.id, "name": a.name, "description": a.description, "instructions": a.instructions} for a in rows
        ],
    }


@spaces.post("/{space_id}/assistants")
def create_assistant(
    space_id: str, body: AssistantIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, _ = access(db, space_id, principal, "contributor")
    n = db.scalar(select(func.count(AiSpaceAssistant.id)).where(AiSpaceAssistant.space_id == space.id)) or 0
    if n >= 50:
        raise HTTPException(status_code=400, detail="A space can have at most 50 custom assistants")
    a = AiSpaceAssistant(
        space_id=space.id,
        name=body.name,
        description=body.description,
        instructions=body.instructions,
        created_by=owner_of(principal),
    )
    db.add(a)
    db.flush()
    return {"id": a.id, "name": a.name, "description": a.description, "instructions": a.instructions}


@spaces.delete("/{space_id}/assistants/{assistant_id}")
def delete_assistant(
    space_id: str, assistant_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, _ = access(db, space_id, principal, "contributor")
    a = db.get(AiSpaceAssistant, valid_id(assistant_id))
    if a is None or a.space_id != space.id:
        raise HTTPException(status_code=404, detail="Assistant not found")
    db.delete(a)
    return {"deleted": True}


# ---- members & invitations ---------------------------------------------------------------------


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: Role = "viewer"
    message: str = Field(default="", max_length=2000)


def _member_out(m: AiSpaceMember) -> dict[str, Any]:
    return {
        "id": m.id,
        "email": m.email,
        "name": m.name,
        "role": m.role,
        "via": m.via,
        "invited_at": iso(m.invited_at),
        "accepted_at": iso(m.accepted_at),
        "accepted": m.accepted_at is not None,
    }


def _send(
    to: str,
    subject: str,
    text: str,
    html: str | None = None,
    reply_to: str | None = None,
    sender_name: str | None = None,
) -> mailer.SendResult | None:
    try:
        return mailer.send(to, subject, text, html, reply_to=reply_to, sender_name=sender_name)
    except ValueError:
        return None


@spaces.get("/{space_id}/members")
def list_members(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space, role = access(db, space_id, principal, "viewer")
    rows = db.scalars(
        select(AiSpaceMember).where(AiSpaceMember.space_id == space.id).order_by(AiSpaceMember.invited_at)
    ).all()
    owner = {"name": space.owner_name, "email": space.owner_email if role != "viewer" else None, "role": "owner"}
    members = [_member_out(m) for m in rows]
    if role != "owner":  # collaborators see names and roles, not everyone's e-mail address
        members = [
            {**m, "email": None if m["email"] != (principal.email or "").lower() else m["email"]} for m in members
        ]
    return {"owner": owner, "members": members, "your_role": role}


@spaces.post("/{space_id}/members")
def invite_member(
    space_id: str, body: InviteIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space = _require_owner(db, space_id, principal)
    email = body.email.strip().lower()
    if not mailer.is_valid_email(email):
        raise HTTPException(status_code=400, detail="Enter a valid e-mail address")
    if space.owner_email and email == space.owner_email.lower():
        raise HTTPException(status_code=400, detail="You already own this space")
    invite_limiter.check(owner_of(principal))
    n = db.scalar(select(func.count(AiSpaceMember.id)).where(AiSpaceMember.space_id == space.id)) or 0
    m = db.scalar(select(AiSpaceMember).where(AiSpaceMember.space_id == space.id, AiSpaceMember.email == email))
    if m is None:
        if n >= 200:
            raise HTTPException(status_code=400, detail="A space can have at most 200 members")
        user = db.scalar(select(User).where(User.email == email))
        m = AiSpaceMember(
            space_id=space.id,
            email=email,
            role=body.role,
            via="invite",
            user_id=user.id if user else None,
            name=user.name if user else None,
        )
        db.add(m)
    else:
        m.role = body.role
    db.flush()
    link = _link(f"/spaces/{space.id}")
    who = space.owner_name or "Someone"
    note = f"\n\n{who} wrote: {body.message}" if body.message.strip() else ""
    text = (
        f'{who} invited you to the AM PDF Editor Space "{space.name}" as a {body.role}.{note}'
        f"\n\nOpen the space: {link}\n"
    )
    res = _send(
        email, f'{who} shared the Space "{space.name}" with you', text, reply_to=space.owner_email, sender_name=who
    )
    return {"member": _member_out(m), "link": link, "delivered": bool(res and res.delivered)}


class MemberPatch(BaseModel):
    role: Role


def _member(db: Session, space: AiSpace, member_id: str) -> AiSpaceMember:
    m = db.get(AiSpaceMember, valid_id(member_id))
    if m is None or m.space_id != space.id:
        raise HTTPException(status_code=404, detail="Member not found")
    return m


@spaces.patch("/{space_id}/members/{member_id}")
def change_role(
    space_id: str,
    member_id: str,
    body: MemberPatch,
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    space = _require_owner(db, space_id, principal)
    m = _member(db, space, member_id)
    m.role = body.role
    return _member_out(m)


@spaces.delete("/{space_id}/members/{member_id}")
def remove_member(
    space_id: str, member_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space = _require_owner(db, space_id, principal)
    db.delete(_member(db, space, member_id))
    return {"deleted": True}


@spaces.post("/{space_id}/leave")
def leave_space(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space, role = access(db, space_id, principal, "viewer")
    if role == "owner":
        raise HTTPException(status_code=400, detail="The owner cannot leave their own space")
    m = member_row(db, space.id, principal)
    if m is not None:
        db.delete(m)
    return {"left": True}


@spaces.post("/{space_id}/unshare")
def unshare(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space = _require_owner(db, space_id, principal)
    n = 0
    for m in db.scalars(select(AiSpaceMember).where(AiSpaceMember.space_id == space.id)).all():
        db.delete(m)
        n += 1
    for link in db.scalars(
        select(AiSpaceShareLink).where(AiSpaceShareLink.space_id == space.id, AiSpaceShareLink.revoked_at.is_(None))
    ).all():
        link.revoked_at = utcnow()
    for share in db.scalars(select(AiSpaceOrgShare).where(AiSpaceOrgShare.space_id == space.id)).all():
        db.delete(share)
    return {"removed_members": n, "unshared": True}


# ---- "Everyone in my organization" -------------------------------------------------------------


class OrgShareIn(BaseModel):
    org_id: str = Field(min_length=1, max_length=36)
    role: Role = "viewer"


def _org_share_out(sh: AiSpaceOrgShare) -> dict[str, Any]:
    return {"id": sh.id, "org_id": sh.org_id, "org_name": sh.org_name, "role": sh.role, "created": iso(sh.created_at)}


def _my_orgs(db: Session, principal: Principal) -> list[dict[str, str]]:
    if principal.user is None:
        return []
    ids = user_org_ids(db, principal.user.id)
    if not ids:
        return []
    try:
        from ..models.teams import Organization  # noqa: PLC0415 - optional module, read-only use
    except Exception:  # noqa: BLE001
        return []
    rows = db.scalars(select(Organization).where(Organization.id.in_(ids)).order_by(Organization.name)).all()
    return [{"id": o.id, "name": o.name} for o in rows]


@spaces.get("/{space_id}/org-shares")
def list_org_shares(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    """The space's organization shares, and the organizations the owner can share it with."""
    space = _require_owner(db, space_id, principal)
    rows = db.scalars(
        select(AiSpaceOrgShare).where(AiSpaceOrgShare.space_id == space.id).order_by(AiSpaceOrgShare.created_at)
    ).all()
    return {"shares": [_org_share_out(r) for r in rows], "organizations": _my_orgs(db, principal)}


@spaces.post("/{space_id}/org-shares")
def add_org_share(
    space_id: str, body: OrgShareIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    """Give every member of one of your organizations ``role`` in this space (updates an existing share)."""
    space = _require_owner(db, space_id, principal)
    org = next((o for o in _my_orgs(db, principal) if o["id"] == body.org_id), None)
    if org is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    row = db.scalar(
        select(AiSpaceOrgShare).where(AiSpaceOrgShare.space_id == space.id, AiSpaceOrgShare.org_id == org["id"])
    )
    if row is None:
        row = AiSpaceOrgShare(
            space_id=space.id,
            org_id=org["id"],
            org_name=org["name"][:200],
            role=body.role,
            created_by=owner_of(principal),
        )
        db.add(row)
    else:
        row.role, row.org_name = body.role, org["name"][:200]
    space.updated_at = utcnow()
    db.flush()
    return _org_share_out(row)


@spaces.delete("/{space_id}/org-shares/{share_id}")
def remove_org_share(
    space_id: str, share_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space = _require_owner(db, space_id, principal)
    row = db.get(AiSpaceOrgShare, valid_id(share_id))
    if row is None or row.space_id != space.id:
        raise HTTPException(status_code=404, detail="Share not found")
    db.delete(row)
    return {"deleted": True}


# ---- duplicate ------------------------------------------------------------------------------------


class DuplicateIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)


@spaces.post("/{space_id}/duplicate")
def duplicate_space(
    space_id: str,
    body: DuplicateIn | None = None,
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    """Copy a space into a new one you own: sources (with their files), overview and notes.

    Members, share links, organization shares, comments, conversations and access requests are not
    copied. Needs contributor access to the original.
    """
    src_space, _ = access(db, space_id, principal, "contributor")
    owner = owner_of(principal)
    count = db.scalar(select(func.count(AiSpace.id)).where(AiSpace.owner == owner)) or 0
    if count >= 500:
        raise HTTPException(status_code=400, detail="You have reached the maximum number of spaces")
    name = ((body.name if body else None) or "").strip() or f"{src_space.name} (copy)"
    new = AiSpace(
        id=str(uuid.uuid4()),
        owner=owner,
        owner_email=(principal.email or None),
        owner_name=display_name(principal)[:200],
        name=name[:200],
        description=src_space.description,
        theme=dict(src_space.theme or {}),
        overview={},
    )
    db.add(new)
    db.flush()
    old_dir, new_dir = space_dir(src_space.id), space_dir(new.id)
    id_map: dict[str, str] = {}
    sources = db.scalars(
        select(AiSpaceSource).where(AiSpaceSource.space_id == src_space.id).order_by(AiSpaceSource.created_at)
    ).all()
    for src in sources:
        nid = str(uuid.uuid4())
        id_map[src.id] = nid
        files = {}
        for attr, ext in (("text_cache", ".json"), ("stored_file", ".pdf")):
            rel = getattr(src, attr)
            if rel and (old_dir / Path(rel).name).exists():
                shutil.copyfile(old_dir / Path(rel).name, new_dir / f"{nid}{ext}")
                files[attr] = f"{nid}{ext}"
            else:
                files[attr] = ""
        db.add(
            AiSpaceSource(
                id=nid,
                space_id=new.id,
                kind=src.kind,
                title=src.title,
                ref=src.ref,
                text_cache=files["text_cache"],
                stored_file=files["stored_file"],
                sha256=src.sha256,
                pages=src.pages,
                chars=src.chars,
                added_by=owner,
                added_by_name=display_name(principal)[:200],
            )
        )
    ov = dict(src_space.overview or {})
    items = []
    for it in ov.get("items") or []:
        if not isinstance(it, dict):
            continue
        item = {**it, "source_ids": [id_map[x] for x in it.get("source_ids") or [] if x in id_map]}
        key = item.get("audio_key")
        if key and _AUDIO_KEY_RE.fullmatch(str(key)) and (old_dir / key).exists():
            new_key = f"audio-{uuid.uuid4().hex}.mp3"
            shutil.copyfile(old_dir / key, new_dir / new_key)
            item["audio_key"] = new_key
        elif key:
            item["audio_key"] = None
        items.append(item)
    logo = ov.get("logo")
    if logo and re.fullmatch(r"logo\.(png|jpg|webp)", str(logo)) and (old_dir / logo).exists():
        shutil.copyfile(old_dir / logo, new_dir / logo)
    else:
        logo = None
    new.overview = {**ov, "items": items, "logo": logo}
    for n in db.scalars(select(AiSpaceNote).where(AiSpaceNote.space_id == src_space.id)).all():
        cites = [
            {**c, "source_id": id_map.get(c.get("source_id"), c.get("source_id"))}
            for c in (n.citations or [])
            if isinstance(c, dict)
        ]
        db.add(
            AiSpaceNote(
                space_id=new.id,
                title=n.title,
                body=n.body,
                origin=n.origin,
                citations=cites,
                author=owner,
                author_name=n.author_name,
            )
        )
    db.flush()
    return _space_out(new, "owner", db, detail=True)


# ---- share links ----------------------------------------------------------------------------------


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def _check_password(pw: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        h = hashlib.scrypt(pw.encode("utf-8"), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(h.hex(), digest)


class LinkIn(BaseModel):
    role: Role = "viewer"
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    password: str | None = Field(default=None, min_length=4, max_length=200)


def _link_out(link: AiSpaceShareLink, token: str | None = None) -> dict[str, Any]:
    now = utcnow()
    state = "revoked" if link.revoked_at else "expired" if link.expires_at and link.expires_at < now else "active"
    out = {
        "id": link.id,
        "role": link.role,
        "expires_at": iso(link.expires_at),
        "has_password": bool(link.password_hash),
        "uses": link.uses,
        "created": iso(link.created_at),
        "state": state,
        "hint": link.token_hint,
    }
    if token:
        out["token"] = token
        out["url"] = _link(f"/spaces/join/{token}")
    return out


@spaces.get("/{space_id}/links")
def list_links(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space = _require_owner(db, space_id, principal)
    rows = db.scalars(
        select(AiSpaceShareLink)
        .where(AiSpaceShareLink.space_id == space.id)
        .order_by(AiSpaceShareLink.created_at.desc())
    ).all()
    return {"links": [_link_out(r) for r in rows]}


@spaces.post("/{space_id}/links")
def create_link(
    space_id: str, body: LinkIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space = _require_owner(db, space_id, principal)
    token = secrets.token_urlsafe(32)
    link = AiSpaceShareLink(
        space_id=space.id,
        token_hash=_hash_token(token),
        token_hint=token[:6],
        role=body.role,
        expires_at=utcnow() + timedelta(days=body.expires_in_days) if body.expires_in_days else None,
        password_hash=_hash_password(body.password) if body.password else None,
        created_by=owner_of(principal),
    )
    db.add(link)
    db.flush()
    return _link_out(link, token)


@spaces.delete("/{space_id}/links/{link_id}")
def revoke_link(
    space_id: str, link_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space = _require_owner(db, space_id, principal)
    link = db.get(AiSpaceShareLink, valid_id(link_id))
    if link is None or link.space_id != space.id:
        raise HTTPException(status_code=404, detail="Link not found")
    link.revoked_at = link.revoked_at or utcnow()
    return _link_out(link)


def _live_link(db: Session, token: str) -> AiSpaceShareLink:
    if not re.fullmatch(r"[A-Za-z0-9_\-]{20,100}", token or ""):
        raise HTTPException(status_code=404, detail="This link is not valid")
    link = db.scalar(select(AiSpaceShareLink).where(AiSpaceShareLink.token_hash == _hash_token(token)))
    if link is None or link.revoked_at is not None:
        raise HTTPException(status_code=404, detail="This link is not valid")
    if link.expires_at and link.expires_at < utcnow():
        raise HTTPException(status_code=410, detail={"code": "link_expired", "message": "This link has expired."})
    return link


@spaces.get("/join/{token}")
def join_preview(token: str, request: Request, db: Session = Depends(get_db)):
    """Public preview of a share link (rate limited): space name, role and whether a password is needed."""
    join_limiter.check(client_ip(request))
    link = _live_link(db, token)
    space = db.get(AiSpace, link.space_id)
    if space is None:
        raise HTTPException(status_code=404, detail="This link is not valid")
    return {
        "space_name": space.name,
        "owner_name": space.owner_name,
        "role": link.role,
        "needs_password": bool(link.password_hash),
        "needs_login": settings.accounts_enabled,
    }


class JoinIn(BaseModel):
    password: str | None = Field(default=None, max_length=200)


@spaces.post("/join/{token}")
def join(
    token: str,
    body: JoinIn,
    request: Request,
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    ip = client_ip(request)
    join_limiter.check(ip)
    link = _live_link(db, token)
    space = db.get(AiSpace, link.space_id)
    if space is None:
        raise HTTPException(status_code=404, detail="This link is not valid")
    if link.password_hash:
        password_limiter.check(f"{ip}:{link.id}")
        if not body.password or not _check_password(body.password, link.password_hash):
            raise HTTPException(status_code=403, detail={"code": "bad_password", "message": "Wrong password."})
    if space.owner == owner_of(principal):
        return {"space_id": space.id, "role": "owner"}
    if principal.user is None:
        raise HTTPException(
            status_code=401, detail={"code": "login_required", "message": "Please sign in to continue."}
        )
    m = member_row(db, space.id, principal)
    email = (principal.email or f"{principal.user.id}@users.folio").lower()
    if m is None:
        m = AiSpaceMember(
            space_id=space.id,
            user_id=principal.user.id,
            email=email,
            name=principal.user.name,
            role=link.role,
            via="link",
            accepted_at=utcnow(),
        )
        db.add(m)
    elif ROLE_RANK[link.role] > ROLE_RANK[m.role]:
        m.role = link.role
    m.accepted_at = m.accepted_at or utcnow()
    link.uses += 1
    db.flush()
    return {"space_id": space.id, "role": m.role}


# ---- access requests ----------------------------------------------------------------------------


class AccessRequestIn(BaseModel):
    message: str = Field(default="", max_length=2000)
    role: Role = "viewer"


def _request_out(r: AiSpaceAccessRequest) -> dict[str, Any]:
    return {
        "id": r.id,
        "email": r.email,
        "name": r.name,
        "message": r.message,
        "role": r.role,
        "status": r.status,
        "created": iso(r.created_at),
        "decided_at": iso(r.decided_at),
    }


@spaces.post("/{space_id}/access-requests")
def request_access(
    space_id: str, body: AccessRequestIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    if principal.user is None:
        raise HTTPException(status_code=400, detail="Access requests need an account")
    request_limiter.check(principal.user.id)
    space = db.get(AiSpace, valid_id(space_id))
    if space is None:
        raise HTTPException(status_code=404, detail="Space not found")
    if space.owner == owner_of(principal) or member_row(db, space.id, principal) is not None:
        raise HTTPException(status_code=400, detail="You already have access to this space")
    existing = db.scalar(
        select(AiSpaceAccessRequest).where(
            AiSpaceAccessRequest.space_id == space.id,
            AiSpaceAccessRequest.user_id == principal.user.id,
            AiSpaceAccessRequest.status == "pending",
        )
    )
    if existing is not None:
        return _request_out(existing)
    r = AiSpaceAccessRequest(
        space_id=space.id,
        user_id=principal.user.id,
        email=(principal.email or "").lower(),
        name=principal.user.name,
        message=body.message,
        role=body.role,
    )
    db.add(r)
    db.flush()
    if space.owner_email:
        who = principal.user.name or principal.email or "Someone"
        _send(
            space.owner_email,
            f'{who} asked to join "{space.name}"',
            f'{who} ({principal.email}) asked for {body.role} access to your AM PDF Editor Space "{space.name}".'
            f"\n\n{body.message}\n\nReview the request: {_link(f'/spaces/{space.id}?share=1')}\n",
        )
    return _request_out(r)


@spaces.get("/{space_id}/access-requests")
def list_requests(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space = _require_owner(db, space_id, principal)
    rows = db.scalars(
        select(AiSpaceAccessRequest)
        .where(AiSpaceAccessRequest.space_id == space.id)
        .order_by(AiSpaceAccessRequest.created_at.desc())
    ).all()
    return {"requests": [_request_out(r) for r in rows]}


class DecideIn(BaseModel):
    role: Role | None = None


def _pending(db: Session, space: AiSpace, request_id: str) -> AiSpaceAccessRequest:
    r = db.get(AiSpaceAccessRequest, valid_id(request_id))
    if r is None or r.space_id != space.id:
        raise HTTPException(status_code=404, detail="Request not found")
    if r.status != "pending":
        raise HTTPException(status_code=409, detail=f"This request was already {r.status}")
    return r


@spaces.post("/{space_id}/access-requests/{request_id}/approve")
def approve_request(
    space_id: str,
    request_id: str,
    body: DecideIn,
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    space = _require_owner(db, space_id, principal)
    r = _pending(db, space, request_id)
    role = body.role or r.role
    r.status, r.decided_at, r.role = "approved", utcnow(), role
    email = r.email or f"{r.user_id}@users.folio"
    m = db.scalar(
        select(AiSpaceMember).where(
            AiSpaceMember.space_id == space.id, or_(AiSpaceMember.user_id == r.user_id, AiSpaceMember.email == email)
        )
    )
    if m is None:
        db.add(
            AiSpaceMember(
                space_id=space.id,
                user_id=r.user_id,
                email=email,
                name=r.name,
                role=role,
                via="request",
                accepted_at=utcnow(),
            )
        )
    else:
        m.role = role
    db.flush()
    if r.email:
        _send(
            r.email,
            f'You now have access to "{space.name}"',
            f'Your request to join the AM PDF Editor Space "{space.name}" was approved ({role}).\n\n'
            f"Open it: {_link(f'/spaces/{space.id}')}\n",
        )
    return _request_out(r)


@spaces.post("/{space_id}/access-requests/{request_id}/decline")
def decline_request(
    space_id: str, request_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space = _require_owner(db, space_id, principal)
    r = _pending(db, space, request_id)
    r.status, r.decided_at = "declined", utcnow()
    return _request_out(r)


# ---- comments ---------------------------------------------------------------------------------


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)
    parent_id: str | None = Field(default=None, max_length=36)
    target: str = Field(
        default="space",
        max_length=80,
        pattern=r"^(space|source:[0-9a-f\-]{36}|note:[0-9a-f\-]{36}|"
        r"overview:[A-Za-z0-9\-]{1,40})$",
    )


class CommentPatch(BaseModel):
    body: str | None = Field(default=None, min_length=1, max_length=10_000)
    resolved: bool | None = None


def _comment_out(c: AiSpaceComment, me: str) -> dict[str, Any]:
    return {
        "id": c.id,
        "parent_id": c.parent_id,
        "target": c.target,
        "author": c.author_name,
        "mine": c.author == me,
        "body": c.body,
        "mentions": c.mentions or [],
        "resolved": bool(c.resolved),
        "created": iso(c.created_at),
        "updated": iso(c.updated_at),
    }


def _notify(db: Session, user_id: str | None, email: str, title: str, body: str, path: str) -> None:
    """In-app notification when the notifications module exists; e-mail otherwise."""
    sent = False
    if user_id:
        try:
            from ..tools import notifications as notif  # noqa: PLC0415 - optional module
        except Exception:  # noqa: BLE001
            notif = None
        notify = getattr(notif, "notify", None)
        if callable(notify):
            try:
                with db.begin_nested():
                    notify(db, user_id, "space-mention", title, body, path, {"source": "ai-spaces"})
                sent = True
            except Exception:  # noqa: BLE001 - a notification problem must not fail the comment
                log.debug("notify() failed", exc_info=True)
    if not sent and email:
        _send(email, title, f"{body}\n\n{_link(path)}\n")


def _mentions(db: Session, space: AiSpace, text: str) -> list[tuple[str | None, str]]:
    """Members (and the owner) mentioned as @email or @name; returns (user_id, email)."""
    found: dict[str, str | None] = {}
    members = db.scalars(select(AiSpaceMember).where(AiSpaceMember.space_id == space.id)).all()
    by_email = {m.email: m for m in members}
    if space.owner_email:
        by_email.setdefault(space.owner_email.lower(), None)  # type: ignore[arg-type]
    for e in _EMAIL_RE.findall(text):
        e = e.lower()
        if e in by_email:
            m = by_email[e]
            found[e] = m.user_id if m else (space.owner if space.owner != "local" else None)
    low = text.lower()
    for m in members:
        if m.name and f"@{m.name.lower()}" in low:
            found[m.email] = m.user_id
    return [(uid, e) for e, uid in found.items()][:20]


@spaces.get("/{space_id}/comments")
def list_comments(
    space_id: str,
    target: str | None = Query(default=None, max_length=80),
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    space, _ = access(db, space_id, principal, "viewer")
    q = select(AiSpaceComment).where(AiSpaceComment.space_id == space.id)
    if target:
        q = q.where(AiSpaceComment.target == target)
    rows = db.scalars(q.order_by(AiSpaceComment.created_at)).all()
    me = owner_of(principal)
    return {"comments": [_comment_out(c, me) for c in rows]}


@spaces.post("/{space_id}/comments")
def add_comment(
    space_id: str, body: CommentIn, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, _ = access(db, space_id, principal, "reviewer")
    me = owner_of(principal)
    comment_limiter.check(me)
    target = body.target
    if body.parent_id:
        parent = db.get(AiSpaceComment, valid_id(body.parent_id))
        if parent is None or parent.space_id != space.id:
            raise HTTPException(status_code=404, detail="Comment not found")
        target = parent.target
    mentioned = _mentions(db, space, body.body)
    c = AiSpaceComment(
        space_id=space.id,
        parent_id=body.parent_id,
        target=target,
        author=me,
        author_name=display_name(principal)[:200],
        body=body.body,
        mentions=[e for _, e in mentioned],
    )
    db.add(c)
    db.flush()
    who = display_name(principal)
    for uid, email in mentioned:
        if email == (principal.email or "").lower():
            continue
        _notify(
            db,
            uid,
            email,
            f'{who} mentioned you in "{space.name}"',
            body.body[:500],
            f"/spaces/{space.id}?comment={c.id}",
        )
    return _comment_out(c, me)


def _comment(db: Session, space: AiSpace, comment_id: str) -> AiSpaceComment:
    c = db.get(AiSpaceComment, valid_id(comment_id))
    if c is None or c.space_id != space.id:
        raise HTTPException(status_code=404, detail="Comment not found")
    return c


@spaces.patch("/{space_id}/comments/{comment_id}")
def edit_comment(
    space_id: str,
    comment_id: str,
    body: CommentPatch,
    principal: Principal = Depends(require_account),
    db: Session = Depends(get_db),
):
    space, role = access(db, space_id, principal, "reviewer")
    c = _comment(db, space, comment_id)
    me = owner_of(principal)
    if body.body is not None:
        if c.author != me:
            raise HTTPException(status_code=403, detail="Only the author can edit a comment")
        c.body = body.body
    if body.resolved is not None:
        c.resolved = body.resolved
    c.updated_at = utcnow()
    return _comment_out(c, me)


@spaces.delete("/{space_id}/comments/{comment_id}")
def delete_comment(
    space_id: str, comment_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)
):
    space, role = access(db, space_id, principal, "reviewer")
    c = _comment(db, space, comment_id)
    if c.author != owner_of(principal) and role != "owner":
        raise HTTPException(status_code=403, detail="Only the author or the owner can delete a comment")
    for child in db.scalars(select(AiSpaceComment).where(AiSpaceComment.parent_id == c.id)).all():
        db.delete(child)
    db.delete(c)
    return {"deleted": True}


# ---- stats ------------------------------------------------------------------------------------


@spaces.get("/{space_id}/stats")
def stats(space_id: str, principal: Principal = Depends(require_account), db: Session = Depends(get_db)):
    space = _require_owner(db, space_id, principal)
    rows = db.execute(
        select(
            AiSpaceEvent.actor,
            AiSpaceEvent.actor_name,
            AiSpaceEvent.kind,
            func.count(),
            func.max(AiSpaceEvent.created_at),
        )
        .where(AiSpaceEvent.space_id == space.id)
        .group_by(AiSpaceEvent.actor, AiSpaceEvent.actor_name, AiSpaceEvent.kind)
    ).all()
    people: dict[str, dict[str, Any]] = {}
    totals = {"views": 0, "questions": 0}
    for actor, name, kind, n, last in rows:
        p = people.setdefault(
            actor, {"name": name, "views": 0, "questions": 0, "last_active": None, "is_owner": actor == space.owner}
        )
        if kind == "view":
            p["views"] += n
            totals["views"] += n
        elif kind == "ask":
            p["questions"] += n
            totals["questions"] += n
        if last and (p["last_active"] is None or iso(last) > p["last_active"]):
            p["last_active"] = iso(last)
    return {"totals": totals, "people": sorted(people.values(), key=lambda p: -(p["views"] + p["questions"]))}
