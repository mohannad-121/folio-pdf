"""Form distribution tables (Acrobat *Distribute form* / *Track*), see ``app.tools.form_distribution``.

* :class:`FormDistribution` - one form sent out for filling (owner-scoped). The PDF is a snapshot
  copied under ``data_dir/form-distribution`` when it is distributed, so later edits to the
  library document never change what recipients fill in.
* :class:`FormRecipient` - one person asked to fill it, with a personal link token.
* :class:`FormResponse` - the latest response of a recipient (values as JSON, plus the
  submitted PDF when the response was a whole PDF).

Tokens are kept so the owner can copy a link again; lookups go through the SHA-256 hash column.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class FormDistribution(Base):
    __tablename__ = "form_distributions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    owner_name: Mapped[str] = mapped_column(String(200), default="")
    owner_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    library_doc_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    library_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_file_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    file_name: Mapped[str] = mapped_column(String(255), default="form.pdf")
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    fields: Mapped[list] = mapped_column(JSON, default=list)
    deadline: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    allow_resubmit: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_on_response: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FormRecipient(Base):
    __tablename__ = "form_recipients"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    distribution_id: Mapped[str] = mapped_column(String(36), index=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    token: Mapped[str] = mapped_column(String(64))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | opened | responded
    invited_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reminders: Mapped[int] = mapped_column(Integer, default=0)
    email_delivered: Mapped[bool] = mapped_column(Boolean, default=False)


class FormResponse(Base):
    __tablename__ = "form_responses"
    # One response row per recipient: a resubmission updates it, concurrent first submissions
    # cannot create duplicates (see ``_store_submission``).
    __table_args__ = (UniqueConstraint("distribution_id", "recipient_id", name="uq_form_response_recipient"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    distribution_id: Mapped[str] = mapped_column(String(36), index=True)
    recipient_id: Mapped[str] = mapped_column(String(36), index=True)
    format: Mapped[str] = mapped_column(String(16), default="json")  # fdf | xfdf | html | pdf | json
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    file_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    size: Mapped[int] = mapped_column(Integer, default=0)
    submissions: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
