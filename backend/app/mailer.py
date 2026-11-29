"""Outgoing email shared by every feature (share links, signature requests, invitations...).

Configure SMTP with ``FOLIO_SMTP_HOST`` / ``_PORT`` / ``_USER`` / ``_PASSWORD`` / ``_FROM`` and
``FOLIO_SMTP_SECURITY`` (``starttls`` | ``ssl`` | ``none``). Without a host, messages are not sent:
they are written to ``<data_dir>/outbox/*.eml`` and :func:`send` returns ``delivered=False`` so the
caller can show the link to copy instead. Tests read :func:`outbox` to assert what would be sent.
"""

from __future__ import annotations

import logging
import re
import smtplib
import ssl
import time
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from .config import settings

log = logging.getLogger("folio.mail")

_EMAIL_RE = re.compile(r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]+$")


class MailSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_SMTP_", env_file=".env", extra="ignore")

    host: str = ""
    port: int = 587
    user: str = ""
    password: str = ""
    security: Literal["starttls", "ssl", "none"] = "starttls"
    sender: str = "AM PDF Editor <no-reply@localhost>"  # FOLIO_SMTP_SENDER
    timeout: float = 20.0


mail_settings = MailSettings()


@dataclass
class Attachment:
    filename: str
    data: bytes
    mime: str = "application/pdf"


@dataclass
class SendResult:
    delivered: bool
    message_id: str
    outbox_path: str | None = None
    error: str | None = None


def is_valid_email(addr: str) -> bool:
    return bool(addr) and len(addr) <= 320 and bool(_EMAIL_RE.match(addr.strip()))


def enabled() -> bool:
    return bool(mail_settings.host.strip())


def outbox_dir() -> Path:
    d = settings.data_dir / "outbox"
    d.mkdir(parents=True, exist_ok=True)
    return d


def outbox() -> list[Path]:
    """Messages written instead of sent (newest last)."""
    return sorted(outbox_dir().glob("*.eml"), key=lambda p: p.stat().st_mtime)


def _strip_header(value: str) -> str:
    # Header injection guard: no CR/LF in anything that becomes a header.
    return re.sub(r"[\r\n]+", " ", value or "").strip()


def build_message(
    to: str | list[str],
    subject: str,
    text: str,
    html: str | None = None,
    reply_to: str | None = None,
    sender_name: str | None = None,
    attachments: list[Attachment] | None = None,
) -> EmailMessage:
    recipients = [to] if isinstance(to, str) else list(to)
    bad = [r for r in recipients if not is_valid_email(r)]
    if bad or not recipients:
        raise ValueError(f"Invalid email address: {', '.join(bad) or '(none)'}")
    msg = EmailMessage()
    sender = mail_settings.sender
    if sender_name:
        # "Alice via AM PDF Editor <no-reply@...>": keep the configured address, show who sent it.
        addr = re.search(r"<([^>]+)>", sender)
        sender = formataddr((f"{_strip_header(sender_name)} via AM PDF Editor", addr.group(1) if addr else sender))
    msg["From"] = sender
    msg["To"] = ", ".join(_strip_header(r) for r in recipients)
    msg["Subject"] = _strip_header(subject)[:300]
    msg["Message-ID"] = make_msgid(domain="folio.local")
    if reply_to and is_valid_email(reply_to):
        msg["Reply-To"] = _strip_header(reply_to)
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    for a in attachments or []:
        maintype, _, subtype = a.mime.partition("/")
        msg.add_attachment(
            a.data, maintype=maintype or "application", subtype=subtype or "octet-stream", filename=a.filename
        )
    return msg


def send(
    to: str | list[str],
    subject: str,
    text: str,
    html: str | None = None,
    reply_to: str | None = None,
    sender_name: str | None = None,
    attachments: list[Attachment] | None = None,
) -> SendResult:
    """Send one message. Never raises for delivery problems: check ``SendResult.delivered``.

    Raises ``ValueError`` for an invalid recipient so callers can return a 400.
    Blocking: call from a worker thread (FastAPI sync endpoints already are).
    """
    msg = build_message(to, subject, text, html, reply_to, sender_name, attachments)
    mid = msg["Message-ID"]
    if not enabled():
        path = outbox_dir() / f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}.eml"
        path.write_bytes(bytes(msg))
        log.info("SMTP not configured; wrote %s to %s", mid, path.name)
        return SendResult(delivered=False, message_id=mid, outbox_path=str(path))
    s = mail_settings
    try:
        if s.security == "ssl":
            ctx = ssl.create_default_context()
            server: smtplib.SMTP = smtplib.SMTP_SSL(s.host, s.port, timeout=s.timeout, context=ctx)
        else:
            server = smtplib.SMTP(s.host, s.port, timeout=s.timeout)
        with server:
            if s.security == "starttls":
                server.starttls(context=ssl.create_default_context())
            if s.user:
                server.login(s.user, s.password)
            server.send_message(msg)
        return SendResult(delivered=True, message_id=mid)
    except (OSError, smtplib.SMTPException) as e:
        log.warning("Sending %s failed: %s", mid, e)
        return SendResult(delivered=False, message_id=mid, error=str(e))
