from __future__ import annotations

import email

import pytest

from app import mailer


def test_send_without_smtp_writes_outbox():
    before = len(mailer.outbox())
    r = mailer.send("bob@example.com", "Hello\r\nBcc: evil@x.com", "Body", html="<p>Body</p>", sender_name="Alice")
    assert not r.delivered and r.outbox_path
    assert len(mailer.outbox()) == before + 1
    msg = email.message_from_bytes(open(r.outbox_path, "rb").read())
    assert msg["To"] == "bob@example.com"
    assert "\n" not in msg["Subject"] and msg["Bcc"] is None
    assert "Alice via AM PDF Editor" in msg["From"]


@pytest.mark.parametrize("bad", ["", "nope", "a@b", "x@y.com, z@w.com", "a b@c.com"])
def test_invalid_recipient_raises(bad):
    with pytest.raises(ValueError):
        mailer.send(bad, "s", "t")


def test_attachment_roundtrip():
    r = mailer.send(["a@example.com"], "s", "t", attachments=[mailer.Attachment("x.pdf", b"%PDF-1.4")])
    msg = email.message_from_bytes(open(r.outbox_path, "rb").read())
    parts = [p for p in msg.walk() if p.get_filename() == "x.pdf"]
    assert parts and parts[0].get_payload(decode=True) == b"%PDF-1.4"
