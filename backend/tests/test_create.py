from __future__ import annotations

import base64
import http.server
import io
import threading
import time
import zipfile

import pymupdf
import pytest

from app.tools import create

from .conftest import download, make_pdf, upload, wait_job


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _png(w: int = 480, h: int = 240) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), 0)
    pix.clear_with(90)
    return pix.tobytes("png")


def _result(client, r) -> dict:
    """A ToolResult whether the endpoint answered synchronously or with a job."""
    assert r.status_code == 200, r.text
    body = r.json()
    if "job_id" in body:
        job = wait_job(client, body)
        assert job["state"] == "done", job
        return job["result"]
    return body


HAVE_GS = create.ghostscript_or_none() is not None
HAVE_SOFFICE = create._soffice_or_none() is not None


# ---- blank -------------------------------------------------------------------------------------


def test_blank_a4_grid_with_page_numbers(client):
    r = client.post(
        "/api/create/blank",
        json={
            "size": "A4",
            "pages": 3,
            "background": "grid",
            "page_numbers": True,
            "number_format": "Page {n} of {total}",
            "title": "Notebook",
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    out = res["outputs"][0]
    assert out["page_count"] == 3 and out["name"] == "Notebook.pdf"
    assert res["data"]["width_mm"] == 210.0 and res["data"]["height_mm"] == 297.0
    doc = _open(download(client, out))
    assert doc.page_count == 3
    assert round(doc[0].rect.width) == 595 and round(doc[0].rect.height) == 842
    assert "Page 2 of 3" in doc[1].get_text()
    assert doc.metadata["title"] == "Notebook"
    # The grid is real vector art.
    assert len(doc[0].get_drawings()) > 0


def test_blank_custom_landscape_and_colour(client):
    r = client.post(
        "/api/create/blank",
        json={
            "size": "custom",
            "width_mm": 150,
            "height_mm": 100,
            "orientation": "portrait",  # ignored for custom sizes: width and height are used as given
            "background": "color",
            "background_color": "#ff0000",
            "pages": 2,
        },
    )
    assert r.status_code == 200, r.text
    doc = _open(download(client, r.json()["outputs"][0]))
    page = doc[0]
    assert page.rect.width > page.rect.height
    assert abs(page.rect.width - 150 * 72 / 25.4) < 0.5
    pix = page.get_pixmap(dpi=20)
    assert pix.pixel(pix.width // 2, pix.height // 2)[:3] == (255, 0, 0)
    assert r.json()["data"]["width_mm"] == 150 and r.json()["data"]["height_mm"] == 100


def test_blank_huge_dotted_page_is_fast(client):
    """Dots are drawn as one dashed line per row, so a 5 m sheet at 2 mm spacing stays cheap."""
    t = time.monotonic()
    r = client.post(
        "/api/create/blank",
        json={"size": "custom", "width_mm": 5080, "height_mm": 5080, "background": "dotted", "spacing_mm": 2},
    )
    assert r.status_code == 200, r.text
    assert time.monotonic() - t < 20
    doc = _open(download(client, r.json()["outputs"][0]))
    assert doc[0].get_drawings()


def test_blank_number_format_is_not_str_format(client):
    for fmt in ("{n:>99999999}", "{n.__class__}", "{0}", "{", "{n} {{n}}"):
        r = client.post("/api/create/blank", json={"page_numbers": True, "number_format": fmt, "pages": 2})
        assert r.status_code == 422, fmt
    r = client.post("/api/create/blank", json={"page_numbers": True, "number_format": "- {n} -", "pages": 3})
    assert r.status_code == 200
    doc = _open(download(client, r.json()["outputs"][0]))
    assert "- 3 -" in doc[2].get_text()


@pytest.mark.parametrize("background", ["lined", "dotted", "white"])
def test_blank_other_backgrounds(client, background):
    r = client.post("/api/create/blank", json={"size": "Letter", "background": background})
    assert r.status_code == 200, r.text
    doc = _open(download(client, r.json()["outputs"][0]))
    assert round(doc[0].rect.width) == 612
    assert (len(doc[0].get_drawings()) > 0) == (background != "white")


def test_blank_validation(client):
    assert client.post("/api/create/blank", json={"size": "custom"}).status_code == 422
    assert client.post("/api/create/blank", json={"margins_mm": 150}).status_code == 422
    assert client.post("/api/create/blank", json={"background_color": "nope", "background": "color"}).status_code == 422
    assert client.post("/api/create/blank", json={"page_numbers": True, "number_format": "{x}"}).status_code == 422
    assert client.post("/api/create/blank", json={"pages": 0}).status_code == 422


# ---- clipboard ---------------------------------------------------------------------------------


def test_clipboard_long_text_paginates(client):
    text = "\n".join(f"Line {i}: the quick brown fox jumps over the lazy dog." for i in range(400))
    r = client.post("/api/create/clipboard", json={"text": text, "paper": "A5", "font_size": 11})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["parts"][0]["format"] == "plain"
    doc = _open(download(client, res["outputs"][0]))
    assert doc.page_count > 1
    all_text = "".join(p.get_text() for p in doc)
    assert "Line 0:" in all_text and "Line 399:" in all_text
    assert round(doc[0].rect.width) == round(148 * 72 / 25.4)


def test_clipboard_markdown_keeps_links(client):
    md = "# Heading\n\nSome **bold** text and a [link](https://example.com/page).\n\n- one\n- two\n"
    r = client.post("/api/create/clipboard", json={"text": md})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["parts"][0]["format"] == "markdown"
    doc = _open(download(client, r.json()["outputs"][0]))
    assert "Heading" in doc[0].get_text() and "**" not in doc[0].get_text()
    assert any(link.get("uri") == "https://example.com/page" for link in doc[0].get_links())


def test_clipboard_image_data_url(client):
    data_url = "data:image/png;base64," + base64.b64encode(_png(480, 240)).decode()
    r = client.post("/api/create/clipboard", json={"image_data_url": data_url, "paper": "fit"})
    assert r.status_code == 200, r.text
    doc = _open(download(client, r.json()["outputs"][0]))
    assert doc.page_count == 1
    assert len(doc[0].get_images()) == 1
    assert abs(doc[0].rect.width - 360) < 1 and abs(doc[0].rect.height - 180) < 1  # 96 dpi


def test_clipboard_image_file_on_paper_and_mixed(client):
    img = upload(client, _png(2000, 1000), "shot.png", "image/png")
    r = client.post(
        "/api/create/clipboard",
        json={
            "text": "Caption text",
            "image_file_id": img["file_id"],
            "paper": "A4",
            "html": "<p>Hello <b>html</b></p>",
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert [p["part"] for p in res["data"]["parts"]] == ["text", "html", "image"]
    doc = _open(download(client, res["outputs"][0]))
    assert doc.page_count == 3
    assert "Hello" in doc[1].get_text()
    last = doc[2]
    assert last.rect.width > last.rect.height  # wide image -> landscape page
    (bbox,) = [last.get_image_bbox(i) for i in last.get_images(full=True)]
    assert bbox.width <= last.rect.width


def test_clipboard_errors(client):
    assert client.post("/api/create/clipboard", json={}).status_code == 400
    assert client.post("/api/create/clipboard", json={"text": "   "}).status_code == 400
    assert client.post("/api/create/clipboard", json={"image_data_url": "data:text/plain,hi"}).status_code == 422
    bad = "data:image/png;base64," + base64.b64encode(b"not an image").decode()
    assert client.post("/api/create/clipboard", json={"image_data_url": bad}).status_code == 422
    assert client.post("/api/create/clipboard", json={"text": "x", "paper": "B7"}).status_code == 422


def test_clipboard_insert_into_existing_pdf(client):
    src = _open(make_pdf(3, "Original"))
    src.set_toc([[1, "Start", 1], [1, "End", 3]])
    f = upload(client, src.tobytes(), "orig.pdf")
    r = client.post(
        "/api/create/clipboard/insert", json={"file_id": f["file_id"], "after_page": 1, "text": "Pasted note"}
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["inserted_pages"] == 1 and res["data"]["inserted_at"] == 2
    doc = _open(download(client, res["outputs"][0]))
    assert doc.page_count == 4
    assert "Original page 1" in doc[0].get_text()
    assert "Pasted note" in doc[1].get_text()
    assert "Original page 2" in doc[2].get_text()
    assert doc[1].rect == doc[0].rect  # "match" uses the neighbouring page size
    assert [t[1:] for t in doc.get_toc()] == [["Start", 1], ["End", 4]]

    r = client.post("/api/create/clipboard/insert", json={"file_id": f["file_id"], "after_page": 0, "text": "Cover"})
    assert "Cover" in _open(download(client, r.json()["outputs"][0]))[0].get_text()
    bad = client.post("/api/create/clipboard/insert", json={"file_id": f["file_id"], "after_page": 9, "text": "x"})
    assert bad.status_code == 422


# ---- templates ---------------------------------------------------------------------------------


def _form_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.field_name = "customer"
    w.rect = pymupdf.Rect(72, 72, 300, 92)
    page.add_widget(w)
    c = pymupdf.Widget()
    c.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    c.field_name = "paid"
    c.rect = pymupdf.Rect(72, 110, 86, 124)
    page.add_widget(c)
    page.insert_text((72, 60), "Customer form", fontsize=14)
    return doc.tobytes()


def test_builtin_templates_listed_and_filled(client):
    r = client.get("/api/create/templates")
    assert r.status_code == 200, r.text
    ids = {t["id"]: t for t in r.json()["templates"]}
    for key in ("invoice", "letterhead", "meeting-notes", "simple-form"):
        assert f"builtin:{key}" in ids
        assert ids[f"builtin:{key}"]["builtin"] and ids[f"builtin:{key}"]["fields"]
    names = {f["name"] for f in ids["builtin:simple-form"]["fields"]}
    assert {"full_name", "department", "agree_terms"} <= names

    r = client.post(
        "/api/create/from-template",
        json={
            "template_id": "builtin:invoice",
            "fill": {"invoice_number": "INV-0042", "total": "$1,200.00", "nope": 1},
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["filled"] == 2 and res["data"]["missing"] == ["nope"]
    doc = _open(download(client, res["outputs"][0]))
    values = {w.field_name: w.field_value for w in doc[0].widgets()}
    assert values["invoice_number"] == "INV-0042" and values["total"] == "$1,200.00"

    flat = client.post(
        "/api/create/from-template",
        json={
            "template_id": "builtin:simple-form",
            "fill": '{"full_name": "Ada Lovelace", "agree_terms": true}',
            "flatten": True,
        },
    )
    assert flat.status_code == 200, flat.text
    fdoc = _open(download(client, flat.json()["outputs"][0]))
    assert not list(fdoc[0].widgets()) and "Ada Lovelace" in fdoc[0].get_text()

    assert client.post("/api/create/from-template", json={"template_id": "builtin:nope"}).status_code == 404
    assert client.get("/api/create/templates/builtin:letterhead").json()["name"] == "Letterhead"


def test_user_template_save_list_fill_delete(client):
    f = upload(client, _form_pdf(), "customer-form.pdf")
    r = client.post(
        "/api/create/templates", json={"file_id": f["file_id"], "name": "Customer form", "description": "Mine"}
    )
    assert r.status_code == 200, r.text
    tpl = r.json()
    assert tpl["kind"] == "pdf" and not tpl["builtin"]
    assert {fl["name"] for fl in tpl["fields"]} == {"customer", "paid"}

    listed = client.get("/api/create/templates").json()["templates"]
    assert any(t["id"] == tpl["id"] for t in listed)

    # The template outlives its upload (the store sweeps uploads).
    client.delete(f"/api/files/{f['file_id']}")
    r = client.post(
        "/api/create/from-template", json={"template_id": tpl["id"], "fill": {"customer": "ACME", "paid": True}}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["filled"] == 2
    doc = _open(download(client, r.json()["outputs"][0]))
    values = {w.field_name: w.field_value for w in doc[0].widgets()}
    assert values["customer"] == "ACME" and values["paid"] not in (False, "Off", None)
    assert "Customer form" in doc[0].get_text()

    assert client.delete(f"/api/create/templates/{tpl['id']}").status_code == 200
    assert client.get(f"/api/create/templates/{tpl['id']}").status_code == 404
    assert client.delete("/api/create/templates/builtin:invoice").status_code == 400
    assert client.post("/api/create/from-template", json={"template_id": tpl["id"]}).status_code == 404


def test_template_rejects_other_files(client):
    txt = upload(client, b"hello", "note.txt", "text/plain")
    assert client.post("/api/create/templates", json={"file_id": txt["file_id"]}).status_code == 400


def test_template_rejects_corrupt_pdf(client):
    bad = upload(client, b"junk %PDF-1.7 not really", "fake.pdf")
    r = client.post("/api/create/templates", json={"file_id": bad["file_id"]})
    assert r.status_code in (400, 422), r.text


# ---- generate (docxtpl) ------------------------------------------------------------------------


def _docx_template(extra: str | None = None) -> bytes:
    import docx

    d = docx.Document()
    d.add_paragraph("Dear {{ name }},")
    d.add_paragraph("{% if vip %}Thank you for being a VIP customer.{% endif %}")
    table = d.add_table(rows=4, cols=2)
    table.rows[0].cells[0].text = "Item"
    table.rows[0].cells[1].text = "Qty"
    table.rows[1].cells[0].text = "{%tr for item in items %}"
    table.rows[2].cells[0].text = "{{ item.desc }}"
    table.rows[2].cells[1].text = "{{ item.qty }}"
    table.rows[3].cells[0].text = "{%tr endfor %}"
    d.add_paragraph("{{ logo }}")
    if extra:
        d.add_paragraph(extra)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _docx_xml(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return zf.read("word/document.xml").decode("utf-8")


def test_generate_docx_with_loop_condition_and_image(client):
    tpl = upload(
        client,
        _docx_template(),
        "letter.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    img = upload(client, _png(200, 100), "logo.png", "image/png")
    data = {
        "name": "Ada & Co <Ltd>",
        "vip": True,
        "items": [{"desc": "Widget", "qty": 3}, {"desc": "Gadget", "qty": 7}, {"desc": "Doohickey", "qty": 1}],
        "logo": {"__image__": img["file_id"], "width_mm": 40},
    }
    r = client.post(
        "/api/create/generate", json={"template_docx_file_id": tpl["file_id"], "data": data, "output": "docx"}
    )
    res = _result(client, r)
    (out,) = res["outputs"]
    assert out["name"] == "letter.docx"
    raw = download(client, out)
    xml = _docx_xml(raw)
    assert "Dear Ada &amp; Co &lt;Ltd&gt;," in xml
    assert "VIP customer" in xml
    for word in ("Widget", "Gadget", "Doohickey"):
        assert word in xml
    assert "{%" not in xml and "{{" not in xml
    import docx

    table = docx.Document(io.BytesIO(raw)).tables[0]
    assert len(table.rows) == 4  # header + three generated rows
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        assert any(n.startswith("word/media/") for n in zf.namelist())


def test_generate_pdf_falls_back_to_docx_without_libreoffice(client):
    tpl = upload(client, _docx_template(), "letter.docx")
    r = client.post(
        "/api/create/generate",
        json={"file_id": tpl["file_id"], "data": '{"name": "Bob", "items": []}', "output": "pdf"},
    )
    res = _result(client, r)
    if HAVE_SOFFICE:
        assert res["outputs"][0]["name"].endswith(".pdf")
    else:
        assert res["outputs"][0]["name"].endswith(".docx")
        assert res["data"]["pdf"] is False
        assert any("LibreOffice" in w for w in res["warnings"])
    assert "logo" in res["data"]["missing_values"] and "vip" in res["data"]["missing_values"]


def test_generate_batch_zip_and_saved_template(client):
    src = upload(client, _docx_template(), "letter.docx")
    saved = client.post("/api/create/templates", json={"file_id": src["file_id"], "name": "Letter"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["kind"] == "docx"
    assert {"name", "items", "vip", "logo"} <= {f["name"] for f in saved.json()["fields"]}
    r = client.post(
        "/api/create/generate",
        json={
            "template_id": saved.json()["id"],
            "data": {"items": []},
            "batch": [{"name": "Alice"}, {"name": "Bob"}],
            "output": "docx",
            "filename_pattern": "letter-{{ name|lower }}",
        },
    )
    res = _result(client, r)
    names = [o["name"] for o in res["outputs"]]
    assert names == ["letter-alice.docx", "letter-bob.docx", "Letter-documents.zip"]
    assert "Dear Bob," in _docx_xml(download(client, res["outputs"][1]))
    with zipfile.ZipFile(io.BytesIO(download(client, res["outputs"][2]))) as zf:
        assert sorted(zf.namelist()) == ["letter-alice.docx", "letter-bob.docx"]
    # A PDF form template is filled field by field (see the batch tests below).
    pdf_form = client.post("/api/create/generate", json={"template_id": "builtin:invoice", "data": {}})
    assert pdf_form.status_code == 200 and pdf_form.json()["data"]["kind"] == "pdf"


def test_generate_errors(client):
    broken = upload(client, _docx_template("{% if %}"), "broken.docx")
    r = client.post("/api/create/generate", json={"file_id": broken["file_id"], "data": {}, "output": "docx"})
    assert r.status_code == 422 and "template" in r.json()["detail"].lower()
    sneaky = upload(client, _docx_template("{{ name.__class__.__mro__ }}"), "sneaky.docx")
    r = client.post(
        "/api/create/generate", json={"file_id": sneaky["file_id"], "data": {"name": "x"}, "output": "docx"}
    )
    assert r.status_code == 422  # the sandbox refuses dunder access
    ok = upload(client, _docx_template(), "ok.docx")
    assert client.post("/api/create/generate", json={"file_id": ok["file_id"], "data": "{bad json"}).status_code == 422
    assert client.post("/api/create/generate", json={"file_id": ok["file_id"], "batch": {"a": 1}}).status_code == 422
    pdf = upload(client, make_pdf(1), "x.pdf")
    assert client.post("/api/create/generate", json={"file_id": pdf["file_id"]}).status_code == 400
    assert client.post("/api/create/generate", json={}).status_code == 400


@pytest.mark.parametrize(
    "payload",
    [
        "{% for i in range(100000) %}{% for j in range(100000) %}x{% endfor %}{% endfor %}",
        "{{ 'x' * 10**9 }}",
        "{{ '%99999999d' % 1 }}",
        "{{ '{:>99999999}'.format(1) }}",
        "{{ 'x'['center'](10**9) }}",
        "{{ 'x'|center(10**9) }}",
        "{% set ns = namespace(s='xxxxxxxx') %}{% for i in range(60) %}{% set ns.s = ns.s ~ ns.s %}{% endfor %}",
        "{{ 10**1000000 }}",
    ],
)
def test_generate_template_resource_budget(client, monkeypatch, payload):
    # Smaller budgets keep the loop cases quick; the defaults are read when the guard is built.
    monkeypatch.setattr(create._RenderGuard.__init__, "__defaults__", (3.0, 200_000))
    bomb = upload(client, _docx_template(payload), "bomb.docx")
    r = client.post("/api/create/generate", json={"file_id": bomb["file_id"], "data": {"name": "x"}, "output": "docx"})
    assert r.status_code == 422, r.text
    assert "budget" in r.json()["detail"]


def test_generate_filename_pattern_budget_and_normal_formatting(client):
    ok = upload(client, _docx_template(), "ok.docx")
    loop = "{% for i in range(100000) %}{% for j in range(100000) %}{% endfor %}{% endfor %}"
    r = client.post("/api/create/generate", json={"file_id": ok["file_id"], "output": "docx", "filename_pattern": loop})
    assert r.status_code == 422 and "filename_pattern" in r.json()["detail"]
    r = client.post(
        "/api/create/generate",
        json={
            "file_id": ok["file_id"],
            "output": "docx",
            "data": {"name": "Ann", "amount": 5000000, "items": []},
            "filename_pattern": "{{ name|upper }}-{{ '{:,}'.format(amount) }}-{{ '%05d' % 42 }}",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["outputs"][0]["name"] == "ANN-5_000_000-00042.docx"  # sanitize_filename maps "," to "_"


# ---- PostScript / XPS --------------------------------------------------------------------------

PS = b"""%!PS-Adobe-3.0
%%Pages: 1
%%EndComments
/Helvetica findfont 24 scalefont setfont
72 720 moveto (Hello PostScript) show
showpage
%%EOF
"""
EPS = b"""%!PS-Adobe-3.0 EPSF-3.0
%%BoundingBox: 0 0 200 100
newpath 10 10 moveto 190 10 lineto 190 90 lineto closepath fill
showpage
"""


def test_sniff_postscript_kinds(tmp_path):
    for data, kind in (
        (PS, "ps"),
        (EPS, "eps"),
        (b"\x04" + PS, "ps"),
        (b"\xc5\xd0\xd3\xc6rest", "eps"),
        (b"hello", None),
    ):
        p = tmp_path / "f.bin"
        p.write_bytes(data)
        assert create.sniff_ps(p) == kind


@pytest.mark.skipif(HAVE_GS, reason="Ghostscript is installed")
def test_postscript_needs_ghostscript(client):
    f = upload(client, PS, "page.ps", "application/postscript")
    r = client.post("/api/create/postscript", json={"file_id": f["file_id"]})
    assert r.status_code == 501 and "Ghostscript" in r.json()["detail"]


@pytest.mark.skipif(not HAVE_GS, reason="Ghostscript is not installed")
def test_postscript_and_eps_convert(client):
    f = upload(client, PS, "page.ps", "application/postscript")
    res = _result(client, client.post("/api/create/postscript", json={"file_id": f["file_id"], "paper": "A4"}))
    doc = _open(download(client, res["outputs"][0]))
    assert "Hello PostScript" in doc[0].get_text()
    e = upload(client, EPS, "art.eps", "application/postscript")
    res = _result(client, client.post("/api/create/postscript", json={"file_id": e["file_id"], "eps_crop": True}))
    page = _open(download(client, res["outputs"][0]))[0]
    assert round(page.rect.width) == 200 and round(page.rect.height) == 100


def test_postscript_rejects_other_files(client):
    f = upload(client, make_pdf(1), "x.pdf")
    assert client.post("/api/create/postscript", json={"file_id": f["file_id"]}).status_code == 400


XPS_NS = "http://schemas.microsoft.com/xps/2005/06"
OPC_NS = "http://schemas.openxmlformats.org/package/2006"


def _xps() -> bytes:
    """A minimal two-page XPS package (one red rectangle per page)."""
    types = "".join(
        f'<Default Extension="{ext}" ContentType="{ctype}"/>'
        for ext, ctype in (
            ("rels", "application/vnd.openxmlformats-package.relationships+xml"),
            ("fdseq", "application/vnd.ms-package.xps-fixeddocumentsequence+xml"),
            ("fdoc", "application/vnd.ms-package.xps-fixeddocument+xml"),
            ("fpage", "application/vnd.ms-package.xps-fixedpage+xml"),
        )
    )
    rel_type = "http://schemas.microsoft.com/xps/2005/06/fixedrepresentation"
    pages = "".join(f'<PageContent Source="/Documents/1/Pages/{n}.fpage"/>' for n in (1, 2))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", f'<Types xmlns="{OPC_NS}/content-types">{types}</Types>')
        zf.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{OPC_NS}/relationships">'
            f'<Relationship Type="{rel_type}" Target="/FixedDocSeq.fdseq" Id="R0"/></Relationships>',
        )
        zf.writestr(
            "FixedDocSeq.fdseq",
            f'<FixedDocumentSequence xmlns="{XPS_NS}"><DocumentReference Source="/Documents/1/FixedDoc.fdoc"/>'
            "</FixedDocumentSequence>",
        )
        zf.writestr("Documents/1/FixedDoc.fdoc", f'<FixedDocument xmlns="{XPS_NS}">{pages}</FixedDocument>')
        for n in (1, 2):
            zf.writestr(
                f"Documents/1/Pages/{n}.fpage",
                f'<FixedPage xmlns="{XPS_NS}" Width="816" Height="1056" xml:lang="en-US">'
                f'<Path Fill="#FF0000" Data="M 96,96 L 480,96 L 480,{200 + n} L 96,{200 + n} Z"/></FixedPage>',
            )
    return buf.getvalue()


def test_xps_to_pdf(client):
    f = upload(client, _xps(), "doc.xps", "application/vnd.ms-xpsdocument")
    r = client.post("/api/create/xps", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["engine"] == "mupdf" and res["outputs"][0]["name"] == "doc.pdf"
    doc = _open(download(client, res["outputs"][0]))
    assert doc.page_count == 2
    assert round(doc[0].rect.width) == 612  # 816 XPS units at 96/in
    assert doc[0].get_drawings()
    # The PostScript endpoint recognises XPS too.
    assert client.post("/api/create/postscript", json={"file_id": f["file_id"]}).status_code == 200
    bad = upload(client, b"plain", "x.txt", "text/plain")
    assert client.post("/api/create/xps", json={"file_id": bad["file_id"]}).status_code == 400


# ---- web capture -------------------------------------------------------------------------------


def test_web_capture_blocks_private_hosts(client, monkeypatch):
    monkeypatch.delenv("FOLIO_WEB_CAPTURE_ALLOW_LOCAL", raising=False)
    monkeypatch.setattr(create.create_settings, "web_capture_allow_local", False)
    for url in (
        "http://127.0.0.1:8080/",
        "http://localhost/",
        "http://10.0.0.5/",
        "http://100.100.100.200/latest/meta-data/",  # carrier-grade NAT (cloud metadata)
        "http://[::1]/",
        "ftp://example.com/",
    ):
        r = client.post("/api/create/web-capture", json={"url": url})
        assert r.status_code == 400, url
    assert client.post("/api/create/web-capture", json={}).status_code == 400
    assert client.post("/api/create/web-capture", json={"url": "https://example.com", "depth": 5}).status_code == 422
    assert (
        client.post("/api/create/web-capture", json={"url": "https://example.com", "max_pages": 51}).status_code == 422
    )


def test_extract_links_and_scope():
    html = """<html><head><title> My  Page </title><base href="/docs/"></head><body>
      <a href="intro.html#top">Intro</a> <a href="intro.html">again</a>
      <a href="https://other.example/x">ext</a> <a href="mailto:a@b.c">mail</a> <a href="#local">frag</a>
      <a href="javascript:void(0)">js</a> <a rel="nofollow" href="/hidden">hidden</a> <a href="/file.pdf">pdf</a>
    </body></html>"""
    title, links, nofollow = create.extract_links(html, "https://Example.com:443/start")
    assert title == "My Page" and not nofollow
    assert links == ["https://example.com/docs/intro.html", "https://other.example/x", "https://example.com/file.pdf"]
    start = "https://example.com/start"
    assert create.in_scope(links[0], start, True, [], []) is None
    assert create.in_scope("https://www.example.com/a", start, True, [], []) is None
    assert create.in_scope(links[1], start, True, [], []) == "outside the start site"
    assert create.in_scope(links[1], start, False, [], []) is None
    assert create.in_scope(links[2], start, True, [], []) == "not an HTML page"
    assert create.in_scope(links[0], start, True, ["/blog/*"], []) == "not matched by include patterns"
    assert create.in_scope(links[0], start, True, [], ["re:intro\\.html$"]) == "matched an exclude pattern"
    assert create.in_scope(links[0], start, True, ["docs"], ["private"]) is None
    assert create._patterns("a, b\nc") == ["a", "b", "c"]
    assert create.normalize_url("HTTP://Example.COM:80/a?q=1#frag") == "http://example.com/a?q=1"


def test_render_html_fallback_keeps_links_and_anchors():
    html = '<h1 id="top">Title</h1><p><a href="https://example.com/">ext</a></p>' + "<p>filler</p>" * 120
    html += '<h2 id="sec">Section</h2><p><a href="#top">back</a></p><script>alert(1)</script>'
    r = create.render_html(html, "https://example.com/", 595, 842, 36, force_fallback=True)
    assert r.engine == "story"
    doc = _open(r.pdf)
    assert doc.page_count >= 2
    assert "alert" not in "".join(p.get_text() for p in doc)
    assert "sec" in r.anchors and r.anchors["sec"][0] >= 1
    assert [t[0] for t in r.toc][:2] == [1, 2]
    assert any(link.get("uri") == "https://example.com/" for link in doc[0].get_links())


SITE = {
    "/robots.txt": ("text/plain", "User-agent: *\nDisallow: /private.html\n"),
    "/index.html": (
        "text/html; charset=utf-8",
        "<html><head><title>Home page</title></head><body><h1>Welcome home</h1>"
        '<p><a href="page2.html">Second page</a> <a href="page2.html#details">Details</a></p>'
        '<p><a href="private.html">Private</a> <a href="https://example.org/">Elsewhere</a>'
        ' <a href="/data.json">Data</a> <a href="/missing.html">Missing</a> <a href="/again">Again</a></p>'
        "</body></html>",
    ),
    "/page2.html": (
        "text/html",
        "<html><head><title>Second</title></head><body><h1>Second page</h1>"
        + "<p>text</p>" * 80
        + '<h2 id="details">Details</h2><p><a href="/index.html">Back home</a></p></body></html>',
    ),
    "/private.html": ("text/html", "<html><body>secret</body></html>"),
}
REDIRECTS = {"/": "/index.html", "/again": "/page2.html"}


@pytest.fixture
def local_site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            if path in REDIRECTS:
                self.send_response(302)
                self.send_header("Location", REDIRECTS[path])
                self.end_headers()
                return
            if path == "/slow":  # drips one byte at a time, well inside the read timeout
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", "1000")
                self.end_headers()
                try:
                    for _ in range(1000):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.2)
                except OSError:
                    pass
                return
            if path not in SITE:
                self.send_response(404)
                self.end_headers()
                return
            ctype, body = SITE[path]
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # silence
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_web_capture_crawls_local_site_with_override(client, local_site, monkeypatch):
    monkeypatch.setenv("FOLIO_WEB_CAPTURE_ALLOW_LOCAL", "1")
    r = client.post(
        "/api/create/web-capture",
        json={
            "url": local_site + "/",
            "depth": 1,
            "max_pages": 10,
            "header_with_url": True,
            "exclude_patterns": "missing",
        },
    )
    res = _result(client, r)
    data = res["data"]
    assert data["captured"] == 2
    urls = [p["url"] for p in data["pages"]]
    assert urls == [local_site + "/index.html", local_site + "/page2.html"]
    reasons = {s["url"]: s["reason"] for s in data["skipped"]}
    assert reasons[local_site + "/private.html"] == "blocked by robots.txt"
    assert reasons["https://example.org/"] == "outside the start site"
    assert reasons[local_site + "/data.json"] == "not an HTML page"
    assert reasons[local_site + "/missing.html"] == "matched an exclude pattern"

    doc = _open(download(client, res["outputs"][0]))
    assert doc.page_count == data["page_count"] >= 2
    top = [t for t in doc.get_toc() if t[0] == 1]
    assert [t[1] for t in top] == ["Home page", "Second"]
    page2_first = data["pages"][1]["first_page"] - 1
    gotos = [lk for lk in doc[0].get_links() if lk["kind"] == pymupdf.LINK_GOTO]
    assert gotos and all(lk["page"] >= page2_first for lk in gotos)
    assert any(lk["page"] > page2_first for lk in gotos)  # #details lands on a later page of the capture
    assert any(lk.get("uri") == "https://example.org/" for lk in doc[0].get_links())
    back = [
        lk for p in range(page2_first, doc.page_count) for lk in doc[p].get_links() if lk["kind"] == pymupdf.LINK_GOTO
    ]
    assert any(lk["page"] == 0 for lk in back)
    assert data["links_rewritten"] >= 4
    # /again redirects onto page2: it is captured once, and the link to /again became a GoTo.
    uris = [lk.get("uri", "") for lk in doc[0].get_links()]
    assert not any(u.endswith("/again") for u in uris)
    assert local_site + "/index.html" in doc[0].get_text()  # header_with_url

    shallow = _result(
        client, client.post("/api/create/web-capture", json={"url": local_site + "/index.html", "depth": 0})
    )
    assert shallow["data"]["captured"] == 1


def test_fetch_deadline_stops_slow_drip(local_site):
    fetcher = create.SafeFetcher(local_ok=True)
    try:
        t = time.monotonic()
        with pytest.raises(create.FetchError, match="timed out"):
            fetcher.get(local_site + "/slow", 1 << 20, deadline=time.monotonic() + 1.0)
        assert time.monotonic() - t < 5
    finally:
        fetcher.close()


def test_public_ip_rejects_carrier_grade_nat():
    assert not create.is_public_ip("100.100.100.200")
    assert not create.is_public_ip("100.64.0.1")
    assert create.is_public_ip("8.8.8.8")
    with pytest.raises(create.FetchError):
        create.vet_url("http://100.100.100.200/latest/meta-data/", False)


def test_web_capture_start_page_errors(client, local_site, monkeypatch):
    monkeypatch.setenv("FOLIO_WEB_CAPTURE_ALLOW_LOCAL", "1")
    r = client.post("/api/create/web-capture", json={"url": local_site + "/missing.html"})
    job = wait_job(client, r.json())
    assert job["state"] == "error" and "404" in job["error"]
    r = client.post("/api/create/web-capture", json={"url": local_site + "/robots.txt"})
    job = wait_job(client, r.json())
    assert job["state"] == "error" and "not an HTML page" in job["error"]


def test_web_capture_uploaded_html(client):
    f = upload(
        client,
        b"<html><head><title>Saved</title></head><body><h1>Saved page</h1></body></html>",
        "saved.html",
        "text/html",
    )
    res = _result(client, client.post("/api/create/web-capture", json={"file_id": f["file_id"]}))
    assert res["data"]["captured"] == 1
    assert "Saved page" in _open(download(client, res["outputs"][0]))[0].get_text()


def test_tool_metadata_registered():
    from app import plans

    assert plans.TOOL_TIERS["blank-pdf"] == "free" and plans.TOOL_TIERS["web-capture"] == "pro"
    assert plans.ROUTE_TOOLS[("POST", "/api/create/generate")] == "generate-document"
    assert "pdf-template-library" in plans.NON_TASK_TOOLS


# ---- batch data files, PDF-form batches, filename patterns, shared templates -------------------


def _visitor_form_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    for i, name in enumerate(("first", "last", "city")):
        w = pymupdf.Widget()
        w.field_name, w.field_type = name, pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(72, 80 + 40 * i, 300, 100 + 40 * i)
        page.add_widget(w)
    cb = pymupdf.Widget()
    cb.field_name, cb.field_type = "vip", pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    cb.rect = pymupdf.Rect(72, 220, 90, 238)
    page.add_widget(cb)
    data = doc.tobytes()
    doc.close()
    return data


def _xlsx(rows: list[list]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    wb.create_sheet("Ignored").append(["first", "last"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


CSV_BOM = "﻿first;last;city;vip\nAda;Lovelace;London;yes\nGrace;Hopper;New York;no\n".encode()


def test_batch_preview_csv_bom_semicolon_and_xlsx(client):
    f = upload(client, CSV_BOM, "people.csv", "text/csv")
    r = client.post("/api/create/batch-preview", json={"file_id": f["file_id"], "rows": 1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["columns"] == ["first", "last", "city", "vip"]  # BOM stripped from the first header
    assert body["total"] == 2 and body["rows"] == [{"first": "Ada", "last": "Lovelace", "city": "London", "vip": "yes"}]

    from datetime import datetime

    x = upload(
        client, _xlsx([["first", "last", "joined", "n"], ["Alan", "Turing", datetime(2024, 3, 1), 7.0], [None, None]])
    )
    body = client.post("/api/create/batch-preview", json={"file_id": x["file_id"]}).json()
    assert body["columns"] == ["first", "last", "joined", "n"] and body["total"] == 1
    assert body["rows"][0] == {"first": "Alan", "last": "Turing", "joined": "2024-03-01", "n": "7"}

    bad = upload(client, make_pdf(1), "x.pdf")
    assert client.post("/api/create/batch-preview", json={"file_id": bad["file_id"]}).status_code == 422


def test_batch_row_cap(client, monkeypatch):
    monkeypatch.setattr(create, "MAX_BATCH_ROWS", 3)
    f = upload(client, b"a\n1\n2\n3\n4\n5\n", "many.csv", "text/csv")
    r = client.post("/api/create/batch-preview", json={"file_id": f["file_id"]})
    assert r.status_code == 422 and "more than 3 rows" in r.json()["detail"]


def test_pdf_form_batch_zip_with_filename_pattern(client):
    tpl = upload(client, _visitor_form_pdf(), "form.pdf")
    saved = client.post("/api/create/templates", json={"file_id": tpl["file_id"], "name": "Visitor form"}).json()
    data = upload(client, CSV_BOM, "people.csv", "text/csv")
    r = client.post(
        "/api/create/generate",
        json={"template_id": saved["id"], "batch_file_id": data["file_id"], "filename_pattern": "{Last}_{first}.pdf"},
    )
    res = _result(client, r)
    names = [o["name"] for o in res["outputs"]]
    assert names == ["Lovelace_Ada.pdf", "Hopper_Grace.pdf", "Visitor form-documents.zip"]
    assert res["data"]["kind"] == "pdf" and res["data"]["documents"] == 2
    doc = _open(download(client, res["outputs"][0]))
    values = {w.field_name: w.field_value for w in doc[0].widgets()}
    assert values["first"] == "Ada" and values["last"] == "Lovelace" and values["city"] == "London"
    assert values["vip"] not in (False, "Off", "")
    doc2 = _open(download(client, res["outputs"][1]))
    assert {w.field_name: w.field_value for w in doc2[0].widgets()}["vip"] in (False, "Off", "")
    with zipfile.ZipFile(io.BytesIO(download(client, res["outputs"][2]))) as zf:
        assert sorted(zf.namelist()) == ["Hopper_Grace.pdf", "Lovelace_Ada.pdf"]


def test_pdf_form_batch_merged_xlsx_and_unknown_columns(client):
    tpl = upload(client, _visitor_form_pdf(), "form.pdf")
    x = upload(client, _xlsx([["first", "last", "extra"], ["Alan", "Turing", "x"], ["Edsger", "Dijkstra", "y"]]))
    r = client.post(
        "/api/create/generate",
        json={
            "file_id": tpl["file_id"],
            "batch_file_id": x["file_id"],
            "pdf_output": "merged",
            "data": {"city": "Here"},
        },
    )
    res = _result(client, r)
    [out] = res["outputs"]
    assert out["name"] == "form-merged.pdf" and out["page_count"] == 2 and res["data"]["merged"] is True
    merged = _open(download(client, out))
    assert not list(merged[0].widgets())  # flattened: no clashing field names in one file
    assert "Turing" in merged[0].get_text() and "Dijkstra" in merged[1].get_text() and "Here" in merged[1].get_text()
    assert [t[1] for t in merged.get_toc()] == ["form-001", "form-002"]
    assert res["data"]["unknown_columns"] == ["extra"] and any("extra" in w for w in res["warnings"])
    # a PDF without form fields cannot be batch-filled
    plain = upload(client, make_pdf(1), "plain.pdf")
    assert (
        client.post(
            "/api/create/generate", json={"file_id": plain["file_id"], "batch_file_id": x["file_id"]}
        ).status_code
        == 400
    )


def test_filename_pattern_is_sanitised():
    assert create._render_name("{last}_{first}.pdf", {"first": "Ada", "last": "Lovelace"}, "x") == "Lovelace_Ada"
    assert create._render_name("../../{name}", {"name": "evil/..\\boot"}, "x") not in ("", "x")
    name = create._render_name("../../{name}", {"name": "evil/..\\boot"}, "x")
    assert "/" not in name and "\\" not in name and not name.startswith(".")
    assert create._render_name("{missing}", {"a": 1}, "fallback") == "fallback"
    assert create._render_name("{{ name|upper }}.docx", {"name": "bob"}, "x") == "BOB"


@pytest.mark.parametrize(
    ("value", "expected"),
    [("CON", "CON_"), ("nul", "nul_"), ("com1", "com1_"), ("LPT9.tar", "LPT9_.tar"), ("Aux", "Aux_"),
     ("console", "console"), ("con-man", "con-man")],
)  # fmt: skip
def test_filename_pattern_avoids_windows_reserved_names(value, expected):
    assert create._render_name("{first}", {"first": value}, "x") == expected
    assert create._render_name("{{ first }}", {"first": value}, "x") == expected


def test_filename_pattern_trims_leading_separators():
    assert create._render_name("../../{name}", {"name": "boot"}, "x") == "boot"
    assert create._render_name("{a}", {"a": "--..--"}, "fallback") == "fallback"


def test_docx_batch_from_csv(client):
    tpl = upload(client, _docx_template(), "letter.docx")
    data = upload(client, b"name,vip\nAlice,\nBob,1\n", "names.csv", "text/csv")
    r = client.post(
        "/api/create/generate",
        json={"file_id": tpl["file_id"], "batch_file_id": data["file_id"], "output": "docx", "data": {"items": []},
              "filename_pattern": "{name}-letter"},
    )  # fmt: skip
    res = _result(client, r)
    assert [o["name"] for o in res["outputs"]][:2] == ["Alice-letter.docx", "Bob-letter.docx"]
    assert "Dear Bob," in _docx_xml(download(client, res["outputs"][1]))


def test_shared_templates_visible_read_only(aclient):
    from .test_teams import create_org, join, login

    _owner_id, owner = login(aclient, "lead@forms.example")
    org = create_org(aclient, owner, "Forms Inc")
    _mid, member = join(aclient, org["id"], owner, "staff@forms.example")
    _oid, outsider = login(aclient, "else@where.example")
    up = aclient.post(
        "/api/files", files=[("files", ("form.pdf", io.BytesIO(_visitor_form_pdf()), "application/pdf"))], headers=owner
    ).json()[0]
    saved = aclient.post("/api/create/templates", json={"file_id": up["file_id"], "name": "Org form"}, headers=owner)
    assert saved.status_code == 200, saved.text
    tid = saved.json()["id"]
    r = aclient.post(f"/api/teams/orgs/{org['id']}/shared", json={"kind": "template", "ref_id": tid}, headers=owner)
    assert r.status_code == 201, r.text

    mine = {t["id"]: t for t in aclient.get("/api/create/templates", headers=owner).json()["templates"]}
    assert mine[tid]["shared"] is True and mine[tid]["org_id"] == org["id"] and not mine[tid].get("read_only")
    listing = aclient.get("/api/create/templates", headers=member).json()
    shared = [t for t in listing["templates"] if t.get("read_only")]
    assert [t["id"] for t in shared] == [tid] and shared[0]["org_name"] == "Forms Inc" and listing["shared_count"] == 1
    assert not any(
        t.get("read_only") for t in aclient.get("/api/create/templates", headers=outsider).json()["templates"]
    )

    # members can use it but not delete it; outsiders cannot use it
    r = aclient.post("/api/create/from-template", json={"template_id": tid, "fill": {"first": "Kim"}}, headers=member)
    assert r.status_code == 200, r.text
    assert aclient.get(f"/api/create/templates/{tid}", headers=member).json()["read_only"] is True
    assert aclient.delete(f"/api/create/templates/{tid}", headers=member).status_code == 404
    r = aclient.post("/api/create/from-template", json={"template_id": tid}, headers=outsider)
    assert r.status_code == 404
    r = aclient.post("/api/create/generate", json={"template_id": tid, "batch": [{"first": "A"}]}, headers=member)
    assert r.status_code == 200, r.text


def test_template_schema_upgrade(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from sqlalchemy.orm import Session

    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE create_templates (id VARCHAR(36) PRIMARY KEY, owner VARCHAR(80))"))
    with Session(engine) as s:
        create.ensure_template_schema(s)
    assert {"shared", "org_id"} <= {c["name"] for c in inspect(engine).get_columns("create_templates")}
    engine.dispose()
