"""In-app notifications (the bell in the header), shared by every feature.

Public service API for other modules (stable)::

    from app.tools.notifications import notify
    notify(db, owner, kind, title, body="", link="", data=None) -> Notification

``owner`` is the same owner id the library uses (:func:`app.tools.library.owner_of`: the user id,
or ``"local"`` when accounts are disabled). ``link`` must be an app-relative path (``/library``)
or an absolute ``http(s)`` URL; anything else is dropped. ``notify`` only adds + flushes the row,
the caller's session commits. With ``FOLIO_NOTIFY_EMAIL=1`` and an owner that has an email
address, the notification is also sent through :mod:`app.mailer`: the message is queued on the
session and handed to a background thread only after the caller's transaction commits, so a slow
SMTP server never stalls the calling request and a rolled-back notification is never mailed
(failures are logged, never raised).

Each owner keeps at most ``FOLIO_NOTIFY_MAX_PER_OWNER`` (default 500) notifications; older ones
are pruned on insert.

HTTP API (``/api/notifications``): ``GET /`` (unread first, newest first, paged),
``GET /unread-count``, ``POST /{id}/read``, ``POST /read-all``, ``DELETE /{id}``.
"""

from __future__ import annotations

import html
import logging
import re
import threading

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session

from .. import mailer
from ..auth import Principal, get_principal
from ..config import settings
from ..db import User, get_db, iso, utcnow, valid_uuid
from ..models.notifications import Notification

log = logging.getLogger("folio.notifications")


class NotifySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_NOTIFY_", env_file=".env", extra="ignore")

    email: bool = False  # FOLIO_NOTIFY_EMAIL=1
    max_per_owner: int = 500


notify_settings = NotifySettings()

TOOL_TIERS: dict[str, str] = {"notifications": "free"}
TOOL_LABELS: dict[str, str] = {"notifications": "Notifications"}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/notifications/{notification_id}/read"): "notifications",
    ("POST", "/api/notifications/read-all"): "notifications",
    ("DELETE", "/api/notifications/{notification_id}"): "notifications",
}
NON_TASK_TOOLS: set[str] = {"notifications"}

router = APIRouter(prefix="/api/notifications", tags=["notifications"])

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_KIND = re.compile(r"[^a-z0-9_.:-]+")
# Bidi overrides / isolates and directional marks: they can disguise names in titles.
_BIDI = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_MAIL_KEY = "folio_notify_mail"


def owner_of(principal: Principal) -> str:
    if principal.user is not None:
        return principal.user.id
    return "local" if not settings.accounts_enabled else principal.subject


def notification_owner(principal: Principal = Depends(get_principal)) -> str:
    if settings.accounts_enabled and principal.user is None:
        raise HTTPException(
            status_code=401, detail={"code": "login_required", "message": "Please sign in to continue."}
        )
    return owner_of(principal)


def safe_link(link: str) -> str:
    link = (link or "").strip()
    if not link or len(link) > 2048 or _CTRL.search(link):
        return ""
    if link.startswith("/") and not link.startswith("//") and "\\" not in link:
        return link
    if re.match(r"^https?://[^\s/]+", link, re.IGNORECASE):
        return link
    return ""


def _absolute(link: str) -> str:
    if link.startswith("/"):
        return settings.public_url.rstrip("/") + link
    return link


def _email_for(db: Session, owner: str) -> str | None:
    uid = valid_uuid(owner)
    user = db.get(User, uid) if uid else None
    return user.email if user is not None and user.email and mailer.is_valid_email(user.email) else None


def _queue_email(db: Session, n: Notification) -> None:
    """Build the message now (the owner lookup needs the session); send after commit."""
    to = _email_for(db, n.owner)
    if not to:
        return
    link = _absolute(n.link) if n.link else ""
    text = n.title + ("\n\n" + n.body if n.body else "") + (f"\n\nOpen: {link}" if link else "")
    text += "\n\nYou receive this because notification emails are enabled on this AM PDF Editor server."
    body_html = (
        f"<p><strong>{html.escape(n.title)}</strong></p>"
        + (f"<p>{html.escape(n.body)}</p>" if n.body else "")
        + (f'<p><a href="{html.escape(link, quote=True)}">Open in AM PDF Editor</a></p>' if link else "")
    )
    db.info.setdefault(_MAIL_KEY, []).append((n.owner, to, n.title, text, body_html))


def _deliver(messages: list[tuple[str, str, str, str, str]]) -> None:
    for owner, to, subject, text, body_html in messages:
        try:
            mailer.send(to, subject, text, html=body_html)
        except Exception as e:  # noqa: BLE001 - email is best effort
            log.warning("Notification email to owner %s failed: %s", owner, e)


def _spawn(messages: list[tuple[str, str, str, str, str]]) -> None:
    """Send queued messages off the request thread (tests replace this to run inline)."""
    threading.Thread(target=_deliver, args=(messages,), name="notify-mail", daemon=True).start()


@event.listens_for(Session, "after_commit")
def _send_after_commit(session: Session) -> None:
    messages = session.info.pop(_MAIL_KEY, None)
    if messages:
        _spawn(messages)


@event.listens_for(Session, "after_transaction_end")
def _drop_uncommitted(session: Session, transaction) -> None:
    # Runs after after_commit; anything still queued belongs to a rolled-back transaction.
    if transaction.parent is None:
        session.info.pop(_MAIL_KEY, None)


def notify(
    db: Session,
    owner: str,
    kind: str,
    title: str,
    body: str = "",
    link: str = "",
    data: dict | None = None,
    email: bool = True,
) -> Notification:
    """Create a notification for ``owner`` (see the module docstring)."""
    n = Notification(
        owner=str(owner)[:80],
        kind=(_KIND.sub("-", (kind or "info").lower()).strip("-") or "info")[:64],
        title=_BIDI.sub("", _CTRL.sub("", title or "")).strip()[:300] or "Notification",
        body=_BIDI.sub("", _CTRL.sub("", body or "")).strip()[:5000],
        link=safe_link(link),
        data=dict(data or {}),
        created=utcnow(),
    )
    db.add(n)
    db.flush()
    _prune(db, n.owner)
    if email and notify_settings.email:
        _queue_email(db, n)
    return n


def _prune(db: Session, owner: str) -> None:
    keep = max(1, notify_settings.max_per_owner)
    total = db.scalar(select(func.count()).select_from(Notification).where(Notification.owner == owner)) or 0
    if total <= keep:
        return
    old_ids = db.scalars(
        select(Notification.id)
        .where(Notification.owner == owner)
        .order_by(Notification.created.desc(), Notification.id.desc())
        .offset(keep)
    ).all()
    if old_ids:
        db.query(Notification).filter(Notification.id.in_(old_ids)).delete(synchronize_session=False)
        db.flush()


def notification_out(n: Notification) -> dict:
    return {
        "id": n.id,
        "kind": n.kind,
        "title": n.title,
        "body": n.body,
        "link": n.link,
        "read": n.read_at is not None,
        "read_at": iso(n.read_at),
        "created": iso(n.created),
        "data": n.data or {},
    }


def _unread(db: Session, owner: str) -> int:
    q = (
        select(func.count())
        .select_from(Notification)
        .where(Notification.owner == owner, Notification.read_at.is_(None))
    )
    return int(db.scalar(q) or 0)


@router.get("")
@router.get("/", include_in_schema=False)
def list_notifications(
    page: int = Query(default=1, ge=1, le=100000),
    page_size: int = Query(default=20, ge=1, le=100),
    unread_only: bool = False,
    owner: str = Depends(notification_owner),
    db: Session = Depends(get_db),
):
    N = Notification
    q = select(N).where(N.owner == owner)
    if unread_only:
        q = q.where(N.read_at.is_(None))
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(
        q.order_by(N.read_at.is_not(None), N.created.desc(), N.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "items": [notification_out(n) for n in rows],
        "total": int(total),
        "unread": _unread(db, owner),
        "page": page,
        "page_size": page_size,
    }


@router.get("/unread-count")
def unread_count(owner: str = Depends(notification_owner), db: Session = Depends(get_db)):
    return {"unread": _unread(db, owner)}


def _get(db: Session, owner: str, notification_id: str) -> Notification:
    nid = valid_uuid(notification_id)
    n = db.get(Notification, nid) if nid else None
    if n is None or n.owner != owner:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Notification not found."})
    return n


@router.post("/read-all")
def read_all(owner: str = Depends(notification_owner), db: Session = Depends(get_db)):
    res = db.execute(
        update(Notification)
        .where(Notification.owner == owner, Notification.read_at.is_(None))
        .values(read_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    return {"updated": res.rowcount or 0, "unread": 0}


@router.post("/{notification_id}/read")
def mark_read(notification_id: str, owner: str = Depends(notification_owner), db: Session = Depends(get_db)):
    n = _get(db, owner, notification_id)
    if n.read_at is None:
        n.read_at = utcnow()
        db.flush()
    return {**notification_out(n), "unread": _unread(db, owner)}


@router.delete("/{notification_id}")
def delete_notification(notification_id: str, owner: str = Depends(notification_owner), db: Session = Depends(get_db)):
    n = _get(db, owner, notification_id)
    db.delete(n)
    db.flush()
    return {"deleted": True, "id": notification_id, "unread": _unread(db, owner)}
