"""Print-production tables: per-user stored trap and flattener presets (see ``app.tools.production``)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class TrapPreset(Base):
    """A named set of trapping parameters, scoped to ``owner`` (user id or ``ip:<addr>``)."""

    __tablename__ = "trap_presets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(100))
    width_pt: Mapped[float] = mapped_column(Float, default=0.25)
    black_width_pt: Mapped[float] = mapped_column(Float, default=0.5)
    join_style: Mapped[str] = mapped_column(String(16), default="miter")
    end_style: Mapped[str] = mapped_column(String(16), default="miter")
    step_threshold: Mapped[float] = mapped_column(Float, default=10.0)
    black_color_limit: Mapped[float] = mapped_column(Float, default=100.0)
    black_density_limit: Mapped[float] = mapped_column(Float, default=1.6)
    sliding_trap_limit: Mapped[float] = mapped_column(Float, default=70.0)
    trap_color_reduction: Mapped[float] = mapped_column(Float, default=100.0)
    extra: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: image trapping options
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class FlattenerPreset(Base):
    """A named transparency-flattener setting (resolutions, text handling, clipping), scoped like trap presets."""

    __tablename__ = "flattener_presets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(100))
    settings: Mapped[str] = mapped_column(Text, default="{}")  # JSON: app.flattener.FlattenOptions fields
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
