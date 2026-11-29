"""Action Wizard tables: saved multi-step actions and runtime-configured watched folders.

Rows are scoped by ``owner`` (the principal subject: a user id, or ``ip:<addr>`` for anonymous use;
the desktop app runs as ``ip:127.0.0.1``). An action's steps and output settings are stored as JSON
documents exactly as the API accepts them (see ``app.tools.actions``), so the format can grow new
step options without a migration.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class SavedAction(Base):
    """A reusable sequence of tool calls (Acrobat's "Action Wizard" action, stored as JSON)."""

    __tablename__ = "saved_actions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    # [{endpoint, options, input_mode, stop_on_error, label, enabled}, ...]
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    # {naming, zip, zip_name}
    output: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Built-in sample this action was installed from (None for user-made / imported actions).
    source: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class WatchFolder(Base):
    """A folder the background poller watches; new files are run through ``action_id``.

    Only used when ``FOLIO_WATCH_FOLDERS`` is empty (the environment list is authoritative).
    """

    __tablename__ = "action_watch_folders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    path: Mapped[str] = mapped_column(String(1024))
    action_id: Mapped[str] = mapped_column(String(36), index=True)
    output_path: Mapped[str] = mapped_column(String(1024))
    pattern: Mapped[str] = mapped_column(String(120), default="*.pdf")
    delete_source: Mapped[bool] = mapped_column(Boolean, default=False)
    poll_seconds: Mapped[int] = mapped_column(Integer, default=10)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
