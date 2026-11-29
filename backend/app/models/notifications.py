"""In-app notifications (see ``app.tools.notifications``). Scoped by ``owner`` like the library."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    kind: Mapped[str] = mapped_column(String(64), default="info")
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(2048), default="")
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
