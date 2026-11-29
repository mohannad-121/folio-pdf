"""Comments & review: Acrobat's Comment panel as an API.

PDF comment mechanics (ISO 32000-1, 12.5.6):

* Every *markup* annotation (``Text``, ``FreeText``, ``Highlight``, ``Square``, ``Caret``, ``Stamp``,
  ``FileAttachment``, ``Sound``, ...) is a comment. ``/T`` is the author, ``/Subj`` the subject,
  ``/Contents`` (and the rich-text ``/RC``) the note, ``/CreationDate`` and ``/M`` the timestamps and
  ``/NM`` a unique name that XFDF uses to link annotations.
* **Replies** are ``Text`` annotations with ``/IRT`` (in reply to) pointing at their parent and
  ``/RT /R``. Acrobat draws them inside the parent's thread, never on the page.
* **Review states** are also ``Text`` annotations with ``/IRT`` -> the comment, ``/StateModel``
  ``(Review)`` or ``(Marked)`` and ``/State`` (``Accepted``, ``Rejected``, ``Cancelled``, ``Completed``,
  ``None`` / ``Marked``, ``Unmarked``). They are hidden (``/F 30``); the newest one wins.
* **Groups** are annotations with ``/IRT`` -> the group leader and ``/RT /Group``; Acrobat moves and
  lists them as one comment (e.g. *Replace Text* = a ``Caret`` leader + a grouped ``StrikeOut``).
* Callouts are ``FreeText`` with ``/IT /FreeTextCallout`` and a ``/CL`` leader line; clouds are
  ``Square``/``Polygon`` with a border effect ``/BE << /S /C /I 1 >>``.

Everything is edited in place with PyMuPDF and saved with ``garbage=1`` (unused objects are dropped,
object numbers are *not* renumbered) so the xrefs a client got from ``GET /api/comments/{file_id}``
stay valid on every output of this module. XFDF/FDF interchange follows Adobe's XFDF 3.0 spec, and
revision migration copies annotation objects verbatim with pikepdf.
"""

from __future__ import annotations

import csv
import html
import io
import math
import re
import uuid
import wave
import zlib
from collections import Counter
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import pikepdf
import pymupdf
from fastapi import APIRouter, HTTPException, Query
from lxml import etree
from pydantic import BaseModel, Field, field_validator

from ..pdfutil import file_out, open_pdf, require_pdf, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import store
from .edit import (
    UNICODE_TTF_CANDIDATES,
    disp_list,
    find_font_file,
    from_page_space,
    hex_to_rgb,
    needs_fallback_font,
    rgb_to_hex,
    to_page_space,
)

router = APIRouter(prefix="/api/comments", tags=["comments"])

# ---- plan metadata (merged into app.plans by routers.register_all) --------------------------

TOOL_TIERS: dict[str, str] = {
    "list-comments": "free",
    "comment-reply": "free",
    "comment-update": "free",
    "comment-delete": "free",
    "comment-state": "free",
    "comment-read-state": "free",
    "comment-group": "plus",
    "add-comment": "plus",
    "comments-summary": "plus",
    "export-comments": "plus",
    "import-comments": "plus",
    "set-comment-author": "plus",
    "migrate-comments": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "list-comments": "Comment list",
    "comment-reply": "Replying to comments",
    "comment-update": "Editing comments",
    "comment-delete": "Deleting comments",
    "comment-state": "Review status",
    "comment-read-state": "Marking comments read",
    "comment-group": "Grouping comments",
    "add-comment": "Advanced comment tools",
    "comments-summary": "Comment summaries",
    "export-comments": "Exporting comments (XFDF/FDF)",
    "import-comments": "Importing comments (XFDF/FDF)",
    "set-comment-author": "Changing comment authors",
    "migrate-comments": "Migrating comments between revisions",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/comments/list"): "list-comments",
    ("POST", "/api/comments/reply"): "comment-reply",
    ("POST", "/api/comments/update"): "comment-update",
    ("POST", "/api/comments/delete"): "comment-delete",
    ("POST", "/api/comments/state"): "comment-state",
    ("POST", "/api/comments/resolve"): "comment-state",
    ("POST", "/api/comments/read-state"): "comment-read-state",
    ("POST", "/api/comments/group"): "comment-group",
    ("POST", "/api/comments/ungroup"): "comment-group",
    ("POST", "/api/comments/add"): "add-comment",
    ("POST", "/api/comments/summary"): "comments-summary",
    ("POST", "/api/comments/export"): "export-comments",
    ("POST", "/api/comments/import"): "import-comments",
    ("POST", "/api/comments/set-author"): "set-comment-author",
    ("POST", "/api/comments/migrate"): "migrate-comments",
}
MULTI_INPUT_TOOLS: set[str] = {"migrate-comments"}
NON_TASK_TOOLS: set[str] = {"list-comments", "comment-read-state"}
FEATURES: dict[str, list[str]] = {
    "plus": [
        "Callouts, clouds, insert/replace text, file and sound comments, comment summaries, XFDF/FDF import & export"
    ],
    "pro": ["Migrate comments between document revisions"],
}

# ---- constants -------------------------------------------------------------------------------

NON_MARKUP = {"Widget", "Link", "Popup", "Screen", "Movie", "PrinterMark", "TrapNet", "Watermark", "3D", "RichMedia"}
FLAG_BITS = {
    "invisible": 1,
    "hidden": 2,
    "print": 4,
    "nozoom": 8,
    "norotate": 16,
    "noview": 32,
    "readonly": 64,
    "locked": 128,
    "togglenoview": 256,
    "lockedcontents": 512,
}
REPLY_FLAGS = FLAG_BITS["print"] | FLAG_BITS["nozoom"] | FLAG_BITS["norotate"]  # 28, like Acrobat
STATE_FLAGS = REPLY_FLAGS | FLAG_BITS["hidden"]  # 30: state annotations are never drawn
ReviewState = Literal["None", "Accepted", "Rejected", "Cancelled", "Completed"]
REVIEW_STATES = ("None", "Accepted", "Rejected", "Cancelled", "Completed")
MARKED_STATES = ("Marked", "Unmarked")
TEXT_ICONS = ("Comment", "Help", "Insert", "Key", "NewParagraph", "Note", "Paragraph")
FILE_ICONS = ("PushPin", "Paperclip", "Graph", "Tag")
SOUND_ICONS = ("Speaker", "Mic")
STAMP_NAMES = (
    "Approved", "AsIs", "Confidential", "Departmental", "Experimental", "Expired", "Final", "ForComment",
    "ForPublicRelease", "NotApproved", "NotForPublicRelease", "Sold", "TopSecret", "Draft",
)  # PyMuPDF's add_stamp_annot index order
LINE_ENDS = ("None", "Square", "Circle", "Diamond", "OpenArrow", "ClosedArrow", "Butt", "ROpenArrow",
             "RClosedArrow", "Slash")  # == PDF_ANNOT_LE_* values 0..9
TEXT_MARKUPS = ("Highlight", "Underline", "StrikeOut", "Squiggly")
XFDF_NS = "http://ns.adobe.com/xfdf/"
XML_NS = "http://www.w3.org/XML/1998/namespace"
XFDF_ELEMENTS = {
    "Text": "text", "FreeText": "freetext", "Line": "line", "Square": "square", "Circle": "circle",
    "Polygon": "polygon", "PolyLine": "polyline", "Highlight": "highlight", "Underline": "underline",
    "Squiggly": "squiggly", "StrikeOut": "strikeout", "Stamp": "stamp", "Caret": "caret", "Ink": "ink",
    "FileAttachment": "fileattachment", "Sound": "sound", "Redact": "redact",
}
XFDF_SUBTYPES = {v: k for k, v in XFDF_ELEMENTS.items()}
BORDER_STYLES = {"S": "solid", "D": "dash", "B": "bevelled", "I": "inset", "U": "underline"}
BORDER_STYLE_NAMES = {v: k for k, v in BORDER_STYLES.items()}
DEFAULT_SUBJECTS = {
    "callout": "Callout",
    "cloud": "Cloud",
    "insert-text": "Inserted Text",
    "replace-text": "Replace Text",
    "delete-text": "Cross-Out",
    "file": "File Attachment",
    "sound": "Sound",
    "text-box": "Text Box",
    "polygon": "Polygon",
    "polyline": "Polygonal Line",
    "stamp": "Stamp",
    "note": "Sticky Note",
}
TYPE_LABELS = {
    "note": "Sticky Note", "reply": "Reply", "callout": "Callout", "text-box": "Text Box", "typewriter": "Typewriter",
    "highlight": "Highlight", "underline": "Underline", "strikeout": "Strikethrough", "squiggly": "Squiggly",
    "delete-text": "Cross-Out", "insert-text": "Inserted Text", "replace-text": "Replace Text",
    "rectangle": "Rectangle", "ellipse": "Oval", "cloud": "Cloud", "polygon": "Polygon", "polyline": "Polygonal Line",
    "line": "Line", "arrow": "Arrow", "ink": "Pencil", "stamp": "Stamp", "file": "File Attachment", "sound": "Sound",
    "redact": "Redaction",
}

Rect4 = tuple[float, float, float, float]
Point2 = tuple[float, float]


# ---- small helpers -------------------------------------------------------------------------


def _bad(msg: str, code: int = 400) -> HTTPException:
    return HTTPException(status_code=code, detail=msg)


def _pdf_now() -> str:
    return "D:" + datetime.now(UTC).strftime("%Y%m%d%H%M%S") + "+00'00'"


_PDF_DATE = re.compile(r"(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?\s*(?:([+\-Zz])(\d{2})?'?(\d{2})?'?)?")


def parse_pdf_date(s: str | None) -> datetime | None:
    """``D:YYYYMMDDHHmmSS+HH'mm'`` (any suffix may be missing) -> aware datetime; None when unparsable."""
    if not s:
        return None
    m = _PDF_DATE.match(s.strip())
    if not m:
        return None
    y, mo, d, h, mi, sec, sign, oh, om = m.groups()
    try:
        tz = UTC
        if sign in ("+", "-"):
            off = timedelta(hours=int(oh or 0), minutes=int(om or 0))
            tz = timezone(off if sign == "+" else -off)
        return datetime(int(y), int(mo or 1), int(d or 1), int(h or 0), int(mi or 0), int(sec or 0), tzinfo=tz)
    except ValueError:
        return None


def _iso(s: str | None) -> str | None:
    dt = parse_pdf_date(s)
    return dt.isoformat() if dt else None


def _to_pdf_date(s: str | None) -> str | None:
    """Accept a PDF date or an ISO-8601 timestamp; return a PDF date string."""
    if not s:
        return None
    s = s.strip()
    if s.startswith("D:"):
        return s if parse_pdf_date(s) else None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        # Only bare digit runs (PDF-style dates without the D: prefix) fall back to the PDF parser;
        # anything ISO-looking that fromisoformat rejected (e.g. month 13) is invalid.
        if not re.fullmatch(r"\d{4,14}(?:[Zz]|[+\-]\d{2}'?(?:\d{2}'?)?)?", s):
            return None
        dt = parse_pdf_date(s)
        if dt is None:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    off = dt.utcoffset() or timedelta()
    mins = int(off.total_seconds() // 60)
    sign = "+" if mins >= 0 else "-"
    mins = abs(mins)
    return "D:" + dt.strftime("%Y%m%d%H%M%S") + f"{sign}{mins // 60:02d}'{mins % 60:02d}'"


def _since(s: str | None) -> datetime | None:
    if not s:
        return None
    pdf = _to_pdf_date(s)
    dt = parse_pdf_date(pdf) if pdf else None
    if dt is None:
        raise _bad(f"Invalid 'since' date: {s!r} (use ISO 8601, e.g. 2026-01-31 or 2026-01-31T12:00:00Z)", 422)
    return dt


def _rgb(color: str | None, what: str = "color") -> tuple[float, float, float] | None:
    try:
        return hex_to_rgb(color)
    except ValueError as e:
        raise _bad(f"Invalid {what}: {color!r}", 422) from e


def _pdf_str(s: str) -> str:
    return pymupdf.get_pdf_str(s)


def _pdf_name(s: str) -> str:
    return "/" + re.sub(r"[^A-Za-z0-9_.\-]", "", s)


def _num(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".") or "0"


def _flags_dict(f: int) -> dict[str, bool]:
    return {name: bool(f & bit) for name, bit in FLAG_BITS.items()}


def _flags_from(value: list[str] | dict[str, bool] | str | None, current: int) -> int:
    """A list/comma string sets flags exactly; a dict toggles only the flags it names."""
    if value is None:
        return current
    if isinstance(value, str):
        value = [x for x in re.split(r"[,\s]+", value) if x]
    if isinstance(value, dict):
        out = current
        for k, on in value.items():
            bit = FLAG_BITS.get(k.lower())
            if bit is None:
                raise _bad(f"Unknown annotation flag {k!r}; use one of {', '.join(FLAG_BITS)}", 422)
            out = out | bit if on else out & ~bit
        return out
    out = 0
    for k in value:
        bit = FLAG_BITS.get(str(k).lower())
        if bit is None:
            raise _bad(f"Unknown annotation flag {k!r}; use one of {', '.join(FLAG_BITS)}", 422)
        out |= bit
    return out


def _parse_floats(s: str) -> list[float]:
    return [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", s or "")]


MAX_COORD = 14_400.0  # PDF's largest page side (200 in); anything beyond is a client error


def _bounded(nums: list[float], what: str) -> list[float]:
    for n in nums:
        if not math.isfinite(n) or abs(n) > MAX_COORD:
            raise ValueError(f"{what} coordinates must be finite numbers within +/-{MAX_COORD:g}")
    return nums


def _parse_rect_value(v: Any) -> Rect4 | None:
    if v is None or v == "":
        return None
    if isinstance(v, str):
        nums = _parse_floats(v)
    else:
        nums = [float(x) for x in v]
    if len(nums) != 4:
        raise ValueError("rect needs 4 numbers: x0,y0,x1,y1")
    _bounded(nums, "rect")
    return (nums[0], nums[1], nums[2], nums[3])


def _parse_points_value(v: Any) -> list[Point2] | None:
    if v is None or v == "":
        return None
    if isinstance(v, str):
        nums = _parse_floats(v)
        if len(nums) % 2:
            raise ValueError("points need an even number of coordinates: x,y; x,y; ...")
        _bounded(nums, "point")
        return [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)]
    v = list(v)
    if v and all(isinstance(x, (int, float)) for x in v):
        if len(v) % 2:
            raise ValueError("points need an even number of coordinates")
        _bounded([float(x) for x in v], "point")
        return [(float(v[i]), float(v[i + 1])) for i in range(0, len(v), 2)]
    out = [(float(p[0]), float(p[1])) for p in v]
    _bounded([c for pt in out for c in pt], "point")
    return out


def _save(doc: pymupdf.Document, name: str):
    """Save without renumbering objects (garbage=1) so client-held xrefs stay valid; keep encryption."""
    file_id, path = store.output_path(name)
    doc.save(path, garbage=1, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
    sf = store.register_output(file_id, path, "application/pdf")
    return sf


def _result(doc: pymupdf.Document, src_name: str, suffix: str, data: dict, warnings: list[str] | None = None):
    sf = _save(doc, with_suffix(src_name, suffix))
    pc = doc.page_count
    data = {"file_id": sf.file_id, **data}
    return ToolResult(outputs=[file_out(sf, pc)], data=data, warnings=warnings or [])


def _src_name(file_id: str) -> str:
    return store.get(file_id).name


# ---- raw annotation access -----------------------------------------------------------------


def _key(doc: pymupdf.Document, xref: int, key: str) -> str | None:
    t, v = doc.xref_get_key(xref, key)
    if t == "null":
        return None
    if t == "name":
        return v[1:] if v.startswith("/") else v
    return v


def _ref(doc: pymupdf.Document, xref: int, key: str) -> int | None:
    t, v = doc.xref_get_key(xref, key)
    if t == "xref":
        try:
            return int(v.split()[0])
        except (ValueError, IndexError):
            return None
    return None


def _set_str(doc: pymupdf.Document, xref: int, key: str, value: str | None) -> None:
    doc.xref_set_key(xref, key, _pdf_str(value) if value is not None else "null")


class _Entry:
    """Raw facts about one markup annotation, read straight from its dictionary."""

    __slots__ = (
        "xref", "pno", "subtype", "nm", "irt", "rt", "state", "model", "author", "subject", "contents",
        "created", "modified", "flags", "unread", "intent", "symbol", "icon",
    )

    def __init__(self, doc: pymupdf.Document, xref: int, pno: int, subtype: str) -> None:
        self.xref = xref
        self.pno = pno
        self.subtype = subtype
        self.nm = _key(doc, xref, "NM")
        self.irt = _ref(doc, xref, "IRT")
        self.rt = _key(doc, xref, "RT") or ("R" if self.irt else None)
        self.state = _key(doc, xref, "State")
        self.model = _key(doc, xref, "StateModel")
        if self.state and not self.model:  # spec default: Unmarked/Marked -> Marked, otherwise Review
            self.model = "Marked" if self.state in MARKED_STATES else "Review"
        self.author = _key(doc, xref, "T") or ""
        self.subject = _key(doc, xref, "Subj") or ""
        self.contents = _key(doc, xref, "Contents") or ""
        self.created = _key(doc, xref, "CreationDate")
        self.modified = _key(doc, xref, "M")
        f = _key(doc, xref, "F")
        self.flags = int(f) if f and f.lstrip("-").isdigit() else 0
        self.unread = _key(doc, xref, "FolioUnread") == "true"
        self.intent = _key(doc, xref, "IT")
        self.symbol = _key(doc, xref, "Sy")
        self.icon = _key(doc, xref, "Name")

    @property
    def is_state(self) -> bool:
        return bool(self.irt and self.state is not None)

    @property
    def is_reply(self) -> bool:
        return bool(self.irt and not self.is_state and self.rt != "Group")

    @property
    def is_group_member(self) -> bool:
        return bool(self.irt and not self.is_state and self.rt == "Group")


def _index(doc: pymupdf.Document) -> dict[int, _Entry]:
    """Every markup annotation in page order: xref -> entry."""
    out: dict[int, _Entry] = {}
    for pno in range(doc.page_count):
        page = doc[pno]
        for xref, _t, _id in page.annot_xrefs():
            subtype = _key(doc, xref, "Subtype") or ""
            if subtype in NON_MARKUP or not subtype:
                continue
            out[xref] = _Entry(doc, xref, pno, subtype)
    return out


def _entry(idx: dict[int, _Entry], xref: int) -> _Entry:
    e = idx.get(xref)
    if e is None:
        raise _bad(f"No comment with xref {xref} in this document", 404)
    return e


def _children(idx: dict[int, _Entry], xref: int) -> list[_Entry]:
    return [e for e in idx.values() if e.irt == xref]


def _descendants(idx: dict[int, _Entry], xref: int) -> list[_Entry]:
    out: list[_Entry] = []
    stack = [xref]
    seen = {xref}
    while stack:
        cur = stack.pop()
        for c in _children(idx, cur):
            if c.xref not in seen:
                seen.add(c.xref)
                out.append(c)
                stack.append(c.xref)
    return out


def _load(page: pymupdf.Page, e: _Entry) -> pymupdf.Annot:
    """Load an annotation; the caller keeps ``page`` alive (PyMuPDF annots only hold a weak reference)."""
    a = page.load_annot(e.xref)
    if a is None:
        raise _bad(f"Annotation {e.xref} could not be loaded", 404)
    return a


def _friendly_type(doc: pymupdf.Document, e: _Entry, idx: dict[int, _Entry]) -> str:
    st = e.subtype
    if st == "Text":
        return "reply" if e.is_reply else "note"
    if st == "FreeText":
        if e.intent == "FreeTextCallout":
            return "callout"
        return "typewriter" if e.intent == "FreeTextTypeWriter" else "text-box"
    if st == "Caret":
        members = [c for c in _children(idx, e.xref) if c.is_group_member and c.subtype == "StrikeOut"]
        return "replace-text" if members else "insert-text"
    if st == "StrikeOut":
        if e.is_group_member and e.irt in idx and idx[e.irt].subtype == "Caret":
            return "replace-text"
        return "delete-text" if e.subject.lower() == "cross-out" else "strikeout"
    if st in ("Square", "Circle", "Polygon"):
        if _key(doc, e.xref, "BE/S") == "C":
            return "cloud"
        return {"Square": "rectangle", "Circle": "ellipse", "Polygon": "polygon"}[st]
    if st == "Line":
        le = doc.xref_get_key(e.xref, "LE")[1]
        return "arrow" if "Arrow" in le else "line"
    return {
        "Highlight": "highlight", "Underline": "underline", "Squiggly": "squiggly", "PolyLine": "polyline",
        "Ink": "ink", "Stamp": "stamp", "FileAttachment": "file", "Sound": "sound", "Redact": "redact",
    }.get(st, st.lower())


# ---- listing / threads -----------------------------------------------------------------------


class Filters(BaseModel):
    author: str | None = None
    type: str | None = None
    state: str | None = None
    page: str | None = None
    since: str | None = None
    q: str | None = None


def _quoted_text(page: pymupdf.Page, annot: pymupdf.Annot, words: list) -> str:
    verts = annot.vertices or []
    if len(verts) < 4:
        return ""
    rects = [pymupdf.Quad(*verts[i : i + 4]).rect for i in range(0, len(verts) - 3, 4)]
    hits = []
    for w in words:
        wr = pymupdf.Rect(w[:4])
        c = pymupdf.Point((wr.x0 + wr.x1) / 2, (wr.y0 + wr.y1) / 2)
        if any(r.contains(c) for r in rects):
            hits.append(w)
    hits.sort(key=lambda w: (w[5], w[6], w[7]))
    return " ".join(w[4] for w in hits)


def _states(idx: dict[int, _Entry], xref: int) -> tuple[dict, list[dict]]:
    """Current review/marked state of a comment from its state annotations (newest wins)."""
    states = [c for c in _children(idx, xref) if c.is_state]

    def when(c: _Entry):
        dt = parse_pdf_date(c.modified) or parse_pdf_date(c.created)
        return (dt.timestamp() if dt else 0.0, c.xref)

    states.sort(key=when)
    review = "None"
    marked = False
    history = []
    for s in states:
        if s.model == "Review":
            review = s.state if s.state in REVIEW_STATES else review
        elif s.model == "Marked":
            marked = s.state == "Marked"
        history.append({
            "xref": s.xref, "author": s.author, "model": s.model, "state": s.state,
            "date": _iso(s.modified or s.created),
        })
    return {"review": review, "marked": marked}, history


def _item(doc: pymupdf.Document, e: _Entry, idx: dict[int, _Entry], words_cache: dict[int, list]) -> dict:
    page = doc[e.pno]
    a = page.load_annot(e.xref)
    colors = (a.colors or {}) if a else {}
    opacity = a.opacity if a is not None and a.opacity is not None and a.opacity >= 0 else 1.0
    state, history = _states(idx, e.xref)
    item: dict[str, Any] = {
        "xref": e.xref,
        "name": e.nm,
        "page": e.pno + 1,
        "type": _friendly_type(doc, e, idx),
        "subtype": e.subtype,
        "author": e.author,
        "subject": e.subject,
        "contents": e.contents,
        "created": _iso(e.created),
        "modified": _iso(e.modified),
        "rect": disp_list(page, a.rect) if a else None,
        "color": rgb_to_hex(colors.get("stroke")) or rgb_to_hex(colors.get("fill")),
        "fill": rgb_to_hex(colors.get("fill")),
        "opacity": round(float(opacity), 3),
        "flags": {"hidden": bool(e.flags & 2), "print": bool(e.flags & 4), "locked": bool(e.flags & 128),
                  "readonly": bool(e.flags & 64), "noview": bool(e.flags & 32), "value": e.flags},
        "state": state,
        "state_history": history,
        "unread": e.unread,
        "in_reply_to": e.irt if (e.is_reply or e.is_group_member) else None,
        "group": e.irt if e.is_group_member else None,
        "replies": [],
    }
    if e.icon:
        item["icon"] = e.icon
    if e.symbol:
        item["symbol"] = e.symbol
    if e.intent:
        item["intent"] = e.intent
    if a is not None and e.subtype in TEXT_MARKUPS:
        if e.pno not in words_cache:
            words_cache[e.pno] = page.get_text("words")
        item["quoted_text"] = _quoted_text(page, a, words_cache[e.pno])
    if a is not None and e.subtype in ("Polygon", "PolyLine", "Line", "Ink", "FreeText") and a.vertices:
        verts = a.vertices
        if verts and isinstance(verts[0][0], (list, tuple)):
            item["vertices"] = [[list(from_page_space(page, p)) for p in path] for path in verts]
        else:
            item["vertices"] = [list(from_page_space(page, p)) for p in verts]
    if e.subtype == "FileAttachment" and a is not None:
        try:
            fi = a.file_info
            item["file"] = {"name": fi.get("filename"), "size": fi.get("size") or fi.get("length"),
                            "description": fi.get("description") or fi.get("desc")}
        except Exception:  # noqa: BLE001
            pass
    if e.subtype == "Sound":
        r = _ref(doc, e.xref, "Sound")
        if r:
            item["sound"] = {
                "rate": _key(doc, r, "R"), "channels": _key(doc, r, "C"), "bits": _key(doc, r, "B"),
                "encoding": _key(doc, r, "E"), "compression": _key(doc, r, "CO"),
            }
    return item


def _matches(item: dict, f: Filters, pages: set[int] | None, since: datetime | None) -> bool:
    if pages is not None and item["page"] - 1 not in pages:
        return False
    if f.author:
        wanted = {a.strip().lower() for a in f.author.split(",") if a.strip()}
        if item["author"].lower() not in wanted:
            return False
    if f.type:
        wanted = {t.strip().lower() for t in f.type.split(",") if t.strip()}
        if item["type"].lower() not in wanted and item["subtype"].lower() not in wanted:
            return False
    if f.state:
        wanted = {s.strip().lower() for s in f.state.split(",") if s.strip()}
        st = item["state"]
        tags = {st["review"].lower(), "marked" if st["marked"] else "unmarked", "unread" if item["unread"] else "read"}
        if st["review"] in ("None",):
            tags.add("open")
        if not wanted & tags:
            return False
    if since is not None:
        dt = None
        for k in ("modified", "created"):
            if item.get(k):
                dt = datetime.fromisoformat(item[k])
                break
        if dt is None or dt < since:
            return False
    if f.q:
        needle = f.q.lower()

        def hay(it: dict) -> bool:
            text = " ".join(str(it.get(k) or "") for k in ("contents", "subject", "author", "quoted_text"))
            return needle in text.lower() or any(hay(r) for r in it.get("replies", []))

        if not hay(item):
            return False
    return True


def build_threads(doc: pymupdf.Document, f: Filters | None = None) -> dict:
    """Root comments with nested replies, review state and group membership, plus totals."""
    f = f or Filters()
    idx = _index(doc)
    words: dict[int, list] = {}
    items = {x: _item(doc, e, idx, words) for x, e in idx.items() if not e.is_state}
    roots: list[dict] = []
    for x, e in idx.items():
        if e.is_state:
            continue
        it = items[x]
        if e.is_reply and e.irt in items:
            items[e.irt]["replies"].append(it)
        else:
            if e.is_reply:  # orphan reply: its parent is gone, show it as a comment
                it["in_reply_to"] = None
            roots.append(it)
    for x, e in idx.items():
        if e.is_group_member and e.irt in items:
            items[e.irt].setdefault("group_members", []).append(x)
    try:
        pages = set(parse_page_spec(f.page, doc.page_count)) if f.page else None
    except ValueError as err:
        raise _bad(f"Invalid page filter: {err}", 422) from err
    since = _since(f.since)
    total = len(roots)
    roots = [r for r in roots if _matches(r, f, pages, since)]

    def count_replies(it: dict) -> int:
        return sum(1 + count_replies(r) for r in it["replies"])

    totals = {
        "comments": len(roots),
        "replies": sum(count_replies(r) for r in roots),
        "unfiltered": total,
        "by_type": dict(Counter(r["type"] for r in roots)),
        "by_author": dict(Counter(r["author"] or "(no author)" for r in roots)),
        "by_state": dict(Counter(r["state"]["review"] for r in roots)),
        "marked": sum(1 for r in roots if r["state"]["marked"]),
        "unread": sum(1 for r in roots if r["unread"]),
    }
    return {"page_count": doc.page_count, "comments": roots, "totals": totals}


@router.get("/{file_id}")
def list_comments(
    file_id: str,
    password: str | None = None,
    author: str | None = Query(default=None, description="Author(s), comma separated"),
    type: str | None = Query(default=None, description="Comment type or PDF subtype, comma separated"),
    state: str | None = Query(default=None, description="Accepted, Rejected, Cancelled, Completed, None, open, "
                              "marked, unmarked, unread, read"),
    page: str | None = Query(default=None, description="Page spec, e.g. 1-3,5"),
    since: str | None = Query(default=None, description="Modified on/after (ISO 8601 or PDF date)"),
    q: str | None = Query(default=None, description="Text search in comments and replies"),
):
    doc = open_pdf(file_id, password)
    try:
        out = build_threads(doc, Filters(author=author, type=type, state=state, page=page, since=since, q=q))
    finally:
        doc.close()
    return {"file_id": file_id, **out}


class ListRequest(Filters):
    file_id: str
    password: str | None = None


def _flat_rows(roots: list[dict]) -> list[dict]:
    rows = []

    def walk(it: dict, depth: int, parent_no: int | None) -> None:
        rows.append({
            "no": len(rows) + 1,
            "page": it["page"],
            "type": ("  " * depth) + TYPE_LABELS.get(it["type"], it["type"]),
            "author": it["author"],
            "date": (it["modified"] or it["created"] or "")[:16].replace("T", " "),
            "state": it["state"]["review"] + (" ✓" if it["state"]["marked"] else ""),
            "contents": it["contents"] or it.get("quoted_text") or "",
            "reply_to": parent_no,
            "xref": it["xref"],
        })
        me = len(rows)
        for r in it["replies"]:
            walk(r, depth + 1, me)

    for r in roots:
        walk(r, 0, None)
    return rows


@router.post("/list", response_model=ToolResult)
def list_comments_tool(req: ListRequest):
    """The comment list as tool data (flat rows for the generic tool page)."""
    doc = open_pdf(req.file_id, req.password)
    try:
        out = build_threads(doc, req)
    finally:
        doc.close()
    return ToolResult(data={"totals": out["totals"], "comments": _flat_rows(out["comments"])})


# ---- reply / update / delete ---------------------------------------------------------------


class _FileReq(BaseModel):
    file_id: str
    password: str | None = None


class ReplyRequest(_FileReq):
    parent_xref: int
    contents: str = Field(min_length=1, max_length=50_000)
    author: str | None = Field(default=None, max_length=200)
    subject: str | None = Field(default=None, max_length=200)


def _empty_ap(doc: pymupdf.Document) -> int:
    """An empty appearance form XObject (shared by every reply/state created in this session)."""
    cached = getattr(doc, "_folio_empty_ap", None)
    if cached:
        return cached
    xref = doc.get_new_xref()
    doc.update_object(xref, "<< /Type /XObject /Subtype /Form /BBox [0 0 1 1] /Resources << >> >>")
    doc.update_stream(xref, b" ", new=True)
    doc._folio_empty_ap = xref  # type: ignore[attr-defined]
    return xref


def _new_text_child(
    doc: pymupdf.Document,
    parent: _Entry,
    contents: str,
    author: str | None,
    flags: int,
    subject: str | None = None,
    rt: str | None = "R",
    nm: str | None = None,
) -> int:
    """A ``Text`` annotation attached to ``parent`` via ``/IRT``: a reply (or, with State keys, a state).

    It inherits the parent's ``/Rect``, gets an empty appearance (Acrobat never draws replies or states on
    the page; the empty form stops other viewers from drawing a note icon over the parent) and keeps the
    closed popup PyMuPDF creates, which is how Acrobat stores them."""
    page = doc[parent.pno]
    a = page.add_text_annot((page.rect.x0 + 1, page.rect.y0 + 1), contents, icon="Comment")
    xref = a.xref
    rect = doc.xref_get_key(parent.xref, "Rect")
    if rect[0] == "array":
        doc.xref_set_key(xref, "Rect", rect[1])
    doc.xref_set_key(xref, "AP", f"<</N {_empty_ap(doc)} 0 R>>")
    doc.xref_set_key(xref, "IRT", f"{parent.xref} 0 R")
    if rt:
        doc.xref_set_key(xref, "RT", "/" + rt)
    doc.xref_set_key(xref, "F", str(flags))
    now = _pdf_now()
    _set_str(doc, xref, "CreationDate", now)
    _set_str(doc, xref, "M", now)
    _set_str(doc, xref, "NM", nm or str(uuid.uuid4()))
    if author:
        _set_str(doc, xref, "T", author)
    if subject:
        _set_str(doc, xref, "Subj", subject)
    c = doc.xref_get_key(parent.xref, "C")
    if c[0] == "array":
        doc.xref_set_key(xref, "C", c[1])
    popup = _ref(doc, xref, "Popup")
    if popup:
        doc.xref_set_key(popup, "Open", "false")
        if rect[0] == "array":
            r = _parse_floats(rect[1])
            if len(r) == 4:
                doc.xref_set_key(popup, "Rect", f"[{_num(r[2])} {_num(r[3] - 120)} {_num(r[2] + 200)} {_num(r[3])}]")
    return xref


@router.post("/reply", response_model=ToolResult)
def reply(req: ReplyRequest):
    doc = open_pdf(req.file_id, req.password)
    try:
        idx = _index(doc)
        parent = _entry(idx, req.parent_xref)
        if parent.is_state:
            raise _bad("You cannot reply to a review-state annotation", 422)
        xref = _new_text_child(doc, parent, req.contents, req.author, REPLY_FLAGS, subject=req.subject)
        return _result(doc, _src_name(req.file_id), "-reply", {"xref": xref, "parent_xref": parent.xref})
    finally:
        doc.close()


class UpdateRequest(_FileReq):
    xref: int
    contents: str | None = Field(default=None, max_length=50_000)
    author: str | None = Field(default=None, max_length=200)
    subject: str | None = Field(default=None, max_length=200)
    color: str | None = None
    fill_color: str | None = None
    opacity: float | None = Field(default=None, ge=0, le=1)
    rect: Rect4 | None = None
    flags: list[str] | dict[str, bool] | str | None = None

    @field_validator("rect", mode="before")
    @classmethod
    def _rect(cls, v):
        return _parse_rect_value(v)


FILL_TYPES = {"Square", "Circle", "Line", "Polygon", "PolyLine", "Redact"}
NO_AP_REBUILD = {"Sound", "Stamp"}  # appearance is ours / an image: never let MuPDF redraw it


@router.post("/update", response_model=ToolResult)
def update(req: UpdateRequest):
    doc = open_pdf(req.file_id, req.password)
    try:
        idx = _index(doc)
        e = _entry(idx, req.xref)
        page = doc[e.pno]
        changed: list[str] = []
        visual = False
        a = _load(page, e)
        stroke = _rgb(req.color) if req.color else None
        fill = _rgb(req.fill_color, "fill_color") if req.fill_color else None
        if req.rect is not None:
            r = to_page_space(page, pymupdf.Rect(req.rect).normalize())
            if r.is_empty:
                raise _bad("rect is empty", 422)
            if e.subtype in TEXT_MARKUPS:
                raise _bad("Text markups follow their text; their rect cannot be changed", 422)
            a.set_rect(r)
            visual = True
            changed.append("rect")
        if stroke is not None or fill is not None:
            if e.subtype == "FreeText":
                # FreeText: /C is the background, the text colour lives in /DA (redrawn by update()).
                if fill is not None:
                    doc.xref_set_key(e.xref, "C", "[" + " ".join(_num(v) for v in fill) + "]")
            else:
                kw: dict[str, Any] = {}
                if stroke is not None:
                    kw["stroke"] = stroke
                if fill is not None and e.subtype in FILL_TYPES:
                    kw["fill"] = fill
                if kw:
                    a.set_colors(**kw)
            visual = True
            changed.append("color")
        if req.opacity is not None:
            a.set_opacity(req.opacity)
            visual = True
            changed.append("opacity")
        has_ap = doc.xref_get_key(e.xref, "AP")[0] != "null"
        keep_ap = e.subtype in NO_AP_REBUILD or e.is_reply or e.is_state  # ours / deliberately empty
        if visual and has_ap and not keep_ap:
            if e.subtype == "FreeText" and stroke is not None:
                a.update(text_color=stroke)
            else:
                a.update()
        elif visual and keep_ap:  # write the keys only; the appearance stays as it is
            if req.opacity is not None:
                doc.xref_set_key(e.xref, "CA", _num(req.opacity))
            if stroke is not None and e.subtype != "Stamp":
                doc.xref_set_key(e.xref, "C", "[" + " ".join(_num(v) for v in stroke) + "]")
        if req.flags is not None:
            doc.xref_set_key(e.xref, "F", str(_flags_from(req.flags, e.flags)))
            changed.append("flags")
        for key, val, label in (("Contents", req.contents, "contents"), ("T", req.author, "author"),
                                ("Subj", req.subject, "subject")):
            if val is not None:
                _set_str(doc, e.xref, key, val)
                changed.append(label)
        if not changed:
            raise _bad("Nothing to update: pass contents, author, subject, color, opacity, rect or flags", 422)
        _set_str(doc, e.xref, "M", _pdf_now())
        return _result(doc, _src_name(req.file_id), "-edited", {"xref": e.xref, "changed": changed})
    finally:
        doc.close()


class DeleteRequest(_FileReq):
    xrefs: list[int] = Field(min_length=1)
    delete_replies: bool = True


def _delete_annot(doc: pymupdf.Document, e: _Entry) -> None:
    page = doc[e.pno]
    a = page.load_annot(e.xref)
    if a is not None:
        page.delete_annot(a)


@router.post("/delete", response_model=ToolResult)
def delete(req: DeleteRequest):
    doc = open_pdf(req.file_id, req.password)
    try:
        idx = _index(doc)
        targets = {x: _entry(idx, x) for x in dict.fromkeys(req.xrefs)}
        doomed: dict[int, _Entry] = dict(targets)
        detached: list[int] = []
        for x in targets:
            for c in _descendants(idx, x):
                if c.xref in doomed:
                    continue
                if req.delete_replies or c.is_state or c.is_group_member or idx.get(c.irt) is None:
                    doomed[c.xref] = c
                elif c.irt in targets:
                    # keep the reply: it becomes a top-level comment (PyMuPDF would delete /IRT children)
                    doc.xref_set_key(c.xref, "IRT", "null")
                    doc.xref_set_key(c.xref, "RT", "null")
                    detached.append(c.xref)
        # delete deepest first so PyMuPDF's own /IRT cascade never meets a dangling annotation
        order = sorted(doomed.values(), key=lambda e: len(_ancestors(idx, e)), reverse=True)
        for e in order:
            _delete_annot(doc, e)
        return _result(doc, _src_name(req.file_id), "-comments-deleted",
                       {"deleted": sorted(doomed), "count": len(doomed), "detached_replies": detached})
    finally:
        doc.close()


def _ancestors(idx: dict[int, _Entry], e: _Entry) -> list[int]:
    out: list[int] = []
    cur = e
    while cur.irt and cur.irt in idx and cur.irt not in out and len(out) < 1000:
        out.append(cur.irt)
        cur = idx[cur.irt]
    return out


# ---- review state / read state -------------------------------------------------------------


class StateRequest(_FileReq):
    xref: int
    review: ReviewState | None = None
    marked: bool | None = None
    state: Literal["None", "Accepted", "Rejected", "Cancelled", "Completed", "Marked", "Unmarked"] | None = None
    author: str | None = Field(default=None, max_length=200)


def _drop_popup(doc: pymupdf.Document, page: pymupdf.Page, annot_xref: int) -> None:
    """Detach and unlist an annotation's popup (MuPDF keeps popups out of its annotation list)."""
    pop = _ref(doc, annot_xref, "Popup")
    if not pop:
        return
    doc.xref_set_key(annot_xref, "Popup", "null")
    pat = re.compile(rf"(?<!\d){pop} 0 R")
    t, v = doc.xref_get_key(page.xref, "Annots")
    if t == "array":
        doc.xref_set_key(page.xref, "Annots", pat.sub("", v))
    elif t == "xref":
        arr = int(v.split()[0])
        doc.update_object(arr, pat.sub("", doc.xref_object(arr, compressed=True)))


def _add_state(doc: pymupdf.Document, target: _Entry, model: str, state: str, author: str | None) -> int:
    who = author or "AM PDF Editor"
    text = f"{state} set by {who}" if model == "Review" else (f"{'Marked' if state == 'Marked' else 'Unmarked'} "
                                                             f"set by {who}")
    xref = _new_text_child(doc, target, text, author, STATE_FLAGS, rt=None)
    _set_str(doc, xref, "State", state)
    _set_str(doc, xref, "StateModel", model)
    _drop_popup(doc, doc[target.pno], xref)  # states carry no popup in Acrobat
    return xref


def _apply_states(doc: pymupdf.Document, req_xref: int, changes: list[tuple[str, str]], author: str | None, name: str,
                  suffix: str) -> ToolResult:
    idx = _index(doc)
    target = _entry(idx, req_xref)
    if target.is_state:
        raise _bad("Set the state on the comment itself, not on a state annotation", 422)
    created = [{"xref": _add_state(doc, target, model, st, author), "model": model, "state": st}
               for model, st in changes]
    idx = _index(doc)
    state, _ = _states(idx, target.xref)
    return _result(doc, name, suffix, {"xref": target.xref, "created": created, "state": state})


@router.post("/state", response_model=ToolResult)
def set_state(req: StateRequest):
    changes: list[tuple[str, str]] = []
    if req.state in MARKED_STATES:
        changes.append(("Marked", req.state))
    elif req.state:
        changes.append(("Review", req.state))
    if req.review:
        changes.append(("Review", req.review))
    if req.marked is not None:
        changes.append(("Marked", "Marked" if req.marked else "Unmarked"))
    if not changes:
        raise _bad("Pass review (None/Accepted/Rejected/Cancelled/Completed), marked (true/false) or state", 422)
    doc = open_pdf(req.file_id, req.password)
    try:
        return _apply_states(doc, req.xref, changes, req.author, _src_name(req.file_id), "-status")
    finally:
        doc.close()


class ResolveRequest(_FileReq):
    xref: int
    author: str | None = Field(default=None, max_length=200)
    resolved: bool = True


@router.post("/resolve", response_model=ToolResult)
def resolve(req: ResolveRequest):
    """Acrobat-compatible "resolve": review state Completed (or back to None to reopen)."""
    doc = open_pdf(req.file_id, req.password)
    try:
        st = "Completed" if req.resolved else "None"
        return _apply_states(doc, req.xref, [("Review", st)], req.author, _src_name(req.file_id), "-status")
    finally:
        doc.close()


class ReadStateRequest(_FileReq):
    xref: int | None = None
    xrefs: list[int] | None = None
    all: bool = False
    unread: bool = False


@router.post("/read-state", response_model=ToolResult)
def read_state(req: ReadStateRequest):
    """Viewer-only read/unread flag, stored in the private key ``/FolioUnread`` (PDF has no such field)."""
    doc = open_pdf(req.file_id, req.password)
    try:
        idx = _index(doc)
        if req.all:
            xrefs = [x for x, e in idx.items() if not e.is_state]
        else:
            xrefs = list(dict.fromkeys([*(req.xrefs or []), *([req.xref] if req.xref is not None else [])]))
            if not xrefs:
                raise _bad("Pass xref, xrefs or all=true", 422)
            for x in xrefs:
                _entry(idx, x)
        for x in xrefs:
            doc.xref_set_key(x, "FolioUnread", "true" if req.unread else "false")
        return _result(doc, _src_name(req.file_id), "", {"xrefs": xrefs, "unread": req.unread})
    finally:
        doc.close()


# ---- grouping --------------------------------------------------------------------------------


class GroupRequest(_FileReq):
    xrefs: list[int] = Field(min_length=2)


@router.post("/group", response_model=ToolResult)
def group(req: GroupRequest):
    """``/IRT`` -> first annotation + ``/RT /Group`` on the others (all on one page, like Acrobat)."""
    doc = open_pdf(req.file_id, req.password)
    try:
        idx = _index(doc)
        xrefs = list(dict.fromkeys(req.xrefs))
        if len(xrefs) < 2:
            raise _bad("Pick at least two different comments to group", 422)
        entries = [_entry(idx, x) for x in xrefs]
        if len({e.pno for e in entries}) != 1:
            raise _bad("Grouped comments must be on the same page", 422)
        for e in entries:
            if e.is_state or e.is_reply:
                raise _bad(f"Annotation {e.xref} is a reply or status, not a comment; it cannot be grouped", 422)
        leader = entries[0]
        if leader.is_group_member:  # grouping onto a member joins that member's group
            leader = idx[leader.irt]  # type: ignore[index]
        for e in entries:
            if e.xref == leader.xref:
                continue
            # members of a group being merged in follow their old leader
            for m in [c for c in _children(idx, e.xref) if c.is_group_member]:
                doc.xref_set_key(m.xref, "IRT", f"{leader.xref} 0 R")
            doc.xref_set_key(e.xref, "IRT", f"{leader.xref} 0 R")
            doc.xref_set_key(e.xref, "RT", "/Group")
        members = [x for x, e in _index(doc).items() if e.is_group_member and e.irt == leader.xref]
        return _result(doc, _src_name(req.file_id), "-grouped", {"leader": leader.xref, "members": members})
    finally:
        doc.close()


class UngroupRequest(_FileReq):
    xrefs: list[int] = Field(min_length=1)


@router.post("/ungroup", response_model=ToolResult)
def ungroup(req: UngroupRequest):
    doc = open_pdf(req.file_id, req.password)
    try:
        idx = _index(doc)
        released: list[int] = []
        for x in dict.fromkeys(req.xrefs):
            e = _entry(idx, x)
            group_members = [c for c in _children(idx, x) if c.is_group_member]
            if e.is_group_member:
                group_members.append(e)
            if not group_members:
                raise _bad(f"Comment {x} is not part of a group", 422)
            for m in group_members:
                doc.xref_set_key(m.xref, "IRT", "null")
                doc.xref_set_key(m.xref, "RT", "null")
                released.append(m.xref)
        return _result(doc, _src_name(req.file_id), "-ungrouped", {"released": sorted(set(released))})
    finally:
        doc.close()


# ---- set author ------------------------------------------------------------------------------


class SetAuthorRequest(_FileReq):
    old_author: str | None = None
    new_author: str = Field(min_length=1, max_length=200)


@router.post("/set-author", response_model=ToolResult)
def set_author(req: SetAuthorRequest):
    """Rename the author (``/T``) of every comment, reply and status, or only those by ``old_author``."""
    doc = open_pdf(req.file_id, req.password)
    try:
        idx = _index(doc)
        old = (req.old_author or "").strip()
        hit = [e for e in idx.values() if not old or e.author.strip().lower() == old.lower()]
        for e in hit:
            _set_str(doc, e.xref, "T", req.new_author)
            if e.is_state and old and e.contents.endswith(f"set by {e.author}"):
                _set_str(doc, e.xref, "Contents", e.contents[: -len(e.author)] + req.new_author)
        warnings = [] if hit else [f"No comments by {old!r} were found" if old else "The document has no comments"]
        return _result(doc, _src_name(req.file_id), "-authors", {"changed": len(hit), "new_author": req.new_author},
                       warnings)
    finally:
        doc.close()


# ---- add advanced comments ----------------------------------------------------------------------

AddKind = Literal[
    "callout", "cloud", "insert-text", "replace-text", "delete-text", "file", "sound", "text-box",
    "polygon", "polyline", "stamp", "note",
]


class AddRequest(_FileReq):
    kind: AddKind
    page: int | None = Field(default=None, ge=1)
    rect: Rect4 | None = None
    point: Point2 | None = None
    points: list[Point2] | None = None
    search_text: str | None = Field(default=None, max_length=2000)
    occurrence: int = Field(default=1, ge=0, description="Which match of search_text (1-based); 0 = every match")
    text: str | None = Field(default=None, max_length=50_000)
    contents: str | None = Field(default=None, max_length=50_000)
    author: str | None = Field(default=None, max_length=200)
    subject: str | None = Field(default=None, max_length=200)
    color: str | None = None
    fill_color: str | None = None
    text_color: str | None = None
    opacity: float = Field(default=1.0, ge=0, le=1)
    border_width: float = Field(default=1.0, ge=0, le=20)
    font_size: float = Field(default=11, ge=4, le=144)
    cloudy: bool = False
    cloud_intensity: Literal[1, 2] = 1
    shape: Literal["rectangle", "ellipse"] = "rectangle"
    line_end: Literal["OpenArrow", "ClosedArrow", "Circle", "Square", "Diamond", "Butt", "Slash", "None"] = "OpenArrow"
    caret_symbol: Literal["P", "None"] = "P"
    icon: str | None = None
    attachment_file_id: str | None = None
    description: str | None = Field(default=None, max_length=2000)
    stamp_name: str | None = None
    flags: list[str] | dict[str, bool] | str | None = None

    @field_validator("rect", mode="before")
    @classmethod
    def _rect(cls, v):
        return _parse_rect_value(v)

    @field_validator("cloud_intensity", mode="before")
    @classmethod
    def _intensity(cls, v):
        return int(v) if isinstance(v, str) and v.strip().isdigit() else v  # select fields send strings

    @field_validator("point", mode="before")
    @classmethod
    def _point(cls, v):
        pts = _parse_points_value(v)
        if not pts:
            return None
        if len(pts) != 1:
            raise ValueError("point needs exactly 2 numbers: x,y")
        return pts[0]

    @field_validator("points", mode="before")
    @classmethod
    def _points(cls, v):
        return _parse_points_value(v)


def _find_text(doc: pymupdf.Document, req: AddRequest) -> tuple[int, list[pymupdf.Quad]]:
    """Locate ``search_text`` (on ``page`` or the first page containing it); quads in page space."""
    assert req.search_text
    if req.page and req.page > doc.page_count:
        raise _bad(f"Page {req.page} out of range (1-{doc.page_count})", 422)
    pages = [req.page - 1] if req.page else list(range(doc.page_count))
    for pno in pages:
        quads = doc[pno].search_for(req.search_text, quads=True)
        if quads:
            if req.occurrence == 0:
                return pno, quads
            if req.occurrence > len(quads):
                raise _bad(f"'{req.search_text}' occurs only {len(quads)} time(s) on page {pno + 1}", 422)
            return pno, [quads[req.occurrence - 1]]
    where = f"page {req.page}" if req.page else "the document"
    raise _bad(f"Text '{req.search_text}' was not found on {where}", 422)


def _page_for(doc: pymupdf.Document, req: AddRequest) -> int:
    pno = (req.page or 1) - 1
    if pno >= doc.page_count:
        raise _bad(f"Page {req.page} out of range (1-{doc.page_count})", 422)
    return pno


def _finish(doc: pymupdf.Document, a: pymupdf.Annot, req: AddRequest, kind: str, *, stroke=True,
            rebuild: bool = True, contents: str | None = None) -> int:
    """Shared colour/opacity/author/flags/NM/date handling for a newly created annotation."""
    color = _rgb(req.color) if req.color else None
    if stroke and color is not None:
        kw: dict[str, Any] = {"stroke": color}
        fill = _rgb(req.fill_color, "fill_color") if req.fill_color else None
        if fill is not None and a.type[1] in FILL_TYPES:
            kw["fill"] = fill
        a.set_colors(**kw)
    if req.opacity < 1:
        a.set_opacity(req.opacity)
    info: dict[str, str] = {"subject": req.subject or DEFAULT_SUBJECTS.get(kind, "")}
    if req.author:
        info["title"] = req.author
    body = contents if contents is not None else req.contents
    if body:
        info["content"] = body
    a.set_info(**info)
    if rebuild:
        a.update()
    xref = a.xref
    doc = a.get_parent().parent
    now = _pdf_now()
    _set_str(doc, xref, "NM", str(uuid.uuid4()))
    _set_str(doc, xref, "CreationDate", now)
    _set_str(doc, xref, "M", now)
    if req.flags is not None:
        doc.xref_set_key(xref, "F", str(_flags_from(req.flags, FLAG_BITS["print"])))
    return xref


def _default_box(page: pymupdf.Page, w: float = 200, h: float = 60) -> pymupdf.Rect:
    """A box near the top-right corner, shrunk (with smaller margins) so it always fits small pages."""
    r = page.rect
    mx = min(36.0, r.width * 0.05)
    my = min(72.0, r.height * 0.1)
    w = max(min(w, r.width - 2 * mx), 1.0)
    h = max(min(h, r.height - 2 * my), 1.0)
    return pymupdf.Rect(r.x1 - w - mx, r.y0 + my, r.x1 - mx, r.y0 + my + h)


def _clamp_point(page: pymupdf.Page, p: pymupdf.Point, margin: float = 4.0) -> pymupdf.Point:
    """Keep a page-space point inside the visible page."""
    r = pymupdf.Rect(to_page_space(page, page.rect)).normalize()
    m = min(margin, r.width / 4, r.height / 4)
    return pymupdf.Point(min(max(p.x, r.x0 + m), r.x1 - m), min(max(p.y, r.y0 + m), r.y1 - m))


def _caret_rect(x: float, y_base: float, h: float) -> pymupdf.Rect:
    h = max(6.0, min(h, 24.0))
    w = h * 0.8
    return pymupdf.Rect(x - w / 2, y_base - h * 0.45, x + w / 2, y_base + h * 0.55)


def _add_caret(doc: pymupdf.Document, page: pymupdf.Page, rect: pymupdf.Rect, req: AddRequest, kind: str,
               symbol: str, contents: str) -> int:
    a = page.add_caret_annot(rect.tl)
    a.set_rect(rect)
    xref = _finish(doc, a, req, kind, contents=contents)
    doc.xref_set_key(xref, "Sy", "/" + symbol)
    return xref


def _attachment(req: AddRequest) -> tuple[bytes, str]:
    if not req.attachment_file_id:
        raise _bad("Choose the file to attach (attachment_file_id)", 422)
    sf = store.get(req.attachment_file_id)
    return sf.fs_path.read_bytes(), sf.name


def _mp3_params(data: bytes) -> tuple[int, int] | None:
    """(sample rate, channels) from the first MPEG audio frame header, skipping an ID3v2 tag."""
    i = 0
    if data[:3] == b"ID3" and len(data) > 10:
        size = (data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F)
        i = 10 + size
    while i + 4 <= len(data):
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            ver = (data[i + 1] >> 3) & 3
            rate_idx = (data[i + 2] >> 2) & 3
            if ver != 1 and rate_idx != 3:
                base = (44100, 48000, 32000)[rate_idx]
                rate = {3: base, 2: base // 2, 0: base // 4}[ver]
                channels = 1 if (data[i + 3] >> 6) == 3 else 2
                return rate, channels
        i += 1
        if i > 64 * 1024:
            break
    return None


def sound_params(data: bytes, name: str) -> tuple[bytes, dict[str, Any], list[str]]:
    """Turn a WAV or MP3 file into PDF sound-object samples + parameters (``/R /C /B /E /CO``).

    PDF sound samples are big-endian (ISO 32000-1, 13.3); 16-bit WAV PCM is little-endian, so it is
    byte-swapped. 8-bit WAV is unsigned (``/E /Raw``), wider samples are two's complement (``/E /Signed``)."""
    warnings: list[str] = []
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        try:
            with wave.open(io.BytesIO(data)) as w:
                rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
                frames = w.readframes(w.getnframes())
        except (wave.Error, EOFError) as e:
            raise _bad(f"{name}: unsupported WAV file ({e}); use uncompressed PCM", 422) from e
        if width == 1:
            return frames, {"R": rate, "C": channels, "B": 8, "E": "Raw"}, warnings
        if width in (2, 3, 4):
            swapped = bytearray(len(frames))
            for k in range(width):
                swapped[k::width] = frames[width - 1 - k :: width]
            return bytes(swapped), {"R": rate, "C": channels, "B": width * 8, "E": "Signed"}, warnings
        raise _bad(f"{name}: unsupported WAV sample width {width}", 422)
    params = _mp3_params(data) if (data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")) else None
    if params:
        rate, channels = params
        warnings.append(
            "MP3 is stored compressed (/CO /MP3). Acrobat plays uncompressed sound comments; use WAV for the "
            "widest compatibility."
        )
        return data, {"R": rate, "C": channels, "B": 16, "E": "Signed", "CO": "MP3"}, warnings
    raise _bad(f"{name} is not a WAV or MP3 file", 422)


def _sound_ap(icon: str, rgb: tuple[float, float, float]) -> bytes:
    r, g, b = rgb
    frame = f"q 1 1 1 rg {_num(r)} {_num(g)} {_num(b)} RG 1 w 0.5 0.5 19 19 re B Q "
    if icon == "Mic":
        glyph = (f"q {_num(r)} {_num(g)} {_num(b)} rg {_num(r)} {_num(g)} {_num(b)} RG 1.2 w "
                 "8 9 4 8 re f 6 12 m 6 6.5 14 6.5 14 12 c S 10 7 m 10 4 l S 7 4 m 13 4 l S Q")
    else:
        glyph = (f"q {_num(r)} {_num(g)} {_num(b)} rg {_num(r)} {_num(g)} {_num(b)} RG 1.2 w "
                 "3.5 8 m 6.5 8 l 10.5 4.5 l 10.5 15.5 l 6.5 12 l 3.5 12 l h f "
                 "12.5 7.5 m 14 9 14 11 12.5 12.5 c S 14.5 5.5 m 17.5 8 17.5 12 14.5 14.5 c S Q")
    return (frame + glyph).encode()


def add_sound_annot(doc: pymupdf.Document, page: pymupdf.Page, point: pymupdf.Point, samples: bytes,
                    params: dict[str, Any], icon: str, rgb: tuple[float, float, float]) -> int:
    """A ``/Sound`` annotation: a ``/Sound`` stream with the samples and a drawn speaker/mic icon.

    MuPDF cannot create Sound annotations, so a Text annotation (which gets ``/P``, ``/Rect`` and a slot in
    ``/Annots``) is re-typed and given our stream and appearance."""
    a = page.add_text_annot(point, "", icon="Note")
    xref = a.xref
    pop = _ref(doc, xref, "Popup")
    snd = doc.get_new_xref()
    keys = " ".join(f"/{k} {v}" if isinstance(v, int) else f"/{k} /{v}" for k, v in params.items())
    doc.update_object(snd, f"<< /Type /Sound {keys} >>")
    doc.update_stream(snd, samples, new=True)
    ap = doc.get_new_xref()
    doc.update_object(ap, "<< /Type /XObject /Subtype /Form /BBox [0 0 20 20] /Resources << >> >>")
    doc.update_stream(ap, _sound_ap(icon, rgb), new=True)
    rect = _parse_floats(doc.xref_get_key(xref, "Rect")[1])
    x0, y1 = rect[0], rect[3]
    doc.xref_set_key(xref, "Rect", f"[{_num(x0)} {_num(y1 - 20)} {_num(x0 + 20)} {_num(y1)}]")
    doc.xref_set_key(xref, "Subtype", "/Sound")
    doc.xref_set_key(xref, "Name", "/" + icon)
    doc.xref_set_key(xref, "Sound", f"{snd} 0 R")
    doc.xref_set_key(xref, "AP", f"<</N {ap} 0 R>>")
    doc.xref_set_key(xref, "C", "[" + " ".join(_num(v) for v in rgb) + "]")
    if pop:
        doc.xref_set_key(pop, "Open", "false")
    return xref


def _text_stamp_ap(doc: pymupdf.Document, xref: int, label: str, rgb: tuple[float, float, float]) -> None:
    """Replace a stamp's appearance with a framed text label (for stamp names MuPDF does not know)."""
    rect = _parse_floats(doc.xref_get_key(xref, "Rect")[1])
    w, h = max(rect[2] - rect[0], 10), max(rect[3] - rect[1], 10)
    size = h * 0.5
    tw = pymupdf.get_text_length(label.upper(), fontname="hebo", fontsize=size)
    if tw > w - 10:
        size = max(4.0, size * (w - 10) / tw)
        tw = pymupdf.get_text_length(label.upper(), fontname="hebo", fontsize=size)
    tx, ty = max((w - tw) / 2, 2), (h - size * 0.7) / 2
    r, g, b = (_num(v) for v in rgb)
    safe = _pdf_str(label.upper()) if not needs_fallback_font(label) else "(STAMP)"
    content = (f"q {r} {g} {b} RG 2 w 2 2 {_num(w - 4)} {_num(h - 4)} re S Q "
               f"BT /Helv {_num(size)} Tf {r} {g} {b} rg {_num(tx)} {_num(ty)} Td {safe} Tj ET")
    ap = doc.get_new_xref()
    doc.update_object(ap, f"<< /Type /XObject /Subtype /Form /BBox [0 0 {_num(w)} {_num(h)}] /Resources << /Font "
                          "<< /Helv << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
                          "/Encoding /WinAnsiEncoding >> >> >> >>")
    doc.update_stream(ap, content.encode("latin-1", "replace"), new=True)
    doc.xref_set_key(xref, "AP", f"<</N {ap} 0 R>>")


@router.post("/add", response_model=ToolResult)
def add(req: AddRequest):
    doc = open_pdf(req.file_id, req.password)
    try:
        created: list[int] = []
        warnings: list[str] = []
        kind = req.kind
        if kind in ("insert-text", "replace-text", "delete-text"):
            created += _add_text_edit(doc, req, warnings)
        else:
            pno = _page_for(doc, req)
            page = doc[pno]
            created.append(_add_simple(doc, page, req, warnings))
        idx = _index(doc)
        pages = sorted({idx[x].pno + 1 for x in created if x in idx})
        return _result(doc, _src_name(req.file_id), "-commented",
                       {"kind": kind, "xrefs": created, "xref": created[0] if created else None, "pages": pages},
                       warnings)
    finally:
        doc.close()


def _add_text_edit(doc: pymupdf.Document, req: AddRequest, warnings: list[str]) -> list[int]:
    """insert-text (Caret), delete-text (StrikeOut 'Cross-Out') and replace-text (Caret + grouped StrikeOut)."""
    kind = req.kind
    created: list[int] = []
    if req.search_text:
        pno, quads = _find_text(doc, req)
    elif kind == "insert-text" and req.point is not None:
        pno = _page_for(doc, req)
        quads = []
    elif req.rect is not None:
        pno = _page_for(doc, req)
        quads = [to_page_space(doc[pno], pymupdf.Rect(req.rect).normalize()).quad]
    else:
        need = "search_text or point" if kind == "insert-text" else "search_text or rect"
        raise _bad(f"{kind} needs {need} to know where the text is", 422)
    page = doc[pno]
    text = req.text if req.text is not None else (req.contents or "")
    if kind in ("insert-text", "replace-text") and not text:
        raise _bad(f"{kind} needs the text to insert (text)", 422)
    if kind == "insert-text":
        if quads:
            targets = [(q.ur.x, q.lr.y, q.rect.height) for q in quads]
        else:
            p = to_page_space(page, pymupdf.Point(req.point))
            targets = [(p.x, p.y, req.font_size)]
        for x, y, h in targets:
            created.append(_add_caret(doc, page, _caret_rect(x, y, h), req, kind, req.caret_symbol, text))
        return created
    for q in quads:
        strike = page.add_strikeout_annot(quads=[q])
        s_xref = _finish(doc, strike, req, kind, contents=req.contents if kind == "delete-text" else "")
        if kind == "delete-text":
            created.append(s_xref)
            continue
        _set_str(doc, s_xref, "Subj", "Cross-Out")
        caret = _add_caret(doc, page, _caret_rect(q.ur.x, q.lr.y, q.rect.height), req, kind, "None", text)
        doc.xref_set_key(s_xref, "IRT", f"{caret} 0 R")
        doc.xref_set_key(s_xref, "RT", "/Group")
        created += [caret, s_xref]
    return created


def _add_simple(doc: pymupdf.Document, page: pymupdf.Page, req: AddRequest, warnings: list[str]) -> int:
    kind = req.kind
    color = _rgb(req.color) if req.color else None
    rect = to_page_space(page, pymupdf.Rect(req.rect).normalize()) if req.rect else None
    points = [to_page_space(page, pymupdf.Point(p)) for p in req.points or []]
    point = to_page_space(page, pymupdf.Point(req.point)) if req.point else None
    if rect is not None and rect.is_empty:
        raise _bad("rect is empty", 422)

    if kind in ("callout", "text-box"):
        text = req.text if req.text is not None else (req.contents or "")
        if not text:
            raise _bad(f"{kind} needs its text (text)", 422)
        box = rect or to_page_space(page, _default_box(page))
        kw: dict[str, Any] = {
            "fontsize": req.font_size,
            "text_color": _rgb(req.text_color, "text_color") if req.text_color else (color or (0, 0, 0)),
            "fill_color": _rgb(req.fill_color, "fill_color") if req.fill_color else None,
            "border_width": req.border_width,
            "opacity": req.opacity,
        }
        if kind == "callout":
            # /CL: tip (where the line ending is drawn) -> optional knee -> a point on the box edge
            mid_y = (box.y0 + box.y1) / 2
            tip = points[0] if points else point
            if tip is None:  # default leader: down-left of the box, kept on the page
                tip = _clamp_point(page, pymupdf.Point(box.x0 - 72, box.y1 + 48))
                if box.contains(tip):
                    tip = _clamp_point(page, pymupdf.Point(box.x1 + 72, box.y1 + 48))
                if box.contains(tip):
                    tip = _clamp_point(page, pymupdf.Point((box.x0 + box.x1) / 2, box.y1 + 48))
            edge_x = box.x0 if tip.x < box.x0 else (box.x1 if tip.x > box.x1 else box.x0)
            edge = pymupdf.Point(edge_x, min(max(tip.y, box.y0), box.y1) if box.x0 <= tip.x <= box.x1 else mid_y)
            if len(points) >= 3:
                cl = points[:3]
            elif len(points) == 2:
                cl = [points[0], points[1]] if box.contains(points[1]) else [points[0], points[1], edge]
            else:
                knee = _clamp_point(page, pymupdf.Point(edge.x - 24 if edge.x == box.x0 else edge.x + 24, edge.y))
                cl = [tip, knee, edge]
            kw["callout"] = cl
            kw["line_end"] = LINE_ENDS.index(req.line_end)
        a = page.add_freetext_annot(box, text, **kw)
        xref = _finish(doc, a, req, kind, stroke=False, rebuild=False, contents=text)
        if req.cloudy:
            doc.xref_set_key(xref, "BE", f"<</S /C /I {req.cloud_intensity}>>")
        return xref

    if kind == "cloud" or kind == "polygon" or kind == "polyline":
        cloudy = kind == "cloud" or req.cloudy
        if kind == "polyline" or (points and len(points) >= 3) or kind == "polygon":
            need = 2 if kind == "polyline" else 3
            if len(points) < need:
                raise _bad(f"{kind} needs at least {need} points", 422)
            a = page.add_polyline_annot(points) if kind == "polyline" else page.add_polygon_annot(points)
            if cloudy and kind == "polyline":
                warnings.append("Cloudy borders apply to closed shapes only; the polyline was drawn plain")
                cloudy = False
        else:
            if rect is None:
                raise _bad("cloud needs rect (or 3+ points for a cloud polygon)", 422)
            a = page.add_circle_annot(rect) if req.shape == "ellipse" else page.add_rect_annot(rect)
        a.set_border(width=req.border_width, clouds=req.cloud_intensity if cloudy else -1)
        if color is None:
            a.set_colors(stroke=(1, 0, 0))
        return _finish(doc, a, req, kind)

    if kind == "note":
        p = point or (rect.tl if rect else to_page_space(page, pymupdf.Point(36, 36)))
        icon = req.icon if req.icon in TEXT_ICONS else "Note"
        a = page.add_text_annot(p, req.contents or req.text or "", icon=icon)
        return _finish(doc, a, req, kind)

    if kind == "file":
        data, name = _attachment(req)
        p = point or (rect.tl if rect else to_page_space(page, pymupdf.Point(36, 36)))
        icon = req.icon if req.icon in FILE_ICONS else "PushPin"
        a = page.add_file_annot(p, data, name, ufilename=name, desc=req.description or name, icon=icon)
        xref = _finish(doc, a, req, kind, contents=req.contents or req.description or name)
        return xref

    if kind == "sound":
        data, name = _attachment(req)
        samples, params, warns = sound_params(data, name)
        warnings += warns
        p = point or (rect.tl if rect else to_page_space(page, pymupdf.Point(36, 36)))
        icon = req.icon if req.icon in SOUND_ICONS else "Speaker"
        xref = add_sound_annot(doc, page, p, samples, params, icon, color or (0.1, 0.3, 0.8))
        a = page.load_annot(xref)
        if req.opacity < 1:
            doc.xref_set_key(xref, "CA", _num(req.opacity))
        now = _pdf_now()
        _set_str(doc, xref, "NM", str(uuid.uuid4()))
        _set_str(doc, xref, "CreationDate", now)
        _set_str(doc, xref, "M", now)
        _set_str(doc, xref, "Subj", req.subject or DEFAULT_SUBJECTS["sound"])
        _set_str(doc, xref, "Contents", req.contents or name)
        if req.author:
            _set_str(doc, xref, "T", req.author)
        if req.flags is not None:
            doc.xref_set_key(xref, "F", str(_flags_from(req.flags, FLAG_BITS["print"])))
        del a
        return xref

    if kind == "stamp":
        box = rect or to_page_space(page, _default_box(page, 160, 50))
        if req.attachment_file_id:
            data, name = _attachment(req)
            try:
                from PIL import Image

                with Image.open(io.BytesIO(data)) as im:
                    im.verify()
            except Exception as e:  # noqa: BLE001
                raise _bad(f"{name} is not an image the stamp can use", 422) from e
            a = page.add_stamp_annot(box, stamp=data)
            return _finish(doc, a, req, kind, stroke=False, rebuild=False, contents=req.contents or "Image Stamp")
        name = (req.stamp_name or "Approved").strip()
        known = {n.lower(): i for i, n in enumerate(STAMP_NAMES)}
        key = name.replace(" ", "").replace("-", "").lower()
        if key in known:
            a = page.add_stamp_annot(box, stamp=known[key])
            return _finish(doc, a, req, kind, contents=req.contents or STAMP_NAMES[known[key]])
        a = page.add_stamp_annot(box, stamp=0)
        xref = _finish(doc, a, req, kind, contents=req.contents or name)
        doc.xref_set_key(xref, "Name", _pdf_name(name) if _pdf_name(name) != "/" else "/Draft")
        pdf_box = (box * ~page.transformation_matrix).normalize()  # the exact box, not MuPDF's aspect fit
        doc.xref_set_key(xref, "Rect", "[" + " ".join(_num(v) for v in pdf_box) + "]")
        _text_stamp_ap(doc, xref, name, color or (0.8, 0.1, 0.1))
        return xref

    raise _bad(f"Unsupported comment kind {kind}", 422)  # pragma: no cover - Literal guards this


# ---- spec: a neutral, PDF-space description of one annotation ------------------------------------
# Used by XFDF/FDF export & import. Coordinates are PDF user space, exactly as in the file.


def _floats(v) -> list[float]:
    try:
        return [float(x) for x in v]
    except (TypeError, ValueError):
        return []


def _color3(v) -> list[float] | None:
    c = _floats(v) if v is not None else []
    if len(c) == 1:
        return c * 3
    if len(c) == 3:
        return c
    if len(c) == 4:  # CMYK -> RGB
        k = c[3]
        return [(1 - min(1, x + k)) for x in c[:3]]
    return None


def _pstr(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, pikepdf.Stream):
        try:
            return v.read_bytes().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return None
    try:
        return str(v)
    except Exception:  # noqa: BLE001
        return None


def _pname(v) -> str | None:
    if v is None:
        return None
    s = str(v)
    return s[1:] if s.startswith("/") else s


def spec_from_pike(a: pikepdf.Dictionary, page_index: int) -> dict | None:
    """Read one annotation dictionary (from a PDF or an FDF) into a spec dict."""
    subtype = _pname(a.get("/Subtype"))
    if not subtype or subtype in NON_MARKUP:
        return None
    s: dict[str, Any] = {"subtype": subtype, "page": page_index, "rect": _floats(a.get("/Rect", []))}
    for key, attr in (("/T", "title"), ("/Subj", "subject"), ("/Contents", "contents"), ("/RC", "rc"),
                      ("/CreationDate", "creationdate"), ("/M", "date"), ("/NM", "name"), ("/DA", "da"),
                      ("/DS", "ds"), ("/State", "state"), ("/StateModel", "statemodel")):
        val = _pstr(a.get(key))
        if val is not None:
            s[attr] = val
    for key, attr in (("/Name", "icon"), ("/IT", "intent"), ("/Sy", "symbol")):
        val = _pname(a.get(key))
        if val:
            s[attr] = val
    if (c := _color3(a.get("/C"))) is not None:
        s["color"] = c
    if (ic := _color3(a.get("/IC"))) is not None:
        s["interior"] = ic
    if "/CA" in a:
        s["opacity"] = float(a.CA)
    if "/F" in a:
        s["flags"] = int(a.F)
    if "/Q" in a:
        s["q"] = int(a.Q)
    if "/IRT" in a:
        irt = a.IRT
        s["irt"] = irt.objgen if irt.is_indirect else None
        rt = _pname(a.get("/RT")) or "R"
        s["replytype"] = "group" if rt == "Group" else "reply"
    for key, attr in (("/QuadPoints", "coords"), ("/Vertices", "vertices"), ("/L", "line"), ("/CL", "callout"),
                      ("/RD", "fringe")):
        if key in a:
            s[attr] = _floats(a[key])
    if "callout" in s and _pname(a.get("/IT")) != "FreeTextCallout":
        s.pop("callout")  # MuPDF writes a stray /CL on plain text boxes; it is not a leader line
    if "/InkList" in a:
        s["inklist"] = [_floats(path) for path in a.InkList]
    if "/LE" in a:
        le = a.LE
        s["le"] = [_pname(x) for x in le] if isinstance(le, pikepdf.Array) else [_pname(le)]
    bs = a.get("/BS")
    if isinstance(bs, pikepdf.Dictionary):
        if "/W" in bs:
            s["width"] = float(bs.W)
        if "/S" in bs:
            s["style"] = BORDER_STYLES.get(_pname(bs.S) or "S", "solid")
        if "/D" in bs:
            s["dashes"] = _floats(bs.D)
    elif "/Border" in a and len(a.Border) >= 3:
        s["width"] = float(a.Border[2])
    be = a.get("/BE")
    if isinstance(be, pikepdf.Dictionary) and _pname(be.get("/S")) == "C":
        s["style"] = "cloudy"
        s["intensity"] = float(be.get("/I", 1))
    if a.get("/FolioUnread") is not None:
        s["unread"] = bool(a.FolioUnread)
    pop = a.get("/Popup")
    if isinstance(pop, pikepdf.Dictionary):
        s["popup"] = {"rect": _floats(pop.get("/Rect", [])), "open": bool(pop.get("/Open", False)),
                      "flags": int(pop.get("/F", 28))}
    if subtype == "FileAttachment":
        fs = a.get("/FS")
        if isinstance(fs, pikepdf.Dictionary):
            ef = fs.get("/EF")
            stream = ef.get("/UF") or ef.get("/F") if isinstance(ef, pikepdf.Dictionary) else None
            data = None
            if isinstance(stream, pikepdf.Stream):
                try:
                    data = stream.read_bytes()
                except Exception:  # noqa: BLE001
                    data = None
            s["file"] = {"name": _pstr(fs.get("/UF")) or _pstr(fs.get("/F")) or "attachment",
                         "desc": _pstr(fs.get("/Desc")), "data": data}
    if subtype == "Sound":
        snd = a.get("/Sound")
        if isinstance(snd, pikepdf.Stream):
            try:
                data = snd.read_bytes()
            except Exception:  # noqa: BLE001
                data = None
            s["sound"] = {"data": data, "rate": float(snd.get("/R", 8000)), "channels": int(snd.get("/C", 1)),
                          "bits": int(snd.get("/B", 8)), "encoding": _pname(snd.get("/E")) or "Raw",
                          "compression": _pname(snd.get("/CO"))}
    if subtype == "Stamp":
        img = _stamp_image_pike(a)
        if img:
            s["image"] = img
    return s


def _stamp_image_pike(a: pikepdf.Dictionary) -> bytes | None:
    """PNG of the first image XObject inside a stamp's normal appearance (image stamps)."""
    try:
        ap = a.get("/AP")
        n = ap.get("/N") if isinstance(ap, pikepdf.Dictionary) else None
        if not isinstance(n, pikepdf.Stream):
            return None
        stack = [n]
        for _ in range(8):
            if not stack:
                break
            form = stack.pop()
            xobjs = form.get("/Resources", {}).get("/XObject", {})
            for _name, xo in xobjs.items():
                if not isinstance(xo, pikepdf.Stream):
                    continue
                if _pname(xo.get("/Subtype")) == "Image":
                    pil = pikepdf.PdfImage(xo).as_pil_image()
                    buf = io.BytesIO()
                    pil.save(buf, "PNG")
                    return buf.getvalue()
                if _pname(xo.get("/Subtype")) == "Form":
                    stack.append(xo)
    except Exception:  # noqa: BLE001
        return None
    return None


def collect_specs(path: Path, password: str | None, pages: set[int] | None = None) -> tuple[list[dict], dict]:
    """All comment specs of a PDF (page order) with unique names; ``irt`` resolved to ``inreplyto`` names."""
    with pikepdf.open(path, password=password or "") as pdf:
        specs: list[dict] = []
        by_obj: dict[tuple[int, int], dict] = {}
        used: set[str] = set()
        for pno, page in enumerate(pdf.pages):
            if pages is not None and pno not in pages:
                continue
            for a in page.obj.get("/Annots", []):
                if not isinstance(a, pikepdf.Dictionary):
                    continue
                s = spec_from_pike(a, pno)
                if s is None:
                    continue
                og = a.objgen if a.is_indirect else (0, len(specs))
                nm = s.get("name") or f"folio-{og[0]}"
                if nm in used:  # PyMuPDF names (fitz-A0) are only unique per page
                    nm = f"{nm}-{og[0]}"
                used.add(nm)
                s["name"] = nm
                s["_obj"] = og
                by_obj[og] = s
                specs.append(s)
        for s in specs:
            irt = s.pop("irt", None)
            if irt and irt in by_obj:
                s["inreplyto"] = by_obj[irt]["name"]
            elif "replytype" in s:
                s.pop("replytype")
        doc_id = None
        try:
            ids = pdf.trailer.get("/ID")
            if ids is not None and len(ids) == 2:
                doc_id = (bytes(ids[0]).hex().upper(), bytes(ids[1]).hex().upper())
        except Exception:  # noqa: BLE001
            doc_id = None
    return specs, {"ids": doc_id}


# ---- XFDF writer / reader -------------------------------------------------------------------------


def _fmt(nums: list[float]) -> str:
    return ",".join(_num(v) for v in nums)


def _hex_color(c: list[float] | None) -> str | None:
    if not c:
        return None
    return "#" + "".join(f"{max(0, min(255, round(v * 255))):02X}" for v in c[:3])


def _flags_str(f: int) -> str:
    return ",".join(name for name, bit in FLAG_BITS.items() if f & bit)


def _points_str(nums: list[float]) -> str:
    return ";".join(f"{_num(nums[i])},{_num(nums[i + 1])}" for i in range(0, len(nums) - 1, 2))


def _q(tag: str) -> str:
    return f"{{{XFDF_NS}}}{tag}"


_SAFE_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
                               remove_blank_text=False)


def specs_to_xfdf(specs: list[dict], pdf_name: str, ids: tuple[str, str] | None = None) -> bytes:
    """Serialise specs to Adobe XFDF (``<xfdf><annots>...</annots><f href/></xfdf>``)."""
    root = etree.Element(_q("xfdf"), nsmap={None: XFDF_NS})
    root.set(f"{{{XML_NS}}}space", "preserve")
    annots = etree.SubElement(root, _q("annots"))
    for s in specs:
        tag = XFDF_ELEMENTS.get(s["subtype"])
        if not tag:
            continue
        el = etree.SubElement(annots, _q(tag))
        attrs: dict[str, str | None] = {
            "page": str(s["page"]),
            "rect": _fmt(s.get("rect") or []),
            "name": s.get("name"),
            "title": s.get("title"),
            "subject": s.get("subject"),
            "creationdate": s.get("creationdate"),
            "date": s.get("date"),
            "color": _hex_color(s.get("color")),
            "interior-color": _hex_color(s.get("interior")),
            "opacity": _num(s["opacity"]) if "opacity" in s else None,
            "flags": _flags_str(s["flags"]) if s.get("flags") else None,
            "inreplyto": s.get("inreplyto"),
            "replyType": s.get("replytype") if s.get("inreplyto") else None,
            "state": s.get("state"),
            "statemodel": s.get("statemodel"),
            "icon": s.get("icon"),
            "intent": s.get("intent"),
            "symbol": s.get("symbol"),
            "width": _num(s["width"]) if "width" in s else None,
            "style": s.get("style"),
            "intensity": _num(s["intensity"]) if "intensity" in s else None,
            "dashes": _fmt(s["dashes"]) if s.get("dashes") else None,
            "fringe": _fmt(s["fringe"]) if s.get("fringe") else None,
            "justification": str(s["q"]) if "q" in s else None,
            "coords": _fmt(s["coords"]) if s.get("coords") else None,
            "callout": _fmt(s["callout"]) if s.get("callout") else None,
        }
        if s.get("line") and len(s["line"]) == 4:
            attrs["start"] = _fmt(s["line"][:2])
            attrs["end"] = _fmt(s["line"][2:])
        le = s.get("le") or []
        if le:
            attrs["head"] = le[0]
            if len(le) > 1:
                attrs["tail"] = le[1]
        if s.get("unread") is not None:
            attrs["folio-unread"] = "true" if s["unread"] else "false"
        if s["subtype"] == "FileAttachment" and s.get("file"):
            attrs["file"] = s["file"].get("name")
            if s["file"].get("desc"):
                attrs["description"] = s["file"]["desc"]
        if s["subtype"] == "Sound" and s.get("sound"):
            snd = s["sound"]
            attrs.update({"bits": str(snd["bits"]), "channels": str(snd["channels"]), "rate": _num(snd["rate"]),
                          "encoding": {"Raw": "raw", "Signed": "signed", "muLaw": "mulaw", "ALaw": "alaw"}.get(
                              snd["encoding"], "raw")})
            if snd.get("compression"):
                attrs["compression"] = snd["compression"]
        for k, v in attrs.items():
            if v is not None and v != "":
                el.set(k, str(v))
        if s.get("contents"):
            etree.SubElement(el, _q("contents")).text = s["contents"]
        if s.get("rc"):
            try:
                frag = etree.fromstring(s["rc"].encode("utf-8"), parser=_SAFE_PARSER)
                etree.SubElement(el, _q("contents-richtext")).append(frag)
            except etree.XMLSyntaxError:
                pass
        if s.get("da"):
            etree.SubElement(el, _q("defaultappearance")).text = s["da"]
        if s.get("ds"):
            etree.SubElement(el, _q("defaultstyle")).text = s["ds"]
        if s.get("vertices"):
            etree.SubElement(el, _q("vertices")).text = _points_str(s["vertices"])
        if s.get("inklist"):
            ink = etree.SubElement(el, _q("inklist"))
            for path in s["inklist"]:
                etree.SubElement(ink, _q("gesture")).text = _points_str(path)
        data = None
        if s["subtype"] == "FileAttachment" and s.get("file") and s["file"].get("data") is not None:
            data = s["file"]["data"]
        if s["subtype"] == "Sound" and s.get("sound") and s["sound"].get("data") is not None:
            data = s["sound"]["data"]
        if data is not None:
            d = etree.SubElement(el, _q("data"), MODE="raw", encoding="hex", length=str(len(data)))
            d.text = data.hex().upper()
        if s.get("image"):
            import base64

            etree.SubElement(el, _q("imagedata")).text = "data:image/png;base64," + base64.b64encode(
                s["image"]).decode()
        pop = s.get("popup")
        if pop and pop.get("rect"):
            etree.SubElement(annots[-1], _q("popup"), flags=_flags_str(pop.get("flags", 28)) or "print",
                             open="yes" if pop.get("open") else "no", page=str(s["page"]), rect=_fmt(pop["rect"]))
    etree.SubElement(root, _q("f"), href=pdf_name)
    if ids:
        etree.SubElement(root, _q("ids"), original=ids[0], modified=ids[1])
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def _local(el) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _xfdf_points(text: str | None) -> list[float]:
    return _parse_floats((text or "").replace(";", ","))


def _color_attr(v: str | None) -> list[float] | None:
    if not v:
        return None
    try:
        rgb = hex_to_rgb(v)
    except ValueError:
        return None
    return list(rgb) if rgb else None


def xfdf_to_specs(data: bytes) -> tuple[list[dict], list[str]]:
    """Parse XFDF ``<annots>`` into specs (unknown elements are reported, not fatal)."""
    try:
        root = etree.fromstring(data, parser=_SAFE_PARSER)
    except etree.XMLSyntaxError as e:
        raise _bad(f"Not a valid XFDF file: {e}", 422) from e
    if _local(root) != "xfdf":
        raise _bad("Not an XFDF file (root element must be <xfdf>)", 422)
    specs: list[dict] = []
    warnings: list[str] = []
    skipped: Counter[str] = Counter()
    for annots in (c for c in root if _local(c) == "annots"):
        for el in annots:
            tag = _local(el)
            if not tag:
                continue
            subtype = XFDF_SUBTYPES.get(tag)
            if subtype is None:
                skipped[tag] += 1
                continue
            g = el.get
            try:
                s: dict[str, Any] = {"subtype": subtype, "page": int(g("page", "0")), "rect": _parse_floats(g("rect"))}
            except ValueError:
                skipped[tag] += 1
                continue
            for attr in ("name", "title", "subject", "creationdate", "date", "inreplyto", "state", "statemodel",
                         "icon", "intent", "symbol", "style"):
                if g(attr):
                    s[attr] = g(attr)
            if g("replyType"):
                s["replytype"] = g("replyType").lower()
            elif g("inreplyto"):
                s["replytype"] = "reply"
            for attr, key in (("color", "color"), ("interior-color", "interior")):
                if (c := _color_attr(g(attr))) is not None:
                    s[key] = c
            for attr, key in (("opacity", "opacity"), ("width", "width"), ("intensity", "intensity")):
                if g(attr):
                    try:
                        s[key] = float(g(attr))
                    except ValueError:
                        pass
            if g("flags"):
                s["flags"] = _flags_from(g("flags"), 0) if all(
                    x.strip().lower() in FLAG_BITS for x in g("flags").split(",") if x.strip()) else 4
            if g("justification", "").isdigit():
                s["q"] = int(g("justification"))
            for attr, key in (("coords", "coords"), ("callout", "callout"), ("fringe", "fringe"),
                              ("dashes", "dashes")):
                if g(attr):
                    s[key] = _parse_floats(g(attr))
            if g("start") and g("end"):
                s["line"] = _parse_floats(g("start")) + _parse_floats(g("end"))
            le = [x for x in (g("head"), g("tail")) if x]
            if le:
                s["le"] = le
            if g("folio-unread"):
                s["unread"] = g("folio-unread") == "true"
            payload = None
            for child in el:
                ct = _local(child)
                if ct == "contents":
                    s["contents"] = child.text or ""
                elif ct == "contents-richtext":
                    body = next(iter(child), None)
                    if body is not None:
                        s["rc"] = etree.tostring(body, encoding="unicode")
                elif ct == "defaultappearance":
                    s["da"] = child.text or ""
                elif ct == "defaultstyle":
                    s["ds"] = child.text or ""
                elif ct == "vertices":
                    s["vertices"] = _xfdf_points(child.text)
                elif ct == "inklist":
                    s["inklist"] = [_xfdf_points(gst.text) for gst in child if _local(gst) == "gesture"]
                elif ct == "data":
                    payload = _xfdf_data(child)
                elif ct == "imagedata":
                    s["image"] = _data_url(child.text)
                elif ct == "popup":
                    s["popup"] = {"rect": _parse_floats(child.get("rect")),
                                  "open": (child.get("open") or "no").lower() == "yes", "flags": 28}
            if subtype == "FileAttachment":
                s["file"] = {"name": g("file") or "attachment", "desc": g("description"), "data": payload}
            if subtype == "Sound":
                enc = {"raw": "Raw", "signed": "Signed", "mulaw": "muLaw", "alaw": "ALaw"}.get(
                    (g("encoding") or "raw").lower(), "Raw")
                s["sound"] = {"data": payload, "rate": float(g("rate", "8000") or 8000),
                              "channels": int(g("channels", "1") or 1), "bits": int(g("bits", "8") or 8),
                              "encoding": enc, "compression": g("compression")}
            specs.append(s)
    for tag, n in skipped.items():
        warnings.append(f"Skipped {n} <{tag}> annotation(s) that cannot be imported")
    return specs, warnings


def _xfdf_data(el) -> bytes | None:
    text = re.sub(r"\s+", "", el.text or "")
    enc = (el.get("encoding") or "hex").lower()
    try:
        if enc == "hex":
            raw = bytes.fromhex(text)
        elif enc in ("base64", "b64"):
            import base64

            raw = base64.b64decode(text)
        else:
            return None
        if (el.get("filter") or "").lower() == "flatedecode":
            raw = zlib.decompress(raw)
        return raw
    except (ValueError, zlib.error):
        return None


def _data_url(text: str | None) -> bytes | None:
    import base64

    if not text:
        return None
    t = text.strip()
    if t.startswith("data:"):
        t = t.split(",", 1)[-1]
    try:
        return base64.b64decode(t)
    except ValueError:
        return None


# ---- FDF writer / reader ---------------------------------------------------------------------------


def write_fdf(path: Path, password: str | None, pdf_name: str, pages: set[int] | None = None) -> tuple[bytes, int]:
    """An FDF file with every comment dictionary copied verbatim (appearances, files and sounds included).

    Each annotation loses ``/P`` (FDF has no pages) and gains ``/Page`` (0-based); every object reachable
    from it is written with its original number, so ``/IRT`` and ``/Popup`` references keep working."""
    with pikepdf.open(path, password=password or "") as pdf:
        page_objs = {p.obj.objgen for p in pdf.pages}
        annots: list[tuple[int, pikepdf.Dictionary]] = []
        for pno, page in enumerate(pdf.pages):
            if pages is not None and pno not in pages:
                continue
            for a in page.obj.get("/Annots", []):
                if isinstance(a, pikepdf.Dictionary) and _pname(a.get("/Subtype")) not in NON_MARKUP:
                    annots.append((pno, a))
                    pop = a.get("/Popup")
                    if isinstance(pop, pikepdf.Dictionary):
                        annots.append((pno, pop))
        chosen = {a.objgen for _p, a in annots if a.is_indirect}
        out: dict[int, bytes] = {}
        queue: list[pikepdf.Object] = []

        def visit(obj) -> None:
            if isinstance(obj, (pikepdf.Dictionary, pikepdf.Array, pikepdf.Stream)) and obj.is_indirect:
                og = obj.objgen
                if og in page_objs or og[0] in out or og in chosen:
                    return
                out[og[0]] = b""  # reserve, filled below
                queue.append(obj)
            elif isinstance(obj, pikepdf.Dictionary):
                for _k, v in obj.items():
                    visit(v)
            elif isinstance(obj, pikepdf.Array):
                for v in obj:
                    visit(v)

        def serialise(obj) -> bytes:
            if isinstance(obj, pikepdf.Stream):
                raw = obj.read_raw_bytes()
                d = pikepdf.Dictionary({k: v for k, v in obj.stream_dict.items() if k != "/Length"})
                d.Length = len(raw)
                return d.unparse() + b"\nstream\n" + raw + b"\nendstream"
            return obj.unparse()

        body: list[bytes] = []
        annot_refs: list[str] = []
        for pno, a in annots:
            d = pikepdf.Dictionary({k: v for k, v in a.items() if k not in ("/P", "/StructParent", "/OC")})
            d.Page = pno
            if "/IRT" in d and (not d.IRT.is_indirect or d.IRT.objgen not in chosen):
                del d["/IRT"]
                if "/RT" in d:
                    del d["/RT"]
            for _k, v in d.items():
                visit(v)
            num = a.objgen[0]
            body.append(f"{num} 0 obj\n".encode() + d.unparse() + b"\nendobj\n")
            if _pname(a.get("/Subtype")) != "Popup":
                annot_refs.append(f"{num} 0 R")
        while queue:
            obj = queue.pop()
            out[obj.objgen[0]] = serialise(obj)
            if isinstance(obj, pikepdf.Stream):
                for _k, v in obj.stream_dict.items():
                    visit(v)
            elif isinstance(obj, pikepdf.Dictionary):
                for _k, v in obj.items():
                    visit(v)
            elif isinstance(obj, pikepdf.Array):
                for v in obj:
                    visit(v)
        for num, data in sorted(out.items()):
            body.append(f"{num} 0 obj\n".encode() + data + b"\nendobj\n")
        root_num = max([0, *out.keys(), *(a.objgen[0] for _p, a in annots)]) + 1
        fname = pikepdf.String(pdf_name).unparse()
        root = (f"{root_num} 0 obj\n<< /FDF << /Annots [ {' '.join(annot_refs)} ] /F ".encode() + fname
                + b" >> >>\nendobj\n")
    fdf = b"%FDF-1.2\n%\xe2\xe3\xcf\xd3\n" + root + b"".join(body)
    fdf += f"trailer\n<< /Root {root_num} 0 R >>\n%%EOF\n".encode()
    return fdf, len(annot_refs)


def fdf_to_specs(data: bytes) -> tuple[list[dict], list[str]]:
    """Read the ``/FDF /Annots`` of an FDF file (parsed by qpdf after swapping the header)."""
    head = data[:1024]
    pos = head.find(b"%FDF-")
    if pos < 0:
        raise _bad("Not an FDF file", 422)
    roots = re.findall(rb"/Root\s+(\d+)\s+(\d+)\s+R", data)
    if not roots:
        raise _bad("The FDF file has no /Root", 422)
    root_ref = b"%s %s R" % roots[-1]
    nums = [int(n) for n in re.findall(rb"(?:^|[\r\n\s])(\d+)\s+\d+\s+obj\b", data)]
    n = max(nums, default=0) + 1
    # qpdf insists on a page tree: append a one-page tree plus a catalog that points at the FDF root,
    # and a trailer naming that catalog (qpdf reconstructs the cross-reference table on open).
    shim = (b"\n%d 0 obj\n<< /Type /Pages /Kids [ %d 0 R ] /Count 1 >>\nendobj\n" % (n, n + 2)
            + b"%d 0 obj\n<< /Type /Catalog /Pages %d 0 R /FolioFDF %s >>\nendobj\n" % (n + 1, n, root_ref)
            + b"%d 0 obj\n<< /Type /Page /Parent %d 0 R /MediaBox [ 0 0 1 1 ] >>\nendobj\n" % (n + 2, n)
            + b"trailer\n<< /Root %d 0 R /Size %d >>\n%%%%EOF\n" % (n + 1, n + 3))
    patched = data[:pos] + b"%PDF-" + data[pos + 5 :] + shim
    try:
        pdf = pikepdf.open(io.BytesIO(patched), attempt_recovery=True, ignore_xref_streams=False)
    except pikepdf.PdfError as e:
        raise _bad(f"Could not read the FDF file: {e}", 422) from e
    warnings: list[str] = []
    specs: list[dict] = []
    with pdf:
        root = pdf.Root.get("/FolioFDF")
        fdf = root.get("/FDF") if isinstance(root, pikepdf.Dictionary) else None
        annots = fdf.get("/Annots") if isinstance(fdf, pikepdf.Dictionary) else None
        if annots is None:
            raise _bad("The FDF file contains no annotations (only form data?)", 422)
        by_obj: dict[tuple[int, int], dict] = {}
        used: set[str] = set()
        for a in annots:
            if not isinstance(a, pikepdf.Dictionary):
                continue
            s = spec_from_pike(a, int(a.get("/Page", 0)))
            if s is None:
                continue
            nm = s.get("name") or f"fdf-{a.objgen[0]}"
            if nm in used:
                nm = f"{nm}-{a.objgen[0]}"
            used.add(nm)
            s["name"] = nm
            by_obj[a.objgen] = s
            specs.append(s)
        for s in specs:
            irt = s.pop("irt", None)
            if irt and irt in by_obj:
                s["inreplyto"] = by_obj[irt]["name"]
            elif "replytype" in s:
                s.pop("replytype")
    return specs, warnings


# ---- creating annotations from specs ------------------------------------------------------------


def _mu_point(page: pymupdf.Page, x: float, y: float) -> pymupdf.Point:
    return pymupdf.Point(x, y) * page.transformation_matrix


def _mu_rect(page: pymupdf.Page, r: list[float]) -> pymupdf.Rect:
    return (pymupdf.Rect(*r[:4]) * page.transformation_matrix).normalize()


def _inner(r: list[float], fringe: list[float] | None) -> list[float]:
    if not fringe or len(fringe) != 4:
        return r
    x0, y0, x1, y1 = r
    out = [x0 + fringe[0], y0 + fringe[1], x1 - fringe[2], y1 - fringe[3]]
    return out if out[2] > out[0] and out[3] > out[1] else r


def _da_parts(da: str | None) -> tuple[float, tuple[float, float, float], str]:
    size, color, font = 11.0, (0.0, 0.0, 0.0), "helv"
    if not da:
        return size, color, font
    m = re.search(r"/([A-Za-z0-9_\-+]+)\s+([\d.]+)\s+Tf", da)
    if m:
        size = float(m.group(2)) or 11.0
        base = m.group(1).lower()
        font = "tiro" if base.startswith(("tiro", "times")) else "cour" if base.startswith("cour") else "helv"
    m = re.search(r"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+rg", da)
    if m:
        color = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
    else:
        m = re.search(r"([\d.]+)\s+g\b", da)
        if m:
            v = float(m.group(1))
            color = (v, v, v)
    return size, color, font


def _le_code(name: str | None) -> int:
    return LINE_ENDS.index(name) if name in LINE_ENDS else 0


AREA_TYPES = {"Square", "Circle", "FreeText", "Stamp", "Caret", "Redact"}  # need a non-empty rect


def create_from_spec(doc: pymupdf.Document, page: pymupdf.Page, s: dict, warnings: list[str]) -> int | None:
    """Recreate one annotation; a malformed one (degenerate rect, bad geometry) is skipped with a warning
    so one bad element in a third-party XFDF/FDF does not abort the whole import."""
    st = s.get("subtype") or "?"
    rect = s.get("rect") or []
    if len(rect) == 4 and not all(math.isfinite(v) and abs(v) <= MAX_COORD for v in rect):
        warnings.append(f"Skipped a {st} annotation with out-of-range coordinates")
        return None
    if len(rect) == 4 and st in AREA_TYPES and (abs(rect[2] - rect[0]) < 0.5 or abs(rect[3] - rect[1]) < 0.5):
        warnings.append(f"Skipped a {st} annotation with an empty rect ({', '.join(_num(v) for v in rect)})")
        return None
    before = {a.xref for a in page.annots()}
    try:
        return _create_from_spec(doc, page, s, warnings)
    except Exception as e:  # noqa: BLE001 - MuPDF raises its own FzError* classes too
        for a in list(page.annots()):  # drop a half-built annotation
            if a.xref not in before:
                page.delete_annot(a)
        warnings.append(f"Skipped a {st} annotation that could not be recreated ({e})")
        return None


def _create_from_spec(doc: pymupdf.Document, page: pymupdf.Page, s: dict, warnings: list[str]) -> int | None:
    """Recreate one annotation (without its ``/IRT``, set in a second pass). Returns its xref."""
    st = s["subtype"]
    rect = s.get("rect") or []
    if len(rect) != 4 and st not in ("Ink",):
        warnings.append(f"Skipped a {st} annotation without a valid rect")
        return None
    color = tuple(s["color"]) if s.get("color") else None
    interior = tuple(s["interior"]) if s.get("interior") else None
    cloudy = s.get("style") == "cloudy"
    raw_ap = False  # True when the annotation's appearance must not be redrawn by MuPDF
    is_child_text = st == "Text" and s.get("inreplyto") and (s.get("state") or s.get("replytype") == "reply")
    a: pymupdf.Annot | None = None
    xref: int | None = None
    if is_child_text:
        a = page.add_text_annot((page.rect.x0 + 1, page.rect.y0 + 1), s.get("contents") or "", icon="Comment")
        xref = a.xref
        doc.xref_set_key(xref, "Rect", "[" + " ".join(_num(v) for v in rect) + "]")
        doc.xref_set_key(xref, "AP", f"<</N {_empty_ap(doc)} 0 R>>")
        raw_ap = True
    elif st == "Text":
        icon = s.get("icon") if s.get("icon") in TEXT_ICONS else "Note"
        r = _mu_rect(page, rect)
        a = page.add_text_annot(r.tl, s.get("contents") or "", icon=icon)
    elif st in TEXT_MARKUPS:
        c = s.get("coords") or []
        quads = []
        for i in range(0, len(c) - 7, 8):
            p = [_mu_point(page, c[i + k], c[i + k + 1]) for k in range(0, 8, 2)]
            quads.append(pymupdf.Quad(p[0], p[1], p[2], p[3]))
        if not quads:
            quads = [_mu_rect(page, rect).quad]
        fn = {"Highlight": page.add_highlight_annot, "Underline": page.add_underline_annot,
              "StrikeOut": page.add_strikeout_annot, "Squiggly": page.add_squiggly_annot}[st]
        a = fn(quads=quads)
    elif st == "FreeText":
        size, tcolor, font = _da_parts(s.get("da"))
        box = _mu_rect(page, _inner(rect, s.get("fringe")))
        kw: dict[str, Any] = {"fontsize": size, "fontname": font, "text_color": tcolor, "fill_color": color,
                              "border_width": s.get("width", 0 if not s.get("callout") else 1),
                              "opacity": s.get("opacity", 1.0), "align": s.get("q", 0)}
        cl = s.get("callout") or []
        if s.get("intent") == "FreeTextCallout" and len(cl) >= 4:
            kw["callout"] = [_mu_point(page, cl[i], cl[i + 1]) for i in range(0, min(len(cl), 6) - 1, 2)]
            kw["line_end"] = _le_code((s.get("le") or ["None"])[0])
        else:
            # MuPDF grows a plain text box by half the border width on each side; undo that so the
            # recreated /Rect equals the exported one (no drift across export/import cycles).
            half = float(kw["border_width"] or 0) / 2
            if half and box.width > 2 * half and box.height > 2 * half:
                box = pymupdf.Rect(box.x0 + half, box.y0 + half, box.x1 - half, box.y1 - half)
        a = page.add_freetext_annot(box, s.get("contents") or "", **kw)
        raw_ap = True  # already drawn with its colours; update() would reset them
        color = None
    elif st in ("Square", "Circle"):
        r = _mu_rect(page, _inner(rect, s.get("fringe")))
        a = page.add_rect_annot(r) if st == "Square" else page.add_circle_annot(r)
    elif st in ("Polygon", "PolyLine"):
        v = s.get("vertices") or []
        pts = [_mu_point(page, v[i], v[i + 1]) for i in range(0, len(v) - 1, 2)]
        if len(pts) < 2:
            warnings.append(f"Skipped a {st} without vertices")
            return None
        a = page.add_polygon_annot(pts) if st == "Polygon" else page.add_polyline_annot(pts)
    elif st == "Line":
        line = s.get("line") or []
        if len(line) != 4:
            warnings.append("Skipped a Line without start/end points")
            return None
        a = page.add_line_annot(_mu_point(page, line[0], line[1]), _mu_point(page, line[2], line[3]))
    elif st == "Ink":
        paths = [[_mu_point(page, p[i], p[i + 1]) for i in range(0, len(p) - 1, 2)] for p in s.get("inklist") or []]
        paths = [[tuple(pt) for pt in p] for p in paths if p]
        if not paths:
            warnings.append("Skipped an Ink annotation without strokes")
            return None
        a = page.add_ink_annot(paths)
    elif st == "Stamp":
        r = _mu_rect(page, rect)
        name = s.get("icon") or "Draft"
        known = {n.lower(): i for i, n in enumerate(STAMP_NAMES)}
        if s.get("image"):
            try:
                a = page.add_stamp_annot(r, stamp=s["image"])
                raw_ap = True
                # the image was rendered from the original rect: keep that rect, not MuPDF's aspect fit
                doc.xref_set_key(a.xref, "Rect", "[" + " ".join(_num(v) for v in rect) + "]")
            except Exception:  # noqa: BLE001
                a = None
        if a is None and name.lower() in known:
            a = page.add_stamp_annot(r, stamp=known[name.lower()])
        if a is None:
            a = page.add_stamp_annot(r, stamp=0)
            # MuPDF fits the rect to its built-in stamp's aspect ratio; a text label uses the exact rect
            doc.xref_set_key(a.xref, "Rect", "[" + " ".join(_num(v) for v in rect) + "]")
            _text_stamp_ap(doc, a.xref, name.lstrip("#") or "Stamp", tuple(color or (0.8, 0.1, 0.1)))
            raw_ap = True
    elif st == "Caret":
        r = _mu_rect(page, _inner(rect, s.get("fringe")))
        a = page.add_caret_annot(r.tl)
        a.set_rect(r)
    elif st == "FileAttachment":
        f = s.get("file") or {}
        if f.get("data") is None:
            warnings.append(f"Skipped file attachment {f.get('name')!r}: the file data is missing")
            return None
        icon = s.get("icon") if s.get("icon") in FILE_ICONS else "PushPin"
        a = page.add_file_annot(_mu_rect(page, rect).tl, f["data"], f.get("name") or "attachment",
                                ufilename=f.get("name"), desc=f.get("desc"), icon=icon)
    elif st == "Sound":
        snd = s.get("sound") or {}
        if snd.get("data") is None:
            warnings.append("Skipped a sound comment: the sound data is missing")
            return None
        params: dict[str, Any] = {"R": int(snd.get("rate", 8000)), "C": int(snd.get("channels", 1)),
                                  "B": int(snd.get("bits", 8)), "E": snd.get("encoding") or "Raw"}
        if snd.get("compression"):
            params["CO"] = snd["compression"]
        icon = s.get("icon") if s.get("icon") in SOUND_ICONS else "Speaker"
        xref = add_sound_annot(doc, page, _mu_rect(page, rect).tl, snd["data"], params, icon,
                               tuple(color or (0.1, 0.3, 0.8)))
        raw_ap = True
    elif st == "Redact":
        a = page.add_redact_annot(_mu_rect(page, rect))
    else:
        warnings.append(f"Skipped unsupported annotation type {st}")
        return None

    if a is not None:
        xref = a.xref
        if not raw_ap:
            kw2: dict[str, Any] = {}
            if color is not None:
                kw2["stroke"] = color
            if interior is not None and st in FILL_TYPES:
                kw2["fill"] = interior
            if kw2:
                a.set_colors(**kw2)
            if st in ("Square", "Circle", "Polygon", "PolyLine", "Line", "Ink") and (
                    "width" in s or cloudy or s.get("dashes")):
                a.set_border(width=s.get("width", 1), dashes=[int(d) for d in s.get("dashes") or []] or None,
                             clouds=int(s.get("intensity", 1)) if cloudy and st != "PolyLine" else -1)
            if st in ("Line", "PolyLine") and s.get("le"):
                le = s["le"] + ["None"]
                a.set_line_ends(_le_code(le[0]), _le_code(le[1]))
            if "opacity" in s and s["opacity"] < 1:
                a.set_opacity(s["opacity"])
        info: dict[str, str] = {}
        if s.get("title"):
            info["title"] = s["title"]
        if s.get("subject"):
            info["subject"] = s["subject"]
        if s.get("contents") is not None and st != "FreeText":
            info["content"] = s["contents"]
        if info:
            a.set_info(**info)
        pop = s.get("popup")
        if pop and len(pop.get("rect") or []) == 4 and not is_child_text and st not in ("Sound",):
            try:
                a.set_popup(_mu_rect(page, pop["rect"]))
                a.set_open(bool(pop.get("open")))
            except Exception:  # noqa: BLE001
                pass
        if not raw_ap:
            a.update()
    assert xref is not None
    # raw keys MuPDF does not manage (or would have overwritten)
    if raw_ap:
        if color is not None and st not in ("Stamp",):
            doc.xref_set_key(xref, "C", "[" + " ".join(_num(v) for v in color) + "]")
        if "opacity" in s and s["opacity"] < 1 and st not in ("FreeText",):
            doc.xref_set_key(xref, "CA", _num(s["opacity"]))
        for key, attr in (("T", "title"), ("Subj", "subject")):
            if s.get(attr):
                _set_str(doc, xref, key, s[attr])
        if s.get("contents") is not None and st not in ("FreeText",):
            _set_str(doc, xref, "Contents", s["contents"])
    if st == "FreeText":
        if s.get("intent") and s["intent"] != "FreeTextCallout":
            doc.xref_set_key(xref, "IT", "/" + s["intent"])
        if cloudy:
            doc.xref_set_key(xref, "BE", f"<</S /C /I {int(s.get('intensity', 1))}>>")
    if st == "Caret":
        doc.xref_set_key(xref, "Sy", "/" + (s.get("symbol") or "None"))
    if s.get("icon") and st in ("Stamp",) and s["icon"] not in STAMP_NAMES:
        doc.xref_set_key(xref, "Name", _pdf_name(s["icon"]))
    if s.get("rc"):
        _set_str(doc, xref, "RC", s["rc"])
    if s.get("ds"):
        _set_str(doc, xref, "DS", s["ds"])
    _set_str(doc, xref, "NM", s.get("name") or str(uuid.uuid4()))
    now = _pdf_now()
    _set_str(doc, xref, "CreationDate", _to_pdf_date(s.get("creationdate")) or now)
    _set_str(doc, xref, "M", _to_pdf_date(s.get("date")) or _to_pdf_date(s.get("creationdate")) or now)
    if s.get("state"):
        _set_str(doc, xref, "State", s["state"])
        _set_str(doc, xref, "StateModel", s.get("statemodel") or (
            "Marked" if s["state"] in MARKED_STATES else "Review"))
        _drop_popup(doc, page, xref)
    if "flags" in s:
        doc.xref_set_key(xref, "F", str(s["flags"]))
    elif s.get("state"):
        doc.xref_set_key(xref, "F", str(STATE_FLAGS))
    if s.get("unread") is not None:
        doc.xref_set_key(xref, "FolioUnread", "true" if s["unread"] else "false")
    return xref


def import_specs(doc: pymupdf.Document, specs: list[dict], offset: int, warnings: list[str]) -> dict[str, Any]:
    """Create all specs, then link threads: ``inreplyto`` names -> the new (or existing) xrefs."""
    existing = {e.nm: x for x, e in _index(doc).items() if e.nm}
    name_map: dict[str, int] = {}
    made: list[tuple[int, dict]] = []
    off_page = 0
    for s in specs:
        pno = s["page"] + offset
        if pno < 0 or pno >= doc.page_count:
            off_page += 1
            continue
        page = doc[pno]
        nm = s.get("name")
        if nm and (nm in existing or nm in name_map):
            s = {**s, "name": str(uuid.uuid4())}
        xref = create_from_spec(doc, page, s, warnings)
        if xref is None:
            continue
        if nm:
            name_map[nm] = xref
        made.append((xref, s))
    linked = 0
    for xref, s in made:
        target = s.get("inreplyto")
        if not target:
            continue
        parent = name_map.get(target) or existing.get(target)
        if parent is None:
            warnings.append(f"Reply {s.get('name')!r} refers to a missing comment {target!r}; kept as a comment")
            continue
        doc.xref_set_key(xref, "IRT", f"{parent} 0 R")
        if s.get("replytype") == "group":
            doc.xref_set_key(xref, "RT", "/Group")
        elif not s.get("state"):
            doc.xref_set_key(xref, "RT", "/R")
        linked += 1
    if off_page:
        warnings.append(f"{off_page} annotation(s) pointed past the last page and were skipped")
    return {"imported": len(made), "linked": linked, "skipped_pages": off_page}


# ---- export / import endpoints ---------------------------------------------------------------------


class ExportRequest(_FileReq):
    format: Literal["xfdf", "fdf"] = "xfdf"
    pages: str | None = None
    author: str | None = None


def _filter_specs(specs: list[dict], author: str | None) -> list[dict]:
    if not author:
        return specs
    wanted = {a.strip().lower() for a in author.split(",") if a.strip()}
    keep = {s["name"] for s in specs if (s.get("title") or "").lower() in wanted and not s.get("inreplyto")}
    changed = True
    while changed:  # keep the whole thread of every kept comment
        changed = False
        for s in specs:
            if s["name"] not in keep and s.get("inreplyto") in keep:
                keep.add(s["name"])
                changed = True
    return [s for s in specs if s["name"] in keep]


def _stamp_pngs(path: Path, password: str | None, specs: list[dict]) -> None:
    """Vector stamps (not image stamps) are exported as a PNG rendering of their appearance."""
    todo = [s for s in specs if s["subtype"] == "Stamp" and not s.get("image")
            and (s.get("icon") or "") not in STAMP_NAMES]
    if not todo:
        return
    doc = pymupdf.open(path)
    try:
        if doc.needs_pass:
            doc.authenticate(password or "")
        for s in todo:
            page = doc[s["page"]]
            a = page.load_annot(s["_obj"][0])
            if a is not None:
                s["image"] = a.get_pixmap(dpi=150, alpha=True).tobytes("png")
    except Exception:  # noqa: BLE001 - a stamp we cannot render keeps its icon name only
        pass
    finally:
        doc.close()


@router.post("/export", response_model=ToolResult)
def export_comments(req: ExportRequest):
    sf = require_pdf(req.file_id)
    doc = open_pdf(req.file_id, req.password)
    try:
        pages = set(parse_page_spec(req.pages, doc.page_count)) if req.pages else None
    except ValueError as e:
        raise _bad(f"Invalid page selection: {e}", 422) from e
    finally:
        doc.close()
    try:
        if req.format == "fdf":
            if req.author:
                raise _bad("Author filtering is available for XFDF export only", 422)
            data, n = write_fdf(sf.fs_path, req.password, sf.name, pages)
            out = store.save_bytes(data, with_suffix(sf.name, "-comments", ".fdf"), "application/vnd.fdf")
            return ToolResult(outputs=[file_out(out)], data={"format": "fdf", "count": n})
        specs, meta = collect_specs(sf.fs_path, req.password, pages)
    except pikepdf.PasswordError as e:
        raise _bad("PDF is password protected", 401) from e
    specs = _filter_specs(specs, req.author)
    _stamp_pngs(sf.fs_path, req.password, specs)
    xml = specs_to_xfdf(specs, sf.name, meta.get("ids"))
    out = store.save_bytes(xml, with_suffix(sf.name, "-comments", ".xfdf"), "application/vnd.adobe.xfdf")
    roots = sum(1 for s in specs if not s.get("inreplyto"))
    return ToolResult(outputs=[file_out(out)], data={
        "format": "xfdf", "count": len(specs), "comments": roots, "replies_and_states": len(specs) - roots,
        "by_type": dict(Counter(s["subtype"] for s in specs)),
    })


class ImportRequest(_FileReq):
    xfdf_file_id: str
    mode: Literal["merge", "replace"] = "merge"
    offset_pages: int = 0


def _delete_all_comments(doc: pymupdf.Document) -> int:
    idx = _index(doc)
    n = 0
    for e in sorted(idx.values(), key=lambda e: len(_ancestors(idx, e)), reverse=True):
        page = doc[e.pno]
        a = page.load_annot(e.xref)
        if a is not None:
            page.delete_annot(a)
            n += 1
    return n


@router.post("/import", response_model=ToolResult)
def import_comments(req: ImportRequest):
    """Import XFDF (or FDF) comments, recreating threads, states and groups."""
    src = store.get(req.xfdf_file_id)
    data = src.fs_path.read_bytes()
    head = data[:1024].lstrip()
    if b"%FDF-" in data[:1024]:
        specs, warnings = fdf_to_specs(data)
        fmt = "fdf"
    elif b"<xfdf" in data[:4096] or head.startswith(b"<?xml"):
        specs, warnings = xfdf_to_specs(data)
        fmt = "xfdf"
    else:
        raise _bad(f"{src.name} is neither an XFDF nor an FDF file", 422)
    doc = open_pdf(req.file_id, req.password)
    try:
        removed = _delete_all_comments(doc) if req.mode == "replace" else 0
        if not specs:
            warnings.append("The file contained no comments")
        stats = import_specs(doc, specs, req.offset_pages, warnings)
        return _result(doc, _src_name(req.file_id), "-imported", {"format": fmt, "removed": removed, **stats},
                       warnings)
    finally:
        doc.close()


# ---- migrate between revisions ----------------------------------------------------------------------


class MigrateRequest(BaseModel):
    source_file_id: str | None = None
    target_file_id: str | None = None
    file_id: str | None = None
    file_ids: list[str] | None = None
    source_password: str | None = None
    target_password: str | None = None
    password: str | None = None
    mode: Literal["merge", "replace"] = "merge"

    def ids(self) -> tuple[str, str]:
        src, tgt = self.source_file_id, self.target_file_id
        ids = list(self.file_ids or [])
        if not src and ids:
            src = ids[0]
        if not tgt:
            tgt = self.file_id if self.file_id and self.file_id != src else (ids[1] if len(ids) > 1 else None)
        if not src or not tgt:
            raise _bad("Provide the source (commented) and target (new revision) PDFs", 422)
        if src == tgt:
            raise _bad("Source and target must be different files", 422)
        return src, tgt


@router.post("/migrate", response_model=ToolResult)
def migrate(req: MigrateRequest):
    """Copy every comment (with appearances, replies, states, groups and popups) to another revision.

    Annotation objects are copied verbatim with pikepdf (``/P``, ``/Popup`` and ``/IRT`` are cut before the
    deep copy so the source page tree is not dragged along, then re-pointed); pages are matched by index."""
    src_id, tgt_id = req.ids()
    src_sf, tgt_sf = require_pdf(src_id), require_pdf(tgt_id)
    warnings: list[str] = []
    try:
        src = pikepdf.open(src_sf.fs_path, password=req.source_password or req.password or "")
        tgt = pikepdf.open(tgt_sf.fs_path, password=req.target_password or req.password or "")
    except pikepdf.PasswordError as e:
        raise _bad("A PDF is password protected; pass source_password / target_password", 401) from e
    try:
        ns, nt = len(src.pages), len(tgt.pages)
        if ns != nt:
            warnings.append(f"Page counts differ (source {ns}, target {nt}); comments are matched by page number"
                            + (f" and those on pages {nt + 1}-{ns} were skipped" if ns > nt else ""))
        removed = 0
        if req.mode == "replace":
            for tp in tgt.pages:
                annots = tp.obj.get("/Annots")
                if annots is None:
                    continue
                keep = pikepdf.Array([a for a in annots if _pname(a.get("/Subtype")) in NON_MARKUP - {"Popup"}])
                removed += len(annots) - len(keep)
                tp.obj.Annots = keep
        existing_nm = {str(a.NM) for tp in tgt.pages for a in tp.obj.get("/Annots", []) if "/NM" in a}
        mapping: dict[tuple[int, int], tuple[pikepdf.Dictionary, pikepdf.Dictionary, int]] = {}
        skipped = 0
        drop = {"/P", "/Popup", "/IRT", "/Parent", "/StructParent", "/OC"}
        for i, sp in enumerate(src.pages):
            for a in sp.obj.get("/Annots", []):
                if not isinstance(a, pikepdf.Dictionary) or _pname(a.get("/Subtype")) in NON_MARKUP:
                    continue
                if i >= nt:
                    skipped += 1
                    continue
                tp = tgt.pages[i]
                shallow = src.make_indirect(pikepdf.Dictionary({k: v for k, v in a.items() if k not in drop}))
                new = tgt.copy_foreign(shallow)
                new.P = tp.obj
                if "/NM" in new and str(new.NM) in existing_nm:
                    new.NM = pikepdf.String(str(uuid.uuid4()))
                if "/Annots" not in tp.obj:
                    tp.obj.Annots = pikepdf.Array()
                tp.obj.Annots.append(new)
                mapping[a.objgen] = (new, a, i)
        for _og, (new, a, i) in mapping.items():
            irt = a.get("/IRT")
            if irt is not None:
                if irt.is_indirect and irt.objgen in mapping:
                    new.IRT = mapping[irt.objgen][0]
                else:
                    if "/RT" in new:
                        del new["/RT"]
            pop = a.get("/Popup")
            if isinstance(pop, pikepdf.Dictionary):
                tp = tgt.pages[i]
                shallow = src.make_indirect(pikepdf.Dictionary({k: v for k, v in pop.items() if k not in drop}))
                pnew = tgt.copy_foreign(shallow)
                pnew.Parent = new
                pnew.P = tp.obj
                new.Popup = pnew
                tp.obj.Annots.append(pnew)
        file_id, path = store.output_path(with_suffix(tgt_sf.name, "-comments"))
        tgt.save(path, encryption=tgt.is_encrypted or None)
        sf = store.register_output(file_id, path, "application/pdf")
    finally:
        src.close()
        tgt.close()
    if not mapping:
        warnings.append("The source document has no comments to migrate")
    return ToolResult(outputs=[file_out(sf)], data={
        "file_id": sf.file_id, "migrated": len(mapping), "skipped": skipped, "removed": removed,
        "source_pages": ns, "target_pages": nt,
    }, warnings=warnings)


# ---- comment summary ------------------------------------------------------------------------------


class IncludeOpts(BaseModel):
    author: bool = True
    date: bool = True
    page: bool = True
    type: bool = True
    state: bool = True
    replies: bool = True


class SummaryRequest(_FileReq):
    layout: Literal[
        "document-and-comments-with-connectors", "comments-only", "pages-with-sequence-numbers", "side-by-side"
    ] = "document-and-comments-with-connectors"
    include: IncludeOpts = Field(default_factory=IncludeOpts)
    include_author: bool | None = None
    include_date: bool | None = None
    include_page: bool | None = None
    include_type: bool | None = None
    include_state: bool | None = None
    include_replies: bool | None = None
    include_empty_pages: bool = True
    sort: Literal["page", "author", "date", "type"] = "page"
    font_size: float = Field(default=9, ge=6, le=16)
    paper: Literal["A4", "Letter"] = "A4"
    format: Literal["pdf", "csv", "xlsx"] = "pdf"
    author: str | None = None
    type: str | None = None
    state: str | None = None
    pages: str | None = None

    def inc(self) -> IncludeOpts:
        inc = self.include.model_copy()
        for k in ("author", "date", "page", "type", "state", "replies"):
            v = getattr(self, f"include_{k}")
            if v is not None:
                setattr(inc, k, v)
        return inc


class _Writer:
    """Wrapped-text drawing with a Unicode-capable font when the content needs one."""

    def __init__(self, sample: str, size: float) -> None:
        self.size = size
        self.extra: pymupdf.Font | None = None
        if needs_fallback_font(sample):
            # Droid Sans Fallback (built in) covers Latin, Greek, Cyrillic and CJK, and MuPDF writes a
            # ToUnicode map for it that extracts spaces/hyphens as themselves. System TTFs such as Arial
            # share one glyph between space/NBSP and hyphen/soft hyphen, so text copied out of the summary
            # would contain U+00A0/U+00AD. The TTF is only used for characters the fallback font lacks
            # (Arabic, Hebrew, ...), as separate runs.
            self.font = pymupdf.Font("cjk")
            self.bold = self.font
            if any(not self.font.has_glyph(ord(ch)) for ch in sample if not ch.isspace()):
                ttf = find_font_file(UNICODE_TTF_CANDIDATES)
                self.extra = pymupdf.Font(fontfile=str(ttf)) if ttf else None
        else:
            self.font = pymupdf.Font("helv")
            self.bold = pymupdf.Font("hebo")

    def _runs(self, text: str, bold: bool) -> list[tuple[str, pymupdf.Font]]:
        """Split ``text`` into runs that each use one font (main font unless it lacks the glyph)."""
        main = self.bold if bold else self.font
        if self.extra is None:
            return [(text, main)]
        runs: list[tuple[str, pymupdf.Font]] = []
        for ch in text:
            f = main if ch.isspace() or main.has_glyph(ord(ch)) or not self.extra.has_glyph(ord(ch)) else self.extra
            if runs and runs[-1][1] is f:
                runs[-1] = (runs[-1][0] + ch, f)
            else:
                runs.append((ch, f))
        return runs

    def length(self, text: str, size: float, bold: bool = False) -> float:
        return sum(f.text_length(t, fontsize=size) for t, f in self._runs(text, bold))

    def wrap(self, text: str, width: float, size: float | None = None, bold: bool = False) -> list[str]:
        size = size or self.size
        lines: list[str] = []
        for para in (text or "").replace("\r", "").split("\n"):
            words = para.split(" ")
            cur = ""
            for w in words:
                cand = f"{cur} {w}" if cur else w
                if self.length(cand, size, bold) <= width:
                    cur = cand
                    continue
                if cur:
                    lines.append(cur)
                while self.length(w, size, bold) > width and len(w) > 1:  # hard-break long words
                    k = len(w)
                    while k > 1 and self.length(w[:k], size, bold) > width:
                        k -= 1
                    lines.append(w[:k])
                    w = w[k:]
                cur = w
            lines.append(cur)
        return lines

    def draw(self, page: pymupdf.Page, x: float, y: float, lines: list[str], size: float | None = None,
             bold: bool = False, color=(0, 0, 0)) -> float:
        """Draw lines with the first baseline at ``y + size``; returns the y below the last line."""
        size = size or self.size
        tw = pymupdf.TextWriter(page.rect, color=color)
        lead = size * 1.25
        for i, line in enumerate(lines):
            if not line:
                continue
            cx = x
            for text, font in self._runs(line, bold):
                tw.append((cx, y + size + i * lead), text, font=font, fontsize=size)
                cx += font.text_length(text, fontsize=size)
        tw.write_text(page)
        return y + len(lines) * lead


# ---- right-to-left paragraphs (Arabic, Hebrew, Syriac, Thaana, N'Ko) ----------------------------

_RTL_RE = re.compile(r"[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]")
# Fonts tried for RTL paragraphs, in order: Noto families shipped next to AM PDF Editor (FOLIO_FONTMATCH_NOTO_DIR,
# OCRmyPDF data, distro Noto packages), then common system fonts with complete Arabic/Hebrew cmaps.
# The first one that has every glyph of the paragraph is used; when none does, MuPDF's own bundled
# Noto Naskh Arabic / Noto Serif Hebrew fallback fonts are picked by the HTML layout.
_RTL_FONT_FILES = (
    "NotoSansArabic-Regular.ttf",
    "NotoNaskhArabic-Regular.ttf",
    "NotoSansHebrew-Regular.ttf",
    "segoeui.ttf",
    "tahoma.ttf",
    "arial.ttf",
    "DejaVuSans.ttf",
    "FreeSans.ttf",
)
_RTL_BOLD = {"segoeui.ttf": "segoeuib.ttf", "tahoma.ttf": "tahomabd.ttf", "arial.ttf": "arialbd.ttf",
             "DejaVuSans.ttf": "DejaVuSans-Bold.ttf", "FreeSans.ttf": "FreeSansBold.ttf"}  # fmt: skip
_rtl_fonts: list[tuple[Path, pymupdf.Font]] | None = None


def has_rtl(text: str | None) -> bool:
    """True when ``text`` contains right-to-left script (Arabic, Hebrew, ...)."""
    return bool(_RTL_RE.search(text or ""))


def _rtl_font_candidates() -> list[tuple[Path, pymupdf.Font]]:
    global _rtl_fonts
    if _rtl_fonts is None:
        # Font lookup must stay side-effect free: importing app.fontmatch pulls in
        # ocrmypdf, which monkeypatches pdfminer process-wide and corrupts later
        # text extraction (/api/extract/structure*). Use the plain file finder only.
        found: list[tuple[Path, pymupdf.Font]] = []
        for name in _RTL_FONT_FILES:
            path = find_font_file([name])
            if path is None:
                continue
            try:
                found.append((path, pymupdf.Font(fontfile=str(path))))
            except Exception:  # noqa: BLE001 - unreadable font file
                continue
        _rtl_fonts = found
    return _rtl_fonts


class _RtlText:
    """Right-aligned, ``dir=rtl`` paragraphs laid out by MuPDF's HTML engine (shaping and bidi)."""

    MEASURE = 14400.0

    def __init__(self) -> None:
        self._cache: dict[tuple[str, float, float, bool], float] = {}

    @staticmethod
    def _font_for(text: str) -> Path | None:
        need = {ord(ch) for ch in text if not ch.isspace()}
        for path, font in _rtl_font_candidates():
            if all(font.has_glyph(c) for c in need):
                return path
        return None

    def _html(self, text: str, size: float, bold: bool, color: tuple) -> tuple[str, str, pymupdf.Archive | None]:
        body = html.escape(text.replace("\r\n", "\n").replace("\r", "\n")).replace("\n", "<br>")
        hexcolor = "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02x}" for c in color)
        path = self._font_for(text)
        archive = None
        family = "sans-serif"  # MuPDF's bundled Noto fonts
        face = ""
        if path is not None:
            archive = pymupdf.Archive(str(path.parent))
            bold_name = _RTL_BOLD.get(path.name) if bold else None
            src = bold_name if bold_name and (path.parent / bold_name).is_file() else path.name
            face = f"@font-face {{font-family: folio-rtl; src: url('{src}');}} "
            family = "folio-rtl, sans-serif"
        weight = "font-weight: bold;" if bold else ""
        css = (
            f"{face}* {{font-family: {family}; font-size: {size:.2f}pt; line-height: 1.25; color: {hexcolor}; "
            f"margin: 0; padding: 0; {weight}}}"
        )
        # MuPDF drops the alignment of any element carrying dir=rtl; its bidi algorithm orders the
        # runs right-to-left anyway (base direction from the first strong character).
        return f'<div align="right">{body}</div>', css, archive

    def height(self, text: str, width: float, size: float, bold: bool = False) -> float:
        key = (text, round(width, 2), size, bold)
        if key not in self._cache:
            markup, css, archive = self._html(text, size, bold, (0, 0, 0))
            scratch = pymupdf.open()
            try:
                page = scratch.new_page(width=width + 20, height=self.MEASURE)
                box = pymupdf.Rect(0, 0, width, self.MEASURE)
                spare, _ = page.insert_htmlbox(box, markup, css=css, archive=archive)
            finally:
                scratch.close()
            self._cache[key] = self.MEASURE - spare if spare >= 0 else self.MEASURE
        return self._cache[key]

    def write(self, page: pymupdf.Page, rect: pymupdf.Rect, text: str, size: float, bold: bool, color: tuple) -> None:
        markup, css, archive = self._html(text, size, bold, color)
        page.insert_htmlbox(rect, markup, css=css, archive=archive, scale_low=0)


_rtl = _RtlText()

# one block entry: (lines, bold, indent, rtl) - ``rtl`` is (text, width) for a paragraph that is laid
# out right-to-left with the HTML engine; ``lines`` then only reserve its height.
_BlockEntry = tuple[list[str], bool, float, tuple[str, float] | None]


def _para(w: _Writer, text: str, width: float, size: float, bold: bool = False, indent: float = 0) -> _BlockEntry:
    if has_rtl(text):
        h = _rtl.height(text, width, size, bold)
        n = max(1, math.ceil(h / (size * 1.25) - 0.01))
        return ([""] * n, bold, indent, (text, width))
    return (w.wrap(text, width, bold=bold), bold, indent, None)


def _sort_key(sort: str):
    def key(it: dict):
        r = it.get("rect") or [0, 0, 0, 0]
        pos = (it["page"], round(r[1], 1), r[0])
        if sort == "author":
            return ((it["author"] or "").lower(), pos)
        if sort == "date":
            return (it["modified"] or it["created"] or "", pos)
        if sort == "type":
            return (it["type"], pos)
        return pos

    return key


def _block_lines(w: _Writer, it: dict, no: int, inc: IncludeOpts, width: float) -> list[_BlockEntry]:
    """Lines of one numbered comment: (lines, bold, indent, rtl).

    Paragraphs containing Arabic or Hebrew are laid out right-to-left and right-aligned."""
    size = w.size
    head = [f"{no}."]
    if inc.type:
        head.append(TYPE_LABELS.get(it["type"], it["type"]))
    meta = []
    if inc.author and it["author"]:
        meta.append(it["author"])
    if inc.date and (it["modified"] or it["created"]):
        meta.append((it["modified"] or it["created"])[:16].replace("T", " "))
    if inc.page:
        meta.append(f"Page {it['page']}")
    if inc.state and (it["state"]["review"] != "None" or it["state"]["marked"]):
        st = it["state"]["review"] if it["state"]["review"] != "None" else ""
        meta.append("Status: " + ", ".join(x for x in (st, "Marked" if it["state"]["marked"] else "") if x))
    title = " ".join(head) + (" - " + " | ".join(meta) if meta else "")
    out: list[_BlockEntry] = [_para(w, title, width, size, bold=True)]
    if it.get("quoted_text"):
        out.append(_para(w, f'"{it["quoted_text"]}"', width, size))
    if it["contents"]:
        out.append(_para(w, it["contents"], width, size))
    if inc.replies:
        def walk(r: dict, depth: int) -> None:
            ind = 12.0 * depth
            when = (r["modified"] or r["created"] or "")[:16].replace("T", " ") if inc.date else ""
            hdr = (f"Reply from {r['author']}" if inc.author and r["author"] else "Reply") + (
                f" ({when})" if when else "")
            if inc.state and r["state"]["review"] != "None":
                hdr += f" - {r['state']['review']}"
            out.append(_para(w, hdr, width - ind, size, bold=True, indent=ind))
            if r["contents"]:
                out.append(_para(w, r["contents"], width - ind, size, indent=ind))
            for rr in r["replies"]:
                walk(rr, depth + 1)

        for r in it["replies"]:
            walk(r, 1)
    return out


def _block_height(block: list[_BlockEntry], size: float) -> float:
    return sum(len(lines) for lines, _b, _i, _r in block) * size * 1.25 + size * 0.6


def _draw_block(w: _Writer, page: pymupdf.Page, x: float, y: float, block: list[_BlockEntry], size: float) -> float:
    for lines, bold, ind, rtl in block:
        color = (0.1, 0.1, 0.1) if bold else (0.2, 0.2, 0.2)
        if rtl is not None:
            text, width = rtl
            height = len(lines) * size * 1.25
            box = pymupdf.Rect(x + ind, y, x + ind + width, y + height + size * 0.5)
            _rtl.write(page, box, text, size, bold, color)
            y += height
            continue
        y = w.draw(page, x + ind, y, lines, size=size, bold=bold, color=color)
    return y + size * 0.6


def _marker(page: pymupdf.Page, p: pymupdf.Point, no: int, color) -> None:
    r = 6.5 if no < 100 else 8.5
    page.draw_circle(p, r, color=(0.2, 0.2, 0.2), fill=color or (1, 0.85, 0.2), width=0.6)
    label = str(no)
    fs = 7.0
    tl = pymupdf.get_text_length(label, fontname="hebo", fontsize=fs)
    page.insert_text((p.x - tl / 2, p.y + fs * 0.35), label, fontsize=fs, fontname="hebo", color=(0, 0, 0))


def _anchor(page: pymupdf.Page, it: dict, place: pymupdf.Rect) -> pymupdf.Point:
    r = it.get("rect") or [0, 0, 0, 0]
    w, h = page.rect.width, page.rect.height
    s = min(place.width / w, place.height / h)
    ox = place.x0 + (place.width - w * s) / 2
    oy = place.y0 + (place.height - h * s) / 2
    x = ox + max(0, min(w, r[0])) * s
    y = oy + max(0, min(h, r[1])) * s
    return pymupdf.Point(x, y)


def _fitted(page: pymupdf.Page, place: pymupdf.Rect) -> pymupdf.Rect:
    w, h = page.rect.width, page.rect.height
    s = min(place.width / w, place.height / h)
    ox = place.x0 + (place.width - w * s) / 2
    oy = place.y0 + (place.height - h * s) / 2
    return pymupdf.Rect(ox, oy, ox + w * s, oy + h * s)


PAPERS = {"A4": (595.0, 842.0), "Letter": (612.0, 792.0)}


def _color_of(it: dict) -> tuple[float, float, float]:
    try:
        return hex_to_rgb(it.get("color")) or (1, 0.85, 0.2)
    except ValueError:
        return (1, 0.85, 0.2)


def _ink(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    """A darker shade for connector lines, so pale comment colours (yellow) stay visible on white."""
    lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    if lum <= 0.6:
        return rgb
    k = 0.6 / lum
    return (rgb[0] * k, rgb[1] * k, rgb[2] * k)


def build_summary(doc: pymupdf.Document, name: str, req: SummaryRequest) -> pymupdf.Document:
    """Render Acrobat's "Create Comment Summary" layouts with PyMuPDF (pages are embedded as XObjects)."""
    inc = req.inc()
    threads = build_threads(doc, Filters(author=req.author, type=req.type, state=req.state, page=req.pages))
    roots = sorted(threads["comments"], key=_sort_key(req.sort))
    numbered = list(enumerate(roots, start=1))
    parts: list[str] = []

    def collect(r: dict) -> None:  # every string the summary will draw, replies included
        parts.extend(str(r.get(k) or "") for k in ("contents", "author", "quoted_text"))
        for rr in r.get("replies") or []:
            collect(rr)

    for r in roots:
        collect(r)
    sample = " ".join(parts)
    size = req.font_size
    w = _Writer(sample + name, size)
    pw, ph = PAPERS[req.paper]
    landscape = req.layout in ("document-and-comments-with-connectors", "side-by-side")
    cw, ch = (ph, pw) if landscape else (pw, ph)
    margin = 36.0
    out = pymupdf.open()
    # A copy with annotations baked into the page content so the embedded pages show the comments.
    baked = pymupdf.open()
    baked.insert_pdf(doc)
    try:
        for bp in baked:  # show_pdf_page draws unrotated content: make rotation part of the content first
            if bp.rotation:
                bp.remove_rotation()
        baked.bake(annots=True, widgets=True)
    except Exception:  # noqa: BLE001 - older MuPDF: pages without annotation appearances
        pass

    # cover page
    cover = out.new_page(width=cw, height=ch)
    y = w.draw(cover, margin, margin, w.wrap("Summary of Comments", cw - 2 * margin, 18, True), 18, True)
    y = w.draw(cover, margin, y + 4, w.wrap(name, cw - 2 * margin, 11), 11, color=(0.3, 0.3, 0.3))
    t = threads["totals"]
    facts = [f"Generated {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
             f"{t['comments']} comment(s), {t['replies']} repl(ies) on {doc.page_count} page(s)"]
    if t["by_type"]:
        facts.append("By type: " + ", ".join(f"{TYPE_LABELS.get(k, k)} {v}" for k, v in sorted(t["by_type"].items())))
    if t["by_author"]:
        facts.append("By author: " + ", ".join(f"{k} {v}" for k, v in sorted(t["by_author"].items())))
    if t["by_state"]:
        facts.append("By status: " + ", ".join(f"{k} {v}" for k, v in sorted(t["by_state"].items())))
    for line in facts:
        y = w.draw(cover, margin, y + 6, w.wrap(line, cw - 2 * margin, 10), 10)

    if req.layout == "comments-only":
        page = cover
        y += 18
        last_page_header = None
        for no, it in numbered:
            block = _block_lines(w, it, no, inc, cw - 2 * margin)
            hgt = _block_height(block, size)
            header = req.sort == "page" and it["page"] != last_page_header
            need = hgt + (size * 2.2 if header else 0)
            if y + need > ch - margin:
                page = out.new_page(width=cw, height=ch)
                y = margin
            if header:
                y = w.draw(page, margin, y + 4, [f"Page {it['page']}"], size + 2, True, (0.15, 0.3, 0.6))
                page.draw_line((margin, y + 1), (cw - margin, y + 1), color=(0.75, 0.8, 0.9), width=0.6)
                y += 4
                last_page_header = it["page"]
            y = _draw_block(w, page, margin, y, block, size)
        if not numbered:
            w.draw(page, margin, y, ["This document has no comments."], size + 1)
        baked.close()
        _subset(out)
        return out

    by_page: dict[int, list[tuple[int, dict]]] = {}
    for no, it in numbered:
        by_page.setdefault(it["page"] - 1, []).append((no, it))
    for pno in range(doc.page_count):
        items = by_page.get(pno, [])
        if not items and not req.include_empty_pages:
            continue
        src_page = doc[pno]
        if req.layout == "pages-with-sequence-numbers":
            sw, sh = src_page.rect.width, src_page.rect.height
            pg = out.new_page(width=sw, height=sh)
            pg.show_pdf_page(pg.rect, baked, pno)
            for no, it in items:
                _marker(pg, _anchor(src_page, it, pg.rect), no, _color_of(it))
            if not items:
                continue
            lst = out.new_page(width=cw, height=ch)
            yy = w.draw(lst, margin, margin, [f"Page {pno + 1}"], size + 3, True, (0.15, 0.3, 0.6))
            yy += 6
            for no, it in items:
                block = _block_lines(w, it, no, inc, cw - 2 * margin)
                if yy + _block_height(block, size) > ch - margin:
                    lst = out.new_page(width=cw, height=ch)
                    yy = margin
                yy = _draw_block(w, lst, margin, yy, block, size)
            continue
        # side-by-side / connectors: page image on the left, comments on the right
        left = pymupdf.Rect(margin, margin + 16, cw * 0.55 - 8, ch - margin)
        col_x = cw * 0.58
        col_w = cw - margin - col_x
        chunks: list[list[tuple[int, dict, list]]] = [[]]
        yy = margin + 16
        for no, it in items:
            block = _block_lines(w, it, no, inc, col_w - 16)
            hgt = _block_height(block, size)
            if chunks[-1] and yy + hgt > ch - margin:
                chunks.append([])
                yy = margin + 16
            chunks[-1].append((no, it, block))
            yy += hgt
        for ci, chunk in enumerate(chunks):
            pg = out.new_page(width=cw, height=ch)
            title = f"Page {pno + 1}" + (f" (continued {ci + 1}/{len(chunks)})" if len(chunks) > 1 else "")
            w.draw(pg, margin, margin - 4, [title], size + 2, True, (0.15, 0.3, 0.6))
            pg.show_pdf_page(left, baked, pno)
            pg.draw_rect(_fitted(src_page, left), color=(0.7, 0.7, 0.7), width=0.5)
            if not chunk:
                w.draw(pg, col_x, margin + 16, ["No comments on this page."], size, color=(0.45, 0.45, 0.45))
            yy = margin + 16
            for no, it, block in chunk:
                anchor = _anchor(src_page, it, left)
                col = _color_of(it)
                if req.layout == "document-and-comments-with-connectors":
                    pg.draw_line(anchor, (col_x - 4, yy + size * 0.6), color=_ink(col), width=0.7)
                    pg.draw_circle((col_x - 4, yy + size * 0.6), 1.5, color=_ink(col), fill=_ink(col))
                _marker(pg, anchor, no, col)
                pg.draw_rect(pymupdf.Rect(col_x, yy, col_x + 3, yy + _block_height(block, size) - size * 0.6),
                             color=None, fill=col, width=0)
                yy = _draw_block(w, pg, col_x + 8, yy, block, size)
    baked.close()
    _subset(out)
    return out


def _subset(doc: pymupdf.Document) -> None:
    try:
        doc.subset_fonts()
    except Exception:  # noqa: BLE001 - subsetting is an optimisation only
        pass


def _summary_rows(roots: list[dict]) -> list[dict]:
    rows: list[dict] = []

    def walk(it: dict, parent: int | None) -> None:
        rows.append({
            "No": len(rows) + 1,
            "Page": it["page"],
            "Type": TYPE_LABELS.get(it["type"], it["type"]),
            "Subtype": it["subtype"],
            "Author": it["author"],
            "Subject": it["subject"],
            "Created": it["created"] or "",
            "Modified": it["modified"] or "",
            "Status": it["state"]["review"],
            "Marked": "yes" if it["state"]["marked"] else "",
            "Contents": it["contents"],
            "Quoted text": it.get("quoted_text", ""),
            "Reply to": parent or "",
            "Xref": it["xref"],
        })
        me = len(rows)
        for r in it["replies"]:
            walk(r, me)

    for r in roots:
        walk(r, None)
    return rows


@router.post("/summary", response_model=ToolResult)
def summary(req: SummaryRequest):
    name = _src_name(req.file_id)
    doc = open_pdf(req.file_id, req.password)
    try:
        if req.format in ("csv", "xlsx"):
            threads = build_threads(doc, Filters(author=req.author, type=req.type, state=req.state, page=req.pages))
            roots = sorted(threads["comments"], key=_sort_key(req.sort))
            rows = _summary_rows(roots)
            cols = list(rows[0].keys()) if rows else ["No", "Page", "Type", "Author", "Contents"]
            if req.format == "csv":
                buf = io.StringIO()
                wr = csv.DictWriter(buf, fieldnames=cols)
                wr.writeheader()
                wr.writerows(rows)
                out = store.save_bytes(("﻿" + buf.getvalue()).encode("utf-8"),
                                       with_suffix(name, "-comments", ".csv"), "text/csv")
            else:
                from openpyxl import Workbook
                from openpyxl.styles import Alignment, Font

                wb = Workbook()
                ws = wb.active
                ws.title = "Comments"
                ws.append(cols)
                for c in ws[1]:
                    c.font = Font(bold=True)
                for r in rows:
                    ws.append([r.get(c, "") for c in cols])
                widths = {"Contents": 60, "Quoted text": 40, "Subject": 20, "Author": 18, "Type": 16}
                for i, c in enumerate(cols, start=1):
                    ws.column_dimensions[ws.cell(1, i).column_letter].width = widths.get(c, 12)
                for row in ws.iter_rows(min_row=2):
                    for c in row:
                        c.alignment = Alignment(wrap_text=True, vertical="top")
                ws.freeze_panes = "A2"
                buf2 = io.BytesIO()
                wb.save(buf2)
                out = store.save_bytes(buf2.getvalue(), with_suffix(name, "-comments", ".xlsx"),
                                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            return ToolResult(outputs=[file_out(out)], data={"format": req.format, "rows": len(rows),
                                                             "comments": threads["totals"]["comments"]})
        summary_doc = build_summary(doc, name, req)
    finally:
        doc.close()
    try:
        file_id, path = store.output_path(with_suffix(name, "-comment-summary"))
        summary_doc.save(path, garbage=3, deflate=True)
        sf = store.register_output(file_id, path, "application/pdf")
        pc = summary_doc.page_count
    finally:
        summary_doc.close()
    return ToolResult(outputs=[file_out(sf, pc)], data={"layout": req.layout, "pages": pc})


__all__ = ["router", "build_threads", "parse_pdf_date"]
