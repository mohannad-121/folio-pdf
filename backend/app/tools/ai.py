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
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai import providers as prov
from ..ai.actions import ALLOWED_ENDPOINTS, available_intents, compile_calls, document_digest, tool_defs
from ..ai.chat import ChatRequest, chat_or_http, stream_chat
from ..ai.common import check_quota, http_error, owner_of, quota_info, record_usage, wants_sse
from ..ai.docs import LoadedDoc, combined_sha, find_rects, load_file, prepare
from ..ai.media import render_mp3, tts_enabled
from ..ai.prompts import (
    JSON_SYSTEM,
    LENGTH_HINT,
    PLANNER_SYSTEM,
    PODCAST_SYSTEM,
    REDACT_SYSTEM,
    REWRITE_MODES,
    SLIDES_SYSTEM,
    SUMMARY_KIND,
    WRITING_SYSTEM,
    podcast_schema,
    redact_schema,
    rewrite_schema,
    slides_schema,
    summary_schema,
)
from ..ai.providers import AiError, Usage, get_provider, provider_name
from ..auth import Principal, get_principal
from ..db import get_db, iso
from ..jobs import jobs
from ..models.ai import AiConversation, AiMessage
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
    "ai-conversations": "free",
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
    "ai-conversations": "AI conversations",
    "pdf-spaces": "PDF Spaces",
    "ai-space-ask": "Asking questions in a Space",
    "ai-space-collab": "Collaborating in a Space",
}
_S = "/api/ai/spaces/{space_id}"
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/ai/chat"): "ai-assistant",
    ("DELETE", "/api/ai/conversations/{conversation_id}"): "ai-conversations",
    ("POST", "/api/ai/summary"): "ai-summary",
    ("POST", "/api/ai/rewrite"): "ai-rewrite",
    ("POST", "/api/ai/translate-document"): "ai-translate",
    ("POST", "/api/ai/actions/plan"): "ai-actions",
    ("POST", "/api/ai/actions/execute"): "ai-actions-run",
    ("POST", "/api/ai/redact-suggest"): "ai-redact-suggest",
    ("POST", "/api/ai/audio-overview"): "ai-audio-overview",
    ("POST", "/api/ai/audio-overview/render"): "ai-audio-render",
    ("POST", "/api/ai/slides"): "ai-slides",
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
NON_TASK_TOOLS: set[str] = {"ai-actions-run", "ai-conversations", "pdf-spaces", "ai-space-ask", "ai-space-collab"}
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
    if wants_sse(request.headers.get("accept")):
        return StreamingResponse(
            stream_chat(req),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    return chat_or_http(req)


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


class PlanIn(BaseModel):
    file_id: str
    instruction: str = Field(min_length=1, max_length=2000)


@api.post("/actions/plan")
def plan_actions(body: PlanIn, request: Request, principal: Principal = Depends(get_principal)):
    from .actions import build_catalog  # noqa: PLC0415

    owner, tier = _caller(principal)
    provider = _ai(get_provider)
    check_quota(owner, tier)
    store.get(body.file_id)
    catalog = build_catalog(request.app)
    intents = available_intents(catalog)
    tools = tool_defs(intents, catalog)
    prompt = (
        f"<document>\n{document_digest(body.file_id)}\n</document>\n\n"
        f"<request>\n{body.instruction}\n</request>\n\nPropose the tool calls now."
    )
    calls, text, usage = _ai(provider.plan, PLANNER_SYSTEM, tools, prompt, effort="low")
    record_usage(owner, usage)
    steps, warnings = compile_calls(calls, body.file_id, catalog)
    return {
        "file_id": body.file_id,
        "instruction": body.instruction,
        "steps": steps,
        "message": text or (None if steps else "I could not map that request to a Folio tool."),
        "warnings": warnings,
        "usage": usage.as_dict(),
    }


class PlanStep(BaseModel):
    endpoint: str | None = Field(default=None, max_length=200)
    options: dict[str, Any] = Field(default_factory=dict)
    kind: Literal["tool", "suggestion"] = "tool"
    label: str | None = Field(default=None, max_length=120)
    intent: str | None = Field(default=None, max_length=60)


class ExecuteIn(BaseModel):
    file_id: str
    plan: list[PlanStep] = Field(min_length=1, max_length=12)


@api.post("/actions/execute")
def execute_actions(body: ExecuteIn, request: Request, principal: Principal = Depends(get_principal)):
    from .actions import ActionIn, OutputSpec, StepIn, _forward_headers, build_catalog, execute  # noqa: PLC0415

    store.get(body.file_id)
    catalog = build_catalog(request.app)
    steps = []
    suggestions = []
    for s in body.plan:
        if s.kind == "suggestion" or s.endpoint is None:
            suggestions.append({"intent": s.intent, **s.options})
            continue
        if s.endpoint not in ALLOWED_ENDPOINTS or s.endpoint not in catalog:
            raise HTTPException(status_code=400, detail=f"{s.endpoint} is not an allowed AI action")
        steps.append(StepIn(endpoint=s.endpoint, options=s.options, label=s.label))
    if not steps:
        return {"outputs": [], "data": {"steps": []}, "warnings": [], "suggestions": suggestions}
    definition = ActionIn(name="AI action", steps=steps, output=OutputSpec(naming=""))
    result = execute(
        definition, [body.file_id], principal=principal, headers=_forward_headers(request), app=request.app
    )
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
    ld = load_file(body.file_id, body.password)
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
    from ..ai.slides import build_pdf, build_pptx, normalize_outline  # noqa: PLC0415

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
    stem = re.sub(r"[^\w\-]+", "-", Path(base).stem).strip("-")[:60] or "presentation"
    pid, ppath = store.output_path(f"{stem}-slides.pptx")
    n = build_pptx(outline, body.style, brand, body.include_speaker_notes, ppath)
    pptx_out = file_out(
        store.register_output(pid, ppath, "application/vnd.openxmlformats-officedocument.presentationml.presentation")
    )
    did, dpath = store.output_path(f"{stem}-slides.pdf")
    build_pdf(outline, body.style, brand, dpath)
    pdf_out = file_out(store.register_output(did, dpath, "application/pdf"))
    return {
        "outline": outline,
        "slide_count": n,
        "outputs": [pptx_out, pdf_out],
        "warnings": warnings,
        "usage": usage.as_dict(),
    }


# ---- spaces (separate module) ---------------------------------------------------------------------

from ..ai.spaces_api import spaces as _spaces_router  # noqa: E402

api.include_router(_spaces_router)
router.include_router(api)

__all__ = ["router"]
