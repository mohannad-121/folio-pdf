"""Security policy and redaction code tables (see ``app.tools.policies``).

Rows are scoped by ``owner`` (the principal subject: a user id or ``ip:<addr>`` for anonymous use).

* :class:`SecurityPolicy` is a reusable "Protect" recipe (Acrobat's *Security Policies*): the kind
  (password, certificate or AM PDF Editor-managed) and its settings as JSON (passwords, permissions,
  encryption algorithm, recipients' certificates).
* :class:`PolicyApplication` is the audit trail of every document a policy was applied to.
* :class:`PolicyDocument` is the registry of documents protected with an AM PDF Editor-managed policy: the
  document id embedded in the file (XMP ``folio:docId`` and the catalog's ``/FolioPolicy``), its
  intended recipients, an optional per-document expiry and the revocation state. AM PDF Editor readers
  check it when they open the file; :class:`PolicyDocumentEvent` audits revocations and checks.
* :class:`RedactionCodeSet` is a user-defined set of redaction codes (built-in sets such as US FOIA
  are not stored).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class SecurityPolicy(Base):
    """A saved security policy. ``settings_json`` holds the validated ``PolicySettings``."""

    __tablename__ = "security_policies"
    __table_args__ = (UniqueConstraint("owner", "name", name="uq_security_policy_owner_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(1000), default="")
    kind: Mapped[str] = mapped_column(String(16))  # "password" | "certificate" | "folio"
    settings_json: Mapped[str] = mapped_column(Text, default="{}")
    applied_count: Mapped[int] = mapped_column(Integer, default=0)
    last_applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class PolicyApplication(Base):
    """One document protected with a policy (name and SHA-256 of the protected output)."""

    __tablename__ = "security_policy_applications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    policy_id: Mapped[str] = mapped_column(String(64), index=True)  # custom uuid or built-in id
    policy_name: Mapped[str] = mapped_column(String(120))
    document_name: Mapped[str] = mapped_column(String(255))
    output_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RedactionCodeSet(Base):
    """A custom redaction code set; ``codes_json`` is a list of ``{"code", "description"}``."""

    __tablename__ = "redaction_code_sets"
    __table_args__ = (UniqueConstraint("owner", "name", name="uq_redaction_code_set_owner_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(1000), default="")
    codes_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class RecipientCertificate(Base):
    """A certificate the owner has encrypted for, so encryption reports can name the recipients.

    A certificate-encrypted PDF only carries each recipient's issuer and serial number (the CMS
    ``IssuerAndSerialNumber``); this directory maps them back to the subject.
    """

    __tablename__ = "security_policy_recipients"
    __table_args__ = (UniqueConstraint("owner", "fingerprint", name="uq_policy_recipient_owner_fp"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    fingerprint: Mapped[str] = mapped_column(String(100))  # SHA-256, colon separated hex
    serial: Mapped[str] = mapped_column(String(80))
    subject: Mapped[str] = mapped_column(String(1000))
    der_b64: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PolicyDocument(Base):
    """A document protected with an AM PDF Editor-managed policy (the policy is re-evaluated on every check)."""

    __tablename__ = "security_policy_documents"

    doc_id: Mapped[str] = mapped_column(String(64), primary_key=True)  # secrets.token_hex(16)
    policy_id: Mapped[str] = mapped_column(String(64), index=True)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    document_name: Mapped[str] = mapped_column(String(255), default="")
    output_sha256: Mapped[str] = mapped_column(String(64), default="")
    recipients: Mapped[list] = mapped_column(JSON, default=list)  # lower-case e-mails or user ids
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_reason: Mapped[str] = mapped_column(String(500), default="")
    check_count: Mapped[int] = mapped_column(Integer, default=0)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PolicyDocumentEvent(Base):
    """Audit trail for registry documents: issued, revoked, unrevoked, denied checks."""

    __tablename__ = "security_policy_document_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    doc_id: Mapped[str] = mapped_column(String(64), index=True)
    policy_id: Mapped[str] = mapped_column(String(64), index=True)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    action: Mapped[str] = mapped_column(String(32))  # issued | revoked | unrevoked | denied
    actor: Mapped[str] = mapped_column(String(255), default="")
    detail: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
