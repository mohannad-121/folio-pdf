"""Upload, download, inspect and render files."""

from __future__ import annotations

import mimetypes
import re
import time
from urllib.parse import unquote

import httpx
import pymupdf as fitz
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import netsafety
from ..config import settings
from ..entitlements import UploadLimit, upload_limit
from ..jobs import jobs
from ..netsafety import is_public_address  # noqa: F401 - re-exported (tests, older imports)
from ..pdfutil import file_out, open_pdf
from ..schemas import FileOut, JobOut
from ..storage import store

router = APIRouter(prefix="/api", tags=["files"])


@router.post("/files", response_model=list[FileOut])
async def upload(files: list[UploadFile] = File(...), limit: UploadLimit | None = Depends(upload_limit)):
    out: list[FileOut] = []
    for f in files:
        if limit is None:
            sf = await store.save_upload(f)
        else:
            sf = await store.save_upload(f, max_bytes=limit.max_bytes, too_large_detail=limit.detail)
        out.append(file_out(sf))
    return out


# ---- open from URL ----------------------------------------------------------
#
# The viewer's "Open from URL…" downloads a document server-side into the store, exactly like an
# upload. Because the server fetches an arbitrary URL on the user's behalf, the fetch is hardened
# against SSRF: http(s) only, no credentials in the URL, every hostname is resolved *before*
# connecting and the socket is pinned to that address (so DNS rebinding cannot swap in a private
# host), private / loopback / link-local / multicast / reserved addresses are refused, redirects
# are followed by hand (at most 3, each hop re-validated) and the body is capped at the upload
# limit while streaming. FROM_URL_TIMEOUT bounds the *whole* download (all hops, all bytes), not
# just each connect / read, so a server that drips bytes cannot hold a worker indefinitely.

FROM_URL_TIMEOUT = 30.0
FROM_URL_MAX_REDIRECTS = 3
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_FILENAME_RE = re.compile(r"""filename\*?=(?:UTF-8'')?["']?([^"';]+)""", re.IGNORECASE)

# Tests inject an ``httpx.MockTransport`` here (see test_files.py).
_transport: httpx.BaseTransport | None = None


class FromUrlRequest(BaseModel):
    url: str = Field(min_length=1, max_length=4096)
    # Optional file name override (sanitised; the sniffed extension is still enforced).
    name: str | None = Field(default=None, max_length=255)


def _resolve_host(host: str) -> list[str]:
    """All addresses ``host`` resolves to (tests monkeypatch this to avoid real DNS)."""
    try:
        return netsafety.resolve_host(host)
    except netsafety.UnsafeURL as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _check_url(raw: str) -> tuple[httpx.URL, str]:
    """Validate a URL for server-side fetching. Returns (parsed URL, public IP to connect to)."""
    try:
        # Look ``_resolve_host`` up at call time so tests can monkeypatch it.
        return netsafety.check_url(raw, resolve=lambda h: _resolve_host(h))
    except netsafety.UnsafeURL as e:
        detail = str(e)
        if detail.startswith("Only http"):
            detail = "Only http:// and https:// URLs can be opened"
        raise HTTPException(status_code=400, detail=detail) from e


def _filename_from(url: httpx.URL, headers: httpx.Headers) -> str:
    cd = headers.get("content-disposition", "")
    m = _FILENAME_RE.search(cd)
    if m:
        name = unquote(m.group(1)).strip()
        if name:
            return name
    tail = unquote(url.path.rsplit("/", 1)[-1]).strip()
    return tail or url.host or "download"


_MAGIC = (
    (b"%PDF", "application/pdf", ".pdf"),
    (b"\x89PNG", "image/png", ".png"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"GIF8", "image/gif", ".gif"),
    (b"RIFF", "image/webp", ".webp"),  # only with the WEBP form type, see _magic_matches
    (b"PK\x03\x04", None, None),  # zip-based (docx/xlsx/pptx): trust the header / extension
)


def _magic_matches(head: bytes, magic: bytes) -> bool:
    if magic == b"%PDF":
        return magic in head  # some PDFs have junk before the header
    if magic == b"RIFF":
        # RIFF is a container (WAV, AVI, WebP, ...); bytes 8-12 name the form type.
        return head.startswith(b"RIFF") and head[8:12] == b"WEBP"
    return head.startswith(magic)


def sniff_content_type(data: bytes, header: str, name: str) -> tuple[str, str]:
    """(content type, file name with a matching extension) from magic bytes, then header, then name."""
    head = data[:1024]
    for magic, ctype, ext in _MAGIC:
        if _magic_matches(head, magic):
            if ctype is None:
                break
            if not name.lower().endswith(ext) and not (ext == ".jpg" and name.lower().endswith(".jpeg")):
                name = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name) + ext if "." in name else name + ext
            return ctype, name
    ctype = header.split(";", 1)[0].strip().lower()
    if not ctype or ctype == "application/octet-stream":
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    elif "." not in name:
        ext = mimetypes.guess_extension(ctype)
        if ext:
            name += ext
    return ctype, name


def fetch_url(raw: str, max_bytes: int) -> tuple[bytes, str, httpx.URL, httpx.Headers]:
    """Download ``raw`` with the SSRF rules above. Returns (data, content-type header, final URL, headers)."""
    client = httpx.Client(transport=_transport, timeout=FROM_URL_TIMEOUT, follow_redirects=False, trust_env=False)
    too_large = HTTPException(status_code=413, detail="The file at that URL is larger than the upload limit")
    timed_out = HTTPException(status_code=504, detail="Timed out downloading that URL")
    deadline = time.monotonic() + FROM_URL_TIMEOUT

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise timed_out
        return left

    with client:
        current = raw
        for _hop in range(FROM_URL_MAX_REDIRECTS + 1):
            url, ip = _check_url(current)
            # Connect to the vetted address; keep the real host for routing (Host) and TLS (SNI/verify).
            target, host_header, ext = netsafety.pinned_request_args(url, ip)
            headers = {**host_header, "User-Agent": "FolioPDF/1.0 (+open-from-url)", "Accept": "*/*"}
            try:
                # Each connect / read may only use what is left of the overall budget.
                timeout = httpx.Timeout(remaining())
                with client.stream("GET", target, headers=headers, timeout=timeout, extensions=ext) as r:
                    if 300 <= r.status_code < 400:
                        location = r.headers.get("location", "").strip()
                        if r.status_code in _REDIRECT_CODES and location:
                            current = str(url.join(location))
                            continue
                        # A 3xx without a target (or 300 / 304 / 305) has no document to save.
                        detail = f"The server answered {r.status_code} without a usable redirect"
                        raise HTTPException(status_code=400, detail=detail)
                    if r.status_code >= 400:
                        raise HTTPException(status_code=400, detail=f"The server answered {r.status_code} for that URL")
                    length = r.headers.get("content-length")
                    if length and length.isdigit() and int(length) > max_bytes:
                        raise too_large
                    buf = bytearray()
                    for chunk in r.iter_bytes():
                        buf += chunk
                        if len(buf) > max_bytes:
                            raise too_large
                        remaining()  # raises once the whole download has taken too long
                    if not buf:
                        raise HTTPException(status_code=400, detail="The URL returned an empty response")
                    return bytes(buf), r.headers.get("content-type", ""), url, r.headers
            except httpx.TimeoutException as e:
                raise timed_out from e
            except httpx.HTTPError as e:
                detail = f"Could not download that URL: {e.__class__.__name__}"
                raise HTTPException(status_code=400, detail=detail) from e
        raise HTTPException(status_code=400, detail="Too many redirects")


@router.post("/files/from-url", response_model=FileOut)
def from_url(req: FromUrlRequest, limit: UploadLimit | None = Depends(upload_limit)):
    """Download a document from a public URL into the store (viewer "Open from URL…")."""
    max_bytes = settings.max_upload_bytes if limit is None else min(limit.max_bytes, settings.max_upload_bytes)
    data, ctype_header, final_url, headers = fetch_url(req.url, max_bytes)
    name = (req.name or "").strip() or _filename_from(final_url, headers)
    ctype, name = sniff_content_type(data, ctype_header, name)
    sf = store.save_bytes(data, name, ctype)
    return file_out(sf)


@router.get("/files/{file_id}", response_model=FileOut)
def info(file_id: str):
    return file_out(store.get(file_id))


@router.get("/files/{file_id}/download")
def download(file_id: str, inline: bool = False):
    sf = store.get(file_id)
    return FileResponse(
        sf.fs_path,
        media_type=sf.content_type,
        filename=sf.name,
        content_disposition_type="inline" if inline else "attachment",
    )


@router.delete("/files/{file_id}", status_code=204)
def delete(file_id: str):
    store.delete(file_id)
    return Response(status_code=204)


# ---- PDF inspection ---------------------------------------------------------

class OutlineItem(BaseModel):
    level: int
    title: str
    page: int  # 1-based


class PdfInfo(BaseModel):
    file: FileOut
    page_count: int
    encrypted: bool
    metadata: dict[str, str | None]
    pages: list[dict]  # [{index, width, height, rotation}]
    outline: list[OutlineItem]
    has_forms: bool
    has_text: bool


@router.get("/files/{file_id}/pdf-info", response_model=PdfInfo)
def pdf_info(file_id: str, password: str | None = None):
    sf = store.get(file_id)
    with sf.fs_path.open("rb") as f:
        if b"%PDF" not in f.read(1024):
            raise HTTPException(status_code=400, detail="Not a PDF")
    doc = fitz.open(sf.fs_path)
    encrypted = doc.needs_pass
    if encrypted:
        if not password or not doc.authenticate(password):
            doc.close()
            return PdfInfo(
                file=file_out(sf, None),
                page_count=0,
                encrypted=True,
                metadata={},
                pages=[],
                outline=[],
                has_forms=False,
                has_text=False,
            )
    pages = [
        {"index": i, "width": p.rect.width, "height": p.rect.height, "rotation": p.rotation}
        for i, p in enumerate(doc)
    ]
    toc = doc.get_toc(simple=True)
    outline = [OutlineItem(level=lvl, title=title, page=max(1, pg)) for lvl, title, pg in toc]
    has_text = any(doc[i].get_text("text").strip() for i in range(min(doc.page_count, 5)))
    has_forms = bool(doc.is_form_pdf)
    meta = doc.metadata or {}
    info = PdfInfo(
        file=file_out(sf, doc.page_count),
        page_count=doc.page_count,
        encrypted=encrypted,
        metadata=meta,
        pages=pages,
        outline=outline,
        has_forms=has_forms,
        has_text=has_text,
    )
    doc.close()
    return info


@router.get("/files/{file_id}/pages/{page}/render")
def render_page(
    file_id: str,
    page: int,
    scale: float = Query(1.5, ge=0.1, le=6),
    fmt: str = Query("png", pattern="^(png|jpeg|webp)$"),
    password: str | None = None,
):
    """Render one page (1-based) to an image."""
    doc = open_pdf(file_id, password)
    if page < 1 or page > doc.page_count:
        doc.close()
        raise HTTPException(status_code=404, detail="Page out of range")
    pix = doc[page - 1].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    data = pix.tobytes(fmt if fmt != "jpeg" else "jpg")
    doc.close()
    return Response(content=data, media_type=f"image/{fmt}", headers={"Cache-Control": "max-age=3600"})


@router.get("/files/{file_id}/thumbnails")
def thumbnails(file_id: str, width: int = Query(160, ge=32, le=800), password: str | None = None):
    """Return a JSON list of data-URI thumbnails for all pages (small docs) ."""
    doc = open_pdf(file_id, password)
    out = []
    for p in doc:
        zoom = width / max(p.rect.width, 1)
        pix = p.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        buf = pix.tobytes("jpg")
        import base64

        out.append("data:image/jpeg;base64," + base64.b64encode(buf).decode())
    doc.close()
    return out


@router.get("/files/{file_id}/text")
def text(file_id: str, pages: str | None = None, password: str | None = None):
    """Plain text per page."""
    from ..schemas import parse_page_spec

    doc = open_pdf(file_id, password)
    idx = parse_page_spec(pages or "all", doc.page_count)
    result = [{"page": i + 1, "text": doc[i].get_text("text")} for i in idx]
    doc.close()
    return result


@router.get("/files/{file_id}/search")
def search(file_id: str, q: str, password: str | None = None):
    """Find all occurrences of ``q``; returns page + bounding boxes in PDF points."""
    doc = open_pdf(file_id, password)
    hits = []
    for i, p in enumerate(doc):
        for r in p.search_for(q):
            # search_for works in unrotated page space; report displayed-space boxes.
            r = r * p.rotation_matrix
            r.normalize()
            hits.append({"page": i + 1, "x0": r.x0, "y0": r.y0, "x1": r.x1, "y1": r.y1})
    doc.close()
    return {"query": q, "count": len(hits), "hits": hits}


class SignerCertRequest(BaseModel):
    field_name: str = Field(min_length=1)
    password: str | None = None  # of an encrypted signed PDF


@router.post("/files/{file_id}/signer-certificate", response_model=FileOut)
def signer_certificate(file_id: str, req: SignerCertRequest):
    """The signer certificate of one named signature, saved as a .pem file.

    Lets the viewer trust exactly the signer the user picked (``/api/certs/trust`` with
    ``cert_file_id``) instead of every signer embedded in the document.
    """
    from ..tools.certificates import _from_asn1, _pem, _reader_for

    sf = store.get(file_id)
    reader = _reader_for(sf.fs_path.read_bytes(), req.password)
    sig = next((s for s in reader.embedded_signatures if s.field_name == req.field_name), None)
    if sig is None:
        raise HTTPException(status_code=404, detail=f"No signature named {req.field_name!r} in this PDF")
    try:
        cert = _from_asn1(sig.signer_cert)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="The signature carries no readable signer certificate") from e
    safe = re.sub(r"[^\w.-]+", "_", req.field_name).strip("_") or "signer"
    out = store.save_bytes(_pem(cert).encode("ascii"), f"{safe}.pem", "application/x-pem-file")
    return file_out(out)


# ---- jobs -------------------------------------------------------------------

@router.get("/jobs/{job_id}", response_model=JobOut)
def job(job_id: str):
    return jobs.get(job_id)


class WebhookAttempt(BaseModel):
    attempt: int
    at: str
    url: str
    status_code: int | None = None
    ok: bool
    error: str | None = None
    retryable: bool = False
    signed: bool = False
    duration_ms: int = 0


class WebhookDeliveries(BaseModel):
    job_id: str
    callback_url: str | None
    status: str  # "none" | "pending" | "delivered" | "failed"
    attempts: list[WebhookAttempt]


@router.get("/jobs/{job_id}/deliveries", response_model=WebhookDeliveries)
def job_deliveries(job_id: str):
    """Webhook delivery attempts for a job submitted with a ``callback_url``."""
    return jobs.deliveries(job_id)


@router.get("/health")
def health():
    from ..config import settings
    from ..pdfutil import find_binary

    return {
        "status": "ok",
        "libreoffice": bool(find_binary(settings.soffice_bin, "soffice", "libreoffice")),
        "tesseract": bool(find_binary(settings.tesseract_bin, "tesseract")),
        "pymupdf": fitz.VersionBind,
    }
