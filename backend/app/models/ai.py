"""AI Assistant and PDF Spaces tables.

Rows are scoped by ``owner``: the signed-in user's id, ``"local"`` when accounts are disabled
(single-user self-host / desktop), or the anonymous principal subject (``ip:<addr>``). See
``app.ai.common.owner_of``.

* ``AiConversation`` / ``AiMessage`` - chat history keyed by the sha256 of the PDF(s), so a re-upload
  of the same document reopens its conversations.
* ``AiUsage`` - per-owner monthly token usage (quota enforcement).
* ``AiSpace`` and its children - multi-document workspaces (sources, notes, members, threaded
  comments, share links, access requests, custom assistants, engagement events and
  organization-wide shares).
* ``AiSharedAnswer`` - a public, expiring snapshot of one answer (question, answer, cited quotes).

Columns added after a table first shipped are added to existing databases by
:func:`_add_missing_columns` (``ALTER TABLE ... ADD COLUMN``, nullable, idempotent), because
``create_all`` only creates missing tables.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


# ---- assistant ------------------------------------------------------------------------------


class AiConversation(Base):
    __tablename__ = "ai_conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    # sha256 of the PDF (single document) or of the sorted shas joined by "," (several documents)
    file_sha: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    file_shas: Mapped[list[str]] = mapped_column(JSON, default=list)
    file_names: Mapped[list[str]] = mapped_column(JSON, default=list)
    space_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    title: Mapped[str] = mapped_column(String(200), default="New conversation")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AiMessage(Base):
    __tablename__ = "ai_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # user | assistant
    content: Mapped[str] = mapped_column(Text, default="")
    # assistant: [{page, cited_text, rects, file_id, ...}]; user: [] (selection kept in meta)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # assistant answers: 1 = helpful, -1 = not helpful, None / 0 = no rating (added in a later release)
    feedback: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    feedback_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    feedback_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AiSharedAnswer(Base):
    """A public snapshot of one assistant answer (``/ai/shared/<token>``); only the token's sha256 is kept."""

    __tablename__ = "ai_shared_answers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    conversation_id: Mapped[str] = mapped_column(String(36), index=True)
    message_id: Mapped[str] = mapped_column(String(36), index=True)
    question: Mapped[str] = mapped_column(Text, default="")
    answer: Mapped[str] = mapped_column(Text, default="")
    # [{index, page, cited_text, document, turn, timestamp, speaker}]
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    documents: Mapped[list[str]] = mapped_column(JSON, default=list)
    shared_by_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    views: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AiUsage(Base):
    __tablename__ = "ai_usage"
    __table_args__ = (UniqueConstraint("owner", "month", name="uq_ai_usage_owner_month"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    month: Mapped[str] = mapped_column(String(7))  # YYYY-MM (UTC)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)  # what the quota counts
    requests: Mapped[int] = mapped_column(Integer, default=0)


# ---- spaces ---------------------------------------------------------------------------------


class AiSpace(Base):
    __tablename__ = "ai_spaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    owner_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    owner_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    theme: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # {color, icon, logo}
    # {items: [{id, kind, title, body, ...}], generated_at}
    overview: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AiSpaceSource(Base):
    __tablename__ = "ai_space_sources"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("ai_spaces.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # library-doc | upload | url | text | note
    title: Mapped[str] = mapped_column(String(300))
    ref: Mapped[str] = mapped_column(String(2048), default="")  # library doc id, file name or URL
    text_cache: Mapped[str] = mapped_column(String(300), default="")  # relative path of the page-text JSON
    stored_file: Mapped[str] = mapped_column(String(300), default="")  # relative path of the stored PDF
    sha256: Mapped[str] = mapped_column(String(64), default="")
    pages: Mapped[int] = mapped_column(Integer, default=0)
    chars: Mapped[int] = mapped_column(Integer, default=0)
    added_by: Mapped[str] = mapped_column(String(80))
    added_by_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AiSpaceNote(Base):
    __tablename__ = "ai_space_notes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("ai_spaces.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    origin: Mapped[str] = mapped_column(String(16), default="user")  # user | ai
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    author: Mapped[str] = mapped_column(String(80))
    author_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AiSpaceMember(Base):
    __tablename__ = "ai_space_members"
    __table_args__ = (UniqueConstraint("space_id", "email", name="uq_ai_space_member_email"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("ai_spaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(80), index=True, nullable=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    role: Mapped[str] = mapped_column(String(16), default="viewer")  # viewer | reviewer | contributor
    via: Mapped[str] = mapped_column(String(16), default="invite")  # invite | link | request
    invited_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AiSpaceComment(Base):
    __tablename__ = "ai_space_comments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("ai_spaces.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    # what the comment is about: "space", "source:<id>", "note:<id>", "overview:<item id>"
    target: Mapped[str] = mapped_column(String(80), default="space")
    author: Mapped[str] = mapped_column(String(80))
    author_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    body: Mapped[str] = mapped_column(Text)
    mentions: Mapped[list[str]] = mapped_column(JSON, default=list)  # member emails
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AiSpaceShareLink(Base):
    __tablename__ = "ai_space_share_links"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("ai_spaces.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # sha256 of the token
    token_hint: Mapped[str] = mapped_column(String(12), default="")
    role: Mapped[str] = mapped_column(String(16), default="viewer")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(200), nullable=True)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AiSpaceAccessRequest(Base):
    __tablename__ = "ai_space_access_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("ai_spaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(80), index=True)
    email: Mapped[str] = mapped_column(String(320))
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    message: Mapped[str] = mapped_column(Text, default="")
    role: Mapped[str] = mapped_column(String(16), default="viewer")
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | approved | declined
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AiSpaceAssistant(Base):
    __tablename__ = "ai_space_assistants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("ai_spaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(300), default="")
    instructions: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AiSpaceEvent(Base):
    """Engagement: one row per view / question, for the space's stats page."""

    __tablename__ = "ai_space_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("ai_spaces.id", ondelete="CASCADE"), index=True)
    actor: Mapped[str] = mapped_column(String(80), index=True)
    actor_name: Mapped[str | None] = mapped_column(String(320), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))  # view | ask | overview | compare
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AiSpaceOrgShare(Base):
    """Org-wide share ("Everyone in my organization"): every member of ``org_id`` gets ``role`` in the space."""

    __tablename__ = "ai_space_org_shares"
    __table_args__ = (UniqueConstraint("space_id", "org_id", name="uq_ai_space_org_share"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("ai_spaces.id", ondelete="CASCADE"), index=True)
    org_id: Mapped[str] = mapped_column(String(36), index=True)
    org_name: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(16), default="viewer")  # viewer | reviewer | contributor
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ---- additive column migrations ----------------------------------------------------------------

log = logging.getLogger("folio.ai")

# table -> [(column, SQL type)] added after the table first shipped; all nullable
ADDED_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "ai_messages": [("feedback", "SMALLINT"), ("feedback_note", "TEXT"), ("feedback_at", "TIMESTAMP")],
}


@event.listens_for(Base.metadata, "after_create")
def _add_missing_columns(target, connection, **_kw) -> None:  # noqa: ANN001 - SQLAlchemy event signature
    """Add :data:`ADDED_COLUMNS` to tables created by an older release (runs after every ``create_all``)."""
    schema = (connection.get_execution_options().get("schema_translate_map") or {}).get(None)
    try:
        insp = sa_inspect(connection)
    except Exception as e:  # noqa: BLE001
        log.warning("Could not inspect the database for AI column migrations: %s", e)
        return
    for table, cols in ADDED_COLUMNS.items():
        try:
            if not insp.has_table(table, schema=schema):
                continue
            have = {c["name"] for c in insp.get_columns(table, schema=schema)}
        except Exception as e:  # noqa: BLE001
            log.warning("Could not read the columns of %s: %s", table, e)
            continue
        qualified = f'"{schema}"."{table}"' if schema else f'"{table}"'
        for name, sql_type in cols:
            if name in have:
                continue
            try:
                connection.exec_driver_sql(f'ALTER TABLE {qualified} ADD COLUMN "{name}" {sql_type}')
                log.info("Added column %s.%s", table, name)
            except Exception as e:  # noqa: BLE001 - never block startup on an optional column
                log.warning("Could not add column %s.%s: %s", table, name, e)
