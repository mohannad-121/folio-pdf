"""Accessibility remediation (Acrobat "Prepare for accessibility"): auto-tag, tags tree editing, reading
order, alt text, table headers, artifacts, document language/title and tag removal.

PDF mechanics in brief. A *tagged* PDF has ``/Root /MarkInfo << /Marked true >>`` and a logical structure
tree ``/Root /StructTreeRoot``. The tree's nodes are structure elements
``<< /Type /StructElem /S /P /P <parent> /Pg <page> /K [...] >>`` whose ``/K`` kids are other elements,
marked-content ids (an integer, or an ``/MCR`` dictionary when the content lives in a form XObject
``/Stm``) or object references (``/OBJR``, for annotations). The page content stream wraps the painting
operators of each piece of content in ``/P << /MCID 3 >> BDC ... EMC``; the integer MCID is unique per
content stream. The reverse map content -> element is the ``/ParentTree`` number tree: each page carries
``/StructParents k`` and ``ParentTree[k]`` is an array indexed by MCID; each tagged annotation carries
``/StructParent k`` and ``ParentTree[k]`` is its element. Content that is not real content (running
headers, page numbers, rules, backgrounds) is wrapped in ``/Artifact BMC`` / ``/Artifact << ... >> BDC``
instead and has no element. Reading order is simply the depth-first order of the tree.

Auto-tag analyses each page with PyMuPDF (text spans with fonts and sizes, tables), interprets the page
content stream with pikepdf (tracking the CTM and text matrices so every text-showing operator, image
``Do`` and path gets a page position), maps every painting operator onto the logical element it belongs
to, and rewrites the stream with ``BDC``/``EMC`` pairs around runs of operators. Nothing else in the
stream changes, so the page renders exactly as before. All bounding boxes this module reports are PDF
points from the top-left of the unrotated page (PyMuPDF's coordinate space).

Element ids are paths of ``/K`` indexes from the StructTreeRoot (``"0.3.1"``); untagged images are
addressed as ``img:<page>:<operator index>``. Ids refer to the file they were read from, so re-read the
tags after every edit.
"""

from __future__ import annotations

import base64
import math
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from dataclasses import replace as dc_replace
from typing import Any, Literal

import pikepdf
import pymupdf
from fastapi import APIRouter, HTTPException
from pikepdf import Array, Dictionary, Name, Operator, String
from pydantic import BaseModel, Field, model_validator

from ..pdfutil import file_out, require_pdf, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import StoredFile, store

router = APIRouter(prefix="/api/a11y", tags=["a11y"])

# ---- plan gating (merged into app.plans at import time) ----------------------------------------

TOOL_TIERS: dict[str, str] = {
    "a11y-autotag": "pro",
    "a11y-tags": "pro",
    "a11y-tags-edit": "pro",
    "a11y-reading-order": "pro",
    "a11y-alt-text": "pro",
    "a11y-link-alt": "pro",
    "a11y-table-headers": "pro",
    "a11y-artifacts": "pro",
    "a11y-document": "pro",
    "a11y-remove-tags": "pro",
    "a11y-figures": "pro",
    "a11y-table-spans": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "a11y-autotag": "Auto-tag PDF for accessibility",
    "a11y-tags": "Accessibility tags report",
    "a11y-tags-edit": "Edit accessibility tags",
    "a11y-reading-order": "Accessibility reading order",
    "a11y-alt-text": "Figure alternate text",
    "a11y-link-alt": "Link descriptions",
    "a11y-table-headers": "Accessible table headers",
    "a11y-artifacts": "Mark content as artifacts",
    "a11y-document": "Accessibility document properties",
    "a11y-remove-tags": "Remove accessibility tags",
    "a11y-figures": "Accessibility figures list",
    "a11y-table-spans": "Accessible table cell spans",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/a11y/autotag"): "a11y-autotag",
    ("POST", "/api/a11y/tags"): "a11y-tags",
    ("POST", "/api/a11y/tags/edit"): "a11y-tags-edit",
    ("POST", "/api/a11y/reading-order"): "a11y-reading-order",
    ("POST", "/api/a11y/reading-order/auto"): "a11y-reading-order",
    ("POST", "/api/a11y/figures"): "a11y-figures",
    ("POST", "/api/a11y/alt-text"): "a11y-alt-text",
    ("POST", "/api/a11y/links/alt"): "a11y-link-alt",
    ("POST", "/api/a11y/tables/headers"): "a11y-table-headers",
    ("POST", "/api/a11y/tables/spans"): "a11y-table-spans",
    ("POST", "/api/a11y/artifacts"): "a11y-artifacts",
    ("POST", "/api/a11y/document"): "a11y-document",
    ("POST", "/api/a11y/remove-tags"): "a11y-remove-tags",
    # read-only reports: gated like their POST twins (GETs never count as daily tasks)
    ("GET", "/api/a11y/tags/{file_id}"): "a11y-tags",
    ("GET", "/api/a11y/figures/{file_id}"): "a11y-figures",
    ("GET", "/api/a11y/links/{file_id}"): "a11y-tags",
    ("GET", "/api/a11y/reading-order/{file_id}/{page}"): "a11y-reading-order",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = {"a11y-tags", "a11y-figures"}
FEATURES: dict[str, list[str]] = {
    "pro": [
        "Accessibility remediation: auto-tag, reading order, alt text, table headers, artifacts, language and title"
    ],
}

# ---- constants -------------------------------------------------------------------------------

STANDARD_TYPES = {
    "Document", "DocumentFragment", "Part", "Art", "Sect", "Div", "BlockQuote", "Caption", "TOC", "TOCI",
    "Index", "NonStruct", "Private", "Aside", "Title", "FENote", "Sub", "P", "H", "H1", "H2", "H3", "H4",
    "H5", "H6", "L", "LI", "Lbl", "LBody", "Table", "TR", "TH", "TD", "THead", "TBody", "TFoot", "Span",
    "Quote", "Note", "Reference", "BibEntry", "Code", "Link", "Annot", "Ruby", "RB", "RT", "RP", "Warichu",
    "WT", "WP", "Figure", "Formula", "Form", "Em", "Strong", "Artifact",
}  # fmt: skip
GROUPING_TYPES = {"Document", "DocumentFragment", "Part", "Art", "Sect", "Div", "NonStruct", "Private", "Aside"}
CELL_TYPES = {"TD", "TH"}
ROW_GROUP_TYPES = {"THead", "TBody", "TFoot"}

TEXT_SHOW = {"Tj", "TJ", "'", '"'}
PATH_BUILD = {"m", "l", "c", "v", "y", "h", "re"}
PATH_PAINT = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"}
BOUNDARY_OPS = {"q", "Q", "BT", "ET", "BDC", "BMC", "EMC"}

BULLETS = "•◦▪▫‣⁃●○■□►▸➢➤✓✔·–—-*"
_BULLET_RE = re.compile(r"^\s*([" + re.escape(BULLETS) + r"])(\s+|$)")
_NUMBER_RE = re.compile(r"^\s*\(?(\d{1,3}|[A-Za-z]|[ivxlcdmIVXLCDM]{2,6})[.)](\s+|$)")
_TYPE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:\-]{0,63}$")
_LANG_RE = re.compile(r"^[A-Za-z]{1,8}(-[A-Za-z0-9]{1,8})*$")
_PAGE_NO_RE = re.compile(r"^(page\s*)?#+(\s*(of|/)\s*#+)?$|^-\s*#+\s*-$")

ArtifactKind = tuple  # ("artifact", type or None, subtype or None)
ARTIFACT_PLAIN: ArtifactKind = ("artifact", None, None)


# ---- request models ----------------------------------------------------------------------------


class _Base(BaseModel):
    file_id: str
    password: str | None = None


class AutotagRequest(_Base):
    heading_detection: Literal["font-size", "none"] = "font-size"
    detect_lists: bool = True
    detect_tables: bool = True
    tag_figures: bool = True
    mark_headers_footers_as_artifacts: bool = True
    language: str | None = None
    title: str | None = None
    overwrite_existing_tags: bool = False
    reading_order: Literal["column", "row", "ltr-ttb", "stream"] = "column"
    tag_annotations: bool = True

    @model_validator(mode="before")
    @classmethod
    def _flatten_options(cls, data: Any) -> Any:
        """Accept both ``{file_id, ...options}`` (the generic tool form) and ``{file_id, options: {...}}``."""
        if isinstance(data, dict) and isinstance(data.get("options"), dict):
            data = {**data, **data["options"]}
            data.pop("options", None)
        return data


class TagsRequest(_Base):
    include_text: bool = True


class EditOp(BaseModel):
    op: Literal[
        "rename", "retype", "delete", "move", "set-alt", "set-actual-text", "set-lang", "set-expansion",
        "set-title", "add-child", "tag-region", "associate", "set-scope", "set-rolemap", "delete-rolemap",
        "set-classmap", "delete-classmap", "set-class",
    ]  # fmt: skip
    id: str | None = None
    page: int | None = Field(default=None, ge=1, description="tag-region/associate: 1-based page")
    rect: tuple[float, float, float, float] | None = Field(
        default=None, description="tag-region/associate: [x0, y0, x1, y1] in points from the top-left of the page"
    )
    include_tagged: bool = Field(default=False, description="tag-region: also take tagged content and artifacts")
    element_id: str | None = Field(default=None, description="associate/set-class: the target element id")
    scope: str | None = Field(default=None, description="set-scope: Row, Column, Both or None")
    remap_to: str | None = Field(default=None, description="delete-rolemap: retype elements using the type to this")
    name: str | None = Field(default=None, description="set-classmap/delete-classmap: class name")
    attributes: dict[str, Any] | list[dict[str, Any]] | None = Field(
        default=None, description="set-classmap: attribute object(s), e.g. {'O': 'Layout', 'TextAlign': 'Center'}"
    )
    classes: list[str] | str | None = Field(default=None, description="set-class: class names (empty removes)")
    type: str | None = None
    role: str | None = Field(default=None, description="Standard type a custom 'rename' type maps to (RoleMap)")
    parent: str | None = Field(default=None, description="Element id, or 'root' for the StructTreeRoot")
    index: int | None = Field(default=None, ge=0)
    value: str | None = None
    alt: str | None = None
    actual_text: str | None = None
    lang: str | None = None
    expansion: str | None = None
    title: str | None = None
    key: str | None = Field(default=None, description="add-child: name to reference it later as 'new:<key>'")


class EditRequest(_Base):
    ops: list[EditOp] | None = None
    ops_json: str | None = Field(default=None, description="The same ops as a JSON array (for the generic form)")


class ReadingOrderRequest(_Base):
    page: int = Field(ge=1)
    order: list[str] | str = Field(description="Element ids in the new reading order")


class ReadingOrderAutoRequest(_Base):
    strategy: Literal["column", "row", "ltr-ttb"] = "column"
    pages: str | None = "all"


class AltItem(BaseModel):
    id: str | None = None
    page: int | None = Field(default=None, ge=1)
    xref: int | None = Field(default=None, ge=1)
    alt: str | None = None
    actual_text: str | None = None
    decorative: bool = False


class AltTextRequest(_Base):
    items: list[AltItem] = Field(default_factory=list)
    alt_lines: str | None = Field(
        default=None,
        description="One line per figure in the order the figures report lists them: text = alt text, "
        "'-' or 'decorative' = artifact, empty or '=' = unchanged",
    )
    tag_untagged: bool = True


class FiguresRequest(_Base):
    thumbnails: bool = False


class LinkAltRequest(_Base):
    xref: int | None = Field(default=None, ge=1)
    alt: str | None = None
    contents: str | None = None
    auto: bool = False
    overwrite: bool = False


class TableHeadersRequest(_Base):
    table_id: str | None = None
    table_index: int | None = Field(default=None, ge=1)
    header_rows: int = Field(default=1, ge=0, le=50)
    header_cols: int = Field(default=0, ge=0, le=50)
    scope: Literal["auto", "column", "row", "both"] = "auto"


class TableSpansRequest(_Base):
    cell_id: str
    rowspan: int = Field(default=1, ge=1, le=1000)
    colspan: int = Field(default=1, ge=1, le=1000)


class Region(BaseModel):
    page: int = Field(ge=1)
    rect: tuple[float, float, float, float]


class ArtifactsRequest(_Base):
    mode: Literal["headers-footers", "regions"] = "headers-footers"
    regions: list[Region] | Literal["headers-footers"] | None = None
    margin: float = Field(default=0.1, gt=0, le=0.4, description="Header/footer band as a fraction of page height")
    artifact_type: Literal["auto", "pagination", "layout", "page", "background"] = "auto"
    pages: str | None = "all"


class DocumentRequest(_Base):
    title: str | None = None
    lang: str | None = None
    display_doc_title: bool = True
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    tab_order: Literal["structure", "row", "column", "unchanged"] = "structure"
    mark_tagged: bool = True


class RemoveTagsRequest(_Base):
    keep_artifacts: bool = False


# ---- open / save -------------------------------------------------------------------------------


def _open(file_id: str, password: str | None) -> tuple[pikepdf.Pdf, pymupdf.Document, StoredFile]:
    """Open the same file with pikepdf (structure surgery) and PyMuPDF (layout analysis).

    PyMuPDF pages are de-rotated in memory so its coordinates are the unrotated page space that the
    content-stream interpreter works in.
    """
    sf = require_pdf(file_id)
    try:
        pdf = pikepdf.open(sf.fs_path, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Could not open {sf.name}: {e}") from e
    fdoc = pymupdf.open(sf.fs_path)
    if fdoc.needs_pass and not fdoc.authenticate(password or ""):
        fdoc.close()
        pdf.close()
        raise HTTPException(status_code=401, detail="PDF is password protected")
    if fdoc.page_count != len(pdf.pages):
        fdoc.close()
        pdf.close()
        raise HTTPException(status_code=422, detail="The page tree is damaged; repair the PDF first")
    for p in fdoc:
        if p.rotation:
            p.set_rotation(0)
    return pdf, fdoc, sf


def _save(pdf: pikepdf.Pdf, sf: StoredFile, suffix: str) -> StoredFile:
    """Save into the store, keeping the input's encryption if it had any."""
    fid, path = store.output_path(with_suffix(sf.name, suffix))
    pdf.save(path, encryption=True if pdf.is_encrypted else None)
    return store.register_output(fid, path, "application/pdf")


def _close(*docs) -> None:
    for d in docs:
        try:
            d.close()
        except Exception:  # noqa: BLE001
            pass


def _pages(spec: str | None, n: int) -> list[int]:
    try:
        return parse_page_spec(spec or "all", n)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


# ---- small pikepdf helpers ---------------------------------------------------------------------


def _is_dict(o: Any) -> bool:
    return isinstance(o, Dictionary)


def _name(o: Any) -> str:
    """``/P`` -> ``P`` (empty for non-names)."""
    try:
        return str(o)[1:] if isinstance(o, Name) else ""
    except Exception:  # noqa: BLE001
        return ""


def _text(o: Any) -> str | None:
    if o is None:
        return None
    try:
        return str(o)
    except Exception:  # noqa: BLE001
        return None


def _same(a: Any, b: Any) -> bool:
    try:
        if a.is_indirect and b.is_indirect:
            return a.objgen == b.objgen
        return a.is_same_object_as(b)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return a is b


def _resources(page_obj: Any) -> Any:
    """Page /Resources, honouring inheritance from the page tree."""
    node, depth = page_obj, 0
    while _is_dict(node) and depth < 50:
        r = node.get("/Resources")
        if _is_dict(r):
            return r
        node = node.get("/Parent")
        depth += 1
    return None


def _rect_list(r: pymupdf.Rect | None) -> list[float] | None:
    if r is None or r.is_empty or not r.is_valid:
        return None
    return [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)]


def _union(a: pymupdf.Rect | None, b: pymupdf.Rect | None) -> pymupdf.Rect | None:
    if a is None or a.is_empty:
        return pymupdf.Rect(b) if b is not None and not b.is_empty else (pymupdf.Rect(a) if a is not None else None)
    if b is None or b.is_empty:
        return pymupdf.Rect(a)
    return pymupdf.Rect(a) | b


def _ident() -> pymupdf.Matrix:
    return pymupdf.Matrix(1, 0, 0, 1, 0, 0)  # pymupdf.Matrix() is the zero matrix


def _instr(operands: list, op: str) -> pikepdf.ContentStreamInstruction:
    return pikepdf.ContentStreamInstruction(operands, Operator(op))


def _parse(stream_owner: Any) -> list:
    try:
        return list(pikepdf.parse_content_stream(stream_owner))
    except Exception:  # noqa: BLE001
        return []


# ---- content-stream interpreter ----------------------------------------------------------------


@dataclass
class Section:
    """A marked-content sequence (``BDC``/``BMC`` ... ``EMC``) found in a content stream."""

    index: int
    tag: str
    kind: str  # struct | artifact | oc | props | other
    mcid: int | None
    props: Any
    end: int = -1


@dataclass
class Event:
    """One painting object: a text-showing operator, an image/form ``Do``, an inline image, a painted path."""

    kind: str  # text | image | inline | form | path | shading
    start: int  # first instruction of the object (a path's first construction operator)
    end: int  # the painting instruction
    mcid: int | None
    artifact: bool
    sections: tuple[int, ...]
    point: pymupdf.Point | None = None
    bbox: pymupdf.Rect | None = None
    name: str | None = None
    xref: int | None = None
    bt: int = -1
    cont: bool = False
    ctm: pymupdf.Matrix | None = None
    xobj: Any = None
    segments: int = 0  # paths: number of construction operators
    glyphs: int = 0  # text: glyphs shown (string bytes / bytes per code), 0 when unknown


@dataclass
class Scan:
    ops: list
    events: list[Event]
    sections: list[Section]

    def mcid_sections(self) -> dict[int, Section]:
        return {s.mcid: s for s in self.sections if s.kind == "struct" and s.mcid is not None}

    def max_mcid(self) -> int:
        return max((s.mcid for s in self.sections if s.mcid is not None), default=-1)


def _section_kind(tag: str, props: Any) -> tuple[str, int | None]:
    if tag == "OC":
        return "oc", None
    if tag == "Artifact":
        return "artifact", None
    if _is_dict(props):
        if "/MCID" in props:
            try:
                return "struct", int(props.MCID)
            except Exception:  # noqa: BLE001
                return "struct", None
        if any(k in props for k in ("/ActualText", "/Alt", "/Lang", "/E")):
            return "props", None
    return "other", None


def _scan(ops: list, resources: Any, tmat: pymupdf.Matrix, ctm0: pymupdf.Matrix | None = None) -> Scan:
    """Interpret a content stream: positions of every painting object plus its marked-content context.

    Text positions are the baseline origin of each text-showing operator (``(0, 0) x Tm x CTM``), mapped
    to PyMuPDF space with ``tmat``. Text advance is not computed (it needs font metrics), so a text
    operator that follows another without repositioning is flagged ``cont``.
    """
    xobjs = resources.get("/XObject") if _is_dict(resources) else None
    named_props = resources.get("/Properties") if _is_dict(resources) else None
    fonts = resources.get("/Font") if _is_dict(resources) else None
    ident = _ident()
    ctm = pymupdf.Matrix(ctm0) if ctm0 is not None else _ident()
    gstack: list[tuple[pymupdf.Matrix, float, int]] = []
    bpc = 1  # bytes per character code of the current font (0 = unknown encoding)
    bpc_cache: dict[str, int] = {}

    def font_bpc(name: str) -> int:
        if name not in bpc_cache:
            f = fonts.get(name) if _is_dict(fonts) else None
            if not _is_dict(f):
                bpc_cache[name] = 0
            elif _name(f.get("/Subtype")) == "Type0":
                bpc_cache[name] = 2 if _name(f.get("/Encoding")) in ("Identity-H", "Identity-V") else 0
            else:
                bpc_cache[name] = 1
        return bpc_cache[name]

    def glyph_count(op: str, a: Any) -> int:
        if not bpc:
            return 0
        try:
            if op == "TJ":
                n = sum(len(bytes(x)) for x in a[0] if isinstance(x, String))
            else:
                n = len(bytes(a[-1]))
        except Exception:  # noqa: BLE001
            return 0
        return n // bpc

    tm = _ident()
    tlm = _ident()
    leading = 0.0
    bt = -1
    shown = False
    path_start: int | None = None
    path_pts: list[pymupdf.Point] = []
    path_segs = 0
    mc_stack: list[int] = []
    sections: list[Section] = []
    events: list[Event] = []

    def ctx() -> tuple[int | None, bool, tuple[int, ...]]:
        mcid = None
        art = False
        for si in mc_stack:
            s = sections[si]
            if s.kind == "struct":
                mcid = s.mcid
            elif s.kind == "artifact":
                art = True
        return mcid, art, tuple(mc_stack)

    def add(kind: str, start: int, end: int, **kw) -> Event:
        mcid, art, secs = ctx()
        ev = Event(kind, start, end, mcid, art, secs, **kw)
        events.append(ev)
        return ev

    def nums(a: Any, n: int) -> list[float] | None:
        try:
            vals = [float(x) for x in a[:n]]
        except Exception:  # noqa: BLE001
            return None
        return vals if len(vals) == n else None

    def next_line(tx: float, ty: float) -> None:
        nonlocal tlm, tm, shown
        tlm = pymupdf.Matrix(1, 0, 0, 1, tx, ty) * tlm
        tm = pymupdf.Matrix(tlm)
        shown = False

    for i, ins in enumerate(ops):
        op = str(ins.operator)
        a = ins.operands
        if op == "q":
            gstack.append((pymupdf.Matrix(ctm), leading, bpc))
        elif op == "Q":
            if gstack:
                ctm, leading, bpc = gstack.pop()
        elif op == "Tf":
            bpc = font_bpc(str(a[0])) if a else 0
        elif op == "cm":
            v = nums(a, 6)
            if v:
                ctm = pymupdf.Matrix(*v) * ctm
        elif op == "BT":
            tm, tlm, bt, shown = pymupdf.Matrix(ident), pymupdf.Matrix(ident), bt + 1, False
        elif op == "TL":
            v = nums(a, 1)
            if v:
                leading = v[0]
        elif op in ("Td", "TD"):
            v = nums(a, 2)
            if v:
                if op == "TD":
                    leading = -v[1]
                next_line(v[0], v[1])
        elif op == "Tm":
            v = nums(a, 6)
            if v:
                tm = pymupdf.Matrix(*v)
                tlm = pymupdf.Matrix(tm)
                shown = False
        elif op == "T*":
            next_line(0, -leading)
        elif op in TEXT_SHOW:
            if op in ("'", '"'):
                next_line(0, -leading)
            pt = pymupdf.Point(0, 0) * (tm * ctm * tmat)
            add("text", i, i, point=pt, bt=bt, cont=shown, glyphs=glyph_count(op, a))
            shown = True
        elif op in PATH_BUILD:
            if path_start is None:
                path_start = i
            path_segs += 1
            m = ctm * tmat
            if op == "re":
                v = nums(a, 4)
                if v:
                    x, y, w, h = v
                    corners = ((x, y), (x + w, y), (x, y + h), (x + w, y + h))
                    path_pts.extend(pymupdf.Point(px, py) * m for px, py in corners)
            elif op != "h":
                v = nums(a, len(a))
                if v:
                    path_pts.extend(pymupdf.Point(v[k], v[k + 1]) * m for k in range(0, len(v) - 1, 2))
        elif op in PATH_PAINT:
            box = None
            if path_pts:
                box = pymupdf.Rect(path_pts[0], path_pts[0])
                for p in path_pts[1:]:
                    box |= p
            add("path", path_start if path_start is not None else i, i, bbox=box, segments=path_segs)
            path_start, path_pts, path_segs = None, [], 0
        elif op == "n":
            path_start, path_pts, path_segs = None, [], 0
        elif op == "Do":
            name = _name(a[0]) if a else ""
            xo = xobjs.get("/" + name) if _is_dict(xobjs) and name else None
            sub = _name(xo.get("/Subtype")) if xo is not None else ""
            xref = xo.objgen[0] if xo is not None and xo.is_indirect else None
            if sub == "Image":
                add("image", i, i, bbox=pymupdf.Rect(0, 0, 1, 1) * (ctm * tmat), name=name, xref=xref, xobj=xo)
            elif sub == "Form":
                fm = _ident()
                mv = nums(xo.get("/Matrix", Array([1, 0, 0, 1, 0, 0])), 6)
                if mv:
                    fm = pymupdf.Matrix(*mv)
                bb = nums(xo.get("/BBox", Array([0, 0, 0, 0])), 4) or [0, 0, 0, 0]
                box = pymupdf.Rect(bb) * (fm * ctm * tmat)
                add("form", i, i, bbox=box, name=name, xref=xref, ctm=fm * ctm, xobj=xo)
        elif op == "INLINE IMAGE":
            add("inline", i, i, bbox=pymupdf.Rect(0, 0, 1, 1) * (ctm * tmat))
        elif op == "sh":
            add("shading", i, i)
        elif op in ("BDC", "BMC"):
            tag = _name(a[0]) if a else ""
            props = None
            if op == "BDC" and len(a) > 1:
                props = a[1]
                if isinstance(props, Name) and _is_dict(named_props):
                    props = named_props.get(str(props))
            kind, mcid = _section_kind(tag, props)
            sections.append(Section(i, tag, kind, mcid, props))
            mc_stack.append(len(sections) - 1)
        elif op == "EMC":
            if mc_stack:
                sections[mc_stack.pop()].end = i
    return Scan(ops, events, sections)


# ---- rewriting ---------------------------------------------------------------------------------


def _rewrite(
    scan: Scan,
    targets: dict[int, Hashable | None],
    begin: Callable[[Hashable, Event], pikepdf.ContentStreamInstruction],
    extend: Callable[[Hashable, Event], None] | None = None,
    drop: set[int] | None = None,
    replace: dict[int, pikepdf.ContentStreamInstruction] | None = None,
) -> list:
    """Re-emit a content stream with marked-content sequences around targeted painting objects.

    ``targets`` maps event start index -> target (``None`` = leave unmarked). Consecutive objects with
    the same target share one sequence; sequences are closed at every ``q``/``Q``/``BT``/``ET`` and at
    every surviving marked-content operator, so nesting always stays valid. ``drop`` removes existing
    ``BDC``/``BMC``/``EMC`` operators, ``replace`` swaps instructions.
    """
    drop = drop or set()
    replace = replace or {}
    by_start = {ev.start: ev for ev in scan.events}
    out: list = []
    cur: Hashable | None = None

    def close() -> None:
        nonlocal cur
        if cur is not None:
            out.append(_instr([], "EMC"))
            cur = None

    for i, ins in enumerate(scan.ops):
        if i in drop:
            continue
        ins = replace.get(i, ins)
        op = str(ins.operator)
        if op in BOUNDARY_OPS:
            close()
            out.append(ins)
            continue
        ev = by_start.get(i)
        if ev is not None:
            tgt = targets.get(i)
            if tgt is None:
                close()
            elif tgt != cur:
                close()
                out.append(begin(tgt, ev))
                cur = tgt
            elif extend is not None:
                extend(tgt, ev)
        out.append(ins)
    close()
    return out


def _artifact_instr(kind: ArtifactKind, bbox_pdf: list[float] | None = None) -> pikepdf.ContentStreamInstruction:
    _, typ, sub = kind
    if typ is None:
        return _instr([Name("/Artifact")], "BMC")
    props = Dictionary(Type=Name("/" + typ))
    if sub:
        props.Subtype = Name("/" + sub)
        if sub in ("Header", "Footer"):
            props.Attached = Array([Name("/Top" if sub == "Header" else "/Bottom")])
    if bbox_pdf:
        props.BBox = Array(bbox_pdf)
    return _instr([Name("/Artifact"), props], "BDC")


def _strip_plan(scan: Scan, keep_artifacts: bool = False) -> tuple[set[int], dict[int, Any]]:
    """Operators to drop/replace to remove structure marked content.

    Struct sequences are removed (ones that also carry /ActualText, /Alt, /Lang or /E become a plain
    ``/Span << ... >> BDC`` so the replacement text survives); artifacts go too unless kept. Optional
    content (``/OC``) and other sequences are kept untouched.
    """
    drop: set[int] = set()
    replace: dict[int, Any] = {}
    for s in scan.sections:
        if s.kind == "struct" or (s.kind == "artifact" and not keep_artifacts):
            keep = {}
            if s.kind == "struct" and _is_dict(s.props):
                keep = {k: s.props[k] for k in ("/ActualText", "/Alt", "/Lang", "/E") if k in s.props}
            if keep:
                replace[s.index] = _instr([Name("/Span"), Dictionary(keep)], "BDC")
            else:
                drop.add(s.index)
                if s.end >= 0:
                    drop.add(s.end)
    return drop, replace


def _write_stream(pdf: pikepdf.Pdf, owner: Any, ops: list, is_page: bool) -> None:
    data = pikepdf.unparse_content_stream(ops)
    if is_page:
        owner.obj.Contents = pdf.make_stream(data)
    else:
        owner.write(data)


# ---- PyMuPDF layout analysis -------------------------------------------------------------------


@dataclass(eq=False)
class SpanInfo:
    idx: int
    block: int
    line: int
    text: str
    bbox: pymupdf.Rect
    origin: pymupdf.Point
    size: float
    bold: bool
    horizontal: bool
    char_x: list[float] = field(default_factory=list)  # origin x of every character

    @property
    def key(self) -> tuple:
        return (round(self.origin.y / 3), self.origin.x)


def _is_bold(span: dict) -> bool:
    font = (span.get("font") or "").lower()
    return bool(span.get("flags", 0) & 16) or any(w in font for w in ("bold", "black", "heavy", "semibold"))


def _page_spans(fpage: pymupdf.Page) -> list[SpanInfo]:
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    out: list[SpanInfo] = []
    try:
        d = fpage.get_text("rawdict", flags=flags)
    except Exception:  # noqa: BLE001
        return out
    for bi, b in enumerate(d.get("blocks", [])):
        if b.get("type") != 0:
            continue
        for li, ln in enumerate(b.get("lines", [])):
            dx, dy = ln.get("dir", (1, 0))
            horizontal = abs(dy) < 0.05 and dx > 0
            for s in ln.get("spans", []):
                chars = s.get("chars") or []
                text = "".join(c.get("c", "") for c in chars)
                if not text:
                    continue
                out.append(
                    SpanInfo(
                        len(out), bi, li, text, pymupdf.Rect(s["bbox"]), pymupdf.Point(s["origin"]),
                        float(s.get("size") or 0), _is_bold(s), horizontal, [c["origin"][0] for c in chars],
                    )
                )  # fmt: skip
    return out


class SpanIndex:
    """Find the span a text operator starts in, by baseline position."""

    def __init__(self, spans: list[SpanInfo]) -> None:
        self.spans = spans
        self.buckets: dict[int, list[SpanInfo]] = defaultdict(list)
        self.other: list[SpanInfo] = []
        for s in spans:
            if s.horizontal:
                self.buckets[int(s.origin.y // 8)].append(s)
            else:
                self.other.append(s)

    def match(self, pt: pymupdf.Point | None) -> SpanInfo | None:
        if pt is None:
            return None
        best, best_d = None, math.inf
        b = int(pt.y // 8)
        for k in (b - 1, b, b + 1):
            for s in self.buckets.get(k, ()):
                dy = abs(pt.y - s.origin.y)
                if dy > max(1.5, 0.4 * s.size):
                    continue
                tol = max(2.0, 0.6 * s.size)
                if pt.x < s.bbox.x0 - tol or pt.x > s.bbox.x1 + 1:
                    continue
                inside = s.bbox.x0 - 0.5 <= pt.x <= s.bbox.x1
                d = dy * 4 + (abs(pt.x - s.origin.x) * 0.01 if inside else 50 + abs(pt.x - s.bbox.x0))
                if d < best_d:
                    best, best_d = s, d
        if best is None:
            for s in self.other:
                if (s.bbox + (-2, -2, 2, 2)).contains(pt):
                    d = abs(pt.x - s.origin.x) + abs(pt.y - s.origin.y)
                    if d < best_d:
                        best, best_d = s, d
        return best


@dataclass(eq=False)
class Line:
    spans: list[SpanInfo]
    block: int
    bbox: pymupdf.Rect
    text: str
    size: float
    bold: bool

    @property
    def key(self) -> tuple:
        return self.spans[0].key


def _lines(spans: list[SpanInfo]) -> list[Line]:
    groups: dict[tuple[int, int], list[SpanInfo]] = {}
    for s in spans:
        groups.setdefault((s.block, s.line), []).append(s)
    out = []
    for (bi, _li), ss in groups.items():
        bbox = pymupdf.Rect(ss[0].bbox)
        for s in ss[1:]:
            bbox |= s.bbox
        real = [s for s in ss if s.text.strip()] or ss
        weights = Counter()
        for s in real:
            weights[round(s.size * 2) / 2] += len(s.text.strip()) or 1
        size = weights.most_common(1)[0][0] if weights else 0.0
        out.append(Line(ss, bi, bbox, "".join(s.text for s in ss), size, all(s.bold for s in real)))
    return out


def _size_key(size: float) -> float:
    return round(size * 2) / 2


def _heading_levels(all_spans: list[list[SpanInfo]]) -> tuple[float, dict[float, int]]:
    """Body text size and a map size -> heading level (H1 = largest), from text statistics of the file."""
    weights: Counter = Counter()
    for spans in all_spans:
        for s in spans:
            n = len(s.text.strip())
            if n:
                weights[_size_key(s.size)] += n
    if not weights:
        return 0.0, {}
    body = weights.most_common(1)[0][0]
    bigger = sorted((k for k in weights if k >= body * 1.15 and k - body >= 1.0), reverse=True)
    return body, {k: min(6, i + 1) for i, k in enumerate(bigger)}


def _norm(text: str) -> str:
    t = re.sub(r"\d+", "#", text.strip().lower())
    return re.sub(r"\s+", " ", t)


def _exact(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _margin_lines(
    fdoc: pymupdf.Document, all_lines: list[list[Line]], margin: float, body: float = 0.0
) -> dict[tuple[int, int], str]:
    """Running headers/footers: lines in the top/bottom band that repeat across pages, or page numbers.

    A line repeats when its text recurs on at least 30% of the pages. Lines at body size may differ in
    their numbers only ("Page 3", "Report 2024 - 7"). Heading-sized lines (``body`` known) are kept apart:
    numbered ones ("Chapter 1", "Chapter 2") are chapter titles, not running headers, and an identical big
    line on every page (a repeated title) stays content on the first page it appears on.

    Returns {(page index, id(line)): "Header" | "Footer"}.
    """
    n = fdoc.page_count
    seen: dict[tuple[str, str], set[int]] = defaultdict(set)
    seen_exact: dict[tuple[str, str], set[int]] = defaultdict(set)
    cand: list[tuple[int, Line, str, str, str]] = []
    for pi, lines in enumerate(all_lines):
        h = fdoc[pi].rect.height
        for ln in lines:
            if not ln.text.strip():
                continue
            band = "Header" if ln.bbox.y1 <= h * margin else "Footer" if ln.bbox.y0 >= h * (1 - margin) else ""
            if not band:
                continue
            key, exact = _norm(ln.text), _exact(ln.text)
            seen[(band, key)].add(pi)
            seen_exact[(band, exact)].add(pi)
            cand.append((pi, ln, band, key, exact))
    need = max(2, math.ceil(0.3 * n))
    out: dict[tuple[int, int], str] = {}
    for pi, ln, band, key, exact in cand:
        if _PAGE_NO_RE.match(key):
            out[(pi, id(ln))] = band
            continue
        if n < 2:
            continue
        big = body > 0 and ln.size >= body * 1.15 and ln.size - body >= 1.0
        if big:
            pages = seen_exact[(band, exact)]
            if len(pages) >= need and pi != min(pages):
                out[(pi, id(ln))] = band
        elif len(seen_exact[(band, exact)]) >= need or (len(seen[(band, key)]) >= need and not ln.bold):
            out[(pi, id(ln))] = band  # a bold line differing only in its number is a numbered heading
    return out


# ---- autotag model -----------------------------------------------------------------------------


@dataclass(eq=False)
class Node:
    """A logical element being built by auto-tag (leaves own marked content, containers own nodes)."""

    tag: str
    page: int
    bbox: pymupdf.Rect | None = None
    leaf: bool = False
    kids: list[Node] = field(default_factory=list)
    entries: list[list] = field(default_factory=list)  # leaves: [sort key, mcid | ("stm", form, mcid) | Node]
    attrs: dict[str, dict[str, Any]] = field(default_factory=dict)
    alt: str | None = None
    annot: Any = None
    parent_leaf: Node | None = None
    placed: bool = False
    text: str = ""
    obj: Any = None

    def grow(self, r: pymupdf.Rect | None) -> None:
        self.bbox = _union(self.bbox, r)


def _marker(line: Line) -> tuple[str, str] | None:
    """(marker text, numbering) when a line starts like a list item."""
    t = line.text
    m = _BULLET_RE.match(t)
    if m:
        ch = m.group(1)
        if ch in "-–—*" and not m.group(2):
            return None
        return ch, "Disc" if ch in "•●·" else "Circle" if ch in "◦○" else "Square" if ch in "▪▫■□" else "None"
    m = _NUMBER_RE.match(t)
    if m:
        tok = m.group(1)
        if tok.isdigit():
            return m.group(0).strip(), "Decimal"
        if len(tok) > 1:
            return m.group(0).strip(), "LowerRoman" if tok.islower() else "UpperRoman"
        return m.group(0).strip(), "LowerAlpha" if tok.islower() else "UpperAlpha"
    return None


@dataclass
class PagePlan:
    items: list[Node]
    owner: dict[int, Node | ArtifactKind]  # span idx -> leaf or artifact kind
    leaves: list[Node]
    figures: dict[int, Node | ArtifactKind]  # event start -> Figure leaf / artifact
    warnings: list[str]
    # LBody leaf id -> (Lbl leaf, baseline y, x where the item text starts): the bullet shares a span with
    # the item text, but may still be painted by its own text operator
    lbl_split: dict[int, tuple[Node, float, float, int, int]] = field(default_factory=dict)
    page: int = 0
    tag_figures: bool = True


TableHit = tuple[pymupdf.Rect, Node, list[tuple[pymupdf.Rect, Node]]]


def _may_have_table(scan: Scan) -> bool:
    """Cheap pre-filter: ruled tables need several rules, cell boxes or one many-segment grid path.

    Table detection is by far the slowest step (PyMuPDF may run an ML layout model), so pages without
    any such vector graphics skip it.
    """
    h = v = boxes = 0
    for ev in scan.events:
        if ev.kind != "path" or ev.bbox is None:
            continue
        w, ht = ev.bbox.width, ev.bbox.height
        if ht < 3 and w >= 10:
            h += 1
        elif w < 3 and ht >= 10:
            v += 1
        elif w >= 8 and ht >= 8:
            boxes += 1
            if ev.segments >= 6:
                return True
    return (h >= 2 and v >= 2) or h >= 3 or boxes >= 4


def _detect_tables(fpage: pymupdf.Page, page_i: int, scan: Scan) -> list[TableHit]:
    """PyMuPDF table detection -> (table bbox, Table node, [(cell rect, cell leaf)])."""
    if not _may_have_table(scan):
        return []
    try:
        found = fpage.find_tables().tables
    except Exception:  # noqa: BLE001
        return []
    out = []
    for t in found:
        grid = [[pymupdf.Rect(c) if c is not None else None for c in row.cells] for row in t.rows]
        # detectors sometimes report hairline "columns"/"rows" between doubled rules: drop them
        ncols = max((len(r) for r in grid), default=0)
        thin_cols = {
            c for c in range(ncols) if all(r[c] is None or r[c].width < 5 for r in grid if c < len(r))
        }
        grid = [[cell for c, cell in enumerate(r) if c not in thin_cols] for r in grid]
        grid = [r for r in grid if not all(cell is None or cell.height < 5 for cell in r)]
        if len(grid) < 2 or max((len(r) for r in grid), default=0) < 2:
            continue
        cells = [c for row in grid for c in row if c is not None]
        xs = sorted({round(c.x0, 1) for c in cells})
        ys = sorted({round(c.y0, 1) for c in cells})
        header_first = not getattr(getattr(t, "header", None), "external", True)
        table = Node("Table", page_i, pymupdf.Rect(t.bbox))
        cell_list: list[tuple[pymupdf.Rect, Node]] = []
        for r, row in enumerate(grid):
            tr = Node("TR", page_i)
            for rect in row:
                if rect is None:
                    continue
                tr.grow(rect)
                cell = Node("TH" if (r == 0 and header_first) else "TD", page_i, rect, leaf=True)
                colspan = 1 + sum(1 for x in xs if rect.x0 + 1 < x < rect.x1 - 1)
                rowspan = 1 + sum(1 for y in ys if rect.y0 + 1 < y < rect.y1 - 1)
                attr: dict[str, Any] = {}
                if colspan > 1:
                    attr["/ColSpan"] = colspan
                if rowspan > 1:
                    attr["/RowSpan"] = rowspan
                if cell.tag == "TH":
                    attr["/Scope"] = Name("/Column")
                if attr:
                    cell.attrs["/Table"] = attr
                tr.kids.append(cell)
                cell_list.append((rect, cell))
            if tr.kids:
                table.kids.append(tr)
        if len(table.kids) >= 2:
            out.append((table.bbox, table, cell_list))
    return out


def _plan_page(
    page_i: int,
    fpage: pymupdf.Page,
    spans: list[SpanInfo],
    lines: list[Line],
    scan: Scan,
    req: AutotagRequest,
    levels: dict[float, int],
    margins: dict[tuple[int, int], str],
) -> PagePlan:
    """Decide the logical elements of one page and which span belongs to which element."""
    owner: dict[int, Node | ArtifactKind] = {}
    items: list[Node] = []
    leaves: list[Node] = []
    warnings: list[str] = []
    page_rect = fpage.rect

    # running headers / footers
    for ln in lines:
        band = margins.get((page_i, id(ln)))
        if band and req.mark_headers_footers_as_artifacts:
            for s in ln.spans:
                owner[s.idx] = ("artifact", "Pagination", band)

    # tables
    tables = _detect_tables(fpage, page_i, scan) if req.detect_tables else []
    for tbox, table, cells in tables:
        hit = False
        for s in spans:
            if s.idx in owner:
                continue
            c = (s.bbox.tl + s.bbox.br) / 2
            if not tbox.contains(c):
                continue
            cell = next((n for r, n in cells if r.contains(c)), None)
            if cell is None:
                cell = min(cells, key=lambda rc: abs(rc[0].x0 - c.x) + abs(rc[0].y0 - c.y))[1]
            owner[s.idx] = cell
            cell.text += s.text
            hit = True
        if hit:
            items.append(table)
            leaves.extend(n for _r, n in cells)

    # headings, lists, paragraphs
    blocks: dict[int, list[Line]] = defaultdict(list)
    for ln in lines:
        free = [s for s in ln.spans if s.idx not in owner]
        if not free:
            continue
        if not "".join(s.text for s in free).strip():
            for s in free:
                owner[s.idx] = ARTIFACT_PLAIN  # whitespace-only text is not content
            continue
        if len(free) < len(ln.spans):  # part of the line sits in a table: tag the rest on its own
            box = pymupdf.Rect(free[0].bbox)
            for s in free[1:]:
                box |= s.bbox
            ln = Line(free, ln.block, box, "".join(s.text for s in free), ln.size, ln.bold)
        blocks[ln.block].append(ln)
    units: list[tuple[str, Any, list[Line], int]] = []  # (kind, level | marker, lines, block)
    for bi in sorted(blocks):
        blines = blocks[bi]
        block_bold = all(ln.bold for ln in blines) and len(blines) <= 2
        for ln in blines:
            level = None
            stripped = ln.text.strip()
            if req.heading_detection == "font-size" and len(stripped) >= 2 and len(ln.text) <= 200:
                level = levels.get(_size_key(ln.size))
                short = len(stripped) <= 100 and not stripped.endswith((".", ",", ";", ":"))
                if level is None and block_bold and short:
                    level = min(6, len(levels) + 1)  # a short all-bold block at body size: lowest heading level
            mk = _marker(ln) if req.detect_lists and level is None else None
            prev = units[-1] if units and units[-1][3] == bi else None
            if level is not None:
                if prev and prev[0] == "H" and prev[1] == level:
                    prev[2].append(ln)
                else:
                    units.append(("H", level, [ln], bi))
            elif mk is not None:
                units.append(("LI", mk, [ln], bi))
            elif prev and prev[0] == "LI" and ln.bbox.x0 > prev[2][0].bbox.x0 + 2:
                prev[2].append(ln)
            elif prev and prev[0] == "P":
                prev[2].append(ln)
            else:
                units.append(("P", None, [ln], bi))

    def leaf(tag: str, lns: list[Line], spans_: list[SpanInfo] | None = None) -> Node:
        n = Node(tag, page_i, leaf=True)
        for s in spans_ if spans_ is not None else [s for ln in lns for s in ln.spans]:
            owner[s.idx] = n
            n.grow(s.bbox)
            n.text += s.text
        leaves.append(n)
        return n

    lbl_split: dict[int, tuple[Node, float, float, int, int]] = {}
    list_stack: list[tuple[float, Node, Node | None]] = []  # (indent, L node, last LBody)
    last_li_bottom = -1e9
    for kind, info, lns, _ in units:
        if kind != "LI":
            list_stack = []
        if kind == "H":
            items.append(leaf(f"H{info}", lns))
        elif kind == "P":
            items.append(leaf("P", lns))
        else:
            marker, numbering = info
            first = lns[0]
            indent = first.bbox.x0
            if first.bbox.y0 - last_li_bottom > 2.5 * max(first.bbox.height, 1):
                list_stack = []  # too far below the previous item: a new list
            while list_stack and indent < list_stack[-1][0] - 4:
                list_stack.pop()  # outdent: back to the parent list
            li = Node("LI", page_i)
            lead = first.spans[0]
            alone = len(first.spans) > 1 or len(lns) > 1  # the marker is a span of its own
            lbl_spans = [lead] if lead.text.strip() == marker.strip() and alone else []
            if lbl_spans:
                li.kids.append(leaf("Lbl", [], lbl_spans))
            body_spans = [s for ln in lns for s in ln.spans if s not in lbl_spans]
            body = leaf("LBody", [], body_spans)
            if not lbl_spans:
                t = lead.text
                end = len(t) - len(t.lstrip()) + len(marker)
                k = end
                while k < len(t) and t[k].isspace():
                    k += 1
                if 0 < k < min(len(t), len(lead.char_x)) and t[:end].strip() == marker:
                    body_x = lead.char_x[k]
                    lbl = Node("Lbl", page_i, pymupdf.Rect(lead.bbox.x0, lead.bbox.y0, body_x, lead.bbox.y1), leaf=True)
                    li.kids.append(lbl)
                    leaves.append(lbl)
                    lbl_split[id(body)] = (lbl, lead.origin.y, body_x, lead.idx, k)
            li.kids.append(body)
            li.bbox = _union(body.bbox, li.kids[0].bbox)
            if list_stack and abs(indent - list_stack[-1][0]) <= 4:
                lst = list_stack[-1][1]
                list_stack[-1] = (list_stack[-1][0], lst, body)
            elif list_stack and indent > list_stack[-1][0] + 4 and list_stack[-1][2] is not None:
                lst = Node("L", page_i, attrs={"/List": {"/ListNumbering": Name("/" + numbering)}})
                parent_body = list_stack[-1][2]
                lst.parent_leaf = parent_body
                parent_body.entries.append([first.key, lst])
                list_stack.append((indent, lst, body))
            else:
                lst = Node("L", page_i, attrs={"/List": {"/ListNumbering": Name("/" + numbering)}})
                items.append(lst)
                list_stack = [(indent, lst, body)]
            lst.kids.append(li)
            lst.grow(li.bbox)
            last_li_bottom = lns[-1].bbox.y1

    # figures (from the content stream's image painting operators)
    figures: dict[int, Node | ArtifactKind] = {}
    page_area = max(page_rect.width * page_rect.height, 1)
    has_text = any(s.text.strip() for s in spans)
    for ev in scan.events:
        if ev.kind not in ("image", "inline") or ev.bbox is None:
            continue
        box = ev.bbox & page_rect
        if box.is_empty or box.width < 4 or box.height < 4:
            figures[ev.start] = ARTIFACT_PLAIN
            continue
        if not req.tag_figures:
            figures[ev.start] = ("artifact", "Layout", None)
            continue
        if has_text and box.width * box.height >= 0.9 * page_area:
            figures[ev.start] = ("artifact", "Layout", "Background")
            warnings.append(f"Page {page_i + 1}: full-page background image marked as an artifact")
            continue
        fig = Node("Figure", page_i, pymupdf.Rect(box), leaf=True, alt="")
        fig.attrs["/Layout"] = {"/Placement": Name("/Block")}
        center = (box.tl + box.br) / 2
        cell = None
        for tbox, _table, cells in tables:
            if tbox.contains(center):
                cell = next((n for r, n in cells if r.contains(center)), None)
        if cell is not None:
            fig.parent_leaf = cell
        else:
            items.append(fig)
        leaves.append(fig)
        figures[ev.start] = fig

    # annotations: links nest inside the text they cover, widgets and other annotations stand alone
    if req.tag_annotations:
        for annot in _page_annots(fpage):
            items.extend(_plan_annot(annot, page_i, spans, owner, leaves))

    for n in items:
        if n.bbox is None:
            n.bbox = _subtree_box(n)
    return PagePlan(items, owner, leaves, figures, warnings, lbl_split, page_i, req.tag_figures)


def _subtree_box(n: Node) -> pymupdf.Rect | None:
    box = n.bbox
    for k in n.kids:
        box = _union(box, _subtree_box(k))
    return box


@dataclass
class AnnotInfo:
    xref: int
    subtype: str
    rect: pymupdf.Rect
    uri: str | None = None
    dest_page: int | None = None


def _page_annots(fpage: pymupdf.Page) -> list[AnnotInfo]:
    out = []
    doc = fpage.parent
    for xref in fpage.annot_xrefs():
        x = xref[0]
        sub = doc.xref_get_key(x, "Subtype")[1].lstrip("/")
        if sub in ("Popup", "PrinterMark", "TrapNet") or not sub:
            continue
        flags = doc.xref_get_key(x, "F")
        try:
            if flags[0] == "int" and int(flags[1]) & 2:  # hidden
                continue
        except ValueError:
            pass
        rect_s = doc.xref_get_key(x, "Rect")[1]
        try:
            nums = [float(v) for v in re.findall(r"-?[\d.]+", rect_s)][:4]
            rect = pymupdf.Rect(nums) * fpage.transformation_matrix
        except Exception:  # noqa: BLE001
            continue
        rect.normalize()
        out.append(AnnotInfo(x, sub, rect))
    return out


def _plan_annot(
    annot: AnnotInfo, page_i: int, spans: list[SpanInfo], owner: dict[int, Any], leaves: list[Node]
) -> list[Node]:
    if annot.subtype == "Link":
        node = Node("Link", page_i, pymupdf.Rect(annot.rect), leaf=True, annot=annot.xref)
        covered = [s for s in spans if isinstance(owner.get(s.idx), Node) and _overlap(s.bbox, annot.rect) >= 0.5]
        if covered:
            parents = Counter(owner[s.idx] for s in covered)
            parent = parents.most_common(1)[0][0]
            node.parent_leaf = parent
            for s in covered:
                if owner[s.idx] is parent:
                    owner[s.idx] = node
            leaves.append(node)
            return []
        leaves.append(node)
        return [node]
    tag = "Form" if annot.subtype == "Widget" else "Annot"
    node = Node(tag, page_i, pymupdf.Rect(annot.rect), leaf=True, annot=annot.xref)
    if tag == "Form":
        node.attrs["/Layout"] = {"/Placement": Name("/Block")}
    leaves.append(node)
    return [node]


def _overlap(a: pymupdf.Rect, b: pymupdf.Rect) -> float:
    inter = a & b
    if inter.is_empty or a.is_empty:
        return 0.0
    return inter.width * inter.height / max(a.width * a.height, 1e-6)


# ---- reading order ---------------------------------------------------------------------------


def _gaps(intervals: list[tuple[float, float]], min_gap: float) -> list[float]:
    """Cut positions in the gaps between the merged 1-D projections."""
    if not intervals:
        return []
    iv = sorted(intervals)
    cuts = []
    cur_end = iv[0][1]
    for s, e in iv[1:]:
        if s - cur_end >= min_gap:
            cuts.append((cur_end + s) / 2)
        cur_end = max(cur_end, e)
    return cuts


def _split(items: list, cuts: list[float], axis: str, box: Callable) -> list[list]:
    groups: list[list] = [[] for _ in range(len(cuts) + 1)]
    for it in items:
        r = box(it)
        c = (r.x0 + r.x1) / 2 if axis == "x" else (r.y0 + r.y1) / 2
        groups[sum(1 for k in cuts if c > k)].append(it)
    return [g for g in groups if g]


def _band_sort(items: list, box: Callable) -> list:
    """Top-to-bottom bands of vertically overlapping items, each band left-to-right."""
    rest = sorted(items, key=lambda it: (box(it).y0, box(it).x0))
    out: list = []
    while rest:
        fb = box(rest[0])
        band = [it for it in rest if box(it).y0 < fb.y0 + max(fb.height, 1) * 0.5]
        band.sort(key=lambda it: box(it).x0)
        out.extend(band)
        taken = {id(it) for it in band}
        rest = [it for it in rest if id(it) not in taken]
    return out


def _xycut(items: list, mode: str, box: Callable, depth: int = 0) -> list:
    """Recursive XY-cut. ``column`` reads whole columns before moving right, ``row`` reads across."""
    if len(items) <= 1 or depth > 30:
        return list(items)
    rects = [box(it) for it in items]
    vcuts = _gaps([(r.x0, r.x1) for r in rects], 6.0)
    hcuts = _gaps([(r.y0, r.y1) for r in rects], 0.5)
    if mode == "row":
        if hcuts:
            return [x for g in _split(items, hcuts, "y", box) for x in _xycut(g, mode, box, depth + 1)]
        if vcuts:
            return [x for g in _split(items, vcuts, "x", box) for x in _xycut(g, mode, box, depth + 1)]
        return _band_sort(items, box)
    if vcuts:
        return [x for g in _split(items, vcuts, "x", box) for x in _xycut(g, mode, box, depth + 1)]
    if not hcuts:
        return _band_sort(items, box)
    groups = _split(items, hcuts, "y", box)
    width = max(r.x1 for r in rects) - min(r.x0 for r in rects)
    spanning = [any(box(it).width >= 0.6 * width for it in g) for g in groups]
    bands: list[list] = []
    for g, sp in zip(groups, spanning, strict=True):
        if sp or not bands or bands[-1][0]:
            bands.append([sp, list(g)])
        else:
            bands[-1][1].extend(g)
    if len(bands) == 1:
        return [x for g in groups for x in _xycut(g, mode, box, depth + 1)]
    return [x for _sp, g in bands for x in _xycut(g, mode, box, depth + 1)]


def _order(items: list, strategy: str, box: Callable) -> list:
    boxed = [it for it in items if box(it) is not None and not box(it).is_empty]
    ids = {id(it) for it in boxed}
    unboxed = [it for it in items if id(it) not in ids]
    if strategy == "stream":
        return list(items)
    if strategy == "ltr-ttb":
        return _band_sort(boxed, box) + unboxed
    return _xycut(boxed, "row" if strategy == "row" else "column", box) + unboxed


# ---- structure tree helpers --------------------------------------------------------------------


def _is_elem(o: Any) -> bool:
    return _is_dict(o) and "/S" in o and _name(o.get("/Type")) not in ("MCR", "OBJR")


def _kids(e: Any) -> list:
    k = e.get("/K") if _is_dict(e) else None
    if k is None:
        return []
    if isinstance(k, Array):
        return list(k)
    return [k]


def _set_kids(e: Any, items: list) -> None:
    if items:
        e.K = Array(items)
    elif "/K" in e:
        del e["/K"]


def _role_map(pdf: pikepdf.Pdf) -> dict[str, str]:
    root = pdf.Root.get("/StructTreeRoot")
    rm = root.get("/RoleMap") if _is_dict(root) else None
    out = {}
    if _is_dict(rm):
        for k, v in rm.items():
            if isinstance(v, Name):
                out[k[1:]] = _name(v)
    return out


def _std(tag: str, rolemap: dict[str, str]) -> str:
    seen = 0
    while tag not in STANDARD_TYPES and tag in rolemap and seen < 10:
        tag = rolemap[tag]
        seen += 1
    return tag


@dataclass
class ElemRef:
    id: str
    obj: Any
    parent: Any  # element, or the StructTreeRoot
    depth: int


def _walk(pdf: pikepdf.Pdf, limit: int = 50000) -> list[ElemRef]:
    """All structure elements, depth first, with path ids."""
    root = pdf.Root.get("/StructTreeRoot")
    if not _is_dict(root):
        return []
    out: list[ElemRef] = []
    seen: set = set()

    def go(node: Any, prefix: str, depth: int) -> None:
        if depth > 80 or len(out) >= limit:
            return
        for i, k in enumerate(_kids(node)):
            if not _is_elem(k):
                continue
            ident = k.objgen if k.is_indirect else None
            if ident is not None:
                if ident in seen:
                    continue
                seen.add(ident)
            eid = f"{prefix}{i}"
            out.append(ElemRef(eid, k, node, depth))
            go(k, eid + ".", depth + 1)

    go(root, "", 0)
    return out


def _indirectify(pdf: pikepdf.Pdf) -> None:
    """Make every structure element an indirect object and repair /P back-pointers."""
    root = pdf.Root.get("/StructTreeRoot")
    if not _is_dict(root):
        return
    seen: set = set()

    def go(node: Any, depth: int) -> None:
        if depth > 80:
            return
        kids = _kids(node)
        changed = False
        for i, k in enumerate(kids):
            if _is_elem(k) and not k.is_indirect:
                kids[i] = pdf.make_indirect(k)
                changed = True
        if changed:
            _set_kids(node, kids)
        for k in kids:
            if _is_elem(k):
                if k.objgen in seen:
                    continue
                seen.add(k.objgen)
                k.P = node
                go(k, depth + 1)

    go(root, 0)


def _resolve(pdf: pikepdf.Pdf, eid: str, refs: list[ElemRef] | None = None) -> ElemRef:
    refs = refs if refs is not None else _walk(pdf)
    for r in refs:
        if r.id == eid:
            return r
    raise HTTPException(status_code=404, detail=f"No structure element with id {eid!r}")


def _parent_of(pdf: pikepdf.Pdf, obj: Any) -> Any:
    p = obj.get("/P")
    if _is_dict(p) and any(_same(k, obj) for k in _kids(p) if _is_dict(k)):
        return p
    for r in _walk(pdf):
        if _same(r.obj, obj):
            return r.parent
    return pdf.Root.get("/StructTreeRoot")


def _nt_read(node: Any, out: dict[int, Any], depth: int = 0) -> None:
    if not _is_dict(node) or depth > 30:
        return
    nums = node.get("/Nums")
    if isinstance(nums, Array):
        for i in range(0, len(nums) - 1, 2):
            try:
                out[int(nums[i])] = nums[i + 1]
            except Exception:  # noqa: BLE001
                continue
    kids = node.get("/Kids")
    if isinstance(kids, Array):
        for k in kids:
            _nt_read(k, out, depth + 1)


def _parent_tree(pdf: pikepdf.Pdf) -> dict[int, Any]:
    out: dict[int, Any] = {}
    root = pdf.Root.get("/StructTreeRoot")
    if _is_dict(root):
        _nt_read(root.get("/ParentTree"), out)
    return out


def _write_parent_tree(pdf: pikepdf.Pdf, tree: dict[int, Any]) -> None:
    root = pdf.Root.StructTreeRoot
    flat: list = []
    for k in sorted(tree):
        flat.extend([k, tree[k]])
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array(flat)))
    root.ParentTreeNextKey = (max(tree) + 1) if tree else 0


def _ensure_root(pdf: pikepdf.Pdf) -> tuple[Any, Any]:
    """StructTreeRoot and its Document element, created when missing."""
    root = pdf.Root.get("/StructTreeRoot")
    if not _is_dict(root):
        root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
        pdf.Root.StructTreeRoot = root
        _write_parent_tree(pdf, {})
    doc_elem = None
    for k in _kids(root):
        if _is_elem(k) and _std(_name(k.get("/S")), _role_map(pdf)) == "Document":
            doc_elem = k
            break
    if doc_elem is None:
        old = [k for k in _kids(root)]
        doc_elem = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root))
        for k in old:
            if _is_elem(k):
                k.P = doc_elem
        _set_kids(doc_elem, old)
        root.K = Array([doc_elem])
    return root, doc_elem


def _page_key(pdf: pikepdf.Pdf, holder: Any, tree: dict[int, Any], key_name: str = "/StructParents") -> int:
    """The ParentTree key of a page or form (created on demand)."""
    if key_name in holder:
        try:
            k = int(holder[key_name])
            tree.setdefault(k, Array([]))
            return k
        except Exception:  # noqa: BLE001
            pass
    root = pdf.Root.StructTreeRoot
    nxt = int(root.get("/ParentTreeNextKey", 0) or 0)
    k = max([nxt, *(t + 1 for t in tree)]) if tree else nxt
    holder[key_name] = k
    tree[k] = Array([]) if key_name == "/StructParents" else None
    root.ParentTreeNextKey = k + 1
    return k


def _set_pt_mcid(tree: dict[int, Any], key: int, mcid: int, elem: Any) -> None:
    arr = tree.get(key)
    items = list(arr) if isinstance(arr, Array) else []
    while len(items) <= mcid:
        items.append(None)
    items[mcid] = elem
    tree[key] = Array(items)


def _attr(elem: Any, owner: str, create: bool = True) -> Any:
    """The attribute dictionary with ``/O owner`` in an element's /A (dict or array), created on demand."""
    a = elem.get("/A")
    cands = [a] if _is_dict(a) else [x for x in a if _is_dict(x)] if isinstance(a, Array) else []
    for d in cands:
        if _name(d.get("/O")) == owner.lstrip("/"):
            return d
    if not create:
        return None
    d = Dictionary(O=Name(owner))
    if a is None:
        elem.A = d
    elif isinstance(a, Array):
        a.append(d)
    else:
        elem.A = Array([a, d])
    return _attr(elem, owner, create=False)


def _page_index_map(pdf: pikepdf.Pdf) -> dict[tuple[int, int], int]:
    return {p.obj.objgen: i for i, p in enumerate(pdf.pages)}


def _clear_structure(pdf: pikepdf.Pdf) -> None:
    """Remove the structure tree and every back-reference to it (page /StructParents, annotation
    /StructParent). Content-stream marked content is handled separately."""
    if "/StructTreeRoot" in pdf.Root:
        del pdf.Root["/StructTreeRoot"]
    for page in pdf.pages:
        if "/StructParents" in page.obj:
            del page.obj["/StructParents"]
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for an in annots:
                if _is_dict(an) and "/StructParent" in an:
                    del an["/StructParent"]


def _forms(pdf: pikepdf.Pdf) -> list[Any]:
    """Every form XObject reachable from the pages' resources (one level of nesting deep)."""
    out, seen = [], set()

    def visit(res: Any, depth: int) -> None:
        if not _is_dict(res) or depth > 4:
            return
        xo = res.get("/XObject")
        if not _is_dict(xo):
            return
        for _k, v in xo.items():
            if not isinstance(v, pikepdf.Stream) or _name(v.get("/Subtype")) != "Form" or not v.is_indirect:
                continue
            if v.objgen in seen:
                continue
            seen.add(v.objgen)
            out.append(v)
            visit(v.get("/Resources"), depth + 1)

    for p in pdf.pages:
        visit(_resources(p.obj), 0)
    return out


def _strip_forms(pdf: pikepdf.Pdf, keep_artifacts: bool = True, skip: set | None = None) -> int:
    """Remove structure marked content inside form XObjects (their MCIDs would dangle otherwise)."""
    n = 0
    for f in _forms(pdf):
        if skip and f.objgen in skip:
            continue
        if "/StructParents" in f:
            del f["/StructParents"]
        ops = _parse(f)
        scan = _scan(ops, f.get("/Resources"), _ident())
        drop, replace = _strip_plan(scan, keep_artifacts)
        if drop or replace:
            out = [replace.get(i, ins) for i, ins in enumerate(ops) if i not in drop]
            f.write(pikepdf.unparse_content_stream(out))
            n += 1
    return n


# ---- page analysis for reading existing tags ---------------------------------------------------


class Analysis:
    """Lazily computed per-page data: content-stream scan, spans and marked-content bboxes/text."""

    def __init__(self, pdf: pikepdf.Pdf, fdoc: pymupdf.Document) -> None:
        self.pdf = pdf
        self.fdoc = fdoc
        self._cache: dict[int, dict[str, Any]] = {}
        self.page_map = _page_index_map(pdf)

    def page(self, i: int) -> dict[str, Any]:
        if i in self._cache:
            return self._cache[i]
        fpage = self.fdoc[i]
        tmat = fpage.transformation_matrix
        pg = self.pdf.pages[i]
        scan = _scan(_parse(pg), _resources(pg.obj), tmat)
        spans = _page_spans(fpage)
        index = SpanIndex(spans)
        boxes: dict[Any, pymupdf.Rect | None] = {}
        flat: list[tuple[Event, Any, bool]] = []  # every painting object, nested forms included
        nested: list[tuple[Event, Any, Any, bool]] = []  # objects inside forms: (event, form, key, artifact)

        # text pieces: [key, span, first char, end char]; an operator covers ``glyphs`` characters of its
        # span from where it starts (the last piece of a span runs to its end, absorbing any drift)
        pieces: list[list] = []

        def piece(key: Any, ev: Event, sp: SpanInfo, cur: int) -> int:
            n = len(sp.text)
            while cur >= n and sp.idx + 1 < len(spans):  # past this span: continue in the next one
                nxt = spans[sp.idx + 1]
                if (nxt.block, nxt.line) != (sp.block, sp.line):
                    break
                cur -= n
                sp, n = nxt, len(nxt.text)
            cur = min(cur, n)
            end = min(n, cur + ev.glyphs) if ev.glyphs else n
            pieces.append([key, sp, cur, end])
            return end

        def visit(sc: Scan, stm: Any, outer_key: Any, outer_art: bool, depth: int) -> None:
            prev: dict[int, tuple[SpanInfo, int]] = {}
            for ev in sc.events:
                key = ((stm.objgen, ev.mcid) if stm is not None else ev.mcid) if ev.mcid is not None else outer_key
                art = outer_art or ev.artifact
                if ev.kind == "form" and ev.xobj is not None and depth < 4:
                    inner = _scan(_parse(ev.xobj), ev.xobj.get("/Resources") or _resources(pg.obj), tmat, ev.ctm)
                    visit(inner, ev.xobj, key, art, depth + 1)
                    continue
                flat.append((ev, key, art))
                if stm is not None:
                    nested.append((ev, stm, key, art))
                if key is None:
                    continue
                if ev.kind == "text":
                    hit = prev.get(ev.bt) if ev.cont else None
                    if hit is None:
                        sp = index.match(ev.point)
                        if sp is None:
                            continue
                        xs = sp.char_x or [sp.origin.x]
                        cur = min(range(len(xs)), key=lambda j: abs(xs[j] - ev.point.x)) if ev.point else 0
                    else:
                        sp, cur = hit
                    end = piece(key, ev, sp, cur)
                    prev[ev.bt] = (pieces[-1][1], end)
                elif ev.bbox is not None:
                    boxes[key] = _union(boxes.get(key), ev.bbox & fpage.rect)

        visit(scan, None, None, False, 0)
        last: dict[int, list] = {}
        for pc in pieces:
            if pc[1].idx not in last or pc[2] >= last[pc[1].idx][2]:
                last[pc[1].idx] = pc
        for pc in last.values():
            pc[3] = len(pc[1].text)
        texts: dict[Any, list[str]] = defaultdict(list)
        seen: set[tuple] = set()
        for key, sp, a, b in pieces:
            if key is None or b <= a or (key, sp.idx, a) in seen:  # the same text painted twice (fake bold)
                continue
            seen.add((key, sp.idx, a))
            texts[key].append(sp.text[a:b])
            xs = sp.char_x
            x0 = xs[a] if 0 < a < len(xs) else sp.bbox.x0
            x1 = xs[b] if 0 < b < len(xs) else sp.bbox.x1
            boxes[key] = _union(boxes.get(key), pymupdf.Rect(x0, sp.bbox.y0, max(x0, x1), sp.bbox.y1))
        data = {
            "scan": scan,
            "flat": flat,
            "nested": nested,
            "spans": spans,
            "index": index,
            "boxes": boxes,
            "texts": {k: "".join(v) for k, v in texts.items()},
            "tmat": tmat,
            "rect": fpage.rect,
        }
        self._cache[i] = data
        return data

    def page_of(self, obj: Any) -> int | None:
        try:
            return self.page_map.get(obj.objgen) if obj is not None and obj.is_indirect else None
        except Exception:  # noqa: BLE001
            return None


@dataclass
class ElemInfo:
    pages: list[int]
    mcids: list[tuple[int, int]]  # (page, mcid)
    annots: list[tuple[int, Any]]
    boxes: dict[int, pymupdf.Rect]  # page -> own + descendants bbox
    text: str
    stm_mcids: list[tuple[int, Any, int]] = field(default_factory=list)  # (page, form XObject, mcid)


def _elem_info(an: Analysis, obj: Any, memo: dict, inherited_pg: Any = None, depth: int = 0) -> ElemInfo:
    key = obj.objgen if obj.is_indirect else id(obj)
    if key in memo:
        return memo[key]
    pg = obj.get("/Pg") if _is_dict(obj.get("/Pg")) else inherited_pg
    mcids: list[tuple[int, int]] = []
    stm_mcids: list[tuple[int, Any, int]] = []
    annots: list[tuple[int, Any]] = []
    boxes: dict[int, pymupdf.Rect] = {}
    texts: list[str] = []
    pages: list[int] = []

    def add_page(p: int | None) -> None:
        if p is not None and p not in pages:
            pages.append(p)

    for k in _kids(obj):
        if isinstance(k, int):
            p = an.page_of(pg)
            if p is not None:
                mcids.append((p, k))
                add_page(p)
                d = an.page(p)
                boxes[p] = _union(boxes.get(p), d["boxes"].get(k)) or boxes.get(p)
                if d["texts"].get(k):
                    texts.append(d["texts"][k])
        elif _is_dict(k) and _name(k.get("/Type")) == "MCR":
            p = an.page_of(k.get("/Pg") if _is_dict(k.get("/Pg")) else pg)
            try:
                m = int(k.get("/MCID"))
            except Exception:  # noqa: BLE001
                continue
            if p is not None:
                stm = k.get("/Stm")
                if stm is not None and stm.is_indirect:
                    stm_mcids.append((p, stm, m))  # lives in a form XObject, not in the page stream
                else:
                    mcids.append((p, m))
                add_page(p)
                key = (stm.objgen, m) if stm is not None and stm.is_indirect else m
                d = an.page(p)
                boxes[p] = _union(boxes.get(p), d["boxes"].get(key)) or boxes.get(p)
                if d["texts"].get(key):
                    texts.append(d["texts"][key])
        elif _is_dict(k) and _name(k.get("/Type")) == "OBJR":
            p = an.page_of(k.get("/Pg") if _is_dict(k.get("/Pg")) else pg)
            o = k.get("/Obj")
            annots.append((p, o))
            add_page(p)
            if p is not None and _is_dict(o) and isinstance(o.get("/Rect"), Array):
                try:
                    r = pymupdf.Rect([float(v) for v in o.Rect]) * an.page(p)["tmat"]
                    r.normalize()
                    boxes[p] = _union(boxes.get(p), r) or boxes.get(p)
                except Exception:  # noqa: BLE001
                    pass
        elif _is_elem(k) and depth < 80:
            ci = _elem_info(an, k, memo, pg, depth + 1)
            for p in ci.pages:
                add_page(p)
            for p, b in ci.boxes.items():
                boxes[p] = _union(boxes.get(p), b) or boxes.get(p)
            if ci.text:
                texts.append(ci.text)
    info = ElemInfo(
        pages, mcids, annots, {p: b for p, b in boxes.items() if b is not None}, " ".join(texts)[:2000], stm_mcids
    )
    memo[key] = info
    return info


def _attr_dicts(elem: Any, owner: str) -> list[Any]:
    """Every attribute dictionary with ``/O owner`` in an element's /A: a single dictionary, an array of
    dictionaries, or an array where dictionaries are followed by revision numbers."""
    a = elem.get("/A") if _is_dict(elem) else None
    cands = [a] if _is_dict(a) else [x for x in a if _is_dict(x)] if isinstance(a, Array) else []
    return [d for d in cands if _name(d.get("/O")) == owner.lstrip("/")]


def _table_attrs(elem: Any) -> dict[str, Any]:
    """The /Table attributes of an element merged in order (later revisions override earlier ones)."""
    out: dict[str, Any] = {}
    for d in _attr_dicts(elem, "/Table"):
        for k, v in d.items():
            if k != "/O":
                out[k] = v
    return out


def _pos_int(v: Any, default: int = 1) -> int:
    try:
        return max(1, int(v)) if v is not None else default
    except Exception:  # noqa: BLE001
        return default


def _classes_of(elem: Any) -> list[str]:
    """Class names in /C: a name, or an array of names possibly followed by revision numbers."""
    c = elem.get("/C") if _is_dict(elem) else None
    if isinstance(c, Name):
        return [_name(c)]
    if isinstance(c, Array):
        return [_name(x) for x in c if isinstance(x, Name)]
    return []


def _json_value(v: Any, depth: int = 0) -> Any:
    """A PDF attribute value as JSON (names without the slash)."""
    if isinstance(v, Name):
        return _name(v)
    if isinstance(v, String):
        return str(v)
    if isinstance(v, bool):
        return v
    if isinstance(v, int | float):
        return v
    if isinstance(v, Array) and depth < 4:
        return [_json_value(x, depth + 1) for x in v]
    if _is_dict(v) and depth < 4:
        return {k[1:]: _json_value(x, depth + 1) for k, x in v.items()}
    try:
        return float(v)  # pikepdf decimals
    except Exception:  # noqa: BLE001
        return _text(v)


def _class_map(pdf: pikepdf.Pdf) -> dict[str, list[dict[str, Any]]]:
    root = pdf.Root.get("/StructTreeRoot")
    cm = root.get("/ClassMap") if _is_dict(root) else None
    out: dict[str, list[dict[str, Any]]] = {}
    if _is_dict(cm):
        for k, v in cm.items():
            items = [v] if _is_dict(v) else [x for x in v if _is_dict(x)] if isinstance(v, Array) else []
            out[k[1:]] = [_json_value(x) for x in items]
    return out


def _elem_json(an: Analysis, ref: ElemRef, info: ElemInfo, rolemap: dict[str, str], include_text: bool) -> dict:
    o = ref.obj
    tag = _name(o.get("/S"))
    page = info.pages[0] if info.pages else None
    d: dict[str, Any] = {
        "id": ref.id,
        "type": tag,
        "role": _std(tag, rolemap),
        "title": _text(o.get("/T")),
        "alt": _text(o.get("/Alt")),
        "actual_text": _text(o.get("/ActualText")),
        "lang": _text(o.get("/Lang")),
        "expansion": _text(o.get("/E")),
        "page": page + 1 if page is not None else None,
        "pages": [p + 1 for p in info.pages],
        "mcids": [{"page": p + 1, "mcid": m} for p, m in info.mcids]
        + [{"page": p + 1, "mcid": m, "form_xref": stm.objgen[0]} for p, stm, m in info.stm_mcids],
        "annotations": [
            {"page": (p + 1) if p is not None else None,
             "xref": a.objgen[0] if _is_dict(a) and a.is_indirect else None,
             "subtype": _name(a.get("/Subtype")) if _is_dict(a) else None}
            for p, a in info.annots
        ],
        "bbox": _rect_list(info.boxes.get(page)) if page is not None else None,
        "element_id": _text(o.get("/ID")),
        "classes": _classes_of(o),
        "children": [],
    }  # fmt: skip
    role = d["role"]
    tattr = _table_attrs(o)
    if role in CELL_TYPES or tattr:
        d["rowspan"] = _pos_int(tattr.get("/RowSpan"))
        d["colspan"] = _pos_int(tattr.get("/ColSpan"))
        d["scope"] = _name(tattr.get("/Scope")) or None
        hdrs = tattr.get("/Headers")
        d["headers"] = [str(h) for h in hdrs if isinstance(h, String)] if isinstance(hdrs, Array) else []
        if role == "Table" and tattr.get("/Summary") is not None:
            d["summary"] = _text(tattr.get("/Summary"))
    if include_text:
        d["text"] = info.text[:200]
    return d


def _tree_json(pdf: pikepdf.Pdf, an: Analysis, include_text: bool = True) -> list[dict]:
    rolemap = _role_map(pdf)
    memo: dict = {}
    refs = _walk(pdf)
    nodes: dict[str, dict] = {}
    roots: list[dict] = []
    for r in refs:
        info = _elem_info(an, r.obj, memo)
        j = _elem_json(an, r, info, rolemap, include_text)
        nodes[r.id] = j
        parent_id = r.id.rsplit(".", 1)[0] if "." in r.id else None
        if parent_id and parent_id in nodes:
            nodes[parent_id]["children"].append(j)
        else:
            roots.append(j)
    return roots


def _untagged_counts(an: Analysis) -> list[dict[str, int]]:
    out = []
    for i in range(an.fdoc.page_count):
        flat = an.page(i)["flat"]
        c = Counter("artifact" if art else "tagged" if key is not None else "untagged" for _e, key, art in flat)
        out.append({"page": i + 1, "untagged": c["untagged"], "tagged": c["tagged"], "artifacts": c["artifact"]})
    return out


def _page_items(
    pdf: pikepdf.Pdf, an: Analysis, page: int, refs: list[ElemRef] | None = None, memo: dict | None = None
) -> list[dict]:
    """Reading-order units of one page: the first non-grouping elements with content on it, in tree order."""
    refs = refs if refs is not None else _walk(pdf)
    rolemap = _role_map(pdf)
    memo = memo if memo is not None else {}
    items: list[dict] = []
    skip = None  # refs are depth first, so a skipped subtree is one contiguous run of ids
    for r in refs:
        if skip is not None and r.id.startswith(skip):
            continue
        skip = None
        tag = _name(r.obj.get("/S"))
        role = _std(tag, rolemap)
        info = _elem_info(an, r.obj, memo)
        if page not in info.pages:
            skip = r.id + "."
            continue
        if role in GROUPING_TYPES:
            continue
        skip = r.id + "."
        items.append(
            {"id": r.id, "type": tag, "role": role, "bbox": info.boxes.get(page), "text": info.text[:160], "ref": r}
        )
    return items


def _apply_order(pdf: pikepdf.Pdf, items: list[dict], order: list[str]) -> list[str]:
    """Permute siblings so the listed items appear in ``order``; returns warnings."""
    by_id = {it["id"]: it for it in items}
    unknown = [i for i in order if i not in by_id]
    if unknown:
        raise HTTPException(status_code=422, detail=f"Not reading-order elements of this page: {unknown[:10]}")
    if len(set(order)) != len(order):
        raise HTTPException(status_code=422, detail="Duplicate ids in order")
    groups: dict[Any, list[dict]] = {}
    parents: dict[Any, Any] = {}
    for eid in order:
        ref: ElemRef = by_id[eid]["ref"]
        pkey = ref.parent.objgen if ref.parent.is_indirect else id(ref.parent)
        groups.setdefault(pkey, []).append(by_id[eid])
        parents[pkey] = ref.parent
    for pkey, members in groups.items():
        parent = parents[pkey]
        kids = _kids(parent)
        slots = [i for i, k in enumerate(kids) if _is_dict(k) and any(_same(k, m["ref"].obj) for m in members)]
        for slot, m in zip(slots, members, strict=False):
            kids[slot] = m["ref"].obj
        _set_kids(parent, kids)
    warnings = []
    if len(groups) > 1:
        warnings.append(
            "Some elements sit in different containers; order was applied within each container. "
            "Use the tags editor's move operation to change containers."
        )
    return warnings


# ---- autotag -----------------------------------------------------------------------------------


class _Seq:
    """Book-keeping for marked-content sequences of one content stream."""

    def __init__(self, stm: Any = None, start_mcid: int = 0) -> None:
        self.next = start_mcid
        self.stm = stm
        self.mcid_leaf: dict[int, Node] = {}
        self.entry_of: dict[int, list] = {}
        self.artifacts = 0


def _split_show(ins: Any, nbytes: int) -> tuple[Any, Any] | None:
    """Split a ``Tj``/``TJ`` after ``nbytes`` bytes of string data into two operators of the same kind.

    The second operator continues at the text position the first one leaves, so the page renders exactly
    as before. ``None`` when the operator holds no more than ``nbytes`` bytes."""
    op = str(ins.operator)
    if op == "Tj" and ins.operands and isinstance(ins.operands[0], String):
        data = bytes(ins.operands[0])
        if len(data) <= nbytes:
            return None
        return _instr([String(data[:nbytes])], "Tj"), _instr([String(data[nbytes:])], "Tj")
    if op == "TJ" and ins.operands and isinstance(ins.operands[0], Array):
        first: list = []
        second: list = []
        left = nbytes
        for item in ins.operands[0]:
            if second or left <= 0 and isinstance(item, String):
                second.append(item)
            elif isinstance(item, String):
                data = bytes(item)
                if len(data) <= left:
                    first.append(item)
                    left -= len(data)
                else:
                    first.append(String(data[:left]))
                    second.append(String(data[left:]))
                    left = 0
            else:
                first.append(item)  # kerning before the split point stays with the marker
        if left > 0 or not second:
            return None
        return _instr([Array(first)], "TJ"), _instr([Array(second)], "TJ")
    return None


def _split_marker_ops(
    ops: list, resources: Any, tmat: pymupdf.Matrix, ctm0: pymupdf.Matrix | None, plan: PagePlan, index: SpanIndex
) -> tuple[list, dict[int, tuple[Node, Node, tuple]]]:
    """Split text operators that paint a list marker together with the item text ("1. Open the file").

    The operator is cut after the marker's bytes (one per character for simple fonts, two for
    Identity-encoded composite fonts), so the marker can be marked as ``Lbl`` and the rest as ``LBody``.
    Returns the new operators and {index of the marker half: (Lbl, LBody, sort key)}.
    """
    by_lead = {v[3]: (body_id, v) for body_id, v in plan.lbl_split.items()}
    if not by_lead:
        return ops, {}
    scan = _scan(ops, resources, tmat, ctm0)
    starts = [ev.point for ev in scan.events if ev.kind == "text" and ev.point is not None]
    fonts = resources.get("/Font") if _is_dict(resources) else None
    font_at: dict[int, str | None] = {}
    cur: str | None = None
    stack: list[str | None] = []
    for i, ins in enumerate(ops):
        op = str(ins.operator)
        if op == "q":
            stack.append(cur)
        elif op == "Q":
            cur = stack.pop() if stack else cur
        elif op == "Tf" and ins.operands:
            cur = str(ins.operands[0])
        elif op in ("Tj", "TJ"):
            font_at[i] = cur
    splits: dict[int, tuple[Any, Any, Node, Node, tuple]] = {}
    for ev in scan.events:
        if ev.kind != "text" or ev.cont or ev.start not in font_at or ev.point is None:
            continue
        s = index.match(ev.point)
        if s is None or s.idx not in by_lead or abs(ev.point.x - s.origin.x) > 1.0:
            continue
        body_id, (lbl, oy, bx, _lead, k) = by_lead[s.idx]
        body = plan.owner.get(s.idx)
        if not isinstance(body, Node) or id(body) != body_id:
            continue
        if any(abs(p.y - oy) < 2 and abs(p.x - bx) < 1.5 for p in starts):
            continue  # the item text has its own operator already
        font = fonts.get(font_at[ev.start]) if _is_dict(fonts) and font_at[ev.start] else None
        if not _is_dict(font):
            continue
        if _name(font.get("/Subtype")) == "Type0":
            if _name(font.get("/Encoding")) not in ("Identity-H", "Identity-V"):
                continue
            nbytes = 2 * k
        else:
            nbytes = k
            ins = ops[ev.start]
            raw = bytes(ins.operands[0]) if str(ins.operator) == "Tj" else b"".join(
                bytes(x) for x in ins.operands[0] if isinstance(x, String)
            )
            if raw[:k].decode("latin-1") != s.text[:k]:
                continue  # custom encoding: cannot tell where the marker ends
        parts = _split_show(ops[ev.start], nbytes)
        if parts is not None:
            splits[ev.start] = (*parts, lbl, body, s.key)
    if not splits:
        return ops, {}
    out: list = []
    marks: dict[int, tuple[Node, Node, tuple]] = {}
    for i, ins in enumerate(ops):
        if i in splits:
            a, b, lbl, body, key = splits[i]
            marks[len(out)] = (lbl, body, key)
            out.extend((a, b))
        else:
            out.append(ins)
    return out, marks


def _tag_stream(
    pdf: pikepdf.Pdf,
    ops: list,
    resources: Any,
    tmat: pymupdf.Matrix,
    ctm0: pymupdf.Matrix | None,
    plan: PagePlan,
    index: SpanIndex,
    page_rect: pymupdf.Rect,
    seq: _Seq,
    form_uses: Counter,
    depth: int,
    form_jobs: list,
) -> list:
    """Assign every painting object of one stream to a leaf/artifact and return the rewritten operators."""
    ops, lbl_ops = _split_marker_ops(ops, resources, tmat, ctm0, plan, index)
    scan = _scan(ops, resources, tmat, ctm0)
    do_renames: dict[int, Any] = {}
    targets: dict[int, Hashable | None] = {}
    sort_keys: dict[int, tuple] = {}
    prev: dict[int, tuple[Hashable | None, tuple]] = {}
    leaf_boxes = [n for n in plan.leaves if n.bbox is not None and n.annot is None]
    starts = [ev.point for ev in scan.events if ev.kind == "text" and ev.point is not None]
    split = {
        k: v for k, v in plan.lbl_split.items()
        if any(abs(p.y - v[1]) < 2 and abs(p.x - v[2]) < 1.5 for p in starts)
    }  # fmt: skip
    for ev in scan.events:
        tgt: Hashable | None
        key: tuple = ()
        if ev.kind == "text":
            if ev.start in lbl_ops or ev.start - 1 in lbl_ops:  # the two halves of a split marker operator
                lbl, body_node, key = lbl_ops.get(ev.start) or lbl_ops[ev.start - 1]
                tgt = lbl if ev.start in lbl_ops else body_node
            elif ev.cont and ev.bt in prev:
                tgt, key = prev[ev.bt]
            else:
                s = index.match(ev.point)
                if s is not None:
                    tgt, key = plan.owner.get(s.idx), s.key
                    if tgt is None:
                        tgt = ARTIFACT_PLAIN
                    elif id(tgt) in split:
                        lbl, oy, bx = split[id(tgt)][:3]
                        if abs(ev.point.y - oy) < 2 and ev.point.x < bx - 1:
                            tgt = lbl  # the bullet's own text operator
                elif ev.point is None or not page_rect.contains(ev.point) or not leaf_boxes:
                    tgt, key = ARTIFACT_PLAIN, ()
                else:
                    near = min(leaf_boxes, key=lambda n: _dist(n.bbox, ev.point))
                    tgt, key = near, (round(ev.point.y / 3), ev.point.x)
            prev[ev.bt] = (tgt, key)
        elif ev.kind in ("image", "inline"):
            tgt = plan.figures.get(ev.start, ARTIFACT_PLAIN) if depth == 0 else _form_figure(plan, ev)
            key = (round(ev.bbox.y0 / 3), ev.bbox.x0) if ev.bbox is not None else ()
        elif ev.kind == "form":
            tgt, key = _form_target(pdf, ev, plan, index, form_uses, depth, form_jobs, resources, do_renames)
        else:
            tgt = ARTIFACT_PLAIN
        targets[ev.start] = tgt
        sort_keys[ev.start] = key

    def begin(tgt: Hashable, ev: Event) -> pikepdf.ContentStreamInstruction:
        if isinstance(tgt, tuple):
            seq.artifacts += 1
            return _artifact_instr(tgt)
        node: Node = tgt  # type: ignore[assignment]
        mcid = seq.next
        seq.next += 1
        seq.mcid_leaf[mcid] = node
        ref = mcid if seq.stm is None else ("stm", seq.stm, mcid)
        entry = [sort_keys.get(ev.start, ()), ref]
        node.entries.append(entry)
        seq.entry_of[mcid] = entry
        _place(node, entry[0])
        return _instr([Name("/" + node.tag), Dictionary(MCID=mcid)], "BDC")

    def extend(tgt: Hashable, ev: Event) -> None:
        if isinstance(tgt, Node) and tgt.entries:
            k = sort_keys.get(ev.start, ())
            if k and (not tgt.entries[-1][0] or k < tgt.entries[-1][0]):
                tgt.entries[-1][0] = k

    drop, replace = _strip_plan(scan)
    replace.update(do_renames)
    return _rewrite(scan, targets, begin, extend, drop, replace)


def _dist(r: pymupdf.Rect, p: pymupdf.Point) -> float:
    dx = max(r.x0 - p.x, 0, p.x - r.x1)
    dy = max(r.y0 - p.y, 0, p.y - r.y1)
    return math.hypot(dx, dy)


def _place(node: Node, key: tuple) -> None:
    """Insert an inline child (a Link in a paragraph, a Figure in a cell) into its parent leaf once."""
    if node.parent_leaf is not None and not node.placed:
        node.placed = True
        node.parent_leaf.entries.append([key, node])
        _place(node.parent_leaf, key)


def _form_figure(plan: PagePlan, ev: Event) -> Hashable:
    if ev.bbox is None or ev.bbox.width < 4 or ev.bbox.height < 4:
        return ARTIFACT_PLAIN
    if not plan.tag_figures:
        return ("artifact", "Layout", None)
    fig = Node("Figure", plan.page, pymupdf.Rect(ev.bbox), leaf=True, alt="")
    fig.attrs["/Layout"] = {"/Placement": Name("/Block")}
    plan.items.append(fig)
    plan.leaves.append(fig)
    return fig


def _form_has_images(form: Any) -> bool:
    res = form.get("/Resources")
    xo = res.get("/XObject") if _is_dict(res) else None
    if not _is_dict(xo):
        return False
    return any(isinstance(v, pikepdf.Stream) and _name(v.get("/Subtype")) == "Image" for _k, v in xo.items())


def _clone_form(pdf: pikepdf.Pdf, ev: Event, resources: Any, do_renames: dict[int, Any]) -> Event | None:
    """Copy a form XObject (same raw, still-encoded data and dictionary) under a new resource name and point
    this ``Do`` at the copy. The page renders identically; the copy can then carry its own marked content."""
    xobjs = resources.get("/XObject") if _is_dict(resources) else None
    form = ev.xobj
    if not _is_dict(xobjs) or not isinstance(form, pikepdf.Stream):
        return None
    try:
        clone = pikepdf.Stream(pdf, form.read_raw_bytes())
        for k, v in form.stream_dict.items():
            if k not in ("/Length", "/StructParents", "/StructParent"):
                clone[k] = v
        clone = pdf.make_indirect(clone)
    except Exception:  # noqa: BLE001
        return None
    n = 0
    while f"/FolioA11yFm{n}" in xobjs:
        n += 1
    name = f"/FolioA11yFm{n}"
    xobjs[name] = clone
    do_renames[ev.start] = _instr([Name(name)], "Do")
    return dc_replace(ev, xobj=clone, xref=clone.objgen[0], name=name[1:])


def _form_target(
    pdf: pikepdf.Pdf,
    ev: Event,
    plan: PagePlan,
    index: SpanIndex,
    form_uses: Counter,
    depth: int,
    form_jobs: list,
    resources: Any = None,
    do_renames: dict[int, Any] | None = None,
) -> tuple[Hashable | None, tuple]:
    """Decide how a form XObject is tagged: tag inside it (single-use forms with several elements), wrap
    the ``Do`` in the element its text belongs to, or mark it as a Figure / an artifact."""
    box = ev.bbox
    key = (round(box.y0 / 3), box.x0) if box is not None else ()
    inside = [s for s in index.spans if box is not None and box.contains((s.bbox.tl + s.bbox.br) / 2)]
    owners = Counter(plan.owner.get(s.idx) for s in inside if isinstance(plan.owner.get(s.idx), Node))
    if len(owners) > 1 and depth < 4 and ev.xref is not None:
        if form_uses[ev.xref] == 1:
            form_jobs.append((ev, depth))
            return None, key
        clone = _clone_form(pdf, ev, resources, do_renames) if do_renames is not None else None
        # a form painted several times: this use gets its own copy to tag inside
        if clone is not None and clone.xref is not None:
            form_uses[clone.xref] = 1
            form_jobs.append((clone, depth))
            return None, key
    if owners:
        node = owners.most_common(1)[0][0]
        first = min((s for s in inside if plan.owner.get(s.idx) is node), key=lambda s: s.key)
        return node, first.key
    if inside:
        return ARTIFACT_PLAIN, key
    if ev.xobj is not None and _form_has_images(ev.xobj) and box is not None and box.width >= 4 and box.height >= 4:
        return _form_figure(plan, ev), key
    return ARTIFACT_PLAIN, key


def _build(pdf: pikepdf.Pdf, node: Node, parent: Any, page_obj: Any, bbox_pdf: Callable, counts: Counter) -> Any:
    """Create the pikepdf structure element for a node (``None`` when it ended up empty)."""
    obj = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + node.tag), P=parent, Pg=page_obj))
    node.obj = obj
    kids: list = []
    if node.leaf:
        for _key, ref in sorted(node.entries, key=lambda e: e[0] or (1e9,)):
            if isinstance(ref, int):
                kids.append(ref)
            elif isinstance(ref, tuple) and ref[0] == "stm":
                kids.append(Dictionary(Type=Name.MCR, Pg=page_obj, MCID=ref[2], Stm=ref[1]))
            elif isinstance(ref, Node):
                child = _build(pdf, ref, obj, page_obj, bbox_pdf, counts)
                if child is not None:
                    kids.append(child)
        if node.annot is not None:
            annot = pdf.get_object(node.annot, 0)
            kids.append(Dictionary(Type=Name.OBJR, Obj=annot, Pg=page_obj))
    else:
        for k in node.kids:
            child = _build(pdf, k, obj, page_obj, bbox_pdf, counts)
            if child is not None:
                kids.append(child)
    if not kids and node.tag not in CELL_TYPES:
        node.obj = None
        return None
    _set_kids(obj, kids)
    if node.tag == "Figure" or node.tag == "Form":
        if node.tag == "Figure":
            obj.Alt = String(node.alt or "")
        if node.bbox is not None:
            node.attrs.setdefault("/Layout", {})["/BBox"] = Array(bbox_pdf(node.bbox))
    for owner, vals in node.attrs.items():
        d = _attr(obj, owner)
        for k, v in vals.items():
            d[k] = v
    counts[node.tag] += 1
    return obj


def _to_pdf_box(tmat: pymupdf.Matrix) -> Callable[[pymupdf.Rect], list[float]]:
    inv = ~tmat

    def conv(r: pymupdf.Rect) -> list[float]:
        q = pymupdf.Rect(r) * inv
        q.normalize()
        return [round(q.x0, 2), round(q.y0, 2), round(q.x1, 2), round(q.y1, 2)]

    return conv


def _set_title_lang(pdf: pikepdf.Pdf, title: str | None, lang: str | None, display: bool | None = True) -> None:
    if lang:
        pdf.Root.Lang = String(lang)
    if title is not None:
        if title:
            pdf.docinfo["/Title"] = String(title)
        elif "/Title" in pdf.docinfo:
            del pdf.docinfo["/Title"]
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as meta:
            if title:
                meta["dc:title"] = title
            elif "dc:title" in meta:
                del meta["dc:title"]
    if display is not None:
        vp = pdf.Root.get("/ViewerPreferences")
        if not _is_dict(vp):
            vp = Dictionary()
            pdf.Root.ViewerPreferences = vp
        vp.DisplayDocTitle = bool(display)


def _check_lang(lang: str | None) -> str | None:
    if lang is None or not lang.strip():
        return None
    lang = lang.strip()
    if not _LANG_RE.match(lang):
        raise HTTPException(status_code=422, detail=f"Invalid language tag {lang!r} (use BCP 47, e.g. en-US)")
    return lang


@router.post("/autotag", response_model=ToolResult)
def autotag(req: AutotagRequest):
    """Add a complete structure tree (tags) to the document without changing how any page looks."""
    lang = _check_lang(req.language)
    pdf, fdoc, sf = _open(req.file_id, req.password)
    warnings: list[str] = []
    try:
        if _is_dict(pdf.Root.get("/StructTreeRoot")) and not req.overwrite_existing_tags:
            raise HTTPException(
                status_code=409,
                detail="This PDF is already tagged. Enable 'Replace existing tags' to auto-tag it again.",
            )
        _clear_structure(pdf)
        n = len(pdf.pages)
        all_spans = [_page_spans(fdoc[i]) for i in range(n)]
        all_lines = [_lines(s) for s in all_spans]
        body, levels = _heading_levels(all_spans)
        if req.heading_detection != "font-size":
            levels = {}
        margins = _margin_lines(fdoc, all_lines, 0.1, body)

        # form usage counts decide whether a form can carry its own marked content
        form_uses: Counter = Counter()
        scans: list[Scan] = []
        for i in range(n):
            pg = pdf.pages[i]
            scan = _scan(_parse(pg), _resources(pg.obj), fdoc[i].transformation_matrix)
            scans.append(scan)
            form_uses.update(ev.xref for ev in scan.events if ev.kind == "form" and ev.xref is not None)
        for form in _forms(pdf):
            fscan = _scan(_parse(form), form.get("/Resources"), _ident())
            form_uses.update(ev.xref for ev in fscan.events if ev.kind == "form" and ev.xref is not None)

        root, doc_elem = _ensure_root(pdf)
        tree: dict[int, Any] = {}
        counts: Counter = Counter()
        doc_kids: list = []
        artifacts = 0
        recursed_forms: set = set()
        first_heading: str | None = None
        for i in range(n):
            fpage = fdoc[i]
            tmat = fpage.transformation_matrix
            pg = pdf.pages[i]
            plan = _plan_page(i, fpage, all_spans[i], all_lines[i], scans[i], req, levels, margins)
            warnings.extend(plan.warnings)
            index = SpanIndex(all_spans[i])
            seq = _Seq()
            form_jobs: list[tuple[Event, int]] = []
            new_ops = _tag_stream(
                pdf, scans[i].ops, _resources(pg.obj), tmat, None, plan, index, fpage.rect, seq, form_uses, 0, form_jobs
            )
            form_seqs: list[tuple[Any, _Seq]] = []
            while form_jobs:  # single-use forms holding several elements carry their own marked content
                ev, depth = form_jobs.pop(0)
                form = ev.xobj
                if form.objgen in recursed_forms:
                    continue
                fseq = _Seq(stm=form)
                fops = _tag_stream(
                    pdf, _parse(form), form.get("/Resources") or _resources(pg.obj), tmat, ev.ctm, plan, index,
                    fpage.rect, fseq, form_uses, depth + 1, form_jobs,
                )  # fmt: skip
                form.write(pikepdf.unparse_content_stream(fops))
                recursed_forms.add(form.objgen)
                form_seqs.append((form, fseq))
                artifacts += fseq.artifacts
            if scans[i].ops:
                _write_stream(pdf, pg, new_ops, True)
            for leaf in plan.leaves:  # links whose text never showed up still belong in their paragraph
                if leaf.annot is not None and leaf.parent_leaf is not None and not leaf.placed and leaf.bbox:
                    _place(leaf, (round(leaf.bbox.y0 / 3), leaf.bbox.x0))
            artifacts += seq.artifacts

            # structure for this page, in reading order
            for n_ in plan.items:
                if n_.bbox is None:
                    n_.bbox = _subtree_box(n_)
            ordered = _order(plan.items, req.reading_order, lambda it: it.bbox)
            conv = _to_pdf_box(tmat)
            for item in ordered:
                obj = _build(pdf, item, doc_elem, pg.obj, conv, counts)
                if obj is not None:
                    doc_kids.append(obj)
                    if first_heading is None and item.tag == "H1" and item.text.strip():
                        first_heading = item.text.strip()
            if seq.mcid_leaf:
                key = _page_key(pdf, pg.obj, tree)
                tree[key] = Array([seq.mcid_leaf[m].obj for m in range(seq.next)])
            for form, fseq in form_seqs:
                if fseq.mcid_leaf:
                    key = _page_key(pdf, form, tree)
                    tree[key] = Array([fseq.mcid_leaf[m].obj for m in range(fseq.next)])
            for leaf in plan.leaves:
                if leaf.annot is not None and leaf.obj is not None:
                    annot = pdf.get_object(leaf.annot, 0)
                    key = _page_key(pdf, annot, tree, "/StructParent")
                    tree[key] = leaf.obj
            if pg.obj.get("/Annots") is not None:
                pg.obj.Tabs = Name.S
        _strip_forms(pdf, keep_artifacts=True, skip=recursed_forms)
        _set_kids(doc_elem, doc_kids)
        _write_parent_tree(pdf, tree)
        pdf.Root.MarkInfo = Dictionary(Marked=True)

        title = (
            (req.title or "").strip() or _text(pdf.docinfo.get("/Title")) or first_heading or sf.name.rsplit(".", 1)[0]
        )
        lang = lang or _text(pdf.Root.get("/Lang"))
        if not lang:
            warnings.append("No document language set; screen readers will guess. Set one (e.g. en-US).")
        _set_title_lang(pdf, title, lang, True)
        out = _save(pdf, sf, "-tagged")
    finally:
        _close(pdf, fdoc)
    figures_without_alt = counts.get("Figure", 0)
    data = {
        "pages": n,
        "tags_created": dict(sorted(counts.items())),
        "elements": sum(counts.values()),
        "headings": sum(v for k, v in counts.items() if re.fullmatch(r"H\d", k)),
        "figures": counts.get("Figure", 0),
        "figures_without_alt": figures_without_alt,
        "tables": counts.get("Table", 0),
        "lists": counts.get("L", 0),
        "artifact_sequences": artifacts,
        "title": title,
        "language": lang,
    }
    if figures_without_alt:
        warnings.append(f"{figures_without_alt} figure(s) need alternate text; use the Alt Text tool.")
    return ToolResult(outputs=[file_out(out, n)], data=data, warnings=warnings)


# ---- tags tree -------------------------------------------------------------------------------


def _tags_report(file_id: str, password: str | None, include_text: bool = True) -> dict:
    pdf, fdoc, _sf = _open(file_id, password)
    try:
        an = Analysis(pdf, fdoc)
        tree = _tree_json(pdf, an, include_text)
        counts: Counter = Counter()

        def count(nodes: list[dict]) -> None:
            for nd in nodes:
                counts[nd["type"]] += 1
                count(nd["children"])

        count(tree)
        mi = pdf.Root.get("/MarkInfo")
        untagged = _untagged_counts(an)
        return {
            "tagged": _is_dict(pdf.Root.get("/StructTreeRoot")),
            "marked": bool(_is_dict(mi) and mi.get("/Marked")),
            "language": _text(pdf.Root.get("/Lang")),
            "title": _text(pdf.docinfo.get("/Title")),
            "role_map": _role_map(pdf),
            "class_map": _class_map(pdf),
            "element_counts": dict(sorted(counts.items())),
            "untagged_total": sum(u["untagged"] for u in untagged),
            "untagged": untagged,
            "tree": tree,
        }
    finally:
        _close(pdf, fdoc)


@router.get("/tags/{file_id}")
def get_tags(file_id: str, password: str | None = None, include_text: bool = True):
    """The structure tree as nested JSON plus the untagged content count of every page."""
    return _tags_report(file_id, password, include_text)


@router.post("/tags", response_model=ToolResult)
def post_tags(req: TagsRequest):
    """Same as GET /tags/{file_id}, for the generic tool page."""
    return ToolResult(data=_tags_report(req.file_id, req.password, req.include_text))


def _check_type(pdf: pikepdf.Pdf, tag: str | None, role: str | None, allow_custom: bool) -> str:
    if not tag or not _TYPE_RE.match(tag):
        raise HTTPException(status_code=422, detail=f"Invalid structure type {tag!r}")
    if tag in STANDARD_TYPES:
        return tag
    rolemap = _role_map(pdf)
    if tag in rolemap:
        return tag
    if not allow_custom:
        raise HTTPException(
            status_code=422, detail=f"{tag!r} is not a standard structure type; use 'rename' with a 'role' to map it"
        )
    if not role or role not in STANDARD_TYPES:
        raise HTTPException(status_code=422, detail=f"Custom type {tag!r} needs a standard 'role' to map to")
    root, _doc = _ensure_root(pdf)
    rm = root.get("/RoleMap")
    if not _is_dict(rm):
        rm = Dictionary()
        root.RoleMap = rm
    rm["/" + tag] = Name("/" + role)
    return tag


def _subtree_contains(obj: Any, target: Any, depth: int = 0) -> bool:
    if _same(obj, target):
        return True
    if depth > 80:
        return False
    return any(_is_elem(k) and _subtree_contains(k, target, depth + 1) for k in _kids(obj))


def _detach(pdf: pikepdf.Pdf, obj: Any) -> tuple[Any, int]:
    parent = _parent_of(pdf, obj)
    kids = _kids(parent)
    for i, k in enumerate(kids):
        if _is_dict(k) and _same(k, obj):
            del kids[i]
            _set_kids(parent, kids)
            return parent, i
    return parent, -1


def _pt_replace(tree: dict[int, Any], old: Any, new: Any | None) -> None:
    for k, v in list(tree.items()):
        if isinstance(v, Array):
            items = list(v)
            changed = False
            for i, x in enumerate(items):
                if _is_dict(x) and _same(x, old):
                    items[i] = new
                    changed = True
            if changed:
                tree[k] = Array(items)
        elif _is_dict(v) and _same(v, old):
            tree[k] = new


# ---- region tagging (Acrobat "Touch Up Reading Order": draw a box, pick a type) ---------------------

SCOPES = {"row": "Row", "column": "Column", "both": "Both"}
_ATTR_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,63}$")


@dataclass
class RegionHits:
    untagged: list[Event]  # top-level untagged painting objects in the region
    mcids: set[int]  # tagged marked content mostly inside the region
    artifacts: dict[int, list[Event]]  # artifact section index -> its objects (mostly inside the region)
    boxes: dict[Any, pymupdf.Rect]  # event start / ("mcid", m) / ("art", s) -> page box


def _region_rect(o: EditOp, n_pages: int, where: str) -> tuple[int, pymupdf.Rect]:
    if o.page is None or o.rect is None:
        raise HTTPException(status_code=422, detail=f"{where}: needs a page and a rect [x0, y0, x1, y1]")
    if o.page > n_pages:
        raise HTTPException(status_code=404, detail=f"{where}: page {o.page} does not exist")
    r = pymupdf.Rect(o.rect)
    r.normalize()
    if r.is_empty or r.width < 1 or r.height < 1 or not all(math.isfinite(v) for v in o.rect):
        raise HTTPException(status_code=422, detail=f"{where}: the region is empty")
    return o.page - 1, r


def _region_hits(an: Analysis, page: int, rect: pymupdf.Rect) -> RegionHits:
    """What lies in a region of a page: objects by their centre (forms by most of their area); marked
    content and artifact sections count when most of their objects are inside."""
    d = an.page(page)
    scan: Scan = d["scan"]
    untagged: list[Event] = []
    per_mcid: dict[int, list[bool]] = defaultdict(list)
    per_art: dict[int, list[tuple[Event, bool]]] = defaultdict(list)
    boxes: dict[Any, pymupdf.Rect] = {}
    for ev in scan.events:
        if ev.kind == "form" and ev.mcid is None and not ev.artifact and _form_is_tagged(ev.xobj):
            continue  # its own marked content belongs to elements through MCRs; leave it alone
        box = _event_box(ev, d)
        if box is None or box.is_empty and ev.kind != "text":
            continue
        if ev.kind == "form":
            area = max(box.width * box.height, 1e-6)
            inter = rect & box
            inside = not inter.is_empty and inter.width * inter.height > 0.5 * area
        else:
            inside = rect.contains((box.tl + box.br) / 2)
        if ev.mcid is not None:
            per_mcid[ev.mcid].append(inside)
            if inside:
                boxes[("mcid", ev.mcid)] = _union(boxes.get(("mcid", ev.mcid)), box)
        elif ev.artifact:
            sec = next((s for s in reversed(ev.sections) if scan.sections[s].kind == "artifact"), None)
            if sec is not None:
                per_art[sec].append((ev, inside))
                boxes[("art", sec)] = _union(boxes.get(("art", sec)), box)
        elif inside:
            untagged.append(ev)
            boxes[ev.start] = box
    mcids = {m for m, f in per_mcid.items() if sum(f) * 2 > len(f)}
    arts = {s: [e for e, _i in f] for s, f in per_art.items() if sum(1 for _e, i in f if i) * 2 > len(f)}
    for m in mcids:
        if ("mcid", m) not in boxes and d["boxes"].get(m) is not None:
            boxes[("mcid", m)] = d["boxes"][m]
    return RegionHits(untagged, mcids, arts, boxes)


def _line_groups(boxes: dict[Any, pymupdf.Rect]) -> dict[Any, int]:
    """Cluster boxes into lines top to bottom: key -> line index."""
    items = sorted(boxes.items(), key=lambda kv: ((kv[1].y0 + kv[1].y1) / 2, kv[1].x0))
    out: dict[Any, int] = {}
    line, cy, ch = -1, None, 0.0
    for k, b in items:
        c = (b.y0 + b.y1) / 2
        h = max(b.height, 1.0)
        if cy is None or c - cy > max(2.0, 0.5 * min(h, ch or h)):
            line += 1
            cy, ch = c, h
        out[k] = line
    return out


def _cell_groups(fpage: pymupdf.Page, rect: pymupdf.Rect, boxes: dict[Any, pymupdf.Rect]) -> dict[Any, tuple[int, int]]:
    """Table cells of the region: from PyMuPDF's table finder when it sees a table there, otherwise
    rows are lines and columns are clusters of left edges."""
    centres = {k: (b.tl + b.br) / 2 for k, b in boxes.items()}
    try:
        found = fpage.find_tables(clip=rect).tables
    except Exception:  # noqa: BLE001
        found = []
    if found:
        t = found[0]
        out: dict[Any, tuple[int, int]] = {}
        rows = list(t.rows)
        for k, c in centres.items():
            hit = None
            for ri, row in enumerate(rows):
                for ci, cell in enumerate(row.cells):
                    if cell is not None and pymupdf.Rect(cell).contains(c):
                        hit = (ri, ci)
                        break
                if hit:
                    break
            if hit is None:  # outside every cell: nearest row, first column
                ri = min(range(len(rows)), key=lambda i: abs((rows[i].bbox[1] + rows[i].bbox[3]) / 2 - c.y))
                hit = (ri, 0)
            out[k] = hit
        return out
    lines = _line_groups(boxes)
    lefts = sorted({round(b.x0) for b in boxes.values()})
    cols: list[float] = []
    for x in lefts:
        if not cols or x - cols[-1] > 12:
            cols.append(x)
    out = {}
    for k, b in boxes.items():
        col = max((i for i, x in enumerate(cols) if b.x0 >= x - 6), default=0)
        out[k] = (lines[k], col)
    return out


def _remove_mcids(
    pdf: pikepdf.Pdf, tree: dict[int, Any], pg_obj: Any, key: int | None, mcids: set[int], keep: Any
) -> None:
    """Detach page MCIDs from the elements that own them (pruning emptied elements, except ``keep``)."""
    if key is None or not mcids:
        return
    arr = tree.get(key)
    items = list(arr) if isinstance(arr, Array) else []
    owners: dict[Any, Any] = {}
    for m in mcids:
        if m < len(items) and _is_dict(items[m]):
            e = items[m]
            owners[e.objgen if e.is_indirect else id(e)] = e
    for e in owners.values():
        pg_e = e.get("/Pg")
        kids = []
        for k in _kids(e):
            if isinstance(k, int) and k in mcids and (not _is_dict(pg_e) or _same(pg_e, pg_obj)):
                continue
            if _is_dict(k) and _name(k.get("/Type")) == "MCR" and "/Stm" not in k:
                try:
                    if int(k.MCID) in mcids and _same(k.get("/Pg") or pg_e, pg_obj):
                        continue
                except Exception:  # noqa: BLE001
                    pass
            kids.append(k)
        _set_kids(e, kids)
        if keep is None or not _same(e, keep):
            _prune(pdf, e)


def _mcid_kid(elem: Any, pg_obj: Any, mcid: int) -> Any:
    """How ``elem`` references an MCID of ``pg_obj``: the bare integer when it is the element's page."""
    pg_e = elem.get("/Pg")
    if _is_dict(pg_e) and _same(pg_e, pg_obj):
        return mcid
    if not _is_dict(pg_e) and not any(isinstance(k, int) for k in _kids(elem)):
        elem.Pg = pg_obj
        return mcid
    return Dictionary(Type=Name.MCR, Pg=pg_obj, MCID=mcid)


def _wrap_region(
    pdf: pikepdf.Pdf,
    an: Analysis,
    page: int,
    hits: RegionHits,
    group: Callable[[Any], Hashable],
    bdc_tag: Callable[[Hashable], str],
) -> dict[int, Hashable]:
    """Wrap a region's untagged objects (one sequence per run of the same group) and turn its artifact
    sections into structure content, all with fresh MCIDs. Returns {mcid: group}."""
    pg = pdf.pages[page]
    scan: Scan = an.page(page)["scan"]
    key = pg.obj.get("/StructParents")
    nxt = [scan.max_mcid() + 1]
    if key is not None:
        arr = _parent_tree(pdf).get(int(key))
        if isinstance(arr, Array):
            nxt[0] = max(nxt[0], len(arr))
    assigned: dict[int, Hashable] = {}

    def fresh(g: Hashable) -> int:
        m = nxt[0]
        nxt[0] += 1
        assigned[m] = g
        return m

    def begin(tgt: Hashable, _ev: Event) -> pikepdf.ContentStreamInstruction:
        g = tgt[1]  # type: ignore[index]
        return _instr([Name("/" + bdc_tag(g)), Dictionary(MCID=fresh(g))], "BDC")

    targets: dict[int, Hashable | None] = {ev.start: ("wrap", group(ev.start)) for ev in hits.untagged}
    replace: dict[int, Any] = {}
    for s in sorted(hits.artifacts):
        g = group(("art", s))
        replace[scan.sections[s].index] = _instr([Name("/" + bdc_tag(g)), Dictionary(MCID=fresh(g))], "BDC")
    new_ops = _rewrite(scan, targets, begin, replace=replace)
    pg.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
    an._cache.pop(page, None)
    return assigned


def _new_elem(pdf: pikepdf.Pdf, tag: str, parent: Any, pg_obj: Any | None = None) -> Any:
    e = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + tag), P=parent))
    if pg_obj is not None:
        e.Pg = pg_obj
    return e


def _tag_region(
    pdf: pikepdf.Pdf, an: Analysis, tree: dict[int, Any], o: EditOp, tag: str, parent: Any | None, where: str
) -> tuple[Any | None, dict[str, int]]:
    """``tag-region``: content in a rect becomes a new element of type ``tag`` (or artifacts)."""
    page, rect = _region_rect(o, len(pdf.pages), where)
    hits = _region_hits(an, page, rect)
    if not o.include_tagged:
        hits.mcids, hits.artifacts = set(), {}
    if not (hits.untagged or hits.mcids or hits.artifacts):
        raise HTTPException(
            status_code=422,
            detail=f"{where}: no untagged content in that region on page {page + 1}"
            + ("" if o.include_tagged else " (enable 'include tagged content' to retag tagged content)"),
        )
    pg = pdf.pages[page]
    stats = {"wrapped": len(hits.untagged), "retagged": len(hits.mcids), "from_artifacts": len(hits.artifacts)}
    if tag == "Artifact":
        if hits.untagged:
            _wrap_events(pdf, an, page, {ev.start: ("artifact", "Layout", None) for ev in hits.untagged}, tree)  # type: ignore[misc]
        if hits.mcids:
            _mcids_to_artifacts(pdf, an, page, hits.mcids, ("artifact", "Layout", None), tree)
        return None, stats
    role = _std(tag, _role_map(pdf))
    keys = [ev.start for ev in hits.untagged] + [("art", s) for s in hits.artifacts] + [("mcid", m) for m in hits.mcids]
    boxes = {k: hits.boxes.get(k) or rect for k in keys}
    if role == "Table":
        cells = _cell_groups(an.fdoc[page], rect, boxes)
        group: Callable[[Any], Hashable] = lambda k: cells.get(k, (0, 0))  # noqa: E731
        leaf_tag = lambda _g: "TD"  # noqa: E731
    elif role == "L":
        lines = _line_groups(boxes)
        group = lambda k: lines.get(k, 0)  # noqa: E731
        leaf_tag = lambda _g: "LBody"  # noqa: E731
    else:
        group = lambda _k: 0  # noqa: E731
        leaf_tag = lambda _g: tag  # noqa: E731
    assigned = _wrap_region(pdf, an, page, hits, group, leaf_tag)
    moved: dict[int, Hashable] = {m: group(("mcid", m)) for m in hits.mcids}
    _root, doc_elem = _ensure_root(pdf)
    _mark_tagged(pdf)
    holder = parent if parent is not None else doc_elem
    elem = _new_elem(pdf, tag, holder, pg.obj)
    by_group: dict[Hashable, list[int]] = defaultdict(list)
    for m, g in {**assigned, **moved}.items():
        by_group[g].append(m)
    leaves: dict[Hashable, Any] = {}
    if role == "Table":
        rows: dict[int, Any] = {}
        for g in sorted(by_group):  # (row, col)
            r, _c = g  # type: ignore[misc]
            if r not in rows:
                rows[r] = _new_elem(pdf, "TR", elem, pg.obj)
            leaves[g] = _new_elem(pdf, "TD", rows[r], pg.obj)
            _set_kids(rows[r], [*_kids(rows[r]), leaves[g]])
        _set_kids(elem, [rows[r] for r in sorted(rows)])
    elif role == "L":
        lis = []
        for g in sorted(by_group):  # type: ignore[type-var]
            li = _new_elem(pdf, "LI", elem, pg.obj)
            leaves[g] = _new_elem(pdf, "LBody", li, pg.obj)
            li.K = Array([leaves[g]])
            lis.append(li)
        _set_kids(elem, lis)
    else:
        leaves[0] = elem
    if role == "Figure":
        lay = _attr(elem, "/Layout")
        lay.Placement = Name.Block
        lay.BBox = Array(_to_pdf_box(an.fdoc[page].transformation_matrix)(rect))
    key = pg.obj.get("/StructParents")
    if moved:
        _remove_mcids(pdf, tree, pg.obj, int(key) if key is not None else None, set(moved), None)
    for g, ms in by_group.items():
        _set_kids(leaves[g], [*_kids(leaves[g]), *sorted(ms)])
    if parent is None:
        _insert_by_position(pdf, an, page, rect, elem)
    else:
        kids = _kids(parent)
        kids.insert(len(kids) if o.index is None else min(o.index, len(kids)), elem)
        _set_kids(parent, kids)
        elem.P = parent
    k = _page_key(pdf, pg.obj, tree)
    for g, ms in by_group.items():
        for m in ms:
            _set_pt_mcid(tree, k, m, leaves[g])
    an._cache.pop(page, None)
    return elem, stats


def _associate(
    pdf: pikepdf.Pdf, an: Analysis, tree: dict[int, Any], o: EditOp, target: Any, where: str
) -> dict[str, int]:
    """``associate``: marked content (and untagged content) in a rect becomes content of ``target``."""
    page, rect = _region_rect(o, len(pdf.pages), where)
    if not _is_elem(target):
        raise HTTPException(status_code=422, detail=f"{where}: the target must be a structure element")
    pg = pdf.pages[page]
    hits = _region_hits(an, page, rect)
    hits.artifacts = {}
    key = pg.obj.get("/StructParents")
    arr = tree.get(int(key)) if key is not None else None
    own = list(arr) if isinstance(arr, Array) else []
    hits.mcids = {m for m in hits.mcids if not (m < len(own) and _is_dict(own[m]) and _same(own[m], target))}
    if not (hits.mcids or hits.untagged):
        raise HTTPException(
            status_code=422, detail=f"{where}: no content outside this tag in that region on page {page + 1}"
        )
    tag = _name(target.get("/S")) or "Span"
    assigned = _wrap_region(pdf, an, page, hits, lambda _k: 0, lambda _g: tag) if hits.untagged else {}
    _remove_mcids(pdf, tree, pg.obj, int(key) if key is not None else None, hits.mcids, target)
    mcids = sorted([*hits.mcids, *assigned])
    _set_kids(target, [*_kids(target), *(_mcid_kid(target, pg.obj, m) for m in mcids)])
    k = _page_key(pdf, pg.obj, tree)
    for m in mcids:
        _set_pt_mcid(tree, k, m, target)
    an._cache.pop(page, None)
    return {"moved": len(hits.mcids), "wrapped": len(hits.untagged)}


def _attr_value(v: Any, where: str, depth: int = 0) -> Any:
    if isinstance(v, bool) or isinstance(v, int | float) and math.isfinite(v):
        return v
    if isinstance(v, str):
        if len(v) > 1000:
            raise HTTPException(status_code=422, detail=f"{where}: attribute value too long")
        return Name("/" + v) if _ATTR_NAME_RE.match(v) else String(v)
    if isinstance(v, list) and depth < 2 and len(v) <= 16:
        return Array([_attr_value(x, where, depth + 1) for x in v])
    raise HTTPException(status_code=422, detail=f"{where}: unsupported attribute value {v!r}")


def _attr_objects(raw: Any, where: str) -> list[Any]:
    items = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else []
    if not items or len(items) > 8:
        raise HTTPException(status_code=422, detail=f"{where}: give one to eight attribute objects")
    out = []
    for it in items:
        if not isinstance(it, dict) or len(it) > 64:
            raise HTTPException(status_code=422, detail=f"{where}: each attribute object is a dictionary")
        owner = str(it.get("O") or "Layout")
        if not _TYPE_RE.match(owner):
            raise HTTPException(status_code=422, detail=f"{where}: invalid attribute owner {owner!r}")
        d = Dictionary(O=Name("/" + owner))
        for k, v in it.items():
            if k == "O":
                continue
            if not _ATTR_NAME_RE.match(str(k)):
                raise HTTPException(status_code=422, detail=f"{where}: invalid attribute name {k!r}")
            d["/" + str(k)] = _attr_value(v, where)
        out.append(d)
    return out


@router.post("/tags/edit", response_model=ToolResult)
def edit_tags(req: EditRequest):
    """Apply tag-tree edits: retype/rename, unwrap, move, alt/actual text, language, expansion, title, add."""
    import json

    ops = list(req.ops or [])
    if req.ops_json:
        try:
            raw = json.loads(req.ops_json)
            ops.extend(EditOp.model_validate(o) for o in (raw if isinstance(raw, list) else [raw]))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"ops_json is not a valid list of operations: {e}") from e
    if not ops:
        raise HTTPException(status_code=422, detail="Provide at least one operation")
    pdf, fdoc, sf = _open(req.file_id, req.password)
    created: dict[str, Any] = {}
    applied: list[dict] = []
    try:
        if not _is_dict(pdf.Root.get("/StructTreeRoot")):
            if not any(o.op in ("add-child", "tag-region", "set-rolemap", "set-classmap") for o in ops):
                raise HTTPException(status_code=422, detail="This PDF has no tags; auto-tag it first")
        _indirectify(pdf)
        refs = _walk(pdf)
        tree = _parent_tree(pdf)
        an = Analysis(pdf, fdoc)
        region_stats: Counter = Counter()

        def obj_of(eid: str | None, allow_root: bool = False) -> Any:
            if eid is None:
                raise HTTPException(status_code=422, detail="Operation needs an element id")
            if allow_root and eid == "root":
                return _ensure_root(pdf)[0]
            if eid.startswith("new:"):
                if eid[4:] not in created:
                    raise HTTPException(status_code=404, detail=f"No element created with key {eid[4:]!r}")
                return created[eid[4:]]
            return _resolve(pdf, eid, refs).obj

        for n, o in enumerate(ops):
            where = f"operation {n + 1} ({o.op})"
            if o.op in ("retype", "rename"):
                obj = obj_of(o.id)
                obj.S = Name("/" + _check_type(pdf, o.type, o.role, allow_custom=o.op == "rename"))
            elif o.op == "delete":
                obj = obj_of(o.id)
                parent = _parent_of(pdf, obj)
                is_root = _name(parent.get("/Type")) == "StructTreeRoot"
                content = [k for k in _kids(obj) if not _is_elem(k)]
                if is_root and content:
                    raise HTTPException(status_code=422, detail=f"{where}: cannot unwrap content into the root")
                kids = _kids(parent)
                idx = next((i for i, k in enumerate(kids) if _is_dict(k) and _same(k, obj)), -1)
                moved = _kids(obj)
                pg = obj.get("/Pg")
                parent_pg = parent.get("/Pg")
                fixed = []
                for k in moved:
                    if _is_elem(k):
                        k.P = parent
                    elif isinstance(k, int) and _is_dict(pg) and not (_is_dict(parent_pg) and _same(parent_pg, pg)):
                        k = Dictionary(Type=Name.MCR, Pg=pg, MCID=k)  # the MCID's page must stay explicit
                    fixed.append(k)
                if idx < 0:
                    raise HTTPException(status_code=404, detail=f"{where}: element is not attached to the tree")
                kids[idx : idx + 1] = fixed
                _set_kids(parent, kids)
                _pt_replace(tree, obj, None if is_root else parent)
            elif o.op == "move":
                obj = obj_of(o.id)
                new_parent = obj_of(o.parent or "root", allow_root=True)
                if _is_elem(new_parent) and _subtree_contains(obj, new_parent):
                    raise HTTPException(status_code=422, detail=f"{where}: cannot move an element into itself")
                _detach(pdf, obj)
                kids = _kids(new_parent)
                idx = len(kids) if o.index is None else min(o.index, len(kids))
                kids.insert(idx, obj)
                _set_kids(new_parent, kids)
                obj.P = new_parent
            elif o.op == "tag-region":
                is_artifact = (o.type or "").lower() in ("artifact", "background")
                tag = "Artifact" if is_artifact else _check_type(pdf, o.type, o.role, allow_custom=True)
                parent = obj_of(o.parent, allow_root=True) if o.parent else None
                new, st = _tag_region(pdf, an, tree, o, tag, parent, where)
                region_stats.update(st)
                if new is not None:
                    created[o.key or f"op{n + 1}"] = new
            elif o.op == "associate":
                target = obj_of(o.element_id or o.id)
                region_stats.update(_associate(pdf, an, tree, o, target, where))
            elif o.op == "set-scope":
                obj = obj_of(o.element_id or o.id)
                if _std(_name(obj.get("/S")), _role_map(pdf)) != "TH":
                    raise HTTPException(status_code=422, detail=f"{where}: scope applies to header cells (TH)")
                s = (o.scope or o.value or "none").strip().lower()
                if s not in (*SCOPES, "none", ""):
                    raise HTTPException(status_code=422, detail=f"{where}: scope is Row, Column, Both or None")
                if s in SCOPES:
                    _attr(obj, "/Table").Scope = Name("/" + SCOPES[s])
                else:
                    for d in _attr_dicts(obj, "/Table"):
                        if "/Scope" in d:
                            del d["/Scope"]
            elif o.op == "set-rolemap":
                typ, role = o.type or "", o.role or o.value or ""
                if not _TYPE_RE.match(typ):
                    raise HTTPException(status_code=422, detail=f"{where}: invalid structure type {typ!r}")
                if typ in STANDARD_TYPES:
                    raise HTTPException(status_code=422, detail=f"{where}: standard type {typ} cannot be remapped")
                if role not in STANDARD_TYPES:
                    raise HTTPException(status_code=422, detail=f"{where}: map {typ} to a standard type, not {role!r}")
                root, _doc = _ensure_root(pdf)
                rm = root.get("/RoleMap")
                if not _is_dict(rm):
                    rm = Dictionary()
                    root.RoleMap = rm
                rm["/" + typ] = Name("/" + role)
            elif o.op == "delete-rolemap":
                typ = o.type or o.name or ""
                root = pdf.Root.StructTreeRoot
                rm = root.get("/RoleMap")
                if not _is_dict(rm) or "/" + typ not in rm:
                    raise HTTPException(status_code=404, detail=f"{where}: {typ!r} is not in the role map")
                users = [r.obj for r in _walk(pdf) if _name(r.obj.get("/S")) == typ]
                if users and not o.remap_to:
                    raise HTTPException(
                        status_code=409,
                        detail=f"{where}: {len(users)} element(s) use {typ}; give remap_to to retype them first",
                    )
                if users:
                    if o.remap_to == typ:
                        raise HTTPException(status_code=422, detail=f"{where}: remap_to must differ from {typ}")
                    new_tag = _check_type(pdf, o.remap_to, None, allow_custom=False)
                    for u in users:
                        u.S = Name("/" + new_tag)
                del rm["/" + typ]
                if not len(rm.keys()):
                    del root["/RoleMap"]
            elif o.op == "set-classmap":
                name = o.name or ""
                if not _TYPE_RE.match(name):
                    raise HTTPException(status_code=422, detail=f"{where}: invalid class name {name!r}")
                objs = _attr_objects(o.attributes, where)
                root, _doc = _ensure_root(pdf)
                cm = root.get("/ClassMap")
                if not _is_dict(cm):
                    cm = Dictionary()
                    root.ClassMap = cm
                cm["/" + name] = objs[0] if len(objs) == 1 else Array(objs)
            elif o.op == "delete-classmap":
                name = o.name or ""
                root = pdf.Root.StructTreeRoot
                cm = root.get("/ClassMap")
                if not _is_dict(cm) or "/" + name not in cm:
                    raise HTTPException(status_code=404, detail=f"{where}: no class {name!r} in the class map")
                del cm["/" + name]
                if not len(cm.keys()):
                    del root["/ClassMap"]
                for r in _walk(pdf):
                    if name in _classes_of(r.obj):
                        rest = [c for c in _classes_of(r.obj) if c != name]
                        if rest:
                            r.obj.C = Array([Name("/" + c) for c in rest])
                        else:
                            del r.obj["/C"]
            elif o.op == "set-class":
                obj = obj_of(o.element_id or o.id)
                raw = o.classes if o.classes is not None else (o.value or "")
                names = [c.strip() for c in (raw.split(",") if isinstance(raw, str) else raw) if c.strip()]
                known = _class_map(pdf)
                missing = [c for c in names if c not in known]
                if missing:
                    raise HTTPException(status_code=422, detail=f"{where}: not in the class map: {missing[:10]}")
                if not names:
                    if "/C" in obj:
                        del obj["/C"]
                elif len(names) == 1:
                    obj.C = Name("/" + names[0])
                else:
                    obj.C = Array([Name("/" + c) for c in dict.fromkeys(names)])
            elif o.op.startswith("set-"):
                obj = obj_of(o.id)
                field_name, key = {
                    "set-alt": ("alt", "/Alt"),
                    "set-actual-text": ("actual_text", "/ActualText"),
                    "set-lang": ("lang", "/Lang"),
                    "set-expansion": ("expansion", "/E"),
                    "set-title": ("title", "/T"),
                }[o.op]
                val = getattr(o, field_name)
                val = o.value if val is None else val
                if key == "/Lang" and val:
                    val = _check_lang(val)
                if val is None or val == "":
                    if key in obj:
                        del obj[key]
                else:
                    obj[key] = String(val)
            elif o.op == "add-child":
                parent = obj_of(o.parent or o.id or "root", allow_root=True)
                tag = _check_type(pdf, o.type, o.role, allow_custom=True)
                new = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + tag), P=parent))
                if _is_dict(parent.get("/Pg")):
                    new.Pg = parent.Pg
                for k, v in (("/T", o.title), ("/Alt", o.alt), ("/ActualText", o.actual_text), ("/E", o.expansion)):
                    if v:
                        new[k] = String(v)
                if o.lang:
                    new.Lang = String(_check_lang(o.lang) or "")
                kids = _kids(parent)
                idx = len(kids) if o.index is None else min(o.index, len(kids))
                kids.insert(idx, new)
                _set_kids(parent, kids)
                created[o.key or f"op{n + 1}"] = new
            applied.append({"op": o.op, "id": o.id})
        if tree:
            _write_parent_tree(pdf, tree)
        out_refs = _walk(pdf)
        created_ids = []
        for k, obj in created.items():
            rid = next((r.id for r in out_refs if _same(r.obj, obj)), None)
            created_ids.append({"key": k, "id": rid})
        out = _save(pdf, sf, "-tags")
        pages = len(pdf.pages)
    finally:
        _close(pdf, fdoc)
    data = {"applied": len(applied), "operations": applied, "created": created_ids}
    if region_stats:
        data["region"] = dict(region_stats)
    return ToolResult(outputs=[file_out(out, pages)], data=data)


# ---- reading order -----------------------------------------------------------------------------


@router.get("/reading-order/{file_id}/{page}")
def get_reading_order(file_id: str, page: int, password: str | None = None):
    """The reading-order units of a page (in structure order) with their bounding boxes."""
    pdf, fdoc, _sf = _open(file_id, password)
    try:
        if page < 1 or page > len(pdf.pages):
            raise HTTPException(status_code=404, detail=f"Page {page} does not exist")
        an = Analysis(pdf, fdoc)
        items = _page_items(pdf, an, page - 1)
        return {
            "page": page,
            "tagged": _is_dict(pdf.Root.get("/StructTreeRoot")),
            "elements": [
                {"order": i + 1, "id": it["id"], "type": it["type"], "role": it["role"], "bbox": _rect_list(it["bbox"]),
                 "text": it["text"]}
                for i, it in enumerate(items)
            ],  # fmt: skip
        }
    finally:
        _close(pdf, fdoc)


def _require_tagged(pdf: pikepdf.Pdf) -> None:
    if not _is_dict(pdf.Root.get("/StructTreeRoot")):
        raise HTTPException(status_code=422, detail="This PDF has no tags; auto-tag it first")


@router.post("/reading-order", response_model=ToolResult)
def set_reading_order(req: ReadingOrderRequest):
    """Reorder a page's elements: the listed ids are put in this order within their containers."""
    order = [s.strip() for s in (req.order.split(",") if isinstance(req.order, str) else req.order) if s.strip()]
    if not order:
        raise HTTPException(status_code=422, detail="Provide the element ids in their new order")
    pdf, fdoc, sf = _open(req.file_id, req.password)
    try:
        _require_tagged(pdf)
        if req.page > len(pdf.pages):
            raise HTTPException(status_code=404, detail=f"Page {req.page} does not exist")
        an = Analysis(pdf, fdoc)
        items = _page_items(pdf, an, req.page - 1)
        warnings = _apply_order(pdf, items, order)
        out = _save(pdf, sf, "-reordered")
        n = len(pdf.pages)
    finally:
        _close(pdf, fdoc)
    return ToolResult(outputs=[file_out(out, n)], data={"page": req.page, "reordered": len(order)}, warnings=warnings)


@router.post("/reading-order/auto", response_model=ToolResult)
def auto_reading_order(req: ReadingOrderAutoRequest):
    """Re-derive the reading order of each page from its layout (columns, rows or left-to-right/top-down)."""
    pdf, fdoc, sf = _open(req.file_id, req.password)
    warnings: list[str] = []
    changed_pages = []
    try:
        _require_tagged(pdf)
        an = Analysis(pdf, fdoc)
        refs = _walk(pdf)  # ElemRefs hold objects, so they stay valid while siblings are permuted
        memo: dict = {}
        for p in _pages(req.pages, len(pdf.pages)):
            items = _page_items(pdf, an, p, refs, memo)
            if len(items) < 2:
                continue
            ordered = _order(items, req.strategy, lambda it: it["bbox"])
            new_order = [it["id"] for it in ordered]
            if new_order != [it["id"] for it in items]:
                for w in _apply_order(pdf, items, new_order):
                    if w not in warnings:
                        warnings.append(w)
                changed_pages.append(p + 1)
        out = _save(pdf, sf, "-reordered")
        n = len(pdf.pages)
    finally:
        _close(pdf, fdoc)
    return ToolResult(
        outputs=[file_out(out, n)], data={"strategy": req.strategy, "pages_changed": changed_pages}, warnings=warnings
    )


# ---- figures / alt text ------------------------------------------------------------------------


def _thumb(fdoc: pymupdf.Document, page: int, box: pymupdf.Rect | None) -> str | None:
    if box is None:
        return None
    fpage = fdoc[page]
    clip = pymupdf.Rect(box) & fpage.rect
    if clip.is_empty or clip.width < 1 or clip.height < 1:
        return None
    zoom = min(2.0, 160.0 / max(clip.width, clip.height))
    try:
        pix = fpage.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False)
        return "data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode("ascii")
    except Exception:  # noqa: BLE001
        return None


def _figures(pdf: pikepdf.Pdf, fdoc: pymupdf.Document, an: Analysis, thumbs: bool) -> list[dict]:
    """Figure elements and untagged images, ordered by page then top-to-bottom."""
    rolemap = _role_map(pdf)
    memo: dict = {}
    out: list[dict] = []
    for r in _walk(pdf):
        if _std(_name(r.obj.get("/S")), rolemap) != "Figure":
            continue
        info = _elem_info(an, r.obj, memo)
        page = info.pages[0] if info.pages else None
        box = info.boxes.get(page) if page is not None else None
        out.append(
            {"id": r.id, "tagged": True, "page": page + 1 if page is not None else None, "xref": None,
             "bbox": _rect_list(box), "alt": _text(r.obj.get("/Alt")), "actual_text": _text(r.obj.get("/ActualText")),
             "thumbnail": _thumb(fdoc, page, box) if thumbs and page is not None else None, "_box": box}
        )  # fmt: skip
    for p in range(len(pdf.pages)):
        scan: Scan = an.page(p)["scan"]
        for ev in scan.events:
            if ev.kind not in ("image", "inline") or ev.mcid is not None or ev.artifact or ev.bbox is None:
                continue
            box = ev.bbox & fdoc[p].rect
            if box.is_empty:
                continue
            out.append(
                {"id": f"img:{p + 1}:{ev.start}", "tagged": False, "page": p + 1, "xref": ev.xref,
                 "bbox": _rect_list(box),
                 "alt": None, "actual_text": None, "thumbnail": _thumb(fdoc, p, box) if thumbs else None, "_box": box}
            )  # fmt: skip
        # untagged images painted inside form XObjects (e.g. imported or stamped pages)
        for ev, stm, key, art in an.page(p)["nested"]:
            if ev.kind not in ("image", "inline") or key is not None or art or ev.bbox is None:
                continue
            box = ev.bbox & fdoc[p].rect
            if box.is_empty or not stm.is_indirect:
                continue
            out.append(
                {"id": f"fimg:{p + 1}:{stm.objgen[0]}:{ev.start}", "tagged": False, "page": p + 1, "xref": ev.xref,
                 "form_xref": stm.objgen[0], "bbox": _rect_list(box), "alt": None, "actual_text": None,
                 "thumbnail": _thumb(fdoc, p, box) if thumbs else None, "_box": box}
            )  # fmt: skip
    out.sort(key=lambda f: (f["page"] or 0, *((f["_box"].y0, f["_box"].x0) if f["_box"] is not None else (0, 0))))
    for i, f in enumerate(out):
        f["number"] = i + 1  # the line number for the Alt Text tool's one-line-per-image list
        f.pop("_box", None)
        if not thumbs:
            f.pop("thumbnail", None)
    return out


@router.get("/figures/{file_id}")
def get_figures(file_id: str, password: str | None = None, thumbnails: bool = True):
    """Every Figure tag and every untagged image, with thumbnail, page, bbox and current alt text."""
    pdf, fdoc, _sf = _open(file_id, password)
    try:
        figs = _figures(pdf, fdoc, Analysis(pdf, fdoc), thumbnails)
    finally:
        _close(pdf, fdoc)
    return {"figures": figs, "without_alt": sum(1 for f in figs if not (f["alt"] or f["actual_text"]))}


@router.post("/figures", response_model=ToolResult)
def post_figures(req: FiguresRequest):
    """Same as GET /figures/{file_id}, for the generic tool page (no thumbnails by default)."""
    pdf, fdoc, _sf = _open(req.file_id, req.password)
    try:
        figs = _figures(pdf, fdoc, Analysis(pdf, fdoc), req.thumbnails)
    finally:
        _close(pdf, fdoc)
    return ToolResult(data={"figures": figs, "without_alt": sum(1 for f in figs if not (f["alt"] or f["actual_text"]))})


def _mcids_to_artifacts(
    pdf: pikepdf.Pdf, an: Analysis, page: int, mcids: set[int], kind: ArtifactKind, tree: dict[int, Any]
) -> int:
    """Turn tagged marked content into artifacts: retag its BDC, drop it from the tree and ParentTree."""
    if not mcids:
        return 0
    pg = pdf.pages[page]
    scan: Scan = an.page(page)["scan"]
    secs = scan.mcid_sections()
    ops = list(scan.ops)
    done = 0
    for m in mcids:
        s = secs.get(m)
        if s is None:
            continue
        ops[s.index] = _artifact_instr(kind)
        done += 1
    if done:
        pg.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(ops))
    # structure side
    key = pg.obj.get("/StructParents")
    elems: list[Any] = []
    if key is not None and isinstance(tree.get(int(key)), Array):
        arr = list(tree[int(key)])
        for m in mcids:
            if m < len(arr) and _is_dict(arr[m]):
                elems.append(arr[m])
                arr[m] = None
        tree[int(key)] = Array(arr)
    unique = {e.objgen if e.is_indirect else id(e): e for e in elems}
    for e in unique.values():
        pg_e = e.get("/Pg")
        kids = []
        for k in _kids(e):
            if isinstance(k, int) and k in mcids and (not _is_dict(pg_e) or _same(pg_e, pg.obj)):
                continue
            if _is_dict(k) and _name(k.get("/Type")) == "MCR" and "/Stm" not in k:
                try:
                    if int(k.MCID) in mcids and _same(k.get("/Pg") or pg_e, pg.obj):
                        continue
                except Exception:  # noqa: BLE001
                    pass
            kids.append(k)
        _set_kids(e, kids)
        _prune(pdf, e)
    an._cache.pop(page, None)
    return done


def _form_mcids_to_artifacts(
    pdf: pikepdf.Pdf, an: Analysis, stm: Any, mcids: set[int], kind: ArtifactKind, tree: dict[int, Any]
) -> int:
    """Same as :func:`_mcids_to_artifacts` for marked content inside a form XObject (MCR ``/Stm``): the
    BDC is retagged in the form's own stream, the form's ``/StructParents`` ParentTree slots are cleared
    and the MCRs naming that form are removed from their elements."""
    if not mcids or not isinstance(stm, pikepdf.Stream):
        return 0
    ops = _parse(stm)
    scan = _scan(ops, stm.get("/Resources"), _ident())
    secs = scan.mcid_sections()
    new_ops = list(ops)
    done = 0
    for m in mcids:
        s = secs.get(m)
        if s is not None:
            new_ops[s.index] = _artifact_instr(kind)
            done += 1
    if done:
        stm.write(pikepdf.unparse_content_stream(new_ops))
    elems: list[Any] = []
    key = stm.get("/StructParents")
    if key is not None and isinstance(tree.get(int(key)), Array):
        arr = list(tree[int(key)])
        for m in mcids:
            if m < len(arr) and _is_dict(arr[m]):
                elems.append(arr[m])
                arr[m] = None
        tree[int(key)] = Array(arr)
    for e in {e.objgen if e.is_indirect else id(e): e for e in elems}.values():
        kids = []
        for k in _kids(e):
            if _is_dict(k) and _name(k.get("/Type")) == "MCR" and _same(k.get("/Stm"), stm):
                try:
                    if int(k.MCID) in mcids:
                        continue
                except Exception:  # noqa: BLE001
                    pass
            kids.append(k)
        _set_kids(e, kids)
        _prune(pdf, e)
    an._cache.clear()  # the form may be painted on any page
    return done


def _form_is_tagged(form: Any, depth: int = 0) -> bool:
    """Whether a form XObject (or a form nested in it) contains structure marked content (MCIDs)."""
    if depth > 4 or not isinstance(form, pikepdf.Stream):
        return False
    scan = _scan(_parse(form), form.get("/Resources"), _ident())
    if any(s.kind == "struct" and s.mcid is not None for s in scan.sections):
        return True
    return any(ev.kind == "form" and _form_is_tagged(ev.xobj, depth + 1) for ev in scan.events)


def _prune(pdf: pikepdf.Pdf, e: Any, depth: int = 0) -> None:
    """Remove an element that has no kids left (and then its newly empty ancestors), keeping table cells."""
    if depth > 80 or not _is_elem(e) or _kids(e):
        return
    tag = _std(_name(e.get("/S")), _role_map(pdf))
    if tag in CELL_TYPES or tag == "Document":
        return
    parent, _i = _detach(pdf, e)
    if _is_elem(parent):
        _prune(pdf, parent, depth + 1)


def _wrap_events(
    pdf: pikepdf.Pdf, an: Analysis, page: int, wraps: dict[int, Hashable], tree: dict[int, Any]
) -> dict[int, int]:
    """Wrap untagged painting objects (by event start) in new marked content. Targets are artifact kinds
    or ``("mcid", tag)``; returns {event start: new mcid} for the latter."""
    pg = pdf.pages[page]
    scan: Scan = an.page(page)["scan"]
    nxt = [scan.max_mcid() + 1]
    assigned: dict[int, int] = {}

    def begin(tgt: Hashable, ev: Event) -> pikepdf.ContentStreamInstruction:
        if tgt[0] == "artifact":  # type: ignore[index]
            return _artifact_instr(tgt)  # type: ignore[arg-type]
        m = nxt[0]
        nxt[0] += 1
        assigned[ev.start] = m
        return _instr([Name("/" + tgt[1]), Dictionary(MCID=m)], "BDC")  # type: ignore[index]

    targets: dict[int, Hashable | None] = {}
    for ev in scan.events:
        tgt = wraps.get(ev.start)
        if tgt is not None and tgt[0] == "mcid":  # type: ignore[index]
            tgt = ("mcid", tgt[1], ev.start)  # type: ignore[index]  # one sequence per figure
        targets[ev.start] = tgt
    new_ops = _rewrite(scan, targets, begin)
    pg.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
    an._cache.pop(page, None)
    return assigned


def _insert_by_position(pdf: pikepdf.Pdf, an: Analysis, page: int, box: pymupdf.Rect | None, new: Any) -> None:
    """Insert a new element into the tree where its position on the page says it is read."""
    _root, doc_elem = _ensure_root(pdf)
    items = _page_items(pdf, an, page)
    target_parent, target_index = None, None
    if box is not None:
        for it in items:
            b = it["bbox"]
            if b is not None and (b.y0 > box.y0 + 1 or (abs(b.y0 - box.y0) <= 1 and b.x0 > box.x0)):
                ref: ElemRef = it["ref"]
                kids = _kids(ref.parent)
                target_parent = ref.parent
                target_index = next((i for i, k in enumerate(kids) if _is_dict(k) and _same(k, ref.obj)), len(kids))
                break
    if target_parent is None and items:
        ref = items[-1]["ref"]
        kids = _kids(ref.parent)
        target_parent = ref.parent
        target_index = next((i for i, k in enumerate(kids) if _is_dict(k) and _same(k, ref.obj)), len(kids) - 1) + 1
    if target_parent is None:
        target_parent, target_index = doc_elem, None
        refs = _walk(pdf)
        memo: dict = {}
        later = [r for r in refs if _same(r.parent, doc_elem) and (_elem_info(an, r.obj, memo).pages or [-1])[0] > page]
        if later:
            kids = _kids(doc_elem)
            target_index = next((i for i, k in enumerate(kids) if _is_dict(k) and _same(k, later[0].obj)), None)
    if _name(target_parent.get("/Type")) == "StructTreeRoot":
        target_parent = doc_elem
        target_index = None
    kids = _kids(target_parent)
    kids.insert(len(kids) if target_index is None else target_index, new)
    _set_kids(target_parent, kids)
    new.P = target_parent


def _mark_tagged(pdf: pikepdf.Pdf) -> None:
    mi = pdf.Root.get("/MarkInfo")
    if _is_dict(mi):
        mi.Marked = True
    else:
        pdf.Root.MarkInfo = Dictionary(Marked=True)


def _tag_form_image(
    pdf: pikepdf.Pdf, an: Analysis, fdoc: pymupdf.Document, it: AltItem, tree: dict[int, Any], tag_untagged: bool
) -> str:
    """Tag (or mark decorative) an untagged image painted inside a form XObject, id ``fimg:page:form:op``.

    The image's operators are wrapped in ``/Figure << /MCID n >> BDC ... EMC`` inside the form's own
    stream; the Figure element references it with an MCR ``/Stm`` and the form gets its own
    ``/StructParents`` ParentTree entry. That is only valid when the form is painted exactly once.
    """
    try:
        _, p_s, x_s, s_s = it.id.split(":")  # type: ignore[union-attr]
        page, xref, start = int(p_s) - 1, int(x_s), int(s_s)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"Bad image id {it.id!r}") from e
    if not 0 <= page < len(pdf.pages):
        raise HTTPException(status_code=404, detail=f"Page {page + 1} does not exist")
    found = [
        (ev, stm, key, art) for ev, stm, key, art in an.page(page)["nested"]
        if stm.is_indirect and stm.objgen[0] == xref and ev.start == start and ev.kind in ("image", "inline")
    ]  # fmt: skip
    if not found:
        raise HTTPException(status_code=404, detail=f"No image found for {it.id}")
    ev, stm, key, art = found[0]
    if key is not None or art:
        raise HTTPException(status_code=409, detail=f"Image {it.id} is already tagged or an artifact")
    painted = sum(
        1 for p in range(len(pdf.pages)) for e2, s2, _k, _a in an.page(p)["nested"]
        if s2.is_indirect and s2.objgen[0] == xref and e2.start == start
    )  # fmt: skip
    if painted > 1:
        raise HTTPException(
            status_code=422,
            detail=f"Image {it.id} sits in a form XObject that is painted {painted} times; tag it with Auto-tag "
            "(which gives every use its own copy) instead",
        )
    ops = _parse(stm)
    fscan = _scan(ops, stm.get("/Resources"), _ident())
    decorative = it.decorative or not tag_untagged
    mcid = max(fscan.max_mcid() + 1, 0)
    if not decorative:
        _ensure_root(pdf)
        key_ = _page_key(pdf, stm, tree)
        arr = tree.get(key_)
        mcid = max(mcid, len(arr) if isinstance(arr, Array) else 0)

    def begin(tgt: Hashable, _ev: Event) -> pikepdf.ContentStreamInstruction:
        if decorative:
            return _artifact_instr(("artifact", "Layout", None))
        return _instr([Name.Figure, Dictionary(MCID=mcid)], "BDC")

    stm.write(pikepdf.unparse_content_stream(_rewrite(fscan, {start: ("fig",)}, begin)))
    an._cache.clear()
    if decorative:
        return "decorative"
    pg = pdf.pages[page]
    box = ev.bbox & fdoc[page].rect
    fig = pdf.make_indirect(
        Dictionary(
            Type=Name.StructElem, S=Name.Figure, Pg=pg.obj, Alt=String((it.alt or "").strip()),
            K=Array([Dictionary(Type=Name.MCR, Pg=pg.obj, MCID=mcid, Stm=stm)]),
        )
    )  # fmt: skip
    if it.actual_text:
        fig.ActualText = String(it.actual_text)
    lay = _attr(fig, "/Layout")
    lay.Placement = Name.Block
    lay.BBox = Array(_to_pdf_box(fdoc[page].transformation_matrix)(box))
    _insert_by_position(pdf, an, page, box, fig)
    _set_pt_mcid(tree, key_, mcid, fig)
    _mark_tagged(pdf)
    an._cache.clear()
    return "created"


@router.post("/alt-text", response_model=ToolResult)
def alt_text(req: AltTextRequest):
    """Set alternate text on figures, tag untagged images as Figures, or mark images decorative (artifact)."""
    pdf, fdoc, sf = _open(req.file_id, req.password)
    warnings: list[str] = []
    stats = Counter()
    try:
        _indirectify(pdf)
        an = Analysis(pdf, fdoc)
        items = list(req.items)
        if req.alt_lines and req.alt_lines.strip():
            figs = _figures(pdf, fdoc, an, False)
            lines = req.alt_lines.strip("\r\n").splitlines()
            if not figs:
                raise HTTPException(status_code=422, detail="This PDF has no images or Figure tags")
            if len(lines) > len(figs):
                warnings.append(f"The PDF has {len(figs)} image(s); {len(lines) - len(figs)} extra line(s) ignored")
            for line, fig in zip(lines, figs, strict=False):
                t = line.strip()
                if not t or t == "=":
                    continue
                if t.lower() in ("-", "decorative", "[decorative]"):
                    items.append(AltItem(id=fig["id"], decorative=True))
                else:
                    items.append(AltItem(id=fig["id"], alt=t))
        if not items:
            raise HTTPException(status_code=422, detail="Provide items or alt_lines")
        refs = _walk(pdf)
        tree = _parent_tree(pdf)
        was_tagged = _is_dict(pdf.Root.get("/StructTreeRoot"))
        decorative_by_page: dict[int, set[int]] = defaultdict(set)
        decorative_by_form: dict[tuple[int, int], tuple[Any, set[int]]] = {}
        form_items: list[AltItem] = []
        to_prune: list[Any] = []
        new_by_page: dict[int, dict[int, tuple[AltItem, Event]]] = defaultdict(dict)
        for it in items:
            if it.id and it.id.startswith("fimg:"):
                form_items.append(it)
                continue
            if it.id and not it.id.startswith("img:"):
                ref = _resolve(pdf, it.id, refs)
                obj = ref.obj
                if it.decorative:
                    info = _elem_info(an, obj, {})
                    for p, m in info.mcids:
                        decorative_by_page[p].add(m)
                    for _p, stm, m in info.stm_mcids:
                        decorative_by_form.setdefault(stm.objgen, (stm, set()))[1].add(m)
                    to_prune.append(obj)
                    stats["decorative"] += 1
                    continue
                for key, val in (("/Alt", it.alt), ("/ActualText", it.actual_text)):
                    if val is None:
                        continue
                    if val.strip():
                        obj[key] = String(val.strip())
                    elif key in obj:
                        del obj[key]
                stats["updated"] += 1
                continue
            # untagged image: img:<page>:<op index>, or page + xref
            if it.id:
                try:
                    _, p_s, s_s = it.id.split(":")
                    page, start = int(p_s) - 1, int(s_s)
                except ValueError as e:
                    raise HTTPException(status_code=422, detail=f"Bad image id {it.id!r}") from e
                if not 0 <= page < len(pdf.pages):
                    raise HTTPException(status_code=404, detail=f"Page {page + 1} does not exist")
                evs = [e for e in an.page(page)["scan"].events if e.start == start and e.kind in ("image", "inline")]
            elif it.page and it.xref:
                page = it.page - 1
                if page >= len(pdf.pages):
                    raise HTTPException(status_code=404, detail=f"Page {it.page} does not exist")
                evs = [e for e in an.page(page)["scan"].events if e.kind == "image" and e.xref == it.xref]
            else:
                raise HTTPException(status_code=422, detail="Each item needs an id, or a page and an image xref")
            evs = [e for e in evs if e.mcid is None and not e.artifact]
            if not evs:
                what = it.id or f"page {it.page}, xref {it.xref}"
                raise HTTPException(status_code=404, detail=f"No untagged image found for {what}")
            for e in evs:
                new_by_page[page][e.start] = (it, e)

        for p, mcids in decorative_by_page.items():
            _mcids_to_artifacts(pdf, an, p, mcids, ("artifact", "Layout", None), tree)
        for stm, mcids in decorative_by_form.values():
            _form_mcids_to_artifacts(pdf, an, stm, mcids, ("artifact", "Layout", None), tree)
        for obj in to_prune:
            if _kids(obj) and all(_is_elem(k) for k in _kids(obj)):
                parent = _parent_of(pdf, obj)
                kids = _kids(parent)
                idx = next((i for i, k in enumerate(kids) if _is_dict(k) and _same(k, obj)), None)
                if idx is not None:
                    moved = _kids(obj)
                    for k in moved:
                        k.P = parent
                    kids[idx : idx + 1] = moved
                    _set_kids(parent, kids)
            elif not _kids(obj):
                _prune(pdf, obj)
            _pt_replace(tree, obj, None)

        for p, entries in new_by_page.items():
            wraps: dict[int, Hashable] = {}
            for start, (it, _e) in entries.items():
                if it.decorative or not req.tag_untagged:
                    wraps[start] = ("artifact", "Layout", None)
                else:
                    wraps[start] = ("mcid", "Figure")
            boxes = {start: e.bbox & fdoc[p].rect for start, (_it, e) in entries.items()}
            assigned = _wrap_events(pdf, an, p, wraps, tree)
            stats["decorative"] += sum(1 for w in wraps.values() if w[0] == "artifact")
            if not assigned:
                continue
            if not was_tagged:
                warnings.append(
                    "The document was not tagged: only the images were tagged. Run Auto-tag first (with "
                    "'Replace existing tags') for a complete structure."
                )
                was_tagged = True
            _ensure_root(pdf)
            _mark_tagged(pdf)
            pg = pdf.pages[p]
            conv = _to_pdf_box(fdoc[p].transformation_matrix)
            for start, mcid in sorted(assigned.items()):
                it, _e = entries[start]
                alt = String((it.alt or "").strip())
                fig = pdf.make_indirect(
                    Dictionary(Type=Name.StructElem, S=Name.Figure, Pg=pg.obj, K=Array([mcid]), Alt=alt)
                )
                if it.actual_text:
                    fig.ActualText = String(it.actual_text)
                lay = _attr(fig, "/Layout")
                lay.Placement = Name.Block
                lay.BBox = Array(conv(boxes[start]))
                _insert_by_position(pdf, an, p, boxes[start], fig)
                key = _page_key(pdf, pg.obj, tree)
                _set_pt_mcid(tree, key, mcid, fig)
                an._cache.pop(p, None)
                stats["created"] += 1
        def _form_order(it: AltItem) -> tuple[int, int]:
            parts = (it.id or "").split(":")
            try:
                return int(parts[2]), -int(parts[3])  # last operator first: earlier indexes stay valid
            except (IndexError, ValueError):
                return 0, 0

        for it in sorted(form_items, key=_form_order):
            if not was_tagged and not (it.decorative or not req.tag_untagged):
                warnings.append(
                    "The document was not tagged: only the images were tagged. Run Auto-tag first (with "
                    "'Replace existing tags') for a complete structure."
                )
                was_tagged = True
            stats[_tag_form_image(pdf, an, fdoc, it, tree, req.tag_untagged)] += 1
        if _is_dict(pdf.Root.get("/StructTreeRoot")):
            _write_parent_tree(pdf, tree)
        out = _save(pdf, sf, "-alt")
        n = len(pdf.pages)
    finally:
        _close(pdf, fdoc)
    return ToolResult(
        outputs=[file_out(out, n)],
        data={"updated": stats["updated"], "created_figures": stats["created"], "decorative": stats["decorative"]},
        warnings=warnings,
    )


# ---- links ---------------------------------------------------------------------------------------


def _link_text(fdoc: pymupdf.Document, page: int, rect: pymupdf.Rect) -> str:
    try:
        return " ".join(fdoc[page].get_textbox(rect).split())
    except Exception:  # noqa: BLE001
        return ""


def _links(pdf: pikepdf.Pdf, fdoc: pymupdf.Document) -> list[dict]:
    out = []
    for p, pg in enumerate(pdf.pages):
        annots = pg.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        tmat = fdoc[p].transformation_matrix
        for an in annots:
            if not _is_dict(an) or _name(an.get("/Subtype")) != "Link" or not an.is_indirect:
                continue
            try:
                rect = pymupdf.Rect([float(v) for v in an.Rect]) * tmat
                rect.normalize()
            except Exception:  # noqa: BLE001
                rect = None
            act = an.get("/A")
            uri = _text(act.get("/URI")) if _is_dict(act) else None
            out.append(
                {"xref": an.objgen[0], "page": p + 1, "rect": _rect_list(rect), "uri": uri,
                 "contents": _text(an.get("/Contents")), "text": _link_text(fdoc, p, rect) if rect else "",
                 "tagged": "/StructParent" in an}
            )  # fmt: skip
    return out


@router.get("/links/{file_id}")
def get_links(file_id: str, password: str | None = None):
    """Link annotations with their description (/Contents), target, underlying text and tag status."""
    pdf, fdoc, _sf = _open(file_id, password)
    try:
        return {"links": _links(pdf, fdoc)}
    finally:
        _close(pdf, fdoc)


@router.post("/links/alt", response_model=ToolResult)
def link_alt(req: LinkAltRequest):
    """Describe links for screen readers: /Contents on the annotation and /Alt on its Link tag.

    With ``auto`` every link without a description gets one from the text it covers or its target.
    Untagged links in a tagged document get a Link element (with an /OBJR) inside the element they cover.
    """
    text = req.alt if req.alt is not None else req.contents
    if not req.auto and (req.xref is None or text is None):
        raise HTTPException(status_code=422, detail="Provide xref and alt, or set auto")
    pdf, fdoc, sf = _open(req.file_id, req.password)
    updated, tagged_new = 0, 0
    try:
        _indirectify(pdf)
        links = _links(pdf, fdoc)
        if req.xref is not None and not any(lk["xref"] == req.xref for lk in links):
            raise HTTPException(status_code=404, detail=f"No link annotation with xref {req.xref}")
        tree = _parent_tree(pdf)
        tagged_doc = _is_dict(pdf.Root.get("/StructTreeRoot"))
        an = Analysis(pdf, fdoc)
        for lk in links:
            if req.xref is not None and lk["xref"] != req.xref:
                continue
            if req.xref is not None and text is not None:
                desc = text.strip()
            else:
                if lk["contents"] and not req.overwrite:
                    continue
                if lk["text"]:
                    desc = lk["text"]
                elif lk["uri"]:
                    desc = f"Link to {lk['uri']}"
                else:
                    desc = "Link"
            annot = pdf.get_object(lk["xref"], 0)
            if desc:
                annot.Contents = String(desc)
            elif "/Contents" in annot:
                del annot["/Contents"]
            updated += 1
            elem = None
            if "/StructParent" in annot:
                elem = tree.get(int(annot.StructParent))
            elif tagged_doc:
                p = lk["page"] - 1
                pg = pdf.pages[p]
                elem = pdf.make_indirect(
                    Dictionary(Type=Name.StructElem, S=Name.Link, Pg=pg.obj,
                               K=Array([Dictionary(Type=Name.OBJR, Obj=annot, Pg=pg.obj)]))
                )  # fmt: skip
                box = pymupdf.Rect(lk["rect"]) if lk["rect"] else None
                host = None
                if box is not None:
                    best = 0.0
                    for it in _page_items(pdf, an, p):
                        if it["bbox"] is not None and it["role"] not in ("Figure", "Table", "L"):
                            ov = _overlap(box, it["bbox"])
                            if ov > best:
                                best, host = ov, it["ref"].obj
                if host is not None:
                    kids = _kids(host)
                    kids.append(elem)
                    _set_kids(host, kids)
                    elem.P = host
                else:
                    _insert_by_position(pdf, an, p, box, elem)
                key = _page_key(pdf, annot, tree, "/StructParent")
                tree[key] = elem
                if pg.obj.get("/Tabs") is None:
                    pg.obj.Tabs = Name.S
                tagged_new += 1
            if _is_dict(elem):
                if desc:
                    elem.Alt = String(desc)
                elif "/Alt" in elem:
                    del elem["/Alt"]
        if tagged_doc:
            _write_parent_tree(pdf, tree)
        out = _save(pdf, sf, "-links")
        n = len(pdf.pages)
    finally:
        _close(pdf, fdoc)
    return ToolResult(outputs=[file_out(out, n)], data={"links_updated": updated, "links_tagged": tagged_new})


# ---- tables --------------------------------------------------------------------------------------


def _find_table(pdf: pikepdf.Pdf, table_id: str | None, table_index: int | None) -> ElemRef:
    rolemap = _role_map(pdf)
    refs = _walk(pdf)
    if table_id:
        ref = _resolve(pdf, table_id, refs)
        if _std(_name(ref.obj.get("/S")), rolemap) != "Table":
            raise HTTPException(status_code=422, detail=f"Element {table_id} is not a Table")
        return ref
    tables = [r for r in refs if _std(_name(r.obj.get("/S")), rolemap) == "Table"]
    if not tables:
        raise HTTPException(status_code=404, detail="This PDF has no Table tags")
    i = (table_index or 1) - 1
    if i >= len(tables):
        raise HTTPException(status_code=404, detail=f"There are only {len(tables)} table(s)")
    return tables[i]


def _table_rows(table: Any, rolemap: dict[str, str]) -> list[list[Any]]:
    rows: list[list[Any]] = []

    def go(node: Any, depth: int) -> None:
        for k in _kids(node):
            if not _is_elem(k) or depth > 4:
                continue
            role = _std(_name(k.get("/S")), rolemap)
            if role == "TR":
                rows.append([c for c in _kids(k) if _is_elem(c) and _std(_name(c.get("/S")), rolemap) in CELL_TYPES])
            elif role in ROW_GROUP_TYPES:
                go(k, depth + 1)

    go(table, 0)
    return rows


def _span_of(cell: Any, key: str) -> int:
    d = _attr(cell, "/Table", create=False)
    try:
        return max(1, int(d.get(key, 1))) if d is not None else 1
    except Exception:  # noqa: BLE001
        return 1


def _grid(rows: list[list[Any]]) -> list[tuple[Any, int, int, int, int]]:
    """(cell, row, col, rowspan, colspan) honouring RowSpan/ColSpan."""
    taken: set[tuple[int, int]] = set()
    out = []
    for r, row in enumerate(rows):
        c = 0
        for cell in row:
            while (r, c) in taken:
                c += 1
            rs, cs = _span_of(cell, "/RowSpan"), _span_of(cell, "/ColSpan")
            for dr in range(rs):
                for dc in range(cs):
                    taken.add((r + dr, c + dc))
            out.append((cell, r, c, rs, cs))
            c += cs
    return out


def _id_tree_add(pdf: pikepdf.Pdf, ident: str, elem: Any) -> None:
    root = pdf.Root.StructTreeRoot
    tree: dict[str, Any] = {}
    idt = root.get("/IDTree")

    def read(node: Any, depth: int = 0) -> None:
        if not _is_dict(node) or depth > 30:
            return
        names = node.get("/Names")
        if isinstance(names, Array):
            for i in range(0, len(names) - 1, 2):
                tree[bytes(names[i]).decode("latin-1")] = names[i + 1]
        kids = node.get("/Kids")
        if isinstance(kids, Array):
            for k in kids:
                read(k, depth + 1)

    read(idt)
    tree[ident] = elem
    flat: list = []
    for k in sorted(tree):
        flat.extend([String(k), tree[k]])
    root.IDTree = pdf.make_indirect(Dictionary(Names=Array(flat)))


@router.post("/tables/headers", response_model=ToolResult)
def table_headers(req: TableHeadersRequest):
    """Make the first rows/columns of a table header cells (TH with /Scope) and link data cells to them
    through /ID and /Headers, so screen readers announce headers with each cell."""
    pdf, fdoc, sf = _open(req.file_id, req.password)
    try:
        _require_tagged(pdf)
        _indirectify(pdf)
        rolemap = _role_map(pdf)
        ref = _find_table(pdf, req.table_id, req.table_index)
        rows = _table_rows(ref.obj, rolemap)
        if not rows or not any(rows):
            raise HTTPException(status_code=422, detail="The table has no TR/TD/TH structure")
        grid = _grid(rows)
        n_rows = max(r + rs for _c, r, _cc, rs, _cs in grid)
        n_cols = max(c + cs for _c, _r, c, _rs, cs in grid)
        tag = uuid.uuid4().hex[:6]
        col_headers: dict[int, list[str]] = defaultdict(list)
        row_headers: dict[int, list[str]] = defaultdict(list)
        th = td = 0
        for cell, r, c, rs, cs in grid:
            in_rows = r < req.header_rows
            in_cols = c < req.header_cols
            attr = _attr(cell, "/Table")
            if in_rows or in_cols:
                cell.S = Name.TH
                if req.scope == "auto":
                    scope = "Both" if in_rows and in_cols else "Column" if in_rows else "Row"
                else:
                    scope = req.scope.capitalize()
                attr.Scope = Name("/" + scope)
                ident = _text(cell.get("/ID")) or f"th-{tag}-{r}-{c}"
                cell.ID = String(ident)
                _id_tree_add(pdf, ident, cell)
                if scope in ("Column", "Both"):
                    for cc in range(c, c + cs):
                        col_headers[cc].append(ident)
                if scope in ("Row", "Both"):
                    for rr in range(r, r + rs):
                        row_headers[rr].append(ident)
                if "/Headers" in attr:
                    del attr["/Headers"]
                th += 1
            else:
                cell.S = Name.TD
                for k in ("/Scope",):
                    if k in attr:
                        del attr[k]
                td += 1
        for cell, r, c, rs, cs in grid:
            if _name(cell.get("/S")) != "TD":
                continue
            hdrs: list[str] = []
            for cc in range(c, c + cs):
                hdrs.extend(h for h in col_headers.get(cc, []) if h not in hdrs)
            for rr in range(r, r + rs):
                hdrs.extend(h for h in row_headers.get(rr, []) if h not in hdrs)
            attr = _attr(cell, "/Table")
            if hdrs:
                attr.Headers = Array([String(h) for h in hdrs])
            elif "/Headers" in attr:
                del attr["/Headers"]
        out = _save(pdf, sf, "-table")
        n = len(pdf.pages)
    finally:
        _close(pdf, fdoc)
    return ToolResult(
        outputs=[file_out(out, n)],
        data={"table_id": ref.id, "rows": n_rows, "columns": n_cols, "header_cells": th, "data_cells": td},
    )


@router.post("/tables/spans", response_model=ToolResult)
def table_spans(req: TableSpansRequest):
    """Set a table cell's RowSpan/ColSpan attributes (merged cells)."""
    pdf, fdoc, sf = _open(req.file_id, req.password)
    try:
        _require_tagged(pdf)
        _indirectify(pdf)
        rolemap = _role_map(pdf)
        ref = _resolve(pdf, req.cell_id)
        if _std(_name(ref.obj.get("/S")), rolemap) not in CELL_TYPES:
            raise HTTPException(status_code=422, detail=f"Element {req.cell_id} is not a table cell (TD/TH)")
        attr = _attr(ref.obj, "/Table")
        for key, val in (("/RowSpan", req.rowspan), ("/ColSpan", req.colspan)):
            if val > 1:
                attr[key] = val
            elif key in attr:
                del attr[key]
        out = _save(pdf, sf, "-table")
        n = len(pdf.pages)
    finally:
        _close(pdf, fdoc)
    data = {"cell_id": req.cell_id, "rowspan": req.rowspan, "colspan": req.colspan}
    return ToolResult(outputs=[file_out(out, n)], data=data)


# ---- artifacts -----------------------------------------------------------------------------------


def _event_box(ev: Event, an_page: dict) -> pymupdf.Rect | None:
    if ev.kind == "text":
        s = an_page["index"].match(ev.point)
        if s is not None:
            return s.bbox
        return pymupdf.Rect(ev.point, ev.point) if ev.point is not None else None
    return ev.bbox


@router.post("/artifacts", response_model=ToolResult)
def artifacts(req: ArtifactsRequest):
    """Mark content as artifacts (not read aloud): running headers/footers, or everything in given regions.

    Tagged content is retagged ``/Artifact`` and removed from the structure tree; untagged content is
    wrapped in an ``/Artifact`` sequence.
    """
    mode = "headers-footers" if req.regions == "headers-footers" else ("regions" if req.regions else req.mode)
    if mode == "regions" and (not isinstance(req.regions, list) or not req.regions):
        raise HTTPException(status_code=422, detail="Provide regions: [{page, rect: [x0, y0, x1, y1]}]")
    pdf, fdoc, sf = _open(req.file_id, req.password)
    stats = Counter()
    try:
        _indirectify(pdf)
        n = len(pdf.pages)
        an = Analysis(pdf, fdoc)
        regions: dict[int, list[tuple[pymupdf.Rect, str | None]]] = defaultdict(list)
        if mode == "headers-footers":
            all_lines = [_lines(an.page(i)["spans"]) for i in range(n)]
            body, _levels = _heading_levels([an.page(i)["spans"] for i in range(n)])
            marks = _margin_lines(fdoc, all_lines, req.margin, body)
            for i, lines in enumerate(all_lines):
                for ln in lines:
                    band = marks.get((i, id(ln)))
                    if band:
                        regions[i].append((ln.bbox + (-1, -1, 1, 1), band))
        else:
            for rg in req.regions:  # type: ignore[union-attr]
                if rg.page > n:
                    raise HTTPException(status_code=404, detail=f"Page {rg.page} does not exist")
                r = pymupdf.Rect(rg.rect)
                r.normalize()
                if r.is_empty:
                    raise HTTPException(status_code=422, detail=f"Empty region on page {rg.page}")
                regions[rg.page - 1].append((r, None))
        allowed = set(_pages(req.pages, n))
        tree = _parent_tree(pdf)
        for p, rects in regions.items():
            if p not in allowed:
                continue
            page = an.page(p)
            scan: Scan = page["scan"]
            hits: dict[int, str | None] = {}
            per_mcid: dict[int, list[bool]] = defaultdict(list)

            def band_of(box: pymupdf.Rect, whole: bool, rects: list = rects) -> str | None:
                """Region band an object falls in: by its centre, or (forms) by most of its area."""
                if whole:
                    area = max(box.width * box.height, 1e-6)
                    return next((b for r, b in rects if (r & box).width * (r & box).height > 0.5 * area), "none")
                c = (box.tl + box.br) / 2
                return next((b for r, b in rects if r.contains(c)), "none")

            tagged_forms: set[int] = set()
            for ev in scan.events:
                if ev.kind == "form" and ev.mcid is None and not ev.artifact and _form_is_tagged(ev.xobj):
                    tagged_forms.add(ev.start)  # its own marked content is handled below, never the whole Do
            # marked content inside tagged forms (MCR /Stm): page-space boxes from the nested scan
            per_form: dict[tuple, list[bool]] = defaultdict(list)
            form_bands: dict[tuple, str | None] = {}
            for ev, key, art in page["flat"]:
                if not isinstance(key, tuple) or art:
                    continue
                box = _event_box(ev, page)
                if box is None:
                    continue
                band = band_of(box, False)
                per_form[key].append(band != "none")
                if band != "none":
                    form_bands.setdefault(key, band)
            for ev in scan.events:
                if ev.start in tagged_forms:
                    continue
                box = _event_box(ev, page)
                if box is None:
                    continue
                band = band_of(box, ev.kind == "form")
                inside = band != "none"
                if ev.mcid is not None:
                    per_mcid[ev.mcid].append(inside)
                    if inside:
                        hits.setdefault(-1 - ev.mcid, band)
                elif inside and not ev.artifact:
                    hits[ev.start] = band

            def kind_for(band: str | None) -> ArtifactKind:
                t = req.artifact_type
                if t == "auto":
                    return ("artifact", "Pagination", band) if band else ("artifact", "Layout", None)
                if t == "background":
                    return ("artifact", "Layout", "Background")
                return ("artifact", t.capitalize(), band if t == "pagination" else None)

            mcids = {m for m, flags in per_mcid.items() if sum(flags) * 2 > len(flags)}
            by_kind: dict[ArtifactKind, set[int]] = defaultdict(set)
            for m in mcids:
                by_kind[kind_for(hits.get(-1 - m))].add(m)
            for kind, ms in by_kind.items():
                stats["tagged_to_artifact"] += _mcids_to_artifacts(pdf, an, p, ms, kind, tree)
            form_by_kind: dict[tuple, tuple[Any, set[int]]] = {}
            for (objgen, m), flags in per_form.items():
                if sum(flags) * 2 <= len(flags):
                    continue
                kind = kind_for(form_bands.get((objgen, m)))
                stm = pdf.get_object(objgen)
                form_by_kind.setdefault((objgen, kind), (stm, set()))[1].add(m)
            for (_og, kind), (stm, ms) in form_by_kind.items():
                stats["tagged_to_artifact"] += _form_mcids_to_artifacts(pdf, an, stm, ms, kind, tree)
            wraps = {start: kind_for(band) for start, band in hits.items() if start >= 0}
            if wraps:
                _wrap_events(pdf, an, p, wraps, tree)  # type: ignore[arg-type]
                stats["untagged_wrapped"] += len(wraps)
            if mcids or wraps or form_by_kind:
                stats["pages"] += 1
        if _is_dict(pdf.Root.get("/StructTreeRoot")):
            _write_parent_tree(pdf, tree)
        out = _save(pdf, sf, "-artifacts")
    finally:
        _close(pdf, fdoc)
    return ToolResult(
        outputs=[file_out(out, n)],
        data={"mode": mode, "pages_changed": stats["pages"], "tagged_content_marked": stats["tagged_to_artifact"],
              "untagged_content_marked": stats["untagged_wrapped"]},
    )  # fmt: skip


# ---- document properties / remove tags ---------------------------------------------------------


@router.post("/document", response_model=ToolResult)
def document_props(req: DocumentRequest):
    """Set the accessibility-relevant document properties: title (shown in the title bar), language,
    author/subject/keywords, tab order of annotations and the tagged flag."""
    lang = _check_lang(req.lang)
    pdf, fdoc, sf = _open(req.file_id, req.password)
    try:
        title = req.title.strip() if req.title and req.title.strip() else None  # blank = keep
        _set_title_lang(pdf, title, lang, req.display_doc_title)
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as meta:
            if req.author is not None:
                if req.author.strip():
                    meta["dc:creator"] = [req.author.strip()]
                    pdf.docinfo["/Author"] = String(req.author.strip())
            if req.subject is not None and req.subject.strip():
                meta["dc:description"] = req.subject.strip()
                pdf.docinfo["/Subject"] = String(req.subject.strip())
            if req.keywords is not None and req.keywords.strip():
                meta["pdf:Keywords"] = req.keywords.strip()
                pdf.docinfo["/Keywords"] = String(req.keywords.strip())
        tabs = {"structure": Name.S, "row": Name.R, "column": Name.C}.get(req.tab_order)
        if tabs is not None:
            for pg in pdf.pages:
                pg.obj.Tabs = tabs
        tagged = _is_dict(pdf.Root.get("/StructTreeRoot"))
        if req.mark_tagged and tagged:
            pdf.Root.MarkInfo = Dictionary(Marked=True)
        out = _save(pdf, sf, "-props")
        n = len(pdf.pages)
        data = {
            "title": _text(pdf.docinfo.get("/Title")),
            "language": _text(pdf.Root.get("/Lang")),
            "display_doc_title": req.display_doc_title,
            "tab_order": req.tab_order,
            "tagged": tagged,
        }
    finally:
        _close(pdf, fdoc)
    warnings = [] if data["tagged"] else ["The document has no tags; run Auto-tag to make it accessible."]
    return ToolResult(outputs=[file_out(out, n)], data=data, warnings=warnings)


@router.post("/remove-tags", response_model=ToolResult)
def remove_tags(req: RemoveTagsRequest):
    """Remove the structure tree and all structure marked content (optional content and replacement-text
    spans are kept; artifacts too when asked)."""
    pdf, fdoc, sf = _open(req.file_id, req.password)
    try:
        had = _is_dict(pdf.Root.get("/StructTreeRoot"))
        _clear_structure(pdf)
        for key in ("/MarkInfo",):
            if key in pdf.Root:
                del pdf.Root[key]
        streams = 0
        for pg in pdf.pages:
            ops = _parse(pg)
            if not ops:
                continue
            scan = _scan(ops, _resources(pg.obj), _ident())
            drop, replace = _strip_plan(scan, req.keep_artifacts)
            if drop or replace:
                new = [replace.get(i, ins) for i, ins in enumerate(ops) if i not in drop]
                _write_stream(pdf, pg, new, True)
                streams += 1
        streams += _strip_forms(pdf, keep_artifacts=req.keep_artifacts)
        out = _save(pdf, sf, "-untagged")
        n = len(pdf.pages)
    finally:
        _close(pdf, fdoc)
    return ToolResult(outputs=[file_out(out, n)], data={"had_tags": had, "streams_cleaned": streams})
