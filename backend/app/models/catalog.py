"""Catalog index metadata (see ``app.tools.catalog``).

Only the *description* of each full-text index lives in the main database. The index itself (the
SQLite FTS5 tables and the per-document bookkeeping) is a separate SQLite file per owner under
``<data_dir>/catalog/``, and the indexed PDFs are copied next to it so they outlive the upload
sweep. Rows are scoped by ``owner`` (the principal subject: a user id or ``ip:<addr>``).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class CatalogIndex(Base):
    """One searchable collection of PDFs. ``options_json`` holds the validated ``IndexOptions``."""

    __tablename__ = "catalog_indexes"
    __table_args__ = (UniqueConstraint("owner", "name", name="uq_catalog_index_owner_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(1000), default="")
    options_json: Mapped[str] = mapped_column(Text, default="{}")
    doc_count: Mapped[int] = mapped_column(Integer, default=0)  # active (not removed) documents
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    deleted_count: Mapped[int] = mapped_column(Integer, default=0)  # removed, awaiting purge
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)  # stored copies of active documents
    needs_rebuild: Mapped[bool] = mapped_column(Boolean, default=False)  # options changed since build
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    built_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
