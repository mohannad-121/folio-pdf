"""Templates, bulk send and web forms (``/api/esign/templates``, ``/bulk``, ``/webforms``, public ``/form``)."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import re
import secrets
from datetime import timedelta
from typing import Any

from fastapi import Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import mailer, plans
from ..auth import Principal, effective_tier, get_principal
from ..config import settings
from ..db import User, get_db, iso, valid_uuid
from ..models.esign import (
    EsignAgreement,
    EsignBranding,
    EsignBulkSend,
    EsignTemplate,
    EsignVerification,
    EsignWebForm,
    EsignWorkflow,
    EsignWorkflowRun,
)
from . import core, flow
from . import pdf as epdf
from .api import router  # noqa: E402 - shared router (see api.py)
from .core import err, esign_owner, esign_settings
from .schemas import (
    AgreementIn,
    BrandingIn,
    BulkIn,
    FieldIn,
    FormStartIn,
    FormVerifyIn,
    FromAgreementIn,
    ParticipantIn,
    SlotIn,
    TemplateIn,
    TemplateParticipant,
    TemplatePatch,
    TemplateUseIn,
    WebFormIn,
    WebFormPatch,
    WorkflowIn,
    WorkflowStartIn,
    WorkflowStep,
    clean_text,
)
from .sender import actor_of, agreement_detail, agreement_summary, sender_identity

# ---- templates ---------------------------------------------------------------------------------------


def _get_template(db: Session, owner: str, template_id: str) -> EsignTemplate:
    tid = valid_uuid(template_id)
    t = db.get(EsignTemplate, tid) if tid else None
    if t is None or t.owner != owner:
        raise err(404, "not_found", "Template not found.")
    return t


def _normalize_fields(fields: list[FieldIn], n_participants: int, page_count: int) -> list[dict]:
    names: dict[str, int] = {}
    out: list[dict] = []
    for i, f in enumerate(fields):
        idx = (
            f.participant
            if isinstance(f.participant, int)
            else (int(f.participant) if str(f.participant).isdigit() else -1)
        )
        if not (0 <= idx < n_participants):
            raise err(400, "bad_field_participant", f"Field {i + 1} is assigned to an unknown participant.")
        if f.page > page_count:
            raise err(400, "bad_field_page", f"Field {i + 1} is on page {f.page}; the document has {page_count}.")
        base = re.sub(r"[^a-z0-9_]+", "_", (f.name or f.type).lower()).strip("_") or f.type
        names[base] = names.get(base, 0) + 1
        d = f.model_dump(mode="json")
        d["participant"] = idx
        d["name"] = base if names[base] == 1 else f"{base}_{names[base]}"
        d["key"] = d.get("key") or f"f{i}"
        out.append(d)
    return out


def template_out(t: EsignTemplate, page_count: int | None = None) -> dict[str, Any]:
    return {
        "id": t.id,
        "name": t.name,
        "doc_id": t.doc_id,
        "message": t.message,
        "routing": t.routing,
        "participants": t.participants or [],
        "fields": t.fields or [],
        "expires_in_days": t.expires_in_days,
        "reminders": t.reminders or {},
        "created": iso(t.created),
        "updated": iso(t.updated),
        "page_count": page_count,
    }


def _page_count(db: Session, owner: str, doc_id: str) -> int:
    data, _doc = flow.library_pdf_bytes(db, owner, doc_id)
    return len(epdf.page_sizes(data))


@router.get("/templates")
def list_templates(
    principal: Principal = Depends(get_principal), owner: str = Depends(esign_owner), db: Session = Depends(get_db)
):
    rows = db.scalars(select(EsignTemplate).where(EsignTemplate.owner == owner).order_by(EsignTemplate.updated.desc()))
    shared = [{**template_out(t), "readonly": True, "shared": s} for t, s in _shared_template_rows(db, principal)]
    return {"items": [template_out(t) for t in rows], "shared": shared}


@router.post("/templates")
def create_template(
    body: TemplateIn,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    doc_id = flow.resolve_document(db, owner, body.doc_id, body.file_id, principal.tier)
    pages = _page_count(db, owner, doc_id)
    labels = [p.label for p in body.participants]
    if len(set(labels)) != len(labels):
        raise err(400, "duplicate_label", "Each template participant needs a unique label (Signer 1, Signer 2...).")
    for p in body.participants:
        if p.auth_method in ("kba", "access_code", "sms_otp"):
            if p.auth_method == "kba":
                raise err(400, "auth_unavailable", "Knowledge-based authentication is not available on this server.")
    now = core.now()
    t = EsignTemplate(
        id=core.new_id(),
        owner=owner,
        name=clean_text(body.name, 255),
        doc_id=doc_id,
        message=clean_text(body.message, 5000),
        routing=body.routing,
        participants=[p.model_dump(mode="json") for p in body.participants],
        fields=_normalize_fields(body.fields, len(body.participants), pages),
        expires_in_days=body.expires_in_days,
        reminders=body.reminders.model_dump(mode="json") if body.reminders else {},
        created=now,
        updated=now,
    )
    db.add(t)
    db.commit()
    return template_out(t, pages)


@router.post("/templates/from-agreement")
def template_from_agreement(body: FromAgreementIn, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    ag = flow.get_agreement(db, owner, body.agreement_id)
    parts = flow.participants_of(db, ag)
    index = {p.id: i for i, p in enumerate(parts)}
    tparts = [
        TemplateParticipant(
            label=p.label or f"{flow.ROLE_LABELS[p.role]} {i + 1}",
            role=p.role,
            order=p.order,
            auth_method="email_otp" if p.auth_method in ("access_code", "sms_otp") else p.auth_method,
            private_message=p.private_message,
        ).model_dump(mode="json")
        for i, p in enumerate(parts)
    ]
    if len({p["label"] for p in tparts}) != len(tparts):
        for i, p in enumerate(tparts):
            p["label"] = f"{p['label']} ({i + 1})"
    fields = [
        FieldIn(
            key=f.id,
            participant=index.get(f.participant_id or "", 0),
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
            anchor=f.anchor,
            value=f.value if f.read_only else "",
            conditional={"field": f.conditional["field_id"], "equals": f.conditional.get("equals", "")}
            if f.conditional
            else None,
        )
        for f in flow.fields_of(db, ag)
    ]
    now = core.now()
    t = EsignTemplate(
        id=core.new_id(),
        owner=owner,
        name=clean_text(body.name or ag.name, 255),
        doc_id=ag.doc_id or "",
        message=ag.message,
        routing=ag.routing,
        participants=tparts,
        fields=_normalize_fields(fields, len(tparts), len(ag.page_sizes or []) or 10000),
        expires_in_days=(ag.reminder_policy or {}).get("expires_in_days"),
        reminders={k: v for k, v in (ag.reminder_policy or {}).items() if k in ("every_days", "until")},
        created=now,
        updated=now,
    )
    db.add(t)
    db.commit()
    return template_out(t)


@router.get("/templates/{template_id}")
def get_template(template_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    t = _get_template(db, owner, template_id)
    try:
        data, doc = flow.library_pdf_bytes(db, owner, t.doc_id)
        sizes = epdf.page_sizes(data)
        doc_name = doc.name
    except Exception:  # noqa: BLE001 - the document may have been deleted
        sizes, doc_name = [], ""
    return {**template_out(t, len(sizes) or None), "pages": sizes, "doc_name": doc_name}


@router.put("/templates/{template_id}")
def update_template(
    template_id: str, body: TemplatePatch, owner: str = Depends(esign_owner), db: Session = Depends(get_db)
):
    t = _get_template(db, owner, template_id)
    if body.name is not None:
        t.name = clean_text(body.name, 255)
    if body.message is not None:
        t.message = clean_text(body.message, 5000)
    if body.routing is not None:
        t.routing = body.routing
    if "expires_in_days" in body.model_fields_set:
        t.expires_in_days = body.expires_in_days
    if body.reminders is not None:
        t.reminders = body.reminders.model_dump(mode="json")
    parts = body.participants
    if parts is not None:
        labels = [p.label for p in parts]
        if len(set(labels)) != len(labels):
            raise err(400, "duplicate_label", "Each template participant needs a unique label.")
        t.participants = [p.model_dump(mode="json") for p in parts]
    if body.fields is not None:
        t.fields = _normalize_fields(body.fields, len(t.participants or []), _page_count(db, owner, t.doc_id))
    elif parts is not None:
        bad = [f for f in (t.fields or []) if f["participant"] >= len(parts)]
        if bad:
            raise err(400, "bad_field_participant", "Some fields belong to a participant you removed; send fields too.")
    t.updated = core.now()
    db.commit()
    return template_out(t)


@router.delete("/templates/{template_id}")
def delete_template(template_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    t = _get_template(db, owner, template_id)
    for wf in db.scalars(select(EsignWebForm).where(EsignWebForm.template_id == t.id, EsignWebForm.owner == owner)):
        wf.active = False
    db.delete(t)
    db.commit()
    return {"deleted": True}


@router.get("/templates/{template_id}/pages/{page}")
def template_page(
    template_id: str,
    page: int,
    scale: float = Query(1.5, ge=0.2, le=3),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    from ..tools.library import service

    t = _get_template(db, owner, template_id)
    path = service.document_path(service.get_document(db, owner, t.doc_id))
    try:
        png = epdf.render_page(path, page, scale)
    except IndexError as e:
        raise err(404, "no_page", "No such page.") from e
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


def build_from_template(
    db: Session,
    owner: str,
    t: EsignTemplate,
    slots: list[SlotIn],
    prefill: dict[str, str],
    *,
    name: str | None,
    message: str | None,
    expires_in_days: int | None,
    sender_name: str,
    sender_email: str,
    tier: str | None,
    bulk_parent_id: str | None = None,
    webform_id: str | None = None,
) -> tuple[EsignAgreement, list[str]]:
    warnings: list[str] = []
    tparts = t.participants or []
    by_label = {str(p["label"]).lower(): i for i, p in enumerate(tparts)}
    assigned: dict[int, SlotIn] = {}
    for s in slots:
        idx = s.index if s.index is not None else by_label.get((s.label or "").lower())
        if idx is None or not (0 <= idx < len(tparts)):
            raise err(400, "unknown_role", f"The template has no participant {s.label or s.index!r}.")
        assigned[idx] = s
    participants: list[ParticipantIn] = []
    for i, tp in enumerate(tparts):
        s = assigned.get(i)
        email = (s.email if s else None) or tp.get("email")
        if not email:
            raise err(400, "participant_required", f"Enter an email address for {tp['label']}.")
        participants.append(
            ParticipantIn(
                key=f"p{i}",
                email=email,
                name=(s.name if s and s.name else tp.get("name") or ""),
                role=tp["role"],
                order=int(tp.get("order") or 0),
                auth_method=(s.auth_method if s and s.auth_method else tp.get("auth_method") or "email"),
                access_code=s.access_code if s else None,
                phone=s.phone if s else None,
                private_message=(
                    s.private_message if s and s.private_message is not None else tp.get("private_message", "")
                ),
                label=tp["label"],
            )
        )
    fields: list[FieldIn] = []
    known = {f["name"] for f in t.fields or []}
    for k in prefill:
        if k not in known:
            warnings.append(f"no field named {k!r}")
    for f in t.fields or []:
        d = dict(f)
        d["participant"] = f"p{d['participant']}"
        val = prefill.get(f["name"])
        if val is not None and f["type"] not in epdf.IMAGE_TYPES + ("attachment", "date_signed"):
            sval = clean_text(str(val), 5000)
            if f["type"] == "checkbox":
                sval = "true" if sval.lower() in ("true", "1", "yes", "on", "x") else ""
            elif f["type"] in ("radio", "dropdown") and sval and sval not in (f.get("options") or []):
                warnings.append(f"{f['name']}: {sval!r} is not one of the options")
                sval = ""
            d["value"] = sval
        fields.append(FieldIn.model_validate(d))
    body = AgreementIn(
        name=clean_text(name or t.name, 255) or t.name,
        doc_id=t.doc_id,
        message=t.message if message is None else message,
        participants=participants,
        fields=fields,
        routing=t.routing,
        expires_in_days=expires_in_days or t.expires_in_days,
        reminders=t.reminders or None,
    )
    ag = flow.create_agreement(
        db,
        owner,
        body,
        sender_name=sender_name,
        sender_email=sender_email,
        tier=tier,
        template_id=t.id,
        bulk_parent_id=bulk_parent_id,
        webform_id=webform_id,
    )
    return ag, warnings


@router.post("/templates/{template_id}/use")
def use_template(
    template_id: str,
    body: TemplateUseIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    t, shared = _usable_template(db, owner, principal, template_id)
    if shared:
        # An org template: its document lives in the sharer's library, so the sender gets a copy.
        from ..tools.library import service

        data, doc = _template_pdf(db, t)
        copy_id = service.import_bytes(
            db, owner, data, doc.name, "application/pdf", source="esign", tier=principal.tier
        ).id
        t = EsignTemplate(
            id=t.id,
            owner=owner,
            name=t.name,
            doc_id=copy_id,
            message=t.message,
            routing=t.routing,
            participants=list(t.participants or []),
            fields=list(t.fields or []),
            expires_in_days=t.expires_in_days,
            reminders=dict(t.reminders or {}),
        )
    sname, semail = sender_identity(principal)
    ag, warnings = build_from_template(
        db,
        owner,
        t,
        body.participants,
        body.prefill,
        name=body.name,
        message=body.message,
        expires_in_days=body.expires_in_days,
        sender_name=sname,
        sender_email=semail,
        tier=principal.tier,
    )
    if body.send:
        with flow.quota_guard(owner, principal.tier):
            flow.enforce_send_quota(db, owner, principal.tier)
            flow.send(db, ag, actor=actor_of(principal), meta=core.request_meta(request))
            mails = flow.flush_mail(db)
    else:
        mails = flow.flush_mail(db)
    return {**agreement_detail(db, ag), "warnings": warnings, "emails": mails}


# ---- bulk send ------------------------------------------------------------------------------------------


def _bulk_cap(tier: str) -> int:
    if not settings.billing_enabled or plans.tier_at_least(tier, "max"):
        return esign_settings.bulk_cap_max
    return esign_settings.bulk_cap_pro if plans.tier_at_least(tier, "pro") else 0


def _csv_cell(v: Any) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def _parse_csv(file_id: str) -> tuple[str, list[dict[str, str]]]:
    from ..storage import store

    sf = store.get(file_id)
    if sf.size > 5 * 1024 * 1024:
        raise err(413, "too_large", "The CSV can be at most 5 MB.")
    raw = sf.fs_path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise err(400, "bad_csv", "The CSV has no header row.")
    headers = [(h or "").strip().lower() for h in reader.fieldnames]
    if "email" not in headers:
        raise err(400, "bad_csv", "The CSV needs an 'email' column (and optionally name, role and field columns).")
    rows = []
    for r in reader:
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if k is not None}
        if any(row.values()):
            rows.append(row)
    return sf.name, rows


def _discard(db: Session, ag: EsignAgreement) -> None:
    from ..models.esign import EsignAuditEntry, EsignField, EsignParticipant

    for model in (EsignField, EsignParticipant, EsignAuditEntry):
        db.query(model).filter(model.agreement_id == ag.id).delete(synchronize_session=False)
    db.delete(ag)
    db.flush()


def bulk_out(db: Session, b: EsignBulkSend) -> dict[str, Any]:
    counts = dict(
        db.execute(
            select(EsignAgreement.status, func.count())
            .where(EsignAgreement.bulk_parent_id == b.id)
            .group_by(EsignAgreement.status)
        ).all()
    )
    return {
        "id": b.id,
        "name": b.name,
        "template_id": b.template_id,
        "csv_name": b.csv_name,
        "status": b.status,
        "total": b.total,
        "created_count": b.created_count,
        "failed_count": b.failed_count,
        "errors": b.errors or [],
        "created": iso(b.created),
        "children": {k: int(v) for k, v in counts.items()},
    }


@router.post("/bulk")
def bulk_send(
    body: BulkIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    t = _get_template(db, owner, body.template_id)
    csv_name, rows = _parse_csv(body.file_id)
    cap = _bulk_cap(principal.tier)
    if not rows:
        raise err(400, "bad_csv", "The CSV has no recipient rows.")
    if len(rows) > cap:
        raise err(
            402,
            "upgrade_required",
            f"Your plan can bulk send to at most {cap} recipients at once.",
            required_plan="max",
            feature="esign-bulk",
            limit=cap,
        )
    tparts = t.participants or []
    open_slots = [p["label"] for p in tparts if not p.get("email")]
    sname, semail = sender_identity(principal)
    b = EsignBulkSend(
        id=core.new_id(),
        owner=owner,
        template_id=t.id,
        name=clean_text(body.name or t.name, 255),
        csv_name=csv_name[:255],
        status="processing",
        total=len(rows),
        created=core.now(),
    )
    db.add(b)
    db.flush()
    meta = core.request_meta(request)
    errors: list[dict] = []
    created = 0
    for n, row in enumerate(rows, start=2):  # row 1 is the header
        label = row.get("role") or (open_slots[0] if open_slots else (tparts[0]["label"] if tparts else ""))
        reserved = {"email", "name", "role"}
        prefill = {k: v for k, v in row.items() if k not in reserved and v}
        ag = None
        try:
            slot = SlotIn(label=label, email=row.get("email", ""), name=row.get("name", ""))
            ag, _w = build_from_template(
                db,
                owner,
                t,
                [slot],
                prefill,
                name=f"{b.name} - {row.get('name') or slot.email}",
                message=body.message,
                expires_in_days=None,
                sender_name=sname,
                sender_email=semail,
                tier=principal.tier,
                bulk_parent_id=b.id,
            )
            flow.send(db, ag, actor=actor_of(principal), meta=meta)
            created += 1
        except (HTTPException, ValueError, ValidationError) as e:  # one bad row must not stop the rest
            detail = getattr(e, "detail", None)
            msg = detail.get("message") if isinstance(detail, dict) else (detail or str(e))
            errors.append({"row": n, "email": row.get("email", ""), "error": str(msg)[:300]})
            if ag is not None:
                _discard(db, ag)
    b.created_count, b.failed_count, b.errors = created, len(errors), errors[:500]
    b.status = "completed" if created else "failed"
    mails = flow.flush_mail(db)
    return {**bulk_out(db, b), "emails_delivered": sum(1 for m in mails if m["delivered"]), "emails": len(mails)}


@router.get("/bulk")
def list_bulk(owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    rows = db.scalars(select(EsignBulkSend).where(EsignBulkSend.owner == owner).order_by(EsignBulkSend.created.desc()))
    return {"items": [bulk_out(db, b) for b in rows]}


def _get_bulk(db: Session, owner: str, bulk_id: str) -> EsignBulkSend:
    bid = valid_uuid(bulk_id)
    b = db.get(EsignBulkSend, bid) if bid else None
    if b is None or b.owner != owner:
        raise err(404, "not_found", "Bulk send not found.")
    return b


def _children(db: Session, b: EsignBulkSend) -> list[EsignAgreement]:
    return list(
        db.scalars(select(EsignAgreement).where(EsignAgreement.bulk_parent_id == b.id).order_by(EsignAgreement.created))
    )


@router.get("/bulk/{bulk_id}")
def get_bulk(bulk_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    b = _get_bulk(db, owner, bulk_id)
    return {**bulk_out(db, b), "agreements": [agreement_summary(db, a) for a in _children(db, b)[:1000]]}


def _csv_response(rows: list[list[Any]], name: str) -> Response:
    buf = io.StringIO()
    w = csv.writer(buf)
    for r in rows:
        w.writerow([_csv_cell(c) for c in r])
    return Response(
        "﻿" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"},
    )


@router.get("/bulk/{bulk_id}/report.csv")
def bulk_report(bulk_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    b = _get_bulk(db, owner, bulk_id)
    rows: list[list[Any]] = [["agreement_id", "name", "status", "recipients", "waiting_on", "sent_at", "completed_at"]]
    for a in _children(db, b):
        s = agreement_summary(db, a)
        rows.append(
            [
                a.id,
                a.name,
                a.status,
                "; ".join(p["email"] for p in s["participants"]),
                "; ".join(s["waiting_on"]),
                iso(a.sent_at) or "",
                iso(a.completed_at) or "",
            ]
        )
    for e in b.errors or []:
        rows.append(["", f"row {e['row']}", "failed", e.get("email", ""), e.get("error", ""), "", ""])
    return _csv_response(rows, "bulk-report.csv")


@router.get("/bulk/{bulk_id}/data.csv")
def bulk_data(bulk_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    b = _get_bulk(db, owner, bulk_id)
    children = _children(db, b)
    names: list[str] = []
    values: list[dict[str, str]] = []
    for a in children:
        vals: dict[str, str] = {}
        for f in flow.fields_of(db, a):
            if f.name not in names:
                names.append(f.name)
            if f.type in epdf.IMAGE_TYPES:
                vals[f.name] = "signed" if f.value else ""
            elif f.type == "attachment":
                vals[f.name] = epdf.value_json(f.value).get("name", "") if f.value else ""
            else:
                vals[f.name] = f.value or ""
        values.append(vals)
    rows: list[list[Any]] = [["agreement_id", "status", *names]]
    for a, vals in zip(children, values, strict=True):
        rows.append([a.id, a.status, *[vals.get(n, "") for n in names]])
    return _csv_response(rows, "bulk-field-data.csv")


# ---- web forms (owner side) ----------------------------------------------------------------------------


def _form_link(wf: EsignWebForm) -> str:
    return f"{settings.public_url.rstrip('/')}/form/{wf.token}"


def _embed(wf: EsignWebForm) -> str:
    url = _form_link(wf)
    return (
        f'<iframe src="{url}" title="{_attr(wf.name or "Sign this document")}" width="100%" height="900" '
        f'style="border:0;max-width:960px" loading="lazy"></iframe>'
    )


def _attr(s: str) -> str:
    import html

    return html.escape(s or "", quote=True)


def webform_out(wf: EsignWebForm) -> dict[str, Any]:
    return {
        "id": wf.id,
        "name": wf.name,
        "template_id": wf.template_id,
        "active": wf.active,
        "has_password": bool(wf.password_hash),
        "counter_signers": wf.counter_signers or [],
        "max_submissions": wf.max_submissions,
        "submissions": wf.submissions,
        "created": iso(wf.created),
        "updated": iso(wf.updated),
        "url": _form_link(wf),
        "path": f"/form/{wf.token}",
        "embed": _embed(wf),
    }


def _check_counter_signers(t: EsignTemplate, signers: list) -> None:
    tparts = t.participants or []
    if not tparts:
        raise err(400, "bad_template", "The template has no participants.")
    if tparts[0]["role"] in ("cc",):
        raise err(400, "bad_template", "The first template participant must be the person filling in the form.")
    for i, tp in enumerate(tparts[1:], start=0):
        if i >= len(signers) and not tp.get("email"):
            raise err(400, "counter_signer_required", f"Enter an email address for {tp['label']}.")


@router.post("/webforms")
def create_webform(body: WebFormIn, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    t = _get_template(db, owner, body.template_id)
    _check_counter_signers(t, body.counter_signers)
    now = core.now()
    wf = EsignWebForm(
        id=core.new_id(),
        owner=owner,
        template_id=t.id,
        name=clean_text(body.name or t.name, 255),
        token=secrets.token_urlsafe(32),
        active=True,
        password_hash=core.hash_secret(body.password) if body.password else "",
        counter_signers=[c.model_dump() for c in body.counter_signers],
        max_submissions=body.max_submissions,
        created=now,
        updated=now,
    )
    db.add(wf)
    db.commit()
    return webform_out(wf)


@router.get("/webforms")
def list_webforms(owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    rows = db.scalars(select(EsignWebForm).where(EsignWebForm.owner == owner).order_by(EsignWebForm.created.desc()))
    return {"items": [webform_out(w) for w in rows]}


def _get_webform(db: Session, owner: str, webform_id: str) -> EsignWebForm:
    wid = valid_uuid(webform_id)
    wf = db.get(EsignWebForm, wid) if wid else None
    if wf is None or wf.owner != owner:
        raise err(404, "not_found", "Web form not found.")
    return wf


@router.get("/webforms/{webform_id}")
def get_webform(webform_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    wf = _get_webform(db, owner, webform_id)
    subs = db.scalars(
        select(EsignAgreement)
        .where(EsignAgreement.webform_id == wf.id)
        .order_by(EsignAgreement.created.desc())
        .limit(200)
    ).all()
    return {**webform_out(wf), "agreements": [agreement_summary(db, a) for a in subs]}


@router.get("/webforms/{webform_id}/embed")
def webform_embed(webform_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    wf = _get_webform(db, owner, webform_id)
    return {"url": _form_link(wf), "iframe": _embed(wf)}


@router.patch("/webforms/{webform_id}")
def patch_webform(
    webform_id: str, body: WebFormPatch, owner: str = Depends(esign_owner), db: Session = Depends(get_db)
):
    wf = _get_webform(db, owner, webform_id)
    if body.name is not None:
        wf.name = clean_text(body.name, 255)
    if body.active is not None:
        wf.active = body.active
    if body.counter_signers is not None:
        t = _get_template(db, owner, wf.template_id)
        _check_counter_signers(t, body.counter_signers)
        wf.counter_signers = [c.model_dump() for c in body.counter_signers]
    if body.password is not None:
        wf.password_hash = core.hash_secret(body.password) if body.password else ""
    if "max_submissions" in body.model_fields_set:
        wf.max_submissions = body.max_submissions
    wf.updated = core.now()
    db.commit()
    return webform_out(wf)


@router.delete("/webforms/{webform_id}")
def delete_webform(webform_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    wf = _get_webform(db, owner, webform_id)
    db.delete(wf)
    db.commit()
    return {"deleted": True}


# ---- web forms (public) ---------------------------------------------------------------------------------


def _public_form(db: Session, token: str, request: Request) -> tuple[EsignWebForm, EsignTemplate, dict]:
    meta = core.request_meta(request)
    core.public_limiter.hit("ip:" + meta["ip"])
    if not core.valid_token(token):
        raise err(404, "not_found", "This form link is not valid.")
    wf = db.scalar(select(EsignWebForm).where(EsignWebForm.token == token))
    if wf is None or not hmac.compare_digest(wf.token, token):
        raise err(404, "not_found", "This form link is not valid.")
    t = db.get(EsignTemplate, wf.template_id)
    if not wf.active or t is None:
        raise err(410, "inactive", "This form is no longer accepting responses.")
    if wf.max_submissions is not None and wf.submissions >= wf.max_submissions:
        raise err(410, "full", "This form has reached its response limit.")
    if settings.billing_enabled:
        uid = valid_uuid(wf.owner)
        owner = db.get(User, uid) if uid else None
        if not plans.tier_at_least(effective_tier(owner), "max"):
            raise err(410, "inactive", "This form is not available right now.")
    return wf, t, meta


def _owner_identity(db: Session, owner: str) -> tuple[str, str]:
    uid = valid_uuid(owner)
    u = db.get(User, uid) if uid else None
    if u is not None:
        return (u.name or u.email or "AM PDF Editor user"), u.email or ""
    return esign_settings.sender_name or "AM PDF Editor", esign_settings.sender_email or ""


@router.get("/form/{token}")
def form_view(token: str, request: Request, db: Session = Depends(get_db)):
    wf, t, _meta = _public_form(db, token, request)
    sname, _semail = _owner_identity(db, wf.owner)
    first = (t.participants or [{}])[0]
    return {
        "name": wf.name or t.name,
        "message": t.message,
        "sender_name": sname,
        "needs_password": bool(wf.password_hash),
        "role": first.get("role", "signer"),
        "role_label": flow.ROLE_LABELS.get(first.get("role", "signer")),
        "fields": len([f for f in t.fields or [] if f.get("participant") == 0]),
        "counter_signers": max(0, len(t.participants or []) - 1),
        "consent_text": core.consent_text(),
        "branding": flow.branding_for(db, wf.owner),
    }


@router.post("/form/{token}/start")
def form_start(token: str, body: FormStartIn, request: Request, db: Session = Depends(get_db)):
    wf, t, meta = _public_form(db, token, request)
    core.auth_limiter.hit("ip:" + meta["ip"])
    if wf.password_hash and not core.check_secret(body.password or "", wf.password_hash):
        raise err(403, "wrong_password", "The form password is not correct.")
    core.otp_limiter.hit("form:" + wf.id + ":" + body.email)
    code = core.otp_code()
    v = EsignVerification(
        id=core.new_id(),
        purpose="webform",
        ref=wf.id,
        email=body.email,
        name=clean_text(body.name, 200),
        code_hash=core.otp_hash("form:" + body.email, code),
        expires=core.now() + timedelta(minutes=esign_settings.otp_minutes),
        ip=meta["ip"],
    )
    db.add(v)
    db.commit()
    res = mailer.send(
        body.email,
        f"Your verification code: {code}",
        f'Your code to fill in "{wf.name or t.name}" is {code}. It expires in {esign_settings.otp_minutes} minutes.',
    )
    return {
        "verification_id": v.id,
        "delivered": res.delivered,
        "to": body.email,
        "expires_in": esign_settings.otp_minutes * 60,
    }


@router.post("/form/{token}/verify")
def form_verify(token: str, body: FormVerifyIn, request: Request, db: Session = Depends(get_db)):
    wf, t, meta = _public_form(db, token, request)
    core.auth_limiter.hit("ip:" + meta["ip"])
    v = db.get(EsignVerification, valid_uuid(body.verification_id) or "")
    if v is None or v.ref != wf.id or v.purpose != "webform" or v.used:
        raise err(400, "code_expired", "Start again to get a new code.")
    if v.expires < core.now() or v.attempts >= esign_settings.otp_attempts:
        raise err(400, "code_expired", "The code has expired. Request a new one.")
    if not hmac.compare_digest(core.otp_hash("form:" + v.email, body.code.strip()), v.code_hash):
        v.attempts += 1
        db.commit()
        raise err(
            400,
            "wrong_code",
            "That code is not correct.",
            attempts_left=max(0, esign_settings.otp_attempts - v.attempts),
        )
    v.used = True
    slots = [SlotIn(index=0, email=v.email, name=v.name, auth_method="email_otp")]
    for i, c in enumerate(wf.counter_signers or [], start=1):
        if i < len(t.participants or []):
            slots.append(SlotIn(index=i, email=c["email"], name=c.get("name", ""), auth_method=c.get("auth_method")))
    sname, semail = _owner_identity(db, wf.owner)
    ag, _w = build_from_template(
        db,
        wf.owner,
        t,
        slots,
        {},
        name=f"{wf.name or t.name} - {v.name or v.email}",
        message=None,
        expires_in_days=None,
        sender_name=sname,
        sender_email=semail,
        tier=None,
        webform_id=wf.id,
    )
    core.audit(
        db,
        ag,
        "webform_verified",
        actor=v.name,
        email=v.email,
        ip=meta["ip"],
        user_agent=meta["user_agent"],
        data={"webform_id": wf.id, "method": "email_otp"},
    )
    flow.send(db, ag, actor=v.name or v.email, meta=meta)
    wf.submissions += 1
    visitor = flow.participants_of(db, ag)[0]
    from .recipient import _issue_session

    session = _issue_session(db, ag, visitor, meta)
    sign_token = flow.ensure_token(visitor)
    flow.flush_mail(db)
    return {"sign_path": f"/sign/{sign_token}", "token": sign_token, **session}


# ---- plan gating for the routes below ------------------------------------------------------------------
# app.tools.esign merges these into its TOOL_TIERS / ROUTE_TOOLS / NON_TASK_TOOLS / FEATURES, which the
# tool loader folds into app.plans.

WORKFLOW_TOOL_TIERS = {"esign-workflows": "pro", "esign-branding": "pro"}
WORKFLOW_TOOL_LABELS = {"esign-workflows": "E-signature workflows", "esign-branding": "E-signature branding"}
WORKFLOW_ROUTE_TOOLS = {
    ("POST", "/api/esign/workflows"): "esign-workflows",
    ("PUT", "/api/esign/workflows/{workflow_id}"): "esign-workflows",
    ("DELETE", "/api/esign/workflows/{workflow_id}"): "esign-workflows",
    ("POST", "/api/esign/workflows/{workflow_id}/start"): "esign-send",
    ("PUT", "/api/esign/branding"): "esign-branding",
    ("POST", "/api/esign/branding/logo"): "esign-branding",
    ("POST", "/api/esign/templates/{template_id}/duplicate"): "esign-templates",
}
WORKFLOW_NON_TASK = {"esign-workflows", "esign-branding"}
WORKFLOW_FEATURES = {
    "pro": [
        "E-sign workflows: reusable signing order, conditional steps, locked settings and post-completion actions",
        "Branded signing pages and emails: your logo, colour, footer and redirect after signing",
    ]
}



# ---- org-shared templates ----------------------------------------------------------------------------


def _shared_template_rows(db: Session, principal: Principal) -> list[tuple[EsignTemplate, dict]]:
    """Templates shared with the caller's organizations (not their own), still owned by the sharer."""
    if principal.user is None:
        return []
    try:
        from ..tools.teams import can_use_shared, shared_refs
    except Exception:  # noqa: BLE001 - teams is optional
        return []
    out: list[tuple[EsignTemplate, dict]] = []
    seen: set[str] = set()
    for ref in shared_refs(db, principal.user, "esign-template"):
        tid = valid_uuid(str(ref.get("ref_id") or ""))
        if not tid or tid in seen:
            continue
        t = db.get(EsignTemplate, tid)
        if (
            t is None
            or t.owner == principal.user.id
            or can_use_shared(db, principal.user, "esign-template", tid) is None
        ):
            continue
        seen.add(tid)
        out.append((t, {"org_id": ref["org_id"], "org_name": ref["org_name"], "shared_by": ref["shared_by"]}))
    return out


def _usable_template(db: Session, owner: str, principal: Principal, template_id: str) -> tuple[EsignTemplate, bool]:
    """(template, shared): one of the owner's, else one shared with their organization."""
    tid = valid_uuid(template_id)
    t = db.get(EsignTemplate, tid) if tid else None
    if t is not None and t.owner == owner:
        return t, False
    if t is not None and principal.user is not None:
        try:
            from ..tools.teams import can_use_shared

            if can_use_shared(db, principal.user, "esign-template", t.id) is not None:
                return t, True
        except Exception:  # noqa: BLE001
            pass
    raise err(404, "not_found", "Template not found.")


def _template_pdf(db: Session, t: EsignTemplate) -> tuple[bytes, Any]:
    """The template's document from its owner's library (works for shared templates too)."""
    return flow.library_pdf_bytes(db, t.owner, t.doc_id)


@router.post("/templates/{template_id}/duplicate")
def duplicate_template(
    template_id: str,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    """Copy a template (yours or org-shared) into your own templates, document included."""
    from ..tools.library import service

    t, shared = _usable_template(db, owner, principal, template_id)
    doc_id = t.doc_id
    if shared:
        data, doc = _template_pdf(db, t)
        doc_id = service.import_bytes(
            db, owner, data, doc.name, "application/pdf", source="esign", tier=principal.tier
        ).id
    now = core.now()
    copy = EsignTemplate(
        id=core.new_id(),
        owner=owner,
        name=clean_text(f"{t.name} (copy)", 255),
        doc_id=doc_id,
        message=t.message,
        routing=t.routing,
        participants=list(t.participants or []),
        fields=list(t.fields or []),
        expires_in_days=t.expires_in_days,
        reminders=dict(t.reminders or {}),
        created=now,
        updated=now,
    )
    db.add(copy)
    db.commit()
    return template_out(copy)


# ---- workflows -----------------------------------------------------------------------------------------


def _get_workflow(db: Session, owner: str, workflow_id: str) -> EsignWorkflow:
    wid = valid_uuid(workflow_id)
    wf = db.get(EsignWorkflow, wid) if wid else None
    if wf is None or not hmac.compare_digest(wf.owner.encode(), owner.encode()):
        raise err(404, "not_found", "Workflow not found.")
    return wf


def workflow_out(wf: EsignWorkflow) -> dict[str, Any]:
    return {
        "id": wf.id,
        "name": wf.name,
        "description": wf.description,
        "message": wf.message,
        "expires_in_days": wf.expires_in_days,
        "steps": wf.steps or [],
        "document_slots": wf.document_slots or [],
        "locked": {"message": False, "expiry": False, "auth": False, **(wf.locked or {})},
        "cc": wf.cc or [],
        "post_actions": {"email_copies": [], "webhook_url": None, **(wf.post_actions or {})},
        "runs": wf.runs or 0,
        "created": iso(wf.created),
        "updated": iso(wf.updated),
    }


def _reject_private_webhook(url: str) -> None:
    """Refuse loopback / private / link-local webhook targets when the workflow is saved, so the
    sender learns about it now (delivery re-checks the resolved address before every attempt)."""
    import ipaddress

    from .. import netsafety

    try:
        host = netsafety.parse_url(url).host.strip("[]").lower().rstrip(".")
    except netsafety.UnsafeURL as e:
        raise err(400, "bad_webhook", f"webhook_url: {e}") from e
    private = host == "localhost" or host.endswith((".localhost", ".local", ".internal"))
    if not private:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass  # a host name: resolved and vetted at delivery time
        else:
            private = not netsafety.is_public_address(host)
    if private:
        raise err(400, "bad_webhook", "webhook_url must be a public internet address, not a private or local one.")


def _validate_workflow(db: Session, owner: str, principal: Principal, body: WorkflowIn) -> tuple[dict, list[str]]:
    """Normalised JSON columns plus warnings (e.g. a condition on a field no template has)."""
    from .. import jobs

    warnings: list[str] = []
    for i, st in enumerate(body.steps):
        if st.role == "cc":
            raise err(400, "bad_step", f"Step {i + 1}: add people to copy under CC, not as a step.")
        if st.auth_method == "kba":
            raise err(400, "auth_unavailable", "Knowledge-based authentication is not available on this server.")
        if st.auth_method == "account" and not settings.accounts_enabled:
            raise err(400, "auth_unavailable", "Account verification needs accounts to be enabled on this server.")
        if st.auth_method == "sms_otp" and not core.sms_settings.webhook_url:
            raise err(400, "auth_unavailable", "SMS verification is not configured (FOLIO_SMS_WEBHOOK_URL).")
    if body.steps[0].condition is not None:
        warnings.append("The first step's condition is checked against pre-filled values when the workflow starts.")
    slots: list[dict] = []
    keys: set[str] = set()
    field_names: set[str] = set()
    for i, sl in enumerate(body.document_slots):
        key = sl.key or f"doc{i + 1}"
        if key in keys:
            raise err(400, "duplicate_slot", f"Document slot key {key!r} is used twice.")
        keys.add(key)
        if sl.template_id:
            t, _shared = _usable_template(db, owner, principal, sl.template_id)
            field_names.update(str(f.get("name") or "") for f in t.fields or [])
            labels = {str(p.get("label") or "").lower() for p in t.participants or []}
            missing = labels - {s.recipient_slot.lower() for s in body.steps}
            if missing:
                warnings.append(
                    f"{sl.label or key}: template roles {', '.join(sorted(missing))} have no matching step; "
                    "their fields will be left out."
                )
        slots.append(
            {
                "key": key,
                "label": clean_text(sl.label, 120) or key,
                "template_id": sl.template_id,
                "required": sl.required,
            }
        )
    for st in body.steps:
        if st.condition and field_names and st.condition.field not in field_names:
            warnings.append(f"Step condition field {st.condition.field!r} is not a field in the slot templates.")
    post = body.post_actions.model_dump(mode="json")
    if post.get("webhook_url"):
        post["webhook_url"] = jobs.validate_callback_url(post["webhook_url"])
        _reject_private_webhook(post["webhook_url"])
    return (
        {
            "steps": [s.model_dump(mode="json") for s in body.steps],
            "document_slots": slots,
            "locked": body.locked.model_dump(mode="json"),
            "cc": list(body.cc),
            "post_actions": post,
        },
        warnings,
    )


@router.get("/workflows")
def list_workflows(owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    rows = db.scalars(select(EsignWorkflow).where(EsignWorkflow.owner == owner).order_by(EsignWorkflow.updated.desc()))
    return {"items": [workflow_out(w) for w in rows]}


@router.post("/workflows")
def create_workflow(
    body: WorkflowIn,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    cols, warnings = _validate_workflow(db, owner, principal, body)
    now = core.now()
    wf = EsignWorkflow(
        id=core.new_id(),
        owner=owner,
        name=clean_text(body.name, 255),
        description=clean_text(body.description, 2000),
        message=clean_text(body.message, 5000),
        expires_in_days=body.expires_in_days,
        created=now,
        updated=now,
        **cols,
    )
    db.add(wf)
    db.commit()
    return {**workflow_out(wf), "warnings": warnings}


@router.get("/workflows/{workflow_id}")
def get_workflow(workflow_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    return workflow_out(_get_workflow(db, owner, workflow_id))


@router.put("/workflows/{workflow_id}")
def update_workflow(
    workflow_id: str,
    body: WorkflowIn,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    wf = _get_workflow(db, owner, workflow_id)
    cols, warnings = _validate_workflow(db, owner, principal, body)
    wf.name, wf.description = clean_text(body.name, 255), clean_text(body.description, 2000)
    wf.message, wf.expires_in_days = clean_text(body.message, 5000), body.expires_in_days
    for k, v in cols.items():
        setattr(wf, k, v)
    wf.updated = core.now()
    db.commit()
    return {**workflow_out(wf), "warnings": warnings}


@router.delete("/workflows/{workflow_id}")
def delete_workflow(workflow_id: str, owner: str = Depends(esign_owner), db: Session = Depends(get_db)):
    db.delete(_get_workflow(db, owner, workflow_id))
    db.commit()
    return {"deleted": True}


def _locked(name: str, what: str):
    return err(
        400, "locked_setting", f"This workflow locks the {what}; it cannot be changed when starting.", setting=name
    )


def _merge_documents(parts: list[tuple[bytes, str]]) -> bytes:
    import pymupdf

    out = pymupdf.open()
    try:
        for data, _name in parts:
            with pymupdf.open(stream=data, filetype="pdf") as src:
                out.insert_pdf(src)
        return out.tobytes(garbage=1, deflate=True)
    finally:
        out.close()


@router.post("/workflows/{workflow_id}/start")
def start_workflow(
    workflow_id: str,
    body: WorkflowStartIn,
    request: Request,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    """Build an agreement from the workflow (documents per slot, recipients per step slot) and send it."""
    from ..tools.library import service

    wf = _get_workflow(db, owner, workflow_id)
    locks = {"message": False, "expiry": False, "auth": False, **(wf.locked or {})}
    if locks["message"] and body.message is not None and clean_text(body.message, 5000) != (wf.message or ""):
        raise _locked("message", "message")
    if locks["expiry"] and body.expires_in_days is not None and body.expires_in_days != wf.expires_in_days:
        raise _locked("expiry", "expiry")
    steps = [WorkflowStep.model_validate(s) for s in wf.steps or []]
    if locks["auth"]:
        for slot, r in body.recipients.items():
            for st in steps:
                if st.recipient_slot.lower() == slot.lower() and r.auth_method and r.auth_method != st.auth_method:
                    raise _locked("auth", "verification method")
    recipients = {k.lower(): v for k, v in body.recipients.items()}

    # documents, in slot order
    warnings: list[str] = []
    docs: list[tuple[bytes, str]] = []
    doc_fields: list[tuple[str, int, list[dict], list[dict]]] = []  # (slot key, page offset, fields, tparts)
    single_doc_id: str | None = None
    page_offset = 0
    for slot in wf.document_slots or []:
        key = slot["key"]
        given = body.documents.get(key)
        if given is not None and not given.include:
            if slot.get("required", True):
                raise err(400, "document_required", f"{slot.get('label') or key} is required.")
            continue
        if given is None and not slot.get("required", True) and not slot.get("template_id"):
            continue
        fields: list[dict] = []
        tparts: list[dict] = []
        if given is not None and (given.doc_id or given.file_id) and not slot.get("template_id"):
            did = flow.resolve_document(db, owner, given.doc_id, given.file_id, principal.tier)
            data, doc = flow.library_pdf_bytes(db, owner, did)
            name = doc.name
            single_doc_id = did
        else:
            tid = slot.get("template_id") or (given.template_id if given else None)
            if not tid:
                raise err(400, "document_required", f"Choose a document for {slot.get('label') or key}.")
            t, shared = _usable_template(db, owner, principal, tid)
            data, doc = _template_pdf(db, t)
            name = doc.name
            fields, tparts = list(t.fields or []), list(t.participants or [])
            single_doc_id = None if shared else t.doc_id
        n_pages = len(epdf.page_sizes(data))
        docs.append((data, name))
        doc_fields.append((key, page_offset, fields, tparts))
        page_offset += n_pages
    if not docs:
        raise err(400, "document_required", "This workflow needs at least one document.")
    if len(docs) == 1 and single_doc_id:
        doc_id = single_doc_id
    else:
        merged = docs[0][0] if len(docs) == 1 else _merge_documents(docs)
        doc_name = (clean_text(body.name or wf.name, 200) or "Workflow") + ".pdf"
        doc_id = service.import_bytes(
            db, owner, merged, doc_name, "application/pdf", source="esign", tier=principal.tier
        ).id

    # participants: one per step, then CCs
    participants: list[ParticipantIn] = []
    for i, st in enumerate(steps):
        r = recipients.get(st.recipient_slot.lower())
        if r is None:
            raise err(400, "participant_required", f"Enter an email address for {st.recipient_slot}.")
        participants.append(
            ParticipantIn(
                key=f"s{i}",
                email=r.email,
                name=r.name,
                role=st.role,
                order=st.order if st.order is not None else i,
                auth_method=(r.auth_method if (r.auth_method and not locks["auth"]) else st.auth_method),
                access_code=r.access_code,
                phone=r.phone,
                label=st.recipient_slot,
            )
        )
    for email in wf.cc or []:
        participants.append(ParticipantIn(email=email, role="cc", label="CC"))

    # fields: each template role goes to the first step with the same recipient slot
    slot_step = {}
    for i, st in enumerate(steps):
        slot_step.setdefault(st.recipient_slot.lower(), i)
    fields_in: list[FieldIn] = []
    for key, offset, tfields, tparts in doc_fields:
        for f in tfields:
            idx = int(f.get("participant") or 0)
            label = str((tparts[idx] if 0 <= idx < len(tparts) else {}).get("label") or "").lower()
            step = slot_step.get(label)
            if step is None:
                continue
            d = dict(f)
            d["participant"] = f"s{step}"
            d["page"] = int(d.get("page") or 1) + offset
            d["key"] = f"{key}:{d.get('key') or d.get('name')}"[:64]
            cond = d.get("conditional")
            if cond and cond.get("field"):
                d["conditional"] = {**cond, "field": f"{key}:{cond['field']}"[:64]}
            val = body.prefill.get(str(f.get("name")))
            if val is not None and f["type"] not in epdf.IMAGE_TYPES + ("attachment", "date_signed"):
                d["value"] = clean_text(str(val), 5000)
            fields_in.append(FieldIn.model_validate(d))
    sname, semail = sender_identity(principal)
    agreement_in = AgreementIn(
        name=clean_text(body.name or wf.name, 255) or wf.name,
        doc_id=doc_id,
        message=wf.message if body.message is None else body.message,
        participants=participants,
        fields=fields_in,
        routing="hybrid",
        expires_in_days=body.expires_in_days if body.expires_in_days is not None else wf.expires_in_days,
    )
    ag = flow.create_agreement(db, owner, agreement_in, sender_name=sname, sender_email=semail, tier=principal.tier)
    parts = sorted(flow.participants_of(db, ag), key=lambda p: p.position)
    run = EsignWorkflowRun(
        id=core.new_id(),
        workflow_id=wf.id,
        owner=owner,
        agreement_id=ag.id,
        steps=[
            {
                "participant_id": parts[i].id,
                "step": i,
                "condition": steps[i].condition.model_dump(mode="json") if steps[i].condition else None,
            }
            for i in range(len(steps))
        ],
        post_actions=dict(wf.post_actions or {}),
    )
    db.add(run)
    core.audit(db, ag, "workflow_started", actor=actor_of(principal), data={"note": wf.name, "workflow_id": wf.id})
    wf.runs = (wf.runs or 0) + 1
    if body.send:
        with flow.quota_guard(owner, principal.tier):
            flow.enforce_send_quota(db, owner, principal.tier)
            flow.send(db, ag, actor=actor_of(principal), meta=core.request_meta(request))
            mails = flow.flush_mail(db)
    else:
        mails = flow.flush_mail(db)
    return {**agreement_detail(db, ag), "workflow_id": wf.id, "warnings": warnings, "emails": mails}


# ---- branding -------------------------------------------------------------------------------------------

LOGO_MAX_BYTES = 1024 * 1024
LOGO_MAX_SIDE = 1200
_LOGO_KEY = re.compile(r"^[0-9a-f]{32}\.png$")


def _logo_dir():
    d = core.root() / "branding"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _owner_tag(owner: str) -> str:
    return hashlib.sha256(("logo:" + owner).encode()).hexdigest()


def _org_admin(db: Session, principal: Principal, org_id: str | None) -> str:
    """The org id when the caller is its owner or admin (org branding), else 403/404."""
    if principal.user is None:
        raise err(400, "org_unavailable", "Organization branding needs accounts and a team workspace.")
    oid = valid_uuid(org_id or "")
    if not oid:
        raise err(400, "org_required", "Choose the organization to brand.")
    try:
        from ..models.teams import Membership
    except Exception as e:  # noqa: BLE001
        raise err(400, "org_unavailable", "Team workspaces are not installed on this server.") from e
    m = db.scalar(select(Membership).where(Membership.org_id == oid, Membership.user_id == principal.user.id))
    if m is None:
        raise err(404, "not_found", "Organization not found.")
    if m.role not in ("owner", "admin"):
        raise err(403, "forbidden", "Only organization owners and admins can change its branding.")
    return oid


def _branding_dict(row: EsignBranding | None) -> dict | None:
    if row is None:
        return None
    return {
        **flow.branding_public(row),
        "logo_file_key": row.logo_file_key or "",
        "org_id": row.org_id,
        "updated": iso(row.updated),
    }


@router.get("/branding")
def get_branding(
    principal: Principal = Depends(get_principal), owner: str = Depends(esign_owner), db: Session = Depends(get_db)
):
    personal = db.scalar(select(EsignBranding).where(EsignBranding.scope_key == f"owner:{owner}"))
    orgs: list[dict] = []
    if principal.user is not None:
        try:
            from ..models.teams import Membership, Organization

            rows = db.execute(
                select(Organization.id, Organization.name, Membership.role)
                .join(Membership, Membership.org_id == Organization.id)
                .where(Membership.user_id == principal.user.id)
            ).all()
            for oid, name, role in rows:
                b = db.scalar(select(EsignBranding).where(EsignBranding.scope_key == f"org:{oid}"))
                orgs.append(
                    {
                        "org_id": oid,
                        "org_name": name,
                        "can_edit": role in ("owner", "admin"),
                        "branding": _branding_dict(b),
                    }
                )
        except Exception:  # noqa: BLE001 - teams is optional
            orgs = []
    return {
        "personal": _branding_dict(personal),
        "orgs": orgs,
        "effective": flow.branding_public(flow.branding_row(db, owner)),
    }


@router.put("/branding")
def put_branding(
    body: BrandingIn,
    principal: Principal = Depends(get_principal),
    owner: str = Depends(esign_owner),
    db: Session = Depends(get_db),
):
    if body.scope == "org":
        oid = _org_admin(db, principal, body.org_id)
        scope_key, row_owner, row_org = f"org:{oid}", None, oid
    else:
        scope_key, row_owner, row_org = f"owner:{owner}", owner, None
    row = db.scalar(select(EsignBranding).where(EsignBranding.scope_key == scope_key))
    if row is None:
        row = EsignBranding(id=core.new_id(), scope_key=scope_key, owner=row_owner, org_id=row_org)
        db.add(row)
    if body.logo_file_key is not None:
        key = body.logo_file_key.strip()
        if key:
            tag_file = _logo_dir() / (key[:-4] + ".owner") if _LOGO_KEY.match(key) else None
            if (
                tag_file is None
                or not tag_file.is_file()
                or not hmac.compare_digest(
                    tag_file.read_text(encoding="ascii").strip().encode(), _owner_tag(owner).encode()
                )
            ):
                raise err(400, "bad_logo", "Upload the logo first (POST /api/esign/branding/logo).")
        row.logo_file_key = key
    row.company_name = clean_text(body.company_name, 200)
    row.accent_color = body.accent_color
    row.email_footer = clean_text(body.email_footer, 1000)
    row.redirect_url = body.redirect_url
    row.updated_by = owner[:80]
    row.updated = core.now()
    db.commit()
    db.info.pop(flow._BRAND_KEY, None)
    return {"branding": _branding_dict(row), "effective": flow.branding_public(flow.branding_row(db, owner))}


@router.post("/branding/logo")
async def upload_logo(file: UploadFile = File(...), owner: str = Depends(esign_owner)):
    """A PNG or JPEG logo (at most 1 MB), re-encoded to a clean PNG. Returns its ``logo_file_key``."""
    import pymupdf

    data = await file.read(LOGO_MAX_BYTES + 1)
    if len(data) > LOGO_MAX_BYTES:
        raise err(413, "too_large", "The logo can be at most 1 MB.")
    if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")):
        raise err(400, "bad_logo", "Use a PNG or JPEG image.")
    try:
        pix = pymupdf.Pixmap(data)
        if pix.width < 1 or pix.height < 1 or max(pix.width, pix.height) > 8000:
            raise ValueError("size")
        if max(pix.width, pix.height) > LOGO_MAX_SIDE:
            shrink = 0
            while max(pix.width, pix.height) >> shrink > LOGO_MAX_SIDE and shrink < 4:
                shrink += 1
            pix.shrink(shrink)
        if pix.colorspace and pix.colorspace.n not in (1, 3):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        png = pix.tobytes("png")
    except Exception as e:  # noqa: BLE001
        raise err(400, "bad_logo", "That image could not be read.") from e
    key = secrets.token_hex(16) + ".png"
    d = _logo_dir()
    (d / key).write_bytes(png)
    (d / (key[:-4] + ".owner")).write_text(_owner_tag(owner), encoding="ascii")
    return {"logo_file_key": key, "logo_url": flow.logo_url(key), "width": pix.width, "height": pix.height}


@router.get("/branding/logo/{key}")
def get_logo(key: str, request: Request):
    """Public: recipients' signing pages and emails show the sender's logo."""
    core.public_limiter.hit("ip:" + core.request_meta(request)["ip"])
    if not _LOGO_KEY.match(key or ""):
        raise err(404, "not_found", "No such logo.")
    path = _logo_dir() / key
    if not path.is_file():
        raise err(404, "not_found", "No such logo.")
    return Response(
        path.read_bytes(),
        media_type="image/png",
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'",
        },
    )
