"""Structured extraction API: structure JSON + renditions, tables, figures, text boxes, file info."""

from __future__ import annotations

import csv
import io
import json
import zipfile

import pymupdf
import pytest

from .conftest import download, make_pdf, upload, wait_job

# ---- fixtures -----------------------------------------------------------------------------


def make_layout_pdf() -> bytes:
    """Big bold title, two paragraphs (one hyphenated across lines), bullets, ruled table, image + caption."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 90), "Annual Report Summary", fontsize=26, fontname="hebo")
    y = 130
    for ln in (
        "Folio extracts the structure of documents so that other programs can",
        "reuse headings, paragraphs, lists and tables without re-typing them by",
        "hand. This first paragraph spans three lines of regular body text.",
    ):
        page.insert_text((72, y), ln, fontsize=11)
        y += 14
    y += 12
    for ln in (
        "The second paragraph explains the results. Revenue grew in every quar-",
        "ter and the team shipped all planned features on time this year.",
    ):
        page.insert_text((72, y), ln, fontsize=11)
        y += 14
    y += 12
    for item in ("First bullet item", "Second bullet item", "Third bullet item"):
        page.insert_text((80, y), "• " + item, fontsize=11)
        y += 16
    top, x0, cw, rh = y + 20, 72, 120, 22
    rows = [["Region", "Q1", "Q2"], ["North", "10", "12"], ["South", "7", "9"]]
    for r in range(4):
        page.draw_line((x0, top + r * rh), (x0 + 3 * cw, top + r * rh), width=0.8)
    for c in range(4):
        page.draw_line((x0 + c * cw, top), (x0 + c * cw, top + 3 * rh), width=0.8)
    for r, row in enumerate(rows):
        for c, txt in enumerate(row):
            font = "hebo" if r == 0 else "helv"
            page.insert_text((x0 + c * cw + 6, top + r * rh + 15), txt, fontsize=10, fontname=font)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 40), False)
    pix.set_rect(pix.irect, (200, 30, 30))
    img_top = top + 3 * rh + 30
    page.insert_image(pymupdf.Rect(72, img_top, 252, img_top + 120), pixmap=pix)
    page.insert_text((72, img_top + 136), "Figure 1: Revenue by region", fontsize=9)
    page.insert_text((290, 820), "1", fontsize=9)
    doc.set_metadata({"title": "Layout sample", "author": "Folio tests"})
    data = doc.tobytes()
    doc.close()
    return data


def make_two_column_pdf() -> bytes:
    """A heading over two interleaved columns, a vector bar chart, a numbered list and a footnote."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 80), "Two Column Heading", fontsize=22, fontname="hebo")
    for i in range(5):  # content stream alternates left/right lines
        page.insert_text((72, 130 + i * 14), f"Left column line {i} of text here", fontsize=10)
        page.insert_text((320, 130 + i * 14), f"Right column line {i} of text here", fontsize=10)
    for i, h in enumerate((40, 70, 55, 90)):
        page.draw_rect(pymupdf.Rect(80 + i * 30, 400 - h, 100 + i * 30, 400), color=(0, 0, 0), fill=(0.2, 0.4, 0.8))
    page.draw_line((75, 400), (210, 400))
    page.insert_text((72, 460), "1. Alpha step", fontsize=10)
    page.insert_text((72, 474), "2. Beta step", fontsize=10)
    page.insert_text((72, 760), "1 A footnote explaining something.", fontsize=7)
    data = doc.tobytes()
    doc.close()
    return data


def make_merged_table_pdf() -> bytes:
    """A ruled table whose first row is one cell spanning all three columns."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    x0, y0, cw, rh = 72, 100, 100, 24
    for r in range(4):
        page.draw_line((x0, y0 + r * rh), (x0 + 3 * cw, y0 + r * rh))
    page.draw_line((x0, y0), (x0, y0 + 3 * rh))
    page.draw_line((x0 + 3 * cw, y0), (x0 + 3 * cw, y0 + 3 * rh))
    for c in (1, 2):
        page.draw_line((x0 + c * cw, y0 + rh), (x0 + c * cw, y0 + 3 * rh))
    page.insert_text((x0 + 6, y0 + 16), "Quarterly totals", fontsize=10)
    for r, row in enumerate([["A", "B", "C"], ["1", "2", "3"]], start=1):
        for c, t in enumerate(row):
            page.insert_text((x0 + c * cw + 6, y0 + r * rh + 16), t, fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


def make_tagged_pdf() -> bytes:
    """A hand-built tagged PDF: H1, P, L/LI/LBody, Table/TR/TH/TD and a Figure with /Alt, all via MCIDs."""
    import pikepdf
    from pikepdf import Array, Dictionary, Name, String

    pdf = pikepdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
    bold = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name("/Helvetica-Bold")))
    img = pikepdf.Stream(pdf, bytes([255, 0, 0] * 4))
    img.Type, img.Subtype = Name.XObject, Name.Image
    img.Width, img.Height, img.ColorSpace, img.BitsPerComponent = 2, 2, Name.DeviceRGB, 8
    content = (
        b"/Artifact BMC BT /F1 8 Tf 280 30 Td (Page 1) Tj ET EMC\n"
        b"/H1 <</MCID 0>> BDC BT /F2 24 Tf 72 760 Td (Tagged Title) Tj ET EMC\n"
        b"/P <</MCID 1>> BDC BT /F1 11 Tf 72 720 Td (First tagged paragraph.) Tj ET EMC\n"
        b"/LBody <</MCID 2>> BDC BT /F1 11 Tf 72 690 Td (Item one) Tj ET EMC\n"
        b"/LBody <</MCID 3>> BDC BT /F1 11 Tf 72 675 Td (Item two) Tj ET EMC\n"
        b"/TH <</MCID 4>> BDC BT /F2 11 Tf 72 640 Td (A1) Tj ET EMC\n"
        b"/TH <</MCID 5>> BDC BT /F2 11 Tf 150 640 Td (B1) Tj ET EMC\n"
        b"/TD <</MCID 6>> BDC BT /F1 11 Tf 72 620 Td (A2) Tj ET EMC\n"
        b"/TD <</MCID 7>> BDC BT /F1 11 Tf 150 620 Td (B2) Tj ET EMC\n"
        b"/Figure <</MCID 8>> BDC q 100 0 0 80 72 400 cm /Im1 Do Q EMC\n"
    )
    page = pdf.add_blank_page(page_size=(595, 842))
    page.obj.Resources = Dictionary(Font=Dictionary(F1=font, F2=bold), XObject=Dictionary(Im1=img))
    page.obj.Contents = pdf.make_stream(content)
    page.obj.StructParents = 0
    pg = page.obj
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    doc_el = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root))

    def el(tag: str, parent, k):
        return pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name(tag), P=parent, Pg=pg, K=k))

    h1, p = el("/H1", doc_el, 0), el("/P", doc_el, 1)
    lst = el("/L", doc_el, Array())
    li1, li2 = el("/LI", lst, Array()), el("/LI", lst, Array())
    b1, b2 = el("/LBody", li1, 2), el("/LBody", li2, 3)
    li1.K, li2.K, lst.K = Array([b1]), Array([b2]), Array([li1, li2])
    tbl = el("/Table", doc_el, Array())
    tr1, tr2 = el("/TR", tbl, Array()), el("/TR", tbl, Array())
    cells = [el("/TH", tr1, 4), el("/TH", tr1, 5), el("/TD", tr2, 6), el("/TD", tr2, 7)]
    tr1.K, tr2.K, tbl.K = Array(cells[:2]), Array(cells[2:]), Array([tr1, tr2])
    fig = el("/Figure", doc_el, 8)
    fig.Alt = String("A red square")
    doc_el.K = Array([h1, p, lst, tbl, fig])
    root.K = doc_el
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array([0, Array([h1, p, b1, b2, *cells, fig])])))
    pdf.Root.StructTreeRoot = root
    pdf.Root.MarkInfo = Dictionary(Marked=True)
    pdf.Root.Lang = String("en-US")
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


@pytest.fixture
def layout_file(client) -> dict:
    return upload(client, make_layout_pdf(), "layout.pdf")


def _structure(client, file_id: str, **opts) -> dict:
    r = client.post("/api/extract/structure", json={"file_id": file_id, **opts})
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json())
    assert job["state"] == "done", job.get("error")
    return job["result"]


def _types(elements: list[dict]) -> list[str]:
    return [e["type"] for e in elements]


# ---- structure ----------------------------------------------------------------------------


def test_structure_layout_elements(client, layout_file):
    res = _structure(client, layout_file["file_id"], table_format=["csv", "xlsx"])
    data = res["data"]
    assert data["version"] == "1.0"
    assert data["source"]["tagged"] is False and data["source"]["mode"] == "layout"
    assert data["truncated"] is False
    els = data["elements"]
    types = _types(els)
    for t in ("H1", "P", "L", "LI", "Table", "TR", "TH", "TD", "Figure", "Caption"):
        assert t in types, (t, types)

    # reading order: the title comes first, indexes are 0..n-1 in list order
    assert els[0]["type"] == "H1" and els[0]["text"] == "Annual Report Summary"
    assert [e["reading_order_index"] for e in els] == list(range(len(els)))
    assert els[0]["path"] == "//Document/H1"
    assert els[0]["font"]["weight"] == 700 and els[0]["font"]["size"] == 26
    assert els[0]["font"]["color"] == "#000000"

    paras = [e for e in els if e["type"] == "P"]
    assert len(paras) == 2
    assert paras[0]["text"].startswith("Folio extracts the structure") and paras[0]["text"].endswith("body text.")
    assert "can reuse" in paras[0]["text"]  # lines merged into one paragraph
    assert "every quarter and" in paras[1]["text"]  # hyphenation repaired
    assert paras[1]["path"] == "//Document/P[2]"
    assert paras[0]["reading_order_index"] < paras[1]["reading_order_index"]

    lst = next(e for e in els if e["type"] == "L")
    assert lst["list"] == {"ordered": False, "items": ["First bullet item", "Second bullet item", "Third bullet item"]}
    items = [e for e in els if e["type"] == "LI"]
    assert [i["parent"] for i in items] == [lst["id"]] * 3
    assert items[0]["label"] in ("•", "·")

    table = next(e for e in els if e["type"] == "Table")
    t = table["table"]
    assert (t["rows"], t["cols"], t["header_rows"]) == (3, 3, 1)
    grid = {(c["r"], c["c"]): c["text"] for c in t["cells"]}
    assert grid == {
        (0, 0): "Region", (0, 1): "Q1", (0, 2): "Q2",
        (1, 0): "North", (1, 1): "10", (1, 2): "12",
        (2, 0): "South", (2, 1): "7", (2, 2): "9",
    }  # fmt: skip
    assert all(c["rowspan"] == 1 and c["colspan"] == 1 for c in t["cells"])
    assert table["bounds"][0] == pytest.approx(72, abs=1) and table["bounds"][2] == pytest.approx(432, abs=1)
    assert t["csv_path"] == "tables/table_1.csv" and t["xlsx_path"] == "tables/table_1.xlsx"
    ths = [e for e in els if e["type"] == "TH"]
    assert [e["text"] for e in ths] == ["Region", "Q1", "Q2"]
    assert next(e for e in els if e["type"] == "TD" and e["text"] == "North")["path"] == "//Document/Table/TR[2]/TD"

    fig = next(e for e in els if e["type"] == "Figure")
    assert fig["figure"]["kind"] == "raster" and fig["figure"]["image_path"] == "figures/figure_1.png"
    assert fig["figure"]["width"] > 300  # 180pt at 150 dpi
    assert fig["bounds"] == pytest.approx([72, fig["bounds"][1], 252, fig["bounds"][1] + 120], abs=1)
    cap = next(e for e in els if e["type"] == "Caption")
    assert cap["text"] == "Figure 1: Revenue by region"
    assert cap["reading_order_index"] > fig["reading_order_index"]
    assert els[-1]["type"] == "Footer" and els[-1]["text"] == "1"
    assert data["tables_count"] == 1 and data["figures_count"] == 1

    # the zip carries the JSON and every rendition
    zbytes = download(client, res["outputs"][0])
    with zipfile.ZipFile(io.BytesIO(zbytes)) as z:
        names = z.namelist()
        assert "structuredData.json" in names
        assert "tables/table_1.csv" in names and "tables/table_1.xlsx" in names
        assert "figures/figure_1.png" in names
        assert z.read("figures/figure_1.png")[:8] == b"\x89PNG\r\n\x1a\n"
        rows = list(csv.reader(io.StringIO(z.read("tables/table_1.csv").decode("utf-8-sig"))))
        assert rows == [["Region", "Q1", "Q2"], ["North", "10", "12"], ["South", "7", "9"]]
        full = json.loads(z.read("structuredData.json"))
        assert full["elements_count"] == len(full["elements"]) == len(els)
        import openpyxl

        ws = openpyxl.load_workbook(io.BytesIO(z.read("tables/table_1.xlsx"))).active
        assert ws["A1"].value == "Region" and ws["A1"].font.bold and ws["C3"].value == "9"


def test_structure_options(client, layout_file):
    fid = layout_file["file_id"]
    # text only, no styling, char bounds, comma-separated string options from the generic form
    res = _structure(client, fid, elements="text", include_styling=False, include_char_bounds=True)
    els = res["data"]["elements"]
    assert "Table" not in _types(els) and "Figure" not in _types(els)
    assert "font" not in els[0]
    title = els[0]
    assert len(title["chars"]) == len("AnnualReportSummary")
    assert all(len(b) == 4 and b[0] < b[2] and b[1] < b[3] for b in title["chars"])
    with zipfile.ZipFile(io.BytesIO(download(client, res["outputs"][0]))) as z:
        assert not [n for n in z.namelist() if n.startswith(("tables/", "figures/"))]

    # no heading/list detection, no hyphen repair
    res = _structure(client, fid, elements=["text"], detect_headings=False, detect_lists=False, merge_hyphenation=False)
    els = res["data"]["elements"]
    assert not any(t.startswith("H") for t in _types(els)) and "L" not in _types(els)
    assert any("quar- ter" in e["text"] for e in els)

    # tables only, as XLSX; raw reading order still has the table
    res = _structure(client, fid, elements="tables", table_format="xlsx", reading_order="raw")
    assert _types(res["data"]["elements"])[0] == "Table"
    with zipfile.ZipFile(io.BytesIO(download(client, res["outputs"][0]))) as z:
        assert "tables/table_1.xlsx" in z.namelist() and "tables/table_1.csv" not in z.namelist()

    # figures only at a custom DPI
    res = _structure(client, fid, elements=["figures"], figure_dpi=72)
    (fig,) = res["data"]["elements"]
    assert fig["figure"]["dpi"] == 72 and fig["figure"]["width"] == pytest.approx(180, abs=2)

    res = _structure(client, fid, language="de-CH")
    assert res["data"]["source"]["language"] == "de-CH"


def test_structure_two_columns_vector_figure_lists_footnotes(client):
    f = upload(client, make_two_column_pdf(), "columns.pdf")
    els = _structure(client, f["file_id"], reading_order="xy-cut")["data"]["elements"]
    texts = [e["text"] for e in els if e["type"] == "P"]
    # each column is one paragraph although the content stream interleaves their lines
    assert len(texts) == 2
    assert texts[0].startswith("Left column line 0") and texts[0].endswith("line 4 of text here")
    assert texts[1].startswith("Right column line 0")
    order = [e["type"] for e in els if "parent" not in e]
    assert order[0] == "H1" and order[-1] == "Footnote"
    fig = next(e for e in els if e["type"] == "Figure")
    assert fig["figure"]["kind"] == "vector"
    lst = next(e for e in els if e["type"] == "L")
    assert lst["list"] == {"ordered": True, "items": ["Alpha step", "Beta step"]}
    assert [e["label"] for e in els if e["type"] == "LI"] == ["1.", "2."]
    assert next(e for e in els if e["type"] == "Footnote")["text"].startswith("1 A footnote")
    # left column (and what sits under it) is read before the right column
    left = next(e for e in els if e["text"].startswith("Left"))
    right = next(e for e in els if e["text"].startswith("Right"))
    assert left["reading_order_index"] < right["reading_order_index"]


def test_structure_tagged_pdf_uses_structure_tree(client):
    f = upload(client, make_tagged_pdf(), "tagged.pdf")
    res = _structure(client, f["file_id"])
    data = res["data"]
    assert data["source"]["tagged"] is True and data["source"]["mode"] == "tagged"
    assert data["source"]["language"] == "en-US"
    els = data["elements"]
    assert _types(els) == ["H1", "P", "L", "LI", "LI", "Table", "TR", "TH", "TH", "TR", "TD", "TD", "Figure"]
    assert els[0]["text"] == "Tagged Title" and els[0]["path"] == "//Document/H1"
    assert els[0]["bounds"][1] == pytest.approx(842 - 760 - 24 * 0.9, abs=6)  # top-left origin
    assert els[1]["text"] == "First tagged paragraph."
    assert els[2]["list"]["items"] == ["Item one", "Item two"]
    t = els[5]["table"]
    assert (t["rows"], t["cols"], t["header_rows"]) == (2, 2, 1)
    assert [c["text"] for c in t["cells"]] == ["A1", "B1", "A2", "B2"]
    assert els[8]["path"] == "//Document/Table/TR/TH[2]"
    fig = els[-1]
    assert fig["figure"]["alt_text"] == "A red square" and fig["figure"]["kind"] == "raster"
    assert fig["bounds"] == pytest.approx([72, 842 - 480, 172, 842 - 400], abs=1)
    assert "Page 1" not in json.dumps(els)  # artifacts are not content
    with zipfile.ZipFile(io.BytesIO(download(client, res["outputs"][0]))) as z:
        assert {"structuredData.json", "tables/table_1.csv", "figures/figure_1.png"} <= set(z.namelist())

    # use_tags=false forces layout analysis
    assert _structure(client, f["file_id"], use_tags=False)["data"]["source"]["mode"] == "layout"


def test_structure_errors(client, layout_file):
    fid = layout_file["file_id"]
    r = client.post("/api/extract/structure", json={"file_id": fid, "elements": []})
    assert r.status_code == 400
    r = client.post("/api/extract/structure", json={"file_id": fid, "elements": ["videos"]})
    assert r.status_code == 422
    r = client.post("/api/extract/structure", json={"file_id": fid, "pages": "9"})
    assert r.status_code == 400
    r = client.post("/api/extract/structure", json={"file_id": fid, "language": "not a language!"})
    assert r.status_code == 422
    r = client.post("/api/extract/structure", json={"file_id": fid, "figure_dpi": 5000})
    assert r.status_code == 422
    r = client.post("/api/extract/structure", json={"file_id": "0" * 32})
    assert r.status_code == 404
    txt = upload(client, b"plain text", "notes.txt", "text/plain")
    assert client.post("/api/extract/structure", json={"file_id": txt["file_id"]}).status_code == 400


def test_structure_blank_page_warns(client):
    doc = pymupdf.open()
    doc.new_page()
    f = upload(client, doc.tobytes(), "blank.pdf")
    res = _structure(client, f["file_id"])
    assert res["data"]["elements"] == [] and res["warnings"]


def test_data_is_capped(client, monkeypatch):
    from app.tools import extract

    monkeypatch.setattr(extract, "DATA_LIMIT", 2000)
    f = upload(client, make_pdf(pages=3), "many.pdf")
    res = _structure(client, f["file_id"], include_char_bounds=True)
    data = res["data"]
    assert data["truncated"] is True and data["elements_total"] >= data["elements_shown"]
    assert all("chars" not in e for e in data["elements"])
    with zipfile.ZipFile(io.BytesIO(download(client, res["outputs"][0]))) as z:
        full = json.loads(z.read("structuredData.json"))
    assert len(full["elements"]) == data["elements_total"] and "chars" in full["elements"][0]


# ---- tables -------------------------------------------------------------------------------


def test_tables_csv_xlsx_json(client, layout_file):
    fid = layout_file["file_id"]
    r = client.post("/api/extract/tables", json={"file_id": fid, "format": "csv"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["data"]["tables_count"] == 1
    (out,) = body["outputs"]
    assert out["name"] == "layout-p1-table1.csv"
    rows = list(csv.reader(io.StringIO(download(client, out).decode("utf-8-sig"))))
    assert rows[0] == ["Region", "Q1", "Q2"] and rows[2] == ["South", "7", "9"]
    tab = body["data"]["tables"][0]
    assert tab["page"] == 1 and tab["rows"] == 3 and tab["cols"] == 3 and len(tab["cells"]) == 9

    r = client.post("/api/extract/tables", json={"file_id": fid, "format": "xlsx"})
    assert r.status_code == 200
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(download(client, r.json()["outputs"][0])))
    assert wb.worksheets[0]["B2"].value == "10"

    r = client.post("/api/extract/tables", json={"file_id": fid, "format": "json"})
    js = json.loads(download(client, r.json()["outputs"][0]))
    assert js["tables"][0]["cells"][0]["text"] == "Region"


def test_tables_merged_cells(client):
    f = upload(client, make_merged_table_pdf(), "merged.pdf")
    r = client.post("/api/extract/tables", json={"file_id": f["file_id"], "format": "xlsx"})
    assert r.status_code == 200, r.text
    t = r.json()["data"]["tables"][0]
    assert (t["rows"], t["cols"]) == (3, 3)
    head = next(c for c in t["cells"] if c["r"] == 0)
    assert (head["c"], head["colspan"], head["rowspan"], head["text"]) == (0, 3, 1, "Quarterly totals")
    assert len(t["cells"]) == 7
    import openpyxl

    ws = openpyxl.load_workbook(io.BytesIO(download(client, r.json()["outputs"][0]))).active
    assert "A1:C1" in {str(m) for m in ws.merged_cells.ranges}


def test_tables_none_found_and_errors(client, uploaded):
    r = client.post("/api/extract/tables", json={"file_id": uploaded["file_id"]})
    assert r.status_code == 200 and r.json()["data"]["tables_count"] == 0 and r.json()["warnings"]
    r = client.post("/api/extract/tables", json={"file_id": uploaded["file_id"], "format": "docx"})
    assert r.status_code == 422
    r = client.post("/api/extract/tables", json={"file_id": uploaded["file_id"], "pages": "0"})
    assert r.status_code == 400


# ---- figures ------------------------------------------------------------------------------


def test_figures_raster_and_vector(client):
    f = upload(client, make_layout_pdf(), "layout.pdf")
    r = client.post("/api/extract/figures", json={"file_id": f["file_id"], "dpi": 96})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["figures_count"] == 1
    fig = data["figures"][0]
    assert fig["kind"] == "raster" and fig["native_width"] == 60 and fig["dpi"] == 96
    with zipfile.ZipFile(io.BytesIO(download(client, r.json()["outputs"][0]))) as z:
        assert {"figures/figure_1.png", "figures.json"} <= set(z.namelist())

    g = upload(client, make_two_column_pdf(), "columns.pdf")
    r = client.post("/api/extract/figures", json={"file_id": g["file_id"]})
    assert [x["kind"] for x in r.json()["data"]["figures"]] == ["vector"]
    r = client.post("/api/extract/figures", json={"file_id": g["file_id"], "include_vector": False})
    assert r.json()["data"]["figures_count"] == 0 and r.json()["warnings"]
    r = client.post("/api/extract/figures", json={"file_id": f["file_id"], "min_size_pt": 500})
    assert r.json()["data"]["figures_count"] == 0


def test_figures_errors(client, uploaded):
    assert client.post("/api/extract/figures", json={"file_id": uploaded["file_id"], "dpi": 1}).status_code == 422
    assert client.post("/api/extract/figures", json={"file_id": "zz"}).status_code == 400


# ---- text blocks --------------------------------------------------------------------------


def test_text_blocks_granularities(client, layout_file):
    fid = layout_file["file_id"]
    r = client.post("/api/extract/text-blocks", json={"file_id": fid, "granularity": "words"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    words = data["pages"][0]["items"]
    assert words[0]["text"] == "Annual" and len(words[0]["bounds"]) == 4
    x0, y0, x1, y1 = words[0]["bounds"]
    assert x0 == pytest.approx(72, abs=1) and x0 < x1 and y0 < y1 < 100
    assert data["count"] == sum(len(p["items"]) for p in data["pages"])
    out = json.loads(download(client, r.json()["outputs"][0]))
    assert out["granularity"] == "words" and out["count"] == data["count"]

    counts = {}
    for g in ("blocks", "lines", "words", "chars"):
        r = client.post("/api/extract/text-blocks", json={"file_id": fid, "granularity": g, "include_styling": True})
        assert r.status_code == 200
        counts[g] = r.json()["data"]["count"]
        if g == "lines":
            first = r.json()["data"]["pages"][0]["items"][0]
            assert first["text"] == "Annual Report Summary" and first["font"]["weight"] == 700
        if g == "chars":
            assert r.json()["data"]["pages"][0]["items"][0]["text"] == "A"
    assert counts["blocks"] <= counts["lines"] < counts["words"] < counts["chars"]


def test_text_blocks_errors(client, layout_file):
    r = client.post("/api/extract/text-blocks", json={"file_id": layout_file["file_id"], "granularity": "glyphs"})
    assert r.status_code == 422
    r = client.post("/api/extract/text-blocks", json={"file_id": layout_file["file_id"], "pages": "5-"})
    assert r.status_code == 400


# ---- info ---------------------------------------------------------------------------------


def test_info_get_and_post(client, layout_file):
    r = client.get(f"/api/extract/info/{layout_file['file_id']}")
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["page_count"] == 1 and info["file_size"] == layout_file["size"]
    assert info["pdf_version"] and info["linearized"] is False
    assert info["encrypted"] is False and info["permissions"] is None
    assert info["tagged"] is False and info["language"] is None
    assert info["metadata"]["title"] == "Layout sample" and info["metadata"]["author"] == "Folio tests"
    assert {f["name"] for f in info["fonts"]} == {"Helvetica", "Helvetica-Bold"}
    assert all(f["embedded"] is False for f in info["fonts"])
    assert info["images_count"] == 1
    assert info["forms"]["present"] is False and info["signatures"]["present"] is False
    assert info["standards"] == {"pdfa": None, "pdfua": None, "pdfx": None, "output_intents": False}
    assert info["page_sizes"] == [{"width": 595.0, "height": 842.0, "rotation": 0, "count": 1, "pages": "1"}]
    assert info["has_javascript"] is False and info["attachments_count"] == 0

    r = client.post("/api/extract/info", json={"file_id": layout_file["file_id"]})
    assert r.status_code == 200 and r.json()["data"]["page_count"] == 1


def test_info_rich_document(client):
    doc = pymupdf.open()
    for i in range(3):
        page = doc.new_page(width=612 if i < 2 else 842, height=792 if i < 2 else 595)
        page.insert_text((72, 72), f"Page {i + 1}")
    doc[1].set_rotation(90)
    w = pymupdf.Widget()
    w.field_type, w.field_name, w.rect = pymupdf.PDF_WIDGET_TYPE_TEXT, "name", pymupdf.Rect(72, 100, 272, 120)
    doc[0].add_widget(w)
    s = pymupdf.Widget()
    s.field_type, s.field_name, s.rect = pymupdf.PDF_WIDGET_TYPE_SIGNATURE, "sig", pymupdf.Rect(72, 140, 272, 180)
    doc[0].add_widget(s)
    doc.embfile_add("data.txt", b"hello", filename="data.txt")
    doc[0].add_file_annot((300, 300), b"x", "note.txt")
    doc.set_toc([[1, "Start", 1]])
    xref = doc.pdf_catalog()
    doc.xref_set_key(xref, "Lang", "(fr-FR)")
    doc.xref_set_key(xref, "OpenAction", "<</S/JavaScript/JS(app.alert\\(1\\))>>")
    doc.set_xml_metadata(
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/" pdfaid:part="2" pdfaid:conformance="B"/>'
        "</rdf:RDF></x:xmpmeta>"
    )
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user",
                       permissions=pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_ACCESSIBILITY)  # fmt: skip
    f = upload(client, data, "rich.pdf")
    assert client.get(f"/api/extract/info/{f['file_id']}").status_code == 401
    r = client.get(f"/api/extract/info/{f['file_id']}", params={"password": "user"})
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["page_count"] == 3 and info["language"] == "fr-FR"
    assert info["encrypted"] is True and info["encryption"]["bits"] == 256
    assert info["encryption"]["method"] == "AES-256"
    assert info["permissions"]["print"] is True and info["permissions"]["modify"] is False
    assert info["permissions"]["accessibility"] is True
    assert info["forms"] == {"present": True, "fields": 2, "xfa": False}
    assert info["signatures"] == {"present": True, "fields": 1, "signed": 0}
    assert info["attachments_count"] == 2 and info["outline_items"] == 1
    assert info["has_javascript"] is True
    assert info["standards"]["pdfa"] == "PDF/A-2b"
    sizes = {(s["width"], s["height"], s["rotation"]): s["pages"] for s in info["page_sizes"]}
    assert sizes == {(612.0, 792.0, 0): "1", (792.0, 612.0, 90): "2", (842.0, 595.0, 0): "3"}


def test_info_errors(client):
    assert client.get("/api/extract/info/" + "a" * 32).status_code == 404
    assert client.get("/api/extract/info/not-an-id").status_code == 400
    txt = upload(client, b"hello", "a.txt", "text/plain")
    assert client.post("/api/extract/info", json={"file_id": txt["file_id"]}).status_code == 400


def test_plan_metadata_registered():
    from app import plans

    for tool in ("extract-structure", "extract-tables", "extract-figures", "extract-text-blocks", "pdf-info"):
        assert plans.tool_tier(tool) == "pro"
    assert plans.route_tool("POST", "/api/extract/structure") == "extract-structure"
    assert plans.route_tool("POST", "/api/extract/text-blocks") == "extract-text-blocks"


# ---- rotated pages, damaged files, gating ---------------------------------------------------


def _rotated(data: bytes, rotation: int = 90) -> bytes:
    doc = pymupdf.open(stream=data, filetype="pdf")
    for page in doc:
        page.set_rotation(rotation)
    out = doc.tobytes()
    doc.close()
    return out


def _center_pixel(png: bytes) -> tuple[int, int, int]:
    pix = pymupdf.Pixmap(png)
    return tuple(pix.pixel(pix.width // 2, pix.height // 2))[:3]


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_structure_rotated_page(client, rotation):
    f = upload(client, _rotated(make_layout_pdf(), rotation), "rotated.pdf")
    res = _structure(client, f["file_id"])
    data = res["data"]
    assert data["pages"] == [{"page": 1, "width": 595.0, "height": 842.0, "rotation": rotation}]
    els = data["elements"]
    assert els[0]["type"] == "H1" and els[0]["text"] == "Annual Report Summary"
    tables = [e for e in els if e["type"] == "Table"]
    assert len(tables) == 1
    t = tables[0]["table"]
    assert (t["rows"], t["cols"]) == (3, 3)
    assert [c["text"] for c in t["cells"]][:3] == ["Region", "Q1", "Q2"]
    fig = next(e for e in els if e["type"] == "Figure")
    assert fig["bounds"][0] == pytest.approx(72, abs=1)  # unrotated space
    with zipfile.ZipFile(io.BytesIO(download(client, res["outputs"][0]))) as z:
        png = z.read(fig["figure"]["image_path"])
    assert _center_pixel(png) == (200, 30, 30)  # the image itself, not a blank part of the page
    w, h = fig["figure"]["width"], fig["figure"]["height"]
    assert (w > h) == (rotation == 180)  # 180x120 image: upright as displayed (portrait at 90/270)


def test_tables_and_figures_rotated_page(client):
    f = upload(client, _rotated(make_layout_pdf()), "rotated.pdf")
    for fmt in ("csv", "xlsx", "json"):
        r = client.post("/api/extract/tables", json={"file_id": f["file_id"], "format": fmt})
        assert r.status_code == 200, r.text
        assert r.json()["data"]["tables_count"] == 1, fmt
    grid = r.json()["data"]["tables"][0]["cells"]
    assert [c["text"] for c in grid] == ["Region", "Q1", "Q2", "North", "10", "12", "South", "7", "9"]

    r = client.post("/api/extract/figures", json={"file_id": f["file_id"], "include_vector": False})
    assert r.status_code == 200, r.text
    fig = r.json()["data"]["figures"][0]
    assert fig["page_rotation"] == 90
    with zipfile.ZipFile(io.BytesIO(download(client, r.json()["outputs"][0]))) as z:
        assert _center_pixel(z.read(fig["image_path"])) == (200, 30, 30)

    r = client.post("/api/extract/text-blocks", json={"file_id": f["file_id"], "granularity": "words"})
    pg = r.json()["data"]["pages"][0]
    assert (pg["width"], pg["height"], pg["rotation"]) == (595.0, 842.0, 90)
    title = next(w for w in pg["items"] if w["text"] == "Annual")
    assert title["bounds"][0] == pytest.approx(72, abs=1)

    # the stored file is untouched: info still reports the rotation as displayed
    info = client.get(f"/api/extract/info/{f['file_id']}").json()
    assert info["page_sizes"][0]["rotation"] == 90


def test_structure_tagged_rotated_page(client):
    f = upload(client, _rotated(make_tagged_pdf()), "tagged-rot.pdf")
    data = _structure(client, f["file_id"])["data"]
    assert data["source"]["mode"] == "tagged"
    h1 = data["elements"][0]
    assert h1["text"] == "Tagged Title"
    assert h1["bounds"][0] == pytest.approx(72, abs=2)  # same unrotated space as the layout path
    assert h1["bounds"][1] == pytest.approx(842 - 760 - 24 * 0.9, abs=6)


def test_damaged_pdf_is_400(client):
    f = upload(client, b"%PDF-1.4 garbage garbage", "fake.pdf")
    fid = f["file_id"]
    assert client.get(f"/api/extract/info/{fid}").status_code == 400
    assert client.post("/api/extract/structure", json={"file_id": fid}).status_code == 400
    for ep in ("tables", "figures", "text-blocks", "info"):
        assert client.post(f"/api/extract/{ep}", json={"file_id": fid}).status_code == 400, ep


def test_info_get_password_header(client):
    doc = pymupdf.open(stream=make_pdf(1), filetype="pdf")
    enc = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="own")
    doc.close()
    fid = upload(client, enc, "enc.pdf")["file_id"]
    assert client.get(f"/api/extract/info/{fid}").status_code == 401
    r = client.get(f"/api/extract/info/{fid}", headers={"X-PDF-Password": "pw"})
    assert r.status_code == 200 and r.json()["encrypted"] is True


def test_info_get_is_gated():
    from app import plans

    assert plans.route_tool("GET", "/api/extract/info/{file_id}") == "pdf-info"
    assert plans.route_tool("POST", "/api/extract/info") == "pdf-info"


# ---- structure blocks (viewer Liquid Mode) ---------------------------------------------------


def test_structure_blocks_tagged(client):
    f = upload(client, make_tagged_pdf(), "liquid.pdf")
    r = client.get(f"/api/extract/structure-blocks/{f['file_id']}")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["tagged"] is True and data["mode"] == "tagged" and data["language"] == "en-US"
    assert data["pages"] == [{"page": 1, "width": 595, "height": 842, "rotation": 0}]
    blocks = data["blocks"]
    assert [b["kind"] for b in blocks] == ["heading", "paragraph", "list", "table", "figure"]
    h = blocks[0]
    assert h["text"] == "Tagged Title" and h["level"] == 1 and h["page"] == 1
    assert h["bbox"][1] == pytest.approx(842 - 760 - 24 * 0.9, abs=6)
    assert blocks[1]["text"] == "First tagged paragraph."
    assert blocks[2]["items"] == ["Item one", "Item two"] and blocks[2]["ordered"] is False
    table = blocks[3]
    assert [[c["text"] for c in row] for row in table["rows"]] == [["A1", "B1"], ["A2", "B2"]]
    assert table["rows"][0][0]["header"] is True and table["rows"][1][0]["header"] is False
    assert table["header_rows"] == 1
    fig = blocks[4]
    assert fig["alt"] == "A red square"
    assert fig["bbox"] == pytest.approx([72, 842 - 480, 172, 842 - 400], abs=1)
    assert "Page 1" not in json.dumps(blocks)  # artifacts are skipped
    assert len({b["id"] for b in blocks}) == len(blocks)


def test_structure_blocks_untagged_rotated_and_errors(client, layout_file):
    r = client.get(f"/api/extract/structure-blocks/{layout_file['file_id']}")
    assert r.status_code == 200
    data = r.json()
    assert data["tagged"] is False and data["blocks"] == [] and data["mode"] == "untagged"
    # rotated tagged page: bboxes stay in unrotated space and the rotation is reported
    f = upload(client, _rotated(make_tagged_pdf()), "liquid-rot.pdf")
    rot = client.get(f"/api/extract/structure-blocks/{f['file_id']}").json()
    assert rot["pages"][0]["rotation"] == 90 and rot["blocks"][0]["text"] == "Tagged Title"
    assert client.get(f"/api/extract/structure-blocks/{f['file_id']}", params={"pages": "7"}).status_code == 400
    assert client.get("/api/extract/structure-blocks/" + "0" * 32).status_code == 404
