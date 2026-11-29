"""AI Assistant API (``/api/ai``): chat with citations, summaries, writing, translation, natural-language
actions, redaction suggestions, audio overviews, slides and PDF Spaces.

Optional and off unless configured (see :mod:`app.ai`): every endpoint except ``GET /status``
answers ``503 {code: "ai_not_configured"}`` until a provider is set up. Calls to Claude use the
official SDK through ``client.beta.messages`` with server-side refusal fallbacks enabled by default
(``betas=["server-side-fallback-2026-07-01"]``, ``fallbacks="default"``); see
:mod:`app.ai.providers` for the full request policy (effort levels, caching, citations, streaming).

Usage is metered per owner and month (``ai_usage``) against a per-plan token allowance
(free 0, plus 200k, pro 2M, max 10M; ``FOLIO_AI_MONTHLY_TOKENS_<TIER>`` overrides, -1 = unlimited).
Image generation is not available (Claude does not generate images); ``/status`` says so.

Also here: answer feedback (thumbs up / down with a note) and its stats, public share links for one
answer (``/ai/shared/<token>``, expiring snapshots), transcripts (.vtt / .srt / .txt / .md / .docx)
for chat and summaries with ``{turn, timestamp}`` citations, multi-document natural-language actions,
and editing a generated deck (refine one slide with the model, re-render without it).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import AfterValidator, BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..ai import providers as prov
from ..ai.actions import ALLOWED_ENDPOINTS, available_intents, compile_calls, documents_digest, tool_defs
from ..ai.chat import ChatRequest, chat_or_http, stream_chat
from ..ai.common import (
    RateLimiter,
    check_quota,
    display_name,
    http_error,
    owner_of,
    quota_info,
    record_usage,
    sse,
    wants_sse,
)
from ..ai.docs import LoadedDoc, combined_sha, find_rects, load_file, page_timestamps, prepare, turn_for
from ..ai.media import render_mp3, tts_enabled
from ..ai.prompts import (
    JSON_SYSTEM,
    LENGTH_HINT,
    PLANNER_SYSTEM,
    PODCAST_SYSTEM,
    REDACT_SYSTEM,
    REWRITE_MODES,
    SLIDE_REFINE_SYSTEM,
    SLIDES_SYSTEM,
    SUMMARY_KIND,
    TRANSCRIPT_HINT,
    WRITING_SYSTEM,
    podcast_schema,
    redact_schema,
    rewrite_schema,
    slide_schema,
    slides_schema,
    summary_schema,
)
from ..ai.providers import AiError, Usage, get_provider, provider_name
from ..auth import Principal, client_ip, get_principal
from ..config import settings
from ..db import get_db, iso, session_scope, utcnow
from ..jobs import jobs
from ..models.ai import AiConversation, AiMessage, AiSharedAnswer
from ..pdfutil import file_out, with_suffix
from ..schemas import JobOut, ToolResult
from ..storage import store

log = logging.getLogger("folio.ai")


def ai_configured() -> None:
    """Router dependency: 503 with setup instructions until a provider is configured."""
    if provider_name() is None:
        raise http_error(prov.not_configured())


router = APIRouter(prefix="/api/ai", tags=["ai"])
# Endpoints that need a configured provider hang off this sub-router; /status stays reachable.
api = APIRouter(dependencies=[Depends(ai_configured)])

# ---- plan gating --------------------------------------------------------------------------------

TOOL_TIERS: dict[str, str] = {
    "ai-assistant": "pro",
    "ai-summary": "pro",
    "ai-rewrite": "pro",
    "ai-translate": "pro",
    "ai-actions": "pro",
    "ai-actions-run": "pro",
    "ai-redact-suggest": "pro",
    "ai-redact": "pro",  # catalog card id (frontend) for the redaction finder
    "ai-audio-overview": "pro",
    "ai-audio-render": "pro",
    "ai-slides": "pro",
    "ai-slides-render": "pro",
    "ai-conversations": "free",
    "ai-share-answer": "free",
    "pdf-spaces": "pro",
    # collaborators act in someone else's space (the owner's allowance pays for AI calls there)
    "ai-space-ask": "free",
    "ai-space-collab": "free",
}
TOOL_LABELS: dict[str, str] = {
    "ai-assistant": "The AI Assistant",
    "ai-summary": "AI summaries",
    "ai-rewrite": "AI writing",
    "ai-translate": "AI document translation",
    "ai-actions": "Natural-language PDF actions",
    "ai-actions-run": "Running AI actions",
    "ai-redact-suggest": "AI redaction suggestions",
    "ai-redact": "The AI redaction finder",
    "ai-audio-overview": "Audio overviews",
    "ai-audio-render": "Audio overview MP3 rendering",
    "ai-slides": "Document to presentation",
    "ai-slides-render": "Re-rendering an edited presentation",
    "ai-conversations": "AI conversations",
    "ai-share-answer": "Sharing an AI answer",
    "pdf-spaces": "PDF Spaces",
    "ai-space-ask": "Asking questions in a Space",
    "ai-space-collab": "Collaborating in a Space",
}
_S = "/api/ai/spaces/{space_id}"
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/ai/chat"): "ai-assistant",
    ("DELETE", "/api/ai/conversations/{conversation_id}"): "ai-conversations",
    ("POST", "/api/ai/conversations/{conversation_id}/messages/{message_id}/feedback"): "ai-conversations",
    ("POST", "/api/ai/conversations/{conversation_id}/messages/{message_id}/share"): "ai-share-answer",
    ("DELETE", "/api/ai/shares/{share_id}"): "ai-share-answer",
    ("POST", "/api/ai/summary"): "ai-summary",
    ("POST", "/api/ai/rewrite"): "ai-rewrite",
    ("POST", "/api/ai/translate-document"): "ai-translate",
    ("POST", "/api/ai/actions/plan"): "ai-actions",
    ("POST", "/api/ai/actions/execute"): "ai-actions-run",
    ("POST", "/api/ai/redact-suggest"): "ai-redact-suggest",
    ("POST", "/api/ai/audio-overview"): "ai-audio-overview",
    ("POST", "/api/ai/audio-overview/render"): "ai-audio-render",
    ("POST", "/api/ai/slides"): "ai-slides",
    ("POST", "/api/ai/slides/refine"): "ai-slides",
    ("POST", "/api/ai/slides/render"): "ai-slides-render",
    # spaces: creating, managing and sharing (owner, Pro)
    ("POST", "/api/ai/spaces"): "pdf-spaces",
    ("PUT", _S): "pdf-spaces",
    ("DELETE", _S): "pdf-spaces",
    ("POST", _S + "/members"): "pdf-spaces",
    ("PATCH", _S + "/members/{member_id}"): "pdf-spaces",
    ("DELETE", _S + "/members/{member_id}"): "pdf-spaces",
    ("POST", _S + "/links"): "pdf-spaces",
    ("DELETE", _S + "/links/{link_id}"): "pdf-spaces",
    ("POST", _S + "/unshare"): "pdf-spaces",
    ("POST", _S + "/duplicate"): "pdf-spaces",
    ("POST", _S + "/org-shares"): "pdf-spaces",
    ("DELETE", _S + "/org-shares/{share_id}"): "pdf-spaces",
    ("POST", _S + "/access-requests/{request_id}/approve"): "pdf-spaces",
    ("POST", _S + "/access-requests/{request_id}/decline"): "pdf-spaces",
    # spaces: AI inside a space (charged to the space owner's allowance)
    ("POST", _S + "/ask"): "ai-space-ask",
    ("POST", _S + "/overview"): "ai-space-ask",
    ("POST", _S + "/compare"): "ai-space-ask",
    # spaces: collaboration (role-checked per space)
    ("POST", _S + "/sources"): "ai-space-collab",
    ("PATCH", _S + "/sources/{source_id}"): "ai-space-collab",
    ("DELETE", _S + "/sources/{source_id}"): "ai-space-collab",
    ("POST", _S + "/sources/{source_id}/open"): "ai-space-collab",
    ("PUT", _S + "/overview"): "ai-space-collab",
    ("POST", _S + "/notes"): "ai-space-collab",
    ("PUT", _S + "/notes/{note_id}"): "ai-space-collab",
    ("DELETE", _S + "/notes/{note_id}"): "ai-space-collab",
    ("POST", _S + "/assistants"): "ai-space-collab",
    ("DELETE", _S + "/assistants/{assistant_id}"): "ai-space-collab",
    ("POST", _S + "/comments"): "ai-space-collab",
    ("PATCH", _S + "/comments/{comment_id}"): "ai-space-collab",
    ("DELETE", _S + "/comments/{comment_id}"): "ai-space-collab",
    ("POST", _S + "/access-requests"): "ai-space-collab",
    ("POST", _S + "/leave"): "ai-space-collab",
    ("POST", "/api/ai/spaces/join/{token}"): "ai-space-collab",
}
MULTI_INPUT_TOOLS: set[str] = {"ai-assistant"}
NON_TASK_TOOLS: set[str] = {
    "ai-actions-run",
    "ai-conversations",
    "ai-share-answer",
    "ai-slides-render",
    "pdf-spaces",
    "ai-space-ask",
    "ai-space-collab",
}
MULTI_INPUT_TOOLS |= {"ai-actions", "ai-actions-run"}
FEATURES: dict[str, list[str]] = {
    "plus": ["AI Assistant trial allowance: 200k AI tokens a month (when AI is enabled on the server)"],
    "pro": [
        "AI Assistant: chat with PDFs with page citations, generative summaries, AI writing and translation",
        "Natural-language actions, AI redaction suggestions, audio overviews and document-to-slides",
        "PDF Spaces: multi-document AI workspaces you can share with roles; 2M AI tokens a month",
    ],
    "max": ["10M AI tokens a month"],
}


# ---- helpers ----------------------------------------------------------------------------------


class AiAdminSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    # E-mail addresses (comma-separated JSON list) that see AI feedback statistics for every user.
    ai_admin_emails: list[str] = []
    # Days a shared answer link stays valid when the request does not say.
    ai_share_default_days: int = 30


ai_admin_settings = AiAdminSettings()
shared_limiter = RateLimiter(60, 60.0)  # per IP: public shared-answer pages


def _is_ai_admin(principal: Principal) -> bool:
    email = (principal.email or "").strip().lower()
    return bool(email) and email in {e.strip().lower() for e in ai_admin_settings.ai_admin_emails if e.strip()}


def _transcript_citations(citations: list[dict[str, Any]], loaded: list[LoadedDoc]) -> bool:
    """Add ``{turn, timestamp, speaker}`` to citations of transcript sources. True when any changed."""
    changed = False
    for c in citations:
        di = c.get("doc_index")
        if not isinstance(di, int) or not 0 <= di < len(loaded) or not loaded[di].turns:
            continue
        t = turn_for(loaded[di], int(c.get("page") or 0), str(c.get("cited_text") or ""))
        if t is None:
            continue
        c.update({"turn": t["turn"], "timestamp": t["timestamp"], "speaker": t["speaker"], "kind": "transcript"})
        changed = True
    return changed


def _persist_citations(message_id: str | None, citations: list[dict[str, Any]]) -> None:
    if not message_id:
        return
    with session_scope() as db:
        m = db.get(AiMessage, message_id)
        if m is not None:
            m.citations = citations


def _with_transcripts(result: dict[str, Any], loaded: list[LoadedDoc]) -> dict[str, Any]:
    if _transcript_citations(result.get("citations") or [], loaded):
        _persist_citations(result.get("message_id"), result["citations"])
    return result


def _sse_with_transcripts(stream, loaded: list[LoadedDoc]):  # noqa: ANN001 - generator of SSE chunks
    for chunk in stream:
        if chunk.startswith("event: done\n"):
            try:
                data = json.loads(chunk.split("data: ", 1)[1])
            except (IndexError, ValueError):
                yield chunk
                continue
            yield sse("done", _with_transcripts(data, loaded))
            continue
        yield chunk


def _ai(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except AiError as e:
        raise http_error(e) from e


def _caller(principal: Principal) -> tuple[str, str]:
    return owner_of(principal), principal.tier


def _load_files(file_id: str | None, file_ids: list[str] | None, password: str | None = None) -> list[LoadedDoc]:
    ids = list(dict.fromkeys(([file_id] if file_id else []) + list(file_ids or [])))
    if not ids:
        raise HTTPException(status_code=400, detail="Provide file_id or file_ids")
    if len(ids) > 20:
        raise HTTPException(status_code=400, detail="Chat with at most 20 documents at once")
    return [load_file(fid, password) for fid in ids]


def _sources_or_file(
    db: Session, principal: Principal, file_id: str | None, space_id: str | None, password: str | None = None
) -> list[LoadedDoc]:
    if space_id:
        from ..ai.spaces import access, loaded_sources  # noqa: PLC0415

        space, _ = access(db, space_id, principal, "viewer")
        loaded = [ld for _, ld in loaded_sources(db, space.id)]
        if not loaded:
            raise HTTPException(status_code=400, detail="This space has no sources yet")
        return loaded
    if not file_id:
        raise HTTPException(status_code=400, detail="Provide file_id or space_id")
    return [load_file(file_id, password)]


def _valid_pages(pages: Any, n: int) -> list[int]:
    out = []
    for p in pages or []:
        if isinstance(p, (int, float)) and 1 <= int(p) <= n and int(p) not in out:
            out.append(int(p))
    return out[:20]


LANG_RE = re.compile(r"^[\w \-()'.,]{1,40}$", re.U)


def _lang(v: str | None) -> str | None:
    if v is None or not v.strip():
        return None
    v = v.strip()
    if not LANG_RE.fullmatch(v):
        raise ValueError("Invalid language")
    return v


def _lang_req(v: str) -> str:
    out = _lang(v)
    if out is None:
        raise ValueError("Choose a language")
    return out


Lang = Annotated[str | None, AfterValidator(_lang)]
LangReq = Annotated[str, AfterValidator(_lang_req)]


# ---- status -------------------------------------------------------------------------------------


@router.get("/status")
def status(principal: Principal = Depends(get_principal)):
    name = provider_name()
    owner, tier = _caller(principal)
    enabled = name is not None
    model = None
    if name == "anthropic":
        model = prov.ai_settings.ai_model
    elif name == "ollama":
        model = prov.ai_settings.ollama_model
    return {
        "enabled": enabled,
        "provider": name,
        "model": model,
        "fast_model": prov.ai_settings.ai_fast_model if name == "anthropic" else model,
        "features": {
            "chat": enabled,
            "citations": enabled,
            "native_citations": name == "anthropic",
            "streaming": enabled,
            "summary": enabled,
            "rewrite": enabled,
            "translate_document": enabled,
            "actions": enabled,
            "redact_suggest": enabled,
            "spaces": enabled,
            "audio_overview": enabled,
            "server_tts": enabled and tts_enabled(),
            "slides": enabled,
            "image_generation": False,
        },
        "quota": quota_info(owner, tier) if enabled else None,
        "setup": None if enabled else prov.SETUP_MESSAGE,
        "limits": {"max_files": 20, "context_tokens": prov.ai_settings.ai_context_tokens, "space_sources": 100},
    }


# ---- chat ---------------------------------------------------------------------------------------


class Selection(BaseModel):
    page: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=4000)


class ChatIn(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = Field(default=None, max_length=20)
    space_id: str | None = None
    conversation_id: str | None = Field(default=None, max_length=36)
    message: str = Field(min_length=1, max_length=8000)
    selection: Selection | None = None
    language: Lang = Field(default=None, max_length=40)
    assistant_id: str | None = Field(default=None, max_length=60)
    password: str | None = None


def _respond(req: ChatRequest, request: Request):
    transcripts = any(ld.turns for ld in req.loaded)
    if wants_sse(request.headers.get("accept")):
        stream = stream_chat(req)
        return StreamingResponse(
            _sse_with_transcripts(stream, req.loaded) if transcripts else stream,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    result = chat_or_http(req)
    return _with_transcripts(result, req.loaded) if transcripts else result


@api.post("/chat")
def chat(body: ChatIn, request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Ask about one or more PDFs (or a space). SSE stream with ``Accept: text/event-stream``."""
    if body.space_id:
        from ..ai.spaces_api import build_space_chat  # noqa: PLC0415

        req = build_space_chat(
            db,
            principal,
            body.space_id,
            body.message,
            body.conversation_id,
            body.selection.model_dump() if body.selection else None,
            body.language,
            body.assistant_id,
        )
        db.commit()
        return _respond(req, request)
    owner, tier = _caller(principal)
    loaded = _load_files(body.file_id, body.file_ids, body.password)
    shas = [d.sha for d in loaded]
    req = ChatRequest(
        loaded=loaded,
        message=body.message,
        conv_owner=owner,
        quota_owner=owner,
        quota_tier=tier,
        conversation_id=body.conversation_id,
        selection=body.selection.model_dump() if body.selection else None,
        language=body.language,
        file_shas=shas,
        file_sha=combined_sha(shas),
    )
    return _respond(req, request)


def _conv_out(c: AiConversation, messages: list[AiMessage] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": c.id,
        "title": c.title,
        "file_sha": c.file_sha,
        "file_shas": c.file_shas or [],
        "file_names": c.file_names or [],
        "space_id": c.space_id,
        "created": iso(c.created_at),
        "updated": iso(c.updated_at),
    }
    if messages is not None:
        out["messages"] = [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "citations": m.citations or [],
                "segments": (m.meta or {}).get("segments"),
                "follow_ups": (m.meta or {}).get("follow_ups") or [],
                "selection": (m.meta or {}).get("selection"),
                "feedback": m.feedback or 0,
                "feedback_note": m.feedback_note,
                "created": iso(m.created_at),
            }
            for m in messages
        ]
    return out


@api.get("/conversations")
def list_conversations(
    file_sha: str | None = Query(default=None, max_length=64),
    file_id: str | None = Query(default=None, max_length=32),
    space_id: str | None = Query(default=None, max_length=36),
    limit: int = Query(default=50, ge=1, le=200),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    owner = owner_of(principal)
    q = select(AiConversation).where(AiConversation.owner == owner)
    if file_id and not file_sha:
        file_sha = load_file(file_id).sha
    if file_sha:
        if not re.fullmatch(r"[0-9a-f]{64}", file_sha):
            raise HTTPException(status_code=400, detail="Invalid file_sha")
        q = q.where(AiConversation.file_sha == file_sha)
    if space_id:
        q = q.where(AiConversation.space_id == space_id)
    elif not file_sha:
        q = q.where(AiConversation.space_id.is_(None))
    rows = db.scalars(q.order_by(AiConversation.updated_at.desc()).limit(limit)).all()
    return {"conversations": [_conv_out(c) for c in rows], "file_sha": file_sha}


def _own_conv(db: Session, conversation_id: str, principal: Principal) -> AiConversation:
    c = db.get(AiConversation, conversation_id[:36])
    if c is None or c.owner != owner_of(principal):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return c


@api.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    c = _own_conv(db, conversation_id, principal)
    msgs = db.scalars(
        select(AiMessage).where(AiMessage.conversation_id == c.id).order_by(AiMessage.created_at, AiMessage.id)
    ).all()
    return _conv_out(c, list(msgs))


@api.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    c = _own_conv(db, conversation_id, principal)
    for m in db.scalars(select(AiMessage).where(AiMessage.conversation_id == c.id)).all():
        db.delete(m)
    db.delete(c)
    return {"deleted": True}


# ---- feedback -------------------------------------------------------------------------------------


class FeedbackIn(BaseModel):
    rating: Literal[1, -1, 0]
    note: str | None = Field(default=None, max_length=2000)


def _own_message(db: Session, conversation_id: str, message_id: str, principal: Principal) -> tuple:
    c = _own_conv(db, conversation_id, principal)
    m = db.get(AiMessage, message_id[:36])
    if m is None or m.conversation_id != c.id:
        raise HTTPException(status_code=404, detail="Message not found")
    return c, m


@router.post("/conversations/{conversation_id}/messages/{message_id}/feedback")
def message_feedback(
    conversation_id: str,
    message_id: str,
    body: FeedbackIn,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Rate an answer: 1 helpful, -1 not helpful, 0 clears the rating. Owner only."""
    _c, m = _own_message(db, conversation_id, message_id, principal)
    if m.role != "assistant":
        raise HTTPException(status_code=400, detail="Only answers can be rated")
    m.feedback = body.rating or None
    note = (body.note or "").strip()
    m.feedback_note = note[:2000] if note and body.rating else None
    m.feedback_at = utcnow() if body.rating else None
    return {"message_id": m.id, "feedback": body.rating, "feedback_note": m.feedback_note}


@router.get("/feedback/stats")
def feedback_stats(
    scope: Literal["mine", "all"] = "mine",
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Answer ratings: your own (default), or everyone's for AI admins (``FOLIO_AI_ADMIN_EMAILS``)."""
    if scope == "all" and not _is_ai_admin(principal):
        raise HTTPException(status_code=403, detail="Only AI administrators can see everyone's feedback")
    q = (
        select(AiMessage.feedback, func.count())
        .join(AiConversation, AiConversation.id == AiMessage.conversation_id)
        .where(AiMessage.role == "assistant", AiMessage.feedback.is_not(None), AiMessage.feedback != 0)
    )
    rq = (
        select(AiMessage, AiConversation.title)
        .join(AiConversation, AiConversation.id == AiMessage.conversation_id)
        .where(AiMessage.feedback == -1)
    )
    if scope == "mine":
        owner = owner_of(principal)
        q = q.where(AiConversation.owner == owner)
        rq = rq.where(AiConversation.owner == owner)
    counts = {int(r): int(n) for r, n in db.execute(q.group_by(AiMessage.feedback)).all()}
    up, down = counts.get(1, 0), counts.get(-1, 0)
    answers_q = (
        select(func.count())
        .select_from(AiMessage)
        .join(AiConversation, AiConversation.id == AiMessage.conversation_id)
        .where(AiMessage.role == "assistant")
    )
    if scope == "mine":
        answers_q = answers_q.where(AiConversation.owner == owner_of(principal))
    answers = int(db.scalar(answers_q) or 0)
    recent = db.execute(rq.order_by(AiMessage.feedback_at.desc()).limit(20)).all()
    return {
        "scope": scope,
        "is_admin": _is_ai_admin(principal),
        "answers": answers,
        "rated": up + down,
        "up": up,
        "down": down,
        "satisfaction": round(up / (up + down), 3) if up + down else None,
        "recent_negative": [
            {
                "conversation_id": m.conversation_id,
                "message_id": m.id,
                "conversation": title,
                "note": m.feedback_note,
                "excerpt": (m.content or "")[:240],
                "rated_at": iso(m.feedback_at),
            }
            for m, title in recent
        ],
    }


# ---- share an answer --------------------------------------------------------------------------------


class ShareAnswerIn(BaseModel):
    expires_in_days: int | None = Field(default=None, ge=1, le=365)


_SHARE_KEEP = ("index", "page", "cited_text", "document", "turn", "timestamp", "speaker")


def _share_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def answer_markdown(question: str, answer: str, citations: list[dict[str, Any]], documents: list[str]) -> str:
    """Markdown export of one answer with its numbered citations."""
    lines = []
    if question.strip():
        lines += [f"> **Question:** {question.strip()}", ""]
    lines += [answer.strip(), ""]
    if citations:
        lines.append("**Sources**")
        lines.append("")
        for c in citations:
            where = f"{c['timestamp']}" if c.get("timestamp") else f"p. {c.get('page')}" if c.get("page") else ""
            who = f" {c['speaker']}:" if c.get("speaker") else ""
            doc = f"{c.get('document')}, " if c.get("document") and len(documents) > 1 else ""
            quote = re.sub(r"\s+", " ", str(c.get("cited_text") or "")).strip()
            lines.append(f"{c.get('index', '')}. {doc}{where} -{who} \u201c{quote[:500]}\u201d")
    return "\n".join(lines).strip() + "\n"


def _question_for(db: Session, m: AiMessage) -> str:
    q = db.scalars(
        select(AiMessage)
        .where(
            AiMessage.conversation_id == m.conversation_id,
            AiMessage.role == "user",
            AiMessage.created_at <= m.created_at,
        )
        .order_by(AiMessage.created_at.desc(), AiMessage.id.desc())
        .limit(1)
    ).first()
    return q.content if q is not None else ""


@router.post("/conversations/{conversation_id}/messages/{message_id}/share")
def share_answer(
    conversation_id: str,
    message_id: str,
    body: ShareAnswerIn | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Create a public, expiring link to a snapshot of one answer (question, answer, cited quotes)."""
    c, m = _own_message(db, conversation_id, message_id, principal)
    if m.role != "assistant" or not (m.content or "").strip():
        raise HTTPException(status_code=400, detail="Only answers can be shared")
    owner = owner_of(principal)
    active = db.scalar(
        select(func.count())
        .select_from(AiSharedAnswer)
        .where(AiSharedAnswer.owner == owner, AiSharedAnswer.revoked_at.is_(None))
    )
    if (active or 0) >= 1000:
        raise HTTPException(status_code=400, detail="You have too many shared answers; revoke some first")
    days = (body.expires_in_days if body else None) or max(1, min(365, ai_admin_settings.ai_share_default_days))
    token = secrets.token_urlsafe(32)
    citations = [{k: v for k, v in x.items() if k in _SHARE_KEEP} for x in (m.citations or []) if isinstance(x, dict)]
    question = _question_for(db, m)
    row = AiSharedAnswer(
        token_hash=_share_token_hash(token),
        owner=owner,
        conversation_id=c.id,
        message_id=m.id,
        question=question[:8000],
        answer=m.content,
        citations=citations[:100],
        documents=list(c.file_names or [])[:20],
        shared_by_name=display_name(principal)[:200],
        expires_at=utcnow() + timedelta(days=days),
    )
    db.add(row)
    db.flush()
    return {
        "id": row.id,
        "token": token,
        "url": settings.public_url.rstrip("/") + f"/ai/shared/{token}",
        "expires_at": iso(row.expires_at),
        "markdown": answer_markdown(question, m.content, citations, row.documents),
    }


@router.delete("/shares/{share_id}")
def revoke_shared_answer(share_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row = db.get(AiSharedAnswer, share_id[:36])
    if row is None or row.owner != owner_of(principal):
        raise HTTPException(status_code=404, detail="Shared answer not found")
    row.revoked_at = row.revoked_at or utcnow()
    return {"revoked": True}


@router.get("/shared/{token}")
def shared_answer(token: str, request: Request, db: Session = Depends(get_db)):
    """Public: the shared snapshot of an answer. 404 for unknown tokens, 410 once expired or revoked."""
    shared_limiter.check(client_ip(request))
    if not re.fullmatch(r"[A-Za-z0-9_\-]{20,100}", token):
        raise HTTPException(status_code=404, detail="Shared answer not found")
    row = db.scalar(select(AiSharedAnswer).where(AiSharedAnswer.token_hash == _share_token_hash(token)))
    if row is None:
        raise HTTPException(status_code=404, detail="Shared answer not found")
    if row.revoked_at is not None or (row.expires_at is not None and row.expires_at < utcnow()):
        raise HTTPException(
            status_code=410, detail={"code": "share_expired", "message": "This shared answer is no longer available."}
        )
    row.views = (row.views or 0) + 1
    return {
        "question": row.question,
        "answer": row.answer,
        "citations": row.citations or [],
        "documents": row.documents or [],
        "shared_by": row.shared_by_name,
        "created": iso(row.created_at),
        "expires_at": iso(row.expires_at),
        "markdown": answer_markdown(row.question, row.answer, row.citations or [], row.documents or []),
    }


# ---- summaries ----------------------------------------------------------------------------------

SummaryKind = Literal["overview", "generative", "executive", "bullets", "obligations-dates", "meeting", "custom"]


class SummaryIn(BaseModel):
    file_id: str
    kind: SummaryKind = "overview"
    length: Literal["short", "medium", "long"] = "medium"
    language: Lang = Field(default=None, max_length=40)
    prompt: str | None = Field(default=None, max_length=4000)
    format: Literal["json", "pdf", "docx"] = "json"
    password: str | None = None


_ITEM_LISTS = ("bullets", "key_insights", "payment_terms", "termination", "penalties", "decisions", "discussion")
_PAGE_LISTS = ("sections", "parties", "dates", "obligations", "action_items")


def _clean_summary(data: dict[str, Any], n: int) -> dict[str, Any]:
    out: dict[str, Any] = {
        "title": str(data.get("title") or "")[:300],
        "overview": str(data.get("overview") or ""),
        "overview_pages": _valid_pages(data.get("overview_pages"), n),
    }
    for k in _ITEM_LISTS:
        out[k] = [
            {"text": str(i.get("text") or ""), "pages": _valid_pages(i.get("pages"), n)}
            for i in data.get(k) or []
            if isinstance(i, dict) and str(i.get("text") or "").strip()
        ][:60]
    for k in _PAGE_LISTS:
        rows = []
        for i in data.get(k) or []:
            if not isinstance(i, dict):
                continue
            row = {kk: str(v) for kk, v in i.items() if kk != "pages" and isinstance(v, (str, int, float))}
            row["pages"] = _valid_pages(i.get("pages"), n)
            rows.append(row)
        out[k] = rows[:80]
    out["outline"] = [
        {
            "title": str(i.get("title") or "")[:200],
            "page": int(i["page"]) if isinstance(i.get("page"), (int, float)) and 1 <= int(i["page"]) <= n else None,
            "level": max(1, min(4, int(i.get("level") or 1))) if isinstance(i.get("level"), (int, float)) else 1,
        }
        for i in data.get("outline") or []
        if isinstance(i, dict) and i.get("title")
    ][:120]
    return out


_SECTION_TITLES = {
    "bullets": "Key points",
    "key_insights": "Key insights",
    "sections": "Section summaries",
    "outline": "Outline",
    "parties": "Parties",
    "dates": "Dates and deadlines",
    "obligations": "Obligations",
    "payment_terms": "Payment terms",
    "termination": "Termination",
    "penalties": "Penalties",
    "decisions": "Decisions",
    "action_items": "Action items",
    "discussion": "Key discussion",
}


def summary_blocks(s: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """(heading, paragraphs) blocks for exports."""

    def pg(p: list[int]) -> str:
        return f" (p. {', '.join(map(str, p))})" if p else ""

    blocks: list[tuple[str, list[str]]] = []
    if s.get("overview"):
        blocks.append(("Overview", [s["overview"] + pg(s.get("overview_pages") or [])]))
    for k, title in _SECTION_TITLES.items():
        items = s.get(k) or []
        if not items:
            continue
        lines = []
        for i in items:
            if k == "outline":
                lines.append(("  " * (i["level"] - 1)) + i["title"] + (f" - p. {i['page']}" if i.get("page") else ""))
            elif k == "sections":
                lines.append(f"{i.get('title', '')}: {i.get('summary', '')}{pg(i.get('pages') or [])}")
            elif k == "parties":
                lines.append(f"{i.get('name', '')} - {i.get('role', '')}{pg(i.get('pages') or [])}")
            elif k == "dates":
                lines.append(f"{i.get('date', '')}: {i.get('description', '')}{pg(i.get('pages') or [])}")
            elif k == "obligations":
                due = f" (due {i['due']})" if i.get("due") else ""
                lines.append(f"{i.get('party', '')}: {i.get('obligation', '')}{due}{pg(i.get('pages') or [])}")
            elif k == "action_items":
                who = f" - {i['owner']}" if i.get("owner") else ""
                due = f" (due {i['due']})" if i.get("due") else ""
                lines.append(f"{i.get('task', '')}{who}{due}{pg(i.get('pages') or [])}")
            else:
                lines.append(i.get("text", "") + pg(i.get("pages") or []))
        blocks.append((title, lines))
    return blocks


def _export_summary(s: dict[str, Any], fmt: str, source_name: str) -> Any:
    title = s.get("title") or f"Summary of {source_name}"
    blocks = summary_blocks(s)
    if fmt == "docx":
        import docx  # noqa: PLC0415

        d = docx.Document()
        d.add_heading(title, level=0)
        for heading, lines in blocks:
            d.add_heading(heading, level=1)
            for ln in lines:
                d.add_paragraph(ln, style="List Bullet" if heading != "Overview" else None)
        fid, path = store.output_path(with_suffix(source_name, "-summary", ".docx"))
        d.save(str(path))
        return file_out(
            store.register_output(fid, path, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        )
    import html as _html  # noqa: PLC0415

    import pymupdf  # noqa: PLC0415

    parts = [f"<h1>{_html.escape(title)}</h1>"]
    for heading, lines in blocks:
        parts.append(f"<h2>{_html.escape(heading)}</h2>")
        if heading == "Overview":
            parts += [f"<p>{_html.escape(ln)}</p>" for ln in lines]
        else:
            parts.append("<ul>" + "".join(f"<li>{_html.escape(ln)}</li>" for ln in lines) + "</ul>")
    css = (
        "body{font-family:sans-serif;font-size:11pt;line-height:1.4} h1{font-size:20pt;color:#1d4ed8}"
        "h2{font-size:14pt;margin-top:14pt} li{margin-bottom:4pt}"
    )
    story = pymupdf.Story(html="".join(parts), user_css=css)
    fid, path = store.output_path(with_suffix(source_name, "-summary", ".pdf"))
    writer = pymupdf.DocumentWriter(str(path))
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (54, 54, -54, -54)
    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    return file_out(store.register_output(fid, path, "application/pdf"))


@api.post("/summary")
def summary(body: SummaryIn, principal: Principal = Depends(get_principal)):
    owner, tier = _caller(principal)
    if body.kind == "custom" and not (body.prompt or "").strip():
        raise HTTPException(status_code=400, detail="Describe the summary you want in 'prompt'")
    provider = _ai(get_provider)
    check_quota(owner, tier)
    ld = load_file(body.file_id, body.password)
    prepared = prepare([ld], body.prompt or "summary overview purpose conclusions key points dates obligations")
    instr = [
        SUMMARY_KIND[body.kind],
        LENGTH_HINT[body.length],
        "Fill only the fields relevant to this kind of summary; leave the others as empty lists or strings.",
    ]
    if body.kind == "custom":
        instr.append(f"<instructions>\n{body.prompt}\n</instructions>")
    if body.language:
        instr.append(f"Write the summary in {body.language}.")
    if ld.turns:
        instr.append(TRANSCRIPT_HINT)
    if prepared.retrieval:
        instr.append("Only part of the document is included; summarize what is provided.")
    data, usage = _ai(provider.json, JSON_SYSTEM, prepared.docs, "\n".join(instr), summary_schema(), effort="high")
    record_usage(owner, usage)
    clean = _clean_summary(data, len(ld.pages))
    outputs = []
    if body.format in ("pdf", "docx"):
        outputs.append(_export_summary(clean, body.format, ld.title))
    return {
        "kind": body.kind,
        "length": body.length,
        "summary": clean,
        "file_id": body.file_id,
        "document": ld.title,
        "page_count": len(ld.pages),
        "outputs": outputs,
        "retrieval": prepared.retrieval,
        "transcript": {"turns": len(ld.turns), "page_timestamps": page_timestamps(ld)} if ld.turns else None,
        "usage": usage.as_dict(),
    }


# ---- writing --------------------------------------------------------------------------------------

RewriteMode = Literal[
    "rewrite",
    "simplify",
    "professional",
    "formal",
    "casual",
    "shorten",
    "expand",
    "clarify",
    "fix-grammar",
    "translate",
]


class RewriteIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    mode: RewriteMode = "rewrite"
    target_language: Lang = Field(default=None, max_length=40)
    tone: str | None = Field(default=None, max_length=60)
    n_alternatives: int = Field(default=1, ge=1, le=3)
    instructions: str | None = Field(default=None, max_length=1000)


@api.post("/rewrite")
def rewrite(body: RewriteIn, principal: Principal = Depends(get_principal)):
    owner, tier = _caller(principal)
    if body.mode == "translate" and not body.target_language:
        raise HTTPException(status_code=400, detail="Choose a target_language to translate into")
    provider = _ai(get_provider)
    check_quota(owner, tier)
    lines = [REWRITE_MODES[body.mode]]
    if body.target_language:
        lines.append(f"Target language: {body.target_language}.")
    if body.tone:
        lines.append(f"Tone: {body.tone}.")
    if body.instructions:
        lines.append(f"Additional instructions: {body.instructions}")
    lines.append(f"Give {body.n_alternatives} alternative version(s); 'note' says in a few words how each differs.")
    lines.append(f"<text>\n{body.text}\n</text>")
    data, usage = _ai(provider.json, WRITING_SYSTEM, [], "\n".join(lines), rewrite_schema(), effort="medium", fast=True)
    record_usage(owner, usage)
    alts = [
        {"text": str(a.get("text") or ""), "note": str(a.get("note") or "")}
        for a in data.get("alternatives") or []
        if isinstance(a, dict) and str(a.get("text") or "").strip()
    ]
    if not alts:
        raise HTTPException(status_code=502, detail={"code": "ai_bad_output", "message": "No rewrite was returned."})
    return {
        "mode": body.mode,
        "alternatives": alts[: body.n_alternatives],
        "detected_language": data.get("detected_language") or None,
        "usage": usage.as_dict(),
    }


class TranslateDocIn(BaseModel):
    file_id: str
    target_language: LangReq = Field(min_length=1, max_length=40)
    pages: str = Field(default="all", max_length=200)
    bilingual: bool = False
    password: str | None = None


@api.post("/translate-document", response_model=JobOut)
def translate_document(body: TranslateDocIn, principal: Principal = Depends(get_principal)):
    from ..ai.translate import translate_document as run  # noqa: PLC0415

    owner, tier = _caller(principal)
    provider = _ai(get_provider)
    check_quota(owner, tier)
    store.get(body.file_id)

    def work(progress) -> ToolResult:
        usage = Usage()
        try:
            return run(
                provider, body.file_id, body.target_language, body.pages, body.bilingual, body.password, progress, usage
            )
        except AiError as e:
            raise HTTPException(status_code=e.status, detail=e.message) from e
        finally:
            record_usage(owner, usage)

    return jobs.submit(work)


# ---- natural-language actions -------------------------------------------------------------------


MAX_ACTION_FILES = 20


def _action_ids(file_id: str | None, file_ids: list[str] | None) -> list[str]:
    ids = list(dict.fromkeys(([file_id] if file_id else []) + list(file_ids or [])))
    if not ids:
        raise HTTPException(status_code=400, detail="Provide file_id or file_ids")
    if len(ids) > MAX_ACTION_FILES:
        raise HTTPException(status_code=400, detail=f"Run AI actions on at most {MAX_ACTION_FILES} documents at once")
    for fid in ids:
        store.get(fid)
    return ids


class PlanIn(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = Field(default=None, max_length=MAX_ACTION_FILES)
    instruction: str = Field(min_length=1, max_length=2000)


@api.post("/actions/plan")
def plan_actions(body: PlanIn, request: Request, principal: Principal = Depends(get_principal)):
    """Plan tool steps for one document or several (each step then runs once per document)."""
    from .actions import build_catalog  # noqa: PLC0415

    owner, tier = _caller(principal)
    provider = _ai(get_provider)
    check_quota(owner, tier)
    ids = _action_ids(body.file_id, body.file_ids)
    multi = len(ids) > 1
    catalog = build_catalog(request.app)
    intents = available_intents(catalog, multi)
    tools = tool_defs(intents, catalog)
    prompt = f"{documents_digest(ids)}\n\n<request>\n{body.instruction}\n</request>\n\nPropose the tool calls now."
    calls, text, usage = _ai(provider.plan, PLANNER_SYSTEM, tools, prompt, effort="low")
    record_usage(owner, usage)
    steps, warnings = compile_calls(calls, ids[0], catalog, multi)
    return {
        "file_id": ids[0],
        "file_ids": ids,
        "instruction": body.instruction,
        "steps": steps,
        "message": text or (None if steps else "I could not map that request to an AM PDF Editor tool."),
        "warnings": warnings,
        "usage": usage.as_dict(),
    }


class PlanStep(BaseModel):
    endpoint: str | None = Field(default=None, max_length=200)
    options: dict[str, Any] = Field(default_factory=dict)
    kind: Literal["tool", "suggestion", "redact_request"] = "tool"
    label: str | None = Field(default=None, max_length=120)
    intent: str | None = Field(default=None, max_length=60)


class ExecuteIn(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = Field(default=None, max_length=MAX_ACTION_FILES)
    plan: list[PlanStep] = Field(min_length=1, max_length=12)


@api.post("/actions/execute")
def execute_actions(body: ExecuteIn, request: Request, principal: Principal = Depends(get_principal)):
    """Run a confirmed plan; every step runs once per document (``input_mode`` ``each``)."""
    from .actions import ActionIn, OutputSpec, StepIn, _forward_headers, build_catalog, execute  # noqa: PLC0415

    ids = _action_ids(body.file_id, body.file_ids)
    catalog = build_catalog(request.app)
    steps = []
    suggestions = []
    for s in body.plan:
        if s.kind == "redact_request":
            raise HTTPException(
                status_code=400,
                detail="Review the spans found for the redaction request and confirm them before running the plan",
            )
        if s.kind == "suggestion" or s.endpoint is None:
            suggestions.append({"intent": s.intent, **s.options})
            continue
        if s.endpoint not in ALLOWED_ENDPOINTS or s.endpoint not in catalog:
            raise HTTPException(status_code=400, detail=f"{s.endpoint} is not an allowed AI action")
        if s.endpoint == "/api/security/redact" and "regions" in s.options and len(ids) > 1:
            raise HTTPException(status_code=400, detail="Confirmed redaction regions apply to a single document")
        steps.append(StepIn(endpoint=s.endpoint, options=s.options, label=s.label, input_mode="each"))
    if not steps:
        return {"outputs": [], "data": {"steps": []}, "warnings": [], "suggestions": suggestions}
    definition = ActionIn(name="AI action", steps=steps, output=OutputSpec(naming=""))
    result = execute(definition, ids, principal=principal, headers=_forward_headers(request), app=request.app)
    out = result.model_dump()
    out["suggestions"] = suggestions
    return out


# ---- redaction suggestions ------------------------------------------------------------------------


class RedactSuggestIn(BaseModel):
    file_id: str
    instruction: str = Field(min_length=1, max_length=2000)
    password: str | None = None


@api.post("/redact-suggest")
def redact_suggest(body: RedactSuggestIn, principal: Principal = Depends(get_principal)):
    owner, tier = _caller(principal)
    provider = _ai(get_provider)
    check_quota(owner, tier)
    ld = load_file(body.file_id, body.password, transcripts=False)
    prepared = prepare([ld], body.instruction)
    prompt = f"<redact>\n{body.instruction}\n</redact>\nList every span to redact."
    data, usage = _ai(provider.json, REDACT_SYSTEM, prepared.docs, prompt, redact_schema(), effort="medium")
    record_usage(owner, usage)
    candidates, dropped, seen = [], 0, set()
    for sp in data.get("spans") or []:
        if not isinstance(sp, dict):
            continue
        page, text = sp.get("page"), str(sp.get("text") or "").strip()
        if not isinstance(page, int) or not (1 <= page <= len(ld.pages)) or not text or (page, text) in seen:
            dropped += 1
            continue
        seen.add((page, text))
        rects = find_rects(ld.path, page, text, limit=60)
        if not rects:
            dropped += 1
            continue
        candidates.append(
            {
                "id": len(candidates) + 1,
                "page": page,
                "text": text[:500],
                "rects": rects,
                "reason": str(sp.get("reason") or "")[:300],
            }
        )
    regions: dict[int, list] = {}
    for c in candidates:
        regions.setdefault(c["page"], []).extend(c["rects"])
    return {
        "file_id": body.file_id,
        "candidates": candidates,
        "dropped": dropped,
        "regions": [{"page": p, "rects": r} for p, r in sorted(regions.items())],
        "usage": usage.as_dict(),
    }


# ---- audio overview -----------------------------------------------------------------------------------


class AudioIn(BaseModel):
    file_id: str | None = None
    space_id: str | None = None
    style: Literal["podcast", "brief"] = "podcast"
    length: Literal["short", "medium", "long"] = "medium"
    language: Lang = Field(default=None, max_length=40)
    password: str | None = None


_AUDIO_LEN = {
    "short": "about 2 minutes (300 words)",
    "medium": "about 5 minutes (750 words)",
    "long": "about 10 minutes (1500 words)",
}


@api.post("/audio-overview")
def audio_overview(body: AudioIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    owner, tier = _caller(principal)
    provider = _ai(get_provider)
    check_quota(owner, tier)
    loaded = _sources_or_file(db, principal, body.file_id, body.space_id, body.password)
    prepared = prepare(loaded, "overview main points conclusions")
    lines = [f"Write a {body.style} audio overview lasting {_AUDIO_LEN[body.length]}, split into 3-6 chapters."]
    if body.style == "brief":
        lines.append("Single narrator: every line has speaker A.")
    if body.language:
        lines.append(f"Write it in {body.language}.")
    data, usage = _ai(provider.json, PODCAST_SYSTEM, prepared.docs, "\n".join(lines), podcast_schema(), effort="high")
    record_usage(owner, usage)
    chapters, flat = [], []
    for ch in data.get("chapters") or []:
        if not isinstance(ch, dict):
            continue
        start = len(flat)
        for ln in ch.get("lines") or []:
            if not isinstance(ln, dict) or not str(ln.get("text") or "").strip():
                continue
            speaker = "A" if body.style == "brief" or ln.get("speaker") != "B" else "B"
            flat.append({"speaker": speaker, "text": str(ln["text"]).strip(), "chapter": len(chapters)})
        if len(flat) > start:
            chapters.append(
                {
                    "title": str(ch.get("title") or f"Chapter {len(chapters) + 1}")[:200],
                    "start": start,
                    "end": len(flat),
                }
            )
    if not flat:
        raise HTTPException(status_code=502, detail={"code": "ai_bad_output", "message": "No script was returned."})
    words = sum(len(x["text"].split()) for x in flat)
    return {
        "title": str(data.get("title") or "Audio overview")[:200],
        "summary": str(data.get("summary") or ""),
        "style": body.style,
        "language": body.language,
        "chapters": chapters,
        "lines": flat,
        "estimated_seconds": int(words / 2.5),
        "server_tts": tts_enabled(),
        "usage": usage.as_dict(),
    }


class ScriptLine(BaseModel):
    speaker: Literal["A", "B"] = "A"
    text: str = Field(min_length=1, max_length=4000)


class RenderIn(BaseModel):
    lines: list[ScriptLine] = Field(min_length=1, max_length=400)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    title: str = Field(default="audio-overview", max_length=120)


@api.post("/audio-overview/render", response_model=JobOut)
def audio_render(body: RenderIn):
    if not tts_enabled():
        raise HTTPException(
            status_code=503,
            detail={"code": "tts_not_configured", "message": "Server-side audio is not configured (FOLIO_TTS_URL)."},
        )
    lines = [ln.model_dump() for ln in body.lines]

    def work(progress) -> ToolResult:
        try:
            data = render_mp3(lines, body.speed, progress)
        except AiError as e:
            raise HTTPException(status_code=e.status, detail=e.message) from e
        name = re.sub(r"[^\w\-]+", "-", body.title).strip("-")[:80] or "audio-overview"
        sf = store.save_bytes(data, f"{name}.mp3", "audio/mpeg")
        return ToolResult(outputs=[file_out(sf)], data={"bytes": len(data)})

    return jobs.submit(work)


# ---- slides -----------------------------------------------------------------------------------------


class Brand(BaseModel):
    primary_color: str = Field(default="#2563EB", pattern=r"^#[0-9a-fA-F]{6}$")
    font: str = Field(default="Calibri", max_length=60, pattern=r"^[\w \-]+$")
    logo_file_id: str | None = None


class SlidesIn(BaseModel):
    file_id: str | None = None
    space_id: str | None = None
    slide_count: int = Field(default=10, ge=3, le=30)
    audience: str = Field(default="general audience", max_length=200)
    style: Literal["business", "pitch", "lecture", "minimal"] = "business"
    brand: Brand = Field(default_factory=Brand)
    include_speaker_notes: bool = True
    language: Lang = Field(default=None, max_length=40)
    password: str | None = None


def _logo_path(file_id: str | None) -> Path | None:
    if not file_id:
        return None
    sf = store.get(file_id)
    try:
        from PIL import Image  # noqa: PLC0415

        with Image.open(sf.fs_path) as im:
            im.verify()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="The logo must be a PNG or JPEG image") from e
    return sf.fs_path


@api.post("/slides")
def slides(body: SlidesIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from ..ai.slides import Brand as SlideBrand  # noqa: PLC0415
    from ..ai.slides import normalize_outline, render_deck  # noqa: PLC0415

    owner, tier = _caller(principal)
    provider = _ai(get_provider)
    check_quota(owner, tier)
    logo = _logo_path(body.brand.logo_file_id)
    loaded = _sources_or_file(db, principal, body.file_id, body.space_id, body.password)
    prepared = prepare(loaded, "overview key points numbers results conclusions")
    lines = [
        f"Create an outline for a {body.style} presentation of exactly {body.slide_count} slides: one title "
        f"slide (title, subtitle, title_notes) plus {body.slide_count - 1} entries in 'slides'.",
        f"Audience: {body.audience}.",
        "Write speaker notes for every slide." if body.include_speaker_notes else "Leave notes empty.",
        "Cite the source pages of each slide in 'pages'.",
    ]
    if body.language:
        lines.append(f"Write the slides in {body.language}.")
    data, usage = _ai(provider.json, SLIDES_SYSTEM, prepared.docs, "\n".join(lines), slides_schema(), effort="high")
    record_usage(owner, usage)
    outline, warnings = normalize_outline(data, body.slide_count)
    brand = SlideBrand(primary=body.brand.primary_color, font=body.brand.font, logo=logo)
    base = loaded[0].title if len(loaded) == 1 else "space"
    n, outputs = render_deck(outline, body.style, brand, body.include_speaker_notes, Path(base).stem, store)
    return {
        "outline": outline,
        "slide_count": n,
        "outputs": outputs,
        "warnings": warnings,
        "usage": usage.as_dict(),
    }


def _outline_in(outline: dict[str, Any]) -> dict[str, Any]:
    from ..ai.slides import normalize_outline  # noqa: PLC0415

    if len(json.dumps(outline, default=str)) > 400_000:
        raise HTTPException(status_code=413, detail="The outline is too large")
    clean, _ = normalize_outline(outline, None)
    return clean


class SlideRefineIn(BaseModel):
    outline: dict[str, Any]
    index: int = Field(ge=0, le=59, description="0-based index into outline.slides")
    instruction: str = Field(min_length=1, max_length=2000)
    language: Lang = Field(default=None, max_length=40)


@api.post("/slides/refine")
def refine_slide(body: SlideRefineIn, principal: Principal = Depends(get_principal)):
    """Rewrite one slide of an outline following an instruction; returns that slide only."""
    from ..ai.slides import normalize_slide  # noqa: PLC0415

    outline = _outline_in(body.outline)
    if body.index >= len(outline["slides"]):
        raise HTTPException(status_code=400, detail="There is no slide at that index")
    owner, tier = _caller(principal)
    provider = _ai(get_provider)
    check_quota(owner, tier)
    lines = [
        f"<outline>\n{json.dumps(outline, ensure_ascii=False)}\n</outline>",
        f"Slide to change: index {body.index} of 'slides' (0-based), titled "
        f"{json.dumps(outline['slides'][body.index]['title'], ensure_ascii=False)}.",
        f"<instruction>\n{body.instruction}\n</instruction>",
    ]
    if body.language:
        lines.append(f"Write the slide in {body.language}.")
    data, usage = _ai(provider.json, SLIDE_REFINE_SYSTEM, [], "\n\n".join(lines), slide_schema(), effort="medium")
    record_usage(owner, usage)
    if not isinstance(data, dict) or not (str(data.get("title") or "").strip() or data.get("bullets")):
        raise HTTPException(status_code=502, detail={"code": "ai_bad_output", "message": "No slide was returned."})
    return {"index": body.index, "slide": normalize_slide(data), "usage": usage.as_dict()}


class SlideRenderIn(BaseModel):
    outline: dict[str, Any]
    style: Literal["business", "pitch", "lecture", "minimal"] = "business"
    brand: Brand = Field(default_factory=Brand)
    include_speaker_notes: bool = True
    name: str = Field(default="presentation", max_length=120)


@router.post("/slides/render")
def render_slides(body: SlideRenderIn):
    """Build the .pptx and PDF of an (edited) outline. No model call, so it works without a provider."""
    from ..ai.slides import Brand as SlideBrand  # noqa: PLC0415
    from ..ai.slides import render_deck  # noqa: PLC0415

    outline = _outline_in(body.outline)
    logo = _logo_path(body.brand.logo_file_id)
    brand = SlideBrand(primary=body.brand.primary_color, font=body.brand.font, logo=logo)
    n, outputs = render_deck(outline, body.style, brand, body.include_speaker_notes, Path(body.name).stem, store)
    return {"outline": outline, "slide_count": n, "outputs": outputs, "warnings": []}


# ---- spaces (separate module) ---------------------------------------------------------------------

from ..ai.spaces_api import spaces as _spaces_router  # noqa: E402

api.include_router(_spaces_router)
router.include_router(api)

__all__ = ["router"]
