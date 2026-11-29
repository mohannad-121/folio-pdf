"""Security policies, certificate encryption and redaction codes (app.tools.policies)."""

from __future__ import annotations

import csv
import datetime as dt
import io
import uuid

import pymupdf
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from app import plans

from .conftest import download, make_pdf, upload

# ---- helpers ------------------------------------------------------------------------------------


def _uniq(prefix: str) -> str:
    return f"{prefix} {uuid.uuid4().hex[:8]}"


def _identity(cn: str, *, encipher: bool = True):
    """A self-signed RSA certificate (key encipherment) plus its PKCS#12 protected by ``pw``."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=365))
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=encipher,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    p12 = pkcs12.serialize_key_and_certificates(
        cn.encode(), key, cert, None, serialization.BestAvailableEncryption(b"pw")
    )
    return cert, p12


@pytest.fixture(scope="module")
def alice():
    return _identity("Alice Recipient")


@pytest.fixture(scope="module")
def bob():
    return _identity("Bob Recipient")


def _sensitive_pdf() -> bytes:
    doc = pymupdf.open()
    for i in range(3):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 80), f"Case file page {i + 1}", fontsize=14)
        page.insert_text((72, 120), "Applicant: John Smith, SSN 123-45-6789", fontsize=11)
        page.insert_text((72, 150), "Contact john.smith@example.com for details.", fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def _text(data: bytes, password: str | None = None) -> str:
    doc = pymupdf.open(stream=data, filetype="pdf")
    if password:
        assert doc.authenticate(password)
    text = "".join(p.get_text() for p in doc)
    doc.close()
    return text


def _create_policy(client, **body) -> dict:
    r = client.post("/api/policies", json=body)
    assert r.status_code == 200, r.text
    return r.json()["policy"]


# ---- plan metadata ------------------------------------------------------------------------------


def test_plan_metadata_is_merged():
    assert plans.ROUTE_TOOLS[("POST", "/api/policies/apply")] == "apply-security-policy"
    assert plans.TOOL_TIERS["apply-security-policy"] == "plus"
    assert plans.TOOL_TIERS["encrypt-certificate"] == "pro"
    assert plans.TOOL_TIERS["redaction-codes"] == "pro"
    assert "apply-security-policy" in plans.MULTI_INPUT_TOOLS
    assert "find-redaction-occurrences" in plans.NON_TASK_TOOLS
    for tool in plans.ROUTE_TOOLS.values():
        assert tool in plans.TOOL_TIERS


# ---- policies -----------------------------------------------------------------------------------


def test_builtin_policies_listed(client):
    r = client.get("/api/policies")
    assert r.status_code == 200
    names = {p["name"] for p in r.json()["policies"] if p["builtin"]}
    assert {"Restrict editing and printing", "Encrypt for recipients", "View only"} <= names


def test_policy_crud(client):
    name = _uniq("Board papers")
    p = _create_policy(
        client,
        name=name,
        kind="password",
        settings={
            "user_password": "open-sesame",
            "owner_password": "owner-secret",
            "permissions": {"print": "low", "modify": "annotations", "copy": False, "accessibility": True},
            "encryption": "aes-128",
        },
    )
    assert p["settings"]["has_user_password"] and p["settings"]["has_owner_password"]
    assert "owner-secret" not in str(p)  # passwords are never returned
    assert p["settings"]["permissions"] == {
        "print": "low",
        "modify": "annotations",
        "copy": False,
        "accessibility": True,
    }

    listed = client.get("/api/policies").json()["policies"]
    assert any(x["id"] == p["id"] for x in listed)
    got = client.get(f"/api/policies/{p['id']}").json()["policy"]
    assert got["name"] == name and got["settings"]["encryption"] == "aes-128"

    # Same name again -> conflict
    r = client.post("/api/policies", json={"name": name, "kind": "password"})
    assert r.status_code == 409

    # Update without passwords keeps the stored ones
    r = client.put(
        f"/api/policies/{p['id']}",
        json={"name": name + " v2", "kind": "password", "settings": {"permissions": {"print": "high"}}},
    )
    assert r.status_code == 200, r.text
    upd = r.json()["policy"]
    assert upd["name"] == name + " v2" and upd["settings"]["has_owner_password"]
    assert upd["settings"]["permissions"]["print"] == "high"

    assert client.delete(f"/api/policies/{p['id']}").status_code == 200
    assert client.get(f"/api/policies/{p['id']}").status_code == 404


def test_policy_validation_errors(client):
    r = client.post(
        "/api/policies",
        json={
            "name": _uniq("bad"),
            "kind": "password",
            "settings": {"user_password": "same", "owner_password": "same"},
        },
    )
    assert r.status_code == 400
    r = client.post("/api/policies", json={"name": _uniq("bad"), "kind": "magic"})
    assert r.status_code == 422
    r = client.post(
        "/api/policies",
        json={"name": _uniq("bad"), "kind": "certificate", "settings": {"owner_password": "x"}},
    )
    assert r.status_code == 400
    assert client.delete("/api/policies/builtin-view-only").status_code == 400
    assert client.get("/api/policies/" + str(uuid.uuid4())).status_code == 404


def test_apply_password_policy(client):
    p = _create_policy(
        client,
        name=_uniq("Restricted"),
        kind="password",
        settings={
            "user_password": "reader-pw",
            "owner_password": "owner-pw",
            "permissions": {"print": "none", "modify": "none", "copy": False, "accessibility": True},
            "encryption": "aes-256",
        },
    )
    f1 = upload(client, make_pdf(2, "Policy one"))
    f2 = upload(client, make_pdf(1, "Policy two"), name="two.pdf")
    r = client.post(
        "/api/policies/apply", json={"file_ids": [f1["file_id"], f2["file_id"]], "custom_policy_id": p["id"]}
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert len(res["outputs"]) == 2 and res["data"]["needs_password"] is True
    out = download(client, res["outputs"][0])
    doc = pymupdf.open(stream=out, filetype="pdf")
    assert doc.needs_pass
    assert doc.authenticate("reader-pw")
    perms = doc.permissions
    assert not perms & pymupdf.PDF_PERM_PRINT
    assert not perms & pymupdf.PDF_PERM_COPY
    assert not perms & pymupdf.PDF_PERM_MODIFY
    assert perms & pymupdf.PDF_PERM_ACCESSIBILITY
    assert "Policy one page 2" in doc[1].get_text()
    doc.close()

    report = client.get(f"/api/policies/encryption/{res['outputs'][0]['file_id']}").json()
    assert report["encrypted"] and report["handler"] == "password"
    assert report["method"] == "AES-256" and report["key_length"] == 256
    assert report["needs_password"] is True
    assert report["permissions"]["print"] is False and report["permissions"]["accessibility"] is True

    audit = client.get(f"/api/policies/{p['id']}/audit").json()
    assert len(audit["applications"]) == 2
    assert client.get(f"/api/policies/{p['id']}").json()["policy"]["applied_count"] == 2


def test_apply_builtin_view_only_generates_owner_password(client, uploaded):
    r = client.post("/api/policies/apply", json={"file_id": uploaded["file_id"], "policy_id": "builtin-view-only"})
    assert r.status_code == 200, r.text
    res = r.json()
    owner_pw = res["data"]["generated_owner_password"]
    assert owner_pw and res["warnings"]
    out = download(client, res["outputs"][0])
    doc = pymupdf.open(stream=out, filetype="pdf")
    assert not doc.needs_pass  # opens without a password
    assert not doc.permissions & pymupdf.PDF_PERM_PRINT
    assert not doc.permissions & pymupdf.PDF_PERM_COPY
    doc.close()
    assert "Hello Folio page 1" in _text(out)


def test_apply_rc4_with_clear_metadata(client, uploaded):
    p = _create_policy(
        client,
        name=_uniq("Clear metadata"),
        kind="password",
        settings={"owner_password": "o-pw", "encryption": "rc4-128", "encrypt_metadata": False},
    )
    r = client.post("/api/policies/apply", json={"file_id": uploaded["file_id"], "custom_policy_id": p["id"]})
    assert r.status_code == 200, r.text
    fid = r.json()["outputs"][0]["file_id"]
    report = client.post("/api/policies/encryption-report", json={"file_id": fid}).json()["data"]
    assert report["method"] == "RC4-128" and report["encrypt_metadata"] is False
    assert "Hello Folio" in _text(download(client, r.json()["outputs"][0]))


def test_apply_unknown_policy(client, uploaded):
    r = client.post("/api/policies/apply", json={"file_id": uploaded["file_id"], "policy_id": "nope"})
    assert r.status_code == 404


def test_folio_policy_unlock(client, uploaded):
    p = _create_policy(
        client,
        name=_uniq("Managed"),
        kind="folio",
        settings={"user_password": "folio-open", "permissions": {"copy": False}},
    )
    assert p["settings"]["has_owner_password"]  # generated and held by Folio
    r = client.post("/api/policies/apply", json={"file_id": uploaded["file_id"], "custom_policy_id": p["id"]})
    assert r.status_code == 200, r.text
    protected = r.json()["outputs"][0]
    assert "generated_owner_password" not in r.json()["data"]
    assert pymupdf.open(stream=download(client, protected), filetype="pdf").needs_pass

    r = client.post("/api/policies/unlock", json={"file_id": protected["file_id"], "policy_id": p["id"]})
    assert r.status_code == 200, r.text
    plain = download(client, r.json()["outputs"][0])
    doc = pymupdf.open(stream=plain, filetype="pdf")
    assert not doc.needs_pass and not (doc.metadata or {}).get("encryption")
    doc.close()

    other = _create_policy(client, name=_uniq("Other managed"), kind="folio")
    r = client.post("/api/policies/unlock", json={"file_id": protected["file_id"], "policy_id": other["id"]})
    assert r.status_code == 403


def test_export_import_policy(client):
    p = _create_policy(
        client,
        name=_uniq("Exportable"),
        kind="password",
        settings={"owner_password": "keep-me", "permissions": {"print": "low", "modify": "forms"}},
    )
    r = client.post("/api/policies/export", json={"policy_id": p["id"]})
    assert r.status_code == 200, r.text
    exported = download(client, r.json()["outputs"][0])
    assert b"keep-me" not in exported and b'"folio_security_policy": 1' in exported
    f = upload(client, exported, name="policy.json", ctype="application/json")
    new_name = _uniq("Imported")
    r = client.post(
        "/api/policies/import", json={"file_id": f["file_id"], "name": new_name, "owner_password": "new-own"}
    )
    assert r.status_code == 200, r.text
    imp = r.json()["policy"]
    assert imp["name"] == new_name and imp["settings"]["has_owner_password"]
    assert imp["settings"]["permissions"]["modify"] == "forms"

    bad = upload(client, b"not json", name="bad.json", ctype="application/json")
    assert client.post("/api/policies/import", json={"file_id": bad["file_id"]}).status_code == 400


# ---- certificate encryption ---------------------------------------------------------------------


def test_encrypt_and_decrypt_with_certificate(client, alice, bob):
    cert, p12 = alice
    src = upload(client, make_pdf(2, "Top secret"))
    cer = upload(client, cert.public_bytes(serialization.Encoding.DER), name="alice.cer", ctype="application/pkix-cert")
    r = client.post(
        "/api/policies/encrypt-cert",
        json={
            "file_id": src["file_id"],
            "recipient_cert_file_ids": [cer["file_id"]],
            "permissions": {"print": "high", "modify": "none", "copy": False, "accessibility": True},
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["recipients"][0]["subject"] == "CN=Alice Recipient"
    enc = res["outputs"][0]
    raw = download(client, enc)
    assert b"Adobe.PubSec" in raw and b"Top secret" not in raw

    report = client.get(f"/api/policies/encryption/{enc['file_id']}").json()
    assert report["handler"] == "certificate" and report["method"] == "AES-256" and report["key_length"] == 256
    assert report["needs_certificate"] is True
    assert len(report["recipients"]) == 1 and "Alice Recipient" in report["recipients"][0]["issuer"]

    key = upload(client, p12, name="alice.p12", ctype="application/x-pkcs12")
    r = client.post(
        "/api/policies/decrypt-cert", json={"file_id": enc["file_id"], "p12_file_id": key["file_id"], "password": "pw"}
    )
    assert r.status_code == 200, r.text
    dec = r.json()
    assert dec["data"]["decrypted_for"] == "CN=Alice Recipient"
    assert dec["data"]["permissions"]["print"] is True and dec["data"]["permissions"]["copy"] is False
    text = _text(download(client, dec["outputs"][0]))
    assert "Top secret page 1" in text and "Top secret page 2" in text

    # Wrong Digital ID password / someone else's Digital ID
    r = client.post(
        "/api/policies/decrypt-cert",
        json={"file_id": enc["file_id"], "p12_file_id": key["file_id"], "password": "nope"},
    )
    assert r.status_code == 400
    bob_key = upload(client, bob[1], name="bob.p12", ctype="application/x-pkcs12")
    r = client.post(
        "/api/policies/decrypt-cert",
        json={"file_id": enc["file_id"], "p12_file_id": bob_key["file_id"], "password": "pw"},
    )
    assert r.status_code == 403

    # A certificate-encrypted file cannot be fed to the password tools
    r = client.post("/api/policies/apply", json={"file_id": enc["file_id"], "policy_id": "builtin-view-only"})
    assert r.status_code == 400 and "certificate" in r.json()["detail"]


def test_encrypt_cert_pem_bundle_and_errors(client, alice, bob, uploaded):
    bundle = alice[0].public_bytes(serialization.Encoding.PEM) + bob[0].public_bytes(serialization.Encoding.PEM)
    pem = upload(client, bundle, name="team.pem", ctype="application/x-pem-file")
    r = client.post(
        "/api/policies/encrypt-cert",
        json={"file_id": uploaded["file_id"], "recipient_cert_file_id": pem["file_id"], "encryption": "aes-128"},
    )
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]["recipients"]) == 2
    enc = r.json()["outputs"][0]
    report = client.get(f"/api/policies/encryption/{enc['file_id']}").json()
    assert report["method"] == "AES-128" and len(report["recipients"]) == 2
    # Bob can open it too
    bob_key = upload(client, bob[1], name="bob.p12", ctype="application/x-pkcs12")
    r = client.post(
        "/api/policies/decrypt-cert",
        json={"file_id": enc["file_id"], "p12_file_id": bob_key["file_id"], "p12_password": "pw"},
    )
    assert r.status_code == 200, r.text

    assert client.post("/api/policies/encrypt-cert", json={"file_id": uploaded["file_id"]}).status_code == 400
    junk = upload(client, b"definitely not a certificate", name="x.cer", ctype="application/pkix-cert")
    r = client.post(
        "/api/policies/encrypt-cert", json={"file_id": uploaded["file_id"], "recipient_cert_file_id": junk["file_id"]}
    )
    assert r.status_code == 400
    # Signing-only certificate is refused unless key usage is ignored
    signer, _ = _identity("Signer Only", encipher=False)
    s = upload(
        client, signer.public_bytes(serialization.Encoding.PEM), name="signer.pem", ctype="application/x-pem-file"
    )
    r = client.post(
        "/api/policies/encrypt-cert", json={"file_id": uploaded["file_id"], "recipient_cert_file_id": s["file_id"]}
    )
    assert r.status_code == 400
    r = client.post(
        "/api/policies/encrypt-cert",
        json={"file_id": uploaded["file_id"], "recipient_cert_file_id": s["file_id"], "ignore_key_usage": True},
    )
    assert r.status_code == 200, r.text


def test_decrypt_cert_rejects_password_files(client, uploaded, alice):
    r = client.post("/api/policies/apply", json={"file_id": uploaded["file_id"], "policy_id": "builtin-view-only"})
    prot = r.json()["outputs"][0]
    key = upload(client, alice[1], name="alice.p12", ctype="application/x-pkcs12")
    r = client.post(
        "/api/policies/decrypt-cert", json={"file_id": prot["file_id"], "p12_file_id": key["file_id"], "password": "pw"}
    )
    assert r.status_code == 400
    r = client.post(
        "/api/policies/decrypt-cert",
        json={"file_id": uploaded["file_id"], "p12_file_id": key["file_id"], "password": "pw"},
    )
    assert r.status_code == 400  # not encrypted at all
    assert client.get(f"/api/policies/encryption/{uploaded['file_id']}").json()["encrypted"] is False


def test_certificate_policy_stores_recipients(client, alice):
    cert, p12 = alice
    cer = upload(
        client, cert.public_bytes(serialization.Encoding.PEM), name="alice.pem", ctype="application/x-pem-file"
    )
    p = _create_policy(
        client,
        name=_uniq("For Alice"),
        kind="certificate",
        settings={"recipients": [cer["file_id"]], "permissions": {"print": "low"}},
    )
    assert p["settings"]["recipients"][0]["subject"] == "CN=Alice Recipient"
    assert "der_b64" not in p["settings"]["recipients"][0]
    # Update the description only: recipients survive (they are matched by fingerprint)
    r = client.put(
        f"/api/policies/{p['id']}",
        json={"name": p["name"], "description": "edited", "kind": "certificate", "settings": p["settings"]},
    )
    assert r.status_code == 200, r.text
    assert len(r.json()["policy"]["settings"]["recipients"]) == 1

    src = upload(client, make_pdf(1, "Alice only"))
    r = client.post("/api/policies/apply", json={"file_id": src["file_id"], "custom_policy_id": p["id"]})
    assert r.status_code == 200, r.text
    enc = r.json()["outputs"][0]
    report = client.get(f"/api/policies/encryption/{enc['file_id']}").json()
    assert report["recipients"][0]["subject"] == "Common Name: Alice Recipient"  # matched via the saved policy
    key = upload(client, p12, name="alice.p12", ctype="application/x-pkcs12")
    r = client.post(
        "/api/policies/decrypt-cert", json={"file_id": enc["file_id"], "p12_file_id": key["file_id"], "password": "pw"}
    )
    assert r.status_code == 200, r.text
    assert (
        r.json()["data"]["permissions"]["print"] is True
        and r.json()["data"]["permissions"]["print_high_quality"] is False
    )
    assert "Alice only page 1" in _text(download(client, r.json()["outputs"][0]))

    # The built-in recipients policy needs certificates at apply time
    r = client.post(
        "/api/policies/apply", json={"file_id": src["file_id"], "policy_id": "builtin-encrypt-for-recipients"}
    )
    assert r.status_code == 400
    r = client.post(
        "/api/policies/apply",
        json={
            "file_id": src["file_id"],
            "policy_id": "builtin-encrypt-for-recipients",
            "recipient_cert_file_id": cer["file_id"],
        },
    )
    assert r.status_code == 200, r.text


# ---- redaction codes ----------------------------------------------------------------------------


def test_code_sets_contain_foia(client):
    r = client.get("/api/policies/redaction-codes")
    assert r.status_code == 200
    sets = {s["id"]: s for s in r.json()["sets"]}
    assert {"us-foia", "us-privacy-act", "uk-foia", "gdpr-art9"} <= set(sets)
    foia = {c["code"]: c["description"] for c in sets["us-foia"]["codes"]}
    assert "(b)(6)" in foia and "privacy" in foia["(b)(6)"].lower()
    assert "s.40" in {c["code"] for c in sets["uk-foia"]["codes"]}
    assert client.get("/api/policies/redaction-codes/us-foia").json()["set"]["builtin"] is True


def test_custom_code_set_crud(client):
    name = _uniq("Internal")
    r = client.post(
        "/api/policies/redaction-codes",
        json={"name": name, "codes": "HR-1 | Staff disciplinary matter\nLEGAL | Privileged legal advice"},
    )
    assert r.status_code == 200, r.text
    s = r.json()["set"]
    assert [c["code"] for c in s["codes"]] == ["HR-1", "LEGAL"]
    r = client.put(
        f"/api/policies/redaction-codes/{s['id']}",
        json={"name": name, "codes": [{"code": "HR-1", "description": "Staff matter"}, {"code": "HR-2"}]},
    )
    assert r.status_code == 200 and len(r.json()["set"]["codes"]) == 2
    r = client.post("/api/policies/redaction-codes/export", json={"set_id": s["id"]})
    assert r.status_code == 200
    assert b"HR-2" in download(client, r.json()["outputs"][0])

    data = b"code,description\nX-1,First custom\nX-2,Second custom\n"
    f = upload(client, data, name="codes.csv", ctype="text/csv")
    r = client.post("/api/policies/redaction-codes/import", json={"file_id": f["file_id"], "name": _uniq("CSV codes")})
    assert r.status_code == 200, r.text
    assert [c["code"] for c in r.json()["set"]["codes"]] == ["X-1", "X-2"]

    assert client.post("/api/policies/redaction-codes", json={"name": _uniq("empty"), "codes": ""}).status_code == 400
    assert client.delete("/api/policies/redaction-codes/us-foia").status_code == 400
    assert client.delete(f"/api/policies/redaction-codes/{s['id']}").status_code == 200
    assert client.get(f"/api/policies/redaction-codes/{s['id']}").status_code == 404


def test_redact_coded_removes_text_and_shows_codes(client):
    f = upload(client, _sensitive_pdf(), name="case.pdf")
    r = client.post(
        "/api/policies/redact-coded",
        json={
            "file_id": f["file_id"],
            "search": {"terms": "John Smith", "pii": ["ssn", "email"], "pages": "1-2"},
            "codes": ["(b)(6)"],
            "code_set": "us-foia",
            "reason": "Third-party personal data",
            "appearance": {"fill": "#000000", "overlay_text": "codes", "text_color": "#FFFFFF", "font_size": 9},
            "add_log_page": True,
            "export_log": True,
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["redactions"] == 6  # name, SSN, email on pages 1-2
    assert res["data"]["by_code"] == {"(b)(6)": 6}
    assert res["data"]["log_pages"] == 1
    entry = res["data"]["log"][0]
    assert entry["codes"] == "(b)(6)" and "privacy" in entry["descriptions"].lower()
    assert entry["reason"] == "Third-party personal data"
    assert "John" not in str(res["data"]["log"])  # the redacted text is never logged

    out = download(client, res["outputs"][0])
    doc = pymupdf.open(stream=out, filetype="pdf")
    assert doc.page_count == 4
    for i in (0, 1):
        t = doc[i].get_text()
        assert "John Smith" not in t and "123-45-6789" not in t and "example.com" not in t
        assert "(b)(6)" in t and f"Case file page {i + 1}" in t
        assert not list(doc[i].annots())
    assert "John Smith" in doc[2].get_text()  # page 3 was out of scope
    log_text = doc[3].get_text()
    assert "Redaction log" in log_text and "(b)(6)" in log_text and "Third-party personal data" in log_text
    doc.close()

    rows = list(csv.reader(io.StringIO(download(client, res["outputs"][1]).decode("utf-8-sig"))))
    assert rows[0][:3] == ["n", "page", "codes"] and len(rows) == 7


def test_redact_coded_regions_and_custom_overlay(client):
    f = upload(client, _sensitive_pdf(), name="case.pdf")
    doc = pymupdf.open(stream=_sensitive_pdf(), filetype="pdf")
    rect = doc[0].search_for("123-45-6789")[0]
    doc.close()
    r = client.post(
        "/api/policies/redact-coded",
        json={
            "file_id": f["file_id"],
            "items": [
                {"page": 1, "rects": [[rect.x0, rect.y0, rect.x1, rect.y1]], "codes": "s.40"},
                {"page": 3, "whole_page": True, "codes": ["s.24"]},
            ],
            "code_set": "uk-foia",
            "use_code_descriptions": False,
            "overlay_text": "custom",
            "custom_text": "WITHHELD",
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["redactions"] == 2 and res["data"]["by_code"] == {"s.40": 1, "s.24": 1}
    out = pymupdf.open(stream=download(client, res["outputs"][0]), filetype="pdf")
    assert "123-45-6789" not in out[0].get_text() and "WITHHELD" in out[0].get_text()
    assert "John Smith" in out[0].get_text()  # only the SSN region was redacted on page 1
    assert "Case file" not in out[2].get_text()
    assert "Case file page 2" in out[1].get_text()
    out.close()


def test_redact_coded_errors(client):
    f = upload(client, _sensitive_pdf(), name="case.pdf")
    r = client.post("/api/policies/redact-coded", json={"file_id": f["file_id"], "codes": "(b)(6)"})
    assert r.status_code == 400  # nothing to redact
    r = client.post(
        "/api/policies/redact-coded", json={"file_id": f["file_id"], "items": [{"page": 9, "rects": [[0, 0, 10, 10]]}]}
    )
    assert r.status_code == 400
    r = client.post("/api/policies/redact-coded", json={"file_id": f["file_id"], "occurrence_ids": "garbage"})
    assert r.status_code == 400
    r = client.post("/api/policies/redact-coded", json={"file_id": f["file_id"], "terms": "nowhere-to-be-found"})
    assert r.status_code == 400
    r = client.post("/api/policies/redact-coded", json={"file_id": f["file_id"], "regex": "([", "codes": "x"})
    assert r.status_code == 400
    r = client.post(
        "/api/policies/redact-coded",
        json={"file_id": f["file_id"], "terms": "John", "custom_code_set_id": str(uuid.uuid4())},
    )
    assert r.status_code == 404


def test_search_mark_then_apply(client):
    f = upload(client, _sensitive_pdf(), name="case.pdf")
    r = client.post("/api/policies/redact-search", json={"file_id": f["file_id"], "term": "John Smith"})
    assert r.status_code == 200, r.text
    occ = r.json()["data"]["occurrences"]
    assert len(occ) == 3 and [o["page"] for o in occ] == [1, 2, 3]
    assert occ[0]["text"] == "John Smith" and "Applicant" in occ[0]["context"]

    chosen = [occ[0]["id"], occ[2]["id"]]
    r = client.post(
        "/api/policies/redact-marks",
        json={
            "file_id": f["file_id"],
            "occurrence_ids": chosen,
            "codes": "s.40",
            "author": "Reviewer Ann",
            "reason": "Personal data of a third party",
        },
    )
    assert r.status_code == 200, r.text
    marked = r.json()["outputs"][0]
    assert r.json()["data"]["marked"] == 2

    doc = pymupdf.open(stream=download(client, marked), filetype="pdf")
    assert "John Smith" in doc[0].get_text()  # marks do not remove anything yet
    page0 = doc[0]
    annots = list(page0.annots())
    assert len(annots) == 1 and annots[0].type[1] == "Redact"
    assert annots[0].info["title"] == "Reviewer Ann"
    assert doc.xref_get_key(annots[0].xref, "OverlayText")[1] == "s.40"
    doc.close()

    pend = client.get(f"/api/policies/redact-pending/{marked['file_id']}").json()
    assert pend["count"] == 2 and {m["page"] for m in pend["marks"]} == {1, 3}
    assert pend["marks"][0]["codes"] == ["s.40"] and pend["marks"][0]["author"] == "Reviewer Ann"

    r = client.post("/api/policies/redact-apply", json={"file_id": marked["file_id"], "add_log_page": True})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["redactions"] == 2 and res["data"]["pages_redacted"] == 2
    assert res["data"]["log"][0]["descriptions"] == "Personal information"
    assert res["data"]["log"][0]["reason"] == "Personal data of a third party"
    out = pymupdf.open(stream=download(client, res["outputs"][0]), filetype="pdf")
    assert "John Smith" not in out[0].get_text() and "s.40" in out[0].get_text()
    assert "John Smith" in out[1].get_text()  # not chosen
    assert "John Smith" not in out[2].get_text()
    assert out.page_count == 4 and "Redaction log" in out[3].get_text()
    out.close()

    # Nothing left to apply on the redacted output
    r = client.post("/api/policies/redact-apply", json={"file_id": res["outputs"][0]["file_id"]})
    assert r.status_code == 400
    assert client.get(f"/api/policies/redact-pending/{res['outputs'][0]['file_id']}").json()["count"] == 0


def test_redact_search_errors_and_pii(client):
    f = upload(client, _sensitive_pdf(), name="case.pdf")
    assert client.post("/api/policies/redact-search", json={"file_id": f["file_id"]}).status_code == 400
    r = client.post("/api/policies/redact-search", json={"file_id": f["file_id"], "pii": ["bogus"]})
    assert r.status_code == 400
    r = client.post("/api/policies/redact-search", json={"file_id": f["file_id"], "emails": True, "pages": "2"})
    assert r.status_code == 200
    occ = r.json()["data"]["occurrences"]
    assert len(occ) == 1 and occ[0]["kind"] == "pii" and occ[0]["page"] == 2


def test_redact_with_custom_codes_and_descriptions(client):
    f = upload(client, _sensitive_pdf(), name="case.pdf")
    r = client.post(
        "/api/policies/redact-coded",
        json={
            "file_id": f["file_id"],
            "terms": "123-45-6789",
            "pages": "1",
            "codes": "ID",
            "custom_codes": "ID | National ID",
            "use_code_descriptions": True,
            "font_size": 8,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["log"][0]["descriptions"] == "National ID"
    out = pymupdf.open(stream=download(client, r.json()["outputs"][0]), filetype="pdf")
    assert "National ID" in out[0].get_text() and "123-45-6789" not in out[0].get_text()
    out.close()


def test_redact_password_protected_input(client):
    src = upload(client, _sensitive_pdf(), name="case.pdf")
    r = client.post(
        "/api/policies/apply",
        json={"file_id": src["file_id"], "policy_id": "builtin-view-only", "user_password": "letmein"},
    )
    prot = r.json()["outputs"][0]
    r = client.post(
        "/api/policies/redact-coded", json={"file_id": prot["file_id"], "terms": "John Smith", "codes": "(b)(6)"}
    )
    assert r.status_code == 401
    r = client.post(
        "/api/policies/redact-coded",
        json={"file_id": prot["file_id"], "password": "letmein", "terms": "John Smith", "codes": "(b)(6)"},
    )
    assert r.status_code == 200, r.text
    assert "John Smith" not in _text(download(client, r.json()["outputs"][0]))


def test_aes128_report_and_generic_form_fields(client, uploaded):
    """The flat fields the generic tool form posts work for apply and encrypt-cert."""
    p = _create_policy(client, name=_uniq("AES128"), kind="password", settings={"encryption": "aes-128"})
    r = client.post(
        "/api/policies/apply",
        json={
            "file_id": uploaded["file_id"],
            "policy_id": "builtin-view-only",
            "custom_policy_id": p["id"],
            "user_password": "",
            "owner_password": "own-128",
            "recipient_cert_file_id": None,
            "password": "",
        },
    )
    assert r.status_code == 200, r.text
    assert "generated_owner_password" not in r.json()["data"]
    report = client.get(f"/api/policies/encryption/{r.json()['outputs'][0]['file_id']}").json()
    assert report["method"] == "AES-128" and report["key_length"] == 128 and report["needs_password"] is False


def test_trust_store_recipient(client, alice):
    try:
        from app.models.certificates import TrustedCertificate
    except Exception:  # noqa: BLE001
        pytest.skip("certificate trust store not available")
    from app.db import session_scope

    cert, p12 = alice
    tid = str(uuid.uuid4())
    with session_scope() as s:
        s.add(
            TrustedCertificate(
                id=tid,
                owner="ip:testclient",
                subject=cert.subject.rfc4514_string(),
                common_name="Alice Recipient",
                issuer=cert.issuer.rfc4514_string(),
                serial=format(cert.serial_number, "x"),
                not_before=cert.not_valid_before_utc.replace(tzinfo=None),
                not_after=cert.not_valid_after_utc.replace(tzinfo=None),
                fingerprint=uuid.uuid4().hex,
                cert_der=cert.public_bytes(serialization.Encoding.DER),
            )
        )
    src = upload(client, make_pdf(1, "Trusted recipient"))
    r = client.post("/api/policies/encrypt-cert", json={"file_id": src["file_id"], "recipient_ids": tid})
    assert r.status_code == 200, r.text
    enc = r.json()["outputs"][0]
    key = upload(client, p12, name="alice.p12", ctype="application/x-pkcs12")
    r = client.post(
        "/api/policies/decrypt-cert", json={"file_id": enc["file_id"], "p12_file_id": key["file_id"], "password": "pw"}
    )
    assert r.status_code == 200, r.text
    r = client.post("/api/policies/encrypt-cert", json={"file_id": src["file_id"], "recipient_ids": str(uuid.uuid4())})
    assert r.status_code == 404


# ---- rotated pages, bounds, unicode, logs (review fixes) ----------------------------------------


def _rotated_pdf(rotation: int = 90) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "TOPWORD", fontsize=11)
    page.insert_text((72, 750), "LOWWORD here", fontsize=11)
    page.set_rotation(rotation)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_whole_page_redaction_on_rotated_page(client, rotation):
    src = upload(client, _rotated_pdf(rotation))
    r = client.post(
        "/api/policies/redact-coded",
        json={"file_id": src["file_id"], "items": [{"page": 1, "whole_page": True, "codes": "(b)(6)"}]},
    )
    assert r.status_code == 200, r.text
    out = download(client, r.json()["outputs"][0])
    text = _text(out)
    assert "TOPWORD" not in text and "LOWWORD" not in text and "here" not in text
    assert "(b)(6)" in text
    doc = pymupdf.open(stream=out, filetype="pdf")
    assert doc[0].rotation == rotation
    doc.close()


def test_occurrence_ids_and_rects_on_rotated_page(client):
    src = upload(client, _rotated_pdf(90))
    found = client.post("/api/policies/redact-search", json={"file_id": src["file_id"], "term": "LOWWORD"}).json()
    occ = found["data"]["occurrences"]
    assert len(occ) == 1 and "LOWWORD here" in occ[0]["context"]
    r = client.post(
        "/api/policies/redact-marks",
        json={"file_id": src["file_id"], "occurrence_ids": [occ[0]["id"]], "codes": "(b)(6)"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["marked"] == 1
    marked = r.json()["outputs"][0]
    applied = client.post("/api/policies/redact-apply", json={"file_id": marked["file_id"]})
    assert applied.status_code == 200, applied.text
    text = _text(download(client, applied.json()["outputs"][0]))
    assert "LOWWORD" not in text and "TOPWORD" in text and "here" in text

    # A region given in unrotated coordinates beyond the rotated width (595) is honoured too.
    r = client.post(
        "/api/policies/redact-coded",
        json={"file_id": src["file_id"], "items": [{"page": 1, "rects": [[60, 730, 300, 760]]}], "codes": "(b)(6)"},
    )
    assert r.status_code == 200, r.text
    text = _text(download(client, r.json()["outputs"][0]))
    assert "LOWWORD" not in text and "TOPWORD" in text


def test_bad_coordinates_rejected(client):
    src = upload(client, make_pdf(1, "Bounds"))
    r = client.post(
        "/api/policies/redact-coded",
        json={"file_id": src["file_id"], "items": [{"page": 1, "rects": [[-1e40, 0, 1e40, 900]]}], "codes": "(b)(6)"},
    )
    assert r.status_code == 400
    for oid in ("1:nan:nan:inf:inf", "1:-inf:-inf:inf:inf", "1:0:0:1e40:5"):
        r = client.post(
            "/api/policies/redact-marks", json={"file_id": src["file_id"], "occurrence_ids": oid, "codes": "(b)(6)"}
        )
        assert r.status_code == 400, (oid, r.text)
    r = client.post(
        "/api/policies/redact-coded",
        json={"file_id": src["file_id"], "items": [{"page": 1, "rects": [[1, 2, 3]]}], "codes": "(b)(6)"},
    )
    assert r.status_code == 400


def test_code_set_import_rejects_binary(client):
    doc = pymupdf.open()
    for i in range(4):
        doc.new_page().insert_text((72, 72), f"page {i}")
    bad = upload(client, doc.tobytes(), name="x.bin", ctype="application/octet-stream")
    doc.close()
    r = client.post("/api/policies/redaction-codes/import", json={"file_id": bad["file_id"]})
    assert r.status_code in (400, 422), r.text
    weird = upload(client, b"code,description\r\x00junk\rmore", name="y.csv", ctype="text/csv")
    r = client.post("/api/policies/redaction-codes/import", json={"file_id": weird["file_id"]})
    assert r.status_code == 400


def test_existing_marks_are_logged_by_redact_coded(client):
    first = upload(client, _sensitive_pdf())
    r = client.post(
        "/api/policies/redact-marks",
        json={"file_id": first["file_id"], "search": {"terms": "John Smith"}, "codes": "(b)(7)(C)"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["marked"] == 3
    marked = r.json()["outputs"][0]
    r = client.post(
        "/api/policies/redact-coded",
        json={"file_id": marked["file_id"], "search": {"terms": "Contact"}, "codes": "(b)(6)", "export_log": True},
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["redactions"] == 6 and len(data["log"]) == 6
    assert data["by_code"] == {"(b)(7)(C)": 3, "(b)(6)": 3}
    assert [e["n"] for e in data["log"]] == [1, 2, 3, 4, 5, 6]
    csv_rows = list(csv.reader(io.StringIO(download(client, r.json()["outputs"][1]).decode("utf-8-sig"))))
    assert len(csv_rows) == 7
    text = _text(download(client, r.json()["outputs"][0]))
    assert "John Smith" not in text and "Contact" not in text


def test_unicode_overlay_and_log_page(client):
    src = upload(client, make_pdf(1, "Unicode target"))
    custom = "ZURÜCKGEHALTEN 東京 Ωmega"
    r = client.post(
        "/api/policies/redact-coded",
        json={
            "file_id": src["file_id"],
            "items": [{"page": 1, "whole_page": True}],
            "appearance": {"overlay_text": "custom", "custom_text": custom, "font_size": 14},
            "add_log_page": True,
            "reason": "Données privées 東京",
        },
    )
    assert r.status_code == 200, r.text
    out = download(client, r.json()["outputs"][0])
    doc = pymupdf.open(stream=out, filetype="pdf")
    assert doc.page_count == 2
    first = " ".join(doc[0].get_text().split())
    log = " ".join(doc[1].get_text().split())
    doc.close()
    assert "Unicode target" not in first
    for word in ("ZURÜCKGEHALTEN", "東京", "Ωmega"):
        assert word in first
    assert "Données" in log and "東京" in log and "Redaction log" in log


def test_encryption_report_names_recipients(client, alice, bob):
    src = upload(client, make_pdf(1, "For two"))
    cers = [
        upload(client, c.public_bytes(serialization.Encoding.PEM), name=f"{n}.pem", ctype="application/x-pem-file")
        for n, c in (("alice", alice[0]), ("bob", bob[0]))
    ]
    r = client.post(
        "/api/policies/encrypt-cert",
        json={"file_id": src["file_id"], "recipient_cert_file_ids": [c["file_id"] for c in cers]},
    )
    assert r.status_code == 200, r.text
    report = client.get(f"/api/policies/encryption/{r.json()['outputs'][0]['file_id']}").json()
    subjects = sorted(x["subject"] or "" for x in report["recipients"])
    assert len(subjects) == 2 and "Alice Recipient" in subjects[0] and "Bob Recipient" in subjects[1]


def test_frontend_tool_ids_have_tiers():
    for tool_id in ("find-redaction-occurrences", "mark-for-redaction", "apply-redaction-marks"):
        assert plans.TOOL_TIERS[tool_id] == "pro"


# ---- Folio-managed policies: document registry and revocation ------------------------------------


@pytest.fixture
def _fresh_status_limit():
    from app.tools import policies as mod

    mod.status_limiter.reset()
    yield
    mod.status_limiter.reset()


def _apply_folio(client, file_id: str, policy_id: str, **extra) -> tuple[dict, str]:
    r = client.post("/api/policies/apply", json={"file_id": file_id, "custom_policy_id": policy_id, **extra})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["outputs"][0], body["data"]["documents"][0]["doc_id"]


def test_folio_policy_registers_document_and_embeds_ids(client, uploaded, _fresh_status_limit):
    import pikepdf

    from app.db import session_scope
    from app.models.policies import PolicyDocument
    from app.tools import policies as mod

    p = _create_policy(client, name=_uniq("Registry"), kind="folio", settings={"permissions": {"modify": "none"}})
    out, doc_id = _apply_folio(client, uploaded["file_id"], p["id"], document_recipients="Reader@Example.com")
    assert len(doc_id) == 32
    with session_scope() as s:
        row = s.get(PolicyDocument, doc_id)
        assert row is not None and row.policy_id == p["id"] and row.recipients == ["reader@example.com"]
    data = download(client, out)
    with pikepdf.open(io.BytesIO(data)) as pdf:
        assert pdf.is_encrypted
        assert str(pdf.Root.FolioPolicy.DocId) == "/" + doc_id
        meta = pdf.open_metadata()
        assert meta["{" + mod.FOLIO_POLICY_NS + "}docId"] == doc_id
        assert meta["{" + mod.FOLIO_POLICY_NS + "}policyId"] == p["id"]
    assert mod.read_policy_marker(mod.store.path(out["file_id"])) == {"doc_id": doc_id, "policy_id": p["id"]}

    # Named readers only: an anonymous caller is refused, the owner's listing shows the row.
    st = client.get(f"/api/policies/documents/{doc_id}/status").json()
    assert st["state"] == "forbidden" and st["read_only"] is True and st["message"]
    docs = client.get(f"/api/policies/{p['id']}/documents").json()["documents"]
    assert [d["doc_id"] for d in docs] == [doc_id] and docs[0]["state"] == "ok"
    assert client.get("/api/policies/documents/" + "0" * 32 + "/status").status_code == 404
    assert client.get("/api/policies/documents/not-hex/status").status_code == 404


def test_folio_marker_readable_when_open_password_set(client, uploaded):
    from app.tools import policies as mod

    p = _create_policy(client, name=_uniq("Open pw"), kind="folio", settings={"user_password": "open-sesame"})
    out, doc_id = _apply_folio(client, uploaded["file_id"], p["id"])
    assert mod.read_policy_marker(mod.store.path(out["file_id"]))["doc_id"] == doc_id


def test_folio_status_follows_policy_expiry_and_revocation(client, uploaded, _fresh_status_limit):
    p = _create_policy(client, name=_uniq("Expiring"), kind="folio", settings={"permissions": {"modify": "all"}})
    _out, doc_id = _apply_folio(client, uploaded["file_id"], p["id"])
    st = client.get(f"/api/policies/documents/{doc_id}/status").json()
    assert st["state"] == "ok" and st["read_only"] is False

    past = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)).isoformat()
    r = client.patch(f"/api/policies/{p['id']}/access", json={"expires_at": past, "expiry_action": "read_only"})
    assert r.status_code == 200, r.text
    assert r.json()["policy"]["settings"]["expiry_action"] == "read_only"
    st = client.get(f"/api/policies/documents/{doc_id}/status").json()
    assert st["state"] == "expired" and st["read_only"] is True

    future = (dt.datetime.now(dt.UTC) + dt.timedelta(days=3)).isoformat()
    client.patch(f"/api/policies/{p['id']}/access", json={"expires_at": future})
    assert client.get(f"/api/policies/documents/{doc_id}/status").json()["state"] == "ok"

    r = client.post(f"/api/policies/documents/{doc_id}/revoke", json={"reason": "Sent to the wrong client"})
    assert r.status_code == 200 and r.json()["document"]["state"] == "revoked"
    st = client.get(f"/api/policies/documents/{doc_id}/status").json()
    assert st["state"] == "revoked" and st["read_only"] is True
    assert client.post(f"/api/policies/documents/{doc_id}/unrevoke").json()["document"]["state"] == "ok"
    assert client.get(f"/api/policies/documents/{doc_id}/status").json()["state"] == "ok"

    audit = client.get(f"/api/policies/{p['id']}/audit").json()
    actions = [e["action"] for e in audit["events"]]
    assert {"issued", "revoked", "unrevoked"} <= set(actions)

    # Only the owner may revoke: another caller gets the same 404 as an unknown id.
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app, client=("203.0.113.9", 5000)) as other:
        assert other.post(f"/api/policies/documents/{doc_id}/revoke").status_code == 404
        assert other.get(f"/api/policies/{p['id']}/documents").status_code == 404

    # Access settings belong to Folio-managed policies only.
    pw = _create_policy(client, name=_uniq("Plain"), kind="password")
    assert client.patch(f"/api/policies/{pw['id']}/access", json={"expires_at": future}).status_code == 400
    r = client.post(
        "/api/policies", json={"name": _uniq("Bad"), "kind": "password", "settings": {"expires_at": future}}
    )
    assert r.status_code == 400


def test_status_endpoint_is_rate_limited(client, uploaded, _fresh_status_limit, monkeypatch):
    from app.tools import policies as mod

    monkeypatch.setattr(mod.status_limiter, "limit", 3)
    p = _create_policy(client, name=_uniq("Limited"), kind="folio")
    _out, doc_id = _apply_folio(client, uploaded["file_id"], p["id"])
    codes = [client.get(f"/api/policies/documents/{doc_id}/status").status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3] == 429


def test_share_link_refuses_revoked_or_expired_document(client, uploaded, monkeypatch, _fresh_status_limit):
    from fastapi.testclient import TestClient

    from app.config import settings
    from app.main import app
    from app.tools import share as sh

    monkeypatch.setattr(settings, "supabase_url", "")
    sh.limiter.reset()
    p = _create_policy(client, name=_uniq("Shared doc"), kind="folio")
    out, doc_id = _apply_folio(client, uploaded["file_id"], p["id"])
    r = client.post("/api/share/links", json={"file_id": out["file_id"]})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    guest = TestClient(app)
    assert guest.get(f"/api/share/public/{token}").status_code == 200
    assert client.post(f"/api/policies/documents/{doc_id}/revoke").status_code == 200
    r = guest.get(f"/api/share/public/{token}")
    assert r.status_code == 410 and r.json()["detail"]["code"] == "policy_revoked"
    assert guest.get(f"/api/share/public/{token}/file").status_code == 410
    client.post(f"/api/policies/documents/{doc_id}/unrevoke")
    assert guest.get(f"/api/share/public/{token}").status_code == 200
    past = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)).isoformat()
    client.patch(f"/api/policies/{p['id']}/access", json={"expires_at": past})
    r = guest.get(f"/api/share/public/{token}")
    assert r.status_code == 410 and r.json()["detail"]["code"] == "policy_expired"


def test_org_shared_policy_and_code_set_visible_read_only(aclient):
    from .test_teams import create_org, join, login

    _owner_id, owner = login(aclient, "sec-owner@acme.com")
    org = create_org(aclient, owner, "Sec Org")
    _member_id, member = join(aclient, org["id"], owner, "sec-member@acme.com")
    r = aclient.post("/api/policies", json={"name": "Org NDA policy", "kind": "folio"}, headers=owner)
    assert r.status_code == 200, r.text
    pol = r.json()["policy"]
    r = aclient.post(
        "/api/policies/redaction-codes",
        json={"name": "Org codes", "codes": [{"code": "X1", "description": "Internal"}]},
        headers=owner,
    )
    assert r.status_code == 200, r.text
    cs = r.json()["set"]
    # Not shared yet: invisible to the member.
    listed = aclient.get("/api/policies", headers=member).json()["policies"]
    assert pol["id"] not in [x["id"] for x in listed]
    for kind, ref in (("policy", pol["id"]), ("redaction-codes", cs["id"])):
        r = aclient.post(f"/api/teams/orgs/{org['id']}/shared", json={"kind": kind, "ref_id": ref}, headers=owner)
        assert r.status_code == 201, r.text

    listed = aclient.get("/api/policies", headers=member).json()["policies"]
    shared = next(x for x in listed if x["id"] == pol["id"])
    assert shared["readonly"] is True and shared["shared"]["org_name"] == "Sec Org"
    sets = aclient.get("/api/policies/redaction-codes", headers=member).json()["sets"]
    shared_set = next(x for x in sets if x["id"] == cs["id"])
    assert shared_set["readonly"] is True and shared_set["codes"][0]["code"] == "X1"
    # Read-only: the member cannot change or delete it, but can duplicate it.
    body = {"name": "Hijack", "kind": "folio"}
    assert aclient.put(f"/api/policies/{pol['id']}", json=body, headers=member).status_code == 404
    assert aclient.delete(f"/api/policies/{pol['id']}", headers=member).status_code == 404
    r = aclient.post(f"/api/policies/{pol['id']}/duplicate", json={}, headers=member)
    assert r.status_code == 200, r.text
    copy = r.json()["policy"]
    assert copy["id"] != pol["id"] and copy["name"].startswith("Org NDA policy") and "readonly" not in copy
    r = aclient.post(f"/api/policies/redaction-codes/{cs['id']}/duplicate", json={}, headers=member)
    assert r.status_code == 200 and r.json()["set"]["codes"][0]["code"] == "X1"
    # An outsider sees none of it.
    _, outsider = login(aclient, "nobody@else.com")
    assert pol["id"] not in [x["id"] for x in aclient.get("/api/policies", headers=outsider).json()["policies"]]
    assert aclient.post(f"/api/policies/{pol['id']}/duplicate", json={}, headers=outsider).status_code == 404


def test_duplicating_shared_password_policy_does_not_copy_passwords(aclient):
    from .test_teams import create_org, join, login

    _oid, owner = login(aclient, "pw-owner@acme.com")
    org = create_org(aclient, owner, "Pw Org")
    _mid, member = join(aclient, org["id"], owner, "pw-member@acme.com")
    r = aclient.post(
        "/api/policies",
        json={
            "name": "Board pack",
            "kind": "password",
            "settings": {"user_password": "SecretOpen1", "owner_password": "SecretOwner1"},
        },
        headers=owner,
    )
    assert r.status_code == 200, r.text
    pol = r.json()["policy"]
    r = aclient.post(f"/api/teams/orgs/{org['id']}/shared", json={"kind": "policy", "ref_id": pol["id"]}, headers=owner)
    assert r.status_code == 201, r.text

    # The member cannot export the shared policy itself...
    r = aclient.post("/api/policies/export", json={"policy_id": pol["id"], "include_passwords": True}, headers=member)
    assert r.status_code == 404
    # ...and a duplicate of it carries no stored passwords.
    r = aclient.post(f"/api/policies/{pol['id']}/duplicate", json={}, headers=member)
    assert r.status_code == 200, r.text
    copy = r.json()["policy"]
    assert copy["settings"]["has_user_password"] is False and copy["settings"]["has_owner_password"] is False
    assert any("passwords were not copied" in w for w in r.json()["warnings"])
    r = aclient.post("/api/policies/export", json={"policy_id": copy["id"], "include_passwords": True}, headers=member)
    assert r.status_code == 200, r.text
    data = aclient.get(r.json()["outputs"][0]["download_url"], headers=member).content
    assert b"SecretOpen1" not in data and b"SecretOwner1" not in data

    # The owner's own duplicate still keeps the passwords (it is their secret).
    r = aclient.post(f"/api/policies/{pol['id']}/duplicate", json={}, headers=owner)
    assert r.status_code == 200 and r.json()["policy"]["settings"]["has_user_password"] is True


def test_member_can_revoke_documents_they_issued_under_shared_policy(aclient, sample_pdf):
    from app.tools import policies as mod

    from .test_teams import create_org, join, login

    mod.status_limiter.reset()
    _oid, owner = login(aclient, "fs-owner@acme.com")
    org = create_org(aclient, owner, "Fs Org")
    _mid, member = join(aclient, org["id"], owner, "fs-member@acme.com")
    pol = aclient.post("/api/policies", json={"name": "Org managed", "kind": "folio"}, headers=owner).json()["policy"]
    r = aclient.post(f"/api/teams/orgs/{org['id']}/shared", json={"kind": "policy", "ref_id": pol["id"]}, headers=owner)
    assert r.status_code == 201, r.text

    pdf_part = [("files", ("m.pdf", io.BytesIO(sample_pdf), "application/pdf"))]
    r = aclient.post("/api/files", files=pdf_part, headers=member)
    assert r.status_code == 200, r.text
    fid = r.json()[0]["file_id"]
    r = aclient.post("/api/policies/apply", json={"file_id": fid, "custom_policy_id": pol["id"]}, headers=member)
    assert r.status_code == 200, r.text
    doc_id = r.json()["data"]["documents"][0]["doc_id"]

    issued = aclient.get("/api/policies/documents/issued", headers=member).json()["documents"]
    assert [d["doc_id"] for d in issued] == [doc_id] and issued[0]["policy"] == "Org managed"
    r = aclient.post(f"/api/policies/documents/{doc_id}/revoke", json={"reason": "wrong client"}, headers=member)
    assert r.status_code == 200, r.text
    assert r.json()["document"]["state"] == "revoked"
    # The policy owner keeps control too.
    assert aclient.post(f"/api/policies/documents/{doc_id}/unrevoke", headers=owner).json()["document"]["state"] == "ok"
    # Someone who neither owns the policy nor issued the document cannot.
    _, outsider = login(aclient, "fs-outsider@else.com")
    assert aclient.post(f"/api/policies/documents/{doc_id}/revoke", headers=outsider).status_code == 404
    assert aclient.get("/api/policies/documents/issued", headers=outsider).json()["documents"] == []
    mod.status_limiter.reset()
