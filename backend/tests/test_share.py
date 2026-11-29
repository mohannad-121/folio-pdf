from __future__ import annotations

import email
import uuid
from datetime import timedelta

import pymupdf
import pytest

from app import mailer
from app.db import session_scope, utcnow
from app.models.notifications import Notification
from app.models.share import ShareLink
from app.tools import share as sh
from app.tools.library import service

from .conftest import make_pdf, signup, upload

P = "/api/share"


@pytest.fixture(autouse=True)
def _single_user(monkeypatch):
    """Accounts off (one local owner) unless a test opts into ``aclient``; fresh rate limits."""
    from app.config import settings

    monkeypatch.setattr(settings, "supabase_url", "")
    sh.limiter.reset()
    sh._comment_notified.clear()
    yield
    sh.limiter.reset()


def _pdf(text: str | None = None, pages: int = 2) -> bytes:
    return make_pdf(pages, text=text or f"Shared {uuid.uuid4().hex}")


def _doc(client, data: bytes | None = None, name: str = "contract.pdf") -> dict:
    f = upload(client, data if data is not None else _pdf(), name)
    r = client.post("/api/library/documents/import", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    return r.json()


def _link(client, **body) -> dict:
    if "doc_id" not in body and "file_id" not in body:
        body["doc_id"] = _doc(client)["id"]
    r = client.post(f"{P}/links", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _outbox_since(n: int) -> list[email.message.EmailMessage]:
    msgs = []
    for p in mailer.outbox()[n:]:
        msgs.append(email.message_from_bytes(p.read_bytes(), policy=email.policy.default))
    return msgs


def _guest(client):
    """A cookie-less client sharing the app (cookies would otherwise leak between 'people')."""
    from fastapi.testclient import TestClient

    from app.main import app

    return TestClient(app)


def test_create_from_upload_and_view_current_version(client):
    data = _pdf("Version one")
    f = upload(client, data, "upload.pdf")
    link = _link(client, file_id=f["file_id"], access="comment")
    assert link["url"].endswith("/s/" + link["token"]) and link["status"] == "active"
    assert link["document"]["name"] == "upload.pdf"
    # Sharing the same upload again reuses the imported library document.
    again = _link(client, file_id=f["file_id"])
    assert again["doc_id"] == link["doc_id"]
    assert {x["id"] for x in client.get(f"{P}/links", params={"file_id": f["file_id"]}).json()} >= {
        link["id"],
        again["id"],
    }

    g = _guest(client)
    meta = g.get(f"{P}/public/{link['token']}")
    assert meta.status_code == 200, meta.text
    m = meta.json()
    assert m["name"] == "upload.pdf" and m["page_count"] == 2 and m["comments_enabled"] is True
    assert m["permissions"] == {"download": True, "print": True, "comment": True}

    r = g.get(f"{P}/public/{link['token']}/file")
    assert r.status_code == 200 and r.content == data
    assert r.headers["content-disposition"].startswith("inline")

    # A new library version is what the link serves from now on.
    v2 = _pdf("Version two")
    with session_scope() as s:
        service.add_version(s, "local", link["doc_id"], v2, source="save")
    r = g.get(f"{P}/public/{link['token']}/file", params={"download": 1})
    assert r.status_code == 200 and r.content == v2
    assert r.headers["content-disposition"].startswith("attachment")
    png = g.get(f"{P}/public/{link['token']}/pages/1/render", params={"width": 500})
    assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert g.get(f"{P}/public/{link['token']}/pages/9/render").status_code == 404


def test_no_download_mode(client):
    link = _link(client, allow_download=False, allow_print=False)
    g = _guest(client)
    r = g.get(f"{P}/public/{link['token']}/file")
    assert r.status_code == 200 and r.headers["x-folio-download"] == "denied"
    assert r.headers["content-disposition"].startswith("inline")
    assert g.get(f"{P}/public/{link['token']}/file", params={"download": 1}).status_code == 403
    assert g.post(f"{P}/public/{link['token']}/events", json={"kind": "printed"}).status_code == 403
    meta = g.get(f"{P}/public/{link['token']}").json()
    assert meta["permissions"]["download"] is False and meta["comments_enabled"] is False
    r = g.post(f"{P}/public/{link['token']}/comments", json={"type": "note", "point": [10, 10], "contents": "x"})
    assert r.status_code == 403


def test_revoke_and_expire(client):
    link = _link(client)
    g = _guest(client)
    assert g.get(f"{P}/public/{link['token']}").status_code == 200
    assert client.delete(f"{P}/links/{link['id']}").status_code == 200
    r = g.get(f"{P}/public/{link['token']}")
    assert r.status_code == 410 and r.json()["detail"]["code"] == "revoked"
    assert client.get(f"{P}/links/{link['id']}").json()["status"] == "revoked"

    past = (utcnow() - timedelta(days=1)).isoformat()
    assert client.post(f"{P}/links", json={"doc_id": link["doc_id"], "expires_at": past}).status_code == 400
    soon = _link(client, doc_id=link["doc_id"], expires_at=(utcnow() + timedelta(days=1)).isoformat() + "Z")
    assert g.get(f"{P}/public/{soon['token']}").status_code == 200
    with session_scope() as s:
        s.get(ShareLink, soon["id"]).expires_at = utcnow() - timedelta(minutes=1)
    r = g.get(f"{P}/public/{soon['token']}")
    assert r.status_code == 410 and r.json()["detail"]["code"] == "expired"
    assert g.get(f"{P}/public/not-a-real-token-at-all-xxxx").status_code == 404
    assert g.get(f"{P}/public/bad").status_code == 404


def test_password_unlock_and_lockout(client):
    link = _link(client, password="s3cret-pass")
    assert link["has_password"] is True
    g = _guest(client)
    r = g.get(f"{P}/public/{link['token']}")
    assert r.status_code == 401 and r.json()["detail"]["code"] == "password_required"
    assert "name" not in r.json()["detail"]
    # Header path
    assert g.get(f"{P}/public/{link['token']}", headers={"X-Share-Password": "s3cret-pass"}).status_code == 200
    # Unlock -> session cookie and body session
    r = g.post(f"{P}/public/{link['token']}/unlock", json={"password": "s3cret-pass"})
    assert r.status_code == 200, r.text
    session = r.json()["session"]
    assert g.get(f"{P}/public/{link['token']}").status_code == 200  # cookie
    other = _guest(client)
    assert other.get(f"{P}/public/{link['token']}/file", headers={"X-Share-Session": session}).status_code == 200
    assert other.get(f"{P}/public/{link['token']}/file", headers={"X-Share-Session": session + "x"}).status_code == 401

    # Changing the password ends existing sessions.
    client.patch(f"{P}/links/{link['id']}", json={"password": "another-pass"})
    assert other.get(f"{P}/public/{link['token']}", headers={"X-Share-Session": session}).status_code == 401

    bad = _guest(client)
    for i in range(10):
        r = bad.post(f"{P}/public/{link['token']}/unlock", json={"password": f"wrong-{i}"})
        assert r.status_code in (401, 423), r.text
    assert r.status_code == 423
    r = bad.post(f"{P}/public/{link['token']}/unlock", json={"password": "another-pass"})
    assert r.status_code == 423 and r.json()["detail"]["code"] == "locked"
    # Removing the password (owner) clears the lock.
    client.patch(f"{P}/links/{link['id']}", json={"password": None})
    assert bad.get(f"{P}/public/{link['token']}").status_code == 200


def test_invited_only_requires_invite_token_and_emails(client):
    n = len(mailer.outbox())
    link = _link(
        client,
        audience="invited-only",
        access="comment",
        invitees=["Bob@Example.com", "carol@example.com", "bob@example.com"],
        message="Please check section 2",
        due_date=(utcnow() + timedelta(days=3)).isoformat(),
    )
    assert [i["email"] for i in link["invites"]] == ["bob@example.com", "carol@example.com"]
    assert all(not i["delivered"] for i in link["invitations"])  # no SMTP: outbox only
    msgs = _outbox_since(n)
    assert len(msgs) == 2
    bob = next(i for i in link["invites"] if i["email"] == "bob@example.com")
    bob_token = bob["url"].rsplit("/", 1)[1]
    body = next(m for m in msgs if "bob@example.com" in m["To"]).get_body(("plain",)).get_content()
    assert bob_token in body and "Please check section 2" in body

    g = _guest(client)
    r = g.get(f"{P}/public/{link['token']}")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "invite_required"
    m = g.get(f"{P}/public/{bob_token}").json()
    assert m["identity"] == {"email": "bob@example.com", "locked": True}

    # Reminders go to pending reviewers only.
    n = len(mailer.outbox())
    r = client.post(f"{P}/links/{link['id']}/remind", json={"message": "Friendly nudge"})
    assert r.status_code == 200 and r.json()["sent"] == 2
    assert len(_outbox_since(n)) == 2
    assert client.post(f"{P}/links/{link['id']}/remind").json()["sent"] == 0  # cooldown

    # Removing an invitee kills their personal token.
    client.patch(
        f"{P}/links/{link['id']}", json={"remove_invitees": ["bob@example.com"], "add_invitees": ["dan@example.com"]}
    )
    r = g.get(f"{P}/public/{bob_token}")
    assert r.status_code == 410
    emails = [i["email"] for i in client.get(f"{P}/links/{link['id']}").json()["invites"]]
    assert emails == ["carol@example.com", "dan@example.com"]


def test_review_comments_merge_activity_notifications(client):
    data = _pdf("Review me")
    doc = _doc(client, data, "review.pdf")
    link = _link(client, doc_id=doc["id"], access="comment", invitees=["rev@example.com"])
    token = link["invites"][0]["url"].rsplit("/", 1)[1]
    with session_scope() as s:
        before = s.query(Notification).filter(Notification.owner == "local").count()

    g = _guest(client)
    assert g.get(f"{P}/public/{token}").status_code == 200
    # No identity yet
    r = g.post(f"{P}/public/{token}/comments", json={"type": "note", "point": [100, 100], "contents": "Hi"})
    assert r.status_code == 401 and r.json()["detail"]["code"] == "identity_required"
    r = g.post(f"{P}/public/{token}/reviewers/me", json={"name": "Rev", "email": "someone-else@example.com"})
    assert r.status_code == 200
    assert r.json()["reviewer"]["email"] == "rev@example.com"  # invite email wins
    rtoken = r.json()["reviewer_token"]

    note = g.post(
        f"{P}/public/{token}/comments", json={"page": 1, "type": "note", "point": [100, 100], "contents": "Typo here"}
    )
    assert note.status_code == 200, note.text
    note = note.json()
    assert note["mine"] is True and note["author"] == "Rev"
    hl = g.post(
        f"{P}/public/{token}/comments",
        json={"page": 1, "type": "highlight", "rect": [70, 105, 400, 125], "contents": "Rephrase", "color": "#22c55e"},
    ).json()
    assert hl["geometry"]["quads"] and "quick" in hl["geometry"].get("text", "")
    ink = g.post(
        f"{P}/public/{token}/comments",
        json={"page": 2, "type": "ink", "ink": [[[50, 50], [80, 90], [120, 60]]], "color": "#ef4444"},
    ).json()
    ft = g.post(
        f"{P}/public/{token}/comments",
        json={"page": 2, "type": "freetext", "rect": [60, 200, 260, 240], "contents": "Boxed"},
    ).json()
    assert (
        g.post(
            f"{P}/public/{token}/comments", json={"page": 1, "type": "note", "point": [9999, 1], "contents": "x"}
        ).status_code
        == 400
    )

    # A second guest (anyone-with-link would be blocked: invited-only) replies through another invite.
    client.patch(f"{P}/links/{link['id']}", json={"add_invitees": ["two@example.com"]})
    two_url = next(
        i["url"] for i in client.get(f"{P}/links/{link['id']}").json()["invites"] if i["email"] == "two@example.com"
    )
    two_token = two_url.rsplit("/", 1)[1]
    g2 = _guest(client)
    reply = g2.post(
        f"{P}/public/{two_token}/comments",
        json={"parent_id": note["id"], "contents": "Agreed", "name": "Second", "email": "x@example.com"},
    )
    assert reply.status_code == 200, reply.text
    reply = reply.json()
    assert reply["parent_id"] == note["id"] and reply["reviewer_token"]
    # Not your comment
    assert g2.patch(f"{P}/public/{two_token}/comments/{note['id']}", json={"contents": "hacked"}).status_code == 403
    assert g2.delete(f"{P}/public/{two_token}/comments/{note['id']}").status_code == 403
    # Own edit via header token (no cookie)
    g3 = _guest(client)
    r = g3.patch(
        f"{P}/public/{token}/comments/{hl['id']}",
        json={"contents": "Rephrase this"},
        headers={"X-Share-Reviewer": rtoken},
    )
    assert r.status_code == 200 and r.json()["contents"] == "Rephrase this"
    tmp = g.post(
        f"{P}/public/{token}/comments", json={"page": 1, "type": "note", "point": [10, 10], "contents": "gone"}
    ).json()
    assert g.delete(f"{P}/public/{token}/comments/{tmp['id']}").status_code == 200

    listed = g.get(f"{P}/public/{token}/comments").json()
    ids = {c["id"] for c in listed["comments"]}
    assert {note["id"], hl["id"], ink["id"], ft["id"], reply["id"]} == ids
    assert all("email" not in c for c in listed["comments"])
    since = g.get(f"{P}/public/{token}/comments", params={"since": listed["server_time"]}).json()
    assert all(c["id"] in ids or c["deleted"] for c in since["comments"])

    # Owner resolves, sees emails, completes, merges.
    owner_view = client.get(f"{P}/links/{link['id']}/comments").json()["comments"]
    assert {c["email"] for c in owner_view} == {"rev@example.com", "two@example.com"}
    assert client.post(f"{P}/links/{link['id']}/comments/{note['id']}/resolve").json()["resolved"] is True
    assert g.post(f"{P}/public/{token}/reviewers/me/complete").json()["completed"] is True

    r = client.post(f"{P}/links/{link['id']}/merge")
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["merged"] == 5 and res["version"] == 2
    with session_scope() as s:
        d = service.get_document(s, "local", doc["id"])
        path = service.document_path(d)
    with pymupdf.open(path) as pdf:
        annots = []
        for page in pdf:
            for a in page.annots():
                annots.append(
                    {
                        "type": a.type[1],
                        "title": a.info.get("title"),
                        "content": a.info.get("content"),
                        "irt": pdf.xref_get_key(a.xref, "IRT")[0] == "xref",
                        "rt": pdf.xref_get_key(a.xref, "RT")[1],
                        "state": pdf.xref_get_key(a.xref, "State")[0] == "string",
                    }
                )
    assert {"Text", "Highlight", "Ink", "FreeText"} <= {a["type"] for a in annots}
    assert {"Rev", "Second"} <= {a["title"] for a in annots}
    replies = [a for a in annots if a["irt"] and a["rt"] == "/R"]
    states = [a for a in annots if a["irt"] and a["state"]]
    assert len(replies) == 1 and replies[0]["content"] == "Agreed"
    assert len(states) == 1
    # A second merge has nothing new.
    assert client.post(f"{P}/links/{link['id']}/merge").status_code == 409
    # The public link serves the merged version now.
    with open(path, "rb") as fh:
        assert g.get(f"{P}/public/{token}/file").content == fh.read()

    act = client.get(f"{P}/links/{link['id']}/activity").json()
    kinds = [e["kind"] for e in act["events"]]
    for k in ("shared", "opened", "commented", "completed", "merged"):
        assert k in kinds
    people = {p["email"]: p for p in act["reviewers"]}
    assert people["rev@example.com"]["status"] == "completed"
    assert people["two@example.com"]["status"] == "commented"
    stats = act["link"]["stats"]
    assert stats["comments"] == 5 and stats["completed"] == 1

    with session_scope() as s:
        rows = s.query(Notification).filter(Notification.owner == "local").order_by(Notification.created).all()
        new = [n.kind for n in rows][before:]
    assert "share.opened" in new and "share.comment" in new and "share.completed" in new


def test_owner_reply_and_qr(client):
    link = _link(client, access="comment")
    g = _guest(client)
    c = g.post(
        f"{P}/public/{link['token']}/comments",
        json={"type": "note", "point": [30, 30], "contents": "Q?", "name": "Guest", "email": "guest@example.com"},
    ).json()
    r = client.post(f"{P}/links/{link['id']}/comments", json={"parent_id": c["id"], "contents": "Answer"})
    assert r.status_code == 200 and r.json()["is_owner"] is True
    listed = g.get(f"{P}/public/{link['token']}/comments").json()["comments"]
    assert any(x["is_owner"] and x["parent_id"] == c["id"] for x in listed)
    qr = client.get(f"{P}/links/{link['id']}/qr.svg")
    assert qr.status_code == 200 and qr.headers["content-type"].startswith("image/svg+xml") and b"<svg" in qr.content


def test_owner_scoping(aclient):
    signup(aclient, "owner1@example.com", "Owner One")
    doc = _doc(aclient)
    link = _link(aclient, doc_id=doc["id"], invitees=["friend@example.com"])
    assert link["invites"][0]["email"] == "friend@example.com"
    lid = link["id"]
    signup(aclient, "intruder@example.com", "Intruder")
    assert aclient.get(f"{P}/links/{lid}").status_code == 404
    assert aclient.delete(f"{P}/links/{lid}").status_code == 404
    assert aclient.post(f"{P}/links/{lid}/merge").status_code == 404
    assert aclient.post(f"{P}/links", json={"doc_id": doc["id"]}).status_code == 404
    assert aclient.get(f"{P}/links").json() == []
    # Shared with me: the invited account sees it
    signup(aclient, "friend@example.com", "Friend")
    swm = aclient.get(f"{P}/shared-with-me").json()
    assert [x["link_id"] for x in swm] == [lid] and swm[0]["owner_name"] == "Owner One"
    aclient.headers.pop("Authorization", None)
    assert aclient.get(f"{P}/shared-with-me").status_code == 401
    assert aclient.post(f"{P}/links", json={"doc_id": doc["id"]}).status_code == 401


def test_signed_in_audience(aclient):
    signup(aclient, "own@example.com", "Own")
    link = _link(aclient, audience="signed-in")
    aclient.headers.pop("Authorization", None)
    r = aclient.get(f"{P}/public/{link['token']}")
    assert r.status_code == 401 and r.json()["detail"]["code"] == "login_required"
    signup(aclient, "viewer@example.com", "Viewer")
    assert aclient.get(f"{P}/public/{link['token']}").status_code == 200
    swm = aclient.get(f"{P}/shared-with-me").json()
    assert [x["link_id"] for x in swm] == [link["id"]]


def test_rate_limit(client, monkeypatch):
    link = _link(client)
    monkeypatch.setattr(sh.share_settings, "rate_burst", 5)
    monkeypatch.setattr(sh.share_settings, "rate_per_second", 0.01)
    g = _guest(client)
    codes = [g.get(f"{P}/public/{link['token']}").status_code for _ in range(7)]
    assert codes[:5] == [200] * 5 and codes[-1] == 429


def test_password_hashing_roundtrip():
    h = sh.hash_password("hunter22")
    assert h.startswith("scrypt$") and sh.verify_password("hunter22", h)
    assert (
        not sh.verify_password("hunter23", h)
        and not sh.verify_password("x", None)
        and not sh.verify_password("x", "junk")
    )


def test_validation(client):
    doc = _doc(client)
    assert client.post(f"{P}/links", json={}).status_code == 400
    assert client.post(f"{P}/links", json={"doc_id": doc["id"], "invitees": ["not-an-email"]}).status_code == 400
    assert client.post(f"{P}/links", json={"doc_id": doc["id"], "password": "ab"}).status_code == 400
    assert client.post(f"{P}/links", json={"doc_id": doc["id"], "access": "own"}).status_code == 422
    f = upload(client, b"hello world", "notes.txt", "text/plain")
    assert client.post(f"{P}/links", json={"file_id": f["file_id"]}).status_code == 415


def test_guest_cannot_impersonate_invitee(client):
    link = _link(client, access="comment", invitees=["alice@example.com"])
    inv = link["invites"][0]
    g = _guest(client)
    r = g.post(f"{P}/public/{link['token']}/reviewers/me", json={"name": "Alice", "email": "alice@example.com"})
    assert r.status_code == 200 and r.json()["reviewer"]["verified"] is False
    r = g.post(f"{P}/public/{link['token']}/comments", json={"type": "note", "point": [50, 50], "contents": "Fake"})
    assert r.status_code == 200
    assert g.post(f"{P}/public/{link['token']}/reviewers/me/complete").status_code == 200

    act = client.get(f"{P}/links/{link['id']}/activity").json()
    invited = next(p for p in act["reviewers"] if p["invited"])
    assert invited["invite_id"] == inv["id"] and invited["status"] == "invited" and invited["comments"] == 0
    fake = next(p for p in act["reviewers"] if not p["invited"])
    assert fake["email"] == "alice@example.com" and fake["verified"] is False and fake["status"] == "completed"
    assert client.get(f"{P}/links/{link['id']}").json()["invites"][0]["status"] == "invited"
    assert client.get(f"{P}/links/{link['id']}/comments").json()["comments"][0]["verified"] is False

    # The real Alice (personal invite token) is verified and owns the invite row.
    a = _guest(client)
    tok = inv["url"].rsplit("/", 1)[1]
    r = a.post(f"{P}/public/{tok}/reviewers/me", json={"name": "Alice", "email": "x@example.com"})
    assert r.json()["reviewer"]["verified"] is True and r.json()["reviewer"]["email"] == "alice@example.com"
    a.post(f"{P}/public/{tok}/comments", json={"type": "note", "point": [60, 60], "contents": "Real"})
    act = client.get(f"{P}/links/{link['id']}/activity").json()
    invited = next(p for p in act["reviewers"] if p["invited"])
    assert invited["status"] == "commented" and invited["comments"] == 1 and invited["verified"] is True
    assert client.get(f"{P}/links/{link['id']}").json()["invites"][0]["status"] == "commented"


def test_complete_is_idempotent_and_merge_serialised(client):
    import threading

    from fastapi.testclient import TestClient

    from app.main import app

    link = _link(client, access="comment", invitees=["rev@example.com"])
    tok = link["invites"][0]["url"].rsplit("/", 1)[1]
    g = _guest(client)
    rtok = g.post(f"{P}/public/{tok}/reviewers/me", json={"name": "Rev", "email": "rev@example.com"}).json()[
        "reviewer_token"
    ]
    for i in range(3):
        g.post(f"{P}/public/{tok}/comments", json={"type": "note", "point": [40 + i * 30, 50], "contents": f"c{i}"})

    def run(fn, n):
        out: list[int] = []
        ts = [threading.Thread(target=lambda: out.append(fn())) for _ in range(n)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        return out

    def complete():
        with TestClient(app) as c:
            return c.post(f"{P}/public/{tok}/reviewers/me/complete", headers={"X-Share-Reviewer": rtok}).status_code

    assert run(complete, 3) == [200, 200, 200]
    events = client.get(f"{P}/links/{link['id']}/activity").json()["events"]
    assert sum(1 for e in events if e["kind"] == "completed") == 1

    cookies = dict(client.cookies)

    def merge():
        with TestClient(app, cookies=cookies) as c:
            return c.post(f"{P}/links/{link['id']}/merge", json={}).status_code

    codes = sorted(run(merge, 2))
    assert codes == [200, 409], codes
    docs = client.get(f"/api/library/documents/{link['doc_id']}").json()
    assert docs["current_version"] == 2


def test_limits_due_date_and_single_user_owner(client):
    link = _link(client, access="comment", password="secret1")
    g = _guest(client)
    tok = link["token"]
    sess = g.post(f"{P}/public/{tok}/unlock", json={"password": "secret1"}).json()["session"]
    h = {"X-Share-Session": sess}
    g.post(f"{P}/public/{tok}/reviewers/me", json={"name": "G", "email": "g@example.com"}, headers=h)
    big = [[[10 + (j % 400), 10 + (j % 500)] for j in range(5000)] for _ in range(5)]
    r = g.post(f"{P}/public/{tok}/comments", json={"type": "ink", "ink": big}, headers=h)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_geometry"

    doc_id = link["doc_id"]
    past = "2000-01-01T00:00:00Z"
    r = client.post(f"{P}/links", json={"doc_id": doc_id, "due_date": past})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_date"
    assert client.patch(f"{P}/links/{link['id']}", json={"due_date": past}).status_code == 400

    # Single-user mode: the owner's browser (marker cookie from the owner pages) skips the
    # password and is not logged as a visitor; a guest without the cookie still needs it.
    with session_scope() as s:
        before = s.query(Notification).filter(Notification.kind == "share.opened").count()
    m = client.get(f"{P}/public/{tok}")
    assert m.status_code == 200 and m.json()["is_owner"] is True
    assert _guest(client).get(f"{P}/public/{tok}").status_code == 401
    with session_scope() as s:
        assert s.query(Notification).filter(Notification.kind == "share.opened").count() == before
    assert not [e for e in client.get(f"{P}/links/{link['id']}/activity").json()["events"] if e["kind"] == "opened"]
    forged = _guest(client)
    forged.cookies.set("folio_share_owner", "0" * 64)
    assert forged.get(f"{P}/public/{tok}").status_code == 401


def test_public_comments_expose_merged_version(client):
    link = _link(client, access="comment")
    g = _guest(client)
    tok = link["token"]
    g.post(f"{P}/public/{tok}/reviewers/me", json={"name": "G", "email": "g@example.com"})
    g.post(f"{P}/public/{tok}/comments", json={"type": "note", "point": [50, 50], "contents": "n"})
    assert g.get(f"{P}/public/{tok}/comments").json()["comments"][0]["merged_version"] is None
    v = client.post(f"{P}/links/{link['id']}/merge", json={}).json()["version"]
    assert g.get(f"{P}/public/{tok}/comments").json()["comments"][0]["merged_version"] == v


def test_open_copy_marks_share_origin_for_protected_view(client):
    data = _pdf("Open in Folio")
    link = _link(client, doc_id=_doc(client, data)["id"])
    g = _guest(client)
    r = g.post(f"{P}/public/{link['token']}/open")
    assert r.status_code == 200, r.text
    f = r.json()["file"]
    assert r.json()["origin"] == "share"
    assert g.get(f["download_url"]).content == data
    d = g.get(f"/api/files/{f['file_id']}/active-content").json()
    assert d["origin"]["origin"] == "share"

    locked = _link(client, allow_download=False)
    assert g.post(f"{P}/public/{locked['token']}/open").status_code == 403
    assert g.post(f"{P}/public/{'x' * 40}/open").status_code in (404, 410)
