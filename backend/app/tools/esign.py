"""E-signature agreements (Acrobat Sign): send documents to others for signature.

Senders compose an agreement from a library document (or an upload, which is imported into the
library), add participants with roles (signer, approver, acceptor, form filler, certified recipient,
CC, delegator), an authentication method each (email link, access code, email or SMS one-time code,
AM PDF Editor account) and fields placed on the pages, and pick sequential, parallel or hybrid (staged)
routing. Recipients open a personal link (``{public_url}/sign/<token>``), verify, consent to
electronic records, fill their fields and finish; the next stage is notified automatically. When the
last participant finishes, every value is flattened into the PDF, an audit report with a SHA-256 hash
chain over every event is produced, an organisation certificate seal is applied when configured
(``FOLIO_ESIGN_SEAL_ID`` / ``FOLIO_ESIGN_SEAL_PASSWORD``), both documents are saved to the sender's
library and everyone receives the result.

Also: templates (reusable documents with role slots), bulk send from a CSV, public web forms,
reminders and expiry (background sweep, plus ``POST /maintenance/run``), per-agreement webhooks
(``callback_url``, signed like job webhooks). Implementation lives in :mod:`app.esign`.

Tiers: sending is Pro (Plus can send ``FOLIO_ESIGN_PLUS_MONTHLY_LIMIT`` = 5 per month), templates
Pro, bulk send Pro (up to ``FOLIO_ESIGN_BULK_CAP_PRO`` = 100 recipients per batch; Max up to
``FOLIO_ESIGN_BULK_CAP_MAX`` = 1000) and web forms Max. Recipient and public web-form endpoints are
free, unauthenticated (token-gated), rate limited and do not count as tasks.
"""

from __future__ import annotations

# Importing the route modules registers their routes on the shared router.
from ..esign import manage, recipient, sender  # noqa: F401
from ..esign.api import router

_P = "/api/esign"

TOOL_TIERS: dict[str, str] = {
    "esign-send": "plus",  # Plus: 5 agreements a month; Pro and Max: unlimited (enforced in the endpoint)
    "esign-drafts": "plus",
    "esign-templates": "pro",
    "esign-bulk": "pro",
    "esign-webforms": "max",
    "esign-recipient": "free",
    "esign-maintenance": "free",
    **manage.WORKFLOW_TOOL_TIERS,
}
TOOL_LABELS: dict[str, str] = {
    "esign-send": "Sending documents for signature",
    "esign-drafts": "E-signature agreements",
    "esign-templates": "E-signature templates",
    "esign-bulk": "Bulk send for signature",
    "esign-webforms": "Signing web forms",
    "esign-recipient": "Signing a document",
    "esign-maintenance": "E-signature reminders",
    **manage.WORKFLOW_TOOL_LABELS,
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    **{
        (m, _P + p): "esign-drafts"
        for m, p in [
            ("POST", "/agreements"),
            ("PUT", "/agreements/{agreement_id}"),
            ("DELETE", "/agreements/{agreement_id}"),
            ("POST", "/agreements/{agreement_id}/detect-fields"),
            ("POST", "/agreements/{agreement_id}/remind"),
            ("POST", "/agreements/{agreement_id}/cancel"),
            ("POST", "/agreements/{agreement_id}/replace-participant"),
        ]
    },
    ("POST", _P + "/agreements/{agreement_id}/send"): "esign-send",
    **{
        (m, _P + p): "esign-templates"
        for m, p in [
            ("POST", "/templates"),
            ("POST", "/templates/from-agreement"),
            ("PUT", "/templates/{template_id}"),
            ("DELETE", "/templates/{template_id}"),
            ("POST", "/templates/{template_id}/use"),
        ]
    },
    ("POST", _P + "/bulk"): "esign-bulk",
    **{
        (m, _P + p): "esign-webforms"
        for m, p in [
            ("POST", "/webforms"),
            ("PATCH", "/webforms/{webform_id}"),
            ("DELETE", "/webforms/{webform_id}"),
        ]
    },
    **{
        ("POST", _P + p): "esign-recipient"
        for p in [
            "/sign/{token}/otp",
            "/sign/{token}/verify",
            "/sign/{token}/consent",
            "/sign/{token}/fields",
            "/sign/{token}/fields/{field_id}/attachment",
            "/sign/{token}/submit",
            "/sign/{token}/decline",
            "/sign/{token}/delegate",
            "/form/{token}/start",
            "/form/{token}/verify",
        ]
    },
    ("POST", _P + "/maintenance/run"): "esign-maintenance",
    **manage.WORKFLOW_ROUTE_TOOLS,
}
NON_TASK_TOOLS: set[str] = {
    "esign-drafts",
    "esign-templates",
    "esign-webforms",
    "esign-recipient",
    "esign-maintenance",
    *manage.WORKFLOW_NON_TASK,
}
FEATURES: dict[str, list[str]] = {
    "plus": ["Send 5 documents a month for e-signature, with tracking and an audit trail"],
    "pro": [
        "Unlimited e-signature requests, signing order, reminders and reusable templates",
        "Bulk send for signature to up to 100 recipients from a CSV",
        *manage.WORKFLOW_FEATURES["pro"],
    ],
    "max": ["Bulk send to up to 1,000 recipients at once and public signing web forms"],
}

__all__ = ["router"]
