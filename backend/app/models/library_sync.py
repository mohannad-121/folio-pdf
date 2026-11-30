"""Tables for cloud library storage and desktop <-> account library sync.

* ``library_missing_files`` (hosted): library documents whose stored file is gone (rows written to
  an ephemeral disk before cloud storage was turned on). They are listed as unavailable instead of
  failing when opened, and their bytes no longer count towards the quota.
* ``library_sync_accounts`` / ``library_sync_links`` (desktop engine): which AM PDF Editor accounts
  this machine's library was synced with, and for each account the mapping between local and
  cloud documents / folders plus the state both sides had at the last successful sync (the base of
  the three-way merge in :mod:`app.tools.library_sync`).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class LibraryMissingFile(Base):
    __tablename__ = "library_missing_files"

    doc_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LibrarySyncAccount(Base):
    __tablename__ = "library_sync_accounts"

    account_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), default="")
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # True when this machine's library had already been synced with another account when this one
    # first signed in: documents that existed before (or belong to the other account) need consent.
    needs_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")


class LibrarySyncLink(Base):
    __tablename__ = "library_sync_links"
    __table_args__ = (UniqueConstraint("account_id", "kind", "local_id", name="uq_library_sync_link_local"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="doc")  # 'doc' | 'folder'
    local_id: Mapped[str] = mapped_column(String(36), index=True)
    remote_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    # 'linked' (remote_id set) | 'approved' (consented upload, not done yet) | 'excluded' (never upload)
    state: Mapped[str] = mapped_column(String(12), default="linked")
    local_version: Mapped[int] = mapped_column(Integer, default=0)
    remote_version: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    # Metadata both sides agreed on at the last sync: name, folder/parent (remote id), starred, tags, trashed.
    base: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
