"""Developer platform endpoints (app.tools.developer)."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest

from .conftest import make_token


@pytest.fixture(autouse=True)
def self_hosted(request, monkeypatch):
    """Accounts off (a self-hosted server) unless the test opts into ``aclient``."""
    if "aclient" in request.fixturenames:
        return
    from app.config import settings

    monkeypatch.setattr(settings, "supabase_url", "")


def _mock(monkeypatch, handler, resolve_to="93.184.216.34"):
    from app import jobs as jobs_mod

    monkeypatch.setattr(jobs_mod, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(jobs_mod, "_resolve_host", lambda host: [resolve_to])


def test_info_describes_webhook_contract(client):
    r = client.get("/api/developer/info")
    assert r.status_code == 200
    data = r.json()
    hooks = data["webhooks"]
    assert hooks["signature_header"] == "X-Folio-Signature"
    assert hooks["retries"] == 3 and hooks["timeout_seconds"] == 10
    assert "job.done" in hooks["events"]
    assert data["file_ttl_seconds"] > 0


def test_webhook_secret_lifecycle(client):
    client.delete("/api/developer/webhook-secret")
    assert client.get("/api/developer/webhook-secret").json()["configured"] is False

    r = client.put("/api/developer/webhook-secret", json={"generate": True})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["configured"] and out["secret"].startswith("whsec_") and len(out["secret"]) > 30
    assert out["preview"] and out["secret"] not in out["preview"]

    got = client.get("/api/developer/webhook-secret").json()
    assert got["configured"] and got["secret"] is None and got["preview"] == out["preview"]

    r = client.put("/api/developer/webhook-secret", json={"secret": "my-own-secret-value-123"})
    assert r.json()["secret"] == "my-own-secret-value-123"

    assert client.put("/api/developer/webhook-secret", json={"secret": "short"}).status_code == 422
    assert client.put("/api/developer/webhook-secret", json={}).status_code == 400

    assert client.delete("/api/developer/webhook-secret").status_code == 204
    assert client.get("/api/developer/webhook-secret").json()["configured"] is False


def test_webhook_test_delivery_is_signed(client, monkeypatch):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200)

    _mock(monkeypatch, handler)
    client.put("/api/developer/webhook-secret", json={"secret": "test-delivery-secret-xyz"})
    try:
        r = client.post("/api/developer/webhook-test", json={"url": "https://hooks.example.test/in"})
        assert r.status_code == 200, r.text
        rec = r.json()
        assert rec["ok"] and rec["status_code"] == 200 and rec["signed"]
        req = seen[0]
        assert req.headers["x-folio-event"] == "job.test"
        assert json.loads(req.content)["result"]["data"]["test"] is True
        expected = "sha256=" + hmac.new(b"test-delivery-secret-xyz", req.content, hashlib.sha256).hexdigest()
        assert req.headers["x-folio-signature"] == expected
    finally:
        client.delete("/api/developer/webhook-secret")


def test_webhook_test_blocks_private_targets(client, monkeypatch):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200)

    _mock(monkeypatch, handler, resolve_to="192.168.1.10")
    rec = client.post("/api/developer/webhook-test", json={"url": "https://lan.example.test/in"}).json()
    assert rec["ok"] is False and rec["error"].startswith("Blocked")
    assert calls == []
    assert client.post("/api/developer/webhook-test", json={"url": "file:///etc/passwd"}).status_code == 400


def test_webhook_test_reports_failures(client, monkeypatch):
    _mock(monkeypatch, lambda req: httpx.Response(500))
    rec = client.post("/api/developer/webhook-test", json={"url": "https://hooks.example.test/in"}).json()
    assert rec["ok"] is False and rec["status_code"] == 500 and rec["retryable"]


def test_openapi_lists_developer_and_delivery_routes(client):
    spec = client.get("/openapi.json").json()
    assert "/api/jobs/{job_id}/deliveries" in spec["paths"]
    assert "/api/developer/webhook-secret" in spec["paths"]


def test_secret_requires_sign_in_when_accounts_are_on(aclient):
    assert aclient.get("/api/developer/webhook-secret").status_code == 401
    assert aclient.put("/api/developer/webhook-secret", json={"generate": True}).status_code == 401
    headers = {"Authorization": "Bearer " + make_token("7d3f1c9e-1111-4222-8333-444455556666")}
    r = aclient.put("/api/developer/webhook-secret", json={"generate": True}, headers=headers)
    assert r.status_code == 200, r.text
    assert aclient.get("/api/developer/webhook-secret", headers=headers).json()["configured"] is True
    other = {"Authorization": "Bearer " + make_token("7d3f1c9e-9999-4222-8333-444455556666", "bob@example.com")}
    assert aclient.get("/api/developer/webhook-secret", headers=other).json()["configured"] is False


# ---- account-event webhooks (app.tools.webhooks) ------------------------------------------------

W = "/api/developer/webhooks"


@pytest.fixture
def hooks(client, monkeypatch):
    """Synchronous deliveries, a public fake resolver, and no leftover subscriptions."""
    from app import jobs as jobs_mod
    from app.tools import webhooks

    monkeypatch.setattr(webhooks, "_dispatch", lambda fn: fn())
    monkeypatch.setattr(webhooks, "_sleep", lambda s: None)
    monkeypatch.setattr(webhooks, "_schedule", lambda delay, fn: fn())
    monkeypatch.setattr(webhooks, "_queues", {})
    monkeypatch.setattr(webhooks, "_inflight", {})
    monkeypatch.setattr(webhooks, "_test_hits", {})
    monkeypatch.setattr(jobs_mod, "_resolve_host", lambda host: ["93.184.216.34"])
    for sub in client.get(W).json():
        client.delete(f"{W}/{sub['id']}")
    yield webhooks
    for sub in client.get(W).json():
        client.delete(f"{W}/{sub['id']}")


def _create(client, events, url="https://hooks.example.test/in", **kw):
    r = client.post(W, json={"url": url, "events": events, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_webhook_subscription_crud(client, hooks):
    assert client.get(W).json() == []
    names = {e["name"] for e in client.get(f"{W}/events").json()}
    assert {"share.viewed", "library.document.created", "esign.envelope.completed"} <= names

    sub = _create(client, ["library.document.created", "esign.*"], description="CRM sync")
    assert sub["secret"].startswith("whsec_") and len(sub["secret"]) > 40
    assert sub["secret"] not in sub["secret_preview"]
    assert sub["events"] == ["library.document.created", "esign.*"] and sub["active"]

    listed = client.get(W).json()
    assert [s["id"] for s in listed] == [sub["id"]] and listed[0]["secret"] is None
    assert client.get(f"{W}/{sub['id']}").json()["description"] == "CRM sync"

    r = client.patch(f"{W}/{sub['id']}", json={"events": ["share.*"], "active": False})
    assert r.status_code == 200 and r.json()["events"] == ["share.*"] and r.json()["active"] is False

    rotated = client.post(f"{W}/{sub['id']}/rotate-secret").json()
    assert rotated["secret"] and rotated["secret"] != sub["secret"]

    assert client.delete(f"{W}/{sub['id']}").status_code == 204
    assert client.get(f"{W}/{sub['id']}").status_code == 404
    assert client.delete(f"{W}/{sub['id']}").status_code == 404


def test_webhook_subscription_validation(client, hooks, monkeypatch):
    from app import jobs as jobs_mod

    assert client.post(W, json={"url": "https://h.example.test/", "events": ["nope.event"]}).status_code == 400
    assert client.post(W, json={"url": "https://h.example.test/", "events": ["bogus.*"]}).status_code == 400
    assert client.post(W, json={"url": "https://h.example.test/", "events": []}).status_code == 422
    assert client.post(W, json={"url": "ftp://h.example.test/", "events": ["*"]}).status_code == 400
    assert client.post(W, json={"url": "http://localhost:8000/x", "events": ["*"]}).status_code == 400
    assert client.post(W, json={"url": "http://127.0.0.1/x", "events": ["*"]}).status_code == 400
    monkeypatch.setattr(jobs_mod, "_resolve_host", lambda host: ["10.0.0.5"])
    assert client.post(W, json={"url": "https://intranet.example.test/", "events": ["*"]}).status_code == 400


def test_webhook_subscriptions_are_owner_scoped(aclient, monkeypatch):
    from app import jobs as jobs_mod

    monkeypatch.setattr(jobs_mod, "_resolve_host", lambda host: ["93.184.216.34"])
    assert aclient.get(W).status_code == 401
    alice = {"Authorization": "Bearer " + make_token("7d3f1c9e-aaaa-4222-8333-444455556666")}
    bob = {"Authorization": "Bearer " + make_token("7d3f1c9e-bbbb-4222-8333-444455556666", "bob@example.com")}
    r = aclient.post(W, json={"url": "https://hooks.example.test/a", "events": ["*"]}, headers=alice)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert aclient.get(W, headers=bob).json() == []
    assert aclient.get(f"{W}/{sid}", headers=bob).status_code == 404
    assert aclient.patch(f"{W}/{sid}", json={"active": False}, headers=bob).status_code == 404
    assert aclient.delete(f"{W}/{sid}", headers=bob).status_code == 404
    assert aclient.post(f"{W}/{sid}/test", headers=bob).status_code == 404
    assert aclient.get(f"{W}/{sid}", headers=alice).json()["active"] is True


def test_emit_filters_events_and_signs(client, hooks, monkeypatch):
    from app import jobs as jobs_mod

    sent: list[tuple[str, bytes, str | None, dict]] = []

    def fake_send(url, body, secret, headers):
        sent.append((url, body, secret, headers))
        return {"ok": True, "status_code": 200, "error": None, "retryable": False}

    monkeypatch.setattr(jobs_mod, "send_webhook", fake_send)
    lib = _create(client, ["library.*"], url="https://hooks.example.test/lib")
    esign = _create(client, ["esign.envelope.completed"], url="https://hooks.example.test/esign")
    _create(client, ["share.viewed"], url="https://hooks.example.test/off", active=False)

    hooks.emit("local", "library.document.created", {"document": {"id": "d1"}})
    hooks.emit("local", "esign.envelope.completed", {"envelope_id": "e1"})
    hooks.emit("local", "share.viewed", {"link_id": "l1"})  # only an inactive subscription
    hooks.emit("someone-else", "library.document.created", {"document": {"id": "d2"}})

    assert [u for u, *_ in sent] == ["https://hooks.example.test/lib", "https://hooks.example.test/esign"]
    _url, body, secret, headers = sent[0]
    assert secret == lib["secret"]
    payload = json.loads(body)
    assert payload["event"] == "library.document.created" and payload["data"]["document"]["id"] == "d1"
    assert payload["id"].startswith("evt_") and headers["X-Folio-Delivery"] == payload["id"]
    assert headers["X-Folio-Event"] == "library.document.created" and headers["X-Folio-Webhook-Id"] == lib["id"]
    assert sent[1][2] == esign["secret"]
    got = client.get(f"{W}/{lib['id']}").json()
    assert got["last_status"]["ok"] is True and got["last_status"]["event"] == "library.document.created"


def test_emit_signature_header_over_the_wire(client, hooks, monkeypatch):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    sub = _create(client, ["share.*"])
    hooks.emit("local", "share.downloaded", {"link_id": "abc"})
    assert len(seen) == 1
    req = seen[0]
    expected = "sha256=" + hmac.new(sub["secret"].encode(), req.content, hashlib.sha256).hexdigest()
    assert req.headers["x-folio-signature"] == expected
    assert req.headers["x-folio-event"] == "share.downloaded"


def test_emit_retries_then_records_failure(client, hooks, monkeypatch):
    from app import jobs as jobs_mod

    calls = []

    def flaky(url, body, secret, headers):
        calls.append(1)
        return {"ok": False, "status_code": 503, "error": "HTTP 503", "retryable": True}

    monkeypatch.setattr(jobs_mod, "send_webhook", flaky)
    sub = _create(client, ["*"])
    hooks.emit("local", "watch.run.completed", {"run": 1})
    assert len(calls) == jobs_mod.WEBHOOK_RETRIES + 1
    got = client.get(f"{W}/{sub['id']}").json()
    assert got["last_status"]["ok"] is False and got["failure_count"] == 1
    assert got["last_status"]["attempts"] == jobs_mod.WEBHOOK_RETRIES + 1


def test_emit_never_raises(hooks, monkeypatch):
    def boom(fn):
        raise RuntimeError("pool down")

    monkeypatch.setattr(hooks, "_dispatch", boom)
    hooks.emit("local", "share.viewed", {})  # swallowed
    hooks.emit("", "share.viewed", {})


def test_webhook_test_endpoint(client, hooks, monkeypatch):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200)

    _mock(monkeypatch, handler)
    sub = _create(client, ["share.viewed"])
    rec = client.post(f"{W}/{sub['id']}/test").json()
    assert rec["ok"] and rec["status_code"] == 200 and rec["attempts"] == 1
    assert seen[0].headers["x-folio-event"] == "webhook.test"
    monkeypatch.setattr(hooks.webhooks_settings, "tests_per_minute", 1)
    assert client.post(f"{W}/{sub['id']}/test").status_code == 429


def test_library_events_are_emitted_after_commit(client, hooks, monkeypatch):
    import io

    from app import jobs as jobs_mod

    from .conftest import make_pdf

    events = []

    def capture(url, body, secret, headers):
        events.append(json.loads(body))
        return {"ok": True, "status_code": 200}

    monkeypatch.setattr(jobs_mod, "send_webhook", capture)
    _create(client, ["library.*"])
    pdf = io.BytesIO(make_pdf(1))
    r = client.post("/api/library/documents/upload", files={"file": ("hooks.pdf", pdf, "application/pdf")})
    assert r.status_code == 200, r.text
    doc = r.json()
    assert client.delete(f"/api/library/documents/{doc['id']}").status_code == 200
    assert client.delete(f"/api/library/documents/{doc['id']}/permanent").status_code == 200
    kinds = [(e["event"], e["data"].get("permanent")) for e in events]
    assert kinds == [
        ("library.document.created", None),
        ("library.document.deleted", False),
        ("library.document.deleted", True),
    ]
    assert events[0]["data"]["document"]["id"] == doc["id"]


# ---- Swagger 2.0 export -------------------------------------------------------------------------


def test_openapi_v2_curated_document(client):
    import re

    r = client.get("/api/developer/openapi-v2")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["swagger"] == "2.0"
    key = d["securityDefinitions"]["apiKey"]
    assert (key["type"], key["in"], key["name"]) == ("apiKey", "header", "Authorization")
    assert d["security"] == [{"apiKey": []}]
    for path in (
        "/api/files",
        "/api/convert/any-to-pdf",
        "/api/organize/merge",
        "/api/ocr/pdf",
        "/api/optimize/compress",
        "/api/extract/structure",
        "/api/create/generate",
        "/api/actions/{action_id}/run",
        "/api/jobs/{job_id}",
    ):
        assert path in d["paths"], path
    upload = d["paths"]["/api/files"]["post"]
    assert upload["operationId"] == "UploadFile" and upload["consumes"] == ["multipart/form-data"]
    assert upload["parameters"][0]["type"] == "file"
    text = json.dumps(d)
    for banned in ("#/components/", "anyOf", "oneOf"):
        assert banned not in text, banned
    refs = set(re.findall(r"#/definitions/([A-Za-z0-9._-]+)", text))
    assert refs <= set(d["definitions"])
    assert client.get("/api/developer/openapi-v2?host=folio.example.com").json()["host"] == "folio.example.com"
    assert client.get("/api/developer/openapi-v2", params={"host": "bad host/"}).status_code == 400


def test_openapi_v2_ignores_host_header(client, monkeypatch):
    from app.config import settings

    monkeypatch.delenv("FOLIO_PUBLIC_API_URL", raising=False)
    monkeypatch.setattr(settings, "public_url", "https://pdf.example.org")
    d = client.get("/api/developer/openapi-v2", headers={"Host": "evil.example"}).json()
    assert d["host"] == "pdf.example.org" and d["schemes"] == ["https"]


def test_power_automate_snapshot_matches_curated_paths(client):
    from pathlib import Path

    snap = Path(__file__).resolve().parents[2] / "integrations" / "power-automate" / "apiDefinition.swagger.json"
    if not snap.exists():
        pytest.skip("integrations folder not present")
    saved = json.loads(snap.read_text(encoding="utf-8"))
    live = client.get("/api/developer/openapi-v2?host=folio.example.com").json()
    assert saved["swagger"] == "2.0"
    assert set(saved["paths"]) == set(live["paths"])


def test_emit_signs_timestamp_with_v2_header(client, hooks, monkeypatch):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    sub = _create(client, ["share.*"])
    hooks.emit("local", "share.viewed", {"link_id": "abc"})
    req = seen[0]
    ts = req.headers["x-folio-timestamp"]
    v2 = req.headers["x-folio-signature-v2"]
    mac = hmac.new(sub["secret"].encode(), ts.encode() + b"." + req.content, hashlib.sha256).hexdigest()
    assert v2 == f"t={ts},v1={mac}"
    # A rewritten timestamp no longer matches the signature.
    forged = hmac.new(sub["secret"].encode(), b"1." + req.content, hashlib.sha256).hexdigest()
    assert forged != mac


def test_webhook_description_strips_invisible_characters(client, hooks):
    sub = _create(client, ["share.viewed"], description="\u202egnp.exe\u200b  CRM\x07 sync")
    assert sub["description"] == "gnp.exe CRM sync"
    r = client.patch(f"{W}/{sub['id']}", json={"description": "a\u2066b\u2069\nc"})
    assert r.json()["description"] == "ab c"


def test_slow_endpoint_does_not_block_other_subscriptions(client, hooks, monkeypatch):
    from app import jobs as jobs_mod

    tasks: list = []
    monkeypatch.setattr(hooks, "_dispatch", tasks.append)
    monkeypatch.setattr(hooks.webhooks_settings, "per_endpoint_concurrency", 1)
    delivered: list[str] = []

    def send(url, body, secret, headers):
        delivered.append(url)
        return {"ok": True, "status_code": 200}

    monkeypatch.setattr(jobs_mod, "send_webhook", send)
    slow = _create(client, ["share.viewed"], url="https://hooks.example.test/slow")
    _create(client, ["share.viewed"], url="https://hooks.example.test/fast")
    for i in range(3):
        hooks.emit("local", "share.viewed", {"n": i})
    for _ in range(3):
        tasks.pop(0)()  # fan-out tasks: each queues one delivery per subscription
    # One attempt in flight per endpoint; the rest wait in that endpoint's own queue.
    assert len(tasks) == 2 and len(hooks._queues[slow["id"]]) == 2
    stuck = tasks.pop(0)  # the slow endpoint's first attempt "hangs": never run
    while tasks:
        tasks.pop(0)()
    assert delivered == ["https://hooks.example.test/fast"] * 3
    stuck()
    while tasks:
        tasks.pop(0)()
    assert delivered.count("https://hooks.example.test/slow") == 3
    assert hooks._inflight == {} and hooks._queues == {}


def test_retries_are_scheduled_without_sleeping_in_a_worker(client, hooks, monkeypatch):
    from app import jobs as jobs_mod

    delays: list[float] = []
    slept: list[float] = []
    monkeypatch.setattr(hooks, "_sleep", slept.append)
    monkeypatch.setattr(hooks, "_schedule", lambda delay, fn: (delays.append(delay), fn()))
    monkeypatch.setattr(
        jobs_mod, "send_webhook", lambda *a: {"ok": False, "status_code": 503, "error": "x", "retryable": True}
    )
    _create(client, ["*"])
    hooks.emit("local", "watch.run.completed", {})
    assert slept == [] and len(delays) == jobs_mod.WEBHOOK_RETRIES
