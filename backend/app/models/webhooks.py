"""Developer platform: the per-owner webhook signing secret (see ``app.tools.developer``).

``owner`` is the principal subject (a user id, or ``ip:<addr>`` on a self-hosted server without
accounts). The secret is kept in clear text because the server needs it to compute the
``X-Folio-Signature`` HMAC of every job webhook it sends.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


class WebhookSecret(Base):
    __tablename__ = "webhook_secrets"

    owner: Mapped[str] = mapped_column(String(80), primary_key=True)
    secret: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
