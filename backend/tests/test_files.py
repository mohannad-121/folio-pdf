import pytest

from .conftest import download, make_pdf, upload


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_upload_info_download(client, sample_pdf):
    f = upload(client, sample_pdf)
    assert f["name"] == "sample.pdf"
    assert f["page_count"] == 3
    assert download(client, f) == sample_pdf
    r = client.get(f"/api/files/{f['file_id']}")
    assert r.json()["file_id"] == f["file_id"]


def test_pdf_info_and_render(client, uploaded):
    fid = uploaded["file_id"]
    info = client.get(f"/api/files/{fid}/pdf-info").json()
    assert info["page_count"] == 3
    assert info["has_text"] is True
    assert len(info["pages"]) == 3
    img = client.get(f"/api/files/{fid}/pages/1/render?scale=0.5")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"
    assert client.get(f"/api/files/{fid}/pages/99/render").status_code == 404


def test_text_and_search(client, uploaded):
    fid = uploaded["file_id"]
    text = client.get(f"/api/files/{fid}/text?pages=2").json()
    assert len(text) == 1 and "page 2" in text[0]["text"]
    hits = client.get(f"/api/files/{fid}/search", params={"q": "lazy dog"}).json()
    assert hits["count"] == 3


def test_bad_ids(client):
    assert client.get("/api/files/not-an-id").status_code == 400
    assert client.get("/api/files/" + "0" * 32).status_code == 404
    assert client.get("/api/jobs/nope").status_code == 404


def test_non_pdf_rejected_by_pdf_info(client):
    f = upload(client, b"just text", "note.txt", "text/plain")
    assert client.get(f"/api/files/{f['file_id']}/pdf-info").status_code == 400


def test_page_spec():
    from app.schemas import parse_page_spec

    assert parse_page_spec("all", 4) == [0, 1, 2, 3]
    assert parse_page_spec("1-2,4", 4) == [0, 1, 3]
    assert parse_page_spec("3-", 5) == [2, 3, 4]
    assert parse_page_spec("odd", 5) == [0, 2, 4]
    assert parse_page_spec("last", 5) == [4]
    assert make_pdf(1)[:4] == b"%PDF"


# ---- open from URL ----------------------------------------------------------------------------


def _mock_from_url(monkeypatch, handler, resolve_to="93.184.216.34"):
    import httpx

    from app.routers import files as files_router

    monkeypatch.setattr(files_router, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(files_router, "_resolve_host", lambda host: [resolve_to])


def test_from_url_downloads_pdf_pinned_to_resolved_ip(client, monkeypatch):
    import httpx

    pdf = make_pdf(3)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/go":
            return httpx.Response(302, headers={"location": "/docs/report.pdf?v=2"})
        if request.url.path == "/docs/report.pdf":
            return httpx.Response(200, content=pdf, headers={"content-type": "application/octet-stream"})
        return httpx.Response(404)

    _mock_from_url(monkeypatch, handler)
    r = client.post("/api/files/from-url", json={"url": "https://files.example.test/go"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["name"] == "report.pdf"
    assert out["content_type"] == "application/pdf"
    assert out["page_count"] == 3
    assert download(client, out) == pdf
    # Both hops connected to the vetted IP, with the real host carried in the Host header.
    assert [str(req.url.host) for req in seen] == ["93.184.216.34", "93.184.216.34"]
    assert all(req.headers["host"] == "files.example.test" for req in seen)
    assert seen[0].extensions.get("sni_hostname") == "files.example.test"


def test_from_url_sniffs_pdf_without_extension(client, monkeypatch):
    import httpx

    pdf = make_pdf(1)
    _mock_from_url(monkeypatch, lambda req: httpx.Response(200, content=pdf, headers={"content-type": "text/html"}))
    out = client.post("/api/files/from-url", json={"url": "http://cdn.example.test/view?id=42"}).json()
    assert out["name"] == "view.pdf"
    assert out["content_type"] == "application/pdf"
    out = client.post("/api/files/from-url", json={"url": "http://cdn.example.test/x", "name": "Quarterly"}).json()
    assert out["name"] == "Quarterly.pdf"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/secret.pdf",
        "http://10.0.0.8/x.pdf",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/x.pdf",
        "http://localhost:8000/api/health",
        "http://192.168.1.1/",
        "ftp://files.example.test/a.pdf",
        "file:///etc/passwd",
        "http://user:pw@files.example.test/a.pdf",
    ],
)
def test_from_url_blocks_private_and_odd_urls(client, monkeypatch, url):
    import httpx

    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, content=b"%PDF-1.4 nope")

    _mock_from_url(monkeypatch, handler)
    r = client.post("/api/files/from-url", json={"url": url})
    assert r.status_code == 400, r.text
    assert calls == []


def test_from_url_blocks_hosts_resolving_to_private_and_private_redirects(client, monkeypatch):
    import httpx

    _mock_from_url(monkeypatch, lambda req: httpx.Response(200, content=b"%PDF-1.4"), resolve_to="10.1.2.3")
    r = client.post("/api/files/from-url", json={"url": "https://evil.example.test/a.pdf"})
    assert r.status_code == 400
    assert "private" in r.json()["detail"]

    def redirecting(req):
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})

    _mock_from_url(monkeypatch, redirecting)
    r = client.post("/api/files/from-url", json={"url": "https://ok.example.test/a.pdf"})
    assert r.status_code == 400


def test_from_url_limits_redirects_size_and_errors(client, monkeypatch):
    import httpx

    from app.config import settings

    _mock_from_url(monkeypatch, lambda req: httpx.Response(302, headers={"location": "/again"}))
    r = client.post("/api/files/from-url", json={"url": "https://loop.example.test/a"})
    assert r.status_code == 400 and "redirect" in r.json()["detail"].lower()

    monkeypatch.setattr(settings, "max_upload_bytes", 2048)
    big = make_pdf(1) + b"\0" * 4096
    _mock_from_url(monkeypatch, lambda req: httpx.Response(200, content=big))
    assert client.post("/api/files/from-url", json={"url": "https://big.example.test/a.pdf"}).status_code == 413

    _mock_from_url(monkeypatch, lambda req: httpx.Response(200, content=big, headers={"content-length": str(len(big))}))
    assert client.post("/api/files/from-url", json={"url": "https://big.example.test/a.pdf"}).status_code == 413

    _mock_from_url(monkeypatch, lambda req: httpx.Response(404))
    r = client.post("/api/files/from-url", json={"url": "https://missing.example.test/a.pdf"})
    assert r.status_code == 400 and "404" in r.json()["detail"]


def test_is_public_address():
    from app.routers.files import is_public_address

    assert is_public_address("93.184.216.34")
    assert is_public_address("2606:4700::1111")
    private = ["127.0.0.1", "10.0.0.1", "172.16.5.5", "192.168.0.1", "169.254.1.1", "0.0.0.0"]
    private += ["::1", "fe80::1", "fd00::1", "::ffff:127.0.0.1", "224.0.0.1"]
    for ip in private:
        assert not is_public_address(ip), ip


def test_is_public_address_blocks_carrier_nat_and_special_ranges():
    from app.routers.files import is_public_address

    for ip in ["100.64.0.1", "100.127.255.254", "198.18.0.1", "192.0.2.10", "::ffff:100.64.0.1", "2002:0a00:0001::1"]:
        assert not is_public_address(ip), ip


def test_from_url_blocks_carrier_nat_literal_and_dns(client, monkeypatch):
    import httpx

    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, content=make_pdf(1))

    _mock_from_url(monkeypatch, handler)
    assert client.post("/api/files/from-url", json={"url": "http://100.64.0.1/a.pdf"}).status_code == 400
    _mock_from_url(monkeypatch, handler, resolve_to="100.100.1.1")
    assert client.post("/api/files/from-url", json={"url": "https://cgnat.example.test/a.pdf"}).status_code == 400
    assert calls == []


def test_from_url_redirect_without_location_is_an_error(client, monkeypatch):
    import httpx

    _mock_from_url(monkeypatch, lambda req: httpx.Response(302, content=b"%PDF-1.4 not a document"))
    r = client.post("/api/files/from-url", json={"url": "https://odd.example.test/noloc"})
    assert r.status_code == 400 and "redirect" in r.json()["detail"].lower()
    _mock_from_url(monkeypatch, lambda req: httpx.Response(304))
    assert client.post("/api/files/from-url", json={"url": "https://odd.example.test/cached"}).status_code == 400


def test_sniff_only_treats_riff_webp_as_webp():
    from app.routers.files import sniff_content_type

    webp = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\0" * 20
    wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 20
    assert sniff_content_type(webp, "", "pic") == ("image/webp", "pic.webp")
    ctype, name = sniff_content_type(wav, "audio/wav", "sound")
    assert ctype == "audio/wav" and not name.endswith(".webp")
    assert sniff_content_type(wav, "", "sound.wav")[0] != "image/webp"


def test_from_url_total_timeout_covers_slow_bodies(client, monkeypatch):
    import time

    import httpx

    from app.routers import files as files_router

    monkeypatch.setattr(files_router, "FROM_URL_TIMEOUT", 0.3)

    def drip():
        yield b"%PDF-1.4\n"
        for _ in range(20):
            time.sleep(0.05)
            yield b"x" * 10

    _mock_from_url(monkeypatch, lambda req: httpx.Response(200, content=drip()))
    started = time.monotonic()
    r = client.post("/api/files/from-url", json={"url": "https://slow.example.test/a.pdf"})
    assert r.status_code == 504, r.text
    assert time.monotonic() - started < 0.9


def test_print_module_probe_contract(client):
    """The viewer's Print dialog probes POST /api/printing/prepare with an empty body: a missing
    module answers 404 or 405 (browser printing), an installed one 422 (validation), never 5xx."""
    r = client.post("/api/printing/prepare", json={})
    assert r.status_code in (404, 405, 422)
    if r.status_code in (404, 405):
        assert r.json().get("detail") in ("Not Found", "Method Not Allowed")


def test_unknown_api_post_is_404_or_405(client):
    """PrintDialog's routeMissing() treats these two answers as "module not installed"."""
    r = client.post("/api/no-such-module/prepare", json={})
    assert r.status_code in (404, 405)
    assert r.json().get("detail") in ("Not Found", "Method Not Allowed")


def test_print_dialog_booklet_and_outline_contract(client):
    """The Print dialog's "Print as booklet" posts {file_id, password: null} to the booklet
    route, and its "Bookmarked pages" range reads the outline pages from pdf-info."""
    import pymupdf

    doc = pymupdf.open(stream=make_pdf(5), filetype="pdf")
    doc.set_toc([[1, "Intro", 1], [2, "Detail", 4]])
    data = doc.tobytes()
    doc.close()
    f = upload(client, data, "outlined.pdf")
    info = client.get(f"/api/files/{f['file_id']}/pdf-info").json()
    assert [o["page"] for o in info["outline"]] == [1, 4]
    r = client.post("/api/organize/booklet", json={"file_id": f["file_id"], "password": None})
    assert r.status_code == 200, r.text
    out = r.json()["outputs"][0]
    # 5 pages pad to 8 -> 4 sides of 2-up sheets.
    assert out["page_count"] == 4


# ---- job webhooks -----------------------------------------------------------------------------


def _mock_webhooks(monkeypatch, handler, resolve_to="93.184.216.34"):
    import httpx

    from app import jobs as jobs_mod

    monkeypatch.setattr(jobs_mod, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(jobs_mod, "_resolve_host", lambda host: [resolve_to])
    monkeypatch.setattr(jobs_mod, "WEBHOOK_BACKOFF", (0.0, 0.0, 0.0))


def _wait_deliveries(client, job_id, timeout=20.0):
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        d = client.get(f"/api/jobs/{job_id}/deliveries").json()
        if d["status"] != "pending":
            return d
        time.sleep(0.05)
    raise AssertionError("webhook delivery did not finish")


def _repair(client, file_id, **extra):
    r = client.post("/api/optimize/repair", json={"file_id": file_id, **extra})
    assert r.status_code == 200, r.text
    return r.json()["job_id"]


def test_webhook_delivered_signed_via_request_body(client, uploaded, monkeypatch):
    import hashlib
    import hmac
    import json

    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    _mock_webhooks(monkeypatch, handler)
    job_id = _repair(
        client,
        uploaded["file_id"],
        callback_url="https://hooks.example.test/folio?x=1",
        callback_secret="s3cret-for-tests",
    )
    d = _wait_deliveries(client, job_id)
    assert d["status"] == "delivered"
    assert d["callback_url"] == "https://hooks.example.test/folio?x=1"
    assert len(d["attempts"]) == 1
    assert d["attempts"][0]["status_code"] == 200 and d["attempts"][0]["signed"]

    req = seen[0]
    # Pinned to the vetted IP; the real host travels in Host / SNI.
    assert req.url.host == "93.184.216.34" and req.url.path == "/folio" and req.url.params["x"] == "1"
    assert req.headers["host"] == "hooks.example.test"
    assert req.extensions.get("sni_hostname") == "hooks.example.test"
    payload = json.loads(req.content)
    assert payload["job_id"] == job_id and payload["state"] == "done" and payload["result"]["outputs"]
    assert req.headers["x-folio-event"] == "job.done"
    assert req.headers["x-folio-job-id"] == job_id
    expected = "sha256=" + hmac.new(b"s3cret-for-tests", req.content, hashlib.sha256).hexdigest()
    assert req.headers["x-folio-signature"] == expected


def test_webhook_retries_with_backoff_then_succeeds(client, uploaded, monkeypatch):
    import httpx

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError("refused")
        if len(calls) == 2:
            return httpx.Response(503)
        return httpx.Response(204)

    _mock_webhooks(monkeypatch, handler)
    monkeypatch.setenv("FOLIO_WEBHOOK_SECRET", "server-wide-secret")
    d = _wait_deliveries(client, _repair(client, uploaded["file_id"], callback_url="https://h.example.test/"))
    assert d["status"] == "delivered"
    assert [a["attempt"] for a in d["attempts"]] == [1, 2, 3]
    assert d["attempts"][0]["error"].startswith("ConnectError")
    assert d["attempts"][1]["status_code"] == 503
    assert all(a["signed"] for a in d["attempts"])  # FOLIO_WEBHOOK_SECRET fallback
    assert "x-folio-signature" in calls[-1].headers


def test_webhook_gives_up_after_three_retries_and_on_4xx(client, uploaded, monkeypatch):
    import httpx

    _mock_webhooks(monkeypatch, lambda req: httpx.Response(500))
    monkeypatch.delenv("FOLIO_WEBHOOK_SECRET", raising=False)
    d = _wait_deliveries(client, _repair(client, uploaded["file_id"], callback_url="https://h.example.test/"))
    assert d["status"] == "failed" and len(d["attempts"]) == 4  # 1 try + 3 retries
    assert not d["attempts"][0]["signed"]

    _mock_webhooks(monkeypatch, lambda req: httpx.Response(410))
    d = _wait_deliveries(client, _repair(client, uploaded["file_id"], callback_url="https://h.example.test/"))
    assert d["status"] == "failed" and len(d["attempts"]) == 1  # a 4xx is not retried


def test_webhook_on_job_error_and_explicit_submit_args(client, monkeypatch):
    import json

    import httpx

    from app.jobs import jobs

    got = []

    def handler(req):
        got.append(json.loads(req.content))
        return httpx.Response(200)

    _mock_webhooks(monkeypatch, handler)

    def boom(progress):
        raise RuntimeError("kaput")

    job = jobs.submit(boom, callback_url="https://h.example.test/hook")
    d = _wait_deliveries(client, job.job_id)
    assert d["status"] == "delivered"
    assert got[0]["state"] == "error" and "kaput" in got[0]["error"]


@pytest.mark.parametrize(
    "url,resolve_to",
    [
        ("http://127.0.0.1/hook", "127.0.0.1"),
        ("http://169.254.169.254/latest", "169.254.169.254"),
        ("https://intranet.example.test/hook", "10.1.2.3"),  # public-looking name, private DNS answer
        ("https://cgnat.example.test/hook", "100.64.0.9"),
        ("http://localhost:8000/hook", "93.184.216.34"),
        ("http://[::ffff:127.0.0.1]/hook", "127.0.0.1"),
    ],
)
def test_webhook_ssrf_blocked(client, uploaded, monkeypatch, url, resolve_to):
    import httpx

    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200)

    _mock_webhooks(monkeypatch, handler, resolve_to=resolve_to)
    d = _wait_deliveries(client, _repair(client, uploaded["file_id"], callback_url=url))
    assert d["status"] == "failed" and len(d["attempts"]) == 1  # blocked attempts are not retried
    assert d["attempts"][0]["error"].startswith("Blocked")
    assert calls == []


def test_webhook_rejects_bad_callback_url_up_front(client, uploaded):
    for bad in ["ftp://example.com/x", "not a url", "https://user:pw@example.com/"]:
        r = client.post("/api/optimize/repair", json={"file_id": uploaded["file_id"], "callback_url": bad})
        assert r.status_code == 400, bad
        assert "callback_url" in r.json()["detail"]


def test_webhook_redirect_not_followed(client, uploaded, monkeypatch):
    import httpx

    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(302, headers={"location": "http://10.0.0.1/"})

    _mock_webhooks(monkeypatch, handler)
    d = _wait_deliveries(client, _repair(client, uploaded["file_id"], callback_url="https://h.example.test/"))
    assert d["status"] == "failed" and len(calls) == 1
    assert "Redirects" in d["attempts"][0]["error"]


def test_job_without_callback_has_no_deliveries(client, uploaded):
    job_id = _repair(client, uploaded["file_id"])
    d = client.get(f"/api/jobs/{job_id}/deliveries").json()
    assert d == {"job_id": job_id, "callback_url": None, "status": "none", "attempts": []}
    assert client.get("/api/jobs/nope/deliveries").status_code == 404


def test_callback_does_not_leak_between_requests(client, uploaded, monkeypatch):
    import httpx

    _mock_webhooks(monkeypatch, lambda req: httpx.Response(200))
    first = _repair(client, uploaded["file_id"], callback_url="https://h.example.test/")
    second = _repair(client, uploaded["file_id"])
    _wait_deliveries(client, first)
    assert client.get(f"/api/jobs/{second}/deliveries").json()["status"] == "none"


def test_webhook_uses_owner_stored_secret(client, uploaded, monkeypatch):
    import hashlib
    import hmac

    import httpx

    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200)

    from app.config import settings

    monkeypatch.setattr(settings, "supabase_url", "")  # self-hosted: the secret is keyed by the caller
    _mock_webhooks(monkeypatch, handler)
    monkeypatch.delenv("FOLIO_WEBHOOK_SECRET", raising=False)
    r = client.put("/api/developer/webhook-secret", json={"secret": "owner-secret-0123456789"})
    assert r.status_code == 200, r.text
    try:
        d = _wait_deliveries(client, _repair(client, uploaded["file_id"], callback_url="https://h.example.test/"))
        assert d["status"] == "delivered"
        expected = "sha256=" + hmac.new(b"owner-secret-0123456789", seen[0].content, hashlib.sha256).hexdigest()
        assert seen[0].headers["x-folio-signature"] == expected
    finally:
        client.delete("/api/developer/webhook-secret")


def test_signer_certificate_trusts_only_the_picked_signer(client):
    """Trusting one signature card must not also trust the document's other signers."""
    pw = "correct-horse"

    def gen(cn: str) -> dict:
        r = client.post("/api/certs/ids/generate", json={"common_name": cn, "password": pw})
        assert r.status_code == 200, r.text
        return r.json()["data"]

    alice, bob = gen("Alice Signer"), gen("Bob Signer")
    pdf = upload(client, make_pdf(1))
    r1 = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": alice["id"], "password": pw,
                                              "visible": False})
    assert r1.status_code == 200, r1.text
    r2 = client.post("/api/certs/sign", json={"file_id": r1.json()["outputs"][0]["file_id"], "id": bob["id"],
                                              "password": pw, "visible": False})
    assert r2.status_code == 200, r2.text
    signed = r2.json()["outputs"][0]["file_id"]
    first = r1.json()["data"]["field_name"]

    r = client.post(f"/api/files/{signed}/signer-certificate", json={"field_name": first})
    assert r.status_code == 200, r.text
    cert = r.json()
    assert cert["name"].endswith(".pem") and b"BEGIN CERTIFICATE" in download(client, cert)
    t = client.post("/api/certs/trust", json={"cert_file_id": cert["file_id"], "trust": {"signatures": True}})
    assert t.status_code == 200, t.text
    added = t.json()["data"]["added"]
    assert [a["common_name"] for a in added] == ["Alice Signer"]
    trusted = {s["field_name"]: s["trusted"] for s in
               client.post("/api/certs/verify", json={"file_id": signed}).json()["data"]["signatures"]}
    assert trusted[first] is True and trusted[r2.json()["data"]["field_name"]] is False

    missing = client.post(f"/api/files/{signed}/signer-certificate", json={"field_name": "Nope"})
    assert missing.status_code == 404


def test_inline_html_is_forced_to_attachment(client):
    f = upload(client, b"<html><script>alert(1)</script></html>", name="evil.html", ctype="text/html")
    r = client.get(f"/api/files/{f['file_id']}/download?inline=true")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/octet-stream")
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "sandbox; default-src 'none'"


def test_inline_pdf_stays_inline(client, sample_pdf):
    f = upload(client, sample_pdf)
    r = client.get(f"/api/files/{f['file_id']}/download?inline=true")
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" in r.headers
    r = client.get(f"/api/files/{f['file_id']}/download")
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["content-security-policy"] == "sandbox; default-src 'none'"


def _active_pdf() -> bytes:
    import io

    import pikepdf

    doc = pymupdf_open(make_pdf(1))
    doc.embfile_add("payload.exe", b"MZ\x90\x00", filename="payload.exe")
    page = doc[0]
    page.insert_link({"kind": 3, "from": pymupdf_rect(50, 50, 150, 80), "file": "calc.exe"})  # LINK_LAUNCH
    data = doc.tobytes()
    doc.close()
    with pikepdf.open(io.BytesIO(data)) as pdf:
        js = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert('hi')"))
        pdf.Root.OpenAction = pdf.make_indirect(js)
        out = io.BytesIO()
        pdf.save(out)
        return out.getvalue()


def pymupdf_open(data: bytes):
    import pymupdf

    return pymupdf.open(stream=data, filetype="pdf")


def pymupdf_rect(*a):
    import pymupdf

    return pymupdf.Rect(*a)


def test_active_content_reports_scripts_launch_and_embedded_files(client):
    f = upload(client, _active_pdf(), "active.pdf")
    r = client.get(f"/api/files/{f['file_id']}/active-content")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["javascript"] >= 1 and d["launch"] >= 1 and d["embedded_files"] >= 1
    assert d["has_active_content"] is True and d["origin"] is None and d["policy"] is None

    plain = upload(client, make_pdf(1), "plain.pdf")
    d = client.get(f"/api/files/{plain['file_id']}/active-content").json()
    assert d["has_active_content"] is False and d["javascript"] == 0 and d["embedded_files"] == 0


def test_origin_marker_roundtrip(client):
    from app.routers import files as files_router

    f = upload(client, make_pdf(1), "downloaded.pdf")
    files_router.mark_origin(f["file_id"], "internet", "example.com")
    files_router.mark_origin(f["file_id"], "bogus")  # ignored
    d = client.get(f"/api/files/{f['file_id']}/active-content").json()
    assert d["origin"] == {"origin": "internet", "detail": "example.com"}


def test_active_content_accepts_password_header(client):
    import pymupdf

    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="open-me", owner_pw="owner-pw")
    f = upload(client, data, "locked.pdf")
    assert client.get(f"/api/files/{f['file_id']}/active-content").status_code == 401
    r = client.get(f"/api/files/{f['file_id']}/active-content", headers={"X-PDF-Password": "open-me"})
    assert r.status_code == 200, r.text
    assert r.json()["has_active_content"] is False


def test_inline_pdf_csp_forbids_scripts(client):
    f = upload(client, make_pdf(1), "doc.pdf")
    r = client.get(f"/api/files/{f['file_id']}/download?inline=true")
    csp = r.headers["content-security-policy"]
    assert "script-src 'none'" in csp and "form-action 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
