"""The chat core shared by ``POST /api/ai/chat`` and ``POST /api/ai/spaces/{id}/ask``.

Builds the request (frozen system prompt -> cached document blocks -> history -> question), calls
the provider (streaming deltas when asked), maps citations to page numbers + rectangles, persists
the conversation and records token usage.
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from ..db import iso, session_scope, utcnow
from ..models.ai import AiConversation, AiMessage
from .common import check_quota, http_error, record_usage, sse
from .docs import LoadedDoc, Prepared, find_rects, prepare
from .prompts import CHAT_SYSTEM
from .providers import AiError, ChatOutput, FollowupFilter, get_provider, split_followups

MAX_HISTORY_TURNS = 40


@dataclass
class ChatRequest:
    loaded: list[LoadedDoc]
    message: str
    conv_owner: str
    quota_owner: str
    quota_tier: str
    conversation_id: str | None = None
    selection: dict[str, Any] | None = None
    language: str | None = None
    assistant: dict[str, str] | None = None  # {name, instructions}
    space_id: str | None = None
    file_shas: list[str] = field(default_factory=list)
    file_sha: str | None = None


def _question(req: ChatRequest, prepared: Prepared) -> str:
    parts: list[str] = []
    if req.assistant:
        parts.append(
            f'<assistant_profile name="{req.assistant.get("name", "")[:80]}">\n'
            f"{req.assistant.get('instructions', '')[:4000]}\n</assistant_profile>"
        )
    if prepared.retrieval:
        parts.append(
            f"<note>Only the most relevant pages of a very large document set are included "
            f"({prepared.retrieval['pages_sent']} of {prepared.retrieval['total_pages']} pages).</note>"
        )
    sel = req.selection or {}
    if sel.get("text"):
        parts.append(
            f'<selection page="{int(sel.get("page") or 0)}">\n{str(sel["text"])[:4000]}\n</selection>\n'
            "The question is about the selected passage."
        )
    if req.language:
        parts.append(f"Answer in {req.language[:40]}.")
    parts.append(req.message)
    return "\n\n".join(parts)


def _history(db, conv: AiConversation | None) -> list[tuple[str, str]]:
    if conv is None:
        return []
    rows = db.scalars(
        select(AiMessage).where(AiMessage.conversation_id == conv.id).order_by(AiMessage.created_at, AiMessage.id)
    ).all()
    turns = [(m.role, m.content) for m in rows if m.role in ("user", "assistant") and m.content]
    turns = turns[-MAX_HISTORY_TURNS * 2 :]
    # must start with a user turn and alternate
    clean: list[tuple[str, str]] = []
    for role, text in turns:
        if not clean and role != "user":
            continue
        if clean and clean[-1][0] == role:
            clean[-1] = (role, clean[-1][1] + "\n\n" + text)
        else:
            clean.append((role, text))
    if clean and clean[-1][0] == "user":
        clean.pop()  # an unanswered question (failed earlier request)
    return clean


def load_conversation(db, req: ChatRequest) -> AiConversation | None:
    if not req.conversation_id:
        return None
    conv = db.get(AiConversation, str(req.conversation_id)[:36])
    if conv is None or conv.owner != req.conv_owner or (conv.space_id or None) != (req.space_id or None):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


def map_citations(out: ChatOutput, prepared: Prepared, loaded: list[LoadedDoc]) -> tuple[list[dict], list[dict]]:
    citations: list[dict[str, Any]] = []
    seen: dict[tuple, int] = {}
    segments: list[dict[str, Any]] = []
    for text, raws in out.segments:
        idxs: list[int] = []
        for rc in raws:
            if rc.doc_index >= len(prepared.docs):
                continue
            doc_in = prepared.docs[rc.doc_index]
            ld = loaded[doc_in.key.get("_di", rc.doc_index)]
            if rc.page < 1 or rc.page > len(ld.pages):
                continue
            key = (doc_in.key.get("_di"), rc.page, rc.cited_text[:200])
            if key not in seen:
                seen[key] = len(citations)
                citations.append(
                    {
                        "index": len(citations) + 1,
                        "page": rc.page,
                        "cited_text": rc.cited_text[:1500],
                        "rects": find_rects(ld.path, rc.page, rc.cited_text),
                        "file_id": ld.file_id,
                        "source_id": ld.key.get("source_id"),
                        "document": ld.title,
                        "doc_index": doc_in.key.get("_di", rc.doc_index),
                    }
                )
            if seen[key] not in idxs:
                idxs.append(seen[key])
        segments.append({"text": text, "citations": idxs})
    return segments, citations


def _strip_followups_from_segments(segments: list[dict[str, Any]]) -> list[str]:
    """Remove the ``<followups>`` block (always in the trailing text) and return the questions."""
    full = "".join(s["text"] for s in segments)
    _, qs = split_followups(full)
    low = full.lower()
    idx = low.find("<followups>")
    if idx < 0:
        return qs
    pos = 0
    for s in segments:
        end = pos + len(s["text"])
        if end > idx:
            keep = max(0, idx - pos)
            s["text"] = s["text"][:keep]
        pos = end
    while segments and not segments[-1]["text"] and not segments[-1]["citations"]:
        segments.pop()
    if segments:
        segments[-1]["text"] = segments[-1]["text"].rstrip()
    return qs


def run_chat(req: ChatRequest, on_text=None, on_meta=None) -> dict[str, Any]:
    provider = get_provider()
    check_quota(req.quota_owner, req.quota_tier)
    with session_scope() as db:
        conv = load_conversation(db, req)
        history = _history(db, conv)
        conv_id = conv.id if conv else None
    query = req.message + " " + str((req.selection or {}).get("text") or "")
    prepared = prepare(req.loaded, query)
    if on_meta is not None:
        on_meta({"conversation_id": conv_id, "retrieval": prepared.retrieval, "provider": provider.name})
    filt = FollowupFilter(on_text) if on_text is not None else None
    out = provider.chat(
        CHAT_SYSTEM,
        prepared.docs,
        history,
        _question(req, prepared),
        effort="medium",
        on_text=filt.feed if filt else None,
    )
    if filt:
        filt.flush()
    record_usage(req.quota_owner, out.usage)
    segments, citations = map_citations(out, prepared, req.loaded)
    follow_ups = _strip_followups_from_segments(segments)
    answer = "".join(s["text"] for s in segments).strip()
    truncated = out.stop_reason == "max_tokens"
    with session_scope() as db:
        conv = db.get(AiConversation, conv_id) if conv_id else None
        if conv is None:
            conv = AiConversation(
                owner=req.conv_owner,
                file_sha=req.file_sha,
                file_shas=req.file_shas,
                file_names=[d.title for d in req.loaded][:20],
                space_id=req.space_id,
                title=(req.message.strip().splitlines() or ["New conversation"])[0][:120],
            )
            db.add(conv)
            db.flush()
        conv.updated_at = utcnow()
        db.add(
            AiMessage(
                conversation_id=conv.id,
                role="user",
                content=req.message,
                meta={
                    "selection": req.selection,
                    "language": req.language,
                    "assistant": (req.assistant or {}).get("name"),
                },
            )
        )
        msg = AiMessage(
            conversation_id=conv.id,
            role="assistant",
            content=answer,
            citations=citations,
            meta={
                "segments": segments,
                "follow_ups": follow_ups,
                "truncated": truncated,
                "retrieval": prepared.retrieval,
                "model": out.model,
            },
        )
        db.add(msg)
        db.flush()
        conv_id, msg_id, created = conv.id, msg.id, iso(msg.created_at or utcnow())
    return {
        "conversation_id": conv_id,
        "message_id": msg_id,
        "answer": answer,
        "segments": segments,
        "citations": citations,
        "follow_ups": follow_ups,
        "retrieval": prepared.retrieval,
        "truncated": truncated,
        "stop_reason": out.stop_reason,
        "usage": out.usage.as_dict(),
        "created": created,
    }


def stream_chat(req: ChatRequest) -> Iterator[str]:
    """Run :func:`run_chat` in a worker thread and relay its deltas as Server-Sent Events."""
    q: queue.Queue[tuple[str, Any]] = queue.Queue()

    def work() -> None:
        try:
            result = run_chat(
                req, on_text=lambda t: q.put(("delta", {"text": t})), on_meta=lambda m: q.put(("meta", m))
            )
            q.put(("done", result))
        except AiError as e:
            q.put(("error", e.detail()))
        except HTTPException as e:
            d = e.detail if isinstance(e.detail, dict) else {"code": "error", "message": str(e.detail)}
            q.put(("error", {**d, "status": e.status_code}))
        except Exception as e:  # noqa: BLE001 - reported to the client as an event
            q.put(("error", {"code": "ai_error", "message": f"{type(e).__name__}: {e}"}))
        finally:
            q.put(("end", None))

    threading.Thread(target=work, daemon=True, name="folio-ai-chat").start()
    yield ": stream open\n\n"
    while True:
        try:
            kind, data = q.get(timeout=15)
        except queue.Empty:
            yield ": keep-alive\n\n"
            continue
        if kind == "end":
            break
        yield sse(kind, data)


def chat_or_http(req: ChatRequest) -> dict[str, Any]:
    try:
        return run_chat(req)
    except AiError as e:
        raise http_error(e) from e
