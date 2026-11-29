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

from sqlalchemy import Boolean, DateTime, Float, Integer, LargeBinary, String, UniqueConstraint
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
    # Dynamic custom stamps: text drawn over the image at placement time. ``dynamic_template`` uses
    # {name} {title} {organization} {email} {date} {time}; ``text_rect`` is a JSON list
    # [x0, y0, x1, y1] in fractions of the image (top-left origin); ``size`` is the font size in
    # points at the stamp's natural width (144 pt), shrunk to fit; ``colour`` is #RRGGBB.
    dynamic_template: Mapped[str | None] = mapped_column(String(300), nullable=True)
    text_rect: Mapped[str | None] = mapped_column(String(120), nullable=True)
    font: Mapped[str | None] = mapped_column(String(32), nullable=True)
    size: Mapped[float | None] = mapped_column(Float, nullable=True)
    colour: Mapped[str | None] = mapped_column(String(9), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


# Columns added after the table first shipped: (name, DDL type). ``app.tools.stamps`` adds any that
# an existing database lacks (``create_all`` only creates missing tables, never missing columns).
CUSTOM_STAMP_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("dynamic_template", "VARCHAR(300)"),
    ("text_rect", "VARCHAR(120)"),
    ("font", "VARCHAR(32)"),
    ("size", "FLOAT"),
    ("colour", "VARCHAR(9)"),
)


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
