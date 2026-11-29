"""Sharing & shared review (Acrobat *Share*, *Shared review*, link sharing and activity tracking).

A share link points at a **library** document (``app.tools.library``) and always serves its
*current* version, so a document the owner keeps editing is never out of date for reviewers.
Sharing an upload (``file_id``) first imports it into the owner's library (source ``share``).

Owner API (signed-in user, or the single local owner when accounts are disabled)::

    POST   /api/share/links                       create a link (+ email personal invitations)
    GET    /api/share/links?doc_id=|file_id=      the owner's links with stats
    GET    /api/share/links/{id}                  one link
    PATCH  /api/share/links/{id}                  access, expiry, password, audience, invitees...
    DELETE /api/share/links/{id}                  revoke
    POST   /api/share/links/{id}/remind           email reviewers that have not completed
    GET    /api/share/links/{id}/comments         every review comment (with reviewer emails)
    POST   /api/share/links/{id}/comments         owner comment / reply
    POST   /api/share/links/{id}/comments/{cid}/resolve
    POST   /api/share/links/{id}/merge            write review comments into a new library version
    GET    /api/share/links/{id}/activity         events + per-reviewer status
    GET    /api/share/links/{id}/qr.svg           QR code of the link
    GET    /api/share/shared-with-me              links shared with the signed-in user's email

Public API (no account needed; ``token`` is the link token or a personal invitation token)::

    GET    /api/share/public/{token}              metadata (401 password_required, 410 expired...)
    POST   /api/share/public/{token}/unlock       password -> short-lived signed session
    GET    /api/share/public/{token}/file         current version (inline; ?download=1 if allowed)
    GET    /api/share/public/{token}/pages/{n}/render   PNG of a page (no-download viewing)
    GET    /api/share/public/{token}/comments     every reviewer's comments (?since= for polling)
    POST   /api/share/public/{token}/comments     add a comment / reply
    PATCH  /api/share/public/{token}/comments/{cid}  edit own comment
    DELETE /api/share/public/{token}/comments/{cid}  delete own comment
    GET    /api/share/public/{token}/reviewers/me
    POST   /api/share/public/{token}/reviewers/me            identify (name + email)
    POST   /api/share/public/{token}/reviewers/me/complete   mark review complete
    POST   /api/share/public/{token}/events       record ``printed`` / ``downloaded``

Security notes:

* Tokens are ``secrets.token_urlsafe(32)`` and looked up through their SHA-256 hash. Reviewer
  identity tokens are only stored hashed.
* Passwords are hashed with ``hashlib.scrypt``; 10 bad passwords lock the link for
  ``FOLIO_SHARE_LOCKOUT_MINUTES``. An unlock returns an HMAC-signed session (cookie *and* body,
  for clients that cannot use cookies, sent back as ``X-Share-Session``) bound to the link and its
  password version, so changing the password ends every session.
* Every public endpoint is rate limited per client IP (in-memory token bucket).
* ``allow_download = false`` hides the download button, refuses ``?download=1`` and serves the file
  inline with ``X-Folio-Download: denied`` (the viewer then uses server-side page renders). This is
  a deterrent, not DRM: anyone who can see a page can still capture its pixels.
* Audience ``invited-only`` needs a personal invitation token (or a signed-in account whose email
  was invited); ``signed-in`` needs an account when accounts are enabled (a single-user server
  without accounts treats it like ``anyone-with-link``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import io
import logging
import math
import re
import secrets
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import mailer
from ..auth import Principal, client_ip, get_principal
from ..config import settings
from ..db import get_db, iso, to_naive_utc, utcnow, valid_uuid
from ..models.library import LibraryDocument
from ..models.share import ReviewComment, ShareEvent, ShareInvite, ShareLink, ShareReviewer
from ..storage import store
from .library import doc_out, library_owner, queue_event, service
from .notifications import notify, notify_settings

log = logging.getLogger("folio.share")


class ShareSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_SHARE_", env_file=".env", extra="ignore")

    secret: str = ""  # HMAC key for unlock sessions; generated under data_dir/share when empty
    session_minutes: int = 120
    rate_burst: int = 300
    rate_per_second: float = 5.0
    comment_burst: int = 40
    comment_per_second: float = 0.5
    unlock_burst: int = 20
    unlock_per_second: float = 0.2
    password_attempts: int = 10
    lockout_minutes: int = 15
    max_invitees: int = 100
    max_comments_per_link: int = 5000
    remind_cooldown_minutes: int = 10
    comment_notify_minutes: int = 5


share_settings = ShareSettings()

# ---- plan gating ------------------------------------------------------------------------------

TOOL_TIERS: dict[str, str] = {"share": "free", "share-public": "free", "shared-review-merge": "plus"}
TOOL_LABELS: dict[str, str] = {
    "share": "Share links",
    "share-public": "Shared document access",
    "shared-review-merge": "Merging shared review comments",
}
_P = "/api/share"
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    **{
        (m, _P + p): "share"
        for m, p in [
            ("POST", "/links"),
            ("PATCH", "/links/{link_id}"),
            ("DELETE", "/links/{link_id}"),
            ("POST", "/links/{link_id}/remind"),
            ("POST", "/links/{link_id}/comments"),
            ("POST", "/links/{link_id}/comments/{comment_id}/resolve"),
        ]
    },
    **{
        (m, _P + p): "share-public"
        for m, p in [
            ("POST", "/public/{token}/unlock"),
            ("POST", "/public/{token}/comments"),
            ("PATCH", "/public/{token}/comments/{comment_id}"),
            ("DELETE", "/public/{token}/comments/{comment_id}"),
            ("POST", "/public/{token}/reviewers/me"),
            ("POST", "/public/{token}/reviewers/me/complete"),
            ("POST", "/public/{token}/events"),
            ("POST", "/public/{token}/open"),
        ]
    },
    ("POST", _P + "/links/{link_id}/merge"): "shared-review-merge",
}
NON_TASK_TOOLS: set[str] = {"share", "share-public"}
FEATURES: dict[str, list[str]] = {
    "free": ["Share links with view / comment access, passwords, expiry and activity tracking"],
    "plus": ["Shared review: merge every reviewer's comments back into your PDF"],
}

router = APIRouter(prefix="/api/share", tags=["share"])

Access = Literal["view", "comment", "edit-copy"]
Audience = Literal["anyone-with-link", "invited-only", "signed-in"]
CommentType = Literal["note", "highlight", "strikeout", "underline", "freetext", "ink"]

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f؜‎‏‪-‮⁦-⁩]")
_RENDER_WIDTHS = (400, 600, 800, 1000, 1200, 1600, 2000)


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _clean(s: str | None, limit: int) -> str:
    return _CTRL.sub("", s or "").strip()[:limit]


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_token() -> tuple[str, str]:
    t = secrets.token_urlsafe(32)
    return t, _hash_token(t)


def public_url(token: str) -> str:
    return f"{settings.public_url.rstrip('/')}/s/{token}"


# ---- secrets / passwords / sessions ---------------------------------------------------------------

_secret_lock = threading.Lock()
_secret_cache: dict[str, bytes] = {}


def _secret() -> bytes:
    if share_settings.secret:
        return share_settings.secret.encode("utf-8")
    key = str(settings.data_dir.resolve())
    with _secret_lock:
        if key in _secret_cache:
            return _secret_cache[key]
        d = settings.data_dir / "share"
        d.mkdir(parents=True, exist_ok=True)
        p = d / "secret.key"
        if not p.is_file():
            p.write_text(secrets.token_hex(32), encoding="utf-8")
        val = p.read_text(encoding="utf-8").strip().encode("utf-8")
        _secret_cache[key] = val
        return val


_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    b64 = base64.urlsafe_b64encode
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${b64(salt).decode()}${b64(dk).decode()}"


def verify_password(pw: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        want = base64.urlsafe_b64decode(dk)
        got = hashlib.scrypt(
            pw.encode("utf-8"), salt=base64.urlsafe_b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(want)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, want)


def _session_sig(link: ShareLink, exp: int) -> str:
    msg = f"{link.id}|{exp}|{link.password_version}".encode()
    return hmac.new(_secret(), msg, hashlib.sha256).hexdigest()


def make_session(link: ShareLink) -> tuple[str, int]:
    exp = int(time.time()) + share_settings.session_minutes * 60
    return f"{exp}.{_session_sig(link, exp)}", exp


def check_session(link: ShareLink, value: str | None) -> bool:
    if not value or "." not in value or len(value) > 200:
        return False
    exp_s, _, sig = value.partition(".")
    if not exp_s.isdigit() or int(exp_s) < time.time():
        return False
    return hmac.compare_digest(sig, _session_sig(link, int(exp_s)))


def _cookie_key(prefix: str, link: ShareLink) -> str:
    return f"{prefix}_{link.id.replace('-', '')[:16]}"


def _cookie_secure() -> bool:
    return settings.public_url.lower().startswith("https://")


def _set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(),
        path="/api/share/public",
    )


# ---- rate limiting ------------------------------------------------------------------------------


class TokenBucket:
    """Tiny in-memory token bucket keyed by (scope, client)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: OrderedDict[tuple[str, str], tuple[float, float]] = OrderedDict()

    def take(self, scope: str, key: str, burst: int, rate: float, cost: float = 1.0) -> float:
        """Consume ``cost`` tokens; returns 0 when allowed, else the seconds to wait."""
        now = time.monotonic()
        k = (scope, key)
        with self._lock:
            tokens, ts = self._buckets.pop(k, (float(burst), now))
            tokens = min(float(burst), tokens + (now - ts) * rate)
            if tokens >= cost:
                self._buckets[k] = (tokens - cost, now)
                wait = 0.0
            else:
                self._buckets[k] = (tokens, now)
                wait = (cost - tokens) / rate if rate > 0 else 60.0
            while len(self._buckets) > 20000:
                self._buckets.popitem(last=False)
        return wait

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


limiter = TokenBucket()


def _limit(request: Request, scope: str, burst: int, rate: float) -> None:
    wait = limiter.take(scope, client_ip(request), burst, rate)
    if wait > 0:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "rate_limited",
                "message": "Too many requests. Please slow down.",
                "retry_after": math.ceil(wait),
            },
            headers={"Retry-After": str(math.ceil(wait))},
        )


def public_rate(request: Request) -> None:
    _limit(request, "public", share_settings.rate_burst, share_settings.rate_per_second)


# ---- access resolution --------------------------------------------------------------------------


class Ctx:
    def __init__(
        self, link: ShareLink, doc: LibraryDocument, invite: ShareInvite | None, reviewer: ShareReviewer | None
    ):
        self.link = link
        self.doc = doc
        self.invite = invite
        self.reviewer = reviewer
        self.is_owner = False

    @property
    def can_download(self) -> bool:
        return self.is_owner or bool(self.link.allow_download) or self.link.access == "edit-copy"

    @property
    def can_print(self) -> bool:
        return self.is_owner or bool(self.link.allow_print) or self.link.access == "edit-copy"

    @property
    def can_comment(self) -> bool:
        return self.link.access in ("comment", "edit-copy")


def _now() -> datetime:
    return utcnow()


def _lookup(db: Session, token: str) -> tuple[ShareLink, ShareInvite | None]:
    if not _TOKEN_RE.match(token or ""):
        raise _err(404, "not_found", "This link does not exist.")
    h = _hash_token(token)
    link = db.scalar(select(ShareLink).where(ShareLink.token_hash == h))
    invite = None
    if link is None:
        invite = db.scalar(select(ShareInvite).where(ShareInvite.token_hash == h))
        if invite is None:
            raise _err(404, "not_found", "This link does not exist.")
        if invite.removed_at is not None:
            raise _err(410, "revoked", "Your access to this document was removed.")
        link = db.get(ShareLink, invite.link_id)
        if link is None:
            raise _err(404, "not_found", "This link does not exist.")
    return link, invite


def _check_live(db: Session, link: ShareLink) -> LibraryDocument:
    if link.revoked_at is not None:
        raise _err(410, "revoked", "The owner stopped sharing this document.")
    if link.expires_at is not None and link.expires_at <= _now():
        raise _err(410, "expired", "This link has expired.", expired_at=iso(link.expires_at))
    doc = db.get(LibraryDocument, link.doc_id)
    if doc is None or doc.owner != link.owner or doc.trashed_at is not None:
        raise _err(410, "unavailable", "This document is no longer available.")
    verdict = _policy_verdict(db, doc)
    if verdict is not None:
        state = verdict["state"]
        message = (
            "The owner revoked access to this document."
            if state == "revoked"
            else "This document has expired under its security policy."
        )
        raise _err(410, f"policy_{state}", message)
    return doc


def _policy_verdict(db: Session, doc: LibraryDocument) -> dict | None:
    """An AM PDF Editor-managed security policy that revoked or expired the shared file (see tools.policies)."""
    try:
        from .policies import policy_block
    except Exception:  # noqa: BLE001 - the policies module is optional
        return None
    try:
        return policy_block(db, service.document_path(doc))
    except Exception as e:  # noqa: BLE001 - a registry problem must not take sharing down
        log.warning("Policy check failed for library document %s: %s", doc.id, e)
        return None


_OWNER_COOKIE = "folio_share_owner"


def _owner_mark(owner: str) -> str:
    return hmac.new(_secret(), f"share-owner:{owner}".encode(), hashlib.sha256).hexdigest()


def _is_owner(principal: Principal, link: ShareLink, request: Request | None = None) -> bool:
    """Whether this request comes from the link's owner.

    With accounts on this is the signed-in user. In single-user mode (accounts off) there is no
    identity, so the owner pages hand the browser a signed marker cookie (see :func:`share_owner`);
    a visitor who only holds the public link has no such cookie and is treated as a guest.
    """
    if principal.user is not None:
        return principal.user.id == link.owner
    if settings.accounts_enabled or request is None:
        return False
    mark = request.cookies.get(_OWNER_COOKIE) or ""
    return bool(mark) and hmac.compare_digest(mark, _owner_mark(link.owner))


def share_owner(response: Response, owner: str = Depends(library_owner)) -> str:
    """``library_owner`` plus, in single-user mode, the owner marker cookie used by the public pages."""
    if not settings.accounts_enabled:
        response.set_cookie(
            _OWNER_COOKIE,
            _owner_mark(owner),
            max_age=365 * 24 * 3600,
            httponly=True,
            samesite="lax",
            secure=_cookie_secure(),
            path="/api/share",
        )
    return owner


def _principal_email(principal: Principal) -> str | None:
    e = principal.email if principal.user is not None else None
    return e.strip().lower() if e else None


def _register_failure(db: Session, link: ShareLink) -> None:
    link.failed_attempts = int(link.failed_attempts or 0) + 1
    if link.failed_attempts >= share_settings.password_attempts:
        link.locked_until = _now() + timedelta(minutes=share_settings.lockout_minutes)
        link.failed_attempts = 0
        _event(db, link, "locked", data={})
    db.commit()  # keep the counter even though the request fails


def _check_locked(link: ShareLink) -> None:
    if link.locked_until is not None and link.locked_until > _now():
        wait = int((link.locked_until - _now()).total_seconds()) + 1
        raise HTTPException(
            status_code=423,
            detail={
                "code": "locked",
                "message": "Too many wrong passwords. Try again later.",
                "retry_after": wait,
            },
            headers={"Retry-After": str(wait)},
        )


def try_password(db: Session, link: ShareLink, pw: str) -> bool:
    _check_locked(link)
    if verify_password(pw, link.password_hash):
        if link.failed_attempts:
            link.failed_attempts = 0
        return True
    _register_failure(db, link)
    return False


def resolve(
    db: Session,
    token: str,
    request: Request,
    principal: Principal,
    *,
    check_password: bool = True,
) -> Ctx:
    link, invite = _lookup(db, token)
    doc = _check_live(db, link)
    owner_view = _is_owner(principal, link, request)
    email = _principal_email(principal)
    if invite is None and email:
        invite = db.scalar(
            select(ShareInvite).where(
                ShareInvite.link_id == link.id, ShareInvite.email == email, ShareInvite.removed_at.is_(None)
            )
        )
    if not owner_view:
        if link.audience == "invited-only" and invite is None:
            raise _err(403, "invite_required", "This document is only available to invited people.")
        if link.audience == "signed-in" and settings.accounts_enabled and principal.user is None:
            raise _err(401, "login_required", "Sign in to open this document.")
        if check_password and link.password_hash:
            sess = request.headers.get("x-share-session") or request.cookies.get(_cookie_key("fs", link))
            if not check_session(link, sess):
                pw = request.headers.get("x-share-password")
                if pw is None:
                    _check_locked(link)
                    raise _err(401, "password_required", "This document is protected by a password.")
                if not try_password(db, link, pw[:256]):
                    raise _err(401, "wrong_password", "Wrong password.")
    if invite is not None and principal.user is not None and invite.user_id is None and email == invite.email:
        invite.user_id = principal.user.id
    reviewer = None
    rtoken = request.headers.get("x-share-reviewer") or request.cookies.get(_cookie_key("fr", link))
    if rtoken and len(rtoken) <= 128:
        reviewer = db.scalar(
            select(ShareReviewer).where(
                ShareReviewer.token_hash == _hash_token(rtoken), ShareReviewer.link_id == link.id
            )
        )
    if reviewer is None and principal.user is not None:
        reviewer = db.scalar(
            select(ShareReviewer)
            .where(ShareReviewer.link_id == link.id, ShareReviewer.user_id == principal.user.id)
            .limit(1)
        )
    if reviewer is not None and invite is not None and reviewer.invite_id is None and reviewer.email == invite.email:
        reviewer.invite_id = invite.id
    ctx = Ctx(link, doc, invite, reviewer)
    ctx.is_owner = owner_view
    return ctx


def _ctx_dep(check_password: bool = True):
    def dep(
        token: str,
        request: Request,
        principal: Principal = Depends(get_principal),
        db: Session = Depends(get_db),
        _rl: None = Depends(public_rate),
    ) -> Ctx:
        return resolve(db, token, request, principal, check_password=check_password)

    return dep


public_ctx = _ctx_dep(True)


# ---- events / notifications -----------------------------------------------------------------------


def _visitor(request: Request, principal: Principal) -> str:
    if principal.user is not None:
        return f"u:{principal.user.id}"[:64]
    ip = client_ip(request)
    return "ip:" + hmac.new(_secret(), ip.encode(), hashlib.sha256).hexdigest()[:24]


def _event(
    db: Session,
    link: ShareLink,
    kind: str,
    *,
    reviewer: ShareReviewer | None = None,
    invite: ShareInvite | None = None,
    actor: str = "",
    email: str = "",
    visitor: str = "",
    data: dict | None = None,
) -> ShareEvent:
    ev = ShareEvent(
        link_id=link.id,
        kind=kind,
        reviewer_id=reviewer.id if reviewer else None,
        invite_id=invite.id if invite else (reviewer.invite_id if reviewer else None),
        actor=(actor or (reviewer.name if reviewer else ""))[:200],
        email=(email or (reviewer.email if reviewer else (invite.email if invite else "")))[:320],
        visitor=visitor[:64],
        data=dict(data or {}),
        created=_now(),
    )
    db.add(ev)
    db.flush()
    return ev


def _hook(db: Session, ctx: Ctx, event: str, **extra: Any) -> None:
    """Queue an owner-level webhook event; it is delivered after the request's session commits."""
    try:
        label = _who(ctx) if (ctx.reviewer or ctx.invite) else "Anonymous visitor"
        data: dict[str, Any] = {
            "link_id": ctx.link.id,
            "document": {"id": ctx.doc.id, "name": ctx.doc.name},
            "visitor": label,
        }
        data.update(extra)
        queue_event(db, ctx.link.owner, event, data)
    except Exception:  # noqa: BLE001 - webhooks must never break a public page
        log.exception("Could not queue share webhook %s", event)


def _who(ctx: Ctx) -> str:
    if ctx.reviewer is not None:
        return ctx.reviewer.name
    if ctx.invite is not None:
        return ctx.invite.email
    return "Someone"


def _owner_alert(db: Session, link: ShareLink, kind: str, title: str, body: str = "") -> None:
    """In-app notification for the owner, plus an email when the link asks for activity emails."""
    try:
        notify(db, link.owner, f"share.{kind}", title, body, link=f"/shared?link={link.id}", data={"link_id": link.id})
    except Exception as e:  # noqa: BLE001 - notifications are best effort
        log.warning("share notification failed: %s", e)
        return
    if (
        link.notify_on_activity
        and link.owner_email
        and not notify_settings.email
        and mailer.is_valid_email(link.owner_email)
    ):
        url = f"{settings.public_url.rstrip('/')}/shared?link={link.id}"
        text = f"{title}\n\n{body}\n\nOpen the activity: {url}".strip()
        body_html = (
            f"<p><strong>{html.escape(title)}</strong></p>"
            + (f"<p>{html.escape(body)}</p>" if body else "")
            + f'<p><a href="{html.escape(url, quote=True)}">See the activity in AM PDF Editor</a></p>'
        )
        try:
            mailer.send(link.owner_email, title, text, html=body_html)
        except Exception as e:  # noqa: BLE001 - email is best effort
            log.warning("share activity email failed: %s", e)


_comment_notified: dict[tuple[str, str], float] = {}
_comment_lock = threading.Lock()


def _should_notify_comment(link_id: str, who: str) -> bool:
    now = time.monotonic()
    with _comment_lock:
        last = _comment_notified.get((link_id, who))
        if last is not None and now - last < share_settings.comment_notify_minutes * 60:
            return False
        _comment_notified[(link_id, who)] = now
        if len(_comment_notified) > 10000:
            _comment_notified.clear()
        return True


# ---- invitations / email ------------------------------------------------------------------------


def _fmt_date(dt: datetime | None) -> str:
    return dt.strftime("%d %b %Y") if dt else ""


def _invite_email(
    link: ShareLink, doc: LibraryDocument, invite: ShareInvite, *, reminder: bool = False, note: str = ""
) -> bool:
    url = public_url(invite.token)
    review = link.access != "view"
    who = link.owner_name or "Someone"
    if reminder:
        subject = f"Reminder: {who} is waiting for your review of “{doc.name}”"
    elif review:
        subject = f"{who} invited you to review “{doc.name}”"
    else:
        subject = f"{who} shared “{doc.name}” with you"
    lines = [subject + "."]
    msg = note or link.message
    if msg:
        lines += ["", f"Message from {who}:", msg]
    if link.due_date and review:
        lines += ["", f"Please review by {_fmt_date(link.due_date)}."]
    if link.expires_at:
        lines += ["", f"The link expires on {_fmt_date(link.expires_at)}."]
    lines += ["", f"Open the document: {url}", "", "This link is personal: please do not forward it."]
    text = "\n".join(lines)
    body_html = (
        f"<p>{html.escape(subject)}.</p>"
        + (f"<blockquote>{html.escape(msg)}</blockquote>" if msg else "")
        + (f"<p>Please review by <strong>{_fmt_date(link.due_date)}</strong>.</p>" if link.due_date and review else "")
        + f'<p><a href="{html.escape(url, quote=True)}" style="display:inline-block;padding:10px 18px;'
        f'background:#4f46e5;color:#fff;border-radius:8px;text-decoration:none">'
        f"{'Review document' if review else 'Open document'}</a></p>"
        + "<p style='color:#666;font-size:12px'>This link is personal: please do not forward it.</p>"
    )
    try:
        res = mailer.send(invite.email, subject, text, html=body_html, reply_to=link.owner_email, sender_name=who)
    except ValueError:
        return False
    return res.delivered


def _clean_emails(emails: list[str]) -> list[str]:
    out: list[str] = []
    for e in emails:
        e = (e or "").strip().lower()
        if not e:
            continue
        if not mailer.is_valid_email(e):
            raise _err(400, "invalid_email", f"Invalid email address: {e[:100]}")
        if e not in out:
            out.append(e)
    return out


def _add_invites(db: Session, link: ShareLink, doc: LibraryDocument, emails: list[str]) -> list[ShareInvite]:
    existing = {i.email: i for i in db.scalars(select(ShareInvite).where(ShareInvite.link_id == link.id)).all()}
    active = sum(1 for i in existing.values() if i.removed_at is None)
    added: list[ShareInvite] = []
    for e in emails:
        inv = existing.get(e)
        if inv is not None and inv.removed_at is None:
            continue
        if active + len(added) >= share_settings.max_invitees:
            raise _err(400, "too_many_invitees", f"A link can have at most {share_settings.max_invitees} invitees.")
        if inv is not None:
            inv.removed_at = None
            inv.token, inv.token_hash = _new_token()
            inv.invited_at = _now()
        else:
            tok, th = _new_token()
            inv = ShareInvite(link_id=link.id, email=e, token=tok, token_hash=th, invited_at=_now())
            db.add(inv)
        added.append(inv)
    db.flush()
    for inv in added:
        inv.email_delivered = _invite_email(link, doc, inv)
    return added


# ---- serialisation --------------------------------------------------------------------------------


def _status(link: ShareLink) -> str:
    if link.revoked_at is not None:
        return "revoked"
    if link.expires_at is not None and link.expires_at <= _now():
        return "expired"
    return "active"


def _invite_status(inv: ShareInvite, commented: bool) -> str:
    if inv.removed_at is not None:
        return "removed"
    if inv.completed_at is not None:
        return "completed"
    if commented:
        return "commented"
    if inv.first_opened_at is not None:
        return "opened"
    return "invited"


def invite_out(inv: ShareInvite, commented: bool = False) -> dict:
    return {
        "id": inv.id,
        "email": inv.email,
        "url": public_url(inv.token),
        "status": _invite_status(inv, commented),
        "invited_at": iso(inv.invited_at),
        "first_opened_at": iso(inv.first_opened_at),
        "last_opened_at": iso(inv.last_opened_at),
        "completed_at": iso(inv.completed_at),
        "reminded_at": iso(inv.reminded_at),
        "reminders": inv.reminders or 0,
        "email_delivered": bool(inv.email_delivered),
    }


def _stats(db: Session, link: ShareLink) -> dict:
    rows = db.execute(
        select(
            ShareEvent.kind, func.count(), func.count(func.distinct(ShareEvent.visitor)), func.max(ShareEvent.created)
        )
        .where(ShareEvent.link_id == link.id)
        .group_by(ShareEvent.kind)
    ).all()
    by = {k: (n, u, last) for k, n, u, last in rows}
    comments = (
        db.scalar(
            select(func.count())
            .select_from(ReviewComment)
            .where(ReviewComment.link_id == link.id, ReviewComment.deleted.is_(False))
        )
        or 0
    )
    open_comments = (
        db.scalar(
            select(func.count())
            .select_from(ReviewComment)
            .where(
                ReviewComment.link_id == link.id,
                ReviewComment.deleted.is_(False),
                ReviewComment.parent_id.is_(None),
                ReviewComment.resolved.is_(False),
            )
        )
        or 0
    )
    reviewers = db.scalar(select(func.count()).select_from(ShareReviewer).where(ShareReviewer.link_id == link.id)) or 0
    completed = (
        db.scalar(
            select(func.count())
            .select_from(ShareReviewer)
            .where(ShareReviewer.link_id == link.id, ShareReviewer.completed_at.is_not(None))
        )
        or 0
    )
    lasts = [v[2] for v in by.values() if v[2] is not None]
    return {
        "opens": by.get("opened", (0, 0, None))[0],
        "viewers": by.get("opened", (0, 0, None))[1],
        "downloads": by.get("downloaded", (0, 0, None))[0],
        "prints": by.get("printed", (0, 0, None))[0],
        "comments": int(comments),
        "open_comments": int(open_comments),
        "reviewers": int(reviewers),
        "completed": int(completed),
        "last_activity": iso(max(lasts)) if lasts else None,
    }


def link_out(db: Session, link: ShareLink, doc: LibraryDocument | None = None) -> dict:
    doc = doc or db.get(LibraryDocument, link.doc_id)
    invites = db.scalars(
        select(ShareInvite).where(ShareInvite.link_id == link.id).order_by(ShareInvite.invited_at)
    ).all()
    # Only reviewers bound to an invite (through its personal token or a matching signed-in
    # account) count for that invite; a guest typing an invitee's email does not.
    commenters = set(
        db.scalars(
            select(ShareReviewer.invite_id)
            .join(ReviewComment, ReviewComment.reviewer_id == ShareReviewer.id)
            .where(
                ShareReviewer.link_id == link.id,
                ShareReviewer.invite_id.is_not(None),
                ReviewComment.deleted.is_(False),
            )
        ).all()
    )
    return {
        "id": link.id,
        "doc_id": link.doc_id,
        "name": doc.name if doc else "(deleted document)",
        "document": doc_out(doc) if doc else None,
        "token": link.token,
        "url": public_url(link.token),
        "access": link.access,
        "audience": link.audience,
        "allow_download": bool(link.allow_download),
        "allow_print": bool(link.allow_print),
        "expires_at": iso(link.expires_at),
        "due_date": iso(link.due_date),
        "has_password": bool(link.password_hash),
        "message": link.message,
        "notify_on_activity": bool(link.notify_on_activity),
        "created": iso(link.created),
        "updated": iso(link.updated),
        "revoked_at": iso(link.revoked_at),
        "merged_at": iso(link.merged_at),
        "merged_version": link.merged_version,
        "status": _status(link),
        "invites": [invite_out(i, i.id in commenters) for i in invites if i.removed_at is None],
        "stats": _stats(db, link),
    }


def _verified(r: ShareReviewer | None) -> bool:
    """A reviewer's email is verified when it came from an invite token or a signed-in account."""
    return r is not None and (r.invite_id is not None or r.user_id is not None)


def comment_out(
    c: ReviewComment,
    *,
    viewer: ShareReviewer | None = None,
    owner: bool = False,
    verified: set[str] | None = None,
) -> dict:
    out = {
        "id": c.id,
        "parent_id": c.parent_id,
        "page": c.page,
        "type": c.type,
        "geometry": c.geometry or {},
        "contents": "" if c.deleted else c.contents,
        "color": c.color,
        "author": c.author,
        "is_owner": bool(c.is_owner),
        "created": iso(c.created),
        "updated": iso(c.updated),
        "resolved": bool(c.resolved),
        "deleted": bool(c.deleted),
        "mine": bool(viewer is not None and c.reviewer_id == viewer.id),
        "merged_version": c.merged_version,
    }
    if owner:
        out["email"] = c.email
        out["verified"] = bool(c.is_owner) or (verified is not None and c.reviewer_id in verified)
    return out


def _verified_ids(db: Session, link: ShareLink) -> set[str]:
    rows = db.scalars(select(ShareReviewer).where(ShareReviewer.link_id == link.id)).all()
    return {r.id for r in rows if _verified(r)}


def reviewer_out(r: ShareReviewer | None) -> dict | None:
    if r is None:
        return None
    return {
        "id": r.id,
        "name": r.name,
        "email": r.email,
        "verified": _verified(r),
        "completed_at": iso(r.completed_at),
    }


# ---- page info / renders ----------------------------------------------------------------------------

_pages_cache: OrderedDict[tuple[str, int], list[dict]] = OrderedDict()
_pages_lock = threading.Lock()


def _page_sizes(doc: LibraryDocument) -> list[dict]:
    key = (doc.id, int(doc.current_version))
    with _pages_lock:
        if key in _pages_cache:
            _pages_cache.move_to_end(key)
            return _pages_cache[key]
    try:
        with pymupdf.open(service.document_path(doc)) as pdf:
            if pdf.needs_pass:
                raise _err(415, "encrypted", "This document is password protected and cannot be shared.")
            sizes = [{"width": round(p.rect.width, 2), "height": round(p.rect.height, 2)} for p in pdf]
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - damaged file
        raise _err(415, "unreadable", "This document cannot be displayed.") from e
    with _pages_lock:
        _pages_cache[key] = sizes
        while len(_pages_cache) > 256:
            _pages_cache.popitem(last=False)
    return sizes


def _render_dir(doc: LibraryDocument) -> Path:
    d = (settings.data_dir / "share" / "renders" / hashlib.sha256(doc.id.encode()).hexdigest()[:32]).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---- geometry ------------------------------------------------------------------------------------


def _num(v: Any, lo: float = -1e5, hi: float = 1e5) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise _err(400, "invalid_geometry", "Invalid coordinates.")
    return round(float(v), 2)


def _rect(v: Any) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        raise _err(400, "invalid_geometry", "A rectangle needs four numbers.")
    x0, y0, x1, y1 = (_num(x) for x in v)
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


_MAX_INK_STROKES = 100
_MAX_INK_POINTS = 20000  # per comment: well under 1 MB of JSON


def _geometry(kind: str, body: CommentIn, page_size: dict) -> dict:
    g: dict = {}
    if body.rect is not None:
        g["rect"] = _rect(body.rect)
    if body.point is not None:
        if len(body.point) != 2:
            raise _err(400, "invalid_geometry", "A point needs two numbers.")
        g["point"] = [_num(body.point[0]), _num(body.point[1])]
    if body.quads is not None:
        if len(body.quads) > 500:
            raise _err(400, "invalid_geometry", "Too many quads.")
        g["quads"] = [_rect(q) for q in body.quads]
    if body.ink is not None:
        if (
            len(body.ink) > _MAX_INK_STROKES
            or any(len(s) > 5000 for s in body.ink)
            or sum(len(s) for s in body.ink) > _MAX_INK_POINTS
        ):
            raise _err(400, "invalid_geometry", "The drawing is too large.")
        strokes = []
        for s in body.ink:
            pts = []
            for p in s:
                if not isinstance(p, (list, tuple)) or len(p) != 2:
                    raise _err(400, "invalid_geometry", "Ink points need two numbers.")
                pts.append([_num(p[0]), _num(p[1])])
            if len(pts) >= 1:
                strokes.append(pts)
        g["ink"] = strokes
        if body.width is not None:
            g["width"] = _num(body.width, 0.25, 50)
    if kind == "note" and "point" not in g:
        if "rect" in g:
            g["point"] = g["rect"][:2]
        else:
            raise _err(400, "invalid_geometry", "A note needs a point.")
    if kind == "freetext" and "rect" not in g:
        raise _err(400, "invalid_geometry", "A text box needs a rectangle.")
    if kind == "ink" and not g.get("ink"):
        raise _err(400, "invalid_geometry", "A drawing needs at least one stroke.")
    if kind in ("highlight", "underline", "strikeout") and not g.get("quads") and "rect" not in g:
        raise _err(400, "invalid_geometry", "Text markup needs a rectangle or quads.")
    if kind == "freetext":
        r = g["rect"]
        if r[2] - r[0] < 4 or r[3] - r[1] < 4:
            raise _err(400, "invalid_geometry", "The text box is too small.")
    # Everything must land on (or very near) the page.
    w, h = page_size["width"], page_size["height"]
    pts: list[tuple[float, float]] = []
    for key in ("rect",):
        if key in g:
            pts += [(g[key][0], g[key][1]), (g[key][2], g[key][3])]
    pts += [tuple(g["point"])] if "point" in g else []
    for q in g.get("quads", []):
        pts += [(q[0], q[1]), (q[2], q[3])]
    for s in g.get("ink", []):
        pts += [tuple(p) for p in s]
    for x, y in pts:
        if not (-20 <= x <= w + 20 and -20 <= y <= h + 20):
            raise _err(400, "invalid_geometry", "The comment is outside the page.")
    return g


def _snap_quads(doc: LibraryDocument, page_no: int, rect: list[float]) -> tuple[list[list[float]], str]:
    """Word boxes (displayed coordinates) inside ``rect`` and the text they cover."""
    try:
        with pymupdf.open(service.document_path(doc)) as pdf:
            page = pdf[page_no - 1]
            area = pymupdf.Rect(rect)
            rot = page.rotation_matrix
            lines: dict[tuple[int, int], list] = {}
            words_text: list[str] = []
            for x0, y0, x1, y1, word, block, line, _wn in page.get_text("words"):
                r = pymupdf.Rect(x0, y0, x1, y1) * rot if page.rotation else pymupdf.Rect(x0, y0, x1, y1)
                inter = pymupdf.Rect(r) & area
                if inter.is_empty or inter.get_area() < 0.3 * max(r.get_area(), 0.01):
                    continue
                lines.setdefault((block, line), []).append(r)
                words_text.append(word)
            quads = []
            for rs in lines.values():
                u = pymupdf.Rect(rs[0])
                for r in rs[1:]:
                    u |= r
                quads.append([round(u.x0, 2), round(u.y0, 2), round(u.x1, 2), round(u.y1, 2)])
            return quads, " ".join(words_text)[:2000]
    except Exception:  # noqa: BLE001 - snapping is best effort
        return [], ""


# ---- merging into the PDF -----------------------------------------------------------------------------


def _rgb(color: str) -> tuple[float, float, float]:
    c = color if _COLOR_RE.match(color or "") else "#ffd400"
    return tuple(int(c[i : i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]


def _pdf_date(dt: datetime) -> str:
    return dt.strftime("D:%Y%m%d%H%M%SZ")


def _empty_ap(pdf: pymupdf.Document) -> int:
    x = pdf.get_new_xref()
    pdf.update_object(x, "<</Type/XObject/Subtype/Form/BBox[0 0 0 0]/Resources<<>>>>")
    pdf.update_stream(x, b" ")
    return x


_LABELS = {
    "note": "Sticky Note",
    "highlight": "Highlight",
    "underline": "Underline",
    "strikeout": "Strikethrough",
    "freetext": "Text Box",
    "ink": "Drawing",
}


def _nm(c: ReviewComment) -> str:
    return f"folio-share-{c.id}"


def _set_meta(pdf: pymupdf.Document, xref: int, c: ReviewComment) -> None:
    pdf.xref_set_key(xref, "T", pymupdf.get_pdf_str(c.author or "Reviewer"))
    pdf.xref_set_key(xref, "NM", pymupdf.get_pdf_str(_nm(c)))
    pdf.xref_set_key(xref, "CreationDate", pymupdf.get_pdf_str(_pdf_date(c.created)))
    pdf.xref_set_key(xref, "M", pymupdf.get_pdf_str(_pdf_date(c.updated or c.created)))


def _child(
    pdf: pymupdf.Document,
    page: pymupdf.Page,
    parent_xref: int,
    contents: str,
    author: str,
    nm: str,
    created: datetime,
    color: tuple[float, float, float],
    *,
    state: str | None = None,
) -> int:
    a = page.add_text_annot((page.rect.x0 + 1, page.rect.y0 + 1), contents or "", icon="Comment")
    a.set_colors(stroke=color)
    a.update()
    xref = a.xref
    rect = pdf.xref_get_key(parent_xref, "Rect")
    if rect[0] == "array":
        pdf.xref_set_key(xref, "Rect", rect[1])
    pdf.xref_set_key(xref, "AP", f"<</N {_empty_ap(pdf)} 0 R>>")
    pdf.xref_set_key(xref, "IRT", f"{parent_xref} 0 R")
    pdf.xref_set_key(xref, "T", pymupdf.get_pdf_str(author or "Reviewer"))
    pdf.xref_set_key(xref, "NM", pymupdf.get_pdf_str(nm))
    pdf.xref_set_key(xref, "CreationDate", pymupdf.get_pdf_str(_pdf_date(created)))
    pdf.xref_set_key(xref, "M", pymupdf.get_pdf_str(_pdf_date(created)))
    if state:
        pdf.xref_set_key(xref, "StateModel", pymupdf.get_pdf_str("Review"))
        pdf.xref_set_key(xref, "State", pymupdf.get_pdf_str(state))
        pdf.xref_set_key(xref, "F", "30")
    else:
        pdf.xref_set_key(xref, "RT", "/R")
    popup = pdf.xref_get_key(xref, "Popup")
    if popup[0] == "xref":
        pdf.xref_set_key(int(popup[1].split()[0]), "Open", "false")
    return xref


def _add_root(pdf: pymupdf.Document, c: ReviewComment) -> int | None:
    if not 1 <= c.page <= pdf.page_count:
        return None
    page = pdf[c.page - 1]
    m = page.derotation_matrix
    g = c.geometry or {}
    color = _rgb(c.color)
    contents = c.contents or ""
    t = c.type
    if t == "note":
        x, y = g.get("point") or g.get("rect", [36, 36])[:2]
        p = pymupdf.Point(x, y) * m
        a = page.add_text_annot(p, contents, icon="Comment")
        a.set_colors(stroke=color)
    elif t in ("highlight", "underline", "strikeout"):
        rects = g.get("quads") or ([g["rect"]] if "rect" in g else [])
        quads = [(pymupdf.Rect(r) * m).quad for r in rects]
        if not quads:
            return None
        fn = {
            "highlight": page.add_highlight_annot,
            "underline": page.add_underline_annot,
            "strikeout": page.add_strikeout_annot,
        }[t]
        a = fn(quads=quads)
        a.set_colors(stroke=color)
    elif t == "freetext":
        r = pymupdf.Rect(g["rect"]) * m
        a = page.add_freetext_annot(r, contents, fontsize=11, text_color=color, rotate=page.rotation)
    elif t == "ink":
        strokes = [[tuple(pymupdf.Point(x, y) * m) for x, y in s] for s in g.get("ink", [])]
        if not strokes:
            return None
        a = page.add_ink_annot(strokes)
        a.set_colors(stroke=color)
        a.set_border(width=float(g.get("width") or 2))
    else:
        return None
    a.set_info(content=contents, title=c.author or "Reviewer", subject=_LABELS.get(t, "Comment"))
    a.update()
    _set_meta(pdf, a.xref, c)
    return a.xref


def merge_comments(pdf_path: Path, comments: list[ReviewComment]) -> tuple[bytes, list[ReviewComment], int]:
    """Write unmerged review comments into the PDF as real annotations.

    Returns the new bytes, the comments that were written and how many were skipped. Replies to a
    comment merged earlier find it again through its ``/NM`` (``folio-share-<id>``).
    """
    pdf = pymupdf.open(pdf_path)
    try:
        existing: dict[str, tuple[int, int]] = {}
        for pno in range(pdf.page_count):
            for xref in [a.xref for a in pdf[pno].annots()]:
                nm = pdf.xref_get_key(xref, "NM")
                if nm[0] == "string" and nm[1].startswith("folio-share-"):
                    existing[nm[1]] = (pno, xref)
        live = [c for c in comments if not c.deleted]
        roots = [c for c in live if c.parent_id is None]
        replies: dict[str, list[ReviewComment]] = {}
        for c in live:
            if c.parent_id:
                replies.setdefault(c.parent_id, []).append(c)
        written: list[ReviewComment] = []
        skipped = 0
        for root in sorted(roots, key=lambda x: (x.page, x.created)):
            if _nm(root) in existing:
                pno, xref = existing[_nm(root)]
            elif root.merged_version is None:
                xref = _add_root(pdf, root)
                if xref is None:
                    skipped += 1
                    continue
                pno = root.page - 1
                existing[_nm(root)] = (pno, xref)
                written.append(root)
                if root.resolved:
                    _child(
                        pdf,
                        pdf[pno],
                        xref,
                        "Completed",
                        root.author,
                        f"{_nm(root)}-state",
                        root.resolved_at or root.updated,
                        _rgb(root.color),
                        state="Completed",
                    )
            else:
                continue  # merged before but no longer in this version: leave its replies alone
            page = pdf[pno]
            for r in sorted(replies.get(root.id, []), key=lambda x: x.created):
                if r.merged_version is not None or _nm(r) in existing:
                    continue
                cx = _child(pdf, page, xref, r.contents, r.author, _nm(r), r.created, _rgb(root.color))
                existing[_nm(r)] = (pno, cx)
                written.append(r)
        data = pdf.tobytes(garbage=1, deflate=True)
    finally:
        pdf.close()
    return data, written, skipped


# ---- request models ---------------------------------------------------------------------------------


class LinkIn(BaseModel):
    doc_id: str | None = Field(default=None, max_length=36)
    file_id: str | None = Field(default=None, min_length=32, max_length=32)
    access: Access = "view"
    allow_download: bool = True
    allow_print: bool = True
    expires_at: datetime | None = None
    password: str | None = Field(default=None, max_length=128)
    audience: Audience = "anyone-with-link"
    invitees: list[str] = Field(default_factory=list, max_length=200)
    message: str = Field(default="", max_length=2000)
    due_date: datetime | None = None
    notify_on_activity: bool = True


class LinkPatch(BaseModel):
    access: Access | None = None
    allow_download: bool | None = None
    allow_print: bool | None = None
    expires_at: datetime | None = None
    password: str | None = Field(default=None, max_length=128)
    audience: Audience | None = None
    message: str | None = Field(default=None, max_length=2000)
    due_date: datetime | None = None
    notify_on_activity: bool | None = None
    add_invitees: list[str] = Field(default_factory=list, max_length=200)
    remove_invitees: list[str] = Field(default_factory=list, max_length=200)


class RemindIn(BaseModel):
    message: str = Field(default="", max_length=2000)


class UnlockIn(BaseModel):
    password: str = Field(max_length=256)


class IdentityIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=320)


class CommentIn(BaseModel):
    page: int = Field(default=1, ge=1, le=100000)
    type: CommentType = "note"
    rect: list[float] | None = None
    point: list[float] | None = None
    quads: list[list[float]] | None = None
    ink: list[list[list[float]]] | None = None
    width: float | None = None
    contents: str = Field(default="", max_length=10000)
    color: str = Field(default="#ffd400", max_length=9)
    parent_id: str | None = Field(default=None, max_length=36)
    # Optional inline identity for a first comment (instead of POST /reviewers/me).
    name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=320)


class CommentPatch(BaseModel):
    contents: str | None = Field(default=None, max_length=10000)
    color: str | None = Field(default=None, max_length=9)


class OwnerCommentIn(BaseModel):
    parent_id: str | None = Field(default=None, max_length=36)
    page: int = Field(default=1, ge=1, le=100000)
    type: CommentType = "note"
    point: list[float] | None = None
    rect: list[float] | None = None
    contents: str = Field(min_length=1, max_length=10000)
    color: str = Field(default="#2563eb", max_length=9)


class ResolveIn(BaseModel):
    resolved: bool = True


class EventIn(BaseModel):
    kind: Literal["printed", "downloaded"]


class MergeIn(BaseModel):
    note: str = Field(default="", max_length=500)


# ---- owner endpoints ----------------------------------------------------------------------------------


def _owner_name(principal: Principal) -> tuple[str, str | None]:
    u = principal.user
    if u is None:
        return "AM PDF Editor user", None
    email = (principal.email or u.email or "").strip().lower() or None
    name = (u.name or "").strip() or (email.split("@")[0] if email else "") or "AM PDF Editor user"
    return name[:200], email


def _get_link(db: Session, owner: str, link_id: str) -> ShareLink:
    lid = valid_uuid(link_id)
    link = db.get(ShareLink, lid) if lid else None
    if link is None or link.owner != owner:
        raise _err(404, "not_found", "Share link not found.")
    return link


def _future(dt: datetime | None, what: str) -> datetime | None:
    dt = to_naive_utc(dt)
    if dt is not None and dt <= _now():
        raise _err(400, "invalid_date", f"The {what} must be in the future.")
    return dt


def _check_password_rules(pw: str) -> None:
    if len(pw) < 4:
        raise _err(400, "weak_password", "Use a password of at least 4 characters.")


def _doc_for_file(db: Session, owner: str, file_id: str, principal: Principal) -> LibraryDocument:
    sf = store.get(file_id)
    h = hashlib.sha256()
    with open(sf.fs_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    dup = db.scalar(
        select(LibraryDocument)
        .where(
            LibraryDocument.owner == owner,
            LibraryDocument.sha256 == h.hexdigest(),
            LibraryDocument.trashed_at.is_(None),
        )
        .order_by(LibraryDocument.created)
        .limit(1)
    )
    if dup is not None:
        return dup
    return service.import_bytes(db, owner, sf.fs_path, sf.name, sf.content_type, None, "share", tier=principal.tier)


@router.post("/links")
def create_link(
    body: LinkIn,
    owner: str = Depends(share_owner),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    if bool(body.doc_id) == bool(body.file_id):
        raise _err(400, "invalid_source", "Pass either doc_id or file_id.")
    if body.doc_id:
        doc = service.get_document(db, owner, body.doc_id)
    else:
        doc = _doc_for_file(db, owner, body.file_id or "", principal)
    if doc.trashed_at is not None:
        raise _err(409, "trashed", "Restore the document from the trash before sharing it.")
    if doc.mime != "application/pdf":
        raise _err(415, "not_pdf", "Only PDF documents can be shared for viewing and review.")
    _page_sizes(doc)  # rejects encrypted / unreadable files up front
    emails = _clean_emails(body.invitees)
    if body.password:
        _check_password_rules(body.password)
    name, email = _owner_name(principal)
    tok, th = _new_token()
    now = _now()
    link = ShareLink(
        owner=owner,
        owner_name=name,
        owner_email=email,
        doc_id=doc.id,
        token=tok,
        token_hash=th,
        access=body.access,
        audience=body.audience,
        allow_download=body.allow_download,
        allow_print=body.allow_print,
        expires_at=_future(body.expires_at, "expiry date"),
        due_date=_future(body.due_date, "review due date"),
        password_hash=hash_password(body.password) if body.password else None,
        message=_clean(body.message, 2000),
        notify_on_activity=body.notify_on_activity,
        created=now,
        updated=now,
    )
    db.add(link)
    db.flush()
    _event(db, link, "shared", actor=name, data={"access": link.access, "invitees": len(emails)})
    queue_event(
        db,
        owner,
        "share.link.created",
        {
            "link_id": link.id,
            "document": {"id": doc.id, "name": doc.name},
            "access": link.access,
            "invitees": len(emails),
        },
    )
    invites = _add_invites(db, link, doc, emails)
    out = link_out(db, link, doc)
    out["invitations"] = [
        {"email": i.email, "url": public_url(i.token), "delivered": i.email_delivered} for i in invites
    ]
    out["email_enabled"] = mailer.enabled()
    return out


@router.get("/links")
def list_links(
    doc_id: str | None = None,
    file_id: str | None = Query(default=None, min_length=32, max_length=32),
    include_inactive: bool = True,
    owner: str = Depends(share_owner),
    db: Session = Depends(get_db),
):
    q = select(ShareLink).where(ShareLink.owner == owner)
    if doc_id:
        q = q.where(ShareLink.doc_id == (valid_uuid(doc_id) or "-"))
    elif file_id:
        try:
            sf = store.get(file_id)
        except HTTPException:
            return []
        h = hashlib.sha256(sf.fs_path.read_bytes()).hexdigest()
        ids = db.scalars(
            select(LibraryDocument.id).where(LibraryDocument.owner == owner, LibraryDocument.sha256 == h)
        ).all()
        if not ids:
            return []
        q = q.where(ShareLink.doc_id.in_(ids))
    if not include_inactive:
        q = q.where(ShareLink.revoked_at.is_(None), or_(ShareLink.expires_at.is_(None), ShareLink.expires_at > _now()))
    links = db.scalars(q.order_by(ShareLink.created.desc()).limit(500)).all()
    return [link_out(db, link) for link in links]


@router.get("/links/{link_id}")
def get_link(link_id: str, owner: str = Depends(share_owner), db: Session = Depends(get_db)):
    return link_out(db, _get_link(db, owner, link_id))


@router.patch("/links/{link_id}")
def patch_link(link_id: str, body: LinkPatch, owner: str = Depends(share_owner), db: Session = Depends(get_db)):
    link = _get_link(db, owner, link_id)
    if link.revoked_at is not None:
        raise _err(409, "revoked", "This link was revoked. Create a new one instead.")
    fs = body.model_fields_set
    for key in ("access", "allow_download", "allow_print", "audience", "notify_on_activity"):
        v = getattr(body, key)
        if key in fs and v is not None:
            setattr(link, key, v)
    if "message" in fs and body.message is not None:
        link.message = _clean(body.message, 2000)
    if "expires_at" in fs:
        link.expires_at = _future(body.expires_at, "expiry date")
    if "due_date" in fs:
        link.due_date = _future(body.due_date, "review due date")
    if "password" in fs:
        if body.password:
            _check_password_rules(body.password)
            link.password_hash = hash_password(body.password)
        else:
            link.password_hash = None
        link.password_version = int(link.password_version or 0) + 1
        link.failed_attempts = 0
        link.locked_until = None
    added: list[ShareInvite] = []
    if body.remove_invitees:
        targets = {x.strip().lower() for x in body.remove_invitees}
        for inv in db.scalars(
            select(ShareInvite).where(ShareInvite.link_id == link.id, ShareInvite.removed_at.is_(None))
        ):
            if inv.email in targets or inv.id in targets:
                inv.removed_at = _now()
    if body.add_invitees:
        doc = db.get(LibraryDocument, link.doc_id)
        if doc is None:
            raise _err(410, "unavailable", "The shared document no longer exists.")
        added = _add_invites(db, link, doc, _clean_emails(body.add_invitees))
    link.updated = _now()
    db.flush()
    out = link_out(db, link)
    out["invitations"] = [{"email": i.email, "url": public_url(i.token), "delivered": i.email_delivered} for i in added]
    return out


@router.delete("/links/{link_id}")
def revoke_link(link_id: str, owner: str = Depends(share_owner), db: Session = Depends(get_db)):
    link = _get_link(db, owner, link_id)
    if link.revoked_at is None:
        link.revoked_at = _now()
        link.updated = link.revoked_at
        _event(db, link, "revoked", actor=link.owner_name)
        queue_event(db, owner, "share.link.revoked", {"link_id": link.id, "document": {"id": link.doc_id}})
    return {"revoked": True, "id": link.id}


@router.post("/links/{link_id}/remind")
def remind(
    link_id: str, body: RemindIn | None = None, owner: str = Depends(share_owner), db: Session = Depends(get_db)
):
    link = _get_link(db, owner, link_id)
    doc = _check_live(db, link)
    cutoff = _now() - timedelta(minutes=share_settings.remind_cooldown_minutes)
    results = []
    for inv in db.scalars(
        select(ShareInvite).where(
            ShareInvite.link_id == link.id, ShareInvite.removed_at.is_(None), ShareInvite.completed_at.is_(None)
        )
    ):
        if inv.reminded_at is not None and inv.reminded_at > cutoff:
            results.append(
                {"email": inv.email, "sent": False, "reason": "recently_reminded", "url": public_url(inv.token)}
            )
            continue
        delivered = _invite_email(link, doc, inv, reminder=True, note=_clean(body.message if body else "", 2000))
        inv.reminded_at = _now()
        inv.reminders = (inv.reminders or 0) + 1
        results.append({"email": inv.email, "sent": True, "delivered": delivered, "url": public_url(inv.token)})
    sent = sum(1 for r in results if r["sent"])
    if sent:
        _event(db, link, "reminded", actor=link.owner_name, data={"count": sent})
    return {"sent": sent, "results": results, "email_enabled": mailer.enabled()}


def _all_comments(db: Session, link: ShareLink, since: datetime | None = None) -> list[ReviewComment]:
    q = select(ReviewComment).where(ReviewComment.link_id == link.id)
    if since is not None:
        q = q.where(ReviewComment.updated >= since)
    else:
        q = q.where(ReviewComment.deleted.is_(False))
    return list(db.scalars(q.order_by(ReviewComment.created).limit(share_settings.max_comments_per_link)).all())


@router.get("/links/{link_id}/comments")
def owner_comments(link_id: str, owner: str = Depends(share_owner), db: Session = Depends(get_db)):
    link = _get_link(db, owner, link_id)
    ver = _verified_ids(db, link)
    return {
        "comments": [comment_out(c, owner=True, verified=ver) for c in _all_comments(db, link)],
        "server_time": iso(_now()),
    }


def _root_of(db: Session, link: ShareLink, parent_id: str) -> ReviewComment:
    pid = valid_uuid(parent_id)
    parent = db.get(ReviewComment, pid) if pid else None
    if parent is None or parent.link_id != link.id or parent.deleted:
        raise _err(404, "not_found", "The comment you are replying to does not exist.")
    if parent.parent_id:
        root = db.get(ReviewComment, parent.parent_id)
        if root is not None and root.link_id == link.id:
            return root
    return parent


@router.post("/links/{link_id}/comments")
def owner_add_comment(
    link_id: str, body: OwnerCommentIn, owner: str = Depends(share_owner), db: Session = Depends(get_db)
):
    link = _get_link(db, owner, link_id)
    doc = _check_live(db, link)
    if body.color and not _COLOR_RE.match(body.color):
        raise _err(400, "invalid_color", "Colors are #rrggbb.")
    now = _now()
    c = ReviewComment(
        link_id=link.id,
        is_owner=True,
        author=link.owner_name or "Owner",
        email=link.owner_email or "",
        contents=_clean(body.contents, 10000),
        color=body.color,
        created=now,
        updated=now,
    )
    if body.parent_id:
        root = _root_of(db, link, body.parent_id)
        c.parent_id, c.page, c.type, c.geometry = root.id, root.page, "note", {}
    else:
        sizes = _page_sizes(doc)
        if body.page > len(sizes):
            raise _err(400, "invalid_page", "That page does not exist.")
        ci = CommentIn(page=body.page, type="note", point=body.point, rect=body.rect)
        c.page, c.type, c.geometry = body.page, "note", _geometry("note", ci, sizes[body.page - 1])
    db.add(c)
    db.flush()
    return comment_out(c, owner=True, verified=_verified_ids(db, link))


@router.post("/links/{link_id}/comments/{comment_id}/resolve")
def resolve_comment(
    link_id: str,
    comment_id: str,
    body: ResolveIn | None = None,
    owner: str = Depends(share_owner),
    db: Session = Depends(get_db),
):
    link = _get_link(db, owner, link_id)
    cid = valid_uuid(comment_id)
    c = db.get(ReviewComment, cid) if cid else None
    if c is None or c.link_id != link.id or c.deleted:
        raise _err(404, "not_found", "Comment not found.")
    resolved = body.resolved if body else True
    c.resolved = resolved
    c.resolved_at = _now() if resolved else None
    c.updated = _now()
    return comment_out(c, owner=True, verified=_verified_ids(db, link))


@router.post("/links/{link_id}/merge")
def merge(
    link_id: str,
    body: MergeIn | None = None,
    owner: str = Depends(share_owner),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    link = _get_link(db, owner, link_id)
    lock = _merge_lock(link.id)
    if not lock.acquire(timeout=60):
        raise _err(409, "merge_in_progress", "These comments are already being merged. Try again in a moment.")
    try:
        return _merge_locked(db, link, owner, principal, body)
    finally:
        lock.release()


_merge_locks: dict[str, threading.Lock] = {}
_merge_locks_guard = threading.Lock()


def _merge_lock(link_id: str) -> threading.Lock:
    with _merge_locks_guard:
        if len(_merge_locks) > 1024:
            for k in [k for k, v in _merge_locks.items() if not v.locked()]:
                del _merge_locks[k]
        return _merge_locks.setdefault(link_id, threading.Lock())


def _merge_locked(db: Session, link: ShareLink, owner: str, principal: Principal, body: MergeIn | None) -> dict:
    db.expire_all()  # see what a merge that finished while we waited committed
    doc = db.get(LibraryDocument, link.doc_id)
    if doc is None or doc.owner != owner:
        raise _err(410, "unavailable", "The shared document no longer exists.")
    base_version = int(doc.current_version)
    comments = list(
        db.scalars(select(ReviewComment).where(ReviewComment.link_id == link.id).order_by(ReviewComment.created)).all()
    )
    pending = [c for c in comments if not c.deleted and c.merged_version is None]
    if not pending:
        raise _err(409, "nothing_to_merge", "There are no new review comments to merge.")
    try:
        data, written, skipped = merge_comments(service.document_path(doc), comments)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - damaged PDF
        log.warning("merging review comments failed: %s", e)
        raise _err(422, "merge_failed", "The review comments could not be written into this PDF.") from e
    if not written:
        raise _err(409, "nothing_to_merge", "There are no new review comments to merge.")
    note = _clean(body.note if body else "", 500) or f"Merged {len(written)} shared review comment(s)"
    db.refresh(doc)
    if int(doc.current_version) != base_version:
        raise _err(409, "version_changed", "The document changed while merging. Try again.")
    try:
        ver = service.add_version(db, owner, doc.id, data, source="share", note=note, tier=principal.tier)
        for c in written:
            c.merged_version = ver.version
        link.merged_at, link.merged_version = _now(), ver.version
        _event(db, link, "merged", actor=link.owner_name, data={"version": ver.version, "comments": len(written)})
        db.commit()  # publish before releasing the lock so a queued merge sees these rows as merged
    except IntegrityError as e:
        db.rollback()
        raise _err(409, "version_changed", "The document changed while merging. Try again.") from e
    return {
        "version": ver.version,
        "merged": len(written),
        "skipped": skipped,
        "document": doc_out(doc),
    }


@router.get("/links/{link_id}/activity")
def activity(
    link_id: str,
    limit: int = Query(default=200, ge=1, le=2000),
    owner: str = Depends(share_owner),
    db: Session = Depends(get_db),
):
    link = _get_link(db, owner, link_id)
    events = db.scalars(
        select(ShareEvent)
        .where(ShareEvent.link_id == link.id)
        .order_by(ShareEvent.created.desc(), ShareEvent.id.desc())
        .limit(limit)
    ).all()
    reviewers = db.scalars(select(ShareReviewer).where(ShareReviewer.link_id == link.id)).all()
    invites = db.scalars(select(ShareInvite).where(ShareInvite.link_id == link.id)).all()
    counts = dict(
        db.execute(
            select(ReviewComment.reviewer_id, func.count())
            .where(
                ReviewComment.link_id == link.id,
                ReviewComment.deleted.is_(False),
                ReviewComment.reviewer_id.is_not(None),
            )
            .group_by(ReviewComment.reviewer_id)
        ).all()
    )
    # Invitees are keyed by invite id. A reviewer joins an invitee's row only when it is bound to
    # that invite (personal token or matching signed-in account): a guest who merely types an
    # invitee's email shows up as a separate, unverified reviewer.
    people: dict[str, dict] = {}
    for inv in invites:
        if inv.removed_at is not None:
            continue
        people[f"i:{inv.id}"] = {
            "email": inv.email,
            "name": None,
            "invited": True,
            "verified": True,
            "invite_id": inv.id,
            "reviewer_ids": [],
            "invited_at": iso(inv.invited_at),
            "first_opened_at": iso(inv.first_opened_at),
            "last_seen": iso(inv.last_opened_at),
            "completed_at": iso(inv.completed_at),
            "comments": 0,
            "reminders": inv.reminders or 0,
        }
    for r in reviewers:
        key = f"i:{r.invite_id}" if r.invite_id and f"i:{r.invite_id}" in people else f"r:{r.id}"
        p = people.setdefault(
            key,
            {
                "email": r.email,
                "name": None,
                "invited": False,
                "verified": _verified(r),
                "invite_id": None,
                "reviewer_ids": [],
                "invited_at": None,
                "first_opened_at": iso(r.created),
                "last_seen": None,
                "completed_at": None,
                "comments": 0,
                "reminders": 0,
            },
        )
        p["reviewer_ids"].append(r.id)
        p["name"] = p["name"] or r.name
        p["comments"] += int(counts.get(r.id, 0))
        if r.completed_at and not p["completed_at"]:
            p["completed_at"] = iso(r.completed_at)
        if r.last_seen and (not p["last_seen"] or iso(r.last_seen) > p["last_seen"]):
            p["last_seen"] = iso(r.last_seen)
        if not p["first_opened_at"]:
            p["first_opened_at"] = iso(r.created)
    for p in people.values():
        p["status"] = (
            "completed"
            if p["completed_at"]
            else "commented"
            if p["comments"]
            else "opened"
            if p["first_opened_at"]
            else "invited"
        )
    return {
        "link": link_out(db, link),
        "events": [
            {
                "id": e.id,
                "kind": e.kind,
                "actor": e.actor,
                "email": e.email,
                "created": iso(e.created),
                "data": e.data or {},
            }
            for e in events
        ],
        "reviewers": sorted(people.values(), key=lambda p: (p["status"] != "completed", not p["invited"], p["email"])),
    }


@router.get("/links/{link_id}/qr.svg")
def link_qr(
    link_id: str, invite_id: str | None = None, owner: str = Depends(share_owner), db: Session = Depends(get_db)
):
    import segno  # noqa: PLC0415 - optional dependency (forms_advanced)

    link = _get_link(db, owner, link_id)
    url = public_url(link.token)
    if invite_id:
        inv = db.get(ShareInvite, valid_uuid(invite_id) or "-")
        if inv is None or inv.link_id != link.id:
            raise _err(404, "not_found", "Invitation not found.")
        url = public_url(inv.token)
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=6, border=2, xmldecl=False, svgns=True)
    return Response(
        buf.getvalue(),
        media_type="image/svg+xml",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=300",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        },
    )


@router.get("/shared-with-me")
def shared_with_me(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if principal.user is None:
        if settings.accounts_enabled:
            raise _err(401, "login_required", "Please sign in to see documents shared with you.")
        return []
    uid = principal.user.id
    email = _principal_email(principal)
    invites = db.scalars(
        select(ShareInvite).where(
            ShareInvite.removed_at.is_(None),
            or_(ShareInvite.email == (email or "-"), ShareInvite.user_id == uid),
        )
    ).all()
    by_link: dict[str, tuple[ShareInvite | None, str]] = {i.link_id: (i, "invited") for i in invites}
    opened = db.scalars(
        select(ShareEvent.link_id).where(ShareEvent.visitor == f"u:{uid}", ShareEvent.kind == "opened").distinct()
    ).all()
    for lid in opened:
        by_link.setdefault(lid, (None, "opened"))
    reviewed = db.scalars(select(ShareReviewer.link_id).where(ShareReviewer.user_id == uid).distinct()).all()
    for lid in reviewed:
        by_link.setdefault(lid, (None, "opened"))
    out = []
    for lid, (inv, how) in by_link.items():
        link = db.get(ShareLink, lid)
        if link is None or link.owner == uid or _status(link) != "active":
            continue
        doc = db.get(LibraryDocument, link.doc_id)
        if doc is None or doc.trashed_at is not None:
            continue
        if inv is None and link.audience == "invited-only":
            continue
        rev = db.scalar(
            select(ShareReviewer).where(ShareReviewer.link_id == link.id, ShareReviewer.user_id == uid).limit(1)
        )
        out.append(
            {
                "link_id": link.id,
                "name": doc.name,
                "owner_name": link.owner_name,
                "access": link.access,
                "page_count": doc.page_count,
                "due_date": iso(link.due_date),
                "expires_at": iso(link.expires_at),
                "shared_at": iso(inv.invited_at if inv else link.created),
                "via": how,
                "url": public_url(inv.token if inv else link.token),
                "path": f"/s/{inv.token if inv else link.token}",
                "completed": bool((inv and inv.completed_at) or (rev and rev.completed_at)),
                "updated": iso(doc.updated),
            }
        )
    out.sort(key=lambda x: x["shared_at"] or "", reverse=True)
    return out


# ---- public endpoints -----------------------------------------------------------------------------------


def _record_open(db: Session, ctx: Ctx, request: Request, principal: Principal) -> None:
    link = ctx.link
    if ctx.is_owner:
        return
    visitor = _visitor(request, principal)
    if ctx.invite is not None:
        visitor = f"i:{ctx.invite.id}"[:64]
    now = _now()
    recent = db.scalar(
        select(ShareEvent.id)
        .where(
            ShareEvent.link_id == link.id,
            ShareEvent.kind == "opened",
            ShareEvent.visitor == visitor,
            ShareEvent.created > now - timedelta(minutes=30),
        )
        .limit(1)
    )
    if ctx.reviewer is not None:
        ctx.reviewer.last_seen = now
    if ctx.invite is not None:
        ctx.invite.last_opened_at = now
    if recent is not None:
        return
    _event(
        db,
        link,
        "opened",
        reviewer=ctx.reviewer,
        invite=ctx.invite,
        actor=_who(ctx) if ctx.reviewer or ctx.invite else "",
        visitor=visitor,
    )
    _hook(db, ctx, "share.viewed")
    doc_name = ctx.doc.name
    if ctx.invite is not None and ctx.invite.first_opened_at is None:
        ctx.invite.first_opened_at = now
        link.first_opened_at = link.first_opened_at or now
        _owner_alert(
            db, link, "opened", f"{ctx.invite.email} opened “{doc_name}”", "They opened the document you shared."
        )
    elif link.first_opened_at is None:
        link.first_opened_at = now
        _owner_alert(
            db,
            link,
            "opened",
            f"Your shared document “{doc_name}” was opened",
            "Someone opened your share link for the first time.",
        )


@router.get("/public/{token}")
def public_meta(
    token: str,
    request: Request,
    ctx: Ctx = Depends(public_ctx),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    link, doc = ctx.link, ctx.doc
    sizes = _page_sizes(doc)
    _record_open(db, ctx, request, principal)
    completed = bool((ctx.reviewer and ctx.reviewer.completed_at) or (ctx.invite and ctx.invite.completed_at))
    identity = None
    if ctx.invite is not None:
        identity = {"email": ctx.invite.email, "locked": True}
    elif principal.user is not None:
        name, email = _owner_name(principal)
        identity = {"email": email, "name": name, "locked": bool(email)}
    return {
        "name": doc.name,
        "owner_name": link.owner_name,
        "access": link.access,
        "audience": link.audience,
        "permissions": {"download": ctx.can_download, "print": ctx.can_print, "comment": ctx.can_comment},
        "comments_enabled": ctx.can_comment,
        "due_date": iso(link.due_date),
        "expires_at": iso(link.expires_at),
        "message": link.message,
        "page_count": len(sizes),
        "pages": sizes,
        "version": doc.current_version,
        "updated": iso(doc.updated),
        "reviewer": reviewer_out(ctx.reviewer),
        "identity": identity,
        "completed": completed,
        "is_owner": ctx.is_owner,
        "has_password": bool(link.password_hash),
    }


@router.post("/public/{token}/unlock")
def public_unlock(
    token: str,
    body: UnlockIn,
    request: Request,
    response: Response,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    _limit(request, "unlock", share_settings.unlock_burst, share_settings.unlock_per_second)
    _limit(request, "public", share_settings.rate_burst, share_settings.rate_per_second)
    ctx = resolve(db, token, request, principal, check_password=False)
    link = ctx.link
    if not link.password_hash:
        return {"unlocked": True, "session": None, "expires_at": None}
    if not try_password(db, link, body.password):
        left = max(0, share_settings.password_attempts - int(link.failed_attempts or 0))
        if link.locked_until is not None and link.locked_until > _now():
            _check_locked(link)
        raise _err(401, "wrong_password", "Wrong password.", attempts_left=left)
    value, exp = make_session(link)
    _set_cookie(response, _cookie_key("fs", link), value, share_settings.session_minutes * 60)
    return {"unlocked": True, "session": value, "expires_at": iso(datetime.fromtimestamp(exp, UTC))}


_FILE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
}


@router.get("/public/{token}/file")
def public_file(
    token: str,
    request: Request,
    download: bool = False,
    ctx: Ctx = Depends(public_ctx),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    if download and not ctx.can_download:
        raise _err(403, "download_disabled", "The owner turned off downloads for this document.")
    path = service.document_path(ctx.doc)
    headers = {
        **_FILE_HEADERS,
        "X-Folio-Download": "allowed" if ctx.can_download else "denied",
        "X-Folio-Print": "allowed" if ctx.can_print else "denied",
        "X-Folio-Version": str(ctx.doc.current_version),
    }
    if download and not ctx.is_owner:
        _event(
            db,
            ctx.link,
            "downloaded",
            reviewer=ctx.reviewer,
            invite=ctx.invite,
            visitor=_visitor(request, principal),
            actor=_who(ctx) if ctx.reviewer or ctx.invite else "",
        )
        _hook(db, ctx, "share.downloaded")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=service.download_name(ctx.doc, path),
        content_disposition_type="attachment" if download else "inline",
        headers=headers,
    )


@router.get("/public/{token}/pages/{page}/render")
def public_render(
    token: str, page: int, width: int = Query(default=1200, ge=100, le=4000), ctx: Ctx = Depends(public_ctx)
):
    doc = ctx.doc
    sizes = _page_sizes(doc)
    if not 1 <= page <= len(sizes):
        raise _err(404, "invalid_page", "That page does not exist.")
    w = next((x for x in _RENDER_WIDTHS if x >= width), _RENDER_WIDTHS[-1])
    cached = _render_dir(doc) / f"v{int(doc.current_version)}-p{page}-w{w}.png"
    headers = {"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"}
    if cached.is_file():
        return FileResponse(cached, media_type="image/png", headers=headers)
    try:
        with pymupdf.open(service.document_path(doc)) as pdf:
            pg = pdf[page - 1]
            zoom = min(w / max(pg.rect.width, 1), 6.0)
            png = pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, annots=True).tobytes("png")
    except Exception as e:  # noqa: BLE001
        raise _err(415, "unreadable", "This page cannot be displayed.") from e
    for old in cached.parent.glob("v*-p*-w*.png"):
        if not old.name.startswith(f"v{int(doc.current_version)}-"):
            old.unlink(missing_ok=True)
    tmp = cached.with_name(f".{secrets.token_hex(8)}.tmp")
    try:
        tmp.write_bytes(png)
        tmp.replace(cached)
    except OSError:
        tmp.unlink(missing_ok=True)
    return Response(content=png, media_type="image/png", headers=headers)


@router.get("/public/{token}/comments")
def public_comments(
    token: str, since: str | None = None, ctx: Ctx = Depends(public_ctx), db: Session = Depends(get_db)
):
    since_dt = None
    if since:
        try:
            since_dt = to_naive_utc(datetime.fromisoformat(since.replace("Z", "+00:00")))
        except ValueError as e:
            raise _err(400, "invalid_since", "since must be an ISO date-time.") from e
    now = _now()
    rows = _all_comments(db, ctx.link, since_dt)
    reviewers = db.scalars(select(ShareReviewer).where(ShareReviewer.link_id == ctx.link.id)).all()
    return {
        "comments": [comment_out(c, viewer=ctx.reviewer) for c in rows],
        "server_time": iso(now),
        "reviewers": [{"name": r.name, "completed": r.completed_at is not None} for r in reviewers],
        "version": ctx.doc.current_version,
    }


def _make_reviewer(
    db: Session, ctx: Ctx, name: str, email: str, principal: Principal, response: Response
) -> tuple[ShareReviewer, str]:
    name = _clean(name, 120)
    email = (email or "").strip().lower()
    if ctx.invite is not None:
        email = ctx.invite.email
    elif principal.user is not None and _principal_email(principal):
        email = _principal_email(principal) or email
    if not name:
        raise _err(400, "invalid_name", "Please enter your name.")
    if not mailer.is_valid_email(email):
        raise _err(400, "invalid_email", "Please enter a valid email address.")
    tok, th = _new_token()
    r = ctx.reviewer
    if r is not None and r.email == email:
        r.name, r.token_hash = name, th
    else:
        r = ShareReviewer(
            link_id=ctx.link.id,
            invite_id=ctx.invite.id if ctx.invite else None,
            user_id=principal.user.id if principal.user else None,
            name=name,
            email=email,
            token_hash=th,
            created=_now(),
            last_seen=_now(),
        )
        db.add(r)
    db.flush()
    ctx.reviewer = r
    _set_cookie(response, _cookie_key("fr", ctx.link), tok, 180 * 24 * 3600)
    return r, tok


@router.get("/public/{token}/reviewers/me")
def public_me(ctx: Ctx = Depends(public_ctx)):
    return {"reviewer": reviewer_out(ctx.reviewer)}


@router.post("/public/{token}/reviewers/me")
def public_identify(
    body: IdentityIn,
    response: Response,
    ctx: Ctx = Depends(public_ctx),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    r, tok = _make_reviewer(db, ctx, body.name, body.email, principal, response)
    return {"reviewer": reviewer_out(r), "reviewer_token": tok}


@router.post("/public/{token}/reviewers/me/complete")
def public_complete(ctx: Ctx = Depends(public_ctx), db: Session = Depends(get_db)):
    if ctx.reviewer is None:
        raise _err(401, "identity_required", "Tell us who you are first.")
    r = ctx.reviewer
    db.flush()
    # Conditional UPDATE: only one of several concurrent submits wins and logs the completion.
    won = (
        db.execute(
            update(ShareReviewer)
            .where(ShareReviewer.id == r.id, ShareReviewer.completed_at.is_(None))
            .values(completed_at=_now())
            .execution_options(synchronize_session=False)
        ).rowcount
        == 1
    )
    db.refresh(r)
    if won:
        if r.invite_id:
            inv = ctx.invite if ctx.invite is not None and ctx.invite.id == r.invite_id else None
            inv = inv or db.get(ShareInvite, r.invite_id)
            if inv is not None and inv.completed_at is None:
                inv.completed_at = r.completed_at
        n = (
            db.scalar(
                select(func.count())
                .select_from(ReviewComment)
                .where(ReviewComment.reviewer_id == r.id, ReviewComment.deleted.is_(False))
            )
            or 0
        )
        _event(db, ctx.link, "completed", reviewer=r, invite=ctx.invite, data={"comments": int(n)})
        _owner_alert(
            db,
            ctx.link,
            "completed",
            f"{r.name} completed their review of “{ctx.doc.name}”",
            f"{r.name} ({r.email}) left {n} comment(s) and marked the review complete.",
        )
    return {"reviewer": reviewer_out(r), "completed": True}


@router.post("/public/{token}/open")
def public_open_copy(
    token: str,
    request: Request,
    ctx: Ctx = Depends(public_ctx),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Copy the shared PDF into the caller's temporary uploads so it opens in the AM PDF Editor viewer.

    The copy is marked as coming from a share link, so the viewer opens it in Protected View
    when it carries JavaScript, Launch actions or embedded files. Needs download permission.
    """
    if not ctx.can_download:
        raise _err(403, "download_disabled", "The owner turned off downloads for this document.")
    from ..pdfutil import file_out
    from ..routers.files import mark_origin

    path = service.document_path(ctx.doc)
    saved = store.save_bytes(Path(path).read_bytes(), service.download_name(ctx.doc, path), "application/pdf")
    mark_origin(saved.file_id, "share", (ctx.link.owner_name or "")[:255])
    if not ctx.is_owner:
        _event(
            db,
            ctx.link,
            "downloaded",
            reviewer=ctx.reviewer,
            invite=ctx.invite,
            visitor=_visitor(request, principal),
            actor=_who(ctx) if ctx.reviewer or ctx.invite else "",
        )
    return {"file": file_out(saved), "origin": "share"}


@router.post("/public/{token}/events")
def public_event(
    body: EventIn,
    request: Request,
    ctx: Ctx = Depends(public_ctx),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    if body.kind == "printed" and not ctx.can_print:
        raise _err(403, "print_disabled", "The owner turned off printing for this document.")
    if body.kind == "downloaded" and not ctx.can_download:
        raise _err(403, "download_disabled", "The owner turned off downloads for this document.")
    if not ctx.is_owner:
        _event(
            db,
            ctx.link,
            body.kind,
            reviewer=ctx.reviewer,
            invite=ctx.invite,
            visitor=_visitor(request, principal),
            actor=_who(ctx) if ctx.reviewer or ctx.invite else "",
        )
        if body.kind == "downloaded":
            _hook(db, ctx, "share.downloaded")
    return {"recorded": True}


@router.post("/public/{token}/comments")
def public_add_comment(
    body: CommentIn,
    request: Request,
    response: Response,
    ctx: Ctx = Depends(public_ctx),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    if not ctx.can_comment:
        raise _err(403, "comments_disabled", "This document is shared for viewing only.")
    _limit(request, "comment", share_settings.comment_burst, share_settings.comment_per_second)
    token_out = None
    if ctx.reviewer is None:
        if body.name and body.email:
            _, token_out = _make_reviewer(db, ctx, body.name, body.email, principal, response)
        elif principal.user is not None:
            name, email = _owner_name(principal)
            _, token_out = _make_reviewer(db, ctx, name, email or "", principal, response)
        else:
            raise _err(401, "identity_required", "Tell us your name and email before commenting.")
    r = ctx.reviewer
    assert r is not None
    if not _COLOR_RE.match(body.color or ""):
        raise _err(400, "invalid_color", "Colors are #rrggbb.")
    total = db.scalar(select(func.count()).select_from(ReviewComment).where(ReviewComment.link_id == ctx.link.id)) or 0
    if total >= share_settings.max_comments_per_link:
        raise _err(409, "too_many_comments", "This review has reached the maximum number of comments.")
    contents = (
        _clean(body.contents, 10000)
        if body.type in ("note", "freetext") or body.parent_id
        else body.contents.strip()[:10000]
    )
    now = _now()
    c = ReviewComment(
        link_id=ctx.link.id,
        reviewer_id=r.id,
        author=r.name,
        email=r.email,
        contents=_CTRL.sub("", contents),
        color=body.color.lower(),
        created=now,
        updated=now,
    )
    if body.parent_id:
        root = _root_of(db, ctx.link, body.parent_id)
        if not c.contents:
            raise _err(400, "empty_reply", "Write a reply first.")
        c.parent_id, c.page, c.type, c.geometry, c.color = root.id, root.page, "note", {}, root.color
    else:
        sizes = _page_sizes(ctx.doc)
        if body.page > len(sizes):
            raise _err(400, "invalid_page", "That page does not exist.")
        g = _geometry(body.type, body, sizes[body.page - 1])
        if body.type in ("highlight", "underline", "strikeout") and not g.get("quads"):
            quads, text = _snap_quads(ctx.doc, body.page, g["rect"])
            g["quads"] = quads or [g["rect"]]
            if text:
                g["text"] = text
        if body.type in ("note", "freetext") and not c.contents:
            raise _err(400, "empty_comment", "Write a comment first.")
        c.page, c.type, c.geometry = body.page, body.type, g
    db.add(c)
    db.flush()
    _event(
        db,
        ctx.link,
        "commented",
        reviewer=r,
        invite=ctx.invite,
        data={"comment_id": c.id, "reply": bool(c.parent_id), "page": c.page, "type": c.type},
    )
    _hook(db, ctx, "share.commented", comment_id=c.id, author=r.name, page=c.page)
    if _should_notify_comment(ctx.link.id, r.id):
        snippet = (c.contents or _LABELS.get(c.type, "comment"))[:200]
        _owner_alert(
            db,
            ctx.link,
            "comment",
            f"{r.name} {'replied' if c.parent_id else 'commented'} on “{ctx.doc.name}”",
            f"Page {c.page}: {snippet}",
        )
    out = comment_out(c, viewer=r)
    if token_out:
        out["reviewer_token"] = token_out
        out["reviewer"] = reviewer_out(r)
    return out


def _own_comment(db: Session, ctx: Ctx, comment_id: str) -> ReviewComment:
    if ctx.reviewer is None:
        raise _err(401, "identity_required", "Tell us who you are first.")
    cid = valid_uuid(comment_id)
    c = db.get(ReviewComment, cid) if cid else None
    if c is None or c.link_id != ctx.link.id or c.deleted:
        raise _err(404, "not_found", "Comment not found.")
    if c.reviewer_id != ctx.reviewer.id or c.is_owner:
        raise _err(403, "not_yours", "You can only change your own comments.")
    return c


@router.patch("/public/{token}/comments/{comment_id}")
def public_edit_comment(
    comment_id: str, body: CommentPatch, ctx: Ctx = Depends(public_ctx), db: Session = Depends(get_db)
):
    if not ctx.can_comment:
        raise _err(403, "comments_disabled", "This document is shared for viewing only.")
    c = _own_comment(db, ctx, comment_id)
    if body.contents is not None:
        c.contents = _clean(body.contents, 10000)
    if body.color is not None:
        if not _COLOR_RE.match(body.color):
            raise _err(400, "invalid_color", "Colors are #rrggbb.")
        c.color = body.color.lower()
    c.updated = _now()
    return comment_out(c, viewer=ctx.reviewer)


@router.delete("/public/{token}/comments/{comment_id}")
def public_delete_comment(comment_id: str, ctx: Ctx = Depends(public_ctx), db: Session = Depends(get_db)):
    c = _own_comment(db, ctx, comment_id)
    now = _now()
    c.deleted, c.contents, c.updated = True, "", now
    if c.parent_id is None:
        for child in db.scalars(
            select(ReviewComment).where(ReviewComment.parent_id == c.id, ReviewComment.deleted.is_(False))
        ):
            child.deleted, child.contents, child.updated = True, "", now
    return {"deleted": True, "id": c.id}
