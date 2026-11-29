from __future__ import annotations

import csv
import email
import email.policy
import io
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import openpyxl
import pytest

from app import mailer
from app.db import session_scope
from app.models.form_distribution import FormDistribution
from app.tools import form_distribution as fd
from app.tools.forms import build_xfdf
from app.tools.forms_advanced import build_fdf_pro

from .conftest import download, make_pdf, signup, upload

FIELDS = [
    {"type": "text", "name": "first", "page": 1, "rect": [72, 200, 250, 220]},
    {"type": "text", "name": "qty", "page": 1, "rect": [72, 240, 150, 260]},
    {"type": "checkbox", "name": "agree", "page": 1, "rect": [72, 320, 90, 338]},
]


@pytest.fixture(autouse=True)
def _single_user(monkeypatch):
    """Accounts off (one local owner) unless a test opts into ``aclient``; fresh rate limits."""
    from app.config import settings

    monkeypatch.setattr(settings, "supabase_url", "")
    fd.limiter.reset()
    yield
    fd.limiter.reset()


def _ok(r) -> dict:
    assert r.status_code == 200, r.text
    return r.json()


def _form(client) -> str:
    f = upload(client, make_pdf(1), "order.pdf")
    res = _ok(client.post("/api/forms/add-fields", json={"file_id": f["file_id"], "fields": FIELDS}))
    return res["outputs"][0]["file_id"]


def _outbox_since(n: int) -> list[email.message.EmailMessage]:
    return [email.message_from_bytes(p.read_bytes(), policy=email.policy.default) for p in mailer.outbox()[n:]]


def _body(msg: email.message.EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain",))
    return part.get_content() if part else ""


def _distribute(client, recipients=None, **extra) -> dict:
    fid = _form(client)
    body = {
        "file_id": fid,
        "title": "Order form",
        "message": "Please fill this in.",
        "recipients": recipients or [{"email": "ann@example.com", "name": "Ann"}, {"email": "bob@example.com"}],
        **extra,
    }
    return _ok(client.post("/api/forms/distributions", json=body))


def _token(link: str) -> str:
    return link.rsplit("/f/", 1)[1]


def test_create_emails_every_recipient(client):
    n = len(mailer.outbox())
    d = _distribute(client)
    assert d["title"] == "Order form" and d["fields"] == ["first", "qty", "agree"]
    assert d["counts"] == {"total": 2, "responded": 0, "opened": 0, "pending": 2}
    assert [x["delivered"] for x in d["deliveries"]] == [False, False]  # no SMTP: written to the outbox
    msgs = _outbox_since(n)
    assert sorted(m["To"] for m in msgs) == ["ann@example.com", "bob@example.com"]
    for m in msgs:
        link = next(x["link"] for x in d["deliveries"] if x["email"] == m["To"])
        assert link in _body(m) and "Please fill this in." in _body(m)
    assert all("/f/" in x["link"] and len(_token(x["link"])) >= 40 for x in d["deliveries"])
    listed = _ok(client.get("/api/forms/distributions"))["items"]
    assert any(x["id"] == d["id"] for x in listed)


def test_create_validation(client):
    plain = upload(client, make_pdf(1), "plain.pdf")
    r = client.post(
        "/api/forms/distributions", json={"file_id": plain["file_id"], "recipients": [{"email": "a@example.com"}]}
    )
    assert r.status_code == 400 and r.json()["detail"]["code"] == "no_fields"
    fid = _form(client)
    r = client.post("/api/forms/distributions", json={"file_id": fid, "recipients": [{"email": "not-an-email"}]})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_email"
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    r = client.post(
        "/api/forms/distributions", json={"file_id": fid, "deadline": past, "recipients": [{"email": "a@example.com"}]}
    )
    assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_deadline"
    r = client.post("/api/forms/distributions", json={"file_id": fid, "recipients": []})
    assert r.status_code == 422
    r = client.post("/api/forms/distributions", json={"recipients": [{"email": "a@example.com"}]})
    assert r.status_code == 400


def test_public_metadata_and_pdf(client):
    d = _distribute(client)
    token = _token(d["deliveries"][0]["link"])
    meta = _ok(client.get(f"/api/forms/fill/{token}"))
    assert meta["title"] == "Order form" and meta["status"] == "pending" and meta["closed"] is False
    assert meta["can_submit"] is True and meta["recipient"]["email"] == "ann@example.com"
    assert meta["submit_url"] == f"/api/forms/distributions/{d['id']}/submit/{token}"
    pdf = client.get(meta["pdf_url"])
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    # A GET (e.g. a mail link scanner prefetching the link) never marks the form as opened.
    tracker = _ok(client.get(f"/api/forms/distributions/{d['id']}"))
    ann = next(r for r in tracker["recipients"] if r["email"] == "ann@example.com")
    assert ann["status"] == "pending" and not ann["opened_at"]
    assert _ok(client.post(meta["opened_url"]))["status"] == "opened"
    tracker = _ok(client.get(f"/api/forms/distributions/{d['id']}"))
    ann = next(r for r in tracker["recipients"] if r["email"] == "ann@example.com")
    assert ann["status"] == "opened" and ann["opened_at"]
    assert client.post("/api/forms/fill/" + "x" * 43 + "/opened").status_code == 404


def test_bad_tokens_are_404(client):
    d = _distribute(client)
    assert client.get("/api/forms/fill/short").status_code == 404
    assert client.get("/api/forms/fill/" + "A" * 43).status_code == 404
    assert client.get("/api/forms/fill/" + "A" * 43 + "/file").status_code == 404
    r = client.post(f"/api/forms/distributions/{d['id']}/submit/" + "B" * 43, json={"first": "x"})
    assert r.status_code == 404
    other = _distribute(client, [{"email": "zed@example.com"}])
    token = _token(other["deliveries"][0]["link"])
    r = client.post(f"/api/forms/distributions/{d['id']}/submit/{token}", json={"first": "x"})
    assert r.status_code == 404  # a token only works for its own distribution
    assert client.get("/api/forms/distributions/00000000-0000-0000-0000-000000000000").status_code == 404


def _submit(client, d: dict, idx: int, content: bytes, ctype: str):
    token = _token(d["deliveries"][idx]["link"])
    return client.post(
        f"/api/forms/distributions/{d['id']}/submit/{token}", content=content, headers={"Content-Type": ctype}
    )


def test_submit_in_every_format(client):
    recipients = [{"email": f"r{i}@example.com", "name": f"R{i}"} for i in range(5)]
    d = _distribute(client, recipients)
    fdf = build_fdf_pro({"first": "Fdf", "qty": "1", "agree": True}, {"agree": "Yes"}, "order.pdf")
    res = _ok(_submit(client, d, 0, fdf, "application/vnd.fdf"))
    assert res["format"] == "fdf" and res["fields"] == 3
    xfdf = build_xfdf({"first": "Xfdf", "qty": "2"}, "order.pdf")
    assert _ok(_submit(client, d, 1, xfdf, "application/vnd.adobe.xfdf"))["format"] == "xfdf"
    html_body = urlencode({"first": "Html", "qty": "3", "unknown": "zzz"}).encode()
    res = _ok(_submit(client, d, 2, html_body, "application/x-www-form-urlencoded"))
    assert res["format"] == "html" and res["ignored"] == ["unknown"]
    filled = _ok(
        client.post("/api/forms/fill", json={"file_id": _form(client), "values": {"first": "Pdf", "qty": "4"}})
    )
    pdf_bytes = download(client, filled["outputs"][0])
    assert _ok(_submit(client, d, 3, pdf_bytes, "application/pdf"))["format"] == "pdf"
    assert _ok(_submit(client, d, 4, b'{"values": {"first": "Json"}}', "application/json"))["format"] == "json"

    tracker = _ok(client.get(f"/api/forms/distributions/{d['id']}"))
    assert tracker["counts"]["responded"] == 5 and tracker["counts"]["pending"] == 0
    by_email = {x["email"]: x for x in tracker["responses"]}
    assert by_email["r0@example.com"]["values"]["agree"] in (True, "Yes")
    assert by_email["r2@example.com"]["values"] == {"first": "Html", "qty": "3"}
    assert by_email["r3@example.com"]["has_file"] is True
    pdf_resp = by_email["r3@example.com"]
    f = client.get(f"/api/forms/distributions/{d['id']}/responses/{pdf_resp['id']}/file")
    assert f.status_code == 200 and f.content.startswith(b"%PDF")

    # resubmitting replaces the response
    res = _ok(_submit(client, d, 4, b'{"first": "Json 2"}', "application/json"))
    tracker = _ok(client.get(f"/api/forms/distributions/{d['id']}"))
    again = next(x for x in tracker["responses"] if x["email"] == "r4@example.com")
    assert again["values"] == {"first": "Json 2"} and again["submissions"] == 2


def test_submit_rejections(client):
    d = _distribute(client, [{"email": "a@example.com"}], allow_resubmit=False)
    assert _submit(client, d, 0, b"hello", "text/plain").status_code == 415
    assert _submit(client, d, 0, b'{"nope": 1}', "application/json").status_code == 422
    assert _submit(client, d, 0, b"", "application/json").status_code == 422
    evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><xfdf><fields/></xfdf>'
    assert _submit(client, d, 0, evil, "application/xml").status_code == 422
    big = fd.dist_settings.max_submit_bytes
    fd.dist_settings.max_submit_bytes = 100
    try:
        assert _submit(client, d, 0, b'{"first": "' + b"x" * 200 + b'"}', "application/json").status_code == 413
    finally:
        fd.dist_settings.max_submit_bytes = big
    assert _ok(_submit(client, d, 0, b'{"first": "ok"}', "application/json"))["ok"] is True
    again = _submit(client, d, 0, b'{"first": "twice"}', "application/json")
    assert again.status_code == 409


def test_after_deadline_is_410(client):
    soon = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    d = _distribute(client, [{"email": "late@example.com"}], deadline=soon)
    assert d["deadline"]
    with session_scope() as s:
        row = s.get(FormDistribution, d["id"])
        row.deadline = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
    token = _token(d["deliveries"][0]["link"])
    meta = _ok(client.get(f"/api/forms/fill/{token}"))
    assert meta["closed"] is True and meta["can_submit"] is False
    r = _submit(client, d, 0, b'{"first": "late"}', "application/json")
    assert r.status_code == 410 and r.json()["detail"]["code"] == "closed"
    # closing by hand works the same way
    d2 = _distribute(client, [{"email": "c@example.com"}])
    assert _ok(client.post(f"/api/forms/distributions/{d2['id']}/close"))["closed"] is True
    assert _submit(client, d2, 0, b'{"first": "x"}', "application/json").status_code == 410
    assert client.post(f"/api/forms/distributions/{d2['id']}/remind").status_code == 409


def test_remind_and_add_recipients(client):
    d = _distribute(client)
    assert _ok(_submit(client, d, 0, b'{"first": "Ann"}', "application/json"))["ok"]
    n = len(mailer.outbox())
    res = _ok(client.post(f"/api/forms/distributions/{d['id']}/remind", json={"message": "Friendly nudge"}))
    assert [x["email"] for x in res["reminded"]] == ["bob@example.com"]
    msgs = _outbox_since(n)
    assert len(msgs) == 1 and msgs[0]["To"] == "bob@example.com" and "Reminder" in msgs[0]["Subject"]
    assert "Friendly nudge" in _body(msgs[0])
    res = _ok(client.post(f"/api/forms/distributions/{d['id']}/remind"))
    assert res["reminded"] == [] and res["skipped"][0]["reason"] == "reminded_recently"
    tracker = _ok(client.get(f"/api/forms/distributions/{d['id']}"))
    bob = next(r for r in tracker["recipients"] if r["email"] == "bob@example.com")
    assert bob["reminders"] == 1 and bob["reminded_at"] and bob["status"] == "pending"

    n = len(mailer.outbox())
    res = _ok(
        client.post(
            f"/api/forms/distributions/{d['id']}/recipients",
            json={"recipients": [{"email": "Cat@Example.com"}, {"email": "bob@example.com"}]},
        )
    )
    assert [r["email"] for r in res["recipients"]] == ["cat@example.com"] and res["skipped"] == ["bob@example.com"]
    assert len(_outbox_since(n)) == 1
    assert _ok(client.get(f"/api/forms/distributions/{d['id']}"))["counts"]["total"] == 3


def test_export_csv_and_xlsx(client):
    d = _distribute(client)
    _ok(_submit(client, d, 0, b'{"first": "=HYPERLINK(1)", "qty": "2"}', "application/json"))
    _ok(
        _submit(client, d, 1, urlencode({"first": "Bob", "agree": "Yes"}).encode(), "application/x-www-form-urlencoded")
    )
    r = client.get(f"/api/forms/distributions/{d['id']}/export?format=csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][:3] == ["name", "email", "submitted"] and rows[0][3:6] == ["first", "qty", "agree"]
    assert len(rows) == 3
    ann = next(x for x in rows[1:] if x[1] == "ann@example.com")
    assert ann[3] == "'=HYPERLINK(1)" and ann[4] == "2"  # formula injection neutralised
    r = client.get(f"/api/forms/distributions/{d['id']}/export?format=xlsx")
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    ws = wb.active
    values = list(ws.values)
    assert values[0][:4] == ("name", "email", "submitted", "first") and len(values) == 3
    assert client.get(f"/api/forms/distributions/{d['id']}/export?format=pdf").status_code == 422


def test_delete_distribution(client):
    d = _distribute(client, [{"email": "del@example.com"}])
    token = _token(d["deliveries"][0]["link"])
    folder = fd._root()
    assert folder.exists()
    assert _ok(client.delete(f"/api/forms/distributions/{d['id']}"))["deleted"] is True
    assert client.get(f"/api/forms/distributions/{d['id']}").status_code == 404
    assert client.get(f"/api/forms/fill/{token}").status_code == 404


def test_public_rate_limit(client, monkeypatch):
    d = _distribute(client, [{"email": "rl@example.com"}])
    token = _token(d["deliveries"][0]["link"])
    monkeypatch.setattr(fd.dist_settings, "rate_burst", 2)
    monkeypatch.setattr(fd.dist_settings, "rate_per_second", 0.001)
    fd.limiter.reset()
    codes = [client.get(f"/api/forms/fill/{token}").status_code for _ in range(4)]
    assert codes[:2] == [200, 200] and codes[-1] == 429


def test_owner_scoping(aclient):
    signup(aclient, "owner@example.com", "Owner")
    d = _distribute(aclient, [{"email": "x@example.com"}])
    assert d["counts"]["total"] == 1
    signup(aclient, "intruder@example.com", "Intruder")
    assert aclient.get(f"/api/forms/distributions/{d['id']}").status_code == 404
    assert aclient.get(f"/api/forms/distributions/{d['id']}/export").status_code == 404
    assert aclient.post(f"/api/forms/distributions/{d['id']}/remind").status_code == 404
    assert aclient.delete(f"/api/forms/distributions/{d['id']}").status_code == 404
    assert aclient.get("/api/forms/distributions").json()["items"] == []
    aclient.headers.pop("Authorization", None)
    assert aclient.get("/api/forms/distributions").status_code == 401
    # the public link still works without an account
    token = _token(d["deliveries"][0]["link"])
    assert aclient.get(f"/api/forms/fill/{token}").status_code == 200


def test_distribute_from_library(client):
    f = upload(client, download(client, {"download_url": f"/api/files/{_form(client)}/download"}), "lib-form.pdf")
    doc = _ok(client.post("/api/library/documents/import", json={"file_id": f["file_id"]}))
    d = _ok(
        client.post(
            "/api/forms/distributions",
            json={"library_doc_id": doc["id"], "recipients": [{"email": "lib@example.com"}]},
        )
    )
    assert d["library_doc_id"] == doc["id"] and d["fields"] == ["first", "qty", "agree"]
    r = client.post(
        "/api/forms/distributions",
        json={"library_doc_id": "00000000-0000-0000-0000-000000000000", "recipients": [{"email": "a@example.com"}]},
    )
    assert r.status_code == 404


def test_doctype_refused_anywhere_in_body(client):
    d = _distribute(client, [{"email": "a@example.com"}])
    padded = (
        b'<?xml version="1.0"?><!--' + b"x" * 5000 + b'--><!DOCTYPE x [<!ENTITY a "PWNED">]>'
        b'<xfdf xmlns="http://ns.adobe.com/xfdf/"><fields><field name="first"><value>&a;</value></field>'
        b"</fields></xfdf>"
    )
    r = _submit(client, d, 0, padded, "application/vnd.adobe.xfdf")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "bad_xml"
    utf16 = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY a "P">]><xfdf/>'.encode("utf-16")
    assert _submit(client, d, 0, utf16, "application/xml").status_code == 422
    tracker = _ok(client.get(f"/api/forms/distributions/{d['id']}"))
    assert tracker["counts"]["responded"] == 0


def test_concurrent_submits_store_one_response(client):
    from concurrent.futures import ThreadPoolExecutor

    d = _distribute(client, [{"email": "a@example.com"}], allow_resubmit=False)
    with ThreadPoolExecutor(8) as pool:
        codes = list(
            pool.map(lambda i: _submit(client, d, 0, b'{"first": "x%d"}' % i, "application/json").status_code, range(8))
        )
    assert codes.count(200) == 1 and codes.count(409) == 7, codes
    tracker = _ok(client.get(f"/api/forms/distributions/{d['id']}"))
    assert len(tracker["responses"]) == 1 and tracker["counts"]["responded"] == 1


def test_resubmit_updates_single_row(client):
    d = _distribute(client, [{"email": "a@example.com"}])
    for v in (b"one", b"two"):
        _ok(_submit(client, d, 0, b'{"first": "' + v + b'"}', "application/json"))
    tracker = _ok(client.get(f"/api/forms/distributions/{d['id']}"))
    assert len(tracker["responses"]) == 1 and tracker["responses"][0]["submissions"] == 2


def test_line_breaks_are_stripped_from_titles_and_names(client):
    d = _distribute(
        client,
        [{"email": "ann@example.com", "name": "Ann\r\nX: 1"}],
        title="T\r\nBcc: evil@x.com",
        message="Line one\r\nLine two",
    )
    assert d["title"] == "T Bcc: evil@x.com"
    tracker = _ok(client.get(f"/api/forms/distributions/{d['id']}"))
    assert tracker["recipients"][0]["name"] == "Ann X: 1"
    assert tracker["message"] == "Line one\nLine two"
