"""PDF standards: conformance checking (PDF/A, PDF/X, PDF/UA, PDF/E), PDF/X output, PDF/UA and
PDF/E declaration, and output-intent management.

PDF/A *conversion* already exists in convert.py (``POST /api/convert/pdf-to-pdfa``, Ghostscript or
ocrmypdf); this module only checks PDF/A and does not duplicate the converter.

How conformance is claimed
    A PDF claims a standard through identification properties in its XMP metadata stream
    (``/Root /Metadata``): ``pdfaid:part`` + ``pdfaid:conformance`` (PDF/A), ``pdfxid:GTS_PDFXVersion``
    (PDF/X-4), ``pdfuaid:part`` (PDF/UA), ``pdfe:ISO_PDFEVersion`` (PDF/E). PDF/X-1a and X-3 use the
    ``/GTS_PDFXVersion`` key of the document information dictionary instead.

How the checker works
    Everything is read with pikepdf at the object level, never by rendering: one pass over every
    object in the file (fonts, images, ExtGStates, actions, file specifications, streams and their
    filters), one pass over each page (boxes, annotations, content-stream operators for colour use
    and marked content) and a walk of the logical structure tree. Rules are then evaluated per
    standard and reported as ``{standard, id, status, message, hits, source}``. When a ``verapdf``
    executable is available (PATH or ``FOLIO_VERAPDF_BIN``) its machine-readable report is merged in
    and is authoritative for the standards it covers (PDF/A and PDF/UA).
"""

from __future__ import annotations

import datetime as _dt
import io
import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pikepdf
from fastapi import APIRouter, HTTPException, Query
from lxml import etree
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..jobs import jobs
from ..pdfutil import file_out, find_binary, require_pdf, run, with_suffix
from ..schemas import JobOut, ToolResult
from ..storage import store

router = APIRouter(prefix="/api/standards", tags=["standards"])

# ---- plan gating (merged into app.plans by the router loader) -------------------------------

TOOL_TIERS: dict[str, str] = {
    "check-standards": "plus",
    "pdf-to-pdfx": "pro",
    "declare-pdfua": "pro",
    "declare-pdfe": "pro",
    "set-output-intent": "pro",
}
TOOL_LABELS: dict[str, str] = {
    "check-standards": "Standards compliance check",
    "pdf-to-pdfx": "PDF to PDF/X",
    "declare-pdfua": "Declare PDF/UA",
    "declare-pdfe": "Declare PDF/E",
    "set-output-intent": "Set output intent",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/standards/check"): "check-standards",
    ("POST", "/api/standards/pdfx"): "pdf-to-pdfx",
    ("POST", "/api/standards/pdfua/declare"): "declare-pdfua",
    ("POST", "/api/standards/pdfe/declare"): "declare-pdfe",
    ("POST", "/api/standards/output-intent"): "set-output-intent",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = {"check-standards"}
FEATURES: dict[str, list[str]] = {
    "plus": ["PDF/A, PDF/X, PDF/UA and PDF/E compliance checker (uses veraPDF when installed)"],
    "pro": ["PDF/X-1a, X-3 and X-4 output with ICC output intents, PDF/UA and PDF/E declaration"],
}


class StandardsSettings(BaseSettings):
    """Optional binaries and colour profiles (``FOLIO_GS_BIN``, ``FOLIO_VERAPDF_BIN``, ``FOLIO_ICC_DIR``)."""

    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    gs_bin: str = ""
    verapdf_bin: str = ""
    icc_dir: str = ""
    verapdf_timeout: int = 300


std_settings = StandardsSettings()

# ---- namespaces / constants -----------------------------------------------------------------

NS = {
    "dc": "http://purl.org/dc/elements/1.1/",
    "pdf": "http://ns.adobe.com/pdf/1.3/",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "pdfaid": "http://www.aiim.org/pdfa/ns/id/",
    "pdfuaid": "http://www.aiim.org/pdfua/ns/id/",
    "pdfxid": "http://www.npes.org/pdfx/ns/id/",
    "pdfx": "http://ns.adobe.com/pdfx/1.3/",
    "pdfe": "http://www.aiim.org/pdfe/ns/id/",
}
etree.register_namespace("pdfe", NS["pdfe"])  # pikepdf knows the others already


def _q(name: str) -> str:
    """``"pdfaid:part"`` -> Clark notation ``"{http://www.aiim.org/pdfa/ns/id/}part"``."""
    prefix, local = name.split(":", 1)
    return f"{{{NS[prefix]}}}{local}"


StandardId = Literal[
    "auto",
    "pdfa-1a",
    "pdfa-1b",
    "pdfa-2a",
    "pdfa-2b",
    "pdfa-2u",
    "pdfa-3a",
    "pdfa-3b",
    "pdfa-3u",
    "pdfx-1a",
    "pdfx-3",
    "pdfx-4",
    "pdfua-1",
    "pdfe-1",
]

STANDARD_LABELS: dict[str, str] = {
    "pdfa-1a": "PDF/A-1a",
    "pdfa-1b": "PDF/A-1b",
    "pdfa-2a": "PDF/A-2a",
    "pdfa-2b": "PDF/A-2b",
    "pdfa-2u": "PDF/A-2u",
    "pdfa-3a": "PDF/A-3a",
    "pdfa-3b": "PDF/A-3b",
    "pdfa-3u": "PDF/A-3u",
    "pdfx-1a": "PDF/X-1a",
    "pdfx-3": "PDF/X-3",
    "pdfx-4": "PDF/X-4",
    "pdfua-1": "PDF/UA-1",
    "pdfe-1": "PDF/E-1",
}
DEFAULT_AUTO = ["pdfa-2b", "pdfx-4", "pdfua-1"]
VERAPDF_FLAVOURS = {
    "pdfa-1a": "1a",
    "pdfa-1b": "1b",
    "pdfa-2a": "2a",
    "pdfa-2b": "2b",
    "pdfa-2u": "2u",
    "pdfa-3a": "3a",
    "pdfa-3b": "3b",
    "pdfa-3u": "3u",
    "pdfua-1": "ua1",
}

PDFX_VERSION = {"x-1a": "PDF/X-1a:2003", "x-3": "PDF/X-3:2003", "x-4": "PDF/X-4"}
PDFX_LEVEL = {"x-1a": "1.4", "x-3": "1.4", "x-4": "1.6"}

# Built-in output-intent descriptions. Only sRGB ships with Folio (generated by LittleCMS);
# the CMYK printing conditions need their ICC file in FOLIO_ICC_DIR.
INTENT_PRESETS: dict[str, dict[str, str]] = {
    "sRGB": {
        "identifier": "sRGB IEC61966-2.1",
        "condition": "sRGB IEC61966-2.1",
        "info": "sRGB IEC61966-2.1",
        "registry": "http://www.color.org",
    },
    "FOGRA39": {
        "identifier": "FOGRA39",
        "condition": "Coated FOGRA39 (ISO 12647-2:2004)",
        "info": "Offset printing, ISO 12647-2:2004/Amd 1, paper type 1 or 2 (coated art), 115 g/m2",
        "registry": "http://www.color.org",
    },
    "SWOP": {
        "identifier": "CGATS TR 001",
        "condition": "U.S. Web Coated (SWOP) v2",
        "info": "SWOP (Publication) Grade 1 Paper, CGATS TR 001-1995",
        "registry": "http://www.color.org",
    },
}
ICC_ALIASES = {
    "FOGRA39": ["FOGRA39", "CoatedFOGRA39", "ISOcoated_v2_eci", "ISOcoated_v2_300_eci"],
    "SWOP": ["SWOP", "USWebCoatedSWOP", "SWOP2006_Coated3v2", "SWOP2006_Coated5v2"],
}

_STANDARD_STRUCT_TYPES = {
    "Document", "Part", "Art", "Sect", "Div", "BlockQuote", "Caption", "TOC", "TOCI", "Index",
    "NonStruct", "Private", "P", "H", "H1", "H2", "H3", "H4", "H5", "H6", "L", "LI", "Lbl", "LBody",
    "Table", "TR", "TH", "TD", "THead", "TBody", "TFoot", "Span", "Quote", "Note", "Reference",
    "BibEntry", "Code", "Link", "Annot", "Ruby", "RB", "RT", "RP", "Warichu", "WT", "WP", "Figure",
    "Formula", "Form",
}  # fmt: skip

_ACTIONS = {
    "/GoTo", "/GoToR", "/GoToE", "/Launch", "/Thread", "/URI", "/Sound", "/Movie", "/Hide", "/Named",
    "/SubmitForm", "/ResetForm", "/ImportData", "/JavaScript", "/SetOCGState", "/Rendition", "/Trans",
    "/GoTo3DView", "/RichMediaExecute",
}  # fmt: skip
_ACTIONS_FORBIDDEN_A1 = {"/Launch", "/Sound", "/Movie", "/ResetForm", "/ImportData", "/JavaScript"}
_ACTIONS_FORBIDDEN_A2 = _ACTIONS_FORBIDDEN_A1 | {"/Hide", "/SetOCGState", "/Rendition", "/Trans", "/GoTo3DView"}
_ACTIONS_FORBIDDEN_E1 = {"/Launch", "/Sound", "/Movie", "/ImportData", "/JavaScript"}
_NAMED_ALLOWED = {"/NextPage", "/PrevPage", "/FirstPage", "/LastPage"}

_ANNOTS_A1 = {
    "/Text", "/Link", "/FreeText", "/Line", "/Square", "/Circle", "/Polygon", "/PolyLine", "/Highlight",
    "/Underline", "/Squiggly", "/StrikeOut", "/Stamp", "/Ink", "/Popup", "/Widget", "/PrinterMark", "/TrapNet",
}  # fmt: skip
_ANNOTS_FORBIDDEN_A2 = {"/Sound", "/Movie", "/Screen", "/3D", "/RichMedia"}

# Annotation flags (PDF 32000-1, 12.5.3)
F_INVISIBLE, F_HIDDEN, F_PRINT, F_NOVIEW, F_TOGGLENOVIEW = 1, 2, 4, 32, 256

_HITS_CAP = 25

# ---- small helpers ----------------------------------------------------------------------------


def _name(o: Any) -> str:
    """A PDF name as ``"/Name"`` (or ``""`` when ``o`` is not a name)."""
    return str(o) if isinstance(o, pikepdf.Name) else ""


def _text(o: Any) -> str:
    if o is None:
        return ""
    try:
        return str(o)
    except Exception:  # noqa: BLE001
        return ""


def _num(o: Any, default: float = 0.0) -> float:
    try:
        return float(o)
    except Exception:  # noqa: BLE001
        return default


def _is_dict(o: Any) -> bool:
    return isinstance(o, (pikepdf.Dictionary, pikepdf.Stream))


def _get(d: Any, key: str, default: Any = None) -> Any:
    try:
        v = d.get(key, default) if _is_dict(d) else default
    except Exception:  # noqa: BLE001
        return default
    return v


def _rect(o: Any) -> list[float] | None:
    """Normalised ``[x0, y0, x1, y1]`` from a PDF rectangle array."""
    try:
        a = [float(v) for v in o]
    except Exception:  # noqa: BLE001
        return None
    if len(a) != 4:
        return None
    return [min(a[0], a[2]), min(a[1], a[3]), max(a[0], a[2]), max(a[1], a[3])]


def _inside(inner: list[float], outer: list[float], tol: float = 0.01) -> bool:
    return (
        inner[0] >= outer[0] - tol
        and inner[1] >= outer[1] - tol
        and inner[2] <= outer[2] + tol
        and inner[3] <= outer[3] + tol
    )


def _intersect(a: list[float], b: list[float]) -> list[float]:
    r = [max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])]
    if r[2] <= r[0] or r[3] <= r[1]:
        return list(b)
    return r


def _overlaps(a: list[float], b: list[float]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _inherited(page: Any, key: str) -> Any:
    """Inheritable page attribute (``/MediaBox``, ``/CropBox``, ``/Resources``, ``/Rotate``)."""
    node, depth = page, 0
    while _is_dict(node) and depth < 64:
        if key in node:
            return node[key]
        node = _get(node, "/Parent")
        depth += 1
    return None


def _cap(items: list[str]) -> list[str]:
    if len(items) <= _HITS_CAP:
        return items
    return items[:_HITS_CAP] + [f"… {len(items) - _HITS_CAP} more"]


def _version_tuple(v: str) -> tuple[int, int]:
    m = re.match(r"(\d+)\.(\d+)", v or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _parse_pdf_date(s: str) -> _dt.datetime | None:
    m = re.match(r"(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([Zz+\-])?(\d{2})?'?(\d{2})?'?", s or "")
    if not m:
        return None
    y, mo, d, h, mi, se = (int(g) if g else dflt for g, dflt in zip(m.groups()[:6], (0, 1, 1, 0, 0, 0), strict=True))
    try:
        dt = _dt.datetime(y, mo, d, h, mi, se)
    except ValueError:
        return None
    sign = m.group(7)
    if sign in ("Z", "z"):
        return dt.replace(tzinfo=_dt.UTC)
    if sign in ("+", "-") and m.group(8):
        off = _dt.timedelta(hours=int(m.group(8)), minutes=int(m.group(9) or 0))
        return dt.replace(tzinfo=_dt.timezone(off if sign == "+" else -off))
    return dt


def _parse_xmp_date(s: str) -> _dt.datetime | None:
    try:
        return _dt.datetime.fromisoformat((s or "").strip().replace("z", "Z"))
    except ValueError:
        return None


def _same_instant(a: _dt.datetime, b: _dt.datetime) -> bool:
    if (a.tzinfo is None) != (b.tzinfo is None):
        a, b = a.replace(tzinfo=None), b.replace(tzinfo=None)
    return abs((a - b).total_seconds()) < 1.0


def _pdf_date(dt: _dt.datetime) -> str:
    off = dt.utcoffset() or _dt.timedelta(0)
    sign = "+" if off >= _dt.timedelta(0) else "-"
    mins = abs(int(off.total_seconds())) // 60
    return dt.strftime("D:%Y%m%d%H%M%S") + f"{sign}{mins // 60:02d}'{mins % 60:02d}'"


# ---- ICC profiles -----------------------------------------------------------------------------


@dataclass
class IccProfile:
    """An ICC profile with the header fields that matter for output intents."""

    data: bytes
    n: int  # number of colour components (1, 3, 4)
    color_space: str  # "GRAY" | "RGB" | "CMYK"
    device_class: str  # "prtr" (output), "mntr" (display), ...
    version: str
    description: str

    def summary(self) -> dict[str, Any]:
        return {
            "color_space": self.color_space,
            "components": self.n,
            "device_class": self.device_class,
            "version": self.version,
            "description": self.description,
            "size": len(self.data),
        }


def parse_icc(data: bytes) -> IccProfile:
    """Read an ICC header (ICC.1 7.2): size, class at 12, colour space at 16, 'acsp' at 36."""
    if len(data) < 132 or data[36:40] != b"acsp":
        raise ValueError("not an ICC colour profile (missing 'acsp' signature)")
    space = data[16:20].decode("ascii", "replace").strip().upper()
    n = {"GRAY": 1, "RGB": 3, "CMYK": 4}.get(space)
    if n is None:
        raise ValueError(f"ICC profile colour space {space!r} cannot be used as an output intent")
    dclass = data[12:16].decode("ascii", "replace").strip()
    if dclass in ("link", "abst", "nmcl"):
        raise ValueError(f"ICC profile class {dclass!r} cannot be used as an output intent")
    version = f"{data[8]}.{data[9] >> 4}.{data[9] & 0x0F}"
    desc = ""
    try:
        from PIL import ImageCms

        desc = (ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(data))) or "").strip()
    except Exception:  # noqa: BLE001 - description is cosmetic
        desc = ""
    return IccProfile(data, n, space, dclass, version, desc)


def srgb_profile() -> IccProfile:
    """The built-in sRGB profile, generated by LittleCMS through Pillow."""
    from PIL import ImageCms

    data = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    prof = parse_icc(data)
    prof.description = prof.description or "sRGB IEC61966-2.1"
    return prof


def _icc_dir() -> Path | None:
    d = (std_settings.icc_dir or "").strip()
    return Path(d) if d and Path(d).is_dir() else None


def _find_icc_file(name: str) -> Path | None:
    d = _icc_dir()
    if d is None:
        return None
    wanted = {n.lower() for n in ICC_ALIASES.get(name, [name])}
    for p in sorted(d.iterdir()):
        if p.is_file() and p.suffix.lower() in (".icc", ".icm") and p.stem.lower() in wanted:
            return p
    return None


def resolve_intent(preset: str, icc_file_id: str | None = None) -> tuple[IccProfile, dict[str, str]]:
    """Return the ICC profile and identification strings for an output-intent choice.

    ``preset`` is ``sRGB`` (built in), ``FOGRA39`` / ``SWOP`` (``FOLIO_ICC_DIR/<name>.icc``), ``custom``
    (``icc_file_id``), or an uploaded ICC file id itself.
    """
    if re.fullmatch(r"[0-9a-f]{32}", preset or ""):
        preset, icc_file_id = "custom", preset
    if preset == "sRGB":
        return srgb_profile(), dict(INTENT_PRESETS["sRGB"])
    if preset in ("FOGRA39", "SWOP"):
        path = _find_icc_file(preset)
        if path is None:
            where = "FOLIO_ICC_DIR is not set" if _icc_dir() is None else f"no {preset}.icc in {_icc_dir()}"
            raise HTTPException(
                status_code=400,
                detail=(
                    f"The {preset} output intent needs its ICC profile, which is not bundled ({where}). "
                    f"Put {preset}.icc into the folder named by FOLIO_ICC_DIR, upload a custom ICC profile, "
                    "or use the built-in sRGB output intent."
                ),
            )
        try:
            prof = parse_icc(path.read_bytes())
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"{path.name}: {e}") from e
        return prof, dict(INTENT_PRESETS[preset])
    if preset == "custom":
        if not icc_file_id:
            raise HTTPException(
                status_code=400, detail="Upload an ICC profile (icc_file_id) for a custom output intent"
            )
        sf = store.get(icc_file_id)
        try:
            prof = parse_icc(sf.fs_path.read_bytes())
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"{sf.name}: {e}") from e
        label = prof.description or Path(sf.name).stem
        return prof, {"identifier": "Custom", "condition": label, "info": label, "registry": ""}
    raise HTTPException(status_code=400, detail=f"Unknown output intent {preset!r}; use sRGB, FOGRA39, SWOP or custom")


def set_output_intents(
    pdf: pikepdf.Pdf,
    prof: IccProfile,
    ident: dict[str, str],
    subtypes: list[str],
    replace: bool = True,
) -> None:
    """Write ``/OutputIntents`` entries of the given subtypes (``GTS_PDFA1``, ``GTS_PDFX``, ``ISO_PDFE1``).

    All new intents share one ``DestOutputProfile`` stream, as PDF/A requires when several are present.
    With ``replace``, existing intents of the same subtypes are dropped first.
    """
    alt = {1: pikepdf.Name.DeviceGray, 3: pikepdf.Name.DeviceRGB, 4: pikepdf.Name.DeviceCMYK}[prof.n]
    icc = pdf.make_stream(prof.data)
    icc.N = prof.n
    icc.Alternate = alt
    existing = list(pdf.Root.get("/OutputIntents", pikepdf.Array()))
    keep = [oi for oi in existing if not (replace and _name(_get(oi, "/S")).lstrip("/") in subtypes)]
    for st in subtypes:
        oi = pikepdf.Dictionary(
            Type=pikepdf.Name.OutputIntent,
            S=pikepdf.Name("/" + st),
            OutputConditionIdentifier=pikepdf.String(ident.get("identifier") or "Custom"),
            OutputCondition=pikepdf.String(ident.get("condition") or ""),
            Info=pikepdf.String(ident.get("info") or ident.get("condition") or ""),
            DestOutputProfile=icc,
        )
        if ident.get("registry"):
            oi.RegistryName = pikepdf.String(ident["registry"])
        keep.append(pdf.make_indirect(oi))
    pdf.Root.OutputIntents = pikepdf.Array(keep)


def describe_intent(oi: Any, index: int) -> dict[str, Any]:
    prof = _get(oi, "/DestOutputProfile")
    out: dict[str, Any] = {
        "index": index,
        "subtype": _name(_get(oi, "/S")).lstrip("/"),
        "output_condition_identifier": _text(_get(oi, "/OutputConditionIdentifier")),
        "output_condition": _text(_get(oi, "/OutputCondition")),
        "registry_name": _text(_get(oi, "/RegistryName")),
        "info": _text(_get(oi, "/Info")),
        "has_profile": isinstance(prof, pikepdf.Stream),
    }
    if isinstance(prof, pikepdf.Stream):
        try:
            out.update({f"profile_{k}": v for k, v in parse_icc(prof.read_bytes()).summary().items()})
        except Exception as e:  # noqa: BLE001
            out["profile_error"] = str(e)
    return out


# ---- document analysis ------------------------------------------------------------------------


@dataclass
class FontInfo:
    name: str
    subtype: str
    embedded: bool
    subset: bool
    to_unicode: bool
    symbolic: bool
    encoding: str


@dataclass
class AnnotInfo:
    page: int
    subtype: str
    flags: int
    rect: list[float] | None
    has_ap: bool
    struct_parent: bool
    contents: str
    tooltip: str
    has_aa: bool


@dataclass
class PageInfo:
    number: int
    media: list[float]
    crop: list[float]
    trim: list[float] | None
    bleed: list[float] | None
    art: list[float] | None
    has_tabs_s: bool
    group_transparency: bool
    untagged_ops: int = 0
    marked_ops: int = 0
    mcids: int = 0
    annots: list[AnnotInfo] = field(default_factory=list)


@dataclass
class StructElem:
    type: str  # role-mapped standard type ("" if unmapped)
    raw: str
    has_alt: bool
    kids_types: list[str]


class Analysis:
    """Everything the rules need, gathered from a pikepdf document in a few passes."""

    def __init__(self, pdf: pikepdf.Pdf, head: bytes, owned: bool = True) -> None:
        self.pdf = pdf
        self.head = head
        self.owned = owned
        self.root = pdf.Root
        self.encrypted = bool(pdf.is_encrypted)
        self.warnings: list[str] = []
        self.fonts: list[FontInfo] = []
        self.colors: set[str] = set()
        self.defaults: set[str] = set()  # DefaultRGB / DefaultCMYK / DefaultGray present
        self.transparency: list[str] = []
        self.js: list[str] = []
        self.actions: dict[str, int] = {}
        self.named_actions: list[str] = []
        self.lzw = 0
        self.external: list[str] = []
        self.alternates = 0
        self.embedded_files: list[dict[str, Any]] = []
        self.three_d: list[str] = []
        self.aa_keys = 0
        self.pages: list[PageInfo] = []
        self.struct: list[StructElem] = []
        self.unmapped_roles: set[str] = set()
        self._intents: list[dict[str, Any]] | None = None
        self._scan_objects()
        self._scan_pages()
        self._scan_forms()
        self._scan_struct()
        self._read_metadata()

    def close(self) -> None:
        if self.owned:
            self.pdf.close()

    # -- header / version -----------------------------------------------------------------
    @property
    def header_version(self) -> str:
        m = re.match(rb"%PDF-(\d\.\d)", self.head)
        return m.group(1).decode() if m else "0.0"

    @property
    def version(self) -> str:
        v = self.header_version
        cat = _name(_get(self.root, "/Version")).lstrip("/")
        if cat and _version_tuple(cat) > _version_tuple(v):
            return cat
        return v

    @property
    def binary_comment(self) -> bool:
        """A comment line of at least four bytes > 127 right after the header (ISO 19005 6.1.2)."""
        m = re.match(rb"%PDF-\d\.\d[ \t]*(?:\r\n|\r|\n)%([^\r\n]{4,})", self.head)
        return bool(m) and all(b > 127 for b in m.group(1)[:4])

    @property
    def doc_id(self) -> bool:
        ident = self.pdf.trailer.get("/ID")
        return isinstance(ident, pikepdf.Array) and len(ident) == 2

    # -- pass 1: every object ---------------------------------------------------------------
    def _scan_objects(self) -> None:
        budget = [400_000]
        seen_fonts: set[tuple[int, int]] = set()

        def visit(o: Any, depth: int) -> None:
            if budget[0] <= 0 or depth > 40:
                return
            budget[0] -= 1
            if isinstance(o, pikepdf.Array):
                for v in o:
                    if isinstance(v, (pikepdf.Array, pikepdf.Dictionary)) and not v.is_indirect:
                        visit(v, depth + 1)
                return
            if not _is_dict(o):
                return
            self._inspect_dict(o, seen_fonts)
            for k in list(o.keys()):
                try:
                    v = o[k]
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(v, (pikepdf.Array, pikepdf.Dictionary)) and not v.is_indirect:
                    visit(v, depth + 1)

        for obj in self.pdf.objects:
            if isinstance(obj, (pikepdf.Array, pikepdf.Dictionary, pikepdf.Stream)):
                visit(obj, 0)
        if budget[0] <= 0:
            self.warnings.append("Very large file: only the first 400,000 objects were inspected")

    def _inspect_dict(self, d: Any, seen_fonts: set[tuple[int, int]]) -> None:
        typ = _name(_get(d, "/Type"))
        sub = _name(_get(d, "/Subtype"))
        s = _name(_get(d, "/S"))
        is_stream = isinstance(d, pikepdf.Stream)
        ref = f"obj {d.objgen[0]}" if d.is_indirect else "direct object"

        # JavaScript and actions (struct elements also use /S but always carry /P)
        if "/JS" in d or s == "/JavaScript":
            self.js.append(ref)
        if s in _ACTIONS and "/P" not in d and typ != "/StructElem":
            self.actions[s] = self.actions.get(s, 0) + 1
            if s == "/Named":
                n = _name(_get(d, "/N"))
                if n not in _NAMED_ALLOWED:
                    self.named_actions.append(n or "?")
        if "/AA" in d:
            self.aa_keys += 1

        # fonts
        if typ == "/Font" and sub not in ("/CIDFontType0", "/CIDFontType2"):
            key = d.objgen if d.is_indirect else (id(d), -1)
            if key not in seen_fonts:
                seen_fonts.add(key)
                self.fonts.append(self._font_info(d))

        # transparency
        if not is_stream and (typ == "/ExtGState" or any(k in d for k in ("/ca", "/CA", "/BM", "/SMask"))):
            sm = _get(d, "/SMask")
            if sm is not None and _name(sm) != "/None":
                self.transparency.append(f"{ref}: soft mask in ExtGState")
            for k in ("/CA", "/ca"):
                if k in d and _num(d[k], 1.0) < 1.0:
                    self.transparency.append(f"{ref}: constant alpha {k[1:]}={_num(d[k]):.2f}")
            bm = _get(d, "/BM")
            modes = [_name(x) for x in bm] if isinstance(bm, pikepdf.Array) else [_name(bm)] if bm is not None else []
            if any(m and m not in ("/Normal", "/Compatible") for m in modes):
                self.transparency.append(f"{ref}: blend mode {', '.join(m.lstrip('/') for m in modes)}")
        if s == "/Transparency":
            self.transparency.append(f"{ref}: transparency group")

        # colour spaces declared as page defaults
        for dk, fam in (("/DefaultRGB", "rgb"), ("/DefaultCMYK", "cmyk"), ("/DefaultGray", "gray")):
            if dk in d:
                self.defaults.add(fam)

        if is_stream:
            filt = _get(d, "/Filter")
            filters = [_name(x) for x in filt] if isinstance(filt, pikepdf.Array) else [_name(filt)]
            if "/LZWDecode" in filters or "/LZW" in filters:
                self.lzw += 1
            if "/F" in d:
                self.external.append(f"{ref}: stream data in an external file (/F)")
            if sub == "/Image":
                if "/SMask" in d:
                    self.transparency.append(f"{ref}: image with soft mask")
                if _num(_get(d, "/SMaskInData"), 0) > 0:
                    self.transparency.append(f"{ref}: JPEG 2000 image with alpha (SMaskInData)")
                if "/Alternates" in d:
                    self.alternates += 1
                if not _get(d, "/ImageMask"):
                    self.colors |= self._cs_families(_get(d, "/ColorSpace"), None)
            if sub == "/PS" or (sub == "/Form" and _name(_get(d, "/Subtype2")) == "/PS"):
                self.external.append(f"{ref}: PostScript XObject")
            if sub == "/Form" and "/Ref" in d:
                self.external.append(f"{ref}: reference XObject (content from another PDF)")
            if sub in ("/U3D", "/PRC"):
                self.three_d.append(f"{ref}: {sub[1:]} 3D stream")
        if "/OPI" in d:
            self.external.append(f"{ref}: OPI proxy")
        if "/ShadingType" in d:
            self.colors |= self._cs_families(_get(d, "/ColorSpace"), None)
        if _is_dict(_get(d, "/EF")):
            self._filespec(d)
        if sub in ("/3D", "/RichMedia") and typ in ("/Annot", ""):
            self.three_d.append(f"{ref}: {sub[1:]} annotation")

    def _filespec(self, d: Any) -> None:
        """An embedded file specification: its name, /AFRelationship and whether it is itself PDF/A."""
        name = _text(_get(d, "/UF")) or _text(_get(d, "/F")) or "(unnamed)"
        ef = d["/EF"]
        stream = _get(ef, "/F") or _get(ef, "/UF")
        is_pdf = is_pdfa = None
        if isinstance(stream, pikepdf.Stream):
            try:
                data = stream.read_bytes()[: 8 * 1024 * 1024]
                is_pdf = data.lstrip()[:5] == b"%PDF-"
                is_pdfa = is_pdf and (b"www.aiim.org/pdfa/ns/id" in data or b"pdfaid" in data)
            except Exception:  # noqa: BLE001
                pass
        self.embedded_files.append(
            {
                "name": name,
                "relationship": _name(_get(d, "/AFRelationship")).lstrip("/"),
                "is_pdf": is_pdf,
                "is_pdfa": is_pdfa,
            }
        )

    def _font_info(self, d: Any) -> FontInfo:
        sub = _name(_get(d, "/Subtype"))
        base = _name(_get(d, "/BaseFont")).lstrip("/") or _text(_get(d, "/Name")).lstrip("/") or "(unnamed)"
        fd = _get(d, "/FontDescriptor")
        if sub == "/Type0":
            desc = _get(d, "/DescendantFonts")
            try:
                fd = _get(desc[0], "/FontDescriptor")
            except Exception:  # noqa: BLE001
                fd = None
        embedded = sub == "/Type3" or (_is_dict(fd) and any(k in fd for k in ("/FontFile", "/FontFile2", "/FontFile3")))
        flags = int(_num(_get(fd, "/Flags"), 0)) if _is_dict(fd) else 0
        enc = _get(d, "/Encoding")
        enc_name = _name(enc).lstrip("/") if isinstance(enc, pikepdf.Name) else ("custom" if enc is not None else "")
        return FontInfo(
            name=base,
            subtype=sub.lstrip("/"),
            embedded=bool(embedded),
            subset=bool(re.match(r"^[A-Z]{6}\+", base)),
            to_unicode="/ToUnicode" in d,
            symbolic=bool(flags & 4) and not (flags & 32),
            encoding=enc_name,
        )

    # -- colour spaces -------------------------------------------------------------------------
    def _cs_families(self, cs: Any, resources: Any, depth: int = 0) -> set[str]:
        """Classify a colour space into families: DeviceRGB/CMYK/Gray, ICCRGB/CMYK/Gray, CIE, Spot."""
        if cs is None or depth > 8:
            return set()
        if isinstance(cs, pikepdf.Name):
            n = str(cs)
            device = {"/DeviceRGB": "rgb", "/RGB": "rgb", "/DeviceCMYK": "cmyk", "/CMYK": "cmyk", "/DeviceGray": "gray",
                      "/G": "gray"}.get(n)  # fmt: skip
            if device:
                if device in self.defaults:
                    return {"ICC" + {"rgb": "RGB", "cmyk": "CMYK", "gray": "Gray"}[device]}
                return {"Device" + {"rgb": "RGB", "cmyk": "CMYK", "gray": "Gray"}[device]}
            if n == "/Pattern":
                return set()
            named = _get(_get(resources, "/ColorSpace"), n)
            return self._cs_families(named, resources, depth + 1) if named is not None else set()
        if isinstance(cs, pikepdf.Array) and len(cs):
            head = _name(cs[0])
            if head == "/ICCBased" and len(cs) > 1:
                n = int(_num(_get(cs[1], "/N"), 0))
                return {{1: "ICCGray", 3: "ICCRGB", 4: "ICCCMYK"}.get(n, "ICC")}
            if head in ("/Indexed", "/I") and len(cs) > 1:
                return self._cs_families(cs[1], resources, depth + 1)
            if head in ("/Separation", "/DeviceN") and len(cs) > 2:
                return {"Spot"} | self._cs_families(cs[2], resources, depth + 1)
            if head == "/Pattern" and len(cs) > 1:
                return self._cs_families(cs[1], resources, depth + 1)
            if head in ("/CalRGB", "/CalGray", "/Lab", "/CalCMYK"):
                return {"CIE"}
            if len(cs) == 1:
                return self._cs_families(cs[0], resources, depth + 1)
        return set()

    def _scan_content(self, obj: Any, resources: Any, page: PageInfo | None) -> None:
        """Content-stream operators: colour usage and (for pages) marked-content coverage."""
        ops = "BDC BMC EMC Tj TJ ' \" Do rg RG k K g G cs CS S s f F f* B B* b b* sh"
        try:
            instrs = pikepdf.parse_content_stream(obj, ops)
        except Exception as e:  # noqa: BLE001
            self.warnings.append(f"Could not parse a content stream: {type(e).__name__}")
            return
        depth = 0
        for ins in instrs[:500_000]:
            try:
                op = str(ins.operator)
                operands = ins.operands
            except Exception:  # noqa: BLE001
                continue
            if op in ("rg", "RG"):
                self.colors |= self._cs_families(pikepdf.Name.DeviceRGB, resources)
            elif op in ("k", "K"):
                self.colors |= self._cs_families(pikepdf.Name.DeviceCMYK, resources)
            elif op in ("g", "G"):
                self.colors |= self._cs_families(pikepdf.Name.DeviceGray, resources)
            elif op in ("cs", "CS") and operands:
                self.colors |= self._cs_families(operands[0], resources)
            elif op in ("BDC", "BMC"):
                depth += 1
                if page is not None and op == "BDC" and len(operands) > 1:
                    props = operands[1]
                    if isinstance(props, pikepdf.Name):
                        props = _get(_get(resources, "/Properties"), str(props))
                    if _is_dict(props) and "/MCID" in props:
                        page.mcids += 1
            elif op == "EMC":
                depth = max(0, depth - 1)
            elif page is not None and op not in ("cs", "CS"):
                if depth == 0:
                    page.untagged_ops += 1
                else:
                    page.marked_ops += 1

    # -- pass 2: pages -------------------------------------------------------------------------
    def _scan_pages(self) -> None:
        for i, page in enumerate(self.pdf.pages):
            po = page.obj
            media = _rect(_inherited(po, "/MediaBox")) or [0.0, 0.0, 612.0, 792.0]
            crop = _rect(_inherited(po, "/CropBox")) or media
            group = _get(po, "/Group")
            pi = PageInfo(
                number=i + 1,
                media=media,
                crop=crop,
                trim=_rect(po["/TrimBox"]) if "/TrimBox" in po else None,
                bleed=_rect(po["/BleedBox"]) if "/BleedBox" in po else None,
                art=_rect(po["/ArtBox"]) if "/ArtBox" in po else None,
                has_tabs_s=_name(_get(po, "/Tabs")) == "/S",
                group_transparency=_name(_get(group, "/S")) == "/Transparency",
            )
            resources = _inherited(po, "/Resources")
            if i < 3000:
                self._scan_content(page, resources, pi)
            for a in _get(po, "/Annots") or []:
                if not _is_dict(a):
                    continue
                flags = int(_num(_get(a, "/F"), 0))
                ap = _get(a, "/AP")
                tooltip, node, hops = "", a, 0
                while _is_dict(node) and hops < 32 and not tooltip:
                    tooltip = _text(_get(node, "/TU"))
                    node, hops = _get(node, "/Parent"), hops + 1
                pi.annots.append(
                    AnnotInfo(
                        page=i + 1,
                        subtype=_name(_get(a, "/Subtype")),
                        flags=flags,
                        rect=_rect(_get(a, "/Rect")),
                        has_ap=_is_dict(ap) and "/N" in ap,
                        struct_parent="/StructParent" in a,
                        contents=_text(_get(a, "/Contents")) or _text(_get(a, "/Alt")),
                        tooltip=tooltip,
                        has_aa="/AA" in a,
                    )
                )
            self.pages.append(pi)

    def _scan_forms(self) -> None:
        """Colour operators inside Form XObjects, tiling patterns and annotation appearances."""
        count = 0
        for obj in self.pdf.objects:
            if count > 5000:
                break
            if not isinstance(obj, pikepdf.Stream):
                continue
            if _name(_get(obj, "/Subtype")) == "/Form" or int(_num(_get(obj, "/PatternType"), 0)) == 1:
                count += 1
                self._scan_content(obj, _get(obj, "/Resources"), None)

    # -- pass 3: structure tree ----------------------------------------------------------------
    def _scan_struct(self) -> None:
        root = _get(self.root, "/StructTreeRoot")
        if not _is_dict(root):
            return
        rolemap = _get(root, "/RoleMap")

        def std_type(raw: str) -> str:
            t, hops = raw, 0
            while t not in _STANDARD_STRUCT_TYPES and hops < 16:
                nxt = _name(_get(rolemap, "/" + t)).lstrip("/")
                if not nxt or nxt == t:
                    return ""
                t, hops = nxt, hops + 1
            return t if t in _STANDARD_STRUCT_TYPES else ""

        seen: set[tuple[int, int]] = set()
        budget = [50_000]

        def walk(node: Any, depth: int) -> None:
            if budget[0] <= 0 or depth > 100:
                return
            if isinstance(node, pikepdf.Array):
                for k in node:
                    walk(k, depth + 1)
                return
            if not _is_dict(node) or "/S" not in node:
                return
            if node.is_indirect:
                if node.objgen in seen:
                    return
                seen.add(node.objgen)
            budget[0] -= 1
            raw = _name(node["/S"]).lstrip("/")
            t = std_type(raw)
            if not t:
                self.unmapped_roles.add(raw)
            kids = _get(node, "/K")
            kid_list = list(kids) if isinstance(kids, pikepdf.Array) else [kids] if kids is not None else []
            kid_types = [std_type(_name(k["/S"]).lstrip("/")) for k in kid_list if _is_dict(k) and "/S" in k]
            self.struct.append(
                StructElem(
                    type=t,
                    raw=raw,
                    has_alt=bool(_text(_get(node, "/Alt")).strip() or _text(_get(node, "/ActualText")).strip()),
                    kids_types=kid_types,
                )
            )
            for k in kid_list:
                walk(k, depth + 1)

        walk(_get(root, "/K"), 0)

    # -- metadata ------------------------------------------------------------------------------
    def _read_metadata(self) -> None:
        self.xmp: dict[str, Any] = {}
        md = _get(self.root, "/Metadata")
        self.xmp_present = isinstance(md, pikepdf.Stream)
        self.xmp_filtered = self.xmp_present and "/Filter" in md
        self.xmp_error = ""
        if self.xmp_present:
            try:
                meta = self.pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False)
                for k in list(meta.keys()):
                    try:
                        self.xmp[k] = meta[k]
                    except Exception:  # noqa: BLE001
                        continue
            except Exception as e:  # noqa: BLE001
                self.xmp_error = f"{type(e).__name__}: {e}"
        info = self.pdf.trailer.get("/Info")
        self.info: dict[str, Any] = {}
        if _is_dict(info):
            for k in info.keys():
                v = info[k]
                self.info[str(k)[1:]] = _name(v) if isinstance(v, pikepdf.Name) else _text(v)

    def x(self, name: str) -> str:
        """An XMP property as text (lists joined with ', ')."""
        v = self.xmp.get(_q(name))
        if v is None:
            return ""
        if isinstance(v, (list, set, tuple)):
            return ", ".join(str(i) for i in v)
        return str(v).strip()

    # -- output intents ------------------------------------------------------------------------
    def output_intents(self) -> list[dict[str, Any]]:
        if self._intents is not None:
            return self._intents
        out = []
        for i, oi in enumerate(_get(self.root, "/OutputIntents") or []):
            if _is_dict(oi):
                d = describe_intent(oi, i)
                prof = _get(oi, "/DestOutputProfile")
                d["_profile_id"] = prof.objgen if isinstance(prof, pikepdf.Stream) and prof.is_indirect else None
                out.append(d)
        self._intents = out
        return out

    # -- claims ----------------------------------------------------------------------------
    def claims(self) -> tuple[list[str], dict[str, Any]]:
        found: list[str] = []
        raw: dict[str, Any] = {}
        part, conf = self.x("pdfaid:part"), self.x("pdfaid:conformance").lower()
        if part:
            raw["pdfaid"] = {"part": part, "conformance": conf.upper()}
            if part in ("1", "2", "3"):
                level = conf if (conf in ("a", "b", "u") and not (part == "1" and conf == "u")) else "b"
                found.append(f"pdfa-{part}{level}")
        xv = self.x("pdfxid:GTS_PDFXVersion") or self.x("pdfx:GTS_PDFXVersion") or self.info.get("GTS_PDFXVersion", "")
        if xv:
            raw["pdfx"] = xv
            if re.search(r"X-1", xv):
                found.append("pdfx-1a")
            elif "X-3" in xv:
                found.append("pdfx-3")
            elif "X-4" in xv:
                found.append("pdfx-4")
        ua = self.x("pdfuaid:part")
        if ua:
            raw["pdfuaid"] = ua
            found.append("pdfua-1")
        pe = self.x("pdfe:ISO_PDFEVersion")
        if pe:
            raw["pdfe"] = pe
            if "E-1" in pe:
                found.append("pdfe-1")
        return found, raw


def open_analysis(path: Path, password: str | None = None) -> Analysis:
    """Open a PDF with pikepdf and analyse it (the caller closes the Analysis)."""
    pdf = _open_pike(path, password)
    try:
        return Analysis(pdf, _head(path))
    except HTTPException:
        pdf.close()
        raise
    except Exception as e:
        pdf.close()
        raise HTTPException(status_code=422, detail=f"Could not analyse PDF structure: {type(e).__name__}: {e}") from e


def _open_pike(path: Path, password: str | None) -> pikepdf.Pdf:
    try:
        return pikepdf.open(path, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except pikepdf.PdfError as e:
        raise HTTPException(status_code=400, detail=f"Could not parse PDF: {e}") from e


# ---- rules ------------------------------------------------------------------------------------


class Rules:
    def __init__(self, standard: str) -> None:
        self.standard = standard
        self.items: list[dict[str, Any]] = []

    def add(self, id_: str, status: str, message: str, hits: list[str] | None = None) -> None:
        self.items.append(
            {
                "standard": self.standard,
                "id": id_,
                "status": status,
                "message": message,
                "hits": _cap(list(hits or [])),
                "source": "folio",
            }
        )

    def check(self, id_: str, ok: bool, good: str, bad: str, hits: list[str] | None = None, *, warn=False) -> None:
        self.add(id_, "pass" if ok else ("warn" if warn else "fail"), good if ok else bad, [] if ok else hits)


def _font_rule(r: Rules, an: Analysis, *, unicode: bool = False) -> None:
    missing = [f"{f.name} ({f.subtype})" for f in an.fonts if not f.embedded]
    r.check(
        "fonts-embedded",
        not missing,
        f"All {len(an.fonts)} font(s) are embedded" if an.fonts else "No fonts used",
        f"{len(missing)} font(s) are not embedded",
        missing,
    )
    if unicode:
        bad = []
        for f in an.fonts:
            if f.to_unicode:
                continue
            simple_ok = f.subtype in ("Type1", "TrueType", "MMType1") and not f.symbolic and f.encoding in (
                "WinAnsiEncoding", "MacRomanEncoding", "StandardEncoding", "custom")  # fmt: skip
            if not simple_ok:
                bad.append(f.name)
        r.check(
            "unicode-mapping",
            not bad,
            "Every font maps its glyphs to Unicode",
            f"{len(bad)} font(s) have no /ToUnicode map, so their text cannot be extracted reliably",
            bad,
        )


def _js_rule(r: Rules, an: Analysis, status_if_found: str = "fail") -> None:
    if an.js:
        r.add("javascript", status_if_found, f"JavaScript found in {len(an.js)} place(s)", an.js)
    else:
        r.add("javascript", "pass", "No JavaScript")


def _encryption_rule(r: Rules, an: Analysis) -> None:
    r.check("encryption", not an.encrypted, "Not encrypted", "The file is encrypted, which the standard forbids")


def _device_colors(an: Analysis) -> set[str]:
    return {c for c in an.colors if c.startswith("Device")}


def _intent_n(oi: dict[str, Any]) -> int | None:
    n = oi.get("profile_components")
    return int(n) if n else None


def rules_pdfa(an: Analysis, std: str, skip: set[str] | None = None) -> list[dict[str, Any]]:
    """ISO 19005-1/-2/-3 (level B, plus Unicode/tagging for levels U and A)."""
    part, level = int(std[5]), std[6]
    r = Rules(std)
    skip = skip or set()
    if "identification" not in skip:
        p, c = an.x("pdfaid:part"), an.x("pdfaid:conformance").upper()
        ok_levels = {"b": {"A", "B", "U"}, "u": {"A", "U"}, "a": {"A"}}[level]
        if part == 1:
            ok_levels -= {"U"}
        r.check(
            "identification",
            p == str(part) and c in ok_levels,
            f"XMP declares PDF/A-{p}{c.lower()}",
            f"XMP does not declare {STANDARD_LABELS[std]} (pdfaid:part={p or '-'}, pdfaid:conformance={c or '-'})",
        )
    r.check(
        "file-header",
        an.binary_comment,
        "Header is followed by a binary comment",
        "The %PDF header must be followed by a comment line with at least four bytes above 127",
    )
    max_v = "1.4" if part == 1 else "1.7"
    r.check(
        "pdf-version",
        _version_tuple(an.version) <= _version_tuple(max_v),
        f"PDF {an.version}",
        f"PDF {an.version} is newer than PDF {max_v}, which {STANDARD_LABELS[std]} is based on",
    )
    _encryption_rule(r, an)
    r.check("document-id", an.doc_id, "Trailer has a file identifier (/ID)", "Trailer has no file identifier (/ID)")

    # XMP metadata
    if not an.xmp_present:
        r.add("xmp-metadata", "fail", "No XMP metadata stream in the document catalog")
    elif an.xmp_error:
        r.add("xmp-metadata", "fail", f"XMP metadata cannot be parsed: {an.xmp_error}")
    elif part == 1 and an.xmp_filtered:
        r.add("xmp-metadata", "fail", "PDF/A-1 forbids a /Filter on the metadata stream")
    else:
        r.add("xmp-metadata", "pass", "XMP metadata present and well-formed")
    if an.xmp_present and not an.xmp_error:
        mism = _info_xmp_mismatches(an)
        r.check("info-xmp-consistent", not mism, "Document info matches XMP", "Info and XMP disagree", mism)

    _font_rule(r, an, unicode=level in ("a", "u"))

    # output intent and colour
    intents = [o for o in an.output_intents() if o["subtype"] == "GTS_PDFA1"]
    device = _device_colors(an)
    if not intents:
        if device:
            r.add("output-intent", "fail", "Device-dependent colour is used but there is no PDF/A output intent",
                  sorted(device))  # fmt: skip
        else:
            r.add("output-intent", "warn", "No PDF/A output intent (required as soon as device colour is used)")
    else:
        profiles = {o["_profile_id"] for o in an.output_intents() if o["has_profile"]}
        problems = []
        if any(not o["has_profile"] for o in intents):
            problems.append("GTS_PDFA1 output intent without DestOutputProfile")
        if len(profiles) > 1:
            problems.append("output intents use different ICC profiles")
        r.check("output-intent", not problems, f"PDF/A output intent: {intents[0]['output_condition_identifier']}",
                "Output intent problems", problems)  # fmt: skip
        if part == 1 and any(int(str(o.get("profile_version", "0")).split(".")[0] or 0) >= 4 for o in intents):
            r.add("icc-version", "warn", "ICC v4 output profile in PDF/A-1 (based on PDF 1.4, which expects ICC v2)")
        n = _intent_n(intents[0])
        bad = []
        if "DeviceRGB" in device and n != 3:
            bad.append("DeviceRGB used with a non-RGB output intent")
        if "DeviceCMYK" in device and n != 4:
            bad.append("DeviceCMYK used with a non-CMYK output intent")
        r.check("device-colors", not bad, "Device colour is covered by the output intent",
                "Device colour not covered by the output intent", bad)  # fmt: skip

    if part == 1:
        r.check("transparency", not an.transparency, "No transparency", "PDF/A-1 forbids transparency",
                an.transparency)  # fmt: skip
    _js_rule(r, an)
    forbidden = _ACTIONS_FORBIDDEN_A1 if part == 1 else _ACTIONS_FORBIDDEN_A2
    bad_actions = [f"{a[1:]} x{c}" for a, c in sorted(an.actions.items()) if a in forbidden]
    r.check("forbidden-actions", not bad_actions, "No forbidden actions", "Forbidden actions present", bad_actions)
    r.check("named-actions", not an.named_actions, "Named actions are limited to page navigation",
            "Named actions other than Next/Prev/First/LastPage", [n.lstrip("/") for n in an.named_actions])  # fmt: skip
    r.check("additional-actions", an.aa_keys == 0, "No additional-actions (/AA) dictionaries",
            f"{an.aa_keys} additional-actions (/AA) dictionaries")  # fmt: skip

    # annotations
    annots = [a for p in an.pages for a in p.annots]
    if part == 1:
        bad_types = [f"p{a.page} {a.subtype[1:]}" for a in annots if a.subtype not in _ANNOTS_A1]
    else:
        bad_types = [f"p{a.page} {a.subtype[1:]}" for a in annots if a.subtype in _ANNOTS_FORBIDDEN_A2]
    r.check("annotation-types", not bad_types, "Annotation types are permitted", "Forbidden annotation types",
            bad_types)  # fmt: skip
    bad_flags = [
        f"p{a.page} {a.subtype[1:]}"
        for a in annots
        if a.subtype != "/Popup"
        and (not a.flags & F_PRINT or a.flags & (F_HIDDEN | F_INVISIBLE | F_NOVIEW | F_TOGGLENOVIEW))
    ]
    r.check("annotation-flags", not bad_flags, "Annotations print and are visible",
            "Annotations must have the Print flag and must not be hidden", bad_flags)  # fmt: skip
    if part >= 2:
        no_ap = [
            f"p{a.page} {a.subtype[1:]}"
            for a in annots
            if a.subtype not in ("/Popup", "/Link")
            and not a.has_ap
            and a.rect
            and (a.rect[2] - a.rect[0]) * (a.rect[3] - a.rect[1]) > 0
        ]
        r.check("annotation-appearances", not no_ap, "Annotations have appearance streams",
                "Annotations without a normal appearance (/AP /N)", no_ap)  # fmt: skip
    acro = _get(an.root, "/AcroForm")
    form_bad = []
    if _is_dict(acro) and bool(_get(acro, "/NeedAppearances")):
        form_bad.append("AcroForm /NeedAppearances is true")
    if _is_dict(acro) and "/XFA" in acro:
        form_bad.append("XFA form data present")
    r.check("forms", not form_bad, "Form fields carry their own appearances", "Interactive form problems", form_bad)

    r.check("lzw", an.lzw == 0, "No LZW compression", f"{an.lzw} stream(s) use LZW compression")
    ext = list(an.external) + ([f"{an.alternates} image(s) with /Alternates"] if an.alternates else [])
    r.check("external-content", not ext, "No external content references", "External content references", ext)

    files = an.embedded_files
    if part == 1:
        r.check("embedded-files", not files, "No embedded files", "PDF/A-1 forbids embedded files",
                [f["name"] for f in files])  # fmt: skip
    elif part == 2:
        bad = [f["name"] for f in files if f.get("is_pdfa") is False]
        good = f"{len(files)} embedded file(s), all PDF/A" if files else "No embedded files"
        r.check("embedded-files", not bad, good, "PDF/A-2 only allows embedded files that are themselves PDF/A", bad)
    else:
        no_rel = [f["name"] for f in files if not f.get("relationship")]
        if no_rel:
            r.add("embedded-files", "fail", "Embedded files need an /AFRelationship in PDF/A-3", no_rel)
        else:
            r.add("embedded-files", "pass", f"{len(files)} embedded file(s) (allowed in PDF/A-3)" if files
                  else "No embedded files")  # fmt: skip
        if files and "/AF" not in an.root:
            r.add("associated-files", "warn", "Embedded files are not listed in the catalog /AF array")
    if part == 1:
        r.check("optional-content", "/OCProperties" not in an.root, "No optional content (layers)",
                "PDF/A-1 forbids optional content (/OCProperties)")  # fmt: skip
    if level == "a":
        mi = _get(an.root, "/MarkInfo")
        r.check("tagged", _is_dict(mi) and bool(_get(mi, "/Marked")) and "/StructTreeRoot" in an.root,
                "Tagged with a structure tree", "Level A requires a tagged PDF with a structure tree")  # fmt: skip
        r.check("lang", bool(_text(_get(an.root, "/Lang")).strip()), "Language declared",
                "Level A requires /Lang in the catalog", warn=True)  # fmt: skip
    return [i for i in r.items if i["id"] not in skip]


def _info_xmp_mismatches(an: Analysis) -> list[str]:
    pairs = {
        "Title": "dc:title",
        "Author": "dc:creator",
        "Subject": "dc:description",
        "Keywords": "pdf:Keywords",
        "Creator": "xmp:CreatorTool",
        "Producer": "pdf:Producer",
    }
    out = []
    for key, prop in pairs.items():
        v = (an.info.get(key) or "").strip()
        if not v:
            continue
        xv = an.x(prop)
        if key == "Author":
            raw = an.xmp.get(_q(prop))
            alts = {xv, "; ".join(raw) if isinstance(raw, list) else xv} if raw is not None else set()
            if v not in alts:
                out.append(f"Author vs dc:creator ({v!r} / {xv!r})")
        elif v != xv:
            out.append(f"{key} vs {prop} ({v!r} / {xv!r})")
    for key, prop in (("CreationDate", "xmp:CreateDate"), ("ModDate", "xmp:ModifyDate")):
        v = (an.info.get(key) or "").strip()
        if not v:
            continue
        a, b = _parse_pdf_date(v), _parse_xmp_date(an.x(prop))
        if a is None or b is None or not _same_instant(a, b):
            out.append(f"{key} vs {prop} ({v!r} / {an.x(prop)!r})")
    return out


def rules_pdfx(an: Analysis, std: str, skip: set[str] | None = None) -> list[dict[str, Any]]:
    """ISO 15930-4 (X-1a:2003), -6 (X-3:2003), -7 (X-4)."""
    flavor = std[5:]  # "1a" | "3" | "4"
    r = Rules(std)
    skip = skip or set()
    info_v = an.info.get("GTS_PDFXVersion", "")
    xmp_v = an.x("pdfxid:GTS_PDFXVersion")
    if "identification" not in skip:
        if flavor == "4":
            r.check("identification", xmp_v.startswith("PDF/X-4"), f"XMP declares {xmp_v}",
                    f"XMP pdfxid:GTS_PDFXVersion must be PDF/X-4 (found {xmp_v or 'nothing'})")  # fmt: skip
        else:
            want = "PDF/X-1" if flavor == "1a" else "PDF/X-3"
            ok = info_v.startswith(want)
            if ok and flavor == "1a" and info_v.startswith("PDF/X-1:"):
                ok = an.info.get("GTS_PDFXConformance", "").startswith("PDF/X-1a")
            r.check("identification", ok, f"Info declares {info_v}",
                    f"Info /GTS_PDFXVersion must declare {want} (found {info_v or 'nothing'})")  # fmt: skip
    max_v = "1.6" if flavor == "4" else "1.4"
    r.check("pdf-version", _version_tuple(an.version) <= _version_tuple(max_v), f"PDF {an.version}",
            f"PDF {an.version} exceeds PDF {max_v} allowed by {STANDARD_LABELS[std]}")  # fmt: skip
    _encryption_rule(r, an)
    r.check("document-id", an.doc_id, "Trailer has a file identifier (/ID)", "Trailer has no file identifier (/ID)")

    if flavor == "4":
        missing = [p for p in ("dc:title", "xmp:CreateDate", "xmp:ModifyDate") if not an.x(p)]
        if not an.xmp_present:
            missing.insert(0, "XMP metadata stream")
    else:
        missing = [k for k in ("Title", "CreationDate", "ModDate") if not an.info.get(k)]
    r.check("metadata", not missing, "Required metadata present", "Required metadata missing", missing)

    intents = [o for o in an.output_intents() if o["subtype"] == "GTS_PDFX"]
    oi_problems: list[str] = []
    if not intents:
        oi_problems.append("no GTS_PDFX output intent")
    else:
        if len(intents) > 1:
            oi_problems.append(f"{len(intents)} GTS_PDFX output intents (exactly one allowed)")
        oi = intents[0]
        if not oi["output_condition_identifier"]:
            oi_problems.append("OutputConditionIdentifier missing")
        if not oi["has_profile"]:
            if flavor == "4":
                oi_problems.append("PDF/X-4 requires an embedded DestOutputProfile")
            elif not oi["registry_name"] or oi["output_condition_identifier"] in ("", "Custom"):
                oi_problems.append("no DestOutputProfile and no registered characterization (RegistryName)")
        if flavor == "1a" and oi["has_profile"] and _intent_n(oi) != 4:
            oi_problems.append("PDF/X-1a needs a CMYK output intent")
    r.check("output-intent", not oi_problems,
            f"Output intent: {intents[0]['output_condition_identifier']}" if intents else "",
            "Output intent problems", oi_problems)  # fmt: skip
    if intents and intents[0]["has_profile"] and intents[0].get("profile_device_class") not in ("prtr", None):
        cls = intents[0].get("profile_device_class")
        r.add("output-profile-class", "warn", f"Output profile class is '{cls}', not a printer (prtr) profile")

    no_box = [f"p{p.number}" for p in an.pages if p.trim is None and p.art is None]
    r.check("page-boxes", not no_box, "Every page has a TrimBox or ArtBox", "Pages without TrimBox or ArtBox", no_box)
    both = [f"p{p.number}" for p in an.pages if p.trim is not None and p.art is not None]
    if both:
        r.add("trim-and-art", "warn", "Pages carry both TrimBox and ArtBox (only one is allowed)", both)
    nest = []
    for p in an.pages:
        bleed = p.bleed or p.crop
        for nm, box in (("BleedBox", p.bleed), ("TrimBox", p.trim), ("ArtBox", p.art), ("CropBox", p.crop)):
            if box is not None and not _inside(box, p.media):
                nest.append(f"p{p.number}: {nm} outside MediaBox")
        for nm, box in (("TrimBox", p.trim), ("ArtBox", p.art)):
            if box is not None and p.bleed is not None and not _inside(box, bleed):
                nest.append(f"p{p.number}: {nm} outside BleedBox")
    r.check("box-nesting", not nest, "Page boxes are nested correctly", "Page boxes are not nested", nest)

    device = _device_colors(an)
    col_bad = []
    n = _intent_n(intents[0]) if intents else None
    if flavor == "1a":
        rgbish = sorted(an.colors - {"DeviceCMYK", "DeviceGray", "Spot"})
        if rgbish:
            col_bad.append("only CMYK, gray and spot colour allowed; found " + ", ".join(rgbish))
    else:
        if "DeviceRGB" in device and n != 3:
            col_bad.append("DeviceRGB used with a non-RGB output intent")
        if "DeviceCMYK" in device and n not in (4, None):
            col_bad.append("DeviceCMYK used with a non-CMYK output intent")
    r.check("colors", not col_bad, "Colour spaces are allowed", "Colour space problems", col_bad)

    _font_rule(r, an)
    if flavor in ("1a", "3"):
        r.check("transparency", not an.transparency, "No transparency",
                f"{STANDARD_LABELS[std]} forbids transparency", an.transparency)  # fmt: skip
    trapped = an.info.get("Trapped", "")
    xt = an.x("pdf:Trapped")
    trap_ok = trapped in ("/True", "/False")
    trap_msg = "Info /Trapped must be /True or /False" + (f" (found {trapped})" if trapped else " (missing)")
    if trap_ok and xt and xt.lower() != trapped[1:].lower():
        trap_ok, trap_msg = False, f"Info /Trapped {trapped} disagrees with XMP pdf:Trapped {xt}"
    r.check("trapped", trap_ok, f"Trapped: {trapped[1:] if trapped else ''}", trap_msg)

    in_bleed = []
    for p in an.pages:
        bleed = p.bleed or p.crop
        for a in p.annots:
            if (
                a.flags & F_PRINT
                and a.subtype not in ("/TrapNet", "/PrinterMark")
                and a.rect
                and _overlaps(a.rect, bleed)
            ):
                in_bleed.append(f"p{p.number} {a.subtype[1:]}")
    r.check("annotations", not in_bleed, "No printing annotations inside the bleed area",
            "Printing annotations inside the bleed area", in_bleed)  # fmt: skip
    _js_rule(r, an)
    return [i for i in r.items if i["id"] not in skip]


def rules_pdfua(an: Analysis, std: str = "pdfua-1", skip: set[str] | None = None) -> list[dict[str, Any]]:
    """ISO 14289-1 machine-checkable requirements (the Matterhorn Protocol's automatable subset)."""
    r = Rules(std)
    skip = skip or set()
    if "identification" not in skip:
        ua = an.x("pdfuaid:part")
        r.check("identification", ua == "1", "XMP declares PDF/UA-1",
                f"XMP pdfuaid:part must be 1 (found {ua or 'nothing'})")  # fmt: skip
    mi = _get(an.root, "/MarkInfo")
    r.check("tagged", _is_dict(mi) and bool(_get(mi, "/Marked")), "Marked as tagged (/MarkInfo /Marked true)",
            "Not tagged: /MarkInfo /Marked is missing or false")  # fmt: skip
    if _is_dict(mi) and bool(_get(mi, "/Suspects")):
        r.add("suspects", "fail", "/MarkInfo /Suspects is true: the tagging is flagged as unreliable")
    has_tree = "/StructTreeRoot" in an.root
    r.check("struct-tree", has_tree and bool(an.struct), f"Structure tree with {len(an.struct)} element(s)",
            "No structure tree (or it is empty)")  # fmt: skip
    if an.unmapped_roles:
        r.add("role-map", "fail", "Structure types that do not map to a standard type",
              sorted(an.unmapped_roles))  # fmt: skip
    lang = _text(_get(an.root, "/Lang")).strip()
    r.check("lang", bool(lang), f"Language: {lang}", "No /Lang in the document catalog")
    title = an.x("dc:title")
    r.check("title", bool(title), f"Title: {title}", "XMP dc:title is empty")
    vp = _get(an.root, "/ViewerPreferences")
    r.check("display-doc-title", _is_dict(vp) and bool(_get(vp, "/DisplayDocTitle")),
            "Viewers show the title (DisplayDocTitle)", "/ViewerPreferences /DisplayDocTitle must be true")  # fmt: skip

    untagged = [f"p{p.number}: {p.untagged_ops} op(s)" for p in an.pages if p.untagged_ops]
    total = sum(p.untagged_ops + p.marked_ops for p in an.pages)
    r.check("untagged-content", not untagged,
            f"All {total} content operation(s) are tagged or artifacts" if total else "No page content",
            "Content outside marked content (neither tagged nor an artifact)", untagged)  # fmt: skip

    figures = [e for e in an.struct if e.type == "Figure"]
    no_alt = [f"Figure #{i + 1}" for i, e in enumerate(figures) if not e.has_alt]
    if figures:
        r.check("figures-alt", not no_alt, f"All {len(figures)} figure(s) have alternate text",
                f"{len(no_alt)} of {len(figures)} figure(s) lack /Alt", no_alt)  # fmt: skip
    else:
        r.add("figures-alt", "pass", "No Figure elements")

    heads = [e.type for e in an.struct if e.type == "H" or re.fullmatch(r"H[1-6]", e.type or "")]
    hbad: list[str] = []
    numbered = [h for h in heads if h != "H"]
    if numbered and "H" in heads:
        hbad.append("mixes H with numbered headings H1-H6")
    if numbered:
        if numbered[0] != "H1":
            hbad.append(f"first numbered heading is {numbered[0]}, not H1")
        prev = 0
        for h in numbered:
            lvl = int(h[1])
            if prev and lvl > prev + 1:
                hbad.append(f"H{prev} followed by {h}")
            prev = lvl
    r.check("headings", not hbad, f"{len(heads)} heading(s), properly nested" if heads else "No headings",
            "Heading levels are skipped or mixed", hbad)  # fmt: skip

    tables = [e for e in an.struct if e.type == "Table"]
    if tables:
        th = sum(1 for e in an.struct if e.type == "TH")
        r.check("tables", th > 0, f"{len(tables)} table(s) with {th} header cell(s)",
                f"{len(tables)} table(s) but no TH header cells")  # fmt: skip
    else:
        r.add("tables", "pass", "No tables")

    annots = [a for p in an.pages for a in p.annots if a.subtype not in ("/Popup", "/PrinterMark", "/TrapNet")]
    visible = [a for a in annots if not a.flags & (F_HIDDEN | F_INVISIBLE)]
    untag = [f"p{a.page} {a.subtype[1:]}" for a in visible if not a.struct_parent]
    r.check("annotations-tagged", not untag, "Annotations are in the structure tree",
            "Annotations without /StructParent", untag)  # fmt: skip
    links = [a for a in visible if a.subtype == "/Link"]
    bare = [f"p{a.page}" for a in links if not a.contents.strip()]
    r.check("link-alt", not bare, f"{len(links)} link(s) with descriptions" if links else "No links",
            "Links without /Contents alternate description", bare)  # fmt: skip
    widgets = [a for a in visible if a.subtype == "/Widget"]
    no_tu = [f"p{a.page}" for a in widgets if not a.tooltip.strip()]
    r.check("form-fields", not no_tu, f"{len(widgets)} form field(s) with tooltips" if widgets else "No form fields",
            "Form fields without a /TU description", no_tu)  # fmt: skip
    no_tabs = [f"p{p.number}" for p in an.pages if p.annots and not p.has_tabs_s]
    r.check("tab-order", not no_tabs, "Pages with annotations use structure tab order",
            "Pages with annotations must set /Tabs /S", no_tabs)  # fmt: skip
    _font_rule(r, an)
    if an.encrypted:
        ok = True
        try:
            ok = bool(an.pdf.allow.accessibility)
        except Exception:  # noqa: BLE001
            pass
        r.check("encryption", ok, "Encryption permits assistive technology",
                "Encryption denies content extraction for accessibility")  # fmt: skip
    _js_rule(r, an, "warn")
    return [i for i in r.items if i["id"] not in skip]


def rules_pdfe(an: Analysis, std: str = "pdfe-1", skip: set[str] | None = None) -> list[dict[str, Any]]:
    """ISO 24517-1 (PDF/E-1, engineering documents; based on PDF 1.6)."""
    r = Rules(std)
    skip = skip or set()
    if "identification" not in skip:
        v = an.x("pdfe:ISO_PDFEVersion")
        r.check("identification", v == "PDF/E-1", "XMP declares PDF/E-1",
                f"XMP pdfe:ISO_PDFEVersion must be PDF/E-1 (found {v or 'nothing'})")  # fmt: skip
    r.check("xmp-metadata", an.xmp_present and not an.xmp_error, "XMP metadata present",
            "PDF/E requires a well-formed XMP metadata stream")  # fmt: skip
    if "pdf-version" not in skip:
        r.check("pdf-version", _version_tuple(an.version) <= (1, 6), f"PDF {an.version}",
                f"PDF {an.version} is newer than PDF 1.6, which PDF/E-1 is based on")  # fmt: skip
    r.check("encryption", not an.encrypted, "Not encrypted", "Encrypted: archive copies should not be", warn=True)
    r.check("document-id", an.doc_id, "Trailer has a file identifier (/ID)", "Trailer has no file identifier (/ID)")
    _font_rule(r, an)
    _js_rule(r, an)
    bad_actions = [f"{a[1:]} x{c}" for a, c in sorted(an.actions.items()) if a in _ACTIONS_FORBIDDEN_E1]
    r.check("forbidden-actions", not bad_actions, "No forbidden actions", "Forbidden actions present", bad_actions)
    r.check("external-content", not an.external, "No external content references", "External content references",
            an.external)  # fmt: skip
    r.add("3d-content", "pass", f"{len(an.three_d)} 3D item(s) (allowed in PDF/E)" if an.three_d else "No 3D content",
          an.three_d)  # fmt: skip
    files = an.embedded_files
    r.add("attachments", "pass", f"{len(files)} embedded file(s) (allowed in PDF/E)" if files else "No attachments",
          [f["name"] for f in files])  # fmt: skip
    intents = [o for o in an.output_intents() if o["subtype"] in ("ISO_PDFE1", "GTS_PDFA1", "GTS_PDFX")]
    device = _device_colors(an)
    if device and not intents:
        r.add("output-intent", "warn", "Device colour without an output intent: colour will vary by device",
              sorted(device))  # fmt: skip
    return [i for i in r.items if i["id"] not in skip]


def rules_for(an: Analysis, std: str, skip: set[str] | None = None) -> list[dict[str, Any]]:
    if std.startswith("pdfa-"):
        return rules_pdfa(an, std, skip)
    if std.startswith("pdfx-"):
        return rules_pdfx(an, std, skip)
    if std == "pdfua-1":
        return rules_pdfua(an, std, skip)
    if std == "pdfe-1":
        return rules_pdfe(an, std, skip)
    raise HTTPException(status_code=400, detail=f"Unknown standard {std!r}")


# ---- veraPDF ----------------------------------------------------------------------------------


def verapdf_binary() -> str | None:
    return find_binary(std_settings.verapdf_bin, "verapdf")


def parse_verapdf(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract ``[{compliant, profile, failed: [rule...]}]`` from veraPDF's ``--format json`` report."""
    report = payload.get("report", payload) if isinstance(payload, dict) else {}
    out: list[dict[str, Any]] = []
    for job in report.get("jobs") or []:
        vr = job.get("validationResult")
        results = vr if isinstance(vr, list) else [vr] if isinstance(vr, dict) else []
        for v in results:
            details = v.get("details") or {}
            failed = []
            for rs in details.get("ruleSummaries") or []:
                status = str(rs.get("ruleStatus") or rs.get("status") or "").lower()
                if status not in ("failed", "fail"):
                    continue
                clause, test = rs.get("clause", "?"), rs.get("testNumber", "?")
                hits = [f"{rs.get('failedChecks', 0)} failed check(s)"]
                for chk in (rs.get("checks") or [])[:5]:
                    ctx = chk.get("context") if isinstance(chk, dict) else None
                    if ctx:
                        hits.append(str(ctx)[:160])
                failed.append(
                    {
                        "id": f"{clause}-{test}",
                        "message": str(rs.get("description") or rs.get("test") or "veraPDF rule failed"),
                        "hits": hits,
                        "specification": rs.get("specification", ""),
                    }
                )
            out.append({"compliant": bool(v.get("compliant")), "profile": v.get("profileName", ""), "failed": failed})
        if not results and job.get("taskException"):
            out.append({"compliant": False, "profile": "", "failed": [], "error": str(job.get("taskException"))})
    return out


def run_verapdf(binary: str, path: Path, flavour: str) -> list[dict[str, Any]]:
    cp = run([binary, "--format", "json", "--flavour", flavour, str(path)], timeout=std_settings.verapdf_timeout)
    text = (cp.stdout or "").strip()
    start = text.find("{")
    if start < 0:
        raise RuntimeError((cp.stderr or "no output").strip()[-400:])
    return parse_verapdf(json.loads(text[start:]))


# ---- check orchestration ---------------------------------------------------------------------


def check_document(
    an: Analysis, standard: str = "auto", path: Path | None = None, use_verapdf: bool = True
) -> tuple[dict[str, Any], list[str]]:
    """Run the rule sets for ``standard`` (or every claimed standard for ``auto``)."""
    warnings = list(an.warnings)
    claimed, claim_raw = an.claims()
    if standard == "auto":
        targets = claimed or list(DEFAULT_AUTO)
        if not claimed:
            warnings.append(
                "The document claims no PDF standard; it was checked against PDF/A-2b, PDF/X-4 and PDF/UA-1. "
                "Use Convert > PDF to PDF/A or PDF to PDF/X to produce a conforming file."
            )
    else:
        targets = [standard]
    if claim_raw.get("pdfuaid") not in (None, "1"):
        warnings.append(f"PDF/UA part {claim_raw['pdfuaid']} is claimed; PDF/UA-1 rules were applied")

    rules: list[dict[str, Any]] = []
    summary: list[dict[str, Any]] = []
    for std in targets:
        items = rules_for(an, std)
        rules.extend(items)
        summary.append(
            {
                "standard": STANDARD_LABELS[std],
                "claimed": std in claimed,
                "compliant": not any(i["status"] == "fail" for i in items),
                "failed": sum(1 for i in items if i["status"] == "fail"),
                "warnings": sum(1 for i in items if i["status"] == "warn"),
                "source": "folio",
            }
        )

    vera: dict[str, Any] = {"available": False}
    binary = verapdf_binary() if use_verapdf else None
    if binary and path is not None:
        vera["available"] = True
        if an.encrypted:
            warnings.append("veraPDF skipped: the file is encrypted")
        for idx, std in enumerate([] if an.encrypted else targets):
            fl = VERAPDF_FLAVOURS.get(std)
            if not fl:
                continue
            try:
                results = run_verapdf(binary, path, fl)
            except HTTPException as e:
                warnings.append(f"veraPDF ({STANDARD_LABELS[std]}): {e.detail}")
                continue
            except Exception as e:  # noqa: BLE001
                warnings.append(f"veraPDF ({STANDARD_LABELS[std]}) failed: {e}")
                continue
            if not results:
                warnings.append(f"veraPDF ({STANDARD_LABELS[std]}) returned no validation result")
                continue
            res = results[0]
            if res.get("error"):
                warnings.append(f"veraPDF ({STANDARD_LABELS[std]}): {res['error']}")
                continue
            rules.append(
                {
                    "standard": std,
                    "id": "verapdf",
                    "status": "pass" if res["compliant"] else "fail",
                    "message": f"veraPDF {res.get('profile') or fl}: "
                    + ("compliant" if res["compliant"] else f"{len(res['failed'])} rule(s) failed"),
                    "hits": [],
                    "source": "verapdf",
                }
            )
            for f in res["failed"]:
                rules.append({"standard": std, "id": f["id"], "status": "fail", "message": f["message"],
                              "hits": _cap(f["hits"]), "source": "verapdf"})  # fmt: skip
            summary[idx].update(compliant=res["compliant"], source="verapdf")
            summary[idx]["failed"] = sum(1 for i in rules if i["standard"] == std and i["status"] == "fail")
    elif use_verapdf:
        vera["hint"] = "Install veraPDF (verapdf.org) and put it on PATH or set FOLIO_VERAPDF_BIN for ISO validation"

    data = {
        "claimed": [STANDARD_LABELS[c] for c in claimed],
        "claims": claim_raw,
        "checked_against": [STANDARD_LABELS[t] for t in targets],
        "compliant": all(s["compliant"] for s in summary),
        "summary": summary,
        "rules": rules,
        "pdf_version": an.version,
        "output_intents": [{k: v for k, v in o.items() if not k.startswith("_")} for o in an.output_intents()],
        "verapdf": vera,
    }
    return data, warnings


# ---- request models ---------------------------------------------------------------------------


class _FileReq(BaseModel):
    file_id: str
    password: str | None = None


class CheckRequest(_FileReq):
    standard: StandardId = "auto"
    use_verapdf: bool = True


class PdfxRequest(_FileReq):
    flavor: Literal["x-1a", "x-3", "x-4"] = "x-4"
    output_intent: str = Field(default="sRGB", description="sRGB | FOGRA39 | SWOP | custom | <ICC file_id>")
    icc_file_id: str | None = None
    title: str | None = Field(default=None, max_length=1000)
    trapped: bool = False


class PdfuaDeclareRequest(_FileReq):
    title: str | None = Field(default=None, max_length=1000)
    lang: str | None = Field(default=None, max_length=35)
    force: bool = False


class PdfeDeclareRequest(_FileReq):
    title: str | None = Field(default=None, max_length=1000)
    force: bool = False


class OutputIntentRequest(_FileReq):
    profile: str = Field(default="sRGB", description="sRGB | FOGRA39 | SWOP | custom | <ICC file_id>")
    icc_file_id: str | None = None
    subtype: Literal["all", "GTS_PDFA1", "GTS_PDFX", "ISO_PDFE1"] = "all"
    identifier: str | None = Field(default=None, max_length=200)
    condition: str | None = Field(default=None, max_length=500)
    replace: bool = True


_LANG_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$")


# ---- writing helpers --------------------------------------------------------------------------


def _set_title(pdf: pikepdf.Pdf, meta: Any, title: str) -> None:
    meta["dc:title"] = title
    pdf.docinfo["/Title"] = pikepdf.String(title)


def _save(pdf: pikepdf.Pdf, name: str, **kw: Any):
    out_id, out_path = store.output_path(name)
    pdf.save(out_path, **kw)
    return store.register_output(out_id, out_path, "application/pdf")


def _head(path: Path) -> bytes:
    with path.open("rb") as f:
        return f.read(1024)


def _fail_detail(label: str, items: list[dict[str, Any]]) -> str:
    failed = [i for i in items if i["status"] == "fail"]
    parts = "; ".join(f"{i['id']}: {i['message']}" for i in failed[:8])
    more = f" (+{len(failed) - 8} more)" if len(failed) > 8 else ""
    return (
        f"Not {label} compliant, {len(failed)} rule(s) failed: {parts}{more}. "
        "Fix the document (or set force to declare anyway)."
    )


def apply_pdfx(
    src: Path,
    dst: Path,
    flavor: str,
    prof: IccProfile,
    ident: dict[str, str],
    title: str | None,
    trapped: bool,
    password: str | None = None,
) -> list[str]:
    """Write PDF/X identification into a (Ghostscript-normalised) PDF with pikepdf.

    Sets the GTS_PDFX output intent, Info ``/GTS_PDFXVersion`` (+ ``/GTS_PDFXConformance`` for X-1a),
    ``/Trapped``, ``/Title`` and dates, the matching XMP properties, a TrimBox on every page that has
    neither TrimBox nor ArtBox (from the CropBox, else MediaBox), clamps boxes into the MediaBox, and
    saves with the version the flavour requires (no object streams for PDF 1.4).
    """
    warnings: list[str] = []
    version = PDFX_VERSION[flavor]
    level = PDFX_LEVEL[flavor]
    pdf = _open_pike(src, password)
    try:
        # One profile for every intent: a PDF/A claim that survived Ghostscript keeps a GTS_PDFA1
        # intent pointing at the same ICC stream (PDF/A forbids intents with different profiles).
        had_pdfa = any(_name(_get(oi, "/S")) == "/GTS_PDFA1" for oi in pdf.Root.get("/OutputIntents") or [])
        pdf.Root.OutputIntents = pikepdf.Array()
        set_output_intents(pdf, prof, ident, ["GTS_PDFX", "GTS_PDFA1"] if had_pdfa else ["GTS_PDFX"])
        now = _dt.datetime.now().astimezone().replace(microsecond=0)
        title = (title or "").strip() or _text(pdf.docinfo.get("/Title")).strip() or src.stem
        trap = pikepdf.Name("/True") if trapped else pikepdf.Name("/False")
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=True) as meta:
            _set_title(pdf, meta, title)
            meta["pdfxid:GTS_PDFXVersion"] = version
            if flavor != "x-4":
                meta["pdfx:GTS_PDFXVersion"] = version
                if flavor == "x-1a":
                    meta["pdfx:GTS_PDFXConformance"] = version
            meta["pdf:Trapped"] = "True" if trapped else "False"
            created = _parse_pdf_date(_text(pdf.docinfo.get("/CreationDate"))) or now
            meta["xmp:CreateDate"] = created.isoformat()
            meta["xmp:ModifyDate"] = now.isoformat()
            meta["xmp:MetadataDate"] = now.isoformat()
        info = pdf.docinfo
        info["/GTS_PDFXVersion"] = pikepdf.String(version)
        if flavor == "x-1a":
            info["/GTS_PDFXConformance"] = pikepdf.String(version)
        elif "/GTS_PDFXConformance" in info:
            del info["/GTS_PDFXConformance"]
        info["/Trapped"] = trap
        info["/Title"] = pikepdf.String(title)
        if "/CreationDate" not in info:
            info["/CreationDate"] = pikepdf.String(_pdf_date(created))
        info["/ModDate"] = pikepdf.String(_pdf_date(now))

        added = clamped = 0
        for page in pdf.pages:
            po = page.obj
            media = _rect(_inherited(po, "/MediaBox")) or [0.0, 0.0, 612.0, 792.0]
            crop = _rect(_inherited(po, "/CropBox")) or media
            for key in ("/CropBox", "/BleedBox", "/TrimBox", "/ArtBox"):
                if key in po:
                    box = _rect(po[key])
                    if box is not None and not _inside(box, media):
                        po[key] = pikepdf.Array(_intersect(box, media))
                        clamped += 1
            if "/TrimBox" not in po and "/ArtBox" not in po:
                po.TrimBox = pikepdf.Array(_intersect(crop, media))
                added += 1
            if "/BleedBox" in po and "/TrimBox" in po:
                bleed, trim = _rect(po.BleedBox), _rect(po.TrimBox)
                if bleed and trim and not _inside(trim, bleed):
                    po.TrimBox = pikepdf.Array(_intersect(trim, bleed))
                    clamped += 1
        if added:
            warnings.append(
                f"Added a TrimBox (from the CropBox/MediaBox) to {added} page(s); check it with your printer"
            )
        if clamped:
            warnings.append(f"Clamped {clamped} page box(es) into the MediaBox/BleedBox")
        if "/Encrypt" in pdf.trailer or pdf.is_encrypted:
            warnings.append("Encryption removed: PDF/X does not allow it")
        kw: dict[str, Any] = {"force_version": level, "encryption": False}
        if level == "1.4":
            kw["object_stream_mode"] = pikepdf.ObjectStreamMode.disable
        pdf.save(dst, **kw)
    finally:
        pdf.close()
    return warnings


def ghostscript_binary() -> str | None:
    return find_binary(std_settings.gs_bin, "gs", "gswin64c", "gswin32c")


def _ps_string(s: str) -> str:
    """A PostScript string literal; non-ASCII text becomes a UTF-16BE hex string with BOM."""
    if all(32 <= ord(c) < 127 for c in s):
        return "(" + s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"
    return "<FEFF" + s.encode("utf-16-be").hex().upper() + ">"


def pdfx_def_ps(icc_path: Path, prof: IccProfile, ident: dict[str, str], flavor: str, title: str, trapped: bool) -> str:
    """A PDFX_def.ps prefix file (after Ghostscript's lib/PDFX_def.ps) with our output intent."""
    icc = _ps_string(icc_path.as_posix())
    return f"""%!PS
% PDF/X definition generated by Folio PDF
/ICCProfile {icc} def
[ /GTS_PDFXVersion {_ps_string(PDFX_VERSION[flavor])}
  /Title {_ps_string(title)}
  /Trapped /{"True" if trapped else "False"}
  /DOCINFO pdfmark
[/_objdef {{icc_PDFX}} /type /stream /OBJ pdfmark
[{{icc_PDFX}} << /N {prof.n} >> /PUT pdfmark
[{{icc_PDFX}} ICCProfile (r) file /PUT pdfmark
[/_objdef {{OutputIntent_PDFX}} /type /dict /OBJ pdfmark
[{{OutputIntent_PDFX}} <<
  /Type /OutputIntent
  /S /GTS_PDFX
  /OutputCondition {_ps_string(ident.get("condition") or "")}
  /Info {_ps_string(ident.get("info") or "")}
  /OutputConditionIdentifier {_ps_string(ident.get("identifier") or "Custom")}
  /RegistryName {_ps_string(ident.get("registry") or "")}
  /DestOutputProfile {{icc_PDFX}}
>> /PUT pdfmark
[{{Catalog}} << /OutputIntents [ {{OutputIntent_PDFX}} ] >> /PUT pdfmark
"""


def ghostscript_pdfx_cmd(
    gs: str,
    src: Path,
    dst: Path,
    def_ps: Path,
    icc_path: Path,
    flavor: str,
    prof: IccProfile,
    flatten: bool,
    password: str | None,
) -> list[str]:
    cmd = [
        gs, "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
        f"-dCompatibilityLevel={PDFX_LEVEL[flavor]}",
        "-dEmbedAllFonts=true", "-dSubsetFonts=true", "-dAutoRotatePages=/None",
        "-dDownsampleColorImages=false", "-dDownsampleGrayImages=false", "-dDownsampleMonoImages=false",
        f"--permit-file-read={icc_path.parent.as_posix()}/",
    ]  # fmt: skip
    if flavor in ("x-1a", "x-3"):
        model = "CMYK" if prof.n == 4 or flavor == "x-1a" else ("Gray" if prof.n == 1 else "RGB")
        cmd += [
            "-dPDFX",
            f"-sColorConversionStrategy={model}",
            f"-sProcessColorModel=Device{model}",
            f"-sOutputICCProfile={icc_path.as_posix()}",
        ]
        if flatten:
            cmd.append("-dHaveTransparency=false")
    else:
        cmd.append("-sColorConversionStrategy=LeaveColorUnchanged")
    if password:
        cmd.append(f"-sPDFPassword={password}")
    cmd.append(f"-sOutputFile={dst}")
    if flavor in ("x-1a", "x-3"):
        cmd.append(str(def_ps))
    cmd.append(str(src))
    return cmd


# ---- endpoints --------------------------------------------------------------------------------


@router.post("/check", response_model=ToolResult)
def check(req: CheckRequest):
    """Check claimed (or requested) PDF/A, PDF/X, PDF/UA and PDF/E conformance."""
    sf = require_pdf(req.file_id)
    an = open_analysis(sf.fs_path, req.password)
    try:
        data, warnings = check_document(an, req.standard, sf.fs_path, req.use_verapdf)
    finally:
        an.close()
    return ToolResult(outputs=[], data=data, warnings=warnings)


@router.post("/pdfx", response_model=JobOut)
def pdf_to_pdfx(req: PdfxRequest):
    """Convert to PDF/X-1a, X-3 or X-4 through Ghostscript pdfwrite, then finish identification with pikepdf."""
    sf = require_pdf(req.file_id)
    preset = req.output_intent
    prof, ident = resolve_intent(preset, req.icc_file_id)
    if req.flavor == "x-1a" and prof.n != 4:
        raise HTTPException(
            status_code=400,
            detail="PDF/X-1a needs a CMYK output intent (FOGRA39, SWOP or a custom CMYK ICC profile); "
            "sRGB is only possible for PDF/X-3 or PDF/X-4.",
        )
    gs = ghostscript_binary()
    if not gs:
        raise HTTPException(
            status_code=501,
            detail="PDF/X conversion requires Ghostscript; install it and set FOLIO_GS_BIN "
            "(winget install ArtifexSoftware.GhostScript / brew install ghostscript / apt install ghostscript).",
        )
    an = open_analysis(sf.fs_path, req.password)
    try:
        has_transparency = bool(an.transparency or any(p.group_transparency for p in an.pages))
        doc_title = an.info.get("Title", "")
    finally:
        an.close()
    title = (req.title or "").strip() or doc_title or Path(sf.name).stem

    def work(progress):
        warnings: list[str] = []
        if prof.device_class != "prtr":
            warnings.append(
                f"The output intent profile is a '{prof.device_class}' profile, not a printing condition; "
                "ask your printer for their CMYK characterization."
            )
        if has_transparency and req.flavor in ("x-1a", "x-3"):
            warnings.append(f"{PDFX_VERSION[req.flavor]} forbids transparency: Ghostscript flattened it")
        with tempfile.TemporaryDirectory(prefix="folio-pdfx-") as tmp:
            t = Path(tmp)
            icc_path = t / "output-intent.icc"
            icc_path.write_bytes(prof.data)
            def_ps = t / "PDFX_def.ps"
            def_ps.write_text(pdfx_def_ps(icc_path, prof, ident, req.flavor, title, req.trapped), encoding="latin-1")
            gs_out = t / "gs.pdf"
            progress(0.1, "Ghostscript: normalising fonts and colour")
            cmd = ghostscript_pdfx_cmd(gs, sf.fs_path, gs_out, def_ps, icc_path, req.flavor, prof,
                                       has_transparency, req.password)  # fmt: skip
            cp = run(cmd, timeout=1800, cwd=t)
            if cp.returncode != 0 or not gs_out.exists() or gs_out.stat().st_size == 0:
                raise HTTPException(status_code=500, detail=f"Ghostscript failed: {(cp.stderr or cp.stdout)[-800:]}")
            progress(0.75, "Writing PDF/X identification")
            out_id, out_path = store.output_path(with_suffix(sf.name, f"-pdf{req.flavor.replace('-', '')}"))
            warnings += apply_pdfx(gs_out, out_path, req.flavor, prof, ident, title, req.trapped)
        out = store.register_output(out_id, out_path, "application/pdf")
        progress(0.9, "Checking the result")
        an2 = open_analysis(out.fs_path)
        try:
            result, check_warnings = check_document(an2, "pdf" + req.flavor, out.fs_path, False)
        finally:
            an2.close()
        data = {
            "pdfx_version": PDFX_VERSION[req.flavor],
            "output_intent": {**ident, **prof.summary()},
            **result,
        }
        if not result["compliant"]:
            warnings.append("The converted file still fails some PDF/X rules; see the rule list")
        return ToolResult(outputs=[file_out(out)], data=data, warnings=warnings + check_warnings)

    return jobs.submit(work)


@router.post("/pdfua/declare", response_model=ToolResult)
def declare_pdfua(req: PdfuaDeclareRequest):
    """Declare PDF/UA-1: run the UA checks (with the new title/language applied) and, if they pass
    (or ``force``), write ``pdfuaid:part=1``, ``/Lang``, ``dc:title`` and ``/DisplayDocTitle true``."""
    sf = require_pdf(req.file_id)
    lang = (req.lang or "").strip()
    if lang and not _LANG_RE.match(lang):
        raise HTTPException(status_code=400, detail=f"Invalid language tag {lang!r}; use BCP 47 like en-US or de")
    pdf = _open_pike(sf.fs_path, req.password)
    try:
        title = (req.title or "").strip()
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=True) as meta:
            title = title or _text(meta.get("dc:title")).strip() or _text(pdf.docinfo.get("/Title")).strip()
            if title:
                _set_title(pdf, meta, title)
        if lang:
            pdf.Root.Lang = pikepdf.String(lang)
        vp = pdf.Root.get("/ViewerPreferences")
        if not _is_dict(vp):
            vp = pikepdf.Dictionary()
            pdf.Root.ViewerPreferences = vp
        vp.DisplayDocTitle = True
        an = Analysis(pdf, _head(sf.fs_path), owned=False)
        items = rules_pdfua(an, skip={"identification"})
        compliant = not any(i["status"] == "fail" for i in items)
        if not compliant and not req.force:
            raise HTTPException(status_code=422, detail=_fail_detail("PDF/UA-1", items))
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=True) as meta:
            meta["pdfuaid:part"] = "1"
        out = _save(pdf, with_suffix(sf.name, "-pdfua"))
        lang = lang or _text(pdf.Root.get("/Lang"))
    finally:
        pdf.close()
    warnings = list(an.warnings)
    if not compliant:
        warnings.append("Declared PDF/UA-1 although some rules fail (force); fix them before publishing")
    return ToolResult(
        outputs=[file_out(out)],
        data={
            "declared": "PDF/UA-1",
            "title": title,
            "lang": lang,
            "compliant": compliant,
            "rules": items,
        },
        warnings=warnings,
    )


@router.post("/pdfe/declare", response_model=ToolResult)
def declare_pdfe(req: PdfeDeclareRequest):
    """Declare PDF/E-1: basic engineering-archive checks, then ``pdfe:ISO_PDFEVersion`` and PDF 1.6."""
    sf = require_pdf(req.file_id)
    pdf = _open_pike(sf.fs_path, req.password)
    warnings: list[str] = []
    try:
        if req.title and req.title.strip():
            with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=True) as meta:
                _set_title(pdf, meta, req.title.strip())
        an = Analysis(pdf, _head(sf.fs_path), owned=False)
        items = rules_pdfe(an, skip={"identification", "pdf-version", "xmp-metadata"})
        compliant = not any(i["status"] == "fail" for i in items)
        if not compliant and not req.force:
            raise HTTPException(status_code=422, detail=_fail_detail("PDF/E-1", items))
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=True) as meta:
            meta["{%s}ISO_PDFEVersion" % NS["pdfe"]] = "PDF/E-1"  # noqa: UP031 - braces belong to Clark notation
        version = an.version
        kw: dict[str, Any] = {}
        if _version_tuple(version) > (1, 6):
            kw["force_version"] = "1.6"
            warnings.append(f"Header version lowered from {version} to 1.6 (PDF/E-1 is based on PDF 1.6)")
        elif _version_tuple(version) < (1, 6):
            kw["min_version"] = "1.6"
        if kw.get("force_version") or kw.get("min_version"):
            kw["fix_metadata_version"] = True
        out = _save(pdf, with_suffix(sf.name, "-pdfe"), **kw)
    finally:
        pdf.close()
    if not compliant:
        warnings.append("Declared PDF/E-1 although some rules fail (force)")
    return ToolResult(
        outputs=[file_out(out)],
        data={"declared": "PDF/E-1", "compliant": compliant, "rules": items},
        warnings=list(an.warnings) + warnings,
    )


@router.get("/output-intents/{file_id}", response_model=ToolResult)
def list_output_intents(file_id: str, password: str | None = Query(default=None)):
    """List the document's output intents with their ICC profile details."""
    sf = require_pdf(file_id)
    pdf = _open_pike(sf.fs_path, password)
    try:
        intents = [describe_intent(oi, i) for i, oi in enumerate(pdf.Root.get("/OutputIntents") or []) if _is_dict(oi)]
    finally:
        pdf.close()
    return ToolResult(outputs=[], data={"count": len(intents), "output_intents": intents})


@router.post("/output-intent", response_model=ToolResult)
def set_output_intent(req: OutputIntentRequest):
    """Embed an ICC output intent (built-in sRGB, FOGRA39/SWOP from FOLIO_ICC_DIR, or an uploaded profile)."""
    sf = require_pdf(req.file_id)
    prof, ident = resolve_intent(req.profile, req.icc_file_id)
    if req.identifier and req.identifier.strip():
        ident["identifier"] = req.identifier.strip()
    if req.condition and req.condition.strip():
        ident["condition"] = ident["info"] = req.condition.strip()
    subtypes = ["GTS_PDFA1", "GTS_PDFX"] if req.subtype == "all" else [req.subtype]
    pdf = _open_pike(sf.fs_path, req.password)
    warnings: list[str] = []
    try:
        if not req.replace:
            others = {
                _get(oi, "/DestOutputProfile").objgen
                for oi in pdf.Root.get("/OutputIntents") or []
                if isinstance(_get(oi, "/DestOutputProfile"), pikepdf.Stream)
            }
            if others:
                warnings.append("The document now carries output intents with different profiles; PDF/A forbids that")
        set_output_intents(pdf, prof, ident, subtypes, replace=req.replace)
        intents = [describe_intent(oi, i) for i, oi in enumerate(pdf.Root.OutputIntents)]
        out = _save(pdf, with_suffix(sf.name, "-intent"))
    finally:
        pdf.close()
    if prof.device_class != "prtr" and "GTS_PDFX" in subtypes:
        warnings.append(f"'{prof.description or prof.color_space}' is a display profile; PDF/X expects a print profile")
    return ToolResult(outputs=[file_out(out)], data={"output_intents": intents, "profile": prof.summary()},
                      warnings=warnings)  # fmt: skip
