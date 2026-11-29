"""Sender routes: compose, send and track agreements (``/api/esign/agreements/...``)."""

from __future__ import annotations

import re
from typing import Any

from fastapi import Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..auth import Principal, get_principal
from ..config import settings
from ..db import get_db, iso
from ..models.esign import EsignAgreement, EsignField, EsignParticipant
from . import core, flow
from . import pdf as epdf
from .api import router  # noqa: E402 - shared router (see api.py)
from .core import audit, err, esign_owner, esign_settings, serialised, sms_settings
from .schemas import AgreementIn, AgreementPatch, DetectIn, FieldIn, ParticipantIn, ReasonIn, RemindIn, ReplaceIn

STATUS_GROUPS = {
    "ended": ("cancelled", "expired", "declined"),
    "active": ("out_for_signature",),
}


def sender_identity(principal: Principal) -> tuple[str, str]:
    if principal.user is not None:
        email = principal.email or principal.user.email or ""
        return (principal.user.name or email or "AM PDF Editor user"), email
    return esign_settings.sender_name or "AM PDF Editor", esign_settings.sender_email or ""


def actor_of(principal: Principal) -> str:
    name, email = sender_identity(principal)
    return name or email


# ---- serialisation --------------------------------------------------------------------------------


def participant_out(p: EsignParticipant, current: int | None) -> dict[str, Any]:
    return {
        "id": p.id,
        "order": p.order,
        "position": p.position,
        "label": p.label,
        "role": p.role,
        "role_label": flow.ROLE_LABELS.get(p.role, p.role),
        "email": p.email,
        "name": p.name,
        "auth_method": p.auth_method,
        "phone": p.phone,
        "status": p.status,
        "private_message": p.private_message,
        "can_delegate": p.can_delegate,
        "notified_at": iso(p.notified_at),
        "viewed_at": iso(p.viewed_at),
        "signed_at": iso(p.signed_at),
        "last_reminded_at": iso(p.last_reminded_at),
        "ip": p.ip,
        "decline_reason": p.decline_reason,
        "delegated_to_id": p.delegated_to_id,
        "delegated_from_id": p.delegated_from_id,
        "current": current is not None and flow.active(p) and p.order == current and p.status in flow.PENDING,
    }


def field_out(ag: EsignAgreement, f: EsignField) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": f.id,
        "participant_id": f.participant_id,
        "type": f.type,
        "name": f.name,
        "label": f.label,
        "page": f.page,
        "rect": f.rect,
        "required": f.required,
        "read_only": f.read_only,
        "options": f.options or [],
        "validation": f.validation or {},
        "conditional": f.conditional or {},
        "font_size": f.font_size or 0,
        "anchor": f.anchor,
        "filled_at": iso(f.filled_at),
        "value": None,
    }
    if f.type in epdf.IMAGE_TYPES:
        meta = epdf.value_json(f.value)
        if meta.get("image"):
            out["value"] = {
                "method": meta.get("method"),
                "text": meta.get("text"),
                "image_url": f"/api/esign/agreements/{ag.id}/fields/{f.id}/image",
            }
    elif f.type == "attachment":
        meta = epdf.value_json(f.value)
        out["value"] = {"name": meta.get("name"), "size": meta.get("size")} if meta.get("file") else None
    else:
        out["value"] = f.value or ""
    return out


def agreement_summary(db: Session, ag: EsignAgreement) -> dict[str, Any]:
    parts = flow.participants_of(db, ag)
    current = flow.current_stage(parts) if ag.status == "out_for_signature" else None
    acting = [p for p in parts if flow.active(p)]
    return {
        "id": ag.id,
        "name": ag.name,
        "status": ag.status,
        "message": ag.message,
        "doc_id": ag.doc_id,
        "doc_name": ag.doc_name,
        "doc_version": ag.doc_version,
        "routing": ag.routing,
        "created": iso(ag.created),
        "updated": iso(ag.updated),
        "sent_at": iso(ag.sent_at),
        "completed_at": iso(ag.completed_at),
        "expires_at": iso(ag.expires_at),
        "reminder_policy": ag.reminder_policy or {},
        "ended_reason": ag.ended_reason,
        "final_doc_id": ag.final_doc_id,
        "audit_doc_id": ag.audit_doc_id,
        "template_id": ag.template_id,
        "bulk_parent_id": ag.bulk_parent_id,
        "webform_id": ag.webform_id,
        "locale": ag.locale,
        "allow_delegation": ag.allow_delegation,
        "allow_download": ag.allow_download,
        "page_count": len(ag.page_sizes or []),
        "pages": ag.page_sizes or [],
        "sender_name": ag.sender_name,
        "sender_email": ag.sender_email,
        "callback_url": ag.callback_url,
        "participants": [participant_out(p, current) for p in parts],
        "progress": {"done": len([p for p in acting if p.status in flow.ACTED]), "total": len(acting)},
        "waiting_on": [
            p.name or p.email
            for p in parts
            if current is not None and flow.active(p) and p.order == current and p.status in flow.PENDING
        ],
    }


def agreement_detail(db: Session, ag: EsignAgreement) -> dict[str, Any]:
    out = agreement_summary(db, ag)
    out["fields"] = [field_out(ag, f) for f in flow.fields_of(db, ag)]
    out["audit"] = [core.audit_out(e) for e in core.audit_entries(db, ag.id)]
    out["audit_chain"] = core.verify_chain(db, ag)
    out["original_sha256"] = ag.original_sha256
    out["signed_sha256"] = ag.signed_sha256
    out["seal_status"] = ag.seal_status
    out["downloads"] = ["original"] + (["signed", "audit", "combined"] if ag.status == "completed" else [])
    return out


# ---- config / dashboard -----------------------------------------------------------------------------


@router.get("/config")
def config(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    methods = ["email", "access_code", "email_otp"]
    if sms_settings.webhook_url:
        methods.append("sms_otp")
    if settings.accounts_enabled:
        methods.append("account")
    usage = None
    if principal.user is not None or not settings.accounts_enabled:
        owner = core.owner_of(principal)
        from .. import plans

        tier = principal.tier
        limit = (
            None
            if not settings.billing_enabled or plans.tier_at_least(tier, "pro")
            else (esign_settings.plus_monthly_limit if tier == "plus" else 0)
        )
        usage = {"sent_this_month": flow.monthly_sent(db, owner), "monthly_limit": limit, "tier": tier}
    return {
        "auth_methods": methods,
        "unavailable_auth_methods": {"kba": "Knowledge-based authentication is not available."},
        "roles": [{"id": r, "label": flow.ROLE_LABELS[r]} for r in flow.ROLES],
        "field_types": list(epdf.FIELD_TYPES),
        "consent_text": core.consent_text(),
        "seal_configured": bool(esign_settings.seal_id),
        "accounts_enabled": settings.accounts_enabled,
        "usage": usage,
        "bulk_cap": {"pro": esign_settings.bulk_cap_pro, "max": esign_settings.bulk_cap_max},
    }


@router.get("/agreements")
def list_agreements(
    status: str | None = Query(None, max_length=32),
    q: str | None = Query(None, max_length=200),
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(25, ge=1, le=100),
    bulk_id: str | None = Query(None, max_length=36),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    query = select(EsignAgreement).where(EsignAgreement.owner == owner)
    if status:
        statuses = STATUS_GROUPS.get(status, (status,))
        query = query.where(EsignAgreement.status.in_(statuses))
    if bulk_id:
        query = query.where(EsignAgreement.bulk_parent_id == bulk_id)
    if q and q.strip():
        like = "%" + q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        sub = select(EsignParticipant.agreement_id).where(
            or_(
                func.lower(EsignParticipant.email).like(like, escape="\\"),
                func.lower(EsignParticipant.name).like(like, escape="\\"),
            )
        )
        query = query.where(
            or_(
                func.lower(EsignAgreement.name).like(like, escape="\\"),
                func.lower(EsignAgreement.doc_name).like(like, escape="\\"),
                EsignAgreement.id.in_(sub),
            )
        )
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(
        query.order_by(EsignAgreement.updated.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    counts = dict(
        db.execute(
            select(EsignAgreement.status, func.count())
            .where(EsignAgreement.owner == owner)
            .group_by(EsignAgreement.status)
        ).all()
    )
    return {
        "items": [agreement_summary(db, a) for a in rows],
        "total": int(total),
        "page": page,
        "page_size": page_size,
        "counts": {k: int(v) for k, v in counts.items()},
    }


@router.get("/inbox")
def inbox(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Agreements waiting for the signed-in user (matched by their verified account email)."""
    email = (principal.email or "").strip().lower()
    if principal.user is None or not email:
        return {"items": [], "email": None}
    rows = db.execute(
        select(EsignParticipant, EsignAgreement)
        .join(EsignAgreement, EsignAgreement.id == EsignParticipant.agreement_id)
        .where(
            func.lower(EsignParticipant.email) == email,
            EsignParticipant.status.in_(("notified", "viewed")),
            EsignAgreement.status == "out_for_signature",
        )
        .order_by(EsignAgreement.sent_at.desc())
        .limit(200)
    ).all()
    items = [
        {
            "agreement_id": a.id,
            "name": a.name,
            "sender_name": a.sender_name,
            "sender_email": a.sender_email,
            "sent_at": iso(a.sent_at),
            "expires_at": iso(a.expires_at),
            "role": p.role,
            "status": p.status,
            "sign_path": "/sign/" + flow.ensure_token(p),
        }
        for p, a in rows
    ]
    return {"items": items, "email": email}


# ---- create / edit ---------------------------------------------------------------------------------


@router.post("/agreements")
def create(
    body: AgreementIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    name, email = sender_identity(principal)
    ag = flow.create_agreement(db, owner, body, sender_name=name, sender_email=email, tier=principal.tier)
    if body.send:
        with flow.quota_guard(owner, principal.tier):
            flow.enforce_send_quota(db, owner, principal.tier)
            flow.send(db, ag, actor=actor_of(principal), meta=core.request_meta(request))
            mails = flow.flush_mail(db)
    else:
        mails = flow.flush_mail(db)
    return {**agreement_detail(db, ag), "emails": mails}


@router.get("/agreements/{agreement_id}")
def get_one(agreement_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    return agreement_detail(db, flow.get_agreement(db, owner, agreement_id))


def _draft(db: Session, owner: str, agreement_id: str) -> EsignAgreement:
    ag = flow.get_agreement(db, owner, agreement_id)
    if ag.status != "draft":
        raise err(409, "not_draft", "Only drafts can be edited.")
    return ag


@router.put("/agreements/{agreement_id}")
@serialised
def update(
    agreement_id: str,
    body: AgreementPatch,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    ag = _draft(db, owner, agreement_id)
    if body.doc_id or body.file_id:
        ag.doc_id = flow.resolve_document(db, owner, body.doc_id, body.file_id, principal.tier)
        data, doc = flow.library_pdf_bytes(db, owner, ag.doc_id)
        ag.doc_name, ag.page_sizes = doc.name, epdf.page_sizes(data)
    merged = AgreementIn(
        name=body.name or ag.name,
        message=ag.message if body.message is None else body.message,
        routing=body.routing or ag.routing,
        expires_in_days=body.expires_in_days
        if "expires_in_days" in body.model_fields_set
        else (ag.reminder_policy or {}).get("expires_in_days"),
        reminders=body.reminders
        if "reminders" in body.model_fields_set
        else (
            {
                "every_days": (ag.reminder_policy or {}).get("every_days") or 0,
                "until": (ag.reminder_policy or {}).get("until"),
            }
        ),
        locale=body.locale or ag.locale,
        allow_delegation=ag.allow_delegation if body.allow_delegation is None else body.allow_delegation,
        allow_download=ag.allow_download if body.allow_download is None else body.allow_download,
        callback_url=body.callback_url if "callback_url" in body.model_fields_set else (ag.callback_url or None),
        callback_secret=body.callback_secret
        if "callback_secret" in body.model_fields_set
        else (ag.callback_secret or None),
    )
    flow.apply_settings(ag, merged)
    if body.participants is not None or body.fields is not None:
        participants = body.participants
        fields = body.fields
        if participants is None:
            participants = _current_participants(db, ag)
        if fields is None:
            fields = _current_fields(db, ag)
        flow.replace_parts(db, ag, participants, fields)
    ag.updated = core.now()
    db.commit()
    return agreement_detail(db, ag)


def _current_participants(db: Session, ag: EsignAgreement) -> list[ParticipantIn]:
    rows = flow.participants_of(db, ag)
    if any(p.auth_method == "access_code" for p in rows):
        raise err(400, "participants_required", "Send the participants again (access codes are not stored readable).")
    return [
        ParticipantIn(
            key=p.id,
            email=p.email,
            name=p.name,
            role=p.role,
            order=p.order,
            auth_method=p.auth_method,
            phone=p.phone or None,
            private_message=p.private_message,
            label=p.label,
            can_delegate=p.can_delegate,
        )
        for p in rows
    ]


def _current_fields(db: Session, ag: EsignAgreement) -> list[FieldIn]:
    return [
        FieldIn(
            key=f.id,
            participant=f.participant_id or 0,
            type=f.type,
            name=f.name,
            label=f.label,
            page=f.page,
            rect=f.rect,
            required=f.required,
            read_only=f.read_only,
            options=f.options or [],
            validation=f.validation or {},
            font_size=f.font_size or 0,
            value=f.value or "",
            anchor=f.anchor,
            conditional={"field": f.conditional["field_id"], "equals": f.conditional.get("equals", "")}
            if f.conditional
            else None,
        )
        for f in flow.fields_of(db, ag)
    ]


@router.delete("/agreements/{agreement_id}")
@serialised
def delete_draft(agreement_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    ag = _draft(db, owner, agreement_id)
    import shutil

    db.query(EsignField).filter(EsignField.agreement_id == ag.id).delete(synchronize_session=False)
    db.query(EsignParticipant).filter(EsignParticipant.agreement_id == ag.id).delete(synchronize_session=False)
    from ..models.esign import EsignAuditEntry

    db.query(EsignAuditEntry).filter(EsignAuditEntry.agreement_id == ag.id).delete(synchronize_session=False)
    path = core.agreement_dir(ag)
    db.delete(ag)
    db.commit()
    shutil.rmtree(path, ignore_errors=True)
    return {"deleted": True}


# ---- lifecycle -------------------------------------------------------------------------------------


@router.post("/agreements/{agreement_id}/send")
@serialised
def send(
    agreement_id: str,
    request: Request,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    ag = _draft(db, owner, agreement_id)
    with flow.quota_guard(owner, principal.tier):
        flow.enforce_send_quota(db, owner, principal.tier)
        name, email = sender_identity(principal)
        ag.sender_name, ag.sender_email = name[:200], email[:320]
        flow.send(db, ag, actor=actor_of(principal), meta=core.request_meta(request))
        mails = flow.flush_mail(db)
    return {**agreement_detail(db, ag), "emails": mails}


@router.post("/agreements/{agreement_id}/detect-fields")
def detect_fields(agreement_id: str, body: DetectIn, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    ag = flow.get_agreement(db, owner, agreement_id)
    data, _doc = (
        flow.library_pdf_bytes(db, owner, ag.doc_id or "")
        if ag.status == "draft"
        else (flow.original_path(ag).read_bytes(), None)
    )
    proposals = epdf.detect(data)
    if body.apply:
        if ag.status != "draft":
            raise err(409, "not_draft", "Only drafts can be edited.")
        parts = flow.participants_of(db, ag)
        if not parts:
            raise err(400, "participants_required", "Add participants before placing fields.")
        existing = [] if body.replace else _current_fields(db, ag)
        extra = [
            FieldIn(
                participant=min(p["participant"], len(parts) - 1),
                type=p["type"],
                page=p["page"],
                rect=p["rect"],
                required=p["type"] != "checkbox",
                anchor=bool(p.get("anchor")),
                label=p.get("label", "")[:200],
            )
            for p in proposals
        ]
        flow.replace_parts(db, ag, _current_participants(db, ag), [*existing, *extra])
        db.commit()
        return {"proposals": proposals, "applied": len(extra), "agreement": agreement_detail(db, ag)}
    return {"proposals": proposals, "applied": 0}


@router.post("/agreements/{agreement_id}/remind")
@serialised
def remind(
    agreement_id: str,
    body: RemindIn,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    ag = flow.get_agreement(db, owner, agreement_id)
    n = flow.remind(db, ag, ids=body.participant_ids, note=core_clean(body.message), actor=actor_of(principal))
    mails = flow.flush_mail(db)
    return {"reminded": n, "emails": mails}


def core_clean(v: str) -> str:
    from .schemas import clean_text

    return clean_text(v, 2000)


@router.post("/agreements/{agreement_id}/cancel")
@serialised
def cancel(
    agreement_id: str,
    body: ReasonIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    ag = flow.get_agreement(db, owner, agreement_id)
    flow.cancel(db, ag, core_clean(body.reason), actor=actor_of(principal), meta=core.request_meta(request))
    flow.flush_mail(db)
    return agreement_detail(db, ag)


@router.post("/agreements/{agreement_id}/replace-participant")
@serialised
def replace_participant(
    agreement_id: str,
    body: ReplaceIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    ag = flow.get_agreement(db, owner, agreement_id)
    flow.replace_participant(
        db,
        ag,
        body.participant_id,
        body.email,
        core_clean(body.name)[:200],
        core_clean(body.reason),
        actor=actor_of(principal),
        meta=core.request_meta(request),
    )
    mails = flow.flush_mail(db)
    return {**agreement_detail(db, ag), "emails": mails}


@router.get("/agreements/{agreement_id}/audit/verify")
def verify_audit(agreement_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    return core.verify_chain(db, flow.get_agreement(db, owner, agreement_id))


# ---- files -----------------------------------------------------------------------------------------


@router.get("/agreements/{agreement_id}/pages/{page}")
def page_image(
    agreement_id: str,
    page: int,
    scale: float = Query(1.5, ge=0.2, le=3),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    ag = flow.get_agreement(db, owner, agreement_id)
    if ag.status == "draft":
        from ..tools.library import service

        path = service.document_path(service.get_document(db, owner, ag.doc_id or ""))
    else:
        path = flow.original_path(ag)
    try:
        png = epdf.render_page(path, page, scale)
    except IndexError as e:
        raise err(404, "no_page", "No such page.") from e
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


@router.get("/agreements/{agreement_id}/fields/{field_id}/image")
def sender_field_image(
    agreement_id: str, field_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)
):
    ag = flow.get_agreement(db, owner, agreement_id)
    f = db.get(EsignField, field_id)
    if f is None or f.agreement_id != ag.id:
        raise err(404, "not_found", "Field not found.")
    data = flow.stored_file(ag, epdf.value_json(f.value).get("image", ""))
    if data is None:
        raise err(404, "not_found", "No image.")
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get("/agreements/{agreement_id}/download")
def download(
    agreement_id: str,
    which: str = Query("combined", pattern="^(original|signed|audit|combined)$"),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    ag = flow.get_agreement(db, owner, agreement_id)
    if which == "original":
        if ag.status == "draft":
            data, _doc = flow.library_pdf_bytes(db, owner, ag.doc_id or "")
        else:
            data = flow.original_path(ag).read_bytes()
    else:
        if ag.status != "completed":
            raise err(409, "not_completed", "The signed document is available once everyone has finished.")
        path = flow.output_path(ag, which)
        if not path.is_file():
            raise err(404, "not_found", "The document is not available.")
        data = path.read_bytes()
    from ..storage import sanitize_filename

    base = sanitize_filename(re.sub(r"\.pdf$", "", ag.doc_name or ag.name, flags=re.I), "agreement")
    suffix = {"original": "original", "signed": "signed", "audit": "audit report", "combined": "signed with audit"}
    return Response(
        data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{base} - {suffix[which]}.pdf"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---- maintenance -------------------------------------------------------------------------------------


@router.post("/maintenance/run")
def maintenance(owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    """Run the reminder / expiry sweep now for your own agreements (the server also runs it periodically)."""
    res = flow.sweep(db, owner)
    flow.flush_mail(db)
    return res


__all__ = ["router", "agreement_detail", "agreement_summary", "sender_identity", "actor_of", "audit"]
