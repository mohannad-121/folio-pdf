"""Document to presentation: build a .pptx (python-pptx) and a matching PDF rendition (PyMuPDF).

The outline comes from the model as structured JSON (see :func:`app.ai.prompts.slides_schema`):
a title slide, then section / bullet / chart / quote / closing slides with speaker notes. Both
renditions use the same layout maths on a 16:9 canvas, the brand colour and font, and the logo.
Charts are native PowerPoint charts in the .pptx and drawn with vector primitives in the PDF.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf

W_IN, H_IN = 13.333, 7.5  # 16:9 slide in inches
PW, PH = 960.0, 540.0  # PDF page in points (same aspect)

STYLES: dict[str, dict[str, Any]] = {
    "business": {"bg": "#FFFFFF", "fg": "#1F2937", "muted": "#6B7280", "title_bg": None, "bar": True},
    "pitch": {"bg": "#0F172A", "fg": "#F8FAFC", "muted": "#CBD5E1", "title_bg": "primary", "bar": False},
    "lecture": {"bg": "#FAFAF7", "fg": "#111827", "muted": "#4B5563", "title_bg": None, "bar": True},
    "minimal": {"bg": "#FFFFFF", "fg": "#111111", "muted": "#777777", "title_bg": None, "bar": False},
}


@dataclass
class Brand:
    primary: str = "#2563EB"
    font: str = "Calibri"
    logo: Path | None = None


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = (h or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        h = "2563EB"
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _f(h: str) -> tuple[float, float, float]:
    r, g, b = hex_rgb(h)
    return r / 255, g / 255, b / 255


SLIDE_KINDS = ("section", "bullets", "chart", "quote", "closing")
MAX_SLIDES = 60


def normalize_slide(s: dict[str, Any]) -> dict[str, Any]:
    """Clamp one slide: known kind, bounded text, a chart only when it has matching numeric series."""
    chart = s.get("chart") if isinstance(s.get("chart"), dict) else None
    if chart:
        cats = [str(c)[:40] for c in chart.get("categories") or []][:24]
        series = []
        for se in chart.get("series") or []:
            if not isinstance(se, dict):
                continue
            vals = []
            for v in (se.get("values") or [])[: len(cats)]:
                try:
                    vals.append(float(v))
                except (TypeError, ValueError):
                    vals.append(0.0)
            if vals and len(vals) == len(cats):
                series.append({"name": str(se.get("name") or "Series")[:40], "values": vals})
        chart = {
            "type": chart.get("type") if chart.get("type") in ("bar", "column", "line", "pie") else "column",
            "title": str(chart.get("title") or "")[:80],
            "categories": cats,
            "series": series[:6],
        }
        if not cats or not chart["series"]:
            chart = None
    kind = s.get("kind") if s.get("kind") in SLIDE_KINDS else "bullets"
    if kind == "chart" and chart is None:
        kind = "bullets"
    return {
        "kind": kind,
        "title": str(s.get("title") or "")[:120],
        "bullets": [str(b)[:300] for b in (s.get("bullets") or []) if str(b).strip()][:8],
        "notes": str(s.get("notes") or "")[:3000],
        "chart": chart,
        "pages": [int(p) for p in (s.get("pages") or []) if isinstance(p, (int, float)) and not isinstance(p, bool)][
            :10
        ],
    }


def normalize_outline(outline: dict[str, Any], slide_count: int | None) -> tuple[dict[str, Any], list[str]]:
    """Clamp the outline so title + content slides == ``slide_count`` when possible (None: keep all)."""
    warnings: list[str] = []
    slides = [s for s in (outline.get("slides") or []) if isinstance(s, dict)]
    if slide_count is None:
        slides = slides[:MAX_SLIDES]
    else:
        want = max(0, slide_count - 1)
        if len(slides) > want:
            slides = slides[:want]
        elif len(slides) < want:
            warnings.append(f"The outline has {len(slides) + 1} slides instead of {slide_count}.")
    return {
        "title": str(outline.get("title") or "Presentation")[:150],
        "subtitle": str(outline.get("subtitle") or "")[:200],
        "title_notes": str(outline.get("title_notes") or "")[:3000],
        "slides": [normalize_slide(s) for s in slides],
    }, warnings


def render_deck(
    outline: dict[str, Any], style: str, brand: Brand, notes: bool, stem: str, store: Any
) -> tuple[int, list[Any]]:
    """Build the .pptx and the PDF rendition of ``outline`` into the upload store (no model call).

    Returns ``(slide_count, [pptx FileOut, pdf FileOut])``.
    """
    from ..pdfutil import file_out  # noqa: PLC0415

    stem = re.sub(r"[^\w\-]+", "-", stem).strip("-")[:60] or "presentation"
    pid, ppath = store.output_path(f"{stem}-slides.pptx")
    n = build_pptx(outline, style, brand, notes, ppath)
    pptx_out = file_out(
        store.register_output(pid, ppath, "application/vnd.openxmlformats-officedocument.presentationml.presentation")
    )
    did, dpath = store.output_path(f"{stem}-slides.pdf")
    build_pdf(outline, style, brand, dpath)
    pdf_out = file_out(store.register_output(did, dpath, "application/pdf"))
    return n, [pptx_out, pdf_out]


# ---- PPTX -------------------------------------------------------------------------------------


def build_pptx(outline: dict[str, Any], style: str, brand: Brand, notes: bool, path: Path) -> int:
    from pptx import Presentation  # noqa: PLC0415 - optional heavy import
    from pptx.chart.data import CategoryChartData  # noqa: PLC0415
    from pptx.dml.color import RGBColor  # noqa: PLC0415
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION  # noqa: PLC0415
    from pptx.enum.shapes import MSO_SHAPE  # noqa: PLC0415
    from pptx.enum.text import PP_ALIGN  # noqa: PLC0415
    from pptx.util import Emu, Inches, Pt  # noqa: PLC0415

    st = STYLES.get(style, STYLES["business"])
    prs = Presentation()
    prs.slide_width = Inches(W_IN)
    prs.slide_height = Inches(H_IN)
    blank = prs.slide_layouts[6]
    primary = RGBColor(*hex_rgb(brand.primary))
    fg = RGBColor(*hex_rgb(st["fg"]))
    muted = RGBColor(*hex_rgb(st["muted"]))
    bg = RGBColor(*hex_rgb(st["bg"]))

    def background(slide, color):
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = color

    def text(slide, x, y, w, h, value, size, color, bold=False, align=None):
        box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = box.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.text = value
        if align is not None:
            p.alignment = align
        for r in p.runs:
            r.font.size = Pt(size)
            r.font.bold = bold
            r.font.name = brand.font
            r.font.color.rgb = color
        return box

    def logo(slide):
        if brand.logo is not None:
            try:
                slide.shapes.add_picture(str(brand.logo), Inches(W_IN - 1.7), Inches(0.3), height=Inches(0.6))
            except Exception:  # noqa: BLE001 - a bad logo must not break the deck
                pass

    def set_notes(slide, value):
        if notes and value:
            slide.notes_slide.notes_text_frame.text = value

    # title slide
    s = prs.slides.add_slide(blank)
    title_bg = primary if st["title_bg"] == "primary" or style == "business" else bg
    background(s, title_bg)
    on_primary = RGBColor(255, 255, 255)
    tcolor = on_primary if title_bg == primary else fg
    text(s, 0.9, 2.4, W_IN - 1.8, 1.6, outline["title"], 44, tcolor, bold=True)
    if outline.get("subtitle"):
        text(s, 0.9, 4.1, W_IN - 1.8, 1.0, outline["subtitle"], 22, on_primary if title_bg == primary else muted)
    logo(s)
    set_notes(s, outline.get("title_notes"))

    for idx, sl in enumerate(outline["slides"], start=2):
        s = prs.slides.add_slide(blank)
        kind = sl["kind"]
        if kind in ("section", "closing"):
            background(s, primary)
            text(s, 0.9, 2.6, W_IN - 1.8, 1.4, sl["title"], 40, on_primary, bold=True)
            if sl["bullets"]:
                text(s, 0.9, 4.1, W_IN - 1.8, 1.5, "  ·  ".join(sl["bullets"][:3]), 20, on_primary)
        else:
            background(s, bg)
            if st["bar"]:
                bar = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(0.18), prs.slide_height)
                bar.fill.solid()
                bar.fill.fore_color.rgb = primary
                bar.line.fill.background()
            text(s, 0.7, 0.45, W_IN - 2.8, 1.0, sl["title"], 32, primary if style != "pitch" else fg, bold=True)
            if kind == "quote":
                q = sl["bullets"][0] if sl["bullets"] else sl["title"]
                text(s, 1.4, 2.2, W_IN - 2.8, 3.0, f"“{q}”", 30, fg, align=PP_ALIGN.CENTER)
            elif kind == "chart" and sl["chart"]:
                ch = sl["chart"]
                data = CategoryChartData()
                data.categories = ch["categories"]
                for se in ch["series"]:
                    data.add_series(se["name"], se["values"])
                ctype = {
                    "bar": XL_CHART_TYPE.BAR_CLUSTERED,
                    "column": XL_CHART_TYPE.COLUMN_CLUSTERED,
                    "line": XL_CHART_TYPE.LINE_MARKERS,
                    "pie": XL_CHART_TYPE.PIE,
                }[ch["type"]]
                left_w = 7.6 if sl["bullets"] else W_IN - 1.4
                gf = s.shapes.add_chart(ctype, Inches(0.7), Inches(1.6), Inches(left_w), Inches(5.3), data)
                chart = gf.chart
                chart.has_legend = len(ch["series"]) > 1 or ch["type"] == "pie"
                if chart.has_legend:
                    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
                    chart.legend.include_in_layout = False
                if ch["type"] != "pie":
                    try:
                        chart.plots[0].series[0].format.fill.solid()
                        chart.plots[0].series[0].format.fill.fore_color.rgb = primary
                    except (AttributeError, IndexError, TypeError):
                        pass
                if sl["bullets"]:
                    _bullets_pptx(s, sl["bullets"], 8.6, 1.7, W_IN - 9.2, 5.2, 16, fg, brand.font, Inches, Pt, Emu)
            else:
                _bullets_pptx(
                    s,
                    sl["bullets"],
                    0.9,
                    1.6,
                    W_IN - 1.8,
                    5.4,
                    22 if style == "lecture" else 20,
                    fg,
                    brand.font,
                    Inches,
                    Pt,
                    Emu,
                )
        text(s, W_IN - 1.4, H_IN - 0.55, 1.0, 0.4, str(idx), 11, muted, align=PP_ALIGN.RIGHT)
        logo(s)
        set_notes(s, sl["notes"])
    prs.save(str(path))
    return len(prs.slides)


def _bullets_pptx(slide, bullets, x, y, w, h, size, color, font, Inches, Pt, Emu):  # noqa: N803 - pptx unit helpers
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.word_wrap = True
    for i, b in enumerate(bullets or [""]):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = f"•  {b}"
        p.space_after = Pt(10)
        for r in p.runs:
            r.font.size = Pt(size)
            r.font.name = font
            r.font.color.rgb = color


# ---- PDF ---------------------------------------------------------------------------------------


def _fk(text: str) -> dict[str, Any]:
    from ..tools.edit import font_kwargs  # noqa: PLC0415

    return font_kwargs(text, "helv")


def _box(
    page: pymupdf.Page, rect: pymupdf.Rect, text: str, size: float, color, bold: bool = False, align: int = 0
) -> None:
    fk = _fk(text)
    if bold and fk.get("fontname") == "helv":
        fk = {"fontname": "hebo"}
    s = size
    while s >= 8:
        rc = page.insert_textbox(rect, text, fontsize=s, color=color, align=align, **fk)
        if rc >= 0:
            return
        s -= 2
    page.insert_textbox(rect, text[:400] + "…", fontsize=8, color=color, align=align, **fk)


def build_pdf(outline: dict[str, Any], style: str, brand: Brand, path: Path) -> int:
    st = STYLES.get(style, STYLES["business"])
    primary, fg, muted, bg = _f(brand.primary), _f(st["fg"]), _f(st["muted"]), _f(st["bg"])
    white = (1, 1, 1)
    doc = pymupdf.open()

    def logo(page):
        if brand.logo is not None:
            try:
                page.insert_image(
                    pymupdf.Rect(PW - 130, 20, PW - 30, 65), filename=str(brand.logo), keep_proportion=True
                )
            except Exception:  # noqa: BLE001
                pass

    page = doc.new_page(width=PW, height=PH)
    title_primary = st["title_bg"] == "primary" or style == "business"
    page.draw_rect(page.rect, color=None, fill=primary if title_primary else bg)
    tcol = white if title_primary else fg
    _box(page, pymupdf.Rect(65, 170, PW - 65, 290), outline["title"], 40, tcol, bold=True)
    if outline.get("subtitle"):
        _box(page, pymupdf.Rect(65, 295, PW - 65, 370), outline["subtitle"], 20, white if title_primary else muted)
    logo(page)

    for idx, sl in enumerate(outline["slides"], start=2):
        page = doc.new_page(width=PW, height=PH)
        kind = sl["kind"]
        if kind in ("section", "closing"):
            page.draw_rect(page.rect, color=None, fill=primary)
            _box(page, pymupdf.Rect(65, 185, PW - 65, 290), sl["title"], 36, white, bold=True)
            if sl["bullets"]:
                _box(page, pymupdf.Rect(65, 295, PW - 65, 400), "  ·  ".join(sl["bullets"][:3]), 18, white)
        else:
            page.draw_rect(page.rect, color=None, fill=bg)
            if st["bar"]:
                page.draw_rect(pymupdf.Rect(0, 0, 13, PH), color=None, fill=primary)
            _box(
                page,
                pymupdf.Rect(50, 32, PW - 160, 100),
                sl["title"],
                28,
                primary if style != "pitch" else fg,
                bold=True,
            )
            if kind == "quote":
                q = sl["bullets"][0] if sl["bullets"] else sl["title"]
                _box(page, pymupdf.Rect(100, 160, PW - 100, 400), f"“{q}”", 26, fg, align=1)
            elif kind == "chart" and sl["chart"]:
                right = 560 if sl["bullets"] else PW - 50
                _draw_chart(page, pymupdf.Rect(50, 115, right, PH - 40), sl["chart"], primary, fg, muted)
                if sl["bullets"]:
                    _box(
                        page,
                        pymupdf.Rect(590, 125, PW - 40, PH - 50),
                        "\n".join(f"•  {b}" for b in sl["bullets"]),
                        15,
                        fg,
                    )
            else:
                _box(
                    page,
                    pymupdf.Rect(65, 115, PW - 65, PH - 50),
                    "\n".join(f"•  {b}" for b in sl["bullets"]),
                    20 if style == "lecture" else 18,
                    fg,
                )
        page.insert_textbox(
            pymupdf.Rect(PW - 90, PH - 34, PW - 30, PH - 14),
            str(idx),
            fontsize=10,
            color=muted if kind not in ("section", "closing") else white,
            align=2,
        )
        logo(page)
    doc.set_metadata({"title": outline["title"], "creator": "AM PDF Editor", "producer": "AM PDF Editor"})
    doc.save(str(path), garbage=3, deflate=True)
    n = doc.page_count
    doc.close()
    return n


_PALETTE = ["#2563EB", "#F59E0B", "#10B981", "#EF4444", "#8B5CF6", "#06B6D4"]


def _draw_chart(page: pymupdf.Page, area: pymupdf.Rect, chart: dict[str, Any], primary, fg, muted) -> None:
    cats = chart["categories"]
    series = chart["series"]
    colors = [primary] + [_f(c) for c in _PALETTE[1:]]
    if chart.get("title"):
        page.insert_textbox(
            pymupdf.Rect(area.x0, area.y0, area.x1, area.y0 + 20),
            chart["title"],
            fontsize=12,
            color=muted,
            align=1,
            **_fk(chart["title"]),
        )
        area = pymupdf.Rect(area.x0, area.y0 + 24, area.x1, area.y1)
    if chart["type"] == "pie":
        vals = [max(0.0, v) for v in series[0]["values"]]
        total = sum(vals) or 1.0
        r = min(area.width, area.height) / 2 - 30
        c = pymupdf.Point(area.x0 + r + 10, area.y0 + area.height / 2)
        angle = 0.0
        for i, v in enumerate(vals):
            sweep = 360.0 * v / total
            if sweep <= 0:
                continue
            start = pymupdf.Point(c.x + r * math.cos(math.radians(angle)), c.y + r * math.sin(math.radians(angle)))
            col = _f(_PALETTE[i % len(_PALETTE)]) if i else primary
            page.draw_sector(c, start, sweep if sweep < 360 else 359.99, color=(1, 1, 1), fill=col, width=1)
            angle += sweep
            ly = area.y0 + 10 + i * 20
            page.draw_rect(pymupdf.Rect(c.x + r + 30, ly, c.x + r + 42, ly + 12), color=None, fill=col)
            label = f"{cats[i]} ({v:g})"
            page.insert_text((c.x + r + 48, ly + 10), label, fontsize=10, color=fg, **_fk(label))
        return
    plot = pymupdf.Rect(area.x0 + 45, area.y0 + 5, area.x1 - 10, area.y1 - 40)
    allv = [v for s in series for v in s["values"]] or [0.0]
    vmax = max(allv + [0.0])
    vmin = min(allv + [0.0])
    span = (vmax - vmin) or 1.0
    page.draw_line(plot.bl, plot.br, color=muted, width=0.8)
    page.draw_line(plot.bl, plot.tl, color=muted, width=0.8)
    for t in range(5):
        v = vmin + span * t / 4
        y = plot.y1 - plot.height * t / 4
        page.draw_line((plot.x0, y), (plot.x1, y), color=(0.88, 0.88, 0.88), width=0.4)
        page.insert_text((area.x0, y + 3), f"{v:,.4g}", fontsize=8, color=muted)
    n = len(cats)
    if chart["type"] in ("bar", "column"):
        group = plot.width / max(1, n)
        bw = group * 0.7 / max(1, len(series))
        zero_y = plot.y1 - plot.height * (0 - vmin) / span
        for si, s in enumerate(series):
            for ci, v in enumerate(s["values"]):
                x = plot.x0 + ci * group + group * 0.15 + si * bw
                y = plot.y1 - plot.height * (v - vmin) / span
                page.draw_rect(
                    pymupdf.Rect(x, min(y, zero_y), x + bw - 2, max(y, zero_y)),
                    color=None,
                    fill=colors[si % len(colors)],
                )
    else:
        step = plot.width / max(1, n - 1) if n > 1 else 0
        for si, s in enumerate(series):
            pts = [
                pymupdf.Point(plot.x0 + ci * step, plot.y1 - plot.height * (v - vmin) / span)
                for ci, v in enumerate(s["values"])
            ]
            if len(pts) > 1:
                page.draw_polyline(pts, color=colors[si % len(colors)], width=2)
            for p in pts:
                page.draw_circle(p, 3, color=None, fill=colors[si % len(colors)])
    for ci, cat in enumerate(cats):
        x = (
            plot.x0 + (ci + 0.5) * (plot.width / max(1, n))
            if chart["type"] in ("bar", "column")
            else plot.x0 + ci * (plot.width / max(1, n - 1) if n > 1 else 0)
        )
        page.insert_textbox(
            pymupdf.Rect(x - 45, plot.y1 + 4, x + 45, plot.y1 + 30), cat, fontsize=8, color=fg, align=1, **_fk(cat)
        )
    if len(series) > 1:
        lx = plot.x0
        for si, s in enumerate(series):
            page.draw_rect(
                pymupdf.Rect(lx, area.y1 - 12, lx + 10, area.y1 - 2), color=None, fill=colors[si % len(colors)]
            )
            page.insert_text((lx + 14, area.y1 - 3), s["name"], fontsize=9, color=fg, **_fk(s["name"]))
            lx += 20 + pymupdf.get_text_length(s["name"], fontsize=9) + 16
