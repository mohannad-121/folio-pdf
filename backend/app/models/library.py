"""Document Library tables (Acrobat Home / Document Cloud storage), see ``app.tools.library``.

Rows are scoped by ``owner``: the signed-in user's id, or ``"local"`` when accounts are disabled
(single-user self-host / desktop). File bytes live on disk under
``<data_dir>/library/<owner-hash>/<doc_id>/v<n>.<ext>`` (outside the swept upload store).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class LibraryFolder(Base):
    __tablename__ = "library_folders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)


class LibraryDocument(Base):
    __tablename__ = "library_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    folder_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(127), default="application/octet-stream")
    size: Mapped[int] = mapped_column(Integer, default=0)  # size of the current version
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    starred: Mapped[bool] = mapped_column(Boolean, default=False)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_opened: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True, default="")


class LibraryVersion(Base):
    __tablename__ = "library_versions"
    __table_args__ = (UniqueConstraint("doc_id", "version", name="uq_library_version_doc_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    doc_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer)
    size: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    note: Mapped[str] = mapped_column(Text, default="")
    # 'upload' | 'save' | 'restore' | 'copy' | 'tool:<id>' | 'share' | 'esign'
    source: Mapped[str] = mapped_column(String(64), default="upload")
