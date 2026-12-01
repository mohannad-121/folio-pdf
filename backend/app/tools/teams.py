"""Teams & enterprise administration: organizations, members & roles, invitations, seats, shared
resources, an admin audit log and SAML SSO (Supabase Auth SSO).

Everything lives under ``/api/teams`` and needs accounts (``settings.accounts_enabled``). Without
accounts (single-user self-host / desktop) a team makes no sense, so every endpoint answers
``404 {code: "teams_unavailable"}``.

Roles
    owner    everything, including deleting the org, promoting owners and SSO
    admin    settings, invitations, members (not owners), shared resources, audit log, SSO
    billing  seat assignment and the member list
    member   sees the org, its members and shared resources; can leave

Seats
    The org's billing owner (``Organization.owner_user_id``) decides the seat count:
    ``plans.LIMITS[owner_tier]["team_seats"]`` (Max = 5, every other tier = 1, the owner's own seat).
    Seats are a pool of the owner's subscription shared by every org that owner bills, and the
    owner always keeps one. A member holding a seat gets the owner's plan: see
    :func:`effective_tier_for`.

SSO
    AM PDF Editor verifies that an org controls its email domain (DNS TXT ``folio-verify=<token>``) and
    stores the Supabase SAML provider id. The SAML identity provider itself must be registered in
    the Supabase project (``supabase sso add --type saml --domains <domain> ...``). With
    ``FOLIO_SUPABASE_SECRET_KEY`` set, AM PDF Editor checks the Admin API for a provider covering the
    domain and only advertises SSO on the login page when one exists. ``enforce`` applies to
    AM PDF Editor's own team endpoints (members of the domain must hold a SAML session to act in the org);
    it cannot stop a user from signing in to Supabase with a password - disable password sign-in
    for that domain in Supabase if you need that.

Helpers other modules may import (read-only; they never raise for a missing org):

* ``effective_tier_for(user) -> str``  the user's own tier, raised to the tier of any org owner who
  assigned them a seat (within that owner's seat pool: ``team_seats`` shared across every org the
  owner bills, one of which is always the owner's own).
* ``org_requires_mfa(user) -> bool``    True when any org the user belongs to requires MFA.
* ``shared_refs(db, user, kind) -> list[dict]``  resources shared with the user's orgs:
  ``[{org_id, org_name, kind, ref_id, label, shared_by}]``. A module that owns ``kind`` should check
  that ``ref_id`` still belongs to ``shared_by`` before serving it.
* ``org_ids_for(db, user_id) -> list[str]``
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import html
import io
import logging
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import mailer, plans
from ..auth import ACTIVE_STATUSES, AdminError, Principal, admin_request, client_ip, has_verified_factor, require_user
from ..config import settings
from ..db import User, get_db, iso, session_scope, to_naive_utc, utcnow, valid_uuid
from ..models.teams import Invitation, Membership, Organization, SharedResource, TeamAuditEvent, user_id_matches

log = logging.getLogger("folio.teams")


class TeamsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_TEAMS_", env_file=".env", extra="ignore")

    invite_ttl_days: int = 7
    max_orgs_per_owner: int = 20  # even on Max
    max_members: int = 1000
    max_invites_per_request: int = 50
    max_pending_invitations: int = 500
    public_rate_per_minute: int = 30  # per IP, for the unauthenticated lookup / preview endpoints
    accept_rate_per_minute: int = 20
    dns_timeout: float = 5.0


teams_settings = TeamsSettings()

ROLES = ("owner", "admin", "member", "billing")
Role = Literal["owner", "admin", "member", "billing"]
InviteRole = Literal["admin", "member", "billing"]
ADMINS = ("owner", "admin")
SEAT_MANAGERS = ("owner", "admin", "billing")
SHARE_KINDS = ("template", "stamp", "action", "policy", "redaction-codes", "esign-template")
ShareKind = Literal["template", "stamp", "action", "policy", "redaction-codes", "esign-template"]
VERIFY_PREFIX = "folio-verify="
SSO_AMR = ("sso/saml", "sso")

# ---- plan metadata (merged into app.plans) --------------------------------------------------

TOOL_TIERS = {"teams": "free", "teams-sso": "max", "team-admin": "free"}
TOOL_LABELS = {"teams": "Team workspace", "teams-sso": "Single sign-on (SAML)", "team-admin": "Team admin console"}
_P = "/api/teams"
ROUTE_TOOLS = {
    ("POST", f"{_P}/orgs"): "teams",
    ("PATCH", f"{_P}/orgs/{{org_id}}"): "teams",
    ("DELETE", f"{_P}/orgs/{{org_id}}"): "teams",
    ("PATCH", f"{_P}/orgs/{{org_id}}/members/{{user_id}}"): "teams",
    ("DELETE", f"{_P}/orgs/{{org_id}}/members/{{user_id}}"): "teams",
    ("POST", f"{_P}/orgs/{{org_id}}/members/{{user_id}}/seat"): "teams",
    ("POST", f"{_P}/orgs/{{org_id}}/invitations"): "teams",
    ("DELETE", f"{_P}/orgs/{{org_id}}/invitations/{{invitation_id}}"): "teams",
    ("POST", f"{_P}/orgs/{{org_id}}/invitations/{{invitation_id}}/resend"): "teams",
    ("POST", f"{_P}/invitations/accept"): "teams",
    ("POST", f"{_P}/invitations/preview"): "teams",
    ("POST", f"{_P}/orgs/{{org_id}}/shared"): "teams",
    ("DELETE", f"{_P}/orgs/{{org_id}}/shared/{{share_id}}"): "teams",
    ("POST", f"{_P}/orgs/{{org_id}}/sso"): "teams-sso",
    ("POST", f"{_P}/orgs/{{org_id}}/sso/verify"): "teams-sso",
    ("DELETE", f"{_P}/orgs/{{org_id}}/sso"): "teams-sso",
}
NON_TASK_TOOLS = {"teams", "teams-sso"}
FEATURES = {
    "max": [
        "Team workspace: organizations, roles, invitations and 5 shared seats",
        "SAML single sign-on with verified company domains",
        "Admin audit log with CSV export",
    ],
}
# plans.py still advertises the team workspace as "coming soon"; this module delivers it, so drop that
# one stale bullet (a no-op once plans.py is updated) instead of listing the workspace twice.
_STALE_BULLET = "Team workspace with 5 seats (coming soon)"
if _STALE_BULLET in plans.FEATURES.get("max", []):
    plans.FEATURES["max"] = [b for b in plans.FEATURES["max"] if b != _STALE_BULLET]


# ---- errors / guards ------------------------------------------------------------------------


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def require_teams() -> None:
    if not settings.accounts_enabled:
        raise _err(404, "teams_unavailable", "Teams need accounts, which are not enabled on this server.")


router = APIRouter(prefix="/api/teams", tags=["teams"], dependencies=[Depends(require_teams)])


class _RateLimiter:
    """Sliding one-minute window per key (in-process; good enough for a single API process)."""

    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = {}
        self.lock = threading.Lock()

    def check(self, key: str, limit: int) -> None:
        now = time.monotonic()
        with self.lock:
            q = self.hits.setdefault(key, deque())
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= limit:
                raise _err(429, "rate_limited", "Too many requests. Please wait a minute and try again.")
            q.append(now)
            if len(self.hits) > 10000:  # drop idle keys
                for k in [k for k, v in self.hits.items() if not v or now - v[-1] > 60]:
                    self.hits.pop(k, None)

    def reset(self) -> None:
        with self.lock:
            self.hits.clear()


_limiter = _RateLimiter()


# ---- tiers / seats --------------------------------------------------------------------------


def _own_tier(user: User | None) -> str:
    """The user's tier from their own subscription (mirrors auth.effective_tier, no recursion)."""
    if not settings.billing_enabled:
        return "max"
    if user is None:
        return "free"
    if user.plan_status in ACTIVE_STATUSES and user.plan in plans.TIERS:
        return user.plan
    return "free"


def _seat_cap(db: Session, org: Organization) -> int:
    owner = db.get(User, org.owner_user_id)
    tier = _own_tier(owner)
    limits = plans.limits_for(tier) if settings.billing_enabled else plans.unlocked_limits()
    return int(limits.get("team_seats") or 1)


def _seat_holders(db: Session, org_id: str) -> list[Membership]:
    return list(
        db.scalars(
            select(Membership)
            .where(Membership.org_id == org_id, Membership.seat_assigned.is_(True))
            .order_by(Membership.seat_assigned_at, Membership.id)
        )
    )


def _pool_holders(db: Session, owner_uid: str) -> list[str]:
    """Distinct users (other than the owner) holding a seat in any org billed to ``owner_uid``.

    Seats belong to the owner's subscription, not to an org: an owner of several orgs shares one
    pool of ``team_seats`` across all of them. The owner always occupies one seat themselves, so
    at most ``team_seats - 1`` other people can hold a seat. Ordered by first assignment time.
    """
    rows = db.execute(
        select(Membership.user_id, func.min(Membership.seat_assigned_at), func.min(Membership.id))
        .join(Organization, Organization.id == Membership.org_id)
        .where(
            Organization.owner_user_id == owner_uid,
            Membership.seat_assigned.is_(True),
            Membership.user_id != owner_uid,
        )
        .group_by(Membership.user_id)
    ).all()
    rows.sort(key=lambda r: (r[1] is None, r[1] or datetime.min, r[2]))
    return [r[0] for r in rows]


def _seats_out(db: Session, org: Organization) -> dict:
    """Seat usage of the owner's subscription (shared by every org the owner bills)."""
    return {
        "used": 1 + len(_pool_holders(db, org.owner_user_id)),
        "total": _seat_cap(db, org),
        "in_org": len(_seat_holders(db, org.id)),
    }


def effective_tier_for(user: User | None) -> str:
    """The user's own tier, or the tier of an org owner who gave them a seat, whichever is higher.

    Seats come from the owner's subscription: the owner always keeps one, and only the first
    ``team_seats - 1`` other seat holders across *all* orgs the owner bills (by assignment time)
    get the owner's tier. So a 5-seat Max plan grants Max to at most 4 other people, however many
    orgs the owner creates, and a downgraded owner cannot keep granting a higher tier.
    """
    own = _own_tier(user)
    if user is None or not settings.billing_enabled or own == "max":
        return own
    best = own
    try:
        with session_scope() as db:
            owner_ids = set(
                db.scalars(
                    select(Organization.owner_user_id)
                    .join(Membership, Membership.org_id == Organization.id)
                    .where(Membership.user_id == user.id, Membership.seat_assigned.is_(True))
                )
            )
            for owner_id in owner_ids:
                if owner_id == user.id:
                    continue
                owner_tier = _own_tier(db.get(User, owner_id))
                if plans.tier_rank(owner_tier) <= plans.tier_rank(best):
                    continue
                cap = int(plans.limits_for(owner_tier).get("team_seats") or 1)
                if user.id in _pool_holders(db, owner_id)[: max(cap - 1, 0)]:
                    best = owner_tier
    except Exception as e:  # noqa: BLE001 - entitlement lookups must never break a request
        log.warning("Could not resolve team seats for %s: %s", user.id, e)
    return best


def org_requires_mfa(user: User | None) -> bool:
    """True when any organization the user belongs to has ``require_mfa`` on."""
    if user is None or not settings.accounts_enabled:
        return False
    try:
        with session_scope() as db:
            orgs = db.scalars(
                select(Organization)
                .join(Membership, Membership.org_id == Organization.id)
                .where(Membership.user_id == user.id)
            ).all()
            return any(bool((o.settings or {}).get("require_mfa")) for o in orgs)
    except Exception as e:  # noqa: BLE001
        log.warning("Could not read org MFA policy for %s: %s", user.id, e)
        return False


def org_ids_for(db: Session, user_id: str) -> list[str]:
    return list(db.scalars(select(Membership.org_id).where(Membership.user_id == user_id)))


def shared_refs(db: Session, user: User | None, kind: str) -> list[dict]:
    """Resources of ``kind`` shared with any org ``user`` is a member of."""
    if user is None or kind not in SHARE_KINDS:
        return []
    ids = org_ids_for(db, user.id)
    if not ids:
        return []
    rows = db.execute(
        select(SharedResource, Organization.name)
        .join(Organization, Organization.id == SharedResource.org_id)
        .where(SharedResource.org_id.in_(ids), SharedResource.kind == kind)
        .order_by(SharedResource.created)
    ).all()
    return [
        {
            "org_id": r.org_id,
            "org_name": name,
            "kind": r.kind,
            "ref_id": r.ref_id,
            "label": r.label,
            "shared_by": r.shared_by,
        }
        for r, name in rows
    ]


def can_use_shared(db: Session, user: User | None, kind: str, ref_id: str) -> SharedResource | None:
    """The share that lets ``user`` use resource ``ref_id`` of ``kind``, or ``None``.

    The resource must be shared with an org ``user`` belongs to, and it must still belong to the
    member who shared it: a resource that was deleted, or (for tables keyed by id) reassigned to
    someone else since, is no longer usable through the old share.
    """
    if user is None or kind not in SHARE_KINDS or not ref_id:
        return None
    ids = org_ids_for(db, user.id)
    if not ids:
        return None
    shares = db.scalars(
        select(SharedResource).where(
            SharedResource.org_id.in_(ids), SharedResource.kind == kind, SharedResource.ref_id == str(ref_id)
        )
    ).all()
    if not shares:
        return None
    model = _resource_model(kind)
    if model is None:
        return None
    row = db.get(model, ref_id)
    if row is None:
        return None
    owner = str(getattr(row, "owner", "") or "")
    for share in shares:
        # The sharer must still be a member of the org the resource was shared with.
        member = db.scalar(
            select(Membership).where(Membership.org_id == share.org_id, Membership.user_id == share.shared_by)
        )
        if member is not None and hmac.compare_digest(owner.encode(), str(share.shared_by).encode()):
            return share
    return None


# ---- small helpers --------------------------------------------------------------------------

_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?$")
_DOMAIN_RE = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:40].strip("-") or "team"


def normalize_domain(value: str) -> str | None:
    d = (value or "").strip().lower().rstrip(".")
    if d.startswith("@"):
        d = d[1:]
    try:
        d = d.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    return d if _DOMAIN_RE.match(d) else None


def _email_domain(email: str | None) -> str:
    return (email or "").rsplit("@", 1)[-1].strip().lower() if email and "@" in email else ""


def _org_settings(org: Organization) -> dict:
    s = dict(org.settings or {})
    s.setdefault("require_mfa", False)
    s.setdefault("allowed_email_domains", [])
    s.setdefault("sso", None)
    return s


def _domain_allowed(org: Organization, email: str) -> bool:
    allowed = _org_settings(org)["allowed_email_domains"]
    if not allowed:
        return True
    dom = _email_domain(email)
    return any(dom == a or dom.endswith("." + a) for a in allowed)


def _audit(
    db: Session,
    org_id: str,
    principal: Principal | None,
    action: str,
    target: str | None = None,
    data: dict | None = None,
    ip: str | None = None,
) -> None:
    db.add(
        TeamAuditEvent(
            org_id=org_id,
            actor_user_id=principal.user.id if principal and principal.user else None,
            action=action,
            target=(target or None) and str(target)[:320],
            data=data or {},
            ip=ip or (principal.ip if principal else None),
        )
    )


def _get_org(db: Session, org_id: str) -> Organization:
    if valid_uuid(org_id) is None:
        raise _err(404, "not_found", "Organization not found.")
    org = db.get(Organization, org_id)
    if org is None:
        raise _err(404, "not_found", "Organization not found.")
    return org


def _membership(db: Session, org_id: str, user_id: str) -> Membership | None:
    return db.scalar(select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id))


def _sso_required(org: Organization, principal: Principal, m: Membership) -> bool:
    sso = _org_settings(org)["sso"] or {}
    if not (sso.get("enforce") and sso.get("verified") and sso.get("domain")):
        return False
    if m.role == "owner" or principal.via != "supabase":
        return False  # owners are the break-glass account; API keys are already Max-only secrets
    if _email_domain(principal.email) != sso["domain"]:
        return False
    return not any(a in SSO_AMR for a in principal.amr)


def _access(
    db: Session,
    org_id: str,
    principal: Principal,
    roles: tuple[str, ...] | None = None,
    *,
    mutate: bool = False,
) -> tuple[Organization, Membership]:
    """The org and the caller's membership. Non-members get 404 (no existence leak)."""
    org = _get_org(db, org_id)
    m = _membership(db, org.id, principal.user.id)
    if m is None:
        raise _err(404, "not_found", "Organization not found.")
    if _sso_required(org, principal, m):
        raise _err(403, "sso_required", "This organization requires single sign-on. Sign in with SSO to continue.")
    if roles is not None and m.role not in roles:
        raise _err(403, "forbidden", "You don't have permission to do that in this organization.")
    if mutate and _org_settings(org)["require_mfa"] and principal.via == "supabase" and principal.aal != "aal2":
        raise _err(403, "mfa_required", "This organization requires two-step verification. Enter your code.")
    return org, m


def _user_out(u: User | None, uid: str) -> dict:
    return {"id": uid, "email": u.email if u else None, "name": u.name if u else None}


def _org_out(db: Session, org: Organization, m: Membership | None = None, *, full: bool = False) -> dict:
    s = _org_settings(org)
    member_count = db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == org.id)) or 0
    out: dict = {
        "id": org.id,
        "name": org.name,
        "slug": org.slug,
        "owner_user_id": org.owner_user_id,
        "created": iso(org.created),
        "member_count": member_count,
        "seats": _seats_out(db, org),
        "require_mfa": bool(s["require_mfa"]),
        "sso_enabled": bool((s["sso"] or {}).get("verified")),
    }
    if m is not None:
        out["role"] = m.role
        out["seat_assigned"] = bool(m.seat_assigned)
    if full:
        sso = dict(s["sso"] or {})
        out["settings"] = {
            "require_mfa": bool(s["require_mfa"]),
            "allowed_email_domains": list(s["allowed_email_domains"]),
            "sso": _sso_out(sso) if sso else None,
        }
    return out


def _sso_out(sso: dict) -> dict:
    token = sso.get("verify_token") or ""
    domain = sso.get("domain") or ""
    return {
        "domain": domain,
        "provider_id": sso.get("provider_id"),
        "enforce": bool(sso.get("enforce")),
        "verified": bool(sso.get("verified")),
        "verified_at": sso.get("verified_at"),
        "last_checked_at": sso.get("last_checked_at"),
        "last_error": sso.get("last_error"),
        "provider_status": sso.get("provider_status") or "unknown",
        "provider_error": sso.get("provider_error"),
        "txt_record": {"type": "TXT", "name": domain, "value": f"{VERIFY_PREFIX}{token}"} if token else None,
    }


def _member_out(m: Membership, u: User | None) -> dict:
    return {
        **_user_out(u, m.user_id),
        "user_id": m.user_id,
        "role": m.role,
        "seat_assigned": bool(m.seat_assigned),
        "joined_at": iso(m.joined_at),
    }


def _invite_status(inv: Invitation) -> str:
    if inv.accepted_at:
        return "accepted"
    if inv.revoked_at:
        return "revoked"
    if inv.expires_at <= utcnow():
        return "expired"
    return "pending"


def _invite_out(inv: Invitation, inviter: User | None = None) -> dict:
    return {
        "id": inv.id,
        "email": inv.email,
        "role": inv.role,
        "status": _invite_status(inv),
        "created_at": iso(inv.created_at),
        "expires_at": iso(inv.expires_at),
        "last_sent_at": iso(inv.last_sent_at),
        "send_count": inv.send_count,
        "delivered": bool(inv.delivered),
        "invited_by": _user_out(inviter, inv.invited_by) if inviter is not None else {"id": inv.invited_by},
        "accepted_at": iso(inv.accepted_at),
        "revoked_at": iso(inv.revoked_at),
    }


def _join_link(token: str) -> str:
    return f"{settings.public_url.rstrip('/')}/teams/join/{token}"


def _send_invite(org: Organization, inv: Invitation, token: str, inviter: Principal) -> bool:
    link = _join_link(token)
    who = (inviter.user.name or inviter.user.email) if inviter.user else "A teammate"
    days = teams_settings.invite_ttl_days
    text = (
        f"{who} invited you to join {org.name} on AM PDF Editor as {inv.role}.\n\n"
        f"Accept the invitation: {link}\n\n"
        f"Sign in (or create an account) with {inv.email} to accept. The link expires in {days} days.\n"
        "If you weren't expecting this, you can ignore this email."
    )
    e = html.escape
    body = (
        '<div style="font-family:system-ui,sans-serif;max-width:520px;margin:auto;color:#0f172a">'
        f'<h2 style="margin:0 0 12px">Join {e(org.name)} on AM PDF Editor</h2>'
        f"<p>{e(who)} invited you to join <strong>{e(org.name)}</strong> as <strong>{e(inv.role)}</strong>.</p>"
        f'<p><a href="{e(link)}" style="display:inline-block;background:#4f46e5;color:#fff;padding:10px 18px;'
        'border-radius:8px;text-decoration:none">Accept invitation</a></p>'
        f'<p style="color:#64748b;font-size:13px">Sign in with {e(inv.email)} to accept. '
        f"The link expires in {days} days. If you weren't expecting this, ignore this email.</p></div>"
    )
    try:
        res = mailer.send(
            inv.email,
            f"{who} invited you to {org.name} on AM PDF Editor",
            text,
            body,
            reply_to=inviter.user.email if inviter.user else None,
            sender_name=who,
        )
    except ValueError:
        return False
    return res.delivered


def _new_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    return token, _hash_token(token)


def _owners(db: Session, org_id: str) -> list[Membership]:
    return list(
        db.scalars(
            select(Membership).where(Membership.org_id == org_id, Membership.role == "owner").order_by(Membership.id)
        )
    )


def _repoint_billing_owner(db: Session, org: Organization, leaving_uid: str) -> None:
    """When the billing owner stops being an owner, the longest-standing remaining owner takes over."""
    if org.owner_user_id != leaving_uid:
        return
    for o in _owners(db, org.id):
        if o.user_id != leaving_uid:
            org.owner_user_id = o.user_id
            if not o.seat_assigned:  # the billing owner always holds a seat
                o.seat_assigned = True
                o.seat_assigned_at = utcnow()
            return


def _enforce_seat_cap(db: Session, org: Organization) -> None:
    cap = _seat_cap(db, org)
    if 1 + len(_pool_holders(db, org.owner_user_id)) > cap:
        db.rollback()
        raise HTTPException(
            status_code=402,
            detail={
                "code": "upgrade_required",
                "required_plan": "max",
                "feature": "team_seats",
                "limit": cap,
                "message": f"All {cap} seat{'s' if cap != 1 else ''} of the owner's plan are in use "
                "(seats are shared across every organization the owner bills). "
                f"The organization owner can upgrade to Max for {plans.LIMITS['max']['team_seats']} seats.",
            },
        )


# ---- schemas --------------------------------------------------------------------------------


class OrgCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=48)


class OrgSettingsPatch(BaseModel):
    require_mfa: bool | None = None
    allowed_email_domains: list[str] | None = Field(default=None, max_length=50)


class OrgPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    settings: OrgSettingsPatch | None = None


class MemberPatch(BaseModel):
    role: Role


class SeatIn(BaseModel):
    assigned: bool


class InviteIn(BaseModel):
    emails: list[str] = Field(min_length=1, max_length=200)
    role: InviteRole = "member"


class ResendIn(BaseModel):
    send_email: bool = True


class TokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class ShareIn(BaseModel):
    kind: ShareKind
    ref_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    label: str | None = Field(default=None, max_length=200)


class SsoIn(BaseModel):
    domain: str = Field(min_length=3, max_length=253)
    provider_id: str | None = Field(default=None, max_length=64)
    enforce: bool = False


# ---- organizations --------------------------------------------------------------------------


@router.post("/orgs", status_code=201)
def create_org(body: OrgCreate, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    uid = principal.user.id
    owned = db.scalar(select(func.count()).select_from(Organization).where(Organization.owner_user_id == uid)) or 0
    if owned >= 1 and not plans.tier_at_least(_own_tier(db.get(User, uid)), "max"):
        raise HTTPException(
            status_code=402,
            detail={
                "code": "upgrade_required",
                "required_plan": "max",
                "feature": "teams",
                "message": "You already own an organization. Upgrade to Max to create more.",
            },
        )
    if owned >= teams_settings.max_orgs_per_owner:
        raise _err(400, "org_limit", f"You can own at most {teams_settings.max_orgs_per_owner} organizations.")
    name = body.name.strip()
    if not name:
        raise _err(400, "invalid_name", "Give your organization a name.")
    if body.slug:
        slug = body.slug.strip().lower()
        if not _SLUG_RE.match(slug):
            raise _err(400, "invalid_slug", "Use 1-48 lowercase letters, digits and dashes for the URL name.")
        if db.scalar(select(Organization.id).where(Organization.slug == slug)):
            raise _err(409, "slug_taken", "That URL name is taken.")
    else:
        base = _slugify(name)
        slug = base
        while db.scalar(select(Organization.id).where(Organization.slug == slug)):
            slug = f"{base}-{secrets.token_hex(3)}"
    org = Organization(
        name=name,
        slug=slug,
        owner_user_id=uid,
        settings={"require_mfa": False, "allowed_email_domains": [], "sso": None},
    )
    db.add(org)
    db.flush()
    now = utcnow()
    m = Membership(org_id=org.id, user_id=uid, role="owner", seat_assigned=True, seat_assigned_at=now, joined_at=now)
    db.add(m)
    _audit(db, org.id, principal, "org.create", org.name, {"slug": slug})
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise _err(409, "slug_taken", "That URL name is taken.") from e
    return _org_out(db, org, m, full=True)


@router.get("/orgs/mine")
def my_orgs(principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Organization, Membership)
        .join(Membership, Membership.org_id == Organization.id)
        .where(Membership.user_id == principal.user.id)
        .order_by(Organization.created)
    ).all()
    return [_org_out(db, o, m) for o, m in rows]


@router.get("/orgs/{org_id}")
def get_org(org_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    org, m = _access(db, org_id, principal)
    return _org_out(db, org, m, full=m.role in ADMINS)


@router.patch("/orgs/{org_id}")
def patch_org(org_id: str, body: OrgPatch, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    org, m = _access(db, org_id, principal, ADMINS, mutate=True)
    changes: dict = {}
    if body.name is not None and body.name.strip() and body.name.strip() != org.name:
        changes["name"] = {"from": org.name, "to": body.name.strip()}
        org.name = body.name.strip()
    s = _org_settings(org)
    if body.settings is not None:
        if body.settings.require_mfa is not None and body.settings.require_mfa != s["require_mfa"]:
            if body.settings.require_mfa and principal.via == "supabase" and principal.aal != "aal2":
                factor = has_verified_factor(principal)
                if factor is False:
                    raise _err(
                        400,
                        "mfa_setup_required",
                        "Turn on two-step verification for your own account before requiring it for the team.",
                    )
                if factor:
                    raise _err(403, "mfa_required", "Enter your authenticator code to change this setting.")
            changes["require_mfa"] = body.settings.require_mfa
            s["require_mfa"] = body.settings.require_mfa
        if body.settings.allowed_email_domains is not None:
            doms: list[str] = []
            for raw in body.settings.allowed_email_domains:
                if not raw.strip():
                    continue
                d = normalize_domain(raw)
                if d is None:
                    raise _err(400, "invalid_domain", f"'{raw[:80]}' is not a valid domain.")
                if d not in doms:
                    doms.append(d)
            if doms != s["allowed_email_domains"]:
                changes["allowed_email_domains"] = doms
                s["allowed_email_domains"] = doms
    org.settings = s
    if changes:
        _audit(db, org.id, principal, "org.update", org.name, changes)
    db.commit()
    return _org_out(db, org, m, full=True)


@router.delete("/orgs/{org_id}", status_code=204)
def delete_org(org_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    org, _m = _access(db, org_id, principal, ("owner",), mutate=True)
    for model in (Membership, Invitation, SharedResource, TeamAuditEvent):
        for row in db.scalars(select(model).where(model.org_id == org.id)):
            db.delete(row)
    log.info("Organization %s (%s) deleted by %s", org.id, org.name, principal.user.id)
    db.delete(org)
    db.commit()
    return Response(status_code=204)


# ---- members --------------------------------------------------------------------------------


@router.get("/orgs/{org_id}/members")
def list_members(org_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    org, m = _access(db, org_id, principal)
    rows = db.execute(
        select(Membership, User)
        .outerjoin(User, user_id_matches(db, User.id, Membership.user_id))
        .where(Membership.org_id == org.id)
        .order_by(Membership.joined_at, Membership.id)
    ).all()
    return {
        "members": [_member_out(mm, u) for mm, u in rows],
        "seats": _seats_out(db, org),
        "my_role": m.role,
        "owner_user_id": org.owner_user_id,
    }


def _target(db: Session, org: Organization, user_id: str) -> Membership:
    target = _membership(db, org.id, user_id) if valid_uuid(user_id) else None
    if target is None:
        raise _err(404, "not_found", "Member not found.")
    return target


@router.patch("/orgs/{org_id}/members/{user_id}")
def patch_member(
    org_id: str,
    user_id: str,
    body: MemberPatch,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
):
    org, me = _access(db, org_id, principal, ADMINS, mutate=True)
    target = _target(db, org, user_id)
    old, new = target.role, body.role
    if old == new:
        return _member_out(target, db.get(User, target.user_id))
    if me.role != "owner" and ("owner" in (old, new)):
        raise _err(403, "forbidden", "Only an owner can change who is an owner.")
    if me.role != "owner" and old == "admin" and target.user_id != principal.user.id:
        raise _err(403, "forbidden", "Only an owner can change another admin's role.")
    if old == "owner" and len(_owners(db, org.id)) <= 1:
        raise _err(400, "last_owner", "An organization needs at least one owner. Promote someone else first.")
    target.role = new
    if old == "owner":
        db.flush()
        _repoint_billing_owner(db, org, target.user_id)
    u = db.get(User, target.user_id)
    _audit(db, org.id, principal, "member.role", u.email if u else target.user_id, {"from": old, "to": new})
    db.commit()
    return _member_out(target, u)


@router.delete("/orgs/{org_id}/members/{user_id}", status_code=204)
def remove_member(
    org_id: str, user_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db)
):
    leaving = user_id == principal.user.id
    org, me = _access(db, org_id, principal, None if leaving else ADMINS, mutate=not leaving)
    target = me if leaving else _target(db, org, user_id)
    if not leaving:
        if target.role == "owner" and me.role != "owner":
            raise _err(403, "forbidden", "Only an owner can remove another owner.")
        if target.role == "admin" and me.role != "owner":
            raise _err(403, "forbidden", "Only an owner can remove an admin.")
    if target.role == "owner" and len(_owners(db, org.id)) <= 1:
        raise _err(
            400,
            "last_owner",
            "You're the only owner. Make someone else an owner first, or delete the organization.",
        )
    u = db.get(User, target.user_id)
    role, seat = target.role, target.seat_assigned
    db.delete(target)
    db.flush()
    if role == "owner":
        _repoint_billing_owner(db, org, target.user_id)
    _audit(
        db,
        org.id,
        principal,
        "member.leave" if leaving else "member.remove",
        u.email if u else target.user_id,
        {"role": role, "had_seat": bool(seat)},
    )
    db.commit()
    return Response(status_code=204)


@router.post("/orgs/{org_id}/members/{user_id}/seat")
def set_seat(
    org_id: str,
    user_id: str,
    body: SeatIn,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
):
    org, _me = _access(db, org_id, principal, SEAT_MANAGERS, mutate=True)
    target = _target(db, org, user_id)
    if target.user_id == org.owner_user_id and not body.assigned:
        raise _err(400, "owner_seat", "The billing owner always keeps a seat: it comes with their subscription.")
    if bool(target.seat_assigned) != body.assigned:
        target.seat_assigned = body.assigned
        target.seat_assigned_at = utcnow() if body.assigned else None
        db.flush()
        if body.assigned:
            _enforce_seat_cap(db, org)  # raises -> the session rolls back
        u = db.get(User, target.user_id)
        _audit(db, org.id, principal, "seat.assign" if body.assigned else "seat.unassign", u.email if u else user_id)
        db.commit()
    return {
        **_member_out(target, db.get(User, target.user_id)),
        "seats": _seats_out(db, org),
    }


# ---- invitations ----------------------------------------------------------------------------


@router.post("/orgs/{org_id}/invitations", status_code=201)
def invite(org_id: str, body: InviteIn, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    org, _me = _access(db, org_id, principal, ADMINS, mutate=True)
    emails: list[str] = []
    for raw in body.emails:
        for part in re.split(r"[\s,;]+", raw or ""):
            e = part.strip().strip("<>").lower()
            if e and e not in emails:
                emails.append(e)
    if not emails:
        raise _err(400, "no_emails", "Enter at least one email address.")
    if len(emails) > teams_settings.max_invites_per_request:
        raise _err(400, "too_many", f"Invite at most {teams_settings.max_invites_per_request} people at a time.")
    pending = (
        db.scalar(
            select(func.count())
            .select_from(Invitation)
            .where(
                Invitation.org_id == org.id,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > utcnow(),
            )
        )
        or 0
    )
    members = db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == org.id)) or 0
    results = []
    for email in emails:
        if not mailer.is_valid_email(email):
            results.append({"email": email, "status": "invalid", "message": "Not a valid email address."})
            continue
        if not _domain_allowed(org, email):
            results.append(
                {"email": email, "status": "domain_not_allowed", "message": "This domain is not allowed for the team."}
            )
            continue
        existing_member = db.scalar(
            select(Membership.id)
            .join(User, user_id_matches(db, User.id, Membership.user_id))
            .where(Membership.org_id == org.id, func.lower(User.email) == email)
        )
        if existing_member:
            results.append({"email": email, "status": "already_member", "message": "Already a member."})
            continue
        if pending >= teams_settings.max_pending_invitations or members + pending >= teams_settings.max_members:
            results.append({"email": email, "status": "limit", "message": "Too many pending invitations."})
            continue
        # One live invitation per address: re-inviting replaces the old link.
        for old in db.scalars(
            select(Invitation).where(
                Invitation.org_id == org.id,
                Invitation.email == email,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
        ):
            old.revoked_at = utcnow()
        token, token_hash = _new_token()
        now = utcnow()
        inv = Invitation(
            org_id=org.id,
            email=email,
            role=body.role,
            token_hash=token_hash,
            expires_at=now + timedelta(days=teams_settings.invite_ttl_days),
            invited_by=principal.user.id,
            created_at=now,
            last_sent_at=now,
            send_count=1,
        )
        db.add(inv)
        db.flush()
        inv.delivered = _send_invite(org, inv, token, principal)
        pending += 1
        _audit(db, org.id, principal, "invitation.create", email, {"role": body.role, "delivered": inv.delivered})
        results.append(
            {
                "email": email,
                "status": "invited",
                "invitation": _invite_out(inv),
                "link": _join_link(token),
                "delivered": inv.delivered,
            }
        )
    db.commit()
    return {"results": results, "mail_configured": mailer.enabled()}


@router.get("/orgs/{org_id}/invitations")
def list_invitations(
    org_id: str,
    status: Literal["pending", "all"] = "pending",
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
):
    org, _me = _access(db, org_id, principal, ADMINS)
    q = select(Invitation, User).outerjoin(User, user_id_matches(db, User.id, Invitation.invited_by)).where(Invitation.org_id == org.id)
    if status == "pending":
        q = q.where(Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None))
    rows = db.execute(q.order_by(Invitation.created_at.desc()).limit(500)).all()
    return [_invite_out(inv, u) for inv, u in rows]


def _get_invitation(db: Session, org: Organization, invitation_id: str) -> Invitation:
    inv = db.get(Invitation, invitation_id) if valid_uuid(invitation_id) else None
    if inv is None or inv.org_id != org.id:
        raise _err(404, "not_found", "Invitation not found.")
    return inv


@router.delete("/orgs/{org_id}/invitations/{invitation_id}", status_code=204)
def revoke_invitation(
    org_id: str, invitation_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db)
):
    org, _me = _access(db, org_id, principal, ADMINS, mutate=True)
    inv = _get_invitation(db, org, invitation_id)
    if inv.accepted_at:
        raise _err(400, "invitation_used", "This invitation was already accepted.")
    if not inv.revoked_at:
        inv.revoked_at = utcnow()
        _audit(db, org.id, principal, "invitation.revoke", inv.email, {"role": inv.role})
        db.commit()
    return Response(status_code=204)


@router.post("/orgs/{org_id}/invitations/{invitation_id}/resend")
def resend_invitation(
    org_id: str,
    invitation_id: str,
    body: ResendIn | None = None,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Issue a fresh link (the old one stops working) with a new expiry; optionally email it again.

    ``{send_email: false}`` is the "copy link" action: links are only ever shown once, because the
    server keeps nothing but a hash of the token.
    """
    org, _me = _access(db, org_id, principal, ADMINS, mutate=True)
    inv = _get_invitation(db, org, invitation_id)
    if inv.accepted_at or inv.revoked_at:
        raise _err(400, "invitation_closed", "This invitation is no longer pending.")
    send = body.send_email if body else True
    token, inv.token_hash = _new_token()
    now = utcnow()
    inv.expires_at = now + timedelta(days=teams_settings.invite_ttl_days)
    delivered = False
    if send:
        delivered = _send_invite(org, inv, token, principal)
        inv.delivered = delivered
        inv.last_sent_at = now
        inv.send_count = (inv.send_count or 0) + 1
    _audit(db, org.id, principal, "invitation.resend" if send else "invitation.link", inv.email, {"emailed": send})
    db.commit()
    return {"invitation": _invite_out(inv), "link": _join_link(token), "delivered": delivered}


def _invitation_by_token(db: Session, token: str) -> Invitation:
    h = _hash_token(token)
    inv = db.scalar(select(Invitation).where(Invitation.token_hash == h))
    if inv is None or not hmac.compare_digest(inv.token_hash, h):
        raise _err(404, "invitation_not_found", "This invitation link is not valid. Ask for a new one.")
    return inv


@router.post("/invitations/preview")
def preview_invitation(body: TokenIn, request: Request, db: Session = Depends(get_db)):
    """What the join page shows before the user signs in (the token is the credential)."""
    _limiter.check(f"preview:{client_ip(request)}", teams_settings.public_rate_per_minute)
    inv = _invitation_by_token(db, body.token)
    org = db.get(Organization, inv.org_id)
    if org is None:
        raise _err(404, "invitation_not_found", "This invitation link is not valid. Ask for a new one.")
    inviter = db.get(User, inv.invited_by)
    s = _org_settings(org)
    sso = s["sso"] or {}
    return {
        "org": {"id": org.id, "name": org.name},
        "email": inv.email,
        "role": inv.role,
        "status": _invite_status(inv),
        "expires_at": iso(inv.expires_at),
        "invited_by": (inviter.name or inviter.email) if inviter else None,
        "sso": bool(sso.get("verified") and sso.get("domain") == _email_domain(inv.email)),
    }


@router.post("/invitations/accept")
def accept_invitation(
    body: TokenIn, request: Request, principal: Principal = Depends(require_user), db: Session = Depends(get_db)
):
    _limiter.check(f"accept:{client_ip(request)}", teams_settings.accept_rate_per_minute)
    inv = _invitation_by_token(db, body.token)
    org = db.get(Organization, inv.org_id)
    if org is None:
        raise _err(404, "invitation_not_found", "This invitation link is not valid. Ask for a new one.")
    uid = principal.user.id
    if inv.accepted_at:
        if inv.accepted_by == uid and _membership(db, org.id, uid):
            return {"org": _org_out(db, org, _membership(db, org.id, uid)), "already_member": True}
        raise _err(400, "invitation_used", "This invitation was already used.")
    if inv.revoked_at:
        raise _err(400, "invitation_revoked", "This invitation was cancelled. Ask for a new one.")
    if inv.expires_at <= utcnow():
        raise _err(400, "invitation_expired", "This invitation has expired. Ask for a new one.")
    email = (principal.email or "").strip().lower()
    if not email or not hmac.compare_digest(email.encode(), inv.email.encode()):
        raise _err(
            403,
            "email_mismatch",
            f"This invitation is for {inv.email}. Sign in with that address to accept it.",
            invited_email=inv.email,
        )
    if not _domain_allowed(org, email):
        raise _err(403, "domain_not_allowed", "Your email domain is not allowed in this organization.")
    sso = _org_settings(org)["sso"] or {}
    if (
        sso.get("enforce")
        and sso.get("verified")
        and _email_domain(email) == sso.get("domain")
        and principal.via == "supabase"
        and not any(a in SSO_AMR for a in principal.amr)
    ):
        raise _err(403, "sso_required", "This organization requires single sign-on. Sign in with SSO to accept.")
    m = _membership(db, org.id, uid)
    already = m is not None
    if not already:
        members = db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == org.id)) or 0
        if members >= teams_settings.max_members:
            raise _err(400, "org_full", "This organization has reached its member limit.")
    # Claim the invitation atomically: of several concurrent accepts exactly one wins the UPDATE,
    # so one membership and one audit row are written.
    inv_id = inv.id
    now = utcnow()
    claimed = db.execute(
        update(Invitation)
        .where(Invitation.id == inv_id, Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None))
        .values(accepted_at=now, accepted_by=uid)
        .execution_options(synchronize_session=False)
    ).rowcount
    if claimed != 1:
        db.rollback()
        return _accept_lost_race(db, org, inv_id, uid)
    if m is None:
        m = Membership(org_id=org.id, user_id=uid, role=inv.role, seat_assigned=False, joined_at=now)
        db.add(m)
    _audit(db, org.id, principal, "invitation.accept", email, {"role": inv.role, "already_member": already})
    try:
        db.commit()
    except IntegrityError:  # joined concurrently through another invitation
        db.rollback()
        m = _membership(db, org.id, uid)
        if m is None:
            raise _err(409, "conflict", "Could not join right now. Please try again.") from None
        return {"org": _org_out(db, org, m), "already_member": True}
    return {"org": _org_out(db, org, m), "already_member": already}


def _accept_lost_race(db: Session, org: Organization, inv_id: str, uid: str) -> dict:
    inv = db.get(Invitation, inv_id)
    if inv is not None:
        db.refresh(inv)
    if inv is not None and inv.revoked_at and not inv.accepted_at:
        raise _err(400, "invitation_revoked", "This invitation was cancelled. Ask for a new one.")
    m = _membership(db, org.id, uid)
    if inv is not None and inv.accepted_by == uid and m is not None:
        return {"org": _org_out(db, org, m), "already_member": True}
    raise _err(400, "invitation_used", "This invitation was already used.")


# ---- audit log ------------------------------------------------------------------------------


def _parse_since(value: str | None, field: str) -> datetime | None:
    if not value:
        return None
    try:
        return to_naive_utc(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))
    except ValueError as e:
        raise _err(400, "invalid_date", f"'{field}' must be an ISO date or date-time.") from e


def _audit_query(db: Session, org_id: str, action: str | None, actor: str | None, since, until):
    q = (
        select(TeamAuditEvent, User)
        .outerjoin(User, user_id_matches(db, User.id, TeamAuditEvent.actor_user_id))
        .where(TeamAuditEvent.org_id == org_id)
    )
    if action:
        a = action.strip()
        if a.endswith("*") or a.endswith("."):
            q = q.where(TeamAuditEvent.action.startswith(a.rstrip("*")))
        else:
            q = q.where(TeamAuditEvent.action == a)
    if actor:
        a = actor.strip().lower()
        if valid_uuid(a):
            q = q.where(TeamAuditEvent.actor_user_id == valid_uuid(a))
        else:
            q = q.where(func.lower(User.email).contains(a[:320]))
    if since:
        q = q.where(TeamAuditEvent.created >= since)
    if until:
        q = q.where(TeamAuditEvent.created <= until)
    return q


def _event_out(ev: TeamAuditEvent, u: User | None) -> dict:
    return {
        "id": ev.id,
        "action": ev.action,
        "target": ev.target,
        "data": ev.data or {},
        "ip": ev.ip,
        "created": iso(ev.created),
        "actor": _user_out(u, ev.actor_user_id) if ev.actor_user_id else None,
    }


@router.get("/orgs/{org_id}/audit")
def audit_log(
    org_id: str,
    action: str | None = Query(default=None, max_length=64),
    actor: str | None = Query(default=None, max_length=320),
    since: str | None = Query(default=None, max_length=40),
    until: str | None = Query(default=None, max_length=40),
    before: int | None = Query(default=None, ge=1),
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
):
    org, _me = _access(db, org_id, principal, ADMINS)
    q = _audit_query(db, org.id, action, actor, _parse_since(since, "since"), _parse_since(until, "until"))
    if before:
        q = q.where(TeamAuditEvent.id < before)
    rows = db.execute(q.order_by(TeamAuditEvent.id.desc()).limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    actions = sorted(set(db.scalars(select(TeamAuditEvent.action).where(TeamAuditEvent.org_id == org.id).distinct())))
    return {
        "events": [_event_out(ev, u) for ev, u in rows],
        "next_before": rows[-1][0].id if more and rows else None,
        "actions": actions,
    }


def _csv_cell(v: object) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s  # spreadsheet formula injection


@router.get("/orgs/{org_id}/audit/export")
def audit_export(
    org_id: str,
    action: str | None = Query(default=None, max_length=64),
    actor: str | None = Query(default=None, max_length=320),
    since: str | None = Query(default=None, max_length=40),
    until: str | None = Query(default=None, max_length=40),
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
):
    import json

    org, _me = _access(db, org_id, principal, ADMINS)
    q = _audit_query(db, org.id, action, actor, _parse_since(since, "since"), _parse_since(until, "until"))
    rows = db.execute(q.order_by(TeamAuditEvent.id.desc()).limit(50000)).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "time_utc", "actor_id", "actor_email", "action", "target", "ip", "details"])
    for ev, u in rows:
        w.writerow(
            [
                _csv_cell(x)
                for x in (
                    ev.id,
                    iso(ev.created),
                    ev.actor_user_id,
                    u.email if u else "",
                    ev.action,
                    ev.target,
                    ev.ip,
                    json.dumps(ev.data or {}, sort_keys=True),
                )
            ]
        )
    fname = f"{org.slug}-audit-{utcnow().strftime('%Y%m%d')}.csv"
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"', "Cache-Control": "no-store"},
    )


# ---- shared resources -----------------------------------------------------------------------


def _share_out(r: SharedResource, u: User | None = None) -> dict:
    return {
        "id": r.id,
        "kind": r.kind,
        "ref_id": r.ref_id,
        "label": r.label,
        "shared_by": _user_out(u, r.shared_by) if u is not None else {"id": r.shared_by},
        "created": iso(r.created),
    }


# kind -> (models module, class). Each table has ``id``, ``owner`` (principal subject) and ``name``.
_RESOURCE_MODELS: dict[str, tuple[str, str]] = {
    "template": ("app.models.create", "DocumentTemplate"),
    "stamp": ("app.models.stamps", "CustomStamp"),
    "action": ("app.models.actions", "SavedAction"),
    "policy": ("app.models.policies", "SecurityPolicy"),
    "redaction-codes": ("app.models.policies", "RedactionCodeSet"),
    "esign-template": ("app.models.esign", "EsignTemplate"),
}


def _resource_model(kind: str):
    """The owning module's table for ``kind``, or ``None`` if that module is not installed."""
    spec = _RESOURCE_MODELS.get(kind)
    if spec is None:
        return None
    try:
        import importlib

        return getattr(importlib.import_module(spec[0]), spec[1], None)
    except ImportError:
        return None


def _owned_resources(db: Session, kind: str, owner: str, limit: int = 200) -> list[dict] | None:
    model = _resource_model(kind)
    if model is None:
        return None
    rows = db.scalars(select(model).where(model.owner == owner).order_by(model.name).limit(limit))
    return [{"ref_id": r.id, "label": r.name} for r in rows]


def _own_resource_label(db: Session, kind: str, ref_id: str, owner: str) -> str | None:
    """The resource's name if ``owner`` owns it. Raises 404 when it doesn't exist or isn't theirs.
    Returns ``None`` (no check possible) when the owning module is not installed."""
    model = _resource_model(kind)
    if model is None:
        return None
    row = db.get(model, ref_id)
    if row is None or not hmac.compare_digest(str(row.owner).encode(), owner.encode()):
        raise _err(404, "resource_not_found", "You can only share your own resources, and this one wasn't found.")
    return str(row.name or "") or None


@router.get("/orgs/{org_id}/shareable")
def list_shareable(
    org_id: str,
    kind: ShareKind = Query(),
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
):
    """The signed-in admin's own resources of ``kind`` (for the share picker)."""
    org, _me = _access(db, org_id, principal, ADMINS)
    items = _owned_resources(db, kind, principal.subject)
    shared = set(
        db.scalars(select(SharedResource.ref_id).where(SharedResource.org_id == org.id, SharedResource.kind == kind))
    )
    return {
        "kind": kind,
        "available": items is not None,
        "items": [{**i, "shared": i["ref_id"] in shared} for i in (items or [])],
    }


@router.get("/orgs/{org_id}/shared")
def list_shared(
    org_id: str,
    kind: ShareKind | None = None,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
):
    org, _me = _access(db, org_id, principal)
    q = (
        select(SharedResource, User)
        .outerjoin(User, user_id_matches(db, User.id, SharedResource.shared_by))
        .where(SharedResource.org_id == org.id)
    )
    if kind:
        q = q.where(SharedResource.kind == kind)
    return [_share_out(r, u) for r, u in db.execute(q.order_by(SharedResource.created.desc()))]


@router.post("/orgs/{org_id}/shared", status_code=201)
def add_shared(org_id: str, body: ShareIn, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    org, _me = _access(db, org_id, principal, ADMINS, mutate=True)
    existing = db.scalar(
        select(SharedResource).where(
            SharedResource.org_id == org.id, SharedResource.kind == body.kind, SharedResource.ref_id == body.ref_id
        )
    )
    if existing:
        return _share_out(existing, db.get(User, existing.shared_by))
    name = _own_resource_label(db, body.kind, body.ref_id, principal.subject)
    r = SharedResource(
        org_id=org.id,
        kind=body.kind,
        ref_id=body.ref_id,
        label=(body.label or "").strip() or name,
        shared_by=principal.user.id,
    )
    db.add(r)
    _audit(db, org.id, principal, "shared.add", f"{body.kind}:{body.ref_id}", {"label": r.label})
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise _err(409, "already_shared", "That resource is already shared.") from e
    return _share_out(r, db.get(User, r.shared_by))


@router.delete("/orgs/{org_id}/shared/{share_id}", status_code=204)
def remove_shared(
    org_id: str, share_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db)
):
    org, me = _access(db, org_id, principal, mutate=True)
    r = db.get(SharedResource, share_id) if valid_uuid(share_id) else None
    if r is None or r.org_id != org.id:
        raise _err(404, "not_found", "Shared resource not found.")
    if me.role not in ADMINS and r.shared_by != principal.user.id:
        raise _err(403, "forbidden", "Only admins or the person who shared it can remove it.")
    db.delete(r)
    _audit(db, org.id, principal, "shared.remove", f"{r.kind}:{r.ref_id}")
    db.commit()
    return Response(status_code=204)


# ---- SSO (Supabase Auth SAML 2.0) -----------------------------------------------------------


def _resolve_txt(name: str) -> list[str]:
    """TXT strings published at ``name``. Tests monkeypatch this."""
    import dns.exception
    import dns.resolver

    try:
        answer = dns.resolver.resolve(name, "TXT", lifetime=teams_settings.dns_timeout)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
        return []
    except dns.exception.DNSException as e:
        raise LookupError(str(e)) from e
    out = []
    for rdata in answer:
        out.append(b"".join(rdata.strings).decode("utf-8", "replace"))
    return out


def _supabase_providers() -> list[dict] | None:
    """SAML providers registered in the Supabase project, or ``None`` when AM PDF Editor cannot ask
    (no ``FOLIO_SUPABASE_SECRET_KEY``) or the Admin API failed. Tests monkeypatch this."""
    if not settings.supabase_secret_key:
        return None
    try:
        data = admin_request("GET", "/admin/sso/providers")
    except AdminError as e:
        log.warning("Could not list Supabase SSO providers: %s", e)
        return None
    items = data.get("items") if isinstance(data, dict) else data
    return [p for p in (items or []) if isinstance(p, dict)]


def _provider_domains(p: dict) -> set[str]:
    out = set()
    for d in p.get("domains") or []:
        name = d.get("domain") if isinstance(d, dict) else d
        if isinstance(name, str):
            out.add(name.strip().lower())
    return out


def _check_provider(sso: dict) -> None:
    """Record whether the Supabase project has a SAML provider for ``sso['domain']``.

    ``provider_status`` is ``registered`` (found; fills in ``provider_id`` when it was left blank),
    ``missing`` (Supabase answered and has none: the login page will not offer SSO) or ``unknown``
    (AM PDF Editor has no secret key to ask; SSO is offered and Supabase decides).
    """
    providers = _supabase_providers()
    domain = sso.get("domain")
    if providers is None:
        sso["provider_status"] = "unknown"
        sso["provider_error"] = None
        return
    pid = sso.get("provider_id")
    match = None
    for p in providers:
        if pid and str(p.get("id")) == pid:
            match = p
            break
        if not pid and domain in _provider_domains(p):
            match = p
            break
    if match is not None and domain not in _provider_domains(match):
        sso["provider_status"] = "missing"
        sso["provider_error"] = f"Supabase SSO provider {pid} does not list the domain {domain}."
        return
    if match is None:
        sso["provider_status"] = "missing"
        sso["provider_error"] = (
            f"No Supabase SAML provider {'with id ' + pid if pid else 'for ' + str(domain)} is registered. "
            f"Run `supabase sso add --type saml --domains {domain} ...` in the Supabase project."
        )
        return
    sso["provider_id"] = str(match.get("id")) if match.get("id") else pid
    sso["provider_status"] = "registered"
    sso["provider_error"] = None


def _verified_elsewhere(db: Session, org_id: str, domain: str) -> bool:
    return bool(db.scalar(select(Organization.id).where(Organization.sso_domain == domain, Organization.id != org_id)))


@router.get("/orgs/{org_id}/sso")
def get_sso(org_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    org, _me = _access(db, org_id, principal, ADMINS)
    sso = _org_settings(org)["sso"]
    return _sso_out(sso) if sso else None


@router.post("/orgs/{org_id}/sso")
def configure_sso(
    org_id: str, body: SsoIn, principal: Principal = Depends(require_user), db: Session = Depends(get_db)
):
    org, _me = _access(db, org_id, principal, ADMINS, mutate=True)
    domain = normalize_domain(body.domain)
    if domain is None:
        raise _err(400, "invalid_domain", "Enter your company's email domain, like example.com.")
    provider_id = (body.provider_id or "").strip() or None
    if provider_id and valid_uuid(provider_id) is None:
        raise _err(400, "invalid_provider", "The Supabase SSO provider id is a UUID (see `supabase sso list`).")
    if _verified_elsewhere(db, org.id, domain):
        raise _err(409, "domain_taken", "Another organization already verified this domain.")
    s = _org_settings(org)
    old = dict(s["sso"] or {})
    same_domain = old.get("domain") == domain
    sso = {
        "domain": domain,
        "provider_id": provider_id,
        "enforce": bool(body.enforce),
        "verify_token": (old.get("verify_token") if same_domain else None) or secrets.token_urlsafe(24),
        "verified": bool(old.get("verified")) if same_domain else False,
        "verified_at": old.get("verified_at") if same_domain else None,
        "last_checked_at": old.get("last_checked_at") if same_domain else None,
        "last_error": old.get("last_error") if same_domain else None,
    }
    if not same_domain:
        org.sso_domain = None
    if sso["enforce"] and not sso["verified"]:
        sso["enforce_pending"] = True  # takes effect once verified
    _check_provider(sso)
    s["sso"] = sso
    org.settings = s
    _audit(
        db,
        org.id,
        principal,
        "sso.configure",
        domain,
        {"provider_id": provider_id, "enforce": sso["enforce"], "domain_changed": not same_domain},
    )
    db.commit()
    return _sso_out(sso)


@router.post("/orgs/{org_id}/sso/verify")
def verify_sso(org_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    org, _me = _access(db, org_id, principal, ADMINS, mutate=True)
    s = _org_settings(org)
    sso = dict(s["sso"] or {})
    if not sso.get("domain") or not sso.get("verify_token"):
        raise _err(400, "sso_not_configured", "Set up the SSO domain first.")
    domain = sso["domain"]
    expected = f"{VERIFY_PREFIX}{sso['verify_token']}"
    sso["last_checked_at"] = iso(utcnow())
    try:
        records = _resolve_txt(domain)
        error = None
    except LookupError as e:
        records, error = [], f"DNS lookup failed: {e}"[:300]
    found = any(hmac.compare_digest(r.strip().encode(), expected.encode()) for r in records)
    if found and _verified_elsewhere(db, org.id, domain):
        db.rollback()
        raise _err(409, "domain_taken", "Another organization already verified this domain.")
    if found:
        sso["verified"] = True
        sso["verified_at"] = iso(utcnow())
        sso["last_error"] = None
        sso.pop("enforce_pending", None)
        org.sso_domain = domain
        _audit(db, org.id, principal, "sso.verify", domain, {"verified": True})
        _check_provider(sso)
    else:
        sso["last_error"] = error or f"No TXT record '{expected}' found on {domain} yet. DNS changes can take a while."
        _audit(db, org.id, principal, "sso.verify_failed", domain, {"error": sso["last_error"]})
    s["sso"] = sso
    org.settings = s
    try:
        db.commit()
    except IntegrityError as e:  # another org verified the same domain concurrently
        db.rollback()
        raise _err(409, "domain_taken", "Another organization already verified this domain.") from e
    return _sso_out(sso)


@router.delete("/orgs/{org_id}/sso", status_code=204)
def remove_sso(org_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    org, _me = _access(db, org_id, principal, ADMINS, mutate=True)
    s = _org_settings(org)
    if s["sso"]:
        domain = (s["sso"] or {}).get("domain")
        s["sso"] = None
        org.settings = s
        org.sso_domain = None
        _audit(db, org.id, principal, "sso.remove", domain)
        db.commit()
    return Response(status_code=204)


@router.get("/sso/lookup")
def sso_lookup(request: Request, email: str = Query(min_length=3, max_length=320), db: Session = Depends(get_db)):
    """For the login page: does this email's domain sign in through SAML SSO?"""
    _limiter.check(f"lookup:{client_ip(request)}", teams_settings.public_rate_per_minute)
    domain = normalize_domain(_email_domain(email.strip()))
    if not domain:
        return {"sso": False, "domain": None}
    org = db.scalar(select(Organization).where(Organization.sso_domain == domain))
    sso = ((org.settings or {}).get("sso") or {}) if org else {}
    if (
        org is not None
        and sso.get("verified")
        and sso.get("domain") == domain
        and sso.get("provider_status") != "missing"
    ):
        return {"sso": True, "domain": domain, "enforce": bool(sso.get("enforce"))}
    return {"sso": False, "domain": domain}
