"""Teams & enterprise administration tables (see ``app.tools.teams``).

* ``Organization``  a team workspace. ``owner_user_id`` is the billing owner: their plan decides how
  many seats the organization has (``plans.LIMITS[tier]["team_seats"]``). ``settings`` holds
  ``{require_mfa, allowed_email_domains, sso: {provider_id, domain, enforce, verify_token, verified,
  verified_at}}``.
* ``Membership``    one row per (org, user) with a role (owner | admin | member | billing) and whether
  the member holds one of the org's seats (a seat shares the owner's plan with the member).
* ``Invitation``    an emailed invitation. Only the SHA-256 of the token is stored.
* ``TeamAuditEvent`` an append-only admin audit trail (one row per mutating action).
* ``SharedResource`` the org-scope flag registry: "this template/stamp/action/policy/redaction-code
  set is shared with my organization". Other modules read it through ``teams.shared_refs``.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, TypeDecorator, UniqueConstraint, cast
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class UserIdType(TypeDecorator):
    """A user id stored as text.

    The hosted Postgres tables were created with VARCHAR user ids (hyphenated), so binding them as
    ``uuid`` fails there ("operator does not exist: character varying = uuid"). On SQLite the value
    is stored like ``Uuid(as_uuid=False)`` stores ``users.id`` (32 hex digits), so plain joins with
    ``users.id`` keep working; on Postgres those joins go through :func:`user_id_matches`.
    Values read back are always the hyphenated form.
    """

    impl = String(36)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        v = str(value).strip().lower()
        hexed = v.replace("-", "")
        if dialect.name == "sqlite" and len(hexed) == 32 and all(c in "0123456789abcdef" for c in hexed):
            return hexed
        return v

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        v = str(value).strip().lower()
        h = v.replace("-", "")
        if len(h) == 32 and all(c in "0123456789abcdef" for c in h):
            return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
        return value


def user_id_matches(db, user_id_col, other_col):
    """``users.id = <text user id column>`` for any database (Postgres needs the uuid as text)."""
    bind = db.get_bind()
    if bind.dialect.name == "postgresql":
        return cast(user_id_col, String) == other_col
    return user_id_col == other_col


_UserId = UserIdType()


class Organization(Base):
    __tablename__ = "team_orgs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    owner_user_id: Mapped[str] = mapped_column(_UserId, index=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    # The verified SSO domain (unique: one organization per domain), for the login-page lookup.
    sso_domain: Mapped[str | None] = mapped_column(String(253), nullable=True, unique=True, index=True)


class Membership(Base):
    __tablename__ = "team_memberships"
    __table_args__ = (UniqueConstraint("org_id", "user_id", name="uq_team_membership"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(_UserId, index=True)
    role: Mapped[str] = mapped_column(String(16), default="member")
    seat_assigned: Mapped[bool] = mapped_column(Boolean, default=False)
    seat_assigned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Invitation(Base):
    __tablename__ = "team_invitations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    org_id: Mapped[str] = mapped_column(String(36), index=True)
    email: Mapped[str] = mapped_column(String(320), index=True)  # stored lower-case
    role: Mapped[str] = mapped_column(String(16), default="member")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    invited_by: Mapped[str] = mapped_column(_UserId)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    send_count: Mapped[int] = mapped_column(Integer, default=0)
    delivered: Mapped[bool] = mapped_column(Boolean, default=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    accepted_by: Mapped[str | None] = mapped_column(_UserId, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TeamAuditEvent(Base):
    __tablename__ = "team_audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(36), index=True)
    actor_user_id: Mapped[str | None] = mapped_column(_UserId, nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str | None] = mapped_column(String(320), nullable=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


# The spec calls the audit table "AuditEvent"; keep that name importable too.
AuditEvent = TeamAuditEvent


class SharedResource(Base):
    __tablename__ = "team_shared_resources"
    __table_args__ = (UniqueConstraint("org_id", "kind", "ref_id", name="uq_team_shared_ref"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    org_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    ref_id: Mapped[str] = mapped_column(String(128))
    label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    shared_by: Mapped[str] = mapped_column(_UserId)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
