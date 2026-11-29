"""E-signature agreement tables (Acrobat Sign style), see ``app.tools.esign`` and ``app.esign``.

Rows are scoped by ``owner``: the signed-in sender's user id, or ``"local"`` when accounts are
disabled (single-user self-host / desktop). Document snapshots, signature images, attachments and
the finished PDFs live on disk under ``<data_dir>/esign/<owner-hash>/<agreement-id>/`` (outside the
swept upload store). Recipient links carry an HMAC token that is never stored: only its sha256 is.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class EsignAgreement(Base):
    __tablename__ = "esign_agreements"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(255))
    message: Mapped[str] = mapped_column(Text, default="")
    # draft | out_for_signature | completed | cancelled | expired | declined
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    doc_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # library document
    doc_version: Mapped[int | None] = mapped_column(Integer, nullable=True)  # version snapshotted at send
    doc_name: Mapped[str] = mapped_column(String(255), default="")
    original_sha256: Mapped[str] = mapped_column(String(64), default="")
    signed_sha256: Mapped[str] = mapped_column(String(64), default="")
    page_sizes: Mapped[list] = mapped_column(JSON, default=list)  # [[w, h], ...] displayed points
    routing: Mapped[str] = mapped_column(String(16), default="sequential")  # sequential | parallel | hybrid
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    reminder_policy: Mapped[dict] = mapped_column(JSON, default=dict)  # {every_days, until}
    last_reminder_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ended_reason: Mapped[str] = mapped_column(Text, default="")  # cancel / decline reason
    final_doc_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    audit_doc_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    template_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    bulk_parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    webform_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    locale: Mapped[str] = mapped_column(String(16), default="en")
    sender_name: Mapped[str] = mapped_column(String(200), default="")
    sender_email: Mapped[str] = mapped_column(String(320), default="")
    allow_delegation: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_download: Mapped[bool] = mapped_column(Boolean, default=True)
    callback_url: Mapped[str] = mapped_column(String(2048), default="")
    callback_secret: Mapped[str] = mapped_column(String(200), default="")
    seal_status: Mapped[str] = mapped_column(String(255), default="")
    chain_head: Mapped[str] = mapped_column(String(64), default="")
    audit_seq: Mapped[int] = mapped_column(Integer, default=0)


class EsignParticipant(Base):
    __tablename__ = "esign_participants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    agreement_id: Mapped[str] = mapped_column(String(36), index=True)
    order: Mapped[int] = mapped_column(Integer, default=0)  # stage index
    position: Mapped[int] = mapped_column(Integer, default=0)  # display order / template slot
    label: Mapped[str] = mapped_column(String(80), default="")  # "Signer 1" (templates)
    # signer | approver | acceptor | form_filler | certified_recipient | cc | delegator
    role: Mapped[str] = mapped_column(String(24), default="signer")
    email: Mapped[str] = mapped_column(String(320))
    name: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(32), default="")
    auth_method: Mapped[str] = mapped_column(String(16), default="email")  # email|access_code|email_otp|sms_otp|account
    access_code_hash: Mapped[str] = mapped_column(String(200), default="")
    # waiting | notified | viewed | signed | approved | declined | delegated | bounced
    status: Mapped[str] = mapped_column(String(16), default="waiting", index=True)
    token_nonce: Mapped[str] = mapped_column(String(64), default="")
    token_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    session_hash: Mapped[str] = mapped_column(String(64), default="")
    session_expires: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    otp_hash: Mapped[str] = mapped_column(String(64), default="")
    otp_expires: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    otp_attempts: Mapped[int] = mapped_column(Integer, default=0)
    otp_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    auth_failures: Mapped[int] = mapped_column(Integer, default=0)
    consent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    viewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_reminded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(400), default="")
    delegated_to_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    delegated_from_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    private_message: Mapped[str] = mapped_column(Text, default="")
    decline_reason: Mapped[str] = mapped_column(Text, default="")
    can_delegate: Mapped[bool] = mapped_column(Boolean, default=True)


class EsignField(Base):
    __tablename__ = "esign_fields"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    agreement_id: Mapped[str] = mapped_column(String(36), index=True)
    participant_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    # signature|initials|date_signed|full_name|email|company|title|text|checkbox|radio|dropdown|attachment|stamp
    type: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(80), default="")
    label: Mapped[str] = mapped_column(String(200), default="")
    page: Mapped[int] = mapped_column(Integer, default=1)  # 1-based
    rect: Mapped[list] = mapped_column(JSON, default=list)  # [x0, y0, x1, y1] displayed points, top-left origin
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    read_only: Mapped[bool] = mapped_column(Boolean, default=False)
    options: Mapped[list] = mapped_column(JSON, default=list)
    validation: Mapped[dict] = mapped_column(JSON, default=dict)  # {regex, max_len, format}
    conditional: Mapped[dict] = mapped_column(JSON, default=dict)  # {field_id, equals}
    font_size: Mapped[float] = mapped_column(Float, default=0)  # 0 = fit to the box
    value: Mapped[str] = mapped_column(Text, default="")
    anchor: Mapped[bool] = mapped_column(Boolean, default=False)  # placed over a {{text tag}}
    filled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)


class EsignAuditEntry(Base):
    __tablename__ = "esign_audit"
    __table_args__ = (UniqueConstraint("agreement_id", "seq", name="uq_esign_audit_seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agreement_id: Mapped[str] = mapped_column(String(36), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    event: Mapped[str] = mapped_column(String(48))
    actor: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(320), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(400), default="")
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64), default="")
    hash_chain: Mapped[str] = mapped_column(String(64), default="")


class EsignTemplate(Base):
    __tablename__ = "esign_templates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(255))
    doc_id: Mapped[str] = mapped_column(String(36))
    message: Mapped[str] = mapped_column(Text, default="")
    routing: Mapped[str] = mapped_column(String(16), default="sequential")
    participants: Mapped[list] = mapped_column(JSON, default=list)  # [{label, role, order, auth_method, email?, name?}]
    fields: Mapped[list] = mapped_column(JSON, default=list)  # [{participant: index, type, page, rect, ...}]
    expires_in_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reminders: Mapped[dict] = mapped_column(JSON, default=dict)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EsignWebForm(Base):
    __tablename__ = "esign_webforms"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    template_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    # Public by design (it is published on websites); unguessable, compared in constant time.
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    password_hash: Mapped[str] = mapped_column(String(200), default="")
    counter_signers: Mapped[list] = mapped_column(JSON, default=list)  # [{email, name, auth_method}]
    max_submissions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    submissions: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EsignBulkSend(Base):
    __tablename__ = "esign_bulk"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    template_id: Mapped[str] = mapped_column(String(36))
    name: Mapped[str] = mapped_column(String(255), default="")
    csv_name: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(16), default="processing")  # processing | completed | failed
    total: Mapped[int] = mapped_column(Integer, default=0)
    created_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[list] = mapped_column(JSON, default=list)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EsignVerification(Base):
    """A pending email check (web form visitors prove their address before an agreement exists)."""

    __tablename__ = "esign_verifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    purpose: Mapped[str] = mapped_column(String(16), default="webform")
    ref: Mapped[str] = mapped_column(String(36), index=True)
    email: Mapped[str] = mapped_column(String(320))
    name: Mapped[str] = mapped_column(String(200), default="")
    code_hash: Mapped[str] = mapped_column(String(64))
    expires: Mapped[datetime] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    ip: Mapped[str] = mapped_column(String(64), default="")
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EsignWorkflow(Base):
    """A reusable routing recipe (Acrobat Sign "custom workflow").

    ``steps``: ``[{role, recipient_slot, auth_method, order?, condition?: {field, op, value}}]``.
    ``document_slots``: ``[{key, label, template_id?, required}]``. ``locked`` says which defaults a
    sender may not change when starting it (``{message, expiry, auth}`` booleans). ``post_actions``:
    ``{email_copies: [emails], webhook_url}``.
    """

    __tablename__ = "esign_workflows"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(String(2000), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    expires_in_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    steps: Mapped[list] = mapped_column(JSON, default=list)
    document_slots: Mapped[list] = mapped_column(JSON, default=list)
    locked: Mapped[dict] = mapped_column(JSON, default=dict)
    cc: Mapped[list] = mapped_column(JSON, default=list)
    post_actions: Mapped[dict] = mapped_column(JSON, default=dict)
    runs: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EsignWorkflowRun(Base):
    """An agreement started from a workflow: per-participant step conditions and post actions."""

    __tablename__ = "esign_workflow_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workflow_id: Mapped[str] = mapped_column(String(36), index=True)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    agreement_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    # [{participant_id, step, condition}]: conditions are evaluated when the step before finishes.
    steps: Mapped[list] = mapped_column(JSON, default=list)
    post_actions: Mapped[dict] = mapped_column(JSON, default=dict)
    post_actions_done: Mapped[bool] = mapped_column(Boolean, default=False)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EsignBranding(Base):
    """Signing-experience branding for one sender (``owner``) or one organization (``org_id``)."""

    __tablename__ = "esign_branding"
    __table_args__ = (UniqueConstraint("scope_key", name="uq_esign_branding_scope"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    scope_key: Mapped[str] = mapped_column(String(120))  # "owner:<owner>" | "org:<org id>"
    owner: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    org_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    company_name: Mapped[str] = mapped_column(String(200), default="")
    logo_file_key: Mapped[str] = mapped_column(String(64), default="")
    accent_color: Mapped[str] = mapped_column(String(7), default="")
    email_footer: Mapped[str] = mapped_column(String(1000), default="")
    redirect_url: Mapped[str] = mapped_column(String(2000), default="")
    updated_by: Mapped[str] = mapped_column(String(80), default="")
    updated: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
