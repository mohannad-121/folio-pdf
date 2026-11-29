"""Advanced printing & output preparation: Acrobat's print dialog features, reproduced as PDF preparation.

AM PDF Editor cannot drive a physical printer, so every print option is applied to a *print-ready PDF*
that any printer driver can then print at 100 % without further decisions:

* **prepare**: page selection (ranges, odd/even, bookmark sections), paper size, orientation,
  scaling (fit, actual size, shrink oversized, custom %), centring, auto-rotation, automatic or
  manual duplex ordering, collated copies, reverse order, comments (none / document / with markups
  / summary pages), layers (honour ``/Usage /Print``), grayscale, "print as image", form fields and
  crop marks, and pages per sheet (2/4/6/9/16-up in any of the four reading orders, with optional
  page borders). Each output page is exactly the paper size; the source page is placed onto it with
  ``show_pdf_page`` (a Form XObject, so vector content and text are preserved).
* **poster**: tiles each page across several sheets with overlap, cut marks and tile labels, using
  ``show_pdf_page(..., clip=...)`` so every tile is still vector.
* **with-comments**: flattens comments inline, or lays every page out at 70 % with a numbered
  comment column and connector lines (Acrobat's "Summarize comments" layout).
* **separations**: one grayscale sheet per ink plate per page (CMYK render split into channels,
  Ghostscript ``tiffsep`` for spot plates when available) with registration marks and labels.
* **presets**: reads/writes the ``/ViewerPreferences`` print keys (``/PrintScaling``, ``/Duplex``,
  ``/PickTrayByPDFSize``, ``/NumCopies``, ``/PrintPageRange``, ``/PrintClip``) that pre-fill a
  viewer's print dialog.
* **info**: page sizes, mixed-size detection, suggested paper and sheet counts.

Layers: ``show_pdf_page`` does not carry ``/OCProperties`` across, so hidden optional content would
suddenly print. Before imposition the document's optional content is therefore resolved for the
requested state (print state, current view state or all on) and *flattened*: hidden sections lose
their painting operators (graphics-state operators are kept, as the spec requires when content is
hidden), hidden XObjects and annotations are removed and every remaining ``/OC`` marker is dropped.
"""

from __future__ import annotations

import io
import math
import re
import tempfile
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any, Literal

import pikepdf
import pymupdf
from fastapi import APIRouter, HTTPException
from pikepdf import Array, Dictionary, Name
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..pdfutil import file_out, find_binary, open_pdf, require_pdf, run, save_doc, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import store

router = APIRouter(prefix="/api/printing", tags=["printing"])

# ---- plan gating (merged into app.plans at import time) ----------------------------------------

TOOL_TIERS: dict[str, str] = {
    "print-prep": "plus",
    "poster-print": "plus",
    "print-with-comments": "plus",
    "separations-print": "plus",
    "print-presets": "plus",
}
TOOL_LABELS: dict[str, str] = {
    "print-prep": "Print preparation (paper, scaling, duplex, copies)",
    "poster-print": "Poster / tiled printing",
    "print-with-comments": "Print with comments",
    "separations-print": "Print separations",
    "print-presets": "Viewer print presets",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("POST", "/api/printing/prepare"): "print-prep",
    ("POST", "/api/printing/poster"): "poster-print",
    ("POST", "/api/printing/with-comments"): "print-with-comments",
    ("POST", "/api/printing/separations"): "separations-print",
    ("POST", "/api/printing/presets"): "print-presets",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = set()
FEATURES: dict[str, list[str]] = {
    "plus": [
        "Print preparation: fit to paper, duplex and manual duplex, posters, comment summaries, "
        "separations and viewer print presets",
    ],
}


class PrintingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    gs_bin: str = ""  # FOLIO_GS_BIN: explicit Ghostscript binary (only used for spot plates)


psettings = PrintingSettings()

MM = 72.0 / 25.4  # points per millimetre
MAX_SHEETS = 2000
MAX_PIXELS = 64_000_000  # per raster render; larger renders get a lower resolution

PAPERS_MM: dict[str, tuple[float, float]] = {
    "A5": (148.0, 210.0),
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
    "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6),
    "Tabloid": (279.4, 431.8),
}
PaperName = Literal["A4", "Letter", "Legal", "A3", "A5", "Tabloid", "custom"]

MARKER = (0.85, 0.33, 0.05)
GRAY = (0.45, 0.45, 0.45)


def ghostscript_bin() -> str | None:
    """Ghostscript binary (FOLIO_GS_BIN or PATH) or None."""
    return find_binary(psettings.gs_bin, "gs", "gswin64c", "gswin32c")


# ---- shared helpers ----------------------------------------------------------------------------


class _Base(BaseModel):
    file_id: str
    password: str | None = None


def _paper_pt(paper: str, w_mm: float | None, h_mm: float | None) -> tuple[float, float]:
    """Paper size in points, normalised to portrait (short side first)."""
    if paper == "custom":
        if not w_mm or not h_mm:
            raise HTTPException(status_code=400, detail="Custom paper needs w_mm and h_mm")
        w, h = w_mm, h_mm
    else:
        if paper not in PAPERS_MM:
            raise HTTPException(status_code=400, detail=f"Unknown paper size {paper}")
        w, h = PAPERS_MM[paper]
    w, h = w * MM, h * MM
    return (min(w, h), max(w, h))


def select_pages(doc: pymupdf.Document, spec: str | None) -> list[int]:
    """0-based page indexes for a page spec.

    Besides the usual ``1-3,5,8-`` / ``odd`` / ``even`` / ``last`` syntax this accepts
    ``bookmarks:<regex>``: every bookmark whose title matches (case-insensitive) selects its whole
    section, i.e. from its target page up to the page before the next bookmark of the same or a
    higher outline level.
    """
    spec = (spec or "all").strip()
    if spec.lower().startswith("bookmarks:"):
        pattern = spec.split(":", 1)[1].strip()
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error as e:
            raise HTTPException(status_code=400, detail=f"Invalid bookmark pattern: {e}") from e
        toc = doc.get_toc(simple=True)
        if not toc:
            raise HTTPException(status_code=400, detail="This PDF has no bookmarks to select pages by")
        picked: set[int] = set()
        for i, (lvl, title, pg, *_r) in enumerate(toc):
            if pg < 1 or not rx.search(title or ""):
                continue
            start = pg - 1
            end = doc.page_count
            for lvl2, _t2, pg2, *_r2 in toc[i + 1 :]:
                if lvl2 <= lvl and pg2 >= 1:
                    end = pg2 - 1
                    break
            picked.update(range(start, max(end, start + 1)))
        picked = {p for p in picked if 0 <= p < doc.page_count}
        if not picked:
            raise HTTPException(status_code=400, detail=f"No bookmark matches {pattern!r}")
        return sorted(picked)
    try:
        return parse_page_spec(spec, doc.page_count)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


def _fmt_mm(v_pt: float) -> float:
    return round(v_pt / MM, 1)


def _wrap(text: str, width: float, size: float, font: str = "helv") -> list[str]:
    """Greedy word wrap using the base-14 font metrics PyMuPDF writes with."""

    def length(s: str) -> float:
        return pymupdf.get_text_length(s, fontname=font, fontsize=size)

    lines: list[str] = []
    for para in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        cur = ""
        for word in para.split(" "):
            cand = word if not cur else f"{cur} {word}"
            if length(cand) <= width:
                cur = cand
                continue
            if cur:
                lines.append(cur)
            while len(word) > 1 and length(word) > width:
                k = len(word)
                while k > 1 and length(word[:k]) > width:
                    k -= 1
                lines.append(word[:k])
                word = word[k:]
            cur = word
        lines.append(cur)
    return lines


# ---- text AM PDF Editor writes (comment summaries, callouts, labels) --------------------------------------
#
# Latin-1 text is written with the base-14 Helvetica family, which needs no embedding. Anything
# else (Cyrillic, Greek, CJK, Arabic, Hebrew, ...) goes through MuPDF's HTML layout instead: it picks
# MuPDF's built-in Noto / Droid fallback font per character, shapes Arabic-script text and orders
# right-to-left runs. Those fonts are embedded whole, so a document that received such text gets its
# fonts subset before it is saved (see ``_UnicodeText.finish``).

_FONT_CSS = {"helv": "", "hebo": "font-weight: bold;", "heit": "font-style: italic;"}


def needs_unicode(text: str | None) -> bool:
    """True when ``text`` has characters the base-14 fonts (Latin-1) cannot show."""
    return any(ord(ch) > 0xFF for ch in text or "")


def _html(text: str, size: float, font: str, color: tuple) -> tuple[str, str]:
    body = escape(text.replace("\r\n", "\n").replace("\r", "\n")).replace("\n", "<br>")
    hexcolor = "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02x}" for c in color)
    css = (
        f"* {{font-family: sans-serif; font-size: {size:.2f}pt; line-height: 1.25; "
        f"color: {hexcolor}; margin: 0; padding: 0; {_FONT_CSS.get(font, '')}}}"
    )
    return f"<div>{body}</div>", css


class _UnicodeText:
    """Measures and writes non-Latin paragraphs with MuPDF's HTML layout (fallback fonts, shaping, bidi)."""

    MEASURE_HEIGHT = 14400.0

    def __init__(self) -> None:
        self.used = False

    def height(self, text: str, width: float, size: float, font: str = "helv") -> float:
        """Height ``text`` needs when wrapped to ``width``."""
        html, css = _html(text, size, font, (0, 0, 0))
        scratch = pymupdf.open()
        try:
            page = scratch.new_page(width=width + 20, height=self.MEASURE_HEIGHT)
            spare, _ = page.insert_htmlbox(pymupdf.Rect(0, 0, width, self.MEASURE_HEIGHT), html, css=css)
        finally:
            scratch.close()
        return self.MEASURE_HEIGHT - spare if spare >= 0 else self.MEASURE_HEIGHT

    def write(
        self,
        page: pymupdf.Page,
        rect: pymupdf.Rect,
        text: str,
        size: float,
        font: str = "helv",
        color: tuple = (0, 0, 0),
        shrink: bool = False,
    ) -> float | None:
        """Write ``text`` into ``rect``; height used, or None (nothing written) when it does not fit."""
        if rect.is_empty or rect.height < size:
            return None
        html, css = _html(text, size, font, color)
        spare, _ = page.insert_htmlbox(rect, html, css=css, scale_low=0 if shrink else 1)
        if spare < 0:
            return None
        self.used = True
        return rect.height - spare

    def label(
        self,
        page: pymupdf.Page,
        point: tuple[float, float],
        text: str,
        size: float,
        font: str = "helv",
        color: tuple = (0, 0, 0),
    ) -> None:
        """One-line label with its baseline at ``point`` (base-14 when possible)."""
        if not needs_unicode(text):
            page.insert_text(point, text, fontsize=size, fontname=font, color=color)
            return
        x, y = point
        rect = pymupdf.Rect(x, y - size * 1.05, max(x + size * 2, page.rect.x1 - 2), y + size * 0.45)
        self.write(page, rect, text, size, font, color, shrink=True)

    def finish(self, doc: pymupdf.Document, warnings: list[str] | None = None) -> None:
        """Subset the fallback fonts the HTML layout embedded whole (CJK fonts are several MB)."""
        if not self.used:
            return
        try:
            doc.subset_fonts()
        except Exception as e:  # noqa: BLE001 - the output is still correct, only larger
            if warnings is not None:
                warnings.append(f"Fonts for non-Latin comment text could not be subset ({e}); the file is larger.")


def _corner_marks(page: pymupdf.Page, r: pymupdf.Rect, offset: float = 3 * MM, length: float = 6 * MM) -> None:
    """Simple crop marks: two short hairlines outside each corner of ``r``."""
    shape = page.new_shape()
    for x, y, dx, dy in ((r.x0, r.y0, -1, -1), (r.x1, r.y0, 1, -1), (r.x0, r.y1, -1, 1), (r.x1, r.y1, 1, 1)):
        shape.draw_line((x + dx * offset, y), (x + dx * (offset + length), y))
        shape.draw_line((x, y + dy * offset), (x, y + dy * (offset + length)))
    shape.finish(color=(0, 0, 0), width=0.3)
    shape.commit()


def _new_sheet(doc: pymupdf.Document, width: float, height: float) -> pymupdf.Page:
    """New page with the base-14 fonts we write with registered up front.

    PyMuPDF's ``insert_text`` skips registering a font whose name it already finds anywhere on the page,
    including inside a placed page's Form XObject, which would leave our labels without a font resource.
    """
    page = doc.new_page(width=width, height=height)
    for name in ("helv", "hebo", "heit"):
        page.insert_font(fontname=name)
    return page


def _registration_mark(page: pymupdf.Page, center: pymupdf.Point, radius: float = 2.5 * MM) -> None:
    """Registration target: a circle, a smaller filled circle and a crosshair."""
    shape = page.new_shape()
    shape.draw_circle(center, radius)
    shape.draw_line((center.x - radius * 1.6, center.y), (center.x + radius * 1.6, center.y))
    shape.draw_line((center.x, center.y - radius * 1.6), (center.x, center.y + radius * 1.6))
    shape.finish(color=(0, 0, 0), width=0.3)
    shape.draw_circle(center, radius * 0.35)
    shape.finish(color=(0, 0, 0), fill=(0, 0, 0), width=0.3)
    shape.commit()


def _set_print_prefs(doc: pymupdf.Document, duplex: str | None = None) -> None:
    """Tell viewers not to rescale an already paper-sized document and to pick trays by page size."""
    duplex_name = {"long-edge": "DuplexFlipLongEdge", "short-edge": "DuplexFlipShortEdge"}.get(duplex or "", "Simplex")
    doc.xref_set_key(
        doc.pdf_catalog(),
        "ViewerPreferences",
        f"<</PrintScaling/None/Duplex/{duplex_name}/PickTrayByPDFSize true>>",
    )


# ---- optional content (layers) resolution ----------------------------------------------------------

_PAINT_PATH = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"}
_DROP_WHEN_HIDDEN = {"Tj", "TJ", "Do", "sh"}


def _ins(op: str, *operands: Any) -> pikepdf.ContentStreamInstruction:
    return pikepdf.ContentStreamInstruction(list(operands), pikepdf.Operator(op))


_BASE14_FONTS = {
    "Helvetica": "helv",
    "Helvetica-Bold": "hebo",
    "Helvetica-Oblique": "heit",
    "Helvetica-BoldOblique": "hebi",
    "Times-Roman": "tiro",
    "Times-Bold": "tibo",
    "Times-Italic": "tiit",
    "Times-BoldItalic": "tibi",
    "Courier": "cour",
    "Courier-Bold": "cobo",
    "Courier-Oblique": "coit",
    "Courier-BoldOblique": "cobi",
    "Symbol": "symb",
    "ZapfDingbats": "zadb",
}


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except Exception:  # noqa: BLE001
        return default


class _FontMetrics:
    """Glyph widths of one PDF font: enough to advance the text position past hidden text.

    Widths are kept in thousandths of text space (``/Widths``, CIDFont ``/W`` + ``/DW``, Type 3 widths
    scaled by ``/FontMatrix``); unembedded base-14 fonts without ``/Widths`` use the standard metrics.
    """

    def __init__(self, font: Any) -> None:
        self.two_byte = False
        self.vertical = False
        self.widths: dict[int, float] = {}
        self.default = 0.0
        self.scale = 1.0
        self.base14: str | None = None
        if not isinstance(font, Dictionary):
            return
        if font.get("/Subtype") == Name.Type0:
            self.two_byte = True
            self.vertical = str(font.get("/Encoding", "")).endswith("-V")
            desc = font.get("/DescendantFonts")
            d = desc[0] if isinstance(desc, Array) and len(desc) else None
            if isinstance(d, Dictionary):
                self.default = _num(d.get("/DW"), 1000.0)
                self._cid_widths(d.get("/W"))
            else:
                self.default = 1000.0
            return
        if font.get("/Subtype") == Name.Type3:
            fm = font.get("/FontMatrix")
            if isinstance(fm, Array) and len(fm) >= 1:
                self.scale = _num(fm[0], 0.001) * 1000
        first = int(_num(font.get("/FirstChar"), 0))
        widths = font.get("/Widths")
        if isinstance(widths, Array):
            for i, w in enumerate(widths):
                self.widths[first + i] = _num(w)
        fd = font.get("/FontDescriptor")
        if isinstance(fd, Dictionary):
            self.default = _num(fd.get("/MissingWidth"))
        if not self.widths:
            self.base14 = _BASE14_FONTS.get(str(font.get("/BaseFont", "/"))[1:])

    def _cid_widths(self, w: Any) -> None:
        if not isinstance(w, Array):
            return
        items = list(w)
        i = 0
        while i < len(items):
            start = int(_num(items[i]))
            nxt = items[i + 1] if i + 1 < len(items) else None
            if isinstance(nxt, Array):
                for k, v in enumerate(nxt):
                    self.widths[start + k] = _num(v)
                i += 2
            elif i + 2 < len(items):
                end, v = int(_num(nxt)), _num(items[i + 2])
                for cid in range(start, min(end, start + 65535) + 1):
                    self.widths[cid] = v
                i += 3
            else:
                break

    def advance(self, data: bytes, size: float, tc: float, tw: float, th: float) -> float:
        """Horizontal displacement (text space) of showing ``data`` with the given text state."""
        total = 0.0
        if self.two_byte:
            for i in range(0, len(data) - 1, 2):
                code = (data[i] << 8) | data[i + 1]
                total += self.widths.get(code, self.default) / 1000 * size + tc
            return total * th
        for code in data:
            if code in self.widths:
                w = self.widths[code] * self.scale
            elif self.base14:
                w = pymupdf.get_text_length(chr(code), fontname=self.base14, fontsize=1000)
            else:
                w = self.default * self.scale
            total += w / 1000 * size + tc + (tw if code == 32 else 0.0)
        return total * th


class _TextState:
    """Text state operators that decide how far a text-showing operator moves the text position."""

    __slots__ = ("font", "size", "tc", "tw", "th")

    def __init__(self) -> None:
        self.font: Any = None
        self.size = 0.0
        self.tc = 0.0
        self.tw = 0.0
        self.th = 1.0

    def copy(self) -> _TextState:
        c = _TextState()
        c.font, c.size, c.tc, c.tw, c.th = self.font, self.size, self.tc, self.tw, self.th
        return c


class _OCResolver:
    """Evaluates OCG/OCMD visibility for one state map and flattens optional content away."""

    def __init__(self, pdf: pikepdf.Pdf, states: dict[tuple[int, int], bool]) -> None:
        self.pdf = pdf
        self.states = states
        self.seen: set[tuple[int, int]] = set()
        self.hidden_sections = 0
        self.removed_annots = 0
        self.failures = 0
        self._metrics: dict[Any, _FontMetrics] = {}

    def _font_metrics(self, font: Any) -> _FontMetrics:
        try:
            key: Any = font.objgen if font.is_indirect else id(font)
        except Exception:  # noqa: BLE001
            key = id(font)
        m = self._metrics.get(key)
        if m is None:
            m = self._metrics[key] = _FontMetrics(font)
        return m

    def _skip_text(self, op: str, operands: list, ts: _TextState, fonts: Any) -> list:
        """Replace a hidden text-showing operator by one that only moves the text position.

        Dropping the glyphs alone would leave the text matrix where the hidden string started, so
        visible text later in the same BT block (relying on the implicit advance) would shift left.
        The displacement is re-applied as a glyph-free ``[n] TJ``.
        """
        out: list = []
        if op == "'":
            out.append(_ins("T*"))
        elif op == '"':
            if len(operands) >= 2:
                ts.tw, ts.tc = _num(operands[0]), _num(operands[1])
                out += [_ins("Tw", operands[0]), _ins("Tc", operands[1])]
            out.append(_ins("T*"))
        font = fonts.get(ts.font) if isinstance(fonts, Dictionary) and ts.font is not None else None
        metrics = self._font_metrics(font) if isinstance(font, Dictionary) else None
        if metrics is None or metrics.vertical or ts.size == 0 or ts.th == 0:
            return out
        shown = operands[-1] if operands else None
        adv = 0.0
        if op == "TJ" and isinstance(shown, Array):
            for item in shown:
                if isinstance(item, pikepdf.String):
                    adv += metrics.advance(bytes(item), ts.size, ts.tc, ts.tw, ts.th)
                else:
                    adv -= _num(item) / 1000 * ts.size * ts.th
        elif isinstance(shown, pikepdf.String):
            adv = metrics.advance(bytes(shown), ts.size, ts.tc, ts.tw, ts.th)
        if abs(adv) > 1e-6:
            # TJ numbers move by -n/1000 * Tfs * Th and are not affected by Tc / Tw.
            out.append(_ins("TJ", Array([-adv * 1000 / (ts.size * ts.th)])))
        return out

    def _state(self, g: Any) -> bool:
        try:
            return self.states.get(g.objgen, True)
        except Exception:  # noqa: BLE001 - direct object: not a real OCG
            return True

    def _ve(self, expr: Any, depth: int = 0) -> bool:
        if depth > 20:
            return True
        if isinstance(expr, Dictionary):
            return self._state(expr)
        if isinstance(expr, Array) and len(expr):
            op = str(expr[0])
            args = [self._ve(x, depth + 1) for x in list(expr)[1:]]
            if op == "/Not":
                return not args[0] if args else True
            if op == "/And":
                return all(args)
            if op == "/Or":
                return any(args)
        return True

    def visible(self, oc: Any) -> bool:
        if oc is None or not isinstance(oc, Dictionary):
            return True
        if oc.get("/Type") == Name.OCMD:
            ve = oc.get("/VE")
            if ve is not None:
                return self._ve(ve)
            ocgs = oc.get("/OCGs")
            if ocgs is None:
                return True
            members = [ocgs] if isinstance(ocgs, Dictionary) else [g for g in ocgs if isinstance(g, Dictionary)]
            if not members:
                return True
            st = [self._state(g) for g in members]
            policy = str(oc.get("/P", Name.AnyOn))
            if policy == "/AllOn":
                return all(st)
            if policy == "/AnyOff":
                return not all(st)
            if policy == "/AllOff":
                return not any(st)
            return any(st)
        return self._state(oc)

    def _filter(self, instructions: list, resources: Any) -> list:
        props = resources.get("/Properties") if isinstance(resources, Dictionary) else None
        xobjects = resources.get("/XObject") if isinstance(resources, Dictionary) else None
        fonts = resources.get("/Font") if isinstance(resources, Dictionary) else None
        out: list = []
        stack: list[str] = []
        hidden = 0
        ts = _TextState()
        saved: list[_TextState] = []
        for ins in instructions:
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                if not hidden:
                    out.append(ins)
                continue
            op = str(ins.operator)
            # Track the text state (part of the graphics state) in visible and hidden content alike.
            if op == "q":
                saved.append(ts.copy())
            elif op == "Q":
                ts = saved.pop() if saved else _TextState()
            elif op == "Tf" and len(ins.operands) >= 2:
                ts.font, ts.size = ins.operands[0], _num(ins.operands[1])
            elif op == "Tc" and ins.operands:
                ts.tc = _num(ins.operands[0])
            elif op == "Tw" and ins.operands:
                ts.tw = _num(ins.operands[0])
            elif op == "Tz" and ins.operands:
                ts.th = _num(ins.operands[0], 100.0) / 100
            elif op == '"' and len(ins.operands) >= 2 and not hidden:
                ts.tw, ts.tc = _num(ins.operands[0]), _num(ins.operands[1])
            if op in ("BDC", "BMC"):
                kind = "keep"
                if op == "BDC" and len(ins.operands) >= 2 and ins.operands[0] == Name.OC:
                    ref = ins.operands[1]
                    oc = props.get(ref) if isinstance(ref, Name) and isinstance(props, Dictionary) else ref
                    kind = "unwrap" if self.visible(oc) else "hide"
                stack.append(kind)
                if kind == "hide":
                    hidden += 1
                    self.hidden_sections += 1
                elif kind == "keep":
                    out.append(ins)
                continue
            if op == "EMC":
                kind = stack.pop() if stack else "keep"
                if kind == "hide":
                    hidden -= 1
                elif kind == "keep":
                    out.append(ins)
                continue
            if hidden:
                # Hidden content is not painted, but graphics state changes still apply.
                if op in _PAINT_PATH:
                    out.append(_ins("n"))
                elif op in ("Tj", "TJ", "'", '"'):
                    out += self._skip_text(op, list(ins.operands), ts, fonts)
                elif op not in _DROP_WHEN_HIDDEN:
                    out.append(ins)
                continue
            if op == "Do" and ins.operands and isinstance(xobjects, Dictionary):
                xo = xobjects.get(ins.operands[0])
                if isinstance(xo, pikepdf.Stream) and not self.visible(xo.get("/OC")):
                    self.hidden_sections += 1
                    continue
            out.append(ins)
        return out

    def _stream(self, holder: Any, resources: Any) -> None:
        try:
            instructions = pikepdf.parse_content_stream(holder)
            new = self._filter(instructions, resources)
            data = pikepdf.unparse_content_stream(new)
        except Exception:  # noqa: BLE001 - leave an unparsable stream untouched
            self.failures += 1
            return
        if isinstance(holder, pikepdf.Page):
            holder.obj.Contents = self.pdf.make_stream(data)
        else:
            holder.write(data)

    def _resources(self, resources: Any) -> None:
        if not isinstance(resources, Dictionary):
            return
        xobjects = resources.get("/XObject")
        if not isinstance(xobjects, Dictionary):
            return
        for _name, xo in list(xobjects.items()):
            if not isinstance(xo, pikepdf.Stream):
                continue
            if xo.get("/Subtype") == Name.Form:
                self._form(xo, resources)
            elif "/OC" in xo and self.visible(xo.get("/OC")):
                del xo["/OC"]

    def _form(self, xo: pikepdf.Stream, parent_res: Any) -> None:
        key = xo.objgen
        if key in self.seen:
            return
        self.seen.add(key)
        res = xo.get("/Resources")
        res = res if isinstance(res, Dictionary) else parent_res
        self._stream(xo, res)
        if "/OC" in xo and self.visible(xo.get("/OC")):
            del xo["/OC"]
        self._resources(res)

    def _annots(self, page: pikepdf.Page) -> None:
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            return
        dropped: set[tuple[int, int]] = set()
        keep = []
        for a in annots:
            if not isinstance(a, Dictionary):
                continue
            oc = a.get("/OC")
            if oc is not None and not self.visible(oc):
                try:
                    dropped.add(a.objgen)
                except Exception:  # noqa: BLE001
                    pass
                self.removed_annots += 1
                continue
            keep.append(a)
        final = Array()
        for a in keep:
            parent = a.get("/Parent")
            if a.get("/Subtype") == Name.Popup and parent is not None and getattr(parent, "objgen", None) in dropped:
                continue
            if "/OC" in a:
                del a["/OC"]
            ap = a.get("/AP")
            if isinstance(ap, Dictionary):
                for k in ("/N", "/R", "/D"):
                    v = ap.get(k)
                    if isinstance(v, pikepdf.Stream):
                        self._form(v, None)
                    elif isinstance(v, Dictionary):
                        for _s, st in v.items():
                            if isinstance(st, pikepdf.Stream):
                                self._form(st, None)
            final.append(a)
        page.obj.Annots = final

    def run(self) -> None:
        for page in self.pdf.pages:
            res = page.obj.get("/Resources")
            if not isinstance(res, Dictionary):
                try:
                    res = page.resources
                except Exception:  # noqa: BLE001
                    res = None
            self._stream(page, res)
            self._resources(res)
            self._annots(page)
        if "/OCProperties" in self.pdf.Root:
            del self.pdf.Root["/OCProperties"]


def oc_states(
    pdf: pikepdf.Pdf, mode: str, overrides: dict[str, bool] | None = None
) -> dict[tuple[int, int], bool] | None:
    """Visibility of every OCG for ``mode``: ``current`` (default view config), ``print-visibility``
    (view config overridden by each group's ``/Usage /Print /PrintState``) or ``all``.

    ``overrides`` (OCG object number -> on) are the viewer's session-only eye toggles: with mode
    ``current`` they make the print match what is on screen ("Print layers as shown")."""
    ocp = pdf.Root.get("/OCProperties")
    if not isinstance(ocp, Dictionary):
        return None
    ocgs = [g for g in (ocp.get("/OCGs") or []) if isinstance(g, Dictionary)]
    d = ocp.get("/D")
    d = d if isinstance(d, Dictionary) else Dictionary()
    base = d.get("/BaseState", Name.ON) != Name.OFF
    states: dict[tuple[int, int], bool] = {}
    for g in ocgs:
        states[g.objgen] = base
    for g in d.get("/ON") or []:
        if isinstance(g, Dictionary):
            states[g.objgen] = True
    for g in d.get("/OFF") or []:
        if isinstance(g, Dictionary):
            states[g.objgen] = False
    if mode == "all":
        return {k: True for k in states}
    if mode == "current" and overrides:
        by_num = {k[0]: k for k in states}
        for key, on in overrides.items():
            num = int(key) if str(key).isdigit() else None
            if num is not None and num in by_num:
                states[by_num[num]] = bool(on)
    if mode == "print-visibility":
        for g in ocgs:
            usage = g.get("/Usage")
            pr = usage.get("/Print") if isinstance(usage, Dictionary) else None
            ps = pr.get("/PrintState") if isinstance(pr, Dictionary) else None
            if ps is not None:
                states[g.objgen] = ps == Name.ON
    return states


def _resolve_layers(
    file_id: str, password: str | None, mode: str, overrides: dict[str, bool] | None = None
) -> tuple[bytes | None, dict[str, Any]]:
    """Flatten optional content for ``mode``; returns (new PDF bytes or None when there are no layers, info)."""
    path = require_pdf(file_id).fs_path
    try:
        pdf = pikepdf.open(path, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"Could not read the PDF structure: {e}") from e
    with pdf:
        states = oc_states(pdf, mode, overrides)
        if states is None:
            return None, {"layers": 0}
        resolver = _OCResolver(pdf, states)
        resolver.run()
        buf = io.BytesIO()
        pdf.save(buf)
    info = {
        "layers": len(states),
        "hidden_layers": sum(1 for v in states.values() if not v),
        "hidden_sections_removed": resolver.hidden_sections,
        "hidden_annotations_removed": resolver.removed_annots,
        "unparsed_streams": resolver.failures,
    }
    return buf.getvalue(), info


# ---- comments --------------------------------------------------------------------------------------

_SKIP_ANNOTS = {pymupdf.PDF_ANNOT_POPUP, pymupdf.PDF_ANNOT_LINK, pymupdf.PDF_ANNOT_WIDGET}
_TEXT_MARKUP = {
    pymupdf.PDF_ANNOT_HIGHLIGHT,
    pymupdf.PDF_ANNOT_UNDERLINE,
    pymupdf.PDF_ANNOT_STRIKE_OUT,
    pymupdf.PDF_ANNOT_SQUIGGLY,
}


def _pdf_date(s: str | None) -> str:
    m = re.match(r"D?:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?", s or "")
    if not m or not m.group(1):
        return ""
    y, mo, d, h, mi = (m.group(i) for i in range(1, 6))
    out = f"{y}-{mo or '01'}-{d or '01'}"
    if h:
        out += f" {h}:{mi or '00'}"
    return out


def collect_comments(doc: pymupdf.Document, pages: list[int] | None = None) -> list[dict[str, Any]]:
    """Every comment (markup annotation) on ``pages`` in reading order, numbered from 1.

    ``rect`` is in the displayed (rotated) page space so markers line up with what users see.
    """
    rows: list[dict[str, Any]] = []
    by_xref: dict[int, int] = {}
    for pno in pages if pages is not None else range(doc.page_count):
        page = doc[pno]
        annots = [a for a in page.annots() if a.type[0] not in _SKIP_ANNOTS]
        for a in annots:
            info = a.info
            r = a.rect * page.rotation_matrix
            marked = ""
            if a.type[0] in _TEXT_MARKUP:
                verts = a.vertices or []
                parts = []
                for k in range(0, len(verts) - 3, 4):
                    q = pymupdf.Quad(verts[k : k + 4]).rect
                    parts.append(page.get_textbox(q).strip())
                marked = " ".join(p for p in parts if p)
            row = {
                "n": len(rows) + 1,
                "page": pno + 1,
                "type": a.type[1],
                "author": info.get("title") or "",
                "subject": info.get("subject") or "",
                "date": _pdf_date(info.get("modDate") or info.get("creationDate")),
                "contents": (info.get("content") or "").strip(),
                "marked_text": marked,
                "reply_to": None,
                "rect": [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)],
                "_xref": a.xref,
                "_irt": a.irt_xref,
            }
            by_xref[a.xref] = row["n"]
            rows.append(row)
    for row in rows:
        irt = row.pop("_irt")
        if irt and irt > 0:
            row["reply_to"] = by_xref.get(irt)
    return rows


def _public(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in r.items() if not k.startswith("_") and k != "rect"} for r in rows]


def _entry_header(c: dict[str, Any], with_page: bool) -> str:
    bits = [f"{c['n']}."]
    if with_page:
        bits.append(f"Page {c['page']}")
    bits.append("Reply" if c.get("reply_to") else c["type"])
    if c["author"]:
        bits.append(c["author"])
    if c["date"]:
        bits.append(c["date"])
    head = bits[0] + " " + " - ".join(bits[1:])
    if c.get("reply_to"):
        head += f" (re #{c['reply_to']})"
    return head


class _Column:
    """Writes comment entries top-to-bottom into a column, continuing onto new pages on overflow."""

    def __init__(
        self,
        doc: pymupdf.Document,
        page: pymupdf.Page,
        rect: pymupdf.Rect,
        size: float,
        cont_title: str,
        cont_rect: pymupdf.Rect | None = None,
        unicode_text: _UnicodeText | None = None,
    ) -> None:
        self.ut = unicode_text or _UnicodeText()
        self.doc = doc
        self.page = page
        self.rect = rect
        self.size = size
        self.cont_title = cont_title
        self.cont_rect = cont_rect or rect
        self.y = rect.y0
        self.pages_added = 0
        self.first_page = page

    def _new_page(self) -> None:
        w, h = self.page.rect.width, self.page.rect.height
        self.page = self.doc.new_page(width=w, height=h)
        self.pages_added += 1
        self.rect = self.cont_rect
        self.y = self.rect.y0
        self.title(self.cont_title)

    def title(self, text: str) -> None:
        size = self.size + 3
        self.ut.label(self.page, (self.rect.x0, self.y + size), text, size, "hebo")
        self.y += size * 1.8

    def _paragraph(self, text: str, font: str, color: tuple) -> None:
        """A non-Latin paragraph: laid out as one block, moved to the next page when it does not fit."""
        lead = self.size * 1.25
        for attempt in range(3):
            if attempt == 1:
                self._new_page()
            rect = pymupdf.Rect(self.rect.x0, self.y, self.rect.x1, self.rect.y1)
            used = self.ut.write(self.page, rect, text, self.size, font, color, shrink=attempt == 2)
            if used is not None:
                self.y += max(used, lead)
                return

    def entry(self, c: dict[str, Any], with_page: bool) -> tuple[pymupdf.Page, float]:
        """Write one comment; returns (page, y of its first baseline) for connector lines."""
        s = self.size
        lead = s * 1.25
        w = self.rect.width
        parts: list[tuple[str, str, tuple]] = [(_entry_header(c, with_page), "hebo", (0, 0, 0))]
        if c["subject"] and c["subject"] != c["type"]:
            parts.append((c["subject"], "helv", GRAY))
        if c["contents"]:
            parts.append((c["contents"], "helv", (0, 0, 0)))
        if c["marked_text"]:
            parts.append((f'"{c["marked_text"]}"', "heit", GRAY))
        if self.y + lead * min(3, 1 + len(parts)) > self.rect.y1:
            self._new_page()  # keep the header with at least the start of the comment
        first_page, first_y = self.page, self.y + s
        for text, font, color in parts:
            if needs_unicode(text):
                self._paragraph(text, font, color)
                continue
            for ln in _wrap(text, w, s, font):
                if self.y + lead > self.rect.y1:
                    self._new_page()
                self.page.insert_text((self.rect.x0, self.y + s), ln, fontsize=s, fontname=font, color=color)
                self.y += lead
        self.y += lead * 0.6
        return first_page, first_y


def _append_summary(
    doc: pymupdf.Document,
    comments: list[dict[str, Any]],
    size: tuple[float, float],
    font_size: float,
    unicode_text: _UnicodeText,
) -> int:
    """Append comment summary pages (page, author, type, date, contents) to ``doc``; returns pages added."""
    w, h = size
    margin = 36.0
    page = doc.new_page(width=w, height=h)
    rect = pymupdf.Rect(margin, margin, w - margin, h - margin)
    col = _Column(doc, page, rect, font_size, "Comment summary (continued)", unicode_text=unicode_text)
    col.title(f"Comment summary - {len(comments)} comment{'s' if len(comments) != 1 else ''}")
    if not comments:
        page.insert_text((margin, col.y + font_size), "This document has no comments.", fontsize=font_size)
    for c in comments:
        col.entry(c, with_page=True)
    return 1 + col.pages_added


_MARKUP_TYPES = {
    pymupdf.PDF_ANNOT_TEXT,
    pymupdf.PDF_ANNOT_FREE_TEXT,
    pymupdf.PDF_ANNOT_LINE,
    pymupdf.PDF_ANNOT_SQUARE,
    pymupdf.PDF_ANNOT_CIRCLE,
    pymupdf.PDF_ANNOT_POLYGON,
    pymupdf.PDF_ANNOT_POLY_LINE,
    pymupdf.PDF_ANNOT_HIGHLIGHT,
    pymupdf.PDF_ANNOT_UNDERLINE,
    pymupdf.PDF_ANNOT_SQUIGGLY,
    pymupdf.PDF_ANNOT_STRIKE_OUT,
    pymupdf.PDF_ANNOT_STAMP,
    pymupdf.PDF_ANNOT_CARET,
    pymupdf.PDF_ANNOT_INK,
    pymupdf.PDF_ANNOT_FILE_ATTACHMENT,
    pymupdf.PDF_ANNOT_SOUND,
    pymupdf.PDF_ANNOT_REDACT,
}


def _filter_annotations(doc: pymupdf.Document, mode: str, form_fields: str) -> dict[str, int]:
    """Delete annotations that must not print for ``mode``, then bake the rest into page content.

    Modes follow Acrobat's "Comments & Forms" print setting: ``document`` prints page content and
    form fields only, ``document-and-stamps`` adds stamps, ``document-and-markups`` adds every visible
    comment, ``none`` prints bare page content.
    """
    counts = {"baked": 0, "removed": 0}
    for page in doc:
        for xref, atype, *_ in page.annot_xrefs():
            if atype == pymupdf.PDF_ANNOT_LINK:
                continue
            if atype == pymupdf.PDF_ANNOT_WIDGET:
                f = doc.xref_get_key(xref, "F")
                flags = int(f[1]) if f[0] == "int" else 0
                drop = form_fields == "none" or bool(
                    flags & (pymupdf.PDF_ANNOT_IS_HIDDEN | pymupdf.PDF_ANNOT_IS_NO_VIEW)
                )
                if drop:
                    page.delete_widget(page.load_widget(xref))
                    counts["removed"] += 1
                else:
                    counts["baked"] += 1
                continue
            if atype == pymupdf.PDF_ANNOT_POPUP:
                continue
            a = page.load_annot(xref)
            if a is None:
                continue
            flags = a.flags
            hidden = bool(flags & (pymupdf.PDF_ANNOT_IS_HIDDEN | pymupdf.PDF_ANNOT_IS_NO_VIEW))
            printable = bool(flags & pymupdf.PDF_ANNOT_IS_PRINT)
            if mode == "none":
                drop = True
            elif atype not in _MARKUP_TYPES:
                # Watermarks, printer's marks, trap networks, media: page furniture, not comments.
                # Like Acrobat, they print in every "document" mode when they carry the Print flag.
                drop = hidden or not printable
            elif mode == "document":
                drop = True  # Acrobat "Document": page content and form fields, no comments
            elif mode == "document-and-stamps":
                drop = hidden or atype != pymupdf.PDF_ANNOT_STAMP
            else:  # document-and-markups: every visible comment prints, Print flag or not
                drop = hidden
            if drop:
                page.delete_annot(a)
                counts["removed"] += 1
            else:
                counts["baked"] += 1
        # Popups never print; remove the ones that are left.
        for xref, atype, *_ in page.annot_xrefs():
            if atype == pymupdf.PDF_ANNOT_POPUP:
                doc.xref_set_key(xref, "Open", "false")
    doc.bake(annots=True, widgets=form_fields != "none")
    return counts


def _grayscale(doc: pymupdf.Document, warnings: list[str]) -> str:
    try:
        for page in doc:
            page.recolor(components=1)
        return "recolor"
    except Exception as e:  # noqa: BLE001
        warnings.append(f"Vector grayscale conversion failed ({e}); pages were rasterised to grayscale at 200 dpi.")
        _rasterize(doc, 200, gray=True)
        return "raster"


def capped_dpi(rect: pymupdf.Rect, dpi: float) -> int:
    """``dpi``, lowered so a render of ``rect`` stays within MAX_PIXELS (huge pages would exhaust memory)."""
    px = (rect.width * dpi / 72) * (rect.height * dpi / 72)
    if px > MAX_PIXELS:
        dpi *= math.sqrt(MAX_PIXELS / px)
    return max(1, int(dpi))


def _rasterize(doc: pymupdf.Document, dpi: int, gray: bool) -> int:
    """Acrobat's "Print as image": replace every page by a bitmap of itself (in place).

    Returns the lowest resolution actually used (oversized pages are rendered below ``dpi``).
    """
    cs = pymupdf.csGRAY if gray else pymupdf.csRGB
    lowest = dpi
    for i in range(doc.page_count):
        page = doc[i]
        use = capped_dpi(page.rect, dpi)
        lowest = min(lowest, use)
        pix = page.get_pixmap(dpi=use, colorspace=cs, alpha=False, annots=True)
        r = page.rect
        doc.delete_page(i)
        new = doc.new_page(pno=i, width=r.width, height=r.height)
        new.insert_image(new.rect, pixmap=pix)
        pix = None
    return lowest


def _unrotate(doc: pymupdf.Document) -> None:
    """Bake each page's /Rotate into its content (and annotations).

    ``show_pdf_page`` places a page's *unrotated* content, so rotated pages are normalised first and
    everything downstream sees the page exactly as it is displayed.
    """
    for page in doc:
        if page.rotation:
            page.remove_rotation()


def _working_copy(
    file_id: str,
    password: str | None,
    idx: list[int],
    layers: str,
    comments: str,
    form_fields: str,
    layer_states: dict[str, bool] | None = None,
) -> tuple[pymupdf.Document, list[dict[str, Any]], dict[str, Any]]:
    """Open the source, flatten layers, keep only ``idx`` and bake printable annotations.

    Returns (work document whose page i is source page idx[i], comments collected *before* any
    annotation was removed (renumbered for the selected pages), info).
    """
    flat, layer_info = _resolve_layers(file_id, password, layers, layer_states)
    if flat is None:
        doc = open_pdf(file_id, password)
    else:
        doc = pymupdf.open("pdf", flat)
    if idx != list(range(doc.page_count)):
        doc.select(idx)
    _unrotate(doc)
    rows = collect_comments(doc)
    for r in rows:
        r["page"] = idx[r["page"] - 1] + 1
    counts = _filter_annotations(doc, comments, form_fields)
    return doc, rows, {"layers": layer_info, "annotations": counts}


# ---- prepare -------------------------------------------------------------------------------------


_NUP_GRID: dict[int, tuple[int, int]] = {2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3), 16: (4, 4)}


class PrepareRequest(_Base):
    pages: str = Field(default="all", description="Page spec, odd/even, or bookmarks:<title regex>")
    paper: PaperName = "A4"
    w_mm: float | None = Field(default=None, gt=10, le=5000)
    h_mm: float | None = Field(default=None, gt=10, le=5000)
    orientation: Literal["auto", "portrait", "landscape"] = "auto"
    scaling: Literal["fit", "actual", "shrink-oversized", "custom"] = "fit"
    percent: float = Field(default=100.0, ge=1, le=1000)
    margin_mm: float = Field(default=0.0, ge=0, le=100)
    center: bool = True
    auto_rotate: bool = True
    duplex: Literal["none", "long-edge", "short-edge", "manual-front", "manual-back"] = "none"
    manual_flip: Literal["long-edge", "short-edge"] = "long-edge"
    manual_reverse_back: bool = True
    copies_collated: int = Field(default=1, ge=1, le=100)
    reverse_order: bool = False
    print_comments: Literal["none", "document", "document-and-stamps", "document-and-markups", "summary"] = (
        "document-and-markups"
    )
    layers: Literal["print-visibility", "current", "all"] = "print-visibility"
    grayscale: bool = False
    print_as_image_dpi: int | None = Field(default=None, ge=36, le=600)
    include_form_fields: Literal["as-displayed", "none"] = "as-displayed"
    crop_marks: bool = False
    paper_tray_note: str | None = Field(default=None, max_length=200)
    summary_font_size: float = Field(default=9.0, ge=5, le=16)
    # "Print layers as shown": OCG object number -> on, applied over the default view (layers="current")
    layer_states: dict[str, bool] | None = Field(default=None, max_length=5000)
    pages_per_sheet: int = Field(default=1, description="1, 2, 4, 6, 9 or 16")
    nup_order: Literal["horizontal", "horizontal-reversed", "vertical", "vertical-reversed"] = "horizontal"
    nup_borders: bool = False
    nup_gap_mm: float = Field(default=4.0, ge=0, le=50)

    @field_validator("pages_per_sheet")
    @classmethod
    def _check_per_sheet(cls, v: int) -> int:
        if v != 1 and v not in _NUP_GRID:
            raise ValueError("pages_per_sheet must be 1, 2, 4, 6, 9 or 16")
        return v



def _nup_layout(
    first: pymupdf.Rect, paper: tuple[float, float], req: PrepareRequest
) -> tuple[tuple[float, float], list[pymupdf.Rect]]:
    """(sheet size, cell rects in reading order) for ``req.pages_per_sheet`` pages per sheet.

    Same grids as the organize n-up tool (2 = 2x1, 6 = 3x2 ...). Portrait pages put the long side of
    the grid along the long side of the paper; landscape pages swap the grid so cells stay close to
    the page shape. ``nup_order`` follows Acrobat: horizontal (rows, left to right), horizontal
    reversed (rows, right to left), vertical (columns, top to bottom, left to right) and vertical
    reversed (columns, right to left).
    """
    cols, rows = _NUP_GRID[req.pages_per_sheet]
    if first.width > first.height and cols != rows:
        cols, rows = rows, cols
    pw, ph = paper
    if req.orientation == "auto":
        land = cols > rows if cols != rows else first.width > first.height
    else:
        land = req.orientation == "landscape"
    sw, sh = (max(pw, ph), min(pw, ph)) if land else (min(pw, ph), max(pw, ph))
    margin = req.margin_mm * MM
    if req.crop_marks:
        margin = max(margin, 10 * MM)
    gap = req.nup_gap_mm * MM
    cw = max((sw - 2 * margin - gap * (cols - 1)) / cols, 1.0)
    ch = max((sh - 2 * margin - gap * (rows - 1)) / rows, 1.0)
    grid = [[pymupdf.Rect(margin + c * (cw + gap), margin + r * (ch + gap),
                          margin + c * (cw + gap) + cw, margin + r * (ch + gap) + ch)
             for c in range(cols)] for r in range(rows)]
    order = req.nup_order
    cells: list[pymupdf.Rect] = []
    if order.startswith("horizontal"):
        for r in range(rows):
            line = grid[r] if order == "horizontal" else list(reversed(grid[r]))
            cells.extend(line)
    else:
        col_idx = range(cols) if order == "vertical" else range(cols - 1, -1, -1)
        for c in col_idx:
            cells.extend(grid[r][c] for r in range(rows))
    return (sw, sh), cells


def _fit_in_cell(src: pymupdf.Rect, cell: pymupdf.Rect, req: PrepareRequest) -> tuple[pymupdf.Rect, int, float]:
    """(target rect, rotation, scale) of one page inside an n-up cell, honouring the scaling choice."""
    rotate = 0
    if req.auto_rotate and (src.width > src.height) != (cell.width > cell.height) and abs(src.width - src.height) > 0.5:
        rotate = 90
    w, h = (src.height, src.width) if rotate else (src.width, src.height)
    fit = min(cell.width / w, cell.height / h)
    scale = {"fit": fit, "actual": 1.0, "shrink-oversized": min(1.0, fit), "custom": req.percent / 100.0}[req.scaling]
    tw, th = w * scale, h * scale
    x0 = cell.x0 + (cell.width - tw) / 2 if req.center else cell.x0
    y0 = cell.y0 + (cell.height - th) / 2 if req.center else cell.y0
    return pymupdf.Rect(x0, y0, x0 + tw, y0 + th), rotate, scale


def _placement(
    src: pymupdf.Rect,
    paper: tuple[float, float],
    req: PrepareRequest,
) -> tuple[tuple[float, float], pymupdf.Rect, int, float]:
    """(sheet size, target rect, rotation, scale) for one source page."""
    pw, ph = paper
    src_land = src.width > src.height
    if req.orientation == "auto":
        sheet_land = src_land
    else:
        sheet_land = req.orientation == "landscape"
    sw, sh = (ph, pw) if sheet_land else (pw, ph)
    rotate = 0
    if req.auto_rotate and req.orientation != "auto" and src_land != sheet_land and abs(src.width - src.height) > 0.5:
        rotate = 90
    cw, ch = (src.height, src.width) if rotate else (src.width, src.height)
    margin = req.margin_mm * MM
    if req.crop_marks:
        margin = max(margin, 10 * MM)
    aw, ah = max(sw - 2 * margin, 1.0), max(sh - 2 * margin, 1.0)
    fit = min(aw / cw, ah / ch)
    scale = {
        "fit": fit,
        "actual": 1.0,
        "shrink-oversized": min(1.0, fit),
        "custom": req.percent / 100.0,
    }[req.scaling]
    tw, th = cw * scale, ch * scale
    if req.center:
        x0, y0 = (sw - tw) / 2, (sh - th) / 2
    else:
        x0, y0 = margin, margin
    return (sw, sh), pymupdf.Rect(x0, y0, x0 + tw, y0 + th), rotate, scale


def _sequence(n: int, req: PrepareRequest) -> list[int | None]:
    """Page order for the whole job (``None`` = blank side) including copies and duplex padding."""
    pages: list[int | None] = list(range(n))
    two_sided = req.duplex != "none"
    if two_sided and len(pages) % 2:
        pages.append(None)  # each copy ends on a full sheet so the next copy starts on a fresh one
    if req.reverse_order:
        if two_sided:
            sheets = [pages[i : i + 2] for i in range(0, len(pages), 2)]
            pages = [p for sheet in reversed(sheets) for p in sheet]
        else:
            pages.reverse()
    return pages * req.copies_collated


def _duplex_instructions(req: PrepareRequest, fronts: int) -> str:
    if req.duplex == "none":
        return "Print one-sided (simplex)."
    if req.duplex == "long-edge":
        return "Print two-sided, flip on long edge. The PDF asks the viewer for DuplexFlipLongEdge."
    if req.duplex == "short-edge":
        return "Print two-sided, flip on short edge. The PDF asks the viewer for DuplexFlipShortEdge."
    flip = "short edge" if req.manual_flip == "short-edge" else "long edge"
    if req.duplex == "manual-front":
        return (
            f"Manual duplex, pass 1 of 2: print these {fronts} front sides one-sided at 100 % (no scaling). "
            f"Then take the printed stack, flip it over on the {flip} without reordering, put it back in the "
            "input tray and print the back-sides file (duplex: manual-back) with the same settings."
        )
    order = "in reverse order so the stack can go back in as it came out" if req.manual_reverse_back else "in order"
    rot = " Back sides are rotated 180 degrees for a short-edge flip." if req.manual_flip == "short-edge" else ""
    return (
        f"Manual duplex, pass 2 of 2: reinsert the printed front sides (flipped on the {flip}) and print these "
        f"{fronts} back sides one-sided at 100 %. Pages are {order}; blank backs keep the stack aligned.{rot}"
    )


@router.post("/prepare", response_model=ToolResult)
def prepare(req: PrepareRequest):
    """Build a print-ready PDF: every page is exactly the paper size with the source page placed on it."""
    paper = _paper_pt(req.paper, req.w_mm, req.h_mm)
    probe = open_pdf(req.file_id, req.password)
    try:
        idx = select_pages(probe, req.pages)
    finally:
        probe.close()
    src_name = store.get(req.file_id).name
    warnings: list[str] = []
    work, comments, info = _working_copy(
        req.file_id,
        req.password,
        idx,
        req.layers,
        "document-and-markups" if req.print_comments == "summary" else req.print_comments,
        req.include_form_fields,
        req.layer_states,
    )
    try:
        n_content = work.page_count
        summary_pages = 0
        ut = _UnicodeText()
        if req.print_comments == "summary":
            first = work[0].rect
            summary_pages = _append_summary(work, comments, (first.width, first.height), req.summary_font_size, ut)
        gray_method = None
        if req.grayscale and not req.print_as_image_dpi:
            gray_method = _grayscale(work, warnings)
        if req.print_as_image_dpi:
            used_dpi = _rasterize(work, req.print_as_image_dpi, gray=req.grayscale)
            if used_dpi < req.print_as_image_dpi:
                warnings.append(
                    f"Some pages are too large to rasterise at {req.print_as_image_dpi} dpi; "
                    f"they were rendered at {used_dpi} dpi."
                )
            gray_method = "raster" if req.grayscale else None

        per = req.pages_per_sheet
        # n-up: each "slot" of the job is one sheet face holding up to `per` consecutive pages.
        groups = [list(range(i, min(i + per, work.page_count))) for i in range(0, work.page_count, per)]
        seq = _sequence(len(groups), req)
        # Remember which page shares each sheet so a blank side gets the size of its other side.
        if req.duplex != "none":
            partner = [seq[i ^ 1] if (i ^ 1) < len(seq) else None for i in range(len(seq))]
        else:
            partner = [None] * len(seq)
        pairs = list(zip(seq, partner, strict=True))
        rotate_back = 0
        if req.duplex == "manual-front":
            pairs = pairs[0::2]
        elif req.duplex == "manual-back":
            pairs = pairs[1::2]
            if req.manual_reverse_back:
                pairs.reverse()
            if req.manual_flip == "short-edge":
                rotate_back = 180
        if len(pairs) > MAX_SHEETS:
            raise HTTPException(
                status_code=400, detail=f"The job would produce {len(pairs)} pages (limit {MAX_SHEETS})"
            )

        out = pymupdf.open()
        placements: list[dict[str, Any]] = []
        last_size = paper
        clipped = 0
        nup = _nup_layout(work[0].rect, paper, req) if per > 1 else None
        for k, (g, other) in enumerate(pairs):
            if nup is not None:
                size, cells = nup
                sheet = out.new_page(width=size[0], height=size[1])
                if g is None:
                    placements.append({"output_page": k + 1, "source_page": None})
                    continue
                placed = []
                for cell, p in zip(cells, groups[g], strict=False):
                    target, rot, scale = _fit_in_cell(work[p].rect, cell, req)
                    sheet.show_pdf_page(target, work, p, rotate=(rot + rotate_back) % 360)
                    if target.x0 < -0.5 or target.y0 < -0.5 or target.x1 > size[0] + 0.5 or target.y1 > size[1] + 0.5:
                        clipped += 1
                    if req.nup_borders:
                        sheet.draw_rect(target, color=(0, 0, 0), width=0.5)
                    placed.append(idx[p] + 1 if p < n_content else f"summary {p - n_content + 1}")
                if req.crop_marks:
                    _corner_marks(sheet, pymupdf.Rect(cells[0]) | cells[-1])
                placements.append(
                    {"output_page": k + 1, "source_pages": placed, "pages_per_sheet": per, "rotated": False}
                )
                continue
            p = groups[g][0] if g is not None else None
            if p is None:
                o = groups[other][0] if other is not None else None
                size = _placement(work[o].rect, paper, req)[0] if o is not None else last_size
                out.new_page(width=size[0], height=size[1])
                placements.append({"output_page": k + 1, "source_page": None})
                continue
            src_rect = work[p].rect
            size, target, rot, scale = _placement(src_rect, paper, req)
            last_size = size
            sheet = out.new_page(width=size[0], height=size[1])
            sheet.show_pdf_page(target, work, p, rotate=(rot + rotate_back) % 360)
            if target.x0 < -0.5 or target.y0 < -0.5 or target.x1 > size[0] + 0.5 or target.y1 > size[1] + 0.5:
                clipped += 1
            if req.crop_marks:
                _corner_marks(sheet, target)
            placements.append(
                {
                    "output_page": k + 1,
                    "source_page": idx[p] + 1 if p < n_content else f"summary {p - n_content + 1}",
                    "scale_percent": round(scale * 100, 1),
                    "rotated": bool(rot),
                }
            )
        if clipped:
            warnings.append(f"{clipped} page(s) are larger than the paper at this scale and will be cropped.")
        _set_print_prefs(out, req.duplex)
        ut.finish(out, warnings)
        meta = {
            "title": Path(src_name).stem,
            "creator": "AM PDF Editor",
            "subject": f"Print-ready for {req.paper} ({req.duplex} duplex)",
        }
        if req.paper_tray_note:
            meta["keywords"] = req.paper_tray_note
        out.set_metadata(meta)
        suffix = {"manual-front": "-print-front", "manual-back": "-print-back"}.get(req.duplex, "-print")
        sf = save_doc(out, with_suffix(src_name, suffix))
        n_out = out.page_count
        out.close()
    finally:
        work.close()

    two_sided_auto = req.duplex in ("long-edge", "short-edge")
    sheets = math.ceil(n_out / 2) if two_sided_auto else n_out
    data: dict[str, Any] = {
        "sheets": sheets,
        "output_pages": n_out,
        "source_pages": [i + 1 for i in idx],
        "paper": req.paper,
        "paper_mm": [_fmt_mm(paper[0]), _fmt_mm(paper[1])],
        "scaling": req.scaling,
        "duplex": req.duplex,
        "duplex_instructions": _duplex_instructions(req, n_out),
        "copies": req.copies_collated,
        "comments": len(comments),
        "summary_pages": summary_pages,
        "annotations_baked": info["annotations"]["baked"],
        "annotations_removed": info["annotations"]["removed"],
        "layers": info["layers"],
        "grayscale": gray_method,
        "printed_as_image_dpi": req.print_as_image_dpi,
        "pages_per_sheet": req.pages_per_sheet,
        "percent": req.percent if req.scaling == "custom" else None,
        "placements": placements[:300],
    }
    if req.paper_tray_note:
        data["paper_tray_note"] = req.paper_tray_note
    if info["layers"].get("unparsed_streams"):
        warnings.append("Some content streams could not be parsed; their layers were left as they were.")
    return ToolResult(outputs=[file_out(sf, n_out)], data=data, warnings=warnings)


# ---- poster ----------------------------------------------------------------------------------------


class PosterRequest(_Base):
    pages: str = "all"
    tile_scale: float = Field(default=200.0, ge=10, le=2000, description="Poster size as a percent of the page")
    target_width_mm: float | None = Field(default=None, gt=0, le=20000, description="Overrides tile_scale")
    paper: PaperName = "A4"
    w_mm: float | None = Field(default=None, gt=10, le=5000)
    h_mm: float | None = Field(default=None, gt=10, le=5000)
    orientation: Literal["auto", "portrait", "landscape"] = "auto"
    overlap_mm: float = Field(default=10.0, ge=0, le=100)
    margin_mm: float = Field(default=10.0, ge=0, le=50, description="Unprinted border on each sheet")
    cut_marks: bool = True
    labels: bool = True


def _row_letters(r: int) -> str:
    """Spreadsheet-style row id: 0 -> A, 25 -> Z, 26 -> AA, ... (unique for any row count)."""
    out = ""
    r += 1
    while r:
        r, rem = divmod(r - 1, 26)
        out = chr(65 + rem) + out
    return out


def _tile_counts(W: float, H: float, aw: float, ah: float, ov: float) -> tuple[int, int]:
    tx = 1 if W <= aw + 0.01 else math.ceil((W - ov) / (aw - ov) - 1e-9)
    ty = 1 if H <= ah + 0.01 else math.ceil((H - ov) / (ah - ov) - 1e-9)
    return tx, ty


@router.post("/poster", response_model=ToolResult)
def poster(req: PosterRequest):
    """Enlarge each page and tile it across sheets; neighbouring tiles share ``overlap_mm``."""
    paper = _paper_pt(req.paper, req.w_mm, req.h_mm)
    m = req.margin_mm * MM
    ov = req.overlap_mm * MM
    doc = open_pdf(req.file_id, req.password)
    warnings: list[str] = []
    try:
        idx = select_pages(doc, req.pages)
        _unrotate(doc)  # in memory only; the stored file is untouched
        out = pymupdf.open()
        per_page: list[dict[str, Any]] = []
        for pno in idx:
            page = doc[pno]
            pr = page.rect
            scale = (req.target_width_mm * MM / pr.width) if req.target_width_mm else req.tile_scale / 100.0
            W, H = pr.width * scale, pr.height * scale
            options = []
            for land in (False, True):
                if (req.orientation == "portrait" and land) or (req.orientation == "landscape" and not land):
                    continue
                sw, sh = (paper[1], paper[0]) if land else paper
                aw, ah = sw - 2 * m, sh - 2 * m
                if aw <= ov or ah <= ov:
                    continue
                tx, ty = _tile_counts(W, H, aw, ah, ov)
                options.append((tx * ty, land, sw, sh, aw, ah, tx, ty))
            if not options:
                raise HTTPException(status_code=400, detail="Margins and overlap leave no printable area on the paper")
            options.sort(key=lambda o: (o[0], o[1]))
            _n, land, sw, sh, aw, ah, tx, ty = options[0]
            if len(out) + tx * ty > MAX_SHEETS:
                raise HTTPException(status_code=400, detail=f"The poster would need more than {MAX_SHEETS} sheets")
            step_x, step_y = aw - ov, ah - ov
            for r in range(ty):
                for c in range(tx):
                    x0, y0 = c * step_x, r * step_y
                    x1, y1 = min(x0 + aw, W), min(y0 + ah, H)
                    clip = pymupdf.Rect(pr.x0 + x0 / scale, pr.y0 + y0 / scale, pr.x0 + x1 / scale, pr.y0 + y1 / scale)
                    target = pymupdf.Rect(m, m, m + (x1 - x0), m + (y1 - y0))
                    sheet = _new_sheet(out, sw, sh)
                    sheet.show_pdf_page(target, doc, pno, clip=clip)
                    if req.cut_marks:
                        off, ln = min(2 * MM, m / 4), min(6 * MM, m / 2)
                        if ln > 0.5:
                            _corner_marks(sheet, target, off, ln)
                        shape = sheet.new_shape()
                        # Alignment ticks where the previous tile's edge lands (glue/trim line).
                        if c > 0 and ov > 0:
                            x = target.x0 + ov
                            shape.draw_line((x, target.y0 - off - ln), (x, target.y0 - off))
                            shape.draw_line((x, target.y1 + off), (x, target.y1 + off + ln))
                        if r > 0 and ov > 0:
                            y = target.y0 + ov
                            shape.draw_line((target.x0 - off - ln, y), (target.x0 - off, y))
                            shape.draw_line((target.x1 + off, y), (target.x1 + off + ln, y))
                        shape.finish(color=(0, 0, 0), width=0.3, dashes="[2 1] 0")
                        shape.commit()
                    if req.labels:
                        fs = min(7.0, m * 0.45)
                        if fs >= 3:
                            label = (
                                f"Page {pno + 1} - tile row {r + 1}/{ty}, column {c + 1}/{tx} - "
                                f"poster {_fmt_mm(W)} x {_fmt_mm(H)} mm ({round(scale * 100)} %)"
                            )
                            sheet.insert_text((m + 4 * MM, sh - m / 2 + fs / 3), label, fontsize=fs, color=GRAY)
                            tile_id = f"{_row_letters(r)}{c + 1}"
                            tw_id = pymupdf.get_text_length(tile_id, fontname="hebo", fontsize=fs + 2)
                            sheet.insert_text(
                                (sw - m - max(fs * 3, tw_id), m / 2 + fs / 3),
                                tile_id,
                                fontsize=fs + 2,
                                fontname="hebo",
                            )
            per_page.append(
                {
                    "page": pno + 1,
                    "tiles_x": tx,
                    "tiles_y": ty,
                    "sheets": tx * ty,
                    "orientation": "landscape" if land else "portrait",
                    "scale_percent": round(scale * 100, 1),
                    "poster_mm": [_fmt_mm(W), _fmt_mm(H)],
                }
            )
        if req.labels and m * 0.45 < 3:
            warnings.append("The margin is too small for tile labels; labels were skipped.")
        sf = save_doc(out, with_suffix(store.get(req.file_id).name, "-poster"))
        n = out.page_count
        out.close()
    finally:
        doc.close()
    first = per_page[0]
    data = {
        "tiles_x": first["tiles_x"],
        "tiles_y": first["tiles_y"],
        "sheets": n,
        "paper": req.paper,
        "overlap_mm": req.overlap_mm,
        "pages": per_page,
    }
    return ToolResult(outputs=[file_out(sf, n)], data=data, warnings=warnings)


# ---- print with comments -------------------------------------------------------------------------


class WithCommentsRequest(_Base):
    pages: str = "all"
    layout: Literal["inline-flattened", "sidebar"] = "sidebar"
    font_size: float = Field(default=8.0, ge=5, le=14)
    connector_lines: bool = True
    include_pages_without_comments: bool = True


def _marker(page: pymupdf.Page, center: pymupdf.Point, n: int, size: float) -> None:
    radius = max(size * 0.75, 5.0)
    page.draw_circle(center, radius, color=MARKER, fill=MARKER, width=0.5)
    text = str(n)
    fs = radius * (1.1 if n < 10 else 0.85 if n < 100 else 0.65)
    tw = pymupdf.get_text_length(text, fontname="hebo", fontsize=fs)
    page.insert_text((center.x - tw / 2, center.y + fs * 0.36), text, fontsize=fs, fontname="hebo", color=(1, 1, 1))


def _note_callouts(page: pymupdf.Page, rows: list[dict[str, Any]], size: float, ut: _UnicodeText) -> int:
    """Draw open "pop-up" boxes next to each comment so its note text prints (FreeText is already visible)."""
    drawn = 0
    pr = page.rect
    lead = size * 1.25
    for c in rows:
        if c["type"] == "FreeText" or not c["contents"]:
            continue
        r = pymupdf.Rect(c["rect"])
        width = min(180.0, pr.width * 0.4)
        inner = width - 8
        header = _entry_header(c, with_page=False)
        if needs_unicode(header):
            header_h = min(ut.height(header, inner, size, "hebo"), lead * 3)
        else:
            header = header[:80]
            header_h = lead
        body = c["contents"]
        lines: list[str] = []
        if needs_unicode(body):
            body_h = min(ut.height(body, inner, size), lead * 30)
        else:
            lines = _wrap(body, inner, size)[:30]
            body_h = len(lines) * lead
        height = min(header_h + body_h + 8, pr.height)
        x0 = r.x1 + 4 if r.x1 + 4 + width <= pr.x1 else max(pr.x0, r.x0 - width - 4)
        y0 = min(max(pr.y0, r.y0), pr.y1 - height)
        box = pymupdf.Rect(x0, y0, x0 + width, y0 + height)
        page.draw_rect(box, color=(0.6, 0.5, 0.1), fill=(1, 0.98, 0.8), width=0.5)
        top = box.y0 + 4
        if needs_unicode(header):
            ut.write(
                page, pymupdf.Rect(box.x0 + 4, top, box.x1 - 4, top + header_h + 1), header, size, "hebo", shrink=True
            )
        else:
            page.insert_text((box.x0 + 4, top + size), header, fontsize=size, fontname="hebo")
        top += header_h
        if lines:
            y = top + size
            for ln in lines:
                page.insert_text((box.x0 + 4, y), ln, fontsize=size)
                y += lead
        else:
            ut.write(page, pymupdf.Rect(box.x0 + 4, top, box.x1 - 4, box.y1 - 2), body, size, shrink=True)
        drawn += 1
    return drawn


@router.post("/with-comments", response_model=ToolResult)
def with_comments(req: WithCommentsRequest):
    """Print the document together with its comments (inline, or as a numbered side column)."""
    probe = open_pdf(req.file_id, req.password)
    try:
        idx = select_pages(probe, req.pages)
    finally:
        probe.close()
    src_name = store.get(req.file_id).name
    work, comments, info = _working_copy(
        req.file_id, req.password, idx, "current", "document-and-markups", "as-displayed"
    )
    warnings: list[str] = []
    ut = _UnicodeText()
    try:
        by_page: dict[int, list[dict[str, Any]]] = {}
        for c in comments:
            by_page.setdefault(c["page"], []).append(c)
        if req.layout == "inline-flattened":
            callouts = 0
            keep: list[int] = []
            for i, pno in enumerate(idx):
                rows = by_page.get(pno + 1, [])
                if rows or req.include_pages_without_comments:
                    keep.append(i)
                callouts += _note_callouts(work[i], rows, req.font_size, ut)
            if not keep:
                raise HTTPException(status_code=400, detail="None of the selected pages has comments")
            if keep != list(range(work.page_count)):
                work.select(keep)
            out = work
            extra = {"note_callouts": callouts}
        else:
            out = pymupdf.open()
            pad = 12.0
            connectors = 0
            for i, pno in enumerate(idx):
                rows = by_page.get(pno + 1, [])
                if not rows and not req.include_pages_without_comments:
                    continue
                src = work[i].rect
                W, H = src.width, src.height
                s = 0.70
                tw, th = src.width * s, src.height * s
                target = pymupdf.Rect(pad, (H - th) / 2, pad + tw, (H + th) / 2)
                sheet = _new_sheet(out, W, H)
                sheet.show_pdf_page(target, work, i)
                sheet.draw_rect(target, color=(0.7, 0.7, 0.7), width=0.5)
                col_rect = pymupdf.Rect(target.x1 + pad, pad, W - pad, H - pad)
                cont_rect = pymupdf.Rect(36, 36, W - 36, H - 36)
                col = _Column(
                    out, sheet, col_rect, req.font_size, f"Page {pno + 1} comments (continued)", cont_rect, ut
                )
                col.title(
                    f"Page {pno + 1}" + (f" - {len(rows)} comment{'s' if len(rows) != 1 else ''}" if rows else "")
                )
                for c in rows:
                    r = pymupdf.Rect(c["rect"])
                    mp = pymupdf.Point(target.x0 + r.x0 * s, target.y0 + r.y0 * s)
                    ent_page, ent_y = col.entry(c, with_page=False)
                    if req.connector_lines and ent_page is sheet:
                        sheet.draw_line(mp, (col_rect.x0 - 2, ent_y - req.font_size * 0.35), color=MARKER, width=0.4)
                        connectors += 1
                    _marker(sheet, mp, c["n"], req.font_size)
            if out.page_count == 0:
                out.close()
                raise HTTPException(status_code=400, detail="None of the selected pages has comments")
            extra = {"connector_lines": connectors}
        if not comments:
            warnings.append("The selected pages have no comments; the pages were printed as they are.")
        ut.finish(out, warnings)
        out.set_metadata({"title": Path(src_name).stem + " (with comments)", "creator": "AM PDF Editor"})
        sf = save_doc(out, with_suffix(src_name, "-with-comments"))
        n = out.page_count
        if out is not work:
            out.close()
    finally:
        work.close()
    data = {
        "layout": req.layout,
        "comments": len(comments),
        "output_pages": n,
        "annotations_baked": info["annotations"]["baked"],
        **extra,
        "comment_list": _public(comments)[:500],
    }
    return ToolResult(outputs=[file_out(sf, n)], data=data, warnings=warnings)


# ---- separations -----------------------------------------------------------------------------------

PROCESS = {"C": "Cyan", "M": "Magenta", "Y": "Yellow", "K": "Black"}
_PROCESS_ALIASES = {**{k.lower(): k for k in PROCESS}, **{v.lower(): k for k, v in PROCESS.items()}}


class SeparationsPrintRequest(_Base):
    pages: str = "all"
    plates: list[str] | str = Field(default_factory=lambda: ["C", "M", "Y", "K"])
    dpi: int = Field(default=150, ge=36, le=600)
    registration_marks: bool = True
    labels: bool = True
    include_annotations: bool = True


def _plate_list(plates: list[str] | str) -> list[str]:
    raw = plates.split(",") if isinstance(plates, str) else plates
    out: list[str] = []
    for p in raw:
        p = (p or "").strip()
        if not p:
            continue
        name = _PROCESS_ALIASES.get(p.lower(), p)
        if name not in out:
            out.append(name)
    if not out:
        raise HTTPException(status_code=400, detail="Choose at least one plate (C, M, Y, K or a spot colour name)")
    return out


def _spot_names(path: Path, password: str | None, pno: int) -> list[str]:
    """Spot colourant names used by Separation/DeviceN colour spaces in the page's resources."""
    names: list[str] = []
    try:
        with pikepdf.open(path, password=password or "") as pdf:
            seen: set[tuple[int, int]] = set()

            def from_cs(cs: Any) -> None:
                if isinstance(cs, Array) and len(cs) >= 2:
                    fam = str(cs[0])
                    if fam == "/Separation":
                        names.append(str(cs[1])[1:])
                    elif fam == "/DeviceN" and isinstance(cs[1], Array):
                        names.extend(str(n)[1:] for n in cs[1])

            def walk(res: Any, depth: int = 0) -> None:
                if not isinstance(res, Dictionary) or depth > 8:
                    return
                spaces = res.get("/ColorSpace")
                if isinstance(spaces, Dictionary):
                    for _n, cs in spaces.items():
                        from_cs(cs)
                xo = res.get("/XObject")
                if isinstance(xo, Dictionary):
                    for _n, x in xo.items():
                        if not isinstance(x, pikepdf.Stream):
                            continue
                        try:
                            if x.objgen in seen:
                                continue
                            seen.add(x.objgen)
                        except Exception:  # noqa: BLE001
                            pass
                        from_cs(x.get("/ColorSpace"))
                        walk(x.get("/Resources"), depth + 1)

            walk(pdf.pages[pno].obj.get("/Resources"))
    except Exception:  # noqa: BLE001 - spot detection is advisory
        return []
    skip = {"All", "None", "Cyan", "Magenta", "Yellow", "Black"}
    return [n for n in dict.fromkeys(names) if n not in skip]


def _plates_cmyk(page: pymupdf.Page, dpi: int, annots: bool):
    import numpy as np

    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csCMYK, alpha=False, annots=annots)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    return {k: arr[..., i] for i, k in enumerate(PROCESS)}, pix.width, pix.height


def _plates_ghostscript(gs: str, path: Path, pno: int, dpi: int, password: str | None):
    """Real separations with Ghostscript's tiffsep device: one TIFF per colorant, spots included."""
    import numpy as np
    from PIL import Image

    with tempfile.TemporaryDirectory(prefix="folio-print-sep-") as td:
        out = Path(td) / "sep.tif"
        cmd = [gs, "-dNOPAUSE", "-dBATCH", "-dSAFER", "-dQUIET", "-sDEVICE=tiffsep", f"-r{dpi}"]
        if password:
            cmd.append(f"-sPDFPassword={password}")
        cmd += [f"-dFirstPage={pno + 1}", f"-dLastPage={pno + 1}", "-dMaxSpots=28", f"-sOutputFile={out}", str(path)]
        proc = run(cmd, timeout=300)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip()[-300:] or "Ghostscript failed")
        plates = {}
        for f in sorted(Path(td).glob("sep(*).tif")):
            name = f.stem[len("sep(") : -1]
            with Image.open(f) as im:
                gray = np.asarray(im.convert("L"))
            plates[_PROCESS_ALIASES.get(name.lower(), name)] = (255 - gray).astype(np.uint8)  # 255 = full ink
        if not plates:
            raise RuntimeError("Ghostscript produced no separation files")
        h, w = next(iter(plates.values())).shape
        return plates, w, h


@router.post("/separations", response_model=ToolResult)
def separations_print(req: SeparationsPrintRequest):
    """One grayscale sheet per plate per page; ink is printed black so each sheet looks like its film."""
    import numpy as np

    plates_wanted = _plate_list(req.plates)
    doc = open_pdf(req.file_id, req.password)
    path = store.path(req.file_id)
    warnings: list[str] = []
    gs = ghostscript_bin()
    rows: list[dict[str, Any]] = []
    out = pymupdf.open()
    missing_spots: set[str] = set()
    used_dpis: list[int] = []
    ut = _UnicodeText()
    try:
        idx = select_pages(doc, req.pages)
        if len(idx) * len(plates_wanted) > MAX_SHEETS:
            raise HTTPException(status_code=400, detail=f"Too many sheets requested (limit {MAX_SHEETS})")
        engine = "mupdf"
        for pno in idx:
            page = doc[pno]
            spots = _spot_names(path, req.password, pno)
            wants_spot = [p for p in plates_wanted if p not in PROCESS]
            plates = None
            dpi = capped_dpi(page.rect, req.dpi)
            if dpi < req.dpi:
                warnings.append(f"Page {pno + 1} is too large for {req.dpi} dpi; its plates use {dpi} dpi.")
            used_dpis.append(dpi)
            if wants_spot and gs:
                try:
                    plates, w, h = _plates_ghostscript(gs, path, pno, dpi, req.password)
                    engine = "ghostscript"
                except Exception as e:  # noqa: BLE001 - fall back to the MuPDF render
                    warnings.append(f"Ghostscript separations failed on page {pno + 1} ({e}); using a CMYK simulation.")
            if plates is None:
                plates, w, h = _plates_cmyk(page, dpi, req.include_annotations)
            pr = page.rect
            margin = 15 * MM
            sw, sh = pr.width + 2 * margin, pr.height + 2 * margin
            for name in plates_wanted:
                ink = plates.get(name)
                if ink is None:
                    if name not in PROCESS:
                        missing_spots.add(name)
                    continue
                img = np.ascontiguousarray(255 - ink)
                pix = pymupdf.Pixmap(pymupdf.csGRAY, w, h, img.tobytes(), False)
                sheet = _new_sheet(out, sw, sh)
                area = pymupdf.Rect(margin, margin, margin + pr.width, margin + pr.height)
                sheet.insert_image(area, pixmap=pix)
                coverage = round(float(ink.mean()) / 255 * 100, 2)
                if req.registration_marks:
                    _corner_marks(sheet, area, 3 * MM, 6 * MM)
                    for c in (
                        pymupdf.Point(sw / 2, margin / 2),
                        pymupdf.Point(sw / 2, sh - margin / 2),
                        pymupdf.Point(margin / 2, sh / 2),
                        pymupdf.Point(sw - margin / 2, sh / 2),
                    ):
                        _registration_mark(sheet, c)
                if req.labels:
                    full = PROCESS.get(name, name)
                    ut.label(sheet, (margin + 4 * MM, margin / 2 + 3), f"{full} plate - page {pno + 1}", 8, "hebo")
                    sheet.insert_text(
                        (margin + 4 * MM, sh - margin / 2 + 3),
                        f"{dpi} dpi - coverage {coverage} %",
                        fontsize=6,
                        color=GRAY,
                    )
                rows.append(
                    {
                        "sheet": out.page_count,
                        "page": pno + 1,
                        "plate": PROCESS.get(name, name),
                        "type": "process" if name in PROCESS else "spot",
                        "coverage_percent": coverage,
                    }
                )
            unused = [s for s in spots if s not in plates_wanted]
            if unused and pno == idx[0]:
                warnings.append(f"Page {pno + 1} also uses spot colour(s) not requested: {', '.join(unused)}.")
        if missing_spots:
            if gs:
                warnings.append(f"No ink found for plate(s): {', '.join(sorted(missing_spots))}.")
            else:
                warnings.append(
                    f"Spot plate(s) {', '.join(sorted(missing_spots))} need Ghostscript (set FOLIO_GS_BIN); "
                    "without it spot colours print through their CMYK alternates on the process plates."
                )
        if out.page_count == 0:
            raise HTTPException(
                status_code=501 if missing_spots and not gs else 400,
                detail="No plates could be produced"
                + (
                    "; spot plates require Ghostscript; install it and set FOLIO_GS_BIN"
                    if missing_spots and not gs
                    else ""
                ),
            )
        ut.finish(out, warnings)
        sf = save_doc(out, with_suffix(store.get(req.file_id).name, "-separations"))
        n = out.page_count
    finally:
        out.close()
        doc.close()
    data = {
        "engine": engine,
        "dpi": min(used_dpis, default=req.dpi),
        "sheets": n,
        "plates": [PROCESS.get(p, p) for p in plates_wanted],
        "rows": rows,
    }
    return ToolResult(outputs=[file_out(sf, n)], data=data, warnings=warnings)


# ---- viewer print presets ----------------------------------------------------------------------------

_DUPLEX_NAMES = {
    "simplex": "/Simplex",
    "duplex-flip-long": "/DuplexFlipLongEdge",
    "duplex-flip-short": "/DuplexFlipShortEdge",
}
_BOXES = {"media": "/MediaBox", "crop": "/CropBox", "bleed": "/BleedBox", "trim": "/TrimBox", "art": "/ArtBox"}


class PresetsRequest(_Base):
    print_scaling: Literal["none", "app-default"] | None = None
    duplex: Literal["simplex", "duplex-flip-long", "duplex-flip-short"] | None = None
    pick_tray_by_pdf_size: bool | None = None
    num_copies: int | None = Field(default=None, ge=1, le=99)
    print_page_range: list[list[int]] | str | None = None
    print_clip: Literal["media", "crop", "bleed", "trim", "art"] | None = None
    print_area: Literal["media", "crop", "bleed", "trim", "art"] | None = None
    clear: bool = Field(default=False, description="Remove all print presets before applying the new ones")


def _parse_ranges(value: list[list[int]] | str, page_count: int) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    if isinstance(value, str):
        for part in value.split(","):
            part = part.strip()
            if not part:
                continue
            a, _, b = part.partition("-")
            try:
                start = int(a) if a.strip() else 1
                end = int(b) if b.strip() else (page_count if _ else start)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=f"Bad page range: {part}") from e
            pairs.append((start, end))
    else:
        for pr in value:
            if len(pr) not in (1, 2):
                raise HTTPException(status_code=400, detail="print_page_range entries must be [from, to]")
            pairs.append((pr[0], pr[-1]))
    for a, b in pairs:
        if a < 1 or b < a or b > page_count:
            raise HTTPException(status_code=400, detail=f"Page range {a}-{b} is outside 1-{page_count}")
    return pairs


def _read_prefs(pdf: pikepdf.Pdf) -> dict[str, Any]:
    vp = pdf.Root.get("/ViewerPreferences")
    vp = vp if isinstance(vp, Dictionary) else Dictionary()
    rev_duplex = {v: k for k, v in _DUPLEX_NAMES.items()}
    rev_box = {v: k for k, v in _BOXES.items()}
    rng = vp.get("/PrintPageRange")
    pairs = []
    if isinstance(rng, Array):
        vals = [int(x) for x in rng]
        pairs = [[vals[i], vals[i + 1]] for i in range(0, len(vals) - 1, 2)]
    scaling = vp.get("/PrintScaling")
    other: dict[str, Any] = {}
    for k, v in vp.items():
        if k in (
            "/PrintScaling",
            "/Duplex",
            "/PickTrayByPDFSize",
            "/NumCopies",
            "/PrintPageRange",
            "/PrintClip",
            "/PrintArea",
        ):
            continue
        other[k[1:]] = str(v)[1:] if isinstance(v, Name) else (bool(v) if isinstance(v, bool) else str(v))
    return {
        "print_scaling": None if scaling is None else ("none" if scaling == Name("/None") else "app-default"),
        "duplex": rev_duplex.get(str(vp.get("/Duplex"))) if vp.get("/Duplex") is not None else None,
        "pick_tray_by_pdf_size": bool(vp.get("/PickTrayByPDFSize"))
        if vp.get("/PickTrayByPDFSize") is not None
        else None,
        "num_copies": int(vp.get("/NumCopies")) if vp.get("/NumCopies") is not None else None,
        "print_page_range": pairs or None,
        "print_clip": rev_box.get(str(vp.get("/PrintClip"))) if vp.get("/PrintClip") is not None else None,
        "print_area": rev_box.get(str(vp.get("/PrintArea"))) if vp.get("/PrintArea") is not None else None,
        "other_viewer_preferences": other,
        "page_count": len(pdf.pages),
    }


def _open_pike(file_id: str, password: str | None) -> pikepdf.Pdf:
    path = require_pdf(file_id).fs_path
    try:
        return pikepdf.open(path, password=password or "")
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"Could not read the PDF: {e}") from e


@router.get("/presets/{file_id}")
def read_presets(file_id: str, password: str | None = None):
    """The print-related ``/ViewerPreferences`` of a PDF."""
    with _open_pike(file_id, password) as pdf:
        return _read_prefs(pdf)


@router.post("/presets", response_model=ToolResult)
def write_presets(req: PresetsRequest):
    """Write print presets into ``/Root /ViewerPreferences``; everything else in the file is kept as is."""
    sf_in = store.get(req.file_id)
    warnings: list[str] = []
    with _open_pike(req.file_id, req.password) as pdf:
        vp = pdf.Root.get("/ViewerPreferences")
        if not isinstance(vp, Dictionary):
            vp = Dictionary()
        if req.clear:
            for k in (
                "/PrintScaling",
                "/Duplex",
                "/PickTrayByPDFSize",
                "/NumCopies",
                "/PrintPageRange",
                "/PrintClip",
                "/PrintArea",
            ):
                if k in vp:
                    del vp[k]
        changed = []
        if req.print_scaling is not None:
            vp.PrintScaling = Name("/None") if req.print_scaling == "none" else Name("/AppDefault")
            changed.append("PrintScaling")
        if req.duplex is not None:
            vp.Duplex = Name(_DUPLEX_NAMES[req.duplex])
            changed.append("Duplex")
        if req.pick_tray_by_pdf_size is not None:
            vp.PickTrayByPDFSize = req.pick_tray_by_pdf_size
            changed.append("PickTrayByPDFSize")
        if req.num_copies is not None:
            vp.NumCopies = req.num_copies
            changed.append("NumCopies")
            if req.num_copies > 5:
                warnings.append("Viewers only honour NumCopies values from 2 to 5 for the initial print dialog.")
        if req.print_page_range is not None:
            pairs = _parse_ranges(req.print_page_range, len(pdf.pages)) if req.print_page_range else []
            if pairs:
                vp.PrintPageRange = Array([v for pair in pairs for v in pair])
            elif "/PrintPageRange" in vp:
                del vp["/PrintPageRange"]
            changed.append("PrintPageRange")
        if req.print_clip is not None:
            vp.PrintClip = Name(_BOXES[req.print_clip])
            changed.append("PrintClip")
        if req.print_area is not None:
            vp.PrintArea = Name(_BOXES[req.print_area])
            changed.append("PrintArea")
        if not changed and not req.clear:
            raise HTTPException(status_code=400, detail="Choose at least one print preset to set")
        pdf.Root.ViewerPreferences = vp
        needs_17 = {"PrintPageRange", "NumCopies", "PickTrayByPDFSize"} & set(changed)
        file_id, out_path = store.output_path(with_suffix(sf_in.name, "-print-presets"))
        # encryption=True keeps the original encryption of a protected file.
        pdf.save(out_path, encryption=bool(pdf.is_encrypted), min_version="1.7" if needs_17 else "")
        prefs = _read_prefs(pdf)
        n = len(pdf.pages)
    sf = store.register_output(file_id, out_path, "application/pdf")
    return ToolResult(outputs=[file_out(sf, n)], data={"changed": changed, "presets": prefs}, warnings=warnings)


# ---- page info -----------------------------------------------------------------------------------


def nearest_paper(w_pt: float, h_pt: float, tol_mm: float = 3.0) -> str | None:
    a, b = sorted((w_pt / MM, h_pt / MM))
    for name, (pw, ph) in PAPERS_MM.items():
        if abs(a - pw) <= tol_mm and abs(b - ph) <= tol_mm:
            return name
    return None


@router.get("/info/{file_id}")
def page_info(file_id: str, password: str | None = None):
    """Page sizes and print planning: mixed sizes, suggested paper, orientation, sheet counts."""
    doc = open_pdf(file_id, password)
    try:
        pages = []
        sizes: Counter[tuple[float, float]] = Counter()
        comments = 0
        widgets = 0
        for i, page in enumerate(doc):
            r = page.rect
            w_mm, h_mm = round(r.width / MM, 1), round(r.height / MM, 1)
            sizes[(round(min(w_mm, h_mm)), round(max(w_mm, h_mm)))] += 1
            comments += sum(1 for a in page.annots() if a.type[0] not in _SKIP_ANNOTS)
            widgets += sum(1 for _ in page.widgets())
            pages.append(
                {
                    "page": i + 1,
                    "width_pt": round(r.width, 2),
                    "height_pt": round(r.height, 2),
                    "width_mm": w_mm,
                    "height_mm": h_mm,
                    "width_in": round(r.width / 72, 2),
                    "height_in": round(r.height / 72, 2),
                    "orientation": "landscape"
                    if r.width > r.height
                    else ("square" if r.width == r.height else "portrait"),
                    "rotation": page.rotation,
                    "paper": nearest_paper(r.width, r.height) or "custom",
                }
            )
        n = doc.page_count
        has_layers = bool(doc.get_ocgs())
        toc = len(doc.get_toc())
    finally:
        doc.close()
    (common_w, common_h), _cnt = sizes.most_common(1)[0]
    suggested = nearest_paper(common_w * MM, common_h * MM)
    note = None
    if suggested is None:
        bigger = [k for k, (pw, ph) in PAPERS_MM.items() if pw >= common_w - 1 and ph >= common_h - 1]
        if bigger:
            suggested = min(bigger, key=lambda k: PAPERS_MM[k][0] * PAPERS_MM[k][1])
            note = f"Pages are {common_w} x {common_h} mm; the smallest standard paper that holds them is {suggested}."
        else:
            suggested = "A4"
            note = "Pages are larger than every standard paper; use Fit to paper or Poster printing."
    data = {
        "page_count": n,
        "mixed_sizes": len(sizes) > 1,
        "sizes": [
            {"size_mm": f"{w} x {h}", "paper": nearest_paper(w * MM, h * MM) or "custom", "pages": c}
            for (w, h), c in sizes.most_common()
        ],
        "suggested_paper": suggested,
        "suggestion_note": note,
        "orientations": dict(Counter(p["orientation"] for p in pages)),
        "sheets_simplex": n,
        "sheets_duplex": math.ceil(n / 2),
        "comments": comments,
        "form_fields": widgets,
        "has_layers": has_layers,
        "bookmarks": toc,
        "pages": pages,
    }
    return data
