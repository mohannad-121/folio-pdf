"""Anonymous free trial grants (see ``app.trial``).

One ``TrialGrant`` per trial: the keyed hashes of the device signals that started it (never the raw
device id, fingerprint or IP address), the root document and the time limits. ``TrialFile`` rows
are the document's chain: the root upload, files merged into it, and every output produced from
it. Rows are deleted by the sweeper once ``expires_at`` (end of the trial window) has passed.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class TrialGrant(Base):
    __tablename__ = "trial_grants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    # HMAC-SHA256 hex of the device id (X-AM-Device header and/or cookie; a second one when they differ).
    device_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    device_hash2: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    fp_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ip_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    root_file_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    session_ends_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class TrialFile(Base):
    """A file in a grant's chain. ``kind``: root | extra (merged into it) | output (produced)."""

    __tablename__ = "trial_files"
    __table_args__ = (UniqueConstraint("grant_id", "file_id", name="uq_trial_files_grant_file"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    grant_id: Mapped[str] = mapped_column(String(36), ForeignKey("trial_grants.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
