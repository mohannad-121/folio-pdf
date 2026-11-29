"""Stamp library tables: per-owner custom stamp categories, custom stamps and the identity used by
dynamic stamps (see ``app.tools.stamps``).

Rows are scoped by ``owner`` (the principal subject: a user id or ``ip:<addr>`` for anonymous use).
Custom stamp artwork lives on disk under ``<data_dir>-stamps/<owner-hash>/`` (outside the swept
upload store; ``FOLIO_STAMPS_DIR`` overrides it); a copy of the PNG is
kept in ``image_png`` so a wiped data folder (or a fresh container on the same database) never
loses a user's stamps.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class StampCategory(Base):
    """A user-defined stamp category (built-in categories are not stored)."""

    __tablename__ = "stamp_categories"
    __table_args__ = (UniqueConstraint("owner", "name", name="uq_stamp_category_owner_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class CustomStamp(Base):
    """A stamp made from an uploaded image or a rendered PDF page (stored as a PNG with alpha)."""

    __tablename__ = "custom_stamps"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    category_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(100))
    filename: Mapped[str] = mapped_column(String(120))  # file name inside the owner's stamp folder
    source_kind: Mapped[str] = mapped_column(String(16), default="image")  # "image" | "pdf"
    source_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    width_px: Mapped[int] = mapped_column(Integer)
    height_px: Mapped[int] = mapped_column(Integer)
    keep_aspect: Mapped[bool] = mapped_column(Boolean, default=True)
    image_png: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class StampIdentity(Base):
    """Who is stamping: fills ``{name}``, ``{title}`` and ``{organization}`` in dynamic stamps."""

    __tablename__ = "stamp_identities"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    title: Mapped[str] = mapped_column(String(200), default="")
    organization: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(320), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
