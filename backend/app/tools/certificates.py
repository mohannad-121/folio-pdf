"""Certificates: digital ID store, trusted identities and advanced certificate signing.

What lives here (Acrobat's "Certificates" tool set):

* **Digital ID store** - PKCS#12 identities kept per owner. The uploaded/generated ``.p12`` is kept
  byte-for-byte (so it stays protected by the user's own password, which is never stored) and is
  additionally encrypted at rest with Fernet under a key derived (HKDF-SHA256) from
  ``FOLIO_CERT_STORE_KEY``, or from a random key file created in the data directory (mode 0600).
* **Trusted identities** - certificates imported from PEM/DER/P7B files or lifted out of signed
  PDFs, with Acrobat's trust settings. They are the trust anchors of ``/verify``.
* **Certify / sign** - pyHanko ``PdfSigner`` incremental updates: the original bytes are never
  rewritten, so earlier signatures stay valid. Certification adds a DocMDP transform (``/Perms``,
  P=1/2/3). PAdES profiles use ``ETSI.CAdES.detached``; B-T adds a signature timestamp from a TSA,
  B-LT embeds validation data (DSS), B-LTA adds a document timestamp on top.
* **Document timestamps / LTV update** - ``PdfTimeStamper`` and DSS updates for existing signatures.
* **Verification** - per-signature trust, integrity, coverage, DocMDP compliance of later
  revisions, timestamps and LTV material, plus a revision list.
* **Revisions** - every incremental update ends with ``%%EOF``; the bytes up to the end of revision
  *n* are themselves a complete PDF, which is how a signed revision is extracted and compared.
* **Directory servers** - LDAP directories searched for other people's certificates (to encrypt for
  them or to trust them); bind passwords are encrypted with the ID store key.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as _dt
import difflib
import functools
import hashlib
import io
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Literal

import pymupdf
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import Principal, get_principal
from ..config import settings
from ..db import get_db, iso, to_naive_utc, utcnow
from ..models.certificates import DigitalId, TrustedCertificate
from ..pdfutil import file_out, open_pdf, require_pdf, with_suffix
from ..schemas import ToolResult
from ..storage import store
from .edit import R
from .sign import _pdf_box

router = APIRouter(prefix="/api/certs", tags=["certs"])
log = logging.getLogger("folio.certs")

# ---- plan gating (merged into app.plans by the router loader) -------------------------------

TOOL_TIERS: dict[str, str] = {
    "digital-ids": "pro",
    "trust-store": "pro",
    "certify-pdf": "pro",
    "sign-pro": "pro",
    "timestamp-pdf": "pro",
    "ltv-update": "pro",
    "verify-pro": "pro",
    "electronic-seal": "pro",
    "signature-revisions": "plus",
    "revision-diff": "plus",
    "revision-list": "plus",
    "cert-directories": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "digital-ids": "Digital ID store",
    "trust-store": "Trusted identities",
    "certify-pdf": "Certify PDF",
    "sign-pro": "Certificate signing (PAdES)",
    "timestamp-pdf": "Document timestamp",
    "ltv-update": "Long-term validation update",
    "verify-pro": "Advanced signature validation",
    "electronic-seal": "Electronic seal",
    "signature-revisions": "Signed revisions",
    "revision-diff": "Compare revisions",
    "revision-list": "List revisions",
    "cert-directories": "Certificate directories (LDAP)",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/certs/ids"): "digital-ids",
    ("POST", "/api/certs/ids/generate"): "digital-ids",
    ("POST", "/api/certs/ids/default"): "digital-ids",
    ("POST", "/api/certs/ids/export"): "digital-ids",
    ("POST", "/api/certs/ids/change-password"): "digital-ids",
    ("DELETE", "/api/certs/ids/{digital_id}"): "digital-ids",
    ("POST", "/api/certs/trust"): "trust-store",
    ("POST", "/api/certs/trust/update"): "trust-store",
    ("POST", "/api/certs/trust/export"): "trust-store",
    ("DELETE", "/api/certs/trust/{trust_id}"): "trust-store",
    ("POST", "/api/certs/certify"): "certify-pdf",
    ("POST", "/api/certs/sign"): "sign-pro",
    ("POST", "/api/certs/timestamp"): "timestamp-pdf",
    ("POST", "/api/certs/ltv-update"): "ltv-update",
    ("POST", "/api/certs/verify"): "verify-pro",
    ("POST", "/api/certs/seal"): "electronic-seal",
    ("POST", "/api/certs/revisions/list"): "revision-list",
    ("GET", "/api/certs/revisions/{file_id}"): "revision-list",
    ("POST", "/api/certs/revisions/extract"): "signature-revisions",
    ("POST", "/api/certs/revisions/diff"): "revision-diff",
    ("GET", "/api/certs/directories"): "cert-directories",
    ("POST", "/api/certs/directories"): "cert-directories",
    ("DELETE", "/api/certs/directories/{directory_id}"): "cert-directories",
    ("POST", "/api/certs/directories/{directory_id}/search"): "cert-directories",
    ("POST", "/api/certs/directories/{directory_id}/import"): "cert-directories",
}
MULTI_INPUT_TOOLS: set[str] = {"electronic-seal"}
NON_TASK_TOOLS: set[str] = {
    "digital-ids", "trust-store", "verify-pro", "revision-diff", "revision-list", "cert-directories",
}  # fmt: skip
FEATURES: dict[str, list[str]] = {
    "pro": [
        "Digital ID store, trusted identities, certified PDFs (DocMDP), PAdES B-T/LT/LTA signatures, "
        "document timestamps and electronic seals",
        "LDAP directory servers: find colleagues' certificates for encryption and trust",
    ],
}


class CertSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    cert_store_key: str = ""  # secret the ID store encryption key is derived from
    tsa_url: str = ""  # default RFC 3161 timestamp authority
    # Allow TSA / OCSP / CRL / AIA requests to private, loopback and link-local addresses
    # (an internal timestamp authority or CA). Off by default: those URLs come from users and
    # from user-supplied certificates, so they must not reach the server's own network.
    cert_allow_private_urls: bool = False
    signature_font: str = ""  # TrueType/OpenType font for signature appearances (default: bundled Noto)


cert_settings = CertSettings()

MIN_ID_PASSWORD = 6
ADOBE_PDF_SIGNING_EKU = "1.2.840.113583.1.1.5"  # "Adobe Authentic Documents Trust" document signing

DOCMDP_LEVELS: dict[str, int] = {"no-changes": 1, "form-fill": 2, "form-fill-and-annotations": 3}
DOCMDP_NAMES: dict[int, str] = {v: k for k, v in DOCMDP_LEVELS.items()}

Profile = Literal["adbe", "pades-b", "pades-t", "pades-lt", "pades-lta"]
KeyKind = Literal["rsa-2048", "rsa-3072", "ec-p256"]
MdAlgo = Literal["sha256", "sha384", "sha512"]


# ---- at-rest encryption of the ID store --------------------------------------------------------


class _Vault:
    """Fernet key for the digital ID store, derived from the env secret or a local key file."""

    def __init__(self) -> None:
        self._cache: tuple[str, Any, str] | None = None  # (source secret hash, fernet, key id)

    def _secret(self) -> tuple[bytes, str]:
        if cert_settings.cert_store_key:
            return cert_settings.cert_store_key.encode("utf-8"), "env"
        path = Path(settings.data_dir) / ".cert-store.key"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return path.read_bytes().strip(), "file"
        with os.fdopen(fd, "wb") as f:
            f.write(base64.urlsafe_b64encode(os.urandom(32)))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return path.read_bytes().strip(), "file"

    def fernet(self) -> tuple[Any, str]:
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        secret, _ = self._secret()
        tag = hashlib.sha256(secret).hexdigest()
        if self._cache and self._cache[0] == tag:
            return self._cache[1], self._cache[2]
        raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"folio-cert-store", info=b"fernet-v1").derive(secret)
        f = Fernet(base64.urlsafe_b64encode(raw))
        key_id = hashlib.sha256(raw).hexdigest()[:16]
        self._cache = (tag, f, key_id)
        return f, key_id

    def source(self) -> str:
        return "env" if cert_settings.cert_store_key else "file"

    def durability_warning(self) -> str | None:
        """Warn when stored IDs could outlive the key file (rows in a shared or remote database)."""
        if self.source() == "env":
            return None
        url = settings.resolved_database_url()
        if url.startswith("sqlite") and ":memory:" not in url:
            return None
        return (
            "FOLIO_CERT_STORE_KEY is not set, so stored digital IDs are encrypted with a key file in the data "
            f"directory ({Path(settings.data_dir) / '.cert-store.key'}) while the database is remote. Another "
            "instance, or a redeploy with a fresh data directory, cannot decrypt them. Set FOLIO_CERT_STORE_KEY "
            "to the same secret on every instance."
        )

    def encrypt(self, data: bytes) -> tuple[bytes, str]:
        f, key_id = self.fernet()
        return f.encrypt(data), key_id

    def decrypt(self, token: bytes, key_id: str) -> bytes:
        from cryptography.fernet import InvalidToken

        f, current = self.fernet()
        if key_id != current:
            if self.source() == "env":
                why = "FOLIO_CERT_STORE_KEY has changed since it was stored. Restore the previous value"
            else:
                why = (
                    "it was stored with a different key file (data_dir/.cert-store.key was replaced, or this is "
                    "another instance). Restore the original key file, or set FOLIO_CERT_STORE_KEY on every "
                    "instance"
                )
            raise HTTPException(
                status_code=409,
                detail=f"This digital ID cannot be decrypted: {why}; or delete it and import the .p12 again.",
            )
        try:
            return f.decrypt(token)
        except InvalidToken as e:
            raise HTTPException(status_code=409, detail="The stored digital ID could not be decrypted") from e


vault = _Vault()
if (_store_warning := vault.durability_warning()) is not None:
    log.warning(_store_warning)


# ---- certificate helpers -------------------------------------------------------------------------


def _fingerprint(cert) -> str:
    from cryptography.hazmat.primitives import hashes

    return cert.fingerprint(hashes.SHA256()).hex(":").upper()


def _attr(name, oid) -> str | None:
    try:
        vals = name.get_attributes_for_oid(oid)
    except Exception:  # noqa: BLE001
        return None
    return str(vals[0].value) if vals else None


def _key_type(public_key) -> str:
    from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519, rsa

    if isinstance(public_key, rsa.RSAPublicKey):
        return f"RSA {public_key.key_size}"
    if isinstance(public_key, ec.EllipticCurvePublicKey):
        return f"EC {public_key.curve.name}"
    if isinstance(public_key, ed25519.Ed25519PublicKey):
        return "Ed25519"
    if isinstance(public_key, ed448.Ed448PublicKey):
        return "Ed448"
    return type(public_key).__name__


def _key_usage(cert) -> list[str]:
    from cryptography import x509

    out: list[str] = []
    try:
        ku = cert.extensions.get_extension_for_class(x509.KeyUsage).value
        for attr in (
            "digital_signature",
            "content_commitment",
            "key_encipherment",
            "data_encipherment",
            "key_agreement",
            "key_cert_sign",
            "crl_sign",
        ):
            if getattr(ku, attr):
                out.append("non_repudiation" if attr == "content_commitment" else attr)
    except x509.ExtensionNotFound:
        pass
    try:
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        for oid in eku:
            name = getattr(oid, "_name", None)
            if oid.dotted_string == ADOBE_PDF_SIGNING_EKU:
                name = "adobe_document_signing"
            out.append(name if name and name != "Unknown OID" else oid.dotted_string)
    except x509.ExtensionNotFound:
        pass
    return out


def _is_ca(cert) -> bool:
    from cryptography import x509

    try:
        return bool(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:
        return False


def cert_info(cert) -> dict[str, Any]:
    """Human-oriented summary of a ``cryptography`` certificate."""
    from cryptography.x509.oid import NameOID

    now = _dt.datetime.now(_dt.UTC)
    return {
        "subject": cert.subject.rfc4514_string(),
        "common_name": _attr(cert.subject, NameOID.COMMON_NAME),
        "organization": _attr(cert.subject, NameOID.ORGANIZATION_NAME),
        "email": _attr(cert.subject, NameOID.EMAIL_ADDRESS),
        "issuer": cert.issuer.rfc4514_string(),
        "serial": format(cert.serial_number, "x"),
        "not_before": cert.not_valid_before_utc.isoformat(),
        "not_after": cert.not_valid_after_utc.isoformat(),
        "expired": cert.not_valid_after_utc < now,
        "key_type": _key_type(cert.public_key()),
        "key_usage": _key_usage(cert),
        "fingerprint": _fingerprint(cert),
        "self_signed": cert.subject == cert.issuer,
        "is_ca": _is_ca(cert),
    }


def _pem(cert) -> str:
    from cryptography.hazmat.primitives import serialization

    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def parse_p12(data: bytes, password: str | None):
    """Open a PKCS#12 blob: (private key, certificate, extra certificates)."""
    from cryptography.hazmat.primitives.serialization import pkcs12

    pw = password.encode("utf-8") if password else None
    try:
        key, cert, cas = pkcs12.load_key_and_certificates(data, pw)
    except ValueError as e:
        msg = str(e)
        hint = "wrong password" if "password" in msg.lower() or "mac" in msg.lower() else "not a valid .p12/.pfx file"
        raise HTTPException(status_code=400, detail=f"Could not open the digital ID ({hint})") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Could not open the digital ID: {e}") from e
    if key is None or cert is None:
        raise HTTPException(status_code=400, detail="The PKCS#12 file has no private key or no certificate")
    return key, cert, list(cas or [])


def load_certificates(data: bytes) -> list:
    """Parse PEM (one or many), DER, or PKCS#7 (.p7b/.p7c, PEM or DER) certificates."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import pkcs7

    certs: list = []
    text = data.lstrip()
    if text.startswith(b"-----BEGIN"):
        if b"BEGIN PKCS7" in data:
            try:
                certs.extend(pkcs7.load_pem_pkcs7_certificates(data))
            except Exception:  # noqa: BLE001
                pass
        if b"BEGIN CERTIFICATE" in data or b"BEGIN TRUSTED CERTIFICATE" in data:
            try:
                certs.extend(x509.load_pem_x509_certificates(data))
            except Exception:  # noqa: BLE001
                pass
    else:
        for loader in (x509.load_der_x509_certificate, pkcs7.load_der_pkcs7_certificates):
            try:
                res = loader(data)
            except Exception:  # noqa: BLE001
                continue
            certs.extend(res if isinstance(res, list) else [res])
            break
    if not certs:
        raise HTTPException(status_code=400, detail="No certificate found (expected PEM, DER/.cer or PKCS#7/.p7b)")
    return certs


def _to_asn1(cert):
    from asn1crypto import x509 as ax509
    from cryptography.hazmat.primitives import serialization

    return ax509.Certificate.load(cert.public_bytes(serialization.Encoding.DER))


def _from_asn1(acert):
    from cryptography import x509

    return x509.load_der_x509_certificate(acert.dump())


def _new_key(kind: str):
    from cryptography.hazmat.primitives.asymmetric import ec, rsa

    if kind == "ec-p256":
        return ec.generate_private_key(ec.SECP256R1())
    return rsa.generate_private_key(public_exponent=65537, key_size=3072 if kind == "rsa-3072" else 2048)


# ---- signer construction -----------------------------------------------------------------------


class LoadedId:
    """A usable signing identity (pyHanko signer + its chain as ``cryptography`` objects)."""

    def __init__(self, key, cert, cas: list, label: str, row: DigitalId | None = None) -> None:
        from asn1crypto import keys as akeys
        from cryptography.hazmat.primitives import serialization
        from pyhanko.sign import signers
        from pyhanko_certvalidator.registry import SimpleCertificateStore

        self.cert = cert
        self.cas = cas
        self.label = label
        self.row = row
        der = key.private_bytes(
            serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        self.signer = signers.SimpleSigner(
            signing_cert=_to_asn1(cert),
            signing_key=akeys.PrivateKeyInfo.load(der),
            cert_registry=SimpleCertificateStore.from_certs([_to_asn1(c) for c in cas]),
        )

    @property
    def common_name(self) -> str:
        from cryptography.x509.oid import NameOID

        return _attr(self.cert.subject, NameOID.COMMON_NAME) or self.cert.subject.rfc4514_string()


def _owner_id(db: Session, owner: str, ident: str | None) -> DigitalId:
    if not ident or ident == "default":
        row = db.scalar(select(DigitalId).where(DigitalId.owner == owner, DigitalId.is_default.is_(True)))
        if row is None:
            row = db.scalar(select(DigitalId).where(DigitalId.owner == owner).order_by(DigitalId.created_at))
        if row is None:
            raise HTTPException(
                status_code=400, detail="No digital ID: pass p12_file_id, or add one to your digital ID store first"
            )
        return row
    row = db.get(DigitalId, ident)
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail="Digital ID not found")
    return row


def load_identity(
    db: Session, owner: str, ident: str | None, password: str | None, p12_file_id: str | None
) -> LoadedId:
    """Resolve the signer from an uploaded .p12 or the owner's ID store (``ident`` or the default)."""
    if p12_file_id:
        data = store.path(p12_file_id).read_bytes()
        key, cert, cas = parse_p12(data, password)
        return LoadedId(key, cert, cas, store.get(p12_file_id).name)
    row = _owner_id(db, owner, ident)
    data = vault.decrypt(row.p12_enc, row.key_id)
    key, cert, cas = parse_p12(data, password)
    row.last_used_at = utcnow()
    return LoadedId(key, cert, cas, row.name, row)


def trust_rows(db: Session, owner: str) -> list[TrustedCertificate]:
    return list(db.scalars(select(TrustedCertificate).where(TrustedCertificate.owner == owner)))


# ---- request models ---------------------------------------------------------------------------


def _blank_to_none(v):
    return None if isinstance(v, str) and not v.strip() else v


def _parse_rect(v):
    v = _blank_to_none(v)
    if v is None:
        return None
    if isinstance(v, str):
        parts = [p for p in re.split(r"[\s,;]+", v.strip()) if p]
        try:
            v = [float(p) for p in parts]
        except ValueError as e:
            raise ValueError("rect must be four numbers: x0,y0,x1,y1") from e
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        raise ValueError("rect must be four numbers: x0,y0,x1,y1")
    x0, y0, x1, y1 = (float(c) for c in v)
    if x1 - x0 < 4 or y1 - y0 < 4:
        raise ValueError("rect must be at least 4pt wide and tall (x0,y0,x1,y1 in points, top-left origin)")
    return (x0, y0, x1, y1)


class Appearance(BaseModel):
    """What the visible signature box shows (Acrobat's "Configure signature appearance")."""

    show_name: bool = True
    show_date: bool = True
    show_reason: bool = True
    show_location: bool = True
    show_distinguished_name: bool = False
    show_logo: bool = True
    logo_file_id: str | None = None
    text_lines: list[str] = Field(default_factory=list)

    @field_validator("text_lines", mode="before")
    @classmethod
    def _lines(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [ln for ln in v.splitlines() if ln.strip()]
        return v


_APPEARANCE_KEYS = (
    "show_name",
    "show_date",
    "show_reason",
    "show_location",
    "show_distinguished_name",
    "show_logo",
    "logo_file_id",
    "image_file_id",
    "text_lines",
)


class TrustFlags(BaseModel):
    signatures: bool = True
    certified_documents: bool = False
    dynamic_content: bool = False
    javascript: bool = False


class SigningOptions(BaseModel):
    """Options shared by certify, sign and seal."""

    file_password: str | None = None  # password of an encrypted input PDF
    id: str | None = None  # stored digital ID ("default"/empty -> the default ID)
    password: str | None = None  # password of the digital ID (never stored)
    p12_file_id: str | None = None  # alternatively an uploaded .p12/.pfx
    visible: bool = True
    page: int = -1  # 1-based; 0 or negative -> last page
    rect: tuple[float, float, float, float] | None = None  # top-left origin, points
    reason: str | None = None
    location: str | None = None
    contact: str | None = None
    appearance: Appearance = Field(default_factory=Appearance)
    timestamp_url: str | None = None  # None -> FOLIO_TSA_URL; "none" -> no timestamp
    tsa_username: str | None = None
    tsa_password: str | None = None
    ltv: bool = False
    profile: Profile = "pades-b"
    md_algorithm: MdAlgo = "sha256"
    field_name: str | None = None
    # certify only: empty signature fields to create for later signers (names, comma separated)
    add_signature_fields: list[str] = Field(default_factory=list)

    @field_validator("add_signature_fields", mode="before")
    @classmethod
    def _names(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            v = re.split(r"[,;\n]+", v)
        names = [str(p).strip() for p in v if str(p).strip()]
        for n in names:
            if not re.fullmatch(r"[\w -]{1,60}", n):
                raise ValueError(f"invalid signature field name {n!r} (letters, digits, space, - and _)")
        if len(set(names)) != len(names):
            raise ValueError("add_signature_fields contains duplicate names")
        if len(names) > 12:
            raise ValueError("at most 12 prepared signature fields")
        return names

    @model_validator(mode="before")
    @classmethod
    def _lift_flat(cls, data):
        """Accept appearance keys at the top level too (the generic tool form is flat)."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        app = dict(data.get("appearance") or {})
        for k in _APPEARANCE_KEYS:
            if k in data:
                val = data.pop(k)
                app.setdefault("logo_file_id" if k == "image_file_id" else k, val)
        data["appearance"] = app
        return data

    @field_validator("rect", mode="before")
    @classmethod
    def _rect(cls, v):
        return _parse_rect(v)

    @field_validator(
        "id", "p12_file_id", "reason", "location", "contact", "timestamp_url", "field_name", "file_password",
        mode="before",
    )
    @classmethod
    def _blank(cls, v):
        return _blank_to_none(v)


class CertifyRequest(SigningOptions):
    file_id: str
    level: Literal["no-changes", "form-fill", "form-fill-and-annotations"] = "form-fill"


class SignRequest(SigningOptions):
    file_id: str


class SealRequest(SigningOptions):
    file_id: str | None = None
    file_ids: list[str] = Field(default_factory=list)
    reason: str | None = "Electronic seal"

    def ids(self) -> list[str]:
        ids = list(self.file_ids)
        if self.file_id and self.file_id not in ids:
            ids.insert(0, self.file_id)
        if not ids:
            raise HTTPException(status_code=400, detail="Provide file_ids (the PDFs to seal)")
        return ids


# ---- signing core -----------------------------------------------------------------------------


def _resolve_tsa(url: str | None) -> str | None:
    if url is None:
        url = cert_settings.tsa_url or None
    if url is None or url.strip().lower() in ("", "none", "off", "false", "no"):
        return None
    url = url.strip()
    if not re.match(r"^https?://[^\s/]+", url, re.I):
        raise HTTPException(status_code=400, detail="timestamp_url must be an http(s) URL of an RFC 3161 TSA")
    _check_public_url(url)
    return url


# ---- outbound network guard (TSA, OCSP, CRL, AIA) -------------------------------------------------


def _is_public_ip(ip: str) -> bool:
    from ..routers.files import is_public_address

    return is_public_address(ip)


def _check_public_url(url: str) -> None:
    """Reject a TSA URL whose host is (or resolves to) a private, loopback or link-local address."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit

    if cert_settings.cert_allow_private_urls:
        return
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").strip("[]")
        port = parts.port
    except ValueError as e:
        raise HTTPException(status_code=400, detail="Invalid timestamp authority URL") from e
    if not host or parts.username or parts.password:
        raise HTTPException(status_code=400, detail="Invalid timestamp authority URL (no credentials in the URL)")
    try:
        ipaddress.ip_address(host)
        ips = [host]
    except ValueError:
        if host.lower() == "localhost" or host.lower().endswith((".localhost", ".local", ".internal")):
            ips = ["127.0.0.1"]
        else:
            try:
                ips = sorted({str(i[4][0]) for i in socket.getaddrinfo(host, port or 80, type=socket.SOCK_STREAM)})
            except OSError as e:
                raise HTTPException(status_code=400, detail=f"Could not resolve the timestamp authority {host}") from e
    if not ips or not all(_is_public_ip(ip.split("%")[0]) for ip in ips):
        raise HTTPException(
            status_code=400,
            detail="The timestamp authority URL points to a private or local address. An administrator can "
            "allow internal TSAs with FOLIO_CERT_ALLOW_PRIVATE_URLS=true.",
        )


def _guarded_session():
    """aiohttp session whose connector refuses to connect to non-public addresses.

    The check runs on the resolved addresses (and on IP literals), so a public host name that resolves to
    an internal address, or an OCSP/CRL/AIA URL embedded in an uploaded certificate, is blocked too.
    """
    import ssl

    import aiohttp
    import certifi

    class GuardedConnector(aiohttp.TCPConnector):
        async def _resolve_host(self, host, port, traces=None):  # type: ignore[override]
            results = await super()._resolve_host(host, port, traces)
            if cert_settings.cert_allow_private_urls:
                return results
            allowed = [r for r in results if _is_public_ip(str(r["host"]).split("%")[0])]
            if not allowed:
                raise aiohttp.InvalidUrlClientError(host, "resolves to a private or local address (blocked)")
            return allowed

    ctx = ssl.create_default_context(cafile=certifi.where())
    return aiohttp.ClientSession(connector=GuardedConnector(ssl=ctx))


def _guarded_lazy_session():
    from pyhanko_certvalidator.fetchers.aiohttp_fetchers.util import LazySession

    class GuardedLazySession(LazySession):
        def get_session(self):
            if self._session is None:
                self._session = _guarded_session()
            return self._session

    return GuardedLazySession()


def _fetcher_backend():
    """Fetcher backend for OCSP/CRL/AIA lookups, owned (and closed) by the validation context."""
    from pyhanko_certvalidator.fetchers.aiohttp_fetchers import AIOHttpFetcherBackend
    from pyhanko_certvalidator.fetchers.api import OwnedFetcherBackend

    return OwnedFetcherBackend(AIOHttpFetcherBackend(session=_guarded_lazy_session()))


def _timestamper(url: str, username: str | None, password: str | None):
    from contextlib import asynccontextmanager

    from pyhanko.sign import timestamps

    class GuardedTimeStamper(timestamps.HTTPTimeStamper):
        @asynccontextmanager
        async def _acquire_session(self):
            lazy = _guarded_lazy_session()  # one session per request: each call runs its own event loop
            try:
                yield lazy.get_session()
            finally:
                await lazy.close()

    auth = (username, password or "") if username else None
    return GuardedTimeStamper(url, timeout=15, auth=auth)


def _is_tsa_error(e: BaseException) -> bool:
    from pyhanko.sign.timestamps import TimestampRequestError

    seen: set[int] = set()
    cur: BaseException | None = e
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, TimestampRequestError) or "aiohttp" in type(cur).__module__:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


_PUBLIC_ROOTS: list | None = None


def public_roots() -> list:
    """Public root CAs (certifi's Mozilla bundle, as asn1crypto certs) used to anchor TSA chains.

    Timestamp authorities chain to public roots (DigiCert, Sectigo, GlobalSign ...), which a
    user's own trust store rarely contains; without them B-LT/B-LTA validation data cannot be built.
    """
    global _PUBLIC_ROOTS
    if _PUBLIC_ROOTS is None:
        roots: list = []
        try:
            import certifi
            from asn1crypto import pem
            from asn1crypto import x509 as ax509

            for _type, _hdr, der in pem.unarmor(Path(certifi.where()).read_bytes(), multiple=True):
                try:
                    roots.append(ax509.Certificate.load(der))
                except Exception:  # noqa: BLE001
                    continue
        except Exception as e:  # noqa: BLE001
            log.info("public root bundle unavailable: %s", e)
        _PUBLIC_ROOTS = roots
    return _PUBLIC_ROOTS


def _validation_context(roots: list, others: list, fetch: bool, public: bool = False):
    from pyhanko_certvalidator import ValidationContext

    return ValidationContext(
        trust_roots=[_to_asn1(c) for c in roots] + (public_roots() if public else []),
        other_certs=[_to_asn1(c) for c in others],
        allow_fetching=fetch,
        revocation_mode="soft-fail",
        fetcher_backend=_fetcher_backend() if fetch else None,
    )


def _ltv_roots(ident: LoadedId, trusted: list[TrustedCertificate]) -> list:
    """Anchors for embedding validation data: the ID's own root(s) plus the trust store."""
    from cryptography import x509

    roots = [c for c in [ident.cert, *ident.cas] if c.subject == c.issuer]
    for t in trusted:
        try:
            roots.append(x509.load_der_x509_certificate(t.cert_der))
        except Exception:  # noqa: BLE001
            continue
    return roots


def _direct_encrypt_dict(src: bytes) -> bool:
    """True when the trailer's ``/Encrypt`` is a direct dictionary (PyMuPDF writes it that way).

    An incremental update must reference the same encryption dictionary as the original, so it has
    to be an indirect object; pyHanko cannot append to such a file as it is.
    """
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.reader import PdfFileReader

    try:
        raw = PdfFileReader(io.BytesIO(src), strict=False).trailer.raw_get("/Encrypt")
    except Exception:  # noqa: BLE001
        return False
    return raw is not None and not isinstance(raw, generic.IndirectObject)


def normalize_encryption(src: bytes, file_password: str | None) -> tuple[bytes, bool]:
    """Re-save an unsigned PDF whose ``/Encrypt`` is direct so it can be signed incrementally.

    qpdf (pikepdf) keeps the original security handler, keys, permissions and owner password
    (``encryption=True``) and writes ``/Encrypt`` as an indirect object. Pages and content are
    copied unchanged; only the file structure is rewritten, which is safe because no signature
    covers those bytes yet. A file that already carries signatures is refused instead.
    """
    import pikepdf

    if not _direct_encrypt_dict(src):
        return src, False
    try:
        with pikepdf.open(io.BytesIO(src), password=file_password or "") as pdf:
            has_sigs = any(
                str(f.get("/FT")) == "/Sig" and f.get("/V") is not None
                for f in (pdf.Root.get("/AcroForm", {}).get("/Fields", []) if "/AcroForm" in pdf.Root else [])
            )
            if has_sigs:
                raise HTTPException(
                    status_code=400,
                    detail="This encrypted PDF stores its encryption dictionary inline and is already signed, so "
                    "it cannot be signed again without invalidating the existing signatures.",
                )
            out = io.BytesIO()
            pdf.save(out, encryption=True)
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected (pass file_password)") from e
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Cannot prepare the encrypted PDF for signing: {e}") from e
    return out.getvalue(), True


def _open_writer(src: bytes, file_password: str | None):
    """Incremental writer over the original bytes (authenticating encrypted files in place)."""
    from pyhanko.pdf_utils.crypt import AuthStatus
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

    try:
        w = IncrementalPdfFileWriter(io.BytesIO(src), strict=False)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Cannot open PDF for signing: {e}") from e
    if w.prev.encrypted:
        res = w.prev.decrypt((file_password or "").encode("utf-8"))
        if res.status == AuthStatus.FAILED:
            raise HTTPException(status_code=401, detail="PDF is password protected (pass file_password)")
        try:
            w.encrypt((file_password or "").encode("utf-8"))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"Cannot sign this encrypted PDF: {e}") from e
    return w


def _certification_level(reader) -> int | None:
    from pyhanko.sign.validation import read_certification_data

    try:
        info = read_certification_data(reader)
    except Exception:  # noqa: BLE001
        return None
    return int(info.permission.value) if info is not None else None


def _sig_fields(reader) -> dict[str, bool]:
    """Signature field name -> filled?"""
    from pyhanko.sign import fields

    out: dict[str, bool] = {}
    try:
        for name, value, _ref in fields.enumerate_sig_fields(reader):
            out[name] = value is not None
    except Exception:  # noqa: BLE001
        pass
    return out


_FONT_CMAPS: dict[str, set[int] | None] = {}


def _font_candidates() -> list[Path]:
    """Embeddable fonts for signature text, best looking first.

    1. ``FOLIO_SIGNATURE_FONT``; 2. Noto Sans (shipped with ocrmypdf: Latin, Greek, Cyrillic);
    3. common system fonts (Arabic, Hebrew, Thai, Indic ...); 4. PyMuPDF's built-in Droid Sans
    Fallback (CJK plus Latin), written once to the data directory.
    """
    import importlib.util

    out: list[Path] = []
    if cert_settings.signature_font:
        out.append(Path(cert_settings.signature_font))
    try:
        spec = importlib.util.find_spec("ocrmypdf")
        for loc in (spec.submodule_search_locations or []) if spec else []:
            out.append(Path(loc) / "data" / "NotoSans-Regular.ttf")
    except Exception:  # noqa: BLE001
        pass
    win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for p in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansHebrew-Regular.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        str(win / "arial.ttf"),
        str(win / "segoeui.ttf"),
        str(win / "tahoma.ttf"),
    ):
        out.append(Path(p))
    cjk = Path(settings.data_dir) / "fonts" / "droid-sans-fallback.ttf"
    if not cjk.exists():
        try:
            cjk.parent.mkdir(parents=True, exist_ok=True)
            from fontTools.ttLib import TTFont

            tmp = cjk.with_suffix(".tmp")
            font = TTFont(io.BytesIO(pymupdf.Font("cjk").buffer))
            # the built-in copy has no PostScript name (nameID 6), which PDF font embedding needs
            if not any(n.nameID == 6 for n in font["name"].names):
                font["name"].setName("DroidSansFallback", 6, 3, 1, 0x409)
                font["name"].setName("DroidSansFallback", 6, 1, 0, 0)
            font.save(str(tmp))
            font.close()
            os.replace(tmp, cjk)
        except Exception as e:  # noqa: BLE001
            log.info("built-in CJK font unavailable: %s", e)
    out.append(cjk)
    return out


def _font_cmap(path: Path) -> set[int] | None:
    key = str(path)
    if key not in _FONT_CMAPS:
        cmap: set[int] | None = None
        try:
            if path.is_file():
                from fontTools.ttLib import TTFont

                with TTFont(str(path), lazy=True, fontNumber=0) as f:
                    has_ps_name = any(n.nameID == 6 for n in f["name"].names)
                    if ("glyf" in f or "CFF " in f) and has_ps_name:
                        cmap = set(f.getBestCmap() or {})
        except Exception:  # noqa: BLE001
            cmap = None
        _FONT_CMAPS[key] = cmap
    return _FONT_CMAPS[key]


def pick_signature_font(text: str) -> tuple[Path | None, set[str]]:
    """The first candidate font that covers every character of ``text`` (else the best coverage).

    Returns the font path and the characters it cannot draw.
    """
    needed = {ch for ch in text if not ch.isspace() and ord(ch) >= 32}
    best: tuple[int, Path | None, set[str]] = (-1, None, needed)
    for path in _font_candidates():
        cmap = _font_cmap(path)
        if not cmap:
            continue
        missing = {ch for ch in needed if ord(ch) not in cmap}
        if not missing:
            return path, set()
        score = len(needed) - len(missing)
        if score > best[0]:
            best = (score, path, missing)
    return best[1], best[2]


@functools.lru_cache(maxsize=1)
def _rotated_style_class():
    """TextStampStyle that draws upright on pages with ``/Rotate``.

    pyHanko lays the appearance out in the widget's unrotated rectangle. On a page rotated by 90 or
    270 degrees that box is "on its side" for the reader. The stamp is therefore laid out in the box
    as displayed (width and height swapped) and the form XObject gets a ``/Matrix`` rotating it by the
    page rotation; a viewer maps the transformed BBox onto the widget rectangle (ISO 32000 12.5.5).
    """
    from dataclasses import dataclass

    from pyhanko import stamp as hstamp
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.layout import BoxConstraints

    matrices = {90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}

    class RotatedTextStamp(hstamp.TextStamp):
        def as_form_xobject(self):
            xobj = super().as_form_xobject()
            rot = getattr(self.style, "page_rotation", 0)
            if rot in matrices:
                a, b, c, d = matrices[rot]
                xobj["/Matrix"] = generic.ArrayObject(
                    [generic.NumberObject(v) for v in (a, b, c, d)] + [generic.NumberObject(0)] * 2
                )
            return xobj

    @dataclass(frozen=True)
    class RotatingTextStampStyle(hstamp.TextStampStyle):
        page_rotation: int = 0

        def create_stamp(self, writer, box, text_params):
            if self.page_rotation in (90, 270) and box.width_defined and box.height_defined:
                box = BoxConstraints(width=box.height, height=box.width)
            return RotatedTextStamp(writer=writer, style=self, box=box, text_params=text_params)

    return RotatingTextStampStyle


def _stamp_style(opts: SigningOptions, ident: LoadedId, heading: str, warnings: list[str], rotation: int = 0):
    from pyhanko.pdf_utils import images
    from pyhanko.pdf_utils.font.opentype import GlyphAccumulatorFactory
    from pyhanko.pdf_utils.text import TextBoxStyle

    a = opts.appearance

    def esc(s: str) -> str:
        return s.replace("%", "%%")

    lines: list[str] = []
    if a.show_name:
        lines.append(f"{heading} %(signer)s")
    if a.show_distinguished_name:
        lines.append("DN: " + esc(ident.cert.subject.rfc4514_string()))
    if a.show_date:
        lines.append("Date: %(ts)s")
    if a.show_reason and opts.reason:
        lines.append("Reason: " + esc(opts.reason))
    if a.show_location and opts.location:
        lines.append("Location: " + esc(opts.location))
    lines.extend(esc(ln) for ln in a.text_lines)
    background = None
    if a.show_logo and a.logo_file_id:
        from PIL import Image

        try:
            img = Image.open(store.path(a.logo_file_id))
            img.load()
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGBA")
                flat = Image.new("RGB", img.size, (255, 255, 255))
                flat.paste(img, mask=img.getchannel("A"))
                img = flat
            background = images.PdfImage(img)
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            warnings.append(f"logo ignored: {type(e).__name__}: {e}")
    stamp_text = "\n".join(lines)
    # the signer name is interpolated later: check the font against it too
    probe = stamp_text.replace("%(signer)s", ident.common_name) + "0123456789.:+-"
    font_path, missing = pick_signature_font(probe)
    text_box = TextBoxStyle()
    if font_path is not None:
        text_box = TextBoxStyle(font=GlyphAccumulatorFactory(str(font_path)))
        if missing:
            warnings.append(
                "no available font can draw these characters in the signature appearance: "
                + "".join(sorted(missing))[:40]
                + " (set FOLIO_SIGNATURE_FONT to a font that covers them)"
            )
    else:
        warnings.append("no TrueType font found for the signature appearance; non-Latin text may not display")
    return _rotated_style_class()(
        stamp_text=stamp_text,
        text_box_style=text_box,
        border_width=1,
        background=background,
        background_opacity=0.35,
        timestamp_format="%Y.%m.%d %H:%M:%S %z",
        page_rotation=rotation % 360,
    )


def _extra_field_boxes(
    doc, page_idx: int, avoid, names: list[str]
) -> list[tuple[str, int, tuple[float, float, float, float]]]:
    """Place empty signature fields (180x50pt) in rows from the bottom-left of the page, skipping
    the certification box. Returns (name, page index, PDF box) for pyHanko."""
    page = doc[page_idx]
    pr = page.rect
    w, h, gap, margin = 180.0, 50.0, 12.0, 36.0
    out = []
    x, y1 = margin, pr.height - margin
    for name in names:
        for _ in range(200):
            if x + w > pr.width - margin + 0.1:
                x, y1 = margin, y1 - h - gap
            if y1 - h < margin:
                raise HTTPException(status_code=400, detail="Not enough room on the page for the signature fields")
            r = pymupdf.Rect(x, y1 - h, x + w, y1)
            if avoid is not None and r.intersects(avoid):
                x += w + gap
                continue
            break
        out.append((name, page_idx, _pdf_box(page, r)))
        x += w + gap
    return out


def _docmdp_decision(sig, docmdp=None) -> tuple[bool | None, str | None]:
    """pyHanko's DocMDP verdict on the revisions after ``sig`` (same rule as its validator)."""
    from pyhanko.sign.diff_analysis import DEFAULT_DIFF_POLICY, DiffResult, ModificationLevel
    from pyhanko.sign.validation.status import SignatureCoverageLevel

    try:
        if sig.coverage is None:
            sig.coverage = sig.evaluate_signature_coverage()
        if sig.coverage == SignatureCoverageLevel.ENTIRE_FILE:
            return True, None
        if sig.coverage != SignatureCoverageLevel.ENTIRE_REVISION:
            return False, "nonstandard signature coverage"
        res = sig.evaluate_modifications(DEFAULT_DIFF_POLICY)
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"
    level = docmdp if docmdp is not None else sig.docmdp_level
    if not isinstance(res, DiffResult):
        return False, str(res)
    lvl = res.modification_level
    if lvl == ModificationLevel.OTHER:
        return False, "changes not permitted by any modification policy"
    if level is not None and lvl.value > level.value:
        return False, f"{lvl.name.lower()} changes exceed the permitted level"
    return True, None


def docmdp_checks(data: bytes, password: str | None) -> list[dict[str, Any]]:
    """DocMDP verdict for every signature in ``data``."""
    reader = _reader_for(data, password)
    out = []
    for sig in reader.embedded_signatures:
        if sig.sig_object_type == "/DocTimeStamp":
            continue
        kind = "certification" if _is_certification(sig.sig_object) else "approval"
        allowed, reason = _docmdp_decision(sig)
        out.append({"field": sig.field_name, "kind": kind, "allowed": allowed, "reason": reason})
    return out


MAX_REVISION_CHECKS = 40


def per_revision_modifications(
    data: bytes, password: str | None, revs: list[dict[str, Any]], field: str, signed_index: int, budget: list[int]
) -> list[dict[str, Any]]:
    """For each revision after the signed one: is the file up to that revision still within DocMDP?

    The diff policy is run on the file truncated after each later revision, so the first revision
    that introduces a disallowed change is pinpointed; revisions after it are reported with
    ``allowed: None`` (they cannot be judged on their own once the document is out of policy).
    """
    out: list[dict[str, Any]] = []
    broken = False
    for r in revs:
        if r["index"] <= signed_index:
            continue
        entry = {"revision": r["index"], "kind": r["kind"], "signed_by": r["signed_by"], "allowed": None,
                 "reason": None}
        if broken:
            entry["reason"] = "after a disallowed change"
        elif budget[0] <= 0:
            entry["reason"] = "not evaluated (too many revisions)"
        else:
            budget[0] -= 1
            try:
                rd = _reader_for(data[: r["byte_length"]], password)
                sig = next((s for s in rd.embedded_signatures if s.field_name == field), None)
                allowed, reason = _docmdp_decision(sig) if sig is not None else (None, "signature not found")
            except Exception as e:  # noqa: BLE001
                allowed, reason = None, f"{type(e).__name__}: {e}"
            entry["allowed"], entry["reason"] = allowed, reason
            broken = allowed is False
        out.append(entry)
    return out


def sign_document(
    file_id: str,
    opts: SigningOptions,
    ident: LoadedId,
    trusted: list[TrustedCertificate],
    *,
    certify_level: int | None = None,
    heading: str = "Digitally signed by",
    default_field: str = "Signature",
    suffix: str = "-signed",
) -> ToolResult:
    """Apply one signature as an incremental update and store the result."""
    from pyhanko.sign import fields, signers

    sf = require_pdf(file_id)
    src = sf.fs_path.read_bytes()
    warnings: list[str] = []

    # --- inspect what is already there
    reader = _reader_for(src, opts.file_password)
    try:
        existing_sigs = _sig_fields(reader)
        cert_level = _certification_level(reader)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Cannot read PDF: {e}") from e
    src, normalized = normalize_encryption(src, opts.file_password)
    if normalized:
        warnings.append(
            "the encrypted PDF stored its encryption dictionary inline; its structure was re-saved (same "
            "content, passwords and permissions) so it can be signed incrementally"
        )
    filled = [n for n, f in existing_sigs.items() if f]
    if certify_level is not None and filled:
        raise HTTPException(
            status_code=400,
            detail="A document can only be certified before any other signature is added "
            f"(it already has: {', '.join(filled)})",
        )
    if cert_level == 1:
        raise HTTPException(
            status_code=400, detail="The document is certified with 'no changes allowed'; it cannot be signed again"
        )

    # --- geometry and field name
    doc = open_pdf(file_id, opts.file_password)
    try:
        other_fields = {w.field_name for p in doc for w in p.widgets() if w.field_type_string != "Signature"}
        page_idx = (doc.page_count - 1) if opts.page < 1 else opts.page - 1
        if page_idx >= doc.page_count:
            raise HTTPException(status_code=400, detail=f"page {opts.page} out of range (1-{doc.page_count})")
        page = doc[page_idx]
        if opts.rect is not None:
            rect = R(opts.rect) & page.rect
            if rect.is_empty:
                raise HTTPException(status_code=400, detail="rect lies outside the page")
        else:
            pr = page.rect
            rect = pymupdf.Rect(pr.width - 236, pr.height - 96, pr.width - 36, pr.height - 36) & pr
        box = _pdf_box(page, rect)
        rotation = int(page.rotation or 0) % 360
        sig_widget_rot = {
            w.field_name: int(p.rotation or 0) for p in doc for w in p.widgets() if w.field_type_string == "Signature"
        }
        extra_boxes: list[tuple[str, int, tuple[float, float, float, float]]] = []
        if certify_level is not None and opts.add_signature_fields:
            extra_boxes = _extra_field_boxes(doc, page_idx, rect if opts.visible else None, opts.add_signature_fields)
    finally:
        doc.close()

    new_field_spec = None
    field_name = opts.field_name
    use_existing = False
    if field_name:
        if field_name in other_fields:
            raise HTTPException(status_code=400, detail=f"Field {field_name!r} exists but is not a signature field")
        if field_name in existing_sigs:
            if existing_sigs[field_name]:
                raise HTTPException(status_code=400, detail=f"Signature field {field_name!r} is already signed")
            use_existing = True
    else:
        empty = [n for n, f in existing_sigs.items() if not f]
        if cert_level in (2, 3) and empty and opts.visible:
            # a certified document: signing a prepared field keeps the certification valid
            field_name, use_existing = empty[0], True
            warnings.append(f"signed the document's empty signature field {field_name!r}")
        else:
            n = 1
            field_name = default_field
            while field_name in existing_sigs or field_name in other_fields:
                n += 1
                field_name = f"{default_field}{n}"
            if empty:
                warnings.append(f"unsigned signature field(s) left empty: {', '.join(empty)}")
    clash = [n for n, _p, _b in extra_boxes if n in existing_sigs or n in other_fields or n == field_name]
    if clash:
        raise HTTPException(status_code=400, detail=f"Field name(s) already in use: {', '.join(clash)}")
    if cert_level in (2, 3) and not use_existing and opts.visible:
        raise HTTPException(
            status_code=400,
            detail="This document is certified. Adding a new visible signature field changes its pages, which the "
            "certification does not allow, so the certification would show as broken. Sign invisibly "
            "(visible=false), or sign an empty signature field the author prepared (field_name); when "
            "certifying, use add_signature_fields to prepare fields for later signers.",
        )
    if not use_existing:
        if opts.visible:
            new_field_spec = fields.SigFieldSpec(sig_field_name=field_name, on_page=page_idx, box=box)
        else:
            new_field_spec = fields.SigFieldSpec(sig_field_name=field_name)

    # --- profile, timestamp, LTV
    tsa_url = _resolve_tsa(opts.timestamp_url)
    profile = opts.profile
    needs_tsa = profile in ("pades-t", "pades-lt", "pades-lta")
    if needs_tsa and not tsa_url:
        raise HTTPException(
            status_code=400,
            detail=f"Profile {profile.upper()} needs a timestamp authority: pass timestamp_url or set FOLIO_TSA_URL",
        )
    timestamper = _timestamper(tsa_url, opts.tsa_username, opts.tsa_password) if tsa_url else None
    embed_ltv = opts.ltv or profile in ("pades-lt", "pades-lta")
    use_lta = profile == "pades-lta"
    subfilter = (
        fields.SigSeedSubFilter.ADOBE_PKCS7_DETACHED if profile == "adbe" else fields.SigSeedSubFilter.PADES
    )
    if use_existing:
        rotation = sig_widget_rot.get(field_name, 0)
    style = _stamp_style(opts, ident, heading, warnings, rotation) if (opts.visible or use_existing) else None

    def attempt(ltv: bool) -> bytes:
        vc = None
        if ltv:
            vc = _validation_context(_ltv_roots(ident, trusted), ident.cas, fetch=True, public=timestamper is not None)
        meta = signers.PdfSignatureMetadata(
            field_name=field_name,
            reason=opts.reason,
            location=opts.location,
            contact_info=opts.contact,
            name=ident.common_name,
            md_algorithm=opts.md_algorithm,
            subfilter=subfilter,
            certify=certify_level is not None,
            docmdp_permissions=fields.MDPPerm(certify_level or 2),
            embed_validation_info=ltv,
            use_pades_lta=ltv and use_lta,
            validation_context=vc,
            signer_key_usage={"digital_signature"},
        )
        pdf_signer = signers.PdfSigner(
            meta, signer=ident.signer, timestamper=timestamper, stamp_style=style, new_field_spec=new_field_spec
        )
        w = _open_writer(src, opts.file_password)
        for name, pidx, fbox in extra_boxes:
            fields.append_signature_field(w, fields.SigFieldSpec(sig_field_name=name, on_page=pidx, box=fbox))
        out = io.BytesIO()
        pdf_signer.sign_pdf(w, output=out, existing_fields_only=use_existing)
        return out.getvalue()

    ltv_done = embed_ltv
    try:
        try:
            signed = attempt(embed_ltv)
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            if _is_tsa_error(e):
                raise HTTPException(status_code=502, detail=f"Timestamp authority request failed: {e}") from e
            if not embed_ltv:
                raise
            log.info("LTV embedding failed, signing without: %s", e)
            warnings.append(
                f"could not embed long-term validation data ({type(e).__name__}: {e}); signed without LTV"
            )
            ltv_done = False
            signed = attempt(False)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        if _is_tsa_error(e):
            raise HTTPException(status_code=502, detail=f"Timestamp authority request failed: {e}") from e
        raise HTTPException(status_code=400, detail=f"Signing failed: {type(e).__name__}: {e}") from e

    if cert_level is not None:
        # never hand back a document whose certification this signature would break
        for check in docmdp_checks(signed, opts.file_password):
            if check["kind"] == "certification" and check["allowed"] is False:
                raise HTTPException(
                    status_code=400,
                    detail="Signing would invalidate the document's certification "
                    f"({check['reason'] or 'change not permitted'}). Sign invisibly or in a prepared empty field.",
                )
    out = store.save_bytes(signed, with_suffix(sf.name, suffix), "application/pdf")
    if ident.cert.subject == ident.cert.issuer:
        warnings.append("self-signed certificate: other people must add it to their trusted identities")
    data: dict[str, Any] = {
        "signer": ident.common_name,
        "certificate_subject": ident.cert.subject.rfc4514_string(),
        "issuer": ident.cert.issuer.rfc4514_string(),
        "digital_id": ident.row.id if ident.row is not None else None,
        "field_name": field_name,
        "used_existing_field": use_existing,
        "visible": bool(use_existing or opts.visible),
        "page": page_idx + 1 if (opts.visible and not use_existing) else None,
        "certified": certify_level is not None,
        "certification_level": DOCMDP_NAMES.get(certify_level) if certify_level else None,
        "profile": profile,
        "subfilter": "adbe.pkcs7.detached" if profile == "adbe" else "ETSI.CAdES.detached",
        "md_algorithm": opts.md_algorithm,
        "timestamped": timestamper is not None,
        "tsa_url": tsa_url,
        "ltv": ltv_done,
        "document_timestamp": bool(ltv_done and use_lta),
        "prepared_signature_fields": [n for n, _p, _b in extra_boxes],
        "page_rotation": rotation if style is not None else None,
    }
    return ToolResult(outputs=[file_out(out)], data=data, warnings=warnings)


@router.post("/certify", response_model=ToolResult)
def certify(req: CertifyRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Certification (author) signature with DocMDP permissions P=1/2/3."""
    ident = load_identity(db, principal.subject, req.id, req.password, req.p12_file_id)
    return sign_document(
        req.file_id,
        req,
        ident,
        trust_rows(db, principal.subject),
        certify_level=DOCMDP_LEVELS[req.level],
        heading="Certified by",
        default_field="Certification",
        suffix="-certified",
    )


@router.post("/sign", response_model=ToolResult)
def sign_pro(req: SignRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Approval signature (repeatable: each one is a new incremental revision)."""
    ident = load_identity(db, principal.subject, req.id, req.password, req.p12_file_id)
    return sign_document(req.file_id, req, ident, trust_rows(db, principal.subject))


@router.post("/seal", response_model=ToolResult)
def seal(req: SealRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Apply one organisation identity to many PDFs (electronic seal)."""
    ids = req.ids()
    ident = load_identity(db, principal.subject, req.id, req.password, req.p12_file_id)
    trusted = trust_rows(db, principal.subject)
    outputs, warnings, results = [], [], []
    for fid in ids:
        try:
            name = store.get(fid).name
        except HTTPException as e:
            warnings.append(f"{fid}: {e.detail}")
            results.append({"file": fid, "status": "fail", "error": str(e.detail)})
            continue
        try:
            res = sign_document(fid, req, ident, trusted, heading="Electronically sealed by", default_field="Seal",
                                suffix="-sealed")
        except HTTPException as e:
            warnings.append(f"{name}: {e.detail}")
            results.append({"file": name, "status": "fail", "error": str(e.detail)})
            continue
        outputs.extend(res.outputs)
        warnings.extend(f"{name}: {w}" for w in res.warnings if "self-signed" not in w)
        results.append({"file": name, "status": "pass", "field_name": res.data["field_name"], "error": None})
    if not outputs:
        raise HTTPException(status_code=400, detail="No file could be sealed: " + "; ".join(warnings))
    if ident.cert.subject == ident.cert.issuer:
        warnings.append("self-signed certificate: other people must add it to their trusted identities")
    data = {"sealed": len(outputs), "failed": len(ids) - len(outputs), "signer": ident.common_name, "files": results}
    return ToolResult(outputs=outputs, data=data, warnings=warnings)


# ---- document timestamps and LTV ---------------------------------------------------------------


class TimestampRequest(BaseModel):
    file_id: str
    file_password: str | None = None
    tsa_url: str | None = None
    tsa_username: str | None = None
    tsa_password: str | None = None
    md_algorithm: MdAlgo = "sha256"
    field_name: str | None = None
    ltv: bool = False  # also embed validation data for the TSA certificate

    @field_validator("tsa_url", "field_name", "file_password", mode="before")
    @classmethod
    def _blank(cls, v):
        return _blank_to_none(v)


@router.post("/timestamp", response_model=ToolResult)
def timestamp_pdf(req: TimestampRequest):
    """Add an RFC 3161 document timestamp (``/Type /DocTimeStamp``, subfilter ``ETSI.RFC3161``)."""
    from pyhanko.sign import signers

    url = _resolve_tsa(req.tsa_url)
    if not url:
        raise HTTPException(
            status_code=400,
            detail="A timestamp authority (TSA) URL is required for a document timestamp: "
            "pass tsa_url (e.g. http://timestamp.digicert.com) or set FOLIO_TSA_URL",
        )
    sf = require_pdf(req.file_id)
    src = sf.fs_path.read_bytes()
    _reader_for(src, req.file_password)
    warnings: list[str] = []
    src, normalized = normalize_encryption(src, req.file_password)
    if normalized:
        warnings.append("the encrypted PDF's structure was re-saved (same content and passwords) before timestamping")
    w = _open_writer(src, req.file_password)
    ts = _timestamper(url, req.tsa_username, req.tsa_password)
    field = req.field_name or None
    out = io.BytesIO()
    try:
        vc = _validation_context([], [], fetch=True, public=True) if req.ltv else None
        signers.PdfTimeStamper(ts, field_name=field).timestamp_pdf(
            w, req.md_algorithm, validation_context=vc, output=out
        )
    except Exception as e:  # noqa: BLE001
        if _is_tsa_error(e):
            raise HTTPException(status_code=502, detail=f"Timestamp authority request failed: {e}") from e
        raise HTTPException(status_code=400, detail=f"Timestamping failed: {type(e).__name__}: {e}") from e
    res = store.save_bytes(out.getvalue(), with_suffix(sf.name, "-timestamped"), "application/pdf")
    return ToolResult(outputs=[file_out(res)], data={"tsa_url": url, "ltv": req.ltv}, warnings=warnings)


class LtvRequest(BaseModel):
    file_id: str
    file_password: str | None = None
    use_trust_store: bool = True
    allow_fetching: bool = True
    public_tsa_roots: bool = True  # anchor timestamp-authority chains in public root CAs
    tsa_url: str | None = None  # optional: also add/renew an archival document timestamp
    tsa_username: str | None = None
    tsa_password: str | None = None

    @field_validator("tsa_url", "file_password", mode="before")
    @classmethod
    def _blank(cls, v):
        return _blank_to_none(v)


def _embedded_certs(sig) -> list:
    out = []
    for c in [sig.signer_cert, *list(sig.other_embedded_certs or [])]:
        try:
            out.append(_from_asn1(c))
        except Exception:  # noqa: BLE001
            continue
    return out


@router.post("/ltv-update", response_model=ToolResult)
def ltv_update(req: LtvRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Collect certificates/OCSP/CRLs for every signature and write them to the DSS in one update."""
    from cryptography import x509
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign import signers
    from pyhanko.sign.validation.dss import DocumentSecurityStore, collect_validation_info

    sf = require_pdf(req.file_id)
    src = sf.fs_path.read_bytes()
    reader = _reader_for(src, req.file_password)
    try:
        sigs = list(reader.embedded_signatures)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Cannot read signatures: {e}") from e
    if not sigs:
        raise HTTPException(status_code=400, detail="The PDF has no signatures to add validation data for")
    roots: list = []
    if req.use_trust_store:
        for t in trust_rows(db, principal.subject):
            roots.append(x509.load_der_x509_certificate(t.cert_der))
    others: list = []
    for s in sigs:
        for c in _embedded_certs(s):
            others.append(c)
            if c.subject == c.issuer:
                roots.append(c)  # embedded self-signed roots: documented, not trusted, by this step
    vc = _validation_context(roots, others, fetch=req.allow_fetching, public=req.public_tsa_roots)
    warnings: list[str] = []
    collected: list[tuple[Any, list]] = []
    for s in sigs:
        try:
            paths = asyncio.run(collect_validation_info(s, vc))
            collected.append((s, paths))
        except Exception as e:  # noqa: BLE001
            warnings.append(f"{s.field_name}: could not build a validation path: {type(e).__name__}: {e}")
    if not collected:
        raise HTTPException(
            status_code=422,
            detail="No validation data could be collected: add the signers' root certificates to your trusted "
            "identities, or make sure their OCSP/CRL servers are reachable. " + "; ".join(warnings),
        )
    w = _open_writer(src, req.file_password)
    for s, paths in collected:
        DocumentSecurityStore.supply_dss_in_writer(
            w, s.pkcs7_content.hex().encode("ascii"), validation_context=vc, paths=paths
        )
    buf = io.BytesIO()
    w.write(buf)
    result = buf.getvalue()
    archival = False
    url = _resolve_tsa(req.tsa_url) if req.tsa_url else None
    if url:
        ts = _timestamper(url, req.tsa_username, req.tsa_password)
        try:
            r2 = PdfFileReader(io.BytesIO(result), strict=False)
            out = io.BytesIO()
            if list(r2.embedded_timestamp_signatures):
                signers.PdfTimeStamper(ts).update_archival_timestamp_chain(r2, vc, in_place=False, output=out)
            else:
                w2 = _open_writer(result, req.file_password)
                signers.PdfTimeStamper(ts).timestamp_pdf(w2, "sha256", validation_context=vc, output=out)
            result = out.getvalue()
            archival = True
        except Exception as e:  # noqa: BLE001
            if _is_tsa_error(e):
                raise HTTPException(status_code=502, detail=f"Timestamp authority request failed: {e}") from e
            warnings.append(f"archival timestamp not added: {type(e).__name__}: {e}")
    res = store.save_bytes(result, with_suffix(sf.name, "-ltv"), "application/pdf")
    data = {
        "signatures_updated": [s.field_name for s, _ in collected],
        "archival_timestamp": archival,
        "dss": _dss_summary(PdfFileReader(io.BytesIO(result), strict=False)),
    }
    return ToolResult(outputs=[file_out(res)], data=data, warnings=warnings)


def _dss_summary(reader) -> dict[str, int] | None:
    try:
        dss = reader.root.get("/DSS")
    except Exception:  # noqa: BLE001
        return None
    if dss is None:
        return None
    dss = dss.get_object()

    def n(key: str) -> int:
        try:
            return len(dss.get(key, []))
        except Exception:  # noqa: BLE001
            return 0

    return {"certs": n("/Certs"), "ocsps": n("/OCSPs"), "crls": n("/CRLs"), "vri": n("/VRI")}


# ---- revisions --------------------------------------------------------------------------------


def revision_bounds(data: bytes, reader) -> list[int]:
    """End offset of every revision (the bytes before it form that revision's complete PDF)."""
    total = reader.xrefs.total_revisions
    sig_ends: dict[int, int] = {}
    try:
        for s in reader.embedded_signatures:
            br = list(s.byte_range)
            sig_ends[int(s.signed_revision)] = int(br[2]) + int(br[3])
    except Exception:  # noqa: BLE001
        pass
    ends: list[int] = []
    prev = 0
    for r in range(total):
        if r in sig_ends:
            end = sig_ends[r]
        else:
            try:
                loc = reader.xrefs.get_xref_container_info(r).end_location
            except Exception:  # noqa: BLE001
                loc = prev
            pos = data.find(b"%%EOF", max(loc, prev))
            if pos < 0 or r == total - 1:
                end = len(data) if pos < 0 or r == total - 1 else pos + 5
            else:
                end = pos + 5
                while end < len(data) and data[end : end + 1] in (b"\r", b"\n"):
                    end += 1
        end = max(end, prev)
        ends.append(min(end, len(data)))
        prev = end
    if ends:
        ends[-1] = len(data)
    return ends


def _reader_for(data: bytes, password: str | None):
    from pyhanko.pdf_utils.crypt import AuthStatus
    from pyhanko.pdf_utils.reader import PdfFileReader

    try:
        reader = PdfFileReader(io.BytesIO(data), strict=False)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Cannot read PDF: {e}") from e
    if reader.encrypted:
        res = reader.decrypt((password or "").encode("utf-8"))
        if res.status == AuthStatus.FAILED:
            raise HTTPException(status_code=401, detail="PDF is password protected")
    return reader


def _sig_cn(sig) -> str | None:
    try:
        subj = sig.signer_cert.subject.native
        return subj.get("common_name") or sig.signer_cert.subject.human_friendly
    except Exception:  # noqa: BLE001
        return None


def list_revisions(data: bytes, reader) -> list[dict[str, Any]]:
    ends = revision_bounds(data, reader)
    by_rev: dict[int, list] = {}
    try:
        for s in reader.embedded_signatures:
            by_rev.setdefault(int(s.signed_revision), []).append(s)
    except Exception:  # noqa: BLE001
        pass
    out = []
    for i, end in enumerate(ends):
        sigs = by_rev.get(i, [])
        kinds = []
        for s in sigs:
            kinds.append("document-timestamp" if s.sig_object_type == "/DocTimeStamp" else "signature")
        if sigs:
            kind = kinds[0]
        elif i == 0:
            kind = "original"
        else:
            kind = "update"
        out.append(
            {
                "index": i + 1,
                "byte_length": end,
                "kind": kind,
                "signed_by": ", ".join(filter(None, (_sig_cn(s) or s.field_name for s in sigs))) or None,
                "fields": [s.field_name for s in sigs],
                "current": i == len(ends) - 1,
            }
        )
    return out


def _revision_listing(file_id: str, password: str | None) -> dict[str, Any]:
    sf = require_pdf(file_id)
    data = sf.fs_path.read_bytes()
    reader = _reader_for(data, password)
    revs = list_revisions(data, reader)
    return {"revisions": revs, "count": len(revs), "signed": sum(1 for r in revs if r["fields"])}


@router.get("/revisions/{file_id}")
def revisions(file_id: str):
    """Revisions of an unencrypted PDF (encrypted: POST /revisions/list keeps the password out of URLs)."""
    return _revision_listing(file_id, None)


class ListRevisionsRequest(BaseModel):
    file_id: str
    password: str | None = None


@router.post("/revisions/list", response_model=ToolResult)
def revisions_list(req: ListRevisionsRequest):
    """Every incremental revision with its byte length and the signatures it carries."""
    return ToolResult(outputs=[], data=_revision_listing(req.file_id, req.password))


class ExtractRevisionRequest(BaseModel):
    file_id: str
    index: int | None = None  # 1-based; negative counts from the end; None -> every revision
    password: str | None = None


def _resolve_index(index: int, total: int) -> int:
    i = index if index > 0 else total + index + 1 if index < 0 else 0
    if not 1 <= i <= total:
        raise HTTPException(status_code=400, detail=f"revision {index} out of range (1-{total})")
    return i


@router.post("/revisions/extract", response_model=ToolResult)
def extract_revision(req: ExtractRevisionRequest):
    """Save a revision (the file truncated after that revision's ``%%EOF``) as its own PDF."""
    sf = require_pdf(req.file_id)
    data = sf.fs_path.read_bytes()
    reader = _reader_for(data, req.password)
    revs = list_revisions(data, reader)
    wanted = [_resolve_index(req.index, len(revs))] if req.index is not None else [r["index"] for r in revs]
    outputs = []
    for i in wanted:
        rev = revs[i - 1]
        chunk = data[: rev["byte_length"]]
        try:
            with pymupdf.open("pdf", chunk) as d:
                if d.needs_pass and not d.authenticate(req.password or ""):
                    raise HTTPException(status_code=401, detail="PDF is password protected")
                pages = d.page_count
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"revision {i} is not a readable PDF: {e}") from e
        out = store.save_bytes(chunk, with_suffix(sf.name, f"-revision-{i}"), "application/pdf")
        outputs.append(file_out(out, pages))
    return ToolResult(outputs=outputs, data={"revisions": [revs[i - 1] for i in wanted], "total": len(revs)})


class DiffRevisionsRequest(BaseModel):
    file_id: str
    a: int | None = None  # default: the revision before b
    b: int | None = None  # default: the current revision
    password: str | None = None


def _colour(c) -> str:
    return ",".join(f"{v:.2f}" for v in c) if c else "-"


def _drawing_signatures(page) -> list[str]:
    """One string per vector path (kind, rounded bbox, colours) so added/removed drawings show up."""
    out = []
    try:
        for d in page.get_drawings():
            r = d.get("rect")
            bbox = ",".join(f"{v:.0f}" for v in (r.x0, r.y0, r.x1, r.y1)) if r is not None else ""
            out.append(
                f"{d.get('type')}|{bbox}|{_colour(d.get('fill'))}|{_colour(d.get('color'))}|{len(d.get('items') or [])}"
            )
    except Exception:  # noqa: BLE001
        pass
    return sorted(out)


def _image_signatures(page) -> list[str]:
    """One string per placed image: content digest and rounded placement."""
    out = []
    try:
        for info in page.get_image_info(hashes=True):
            b = info.get("bbox") or (0, 0, 0, 0)
            digest = info.get("digest")
            dig = digest.hex() if isinstance(digest, (bytes, bytearray)) else str(digest)
            out.append(f"{dig}|" + ",".join(f"{v:.0f}" for v in b))
    except Exception:  # noqa: BLE001
        pass
    return sorted(out)


def _rev_snapshot(chunk: bytes, password: str | None) -> dict[str, Any]:
    with pymupdf.open("pdf", chunk) as d:
        if d.needs_pass:
            d.authenticate(password or "")
        pages = []
        fields: dict[str, str] = {}
        for p in d:
            pages.append(
                {
                    "text": p.get_text("text"),
                    "annots": sorted(f"{a.type[1]}:{a.info.get('content', '')}" for a in p.annots()),
                    "graphics": _drawing_signatures(p),
                    "images": _image_signatures(p),
                }
            )
            for w in p.widgets():
                fields[w.field_name] = str(w.field_value) if w.field_value is not None else ""
        return {"pages": pages, "fields": fields}


def _multiset_delta(a: list[str], b: list[str]) -> int:
    from collections import Counter

    ca, cb = Counter(a), Counter(b)
    return sum(((ca - cb) + (cb - ca)).values())


@router.post("/revisions/diff", response_model=ToolResult)
def diff_revisions(req: DiffRevisionsRequest):
    """Page-level text, annotation, vector-graphics, image and form-field differences between revisions."""
    sf = require_pdf(req.file_id)
    data = sf.fs_path.read_bytes()
    reader = _reader_for(data, req.password)
    revs = list_revisions(data, reader)
    total = len(revs)
    b = _resolve_index(req.b, total) if req.b is not None else total
    a = _resolve_index(req.a, total) if req.a is not None else max(1, b - 1)
    snap_a = _rev_snapshot(data[: revs[a - 1]["byte_length"]], req.password)
    snap_b = _rev_snapshot(data[: revs[b - 1]["byte_length"]], req.password)
    pa, pb = snap_a["pages"], snap_b["pages"]
    pages: list[dict[str, Any]] = []
    for i in range(max(len(pa), len(pb))):
        if i >= len(pa):
            pages.append({"page": i + 1, "status": "added", "added_lines": len(pb[i]["text"].splitlines()),
                          "removed_lines": 0, "annotation_changes": len(pb[i]["annots"]),
                          "graphics_changes": len(pb[i]["graphics"]), "image_changes": len(pb[i]["images"]),
                          "sample": ""})
            continue
        if i >= len(pb):
            pages.append({"page": i + 1, "status": "removed", "added_lines": 0,
                          "removed_lines": len(pa[i]["text"].splitlines()),
                          "annotation_changes": len(pa[i]["annots"]),
                          "graphics_changes": len(pa[i]["graphics"]), "image_changes": len(pa[i]["images"]),
                          "sample": ""})
            continue
        la, lb = pa[i]["text"].splitlines(), pb[i]["text"].splitlines()
        added = removed = 0
        sample: list[str] = []
        for line in difflib.unified_diff(la, lb, lineterm="", n=0):
            if line.startswith(("+++", "---", "@@")):
                continue
            if line.startswith("+"):
                added += 1
            elif line.startswith("-"):
                removed += 1
            if len(sample) < 6:
                sample.append(line[:160])
        annot_changes = len(set(pa[i]["annots"]) ^ set(pb[i]["annots"]))
        graphics_changes = _multiset_delta(pa[i]["graphics"], pb[i]["graphics"])
        image_changes = _multiset_delta(pa[i]["images"], pb[i]["images"])
        if added or removed or annot_changes or graphics_changes or image_changes:
            pages.append({"page": i + 1, "status": "changed", "added_lines": added, "removed_lines": removed,
                          "annotation_changes": annot_changes, "graphics_changes": graphics_changes,
                          "image_changes": image_changes, "sample": "\n".join(sample)})
    fa, fb = snap_a["fields"], snap_b["fields"]
    field_changes = [
        {"field": k, "before": fa.get(k), "after": fb.get(k)}
        for k in sorted(set(fa) | set(fb))
        if fa.get(k) != fb.get(k)
    ]
    summary = (
        f"Revision {a} -> {b}: {len(pages)} page(s) differ, {len(field_changes)} form field(s) changed"
        if pages or field_changes
        else f"Revision {a} -> {b}: no text, annotation, graphics, image or form-field differences"
    )
    data_out = {
        "a": a,
        "b": b,
        "pages_a": len(pa),
        "pages_b": len(pb),
        "identical": not pages and not field_changes,
        "summary": summary,
        "changed_pages": pages,
        "form_fields_changed": field_changes,
        "revisions": [revs[a - 1], revs[b - 1]],
    }
    return ToolResult(outputs=[], data=data_out)


# ---- verification -----------------------------------------------------------------------------


class VerifyProRequest(BaseModel):
    file_id: str
    password: str | None = None
    use_trust_store: bool = True
    allow_fetching: bool = False  # online OCSP/CRL checks
    public_tsa_roots: bool = True  # trust timestamps whose TSA chains to a public root CA

    @field_validator("password", mode="before")
    @classmethod
    def _blank(cls, v):
        return _blank_to_none(v)


def _enum_name(v) -> str | None:
    if v is None:
        return None
    return getattr(v, "name", str(v)).lower()


def _dt_iso(v) -> str | None:
    if v is None:
        return None
    try:
        return v.isoformat()
    except Exception:  # noqa: BLE001
        return str(v)


@router.post("/verify", response_model=ToolResult)
def verify_pro(req: VerifyProRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Validate every signature against the owner's trusted identities and report revisions."""
    from cryptography import x509
    from pyhanko.sign import validation
    from pyhanko.sign.validation.dss import DocumentSecurityStore

    sf = require_pdf(req.file_id)
    data = sf.fs_path.read_bytes()
    reader = _reader_for(data, req.password)
    try:
        embedded = list(reader.embedded_signatures)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Cannot read signatures: {e}") from e
    rows = trust_rows(db, principal.subject) if req.use_trust_store else []
    sig_roots, cert_roots = [], []
    for t in rows:
        try:
            c = x509.load_der_x509_certificate(t.cert_der)
        except Exception:  # noqa: BLE001
            continue
        if t.trust_signatures:
            sig_roots.append(c)
        if t.trust_certified_documents:
            cert_roots.append(c)
    dss_info = _dss_summary(reader)
    dss = None
    if dss_info is not None:
        try:
            dss = DocumentSecurityStore.read_dss(reader)
        except Exception:  # noqa: BLE001
            dss = None

    def vctx(roots: list, others: list, public: bool = False):
        """Validation context anchored in the trusted identities, preloaded with the DSS (LTV) data."""
        from pyhanko_certvalidator import ValidationContext

        kwargs = {
            "trust_roots": [_to_asn1(c) for c in roots] + (public_roots() if public else []),
            "other_certs": [_to_asn1(c) for c in others],
            "allow_fetching": req.allow_fetching,
            "revocation_mode": "soft-fail",
        }
        if req.allow_fetching:
            kwargs["fetcher_backend"] = _fetcher_backend()
        if dss is not None:
            try:
                return dss.as_validation_context(kwargs)
            except Exception:  # noqa: BLE001
                pass
        return ValidationContext(**kwargs)

    revs = list_revisions(data, reader)
    total = len(revs)
    check_budget = [MAX_REVISION_CHECKS]
    doc_level = _certification_level(reader)
    warnings: list[str] = []
    sigs: list[dict[str, Any]] = []
    for sig in embedded:
        sobj = sig.sig_object
        is_ts = sig.sig_object_type == "/DocTimeStamp"
        level = None
        try:
            lvl = sig.docmdp_level
            level = int(lvl.value) if lvl is not None else None
        except Exception:  # noqa: BLE001
            level = None
        is_cert = level is not None and not is_ts and _is_certification(sobj)
        entry: dict[str, Any] = {
            "field_name": sig.field_name,
            "kind": "document-timestamp" if is_ts else ("certification" if is_cert else "approval"),
            "status": "fail",
            "revision": int(sig.signed_revision) + 1,
        }
        for key, out in (("/Reason", "reason"), ("/Location", "location"), ("/ContactInfo", "contact"),
                         ("/Name", "name"), ("/SubFilter", "subfilter")):
            val = sobj.get(key)
            if val is not None:
                entry[out] = str(val).lstrip("/")
        others = _embedded_certs(sig)
        errors: list[str] = []
        try:
            if is_ts:
                st = validation.validate_pdf_timestamp(
                    sig, validation_context=vctx(sig_roots, others, req.public_tsa_roots)
                )
            else:
                ctx = vctx(cert_roots if is_cert else sig_roots, others)
                ts_ctx = vctx(sig_roots, others, req.public_tsa_roots)
                st = validation.validate_pdf_signature(sig, signer_validation_context=ctx, ts_validation_context=ts_ctx)
            cert = st.signing_cert
            chain = []
            try:
                if st.validation_path is not None:
                    chain = [c.subject.human_friendly for c in reversed(list(st.validation_path.iter_certs(True)))]
            except Exception:  # noqa: BLE001
                chain = []
            if not chain and cert is not None:
                chain = _embedded_chain(cert, sig)
            signing_time = st.signer_reported_dt if not is_ts else getattr(st, "timestamp", None)
            ts_status = getattr(st, "timestamp_validity", None)
            ts_time = getattr(ts_status, "timestamp", None) if ts_status is not None else None
            check_time = ts_time or signing_time
            valid_at = None
            if cert is not None and check_time is not None:
                nb, na = cert["tbs_certificate"]["validity"]["not_before"].native, cert[
                    "tbs_certificate"]["validity"]["not_after"].native
                valid_at = bool(nb <= check_time <= na)
            diff = getattr(st, "diff_result", None)
            mod_level = _enum_name(getattr(diff, "modification_level", None)) if diff is not None else None
            if diff is not None and not hasattr(diff, "modification_level"):
                errors.append(f"suspicious modification: {diff}")
                mod_level = "suspicious"
            changed_fields = sorted(getattr(diff, "changed_form_fields", None) or [])
            docmdp_ok = getattr(st, "docmdp_ok", None)
            later = [r for r in revs if r["index"] > entry["revision"]]
            if is_ts or not later:
                mods = [{"revision": r["index"], "kind": r["kind"], "signed_by": r["signed_by"], "allowed": True,
                         "reason": None} for r in later]
            elif docmdp_ok is not False:
                # overall verdict is fine: every later revision is within policy
                mods = [{"revision": r["index"], "kind": r["kind"], "signed_by": r["signed_by"],
                         "allowed": docmdp_ok, "reason": None} for r in later]
            else:
                mods = per_revision_modifications(
                    data, req.password, revs, sig.field_name, entry["revision"], check_budget
                )
            vri = False
            if dss_info:
                try:
                    vri_key = "/" + hashlib.sha1(sig.pkcs7_content).hexdigest().upper()
                    vri = vri_key in reader.root["/DSS"].get_object().get("/VRI", {})
                except Exception:  # noqa: BLE001
                    vri = False
            revinfo_attr = _has_adobe_revinfo(sig)
            intact, valid, trusted = bool(st.intact), bool(st.valid), bool(st.trusted)
            entry.update(
                {
                    "signer": (cert.subject.native.get("common_name") if cert is not None else None)
                    or (cert.subject.human_friendly if cert is not None else None),
                    "certificate_subject": cert.subject.human_friendly if cert is not None else None,
                    "issuer": cert.issuer.human_friendly if cert is not None else None,
                    "serial": format(cert.serial_number, "x") if cert is not None else None,
                    "self_signed": bool(cert is not None and cert.subject == cert.issuer),
                    "chain": chain,
                    "intact": intact,
                    "valid": valid,
                    "trusted": trusted,
                    "coverage": _enum_name(getattr(st, "coverage", None)),
                    "entire_file": entry["revision"] == total,
                    "certification_level": DOCMDP_NAMES.get(level) if is_cert else None,
                    "modification_level": mod_level,
                    "changes_allowed": docmdp_ok,
                    "changed_form_fields": changed_fields,
                    "modifications_after_signing": mods,
                    "signing_time": _dt_iso(signing_time),
                    "timestamp_time": _dt_iso(ts_time) if not is_ts else _dt_iso(signing_time),
                    "timestamp_trusted": trusted if is_ts else (bool(ts_status.trusted) if ts_status else None),
                    "timestamp_authority": _ts_authority(st if is_ts else ts_status),
                    "cert_valid_at_signing": valid_at,
                    "ltv_enabled": bool(dss_info and (vri or dss_info.get("certs"))) or revinfo_attr,
                    "ltv_dss_vri": vri,
                    "revinfo_in_signature": revinfo_attr,
                    "md_algorithm": getattr(st, "md_algorithm", None),
                    "summary": st.summary(),
                }
            )
            if not trusted:
                if is_cert and any(_same(cert, c) for c in sig_roots if cert is not None):
                    entry["trust_note"] = "The signer is trusted for signatures but not for certified documents."
                else:
                    entry["trust_note"] = "The certificate chain is not anchored in one of your trusted identities."
            if not intact:
                errors.append("the signed bytes were altered after signing")
            if docmdp_ok is False:
                errors.append("changes after certification exceed the allowed DocMDP permissions")
            if valid_at is False:
                errors.append("the certificate was not valid at signing time")
            if intact and valid and trusted and docmdp_ok is not False and mod_level != "suspicious":
                entry["status"] = "pass"
            elif intact and valid and docmdp_ok is not False and mod_level != "suspicious":
                entry["status"] = "warn"
        except Exception as e:  # noqa: BLE001
            entry.update({"intact": None, "valid": False, "trusted": False})
            errors.append(f"{type(e).__name__}: {e}")
            warnings.append(f"{sig.field_name}: validation error: {e}")
        entry["errors"] = errors
        sigs.append(entry)
    document = {
        "signature_count": len(sigs),
        "certified": doc_level is not None,
        "certification_level": DOCMDP_NAMES.get(doc_level) if doc_level else None,
        "total_revisions": total,
        "dss": dss_info,
        "all_valid": bool(sigs) and all(s["status"] == "pass" for s in sigs),
        "trusted_identities_used": len(rows),
    }
    data_out = {"document": document, "signatures": sigs, "count": len(sigs), "revisions": revs}
    return ToolResult(outputs=[], data=data_out, warnings=warnings)


def _embedded_chain(cert, sig) -> list[str]:
    """Signer -> issuer chain built from the certificates embedded in the CMS (untrusted path)."""
    pool = [cert, *list(sig.other_embedded_certs or [])]
    chain = [cert]
    cur = cert
    while cur.subject != cur.issuer and len(chain) < 10:
        nxt = next((c for c in pool if c.subject == cur.issuer and c not in chain), None)
        if nxt is None:
            break
        chain.append(nxt)
        cur = nxt
    return [c.subject.human_friendly for c in chain]


def _is_certification(sobj) -> bool:
    try:
        for ref in sobj.get("/Reference", []):
            if str(ref.get_object().get("/TransformMethod")) == "/DocMDP":
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _same(a, b) -> bool:
    try:
        return a.dump() == _to_asn1(b).dump()
    except Exception:  # noqa: BLE001
        return False


def _ts_authority(ts_status) -> str | None:
    if ts_status is None:
        return None
    try:
        cert = ts_status.signing_cert
        return cert.subject.native.get("common_name") or cert.subject.human_friendly
    except Exception:  # noqa: BLE001
        return None


def _has_adobe_revinfo(sig) -> bool:
    try:
        for attr in sig.signer_info["signed_attrs"]:
            if attr["type"].dotted == "1.2.840.113583.1.1.8":
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


# ---- digital ID store -------------------------------------------------------------------------


def _id_out(row: DigitalId) -> dict[str, Any]:
    now = utcnow()
    return {
        "id": row.id,
        "name": row.name,
        "subject": row.subject,
        "common_name": row.common_name,
        "email": row.email,
        "issuer": row.issuer,
        "serial": row.serial,
        "not_before": iso(row.not_before),
        "not_after": iso(row.not_after),
        "expired": row.not_after < now,
        "key_type": row.key_type,
        "key_usage": json.loads(row.key_usage or "[]"),
        "fingerprint": row.fingerprint,
        "self_signed": row.self_signed,
        "chain_length": row.chain_length,
        "source": row.source,
        "is_default": row.is_default,
        "created_at": iso(row.created_at),
        "last_used_at": iso(row.last_used_at),
    }


def _store_id(
    db: Session, owner: str, name: str | None, p12: bytes, cert, cas: list, source: str, make_default: bool
) -> DigitalId:
    info = cert_info(cert)
    dup = db.scalar(select(DigitalId).where(DigitalId.owner == owner, DigitalId.fingerprint == info["fingerprint"]))
    if dup is not None:
        raise HTTPException(status_code=409, detail=f"This digital ID is already in your store as {dup.name!r}")
    enc, key_id = vault.encrypt(p12)
    has_any = db.scalar(select(DigitalId.id).where(DigitalId.owner == owner).limit(1)) is not None
    if make_default and has_any:
        for r in db.scalars(select(DigitalId).where(DigitalId.owner == owner, DigitalId.is_default.is_(True))):
            r.is_default = False
    row = DigitalId(
        owner=owner,
        name=(name or info["common_name"] or "Digital ID")[:120],
        subject=info["subject"][:1000],
        common_name=(info["common_name"] or "")[:255] or None,
        email=(info["email"] or "")[:320] or None,
        issuer=info["issuer"][:1000],
        serial=info["serial"][:80],
        not_before=to_naive_utc(cert.not_valid_before_utc),
        not_after=to_naive_utc(cert.not_valid_after_utc),
        key_type=info["key_type"][:32],
        key_usage=json.dumps(info["key_usage"]),
        fingerprint=info["fingerprint"],
        self_signed=info["self_signed"],
        chain_length=1 + len(cas),
        source=source,
        is_default=make_default or not has_any,
        key_id=key_id,
        p12_enc=enc,
    )
    db.add(row)
    db.flush()
    return row


class ImportIdRequest(BaseModel):
    name: str | None = None
    p12_file_id: str | None = None
    file_id: str | None = None  # alias, for the generic tool form
    password: str = ""
    make_default: bool = False

    @field_validator("name", "p12_file_id", "file_id", mode="before")
    @classmethod
    def _blank(cls, v):
        return _blank_to_none(v)


@router.post("/ids", response_model=ToolResult)
def import_id(req: ImportIdRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Validate a PKCS#12 with its password, then keep it (encrypted) in the ID store."""
    fid = req.p12_file_id or req.file_id
    if not fid:
        raise HTTPException(status_code=400, detail="Provide p12_file_id (an uploaded .p12/.pfx)")
    data = store.path(fid).read_bytes()
    key, cert, cas = parse_p12(data, req.password)
    warnings = []
    info = cert_info(cert)
    if info["expired"]:
        warnings.append("this certificate has expired: new signatures will not validate")
    if "digital_signature" not in info["key_usage"] and "non_repudiation" not in info["key_usage"] and any(
        k in info["key_usage"] for k in ("key_encipherment", "data_encipherment", "key_agreement")
    ):
        warnings.append("the certificate's key usage does not allow digital signatures")
    row = _store_id(db, principal.subject, req.name, data, cert, cas, "imported", req.make_default)
    if (w := vault.durability_warning()) is not None:
        warnings.append(w)
    return ToolResult(data=_id_out(row), warnings=warnings)


@router.get("/ids")
def list_ids(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    q = select(DigitalId).where(DigitalId.owner == principal.subject).order_by(DigitalId.created_at)
    rows = list(db.scalars(q))
    default = next((r.id for r in rows if r.is_default), None)
    return {
        "ids": [_id_out(r) for r in rows],
        "default": default,
        "store_key": vault.source(),
        "store_warning": vault.durability_warning(),
    }


@router.delete("/ids/{digital_id}")
def delete_id(digital_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row = _owner_id(db, principal.subject, digital_id)
    was_default = row.is_default
    db.delete(row)
    db.flush()
    if was_default:
        nxt = db.scalar(
            select(DigitalId).where(DigitalId.owner == principal.subject).order_by(DigitalId.created_at).limit(1)
        )
        if nxt is not None:
            nxt.is_default = True
    return {"deleted": digital_id}


class IdRef(BaseModel):
    id: str


@router.post("/ids/default", response_model=ToolResult)
def set_default_id(req: IdRef, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row = _owner_id(db, principal.subject, req.id)
    for r in db.scalars(select(DigitalId).where(DigitalId.owner == principal.subject)):
        r.is_default = r.id == row.id
    return ToolResult(data=_id_out(row))


class GenerateIdRequest(BaseModel):
    name: str | None = None
    common_name: str = Field(min_length=1, max_length=64)
    org: str | None = None
    org_unit: str | None = None
    email: str | None = None
    country: str | None = None
    days: int = Field(default=1095, ge=1, le=7300)
    key: KeyKind = "rsa-2048"
    with_ca: bool = False
    password: str = Field(min_length=MIN_ID_PASSWORD)
    make_default: bool = False

    @field_validator("org", "org_unit", "email", "country", "name", mode="before")
    @classmethod
    def _blank(cls, v):
        return _blank_to_none(v)

    @field_validator("country")
    @classmethod
    def _country(cls, v):
        if v is not None and not re.fullmatch(r"[A-Za-z]{2}", v):
            raise ValueError("country must be a two-letter ISO code, e.g. US")
        return v.upper() if v else v

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        if v is not None and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
            raise ValueError("email is not a valid address")
        return v


def _x509_name(cn: str, req: GenerateIdRequest):
    from cryptography import x509
    from cryptography.x509.oid import NameOID

    attrs = []
    if req.country:
        attrs.append(x509.NameAttribute(NameOID.COUNTRY_NAME, req.country))
    if req.org:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, req.org))
    if req.org_unit:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, req.org_unit))
    attrs.append(x509.NameAttribute(NameOID.COMMON_NAME, cn))
    if req.email and cn == req.common_name:
        attrs.append(x509.NameAttribute(NameOID.EMAIL_ADDRESS, req.email))
    return x509.Name(attrs)


def generate_identity(req: GenerateIdRequest):
    """Build (key, leaf, [ca]) - a self-signed ID, or a leaf issued by a fresh private CA."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import ExtendedKeyUsageOID, ObjectIdentifier

    now = _dt.datetime.now(_dt.UTC)
    start = now - _dt.timedelta(minutes=10)
    key = _new_key(req.key)
    subject = _x509_name(req.common_name, req)
    eku = x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION, ObjectIdentifier(ADOBE_PDF_SIGNING_EKU)])

    def leaf_ku(cert_sign: bool) -> x509.KeyUsage:
        return x509.KeyUsage(
            digital_signature=True,
            content_commitment=True,
            key_encipherment=False,
            data_encipherment=False,
            key_agreement=False,
            key_cert_sign=cert_sign,
            crl_sign=False,
            encipher_only=False,
            decipher_only=False,
        )

    ca_cert = None
    if req.with_ca:
        ca_key = _new_key(req.key)
        ca_name = _x509_name(f"{req.org or req.common_name} Signing CA"[:64], req)
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(ca_name)
            .issuer_name(ca_name)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start)
            .not_valid_after(now + _dt.timedelta(days=req.days + 365))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=False,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start)
            .not_valid_after(now + _dt.timedelta(days=req.days))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(leaf_ku(False), critical=True)
            .add_extension(eku, critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
            )
        )
        signing_key = ca_key
    else:
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start)
            .not_valid_after(now + _dt.timedelta(days=req.days))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(leaf_ku(True), critical=True)
            .add_extension(eku, critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        )
        signing_key = key
    if req.email:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.RFC822Name(req.email)]), critical=False)
    leaf = builder.sign(signing_key, hashes.SHA256())
    return key, leaf, ([ca_cert] if ca_cert is not None else [])


def _serialize_p12(name: str, key, cert, cas: list, password: str) -> bytes:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import pkcs12

    enc = serialization.BestAvailableEncryption(password.encode("utf-8"))
    return pkcs12.serialize_key_and_certificates(name.encode("utf-8")[:64], key, cert, cas or None, enc)


def _safe(name: str, default: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in " -_").strip() or default


@router.post("/ids/generate", response_model=ToolResult)
def generate_id(req: GenerateIdRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Create a new digital ID (optionally chained to a private CA) and add it to the store."""
    from cryptography.hazmat.primitives import serialization

    key, leaf, cas = generate_identity(req)
    p12 = _serialize_p12(req.name or req.common_name, key, leaf, cas, req.password)
    row = _store_id(db, principal.subject, req.name, p12, leaf, cas, "generated", req.make_default)
    safe = _safe(req.common_name, "digital-id")
    outputs = [file_out(store.save_bytes(p12, f"{safe}.p12", "application/x-pkcs12"))]
    data = _id_out(row)
    if cas:
        der = cas[0].public_bytes(serialization.Encoding.DER)
        outputs.append(file_out(store.save_bytes(der, f"{safe} CA.cer", "application/pkix-cert")))
        data["ca_subject"] = cas[0].subject.rfc4514_string()
        data["ca_fingerprint"] = _fingerprint(cas[0])
    warnings = [
        "Keep the .p12 and its password safe; AM PDF Editor never stores the password.",
        "Recipients must add the " + ("CA certificate (.cer)" if cas else "certificate")
        + " to their trusted identities for your signatures to show as trusted.",
    ]
    if (w := vault.durability_warning()) is not None:
        warnings.append(w)
    return ToolResult(outputs=outputs, data=data, warnings=warnings)


class ExportIdRequest(BaseModel):
    id: str
    password: str = ""
    new_password: str | None = None  # re-encrypt the exported copy
    format: Literal["p12", "cer", "pem"] = "p12"

    @field_validator("new_password", mode="before")
    @classmethod
    def _blank(cls, v):
        return _blank_to_none(v)


@router.post("/ids/export", response_model=ToolResult)
def export_id(req: ExportIdRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Export the PKCS#12 (password checked first) or the public certificate chain."""
    from cryptography.hazmat.primitives import serialization

    row = _owner_id(db, principal.subject, req.id)
    p12 = vault.decrypt(row.p12_enc, row.key_id)
    key, cert, cas = parse_p12(p12, req.password)
    safe = _safe(row.name, "digital-id")
    if req.format == "cer":
        sf = store.save_bytes(cert.public_bytes(serialization.Encoding.DER), f"{safe}.cer", "application/pkix-cert")
    elif req.format == "pem":
        bundle = "".join(_pem(c) for c in [cert, *cas]).encode("ascii")
        sf = store.save_bytes(bundle, f"{safe}.pem", "application/x-pem-file")
    else:
        if req.new_password is not None:
            if len(req.new_password) < MIN_ID_PASSWORD:
                raise HTTPException(status_code=422, detail=f"new_password needs at least {MIN_ID_PASSWORD} characters")
            p12 = _serialize_p12(row.name, key, cert, cas, req.new_password)
        sf = store.save_bytes(p12, f"{safe}.p12", "application/x-pkcs12")
    return ToolResult(outputs=[file_out(sf)], data={"id": row.id, "format": req.format})


class ChangePasswordRequest(BaseModel):
    id: str
    password: str = ""
    new_password: str = Field(min_length=MIN_ID_PASSWORD)


@router.post("/ids/change-password", response_model=ToolResult)
def change_password(
    req: ChangePasswordRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    """Re-encrypt the stored PKCS#12 under a new password (the old one must be right)."""
    row = _owner_id(db, principal.subject, req.id)
    key, cert, cas = parse_p12(vault.decrypt(row.p12_enc, row.key_id), req.password)
    row.p12_enc, row.key_id = vault.encrypt(_serialize_p12(row.name, key, cert, cas, req.new_password))
    return ToolResult(data=_id_out(row))


# ---- trusted identities -----------------------------------------------------------------------


def _trust_out(row: TrustedCertificate) -> dict[str, Any]:
    return {
        "id": row.id,
        "subject": row.subject,
        "common_name": row.common_name,
        "issuer": row.issuer,
        "serial": row.serial,
        "not_before": iso(row.not_before),
        "not_after": iso(row.not_after),
        "expired": row.not_after < utcnow(),
        "fingerprint": row.fingerprint,
        "is_ca": row.is_ca,
        "trust_signatures": row.trust_signatures,
        "trust_certified_documents": row.trust_certified_documents,
        "trust_dynamic_content": row.trust_dynamic_content,
        "trust_javascript": row.trust_javascript,
        "source": row.source,
        "created_at": iso(row.created_at),
    }


class TrustImportRequest(BaseModel):
    cert_file_id: str | None = None
    from_signed_pdf_file_id: str | None = None
    file_id: str | None = None  # auto-detected: a signed PDF or a certificate file
    password: str | None = None  # of an encrypted signed PDF
    include_chain: bool = False  # from a PDF: also trust the embedded root certificates
    trust: TrustFlags = Field(default_factory=TrustFlags)

    @model_validator(mode="before")
    @classmethod
    def _lift_flat(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        trust = dict(data.get("trust") or {})
        for k in ("signatures", "certified_documents", "dynamic_content", "javascript"):
            flat = f"trust_{k}"
            if flat in data:
                trust.setdefault(k, data.pop(flat))
        data["trust"] = trust
        for k in ("cert_file_id", "from_signed_pdf_file_id", "file_id", "password"):
            data[k] = _blank_to_none(data.get(k))
        return data


def _certs_from_pdf(data: bytes, password: str | None, include_chain: bool) -> list:
    reader = _reader_for(data, password)
    sigs = list(reader.embedded_signatures)
    if not sigs:
        raise HTTPException(status_code=400, detail="The PDF has no signatures to take certificates from")
    out = []
    for s in sigs:
        try:
            out.append(_from_asn1(s.signer_cert))
        except Exception:  # noqa: BLE001
            continue
        if include_chain:
            for c in _embedded_certs(s)[1:]:
                if c.subject == c.issuer:
                    out.append(c)
    return out


@router.post("/trust", response_model=ToolResult)
def trust_import(req: TrustImportRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Add certificates (from a cert file or a signed PDF's signers) to the trusted identities."""
    from cryptography.hazmat.primitives import serialization

    fid = req.from_signed_pdf_file_id or req.cert_file_id or req.file_id
    if not fid:
        raise HTTPException(status_code=400, detail="Provide cert_file_id or from_signed_pdf_file_id")
    sf = store.get(fid)
    data = sf.fs_path.read_bytes()
    is_pdf = req.from_signed_pdf_file_id is not None or (req.cert_file_id is None and b"%PDF" in data[:1024])
    certs = _certs_from_pdf(data, req.password, req.include_chain) if is_pdf else load_certificates(data)
    owner = principal.subject
    added, skipped, warnings = [], [], []
    seen: set[str] = set()
    for c in certs:
        info = cert_info(c)
        fp = info["fingerprint"]
        if fp in seen:
            continue
        seen.add(fp)
        existing = db.scalar(
            select(TrustedCertificate).where(TrustedCertificate.owner == owner, TrustedCertificate.fingerprint == fp)
        )
        if existing is not None:
            skipped.append({"subject": info["subject"], "reason": "already trusted", "id": existing.id})
            continue
        if info["expired"]:
            warnings.append(f"{info['common_name'] or info['subject']}: certificate has expired")
        row = TrustedCertificate(
            owner=owner,
            subject=info["subject"][:1000],
            common_name=(info["common_name"] or "")[:255] or None,
            issuer=info["issuer"][:1000],
            serial=info["serial"][:80],
            not_before=to_naive_utc(c.not_valid_before_utc),
            not_after=to_naive_utc(c.not_valid_after_utc),
            fingerprint=fp,
            is_ca=info["is_ca"],
            cert_der=c.public_bytes(serialization.Encoding.DER),
            trust_signatures=req.trust.signatures,
            trust_certified_documents=req.trust.certified_documents,
            trust_dynamic_content=req.trust.dynamic_content,
            trust_javascript=req.trust.javascript,
            source=(("signed PDF: " if is_pdf else "") + sf.name)[:255],
        )
        try:
            with db.begin_nested():  # savepoint: a concurrent duplicate must not undo earlier rows
                db.add(row)
        except IntegrityError:
            skipped.append({"subject": info["subject"], "reason": "already trusted", "id": None})
            continue
        added.append(_trust_out(row))
    return ToolResult(data={"added": added, "skipped": skipped, "count": len(added)}, warnings=warnings)


@router.get("/trust")
def trust_list(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    rows = sorted(trust_rows(db, principal.subject), key=lambda r: r.created_at)
    return {"certificates": [_trust_out(r) for r in rows], "count": len(rows)}


def _owner_trust(db: Session, owner: str, trust_id: str) -> TrustedCertificate:
    row = db.get(TrustedCertificate, trust_id)
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail="Trusted certificate not found")
    return row


@router.delete("/trust/{trust_id}")
def trust_delete(trust_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    db.delete(_owner_trust(db, principal.subject, trust_id))
    return {"deleted": trust_id}


class TrustUpdateRequest(BaseModel):
    id: str
    trust: TrustFlags


@router.post("/trust/update", response_model=ToolResult)
def trust_update(req: TrustUpdateRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    row = _owner_trust(db, principal.subject, req.id)
    row.trust_signatures = req.trust.signatures
    row.trust_certified_documents = req.trust.certified_documents
    row.trust_dynamic_content = req.trust.dynamic_content
    row.trust_javascript = req.trust.javascript
    return ToolResult(data=_trust_out(row))


class TrustExportRequest(BaseModel):
    ids: list[str] | None = None  # None -> every trusted certificate


@router.post("/trust/export", response_model=ToolResult)
def trust_export(req: TrustExportRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Write the trusted identities as one PEM bundle (with a comment line per certificate)."""
    from cryptography import x509

    rows = trust_rows(db, principal.subject)
    if req.ids is not None:
        wanted = set(req.ids)
        rows = [r for r in rows if r.id in wanted]
    if not rows:
        raise HTTPException(status_code=404, detail="No trusted certificates to export")
    parts = []
    for r in rows:
        c = x509.load_der_x509_certificate(r.cert_der)
        parts.append(f"# {r.subject}\n# SHA-256 {r.fingerprint}\n{_pem(c)}")
    sf = store.save_bytes("\n".join(parts).encode("utf-8"), "trusted-identities.pem", "application/x-pem-file")
    return ToolResult(outputs=[file_out(sf)], data={"count": len(rows)})


@router.get("/config")
def certs_config():
    """What the server is configured with (no secrets)."""
    return {
        "tsa_url": cert_settings.tsa_url or None,
        "store_key": vault.source(),
        "store_warning": vault.durability_warning(),
        "allow_private_urls": cert_settings.cert_allow_private_urls,
        "min_id_password": MIN_ID_PASSWORD,
    }


# ---- LDAP certificate directories (Acrobat "Directory Servers") --------------------------------
#
# Search an organisation's directory for a colleague's certificate (to encrypt for them or to trust
# their signatures). Every request resolves the host and connects to the vetted IP (private and
# loopback addresses are refused unless FOLIO_CERT_ALLOW_PRIVATE_URLS), with short timeouts, a size
# limit and the user's text escaped into the filter. Results are kept for a short while so a result
# can be imported by fingerprint without trusting certificate bytes the browser sends back.

_HOST_RE = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$")
_DN_RE = re.compile(r"^[^\x00-\x1f]{0,500}$")
LDAP_CONNECT_TIMEOUT = 5
LDAP_RECEIVE_TIMEOUT = 10
LDAP_MAX_RESULTS = 50
_SEARCH_CACHE_TTL = 15 * 60


class _Limiter:
    """Sliding-window limit per owner on directory searches (one process)."""

    def __init__(self, limit: int, window: float) -> None:
        import collections
        import threading

        self.limit, self.window = limit, window
        self._hits: dict[str, collections.deque] = {}
        self._lock = threading.Lock()
        self._deque = collections.deque

    def hit(self, key: str) -> None:
        import time

        now = time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, self._deque())
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                raise HTTPException(status_code=429, detail="Too many directory searches; wait a minute and try again")
            q.append(now)
            if len(self._hits) > 20_000:
                for k in [k for k, v in self._hits.items() if not v][:5_000]:
                    self._hits.pop(k, None)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


directory_limiter = _Limiter(30, 60)
_found: dict[tuple[str, str, str], tuple[float, bytes]] = {}  # (owner, directory, fingerprint) -> (time, DER)


def _remember(owner: str, directory_id: str, fp: str, der: bytes) -> None:
    import time

    now = time.monotonic()
    if len(_found) > 5_000:
        for k in [k for k, (t, _d) in _found.items() if now - t > _SEARCH_CACHE_TTL][:2_000] or list(_found)[:1_000]:
            _found.pop(k, None)
    _found[(owner, directory_id, fp)] = (now, der)


def _recall(owner: str, directory_id: str, fp: str) -> bytes | None:
    import time

    hit = _found.get((owner, directory_id, fp))
    if hit is None or time.monotonic() - hit[0] > _SEARCH_CACHE_TTL:
        return None
    return hit[1]


def _check_ldap_host(host: str) -> str:
    """Syntax check of a directory host name or IP literal (no DNS lookup)."""
    import ipaddress

    h = (host or "").strip().strip("[]")
    try:
        ipaddress.ip_address(h)
        is_ip = True
    except ValueError:
        is_ip = False
    if not is_ip and not _HOST_RE.match(h):
        raise HTTPException(status_code=422, detail="Enter a host name or IP address (no scheme, path or port)")
    return h


def _vet_ldap_host(host: str) -> str:
    """Resolve the directory host and return the address to connect to (refusing private ones)."""
    import ipaddress

    from .. import netsafety

    h = _check_ldap_host(host)
    low = h.lower().rstrip(".")
    try:
        ipaddress.ip_address(h)
        ips = [h]
    except ValueError:
        if (low == "localhost" or low.endswith((".localhost", ".local", ".internal"))) and not (
            cert_settings.cert_allow_private_urls
        ):
            raise HTTPException(status_code=400, detail="The directory host is a private or local address") from None
        try:
            ips = netsafety.resolve_host(h)
        except netsafety.UnsafeURL as e:
            raise HTTPException(status_code=502, detail=f"Could not resolve the directory host {h}") from e
    if not ips:
        raise HTTPException(status_code=502, detail=f"Could not resolve the directory host {h}")
    if not cert_settings.cert_allow_private_urls and not all(netsafety.is_public_address(ip) for ip in ips):
        raise HTTPException(
            status_code=400,
            detail="The directory host is a private or local address. An administrator can allow internal "
            "directories with FOLIO_CERT_ALLOW_PRIVATE_URLS=true.",
        )
    return ips[0]


class DirectoryIn(BaseModel):
    id: str | None = None  # update this directory instead of adding one
    name: str = Field(min_length=1, max_length=120)
    host: str = Field(min_length=1, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65535)
    base_dn: str = Field(default="", max_length=500)
    bind_dn: str | None = Field(default=None, max_length=500)
    bind_password: str | None = Field(default=None, max_length=500)  # None keeps the stored one, "" clears it
    use_ssl: bool = False

    @field_validator("name", "base_dn", "bind_dn")
    @classmethod
    def _clean(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if not _DN_RE.match(v):
            raise ValueError("control characters are not allowed")
        return v


def _directory_out(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "host": row.host,
        "port": row.port,
        "base_dn": row.base_dn,
        "bind_dn": row.bind_dn,
        "has_password": row.bind_password_enc is not None,
        "use_ssl": row.use_ssl,
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
    }


def _owner_directory(db: Session, owner: str, directory_id: str) -> Any:
    from ..models.certificates import CertDirectory

    if not re.fullmatch(r"[0-9a-f-]{36}", directory_id or ""):
        raise HTTPException(status_code=404, detail="Directory not found")
    row = db.get(CertDirectory, directory_id)
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail="Directory not found")
    return row


@router.get("/directories")
def directory_list(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from ..models.certificates import CertDirectory

    rows = db.scalars(
        select(CertDirectory).where(CertDirectory.owner == principal.subject).order_by(CertDirectory.created_at)
    ).all()
    return {"directories": [_directory_out(r) for r in rows], "count": len(rows),
            "allow_private": cert_settings.cert_allow_private_urls}  # fmt: skip


@router.post("/directories", response_model=ToolResult)
def directory_save(req: DirectoryIn, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Add (or, with ``id``, update) an LDAP directory server."""
    from ..models.certificates import CertDirectory

    host = _check_ldap_host(req.host)
    owner = principal.subject
    if req.id:
        row = _owner_directory(db, owner, req.id)
    else:
        n = db.scalar(select(func.count()).select_from(CertDirectory).where(CertDirectory.owner == owner)) or 0
        if n >= 25:
            raise HTTPException(status_code=409, detail="You can keep up to 25 directory servers")
        row = CertDirectory(owner=owner)
        db.add(row)
    row.name = req.name
    row.host = host
    row.use_ssl = req.use_ssl
    row.port = req.port or (636 if req.use_ssl else 389)
    row.base_dn = req.base_dn
    row.bind_dn = req.bind_dn or None
    if req.bind_password is not None:
        if req.bind_password == "":
            row.bind_password_enc, row.key_id = None, None
        else:
            row.bind_password_enc, row.key_id = vault.encrypt(req.bind_password.encode("utf-8"))
    db.flush()
    warnings = []
    if row.bind_dn and not row.use_ssl and row.bind_password_enc is not None:
        warnings.append(
            "The bind password is sent unencrypted without SSL/TLS (LDAPS); enable it if the server supports it"
        )
    return ToolResult(data=_directory_out(row), warnings=warnings)


@router.delete("/directories/{directory_id}")
def directory_delete(directory_id: str, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    db.delete(_owner_directory(db, principal.subject, directory_id))
    return {"deleted": directory_id}


class DirectorySearch(BaseModel):
    query: str = Field(min_length=1, max_length=100)
    limit: int = Field(default=20, ge=1, le=LDAP_MAX_RESULTS)


def ldap_filter(query: str) -> str:
    """``(|(mail=*q*)(cn=*q*))`` with the query escaped (RFC 4515), so it can never change the filter."""
    from ldap3.utils.conv import escape_filter_chars

    q = escape_filter_chars(query.strip())
    return f"(|(mail=*{q}*)(cn=*{q}*))"


def _first(values: Any) -> str | None:
    if isinstance(values, list | tuple):
        values = values[0] if values else None
    if isinstance(values, bytes):
        values = values.decode("utf-8", "replace")
    return str(values) if values not in (None, "") else None


def _ldap_search(row: Any, ip: str, flt: str, limit: int) -> list[dict[str, Any]]:
    """Bind and search; returns ldap3's response entries. Errors become 502s with the server's message."""
    import ssl

    import ldap3
    from ldap3.core.exceptions import LDAPException

    tls = ldap3.Tls(validate=ssl.CERT_REQUIRED, valid_names=[row.host]) if row.use_ssl else None
    server = ldap3.Server(ip, port=row.port, use_ssl=row.use_ssl, tls=tls, connect_timeout=LDAP_CONNECT_TIMEOUT,
                          get_info=ldap3.NONE)  # fmt: skip
    password = vault.decrypt(row.bind_password_enc, row.key_id or "").decode("utf-8") if row.bind_password_enc else None
    conn = None
    try:
        conn = ldap3.Connection(
            server,
            user=row.bind_dn or None,
            password=password,
            auto_bind=True,
            read_only=True,
            receive_timeout=LDAP_RECEIVE_TIMEOUT,
            raise_exceptions=False,
        )
        conn.search(
            row.base_dn or "",
            flt,
            search_scope=ldap3.SUBTREE,
            attributes=["cn", "mail", "userCertificate;binary", "userSMIMECertificate"],
            size_limit=limit,
            time_limit=LDAP_RECEIVE_TIMEOUT,
        )
        return [e for e in (conn.response or []) if e.get("type") == "searchResEntry"]
    except LDAPException as e:
        raise HTTPException(status_code=502, detail=f"Directory {row.name}: {type(e).__name__}: {e}"[:400]) from e
    except OSError as e:
        raise HTTPException(status_code=502, detail=f"Could not reach directory {row.name}: {e}"[:400]) from e
    finally:
        if conn is not None:
            try:
                conn.unbind()
            except Exception:  # noqa: BLE001
                pass


def _entry_certs(entry: dict[str, Any]) -> list:
    from cryptography import x509

    raw = entry.get("raw_attributes") or {}
    blobs: list[bytes] = []
    for key, vals in raw.items():
        if key.lower().split(";")[0] in ("usercertificate", "usersmimecertificate"):
            blobs.extend(v for v in (vals if isinstance(vals, list) else [vals]) if isinstance(v, bytes | bytearray))
    out = []
    for b in blobs[:10]:
        try:
            out.append(x509.load_der_x509_certificate(bytes(b)))
        except Exception:  # noqa: BLE001 - PKCS#7 (userSMIMECertificate) or junk
            try:
                out.extend(load_certificates(bytes(b))[:5])
            except HTTPException:
                continue
    return out


@router.post("/directories/{directory_id}/search", response_model=ToolResult)
def directory_search(
    directory_id: str,
    req: DirectorySearch,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Find people by name or e-mail and return the certificates the directory publishes for them."""
    owner = principal.subject
    row = _owner_directory(db, owner, directory_id)
    directory_limiter.hit(owner)
    ip = _vet_ldap_host(row.host)
    entries = _ldap_search(row, ip, ldap_filter(req.query), req.limit)
    trusted = {t.fingerprint for t in trust_rows(db, owner)}
    results: list[dict[str, Any]] = []
    from cryptography.hazmat.primitives import serialization

    for e in entries:
        attrs = e.get("attributes") or {}
        cn, mail = _first(attrs.get("cn")), _first(attrs.get("mail"))
        certs = _entry_certs(e)
        if not certs:
            results.append({"dn": e.get("dn"), "cn": cn, "mail": mail, "certificate": None})
            continue
        for c in certs:
            info = cert_info(c)
            _remember(owner, row.id, info["fingerprint"], c.public_bytes(serialization.Encoding.DER))
            results.append({
                "dn": e.get("dn"), "cn": cn, "mail": mail,
                "certificate": {
                    "subject": info["subject"], "common_name": info["common_name"],
                    "email": info["email"] or mail, "issuer": info["issuer"], "serial": info["serial"],
                    "not_before": info["not_before"], "not_after": info["not_after"], "expired": info["expired"],
                    "fingerprint": info["fingerprint"], "key_usage": info["key_usage"],
                    "trusted": info["fingerprint"] in trusted, "pem": _pem(c),
                },
            })  # fmt: skip
    return ToolResult(data={"directory": _directory_out(row), "query": req.query, "results": results,
                            "count": len(results), "truncated": len(entries) >= req.limit})  # fmt: skip


class DirectoryImport(BaseModel):
    fingerprint: str = Field(min_length=10, max_length=100)
    trust: TrustFlags = Field(default_factory=TrustFlags)


@router.post("/directories/{directory_id}/import", response_model=ToolResult)
def directory_import(
    directory_id: str,
    req: DirectoryImport,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Add a certificate from the latest search of this directory to the trusted identities."""
    from cryptography import x509

    owner = principal.subject
    row = _owner_directory(db, owner, directory_id)
    fp = req.fingerprint.strip().upper()
    der = _recall(owner, row.id, fp)
    if der is None:
        raise HTTPException(status_code=404, detail="That certificate is not in a recent search result; search again")
    cert = x509.load_der_x509_certificate(der)
    existing = db.scalar(
        select(TrustedCertificate).where(TrustedCertificate.owner == owner, TrustedCertificate.fingerprint == fp)
    )
    if existing is not None:
        return ToolResult(data={"added": None, "existing": _trust_out(existing)}, warnings=["Already trusted"])
    info = cert_info(cert)
    trusted = TrustedCertificate(
        owner=owner,
        subject=info["subject"][:1000],
        common_name=(info["common_name"] or "")[:255] or None,
        issuer=info["issuer"][:1000],
        serial=info["serial"][:80],
        not_before=to_naive_utc(cert.not_valid_before_utc),
        not_after=to_naive_utc(cert.not_valid_after_utc),
        fingerprint=fp,
        is_ca=info["is_ca"],
        cert_der=der,
        trust_signatures=req.trust.signatures,
        trust_certified_documents=req.trust.certified_documents,
        trust_dynamic_content=req.trust.dynamic_content,
        trust_javascript=req.trust.javascript,
        source=f"LDAP: {row.name}"[:255],
    )
    try:
        with db.begin_nested():
            db.add(trusted)
    except IntegrityError:
        return ToolResult(data={"added": None}, warnings=["Already trusted"])
    warnings = [f"{info['common_name'] or info['subject']}: certificate has expired"] if info["expired"] else []
    return ToolResult(data={"added": _trust_out(trusted)}, warnings=warnings)
