"""Form distribution and response tracking (Acrobat *Distribute* / *Tracker*).

The owner sends a fillable PDF to a list of people; each recipient gets a personal link
(``/f/{token}``) that opens the form in the browser, and submits it back to AM PDF Editor's collector.
Recipients can also submit from any PDF viewer through a form button whose SubmitForm URL is the
collector, in FDF, XFDF, HTML (form-urlencoded) or PDF format.

Owner API (signed-in user, or the single local owner when accounts are disabled)::

    POST   /api/forms/distributions                      distribute a form (emails every recipient)
    GET    /api/forms/distributions                      the owner's distributions with counts
    GET    /api/forms/distributions/{id}                 tracker: recipients, status, responses
    POST   /api/forms/distributions/{id}/recipients      add recipients (emails them)
    POST   /api/forms/distributions/{id}/remind          remind everyone who has not responded
    POST   /api/forms/distributions/{id}/close           stop accepting responses
    DELETE /api/forms/distributions/{id}                 delete the distribution and its responses
    GET    /api/forms/distributions/{id}/export?format=csv|xlsx|json
    GET    /api/forms/distributions/{id}/responses/{rid}/file   a submitted PDF

Public API (no account; the token is the recipient's personal link token)::

    GET    /api/forms/fill/{token}                       form metadata (title, message, deadline...)
    GET    /api/forms/fill/{token}/file                  the form PDF
    POST   /api/forms/distributions/{id}/submit/{token}  the collector

Security: tokens are ``secrets.token_urlsafe(32)``, looked up through their SHA-256 hash (and the
distribution id is compared in constant time); public endpoints are rate limited per client IP;
submissions are size limited, refused after the deadline (410) and only fields that exist in the
distributed form are kept. XML with a DOCTYPE is refused (no entity expansion).
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import math
import re
import secrets
import shutil
import threading
import time
import xml.etree.ElementTree as ET
import xml.parsers.expat as expat
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs

import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import mailer
from ..auth import Principal, client_ip, get_principal
from ..config import settings
from ..db import get_db, iso, session_scope, to_naive_utc, utcnow, valid_uuid
from ..models.form_distribution import FormDistribution, FormRecipient, FormResponse
from ..storage import sanitize_filename

log = logging.getLogger("folio.forms.distribution")


class FormDistributionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_FORMDIST_", env_file=".env", extra="ignore")

    max_recipients: int = 500
    max_submit_bytes: int = 25 * 1024 * 1024
    max_value_chars: int = 20000
    remind_cooldown_minutes: int = 10
    rate_burst: int = 120
    rate_per_second: float = 2.0
    submit_burst: int = 20
    submit_per_second: float = 0.2


dist_settings = FormDistributionSettings()

# ---- plan gating ------------------------------------------------------------------------------

_P = "/api/forms/distributions"
TOOL_TIERS: dict[str, str] = {
    "form-distribution": "pro",
    "form-distribution-manage": "pro",
    "form-distribution-submit": "free",
}
TOOL_LABELS: dict[str, str] = {
    "form-distribution": "Distributing forms and tracking responses",
    "form-distribution-manage": "Managing distributed forms",
    "form-distribution-submit": "Submitting a distributed form",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", _P): "form-distribution",
    ("POST", _P + "/{dist_id}/recipients"): "form-distribution-manage",
    ("POST", _P + "/{dist_id}/remind"): "form-distribution-manage",
    ("POST", _P + "/{dist_id}/close"): "form-distribution-manage",
    ("DELETE", _P + "/{dist_id}"): "form-distribution-manage",
    ("POST", _P + "/{dist_id}/submit/{token}"): "form-distribution-submit",
    ("POST", "/api/forms/fill/{token}/opened"): "form-distribution-submit",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = {"form-distribution-manage", "form-distribution-submit"}
FEATURES: dict[str, list[str]] = {
    "pro": ["Distribute forms by email and track who responded; export every response to CSV or Excel"],
}

router = APIRouter(prefix="/api/forms", tags=["form-distribution"])

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f؜‎‏‪-‮⁦-⁩]")
_FILLABLE = {
    pymupdf.PDF_WIDGET_TYPE_TEXT,
    pymupdf.PDF_WIDGET_TYPE_CHECKBOX,
    pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON,
    pymupdf.PDF_WIDGET_TYPE_COMBOBOX,
    pymupdf.PDF_WIDGET_TYPE_LISTBOX,
}


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


_LINEBREAKS = re.compile(r"[\t\r\n\u2028\u2029]+")


def _clean(s: str | None, limit: int) -> str:
    """Single-line text: control characters removed, tabs and line breaks folded into one space."""
    return _CTRL.sub("", _LINEBREAKS.sub(" ", s or "")).strip()[:limit]


def _clean_text(s: str | None, limit: int) -> str:
    """Multi-line text (messages): keeps ``\n`` line breaks, normalises CRLF, drops other controls."""
    t = (s or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return _CTRL.sub("", t).strip()[:limit]


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_token() -> tuple[str, str]:
    t = secrets.token_urlsafe(32)
    return t, _hash_token(t)


def fill_url(token: str) -> str:
    return f"{settings.public_url.rstrip('/')}/f/{token}"


def owner_of(principal: Principal) -> str:
    if principal.user is not None:
        return principal.user.id
    return "local" if not settings.accounts_enabled else principal.subject


def dist_owner(principal: Principal = Depends(get_principal)) -> str:
    """FastAPI dependency: the owner for this request (401 for anonymous when accounts are on)."""
    if settings.accounts_enabled and principal.user is None:
        raise _err(401, "login_required", "Please sign in to distribute forms.")
    return owner_of(principal)


# ---- rate limiting ----------------------------------------------------------------------------


class _Bucket:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._b: OrderedDict[tuple[str, str], tuple[float, float]] = OrderedDict()

    def take(self, scope: str, key: str, burst: int, rate: float) -> float:
        now = time.monotonic()
        k = (scope, key)
        with self._lock:
            tokens, ts = self._b.pop(k, (float(burst), now))
            tokens = min(float(burst), tokens + (now - ts) * rate)
            if tokens >= 1:
                self._b[k] = (tokens - 1, now)
                wait = 0.0
            else:
                self._b[k] = (tokens, now)
                wait = (1 - tokens) / rate if rate > 0 else 60.0
            while len(self._b) > 20000:
                self._b.popitem(last=False)
        return wait

    def reset(self) -> None:
        with self._lock:
            self._b.clear()


limiter = _Bucket()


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
    _limit(request, "formdist-public", dist_settings.rate_burst, dist_settings.rate_per_second)


# ---- storage ---------------------------------------------------------------------------------


def _root() -> Path:
    return settings.data_dir / "form-distribution"


def dist_dir(d: FormDistribution) -> Path:
    did = valid_uuid(d.id)
    if did is None:
        raise ValueError("bad distribution id")
    owner_key = hashlib.sha256(d.owner.encode("utf-8")).hexdigest()[:32]
    return _root() / owner_key / did


def form_path(d: FormDistribution) -> Path:
    return dist_dir(d) / "form.pdf"


def response_path(d: FormDistribution, response_id: str) -> Path:
    rid = valid_uuid(response_id)
    if rid is None:
        raise ValueError("bad response id")
    return dist_dir(d) / "responses" / f"{rid}.pdf"


def form_field_names(data: bytes) -> tuple[list[str], int]:
    """Names of the fillable fields of a PDF (in page order) and its page count."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise _err(400, "bad_pdf", f"Could not open the PDF: {e}") from e
    try:
        if doc.needs_pass:
            raise _err(400, "encrypted", "Remove the open password from this PDF before distributing it.")
        names: list[str] = []
        for page in doc:
            for w in page.widgets():
                if w.field_type in _FILLABLE and w.field_name and w.field_name not in names:
                    names.append(w.field_name)
        return names, doc.page_count
    finally:
        doc.close()


# ---- request models ----------------------------------------------------------------------------


class RecipientIn(BaseModel):
    email: str = Field(max_length=320)
    name: str = Field(default="", max_length=200)


class DistributionCreate(BaseModel):
    file_id: str | None = None
    library_doc_id: str | None = None
    title: str = Field(default="", max_length=200)
    message: str = Field(default="", max_length=5000)
    deadline: datetime | None = None
    recipients: list[RecipientIn] = Field(min_length=1)
    allow_resubmit: bool = True
    notify_on_response: bool = True


class RecipientsAdd(BaseModel):
    recipients: list[RecipientIn] = Field(min_length=1)


class RemindIn(BaseModel):
    recipient_ids: list[str] | None = None
    message: str = Field(default="", max_length=2000)


# ---- serialisation ---------------------------------------------------------------------------


def _is_closed(d: FormDistribution, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return d.closed_at is not None or (d.deadline is not None and d.deadline <= now)


def recipient_out(r: FormRecipient) -> dict[str, Any]:
    return {
        "id": r.id,
        "email": r.email,
        "name": r.name,
        "status": r.status,
        "link": fill_url(r.token),
        "invited_at": iso(r.invited_at),
        "opened_at": iso(r.opened_at),
        "responded_at": iso(r.responded_at),
        "reminded_at": iso(r.reminded_at),
        "reminders": r.reminders,
        "email_delivered": r.email_delivered,
    }


def _counts(rs: list[FormRecipient]) -> dict[str, int]:
    responded = sum(1 for r in rs if r.status == "responded")
    opened = sum(1 for r in rs if r.status == "opened")
    return {"total": len(rs), "responded": responded, "opened": opened, "pending": len(rs) - responded}


def dist_out(d: FormDistribution, rs: list[FormRecipient]) -> dict[str, Any]:
    return {
        "id": d.id,
        "title": d.title,
        "message": d.message,
        "file_name": d.file_name,
        "file_size": d.file_size,
        "page_count": d.page_count,
        "fields": list(d.fields or []),
        "library_doc_id": d.library_doc_id,
        "deadline": iso(d.deadline),
        "closed": _is_closed(d),
        "closed_at": iso(d.closed_at),
        "allow_resubmit": d.allow_resubmit,
        "notify_on_response": d.notify_on_response,
        "created_at": iso(d.created_at),
        "updated_at": iso(d.updated_at),
        "counts": _counts(rs),
        "collector_url": f"{settings.public_url.rstrip('/')}/api/forms/distributions/{d.id}/submit/{{token}}",
    }


def _recipients(db: Session, dist_id: str) -> list[FormRecipient]:
    return list(
        db.scalars(
            select(FormRecipient).where(FormRecipient.distribution_id == dist_id).order_by(FormRecipient.invited_at)
        )
    )


def _owned(db: Session, owner: str, dist_id: str) -> FormDistribution:
    did = valid_uuid(dist_id)
    d = db.get(FormDistribution, did) if did else None
    if d is None or d.owner != owner:
        raise _err(404, "not_found", "Distribution not found")
    return d


# ---- email -------------------------------------------------------------------------------------


def _send_invite(
    d: FormDistribution, r: FormRecipient, reminder: bool = False, note: str = ""
) -> mailer.SendResult | None:
    link = fill_url(r.token)
    who = d.owner_name or d.owner_email or "Someone"
    title = d.title or d.file_name
    subject = f"Reminder: please fill in {title}" if reminder else f"{who} sent you a form to fill in: {title}"
    deadline = f"Please respond by {d.deadline.strftime('%d %b %Y %H:%M')} UTC.\n" if d.deadline else ""
    msg = note or d.message
    text = (
        f"Hello{(' ' + r.name) if r.name else ''},\n\n"
        f'{who} asked you to fill in "{title}".\n'
        + (f"\n{msg}\n" if msg else "")
        + f"\nOpen the form: {link}\n{deadline}\nYou can fill it in your browser; no account is needed.\n"
    )
    e = html.escape
    body = (
        f"<p>Hello{(' ' + e(r.name)) if r.name else ''},</p>"
        f"<p><strong>{e(who)}</strong> asked you to fill in <strong>{e(title)}</strong>.</p>"
        + (f'<p style="white-space:pre-wrap">{e(msg)}</p>' if msg else "")
        + f'<p><a href="{e(link)}" style="display:inline-block;padding:10px 16px;background:#2563eb;color:#fff;'
        f'border-radius:6px;text-decoration:none">Open the form</a></p>'
        + (f"<p>{e(deadline.strip())}</p>" if deadline else "")
        + '<p style="color:#6b7280;font-size:12px">You can fill it in your browser; no account is needed.</p>'
    )
    try:
        return mailer.send(r.email, subject, text, body, reply_to=d.owner_email, sender_name=d.owner_name or None)
    except ValueError:
        return None


def _add_recipients(
    db: Session, d: FormDistribution, items: list[RecipientIn]
) -> tuple[list[FormRecipient], list[str]]:
    existing = {r.email.lower() for r in _recipients(db, d.id)}
    if len(existing) + len(items) > dist_settings.max_recipients:
        raise _err(400, "too_many_recipients", f"A form can be sent to at most {dist_settings.max_recipients} people")
    added: list[FormRecipient] = []
    skipped: list[str] = []
    for it in items:
        email = (it.email or "").strip().lower()
        if not mailer.is_valid_email(email):
            raise _err(400, "bad_email", f"Invalid email address: {it.email}")
        if email in existing:
            skipped.append(email)
            continue
        existing.add(email)
        token, th = _new_token()
        r = FormRecipient(distribution_id=d.id, email=email, name=_clean(it.name, 200), token=token, token_hash=th)
        db.add(r)
        added.append(r)
    db.flush()
    return added, skipped


def _deliver(d: FormDistribution, rs: list[FormRecipient]) -> list[dict[str, Any]]:
    out = []
    for r in rs:
        res = _send_invite(d, r)
        r.email_delivered = bool(res and res.delivered)
        out.append({"recipient_id": r.id, "email": r.email, "link": fill_url(r.token), "delivered": r.email_delivered})
    return out


# ---- owner endpoints ----------------------------------------------------------------------------


def _snapshot_source(req: DistributionCreate, owner: str, db: Session) -> tuple[bytes, str, str | None, int | None]:
    if bool(req.file_id) == bool(req.library_doc_id):
        raise _err(400, "bad_source", "Give either file_id or library_doc_id")
    if req.library_doc_id:
        from .library import service

        doc = service.get_document(db, owner, req.library_doc_id)
        path = service.document_path(doc)
        name = getattr(doc, "name", None) or getattr(doc, "title", None) or "form.pdf"
        return path.read_bytes(), str(name), doc.id, getattr(doc, "current_version", None)
    from ..pdfutil import require_pdf

    sf = require_pdf(req.file_id or "")
    return sf.fs_path.read_bytes(), sf.name, None, None


@router.post("/distributions")
def create_distribution(
    req: DistributionCreate,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(dist_owner),
    db: Session = Depends(get_db),
):
    data, name, lib_id, lib_ver = _snapshot_source(req, owner, db)
    if not data.startswith(b"%PDF"):
        raise _err(400, "not_pdf", "Only PDF forms can be distributed")
    fields, pages = form_field_names(data)
    if not fields:
        raise _err(400, "no_fields", "This PDF has no fillable form fields. Prepare the form first.")
    deadline = to_naive_utc(req.deadline)
    if deadline is not None and deadline <= utcnow():
        raise _err(400, "bad_deadline", "The deadline must be in the future")
    user = principal.user
    owner_name = (getattr(user, "name", None) or "") if user else ""
    d = FormDistribution(
        owner=owner,
        owner_name=_clean(owner_name, 200),
        owner_email=(principal.email or None) if user else None,
        title=_clean(req.title, 200) or Path(name).stem[:200],
        message=_clean_text(req.message, 5000),
        library_doc_id=lib_id,
        library_version=lib_ver,
        source_file_id=req.file_id,
        file_name=sanitize_filename(name if name.lower().endswith(".pdf") else name + ".pdf"),
        file_size=len(data),
        page_count=pages,
        fields=fields,
        deadline=deadline,
        allow_resubmit=req.allow_resubmit,
        notify_on_response=req.notify_on_response,
    )
    db.add(d)
    db.flush()
    p = form_path(d)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    try:
        added, skipped = _add_recipients(db, d, req.recipients)
    except HTTPException:
        shutil.rmtree(dist_dir(d), ignore_errors=True)
        raise
    db.commit()
    deliveries = _deliver(d, added)
    db.commit()
    return {
        **dist_out(d, added),
        "recipients": [recipient_out(r) for r in added],
        "deliveries": deliveries,
        "skipped": skipped,
    }


@router.get("/distributions")
def list_distributions(owner: str = Depends(dist_owner), db: Session = Depends(get_db)):
    ds = list(
        db.scalars(
            select(FormDistribution).where(FormDistribution.owner == owner).order_by(FormDistribution.created_at.desc())
        )
    )
    by: dict[str, list[FormRecipient]] = {d.id: [] for d in ds}
    if ds:
        for r in db.scalars(select(FormRecipient).where(FormRecipient.distribution_id.in_(list(by)))):
            by.setdefault(r.distribution_id, []).append(r)
    return {"items": [dist_out(d, by.get(d.id, [])) for d in ds]}


@router.get("/distributions/{dist_id}")
def get_distribution(dist_id: str, owner: str = Depends(dist_owner), db: Session = Depends(get_db)):
    d = _owned(db, owner, dist_id)
    rs = _recipients(db, d.id)
    responses = list(db.scalars(select(FormResponse).where(FormResponse.distribution_id == d.id)))
    by_rec = {r.id: r for r in rs}
    return {
        **dist_out(d, rs),
        "recipients": [recipient_out(r) for r in rs],
        "responses": [
            {
                "id": x.id,
                "recipient_id": x.recipient_id,
                "name": by_rec[x.recipient_id].name if x.recipient_id in by_rec else "",
                "email": by_rec[x.recipient_id].email if x.recipient_id in by_rec else "",
                "format": x.format,
                "values": x.data or {},
                "has_file": bool(x.file_key),
                "submissions": x.submissions,
                "submitted_at": iso(x.updated_at),
            }
            for x in sorted(responses, key=lambda x: x.updated_at)
        ],
    }


@router.post("/distributions/{dist_id}/recipients")
def add_recipients(dist_id: str, req: RecipientsAdd, owner: str = Depends(dist_owner), db: Session = Depends(get_db)):
    d = _owned(db, owner, dist_id)
    if _is_closed(d):
        raise _err(409, "closed", "This distribution is closed")
    added, skipped = _add_recipients(db, d, req.recipients)
    d.updated_at = utcnow()
    db.commit()
    deliveries = _deliver(d, added)
    db.commit()
    return {"recipients": [recipient_out(r) for r in added], "deliveries": deliveries, "skipped": skipped}


@router.post("/distributions/{dist_id}/remind")
def remind(dist_id: str, req: RemindIn | None = None, owner: str = Depends(dist_owner), db: Session = Depends(get_db)):
    d = _owned(db, owner, dist_id)
    if _is_closed(d):
        raise _err(409, "closed", "This distribution is closed")
    req = req or RemindIn()
    wanted = set(req.recipient_ids or [])
    now = utcnow()
    cooldown = dist_settings.remind_cooldown_minutes * 60
    reminded, skipped = [], []
    for r in _recipients(db, d.id):
        if r.status == "responded" or (wanted and r.id not in wanted):
            continue
        if r.reminded_at is not None and (now - r.reminded_at).total_seconds() < cooldown:
            skipped.append({"recipient_id": r.id, "email": r.email, "reason": "reminded_recently"})
            continue
        res = _send_invite(d, r, reminder=True, note=_clean_text(req.message, 2000))
        r.reminded_at = now
        r.reminders += 1
        reminded.append(
            {
                "recipient_id": r.id,
                "email": r.email,
                "link": fill_url(r.token),
                "delivered": bool(res and res.delivered),
            }
        )
    db.commit()
    return {"reminded": reminded, "skipped": skipped}


@router.post("/distributions/{dist_id}/close")
def close_distribution(dist_id: str, owner: str = Depends(dist_owner), db: Session = Depends(get_db)):
    d = _owned(db, owner, dist_id)
    if d.closed_at is None:
        d.closed_at = utcnow()
        d.updated_at = d.closed_at
        db.commit()
    return dist_out(d, _recipients(db, d.id))


@router.delete("/distributions/{dist_id}")
def delete_distribution(dist_id: str, owner: str = Depends(dist_owner), db: Session = Depends(get_db)):
    d = _owned(db, owner, dist_id)
    folder = dist_dir(d)
    for x in db.scalars(select(FormResponse).where(FormResponse.distribution_id == d.id)):
        db.delete(x)
    for r in _recipients(db, d.id):
        db.delete(r)
    db.delete(d)
    db.commit()
    shutil.rmtree(folder, ignore_errors=True)
    return {"deleted": True}


@router.get("/distributions/{dist_id}/export")
def export_responses(
    dist_id: str,
    format: Literal["csv", "xlsx", "json"] = Query(default="csv"),
    owner: str = Depends(dist_owner),
    db: Session = Depends(get_db),
):
    from .forms_advanced import _cell, _unique_column, build_response_table

    d = _owned(db, owner, dist_id)
    rs = {r.id: r for r in _recipients(db, d.id)}
    responses = sorted(
        db.scalars(select(FormResponse).where(FormResponse.distribution_id == d.id)), key=lambda x: x.updated_at
    )
    columns: list[str] = list(d.fields or [])
    for x in responses:
        for k in x.data or {}:
            if k not in columns:
                columns.append(k)
    meta_cols: list[str] = []
    for base in ("name", "email", "submitted"):
        meta_cols.append(_unique_column(base, columns + meta_cols))
    rows = []
    for x in responses:
        rec = rs.get(x.recipient_id)
        row = {c: _cell(v) for c, v in (x.data or {}).items()}
        row[meta_cols[0]] = rec.name if rec else ""
        row[meta_cols[1]] = rec.email if rec else ""
        row[meta_cols[2]] = iso(x.updated_at) or ""
        rows.append(row)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", d.title or "form").strip("-")[:60] or "form"
    data, ctype, fname = build_response_table(rows, meta_cols + columns, format, stem=f"{stem}-responses")
    return Response(
        content=data,
        media_type=ctype,
        headers={"Content-Disposition": f'attachment; filename="{fname}"', "Cache-Control": "no-store"},
    )


@router.get("/distributions/{dist_id}/responses/{response_id}/file")
def response_file(dist_id: str, response_id: str, owner: str = Depends(dist_owner), db: Session = Depends(get_db)):
    d = _owned(db, owner, dist_id)
    rid = valid_uuid(response_id)
    x = db.get(FormResponse, rid) if rid else None
    if x is None or x.distribution_id != d.id or not x.file_key:
        raise _err(404, "not_found", "Response file not found")
    p = response_path(d, x.id)
    if not p.is_file():
        raise _err(404, "not_found", "Response file not found")
    rec = db.get(FormRecipient, x.recipient_id)
    who = re.sub(r"[^A-Za-z0-9_.-]+", "-", (rec.email if rec else "response"))[:60]
    return FileResponse(p, media_type="application/pdf", filename=f"{Path(d.file_name).stem}-{who}.pdf")


# ---- public endpoints ----------------------------------------------------------------------------


def _recipient_by_token(db: Session, token: str) -> tuple[FormRecipient, FormDistribution]:
    if not _TOKEN_RE.match(token or ""):
        raise _err(404, "not_found", "This form link is not valid")
    r = db.scalar(select(FormRecipient).where(FormRecipient.token_hash == _hash_token(token)))
    if r is None or not hmac.compare_digest(r.token_hash, _hash_token(token)):
        raise _err(404, "not_found", "This form link is not valid")
    d = db.get(FormDistribution, r.distribution_id)
    if d is None:
        raise _err(404, "not_found", "This form link is not valid")
    return r, d


@router.get("/fill/{token}", dependencies=[Depends(public_rate)])
def public_form(token: str, db: Session = Depends(get_db)):
    """Public metadata. A GET never changes the tracker: mail link scanners (Safe Links and the
    like) prefetch links, so the fill page reports a real open with ``POST .../opened``."""
    r, d = _recipient_by_token(db, token)
    now = utcnow()
    closed = _is_closed(d, now)
    return {
        "title": d.title,
        "message": d.message,
        "owner_name": d.owner_name,
        "file_name": d.file_name,
        "page_count": d.page_count,
        "fields": list(d.fields or []),
        "deadline": iso(d.deadline),
        "closed": closed,
        "status": r.status,
        "responded_at": iso(r.responded_at),
        "allow_resubmit": d.allow_resubmit,
        "can_submit": not closed and (d.allow_resubmit or r.status != "responded"),
        "recipient": {"name": r.name, "email": r.email},
        "pdf_url": f"/api/forms/fill/{token}/file",
        "submit_url": f"/api/forms/distributions/{d.id}/submit/{token}",
        "opened_url": f"/api/forms/fill/{token}/opened",
    }


@router.post("/fill/{token}/opened", dependencies=[Depends(public_rate)])
def public_form_opened(token: str, db: Session = Depends(get_db)):
    """Called by the fill page once the form has rendered in a browser (scripted, so prefetchers
    that only issue GETs never mark a recipient as having opened the form)."""
    r, _ = _recipient_by_token(db, token)
    if r.opened_at is None:
        r.opened_at = utcnow()
    if r.status == "pending":
        r.status = "opened"
    db.commit()
    return {"ok": True, "status": r.status}


@router.get("/fill/{token}/file", dependencies=[Depends(public_rate)])
def public_form_file(token: str, db: Session = Depends(get_db)):
    _, d = _recipient_by_token(db, token)
    p = form_path(d)
    if not p.is_file():
        raise _err(404, "not_found", "The form file is no longer available")
    return FileResponse(
        p,
        media_type="application/pdf",
        headers={"Cache-Control": "private, no-store", "Content-Disposition": f'inline; filename="{d.file_name}"'},
    )


def _parse_submission(body: bytes, ctype: str) -> tuple[str, dict[str, Any], bytes | None]:
    """``(format, values, pdf bytes or None)`` for a submitted FDF / XFDF / HTML / PDF / JSON body."""
    from .forms_advanced import collect_values_pro, parse_fdf_pro, parse_xml

    ct = (ctype or "").split(";")[0].strip().lower()
    head = body.lstrip()[:16]
    if ct == "application/pdf" or head.startswith(b"%PDF"):
        try:
            doc = pymupdf.open(stream=body, filetype="pdf")
        except Exception as e:  # noqa: BLE001
            raise _err(422, "bad_pdf", f"The submitted PDF could not be read: {e}") from e
        try:
            if doc.needs_pass:
                raise _err(422, "encrypted", "The submitted PDF is password protected")
            return "pdf", collect_values_pro(doc), body
        finally:
            doc.close()
    if ct == "application/vnd.fdf" or head.startswith(b"%FDF"):
        return "fdf", parse_fdf_pro(body), None
    if ct in ("application/vnd.adobe.xfdf", "application/xml", "text/xml") or head.startswith(b"<"):
        _reject_dtd(body)
        try:
            return "xfdf", parse_xml(body), None
        except (ET.ParseError, HTTPException) as e:
            raise _err(422, "bad_xml", "The submitted XFDF could not be read") from e
    if ct == "application/x-www-form-urlencoded":
        try:
            parsed = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=5000, strict_parsing=False)
        except (UnicodeDecodeError, ValueError) as e:
            raise _err(422, "bad_form", "The submitted form data could not be read") from e
        return "html", {k: (v[0] if len(v) == 1 else v) for k, v in parsed.items()}, None
    if ct == "application/json" or head.startswith(b"{"):
        try:
            obj = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise _err(422, "bad_json", "The submitted JSON could not be read") from e
        if isinstance(obj, dict) and isinstance(obj.get("values"), dict):
            obj = obj["values"]
        if not isinstance(obj, dict):
            raise _err(422, "bad_json", "JSON must be an object of field values")
        return "json", obj, None
    raise _err(415, "unsupported", "Submit the form as FDF, XFDF, HTML form data, PDF or JSON")


class _DtdFound(Exception):
    pass


def _reject_dtd(body: bytes) -> None:
    """Refuse any XML that declares a DOCTYPE or entities, wherever it appears and whatever the
    encoding: expat itself reports the declarations (a byte scan can be dodged with padding or a
    UTF-16 body), and parsing stops at the first one, before any entity is expanded."""

    def _found(*_a: Any) -> None:
        raise _DtdFound

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _found
    parser.EntityDeclHandler = _found
    parser.UnparsedEntityDeclHandler = _found
    parser.ExternalEntityRefHandler = _found
    try:
        parser.Parse(body, True)
    except _DtdFound as e:
        raise _err(422, "bad_xml", "XML with a DOCTYPE is not accepted") from e
    except expat.ExpatError as e:
        raise _err(422, "bad_xml", "The submitted XFDF could not be read") from e


def _clean_values(values: dict[str, Any], known: list[str]) -> tuple[dict[str, Any], list[str]]:
    allowed = set(known)
    out: dict[str, Any] = {}
    ignored: list[str] = []
    cap = dist_settings.max_value_chars
    for k, v in values.items():
        k = str(k)
        if k not in allowed:
            ignored.append(k[:100])
            continue
        if isinstance(v, bool):
            out[k] = v
        elif isinstance(v, list):
            out[k] = [str(x)[:cap] for x in v[:200]]
        elif v is None:
            out[k] = ""
        else:
            out[k] = str(v)[:cap]
    return out, ignored


_SUBMIT_LOCKS = [threading.Lock() for _ in range(64)]


def _submit_lock(token: str) -> threading.Lock:
    return _SUBMIT_LOCKS[int(_hash_token(token)[:8], 16) % len(_SUBMIT_LOCKS)]


def _store_submission(dist_id: str, token: str, body: bytes, ctype: str) -> dict[str, Any]:
    # Submissions of one recipient are serialised in this process (striped lock); across worker
    # processes the unique (distribution_id, recipient_id) constraint on FormResponse and the
    # conditional status UPDATE below make concurrent first submissions collapse into one.
    with _submit_lock(token):
        try:
            return _store_submission_locked(dist_id, token, body, ctype)
        except IntegrityError as e:
            raise _err(409, "already_submitted", "This form was just submitted; reload to see it") from e


def _store_submission_locked(dist_id: str, token: str, body: bytes, ctype: str) -> dict[str, Any]:
    with session_scope() as db:
        r, d = _recipient_by_token(db, token)
        if not hmac.compare_digest(d.id, valid_uuid(dist_id) or ""):
            raise _err(404, "not_found", "This form link is not valid")
        if _is_closed(d):
            raise _err(410, "closed", "This form is closed and no longer accepts responses")
        if r.status == "responded" and not d.allow_resubmit:
            raise _err(409, "already_submitted", "You have already submitted this form")
        fmt, raw_values, pdf_bytes = _parse_submission(body, ctype)
        values, ignored = _clean_values(raw_values, list(d.fields or []))
        if not values:
            raise _err(422, "no_values", "The submission did not contain any of this form's fields")
        now = utcnow()
        if not d.allow_resubmit:
            # Claim the single allowed response atomically: only one transaction can move the
            # recipient out of pending/opened, every concurrent one sees rowcount 0.
            claimed = db.execute(
                update(FormRecipient)
                .where(FormRecipient.id == r.id, FormRecipient.status != "responded")
                .values(status="responded", responded_at=now)
                .execution_options(synchronize_session=False)
            ).rowcount
            if claimed != 1:
                raise _err(409, "already_submitted", "You have already submitted this form")
            db.refresh(r)
            first = True
        else:
            first = r.status != "responded"
        x = db.scalar(
            select(FormResponse).where(FormResponse.distribution_id == d.id, FormResponse.recipient_id == r.id)
        )
        if x is None:
            x = FormResponse(distribution_id=d.id, recipient_id=r.id, submissions=0)
            db.add(x)
            db.flush()
        x.format = fmt
        x.data = values
        x.size = len(body)
        x.submissions = (x.submissions or 0) + 1
        x.updated_at = now
        if pdf_bytes is not None:
            p = response_path(d, x.id)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(pdf_bytes)
            x.file_key = p.name
        else:
            if x.file_key:
                try:
                    response_path(d, x.id).unlink(missing_ok=True)
                except (OSError, ValueError):
                    pass
            x.file_key = None
        r.status = "responded"
        r.responded_at = now
        if r.opened_at is None:
            r.opened_at = now
        d.updated_at = now
        if d.notify_on_response:
            try:
                from .notifications import notify

                notify(
                    db,
                    d.owner,
                    "form-response",
                    f"{r.name or r.email} {'responded to' if first else 'updated their response to'} {d.title}",
                    link=f"/forms?d={d.id}",
                    data={"distribution_id": d.id, "recipient_id": r.id},
                )
            except Exception as e:  # noqa: BLE001 - notifications are best effort
                log.info("Could not create a notification: %s", e)
        db.flush()
        try:
            from .library import queue_event  # delivered after this session commits

            names = [str(k) for k in values][:50]
            queue_event(
                db,
                d.owner,
                "form.response.received",
                {
                    "form_id": d.id,
                    "distribution_id": d.id,
                    "title": d.title,
                    "response_id": x.id,
                    "recipient_id": r.id,
                    "email": r.email,
                    "format": fmt,
                    "first": first,
                    "submitted_at": iso(now),
                    "responded_at": iso(now),
                    "fields": {"count": len(values), "names": names},
                },
            )
        except Exception as e:  # noqa: BLE001 - webhooks are best effort
            log.info("Could not queue a webhook event: %s", e)
        return {
            "ok": True,
            "format": fmt,
            "fields": len(values),
            "ignored": ignored[:50],
            "response_id": x.id,
            "submitted_at": iso(now),
            "distribution_id": d.id,
            "recipient_id": r.id,
        }


@router.post("/distributions/{dist_id}/submit/{token}")
async def submit(dist_id: str, token: str, request: Request):
    _limit(request, "formdist-submit", dist_settings.submit_burst, dist_settings.submit_per_second)
    limit = dist_settings.max_submit_bytes
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise _err(413, "too_large", f"The submission is larger than {limit // (1024 * 1024)} MB")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise _err(413, "too_large", f"The submission is larger than {limit // (1024 * 1024)} MB")
        chunks.append(chunk)
    body = b"".join(chunks)
    if not body:
        raise _err(422, "empty", "The submission is empty")
    ctype = request.headers.get("content-type", "")
    result = await run_in_threadpool(_store_submission, dist_id, token, body, ctype)
    accept = request.headers.get("accept", "")
    if (
        ctype.startswith("application/x-www-form-urlencoded")
        and "text/html" in accept
        and "application/json" not in accept
    ):
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            "<title>Form submitted</title><body style='font-family:system-ui;padding:2rem'>"
            "<h1>Thank you</h1><p>Your response was received.</p></body>"
        )
    return result
