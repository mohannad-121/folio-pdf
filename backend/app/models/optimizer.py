"""Saved PDF Optimizer settings (``app.tools.optimizer``).

A preset is a named, complete ``OptimizerSettings`` document (JSON), scoped to ``owner``: the user
id, or ``local`` on a single-user server without accounts.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, _uuid, utcnow


class OptimizerPreset(Base):
    __tablename__ = "optimizer_presets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(120))
    #: JSON object: ``OptimizerSettings.model_dump()``.
    settings: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
