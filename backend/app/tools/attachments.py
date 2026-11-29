"""Attachments: list, add, remove, replace, update and extract embedded files; attach files to pages.

A PDF can carry files in two places:

* **Document-level embedded files** live in the catalog's ``/Names/EmbeddedFiles`` name tree. Each
  entry is a ``/Filespec`` dictionary (``/F``, ``/UF``, ``/Desc``, ``/AFRelationship``) whose
  ``/EF/F`` points at an ``/EmbeddedFile`` stream (``/Subtype`` = MIME type, ``/Params`` with
  ``/Size``, ``/CreationDate``, ``/ModDate``, ``/CheckSum``). This is what Acrobat's Attachments
  panel shows. We write these with pikepdf so the whole dictionary is spec-complete and the rest
  of the document is copied through byte-for-byte by qpdf.
* **File-attachment annotations** are ``/Annot`` objects of ``/Subtype /FileAttachment`` on a page:
  a small icon (PushPin, Paperclip, Graph, Tag) with its own ``/FS`` filespec, author and note.
  PyMuPDF handles those.

``/api/review/extract-attachments`` (review.py) already dumps everything at once; this module adds
the fine-grained management around it.
"""

from __future__ import annotations

import hashlib
import math
import mimetypes
import re
import zlib
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import pikepdf
import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from ..auth import Principal, get_principal
from ..config import settings
from ..pdfutil import file_out, open_pdf, require_pdf, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import store

try:  # libmagic is optional (python-magic / python-magic-bin); mimetypes is the fallback
    import magic as _magic
except Exception:  # noqa: BLE001
    _magic = None

router = APIRouter(prefix="/api/attachments", tags=["attachments"])

# ---- plan metadata (merged into app.plans by routers.register_all) --------------------------

TOOL_TIERS: dict[str, str] = {
    "list-attachments": "free",
    "attach-files": "plus",
    "remove-attachments": "plus",
    "replace-attachment": "plus",
    "update-attachment": "plus",
    "attach-to-page": "plus",
    "remove-file-annotations": "plus",
    "extract-attachment": "plus",
}
TOOL_LABELS: dict[str, str] = {
    "list-attachments": "Attachments panel",
    "attach-files": "Attaching files",
    "remove-attachments": "Removing attachments",
    "replace-attachment": "Replacing attachments",
    "update-attachment": "Renaming attachments",
    "attach-to-page": "Attaching a file to a page",
    "remove-file-annotations": "Removing file annotations",
    "extract-attachment": "Extracting an attachment",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/attachments/list"): "list-attachments",
    ("POST", "/api/attachments/add"): "attach-files",
    ("POST", "/api/attachments/remove"): "remove-attachments",
    ("POST", "/api/attachments/replace"): "replace-attachment",
    ("POST", "/api/attachments/update"): "update-attachment",
    ("POST", "/api/attachments/annotate"): "attach-to-page",
    ("POST", "/api/attachments/annotations/remove"): "remove-file-annotations",
    ("POST", "/api/attachments/extract-one"): "extract-attachment",
}
MULTI_INPUT_TOOLS: set[str] = {"attach-files"}
NON_TASK_TOOLS: set[str] = {"list-attachments"}
FEATURES: dict[str, list[str]] = {
    "plus": ["Attach files to a PDF or to a page, rename, replace and extract attachments"],
}

ICONS = ("PushPin", "Paperclip", "Graph", "Tag")
Icon = Literal["PushPin", "Paperclip", "Graph", "Tag"]
Relationship = Literal["Supplement", "Source", "Data", "Alternative", "Unspecified"]

MAX_COORD = 14400.0  # PDF user-space limit (200 in at 72 pt/in)

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_PDF_DATE = re.compile(r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?(?:([+\-Z])(\d{2})?'?(\d{2})?'?)?")


# ---- helpers -------------------------------------------------------------------------------


def safe_name(name: str | None, default: str = "attachment") -> str:
    """Strip path components and control characters from a user-supplied attachment name.

    Unicode is kept (it goes into ``/UF``); only separators and control bytes are dangerous
    because viewers use the name when the user saves the attachment to disk.
    """
    s = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    s = _CONTROL.sub("", s).strip(" .")
    if len(s) > 200:
        stem, ext = Path(s).stem, Path(s).suffix
        s = stem[: 200 - len(ext)] + ext
    return s or default


# Windows' mimetypes consults the registry, which maps e.g. ``.csv`` to Excel; pin the common text types.
_MIME_OVERRIDES = {
    ".csv": "text/csv",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".json": "application/json",
    ".xml": "application/xml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
    ".xfdf": "application/vnd.adobe.xfdf",
    ".fdf": "application/vnd.fdf",
}


def guess_mime(data: bytes, name: str, declared: str | None = None) -> str:
    """MIME type for an attachment: by extension first, then libmagic, then what the uploader said."""
    guess = _MIME_OVERRIDES.get(Path(name).suffix.lower()) or mimetypes.guess_type(name)[0]
    if guess:
        return guess
    if _magic is not None:
        try:
            m = _magic.from_buffer(data[:8192], mime=True)
            if m and m != "application/octet-stream":
                return m
        except Exception:  # noqa: BLE001 - libmagic failures must not block attaching
            pass
    if declared and declared != "application/octet-stream":
        return declared
    return "application/octet-stream"


def pdf_date_iso(value: Any) -> str | None:
    """``D:20240131120000+01'00'`` -> ``2024-01-31T12:00:00+01:00`` (None when absent/garbage)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    s = str(value).strip()
    if not s:
        return None
    m = _PDF_DATE.match(s)
    if not m:
        return s
    y, mo, d, h, mi, sec, sign, oh, om = m.groups()
    try:
        tz = UTC
        if sign in ("+", "-"):
            off = timedelta(hours=int(oh or 0), minutes=int(om or 0))
            tz = timezone(-off if sign == "-" else off)
        dt = datetime(int(y), int(mo or 1), int(d or 1), int(h or 0), int(mi or 0), int(sec or 0), tzinfo=tz)
    except ValueError:
        return s
    return dt.isoformat()


def pdf_date_now() -> str:
    """Current time as a PDF date string (``D:YYYYMMDDHHmmSS+HH'mm'``)."""
    now = datetime.now().astimezone()
    off = now.utcoffset() or timedelta()
    sign = "-" if off < timedelta() else "+"
    off = abs(off)
    return now.strftime("D:%Y%m%d%H%M%S") + f"{sign}{off.seconds // 3600:02d}'{(off.seconds // 60) % 60:02d}'"


def open_pike(file_id: str, password: str | None) -> pikepdf.Pdf:
    """Open a stored PDF with pikepdf (qpdf), handling encryption like :func:`pdfutil.open_pdf`."""
    sf = require_pdf(file_id)
    try:
        return pikepdf.open(sf.fs_path, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except pikepdf.PdfError as e:
        raise HTTPException(status_code=400, detail=f"Could not open {sf.name}: {e}") from e


def save_pike(pdf: pikepdf.Pdf, name: str):
    """Save a pikepdf document into the store (object streams on, content untouched).

    ``encryption=True`` makes qpdf copy the source's encryption dictionary, so a PDF opened with
    its user password stays protected with the same passwords and permissions.
    """
    file_id, path = store.output_path(name)
    pdf.save(path, object_stream_mode=pikepdf.ObjectStreamMode.generate, encryption=bool(pdf.is_encrypted))
    return store.register_output(file_id, path, "application/pdf")


def save_mupdf(doc: pymupdf.Document, name: str):
    """Save a PyMuPDF document, keeping its encryption (same passwords and permissions) if it had any."""
    if doc.is_encrypted or doc.metadata.get("encryption"):
        return save_doc(doc, name, encryption=pymupdf.PDF_ENCRYPT_KEEP)
    return save_doc(doc, name)


def payload_cap() -> int:
    """Largest decoded payload we read back out of a PDF.

    A tiny Flate stream can inflate to gigabytes (a "zip bomb"), so payloads are decoded
    incrementally and abandoned past this cap.
    """
    return max(settings.max_upload_bytes, 1)


class PayloadTooLarge(Exception):
    pass


def read_payload(af: pikepdf.AttachedFile, cap: int | None = None) -> bytes:
    """Decode an /EmbeddedFile stream, refusing to inflate more than ``cap`` bytes.

    Unfiltered and plain ``/FlateDecode`` streams (virtually every attachment) are decoded here
    chunk by chunk; anything else goes through qpdf, whose other filters have bounded expansion.
    """
    cap = payload_cap() if cap is None else cap
    obj = af.obj
    filt = obj.get("/Filter")
    if isinstance(filt, pikepdf.Array) and len(filt) == 1:
        filt = filt[0]
    if filt is None or (filt == pikepdf.Name.FlateDecode and obj.get("/DecodeParms") is None):
        raw = obj.read_raw_bytes()
        if filt is None:
            if len(raw) > cap:
                raise PayloadTooLarge
            return raw
        d = zlib.decompressobj()
        out = bytearray()
        buf = raw
        while buf:
            out += d.decompress(buf, cap + 1 - len(out))
            if len(out) > cap:
                raise PayloadTooLarge
            buf = d.unconsumed_tail
            if d.eof:
                break
        return bytes(out)
    data = af.read_bytes()
    if len(data) > cap:
        raise PayloadTooLarge
    return data


# Types a browser would execute or render as a document if served inline; extracted payloads
# with these (stored, attacker-controlled) types are served as opaque bytes instead.
_ACTIVE_MIME = {
    "text/html",
    "application/xhtml+xml",
    "image/svg+xml",
    "text/xml",
    "application/xml",
    "text/javascript",
    "application/javascript",
    "application/x-javascript",
    "text/ecmascript",
    "application/ecmascript",
    "multipart/x-mixed-replace",
}
_MIME_TOKEN = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}$")


# Extensions that run code or render active content when opened. The viewer asks before
# opening one (its attachmentTrust preference starts with exactly this list set to "ask").
RISKY_EXTENSIONS = frozenset(
    {
        ".exe",
        ".js",
        ".vbs",
        ".bat",
        ".cmd",
        ".ps1",
        ".html",
        ".hta",
        ".svg",
        ".lnk",
        ".scr",
        ".jar",
        ".msi",
        ".htm",
        ".xhtml",
        ".com",
        ".pif",
        ".wsf",
        ".vbe",
        ".jse",
        ".reg",
        ".dll",
        ".app",
        ".sh",
        ".py",
        ".docm",
        ".xlsm",
        ".pptm",
        ".iso",
        ".dmg",
    }
)


def is_risky(name: str | None, mime: str | None = None) -> bool:
    """True when an attachment could execute code or script if the reader opened it."""
    ext = Path(name or "").suffix.lower()
    if ext in RISKY_EXTENSIONS:
        return True
    m = (mime or "").split(";", 1)[0].strip().lower()
    return m in _ACTIVE_MIME or m in {
        "application/x-msdownload",
        "application/x-msdos-program",
        "application/x-ms-installer",
        "application/java-archive",
        "application/x-sh",
    }


def safe_mime(mime: str) -> str:
    """Content type for an extracted payload: well-formed, and never one that runs script inline."""
    m = (mime or "").split(";", 1)[0].strip().lower()
    if not _MIME_TOKEN.match(m) or m in _ACTIVE_MIME:
        return "application/octet-stream"
    return m


def attachment_limit(principal: Principal) -> int:
    """Largest file (bytes) this caller may embed: the plan's per-file cap, never above the server cap."""
    cap = settings.max_upload_bytes
    if settings.billing_enabled:
        from .. import plans

        cap = min(cap, plans.limits_for(principal.tier)["max_file_mb"] * 1024 * 1024)
    return cap


def load_attachment(file_id: str, limit: int, host_id: str | None = None) -> tuple[bytes, str, str]:
    """Read an uploaded file to embed. Returns (bytes, safe filename, mime)."""
    if host_id and file_id == host_id:
        raise HTTPException(status_code=400, detail="A PDF cannot be attached to itself")
    sf = store.get(file_id)
    if sf.size > limit:
        mb = limit / (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail={
                "code": "file_too_large",
                "max_mb": int(mb),
                "message": f"{sf.name} is too large to attach: your plan allows files up to {mb:.0f} MB.",
            },
        )
    if sf.size == 0:
        raise HTTPException(status_code=400, detail=f"{sf.name} is empty")
    data = sf.fs_path.read_bytes()
    name = safe_name(sf.name)
    return data, name, guess_mime(data, name, sf.content_type)


def _spec_xref(spec: pikepdf.AttachedFileSpec) -> int | None:
    try:
        if spec.obj.is_indirect:
            return spec.obj.objgen[0]
        return spec.get_file().obj.objgen[0]
    except Exception:  # noqa: BLE001
        return None


def _raw_date(af: pikepdf.AttachedFile, key: str) -> str:
    """The stored ``/Params/<key>`` PDF date string (pikepdf's properties parse it into a datetime)."""
    try:
        params = af.obj.get("/Params")
        return str(params.get(key, "")) if params is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _str(v: Any) -> str:
    try:
        return str(v) if v is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def embedded_entry(name: str, spec: pikepdf.AttachedFileSpec, with_checksum: bool = True) -> dict[str, Any]:
    """One row of the Attachments panel for a document-level embedded file."""
    row: dict[str, Any] = {
        "name": name,
        "filename": _str(spec.filename) or name,
        "description": _str(spec.description),
        "size": None,
        "mime": "",
        "created": None,
        "modified": None,
        "checksum": None,
        "relationship": _str(spec.relationship).lstrip("/") or None,
        "xref": _spec_xref(spec),
        "risky": is_risky(_str(spec.filename) or name),
    }
    try:
        af = spec.get_file()
    except Exception:  # noqa: BLE001 - a Filespec with no /EF is legal but has no payload
        return row
    row["mime"] = _str(af.mime_type)
    row["risky"] = is_risky(row["filename"], row["mime"])
    row["created"] = pdf_date_iso(_raw_date(af, "/CreationDate") or None)
    row["modified"] = pdf_date_iso(_raw_date(af, "/ModDate") or None)
    try:
        data = read_payload(af)
        row["size"] = len(data)
        if with_checksum:
            row["checksum"] = hashlib.sha256(data).hexdigest()
    except PayloadTooLarge:
        row["too_large"] = True
        try:
            row["size"] = int(af.size)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001 - damaged stream: fall back to the declared size
        try:
            row["size"] = int(af.size)
        except Exception:  # noqa: BLE001
            pass
    return row


def _rect_list(r: pymupdf.Rect) -> list[float]:
    return [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)]


def annotation_entry(page: pymupdf.Page, annot: pymupdf.Annot) -> dict[str, Any]:
    """One row for a /FileAttachment annotation.

    ``rect`` is where the icon appears on screen (top-left origin, page rotation applied), the same
    space the annotate endpoint takes; ``pdf_rect`` is the unrotated rectangle stored in the PDF.
    """
    info = annot.info
    try:
        finfo = annot.file_info
    except Exception:  # noqa: BLE001
        finfo = {}
    r = annot.rect
    return {
        "xref": annot.xref,
        "page": page.number + 1,
        "rect": _rect_list((r * page.rotation_matrix).normalize()),
        "pdf_rect": _rect_list(r),
        "icon": info.get("name") or "",
        "name": finfo.get("filename") or "",
        "description": finfo.get("description") or "",
        "size": finfo.get("size"),
        "author": info.get("title") or "",
        "contents": info.get("content") or "",
        "created": pdf_date_iso(info.get("creationDate") or None),
        "modified": pdf_date_iso(info.get("modDate") or None),
        "risky": is_risky(finfo.get("filename") or ""),
    }


def list_embedded(pdf: pikepdf.Pdf, with_checksum: bool = True) -> list[dict[str, Any]]:
    return [embedded_entry(name, spec, with_checksum) for name, spec in pdf.attachments.items()]


def list_annotations(doc: pymupdf.Document) -> list[dict[str, Any]]:
    rows = []
    for page in doc:
        for a in page.annots(types=[pymupdf.PDF_ANNOT_FILE_ATTACHMENT]):
            rows.append(annotation_entry(page, a))
    return rows


def listing(file_id: str, password: str | None) -> dict[str, Any]:
    sf = require_pdf(file_id)
    pdf = open_pike(file_id, password)
    try:
        embedded = list_embedded(pdf)
    finally:
        pdf.close()
    doc = open_pdf(file_id, password)
    try:
        annots = list_annotations(doc)
        page_count = doc.page_count
    finally:
        doc.close()
    return {
        "file": sf.name,
        "page_count": page_count,
        "count": len(embedded) + len(annots),
        "risky_count": sum(1 for r in embedded if r.get("risky")) + sum(1 for r in annots if r.get("risky")),
        "embedded": embedded,
        "annotations": annots,
    }


def _names_list(v: list[str] | str | None) -> list[str]:
    """Attachment names: a list, or a string with one name per line (commas also separate)."""
    if v is None:
        return []
    if isinstance(v, str):
        return [s.strip() for s in re.split(r"[\r\n,]", v) if s.strip()]
    return [s for s in (x.strip() for x in v) if s]


def _descriptions_list(v: list[str] | str | None) -> list[str]:
    """Per-attachment descriptions, positionally: one per line, commas kept, blank lines kept.

    A blank line means "no description for this attachment" and must not shift the later ones.
    """
    if v is None:
        return []
    items = v.splitlines() if isinstance(v, str) else list(v)
    return [s.strip() for s in items]


def _require_embedded(pdf: pikepdf.Pdf, name: str) -> pikepdf.AttachedFileSpec:
    spec = pdf.attachments.get(name)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"No attachment named {name!r}")
    return spec


# ---- requests --------------------------------------------------------------------------------


class _Base(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = None
    password: str | None = None

    def host(self) -> str:
        if self.file_id:
            return self.file_id
        if self.file_ids:
            return self.file_ids[0]
        raise HTTPException(status_code=400, detail="Provide file_id (the PDF)")


class ListRequest(_Base):
    pass


class AddRequest(_Base):
    attachment_file_ids: list[str] | None = None
    descriptions: list[str] | str | None = Field(default=None, description="One per attachment (list or one per line)")
    description: str | None = Field(default=None, description="Applied to every attachment when descriptions is empty")
    overwrite: bool = False
    relationship: Relationship = "Supplement"

    def split_inputs(self) -> tuple[str, list[str]]:
        """Generic ToolPage posts everything in ``file_ids``: the first PDF is the host, the rest attach."""
        ids = list(self.file_ids or [])
        host = self.file_id
        if host is None:
            for fid in ids:
                try:
                    require_pdf(fid)
                except HTTPException as e:
                    if e.status_code == 404:
                        raise
                    continue
                host = fid
                break
            if host is None:
                raise HTTPException(status_code=400, detail="Include the PDF to attach files to")
        attachments = [fid for fid in ids if fid != host] + list(self.attachment_file_ids or [])
        seen: set[str] = set()
        attachments = [a for a in attachments if not (a in seen or seen.add(a))]
        if not attachments:
            raise HTTPException(status_code=400, detail="Add at least one file to attach")
        return host, attachments


class RemoveRequest(_Base):
    names: list[str] | str


class ReplaceRequest(_Base):
    name: str
    attachment_file_id: str
    description: str | None = None
    keep_name: bool = Field(default=True, description="Keep the old attachment name; otherwise use the new file's name")


class UpdateRequest(_Base):
    name: str
    new_name: str | None = None
    description: str | None = None
    relationship: Relationship | None = None

    @field_validator("relationship", mode="before")
    @classmethod
    def _blank_is_keep(cls, v: Any) -> Any:
        """The generic form sends "" for "keep the current relationship"."""
        return None if v == "" else v


class AnnotateRequest(_Base):
    attachment_file_id: str
    page: int = Field(default=1, ge=1)
    x: float = Field(default=36.0, ge=-MAX_COORD, le=MAX_COORD, description="Left edge in points, as displayed")
    y: float = Field(default=36.0, ge=-MAX_COORD, le=MAX_COORD, description="Top edge in points, as displayed")
    size: float = Field(default=20.0, gt=0, le=200)
    rect: list[float] | None = Field(
        default=None, description="Explicit [x0, y0, x1, y1] as displayed (top-left origin); overrides x/y/size"
    )
    icon: Icon = "PushPin"
    author: str | None = None
    contents: str | None = None
    description: str | None = None


class AnnotRemoveRequest(_Base):
    xrefs: list[int] | None = None
    pages: str | None = Field(default=None, description="Remove every file annotation on these pages (e.g. 1-3)")
    all: bool = False


class ExtractOneRequest(_Base):
    name: str | None = None
    xref: int | None = None


# ---- endpoints -------------------------------------------------------------------------------


@router.get("/{file_id}")
def get_attachments(file_id: str, password: str | None = Query(default=None)):
    """Attachments panel: document-level embedded files plus file-attachment annotations."""
    return listing(file_id, password)


@router.post("/list", response_model=ToolResult)
def list_tool(req: ListRequest):
    """Same as the GET, shaped as a tool result so the generic tool page can show it."""
    data = listing(req.host(), req.password)
    warnings = [] if data["count"] else ["This PDF has no attachments"]
    return ToolResult(outputs=[], data=data, warnings=warnings)


@router.post("/add", response_model=ToolResult)
def add(req: AddRequest, principal: Principal = Depends(get_principal)):
    host, attach_ids = req.split_inputs()
    limit = attachment_limit(principal)
    descs = _descriptions_list(req.descriptions)
    pdf = open_pike(host, req.password)
    added: list[dict[str, Any]] = []
    warnings: list[str] = []
    try:
        existing = set(pdf.attachments.keys())
        now = pdf_date_now()
        for i, fid in enumerate(attach_ids):
            data, name, mime = load_attachment(fid, limit, host_id=host)
            desc = (descs[i] if i < len(descs) else "") or (req.description or "")
            if name in existing or name in {a["name"] for a in added}:
                if not req.overwrite:
                    raise HTTPException(
                        status_code=409,
                        detail=f"An attachment named {name!r} already exists. Enable overwrite to replace it.",
                    )
                warnings.append(f"Replaced existing attachment {name}")
            spec = pikepdf.AttachedFileSpec(
                pdf,
                data,
                description=desc,
                filename=name,
                mime_type=mime,
                creation_date=now,
                mod_date=now,
                relationship=pikepdf.Name("/" + req.relationship),
            )
            pdf.attachments[name] = spec
            added.append({"name": name, "size": len(data), "mime": mime, "description": desc})
        sf = save_pike(pdf, with_suffix(store.get(host).name, "-with-attachments"))
        total = len(pdf.attachments)
        pages = len(pdf.pages)
    finally:
        pdf.close()
    return ToolResult(
        outputs=[file_out(sf, pages)],
        data={"added": added, "attachment_count": total},
        warnings=warnings,
    )


@router.post("/remove", response_model=ToolResult)
def remove(req: RemoveRequest):
    names = _names_list(req.names)
    if not names:
        raise HTTPException(status_code=400, detail="Provide the attachment names to remove")
    host = req.host()
    pdf = open_pike(host, req.password)
    removed: list[str] = []
    try:
        for name in names:
            if name not in pdf.attachments:
                raise HTTPException(status_code=404, detail=f"No attachment named {name!r}")
        for name in names:
            del pdf.attachments[name]
            removed.append(name)
        sf = save_pike(pdf, with_suffix(store.get(host).name, "-attachments-removed"))
        total = len(pdf.attachments)
        pages = len(pdf.pages)
    finally:
        pdf.close()
    return ToolResult(outputs=[file_out(sf, pages)], data={"removed": removed, "attachment_count": total})


@router.post("/replace", response_model=ToolResult)
def replace(req: ReplaceRequest, principal: Principal = Depends(get_principal)):
    """Swap the payload of an existing attachment, keeping its name and description unless told otherwise."""
    host = req.host()
    data, new_name, mime = load_attachment(req.attachment_file_id, attachment_limit(principal), host_id=host)
    pdf = open_pike(host, req.password)
    try:
        old = _require_embedded(pdf, req.name)
        desc = req.description if req.description else _str(old.description)
        rel = old.relationship if old.relationship is not None else pikepdf.Name.Supplement
        try:
            created = _raw_date(old.get_file(), "/CreationDate")
        except Exception:  # noqa: BLE001 - no payload on the old spec
            created = ""
        name = req.name if req.keep_name else new_name
        if name != req.name and name in pdf.attachments:
            raise HTTPException(
                status_code=409,
                detail=f"An attachment named {name!r} already exists; remove it first or keep the current name",
            )
        spec = pikepdf.AttachedFileSpec(
            pdf,
            data,
            description=desc,
            filename=name,
            mime_type=mime,
            creation_date=created or pdf_date_now(),
            mod_date=pdf_date_now(),
            relationship=rel,
        )
        if name != req.name:
            del pdf.attachments[req.name]
        pdf.attachments[name] = spec
        sf = save_pike(pdf, with_suffix(store.get(host).name, "-attachment-replaced"))
        pages = len(pdf.pages)
    finally:
        pdf.close()
    return ToolResult(
        outputs=[file_out(sf, pages)],
        data={"name": name, "previous_name": req.name, "size": len(data), "mime": mime, "description": desc},
    )


@router.post("/update", response_model=ToolResult)
def update(req: UpdateRequest):
    """Rename an attachment and/or edit its description or relationship; the payload bytes are unchanged.

    Filespecs written by other producers are often direct objects inside the name-tree array, which
    pikepdf hands out by value, so the entry is rebuilt (same bytes, same creation date) under the
    new key with ``/F`` and ``/UF`` both updated - every viewer then shows the new name.
    """
    # Empty strings mean "keep" so the generic tool form can leave fields blank.
    if not req.new_name and not req.description and req.relationship is None:
        raise HTTPException(status_code=400, detail="Provide new_name, description or relationship")
    host = req.host()
    pdf = open_pike(host, req.password)
    try:
        old = _require_embedded(pdf, req.name)
        new_name = safe_name(req.new_name) if req.new_name else req.name
        if new_name != req.name and new_name in pdf.attachments:
            raise HTTPException(status_code=409, detail=f"An attachment named {new_name!r} already exists")
        try:
            af = old.get_file()
            data = read_payload(af)
        except PayloadTooLarge as e:
            raise HTTPException(status_code=413, detail=f"Attachment {req.name!r} is too large to rewrite") from e
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"Attachment {req.name!r} has no readable payload: {e}") from e
        mime = _str(af.mime_type) or guess_mime(data, new_name)
        desc = req.description if req.description else _str(old.description)
        if req.relationship is not None:
            rel = pikepdf.Name("/" + req.relationship)
        else:
            rel = old.relationship if old.relationship is not None else pikepdf.Name.Supplement
        spec = pikepdf.AttachedFileSpec(
            pdf,
            data,
            description=desc,
            filename=new_name,
            mime_type=mime,
            creation_date=_raw_date(af, "/CreationDate") or pdf_date_now(),
            mod_date=pdf_date_now(),
            relationship=rel,
        )
        del pdf.attachments[req.name]
        pdf.attachments[new_name] = spec
        sf = save_pike(pdf, with_suffix(store.get(host).name, "-attachment-updated"))
        row = embedded_entry(new_name, pdf.attachments[new_name], with_checksum=False)
        pages = len(pdf.pages)
    finally:
        pdf.close()
    return ToolResult(outputs=[file_out(sf, pages)], data={"previous_name": req.name, **row})


@router.post("/annotate", response_model=ToolResult)
def annotate(req: AnnotateRequest, principal: Principal = Depends(get_principal)):
    """Pin a file to a page as a /FileAttachment annotation (icon + popup note)."""
    host = req.host()
    data, name, mime = load_attachment(req.attachment_file_id, attachment_limit(principal), host_id=host)
    doc = open_pdf(host, req.password)
    try:
        if req.page > doc.page_count:
            raise HTTPException(status_code=404, detail=f"Page {req.page} does not exist ({doc.page_count} pages)")
        page = doc[req.page - 1]
        # Coordinates are given as the page is displayed (page.rect: CropBox with /Rotate applied).
        # Annotations are stored in unrotated page space, so map through the derotation matrix.
        if req.rect is not None:
            if len(req.rect) != 4:
                raise HTTPException(status_code=422, detail="rect must be [x0, y0, x1, y1]")
            if not all(math.isfinite(v) and abs(v) <= MAX_COORD for v in req.rect):
                raise HTTPException(status_code=422, detail=f"rect values must be finite and within {MAX_COORD:.0f} pt")
            visual = pymupdf.Rect(*req.rect).normalize()
            if visual.is_empty or visual.width < 1 or visual.height < 1:
                raise HTTPException(status_code=422, detail="rect is empty")
        else:
            visual = pymupdf.Rect(req.x, req.y, req.x + req.size, req.y + req.size)
        pr = page.rect
        if not pr.contains(visual):
            raise HTTPException(
                status_code=422,
                detail=f"The attachment icon must lie inside the page (0, 0, {pr.width:g}, {pr.height:g})",
            )
        rect = (visual * page.derotation_matrix).normalize()
        annot = page.add_file_annot(
            rect.top_left,
            data,
            name,
            ufilename=name,
            desc=req.description or "",
            icon=req.icon,
        )
        annot.set_rect(rect)
        info: dict[str, str] = {}
        if req.author:
            info["title"] = req.author[:200]
        if req.contents:
            info["content"] = req.contents[:5000]
        if info:
            annot.set_info(**info)
        annot.update()
        # Spec-complete filespec: relationship + MIME type on the embedded stream.
        doc.xref_set_key(annot.xref, "FS/AFRelationship", "/Supplement")
        ef = doc.xref_get_key(annot.xref, "FS/EF/F")
        if ef[0] == "xref":
            try:
                doc.xref_set_key(int(ef[1].split()[0]), "Subtype", "/" + mime.replace("/", "#2F"))
            except Exception:  # noqa: BLE001 - cosmetic; the file is still attached
                pass
        # xref_set_key reloads the page's annotation list; re-bind before reading it back.
        page = doc[req.page - 1]  # keep the page alive: Annot.rect holds only a weak reference to it
        annot = page.load_annot(annot.xref)
        row = annotation_entry(page, annot)
        sf = save_mupdf(doc, with_suffix(store.get(host).name, "-file-attached"))
        pages = doc.page_count
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(sf, pages)], data={**row, "mime": mime})


@router.post("/annotations/remove", response_model=ToolResult)
def remove_annotations(req: AnnotRemoveRequest):
    """Delete /FileAttachment annotations by xref, by page selection, or all of them."""
    if not req.xrefs and not req.pages and not req.all:
        raise HTTPException(status_code=400, detail="Provide xrefs, pages or all=true")
    host = req.host()
    doc = open_pdf(host, req.password)
    removed: list[dict[str, Any]] = []
    try:
        wanted = set(req.xrefs or [])
        if req.all:
            page_idx = set(range(doc.page_count))
        elif req.pages:
            try:
                page_idx = set(parse_page_spec(req.pages, doc.page_count))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e
        else:
            page_idx = set()
        for i, page in enumerate(doc):
            targets = [
                a.xref
                for a in page.annots(types=[pymupdf.PDF_ANNOT_FILE_ATTACHMENT])
                if i in page_idx or a.xref in wanted
            ]
            for xref in targets:
                a = page.load_annot(xref)
                removed.append({"xref": xref, "page": i + 1, "name": (a.file_info or {}).get("filename", "")})
                page.delete_annot(a)
                wanted.discard(xref)
        if wanted:
            raise HTTPException(status_code=404, detail=f"No file-attachment annotation with xref {sorted(wanted)}")
        if not removed:
            raise HTTPException(status_code=404, detail="No file-attachment annotations matched")
        sf = save_mupdf(doc, with_suffix(store.get(host).name, "-file-annotations-removed"))
        pages = doc.page_count
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(sf, pages)], data={"removed": removed, "count": len(removed)})


@router.post("/extract-one", response_model=ToolResult)
def extract_one(req: ExtractOneRequest):
    """Save one attachment (by name, or by xref of its filespec/stream/annotation) as its own download."""
    if not req.name and req.xref is None:
        raise HTTPException(status_code=400, detail="Provide name or xref")
    host = req.host()
    pdf = open_pike(host, req.password)
    found: tuple[bytes, str, str, dict[str, Any]] | None = None
    try:
        for name, spec in pdf.attachments.items():
            if req.name and name != req.name:
                continue
            if req.xref is not None and not req.name:
                xr = _spec_xref(spec)
                try:
                    stream_xref = spec.get_file().obj.objgen[0]
                except Exception:  # noqa: BLE001
                    stream_xref = None
                if req.xref not in (xr, stream_xref):
                    continue
            try:
                af = spec.get_file()
                data = read_payload(af)
            except PayloadTooLarge as e:
                raise HTTPException(status_code=413, detail=f"Attachment {name!r} is too large to extract") from e
            except Exception as e:  # noqa: BLE001
                raise HTTPException(status_code=422, detail=f"Attachment {name!r} has no readable payload: {e}") from e
            fname = safe_name(_str(spec.filename) or name)
            mime = safe_mime(_str(af.mime_type) or guess_mime(data, fname))
            found = (data, fname, mime, {"source": "embedded", "name": name})
            break
    finally:
        pdf.close()
    if found is None and req.xref is not None:
        doc = open_pdf(host, req.password)
        try:
            for i, page in enumerate(doc):
                for a in page.annots(types=[pymupdf.PDF_ANNOT_FILE_ATTACHMENT]):
                    if a.xref != req.xref:
                        continue
                    declared = (a.file_info or {}).get("size")
                    if isinstance(declared, int) and declared > payload_cap():
                        raise HTTPException(status_code=413, detail="That attachment is too large to extract")
                    data = a.get_file()
                    if len(data) > payload_cap():
                        raise HTTPException(status_code=413, detail="That attachment is too large to extract")
                    fname = safe_name((a.file_info or {}).get("filename") or f"attachment-{a.xref}")
                    meta = {"source": "annotation", "page": i + 1}
                    found = (data, fname, safe_mime(guess_mime(data, fname)), meta)
                    break
                if found:
                    break
        finally:
            doc.close()
    if found is None:
        what = f"named {req.name!r}" if req.name else f"with xref {req.xref}"
        raise HTTPException(status_code=404, detail=f"No attachment {what}")
    data, fname, mime, meta = found
    sf = store.save_bytes(data, fname, mime)
    try:  # the viewer opens extracted PDFs under Protected View
        from ..routers.files import mark_origin

        mark_origin(sf.file_id, "attachment", store.get(host).name)
    except Exception:  # noqa: BLE001
        pass
    meta = {**meta, "risky": is_risky(fname, mime)}
    return ToolResult(
        outputs=[file_out(sf)],
        data={**meta, "filename": fname, "size": len(data), "mime": mime, "sha256": hashlib.sha256(data).hexdigest()},
    )
