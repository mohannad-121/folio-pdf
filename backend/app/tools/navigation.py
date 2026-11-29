"""Navigation tools: page labels, named destinations and link actions.

Three pieces of PDF plumbing that Acrobat exposes as "Number Pages", the "Destinations"
panel and the link-properties dialog:

* **Page labels** live in the catalog's ``/PageLabels`` number tree: each entry starts at a
  0-based page index and carries a numbering style (``/D`` decimal, ``/R``/``/r`` roman,
  ``/A``/``/a`` letters), an optional prefix and the first number of the range. Viewers show
  the label instead of the physical page number. PyMuPDF reads and writes the tree.
* **Named destinations** map a string to a page + view (``/Fit``, ``/XYZ left top zoom`` ...).
  They live in the catalog's ``/Names /Dests`` name tree (or the legacy PDF 1.1 ``/Dests``
  dictionary) and are what ``GoTo`` links and bookmarks with a string ``/D`` point at. We
  read and rewrite the tree with pikepdf.
* **Links** are ``/Link`` annotations whose ``/A`` action decides the kind: ``/URI`` (web and
  ``mailto:``), ``/GoTo`` (page or named destination in this file), ``/GoToR`` (another
  file), ``/Launch``, ``/JavaScript``... ``/Border``/``/BS`` and ``/C`` draw the frame and
  ``/H`` picks the click highlight. PyMuPDF inserts the annotation; the extra keys are
  written straight into the xref.

Coordinates follow the editor contract (see :mod:`app.tools.edit`): points, top-left origin,
in the page's displayed (rotated) space, pages 1-based.
"""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import parse_qs, quote, unquote

import pikepdf
import pymupdf
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..pdfutil import file_out, open_pdf, require_pdf, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import store
from .edit import from_page_space, hex_to_rgb, int_to_hex, to_page_space

router = APIRouter(prefix="/api/navigation", tags=["navigation"])

# ---- plan gating (merged into app.plans at import) --------------------------------------------

TOOL_TIERS: dict[str, str] = {
    "page-labels": "plus",
    "named-destinations": "plus",
    "link-actions": "plus",
    "auto-link": "plus",
}
TOOL_LABELS: dict[str, str] = {
    "page-labels": "Page labels (Number Pages)",
    "named-destinations": "Named destinations",
    "link-actions": "Link actions",
    "auto-link": "Auto-link URLs and emails",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/navigation/page-labels"): "page-labels",
    ("POST", "/api/navigation/destinations"): "named-destinations",
    ("POST", "/api/navigation/destinations/remove"): "named-destinations",
    ("POST", "/api/navigation/destinations/rename"): "named-destinations",
    ("POST", "/api/navigation/links"): "link-actions",
    ("POST", "/api/navigation/links/update"): "link-actions",
    ("POST", "/api/navigation/links/remove"): "link-actions",
    ("POST", "/api/navigation/autolink"): "auto-link",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = set()
FEATURES: dict[str, list[str]] = {
    "plus": [
        "Page labels (roman front matter, appendix letters), named destinations and rich links: "
        "web, mailto, page, named and cross-file; auto-link URLs and emails",
    ],
}


# ---- shared request base --------------------------------------------------------------------


class _Base(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = None
    password: str | None = None

    def fid(self) -> str:
        if self.file_id:
            return self.file_id
        if self.file_ids:
            return self.file_ids[0]
        raise HTTPException(status_code=400, detail="Provide file_id")


def _page(doc: pymupdf.Document, pno: int) -> pymupdf.Page:
    if pno < 1 or pno > doc.page_count:
        raise HTTPException(status_code=400, detail=f"Page {pno} out of range (1-{doc.page_count})")
    return doc[pno - 1]


def _pages(doc: pymupdf.Document, spec: str | None) -> list[int]:
    try:
        return parse_page_spec(spec or "all", doc.page_count)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


# ---- pikepdf access -------------------------------------------------------------------------


def _pike_open(file_id: str, password: str | None) -> pikepdf.Pdf:
    sf = require_pdf(file_id)
    try:
        return pikepdf.open(sf.fs_path, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Could not open {sf.name}: {e}") from e


def _pike_save(pdf: pikepdf.Pdf, name: str):
    """Save a pikepdf document into the store, keeping its encryption if it had any."""
    file_id, path = store.output_path(name)
    pdf.save(path, encryption=True if pdf.is_encrypted else None)
    return store.register_output(file_id, path, "application/pdf")


def _page_index_map(pdf: pikepdf.Pdf) -> dict[tuple[int, int], int]:
    return {pg.obj.objgen: i for i, pg in enumerate(pdf.pages)}


def _num(o) -> float | None:
    try:
        if o is None or isinstance(o, pikepdf.Name):
            return None
        return float(o)
    except Exception:  # noqa: BLE001
        return None


def _text(o) -> str | None:
    """A PDF string or name as Python text (``/Foo`` -> ``Foo``); None for anything else."""
    if isinstance(o, pikepdf.Name):
        return str(o)[1:]
    if isinstance(o, pikepdf.String):
        return str(o)
    if isinstance(o, str):
        return o
    return None


def _pdf_string(s: str) -> str:
    """Encode text as a PDF hex string for ``xref_set_key``.

    Uses pikepdf's text-string encoding (PDFDocEncoding, else UTF-16BE with BOM), so the bytes
    match exactly what the destination endpoints write into the name tree, and a hex string
    cannot be broken out of by ``)`` or a backslash in user input.
    """
    return "<" + bytes(pikepdf.String(s)).hex() + ">"


_URI_SAFE = "".join(chr(c) for c in range(33, 127))


def _uri_string(uri: str) -> str:
    """A URI action's ``/URI`` as a hex string: 7-bit ASCII, non-ASCII and spaces percent-encoded."""
    return "<" + quote(uri, safe=_URI_SAFE).encode("ascii").hex() + ">"


def _num_or_null(v: float | None) -> str:
    return "null" if v is None else _fmt(round(float(v), 3))


def _fmt(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))


# ---- destination geometry -------------------------------------------------------------------

DestKind = Literal["Fit", "XYZ", "FitH", "FitV", "FitB", "FitBH", "FitBV"]
_DEST_KINDS = ("Fit", "XYZ", "FitH", "FitV", "FitB", "FitBH", "FitBV", "FitR")


def _to_pdf_point(page: pymupdf.Page, x: float, y: float) -> tuple[float, float]:
    """Displayed top-left point -> PDF user space (bottom-left origin, unrotated)."""
    pt = to_page_space(page, pymupdf.Point(x, y)) * ~page.transformation_matrix
    return float(pt.x), float(pt.y)


def _from_pdf_point(page: pymupdf.Page, px: float | None, py: float | None) -> tuple[float | None, float | None]:
    """PDF user space -> displayed top-left. Missing axes stay None (e.g. ``/FitH top``)."""
    if px is None and py is None:
        return None, None
    pt = pymupdf.Point(px or 0.0, py or 0.0) * page.transformation_matrix
    pt = from_page_space(page, pt)
    return (round(pt.x, 2) if px is not None else None), (round(pt.y, 2) if py is not None else None)


def _dest_view(doc: pymupdf.Document, page_index: int | None, kind: str, args: list[float | None]) -> dict[str, Any]:
    """Describe a destination's view in displayed coordinates plus the raw PDF numbers."""
    out: dict[str, Any] = {"kind": kind, "x": None, "y": None, "zoom": None}
    if page_index is None or page_index >= doc.page_count:
        out["coords"] = args
        return out
    page = doc[page_index]
    left = top = None
    if kind == "XYZ":
        left, top = (args + [None, None, None])[:2]
        out["zoom"] = (args + [None, None, None])[2]
    elif kind in ("FitH", "FitBH"):
        top = args[0] if args else None
    elif kind in ("FitV", "FitBV"):
        left = args[0] if args else None
    elif kind == "FitR" and len(args) >= 4:
        left, top = args[0], args[3]
        x1, y1 = _from_pdf_point(page, args[2], args[1])
        out["right"], out["bottom"] = x1, y1
    out["x"], out["y"] = _from_pdf_point(page, left, top)
    out["coords"] = args
    return out


def _parse_dest_target(pdf: pikepdf.Pdf, value, pages: dict[tuple[int, int], int]) -> dict[str, Any]:
    """Resolve a destination value (array, ``{/D: array}``, or a name of another destination).

    Returns ``{page (0-based or None), remote_page, kind, args, named}``.
    """
    arr = value
    if isinstance(arr, pikepdf.Dictionary):
        arr = arr.get("/D")
    if isinstance(arr, (pikepdf.String, pikepdf.Name)):
        return {"page": None, "kind": "named", "args": [], "named": _text(arr)}
    if not isinstance(arr, pikepdf.Array) or len(arr) == 0:
        return {"page": None, "kind": "unknown", "args": []}
    first = arr[0]
    page_index: int | None = None
    remote_page: int | None = None
    if isinstance(first, pikepdf.Dictionary):
        page_index = pages.get(first.objgen) if first.is_indirect else None
    else:
        n = _num(first)
        remote_page = int(n) if n is not None else None  # GoToR: 0-based page number
    kind = _text(arr[1]) if len(arr) > 1 else "Fit"
    if kind not in _DEST_KINDS:
        kind = "unknown"
    args = [_num(a) for a in list(arr)[2:]]
    return {"page": page_index, "remote_page": remote_page, "kind": kind, "args": args}


def _dest_array(pdf: pikepdf.Pdf, page_obj, kind: str, left: float | None, top: float | None, zoom: float | None):
    """Build a ``[page /Kind ...]`` destination array."""

    def n(v):
        return pikepdf.Object.parse(b"null") if v is None else v

    items: list[Any] = [page_obj, pikepdf.Name("/" + kind)]
    if kind == "XYZ":
        items += [n(left), n(top), n(zoom)]
    elif kind in ("FitH", "FitBH"):
        items.append(n(top))
    elif kind in ("FitV", "FitBV"):
        items.append(n(left))
    return pikepdf.Array(items)


# ---- destination tree access -----------------------------------------------------------------


def _collect_dests(pdf: pikepdf.Pdf) -> tuple[dict[str, Any], list[str], list[str]]:
    """All named destinations: ``{name: value}`` plus which came from the legacy dict / the name tree."""
    out: dict[str, Any] = {}
    legacy: list[str] = []
    tree: list[str] = []
    dests = pdf.Root.get("/Dests")
    if isinstance(dests, pikepdf.Dictionary):
        for k, v in dests.items():
            name = k[1:] if k.startswith("/") else k
            out[name] = v
            legacy.append(name)
    names = pdf.Root.get("/Names")
    if isinstance(names, pikepdf.Dictionary) and "/Dests" in names:
        try:
            for k, v in pikepdf.NameTree(names.Dests).items():
                out[k] = v
                tree.append(k)
        except Exception:  # noqa: BLE001 - a broken tree yields what it can
            pass
    return out, legacy, tree


def _write_dests(pdf: pikepdf.Pdf, entries: dict[str, Any]) -> None:
    """Rebuild ``/Names /Dests`` as a fresh name tree holding ``entries``; drop the legacy ``/Dests``."""
    nt = pikepdf.NameTree.new(pdf)
    for name in sorted(entries):
        nt[name] = entries[name]
    names = pdf.Root.get("/Names")
    if not isinstance(names, pikepdf.Dictionary):
        pdf.Root.Names = pikepdf.Dictionary()
    pdf.Root.Names.Dests = nt.obj
    if "/Dests" in pdf.Root:
        del pdf.Root["/Dests"]


def _link_annots(pdf: pikepdf.Pdf):
    """Yield ``(page_index, annot)`` for every ``/Link`` annotation."""
    for i, pg in enumerate(pdf.pages):
        annots = pg.obj.get("/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        for a in annots:
            if isinstance(a, pikepdf.Dictionary) and a.get("/Subtype") == pikepdf.Name.Link:
                yield i, a


def _outline_items(pdf: pikepdf.Pdf):
    """Depth-first walk of the outline tree (cycle-safe)."""
    root = pdf.Root.get("/Outlines")
    if not isinstance(root, pikepdf.Dictionary):
        return
    seen: set = set()
    stack = [root.get("/First")]
    budget = 50000
    while stack and budget > 0:
        node = stack.pop()
        if not isinstance(node, pikepdf.Dictionary):
            continue
        ident = node.objgen if node.is_indirect else id(node)
        if ident in seen:
            continue
        seen.add(ident)
        budget -= 1
        yield node
        stack.append(node.get("/Next"))
        stack.append(node.get("/First"))


def _goto_name(holder) -> str | None:
    """The destination name a link annotation or outline item points at, if it is a string one."""
    if not isinstance(holder, pikepdf.Dictionary):
        return None
    d = holder.get("/Dest")
    if d is None:
        a = holder.get("/A")
        if isinstance(a, pikepdf.Dictionary) and a.get("/S") == pikepdf.Name.GoTo:
            d = a.get("/D")
    if isinstance(d, (pikepdf.String, pikepdf.Name)):
        return _text(d)
    return None


def _set_goto_name(holder, name: str) -> None:
    if "/Dest" in holder:
        holder.Dest = pikepdf.String(name)
    elif isinstance(holder.get("/A"), pikepdf.Dictionary):
        holder.A.D = pikepdf.String(name)


def _dest_references(pdf: pikepdf.Pdf) -> dict[str, dict[str, int]]:
    """``{name: {"links": n, "bookmarks": n}}`` for every destination name something points at."""
    refs: dict[str, dict[str, int]] = {}
    for _pno, annot in _link_annots(pdf):
        name = _goto_name(annot)
        if name is not None:
            refs.setdefault(name, {"links": 0, "bookmarks": 0})["links"] += 1
    for item in _outline_items(pdf):
        name = _goto_name(item)
        if name is not None:
            refs.setdefault(name, {"links": 0, "bookmarks": 0})["bookmarks"] += 1
    return refs


def _describe_dests(doc: pymupdf.Document, pdf: pikepdf.Pdf) -> dict[str, Any]:
    entries, legacy, _tree = _collect_dests(pdf)
    pages = _page_index_map(pdf)
    refs = _dest_references(pdf)
    rows = []
    for name in sorted(entries):
        t = _parse_dest_target(pdf, entries[name], pages)
        r = refs.get(name, {"links": 0, "bookmarks": 0})
        row: dict[str, Any] = {
            "name": name,
            "page": (t["page"] + 1) if t["page"] is not None else None,
            **_dest_view(doc, t["page"], t["kind"], t["args"]),
            "links": r["links"],
            "bookmarks": r["bookmarks"],
            "status": "used" if (r["links"] or r["bookmarks"]) else "unused",
            "source": "legacy" if name in legacy else "name-tree",
        }
        if t.get("named"):
            row["alias_of"] = t["named"]
        rows.append(row)
    missing = sorted(n for n in refs if n not in entries)
    return {
        "count": len(rows),
        "destinations": rows,
        "unused": [r["name"] for r in rows if r["status"] == "unused"],
        "dangling": missing,  # referenced by a link/bookmark but not defined
    }


# ---- page labels --------------------------------------------------------------------------

LabelStyle = Literal["D", "R", "r", "A", "a", "none"]
_STYLE_ALIASES = {"d": "D", "decimal": "D", "roman": "r", "letters": "a", "none": "none", "-": "none", "": "none"}


class PageLabelRange(BaseModel):
    start_page: int = Field(ge=1, description="1-based first page of the range")
    style: LabelStyle = "D"
    prefix: str = ""
    first_number: int = Field(default=1, ge=1)


class PageLabelsRequest(_Base):
    mode: Literal["ranges", "roman-front-matter", "clear"] = "ranges"
    ranges: list[PageLabelRange] | str | None = Field(
        default=None,
        description='Ranges, or the compact text form "1:r; 5:D:1; 20:A:Appendix-"',
    )
    front_pages: int = Field(default=1, ge=1, description="roman-front-matter: pages numbered i, ii, iii ...")


def parse_ranges_text(text: str) -> list[PageLabelRange]:
    """Parse ``"1:r; 5:D:1; 20:A:Appendix-"``.

    Items are separated by ``;`` or newlines. Each item is ``start[:style[:first_number[:prefix]]]``.
    With exactly three parts a non-numeric third part is the prefix (``20:A:Appendix-``). Leave the
    first number empty for a numeric prefix (``1:D::2024-``). The prefix is kept verbatim (spaces
    and further ``:`` included); the other parts are trimmed.
    """
    out: list[PageLabelRange] = []
    for raw in re.split(r"[;\n]+", text):
        item = raw.lstrip().rstrip("\r")
        if not item.strip():
            continue
        parts = item.split(":", 3)
        parts[:3] = [p.strip() for p in parts[:3]]
        try:
            start = int(parts[0])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Bad label range {item!r}: start page must be a number") from e
        style: str = "D"
        if len(parts) > 1:
            s = parts[1]
            style = s if s in ("D", "R", "r", "A", "a") else _STYLE_ALIASES.get(s.lower(), "")
            if not style:
                raise HTTPException(
                    status_code=400,
                    detail=f"Bad label style {s!r} in {item!r}: use D, R, r, A, a or none",
                )
        first, prefix = 1, ""
        if len(parts) > 2:
            tok = parts[2]
            if re.fullmatch(r"\d+", tok):
                first = int(tok)
            elif len(parts) == 3:
                prefix = item.split(":", 2)[2]  # verbatim
            elif tok:
                raise HTTPException(status_code=400, detail=f"Bad label range {item!r}: first number must be a number")
        if len(parts) > 3:
            prefix = parts[3]
        if first < 1 or start < 1:
            raise HTTPException(status_code=400, detail=f"Bad label range {item!r}: numbers start at 1")
        out.append(PageLabelRange(start_page=start, style=style, prefix=prefix, first_number=first))  # type: ignore[arg-type]
    return out


def _validate_ranges(ranges: list[PageLabelRange], page_count: int) -> None:
    if not ranges:
        raise HTTPException(status_code=400, detail="Provide at least one label range")
    if ranges[0].start_page != 1:
        raise HTTPException(status_code=400, detail="The first label range must start at page 1")
    for prev, cur in zip(ranges, ranges[1:], strict=False):
        if cur.start_page <= prev.start_page:
            raise HTTPException(
                status_code=400,
                detail=f"Label ranges must have ascending start pages ({prev.start_page} then {cur.start_page})",
            )
    if ranges[-1].start_page > page_count:
        raise HTTPException(status_code=400, detail=f"Range start {ranges[-1].start_page} is beyond the last page")


def _labels_of(doc: pymupdf.Document) -> list[dict[str, Any]]:
    return [{"page": i + 1, "label": doc[i].get_label() or str(i + 1)} for i in range(doc.page_count)]


def _raw_ranges(doc: pymupdf.Document) -> list[dict[str, Any]]:
    out = []
    for r in doc.get_page_labels():
        out.append(
            {
                "start_page": int(r.get("startpage", 0)) + 1,
                "style": r.get("style") or "none",
                "prefix": r.get("prefix", ""),
                "first_number": int(r.get("firstpagenum", 1)),
            }
        )
    return out


@router.get("/page-labels/{file_id}")
def get_page_labels(file_id: str, password: str | None = None):
    """Current label of every page plus the raw ``/PageLabels`` ranges."""
    doc = open_pdf(file_id, password)
    try:
        ranges = _raw_ranges(doc)
        return {"page_count": doc.page_count, "has_labels": bool(ranges), "ranges": ranges, "labels": _labels_of(doc)}
    finally:
        doc.close()


@router.post("/page-labels", response_model=ToolResult)
def set_page_labels(req: PageLabelsRequest):
    """Write ``/PageLabels``: explicit ranges, a roman front-matter preset, or clear."""
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    try:
        if req.mode == "clear":
            ranges: list[PageLabelRange] = []
        elif req.mode == "roman-front-matter":
            if req.front_pages > doc.page_count:
                raise HTTPException(
                    status_code=400,
                    detail=f"front_pages cannot exceed the page count ({doc.page_count})",
                )
            ranges = [PageLabelRange(start_page=1, style="r")]
            if req.front_pages < doc.page_count:
                ranges.append(PageLabelRange(start_page=req.front_pages + 1, style="D", first_number=1))
        else:
            if isinstance(req.ranges, str):
                ranges = parse_ranges_text(req.ranges)
            else:
                ranges = list(req.ranges or [])
            _validate_ranges(ranges, doc.page_count)
        doc.set_page_labels(
            [
                {
                    "startpage": r.start_page - 1,
                    "prefix": r.prefix,
                    "style": "" if r.style == "none" else r.style,
                    "firstpagenum": r.first_number,
                }
                for r in ranges
            ]
        )
        sf = save_doc(doc, with_suffix(store.get(fid).name, "-labeled"))
        n = doc.page_count
        data = {"page_count": n, "ranges": _raw_ranges(doc), "labels": _labels_of(doc)}
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(sf, n)], data=data)


# ---- named destinations ---------------------------------------------------------------------


class DestSpec(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    page: int = Field(ge=1)
    kind: DestKind = "Fit"
    x: float | None = Field(default=None, description="XYZ/FitV: left edge, displayed points from the left")
    y: float | None = Field(default=None, description="XYZ/FitH: top edge, displayed points from the top")
    zoom: float | None = Field(default=None, ge=0, description="XYZ: 1 = 100%, 0/empty = keep the viewer's zoom")


class RenameSpec(BaseModel):
    name: str = Field(min_length=1)
    new_name: str = Field(min_length=1, max_length=255)


class DestinationsRequest(_Base):
    """Add/update destinations (default), or ``action`` remove / rename for the generic form."""

    action: Literal["add", "remove", "rename"] = "add"
    destinations: list[DestSpec] | None = None
    # single-entry shorthand (what the generic form sends)
    name: str | None = None
    page: int | None = Field(default=None, ge=1)
    kind: DestKind = "Fit"
    x: float | None = None
    y: float | None = None
    zoom: float | None = Field(default=None, ge=0)
    # remove
    names: list[str] | str | None = None
    # rename
    new_name: str | None = None
    renames: list[RenameSpec] | None = None


class RemoveDestsRequest(_Base):
    names: list[str] | str


class RenameDestsRequest(_Base):
    renames: list[RenameSpec] | None = None
    name: str | None = None
    new_name: str | None = None


def _check_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Destination names cannot be empty")
    if not name.isprintable() or len(name) > 255:
        raise HTTPException(status_code=400, detail=f"Destination name {name!r} contains unprintable characters")
    return name


def _names_list(names: list[str] | str | None) -> list[str]:
    if names is None:
        return []
    if isinstance(names, str):
        names = re.split(r"[,;\n]+", names)
    return [n.strip() for n in names if n and n.strip()]


@router.get("/destinations/{file_id}")
def list_destinations(file_id: str, password: str | None = None):
    """Every named destination with its page, view and how many links/bookmarks use it."""
    doc = open_pdf(file_id, password)
    try:
        pdf = _pike_open(file_id, password)
        with pdf:
            return _describe_dests(doc, pdf)
    finally:
        doc.close()


def _reopen(path, password: str | None) -> tuple[pymupdf.Document, pikepdf.Pdf]:
    """Open a freshly saved output with both libraries.

    pikepdf saves keep the input's encryption, PyMuPDF saves of a user-password-opened file do not,
    so the password is only offered when the output actually needs one.
    """
    out = pymupdf.open(path)
    if not out.needs_pass:
        return out, pikepdf.open(path)
    out.authenticate(password or "")
    return out, pikepdf.open(path, password=password or "")


def _finish_dests(
    pdf: pikepdf.Pdf, fid: str, password: str | None, extra: dict[str, Any], warnings: list[str]
) -> ToolResult:
    """Save the rewritten document and describe the resulting destinations from the saved copy."""
    sf = _pike_save(pdf, with_suffix(store.get(fid).name, "-destinations"))
    out, saved = _reopen(sf.fs_path, password)
    try:
        report = _describe_dests(out, saved)
        n = out.page_count
    finally:
        saved.close()
        out.close()
    return ToolResult(outputs=[file_out(sf, n)], data={**extra, **report}, warnings=warnings)


def _do_add(doc: pymupdf.Document, pdf: pikepdf.Pdf, specs: list[DestSpec], warnings: list[str]) -> dict[str, Any]:
    entries, legacy, _tree = _collect_dests(pdf)
    if legacy:
        warnings.append(f"{len(legacy)} destination(s) moved from the legacy /Dests dictionary into the name tree")
    added, updated = [], []
    for spec in specs:
        name = _check_name(spec.name)
        page = _page(doc, spec.page)
        left = top = None
        if spec.kind in ("XYZ", "FitH", "FitBH", "FitV", "FitBV"):
            px, py = _to_pdf_point(page, spec.x or 0.0, spec.y or 0.0)
            left = px if spec.x is not None else None
            top = py if spec.y is not None else None
        zoom = spec.zoom if spec.kind == "XYZ" else None
        (updated if name in entries else added).append(name)
        entries[name] = _dest_array(pdf, pdf.pages[spec.page - 1].obj, spec.kind, left, top, zoom)
    _write_dests(pdf, entries)
    return {"added": added, "updated": updated}


def _do_remove(pdf: pikepdf.Pdf, names: list[str], warnings: list[str]) -> dict[str, Any]:
    if not names:
        raise HTTPException(status_code=400, detail="Provide the destination names to remove")
    entries, legacy, _tree = _collect_dests(pdf)
    removed, missing = [], []
    for n in names:
        if n in entries:
            del entries[n]
            removed.append(n)
        else:
            missing.append(n)
    if not removed:
        raise HTTPException(status_code=404, detail=f"No such destination: {', '.join(missing)}")
    refs = _dest_references(pdf)
    for n in removed:
        r = refs.get(n)
        if r:
            warnings.append(f"'{n}' was still used by {r['links']} link(s) and {r['bookmarks']} bookmark(s)")
    if missing:
        warnings.append(f"Not found: {', '.join(missing)}")
    _write_dests(pdf, entries)
    return {"removed": removed}


def _do_rename(pdf: pikepdf.Pdf, renames: list[RenameSpec], warnings: list[str]) -> dict[str, Any]:
    if not renames:
        raise HTTPException(status_code=400, detail="Provide name and new_name")
    entries, _legacy, _tree = _collect_dests(pdf)
    mapping: dict[str, str] = {}
    for r in renames:
        old, new = r.name.strip(), _check_name(r.new_name)
        if old not in entries:
            raise HTTPException(status_code=404, detail=f"No such destination: {old}")
        if new in entries and new != old:
            raise HTTPException(status_code=400, detail=f"A destination named {new!r} already exists")
        mapping[old] = new
    for old, new in mapping.items():
        entries[new] = entries.pop(old)
    relinked = 0
    for _pno, annot in _link_annots(pdf):
        name = _goto_name(annot)
        if name in mapping:
            _set_goto_name(annot, mapping[name])
            relinked += 1
    for item in _outline_items(pdf):
        name = _goto_name(item)
        if name in mapping:
            _set_goto_name(item, mapping[name])
            relinked += 1
    _write_dests(pdf, entries)
    return {"renamed": [{"from": o, "to": n} for o, n in mapping.items()], "references_updated": relinked}


@router.post("/destinations", response_model=ToolResult)
def add_destinations(req: DestinationsRequest):
    """Add or update named destinations (``action`` also allows remove / rename from one form)."""
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    warnings: list[str] = []
    try:
        with _pike_open(fid, req.password) as pdf:
            if req.action == "remove":
                names = _names_list(req.names) or ([req.name.strip()] if req.name else [])
                extra = _do_remove(pdf, names, warnings)
            elif req.action == "rename":
                renames = list(req.renames or [])
                if not renames and req.name and req.new_name:
                    renames.append(RenameSpec(name=req.name, new_name=req.new_name))
                extra = _do_rename(pdf, renames, warnings)
            else:
                specs = list(req.destinations or [])
                if req.name and req.page:
                    specs.append(DestSpec(name=req.name, page=req.page, kind=req.kind, x=req.x, y=req.y, zoom=req.zoom))
                if not specs:
                    raise HTTPException(status_code=400, detail="Provide a destination name and page")
                extra = _do_add(doc, pdf, specs, warnings)
            return _finish_dests(pdf, fid, req.password, extra, warnings)
    finally:
        doc.close()


@router.post("/destinations/remove", response_model=ToolResult)
def remove_destinations(req: RemoveDestsRequest):
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    warnings: list[str] = []
    try:
        with _pike_open(fid, req.password) as pdf:
            extra = _do_remove(pdf, _names_list(req.names), warnings)
            return _finish_dests(pdf, fid, req.password, extra, warnings)
    finally:
        doc.close()


@router.post("/destinations/rename", response_model=ToolResult)
def rename_destinations(req: RenameDestsRequest):
    """Rename destinations and repoint every link and bookmark that used the old name."""
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    warnings: list[str] = []
    try:
        with _pike_open(fid, req.password) as pdf:
            renames = list(req.renames or [])
            if req.name and req.new_name:
                renames.append(RenameSpec(name=req.name, new_name=req.new_name))
            extra = _do_rename(pdf, renames, warnings)
            return _finish_dests(pdf, fid, req.password, extra, warnings)
    finally:
        doc.close()


# ---- links ----------------------------------------------------------------------------------

Rect4 = tuple[float, float, float, float]
LinkKind = Literal["uri", "page", "named", "remote", "mailto"]
BorderStyle = Literal["solid", "dashed", "beveled", "inset", "underline"]
Highlight = Literal["none", "invert", "outline", "push"]
_BS_CODES = {"solid": "S", "dashed": "D", "beveled": "B", "inset": "I", "underline": "U"}
_BS_NAMES = {v: k for k, v in _BS_CODES.items()}
_H_CODES = {"none": "N", "invert": "I", "outline": "O", "push": "P"}
_H_NAMES = {v: k for k, v in _H_CODES.items()}


class LinkStyle(BaseModel):
    border_width: float | None = Field(default=None, ge=0, le=20)
    border_style: BorderStyle | None = None
    border_color: str | None = Field(default=None, description="#rrggbb; empty = no border colour")
    highlight: Highlight | None = None


class LinkSpec(LinkStyle):
    page: int = Field(ge=1)
    rect: Rect4 = Field(description="[x0, y0, x1, y1] in displayed points, top-left origin")
    kind: LinkKind
    # uri
    uri: str | None = None
    # page (GoTo) / remote (GoToR) view
    target_page: int | None = Field(default=None, ge=1)
    fit: Literal["Fit", "XYZ"] = "Fit"
    x: float | None = None
    y: float | None = None
    zoom: float | None = Field(default=None, ge=0)
    # named
    name: str | None = None
    # remote
    file: str | None = None
    remote_name: str | None = Field(default=None, description="Named destination inside the remote file")
    new_window: bool | None = None
    # mailto
    email: str | None = None
    subject: str | None = None
    body: str | None = None


class AddLinksRequest(_Base):
    links: list[LinkSpec] = Field(min_length=1)


class UpdateLinkRequest(LinkStyle, _Base):
    """Edit one link by xref. Destination fields are optional: omit ``kind`` to change appearance only."""

    page: int = Field(ge=1)
    xref: int = Field(ge=1)
    rect: Rect4 | None = None
    kind: LinkKind | None = None
    uri: str | None = None
    target_page: int | None = Field(default=None, ge=1)
    fit: Literal["Fit", "XYZ"] = "Fit"
    x: float | None = None
    y: float | None = None
    zoom: float | None = Field(default=None, ge=0)
    name: str | None = None
    file: str | None = None
    remote_name: str | None = None
    new_window: bool | None = None
    email: str | None = None
    subject: str | None = None
    body: str | None = None


class RemoveLinksRequest(_Base):
    xrefs: list[int] | None = None
    page: int | None = Field(default=None, ge=1, description="Limit the xref search / `all` to this page")
    pages: str | None = Field(default=None, description="With `all`: page selection (default all)")
    all: bool = False


def _mailto_uri(email: str, subject: str | None, body: str | None) -> str:
    email = email.strip()
    if email.lower().startswith("mailto:"):
        email = email[7:]
    if not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[A-Za-z]{2,}(,[^@\s,;]+@[^@\s,;]+\.[A-Za-z]{2,})*", email):
        raise HTTPException(status_code=400, detail=f"{email!r} is not an email address")
    params = []
    if subject:
        params.append("subject=" + quote(subject, safe=""))
    if body:
        params.append("body=" + quote(body, safe=""))
    return "mailto:" + email + ("?" + "&".join(params) if params else "")


def _parse_mailto(uri: str) -> dict[str, Any]:
    rest = uri[7:]
    addr, _, query = rest.partition("?")
    q = parse_qs(query, keep_blank_values=True)
    out: dict[str, Any] = {"email": unquote(addr)}
    for k in ("subject", "body", "cc", "bcc"):
        if k in q:
            out[k] = q[k][0]
    return out


def _link_dict(doc: pymupdf.Document, page: pymupdf.Page, spec: LinkSpec | UpdateLinkRequest, rect: Rect4) -> dict:
    """The PyMuPDF ``insert_link`` dict for a spec (without the appearance keys, applied afterwards)."""
    link: dict[str, Any] = {"from": to_page_space(page, pymupdf.Rect(*rect))}
    kind = spec.kind
    if kind == "uri":
        if not spec.uri or not spec.uri.strip():
            raise HTTPException(status_code=400, detail="A uri link needs 'uri'")
        uri = spec.uri.strip()
        if re.match(r"^www\.", uri, re.I):
            uri = "https://" + uri
        link.update(kind=pymupdf.LINK_URI, uri="about:blank", _value=uri)
    elif kind == "mailto":
        if not spec.email:
            raise HTTPException(status_code=400, detail="A mailto link needs 'email'")
        link.update(kind=pymupdf.LINK_URI, uri="about:blank", _value=_mailto_uri(spec.email, spec.subject, spec.body))
    elif kind == "page":
        if not spec.target_page:
            raise HTTPException(status_code=400, detail="A page link needs 'target_page'")
        _page(doc, spec.target_page)
        link.update(kind=pymupdf.LINK_GOTO, page=spec.target_page - 1, to=pymupdf.Point(0, 0), zoom=0.0)
    elif kind == "named":
        if not spec.name or not spec.name.strip():
            raise HTTPException(status_code=400, detail="A named link needs 'name'")
        link.update(kind=pymupdf.LINK_NAMED, name="placeholder", _value=spec.name.strip())
    elif kind == "remote":
        if not spec.file or not spec.file.strip():
            raise HTTPException(status_code=400, detail="A remote link needs 'file'")
        if not spec.target_page and not spec.remote_name:
            raise HTTPException(status_code=400, detail="A remote link needs 'target_page' or 'remote_name'")
        link.update(
            kind=pymupdf.LINK_GOTOR,
            file="placeholder.pdf",
            page=max(0, (spec.target_page or 1) - 1),
            to=pymupdf.Point(0, 0),
            zoom=0.0,
            _value=spec.file.strip(),
        )
    return link


def _fix_destination(doc: pymupdf.Document, xref: int, spec: LinkSpec | UpdateLinkRequest, value: str | None) -> None:
    """Write the real target over the placeholder ``insert_link`` was given.

    PyMuPDF pastes strings into its annotation templates unescaped, so every user string (URI,
    destination name, file name) is written here as a hex string instead. This also writes what
    the templates cannot express: /Fit views, ``null`` (keep current) XYZ coordinates, remote
    named destinations and /NewWindow.
    """
    if spec.kind in ("uri", "mailto") and value is not None:
        doc.xref_set_key(xref, "A/URI", _uri_string(value))
    elif spec.kind == "named" and value is not None:
        doc.xref_set_key(xref, "A/D", _pdf_string(value))
    elif spec.kind == "page" and spec.target_page:
        page_ref = f"{doc.page_xref(spec.target_page - 1)} 0 R"
        if spec.fit == "Fit":
            doc.xref_set_key(xref, "A/D", f"[{page_ref} /Fit]")
        else:
            target = doc[spec.target_page - 1]
            px, py = _to_pdf_point(target, spec.x or 0.0, spec.y or 0.0)
            left = px if spec.x is not None else None
            top = py if spec.y is not None else None
            view = f"/XYZ {_num_or_null(left)} {_num_or_null(top)} {_num_or_null(spec.zoom or None)}"
            doc.xref_set_key(xref, "A/D", f"[{page_ref} {view}]")
    elif spec.kind == "remote":
        if value is not None:
            fs = _pdf_string(value)
            doc.xref_set_key(xref, "A/F", f"<</Type/Filespec/F {fs}/UF {fs}>>")
        rp = (spec.target_page or 1) - 1
        if spec.remote_name:
            doc.xref_set_key(xref, "A/D", _pdf_string(spec.remote_name))
        elif spec.fit == "Fit":
            doc.xref_set_key(xref, "A/D", f"[{rp} /Fit]")
        else:
            # The remote page's size is unknown here, so x/y are that page's PDF user-space values.
            view = f"/XYZ {_num_or_null(spec.x)} {_num_or_null(spec.y)} {_num_or_null(spec.zoom or None)}"
            doc.xref_set_key(xref, "A/D", f"[{rp} {view}]")
        if spec.new_window is not None:
            doc.xref_set_key(xref, "A/NewWindow", "true" if spec.new_window else "false")


def _apply_style(doc: pymupdf.Document, xref: int, style: LinkStyle, defaults: bool) -> None:
    """Write /Border, /BS, /C and /H. With ``defaults`` unset fields fall back to an invisible border."""
    width = style.border_width if style.border_width is not None else (0.0 if defaults else None)
    bstyle = style.border_style or ("solid" if defaults else None)
    if width is not None:
        doc.xref_set_key(xref, "Border", f"[0 0 {_fmt(width)}]")
        bs = f"<</W {_fmt(width)} /S /{_BS_CODES[bstyle or 'solid']}"
        if (bstyle or "solid") == "dashed":
            bs += " /D [3 3]"
        doc.xref_set_key(xref, "BS", bs + ">>")
    elif bstyle is not None:
        bs = f"/S /{_BS_CODES[bstyle]}" + (" /D [3 3]" if bstyle == "dashed" else "")
        cur = doc.xref_get_key(xref, "BS/W")
        w = cur[1] if cur[0] in ("int", "float") else "1"
        doc.xref_set_key(xref, "BS", f"<</W {w} {bs}>>")
    if style.border_color is not None:
        if style.border_color.strip() == "":
            doc.xref_set_key(xref, "C", "[]")
        else:
            try:
                rgb = hex_to_rgb(style.border_color)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from e
            if rgb:
                doc.xref_set_key(xref, "C", "[" + " ".join(_fmt(round(c, 4)) for c in rgb) + "]")
    elif defaults and width:
        doc.xref_set_key(xref, "C", "[0 0 1]")
    if style.highlight is not None:
        doc.xref_set_key(xref, "H", "/" + _H_CODES[style.highlight])


_STYLE_KEYS = ("Border", "BS", "C", "H")


def _annot_xrefs(doc: pymupdf.Document, page: pymupdf.Page) -> list[int]:
    """Object numbers in the page's ``/Annots`` array (works without reloading the page)."""
    kind, val = doc.xref_get_key(page.xref, "Annots")
    if kind == "xref":
        val = doc.xref_object(int(val.split()[0]), compressed=True)
    if kind not in ("array", "xref"):
        return []
    return [int(m) for m in re.findall(r"(\d+) 0 R", val)]


def _insert_link(doc: pymupdf.Document, pno: int, spec: LinkSpec | UpdateLinkRequest, rect: Rect4) -> int:
    """Insert one link and return the xref of the new annotation."""
    page = _page(doc, pno)
    before = set(_annot_xrefs(doc, page))
    link = _link_dict(doc, page, spec, rect)
    value = link.pop("_value", None)
    page.insert_link(link)
    new = [x for x in _annot_xrefs(doc, page) if x not in before]
    if not new:
        raise HTTPException(status_code=500, detail="Link annotation was not created")
    xref = new[-1]
    _fix_destination(doc, xref, spec, value)
    _apply_style(doc, xref, spec, defaults=True)
    return xref


def _describe_link(doc: pymupdf.Document, pdf: pikepdf.Pdf, pno: int, annot, pages, fitz_links: dict) -> dict:
    """One row of the links report: kind, human target and appearance."""
    page = doc[pno]
    xref = annot.objgen[0] if annot.is_indirect else 0
    item: dict[str, Any] = {"page": pno + 1, "xref": xref, "kind": "none", "target": ""}
    fl = fitz_links.get(xref)
    if fl is not None:
        item["rect"] = [round(v, 2) for v in pymupdf.Rect(fl["from"]).normalize()]
    else:
        try:
            r = pymupdf.Rect(*[float(v) for v in annot.Rect]) * page.transformation_matrix
            item["rect"] = [round(v, 2) for v in from_page_space(page, r.normalize())]
        except Exception:  # noqa: BLE001
            item["rect"] = None
    action = annot.get("/A")
    dest = annot.get("/Dest")
    s = _text(action.get("/S")) if isinstance(action, pikepdf.Dictionary) else None
    if dest is not None or s == "GoTo":
        d = dest if dest is not None else action.get("/D")
        t = _parse_dest_target(pdf, d, pages)
        if t["kind"] == "named":
            item.update(kind="named", name=t["named"], target=f"#{t['named']}")
            entries, _l, _t = _collect_dests(pdf)
            if t["named"] in entries:
                rt = _parse_dest_target(pdf, entries[t["named"]], pages)
                if rt["page"] is not None:
                    item["target_page"] = rt["page"] + 1
            else:
                item["status"] = "dangling"
        else:
            item["kind"] = "page"
            if t["page"] is not None:
                item["target_page"] = t["page"] + 1
                item["target"] = f"page {t['page'] + 1}"
            item["view"] = _dest_view(doc, t["page"], t["kind"], t["args"])
    elif s == "URI":
        uri = _text(action.get("/URI")) or ""
        if uri.lower().startswith("mailto:"):
            item.update(kind="mailto", uri=uri, target=uri, **_parse_mailto(uri))
        else:
            item.update(kind="uri", uri=uri, target=uri)
    elif s == "GoToR":
        f = action.get("/F")
        fname = _text(f) if not isinstance(f, pikepdf.Dictionary) else (_text(f.get("/UF")) or _text(f.get("/F")))
        t = _parse_dest_target(pdf, action.get("/D"), pages)
        item.update(kind="remote", file=fname or "")
        if t["kind"] == "named":
            item["remote_name"] = t["named"]
            item["target"] = f"{fname} #{t['named']}"
        else:
            rp = t.get("remote_page")
            if rp is not None:
                item["target_page"] = rp + 1
            item["target"] = f"{fname} page {rp + 1}" if rp is not None else str(fname)
        nw = action.get("/NewWindow")
        if nw is not None:
            item["new_window"] = bool(nw)
    elif s == "Launch":
        f = action.get("/F")
        fname = _text(f) if not isinstance(f, pikepdf.Dictionary) else (_text(f.get("/UF")) or _text(f.get("/F")))
        item.update(kind="launch", file=fname or "", target=fname or "")
    elif s == "JavaScript":
        js = action.get("/JS")
        code = _text(js) if not isinstance(js, pikepdf.Stream) else js.read_bytes().decode("latin-1", "replace")
        item.update(kind="javascript", target=(code or "")[:200])
    elif s == "Named":
        item.update(kind="action", target=_text(action.get("/N")) or "")
    elif s:
        item.update(kind=s.lower(), target=s)
    # appearance
    width = None
    bs = annot.get("/BS")
    border = annot.get("/Border")
    if isinstance(bs, pikepdf.Dictionary):
        width = _num(bs.get("/W"))
        st = _text(bs.get("/S"))
        item["border_style"] = _BS_NAMES.get(st or "S", "solid")
    elif isinstance(border, pikepdf.Array) and len(border) >= 3:
        width = _num(border[2])
    item["border_width"] = 1.0 if width is None else width
    c = annot.get("/C")
    if isinstance(c, pikepdf.Array) and len(c) == 3:
        item["border_color"] = int_to_hex(
            (int(round(float(c[0]) * 255)) << 16) | (int(round(float(c[1]) * 255)) << 8) | int(round(float(c[2]) * 255))
        )
    item["highlight"] = _H_NAMES.get(_text(annot.get("/H")) or "I", "invert")
    return item


def _all_links(doc: pymupdf.Document, pdf: pikepdf.Pdf) -> list[dict]:
    pages = _page_index_map(pdf)
    out = []
    for pno, annot in _link_annots(pdf):
        fitz_links = {ln.get("xref"): ln for ln in doc[pno].get_links()}
        out.append(_describe_link(doc, pdf, pno, annot, pages, fitz_links))
    return out


@router.get("/links/{file_id}")
def list_links(file_id: str, password: str | None = None):
    """Every link with its kind (uri, mailto, page, named, remote, launch, javascript, action) and target."""
    doc = open_pdf(file_id, password)
    try:
        with _pike_open(file_id, password) as pdf:
            links = _all_links(doc, pdf)
        kinds: dict[str, int] = {}
        for ln in links:
            kinds[ln["kind"]] = kinds.get(ln["kind"], 0) + 1
        return {"count": len(links), "kinds": kinds, "links": links}
    finally:
        doc.close()


def _links_result(
    doc: pymupdf.Document,
    fid: str,
    password: str | None,
    suffix: str,
    extra: dict[str, Any],
    xrefs: list[int] | None,
) -> ToolResult:
    # garbage=0: no object renumbering, so the xrefs reported here stay valid for follow-up calls
    sf = save_doc(doc, with_suffix(store.get(fid).name, suffix), garbage=0)
    n = doc.page_count
    out, saved = _reopen(sf.fs_path, password)
    try:
        links = _all_links(out, saved)
    finally:
        saved.close()
        out.close()
    if xrefs is not None:
        links = [ln for ln in links if ln["xref"] in xrefs]
    return ToolResult(outputs=[file_out(sf, n)], data={**extra, "links": links})


@router.post("/links", response_model=ToolResult)
def add_links(req: AddLinksRequest):
    """Add link annotations: uri, mailto, page (Fit/XYZ), named destination or remote file."""
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    try:
        xrefs = [_insert_link(doc, spec.page, spec, spec.rect) for spec in req.links]
        return _links_result(doc, fid, req.password, "-links", {"created": len(xrefs), "xrefs": xrefs}, xrefs)
    finally:
        doc.close()


@router.post("/links/update", response_model=ToolResult)
def update_link(req: UpdateLinkRequest):
    """Change a link's destination and/or appearance. Changing the destination recreates the annotation."""
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    try:
        page = _page(doc, req.page)
        old = next((ln for ln in page.get_links() if ln.get("xref") == req.xref), None)
        if old is None:
            raise HTTPException(status_code=404, detail=f"No link with xref {req.xref} on page {req.page}")
        if req.kind is not None:
            rect = req.rect or tuple(pymupdf.Rect(old["from"]).normalize())  # type: ignore[assignment]
            # keep the old appearance unless the request overrides it
            kept = {k: doc.xref_get_key(req.xref, k) for k in _STYLE_KEYS}
            page.delete_link(old)
            xref = _insert_link(doc, req.page, req, rect)  # type: ignore[arg-type]
            for k, (typ, val) in kept.items():
                doc.xref_set_key(xref, k, val if typ != "null" else "null")
            _apply_style(doc, xref, req, defaults=False)
        else:
            xref = req.xref
            if req.rect is not None:
                r = to_page_space(page, pymupdf.Rect(*req.rect)) * ~page.transformation_matrix
                r = pymupdf.Rect(r).normalize()
                doc.xref_set_key(xref, "Rect", "[" + " ".join(_fmt(round(v, 3)) for v in r) + "]")
            _apply_style(doc, xref, req, defaults=False)
        return _links_result(doc, fid, req.password, "-links", {"updated": 1, "xref": xref}, [xref])
    finally:
        doc.close()


@router.post("/links/remove", response_model=ToolResult)
def remove_links(req: RemoveLinksRequest):
    """Remove links by xref, or every link on the selected pages with ``all``."""
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    try:
        removed = 0
        if req.all:
            idx = [req.page - 1] if req.page else _pages(doc, req.pages)
            for i in idx:
                page = doc[i]
                for ln in page.get_links():
                    page.delete_link(ln)
                    removed += 1
        else:
            wanted = set(req.xrefs or [])
            if not wanted:
                raise HTTPException(status_code=400, detail="Provide xrefs, or all=true")
            idx = [req.page - 1] if req.page else range(doc.page_count)
            for i in idx:
                if i < 0 or i >= doc.page_count:
                    raise HTTPException(status_code=400, detail=f"Page {i + 1} out of range")
                page = doc[i]
                for ln in page.get_links():
                    if ln.get("xref") in wanted:
                        page.delete_link(ln)
                        wanted.discard(ln.get("xref"))
                        removed += 1
            if removed == 0:
                raise HTTPException(status_code=404, detail="None of the given links were found")
        return _links_result(doc, fid, req.password, "-links", {"removed": removed}, None)
    finally:
        doc.close()


# ---- auto-link ------------------------------------------------------------------------------

_URL_RE = re.compile(r"(?:https?://|ftp://|www\.)[^\s<>\"'()\[\]{}]+", re.I)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_TRAIL = ".,;:!?'\""


class AutoLinkRequest(_Base):
    pages: str = "all"
    urls: bool = True
    emails: bool = True
    underline: bool = Field(default=False, description="Draw an underline border under each new link")
    color: str = "#1a56db"
    highlight: Highlight = "invert"


def _trim(match: str) -> str:
    s = match.rstrip(_TRAIL)
    # drop an unbalanced trailing ')' as in "(see https://x.y/a)"
    while s.endswith(")") and s.count("(") < s.count(")"):
        s = s[:-1]
    return s


def _find_targets(text: str, urls: bool, emails: bool) -> list[tuple[str, str, str]]:
    """``(matched_text, kind, uri)`` for every URL / email inside one word token."""
    found: list[tuple[str, str, str]] = []
    if urls:
        for m in _URL_RE.finditer(text):
            s = _trim(m.group(0))
            if len(s) < 5:
                continue
            uri = s if "://" in s else "https://" + s
            found.append((s, "uri", uri))
    if emails:
        for m in _EMAIL_RE.finditer(text):
            e = m.group(0)
            if any(e in f[0] for f in found):
                continue  # an email inside a URL (e.g. a query string): the URL wins
            found.append((e, "mailto", "mailto:" + e))
    return found


@router.post("/autolink", response_model=ToolResult)
def autolink(req: AutoLinkRequest):
    """Turn URLs and email addresses found in the page text into clickable links."""
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    try:
        if not req.urls and not req.emails:
            raise HTTPException(status_code=400, detail="Enable URLs and/or email addresses")
        try:
            rgb = hex_to_rgb(req.color) or (0, 0, 1)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        created: list[dict[str, Any]] = []
        skipped = 0
        for i in _pages(doc, req.pages):
            page = doc[i]
            existing = [to_page_space(page, pymupdf.Rect(ln["from"])) for ln in page.get_links()]
            for w in page.get_text("words"):
                token = w[4]
                if "@" not in token and "." not in token:
                    continue
                for text, kind, uri in _find_targets(token, req.urls, req.emails):
                    word_rect = pymupdf.Rect(w[:4])
                    hits = page.search_for(text, clip=word_rect) if text != token else []
                    rect = hits[0] if hits else word_rect
                    if rect.is_empty or any((rect & e).get_area() > 0.5 * rect.get_area() for e in existing):
                        skipped += 1
                        continue
                    before = set(_annot_xrefs(doc, page))
                    page.insert_link({"from": rect, "kind": pymupdf.LINK_URI, "uri": "about:blank"})
                    xref = [x for x in _annot_xrefs(doc, page) if x not in before][-1]
                    doc.xref_set_key(xref, "A/URI", _uri_string(uri))
                    if req.underline:
                        doc.xref_set_key(xref, "Border", "[0 0 1]")
                        doc.xref_set_key(xref, "BS", "<</W 1 /S /U>>")
                        doc.xref_set_key(xref, "C", "[" + " ".join(_fmt(round(c, 4)) for c in rgb) + "]")
                    else:
                        doc.xref_set_key(xref, "Border", "[0 0 0]")
                    doc.xref_set_key(xref, "H", "/" + _H_CODES[req.highlight])
                    existing.append(rect)
                    created.append(
                        {
                            "page": i + 1,
                            "kind": kind,
                            "text": text,
                            "target": uri,
                            "rect": [round(v, 2) for v in from_page_space(page, rect)],
                        }
                    )
        sf = save_doc(doc, with_suffix(store.get(fid).name, "-autolinked"), garbage=0)
        n = doc.page_count
    finally:
        doc.close()
    return ToolResult(
        outputs=[file_out(sf, n)],
        data={"created": len(created), "skipped_existing": skipped, "links": created},
    )


# ---- articles (threads and beads) -------------------------------------------------------------------
#
# An article is a ``/Thread`` in the catalog's ``/Threads`` array: ``<< /Type /Thread /F first-bead
# /I << /Title (...) >> >>``. Its beads are ``<< /Type /Bead /T thread /N next /V previous /P page
# /R [x0 y0 x1 y1] >>`` in PDF user space, linked into a circle (the last bead's /N is the first, the
# first bead's /V the last). Each page lists the beads on it in its ``/B`` array.

TOOL_TIERS["articles"] = "plus"
TOOL_LABELS["articles"] = "Article threads"
ROUTE_TOOLS[("POST", "/api/navigation/articles")] = "articles"
ROUTE_TOOLS[("PUT", "/api/navigation/articles/{index}")] = "articles"
ROUTE_TOOLS[("DELETE", "/api/navigation/articles/{index}")] = "articles"
# Reading articles is free, like the GET; the POST form keeps a PDF password out of the URL.
TOOL_TIERS["list-articles"] = "free"
TOOL_LABELS["list-articles"] = "Reading article threads"
ROUTE_TOOLS[("POST", "/api/navigation/articles/list")] = "list-articles"
NON_TASK_TOOLS.add("list-articles")
FEATURES["plus"].append("Article threads: draw reading-order boxes across pages and follow them in the viewer")

_MAX_BEADS = 2000
_MAX_THREADS = 2000


class BeadSpec(BaseModel):
    page: int = Field(ge=1)
    rect: Rect4 = Field(description="[x0, y0, x1, y1] in displayed points, top-left origin")


class ArticleCreateRequest(_Base):
    title: str = Field(default="", max_length=500)
    beads: list[BeadSpec] = Field(min_length=1, max_length=_MAX_BEADS)


class ArticleUpdateRequest(_Base):
    title: str | None = Field(default=None, max_length=500)
    beads: list[BeadSpec] | None = Field(default=None, min_length=1, max_length=_MAX_BEADS)


class ArticleDeleteRequest(_Base):
    pass


def _thread_beads(thread) -> list:
    """The beads of a thread in reading order (following /N from /F, guarded against bad cycles)."""
    first = thread.get("/F")
    if not isinstance(first, pikepdf.Dictionary):
        return []
    out = []
    seen: set[tuple[int, int]] = set()
    bead = first
    while isinstance(bead, pikepdf.Dictionary) and len(out) < _MAX_BEADS:
        key = bead.objgen if bead.is_indirect else (0, id(bead))
        if key in seen:
            break
        seen.add(key)
        out.append(bead)
        bead = bead.get("/N")
    return out


def _threads(pdf: pikepdf.Pdf) -> list:
    arr = pdf.Root.get("/Threads")
    if not isinstance(arr, pikepdf.Array):
        return []
    return [t for t in list(arr)[:_MAX_THREADS] if isinstance(t, pikepdf.Dictionary)]


def _thread_at(pdf: pikepdf.Pdf, index: int):
    threads = _threads(pdf)
    if index < 0 or index >= len(threads):
        raise HTTPException(status_code=404, detail=f"No article {index}")
    return threads[index]


def _display_rect(page: pymupdf.Page, r) -> list[float]:
    vals = [_num(v) or 0.0 for v in list(r)[:4]] if isinstance(r, pikepdf.Array) else [0.0, 0.0, 0.0, 0.0]
    while len(vals) < 4:
        vals.append(0.0)
    ax, ay = _from_pdf_point(page, vals[0], vals[1])
    bx, by = _from_pdf_point(page, vals[2], vals[3])
    xs, ys = [ax or 0.0, bx or 0.0], [ay or 0.0, by or 0.0]
    return [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]


def _describe_articles(doc: pymupdf.Document, pdf: pikepdf.Pdf) -> list[dict[str, Any]]:
    pages = _page_index_map(pdf)
    out = []
    for i, thread in enumerate(_threads(pdf)):
        info = thread.get("/I")
        info = info if isinstance(info, pikepdf.Dictionary) else pikepdf.Dictionary()
        beads = []
        for bead in _thread_beads(thread):
            p = bead.get("/P")
            pno = pages.get(p.objgen) if isinstance(p, pikepdf.Dictionary) and p.is_indirect else None
            if pno is None:
                continue
            beads.append({"page": pno + 1, "rect": _display_rect(doc[pno], bead.get("/R"))})
        out.append(
            {
                "index": i,
                "title": _text(info.get("/Title")) or "",
                "author": _text(info.get("/Author")) or "",
                "subject": _text(info.get("/Subject")) or "",
                "beads": beads,
            }
        )
    return out


class ArticleListRequest(BaseModel):
    file_id: str
    password: str | None = None


@router.post("/articles/list")
def post_list_articles(req: ArticleListRequest):
    """``GET /articles/{file_id}`` with the password in the body (kept out of URLs and logs)."""
    return list_articles(req.file_id, req.password)


@router.get("/articles/{file_id}")
def list_articles(file_id: str, password: str | None = None):
    """Every article thread with its title and its beads (page + displayed rect) in reading order."""
    doc = open_pdf(file_id, password)
    try:
        with _pike_open(file_id, password) as pdf:
            articles = _describe_articles(doc, pdf)
    finally:
        doc.close()
    return {"count": len(articles), "articles": articles}


def _pdf_rect(doc: pymupdf.Document, spec: BeadSpec) -> list[float]:
    page = _page(doc, spec.page)
    x0, y0, x1, y1 = spec.rect
    vis = pymupdf.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)) & page.rect
    if vis.is_empty or vis.width < 1 or vis.height < 1:
        raise HTTPException(status_code=400, detail=f"Article box on page {spec.page} is empty or off the page")
    ax, ay = _to_pdf_point(page, vis.x0, vis.y0)
    bx, by = _to_pdf_point(page, vis.x1, vis.y1)
    return [round(min(ax, bx), 3), round(min(ay, by), 3), round(max(ax, bx), 3), round(max(ay, by), 3)]


def _unlink_beads(pdf: pikepdf.Pdf, beads: list) -> None:
    """Remove beads from every page's /B array (dropping /B when it empties) and break their links."""
    gone = {b.objgen for b in beads if b.is_indirect}
    for pg in pdf.pages:
        arr = pg.obj.get("/B")
        if not isinstance(arr, pikepdf.Array):
            continue
        kept = [b for b in arr if not (isinstance(b, pikepdf.Object) and b.is_indirect and b.objgen in gone)]
        if not kept:
            del pg.obj["/B"]
        elif len(kept) != len(arr):
            pg.obj.B = pikepdf.Array(kept)
    for b in beads:  # nothing keeps the stale beads reachable, so qpdf drops them on save
        for key in ("/N", "/V", "/T", "/P"):
            if key in b:
                del b[key]


def _link_beads(pdf: pikepdf.Pdf, doc: pymupdf.Document, thread, specs: list[BeadSpec]) -> None:
    """Build a circular bead list for ``thread`` and register each bead in its page's /B."""
    rects = [_pdf_rect(doc, s) for s in specs]
    beads = []
    for spec, rect in zip(specs, rects, strict=True):
        page = pdf.pages[spec.page - 1].obj
        bead = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Bead, T=thread, P=page, R=pikepdf.Array(rect)))
        beads.append(bead)
        arr = page.get("/B")
        if not isinstance(arr, pikepdf.Array):
            page.B = pikepdf.Array([bead])
        else:
            arr.append(bead)
    n = len(beads)
    for i, bead in enumerate(beads):
        bead.N = beads[(i + 1) % n]
        bead.V = beads[(i - 1) % n]
    thread.F = beads[0]


def _articles_result(sf, password: str | None, extra: dict[str, Any]) -> ToolResult:
    doc = open_pdf(sf.file_id, password)
    try:
        with _pike_open(sf.file_id, password) as pdf:
            articles = _describe_articles(doc, pdf)
        n = doc.page_count
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(sf, n)], data={**extra, "articles": articles})


@router.post("/articles", response_model=ToolResult)
def create_article(req: ArticleCreateRequest):
    """Add an article thread whose beads follow the boxes in the order given."""
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    try:
        with _pike_open(fid, req.password) as pdf:
            count = len(_threads(pdf))
            if count >= _MAX_THREADS:
                raise HTTPException(status_code=400, detail="This PDF has too many articles")
            title = req.title.strip() or f"Article {count + 1}"
            thread = pdf.make_indirect(
                pikepdf.Dictionary(Type=pikepdf.Name.Thread, I=pikepdf.Dictionary(Title=pikepdf.String(title)))
            )
            _link_beads(pdf, doc, thread, req.beads)
            arr = pdf.Root.get("/Threads")
            if not isinstance(arr, pikepdf.Array):
                pdf.Root.Threads = pikepdf.Array([thread])
            else:
                arr.append(thread)
            index = len(_threads(pdf)) - 1
            sf = _pike_save(pdf, with_suffix(store.get(fid).name, "-articles"))
    finally:
        doc.close()
    return _articles_result(sf, req.password, {"index": index, "title": title})


@router.put("/articles/{index}", response_model=ToolResult)
def update_article(index: int, req: ArticleUpdateRequest):
    """Retitle an article and/or replace its beads (stale beads leave their pages' /B arrays)."""
    if req.title is None and req.beads is None:
        raise HTTPException(status_code=400, detail="Nothing to change: give a title or beads")
    fid = req.fid()
    doc = open_pdf(fid, req.password)
    try:
        with _pike_open(fid, req.password) as pdf:
            thread = _thread_at(pdf, index)
            if req.title is not None:
                info = thread.get("/I")
                if not isinstance(info, pikepdf.Dictionary):
                    info = pikepdf.Dictionary()
                    thread.I = info
                info.Title = pikepdf.String(req.title.strip() or f"Article {index + 1}")
            if req.beads is not None:
                _unlink_beads(pdf, _thread_beads(thread))
                _link_beads(pdf, doc, thread, req.beads)
            sf = _pike_save(pdf, with_suffix(store.get(fid).name, "-articles"))
    finally:
        doc.close()
    return _articles_result(sf, req.password, {"index": index})


@router.delete("/articles/{index}", response_model=ToolResult)
def delete_article(index: int, req: ArticleDeleteRequest):
    """Remove an article thread and its beads from every page."""
    fid = req.fid()
    with _pike_open(fid, req.password) as pdf:
        thread = _thread_at(pdf, index)
        _unlink_beads(pdf, _thread_beads(thread))
        remaining = [t for i, t in enumerate(_threads(pdf)) if i != index]
        if remaining:
            pdf.Root.Threads = pikepdf.Array(remaining)
        elif "/Threads" in pdf.Root:
            del pdf.Root["/Threads"]
        sf = _pike_save(pdf, with_suffix(store.get(fid).name, "-articles"))
    return _articles_result(sf, req.password, {"deleted": index})
