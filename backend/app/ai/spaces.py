"""PDF Spaces: storage, roles and source ingestion.

A space belongs to its owner (see :func:`app.ai.common.owner_of`). Other people get a role through
an e-mail invitation, a share link or an approved access request:

* ``viewer``      - read sources, notes and the overview; ask questions;
* ``reviewer``    - viewer + comment;
* ``contributor`` - reviewer + add / rename / remove sources, write notes, edit the overview,
                    create assistants;
* ``owner``       - everything, plus sharing, members, links, requests and deleting the space.

"Everyone in my organization" (``AiSpaceOrgShare``) gives every member of one of the owner's
organizations (``app.tools.teams``) a role; :func:`access` takes the highest role the caller holds.

Uploads may be PDFs, text / Markdown / HTML, transcripts (.vtt / .srt, added as speaker turns with
timestamps) or Office documents (.docx / .xlsx / .pptx and their OpenDocument cousins), which are
converted to PDF with LibreOffice first.

Files live under ``<data_dir>/ai/spaces/<space id>/`` (``<source id>.pdf`` for PDFs and
``<source id>.json`` for the cached page text). Path components are always server-generated uuids.
Questions asked in a space are charged to the space owner's AI allowance.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..auth import Principal
from ..db import utcnow
from ..models.ai import AiSpace, AiSpaceEvent, AiSpaceMember, AiSpaceOrgShare, AiSpaceSource
from ..storage import store
from .common import display_name, owner_of
from .docs import LoadedDoc, ai_dir, extract_pages, file_sha256, transcript_turns

ROLES = ("viewer", "reviewer", "contributor")
ROLE_RANK = {"viewer": 1, "reviewer": 2, "contributor": 3, "owner": 4}
MAX_SOURCES = 100
MAX_TEXT_CHARS = 2_000_000
PAGE_CHARS = 3500  # pasted text / web pages are split into pseudo-pages of this size
OFFICE_EXTS = (".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt", ".odt", ".ods", ".odp", ".rtf")


def valid_id(value: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=404, detail="Not found") from None


def space_dir(space_id: str) -> Path:
    d = ai_dir() / "spaces" / valid_id(space_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def remove_space_files(space_id: str) -> None:
    shutil.rmtree(ai_dir() / "spaces" / valid_id(space_id), ignore_errors=True)


def _norm_email(e: str | None) -> str:
    return (e or "").strip().lower()


def member_row(db: Session, space_id: str, principal: Principal) -> AiSpaceMember | None:
    if principal.user is None:
        return None
    email = _norm_email(principal.email)
    conds = [AiSpaceMember.user_id == principal.user.id]
    if email:
        conds.append(AiSpaceMember.email == email)
    return db.scalar(select(AiSpaceMember).where(AiSpaceMember.space_id == space_id, or_(*conds)))


def access(db: Session, space_id: str, principal: Principal, minimum: str = "viewer") -> tuple[AiSpace, str]:
    """The space and the caller's role, or 404 (no existence leak) / 403 (insufficient role)."""
    sid = valid_id(space_id)
    space = db.get(AiSpace, sid)
    if space is None:
        raise HTTPException(status_code=404, detail="Space not found")
    role: str | None = None
    if space.owner == owner_of(principal):
        role = "owner"
    else:
        m = member_row(db, sid, principal)
        if m is not None:
            role = m.role
            if m.user_id is None and principal.user is not None:
                m.user_id = principal.user.id
            if m.accepted_at is None:
                m.accepted_at = utcnow()
            if principal.user is not None and not m.name:
                m.name = principal.user.name
    if role != "owner":
        org_role = org_share_role(db, sid, principal)
        if org_role is not None and ROLE_RANK.get(org_role, 0) > ROLE_RANK.get(role or "", 0):
            role = org_role
    if role is None:
        raise HTTPException(status_code=404, detail="Space not found")
    if ROLE_RANK.get(role, 0) < ROLE_RANK[minimum]:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "insufficient_role",
                "role": role,
                "required": minimum,
                "message": f"Your role in this space ({role}) does not allow this. Ask the owner for {minimum} access.",
            },
        )
    return space, role


def user_org_ids(db: Session, user_id: str | None) -> set[str]:
    """Organizations ``user_id`` belongs to (empty without the teams module or accounts)."""
    if not user_id:
        return set()
    try:
        from ..tools import teams  # noqa: PLC0415 - optional module, read-only use
    except Exception:  # noqa: BLE001
        return set()
    try:
        return set(teams.org_ids_for(db, user_id))
    except Exception:  # noqa: BLE001
        return set()


def org_share_role(db: Session, space_id: str, principal: Principal) -> str | None:
    """The best role the caller gets through "Everyone in my organization" shares of the space."""
    if principal.user is None:
        return None
    shares = db.scalars(select(AiSpaceOrgShare).where(AiSpaceOrgShare.space_id == space_id)).all()
    if not shares:
        return None
    mine = user_org_ids(db, principal.user.id)
    space = db.get(AiSpace, space_id)
    if space is None:
        return None
    # The space owner must still belong to the org the space was shared with: once the owner leaves
    # (or is removed from) an organization, its "Everyone in my organization" share stops granting.
    owner_orgs = user_org_ids(db, space.owner)
    roles = [sh.role for sh in shares if sh.org_id in mine and sh.org_id in owner_orgs and sh.role in ROLES]
    return max(roles, key=lambda r: ROLE_RANK[r]) if roles else None


def log_event(db: Session, space_id: str, principal: Principal, kind: str) -> None:
    db.add(
        AiSpaceEvent(
            space_id=space_id,
            actor=owner_of(principal),
            actor_name=(principal.email or display_name(principal))[:320],
            kind=kind,
        )
    )


# ---- text helpers ----------------------------------------------------------------------------


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg", "head", "nav", "footer", "form"}
    BLOCK = {
        "p",
        "div",
        "br",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "section",
        "article",
        "pre",
        "blockquote",
        "table",
        "ul",
        "ol",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):  # noqa: ANN001
        if self._in_title and not self.title:
            self.title = data.strip()[:300]
        if not self.skip:
            self.parts.append(data)


def html_to_text(raw: str) -> tuple[str, str]:
    p = _TextExtractor()
    try:
        p.feed(raw)
        p.close()
    except Exception:  # noqa: BLE001 - malformed HTML: fall back to tag stripping
        return re.sub(r"<[^>]+>", " ", html.unescape(raw)), ""
    text = "".join(p.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip(), p.title


def paginate(text: str, size: int = PAGE_CHARS) -> list[str]:
    text = text.strip()
    if not text:
        return []
    pages: list[str] = []
    cur = ""
    for para in re.split(r"\n\s*\n", text):
        if len(cur) + len(para) + 2 > size and cur:
            pages.append(cur)
            cur = ""
        while len(para) > size:
            pages.append(para[:size])
            para = para[size:]
        cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        pages.append(cur)
    return pages


# ---- sources ---------------------------------------------------------------------------------


def _write_text(space_id: str, source_id: str, pages: list[str]) -> str:
    rel = f"{valid_id(source_id)}.json"
    (space_dir(space_id) / rel).write_text(json.dumps(pages), encoding="utf-8")
    return rel


def source_pages(src: AiSpaceSource) -> list[str]:
    if not src.text_cache:
        return []
    p = space_dir(src.space_id) / Path(src.text_cache).name
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return [str(x) for x in data] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def source_pdf(src: AiSpaceSource) -> Path | None:
    if not src.stored_file:
        return None
    p = space_dir(src.space_id) / Path(src.stored_file).name
    return p if p.exists() else None


def _count_check(db: Session, space_id: str) -> None:
    n = len(db.scalars(select(AiSpaceSource.id).where(AiSpaceSource.space_id == space_id)).all())
    if n >= MAX_SOURCES:
        raise HTTPException(status_code=400, detail=f"A space can hold at most {MAX_SOURCES} sources")


def _new_source(db: Session, space: AiSpace, principal: Principal, kind: str, title: str, ref: str) -> AiSpaceSource:
    _count_check(db, space.id)
    src = AiSpaceSource(
        id=str(uuid.uuid4()),
        space_id=space.id,
        kind=kind,
        title=(title or "Untitled")[:300],
        ref=ref[:2048],
        added_by=owner_of(principal),
        added_by_name=display_name(principal)[:200],
    )
    return src


def add_pdf_source(
    db: Session,
    space: AiSpace,
    principal: Principal,
    path: Path,
    title: str,
    kind: str,
    ref: str,
    password: str | None = None,
) -> AiSpaceSource:
    head = path.open("rb").read(1024)
    if b"%PDF" not in head:
        raise HTTPException(status_code=400, detail="Only PDF files can be added as document sources")
    pages = extract_pages(path, password)
    src = _new_source(db, space, principal, kind, title, ref)
    target = space_dir(space.id) / f"{src.id}.pdf"
    shutil.copyfile(path, target)
    src.stored_file = target.name
    src.sha256 = file_sha256(target)
    src.text_cache = _write_text(space.id, src.id, pages)
    src.pages = len(pages)
    src.chars = sum(len(p) for p in pages)
    db.add(src)
    return src


def add_text_source(
    db: Session, space: AiSpace, principal: Principal, text: str, title: str, kind: str, ref: str = ""
) -> AiSpaceSource:
    text = (text or "")[:MAX_TEXT_CHARS]
    pages = paginate(text)
    if not pages:
        raise HTTPException(status_code=400, detail="The source has no text")
    src = _new_source(db, space, principal, kind, title, ref)
    src.text_cache = _write_text(space.id, src.id, pages)
    src.sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    src.pages = len(pages)
    src.chars = len(text)
    db.add(src)
    return src


def add_upload(
    db: Session,
    space: AiSpace,
    principal: Principal,
    file_id: str,
    title: str | None,
    password: str | None,
    *,
    kind: str = "upload",
    ref: str | None = None,
) -> AiSpaceSource:
    sf = store.get(file_id)
    name = title or sf.name
    ref = ref or sf.name
    low = sf.name.lower()
    with sf.fs_path.open("rb") as fh:
        head = fh.read(1024)
    if b"%PDF" in head:
        return add_pdf_source(db, space, principal, sf.fs_path, name, kind, ref, password)
    if low.endswith((".vtt", ".srt")):
        _turns, text = transcript_turns(sf.name, sf.fs_path)
        return add_text_source(db, space, principal, text, name, kind, ref)
    if low.endswith(OFFICE_EXTS):
        return _add_office(db, space, principal, file_id, name, kind, ref)
    if low.endswith((".txt", ".md", ".markdown", ".csv")) or sf.content_type.startswith("text/"):
        raw = sf.fs_path.read_bytes()[: MAX_TEXT_CHARS * 2].decode("utf-8", errors="replace")
        return add_text_source(db, space, principal, raw, name, kind, ref)
    if low.endswith((".html", ".htm")):
        text, _ = html_to_text(sf.fs_path.read_text(encoding="utf-8", errors="replace"))
        return add_text_source(db, space, principal, text, name, kind, ref)
    raise HTTPException(
        status_code=400,
        detail="Add PDFs, Word, Excel or PowerPoint files, transcripts (.vtt, .srt), text, Markdown or HTML files",
    )


def _add_office(
    db: Session, space: AiSpace, principal: Principal, file_id: str, title: str, kind: str, ref: str
) -> AiSpaceSource:
    """Convert an Office document to PDF with LibreOffice (``convert.office_to_pdf_file``) and add that."""
    from ..tools import convert  # noqa: PLC0415 - import only; the conversion lives in the convert tool

    try:
        pdf = convert.office_to_pdf_file(file_id)
    except HTTPException as e:
        if e.status_code == 501:
            raise HTTPException(
                status_code=501,
                detail={
                    "code": "libreoffice_missing",
                    "message": "Word, Excel and PowerPoint files are converted to PDF with LibreOffice, which is not "
                    "installed on this server. Convert the file to PDF first, or install LibreOffice "
                    "(or set FOLIO_SOFFICE_BIN).",
                },
            ) from e
        raise
    try:
        return add_pdf_source(db, space, principal, pdf.fs_path, title, kind, ref)
    finally:
        store.delete(pdf.file_id)


def add_library(db: Session, space: AiSpace, principal: Principal, doc_id: str) -> AiSpaceSource:
    """Add a document from the user's library (if the library module is installed)."""
    try:
        from ..tools import library as lib  # noqa: PLC0415 - optional module
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="The document library is not available on this server") from e
    service = getattr(lib, "service", None)
    if service is None or not hasattr(service, "get_document") or not hasattr(service, "document_path"):
        raise HTTPException(status_code=400, detail="The document library cannot share files with Spaces yet")
    doc = service.get_document(db, owner_of(principal), doc_id)  # owner-scoped: 404 for other people's docs
    path = Path(service.document_path(doc))
    title = str(getattr(doc, "name", "") or path.name)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Library document not found")
    return add_pdf_source(db, space, principal, path, title, "library-doc", doc_id)


def add_url(db: Session, space: AiSpace, principal: Principal, url: str, title: str | None) -> AiSpaceSource:
    from ..routers.files import fetch_url, sniff_content_type  # noqa: PLC0415 - SSRF-safe downloader

    data, ctype_header, final, headers = fetch_url(url, 50 * 1024 * 1024)
    ctype, name = sniff_content_type(data, ctype_header, final.path.rsplit("/", 1)[-1] or final.host)
    if ctype == "application/pdf":
        tmp_id, tmp = store.output_path(name if name.lower().endswith(".pdf") else "download.pdf")
        tmp.write_bytes(data)
        try:
            return add_pdf_source(db, space, principal, tmp, title or name, "url", str(final))
        finally:
            store.delete(tmp_id)
    if ctype.startswith("text/html") or ctype == "application/xhtml+xml" or b"<html" in data[:2000].lower():
        text, page_title = html_to_text(data.decode(_charset(ctype_header), errors="replace"))
        return add_text_source(db, space, principal, text, title or page_title or final.host, "url", str(final))
    if ctype.startswith("text/") or ctype in ("application/json", "application/xml"):
        return add_text_source(
            db,
            space,
            principal,
            data.decode(_charset(ctype_header), errors="replace"),
            title or name,
            "url",
            str(final),
        )
    raise HTTPException(status_code=400, detail="That URL is not a web page, text or PDF")


def _charset(ctype: str) -> str:
    m = re.search(r"charset=([\w\-]+)", ctype or "", re.I)
    enc = m.group(1) if m else "utf-8"
    try:
        "".encode(enc)
        return enc
    except LookupError:
        return "utf-8"


def loaded_sources(
    db: Session, space_id: str, source_ids: list[str] | None = None
) -> list[tuple[AiSpaceSource, LoadedDoc]]:
    q = select(AiSpaceSource).where(AiSpaceSource.space_id == space_id).order_by(AiSpaceSource.created_at)
    rows = db.scalars(q).all()
    if source_ids:
        wanted = set(source_ids)
        rows = [r for r in rows if r.id in wanted]
    out = []
    for r in rows:
        pages = source_pages(r)
        if not pages:
            continue
        out.append(
            (r, LoadedDoc(r.title, pages, r.sha256 or "", path=source_pdf(r), key={"source_id": r.id, "kind": r.kind}))
        )
    return out


def source_out(src: AiSpaceSource) -> dict[str, Any]:
    from ..db import iso  # noqa: PLC0415

    return {
        "id": src.id,
        "kind": src.kind,
        "title": src.title,
        "ref": src.ref if src.kind in ("url", "library-doc", "connector") else "",
        "pages": src.pages,
        "chars": src.chars,
        "has_pdf": bool(src.stored_file),
        "added_by": src.added_by_name,
        "created": iso(src.created_at),
    }
