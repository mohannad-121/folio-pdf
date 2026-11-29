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
