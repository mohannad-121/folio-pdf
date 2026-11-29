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
