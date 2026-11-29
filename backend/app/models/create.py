"""Document template library (see ``app.tools.create``).

Rows are scoped by ``owner`` (the principal subject: a user id or ``ip:<addr>`` for anonymous use).
The template file lives on disk under ``<data_dir>/templates/<owner-hash>/`` because the file store
sweeps uploads after their TTL; a copy of the bytes is also kept in ``content`` so a wiped data
folder (or a fresh container on the same database) never loses a user's templates.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class DocumentTemplate(Base):
    """A reusable PDF (form) or DOCX (docxtpl) template saved by a user."""

    __tablename__ = "create_templates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(500), default="")
    kind: Mapped[str] = mapped_column(String(8))  # "pdf" | "docx"
    filename: Mapped[str] = mapped_column(String(120))  # file name inside the owner's template folder
    source_name: Mapped[str] = mapped_column(String(255), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # JSON: PDF form fields ([{name, type, ...}]) or DOCX placeholders ([{name, type: "variable"}]).
    fields_json: Mapped[str] = mapped_column(Text, default="[]")
    content: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # Mirror of the teams sharing registry (app.tools.teams, kind "template"): whether the owner
    # shares this template with an organization, and the first such organization. The registry
    # stays the source of truth; ``list_templates`` refreshes these columns.
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    org_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


# Columns added after the table first shipped: (name, DDL). ``app.tools.create`` adds any that an
# existing database lacks (``create_all`` only creates missing tables, never missing columns).
TEMPLATE_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("shared", "BOOLEAN DEFAULT FALSE"),
    ("org_id", "VARCHAR(36)"),
)
