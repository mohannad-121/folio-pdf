"""Paid plans in the desktop app: hosted signing endpoint + local verification (app.desktop_plan)."""

from __future__ import annotations

import base64
import json
import time
import uuid

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

from app import desktop_plan
from app.config import Settings, settings
from app.main import app

from .conftest import SUPABASE_URL, make_pdf, make_token, set_plan, signup, upload

HOSTED = "https://hosted.test"
PRIVATE, PUBLIC = desktop_plan.generate_key_pair()
FOREIGN_PRIVATE, _FOREIGN_PUBLIC = desktop_plan.generate_key_pair()
DAY = 86400


def issue(
    sub: str, tier: str = "pro", *, key: str = PRIVATE, iat: float | None = None, ttl: int = 7 * DAY, **extra
) -> str:
    """An entitlement as the hosted server would sign it."""
    now = int(iat if iat is not None else time.time())
    claims = {
        "iss": desktop_plan.ISSUER,
        "aud": desktop_plan.AUDIENCE,
        "sub": sub,
        "tier": tier,
        "plan_status": "active",
        "iat": now,
        "exp": now + ttl,
        **extra,
    }
    return jwt.encode(claims, desktop_plan.load_private_key(key), algorithm="EdDSA")


# ---- hosted side --------------------------------------------------------------------------------


@pytest.fixture
def signer(billing_on, monkeypatch):
    monkeypatch.setattr(settings, "entitlement_signing_key", PRIVATE)
    with TestClient(app) as c:
        yield c


def test_entitlement_endpoint_signs_the_effective_tier(signer):
    me = signup(signer)
    uid = me["user"]["id"]
    set_plan(uid, "pro", "trialing")
    before = int(time.time())
    r = signer.get("/api/auth/entitlement")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tier"] == "pro" and body["plan_status"] == "trialing" and body["user_id"] == uid
    ent = desktop_plan.verify_entitlement_with(body["token"], PUBLIC, user_id=uid)
    assert ent.tier == "pro" and ent.claims["email"] == "ada@example.com"
    assert before + 7 * DAY - 5 <= ent.expires_at <= int(time.time()) + 7 * DAY + 5
    assert body["expires_at"].endswith("Z")
    # Not signed with some other key: the foreign public key rejects it.
    _, other_public = desktop_plan.generate_key_pair()
    with pytest.raises(desktop_plan.EntitlementError):
        desktop_plan.verify_entitlement_with(body["token"], other_public)


def test_entitlement_endpoint_free_and_canceled_users(signer):
    me = signup(signer)
    assert signer.get("/api/auth/entitlement").json()["tier"] == "free"
    set_plan(me["user"]["id"], "max", "canceled")
    assert signer.get("/api/auth/entitlement").json()["tier"] == "free"


def test_entitlement_endpoint_needs_login(signer):
    r = signer.get("/api/auth/entitlement")
    assert r.status_code == 401


def test_entitlement_endpoint_without_signing_key(bclient, monkeypatch):
    monkeypatch.setattr(settings, "entitlement_signing_key", "")
    signup(bclient)
    r = bclient.get("/api/auth/entitlement")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "entitlement_unavailable"


def test_signing_key_formats():
    raw = base64.b64decode(PRIVATE)
    from cryptography.hazmat.primitives import serialization

    key = desktop_plan.load_private_key(PRIVATE)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    for variant in (raw.hex(), base64.urlsafe_b64encode(raw).decode().rstrip("="), pem, pem.replace("\n", "\\n")):
        assert desktop_plan.public_key_b64(desktop_plan.load_private_key(variant).public_key()) == PUBLIC
    with pytest.raises(ValueError):
        desktop_plan.load_private_key("not a key")


# ---- desktop side -------------------------------------------------------------------------------


class Hosted:
    """Fake hosted API: answers GET /api/auth/entitlement like the real one would."""

    def __init__(self) -> None:
        self.tier = "pro"
        self.mode = "ok"  # ok | offline | reject | tamper | foreign | expired | other_user | error
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        assert request.url.path == "/api/auth/entitlement"
        if self.mode == "offline":
            raise httpx.ConnectError("no network", request=request)
        if self.mode == "reject":
            return httpx.Response(401, json={"detail": {"code": "invalid_token"}})
        if self.mode == "error":
            return httpx.Response(502, text="bad gateway")
        bearer = request.headers["authorization"].split(" ", 1)[1]
        sub = jwt.decode(bearer, options={"verify_signature": False})["sub"]
        if self.mode == "foreign":
            token = issue(sub, self.tier, key=FOREIGN_PRIVATE)
        elif self.mode == "expired":
            token = issue(sub, self.tier, iat=time.time() - 8 * DAY)
        elif self.mode == "other_user":
            token = issue(str(uuid.uuid4()), self.tier)
        elif self.mode == "tamper":
            token = tamper(issue(sub, "free"), tier="max")
        else:
            token = issue(sub, self.tier)
        return httpx.Response(200, json={"tier": self.tier, "token": token})


def tamper(token: str, **changes) -> str:
    head, payload, sig = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims.update(changes)
    new = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{head}.{new}.{sig}"


@pytest.fixture
def hosted(accounts_on, monkeypatch, tmp_path):
    """A desktop engine with plans on, talking to a fake hosted API."""
    fake = Hosted()
    monkeypatch.setattr(settings, "billing_enabled", True)
    monkeypatch.setattr(settings, "entitlement_url", HOSTED)
    monkeypatch.setattr(settings, "entitlement_public_key", PUBLIC)
    monkeypatch.setattr(settings, "hosted_web_url", "https://web.test")
    monkeypatch.setattr(settings, "supabase_secret_key", "")
    cache = tmp_path / "desktop-entitlement.json"
    monkeypatch.setattr(desktop_plan, "cache_path", lambda: cache)
    monkeypatch.setattr(desktop_plan, "_transport", httpx.MockTransport(fake))
    monkeypatch.setattr(desktop_plan, "warm_up", lambda: None)  # start-up wake-up ping is not under test
    desktop_plan.reset()
    fake.cache = cache
    yield fake
    desktop_plan.reset()


@pytest.fixture
def dclient(hosted):
    with TestClient(app) as c:
        yield c


def sign_in(c: TestClient, sub: str | None = None, **kw) -> str:
    sub = sub or str(uuid.uuid4())
    c.headers["Authorization"] = "Bearer " + make_token(sub, "grace@example.com", name="Grace", **kw)
    return sub


def me(c: TestClient) -> dict:
    r = c.get("/api/auth/me")
    assert r.status_code == 200, r.text
    return r.json()


def seed_cache(hosted: Hosted, sub: str, token: str, checked_at: float) -> None:
    hosted.cache.write_text(
        json.dumps({"active": sub, "accounts": {sub: {"token": token, "checked_at": checked_at}}}), encoding="utf-8"
    )


def test_desktop_signed_out_is_free_with_sign_in(dclient, hosted):
    cfg = dclient.get("/api/auth/config").json()
    assert cfg == {
        "enabled": True,
        "supabase_url": SUPABASE_URL,
        "publishable_key": "sb_publishable_test",
        "accounts": False,
    }
    m = me(dclient)
    assert m["user"] is None and m["plan"] == "free" and m["billing_enabled"] is True
    assert m["accounts_enabled"] is False and m["usage"]["daily_limit"] == 5
    assert m["desktop"]["web_url"] == "https://web.test" and m["desktop"]["verified"] is False
    f = upload(dclient, make_pdf(2))
    r = dclient.post("/api/organize/n-up", json={"file_id": f["file_id"], "per_page": 2})
    assert r.status_code == 402 and r.json()["detail"]["required_plan"] == "plus"
    assert hosted.calls == []
    # Local data is not behind a login wall.
    assert dclient.get("/api/library/documents").status_code != 401


def test_desktop_valid_entitlement_unlocks_the_tier(dclient, hosted):
    sub = sign_in(dclient)
    m = me(dclient)
    assert m["plan"] == "pro" and m["user"]["id"] == sub and m["user"]["email"] == "grace@example.com"
    assert m["limits"]["daily_tasks"] is None and m["desktop"]["verified"] is True
    assert len(hosted.calls) == 1 and hosted.calls[0].headers["authorization"] == dclient.headers["Authorization"]
    f = upload(dclient, make_pdf(2))
    assert dclient.post("/api/organize/n-up", json={"file_id": f["file_id"], "per_page": 2}).status_code == 200
    # Cached: later requests don't ask the hosted server again.
    me(dclient)
    assert len(hosted.calls) == 1
    # Stored on disk under the data dir.
    stored = json.loads(hosted.cache.read_text(encoding="utf-8"))
    assert stored["active"] == sub and sub in stored["accounts"]


def test_desktop_signed_in_account_does_not_take_over_local_data(dclient, hosted):
    from app.auth import get_principal
    from app.tools.library import owner_of

    sign_in(dclient)
    me(dclient)

    class Req:
        headers = dclient.headers
        client = None

        class state:  # noqa: N801
            pass

    p = get_principal(Req())  # type: ignore[arg-type]
    assert p.user is None and p.tier == "pro" and owner_of(p) == "local"


@pytest.mark.parametrize("mode", ["tamper", "foreign", "expired", "other_user"])
def test_desktop_untrusted_entitlements_are_free(dclient, hosted, mode):
    hosted.mode = mode
    hosted.tier = "max"
    sign_in(dclient)
    m = me(dclient)
    assert m["plan"] == "free" and m["user"] is not None and m["desktop"]["last_error"] == "invalid"


def test_desktop_edited_cache_is_ignored(dclient, hosted):
    hosted.mode = "offline"
    sub = sign_in(dclient)
    seed_cache(hosted, sub, tamper(issue(sub, "free"), tier="max"), time.time())
    assert me(dclient)["plan"] == "free"
    # A cache entry signed for another account does not apply either.
    seed_cache(hosted, sub, issue(str(uuid.uuid4()), "max"), time.time())
    assert me(dclient)["plan"] == "free"


def test_desktop_offline_within_grace_keeps_the_plan(dclient, hosted):
    hosted.mode = "offline"
    sub = sign_in(dclient)
    # Last successful check 6 days ago: the token (7 days) is still valid.
    six_days_ago = time.time() - 6 * DAY
    seed_cache(hosted, sub, issue(sub, "max", iat=six_days_ago), six_days_ago)
    m = me(dclient)
    assert m["plan"] == "max" and m["desktop"]["last_error"] == "offline"
    assert len(hosted.calls) == 1
    # Offline: no retry on every request.
    me(dclient)
    assert len(hosted.calls) == 1


def test_desktop_offline_after_grace_is_free(dclient, hosted):
    hosted.mode = "offline"
    sub = sign_in(dclient)
    eight_days_ago = time.time() - 8 * DAY
    seed_cache(hosted, sub, issue(sub, "max", iat=eight_days_ago), eight_days_ago)
    assert me(dclient)["plan"] == "free"


def test_desktop_unverifiable_session_uses_the_signed_cache(dclient, hosted):
    """Offline for hours: the Supabase token expired and could not be refreshed."""
    sub = sign_in(dclient, expires_in=-3600)
    seed_cache(hosted, sub, issue(sub, "plus", iat=time.time() - DAY), time.time() - DAY)
    m = me(dclient)
    assert m["plan"] == "plus" and m["user"]["id"] == sub
    assert hosted.calls == []  # an unverified token is never forwarded
    # A forged token for an account without a cached plan stays free.
    dclient.headers["Authorization"] = "Bearer " + jwt.encode({"sub": str(uuid.uuid4())}, "x" * 32, algorithm="HS256")
    assert me(dclient)["plan"] == "free"


def test_desktop_hosted_rejection_drops_the_cache(dclient, hosted):
    sub = sign_in(dclient)
    assert me(dclient)["plan"] == "pro"
    hosted.mode = "reject"
    r = dclient.post("/api/auth/entitlement/refresh")
    assert r.status_code == 200 and r.json()["plan"] == "free"
    assert sub not in json.loads(hosted.cache.read_text(encoding="utf-8"))["accounts"]


def test_desktop_refresh_picks_up_an_upgrade(dclient, hosted):
    hosted.tier = "plus"
    sign_in(dclient)
    assert me(dclient)["plan"] == "plus"
    hosted.tier = "max"
    assert me(dclient)["plan"] == "plus"  # cached until the refresh interval
    r = dclient.post("/api/auth/entitlement/refresh")
    assert r.status_code == 200 and r.json()["plan"] == "max"
    assert me(dclient)["plan"] == "max"


def test_desktop_refresh_after_interval(dclient, hosted, monkeypatch):
    sub = sign_in(dclient)
    old = time.time() - 3600
    seed_cache(hosted, sub, issue(sub, "plus", iat=old), old)
    hosted.tier = "pro"
    assert me(dclient)["plan"] == "pro" and len(hosted.calls) == 1


def test_desktop_hosted_error_keeps_the_cached_plan(dclient, hosted):
    sub = sign_in(dclient)
    old = time.time() - 3600
    seed_cache(hosted, sub, issue(sub, "plus", iat=old), old)
    hosted.mode = "error"
    assert me(dclient)["plan"] == "plus"


def test_desktop_sign_out_forgets_the_plan(dclient, hosted):
    sub = sign_in(dclient)
    assert me(dclient)["plan"] == "pro"
    assert desktop_plan.active_tier() == "pro"
    assert dclient.delete("/api/auth/entitlement").status_code == 204
    assert sub not in json.loads(hosted.cache.read_text(encoding="utf-8"))["accounts"]
    assert desktop_plan.active_tier() == "free"


def test_desktop_without_public_key_is_free(dclient, hosted, monkeypatch):
    monkeypatch.setattr(settings, "entitlement_public_key", "")
    sign_in(dclient)
    m = me(dclient)
    assert m["plan"] == "free" and m["desktop"]["configured"] is False


# ---- without FOLIO_ENTITLEMENT_URL nothing changes ----------------------------------------------


def test_settings_switch():
    assert Settings(_env_file=None, entitlement_url="").desktop_plans is False
    plain = Settings(_env_file=None, billing_enabled=False, supabase_url=SUPABASE_URL)
    assert plain.billing_enabled is False and plain.accounts_enabled is True and plain.multi_tenant is False
    desk = Settings(_env_file=None, billing_enabled=False, supabase_url=SUPABASE_URL, entitlement_url=HOSTED)
    assert desk.billing_enabled is True and desk.accounts_enabled is False and desk.sign_in_enabled is True
    assert desk.multi_tenant is False
    hosted_cfg = Settings(_env_file=None, billing_enabled=True, supabase_url=SUPABASE_URL)
    assert hosted_cfg.multi_tenant is True and hosted_cfg.accounts_enabled is True


def test_no_entitlement_url_keeps_self_hosted_behaviour(client):
    assert settings.entitlement_url == ""
    assert client.get("/api/auth/config").json() == {"enabled": False, "supabase_url": "", "publishable_key": ""}
    m = client.get("/api/auth/me").json()
    assert m["plan"] == "max" and m["billing_enabled"] is False and "desktop" not in m
    assert client.post("/api/auth/entitlement/refresh").status_code == 404
    assert client.delete("/api/auth/entitlement").status_code == 404


def test_no_entitlement_url_keeps_hosted_behaviour(bclient):
    m = signup(bclient)
    assert "desktop" not in m and m["accounts_enabled"] is True and m["user"]["created_at"]


def test_warm_up_pings_health(monkeypatch):
    seen = []
    monkeypatch.setattr(settings, "entitlement_url", "https://hosted.test")
    def record(request):
        seen.append(request.url.path)
        return httpx.Response(200)

    monkeypatch.setattr(desktop_plan, "_transport", httpx.MockTransport(record))
    desktop_plan.warm_up()
    assert seen == ["/api/health"]


def test_warm_up_ignores_errors(monkeypatch):
    def boom(request):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(settings, "entitlement_url", "https://hosted.test")
    monkeypatch.setattr(desktop_plan, "_transport", httpx.MockTransport(boom))
    desktop_plan.warm_up()  # must not raise
