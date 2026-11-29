from __future__ import annotations

from email import message_from_bytes

import pytest

from app import mailer
from app.db import session_scope
from app.tools import notifications as nmod
from app.tools.notifications import notify

from .conftest import signup

P = "/api/notifications"


@pytest.fixture(autouse=True)
def _single_user(monkeypatch):
    """Accounts off (single-user "local" owner) unless a test opts into ``aclient``.

    A developer's backend/.env may enable Supabase; these tests must not depend on it.
    """
    from app.config import settings

    monkeypatch.setattr(settings, "supabase_url", "")


def _clear(client) -> None:
    for n in client.get(P, params={"page_size": 100}).json()["items"]:
        client.delete(f"{P}/{n['id']}")


def test_notify_list_read_delete(client):
    _clear(client)
    with session_scope() as s:
        notify(s, "local", "share", "Ada shared a file", "contract.pdf", "/library", {"doc": "1"})
        notify(s, "local", "esign", "Signed", link="javascript:alert(1)")
        notify(s, "someone-else", "share", "Not yours")
    r = client.get(P)
    assert r.status_code == 200
    body = r.json()
    assert body["unread"] == 2 and body["total"] == 2
    titles = [n["title"] for n in body["items"]]
    assert "Not yours" not in titles
    signed = next(n for n in body["items"] if n["title"] == "Signed")
    assert signed["link"] == ""  # unsafe links are dropped
    shared = next(n for n in body["items"] if n["kind"] == "share")
    assert shared["link"] == "/library" and shared["data"] == {"doc": "1"}

    r = client.post(f"{P}/{shared['id']}/read")
    assert r.status_code == 200 and r.json()["read"] and r.json()["unread"] == 1
    assert client.get(f"{P}/unread-count").json() == {"unread": 1}
    items = client.get(P).json()["items"]
    assert items[0]["id"] == signed["id"]  # unread first
    assert client.get(P, params={"unread_only": True}).json()["total"] == 1

    assert client.post(f"{P}/read-all").status_code == 200
    assert client.get(f"{P}/unread-count").json()["unread"] == 0

    assert client.delete(f"{P}/{signed['id']}").status_code == 200
    assert client.delete(f"{P}/{signed['id']}").status_code == 404
    assert client.post(f"{P}/not-a-uuid/read").status_code == 404


def test_prune_keeps_newest(client, monkeypatch):
    _clear(client)
    monkeypatch.setattr(nmod.notify_settings, "max_per_owner", 3)
    with session_scope() as s:
        for i in range(5):
            notify(s, "local", "info", f"n{i}")
    items = client.get(P).json()["items"]
    assert len(items) == 3


def test_email_digest(aclient, monkeypatch):
    me = signup(aclient, email="grace@example.com", name="Grace")
    uid = me["user"]["id"] if "user" in me and me["user"] else me["id"]
    monkeypatch.setattr(nmod.notify_settings, "email", True)
    monkeypatch.setattr(nmod, "_spawn", nmod._deliver)  # deliver inline instead of on a thread
    before = len(mailer.outbox())
    with session_scope() as s:
        notify(s, uid, "esign", "Please sign <NDA>", "From Ada", "/library")
    after = mailer.outbox()
    assert len(after) == before + 1
    msg = message_from_bytes(after[-1].read_bytes())
    assert msg["To"] == "grace@example.com" and "Please sign" in msg["Subject"]
    assert aclient.get(f"{P}/unread-count").json()["unread"] == 1
    signup(aclient, email="mallory@example.com", name="Mallory")
    assert aclient.get(f"{P}/unread-count").json()["unread"] == 0


def test_requires_login_with_accounts(aclient):
    assert aclient.get(P).status_code == 401


def test_email_is_sent_only_after_commit_and_off_thread(aclient, monkeypatch):
    me = signup(aclient, email="linus@example.com", name="Linus")
    uid = me["user"]["id"] if "user" in me and me["user"] else me["id"]
    monkeypatch.setattr(nmod.notify_settings, "email", True)
    spawned: list[list] = []
    monkeypatch.setattr(nmod, "_spawn", spawned.append)
    before = len(mailer.outbox())

    # rolled back: never mailed
    with pytest.raises(RuntimeError):
        with session_scope() as s:
            notify(s, uid, "share", "Rolled back")
            raise RuntimeError("caller failed")
    assert spawned == [] and len(mailer.outbox()) == before

    # committed: queued during the request, handed to the background sender only after commit
    with session_scope() as s:
        notify(s, uid, "share", "First")
        notify(s, uid, "share", "Second")
        assert spawned == []  # nothing sent inside the caller's transaction
    assert len(spawned) == 1 and [m[2] for m in spawned[0]] == ["First", "Second"]
    assert len(mailer.outbox()) == before
    nmod._deliver(spawned[0])
    assert len(mailer.outbox()) == before + 2


def test_bidi_controls_stripped_from_titles(client):
    _clear(client)
    with session_scope() as s:
        notify(s, "local", "share", "Ada shared evil\u202egpj.pdf", "x\u2066y")
    item = client.get(P).json()["items"][0]
    assert item["title"] == "Ada shared evilgpj.pdf" and item["body"] == "xy"
