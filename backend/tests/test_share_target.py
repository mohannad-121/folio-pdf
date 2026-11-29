"""POST /share-target: the PWA share target served without a service worker (app.main)."""

from __future__ import annotations

import io
from urllib.parse import parse_qs, urlparse

from .conftest import make_pdf

PNG = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + b"\x00" * 64


def _post(client, files=None, data=None):
    return client.post("/share-target", files=files or [], data=data or {}, follow_redirects=False)


def test_one_pdf_opens_the_viewer(client):
    r = _post(client, files=[("file", ("shared.pdf", io.BytesIO(make_pdf(1)), "application/pdf"))])
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/view/")
    file_id = loc.rsplit("/", 1)[1]
    meta = client.get(f"/api/files/{file_id}").json()
    assert meta["name"] == "shared.pdf"


def test_several_files_go_to_received_page(client):
    r = _post(
        client,
        files=[
            ("file", ("a.pdf", io.BytesIO(make_pdf(1)), "application/pdf")),
            ("file", ("b.pdf", io.BytesIO(make_pdf(2)), "application/pdf")),
            ("file", ("photo.png", io.BytesIO(PNG), "image/png")),
        ],
    )
    assert r.status_code == 303
    url = urlparse(r.headers["location"])
    assert url.path == "/capture/received"
    ids = parse_qs(url.query)["ids"][0].split(",")
    assert len(ids) == 3
    names = [client.get(f"/api/files/{i}").json()["name"] for i in ids]
    assert names == ["a.pdf", "b.pdf", "photo.png"]


def test_single_image_goes_to_received_page(client):
    r = _post(client, files=[("file", ("p.png", io.BytesIO(PNG), "image/png"))])
    assert r.status_code == 303
    assert r.headers["location"].startswith("/capture/received?ids=")


def test_empty_share(client):
    r = _post(client, data={"title": "nothing"})
    assert r.status_code == 303
    assert r.headers["location"] == "/capture/received?error=empty"


def test_shared_link_opens_from_url(client):
    r = _post(client, data={"text": "Look at https://example.com/report.pdf please"})
    assert r.status_code == 303
    assert r.headers["location"] == "/view?url=https%3A%2F%2Fexample.com%2Freport.pdf"


def test_unsupported_types_are_refused(client):
    r = _post(client, files=[("file", ("evil.exe", io.BytesIO(b"MZ\x90\x00" * 50), "application/pdf"))])
    assert r.status_code == 303
    assert r.headers["location"] == "/capture/received?error=unsupported"


def test_html_containing_pdf_marker_is_not_a_pdf(client):
    body = b"<html><script>alert(1)</script>%PDF-1.4"
    r = _post(client, files=[("file", ("p.html", io.BytesIO(body), "application/pdf"))])
    assert r.status_code == 303
    assert r.headers["location"] == "/capture/received?error=unsupported"


def test_pdf_with_small_binary_prefix_is_accepted(client):
    body = b"\xef\xbb\xbf\r\n" + make_pdf(1)
    r = _post(client, files=[("file", ("bom.pdf", io.BytesIO(body), "application/pdf"))])
    assert r.status_code == 303 and r.headers["location"].startswith("/view/")


def test_oversize_is_rejected_and_cleaned_up(client, monkeypatch):
    from app.config import settings
    from app.storage import store

    before = {p.name for p in store.root.iterdir()} if hasattr(store, "root") else None
    monkeypatch.setattr(settings, "max_upload_bytes", 2048)
    r = _post(
        client,
        files=[
            ("file", ("small.png", io.BytesIO(PNG), "image/png")),
            ("file", ("big.pdf", io.BytesIO(make_pdf(3)), "application/pdf")),
        ],
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/capture/received?error=too_large"
    if before is not None:
        assert {p.name for p in store.root.iterdir()} == before
