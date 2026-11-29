"""Recipient routes (public, token-gated): ``/api/esign/sign/{token}/...``.

The link token identifies one participant; strong methods (access code, email / SMS one-time code)
additionally need a short-lived session from ``/verify`` sent as ``X-Esign-Session``. ``account``
needs the recipient to be signed in with the invited email address.
"""

from __future__ import annotations

import hmac
import re
import secrets
from datetime import timedelta
from typing import Any

from fastapi import Depends, File, Query, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import mailer
from ..auth import Principal, get_principal
from ..db import get_db, iso
from ..models.esign import EsignAgreement, EsignField, EsignParticipant
from . import core, flow
from . import pdf as epdf
from .api import router  # noqa: E402 - shared router (see api.py)
from .core import audit, err, esign_settings, serialised
from .schemas import CodeIn, DelegateIn, FieldsIn, ReasonIn, clean_text

SESSION_HEADER = "x-esign-session"
_PHONE_RE = re.compile(r"^\+?[0-9 ()-]{6,24}$")
_NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")
_ZIP_RE = re.compile(r"^[A-Za-z0-9 -]{3,10}$")
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}|\d{1,2} [A-Za-z]{3} \d{4})$")


# ---- resolution / gating ----------------------------------------------------------------------------


def _limit(request: Request) -> dict:
    meta = core.request_meta(request)
    core.public_limiter.hit("ip:" + meta["ip"])
    return meta


def resolve(db: Session, token: str, *, lock: bool = False) -> tuple[EsignAgreement, EsignParticipant]:
    if not core.valid_token(token):
        raise err(404, "invalid_link", "This signing link is not valid.")
    th = core.token_hash(token)
    p = db.scalar(select(EsignParticipant).where(EsignParticipant.token_hash == th))
    if p is None or not hmac.compare_digest(p.token_hash, th):
        raise err(404, "invalid_link", "This signing link is not valid.")
    ag = db.get(EsignAgreement, p.agreement_id, with_for_update=lock or None)  # row lock on Postgres
    if ag is None or ag.status == "draft":
        raise err(404, "invalid_link", "This signing link is not valid.")
    if ag.status == "out_for_signature" and ag.expires_at and core.now() >= ag.expires_at:
        flow.expire(db, ag)
        flow.flush_mail(db)
    return ag, p


_GONE = {
    "completed": "This agreement has been completed.",
    "cancelled": "The sender cancelled this agreement.",
    "expired": "This agreement has expired.",
    "declined": "This agreement was declined and is no longer active.",
}


def require_actionable(ag: EsignAgreement, p: EsignParticipant) -> None:
    if ag.status != "out_for_signature":
        raise err(
            410,
            ag.status,
            _GONE.get(ag.status, "This agreement is no longer active."),
            agreement_status=ag.status,
            download_available=_can_download(ag, p),
            **_download_auth(ag, p),
        )
    if p.status in flow.ACTED:
        raise err(
            410,
            "already_acted",
            "You have already finished this document.",
            participant_status=p.status,
            download_available=False,
        )
    if p.status in ("declined", "delegated"):
        raise err(
            410, p.status, f"You {p.status} this document.", participant_status=p.status, download_available=False
        )
    if p.status == "skipped":
        raise err(
            410,
            "skipped",
            "Your step in this agreement was not needed, so there is nothing for you to do.",
            participant_status=p.status,
            download_available=False,
        )
    if p.role == "cc":
        raise err(403, "cc_only", "You are copied on this agreement and will get the signed document when it is done.")
    if p.status == "waiting":
        raise err(409, "not_your_turn", "It is not your turn yet. We will email you when it is.")


def is_authed(p: EsignParticipant, request: Request, principal: Principal) -> bool:
    if p.auth_method == "email":
        return True
    if p.auth_method == "account":
        email = (principal.email or "").strip().lower()
        return bool(email) and hmac.compare_digest(email, p.email.lower())
    sess = request.headers.get(SESSION_HEADER, "")
    if not sess or not p.session_hash or not p.session_expires or p.session_expires < core.now():
        return False
    return hmac.compare_digest(core.sha256_hex(sess), p.session_hash)


def require_authed(p: EsignParticipant, request: Request, principal: Principal) -> None:
    if not is_authed(p, request, principal):
        raise err(401, "esign_auth_required", "Verify your identity to continue.", method=p.auth_method)


def _download_auth(ag: EsignAgreement, p: EsignParticipant) -> dict[str, Any]:
    """What a finished recipient needs to prove before downloading (strong methods only)."""
    if not _can_download(ag, p) or p.auth_method == "email":
        return {}
    return {
        "auth_method": p.auth_method,
        "agreement": {"name": ag.name, "sender_name": ag.sender_name, "sender_email": ag.sender_email},
        "participant": {
            "name": p.name,
            "email_hint": _mask(p.email),
            "role": p.role,
            "role_label": flow.ROLE_LABELS[p.role],
        },
    }


def require_auth_target(ag: EsignAgreement, p: EsignParticipant) -> None:
    """Identity checks run while the participant can act, or afterwards to unlock the signed download."""
    if _can_download(ag, p):
        return
    require_actionable(ag, p)


def _can_download(ag: EsignAgreement, p: EsignParticipant) -> bool:
    if ag.status != "completed" or not ag.allow_download:
        return False
    if not (p.status in flow.ACTED or p.role == "cc"):
        return False
    end = ag.completed_at or core.now()
    return core.now() - end <= timedelta(days=esign_settings.link_days_after_end)


def _mask(email: str) -> str:
    local, _, domain = email.partition("@")
    return (local[:2] + "***@" + domain) if domain else email


# ---- serialisation ------------------------------------------------------------------------------


def field_view(f: EsignField, token: str, mine: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": f.id,
        "type": f.type,
        "name": f.name,
        "label": f.label,
        "page": f.page,
        "rect": f.rect,
        "required": f.required,
        "read_only": f.read_only or not mine,
        "options": f.options or [],
        "validation": f.validation or {},
        "conditional": f.conditional or {},
        "font_size": f.font_size or 0,
        "mine": mine,
        "value": None,
        "filled": bool(f.value),
    }
    if f.type in epdf.IMAGE_TYPES:
        meta = epdf.value_json(f.value)
        if meta.get("image"):
            out["value"] = {
                "method": meta.get("method"),
                "text": meta.get("text"),
                "image_url": f"/api/esign/sign/{token}/fields/{f.id}/image",
            }
    elif f.type == "attachment":
        meta = epdf.value_json(f.value)
        out["value"] = {"name": meta.get("name"), "size": meta.get("size")} if meta.get("file") else None
    else:
        out["value"] = f.value or ""
    return out


def view(db: Session, ag: EsignAgreement, p: EsignParticipant, token: str) -> dict[str, Any]:
    parts = flow.participants_of(db, ag)
    by_part = {x.id: x for x in parts}
    fields = flow.fields_of(db, ag)
    mine, others = [], []
    for f in fields:
        if f.participant_id == p.id:
            mine.append(field_view(f, token, True))
        else:
            owner = by_part.get(f.participant_id or "")
            if (owner is not None and owner.status in flow.ACTED and f.value) or (f.read_only and f.value):
                others.append(field_view(f, token, False))
    stage = flow.current_stage(parts)
    return {
        "auth_required": False,
        "agreement": {
            "id": ag.id,
            "name": ag.name,
            "message": ag.message,
            "status": ag.status,
            "sender_name": ag.sender_name,
            "sender_email": ag.sender_email,
            "document": ag.doc_name,
            "page_count": len(ag.page_sizes or []),
            "pages": ag.page_sizes or [],
            "expires_at": iso(ag.expires_at),
            "allow_delegation": ag.allow_delegation,
            "locale": ag.locale,
        },
        "participant": {
            "id": p.id,
            "name": p.name,
            "email": p.email,
            "role": p.role,
            "role_label": flow.ROLE_LABELS[p.role],
            "status": p.status,
            "auth_method": p.auth_method,
            "private_message": p.private_message,
            "can_delegate": bool((ag.allow_delegation or p.role == "delegator") and p.can_delegate),
            "consented": p.consent_at is not None,
        },
        "progress": [
            {
                "name": x.name or _mask(x.email),
                "role": x.role,
                "status": x.status,
                "order": x.order,
                "current": x.order == stage and x.status in flow.PENDING,
                "me": x.id == p.id,
            }
            for x in parts
            if flow.active(x)
        ],
        "consent_text": core.consent_text(),
        "fields": mine,
        "others": others,
        "branding": flow.branding_for(db, ag.owner),
    }


# ---- routes: view / authentication ----------------------------------------------------------------


@router.get("/sign/{token}")
def sign_view(
    token: str, request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    meta = _limit(request)
    ag, p = resolve(db, token)
    require_actionable(ag, p)
    if not is_authed(p, request, principal):
        return {
            "auth_required": True,
            "auth_method": p.auth_method,
            "agreement": {"name": ag.name, "sender_name": ag.sender_name, "sender_email": ag.sender_email},
            "participant": {
                "name": p.name,
                "email_hint": _mask(p.email),
                "role": p.role,
                "role_label": flow.ROLE_LABELS[p.role],
            },
            "signed_in_as": principal.email if p.auth_method == "account" else None,
            "branding": flow.branding_for(db, ag.owner),
        }
    if p.viewed_at is None:
        p.viewed_at = core.now()
        if p.status in ("notified", "bounced"):
            p.status = "viewed"
        audit(
            db,
            ag,
            "viewed",
            actor=p.name,
            email=p.email,
            ip=meta["ip"],
            user_agent=meta["user_agent"],
            data={"participant_id": p.id, "auth": p.auth_method},
        )
        flow._notify(db, ag, "esign.viewed", f'{p.name or p.email} opened "{ag.name}"')
        db.commit()
        flow.owner_event(ag, "viewed", {"email": p.email, "name": p.name, "role": p.role})
    return view(db, ag, p, token)


@router.post("/sign/{token}/otp")
@serialised
def send_otp(token: str, request: Request, db: Session = Depends(get_db)):
    meta = _limit(request)
    ag, p = resolve(db, token, lock=True)
    require_auth_target(ag, p)
    if p.auth_method not in ("email_otp", "sms_otp"):
        raise err(400, "no_otp", "This link does not use one-time codes.")
    now = core.now()
    if p.otp_sent_at and (now - p.otp_sent_at).total_seconds() < esign_settings.otp_resend_seconds:
        raise err(
            429,
            "rate_limited",
            "A code was just sent. Wait a few seconds before asking for another.",
            retry_after=esign_settings.otp_resend_seconds,
        )
    core.otp_limiter.hit("p:" + p.id)
    code = core.otp_code()
    p.otp_hash, p.otp_expires = core.otp_hash(p.id, code), now + timedelta(minutes=esign_settings.otp_minutes)
    p.otp_attempts, p.otp_sent_at = 0, now
    minutes = esign_settings.otp_minutes
    if p.auth_method == "sms_otp":
        message = f"Your AM PDF Editor signing code is {code}. It expires in {minutes} minutes."
        delivered = flow.send_sms(p.phone, message)
        channel, hint = "sms", p.phone[:3] + "***" + p.phone[-2:]
    else:
        text = (
            f'Your verification code for "{ag.name}" is {code}.\n\nIt expires in {minutes} minutes. '
            "If you did not request it, you can ignore this email."
        )
        res = mailer.send(
            p.email,
            f"Your signing code: {code}",
            text,
            html=f"<p>Your verification code for <b>{_h(ag.name)}</b> is</p>"
            f"<p style='font-size:24px;letter-spacing:4px'><b>{code}</b></p>"
            f"<p>It expires in {minutes} minutes.</p>",
            sender_name=ag.sender_name or None,
        )
        delivered, channel, hint = res.delivered, "email", _mask(p.email)
    audit(
        db,
        ag,
        "otp_sent",
        email=p.email,
        ip=meta["ip"],
        user_agent=meta["user_agent"],
        data={"participant_id": p.id, "method": channel},
    )
    return {"sent": True, "channel": channel, "to": hint, "delivered": delivered, "expires_in": minutes * 60}


def _h(s: str) -> str:
    import html

    return html.escape(s or "")


def _issue_session(db: Session, ag: EsignAgreement, p: EsignParticipant, meta: dict) -> dict:
    sess = core.new_session()
    p.session_hash = core.sha256_hex(sess)
    p.session_expires = core.now() + timedelta(minutes=esign_settings.session_minutes)
    p.auth_failures = 0
    audit(
        db,
        ag,
        "authenticated",
        actor=p.name,
        email=p.email,
        ip=meta["ip"],
        user_agent=meta["user_agent"],
        data={"participant_id": p.id, "method": p.auth_method},
    )
    return {"session": sess, "expires_at": iso(p.session_expires), "header": "X-Esign-Session"}


@router.post("/sign/{token}/verify")
@serialised
def verify(token: str, body: CodeIn, request: Request, db: Session = Depends(get_db)):
    meta = _limit(request)
    core.auth_limiter.hit("ip:" + meta["ip"])
    ag, p = resolve(db, token, lock=True)
    require_auth_target(ag, p)
    if p.auth_failures >= esign_settings.max_auth_failures:
        raise err(423, "locked", "Too many wrong codes. Ask the sender to send the document again.")
    code = body.code.strip()
    ok = False
    if p.auth_method == "access_code":
        ok = core.check_secret(code, p.access_code_hash)
    elif p.auth_method in ("email_otp", "sms_otp"):
        if not p.otp_hash or not p.otp_expires or p.otp_expires < core.now():
            raise err(400, "code_expired", "The code has expired. Request a new one.")
        if p.otp_attempts >= esign_settings.otp_attempts:
            raise err(400, "code_expired", "Too many attempts. Request a new code.")
        ok = hmac.compare_digest(core.otp_hash(p.id, code), p.otp_hash)
        if ok:
            p.otp_hash, p.otp_expires = "", None
        else:
            p.otp_attempts += 1
    else:
        raise err(400, "no_code", "This link does not need a code.")
    if not ok:
        p.auth_failures += 1
        audit(
            db,
            ag,
            "authentication_failed",
            email=p.email,
            ip=meta["ip"],
            user_agent=meta["user_agent"],
            data={"participant_id": p.id, "method": p.auth_method},
        )
        db.commit()
        left = max(0, esign_settings.otp_attempts - p.otp_attempts) if p.auth_method != "access_code" else None
        raise err(400, "wrong_code", "That code is not correct.", attempts_left=left)
    out = _issue_session(db, ag, p, meta)
    db.commit()
    return out


@router.post("/sign/{token}/consent")
@serialised
def consent(token: str, request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    meta = _limit(request)
    ag, p = resolve(db, token, lock=True)
    require_actionable(ag, p)
    require_authed(p, request, principal)
    if p.consent_at is None:
        p.consent_at = core.now()
        audit(
            db,
            ag,
            "consented",
            actor=p.name,
            email=p.email,
            ip=meta["ip"],
            user_agent=meta["user_agent"],
            data={"participant_id": p.id, "consent_sha256": core.sha256_hex(core.consent_text())},
        )
    return {"consented": True, "at": iso(p.consent_at)}


# ---- pages / images -------------------------------------------------------------------------------


@router.get("/sign/{token}/pages/{page}")
def sign_page(
    token: str,
    page: int,
    request: Request,
    scale: float = Query(1.5, ge=0.2, le=3),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    _limit(request)
    ag, p = resolve(db, token)
    require_actionable(ag, p)
    require_authed(p, request, principal)
    try:
        png = epdf.render_page(flow.original_path(ag), page, scale)
    except IndexError as e:
        raise err(404, "no_page", "No such page.") from e
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get("/sign/{token}/fields/{field_id}/image")
def field_image(
    token: str,
    field_id: str,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    _limit(request)
    ag, p = resolve(db, token)
    require_actionable(ag, p)
    require_authed(p, request, principal)
    f = db.get(EsignField, field_id)
    if f is None or f.agreement_id != ag.id or f.type not in epdf.IMAGE_TYPES:
        raise err(404, "not_found", "Field not found.")
    owner = db.get(EsignParticipant, f.participant_id) if f.participant_id else None
    if f.participant_id != p.id and not (owner is not None and owner.status in flow.ACTED):
        raise err(404, "not_found", "Field not found.")
    data = flow.stored_file(ag, epdf.value_json(f.value).get("image", ""))
    if data is None:
        raise err(404, "not_found", "No image.")
    return Response(
        data,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


# ---- filling -------------------------------------------------------------------------------------


def _save_png(ag: EsignAgreement, png: bytes) -> str:
    key = secrets.token_hex(16) + ".png"
    (flow.files_dir(ag) / key).write_bytes(png)
    return key


def _validate_text(f: EsignField, value: str) -> str:
    v = clean_text(value, 5000)
    val = f.validation or {}
    max_len = int(val.get("max_len") or (2000 if f.type == "text" else 300))
    if len(v) > max_len:
        raise ValueError(f"At most {max_len} characters.")
    if not v:
        return ""
    fmt = val.get("format")
    if f.type == "email" or fmt == "email":
        if not mailer.is_valid_email(v):
            raise ValueError("Enter a valid email address.")
    elif fmt == "number" and not _NUM_RE.match(v.replace(",", "")):
        raise ValueError("Enter a number.")
    elif fmt == "phone" and not _PHONE_RE.match(v):
        raise ValueError("Enter a phone number.")
    elif fmt == "zip" and not _ZIP_RE.match(v):
        raise ValueError("Enter a postal code.")
    elif fmt == "date" and not _DATE_RE.match(v):
        raise ValueError("Enter a date.")
    pattern = val.get("regex")
    if pattern:
        try:
            if not re.fullmatch(pattern, v[:500]):
                raise ValueError("The value does not have the expected format.")
        except re.error as e:
            raise ValueError("The field's validation pattern is invalid.") from e
    return v


def set_value(ag: EsignAgreement, p: EsignParticipant, f: EsignField, raw: Any) -> None:
    if f.read_only:
        raise ValueError("This field is read-only.")
    if f.type == "date_signed":
        return  # filled in automatically when you finish
    if f.type in epdf.IMAGE_TYPES:
        if raw in (None, "", {}):
            f.value = ""
            return
        if isinstance(raw, str):
            raw = {"method": "upload", "data_url": raw}
        if not isinstance(raw, dict):
            raise ValueError("Expected a signature.")
        method = raw.get("method") or "draw"
        if method == "type":
            text = clean_text(str(raw.get("text") or ""), 120)
            if not text:
                raise ValueError("Type your name.")
            png = epdf.typed_signature(text, str(raw.get("style") or "cursive"))
            f.value = core_json({"image": _save_png(ag, png), "method": "type", "text": text})
        elif method in ("draw", "upload"):
            png = epdf.decode_image(str(raw.get("data_url") or ""))
            f.value = core_json({"image": _save_png(ag, png), "method": method})
        else:
            raise ValueError("Unknown signature method.")
    elif f.type == "checkbox":
        on = raw is True or str(raw).lower() in ("true", "1", "yes", "on", "checked")
        f.value = "true" if on else ""
    elif f.type in ("radio", "dropdown"):
        v = "" if raw is None else str(raw)
        if v and v not in (f.options or []):
            raise ValueError("Choose one of the options.")
        f.value = v
    elif f.type == "attachment":
        if raw in (None, ""):
            f.value = ""
            return
        raise ValueError("Upload the file with the attachment button.")
    else:
        if raw is not None and not isinstance(raw, (str, int, float)):
            raise ValueError("Expected text.")
        f.value = _validate_text(f, "" if raw is None else str(raw))
    f.filled_at = core.now() if f.value else None


def core_json(d: dict) -> str:
    import json

    return json.dumps(d, separators=(",", ":"))


def _my_fields(db: Session, ag: EsignAgreement, p: EsignParticipant) -> list[EsignField]:
    return [f for f in flow.fields_of(db, ag) if f.participant_id == p.id]


def _ready(p: EsignParticipant) -> None:
    if p.consent_at is None:
        raise err(409, "consent_required", "Agree to use electronic records and signatures first.")


@router.post("/sign/{token}/fields")
@serialised
def save_fields(
    token: str,
    body: FieldsIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    _limit(request)
    ag, p = resolve(db, token, lock=True)
    require_actionable(ag, p)
    require_authed(p, request, principal)
    _ready(p)
    if len(body.values) > esign_settings.max_fields:
        raise err(400, "too_many_values", "Too many values.")
    mine = {f.id: f for f in _my_fields(db, ag, p)}
    errors: dict[str, str] = {}
    for fid, raw in body.values.items():
        f = mine.get(fid)
        if f is None:
            errors[fid] = "Not one of your fields."
            continue
        try:
            set_value(ag, p, f, raw)
        except ValueError as e:
            errors[fid] = str(e)
    if errors:
        db.rollback()
        raise err(422, "invalid_fields", "Some fields need attention.", errors=errors)
    db.commit()
    return {"fields": [field_view(f, token, True) for f in mine.values()]}


@router.post("/sign/{token}/fields/{field_id}/attachment")
@serialised
async def upload_attachment(
    token: str,
    field_id: str,
    request: Request,
    file: UploadFile = File(...),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    _limit(request)
    ag, p = resolve(db, token, lock=True)
    require_actionable(ag, p)
    require_authed(p, request, principal)
    _ready(p)
    f = db.get(EsignField, field_id)
    if f is None or f.agreement_id != ag.id or f.participant_id != p.id or f.type != "attachment":
        raise err(404, "not_found", "Field not found.")
    limit = esign_settings.attachment_max_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise err(413, "too_large", f"Attachments can be at most {esign_settings.attachment_max_mb} MB.")
    if not data:
        raise err(400, "empty", "The file is empty.")
    from ..storage import sanitize_filename

    key = secrets.token_hex(16) + ".bin"
    (flow.files_dir(ag) / key).write_bytes(data)
    name = sanitize_filename(file.filename or "attachment", "attachment")[:200]
    f.value = core_json({"file": key, "name": name, "size": len(data), "sha256": core.sha256_hex(data)})
    f.filled_at = core.now()
    db.commit()
    return field_view(f, token, True)


@router.post("/sign/{token}/submit")
@serialised
def submit(token: str, request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    meta = _limit(request)
    ag, p = resolve(db, token, lock=True)
    require_actionable(ag, p)
    require_authed(p, request, principal)
    _ready(p)
    if p.role == "delegator":
        raise err(400, "delegate_required", "As a delegator, forward this document to the person who should act on it.")
    fields = flow.fields_of(db, ag)
    by_id = {f.id: f for f in fields}
    mine = [f for f in fields if f.participant_id == p.id]
    now = core.now()
    for f in mine:
        if f.type == "date_signed":
            f.value = flow.format_date(now, (f.validation or {}).get("date_format"))
        elif f.type == "email" and not f.value and not f.read_only:
            f.value = p.email
        elif f.type == "full_name" and not f.value and p.name and not f.read_only:
            f.value = p.name
    db.flush()
    missing = [f.id for f in mine if f.required and not f.value and flow.field_active(f, by_id)]
    if missing:
        raise err(422, "required_fields", "Complete every required field first.", missing=missing)
    if p.role == "signer" and not any(f.type == "signature" and f.value for f in mine):
        raise err(
            422,
            "signature_required",
            "Add your signature first.",
            missing=[f.id for f in mine if f.type == "signature"],
        )
    for f in mine:  # values of fields hidden by a condition are dropped
        if not flow.field_active(f, by_id):
            f.value = ""
    flow.record_action(db, ag, p, meta)
    redirect = flow.branding_for(db, ag.owner).get("redirect_url") or ""
    mails = flow.flush_mail(db)
    return {
        "status": p.status,
        "agreement_status": ag.status,
        "download_available": _can_download(ag, p),
        "redirect_url": redirect,
        "emails": [{"kind": m["kind"], "delivered": m["delivered"]} for m in mails],
    }


@router.post("/sign/{token}/decline")
@serialised
def decline(
    token: str,
    body: ReasonIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    meta = _limit(request)
    ag, p = resolve(db, token, lock=True)
    require_actionable(ag, p)
    require_authed(p, request, principal)
    flow.decline(db, ag, p, clean_text(body.reason, 2000), meta)
    flow.flush_mail(db)
    return {"status": p.status, "agreement_status": ag.status}


@router.post("/sign/{token}/delegate")
@serialised
def delegate(
    token: str,
    body: DelegateIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    meta = _limit(request)
    ag, p = resolve(db, token, lock=True)
    require_actionable(ag, p)
    require_authed(p, request, principal)
    new = flow.delegate(db, ag, p, body.email, clean_text(body.name, 200), clean_text(body.reason, 2000), meta)
    mails = flow.flush_mail(db)
    return {
        "status": p.status,
        "delegated_to": {"email": new.email, "name": new.name},
        "delivered": any(m["delivered"] for m in mails if m["to"] == new.email),
    }


@router.get("/sign/{token}/download")
def download(
    token: str,
    request: Request,
    which: str = Query("combined", pattern="^(combined|signed|audit)$"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    _limit(request)
    ag, p = resolve(db, token)
    if not _can_download(ag, p):
        if ag.status != "completed":
            raise err(409, "not_completed", "The signed document is available once everyone has finished.")
        raise err(403, "download_unavailable", "Downloading is not available for this link.")
    if not is_authed(p, request, principal):  # the link alone never unlocks a strongly authenticated copy
        raise err(401, "esign_auth_required", "Verify your identity to download.", **_download_auth(ag, p))
    path = flow.output_path(ag, which)
    if not path.is_file():
        raise err(404, "not_found", "The document is not available.")
    from ..storage import sanitize_filename

    base = sanitize_filename(re.sub(r"\.pdf$", "", ag.doc_name or ag.name, flags=re.I), "agreement")
    suffix = {"combined": "signed", "signed": "signed", "audit": "audit report"}[which]
    name = f"{base} - {suffix}.pdf"
    return Response(
        path.read_bytes(),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
