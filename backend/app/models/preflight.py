"""Saved custom preflight profiles (``app.tools.preflight``).

A profile is a named list of checks with parameters and severities. Built-in profiles live in
code; this table holds the ones users save, scoped by ``owner`` (user id or ``ip:<addr>``).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, _uuid, utcnow


class PreflightProfile(Base):
    __tablename__ = "preflight_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(String(400), nullable=True)
    #: JSON list of ``{"check": id, "severity": ..., "params": {...}}``.
    checks: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
