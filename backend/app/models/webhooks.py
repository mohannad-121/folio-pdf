"""Developer platform: the per-owner job-webhook secret (``app.tools.developer``) and account-event
webhook subscriptions (``app.tools.webhooks``).

``owner`` is the principal subject (a user id, or ``ip:<addr>`` on a self-hosted server without
accounts). The secret is kept in clear text because the server needs it to compute the
``X-Folio-Signature`` HMAC of every job webhook it sends.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


class WebhookSecret(Base):
    __tablename__ = "webhook_secrets"

    owner: Mapped[str] = mapped_column(String(80), primary_key=True)
    secret: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class WebhookSubscription(Base):
    """An account-event webhook (``app.tools.webhooks``): POST ``events`` for ``owner`` to ``url``.

    ``owner`` is the library-style owner id (the user id, or ``"local"`` on a server without
    accounts). ``events`` is a JSON list of event names or patterns (``esign.*``, ``*``). The
    secret signs every delivery (``X-Folio-Signature``) and is only shown in full when created or
    rotated. ``last_status`` is the record of the most recent delivery attempt.
    """

    __tablename__ = "webhook_subscriptions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    url: Mapped[str] = mapped_column(String(2048))
    description: Mapped[str] = mapped_column(String(200), default="")
    events: Mapped[list] = mapped_column(JSON, default=list)
    secret: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    last_status: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    last_delivery_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
