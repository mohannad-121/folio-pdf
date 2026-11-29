from __future__ import annotations

import base64
import io
import re
from datetime import timedelta
from email import message_from_bytes as _mfb
from email import policy

import pymupdf
import pytest

from app import mailer
from app.db import session_scope, utcnow
from app.esign import core, flow
from app.models.esign import EsignAgreement, EsignAuditEntry, EsignParticipant

from .conftest import make_pdf, set_plan, signup, upload

P = "/api/esign"


def message_from_bytes(b):
    return _mfb(b, policy=policy.default)


@pytest.fixture(autouse=True)
def _single_user(monkeypatch):
    """Accounts off (one local owner) unless a test opts into the billing fixtures."""
    from app.config import settings

    monkeypatch.setattr(settings, "supabase_url", "")
    monkeypatch.setattr(core.esign_settings, "otp_resend_seconds", 0)
    monkeypatch.setattr(flow, "_spawn_webhook", lambda url, body, secret: None)
    for lim in (core.public_limiter, core.auth_limiter, core.otp_limiter):
        lim.reset()


# ---- helpers ------------------------------------------------------------------------------------


def _text_of(path) -> tuple[str, str]:
    msg = message_from_bytes(path.read_bytes())
    body = ""
    for part in msg.walk():
        if part.get_content_type() == "text/plain":
            body += part.get_content()
    return msg["To"], body


def mails_to(addr: str, since: int = 0) -> list[tuple[object, str]]:
    out = []
    for p in mailer.outbox()[since:]:
        to, body = _text_of(p)
        if addr in (to or ""):
            out.append((message_from_bytes(p.read_bytes()), body))
    return out


def mark() -> int:
    return len(mailer.outbox())


def link_token(body: str) -> str:
    m = re.search(r"/sign/([A-Za-z0-9_-]{20,})", body)
    assert m, body
    return m.group(1)


def token_for(agreement_id: str, email: str) -> str:
    with session_scope() as s:
        p = (
            s.query(EsignParticipant)
            .filter(EsignParticipant.agreement_id == agreement_id, EsignParticipant.email == email)
            .order_by(EsignParticipant.position.desc())
            .first()
        )
        return core.participant_token(p.id, p.token_nonce)


def png_data_url() -> str:
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (300, 100), (0, 0, 0, 0))
    ImageDraw.Draw(img).line([(10, 80), (120, 20), (290, 70)], fill=(0, 0, 0, 255), width=6)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def new_pdf(client, text: str = "Contract") -> str:
    return upload(client, make_pdf(2, text), f"{text}.pdf")["file_id"]


def two_signers(client, *, routing="sequential", auth1="email_otp", send=True, **extra) -> dict:
    body = {
        "name": "Service agreement",
        "file_id": new_pdf(client),
        "message": "Please sign",
        "routing": routing,
        "participants": [
            {"email": "ada@example.com", "name": "Ada Lovelace", "role": "signer", "auth_method": auth1},
            {"email": "bob@example.com", "name": "Bob Builder", "role": "signer"},
        ],
        "fields": [
            {"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]},
            {"participant": 0, "type": "full_name", "page": 1, "rect": [72, 660, 300, 680]},
            {"participant": 1, "type": "signature", "page": 2, "rect": [72, 600, 272, 650]},
            {"participant": 1, "type": "date_signed", "page": 2, "rect": [300, 620, 420, 640]},
            {"participant": 1, "type": "checkbox", "page": 2, "rect": [72, 700, 86, 714], "required": False},
        ],
        "send": send,
        **extra,
    }
    r = client.post(f"{P}/agreements", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def sign_as(client, token: str, values: dict, headers: dict | None = None) -> dict:
    h = headers or {}
    assert client.post(f"{P}/sign/{token}/consent", headers=h).status_code == 200
    view = client.get(f"{P}/sign/{token}", headers=h).json()
    by_type = {f["type"]: f["id"] for f in view["fields"]}
    payload = {by_type[k]: v for k, v in values.items()}
    r = client.post(f"{P}/sign/{token}/fields", json={"values": payload}, headers=h)
    assert r.status_code == 200, r.text
    r = client.post(f"{P}/sign/{token}/submit", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def otp_session(client, token: str, email: str) -> dict:
    start = mark()
    r = client.post(f"{P}/sign/{token}/otp")
    assert r.status_code == 200, r.text
    _msg, body = mails_to(email, start)[-1]
    code = re.search(r"\b(\d{6})\b", body).group(1)
    wrong = "000000" if code != "000000" else "111111"
    bad = client.post(f"{P}/sign/{token}/verify", json={"code": wrong})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "wrong_code"
    r = client.post(f"{P}/sign/{token}/verify", json={"code": code})
    assert r.status_code == 200, r.text
    return {"X-Esign-Session": r.json()["session"]}


# ---- the full sequential flow ----------------------------------------------------------------------


def test_sequential_two_signers_full_flow(client):
    start = mark()
    ag = two_signers(client)
    aid = ag["id"]
    assert ag["status"] == "out_for_signature"
    assert [p["status"] for p in ag["participants"]] == ["notified", "waiting"]
    invites = mails_to("ada@example.com", start)
    assert len(invites) == 1 and not mails_to("bob@example.com", start)
    ada = link_token(invites[0][1])
    assert ada == token_for(aid, "ada@example.com")

    # Bob's turn has not come yet
    bob_early = token_for(aid, "bob@example.com")
    r = client.get(f"{P}/sign/{bob_early}")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_your_turn"
    assert client.post(f"{P}/sign/{bob_early}/submit").status_code == 409

    # Ada must verify with an emailed one-time code
    r = client.get(f"{P}/sign/{ada}")
    assert r.status_code == 200 and r.json()["auth_required"] and r.json()["auth_method"] == "email_otp"
    assert client.get(f"{P}/sign/{ada}/pages/1").status_code == 401
    h = otp_session(client, ada, "ada@example.com")
    view = client.get(f"{P}/sign/{ada}", headers=h).json()
    assert view["auth_required"] is False and len(view["fields"]) == 2 and view["consent_text"]
    assert client.get(f"{P}/sign/{ada}/pages/1", headers=h).headers["content-type"] == "image/png"
    # values need consent first
    sig_id = next(f["id"] for f in view["fields"] if f["type"] == "signature")
    r = client.post(f"{P}/sign/{ada}/fields", json={"values": {sig_id: {"method": "type", "text": "Ada"}}}, headers=h)
    assert r.status_code == 409
    # submitting without the required signature fails
    client.post(f"{P}/sign/{ada}/consent", headers=h)
    r = client.post(f"{P}/sign/{ada}/submit", headers=h)
    assert r.status_code == 422 and sig_id in r.json()["detail"]["missing"]
    mid = mark()
    res = sign_as(
        client, ada, {"signature": {"method": "type", "text": "Ada Lovelace"}, "full_name": "Ada Lovelace"}, h
    )
    assert res["status"] == "signed" and res["agreement_status"] == "out_for_signature"

    bob_mail = mails_to("bob@example.com", mid)
    assert len(bob_mail) == 1
    bob = link_token(bob_mail[0][1])
    assert bob == bob_early
    view = client.get(f"{P}/sign/{bob}").json()
    assert view["auth_required"] is False
    assert {o["type"] for o in view["others"]} >= {"signature", "full_name"}  # Ada's finished values, read-only
    other_sig = next(o for o in view["others"] if o["type"] == "signature")
    assert client.get(other_sig["value"]["image_url"]).headers["content-type"] == "image/png"
    end = mark()
    res = sign_as(client, bob, {"signature": {"method": "draw", "data_url": png_data_url()}, "checkbox": True})
    assert res["agreement_status"] == "completed" and res["download_available"]

    detail = client.get(f"{P}/agreements/{aid}").json()
    assert detail["status"] == "completed" and detail["final_doc_id"] and detail["audit_doc_id"]
    assert detail["audit_chain"]["valid"] is True
    events = [e["event"] for e in detail["audit"]]
    for ev in (
        "created",
        "sent",
        "notified",
        "otp_sent",
        "authenticated",
        "viewed",
        "consented",
        "signed",
        "completed",
    ):
        assert ev in events
    assert "not applied" in detail["seal_status"]

    signed = client.get(f"{P}/agreements/{aid}/download", params={"which": "signed"})
    assert signed.status_code == 200
    doc = pymupdf.open(stream=signed.content, filetype="pdf")
    assert "Ada Lovelace" in doc[0].get_text()
    assert doc[0].get_images() and doc[1].get_images()  # typed + drawn signature images
    assert re.search(r"\d{4}-\d{2}-\d{2}", doc[1].get_text())  # date signed
    assert core.sha256_hex(signed.content) == detail["signed_sha256"]
    doc.close()

    audit_pdf = client.get(f"{P}/agreements/{aid}/download", params={"which": "audit"}).content
    adoc = pymupdf.open(stream=audit_pdf, filetype="pdf")
    text = " ".join(p.get_text() for p in adoc).replace("\n", " ")
    assert "Audit report" in text and aid in text
    head = next(e["hash"] for e in detail["audit"] if e["event"] == "completed")
    assert head[:32] in text.replace(" ", "")
    assert detail["original_sha256"][:32] in text.replace(" ", "")
    combined = client.get(f"{P}/agreements/{aid}/download", params={"which": "combined"}).content
    assert pymupdf.open(stream=combined, filetype="pdf").page_count == 2 + adoc.page_count

    # library documents in the sender's library
    lib = client.get(f"/api/library/documents/{detail['final_doc_id']}")
    assert lib.status_code == 200 and lib.json()["name"].endswith("signed.pdf")
    assert client.get(f"/api/library/documents/{detail['audit_doc_id']}").status_code == 200

    # everyone gets the completed PDF
    for who in ("ada@example.com", "bob@example.com"):
        done = [m for m, b in mails_to(who, end) if "Completed" in m["Subject"]]
        assert done and any(part.get_filename() for part in done[0].walk())
    titles = [n["title"] for n in client.get("/api/notifications", params={"page_size": 100}).json()["items"]]
    assert any("is complete" in t for t in titles) and any("signed" in t for t in titles)

    # links stop working for signing once complete, but still download
    r = client.get(f"{P}/sign/{ada}")
    assert r.status_code == 410 and r.json()["detail"]["code"] == "completed"
    assert client.post(f"{P}/sign/{bob}/submit").status_code == 410
    dl = client.get(f"{P}/sign/{bob}/download")
    assert dl.status_code == 200 and dl.content.startswith(b"%PDF")

    # dashboard
    lst = client.get(f"{P}/agreements", params={"status": "completed", "q": "bob@"}).json()
    assert any(a["id"] == aid for a in lst["items"])


def test_audit_chain_tamper_detected(client):
    ag = two_signers(client, send=False)
    client.post(f"{P}/agreements/{ag['id']}/send")
    assert client.get(f"{P}/agreements/{ag['id']}/audit/verify").json()["valid"] is True
    with session_scope() as s:
        e = s.query(EsignAuditEntry).filter_by(agreement_id=ag["id"], event="sent").one()
        e.data = {**e.data, "routing": "parallel"}
    res = client.get(f"{P}/agreements/{ag['id']}/audit/verify").json()
    assert res["valid"] is False and res["broken_at"] == 2
    with session_scope() as s:
        a = s.get(EsignAgreement, ag["id"])
        assert core.verify_chain(s, a)["valid"] is False


def test_parallel_stage_waits_for_everyone(client):
    start = mark()
    ag = two_signers(client, routing="parallel", auth1="email")
    assert {p["status"] for p in ag["participants"]} == {"notified"}
    ada = link_token(mails_to("ada@example.com", start)[0][1])
    bob = link_token(mails_to("bob@example.com", start)[0][1])
    r = sign_as(client, bob, {"signature": {"method": "type", "text": "Bob"}})
    assert r["agreement_status"] == "out_for_signature"
    r = sign_as(client, ada, {"signature": {"method": "type", "text": "Ada"}, "full_name": "Ada"})
    assert r["agreement_status"] == "completed"


def test_hybrid_routing_stages(client):
    body = {
        "name": "Hybrid",
        "file_id": new_pdf(client),
        "routing": "hybrid",
        "send": True,
        "participants": [
            {"email": "a1@example.com", "order": 1, "role": "approver"},
            {"email": "a2@example.com", "order": 1, "role": "approver"},
            {"email": "s1@example.com", "order": 5, "role": "signer"},
            {"email": "cc@example.com", "role": "cc"},
        ],
        "fields": [{"participant": 2, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]}],
    }
    ag = client.post(f"{P}/agreements", json=body).json()
    st = {p["email"]: (p["status"], p["order"]) for p in ag["participants"]}
    assert st["a1@example.com"] == ("notified", 0) and st["a2@example.com"] == ("notified", 0)
    assert st["s1@example.com"] == ("waiting", 1)
    for e in ("a1@example.com", "a2@example.com"):
        assert sign_as(client, token_for(ag["id"], e), {})["status"] == "approved"
    end = mark()
    sign_as(client, token_for(ag["id"], "s1@example.com"), {"signature": {"method": "type", "text": "S"}})
    assert client.get(f"{P}/agreements/{ag['id']}").json()["status"] == "completed"
    assert mails_to("cc@example.com", end)  # CC gets the result


def test_decline_stops_agreement(client):
    start = mark()
    ag = two_signers(client, auth1="email")
    ada = link_token(mails_to("ada@example.com", start)[0][1])
    client.post(f"{P}/sign/{ada}/consent")
    r = client.post(f"{P}/sign/{ada}/decline", json={"reason": "Wrong amount"})
    assert r.status_code == 200 and r.json()["agreement_status"] == "declined"
    detail = client.get(f"{P}/agreements/{ag['id']}").json()
    assert detail["status"] == "declined" and detail["ended_reason"] == "Wrong amount"
    bob = token_for(ag["id"], "bob@example.com")
    assert client.get(f"{P}/sign/{bob}").status_code == 410
    assert client.get(f"{P}/sign/{ada}").status_code == 410
    assert client.post(f"{P}/agreements/{ag['id']}/cancel", json={}).status_code == 409


def test_delegate(client):
    start = mark()
    ag = two_signers(client, auth1="email")
    ada = link_token(mails_to("ada@example.com", start)[0][1])
    m = mark()
    r = client.post(
        f"{P}/sign/{ada}/delegate", json={"email": "carol@example.com", "name": "Carol", "reason": "Vacation"}
    )
    assert r.status_code == 200, r.text
    assert client.get(f"{P}/sign/{ada}").json()["detail"]["code"] == "delegated"
    carol = link_token(mails_to("carol@example.com", m)[0][1])
    view = client.get(f"{P}/sign/{carol}").json()
    assert view["participant"]["email"] == "carol@example.com" and len(view["fields"]) == 2
    sign_as(client, carol, {"signature": {"method": "type", "text": "Carol"}, "full_name": "Carol C"})
    bob = link_token(mails_to("bob@example.com", m)[0][1])
    assert sign_as(client, bob, {"signature": {"method": "type", "text": "Bob"}})["agreement_status"] == "completed"
    events = [e["event"] for e in client.get(f"{P}/agreements/{ag['id']}").json()["audit"]]
    assert "delegated" in events


def test_reminders_and_expiry_with_time_travel(client, monkeypatch):
    start = mark()
    ag = two_signers(client, auth1="email", expires_in_days=3, reminders={"every_days": 1})
    assert ag["expires_at"]
    base = utcnow()
    assert client.post(f"{P}/maintenance/run").json() == {"expired": 0, "reminded": 0}
    monkeypatch.setattr(core, "now", lambda: base + timedelta(days=1, hours=2))
    assert client.post(f"{P}/maintenance/run").json()["reminded"] >= 1
    reminders = [m for m, _ in mails_to("ada@example.com", start) if "Reminder" in m["Subject"]]
    assert len(reminders) == 1
    assert client.post(f"{P}/maintenance/run").json()["reminded"] == 0  # not again the same day
    monkeypatch.setattr(core, "now", lambda: base + timedelta(days=4))
    assert client.post(f"{P}/maintenance/run").json()["expired"] >= 1
    assert client.get(f"{P}/agreements/{ag['id']}").json()["status"] == "expired"
    ada = token_for(ag["id"], "ada@example.com")
    r = client.get(f"{P}/sign/{ada}")
    assert r.status_code == 410 and r.json()["detail"]["code"] == "expired"


def test_manual_remind_cancel_replace(client):
    start = mark()
    ag = two_signers(client, auth1="email")
    aid = ag["id"]
    r = client.post(f"{P}/agreements/{aid}/remind", json={"message": "Friendly nudge"})
    assert r.status_code == 200 and r.json()["reminded"] == 1
    ada_p = next(p for p in ag["participants"] if p["email"] == "ada@example.com")
    old = link_token(mails_to("ada@example.com", start)[0][1])
    m = mark()
    r = client.post(
        f"{P}/agreements/{aid}/replace-participant",
        json={"participant_id": ada_p["id"], "email": "dora@example.com", "name": "Dora"},
    )
    assert r.status_code == 200, r.text
    assert client.get(f"{P}/sign/{old}").status_code == 404  # old link revoked
    dora = link_token(mails_to("dora@example.com", m)[0][1])
    assert client.get(f"{P}/sign/{dora}").status_code == 200
    assert "participant_replaced" in [e["event"] for e in r.json()["audit"]]
    r = client.post(f"{P}/agreements/{aid}/cancel", json={"reason": "Changed terms"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert client.get(f"{P}/sign/{dora}").json()["detail"]["code"] == "cancelled"


def test_draft_edit_validation_and_delete(client):
    ag = two_signers(client, send=False)
    aid = ag["id"]
    assert ag["status"] == "draft"
    # a signer without a signature field cannot be sent
    r = client.put(
        f"{P}/agreements/{aid}",
        json={
            "participants": [{"email": "x@example.com"}],
            "fields": [{"participant": 0, "type": "text", "page": 1, "rect": [10, 10, 100, 30]}],
        },
    )
    assert r.status_code == 200
    r = client.post(f"{P}/agreements/{aid}/send")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "not_ready"
    # out of page bounds
    client.put(
        f"{P}/agreements/{aid}",
        json={
            "participants": [{"email": "x@example.com"}],
            "fields": [{"participant": 0, "type": "signature", "page": 1, "rect": [500, 800, 700, 900]}],
        },
    )
    r = client.post(f"{P}/agreements/{aid}/send")
    assert r.status_code == 400 and "outside" in r.json()["detail"]["message"]
    r = client.put(f"{P}/agreements/{aid}", json={"participants": [{"email": "x@example.com", "auth_method": "kba"}]})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "auth_unavailable"
    r = client.put(
        f"{P}/agreements/{aid}",
        json={"participants": [{"email": "x@example.com", "auth_method": "sms_otp", "phone": "+15551234567"}]},
    )
    assert r.status_code == 400
    assert client.get(f"{P}/agreements/{aid}/pages/1").headers["content-type"] == "image/png"
    assert client.delete(f"{P}/agreements/{aid}").json() == {"deleted": True}
    assert client.get(f"{P}/agreements/{aid}").status_code == 404


def test_access_code_and_field_validation(client):
    body = {
        "name": "Access",
        "file_id": new_pdf(client),
        "send": True,
        "participants": [{"email": "eve@example.com", "auth_method": "access_code", "access_code": "s3cret-42"}],
        "fields": [
            {"key": "sig", "participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]},
            {
                "key": "agree",
                "participant": 0,
                "type": "checkbox",
                "page": 1,
                "rect": [72, 560, 86, 574],
                "required": False,
            },
            {
                "key": "why",
                "participant": 0,
                "type": "text",
                "page": 1,
                "rect": [100, 560, 300, 574],
                "conditional": {"field": "agree", "equals": "true"},
            },
            {
                "key": "mail",
                "participant": 0,
                "type": "text",
                "page": 1,
                "rect": [72, 520, 300, 540],
                "required": False,
                "validation": {"format": "email"},
            },
            {
                "key": "zip",
                "participant": 0,
                "type": "text",
                "page": 1,
                "rect": [72, 490, 300, 510],
                "required": False,
                "validation": {"regex": "[0-9]{5}"},
            },
            {
                "key": "pick",
                "participant": 0,
                "type": "dropdown",
                "page": 1,
                "rect": [72, 460, 300, 480],
                "required": False,
                "options": ["Red", "Blue"],
            },
        ],
    }
    ag = client.post(f"{P}/agreements", json=body).json()
    tok = token_for(ag["id"], "eve@example.com")
    assert client.post(f"{P}/sign/{tok}/verify", json={"code": "nope"}).status_code == 400
    sess = client.post(f"{P}/sign/{tok}/verify", json={"code": "s3cret-42"}).json()["session"]
    h = {"X-Esign-Session": sess}
    view = client.get(f"{P}/sign/{tok}", headers=h).json()
    ids = {f["name"]: f["id"] for f in view["fields"]}
    client.post(f"{P}/sign/{tok}/consent", headers=h)
    r = client.post(
        f"{P}/sign/{tok}/fields",
        headers=h,
        json={"values": {ids["text_2"]: "not-an-email", ids["text_3"]: "12ab", ids["dropdown"]: "Green"}},
    )
    assert r.status_code == 422 and len(r.json()["detail"]["errors"]) == 3
    r = client.post(
        f"{P}/sign/{tok}/fields",
        headers=h,
        json={
            "values": {
                ids["signature"]: png_data_url(),
                ids["text_2"]: "eve@example.com",
                ids["text_3"]: "12345",
                ids["dropdown"]: "Blue",
            }
        },
    )
    assert r.status_code == 200
    # the conditional text field is not required while the box is unchecked
    r = client.post(f"{P}/sign/{tok}/fields", headers=h, json={"values": {ids["checkbox"]: True}})
    assert client.post(f"{P}/sign/{tok}/submit", headers=h).status_code == 422
    client.post(f"{P}/sign/{tok}/fields", headers=h, json={"values": {ids["checkbox"]: False}})
    assert client.post(f"{P}/sign/{tok}/submit", headers=h).json()["agreement_status"] == "completed"


def test_detect_fields_from_text_tags(client):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 700), "Signature: {{sig_1}}", fontsize=11)
    page.insert_text((72, 740), "Date {{date_2}}", fontsize=11)
    fid = upload(client, doc.tobytes(), "tags.pdf")["file_id"]
    body = {"name": "Tags", "file_id": fid, "participants": [{"email": "a@example.com"}, {"email": "b@example.com"}]}
    ag = client.post(f"{P}/agreements", json=body).json()
    r = client.post(f"{P}/agreements/{ag['id']}/detect-fields", json={"apply": True})
    assert r.status_code == 200, r.text
    props = r.json()["proposals"]
    assert {(p["type"], p["participant"]) for p in props if p["source"] == "tag"} == {
        ("signature", 0),
        ("date_signed", 1),
    }
    assert r.json()["applied"] >= 2
    fields = r.json()["agreement"]["fields"]
    assert any(f["type"] == "signature" and f["anchor"] for f in fields)


def test_template_use(client):
    r = client.post(
        f"{P}/templates",
        json={
            "name": "NDA",
            "file_id": new_pdf(client, "NDA"),
            "participants": [
                {"label": "Signer 1", "role": "signer"},
                {"label": "Counter-signer", "role": "signer", "email": "boss@example.com", "name": "Boss"},
            ],
            "fields": [
                {"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]},
                {"participant": 0, "type": "company", "name": "company", "page": 1, "rect": [72, 660, 272, 680]},
                {"participant": 1, "type": "signature", "page": 2, "rect": [72, 600, 272, 650]},
            ],
        },
    )
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    assert len(client.get(f"{P}/templates").json()["items"]) >= 1
    r = client.post(
        f"{P}/templates/{tid}/use",
        json={
            "participants": [{"label": "Signer 1", "email": "zed@example.com", "name": "Zed"}],
            "prefill": {"company": "Acme Inc", "nope": "x"},
        },
    )
    assert r.status_code == 200, r.text
    ag = r.json()
    assert ag["status"] == "draft" and ag["template_id"] == tid and ag["warnings"]
    assert [p["email"] for p in ag["participants"]] == ["zed@example.com", "boss@example.com"]
    assert next(f for f in ag["fields"] if f["type"] == "company")["value"] == "Acme Inc"
    assert client.post(f"{P}/agreements/{ag['id']}/send").json()["status"] == "out_for_signature"
    r = client.post(f"{P}/templates/{tid}/use", json={"participants": [{"label": "Nobody", "email": "q@example.com"}]})
    assert r.status_code == 400
    assert client.put(f"{P}/templates/{tid}", json={"name": "NDA v2"}).json()["name"] == "NDA v2"
    assert client.post(f"{P}/templates/from-agreement", json={"agreement_id": ag["id"]}).status_code == 200


def _template(client) -> str:
    r = client.post(
        f"{P}/templates",
        json={
            "name": "Onboarding",
            "file_id": new_pdf(client, "Onboarding"),
            "participants": [
                {"label": "Employee", "role": "signer"},
                {"label": "HR", "role": "signer", "email": "hr@example.com"},
            ],
            "fields": [
                {"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]},
                {
                    "participant": 0,
                    "type": "text",
                    "name": "employee_id",
                    "page": 1,
                    "rect": [72, 660, 272, 680],
                    "required": False,
                },
                {"participant": 1, "type": "signature", "page": 2, "rect": [72, 600, 272, 650]},
            ],
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_bulk_send_csv(client):
    tid = _template(client)
    csv_text = (
        "email,name,employee_id\nu1@example.com,User One,E-1\nu2@example.com,User Two,=2+2\nu3@example.com,Three,E-3\n"
    )
    f = upload(client, csv_text.encode(), "people.csv", "text/csv")
    start = mark()
    r = client.post(f"{P}/bulk", json={"template_id": tid, "file_id": f["file_id"], "name": "Q4 onboarding"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["created_count"] == 3 and b["failed_count"] == 0 and b["status"] == "completed"
    assert all(mails_to(f"u{i}@example.com", start) for i in (1, 2, 3))
    detail = client.get(f"{P}/bulk/{b['id']}").json()
    assert len(detail["agreements"]) == 3 and detail["children"] == {"out_for_signature": 3}
    report = client.get(f"{P}/bulk/{b['id']}/report.csv").text
    assert len(report.strip().splitlines()) == 4
    data = client.get(f"{P}/bulk/{b['id']}/data.csv").text
    assert "E-1" in data and "'=2+2" in data  # prefilled, with formula injection neutralised
    bad = upload(client, b"name\nx\n", "bad.csv", "text/csv")
    assert client.post(f"{P}/bulk", json={"template_id": tid, "file_id": bad["file_id"]}).status_code == 400


def test_web_form_flow(client):
    tid = _template(client)
    r = client.post(f"{P}/webforms", json={"template_id": tid, "name": "Join us", "password": "letmein"})
    assert r.status_code == 200, r.text
    wf = r.json()
    token = wf["path"].rsplit("/", 1)[1]
    assert "<iframe" in client.get(f"{P}/webforms/{wf['id']}/embed").json()["iframe"]
    info = client.get(f"{P}/form/{token}").json()
    assert info["needs_password"] and info["name"] == "Join us"
    assert client.post(f"{P}/form/{token}/start", json={"email": "v@example.com", "name": "Vic"}).status_code == 403
    start = mark()
    r = client.post(f"{P}/form/{token}/start", json={"email": "v@example.com", "name": "Vic", "password": "letmein"})
    assert r.status_code == 200, r.text
    vid = r.json()["verification_id"]
    code = re.search(r"\b(\d{6})\b", mails_to("v@example.com", start)[-1][1]).group(1)
    assert (
        client.post(
            f"{P}/form/{token}/verify",
            json={"verification_id": vid, "code": "999999" if code != "999999" else "111111"},
        ).status_code
        == 400
    )
    m = mark()
    r = client.post(f"{P}/form/{token}/verify", json={"verification_id": vid, "code": code})
    assert r.status_code == 200, r.text
    out = r.json()
    h = {"X-Esign-Session": out["session"]}
    assert sign_as(client, out["token"], {"signature": {"method": "type", "text": "Vic"}}, h)["status"] == "signed"
    assert mails_to("hr@example.com", m)  # counter-signer is next
    detail = client.get(f"{P}/webforms/{wf['id']}").json()
    assert detail["submissions"] == 1 and len(detail["agreements"]) == 1
    # one verification cannot create two agreements
    assert client.post(f"{P}/form/{token}/verify", json={"verification_id": vid, "code": code}).status_code == 400
    client.patch(f"{P}/webforms/{wf['id']}", json={"active": False})
    assert client.get(f"{P}/form/{token}").status_code == 410


def test_invalid_tokens(client):
    assert client.get(f"{P}/sign/short").status_code == 404
    assert client.get(f"{P}/sign/{'A' * 43}").status_code == 404
    assert client.get(f"{P}/form/{'B' * 43}").status_code == 404


def test_seal_with_digital_id(client, monkeypatch):
    r = client.post("/api/certs/ids/generate", json={"common_name": "Folio Org Seal", "password": "seal-pass-1"})
    assert r.status_code == 200, r.text
    monkeypatch.setattr(core.esign_settings, "seal_id", r.json()["data"]["id"])
    monkeypatch.setattr(core.esign_settings, "seal_password", "seal-pass-1")
    body = {
        "name": "Sealed",
        "file_id": new_pdf(client),
        "send": True,
        "participants": [{"email": "s@example.com"}],
        "fields": [{"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]}],
    }
    ag = client.post(f"{P}/agreements", json=body).json()
    sign_as(client, token_for(ag["id"], "s@example.com"), {"signature": {"method": "type", "text": "S"}})
    detail = client.get(f"{P}/agreements/{ag['id']}").json()
    assert detail["status"] == "completed" and detail["seal_status"].startswith("applied"), detail["seal_status"]
    signed = client.get(f"{P}/agreements/{ag['id']}/download", params={"which": "signed"}).content
    assert b"/ByteRange" in signed


def test_plus_monthly_cap_and_free_gate(bclient):
    me = signup(bclient, email="plus@example.com", name="Plus")
    uid = me["user"]["id"] if me.get("user") else me["id"]
    body = lambda: {  # noqa: E731
        "name": "Cap",
        "file_id": upload(bclient, make_pdf(1), "c.pdf")["file_id"],
        "send": True,
        "participants": [{"email": "r@example.com"}],
        "fields": [{"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]}],
    }
    r = bclient.post(f"{P}/agreements", json=body())
    assert r.status_code == 402  # free plan
    set_plan(uid, "plus")
    for _ in range(5):
        assert bclient.post(f"{P}/agreements", json=body()).status_code == 200
    r = bclient.post(f"{P}/agreements", json=body())
    assert r.status_code == 402 and r.json()["detail"]["feature"] == "esign-send"
    assert bclient.get(f"{P}/config").json()["usage"]["sent_this_month"] == 5
    r = bclient.post(f"{P}/templates", json={"name": "x", "participants": [{"label": "A"}]})
    assert r.status_code == 402, r.text
    set_plan(uid, "pro")
    r = bclient.post(f"{P}/agreements", json=body())
    assert r.status_code == 200
    # recipients are free and anonymous
    tok = token_for(r.json()["id"], "r@example.com")
    bclient.headers.pop("Authorization", None)
    assert bclient.get(f"{P}/sign/{tok}").status_code == 200
    assert bclient.post(f"{P}/sign/{tok}/consent").status_code == 200


def test_webhook_events_and_sms_otp(client, monkeypatch):
    import json

    import httpx

    events: list[dict] = []
    monkeypatch.setattr(flow, "_spawn_webhook", lambda url, body, secret: events.append(json.loads(body)))
    sms: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sms.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(core.sms_settings, "webhook_url", "https://sms.example.test/send")
    monkeypatch.setattr(flow, "_sms_transport", httpx.MockTransport(handler))
    body = {
        "name": "Hooked",
        "file_id": new_pdf(client),
        "send": True,
        "callback_url": "https://hooks.example.com/esign",
        "participants": [{"email": "t@example.com", "auth_method": "sms_otp", "phone": "+15551234567"}],
        "fields": [{"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]}],
    }
    ag = client.post(f"{P}/agreements", json=body)
    assert ag.status_code == 200, ag.text
    tok = token_for(ag.json()["id"], "t@example.com")
    r = client.post(f"{P}/sign/{tok}/otp")
    assert r.status_code == 200 and r.json()["channel"] == "sms" and r.json()["delivered"]
    code = re.search(r"\b(\d{6})\b", sms[-1]["text"]).group(1)
    assert sms[-1]["to"] == "+15551234567"
    h = {"X-Esign-Session": client.post(f"{P}/sign/{tok}/verify", json={"code": code}).json()["session"]}
    sign_as(client, tok, {"signature": {"method": "type", "text": "T"}}, h)
    kinds = [e["event"] for e in events]
    assert "agreement.sent" in kinds and "agreement.participant.signed" in kinds and "agreement.completed" in kinds


# ---- review fixes ------------------------------------------------------------------------------------


def test_text_tag_removal_keeps_surrounding_content(client):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "IMPORTANT CLAUSE LINE ABOVE", fontsize=11)
    page.insert_text((72, 118), "{{sig1}}", fontsize=11)
    page.insert_text((200, 118), "Witness text right", fontsize=11)
    page.insert_text((72, 300), "Body paragraph stays", fontsize=11)
    fid = upload(client, doc.tobytes(), "clause.pdf")["file_id"]
    body = {"name": "Clause", "file_id": fid, "participants": [{"email": "t@example.com", "name": "Tess"}]}
    ag = client.post(f"{P}/agreements", json=body).json()
    r = client.post(f"{P}/agreements/{ag['id']}/detect-fields", json={"apply": True, "replace": True})
    assert r.status_code == 200, r.text
    sig = next(f for f in r.json()["agreement"]["fields"] if f["type"] == "signature")
    assert sig["anchor"]
    assert client.post(f"{P}/agreements/{ag['id']}/send").status_code == 200
    tok = token_for(ag["id"], "t@example.com")
    view_fields = client.get(f"{P}/sign/{tok}").json()["fields"]
    client.post(f"{P}/sign/{tok}/consent")
    vals = {
        f["id"]: ({"method": "draw", "data_url": png_data_url()} if f["type"] == "signature" else "x")
        for f in view_fields
        if f["required"] and f["type"] != "date_signed"
    }
    assert client.post(f"{P}/sign/{tok}/fields", json={"values": vals}).status_code == 200
    assert client.post(f"{P}/sign/{tok}/submit").json()["agreement_status"] == "completed"
    signed = client.get(f"{P}/agreements/{ag['id']}/download", params={"which": "signed"})
    assert signed.status_code == 200
    text = pymupdf.open(stream=signed.content, filetype="pdf")[0].get_text()
    assert "IMPORTANT CLAUSE LINE ABOVE" in text
    assert "Witness text right" in text and "Body paragraph stays" in text
    assert "{{sig1}}" not in text


def test_signed_download_requires_strong_auth(client):
    body = {
        "name": "Private",
        "file_id": new_pdf(client),
        "send": True,
        "participants": [{"email": "sam@example.com", "auth_method": "access_code", "access_code": "S3cret!x"}],
        "fields": [{"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]}],
    }
    ag = client.post(f"{P}/agreements", json=body).json()
    tok = token_for(ag["id"], "sam@example.com")
    h = {"X-Esign-Session": client.post(f"{P}/sign/{tok}/verify", json={"code": "S3cret!x"}).json()["session"]}
    res = sign_as(client, tok, {"signature": {"method": "draw", "data_url": png_data_url()}}, h)
    assert res["agreement_status"] == "completed" and res["download_available"]
    # the bare link is not enough
    r = client.get(f"{P}/sign/{tok}/download")
    assert r.status_code == 401 and r.json()["detail"]["auth_method"] == "access_code"
    assert client.get(f"{P}/sign/{tok}/download", params={"which": "audit"}).status_code == 401
    assert client.get(f"{P}/sign/{tok}/download", headers=h).status_code == 200
    # once the session lapses the recipient can verify again to download
    with session_scope() as s:
        p = s.query(EsignParticipant).filter(EsignParticipant.agreement_id == ag["id"]).one()
        p.session_expires = utcnow() - timedelta(minutes=1)
    assert client.get(f"{P}/sign/{tok}/download", headers=h).status_code == 401
    gone = client.get(f"{P}/sign/{tok}")
    assert gone.status_code == 410
    d = gone.json()["detail"]
    assert d["download_available"] and d["auth_method"] == "access_code" and d["participant"]["email_hint"]
    assert client.post(f"{P}/sign/{tok}/verify", json={"code": "wrong"}).status_code == 400
    sess = client.post(f"{P}/sign/{tok}/verify", json={"code": "S3cret!x"})
    assert sess.status_code == 200
    h2 = {"X-Esign-Session": sess.json()["session"]}
    r = client.get(f"{P}/sign/{tok}/download", headers=h2)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    # signing actions stay closed after completion
    assert client.post(f"{P}/sign/{tok}/submit", headers=h2).status_code == 410
    assert client.get(f"{P}/agreements/{ag['id']}/audit/verify").json()["valid"]


def test_concurrent_submits_do_not_error(client):
    from concurrent.futures import ThreadPoolExecutor

    ag = two_signers(client, routing="parallel", auth1="email")
    toks = [token_for(ag["id"], e) for e in ("ada@example.com", "bob@example.com")]
    for t in toks:
        client.post(f"{P}/sign/{t}/consent")
        view = client.get(f"{P}/sign/{t}").json()
        vals = {
            f["id"]: {"method": "draw", "data_url": png_data_url()} for f in view["fields"] if f["type"] == "signature"
        }
        vals.update({f["id"]: "Name" for f in view["fields"] if f["type"] == "full_name"})
        assert client.post(f"{P}/sign/{t}/fields", json={"values": vals}).status_code == 200
    with ThreadPoolExecutor(4) as ex:
        codes = list(ex.map(lambda t: client.post(f"{P}/sign/{t}/submit").status_code, toks * 2))
    assert all(c in (200, 409, 410) for c in codes), codes
    assert codes.count(200) == 2
    detail = client.get(f"{P}/agreements/{ag['id']}").json()
    assert detail["status"] == "completed"
    assert client.get(f"{P}/agreements/{ag['id']}/audit/verify").json()["valid"]


def test_serialised_maps_integrity_error_to_409():
    from fastapi import HTTPException
    from sqlalchemy.exc import IntegrityError

    calls = []

    class FakeDb:
        def rollback(self):
            calls.append("rollback")

    @core.serialised
    def endpoint(agreement_id: str, db=None):
        raise IntegrityError("insert", {}, Exception("UNIQUE constraint failed"))

    with pytest.raises(HTTPException) as e:
        endpoint(agreement_id="00000000-0000-4000-8000-000000000000", db=FakeDb())
    assert e.value.status_code == 409 and calls == ["rollback"]


def test_typed_signature_shapes_non_latin(monkeypatch):
    from PIL import Image

    from app.esign import pdf as epdf
    from app.tools import sign as sign_tool

    def boom(*a, **k):
        raise AssertionError("non-Latin names must not use the unshaped renderer")

    monkeypatch.setattr(sign_tool, "render_signature", boom)
    for name in ("محمد أبو علي", "王小明"):
        png = epdf.typed_signature(name)
        img = Image.open(io.BytesIO(png))
        assert img.format == "PNG" and img.width > 40 and img.getchannel("A").getbbox()
    with pytest.raises(AssertionError):
        epdf.typed_signature("Jane Doe")  # Latin names keep the script-font renderer


def test_bulk_send_on_pro_with_cap(bclient, monkeypatch):
    me = signup(bclient, email="bulkpro@example.com", name="Pro")
    uid = me["user"]["id"] if me.get("user") else me["id"]
    set_plan(uid, "pro")
    tid = _template(bclient)
    csv_text = "email,name\nu1@example.com,One\nu2@example.com,Two\nu3@example.com,Three\n"
    f = upload(bclient, csv_text.encode(), "people.csv", "text/csv")
    r = bclient.post(f"{P}/bulk", json={"template_id": tid, "file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    assert r.json()["created_count"] == 3
    monkeypatch.setattr(core.esign_settings, "bulk_cap_pro", 2)
    f = upload(bclient, csv_text.encode(), "people.csv", "text/csv")
    r = bclient.post(f"{P}/bulk", json={"template_id": tid, "file_id": f["file_id"]})
    assert r.status_code == 402 and r.json()["detail"]["required_plan"] == "max"
    # web forms stay Max
    assert bclient.post(f"{P}/webforms", json={"template_id": tid}).status_code == 402


def test_template_message_is_cleaned(client):
    tid = _template(client)
    r = client.put(f"{P}/templates/{tid}", json={"message": "Hi\x07 there‮\nLine two"})
    assert r.status_code == 200, r.text
    assert client.get(f"{P}/templates/{tid}").json()["message"] == "Hi there\nLine two"


# ---- workflows ---------------------------------------------------------------------------------------


def _hr_template(client) -> str:
    r = client.post(
        f"{P}/templates",
        json={
            "name": "Expense claim",
            "file_id": new_pdf(client, "Expense"),
            "participants": [
                {"label": "Employee", "role": "signer"},
                {"label": "Manager", "role": "approver"},
            ],
            "fields": [
                {"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]},
                {"participant": 0, "type": "text", "name": "department", "page": 1, "rect": [72, 660, 272, 680]},
                {
                    "participant": 1,
                    "type": "text",
                    "name": "approval_note",
                    "page": 2,
                    "rect": [72, 660, 272, 680],
                    "required": False,
                },
            ],
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _workflow_body(tid: str, **extra) -> dict:
    return {
        "name": "Expense approval",
        "message": "Please review this claim",
        "expires_in_days": 10,
        "steps": [
            {"role": "signer", "recipient_slot": "Employee", "auth_method": "email"},
            {
                "role": "approver",
                "recipient_slot": "Manager",
                "auth_method": "email",
                "condition": {"field": "department", "op": "eq", "value": "Sales"},
            },
            {"role": "acceptor", "recipient_slot": "Finance", "auth_method": "email"},
        ],
        "document_slots": [{"key": "claim", "label": "Claim form", "template_id": tid, "required": True}],
        "locked": {"message": True, "expiry": False, "auth": True},
        "cc": ["audit@example.com"],
        "post_actions": {"email_copies": ["archive@example.com"], "webhook_url": "https://hooks.example.com/esign"},
        **extra,
    }


def test_workflow_crud(client):
    tid = _hr_template(client)
    r = client.post(f"{P}/workflows", json=_workflow_body(tid))
    assert r.status_code == 200, r.text
    wf = r.json()
    assert wf["document_slots"][0]["key"] == "claim" and wf["locked"]["message"] is True
    assert wf["steps"][1]["condition"] == {"field": "department", "op": "eq", "value": "Sales"}
    assert any(w["id"] == wf["id"] for w in client.get(f"{P}/workflows").json()["items"])
    assert client.get(f"{P}/workflows/{wf['id']}").json()["name"] == "Expense approval"
    body = _workflow_body(tid, name="Expense approval v2")
    r = client.put(f"{P}/workflows/{wf['id']}", json=body)
    assert r.status_code == 200 and r.json()["name"] == "Expense approval v2"
    # validation: unknown template, a CC as a step, a bad webhook URL, an unknown slot field warns
    bad = _workflow_body("00000000-0000-0000-0000-000000000000")
    assert client.post(f"{P}/workflows", json=bad).status_code == 404
    bad = _workflow_body(tid)
    bad["steps"][0]["role"] = "cc"
    assert client.post(f"{P}/workflows", json=bad).status_code == 400
    bad = _workflow_body(tid, post_actions={"webhook_url": "file:///etc/passwd"})
    assert client.post(f"{P}/workflows", json=bad).status_code == 400
    for private in (
        "http://127.0.0.1:8080/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://localhost/hook",
        "http://[::1]/hook",
        "https://svc.internal/hook",
        "http://10.0.0.5/hook",
    ):
        r = client.post(f"{P}/workflows", json=_workflow_body(tid, post_actions={"webhook_url": private}))
        assert r.status_code == 400, private
        assert r.json()["detail"]["code"] == "bad_webhook"
    odd = _workflow_body(tid)
    odd["steps"][1]["condition"]["field"] = "no_such_field"
    r = client.post(f"{P}/workflows", json=odd)
    assert r.status_code == 200 and any("no_such_field" in w for w in r.json()["warnings"])
    assert client.delete(f"{P}/workflows/{r.json()['id']}").json() == {"deleted": True}
    assert client.get(f"{P}/workflows/{r.json()['id']}").status_code == 404


def test_workflow_start_skips_conditional_step_and_runs_post_actions(client, monkeypatch):
    hooks: list[tuple[str, bytes]] = []
    monkeypatch.setattr(flow, "_spawn_webhook", lambda url, body, secret: hooks.append((url, body)))
    tid = _hr_template(client)
    wf = client.post(f"{P}/workflows", json=_workflow_body(tid)).json()
    start = mark()
    r = client.post(
        f"{P}/workflows/{wf['id']}/start",
        json={
            "recipients": {
                "Employee": {"email": "emp@example.com", "name": "Emma"},
                "Manager": {"email": "mgr@example.com", "name": "Max"},
                "Finance": {"email": "fin@example.com", "name": "Fay"},
            }
        },
    )
    assert r.status_code == 200, r.text
    ag = r.json()
    assert ag["status"] == "out_for_signature" and ag["workflow_id"] == wf["id"]
    assert ag["message"] == "Please review this claim"
    roles = [(p["email"], p["role"], p["status"]) for p in ag["participants"]]
    assert roles[0] == ("emp@example.com", "signer", "notified")
    assert ("audit@example.com", "cc", "waiting") in roles or any(p[0] == "audit@example.com" for p in roles)
    assert mails_to("emp@example.com", start) and not mails_to("mgr@example.com", start)
    # The manager's template field followed them; the employee has the department field.
    emp = token_for(ag["id"], "emp@example.com")
    view = client.get(f"{P}/sign/{emp}").json()
    assert {f["type"] for f in view["fields"]} == {"signature", "text"}

    mid = mark()
    sign_as(client, emp, {"signature": {"method": "type", "text": "Emma"}, "text": "Engineering"})
    # Not Sales: the manager's approval step is skipped and Finance is next.
    assert not mails_to("mgr@example.com", mid)
    assert mails_to("fin@example.com", mid)
    detail = client.get(f"{P}/agreements/{ag['id']}").json()
    status = {p["email"]: p["status"] for p in detail["participants"]}
    assert status["mgr@example.com"] == "skipped" and status["fin@example.com"] == "notified"
    mgr = token_for(ag["id"], "mgr@example.com")
    r = client.get(f"{P}/sign/{mgr}")
    assert r.status_code == 410 and r.json()["detail"]["code"] == "skipped"
    with session_scope() as s:
        events = [e.event for e in s.query(EsignAuditEntry).filter_by(agreement_id=ag["id"])]
    assert "step_skipped" in events and "workflow_started" in events

    end = mark()
    fin = token_for(ag["id"], "fin@example.com")
    assert client.post(f"{P}/sign/{fin}/consent").status_code == 200
    res = client.post(f"{P}/sign/{fin}/submit")
    assert res.status_code == 200, res.text
    assert res.json()["agreement_status"] == "completed"
    copies = mails_to("archive@example.com", end)
    assert copies and copies[0][0]["Subject"].startswith("Copy:")
    assert any(url == "https://hooks.example.com/esign" and b"workflow_completed" in body for url, body in hooks)
    assert client.get(f"{P}/workflows/{wf['id']}").json()["runs"] == 1


def test_workflow_conditional_step_runs_when_condition_met(client):
    tid = _hr_template(client)
    body = _workflow_body(tid, post_actions={})
    wf = client.post(f"{P}/workflows", json=body).json()
    ag = client.post(
        f"{P}/workflows/{wf['id']}/start",
        json={
            "recipients": {
                "Employee": {"email": "e2@example.com"},
                "Manager": {"email": "m2@example.com"},
                "Finance": {"email": "f2@example.com"},
            }
        },
    ).json()
    mid = mark()
    sign_as(
        client, token_for(ag["id"], "e2@example.com"), {"signature": {"method": "type", "text": "E"}, "text": "sales"}
    )
    assert mails_to("m2@example.com", mid) and not mails_to("f2@example.com", mid)


def test_workflow_locked_settings_cannot_be_overridden(client):
    tid = _hr_template(client)
    wf = client.post(f"{P}/workflows", json=_workflow_body(tid)).json()
    recipients = {
        "Employee": {"email": "a@example.com"},
        "Manager": {"email": "b@example.com"},
        "Finance": {"email": "c@example.com"},
    }
    r = client.post(f"{P}/workflows/{wf['id']}/start", json={"recipients": recipients, "message": "Changed"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "locked_setting"
    locked_auth = {**recipients, "Employee": {"email": "a@example.com", "auth_method": "email_otp"}}
    r = client.post(f"{P}/workflows/{wf['id']}/start", json={"recipients": locked_auth})
    assert r.status_code == 400 and r.json()["detail"]["setting"] == "auth"
    # Unlocked: expiry may change; the same message is fine.
    r = client.post(
        f"{P}/workflows/{wf['id']}/start",
        json={"recipients": recipients, "message": "Please review this claim", "expires_in_days": 3, "send": False},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "draft"
    r = client.post(f"{P}/workflows/{wf['id']}/start", json={"recipients": {"Employee": {"email": "a@example.com"}}})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "participant_required"


def test_workflow_merges_two_document_slots(client):
    tid = _hr_template(client)
    extra = new_pdf(client, "Policy")
    body = _workflow_body(tid, post_actions={})
    body["steps"] = [body["steps"][0], body["steps"][2]]
    body["document_slots"].append({"key": "policy", "label": "Policy", "required": False})
    wf = client.post(f"{P}/workflows", json=body).json()
    r = client.post(
        f"{P}/workflows/{wf['id']}/start",
        json={
            "recipients": {"Employee": {"email": "x@example.com"}, "Finance": {"email": "y@example.com"}},
            "documents": {"policy": {"file_id": extra}},
            "send": False,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["page_count"] == 4 if "page_count" in r.json() else True
    with session_scope() as s:
        ag = s.get(EsignAgreement, r.json()["id"])
        assert len(ag.page_sizes) == 4


# ---- branding -----------------------------------------------------------------------------------------


def _logo_png() -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 20), 0)
    pix.clear_with(200)
    return pix.tobytes("png")


def test_branding_in_recipient_payload_and_emails(client):
    r = client.post(f"{P}/branding/logo", files={"file": ("logo.png", _logo_png(), "image/png")})
    assert r.status_code == 200, r.text
    key = r.json()["logo_file_key"]
    assert re.fullmatch(r"[0-9a-f]{32}\.png", key)
    logo = client.get(f"{P}/branding/logo/{key}")
    assert logo.status_code == 200 and logo.headers["content-type"] == "image/png"
    assert logo.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"{P}/branding/logo/not-a-key.png").status_code == 404
    assert client.get(f"{P}/branding/logo/" + "0" * 32 + ".png").status_code == 404
    assert client.post(f"{P}/branding/logo", files={"file": ("x.svg", b"<svg/>", "image/svg+xml")}).status_code == 400

    bad = {"company_name": "Acme", "redirect_url": "javascript:alert(1)"}
    assert client.put(f"{P}/branding", json=bad).status_code == 422
    assert client.put(f"{P}/branding", json={"accent_color": "red;x"}).status_code == 422
    assert client.put(f"{P}/branding", json={"logo_file_key": "f" * 32 + ".png"}).status_code == 400
    body = {
        "company_name": "Acme Legal",
        "accent_color": "#AA3300",
        "email_footer": "Acme Legal LLP, 1 Main St",
        "redirect_url": "https://acme.example.com/thanks",
        "logo_file_key": key,
    }
    r = client.put(f"{P}/branding", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["effective"]["accent_color"] == "#aa3300"
    got = client.get(f"{P}/branding").json()
    assert got["personal"]["company_name"] == "Acme Legal" and got["effective"]["logo_url"].endswith(key)

    start = mark()
    ag = two_signers(client, auth1="email")
    invite_msg, invite_text = mails_to("ada@example.com", start)[-1]
    html_body = invite_msg.get_body(preferencelist=("html",)).get_content()
    assert "Acme Legal" in html_body and "#aa3300" in html_body and key in html_body
    assert "Acme Legal LLP, 1 Main St" in invite_text
    token = token_for(ag["id"], "ada@example.com")
    view = client.get(f"{P}/sign/{token}").json()
    b = view["branding"]
    assert b["company_name"] == "Acme Legal" and b["accent_color"] == "#aa3300"
    assert b["logo_url"] == f"/api/esign/branding/logo/{key}" and b["redirect_url"] == "https://acme.example.com/thanks"
    res = sign_as(client, token, {"signature": {"method": "type", "text": "Ada"}, "full_name": "Ada"})
    assert res["redirect_url"] == "https://acme.example.com/thanks"

    # Removing branding returns the Folio defaults.
    client.put(f"{P}/branding", json={"logo_file_key": ""})
    assert client.get(f"{P}/branding").json()["personal"]["logo_url"] == ""
    from app.models.esign import EsignBranding

    with session_scope() as s:
        s.query(EsignBranding).delete()


def test_org_branding_applies_to_members(aclient, monkeypatch):
    from app.models.esign import EsignBranding

    from .test_teams import create_org, join, login

    _oid, owner = login(aclient, "brand-owner@acme.com")
    org = create_org(aclient, owner, "Brand Co")
    _mid, member = join(aclient, org["id"], owner, "brand-member@acme.com")
    # Members cannot brand the organization; its admins can.
    body = {"scope": "org", "org_id": org["id"], "company_name": "Brand Co", "accent_color": "#123456"}
    assert aclient.put(f"{P}/branding", json=body, headers=member).status_code == 403
    r = aclient.put(f"{P}/branding", json=body, headers=owner)
    assert r.status_code == 200, r.text
    got = aclient.get(f"{P}/branding", headers=member).json()
    assert got["effective"]["company_name"] == "Brand Co"
    assert any(o["org_id"] == org["id"] and not o["can_edit"] for o in got["orgs"])
    fid = upload(aclient, make_pdf(1, "Org doc"), "org.pdf")["file_id"]
    r = aclient.post(
        f"{P}/agreements",
        json={
            "name": "Org agreement",
            "file_id": fid,
            "participants": [{"email": "client@example.com", "role": "signer"}],
            "fields": [{"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]}],
            "send": True,
        },
        headers=member,
    )
    assert r.status_code == 200, r.text
    view = aclient.get(f"{P}/sign/{token_for(r.json()['id'], 'client@example.com')}").json()
    assert view["branding"]["company_name"] == "Brand Co" and view["branding"]["scope"] == "org"
    with session_scope() as s:
        s.query(EsignBranding).delete()


def test_org_shared_template_listed_and_usable(aclient):
    from .test_teams import create_org, join, login

    _oid, owner = login(aclient, "tpl-o@acme.com")
    org = create_org(aclient, owner, "Tpl Co")
    _mid, member = join(aclient, org["id"], owner, "tpl-m@acme.com")
    fid = upload(aclient, make_pdf(1, "Shared NDA"), "nda.pdf")["file_id"]
    r = aclient.post(
        f"{P}/templates",
        json={
            "name": "Org NDA",
            "file_id": fid,
            "participants": [{"label": "Client", "role": "signer"}],
            "fields": [{"participant": 0, "type": "signature", "page": 1, "rect": [72, 600, 272, 650]}],
        },
        headers=owner,
    )
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    assert aclient.get(f"{P}/templates", headers=member).json()["shared"] == []
    r = aclient.post(
        f"/api/teams/orgs/{org['id']}/shared", json={"kind": "esign-template", "ref_id": tid}, headers=owner
    )
    assert r.status_code == 201, r.text
    listing = aclient.get(f"{P}/templates", headers=member).json()
    assert [t["id"] for t in listing["shared"]] == [tid] and listing["shared"][0]["readonly"] is True
    # Read-only for the member, but usable and copyable.
    assert aclient.put(f"{P}/templates/{tid}", json={"name": "x"}, headers=member).status_code == 404
    r = aclient.post(
        f"{P}/templates/{tid}/use",
        json={"participants": [{"label": "Client", "email": "c@example.com"}]},
        headers=member,
    )
    assert r.status_code == 200, r.text
    assert r.json()["template_id"] == tid
    r = aclient.post(f"{P}/templates/{tid}/duplicate", headers=member)
    assert r.status_code == 200 and r.json()["id"] != tid
    assert any(t["id"] == r.json()["id"] for t in aclient.get(f"{P}/templates", headers=member).json()["items"])


def test_branding_company_name_is_single_line(client):
    r = client.put(f"{P}/branding", json={"company_name": "Acme\r\nBcc: evil@x.com\tLtd"})
    assert r.status_code == 200, r.text
    name = r.json()["branding"]["company_name"]
    assert name == "Acme Bcc: evil@x.com Ltd"
    assert "\r" not in name and "\n" not in name
