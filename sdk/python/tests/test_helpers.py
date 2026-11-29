"""Unit tests for the hand-written Python helpers (run: python -m pytest sdk/python/tests)."""

from __future__ import annotations

import hashlib
import hmac
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from folio_pdf import sign_webhook_body, sign_webhook_v2, verify_webhook_signature

SECRET = "whsec_test_secret_value"
BODY = b'{"id":"evt_1","event":"share.viewed","data":{"link_id":"abc"}}'


def _sig(body: bytes = BODY, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_valid_signature():
    assert verify_webhook_signature(BODY, _sig(), SECRET)
    assert verify_webhook_signature(BODY.decode(), _sig(), SECRET)
    assert sign_webhook_body(SECRET, BODY) == _sig()


def test_tampered_body_or_wrong_secret():
    assert not verify_webhook_signature(BODY + b" ", _sig(), SECRET)
    assert not verify_webhook_signature(BODY, _sig(secret="other"), SECRET)
    assert not verify_webhook_signature(BODY, _sig()[:-1] + "0", SECRET)


def test_missing_values():
    assert not verify_webhook_signature(BODY, None, SECRET)
    assert not verify_webhook_signature(BODY, "", SECRET)
    assert not verify_webhook_signature(BODY, _sig(), "")
    assert not verify_webhook_signature(BODY, "sha256=", SECRET)


def test_timestamp_tolerance():
    now = int(time.time())
    assert verify_webhook_signature(BODY, _sig(), SECRET, timestamp=now, tolerance_seconds=300)
    assert verify_webhook_signature(BODY, _sig(), SECRET, timestamp=str(now - 100), tolerance_seconds=300)
    assert not verify_webhook_signature(BODY, _sig(), SECRET, timestamp=now - 1000, tolerance_seconds=300)
    assert not verify_webhook_signature(BODY, _sig(), SECRET, timestamp="nope", tolerance_seconds=300)


def test_uses_constant_time_compare(monkeypatch):
    import folio_pdf

    calls = []
    real = folio_pdf.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(folio_pdf.hmac, "compare_digest", spy)
    assert verify_webhook_signature(BODY, _sig(), SECRET)
    assert calls


def _v2(ts: int | str, body: bytes = BODY, secret: str = SECRET) -> str:
    mac = hmac.new(secret.encode(), str(ts).encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def test_v2_signature_binds_the_timestamp():
    now = int(time.time())
    assert sign_webhook_v2(SECRET, now, BODY) == _v2(now)
    assert verify_webhook_signature(BODY, _v2(now), SECRET, tolerance_seconds=300)
    # Old delivery: rejected by the signed timestamp, whatever the unsigned header says.
    old = _v2(now - 1000)
    assert not verify_webhook_signature(BODY, old, SECRET, timestamp=now, tolerance_seconds=300)
    # Rewriting t to a fresh value breaks the signature.
    forged = old.replace(f"t={now - 1000}", f"t={now}")
    assert not verify_webhook_signature(BODY, forged, SECRET, tolerance_seconds=300)
    assert not verify_webhook_signature(BODY, "t=abc,v1=00", SECRET)
    assert not verify_webhook_signature(BODY, f"t={now}", SECRET)
