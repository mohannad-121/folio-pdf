"""Certificate tables: the per-owner digital ID store and trusted identities (see
``app.tools.certificates``).

Rows are scoped by ``owner`` (the principal subject: a user id or ``ip:<addr>`` for anonymous use).

* :class:`DigitalId` keeps the user's PKCS#12 exactly as it was uploaded or generated (still
  protected by the user's own password, which is never stored), additionally encrypted at rest with
  the server's certificate-store key (Fernet, AES-128-CBC + HMAC-SHA256). ``key_id`` records which
  store key encrypted it so a key change produces a clear error instead of garbage.
* :class:`TrustedCertificate` keeps a DER certificate plus the Acrobat-style trust settings used
  when validating signatures.
* :class:`CertDirectory` is an LDAP server searched for recipients' certificates; its bind password
  is encrypted with the same store key.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class DigitalId(Base):
    """A signing identity (certificate + private key) held in the encrypted ID store."""

    __tablename__ = "cert_digital_ids"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(120))
    subject: Mapped[str] = mapped_column(String(1000))
    common_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    issuer: Mapped[str] = mapped_column(String(1000))
    serial: Mapped[str] = mapped_column(String(80))
    not_before: Mapped[datetime] = mapped_column(DateTime)
    not_after: Mapped[datetime] = mapped_column(DateTime)
    key_type: Mapped[str] = mapped_column(String(32))
    key_usage: Mapped[str] = mapped_column(Text, default="[]")  # JSON list of key usage / EKU names
    fingerprint: Mapped[str] = mapped_column(String(100), index=True)  # SHA-256, colon separated hex
    self_signed: Mapped[bool] = mapped_column(Boolean, default=False)
    chain_length: Mapped[int] = mapped_column(Integer, default=1)
    source: Mapped[str] = mapped_column(String(16), default="imported")  # "imported" | "generated"
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    key_id: Mapped[str] = mapped_column(String(16))  # which store key encrypted p12_enc
    p12_enc: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TrustedCertificate(Base):
    """A trusted identity (trust anchor) and what it is trusted for."""

    __tablename__ = "cert_trusted"
    __table_args__ = (UniqueConstraint("owner", "fingerprint", name="uq_cert_trusted_owner_fp"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    subject: Mapped[str] = mapped_column(String(1000))
    common_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    issuer: Mapped[str] = mapped_column(String(1000))
    serial: Mapped[str] = mapped_column(String(80))
    not_before: Mapped[datetime] = mapped_column(DateTime)
    not_after: Mapped[datetime] = mapped_column(DateTime)
    fingerprint: Mapped[str] = mapped_column(String(100))
    is_ca: Mapped[bool] = mapped_column(Boolean, default=False)
    cert_der: Mapped[bytes] = mapped_column(LargeBinary)
    trust_signatures: Mapped[bool] = mapped_column(Boolean, default=True)
    trust_certified_documents: Mapped[bool] = mapped_column(Boolean, default=False)
    trust_dynamic_content: Mapped[bool] = mapped_column(Boolean, default=False)
    trust_javascript: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class CertDirectory(Base):
    """An LDAP directory server searched for other people's certificates (Acrobat's "Directory
    Servers"). The bind password is encrypted at rest with the ID store's Fernet key (``key_id``)."""

    __tablename__ = "cert_directories"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(120))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer, default=389)
    base_dn: Mapped[str] = mapped_column(String(500), default="")
    bind_dn: Mapped[str | None] = mapped_column(String(500), nullable=True)
    bind_password_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    key_id: Mapped[str | None] = mapped_column(String(16), nullable=True)  # store key of bind_password_enc
    use_ssl: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
