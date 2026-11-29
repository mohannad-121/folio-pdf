"""Organization-enforced MFA (auth.require_sensitive + build_me fields)."""

from __future__ import annotations

import uuid

import pytest

from .conftest import make_token

SENSITIVE = "/api/account/api-keys"  # GET is guarded by require_sensitive


def _headers(sub: str, email: str, aal: str = "aal1", amr: list[str] | None = None) -> dict:
    return {"Authorization": "Bearer " + make_token(sub, email, aal=aal, amr=amr)}


def _org(owner_id: str, member_ids: list[str], require_mfa: bool) -> str:
    from app.db import session_scope
    from app.models.teams import Membership, Organization

    org_id = str(uuid.uuid4())
    with session_scope() as s:
        s.add(
            Organization(
                id=org_id,
                name="Acme",
                slug=f"acme-{org_id[:8]}",
                owner_user_id=owner_id,
                settings={"require_mfa": require_mfa, "allowed_email_domains": [], "sso": None},
            )
        )
        s.add(Membership(org_id=org_id, user_id=owner_id, role="owner"))
        for uid in member_ids:
            s.add(Membership(org_id=org_id, user_id=uid, role="member"))
    return org_id


@pytest.fixture
def factors(monkeypatch):
    """Control whether users have a verified TOTP factor (``{user_id: bool}``)."""
    from app import auth

    known: dict[str, bool] = {}
    monkeypatch.setattr(auth, "_factors_from_db", lambda uid: None)
    monkeypatch.setattr(auth, "_factors_from_admin", lambda uid: known.get(uid, False))
    auth.reset_auth_caches()
    yield known
    auth.reset_auth_caches()


def _enroll(factors: dict, user_id: str) -> None:
    from app import auth

    factors[user_id] = True
    auth.forget_factor_cache(user_id)


def _user(aclient, email: str) -> tuple[str, dict]:
    sub = str(uuid.uuid4())
    h = _headers(sub, email)
    assert aclient.get("/api/auth/me", headers=h).status_code == 200  # creates the local user
    return sub, h


def test_member_without_aal2_gets_mfa_required(aclient, factors):
    owner, _ = _user(aclient, "owner@acme.com")
    member, h = _user(aclient, "dev@acme.com")
    _enroll(factors, member)
    _org(owner, [member], require_mfa=True)
    r = aclient.get(SENSITIVE, headers=h)
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "mfa_required"


def test_member_without_factor_gets_enrollment_required(aclient, factors):
    owner, _ = _user(aclient, "boss@acme.com")
    member, h = _user(aclient, "new@acme.com")
    _org(owner, [member], require_mfa=True)
    r = aclient.get(SENSITIVE, headers=h)
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "mfa_enrollment_required"


def test_aal2_passes(aclient, factors):
    owner, _ = _user(aclient, "o2@acme.com")
    member = str(uuid.uuid4())
    h = _headers(member, "m2@acme.com", aal="aal2", amr=["password", "totp"])
    assert aclient.get("/api/auth/me", headers=h).status_code == 200
    _org(owner, [member], require_mfa=True)
    assert aclient.get(SENSITIVE, headers=h).status_code == 200


def test_applies_even_when_global_setting_is_off(aclient, factors, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "require_mfa_for_sensitive", False)
    owner, _ = _user(aclient, "o3@acme.com")
    member, h = _user(aclient, "m3@acme.com")
    _org(owner, [member], require_mfa=True)
    assert aclient.get(SENSITIVE, headers=h).status_code == 403


def test_non_org_user_and_relaxed_org_unaffected(aclient, factors, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "require_mfa_for_sensitive", False)
    _, loner = _user(aclient, "solo@else.com")
    assert aclient.get(SENSITIVE, headers=loner).status_code == 200
    owner, _ = _user(aclient, "o4@relaxed.com")
    member, h = _user(aclient, "m4@relaxed.com")
    _org(owner, [member], require_mfa=False)
    assert aclient.get(SENSITIVE, headers=h).status_code == 200


def test_build_me_reports_org_policy_and_enrolment(aclient, factors):
    owner, _ = _user(aclient, "o5@acme.com")
    member, h = _user(aclient, "m5@acme.com")
    me = aclient.get("/api/auth/me", headers=h).json()
    assert me["org_requires_mfa"] is False and me["mfa_enrolled"] is False
    _org(owner, [member], require_mfa=True)
    me = aclient.get("/api/auth/me", headers=h).json()
    assert me["org_requires_mfa"] is True and me["mfa_enrolled"] is False
    _enroll(factors, member)
    me = aclient.get("/api/auth/me", headers=h).json()
    assert me["org_requires_mfa"] is True and me["mfa_enrolled"] is True and me["mfa_enabled"] is True


def test_anonymous_me_has_fields(client):
    me = client.get("/api/auth/me").json()
    assert me["org_requires_mfa"] is False and me["mfa_enrolled"] is False
