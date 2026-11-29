"""Cloud storage connections (see ``app.tools.connectors``).

``owner`` is the account that connected the storage: the user id, or ``local`` on a single-user
server without accounts. OAuth tokens are stored only as a Fernet ciphertext (``token_enc``);
``key_id`` names the key that encrypted them so a changed key gives a clear "reconnect" error.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, _uuid, utcnow


class CloudConnection(Base):
    __tablename__ = "cloud_connections"
    __table_args__ = (UniqueConstraint("owner", "provider", name="uq_cloud_connection_owner_provider"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    account_id: Mapped[str | None] = mapped_column(String(320), nullable=True)
    account_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    account_name: Mapped[str | None] = mapped_column(String(320), nullable=True)
    token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    key_id: Mapped[str] = mapped_column(String(32))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    scope: Mapped[str | None] = mapped_column(Text, nullable=True)
    needs_reconnect: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class CloudAuthState(Base):
    """A pending OAuth authorization (single use, expires after a few minutes)."""

    __tablename__ = "cloud_auth_states"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the state value
    owner: Mapped[str] = mapped_column(String(80), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    verifier_enc: Mapped[bytes] = mapped_column(LargeBinary)  # PKCE code_verifier, encrypted
    redirect_uri: Mapped[str] = mapped_column(Text)
    return_to: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
