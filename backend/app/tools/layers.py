"""Layers (Optional Content): list, show/hide, rename, reorder, lock, create, delete, import as a layer,
move page content into a layer, merge layers and flatten.

PDF mechanics in one paragraph: an Optional Content Group (OCG) is a dictionary
``<< /Type /OCG /Name (Dimensions) >>``. Content belongs to a layer in three ways: a content-stream
section ``/OC /MC0 BDC ... EMC`` whose name resolves to the OCG through the page's
``/Resources /Properties``; an XObject (image or form) carrying an ``/OC`` key; or an annotation
carrying ``/OC``. ``/OC`` may also point at an OCMD (membership dictionary) that combines several OCGs
with a ``/P`` policy or a ``/VE`` visibility expression. The document-wide list and the default
visibility live in ``/Root /OCProperties``: ``/OCGs`` (every group) and ``/D`` (the default
configuration with ``/ON``, ``/OFF``, ``/Order`` (the panel tree), ``/Locked``, ``/RBGroups`` and
``/AS`` usage-application dictionaries). Per-group print/view/export behaviour sits in the OCG's
``/Usage`` dictionary. PyMuPDF is used where it has first-class support (placing pages or images in a
layer); pikepdf does the raw dictionary and content-stream surgery.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

import pikepdf
import pymupdf
from fastapi import APIRouter, HTTPException
from pikepdf import Array, Dictionary, Name, String
from pydantic import BaseModel, Field

from ..pdfutil import file_out, open_pdf, require_pdf, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import StoredFile, store

router = APIRouter(prefix="/api/layers", tags=["layers"])

# ---- plan gating (merged into app.plans at import time) ----------------------------------------

TOOL_TIERS: dict[str, str] = {"layers": "pro"}
TOOL_LABELS: dict[str, str] = {"layers": "PDF layers (optional content)"}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/layers/run"): "layers",
    ("POST", "/api/layers/visibility"): "layers",
    ("POST", "/api/layers/rename"): "layers",
    ("POST", "/api/layers/reorder"): "layers",
    ("POST", "/api/layers/lock"): "layers",
    ("POST", "/api/layers/create"): "layers",
    ("POST", "/api/layers/delete"): "layers",
    ("POST", "/api/layers/import"): "layers",
    ("POST", "/api/layers/move-page-content"): "layers",
    ("POST", "/api/layers/merge"): "layers",
    ("POST", "/api/layers/flatten"): "layers",
    ("POST", "/api/layers/group"): "layers",
    ("POST", "/api/layers/properties"): "layers",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = set()
FEATURES: dict[str, list[str]] = {
    "pro": ["Layers: show, hide, rename, lock, merge and flatten optional content, or import files as layers"],
}

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".gif", ".pnm", ".pgm", ".ppm", ".jxr", ".jpx"}


# ---- request models -------------------------------------------------------------------------


class _Base(BaseModel):
    file_id: str
    password: str | None = None


class VisibilityChange(BaseModel):
    xref: int = Field(ge=1)
    on: bool = True
    # print / export / view only: drop the /Usage entry so the layer follows its on/off state again
    inherit: bool = False


class VisibilityRequest(_Base):
    changes: list[VisibilityChange] = Field(min_length=1)
    apply_to: Literal["default", "print", "export", "view", "all"] = "default"


UsageState = Literal["on", "off", "inherit"]


class PropertiesRequest(_Base):
    """Everything the Layer Properties dialog edits, saved as one version."""

    xref: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    intent: Literal["view", "design", "all"] | None = None
    on: bool | None = None
    view: UsageState | None = None
    print: UsageState | None = None
    export: UsageState | None = None


class GroupRequest(_Base):
    """Create a labelled group in the layers panel and move ``children`` (layer xrefs) into it."""

    name: str = Field(min_length=1, max_length=255)
    parent: int | None = Field(default=None, ge=1, description="Nest the group under this layer")
    children: list[int] = Field(default_factory=list, max_length=1000)


class RenameRequest(_Base):
    xref: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=255)


class ReorderRequest(_Base):
    order: list[Any] = Field(description="OCG xrefs; a nested list is a group (optionally starting with a label)")


class LockRequest(_Base):
    xref: int = Field(ge=1)
    locked: bool = True


class CreateRequest(_Base):
    name: str = Field(min_length=1, max_length=255)
    on: bool = True
    intent: Literal["view", "design", "all"] = "view"


class DeleteRequest(_Base):
    xref: int = Field(ge=1)
    remove_content: bool = False


# PDF user space is limited to about 14400 pt (200 in) per side; scale is a factor of the source size.
_COORD = 14400.0
_MAX_SCALE = 100.0


class Position(BaseModel):
    """Top-left corner of the placed art in the page's visible (rotated) coordinates, plus a scale."""

    x: float = Field(default=0.0, ge=-_COORD, le=_COORD)
    y: float = Field(default=0.0, ge=-_COORD, le=_COORD)
    scale: float = Field(default=1.0, gt=0, le=_MAX_SCALE)


class ImportRequest(_Base):
    source_file_id: str
    source_password: str | None = None
    source_pages: str = "all"
    target_pages: str = "append"
    layer_name: str | None = None
    layer_xref: int | None = Field(default=None, ge=1)
    on: bool = True
    position: Literal["fit", "custom"] | Position = "fit"
    x: float = Field(default=0.0, ge=-_COORD, le=_COORD)
    y: float = Field(default=0.0, ge=-_COORD, le=_COORD)
    scale: float = Field(default=1.0, gt=0, le=_MAX_SCALE)
    # Register the source PDF's own layers as child layers of the new (or chosen) layer.
    preserve_source_layers: bool = False


class MovePageContentRequest(_Base):
    pages: str = "all"
    layer_name: str | None = None
    layer_xref: int | None = Field(default=None, ge=1)
    on: bool = True


class MergeRequest(_Base):
    source_xrefs: list[int] = Field(min_length=1)
    target_xref: int = Field(ge=1)


class FlattenRequest(_Base):
    mode: Literal["visible-only", "all"] = "visible-only"


class RunRequest(_Base):
    """The generic tool-page form: one action select plus the fields the import action needs."""

    action: Literal["list", "show-all", "hide-all", "flatten-visible", "flatten-all", "import-as-layer"] = "list"
    source_file_id: str | None = None
    source_password: str | None = None
    source_pages: str = "all"
    target_pages: str = "append"
    layer_name: str | None = None
    layer_xref: int | None = Field(default=None, ge=1)
    on: bool = True
    position: Literal["fit", "custom"] = "fit"
    x: float = Field(default=0.0, ge=-_COORD, le=_COORD)
    y: float = Field(default=0.0, ge=-_COORD, le=_COORD)
    scale: float = Field(default=1.0, gt=0, le=_MAX_SCALE)
    preserve_source_layers: bool = False


# ---- pikepdf helpers --------------------------------------------------------------------------


def _open_pike(file_id: str, password: str | None) -> tuple[pikepdf.Pdf, StoredFile]:
    sf = require_pdf(file_id)
    try:
        return pikepdf.open(sf.fs_path, password=password or ""), sf
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except pikepdf.PdfError as e:
        raise HTTPException(status_code=400, detail=f"Could not open {sf.name}: {e}") from e


def _pike_ocg_list(pdf: pikepdf.Pdf) -> list[int]:
    """Object numbers of /OCProperties /OCGs, in array order."""
    ocp = pdf.Root.get("/OCProperties")
    arr = ocp.get("/OCGs") if _is_dict(ocp) else None
    if not isinstance(arr, Array):
        return []
    return [x for x in (_xref(o) for o in arr) if x is not None]


def _fitz_ocg_list(doc: pymupdf.Document) -> list[int]:
    kind, val = doc.xref_get_key(doc.pdf_catalog(), "OCProperties/OCGs")
    return [int(m) for m in re.findall(r"(\d+)\s+\d+\s+R", val)] if kind == "array" else []


def _xref_map(before: list[int], path: Path) -> dict[int, int]:
    """Old -> new OCG object numbers across a save.

    Both qpdf and PyMuPDF's garbage collection renumber objects when writing, but the /OCGs array keeps
    its order, so position gives the mapping. Every xref a response reports refers to the output file.
    """
    with pikepdf.open(path) as out:
        after = _pike_ocg_list(out)
    if len(after) != len(before):
        return {}
    return dict(zip(before, after, strict=True))


def _save_pike(pdf: pikepdf.Pdf, name: str) -> tuple[StoredFile, int, dict[int, int]]:
    before = _pike_ocg_list(pdf)
    fid, path = store.output_path(name)
    pdf.save(path, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.preserve)
    n = len(pdf.pages)
    return store.register_output(fid, path, "application/pdf"), n, _xref_map(before, path)


_XREF_KEYS = {"xref"}
_XREF_LIST_KEYS = {"locked_layers", "rb_groups"}


def _remap(data: Any, xmap: dict[int, int]) -> Any:
    """Translate input-file OCG xrefs in response data to the output file's numbering."""

    def tr(v: Any) -> Any:
        if isinstance(v, list):
            return [tr(i) for i in v]
        return xmap.get(v, v) if isinstance(v, int) and not isinstance(v, bool) else v

    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for k, v in data.items():
            if k in _XREF_KEYS or k in _XREF_LIST_KEYS:
                out[k] = tr(v)
            else:
                out[k] = _remap(v, xmap)
        return out
    if isinstance(data, list):
        return [_remap(v, xmap) for v in data]
    return data


def _result(out: StoredFile, n: int, xmap: dict[int, int], data: dict[str, Any], warnings: list[str] | None = None):
    data = _remap(data, xmap)
    changed = {str(k): v for k, v in xmap.items() if k != v}
    if changed:
        data["xref_map"] = changed
    return ToolResult(outputs=[file_out(out, n)], data=data, warnings=warnings or [])


def _xref(obj: Any) -> int | None:
    """Object number of an indirect object, None for direct objects and non-objects."""
    try:
        if isinstance(obj, pikepdf.Object) and obj.is_indirect:
            return obj.objgen[0]
    except Exception:  # noqa: BLE001
        return None
    return None


def _is_dict(obj: Any) -> bool:
    return isinstance(obj, pikepdf.Object) and (isinstance(obj, Dictionary) or isinstance(obj, pikepdf.Stream))


def _is_ocg(obj: Any) -> bool:
    return _is_dict(obj) and obj.get("/Type") == Name.OCG


def _is_ocmd(obj: Any) -> bool:
    return _is_dict(obj) and (obj.get("/Type") == Name.OCMD or ("/OCGs" in obj and "/Type" not in obj))


def _pages(spec: str | None, page_count: int) -> list[int]:
    try:
        return parse_page_spec(spec or "all", page_count)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


class _OC:
    """The document's optional-content tables, read once and mutated through small helpers."""

    def __init__(self, pdf: pikepdf.Pdf, create: bool = False) -> None:
        self.pdf = pdf
        root = pdf.Root
        ocp = root.get("/OCProperties")
        if ocp is None or not _is_dict(ocp):
            if not create:
                raise HTTPException(status_code=400, detail="This PDF has no layers")
            d = Dictionary(Order=Array([]), ON=Array([]), OFF=Array([]))
            ocp = pdf.make_indirect(Dictionary(OCGs=Array([]), D=d))
            root.OCProperties = ocp
        if "/OCGs" not in ocp or not isinstance(ocp.OCGs, Array):
            ocp.OCGs = Array([])
        if "/D" not in ocp or not _is_dict(ocp.D):
            ocp.D = Dictionary()
        self.ocp = ocp
        self.d = ocp.D
        self.ocgs: dict[int, pikepdf.Object] = {}
        for o in ocp.OCGs:
            x = _xref(o)
            if x is not None and _is_dict(o) and x not in self.ocgs:
                self.ocgs[x] = o

    # -- lookups ------------------------------------------------------------------------------

    def require(self, xref: int) -> pikepdf.Object:
        if xref not in self.ocgs:
            raise HTTPException(status_code=404, detail=f"No layer with xref {xref}")
        return self.ocgs[xref]

    def name(self, xref: int) -> str:
        n = self.ocgs[xref].get("/Name")
        return str(n) if n is not None else f"Layer {xref}"

    def _list(self, key: str) -> set[int]:
        arr = self.d.get(key)
        if not isinstance(arr, Array):
            return set()
        return {x for x in (_xref(o) for o in arr) if x is not None}

    def states(self) -> dict[int, bool]:
        """Default visibility: /BaseState (default /ON) overridden by the /ON and /OFF arrays."""
        base_off = self.d.get("/BaseState") == Name.OFF
        on, off = self._list("/ON"), self._list("/OFF")
        return {x: (x in on) if base_off else (x not in off) for x in self.ocgs}

    def write_states(self, states: dict[int, bool]) -> None:
        self.d.ON = Array([self.ocgs[x] for x in self.ocgs if states.get(x, True)])
        self.d.OFF = Array([self.ocgs[x] for x in self.ocgs if not states.get(x, True)])
        if "/BaseState" in self.d:
            del self.d["/BaseState"]

    def locked(self) -> set[int]:
        return self._list("/Locked")

    def set_locked(self, xref: int, locked: bool) -> None:
        cur = [x for x in self.locked() if x != xref]
        if locked:
            cur.append(xref)
        self.d.Locked = Array([self.ocgs[x] for x in cur if x in self.ocgs])

    def order_tree(self) -> list[dict[str, Any]]:
        order = self.d.get("/Order")
        if not isinstance(order, Array):
            return [{"xref": x, "name": self.name(x), "children": []} for x in self.ocgs]
        return self._tree(order)

    def _tree(self, arr: Array) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        for item in arr:
            if isinstance(item, Array):
                items = list(item)
                label = None
                if items and isinstance(items[0], String):
                    label = str(items[0])
                    items = items[1:]
                children = self._tree(Array(items))
                # An unlabelled array directly after a group nests under that group (PDF 32000 8.11.4.3).
                if label is None and nodes and nodes[-1]["xref"] is not None and not nodes[-1]["children"]:
                    nodes[-1]["children"] = children
                else:
                    nodes.append({"xref": None, "name": label or "", "children": children})
            else:
                x = _xref(item)
                if x in self.ocgs:
                    nodes.append({"xref": x, "name": self.name(x), "children": []})
        return nodes

    def ordered_xrefs(self) -> set[int]:
        found: set[int] = set()

        def walk(nodes: list[dict[str, Any]]) -> None:
            for n in nodes:
                if n["xref"] is not None:
                    found.add(n["xref"])
                walk(n["children"])

        walk(self.order_tree())
        return found

    def rb_groups(self) -> list[list[int]]:
        groups = self.d.get("/RBGroups")
        if not isinstance(groups, Array):
            return []
        out = []
        for g in groups:
            if isinstance(g, Array):
                xs = [x for x in (_xref(o) for o in g) if x in self.ocgs]
                if xs:
                    out.append(xs)
        return out

    def add(self, name: str, on: bool, intent: str = "view") -> int:
        intents = {"view": [Name.View], "design": [Name.Design], "all": [Name.View, Name.Design]}[intent]
        ocg = self.pdf.make_indirect(
            Dictionary(
                {
                    "/Type": Name.OCG,
                    "/Name": String(name),
                    "/Intent": Array(intents),
                    "/Usage": Dictionary(CreatorInfo=Dictionary(Creator=String("AM PDF Editor"), Subtype=Name.Artwork)),
                }
            )
        )
        xref = ocg.objgen[0]
        self.ocp.OCGs.append(ocg)
        self.ocgs[xref] = ocg
        states = self.states()
        states[xref] = on
        self.write_states(states)
        if not isinstance(self.d.get("/Order"), Array):
            self.d.Order = Array([])
        self.d.Order.append(ocg)
        return xref

    def remove(self, xrefs: Iterable[int]) -> None:
        """Drop OCGs from every table of every configuration (and empty the OCProperties if none are left)."""
        gone = set(xrefs)
        self.ocp.OCGs = Array([o for x, o in self.ocgs.items() if x not in gone])
        configs = [self.d] + [c for c in (self.ocp.get("/Configs") or []) if _is_dict(c)]
        for cfg in configs:
            for key in ("/ON", "/OFF", "/Locked"):
                arr = cfg.get(key)
                if isinstance(arr, Array):
                    cfg[key] = Array([o for o in arr if _xref(o) not in gone])
            order = cfg.get("/Order")
            if isinstance(order, Array):
                cfg["/Order"] = self._prune_order(order, gone)
            rbg = cfg.get("/RBGroups")
            if isinstance(rbg, Array):
                kept = []
                for g in rbg:
                    if isinstance(g, Array):
                        g2 = Array([o for o in g if _xref(o) not in gone])
                        if len(g2) > 1:
                            kept.append(g2)
                cfg["/RBGroups"] = Array(kept)
            as_ = cfg.get("/AS")
            if isinstance(as_, Array):
                for usage in as_:
                    if _is_dict(usage) and isinstance(usage.get("/OCGs"), Array):
                        usage.OCGs = Array([o for o in usage.OCGs if _xref(o) not in gone])
        for x in gone:
            self.ocgs.pop(x, None)
        if not self.ocgs:
            del self.pdf.Root["/OCProperties"]

    def _prune_order(self, arr: Array, gone: set[int]) -> Array:
        out: list[Any] = []
        items = list(arr)
        i = 0
        while i < len(items):
            item = items[i]
            if isinstance(item, Array):
                sub = self._prune_order(item, gone)
                # keep labelled groups even when empty; drop empty anonymous child arrays
                if len(sub) and not (len(sub) == 1 and isinstance(sub[0], String)):
                    out.append(sub)
                elif len(sub) == 1 and isinstance(sub[0], String):
                    out.append(sub)
                i += 1
                continue
            x = _xref(item)
            if x in gone:
                # Promote the removed group's children one level up so they stay in the panel.
                if i + 1 < len(items) and isinstance(items[i + 1], Array):
                    nxt = list(items[i + 1])
                    if not (nxt and isinstance(nxt[0], String)):
                        out.extend(self._prune_order(items[i + 1], gone))
                        i += 2
                        continue
                i += 1
                continue
            out.append(item)
            i += 1
        return Array(out)

    def apply_usage(self, ocg: pikepdf.Object, category: str, state: str) -> None:
        """Set /Usage /<category> to on / off, or remove it ("inherit": follow the layer's state)."""
        if state == "inherit":
            _clear_usage(ocg, category)
            self.drop_usage_application(category, ocg)
        else:
            _set_usage(ocg, category, state == "on")
            self.ensure_usage_application(category, category, ocg)

    def drop_usage_application(self, event: str, ocg: pikepdf.Object) -> None:
        as_ = self.d.get("/AS")
        if not isinstance(as_, Array):
            return
        x = _xref(ocg)
        kept = []
        for usage in as_:
            if _is_dict(usage) and usage.get("/Event") == Name(f"/{event}") and isinstance(usage.get("/OCGs"), Array):
                usage.OCGs = Array([o for o in usage.OCGs if _xref(o) != x])
                if not len(usage.OCGs):
                    continue
            kept.append(usage)
        self.d.AS = Array(kept)

    def set_intent(self, xref: int, intent: str) -> None:
        intents = {"view": [Name.View], "design": [Name.Design], "all": [Name.View, Name.Design]}[intent]
        self.ocgs[xref].Intent = Array(intents)

    def insert_children(self, parent: pikepdf.Object, children: list[pikepdf.Object]) -> None:
        """Nest ``children`` under layer ``parent`` in /Order (appending to its child array if it has one)."""
        if not isinstance(self.d.get("/Order"), Array):
            self.d.Order = Array([o for o in self.ocgs.values()])
        px = _xref(parent)

        def walk(arr: Array, depth: int = 0) -> bool:
            if depth > 32:
                return False
            items = list(arr)
            for i, item in enumerate(items):
                if isinstance(item, Array):
                    if walk(item, depth + 1):
                        return True
                    continue
                if _xref(item) != px:
                    continue
                nxt = items[i + 1] if i + 1 < len(items) else None
                if isinstance(nxt, Array) and not (len(nxt) and isinstance(nxt[0], String)):
                    for c in children:
                        nxt.append(c)
                else:
                    arr.insert(i + 1, Array(children))
                return True
            return False

        if not walk(self.d.Order):
            self.d.Order.append(parent)
            self.d.Order.append(Array(children))

    def ensure_usage_application(self, event: str, category: str, ocg: pikepdf.Object) -> None:
        """Register the OCG in the /AS entry for ``event`` so viewers apply its /Usage /<category> state."""
        as_ = self.d.get("/AS")
        if not isinstance(as_, Array):
            as_ = Array([])
            self.d.AS = as_
        for usage in as_:
            if _is_dict(usage) and usage.get("/Event") == Name(f"/{event}"):
                cats = usage.get("/Category")
                if not isinstance(cats, Array) or Name(f"/{category}") not in list(cats):
                    usage.Category = Array(list(cats or []) + [Name(f"/{category}")])
                arr = usage.get("/OCGs")
                if not isinstance(arr, Array):
                    arr = Array([])
                    usage.OCGs = arr
                if _xref(ocg) not in {_xref(o) for o in arr}:
                    arr.append(ocg)
                return
        as_.append(Dictionary(Event=Name(f"/{event}"), Category=Array([Name(f"/{category}")]), OCGs=Array([ocg])))


# ---- visibility evaluation ----------------------------------------------------------------------


def _oc_ocgs(obj: Any, known: dict[int, pikepdf.Object]) -> set[int]:
    """All OCG xrefs an /OC value (OCG or OCMD) refers to."""
    x = _xref(obj)
    if x in known:
        return {x}
    if not _is_ocmd(obj):
        return set()
    found: set[int] = set()
    ocgs = obj.get("/OCGs")
    if isinstance(ocgs, Array):
        found |= {y for y in (_xref(o) for o in ocgs) if y in known}
    elif ocgs is not None and _xref(ocgs) in known:
        found.add(_xref(ocgs))  # type: ignore[arg-type]

    def walk(arr: Any) -> None:
        if isinstance(arr, Array):
            for a in arr:
                walk(a)
        else:
            y = _xref(arr)
            if y in known:
                found.add(y)

    walk(obj.get("/VE"))
    return found


def _eval_ve(arr: Any, states: dict[int, bool]) -> bool:
    if not isinstance(arr, Array) or len(arr) == 0:
        return True
    op = arr[0]
    args = [(_eval_ve(a, states) if isinstance(a, Array) else states.get(_xref(a), True)) for a in list(arr)[1:]]  # type: ignore[arg-type]
    if op == Name.Not:
        return not args[0] if args else True
    if op == Name.And:
        return all(args)
    if op == Name.Or:
        return any(args)
    return True


def _oc_visible(obj: Any, states: dict[int, bool]) -> bool:
    """Visibility of content governed by an /OC value under the given OCG states (PDF 32000 8.11.2.2)."""
    x = _xref(obj)
    if x in states:
        return states[x]
    if not _is_ocmd(obj):
        return True
    if "/VE" in obj:
        return _eval_ve(obj.VE, states)
    ocgs = obj.get("/OCGs")
    if isinstance(ocgs, Array):
        xs = [y for y in (_xref(o) for o in ocgs) if y in states]
    else:
        xs = [_xref(ocgs)] if _xref(ocgs) in states else []
    if not xs:
        return True
    vals = [states[y] for y in xs]  # type: ignore[index]
    policy = obj.get("/P") or Name.AnyOn
    if policy == Name.AllOn:
        return all(vals)
    if policy == Name.AnyOff:
        return not all(vals)
    if policy == Name.AllOff:
        return not any(vals)
    return any(vals)


# ---- listing -----------------------------------------------------------------------------------


def _usage_state(ocg: pikepdf.Object, category: str) -> str | None:
    usage = ocg.get("/Usage")
    if not _is_dict(usage):
        return None
    sub = usage.get(f"/{category}")
    if not _is_dict(sub):
        return None
    st = sub.get(f"/{category}State")
    if st == Name.ON:
        return "on"
    if st == Name.OFF:
        return "off"
    return None


def _walk_resources(
    res: Any,
    visited: set[tuple[int, int]],
    on_oc: Callable[[Any], None],
    on_xobject: Callable[[Any], None] | None = None,
) -> None:
    """Visit every /OC value reachable from a resource dictionary (properties, XObjects, nested forms)."""
    if not _is_dict(res):
        return
    props = res.get("/Properties")
    if _is_dict(props):
        for _k, v in props.items():
            on_oc(v)
    xobjs = res.get("/XObject")
    if _is_dict(xobjs):
        for _k, xo in xobjs.items():
            if not _is_dict(xo):
                continue
            if "/OC" in xo:
                on_oc(xo.OC)
            if on_xobject is not None:
                on_xobject(xo)
            if xo.get("/Subtype") == Name.Form:
                key = xo.objgen if xo.is_indirect else (0, id(xo))
                if key in visited:
                    continue
                visited.add(key)
                _walk_resources(xo.get("/Resources"), visited, on_oc, on_xobject)


def _annot_appearances(annot: Any) -> list[pikepdf.Object]:
    """All appearance streams of an annotation (/AP /N, /R, /D, possibly keyed by state)."""
    out: list[pikepdf.Object] = []
    ap = annot.get("/AP") if _is_dict(annot) else None
    if not _is_dict(ap):
        return out
    for key in ("/N", "/R", "/D"):
        a = ap.get(key)
        if isinstance(a, pikepdf.Stream):
            out.append(a)
        elif _is_dict(a):
            out.extend(v for _k, v in a.items() if isinstance(v, pikepdf.Stream))
    return out


def _normal_appearances(annot: Any) -> list[pikepdf.Object]:
    """The /AP /N appearance stream(s): the ones that decide whether an annotation shows at all."""
    ap = annot.get("/AP") if _is_dict(annot) else None
    n = ap.get("/N") if _is_dict(ap) else None
    if isinstance(n, pikepdf.Stream):
        return [n]
    if _is_dict(n):
        return [v for _k, v in n.items() if isinstance(v, pikepdf.Stream)]
    return []


def _layers_data(pdf: pikepdf.Pdf, sf: StoredFile) -> dict[str, Any]:
    page_count = len(pdf.pages)
    ocp = pdf.Root.get("/OCProperties")
    if ocp is None or not _is_dict(ocp):
        return {
            "name": sf.name,
            "page_count": page_count,
            "has_layers": False,
            "layer_count": 0,
            "layers": [],
            "order": [],
        }
    oc = _OC(pdf)
    states = oc.states()
    locked = oc.locked()
    ordered = oc.ordered_xrefs()

    presence: dict[int, set[int]] = {x: set() for x in oc.ocgs}
    for pno, page in enumerate(pdf.pages, start=1):
        visited: set[tuple[int, int]] = set()

        def hit(obj: Any, pno: int = pno) -> None:
            for x in _oc_ocgs(obj, oc.ocgs):
                presence[x].add(pno)

        _walk_resources(page.obj.get("/Resources"), visited, hit)
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for a in annots:
                if _is_dict(a):
                    if "/OC" in a:
                        hit(a.OC)
                    for ap in _annot_appearances(a):
                        if "/OC" in ap:
                            hit(ap.OC)
                        _walk_resources(ap.get("/Resources"), visited, hit)

    layers = []
    for x, ocg in oc.ocgs.items():
        intent = ocg.get("/Intent")
        if isinstance(intent, Array):
            intents = [str(i)[1:] for i in intent]
        elif intent is not None:
            intents = [str(intent)[1:]]
        else:
            intents = ["View"]
        layers.append(
            {
                "xref": x,
                "name": oc.name(x),
                "on": states[x],
                "locked": x in locked,
                "intent": ", ".join(intents),
                "print": _usage_state(ocg, "Print") or "inherit",
                "view": _usage_state(ocg, "View") or "inherit",
                "export": _usage_state(ocg, "Export") or "inherit",
                "pages": sorted(presence[x]),
                "in_panel": x in ordered,
            }
        )
    configs = []
    for i, cfg in enumerate(c for c in (ocp.get("/Configs") or []) if _is_dict(c)):
        base_off = cfg.get("/BaseState") == Name.OFF
        on_ = {x for x in (_xref(o) for o in (cfg.get("/ON") or [])) if x in oc.ocgs}
        off_ = {x for x in (_xref(o) for o in (cfg.get("/OFF") or [])) if x in oc.ocgs}
        cfg_states = {x: (x in on_) if base_off else (x not in off_) for x in oc.ocgs}
        configs.append(
            {
                "index": i,
                "name": str(cfg.get("/Name") or f"Configuration {i + 1}"),
                "creator": str(cfg.get("/Creator") or ""),
                "base_state": "off" if base_off else "on",
                "on": [x for x, v in cfg_states.items() if v],
                "off": [x for x, v in cfg_states.items() if not v],
                "locked": [x for x in (_xref(o) for o in (cfg.get("/Locked") or [])) if x in oc.ocgs],
            }
        )
    return {
        "name": sf.name,
        "page_count": page_count,
        "has_layers": bool(layers),
        "layer_count": len(layers),
        "hidden_count": sum(1 for layer in layers if not layer["on"]),
        "base_state": "off" if oc.d.get("/BaseState") == Name.OFF else "on",
        "layers": layers,
        "order": oc.order_tree(),
        "rb_groups": oc.rb_groups(),
        "alternate_configs": configs,
    }


def _ui_items(file_id: str, password: str | None) -> list[dict[str, Any]]:
    """The layers panel exactly as MuPDF builds it from /Order (labels, nesting depth, radio groups).

    ``doc.layer_ui_configs()`` reflects the default configuration with /RBGroups applied; it is the
    same tree a viewer shows, so the panel can render it directly.
    """
    doc = open_pdf(file_id, password)
    try:
        items = []
        for it in doc.layer_ui_configs():
            items.append(
                {
                    "number": it.get("number"),
                    "text": it.get("text", ""),
                    "depth": it.get("depth", 0),
                    "type": it.get("type", "checkbox"),
                    "on": bool(it.get("on")),
                    "locked": bool(it.get("locked")),
                }
            )
        return items
    except Exception:  # noqa: BLE001 - MuPDF may reject odd /Order trees; the pikepdf tree still stands
        return []
    finally:
        doc.close()


@router.get("/{file_id}", response_model=ToolResult)
def list_layers(file_id: str, password: str | None = None):
    pdf, sf = _open_pike(file_id, password)
    try:
        data = _layers_data(pdf, sf)
    finally:
        pdf.close()
    if data["has_layers"]:
        data["panel"] = _ui_items(file_id, password)
    return ToolResult(outputs=[], data=data)


# ---- content rewriting -------------------------------------------------------------------------

Action = Literal["hide", "unwrap", "keep"]

_PATH_PAINT = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"}
_DROP_IN_HIDDEN = {"sh", "Do", "Tj", "TJ", "BI", "ID", "EI", "d0", "d1"}


def _ins(op: str, *operands: Any) -> pikepdf.ContentStreamInstruction:
    return pikepdf.ContentStreamInstruction(list(operands), pikepdf.Operator(op))


_BASE14 = {
    "helvetica": "helv",
    "helvetica-bold": "hebo",
    "helvetica-oblique": "heit",
    "helvetica-boldoblique": "hebi",
    "arial": "helv",
    "arial,bold": "hebo",
    "arial-bold": "hebo",
    "arial,italic": "heit",
    "arial,bolditalic": "hebi",
    "times-roman": "tiro",
    "times-bold": "tibo",
    "times-italic": "tiit",
    "times-bolditalic": "tibi",
    "timesnewroman": "tiro",
    "timesnewroman,bold": "tibo",
    "timesnewroman,italic": "tiit",
    "timesnewroman,bolditalic": "tibi",
    "courier": "cour",
    "courier-bold": "cobo",
    "courier-oblique": "coit",
    "courier-boldoblique": "cobi",
    "couriernew": "cour",
    "symbol": "symb",
    "zapfdingbats": "zadb",
}


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


class _FontMetrics:
    """Glyph advances of a PDF font, enough to replay how far a text-showing operator moves the pen.

    Widths come from ``/Widths`` (simple fonts, scaled by ``/FontMatrix`` for Type 3), ``/W`` + ``/DW``
    (CID fonts, with code→CID through Identity or an embedded CMap's ranges) or, for non-embedded
    standard-14 fonts without ``/Widths``, from MuPDF's built-in base-14 metrics.
    """

    def __init__(self, font: pikepdf.Object) -> None:
        self.composite = font.get("/Subtype") == Name.Type0
        self.vertical = False
        self.scale = 0.001
        self.widths: dict[int, float] = {}
        self.default = 0.0
        self.base14: pymupdf.Font | None = None
        self.codespace: list[tuple[int, int, int]] = []  # (nbytes, low, high)
        self.cid_ranges: list[tuple[int, int, int]] = []  # (low, high, first cid); empty = identity
        self.identity = True
        if self.composite:
            self._init_cid(font)
        else:
            self._init_simple(font)

    def _init_simple(self, font: pikepdf.Object) -> None:
        if font.get("/Subtype") == Name.Type3:
            fm = font.get("/FontMatrix")
            self.scale = _num(fm[0], 0.001) if isinstance(fm, Array) and len(fm) == 6 else 0.001
        fd = font.get("/FontDescriptor")
        self.default = _num(fd.get("/MissingWidth"), 0.0) if _is_dict(fd) else 0.0
        widths = font.get("/Widths")
        if isinstance(widths, Array) and len(widths):
            first = int(_num(font.get("/FirstChar"), 0))
            self.widths = {first + i: _num(w) for i, w in enumerate(widths)}
            return
        base = str(font.get("/BaseFont") or "")[1:].split("+")[-1].lower().replace(" ", "")
        code = _BASE14.get(base) or _BASE14.get(base.split(",")[0]) or "helv"
        self.base14 = pymupdf.Font(code)

    def _init_cid(self, font: pikepdf.Object) -> None:
        enc = font.get("/Encoding")
        if isinstance(enc, Name):
            self.vertical = str(enc).endswith("-V")
            self.identity = str(enc) in ("/Identity-H", "/Identity-V")
            self.codespace = [(2, 0, 0xFFFF)]
        elif isinstance(enc, pikepdf.Stream):
            self.vertical = int(_num(enc.get("/WMode"), 0)) == 1
            self._parse_cmap(enc)
        desc = font.get("/DescendantFonts")
        cid = desc[0] if isinstance(desc, Array) and len(desc) else None
        if not _is_dict(cid):
            self.default = 1.0 if not self.vertical else -1.0
            return
        if self.vertical:
            dw2 = cid.get("/DW2")
            self.default = _num(dw2[1], -1000) * 0.001 if isinstance(dw2, Array) and len(dw2) == 2 else -1.0
            self.scale = 0.001
            return  # /W2 per-glyph vertical metrics are rare; DW2 covers the default case
        self.default = _num(cid.get("/DW"), 1000) * 0.001
        w = cid.get("/W")
        if isinstance(w, Array):
            items = list(w)
            i = 0
            while i + 1 < len(items):
                start = int(_num(items[i]))
                nxt = items[i + 1]
                if isinstance(nxt, Array):
                    for k, v in enumerate(nxt):
                        self.widths[start + k] = _num(v)
                    i += 2
                elif i + 2 < len(items):
                    end, v = int(_num(nxt)), _num(items[i + 2])
                    for c in range(start, min(end, start + 65535) + 1):
                        self.widths[c] = v
                    i += 3
                else:
                    break

    def _parse_cmap(self, stream: pikepdf.Stream) -> None:
        try:
            text = stream.read_bytes().decode("latin-1")
        except Exception:  # noqa: BLE001
            text = ""
        hexpair = re.compile(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>(?:\s*(\d+))?")
        for block in re.findall(r"begincodespacerange(.*?)endcodespacerange", text, re.S):
            for lo, hi, _ in hexpair.findall(block):
                self.codespace.append((len(lo) // 2, int(lo, 16), int(hi, 16)))
        for block in re.findall(r"begincidrange(.*?)endcidrange", text, re.S):
            for lo, hi, cid in hexpair.findall(block):
                if cid:
                    self.cid_ranges.append((int(lo, 16), int(hi, 16), int(cid)))
        for block in re.findall(r"begincidchar(.*?)endcidchar", text, re.S):
            for code, cid in re.findall(r"<([0-9A-Fa-f]+)>\s*(\d+)", block):
                self.cid_ranges.append((int(code, 16), int(code, 16), int(cid)))
        self.identity = not self.cid_ranges
        if not self.codespace:
            self.codespace = [(2, 0, 0xFFFF)]

    def _codes(self, data: bytes) -> list[tuple[int, int]]:
        """Split a string into (code, byte length) pairs."""
        if not self.composite:
            return [(b, 1) for b in data]
        out: list[tuple[int, int]] = []
        i = 0
        while i < len(data):
            for n in (1, 2, 3, 4):
                if i + n > len(data):
                    break
                code = int.from_bytes(data[i : i + n], "big")
                if any(nb == n and lo <= code <= hi for nb, lo, hi in self.codespace):
                    out.append((code, n))
                    i += n
                    break
            else:
                n = min(2, len(data) - i)
                out.append((int.from_bytes(data[i : i + n], "big"), n))
                i += n
        return out

    def _width(self, code: int) -> float:
        """Advance of one glyph in text space per unit of font size."""
        if self.composite:
            if self.vertical:
                return self.default
            cid = code
            if not self.identity:
                cid = next((first + code - lo for lo, hi, first in self.cid_ranges if lo <= code <= hi), 0)
            w = self.widths.get(cid)
            return w * 0.001 if w is not None else self.default
        if code in self.widths:
            return self.widths[code] * self.scale
        if self.base14 is not None:
            try:
                return self.base14.glyph_advance(ord(bytes([code]).decode("cp1252")))
            except UnicodeDecodeError:
                return self.base14.glyph_advance(code)
        return self.default * self.scale

    def advance(self, data: bytes, size: float, tc: float, tw: float) -> float:
        """Pen movement of showing ``data`` (PDF 32000 9.4.4), before horizontal scaling."""
        total = 0.0
        for code, n in self._codes(data):
            total += self._width(code) * size + tc + (tw if n == 1 and code == 32 else 0.0)
        return total


class _TextState:
    """The text-state parameters a content stream sets (Tf, Tc, Tw), saved and restored with q/Q."""

    def __init__(self, fonts: Any) -> None:
        self.fonts = fonts if _is_dict(fonts) else None
        self.cache: dict[str, _FontMetrics | None] = {}
        self.font: str | None = None
        self.size = 0.0
        self.tc = 0.0
        self.tw = 0.0
        self.stack: list[tuple[str | None, float, float, float]] = []
        self.in_text = False

    def feed(self, op: str, ops: list) -> None:
        if op == "q":
            self.stack.append((self.font, self.size, self.tc, self.tw))
        elif op == "Q" and self.stack:
            self.font, self.size, self.tc, self.tw = self.stack.pop()
        elif op == "Tf" and len(ops) == 2:
            self.font, self.size = str(ops[0]), _num(ops[1])
        elif op == "Tc" and ops:
            self.tc = _num(ops[0])
        elif op == "Tw" and ops:
            self.tw = _num(ops[0])
        elif op == '"' and len(ops) == 3:
            self.tw, self.tc = _num(ops[0]), _num(ops[1])
        elif op == "BT":
            self.in_text = True
        elif op == "ET":
            self.in_text = False

    def metrics(self) -> _FontMetrics | None:
        if self.font is None or self.fonts is None:
            return None
        if self.font not in self.cache:
            f = self.fonts.get(self.font)
            try:
                self.cache[self.font] = _FontMetrics(f) if _is_dict(f) else None
            except Exception:  # noqa: BLE001 - malformed font: the advance cannot be replayed
                self.cache[self.font] = None
        return self.cache[self.font]

    def skip(self, op: str, ops: list) -> list[pikepdf.ContentStreamInstruction]:
        """Replacement for a hidden text-showing operator: move the pen as far, paint nothing.

        Hidden text still advances the text position (PDF 32000 8.11.3.1), so visible text later in the
        same BT block must not shift. The advance is replayed as a glyph-less ``[n] TJ`` kerning offset.
        """
        if not self.in_text:
            return []
        out: list[pikepdf.ContentStreamInstruction] = []
        if op == "'":
            out.append(_ins("T*"))
        elif op == '"':
            out += [_ins("Tw", ops[0]), _ins("Tc", ops[1]), _ins("T*")]
        m = self.metrics()
        if m is None or self.size == 0:
            return out
        total = 0.0  # in thousandths of a text-space unit, as TJ numbers are
        parts = ops[0] if op == "TJ" and ops and isinstance(ops[0], Array) else ops[-1:] if ops else []
        for p in parts:
            if isinstance(p, String):
                total += m.advance(bytes(p), self.size, self.tc, self.tw) / self.size * 1000
            elif op == "TJ":
                total -= _num(p)
        if abs(total) > 1e-9:
            out.append(_ins("TJ", Array([round(-total, 4)])))
        return out


def _filter_instructions(
    instructions: list,
    actions: dict[str, Action],
    drop_xobjects: set[str],
    fonts: Any = None,
    inline: Callable[[Any], Action] | None = None,
) -> list:
    """Remove hidden marked-content sections and/or their BDC..EMC wrappers.

    Hidden sections keep their graphics-state operators (PDF 32000 8.11.3.1: hidden content still
    affects the state) but lose every painting operator; hidden text is replaced by a pen movement of
    the same length, so what remains renders exactly like the original with the layer switched off.
    ``actions`` maps ``/Properties`` names to what to do with the section; ``inline`` decides sections
    whose property list is written inline; ``drop_xobjects`` names XObjects whose ``Do`` must disappear.
    """
    out: list = []
    stack: list[Action] = []
    hidden = 0
    ts = _TextState(fonts)
    for ins in instructions:
        if isinstance(ins, pikepdf.ContentStreamInlineImage):
            if not hidden:
                out.append(ins)
            continue
        op = str(ins.operator)
        ops = list(ins.operands)
        if op in ("BDC", "BMC"):
            action: Action = "keep"
            if op == "BDC" and len(ops) == 2 and ops[0] == Name.OC:
                if isinstance(ops[1], Name):
                    action = actions.get(str(ops[1]), "keep")
                elif isinstance(ops[1], Dictionary) and inline is not None:
                    action = inline(ops[1])
            stack.append(action)
            if action == "hide":
                hidden += 1
                continue
            if action == "unwrap" or hidden:
                continue
            out.append(ins)
            continue
        if op == "EMC":
            action = stack.pop() if stack else "keep"
            if action == "hide":
                hidden -= 1
                continue
            if action == "unwrap" or hidden:
                continue
            out.append(ins)
            continue
        ts.feed(op, ops)  # before skip(): '"' sets Tw/Tc for its own string
        if hidden:
            if op in _PATH_PAINT:
                out.append(_ins("n"))
            elif op in ("Tj", "TJ", "'") or (op == '"' and len(ops) == 3):
                out.extend(ts.skip(op, ops))
            elif op not in _DROP_IN_HIDDEN:
                out.append(ins)
            continue
        if op == "Do" and ops and isinstance(ops[0], Name) and str(ops[0]) in drop_xobjects:
            continue
        out.append(ins)
    return out


class _Rewriter:
    """Applies a per-/OC decision to every page: content streams, XObjects, annotations and appearances."""

    def __init__(self, pdf: pikepdf.Pdf, decide: Callable[[Any], Action]) -> None:
        self.pdf = pdf
        self.decide = decide
        self.visited: set[tuple[int, int]] = set()
        self.removed_annots = 0
        self.rewritten_streams = 0
        self.dropped: set[tuple[int, int]] = set()  # objects unlinked from the page tree
        self.hidden_xobjects: set[tuple[int, int]] = set()
        # Resource dictionaries are often shared by many pages and forms, so entries are only removed
        # once every content stream that may use them has been rewritten.
        self.pending: list[tuple[pikepdf.Object, str]] = []

    @property
    def removed_xobjects(self) -> int:
        return len(self.hidden_xobjects)

    def run(self) -> None:
        for page in self.pdf.pages:
            self._container(page.obj, page.obj.get("/Resources"), is_page=True)
            self._annots(page.obj)
        for d, key in self.pending:
            if key in d:
                del d[key]
        # Anything still carrying /OC (XObjects reachable only through unusual paths).
        for obj in self.pdf.objects:
            if _is_dict(obj) and "/OC" in obj and obj.get("/Type") != Name.OCMD:
                if obj.is_indirect and obj.objgen in self.dropped:
                    continue  # already unlinked; removed on save
                action = self.decide(obj.OC)
                if action == "hide" and isinstance(obj, pikepdf.Stream):
                    self._blank_xobject(obj)
                if action != "keep":
                    del obj["/OC"]

    def _blank_xobject(self, xo: pikepdf.Stream) -> None:
        """Make an XObject that cannot be unlinked paint nothing (it stays referenced, but is invisible)."""
        if xo.get("/Subtype") == Name.Form:
            xo.write(b"")
        elif xo.get("/Subtype") == Name.Image:
            for key in ("/Filter", "/DecodeParms", "/Decode", "/Mask", "/SMask", "/ImageMask", "/Intent"):
                if key in xo:
                    del xo[key]
            xo.write(b"\x00\x00\x00")
            xo.Width, xo.Height, xo.BitsPerComponent, xo.ColorSpace = 1, 1, 8, Name.DeviceRGB
            alpha = self.pdf.make_stream(b"\x00")
            alpha.Type, alpha.Subtype = Name.XObject, Name.Image
            alpha.Width, alpha.Height, alpha.BitsPerComponent, alpha.ColorSpace = 1, 1, 8, Name.DeviceGray
            xo.SMask = alpha
        self.hidden_xobjects.add(xo.objgen if xo.is_indirect else (0, id(xo)))

    def _container(self, holder: pikepdf.Object, res: Any, is_page: bool) -> None:
        actions: dict[str, Action] = {}
        drop: set[str] = set()
        if _is_dict(res):
            props = res.get("/Properties")
            if _is_dict(props):
                for k, v in list(props.items()):
                    if _xref(v) is None and not _is_ocmd(v):
                        continue
                    a = self.decide(v)
                    if a != "keep":
                        actions[k] = a
                        self.pending.append((props, k))
            xobjs = res.get("/XObject")
            if _is_dict(xobjs):
                for k, xo in list(xobjs.items()):
                    if not _is_dict(xo):
                        continue
                    key = xo.objgen if xo.is_indirect else (0, id(xo))
                    if "/OC" in xo or key in self.hidden_xobjects:
                        a = "hide" if key in self.hidden_xobjects else self.decide(xo.OC)
                        if a == "hide":
                            drop.add(k)
                            self.hidden_xobjects.add(key)
                            if xo.is_indirect:
                                self.dropped.add(xo.objgen)
                            self.pending.append((xobjs, k))
                            continue
                        if a == "unwrap":
                            del xo["/OC"]
                    if xo.get("/Subtype") == Name.Form:
                        self._xobject(xo, res)
            # Tiling patterns and Type 3 glyphs are content streams too and may hold marked content.
            patterns = res.get("/Pattern")
            if _is_dict(patterns):
                for _k, pat in patterns.items():
                    if isinstance(pat, pikepdf.Stream) and int(_num(pat.get("/PatternType"), 0)) == 1:
                        self._xobject(pat, res)
            fonts = res.get("/Font")
            if _is_dict(fonts):
                for _k, font in fonts.items():
                    if _is_dict(font) and font.get("/Subtype") == Name.Type3 and _is_dict(font.get("/CharProcs")):
                        fres = font.get("/Resources")
                        for _g, proc in font.CharProcs.items():
                            if isinstance(proc, pikepdf.Stream):
                                self._xobject(proc, fres if _is_dict(fres) else res, own_resources=False)
        if actions or drop or self._has_inline_oc(holder):
            try:
                instructions = pikepdf.parse_content_stream(holder)
            except Exception as e:  # noqa: BLE001 - unparsable content: leave it untouched
                raise HTTPException(status_code=422, detail=f"Could not parse a content stream: {e}") from e
            fonts = res.get("/Font") if _is_dict(res) else None
            kept = _filter_instructions(instructions, actions, drop, fonts, self._inline_decide)
            data = pikepdf.unparse_content_stream(kept)
            if is_page:
                holder.Contents = self.pdf.make_stream(data)
            else:
                holder.write(data)
            self.rewritten_streams += 1

    def _inline_decide(self, props: Any) -> Action:
        return self.decide(props)

    @staticmethod
    def _has_inline_oc(holder: pikepdf.Object) -> bool:
        """Whether a content stream has ``/OC << ... >> BDC`` (an inline property list)."""
        try:
            raw = holder.read_bytes() if isinstance(holder, pikepdf.Stream) else b""
            if not raw and _is_dict(holder):
                c = holder.get("/Contents")
                parts = list(c) if isinstance(c, Array) else [c]
                raw = b"".join(p.read_bytes() for p in parts if isinstance(p, pikepdf.Stream))
        except Exception:  # noqa: BLE001
            return False
        return re.search(rb"/OC\s*<<", raw) is not None

    def _xobject(self, xo: pikepdf.Object, parent_res: Any, own_resources: bool = True) -> None:
        key = xo.objgen if xo.is_indirect else (0, id(xo))
        if key in self.visited:
            return
        self.visited.add(key)
        res = xo.get("/Resources") if own_resources else None
        self._container(xo, res if _is_dict(res) else parent_res, is_page=False)

    def _annots(self, page: pikepdf.Object) -> None:
        annots = page.get("/Annots")
        if not isinstance(annots, Array):
            return
        kept = []
        for a in annots:
            if _is_dict(a):
                action: Action = self.decide(a.OC) if "/OC" in a else "keep"
                if action == "keep" and any(
                    "/OC" in ap and self.decide(ap.OC) == "hide" for ap in _normal_appearances(a)
                ):
                    action = "hide"  # a hidden normal appearance makes the whole annotation invisible
                if action == "hide":
                    self._detach_widget(a)
                    self.dropped.update(o.objgen for o in [a, *_annot_appearances(a)] if o.is_indirect)
                    self.removed_annots += 1
                    continue
                if action == "unwrap" and "/OC" in a:
                    del a["/OC"]
                for ap in _annot_appearances(a):
                    if "/OC" in ap and self.decide(ap.OC) != "keep":
                        del ap["/OC"]
                    self._xobject(ap, None)
            kept.append(a)
        page.Annots = Array(kept)

    def _detach_widget(self, annot: pikepdf.Object) -> None:
        """A hidden form widget leaves with its annotation: drop it from /Parent /Kids and /AcroForm /Fields."""
        if annot.get("/Subtype") != Name.Widget:
            return
        x = _xref(annot)
        parent = annot.get("/Parent")
        if _is_dict(parent) and isinstance(parent.get("/Kids"), Array):
            parent.Kids = Array([k for k in parent.Kids if _xref(k) != x or x is None])
        acro = self.pdf.Root.get("/AcroForm")
        if _is_dict(acro) and isinstance(acro.get("/Fields"), Array):
            acro.Fields = Array([f for f in acro.Fields if _xref(f) != x or x is None])


# ---- visibility / rename / reorder / lock / create ----------------------------------------------


@router.post("/visibility", response_model=ToolResult)
def set_visibility(req: VisibilityRequest):
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        oc = _OC(pdf)
        states = oc.states()
        for ch in req.changes:
            ocg = oc.require(ch.xref)
            if req.apply_to in ("default", "all") and not ch.inherit:
                states[ch.xref] = ch.on
            state = "inherit" if ch.inherit else ("on" if ch.on else "off")
            if req.apply_to in ("print", "all"):
                oc.apply_usage(ocg, "Print", state)
            if req.apply_to in ("export", "all"):
                oc.apply_usage(ocg, "Export", state)
            if req.apply_to in ("view", "all"):
                oc.apply_usage(ocg, "View", state)
        if req.apply_to in ("default", "all"):
            oc.write_states(states)
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
        data = {
            "changed": [
                {"xref": c.xref, "name": oc.name(c.xref), "on": c.on, "inherit": c.inherit} for c in req.changes
            ],
            "apply_to": req.apply_to,
            "hidden_count": sum(1 for v in oc.states().values() if not v),
        }
    finally:
        pdf.close()
    return _result(out, n, xmap, data)


def _clear_usage(ocg: pikepdf.Object, category: str) -> None:
    usage = ocg.get("/Usage")
    if _is_dict(usage) and f"/{category}" in usage:
        del usage[f"/{category}"]


def _set_usage(ocg: pikepdf.Object, category: str, on: bool) -> None:
    """Set /Usage /<Print|View|Export> /<...>State on an OCG."""
    usage = ocg.get("/Usage")
    if not _is_dict(usage):
        usage = Dictionary()
        ocg.Usage = usage
    sub = usage.get(f"/{category}")
    if not _is_dict(sub):
        sub = Dictionary()
        usage[f"/{category}"] = sub
    sub[f"/{category}State"] = Name.ON if on else Name.OFF


@router.post("/rename", response_model=ToolResult)
def rename_layer(req: RenameRequest):
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Layer name must not be empty")
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        oc = _OC(pdf)
        ocg = oc.require(req.xref)
        old = oc.name(req.xref)
        ocg.Name = String(name)
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
    finally:
        pdf.close()
    return _result(out, n, xmap, {"xref": req.xref, "old_name": old, "name": name})


def _build_order(items: list[Any], oc: _OC, seen: set[int], depth: int = 0) -> Array:
    if depth > 32:
        raise HTTPException(status_code=400, detail="Layer order is nested too deeply")
    arr: list[Any] = []
    for i, item in enumerate(items):
        if isinstance(item, bool):
            raise HTTPException(status_code=400, detail="Layer order entries must be xrefs or lists")
        if isinstance(item, int):
            oc.require(item)
            if item in seen:
                raise HTTPException(status_code=400, detail=f"Layer {item} appears twice in the order")
            seen.add(item)
            arr.append(oc.ocgs[item])
        elif isinstance(item, str):
            if i != 0 or depth == 0:
                raise HTTPException(status_code=400, detail="A group label must be the first entry of a nested list")
            arr.append(String(item))
        elif isinstance(item, list):
            arr.append(_build_order(item, oc, seen, depth + 1))
        elif isinstance(item, dict) and ("children" in item or "xref" in item):
            children = item.get("children") or []
            if not isinstance(children, list):
                raise HTTPException(status_code=400, detail="Group children must be a list")
            xref = item.get("xref")
            if xref is not None:
                # A layer node: the OCG, followed by its children as an unlabelled array.
                if isinstance(xref, bool) or not isinstance(xref, int):
                    raise HTTPException(status_code=400, detail="Layer order entries must be xrefs or lists")
                oc.require(xref)
                if xref in seen:
                    raise HTTPException(status_code=400, detail=f"Layer {xref} appears twice in the order")
                seen.add(xref)
                arr.append(oc.ocgs[xref])
                sub = _build_order(children, oc, seen, depth + 1)
                if len(sub):
                    arr.append(sub)
                continue
            label = str(item.get("label") or item.get("name") or "").strip()[:255]
            sub = _build_order(children, oc, seen, depth + 1)
            if label:
                sub.insert(0, String(label))
            elif not len(sub):
                continue
            arr.append(sub)
        else:
            raise HTTPException(status_code=400, detail="Layer order entries must be xrefs, lists or groups")
    return Array(arr)


@router.post("/reorder", response_model=ToolResult)
def reorder_layers(req: ReorderRequest):
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        oc = _OC(pdf)
        seen: set[int] = set()
        order = _build_order(req.order, oc, seen)
        warnings = []
        missing = [x for x in oc.ocgs if x not in seen]
        for x in missing:
            order.append(oc.ocgs[x])
        if missing:
            warnings.append(f"{len(missing)} layer(s) not in the requested order were appended at the end")
        oc.d.Order = order
        tree = oc.order_tree()
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
    finally:
        pdf.close()
    return _result(out, n, xmap, {"order": tree}, warnings)


@router.post("/lock", response_model=ToolResult)
def lock_layer(req: LockRequest):
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        oc = _OC(pdf)
        oc.require(req.xref)
        oc.set_locked(req.xref, req.locked)
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
        data = {"xref": req.xref, "name": oc.name(req.xref), "locked": req.locked, "locked_layers": sorted(oc.locked())}
    finally:
        pdf.close()
    return _result(out, n, xmap, data)


def _tree_items(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The order tree as /reorder input (layer nodes by xref, groups by label)."""
    out: list[dict[str, Any]] = []
    for n in nodes:
        if n["xref"] is not None:
            out.append({"xref": n["xref"], "children": _tree_items(n["children"])})
        else:
            out.append({"label": n["name"] or "Group", "children": _tree_items(n["children"])})
    return out


def _detach(nodes: list[dict[str, Any]], wanted: set[int], found: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove the layer nodes in ``wanted`` (with their subtrees) from the tree, collecting them."""
    kept = []
    for n in nodes:
        if n.get("xref") is not None and n["xref"] in wanted:
            found[n["xref"]] = n
            continue
        kept.append({**n, "children": _detach(n["children"], wanted, found)})
    return kept


def _holder(nodes: list[dict[str, Any]], pred: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]] | None:
    """The children list holding the first node that matches ``pred``."""
    for n in nodes:
        if pred(n):
            return nodes
        hit = _holder(n["children"], pred)
        if hit is not None:
            return hit
    return None


def _find_node(nodes: list[dict[str, Any]], xref: int) -> dict[str, Any] | None:
    for n in nodes:
        if n.get("xref") == xref:
            return n
        hit = _find_node(n["children"], xref)
        if hit is not None:
            return hit
    return None


@router.post("/group", response_model=ToolResult)
def create_group(req: GroupRequest):
    """Add a labelled group to /Order, moving the given layers into it (in the order given).

    The group goes under ``parent`` when given, otherwise where its first child was (or at the end).
    """
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Group name must not be empty")
    if len(set(req.children)) != len(req.children):
        raise HTTPException(status_code=400, detail="A layer appears twice in the group")
    if req.parent is not None and req.parent in req.children:
        raise HTTPException(status_code=400, detail="A layer cannot contain its own group")
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        oc = _OC(pdf)
        for x in req.children:
            oc.require(x)
        if req.parent is not None:
            oc.require(req.parent)
        tree = _tree_items(oc.order_tree())
        for x in oc.ocgs:  # layers missing from /Order still get a place
            if _find_node(tree, x) is None:
                tree.append({"xref": x, "children": []})
        slot: dict[str, Any] = {"label": name, "children": [], "_slot": True}
        holder, idx = tree, len(tree)
        if req.children and req.parent is None:
            first = req.children[0]
            h = _holder(tree, lambda n: n.get("xref") == first)
            if h is not None:
                holder, idx = h, next(i for i, n in enumerate(h) if n.get("xref") == first)
        holder.insert(idx, slot)
        found: dict[int, dict[str, Any]] = {}
        tree = _detach(tree, set(req.children), found)
        new_group = {"label": name, "children": [found[x] for x in req.children if x in found]}
        target = _holder(tree, lambda n: bool(n.get("_slot")))
        assert target is not None
        i = next(i for i, n in enumerate(target) if n.get("_slot"))
        if req.parent is None:
            target[i] = new_group
        else:
            del target[i]
            parent = _find_node(tree, req.parent)
            if parent is None:
                raise HTTPException(status_code=400, detail="The parent layer is inside the new group")
            parent["children"].append(new_group)
        oc.d.Order = _build_order(tree, oc, set())
        order = oc.order_tree()
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
    finally:
        pdf.close()
    return _result(out, n, xmap, {"name": name, "children": req.children, "parent": req.parent, "order": order})


@router.post("/properties", response_model=ToolResult)
def set_properties(req: PropertiesRequest):
    """Name, intent, default state and the View / Print / Export usage of one layer, in one save."""
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        oc = _OC(pdf)
        ocg = oc.require(req.xref)
        if req.name is not None:
            name = req.name.strip()
            if not name:
                raise HTTPException(status_code=400, detail="Layer name must not be empty")
            ocg.Name = String(name)
        if req.intent is not None:
            oc.set_intent(req.xref, req.intent)
        if req.on is not None:
            states = oc.states()
            states[req.xref] = req.on
            oc.write_states(states)
        for category, state in (("View", req.view), ("Print", req.print), ("Export", req.export)):
            if state is not None:
                oc.apply_usage(ocg, category, state)
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
    finally:
        pdf.close()
    # Describe the layer as it is in the saved file: saving can renumber objects, and every field
    # (xref, parents, children) must use the new file's numbering.
    new_xref = xmap.get(req.xref, req.xref)
    with pikepdf.open(out.fs_path, password=req.password or "") as saved:
        layer = next((e for e in _layers_data(saved, out)["layers"] if e["xref"] == new_xref), None)
    res = _result(out, n, xmap, {})
    res.data["layer"] = layer
    return res


@router.post("/create", response_model=ToolResult)
def create_layer(req: CreateRequest):
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Layer name must not be empty")
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        oc = _OC(pdf, create=True)
        xref = oc.add(name, req.on, req.intent)
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
        data = {"xref": xref, "name": name, "on": req.on, "layer_count": len(oc.ocgs)}
    finally:
        pdf.close()
    return _result(out, n, xmap, data)


# ---- delete / merge / flatten -----------------------------------------------------------------------


def _ocmds(pdf: pikepdf.Pdf) -> list[pikepdf.Object]:
    ocp_x = _xref(pdf.Root.get("/OCProperties"))
    return [o for o in pdf.objects if _is_ocmd(o) and _xref(o) != ocp_x]


def _replace_in_array(arr: Array, mapping: dict[int, pikepdf.Object | None]) -> Array:
    """Rewrite an array of OCG refs (possibly nested, as in /VE): remap or drop the given xrefs."""
    out: list[Any] = []
    seen: set[int] = set()
    for item in arr:
        if isinstance(item, Array):
            out.append(_replace_in_array(item, mapping))
            continue
        x = _xref(item)
        if x in mapping:
            repl = mapping[x]
            if repl is None:
                continue
            rx = _xref(repl)
            if rx in seen:
                continue
            seen.add(rx)  # type: ignore[arg-type]
            out.append(repl)
        else:
            if x is not None:
                if x in seen:
                    continue
                seen.add(x)
            out.append(item)
    return Array(out)


def _collect_refs(arr: Any, wanted: set[int]) -> set[int]:
    found: set[int] = set()
    if isinstance(arr, Array):
        for item in arr:
            found |= _collect_refs(item, wanted)
    elif _xref(arr) in wanted:
        found.add(_xref(arr))  # type: ignore[arg-type]
    return found


def _retarget_ocmds(pdf: pikepdf.Pdf, mapping: dict[int, pikepdf.Object | None]) -> None:
    for ocmd in _ocmds(pdf):
        ocgs = ocmd.get("/OCGs")
        if isinstance(ocgs, Array):
            ocmd.OCGs = _replace_in_array(ocgs, mapping)
        elif ocgs is not None and _xref(ocgs) in mapping:
            repl = mapping[_xref(ocgs)]  # type: ignore[index]
            if repl is None:
                del ocmd["/OCGs"]
            else:
                ocmd.OCGs = repl
        ve = ocmd.get("/VE")
        if isinstance(ve, Array):
            refs = _collect_refs(ve, set(mapping))
            if refs:
                if any(mapping[r] is None for r in refs):
                    del ocmd["/VE"]  # an expression over a deleted group cannot be kept; fall back to /OCGs
                else:
                    ocmd.VE = _replace_in_array(ve, mapping)


def _retarget_properties(pdf: pikepdf.Pdf, mapping: dict[int, pikepdf.Object]) -> None:
    """Point every /Properties entry and /OC key at the merge target instead of a source OCG."""
    visited: set[tuple[int, int]] = set()

    def fix_props(res: Any) -> None:
        if not _is_dict(res):
            return
        props = res.get("/Properties")
        if _is_dict(props):
            for k, v in list(props.items()):
                if _xref(v) in mapping:
                    props[k] = mapping[_xref(v)]  # type: ignore[index]
        xobjs = res.get("/XObject")
        if _is_dict(xobjs):
            for _k, xo in xobjs.items():
                if _is_dict(xo) and xo.get("/Subtype") == Name.Form:
                    key = xo.objgen if xo.is_indirect else (0, id(xo))
                    if key not in visited:
                        visited.add(key)
                        fix_props(xo.get("/Resources"))

    for page in pdf.pages:
        fix_props(page.obj.get("/Resources"))
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for a in annots:
                for ap in _annot_appearances(a):
                    fix_props(ap.get("/Resources"))
    for obj in pdf.objects:
        if _is_dict(obj) and "/OC" in obj and _xref(obj.OC) in mapping:
            obj.OC = mapping[_xref(obj.OC)]  # type: ignore[index]


@router.post("/delete", response_model=ToolResult)
def delete_layer(req: DeleteRequest):
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        oc = _OC(pdf)
        oc.require(req.xref)
        name = oc.name(req.xref)
        target = req.xref
        action: Action = "hide" if req.remove_content else "unwrap"

        def decide(obj: Any) -> Action:
            refs = _oc_ocgs(obj, oc.ocgs)
            return action if refs == {target} else "keep"

        rw = _Rewriter(pdf, decide)
        rw.run()
        _retarget_ocmds(pdf, {target: None})
        oc.remove([target])
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
        data = {
            "input_xref": target,  # removed: numbered as in the input file
            "name": name,
            "remove_content": req.remove_content,
            "removed_annotations": rw.removed_annots,
            "removed_xobjects": rw.removed_xobjects,
            "rewritten_streams": rw.rewritten_streams,
            "layer_count": len(oc.ocgs),
        }
    finally:
        pdf.close()
    return _result(out, n, xmap, data)


@router.post("/merge", response_model=ToolResult)
def merge_layers(req: MergeRequest):
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        oc = _OC(pdf)
        target = oc.require(req.target_xref)
        sources = [x for x in dict.fromkeys(req.source_xrefs) if x != req.target_xref]
        if not sources:
            raise HTTPException(status_code=400, detail="Choose at least one source layer other than the target")
        for x in sources:
            oc.require(x)
        names = [oc.name(x) for x in sources]
        mapping = {x: target for x in sources}
        _retarget_properties(pdf, mapping)
        _retarget_ocmds(pdf, mapping)  # type: ignore[arg-type]
        oc.remove(sources)
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
        data = {
            "target": {"xref": req.target_xref, "name": oc.name(req.target_xref)},
            "merged": [{"input_xref": x, "name": nm} for x, nm in zip(sources, names, strict=True)],
            "layer_count": len(oc.ocgs),
        }
    finally:
        pdf.close()
    return _result(out, n, xmap, data)


def _flatten(pdf: pikepdf.Pdf, mode: str) -> dict[str, Any]:
    oc = _OC(pdf)
    states = oc.states()
    hidden = sorted(x for x, v in states.items() if not v)
    if mode == "visible-only":

        def decide(obj: Any) -> Action:
            return "unwrap" if _oc_visible(obj, states) else "hide"

    else:

        def decide(obj: Any) -> Action:
            return "unwrap"

    rw = _Rewriter(pdf, decide)
    rw.run()
    # Remove the layer machinery itself. OCMDs become unreferenced and are dropped on save.
    del pdf.Root["/OCProperties"]
    return {
        "mode": mode,
        "layers_removed": len(oc.ocgs),
        "hidden_layers": [{"input_xref": x, "name": oc.name(x)} for x in hidden] if mode == "visible-only" else [],
        "removed_annotations": rw.removed_annots,
        "removed_xobjects": rw.removed_xobjects,
        "rewritten_streams": rw.rewritten_streams,
    }


@router.post("/flatten", response_model=ToolResult)
def flatten_layers(req: FlattenRequest):
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        data = _flatten(pdf, req.mode)
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-flattened"))
    finally:
        pdf.close()
    return _result(out, n, xmap, data)


# ---- move page content into a layer ------------------------------------------------------------------


def _has_content(page: pikepdf.Page) -> bool:
    c = page.obj.get("/Contents")
    parts = list(c) if isinstance(c, Array) else [c] if c is not None else []
    try:
        return any(isinstance(p, pikepdf.Stream) and p.read_bytes().strip() for p in parts)
    except pikepdf.PdfError:
        return True  # undecodable but present: wrap it anyway


@router.post("/move-page-content", response_model=ToolResult)
def move_page_content(req: MovePageContentRequest):
    """Wrap each selected page's content in ``/OC /name BDC ... EMC`` so legacy content becomes a layer.

    The original streams are kept byte for byte: the wrapper is two extra streams prepended and appended
    to the page's ``/Contents`` array, plus one ``/Properties`` resource entry pointing at the OCG.
    """
    pdf, sf = _open_pike(req.file_id, req.password)
    try:
        idx = _pages(req.pages, len(pdf.pages))
        idx = [i for i in idx if _has_content(pdf.pages[i])]
        if not idx:
            raise HTTPException(status_code=400, detail="The selected pages have no content to move into a layer")
        oc = _OC(pdf, create=True)
        if req.layer_xref is not None:
            xref = req.layer_xref
            oc.require(xref)
        else:
            xref = oc.add((req.layer_name or "Page content").strip() or "Page content", req.on)
        ocg = oc.ocgs[xref]
        touched = 0
        for i in idx:
            page = pdf.pages[i]
            name = page.add_resource(ocg, Name.Properties, prefix="FolioOC")
            page.contents_add(pdf.make_stream(f"/OC {name} BDC\n".encode()), prepend=True)
            page.contents_add(pdf.make_stream(b"\nEMC\n"))
            touched += 1
        out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
        data = {"xref": xref, "name": oc.name(xref), "pages_wrapped": touched, "page_count": n}
    finally:
        pdf.close()
    return _result(out, n, xmap, data)


# ---- import as layer (PyMuPDF) ----------------------------------------------------------------------


def _is_pdf(path: Path) -> bool:
    with path.open("rb") as f:
        return b"%PDF" in f.read(1024)


def _placement(
    target: pymupdf.Page, src_rect: pymupdf.Rect, position: str | Position, fallback: Position
) -> pymupdf.Rect:
    """Where the art goes, in unrotated page space (what show_pdf_page / insert_image expect).

    Positions are given as the user sees the page (``page.rect``, rotation applied); the derotation
    matrix maps them back onto the MediaBox/CropBox space, so "fit" and custom placements land on the
    visible page even when it carries /Rotate.
    """
    if position == "fit":
        visible = target.rect
    else:
        pos = position if isinstance(position, Position) else fallback
        w, h = src_rect.width * pos.scale, src_rect.height * pos.scale
        visible = pymupdf.Rect(pos.x, pos.y, pos.x + w, pos.y + h)
        if not visible.intersects(target.rect):
            raise HTTPException(status_code=400, detail="The placement lies entirely outside the target page")
    return visible * target.derotation_matrix


def _import_layer(req: ImportRequest) -> ToolResult:
    doc = open_pdf(req.file_id, req.password)
    src_sf = store.get(req.source_file_id)
    src_is_pdf = _is_pdf(src_sf.fs_path)
    src: pymupdf.Document | None = None
    warnings: list[str] = []
    src_layers: dict[int, dict[str, Any]] = {}
    child_layers: list[dict[str, Any]] = []
    try:
        if src_is_pdf:
            src = open_pdf(req.source_file_id, req.source_password)
            src_idx = _pages(req.source_pages, src.page_count)
            src_rects = [src[i].rect for i in src_idx]
            src_layers = src.get_ocgs()
            if src_layers and not req.preserve_source_layers:
                warnings.append(
                    "The imported PDF has its own layers; they are not carried over individually, "
                    "so all of its content now toggles with the new layer"
                )
        else:
            ext = src_sf.fs_path.suffix.lower()
            if ext not in IMAGE_EXTS and not src_sf.content_type.startswith("image/"):
                raise HTTPException(status_code=400, detail=f"{src_sf.name} is not a PDF or image")
            try:
                img = pymupdf.open(src_sf.fs_path)
                src_rects = [img[0].rect]
                img.close()
            except Exception as e:  # noqa: BLE001
                raise HTTPException(status_code=400, detail=f"Could not read image {src_sf.name}: {e}") from e
            src_idx = [0]

        if req.layer_xref is not None:
            if req.layer_xref not in doc.get_ocgs():
                raise HTTPException(status_code=404, detail=f"No layer with xref {req.layer_xref}")
            xref = req.layer_xref
            layer_name = doc.get_ocgs()[xref]["name"]
        else:
            layer_name = (req.layer_name or Path(src_sf.name).stem).strip() or Path(src_sf.name).stem
            xref = doc.add_ocg(layer_name, on=1 if req.on else 0)

        fallback = Position(x=req.x, y=req.y, scale=req.scale)
        append = (req.target_pages or "append").strip().lower() == "append"
        if append:
            targets: list[int] = []
            for r in src_rects:
                page = doc.new_page(width=r.width, height=r.height)
                targets.append(page.number)
            pairs = list(zip(src_idx, targets, strict=True))
        else:
            tgt_idx = _pages(req.target_pages, doc.page_count)
            pairs = [(src_idx[k % len(src_idx)], t) for k, t in enumerate(tgt_idx)]

        placed = []
        for s, t in pairs:
            page = doc[t]
            rect = _placement(page, src_rects[src_idx.index(s)], req.position, fallback)
            if rect.is_empty or rect.is_infinite:
                raise HTTPException(status_code=400, detail="Placement rectangle is empty")
            # rotate=page.rotation turns the art against the page's /Rotate, so it appears upright.
            if src_is_pdf and src is not None:
                page.show_pdf_page(rect, src, s, oc=xref, rotate=page.rotation)
            else:
                page.insert_image(
                    rect, filename=str(src_sf.fs_path), oc=xref, keep_proportion=True, rotate=page.rotation
                )
            placed.append({"source_page": s + 1, "target_page": t + 1})
        before = _fitz_ocg_list(doc)
        out_name = with_suffix(store.get(req.file_id).name, "-layers")
        n = doc.page_count
        if req.preserve_source_layers and src_layers:
            sf, xmap, child_layers = _register_source_layers(
                doc, before, xref, [t for _s, t in pairs], src_layers, out_name
            )
        else:
            sf = save_doc(doc, out_name)
            xmap = _xref_map(before, sf.fs_path)
    finally:
        if src is not None:
            src.close()
        doc.close()
    data = {
        "xref": xref,
        "name": layer_name,
        "on": req.on,
        "source": src_sf.name,
        "appended": append,
        "placed": placed,
        "page_count": n,
        "child_layers": child_layers,
    }
    return _result(sf, n, xmap, data, warnings)


def _register_source_layers(
    doc: pymupdf.Document,
    before: list[int],
    parent_xref: int,
    target_pages: list[int],
    src_layers: dict[int, dict[str, Any]],
    out_name: str,
) -> tuple[StoredFile, dict[int, int], list[dict[str, Any]]]:
    """Turn the source's OCGs (grafted along with its pages, but unregistered) into child layers.

    ``show_pdf_page`` copies the source page's /Properties, so its OCG dictionaries arrive in the
    target but are not listed in /OCProperties: viewers then treat them as always on. Registering them
    under the new layer keeps both levels working (the form XObject carries the parent's /OC, the
    marked content inside it the child's). Child names already used keep the source's default state.
    """
    data = doc.tobytes(garbage=3, deflate=True)
    pdf = pikepdf.open(io.BytesIO(data))
    try:
        after = _pike_ocg_list(pdf)
        first = dict(zip(before, after, strict=True)) if len(before) == len(after) else {}
        oc = _OC(pdf)
        parent = oc.ocgs.get(first.get(parent_xref, -1))
        found: list[pikepdf.Object] = []
        seen: set[int] = set(oc.ocgs)
        visited: set[tuple[int, int]] = set()

        def hit(obj: Any) -> None:
            for cand in [obj, *(list(obj.OCGs) if _is_ocmd(obj) and isinstance(obj.get("/OCGs"), Array) else [])]:
                if _is_ocg(cand):
                    x = _xref(cand)
                    if x is not None and x not in seen:
                        seen.add(x)
                        found.append(cand)

        for t in sorted(set(target_pages)):
            _walk_resources(pdf.pages[t].obj.get("/Resources"), visited, hit)
        default_on = {str(v.get("name")): bool(v.get("on")) for v in src_layers.values()}
        states = oc.states()
        children = []
        for ocg in found:
            x = _xref(ocg)
            assert x is not None
            oc.ocp.OCGs.append(ocg)
            oc.ocgs[x] = ocg
            states[x] = default_on.get(str(ocg.get("/Name") or ""), True)
            children.append({"layer_id": x, "name": oc.name(x), "on": states[x]})
        oc.write_states(states)
        if parent is not None and found:
            oc.insert_children(parent, found)
        fid, path = store.output_path(out_name)
        pre = _pike_ocg_list(pdf)
        pdf.save(path, compress_streams=True)
        second = _xref_map(pre, path)
    finally:
        pdf.close()
    sf = store.register_output(fid, path, "application/pdf")
    xmap = {b: second.get(a, a) for b, a in first.items()}
    for c in children:
        c["layer_id"] = second.get(c["layer_id"], c["layer_id"])
    return sf, xmap, children


@router.post("/import", response_model=ToolResult)
def import_as_layer(req: ImportRequest):
    """Place pages of another PDF (or an image) on the target pages as content of a layer.

    ``page.show_pdf_page(..., oc=xref)`` embeds the source page as a form XObject carrying ``/OC``, and
    ``insert_image(..., oc=xref)`` does the same for images, so the imported artwork toggles with the layer.
    """
    return _import_layer(req)


# ---- generic tool-page entry point ---------------------------------------------------------------------


@router.post("/run", response_model=ToolResult)
def run(req: RunRequest):
    if req.action == "list":
        pdf, sf = _open_pike(req.file_id, req.password)
        try:
            data = _layers_data(pdf, sf)
        finally:
            pdf.close()
        return ToolResult(outputs=[], data=data)
    if req.action in ("show-all", "hide-all"):
        on = req.action == "show-all"
        pdf, sf = _open_pike(req.file_id, req.password)
        try:
            oc = _OC(pdf)
            if not oc.ocgs:
                raise HTTPException(status_code=400, detail="This PDF has no layers")
            oc.write_states({x: on for x in oc.ocgs})
            out, n, xmap = _save_pike(pdf, with_suffix(sf.name, "-layers"))
            data = {"action": req.action, "layers": [{"xref": x, "name": oc.name(x), "on": on} for x in oc.ocgs]}
        finally:
            pdf.close()
        return _result(out, n, xmap, data)
    if req.action in ("flatten-visible", "flatten-all"):
        mode = "visible-only" if req.action == "flatten-visible" else "all"
        return flatten_layers(FlattenRequest(file_id=req.file_id, password=req.password, mode=mode))
    if not req.source_file_id:
        raise HTTPException(status_code=400, detail="Choose a PDF or image to import as a layer")
    return _import_layer(
        ImportRequest(
            file_id=req.file_id,
            password=req.password,
            source_file_id=req.source_file_id,
            source_password=req.source_password,
            source_pages=req.source_pages,
            target_pages=req.target_pages,
            layer_name=req.layer_name,
            layer_xref=req.layer_xref,
            on=req.on,
            position=req.position,
            x=req.x,
            y=req.y,
            scale=req.scale,
            preserve_source_layers=req.preserve_source_layers,
        )
    )
