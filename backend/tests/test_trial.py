"""Anonymous free trial on the hosted website (app/trial.py): one PDF per device per window."""

from __future__ import annotations

import io
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from starlette.requests import Request

from app import plans, trial
from app.config import settings
from app.db import session_scope, utcnow
from app.main import app
from app.models.trial import TrialFile, TrialGrant

from .conftest import make_pdf, signup, wait_job

FP_A = "a" * 64
FP_B = "b" * 64
FP_C = "c" * 64
DEV_A = "deviceAAAAAAAAAAAAAAAAAAAAAAAA"
DEV_B = "deviceBBBBBBBBBBBBBBBBBBBBBBBB"
DEV_C = "deviceCCCCCCCCCCCCCCCCCCCCCCCC"
IP_1 = "8.8.8.8"
IP_2 = "1.1.1.1"
IP_3 = "9.9.9.9"


@pytest.fixture
def tclient(billing_on, monkeypatch):
    """Hosted website (accounts + billing) with the anonymous trial on, behind a trusted proxy."""
    monkeypatch.setattr(settings, "trial_enabled", True)
    monkeypatch.setattr(settings, "trust_proxy", True)
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    monkeypatch.setattr(settings, "client_ip_header", "")
    monkeypatch.setattr(settings, "trial_secret", "test-trial-secret")
    monkeypatch.setattr(settings, "trial_per_ip", 5)
    monkeypatch.setattr(settings, "trial_match_fingerprint", True)
    with TestClient(app) as c:
        yield c


def who(device: str | None = DEV_A, fp: str | None = FP_A, ip: str = IP_1) -> dict:
    h = {"X-Forwarded-For": f"10.0.0.7, {ip}"}  # a forged left-hand entry is ignored
    if device:
        h["X-AM-Device"] = device
    if fp:
        h["X-AM-FP"] = fp
    return h


def up(c: TestClient, h: dict, pages: int = 2) -> str:
    r = c.post("/api/files", files=[("files", ("doc.pdf", io.BytesIO(make_pdf(pages)), "application/pdf"))], headers=h)
    assert r.status_code == 200, r.text
    return r.json()[0]["file_id"]


def rotate(c: TestClient, fid: str, h: dict):
    return c.post("/api/organize/rotate", json={"file_id": fid, "angle": 90}, headers=h)


def out_id(r) -> str:
    assert r.status_code == 200, r.text
    return r.json()["outputs"][0]["file_id"]


def end_session(*, expire: bool = False) -> None:
    past = utcnow() - timedelta(minutes=1)
    values = {"session_ends_at": past, **({"expires_at": past} if expire else {})}
    with session_scope() as s:
        s.execute(update(TrialGrant).values(**values))


def grants() -> list[TrialGrant]:
    with session_scope() as s:
        rows = list(s.scalars(select(TrialGrant)))
        for g in rows:
            s.expunge(g)
        return rows


# ---- before the trial ---------------------------------------------------------------------------


def test_upload_and_view_do_not_use_the_trial(tclient):
    h = who()
    fid = up(tclient, h)
    assert tclient.get(f"/api/files/{fid}/pdf-info", headers=h).status_code == 200
    assert tclient.get(f"/api/files/{fid}/pages/1/render", headers=h).status_code == 200
    assert tclient.get(f"/api/files/{fid}/download", headers=h).status_code == 200
    st = tclient.get("/api/trial/status", headers=h).json()
    assert st["enabled"] is True and st["state"] == "available"
    assert grants() == []
    me = tclient.get("/api/auth/me", headers=h).json()
    assert me["trial"]["state"] == "available" and me["usage"]["daily_limit"] is None


def test_device_id_is_issued_and_echoed(tclient):
    r = tclient.get("/api/trial/status", headers={"X-AM-FP": FP_A})
    issued = r.headers["x-am-device"]
    assert trial._valid_device(issued)
    cookie = r.headers["set-cookie"]
    assert f"am_device={issued}" in cookie and "HttpOnly" in cookie and "Secure" in cookie
    # The header the frontend sends back wins and is echoed; the cookie is re-synced to it.
    r = tclient.get("/api/trial/status", headers={"X-AM-Device": DEV_A})
    assert r.headers["x-am-device"] == DEV_A and f"am_device={DEV_A}" in r.headers["set-cookie"]
    # A request that already carries the cookie is not sent another one.
    r = tclient.get("/api/trial/status", headers={"Cookie": f"am_device={DEV_B}"})
    assert r.headers["x-am-device"] == DEV_B and "set-cookie" not in r.headers


def test_cors_exposes_the_device_header(tclient):
    r = tclient.get("/api/trial/status", headers={"Origin": "http://localhost:5173", **who()})
    assert "x-am-device" in r.headers.get("access-control-expose-headers", "").lower()


def test_missing_fingerprint_cannot_start_a_trial(tclient):
    h = who(fp=None)
    fid = up(tclient, h)
    r = rotate(tclient, fid, h)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "trial_unavailable"
    assert grants() == []


# ---- during the session -------------------------------------------------------------------------


def test_trial_document_chain(tclient, monkeypatch):
    h = who()
    root = up(tclient, h)
    o1 = out_id(rotate(tclient, root, h))  # the first edit starts the trial
    (g,) = grants()
    assert g.root_file_id == root and g.session_ends_at > utcnow()
    st = tclient.get("/api/trial/status", headers=h).json()
    assert st["state"] == "active" and st["root_file_id"] == root and o1 in st["file_ids"]
    assert tclient.get("/api/auth/me", headers=h).json()["trial"]["state"] == "active"

    # A Max-only tool on the chain output works (the trial document is treated as Max).
    monkeypatch.setitem(plans.TOOL_TIERS, "grayscale", "max")
    o2 = out_id(tclient.post("/api/optimize/grayscale", json={"file_id": o1}, headers=h))
    # A paid compression level, run as a background job: its output joins the chain too.
    r = tclient.post("/api/optimize/compress", json={"file_id": o2, "level": "extreme"}, headers=h)
    assert r.status_code == 200, r.text
    job = wait_job(tclient, r.json())
    assert job["state"] == "done", job["error"]
    o3 = job["result"]["outputs"][0]["file_id"]
    # Downloads of chain outputs are allowed during the session (no device headers needed).
    assert tclient.get(f"/api/files/{o3}/download").status_code == 200
    # Merging a freshly uploaded file into the trial document is allowed.
    extra = up(tclient, h)
    merged = out_id(tclient.post("/api/organize/merge", json={"file_ids": [o3, extra]}, headers=h))
    chain = {f.file_id: f.kind for f in _files()}
    assert chain[root] == "root" and chain[extra] == "extra"
    assert all(chain[x] == "output" for x in (o1, o2, o3, merged))
    # Still one grant: nothing started a second trial.
    assert len(grants()) == 1

    # A different, unrelated document is refused...
    other = up(tclient, h)
    r = rotate(tclient, other, h)
    assert r.status_code == 403
    d = r.json()["detail"]
    assert d["code"] == "trial_other_document" and d["signup"] is True
    # ...also as the main input of a merge, and as an extra batch input.
    r = tclient.post("/api/organize/merge", json={"file_ids": [other, o1]}, headers=h)
    assert r.json()["detail"]["code"] == "trial_other_document"
    r = tclient.post("/api/organize/rotate", json={"file_ids": [o1, other]}, headers=h)
    assert r.json()["detail"]["code"] == "trial_other_document"
    # A file merged into the trial document does not become a second document of its own.
    assert rotate(tclient, extra, h).json()["detail"]["code"] == "trial_other_document"
    # Read-only tools on another document still answer (they produce nothing).
    assert tclient.post("/api/review/word-count", json={"file_id": other}, headers=h).status_code == 200


def _files() -> list[TrialFile]:
    with session_scope() as s:
        rows = list(s.scalars(select(TrialFile)))
        for f in rows:
            s.expunge(f)
        return rows


def test_failed_request_does_not_use_the_trial(tclient):
    h = who()
    fid = up(tclient, h)
    r = tclient.post("/api/organize/extract", json={"file_id": fid, "pages": "99"}, headers=h)
    assert r.status_code >= 400
    assert grants() == []
    # ...so a different document can still be the trial document.
    other = up(tclient, h)
    out_id(rotate(tclient, other, h))
    assert grants()[0].root_file_id == other


# ---- after the session --------------------------------------------------------------------------


def test_after_the_session_everything_is_refused(tclient):
    h = who()
    root = up(tclient, h)
    o1 = out_id(rotate(tclient, root, h))
    end_session()
    r = rotate(tclient, o1, h)
    assert r.status_code == 403
    d = r.json()["detail"]
    assert d["code"] == "trial_used" and d["retry_after"] and "come back on" in d["message"]
    assert rotate(tclient, up(tclient, h), h).json()["detail"]["code"] == "trial_used"
    # Chain outputs can no longer be downloaded; a browser navigation lands on the sign-up screen.
    r = tclient.get(f"/api/files/{o1}/download")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "trial_used"
    r = tclient.get(f"/api/files/{o1}/download", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/free-trial?state=used")
    # The visitor's own upload, rendering and read-only tools stay available.
    assert tclient.get(f"/api/files/{root}/download").status_code == 200
    assert tclient.get(f"/api/files/{o1}/pages/1/render").status_code == 200
    assert tclient.post("/api/review/word-count", json={"file_id": root}, headers=h).status_code == 200
    st = tclient.get("/api/trial/status", headers=h).json()
    assert st["state"] == "used" and st["reason"] == "device"
    assert tclient.get("/api/auth/me", headers=h).json()["trial"]["state"] == "used"


def test_output_refused_when_a_deferred_tool_writes_after_the_trial(tclient, monkeypatch):
    """A tool outside the core table is only refused when it actually registers an output."""
    h = who()
    out_id(rotate(tclient, up(tclient, h), h))
    end_session()
    monkeypatch.setattr(trial, "_OUTPUT_TOOLS", frozenset())  # rotate now behaves like a plug-in tool
    fid = up(tclient, h)
    before = {p.name for p in settings.data_dir.iterdir()}
    r = rotate(tclient, fid, h)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "trial_used"
    # The refused output was removed again: nothing new in the store.
    assert {p.name for p in settings.data_dir.iterdir()} - before == set()


def test_second_device_with_same_fingerprint_is_refused(tclient):
    h = who()
    out_id(rotate(tclient, up(tclient, h), h))
    end_session()
    h2 = who(device=DEV_B, fp=FP_A, ip=IP_2)  # cleared storage + cookies, other network
    r = rotate(tclient, up(tclient, h2), h2)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "trial_used"


def test_same_device_cookie_is_recognised_without_the_header(tclient):
    h = who()
    out_id(rotate(tclient, up(tclient, h), h))
    end_session()
    # Storage cleared (no header) and a new fingerprint, but the cookie survived.
    h2 = {"X-AM-FP": FP_B, "X-Forwarded-For": IP_2, "Cookie": f"am_device={DEV_A}"}
    r = rotate(tclient, up(tclient, h2), h2)
    assert r.json()["detail"]["code"] == "trial_used"


def test_same_ip_is_a_soft_limit(tclient, monkeypatch):
    monkeypatch.setattr(settings, "trial_per_ip", 2)
    a, b, c = who(DEV_A, FP_A, IP_1), who(DEV_B, FP_B, IP_1), who(DEV_C, FP_C, IP_1)
    out_id(rotate(tclient, up(tclient, a), a))
    out_id(rotate(tclient, up(tclient, b), b))  # a second visitor on the same network: fine
    r = rotate(tclient, up(tclient, c), c)  # the third reaches the limit
    assert r.status_code == 403
    d = r.json()["detail"]
    assert d["code"] == "trial_used" and d["reason"] == "network"
    # Another network is not affected.
    d2 = who(DEV_C, FP_C, IP_2)
    out_id(rotate(tclient, up(tclient, d2), d2))


def test_new_trial_after_the_window(tclient):
    h = who()
    out_id(rotate(tclient, up(tclient, h), h))
    end_session(expire=True)
    assert trial.sweep() == 1 and grants() == [] and _files() == []
    out_id(rotate(tclient, up(tclient, h), h))  # same device, fingerprint and network
    h2 = who(DEV_B, FP_B, IP_3)
    out_id(rotate(tclient, up(tclient, h2), h2))


def test_signals_are_stored_hashed(tclient):
    h = who()
    out_id(rotate(tclient, up(tclient, h), h))
    (g,) = grants()
    stored = " ".join(str(v) for v in (g.device_hash, g.device_hash2, g.fp_hash, g.ip_hash))
    for raw in (DEV_A, FP_A, IP_1, "8.8.8"):
        assert raw not in stored
    assert g.ip_hash == trial._hash("ip", IP_1) and g.fp_hash == trial._hash("fp", FP_A)
    assert g.device_hash == trial._hash("device", DEV_A)
    # The hashes are keyed: another server secret gives other values.
    settings.trial_secret = "another-secret"
    try:
        assert trial._hash("ip", IP_1) != g.ip_hash
    finally:
        settings.trial_secret = "test-trial-secret"


# ---- who is not affected ------------------------------------------------------------------------


def test_signed_in_users_use_their_plan(tclient):
    h = who()
    out_id(rotate(tclient, up(tclient, h), h))
    end_session()
    signup(tclient)  # same device: the account's Free plan applies, not the used trial
    a = up(tclient, h)
    out_id(rotate(tclient, a, h))
    out_id(rotate(tclient, up(tclient, h), h))
    r = tclient.post("/api/optimize/grayscale", json={"file_id": a}, headers=h)
    assert r.status_code == 402 and r.json()["detail"]["code"] == "upgrade_required"
    assert tclient.get("/api/trial/status", headers=h).json() == {"enabled": False, "state": None}
    assert "trial" not in tclient.get("/api/auth/me", headers=h).json()


def test_self_hosted_and_desktop_are_unaffected(client, monkeypatch):
    """Accounts / billing off (self-hosted, desktop): no trial, no device id, nothing gated."""
    monkeypatch.setattr(settings, "trial_enabled", True)
    h = who()
    for _ in range(2):
        pdf = ("d.pdf", io.BytesIO(make_pdf(1)), "application/pdf")
        r = client.post("/api/files", files=[("files", pdf)], headers=h)
        fid = r.json()[0]["file_id"]
        assert "x-am-device" not in r.headers
        assert rotate(client, fid, h).status_code == 200
    assert client.get("/api/trial/status", headers=h).json()["enabled"] is False


def test_trial_off_keeps_the_free_plan(billing_on, monkeypatch):
    monkeypatch.setattr(settings, "trial_enabled", False)
    with TestClient(app) as c:
        me = c.get("/api/auth/me").json()
        assert me["usage"]["daily_limit"] == 5 and "trial" not in me


# ---- client IP -----------------------------------------------------------------------------------


def _req(headers: dict, peer: str = "203.0.113.9") -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": "GET", "path": "/", "headers": raw, "client": (peer, 1234)})


def test_client_ip_from_forwarded_for(monkeypatch):
    monkeypatch.setattr(settings, "trust_proxy", True)
    monkeypatch.setattr(settings, "client_ip_header", "")
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    # Right-most entry: the address the trusted proxy saw. The forged left entry is ignored.
    assert trial.client_ip(_req({"X-Forwarded-For": "6.6.6.6, 8.8.8.8"})) == "8.8.8.8"
    monkeypatch.setattr(settings, "trusted_proxy_hops", 2)
    assert trial.client_ip(_req({"X-Forwarded-For": "6.6.6.6, 8.8.8.8, 1.1.1.1"})) == "8.8.8.8"
    assert trial.client_ip(_req({"X-Forwarded-For": "8.8.4.4"})) == "8.8.4.4"
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    # Private / internal addresses never count (the IP limit then does not apply).
    assert trial.client_ip(_req({"X-Forwarded-For": "8.8.8.8, 10.1.2.3"})) is None
    # IPv6 is limited per /64; ports and brackets are tolerated.
    v6 = trial.client_ip(_req({"X-Forwarded-For": "2001:4860:4860::8888"}))
    assert v6 == "2001:4860:4860::/64"
    assert trial.client_ip(_req({"X-Forwarded-For": "8.8.8.8:5555"})) == "8.8.8.8"
    assert trial.client_ip(_req({"X-Forwarded-For": "[2001:4860:4860::8844]:443"})) == "2001:4860:4860::/64"
    # A proxy header wins when configured.
    monkeypatch.setattr(settings, "client_ip_header", "cf-connecting-ip")
    assert trial.client_ip(_req({"CF-Connecting-IP": "1.1.1.1", "X-Forwarded-For": "8.8.8.8"})) == "1.1.1.1"
    # Without a trusted proxy the forwarded headers are ignored: the socket peer counts.
    monkeypatch.setattr(settings, "trust_proxy", False)
    assert trial.client_ip(_req({"X-Forwarded-For": "8.8.8.8"}, peer="9.9.9.9")) == "9.9.9.9"
    assert trial.client_ip(_req({}, peer="10.0.0.2")) is None


def _upload_bytes(c: TestClient, data: bytes, h: dict) -> str:
    r = c.post("/api/files", files=[("files", ("doc.pdf", io.BytesIO(data), "application/pdf"))], headers=h)
    assert r.status_code == 200, r.text
    return r.json()[0]["file_id"]


def test_reuploaded_copy_of_the_trial_document_continues_the_trial(tclient):
    """The hosted server lost its files (restart without a disk): the browser uploads its copy again."""
    from app.storage import store

    h = who(DEV_C, FP_C, IP_3)
    original = make_pdf(3, text="Trial copy")
    root = _upload_bytes(tclient, original, h)
    o1 = out_id(rotate(tclient, root, h))
    saved = tclient.get(f"/api/files/{o1}/download", headers=h).content
    # The server forgets both files (what a restart on Render's free plan does).
    for fid in (root, o1):
        store.delete(fid)
    # The same bytes under a new id are the same trial document: edits and downloads go on.
    copy_root = _upload_bytes(tclient, original, h)
    assert out_id(rotate(tclient, copy_root, h))
    copy_out = _upload_bytes(tclient, saved, h)
    o2 = out_id(rotate(tclient, copy_out, h))
    assert tclient.get(f"/api/files/{o2}/download").status_code == 200
    assert len([g for g in grants() if g.fp_hash]) >= 1
    # A different document is still refused.
    other = _upload_bytes(tclient, make_pdf(1, text="Something else"), h)
    assert rotate(tclient, other, h).json()["detail"]["code"] == "trial_other_document"
