"""Font library table: which downloadable families each owner added to "My fonts".

The font files themselves are a server-wide cache under ``<data_dir>/fonts/<family_id>/`` (see
``app.tools.fonts``); a row here only records that ``owner`` (a user id, ``"local"`` on a
single-user install, or ``ip:<addr>`` for anonymous use) picked that family.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class InstalledFont(Base):
    __tablename__ = "installed_fonts"
    __table_args__ = (UniqueConstraint("owner", "family_id", name="uq_installed_font_owner_family"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    family_id: Mapped[str] = mapped_column(String(64))
    family: Mapped[str] = mapped_column(String(120))
    installed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
