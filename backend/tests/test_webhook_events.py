"""Owner-level webhook events fired by share links and e-sign status changes."""

from __future__ import annotations

import uuid

import pytest

from app.tools import share as sh
from app.tools import webhooks

from .conftest import make_pdf, upload


@pytest.fixture
def events(monkeypatch):
    """Capture every webhooks.emit call instead of delivering it."""
    from app.config import settings

    monkeypatch.setattr(settings, "supabase_url", "")
    sh.limiter.reset()
    got: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(webhooks, "emit", lambda owner, event, data: got.append((owner, event, data)))
    yield got
    sh.limiter.reset()


def _guest():
    from fastapi.testclient import TestClient

    from app.main import app

    return TestClient(app)


def test_share_link_lifecycle_emits_events(client, events):
    f = upload(client, make_pdf(2, text=f"Hook {uuid.uuid4().hex}"), "hook.pdf")
    doc = client.post("/api/library/documents/import", json={"file_id": f["file_id"]}).json()
    r = client.post("/api/share/links", json={"doc_id": doc["id"], "access": "comment"})
    assert r.status_code == 200, r.text
    link = r.json()
    assert ("local", "share.link.created") in [(o, e) for o, e, _ in events]

    g = _guest()
    assert g.get(f"/api/share/public/{link['token']}").status_code == 200
    viewed = [d for o, e, d in events if e == "share.viewed"]
    assert viewed and viewed[0]["link_id"] == link["id"] and viewed[0]["document"]["id"] == doc["id"]

    assert g.get(f"/api/share/public/{link['token']}/file", params={"download": 1}).status_code == 200
    assert any(e == "share.downloaded" for _, e, _ in events)

    r = g.post(
        f"/api/share/public/{link['token']}/comments",
        json={"page": 1, "type": "note", "point": [50, 50], "contents": "Looks good", "name": "Ann", "email": "a@x.io"},
    )
    assert r.status_code == 200, r.text
    commented = [d for _, e, d in events if e == "share.commented"]
    assert commented and commented[0]["author"] == "Ann" and commented[0]["page"] == 1

    assert client.delete(f"/api/share/links/{link['id']}").status_code == 200
    assert any(e == "share.link.revoked" for _, e, _ in events)


def test_esign_owner_event_mapping(monkeypatch):
    from app.esign import flow

    got: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(webhooks, "emit", lambda owner, event, data: got.append((owner, event, data)))

    class Ag:
        id = "ag1"
        name = "NDA"
        status = "out_for_signature"
        owner = "local"
        callback_url = None

    flow.webhook(Ag(), "sent")
    flow.webhook(Ag(), "participant.signed", {"email": "s@x.io", "name": "Sam", "role": "signer"})
    flow.webhook(Ag(), "cancelled", {"reason": "typo"})
    flow.webhook(Ag(), "participant.delegated", {"from": "a", "to": "b"})
    names = [e for _, e, _ in got]
    assert names == ["esign.envelope.sent", "esign.recipient.signed", "esign.envelope.voided"]
    assert got[1][2]["recipient"] == {"email": "s@x.io", "name": "Sam", "role": "signer"}
    assert all(n in webhooks.EVENTS for n in names)
