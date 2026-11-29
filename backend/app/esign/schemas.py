"""Request bodies for the e-sign API."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .. import mailer
from .pdf import FIELD_TYPES

Role = Literal["signer", "approver", "acceptor", "form_filler", "certified_recipient", "cc", "delegator"]
AuthMethod = Literal["email", "access_code", "email_otp", "sms_otp", "kba", "account"]
Routing = Literal["sequential", "parallel", "hybrid"]
FieldType = Literal[
    "signature",
    "initials",
    "date_signed",
    "full_name",
    "email",
    "company",
    "title",
    "text",
    "checkbox",
    "radio",
    "dropdown",
    "attachment",
    "stamp",
]
TextFormat = Literal["email", "number", "date", "phone", "zip", "none"]
DateFormat = Literal["YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY", "D MMM YYYY"]

assert set(FIELD_TYPES) == set(FieldType.__args__)  # type: ignore[attr-defined]

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f‪-‮⁦-⁩]")
_NESTED_QUANT = re.compile(r"\([^)]*[+*}][^)]*\)\s*[+*{]")


def clean_text(v: str | None, limit: int) -> str:
    return _CTRL.sub("", v or "").strip()[:limit]


def clean_email(v: str) -> str:
    v = (v or "").strip().lower()
    if not mailer.is_valid_email(v):
        raise ValueError(f"invalid email address {v!r}")
    return v


class ParticipantIn(BaseModel):
    key: str | None = Field(default=None, max_length=64)
    email: str = Field(max_length=320)
    name: str = Field(default="", max_length=200)
    role: Role = "signer"
    order: int = Field(default=0, ge=0, le=100)
    auth_method: AuthMethod = "email"
    access_code: str | None = Field(default=None, max_length=64)
    phone: str | None = Field(default=None, max_length=32)
    private_message: str = Field(default="", max_length=2000)
    label: str = Field(default="", max_length=80)
    can_delegate: bool = True

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return clean_email(v)

    @field_validator("name", "private_message", "label")
    @classmethod
    def _text(cls, v: str) -> str:
        return clean_text(v, 2000)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = re.sub(r"[\s().-]", "", v)
        if not re.fullmatch(r"\+?[0-9]{6,16}", v):
            raise ValueError("phone must be an international number like +15551234567")
        return v


class Validation(BaseModel):
    regex: str | None = Field(default=None, max_length=200)
    max_len: int | None = Field(default=None, ge=1, le=5000)
    format: TextFormat | None = None
    date_format: DateFormat | None = None

    @field_validator("regex")
    @classmethod
    def _regex(cls, v: str | None) -> str | None:
        if not v:
            return None
        if _NESTED_QUANT.search(v):
            raise ValueError("nested quantifiers are not allowed in validation patterns")
        try:
            re.compile(v)
        except re.error as e:
            raise ValueError(f"invalid validation pattern: {e}") from e
        return v


class Conditional(BaseModel):
    field: str = Field(max_length=64)  # another field's key (or id)
    equals: str = Field(default="", max_length=200)


class FieldIn(BaseModel):
    key: str | None = Field(default=None, max_length=64)
    participant: int | str = 0  # index into participants, or a participant key
    type: FieldType
    name: str = Field(default="", max_length=80)
    label: str = Field(default="", max_length=200)
    page: int = Field(default=1, ge=1, le=10000)
    rect: list[float] = Field(min_length=4, max_length=4)
    required: bool = True
    read_only: bool = False
    options: list[str] = Field(default_factory=list, max_length=50)
    validation: Validation = Field(default_factory=Validation)
    conditional: Conditional | None = None
    font_size: float = Field(default=0, ge=0, le=72)
    value: str = Field(default="", max_length=5000)
    anchor: bool = False

    @field_validator("options")
    @classmethod
    def _options(cls, v: list[str]) -> list[str]:
        out = [clean_text(o, 200) for o in v]
        out = [o for o in out if o]
        if len(set(out)) != len(out):
            raise ValueError("options must be unique")
        return out

    @field_validator("rect")
    @classmethod
    def _rect(cls, v: list[float]) -> list[float]:
        x0, y0, x1, y1 = (float(a) for a in v)
        if not all(abs(a) < 1e5 for a in (x0, y0, x1, y1)):
            raise ValueError("rect is out of range")
        return [round(min(x0, x1), 2), round(min(y0, y1), 2), round(max(x0, x1), 2), round(max(y0, y1), 2)]


class Reminders(BaseModel):
    every_days: int = Field(default=0, ge=0, le=30)
    until: datetime | None = None


class AgreementIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    doc_id: str | None = None
    file_id: str | None = Field(default=None, max_length=32)
    message: str = Field(default="", max_length=5000)
    participants: list[ParticipantIn] = Field(default_factory=list, max_length=50)
    fields: list[FieldIn] = Field(default_factory=list, max_length=500)
    routing: Routing = "sequential"
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    reminders: Reminders | None = None
    locale: str = Field(default="en", pattern=r"^[a-z]{2}(-[A-Z]{2})?$")
    allow_delegation: bool = True
    allow_download: bool = True
    callback_url: str | None = Field(default=None, max_length=2048)
    callback_secret: str | None = Field(default=None, max_length=200)
    send: bool = False


class AgreementPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    doc_id: str | None = None
    file_id: str | None = Field(default=None, max_length=32)
    message: str | None = Field(default=None, max_length=5000)
    participants: list[ParticipantIn] | None = Field(default=None, max_length=50)
    fields: list[FieldIn] | None = Field(default=None, max_length=500)
    routing: Routing | None = None
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    reminders: Reminders | None = None
    locale: str | None = Field(default=None, pattern=r"^[a-z]{2}(-[A-Z]{2})?$")
    allow_delegation: bool | None = None
    allow_download: bool | None = None
    callback_url: str | None = Field(default=None, max_length=2048)
    callback_secret: str | None = Field(default=None, max_length=200)


class ReasonIn(BaseModel):
    reason: str = Field(default="", max_length=2000)


class RemindIn(BaseModel):
    participant_ids: list[str] | None = Field(default=None, max_length=50)
    message: str = Field(default="", max_length=2000)


class ReplaceIn(BaseModel):
    participant_id: str = Field(max_length=36)
    email: str = Field(max_length=320)
    name: str = Field(default="", max_length=200)
    reason: str = Field(default="", max_length=2000)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return clean_email(v)


class DetectIn(BaseModel):
    apply: bool = False
    replace: bool = False


# ---- templates / bulk / web forms -------------------------------------------------------------------


class TemplateParticipant(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    role: Role = "signer"
    order: int = Field(default=0, ge=0, le=100)
    auth_method: AuthMethod = "email"
    email: str | None = Field(default=None, max_length=320)
    name: str = Field(default="", max_length=200)
    private_message: str = Field(default="", max_length=2000)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        return clean_email(v) if v and v.strip() else None


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    doc_id: str | None = None
    file_id: str | None = Field(default=None, max_length=32)
    message: str = Field(default="", max_length=5000)
    routing: Routing = "sequential"
    participants: list[TemplateParticipant] = Field(min_length=1, max_length=50)
    fields: list[FieldIn] = Field(default_factory=list, max_length=500)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    reminders: Reminders | None = None


class TemplatePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    message: str | None = Field(default=None, max_length=5000)
    routing: Routing | None = None
    participants: list[TemplateParticipant] | None = Field(default=None, min_length=1, max_length=50)
    fields: list[FieldIn] | None = Field(default=None, max_length=500)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    reminders: Reminders | None = None


class SlotIn(BaseModel):
    label: str | None = Field(default=None, max_length=80)
    index: int | None = Field(default=None, ge=0, le=49)
    email: str = Field(max_length=320)
    name: str = Field(default="", max_length=200)
    auth_method: AuthMethod | None = None
    access_code: str | None = Field(default=None, max_length=64)
    phone: str | None = Field(default=None, max_length=32)
    private_message: str | None = Field(default=None, max_length=2000)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return clean_email(v)


class TemplateUseIn(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    message: str | None = Field(default=None, max_length=5000)
    participants: list[SlotIn] = Field(default_factory=list, max_length=50)
    prefill: dict[str, str] = Field(default_factory=dict)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    send: bool = False


class FromAgreementIn(BaseModel):
    agreement_id: str = Field(max_length=36)
    name: str | None = Field(default=None, max_length=255)


class BulkIn(BaseModel):
    template_id: str = Field(max_length=36)
    file_id: str = Field(min_length=32, max_length=32)  # the CSV in the upload store
    name: str = Field(default="", max_length=255)
    message: str | None = Field(default=None, max_length=5000)


class CounterSigner(BaseModel):
    email: str = Field(max_length=320)
    name: str = Field(default="", max_length=200)
    auth_method: Literal["email", "email_otp", "account"] = "email"

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return clean_email(v)


class WebFormIn(BaseModel):
    template_id: str = Field(max_length=36)
    name: str = Field(default="", max_length=255)
    counter_signers: list[CounterSigner] = Field(default_factory=list, max_length=20)
    password: str | None = Field(default=None, max_length=128)
    max_submissions: int | None = Field(default=None, ge=1, le=1_000_000)


class WebFormPatch(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    active: bool | None = None
    counter_signers: list[CounterSigner] | None = Field(default=None, max_length=20)
    password: str | None = Field(default=None, max_length=128)  # "" removes the password
    max_submissions: int | None = Field(default=None, ge=1, le=1_000_000)


# ---- recipients ------------------------------------------------------------------------------------


class CodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class FieldsIn(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class DelegateIn(BaseModel):
    email: str = Field(max_length=320)
    name: str = Field(default="", max_length=200)
    reason: str = Field(default="", max_length=2000)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return clean_email(v)


class FormStartIn(BaseModel):
    email: str = Field(max_length=320)
    name: str = Field(min_length=1, max_length=200)
    password: str | None = Field(default=None, max_length=128)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return clean_email(v)


class FormVerifyIn(BaseModel):
    verification_id: str = Field(max_length=36)
    code: str = Field(min_length=6, max_length=6)


# ---- workflows / branding --------------------------------------------------------------------------

_SLOT_KEY = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


class StepCondition(BaseModel):
    """Run the step only when a field filled in by an earlier step matches."""

    field: str = Field(min_length=1, max_length=80)
    op: Literal["eq", "neq", "contains"] = "eq"
    value: str = Field(default="", max_length=500)


class WorkflowStep(BaseModel):
    role: Role = "signer"
    recipient_slot: str = Field(min_length=1, max_length=80)
    auth_method: AuthMethod = "email"
    # Steps sharing an order run in parallel; omitted = the step's position (one after another).
    order: int | None = Field(default=None, ge=0, le=100)
    condition: StepCondition | None = None

    @field_validator("recipient_slot")
    @classmethod
    def _slot(cls, v: str) -> str:
        v = clean_text(v, 80)
        if not v:
            raise ValueError("recipient_slot is required")
        return v


class DocumentSlot(BaseModel):
    key: str | None = Field(default=None, max_length=40)
    label: str = Field(default="", max_length=120)
    template_id: str | None = Field(default=None, max_length=36)
    required: bool = True

    @field_validator("key")
    @classmethod
    def _key(cls, v: str | None) -> str | None:
        if v is not None and not _SLOT_KEY.match(v):
            raise ValueError("slot keys use letters, digits, - and _")
        return v


class WorkflowLocks(BaseModel):
    """Settings a sender cannot change when starting the workflow."""

    message: bool = False
    expiry: bool = False
    auth: bool = False


class PostActions(BaseModel):
    email_copies: list[str] = Field(default_factory=list, max_length=20)
    webhook_url: str | None = Field(default=None, max_length=2000)

    @field_validator("email_copies")
    @classmethod
    def _emails(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for e in v:
            e = clean_email(e)
            if e not in out:
                out.append(e)
        return out


class WorkflowIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    message: str = Field(default="", max_length=5000)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    steps: list[WorkflowStep] = Field(min_length=1, max_length=50)
    document_slots: list[DocumentSlot] = Field(min_length=1, max_length=10)
    locked: WorkflowLocks = Field(default_factory=WorkflowLocks)
    cc: list[str] = Field(default_factory=list, max_length=20)
    post_actions: PostActions = Field(default_factory=PostActions)

    @field_validator("cc")
    @classmethod
    def _cc(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for e in v:
            e = clean_email(e)
            if e not in out:
                out.append(e)
        return out


class WorkflowRecipient(BaseModel):
    email: str = Field(max_length=320)
    name: str = Field(default="", max_length=200)
    auth_method: AuthMethod | None = None
    access_code: str | None = Field(default=None, max_length=64)
    phone: str | None = Field(default=None, max_length=32)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return clean_email(v)


class WorkflowDocument(BaseModel):
    """What fills a document slot: the slot's template (default), a library doc or an upload."""

    include: bool = True
    template_id: str | None = Field(default=None, max_length=36)
    doc_id: str | None = Field(default=None, max_length=36)
    file_id: str | None = Field(default=None, max_length=32)


class WorkflowStartIn(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    documents: dict[str, WorkflowDocument] = Field(default_factory=dict)
    recipients: dict[str, WorkflowRecipient] = Field(default_factory=dict)
    prefill: dict[str, str] = Field(default_factory=dict)
    message: str | None = Field(default=None, max_length=5000)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    send: bool = True


class BrandingIn(BaseModel):
    scope: Literal["personal", "org"] = "personal"
    org_id: str | None = Field(default=None, max_length=36)
    company_name: str = Field(default="", max_length=200)
    accent_color: str = Field(default="", max_length=7)
    email_footer: str = Field(default="", max_length=1000)
    redirect_url: str = Field(default="", max_length=2000)
    logo_file_key: str | None = Field(default=None, max_length=64)  # "" removes the logo

    @field_validator("company_name")
    @classmethod
    def _single_line(cls, v: str) -> str:
        # Used in e-mail From display names and subjects: collapse CR/LF/tabs into single spaces.
        return re.sub(r"\s+", " ", v or "").strip()

    @field_validator("accent_color")
    @classmethod
    def _color(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not _HEX_COLOR.match(v):
            raise ValueError("accent_color must look like #1a2b3c")
        return v.lower()

    @field_validator("redirect_url")
    @classmethod
    def _redirect(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not re.match(r"^https?://[^\s/$.?#][^\s]*$", v, re.I):
            raise ValueError("redirect_url must be an http(s) address")
        return v
