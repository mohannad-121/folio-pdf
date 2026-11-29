"""Advanced form tools (Acrobat "Prepare Form" extras), mounted at ``/api/forms-pro``.

Builds on :mod:`app.tools.forms` (which owns the basic field kinds, fill, JSON export) and adds:

* push buttons with submit / reset / JavaScript / go-to / URI / import-image actions, image
  buttons and barcode fields (QR, PDF417, DataMatrix) whose appearance is rendered from the
  current field values;
* Acrobat ``AF*`` format / keystroke scripts (number, percent, date, time, zip, phone, SSN,
  arbitrary masks), text-field flags, MaxLen, default values and alignment;
* predefined calculations (``AFSimple_Calculate``), simplified field notation, custom scripts,
  the document calculation order (``/AcroForm /CO``) and range validation;
* tab order (``/Tabs`` or an explicit ``/Annots`` order), align / distribute / resize, duplicate
  and bulk appearance changes;
* auto-detection of fillable areas in flat PDFs (label + underscores, drawn lines and boxes);
* FDF / XFDF / XML / CSV / JSON / tab-delimited text import-export and merging many filled forms
  into one table;
* "Enable Reader saving": strip stale usage rights (``/Perms /UR3``) and build missing appearances.

PDF mechanics worth knowing: PyMuPDF creates a separate *field* dictionary (``/T``, ``/FT``,
``/Ff`` ...) with the widget annotation as its ``/Kids`` entry. Field-level keys are written to
that dictionary; ``/AA`` scripts are written to both the widget annotation (where MuPDF and
pdf.js look first) and the field dictionary (where the spec puts form-field triggers).
"""

from __future__ import annotations

import csv
import datetime as _dt
import io
import json
import re
import xml.etree.ElementTree as ET
import zlib
from typing import Any, Literal

import pymupdf
from fastapi import APIRouter, HTTPException
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from ..pdfutil import file_out, open_pdf, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import StoredFile, store
from .edit import R, disp_list, from_page_space, get_page, hex_to_rgb, to_page_space
from .forms import (
    FLAG_READONLY,
    FLAG_REQUIRED,
    AddFieldsRequest,
    NewField,
    _pdf_string,
    build_csv,
    build_xfdf,
    collect_values,
    parse_form_data,
)
from .forms import add_fields as _basic_add_fields

router = APIRouter(prefix="/api/forms-pro", tags=["forms-pro"])

# ---- plan gating (merged into app.plans at import time) ----------------------------------

TOOL_TIERS: dict[str, str] = {
    "form-buttons": "pro",
    "barcode-field": "pro",
    "regenerate-barcodes": "pro",
    "field-formats": "pro",
    "form-calculations": "pro",
    "form-tab-order": "pro",
    "form-arrange": "pro",
    "form-duplicate-field": "pro",
    "form-field-appearance": "pro",
    "auto-detect-preview": "pro",
    "auto-detect-fields": "pro",
    "export-form-data-pro": "pro",
    "import-form-data-pro": "pro",
    "form-responses": "pro",
    "reader-enable": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "form-buttons": "Form buttons and actions",
    "barcode-field": "Barcode fields",
    "regenerate-barcodes": "Regenerate barcode fields",
    "field-formats": "Field formats and masks",
    "form-calculations": "Field calculations and validation",
    "form-tab-order": "Form tab order",
    "form-arrange": "Align and distribute fields",
    "form-duplicate-field": "Duplicate form fields",
    "form-field-appearance": "Field appearance",
    "auto-detect-preview": "Field auto-detection preview",
    "auto-detect-fields": "Field auto-detection",
    "export-form-data-pro": "Form data export (FDF/XFDF/XML)",
    "import-form-data-pro": "Form data import (FDF/XFDF/XML)",
    "form-responses": "Form response merging",
    "reader-enable": "Enable saving in Reader",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/forms-pro/add-fields"): "form-buttons",
    ("POST", "/api/forms-pro/barcodes/regenerate"): "regenerate-barcodes",
    ("POST", "/api/forms-pro/format"): "field-formats",
    ("POST", "/api/forms-pro/calculate"): "form-calculations",
    ("POST", "/api/forms-pro/calculation-order"): "form-calculations",
    ("POST", "/api/forms-pro/tab-order"): "form-tab-order",
    ("POST", "/api/forms-pro/arrange"): "form-arrange",
    ("POST", "/api/forms-pro/duplicate"): "form-duplicate-field",
    ("POST", "/api/forms-pro/appearance"): "form-field-appearance",
    ("POST", "/api/forms-pro/detect"): "auto-detect-preview",
    ("POST", "/api/forms-pro/detect/apply"): "auto-detect-fields",
    ("POST", "/api/forms-pro/export"): "export-form-data-pro",
    ("POST", "/api/forms-pro/import"): "import-form-data-pro",
    ("POST", "/api/forms-pro/responses/merge"): "form-responses",
    ("POST", "/api/forms-pro/reader-enable"): "reader-enable",
}
MULTI_INPUT_TOOLS: set[str] = {"form-responses"}
NON_TASK_TOOLS: set[str] = {"auto-detect-preview"}
FEATURES: dict[str, list[str]] = {
    "pro": [
        "Advanced forms: buttons, barcode fields, formats and masks, calculations, tab order, "
        "auto-detected fields and FDF/XFDF data merging",
    ],
}

# ---- constants -----------------------------------------------------------------------------

# Field flags (PDF 32000-1 tables 221 / 226 / 228 / 230).
FF_PUSHBUTTON = 1 << 16
FF_MULTILINE = 1 << 12
FF_PASSWORD = 1 << 13
FF_FILESELECT = 1 << 20
FF_DONOTSPELLCHECK = 1 << 22
FF_DONOTSCROLL = 1 << 23
FF_COMB = 1 << 24
FF_RICHTEXT = 1 << 25
FF_MULTISELECT = 1 << 21

# SubmitForm flags (table 236).
SUBMIT_HTML = 1 << 2
SUBMIT_XFDF = 1 << 5
SUBMIT_PDF = 1 << 8

BARCODE_KEY = "FolioBarcode"
BARCODE_DOC_JS = (
    "// AM PDF Editor: this form contains barcode fields whose image encodes other field values.\n"
    "// Viewers cannot re-render them while typing; run AM PDF Editor's 'Regenerate barcodes' tool\n"
    "// on the filled form to refresh them before printing or submitting.\n"
    "if (typeof console !== 'undefined' && console.println) "
    "console.println('AM PDF Editor: barcode fields need regeneration after filling.');\n"
)

Symbology = Literal["qr", "pdf417", "datamatrix"]
BarcodeFormat = Literal["tab-delimited", "xml", "json"]


# ---- low-level PDF helpers -------------------------------------------------------------------


def _ref_xref(tok: str) -> int | None:
    """``"12 0 R"`` -> ``12``."""
    m = re.match(r"\s*(\d+)\s+\d+\s+R", tok or "")
    return int(m.group(1)) if m else None


def _array_refs(tok: str) -> list[int]:
    return [int(m) for m in re.findall(r"(\d+)\s+\d+\s+R", tok or "")]


def _field_xref(doc: pymupdf.Document, widget_xref: int) -> int:
    """The dictionary that carries the field's ``/T`` (the widget itself when merged, else its parent)."""
    xref = widget_xref
    for _ in range(32):
        if doc.xref_get_key(xref, "T")[0] != "null":
            return xref
        parent = _ref_xref(doc.xref_get_key(xref, "Parent")[1])
        if parent is None:
            break
        xref = parent
    return widget_xref


def _get_int(doc: pymupdf.Document, xref: int, key: str, default: int = 0) -> int:
    t, v = doc.xref_get_key(xref, key)
    try:
        return int(float(v)) if t in ("int", "float") else default
    except ValueError:
        return default


def _inherited(doc: pymupdf.Document, xref: int, key: str) -> tuple[str, str]:
    """Look ``key`` up through the ``/Parent`` chain (field attributes are inheritable)."""
    for _ in range(32):
        t, v = doc.xref_get_key(xref, key)
        if t != "null":
            return t, v
        parent = _ref_xref(doc.xref_get_key(xref, "Parent")[1])
        if parent is None:
            break
        xref = parent
    return "null", "null"


def _js_action(script: str) -> str:
    return f"<< /S /JavaScript /JS {_pdf_string(script)} >>"


def _set_aa(doc: pymupdf.Document, widget_xref: int, trigger: str, script: str | None) -> None:
    """Write (or clear) one ``/AA`` trigger (``F``, ``K``, ``V``, ``C``) on the widget and its field dict."""
    targets = {widget_xref, _field_xref(doc, widget_xref)}
    for xref in targets:
        if script is None:
            if doc.xref_get_key(xref, f"AA/{trigger}")[0] != "null":
                doc.xref_set_key(xref, f"AA/{trigger}", "null")
        else:
            doc.xref_set_key(xref, f"AA/{trigger}", _js_action(script))


def _set_flags(doc: pymupdf.Document, widget_xref: int, set_bits: int = 0, clear_bits: int = 0) -> int:
    fx = _field_xref(doc, widget_xref)
    t, v = _inherited(doc, widget_xref, "Ff")
    flags = int(v) if t == "int" else 0
    flags = (flags | set_bits) & ~clear_bits
    doc.xref_set_key(fx, "Ff", str(flags))
    return flags


def _acroform_path(doc: pymupdf.Document) -> tuple[int, str]:
    """``(xref, key_prefix)`` to address AcroForm entries: ``(acro_xref, "")`` or ``(catalog, "AcroForm/")``."""
    cat = doc.pdf_catalog()
    t, v = doc.xref_get_key(cat, "AcroForm")
    if t == "xref":
        return int(v.split()[0]), ""
    if t == "null":
        raise HTTPException(status_code=400, detail="This PDF has no interactive form (AcroForm)")
    return cat, "AcroForm/"


def _widget_map(doc: pymupdf.Document) -> dict[str, list[pymupdf.Widget]]:
    """Field name -> widgets, each pinned to its page (PyMuPDF only keeps a weak reference)."""
    out: dict[str, list[pymupdf.Widget]] = {}
    for page in doc:
        for w in page.widgets():
            w._folio_page = page
            w._folio_pno = page.number + 1
            out.setdefault(w.field_name, []).append(w)
    return out


def _require(wmap: dict[str, list[pymupdf.Widget]], name: str) -> list[pymupdf.Widget]:
    ws = wmap.get(name)
    if not ws:
        raise HTTPException(status_code=404, detail=f"Field not found: {name}")
    return ws


def _rgb_array(hex_color: str | None) -> str | None:
    rgb = hex_to_rgb(hex_color)
    return None if rgb is None else "[" + " ".join(f"{c:.4g}" for c in rgb) + "]"


def _parse_rect(v: Any) -> tuple[float, float, float, float]:
    if isinstance(v, str):
        parts = [p for p in re.split(r"[,\s]+", v.strip()) if p]
        if len(parts) != 4:
            raise ValueError('rect must be "x0,y0,x1,y1"')
        v = parts
    try:
        nums = tuple(float(x) for x in v)
    except (TypeError, ValueError) as e:
        raise ValueError("rect must contain four numbers") from e
    if len(nums) != 4:
        raise ValueError("rect must contain four numbers")
    return nums  # type: ignore[return-value]


def _parse_names(v: Any) -> list[str] | str:
    if v is None:
        return "all"
    if isinstance(v, str):
        if v.strip().lower() in ("", "all", "*"):
            return "all"
        return [p.strip() for p in re.split(r"[,\r\n]+", v) if p.strip()]
    return [str(x) for x in v]


def _tristate(v: Any) -> Any:
    """Selects post ``keep`` / ``yes`` / ``no`` (``keep`` = leave unchanged); JSON clients send booleans."""
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("", "keep"):
            return None
        if low in ("yes", "true", "on", "1"):
            return True
        if low in ("no", "false", "off", "0"):
            return False
    return v


def _pdf_date_to_iso(s: str | None) -> str | None:
    """``D:20240501120000+02'00'`` -> ``2024-05-01T12:00:00+02:00``."""
    if not s:
        return None
    m = re.match(r"D?:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([Zz+\-])?(\d{2})?'?(\d{2})?", s.strip())
    if not m:
        return s
    y, mo, d, h, mi, se, tzs, tzh, tzm = m.groups()
    try:
        when = _dt.datetime(int(y), int(mo or 1), int(d or 1), int(h or 0), int(mi or 0), int(se or 0))
    except ValueError:
        return s
    iso = when.isoformat()
    if tzs in ("+", "-") and tzh:
        iso += f"{tzs}{tzh}:{tzm or '00'}"
    elif tzs in ("Z", "z"):
        iso += "Z"
    return iso


# ---- barcodes --------------------------------------------------------------------------------


class BarcodeConfig(BaseModel):
    symbology: Symbology = "qr"
    encode_fields: list[str] | Literal["all"] = "all"
    format: BarcodeFormat = "tab-delimited"
    error_correction: str = "M"  # QR: L/M/Q/H, PDF417: 0-8, DataMatrix: fixed (ECC200)
    module_size: int = Field(default=3, ge=1, le=20)
    include_field_names: bool = True

    @field_validator("encode_fields", mode="before")
    @classmethod
    def _names(cls, v):
        return _parse_names(v)


def barcode_payload(cfg: BarcodeConfig, values: dict[str, Any], own_name: str | None = None) -> str:
    """Serialize the selected field values the way Acrobat's barcode fields do."""

    def text(v: Any) -> str:
        if isinstance(v, bool):
            return "Yes" if v else "Off"
        if isinstance(v, list):
            return ";".join(str(x) for x in v)
        return "" if v is None else str(v)

    names = [n for n in values if n != own_name] if cfg.encode_fields == "all" else list(cfg.encode_fields)
    rows = [(n, text(values.get(n))) for n in names]
    if cfg.format == "json":
        return json.dumps({n: text(v) for n, v in rows}, ensure_ascii=False)
    if cfg.format == "xml":
        root = ET.Element("fields")
        for n, v in rows:
            el = ET.SubElement(root, "field", {"name": n})
            el.text = v
        return ET.tostring(root, encoding="unicode")
    lines = []
    if cfg.include_field_names:
        lines.append("\t".join(n for n, _ in rows))
    lines.append("\t".join(v.replace("\t", " ").replace("\n", " ") for _, v in rows))
    return "\n".join(lines)


def render_barcode(cfg: BarcodeConfig, payload: str) -> tuple[bytes, int, int]:
    """Render ``payload`` with the chosen symbology; returns 8-bit grayscale ``(pixels, width, height)``."""
    from PIL import Image

    payload = payload or " "
    if cfg.symbology == "qr":
        import segno

        ec = cfg.error_correction.upper()[:1] if cfg.error_correction else "M"
        if ec not in "LMQH":
            ec = "M"
        buf = io.BytesIO()
        try:
            segno.make(payload, error=ec.lower(), micro=False).save(buf, kind="png", scale=cfg.module_size, border=2)
        except (ValueError, segno.DataOverflowError) as e:
            raise HTTPException(status_code=422, detail=f"QR code cannot hold the data: {e}") from e
        img = Image.open(buf).convert("L")
    elif cfg.symbology == "pdf417":
        import pdf417gen

        # PDF417 security level 0-8; QR-style letters map onto it so one option serves both.
        ec = (cfg.error_correction or "M").strip().upper()
        try:
            level = max(0, min(8, int(ec)))
        except ValueError:
            level = {"L": 0, "M": 2, "Q": 4, "H": 6}.get(ec[:1], 2)
        codes, err = None, None
        # pdf417gen needs 3-90 rows: short payloads want few columns, long ones many.
        for cols in (6, 5, 4, 3, 2, 1, 8, 10, 12, 15, 20, 25, 30):
            try:
                codes = pdf417gen.encode(payload, columns=cols, security_level=level)
                break
            except ValueError as e:
                err = e
        if codes is None:
            raise HTTPException(status_code=422, detail=f"PDF417 cannot hold the data: {err}")
        img = pdf417gen.render_image(codes, scale=cfg.module_size, ratio=3, padding=2 * cfg.module_size).convert("L")
    else:
        from pystrich.datamatrix import DataMatrixData, DataMatrixEncoder

        try:
            enc = DataMatrixEncoder(DataMatrixData(payload, auto_encoding=True))
            img = enc.get_pilimage(cfg.module_size).convert("L")
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"DataMatrix cannot hold the data: {e}") from e
    return img.tobytes(), img.width, img.height


def _read_barcode_config(raw: str) -> BarcodeConfig | None:
    try:
        return BarcodeConfig.model_validate(json.loads(raw))
    except (ValueError, TypeError):
        return None


# /Matrix that turns an upright appearance counter-clockwise by the page rotation.
_ROT_MATRIX = {90: [0, 1, -1, 0, 0, 0], 180: [-1, 0, 0, -1, 0, 0], 270: [0, -1, 1, 0, 0, 0]}


def _name_tree_entries(node, depth: int = 0) -> list[tuple[str, Any]]:
    """Flatten a PDF name tree (``/Names`` leaves and ``/Kids``) into ``[(key, value)]``."""
    if node is None or depth > 32:
        return []
    out: list[tuple[str, Any]] = []
    if "/Names" in node:
        arr = node.Names
        out.extend((str(arr[i]), arr[i + 1]) for i in range(0, len(arr) - 1, 2))
    for kid in node.get("/Kids", []):
        out.extend(_name_tree_entries(kid, depth + 1))
    return out


def render_barcode_widgets(path, values: dict[str, Any]) -> int:
    """Re-render every ``/FolioBarcode`` widget in the PDF at ``path`` (in place) from ``values``.

    The barcode image goes into a Form XObject used as the widget's normal appearance (``/AP /N``)
    and as its icon (``/MK /I``), so every viewer shows it without running JavaScript."""
    import pikepdf
    from pikepdf import Array, Dictionary, Name, Stream, String

    pdf = pikepdf.open(path, allow_overwriting_input=True)
    count = 0
    try:
        for page in pdf.pages:
            for annot in page.get("/Annots", []):
                if "/" + BARCODE_KEY not in annot:
                    continue
                cfg = _read_barcode_config(str(annot.get("/" + BARCODE_KEY)))
                if cfg is None:
                    continue
                name = str(annot.get("/T", annot.get("/Parent", Dictionary()).get("/T", "")))
                pixels, w, h = render_barcode(cfg, barcode_payload(cfg, values, name))
                img = Stream(pdf, zlib.compress(pixels))
                img.Type, img.Subtype = Name.XObject, Name.Image
                img.Width, img.Height = w, h
                img.ColorSpace, img.BitsPerComponent, img.Filter = Name.DeviceGray, 8, Name.FlateDecode
                r = [float(v) for v in annot.Rect]
                bw, bh = abs(r[2] - r[0]), abs(r[3] - r[1])
                # On a rotated page the appearance is drawn upright in *displayed* space and turned
                # by /Matrix (counter-clockwise by the page rotation, matching /MK /R).
                rot = int(page.obj.get("/Rotate", 0)) % 360
                if rot in (90, 270):
                    bw, bh = bh, bw
                s = min(bw / w, bh / h) if w and h else 1
                dw, dh = w * s, h * s
                tx, ty = (bw - dw) / 2, (bh - dh) / 2
                content = (
                    f"q 1 g 0 0 {bw:.3f} {bh:.3f} re f Q q {dw:.3f} 0 0 {dh:.3f} {tx:.3f} {ty:.3f} cm /Im0 Do Q"
                ).encode()
                form = Stream(pdf, content)
                form.Type, form.Subtype = Name.XObject, Name.Form
                form.BBox = Array([0, 0, bw, bh])
                if rot:
                    form.Matrix = Array(_ROT_MATRIX[rot])
                form.Resources = Dictionary(XObject=Dictionary(Im0=pdf.make_indirect(img)))
                fref = pdf.make_indirect(form)
                annot.AP = Dictionary(N=fref)
                mk = annot.get("/MK", Dictionary())
                mk.I, mk.TP = fref, 1
                if rot:
                    mk.R = rot
                elif "/R" in mk:
                    del mk["/R"]
                annot.MK = mk
                count += 1
        if count:
            if "/Names" not in pdf.Root:
                pdf.Root.Names = Dictionary()
            names = pdf.Root.Names
            entries = _name_tree_entries(names.get("/JavaScript"))
            if not any(k == "FolioBarcodes" for k, _ in entries):
                js = Dictionary(S=Name.JavaScript, JS=String(BARCODE_DOC_JS))
                entries.append(("FolioBarcodes", pdf.make_indirect(js)))
                # rewrite as one sorted leaf (keeps every existing script, including ones under /Kids)
                entries.sort(key=lambda e: e[0].encode("utf-16-be"))
                flat = Array()
                for k, v in entries:
                    flat.append(String(k))
                    flat.append(v)
                names.JavaScript = Dictionary(Names=flat)
            pdf.save(path)
    finally:
        pdf.close()
    return count


def _has_barcodes(doc: pymupdf.Document) -> bool:
    return any(doc.xref_get_key(w.xref, BARCODE_KEY)[0] != "null" for p in doc for w in p.widgets())


def _save_keep_barcodes(doc: pymupdf.Document, name: str) -> StoredFile:
    """Save, then re-render barcode appearances (``Widget.update()`` regenerates ``/AP`` and would
    otherwise replace the barcode image with an empty button face)."""
    values = collect_values_pro(doc) if _has_barcodes(doc) else None
    out = save_doc(doc, name)
    if values is not None:
        render_barcode_widgets(out.fs_path, values)
        out = store.register_output(out.file_id, out.fs_path, "application/pdf")
    return out


# ---- add-fields: buttons, image buttons, barcodes ------------------------------------------


class ButtonAction(BaseModel):
    type: Literal["submit", "reset", "javascript", "goto", "uri", "import-image", "none"] = "none"
    url: str | None = None
    format: Literal["html", "fdf", "xfdf", "pdf"] = "fdf"
    fields: list[str] | None = None
    script: str | None = None
    page: int | None = Field(default=None, ge=1)

    @field_validator("fields", mode="before")
    @classmethod
    def _fields(cls, v):
        names = _parse_names(v)
        return None if names == "all" else names


class ButtonAppearance(BaseModel):
    bg: str | None = "#e5e7eb"
    border: str | None = "#111827"
    text_color: str | None = "#111827"
    font_size: float = Field(default=11, ge=0, le=144)
    border_width: float = Field(default=1, ge=0, le=12)


class ProField(BaseModel):
    """A button-family field. ``rect`` is displayed-space points (``"x0,y0,x1,y1"`` or a list)."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["button", "image", "barcode"] = "button"
    name: str = Field(min_length=1)
    page: int = Field(default=1, ge=1)
    rect: tuple[float, float, float, float]
    caption: str | None = None
    tooltip: str | None = None
    action: ButtonAction = Field(default_factory=ButtonAction)
    appearance: ButtonAppearance = Field(default_factory=ButtonAppearance)
    barcode: BarcodeConfig = Field(default_factory=BarcodeConfig)

    @field_validator("rect", mode="before")
    @classmethod
    def _rect(cls, v):
        return _parse_rect(v)


_FLAT_ACTION_KEYS = {
    "type": "action_type",
    "url": "url",
    "format": "submit_format",
    "script": "script",
    "page": "target_page",
}
_FLAT_APPEARANCE_KEYS = {
    "bg": "bg_color",
    "border": "border_color",
    "text_color": "text_color",
    "font_size": "font_size",
}
_FLAT_BARCODE_KEYS = {
    "symbology": "symbology",
    "encode_fields": "encode_fields",
    "format": "format",
    "error_correction": "error_correction",
    "module_size": "module_size",
    "include_field_names": "include_field_names",
}


def _flat_field(extra: dict[str, Any]) -> ProField:
    """Build a :class:`ProField` from the flat keys the generic tool form posts."""

    def pick(mapping: dict[str, str]) -> dict[str, Any]:
        return {k: extra[src] for k, src in mapping.items() if extra.get(src) not in (None, "")}

    own = ("type", "name", "page", "rect", "caption", "tooltip")
    body: dict[str, Any] = {k: v for k, v in extra.items() if k in own and v not in (None, "")}
    if "type" not in body and extra.get("symbology"):
        body["type"] = "barcode"
    if "action" not in extra:
        act = pick(_FLAT_ACTION_KEYS)
        if extra.get("action_fields"):
            act["fields"] = extra["action_fields"]
        body["action"] = act
    if "appearance" not in extra:
        body["appearance"] = pick(_FLAT_APPEARANCE_KEYS)
    if "barcode" not in extra:
        body["barcode"] = pick(_FLAT_BARCODE_KEYS)
    try:
        return ProField.model_validate(body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


class AddProFieldsRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    file_id: str
    password: str | None = None
    fields: list[ProField] | None = None

    def resolved(self) -> list[ProField]:
        if self.fields:
            return self.fields
        extra = dict(self.model_extra or {})
        if not extra.get("name") or not extra.get("rect"):
            raise HTTPException(status_code=422, detail="Provide `fields` or at least `name` and `rect`")
        return [_flat_field(extra)]


def _button_widget(f: ProField, rect: pymupdf.Rect) -> pymupdf.Widget:
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_BUTTON
    w.field_name = f.name
    w.rect = rect
    w.field_flags = FF_PUSHBUTTON | (FLAG_READONLY if f.type == "barcode" else 0)
    w.text_fontsize = f.appearance.font_size
    if f.type == "button":
        w.button_caption = f.caption if f.caption is not None else f.name
    if f.appearance.bg and f.type != "barcode":
        w.fill_color = hex_to_rgb(f.appearance.bg)
    if f.appearance.border and f.appearance.border_width > 0:
        w.border_color = hex_to_rgb(f.appearance.border)
        w.border_width = f.appearance.border_width
    if f.appearance.text_color:
        w.text_color = hex_to_rgb(f.appearance.text_color)
    if f.tooltip:
        w.field_label = f.tooltip
    return w


def _action_dict(doc: pymupdf.Document, act: ButtonAction) -> str | None:
    """The ``/A`` action dictionary for a push button, as PDF syntax."""
    fields = " ".join(_pdf_string(n) for n in act.fields) if act.fields else None
    if act.type == "submit":
        if not act.url:
            raise HTTPException(status_code=422, detail="submit action needs a url")
        flags = {"html": SUBMIT_HTML, "xfdf": SUBMIT_XFDF, "pdf": SUBMIT_PDF, "fdf": 0}[act.format]
        body = f"/S /SubmitForm /F << /FS /URL /F {_pdf_string(act.url)} >> /Flags {flags}"
        if fields:
            body += f" /Fields [{fields}]"
        return f"<< {body} >>"
    if act.type == "reset":
        body = "/S /ResetForm /Flags 0"
        if fields:
            body += f" /Fields [{fields}]"
        return f"<< {body} >>"
    if act.type == "javascript":
        if not act.script:
            raise HTTPException(status_code=422, detail="javascript action needs a script")
        return _js_action(act.script)
    if act.type == "goto":
        if not act.page or act.page > doc.page_count:
            raise HTTPException(status_code=422, detail=f"goto action needs a page between 1 and {doc.page_count}")
        return f"<< /S /GoTo /D [{doc.page_xref(act.page - 1)} 0 R /Fit] >>"
    if act.type == "uri":
        if not act.url:
            raise HTTPException(status_code=422, detail="uri action needs a url")
        return f"<< /S /URI /URI {_pdf_string(act.url)} >>"
    if act.type == "import-image":
        return _js_action("event.target.buttonImportIcon();")
    return None


@router.post("/add-fields", response_model=ToolResult)
def add_pro_fields(req: AddProFieldsRequest):
    """Add push buttons, image buttons and barcode fields."""
    fields = req.resolved()
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    warnings: list[str] = []
    added: list[dict[str, Any]] = []
    has_barcode = False
    try:
        for f in fields:
            try:
                page = get_page(doc, f.page)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e)) from e
            rect = R(f.rect)
            if rect.is_empty or rect.width < 4 or rect.height < 4:
                raise HTTPException(status_code=422, detail=f"{f.name}: rect is too small")
            annot = page.add_widget(_button_widget(f, to_page_space(page, rect)))
            xref = annot.xref
            if f.tooltip:
                doc.xref_set_key(_field_xref(doc, xref), "TU", _pdf_string(f.tooltip))
            if f.type == "image":
                doc.xref_set_key(xref, "MK/TP", "1")
                # icon fit: always scale, proportionally, centred, ignoring the border width
                doc.xref_set_key(xref, "MK/IF", "<< /SW /A /S /P /A [0.5 0.5] /FB true >>")
                doc.xref_set_key(xref, "A", _js_action("event.target.buttonImportIcon();"))
                if f.tooltip is None:
                    doc.xref_set_key(_field_xref(doc, xref), "TU", _pdf_string("Click to choose an image"))
            elif f.type == "barcode":
                has_barcode = True
                doc.xref_set_key(xref, BARCODE_KEY, _pdf_string(f.barcode.model_dump_json()))
                doc.xref_set_key(xref, "MK/TP", "1")
            else:
                action = _action_dict(doc, f.action)
                if action:
                    doc.xref_set_key(xref, "A", action)
            added.append({"name": f.name, "type": f.type, "page": f.page, "action": f.action.type})
        values = collect_values_pro(doc) if has_barcode else {}
        out = save_doc(doc, with_suffix(sf.name, "-fields"))
    finally:
        doc.close()
    rendered = 0
    if has_barcode:
        rendered = render_barcode_widgets(out.fs_path, values)
        out = store.register_output(out.file_id, out.fs_path, "application/pdf")
        warnings.append("Barcode fields encode the values present now; run 'Regenerate barcodes' after filling.")
    return ToolResult(
        outputs=[file_out(out)], data={"added": len(added), "fields": added, "barcodes_rendered": rendered},
        warnings=warnings,
    )


class RegenerateRequest(BaseModel):
    file_id: str
    password: str | None = None


@router.post("/barcodes/regenerate", response_model=ToolResult)
def regenerate_barcodes(req: RegenerateRequest):
    """Re-render every barcode field from the form's current values."""
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        values = collect_values_pro(doc)
        barcodes = [
            w.field_name for page in doc for w in page.widgets() if doc.xref_get_key(w.xref, BARCODE_KEY)[0] != "null"
        ]
        if not barcodes:
            raise HTTPException(status_code=400, detail="This PDF has no barcode fields created by AM PDF Editor")
        out = save_doc(doc, with_suffix(sf.name, "-barcodes"))
    finally:
        doc.close()
    n = render_barcode_widgets(out.fs_path, values)
    out = store.register_output(out.file_id, out.fs_path, "application/pdf")
    return ToolResult(outputs=[file_out(out)], data={"regenerated": n, "barcodes": barcodes})


# ---- formats, masks and text-field flags ------------------------------------------------------

FormatKind = Literal["none", "number", "percent", "date", "time", "zip", "zip4", "phone", "ssn", "mask", "custom"]


class FormatSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    field: str
    format: FormatKind | None = None
    decimals: int = Field(default=2, ge=0, le=10)
    separator_style: int = Field(default=0, ge=0, le=3)  # 0: 1,234.56  1: 1234.56  2: 1.234,56  3: 1234,56
    negative_style: int = Field(default=0, ge=0, le=3)  # 0: -  1: red  2: ( )  3: red ( )
    currency_symbol: str = ""
    currency_prepend: bool = True
    date_format: str = "mm/dd/yyyy"
    time_format: str = "HH:MM"
    mask: str | None = None
    format_script: str | None = None
    keystroke_script: str | None = None
    # text-field flags (None = leave unchanged)
    multiline: bool | None = None
    scroll_long_text: bool | None = None
    comb: bool | None = None
    rich_text: bool | None = None
    do_not_spell_check: bool | None = None
    password: bool | None = Field(default=None, validation_alias=AliasChoices("password", "password_input"))
    file_select: bool | None = None
    max_len: int | None = Field(default=None, ge=0, le=100000)
    default: Any = None
    alignment: Literal["left", "center", "right"] | None = None

    @field_validator(
        "multiline", "scroll_long_text", "comb", "rich_text", "do_not_spell_check", "password", "file_select",
        mode="before",
    )
    @classmethod
    def _tristate(cls, v):
        return _tristate(v)

    @field_validator("alignment", "format", mode="before")
    @classmethod
    def _keep(cls, v):
        return None if v in ("", "keep") else v


class FormatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    file_id: str
    password: str | None = None
    formats: list[FormatSpec] | None = None

    def resolved(self) -> list[FormatSpec]:
        if self.formats:
            return self.formats
        extra = {k: v for k, v in (self.model_extra or {}).items() if v not in (None, "")}
        if not extra.get("field"):
            raise HTTPException(status_code=422, detail="Provide `formats` or a `field`")
        try:
            return [FormatSpec.model_validate(extra)]
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e


def _js_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def format_scripts(spec: FormatSpec) -> tuple[str | None, str | None]:
    """``(format_script, keystroke_script)`` using Acrobat's built-in ``AF*`` library."""
    k = spec.format
    if k in (None, "none"):
        return None, None
    if k == "number":
        cur = 0 if not spec.currency_symbol else 1
        args = (
            f"{spec.decimals}, {spec.separator_style}, {spec.negative_style}, {cur}, "
            f"{_js_str(spec.currency_symbol)}, {'true' if spec.currency_prepend else 'false'}"
        )
        return f"AFNumber_Format({args});", f"AFNumber_Keystroke({args});"
    if k == "percent":
        args = f"{spec.decimals}, {spec.separator_style}"
        return f"AFPercent_Format({args});", f"AFPercent_Keystroke({args});"
    if k == "date":
        fmt = _js_str(spec.date_format or "mm/dd/yyyy")
        return f"AFDate_FormatEx({fmt});", f"AFDate_KeystrokeEx({fmt});"
    if k == "time":
        fmt = _js_str(spec.time_format or "HH:MM")
        return f"AFTime_FormatEx({fmt});", f"AFTime_KeystrokeEx({fmt});"
    if k in ("zip", "zip4", "phone", "ssn"):
        code = {"zip": 0, "zip4": 1, "phone": 2, "ssn": 3}[k]
        return f"AFSpecial_Format({code});", f"AFSpecial_Keystroke({code});"
    if k == "mask":
        if not spec.mask:
            raise HTTPException(status_code=422, detail=f"{spec.field}: mask format needs a mask (e.g. AAA-999)")
        script = f"AFSpecial_KeystrokeEx({_js_str(spec.mask)});"
        return script, script
    # custom
    if not spec.format_script and not spec.keystroke_script:
        raise HTTPException(status_code=422, detail=f"{spec.field}: custom format needs a script")
    return spec.format_script or None, spec.keystroke_script or None


_TEXT_FLAG_BITS = {
    "multiline": FF_MULTILINE,
    "comb": FF_COMB,
    "rich_text": FF_RICHTEXT,
    "do_not_spell_check": FF_DONOTSPELLCHECK,
    "password": FF_PASSWORD,
    "file_select": FF_FILESELECT,
}


def apply_format(doc: pymupdf.Document, widgets: list[pymupdf.Widget], spec: FormatSpec) -> dict[str, Any]:
    fmt, key = format_scripts(spec)
    changed: dict[str, Any] = {"field": spec.field}
    if spec.format is not None:
        for w in widgets:
            _set_aa(doc, w.xref, "F", fmt)
            _set_aa(doc, w.xref, "K", key)
        changed["format"] = spec.format
    set_bits = clear_bits = 0
    for attr, bit in _TEXT_FLAG_BITS.items():
        v = getattr(spec, attr)
        if v is True:
            set_bits |= bit
        elif v is False:
            clear_bits |= bit
    if spec.scroll_long_text is True:
        clear_bits |= FF_DONOTSCROLL
    elif spec.scroll_long_text is False:
        set_bits |= FF_DONOTSCROLL
    if spec.comb:
        if not (spec.max_len or widgets[0].text_maxlen):
            raise HTTPException(status_code=422, detail=f"{spec.field}: comb fields need max_len")
        clear_bits |= FF_MULTILINE | FF_PASSWORD | FF_FILESELECT
    for w in {_field_xref(doc, w.xref): w for w in widgets}.values():
        fx = _field_xref(doc, w.xref)
        if set_bits or clear_bits:
            changed["flags"] = _set_flags(doc, w.xref, set_bits, clear_bits)
        if spec.max_len is not None:
            doc.xref_set_key(fx, "MaxLen", str(spec.max_len) if spec.max_len > 0 else "null")
            changed["max_len"] = spec.max_len
        if spec.default is not None:
            doc.xref_set_key(fx, "DV", _pdf_string(spec.default))
            changed["default"] = spec.default
        if spec.alignment is not None:
            doc.xref_set_key(fx, "Q", str({"left": 0, "center": 1, "right": 2}[spec.alignment]))
            changed["alignment"] = spec.alignment
    return changed


@router.post("/format", response_model=ToolResult)
def set_formats(req: FormatRequest):
    """Set number/percent/date/time/special/mask formats and text-field flags on existing fields."""
    specs = req.resolved()
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        wmap = _widget_map(doc)
        results = []
        for spec in specs:
            widgets = _require(wmap, spec.field)
            if widgets[0].field_type not in (pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.PDF_WIDGET_TYPE_COMBOBOX):
                raise HTTPException(status_code=422, detail=f"{spec.field}: formats apply to text and combo box fields")
            results.append(apply_format(doc, widgets, spec))
        out = save_doc(doc, with_suffix(sf.name, "-formats"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"updated": len(results), "fields": results})


# ---- calculations and validation --------------------------------------------------------------

CalcOp = Literal["sum", "product", "average", "min", "max"]
_AF_OPS = {"sum": "SUM", "product": "PRD", "average": "AVG", "min": "MIN", "max": "MAX"}
_SFN_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|((?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)|([A-Za-z_][\w.]*)')
_SFN_FUNCS = {"min", "max", "abs", "round", "floor", "ceil", "sqrt", "pow", "Math"}


class Calculation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    field: str
    kind: Literal["predefined", "sfn", "custom", "validate", "none"] = "predefined"
    op: CalcOp = "sum"
    fields: list[str] | None = None
    expression: str | None = None  # simplified field notation, e.g. (price * qty) - discount
    script: str | None = None
    range_min: float | None = None
    range_max: float | None = None
    validate_script: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _range(cls, data):
        """Accept the nested ``range: {min, max}`` shape alongside flat ``range_min`` / ``range_max``."""
        if isinstance(data, dict) and isinstance(data.get("range"), dict):
            data = dict(data)
            rng = data.pop("range")
            unknown = set(rng) - {"min", "max"}
            if unknown:
                raise ValueError(f"range accepts only min and max (got {', '.join(sorted(unknown))})")
            if data.get("range_min") is None:
                data["range_min"] = rng.get("min")
            if data.get("range_max") is None:
                data["range_max"] = rng.get("max")
        return data

    @field_validator("range_min", "range_max", mode="before")
    @classmethod
    def _blank_num(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("fields", mode="before")
    @classmethod
    def _fields(cls, v):
        names = _parse_names(v)
        return None if names == "all" else names


class CalculateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    file_id: str
    password: str | None = None
    calculations: list[Calculation] | None = None
    set_order: bool = True

    def resolved(self) -> list[Calculation]:
        if self.calculations:
            return self.calculations
        extra = {k: v for k, v in (self.model_extra or {}).items() if v not in (None, "")}
        if not extra.get("field"):
            raise HTTPException(status_code=422, detail="Provide `calculations` or a `field`")
        try:
            return [Calculation.model_validate(extra)]
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e


def sfn_to_js(expression: str, known: set[str]) -> str:
    """Translate Acrobat "simplified field notation" into JavaScript.

    Field names (bare identifiers or ``"quoted names"``) become ``this.getField("name").value``
    coerced to a number; everything else (operators, numbers, parentheses) passes through."""
    used: list[str] = []

    def repl(m: re.Match) -> str:
        if m.group(2) is not None:
            return m.group(2)  # number literal (incl. exponent)
        name = m.group(1) if m.group(1) is not None else m.group(3)
        if m.group(1) is None and (name in _SFN_FUNCS or name.startswith("Math.")):
            return "Math." + name if name in _SFN_FUNCS and name != "Math" else name
        if m.group(1) is None and known and name not in known:
            raise HTTPException(status_code=422, detail=f"Unknown field in expression: {name}")
        used.append(name)
        return f"(+this.getField({_js_str(name)}).value || 0)"

    body = _SFN_TOKEN.sub(repl, expression.strip())
    if not used:
        raise HTTPException(status_code=422, detail="Expression references no fields")
    return f"event.value = {body};"


def _af_calc(op: CalcOp, fields: list[str]) -> str:
    arr = ", ".join(_js_str(n) for n in fields)
    return f'AFSimple_Calculate("{_AF_OPS[op]}", new Array({arr}));'


def _range_validate(lo: float | None, hi: float | None) -> str:
    def num(v: float | None) -> str:
        return "0" if v is None else (str(int(v)) if float(v).is_integer() else repr(float(v)))

    return (
        f"AFRange_Validate({'true' if lo is not None else 'false'}, {num(lo)}, "
        f"{'true' if hi is not None else 'false'}, {num(hi)});"
    )


def _set_calc_order(doc: pymupdf.Document, field_xrefs: list[int]) -> None:
    xref, prefix = _acroform_path(doc)
    doc.xref_set_key(xref, prefix + "CO", "[" + " ".join(f"{x} 0 R" for x in field_xrefs) + "]")


def _current_calc_order(doc: pymupdf.Document) -> list[int]:
    try:
        xref, prefix = _acroform_path(doc)
    except HTTPException:
        return []
    return _array_refs(doc.xref_get_key(xref, prefix + "CO")[1])


@router.post("/calculate", response_model=ToolResult)
def set_calculations(req: CalculateRequest):
    """Attach predefined / simplified-notation / custom calculations and range validation to fields."""
    calcs = req.resolved()
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        wmap = _widget_map(doc)
        known = set(wmap)
        results = []
        order = _current_calc_order(doc)
        for c in calcs:
            widgets = _require(wmap, c.field)
            info: dict[str, Any] = {"field": c.field, "kind": c.kind}
            script: str | None = None
            if c.kind == "predefined":
                if not c.fields:
                    raise HTTPException(status_code=422, detail=f"{c.field}: predefined calculation needs `fields`")
                missing = [n for n in c.fields if n not in known]
                if missing:
                    raise HTTPException(status_code=404, detail="Unknown fields: " + ", ".join(missing))
                script = _af_calc(c.op, c.fields)
            elif c.kind == "sfn":
                if not c.expression:
                    raise HTTPException(status_code=422, detail=f"{c.field}: sfn calculation needs `expression`")
                script = sfn_to_js(c.expression, known)
            elif c.kind == "custom":
                if not c.script:
                    raise HTTPException(status_code=422, detail=f"{c.field}: custom calculation needs `script`")
                script = c.script
            if c.kind in ("predefined", "sfn", "custom"):
                for w in widgets:
                    _set_aa(doc, w.xref, "C", script)
                info["script"] = script
                fx = _field_xref(doc, widgets[0].xref)
                if fx not in order:
                    order.append(fx)
            elif c.kind == "none":
                for w in widgets:
                    _set_aa(doc, w.xref, "C", None)
                    _set_aa(doc, w.xref, "V", None)
                fx = _field_xref(doc, widgets[0].xref)
                order = [x for x in order if x != fx]
            if c.kind == "validate" or c.range_min is not None or c.range_max is not None or c.validate_script:
                if c.validate_script:
                    vs = c.validate_script
                elif c.range_min is not None or c.range_max is not None:
                    vs = _range_validate(c.range_min, c.range_max)
                else:
                    raise HTTPException(status_code=422, detail=f"{c.field}: validation needs a range or a script")
                for w in widgets:
                    _set_aa(doc, w.xref, "V", vs)
                info["validate"] = vs
            results.append(info)
        if req.set_order and order:
            _set_calc_order(doc, order)
        out = save_doc(doc, with_suffix(sf.name, "-calc"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"updated": len(results), "fields": results})


class CalcOrderRequest(BaseModel):
    file_id: str
    password: str | None = None
    order: list[str] | str

    @field_validator("order", mode="before")
    @classmethod
    def _order(cls, v):
        names = _parse_names(v)
        if names == "all":
            raise ValueError("order must list field names")
        return names


@router.post("/calculation-order", response_model=ToolResult)
def set_calculation_order(req: CalcOrderRequest):
    """Set ``/AcroForm /CO``: the order in which fields with calculation scripts are recalculated."""
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        wmap = _widget_map(doc)
        xrefs: list[int] = []
        for name in req.order:
            fx = _field_xref(doc, _require(wmap, name)[0].xref)
            if fx not in xrefs:
                xrefs.append(fx)
        # keep any calculated fields the caller did not mention, after the explicit ones
        for x in _current_calc_order(doc):
            if x not in xrefs:
                xrefs.append(x)
        _set_calc_order(doc, xrefs)
        out = save_doc(doc, with_suffix(sf.name, "-calc-order"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"order": list(req.order), "count": len(xrefs)})


# ---- tab order ----------------------------------------------------------------------------------


class TabOrderRequest(BaseModel):
    file_id: str
    password: str | None = None
    pages: str | None = None
    mode: Literal["rows", "columns", "structure", "explicit"] = "rows"
    order: list[str] | None = None

    @field_validator("order", mode="before")
    @classmethod
    def _order(cls, v):
        names = _parse_names(v)
        return None if names == "all" else names


def _page_annot_xrefs(doc: pymupdf.Document, page: pymupdf.Page) -> list[int]:
    t, v = doc.xref_get_key(page.xref, "Annots")
    if t == "xref":
        v = doc.xref_object(int(v.split()[0]), compressed=True)
    return _array_refs(v) if t in ("array", "xref") else []


@router.post("/tab-order", response_model=ToolResult)
def set_tab_order(req: TabOrderRequest):
    """Set the page ``/Tabs`` key (``R`` rows, ``C`` columns, ``S`` structure) or an explicit widget order.

    Explicit mode reorders the page's ``/Annots`` array (which is what viewers fall back to when
    ``/Tabs`` is absent): the named fields first, in the given order, then everything else."""
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        try:
            idx = parse_page_spec(req.pages or "all", doc.page_count)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        if req.mode == "explicit" and not req.order:
            raise HTTPException(status_code=422, detail="explicit mode needs `order` (field names)")
        changed = []
        for i in idx:
            page = doc[i]
            if req.mode != "explicit":
                doc.xref_set_key(page.xref, "Tabs", "/" + {"rows": "R", "columns": "C", "structure": "S"}[req.mode])
                changed.append({"page": i + 1, "tabs": req.mode})
                continue
            annots = _page_annot_xrefs(doc, page)
            by_name: dict[str, list[int]] = {}
            for w in page.widgets():
                by_name.setdefault(w.field_name, []).append(w.xref)
            first = [x for n in req.order or [] for x in by_name.get(n, []) if x in annots]
            rest = [x for x in annots if x not in first]
            new = first + rest
            if new != annots:
                doc.xref_set_key(page.xref, "Annots", "[" + " ".join(f"{x} 0 R" for x in new) + "]")
            if doc.xref_get_key(page.xref, "Tabs")[0] != "null":
                doc.xref_set_key(page.xref, "Tabs", "null")
            page = doc.reload_page(page)
            by_xref = {w.xref: w.field_name for w in page.widgets()}
            names_in_order = [by_xref[x] for x in new if x in by_xref]
            changed.append({"page": i + 1, "tabs": "explicit", "order": names_in_order})
        out = save_doc(doc, with_suffix(sf.name, "-taborder"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"pages": changed})


# ---- arrange / duplicate / appearance ------------------------------------------------------------

ArrangeAction = Literal[
    "align-left", "align-right", "align-top", "align-bottom", "align-center-h", "align-center-v",
    "distribute-h", "distribute-v", "same-width", "same-height", "same-size",
]


class ArrangeRequest(BaseModel):
    file_id: str
    password: str | None = None
    fields: list[str]
    action: ArrangeAction
    reference: Literal["first", "bounds"] = "first"

    @field_validator("fields", mode="before")
    @classmethod
    def _fields(cls, v):
        names = _parse_names(v)
        if names == "all":
            raise ValueError("fields must list field names")
        return names


def _disp_rect(w: pymupdf.Widget) -> pymupdf.Rect:
    return from_page_space(w._folio_page, w.rect)


def _set_disp_rect(w: pymupdf.Widget, rect: pymupdf.Rect) -> None:
    """Move / resize a widget. A pure move rewrites ``/Rect`` only, so the existing appearance
    stream (image icons, barcodes, rich text) is kept byte-for-byte; a resize regenerates it."""
    page = w._folio_page
    new = to_page_space(page, rect)
    old = w.rect
    if abs(new.width - old.width) < 0.01 and abs(new.height - old.height) < 0.01:
        pdf_rect = (new * ~page.transformation_matrix).normalize()
        page.parent.xref_set_key(w.xref, "Rect", "[" + " ".join(f"{v:.4f}" for v in pdf_rect) + "]")
        return
    w.rect = new
    w.update()


def arrange_rects(rects: list[pymupdf.Rect], action: str, reference: str) -> list[pymupdf.Rect]:
    """Pure geometry: new displayed-space rects for ``rects`` (same order) after ``action``."""
    ref = rects[0] if reference == "first" else pymupdf.Rect(rects[0])
    if reference == "bounds":
        for r in rects[1:]:
            ref |= r
    out: list[pymupdf.Rect] = []
    if action.startswith("distribute"):
        horizontal = action == "distribute-h"
        if len(rects) < 3:
            return [pymupdf.Rect(r) for r in rects]
        order = sorted(range(len(rects)), key=lambda i: rects[i].x0 if horizontal else rects[i].y0)
        sized = [rects[i] for i in order]
        total = (sized[-1].x1 - sized[0].x0) if horizontal else (sized[-1].y1 - sized[0].y0)
        occupied = sum(r.width if horizontal else r.height for r in sized)
        gap = (total - occupied) / (len(sized) - 1)
        moved: dict[int, pymupdf.Rect] = {}
        cursor = sized[0].x0 if horizontal else sized[0].y0
        for i in order:
            r = rects[i]
            if horizontal:
                moved[i] = pymupdf.Rect(cursor, r.y0, cursor + r.width, r.y1)
            else:
                moved[i] = pymupdf.Rect(r.x0, cursor, r.x1, cursor + r.height)
            cursor += (r.width if horizontal else r.height) + gap
        return [moved[i] for i in range(len(rects))]
    for r in rects:
        nr = pymupdf.Rect(r)
        if action == "align-left":
            nr = pymupdf.Rect(ref.x0, r.y0, ref.x0 + r.width, r.y1)
        elif action == "align-right":
            nr = pymupdf.Rect(ref.x1 - r.width, r.y0, ref.x1, r.y1)
        elif action == "align-top":
            nr = pymupdf.Rect(r.x0, ref.y0, r.x1, ref.y0 + r.height)
        elif action == "align-bottom":
            nr = pymupdf.Rect(r.x0, ref.y1 - r.height, r.x1, ref.y1)
        elif action == "align-center-h":
            cx = (ref.x0 + ref.x1) / 2
            nr = pymupdf.Rect(cx - r.width / 2, r.y0, cx + r.width / 2, r.y1)
        elif action == "align-center-v":
            cy = (ref.y0 + ref.y1) / 2
            nr = pymupdf.Rect(r.x0, cy - r.height / 2, r.x1, cy + r.height / 2)
        elif action == "same-width":
            nr = pymupdf.Rect(r.x0, r.y0, r.x0 + ref.width, r.y1)
        elif action == "same-height":
            nr = pymupdf.Rect(r.x0, r.y0, r.x1, r.y0 + ref.height)
        elif action == "same-size":
            nr = pymupdf.Rect(r.x0, r.y0, r.x0 + ref.width, r.y0 + ref.height)
        out.append(nr)
    return out


@router.post("/arrange", response_model=ToolResult)
def arrange(req: ArrangeRequest):
    """Align, distribute or equalise the size of several fields (one widget per field is moved)."""
    if len(req.fields) < 2:
        raise HTTPException(status_code=422, detail="Arrange needs at least two fields")
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        wmap = _widget_map(doc)
        widgets = [_require(wmap, n)[0] for n in req.fields]
        rects = [_disp_rect(w) for w in widgets]
        new = arrange_rects(rects, req.action, req.reference)
        moved = []
        for w, nr in zip(widgets, new, strict=True):
            if nr != _disp_rect(w):
                _set_disp_rect(w, nr)
            moved.append({"field": w.field_name, "page": w._folio_pno, "rect": [round(v, 2) for v in nr]})
        out = _save_keep_barcodes(doc, with_suffix(sf.name, "-arranged"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"action": req.action, "fields": moved})


class Offset(BaseModel):
    dx: float = 0
    dy: float = 0


class DuplicateRequest(BaseModel):
    file_id: str
    password: str | None = None
    field: str
    pages: str | None = None
    offsets: list[Offset] | None = None
    # flat alternative for simple forms: ``copies`` copies, each shifted by (dx, dy) from the previous
    dx: float | None = None
    dy: float | None = None
    copies: int = Field(default=1, ge=1, le=200)
    # placeholders: {name} {n} {page}; default "{name}" for pages, "{name}_{n}" for offsets
    name_pattern: str | None = None

    @field_validator("pages", "name_pattern", mode="before")
    @classmethod
    def _blank(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    def all_offsets(self) -> list[Offset]:
        if self.offsets:
            return list(self.offsets)
        if self.dx or self.dy:
            return [Offset(dx=(self.dx or 0) * k, dy=(self.dy or 0) * k) for k in range(1, self.copies + 1)]
        return []


def _clone_widget(src: pymupdf.Widget, name: str, rect: pymupdf.Rect) -> pymupdf.Widget:
    w = pymupdf.Widget()
    w.field_type = src.field_type
    w.field_name = name
    w.rect = rect
    w.field_flags = int(src.field_flags or 0)
    w.text_fontsize = src.text_fontsize or 0
    w.text_font = src.text_font or "Helv"
    if src.text_color is not None:
        w.text_color = src.text_color
    if src.fill_color:
        w.fill_color = src.fill_color
    if src.border_color:
        w.border_color = src.border_color
        w.border_width = src.border_width or 1
    if src.border_style:
        w.border_style = src.border_style
    if src.field_label:
        w.field_label = src.field_label
    if src.field_type in (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX):
        w.choice_values = list(src.choice_values or [])
    if src.field_type == pymupdf.PDF_WIDGET_TYPE_TEXT and src.text_maxlen:
        w.text_maxlen = src.text_maxlen
    if src.field_type in (pymupdf.PDF_WIDGET_TYPE_BUTTON, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON) and src.button_caption:
        w.button_caption = src.button_caption
    return w


def _copy_keys(doc: pymupdf.Document, src_xref: int, dst_xref: int, keys: tuple[str, ...]) -> None:
    for key in keys:
        t, v = doc.xref_get_key(src_xref, key)
        if t != "null":
            doc.xref_set_key(dst_xref, key, v if t != "string" else _pdf_string(v))


@router.post("/duplicate", response_model=ToolResult)
def duplicate(req: DuplicateRequest):
    """Copy a field to other pages (same position) and/or to offset positions on its own page.

    Scripts (``/AA``), the action (``/A``), appearance characteristics and barcode settings travel with
    the copy. Copies on other pages keep the field name by default (Acrobat behaviour: they share one
    value); offset copies get ``{name}_{n}``."""
    offsets = req.all_offsets()
    if not req.pages and not offsets:
        raise HTTPException(status_code=422, detail="Provide `pages` and/or `offsets` (or dx / dy)")
    if req.name_pattern:
        try:
            req.name_pattern.format(name="x", n=1, page=1)
        except (KeyError, IndexError, ValueError) as e:
            raise HTTPException(status_code=422, detail="name_pattern may only use {name}, {n} and {page}") from e
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        wmap = _widget_map(doc)
        src = _require(wmap, req.field)[0]
        src_page = src._folio_page
        drect = _disp_rect(src)
        created: list[dict[str, Any]] = []
        counters = {"pages": 0, "offsets": 0}  # {n} counts page copies and offset copies separately

        def make(page: pymupdf.Page, rect: pymupdf.Rect, pattern_default: str, kind: str) -> None:
            counters[kind] += 1
            n = counters[kind]
            name = (req.name_pattern or pattern_default).format(name=req.field, n=n, page=page.number + 1)
            annot = page.add_widget(_clone_widget(src, name, to_page_space(page, rect)))
            _copy_keys(doc, src.xref, annot.xref, ("AA", "A", "MK", BARCODE_KEY))
            sfx, dfx = _field_xref(doc, src.xref), _field_xref(doc, annot.xref)
            if sfx != src.xref or dfx != annot.xref:
                _copy_keys(doc, sfx, dfx, ("AA", "Q", "DV", "MaxLen", "TU"))
            created.append({"name": name, "page": page.number + 1, "rect": [round(v, 2) for v in rect]})

        if req.pages:
            try:
                idx = parse_page_spec(req.pages, doc.page_count)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e)) from e
            for i in idx:
                if i == src_page.number:
                    continue
                make(doc[i], pymupdf.Rect(drect), "{name}", "pages")
        for off in offsets:
            make(src_page, drect + (off.dx, off.dy, off.dx, off.dy), "{name}_{n}", "offsets")
        out = _save_keep_barcodes(doc, with_suffix(sf.name, "-duplicated"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"created": len(created), "fields": created})


class AppearanceRequest(BaseModel):
    file_id: str
    password: str | None = None
    fields: list[str] | Literal["all"] = "all"
    font_size: float | None = Field(default=None, ge=0, le=144)  # 0 = auto
    text_color: str | None = None
    border_color: str | None = None
    border_width: float | None = Field(default=None, ge=0, le=12)
    border_style: Literal["solid", "dashed", "beveled", "inset", "underline"] | None = None
    bg_color: str | None = None
    tooltip: str | None = None
    read_only: bool | None = None
    required: bool | None = None

    @field_validator("fields", mode="before")
    @classmethod
    def _fields(cls, v):
        return _parse_names(v)

    @field_validator("text_color", "border_color", "bg_color", mode="before")
    @classmethod
    def _color(cls, v):
        """Blank keeps the current colour, ``none`` removes it, otherwise ``#rrggbb``."""
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        v = str(v).strip()
        if v.lower() in ("none", "transparent"):
            return "none"
        hex_to_rgb(v)  # raises ValueError -> 422
        return v

    @field_validator("border_style", "tooltip", mode="before")
    @classmethod
    def _blank(cls, v):
        return None if v in ("", "keep") else v

    @field_validator("read_only", "required", mode="before")
    @classmethod
    def _tristate(cls, v):
        return _tristate(v)


_DA_FONT = re.compile(r"/([^\s/]+)\s+(-?[\d.]+)\s+Tf")
_DA_COLOR = re.compile(r"(?:-?[\d.]+\s+){1,4}(?:g|rg|k)\b")


def rewrite_da(da: str | None, font_size: float | None, color: tuple[float, ...] | None) -> str:
    """Return a ``/DA`` string with the font size and/or fill colour replaced (other operators kept).

    ``/DA`` is the default appearance a viewer uses to (re)draw the field text; a size of ``0`` means
    auto-fit."""
    da = (da or "").strip() or "0 g /Helv 0 Tf"
    m = _DA_FONT.search(da)
    font, size = (m.group(1), m.group(2)) if m else ("Helv", "0")
    if font_size is not None:
        size = f"{font_size:g}"
    rest = _DA_FONT.sub("", da)
    color_op = _DA_COLOR.search(rest)
    color_str = color_op.group(0).strip() if color_op else "0 g"
    if color is not None:
        color_str = " ".join(f"{c:.4g}" for c in color) + " rg"
    rest = _DA_COLOR.sub("", rest).strip()
    return " ".join(x for x in (color_str, f"/{font} {size} Tf", rest) if x)


@router.post("/appearance", response_model=ToolResult)
def set_appearance(req: AppearanceRequest):
    """Bulk-change font size, colours, border, tooltip and read-only / required flags."""
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        wmap = _widget_map(doc)
        names = list(wmap) if req.fields == "all" else list(req.fields)
        if not names:
            raise HTTPException(status_code=400, detail="This PDF has no form fields")
        updated = 0
        text_rgb = None
        if req.text_color:
            text_rgb = (0.0, 0.0, 0.0) if req.text_color == "none" else hex_to_rgb(req.text_color)
        if req.font_size is not None or text_rgb is not None:
            # PyMuPDF's update() does not rewrite /DA, so set it on every dict that carries one first
            # (widget and field), then let update() regenerate the appearance from it.
            for name in names:
                for w in _require(wmap, name):
                    fx = _field_xref(doc, w.xref)
                    da = _inherited(doc, w.xref, "DA")[1]
                    new_da = _pdf_string(rewrite_da(None if da == "null" else da, req.font_size, text_rgb))
                    doc.xref_set_key(fx, "DA", new_da)
                    if fx != w.xref and doc.xref_get_key(w.xref, "DA")[0] != "null":
                        doc.xref_set_key(w.xref, "DA", new_da)
            wmap = _widget_map(doc)
        for name in names:
            for w in _require(wmap, name):
                if req.font_size is not None:
                    w.text_fontsize = req.font_size
                if text_rgb is not None:
                    w.text_color = text_rgb
                if req.border_color is not None:
                    w.border_color = None if req.border_color == "none" else hex_to_rgb(req.border_color)
                    if req.border_color == "none":
                        w.border_width = 0
                if req.border_width is not None:
                    w.border_width = req.border_width
                if req.border_style:
                    w.border_style = {"solid": "S", "dashed": "D", "beveled": "B", "inset": "I", "underline": "U"}[
                        req.border_style
                    ]
                if req.bg_color is not None:
                    w.fill_color = None if req.bg_color == "none" else hex_to_rgb(req.bg_color)
                w.update()
                # PyMuPDF keeps /MK colour entries it was told to drop; remove them explicitly.
                if req.border_color == "none":
                    doc.xref_set_key(w.xref, "MK/BC", "null")
                if req.bg_color == "none":
                    doc.xref_set_key(w.xref, "MK/BG", "null")
                if req.tooltip is not None:
                    # PyMuPDF does not persist field_label on update(); /TU lives on the field dict.
                    fx = _field_xref(doc, w.xref)
                    doc.xref_set_key(fx, "TU", _pdf_string(req.tooltip) if req.tooltip else "null")
                set_bits = clear_bits = 0
                for flag, bit in ((req.read_only, FLAG_READONLY), (req.required, FLAG_REQUIRED)):
                    if flag is True:
                        set_bits |= bit
                    elif flag is False:
                        clear_bits |= bit
                if set_bits or clear_bits:
                    _set_flags(doc, w.xref, set_bits, clear_bits)
                updated += 1
        out = _save_keep_barcodes(doc, with_suffix(sf.name, "-styled"))
    finally:
        doc.close()
    return ToolResult(outputs=[file_out(out)], data={"updated": updated, "fields": names})


# ---- auto-detect fillable areas ------------------------------------------------------------------

ProposalType = Literal["text", "multiline", "checkbox", "date", "signature"]


class Proposal(BaseModel):
    page: int = Field(ge=1)
    rect: tuple[float, float, float, float]
    type: ProposalType = "text"
    suggested_name: str
    label: str = ""
    source: str = ""
    confidence: float = 0.5

    @field_validator("rect", mode="before")
    @classmethod
    def _rect(cls, v):
        return _parse_rect(v)


class DetectRequest(BaseModel):
    file_id: str
    password: str | None = None
    pages: str | None = None
    detect_checkboxes: bool = True
    detect_signatures: bool = True
    detect_dates: bool = True


_UNDERSCORES = re.compile(r"_{3,}")
_DATE_PATTERN = re.compile(
    r"(?i)\b(dd|mm|yyyy|yy)\s*[/.\-]\s*(dd|mm|yy|yyyy)\s*[/.\-]\s*(dd|mm|yy|yyyy)\b|__\s*/\s*__\s*/\s*____"
)
_LABEL_NOISE = re.compile(r"[:\s_\-.]+$")


def _slug(label: str, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return s[:40] or fallback


def _type_for_label(label: str, want_dates: bool, want_sigs: bool) -> ProposalType:
    low = label.lower()
    if want_sigs and ("signature" in low or "sign here" in low or low.startswith("signed")):
        return "signature"
    if want_dates and re.search(r"\bdate\b|\bdob\b|date of birth|\bday\b/\bmonth\b", low):
        return "date"
    return "text"


def _overlap(a: pymupdf.Rect, b: pymupdf.Rect) -> float:
    inter = pymupdf.Rect(a) & b
    if inter.is_empty:
        return 0.0
    ia = inter.get_area()
    return ia / min(a.get_area() or 1, b.get_area() or 1)


def _label_for(spans: list[dict], rect: pymupdf.Rect) -> str:
    """Nearest text to the left of (same line) or just above ``rect``."""
    best, best_d = "", 1e9
    for s in spans:
        sb = pymupdf.Rect(s["bbox"])
        txt = s["text"].strip()
        if not txt or _UNDERSCORES.fullmatch(txt.replace(" ", "")):
            continue
        same_line = sb.y0 < rect.y1 and sb.y1 > rect.y0 - 2
        if same_line and sb.x1 <= rect.x0 + 3:
            d = rect.x0 - sb.x1
            if 0 <= d < 60 and d < best_d:
                best, best_d = txt, d
        elif sb.y1 <= rect.y0 + 2 and sb.x0 < rect.x1 and sb.x1 > rect.x0 - 20:
            d = rect.y0 - sb.y1 + 30  # prefer same-line labels
            if 0 <= rect.y0 - sb.y1 < 24 and d < best_d:
                best, best_d = txt, d
    return _LABEL_NOISE.sub("", best).strip()


def detect_fields_on_page(page: pymupdf.Page, req: DetectRequest) -> list[dict[str, Any]]:
    """Heuristic detection of fillable areas; returns proposals with displayed-space rects."""
    raw = page.get_text("rawdict")
    spans: list[dict] = []
    for b in raw["blocks"]:
        for line in b.get("lines", []):
            for s in line.get("spans", []):
                text = "".join(c["c"] for c in s.get("chars", []))
                if text.strip():
                    spans.append({"text": text, "bbox": s["bbox"], "size": s["size"], "chars": s["chars"]})
    cands: list[tuple[pymupdf.Rect, ProposalType, str, str, float]] = []
    page_rect = page.rect
    unrot_page = to_page_space(page, page_rect)
    text_rects = [pymupdf.Rect(s["bbox"]) for s in spans]

    # 1. drawn geometry: boxes and horizontal rules
    for d in page.get_drawings():
        r = pymupdf.Rect(d["rect"])
        is_line = r.height <= 2.5 and r.width >= 30
        if is_line:
            h = 16.0
            above = pymupdf.Rect(r.x0, r.y0 - h, r.x1, r.y0 + 1)
            if any(_overlap(above, t) > 0.3 for t in text_rects):
                # text sits on the line (underlined heading) -> not a blank
                continue
            label = _label_for(spans, above)
            kind = _type_for_label(label, req.detect_dates, req.detect_signatures)
            cands.append((above, kind, label, "line", 0.7 if label else 0.45))
            continue
        if r.width < 6 or r.height < 6:
            continue
        if r.width > unrot_page.width * 0.85 and r.height > unrot_page.height * 0.6:
            continue  # page frame
        is_box = any(it[0] == "re" for it in d["items"]) or (len(d["items"]) >= 4 and d.get("closePath"))
        if not is_box:
            continue
        inside = [t for t in text_rects if _overlap(r, t) > 0.5 and t.get_area() < r.get_area()]
        if inside:
            continue  # bordered paragraph / table cell with content
        if req.detect_checkboxes and r.width <= 22 and r.height <= 22 and abs(r.width - r.height) <= 3:
            # checkbox label sits to the right
            label = ""
            for s in spans:
                sb = pymupdf.Rect(s["bbox"])
                if sb.x0 >= r.x1 - 1 and sb.x0 - r.x1 < 20 and sb.y0 < r.y1 and sb.y1 > r.y0:
                    label = _LABEL_NOISE.sub("", s["text"].strip())
                    break
            cands.append((r, "checkbox", label, "box", 0.8))
            continue
        if r.width >= 30 and r.height >= 10:
            label = _label_for(spans, r)
            kind: ProposalType = "multiline"
            if r.height <= 40:
                kind = _type_for_label(label, req.detect_dates, req.detect_signatures)
            cands.append((r, kind, label, "box", 0.75 if label else 0.5))

    # 2. underscore runs and date patterns inside text
    for s in spans:
        text = s["text"]
        for m in _UNDERSCORES.finditer(text):
            chars = s["chars"][m.start() : m.end()]
            run = pymupdf.Rect(chars[0]["bbox"])
            for c in chars[1:]:
                run |= pymupdf.Rect(c["bbox"])
            h = max(s["size"] * 1.4, 14)
            rect = pymupdf.Rect(run.x0, run.y1 - h, run.x1, run.y1 + 1)
            label = _LABEL_NOISE.sub("", text[: m.start()]).strip() or _label_for(spans, rect)
            kind = _type_for_label(label, req.detect_dates, req.detect_signatures)
            cands.append((rect, kind, label, "underscores", 0.85 if label else 0.6))
        if req.detect_dates:
            for m in _DATE_PATTERN.finditer(text):
                chars = s["chars"][m.start() : m.end()]
                if not chars:
                    continue
                run = pymupdf.Rect(chars[0]["bbox"])
                for c in chars[1:]:
                    run |= pymupdf.Rect(c["bbox"])
                rect = pymupdf.Rect(run.x0 - 2, run.y0 - 2, run.x1 + 2, run.y1 + 2)
                label = _LABEL_NOISE.sub("", text[: m.start()]).strip() or _label_for(spans, rect) or "date"
                cands.append((rect, "date", label, "pattern", 0.7))

    # 3. "Label:" with blank space after it
    for s in spans:
        text = s["text"].rstrip()
        if not text.endswith(":") or len(text) < 2 or "_" in text:
            continue
        sb = pymupdf.Rect(s["bbox"])
        label = _LABEL_NOISE.sub("", text).strip()
        # the blank runs to the next text on the same line, or to the right margin
        right = unrot_page.x1 - 36
        for o in spans:
            ob = pymupdf.Rect(o["bbox"])
            if ob.x0 > sb.x1 + 2 and ob.y0 < sb.y1 and ob.y1 > sb.y0:
                right = min(right, ob.x0 - 4)
        if right - sb.x1 < 40:
            continue
        rect = pymupdf.Rect(sb.x1 + 4, sb.y0 - 2, min(right, sb.x1 + 260), sb.y1 + 2)
        kind = _type_for_label(label, req.detect_dates, req.detect_signatures)
        if kind == "signature":
            rect = pymupdf.Rect(rect.x0, rect.y1 - 36, rect.x1, rect.y1)
        cands.append((rect, kind, label, "label", 0.5))

    # dedupe: prefer drawn geometry / underscores over inferred label blanks
    priority = {"box": 0, "line": 1, "underscores": 1, "pattern": 2, "label": 3}
    cands.sort(key=lambda c: (priority[c[3]], -c[4]))
    kept: list[tuple[pymupdf.Rect, ProposalType, str, str, float]] = []
    for c in cands:
        if any(_overlap(c[0], k[0]) > 0.25 for k in kept):
            continue
        if any(_overlap(c[0], t) > 0.6 for t in text_rects) and c[3] in ("label", "line"):
            continue
        kept.append(c)
    kept.sort(key=lambda c: (round(c[0].y0 / 4), c[0].x0))

    used: dict[str, int] = {}
    out: list[dict[str, Any]] = []
    for rect, kind, label, source, conf in kept:
        base = _slug(label, kind)
        used[base] = used.get(base, 0) + 1
        name = base if used[base] == 1 else f"{base}_{used[base]}"
        out.append(
            {
                "page": page.number + 1,
                "rect": [round(v, 2) for v in disp_list(page, rect)],
                "type": kind,
                "suggested_name": name,
                "label": label,
                "source": source,
                "confidence": conf,
            }
        )
    return out


def _detect(doc: pymupdf.Document, req: DetectRequest) -> list[dict[str, Any]]:
    try:
        idx = parse_page_spec(req.pages or "all", doc.page_count)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    proposals: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    for i in idx:
        for p in detect_fields_on_page(doc[i], req):
            base = p["suggested_name"]
            seen[base] = seen.get(base, 0) + 1
            if seen[base] > 1:
                p["suggested_name"] = f"{base}_p{p['page']}"
            proposals.append(p)
    return proposals


@router.post("/detect", response_model=ToolResult)
def detect_fields(req: DetectRequest):
    """Propose form fields for a flat PDF (no file is written; apply with ``/detect/apply``)."""
    doc = open_pdf(req.file_id, req.password)
    try:
        if doc.is_form_pdf and any(True for p in doc for _ in p.widgets()):
            warnings = ["This PDF already has form fields; proposals may overlap them."]
        else:
            warnings = []
        proposals = _detect(doc, req)
    finally:
        doc.close()
    return ToolResult(data={"count": len(proposals), "proposals": proposals}, warnings=warnings)


class DetectApplyRequest(DetectRequest):
    proposals: list[Proposal] | None = None
    font_size: float = Field(default=10, ge=0, le=72)
    date_format: str = "mm/dd/yyyy"


@router.post("/detect/apply", response_model=ToolResult)
def apply_detected(req: DetectApplyRequest):
    """Create fields from proposals (or from a fresh detection when none are given)."""
    if req.proposals is None:
        doc = open_pdf(req.file_id, req.password)
        try:
            proposals = [Proposal.model_validate(p) for p in _detect(doc, req)]
        finally:
            doc.close()
    else:
        proposals = req.proposals
    if not proposals:
        raise HTTPException(status_code=400, detail="No fillable areas were detected")
    fields: list[NewField] = []
    for p in proposals:
        kind = "text" if p.type == "multiline" else p.type
        fields.append(
            NewField(
                type=kind,  # type: ignore[arg-type]
                name=p.suggested_name,
                page=p.page,
                rect=p.rect,
                multiline=p.type == "multiline",
                font_size=req.font_size,
                tooltip=p.label or None,
                date_format=req.date_format,
                border_color="#9ca3af" if kind != "signature" else None,
                fill_color=None if kind in ("checkbox", "signature") else "#f3f4f6",
            )
        )
    res = _basic_add_fields(AddFieldsRequest(file_id=req.file_id, password=req.password, fields=fields))
    res.data["proposals"] = [p.model_dump() for p in proposals]
    return res


def collect_values_pro(doc: pymupdf.Document) -> dict[str, Any]:
    """:func:`forms.collect_values` plus multi-select list boxes, whose ``/V`` is an array of
    strings (PyMuPDF reports those as an empty string)."""
    values = collect_values(doc)
    for page in doc:
        for w in page.widgets():
            if w.field_type != pymupdf.PDF_WIDGET_TYPE_LISTBOX:
                continue
            t, v = _inherited(doc, w.xref, "V")
            if t == "array":
                values[w.field_name] = _array_strings(v)
    return values


def _array_strings(tok: str) -> list[str]:
    from .forms import _decode_pdf_string

    raw = tok.encode("latin-1", "replace")
    return [_decode_pdf_string(t) for t in _FDF_ITEM.findall(raw)]


# ---- data formats: FDF / XFDF / XML / CSV / JSON --------------------------------------------------

DataFormat = Literal["fdf", "xfdf", "xml", "csv", "json", "txt"]
_XML_NAME = re.compile(r"[^A-Za-z0-9_.\-]")


def _txt_cell(v: Any) -> str:
    """One tab-delimited cell: tabs and line breaks inside a value would split the row, so they
    become spaces (Acrobat's tab-delimited export does the same)."""
    if isinstance(v, bool):
        s = "Yes" if v else "Off"
    elif isinstance(v, list):
        s = "; ".join(str(x) for x in v)
    else:
        s = "" if v is None else str(v)
    return re.sub(r"[\t\r\n]+", " ", s)


def build_txt(values: dict[str, Any]) -> bytes:
    """Acrobat's tab-delimited text: a header row of field names, then one row of values."""
    header = "\t".join(_txt_cell(k) for k in values)
    row = "\t".join(_txt_cell(v) for v in values.values())
    return (header + "\r\n" + row + "\r\n").encode("utf-8-sig")


def parse_txt(data: bytes, row: int = 1) -> dict[str, Any]:
    """Read a tab-delimited file: the first line names the fields, ``row`` (1 = the first line
    after the header) holds the values. Blank lines are skipped."""
    text = data.decode("utf-8-sig", "replace")
    lines = [ln for ln in re.split(r"\r\n|\n|\r", text) if ln.strip()]
    if not lines:
        return {}
    header = lines[0].split("\t")
    rows = lines[1:]
    if not rows:
        raise HTTPException(status_code=422, detail="The text file has a header row but no data rows")
    if row < 1 or row > len(rows):
        raise HTTPException(
            status_code=422, detail=f"Row {row} does not exist; the file has {len(rows)} data row(s)"
        )
    cells = rows[row - 1].split("\t")
    values: dict[str, Any] = {}
    for i, name in enumerate(header):
        name = name.strip()
        if name:
            values[name] = cells[i] if i < len(cells) else ""
    return values


def txt_row_count(data: bytes) -> int:
    text = data.decode("utf-8-sig", "replace")
    return max(0, len([ln for ln in re.split(r"\r\n|\n|\r", text) if ln.strip()]) - 1)


def _looks_tab_delimited(data: bytes) -> bool:
    first = data.removeprefix(b"\xef\xbb\xbf").split(b"\n", 1)[0]
    return b"\t" in first and not first.lstrip().startswith((b"{", b"<", b"%"))


def build_xml(values: dict[str, Any]) -> bytes:
    """Acrobat-style XML export: one element per field, named after the field (``xfdf:original`` keeps
    the exact name when it is not a valid XML tag)."""
    root = ET.Element("fields", {"xmlns:xfdf": "http://ns.adobe.com/xfdf-transition/"})
    for k, v in values.items():
        tag = _XML_NAME.sub("_", k) or "field"
        if tag[0].isdigit() or tag[0] in ".-":
            tag = "_" + tag
        attrs = {} if tag == k else {"xfdf:original": k}
        el = ET.SubElement(root, tag, attrs)
        if isinstance(v, bool):
            el.text = "Yes" if v else "Off"
        elif isinstance(v, list):
            el.text = ", ".join(str(x) for x in v)
        else:
            el.text = "" if v is None else str(v)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


def parse_xml(data: bytes) -> dict[str, Any]:
    root = ET.fromstring(data)
    tag = root.tag.split("}")[-1]
    if tag == "xfdf":
        from .forms import parse_xfdf

        return parse_xfdf(data)
    values: dict[str, Any] = {}
    for el in root:
        name = el.get("{http://ns.adobe.com/xfdf-transition/}original") or el.get("name") or el.tag.split("}")[-1]
        values[name] = (el.text or "").strip()
    return values


def _pdf_name_value(tok: str) -> str:
    """Decode ``#xx`` escapes in a PDF name token (``/Yes`` -> ``Yes``)."""
    return re.sub(r"#([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), tok.lstrip("/"))


def build_fdf_pro(values: dict[str, Any], on_states: dict[str, str], pdf_name: str) -> bytes:
    """``%FDF-1.2`` with typed values: check boxes as names (``/V /Yes`` or ``/V /Off``, which is
    what Acrobat writes and expects), multi-select list boxes as arrays, everything else as strings."""
    rows = []
    for k, v in values.items():
        if isinstance(v, bool):
            on = on_states.get(k) or "Yes"
            val = "/" + re.sub(r"[^A-Za-z0-9_.\-]", lambda m: f"#{ord(m.group(0)):02X}", on if v else "Off")
        elif isinstance(v, list):
            val = "[" + " ".join(_pdf_string(x) for x in v) + "]"
        else:
            val = _pdf_string(v)
        rows.append(f"<< /T {_pdf_string(k)} /V {val} >>")
    fields = "\n".join(rows)
    body = (
        "%FDF-1.2\n%\xe2\xe3\xcf\xd3\n"
        "1 0 obj\n"
        f"<< /FDF << /Fields [\n{fields}\n] /F {_pdf_string(pdf_name)} >> >>\n"
        "endobj\n"
        "trailer\n"
        "<< /Root 1 0 R >>\n"
        "%%EOF\n"
    )
    return body.encode("latin-1", "replace")


_FDF_ARRAY = re.compile(rb"/T\s*(\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]*>)\s*/V\s*\[(.*?)\]", re.S)
_FDF_NAME_VALUE = re.compile(rb"/T\s*(\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]*>)\s*/V\s*(/[^\s/>\]\[()<]+)")
_FDF_ITEM = re.compile(rb"\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]*>|/[^\s/>\]\[()<]+")


def parse_fdf_pro(data: bytes) -> dict[str, Any]:
    """forms.parse_fdf plus array values (multi-select list boxes) and ``#xx`` name escapes."""
    from .forms import _decode_pdf_string, parse_fdf

    values = parse_fdf(data)
    for m in _FDF_NAME_VALUE.finditer(data):
        if b"#" in m.group(2):
            values[_decode_pdf_string(m.group(1))] = _pdf_name_value(m.group(2).decode("latin-1"))
    for m in _FDF_ARRAY.finditer(data):
        items = [_decode_pdf_string(t) for t in _FDF_ITEM.findall(m.group(2))]
        values[_decode_pdf_string(m.group(1))] = items
    return values


def _looks_binary(data: bytes) -> bool:
    """Text data files have no NUL bytes and almost no C0 control characters."""
    sample = data[:4096]
    if b"\x00" in sample:
        return True
    ctrl = sum(1 for b in sample if b < 32 and b not in (9, 10, 13, 12))
    return ctrl > max(2, len(sample) // 100)


def parse_any_form_data(data: bytes, name: str, row: int = 1) -> dict[str, Any]:
    """Auto-detect FDF / XFDF / Acrobat XML / CSV / JSON / tab-delimited text and return
    ``{field: value}``. ``row`` picks the data row of a tab-delimited file (1 = first)."""
    head = data.removeprefix(b"\xef\xbb\xbf").lstrip()[:200]
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if not head.startswith(b"%PDF") and _is_txt_source(data, name):
        if _looks_binary(data):
            raise HTTPException(status_code=422, detail=f"{name}: not a form data file (FDF/XFDF/XML/CSV/JSON/TXT)")
        return parse_txt(data, row)
    if head.startswith(b"%PDF"):
        raise HTTPException(status_code=422, detail=f"{name}: is a PDF, not a form data file (FDF/XFDF/XML/CSV/JSON)")
    if not head.startswith(b"%FDF") and _looks_binary(data):
        raise HTTPException(status_code=422, detail=f"{name}: not a form data file (FDF/XFDF/XML/CSV/JSON)")
    if head.startswith(b"%FDF") or (ext == "fdf" and not head.startswith(b"<")):
        return parse_fdf_pro(data)
    if head.startswith(b"<") or ext in ("xml", "xfdf"):
        try:
            return parse_xml(data)
        except ET.ParseError as e:
            raise HTTPException(status_code=422, detail=f"{name}: not valid XML ({e})") from e
    try:
        return parse_form_data(data, name)
    except (ValueError, ET.ParseError) as e:
        raise HTTPException(status_code=422, detail=f"{name}: could not parse form data ({e})") from e


class ExportProRequest(BaseModel):
    file_id: str
    password: str | None = None
    format: DataFormat = "fdf"


@router.post("/export", response_model=ToolResult)
def export_pro(req: ExportProRequest):
    """Export field values as FDF, XFDF, XML, CSV or JSON."""
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        values = collect_values_pro(doc)
        on_states = {
            w.field_name: str(w.on_state())
            for p in doc
            for w in p.widgets()
            if w.field_type == pymupdf.PDF_WIDGET_TYPE_CHECKBOX and w.on_state()
        }
    finally:
        doc.close()
    if not values:
        raise HTTPException(status_code=400, detail="This PDF has no form fields to export")
    if req.format == "fdf":
        data, ctype = build_fdf_pro(values, on_states, sf.name), "application/vnd.fdf"
    elif req.format == "xfdf":
        data, ctype = build_xfdf(values, sf.name), "application/vnd.adobe.xfdf"
    elif req.format == "xml":
        data, ctype = build_xml(values), "application/xml"
    elif req.format == "csv":
        data, ctype = build_csv(values), "text/csv"
    elif req.format == "txt":
        data, ctype = build_txt(values), "text/plain"
    else:
        data, ctype = json.dumps(values, indent=2, ensure_ascii=False).encode("utf-8"), "application/json"
    out = store.save_bytes(data, with_suffix(sf.name, "-data", "." + req.format), ctype)
    return ToolResult(outputs=[file_out(out)], data={"format": req.format, "count": len(values), "fields": values})


def _truthy(v: Any) -> bool:
    return v is True or str(v).strip().lower() in ("yes", "on", "true", "1", "checked", "x")


def _set_multi_choice(doc: pymupdf.Document, ws: list[pymupdf.Widget], vals: list[str], opts: list) -> None:
    """Select several list box options: ``/V`` becomes an array of strings and ``/I`` the sorted
    option indices (PyMuPDF's ``field_value`` only accepts one string)."""
    fx = _field_xref(doc, ws[0].xref)
    if not _get_int(doc, fx, "Ff") & FF_MULTISELECT:
        raise ValueError("this list box does not allow multiple selections")
    labels = [o[1] if isinstance(o, (list, tuple)) else o for o in opts]
    exports = [o[0] if isinstance(o, (list, tuple)) else o for o in opts]
    idx = sorted({(exports.index(v) if v in exports else labels.index(v)) for v in vals if v in exports or v in labels})
    doc.xref_set_key(fx, "V", "[" + " ".join(_pdf_string(v) for v in vals) + "]")
    doc.xref_set_key(fx, "I", "[" + " ".join(str(i) for i in idx) + "]" if idx else "null")


def fill_typed(doc: pymupdf.Document, values: dict[str, Any]) -> tuple[int, list[str], list[str]]:
    """Fill values respecting each field's type: checkbox on-states, radio exports, choice options."""
    wmap = _widget_map(doc)
    filled, missing, warnings = 0, [], []
    for name, value in values.items():
        ws = wmap.get(name)
        if not ws:
            missing.append(name)
            continue
        kind = ws[0].field_type
        try:
            if kind == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
                for w in ws:
                    on = w.on_state()
                    w.field_value = on if (str(value) == on or _truthy(value)) else False
                    w.update()
            elif kind == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
                for w in ws:
                    w.field_value = w.on_state() == str(value)
                    w.update()
            elif kind in (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX):
                opts = list(ws[0].choice_values or [])
                vals = value if isinstance(value, list) else [value]
                vals = [str(v) for v in vals]
                if opts and ws[0].field_type == pymupdf.PDF_WIDGET_TYPE_LISTBOX:
                    unknown = [v for v in vals if v not in opts]
                    if unknown:
                        warnings.append(f"{name}: not among the options: {', '.join(unknown)}")
                if kind == pymupdf.PDF_WIDGET_TYPE_LISTBOX and len(vals) > 1:
                    _set_multi_choice(doc, ws, vals, opts)
                else:
                    for w in ws:
                        w.field_value = vals[0] if vals else ""
                        w.update()
            elif kind in (pymupdf.PDF_WIDGET_TYPE_BUTTON, pymupdf.PDF_WIDGET_TYPE_SIGNATURE):
                warnings.append(f"{name}: buttons and signature fields cannot be filled with data")
                continue
            else:
                for w in ws:
                    w.field_value = "" if value is None else str(value)
                    w.update()
            filled += 1
        except Exception as e:  # noqa: BLE001
            warnings.append(f"{name}: {e}")
    if missing:
        warnings.append("unknown fields: " + ", ".join(missing))
    return filled, missing, warnings


class ImportProRequest(BaseModel):
    file_id: str
    password: str | None = None
    data_file_id: str
    flatten: bool = False
    regenerate_barcodes: bool = True
    row: int = Field(default=1, ge=1, description="Tab-delimited text: the data row to import (1 = first)")


@router.post("/import", response_model=ToolResult)
def import_pro(req: ImportProRequest):
    """Fill a form from an FDF / XFDF / XML / CSV / JSON / tab-delimited file (format auto-detected)."""
    dsf = store.get(req.data_file_id)
    raw = dsf.fs_path.read_bytes()
    values = parse_any_form_data(raw, dsf.name, req.row)
    if not values:
        raise HTTPException(status_code=422, detail=f"{dsf.name}: no field values found")
    doc = open_pdf(req.file_id, req.password)
    sf = store.get(req.file_id)
    try:
        filled, missing, warnings = fill_typed(doc, values)
        has_barcodes = _has_barcodes(doc)
        new_values = collect_values_pro(doc) if has_barcodes else {}
        if req.flatten:
            doc.bake(annots=False, widgets=True)
        out = save_doc(doc, with_suffix(sf.name, "-filled"))
    finally:
        doc.close()
    if has_barcodes and req.regenerate_barcodes and not req.flatten:
        render_barcode_widgets(out.fs_path, new_values)
        out = store.register_output(out.file_id, out.fs_path, "application/pdf")
    return ToolResult(
        outputs=[file_out(out)],
        data={
            "filled": filled,
            "missing": missing,
            "source_format": dsf.name.rsplit(".", 1)[-1],
            **({"row": req.row, "rows": txt_row_count(raw)} if _is_txt_source(raw, dsf.name) else {}),
        },
        warnings=warnings,
    )


def _is_txt_source(data: bytes, name: str) -> bool:
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if ext in ("txt", "tab", "tsv"):
        return True
    return ext not in ("csv", "json", "xml", "xfdf", "fdf") and _looks_tab_delimited(data)


# ---- "Enable Reader saving" (Acrobat: Extend features in Adobe Reader) --------------------------

READER_NOTES = [
    "Adobe Acrobat Reader (version XI and later) and other modern viewers let anyone fill in and "
    "save an AcroForm without special usage rights, so no Adobe signature is needed.",
    "Old usage-rights signatures (/Perms /UR3) become invalid as soon as a file is changed and then "
    "make Reader disable saving or show an error, so they are removed.",
]


class ReaderEnableRequest(BaseModel):
    file_id: str
    password: str | None = None


def _bool_obj(v: Any) -> bool:
    try:
        return bool(v)
    except Exception:  # noqa: BLE001
        return False


@router.post("/reader-enable", response_model=ToolResult)
def reader_enable(req: ReaderEnableRequest):
    """Make a form savable in Reader: drop stale usage rights, build missing field appearances."""
    import pikepdf

    from ..pdfutil import require_pdf

    sf = require_pdf(req.file_id)
    try:
        pdf = pikepdf.open(sf.fs_path, password=req.password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except pikepdf.PdfError as e:
        raise HTTPException(status_code=400, detail=f"Could not open {sf.name}: {e}") from e
    with pdf:
        notes = list(READER_NOTES)
        if pdf.is_encrypted:
            allow = pdf.allow
            if not (pdf.owner_password_matched or allow.modify_form or allow.modify_annotation):
                raise HTTPException(
                    status_code=403,
                    detail="The document's security settings do not allow filling in form fields. "
                    "Open it with the owner (permissions) password or remove the security first.",
                )
            notes.append("The document stays encrypted with its current security settings.")
        root = pdf.Root
        acro = root.get("/AcroForm")
        fields = acro.get("/Fields") if isinstance(acro, pikepdf.Dictionary) else None
        if not isinstance(fields, pikepdf.Array) or len(fields) == 0:
            raise HTTPException(status_code=400, detail="This PDF has no form fields to enable")
        signed = 0
        widgets_missing_ap = 0
        for page in pdf.pages:
            for annot in page.obj.get("/Annots") or []:
                if not isinstance(annot, pikepdf.Dictionary) or annot.get("/Subtype") != pikepdf.Name.Widget:
                    continue
                node, ft, v = annot, annot.get("/FT"), annot.get("/V")
                depth = 0
                while (ft is None or v is None) and isinstance(node.get("/Parent"), pikepdf.Dictionary) and depth < 32:
                    node = node.Parent
                    ft = ft if ft is not None else node.get("/FT")
                    v = v if v is not None else node.get("/V")
                    depth += 1
                if ft == pikepdf.Name.Sig and isinstance(v, pikepdf.Dictionary):
                    signed += 1
                ap = annot.get("/AP")
                if ft != pikepdf.Name.Sig and not (isinstance(ap, pikepdf.Dictionary) and "/N" in ap):
                    widgets_missing_ap += 1
        if signed:
            raise HTTPException(
                status_code=409,
                detail=f"This PDF has {signed} digital signature(s); changing it would invalidate them. "
                "Reader can already fill and save it as it is.",
            )
        removed: list[str] = []
        perms = root.get("/Perms")
        if isinstance(perms, pikepdf.Dictionary):
            for k in ("/UR3", "/UR"):
                if k in perms:
                    del perms[k]
                    removed.append(k[1:])
            if "/DocMDP" in perms:
                notes.append("The certification (DocMDP) entry was kept; it controls which changes are allowed.")
            if not perms.keys():
                del root["/Perms"]
        if removed:
            notes.append("Removed the stale usage-rights entry: " + ", ".join(removed) + ".")
        else:
            notes.append("The file carried no usage-rights signature.")
        need = _bool_obj(acro.get("/NeedAppearances"))
        generated = False
        if need or widgets_missing_ap:
            acro.NeedAppearances = True
            try:
                pdf.generate_appearance_streams()
                generated = True
            finally:
                if "/NeedAppearances" in acro:
                    del acro["/NeedAppearances"]
            notes.append(
                "Generated field appearances"
                + (" (the form relied on NeedAppearances, which makes Reader ask to save on open)" if need else "")
                + "."
            )
        if "/XFA" in acro:
            notes.append(
                "The form also has an XFA layer; Reader fills XFA forms only in Acrobat-compatible viewers. "
                "Flatten or remove XFA for the widest support."
            )
        file_id, path = store.output_path(with_suffix(sf.name, "-reader"))
        pdf.save(path, encryption=True if pdf.is_encrypted else None)
        n = len(pdf.pages)
    out = store.register_output(file_id, path, "application/pdf")
    return ToolResult(
        outputs=[file_out(out, n)],
        data={
            "removed_usage_rights": removed,
            "generated_appearances": generated,
            "had_need_appearances": need,
            "widgets_missing_appearance": widgets_missing_ap,
            "notes": notes,
        },
        warnings=[],
    )


# ---- responses: merge many filled forms into one table ------------------------------------------


class MergeResponsesRequest(BaseModel):
    file_ids: list[str] = Field(min_length=1)
    password: str | None = None
    output: Literal["csv", "xlsx", "json"] = "csv"
    include_filename: bool = True
    include_submit_time: bool = True


def _cell(v: Any) -> Any:
    if isinstance(v, bool):
        return "Yes" if v else "Off"
    if isinstance(v, list):
        return "; ".join(str(x) for x in v)
    return "" if v is None else v


def _xlsx_safe(v: Any) -> Any:
    """openpyxl refuses C0 control characters (e.g. the vertical tab Word pastes); drop them."""
    if isinstance(v, str):
        from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

        return ILLEGAL_CHARACTERS_RE.sub("", v)
    return v


def _unique_column(base: str, taken: list[str]) -> str:
    name = base
    while name in taken:
        name = "_" + name
    return name


def _response_row(sf: StoredFile, password: str | None) -> tuple[dict[str, Any], str | None]:
    """``(values, submit_time)`` for one filled PDF or one FDF/XFDF/XML/CSV/JSON data file."""
    with sf.fs_path.open("rb") as f:
        head = f.read(16)
    if head.startswith(b"%PDF"):
        doc = open_pdf(sf.file_id, password)
        try:
            values = collect_values_pro(doc)
            when = _pdf_date_to_iso(doc.metadata.get("modDate") or doc.metadata.get("creationDate"))
        finally:
            doc.close()
        return values, when or _upload_time(sf)
    return parse_any_form_data(sf.fs_path.read_bytes(), sf.name), _upload_time(sf)


def _upload_time(sf: StoredFile) -> str:
    """Fallback submit time: when the file reached AM PDF Editor (PDFs filled by tools carry no ModDate)."""
    return _dt.datetime.fromtimestamp(sf.created_at, _dt.UTC).replace(microsecond=0).isoformat()


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(v: Any) -> Any:
    """Neutralise spreadsheet formula injection in text that came from form respondents."""
    if isinstance(v, str) and v.startswith(_FORMULA_START):
        try:
            float(v)
            return v  # a plain negative / signed number
        except ValueError:
            return "'" + v
    return v


def build_response_table(
    rows: list[dict[str, Any]], header: list[str], output: str, stem: str = "form-responses", sheet: str = "Responses"
) -> tuple[bytes, str, str]:
    """Serialise response rows as ``(bytes, content type, file name)`` in csv, xlsx or json."""
    if output == "json":
        data = json.dumps([{c: r.get(c, "") for c in header} for r in rows], indent=2, ensure_ascii=False).encode()
        return data, "application/json", f"{stem}.json"
    if output == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow([_csv_safe(c) for c in header])
        for r in rows:
            w.writerow([_csv_safe(r.get(c, "")) for c in header])
        return buf.getvalue().encode("utf-8-sig"), "text/csv", f"{stem}.csv"
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = sheet[:31]
    ws.append([_xlsx_safe(c) for c in header])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F2937")
        cell.alignment = Alignment(vertical="center")
    for r in rows:
        ws.append([_xlsx_safe(_csv_safe(r.get(c, ""))) for c in header])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, c in enumerate(header, start=1):
        longest = max([len(str(c))] + [len(str(r.get(c, ""))) for r in rows])
        ws.column_dimensions[get_column_letter(i)].width = min(60, max(10, longest + 2))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"{stem}.xlsx"


@router.post("/responses/merge", response_model=ToolResult)
def merge_responses(req: MergeResponsesRequest):
    """One row per filled form (PDF or FDF/XFDF/XML/CSV/JSON); columns are the union of field names."""
    parsed: list[tuple[str, str | None, dict[str, Any]]] = []
    columns: list[str] = []
    warnings: list[str] = []
    for fid in req.file_ids:
        sf = store.get(fid)
        try:
            values, when = _response_row(sf, req.password)
        except HTTPException as e:
            warnings.append(f"{sf.name}: {e.detail}")
            continue
        if not values:
            warnings.append(f"{sf.name}: no form fields")
            continue
        parsed.append((sf.name, when, {k: _cell(v) for k, v in values.items()}))
        for k in values:
            if k not in columns:
                columns.append(k)
    if not parsed:
        raise HTTPException(status_code=400, detail="None of the files contained form data")
    # metadata columns never overwrite a form field that happens to be called "file" / "submitted"
    file_col = _unique_column("file", columns) if req.include_filename else None
    taken = columns + ([file_col] if file_col else [])
    time_col = _unique_column("submitted", taken) if req.include_submit_time else None
    meta = [c for c in (file_col, time_col) if c]
    rows: list[dict[str, Any]] = []
    for fname, when, vals in parsed:
        row: dict[str, Any] = dict(vals)
        if file_col:
            row[file_col] = fname
        if time_col:
            row[time_col] = when or ""
        rows.append(row)
    header = meta + columns
    data, ctype, fname = build_response_table(rows, header, req.output)
    out = store.save_bytes(data, fname, ctype)
    return ToolResult(
        outputs=[file_out(out)],
        data={"responses": len(rows), "fields": len(columns), "columns": header},
        warnings=warnings,
    )
