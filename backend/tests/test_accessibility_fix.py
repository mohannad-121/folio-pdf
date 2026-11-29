from __future__ import annotations

import io

import pikepdf
import pymupdf
import pytest

from .conftest import download, make_pdf, upload

LOREM = (
    "Accessible documents let everyone read them, including people who use screen readers or other "
    "assistive technology. Tags describe the logical structure of every page."
)


def _png(w: int = 120, h: int = 80) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), 0)
    pix.clear_with(90)
    return pix.tobytes("png")


def _report_pdf() -> bytes:
    """A big heading, two body paragraphs and an image."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 90), "Annual Report", fontsize=28)
    page.insert_textbox(pymupdf.Rect(72, 120, 523, 200), LOREM, fontsize=11)
    page.insert_textbox(pymupdf.Rect(72, 220, 523, 300), "Second paragraph. " + LOREM, fontsize=11)
    page.insert_image(pymupdf.Rect(72, 330, 272, 463), stream=_png())
    data = doc.tobytes()
    doc.close()
    return data


def _table_pdf() -> bytes:
    """A heading, a ruled 3x3 table and a bullet list."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 80), "Prices", fontsize=22)
    x0, y0, cw, rh = 72, 110, 140, 24
    rows = [["Item", "Qty", "Price"], ["Apple", "3", "1.20"], ["Pear", "5", "2.40"]]
    for r in range(4):
        page.draw_line((x0, y0 + r * rh), (x0 + 3 * cw, y0 + r * rh))
    for c in range(4):
        page.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + 3 * rh))
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            page.insert_text((x0 + c * cw + 6, y0 + r * rh + 16), val, fontsize=11)
    page.insert_text((72, 230), "Shopping notes follow below in a list.", fontsize=11)
    for i, item in enumerate(["Buy apples", "Buy pears", "Pay at the till"]):
        page.insert_text((80, 260 + i * 16), "•", fontsize=11)
        page.insert_text((92, 260 + i * 16), item, fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def _running_header_pdf(pages: int = 3) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 40), "ACME Corp - Confidential", fontsize=9)
        page.insert_text((72, 120), f"Chapter {i + 1}", fontsize=20)
        page.insert_textbox(pymupdf.Rect(72, 140, 523, 260), LOREM, fontsize=11)
        page.insert_text((280, 810), f"Page {i + 1} of {pages}", fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


def _pix(data: bytes) -> list[bytes]:
    doc = pymupdf.open(stream=data, filetype="pdf")
    out = [p.get_pixmap(dpi=72).samples for p in doc]
    doc.close()
    return out


def _text(data: bytes) -> list[str]:
    doc = pymupdf.open(stream=data, filetype="pdf")
    out = [p.get_text() for p in doc]
    doc.close()
    return out


def _types(nodes: list[dict]) -> list[str]:
    out = []
    for n in nodes:
        out.append(n["type"])
        out.extend(_types(n["children"]))
    return out


def _find(nodes: list[dict], typ: str) -> list[dict]:
    out = []
    for n in nodes:
        if n["type"] == typ:
            out.append(n)
        out.extend(_find(n["children"], typ))
    return out


def _autotag(client, data: bytes, name: str = "doc.pdf", **opts) -> tuple[dict, bytes]:
    f = upload(client, data, name)
    r = client.post("/api/a11y/autotag", json={"file_id": f["file_id"], **opts})
    assert r.status_code == 200, r.text
    res = r.json()
    return res, download(client, res["outputs"][0])


# ---- autotag ---------------------------------------------------------------------------------


def test_autotag_builds_structure_and_keeps_rendering(client):
    src = _report_pdf()
    res, out = _autotag(client, src, "report.pdf", language="en-US")
    data = res["data"]
    assert data["tags_created"]["H1"] == 1
    assert data["tags_created"]["P"] == 2
    assert data["figures"] == 1 and data["figures_without_alt"] == 1
    assert data["title"] == "Annual Report" and data["language"] == "en-US"

    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert bool(pdf.Root.MarkInfo.Marked) is True
        assert str(pdf.Root.Lang) == "en-US"
        assert bool(pdf.Root.ViewerPreferences.DisplayDocTitle) is True
        assert str(pdf.docinfo.Title) == "Annual Report"
        with pdf.open_metadata() as meta:
            assert meta.get("dc:title") == "Annual Report"
        root = pdf.Root.StructTreeRoot
        doc_elem = root.K[0]
        assert str(doc_elem.S) == "/Document"
        kinds = [str(k.S) for k in doc_elem.K]
        assert kinds == ["/H1", "/P", "/P", "/Figure"]
        fig = doc_elem.K[3]
        assert str(fig.Alt) == ""
        assert len(list(fig.A.BBox)) == 4
        # every MCID resolves back to its element through the ParentTree
        page = pdf.pages[0]
        key = int(page.obj.StructParents)
        nums = list(root.ParentTree.Nums)
        arr = nums[nums.index(key) + 1]
        assert arr[0].objgen == doc_elem.K[0].objgen
        content = page.obj.Contents.read_bytes()
        assert b"/H1 <<" in content and b"/Figure <<" in content and b"BDC" in content

    assert _text(out) == _text(src)
    assert _pix(out) == _pix(src)


def test_autotag_refuses_tagged_without_overwrite_and_replaces_with_it(client):
    _res, out = _autotag(client, _report_pdf())
    f = upload(client, out, "tagged.pdf")
    r = client.post("/api/a11y/autotag", json={"file_id": f["file_id"]})
    assert r.status_code == 409
    r = client.post("/api/a11y/autotag", json={"file_id": f["file_id"], "options": {"overwrite_existing_tags": True}})
    assert r.status_code == 200, r.text
    again = download(client, r.json()["outputs"][0])
    with pikepdf.open(io.BytesIO(again)) as pdf:
        content = pdf.pages[0].obj.Contents.read_bytes()
        assert content.count(b"BDC") == content.count(b"EMC")
        assert content.count(b"/MCID 0 ") == 1
    assert _pix(again) == _pix(out)


def test_autotag_tables_lists_and_options(client):
    src = _table_pdf()
    res, out = _autotag(client, src, "table.pdf")
    created = res["data"]["tags_created"]
    assert created.get("Table") == 1 and created.get("TR") == 3
    assert created.get("TH") == 3 and created.get("TD") == 6
    assert created.get("L") == 1 and created.get("LI") == 3 and created.get("Lbl") == 3
    assert _pix(out) == _pix(src)

    plain, _ = _autotag(client, src, "t2.pdf", heading_detection="none", detect_tables=False, detect_lists=False)
    c2 = plain["data"]["tags_created"]
    assert "Table" not in c2 and "L" not in c2 and not any(k.startswith("H") and k[1:].isdigit() for k in c2)


def test_autotag_headers_footers_become_artifacts(client):
    src = _running_header_pdf()
    res, out = _autotag(client, src, "book.pdf")
    assert res["data"]["artifact_sequences"] >= 6
    f = upload(client, out, "book-tagged.pdf")
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    texts = " ".join(n.get("text") or "" for n in _find(tags["tree"], "P"))
    assert "Confidential" not in texts and "of 3" not in texts
    assert tags["untagged_total"] == 0
    assert all(p["artifacts"] >= 2 for p in tags["untagged"])
    assert _pix(out) == _pix(src)


def test_autotag_invalid_language(client):
    f = upload(client, make_pdf(1))
    r = client.post("/api/a11y/autotag", json={"file_id": f["file_id"], "language": "not a tag!"})
    assert r.status_code == 422


# ---- tags tree + editing ---------------------------------------------------------------------


def test_get_tags_and_edit_operations(client):
    _res, out = _autotag(client, _report_pdf(), language="en")
    f = upload(client, out, "tagged.pdf")
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    assert tags["tagged"] and tags["marked"] and tags["language"] == "en"
    doc = tags["tree"][0]
    assert doc["type"] == "Document" and doc["id"] == "0"
    h1 = doc["children"][0]
    assert h1["type"] == "H1" and h1["page"] == 1 and "Annual Report" in h1["text"]
    assert h1["mcids"] and h1["bbox"][1] < 100
    para = doc["children"][1]
    assert para["type"] == "P" and para["bbox"][1] > h1["bbox"][1]

    ops = [
        {"op": "retype", "id": h1["id"], "type": "H2"},
        {"op": "set-title", "id": para["id"], "value": "Intro"},
        {"op": "set-lang", "id": para["id"], "lang": "fr-FR"},
        {"op": "set-actual-text", "id": para["id"], "actual_text": "Replacement"},
        {"op": "set-expansion", "id": para["id"], "expansion": "Expanded"},
        {"op": "rename", "id": doc["children"][2]["id"], "type": "Body", "role": "P"},
        {"op": "add-child", "parent": "0", "type": "Sect", "index": 0, "key": "sec", "title": "Section 1"},
        {"op": "move", "id": h1["id"], "parent": "new:sec"},
    ]
    r = client.post("/api/a11y/tags/edit", json={"file_id": f["file_id"], "ops": ops})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["created"][0]["id"] == "0.0"
    g = upload(client, download(client, r.json()["outputs"][0]), "edited.pdf")
    t2 = client.get(f"/api/a11y/tags/{g['file_id']}").json()
    doc2 = t2["tree"][0]
    sect = doc2["children"][0]
    assert sect["type"] == "Sect" and sect["title"] == "Section 1"
    assert sect["children"][0]["type"] == "H2"
    p2 = doc2["children"][1]
    assert p2["title"] == "Intro" and p2["lang"] == "fr-FR" and p2["actual_text"] == "Replacement"
    assert p2["expansion"] == "Expanded"
    assert doc2["children"][2]["type"] == "Body" and doc2["children"][2]["role"] == "P"
    assert t2["role_map"] == {"Body": "P"}

    # delete (unwrap) the Sect: its heading moves up into the Document
    ops_json = '[{"op": "delete", "id": "0.0"}]'
    r = client.post("/api/a11y/tags/edit", json={"file_id": g["file_id"], "ops_json": ops_json})
    assert r.status_code == 200, r.text
    h = upload(client, download(client, r.json()["outputs"][0]), "unwrapped.pdf")
    t3 = client.get(f"/api/a11y/tags/{h['file_id']}").json()
    assert [c["type"] for c in t3["tree"][0]["children"]][:2] == ["H2", "P"]
    assert t3["tree"][0]["children"][0]["mcids"]  # content still tagged

    # errors
    def edit(op: dict) -> int:
        return client.post("/api/a11y/tags/edit", json={"file_id": h["file_id"], "ops": [op]}).status_code

    assert edit({"op": "retype", "id": "0.0", "type": "Bogus"}) == 422
    assert edit({"op": "set-alt", "id": "9.9", "alt": "x"}) == 404
    loop = client.post(
        "/api/a11y/tags/edit", json={"file_id": h["file_id"], "ops": [{"op": "move", "id": "0", "parent": "0.0"}]}
    )
    assert loop.status_code == 422
    assert client.post("/api/a11y/tags/edit", json={"file_id": h["file_id"]}).status_code == 422


def test_post_tags_and_untagged_counts(client):
    f = upload(client, make_pdf(2))
    r = client.post("/api/a11y/tags", json={"file_id": f["file_id"]})
    assert r.status_code == 200
    d = r.json()["data"]
    assert d["tagged"] is False and d["tree"] == []
    assert d["untagged_total"] >= 4 and d["untagged"][0]["untagged"] >= 2
    assert client.get("/api/a11y/tags/" + "0" * 32).status_code == 404


# ---- reading order ---------------------------------------------------------------------------


def test_reading_order_get_set_and_auto(client):
    _res, out = _autotag(client, _report_pdf())
    f = upload(client, out, "tagged.pdf")
    ro = client.get(f"/api/a11y/reading-order/{f['file_id']}/1").json()
    ids = [e["id"] for e in ro["elements"]]
    assert [e["type"] for e in ro["elements"]] == ["H1", "P", "P", "Figure"]
    assert all(e["bbox"] for e in ro["elements"])

    new = [ids[3], ids[0], ids[2], ids[1]]
    r = client.post("/api/a11y/reading-order", json={"file_id": f["file_id"], "page": 1, "order": new})
    assert r.status_code == 200, r.text
    g = upload(client, download(client, r.json()["outputs"][0]), "reordered.pdf")
    ro2 = client.get(f"/api/a11y/reading-order/{g['file_id']}/1").json()
    assert [e["type"] for e in ro2["elements"]] == ["Figure", "H1", "P", "P"]
    assert "Second paragraph" in ro2["elements"][2]["text"]

    r = client.post("/api/a11y/reading-order/auto", json={"file_id": g["file_id"], "strategy": "ltr-ttb"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["pages_changed"] == [1]
    h = upload(client, download(client, r.json()["outputs"][0]), "auto.pdf")
    ro3 = client.get(f"/api/a11y/reading-order/{h['file_id']}/1").json()
    assert [e["type"] for e in ro3["elements"]] == ["H1", "P", "P", "Figure"]

    bad = client.post("/api/a11y/reading-order", json={"file_id": f["file_id"], "page": 1, "order": ["nope"]})
    assert bad.status_code == 422
    assert client.get(f"/api/a11y/reading-order/{f['file_id']}/9").status_code == 404
    untagged = upload(client, make_pdf(1))
    assert client.post("/api/a11y/reading-order/auto", json={"file_id": untagged["file_id"]}).status_code == 422


def test_reading_order_two_columns():
    from app.tools.accessibility_fix import _order

    R = pymupdf.Rect
    title = R(50, 40, 545, 70)
    left = [R(50, 100, 290, 160), R(50, 170, 290, 230)]
    right = [R(310, 100, 545, 160), R(310, 170, 545, 230)]
    footer = R(50, 780, 545, 800)
    items = [footer, right[1], left[1], right[0], title, left[0]]
    col = _order(items, "column", lambda r: r)
    assert col == [title, left[0], left[1], right[0], right[1], footer]
    row = _order(items, "row", lambda r: r)
    assert row == [title, left[0], right[0], left[1], right[1], footer]


# ---- figures / alt text ----------------------------------------------------------------------


def test_alt_text_set_and_read_back(client):
    _res, out = _autotag(client, _report_pdf())
    f = upload(client, out, "tagged.pdf")
    figs = client.get(f"/api/a11y/figures/{f['file_id']}").json()
    assert figs["without_alt"] == 1 and len(figs["figures"]) == 1
    fig = figs["figures"][0]
    assert fig["tagged"] and fig["page"] == 1 and fig["thumbnail"].startswith("data:image/png;base64,")
    assert abs(fig["bbox"][0] - 72) < 1 and abs(fig["bbox"][1] - 330) < 2

    items = [{"id": fig["id"], "alt": "Revenue chart"}]
    r = client.post("/api/a11y/alt-text", json={"file_id": f["file_id"], "items": items})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["updated"] == 1
    g = upload(client, download(client, r.json()["outputs"][0]), "alt.pdf")
    figs2 = client.post("/api/a11y/figures", json={"file_id": g["file_id"]}).json()["data"]
    assert figs2["without_alt"] == 0 and figs2["figures"][0]["alt"] == "Revenue chart"
    assert "thumbnail" not in figs2["figures"][0]

    # decorative -> artifact: the Figure tag disappears, the picture stays
    r = client.post("/api/a11y/alt-text", json={"file_id": g["file_id"], "alt_lines": "decorative"})
    assert r.status_code == 200, r.text
    dec = download(client, r.json()["outputs"][0])
    h = upload(client, dec, "dec.pdf")
    tags = client.get(f"/api/a11y/tags/{h['file_id']}").json()
    assert "Figure" not in _types(tags["tree"])
    assert tags["untagged_total"] == 0
    assert _pix(dec) == _pix(out)
    assert client.get(f"/api/a11y/figures/{h['file_id']}").json()["figures"] == []


def test_alt_text_tags_untagged_image(client):
    _res, out = _autotag(client, _report_pdf(), tag_figures=False)
    # tag_figures=False marks images as artifacts; build an untagged image on a tagged doc instead
    doc = pymupdf.open(stream=out, filetype="pdf")
    doc[0].insert_image(pymupdf.Rect(300, 330, 400, 400), stream=_png(50, 30))
    mixed = doc.tobytes()
    doc.close()
    f = upload(client, mixed, "mixed.pdf")
    figs = client.get(f"/api/a11y/figures/{f['file_id']}?thumbnails=false").json()["figures"]
    untagged = [x for x in figs if not x["tagged"]]
    assert len(untagged) == 1 and untagged[0]["id"].startswith("img:1:")
    r = client.post(
        "/api/a11y/alt-text",
        json={"file_id": f["file_id"], "items": [{"page": 1, "xref": untagged[0]["xref"], "alt": "Small logo"}]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["created_figures"] == 1
    res_pdf = download(client, r.json()["outputs"][0])
    g = upload(client, res_pdf, "fixed.pdf")
    figs2 = client.get(f"/api/a11y/figures/{g['file_id']}").json()["figures"]
    assert [(x["tagged"], x["alt"]) for x in figs2] == [(True, "Small logo")]
    tags = client.get(f"/api/a11y/tags/{g['file_id']}").json()
    assert tags["untagged_total"] == 0
    assert _pix(res_pdf) == _pix(mixed)

    assert client.post("/api/a11y/alt-text", json={"file_id": g["file_id"]}).status_code == 422
    items = [{"id": "img:1:99999", "alt": "x"}]
    bad = client.post("/api/a11y/alt-text", json={"file_id": g["file_id"], "items": items})
    assert bad.status_code == 404


# ---- tables ----------------------------------------------------------------------------------


def _manual_table_pdf() -> bytes:
    """A tagged 3x3 table built by hand: Table > TR > TD with one MCID per cell."""
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    for r in range(3):
        for c in range(3):
            page.insert_text((40 + c * 100, 60 + r * 30), f"R{r}C{c}", fontsize=10)
    raw = doc.tobytes()
    doc.close()
    pdf = pikepdf.open(io.BytesIO(raw))
    pg = pdf.pages[0]
    ops = list(pikepdf.parse_content_stream(pg))
    out, mcid = [], 0
    bdc, emc = pikepdf.Operator("BDC"), pikepdf.Operator("EMC")
    for ins in ops:
        if str(ins.operator) in ("TJ", "Tj"):
            out.append(pikepdf.ContentStreamInstruction([pikepdf.Name("/TD"), pikepdf.Dictionary(MCID=mcid)], bdc))
            out.append(ins)
            out.append(pikepdf.ContentStreamInstruction([], emc))
            mcid += 1
        else:
            out.append(ins)
    pg.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(out))
    root = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot))
    table = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Table, P=root))
    rows, cells = [], []
    for r in range(3):
        tr = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.TR, P=table))
        tds = []
        for c in range(3):
            td = pdf.make_indirect(
                pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.TD, P=tr, Pg=pg.obj, K=r * 3 + c)
            )
            tds.append(td)
            cells.append(td)
        tr.K = pikepdf.Array(tds)
        rows.append(tr)
    table.K = pikepdf.Array(rows)
    root.K = pikepdf.Array([table])
    pg.obj.StructParents = 0
    root.ParentTree = pdf.make_indirect(pikepdf.Dictionary(Nums=pikepdf.Array([0, pikepdf.Array(cells)])))
    root.ParentTreeNextKey = 1
    pdf.Root.StructTreeRoot = root
    pdf.Root.MarkInfo = pikepdf.Dictionary(Marked=True)
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_table_headers_convert_td_to_th(client):
    f = upload(client, _manual_table_pdf(), "table.pdf")
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    table = tags["tree"][0]
    assert table["type"] == "Table" and _types(table["children"]).count("TD") == 9
    r = client.post(
        "/api/a11y/tables/headers",
        json={"file_id": f["file_id"], "table_id": table["id"], "header_rows": 1, "header_cols": 1},
    )
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["rows"] == 3 and d["columns"] == 3 and d["header_cells"] == 5 and d["data_cells"] == 4
    out = download(client, r.json()["outputs"][0])
    with pikepdf.open(io.BytesIO(out)) as pdf:
        table_obj = pdf.Root.StructTreeRoot.K[0]
        grid = [[c for c in tr.K] for tr in table_obj.K]
        assert [str(c.S) for c in grid[0]] == ["/TH", "/TH", "/TH"]
        assert [str(row[0].S) for row in grid] == ["/TH", "/TH", "/TH"]
        assert str(grid[1][1].S) == "/TD"
        assert str(grid[0][1].A.Scope) == "/Column" and str(grid[1][0].A.Scope) == "/Row"
        assert str(grid[0][0].A.Scope) == "/Both"
        headers = [str(h) for h in grid[1][1].A.Headers]
        assert str(grid[0][1].ID) in headers and str(grid[1][0].ID) in headers
        assert str(grid[0][1].A.O) == "/Table"
        names = list(pdf.Root.StructTreeRoot.IDTree.Names)
        assert len(names) == 10

    g = upload(client, out, "th.pdf")
    t2 = client.get(f"/api/a11y/tags/{g['file_id']}").json()
    cell_id = t2["tree"][0]["children"][1]["children"][1]["id"]
    r = client.post("/api/a11y/tables/spans", json={"file_id": g["file_id"], "cell_id": cell_id, "colspan": 2})
    assert r.status_code == 200, r.text
    with pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0]))) as pdf:
        cell = pdf.Root.StructTreeRoot.K[0].K[1].K[1]
        assert int(cell.A.ColSpan) == 2 and "/RowSpan" not in cell.A
    bad = client.post("/api/a11y/tables/spans", json={"file_id": g["file_id"], "cell_id": "0", "colspan": 2})
    assert bad.status_code == 422
    bad = client.post("/api/a11y/tables/headers", json={"file_id": g["file_id"], "table_id": "0.0"})
    assert bad.status_code == 422


def test_table_headers_on_autotagged_table(client):
    _res, out = _autotag(client, _table_pdf(), "t.pdf")
    f = upload(client, out, "tagged-table.pdf")
    r = client.post("/api/a11y/tables/headers", json={"file_id": f["file_id"], "table_index": 1, "header_rows": 1})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["header_cells"] == 3 and r.json()["data"]["data_cells"] == 6
    assert client.post("/api/a11y/tables/headers", json={"file_id": f["file_id"], "table_index": 5}).status_code == 404


# ---- artifacts / links / document / remove ---------------------------------------------------


def test_artifacts_headers_footers_on_tagged_and_untagged(client):
    src = _running_header_pdf()
    # untagged: header/footer text is wrapped in /Artifact
    f = upload(client, src, "plain.pdf")
    r = client.post("/api/a11y/artifacts", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["untagged_content_marked"] == 6
    out = download(client, r.json()["outputs"][0])
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert b"/Pagination" in pdf.pages[0].obj.Contents.read_bytes()
    assert _pix(out) == _pix(src)

    # tagged without header detection: tagged header text gets converted into artifacts
    _res, tagged = _autotag(client, src, "t.pdf", mark_headers_footers_as_artifacts=False)
    g = upload(client, tagged, "tagged.pdf")
    before = client.get(f"/api/a11y/tags/{g['file_id']}").json()
    assert "Confidential" in " ".join(n.get("text") or "" for n in _find(before["tree"], "P"))
    r = client.post("/api/a11y/artifacts", json={"file_id": g["file_id"], "regions": "headers-footers"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["tagged_content_marked"] == 6
    h = upload(client, download(client, r.json()["outputs"][0]), "art.pdf")
    after = client.get(f"/api/a11y/tags/{h['file_id']}").json()
    assert "Confidential" not in " ".join(n.get("text") or "" for n in _find(after["tree"], "P"))
    assert after["untagged_total"] == 0

    # explicit region on page 1 covering the chapter heading
    r = client.post(
        "/api/a11y/artifacts",
        json={"file_id": f["file_id"], "mode": "regions", "regions": [{"page": 1, "rect": [60, 95, 400, 130]}]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["untagged_content_marked"] == 1
    assert client.post("/api/a11y/artifacts", json={"file_id": f["file_id"], "mode": "regions"}).status_code == 422


def test_links_alt(client):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Visit our website for details", fontsize=12)
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 88, 250, 104), "uri": "https://example.com"})
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(300, 300, 350, 320), "uri": "https://example.org"})
    src = doc.tobytes()
    doc.close()
    _res, tagged = _autotag(client, src, "links.pdf")
    f = upload(client, tagged, "tagged-links.pdf")
    links = client.get(f"/api/a11y/links/{f['file_id']}").json()["links"]
    assert len(links) == 2 and all(lk["tagged"] for lk in links)
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    link_nodes = _find(tags["tree"], "Link")
    assert len(link_nodes) == 2 and any(n["annotations"] for n in link_nodes)
    p = _find(tags["tree"], "P")[0]
    assert any(c["type"] == "Link" for c in p["children"])  # the covered link nests in its paragraph

    body = {"file_id": f["file_id"], "xref": links[0]["xref"], "alt": "Our website"}
    r = client.post("/api/a11y/links/alt", json=body)
    assert r.status_code == 200, r.text
    g = upload(client, download(client, r.json()["outputs"][0]), "l2.pdf")
    l2 = client.get(f"/api/a11y/links/{g['file_id']}").json()["links"]
    assert l2[0]["contents"] == "Our website"
    t2 = client.get(f"/api/a11y/tags/{g['file_id']}").json()
    assert "Our website" in [n["alt"] for n in _find(t2["tree"], "Link")]

    r = client.post("/api/a11y/links/alt", json={"file_id": g["file_id"], "auto": True})
    assert r.status_code == 200 and r.json()["data"]["links_updated"] == 1
    h = upload(client, download(client, r.json()["outputs"][0]), "l3.pdf")
    l3 = client.get(f"/api/a11y/links/{h['file_id']}").json()["links"]
    assert l3[1]["contents"] == "Link to https://example.org" and l3[0]["contents"] == "Our website"
    body = {"file_id": h["file_id"], "xref": 99999, "alt": "x"}
    assert client.post("/api/a11y/links/alt", json=body).status_code == 404
    assert client.post("/api/a11y/links/alt", json={"file_id": h["file_id"]}).status_code == 422


def test_document_properties(client):
    f = upload(client, make_pdf(2))
    r = client.post(
        "/api/a11y/document",
        json={"file_id": f["file_id"], "title": "My Title", "lang": "de-DE", "author": "Ada", "subject": "Testing",
              "keywords": "a11y, pdf", "tab_order": "structure"},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["data"]["title"] == "My Title" and r.json()["warnings"]
    out = download(client, r.json()["outputs"][0])
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert str(pdf.Root.Lang) == "de-DE"
        assert bool(pdf.Root.ViewerPreferences.DisplayDocTitle)
        assert str(pdf.docinfo.Title) == "My Title" and str(pdf.docinfo.Author) == "Ada"
        assert all(str(p.obj.Tabs) == "/S" for p in pdf.pages)
        with pdf.open_metadata() as meta:
            assert meta["dc:title"] == "My Title"
    assert client.post("/api/a11y/document", json={"file_id": f["file_id"], "lang": "??"}).status_code == 422


def test_remove_tags_clears_everything(client):
    src = _report_pdf()
    _res, tagged = _autotag(client, src)
    f = upload(client, tagged, "tagged.pdf")
    r = client.post("/api/a11y/remove-tags", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["had_tags"] is True
    out = download(client, r.json()["outputs"][0])
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert "/StructTreeRoot" not in pdf.Root and "/MarkInfo" not in pdf.Root
        assert "/StructParents" not in pdf.pages[0].obj
        content = pdf.pages[0].obj.Contents.read_bytes()
        assert b"BDC" not in content and b"BMC" not in content and b"EMC" not in content
    assert _pix(out) == _pix(src)
    g = upload(client, out, "clean.pdf")
    assert client.get(f"/api/a11y/tags/{g['file_id']}").json()["tagged"] is False


def test_encrypted_input_needs_password(client):
    doc = pymupdf.open(stream=_report_pdf(), filetype="pdf")
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="owner")
    doc.close()
    f = upload(client, data, "locked.pdf")
    assert client.post("/api/a11y/autotag", json={"file_id": f["file_id"]}).status_code == 401
    r = client.post("/api/a11y/autotag", json={"file_id": f["file_id"], "password": "pw"})
    assert r.status_code == 200, r.text
    out = download(client, r.json()["outputs"][0])
    with pikepdf.open(io.BytesIO(out), password="pw") as pdf:
        assert pdf.is_encrypted and "/StructTreeRoot" in pdf.Root


# ---- harder layouts ----------------------------------------------------------------------------


def test_autotag_tags_inside_nested_form_xobjects(client):
    """``show_pdf_page`` puts the whole page in nested form XObjects: tags go inside them (MCR /Stm)."""
    src_doc = pymupdf.open(stream=_report_pdf(), filetype="pdf")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.show_pdf_page(page.rect, src_doc, 0)
    src = doc.tobytes()
    res, out = _autotag(client, src, "placed.pdf")
    assert res["data"]["tags_created"] == {"Figure": 1, "H1": 1, "P": 2}
    with pikepdf.open(io.BytesIO(out)) as pdf:
        h1 = pdf.Root.StructTreeRoot.K[0].K[0]
        mcr = h1.K[0]
        assert str(mcr.Type) == "/MCR" and "/Stm" in mcr and "/StructParents" in mcr.Stm
    f = upload(client, out, "placed-tagged.pdf")
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    assert tags["untagged_total"] == 0
    assert _find(tags["tree"], "H1")[0]["bbox"] is not None
    assert _pix(out) == _pix(src)


def test_autotag_rotated_page_and_split_bullet_operators(client):
    doc = pymupdf.open(stream=_report_pdf(), filetype="pdf")
    doc[0].set_rotation(90)
    rotated = doc.tobytes()
    res, out = _autotag(client, rotated, "rot.pdf")
    assert res["data"]["tags_created"]["H1"] == 1 and res["data"]["tags_created"]["P"] == 2
    assert _pix(out) == _pix(rotated)

    # the bullet and the item text share one extracted span but are painted by separate operators
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Intro text line for the body.", fontsize=11)
    xref = page.get_contents()[0]
    extra = (
        b"\nq BT /helv 11 Tf 80 700 Td (\x95 ) Tj 12 0 Td (Buy apples) Tj ET Q"
        b"\nq BT /helv 11 Tf 80 684 Td (\x95 ) Tj 12 0 Td (Buy pears) Tj ET Q\n"
    )
    doc.update_stream(xref, doc.xref_stream(xref) + extra)
    bullets = doc.tobytes()
    res, out = _autotag(client, bullets, "bullets.pdf")
    created = res["data"]["tags_created"]
    assert created["L"] == 1 and created["LI"] == 2 and created["Lbl"] == 2 and created["LBody"] == 2
    with pikepdf.open(io.BytesIO(out)) as pdf:
        content = pdf.pages[0].obj.Contents.read_bytes()
        assert b"/Lbl <<" in content and b"/LBody <<" in content
    assert _pix(out) == _pix(bullets)


def test_autotag_satisfies_the_accessibility_audit(client):
    f = upload(client, _report_pdf(), "report.pdf")
    audit = client.post("/api/review/accessibility", json={"file_id": f["file_id"]})
    if audit.status_code in (404, 405):  # tool modules are optional; the audit lives in review.py
        pytest.skip("review module (accessibility audit) is not registered")
    before = audit.json()["data"]
    r = client.post("/api/a11y/autotag", json={"file_id": f["file_id"], "language": "en-GB"})
    g = upload(client, download(client, r.json()["outputs"][0]), "tagged.pdf")
    r = client.post("/api/a11y/alt-text", json={"file_id": g["file_id"], "alt_lines": "Bar chart of revenue"})
    assert r.status_code == 200, r.text
    h = upload(client, download(client, r.json()["outputs"][0]), "done.pdf")
    after = client.post("/api/review/accessibility", json={"file_id": h["file_id"]}).json()["data"]
    status = {c["id"]: c["status"] for c in after["checks"]}
    assert status["tagged"] == status["language"] == status["title"] == status["alt_text"] == "pass"
    assert after["score"] > before["score"]


def test_alt_text_marks_untagged_image_decorative(client):
    _res, out = _autotag(client, _report_pdf())
    doc = pymupdf.open(stream=out, filetype="pdf")
    doc[0].insert_image(pymupdf.Rect(300, 330, 400, 400), stream=_png(50, 30))
    mixed = doc.tobytes()
    doc.close()
    f = upload(client, mixed, "mixed.pdf")
    figs = client.get(f"/api/a11y/figures/{f['file_id']}?thumbnails=false").json()["figures"]
    img = next(x for x in figs if not x["tagged"])
    items = [{"id": img["id"], "decorative": True}]
    r = client.post("/api/a11y/alt-text", json={"file_id": f["file_id"], "items": items})
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"updated": 0, "created_figures": 0, "decorative": 1}
    res_pdf = download(client, r.json()["outputs"][0])
    g = upload(client, res_pdf, "dec.pdf")
    tags = client.get(f"/api/a11y/tags/{g['file_id']}").json()
    assert tags["untagged_total"] == 0 and _types(tags["tree"]).count("Figure") == 1
    assert _pix(res_pdf) == _pix(mixed)


# ---- form XObject content, numbered headings, shared marker operators -------------------------


def _placed_form_pdf() -> bytes:
    """Page-level title + paragraph, an imported page (form XObject with heading, paragraph, image), and a
    closing page-level paragraph: page and form both use MCID 2 after auto-tag."""
    src = pymupdf.open()
    sp = src.new_page(width=400, height=400)
    sp.insert_text((20, 40), "Form Heading", fontsize=24)
    sp.insert_textbox(pymupdf.Rect(20, 60, 380, 200), LOREM, fontsize=11)
    sp.insert_image(pymupdf.Rect(20, 220, 220, 350), stream=_png())
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 60), "Page Level Title", fontsize=30)
    p.insert_textbox(pymupdf.Rect(72, 80, 520, 160), "Page level paragraph. " + LOREM, fontsize=11)
    p.show_pdf_page(pymupdf.Rect(72, 300, 472, 700), src, 0)
    p.insert_textbox(pymupdf.Rect(72, 720, 520, 800), "Closing page paragraph. " + LOREM, fontsize=11)
    data = doc.tobytes()
    doc.close()
    src.close()
    return data


def _texts(nodes: list[dict]) -> str:
    out = []
    for n in nodes:
        out.append(n.get("text") or "")
        out.append(_texts(n["children"]))
    return " ".join(out)


def _form_of_first_mcr(pdf: pikepdf.Pdf):
    stack = list(pdf.Root.StructTreeRoot.K[0].K)
    while stack:
        e = stack.pop(0)
        for k in e.K if isinstance(e.K, pikepdf.Array) else [e.K]:
            if isinstance(k, pikepdf.Dictionary) and "/Stm" in k:
                return k.Stm
            if isinstance(k, pikepdf.Dictionary) and "/S" in k:
                stack.append(k)
    return None


def test_decorative_figure_inside_form_leaves_page_content_alone(client):
    _res, tagged = _autotag(client, _placed_form_pdf(), "placed.pdf")
    f = upload(client, tagged, "placed-tagged.pdf")
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    fig = _find(tags["tree"], "Figure")[0]
    assert fig["mcids"] and all("form_xref" in m for m in fig["mcids"])
    closing = [n for n in _find(tags["tree"], "P") if "Closing" in (n.get("text") or "")]
    assert closing

    items = [{"id": fig["id"], "decorative": True}]
    r = client.post("/api/a11y/alt-text", json={"file_id": f["file_id"], "items": items})
    assert r.status_code == 200, r.text
    out = download(client, r.json()["outputs"][0])
    g = upload(client, out, "dec.pdf")
    after = client.get(f"/api/a11y/tags/{g['file_id']}").json()
    assert "Figure" not in _types(after["tree"])
    assert "Closing page paragraph" in _texts(after["tree"])
    assert after["untagged_total"] == 0
    with pikepdf.open(io.BytesIO(out)) as pdf:
        page_bdc = [i for i in pikepdf.parse_content_stream(pdf.pages[0]) if str(i.operator) == "BDC"]
        assert not any(str(i.operands[0]) == "/Artifact" for i in page_bdc)
        form = _form_of_first_mcr(pdf)
        assert form is not None and b"/Artifact" in form.read_bytes()
    assert _pix(out) == _pix(tagged)


def test_region_artifacts_inside_tagged_form(client):
    _res, tagged = _autotag(client, _placed_form_pdf(), "placed.pdf")
    f = upload(client, tagged, "placed-tagged.pdf")
    # covers the imported image only (form 20..220 x 220..350, placed into 72..472 x 300..700)
    regions = [{"page": 1, "rect": [72, 500, 300, 700]}]
    r = client.post("/api/a11y/artifacts", json={"file_id": f["file_id"], "regions": regions})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["untagged_content_marked"] == 0 and data["tagged_content_marked"] >= 1
    out = download(client, r.json()["outputs"][0])
    with pikepdf.open(io.BytesIO(out)) as pdf:
        ops = list(pikepdf.parse_content_stream(pdf.pages[0]))
        assert not any(str(i.operator) == "BDC" and str(i.operands[0]) == "/Artifact" for i in ops)
    g = upload(client, out, "art.pdf")
    after = client.get(f"/api/a11y/tags/{g['file_id']}").json()
    assert "Figure" not in _types(after["tree"])
    assert "Form Heading" in _texts(after["tree"]) and "Closing page paragraph" in _texts(after["tree"])
    assert _pix(out) == _pix(tagged)


def test_artifacts_rejects_empty_regions(client):
    f = upload(client, make_pdf(1))
    r = client.post("/api/a11y/artifacts", json={"file_id": f["file_id"], "mode": "regions", "regions": []})
    assert r.status_code == 422


def test_numbered_chapter_titles_in_top_margin_stay_headings(client):
    doc = pymupdf.open()
    for i in range(5):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 40), f"Running header - page {i + 1}", fontsize=9)
        page.insert_text((72, 72), f"Chapter {i + 1}", fontsize=24)
        page.insert_textbox(pymupdf.Rect(72, 100, 523, 300), LOREM, fontsize=11)
    src = doc.tobytes()
    res, out = _autotag(client, src, "chapters.pdf")
    assert res["data"]["headings"] == 5
    f = upload(client, out, "chapters-tagged.pdf")
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    heads = " ".join(n.get("text") or "" for n in _find(tags["tree"], "H1"))
    assert all(f"Chapter {i + 1}" in heads for i in range(5))
    assert "Running header" not in _texts(tags["tree"])  # the body-size numbered header is still an artifact
    assert _pix(out) == _pix(src)


def test_list_marker_sharing_an_operator_gets_its_own_lbl(client):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Steps to follow when you open a document in the viewer.", fontsize=11)
    for i, s in enumerate(["Open the file", "Pick a tool", "Save the result"]):
        page.insert_text((72, 140 + 18 * i), f"{i + 1}. {s}", fontsize=11)
    src = doc.tobytes()
    res, out = _autotag(client, src, "steps.pdf")
    created = res["data"]["tags_created"]
    assert created.get("L") == 1 and created.get("LI") == 3 and created.get("Lbl") == 3, created
    f = upload(client, out, "steps-tagged.pdf")
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    lbls = [(n.get("text") or "").strip() for n in _find(tags["tree"], "Lbl")]
    assert lbls == ["1.", "2.", "3."]
    bodies = [n.get("text") or "" for n in _find(tags["tree"], "LBody")]
    assert "Open the file" in bodies[0] and not bodies[0].strip().startswith("1.")
    assert _pix(out) == _pix(src)
    assert _text(out) == _text(src)


def test_form_painted_twice_keeps_inner_headings(client):
    src_doc = pymupdf.open()
    sp = src_doc.new_page(width=400, height=300)
    sp.insert_text((20, 40), "Heading In Form", fontsize=24)
    sp.insert_textbox(pymupdf.Rect(20, 60, 380, 200), LOREM, fontsize=11)
    doc = pymupdf.open()
    page = doc.new_page()
    page.show_pdf_page(pymupdf.Rect(72, 60, 472, 360), src_doc, 0)
    page.show_pdf_page(pymupdf.Rect(72, 420, 472, 720), src_doc, 0)
    src = doc.tobytes()
    res, out = _autotag(client, src, "twice.pdf")
    created = res["data"]["tags_created"]
    assert created.get("H1") == 2 and created.get("P") == 2, created
    f = upload(client, out, "twice-tagged.pdf")
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    assert tags["untagged_total"] == 0
    assert _pix(out) == _pix(src)


def test_alt_text_on_untagged_pdf_marks_it_tagged(client):
    f = upload(client, _report_pdf(), "plain.pdf")
    figs = client.post("/api/a11y/figures", json={"file_id": f["file_id"]}).json()["data"]["figures"]
    assert figs[0]["number"] == 1 and not figs[0]["tagged"]
    items = [{"id": figs[0]["id"], "alt": "Box"}]
    r = client.post("/api/a11y/alt-text", json={"file_id": f["file_id"], "items": items})
    assert r.status_code == 200, r.text
    out = download(client, r.json()["outputs"][0])
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert bool(pdf.Root.MarkInfo.Marked) is True


def test_untagged_image_inside_form_listed_and_tagged(client):
    src_doc = pymupdf.open(stream=_report_pdf(), filetype="pdf")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.show_pdf_page(page.rect, src_doc, 0)
    src = doc.tobytes()
    f = upload(client, src, "placed.pdf")
    figs = client.get(f"/api/a11y/figures/{f['file_id']}?thumbnails=false").json()["figures"]
    nested = [x for x in figs if x["id"].startswith("fimg:")]
    assert len(nested) == 1 and nested[0]["xref"]
    r = client.post("/api/a11y/alt-text", json={"file_id": f["file_id"], "alt_lines": "Grey box"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["created_figures"] == 1
    out = download(client, r.json()["outputs"][0])
    g = upload(client, out, "placed-alt.pdf")
    after = client.get(f"/api/a11y/figures/{g['file_id']}?thumbnails=false").json()["figures"]
    assert len(after) == 1 and after[0]["tagged"] and after[0]["alt"] == "Grey box"
    assert after[0]["bbox"] is not None
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert bool(pdf.Root.MarkInfo.Marked) is True
        assert _form_of_first_mcr(pdf) is not None
    assert _pix(out) == _pix(src)
    bad = client.post("/api/a11y/alt-text", json={"file_id": f["file_id"], "items": [{"id": "fimg:1:99999:3"}]})
    assert bad.status_code == 404


def test_get_reports_are_plan_gated():
    from app import plans

    assert plans.route_tool("GET", "/api/a11y/tags/{file_id}") == "a11y-tags"
    assert plans.route_tool("GET", "/api/a11y/figures/{file_id}") == "a11y-figures"
    assert plans.route_tool("GET", "/api/a11y/reading-order/{file_id}/{page}") == "a11y-reading-order"
    assert plans.route_tool("POST", "/api/a11y/tables/spans") == "a11y-table-spans"


# ---- tag region / associate ---------------------------------------------------------------------


def _plain_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 90), "Big Title", fontsize=26)
    page.insert_text((72, 150), "First body line of text.", fontsize=11)
    page.insert_text((72, 166), "Second body line of text.", fontsize=11)
    page.insert_text((72, 400), "Stray footnote text.", fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


def _edit(client, file_id: str, ops: list[dict]):
    return client.post("/api/a11y/tags/edit", json={"file_id": file_id, "ops": ops})


def _edited(client, r) -> tuple[dict, dict]:
    assert r.status_code == 200, r.text
    out = download(client, r.json()["outputs"][0])
    g = upload(client, out, "edited.pdf")
    return g, client.get(f"/api/a11y/tags/{g['file_id']}").json()


def test_tag_region_tags_untagged_page_and_associate(client):
    src = _plain_pdf()
    f = upload(client, src, "plain.pdf")
    before = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    assert not before["tagged"] and before["untagged_total"] == 4
    r = _edit(
        client,
        f["file_id"],
        [
            {"op": "tag-region", "page": 1, "rect": [60, 120, 400, 175], "type": "P", "key": "p"},
            {"op": "tag-region", "page": 1, "rect": [60, 55, 400, 100], "type": "H1", "key": "h"},
        ],
    )
    g, tags = _edited(client, r)
    assert r.json()["data"]["region"]["wrapped"] == 3
    doc = tags["tree"][0]
    assert doc["type"] == "Document"
    assert [c["type"] for c in doc["children"]] == ["H1", "P"]  # inserted by reading position
    h1, p = doc["children"]
    assert "Big Title" in h1["text"] and "Second body" in p["text"] and h1["mcids"] and p["mcids"]
    assert tags["untagged_total"] == 1 and tags["marked"]
    out = download(client, r.json()["outputs"][0])
    assert _pix(out) == _pix(src)
    with pikepdf.open(io.BytesIO(out)) as pdf:
        pg = pdf.pages[0]
        nums = pdf.Root.StructTreeRoot.ParentTree.Nums
        arr = nums[1]
        assert int(nums[0]) == int(pg.obj.StructParents)
        for m in p["mcids"]:
            assert str(arr[m["mcid"]].S) == "/P"
        for m in h1["mcids"]:
            assert str(arr[m["mcid"]].S) == "/H1"

    # nothing left there -> 422; a bad page -> 404
    op = {"op": "tag-region", "page": 1, "rect": [60, 55, 400, 100], "type": "P"}
    assert _edit(client, g["file_id"], [op]).status_code == 422
    assert _edit(client, g["file_id"], [{**op, "page": 3}]).status_code == 404

    # associate: the stray footnote joins the paragraph, then the title's MCIDs move there too
    assoc = {"op": "associate", "page": 1, "rect": [60, 380, 400, 410], "element_id": p["id"]}
    r = _edit(client, g["file_id"], [assoc])
    g2, t2 = _edited(client, r)
    assert t2["untagged_total"] == 0
    p_id = t2["tree"][0]["children"][1]["id"]
    r = _edit(client, g2["file_id"], [{"op": "associate", "page": 1, "rect": [60, 55, 400, 100], "element_id": p_id}])
    g3, t3 = _edited(client, r)
    assert r.json()["data"]["region"]["moved"] >= 1
    kids = t3["tree"][0]["children"]
    assert [c["type"] for c in kids] == ["P"]  # the emptied H1 was pruned
    assert "Big Title" in kids[0]["text"] and "Stray footnote" in kids[0]["text"]
    assert t3["untagged_total"] == 0
    audit = client.post("/api/a11y/tags", json={"file_id": g3["file_id"]}).json()["data"]
    assert audit["untagged_total"] == 0


def test_tag_region_include_tagged_artifact_list_and_table(client):
    f = upload(client, _plain_pdf(), "plain.pdf")
    r = _edit(client, f["file_id"], [{"op": "tag-region", "page": 1, "rect": [60, 380, 400, 410], "type": "Artifact"}])
    g, tags = _edited(client, r)
    assert tags["untagged"][0]["artifacts"] == 1 and tags["untagged_total"] == 3
    # two lines become a list of two items; the artifact becomes a paragraph with include_tagged
    r = _edit(client, g["file_id"], [
        {"op": "tag-region", "page": 1, "rect": [60, 120, 400, 175], "type": "L"},
        {"op": "tag-region", "page": 1, "rect": [60, 380, 400, 410], "type": "P", "include_tagged": True},
    ])  # fmt: skip
    g2, t2 = _edited(client, r)
    lst = _find(t2["tree"], "L")[0]
    assert [c["type"] for c in lst["children"]] == ["LI", "LI"]
    assert lst["children"][0]["children"][0]["type"] == "LBody"
    assert t2["untagged"][0]["artifacts"] == 0
    # include_tagged retags tagged content: the paragraph becomes a heading
    op = {"op": "tag-region", "page": 1, "rect": [60, 380, 400, 410], "type": "H2", "include_tagged": True}
    _g3, t3 = _edited(client, _edit(client, g2["file_id"], [op]))
    assert len(_find(t3["tree"], "H2")) == 1 and not any("Stray" in p.get("text", "") for p in _find(t3["tree"], "P"))

    # a 2x2 grid of text becomes Table > TR > TD
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    for rr in range(2):
        for cc in range(2):
            page.insert_text((40 + cc * 150, 60 + rr * 30), f"R{rr}C{cc}", fontsize=10)
    data = doc.tobytes()
    doc.close()
    t = upload(client, data, "grid.pdf")
    r = _edit(client, t["file_id"], [{"op": "tag-region", "page": 1, "rect": [30, 40, 380, 100], "type": "Table"}])
    _gt, tt = _edited(client, r)
    table = _find(tt["tree"], "Table")[0]
    assert [c["type"] for c in table["children"]] == ["TR", "TR"]
    assert [c["type"] for c in table["children"][0]["children"]] == ["TD", "TD"]
    assert "R1C1" in table["children"][1]["children"][1]["text"]


def test_set_scope_and_table_attribute_forms(client):
    f = upload(client, _manual_table_pdf(), "table.pdf")
    r = client.post("/api/a11y/tables/headers", json={"file_id": f["file_id"], "header_rows": 1})
    assert r.status_code == 200
    raw = download(client, r.json()["outputs"][0])
    # attribute forms: an array with revision numbers on one cell, a single dictionary on another
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        cells = [list(tr.K) for tr in pdf.Root.StructTreeRoot.K[0].K]
        a = cells[1][1].A
        cells[1][1].A = pikepdf.Array([a, 0, pikepdf.Dictionary(O=pikepdf.Name.Table, ColSpan=2), 1])
        cells[2][0].A = pikepdf.Dictionary(O=pikepdf.Name.Table, RowSpan=1)
        cells[2][0].ID = pikepdf.String("cell-20")
        buf = io.BytesIO()
        pdf.save(buf)
    g = upload(client, buf.getvalue(), "forms.pdf")
    tags = client.get(f"/api/a11y/tags/{g['file_id']}").json()
    rows = tags["tree"][0]["children"]
    th = rows[0]["children"][1]
    assert th["type"] == "TH" and th["scope"] == "Column" and th["element_id"]
    td = rows[1]["children"][1]
    assert td["colspan"] == 2 and td["rowspan"] == 1 and th["element_id"] in td["headers"]
    assert rows[2]["children"][0]["element_id"] == "cell-20"
    # set-scope round trip
    g2, t2 = _edited(client, _edit(client, g["file_id"], [{"op": "set-scope", "id": th["id"], "scope": "both"}]))
    assert t2["tree"][0]["children"][0]["children"][1]["scope"] == "Both"
    _g3, t3 = _edited(client, _edit(client, g2["file_id"], [{"op": "set-scope", "id": th["id"], "scope": "None"}]))
    assert t3["tree"][0]["children"][0]["children"][1]["scope"] is None
    assert _edit(client, g["file_id"], [{"op": "set-scope", "id": td["id"], "scope": "Row"}]).status_code == 422
    assert _edit(client, g["file_id"], [{"op": "set-scope", "id": th["id"], "scope": "Diagonal"}]).status_code == 422


def test_role_map_and_class_map_ops(client):
    _res, out = _autotag(client, _report_pdf())
    f = upload(client, out, "tagged.pdf")
    tags = client.get(f"/api/a11y/tags/{f['file_id']}").json()
    para = tags["tree"][0]["children"][1]
    r = _edit(client, f["file_id"], [
        {"op": "set-rolemap", "type": "Body", "role": "P"},
        {"op": "retype", "id": para["id"], "type": "Body"},
        {"op": "set-classmap", "name": "centred",
         "attributes": {"O": "Layout", "TextAlign": "Center", "SpaceBefore": 6}},
        {"op": "set-classmap", "name": "boxed", "attributes": [{"O": "Layout", "BorderThickness": [1, 1, 1, 1]}]},
        {"op": "set-class", "element_id": para["id"], "classes": ["centred", "boxed"]},
    ])  # fmt: skip
    g, t = _edited(client, r)
    assert t["role_map"] == {"Body": "P"}
    assert t["class_map"]["centred"] == [{"O": "Layout", "TextAlign": "Center", "SpaceBefore": 6}]
    assert t["class_map"]["boxed"][0]["BorderThickness"] == [1, 1, 1, 1]
    p2 = t["tree"][0]["children"][1]
    assert p2["type"] == "Body" and p2["role"] == "P" and p2["classes"] == ["centred", "boxed"]

    # in use: deleting the mapping is refused (409) unless the elements are remapped
    assert _edit(client, g["file_id"], [{"op": "delete-rolemap", "type": "Body"}]).status_code == 409
    r = _edit(client, g["file_id"], [{"op": "delete-rolemap", "type": "Body", "remap_to": "P"},
                                     {"op": "delete-classmap", "name": "boxed"}])  # fmt: skip
    _g2, t2 = _edited(client, r)
    assert t2["role_map"] == {} and list(t2["class_map"]) == ["centred"]
    assert t2["tree"][0]["children"][1]["type"] == "P" and t2["tree"][0]["children"][1]["classes"] == ["centred"]

    # validation
    fid = g["file_id"]
    assert _edit(client, fid, [{"op": "set-rolemap", "type": "P", "role": "H1"}]).status_code == 422
    assert _edit(client, fid, [{"op": "set-rolemap", "type": "X", "role": "Bogus"}]).status_code == 422
    assert _edit(client, fid, [{"op": "delete-rolemap", "type": "Nope"}]).status_code == 404
    assert _edit(client, fid, [{"op": "set-class", "element_id": "0.0", "classes": ["ghost"]}]).status_code == 422
    assert _edit(client, fid, [{"op": "set-classmap", "name": "x", "attributes": {"Bad Key": 1}}]).status_code == 422
    assert _edit(client, fid, [{"op": "delete-classmap", "name": "ghost"}]).status_code == 404
