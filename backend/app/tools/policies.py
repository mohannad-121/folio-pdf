"""Protect extras (Acrobat's *Protect* tool): security policies, certificate encryption and
redaction codes.

PDF mechanics:

* **Password policies** use the Standard security handler. PyMuPDF writes the ``/Encrypt``
  dictionary (AES-256 = V5/R6, AES-128 = V4/R4 with an ``AESV2`` crypt filter, RC4-128 = V2/R3) with
  the ``/P`` permission bits (print, high-quality print, modify, copy, annotate, fill forms,
  accessibility, assemble). Leaving the XMP metadata in clear text (``/EncryptMetadata false``)
  needs crypt filters, which PyMuPDF does not expose, so that case is written with pikepdf/QPDF.
  Only strings and streams are encrypted; the page tree and every object are kept as they are.
* **Certificate encryption** uses the public-key handler (``/Filter /Adobe.PubSec``,
  ``/SubFilter /adbe.pkcs7.s5``) through pyHanko: a random file key (the seed) and the 4-byte
  permission flags are wrapped in a CMS EnvelopedData per recipient (``/Recipients`` in the
  crypt filter), encrypted to each recipient's public key. Only someone holding one of the private
  keys (a PKCS#12 Digital ID) can open the file; there is no password. ISO 32004 MACs are not
  written because Acrobat does not read them yet.
* **Redaction codes** are Redact annotations (``/Subtype /Redact``) whose ``/OverlayText`` is the
  code label (FOIA ``(b)(6)``, UK FOIA ``s.40`` ...). "Mark" only adds the annotations (with the
  author in ``/T``, the codes and reason in ``/Contents`` plus a private ``/FolioRedaction`` JSON
  string); "apply" runs MuPDF's redaction, which removes the text, image pixels and line art under
  each rectangle from the content streams, then paints the fill and the overlay text in their place.
  A redaction log (one row per redaction: page, codes, descriptions, reason) is returned as data and
  can be appended to the document as extra pages or exported as CSV. The redacted text itself is
  never written to the log.

Policies and custom code sets are stored per owner (see ``app.models.policies``).
"""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import html
import io
import json
import math
import re
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import pikepdf
import pymupdf
from asn1crypto import cms as acms
from asn1crypto import x509 as ax509
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.serialization import pkcs7, pkcs12
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import Principal, client_ip, get_principal
from ..db import User, get_db, iso, session_scope, to_naive_utc, utcnow
from ..models.policies import (
    PolicyApplication,
    PolicyDocument,
    PolicyDocumentEvent,
    RecipientCertificate,
    RedactionCodeSet,
    SecurityPolicy,
)
from ..pdfutil import file_out, require_pdf, with_suffix
from ..schemas import ToolResult
from ..storage import StoredFile, store
from .security import RedactOptions, _hex_color, find_matches

try:  # the certificate trust store is an optional sibling feature
    from ..models.certificates import TrustedCertificate
except Exception:  # noqa: BLE001
    TrustedCertificate = None  # type: ignore[assignment,misc]

router = APIRouter(prefix="/api/policies", tags=["policies"])

# ---- plan gating ------------------------------------------------------------------------------

TOOL_TIERS: dict[str, str] = {
    "security-policies": "plus",
    "apply-security-policy": "plus",
    "unlock-with-policy": "plus",
    "encryption-report": "plus",
    "encrypt-certificate": "pro",
    "decrypt-certificate": "pro",
    "redaction-codes": "pro",
    "mark-for-redaction": "pro",
    "apply-redaction-marks": "pro",
    "find-redaction-occurrences": "pro",
    "redaction-code-sets": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "security-policies": "Security policies",
    "apply-security-policy": "Applying security policies",
    "unlock-with-policy": "Removing policy security",
    "encryption-report": "Encryption report",
    "encrypt-certificate": "Certificate encryption",
    "decrypt-certificate": "Opening certificate-encrypted PDFs",
    "redaction-codes": "Redaction with codes",
    "mark-for-redaction": "Marking for redaction",
    "apply-redaction-marks": "Applying redaction marks",
    "find-redaction-occurrences": "Finding text to redact",
    "redaction-code-sets": "Custom redaction code sets",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/policies"): "security-policies",
    ("PUT", "/api/policies/{policy_id}"): "security-policies",
    ("DELETE", "/api/policies/{policy_id}"): "security-policies",
    ("POST", "/api/policies/export"): "security-policies",
    ("POST", "/api/policies/import"): "security-policies",
    ("POST", "/api/policies/apply"): "apply-security-policy",
    ("POST", "/api/policies/unlock"): "unlock-with-policy",
    ("POST", "/api/policies/encryption-report"): "encryption-report",
    ("POST", "/api/policies/encrypt-cert"): "encrypt-certificate",
    ("POST", "/api/policies/decrypt-cert"): "decrypt-certificate",
    ("POST", "/api/policies/redact-coded"): "redaction-codes",
    ("POST", "/api/policies/redact-marks"): "mark-for-redaction",
    ("POST", "/api/policies/redact-apply"): "apply-redaction-marks",
    ("POST", "/api/policies/redact-search"): "find-redaction-occurrences",
    ("POST", "/api/policies/redaction-codes"): "redaction-code-sets",
    ("PUT", "/api/policies/redaction-codes/{set_id}"): "redaction-code-sets",
    ("DELETE", "/api/policies/redaction-codes/{set_id}"): "redaction-code-sets",
    ("POST", "/api/policies/redaction-codes/export"): "redaction-code-sets",
    ("POST", "/api/policies/redaction-codes/import"): "redaction-code-sets",
    ("POST", "/api/policies/redaction-codes/{set_id}/duplicate"): "redaction-code-sets",
    ("POST", "/api/policies/{policy_id}/duplicate"): "security-policies",
    ("PATCH", "/api/policies/{policy_id}/access"): "security-policies",
    ("POST", "/api/policies/documents/{doc_id}/revoke"): "security-policies",
    ("POST", "/api/policies/documents/{doc_id}/unrevoke"): "security-policies",
}
MULTI_INPUT_TOOLS: set[str] = {"apply-security-policy"}
NON_TASK_TOOLS: set[str] = {
    "security-policies",
    "redaction-code-sets",
    "find-redaction-occurrences",
    "encryption-report",
}
FEATURES: dict[str, list[str]] = {
    "plus": [
        "Reusable security policies: save passwords and permissions once, apply them to many PDFs",
        "AM PDF Editor-managed policies: expiry, allowed readers and revocation checked when AM PDF Editor "
        "opens the file",
    ],
    "pro": [
        "Certificate encryption: lock PDFs to specific recipients' Digital IDs, no password to share",
        "Redaction codes (US FOIA, Privacy Act, UK FOIA, GDPR) with mark-then-apply review and a redaction log",
    ],
}

MAX_RECIPIENTS = 50
CERT_ACCEPT = (".pem", ".crt", ".cer", ".der", ".p7b", ".p7c")

# ---- shared request bits ------------------------------------------------------------------------


class _Files(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = None
    password: str | None = None

    def ids(self) -> list[str]:
        ids = list(self.file_ids or [])
        if self.file_id and self.file_id not in ids:
            ids.insert(0, self.file_id)
        if not ids:
            raise HTTPException(status_code=400, detail="Provide file_id or file_ids")
        return ids


def _split_list(value: str | list[str] | None) -> list[str]:
    """``"a, b\\nc"`` or ``["a", "b"]`` -> ``["a", "b", "c"]`` (order kept, duplicates dropped)."""
    if value is None:
        return []
    items = value if isinstance(value, list) else re.split(r"[,;\n\r]+", value)
    out: list[str] = []
    for item in items:
        s = str(item).strip()
        if s and s not in out:
            out.append(s)
    return out


def _pdf_bytes_for(file_id: str, password: str | None) -> tuple[bytes, int, StoredFile]:
    """Unencrypted bytes of a stored PDF plus its page count.

    Unencrypted inputs are returned byte for byte. Password-encrypted inputs are opened with the
    password and saved without encryption (all objects kept). Certificate-encrypted inputs are
    rejected with a hint, since MuPDF cannot read the ``Adobe.PubSec`` handler.
    """
    sf = require_pdf(file_id)
    raw = sf.fs_path.read_bytes()
    try:
        doc = pymupdf.open(stream=raw, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        if b"Adobe.PubSec" in raw or "PubSec" in str(e.__cause__ or e):
            raise HTTPException(
                status_code=400,
                detail=f"{sf.name} is encrypted with certificates; open it with Decrypt with certificate first",
            ) from e
        raise HTTPException(status_code=400, detail=f"{sf.name} could not be read as a PDF") from e
    try:
        if doc.needs_pass:
            if not password or not doc.authenticate(password):
                raise HTTPException(status_code=401, detail="PDF is password protected")
            return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE, garbage=1), doc.page_count, sf
        if (doc.metadata or {}).get("encryption"):
            # Owner-password-only file: anyone may open it, so strip the old handler before re-protecting.
            return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE, garbage=1), doc.page_count, sf
        return raw, doc.page_count, sf
    finally:
        doc.close()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---- permissions ---------------------------------------------------------------------------------

PrintLevel = Literal["none", "low", "high"]
ModifyLevel = Literal["none", "assembly", "forms", "annotations", "all"]
EncryptionAlg = Literal["aes-256", "aes-128", "rc4-128"]
PolicyKind = Literal["password", "certificate", "folio"]


class PolicyPermissions(BaseModel):
    """Acrobat's permission choices: printing, changes allowed, copying, screen readers."""

    model_config = ConfigDict(populate_by_name=True)

    print: PrintLevel = "high"
    modify: ModifyLevel = "none"
    allow_copy: bool = Field(default=True, alias="copy")
    accessibility: bool = True

    def dump(self) -> dict[str, Any]:
        return {
            "print": self.print,
            "modify": self.modify,
            "copy": self.allow_copy,
            "accessibility": self.accessibility,
        }


def _standard_bits(p: PolicyPermissions) -> int:
    """``/P`` bits for the Standard security handler (ISO 32000 table 22)."""
    bits = 0
    if p.print in ("low", "high"):
        bits |= pymupdf.PDF_PERM_PRINT
    if p.print == "high":
        bits |= pymupdf.PDF_PERM_PRINT_HQ
    if p.modify == "assembly":
        bits |= pymupdf.PDF_PERM_ASSEMBLE
    elif p.modify == "forms":
        bits |= pymupdf.PDF_PERM_FORM
    elif p.modify == "annotations":
        bits |= pymupdf.PDF_PERM_ANNOTATE | pymupdf.PDF_PERM_FORM
    elif p.modify == "all":
        bits |= pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ANNOTATE | pymupdf.PDF_PERM_FORM | pymupdf.PDF_PERM_ASSEMBLE
    if p.allow_copy:
        bits |= pymupdf.PDF_PERM_COPY
    if p.accessibility:
        bits |= pymupdf.PDF_PERM_ACCESSIBILITY
    return bits


def _pikepdf_permissions(p: PolicyPermissions) -> pikepdf.Permissions:
    bits = _standard_bits(p)
    return pikepdf.Permissions(
        accessibility=bool(bits & pymupdf.PDF_PERM_ACCESSIBILITY),
        extract=bool(bits & pymupdf.PDF_PERM_COPY),
        modify_annotation=bool(bits & pymupdf.PDF_PERM_ANNOTATE),
        modify_assembly=bool(bits & pymupdf.PDF_PERM_ASSEMBLE),
        modify_form=bool(bits & pymupdf.PDF_PERM_FORM),
        modify_other=bool(bits & pymupdf.PDF_PERM_MODIFY),
        print_lowres=bool(bits & pymupdf.PDF_PERM_PRINT),
        print_highres=bool(bits & pymupdf.PDF_PERM_PRINT_HQ),
    )


def _pubkey_permissions(p: PolicyPermissions):
    """Same choices as pyHanko ``PubKeyPermissions`` (carried inside each recipient envelope)."""
    from pyhanko.pdf_utils.crypt.permissions import PubKeyPermissions as K

    flags = K.TOLERATE_MISSING_PDF_MAC  # no ISO 32004 MAC is written
    if p.print in ("low", "high"):
        flags |= K.ALLOW_PRINTING
    if p.print == "high":
        flags |= K.ALLOW_HIGH_QUALITY_PRINTING
    if p.modify == "assembly":
        flags |= K.ALLOW_REASSEMBLY
    elif p.modify == "forms":
        flags |= K.ALLOW_FORM_FILLING
    elif p.modify == "annotations":
        flags |= K.ALLOW_ANNOTS_FORM_FILLING | K.ALLOW_FORM_FILLING
    elif p.modify == "all":
        flags |= (
            K.ALLOW_MODIFICATION_GENERIC
            | K.ALLOW_ANNOTS_FORM_FILLING
            | K.ALLOW_FORM_FILLING
            | K.ALLOW_REASSEMBLY
            | K.ALLOW_ENCRYPTION_CHANGE
        )
    if p.allow_copy:
        flags |= K.ALLOW_CONTENT_EXTRACTION
    if p.accessibility:
        flags |= K.ALLOW_ASSISTIVE_TECHNOLOGY
    return flags


def _decode_standard_p(p: int) -> dict[str, bool]:
    def has(bit: int) -> bool:
        return bool(p & bit)

    return {
        "print": has(pymupdf.PDF_PERM_PRINT),
        "print_high_quality": has(pymupdf.PDF_PERM_PRINT_HQ),
        "modify": has(pymupdf.PDF_PERM_MODIFY),
        "copy": has(pymupdf.PDF_PERM_COPY),
        "annotate": has(pymupdf.PDF_PERM_ANNOTATE),
        "fill_forms": has(pymupdf.PDF_PERM_FORM),
        "accessibility": has(pymupdf.PDF_PERM_ACCESSIBILITY),
        "assemble": has(pymupdf.PDF_PERM_ASSEMBLE),
    }


def _decode_pubkey_flags(flags) -> dict[str, bool]:
    from pyhanko.pdf_utils.crypt.permissions import PubKeyPermissions as K

    return {
        "print": K.ALLOW_PRINTING in flags,
        "print_high_quality": K.ALLOW_HIGH_QUALITY_PRINTING in flags,
        "modify": K.ALLOW_MODIFICATION_GENERIC in flags,
        "copy": K.ALLOW_CONTENT_EXTRACTION in flags,
        "annotate": K.ALLOW_ANNOTS_FORM_FILLING in flags,
        "fill_forms": K.ALLOW_FORM_FILLING in flags,
        "accessibility": K.ALLOW_ASSISTIVE_TECHNOLOGY in flags,
        "assemble": K.ALLOW_REASSEMBLY in flags,
        "change_security": K.ALLOW_ENCRYPTION_CHANGE in flags,
    }


# ---- certificates ----------------------------------------------------------------------------------


def _load_certs(data: bytes, source: str) -> list[x509.Certificate]:
    """Certificates from PEM (one or many), DER, or a PKCS#7 bundle (.p7b/.p7c, PEM or DER)."""
    certs: list[x509.Certificate] = []
    if b"-----BEGIN" in data:
        for m in re.finditer(rb"-----BEGIN ([A-Z0-9 ]+)-----.+?-----END \1-----", data, re.S):
            label, block = m.group(1), m.group(0)
            try:
                if label in (b"CERTIFICATE", b"X509 CERTIFICATE"):
                    certs.append(x509.load_pem_x509_certificate(block.replace(b"X509 CERTIFICATE", b"CERTIFICATE")))
                elif label in (b"PKCS7", b"CMS"):
                    certs += pkcs7.load_pem_pkcs7_certificates(block)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=f"{source}: unreadable certificate ({e})") from e
    else:
        try:
            certs.append(x509.load_der_x509_certificate(data))
        except ValueError:
            try:
                certs += pkcs7.load_der_pkcs7_certificates(data)
            except ValueError as e:
                raise HTTPException(
                    status_code=400,
                    detail=f"{source} is not a certificate (expected PEM, DER/.cer or a .p7b bundle)",
                ) from e
    if not certs:
        raise HTTPException(status_code=400, detail=f"{source} contains no certificate")
    # A bundle may carry the CA chain: recipients are the end-entity certificates.
    leaves = [c for c in certs if not _is_ca(c)]
    return leaves or certs


def _is_ca(cert: x509.Certificate) -> bool:
    try:
        return bool(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:
        return False


def _cert_entry(cert: x509.Certificate) -> dict[str, Any]:
    """Stored form of a recipient (kept in the policy so it outlives the uploaded file)."""
    der = cert.public_bytes(serialization.Encoding.DER)
    fp = cert.fingerprint(hashes.SHA256()).hex().upper()
    return {
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "serial": format(cert.serial_number, "x"),
        "fingerprint": ":".join(fp[i : i + 2] for i in range(0, len(fp), 2)),
        "not_after": cert.not_valid_after_utc.isoformat(timespec="seconds"),
        "der_b64": base64.b64encode(der).decode("ascii"),
    }


def _public_recipient(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if k != "der_b64"}


_HEX32 = re.compile(r"[0-9a-f]{32}")
_UUID = re.compile(r"[0-9a-fA-F-]{36}")


def _resolve_recipients(refs: list[Any], db: Session, owner: str) -> list[dict[str, Any]]:
    """Turn file ids, trust-store ids, PEM text or stored entries into recipient entries."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(cert: x509.Certificate) -> None:
        entry = _cert_entry(cert)
        if entry["fingerprint"] not in seen:
            seen.add(entry["fingerprint"])
            out.append(entry)

    for ref in refs:
        if isinstance(ref, dict):
            if ref.get("der_b64"):
                try:
                    add(x509.load_der_x509_certificate(base64.b64decode(ref["der_b64"])))
                except ValueError as e:
                    raise HTTPException(status_code=400, detail="A stored recipient certificate is corrupt") from e
                continue
            ref = ref.get("file_id") or ref.get("trusted_id") or ref.get("id") or ""
        ref = str(ref).strip()
        if not ref:
            continue
        if "-----BEGIN" in ref:
            for c in _load_certs(ref.encode(), "Recipient certificate"):
                add(c)
        elif _HEX32.fullmatch(ref):
            sf = store.get(ref)
            for c in _load_certs(sf.fs_path.read_bytes(), sf.name):
                add(c)
        elif _UUID.fullmatch(ref):
            if TrustedCertificate is None:
                raise HTTPException(
                    status_code=400, detail="The certificate trust store is not available; upload the certificate file"
                )
            row = db.get(TrustedCertificate, ref)
            if row is None or row.owner != owner:
                raise HTTPException(status_code=404, detail=f"Trusted certificate {ref} not found")
            add(x509.load_der_x509_certificate(bytes(row.cert_der)))
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Unrecognised recipient {ref[:40]!r} (use a certificate file id or trust-store id)",
            )
    if len(out) > MAX_RECIPIENTS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_RECIPIENTS} recipients are supported")
    _remember_recipients(owner, out)
    return out


def _remember_recipients(owner: str, entries: list[dict[str, Any]]) -> None:
    """Keep each recipient in the owner's directory so later encryption reports can name them.

    Written in a session of its own so it never commits or rolls back the caller's pending work;
    the directory is a convenience and a failure here never blocks encryption."""
    if not entries:
        return
    try:
        with session_scope() as db:
            known = set(
                db.scalars(
                    select(RecipientCertificate.fingerprint).where(
                        RecipientCertificate.owner == owner,
                        RecipientCertificate.fingerprint.in_([e["fingerprint"] for e in entries]),
                    )
                )
            )
            for e in entries:
                if e["fingerprint"] not in known:
                    db.add(
                        RecipientCertificate(
                            owner=owner,
                            fingerprint=e["fingerprint"],
                            serial=e["serial"][:80],
                            subject=e["subject"][:1000],
                            der_b64=e["der_b64"],
                        )
                    )
    except Exception:  # noqa: BLE001
        pass


def _encrypt_pubkey(
    data: bytes,
    recipients: list[dict[str, Any]],
    perms: PolicyPermissions,
    encryption: str,
    encrypt_metadata: bool,
    ignore_key_usage: bool = False,
) -> bytes:
    """Encrypt ``data`` for ``recipients`` with pyHanko's public-key security handler."""
    from pyhanko.pdf_utils.crypt import PubKeySecurityHandler, SecurityHandlerVersion
    from pyhanko.pdf_utils.crypt.pubkey import RecipientEncryptionPolicy
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.pdf_utils.writer import copy_into_new_writer

    if not recipients:
        raise HTTPException(status_code=400, detail="Add at least one recipient certificate")
    certs = [ax509.Certificate.load(base64.b64decode(r["der_b64"])) for r in recipients]
    if encryption == "aes-256":
        kwargs = {"version": SecurityHandlerVersion.AES256, "keylen_bytes": 32, "use_aes": True}
    elif encryption == "aes-128":
        kwargs = {"version": SecurityHandlerVersion.RC4_OR_AES128, "keylen_bytes": 16, "use_aes": True}
    else:
        kwargs = {"version": SecurityHandlerVersion.RC4_OR_AES128, "keylen_bytes": 16, "use_aes": False}
    try:
        sh = PubKeySecurityHandler.build_from_certs(
            certs,
            perms=_pubkey_permissions(perms),
            encrypt_metadata=encrypt_metadata,
            use_crypt_filters=True,
            policy=RecipientEncryptionPolicy(ignore_key_usage=ignore_key_usage),
            pdf_mac=False,
            **kwargs,
        )
    except Exception as e:  # noqa: BLE001 - pyHanko raises plain errors for unusable keys
        msg = str(e)
        if "usage" in msg.lower():
            msg += " (the certificate is not allowed for encryption; set ignore_key_usage to override)"
        raise HTTPException(status_code=400, detail=f"Cannot encrypt for these certificates: {msg}") from e
    try:
        writer = copy_into_new_writer(PdfFileReader(io.BytesIO(data), strict=False))
    except Exception:  # noqa: BLE001 - normalise odd files through MuPDF and retry
        doc = pymupdf.open(stream=data, filetype="pdf")
        data = doc.tobytes(garbage=1)
        doc.close()
        writer = copy_into_new_writer(PdfFileReader(io.BytesIO(data), strict=False))
    writer._assign_security_handler(sh)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _encrypt_password(
    data: bytes,
    perms: PolicyPermissions,
    encryption: str,
    encrypt_metadata: bool,
    owner_pw: str,
    user_pw: str,
) -> bytes:
    """Standard-handler encryption: PyMuPDF normally, pikepdf when metadata stays readable."""
    if encrypt_metadata:
        method = {
            "aes-256": pymupdf.PDF_ENCRYPT_AES_256,
            "aes-128": pymupdf.PDF_ENCRYPT_AES_128,
            "rc4-128": pymupdf.PDF_ENCRYPT_RC4_128,
        }[encryption]
        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            return doc.tobytes(
                garbage=1,
                deflate=True,
                encryption=method,
                owner_pw=owner_pw,
                user_pw=user_pw,
                permissions=_standard_bits(perms),
            )
        finally:
            doc.close()
    revision, aes = {"aes-256": (6, True), "aes-128": (4, True), "rc4-128": (4, False)}[encryption]
    with pikepdf.open(io.BytesIO(data)) as pdf:
        out = io.BytesIO()
        pdf.save(
            out,
            encryption=pikepdf.Encryption(
                owner=owner_pw, user=user_pw, R=revision, aes=aes, metadata=False, allow=_pikepdf_permissions(perms)
            ),
        )
        return out.getvalue()


# ---- policies: models ---------------------------------------------------------------------------

MAX_ALLOWED_USERS = 500
ExpiryAction = Literal["block", "read_only"]
_EMAIL = re.compile(r"^[^@\s<>]{1,64}@[^@\s<>]{1,190}\.[^@\s<>]{2,63}$")


def _clean_people(values: list[str] | None) -> list[str]:
    """Allowed readers: lower-case e-mails (or AM PDF Editor user ids), deduplicated; invalid entries refused."""
    out: list[str] = []
    for raw in values or []:
        v = str(raw).strip().lower()
        if not v:
            continue
        if not (_EMAIL.match(v) or _UUID.fullmatch(v)):
            raise ValueError(f"{raw!r} is not an e-mail address")
        if v not in out:
            out.append(v)
    return out


class PolicySettings(BaseModel):
    user_password: str | None = Field(default=None, max_length=128)
    owner_password: str | None = Field(default=None, max_length=128)
    permissions: PolicyPermissions = Field(default_factory=PolicyPermissions)
    encryption: EncryptionAlg = "aes-256"
    encrypt_metadata: bool = True
    recipients: list[Any] = Field(default_factory=list)
    # AM PDF Editor-managed policies only: checked by AM PDF Editor readers through the document registry.
    expires_at: datetime | None = None
    allowed_users: list[str] = Field(default_factory=list, max_length=MAX_ALLOWED_USERS)
    expiry_action: ExpiryAction = "block"

    @field_validator("allowed_users")
    @classmethod
    def _clean_users(cls, v: list[str]) -> list[str]:
        return _clean_people(v)

    @field_validator("expires_at")
    @classmethod
    def _naive_expiry(cls, v: datetime | None) -> datetime | None:
        return to_naive_utc(v)

    @field_validator("user_password", "owner_password")
    @classmethod
    def _empty_none(cls, v: str | None) -> str | None:
        return v or None


class PolicyIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    kind: PolicyKind = "password"
    settings: PolicySettings = Field(default_factory=PolicySettings)


@dataclass
class Policy:
    id: str
    name: str
    description: str
    kind: str
    settings: PolicySettings
    builtin: bool = False
    applied_count: int = 0
    last_applied_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    def public(self) -> dict[str, Any]:
        s = self.settings
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "kind": self.kind,
            "builtin": self.builtin,
            "settings": {
                "has_user_password": bool(s.user_password),
                "has_owner_password": bool(s.owner_password),
                "permissions": s.permissions.dump(),
                "encryption": s.encryption,
                "encrypt_metadata": s.encrypt_metadata,
                "recipients": [_public_recipient(r) for r in s.recipients if isinstance(r, dict)],
                "expires_at": iso(s.expires_at),
                "allowed_users": list(s.allowed_users),
                "expiry_action": s.expiry_action,
            },
            "applied_count": self.applied_count,
            "last_applied_at": self.last_applied_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


BUILTIN_POLICIES: dict[str, Policy] = {
    p.id: p
    for p in (
        Policy(
            id="builtin-restrict-editing-printing",
            name="Restrict editing and printing",
            description="Opens without a password; low-resolution printing only, form filling and signing allowed, "
            "no other changes and no copying. A permissions password is generated unless you give one.",
            kind="password",
            builtin=True,
            settings=PolicySettings(
                permissions=PolicyPermissions(print="low", modify="forms", copy=False, accessibility=True)
            ),
        ),
        Policy(
            id="builtin-encrypt-for-recipients",
            name="Encrypt for recipients",
            description="AES-256 certificate encryption: only the recipients whose certificates you add can open it.",
            kind="certificate",
            builtin=True,
            settings=PolicySettings(
                permissions=PolicyPermissions(print="high", modify="all", copy=True, accessibility=True)
            ),
        ),
        Policy(
            id="builtin-view-only",
            name="View only",
            description="Opens without a password but cannot be printed, changed or copied "
            "(screen readers still work).",
            kind="password",
            builtin=True,
            settings=PolicySettings(
                permissions=PolicyPermissions(print="none", modify="none", copy=False, accessibility=True)
            ),
        ),
    )
}


def _row_policy(row: SecurityPolicy) -> Policy:
    return Policy(
        id=row.id,
        name=row.name,
        description=row.description or "",
        kind=row.kind,
        settings=PolicySettings.model_validate(json.loads(row.settings_json or "{}")),
        applied_count=row.applied_count or 0,
        last_applied_at=iso(row.last_applied_at),
        created_at=iso(row.created_at),
        updated_at=iso(row.updated_at),
    )


def _get_row(db: Session, owner: str, policy_id: str) -> SecurityPolicy:
    row = db.get(SecurityPolicy, policy_id) if _UUID.fullmatch(policy_id or "") else None
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail=f"Security policy {policy_id} not found")
    return row


def _get_policy(db: Session, owner: str, policy_id: str, user: User | None = None) -> Policy:
    """A built-in policy, one of ``owner``'s, or (with ``user``) one shared with their organization."""
    if policy_id in BUILTIN_POLICIES:
        return BUILTIN_POLICIES[policy_id]
    if user is not None and _UUID.fullmatch(policy_id or ""):
        row = db.get(SecurityPolicy, policy_id)
        if row is not None and row.owner != owner and _shared_ok(db, user, "policy", policy_id):
            return _row_policy(row)
    return _row_policy(_get_row(db, owner, policy_id))


def _shared_ok(db: Session, user: User | None, kind: str, ref_id: str) -> bool:
    try:
        from .teams import can_use_shared
    except Exception:  # noqa: BLE001 - the teams module is optional
        return False
    return can_use_shared(db, user, kind, ref_id) is not None


def _shared_rows(db: Session, user: User | None, kind: str, model) -> list[tuple[Any, dict[str, Any]]]:
    """Rows of ``model`` shared with ``user``'s organizations (not their own), with share info."""
    if user is None:
        return []
    try:
        from .teams import can_use_shared, shared_refs
    except Exception:  # noqa: BLE001
        return []
    out: list[tuple[Any, dict[str, Any]]] = []
    seen: set[str] = set()
    for ref in shared_refs(db, user, kind):
        rid = str(ref.get("ref_id") or "")
        if rid in seen or not _UUID.fullmatch(rid):
            continue
        row = db.get(model, rid)
        if row is None or row.owner == user.id or can_use_shared(db, user, kind, rid) is None:
            continue
        seen.add(rid)
        out.append((row, {"org_id": ref["org_id"], "org_name": ref["org_name"], "shared_by": ref["shared_by"]}))
    return out


def _normalise(body: PolicyIn, db: Session, owner: str) -> tuple[PolicySettings, list[str]]:
    """Validate a policy for its kind and resolve its recipients into stored certificates."""
    s = body.settings.model_copy(deep=True)
    warnings: list[str] = []
    if s.user_password and s.owner_password and s.user_password == s.owner_password:
        raise HTTPException(status_code=400, detail="The open password and the permissions password must differ")
    if body.kind == "certificate":
        if s.user_password or s.owner_password:
            raise HTTPException(
                status_code=400, detail="Certificate policies use recipients' certificates, not passwords"
            )
        s.recipients = _resolve_recipients(s.recipients, db, owner)
        if not s.recipients:
            warnings.append("No recipients yet: certificates must be supplied each time the policy is applied.")
    else:
        if s.recipients:
            raise HTTPException(status_code=400, detail="Only certificate policies take recipients")
        if body.kind == "folio" and not s.owner_password:
            s.owner_password = secrets.token_urlsafe(24)  # managed by AM PDF Editor, never shown
    if body.kind != "folio" and (s.expires_at or s.allowed_users):
        raise HTTPException(
            status_code=400, detail="Expiry and allowed readers are only available on AM PDF Editor-managed policies"
        )
    return s, warnings


# ---- policies: CRUD -----------------------------------------------------------------------------


@router.get("")
def list_policies(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(SecurityPolicy).where(SecurityPolicy.owner == principal.subject).order_by(SecurityPolicy.name)
    )
    policies = [p.public() for p in BUILTIN_POLICIES.values()] + [_row_policy(r).public() for r in rows]
    for row, share in _shared_rows(db, principal.user, "policy", SecurityPolicy):
        policies.append({**_row_policy(row).public(), "readonly": True, "shared": share})
    return {"policies": policies}


def _insert_policy(db: Session, owner: str, body: PolicyIn) -> tuple[SecurityPolicy, list[str]]:
    settings_, warnings = _normalise(body, db, owner)
    row = SecurityPolicy(
        id=str(uuid.uuid4()),
        owner=owner,
        name=body.name.strip(),
        description=body.description.strip(),
        kind=body.kind,
        settings_json=settings_.model_dump_json(by_alias=True),
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A policy named {body.name.strip()!r} already exists") from e
    return row, warnings


@router.post("")
def create_policy(body: PolicyIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row, warnings = _insert_policy(db, principal.subject, body)
    return {"policy": _row_policy(row).public(), "warnings": warnings}


# ---- policies: apply / unlock / export / import ---------------------------------------------------


class ApplyRequest(_Files):
    policy_id: str = "builtin-restrict-editing-printing"
    custom_policy_id: str | None = None
    owner_password: str | None = Field(default=None, max_length=128)
    user_password: str | None = Field(default=None, max_length=128)
    recipient_cert_file_ids: list[str] | None = None
    recipient_cert_file_id: str | None = None
    recipient_ids: list[str] | str | None = None
    ignore_key_usage: bool = False
    # AM PDF Editor-managed policies: who this copy is for and an optional earlier expiry for it alone.
    document_recipients: list[str] | str | None = None
    document_expires_at: datetime | None = None


def _record(db: Session, owner: str, policy: Policy, name: str, data: bytes) -> None:
    db.add(
        PolicyApplication(
            id=str(uuid.uuid4()),
            owner=owner,
            policy_id=policy.id,
            policy_name=policy.name,
            document_name=name,
            output_sha256=_sha256(data),
        )
    )


@router.post("/apply", response_model=ToolResult)
def apply_policy(req: ApplyRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    owner = principal.subject
    pid = (req.custom_policy_id or "").strip() or req.policy_id.strip()
    policy = _get_policy(db, owner, pid, principal.user)
    s = policy.settings
    warnings: list[str] = []
    data: dict[str, Any] = {
        "policy": policy.name,
        "policy_id": policy.id,
        "kind": policy.kind,
        "encryption": s.encryption.upper(),
    }

    recipients: list[dict[str, Any]] = []
    owner_pw = user_pw = ""
    if policy.kind == "certificate":
        extra = list(req.recipient_cert_file_ids or [])
        if req.recipient_cert_file_id:
            extra.append(req.recipient_cert_file_id)
        extra += _split_list(req.recipient_ids)
        recipients = _resolve_recipients(list(s.recipients) + extra, db, owner)
        if not recipients:
            raise HTTPException(status_code=400, detail="This policy needs recipient certificates: add at least one")
        data["recipients"] = [r["subject"] for r in recipients]
    else:
        user_pw = req.user_password or s.user_password or ""
        owner_pw = req.owner_password or s.owner_password or ""
        if user_pw and owner_pw == user_pw:
            raise HTTPException(status_code=400, detail="The open password and the permissions password must differ")
        if not owner_pw:
            owner_pw = secrets.token_urlsafe(18)
            data["generated_owner_password"] = owner_pw
            warnings.append("A permissions password was generated for this run; save it now, it is not stored.")
        data["needs_password"] = bool(user_pw)

    doc_recipients: list[str] = []
    registry_owner = policy_owner_for(db, policy, owner)
    if policy.kind == "folio":
        try:
            doc_recipients = _clean_people(_split_list(req.document_recipients))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        data["documents"] = []
    outputs = []
    for fid in req.ids():
        src, pages, sf = _pdf_bytes_for(fid, req.password)
        doc_id = None
        if policy.kind == "folio":
            doc_id = secrets.token_hex(16)
            src = embed_policy_marker(src, policy.id, doc_id)
        if policy.kind == "certificate":
            out = _encrypt_pubkey(
                src, recipients, s.permissions, s.encryption, s.encrypt_metadata, req.ignore_key_usage
            )
        else:
            out = _encrypt_password(src, s.permissions, s.encryption, s.encrypt_metadata, owner_pw, user_pw)
        saved = store.save_bytes(out, with_suffix(sf.name, "-protected"), "application/pdf")
        outputs.append(file_out(saved, pages))
        _record(db, owner, policy, sf.name, out)
        if doc_id:
            db.add(
                PolicyDocument(
                    doc_id=doc_id,
                    policy_id=policy.id,
                    owner=registry_owner,
                    document_name=sf.name[:255],
                    output_sha256=_sha256(out),
                    recipients=doc_recipients,
                    expires_at=to_naive_utc(req.document_expires_at),
                )
            )
            _doc_event(db, doc_id, policy.id, registry_owner, "issued", principal, sf.name)
            data["documents"].append({"doc_id": doc_id, "document": sf.name, "file_id": saved.file_id})
    if not policy.builtin:
        row = db.get(SecurityPolicy, policy.id)
        row.applied_count = (row.applied_count or 0) + len(outputs)
        row.last_applied_at = utcnow()
    data["files"] = len(outputs)
    data["permissions"] = s.permissions.dump()
    data["encrypt_metadata"] = s.encrypt_metadata
    return ToolResult(outputs=outputs, data=data, warnings=warnings)


class UnlockRequest(_Files):
    policy_id: str


@router.post("/unlock", response_model=ToolResult)
def unlock_with_policy(
    req: UnlockRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Remove the security of documents protected with one of your own stored-password policies."""
    policy = _get_policy(db, principal.subject, req.policy_id, principal.user)
    if policy.kind == "certificate":
        raise HTTPException(
            status_code=400, detail="Certificate-encrypted files are opened with Decrypt with certificate"
        )
    pw = policy.settings.owner_password or policy.settings.user_password
    if not pw:
        raise HTTPException(status_code=400, detail="This policy does not store a password, so it cannot unlock files")
    outputs = []
    for fid in req.ids():
        sf = require_pdf(fid)
        doc = pymupdf.open(sf.fs_path)
        try:
            # needs_pass is read before authenticate(): reading it afterwards breaks the decrypted save.
            if not (doc.needs_pass or (doc.metadata or {}).get("encryption")):
                raise HTTPException(status_code=400, detail=f"{sf.name} is not encrypted")
            if not doc.authenticate(pw) and not (
                policy.settings.user_password and doc.authenticate(policy.settings.user_password)
            ):
                raise HTTPException(status_code=403, detail=f"{sf.name} was not protected with this policy")
            out = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE, garbage=1)
            saved = store.save_bytes(out, with_suffix(sf.name, "-unlocked"), "application/pdf")
            outputs.append(file_out(saved, doc.page_count))
        finally:
            doc.close()
    return ToolResult(outputs=outputs, data={"policy": policy.name, "files": len(outputs)})


class ExportRequest(BaseModel):
    policy_id: str
    include_passwords: bool = False


@router.post("/export", response_model=ToolResult)
def export_policy(req: ExportRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    policy = _get_policy(db, principal.subject, req.policy_id)
    s = policy.settings.model_dump(by_alias=True, mode="json")
    if not req.include_passwords:
        s["user_password"] = s["owner_password"] = None
    payload = {
        "folio_security_policy": 1,
        "name": policy.name,
        "description": policy.description,
        "kind": policy.kind,
        "settings": s,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    slug = re.sub(r"[^A-Za-z0-9]+", "-", policy.name).strip("-").lower() or "policy"
    sf = store.save_bytes(json.dumps(payload, indent=2).encode(), f"{slug}.folio-policy.json", "application/json")
    warnings = (
        []
        if req.include_passwords
        else ["Passwords were left out; they are asked for (or generated) on import or apply."]
    )
    if req.include_passwords and (policy.settings.owner_password or policy.settings.user_password):
        warnings.append("This file contains the policy's passwords in clear text. Keep it safe.")
    return ToolResult(outputs=[file_out(sf)], data={"policy": policy.name, "kind": policy.kind}, warnings=warnings)


class ImportRequest(BaseModel):
    file_id: str | None = None
    policy: dict[str, Any] | None = None
    name: str | None = Field(default=None, max_length=120)
    owner_password: str | None = Field(default=None, max_length=128)
    user_password: str | None = Field(default=None, max_length=128)


@router.post("/import")
def import_policy(req: ImportRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if req.policy is not None:
        payload = req.policy
    elif req.file_id:
        sf = store.get(req.file_id)
        try:
            payload = json.loads(sf.fs_path.read_bytes().decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            detail = f"{sf.name} is not an AM PDF Editor policy file (invalid JSON)"
            raise HTTPException(status_code=400, detail=detail) from e
    else:
        raise HTTPException(status_code=400, detail="Provide file_id (an exported policy) or policy")
    if not isinstance(payload, dict) or "settings" not in payload or "kind" not in payload:
        raise HTTPException(status_code=400, detail="Not an AM PDF Editor security policy file")
    try:
        body = PolicyIn.model_validate(
            {
                "name": (req.name or payload.get("name") or "Imported policy").strip(),
                "description": payload.get("description") or "",
                "kind": payload.get("kind"),
                "settings": payload.get("settings") or {},
            }
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"Invalid policy: {e}") from e
    if req.owner_password:
        body.settings.owner_password = req.owner_password
    if req.user_password:
        body.settings.user_password = req.user_password
    row, warnings = _insert_policy(db, principal.subject, body)
    return {"policy": _row_policy(row).public(), "warnings": warnings}


# ---- certificate encryption ---------------------------------------------------------------------


class EncryptCertRequest(_Files):
    recipient_cert_file_ids: list[str] | None = None
    recipient_cert_file_id: str | None = None
    recipient_ids: list[str] | str | None = None
    permissions: PolicyPermissions | None = None
    # Flat permission fields (generic tool form); ``permissions`` wins when both are sent.
    print: PrintLevel = "high"
    modify: ModifyLevel = "all"
    allow_copy: bool = Field(default=True, alias="copy")
    accessibility: bool = True
    encryption: EncryptionAlg = "aes-256"
    encrypt_metadata: bool = True
    ignore_key_usage: bool = False

    model_config = ConfigDict(populate_by_name=True)

    def perms(self) -> PolicyPermissions:
        return self.permissions or PolicyPermissions(
            print=self.print, modify=self.modify, copy=self.allow_copy, accessibility=self.accessibility
        )


@router.post("/encrypt-cert", response_model=ToolResult)
def encrypt_cert(req: EncryptCertRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    refs: list[Any] = list(req.recipient_cert_file_ids or [])
    if req.recipient_cert_file_id:
        refs.append(req.recipient_cert_file_id)
    refs += _split_list(req.recipient_ids)
    if not refs:
        raise HTTPException(status_code=400, detail="Add at least one recipient certificate (.cer, .pem, .der or .p7b)")
    recipients = _resolve_recipients(refs, db, principal.subject)
    perms = req.perms()
    outputs = []
    for fid in req.ids():
        src, pages, sf = _pdf_bytes_for(fid, req.password)
        out = _encrypt_pubkey(src, recipients, perms, req.encryption, req.encrypt_metadata, req.ignore_key_usage)
        saved = store.save_bytes(out, with_suffix(sf.name, "-encrypted"), "application/pdf")
        outputs.append(file_out(saved, pages))
    return ToolResult(
        outputs=outputs,
        data={
            "encryption": f"Certificate ({req.encryption.upper()})",
            "recipients": [_public_recipient(r) for r in recipients],
            "permissions": perms.dump(),
            "encrypt_metadata": req.encrypt_metadata,
        },
    )


class DecryptCertRequest(BaseModel):
    file_id: str
    p12_file_id: str
    password: str | None = None  # the Digital ID (PKCS#12) password
    p12_password: str | None = None


def _load_decrypter(p12: StoredFile, passphrase: str | None):
    from pyhanko.keys.internal import translate_pyca_cryptography_cert_to_asn1, translate_pyca_cryptography_key_to_asn1
    from pyhanko.pdf_utils.crypt import SimpleEnvelopeKeyDecrypter

    try:
        key, cert, _extra = pkcs12.load_key_and_certificates(
            p12.fs_path.read_bytes(), passphrase.encode() if passphrase else None
        )
    except ValueError as e:
        raise HTTPException(
            status_code=400, detail="Could not open the Digital ID: wrong password or not a .p12/.pfx file"
        ) from e
    if key is None or cert is None:
        raise HTTPException(status_code=400, detail="The Digital ID has no private key and certificate")
    return SimpleEnvelopeKeyDecrypter(
        cert=translate_pyca_cryptography_cert_to_asn1(cert), private_key=translate_pyca_cryptography_key_to_asn1(key)
    ), cert


def _page_count_hanko(reader) -> int | None:
    try:
        return int(reader.root["/Pages"]["/Count"])
    except Exception:  # noqa: BLE001
        return None


@router.post("/decrypt-cert", response_model=ToolResult)
def decrypt_cert(req: DecryptCertRequest):
    from pyhanko.pdf_utils.crypt import AuthStatus
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.pdf_utils.writer import copy_into_new_writer

    sf = require_pdf(req.file_id)
    reader = PdfFileReader(io.BytesIO(sf.fs_path.read_bytes()), strict=False)
    if not reader.encrypted:
        raise HTTPException(status_code=400, detail=f"{sf.name} is not encrypted")
    if str(reader.encrypt_dict.get("/Filter")) != "/Adobe.PubSec":
        raise HTTPException(
            status_code=400, detail=f"{sf.name} is password-protected, not certificate-encrypted; use Unlock"
        )
    decrypter, cert = _load_decrypter(store.get(req.p12_file_id), req.p12_password or req.password)
    try:
        result = reader.decrypt_pubkey(decrypter)
    except Exception as e:  # noqa: BLE001 - pyHanko raises various errors for a non-matching key
        raise HTTPException(status_code=403, detail="This Digital ID is not one of the document's recipients") from e
    if result.status == AuthStatus.FAILED:
        raise HTTPException(status_code=403, detail="This Digital ID is not one of the document's recipients")
    writer = copy_into_new_writer(reader)
    out = io.BytesIO()
    writer.write(out)
    saved = store.save_bytes(out.getvalue(), with_suffix(sf.name, "-decrypted"), "application/pdf")
    data = {
        "decrypted_for": cert.subject.rfc4514_string(),
        "permissions": _decode_pubkey_flags(result.permission_flags) if result.permission_flags is not None else {},
    }
    return ToolResult(outputs=[file_out(saved, _page_count_hanko(reader))], data=data)


# ---- encryption report --------------------------------------------------------------------------


def _envelope_recipients(blob: bytes) -> list[dict[str, Any]]:
    """Recipient identifiers from one CMS EnvelopedData in ``/Recipients``."""
    out: list[dict[str, Any]] = []
    try:
        env = acms.ContentInfo.load(bytes(blob))["content"]
        algo = env["encrypted_content_info"]["content_encryption_algorithm"]["algorithm"].native
        for ri in env["recipient_infos"]:
            ids = []
            if ri.name == "ktri":
                ids.append((ri.chosen["rid"], ri.chosen["key_encryption_algorithm"]["algorithm"].native))
            elif ri.name == "kari":
                kea = ri.chosen["key_encryption_algorithm"]["algorithm"].native
                ids += [(rek["rid"], kea) for rek in ri.chosen["recipient_encrypted_keys"]]
            for rid, kalg in ids:
                entry: dict[str, Any] = {"key_algorithm": kalg, "envelope_algorithm": algo}
                if rid.name == "issuer_and_serial_number":
                    entry["issuer"] = rid.chosen["issuer"].human_friendly
                    entry["serial"] = format(rid.chosen["serial_number"].native, "x")
                else:
                    entry["key_id"] = bytes(rid.chosen.native if hasattr(rid.chosen, "native") else b"").hex()
                out.append(entry)
    except Exception:  # noqa: BLE001
        out.append({"error": "unreadable recipient envelope"})
    return out


def _method(v: int, cfm: str | None, length: int | None) -> tuple[str, int]:
    if v >= 5 or cfm == "/AESV3":
        return "AES-256", 256
    if cfm == "/AESV2":
        return "AES-128", 128
    bits = length or (40 if v == 1 else 128)
    return f"RC4-{bits}", bits


def _known_subjects(db: Session, owner: str) -> dict[tuple[str, str], str]:
    """(serial hex, issuer human-friendly) -> subject, from the owner's recipient directory, saved
    policies and the trust store."""
    known: dict[tuple[str, str], str] = {}
    try:
        for der_b64 in db.scalars(select(RecipientCertificate.der_b64).where(RecipientCertificate.owner == owner)):
            try:
                c = ax509.Certificate.load(base64.b64decode(der_b64))
                known[(format(c.serial_number, "x"), c.issuer.human_friendly)] = c.subject.human_friendly
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        db.rollback()
    for row in db.scalars(
        select(SecurityPolicy).where(SecurityPolicy.owner == owner, SecurityPolicy.kind == "certificate")
    ):
        for r in json.loads(row.settings_json or "{}").get("recipients", []):
            try:
                c = ax509.Certificate.load(base64.b64decode(r["der_b64"]))
                known[(format(c.serial_number, "x"), c.issuer.human_friendly)] = c.subject.human_friendly
            except Exception:  # noqa: BLE001
                continue
    if TrustedCertificate is not None:
        try:
            for t in db.scalars(select(TrustedCertificate).where(TrustedCertificate.owner == owner)):
                c = ax509.Certificate.load(bytes(t.cert_der))
                known[(format(c.serial_number, "x"), c.issuer.human_friendly)] = c.subject.human_friendly
        except Exception:  # noqa: BLE001 - the trust store table may not exist yet
            pass
    return known


def encryption_report(sf: StoredFile, db: Session, owner: str) -> dict[str, Any]:
    from pyhanko.pdf_utils.reader import PdfFileReader

    raw = sf.fs_path.read_bytes()
    try:
        reader = PdfFileReader(io.BytesIO(raw), strict=False)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"{sf.name} could not be read as a PDF") from e
    if not reader.encrypted:
        return {
            "file": sf.name,
            "encrypted": False,
            "method": None,
            "handler": None,
            "page_count": _page_count_hanko(reader),
        }
    ed = reader.encrypt_dict
    filter_ = str(ed.get("/Filter"))
    v = int(ed.get("/V", 0))
    cf = ed.get("/CF") or {}
    stmf = str(ed.get("/StmF", "/Identity"))
    cf_entry = cf.get(stmf) if stmf in cf else (next(iter(cf.values())) if cf else None)
    cfm = str(cf_entry.get("/CFM")) if cf_entry is not None and cf_entry.get("/CFM") is not None else None
    length = ed.get("/Length") or (cf_entry.get("/Length") if cf_entry is not None else None)
    length_bits = int(length) if length is not None else None
    if length_bits is not None and length_bits <= 32:  # crypt filter lengths may be given in bytes
        length_bits *= 8
    method, key_bits = _method(v, cfm, length_bits)
    encrypt_metadata = bool(ed.get("/EncryptMetadata", True))
    if cf_entry is not None and cf_entry.get("/EncryptMetadata") is not None:
        encrypt_metadata = encrypt_metadata and bool(cf_entry.get("/EncryptMetadata"))
    report: dict[str, Any] = {
        "file": sf.name,
        "encrypted": True,
        "handler": "certificate"
        if filter_ == "/Adobe.PubSec"
        else ("password" if filter_ == "/Standard" else filter_.lstrip("/")),
        "filter": filter_.lstrip("/"),
        "method": method,
        "key_length": key_bits,
        "version": v,
        "encrypt_metadata": encrypt_metadata,
    }
    if filter_ == "/Standard":
        report["revision"] = int(ed.get("/R", 0))
        report["permissions"] = _decode_standard_p(int(ed.get("/P", 0)))
        try:
            doc = pymupdf.open(stream=raw, filetype="pdf")
            report["needs_password"] = bool(doc.needs_pass)
            report["page_count"] = doc.page_count if not doc.needs_pass else None
            doc.close()
        except Exception:  # noqa: BLE001
            report["needs_password"] = None
    else:
        report["sub_filter"] = str(ed.get("/SubFilter", "")).lstrip("/")
        blobs = list(ed.get("/Recipients") or [])
        for entry in cf.values():
            blobs += list(entry.get("/Recipients") or [])
        known = _known_subjects(db, owner)
        recipients = []
        for blob in blobs:
            for r in _envelope_recipients(bytes(blob)):
                subject = known.get((r.get("serial", ""), r.get("issuer", "")))
                recipients.append({"subject": subject, **r})
        report["recipients"] = recipients
        report["needs_password"] = False
        report["needs_certificate"] = True
        report["permissions"] = None
        report["note"] = "Permissions are sealed inside each recipient's envelope and shown after decryption."
        report["page_count"] = _page_count_hanko(reader)
    return report


@router.get("/encryption/{file_id}")
def get_encryption_report(file_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return encryption_report(require_pdf(file_id), db, principal.subject)


class ReportRequest(BaseModel):
    file_id: str


@router.post("/encryption-report", response_model=ToolResult)
def post_encryption_report(
    req: ReportRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    report = encryption_report(require_pdf(req.file_id), db, principal.subject)
    return ToolResult(data=report)


# ---- redaction codes ----------------------------------------------------------------------------


def _codes(pairs: list[tuple[str, str]]) -> list[dict[str, str]]:
    return [{"code": c, "description": d} for c, d in pairs]


BUILTIN_CODE_SETS: dict[str, dict[str, Any]] = {
    "us-foia": {
        "id": "us-foia",
        "name": "U.S. FOIA",
        "description": "Freedom of Information Act exemptions, 5 U.S.C. 552(b).",
        "codes": _codes(
            [
                ("(b)(1)", "Classified national defense or foreign policy information"),
                ("(b)(2)", "Internal personnel rules and practices of an agency"),
                ("(b)(3)", "Information specifically exempted from disclosure by another statute"),
                ("(b)(4)", "Trade secrets and privileged or confidential commercial or financial information"),
                ("(b)(5)", "Privileged inter-agency or intra-agency memoranda or letters"),
                ("(b)(6)", "Personnel, medical and similar files: clearly unwarranted invasion of personal privacy"),
                ("(b)(7)(A)", "Law enforcement records: could interfere with enforcement proceedings"),
                ("(b)(7)(B)", "Law enforcement records: would deprive a person of a fair trial"),
                ("(b)(7)(C)", "Law enforcement records: unwarranted invasion of personal privacy"),
                ("(b)(7)(D)", "Law enforcement records: could disclose a confidential source"),
                ("(b)(7)(E)", "Law enforcement records: techniques, procedures or guidelines"),
                ("(b)(7)(F)", "Law enforcement records: could endanger the life or physical safety of any individual"),
                ("(b)(8)", "Examination, operating or condition reports of financial institutions"),
                ("(b)(9)", "Geological and geophysical information and data concerning wells"),
            ]
        ),
    },
    "us-privacy-act": {
        "id": "us-privacy-act",
        "name": "U.S. Privacy Act",
        "description": "Privacy Act of 1974 exemptions, 5 U.S.C. 552a.",
        "codes": _codes(
            [
                ("(d)(5)", "Information compiled in reasonable anticipation of a civil action or proceeding"),
                ("(j)(1)", "Records maintained by the Central Intelligence Agency"),
                ("(j)(2)", "Records of agencies whose principal function is criminal law enforcement"),
                ("(k)(1)", "Classified information (FOIA exemption (b)(1))"),
                ("(k)(2)", "Investigatory material compiled for law enforcement purposes"),
                ("(k)(3)", "Records maintained in connection with protective services for the President"),
                ("(k)(4)", "Records required by statute to be maintained and used solely as statistical records"),
                (
                    "(k)(5)",
                    "Investigatory material for suitability for federal employment or contracts (confidential source)",
                ),
                ("(k)(6)", "Testing or examination material for appointment or promotion in federal service"),
                ("(k)(7)", "Evaluation material for promotion in the armed services (confidential source)"),
            ]
        ),
    },
    "uk-foia": {
        "id": "uk-foia",
        "name": "UK FOIA 2000",
        "description": "Freedom of Information Act 2000, Part II exemptions.",
        "codes": _codes(
            [
                ("s.21", "Information accessible to the applicant by other means"),
                ("s.22", "Information intended for future publication"),
                ("s.22A", "Research information"),
                ("s.23", "Information supplied by, or relating to, bodies dealing with security matters"),
                ("s.24", "National security"),
                ("s.26", "Defence"),
                ("s.27", "International relations"),
                ("s.28", "Relations within the United Kingdom"),
                ("s.29", "The economy"),
                ("s.30", "Investigations and proceedings conducted by public authorities"),
                ("s.31", "Law enforcement"),
                ("s.32", "Court records"),
                ("s.33", "Audit functions"),
                ("s.34", "Parliamentary privilege"),
                ("s.35", "Formulation of government policy"),
                ("s.36", "Prejudice to effective conduct of public affairs"),
                ("s.37", "Communications with the Royal Family and the award of honours"),
                ("s.38", "Health and safety"),
                ("s.39", "Environmental information"),
                ("s.40", "Personal information"),
                ("s.41", "Information provided in confidence"),
                ("s.42", "Legal professional privilege"),
                ("s.43", "Commercial interests"),
                ("s.44", "Prohibitions on disclosure"),
            ]
        ),
    },
    "gdpr-art9": {
        "id": "gdpr-art9",
        "name": "GDPR special categories",
        "description": "Special categories of personal data, GDPR Article 9(1), plus criminal data under Article 10.",
        "codes": _codes(
            [
                ("Art.9 Racial/ethnic origin", "Personal data revealing racial or ethnic origin"),
                ("Art.9 Political opinions", "Personal data revealing political opinions"),
                ("Art.9 Religious beliefs", "Personal data revealing religious or philosophical beliefs"),
                ("Art.9 Trade union", "Personal data revealing trade union membership"),
                ("Art.9 Genetic data", "Genetic data"),
                ("Art.9 Biometric data", "Biometric data processed to uniquely identify a natural person"),
                ("Art.9 Health", "Data concerning health"),
                ("Art.9 Sex life/orientation", "Data concerning a natural person's sex life or sexual orientation"),
                ("Art.10 Criminal convictions", "Personal data relating to criminal convictions and offences"),
            ]
        ),
    },
}


class CodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)

    @field_validator("code")
    @classmethod
    def _clean(cls, v: str) -> str:
        v = v.strip()
        if not v or any(ord(c) < 32 for c in v):
            raise ValueError("codes must be non-empty single-line labels")
        return v


def _parse_codes(value: str | list[Any] | None) -> list[CodeIn]:
    """``[{"code", "description"}]`` or text lines ``code | description`` (tab or `` - `` also work)."""
    if value is None:
        return []
    out: list[CodeIn] = []
    if isinstance(value, str):
        for line in value.splitlines():
            line = line.strip()
            if not line:
                continue
            for sep in ("|", "\t", " - ", ";"):
                if sep in line:
                    code, desc = line.split(sep, 1)
                    break
            else:
                code, desc = line, ""
            out.append(CodeIn(code=code.strip(), description=desc.strip()))
    else:
        for item in value:
            out.append(
                item
                if isinstance(item, CodeIn)
                else CodeIn.model_validate(item if isinstance(item, dict) else {"code": str(item)})
            )
    seen: set[str] = set()
    unique = []
    for c in out:
        if c.code.lower() not in seen:
            seen.add(c.code.lower())
            unique.append(c)
    return unique


class CodeSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    codes: str | list[Any]

    def parsed(self) -> list[CodeIn]:
        try:
            codes = _parse_codes(self.codes)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=f"Invalid code: {e}") from e
        if not codes:
            raise HTTPException(status_code=400, detail="A code set needs at least one code")
        if len(codes) > 500:
            raise HTTPException(status_code=400, detail="A code set can hold at most 500 codes")
        return codes


def _set_public(row: RedactionCodeSet) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description or "",
        "builtin": False,
        "codes": json.loads(row.codes_json or "[]"),
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
    }


def _get_set_row(db: Session, owner: str, set_id: str) -> RedactionCodeSet:
    row = db.get(RedactionCodeSet, set_id) if _UUID.fullmatch(set_id or "") else None
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail=f"Redaction code set {set_id} not found")
    return row


def _get_set(db: Session, owner: str, set_id: str, user: User | None = None) -> dict[str, Any]:
    if set_id in BUILTIN_CODE_SETS:
        return {**BUILTIN_CODE_SETS[set_id], "builtin": True}
    if user is not None and _UUID.fullmatch(set_id or ""):
        row = db.get(RedactionCodeSet, set_id)
        if row is not None and row.owner != owner and _shared_ok(db, user, "redaction-codes", set_id):
            return {**_set_public(row), "readonly": True}
    return _set_public(_get_set_row(db, owner, set_id))


@router.get("/redaction-codes")
def list_code_sets(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(RedactionCodeSet).where(RedactionCodeSet.owner == principal.subject).order_by(RedactionCodeSet.name)
    )
    sets = [{**s, "builtin": True} for s in BUILTIN_CODE_SETS.values()] + [_set_public(r) for r in rows]
    for row, share in _shared_rows(db, principal.user, "redaction-codes", RedactionCodeSet):
        sets.append({**_set_public(row), "readonly": True, "shared": share})
    return {"sets": sets}


def _insert_set(db: Session, owner: str, body: CodeSetIn) -> RedactionCodeSet:
    codes = body.parsed()
    row = RedactionCodeSet(
        id=str(uuid.uuid4()),
        owner=owner,
        name=body.name.strip(),
        description=body.description.strip(),
        codes_json=json.dumps([c.model_dump() for c in codes]),
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A code set named {body.name.strip()!r} already exists") from e
    return row


@router.post("/redaction-codes")
def create_code_set(body: CodeSetIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return {"set": _set_public(_insert_set(db, principal.subject, body))}


class CodeSetExportRequest(BaseModel):
    set_id: str


@router.post("/redaction-codes/export", response_model=ToolResult)
def export_code_set(
    req: CodeSetExportRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    s = _get_set(db, principal.subject, req.set_id, principal.user)
    payload = {"folio_redaction_codes": 1, "name": s["name"], "description": s["description"], "codes": s["codes"]}
    slug = re.sub(r"[^A-Za-z0-9]+", "-", s["name"]).strip("-").lower() or "codes"
    sf = store.save_bytes(json.dumps(payload, indent=2).encode(), f"{slug}.redaction-codes.json", "application/json")
    return ToolResult(outputs=[file_out(sf)], data={"set": s["name"], "codes": len(s["codes"])})


class CodeSetImportRequest(BaseModel):
    file_id: str
    name: str | None = Field(default=None, max_length=120)


@router.post("/redaction-codes/import")
def import_code_set(
    req: CodeSetImportRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Import an AM PDF Editor JSON export or a CSV (``code,description`` per row, optional header)."""
    sf = store.get(req.file_id)
    text = sf.fs_path.read_bytes().decode("utf-8-sig", errors="replace")
    name = req.name
    description = ""
    try:
        payload = json.loads(text)
        if not isinstance(payload, dict) or "codes" not in payload:
            raise HTTPException(status_code=400, detail="Not a redaction code set file")
        codes: list[Any] = payload["codes"]
        name = name or payload.get("name")
        description = payload.get("description") or ""
    except json.JSONDecodeError:
        if "\x00" in text:
            raise HTTPException(
                status_code=400, detail="Not a redaction code set file (expected JSON or CSV)"
            ) from None
        try:
            rows = [r for r in csv.reader(io.StringIO(text, newline="")) if r and r[0].strip()]
        except csv.Error as e:
            raise HTTPException(
                status_code=400, detail=f"Not a redaction code set file (expected JSON or CSV): {e}"
            ) from e
        if rows and rows[0][0].strip().lower() == "code":
            rows = rows[1:]
        codes = [{"code": r[0], "description": r[1] if len(r) > 1 else ""} for r in rows]
    name = (name or sf.name.rsplit(".", 1)[0] or "Imported codes").strip()[:120]
    try:
        body = CodeSetIn(name=name, description=description, codes=codes)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"Invalid code set: {e}") from e
    return {"set": _set_public(_insert_set(db, principal.subject, body))}


@router.get("/redaction-codes/{set_id}")
def get_code_set(set_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return {"set": _get_set(db, principal.subject, set_id, principal.user)}


@router.put("/redaction-codes/{set_id}")
def update_code_set(
    set_id: str, body: CodeSetIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    if set_id in BUILTIN_CODE_SETS:
        raise HTTPException(status_code=400, detail="Built-in code sets cannot be changed; create your own set instead")
    row = _get_set_row(db, principal.subject, set_id)
    codes = body.parsed()
    row.name, row.description = body.name.strip(), body.description.strip()
    row.codes_json = json.dumps([c.model_dump() for c in codes])
    try:
        db.flush()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A code set named {row.name!r} already exists") from e
    return {"set": _set_public(row)}


@router.delete("/redaction-codes/{set_id}")
def delete_code_set(set_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if set_id in BUILTIN_CODE_SETS:
        raise HTTPException(status_code=400, detail="Built-in code sets cannot be deleted")
    db.delete(_get_set_row(db, principal.subject, set_id))
    return {"deleted": set_id}


# ---- redaction: requests ------------------------------------------------------------------------

_PII_KEYS = {
    "email": "emails",
    "emails": "emails",
    "phone": "phones",
    "phones": "phones",
    "ssn": "ssn",
    "card": "credit_cards",
    "cards": "credit_cards",
    "credit_card": "credit_cards",
    "credit_cards": "credit_cards",
    "iban": "iban",
}
_PII_ALL = ("emails", "phones", "ssn", "credit_cards", "iban")
_SEARCH_KEYS = ("terms", "regex", "pii", *_PII_ALL, "case_sensitive", "whole_words", "pages")
_APPEARANCE_KEYS = {
    "fill": "fill",
    "fill_color": "fill",
    "overlay_text": "overlay_text",
    "custom_text": "custom_text",
    "text_color": "text_color",
    "font_size": "font_size",
    "use_code_descriptions": "use_code_descriptions",
}


class SearchSpec(BaseModel):
    terms: str | list[str] | None = None
    regex: str | None = None
    pii: bool | list[str] | str | None = None
    emails: bool = False
    phones: bool = False
    ssn: bool = False
    credit_cards: bool = False
    iban: bool = False
    case_sensitive: bool = False
    whole_words: bool = False
    pages: str = "all"

    def pii_kinds(self) -> list[str]:
        kinds = {k for k in _PII_ALL if getattr(self, k)}
        if self.pii is True:
            kinds.update(_PII_ALL)
        elif isinstance(self.pii, (list, str)):
            for name in _split_list(self.pii):
                key = _PII_KEYS.get(name.lower())
                if key is None:
                    raise HTTPException(
                        status_code=400, detail=f"Unknown PII pattern {name!r} (use {', '.join(_PII_ALL)})"
                    )
                kinds.add(key)
        return [k for k in _PII_ALL if k in kinds]

    def queries(self) -> list[tuple[str, str, RedactOptions]]:
        """One (kind, label, RedactOptions) per term / pattern so each match keeps its origin."""
        base = {"case_sensitive": self.case_sensitive, "whole_words": self.whole_words, "pages": self.pages}
        out: list[tuple[str, str, RedactOptions]] = []
        terms: list[str] = []
        for t in _split_list(self.terms if isinstance(self.terms, list) else (self.terms or "").splitlines()):
            terms.append(t)
        out += [("term", t, RedactOptions(terms=[t], **base)) for t in terms]
        if self.regex:
            out.append(("regex", self.regex, RedactOptions(regex=self.regex, **base)))
        out += [("pii", k, RedactOptions(**{k: True}, **base)) for k in self.pii_kinds()]
        return out

    def empty(self) -> bool:
        return not (self.terms or self.regex or self.pii_kinds())


class Appearance(BaseModel):
    fill: str = "#000000"
    overlay_text: Literal["codes", "custom", "none"] = "codes"
    custom_text: str | None = Field(default=None, max_length=200)
    text_color: str = "#FFFFFF"
    font_size: float = Field(default=10, ge=3, le=72)
    use_code_descriptions: bool = False


class RedactItem(BaseModel):
    page: int = Field(ge=1)
    rects: list[list[float]] | None = None
    whole_page: bool = False
    codes: list[str] | str | None = None
    reason: str | None = Field(default=None, max_length=500)


class _RedactBase(BaseModel):
    file_id: str
    password: str | None = None
    items: list[RedactItem] | None = None
    occurrence_ids: list[str] | str | None = None
    search: SearchSpec | None = None
    codes: list[str] | str | None = None
    code_set: str | None = None
    custom_code_set_id: str | None = None
    custom_codes: str | list[Any] | None = None
    reason: str | None = Field(default=None, max_length=500)
    author: str | None = Field(default=None, max_length=200)
    appearance: Appearance | None = None

    @model_validator(mode="before")
    @classmethod
    def _flat_fields(cls, data: Any) -> Any:
        """Accept the generic tool form's flat fields as ``search`` / ``appearance``."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if not data.get("search"):
            flat = {k: data[k] for k in _SEARCH_KEYS if data.get(k) not in (None, "", False, [])}
            if any(k not in ("case_sensitive", "whole_words", "pages") for k in flat):
                data["search"] = flat
        if not data.get("appearance"):
            ap = {dst: data[src] for src, dst in _APPEARANCE_KEYS.items() if data.get(src) not in (None, "")}
            if ap:
                data["appearance"] = ap
        return data


class RedactCodedRequest(_RedactBase):
    add_log_page: bool = False
    export_log: bool = False


class RedactSearchRequest(SearchSpec):
    file_id: str
    password: str | None = None
    term: str | None = None  # single-term shorthand


class RedactApplyRequest(BaseModel):
    file_id: str
    password: str | None = None
    code_set: str | None = None
    custom_code_set_id: str | None = None
    add_log_page: bool = False
    export_log: bool = False


# ---- redaction: mechanics -----------------------------------------------------------------------


@dataclass
class Target:
    page: int  # 0-based
    rect: pymupdf.Rect
    codes: list[str]
    reason: str
    kind: str  # region | page | term | regex | pii | occurrence
    descriptions: list[str] = field(default_factory=list)


def _code_lookup(
    db: Session, owner: str, code_set: str | None, custom_set: str | None, inline: Any, user: User | None = None
) -> dict[str, str]:
    """code -> description from every known set; the chosen sets and inline codes win."""
    lookup: dict[str, str] = {}
    for s in BUILTIN_CODE_SETS.values():
        for c in s["codes"]:
            lookup.setdefault(c["code"], c["description"])
    for row in db.scalars(select(RedactionCodeSet).where(RedactionCodeSet.owner == owner)):
        for c in json.loads(row.codes_json or "[]"):
            lookup.setdefault(c["code"], c.get("description", ""))
    for sid in (code_set, custom_set):
        if sid:
            for c in _get_set(db, owner, sid, user)["codes"]:
                lookup[c["code"]] = c.get("description", "")
    try:
        for c in _parse_codes(inline):
            lookup[c.code] = c.description
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"Invalid custom code: {e}") from e
    return lookup


def _clean_codes(value: list[str] | str | None) -> list[str]:
    codes = _split_list(value)
    for c in codes:
        if len(c) > 64 or any(ord(ch) < 32 for ch in c):
            raise HTTPException(status_code=400, detail=f"Invalid redaction code {c[:20]!r}")
    return codes


def occurrence_id(page: int, r: pymupdf.Rect) -> str:
    """Self-describing occurrence id: ``<page>:<x0>:<y0>:<x1>:<y1>`` (1-based page, 2 decimals)."""
    return f"{page + 1}:{r.x0:.2f}:{r.y0:.2f}:{r.x1:.2f}:{r.y1:.2f}"


COORD_LIMIT = 1e6  # far beyond any real page (PDF caps pages at 14 400 pt) yet safe for MuPDF


def _coords(values: list[float] | tuple[float, ...]) -> pymupdf.Rect:
    """A normalised Rect from four finite, bounded numbers (raises ValueError otherwise)."""
    if len(values) != 4:
        raise ValueError("a rectangle needs four numbers [x0, y0, x1, y1]")
    if not all(math.isfinite(v) and abs(v) <= COORD_LIMIT for v in values):
        raise ValueError(f"rectangle coordinates must be finite numbers within +/-{COORD_LIMIT:g}")
    return pymupdf.Rect(*values).normalize()


def page_bounds(page: pymupdf.Page) -> pymupdf.Rect:
    """The visible page area in unrotated coordinates.

    ``page.rect`` is the *rotated* box (842 x 595 on a /Rotate 90 A4 page), but ``search_for``, Redact
    annotations and ``apply_redactions`` all work in the unrotated space of the (crop) box, so every
    clip must use this rectangle or content beyond the rotated width would escape redaction."""
    return (page.rect * page.derotation_matrix).normalize()


def _parse_occurrence(oid: str, page_count: int) -> tuple[int, pymupdf.Rect]:
    parts = oid.strip().split(":")
    try:
        if len(parts) != 5:
            raise ValueError
        page = int(parts[0])
        rect = _coords([float(p) for p in parts[1:]])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid occurrence id {oid[:40]!r}") from e
    if not 1 <= page <= page_count:
        raise HTTPException(status_code=400, detail=f"Occurrence {oid} points at a page that does not exist")
    return page - 1, rect


def _search(doc: pymupdf.Document, spec: SearchSpec) -> list[dict[str, Any]]:
    """Every occurrence of every term / pattern, with a stable id, the matched text and context."""
    seen: set[str] = set()
    found: list[dict[str, Any]] = []
    for kind, label, opts in spec.queries():
        for pno, rects in sorted(find_matches(doc, opts).items()):
            page = doc[pno]
            for r in rects:
                if r.is_empty or r.is_infinite:
                    continue
                oid = occurrence_id(pno, r)
                if oid in seen:
                    continue
                seen.add(oid)
                bounds = page_bounds(page)
                ctx_rect = pymupdf.Rect(bounds.x0, r.y0 - 1, bounds.x1, r.y1 + 1)
                context = " ".join(page.get_textbox(ctx_rect).split())[:200]
                found.append(
                    {
                        "id": oid,
                        "page": pno + 1,
                        "rect": [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)],
                        "kind": kind,
                        "match": label,
                        "text": " ".join(page.get_textbox(r).split()),
                        "context": context,
                    }
                )
    found.sort(key=lambda o: (o["page"], o["rect"][1], o["rect"][0]))
    return found


def _targets(req: _RedactBase, doc: pymupdf.Document) -> tuple[list[Target], list[str]]:
    default_codes = _clean_codes(req.codes)
    reason = (req.reason or "").strip()
    out: list[Target] = []
    warnings: list[str] = []
    for item in req.items or []:
        if item.page > doc.page_count:
            raise HTTPException(
                status_code=400, detail=f"Page {item.page} does not exist (the document has {doc.page_count})"
            )
        bounds = page_bounds(doc[item.page - 1])
        codes = _clean_codes(item.codes) or default_codes
        why = (item.reason or "").strip() or reason
        if item.whole_page:
            out.append(Target(item.page - 1, bounds, codes, why, "page"))
        if not item.rects and not item.whole_page:
            raise HTTPException(status_code=400, detail=f"Item for page {item.page} needs rects or whole_page")
        for r in item.rects or []:
            try:
                rect = _coords(r) & bounds
            except ValueError as e:
                raise HTTPException(status_code=400, detail=f"Invalid rect on page {item.page}: {e}") from e
            if rect.is_empty:
                warnings.append(f"A rectangle on page {item.page} lies outside the page and was skipped.")
                continue
            out.append(Target(item.page - 1, rect, codes, why, "region"))
    for oid in _split_list(req.occurrence_ids):
        pno, rect = _parse_occurrence(oid, doc.page_count)
        rect = rect & page_bounds(doc[pno])
        if rect.is_empty:
            warnings.append(f"Occurrence {oid.strip()} lies outside its page and was skipped.")
            continue
        out.append(Target(pno, rect, default_codes, reason, "occurrence"))
    if req.search and not req.search.empty():
        if req.occurrence_ids:
            warnings.append("Both occurrence_ids and a search were given: all search matches were marked as well.")
        for occ in _search(doc, req.search):
            out.append(Target(occ["page"] - 1, pymupdf.Rect(occ["rect"]), default_codes, reason, occ["kind"]))
    # Drop exact duplicates (the same rectangle reached through two routes).
    unique: dict[str, Target] = {}
    for t in out:
        unique.setdefault(occurrence_id(t.page, t.rect), t)
    return list(unique.values()), warnings


def _overlay(t: Target, ap: Appearance) -> str:
    if ap.overlay_text == "none":
        return ""
    if ap.overlay_text == "custom":
        return (ap.custom_text or "").strip()
    labels = [d or c for c, d in zip(t.codes, t.descriptions, strict=False)] if ap.use_code_descriptions else t.codes
    return ", ".join(labels)


def _fit_fontsize(text: str, rect: pymupdf.Rect, requested: float) -> float:
    """Largest size <= requested at which ``text`` fits on one line inside ``rect``."""
    if not text:
        return requested
    fs = min(requested, rect.height / 1.25)
    width = pymupdf.get_text_length(text, "helv", fs) if fs > 0 else 0
    if width > rect.width - 1 and width > 0:
        fs *= max(rect.width - 1, 0) / width
    return round(fs, 2)


def _mark(
    doc: pymupdf.Document, targets: list[Target], ap: Appearance, author: str
) -> tuple[list[dict[str, Any]], list[str]]:
    """Add one Redact annotation per target; returns log entries and warnings."""
    fill = _hex_color(ap.fill)
    try:
        text_color = _hex_color(ap.text_color)
    except HTTPException as e:
        raise HTTPException(status_code=400, detail="text_color must be a hex colour like #FFFFFF") from e
    log: list[dict[str, Any]] = []
    tiny = 0
    now = pymupdf.get_pdf_now()
    for t in targets:
        page = doc[t.page]
        text = _overlay(t, ap)
        fs = _fit_fontsize(text, t.rect, ap.font_size)
        if text and fs < 3:
            tiny += 1
            text, fs = "", ap.font_size
        annot = page.add_redact_annot(
            t.rect,
            text=text or None,
            fontname="Helv",
            fontsize=fs,
            align=pymupdf.TEXT_ALIGN_CENTER,
            fill=fill,
            text_color=text_color,
            cross_out=True,
        )
        contents = "Redaction codes: " + (", ".join(t.codes) if t.codes else "none")
        if t.reason:
            contents += f"\nReason: {t.reason}"
        annot.set_info(title=author, subject="Redact", content=contents)
        annot.update()
        payload = json.dumps({"codes": t.codes, "reason": t.reason, "kind": t.kind})
        doc.xref_set_key(annot.xref, "FolioRedaction", pymupdf.get_pdf_str(payload))
        doc.xref_set_key(annot.xref, "CreationDate", pymupdf.get_pdf_str(now))
        doc.xref_set_key(annot.xref, "M", pymupdf.get_pdf_str(now))
        log.append(_log_entry(len(log) + 1, t, author, text))
    warnings = []
    if tiny:
        warnings.append(f"{tiny} redaction(s) are too small for overlay text; they are filled without a label.")
    uncoded = sum(1 for t in targets if not t.codes)
    if uncoded:
        warnings.append(f"{uncoded} redaction(s) have no redaction code.")
    return log, warnings


def _log_entry(n: int, t: Target, author: str, overlay: str) -> dict[str, Any]:
    return {
        "n": n,
        "page": t.page + 1,
        "codes": ", ".join(t.codes),
        "descriptions": "; ".join(d for d in t.descriptions if d),
        "reason": t.reason,
        "kind": t.kind,
        "author": author,
        "overlay_text": overlay,
        "rect": [round(t.rect.x0, 2), round(t.rect.y0, 2), round(t.rect.x1, 2), round(t.rect.y1, 2)],
    }


def _pending(doc: pymupdf.Document, lookup: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Unapplied Redact annotations with their codes (ours carry ``/FolioRedaction``)."""
    out: list[dict[str, Any]] = []
    for page in doc:
        for annot in page.annots(types=(pymupdf.PDF_ANNOT_REDACT,)):
            kind, raw = doc.xref_get_key(annot.xref, "FolioRedaction")
            meta: dict[str, Any] = {}
            if kind == "string":
                try:
                    meta = json.loads(raw)
                except json.JSONDecodeError:
                    meta = {}
            values = annot._get_redact_values() or {}
            overlay = values.get("text") or ""
            codes = meta.get("codes")
            if codes is None:  # a mark made elsewhere (e.g. Acrobat): treat known labels in the overlay as codes
                parts = [p.strip() for p in overlay.split(",") if p.strip()]
                codes = parts if lookup and parts and all(p in lookup for p in parts) else []
            info = annot.info or {}
            out.append(
                {
                    "page": page.number + 1,
                    "xref": annot.xref,
                    "id": info.get("id") or str(annot.xref),
                    "rect": [round(v, 2) for v in annot.rect],
                    "codes": list(codes),
                    "reason": meta.get("reason") or "",
                    "kind": meta.get("kind") or "mark",
                    "overlay_text": overlay,
                    "author": info.get("title") or "",
                    "created": info.get("creationDate") or "",
                }
            )
    return out


def is_latin1(text: str) -> bool:
    """True when the base-14 Helvetica overlay (WinAnsi / Latin-1) can render ``text``."""
    try:
        text.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def _rgb_css(color: Any, default: str = "#000000") -> str:
    try:
        r, g, b = (max(0, min(255, round(float(c) * 255))) for c in list(color)[:3])
    except (TypeError, ValueError):
        return default
    return f"#{r:02x}{g:02x}{b:02x}"


def _html_text(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    text: str,
    size: float,
    color: str = "#000000",
    align: str = "left",
    bold: bool = False,
) -> None:
    """Write ``text`` into ``rect`` through MuPDF's HTML engine, which embeds fallback fonts for any
    script (CJK, Greek, Cyrillic, Arabic ...) and shrinks the text to fit. ``rect`` is unrotated."""
    style = (
        f"font-family:sans-serif;font-size:{size:.2f}px;line-height:1.15;color:{color};"
        f"text-align:{align};font-weight:{'bold' if bold else 'normal'};margin:0"
    )
    page.insert_htmlbox(rect, f'<div style="{style}">{html.escape(text)}</div>', rotate=0)


def _pending_log(marks: list[dict[str, Any]], lookup: dict[str, str]) -> list[dict[str, Any]]:
    """Redaction log entries for marks already in the document."""
    log = []
    for i, m in enumerate(marks, start=1):
        t = Target(m["page"] - 1, pymupdf.Rect(m["rect"]), m["codes"], m["reason"], m["kind"])
        t.descriptions = [lookup.get(c, "") for c in t.codes]
        log.append(_log_entry(i, t, m["author"] or "unknown", m["overlay_text"]))
    return log


def _apply_all(doc: pymupdf.Document) -> int:
    """Apply every Redact annotation (content under it removed, image pixels blanked).

    MuPDF draws the /OverlayText with base-14 Helvetica, which cannot show non-Latin-1 text. For such
    marks the overlay is detached before applying and drawn afterwards with embedded fallback fonts."""
    pages = 0
    aligns = {0: "left", 1: "center", 2: "right"}
    for page in doc:
        if page.first_annot is None:
            continue
        redacts = list(page.annots(types=(pymupdf.PDF_ANNOT_REDACT,)))
        if not redacts:
            continue
        deferred: list[tuple[pymupdf.Rect, str, str, float, str]] = []
        for annot in redacts:
            values = annot._get_redact_values() or {}
            text = values.get("text") or ""
            if text and not is_latin1(text):
                deferred.append(
                    (
                        pymupdf.Rect(values.get("rect") or annot.rect),
                        text,
                        _rgb_css(values.get("text_color"), "#ffffff"),
                        float(values.get("fontsize") or 10),
                        aligns.get(int(values.get("align") or 0), "center"),
                    )
                )
                doc.xref_set_key(annot.xref, "OverlayText", "null")
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
        for rect, text, color, size, align in deferred:
            _html_text(page, rect, text, size, color, align)
        pages += 1
    return pages


def _wrap(text: str, width: float, size: float) -> list[str]:
    lines: list[str] = []
    for para in (text or "").splitlines() or [""]:
        line = ""
        for word in para.split():
            cand = f"{line} {word}".strip()
            if line and pymupdf.get_text_length(cand, "helv", size) > width:
                lines.append(line)
                line = word
            else:
                line = cand
        lines.append(line)
    return lines or [""]


def _append_log_pages(doc: pymupdf.Document, log: list[dict[str, Any]], doc_name: str, author: str) -> int:
    """Append a "Redaction log" table (page, codes, description / reason) after the last page."""
    first = doc[0].rect if doc.page_count else pymupdf.paper_rect("a4")
    w, h = (first.width, first.height) if first.width < first.height else (595, 842)
    margin, size = 50, 9
    cols = [margin, margin + 28, margin + 66, margin + 196]
    widths = [26, 36, 126, w - margin - cols[3]]
    added = 0
    page = None
    y = 0.0

    def put(x: float, y: float, text: str, fontsize: float, width: float, bold: bool = False) -> None:
        if is_latin1(text):
            page.insert_text((x, y), text, fontname="hebo" if bold else "helv", fontsize=fontsize)
        else:  # baseline y -> a box around the line
            box = pymupdf.Rect(x, y - fontsize * 1.05, x + width, y + fontsize * 0.45)
            _html_text(page, box, text, fontsize, bold=bold)

    def new_page() -> float:
        nonlocal page, added
        page = doc.new_page(width=w, height=h)
        added += 1
        yy = margin + 6
        if added == 1:
            put(margin, yy + 10, "Redaction log", 16, w - 2 * margin, bold=True)
            yy += 30
            stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
            for line in (f"Document: {doc_name}", f"Applied: {stamp} by {author}", f"Redactions: {len(log)}"):
                put(margin, yy, line, size, w - 2 * margin)
                yy += size * 1.5
            yy += 6
        for x, label in zip(cols, ("#", "Page", "Codes", "Description / reason"), strict=True):
            put(x, yy, label, size, 200, bold=True)
        page.draw_line((margin, yy + 4), (w - margin, yy + 4), color=(0.5, 0.5, 0.5), width=0.5)
        return yy + size * 1.8

    y = new_page()
    for e in log:
        desc = e["descriptions"]
        detail = "; ".join(p for p in (desc, f"Reason: {e['reason']}" if e["reason"] else "") if p) or "-"
        cells = [
            [str(e["n"])],
            [str(e["page"])],
            _wrap(e["codes"] or "(no code)", widths[2], size),
            _wrap(detail, widths[3], size),
        ]
        rows = max(len(c) for c in cells)
        if y + rows * size * 1.3 > h - margin:
            y = new_page()
        for x, cw, lines in zip(cols, widths, cells, strict=True):
            for i, line in enumerate(lines):
                put(x, y + i * size * 1.3, line, size, cw)
        y += rows * size * 1.3 + size * 0.6
    return added


def _log_csv(log: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["n", "page", "codes", "descriptions", "reason", "kind", "author", "x0", "y0", "x1", "y1"])
    for e in log:
        w.writerow([e["n"], e["page"], e["codes"], e["descriptions"], e["reason"], e["kind"], e["author"], *e["rect"]])
    return buf.getvalue().encode("utf-8-sig")


def _open(file_id: str, password: str | None) -> tuple[pymupdf.Document, StoredFile]:
    data, _pages, sf = _pdf_bytes_for(file_id, password)
    return pymupdf.open(stream=data, filetype="pdf"), sf


def _author(req_author: str | None, principal: Principal) -> str:
    if req_author and req_author.strip():
        return req_author.strip()
    user = principal.user
    return (getattr(user, "name", None) or principal.email or "AM PDF Editor").strip()


def _code_summary(log: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for e in log:
        for c in [c.strip() for c in e["codes"].split(",") if c.strip()] or ["(no code)"]:
            counts[c] = counts.get(c, 0) + 1
    return counts


def _finish(
    doc: pymupdf.Document,
    sf: StoredFile,
    log: list[dict[str, Any]],
    author: str,
    add_log_page: bool,
    export_log: bool,
    suffix: str,
) -> tuple[list, dict[str, Any]]:
    log_pages = _append_log_pages(doc, log, sf.name, author) if add_log_page and log else 0
    out = doc.tobytes(garbage=4, deflate=True)
    pdf = store.save_bytes(out, with_suffix(sf.name, suffix), "application/pdf")
    outputs = [file_out(pdf, doc.page_count)]
    if export_log:
        csv_sf = store.save_bytes(_log_csv(log), with_suffix(sf.name, "-redaction-log", ".csv"), "text/csv")
        outputs.append(file_out(csv_sf))
    return outputs, {"redactions": len(log), "log_pages": log_pages, "by_code": _code_summary(log), "log": log}


# ---- redaction: endpoints -----------------------------------------------------------------------


@router.post("/redact-search", response_model=ToolResult)
def redact_search(req: RedactSearchRequest):
    """All occurrences of the terms / patterns, each with an id to pass to ``redact-marks``."""
    if req.term:
        req.terms = [
            req.term,
            *_split_list(req.terms if isinstance(req.terms, list) else (req.terms or "").splitlines()),
        ]
    if req.empty():
        raise HTTPException(status_code=400, detail="Give a term, terms, a regex or PII patterns to search for")
    doc, _sf = _open(req.file_id, req.password)
    try:
        occurrences = _search(doc, req)
    finally:
        doc.close()
    per_page: dict[str, int] = {}
    for o in occurrences:
        per_page[str(o["page"])] = per_page.get(str(o["page"]), 0) + 1
    return ToolResult(data={"count": len(occurrences), "per_page": per_page, "occurrences": occurrences})


def _prepare(
    req: _RedactBase, db: Session, owner: str, doc: pymupdf.Document, user: User | None = None
) -> tuple[list[Target], list[str]]:
    lookup = _code_lookup(db, owner, req.code_set, req.custom_code_set_id, req.custom_codes, user)
    targets, warnings = _targets(req, doc)
    if not targets:
        raise HTTPException(
            status_code=400, detail="Nothing to redact: give items, occurrence_ids or search terms that match"
        )
    unknown: set[str] = set()
    for t in targets:
        t.descriptions = [lookup.get(c, "") for c in t.codes]
        unknown.update(c for c in t.codes if c not in lookup)
    if unknown:
        warnings.append("Codes without a description in any code set: " + ", ".join(sorted(unknown)))
    return targets, warnings


@router.post("/redact-marks", response_model=ToolResult)
def redact_marks(req: _RedactBase, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Mark for redaction: add Redact annotations (nothing is removed until they are applied)."""
    doc, sf = _open(req.file_id, req.password)
    try:
        targets, warnings = _prepare(req, db, principal.subject, doc, principal.user)
        author = _author(req.author, principal)
        log, more = _mark(doc, targets, req.appearance or Appearance(), author)
        out = doc.tobytes(garbage=1, deflate=True)
        pdf = store.save_bytes(out, with_suffix(sf.name, "-marked"), "application/pdf")
        data = {"marked": len(log), "pending_total": len(_pending(doc)), "by_code": _code_summary(log), "marks": log}
        return ToolResult(outputs=[file_out(pdf, doc.page_count)], data=data, warnings=warnings + more)
    finally:
        doc.close()


@router.get("/redact-pending/{file_id}")
def redact_pending(
    file_id: str,
    password: str | None = Query(default=None),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    doc, _sf = _open(file_id, password)
    try:
        marks = _pending(doc, _code_lookup(db, principal.subject, None, None, None))
    finally:
        doc.close()
    return {"count": len(marks), "marks": marks}


@router.post("/redact-apply", response_model=ToolResult)
def redact_apply(req: RedactApplyRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Apply every pending Redact annotation and produce the redaction log."""
    lookup = _code_lookup(db, principal.subject, req.code_set, req.custom_code_set_id, None, principal.user)
    doc, sf = _open(req.file_id, req.password)
    try:
        marks = _pending(doc, lookup)
        if not marks:
            raise HTTPException(status_code=400, detail="This PDF has no pending redaction marks")
        log = _pending_log(marks, lookup)
        pages = _apply_all(doc)
        outputs, data = _finish(doc, sf, log, _author(None, principal), req.add_log_page, req.export_log, "-redacted")
        data["pages_redacted"] = pages
        return ToolResult(outputs=outputs, data=data)
    finally:
        doc.close()


@router.post("/redact-coded", response_model=ToolResult)
def redact_coded(req: RedactCodedRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Redact with codes in one step: mark every target with its code labels, then apply."""
    doc, sf = _open(req.file_id, req.password)
    try:
        lookup = _code_lookup(
            db, principal.subject, req.code_set, req.custom_code_set_id, req.custom_codes, principal.user
        )
        existing = _pending_log(_pending(doc, lookup), lookup)
        targets, warnings = _prepare(req, db, principal.subject, doc, principal.user)
        author = _author(req.author, principal)
        new, more = _mark(doc, targets, req.appearance or Appearance(), author)
        if existing:
            warnings.append(
                f"{len(existing)} redaction mark(s) already in the file were applied as well (listed first in the log)."
            )
        log = existing + new
        for i, e in enumerate(log, start=1):
            e["n"] = i
        pages = _apply_all(doc)
        outputs, data = _finish(doc, sf, log, author, req.add_log_page, req.export_log, "-redacted")
        data["pages_redacted"] = pages
        return ToolResult(outputs=outputs, data=data, warnings=warnings + more)
    finally:
        doc.close()


# ---- AM PDF Editor-managed policies: document registry and revocation -----------------------------------
#
# Applying a "folio" policy writes a random document id into the file twice: XMP
# (``folio:policyId`` / ``folio:docId`` in the https://folio-pdf.org/ns/policy/1.0/ namespace)
# and a private catalog dictionary ``/FolioPolicy << /PolicyId /DocId /Version 1 >>``. The id is
# registered here, and every AM PDF Editor reader asks ``/documents/{doc_id}/status`` before showing the
# file. The check is evaluated against the policy *as it is now* (expiry, allowed readers), so
# changing the policy or revoking a document takes effect on copies already sent out.
#
# Honest limit: this is cooperative. A reader that is not AM PDF Editor (Acrobat, a browser, pdf.js
# elsewhere) does not know about the registry and simply opens the file with its encryption
# permissions; only certificate encryption keeps those readers out.

FOLIO_POLICY_NS = "https://folio-pdf.org/ns/policy/1.0/"
_DOC_ID = re.compile(r"^[0-9a-f]{32}$")
DocState = Literal["ok", "expired", "revoked", "forbidden"]


def embed_policy_marker(data: bytes, policy_id: str, doc_id: str) -> bytes:
    """``data`` with the AM PDF Editor policy/document ids in XMP and in the catalog's ``/FolioPolicy``."""
    from pikepdf.models.metadata import PdfMetadata

    PdfMetadata.register_xml_namespace(FOLIO_POLICY_NS, "folio")
    with pikepdf.open(io.BytesIO(data)) as pdf:
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
            meta[f"{{{FOLIO_POLICY_NS}}}policyId"] = policy_id
            meta[f"{{{FOLIO_POLICY_NS}}}docId"] = doc_id
        # Names, not strings: encryption never touches names, so the ids stay readable (and
        # findable in the raw bytes) even when the file needs an open password.
        pdf.Root.FolioPolicy = pikepdf.Dictionary(
            PolicyId=pikepdf.Name("/" + policy_id), DocId=pikepdf.Name("/" + doc_id), Version=1
        )
        out = io.BytesIO()
        pdf.save(out)
        return out.getvalue()


_MARKER_CACHE: dict[tuple[str, int, int], dict[str, str] | None] = {}
_RAW_MARKER = re.compile(rb"/FolioPolicy\s*<<(.{0,300}?)>>", re.S)
_RAW_DOC = re.compile(rb"/DocId\s*/([0-9a-f]{32})")
_RAW_POLICY = re.compile(rb"/PolicyId\s*/([0-9A-Za-z_-]{1,64})")


def _name_str(v: Any) -> str:
    return str(v or "").lstrip("/")


def read_policy_marker(path: Any) -> dict[str, str] | None:
    """``{"doc_id", "policy_id"}`` embedded by an AM PDF Editor-managed policy, or ``None``.

    Reads the catalog key first and falls back to XMP. Cached by path, size and mtime, since share
    links and the viewer ask for the same files over and over.
    """
    from pathlib import Path

    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key in _MARKER_CACHE:
        return _MARKER_CACHE[key]
    found: dict[str, str] | None = None
    try:
        with pikepdf.open(path) as pdf:
            fp = pdf.Root.get("/FolioPolicy")
            if isinstance(fp, pikepdf.Dictionary):
                doc_id, policy_id = _name_str(fp.get("/DocId")), _name_str(fp.get("/PolicyId"))
                if _DOC_ID.match(doc_id):
                    found = {"doc_id": doc_id, "policy_id": policy_id[:64]}
            if found is None and "/Metadata" in pdf.Root:
                meta = pdf.open_metadata()
                doc_id = str(meta.get(f"{{{FOLIO_POLICY_NS}}}docId", "") or "")
                if _DOC_ID.match(doc_id):
                    found = {"doc_id": doc_id, "policy_id": str(meta.get(f"{{{FOLIO_POLICY_NS}}}policyId", ""))[:64]}
    except Exception:  # noqa: BLE001 - needs an open password, or damaged: look in the raw bytes
        found = None
        try:
            raw = path.read_bytes()
            for m in _RAW_MARKER.finditer(raw):
                d, pol = _RAW_DOC.search(m.group(1)), _RAW_POLICY.search(m.group(1))
                if d:
                    found = {"doc_id": d.group(1).decode(), "policy_id": pol.group(1).decode() if pol else ""}
        except OSError:
            found = None
    if len(_MARKER_CACHE) > 2048:
        _MARKER_CACHE.clear()
    _MARKER_CACHE[key] = found
    return found


def policy_owner_for(db: Session, policy: Policy, fallback: str) -> str:
    """Who controls documents issued under ``policy``: the policy's owner (also for shared ones)."""
    if policy.builtin:
        return fallback
    row = db.get(SecurityPolicy, policy.id)
    return row.owner if row is not None else fallback


def _actor(principal: Principal | None) -> str:
    if principal is None:
        return ""
    if principal.user is not None:
        return (principal.user.email or principal.user.id or "")[:255]
    return principal.subject[:255]


def _doc_event(
    db: Session, doc_id: str, policy_id: str, owner: str, action: str, principal: Principal | None, detail: str = ""
) -> None:
    db.add(
        PolicyDocumentEvent(
            id=str(uuid.uuid4()),
            doc_id=doc_id,
            policy_id=policy_id,
            owner=owner,
            action=action,
            actor=_actor(principal),
            detail=(detail or "")[:500],
        )
    )


def _effective_expiry(doc: PolicyDocument, settings_: PolicySettings | None) -> datetime | None:
    dates = [d for d in (doc.expires_at, settings_.expires_at if settings_ else None) if d is not None]
    return min(dates) if dates else None


def evaluate_document(
    db: Session, doc: PolicyDocument, user: User | None, check_readers: bool = True
) -> dict[str, Any]:
    """The registry verdict for ``doc`` and the reader ``user`` (``None`` = not signed in)."""
    row = db.get(SecurityPolicy, doc.policy_id) if _UUID.fullmatch(doc.policy_id or "") else None
    base: dict[str, Any] = {"doc_id": doc.doc_id, "policy": row.name if row else None, "document": doc.document_name}
    if row is None:
        return {
            **base,
            "state": "revoked",
            "read_only": True,
            "message": "The security policy protecting this document was deleted.",
        }
    s = PolicySettings.model_validate(json.loads(row.settings_json or "{}"))
    if doc.revoked_at is not None:
        return {
            **base,
            "state": "revoked",
            "read_only": True,
            "revoked_at": iso(doc.revoked_at),
            "message": "The owner revoked access to this document.",
        }
    expiry = _effective_expiry(doc, s)
    if expiry is not None and expiry <= utcnow():
        ro = s.expiry_action == "read_only"
        return {
            **base,
            "state": "expired",
            "read_only": ro,
            "expires_at": iso(expiry),
            "message": "This document expired"
            + (" and can only be viewed." if ro else ". Ask the sender for a current copy."),
        }
    allowed = set(s.allowed_users) | {str(r).lower() for r in (doc.recipients or [])}
    if check_readers and allowed:
        is_owner = user is not None and hmac.compare_digest(user.id.encode(), (row.owner or "").encode())
        if not is_owner:
            if user is None:
                return {
                    **base,
                    "state": "forbidden",
                    "read_only": True,
                    "message": "This document is restricted to named readers. Sign in to AM PDF Editor to open it.",
                }
            ids = {user.id.lower(), (user.email or "").strip().lower()} - {""}
            if not ids & allowed:
                return {
                    **base,
                    "state": "forbidden",
                    "read_only": True,
                    "message": "Your account is not one of the readers this document was issued to.",
                }
    return {
        **base,
        "state": "ok",
        "read_only": s.permissions.modify == "none",
        "expires_at": iso(expiry),
        "message": "",
    }


def policy_block(db: Session, path: Any) -> dict[str, Any] | None:
    """For anonymous delivery (share links): the verdict when a file's registry entry is revoked or
    expired (``None`` when it carries no marker, is unknown here, or is still valid)."""
    marker = read_policy_marker(path)
    if not marker:
        return None
    doc = db.get(PolicyDocument, marker["doc_id"])
    if doc is None:
        return None
    verdict = evaluate_document(db, doc, None, check_readers=False)
    return verdict if verdict["state"] in ("revoked", "expired") else None


class _Window:
    """Fixed-window per-IP limiter for the public status endpoint."""

    def __init__(self, limit: int, seconds: float = 60.0) -> None:
        import threading

        self.limit, self.seconds = limit, seconds
        self._lock = threading.Lock()
        self._hits: dict[str, tuple[float, int]] = {}

    def hit(self, key: str) -> bool:
        import time

        now = time.monotonic()
        with self._lock:
            start, n = self._hits.get(key, (now, 0))
            if now - start >= self.seconds:
                start, n = now, 0
            n += 1
            self._hits[key] = (start, n)
            if len(self._hits) > 20000:
                self._hits.clear()
            return n <= self.limit

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


STATUS_RATE_PER_MINUTE = 60
status_limiter = _Window(STATUS_RATE_PER_MINUTE)


def _get_registry_doc(db: Session, doc_id: str) -> PolicyDocument:
    doc = db.get(PolicyDocument, doc_id) if _DOC_ID.match(doc_id or "") else None
    if doc is None:
        raise HTTPException(
            status_code=404, detail={"code": "unknown_document", "message": "Not a document registered here"}
        )
    return doc


def _issued_by(db: Session, doc: PolicyDocument, principal: Principal) -> bool:
    """True when the signed-in caller issued ``doc`` (applied a policy shared with their org).

    The registry row belongs to the policy owner, who keeps control over every copy, but the member
    who sent the document may also revoke or restore it."""
    if principal.user is None:
        return False
    me = _actor(principal)
    if not me:
        return False
    actors = db.scalars(
        select(PolicyDocumentEvent.actor).where(
            PolicyDocumentEvent.doc_id == doc.doc_id, PolicyDocumentEvent.action == "issued"
        )
    )
    return any(hmac.compare_digest((a or "").encode(), me.encode()) for a in actors)


def _owned_registry_doc(db: Session, doc_id: str, principal: Principal) -> PolicyDocument:
    doc = _get_registry_doc(db, doc_id)
    if not hmac.compare_digest(doc.owner.encode(), principal.subject.encode()) and not _issued_by(
        db, doc, principal
    ):
        # Same answer as an unknown id: do not confirm the document exists to other people.
        raise HTTPException(
            status_code=404, detail={"code": "unknown_document", "message": "Not a document registered here"}
        )
    return doc


@router.get("/documents/{doc_id}/status")
def document_status(
    doc_id: str, request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Public (rate limited): may this reader open the document, and read-only or not?"""
    if not status_limiter.hit(client_ip(request)):
        raise HTTPException(
            status_code=429,
            detail={"code": "rate_limited", "message": "Too many checks. Try again in a minute."},
            headers={"Retry-After": "60"},
        )
    doc = _get_registry_doc(db, doc_id.lower())
    verdict = evaluate_document(db, doc, principal.user)
    doc.check_count = (doc.check_count or 0) + 1
    doc.last_checked_at = utcnow()
    if verdict["state"] != "ok":
        _doc_event(db, doc.doc_id, doc.policy_id, doc.owner, "denied", principal, verdict["state"])
    return {k: verdict.get(k) for k in ("doc_id", "state", "read_only", "message", "expires_at", "policy")}


@router.get("/documents/issued")
def documents_issued_by_me(
    limit: int = Query(default=200, ge=1, le=1000),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Documents the caller issued under policies shared with their organization (the policy owner
    also controls them; both may revoke)."""
    if principal.user is None:
        return {"documents": []}
    me = _actor(principal)
    ids = list(
        dict.fromkeys(
            db.scalars(
                select(PolicyDocumentEvent.doc_id)
                .where(PolicyDocumentEvent.action == "issued", PolicyDocumentEvent.actor == me)
                .order_by(PolicyDocumentEvent.created_at.desc())
                .limit(limit)
            )
        )
    )
    docs = [d for d in (db.get(PolicyDocument, i) for i in ids) if d is not None and d.owner != principal.subject]
    out = []
    for d in docs:
        row = db.get(SecurityPolicy, d.policy_id) if _UUID.fullmatch(d.policy_id or "") else None
        out.append({**_registry_out(db, d), "policy": row.name if row else None})
    return {"documents": out}


class RevokeIn(BaseModel):
    reason: str = Field(default="", max_length=500)


@router.post("/documents/{doc_id}/revoke")
def revoke_document(
    doc_id: str,
    body: RevokeIn | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    doc = _owned_registry_doc(db, doc_id.lower(), principal)
    if doc.revoked_at is None:
        doc.revoked_at = utcnow()
        doc.revoked_reason = (body.reason if body else "").strip()
        _doc_event(db, doc.doc_id, doc.policy_id, doc.owner, "revoked", principal, doc.revoked_reason)
    return {"document": _registry_out(db, doc)}


@router.post("/documents/{doc_id}/unrevoke")
def unrevoke_document(doc_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    doc = _owned_registry_doc(db, doc_id.lower(), principal)
    if doc.revoked_at is not None:
        doc.revoked_at = None
        doc.revoked_reason = ""
        _doc_event(db, doc.doc_id, doc.policy_id, doc.owner, "unrevoked", principal)
    return {"document": _registry_out(db, doc)}


def _registry_out(db: Session, doc: PolicyDocument) -> dict[str, Any]:
    verdict = evaluate_document(db, doc, None, check_readers=False)
    return {
        "doc_id": doc.doc_id,
        "policy_id": doc.policy_id,
        "document": doc.document_name,
        "sha256": doc.output_sha256,
        "recipients": list(doc.recipients or []),
        "expires_at": iso(doc.expires_at),
        "effective_expires_at": verdict.get("expires_at"),
        "revoked_at": iso(doc.revoked_at),
        "revoked_reason": doc.revoked_reason or "",
        "state": verdict["state"],
        "check_count": doc.check_count or 0,
        "last_checked_at": iso(doc.last_checked_at),
        "created_at": iso(doc.created_at),
    }


class AccessIn(BaseModel):
    expires_at: datetime | None = None
    allowed_users: list[str] | str | None = None
    expiry_action: ExpiryAction = "block"


# ---- duplicates of shared / built-in items ---------------------------------------------------------


class DuplicateIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)


def _free_name(db: Session, model, owner: str, wanted: str) -> str:
    taken = set(db.scalars(select(model.name).where(model.owner == owner)))
    base = wanted.strip()[:110] or "Copy"
    if base not in taken:
        return base
    for i in range(2, 1000):
        cand = f"{base} ({i})"
        if cand not in taken:
            return cand
    return f"{base} {secrets.token_hex(3)}"


@router.post("/redaction-codes/{set_id}/duplicate")
def duplicate_code_set(
    set_id: str,
    body: DuplicateIn | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    src = _get_set(db, principal.subject, set_id, principal.user)
    name = _free_name(
        db, RedactionCodeSet, principal.subject, (body.name if body and body.name else f"{src['name']} (copy)")
    )
    row = _insert_set(
        db,
        principal.subject,
        CodeSetIn(name=name, description=src.get("description") or "", codes=src["codes"]),
    )
    return {"set": _set_public(row)}


# ---- policies: single-policy routes (declared last: ``{policy_id}`` would shadow the paths above) --


@router.get("/{policy_id}")
def get_policy(policy_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return {"policy": _get_policy(db, principal.subject, policy_id).public()}


@router.get("/{policy_id}/audit")
def policy_audit(
    policy_id: str,
    limit: int = Query(default=100, ge=1, le=1000),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    policy = _get_policy(db, principal.subject, policy_id)
    rows = db.scalars(
        select(PolicyApplication)
        .where(PolicyApplication.owner == principal.subject, PolicyApplication.policy_id == policy.id)
        .order_by(PolicyApplication.created_at.desc())
        .limit(limit)
    )
    events = db.scalars(
        select(PolicyDocumentEvent)
        .where(PolicyDocumentEvent.owner == principal.subject, PolicyDocumentEvent.policy_id == policy.id)
        .order_by(PolicyDocumentEvent.created_at.desc())
        .limit(limit)
    )
    return {
        "policy": policy.name,
        "applications": [
            {"document": r.document_name, "sha256": r.output_sha256, "applied_at": iso(r.created_at)} for r in rows
        ],
        "events": [
            {"doc_id": e.doc_id, "action": e.action, "actor": e.actor, "detail": e.detail, "at": iso(e.created_at)}
            for e in events
        ],
    }


@router.put("/{policy_id}")
def update_policy(
    policy_id: str, body: PolicyIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    if policy_id in BUILTIN_POLICIES:
        raise HTTPException(status_code=400, detail="Built-in policies cannot be changed; save a copy as a new policy")
    row = _get_row(db, principal.subject, policy_id)
    current = PolicySettings.model_validate(json.loads(row.settings_json or "{}"))
    given = body.settings.model_fields_set
    if body.kind != "certificate":
        # Omitted passwords keep their stored value (the API never returns them).
        if "owner_password" not in given and row.kind != "certificate":
            body.settings.owner_password = current.owner_password
        if "user_password" not in given and row.kind != "certificate":
            body.settings.user_password = current.user_password
    elif row.kind == "certificate":
        # Recipients come back from GET without their certificates: match them up by fingerprint.
        stored = {r.get("fingerprint"): r for r in current.recipients if isinstance(r, dict)}
        if "recipients" not in given:
            body.settings.recipients = list(stored.values())
        else:
            body.settings.recipients = [
                stored.get(r.get("fingerprint"), r) if isinstance(r, dict) and not r.get("der_b64") else r
                for r in body.settings.recipients
            ]
    settings_, warnings = _normalise(body, db, principal.subject)
    row.name, row.description, row.kind = body.name.strip(), body.description.strip(), body.kind
    row.settings_json = settings_.model_dump_json(by_alias=True)
    try:
        db.flush()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A policy named {row.name!r} already exists") from e
    return {"policy": _row_policy(row).public(), "warnings": warnings}


@router.delete("/{policy_id}")
def delete_policy(policy_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if policy_id in BUILTIN_POLICIES:
        raise HTTPException(status_code=400, detail="Built-in policies cannot be deleted")
    db.delete(_get_row(db, principal.subject, policy_id))
    return {"deleted": policy_id}


@router.get("/{policy_id}/documents")
def policy_documents(
    policy_id: str,
    limit: int = Query(default=200, ge=1, le=1000),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Registry entries issued under one of the caller's AM PDF Editor-managed policies."""
    policy = _get_policy(db, principal.subject, policy_id)
    rows = db.scalars(
        select(PolicyDocument)
        .where(PolicyDocument.owner == principal.subject, PolicyDocument.policy_id == policy.id)
        .order_by(PolicyDocument.created_at.desc())
        .limit(limit)
    )
    return {"policy": policy.name, "kind": policy.kind, "documents": [_registry_out(db, d) for d in rows]}


@router.patch("/{policy_id}/access")
def update_policy_access(
    policy_id: str, body: AccessIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Expiry and allowed readers of an AM PDF Editor-managed policy (applies to documents already issued)."""
    if policy_id in BUILTIN_POLICIES:
        raise HTTPException(status_code=400, detail="Built-in policies cannot be changed")
    row = _get_row(db, principal.subject, policy_id)
    if row.kind != "folio":
        detail = "Only AM PDF Editor-managed policies have expiry and allowed readers"
        raise HTTPException(status_code=400, detail=detail)
    current = PolicySettings.model_validate(json.loads(row.settings_json or "{}"))
    given = body.model_fields_set
    try:
        if "allowed_users" in given:
            current.allowed_users = _clean_people(_split_list(body.allowed_users))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if "expires_at" in given:
        current.expires_at = to_naive_utc(body.expires_at)
    if "expiry_action" in given:
        current.expiry_action = body.expiry_action
    row.settings_json = current.model_dump_json(by_alias=True)
    row.updated_at = utcnow()
    db.flush()
    return {"policy": _row_policy(row).public()}


@router.post("/{policy_id}/duplicate")
def duplicate_policy(
    policy_id: str,
    body: DuplicateIn | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Copy a built-in, own or org-shared policy into the caller's own policies."""
    src = _get_policy(db, principal.subject, policy_id, principal.user)
    settings_ = src.settings.model_copy(deep=True)
    extra_warnings: list[str] = []
    src_row = None if src.builtin else db.get(SecurityPolicy, src.id)
    foreign = src_row is not None and not hmac.compare_digest(
        (src_row.owner or "").encode(), principal.subject.encode()
    )
    if src.kind == "folio":
        settings_.owner_password = None  # a fresh AM PDF Editor-managed password is generated
    elif foreign and (settings_.user_password or settings_.owner_password):
        # A share is use-only: never hand the sharer's stored passwords to the copy's new owner.
        settings_.user_password = None
        settings_.owner_password = None
        extra_warnings.append(
            "The shared policy's stored passwords were not copied. Set your own passwords on the copy."
        )
    name = _free_name(
        db, SecurityPolicy, principal.subject, (body.name if body and body.name else f"{src.name} (copy)")
    )
    row, warnings = _insert_policy(
        db, principal.subject, PolicyIn(name=name, description=src.description, kind=src.kind, settings=settings_)
    )
    return {"policy": _row_policy(row).public(), "warnings": [*extra_warnings, *warnings]}
