"""Advanced PDF Optimizer: audit space usage and a full Acrobat-style optimizer control panel.

PDF mechanics in one paragraph: a PDF is a graph of numbered (indirect) objects reachable from the
trailer (``/Root`` catalog and ``/Info``). Bytes live mostly in streams: image XObjects
(``/Subtype /Image``, encoded with ``/Filter``s such as DCTDecode/JPXDecode/FlateDecode/CCITTFaxDecode,
optionally soft-masked through ``/SMask``), embedded font programs (``/FontFile``/``FontFile2``/
``FontFile3`` hanging off a ``/FontDescriptor``), page content streams (``/Contents``) and form
XObjects. Everything else (annotations, the structure tree, outlines, name trees, XMP ``/Metadata``,
page ``/Thumb`` images, ``/PieceInfo`` private application data, JavaScript actions) is ordinary
dictionaries and small streams. The audit walks that graph with pikepdf from each owner (page,
catalog entry, annotation, font) and attributes every object to the first category that claims it.
The optimizer runs two passes: a PyMuPDF pass for operations that need a renderer or font engine
(transparency flattening, form flattening/reset, font subsetting, content-stream cleaning and
duplicate-object removal) and a pikepdf pass for object surgery (image resampling and recompression
in place, discarding objects and user data, destination clean-up, unembedding standard fonts) and the
final write (object streams, Flate recompression, linearization and the header version).
"""

from __future__ import annotations

import io
import json
import math
import re
import shutil
import subprocess
import tempfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal

import pikepdf
import pymupdf
from fastapi import APIRouter, Depends, HTTPException
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import Principal, get_principal
from ..config import settings
from ..db import get_db, iso
from ..jobs import ProgressFn, jobs
from ..models.optimizer import OptimizerPreset
from ..pdfutil import file_out, find_binary, open_pdf, require_pdf, with_suffix
from ..schemas import JobOut, ToolResult
from ..storage import StoredFile, store

router = APIRouter(prefix="/api/optimizer", tags=["optimizer"])

# ---- plan gating (merged into app.plans at import time) ----------------------------------------

TOOL_TIERS: dict[str, str] = {"space-audit": "free", "pdf-optimizer": "pro", "optimizer-presets": "pro"}
TOOL_LABELS: dict[str, str] = {
    "space-audit": "Audit space usage",
    "pdf-optimizer": "PDF Optimizer",
    "optimizer-presets": "Saved PDF Optimizer settings",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/optimizer/audit"): "space-audit",
    ("POST", "/api/optimizer/optimize"): "pdf-optimizer",
    ("POST", "/api/optimizer/presets/custom"): "optimizer-presets",
    ("PUT", "/api/optimizer/presets/custom/{preset_id}"): "optimizer-presets",
    ("DELETE", "/api/optimizer/presets/custom/{preset_id}"): "optimizer-presets",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = {"space-audit", "optimizer-presets"}
FEATURES: dict[str, list[str]] = {
    "free": ["Audit space usage: see exactly which images, fonts and objects make a PDF big"],
    "pro": [
        "PDF Optimizer: per-image downsampling and recompression, font subsetting, transparency "
        "flattening, discard objects and user data, clean-up, fast web view and version control",
        "PDF Optimizer: JBIG2 and CCITT for scans, region-only transparency flattening and saved custom settings",
    ],
}


class OptimizerEnv(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    jbig2_bin: str = ""  # FOLIO_JBIG2_BIN: explicit jbig2enc binary ("jbig2" on PATH otherwise)


osettings = OptimizerEnv()
MAX_CUSTOM_PRESETS = 100

# =================================================================================================
# helpers
# =================================================================================================


class _Base(BaseModel):
    file_id: str | None = None
    file_ids: list[str] | None = None
    password: str | None = None

    def first_id(self) -> str:
        ids = list(self.file_ids or [])
        if self.file_id and self.file_id not in ids:
            ids.insert(0, self.file_id)
        if not ids:
            raise HTTPException(status_code=400, detail="Provide file_id")
        if len(ids) > 1:
            raise HTTPException(status_code=400, detail="This tool works on one PDF at a time")
        return ids[0]


def _is_dict(o: Any) -> bool:
    return isinstance(o, (Dictionary, Stream))


def _name(o: Any) -> str | None:
    """``/DCTDecode`` -> ``DCTDecode``; None for non-names."""
    if isinstance(o, Name):
        return str(o)[1:]
    return None


def _get(o: Any, key: str) -> Any:
    if _is_dict(o):
        try:
            return o.get(key)
        except Exception:  # noqa: BLE001 - damaged objects
            return None
    return None


def _items(o: Any) -> Iterator[tuple[str, Any]]:
    try:
        yield from o.items()
    except Exception:  # noqa: BLE001
        return


def _filters(o: Stream) -> list[str]:
    f = _get(o, "/Filter")
    if isinstance(f, Array):
        return [n for n in (_name(x) for x in f) if n]
    n = _name(f)
    return [n] if n else []


def _open_pike(path: Path, password: str | None) -> pikepdf.Pdf:
    try:
        return pikepdf.open(path, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"The PDF could not be parsed: {e}") from e


def _page_objgens(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    return {p.obj.objgen for p in pdf.pages}


def _colorspace_label(cs: Any) -> str:
    if cs is None:
        return "none"
    n = _name(cs)
    if n:
        return n
    if isinstance(cs, Array) and len(cs):
        head = _name(cs[0]) or "?"
        if head == "ICCBased" and len(cs) > 1:
            comps = {1: "Gray", 3: "RGB", 4: "CMYK"}.get(int(_get(cs[1], "/N") or 0), "")
            return f"ICCBased {comps}".strip()
        if head == "Indexed" and len(cs) > 1:
            return f"Indexed ({_colorspace_label(cs[1])})"
        return head
    return "unknown"


def _components(cs: Any) -> int | None:
    """Number of colour components of a colour space, or None if unsupported here."""
    n = _name(cs)
    if n in ("DeviceGray", "CalGray", "G"):
        return 1
    if n in ("DeviceRGB", "CalRGB", "RGB"):
        return 3
    if n in ("DeviceCMYK", "CMYK"):
        return 4
    if isinstance(cs, Array) and len(cs):
        head = _name(cs[0])
        if head == "ICCBased" and len(cs) > 1:
            return int(_get(cs[1], "/N") or 0) or None
        if head in ("CalRGB", "Lab"):
            return 3 if head == "CalRGB" else None
        if head == "CalGray":
            return 1
    return None


# =================================================================================================
# space audit
# =================================================================================================

CATEGORIES: list[tuple[str, str]] = [
    ("images", "Images"),
    ("fonts", "Fonts"),
    ("content", "Content streams & graphics resources"),
    ("xobjects", "Form XObjects"),
    ("annotations", "Annotations & form fields"),
    ("links", "Link annotations"),
    ("structure", "Structure tree (tags)"),
    ("navigation", "Bookmarks, named destinations & page labels"),
    ("attachments", "Attachments"),
    ("metadata", "Metadata (XMP & document info)"),
    ("thumbnails", "Thumbnails"),
    ("javascript", "JavaScript"),
    ("pieceinfo", "PieceInfo private data"),
    ("overhead", "Document overhead"),
]
_CAT_LABEL = dict(CATEGORIES)
_BOUNDARY = "__boundary__"
_SKIP_WALK_KEYS = {"/Parent", "/P", "/Pg", "/Page", "/StructParent", "/StructParents"}
_MULTIMEDIA = {"Screen", "Movie", "Sound", "RichMedia", "3D"}
_NOT_COMMENTS = {"Widget", "Link", "PrinterMark", "TrapNet", "Watermark"} | _MULTIMEDIA | {"FileAttachment"}


def _intrinsic(o: Any) -> str | None:
    """The category an object belongs to by its own type, or ``_BOUNDARY`` for graph boundaries."""
    if not _is_dict(o):
        return None
    t = _name(_get(o, "/Type"))
    st = _name(_get(o, "/Subtype"))
    if t in ("Page", "Pages", "Catalog", "ObjStm", "XRef"):
        return _BOUNDARY
    if isinstance(o, Stream) and st == "Image":
        return "images"
    if t in ("Font", "FontDescriptor"):
        return "fonts"
    if t == "Annot" or (st and _get(o, "/Rect") is not None and t is None and not isinstance(o, Stream)):
        return "links" if st == "Link" else "annotations"
    if t == "Metadata" or (isinstance(o, Stream) and st == "XML"):
        return "metadata"
    if t in ("EmbeddedFile", "Filespec"):
        return "attachments"
    if t in ("StructElem", "StructTreeRoot"):
        return "structure"
    if _name(_get(o, "/S")) == "JavaScript":
        return "javascript"
    return None


class _Auditor:
    """Attribute every indirect object of a PDF to a space-usage category."""

    def __init__(self, pdf: pikepdf.Pdf, total_bytes: int) -> None:
        self.pdf = pdf
        self.total = total_bytes
        self.owner: dict[tuple[int, int], str] = {}
        self.page_of: dict[tuple[int, int], int] = {}
        self.desc: dict[tuple[int, int], str] = {}
        self.sizes: dict[tuple[int, int], int] = {}
        self.streams: set[tuple[int, int]] = set()
        self.container_bytes = 0  # object streams + xref streams

    # ---- sizing ------------------------------------------------------------------------------
    def _measure(self) -> None:
        for o in self.pdf.objects:
            if not o.is_indirect:
                continue
            og = o.objgen
            try:
                if isinstance(o, Stream):
                    raw = len(o.read_raw_bytes())
                    head = len(o.stream_dict.unparse(resolved=True)) + 40
                    if _name(_get(o, "/Type")) in ("ObjStm", "XRef"):
                        self.container_bytes += raw + head
                        continue
                    self.sizes[og] = raw + head
                    self.streams.add(og)
                else:
                    self.sizes[og] = len(o.unparse(resolved=True)) + 20
            except Exception:  # noqa: BLE001 - unreadable/damaged object
                self.sizes[og] = 0
        # Objects packed into object streams are compressed: scale their estimated size down so the
        # per-category numbers add up to (about) the real file size.
        if self.container_bytes:
            loose = sum(v for k, v in self.sizes.items() if k not in self.streams)
            if loose > self.container_bytes:
                f = self.container_bytes / loose
                for k in list(self.sizes):
                    if k not in self.streams:
                        self.sizes[k] = int(self.sizes[k] * f)

    # ---- graph walk ---------------------------------------------------------------------------
    def claim(self, root: Any, cat: str, page: int | None = None, desc: str | None = None) -> None:
        """Assign ``root`` and everything reachable from it (and not yet owned) to ``cat``.

        Traversal stops at objects that intrinsically belong to another category (a font reached from
        a form XObject belongs to fonts) and at page-tree nodes.
        """
        if root is None:
            return
        stack: list[tuple[Any, bool]] = [(root, True)]
        while stack:
            o, forced = stack.pop()
            if not isinstance(o, (Dictionary, Array, Stream)):
                continue
            if o.is_indirect:
                og = o.objgen
                if og in self.owner:
                    continue
                kind = _intrinsic(o)
                if kind == _BOUNDARY or (kind is not None and kind != cat and not forced):
                    continue
                self.owner[og] = cat
                if page is not None:
                    self.page_of.setdefault(og, page)
                if desc and forced:
                    self.desc.setdefault(og, desc)
            if isinstance(o, Array):
                for v in o:
                    stack.append((v, False))
            else:
                for k, v in _items(o):
                    if k in _SKIP_WALK_KEYS:
                        continue
                    stack.append((v, False))

    def run(self) -> dict:
        pdf = self.pdf
        self._measure()
        root = pdf.Root
        names = _get(root, "/Names")
        pages = list(pdf.pages)

        # Specific owners first, broad ones last.
        for i, p in enumerate(pages):
            self.claim(_get(p.obj, "/Thumb"), "thumbnails", i, "Page thumbnail")
        self.claim(_get(root, "/Metadata"), "metadata", None, "Document XMP metadata")
        self.claim(_get(pdf.trailer, "/Info"), "metadata", None, "Document info dictionary")
        self.claim(_get(names, "/EmbeddedFiles"), "attachments")
        self.claim(_get(root, "/AF"), "attachments")
        self.claim(_get(names, "/JavaScript"), "javascript")
        oa = _get(root, "/OpenAction")
        if _name(_get(oa, "/S")) == "JavaScript":
            self.claim(oa, "javascript")
        self.claim(_get(root, "/AA"), "javascript")
        self.claim(_get(root, "/PieceInfo"), "pieceinfo", None, "Document PieceInfo")
        for i, p in enumerate(pages):
            self.claim(_get(p.obj, "/PieceInfo"), "pieceinfo", i, "Page PieceInfo")
            self.claim(_get(p.obj, "/AA"), "javascript", i)
        for o in pdf.objects:  # PieceInfo on form XObjects and other objects
            pi = _get(o, "/PieceInfo")
            if pi is not None:
                self.claim(pi, "pieceinfo", None, "PieceInfo")
        for i, p in enumerate(pages):
            annots = _get(p.obj, "/Annots")
            if isinstance(annots, Array):
                for a in annots:
                    st = _name(_get(a, "/Subtype")) or "Annot"
                    self.claim(a, "links" if st == "Link" else "annotations", i, f"{st} annotation")
        self.claim(_get(root, "/AcroForm"), "annotations", None, "AcroForm dictionary")
        for i, p in enumerate(pages):
            contents = _get(p.obj, "/Contents")
            for c in contents if isinstance(contents, Array) else [contents]:
                self.claim(c, "content", i, "Page content stream")
            res = _get(p.obj, "/Resources")
            for fname, font in _items(_get(res, "/Font")):
                self.claim(font, "fonts", i, f"Font {fname[1:]}")
            for xname, xo in _items(_get(res, "/XObject")):
                st = _name(_get(xo, "/Subtype"))
                self.claim(xo, "images" if st == "Image" else "xobjects", i, f"{st or 'XObject'} {xname[1:]}")
            self.claim(res, "content", i)
        self.claim(_get(root, "/StructTreeRoot"), "structure", None, "Structure tree root")
        self.claim(_get(root, "/Outlines"), "navigation", None, "Bookmarks (outline)")
        self.claim(_get(names, "/Dests"), "navigation", None, "Named destinations")
        self.claim(_get(root, "/Dests"), "navigation", None, "Named destinations")
        self.claim(_get(root, "/PageLabels"), "navigation", None, "Page labels")
        self.claim(_get(root, "/Threads"), "navigation", None, "Article threads")
        # Anything typed but unreached (fonts inside form XObjects, images in patterns...).
        for o in pdf.objects:
            kind = _intrinsic(o)
            if kind and kind != _BOUNDARY and o.is_indirect and o.objgen not in self.owner:
                self.claim(o, kind)
        for o in pdf.objects:
            if _is_dict(o) and o.is_indirect and o.objgen not in self.owner:
                if isinstance(o, Stream) and _name(_get(o, "/Subtype")) == "Form":
                    self.claim(o, "xobjects")

        return self._report()

    # ---- report -------------------------------------------------------------------------------
    def _report(self) -> dict:
        pdf = self.pdf
        by_cat: dict[str, list[int]] = {k: [0, 0] for k, _ in CATEGORIES}
        for og, size in self.sizes.items():
            cat = self.owner.get(og, "overhead")
            by_cat[cat][0] += size
            by_cat[cat][1] += 1
        named = sum(v[0] for k, v in by_cat.items() if k != "overhead")
        if named > self.total and named:
            f = self.total / named
            for k, v in by_cat.items():
                if k != "overhead":
                    v[0] = int(v[0] * f)
            named = sum(v[0] for k, v in by_cat.items() if k != "overhead")
        by_cat["overhead"][0] = max(0, self.total - named)
        total = max(self.total, 1)
        categories = [
            {
                "name": _CAT_LABEL[k],
                "key": k,
                "bytes": by_cat[k][0],
                "percent": round(100.0 * by_cat[k][0] / total, 2),
                "count": by_cat[k][1],
            }
            for k, _ in CATEGORIES
        ]

        images = self._image_breakdown(total)
        fonts = self._font_breakdown(total)
        largest = sorted(
            ((og, s) for og, s in self.sizes.items()), key=lambda t: t[1], reverse=True
        )[:20]
        largest_rows = []
        for og, size in largest:
            try:
                o = pdf.get_object(og)
            except Exception:  # noqa: BLE001
                continue
            page = self.page_of.get(og)
            largest_rows.append(
                {
                    "xref": og[0],
                    "type": self._describe(o, og),
                    "category": _CAT_LABEL[self.owner.get(og, "overhead")],
                    "bytes": size,
                    "page": page + 1 if page is not None else None,
                }
            )
        return {
            "total_bytes": self.total,
            "pdf_version": pdf.pdf_version,
            "page_count": len(pdf.pages),
            "object_count": len(self.sizes),
            "uses_object_streams": self.container_bytes > 0,
            "linearized": bool(pdf.is_linearized),
            "categories": categories,
            "images": images,
            "fonts": fonts,
            "largest_objects": largest_rows,
        }

    def _image_breakdown(self, total: int) -> list[dict]:
        smasks: set[tuple[int, int]] = set()
        for o in self.pdf.objects:
            sm = _get(o, "/SMask")
            if isinstance(sm, Stream) and sm.is_indirect:
                smasks.add(sm.objgen)
        groups: dict[tuple[str, str], list[int]] = {}
        for og in self.streams:
            o = self.pdf.get_object(og)
            if _name(_get(o, "/Subtype")) != "Image":
                continue
            if _get(o, "/ImageMask"):
                cs = "Stencil mask"
            elif og in smasks:
                cs = f"{_colorspace_label(_get(o, '/ColorSpace'))} (soft mask)"
            else:
                cs = _colorspace_label(_get(o, "/ColorSpace"))
            flt = "+".join(_filters(o)) or "none"
            g = groups.setdefault((cs, flt), [0, 0, 0])
            g[0] += 1
            g[1] += self.sizes.get(og, 0)
            g[2] += int(_get(o, "/Width") or 0) * int(_get(o, "/Height") or 0)
        rows = [
            {
                "colorspace": cs,
                "filter": flt,
                "count": c,
                "bytes": b,
                "percent": round(100.0 * b / total, 2),
                "megapixels": round(px / 1e6, 2),
            }
            for (cs, flt), (c, b, px) in groups.items()
        ]
        return sorted(rows, key=lambda r: r["bytes"], reverse=True)

    def _font_breakdown(self, total: int) -> list[dict]:
        rows: dict[tuple[str, str], dict] = {}
        counted: set[tuple[int, int]] = set()
        for o in self.pdf.objects:
            if _name(_get(o, "/Type")) != "Font" or not o.is_indirect:
                continue
            st = _name(_get(o, "/Subtype")) or "?"
            if st in ("CIDFontType0", "CIDFontType2"):
                continue  # folded into the Type0 parent
            base = _name(_get(o, "/BaseFont")) or ("Type3 font" if st == "Type3" else "unnamed")
            desc = _get(o, "/FontDescriptor")
            desc_fonts = _get(o, "/DescendantFonts")
            if isinstance(desc_fonts, Array) and len(desc_fonts):
                desc = _get(desc_fonts[0], "/FontDescriptor")
            embedded = st == "Type3" or any(
                _get(desc, k) is not None for k in ("/FontFile", "/FontFile2", "/FontFile3")
            )
            for k in ("/FontFile", "/FontFile2", "/FontFile3"):
                ff = _get(desc, k)
                if isinstance(ff, Stream):
                    self.desc.setdefault(ff.objgen, f"Font program ({base})")
            # bytes: every indirect object reachable from this font that no earlier font counted
            size = 0
            stack = [o]
            seen: set[tuple[int, int]] = set()
            while stack:
                x = stack.pop()
                if not isinstance(x, (Dictionary, Array, Stream)):
                    continue
                if x.is_indirect:
                    og = x.objgen
                    if og in seen or (og != o.objgen and _intrinsic(x) == _BOUNDARY):
                        continue
                    seen.add(og)
                    if og not in counted and self.owner.get(og) == "fonts":
                        counted.add(og)
                        size += self.sizes.get(og, 0)
                children = list(x) if isinstance(x, Array) else [v for k, v in _items(x) if k not in _SKIP_WALK_KEYS]
                stack.extend(children)
            row = rows.setdefault(
                (base, st),
                {
                    "name": base,
                    "type": st,
                    "embedded": embedded,
                    "subset": bool(re.match(r"^[A-Z]{6}\+", base)),
                    "count": 0,
                    "bytes": 0,
                },
            )
            row["count"] += 1
            row["bytes"] += size
        out = sorted(rows.values(), key=lambda r: r["bytes"], reverse=True)
        for r in out:
            r["percent"] = round(100.0 * r["bytes"] / total, 2)
        return out

    def _describe(self, o: Any, og: tuple[int, int]) -> str:
        if og in self.desc and _name(_get(o, "/Subtype")) != "Image":
            return self.desc[og]
        if isinstance(o, Stream):
            st = _name(_get(o, "/Subtype"))
            if st == "Image":
                w, h = _get(o, "/Width"), _get(o, "/Height")
                cs = "mask" if _get(o, "/ImageMask") else _colorspace_label(_get(o, "/ColorSpace"))
                return f"Image {w}x{h} {cs} {'+'.join(_filters(o)) or 'raw'}"
            t = _name(_get(o, "/Type"))
            return f"{t or 'Stream'}{' ' + st if st else ''}".strip()
        if isinstance(o, Dictionary):
            t, st = _name(_get(o, "/Type")), _name(_get(o, "/Subtype"))
            return " ".join(x for x in (t, st) if x) or "Dictionary"
        if isinstance(o, Array):
            return "Array"
        return type(o).__name__


def audit_path(path: Path, password: str | None = None) -> dict:
    """Space-usage audit of a PDF on disk."""
    pdf = _open_pike(path, password)
    try:
        return _Auditor(pdf, path.stat().st_size).run()
    finally:
        pdf.close()


class AuditRequest(_Base):
    pass


@router.post("/audit", response_model=ToolResult)
def audit(req: AuditRequest):
    """Audit space usage (Acrobat's "Audit space usage"): bytes per category plus the largest objects."""
    fid = req.first_id()
    sf = require_pdf(fid)
    data = audit_path(sf.fs_path, req.password)
    warnings = []
    if data["uses_object_streams"]:
        warnings.append(
            "Objects packed into object streams are compressed together; their sizes are proportional estimates."
        )
    return ToolResult(data=data, warnings=warnings)


# =================================================================================================
# optimizer settings and presets
# =================================================================================================

Dpi = int | None
Version = Literal["keep", "1.4", "1.5", "1.6", "1.7", "2.0"]


class _Group(BaseModel):
    model_config = ConfigDict(extra="forbid")


Method = Literal["average", "bicubic", "subsample"]
Compression = Literal["jpeg", "jpeg2000", "flate", "keep"]


class ImageOptions(_Group):
    """Downsampling targets (pixels per inch at the displayed size); None disables downsampling.

    Each image class (colour, grey, monochrome) has its own method, target, threshold and
    compression, like Acrobat's Images panel. Grey settings left empty follow the colour ones; a
    class threshold left empty follows ``downsample_above_dpi`` (default 1.5x the target).
    """

    color_dpi: Dpi = Field(default=150, ge=9, le=2400)
    gray_dpi: Dpi = Field(default=150, ge=9, le=2400)
    mono_dpi: Dpi = Field(default=300, ge=9, le=4800)
    downsample_above_dpi: Dpi = Field(
        default=None, ge=9, le=4800, description="Only downsample images above this resolution (default 1.5x target)"
    )
    color_above_dpi: Dpi = Field(default=None, ge=9, le=4800)
    gray_above_dpi: Dpi = Field(default=None, ge=9, le=4800)
    mono_above_dpi: Dpi = Field(default=None, ge=9, le=9600)
    color_method: Method = "bicubic"
    gray_method: Method = "bicubic"
    mono_method: Method = "average"
    color_compression: Compression = "jpeg"
    jpeg_quality: int = Field(default=75, ge=1, le=100)
    gray_compression: Compression | None = Field(default=None, description="Default: the colour compression")
    gray_jpeg_quality: int | None = Field(default=None, ge=1, le=100, description="Default: the colour quality")
    mono_compression: Literal["ccitt", "jbig2", "flate", "keep"] = "ccitt"
    jbig2_symbol_mode: bool = Field(
        default=False, description="JBIG2 text-region (symbol) coding with a shared dictionary: smaller, lossy"
    )
    skip_if_larger: bool = True

    def for_class(self, klass: str) -> tuple[int | None, int | None, str, str, int]:
        """(target, threshold-or-None, method, compression, quality) for colour | gray | mono."""
        if klass == "mono":
            return self.mono_dpi, self.mono_above_dpi, self.mono_method, self.mono_compression, self.jpeg_quality
        if klass == "gray":
            return (self.gray_dpi, self.gray_above_dpi, self.gray_method,
                    self.gray_compression or self.color_compression,
                    self.gray_jpeg_quality if self.gray_jpeg_quality is not None else self.jpeg_quality)
        return self.color_dpi, self.color_above_dpi, self.color_method, self.color_compression, self.jpeg_quality


class FontOptions(_Group):
    subset: bool = True
    unembed_standard14: bool = False
    unembed: list[str] = Field(
        default_factory=list, max_length=500,
        description="BaseFont names (subset prefix optional) whose embedded programs are removed",
    )

    @field_validator("unembed")
    @classmethod
    def _names(cls, v: list[str]) -> list[str]:
        return _font_names(v)


_MAX_FONT_NAME = 256


def _font_names(v: list[str] | None) -> list[str]:
    """Trimmed, de-duplicated BaseFont names; each at most 256 characters."""
    out: list[str] = []
    for x in v or []:
        name = str(x).strip()
        if len(name) > _MAX_FONT_NAME:
            raise ValueError(f"font names are at most {_MAX_FONT_NAME} characters")
        if name and name not in out:
            out.append(name)
    return out


class TransparencyOptions(_Group):
    """Transparency flattening (see app.flattener): only regions with transparency are rasterised."""

    flatten: bool = False
    preset: Literal["low", "medium", "high", "custom"] = "high"
    raster_dpi: int | None = Field(default=None, ge=72, le=1200, description="Default: the preset's value (300 custom)")
    raster_colorspace: Literal["auto", "rgb", "cmyk"] = "auto"
    line_art_dpi: int | None = Field(default=None, ge=72, le=2400, description="Default: the preset's value")
    gradient_dpi: int | None = Field(default=None, ge=72, le=1200, description="Default: the preset's value")
    convert_text_to_outlines: bool | None = None
    clip_complex_regions: bool | None = None

    def flatten_options(self):
        from ..flattener import FLATTENER_PRESETS, FlattenOptions

        base = dict(FLATTENER_PRESETS["high" if self.preset == "custom" else self.preset]["settings"])
        base["raster_colorspace"] = self.raster_colorspace
        for k in ("raster_dpi", "line_art_dpi", "gradient_dpi", "convert_text_to_outlines", "clip_complex_regions"):
            v = getattr(self, k)
            if v is not None:
                base[k] = v
        return FlattenOptions.from_dict(base)


class DiscardObjects(_Group):
    thumbnails: bool = False
    bookmarks: bool = False
    links: bool = False
    named_destinations: bool = False
    form_fields: bool = False
    javascript: bool = False
    alternate_images: bool = False
    page_piece_info: bool = False
    structure_tags: bool = False
    embedded_search_index: bool = False
    open_action: bool = False
    page_labels: bool = False
    article_threads: bool = False


class DiscardUserData(_Group):
    comments_and_annotations: bool = False
    form_data: bool = False
    multimedia: bool = False
    metadata_xmp: bool = False
    document_info: bool = False
    attachments: bool = False
    private_app_data: bool = False
    hidden_layer_content: bool = False


class CleanUp(_Group):
    object_streams: Literal["generate", "preserve", "disable"] = "generate"
    recompress_flate: bool = True
    remove_invalid_bookmarks: bool = True
    remove_invalid_links: bool = True
    remove_unreferenced_destinations: bool = False
    remove_unused_resources: bool = True
    optimize_page_content: bool = True
    linearize: bool = False
    pdf_version: Version = "keep"


class OptimizerSettings(_Group):
    images: ImageOptions = Field(default_factory=ImageOptions)
    fonts: FontOptions = Field(default_factory=FontOptions)
    transparency: TransparencyOptions = Field(default_factory=TransparencyOptions)
    discard_objects: DiscardObjects = Field(default_factory=DiscardObjects)
    discard_user_data: DiscardUserData = Field(default_factory=DiscardUserData)
    clean_up: CleanUp = Field(default_factory=CleanUp)


PresetId = Literal["standard", "mobile", "print", "archive", "minimum"]

PRESETS: dict[str, dict[str, Any]] = {
    "standard": {
        "name": "Standard",
        "description": "Balanced: 150 ppi JPEG images, subset fonts, drop thumbnails and private data.",
        "settings": {
            "images": {"color_dpi": 150, "gray_dpi": 150, "mono_dpi": 300, "jpeg_quality": 75},
            "discard_objects": {"thumbnails": True, "alternate_images": True, "embedded_search_index": True},
            "discard_user_data": {"private_app_data": True},
        },
    },
    "mobile": {
        "name": "Mobile",
        "description": "Small for phones and email: 96 ppi, lower JPEG quality, fast web view.",
        "settings": {
            "images": {"color_dpi": 96, "gray_dpi": 96, "mono_dpi": 200, "jpeg_quality": 55},
            "discard_objects": {
                "thumbnails": True,
                "alternate_images": True,
                "embedded_search_index": True,
                "page_piece_info": True,
                "javascript": True,
            },
            "discard_user_data": {"private_app_data": True, "multimedia": True},
            "clean_up": {"linearize": True},
        },
    },
    "print": {
        "name": "Print",
        "description": "High quality for print: 300 ppi colour, 1200 ppi line art, JPEG quality 90.",
        "settings": {
            "images": {"color_dpi": 300, "gray_dpi": 300, "mono_dpi": 1200, "jpeg_quality": 90},
            "discard_objects": {"thumbnails": True, "embedded_search_index": True},
        },
    },
    "archive": {
        "name": "Archive-safe",
        "description": "Lossless only: no downsampling, keeps tags, metadata and attachments; removes JavaScript.",
        "settings": {
            "images": {"color_dpi": None, "gray_dpi": None, "mono_dpi": None, "color_compression": "keep",
                       "mono_compression": "keep"},
            "fonts": {"subset": False},
            "discard_objects": {"thumbnails": True, "javascript": True},
            "clean_up": {"optimize_page_content": False},
        },
    },
    "minimum": {
        "name": "Minimum size",
        "description": "Smallest file: 72 ppi, aggressive JPEG, drops tags, metadata and private data.",
        "settings": {
            "images": {"color_dpi": 72, "gray_dpi": 72, "mono_dpi": 150, "jpeg_quality": 40},
            "fonts": {"subset": True, "unembed_standard14": True},
            "discard_objects": {
                "thumbnails": True,
                "alternate_images": True,
                "embedded_search_index": True,
                "page_piece_info": True,
                "structure_tags": True,
                "javascript": True,
                "article_threads": True,
            },
            "discard_user_data": {"private_app_data": True, "metadata_xmp": True, "multimedia": True},
            "clean_up": {"remove_unreferenced_destinations": True},
        },
    },
}


def _deep_merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in extra.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def preset_settings(preset: str) -> OptimizerSettings:
    return OptimizerSettings.model_validate(PRESETS[preset]["settings"])


@router.get("/presets")
def presets():
    """Named optimizer presets with their full resolved settings, and the transparency flattener presets."""
    from ..flattener import FLATTENER_PRESETS

    return {
        "default": "standard",
        "presets": [
            {"id": pid, "name": p["name"], "description": p["description"],
             "settings": preset_settings(pid).model_dump()}
            for pid, p in PRESETS.items()
        ],
        "transparency_presets": [
            {"id": k, "name": v["name"], "description": v["description"], "settings": v["settings"]}
            for k, v in FLATTENER_PRESETS.items()
        ],
    }


_CUSTOM = re.compile(r"^custom:([0-9a-fA-F-]{36})$")


def owner_of(principal: Principal) -> str:
    """Owner of saved settings: the user, or one local owner on a server without accounts."""
    if principal.user is not None:
        return principal.user.id
    return "local" if not settings.accounts_enabled else principal.subject


def _account_owner(principal: Principal) -> str:
    if principal.user is None and settings.accounts_enabled:
        raise HTTPException(status_code=401, detail="Sign in to save optimizer settings")
    return owner_of(principal)


class OptimizeRequest(_Base):
    """A preset, optionally refined by whole settings groups and then by the flat quick overrides.

    ``preset`` is a built-in id or ``custom:<id>`` (saved settings, see /presets/custom). Groups only
    override the fields they set. Flat booleans only switch an action on (False keeps the preset's
    value); flat numbers/selects replace the preset value when given.
    """

    preset: str = "standard"
    images: ImageOptions | None = None
    fonts: FontOptions | None = None
    transparency: TransparencyOptions | None = None
    discard_objects: DiscardObjects | None = None
    discard_user_data: DiscardUserData | None = None
    clean_up: CleanUp | None = None
    # quick overrides (the generic tool form)
    color_dpi: int | None = Field(default=None, ge=9, le=2400)
    gray_dpi: int | None = Field(default=None, ge=9, le=2400)
    mono_dpi: int | None = Field(default=None, ge=9, le=4800)
    jpeg_quality: int | None = Field(default=None, ge=1, le=100)
    color_compression: Compression | None = None
    gray_compression: Compression | None = None
    gray_jpeg_quality: int | None = Field(default=None, ge=1, le=100)
    mono_compression: Literal["ccitt", "jbig2", "flate", "keep"] | None = None
    downsample_method: Method | None = None
    jbig2_symbol_mode: bool = False
    unembed_fonts: list[str] | None = None
    unembed_standard14: bool = False
    no_downsampling: bool = False
    discard_comments: bool = False
    remove_metadata: bool = False
    flatten_transparency: bool = False
    flatten_preset: Literal["low", "medium", "high"] | None = None
    linearize: bool = False
    pdf_version: Version | None = None

    @field_validator("preset")
    @classmethod
    def _preset(cls, v: str) -> str:
        v = (v or "standard").strip()
        if v not in PRESETS and not _CUSTOM.match(v):
            raise ValueError(f"unknown preset; use one of {', '.join(PRESETS)} or custom:<id>")
        return v

    @field_validator("gray_compression", "mono_compression", "downsample_method", "flatten_preset",
                     "color_compression", "pdf_version", mode="before")
    @classmethod
    def _empty(cls, v: Any) -> Any:
        return None if v == "" else v

    @field_validator("unembed_fonts", mode="before")
    @classmethod
    def _fonts(cls, v: Any) -> Any:
        if isinstance(v, str):
            v = [x.strip() for x in v.split(",") if x.strip()]
        if isinstance(v, list):
            if len(v) > 500:
                raise ValueError("at most 500 font names")
            return _font_names(v)
        return v

    def resolve(self, base: dict | None = None) -> OptimizerSettings:
        merged = base if base is not None else preset_settings(self.preset).model_dump()
        for group in ("images", "fonts", "transparency", "discard_objects", "discard_user_data", "clean_up"):
            g = getattr(self, group)
            if g is not None:
                merged = _deep_merge(merged, {group: g.model_dump(exclude_unset=True)})
        img = merged["images"]
        if self.no_downsampling:
            img.update(color_dpi=None, gray_dpi=None, mono_dpi=None)
        for k in ("color_dpi", "gray_dpi", "mono_dpi"):
            if getattr(self, k) is not None:
                img[k] = getattr(self, k)
        if self.color_dpi is not None and self.gray_dpi is None:
            img["gray_dpi"] = self.color_dpi  # one "image resolution" control drives both
        for k in ("jpeg_quality", "color_compression", "gray_compression", "gray_jpeg_quality", "mono_compression"):
            if getattr(self, k) is not None:
                img[k] = getattr(self, k)
        if self.downsample_method is not None:
            img.update(color_method=self.downsample_method, gray_method=self.downsample_method,
                       mono_method=self.downsample_method)
        if self.jbig2_symbol_mode:
            img["jbig2_symbol_mode"] = True
        if self.unembed_fonts:
            merged["fonts"]["unembed"] = sorted(set(merged["fonts"].get("unembed") or []) | set(self.unembed_fonts))
        if self.unembed_standard14:
            merged["fonts"]["unembed_standard14"] = True
        if self.discard_comments:
            merged["discard_user_data"]["comments_and_annotations"] = True
        if self.remove_metadata:
            merged["discard_user_data"].update(metadata_xmp=True, document_info=True)
        if self.flatten_transparency:
            merged["transparency"]["flatten"] = True
        if self.flatten_preset is not None:
            merged["transparency"]["preset"] = self.flatten_preset
        if self.linearize:
            merged["clean_up"]["linearize"] = True
        if self.pdf_version is not None:
            merged["clean_up"]["pdf_version"] = self.pdf_version
        try:
            return OptimizerSettings.model_validate(merged)
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=f"Invalid optimizer settings: {e}") from e


def _custom_base(db: Session, principal: Principal, preset: str) -> tuple[dict | None, str]:
    """(settings dict, label) for ``custom:<id>``; (None, preset) for a built-in preset."""
    m = _CUSTOM.match(preset)
    if not m:
        return None, preset
    row = db.get(OptimizerPreset, m.group(1).lower())
    if row is None or row.owner != owner_of(principal):
        raise HTTPException(status_code=404, detail="Saved optimizer settings not found")
    try:
        base = OptimizerSettings.model_validate(json.loads(row.settings or "{}")).model_dump()
    except (ValueError, ValidationError) as e:
        raise HTTPException(status_code=422, detail=f"The saved settings '{row.name}' are no longer valid: {e}") from e
    return base, f"custom: {row.name}"


# ---- saved custom settings ------------------------------------------------------------------------


class CustomPresetIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    settings: OptimizerSettings | None = None
    based_on: str | None = Field(default=None, description="Copy a built-in preset (or custom:<id>) instead")


def _custom_out(row: OptimizerPreset) -> dict[str, Any]:
    try:
        cfg = OptimizerSettings.model_validate(json.loads(row.settings or "{}")).model_dump()
    except (ValueError, ValidationError):
        cfg = None
    return {"id": row.id, "preset": f"custom:{row.id}", "name": row.name, "settings": cfg,
            "created_at": iso(row.created_at), "updated_at": iso(row.updated_at)}


def _own_custom(db: Session, owner: str) -> list[OptimizerPreset]:
    q = select(OptimizerPreset).where(OptimizerPreset.owner == owner).order_by(OptimizerPreset.name)
    return list(db.scalars(q))


def _settings_for_save(db: Session, principal: Principal, body: CustomPresetIn) -> OptimizerSettings:
    if body.settings is not None:
        return body.settings
    if body.based_on:
        base, _ = _custom_base(db, principal, body.based_on)
        if base is not None:
            return OptimizerSettings.model_validate(base)
        if body.based_on in PRESETS:
            return preset_settings(body.based_on)
        raise HTTPException(status_code=422, detail=f"Unknown preset '{body.based_on}'")
    raise HTTPException(status_code=422, detail="Provide settings or based_on")


@router.get("/presets/custom")
def list_custom_presets(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """The caller's saved optimizer settings (empty for anonymous visitors on a server with accounts)."""
    if principal.user is None and settings.accounts_enabled:
        return {"presets": []}
    return {"presets": [_custom_out(r) for r in _own_custom(db, owner_of(principal))]}


@router.post("/presets/custom", status_code=201)
def create_custom_preset(body: CustomPresetIn, principal: Principal = Depends(get_principal),
                         db: Session = Depends(get_db)):
    owner = _account_owner(principal)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name the settings")
    if db.scalar(select(OptimizerPreset).where(OptimizerPreset.owner == owner, OptimizerPreset.name == name)):
        raise HTTPException(status_code=409, detail=f"You already have settings named '{name}'")
    if len(_own_custom(db, owner)) >= MAX_CUSTOM_PRESETS:
        raise HTTPException(status_code=400, detail=f"You can save at most {MAX_CUSTOM_PRESETS} settings")
    cfg = _settings_for_save(db, principal, body)
    row = OptimizerPreset(owner=owner, name=name, settings=json.dumps(cfg.model_dump()))
    db.add(row)
    db.flush()
    return _custom_out(row)


def _own_preset_row(db: Session, owner: str, preset_id: str) -> OptimizerPreset:
    row = db.get(OptimizerPreset, preset_id) if re.fullmatch(r"[0-9a-fA-F-]{36}", preset_id or "") else None
    if row is None or row.owner != owner:
        raise HTTPException(status_code=404, detail="Saved optimizer settings not found")
    return row


@router.put("/presets/custom/{preset_id}")
def update_custom_preset(preset_id: str, body: CustomPresetIn, principal: Principal = Depends(get_principal),
                         db: Session = Depends(get_db)):
    owner = _account_owner(principal)
    row = _own_preset_row(db, owner, preset_id)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name the settings")
    clash = db.scalar(select(OptimizerPreset).where(OptimizerPreset.owner == owner, OptimizerPreset.name == name))
    if clash is not None and clash.id != row.id:
        raise HTTPException(status_code=409, detail=f"You already have settings named '{name}'")
    row.name = name
    if body.settings is not None or body.based_on:
        row.settings = json.dumps(_settings_for_save(db, principal, body).model_dump())
    db.flush()
    return _custom_out(row)


@router.delete("/presets/custom/{preset_id}")
def delete_custom_preset(preset_id: str, principal: Principal = Depends(get_principal),
                         db: Session = Depends(get_db)):
    row = _own_preset_row(db, _account_owner(principal), preset_id)
    db.delete(row)
    return {"deleted": preset_id}


# =================================================================================================
# optimizer: shared bookkeeping
# =================================================================================================


class _Log:
    def __init__(self) -> None:
        self.actions: list[dict] = []
        self.warnings: list[str] = []

    def done(self, action: str, detail: str = "") -> None:
        self.actions.append({"action": action, "status": "ok", "detail": detail})

    def skip(self, action: str, detail: str) -> None:
        self.actions.append({"action": action, "status": "skipped", "detail": detail})

    def outcome(self, action: str, ok: Any, detail: str = "", none: str = "Nothing found") -> None:
        """Record ``action`` as done when ``ok`` is truthy, otherwise as skipped with ``none``."""
        if ok:
            self.done(action, detail)
        else:
            self.skip(action, none)

    def warn(self, action: str, detail: str) -> None:
        self.actions.append({"action": action, "status": "warning", "detail": detail})
        self.warnings.append(f"{action}: {detail}")


# =================================================================================================
# PyMuPDF pass: forms, transparency, fonts, content cleaning
# =================================================================================================


def _resources_use_transparency(res: Any, seen: set) -> bool:
    """True if a resource dictionary (recursively) uses constant alpha, soft masks or blend modes."""
    if not _is_dict(res):
        return False
    key = res.objgen if res.is_indirect else None
    if key is not None:
        if key in seen:
            return False
        seen.add(key)
    for _, gs in _items(_get(res, "/ExtGState")):
        for k in ("/CA", "/ca"):
            v = _get(gs, k)
            try:
                if v is not None and float(v) < 1.0:
                    return True
            except (TypeError, ValueError):
                pass
        sm = _get(gs, "/SMask")
        if sm is not None and _name(sm) != "None":
            return True
        bm = _get(gs, "/BM")
        if isinstance(bm, Array) and len(bm):
            bm = bm[0]
        if _name(bm) not in (None, "Normal", "Compatible"):
            return True
    for _, xo in _items(_get(res, "/XObject")):
        st = _name(_get(xo, "/Subtype"))
        if st == "Image":
            if _get(xo, "/SMask") is not None or int(_get(xo, "/SMaskInData") or 0) > 0:
                return True
        elif st == "Form" and _resources_use_transparency(_get(xo, "/Resources"), seen):
            return True
    for _, pat in _items(_get(res, "/Pattern")):
        if _resources_use_transparency(_get(pat, "/Resources"), seen):
            return True
        gs = _get(pat, "/ExtGState")  # shading patterns carry their own graphics state
        if _is_dict(gs) and _resources_use_transparency(Dictionary(ExtGState=Dictionary(G=gs)), seen):
            return True
    return False


def transparent_pages(pdf: pikepdf.Pdf) -> list[int]:
    out = []
    for i, p in enumerate(pdf.pages):
        res = _get(p.obj, "/Resources")
        if _resources_use_transparency(res, set()):
            out.append(i)
    return out


def _flatten_transparency(src: Path, password: str | None, opts: TransparencyOptions, out: Path, log: _Log) -> None:
    """Region flattening through app.flattener; pages without transparency are left untouched."""
    from ..flattener import flatten_file

    with pikepdf.open(src, password=password or "") as pk:
        pages = transparent_pages(pk)
    if not pages:
        log.skip("Flatten transparency", "No page uses transparency")
        return
    fo = opts.flatten_options()
    try:
        rep = flatten_file(src, password, out, fo, pages=pages)
    except Exception as e:  # noqa: BLE001 - keep optimizing the rest
        log.warn("Flatten transparency", f"flattening failed ({e}); transparency was kept")
        out.unlink(missing_ok=True)
        return
    done = [r for r in rep["pages"] if r["mode"] in ("regions", "full-page")]
    regions = sum(r["regions"] for r in done)
    full = [r["page"] for r in done if r["mode"] == "full-page"]
    kept = sum(r["text_kept_vector"] for r in done)
    detail = (f"Pages {', '.join(str(r['page']) for r in done)} rasterised only where transparency is used "
              f"({regions} region(s), up to {max([d for r in done for d in r['dpi']] or [fo.raster_dpi])} ppi; "
              f"{opts.preset} preset); vector content and text outside the regions kept")
    if kept:
        detail += f", {kept} text run(s) above the transparency kept as live text"
    if full:
        detail += f"; page(s) {', '.join(map(str, full))} rasterised whole with invisible text"
    log.outcome("Flatten transparency", done, detail, "No transparent objects are painted")
    for w in rep["warnings"]:
        log.warn("Flatten transparency", w)


def reset_fields(pdf: pikepdf.Pdf) -> int:
    """Reset every AcroForm field to its default: ``/V`` becomes ``/DV`` (or is removed), check boxes and
    radio buttons go to the matching ``/AS`` state (else ``/Off``) and list selections (``/I``) are cleared.
    Returns the number of terminal fields reset."""
    acro = _get(pdf.Root, "/AcroForm")
    count = 0
    seen: set[tuple[int, int]] = set()

    def widgets_of(field: Any) -> list:
        kids = _get(field, "/Kids")
        own = [field] if _get(field, "/Rect") is not None else []
        return own + [k for k in (kids or []) if _is_dict(k) and _get(k, "/T") is None]

    def walk(field: Any, ft: str | None) -> None:
        nonlocal count
        if not _is_dict(field) or (field.is_indirect and field.objgen in seen):
            return
        if field.is_indirect:
            seen.add(field.objgen)
        ft = _name(_get(field, "/FT")) or ft
        kids = [k for k in (_get(field, "/Kids") or []) if _is_dict(k) and _get(k, "/T") is not None]
        if not kids:
            dv = _get(field, "/DV")
            if dv is not None:
                field.V = dv
            else:
                _del(field, "/V")
            _del(field, "/I")
            if ft == "Btn":
                state = _name(dv) or "Off"
                for w in widgets_of(field):
                    normal = _get(_get(w, "/AP"), "/N")
                    on = _is_dict(normal) and ("/" + state) in normal.keys()
                    w.AS = Name("/" + state) if on else Name.Off
            count += 1
        for k in kids:
            walk(k, ft)

    for f in _get(acro, "/Fields") or []:
        walk(f, None)
    return count


def _refresh_widget_appearances(doc: pymupdf.Document) -> None:
    """Regenerate text/choice widget appearances after a reset so the old values stop showing."""
    text_like = (pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX)
    for page in doc:
        for w in page.widgets():
            if w.field_type in text_like:
                try:
                    w.update()
                except Exception:  # noqa: BLE001 - keep the existing appearance
                    continue


def _pymupdf_pass(src: Path, password: str | None, cfg: OptimizerSettings, out: Path, log: _Log,
                  progress: ProgressFn) -> None:
    doc = pymupdf.open(src)
    if doc.needs_pass and not doc.authenticate(password or ""):
        doc.close()
        raise HTTPException(status_code=401, detail="PDF is password protected")
    ud, do, cu = cfg.discard_user_data, cfg.discard_objects, cfg.clean_up
    try:
        if ud.form_data:
            _refresh_widget_appearances(doc)
        if do.form_fields:
            widgets = sum(len(list(p.widgets())) for p in doc)
            if widgets:
                try:
                    doc.bake(annots=False, widgets=True)
                    log.done("Flatten form fields", f"{widgets} widget(s) merged into page content")
                except Exception as e:  # noqa: BLE001
                    log.warn("Flatten form fields", f"could not flatten ({e})")
            else:
                log.skip("Flatten form fields", "No form fields")
        if cfg.fonts.subset:
            progress(0.32, "Subsetting fonts")
            try:
                doc.subset_fonts()
                log.done("Subset embedded fonts")
            except Exception as e:  # noqa: BLE001
                log.warn("Subset embedded fonts", f"font subsetting failed ({e})")
        progress(0.36, "Cleaning content")
        doc.save(
            out,
            garbage=4 if cu.remove_unused_resources else 1,
            clean=cu.optimize_page_content,
            deflate=True,
            deflate_images=True,
            deflate_fonts=True,
            encryption=pymupdf.PDF_ENCRYPT_NONE,
        )
        if cu.optimize_page_content:
            log.done("Optimize page content", "Content streams rewritten and compacted")
    finally:
        doc.close()


# =================================================================================================
# pikepdf pass: discard objects / user data
# =================================================================================================


def _all_dicts(pdf: pikepdf.Pdf) -> Iterator[Any]:
    for o in pdf.objects:
        if _is_dict(o):
            yield o


def _del(o: Any, key: str) -> bool:
    if _is_dict(o) and key in o:
        del o[key]
        return True
    return False


def _filter_annots(pdf: pikepdf.Pdf, drop: Callable[[Any], bool]) -> int:
    """Remove annotations for which ``drop(annot)`` is true (and popups of removed parents)."""
    removed = 0
    for p in pdf.pages:
        annots = _get(p.obj, "/Annots")
        if not isinstance(annots, Array):
            continue
        dropped: set[tuple[int, int]] = set()
        for a in annots:
            if _is_dict(a) and drop(a):
                if a.is_indirect:
                    dropped.add(a.objgen)
        keep = []
        for a in annots:
            if not _is_dict(a):
                continue
            if drop(a):
                removed += 1
                continue
            par = _get(a, "/Parent")
            if _name(_get(a, "/Subtype")) == "Popup" and _is_dict(par) and par.is_indirect and par.objgen in dropped:
                continue
            keep.append(a)
        if keep:
            p.obj.Annots = Array(keep)
        else:
            del p.obj["/Annots"]
    return removed


def _subtype(a: Any) -> str:
    return _name(_get(a, "/Subtype")) or ""


def _is_comment(a: Any) -> bool:
    """True for markup annotations removed by "discard comments". A /Popup belongs to its parent: it is
    kept when the parent is a kept non-comment annotation (e.g. a file attachment) and otherwise removed
    (``_filter_annots`` also drops popups whose parent was removed)."""
    st = _subtype(a)
    if st == "Popup":
        par = _get(a, "/Parent")
        return not (_is_dict(par) and _subtype(par) in _NOT_COMMENTS)
    return st not in _NOT_COMMENTS


def _strip_js(pdf: pikepdf.Pdf) -> int:
    """Remove JavaScript actions everywhere (document, page and field actions, action chains)."""
    n = 0

    def is_js(a: Any) -> bool:
        return _is_dict(a) and _name(_get(a, "/S")) in ("JavaScript", "Rendition") and (
            _name(_get(a, "/S")) == "JavaScript" or _get(a, "/JS") is not None
        )

    def clean_next(a: Any) -> None:
        nonlocal n
        nxt = _get(a, "/Next")
        if nxt is None:
            return
        if isinstance(nxt, Array):
            keep = [x for x in nxt if not is_js(x)]
            n += len(nxt) - len(keep)
            for x in keep:
                clean_next(x)
            if keep:
                a.Next = Array(keep)
            else:
                del a["/Next"]
        elif is_js(nxt):
            del a["/Next"]
            n += 1
        else:
            clean_next(nxt)

    names = _get(pdf.Root, "/Names")
    if _del(names, "/JavaScript"):
        n += 1
    for o in list(_all_dicts(pdf)):
        for key in ("/A", "/OpenAction"):
            act = _get(o, key)
            if is_js(act):
                del o[key]
                n += 1
            elif _is_dict(act):
                clean_next(act)
        aa = _get(o, "/AA")
        if _is_dict(aa):
            for k in list(aa.keys()):
                if is_js(aa[k]):
                    del aa[k]
                    n += 1
                elif _is_dict(aa[k]):
                    clean_next(aa[k])
            if not list(aa.keys()):
                del o["/AA"]
    acro = _get(pdf.Root, "/AcroForm")
    if n:
        _del(acro, "/CO")
    return n


def _dest_resolver(pdf: pikepdf.Pdf) -> Callable[[Any], Any]:
    """Return a function mapping a named destination (name/string) to its explicit array (or None)."""
    table: dict[str, Any] = {}
    names = _get(pdf.Root, "/Names")
    dests = _get(names, "/Dests")
    if _is_dict(dests):
        try:
            for k, v in pikepdf.NameTree(dests).items():
                table[str(k)] = v
        except Exception:  # noqa: BLE001
            pass
    old = _get(pdf.Root, "/Dests")
    for k, v in _items(old):
        table.setdefault(k[1:], v)

    def resolve(d: Any) -> Any:
        if isinstance(d, Array):
            return d
        key = str(d)[1:] if isinstance(d, Name) else (str(d) if isinstance(d, pikepdf.String) else None)
        if key is None:
            return None
        v = table.get(key)
        if _is_dict(v):
            v = _get(v, "/D")
        return v if isinstance(v, Array) else None

    return resolve


def _dest_valid(dest: Any, pages: set[tuple[int, int]], npages: int) -> bool:
    if not isinstance(dest, Array) or not len(dest):
        return False
    target = dest[0]
    if _is_dict(target):
        return target.is_indirect and target.objgen in pages
    try:
        return 0 <= int(target) < npages
    except (TypeError, ValueError):
        return False


def _dest_holders(pdf: pikepdf.Pdf) -> Iterator[tuple[Any, str]]:
    """Every (container, key) where a destination lives: ``/Dest`` keys and GoTo actions' ``/D``."""
    for o in _all_dicts(pdf):
        if "/Dest" in o:
            yield o, "/Dest"
        if _name(_get(o, "/S")) == "GoTo" and "/D" in o:
            yield o, "/D"
        for key in ("/A", "/OpenAction"):
            a = _get(o, key)
            if _is_dict(a) and not a.is_indirect and _name(_get(a, "/S")) == "GoTo" and "/D" in a:
                yield a, "/D"
    oa = _get(pdf.Root, "/OpenAction")
    if isinstance(oa, Array):
        yield pdf.Root, "/OpenAction"


def _named_dests_to_explicit(pdf: pikepdf.Pdf) -> tuple[int, int]:
    """Rewrite every named destination reference as an explicit one. Returns (converted, unresolved)."""
    resolve = _dest_resolver(pdf)
    conv = bad = 0
    for holder, key in list(_dest_holders(pdf)):
        d = holder[key]
        if isinstance(d, (Name, pikepdf.String)):
            exp = resolve(d)
            if exp is not None:
                holder[key] = Array(list(exp))
                conv += 1
            else:
                bad += 1
    return conv, bad


def _remove_invalid_bookmarks(pdf: pikepdf.Pdf) -> int:
    pages, npages = _page_objgens(pdf), len(pdf.pages)
    resolve = _dest_resolver(pdf)
    removed = 0

    def invalid(item: pikepdf.OutlineItem) -> bool:
        dest = item.destination
        action = item.action
        if dest is None and action is None:
            return False  # a folder/heading entry
        if dest is not None:
            return not _dest_valid(resolve(dest), pages, npages)
        if _name(_get(action, "/S")) == "GoTo":
            return not _dest_valid(resolve(_get(action, "/D")), pages, npages)
        return False

    def prune(items: list) -> list:
        nonlocal removed
        out = []
        for it in items:
            it.children[:] = prune(list(it.children))
            if invalid(it):
                removed += 1
                out.extend(it.children)  # promote children of a broken entry
            else:
                out.append(it)
        return out

    if _get(pdf.Root, "/Outlines") is None:
        return 0
    with pdf.open_outline() as outline:
        outline.root[:] = prune(list(outline.root))
    return removed


def _remove_invalid_links(pdf: pikepdf.Pdf) -> int:
    pages, npages = _page_objgens(pdf), len(pdf.pages)
    resolve = _dest_resolver(pdf)

    def bad(a: Any) -> bool:
        if _subtype(a) != "Link":
            return False
        if "/Dest" in a:
            return not _dest_valid(resolve(a.Dest), pages, npages)
        act = _get(a, "/A")
        if act is None:
            return True  # a link that does nothing
        if _name(_get(act, "/S")) == "GoTo":
            return not _dest_valid(resolve(_get(act, "/D")), pages, npages)
        return False

    return _filter_annots(pdf, bad)


def _remove_unreferenced_dests(pdf: pikepdf.Pdf) -> int:
    used: set[str] = set()
    for holder, key in _dest_holders(pdf):
        d = holder[key]
        if isinstance(d, Name):
            used.add(str(d)[1:])
        elif isinstance(d, pikepdf.String):
            used.add(str(d))
    removed = 0
    names = _get(pdf.Root, "/Names")
    dests = _get(names, "/Dests")
    if _is_dict(dests):
        nt = pikepdf.NameTree(dests)
        for k in [k for k in nt.keys() if str(k) not in used]:
            del nt[k]
            removed += 1
    old = _get(pdf.Root, "/Dests")
    if _is_dict(old):
        for k in [k for k in old.keys() if k[1:] not in used]:
            del old[k]
            removed += 1
    return removed


def _ocg_hidden_set(pdf: pikepdf.Pdf) -> tuple[set[tuple[int, int]], Any]:
    ocp = _get(pdf.Root, "/OCProperties")
    if not _is_dict(ocp):
        return set(), None
    ocgs = [g for g in (_get(ocp, "/OCGs") or []) if _is_dict(g) and g.is_indirect]
    d = _get(ocp, "/D")
    on = {g.objgen for g in (_get(d, "/ON") or []) if _is_dict(g)}
    off = {g.objgen for g in (_get(d, "/OFF") or []) if _is_dict(g)}
    if _name(_get(d, "/BaseState")) == "OFF":
        hidden = {g.objgen for g in ocgs if g.objgen not in on}
    else:
        hidden = {g.objgen for g in ocgs if g.objgen in off}
    return hidden, ocp


def _oc_is_hidden(oc: Any, hidden: set) -> bool:
    if not _is_dict(oc):
        return False
    t = _name(_get(oc, "/Type"))
    if t == "OCMD":
        if _get(oc, "/VE") is not None:
            return False  # visibility expressions: conservatively treat as visible
        groups = _get(oc, "/OCGs")
        groups = list(groups) if isinstance(groups, Array) else ([groups] if groups is not None else [])
        states = [not (_is_dict(g) and g.is_indirect and g.objgen in hidden) for g in groups]
        if not states:
            return False
        policy = _name(_get(oc, "/P")) or "AnyOn"
        visible = {
            "AnyOn": any(states),
            "AllOn": all(states),
            "AnyOff": not all(states),
            "AllOff": not any(states),
        }.get(policy, any(states))
        return not visible
    return oc.is_indirect and oc.objgen in hidden


def _strip_hidden_content(owner: Any, res: Any, hidden: set, pdf: pikepdf.Pdf, is_page: bool) -> int:
    """Drop ``/OC /name BDC ... EMC`` sections and ``Do`` of XObjects that belong to hidden layers."""
    props = _get(res, "/Properties")
    xobjs = _get(res, "/XObject")
    try:
        ops = pikepdf.parse_content_stream(owner)
    except Exception:  # noqa: BLE001
        return 0
    out = []
    skip_depth = 0
    removed = 0
    for ins in ops:
        operands, op = ins.operands, str(ins.operator)
        if skip_depth:
            if op in ("BDC", "BMC"):
                skip_depth += 1
            elif op == "EMC":
                skip_depth -= 1
            continue
        if op == "BDC" and len(operands) == 2 and _name(operands[0]) == "OC":
            target = operands[1]
            oc = _get(props, str(target)) if isinstance(target, Name) else target
            if _oc_is_hidden(oc, hidden):
                skip_depth = 1
                removed += 1
                continue
        if op == "Do" and operands and isinstance(operands[0], Name):
            xo = _get(xobjs, str(operands[0]))
            if _oc_is_hidden(_get(xo, "/OC"), hidden):
                removed += 1
                continue
        out.append(ins)
    if removed:
        data = pikepdf.unparse_content_stream(out)
        if is_page:
            owner.Contents = pdf.make_stream(data)
        else:
            owner.write(data)
    return removed


def _discard_hidden_layers(pdf: pikepdf.Pdf) -> tuple[int, int]:
    hidden, ocp = _ocg_hidden_set(pdf)
    if not hidden:
        return 0, 0
    removed = 0
    seen: set[tuple[int, int]] = set()
    for p in pdf.pages:
        page = pikepdf.Page(p)
        try:
            page.contents_coalesce()
        except Exception:  # noqa: BLE001
            pass
        res = _get(p.obj, "/Resources")
        removed += _strip_hidden_content(p.obj, res, hidden, pdf, True)
        stack = [x for _, x in _items(_get(res, "/XObject"))]
        while stack:
            xo = stack.pop()
            if not isinstance(xo, Stream) or _name(_get(xo, "/Subtype")) != "Form" or xo.objgen in seen:
                continue
            seen.add(xo.objgen)
            xres = _get(xo, "/Resources")
            removed += _strip_hidden_content(xo, xres, hidden, pdf, False)
            stack.extend(x for _, x in _items(_get(xres, "/XObject")))
    removed += _filter_annots(pdf, lambda a: _oc_is_hidden(_get(a, "/OC"), hidden))

    # drop the hidden groups from the layer configuration
    def prune(arr: Any) -> Any:
        if not isinstance(arr, Array):
            return arr
        keep = []
        for x in arr:
            if isinstance(x, Array):
                keep.append(prune(x))
            elif not (_is_dict(x) and x.is_indirect and x.objgen in hidden):
                keep.append(x)
        return Array(keep)

    ocp.OCGs = prune(_get(ocp, "/OCGs"))
    configs = [_get(ocp, "/D")] + list(_get(ocp, "/Configs") or [])
    for cfg in configs:
        if not _is_dict(cfg):
            continue
        for key in ("/ON", "/OFF", "/Order", "/Locked", "/RBGroups"):
            if key in cfg:
                cfg[key] = prune(cfg[key])
        for usage in _get(cfg, "/AS") or []:
            if _is_dict(usage) and "/OCGs" in usage:
                usage.OCGs = prune(usage.OCGs)
    if not len(ocp.OCGs):
        del pdf.Root["/OCProperties"]
    return len(hidden), removed


def _discard(pdf: pikepdf.Pdf, cfg: OptimizerSettings, log: _Log) -> None:
    do, ud = cfg.discard_objects, cfg.discard_user_data
    root = pdf.Root
    names = _get(root, "/Names")

    if ud.hidden_layer_content:
        groups, sections = _discard_hidden_layers(pdf)
        if groups:
            log.done("Discard hidden layer content", f"{groups} hidden layer(s), {sections} content section(s) removed")
        else:
            log.skip("Discard hidden layer content", "No hidden layers")

    # annotations
    if ud.comments_and_annotations:
        n = _filter_annots(pdf, _is_comment)
        log.outcome("Discard comments", n, f"{n} annotation(s) removed", "No comments")
    if ud.multimedia:
        n = _filter_annots(pdf, lambda a: _subtype(a) in _MULTIMEDIA)
        _del(names, "/Renditions")
        log.outcome("Discard multimedia", n, f"{n} media annotation(s) removed", "No multimedia")
    if do.links:
        n = _filter_annots(pdf, lambda a: _subtype(a) == "Link")
        log.outcome("Discard links", n, f"{n} link(s) removed", "No links")
    if do.form_fields:
        n = _filter_annots(pdf, lambda a: _subtype(a) == "Widget")
        if _del(root, "/AcroForm") or n:
            log.done("Discard form fields", "Interactive form removed")
    if ud.attachments:
        n = _filter_annots(pdf, lambda a: _subtype(a) == "FileAttachment")
        had = _del(names, "/EmbeddedFiles")
        _del(root, "/AF")
        if _del(root, "/Collection"):
            log.warn("Discard attachments", "the document was a PDF Portfolio; its cover sheet remains")
        detail = f"{'embedded files and ' if had else ''}{n} attachment annotation(s) removed"
        log.outcome("Discard attachments", had or n, detail, "No attachments")

    # document-level objects
    if do.named_destinations:
        conv, bad = _named_dests_to_explicit(pdf)
        had = _del(names, "/Dests") | _del(root, "/Dests")
        if bad:
            log.warn("Discard named destinations", f"{bad} reference(s) pointed at missing destinations")
        detail = f"{conv} reference(s) converted to explicit destinations"
        log.outcome("Discard named destinations", had, detail, "No named destinations")
    if do.bookmarks:
        if _del(root, "/Outlines"):
            if _name(_get(root, "/PageMode")) == "UseOutlines":
                root.PageMode = Name.UseNone
            log.done("Discard bookmarks")
        else:
            log.skip("Discard bookmarks", "No bookmarks")
    if do.javascript:
        n = _strip_js(pdf)
        log.outcome("Discard JavaScript", n, f"{n} script(s) removed", "No JavaScript")
    if do.open_action:
        log.outcome("Discard open action", _del(root, "/OpenAction"), "", "None set")
    if do.page_labels:
        log.outcome("Discard page labels", _del(root, "/PageLabels"), "", "None set")
    if do.article_threads:
        had = _del(root, "/Threads")
        for p in pdf.pages:
            had = _del(p.obj, "/B") or had
        log.outcome("Discard article threads", had, "", "None present")
    if do.structure_tags:
        had = _del(root, "/StructTreeRoot")
        _del(root, "/MarkInfo")
        for o in _all_dicts(pdf):
            _del(o, "/StructParent")
            _del(o, "/StructParents")
        for p in pdf.pages:
            if _name(_get(p.obj, "/Tabs")) == "S":
                del p.obj["/Tabs"]
        log.outcome("Discard structure tags", had, "", "Document is not tagged")
    if do.embedded_search_index:
        had = False
        pi = _get(root, "/PieceInfo")
        for k in list(pi.keys()) if _is_dict(pi) else []:
            if "search" in k.lower() or "index" in k.lower():
                del pi[k]
                had = True
        had = _del(root, "/SearchIndex") or had
        log.outcome("Discard embedded search index", had, "", "None present")

    # per-page / per-object
    if do.thumbnails:
        n = sum(_del(p.obj, "/Thumb") for p in pdf.pages)
        log.outcome("Discard thumbnails", n, f"{n} page thumbnail(s)", "None present")
    if do.page_piece_info:
        n = sum(_del(p.obj, "/PieceInfo") for p in pdf.pages)
        log.outcome("Discard page PieceInfo", n, f"{n} page(s)", "None present")
    if do.alternate_images:
        n = sum(_del(o, "/Alternates") for o in _all_dicts(pdf) if _name(_get(o, "/Subtype")) == "Image")
        log.outcome("Discard alternate images", n, f"{n} image(s)", "None present")
    if ud.private_app_data:
        n = int(_del(root, "/PieceInfo"))
        for o in _all_dicts(pdf):
            if isinstance(o, Stream) and _name(_get(o, "/Subtype")) == "Form":
                n += _del(o, "/PieceInfo")
            for k in [k for k in o.keys() if k.startswith("/AIPrivateData") or k == "/AIMetaData"]:
                del o[k]
                n += 1
        log.outcome("Discard private application data", n, f"{n} item(s)", "None present")
    if ud.metadata_xmp:
        n = sum(_del(o, "/Metadata") for o in list(_all_dicts(pdf)))
        log.outcome("Discard XMP metadata", n, f"{n} metadata stream(s)", "None present")
    if ud.document_info:
        if "/Info" in pdf.trailer:
            del pdf.trailer["/Info"]
            log.done("Discard document information")
        else:
            log.skip("Discard document information", "None present")


# =================================================================================================
# pikepdf pass: fonts
# =================================================================================================

STANDARD_14 = {
    "Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic",
    "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique",
    "Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique",
    "Symbol", "ZapfDingbats",
}
_SYMBOLIC_14 = {"Symbol", "ZapfDingbats"}


def _unembed_standard14(pdf: pikepdf.Pdf) -> tuple[int, int]:
    """Drop embedded programs of non-symbolic standard-14 fonts. Returns (unembedded, kept-unsafe)."""
    done = unsafe = 0
    for o in _all_dicts(pdf):
        if _name(_get(o, "/Type")) != "Font" or _name(_get(o, "/Subtype")) not in ("Type1", "TrueType", "MMType1"):
            continue
        base = _name(_get(o, "/BaseFont")) or ""
        plain = re.sub(r"^[A-Z]{6}\+", "", base)
        if plain not in STANDARD_14 or plain in _SYMBOLIC_14:
            continue
        desc = _get(o, "/FontDescriptor")
        if not _is_dict(desc) or not any(k in desc for k in ("/FontFile", "/FontFile2", "/FontFile3")):
            continue
        try:
            symbolic = int(_get(desc, "/Flags") or 0) & 4
        except (TypeError, ValueError):
            symbolic = 0
        if symbolic or (plain != base and _get(o, "/Encoding") is None):
            unsafe += 1  # a subset with a private built-in encoding would lose its glyph mapping
            continue
        for k in ("/FontFile", "/FontFile2", "/FontFile3", "/CIDSet"):
            _del(desc, k)
        o.BaseFont = Name("/" + plain)
        desc.FontName = Name("/" + plain)
        done += 1
    return done, unsafe


def _unembed_named(pdf: pikepdf.Pdf, names: list[str]) -> tuple[list[str], list[str]]:
    """Drop FontFile* of the named fonts when that is safe; returns (unembedded, kept-with-reason).

    Safe means a simple font (Type1/MMType1/TrueType) with a standard encoding (WinAnsi, MacRoman,
    Standard, or a /Differences dictionary based on one) whose descriptor is not symbolic: readers
    can then substitute a system font and still map every code to the right glyph. Composite
    (Type0/CID) fonts, Type 3 fonts, symbolic fonts and fonts with a built-in encoding are kept.
    """
    wanted = {_SUBSET_PREFIX.sub("", n.strip().lstrip("/")) for n in names if n and n.strip()}
    done: list[str] = []
    kept: dict[str, str] = {}
    for o in _all_dicts(pdf):
        if _name(_get(o, "/Type")) != "Font":
            continue
        base = _name(_get(o, "/BaseFont")) or ""
        plain = _SUBSET_PREFIX.sub("", base)
        if plain not in wanted:
            continue
        st = _name(_get(o, "/Subtype"))
        desc = _get(o, "/FontDescriptor")
        if st in ("Type0", "CIDFontType0", "CIDFontType2"):
            kept[plain] = "composite (CID) font: its glyph mapping lives in the embedded program"
            continue
        if st == "Type3" or not _is_dict(desc):
            kept[plain] = "Type 3 font (glyphs are drawn by the PDF itself)" if st == "Type3" else "no font descriptor"
            continue
        if not any(k in desc for k in ("/FontFile", "/FontFile2", "/FontFile3")):
            continue
        try:
            symbolic = int(_get(desc, "/Flags") or 0) & 4
        except (TypeError, ValueError):
            symbolic = 0
        enc = _get(o, "/Encoding")
        enc_name = _name(_get(enc, "/BaseEncoding")) if _is_dict(enc) else _name(enc)
        if _is_dict(enc) and enc_name is None:
            enc_name = "StandardEncoding"  # /Differences on the standard encoding
        if symbolic or enc_name not in ("WinAnsiEncoding", "MacRomanEncoding", "StandardEncoding"):
            kept[plain] = "symbolic font or built-in encoding: unembedding would break its glyph mapping"
            continue
        for k in ("/FontFile", "/FontFile2", "/FontFile3", "/CIDSet"):
            _del(desc, k)
        o.BaseFont = Name("/" + plain)
        desc.FontName = Name("/" + plain)
        done.append(plain)
    return sorted(set(done)), [f"{n}: {r}" for n, r in sorted(kept.items()) if n not in done]


_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")


# =================================================================================================
# pikepdf pass: images
# =================================================================================================

_QPDF_DECODABLE = {"FlateDecode", "LZWDecode", "RunLengthDecode", "ASCIIHexDecode", "ASCII85Decode", "Fl", "LZW",
                   "RL", "AHx", "A85"}


def _display_dpi(path: Path, password: str | None) -> dict[int, float]:
    """xref -> highest effective resolution at which the image is drawn on any page."""
    out: dict[int, float] = {}
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            doc.authenticate(password or "")
        for page in doc:
            try:
                infos = page.get_image_info(xrefs=True)
            except Exception:  # noqa: BLE001
                continue
            for info in infos:
                xref = info.get("xref") or 0
                if not xref:
                    continue
                a, b, c, d, _, _ = info.get("transform", (0, 0, 0, 0, 0, 0))
                wpt, hpt = math.hypot(a, b), math.hypot(c, d)
                if wpt <= 0 or hpt <= 0:
                    continue
                dpi = max(info["width"] / (wpt / 72.0), info["height"] / (hpt / 72.0))
                out[xref] = max(out.get(xref, 0.0), dpi)
    return out


def _ccitt_g4(img: Image.Image) -> bytes:
    """CCITT Group 4 data for a 1-bit image (decode with /K -1 /BlackIs1 true)."""
    buf = io.BytesIO()
    img.save(buf, format="TIFF", compression="group4", tiffinfo={278: img.height})
    raw = buf.getvalue()
    t = Image.open(io.BytesIO(raw))
    offs, cnts = t.tag_v2[273], t.tag_v2[279]
    if isinstance(offs, int):
        offs, cnts = (offs,), (cnts,)
    return b"".join(raw[o:o + c] for o, c in zip(offs, cnts, strict=True))


def _decode_image(obj: Stream, w: int, h: int, bpc: int) -> Image.Image:
    filters = _filters(obj)
    if bpc == 1 and all(f in _QPDF_DECODABLE for f in filters):
        return Image.frombytes("1", (w, h), obj.read_bytes())
    img = pikepdf.PdfImage(obj).as_pil_image()
    # pikepdf attaches the /SMask as an alpha channel; the mask stays a separate stream here, so drop it
    # (PIL's RGBA->RGB / LA->L conversion discards alpha without compositing).
    if img.mode == "RGBA":
        img = img.convert("RGB")
    elif img.mode == "LA":
        img = img.convert("L")
    elif img.mode == "PA":
        img = img.convert("RGBA").convert("RGB")
    return img


_RESAMPLE = {"average": Image.BOX, "bicubic": Image.BICUBIC, "subsample": Image.NEAREST}


def _resample(img: Image.Image, size: tuple[int, int], nearest: bool = False, method: str = "bicubic") -> Image.Image:
    """Downsample with Acrobat's methods: average (box filter), bicubic, or subsample (nearest)."""
    if img.size == size:
        return img
    if img.mode == "1":
        if nearest:
            return img.resize(size, Image.NEAREST)
        g = img.convert("L").resize(size, Image.BOX if method == "average" else Image.BICUBIC)
        return g.point(lambda v: 255 if v >= 128 else 0).convert("1")
    return img.resize(size, Image.NEAREST if nearest else _RESAMPLE.get(method, Image.BICUBIC))


class _ImageStats:
    def __init__(self) -> None:
        self.examined = self.downsampled = self.recompressed = self.skipped_larger = self.unsupported = 0
        self.masks = 0
        self.bytes_before = self.bytes_after = 0
        self.jbig2 = self.jbig2_fallback = 0
        self.jbig2_errors: list[str] = []
        self.jbig2_batch: list[tuple[Stream, Image.Image, int]] = []  # symbol mode: (image, pixels, raw size)


class _Jbig2:
    """jbig2enc (``jbig2``) wrapper. Generic-region coding is lossless; symbol mode (text regions with
    a shared ``/JBIG2Globals`` dictionary, opt-in) is smaller and visually lossless."""

    @property
    def encoder(self) -> str | None:
        return find_binary(osettings.jbig2_bin, "jbig2")

    @staticmethod
    def _png(img: Image.Image, path: Path) -> None:
        img.convert("1").save(path, format="PNG")

    def encode(self, img: Image.Image) -> tuple[bytes, Name, Any]:
        """Generic region, PDF mode (no file header): ``jbig2 -p in.png`` writes the stream to stdout."""
        exe = self.encoder
        if exe is None:
            raise RuntimeError("jbig2enc is not installed")
        with tempfile.TemporaryDirectory(prefix="folio-jbig2-") as td:
            src = Path(td) / "in.png"
            self._png(img, src)
            proc = subprocess.run([exe, "-p", str(src)], capture_output=True, timeout=300, check=False, cwd=td)
            if proc.returncode != 0 or not proc.stdout:
                raise RuntimeError((proc.stderr or b"").decode("utf-8", "replace").strip()[-200:] or "jbig2 failed")
            return proc.stdout, Name.JBIG2Decode, None

    def encode_symbols(self, imgs: list[Image.Image]) -> tuple[bytes, list[bytes]]:
        """Symbol mode over several images: (globals, per-image streams) from ``jbig2 -s -p -b out``."""
        exe = self.encoder
        if exe is None:
            raise RuntimeError("jbig2enc is not installed")
        with tempfile.TemporaryDirectory(prefix="folio-jbig2-") as td:
            files = []
            for k, img in enumerate(imgs):
                f = Path(td) / f"p{k:05d}.png"
                self._png(img, f)
                files.append(str(f))
            proc = subprocess.run([exe, "-s", "-p", "-b", "out", *files], capture_output=True, timeout=900,
                                  check=False, cwd=td)
            if proc.returncode != 0:
                raise RuntimeError((proc.stderr or b"").decode("utf-8", "replace").strip()[-200:] or "jbig2 failed")
            glob = (Path(td) / "out.sym").read_bytes()
            pages = [(Path(td) / f"out.{k:04d}").read_bytes() for k in range(len(imgs))]
            return glob, pages


jbig2 = _Jbig2()


def _encode(img: Image.Image, mode: str, quality: int) -> tuple[bytes, Name, Any]:
    """Encode pixels; returns (data, filter, decode_parms)."""
    if mode == "ccitt":
        return _ccitt_g4(img), Name.CCITTFaxDecode, Dictionary(K=-1, Columns=img.width, Rows=img.height, BlackIs1=True)
    if mode == "jpeg":
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue(), Name.DCTDecode, None
    if mode == "jpeg2000":
        buf = io.BytesIO()
        ratio = 2 + (100 - quality) * 0.6  # q 100 -> 2:1, q 75 -> 17:1, q 40 -> 38:1
        img.save(buf, format="JPEG2000", quality_mode="rates", quality_layers=[ratio], irreversible=True)
        return buf.getvalue(), Name.JPXDecode, None
    return zlib.compress(img.tobytes(), 9), Name.FlateDecode, None


def _write_image(obj: Stream, data: bytes, flt: Name, parms: Any, img: Image.Image, bpc: int,
                 colorspace: Any = None) -> None:
    obj.write(data, filter=flt, decode_parms=parms)
    if parms is None and "/DecodeParms" in obj:
        del obj["/DecodeParms"]
    obj.Width, obj.Height, obj.BitsPerComponent = img.width, img.height, bpc
    if colorspace is not None:
        obj.ColorSpace = colorspace
        _del(obj, "/Decode")


def _process_mask(mask: Stream, size: tuple[int, int] | None, scale: float, stats: _ImageStats) -> None:
    """Downsample a soft mask alongside its image; always lossless (Flate) to avoid halos."""
    try:
        mw, mh = int(mask.Width), int(mask.Height)
        img = pikepdf.PdfImage(mask).as_pil_image().convert("L")
    except Exception:  # noqa: BLE001
        return
    new = size or (max(1, round(mw * scale)), max(1, round(mh * scale)))
    if new == (mw, mh):
        return
    data = zlib.compress(_resample(img, new).tobytes(), 9)
    if len(data) >= len(mask.read_raw_bytes()) and new[0] >= mw:
        return
    _write_image(mask, data, Name.FlateDecode, None, _resample(img, new), 8)
    stats.masks += 1


def _process_images(pdf: pikepdf.Pdf, dpis: dict[int, float], cfg: ImageOptions, log: _Log,
                    progress: Callable[[float, str], None]) -> _ImageStats:
    stats = _ImageStats()
    smask_ids = set()
    for o in _all_dicts(pdf):
        sm = _get(o, "/SMask")
        if isinstance(sm, Stream):
            smask_ids.add(sm.objgen)
    items = list(dpis.items())
    for k, (xref, eff) in enumerate(items):
        if k % 8 == 0:
            progress(k / max(len(items), 1), f"Optimizing image {k + 1} of {len(items)}")
        try:
            obj = pdf.get_object((xref, 0))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(obj, Stream) or _name(_get(obj, "/Subtype")) != "Image" or obj.objgen in smask_ids:
            continue
        stats.examined += 1
        try:
            _process_one(obj, eff, cfg, stats)
        except Exception:  # noqa: BLE001 - leave images we cannot decode untouched
            stats.unsupported += 1
    if stats.jbig2_batch:
        _flush_jbig2(pdf, cfg, stats)
    if cfg.mono_compression == "jbig2":
        if jbig2.encoder is None:
            log.warn("JBIG2 compression", "no JBIG2 encoder (jbig2enc) is installed; monochrome images used CCITT "
                                          "Group 4 instead. Install jbig2enc or set FOLIO_JBIG2_BIN.")
        elif stats.jbig2_errors:
            log.warn("JBIG2 compression", f"jbig2enc failed on {len(stats.jbig2_errors)} image(s), which used CCITT "
                                          f"Group 4 instead ({stats.jbig2_errors[0]})")
        elif stats.jbig2:
            log.done("JBIG2 compression", f"{stats.jbig2} monochrome image(s) encoded with JBIG2")
    return stats


def _flush_jbig2(pdf: pikepdf.Pdf, cfg: ImageOptions, stats: _ImageStats) -> None:
    """Encode the queued monochrome images in JBIG2 symbol mode with one shared /JBIG2Globals stream."""
    batch, stats.jbig2_batch = stats.jbig2_batch, []
    try:
        glob, pages = jbig2.encode_symbols([img for _, img, _ in batch])
        gstream = pdf.make_stream(glob)
    except Exception as e:  # noqa: BLE001 - fall back to CCITT G4 per image
        stats.jbig2_errors.append(str(e)[:200])
        for obj, img, raw_len in batch:
            data, flt, parms = _encode(img, "ccitt", 0)
            _write_image(obj, data, flt, parms, img, 1)
            stats.bytes_before += raw_len
            stats.bytes_after += len(data)
        return
    for (obj, img, raw_len), data in zip(batch, pages, strict=True):
        _write_image(obj, data, Name.JBIG2Decode, Dictionary(JBIG2Globals=gstream), img, 1)
        if _get(obj, "/ColorSpace") is None and not _get(obj, "/ImageMask"):
            obj.ColorSpace = Name.DeviceGray
        stats.jbig2 += 1
        stats.bytes_before += raw_len
        stats.bytes_after += len(data)


def _process_one(obj: Stream, eff: float, cfg: ImageOptions, stats: _ImageStats) -> str:
    w, h = int(obj.Width), int(obj.Height)
    is_mask = bool(_get(obj, "/ImageMask"))
    bpc = 1 if is_mask else int(_get(obj, "/BitsPerComponent") or 8)
    filters = _filters(obj)
    if "JBIG2Decode" in filters or w < 8 or h < 8:
        stats.unsupported += "JBIG2Decode" in filters
        return "skip"
    cs = _get(obj, "/ColorSpace")
    raw_len = len(obj.read_raw_bytes())
    color_key = isinstance(_get(obj, "/Mask"), Array)

    if is_mask or bpc == 1:
        if isinstance(cs, Array) and _name(cs[0]) == "Indexed":
            stats.unsupported += 1
            return "skip"
        klass = "mono"
        target, above, method, mode, quality = cfg.for_class("mono")
    else:
        comps = _components(cs)
        indexed = isinstance(cs, Array) and len(cs) > 1 and _name(cs[0]) == "Indexed"
        if indexed:
            comps = _components(cs[1])
        if comps not in (1, 3, 4) or (bpc != 8 and not indexed):
            stats.unsupported += 1
            return "skip"
        klass = "gray" if comps == 1 else "color"
        target, above, method, mode, quality = cfg.for_class(klass)
        if comps == 4:
            if "DCTDecode" in filters:
                stats.unsupported += 1  # Adobe-inverted CMYK JPEGs are left exactly as they are
                return "skip"
            if mode in ("jpeg", "jpeg2000"):
                mode = "flate"
        if color_key and mode in ("jpeg", "jpeg2000"):
            mode = "flate"  # colour-key masking needs exact sample values

    # The threshold never drops below this image class's target: downsampling never upsamples.
    threshold = max(above or cfg.downsample_above_dpi or target * 1.5, target) if target else None
    scale = 1.0
    if target and threshold and eff > threshold:
        scale = min(1.0, target / eff)
    new_size = (max(1, round(w * scale)), max(1, round(h * scale)))
    if new_size == (w, h):
        scale = 1.0

    current = {"DCTDecode": "jpeg", "JPXDecode": "jpeg2000", "CCITTFaxDecode": "ccitt", "JBIG2Decode": "jbig2"}.get(
        filters[-1] if filters else "", "flate" if filters else "raw"
    )
    if mode == "keep":
        if scale == 1.0:
            return "skip"
        mode = current if current in ("jpeg", "jpeg2000", "ccitt") else "flate"
        if klass == "mono" and mode not in ("ccitt", "flate", "jbig2"):
            mode = "flate"
    if klass == "mono" and mode == "jbig2" and (jbig2.encoder is None or is_mask):
        # No encoder (or a stencil mask, whose polarity JBIG2 readers disagree on): CCITT G4 is the best
        # lossless bilevel codec available.
        mode = "ccitt"
        stats.jbig2_fallback += 1
    if scale == 1.0 and mode == current and mode in ("flate", "ccitt", "jbig2"):
        return "skip"  # lossless already; Flate recompression happens on save

    img = _decode_image(obj, w, h, bpc)
    new_cs = None
    if klass == "mono":
        if img.mode != "1":
            img = img.convert("L").point(lambda v: 255 if v >= 128 else 0, "1")
    elif img.mode == "P" or (isinstance(cs, Array) and _name(cs[0]) == "Indexed"):
        base = cs[1]
        img = img.convert("L" if _components(base) == 1 else "RGB")
        new_cs = base
    elif img.mode not in ("L", "RGB", "CMYK"):
        stats.unsupported += 1
        return "skip"
    if klass == "gray" and img.mode != "L":
        img = img.convert("L")

    img = _resample(img, new_size, nearest=color_key or method == "subsample", method=method)
    if mode == "jbig2" and cfg.jbig2_symbol_mode:
        # pixel data is written by _flush_jbig2 once every page's images are known (shared dictionary)
        stats.jbig2_batch.append((obj, img, raw_len))
        _finish_resample(obj, w, h, scale, new_size, stats)
        return "done"
    if mode == "jbig2":
        try:
            data, flt, parms = jbig2.encode(img)
        except Exception as e:  # noqa: BLE001 - encoder failure: fall back to CCITT
            stats.jbig2_errors.append(str(e)[:200])
            data, flt, parms = _encode(img, "ccitt", quality)
    else:
        data, flt, parms = _encode(img, mode, quality)
    if cfg.skip_if_larger and len(data) >= raw_len:
        stats.skipped_larger += 1
        return "skip"
    stats.bytes_before += raw_len
    stats.bytes_after += len(data)
    _write_image(obj, data, flt, parms, img, 1 if klass == "mono" else 8, new_cs)
    if flt == Name.JBIG2Decode:
        stats.jbig2 += 1
        if is_mask is False and _get(obj, "/ColorSpace") is None:
            obj.ColorSpace = Name.DeviceGray
    _finish_resample(obj, w, h, scale, new_size, stats)
    return "done"


def _finish_resample(obj: Stream, w: int, h: int, scale: float, new_size: tuple[int, int],
                     stats: _ImageStats) -> None:
    if scale < 1.0:
        stats.downsampled += 1
        sm = _get(obj, "/SMask")
        if isinstance(sm, Stream):
            same = int(_get(sm, "/Width") or 0) == w and int(_get(sm, "/Height") or 0) == h
            _process_mask(sm, new_size if same or "/Matte" in sm else None, scale, stats)
    else:
        stats.recompressed += 1


# =================================================================================================
# optimizer: orchestration
# =================================================================================================


def _compare(before: dict, after: dict) -> list[dict]:
    a = {c["key"]: c for c in after["categories"]}
    rows = []
    for c in before["categories"]:
        b_bytes, a_bytes = c["bytes"], a.get(c["key"], {}).get("bytes", 0)
        rows.append({
            "name": c["name"],
            "before": b_bytes,
            "after": a_bytes,
            "saved": b_bytes - a_bytes,
            "saved_percent": round(100.0 * (b_bytes - a_bytes) / b_bytes, 1) if b_bytes else 0.0,
        })
    return rows


def _needs_pymupdf(cfg: OptimizerSettings) -> bool:
    return any((
        cfg.discard_user_data.form_data,
        cfg.discard_objects.form_fields,
        cfg.fonts.subset,
        cfg.clean_up.remove_unused_resources,
        cfg.clean_up.optimize_page_content,
    ))


def optimize_file(src: StoredFile, password: str | None, cfg: OptimizerSettings, preset: str,
                  progress: ProgressFn) -> ToolResult:
    log = _Log()
    progress(0.02, "Auditing space usage")
    before = audit_path(src.fs_path, password)
    with pikepdf.open(src.fs_path, password=password or "") as probe:
        was_encrypted = probe.is_encrypted
    tmp = Path(tempfile.mkdtemp(prefix="folio-optimizer-"))
    try:
        stage, stage_pw = src.fs_path, password
        if cfg.discard_user_data.form_data:
            # Reset values first so that flattening (if requested too) bakes the empty form.
            with pikepdf.open(src.fs_path, password=password or "") as pk:
                n = reset_fields(pk)
                stage, stage_pw = tmp / "stage0.pdf", None
                pk.save(stage, encryption=False)
            log.outcome("Reset form data", n, f"{n} field(s) reset to their defaults", "No form fields")
        if cfg.transparency.flatten:
            progress(0.12, "Flattening transparency")
            nxt = tmp / "flat.pdf"
            _flatten_transparency(stage, stage_pw, cfg.transparency, nxt, log)
            if nxt.exists():
                stage, stage_pw = nxt, None
        if _needs_pymupdf(cfg):
            nxt = tmp / "stage1.pdf"
            _pymupdf_pass(stage, stage_pw, cfg, nxt, log, progress)
            stage, stage_pw = nxt, None
        progress(0.4, "Measuring image resolution")
        dpis = _display_dpi(stage, stage_pw)
        pdf = pikepdf.open(stage, password=stage_pw or "")
        try:
            progress(0.45, "Discarding objects")
            _discard(pdf, cfg, log)
            cu = cfg.clean_up
            if cu.remove_invalid_bookmarks:
                try:
                    n = _remove_invalid_bookmarks(pdf)
                    log.outcome("Remove invalid bookmarks", n, f"{n} removed", "None found")
                except Exception as e:  # noqa: BLE001
                    log.warn("Remove invalid bookmarks", f"outline could not be checked ({e})")
            if cu.remove_invalid_links:
                n = _remove_invalid_links(pdf)
                log.outcome("Remove invalid links", n, f"{n} removed", "None found")
            if cu.remove_unreferenced_destinations:
                n = _remove_unreferenced_dests(pdf)
                log.outcome("Remove unreferenced destinations", n, f"{n} removed", "None found")
            if cfg.fonts.unembed_standard14:
                n, unsafe = _unembed_standard14(pdf)
                if unsafe:
                    log.warn("Unembed standard fonts", f"{unsafe} symbolic or custom-encoded font(s) kept embedded")
                log.outcome("Unembed standard fonts", n, f"{n} font(s)", "No embedded standard-14 fonts")
            if cfg.fonts.unembed:
                done_fonts, kept_fonts = _unembed_named(pdf, cfg.fonts.unembed)
                log.outcome("Unembed fonts", done_fonts, ", ".join(done_fonts),
                            "None of the listed fonts could be unembedded")
                for k in kept_fonts:
                    log.warn("Unembed fonts", f"kept {k}")

            progress(0.5, "Optimizing images")
            stats = _process_images(
                pdf, dpis, cfg.images, log, lambda f, m: progress(0.5 + 0.3 * f, m)
            )
            if stats.unsupported:
                log.warn("Images", f"{stats.unsupported} image(s) use an encoding or colour space that was left as is")
            if stats.downsampled or stats.recompressed:
                log.done("Optimize images", f"{stats.downsampled} downsampled, {stats.recompressed} recompressed")
            else:
                log.skip("Optimize images", "No image needed changing")

            if cu.remove_unused_resources:
                try:
                    pdf.remove_unreferenced_resources()
                    log.done("Remove unused resources", "Unreferenced fonts, images and objects dropped")
                except Exception as e:  # noqa: BLE001
                    log.warn("Remove unused resources", f"failed ({e})")

            progress(0.85, "Writing")
            osm = {
                "generate": pikepdf.ObjectStreamMode.generate,
                "preserve": pikepdf.ObjectStreamMode.preserve,
                "disable": pikepdf.ObjectStreamMode.disable,
            }[cu.object_streams]
            force_version = ""
            if cu.pdf_version != "keep":
                force_version = cu.pdf_version
                if cu.pdf_version == "1.4" and cu.object_streams != "disable":
                    osm = pikepdf.ObjectStreamMode.disable
                    log.warn("Object streams", "PDF 1.4 has no object streams; they were disabled")
                if float(cu.pdf_version) < float(pdf.pdf_version):
                    log.warn(
                        "PDF version",
                        f"lowered from {pdf.pdf_version}; features newer than {cu.pdf_version} are not converted",
                    )
            out_id, out_path = store.output_path(with_suffix(src.name, "-optimized"))
            pdf.save(
                out_path,
                object_stream_mode=osm,
                compress_streams=True,
                recompress_flate=cu.recompress_flate,
                linearize=cu.linearize,
                force_version=force_version,
                fix_metadata_version=not cfg.discard_user_data.metadata_xmp,
                encryption=False,
            )
        finally:
            pdf.close()
        if cu.object_streams == "generate" and osm == pikepdf.ObjectStreamMode.generate:
            log.done("Compress object structure", "Object streams generated")
        if cu.recompress_flate:
            log.done("Recompress Flate streams")
        if cu.linearize:
            log.done("Fast web view", "File linearized")
        if force_version:
            log.done("Set PDF version", force_version)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    sf = store.register_output(out_id, out_path, "application/pdf")
    if was_encrypted:
        log.warn("Security", "the optimized copy is not encrypted; re-apply a password with Protect PDF")
    progress(0.95, "Auditing result")
    after = audit_path(sf.fs_path)
    if sf.size >= src.size:
        log.warn("Size", "the optimized file is not smaller than the original (it was already compact)")
    saved = src.size - sf.size
    data = {
        "preset": preset,
        "original_size": src.size,
        "optimized_size": sf.size,
        "saved_bytes": saved,
        "saved_percent": round(100.0 * saved / src.size, 2) if src.size else 0.0,
        "pdf_version": after["pdf_version"],
        "linearized": after["linearized"],
        "images_examined": stats.examined,
        "images_downsampled": stats.downsampled,
        "images_recompressed": stats.recompressed,
        "images_skipped_larger": stats.skipped_larger,
        "soft_masks_resampled": stats.masks,
        "categories": _compare(before, after),
        "actions": log.actions,
        "settings": cfg.model_dump(),
    }
    return ToolResult(outputs=[file_out(sf, after["page_count"])], data=data, warnings=log.warnings)


@router.post("/optimize", response_model=JobOut)
def optimize(req: OptimizeRequest, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Run the PDF Optimizer as a background job and return its JobOut."""
    base, label = _custom_base(db, principal, req.preset)
    fid = req.first_id()
    src = store.get(fid)
    try:  # validate (400/401/404/422) before queueing
        open_pdf(fid, req.password).close()
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - damaged file with a %PDF header
        raise HTTPException(status_code=422, detail=f"The PDF could not be parsed: {e}") from e
    _open_pike(src.fs_path, req.password).close()
    cfg = req.resolve(base)

    def work(progress: ProgressFn) -> ToolResult:
        return optimize_file(src, req.password, cfg, label, progress)

    return jobs.submit(work)

