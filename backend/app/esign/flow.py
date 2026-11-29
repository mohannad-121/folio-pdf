"""Agreement lifecycle: build, send, route by stages, complete, decline, cancel, expire, remind."""

from __future__ import annotations

import html
import json
import logging
import re
import threading
import time
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import mailer
from ..config import settings
from ..db import iso, valid_uuid
from ..models.esign import EsignAgreement, EsignBranding, EsignField, EsignParticipant, EsignWorkflowRun
from . import core
from . import pdf as epdf
from .core import audit, err, esign_settings, sms_settings
from .schemas import AgreementIn, FieldIn, ParticipantIn

log = logging.getLogger("folio.esign")

ROLES = ("signer", "approver", "acceptor", "form_filler", "certified_recipient", "cc", "delegator")
ROLE_LABELS = {
    "signer": "Signer",
    "approver": "Approver",
    "acceptor": "Acceptor",
    "form_filler": "Form filler",
    "certified_recipient": "Certified recipient",
    "cc": "CC",
    "delegator": "Delegator",
}
ROLE_VERB = {
    "signer": "sign",
    "approver": "approve",
    "acceptor": "accept",
    "form_filler": "fill in",
    "certified_recipient": "review",
    "delegator": "forward",
    "cc": "receive",
}
ROLE_RESULT = {  # role -> (participant status, audit event)
    "signer": ("signed", "signed"),
    "form_filler": ("signed", "filled"),
    "approver": ("approved", "approved"),
    "acceptor": ("approved", "accepted"),
    "certified_recipient": ("approved", "acknowledged"),
}
AUTH_LABELS = {
    "email": "Email link",
    "access_code": "Access code",
    "email_otp": "Email one-time code",
    "sms_otp": "SMS one-time code",
    "account": "AM PDF Editor account",
    "kba": "Knowledge-based",
}
PENDING = ("waiting", "notified", "viewed", "bounced")
ACTED = ("signed", "approved")
TERMINAL_AGREEMENT = ("completed", "cancelled", "expired", "declined")
_MAIL_KEY = "folio_esign_mail"


# ---- small helpers ------------------------------------------------------------------------------


def participants_of(db: Session, ag: EsignAgreement) -> list[EsignParticipant]:
    return list(
        db.scalars(
            select(EsignParticipant)
            .where(EsignParticipant.agreement_id == ag.id)
            .order_by(EsignParticipant.position, EsignParticipant.order)
        )
    )


def fields_of(db: Session, ag: EsignAgreement) -> list[EsignField]:
    return list(db.scalars(select(EsignField).where(EsignField.agreement_id == ag.id).order_by(EsignField.position)))


def active(p: EsignParticipant) -> bool:
    return p.role != "cc" and p.status != "delegated"


def display(p: EsignParticipant) -> str:
    return f"{p.name} <{p.email}>" if p.name else p.email


def ensure_token(p: EsignParticipant) -> str:
    if not p.token_nonce:
        p.token_nonce = core.new_nonce()
    token = core.participant_token(p.id, p.token_nonce)
    p.token_hash = core.token_hash(token)
    return token


def rotate_token(p: EsignParticipant) -> str:
    p.token_nonce = core.new_nonce()
    p.session_hash = ""
    p.session_expires = None
    return ensure_token(p)


def sign_link(p: EsignParticipant) -> str:
    return f"{settings.public_url.rstrip('/')}/sign/{ensure_token(p)}"


def app_link(ag: EsignAgreement) -> str:
    return f"/esign/{ag.id}"


def get_agreement(db: Session, owner: str, agreement_id: str) -> EsignAgreement:
    aid = valid_uuid(agreement_id)
    ag = db.get(EsignAgreement, aid) if aid else None
    if ag is None or ag.owner != owner:
        raise err(404, "not_found", "Agreement not found.")
    return ag


def original_path(ag: EsignAgreement):
    return core.agreement_dir(ag) / "original.pdf"


def output_path(ag: EsignAgreement, which: str):
    return core.agreement_dir(ag) / f"{which}.pdf"


# ---- mail queue (sent after the caller commits) ---------------------------------------------------


def queue_mail(
    db: Session,
    to: str,
    subject: str,
    text: str,
    body_html: str,
    *,
    kind: str,
    link: str = "",
    sender_name: str | None = None,
    reply_to: str | None = None,
    attachments: list[mailer.Attachment] | None = None,
    participant_id: str | None = None,
) -> None:
    db.info.setdefault(_MAIL_KEY, []).append(
        {
            "to": to,
            "subject": subject,
            "text": text,
            "html": body_html,
            "kind": kind,
            "link": link,
            "sender_name": sender_name,
            "reply_to": reply_to,
            "attachments": attachments or [],
            "participant_id": participant_id,
        }
    )


def flush_mail(db: Session) -> list[dict]:
    """Commit, then send every queued message. Returns ``[{to, kind, delivered, link}]`` for the UI."""
    queued = db.info.pop(_MAIL_KEY, [])
    db.commit()
    out: list[dict] = []
    bounced: list[str] = []
    for m in queued:
        try:
            res = mailer.send(
                m["to"],
                m["subject"],
                m["text"],
                html=m["html"],
                reply_to=m["reply_to"],
                sender_name=m["sender_name"],
                attachments=m["attachments"],
            )
            delivered, error = res.delivered, res.error
        except ValueError as e:
            delivered, error = False, str(e)
        if error and m["participant_id"] and re.search(r"refused|invalid email|unknown user|mailbox", error, re.I):
            bounced.append(m["participant_id"])
        out.append({"to": m["to"], "kind": m["kind"], "delivered": delivered, "link": m["link"]})
    if bounced:
        for pid in bounced:
            p = db.get(EsignParticipant, pid)
            if p is not None and p.status in ("notified", "waiting"):
                p.status = "bounced"
                ag = db.get(EsignAgreement, p.agreement_id)
                if ag is not None:
                    audit(db, ag, "email_bounced", email=p.email, data={"participant_id": p.id})
                    _notify(
                        db,
                        ag,
                        "esign.bounced",
                        f"Email to {p.email} bounced",
                        "Replace the participant to keep the agreement moving.",
                    )
        db.commit()
    return out


# ---- branding ----------------------------------------------------------------------------------

DEFAULT_ACCENT = "#2563eb"
_BRAND_KEY = "folio_esign_brand"
_LOGO_KEY_RE = re.compile(r"^[0-9a-f]{32}\.png$")


def logo_url(key: str, absolute: bool = False) -> str:
    if not key or not _LOGO_KEY_RE.match(key):
        return ""
    path = f"/api/esign/branding/logo/{key}"
    return settings.public_url.rstrip("/") + path if absolute else path


def branding_row(db: Session, owner: str) -> EsignBranding | None:
    """The branding that applies to ``owner``'s agreements: their organization's when they belong to
    one that set branding (owner first, then the oldest membership), else their own."""
    try:
        from ..models.teams import Membership, Organization

        orgs = db.execute(
            select(Membership.org_id, Organization.owner_user_id)
            .join(Organization, Organization.id == Membership.org_id)
            .where(Membership.user_id == owner)
        ).all()
        ordered = sorted(orgs, key=lambda r: 0 if r[1] == owner else 1)
        for org_id, _o in ordered:
            row = db.scalar(select(EsignBranding).where(EsignBranding.scope_key == f"org:{org_id}"))
            if row is not None:
                return row
    except Exception as e:  # noqa: BLE001 - teams is optional
        log.debug("org branding lookup skipped: %s", e)
    return db.scalar(select(EsignBranding).where(EsignBranding.scope_key == f"owner:{owner}"))


def branding_public(row: EsignBranding | None, *, absolute: bool = False) -> dict:
    """What recipients see. Every value is validated on save; an empty dict means AM PDF Editor defaults."""
    if row is None:
        return {}
    return {
        "company_name": row.company_name or "",
        "accent_color": row.accent_color or "",
        "logo_url": logo_url(row.logo_file_key or "", absolute=absolute),
        "email_footer": row.email_footer or "",
        "redirect_url": row.redirect_url or "",
        "scope": "org" if row.org_id else "personal",
    }


def branding_for(db: Session, owner: str, *, absolute: bool = False) -> dict:
    cache = db.info.setdefault(_BRAND_KEY, {})
    key = (owner, absolute)
    if key not in cache:
        try:
            cache[key] = branding_public(branding_row(db, owner), absolute=absolute)
        except Exception as e:  # noqa: BLE001 - branding never blocks a mail
            log.warning("e-sign branding lookup failed: %s", e)
            cache[key] = {}
    return cache[key]


def _wrap_html(
    paragraphs: list[str], button: tuple[str, str] | None = None, footer: str = "", brand: dict | None = None
) -> str:
    brand = brand or {}
    accent = brand.get("accent_color") or DEFAULT_ACCENT
    head = ""
    if brand.get("logo_url") or brand.get("company_name"):
        logo = (
            f'<img src="{html.escape(brand["logo_url"], quote=True)}"'
            f' alt="{html.escape(brand.get("company_name") or "")}"'
            ' style="max-height:40px;max-width:200px;vertical-align:middle;margin-right:8px">'
            if brand.get("logo_url")
            else ""
        )
        name = (
            f'<strong style="font-size:16px;vertical-align:middle">{html.escape(brand["company_name"])}</strong>'
            if brand.get("company_name")
            else ""
        )
        rule = f"padding-bottom:12px;margin-bottom:12px;border-bottom:3px solid {accent}"
        head = f'<div style="{rule}">{logo}{name}</div>'
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    if button:
        label, url = button
        body += (
            f'<p><a href="{html.escape(url, quote=True)}" style="display:inline-block;padding:10px 18px;'
            f'background:{accent};color:#fff;border-radius:8px;text-decoration:none">{html.escape(label)}</a></p>'
            f'<p style="color:#6b7280;font-size:12px">Or open this link: {html.escape(url)}</p>'
        )
    if footer:
        body += f'<p style="color:#6b7280;font-size:12px">{footer}</p>'
    if brand.get("email_footer"):
        body += (
            '<p style="color:#6b7280;font-size:12px;border-top:1px solid #e5e7eb;padding-top:8px">'
            + html.escape(brand["email_footer"]).replace("\n", "<br>")
            + "</p>"
        )
    return f'<div style="font-family:system-ui,sans-serif;font-size:14px;color:#111827">{head}{body}</div>'


def _brand_text_footer(brand: dict) -> str:
    return f"\n\n--\n{brand['email_footer']}" if brand.get("email_footer") else ""


def _sender(ag: EsignAgreement, brand: dict | None = None) -> str:
    who = ag.sender_name or ag.sender_email or ""
    company = (brand or {}).get("company_name") or ""
    if company and who and company.lower() not in who.lower():
        return f"{who} ({company})"
    return who or company or "AM PDF Editor"


def _mail_invite(
    db: Session, ag: EsignAgreement, p: EsignParticipant, *, reminder: bool = False, note: str = ""
) -> None:
    link = sign_link(p)
    verb = ROLE_VERB.get(p.role, "sign")
    brand = branding_for(db, ag.owner, absolute=True)
    who = _sender(ag, brand)
    subject = f'{"Reminder: " if reminder else ""}{who} sent you "{ag.name}" to {verb}'
    lines = [f"Hello {p.name or p.email},", f'{who} has sent you "{ag.name}" to {verb}.']
    if ag.message:
        lines.append(f"Message from {who}: {ag.message}")
    if p.private_message:
        lines.append(f"Note for you: {p.private_message}")
    if note:
        lines.append(note)
    if ag.expires_at:
        lines.append(f"Please finish before {ag.expires_at.strftime('%Y-%m-%d %H:%M')} UTC.")
    if p.auth_method in ("access_code",):
        lines.append("You will need the access code the sender gave you.")
    text = (
        "\n\n".join(lines)
        + f"\n\nOpen the document: {link}\n\nDo not forward this email: the link is personal."
        + _brand_text_footer(brand)
    )
    body = _wrap_html(
        [html.escape(x) for x in lines],
        (f"Review and {verb}", link),
        "This link is personal to you. Do not forward this email.",
        brand,
    )
    queue_mail(
        db,
        p.email,
        subject,
        text,
        body,
        kind="reminder" if reminder else "invite",
        link=link,
        sender_name=who,
        reply_to=ag.sender_email or None,
        participant_id=p.id,
    )


def _mail_simple(
    db: Session,
    ag: EsignAgreement,
    to: str,
    subject: str,
    lines: list[str],
    *,
    kind: str,
    link: str = "",
    button: str = "",
    attachments: list[mailer.Attachment] | None = None,
) -> None:
    brand = branding_for(db, ag.owner, absolute=True)
    text = "\n\n".join(lines) + (f"\n\n{button or 'Open'}: {link}" if link else "") + _brand_text_footer(brand)
    body = _wrap_html([html.escape(x) for x in lines], (button or "Open", link) if link else None, brand=brand)
    queue_mail(
        db,
        to,
        subject,
        text,
        body,
        kind=kind,
        link=link,
        sender_name=_sender(ag, brand),
        reply_to=ag.sender_email or None,
        attachments=attachments,
    )


def _notify(db: Session, ag: EsignAgreement, kind: str, title: str, body: str = "") -> None:
    try:
        from ..tools.notifications import notify

        notify(db, ag.owner, kind, title, body, app_link(ag), {"agreement_id": ag.id})
    except Exception as e:  # noqa: BLE001 - notifications are best effort
        log.warning("e-sign notification failed: %s", e)


# ---- webhooks --------------------------------------------------------------------------------------


def _deliver_webhook(url: str, body: bytes, secret: str | None) -> None:
    from .. import jobs

    for attempt in range(3):
        rec = jobs.send_webhook(url, body, secret, {"X-Folio-Event": "esign"})
        if rec.get("ok") or not rec.get("retryable"):
            return
        time.sleep((1.0, 4.0, 16.0)[attempt])


def _spawn_webhook(url: str, body: bytes, secret: str | None) -> None:
    """Deliver off the request thread (tests replace this)."""
    threading.Thread(target=_deliver_webhook, args=(url, body, secret), name="esign-webhook", daemon=True).start()


# Per-agreement callback event -> owner-level webhook event (app.tools.webhooks.EVENTS).
OWNER_EVENTS = {
    "sent": "esign.envelope.sent",
    "viewed": "esign.envelope.viewed",
    "completed": "esign.envelope.completed",
    "declined": "esign.envelope.declined",
    "cancelled": "esign.envelope.voided",
    "expired": "esign.envelope.expired",
    **{f"participant.{ev}": "esign.recipient.signed" for _, ev in ROLE_RESULT.values()},
}


def owner_event(ag: EsignAgreement, event: str, data: dict | None = None) -> None:
    """Send the owner-level webhook for an agreement status change (best effort; never raises)."""
    name = OWNER_EVENTS.get(event)
    if name is None or not ag.owner:
        return
    try:
        from ..tools import webhooks

        payload: dict[str, Any] = {"envelope_id": ag.id, "title": ag.name, "status": ag.status}
        d = data or {}
        if d.get("email"):
            payload["recipient"] = {"email": d.get("email"), "name": d.get("name") or ""}
            if d.get("role"):
                payload["recipient"]["role"] = d["role"]
        if d.get("reason"):
            payload["reason"] = d["reason"]
        if event == "completed":
            payload["final_doc_id"] = d.get("final_doc_id")
            payload["signed_sha256"] = d.get("signed_sha256")
        webhooks.emit(ag.owner, name, payload)
    except Exception as e:  # noqa: BLE001 - webhooks are optional
        log.info("e-sign owner webhook not queued: %s", e)


def webhook(ag: EsignAgreement, event: str, data: dict | None = None) -> None:
    owner_event(ag, event, data)
    if not ag.callback_url:
        return
    from .. import jobs

    secret = ag.callback_secret or jobs.owner_webhook_secret(ag.owner) or jobs.server_webhook_secret() or None
    body = json.dumps(
        {
            "event": f"agreement.{event}",
            "agreement_id": ag.id,
            "name": ag.name,
            "status": ag.status,
            "at": iso(core.now()),
            "data": data or {},
        },
        separators=(",", ":"),
    ).encode()
    try:
        _spawn_webhook(ag.callback_url, body, secret)
    except Exception as e:  # noqa: BLE001
        log.warning("e-sign webhook not queued: %s", e)


# ---- building ------------------------------------------------------------------------------------


def check_participant(p: ParticipantIn) -> None:
    if p.auth_method == "kba":
        raise err(400, "auth_unavailable", "Knowledge-based authentication is not available on this server.")
    if p.auth_method == "sms_otp":
        if not sms_settings.webhook_url:
            raise err(400, "auth_unavailable", "SMS verification is not configured (FOLIO_SMS_WEBHOOK_URL).")
        if not p.phone:
            raise err(400, "phone_required", f"{p.email}: SMS verification needs a phone number.")
    if p.auth_method == "access_code" and not (p.access_code and len(p.access_code.strip()) >= 4):
        raise err(400, "access_code_required", f"{p.email}: set an access code of at least 4 characters.")
    if p.auth_method == "account" and not settings.accounts_enabled:
        raise err(400, "auth_unavailable", "Account verification needs accounts to be enabled on this server.")


def format_date(dt, fmt: str | None) -> str:
    if fmt == "MM/DD/YYYY":
        return dt.strftime("%m/%d/%Y")
    if fmt == "DD/MM/YYYY":
        return dt.strftime("%d/%m/%Y")
    if fmt == "D MMM YYYY":
        return f"{dt.day} {dt.strftime('%b %Y')}"
    return dt.strftime("%Y-%m-%d")


def replace_parts(
    db: Session, ag: EsignAgreement, participants: list[ParticipantIn], fields: list[FieldIn]
) -> tuple[list[EsignParticipant], list[EsignField]]:
    """Replace a draft's participants and fields (fields refer to participants by index or key)."""
    if len(participants) > esign_settings.max_participants:
        raise err(400, "too_many_participants", f"At most {esign_settings.max_participants} participants.")
    if len(fields) > esign_settings.max_fields:
        raise err(400, "too_many_fields", f"At most {esign_settings.max_fields} fields.")
    db.query(EsignField).filter(EsignField.agreement_id == ag.id).delete(synchronize_session=False)
    db.query(EsignParticipant).filter(EsignParticipant.agreement_id == ag.id).delete(synchronize_session=False)
    keys: dict[str, int] = {}
    rows: list[EsignParticipant] = []
    for i, pin in enumerate(participants):
        check_participant(pin)
        if pin.key:
            if pin.key in keys:
                raise err(400, "duplicate_key", f"Participant key {pin.key!r} is used twice.")
            keys[pin.key] = i
        row = EsignParticipant(
            id=core.new_id(),
            agreement_id=ag.id,
            order=pin.order,
            position=i,
            label=pin.label or f"{ROLE_LABELS[pin.role]} {i + 1}",
            role=pin.role,
            email=pin.email,
            name=pin.name,
            phone=pin.phone or "",
            auth_method=pin.auth_method,
            access_code_hash=core.hash_secret(pin.access_code.strip()) if pin.auth_method == "access_code" else "",
            status="waiting",
            private_message=pin.private_message,
            can_delegate=pin.can_delegate or pin.role == "delegator",
        )
        db.add(row)
        rows.append(row)
    fkeys: dict[str, str] = {}
    frows: list[EsignField] = []
    names: dict[str, int] = {}
    for i, fin in enumerate(fields):
        ref = fin.participant
        idx = keys.get(ref) if isinstance(ref, str) else ref
        if isinstance(ref, str) and idx is None and ref.isdigit():
            idx = int(ref)
        if idx is None or not (0 <= idx < len(rows)):
            raise err(400, "bad_field_participant", f"Field {i + 1} is assigned to an unknown participant.")
        if rows[idx].role == "cc":
            raise err(400, "bad_field_participant", "CC participants cannot have fields.")
        if fin.type in ("radio", "dropdown") and not fin.options:
            raise err(400, "options_required", f"Field {i + 1} ({fin.type}) needs options.")
        base = re.sub(r"[^a-z0-9_]+", "_", (fin.name or fin.type).lower()).strip("_") or fin.type
        names[base] = names.get(base, 0) + 1
        name = base if names[base] == 1 else f"{base}_{names[base]}"
        fid = core.new_id()
        if fin.key:
            fkeys[fin.key] = fid
        frows.append(
            EsignField(
                id=fid,
                agreement_id=ag.id,
                participant_id=rows[idx].id,
                type=fin.type,
                name=name[:80],
                label=fin.label,
                page=fin.page,
                rect=list(fin.rect),
                required=fin.required and not fin.read_only,
                read_only=fin.read_only,
                options=list(fin.options),
                validation=fin.validation.model_dump(exclude_none=True),
                conditional={},
                font_size=fin.font_size,
                value=fin.value if fin.type not in epdf.IMAGE_TYPES + ("attachment",) else "",
                anchor=fin.anchor,
                position=i,
            )
        )
    for fin, row in zip(fields, frows, strict=True):
        if fin.conditional:
            target = fkeys.get(fin.conditional.field) or next(
                (f.id for f in frows if f.id == fin.conditional.field or f.name == fin.conditional.field), None
            )
            if target is None or target == row.id:
                raise err(400, "bad_conditional", f"Field {row.name}: the condition refers to an unknown field.")
            row.conditional = {"field_id": target, "equals": fin.conditional.equals}
        db.add(row)
    db.flush()
    return rows, frows


def library_pdf_bytes(db: Session, owner: str, doc_id: str) -> tuple[bytes, Any]:
    from ..tools.library import service

    doc = service.get_document(db, owner, doc_id)
    if doc.trashed_at is not None:
        raise err(409, "trashed", "That document is in the trash.")
    if doc.mime != "application/pdf":
        raise err(400, "not_pdf", "Only PDF documents can be sent for signature.")
    if doc.size > esign_settings.max_document_mb * 1024 * 1024:
        raise err(413, "too_large", f"Documents sent for signature can be at most {esign_settings.max_document_mb} MB.")
    return service.document_path(doc).read_bytes(), doc


def resolve_document(db: Session, owner: str, doc_id: str | None, file_id: str | None, tier: str | None) -> str:
    """A library document id: ``doc_id`` as is, or an uploaded ``file_id`` imported into the library."""
    from ..storage import store
    from ..tools.library import service

    if doc_id:
        library_pdf_bytes(db, owner, doc_id)
        return service.get_document(db, owner, doc_id).id
    if not file_id:
        raise err(400, "document_required", "Choose a PDF (doc_id from the library, or an uploaded file_id).")
    sf = store.get(file_id)
    data = sf.fs_path.read_bytes()
    try:
        epdf.page_sizes(data)
    except ValueError as e:
        raise err(400, "bad_pdf", str(e)) from e
    doc = service.import_bytes(db, owner, sf.fs_path, sf.name, "application/pdf", source="esign", tier=tier)
    return doc.id


def apply_settings(ag: EsignAgreement, body: AgreementIn) -> None:
    from .. import jobs

    ag.name = core_clean(body.name, 255) or "Agreement"
    ag.message = core_clean(body.message, 5000)
    ag.routing = body.routing
    ag.locale = body.locale
    ag.allow_delegation = body.allow_delegation
    ag.allow_download = body.allow_download
    ag.expires_at = None
    ag.reminder_policy = {}
    if body.expires_in_days:
        ag.reminder_policy["expires_in_days"] = body.expires_in_days
    if body.reminders and body.reminders.every_days:
        ag.reminder_policy.update(
            {
                "every_days": body.reminders.every_days,
                "until": iso(body.reminders.until) if body.reminders.until else None,
            }
        )
    ag.callback_url = jobs.validate_callback_url(body.callback_url) if body.callback_url else ""
    ag.callback_secret = body.callback_secret or ""


def core_clean(v: str | None, limit: int) -> str:
    from .schemas import clean_text

    return clean_text(v, limit)


def create_agreement(
    db: Session,
    owner: str,
    body: AgreementIn,
    *,
    sender_name: str,
    sender_email: str,
    tier: str | None = None,
    template_id: str | None = None,
    bulk_parent_id: str | None = None,
    webform_id: str | None = None,
) -> EsignAgreement:
    doc_id = resolve_document(db, owner, body.doc_id, body.file_id, tier)
    data, doc = library_pdf_bytes(db, owner, doc_id)
    now = core.now()
    ag = EsignAgreement(
        id=core.new_id(),
        owner=owner,
        name=body.name,
        status="draft",
        doc_id=doc_id,
        doc_name=doc.name,
        page_sizes=epdf.page_sizes(data),
        created=now,
        updated=now,
        sender_name=sender_name[:200],
        sender_email=sender_email[:320],
        template_id=template_id,
        bulk_parent_id=bulk_parent_id,
        webform_id=webform_id,
    )
    apply_settings(ag, body)
    db.add(ag)
    db.flush()
    replace_parts(db, ag, body.participants, body.fields)
    audit(
        db,
        ag,
        "created",
        actor=sender_name or owner,
        email=sender_email,
        data={"document": doc.name, "doc_id": doc_id, "template_id": template_id},
    )
    return ag


# ---- sending ---------------------------------------------------------------------------------------


def monthly_sent(db: Session, owner: str) -> int:
    start = core.month_start(core.now())
    return int(
        db.scalar(
            select(func.count())
            .select_from(EsignAgreement)
            .where(EsignAgreement.owner == owner, EsignAgreement.sent_at.is_not(None), EsignAgreement.sent_at >= start)
        )
        or 0
    )


def quota_guard(owner: str, tier: str):
    """Hold while counting *and* committing a send on a capped plan, so concurrent sends cannot overrun it."""
    from contextlib import nullcontext

    from .. import plans

    if not settings.billing_enabled or plans.tier_at_least(tier, "pro"):
        return nullcontext()
    return core.agreement_lock("quota:" + owner)


def enforce_send_quota(db: Session, owner: str, tier: str, n: int = 1) -> None:
    from .. import plans

    if not settings.billing_enabled or plans.tier_at_least(tier, "pro"):
        return
    limit = esign_settings.plus_monthly_limit if tier == "plus" else 0
    used = monthly_sent(db, owner)
    if used + n > limit:
        raise HTTPException(
            status_code=402,
            detail={
                "code": "upgrade_required",
                "required_plan": "pro",
                "feature": "esign-send",
                "limit": limit,
                "used": used,
                "message": f"Your plan includes {limit} agreements per month and you have sent {used}. "
                "Upgrade to Pro to send unlimited agreements.",
            },
        )


def validate_for_send(ag: EsignAgreement, parts: list[EsignParticipant], fields: list[EsignField]) -> list[str]:
    problems: list[str] = []
    acting = [p for p in parts if p.role != "cc"]
    if not acting:
        problems.append("Add at least one participant who signs, approves or fills in the document.")
    sizes = ag.page_sizes or []
    by_part: dict[str, list[EsignField]] = {}
    for f in fields:
        by_part.setdefault(f.participant_id or "", []).append(f)
        if not (1 <= f.page <= len(sizes)):
            problems.append(f"Field {f.name} is on page {f.page}, but the document has {len(sizes)} pages.")
            continue
        w, h = sizes[f.page - 1]
        x0, y0, x1, y1 = f.rect
        if x0 < -0.5 or y0 < -0.5 or x1 > w + 0.5 or y1 > h + 0.5:
            problems.append(f"Field {f.name} on page {f.page} is outside the page.")
        if x1 - x0 < 4 or y1 - y0 < 4:
            problems.append(f"Field {f.name} on page {f.page} is too small.")
    for p in acting:
        mine = by_part.get(p.id, [])
        if p.role == "signer" and not any(f.type == "signature" for f in mine):
            problems.append(f"{display(p)} signs but has no signature field.")
    return problems


def normalize_orders(ag: EsignAgreement, parts: list[EsignParticipant]) -> None:
    acting = [p for p in parts if p.role != "cc"]
    if ag.routing == "parallel":
        for p in acting:
            p.order = 0
    elif ag.routing == "sequential":
        for i, p in enumerate(sorted(acting, key=lambda x: x.position)):
            p.order = i
    else:  # hybrid: stages by the participant's order; compress to 0..n
        ranks = {o: i for i, o in enumerate(sorted({p.order for p in acting}))}
        for p in acting:
            p.order = ranks[p.order]
    for p in parts:
        if p.role == "cc":
            p.order = 0


def send(db: Session, ag: EsignAgreement, *, actor: str, meta: dict) -> None:
    if ag.status != "draft":
        raise err(409, "not_draft", "Only drafts can be sent.")
    data, doc = library_pdf_bytes(db, ag.owner, ag.doc_id or "")
    try:
        sizes = epdf.page_sizes(data)
    except ValueError as e:
        raise err(400, "bad_pdf", str(e)) from e
    ag.page_sizes = sizes
    parts, fields = participants_of(db, ag), fields_of(db, ag)
    problems = validate_for_send(ag, parts, fields)
    if problems:
        raise err(400, "not_ready", problems[0], problems=problems)
    path = original_path(ag)
    path.write_bytes(data)
    now = core.now()
    ag.doc_version, ag.doc_name, ag.original_sha256 = doc.current_version, doc.name, core.sha256_hex(data)
    ag.status, ag.sent_at, ag.updated = "out_for_signature", now, now
    days = (ag.reminder_policy or {}).get("expires_in_days")
    ag.expires_at = now + timedelta(days=int(days)) if days else None
    normalize_orders(ag, parts)
    for p in parts:
        ensure_token(p)
    audit(
        db,
        ag,
        "sent",
        actor=actor,
        email=ag.sender_email,
        ip=meta.get("ip", ""),
        user_agent=meta.get("user_agent", ""),
        data={
            "document_sha256": ag.original_sha256,
            "doc_version": ag.doc_version,
            "routing": ag.routing,
            "participants": [
                {"email": p.email, "role": p.role, "order": p.order, "auth": p.auth_method} for p in parts
            ],
        },
    )
    _notify(
        db,
        ag,
        "esign.sent",
        f'"{ag.name}" was sent for signature',
        f"{len([p for p in parts if p.role != 'cc'])} participant(s).",
    )
    webhook(ag, "sent")
    advance(db, ag, meta)


def current_stage(parts: list[EsignParticipant]) -> int | None:
    pend = [p.order for p in parts if active(p) and p.status in PENDING]
    return min(pend) if pend else None


def start_stage(db: Session, ag: EsignAgreement, stage: int) -> None:
    now = core.now()
    for p in participants_of(db, ag):
        if active(p) and p.order == stage and p.status == "waiting":
            p.status, p.notified_at = "notified", now
            _mail_invite(db, ag, p)
            audit(db, ag, "notified", email=p.email, data={"participant_id": p.id, "role": p.role, "stage": stage})


def advance(db: Session, ag: EsignAgreement, meta: dict) -> None:
    db.flush()
    while True:
        parts = participants_of(db, ag)
        stage = current_stage(parts)
        if stage is None:
            complete(db, ag, meta)
            return
        # Workflow steps with a condition are decided now, from the values earlier steps filled in.
        if skip_conditional_steps(db, ag, parts, stage):
            db.flush()
            continue
        start_stage(db, ag, stage)
        return


# ---- workflow steps ----------------------------------------------------------------------------------


def workflow_run(db: Session, ag: EsignAgreement) -> EsignWorkflowRun | None:
    return db.scalar(select(EsignWorkflowRun).where(EsignWorkflowRun.agreement_id == ag.id))


def condition_met(cond: dict, values: dict[str, str]) -> bool:
    """``{field, op: eq|neq|contains, value}`` against filled-in values (case-insensitive)."""
    have = (values.get(str(cond.get("field") or "")) or "").strip().lower()
    want = str(cond.get("value") or "").strip().lower()
    if have in ("true", "false") and want in ("yes", "on", "checked", "1", "no", "off", "unchecked", "0"):
        want = "true" if want in ("yes", "on", "checked", "1") else "false"
    op = cond.get("op") or "eq"
    if op == "neq":
        return have != want
    if op == "contains":
        return bool(want) and want in have
    return have == want


def field_values(db: Session, ag: EsignAgreement) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in fields_of(db, ag):
        if f.type in epdf.IMAGE_TYPES + ("attachment",):
            continue
        out[f.name] = f.value or ""
    return out


def skip_conditional_steps(db: Session, ag: EsignAgreement, parts: list[EsignParticipant], stage: int) -> bool:
    """Mark this stage's participants whose step condition is not met as skipped. True if any were."""
    run = workflow_run(db, ag)
    if run is None:
        return False
    conds = {s.get("participant_id"): s.get("condition") for s in run.steps or [] if s.get("condition")}
    if not conds:
        return False
    values = field_values(db, ag)
    skipped = False
    for p in parts:
        cond = conds.get(p.id)
        if not cond or not active(p) or p.order != stage or p.status != "waiting":
            continue
        if condition_met(cond, values):
            continue
        p.status = "skipped"
        skipped = True
        audit(
            db,
            ag,
            "step_skipped",
            email=p.email,
            data={
                "participant_id": p.id,
                "role": p.role,
                "stage": stage,
                "note": f"condition {cond.get('field')} {cond.get('op', 'eq')} {cond.get('value', '')!r} not met",
            },
        )
        webhook(ag, "participant.skipped", {"email": p.email, "role": p.role})
    return skipped


def run_post_actions(db: Session, ag: EsignAgreement, attach: list[mailer.Attachment], base: str) -> None:
    """Workflow post-completion actions: copies by email and a completion webhook."""
    run = workflow_run(db, ag)
    if run is None or run.post_actions_done:
        return
    actions = run.post_actions or {}
    run.post_actions_done = True
    for email in actions.get("email_copies") or []:
        if not mailer.is_valid_email(email):
            continue
        _mail_simple(
            db,
            ag,
            email,
            f'Copy: "{ag.name}" was completed',
            [f'"{ag.name}" has been completed by all parties. A copy is attached for your records.']
            if attach
            else [f'"{ag.name}" has been completed by all parties. The file is too large to attach.'],
            kind="copy",
            attachments=attach,
        )
    url = actions.get("webhook_url")
    if url:
        from .. import jobs

        try:
            jobs.validate_callback_url(url)
        except HTTPException:
            audit(db, ag, "post_action_failed", data={"note": "webhook URL is not allowed"})
            url = None
        if url:
            body = json.dumps(
                {
                    "event": "agreement.workflow_completed",
                    "agreement_id": ag.id,
                    "workflow_id": run.workflow_id,
                    "name": ag.name,
                    "document": base,
                    "signed_sha256": ag.signed_sha256,
                    "final_doc_id": ag.final_doc_id,
                    "at": iso(core.now()),
                },
                separators=(",", ":"),
            ).encode()
            secret = jobs.owner_webhook_secret(ag.owner) or jobs.server_webhook_secret() or None
            try:
                _spawn_webhook(url, body, secret)
            except Exception as e:  # noqa: BLE001
                log.warning("workflow webhook not queued: %s", e)
    audit(
        db,
        ag,
        "post_actions",
        data={"note": f"{len(actions.get('email_copies') or [])} copies, webhook {'yes' if url else 'no'}"},
    )


# ---- values / conditions -------------------------------------------------------------------------


def field_active(f: EsignField, by_id: dict[str, EsignField], depth: int = 0) -> bool:
    cond = f.conditional or {}
    if not cond or depth > 10:
        return True
    ref = by_id.get(cond.get("field_id", ""))
    if ref is None:
        return True
    if not field_active(ref, by_id, depth + 1):
        return False
    val = ref.value or ""
    if ref.type == "checkbox":
        val = "true" if val == "true" else "false"
        want = str(cond.get("equals", "")).lower()
        want = "true" if want in ("true", "1", "yes", "on", "checked") else "false"
        return val == want
    return val == str(cond.get("equals", ""))


def files_dir(ag: EsignAgreement):
    d = core.agreement_dir(ag) / "files"
    d.mkdir(parents=True, exist_ok=True)
    return d


def stored_file(ag: EsignAgreement, key: str) -> bytes | None:
    if not core.file_key_ok(key):
        return None
    p = files_dir(ag) / key
    return p.read_bytes() if p.is_file() else None


def flat_fields(db: Session, ag: EsignAgreement) -> list[epdf.FlatField]:
    parts = {p.id: p for p in participants_of(db, ag)}
    fields = fields_of(db, ag)
    by_id = {f.id: f for f in fields}
    out: list[epdf.FlatField] = []
    for f in fields:
        p = parts.get(f.participant_id or "")
        acted = p is not None and p.status in ACTED
        if not field_active(f, by_id):
            continue
        if not acted and not f.read_only:
            continue
        ff = epdf.FlatField(
            type=f.type,
            page=f.page,
            rect=list(f.rect),
            value=f.value or "",
            options=list(f.options or []),
            anchor=bool(f.anchor),
            font_size=f.font_size or 0,
        )
        meta = epdf.value_json(f.value) if f.type in epdf.IMAGE_TYPES + ("attachment",) else {}
        if f.type in epdf.IMAGE_TYPES:
            ff.image = stored_file(ag, meta.get("image", ""))
            ff.value = ""
        elif f.type == "attachment":
            blob = stored_file(ag, meta.get("file", ""))
            if blob is not None:
                ff.attachment = (str(meta.get("name") or "attachment"), blob)
        out.append(ff)
    return out


# ---- completion ----------------------------------------------------------------------------------


def _participant_rows(parts: list[EsignParticipant]) -> list[dict]:
    rows = []
    for p in parts:
        rows.append(
            {
                "role_label": ROLE_LABELS.get(p.role, p.role),
                "name": p.name,
                "email": p.email,
                "auth": AUTH_LABELS.get(p.auth_method, p.auth_method),
                "status": p.status,
                "acted_at": p.signed_at.strftime("%Y-%m-%d %H:%M:%S UTC") if p.signed_at else "-",
                "ip": p.ip or "-",
            }
        )
    return rows


def _event_detail(e) -> str:
    d = e.data or {}
    bits = []
    for k in (
        "role",
        "auth",
        "method",
        "reason",
        "to",
        "from",
        "stage",
        "document_sha256",
        "signed_sha256",
        "seal",
        "fields",
        "note",
    ):
        if k in d and d[k] not in (None, "", []):
            bits.append(f"{k.replace('_', ' ')}: {d[k]}")
    if e.actor:
        bits.insert(0, f"by {e.actor}")
    return "; ".join(str(b) for b in bits)[:400]


def build_report(db: Session, ag: EsignAgreement) -> bytes:
    parts = participants_of(db, ag)
    entries = core.audit_entries(db, ag.id)
    info = {
        "name": ag.name,
        "id": ag.id,
        "status": ag.status.replace("_", " "),
        "sender": f"{ag.sender_name} <{ag.sender_email}>" if ag.sender_email else (ag.sender_name or ag.owner),
        "document": ag.doc_name,
        "pages": len(ag.page_sizes or []),
        "created": epdf._utc(ag.created),
        "sent": epdf._utc(ag.sent_at),
        "completed": epdf._utc(ag.completed_at),
        "routing": ag.routing,
        "original_sha256": ag.original_sha256,
        "signed_sha256": ag.signed_sha256 or "-",
        "seal": ag.seal_status or "-",
        "chain_head": ag.chain_head,
    }
    events = [
        {
            "at": epdf._utc(e.at),
            "event": e.event.replace("_", " "),
            "detail": _event_detail(e),
            "email": e.email or "",
            "ip": e.ip or "",
            "user_agent": (e.user_agent or "")[:120],
        }
        for e in entries
    ]
    return epdf.audit_report(info, _participant_rows(parts), events)


def complete(db: Session, ag: EsignAgreement, meta: dict) -> None:
    from ..tools.library import service

    original = original_path(ag).read_bytes()
    flat = epdf.flatten(original, flat_fields(db, ag), title=ag.name, subject=f"Agreement {ag.id}")
    sealed, note = epdf.seal(db, flat, f"{ag.id}.pdf")
    signed = sealed or flat
    now = core.now()
    ag.status, ag.completed_at, ag.updated = "completed", now, now
    ag.signed_sha256, ag.seal_status = core.sha256_hex(signed), note
    audit(
        db,
        ag,
        "completed",
        data={"document_sha256": ag.original_sha256, "signed_sha256": ag.signed_sha256, "seal": note},
    )
    report = build_report(db, ag)
    combined = epdf.combine(flat, report)
    sealed_combined, _ = epdf.seal(db, combined, f"{ag.id}-combined.pdf") if sealed else (None, "")
    combined = sealed_combined or combined
    output_path(ag, "signed").write_bytes(signed)
    output_path(ag, "audit").write_bytes(report)
    output_path(ag, "combined").write_bytes(combined)
    base = re.sub(r"\.pdf$", "", ag.doc_name or ag.name, flags=re.I)[:200] or "Agreement"
    try:
        d1 = service.import_bytes(
            db,
            ag.owner,
            signed,
            f"{base} - signed.pdf",
            "application/pdf",
            source="esign",
            note=f"Signed agreement {ag.id}",
            tags=["e-sign"],
        )
        ag.final_doc_id = d1.id
        d2 = service.import_bytes(
            db,
            ag.owner,
            report,
            f"{base} - audit report.pdf",
            "application/pdf",
            source="esign",
            note=f"Audit report for agreement {ag.id}",
            tags=["e-sign"],
        )
        ag.audit_doc_id = d2.id
    except HTTPException as e:
        detail = e.detail.get("message") if isinstance(e.detail, dict) else e.detail
        audit(db, ag, "library_save_failed", data={"note": str(detail)[:300]})
    # deliver the result
    big = len(combined) > esign_settings.email_attachment_max_mb * 1024 * 1024
    attach = [] if big else [mailer.Attachment(f"{base} - signed.pdf", combined)]
    recipients = [p for p in participants_of(db, ag) if p.status in ACTED or p.role == "cc"]
    seen: set[str] = set()
    for p in recipients:
        if p.email in seen:
            continue
        seen.add(p.email)
        link = sign_link(p) if ag.allow_download else ""
        lines = [f'"{ag.name}" has been completed by all parties.']
        lines.append(
            "The signed document and its audit report are attached."
            if attach
            else "The signed document is too large to attach; download it with the link below."
        )
        _mail_simple(
            db,
            ag,
            p.email,
            f'Completed: "{ag.name}"',
            lines,
            kind="completed",
            link=link,
            button="Download the signed document",
            attachments=attach,
        )
    if ag.sender_email and ag.sender_email not in seen:
        _mail_simple(
            db,
            ag,
            ag.sender_email,
            f'Completed: "{ag.name}"',
            [f'Everyone has finished "{ag.name}". The signed copy is in your library.'],
            kind="completed",
            link=settings.public_url.rstrip("/") + app_link(ag),
            button="View agreement",
            attachments=attach,
        )
    _notify(
        db, ag, "esign.completed", f'"{ag.name}" is complete', "The signed PDF and audit report are in your library."
    )
    webhook(ag, "completed", {"signed_sha256": ag.signed_sha256, "final_doc_id": ag.final_doc_id})
    run_post_actions(db, ag, attach, base)


# ---- recipient actions ---------------------------------------------------------------------------


def record_action(db: Session, ag: EsignAgreement, p: EsignParticipant, meta: dict) -> None:
    status, event = ROLE_RESULT.get(p.role, ("signed", "signed"))
    now = core.now()
    p.status, p.signed_at = status, now
    p.ip, p.user_agent = meta.get("ip", "")[:64], meta.get("user_agent", "")[:400]
    # The verified session lives until it expires: it can no longer act (require_actionable), but it
    # unlocks the signed download on the done screen without a second verification.
    filled = [f.name for f in fields_of(db, ag) if f.participant_id == p.id and f.value]
    audit(
        db,
        ag,
        event,
        actor=p.name,
        email=p.email,
        ip=p.ip,
        user_agent=p.user_agent,
        data={"participant_id": p.id, "role": p.role, "auth": p.auth_method, "fields": len(filled)},
    )
    _notify(db, ag, f"esign.{event}", f'{p.name or p.email} {event} "{ag.name}"')
    webhook(ag, f"participant.{event}", {"email": p.email, "name": p.name, "role": p.role})
    ag.updated = now
    advance(db, ag, meta)


def _end(
    db: Session, ag: EsignAgreement, status: str, reason: str, *, subject: str, line: str, skip: str | None = None
) -> None:
    now = core.now()
    ag.status, ag.ended_reason, ag.updated = status, reason[:2000], now
    for p in participants_of(db, ag):
        if p.id == skip or p.status == "delegated" or p.role == "cc":
            continue
        if p.status in ("notified", "viewed") or p.status in ACTED:
            _mail_simple(db, ag, p.email, subject, [line] + ([f"Reason: {reason}"] if reason else []), kind=status)


def decline(db: Session, ag: EsignAgreement, p: EsignParticipant, reason: str, meta: dict) -> None:
    p.status, p.decline_reason = "declined", reason[:2000]
    p.ip, p.user_agent, p.signed_at = meta.get("ip", "")[:64], meta.get("user_agent", "")[:400], core.now()
    audit(
        db,
        ag,
        "declined",
        actor=p.name,
        email=p.email,
        ip=p.ip,
        user_agent=p.user_agent,
        data={"participant_id": p.id, "reason": reason[:500]},
    )
    _end(
        db,
        ag,
        "declined",
        reason,
        subject=f'Declined: "{ag.name}"',
        line=f'{display(p)} declined "{ag.name}". The agreement has stopped.',
        skip=p.id,
    )
    if ag.sender_email:
        _mail_simple(
            db,
            ag,
            ag.sender_email,
            f'Declined: "{ag.name}"',
            [f'{display(p)} declined "{ag.name}".'] + ([f"Reason: {reason}"] if reason else []),
            kind="declined",
            link=settings.public_url.rstrip("/") + app_link(ag),
            button="View agreement",
        )
    _notify(db, ag, "esign.declined", f'{p.name or p.email} declined "{ag.name}"', reason)
    webhook(ag, "declined", {"email": p.email, "name": p.name, "reason": reason})


def cancel(db: Session, ag: EsignAgreement, reason: str, *, actor: str, meta: dict) -> None:
    if ag.status != "out_for_signature":
        raise err(409, "not_active", "Only agreements that are out for signature can be cancelled.")
    audit(
        db,
        ag,
        "cancelled",
        actor=actor,
        email=ag.sender_email,
        ip=meta.get("ip", ""),
        user_agent=meta.get("user_agent", ""),
        data={"reason": reason[:500]},
    )
    _end(
        db,
        ag,
        "cancelled",
        reason,
        subject=f'Cancelled: "{ag.name}"',
        line=f'{_sender(ag)} cancelled "{ag.name}". You do not need to do anything.',
    )
    _notify(db, ag, "esign.cancelled", f'"{ag.name}" was cancelled', reason)
    webhook(ag, "cancelled", {"reason": reason})


def expire(db: Session, ag: EsignAgreement) -> None:
    audit(db, ag, "expired", data={"expires_at": iso(ag.expires_at)})
    _end(
        db,
        ag,
        "expired",
        "",
        subject=f'Expired: "{ag.name}"',
        line=f'"{ag.name}" expired before everyone finished. Contact {_sender(ag)} if you still need to sign.',
    )
    _notify(db, ag, "esign.expired", f'"{ag.name}" expired', "It expired before every participant finished.")
    webhook(ag, "expired")


def delegate(
    db: Session, ag: EsignAgreement, p: EsignParticipant, email: str, name: str, reason: str, meta: dict
) -> EsignParticipant:
    if not (ag.allow_delegation or p.role == "delegator") or not p.can_delegate:
        raise err(403, "delegation_not_allowed", "The sender does not allow this document to be forwarded.")
    if email == p.email:
        raise err(400, "same_person", "You cannot delegate to yourself.")
    parts = participants_of(db, ag)
    if any(x.email == email and active(x) and x.status in PENDING for x in parts):
        raise err(400, "already_participant", "That person is already waiting to act on this agreement.")
    new = EsignParticipant(
        id=core.new_id(),
        agreement_id=ag.id,
        order=p.order,
        position=p.position,
        label=p.label,
        role="signer" if p.role == "delegator" else p.role,
        email=email,
        name=name,
        auth_method="email_otp" if p.auth_method in ("access_code", "sms_otp", "account") else p.auth_method,
        status="notified",
        notified_at=core.now(),
        private_message=p.private_message,
        delegated_from_id=p.id,
        can_delegate=False,
    )
    db.add(new)
    db.flush()
    for f in fields_of(db, ag):
        if f.participant_id == p.id:
            f.participant_id = new.id
            if f.type in ("full_name", "email"):
                f.value = ""
    p.status, p.delegated_to_id = "delegated", new.id
    p.session_hash, p.session_expires = "", None
    p.ip, p.user_agent = meta.get("ip", "")[:64], meta.get("user_agent", "")[:400]
    audit(
        db,
        ag,
        "delegated",
        actor=p.name,
        email=p.email,
        ip=p.ip,
        user_agent=p.user_agent,
        data={"participant_id": p.id, "to": email, "reason": reason[:500]},
    )
    _mail_invite(db, ag, new, note=f"{display(p)} forwarded this to you." + (f" Reason: {reason}" if reason else ""))
    audit(db, ag, "notified", email=new.email, data={"participant_id": new.id, "role": new.role, "stage": new.order})
    _notify(db, ag, "esign.delegated", f'{p.name or p.email} delegated "{ag.name}" to {email}', reason)
    webhook(ag, "participant.delegated", {"from": p.email, "to": email})
    return new


def replace_participant(
    db: Session, ag: EsignAgreement, pid: str, email: str, name: str, reason: str, *, actor: str, meta: dict
) -> EsignParticipant:
    if ag.status != "out_for_signature":
        raise err(409, "not_active", "Participants can only be replaced while the agreement is out for signature.")
    p = db.get(EsignParticipant, valid_uuid(pid) or "")
    if p is None or p.agreement_id != ag.id:
        raise err(404, "participant_not_found", "Participant not found.")
    if p.status not in PENDING:
        raise err(409, "already_acted", "This participant has already acted and cannot be replaced.")
    old = p.email
    p.email, p.name = email, name or ""
    p.otp_hash, p.otp_expires, p.otp_attempts, p.auth_failures, p.consent_at, p.viewed_at = "", None, 0, 0, None, None
    if p.auth_method in ("access_code", "sms_otp"):
        p.auth_method, p.access_code_hash = "email_otp", ""
    rotate_token(p)
    for f in fields_of(db, ag):
        if f.participant_id == p.id and f.type in epdf.IMAGE_TYPES + ("attachment", "full_name", "email"):
            f.value, f.filled_at = "", None
    audit(
        db,
        ag,
        "participant_replaced",
        actor=actor,
        email=ag.sender_email,
        ip=meta.get("ip", ""),
        user_agent=meta.get("user_agent", ""),
        data={"participant_id": p.id, "from": old, "to": email, "reason": reason[:500]},
    )
    if p.status in ("notified", "viewed", "bounced"):
        p.status, p.notified_at = "notified", core.now()
        _mail_invite(db, ag, p)
        audit(db, ag, "notified", email=p.email, data={"participant_id": p.id, "role": p.role, "stage": p.order})
    return p


def remind(
    db: Session,
    ag: EsignAgreement,
    *,
    ids: list[str] | None = None,
    note: str = "",
    actor: str = "",
    automatic: bool = False,
) -> int:
    if ag.status != "out_for_signature":
        raise err(409, "not_active", "Only agreements that are out for signature can be reminded.")
    now = core.now()
    n = 0
    for p in participants_of(db, ag):
        if not active(p) or p.status not in ("notified", "viewed"):
            continue
        if ids is not None and p.id not in ids:
            continue
        if not automatic and p.last_reminded_at and now - p.last_reminded_at < timedelta(minutes=5):
            continue
        _mail_invite(db, ag, p, reminder=True, note=note)
        p.last_reminded_at = now
        audit(
            db,
            ag,
            "reminder_sent",
            actor=actor or ("automatic" if automatic else ""),
            email=p.email,
            data={"participant_id": p.id, "automatic": automatic},
        )
        n += 1
    if n:
        ag.last_reminder_at = now
    return n


# ---- maintenance (expiry + scheduled reminders) ----------------------------------------------------


def sweep(db: Session, owner: str | None = None) -> dict:
    from ..models.esign import EsignVerification

    now = core.now()
    q = select(EsignAgreement).where(EsignAgreement.status == "out_for_signature")
    if owner is not None:
        q = q.where(EsignAgreement.owner == owner)
    expired = reminded = 0
    for ag in db.scalars(q).all():
        if ag.expires_at and now >= ag.expires_at:
            expire(db, ag)
            expired += 1
            continue
        pol = ag.reminder_policy or {}
        every = int(pol.get("every_days") or 0)
        if every <= 0:
            continue
        until = pol.get("until")
        if until:
            try:
                from datetime import datetime as _dt

                if now > _dt.fromisoformat(str(until).replace("Z", "")):
                    continue
            except ValueError:
                pass
        base = ag.last_reminder_at or ag.sent_at or now
        if now - base >= timedelta(days=every):
            if remind(db, ag, automatic=True):
                reminded += 1
            else:
                ag.last_reminder_at = now
    db.query(EsignVerification).filter(EsignVerification.expires < now - timedelta(days=1)).delete(
        synchronize_session=False
    )
    return {"expired": expired, "reminded": reminded}


_sweep_lock = threading.Lock()


def run_sweep() -> dict:
    from ..db import session_scope

    if not _sweep_lock.acquire(blocking=False):
        return {"expired": 0, "reminded": 0, "skipped": True}
    try:
        with session_scope() as s:
            res = sweep(s)
            flush_mail(s)
            return res
    finally:
        _sweep_lock.release()


# ---- SMS ----------------------------------------------------------------------------------------

_sms_transport = None  # tests inject an httpx.MockTransport


def send_sms(to: str, text: str) -> bool:
    import hashlib
    import hmac

    import httpx

    url = sms_settings.webhook_url
    if not url:
        return False
    body = json.dumps({"to": to, "text": text}).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "FolioPDF-Esign/1.0"}
    if sms_settings.webhook_secret:
        headers["X-Folio-Signature"] = (
            "sha256=" + hmac.new(sms_settings.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        )
    try:
        with httpx.Client(transport=_sms_transport, timeout=10, follow_redirects=False, trust_env=False) as c:
            r = c.post(url, content=body, headers=headers)
        return 200 <= r.status_code < 300
    except httpx.HTTPError as e:
        log.warning("SMS webhook failed: %s", e)
        return False
