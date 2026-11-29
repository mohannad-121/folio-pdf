"""Shared helpers: owners, the monthly token quota, rate limiting and Server-Sent Events."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from .. import plans
from ..auth import Principal, effective_tier, get_principal
from ..config import settings
from ..db import User, session_scope
from ..models.ai import AiUsage
from .providers import AiError, Usage, ai_settings

LOCAL_OWNER = "local"


def owner_of(principal: Principal) -> str:
    """Row owner: the user id, ``"local"`` on a single-user server, else the anonymous subject."""
    if principal.user is not None:
        return principal.user.id
    if not settings.accounts_enabled:
        return LOCAL_OWNER
    return principal.subject


def display_name(principal: Principal) -> str:
    if principal.user is not None:
        return principal.user.name or principal.email or "User"
    return "You" if not settings.accounts_enabled else "Guest"


def require_account(principal: Principal = Depends(get_principal)) -> Principal:
    """Signed-in user, or anyone on a single-user server (accounts disabled)."""
    if settings.accounts_enabled and principal.user is None:
        raise HTTPException(
            status_code=401, detail={"code": "login_required", "message": "Please sign in to continue."}
        )
    return principal


def http_error(e: AiError) -> HTTPException:
    headers = None
    if e.extra.get("retry_after"):
        headers = {"Retry-After": str(e.extra["retry_after"])}
    return HTTPException(status_code=e.status, detail=e.detail(), headers=headers)


# ---- quota ------------------------------------------------------------------------------------


def month_key() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def monthly_cap(tier: str) -> int | None:
    """Monthly token cap for a plan tier (None = unlimited)."""
    tier = tier if tier in plans.TIERS else "free"
    v = int(getattr(ai_settings, f"ai_monthly_tokens_{tier}", 0))
    return None if v < 0 else v


def tier_of_owner(owner: str, fallback: str) -> str:
    """Plan tier of the account that owns ``owner`` rows (used when a space's owner pays)."""
    if owner == LOCAL_OWNER or owner.startswith("ip:"):
        return fallback
    with session_scope() as s:
        u = s.get(User, owner)
        if u is None:
            return fallback
        s.expunge(u)
    return effective_tier(u)


def usage_of(owner: str) -> int:
    with session_scope() as s:
        row = s.scalar(select(AiUsage).where(AiUsage.owner == owner, AiUsage.month == month_key()))
        return int(row.total) if row else 0


def check_quota(owner: str, tier: str) -> None:
    cap = monthly_cap(tier)
    if cap is None:
        return
    used = usage_of(owner)
    if used >= cap:
        nxt = plans.next_tier(tier) if hasattr(plans, "next_tier") else None
        if cap == 0:
            msg = "AI features are not included in your plan."
        else:
            msg = f"You have used this month's AI allowance ({cap:,} tokens)."
        raise HTTPException(
            status_code=429,
            detail={
                "code": "ai_quota_exceeded",
                "message": msg + (" Upgrade for a larger allowance." if nxt else " It resets on the 1st."),
                "limit": cap,
                "used": used,
                "required_plan": nxt,
            },
        )


def record_usage(owner: str, usage: Usage) -> None:
    if usage.total <= 0 and not usage.input_tokens:
        return
    month = month_key()
    for _ in range(3):
        try:
            with session_scope() as s:
                res = s.execute(
                    update(AiUsage)
                    .where(AiUsage.owner == owner, AiUsage.month == month)
                    .values(
                        input_tokens=AiUsage.input_tokens + usage.input_tokens,
                        output_tokens=AiUsage.output_tokens + usage.output_tokens,
                        cache_read_tokens=AiUsage.cache_read_tokens + usage.cache_read,
                        cache_write_tokens=AiUsage.cache_write_tokens + usage.cache_write,
                        total=AiUsage.total + usage.total,
                        requests=AiUsage.requests + 1,
                    )
                )
                if res.rowcount == 0:
                    s.add(
                        AiUsage(
                            owner=owner,
                            month=month,
                            input_tokens=usage.input_tokens,
                            output_tokens=usage.output_tokens,
                            cache_read_tokens=usage.cache_read,
                            cache_write_tokens=usage.cache_write,
                            total=usage.total,
                            requests=1,
                        )
                    )
                    s.flush()
            return
        except IntegrityError:
            continue


def quota_info(owner: str, tier: str) -> dict[str, Any]:
    cap = monthly_cap(tier)
    return {"month": month_key(), "used": usage_of(owner), "limit": cap, "tier": tier}


# ---- rate limiting (public endpoints) ---------------------------------------------------------


class RateLimiter:
    """Sliding-window limiter keyed by a string (an IP, a token hash ...)."""

    def __init__(self, limit: int, window: float) -> None:
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                retry = max(1, int(self.window - (now - q[0])))
                raise HTTPException(
                    status_code=429,
                    detail={"code": "rate_limited", "message": "Too many attempts. Try again later."},
                    headers={"Retry-After": str(retry)},
                )
            q.append(now)
            if len(self._hits) > 10_000:  # bound memory
                for k in list(self._hits)[:5000]:
                    if not self._hits[k]:
                        del self._hits[k]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


# ---- SSE --------------------------------------------------------------------------------------


def sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def wants_sse(accept: str | None) -> bool:
    return "text/event-stream" in (accept or "").lower()
