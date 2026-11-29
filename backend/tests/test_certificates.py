from __future__ import annotations

import io
import os
import socket

import pymupdf
import pytest

from .conftest import download, make_pdf, upload

PW = "correct-horse"


def out_doc(client, res: dict, idx: int = 0) -> pymupdf.Document:
    return pymupdf.open("pdf", download(client, res["outputs"][idx]))


def gen_id(client, cn: str = "Ada Lovelace", **kw) -> dict:
    body = {"common_name": cn, "org": "Analytical Engines", "email": "ada@example.com", "country": "GB",
            "password": PW, **kw}
    r = client.post("/api/certs/ids/generate", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def verify(client, file_id: str, **kw) -> dict:
    r = client.post("/api/certs/verify", json={"file_id": file_id, **kw})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def form_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Application form", fontsize=18)
    w = pymupdf.Widget()
    w.field_name = "applicant"
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.rect = pymupdf.Rect(72, 100, 300, 120)
    w.field_value = ""
    page.add_widget(w)
    data = doc.tobytes()
    doc.close()
    return data


def test_generate_with_ca_list_default_export_and_delete(client):
    res = gen_id(client, "Chain Tester", with_ca=True, key="ec-p256", make_default=True)
    names = [o["name"] for o in res["outputs"]]
    assert names[0].endswith(".p12") and names[1].endswith("CA.cer")
    data = res["data"]
    assert data["chain_length"] == 2 and data["self_signed"] is False and data["is_default"] is True
    assert "CN=Chain Tester" in data["subject"] and "Signing CA" in data["issuer"]
    assert data["key_type"].startswith("EC") and "digital_signature" in data["key_usage"]

    # the .p12 output opens with the password and carries the CA chain
    from cryptography.hazmat.primitives.serialization import pkcs12

    key, cert, cas = pkcs12.load_key_and_certificates(download(client, res["outputs"][0]), PW.encode())
    assert key is not None and len(cas) == 1 and cas[0].subject == cert.issuer

    listing = client.get("/api/certs/ids").json()
    ids = {i["id"]: i for i in listing["ids"]}
    assert data["id"] in ids and listing["default"] == data["id"]
    assert "p12_enc" not in ids[data["id"]] and PW not in str(listing)

    # export: wrong password rejected, right one works; public chain export needs the password too
    assert client.post("/api/certs/ids/export", json={"id": data["id"], "password": "nope"}).status_code == 400
    r = client.post("/api/certs/ids/export", json={"id": data["id"], "password": PW, "format": "pem"})
    assert r.status_code == 200 and download(client, r.json()["outputs"][0]).count(b"BEGIN CERTIFICATE") == 2

    # change password -> old fails, new works
    body = {"id": data["id"], "password": PW, "new_password": "n3w-pass"}
    r = client.post("/api/certs/ids/change-password", json=body)
    assert r.status_code == 200, r.text
    assert client.post("/api/certs/ids/export", json={"id": data["id"], "password": PW}).status_code == 400
    r = client.post("/api/certs/ids/export", json={"id": data["id"], "password": "n3w-pass"})
    assert r.status_code == 200
    pkcs12.load_key_and_certificates(download(client, r.json()["outputs"][0]), b"n3w-pass")

    assert client.delete(f"/api/certs/ids/{data['id']}").status_code == 200
    assert data["id"] not in {i["id"] for i in client.get("/api/certs/ids").json()["ids"]}
    assert client.delete(f"/api/certs/ids/{data['id']}").status_code == 404


def test_import_p12_validates_password_and_rejects_duplicates(client):
    r = client.post(
        "/api/sign/self-signed-cert", json={"common_name": "Imported Person", "password": "secret1"}
    )
    p12 = r.json()["outputs"][0]
    bad = client.post("/api/certs/ids", json={"p12_file_id": p12["file_id"], "password": "wrong"})
    assert bad.status_code == 400 and "password" in bad.json()["detail"]
    ok = client.post("/api/certs/ids", json={"p12_file_id": p12["file_id"], "password": "secret1", "name": "Mine"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["name"] == "Mine" and ok.json()["data"]["source"] == "imported"
    dup = client.post("/api/certs/ids", json={"p12_file_id": p12["file_id"], "password": "secret1"})
    assert dup.status_code == 409
    r = client.post("/api/certs/ids/default", json={"id": ok.json()["data"]["id"]})
    assert r.status_code == 200 and r.json()["data"]["is_default"] is True
    # weak password on generate is a validation error
    assert client.post("/api/certs/ids/generate", json={"common_name": "X", "password": "123"}).status_code == 422
    assert client.post("/api/certs/ids/generate", json={"common_name": "X", "password": PW,
                                                        "country": "Germany"}).status_code == 422


def test_store_is_encrypted_at_rest(client):
    from app.db import session_scope
    from app.models.certificates import DigitalId

    data = gen_id(client, "Vault Check")["data"]
    with session_scope() as s:
        row = s.get(DigitalId, data["id"])
        assert row.p12_enc[:4] == b"gAAA"  # Fernet token, not a raw PKCS#12 (DER 0x30...)
        assert PW.encode() not in row.p12_enc


def test_certify_form_fill_then_verify_and_fill_allowed(client):
    ident = gen_id(client, "Certifier", with_ca=True)["data"]
    pdf = upload(client, form_pdf(), "form.pdf")
    r = client.post(
        "/api/certs/certify",
        json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW, "level": "form-fill",
              "reason": "Approved template", "location": "London", "page": 1, "rect": "350,700,560,780"},
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["certified"] is True and res["data"]["certification_level"] == "form-fill"
    assert res["outputs"][0]["name"] == "form-certified.pdf"
    doc = out_doc(client, res)
    sig_widgets = [w for w in doc[0].widgets() if w.field_type_string == "Signature"]
    assert sig_widgets and sig_widgets[0].is_signed and sig_widgets[0].rect.width > 100
    assert doc[0].search_for("Certified by")
    doc.close()

    v = verify(client, res["outputs"][0]["file_id"])
    assert v["document"]["certified"] is True and v["document"]["certification_level"] == "form-fill"
    sig = v["signatures"][0]
    assert sig["kind"] == "certification" and sig["intact"] is True and sig["valid"] is True
    assert sig["certification_level"] == "form-fill" and sig["entire_file"] is True
    assert sig["signer"] == "Certifier" and sig["reason"] == "Approved template"
    assert sig["trusted"] is False and sig["status"] == "warn" and sig["cert_valid_at_signing"] is True
    assert len(sig["chain"]) >= 1 and sig["subfilter"] == "ETSI.CAdES.detached"

    # a certified document cannot be certified again
    again = client.post("/api/certs/certify", json={"file_id": res["outputs"][0]["file_id"], "id": ident["id"],
                                                    "password": PW})
    assert again.status_code == 400 and "certified" in again.json()["detail"]

    # an approval signature afterwards is allowed by P=2 (it counts as form filling)
    other = gen_id(client, "Approver")["data"]
    r2 = client.post("/api/certs/sign", json={"file_id": res["outputs"][0]["file_id"], "id": other["id"],
                                              "password": PW, "visible": False})
    assert r2.status_code == 200, r2.text
    v2 = verify(client, r2.json()["outputs"][0]["file_id"])
    s1, s2 = v2["signatures"]
    assert s1["intact"] is True and s1["entire_file"] is False and v2["document"]["total_revisions"] == 3
    assert s1["changes_allowed"] is True and s1["modifications_after_signing"][0]["allowed"] is True
    assert s2["kind"] == "approval" and s2["intact"] is True

    # editing page content after certification is not allowed: reported, signature stays intact
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:  # PyMuPDF writes incremental updates to a real file
        p = os.path.join(tmp, "f.pdf")
        with open(p, "wb") as f:
            f.write(download(client, res["outputs"][0]))
        d = pymupdf.open(p)
        d[0].insert_text((72, 400), "Sneaky edit", fontsize=12)
        d.saveIncr()
        d.close()
        with open(p, "rb") as f:
            edited = f.read()
    up = upload(client, edited, "edited.pdf")
    s3 = verify(client, up["file_id"])["signatures"][0]
    assert s3["intact"] is True and s3["changes_allowed"] is False and s3["status"] == "fail"
    assert s3["modifications_after_signing"][0]["allowed"] is False and s3["errors"]


def test_second_signature_keeps_first_valid_and_invisible(client):
    a = gen_id(client, "First Signer")["data"]
    b = gen_id(client, "Second Signer")["data"]
    pdf = upload(client, make_pdf(2))
    r1 = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": a["id"], "password": PW,
                                              "reason": "Reviewed", "page": 1})
    assert r1.status_code == 200, r1.text
    r2 = client.post("/api/certs/sign", json={"file_id": r1.json()["outputs"][0]["file_id"], "id": b["id"],
                                              "password": PW, "visible": False, "profile": "adbe"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["data"]["field_name"] == "Signature2" and r2.json()["data"]["visible"] is False

    doc = out_doc(client, r2.json())
    widgets = {w.field_name: w for p in doc for w in p.widgets()}
    assert widgets["Signature"].rect.width > 0
    inv = widgets["Signature2"].rect
    assert inv.width == 0 and inv.height == 0
    doc.close()

    v = verify(client, r2.json()["outputs"][0]["file_id"])
    assert v["count"] == 2 and v["document"]["total_revisions"] == 3
    first, second = v["signatures"]
    assert first["intact"] is True and first["valid"] is True and first["entire_file"] is False
    assert first["modifications_after_signing"][0]["kind"] == "signature"
    assert first["modifications_after_signing"][0]["allowed"] is True
    assert second["intact"] is True and second["entire_file"] is True and second["subfilter"] == "adbe.pkcs7.detached"
    assert [rv["signed_by"] for rv in v["revisions"]] == [None, "First Signer", "Second Signer"]


def test_sign_into_existing_empty_field_and_errors(client):
    ident = gen_id(client, "Field Filler")["data"]
    doc = pymupdf.open()
    page = doc.new_page()
    w = pymupdf.Widget()
    w.field_name = "ApproverSig"
    w.field_type = pymupdf.PDF_WIDGET_TYPE_SIGNATURE
    w.rect = pymupdf.Rect(100, 600, 300, 660)
    page.add_widget(w)
    w2 = pymupdf.Widget()
    w2.field_name = "name"
    w2.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w2.rect = pymupdf.Rect(100, 100, 300, 120)
    page.add_widget(w2)
    pdf = upload(client, doc.tobytes(), "fields.pdf")
    doc.close()
    r = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW,
                                             "field_name": "ApproverSig"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["used_existing_field"] is True
    out = out_doc(client, r.json())
    sw = [w for w in out[0].widgets() if w.field_name == "ApproverSig"][0]
    assert sw.is_signed and abs(sw.rect.x0 - 100) < 1
    out.close()
    signed_id = r.json()["outputs"][0]["file_id"]
    again = client.post("/api/certs/sign", json={"file_id": signed_id, "id": ident["id"], "password": PW,
                                                 "field_name": "ApproverSig"})
    assert again.status_code == 400 and "already signed" in again.json()["detail"]
    wrong = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW,
                                                 "field_name": "name"})
    assert wrong.status_code == 400
    bad_pw = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": ident["id"], "password": "x"})
    assert bad_pw.status_code == 400
    lt = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW,
                                              "profile": "pades-lt", "timestamp_url": "none"})
    assert lt.status_code == 400 and "timestamp" in lt.json()["detail"]
    missing = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": "nope", "password": PW})
    assert missing.status_code == 404


def test_no_changes_certification_blocks_signing(client):
    ident = gen_id(client, "Strict Author")["data"]
    pdf = upload(client, make_pdf(1))
    r = client.post("/api/certs/certify", json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW,
                                                "level": "no-changes", "visible": False})
    assert r.status_code == 200, r.text
    r2 = client.post("/api/certs/sign", json={"file_id": r.json()["outputs"][0]["file_id"], "id": ident["id"],
                                              "password": PW})
    assert r2.status_code == 400 and "no changes" in r2.json()["detail"]


def test_sign_with_uploaded_p12_logo_and_ltv_offline(client):
    from PIL import Image

    p12 = gen_id(client, "Logo Signer", with_ca=True)["outputs"][0]
    img = Image.new("RGBA", (120, 60), (200, 30, 30, 255))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    logo = upload(client, buf.getvalue(), "logo.png", "image/png")
    pdf = upload(client, make_pdf(1))
    r = client.post(
        "/api/certs/sign",
        json={"file_id": pdf["file_id"], "p12_file_id": p12["file_id"], "password": PW, "ltv": True,
              "logo_file_id": logo["file_id"], "text_lines": "Line one\nLine two", "show_date": False,
              "timestamp_url": None},
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["digital_id"] is None and data["timestamped"] is False
    # offline: either LTV was embedded from the embedded chain, or it warned and signed anyway
    assert data["ltv"] is True or any("long-term validation" in w for w in r.json()["warnings"])
    doc = out_doc(client, r.json())
    assert doc[0].search_for("Line two")
    doc.close()
    v = verify(client, r.json()["outputs"][0]["file_id"])
    assert v["signatures"][0]["intact"] is True


def test_trust_from_signed_pdf_makes_signature_trusted(client):
    ident = gen_id(client, "Trusted Colleague")["data"]
    pdf = upload(client, make_pdf(1))
    r = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW})
    signed = r.json()["outputs"][0]
    before = verify(client, signed["file_id"])["signatures"][0]
    assert before["trusted"] is False

    t = client.post("/api/certs/trust", json={"from_signed_pdf_file_id": signed["file_id"]})
    assert t.status_code == 200, t.text
    added = t.json()["data"]["added"]
    assert len(added) == 1 and added[0]["common_name"] == "Trusted Colleague" and added[0]["trust_signatures"]
    again = client.post("/api/certs/trust", json={"file_id": signed["file_id"]})
    assert again.json()["data"]["count"] == 0 and again.json()["data"]["skipped"]

    after = verify(client, signed["file_id"])["signatures"][0]
    assert after["trusted"] is True and after["status"] == "pass"
    # the trust store can be switched off
    assert verify(client, signed["file_id"], use_trust_store=False)["signatures"][0]["trusted"] is False

    listing = client.get("/api/certs/trust").json()
    assert added[0]["id"] in {c["id"] for c in listing["certificates"]}
    ex = client.post("/api/certs/trust/export", json={})
    assert ex.status_code == 200 and b"BEGIN CERTIFICATE" in download(client, ex.json()["outputs"][0])

    # untick "signatures" -> no longer trusted
    u = client.post("/api/certs/trust/update", json={"id": added[0]["id"], "trust": {"signatures": False}})
    assert u.status_code == 200 and u.json()["data"]["trust_signatures"] is False
    assert verify(client, signed["file_id"])["signatures"][0]["trusted"] is False
    assert client.delete(f"/api/certs/trust/{added[0]['id']}").status_code == 200
    assert client.delete(f"/api/certs/trust/{added[0]['id']}").status_code == 404


def test_trust_import_cert_file_and_certified_trust(client):
    res = gen_id(client, "CA Backed", with_ca=True)
    ca_cer = res["outputs"][1]
    t = client.post("/api/certs/trust", json={"cert_file_id": ca_cer["file_id"],
                                              "trust": {"signatures": True, "certified_documents": True}})
    assert t.status_code == 200, t.text
    assert t.json()["data"]["added"][0]["is_ca"] is True
    pdf = upload(client, make_pdf(1))
    r = client.post("/api/certs/certify", json={"file_id": pdf["file_id"], "id": res["data"]["id"], "password": PW,
                                                "visible": False})
    sig = verify(client, r.json()["outputs"][0]["file_id"])["signatures"][0]
    assert sig["trusted"] is True and sig["kind"] == "certification" and len(sig["chain"]) == 2
    bad = upload(client, b"not a certificate", "x.cer", "application/octet-stream")
    assert client.post("/api/certs/trust", json={"cert_file_id": bad["file_id"]}).status_code == 400
    unsigned = upload(client, make_pdf(1))
    assert client.post("/api/certs/trust", json={"from_signed_pdf_file_id": unsigned["file_id"]}).status_code == 400


def test_timestamp_without_tsa_is_clear_400(client, monkeypatch):
    from app.tools import certificates

    monkeypatch.setattr(certificates.cert_settings, "tsa_url", "")
    pdf = upload(client, make_pdf(1))
    r = client.post("/api/certs/timestamp", json={"file_id": pdf["file_id"]})
    assert r.status_code == 400 and "TSA" in r.json()["detail"]
    r = client.post("/api/certs/timestamp", json={"file_id": pdf["file_id"], "tsa_url": "ftp://example.com"})
    assert r.status_code == 400


def _online(host: str = "timestamp.digicert.com") -> bool:
    if os.environ.get("FOLIO_NETWORK_TESTS") != "1":
        return False
    try:
        socket.create_connection((host, 80), timeout=3).close()
        return True
    except OSError:
        return False


@pytest.mark.skipif(not _online(), reason="network tests disabled (set FOLIO_NETWORK_TESTS=1)")
def test_timestamp_with_public_tsa(client):
    pdf = upload(client, make_pdf(1))
    r = client.post("/api/certs/timestamp", json={"file_id": pdf["file_id"], "tsa_url": "http://timestamp.digicert.com"})
    assert r.status_code == 200, r.text
    v = verify(client, r.json()["outputs"][0]["file_id"])
    assert v["signatures"][0]["kind"] == "document-timestamp" and v["signatures"][0]["intact"] is True

    ident = gen_id(client, "LTA Signer", with_ca=True)["data"]
    r = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW,
                                             "profile": "pades-lta", "timestamp_url": "http://timestamp.digicert.com"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["ltv"] is True and r.json()["data"]["document_timestamp"] is True
    v = verify(client, r.json()["outputs"][0]["file_id"])
    sig, ts = v["signatures"]
    assert sig["timestamp_trusted"] is True and sig["ltv_enabled"] is True and ts["kind"] == "document-timestamp"
    r = client.post("/api/certs/ltv-update", json={"file_id": r.json()["outputs"][0]["file_id"],
                                                   "tsa_url": "http://timestamp.digicert.com"})
    assert r.status_code == 200 and r.json()["data"]["archival_timestamp"] is True


def test_ltv_update_and_errors(client):
    ident = gen_id(client, "LTV Person", with_ca=True)["data"]
    pdf = upload(client, make_pdf(1))
    signed = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": ident["id"],
                                                  "password": PW}).json()["outputs"][0]
    r = client.post("/api/certs/ltv-update", json={"file_id": signed["file_id"], "allow_fetching": False})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["signatures_updated"] == ["Signature"]
    assert r.json()["data"]["dss"]["certs"] >= 1
    v = verify(client, r.json()["outputs"][0]["file_id"])
    s = v["signatures"][0]
    assert s["intact"] is True and s["ltv_enabled"] is True and v["document"]["dss"]["certs"] >= 1
    assert s["modifications_after_signing"][0]["allowed"] is True

    unsigned = upload(client, make_pdf(1))
    assert client.post("/api/certs/ltv-update", json={"file_id": unsigned["file_id"]}).status_code == 400


def test_electronic_seal_batch(client):
    ident = gen_id(client, "Acme Corp Seal", org="Acme")["data"]
    files = [upload(client, make_pdf(1), f"inv{i}.pdf")["file_id"] for i in range(3)]
    r = client.post("/api/certs/seal", json={"file_ids": [*files, "0" * 32], "id": ident["id"], "password": PW,
                                             "visible": True, "page": 1, "rect": [300, 700, 560, 780]})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["sealed"] == 3 and res["data"]["failed"] == 1 and len(res["outputs"]) == 3
    assert all(o["name"].endswith("-sealed.pdf") for o in res["outputs"])
    doc = out_doc(client, res, 1)
    assert doc[0].search_for("Electronically sealed by")
    doc.close()
    v = verify(client, res["outputs"][2]["file_id"])
    assert v["signatures"][0]["valid"] is True and v["signatures"][0]["reason"] == "Electronic seal"
    assert client.post("/api/certs/seal", json={"file_ids": [], "id": ident["id"], "password": PW}).status_code == 400


def test_revisions_list_extract_and_diff(client):
    ident = gen_id(client, "Rev Signer")["data"]
    pdf = upload(client, make_pdf(2, "Original"))
    signed = client.post("/api/certs/sign", json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW,
                                                  "visible": False}).json()["outputs"][0]
    # add an unsigned incremental update that changes page text
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "s.pdf")
        with open(p, "wb") as f:
            f.write(download(client, signed))
        d = pymupdf.open(p)
        d[0].insert_text((72, 300), "Added after signing", fontsize=12)
        d.saveIncr()
        d.close()
        with open(p, "rb") as f:
            changed = f.read()
    up = upload(client, changed, "changed.pdf")

    revs = client.get(f"/api/certs/revisions/{up['file_id']}").json()
    assert revs["count"] == 3 and revs["signed"] == 1
    assert [r["kind"] for r in revs["revisions"]] == ["original", "signature", "update"]
    assert revs["revisions"][1]["signed_by"] == "Rev Signer"
    lengths = [r["byte_length"] for r in revs["revisions"]]
    assert lengths == sorted(lengths) and lengths[-1] == len(changed)

    r = client.post("/api/certs/revisions/extract", json={"file_id": up["file_id"], "index": 2})
    assert r.status_code == 200, r.text
    rev2 = out_doc(client, r.json())
    assert rev2.page_count == 2 and "Added after signing" not in rev2[0].get_text()
    rev2.close()
    sig_v = verify(client, r.json()["outputs"][0]["file_id"])
    assert sig_v["signatures"][0]["entire_file"] is True and sig_v["signatures"][0]["intact"] is True

    every = client.post("/api/certs/revisions/extract", json={"file_id": up["file_id"]})
    assert len(every.json()["outputs"]) == 3
    assert client.post("/api/certs/revisions/extract", json={"file_id": up["file_id"], "index": 9}).status_code == 400

    diff = client.post("/api/certs/revisions/diff", json={"file_id": up["file_id"], "a": 2, "b": 3})
    assert diff.status_code == 200, diff.text
    dd = diff.json()["data"]
    assert dd["identical"] is False and dd["changed_pages"][0]["page"] == 1
    assert "Added after signing" in dd["changed_pages"][0]["sample"]
    same = client.post("/api/certs/revisions/diff", json={"file_id": up["file_id"], "a": 1, "b": 2}).json()["data"]
    assert same["changed_pages"] == [] and [f["field"] for f in same["form_fields_changed"]] == ["Signature"]

    v = verify(client, up["file_id"])
    s = v["signatures"][0]
    assert s["intact"] is True and s["modifications_after_signing"][0]["kind"] == "update"


def test_config_and_unsigned_verify(client):
    cfg = client.get("/api/certs/config").json()
    assert cfg["store_key"] in ("env", "file") and cfg["min_id_password"] == 6
    pdf = upload(client, make_pdf(1))
    v = verify(client, pdf["file_id"])
    assert v["count"] == 0 and v["document"]["total_revisions"] == 1 and v["revisions"][0]["kind"] == "original"
    assert client.post("/api/certs/verify", json={"file_id": "f" * 32}).status_code == 404


def test_plan_gating_and_owner_scoping(bclient):
    from .conftest import set_plan, signup

    me = signup(bclient)
    pdf = upload(bclient, make_pdf(1))
    r = bclient.post("/api/certs/certify", json={"file_id": pdf["file_id"]})
    assert r.status_code == 402 and r.json()["detail"]["required_plan"] == "pro"
    gen = {"common_name": "Gated", "password": PW}
    assert bclient.post("/api/certs/ids/generate", json=gen).status_code == 402
    assert bclient.post("/api/certs/revisions/extract", json={"file_id": pdf["file_id"]}).status_code == 402
    set_plan(me["user"]["id"], "plus")
    assert bclient.post("/api/certs/revisions/extract", json={"file_id": pdf["file_id"]}).status_code == 200
    set_plan(me["user"]["id"], "pro")
    r = bclient.post("/api/certs/ids/generate", json=gen)
    assert r.status_code == 200, r.text
    ident = r.json()["data"]["id"]
    assert ident in {i["id"] for i in bclient.get("/api/certs/ids").json()["ids"]}
    # another user cannot see or use it
    signup(bclient, email="eve@example.com", name="Eve")
    assert ident not in {i["id"] for i in bclient.get("/api/certs/ids").json()["ids"]}


def _sign(client, file_id: str, ident: dict, **kw):
    return client.post("/api/certs/sign", json={"file_id": file_id, "id": ident["id"], "password": PW, **kw})


def _encrypted(algo=pymupdf.PDF_ENCRYPT_AES_256, text: str = "Secret") -> bytes:
    doc = pymupdf.open("pdf", make_pdf(1, text))
    data = doc.tobytes(encryption=algo, user_pw="usr", owner_pw="own", permissions=pymupdf.PDF_PERM_PRINT)
    doc.close()
    return data


@pytest.mark.parametrize(
    "algo", [pymupdf.PDF_ENCRYPT_AES_256, pymupdf.PDF_ENCRYPT_AES_128, pymupdf.PDF_ENCRYPT_RC4_128]
)
def test_sign_pdf_encrypted_by_pymupdf(client, algo):
    """PyMuPDF (and so Folio's Protect tool) writes /Encrypt inline; signing must still work."""
    ident = gen_id(client, "Encrypted Signer")["data"]
    pdf = upload(client, _encrypted(algo), "protected.pdf")
    assert _sign(client, pdf["file_id"], ident).status_code == 401  # no file password
    r = _sign(client, pdf["file_id"], ident, file_password="usr")
    assert r.status_code == 200, r.text
    assert any("re-saved" in w for w in r.json()["warnings"])
    out = download(client, r.json()["outputs"][0])
    d = pymupdf.open("pdf", out)
    assert d.needs_pass and d.authenticate("usr") and "Secret" in d[0].get_text()
    d.close()
    d = pymupdf.open("pdf", out)
    assert d.authenticate("own") == 4  # the owner password survives
    d.close()
    v = verify(client, r.json()["outputs"][0]["file_id"], password="usr")
    assert v["signatures"][0]["intact"] is True and v["signatures"][0]["valid"] is True
    # a second signature on the normalised file is a plain incremental update
    r2 = _sign(client, r.json()["outputs"][0]["file_id"], ident, file_password="usr", page=1, rect=[40, 40, 240, 100])
    assert r2.status_code == 200, r2.text
    assert not any("re-saved" in w for w in r2.json()["warnings"])
    v2 = verify(client, r2.json()["outputs"][0]["file_id"], password="usr")
    assert [s["intact"] for s in v2["signatures"]] == [True, True]


def test_protect_tool_output_can_be_certified(client):
    ident = gen_id(client, "Protect Certifier")["data"]
    pdf = upload(client, make_pdf(1))
    r = client.post("/api/security/protect", json={"file_id": pdf["file_id"], "user_password": "usr",
                                                    "owner_password": "own"})
    if r.status_code != 200:
        pytest.skip(f"protect tool unavailable: {r.status_code}")
    prot = r.json()["outputs"][0]["file_id"]
    c = client.post("/api/certs/certify", json={"file_id": prot, "id": ident["id"], "password": PW,
                                                "file_password": "usr", "level": "form-fill"})
    assert c.status_code == 200, c.text
    v = verify(client, c.json()["outputs"][0]["file_id"], password="usr")
    assert v["document"]["certified"] is True and v["signatures"][0]["intact"] is True


def test_visible_signature_on_certified_document(client):
    """A new visible field would break a P=2/P=3 certification: refused; prepared fields work."""
    ident = gen_id(client, "Author")["data"]
    other = gen_id(client, "Second Signer")["data"]
    for level in ("form-fill", "form-fill-and-annotations"):
        pdf = upload(client, make_pdf(2))
        cert = client.post("/api/certs/certify", json={"file_id": pdf["file_id"], "id": ident["id"],
                                                       "password": PW, "level": level, "page": 2})
        assert cert.status_code == 200, cert.text
        r = _sign(client, cert.json()["outputs"][0]["file_id"], other, visible=True, page=1)
        assert r.status_code == 400 and "certified" in r.json()["detail"] and "visible=false" in r.json()["detail"]

    # certify with prepared signature fields for later signers
    pdf = upload(client, make_pdf(1))
    cert = client.post("/api/certs/certify", json={
        "file_id": pdf["file_id"], "id": ident["id"], "password": PW, "level": "form-fill", "page": 1,
        "rect": "380,740,560,800", "add_signature_fields": "Approver, Reviewer"})
    assert cert.status_code == 200, cert.text
    assert cert.json()["data"]["prepared_signature_fields"] == ["Approver", "Reviewer"]
    d = out_doc(client, cert.json())
    rects = {w.field_name: w.rect for w in d[0].widgets() if w.field_type_string == "Signature"}
    d.close()
    assert {"Approver", "Reviewer"} <= set(rects) and not rects["Approver"].intersects(rects["Reviewer"])
    # a visible signature picks the first prepared field and keeps the certification valid
    r = _sign(client, cert.json()["outputs"][0]["file_id"], other, visible=True)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["field_name"] == "Approver" and r.json()["data"]["used_existing_field"] is True
    r2 = _sign(client, r.json()["outputs"][0]["file_id"], ident, field_name="Reviewer")
    assert r2.status_code == 200, r2.text
    v = verify(client, r2.json()["outputs"][0]["file_id"])
    certsig = v["signatures"][0]
    assert certsig["kind"] == "certification" and certsig["changes_allowed"] is True, certsig
    assert all(m["allowed"] for m in certsig["modifications_after_signing"])
    assert [s["intact"] for s in v["signatures"]] == [True, True, True]
    bad = client.post("/api/certs/certify", json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW,
                                                  "add_signature_fields": "A, A"})
    assert bad.status_code == 422


def test_per_revision_docmdp_decisions(client):
    """An allowed revision stays allowed when a later revision breaks the certification."""
    import tempfile

    ident = gen_id(client, "Per Rev Author")["data"]
    pdf = upload(client, make_pdf(1))
    cert = client.post("/api/certs/certify", json={"file_id": pdf["file_id"], "id": ident["id"], "password": PW,
                                                   "level": "form-fill"}).json()["outputs"][0]
    ok = _sign(client, cert["file_id"], ident, visible=False)
    assert ok.status_code == 200, ok.text
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "f.pdf")
        with open(p, "wb") as f:
            f.write(download(client, ok.json()["outputs"][0]))
        d = pymupdf.open(p)
        d[0].draw_rect(pymupdf.Rect(100, 100, 200, 200), color=(1, 0, 0), fill=(1, 0, 0))
        d.saveIncr()
        d.close()
        with open(p, "rb") as f:
            tampered = f.read()
    up = upload(client, tampered, "tampered.pdf")
    v = verify(client, up["file_id"])
    certsig = v["signatures"][0]
    mods = {m["revision"]: m for m in certsig["modifications_after_signing"]}
    assert mods[3]["allowed"] is True and mods[4]["allowed"] is False and mods[4]["reason"], mods
    assert certsig["status"] == "fail"
    # the revision diff notices the drawn rectangle (vector graphics, no text)
    diff = client.post("/api/certs/revisions/diff", json={"file_id": up["file_id"], "a": 3, "b": 4}).json()["data"]
    assert diff["identical"] is False and diff["changed_pages"][0]["graphics_changes"] >= 1


def test_unicode_signature_appearance(client):
    ident = gen_id(client, "Jürgen Müller 李")["data"]
    pdf = upload(client, make_pdf(1))
    r = _sign(client, pdf["file_id"], ident, page=1, rect=[40, 40, 340, 140], reason="日本語 – “quoted”")
    assert r.status_code == 200, r.text
    d = out_doc(client, r.json())
    text = d[0].get_text("text", clip=pymupdf.Rect(40, 40, 340, 140))
    d.close()
    assert "þÿ" not in text and "\x00" not in text
    assert "Jürgen" in text and "李" in text and "日本語" in text and "–" in text and "“quoted”" in text, text


def test_rotated_page_appearance_is_upright(client):
    ident = gen_id(client, "Rotation Signer")["data"]
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Rotated", fontsize=14)
    page.set_rotation(90)
    pdf = upload(client, doc.tobytes(), "rot.pdf")
    doc.close()
    r = _sign(client, pdf["file_id"], ident, page=1, rect=[20, 20, 300, 110], reason="Rotation check")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["page_rotation"] == 90
    d = out_doc(client, r.json())
    page = d[0]
    lines = [ln for b in page.get_text("dict")["blocks"] for ln in b.get("lines", [])
             if "Rotation" in "".join(s["text"] for s in ln["spans"])]
    assert lines, "appearance text not found"
    for ln in lines:
        # get_text reports unrotated geometry; map the direction into the displayed page
        dx, dy = ln["dir"]
        shown = pymupdf.Point(dx, dy) * pymupdf.Matrix(page.rotation_matrix.a, page.rotation_matrix.b,
                                                       page.rotation_matrix.c, page.rotation_matrix.d, 0, 0)
        assert abs(shown.x - 1) < 0.01 and abs(shown.y) < 0.01, (ln["dir"], shown)
        size = max(s["size"] for s in ln["spans"])
        assert size > 6
    d.close()


def test_tsa_url_ssrf_guard(client, monkeypatch):
    pdf = upload(client, make_pdf(1))
    for url in ("http://127.0.0.1:9/", "http://169.254.169.254/latest", "http://[::1]/", "http://localhost/tsa",
                "http://10.0.0.5/tsa"):
        r = client.post("/api/certs/timestamp", json={"file_id": pdf["file_id"], "tsa_url": url})
        assert r.status_code == 400 and "private" in r.json()["detail"], (url, r.text)
    ident = gen_id(client, "SSRF Signer")["data"]
    r = _sign(client, pdf["file_id"], ident, timestamp_url="http://192.168.1.1/", profile="pades-t")
    assert r.status_code == 400 and "private" in r.json()["detail"]

    # the connector-level guard blocks private addresses even when a check is bypassed (e.g. OCSP URLs)
    import asyncio

    import aiohttp

    from app.tools import certificates as certs

    async def fetch():
        async with certs._guarded_session() as s:
            async with s.get("http://127.0.0.1:9/") as resp:
                return resp.status

    with pytest.raises(aiohttp.ClientError, match="private"):
        asyncio.run(fetch())
    monkeypatch.setattr(certs.cert_settings, "cert_allow_private_urls", True)
    certs._check_public_url("http://127.0.0.1:9/")  # opt-in for internal TSAs


def test_ltv_update_bad_input(client):
    junk = upload(client, b"%PDF-1.7\n garbage\n%%EOF", "junk.pdf")
    r = client.post("/api/certs/ltv-update", json={"file_id": junk["file_id"]})
    assert r.status_code == 400, r.text
    ident = gen_id(client, "LTV Enc")["data"]
    enc = upload(client, _encrypted())
    signed = _sign(client, enc["file_id"], ident, file_password="usr").json()["outputs"][0]
    r = client.post("/api/certs/ltv-update", json={"file_id": signed["file_id"], "file_password": "WRONG"})
    assert r.status_code == 401
    r = client.post("/api/certs/ltv-update", json={"file_id": signed["file_id"], "file_password": "usr",
                                                   "allow_fetching": False})
    assert r.status_code == 200, r.text


def test_revision_list_post_and_store_messages(client, monkeypatch):
    enc = upload(client, _encrypted())
    assert client.post("/api/certs/revisions/list", json={"file_id": enc["file_id"]}).status_code == 401
    r = client.post("/api/certs/revisions/list", json={"file_id": enc["file_id"], "password": "usr"})
    assert r.status_code == 200 and r.json()["data"]["count"] == 1

    from app.tools import certificates as certs

    monkeypatch.setattr(certs.cert_settings, "cert_store_key", "")
    monkeypatch.setattr(certs.settings, "database_url", "postgresql://db.example.com/folio")
    assert "FOLIO_CERT_STORE_KEY" in (certs.vault.durability_warning() or "")
    assert client.get("/api/certs/config").json()["store_warning"]
    with pytest.raises(certs.HTTPException) as e:
        certs.vault.decrypt(b"x", "not-the-key")
    assert e.value.status_code == 409 and "key file" in e.value.detail
    monkeypatch.setattr(certs.cert_settings, "cert_store_key", "s3cret")
    assert certs.vault.durability_warning() is None
    with pytest.raises(certs.HTTPException) as e:
        certs.vault.decrypt(b"x", "not-the-key")
    assert "FOLIO_CERT_STORE_KEY has changed" in e.value.detail


# ---- LDAP certificate directories --------------------------------------------------------------


def _x509(cn: str, email: str):
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn), x509.NameAttribute(NameOID.EMAIL_ADDRESS, email)])
    now = dt.datetime.now(dt.UTC)
    return (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=365)).sign(key, hashes.SHA256())
    )  # fmt: skip


class FakeLdap:
    """Stands in for ldap3.Connection: records binds and searches, answers with canned entries."""

    entries: list = []
    calls: list = []

    def __init__(self, server, user=None, password=None, **kw):
        FakeLdap.calls.append({"server": server, "user": user, "password": password, **kw})

    def search(self, base, flt, **kw):
        FakeLdap.calls.append({"base": base, "filter": flt, **kw})
        self.response = list(FakeLdap.entries)
        return True

    def unbind(self):
        FakeLdap.calls.append({"unbind": True})


@pytest.fixture
def fake_ldap(monkeypatch):
    import ldap3

    from app.tools import certificates as certs

    monkeypatch.setattr(ldap3, "Connection", FakeLdap)
    monkeypatch.setattr("app.netsafety.resolve_host", lambda host: ["93.184.216.34"])
    certs.directory_limiter.reset()
    FakeLdap.calls = []
    FakeLdap.entries = []
    return FakeLdap


def test_directory_crud_and_password_encryption(client, fake_ldap):
    from sqlalchemy import select

    from app.db import session_scope
    from app.models.certificates import CertDirectory

    body = {"name": "Corp directory", "host": "ldap.example.com", "base_dn": "dc=example,dc=com",
            "bind_dn": "cn=reader,dc=example,dc=com", "bind_password": "pa55word"}  # fmt: skip
    r = client.post("/api/certs/directories", json=body)
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["port"] == 389 and d["has_password"] and "bind_password" not in d
    assert any("LDAPS" in w for w in r.json()["warnings"])
    with session_scope() as s:
        row = s.scalars(select(CertDirectory).where(CertDirectory.id == d["id"])).one()
        assert row.bind_password_enc and b"pa55word" not in row.bind_password_enc
    listed = client.get("/api/certs/directories").json()
    assert [x["id"] for x in listed["directories"]] == [d["id"]]
    # update: keep the password when it is not sent, switch to LDAPS
    upd = {**body, "id": d["id"], "bind_password": None, "use_ssl": True, "name": "Corp LDAPS"}
    r = client.post("/api/certs/directories", json=upd)
    assert r.status_code == 200 and r.json()["data"]["port"] == 636 and r.json()["data"]["has_password"]
    assert r.json()["data"]["name"] == "Corp LDAPS"
    # validation
    for bad in ({"host": "ldap://x"}, {"host": "a b"}, {"name": ""}, {"port": 70000}):
        assert client.post("/api/certs/directories", json={**body, **bad}).status_code == 422, bad
    assert client.post("/api/certs/directories", json={**body, "id": "f" * 36}).status_code == 404
    # delete
    assert client.delete(f"/api/certs/directories/{d['id']}").status_code == 200
    assert client.get("/api/certs/directories").json()["count"] == 0
    assert client.delete(f"/api/certs/directories/{d['id']}").status_code == 404
    assert client.delete("/api/certs/directories/not-an-id").status_code == 404


def test_directory_search_parses_certificates_and_imports(client, fake_ldap):
    from cryptography.hazmat.primitives import serialization

    cert = _x509("Grace Hopper", "grace@example.com")
    der = cert.public_bytes(serialization.Encoding.DER)
    fake_ldap.entries = [
        {"type": "searchResEntry", "dn": "cn=Grace Hopper,dc=example,dc=com",
         "attributes": {"cn": ["Grace Hopper"], "mail": ["grace@example.com"]},
         "raw_attributes": {"cn": [b"Grace Hopper"], "userCertificate;binary": [der, b"garbage"]}},
        {"type": "searchResEntry", "dn": "cn=No Cert,dc=example,dc=com",
         "attributes": {"cn": ["No Cert"], "mail": []}, "raw_attributes": {}},
        {"type": "searchResRef", "uri": ["ldap://elsewhere"]},
    ]  # fmt: skip
    body = {"name": "Corp", "host": "ldap.example.com", "base_dn": "dc=example,dc=com", "bind_dn": "cn=r",
            "bind_password": "s3"}  # fmt: skip
    d = client.post("/api/certs/directories", json=body).json()["data"]
    r = client.post(f"/api/certs/directories/{d['id']}/search", json={"query": "grace"})
    assert r.status_code == 200, r.text
    res = r.json()["data"]["results"]
    assert len(res) == 2
    c = res[0]["certificate"]
    assert c["email"] == "grace@example.com" and "Grace Hopper" in c["subject"] and c["trusted"] is False
    assert c["fingerprint"].count(":") == 31 and c["not_after"] and c["issuer"]
    assert res[1]["certificate"] is None
    assert c["pem"].startswith("-----BEGIN CERTIFICATE-----")  # usable as an encryption recipient
    connect = next(x for x in fake_ldap.calls if "server" in x)
    assert connect["user"] == "cn=r" and connect["password"] == "s3"  # decrypted only for the bind
    assert connect["receive_timeout"] and connect["read_only"] is True
    assert connect["server"].host == "93.184.216.34"  # the vetted address, not a fresh lookup
    search = next(x for x in fake_ldap.calls if "filter" in x)
    assert search["filter"] == "(|(mail=*grace*)(cn=*grace*))" and search["base"] == "dc=example,dc=com"
    assert search["size_limit"] == 20 and search["time_limit"]
    assert any(x.get("unbind") for x in fake_ldap.calls)

    # import by fingerprint into trusted identities
    r = client.post(f"/api/certs/directories/{d['id']}/import", json={"fingerprint": c["fingerprint"]})
    assert r.status_code == 200, r.text
    added = r.json()["data"]["added"]
    assert added["source"] == "LDAP: Corp" and added["fingerprint"] == c["fingerprint"]
    assert c["fingerprint"] in {t["fingerprint"] for t in client.get("/api/certs/trust").json()["certificates"]}
    again = client.post(f"/api/certs/directories/{d['id']}/import", json={"fingerprint": c["fingerprint"]})
    assert again.status_code == 200 and again.json()["data"]["added"] is None
    res2 = client.post(f"/api/certs/directories/{d['id']}/search", json={"query": "grace"}).json()["data"]["results"]
    assert res2[0]["certificate"]["trusted"] is True
    unknown = client.post(f"/api/certs/directories/{d['id']}/import", json={"fingerprint": "AB:" * 31 + "CD"})
    assert unknown.status_code == 404


def test_directory_search_escapes_filter_injection(client, fake_ldap):
    from app.tools import certificates as certs

    d = client.post("/api/certs/directories", json={"name": "Corp", "host": "ldap.example.com"}).json()["data"]
    r = client.post(f"/api/certs/directories/{d['id']}/search", json={"query": "*)(uid=*))(|(cn=*"})
    assert r.status_code == 200, r.text
    flt = next(x for x in fake_ldap.calls if "filter" in x)["filter"]
    esc = r"\2a\29\28uid=\2a\29\29\28|\28cn=\2a"
    assert flt == f"(|(mail=*{esc}*)(cn=*{esc}*))"
    assert flt.count("(") == 3 and flt.count(")") == 3  # only the filter's own parentheses remain
    assert certs.ldap_filter("a\\b\x00") == r"(|(mail=*a\5cb\00*)(cn=*a\5cb\00*))"
    assert client.post(f"/api/certs/directories/{d['id']}/search", json={"query": ""}).status_code == 422
    assert client.post(f"/api/certs/directories/{d['id']}/search", json={"query": "x" * 101}).status_code == 422


def test_directory_refuses_private_hosts_and_rate_limits(client, fake_ldap, monkeypatch):
    from app.tools import certificates as certs

    for host in ("127.0.0.1", "10.1.2.3", "localhost", "ldap.corp.internal"):
        d = client.post("/api/certs/directories", json={"name": "Internal", "host": host}).json()["data"]
        r = client.post(f"/api/certs/directories/{d['id']}/search", json={"query": "ada"})
        assert r.status_code == 400 and "private" in r.json()["detail"], host
    monkeypatch.setattr("app.netsafety.resolve_host", lambda host: ["192.168.1.10"])  # DNS points inside
    d = client.post("/api/certs/directories", json={"name": "Sneaky", "host": "ldap.example.org"}).json()["data"]
    assert client.post(f"/api/certs/directories/{d['id']}/search", json={"query": "ada"}).status_code == 400
    assert not any("server" in x for x in fake_ldap.calls)  # never connected
    # an administrator may allow internal directories
    monkeypatch.setattr(certs.cert_settings, "cert_allow_private_urls", True)
    assert client.post(f"/api/certs/directories/{d['id']}/search", json={"query": "ada"}).status_code == 200
    # rate limit per owner
    monkeypatch.setattr(certs, "directory_limiter", certs._Limiter(2, 60))
    url = f"/api/certs/directories/{d['id']}/search"
    assert [client.post(url, json={"query": "a"}).status_code for _ in range(3)] == [200, 200, 429]


def test_directory_owner_scoping(bclient, monkeypatch):
    from .conftest import set_plan, signup

    monkeypatch.setattr("app.netsafety.resolve_host", lambda host: ["93.184.216.34"])
    me = signup(bclient)
    assert bclient.post("/api/certs/directories", json={"name": "X", "host": "ldap.example.com"}).status_code == 402
    set_plan(me["user"]["id"], "pro")
    d = bclient.post("/api/certs/directories", json={"name": "X", "host": "ldap.example.com"}).json()["data"]
    eve = signup(bclient, email="eve@example.com", name="Eve")
    set_plan(eve["user"]["id"], "pro")
    assert bclient.get("/api/certs/directories").json()["count"] == 0
    assert bclient.post(f"/api/certs/directories/{d['id']}/search", json={"query": "a"}).status_code == 404
    assert bclient.post(f"/api/certs/directories/{d['id']}/import", json={"fingerprint": "AB" * 8}).status_code == 404
    assert bclient.delete(f"/api/certs/directories/{d['id']}").status_code == 404
    upd = {"id": d["id"], "name": "Mine now", "host": "ldap.example.com"}
    assert bclient.post("/api/certs/directories", json=upd).status_code == 404
