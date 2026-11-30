"""The viewer's own calls (upload -> edit/apply -> download) under the anonymous trial."""

from __future__ import annotations

from app.storage import store  # noqa: F401

from .conftest import make_pdf
from .test_trial import DEV_B, FP_B, IP_2, _upload_bytes, tclient, who  # noqa: F401


def _apply(c, fid, h):
    ops = [{"type": "text", "page": 1, "rect": [72, 200, 300, 230], "text": "hi"}]
    return c.post("/api/edit/apply", json={"file_id": fid, "ops": ops, "flatten": False}, headers=h)


def test_second_and_third_pdf_are_refused_in_the_editor(tclient):
    h = who(DEV_B, FP_B, IP_2)
    results = []
    for i in range(3):
        fid = _upload_bytes(tclient, make_pdf(1 + i, text=f"doc {i}"), h)
        r = _apply(tclient, fid, h)
        results.append((r.status_code, r.text[:160]))
    print(results)
    assert results[0][0] == 200
    assert results[1][0] == 403 and results[2][0] == 403


def test_restart_without_secret_still_refuses_the_second_pdf(tclient, monkeypatch, tmp_path):
    """No FOLIO_TRIAL_SECRET and a wiped disk: the key lives in the database, so a restart keeps it."""
    from app import trial
    from app.config import settings

    from .test_trial import DEV_C, FP_C, IP_3

    monkeypatch.setattr(settings, "trial_secret", "")
    monkeypatch.setattr(trial, "_secret_cache", None)
    h = who(DEV_C, FP_C, IP_3)
    first = _upload_bytes(tclient, make_pdf(1, text="first"), h)
    assert _apply(tclient, first, h).status_code == 200
    # Restart: the in-memory key is gone and so is the server's disk.
    monkeypatch.setattr(trial, "_secret_cache", None)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    second = _upload_bytes(tclient, make_pdf(2, text="second"), h)
    r = _apply(tclient, second, h)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "trial_other_document"
