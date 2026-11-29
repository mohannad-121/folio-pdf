"""PDF work for agreements: page rendering, field flattening, the audit report and the seal."""

from __future__ import annotations

import base64
import binascii
import html
import io
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pymupdf
from sqlalchemy.orm import Session

from ..tools.edit import from_page_space, insert_fitted_text, place_image, to_page_space
from .core import esign_settings

log = logging.getLogger("folio.esign")

IMAGE_TYPES = ("signature", "initials", "stamp")
TEXT_TYPES = ("date_signed", "full_name", "email", "company", "title", "text", "dropdown")
FIELD_TYPES = (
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
)
INK = (0.06, 0.09, 0.32)  # dark blue, like a pen


# ---- reading -----------------------------------------------------------------------------------


def open_pdf_bytes(data: bytes) -> pymupdf.Document:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Not a readable PDF: {e}") from e
    if doc.needs_pass:
        doc.close()
        raise ValueError("Password-protected PDFs cannot be sent for signature. Remove the password first.")
    if doc.page_count < 1:
        doc.close()
        raise ValueError("The PDF has no pages.")
    return doc


def page_sizes(data: bytes) -> list[list[float]]:
    doc = open_pdf_bytes(data)
    try:
        return [[round(p.rect.width, 2), round(p.rect.height, 2)] for p in doc]
    finally:
        doc.close()


def render_page(path: Path, page_no: int, scale: float = 1.5) -> bytes:
    scale = max(0.2, min(3.0, float(scale)))
    doc = pymupdf.open(path)
    try:
        if page_no < 1 or page_no > doc.page_count:
            raise IndexError(page_no)
        pix = doc[page_no - 1].get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()


# ---- images ------------------------------------------------------------------------------------

_DATA_URL = re.compile(r"^data:image/(png|jpeg|jpg|webp|gif);base64,([A-Za-z0-9+/=\s]+)$")


def decode_image(data_url: str, max_bytes: int = 2 * 1024 * 1024) -> bytes:
    """Validate an image data URL and return clean PNG bytes (re-encoded: no metadata, no tricks)."""
    from PIL import Image

    m = _DATA_URL.match((data_url or "").strip())
    if not m:
        raise ValueError("Signature images must be PNG, JPEG, WebP or GIF data URLs.")
    try:
        raw = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError("The image data is not valid base64.") from e
    if len(raw) > max_bytes:
        raise ValueError(f"The image is too large (at most {max_bytes // 1024} KB).")
    try:
        img = Image.open(io.BytesIO(raw))
        if img.width * img.height > 16_000_000:
            raise ValueError("The image has too many pixels.")
        img.load()
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ValueError("The image could not be read.") from e
    img = img.convert("RGBA")
    img.thumbnail((1600, 1600))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


# Anything beyond Latin / Latin Extended / general punctuation needs real text shaping (Arabic joining,
# right-to-left order, Indic conjuncts) and glyphs the script fonts do not have.
_NEEDS_SHAPING = re.compile("[^\u0000-\u024f\u1e00-\u1eff\u2000-\u206f\u20a0-\u20bf]")


def _shaped_signature(text: str, style: str) -> bytes:
    """Render with MuPDF's HTML layout (HarfBuzz shaping, bidi, Noto fallback fonts), cropped to the ink."""
    from PIL import Image

    family = "sans-serif" if style == "sans" else "serif"
    slant = "italic" if style == "cursive" else "normal"
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=900, height=150)
        page.insert_htmlbox(
            page.rect,
            f'<div dir="auto" style="font-family:{family};font-style:{slant};font-size:64px;'
            f'color:#0f1752;text-align:center;white-space:nowrap">{html.escape(text)}</div>',
            scale_low=0,
        )
        pix = page.get_pixmap(dpi=144, alpha=True)
        img = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)
    finally:
        doc.close()
    box = img.getchannel("A").getbbox()
    if not box:
        raise ValueError("nothing rendered")
    pad = 8
    x0, y0, x1, y1 = box
    img = img.crop((max(0, x0 - pad), max(0, y0 - pad), min(img.width, x1 + pad), min(img.height, y1 + pad)))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def typed_signature(text: str, style: str = "cursive") -> bytes:
    """Render a typed name in a script font (the same renderer as the Sign tool); non-Latin names are shaped."""
    from ..tools.sign import SignatureImageRequest, render_signature

    style = style if style in ("cursive", "serif", "sans") else "cursive"
    text = text[:120]
    if _NEEDS_SHAPING.search(text):
        try:
            return _shaped_signature(text, style)
        except Exception as e:  # noqa: BLE001 - fall back to the plain renderer
            log.warning("shaped signature rendering failed: %s", e)
    return render_signature(SignatureImageRequest(kind="type", text=text, font=style, color="#0f1752"))


# ---- flattening ----------------------------------------------------------------------------------


@dataclass
class FlatField:
    type: str
    page: int
    rect: list[float]
    value: str
    options: list = field(default_factory=list)
    anchor: bool = False
    font_size: float = 0
    image: bytes | None = None
    attachment: tuple[str, bytes] | None = None  # (file name, data)


def _font_size(f: FlatField, rect: pymupdf.Rect) -> float:
    if f.font_size and f.font_size > 0:
        return float(f.font_size)
    return max(6.0, min(12.0, rect.height * 0.62))


def _line(page: pymupdf.Page, a: tuple[float, float], b: tuple[float, float], width: float) -> None:
    pa = to_page_space(page, pymupdf.Point(*a))
    pb = to_page_space(page, pymupdf.Point(*b))
    page.draw_line(pa, pb, color=INK, width=width)


def _check(page: pymupdf.Page, r: pymupdf.Rect) -> None:
    w = max(0.8, min(r.width, r.height) / 9)
    _line(page, (r.x0 + r.width * 0.18, r.y0 + r.height * 0.55), (r.x0 + r.width * 0.42, r.y0 + r.height * 0.8), w)
    _line(page, (r.x0 + r.width * 0.42, r.y0 + r.height * 0.8), (r.x0 + r.width * 0.84, r.y0 + r.height * 0.2), w)


def _radio(page: pymupdf.Page, r: pymupdf.Rect, f: FlatField) -> None:
    opts = [str(o) for o in (f.options or [])] or [f.value]
    row = r.height / max(1, len(opts))
    for i, opt in enumerate(opts):
        cy = r.y0 + row * (i + 0.5)
        rad = max(2.5, min(row * 0.32, 7))
        c = to_page_space(page, pymupdf.Point(r.x0 + rad + 1, cy))
        page.draw_circle(c, rad, color=INK, width=0.8)
        if opt == f.value:
            page.draw_circle(c, rad * 0.55, color=INK, fill=INK)
        label = pymupdf.Rect(r.x0 + rad * 2 + 5, cy - row / 2, r.x1, cy + row / 2)
        insert_fitted_text(page, label, opt, min(11, row * 0.6), "helv", (0.1, 0.1, 0.1), shrink=True, min_size=5)


def _redact_tags(page: pymupdf.Page, rects: list[pymupdf.Rect]) -> int:
    """Mark only the ``{{tag}}`` words that an anchored field sits on, never surrounding content.

    Field rects are larger than the tag (default field size grows up and to the right of it), so the
    redaction is limited to the exact character span of each matching tag inside the word box.
    """
    marked = 0
    for w in page.get_text("words"):
        text = w[4]
        m = _TAG.search(text)
        if not m:
            continue
        box = pymupdf.Rect(w[:4])
        view = from_page_space(page, box)
        if not any(view.intersects(r) for r in rects):
            continue
        hits = [q.rect for q in page.search_for(m.group(0), clip=box, quads=True)] if m.group(0) != text else []
        for target in hits or [box]:
            page.add_redact_annot(target, fill=None)
            marked += 1
    return marked


def flatten(src: bytes, fields: list[FlatField], *, title: str = "", subject: str = "") -> bytes:
    """Burn every value into the page content (images, text, marks); embed attachments."""
    doc = open_pdf_bytes(src)
    try:
        anchors: dict[int, list[pymupdf.Rect]] = {}
        for f in fields:
            if f.anchor and 1 <= f.page <= doc.page_count:
                anchors.setdefault(f.page, []).append(pymupdf.Rect(f.rect))
        for pno, rects in anchors.items():  # remove the {{text tags}} the fields were placed on
            page = doc[pno - 1]
            if _redact_tags(page, rects):
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=0)
        for f in fields:
            if not (1 <= f.page <= doc.page_count):
                continue
            page = doc[f.page - 1]
            r = pymupdf.Rect(f.rect).normalize()
            if r.is_empty:
                continue
            if f.type in IMAGE_TYPES:
                if f.image:
                    place_image(page, r, stream=f.image, keep=True)
            elif f.type == "checkbox":
                if f.value in ("true", "1", "yes", "on"):
                    _check(page, r)
            elif f.type == "radio":
                if f.value:
                    _radio(page, r, f)
            elif f.type == "attachment":
                if f.attachment:
                    name, data = f.attachment
                    doc.embfile_add(name[:100] or "attachment", data, filename=name[:200], desc="E-sign attachment")
                    insert_fitted_text(
                        page, r, f"Attachment: {name}", _font_size(f, r), "helv", INK, shrink=True, min_size=5
                    )
            elif f.value:
                insert_fitted_text(page, r, f.value, _font_size(f, r), "helv", INK, shrink=True, min_size=5)
        meta = dict(doc.metadata or {})
        meta.update({"producer": "AM PDF Editor e-sign", "subject": subject or meta.get("subject") or ""})
        if title:
            meta["title"] = title
        doc.set_metadata(meta)
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


def combine(first: bytes, second: bytes) -> bytes:
    a = pymupdf.open(stream=first, filetype="pdf")
    b = pymupdf.open(stream=second, filetype="pdf")
    try:
        a.insert_pdf(b)
        return a.tobytes(garbage=3, deflate=True)
    finally:
        a.close()
        b.close()


# ---- audit report ---------------------------------------------------------------------------------

_CSS = """
* { font-family: sans-serif; }
body { font-size: 9pt; color: #1f2937; }
h1 { font-size: 17pt; color: #111827; margin: 0 0 4pt 0; }
h2 { font-size: 11pt; color: #111827; margin: 12pt 0 4pt 0; }
p { margin: 0 0 3pt 0; }
.muted { color: #6b7280; }
.mono { font-family: monospace; font-size: 7.5pt; }
table { border-collapse: collapse; width: 100%; }
th { text-align: left; background-color: #f3f4f6; font-size: 8pt; padding: 3pt; }
td { font-size: 8pt; padding: 3pt; border-bottom: 1px solid #e5e7eb; vertical-align: top; }
"""


def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _utc(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC") if dt else "-"


def audit_report(info: dict, participants: list[dict], events: list[dict]) -> bytes:
    """Render the Audit Report (Acrobat Sign's "audit trail") as a PDF with pymupdf.Story."""
    rows_p = "".join(
        f"<tr><td>{_e(p['role_label'])}</td><td>{_e(p['name'])}<br/><span class='muted'>{_e(p['email'])}</span></td>"
        f"<td>{_e(p['auth'])}</td><td>{_e(p['status'])}</td><td>{_e(p['acted_at'])}</td>"
        f"<td>{_e(p['ip'])}</td></tr>"
        for p in participants
    )
    rows_e = "".join(
        f"<tr><td>{_e(ev['at'])}</td><td><b>{_e(ev['event'])}</b><br/>{_e(ev['detail'])}</td>"
        f"<td>{_e(ev['email'])}</td><td>{_e(ev['ip'])}<br/><span class='muted'>{_e(ev['user_agent'])}</span></td></tr>"
        for ev in events
    )
    body = f"""
<h1>Audit report</h1>
<p class="muted">AM PDF Editor e-signature. All times are UTC.</p>
<h2>Agreement</h2>
<table>
<tr><td width="28%">Name</td><td>{_e(info["name"])}</td></tr>
<tr><td>Agreement ID</td><td class="mono">{_e(info["id"])}</td></tr>
<tr><td>Status</td><td>{_e(info["status"])}</td></tr>
<tr><td>Sender</td><td>{_e(info["sender"])}</td></tr>
<tr><td>Document</td><td>{_e(info["document"])} ({_e(info["pages"])} pages)</td></tr>
<tr><td>Created</td><td>{_e(info["created"])}</td></tr>
<tr><td>Sent</td><td>{_e(info["sent"])}</td></tr>
<tr><td>Completed</td><td>{_e(info["completed"])}</td></tr>
<tr><td>Routing</td><td>{_e(info["routing"])}</td></tr>
<tr><td>Original document SHA-256</td><td class="mono">{_e(info["original_sha256"])}</td></tr>
<tr><td>Signed document SHA-256</td><td class="mono">{_e(info["signed_sha256"])}</td></tr>
<tr><td>Certificate seal</td><td>{_e(info["seal"])}</td></tr>
<tr><td>Audit hash chain head</td><td class="mono">{_e(info["chain_head"])}</td></tr>
</table>
<h2>Participants</h2>
<table><tr><th>Role</th><th>Participant</th><th>Authentication</th><th>Result</th><th>When</th><th>IP address</th></tr>
{rows_p}</table>
<h2>Events</h2>
<table><tr><th width="19%">Time</th><th>Event</th><th width="24%">Email</th><th width="24%">IP / user agent</th></tr>
{rows_e}</table>
<p class="muted" style="margin-top:10pt">Each event is chained to the previous one with SHA-256
(hash = sha256(previous hash + event)); the head above changes if any event is altered, removed or
reordered. The signed document hash identifies the exact file this report describes.</p>
"""
    story = pymupdf.Story(html=f"<body>{body}</body>", user_css=_CSS)
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (42, 42, -42, -48)
    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    doc = pymupdf.open(stream=buf.getvalue(), filetype="pdf")
    try:
        total = doc.page_count
        for i, page in enumerate(doc, start=1):
            page.insert_text(
                (42, page.rect.height - 26),
                f"Audit report  {info['id']}  page {i} of {total}",
                fontsize=7,
                color=(0.45, 0.45, 0.45),
            )
        doc.set_metadata({"title": f"Audit report - {info['name']}", "producer": "AM PDF Editor e-sign"})
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


# ---- certificate seal ------------------------------------------------------------------------------


def seal(db: Session, data: bytes, name: str) -> tuple[bytes | None, str]:
    """Apply the organisation's digital ID (``FOLIO_ESIGN_SEAL_ID``) as an invisible certificate seal.

    Returns ``(sealed bytes or None, a note for the audit report)``. Never raises.
    """
    if not esign_settings.seal_id:
        return None, "not applied (no organisation digital ID configured: set FOLIO_ESIGN_SEAL_ID)"
    try:
        from ..models.certificates import DigitalId
        from ..storage import store
        from ..tools import certificates as certs
    except Exception as e:  # noqa: BLE001
        return None, f"not applied (certificate module unavailable: {e})"
    try:
        row = db.get(DigitalId, esign_settings.seal_id)
        if row is None:
            return None, "not applied (the configured seal digital ID was not found)"
        ident = certs.load_identity(db, row.owner, row.id, esign_settings.seal_password or None, None)
        sf = store.save_bytes(data, name)
        opts = certs.SigningOptions(
            visible=False,
            reason="Electronic seal: completed agreement",
            timestamp_url="none",
            field_name="FolioEsignSeal",
        )
        res = certs.sign_document(
            sf.file_id,
            opts,
            ident,
            [],
            heading="Electronically sealed by",
            default_field="FolioEsignSeal",
            suffix="-sealed",
        )
        out = store.path(res.outputs[0].file_id).read_bytes()
        store.delete(sf.file_id)
        store.delete(res.outputs[0].file_id)
        return out, f"applied by {ident.common_name} (PAdES, digital ID {row.name})"
    except Exception as e:  # noqa: BLE001 - a broken seal must not block completion
        detail = getattr(e, "detail", None) or str(e)
        log.warning("E-sign seal failed: %s", detail)
        return None, f"not applied ({str(detail)[:160]})"


# ---- field detection -------------------------------------------------------------------------------

_TAG = re.compile(
    r"\{\{\s*(sig|signature|init|initials|date|date_signed|name|full_name|email|company|title|text|check|checkbox"
    r"|stamp|attach|attachment)\s*[_:]?\s*(\d{0,2})\s*\}\}",
    re.IGNORECASE,
)
_ALIAS = {
    "sig": "signature",
    "init": "initials",
    "date": "date_signed",
    "name": "full_name",
    "check": "checkbox",
    "attach": "attachment",
}
_SIZE = {
    "signature": (170, 40),
    "initials": (60, 30),
    "stamp": (110, 110),
    "date_signed": (110, 20),
    "checkbox": (14, 14),
    "attachment": (160, 20),
}
_LABEL_LINE = re.compile(r"(?i)^(signature|sign here|signed|initials?|date|name|print name)\s*[:_]*\s*$")


def detect(data: bytes) -> list[dict]:
    """Suggest fields: ``{{sig1}}``-style text tags first, then the forms detector / 'Signature:' lines."""
    doc = open_pdf_bytes(data)
    out: list[dict] = []
    try:
        for page in doc:
            taken: list[pymupdf.Rect] = []
            for w in page.get_text("words"):
                m = _TAG.search(w[4])
                if not m:
                    continue
                kind = _ALIAS.get(m.group(1).lower(), m.group(1).lower())
                who = max(1, int(m.group(2) or 1))
                word = from_page_space(page, pymupdf.Rect(w[:4]))
                fw, fh = _SIZE.get(kind, (160, 20))
                fh = max(fh, word.height)
                r = pymupdf.Rect(word.x0, word.y1 - fh, word.x0 + max(fw, word.width), word.y1) & page.rect
                taken.append(word)
                out.append(
                    {
                        "type": kind,
                        "page": page.number + 1,
                        "rect": [round(v, 2) for v in r],
                        "participant": who - 1,
                        "source": "tag",
                        "anchor": True,
                        "label": m.group(0),
                    }
                )
            out.extend(_heuristic(page, taken))
    finally:
        doc.close()
    return out


def _heuristic(page: pymupdf.Page, taken: list[pymupdf.Rect]) -> list[dict]:
    found: list[dict] = []
    try:
        from ..tools.forms_advanced import DetectRequest, detect_fields_on_page

        req = DetectRequest(file_id="0" * 32, detect_checkboxes=True, detect_signatures=True, detect_dates=True)
        for p in detect_fields_on_page(page, req):
            r = pymupdf.Rect(p["rect"])
            if any(r.intersects(t) for t in taken):
                continue
            kind = {"signature": "signature", "date": "date_signed", "checkbox": "checkbox"}.get(p["type"], "text")
            found.append(
                {
                    "type": kind,
                    "page": page.number + 1,
                    "rect": [round(v, 2) for v in r],
                    "participant": 0,
                    "source": "detector",
                    "anchor": False,
                    "label": p.get("label") or "",
                }
            )
        return found
    except Exception as e:  # noqa: BLE001 - fall back to simple label lines
        log.debug("forms detector unavailable (%s); using label lines", e)
    for b in page.get_text("dict")["blocks"]:
        for line in b.get("lines", []):
            text = "".join(s["text"] for s in line["spans"]).strip()
            if not _LABEL_LINE.match(text):
                continue
            lr = from_page_space(page, pymupdf.Rect(line["bbox"]))
            low = text.lower()
            kind = (
                "signature"
                if "sign" in low
                else "initials"
                if "initial" in low
                else ("date_signed" if "date" in low else "full_name")
            )
            fw, fh = _SIZE.get(kind, (160, 20))
            r = pymupdf.Rect(lr.x1 + 4, lr.y1 - fh, lr.x1 + 4 + fw, lr.y1) & page.rect
            if not r.is_empty:
                found.append(
                    {
                        "type": kind,
                        "page": page.number + 1,
                        "rect": [round(v, 2) for v in r],
                        "participant": 0,
                        "source": "label",
                        "anchor": False,
                        "label": text,
                    }
                )
    return found


def value_json(value: str) -> dict:
    try:
        v = json.loads(value)
        return v if isinstance(v, dict) else {}
    except (TypeError, ValueError):
        return {}
