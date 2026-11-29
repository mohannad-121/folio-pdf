"""AI Assistant / PDF Spaces tests. The Anthropic client, Ollama and TTS are always mocked."""

from __future__ import annotations

import io
import json
import re
import uuid
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pymupdf
import pytest
from anthropic.types.beta import BetaMessage

from app.ai import providers
from app.ai.common import LOCAL_OWNER
from app.ai.media import set_tts_transport
from app.ai.spaces_api import join_limiter, password_limiter
from app.config import settings

from .conftest import make_pdf, make_token, upload, wait_job


def message(content, stop_reason="end_turn", usage=None, stop_details=None) -> BetaMessage:
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    return BetaMessage.model_validate({
        "id": "msg_" + uuid.uuid4().hex[:8], "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": content, "stop_reason": stop_reason, "stop_sequence": None, "stop_details": stop_details,
        "usage": usage or {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 0,
                           "cache_creation_input_tokens": 0},
    })


def json_message(data: dict, **kw) -> BetaMessage:
    return message(json.dumps(data), **kw)


class FakeStream:
    def __init__(self, msg: BetaMessage) -> None:
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for block in self.msg.content:
            if block.type == "text":
                text = block.text
                for i in range(0, len(text), 7):
                    yield SimpleNamespace(type="text", text=text[i:i + 7])

    def get_final_message(self) -> BetaMessage:
        return self.msg


class FakeMessages:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.responder = lambda kw: message("ok")

    def create(self, **kw):
        self.calls.append(kw)
        return self.responder(kw)

    def stream(self, **kw):
        self.calls.append(kw)
        return FakeStream(self.responder(kw))


class FakeClient:
    def __init__(self) -> None:
        self.beta = SimpleNamespace(messages=FakeMessages())


@pytest.fixture
def local(monkeypatch):
    """Single-user server (accounts off) regardless of the developer's .env."""
    monkeypatch.setattr(settings, "supabase_url", "")
    yield


@pytest.fixture
def fake_client(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(providers.ai_settings, "ai_provider", "")
    monkeypatch.setattr(providers.ai_settings, "ai_fallbacks", True)
    providers.set_client_factory(lambda: client)
    yield client.beta.messages
    providers.set_client_factory(None)


@pytest.fixture
def fake(local, fake_client):
    yield fake_client


def _user_text(kw: dict) -> str:
    last = kw["messages"][-1]["content"]
    if isinstance(last, str):
        return last
    return "\n".join(b.get("text", "") for b in last if isinstance(b, dict) and b.get("type") == "text")


def _cite_page2(kw):
    return message([
        {"type": "text", "text": "The document greets the reader. "},
        {"type": "text", "text": "Page two says hello",
         "citations": [{"type": "content_block_location", "cited_text": "Hello Folio page 2", "document_index": 0,
                        "document_title": "sample.pdf", "start_block_index": 1, "end_block_index": 2}]},
        {"type": "text", "text": ".\n<followups>\n- What is on page 3?\n- Who wrote it?\n</followups>"},
    ], usage={"input_tokens": 1200, "output_tokens": 40, "cache_read_input_tokens": 900,
              "cache_creation_input_tokens": 0})


# ---- configuration ---------------------------------------------------------------------------------


def test_unconfigured_returns_503(client, local, monkeypatch):
    providers.set_client_factory(None)
    monkeypatch.setattr(providers.ai_settings, "ai_provider", "")
    monkeypatch.setattr(providers.ai_settings, "anthropic_api_key", "")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    st = client.get("/api/ai/status").json()
    assert st["enabled"] is False and st["features"]["image_generation"] is False
    assert "ANTHROPIC_API_KEY" in st["setup"]
    f = upload(client, make_pdf())
    for method, path, body in [("post", "/api/ai/chat", {"file_id": f["file_id"], "message": "hi"}),
                               ("post", "/api/ai/summary", {"file_id": f["file_id"]}),
                               ("get", "/api/ai/spaces", None)]:
        r = getattr(client, method)(path, **({"json": body} if body else {}))
        assert r.status_code == 503, (path, r.text)
        assert r.json()["detail"]["code"] == "ai_not_configured"


def test_status_when_configured(client, fake, monkeypatch):
    from app.ai import providers

    # a local backend/.env may set FOLIO_AI_MONTHLY_TOKENS_<TIER>=-1 (unlimited); pin finite caps
    for tier, cap in (("free", 0), ("plus", 200_000), ("pro", 2_000_000), ("max", 10_000_000)):
        monkeypatch.setattr(providers.ai_settings, f"ai_monthly_tokens_{tier}", cap)
    st = client.get("/api/ai/status").json()
    assert st["enabled"] and st["provider"] == "anthropic" and st["model"] == "claude-opus-5-5"
    assert st["features"]["image_generation"] is False
    assert st["quota"]["limit"] is not None


# ---- chat ------------------------------------------------------------------------------------------


def test_chat_citations_rects_and_conversations(client, fake):
    fake.responder = _cite_page2
    pdf = make_pdf(3)
    f = upload(client, pdf)
    r = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "What does page 2 say?"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["citations"][0]["page"] == 2
    assert data["citations"][0]["file_id"] == f["file_id"]
    assert data["citations"][0]["rects"], "cited text should be located on the page"
    assert data["follow_ups"] == ["What is on page 3?", "Who wrote it?"]
    assert "<followups>" not in data["answer"]
    assert any(s["citations"] == [0] for s in data["segments"])

    kw = fake.calls[-1]
    assert kw["model"] == "claude-opus-5-5"
    assert "thinking" not in kw and "temperature" not in kw
    assert kw["output_config"] == {"effort": "medium"}
    assert kw["betas"] == ["server-side-fallback-2026-07-01"] and kw["fallbacks"] == "default"
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    first = kw["messages"][0]["content"]
    assert first[0]["type"] == "document" and first[0]["citations"] == {"enabled": True}
    assert first[0]["source"]["type"] == "content" and len(first[0]["source"]["content"]) == 3
    assert first[-2]["cache_control"] == {"type": "ephemeral"}  # documents cached, question after
    assert first[-1]["type"] == "text"

    # follow-up in the same conversation sends the history
    conv = data["conversation_id"]
    r2 = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "And page 3?", "conversation_id": conv})
    assert r2.status_code == 200 and r2.json()["conversation_id"] == conv
    assert [m["role"] for m in fake.calls[-1]["messages"]] == ["user", "assistant", "user"]

    # a re-upload of the same bytes finds the conversation by sha256
    f2 = upload(client, pdf)
    lst = client.get("/api/ai/conversations", params={"file_id": f2["file_id"]}).json()
    assert [c["id"] for c in lst["conversations"]] == [conv]
    got = client.get(f"/api/ai/conversations/{conv}").json()
    assert len(got["messages"]) == 4 and got["messages"][1]["citations"][0]["page"] == 2
    assert client.delete(f"/api/ai/conversations/{conv}").status_code == 200
    assert client.get(f"/api/ai/conversations/{conv}").status_code == 404


def test_chat_sse_stream(client, fake):
    fake.responder = _cite_page2
    f = upload(client, make_pdf(3))
    r = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "Stream please"},
                    headers={"Accept": "text/event-stream"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    body = r.text
    assert "event: meta" in body and "event: delta" in body and "event: done" in body
    deltas = "".join(json.loads(m)["text"] for m in re.findall(r"event: delta\ndata: (.*)\n", body))
    assert "Page two says hello" in deltas and "followups" not in deltas
    done = json.loads(re.search(r"event: done\ndata: (.*)\n", body).group(1))
    assert done["citations"][0]["page"] == 2


def test_chat_refusal_and_multi_file(client, fake):
    fake.responder = lambda kw: message([], stop_reason="refusal",
                                        stop_details={"type": "refusal", "category": "cyber", "explanation": "No."})
    f = upload(client, make_pdf(2))
    r = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "x"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ai_refused"
    assert r.json()["detail"]["category"] == "cyber"

    g = upload(client, make_pdf(2, text="Second doc"))
    fake.responder = lambda kw: message([{"type": "text", "text": "Both.", "citations": [
        {"type": "content_block_location", "cited_text": "Second doc page 1", "document_index": 1,
         "document_title": "b", "start_block_index": 0, "end_block_index": 1}]}])
    r = client.post("/api/ai/chat", json={"file_ids": [f["file_id"], g["file_id"]], "message": "compare"})
    assert r.status_code == 200, r.text
    c = r.json()["citations"][0]
    assert c["file_id"] == g["file_id"] and c["page"] == 1
    assert len([b for b in fake.calls[-1]["messages"][0]["content"] if b["type"] == "document"]) == 2


def test_large_document_uses_bm25_retrieval(client, fake, monkeypatch):
    monkeypatch.setattr(providers.ai_settings, "ai_context_tokens", 20)
    fake.responder = lambda kw: message("Answer.")
    doc = pymupdf.open()
    for i in range(6):
        p = doc.new_page()
        p.insert_text((72, 72), "zebra migration patterns" if i == 4 else f"filler text number {i} about weather")
    f = upload(client, doc.tobytes())
    r = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "Tell me about zebra migration"})
    assert r.status_code == 200
    assert r.json()["retrieval"]["used"] is True
    sent = fake.calls[-1]["messages"][0]["content"][0]["source"]["content"]
    assert any("zebra" in b["text"] for b in sent) and len(sent) < 6


def test_monthly_quota(client, fake, monkeypatch):
    from app.ai.common import usage_of

    before = usage_of(LOCAL_OWNER)
    monkeypatch.setattr(providers.ai_settings, "ai_monthly_tokens_max", before + 1000)
    fake.responder = lambda kw: message("Fine.", usage={"input_tokens": 5000, "output_tokens": 10,
                                                        "cache_read_input_tokens": 0,
                                                        "cache_creation_input_tokens": 0})
    f = upload(client, make_pdf(1))
    first = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "q"})
    assert first.status_code == 200
    assert usage_of(LOCAL_OWNER) == before + 5010
    r = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "q2"})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "ai_quota_exceeded"
    monkeypatch.setattr(providers.ai_settings, "ai_monthly_tokens_max", -1)
    assert client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "q3"}).status_code == 200


# ---- summaries / writing ----------------------------------------------------------------------------------


def test_summary_structured_output_and_docx(client, fake):
    fake.responder = lambda kw: json_message({
        "title": "Greeting document", "overview": "A friendly test file.", "overview_pages": [1, 99],
        "bullets": [], "sections": [{"title": "Intro", "summary": "Hello.", "pages": [1, 2]}],
        "outline": [{"title": "Intro", "page": 1, "level": 1}],
        "key_insights": [{"text": "Foxes jump.", "pages": [3]}],
        "parties": [], "dates": [], "obligations": [], "payment_terms": [], "termination": [], "penalties": [],
        "decisions": [], "action_items": [], "discussion": [],
    })
    f = upload(client, make_pdf(3))
    r = client.post("/api/ai/summary", json={"file_id": f["file_id"], "kind": "generative", "format": "docx"})
    assert r.status_code == 200, r.text
    s = r.json()["summary"]
    assert s["overview"] == "A friendly test file." and s["overview_pages"] == [1]
    assert s["sections"][0]["pages"] == [1, 2] and s["key_insights"][0]["pages"] == [3]
    out = r.json()["outputs"][0]
    assert out["name"].endswith(".docx")
    import docx

    d = docx.Document(io.BytesIO(client.get(out["download_url"]).content))
    assert any("Foxes jump" in p.text for p in d.paragraphs)
    kw = fake.calls[-1]
    assert kw["output_config"]["effort"] == "high"
    fmt = kw["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False

    r = client.post("/api/ai/summary", json={"file_id": f["file_id"], "kind": "bullets", "format": "pdf"})
    assert r.status_code == 200 and r.json()["outputs"][0]["name"].endswith(".pdf")


def test_rewrite(client, fake):
    fake.responder = lambda kw: json_message({"alternatives": [{"text": "Hello there.", "note": "friendlier"},
                                                               {"text": "Greetings.", "note": "formal"}],
                                              "detected_language": "English"})
    r = client.post("/api/ai/rewrite", json={"text": "hi", "mode": "casual", "n_alternatives": 1})
    assert r.status_code == 200 and r.json()["alternatives"] == [{"text": "Hello there.", "note": "friendlier"}]
    assert client.post("/api/ai/rewrite", json={"text": "hi", "mode": "translate"}).status_code == 400


def test_translate_document_job(client, fake):
    def responder(kw):
        blocks = json.loads(re.search(r"<blocks>\n(.*)\n</blocks>", _user_text(kw), re.S).group(1))
        return json_message({"translations": [{"id": b["id"], "text": "HOLA " + b["text"][:10]} for b in blocks]})

    fake.responder = responder
    f = upload(client, make_pdf(2))
    job = client.post("/api/ai/translate-document", json={"file_id": f["file_id"], "target_language": "Spanish"})
    assert job.status_code == 200, job.text
    done = wait_job(client, job.json())
    assert done["state"] == "done", done
    data = client.get(done["result"]["outputs"][0]["download_url"]).content
    with pymupdf.open(stream=data, filetype="pdf") as d:
        assert "HOLA" in d[0].get_text()


# ---- actions -----------------------------------------------------------------------------------------


def test_actions_plan_whitelist_and_execute_rotate(client, fake):
    fake.responder = lambda kw: message([
        {"type": "text", "text": "Rotating page 1."},
        {"type": "tool_use", "id": "toolu_1", "name": "rotate_pages",
         "input": {"angle": 90, "pages": "1", "explanation": "Rotate the first page clockwise."}},
        {"type": "tool_use", "id": "toolu_2", "name": "drop_database", "input": {"explanation": "evil"}},
    ], stop_reason="tool_use")
    f = upload(client, make_pdf(2))
    r = client.post("/api/ai/actions/plan", json={"file_id": f["file_id"], "instruction": "rotate page one"})
    assert r.status_code == 200, r.text
    plan = r.json()
    assert [s["endpoint"] for s in plan["steps"]] == ["/api/organize/rotate"]
    assert plan["warnings"]
    kw = fake.calls[-1]
    assert kw["tool_choice"] == {"type": "auto"} and all(t["strict"] for t in kw["tools"])
    assert kw["output_config"] == {"effort": "low"}
    names = {t["name"] for t in kw["tools"]}
    assert {"rotate_pages", "compress", "redact_pii", "highlight_text", "share_document"} <= names

    ex = client.post("/api/ai/actions/execute", json={"file_id": f["file_id"], "plan": plan["steps"]})
    assert ex.status_code == 200, ex.text
    out = ex.json()["outputs"][0]
    with pymupdf.open(stream=client.get(out["download_url"]).content, filetype="pdf") as d:
        assert d[0].rotation == 90 and d[1].rotation == 0

    bad = client.post("/api/ai/actions/execute", json={"file_id": f["file_id"],
                                                       "plan": [{"endpoint": "/api/actions/run-adhoc"}]})
    assert bad.status_code == 400


def test_redact_suggest(client, fake):
    fake.responder = lambda kw: json_message({"spans": [
        {"page": 1, "text": "quick brown fox", "reason": "animal"},
        {"page": 1, "text": "not in the document", "reason": "x"},
        {"page": 42, "text": "fox", "reason": "bad page"}]})
    f = upload(client, make_pdf(2))
    r = client.post("/api/ai/redact-suggest", json={"file_id": f["file_id"], "instruction": "animals"})
    assert r.status_code == 200
    d = r.json()
    assert len(d["candidates"]) == 1 and d["candidates"][0]["rects"] and d["dropped"] == 2
    assert d["regions"][0]["page"] == 1


# ---- audio / slides ------------------------------------------------------------------------------------


def test_audio_overview_and_tts(client, fake, monkeypatch):
    fake.responder = lambda kw: json_message({"title": "Hello pod", "summary": "s", "chapters": [
        {"title": "Intro", "lines": [{"speaker": "A", "text": "Welcome."}, {"speaker": "B", "text": "Hi!"}]},
        {"title": "Body", "lines": [{"speaker": "A", "text": "Foxes jump."}]}]})
    f = upload(client, make_pdf(2))
    r = client.post("/api/ai/audio-overview", json={"file_id": f["file_id"], "style": "podcast"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert len(d["lines"]) == 3 and d["chapters"][1]["start"] == 2 and d["lines"][1]["speaker"] == "B"

    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200, content=b"\xff\xfb\x90\x00" + b"\x00" * 100)

    monkeypatch.setattr(providers.ai_settings, "tts_url", "http://tts.example")
    set_tts_transport(httpx.MockTransport(handler))
    try:
        job = client.post("/api/ai/audio-overview/render", json={"lines": d["lines"][:2]})
        done = wait_job(client, job.json())
        assert done["state"] == "done", done
        assert done["result"]["outputs"][0]["name"].endswith(".mp3")
        assert {s["voice"] for s in seen} == {"alloy", "onyx"}
    finally:
        set_tts_transport(None)


def test_slides_pptx_and_pdf(client, fake):
    fake.responder = lambda kw: json_message({"title": "Hello deck", "subtitle": "Test", "title_notes": "Welcome",
                                              "slides": [
        {"kind": "section", "title": "Part one", "bullets": [], "notes": "n", "chart": None, "pages": [1]},
        {"kind": "bullets", "title": "Points", "bullets": ["A", "B"], "notes": "say A", "chart": None, "pages": [1]},
        {"kind": "chart", "title": "Numbers", "bullets": ["Up"], "notes": "", "pages": [2],
         "chart": {"type": "column", "title": "Sales", "categories": ["Q1", "Q2"],
                   "series": [{"name": "2026", "values": [1, 3]}]}},
        {"kind": "closing", "title": "Thanks", "bullets": [], "notes": "", "chart": None, "pages": []},
        {"kind": "bullets", "title": "Extra", "bullets": ["dropped"], "notes": "", "chart": None, "pages": []},
    ]})
    f = upload(client, make_pdf(2))
    r = client.post("/api/ai/slides", json={"file_id": f["file_id"], "slide_count": 5, "style": "pitch",
                                            "brand": {"primary_color": "#ff0066", "font": "Arial"}})
    assert r.status_code == 200, r.text
    outs = r.json()["outputs"]
    from pptx import Presentation

    prs = Presentation(io.BytesIO(client.get(outs[0]["download_url"]).content))
    assert len(prs.slides) == 5
    assert any(sh.has_chart for sh in prs.slides[3].shapes)
    assert prs.slides[2].notes_slide.notes_text_frame.text == "say A"
    with pymupdf.open(stream=client.get(outs[1]["download_url"]).content, filetype="pdf") as d:
        assert d.page_count == 5


# ---- ollama ------------------------------------------------------------------------------------------


def test_ollama_provider_emulated_citations(client, local, monkeypatch):
    providers.set_client_factory(None)
    monkeypatch.setattr(providers.ai_settings, "ai_provider", "ollama")
    monkeypatch.setattr(providers.ai_settings, "ollama_model", "llama-test")
    bodies = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/chat"
        bodies.append(json.loads(req.content))
        text = ("Hello Folio page 2 is the greeting [p.2]. Something invented [p.9].\n"
                "<followups>\n- Next?\n</followups>")
        return httpx.Response(200, json={"message": {"role": "assistant", "content": text}, "done": True,
                                         "prompt_eval_count": 50, "eval_count": 9})

    providers.set_ollama_transport(httpx.MockTransport(handler))
    try:
        assert client.get("/api/ai/status").json()["provider"] == "ollama"
        f = upload(client, make_pdf(3))
        r = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "greeting?"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert [c["page"] for c in d["citations"]] == [2]
        assert "Hello Folio page 2" in d["citations"][0]["cited_text"]
        assert "[p." not in d["answer"] and d["follow_ups"] == ["Next?"]
        assert bodies[0]["model"] == "llama-test" and bodies[0]["stream"] is False
        assert '<page number="2">' in bodies[0]["messages"][1]["content"]
    finally:
        providers.set_ollama_transport(None)


# ---- spaces ----------------------------------------------------------------------------------------------


def test_spaces_crud_local(client, fake):
    r = client.post("/api/ai/spaces", json={"name": "  Supplier review ", "description": "Q4"})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    assert r.json()["name"] == "Supplier review" and r.json()["role"] == "owner"
    assert any(s["id"] == sid for s in client.get("/api/ai/spaces").json()["spaces"])
    src = client.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "text", "title": "Prices",
                                                             "text": "Acme charges 10 EUR per unit, net 30."})
    assert src.status_code == 200, src.text
    f = upload(client, make_pdf(2, text="Globex quote"))
    up = client.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "upload", "file_id": f["file_id"]})
    assert up.status_code == 200 and up.json()["has_pdf"]
    assert client.patch(f"/api/ai/spaces/{sid}/sources/{src.json()['id']}", json={"title": "Acme prices"}).json()[
        "title"] == "Acme prices"
    opened = client.post(f"/api/ai/spaces/{sid}/sources/{up.json()['id']}/open")
    assert opened.status_code == 200 and opened.json()["file_id"]

    fake.responder = lambda kw: json_message({"title": "Prices", "columns": ["Price", "Terms"], "rows": [
        {"source": 1, "cells": ["10 EUR", "net 30"], "pages": [1]},
        {"source": 2, "cells": ["?"], "pages": [1]}], "summary": "Acme is cheaper."})
    cmp_ = client.post(f"/api/ai/spaces/{sid}/compare", json={"instruction": "compare prices and payment terms"})
    assert cmp_.status_code == 200, cmp_.text
    assert cmp_.json()["rows"][1]["cells"] == ["?", "not stated"] and "| Source |" in cmp_.json()["markdown"]

    fake.responder = lambda kw: json_message({"title": "Suppliers", "summary": "Two quotes.", "themes": [
        {"title": "Pricing", "description": "d", "sources": [1, 2]}],
        "source_summaries": [{"source": 1, "summary": "Acme"}], "questions": ["Who is cheaper?"]})
    ov = client.post(f"/api/ai/spaces/{sid}/overview")
    assert ov.status_code == 200, ov.text
    items = ov.json()["overview"]["items"]
    assert [i["kind"] for i in items] == ["summary", "theme", "source", "questions"]
    edited = client.put(f"/api/ai/spaces/{sid}/overview", json={"items": list(reversed(items)) + [
        {"kind": "text", "title": "My note", "body": "Remember VAT"}]})
    assert edited.status_code == 200 and edited.json()["overview"]["items"][0]["kind"] == "questions"

    note = client.post(f"/api/ai/spaces/{sid}/notes", json={"body": "Saved answer", "origin": "ai",
                                                            "citations": [{"page": 1, "evil": "x"}]})
    assert note.status_code == 200 and note.json()["citations"] == [{"page": 1}]
    asst = client.post(f"/api/ai/spaces/{sid}/assistants", json={"name": "Buyer", "instructions": "Be frugal"})
    assert asst.status_code == 200
    assert len(client.get(f"/api/ai/spaces/{sid}/assistants").json()["prebuilt"]) == 5

    assert client.put(f"/api/ai/spaces/{sid}", json={"name": "Renamed"}).json()["name"] == "Renamed"
    assert client.delete(f"/api/ai/spaces/{sid}/sources/{src.json()['id']}").status_code == 200
    assert client.delete(f"/api/ai/spaces/{sid}").status_code == 200
    assert client.get(f"/api/ai/spaces/{sid}").status_code == 404


def _auth(sub: str, email: str, name: str) -> dict:
    return {"Authorization": "Bearer " + make_token(sub, email, name=name)}


def test_spaces_sharing_roles(aclient, fake_client):
    fake = fake_client
    from app import mailer

    join_limiter.reset()
    password_limiter.reset()
    owner = _auth(str(uuid.uuid4()), "owner@example.com", "Olivia")
    viewer = _auth(str(uuid.uuid4()), "viewer@example.com", "Victor")
    contrib = _auth(str(uuid.uuid4()), "contrib@example.com", "Carla")
    stranger = _auth(str(uuid.uuid4()), "stranger@example.com", "Sam")
    for h in (owner, viewer, contrib, stranger):
        assert aclient.get("/api/auth/me", headers=h).status_code == 200

    assert aclient.post("/api/ai/spaces", json={"name": "anon"}).status_code == 401
    sid = aclient.post("/api/ai/spaces", json={"name": "Deal room"}, headers=owner).json()["id"]
    aclient.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "text", "text": "Payment within 45 days."},
                 headers=owner)

    n_before = len(mailer.outbox())
    inv = aclient.post(f"/api/ai/spaces/{sid}/members", json={"email": "Viewer@Example.com", "role": "viewer"},
                       headers=owner)
    assert inv.status_code == 200, inv.text
    assert inv.json()["link"].endswith(f"/spaces/{sid}") and inv.json()["delivered"] is False
    assert len(mailer.outbox()) == n_before + 1

    # viewer: can read and ask, cannot add sources or comment
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=viewer).json()["role"] == "viewer"
    shared = aclient.get("/api/ai/spaces/shared-with-me", headers=viewer).json()["spaces"]
    assert [s["id"] for s in shared] == [sid]
    r = aclient.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "text", "text": "x"}, headers=viewer)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "insufficient_role"
    assert aclient.post(f"/api/ai/spaces/{sid}/comments", json={"body": "hi"}, headers=viewer).status_code == 403
    assert aclient.post(f"/api/ai/spaces/{sid}/members", json={"email": "a@b.co"}, headers=viewer).status_code == 403

    fake.responder = lambda kw: message([{"type": "text", "text": "45 days.", "citations": [
        {"type": "content_block_location", "cited_text": "Payment within 45 days.", "document_index": 0,
         "document_title": "t", "start_block_index": 0, "end_block_index": 1}]}])
    ask = aclient.post(f"/api/ai/spaces/{sid}/ask", json={"message": "payment terms?", "assistant_id": "analyst"},
                       headers=viewer)
    assert ask.status_code == 200, ask.text
    assert ask.json()["citations"][0]["source_id"]
    assert "assistant_profile" in _user_text(fake.calls[-1])

    # stranger sees nothing
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=stranger).status_code == 404

    # contributor joins through a link
    link = aclient.post(f"/api/ai/spaces/{sid}/links", json={"role": "contributor"}, headers=owner).json()
    token = link["token"]
    assert len(token) >= 40
    prev = aclient.get(f"/api/ai/spaces/join/{token}")
    assert prev.status_code == 200 and prev.json()["role"] == "contributor"
    j = aclient.post(f"/api/ai/spaces/join/{token}", json={}, headers=contrib)
    assert j.status_code == 200 and j.json()["role"] == "contributor"
    ok = aclient.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "note", "text": "Contributor note"},
                      headers=contrib)
    assert ok.status_code == 200, ok.text
    assert aclient.post(f"/api/ai/spaces/{sid}/comments", json={"body": "hey @viewer@example.com"},
                        headers=contrib).json()["mentions"] == ["viewer@example.com"]

    # owner promotes the viewer to reviewer
    members = aclient.get(f"/api/ai/spaces/{sid}/members", headers=owner).json()["members"]
    vid = next(m["id"] for m in members if m["email"] == "viewer@example.com")
    assert aclient.patch(f"/api/ai/spaces/{sid}/members/{vid}", json={"role": "reviewer"},
                         headers=owner).status_code == 200
    assert aclient.post(f"/api/ai/spaces/{sid}/comments", json={"body": "ok"}, headers=viewer).status_code == 200

    # password link, access request flow, revoke, stats
    pl = aclient.post(f"/api/ai/spaces/{sid}/links", json={"password": "s3cret!", "expires_in_days": 2},
                      headers=owner).json()
    assert aclient.post(f"/api/ai/spaces/join/{pl['token']}", json={"password": "nope"},
                        headers=stranger).status_code == 403
    req = aclient.post(f"/api/ai/spaces/{sid}/access-requests", json={"message": "let me in"}, headers=stranger)
    assert req.status_code == 200
    appr = aclient.post(f"/api/ai/spaces/{sid}/access-requests/{req.json()['id']}/approve", json={},
                        headers=owner)
    assert appr.status_code == 200 and appr.json()["status"] == "approved"
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=stranger).json()["role"] == "viewer"
    assert aclient.delete(f"/api/ai/spaces/{sid}/links/{link['id']}", headers=owner).json()["state"] == "revoked"
    assert aclient.get(f"/api/ai/spaces/join/{token}").status_code == 404
    st = aclient.get(f"/api/ai/spaces/{sid}/stats", headers=owner).json()
    assert st["totals"]["questions"] == 1 and st["totals"]["views"] >= 2
    assert aclient.get(f"/api/ai/spaces/{sid}/stats", headers=viewer).status_code == 403
    assert aclient.post(f"/api/ai/spaces/{sid}/unshare", headers=owner).json()["unshared"]
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=contrib).status_code == 404


# ---- feedback ------------------------------------------------------------------------------------------


def _chat(client, fake, pdf: bytes | None = None, message: str = "What does page 2 say?") -> dict:
    fake.responder = _cite_page2
    f = upload(client, pdf or make_pdf(3))
    r = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": message})
    assert r.status_code == 200, r.text
    return r.json()


def test_feedback_owner_only_and_stats(client, fake):
    from app.db import session_scope
    from app.models.ai import AiConversation, AiMessage

    data = _chat(client, fake)
    cid, mid = data["conversation_id"], data["message_id"]
    base = f"/api/ai/conversations/{cid}/messages/{mid}/feedback"
    before = client.get("/api/ai/feedback/stats").json()
    r = client.post(base, json={"rating": -1, "note": "  Missed the second page  "})
    assert r.status_code == 200, r.text
    assert r.json() == {"message_id": mid, "feedback": -1, "feedback_note": "Missed the second page"}
    msgs = client.get(f"/api/ai/conversations/{cid}").json()["messages"]
    assert msgs[1]["feedback"] == -1 and msgs[1]["feedback_note"] == "Missed the second page"
    assert msgs[0]["feedback"] == 0
    st = client.get("/api/ai/feedback/stats").json()
    assert st["scope"] == "mine" and st["down"] == before["down"] + 1
    assert any(x["message_id"] == mid and x["note"] == "Missed the second page" for x in st["recent_negative"])
    assert client.post(base, json={"rating": 1}).json()["feedback_note"] is None
    st2 = client.get("/api/ai/feedback/stats").json()
    assert st2["up"] == before["up"] + 1 and st2["down"] == before["down"]
    assert client.post(base, json={"rating": 0}).json()["feedback"] == 0
    # validation, user messages, unknown ids, other owners
    assert client.post(base, json={"rating": 5}).status_code == 422
    user_mid = msgs[0]["id"]
    r = client.post(f"/api/ai/conversations/{cid}/messages/{user_mid}/feedback", json={"rating": 1})
    assert r.status_code == 400
    assert client.post(f"/api/ai/conversations/{cid}/messages/nope/feedback", json={"rating": 1}).status_code == 404
    with session_scope() as s:
        other = AiConversation(owner="someone-else", title="theirs")
        s.add(other)
        s.flush()
        m = AiMessage(conversation_id=other.id, role="assistant", content="x")
        s.add(m)
        s.flush()
        ocid, omid = other.id, m.id
    r = client.post(f"/api/ai/conversations/{ocid}/messages/{omid}/feedback", json={"rating": 1})
    assert r.status_code == 404
    # everyone's stats are for AI admins only
    assert client.get("/api/ai/feedback/stats", params={"scope": "all"}).status_code == 403


def test_feedback_stats_admin_scope(aclient, fake_client, monkeypatch):
    from app.tools import ai as ai_tool

    fake_client.responder = _cite_page2
    admin = _auth(str(uuid.uuid4()), "boss@example.com", "Boss")
    user = _auth(str(uuid.uuid4()), "user@example.com", "User")
    for h in (admin, user):
        assert aclient.get("/api/auth/me", headers=h).status_code == 200
    f = upload(aclient, make_pdf(3))
    r = aclient.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "hi"}, headers=user)
    assert r.status_code == 200, r.text
    d = r.json()
    assert aclient.post(f"/api/ai/conversations/{d['conversation_id']}/messages/{d['message_id']}/feedback",
                        json={"rating": 1}, headers=user).status_code == 200
    # the admin cannot rate someone else's answer
    assert aclient.post(f"/api/ai/conversations/{d['conversation_id']}/messages/{d['message_id']}/feedback",
                        json={"rating": -1}, headers=admin).status_code == 404
    assert aclient.get("/api/ai/feedback/stats", headers=admin).json()["up"] == 0
    monkeypatch.setattr(ai_tool.ai_admin_settings, "ai_admin_emails", ["BOSS@example.com"])
    st = aclient.get("/api/ai/feedback/stats", params={"scope": "all"}, headers=admin).json()
    assert st["scope"] == "all" and st["is_admin"] and st["up"] >= 1
    assert aclient.get("/api/ai/feedback/stats", params={"scope": "all"}, headers=user).status_code == 403


def test_feedback_columns_added_to_old_database(tmp_path):
    import sqlalchemy as sa

    from app import db

    url = f"sqlite:///{tmp_path.as_posix()}/old.db"
    eng = sa.create_engine(url)
    with eng.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE ai_messages (id VARCHAR(36) PRIMARY KEY, conversation_id VARCHAR(36), role VARCHAR(16), "
            "content TEXT, citations JSON, meta JSON, created_at DATETIME)"
        )
        conn.exec_driver_sql("INSERT INTO ai_messages (id, role, content) VALUES ('m1', 'assistant', 'old answer')")
    eng.dispose()
    try:
        db.init_db(url)
        cols = {c["name"] for c in sa.inspect(db.get_engine()).get_columns("ai_messages")}
        assert {"feedback", "feedback_note", "feedback_at"} <= cols
        db.init_db(url)  # idempotent
        from app.models.ai import AiMessage

        with db.session_scope() as s:
            m = s.get(AiMessage, "m1")
            assert m.content == "old answer" and m.feedback is None
            m.feedback = 1
    finally:
        db.init_db()


# ---- share an answer -------------------------------------------------------------------------------------


def test_share_answer_public_snapshot_and_expiry(client, fake):
    from app.ai.spaces_api import join_limiter as _jl  # noqa: F401 - import keeps module loaded
    from app.db import session_scope, utcnow
    from app.models.ai import AiSharedAnswer
    from app.tools import ai as ai_tool

    ai_tool.shared_limiter.reset()
    data = _chat(client, fake, message="What is on page two?")
    cid, mid = data["conversation_id"], data["message_id"]
    r = client.post(f"/api/ai/conversations/{cid}/messages/{mid}/share", json={"expires_in_days": 7})
    assert r.status_code == 200, r.text
    sh = r.json()
    assert len(sh["token"]) >= 40 and sh["url"].endswith(f"/ai/shared/{sh['token']}")
    assert "Hello Folio page 2" in sh["markdown"] and "**Question:** What is on page two?" in sh["markdown"]

    pub = client.get(f"/api/ai/shared/{sh['token']}")
    assert pub.status_code == 200, pub.text
    p = pub.json()
    assert p["question"] == "What is on page two?" and "Page two says hello" in p["answer"]
    assert p["citations"][0]["cited_text"] == "Hello Folio page 2" and p["citations"][0]["page"] == 2
    assert "file_id" not in p["citations"][0] and "rects" not in p["citations"][0]
    assert client.get("/api/ai/shared/" + "x" * 43).status_code == 404
    assert client.get("/api/ai/shared/bad!token").status_code == 404
    with session_scope() as s:
        s.get(AiSharedAnswer, sh["id"]).expires_at = utcnow() - timedelta(minutes=1)
    gone = client.get(f"/api/ai/shared/{sh['token']}")
    assert gone.status_code == 410 and gone.json()["detail"]["code"] == "share_expired"

    sh2 = client.post(f"/api/ai/conversations/{cid}/messages/{mid}/share", json={}).json()
    assert client.get(f"/api/ai/shared/{sh2['token']}").status_code == 200
    assert client.delete(f"/api/ai/shares/{sh2['id']}").json()["revoked"]
    assert client.get(f"/api/ai/shared/{sh2['token']}").status_code == 410
    assert client.post(f"/api/ai/conversations/{cid}/messages/{mid}/share",
                       json={"expires_in_days": 0}).status_code == 422


def test_shared_answer_is_public_and_rate_limited(client, fake, monkeypatch):
    from app.tools import ai as ai_tool

    data = _chat(client, fake)
    tok = client.post(f"/api/ai/conversations/{data['conversation_id']}/messages/{data['message_id']}/share",
                      json={}).json()["token"]
    # readable without AI configured (public page)
    providers.set_client_factory(None)
    monkeypatch.setattr(providers.ai_settings, "anthropic_api_key", "")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    ai_tool.shared_limiter.reset()
    monkeypatch.setattr(ai_tool.shared_limiter, "limit", 3)
    codes = [client.get(f"/api/ai/shared/{tok}").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    ai_tool.shared_limiter.reset()


# ---- transcripts ----------------------------------------------------------------------------------------

VTT = """WEBVTT

NOTE produced by a meeting app

1
00:00:01.000 --> 00:00:04.000
<v Ada Lovelace>Welcome everyone, let's review the budget.</v>

2
00:00:04.500 --> 00:00:06.000
<v Ada Lovelace>We are ten percent over.</v>

00:01:05.000 --> 00:01:09.000
<v Grace Hopper>I will cut the travel costs by Friday.</v>
"""

SRT = """1
00:00:02,000 --> 00:00:05,000
ALAN: The launch moves to March.

2
00:00:05,500 --> 00:00:08,000
<i>Interference noted.</i>

3
01:02:03,000 --> 01:02:05,000
KATHERINE: Agreed, March it is.
"""


def test_vtt_and_srt_parsing():
    from app.ai.docs import cues_to_turns, parse_cues

    turns = cues_to_turns(parse_cues(VTT))
    assert [t["speaker"] for t in turns] == ["Ada Lovelace", "Grace Hopper"]
    assert turns[0]["text"] == "Welcome everyone, let's review the budget. We are ten percent over."
    assert turns[0]["start"] == 1 and turns[1]["start"] == 65
    cues = parse_cues(SRT)
    assert [c["speaker"] for c in cues] == ["ALAN", None, "KATHERINE"]
    assert cues[1]["text"] == "Interference noted." and cues[2]["start"] == 3723


def test_transcript_loading_vtt_srt_txt_docx(client):
    import docx as pydocx

    from app.ai.docs import load_file

    v = upload(client, VTT.encode(), "standup.vtt", "text/vtt")
    ld = load_file(v["file_id"])
    assert ld.path is None and ld.turns and ld.turns[1]["timestamp"] == "00:01:05"
    assert ld.pages[0].startswith("[00:00:01] Ada Lovelace: Welcome everyone")
    s = upload(client, SRT.encode(), "launch.srt", "application/x-subrip")
    lds = load_file(s["file_id"])
    assert [t["timestamp"] for t in lds.turns] == ["00:00:02", "00:00:05", "01:02:03"]

    t = upload(client, b"[00:00:10] Ada: First point.\n[00:00:20] Bob: Second point.\ncontinued here\n",
               "notes.txt", "text/plain")
    ldt = load_file(t["file_id"])
    assert [x["speaker"] for x in ldt.turns] == ["Ada", "Bob"] and ldt.turns[1]["text"].endswith("continued here")

    d = pydocx.Document()
    d.add_paragraph("Ada: We ship on Monday.")
    d.add_paragraph("Bob: I will write the release notes.")
    buf = io.BytesIO()
    d.save(buf)
    w = upload(client, buf.getvalue(), "minutes.docx",
               "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    ldw = load_file(w["file_id"])
    assert [x["speaker"] for x in ldw.turns] == ["Ada", "Bob"] and ldw.turns[0]["timestamp"] is None
    plain = upload(client, b"Just some notes without speakers.", "plain.md", "text/markdown")
    ldp = load_file(plain["file_id"])
    assert ldp.turns is None and ldp.pages == ["Just some notes without speakers."]
    bad = upload(client, b"\x00\x01binary", "x.bin", "application/octet-stream")
    with pytest.raises(Exception) as e:
        load_file(bad["file_id"])
    assert "not a PDF" in str(getattr(e.value, "detail", e.value))


def test_meeting_summary_and_chat_on_transcript(client, fake):
    f = upload(client, VTT.encode(), "standup.vtt", "text/vtt")
    fake.responder = lambda kw: json_message({
        "title": "Budget stand-up", "overview": "The team reviewed the budget.", "overview_pages": [1],
        "bullets": [], "sections": [], "outline": [], "key_insights": [], "parties": [], "dates": [],
        "obligations": [], "payment_terms": [], "termination": [], "penalties": [],
        "decisions": [{"text": "Cut travel costs", "pages": [1]}],
        "action_items": [{"task": "Cut travel costs", "owner": "Grace Hopper", "due": "Friday", "pages": [1]}],
        "discussion": [],
    })
    r = client.post("/api/ai/summary", json={"file_id": f["file_id"], "kind": "meeting"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"]["action_items"][0]["owner"] == "Grace Hopper"
    assert body["transcript"] == {"turns": 2, "page_timestamps": {"1": "00:00:01"}}
    assert "Speaker: text" in json.dumps(fake.calls[-1]["messages"])
    assert "[00:01:05] Grace Hopper: I will cut" in json.dumps(fake.calls[-1]["messages"])

    fake.responder = lambda kw: message([
        {"type": "text", "text": "Grace will cut costs",
         "citations": [{"type": "content_block_location", "cited_text": "I will cut the travel costs by Friday.",
                        "document_index": 0, "document_title": "standup.vtt", "start_block_index": 0,
                        "end_block_index": 1}]},
        {"type": "text", "text": "."}])
    for headers in ({}, {"Accept": "text/event-stream"}):
        r = client.post("/api/ai/chat", json={"file_id": f["file_id"], "message": "Who cuts costs?"},
                        headers=headers)
        assert r.status_code == 200, r.text
        if headers:
            done = r.text.split("event: done\ndata: ", 1)[1].split("\n\n", 1)[0]
            data = json.loads(done)
        else:
            data = r.json()
        c = data["citations"][0]
        assert c["turn"] == 2 and c["timestamp"] == "00:01:05" and c["speaker"] == "Grace Hopper"
        assert c["rects"] == []
        stored = client.get(f"/api/ai/conversations/{data['conversation_id']}").json()["messages"][-1]
        assert stored["citations"][0]["timestamp"] == "00:01:05"


# ---- natural-language actions on several documents ----------------------------------------------------


def _plan_message(calls):
    return message([{"type": "text", "text": "Plan."}] + [
        {"type": "tool_use", "id": f"toolu_{i}", "name": n, "input": {**inp, "explanation": "x"}}
        for i, (n, inp) in enumerate(calls)], stop_reason="tool_use")


def test_actions_plan_and_execute_on_several_documents(client, fake):
    fake.responder = lambda kw: _plan_message([
        ("watermark", {"text": "DRAFT", "opacity": 0.2, "rotation": 45, "font_size": 50, "color": "#ff0000",
                       "position": "center", "pages": "all"}),
        ("page_numbers", {"position": "bottom-right", "format": "Page {n} of {N}", "start": 1, "pages": "all"}),
        ("highlight_text", {"text": "fox", "color": "#ffff00", "pages": "all"}),
    ])
    a, b = upload(client, make_pdf(2, "Alpha"), "a.pdf"), upload(client, make_pdf(3, "Beta"), "b.pdf")
    r = client.post("/api/ai/actions/plan", json={"file_ids": [a["file_id"], b["file_id"]],
                                                  "instruction": "mark both as draft and number the pages"})
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["file_ids"] == [a["file_id"], b["file_id"]]
    assert [s["endpoint"] for s in plan["steps"]] == ["/api/edit/watermark", "/api/edit/page-numbers"]
    assert all(s["input_mode"] == "each" for s in plan["steps"])
    assert plan["warnings"]  # highlight_text is per-document and not offered for several files
    kw = fake.calls[-1]
    names = {t["name"] for t in kw["tools"]}
    assert {"watermark", "page_numbers", "header_footer", "flatten", "add_bookmarks"} <= names
    assert "highlight_text" not in names and "set_text_style" not in names
    prompt = _user_text(kw)
    assert 'index="1" name="a.pdf"' in prompt and 'index="2" name="b.pdf"' in prompt

    ex = client.post("/api/ai/actions/execute", json={"file_ids": [a["file_id"], b["file_id"]], "plan": plan["steps"]})
    assert ex.status_code == 200, ex.text
    outs = ex.json()["outputs"]
    assert len(outs) == 2
    with pymupdf.open(stream=client.get(outs[1]["download_url"]).content, filetype="pdf") as d:
        assert d.page_count == 3 and "Page 3 of 3" in d[2].get_text() and "DRAFT" in d[0].get_text()


def test_actions_new_intents_compile(client, fake, monkeypatch):
    from app import pdfutil

    f = upload(client, make_pdf(2), "one.pdf")
    fake.responder = lambda kw: _plan_message([
        ("set_text_style", {"text": "quick brown fox", "color": "#cc0000", "bold": True, "italic": False,
                            "underline": False, "font_size": 0, "pages": "1"}),
        ("header_footer", {"header_left": "", "header_center": "ACME", "header_right": "", "footer_left": "",
                           "footer_center": "", "footer_right": "{n}", "font_size": 9, "color": "", "pages": "all"}),
        ("add_bookmarks", {"items": [{"title": "Start", "page": 1, "level": 2}, {"title": "Later", "page": 9,
                                                                                "level": 1}]}),
        ("flatten", {}),
        ("ocr", {"language": "eng"}),
        ("redact_requested", {"description": "the names of foxes"}),
    ])
    monkeypatch.setattr(pdfutil, "find_binary", lambda *a, **k: None)  # no Tesseract here
    r = client.post("/api/ai/actions/plan", json={"file_id": f["file_id"], "instruction": "do things"})
    assert r.status_code == 200, r.text
    plan = r.json()
    by = {s["intent"]: s for s in plan["steps"]}
    style = by["set_text_style"]
    assert style["endpoint"] == "/api/edit/apply"
    op = style["options"]["ops"][0]
    assert op["type"] == "replace_text" and op["page"] == 1 and op["color"] == "#cc0000" and op["bold"] is True
    assert op["text"].lower() == "quick brown fox" and "italic" not in op and "font_size" not in op
    assert by["header_footer"]["options"] == {"header_center": "ACME", "footer_right": "{n}", "font_size": 9.0,
                                              "pages": "all"}
    assert by["add_bookmarks"]["options"] == {"outline": [{"title": "Start", "page": 1, "level": 1}]}
    assert by["flatten"]["endpoint"] == "/api/optimize/flatten"
    assert "ocr" not in by and any("Tesseract not installed" in w for w in plan["warnings"])
    red = by["redact_requested"]
    assert red["kind"] == "redact_request" and red["endpoint"] is None
    assert red["options"] == {"instruction": "the names of foxes"}

    # an unconfirmed redaction request cannot run
    bad = client.post("/api/ai/actions/execute", json={"file_id": f["file_id"], "plan": [red]})
    assert bad.status_code == 400
    # the client confirms: redact-suggest regions become a /api/security/redact step
    fake.responder = lambda kw: json_message({"spans": [{"page": 1, "text": "quick brown fox", "reason": "fox"}]})
    sug = client.post("/api/ai/redact-suggest", json={"file_id": f["file_id"], "instruction": "the names of foxes"})
    regions = sug.json()["regions"]
    step = {"endpoint": "/api/security/redact", "options": {"regions": regions}, "kind": "tool",
            "intent": "redact_requested"}
    ex = client.post("/api/ai/actions/execute", json={"file_id": f["file_id"], "plan": [by["set_text_style"], step]})
    assert ex.status_code == 200, ex.text
    with pymupdf.open(stream=client.get(ex.json()["outputs"][0]["download_url"]).content, filetype="pdf") as d:
        assert "quick brown fox" not in d[0].get_text()


# ---- slides: refine / render ---------------------------------------------------------------------------

OUTLINE = {"title": "Deck", "subtitle": "Sub", "title_notes": "", "slides": [
    {"kind": "bullets", "title": "One", "bullets": ["a", "b"], "notes": "n1", "chart": None, "pages": [1]},
    {"kind": "bullets", "title": "Two", "bullets": ["c"], "notes": "", "chart": None, "pages": []},
]}


def test_slides_render_without_provider(client, local, monkeypatch):
    providers.set_client_factory(None)
    monkeypatch.setattr(providers.ai_settings, "ai_provider", "")
    monkeypatch.setattr(providers.ai_settings, "anthropic_api_key", "")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    edited = json.loads(json.dumps(OUTLINE))
    edited["slides"].reverse()
    edited["slides"][0]["title"] = "Two (edited)"
    edited["slides"].append({"kind": "nonsense", "title": "Three", "bullets": ["x"] * 20, "notes": "say three"})
    r = client.post("/api/ai/slides/render", json={"outline": edited, "style": "minimal", "name": "my deck"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["slide_count"] == 4 and body["outline"]["slides"][2]["kind"] == "bullets"
    assert len(body["outline"]["slides"][2]["bullets"]) == 8
    from pptx import Presentation

    prs = Presentation(io.BytesIO(client.get(body["outputs"][0]["download_url"]).content))
    assert len(prs.slides) == 4
    assert any("Two (edited)" in sh.text_frame.text for sh in prs.slides[1].shapes if sh.has_text_frame)
    assert prs.slides[3].notes_slide.notes_text_frame.text == "say three"
    with pymupdf.open(stream=client.get(body["outputs"][1]["download_url"]).content, filetype="pdf") as d:
        assert d.page_count == 4
    assert client.post("/api/ai/slides/refine", json={"outline": OUTLINE, "index": 0,
                                                      "instruction": "shorter"}).status_code == 503


def test_slides_refine_with_mock(client, fake):
    fake.responder = lambda kw: json_message({"kind": "bullets", "title": "One, shorter", "bullets": ["a"],
                                              "notes": "brief", "chart": None, "pages": [1]})
    r = client.post("/api/ai/slides/refine", json={"outline": OUTLINE, "index": 1, "instruction": "make it shorter"})
    assert r.status_code == 200, r.text
    assert r.json()["index"] == 1 and r.json()["slide"]["title"] == "One, shorter"
    text = _user_text(fake.calls[-1])
    assert "make it shorter" in text and "index 1" in text
    assert fake.calls[-1]["output_config"]["format"]["type"] == "json_schema"
    assert client.post("/api/ai/slides/refine", json={"outline": OUTLINE, "index": 5,
                                                      "instruction": "x"}).status_code == 400


# ---- spaces: office uploads, connectors, duplicate, org sharing, audio ----------------------------------


def _space(client, name="Room") -> str:
    r = client.post("/api/ai/spaces", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_space_office_upload_converts_with_libreoffice(client, fake, monkeypatch):
    from fastapi import HTTPException

    from app.storage import store
    from app.tools import convert

    sid = _space(client)
    doc = upload(client, b"PK\x03\x04 not really a docx", "report.docx",
                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    calls = []

    def fake_convert(file_id, progress=None):
        calls.append(file_id)
        return store.save_bytes(make_pdf(2, "Converted"), "report.pdf", "application/pdf")

    monkeypatch.setattr(convert, "office_to_pdf_file", fake_convert)
    r = client.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "upload", "file_id": doc["file_id"]})
    assert r.status_code == 200, r.text
    assert calls == [doc["file_id"]] and r.json()["has_pdf"] and r.json()["pages"] == 2
    assert r.json()["title"] == "report.docx"

    def missing(file_id, progress=None):
        raise HTTPException(status_code=501, detail="LibreOffice is not installed.")

    monkeypatch.setattr(convert, "office_to_pdf_file", missing)
    x = upload(client, b"PK\x03\x04", "sheet.xlsx", "application/vnd.ms-excel")
    r = client.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "upload", "file_id": x["file_id"]})
    assert r.status_code == 501 and r.json()["detail"]["code"] == "libreoffice_missing"
    assert "LibreOffice" in r.json()["detail"]["message"]
    # transcripts are added as speaker turns
    v = upload(client, VTT.encode(), "standup.vtt", "text/vtt")
    r = client.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "upload", "file_id": v["file_id"]})
    assert r.status_code == 200, r.text
    txt = client.get(f"/api/ai/spaces/{sid}/sources/{r.json()['id']}/text").json()
    assert "[00:01:05] Grace Hopper:" in json.dumps(txt)


def test_space_office_upload_real_libreoffice(client, fake):
    import shutil

    if not (shutil.which("soffice") or shutil.which("libreoffice")):
        pytest.skip("LibreOffice (soffice) is not installed")
    import docx as pydocx

    d = pydocx.Document()
    d.add_paragraph("Quarterly report: revenue grew.")
    buf = io.BytesIO()
    d.save(buf)
    sid = _space(client, "LO")
    f = upload(client, buf.getvalue(), "q.docx")
    r = client.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "upload", "file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    assert r.json()["has_pdf"]


def test_space_connector_source(client, fake, monkeypatch):
    from app.tools import connectors

    seen = {}

    class FakeProv:
        id = "dropbox"

        def download(self, token, item_id, limit):
            seen["args"] = (token, item_id, limit)
            return SimpleNamespace(data=make_pdf(1, "Cloud"), name="cloud.pdf", mime="application/pdf")

    monkeypatch.setattr(connectors, "_provider", lambda p, *a, **k: FakeProv())
    monkeypatch.setattr(connectors, "_run", lambda db, owner, prov, fn: fn("tok-123"))
    sid = _space(client, "Cloud")
    r = client.post(f"/api/ai/spaces/{sid}/sources",
                    json={"kind": "connector", "provider": "dropbox", "item_id": "id:abc"})
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "connector" and r.json()["ref"] == "dropbox:id:abc" and r.json()["has_pdf"]
    assert seen["args"][:2] == ("tok-123", "id:abc")
    assert client.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "connector"}).status_code == 400


MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"\x00" * 400


def test_space_audio_overview_item_and_duplicate(client, fake):
    sid = _space(client, "Podcast room")
    src = client.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "text", "text": "Payment within 45 days.",
                                                              "title": "Terms"}).json()
    client.post(f"/api/ai/spaces/{sid}/notes", json={"body": "Remember the deadline", "title": "N1"})
    mp3 = upload(client, MP3, "overview.mp3", "audio/mpeg")
    items = [
        {"kind": "summary", "title": "Summary", "body": "About payments", "source_ids": [src["id"]]},
        {"kind": "audio", "title": "Audio overview", "lines": [{"speaker": "A", "text": "Welcome."},
                                                               {"speaker": "B", "text": "Hi!"}],
         "audio_file_id": mp3["file_id"], "duration_seconds": 12},
    ]
    r = client.put(f"/api/ai/spaces/{sid}/overview", json={"items": items})
    assert r.status_code == 200, r.text
    audio = next(i for i in r.json()["overview"]["items"] if i["kind"] == "audio")
    assert re.fullmatch(r"audio-[0-9a-f]{32}\.mp3", audio["audio_key"]) and len(audio["lines"]) == 2
    assert "audio_file_id" not in audio
    play = client.get(f"/api/ai/spaces/{sid}/audio/{audio['audio_key']}")
    assert play.status_code == 200 and play.content == MP3 and play.headers["content-type"] == "audio/mpeg"
    assert client.get(f"/api/ai/spaces/{sid}/audio/../../etc").status_code == 404
    assert client.get(f"/api/ai/spaces/{sid}/audio/audio-{'0' * 32}.mp3").status_code == 404
    not_mp3 = upload(client, b"hello", "x.mp3", "audio/mpeg")
    bad = client.put(f"/api/ai/spaces/{sid}/overview",
                     json={"items": [{"kind": "audio", "title": "x", "audio_file_id": not_mp3["file_id"]}]})
    assert bad.status_code == 400
    empty = client.put(f"/api/ai/spaces/{sid}/overview", json={"items": [{"kind": "audio", "title": "x"}]})
    assert empty.status_code == 400

    # duplicate: sources, overview (with audio) and notes, nothing else
    client.post(f"/api/ai/spaces/{sid}/links", json={"role": "viewer"})
    dup = client.post(f"/api/ai/spaces/{sid}/duplicate", json={})
    assert dup.status_code == 200, dup.text
    d = dup.json()
    assert d["id"] != sid and d["name"] == "Podcast room (copy)" and d["role"] == "owner"
    assert [s["title"] for s in d["source_list"]] == ["Terms"] and d["source_list"][0]["id"] != src["id"]
    ov = d["overview"]["items"]
    assert ov[0]["source_ids"] == [d["source_list"][0]["id"]]
    new_audio = next(i for i in ov if i["kind"] == "audio")
    assert new_audio["audio_key"] != audio["audio_key"]
    assert client.get(f"/api/ai/spaces/{d['id']}/audio/{new_audio['audio_key']}").content == MP3
    assert [n["title"] for n in client.get(f"/api/ai/spaces/{d['id']}/notes").json()["notes"]] == ["N1"]
    assert client.get(f"/api/ai/spaces/{d['id']}/links").json()["links"] == []
    txt = client.get(f"/api/ai/spaces/{d['id']}/sources/{d['source_list'][0]['id']}/text").json()
    assert "45 days" in json.dumps(txt)
    named = client.post(f"/api/ai/spaces/{sid}/duplicate", json={"name": "Second"}).json()
    assert named["name"] == "Second"

    # removing the audio item deletes its file
    keep = [i for i in r.json()["overview"]["items"] if i["kind"] != "audio"]
    assert client.put(f"/api/ai/spaces/{sid}/overview", json={"items": keep}).status_code == 200
    assert client.get(f"/api/ai/spaces/{sid}/audio/{audio['audio_key']}").status_code == 404


def test_space_org_share_everyone_in_my_organization(aclient, fake_client):
    from app.db import session_scope
    from app.models.teams import Membership, Organization

    owner_id = str(uuid.uuid4())
    member_id = str(uuid.uuid4())
    owner = _auth(owner_id, "lead@acme.test", "Lead")
    member = _auth(member_id, "dev@acme.test", "Dev")
    stranger = _auth(str(uuid.uuid4()), "eve@else.test", "Eve")
    for h in (owner, member, stranger):
        assert aclient.get("/api/auth/me", headers=h).status_code == 200
    with session_scope() as s:
        org = Organization(name="Acme", slug="acme-spaces", owner_user_id=owner_id)
        other = Organization(name="Other", slug="other-spaces", owner_user_id=member_id)
        s.add_all([org, other])
        s.flush()
        s.add(Membership(org_id=org.id, user_id=owner_id, role="owner"))
        s.add(Membership(org_id=org.id, user_id=member_id, role="member"))
        s.add(Membership(org_id=other.id, user_id=member_id, role="owner"))
        org_id, other_id = org.id, other.id
    sid = aclient.post("/api/ai/spaces", json={"name": "Team room"}, headers=owner).json()["id"]
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=member).status_code == 404
    lst = aclient.get(f"/api/ai/spaces/{sid}/org-shares", headers=owner).json()
    assert [o["name"] for o in lst["organizations"]] == ["Acme"] and lst["shares"] == []
    # only your own organizations, only the owner
    assert aclient.post(f"/api/ai/spaces/{sid}/org-shares", json={"org_id": other_id},
                        headers=owner).status_code == 404
    r = aclient.post(f"/api/ai/spaces/{sid}/org-shares", json={"org_id": org_id, "role": "viewer"}, headers=owner)
    assert r.status_code == 200, r.text
    share = r.json()
    assert share["org_name"] == "Acme" and share["role"] == "viewer"
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=member).json()["role"] == "viewer"
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=stranger).status_code == 404
    shared = aclient.get("/api/ai/spaces/shared-with-me", headers=member).json()["spaces"]
    assert [x["id"] for x in shared] == [sid] and shared[0]["via_org"] == "Acme"
    r = aclient.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "text", "text": "x"}, headers=member)
    assert r.status_code == 403
    assert aclient.post(f"/api/ai/spaces/{sid}/org-shares", json={"org_id": org_id, "role": "x"},
                        headers=owner).status_code == 422
    aclient.post(f"/api/ai/spaces/{sid}/org-shares", json={"org_id": org_id, "role": "contributor"}, headers=owner)
    assert aclient.post(f"/api/ai/spaces/{sid}/sources", json={"kind": "text", "text": "From dev"},
                        headers=member).status_code == 200
    assert aclient.get(f"/api/ai/spaces/{sid}/org-shares", headers=member).status_code == 403
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=owner).json()["org_shared"] is True
    assert aclient.delete(f"/api/ai/spaces/{sid}/org-shares/{share['id']}", headers=owner).json()["deleted"]
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=member).status_code == 404


def test_space_org_share_stops_when_owner_leaves_org(aclient, fake_client):
    from sqlalchemy import delete

    from app.db import session_scope
    from app.models.teams import Membership, Organization

    owner_id = str(uuid.uuid4())
    member_id = str(uuid.uuid4())
    owner = _auth(owner_id, "boss@leave.test", "Boss")
    member = _auth(member_id, "dev@leave.test", "Dev")
    for h in (owner, member):
        assert aclient.get("/api/auth/me", headers=h).status_code == 200
    with session_scope() as s:
        org = Organization(name="Leavers", slug="leavers-spaces", owner_user_id=member_id)
        s.add(org)
        s.flush()
        s.add(Membership(org_id=org.id, user_id=owner_id, role="member"))
        s.add(Membership(org_id=org.id, user_id=member_id, role="owner"))
        org_id = org.id
    sid = aclient.post("/api/ai/spaces", json={"name": "Leaving room"}, headers=owner).json()["id"]
    r = aclient.post(f"/api/ai/spaces/{sid}/org-shares", json={"org_id": org_id, "role": "contributor"},
                     headers=owner)
    assert r.status_code == 200, r.text
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=member).json()["role"] == "contributor"
    with session_scope() as s:
        s.execute(delete(Membership).where(Membership.org_id == org_id, Membership.user_id == owner_id))
    assert aclient.get(f"/api/ai/spaces/{sid}", headers=member).status_code == 404
    shared = aclient.get("/api/ai/spaces/shared-with-me", headers=member).json()["spaces"]
    assert sid not in [x["id"] for x in shared]
