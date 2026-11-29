"""AI Assistant / PDF Spaces tests. The Anthropic client, Ollama and TTS are always mocked."""

from __future__ import annotations

import io
import json
import re
import uuid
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


def test_status_when_configured(client, fake):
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
