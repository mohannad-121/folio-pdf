"""Teams & enterprise administration (app.tools.teams)."""

from __future__ import annotations

import re
import uuid
from datetime import timedelta

import pytest

from app import mailer
from app.db import User, session_scope, utcnow
from app.models.teams import Invitation, Membership, Organization, TeamAuditEvent
from app.tools import teams

from .conftest import make_token, set_plan

P = "/api/teams"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(mailer.mail_settings, "host", "")
    monkeypatch.setattr(teams, "_supabase_providers", lambda: None)  # never call a real Supabase
    teams._limiter.reset()
    yield
    teams._limiter.reset()


def login(c, email: str, **kw) -> tuple[str, dict]:
    """Create a Supabase user (first request mirrors them into the DB) and return (id, headers)."""
    sub = str(uuid.uuid4())
    headers = {"Authorization": "Bearer " + make_token(sub, email, name=email.split("@")[0], **kw)}
    r = c.get("/api/auth/me", headers=headers)
    assert r.status_code == 200, r.text
    return sub, headers


def headers_for(sub: str, email: str, **kw) -> dict:
    return {"Authorization": "Bearer " + make_token(sub, email, **kw)}


def create_org(c, h, name="Acme Inc") -> dict:
    r = c.post(f"{P}/orgs", json={"name": name}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def last_link_for(email: str) -> str:
    from email import policy
    from email.parser import BytesParser

    for path in reversed(mailer.outbox()):
        msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        if email.lower() in str(msg["To"]).lower():
            body = msg.get_body(preferencelist=("plain",)).get_content()
            m = re.search(r"/teams/join/([A-Za-z0-9_-]{20,})", body)
            assert m
            return m.group(1)
    raise AssertionError(f"no invitation mail for {email}")


def invite(c, org_id, h, emails, role="member") -> dict:
    r = c.post(f"{P}/orgs/{org_id}/invitations", json={"emails": emails, "role": role}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def join(c, org_id, owner_h, email, role="member", **kw) -> tuple[str, dict]:
    uid, h = login(c, email, **kw)
    res = invite(c, org_id, owner_h, [email], role)
    token = res["results"][0]["link"].rsplit("/", 1)[-1]
    r = c.post(f"{P}/invitations/accept", json={"token": token}, headers=h)
    assert r.status_code == 200, r.text
    return uid, h


def actions(org_id: str) -> list[str]:
    with session_scope() as s:
        return [e.action for e in s.query(TeamAuditEvent).filter_by(org_id=org_id).order_by(TeamAuditEvent.id)]


# ---- availability ----------------------------------------------------------------------------


def test_teams_unavailable_without_accounts(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "supabase_url", "")
    for method, path in (("GET", "/orgs/mine"), ("POST", "/orgs"), ("GET", "/sso/lookup?email=a@b.com")):
        r = client.request(method, P + path, json={"name": "x"} if method == "POST" else None)
        assert r.status_code == 404, (path, r.text)
        assert r.json()["detail"]["code"] == "teams_unavailable"


def test_requires_sign_in(aclient):
    r = aclient.get(f"{P}/orgs/mine")
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "login_required"


# ---- org lifecycle ---------------------------------------------------------------------------


def test_org_lifecycle(aclient):
    owner_id, h = login(aclient, "owner@acme.com")
    org = create_org(aclient, h)
    assert org["role"] == "owner" and org["seat_assigned"] is True
    assert org["slug"] == "acme-inc" and org["owner_user_id"] == owner_id
    assert org["seats"] == {"used": 1, "total": 5, "in_org": 1}  # billing off: unlocked (Max) limits

    mine = aclient.get(f"{P}/orgs/mine", headers=h).json()
    assert [o["id"] for o in mine] == [org["id"]]

    r = aclient.patch(
        f"{P}/orgs/{org['id']}",
        json={"name": "Acme Corp", "settings": {"allowed_email_domains": ["Acme.com", "@sub.acme.com"]}},
        headers=h,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "Acme Corp"
    assert body["settings"]["allowed_email_domains"] == ["acme.com", "sub.acme.com"]
    bad = aclient.patch(
        f"{P}/orgs/{org['id']}", json={"settings": {"allowed_email_domains": ["not a domain"]}}, headers=h
    )
    assert bad.status_code == 400

    # A stranger can't see it (404, not 403: no existence leak).
    _, other = login(aclient, "stranger@else.com")
    assert aclient.get(f"{P}/orgs/{org['id']}", headers=other).status_code == 404
    assert aclient.delete(f"{P}/orgs/{org['id']}", headers=other).status_code == 404

    assert "org.create" in actions(org["id"]) and "org.update" in actions(org["id"])

    assert aclient.delete(f"{P}/orgs/{org['id']}", headers=h).status_code == 204
    assert aclient.get(f"{P}/orgs/mine", headers=h).json() == []
    with session_scope() as s:
        assert s.query(Membership).filter_by(org_id=org["id"]).count() == 0


def test_slug_validation_and_collision(aclient):
    _, h = login(aclient, "a@x.com")
    one = create_org(aclient, h, "Same Name")
    _, h2 = login(aclient, "b@x.com")
    two = create_org(aclient, h2, "Same Name")
    assert one["slug"] != two["slug"] and two["slug"].startswith("same-name")
    _, h3 = login(aclient, "c@x.com")
    assert aclient.post(f"{P}/orgs", json={"name": "N", "slug": "Bad Slug!"}, headers=h3).status_code == 400
    assert aclient.post(f"{P}/orgs", json={"name": "N", "slug": one["slug"]}, headers=h3).status_code == 409


def test_one_org_per_owner_unless_max(bclient):
    uid, h = login(bclient, "solo@x.com")
    create_org(bclient, h, "First")
    r = bclient.post(f"{P}/orgs", json={"name": "Second"}, headers=h)
    assert r.status_code == 402 and r.json()["detail"]["code"] == "upgrade_required"
    set_plan(uid, "max")
    assert bclient.post(f"{P}/orgs", json={"name": "Second"}, headers=h).status_code == 201


# ---- invitations -----------------------------------------------------------------------------


def test_invite_email_and_accept(aclient):
    _, owner = login(aclient, "boss@acme.com")
    org = create_org(aclient, owner)
    before = len(mailer.outbox())
    res = invite(aclient, org["id"], owner, ["Dev@Acme.com, dev@acme.com", "nope", "ops@acme.com"], role="admin")
    statuses = {r["email"]: r["status"] for r in res["results"]}
    assert statuses == {"dev@acme.com": "invited", "nope": "invalid", "ops@acme.com": "invited"}
    assert len(mailer.outbox()) == before + 2
    first = next(r for r in res["results"] if r["email"] == "dev@acme.com")
    assert first["delivered"] is False and "/teams/join/" in first["link"]
    token = last_link_for("dev@acme.com")
    assert first["link"].endswith(token)

    # Only the hash is stored.
    with session_scope() as s:
        inv = s.query(Invitation).filter_by(email="dev@acme.com").one()
        assert inv.token_hash != token and len(inv.token_hash) == 64
        assert inv.expires_at - utcnow() > timedelta(days=6, hours=23)

    pending = aclient.get(f"{P}/orgs/{org['id']}/invitations", headers=owner).json()
    assert {i["email"] for i in pending} == {"dev@acme.com", "ops@acme.com"}

    # Preview works without signing in.
    pv = aclient.post(f"{P}/invitations/preview", json={"token": token})
    assert pv.status_code == 200 and pv.json()["org"]["name"] == "Acme Inc" and pv.json()["status"] == "pending"

    # Wrong account -> 403.
    _, wrong = login(aclient, "intruder@evil.com")
    r = aclient.post(f"{P}/invitations/accept", json={"token": token}, headers=wrong)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "email_mismatch"

    # Matching email (case-insensitive) -> member with the invited role.
    dev_id, dev = login(aclient, "DEV@acme.com")
    r = aclient.post(f"{P}/invitations/accept", json={"token": token}, headers=dev)
    assert r.status_code == 200, r.text
    assert r.json()["org"]["role"] == "admin"
    members = aclient.get(f"{P}/orgs/{org['id']}/members", headers=dev).json()["members"]
    assert {m["user_id"]: m["role"] for m in members}[dev_id] == "admin"
    # Accepting again is idempotent for the same user, rejected for anyone else.
    assert aclient.post(f"{P}/invitations/accept", json={"token": token}, headers=dev).status_code == 200
    assert aclient.post(f"{P}/invitations/accept", json={"token": token}, headers=wrong).status_code == 400

    # Already a member -> not re-invited.
    again = invite(aclient, org["id"], owner, ["dev@acme.com"])
    assert again["results"][0]["status"] == "already_member"
    assert "invitation.create" in actions(org["id"]) and "invitation.accept" in actions(org["id"])


def test_expired_revoked_and_bad_tokens(aclient):
    _, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    res = invite(aclient, org["id"], owner, ["late@acme.com", "gone@acme.com"])
    late = next(r for r in res["results"] if r["email"] == "late@acme.com")
    gone = next(r for r in res["results"] if r["email"] == "gone@acme.com")
    with session_scope() as s:
        s.get(Invitation, late["invitation"]["id"]).expires_at = utcnow() - timedelta(minutes=1)
    _, lh = login(aclient, "late@acme.com")
    r = aclient.post(f"{P}/invitations/accept", json={"token": late["link"].rsplit("/", 1)[-1]}, headers=lh)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invitation_expired"

    assert (
        aclient.delete(f"{P}/orgs/{org['id']}/invitations/{gone['invitation']['id']}", headers=owner).status_code == 204
    )
    _, gh = login(aclient, "gone@acme.com")
    r = aclient.post(f"{P}/invitations/accept", json={"token": gone["link"].rsplit("/", 1)[-1]}, headers=gh)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invitation_revoked"

    r = aclient.post(f"{P}/invitations/accept", json={"token": "x" * 43}, headers=gh)
    assert r.status_code == 404
    assert "invitation.revoke" in actions(org["id"])


def test_resend_rotates_link(aclient):
    _, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    res = invite(aclient, org["id"], owner, ["re@acme.com"])
    inv_id = res["results"][0]["invitation"]["id"]
    old_token = res["results"][0]["link"].rsplit("/", 1)[-1]
    n = len(mailer.outbox())
    r = aclient.post(f"{P}/orgs/{org['id']}/invitations/{inv_id}/resend", json={"send_email": True}, headers=owner)
    assert r.status_code == 200, r.text
    new_token = r.json()["link"].rsplit("/", 1)[-1]
    assert new_token != old_token and len(mailer.outbox()) == n + 1 and last_link_for("re@acme.com") == new_token
    # Copy link: a fresh link, no email.
    r = aclient.post(f"{P}/orgs/{org['id']}/invitations/{inv_id}/resend", json={"send_email": False}, headers=owner)
    assert len(mailer.outbox()) == n + 1
    newest = r.json()["link"].rsplit("/", 1)[-1]
    _, rh = login(aclient, "re@acme.com")
    assert aclient.post(f"{P}/invitations/accept", json={"token": old_token}, headers=rh).status_code == 404
    assert aclient.post(f"{P}/invitations/accept", json={"token": newest}, headers=rh).status_code == 200


def test_allowed_domains_restrict_invites(aclient):
    _, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    aclient.patch(f"{P}/orgs/{org['id']}", json={"settings": {"allowed_email_domains": ["acme.com"]}}, headers=owner)
    res = invite(aclient, org["id"], owner, ["ok@acme.com", "ok@eu.acme.com", "no@other.com"])
    assert {r["email"]: r["status"] for r in res["results"]} == {
        "ok@acme.com": "invited",
        "ok@eu.acme.com": "invited",
        "no@other.com": "domain_not_allowed",
    }


def test_members_cannot_admin(aclient):
    _, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    _, mh = join(aclient, org["id"], owner, "m@acme.com")
    assert aclient.get(f"{P}/orgs/{org['id']}/members", headers=mh).status_code == 200
    for method, path, body in (
        ("POST", "/invitations", {"emails": ["x@acme.com"]}),
        ("GET", "/invitations", None),
        ("GET", "/audit", None),
        ("PATCH", "", {"name": "Hacked"}),
        ("POST", "/sso", {"domain": "acme.com"}),
    ):
        r = aclient.request(method, f"{P}/orgs/{org['id']}{path}", json=body, headers=mh)
        assert r.status_code == 403, (method, path, r.text)


# ---- roles -----------------------------------------------------------------------------------


def test_role_rules_last_owner(aclient):
    owner_id, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    oid = org["id"]
    admin_id, admin = join(aclient, oid, owner, "a@acme.com", role="admin")
    member_id, member = join(aclient, oid, owner, "m@acme.com")

    # The only owner can't demote themselves or leave.
    r = aclient.patch(f"{P}/orgs/{oid}/members/{owner_id}", json={"role": "admin"}, headers=owner)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "last_owner"
    r = aclient.delete(f"{P}/orgs/{oid}/members/{owner_id}", headers=owner)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "last_owner"

    # Admins can't demote (and then remove) another admin: that is owner-only.
    a3_id, a3 = join(aclient, oid, owner, "a3@acme.com", role="admin")
    assert aclient.delete(f"{P}/orgs/{oid}/members/{a3_id}", headers=admin).status_code == 403
    r = aclient.patch(f"{P}/orgs/{oid}/members/{a3_id}", json={"role": "member"}, headers=admin)
    assert r.status_code == 403, r.text
    assert aclient.delete(f"{P}/orgs/{oid}/members/{a3_id}", headers=admin).status_code == 403
    assert aclient.patch(f"{P}/orgs/{oid}/members/{a3_id}", json={"role": "member"}, headers=owner).status_code == 200
    assert aclient.delete(f"{P}/orgs/{oid}/members/{a3_id}", headers=admin).status_code == 204

    # Admins can't touch owners or promote to owner; they can change members.
    assert (
        aclient.patch(f"{P}/orgs/{oid}/members/{owner_id}", json={"role": "member"}, headers=admin).status_code == 403
    )
    assert (
        aclient.patch(f"{P}/orgs/{oid}/members/{member_id}", json={"role": "owner"}, headers=admin).status_code == 403
    )
    r = aclient.patch(f"{P}/orgs/{oid}/members/{member_id}", json={"role": "billing"}, headers=admin)
    assert r.status_code == 200 and r.json()["role"] == "billing"
    assert aclient.delete(f"{P}/orgs/{oid}/members/{admin_id}", headers=admin).status_code == 204  # leave
    admin_id, admin = join(aclient, oid, owner, "a2@acme.com", role="admin")

    # Promote a second owner; then the first may step down and billing ownership moves.
    assert aclient.patch(f"{P}/orgs/{oid}/members/{admin_id}", json={"role": "owner"}, headers=owner).status_code == 200
    assert (
        aclient.patch(f"{P}/orgs/{oid}/members/{owner_id}", json={"role": "member"}, headers=owner).status_code == 200
    )
    with session_scope() as s:
        assert s.get(Organization, oid).owner_user_id == admin_id
    # The original owner (now a member) can't delete the org.
    assert aclient.delete(f"{P}/orgs/{oid}", headers=owner).status_code == 403
    # Remove a member.
    assert aclient.delete(f"{P}/orgs/{oid}/members/{member_id}", headers=admin).status_code == 204
    assert aclient.get(f"{P}/orgs/{oid}", headers=member).status_code == 404
    acts = actions(oid)
    assert "member.role" in acts and "member.leave" in acts and "member.remove" in acts


# ---- seats -----------------------------------------------------------------------------------


def test_seat_cap_for_non_max_owner(bclient):
    owner_id, owner = login(bclient, "o@acme.com")
    set_plan(owner_id, "pro")
    org = create_org(bclient, owner)
    assert org["seats"] == {"used": 1, "total": 1, "in_org": 1}
    member_id, member = join(bclient, org["id"], owner, "m@acme.com")
    r = bclient.post(f"{P}/orgs/{org['id']}/members/{member_id}/seat", json={"assigned": True}, headers=owner)
    assert r.status_code == 402, r.text
    d = r.json()["detail"]
    assert d["code"] == "upgrade_required" and d["required_plan"] == "max" and d["limit"] == 1
    with session_scope() as s:
        assert s.query(Membership).filter_by(user_id=member_id).one().seat_assigned is False

    # Max owner: 5 seats, and a seated member inherits Max.
    set_plan(owner_id, "max")
    r = bclient.post(f"{P}/orgs/{org['id']}/members/{member_id}/seat", json={"assigned": True}, headers=owner)
    assert r.status_code == 200, r.text
    assert r.json()["seats"] == {"used": 2, "total": 5, "in_org": 2}
    with session_scope() as s:
        u = s.get(User, member_id)
        s.expunge(u)
    assert teams.effective_tier_for(u) == "max"
    r = bclient.post(f"{P}/orgs/{org['id']}/members/{member_id}/seat", json={"assigned": False}, headers=owner)
    assert r.status_code == 200 and r.json()["seats"]["used"] == 1
    assert teams.effective_tier_for(u) == "free"
    # Members can't assign seats.
    assert (
        bclient.post(
            f"{P}/orgs/{org['id']}/members/{member_id}/seat", json={"assigned": True}, headers=member
        ).status_code
        == 403
    )
    assert "seat.assign" in actions(org["id"]) and "seat.unassign" in actions(org["id"])


def _user(uid: str) -> User:
    with session_scope() as s:
        u = s.get(User, uid)
        s.expunge(u)
    return u


def test_seats_are_pooled_across_an_owners_orgs(bclient):
    owner_id, owner = login(bclient, "boss@acme.com")
    set_plan(owner_id, "max")
    orgs = [create_org(bclient, owner, f"Org {i}")["id"] for i in range(3)]
    seated: list[str] = []
    codes = []
    for i in range(6):
        oid = orgs[i % 3]
        mid, _ = join(bclient, oid, owner, f"m{i}@acme.com")
        r = bclient.post(f"{P}/orgs/{oid}/members/{mid}/seat", json={"assigned": True}, headers=owner)
        codes.append(r.status_code)
        if r.status_code == 200:
            seated.append(mid)
    # 5 seats = the owner + 4 others, however many orgs the owner creates.
    assert codes == [200, 200, 200, 200, 402, 402]
    r = bclient.get(f"{P}/orgs/{orgs[0]}/members", headers=owner).json()
    assert r["seats"]["used"] == 5 and r["seats"]["total"] == 5
    # A member seated in two of the owner's orgs uses one seat.
    with session_scope() as s:
        s.add(Membership(org_id=orgs[1], user_id=seated[0], role="member", seat_assigned=True, joined_at=utcnow()))
    assert bclient.get(f"{P}/orgs/{orgs[0]}/members", headers=owner).json()["seats"]["used"] == 5
    assert all(teams.effective_tier_for(_user(u)) == "max" for u in seated)

    # Even if extra seat rows exist (e.g. after a downgrade/re-upgrade), only cap-1 get the tier.
    extra, _ = join(bclient, orgs[2], owner, "late@acme.com")
    with session_scope() as s:
        m = s.query(Membership).filter_by(org_id=orgs[2], user_id=extra).one()
        m.seat_assigned, m.seat_assigned_at = True, utcnow()
    assert teams.effective_tier_for(_user(extra)) == "free"

    # The owner's own seat can't be given away, by the owner or by a billing member.
    r = bclient.post(f"{P}/orgs/{orgs[0]}/members/{owner_id}/seat", json={"assigned": False}, headers=owner)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "owner_seat"
    _, billing = join(bclient, orgs[0], owner, "bill@acme.com", role="billing")
    r = bclient.post(f"{P}/orgs/{orgs[0]}/members/{owner_id}/seat", json={"assigned": False}, headers=billing)
    assert r.status_code == 400


def test_pro_owner_cannot_share_their_only_seat(bclient):
    owner_id, owner = login(bclient, "pro@acme.com")
    set_plan(owner_id, "pro")
    org = create_org(bclient, owner)
    friend, _ = join(bclient, org["id"], owner, "friend@acme.com")
    r = bclient.post(f"{P}/orgs/{org['id']}/members/{owner_id}/seat", json={"assigned": False}, headers=owner)
    assert r.status_code == 400
    r = bclient.post(f"{P}/orgs/{org['id']}/members/{friend}/seat", json={"assigned": True}, headers=owner)
    assert r.status_code == 402
    # Even a seat row forced in the DB grants nothing: a 1-seat plan is the owner's alone.
    with session_scope() as s:
        m = s.query(Membership).filter_by(user_id=friend).one()
        m.seat_assigned, m.seat_assigned_at = True, utcnow()
    assert teams.effective_tier_for(_user(friend)) == "free"


def test_concurrent_accepts_write_one_membership_and_one_audit_row(aclient):
    import threading

    _, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    uid, h = login(aclient, "race@acme.com")
    token = invite(aclient, org["id"], owner, ["race@acme.com"])["results"][0]["link"].rsplit("/", 1)[-1]
    results: list[int] = []

    def go():
        results.append(aclient.post(f"{P}/invitations/accept", json={"token": token}, headers=h).status_code)

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(code == 200 for code in results), results
    assert actions(org["id"]).count("invitation.accept") == 1
    with session_scope() as s:
        assert s.query(Membership).filter_by(org_id=org["id"], user_id=uid).count() == 1


def test_accept_respects_member_limit(aclient, monkeypatch):
    _, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    _, h = login(aclient, "late@acme.com")
    token = invite(aclient, org["id"], owner, ["late@acme.com"])["results"][0]["link"].rsplit("/", 1)[-1]
    monkeypatch.setattr(teams.teams_settings, "max_members", 1)
    r = aclient.post(f"{P}/invitations/accept", json={"token": token}, headers=h)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "org_full"


# ---- audit -----------------------------------------------------------------------------------


def test_audit_filters_and_csv(aclient):
    owner_id, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner, "=Formula Org")
    invite(aclient, org["id"], owner, ["x@acme.com"])
    aclient.patch(f"{P}/orgs/{org['id']}", json={"name": "Renamed"}, headers=owner)
    r = aclient.get(f"{P}/orgs/{org['id']}/audit", headers=owner)
    assert r.status_code == 200
    body = r.json()
    assert [e["action"] for e in body["events"]] == ["org.update", "invitation.create", "org.create"]
    assert body["events"][0]["actor"]["email"] == "o@acme.com" and body["events"][0]["ip"]
    assert "org.create" in body["actions"]

    only = aclient.get(f"{P}/orgs/{org['id']}/audit", params={"action": "invitation.create"}, headers=owner).json()
    assert [e["target"] for e in only["events"]] == ["x@acme.com"]
    pref = aclient.get(f"{P}/orgs/{org['id']}/audit", params={"action": "org."}, headers=owner).json()
    assert len(pref["events"]) == 2
    by_actor = aclient.get(f"{P}/orgs/{org['id']}/audit", params={"actor": "nobody@"}, headers=owner).json()
    assert by_actor["events"] == []
    by_id = aclient.get(f"{P}/orgs/{org['id']}/audit", params={"actor": owner_id}, headers=owner).json()
    assert len(by_id["events"]) == 3
    future = aclient.get(f"{P}/orgs/{org['id']}/audit", params={"since": "2999-01-01"}, headers=owner).json()
    assert future["events"] == []
    assert aclient.get(f"{P}/orgs/{org['id']}/audit", params={"since": "yesterday"}, headers=owner).status_code == 400
    page = aclient.get(f"{P}/orgs/{org['id']}/audit", params={"limit": 2}, headers=owner).json()
    assert len(page["events"]) == 2 and page["next_before"]

    csv_r = aclient.get(f"{P}/orgs/{org['id']}/audit/export", headers=owner)
    assert csv_r.status_code == 200 and csv_r.headers["content-type"].startswith("text/csv")
    text = csv_r.content.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("id,time_utc,actor_id,actor_email,action")
    assert "'=Formula Org" in text  # formula injection neutralized
    assert len(text.strip().splitlines()) == 4


# ---- shared resources ------------------------------------------------------------------------


def test_shared_resources_registry(aclient, monkeypatch):
    # Ownership checks against the owning tables are covered in test_share_only_own_existing_resources.
    monkeypatch.setattr(teams, "_resource_model", lambda kind: None)
    _, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    member_id, member = join(aclient, org["id"], owner, "m@acme.com")
    r = aclient.post(
        f"{P}/orgs/{org['id']}/shared", json={"kind": "stamp", "ref_id": "abc-123", "label": "Approved"}, headers=owner
    )
    assert r.status_code == 201, r.text
    share_id = r.json()["id"]
    # Same ref twice -> same row.
    assert (
        aclient.post(f"{P}/orgs/{org['id']}/shared", json={"kind": "stamp", "ref_id": "abc-123"}, headers=owner).json()[
            "id"
        ]
        == share_id
    )
    assert (
        aclient.post(f"{P}/orgs/{org['id']}/shared", json={"kind": "nope", "ref_id": "x"}, headers=owner).status_code
        == 422
    )
    assert (
        aclient.post(
            f"{P}/orgs/{org['id']}/shared", json={"kind": "stamp", "ref_id": "../etc"}, headers=owner
        ).status_code
        == 422
    )
    # Members can read but not share.
    listing = aclient.get(f"{P}/orgs/{org['id']}/shared", headers=member).json()
    assert [x["ref_id"] for x in listing] == ["abc-123"]
    assert (
        aclient.post(f"{P}/orgs/{org['id']}/shared", json={"kind": "action", "ref_id": "z"}, headers=member).status_code
        == 403
    )

    with session_scope() as s:
        u = s.get(User, member_id)
        refs = teams.shared_refs(s, u, "stamp")
        assert [(x["ref_id"], x["org_name"]) for x in refs] == [("abc-123", "Acme Inc")]
        assert teams.shared_refs(s, u, "template") == []
    assert aclient.delete(f"{P}/orgs/{org['id']}/shared/{share_id}", headers=member).status_code == 403
    assert aclient.delete(f"{P}/orgs/{org['id']}/shared/{share_id}", headers=owner).status_code == 204
    assert "shared.add" in actions(org["id"]) and "shared.remove" in actions(org["id"])


# ---- MFA policy ------------------------------------------------------------------------------


def test_require_mfa_policy(aclient):
    owner_id, owner = login(aclient, "o@acme.com", aal="aal2", amr=["password", "totp"])
    org = create_org(aclient, owner)
    r = aclient.patch(f"{P}/orgs/{org['id']}", json={"settings": {"require_mfa": True}}, headers=owner)
    assert r.status_code == 200 and r.json()["settings"]["require_mfa"] is True
    with session_scope() as s:
        u = s.get(User, owner_id)
        s.expunge(u)
    assert teams.org_requires_mfa(u) is True
    # The same admin at aal1 can't change things any more.
    aal1 = headers_for(owner_id, "o@acme.com")
    r = aclient.patch(f"{P}/orgs/{org['id']}", json={"name": "X"}, headers=aal1)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "mfa_required"
    assert aclient.get(f"{P}/orgs/{org['id']}", headers=aal1).status_code == 200  # reading is fine


# ---- SSO -------------------------------------------------------------------------------------


def test_sso_domain_verification(aclient, monkeypatch):
    _, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    provider = str(uuid.uuid4())
    assert aclient.post(f"{P}/orgs/{org['id']}/sso", json={"domain": "not a domain"}, headers=owner).status_code == 400
    assert (
        aclient.post(
            f"{P}/orgs/{org['id']}/sso", json={"domain": "acme.com", "provider_id": "x"}, headers=owner
        ).status_code
        == 400
    )
    r = aclient.post(f"{P}/orgs/{org['id']}/sso", json={"domain": "ACME.com", "provider_id": provider}, headers=owner)
    assert r.status_code == 200, r.text
    sso = r.json()
    assert sso["domain"] == "acme.com" and sso["verified"] is False
    record = sso["txt_record"]["value"]
    assert record.startswith("folio-verify=") and sso["txt_record"]["name"] == "acme.com"
    assert aclient.get(f"{P}/sso/lookup", params={"email": "x@acme.com"}).json() == {"sso": False, "domain": "acme.com"}

    looked_up: list[str] = []

    def no_record(name):
        looked_up.append(name)
        return ["v=spf1 -all"]

    monkeypatch.setattr(teams, "_resolve_txt", no_record)
    r = aclient.post(f"{P}/orgs/{org['id']}/sso/verify", headers=owner)
    assert r.status_code == 200 and r.json()["verified"] is False and r.json()["last_error"]
    assert looked_up == ["acme.com"]

    monkeypatch.setattr(teams, "_resolve_txt", lambda name: ["v=spf1 -all", record])
    r = aclient.post(f"{P}/orgs/{org['id']}/sso/verify", headers=owner)
    assert r.status_code == 200 and r.json()["verified"] is True
    assert aclient.get(f"{P}/sso/lookup", params={"email": "Someone@ACME.com"}).json()["sso"] is True
    assert aclient.get(f"{P}/sso/lookup", params={"email": "x@other.com"}).json()["sso"] is False

    # Re-saving the same domain keeps the verification and the token.
    again = aclient.post(
        f"{P}/orgs/{org['id']}/sso", json={"domain": "acme.com", "enforce": True}, headers=owner
    ).json()
    assert again["verified"] is True and again["txt_record"]["value"] == record and again["enforce"] is True

    # Another org can't claim a verified domain.
    _, other = login(aclient, "p@acme.com")
    org2 = create_org(aclient, other, "Rival")
    assert aclient.post(f"{P}/orgs/{org2['id']}/sso", json={"domain": "acme.com"}, headers=other).status_code == 409

    # Enforced SSO: an @acme.com member signed in with a password is sent to SSO; with SAML it works.
    mid, _ = join(aclient, org["id"], owner, "m@acme.com", amr=["sso/saml"])
    r = aclient.get(f"{P}/orgs/{org['id']}/members", headers=headers_for(mid, "m@acme.com"))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "sso_required"
    r = aclient.get(f"{P}/orgs/{org['id']}/members", headers=headers_for(mid, "m@acme.com", amr=["sso/saml"]))
    assert r.status_code == 200

    acts = actions(org["id"])
    assert "sso.configure" in acts and "sso.verify_failed" in acts and "sso.verify" in acts
    assert aclient.delete(f"{P}/orgs/{org['id']}/sso", headers=owner).status_code == 204
    assert aclient.get(f"{P}/sso/lookup", params={"email": "x@acme.com"}).json()["sso"] is False


def test_sso_supabase_provider_check(aclient, monkeypatch):
    _, owner = login(aclient, "o@globex.com")
    org = create_org(aclient, owner)
    pid = str(uuid.uuid4())
    providers: list[dict] = []
    monkeypatch.setattr(teams, "_supabase_providers", lambda: providers)
    r = aclient.post(f"{P}/orgs/{org['id']}/sso", json={"domain": "globex.com"}, headers=owner).json()
    assert r["provider_status"] == "missing" and "supabase sso add" in r["provider_error"]
    record = r["txt_record"]["value"]
    monkeypatch.setattr(teams, "_resolve_txt", lambda name: [record])
    r = aclient.post(f"{P}/orgs/{org['id']}/sso/verify", headers=owner).json()
    assert r["verified"] is True and r["provider_status"] == "missing"
    # Verified domain but no Supabase provider: the login page must not offer SSO.
    assert aclient.get(f"{P}/sso/lookup", params={"email": "a@globex.com"}).json()["sso"] is False

    # A provider id that covers another domain is rejected as missing.
    providers.append({"id": pid, "domains": [{"domain": "other.com"}]})
    r = aclient.post(f"{P}/orgs/{org['id']}/sso", json={"domain": "globex.com", "provider_id": pid}, headers=owner)
    assert r.json()["provider_status"] == "missing"

    # Registered: the id is filled in from Supabase and lookup says yes.
    providers[0]["domains"].append({"domain": "globex.com"})
    r = aclient.post(f"{P}/orgs/{org['id']}/sso", json={"domain": "globex.com"}, headers=owner).json()
    assert r["provider_status"] == "registered" and r["provider_id"] == pid
    assert aclient.get(f"{P}/sso/lookup", params={"email": "a@globex.com"}).json()["sso"] is True


def test_sso_verify_unique_race_is_409(aclient, monkeypatch):
    _, owner = login(aclient, "o@initech.com")
    org = create_org(aclient, owner)
    sso = aclient.post(f"{P}/orgs/{org['id']}/sso", json={"domain": "initech.com"}, headers=owner).json()
    record = sso["txt_record"]["value"]
    monkeypatch.setattr(teams, "_resolve_txt", lambda name: [record])
    # Simulate the other org winning between the pre-check and the commit.
    monkeypatch.setattr(teams, "_verified_elsewhere", lambda db, org_id, domain: False)

    with session_scope() as s:
        rival = Organization(name="Rival", slug="rival-race", owner_user_id=str(uuid.uuid4()), settings={})
        rival.sso_domain = "initech.com"
        s.add(rival)
    r = aclient.post(f"{P}/orgs/{org['id']}/sso/verify", headers=owner)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "domain_taken"


def test_dns_failure_is_reported(aclient, monkeypatch):
    _, owner = login(aclient, "o@corp.com")
    org = create_org(aclient, owner)
    aclient.post(f"{P}/orgs/{org['id']}/sso", json={"domain": "corp.com"}, headers=owner)

    def boom(name):
        raise LookupError("timeout")

    monkeypatch.setattr(teams, "_resolve_txt", boom)
    r = aclient.post(f"{P}/orgs/{org['id']}/sso/verify", headers=owner)
    assert r.status_code == 200 and r.json()["verified"] is False and "timeout" in r.json()["last_error"]


def test_public_lookup_is_rate_limited(aclient, monkeypatch):
    monkeypatch.setattr(teams.teams_settings, "public_rate_per_minute", 3)
    codes = [aclient.get(f"{P}/sso/lookup", params={"email": "a@b.com"}).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_pricing_lists_the_team_workspace_once():
    from app import plans

    bullets = [b for b in plans.FEATURES["max"] if b.lower().startswith("team workspace")]
    assert bullets == ["Team workspace: organizations, roles, invitations and 5 shared seats"]


def test_share_only_own_existing_resources(aclient):
    from app.models.policies import SecurityPolicy

    owner_id, owner = login(aclient, "o@acme.com")
    org = create_org(aclient, owner)
    other_id, _ = login(aclient, "x@other.com")
    with session_scope() as s:
        mine = SecurityPolicy(owner=owner_id, name="Confidential", kind="password")
        theirs = SecurityPolicy(owner=other_id, name="Theirs", kind="password")
        s.add_all([mine, theirs])
        s.flush()
        mine_id, theirs_id = mine.id, theirs.id
    url = f"{P}/orgs/{org['id']}/shared"
    assert aclient.post(url, json={"kind": "policy", "ref_id": "anything"}, headers=owner).status_code == 404
    assert aclient.post(url, json={"kind": "policy", "ref_id": theirs_id}, headers=owner).status_code == 404
    r = aclient.post(url, json={"kind": "policy", "ref_id": mine_id}, headers=owner)
    assert r.status_code == 201 and r.json()["label"] == "Confidential"
    pick = aclient.get(f"{P}/orgs/{org['id']}/shareable", params={"kind": "policy"}, headers=owner).json()
    assert pick["available"] is True
    assert pick["items"] == [{"ref_id": mine_id, "label": "Confidential", "shared": True}]


def test_esign_template_share_and_can_use_shared(aclient):
    from app.models.esign import EsignTemplate

    owner_id, owner = login(aclient, "tpl-owner@acme.com")
    org = create_org(aclient, owner, "Template Co")
    member_id, _member = join(aclient, org["id"], owner, "tpl-member@acme.com")
    outsider_id, _ = login(aclient, "outsider@else.com")
    with session_scope() as s:
        tpl = EsignTemplate(owner=owner_id, name="NDA", doc_id="d" * 32)
        s.add(tpl)
        s.flush()
        tpl_id = tpl.id
        theirs = EsignTemplate(owner=outsider_id, name="Not yours", doc_id="e" * 32)
        s.add(theirs)
        s.flush()
        theirs_id = theirs.id
    assert "esign-template" in teams.SHARE_KINDS
    # Only your own template can be shared.
    r = aclient.post(
        f"{P}/orgs/{org['id']}/shared", json={"kind": "esign-template", "ref_id": theirs_id}, headers=owner
    )
    assert r.status_code == 404
    r = aclient.post(f"{P}/orgs/{org['id']}/shared", json={"kind": "esign-template", "ref_id": tpl_id}, headers=owner)
    assert r.status_code == 201, r.text
    assert r.json()["label"] == "NDA"

    with session_scope() as s:
        refs = teams.shared_refs(s, _user(member_id), "esign-template")
        assert [x["ref_id"] for x in refs] == [tpl_id]
        assert teams.can_use_shared(s, _user(member_id), "esign-template", tpl_id) is not None
        assert teams.can_use_shared(s, _user(outsider_id), "esign-template", tpl_id) is None
        assert teams.can_use_shared(s, _user(member_id), "esign-template", theirs_id) is None
        assert teams.can_use_shared(s, None, "esign-template", tpl_id) is None
        # The template changes hands: the old share no longer grants anything.
        s.get(EsignTemplate, tpl_id).owner = outsider_id
    with session_scope() as s:
        assert teams.can_use_shared(s, _user(member_id), "esign-template", tpl_id) is None
        s.get(EsignTemplate, tpl_id).owner = owner_id
    with session_scope() as s:
        assert teams.can_use_shared(s, _user(member_id), "esign-template", tpl_id) is not None
        s.delete(s.get(EsignTemplate, tpl_id))
    with session_scope() as s:
        assert teams.can_use_shared(s, _user(member_id), "esign-template", tpl_id) is None
