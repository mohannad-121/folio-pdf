from __future__ import annotations

import csv
import io
import json

import pikepdf
import pymupdf
import pytest

from .conftest import download, make_pdf, upload

BASE_FIELDS = [
    {"type": "text", "name": "first", "page": 1, "rect": [72, 200, 250, 220]},
    {"type": "text", "name": "qty", "page": 1, "rect": [72, 240, 150, 260]},
    {"type": "text", "name": "price", "page": 1, "rect": [72, 280, 150, 300]},
    {"type": "text", "name": "total", "page": 1, "rect": [300, 240, 400, 260]},
    {"type": "checkbox", "name": "agree", "page": 1, "rect": [72, 320, 90, 338]},
    {"type": "combobox", "name": "color", "page": 1, "rect": [72, 360, 200, 380], "options": ["red", "green"]},
]


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _ok(r) -> dict:
    assert r.status_code == 200, r.text
    return r.json()


def _form(client, fields=None, pages: int = 2) -> str:
    """Upload a PDF and add the basic fields with the core forms tool; returns the new file id."""
    f = upload(client, make_pdf(pages), "form.pdf")
    res = _ok(client.post("/api/forms/add-fields", json={"file_id": f["file_id"], "fields": fields or BASE_FIELDS}))
    return res["outputs"][0]["file_id"]


def _out(client, res: dict, idx: int = 0) -> bytes:
    return download(client, res["outputs"][idx])


def _widgets(doc: pymupdf.Document) -> dict[str, pymupdf.Widget]:
    out = {}
    for page in doc:
        for w in page.widgets():
            w._keep = page
            out.setdefault(w.field_name, w)
    return out


def _js(doc: pymupdf.Document, xref: int, trigger: str) -> str:
    """The JavaScript of one /AA trigger, with PDF string escapes removed."""
    raw = doc.xref_get_key(xref, f"AA/{trigger}")[1]
    return raw.replace("\\(", "(").replace("\\)", ")")


def _field_key(doc: pymupdf.Document, xref: int, key: str) -> str:
    """``key`` on the widget or, when absent, on its parent field dictionary."""
    t, v = doc.xref_get_key(xref, key)
    if t == "null" and doc.xref_get_key(xref, "Parent")[0] == "xref":
        v = doc.xref_get_key(int(doc.xref_get_key(xref, "Parent")[1].split()[0]), key)[1]
    return v


def _fill(client, fid: str, values: dict) -> str:
    res = _ok(client.post("/api/forms/fill", json={"file_id": fid, "values": values}))
    return res["outputs"][0]["file_id"]


# ---- buttons, image buttons, barcodes -----------------------------------------------------------


def test_add_buttons_with_actions(client):
    fid = _form(client)
    fields = [
        {
            "type": "button", "name": "send", "page": 1, "rect": [72, 600, 172, 625], "caption": "Submit",
            "action": {"type": "submit", "url": "https://example.com/collect", "format": "xfdf",
                       "fields": ["first", "qty"]},
            "appearance": {"bg": "#2563eb", "text_color": "#ffffff", "font_size": 12},
        },
        {"type": "button", "name": "clear", "page": 1, "rect": [180, 600, 280, 625], "caption": "Reset",
         "action": {"type": "reset"}},
        {"type": "button", "name": "hello", "page": 1, "rect": [290, 600, 390, 625],
         "action": {"type": "javascript", "script": "app.alert('hi');"}},
        {"type": "button", "name": "next", "page": 1, "rect": [400, 600, 500, 625],
         "action": {"type": "goto", "page": 2}},
        {"type": "button", "name": "web", "page": 2, "rect": [72, 600, 172, 625],
         "action": {"type": "uri", "url": "https://example.com"}},
        {"type": "image", "name": "photo", "page": 2, "rect": [72, 400, 200, 520]},
    ]
    res = _ok(client.post("/api/forms-pro/add-fields", json={"file_id": fid, "fields": fields}))
    assert res["data"]["added"] == 6
    doc = _open(_out(client, res))
    ws = _widgets(doc)
    assert {"send", "clear", "hello", "next", "web", "photo", "first"} <= set(ws)
    a = doc.xref_get_key(ws["send"].xref, "A")[1]
    assert "/SubmitForm" in a and "example.com/collect" in a and "/Flags 32" in a and "(qty)" in a
    assert "/ResetForm" in doc.xref_get_key(ws["clear"].xref, "A")[1]
    assert "app.alert" in doc.xref_get_key(ws["hello"].xref, "A")[1]
    goto = doc.xref_get_key(ws["next"].xref, "A")[1]
    assert "/GoTo" in goto and f"{doc.page_xref(1)} 0 R" in goto
    assert "/URI" in doc.xref_get_key(ws["web"].xref, "A")[1]
    assert "buttonImportIcon" in doc.xref_get_key(ws["photo"].xref, "A")[1]
    icon_fit = doc.xref_get_key(ws["photo"].xref, "MK/IF")[1]
    assert "/SW/A" in icon_fit.replace(" ", "") and "/S/P" in icon_fit.replace(" ", "")
    assert ws["send"].field_type == pymupdf.PDF_WIDGET_TYPE_BUTTON
    assert ws["send"].field_flags & (1 << 16)


def test_add_button_errors(client):
    fid = _form(client)
    bad = {"type": "button", "name": "s", "page": 1, "rect": [72, 600, 172, 625], "action": {"type": "submit"}}
    r = client.post("/api/forms-pro/add-fields", json={"file_id": fid, "fields": [bad]})
    assert r.status_code == 422 and "url" in r.text
    r = client.post("/api/forms-pro/add-fields", json={"file_id": fid, "name": "x", "rect": "1,2,3"})
    assert r.status_code == 422
    r = client.post("/api/forms-pro/add-fields", json={"file_id": fid, "name": "x", "rect": "72,600,172,625",
                                                       "page": 9})
    assert r.status_code == 422


def _barcode_stream(pdf_bytes: bytes, name: str) -> tuple[bytes, dict]:
    with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            for annot in page.get("/Annots", []):
                t = str(annot.get("/T", annot.get("/Parent", {}).get("/T", "")))
                if t == name and "/FolioBarcode" in annot:
                    n = annot.AP.N
                    img = n.Resources.XObject.Im0
                    assert img.Subtype == "/Image"
                    assert annot.MK.I.objgen == n.objgen
                    return img.read_bytes(), json.loads(str(annot.FolioBarcode))
    raise AssertionError(f"no barcode widget {name}")


@pytest.mark.parametrize("symbology", ["qr", "pdf417", "datamatrix"])
def test_barcode_field_and_regenerate(client, symbology):
    fid = _form(client)
    # flat keys, as the generic tool form posts them
    body = {
        "file_id": fid, "type": "barcode", "name": "code", "page": 1, "rect": "350,500,500,650",
        "symbology": symbology, "encode_fields": "first, qty", "format": "tab-delimited",
    }
    res = _ok(client.post("/api/forms-pro/add-fields", json=body))
    assert res["data"]["barcodes_rendered"] == 1 and res["warnings"]
    pdf1 = _out(client, res)
    before, cfg = _barcode_stream(pdf1, "code")
    assert cfg["symbology"] == symbology and cfg["encode_fields"] == ["first", "qty"]
    doc = _open(pdf1)
    w = _widgets(doc)["code"]
    assert w.field_flags & 1  # read-only
    names = doc.xref_get_key(doc.pdf_catalog(), "Names/JavaScript")
    assert names[0] != "null"
    doc.close()

    filled = _fill(client, res["outputs"][0]["file_id"], {"first": "Ada Lovelace", "qty": "42"})
    res2 = _ok(client.post("/api/forms-pro/barcodes/regenerate", json={"file_id": filled}))
    assert res2["data"]["regenerated"] == 1 and res2["data"]["barcodes"] == ["code"]
    after, _ = _barcode_stream(_out(client, res2), "code")
    assert after != before
    # other content kept
    doc = _open(_out(client, res2))
    assert "Hello Folio page 1" in doc[0].get_text()
    assert _widgets(doc)["first"].field_value == "Ada Lovelace"


def test_barcode_payload_formats():
    from app.tools.forms_advanced import BarcodeConfig, barcode_payload

    values = {"a": "1", "b": True, "me": "x"}
    tab = barcode_payload(BarcodeConfig(), values, "me")
    assert tab == "a\tb\n1\tYes"
    assert json.loads(barcode_payload(BarcodeConfig(format="json", encode_fields=["a"]), values)) == {"a": "1"}
    assert '<field name="a">1</field>' in barcode_payload(BarcodeConfig(format="xml"), values, "me")


def test_regenerate_without_barcodes(client):
    fid = _form(client)
    r = client.post("/api/forms-pro/barcodes/regenerate", json={"file_id": fid})
    assert r.status_code == 400


# ---- formats ---------------------------------------------------------------------------------


def test_number_format_and_flags(client):
    fid = _form(client)
    body = {
        "file_id": fid,
        "formats": [
            {"field": "price", "format": "number", "decimals": 2, "separator_style": 0, "negative_style": 2,
             "currency_symbol": "$", "alignment": "right", "max_len": 12, "default": "0.00"},
            {"field": "first", "format": "mask", "mask": "AAA-999", "do_not_spell_check": True},
            {"field": "qty", "format": "percent", "decimals": 1, "comb": True, "max_len": 5},
            {"field": "total", "format": "phone", "multiline": True, "scroll_long_text": False},
        ],
    }
    res = _ok(client.post("/api/forms-pro/format", json=body))
    assert res["data"]["updated"] == 4
    doc = _open(_out(client, res))
    ws = _widgets(doc)
    f = _js(doc, ws["price"].xref, "F")
    k = _js(doc, ws["price"].xref, "K")
    assert 'AFNumber_Format(2, 0, 2, 1, "$", true)' in f and "AFNumber_Keystroke" in k
    assert ws["price"].script_format and "AFNumber_Format" in ws["price"].script_format
    assert _field_key(doc, ws["price"].xref, "Q") == "2"
    assert ws["price"].text_maxlen == 12
    assert "AFSpecial_KeystrokeEx" in _js(doc, ws["first"].xref, "K")
    assert ws["first"].field_flags & (1 << 22)
    assert "AFPercent_Format(1, 0)" in _js(doc, ws["qty"].xref, "F")
    assert ws["qty"].field_flags & (1 << 24)
    assert "AFSpecial_Format(2)" in _js(doc, ws["total"].xref, "F")
    assert ws["total"].field_flags & (1 << 12) and ws["total"].field_flags & (1 << 23)


def test_format_flat_body_date_and_custom(client):
    fid = _form(client)
    res = _ok(client.post("/api/forms-pro/format", json={"file_id": fid, "field": "first", "format": "date",
                                                         "date_format": "dd/mm/yyyy"}))
    doc = _open(_out(client, res))
    assert 'AFDate_FormatEx("dd/mm/yyyy")' in _js(doc, _widgets(doc)["first"].xref, "F")
    res = _ok(client.post("/api/forms-pro/format", json={
        "file_id": fid, "field": "qty", "format": "custom",
        "keystroke_script": "event.rc = /^\\d*$/.test(event.change);",
    }))
    doc = _open(_out(client, res))
    assert "event.rc" in _js(doc, _widgets(doc)["qty"].xref, "K")


def test_format_errors(client):
    fid = _form(client)
    r = client.post("/api/forms-pro/format", json={"file_id": fid, "field": "nope", "format": "zip"})
    assert r.status_code == 404
    r = client.post("/api/forms-pro/format", json={"file_id": fid, "field": "first", "comb": True})
    assert r.status_code == 422 and "max_len" in r.text
    r = client.post("/api/forms-pro/format", json={"file_id": fid, "field": "agree", "format": "zip"})
    assert r.status_code == 422
    r = client.post("/api/forms-pro/format", json={"file_id": fid, "field": "first", "format": "mask"})
    assert r.status_code == 422


# ---- calculations ----------------------------------------------------------------------------


def _co_names(doc: pymupdf.Document) -> list[str]:
    cat = doc.pdf_catalog()
    t, v = doc.xref_get_key(cat, "AcroForm")
    xref, prefix = (int(v.split()[0]), "") if t == "xref" else (cat, "AcroForm/")
    import re

    refs = [int(x) for x in re.findall(r"(\d+) 0 R", doc.xref_get_key(xref, prefix + "CO")[1])]
    return [doc.xref_get_key(x, "T")[1] for x in refs]


def test_sum_calculation_sets_co(client):
    fid = _form(client)
    body = {"file_id": fid, "field": "total", "kind": "predefined", "op": "sum", "fields": "qty, price"}
    res = _ok(client.post("/api/forms-pro/calculate", json=body))
    doc = _open(_out(client, res))
    c = _js(doc, _widgets(doc)["total"].xref, "C")
    assert 'AFSimple_Calculate("SUM", new Array("qty", "price"))' in c
    assert _co_names(doc) == ["total"]

    # sfn + range validation + explicit order
    calcs = {"file_id": res["outputs"][0]["file_id"], "calculations": [
        {"field": "first", "kind": "sfn", "expression": "(qty * price) - 1"},
        {"field": "qty", "kind": "validate", "range_min": 0, "range_max": 100},
    ]}
    res = _ok(client.post("/api/forms-pro/calculate", json=calcs))
    doc = _open(_out(client, res))
    ws = _widgets(doc)
    sfn = _js(doc, ws["first"].xref, "C")
    assert 'this.getField(\\"qty\\")' in sfn or 'this.getField("qty")' in sfn
    assert "AFRange_Validate(true, 0, true, 100)" in _js(doc, ws["qty"].xref, "V")
    assert _co_names(doc) == ["total", "first"]

    res = _ok(client.post("/api/forms-pro/calculation-order",
                          json={"file_id": res["outputs"][0]["file_id"], "order": ["first", "total"]}))
    assert _co_names(_open(_out(client, res))) == ["first", "total"]


def test_calculation_errors(client):
    fid = _form(client)
    r = client.post("/api/forms-pro/calculate", json={"file_id": fid, "field": "total", "fields": ["ghost"]})
    assert r.status_code == 404
    r = client.post("/api/forms-pro/calculate", json={"file_id": fid, "field": "total", "kind": "sfn",
                                                     "expression": "qty + ghost"})
    assert r.status_code == 422
    r = client.post("/api/forms-pro/calculation-order", json={"file_id": fid, "order": ["ghost"]})
    assert r.status_code == 404


# ---- tab order / arrange / duplicate / appearance ---------------------------------------------


def _annot_names(doc: pymupdf.Document, pno: int = 0) -> list[str]:
    import re

    page = doc[pno]
    refs = [int(x) for x in re.findall(r"(\d+) 0 R", doc.xref_get_key(page.xref, "Annots")[1])]
    names = []
    for x in refs:
        t = doc.xref_get_key(x, "T")
        if t[0] == "null":
            parent = doc.xref_get_key(x, "Parent")[1].split()[0]
            t = doc.xref_get_key(int(parent), "T")
        names.append(t[1])
    return names


def test_tab_order_modes(client):
    fid = _form(client)
    res = _ok(client.post("/api/forms-pro/tab-order", json={"file_id": fid, "mode": "columns", "pages": "1"}))
    doc = _open(_out(client, res))
    assert doc.xref_get_key(doc[0].xref, "Tabs")[1] == "/C"

    order = ["color", "agree", "total"]
    res = _ok(client.post("/api/forms-pro/tab-order", json={"file_id": fid, "mode": "explicit", "order": order}))
    doc = _open(_out(client, res))
    assert _annot_names(doc)[:3] == order
    assert res["data"]["pages"][0]["order"][:3] == order
    assert client.post("/api/forms-pro/tab-order", json={"file_id": fid, "mode": "explicit"}).status_code == 422


def test_arrange_align_and_distribute(client):
    fid = _form(client)
    res = _ok(client.post("/api/forms-pro/arrange", json={"file_id": fid, "fields": "first, total",
                                                          "action": "align-left"}))
    ws = _widgets(_open(_out(client, res)))
    assert abs(ws["total"].rect.x0 - 72) < 0.01 and abs(ws["total"].rect.width - 100) < 0.01
    assert abs(ws["total"].rect.y0 - 240) < 0.01 and abs(ws["total"].rect.y1 - 260) < 0.01
    res = _ok(client.post("/api/forms-pro/arrange", json={"file_id": fid, "fields": ["qty", "price", "agree"],
                                                          "action": "distribute-v"}))
    ws = _widgets(_open(_out(client, res)))
    gap1 = ws["price"].rect.y0 - ws["qty"].rect.y1
    gap2 = ws["agree"].rect.y0 - ws["price"].rect.y1
    assert abs(gap1 - gap2) < 0.01
    res = _ok(client.post("/api/forms-pro/arrange", json={"file_id": fid, "fields": ["first", "qty"],
                                                          "action": "same-size"}))
    ws = _widgets(_open(_out(client, res)))
    assert abs(ws["qty"].rect.width - ws["first"].rect.width) < 0.01
    r = client.post("/api/forms-pro/arrange", json={"file_id": fid, "fields": ["first"], "action": "align-top"})
    assert r.status_code == 422


def test_duplicate_to_pages_and_offsets(client):
    fid = _form(client, pages=3)
    fmt = _ok(client.post("/api/forms-pro/format", json={"file_id": fid, "field": "first", "format": "zip"}))
    body = {"file_id": fmt["outputs"][0]["file_id"], "field": "first", "pages": "all",
            "offsets": [{"dx": 0, "dy": 400}]}
    res = _ok(client.post("/api/forms-pro/duplicate", json=body))
    assert res["data"]["created"] == 3
    doc = _open(_out(client, res))
    by_page = {p.number: [w.field_name for w in p.widgets()] for p in doc}
    assert "first" in by_page[1] and "first" in by_page[2] and "first_1" in by_page[0]
    copy = next(w for w in doc[0].widgets() if w.field_name == "first_1")
    assert abs(copy.rect.y0 - 600) < 0.01
    assert "AFSpecial_Format(0)" in _js(doc, copy.xref, "F")
    assert client.post("/api/forms-pro/duplicate", json={"file_id": fid, "field": "first"}).status_code == 422


def test_bulk_appearance(client):
    fid = _form(client)
    body = {"file_id": fid, "fields": "first, qty", "font_size": 0, "bg_color": "#ffff00",
            "border_color": "#ff0000", "border_width": 2, "border_style": "dashed", "tooltip": "Fill me",
            "read_only": True, "required": True}
    res = _ok(client.post("/api/forms-pro/appearance", json=body))
    assert res["data"]["updated"] == 2
    ws = _widgets(_open(_out(client, res)))
    w = ws["first"]
    assert w.field_flags & 1 and w.field_flags & 2
    assert w.field_label == "Fill me" and w.border_width == 2
    assert w.fill_color and abs(w.fill_color[2]) < 0.01
    assert not (ws["price"].field_flags & 1)
    r = client.post("/api/forms-pro/appearance", json={"file_id": fid, "fields": ["ghost"]})
    assert r.status_code == 404


# ---- auto-detect -------------------------------------------------------------------------------


def _flat_form_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Application form", fontsize=16)
    page.insert_text((72, 160), "Name: ____________________", fontsize=11)
    page.insert_text((72, 220), "Comments", fontsize=11)
    page.draw_rect(pymupdf.Rect(72, 230, 400, 300), color=(0, 0, 0), width=1)
    page.draw_rect(pymupdf.Rect(72, 330, 84, 342), color=(0, 0, 0), width=1)
    page.insert_text((90, 340), "I agree", fontsize=11)
    page.insert_text((72, 400), "Date: DD/MM/YYYY", fontsize=11)
    page.insert_text((72, 470), "Signature", fontsize=11)
    page.draw_line((150, 472), (350, 472), color=(0, 0, 0), width=0.8)
    data = doc.tobytes()
    doc.close()
    return data


def test_detect_and_apply(client):
    f = upload(client, _flat_form_pdf(), "flat.pdf")
    res = _ok(client.post("/api/forms-pro/detect", json={"file_id": f["file_id"]}))
    assert res["outputs"] == []
    props = res["data"]["proposals"]
    by_name = {p["suggested_name"]: p for p in props}
    assert "name" in by_name and by_name["name"]["type"] == "text"
    assert by_name["name"]["rect"][0] > 100  # after the label
    box = [p for p in props if p["source"] == "box" and p["type"] == "multiline"]
    assert box and abs(box[0]["rect"][0] - 72) < 2 and box[0]["label"] == "Comments"
    assert any(p["type"] == "checkbox" and p["label"] == "I agree" for p in props)
    assert any(p["type"] == "date" for p in props)
    assert any(p["type"] == "signature" for p in props)

    res = _ok(client.post("/api/forms-pro/detect/apply", json={"file_id": f["file_id"], "proposals": props}))
    assert res["data"]["added"] == len(props)
    doc = _open(_out(client, res))
    ws = _widgets(doc)
    assert ws["name"].field_type == pymupdf.PDF_WIDGET_TYPE_TEXT
    assert any(w.field_type == pymupdf.PDF_WIDGET_TYPE_CHECKBOX for w in ws.values())
    assert "Application form" in doc[0].get_text()


def test_detect_apply_nothing_found(client):
    doc = pymupdf.open()
    doc.new_page()
    f = upload(client, doc.tobytes(), "blank.pdf")
    assert _ok(client.post("/api/forms-pro/detect", json={"file_id": f["file_id"]}))["data"]["count"] == 0
    assert client.post("/api/forms-pro/detect/apply", json={"file_id": f["file_id"]}).status_code == 400


# ---- data formats --------------------------------------------------------------------------------


def test_fdf_export_import_roundtrip(client):
    fid = _form(client)
    filled = _fill(client, fid, {"first": "Zoë (test)", "qty": "3", "agree": True, "color": "green"})
    res = _ok(client.post("/api/forms-pro/export", json={"file_id": filled, "format": "fdf"}))
    fdf = _out(client, res)
    assert fdf.startswith(b"%FDF-1.2") and b"/FDF <<" in fdf and b"/Fields [" in fdf and b"/F (form" in fdf
    assert b"/V /Yes" in fdf or b"/V /On" in fdf
    data_id = res["outputs"][0]["file_id"]

    res = _ok(client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": data_id}))
    assert res["data"]["filled"] >= 4 and res["data"]["missing"] == []
    ws = _widgets(_open(_out(client, res)))
    assert ws["first"].field_value == "Zoë (test)"
    assert ws["agree"].field_value not in (None, "Off", False, "")
    assert ws["color"].field_value == "green"


@pytest.mark.parametrize("fmt", ["xfdf", "xml", "csv", "json"])
def test_other_formats_roundtrip(client, fmt):
    fid = _form(client)
    filled = _fill(client, fid, {"first": "Grace", "qty": "7", "agree": True})
    res = _ok(client.post("/api/forms-pro/export", json={"file_id": filled, "format": fmt}))
    assert res["outputs"][0]["name"].endswith("." + fmt)
    res = _ok(client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": res["outputs"][0]["file_id"]}))
    ws = _widgets(_open(_out(client, res)))
    assert ws["first"].field_value == "Grace" and ws["qty"].field_value == "7"
    assert ws["agree"].field_value not in (None, "Off", False, "")


def test_import_bad_data(client):
    fid = _form(client)
    bad = upload(client, b"<not xml", "data.xml", "application/xml")
    r = client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": bad["file_id"]})
    assert r.status_code == 422
    plain = upload(client, make_pdf(1), "plain.pdf")
    r = client.post("/api/forms-pro/export", json={"file_id": plain["file_id"], "format": "fdf"})
    assert r.status_code == 400


# ---- responses -------------------------------------------------------------------------------------


def test_merge_responses_csv(client):
    fid = _form(client)
    a = _fill(client, fid, {"first": "Ada", "qty": "1", "agree": True})
    b = _fill(client, fid, {"first": "Grace", "qty": "2"})
    res = _ok(client.post("/api/forms-pro/responses/merge", json={"file_ids": [a, b], "output": "csv"}))
    assert res["data"]["responses"] == 2
    text = _out(client, res).decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 2
    assert rows[0]["first"] == "Ada" and rows[1]["first"] == "Grace"
    assert rows[0]["agree"] == "Yes" and rows[1]["agree"] == "Off"
    assert "file" in rows[0] and "submitted" in rows[0]


def test_merge_responses_xlsx_json_and_fdf(client):
    from openpyxl import load_workbook

    fid = _form(client)
    a = _fill(client, fid, {"first": "Ada"})
    fdf = _ok(client.post("/api/forms-pro/export", json={"file_id": _fill(client, fid, {"first": "Bob"}),
                                                         "format": "fdf"}))["outputs"][0]["file_id"]
    res = _ok(client.post("/api/forms-pro/responses/merge", json={"file_ids": [a, fdf], "output": "xlsx",
                                                                  "include_submit_time": False}))
    wb = load_workbook(io.BytesIO(_out(client, res)))
    ws = wb.active
    header = [c.value for c in ws[1]]
    assert header[0] == "file" and "first" in header and "submitted" not in header
    assert ws.max_row == 3 and ws[1][0].font.bold
    col = header.index("first")
    assert [ws.cell(row=i, column=col + 1).value for i in (2, 3)] == ["Ada", "Bob"]

    res = _ok(client.post("/api/forms-pro/responses/merge", json={"file_ids": [a], "output": "json",
                                                                  "include_filename": False}))
    data = json.loads(_out(client, res))
    assert data[0]["first"] == "Ada" and "file" not in data[0]


def test_merge_responses_errors(client):
    bad = upload(client, b"%PDF-1.4 garbage", "broken.pdf")
    r = client.post("/api/forms-pro/responses/merge", json={"file_ids": []})
    assert r.status_code == 422
    r = client.post("/api/forms-pro/responses/merge", json={"file_ids": ["missing-id"]})
    assert r.status_code in (400, 404)
    _ = bad


def test_plan_metadata_merged():
    from app import plans

    assert plans.TOOL_TIERS.get("form-responses") == "pro"
    assert "form-responses" in plans.MULTI_INPUT_TOOLS
    assert ("POST", "/api/forms-pro/detect") in plans.ROUTE_TOOLS


def test_layout_tools_keep_barcode_appearance(client):
    fid = _form(client)
    body = {"file_id": fid, "type": "barcode", "name": "code", "page": 1, "rect": "350,500,450,600"}
    res = _ok(client.post("/api/forms-pro/add-fields", json=body))
    fid = res["outputs"][0]["file_id"]
    before, _ = _barcode_stream(_out(client, res), "code")
    res = _ok(client.post("/api/forms-pro/arrange", json={"file_id": fid, "fields": ["first", "code"],
                                                          "action": "align-left"}))
    moved, _ = _barcode_stream(_out(client, res), "code")
    assert moved == before
    assert abs(_widgets(_open(_out(client, res)))["code"].rect.x0 - 72) < 0.01
    res = _ok(client.post("/api/forms-pro/appearance", json={"file_id": fid, "fields": "code", "tooltip": "Scan"}))
    styled, _ = _barcode_stream(_out(client, res), "code")
    assert styled == before


def test_generic_form_bodies(client):
    """The flat option bodies the generic tool page posts (blank strings, tri-state selects)."""
    fid = _form(client)
    res = _ok(client.post("/api/forms-pro/duplicate", json={"file_id": fid, "field": "qty", "pages": "",
                                                            "dx": 0, "dy": 30, "copies": 3, "name_pattern": ""}))
    assert [f["name"] for f in res["data"]["fields"]] == ["qty_1", "qty_2", "qty_3"]
    body = {"file_id": fid, "fields": "", "bg_color": "", "border_color": "none", "text_color": "",
            "tooltip": "", "read_only": "yes", "required": "keep", "border_style": "keep"}
    res = _ok(client.post("/api/forms-pro/appearance", json=body))
    ws = _widgets(_open(_out(client, res)))
    assert ws["first"].field_flags & 1 and not ws["first"].field_flags & 2
    assert not ws["first"].border_color
    r = client.post("/api/forms-pro/appearance", json={"file_id": fid, "bg_color": "#zz"})
    assert r.status_code == 422
    res = _ok(client.post("/api/forms-pro/format", json={"file_id": fid, "field": "price", "format": "number",
                                                         "currency_symbol": "", "mask": "", "default": ""}))
    doc = _open(_out(client, res))
    assert "AFNumber_Format(2, 0, 0, 0" in _js(doc, _widgets(doc)["price"].xref, "F")
    res = _ok(client.post("/api/forms-pro/calculate", json={"file_id": fid, "field": "total", "kind": "predefined",
                                                            "op": "average", "fields": "qty,price", "expression": ""}))
    doc = _open(_out(client, res))
    assert '"AVG"' in _js(doc, _widgets(doc)["total"].xref, "C")


# ---- review fixes ------------------------------------------------------------------------------


def test_appearance_font_size_and_text_color(client):
    fid = _form(client)
    body = {"file_id": fid, "fields": ["first"], "font_size": 18, "text_color": "#ff0000"}
    res = _ok(client.post("/api/forms-pro/appearance", json=body))
    doc = _open(_out(client, res))
    w = _widgets(doc)["first"]
    assert w.text_fontsize == 18
    assert [round(c, 2) for c in w.text_color] == [1, 0, 0]
    da = _field_key(doc, w.xref, "DA")
    assert "/Helv 18 Tf" in da and "1 0 0 rg" in da
    # font size 0 = auto-fit
    res = _ok(client.post("/api/forms-pro/appearance", json={"file_id": fid, "fields": "qty", "font_size": 0}))
    doc = _open(_out(client, res))
    w = _widgets(doc)["qty"]
    assert "/Helv 0 Tf" in _field_key(doc, w.xref, "DA")


def test_rewrite_da():
    from app.tools.forms_advanced import rewrite_da

    assert rewrite_da("0 0 0 rg /Helv 11 Tf", 14, None) == "0 0 0 rg /Helv 14 Tf"
    assert rewrite_da("/TiRo 9 Tf 0 g", None, (0, 0, 1)) == "0 0 1 rg /TiRo 9 Tf"
    assert rewrite_da(None, 0, None) == "0 g /Helv 0 Tf"


def test_format_password_flag_from_generic_form(client):
    fid = _form(client)
    body = {"file_id": fid, "field": "first", "format": "keep", "password_input": "yes", "password": ""}
    res = _ok(client.post("/api/forms-pro/format", json=body))
    w = _widgets(_open(_out(client, res)))["first"]
    assert w.field_flags & (1 << 13)


def test_mask_sets_format_and_keystroke(client):
    fid = _form(client)
    num = _ok(client.post("/api/forms-pro/format", json={"file_id": fid, "field": "first", "format": "number"}))
    res = _ok(client.post("/api/forms-pro/format", json={
        "file_id": num["outputs"][0]["file_id"], "field": "first", "format": "mask", "mask": "AAA-9999"}))
    doc = _open(_out(client, res))
    w = _widgets(doc)["first"]
    assert "AFSpecial_KeystrokeEx" in _js(doc, w.xref, "F") and "AAA-9999" in _js(doc, w.xref, "F")
    assert "AFSpecial_KeystrokeEx" in _js(doc, w.xref, "K")


def test_calculation_nested_range_and_sfn_exponent(client):
    fid = _form(client)
    calcs = [{"field": "total", "op": "average", "fields": ["qty", "price"], "range": {"min": 0, "max": 100}}]
    res = _ok(client.post("/api/forms-pro/calculate", json={"file_id": fid, "calculations": calcs}))
    doc = _open(_out(client, res))
    w = _widgets(doc)["total"]
    assert "AFRange_Validate(true, 0, true, 100)" in _js(doc, w.xref, "V")
    assert "AFSimple_Calculate" in _js(doc, w.xref, "C")
    # validate-only with the nested shape
    res = _ok(client.post("/api/forms-pro/calculate", json={
        "file_id": fid, "calculations": [{"field": "qty", "kind": "validate", "range": {"min": 1}}]}))
    doc = _open(_out(client, res))
    assert "AFRange_Validate(true, 1, false, 0)" in _js(doc, _widgets(doc)["qty"].xref, "V")
    bad = client.post("/api/forms-pro/calculate", json={
        "file_id": fid, "calculations": [{"field": "qty", "kind": "validate", "range": {"low": 1}}]})
    assert bad.status_code == 422
    # numbers with exponents are literals, not field names
    res = _ok(client.post("/api/forms-pro/calculate", json={
        "file_id": fid, "calculations": [{"field": "total", "kind": "sfn", "expression": "qty * 1e3 + .5"}]}))
    doc = _open(_out(client, res))
    script = _js(doc, _widgets(doc)["total"].xref, "C")
    assert "* 1e3 + .5" in script and "qty" in script


def test_tab_order_newline_separated(client):
    fid = _form(client)
    res = _ok(client.post("/api/forms-pro/tab-order", json={
        "file_id": fid, "pages": "1", "mode": "explicit", "order": "agree\nqty"}))
    assert res["data"]["pages"][0]["order"][:2] == ["agree", "qty"]


def _listbox_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_LISTBOX
    w.field_name = "colors"
    w.rect = pymupdf.Rect(72, 72, 220, 140)
    w.choice_values = ["Red", "Green", "Blue"]
    w.field_flags = 1 << 21  # MultiSelect
    page.add_widget(w)
    t = pymupdf.Widget()
    t.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    t.field_name = "name"
    t.rect = pymupdf.Rect(72, 160, 220, 180)
    page.add_widget(t)
    data = doc.tobytes()
    doc.close()
    return data


def test_import_multiselect_listbox_and_fdf_roundtrip(client):
    fid = upload(client, _listbox_pdf(), "lb.pdf")["file_id"]
    data = upload(client, json.dumps({"colors": ["Green", "Blue"], "name": "Ada"}).encode(), "d.json",
                  "application/json")
    res = _ok(client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": data["file_id"]}))
    assert res["data"]["filled"] == 2 and not res["warnings"]
    filled = res["outputs"][0]["file_id"]
    doc = _open(_out(client, res))
    w = _widgets(doc)["colors"]
    fx = int(doc.xref_get_key(w.xref, "Parent")[1].split()[0])
    assert doc.xref_get_key(fx, "V")[1].replace(" ", "") == "[(Green)(Blue)]"
    assert doc.xref_get_key(fx, "I")[1].replace(" ", "") == "[12]"
    exp = _ok(client.post("/api/forms-pro/export", json={"file_id": filled, "format": "fdf"}))
    assert exp["data"]["fields"]["colors"] == ["Green", "Blue"]
    assert b"[(Green) (Blue)]" in _out(client, exp)
    # FDF back into a fresh copy
    fdf_id = exp["outputs"][0]["file_id"]
    res = _ok(client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": fdf_id}))
    exp2 = _ok(client.post("/api/forms-pro/export", json={"file_id": res["outputs"][0]["file_id"], "format": "json"}))
    assert exp2["data"]["fields"]["colors"] == ["Green", "Blue"] and exp2["data"]["fields"]["name"] == "Ada"


def _png() -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
    pix.clear_with(200)
    return pix.tobytes("png")


def test_import_rejects_pdf_and_binary_data(client):
    fid = _form(client)
    pdf = upload(client, make_pdf(1), "other.pdf")
    r = client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": pdf["file_id"]})
    assert r.status_code == 422 and "PDF" in r.json()["detail"]
    png = upload(client, _png(), "pic.png", "image/png")
    r = client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": png["file_id"]})
    assert r.status_code == 422


def test_merge_xlsx_control_chars_collisions_and_binary(client):
    from openpyxl import load_workbook

    fields = BASE_FIELDS + [{"type": "text", "name": "file", "page": 1, "rect": [300, 400, 400, 420]}]
    fid = _form(client, fields=fields)
    a = _fill(client, fid, {"first": "a\x0bb", "file": "collides"})
    b = _fill(client, fid, {"first": "Grace"})
    png = upload(client, _png(), "pic.png", "image/png")["file_id"]
    res = _ok(client.post("/api/forms-pro/responses/merge", json={"file_ids": [a, b, png], "output": "xlsx"}))
    assert res["data"]["responses"] == 2
    assert any("pic.png" in w for w in res["warnings"])
    header = res["data"]["columns"]
    assert header.count("file") == 1 and "_file" in header and "submitted" in header
    ws = load_workbook(io.BytesIO(_out(client, res))).active
    head = [c.value for c in ws[1]]
    row = {h: ws.cell(row=2, column=i + 1).value for i, h in enumerate(head)}
    assert row["first"] == "ab" and row["file"] == "collides" and row["_file"].endswith(".pdf")
    assert row["submitted"]  # falls back to the upload time
    assert ws.max_row == 3


def test_rotated_page_barcode_orientation(client):
    doc = pymupdf.open()
    page = doc.new_page()
    page.set_rotation(90)
    fid = upload(client, doc.tobytes(), "rot.pdf")["file_id"]
    body = {"file_id": fid, "fields": [{"type": "barcode", "name": "bc", "rect": [100, 100, 400, 160],
                                        "barcode": {"symbology": "pdf417"}}]}
    res = _ok(client.post("/api/forms-pro/add-fields", json=body))
    data = _out(client, res)
    with pikepdf.open(io.BytesIO(data)) as pdf:
        annot = pdf.pages[0].Annots[0]
        assert int(annot.MK.R) == 90
        form = annot.AP.N
        assert [round(float(v)) for v in form.BBox] == [0, 0, 300, 60]
        assert [int(v) for v in form.Matrix] == [0, 1, -1, 0, 0, 0]
    # the rendered (displayed) barcode is wider than tall, inside the requested rect
    out = _open(data)
    pix = out[0].get_pixmap(clip=pymupdf.Rect(90, 90, 410, 170))
    dark = [(i % pix.width, i // pix.width) for i, v in enumerate(pix.samples[:: pix.n]) if v < 100]
    xs, ys = [d[0] for d in dark], [d[1] for d in dark]
    assert dark and max(xs) - min(xs) > 2 * (max(ys) - min(ys))


def test_barcode_keeps_existing_doc_javascript_kids(client):
    pdf = pikepdf.open(io.BytesIO(make_pdf(1)))
    js = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("var a = 1;")))
    limits = pikepdf.Array([pikepdf.String("Zeta"), pikepdf.String("Zeta")])
    leaf = pdf.make_indirect(pikepdf.Dictionary(Names=pikepdf.Array([pikepdf.String("Zeta"), js]), Limits=limits))
    pdf.Root.Names = pikepdf.Dictionary(JavaScript=pikepdf.Dictionary(Kids=pikepdf.Array([leaf])))
    buf = io.BytesIO()
    pdf.save(buf)
    fid = upload(client, buf.getvalue(), "js.pdf")["file_id"]
    body = {"file_id": fid, "fields": [{"type": "barcode", "name": "bc", "rect": [100, 100, 200, 200]}]}
    res = _ok(client.post("/api/forms-pro/add-fields", json=body))
    with pikepdf.open(io.BytesIO(_out(client, res))) as out:
        arr = out.Root.Names.JavaScript.Names
        keys = [str(arr[i]) for i in range(0, len(arr), 2)]
        assert keys == ["FolioBarcodes", "Zeta"]
        assert "var a" in str(arr[3].JS)


# ---- tab-delimited text ---------------------------------------------------------------------------


def test_txt_export_header_and_one_row(client):
    fid = _form(client)
    filled = _fill(client, fid, {"first": "Ada\tLovelace", "qty": "2", "agree": True})
    res = _ok(client.post("/api/forms-pro/export", json={"file_id": filled, "format": "txt"}))
    assert res["outputs"][0]["name"].endswith(".txt")
    text = _out(client, res).decode("utf-8-sig")
    lines = [ln for ln in text.splitlines() if ln]
    assert len(lines) == 2
    header, row = lines[0].split("\t"), lines[1].split("\t")
    assert len(header) == len(row) and "first" in header and "qty" in header
    assert row[header.index("first")] == "Ada Lovelace"
    assert row[header.index("qty")] == "2"


def test_txt_import_picks_row(client):
    fid = _form(client)
    data = b"first\tqty\tagree\r\nAlice\t1\tOff\r\nBob\t5\tYes\r\n\r\nCarol\t9\tOff\r\n"
    up = upload(client, data, "people.txt", "text/plain")
    res = _ok(client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": up["file_id"], "row": 2}))
    assert res["data"]["row"] == 2 and res["data"]["rows"] == 3
    ws = _widgets(_open(_out(client, res)))
    assert ws["first"].field_value == "Bob" and ws["qty"].field_value == "5"
    assert ws["agree"].field_value not in (None, "Off", False, "")
    res = _ok(client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": up["file_id"]}))
    assert _widgets(_open(_out(client, res)))["first"].field_value == "Alice"
    r = client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": up["file_id"], "row": 7})
    assert r.status_code == 422 and "3 data row" in r.text
    r = client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": up["file_id"], "row": 0})
    assert r.status_code == 422
    # tab-delimited content without the .txt extension is still detected
    up2 = upload(client, b"first\tqty\nZed\t4\n", "data", "application/octet-stream")
    res = _ok(client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": up2["file_id"]}))
    assert _widgets(_open(_out(client, res)))["first"].field_value == "Zed"


def test_txt_roundtrip(client):
    fid = _form(client)
    filled = _fill(client, fid, {"first": "Grace", "qty": "7"})
    res = _ok(client.post("/api/forms-pro/export", json={"file_id": filled, "format": "txt"}))
    res = _ok(client.post("/api/forms-pro/import", json={"file_id": fid, "data_file_id": res["outputs"][0]["file_id"]}))
    ws = _widgets(_open(_out(client, res)))
    assert ws["first"].field_value == "Grace" and ws["qty"].field_value == "7"


# ---- enable Reader saving --------------------------------------------------------------------------


def _with_usage_rights(data: bytes, need_appearances: bool = True) -> bytes:
    pdf = pikepdf.open(io.BytesIO(data))
    sig = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Sig, Filter=pikepdf.Name("/Adobe.PPKLite")))
    pdf.Root.Perms = pikepdf.Dictionary(UR3=sig)
    if need_appearances:
        pdf.Root.AcroForm.NeedAppearances = True
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_reader_enable_strips_ur3_and_generates_appearances(client):
    fid = _form(client)
    filled = _fill(client, fid, {"first": "Linus"})
    raw = download(client, {"download_url": f"/api/files/{filled}/download"})
    up = upload(client, _with_usage_rights(raw), "rights.pdf")
    res = _ok(client.post("/api/forms-pro/reader-enable", json={"file_id": up["file_id"]}))
    d = res["data"]
    assert d["removed_usage_rights"] == ["UR3"] and d["had_need_appearances"] is True
    assert d["generated_appearances"] is True
    assert any("without special usage rights" in n for n in d["notes"])
    with pikepdf.open(io.BytesIO(_out(client, res))) as pdf:
        assert "/Perms" not in pdf.Root
        assert "/NeedAppearances" not in pdf.Root.AcroForm
    # a clean form still succeeds and says there was nothing to strip
    res = _ok(client.post("/api/forms-pro/reader-enable", json={"file_id": fid}))
    assert res["data"]["removed_usage_rights"] == []


def test_reader_enable_refusals(client):
    plain = upload(client, make_pdf(1), "plain.pdf")
    assert client.post("/api/forms-pro/reader-enable", json={"file_id": plain["file_id"]}).status_code == 400
    fid = _form(client)
    r = client.get(f"/api/files/{fid}/download")
    assert r.status_code == 200
    pdf = pikepdf.open(io.BytesIO(r.content))
    buf = io.BytesIO()
    no_fill = pikepdf.Permissions(modify_form=False, modify_annotation=False)
    pdf.save(buf, encryption=pikepdf.Encryption(user="", owner="owner-secret", allow=no_fill))
    locked = upload(client, buf.getvalue(), "locked.pdf")
    r = client.post("/api/forms-pro/reader-enable", json={"file_id": locked["file_id"]})
    assert r.status_code == 403 and "do not allow filling" in r.text
    # with the owner password the form can be enabled and stays encrypted
    body = {"file_id": locked["file_id"], "password": "owner-secret"}
    res = _ok(client.post("/api/forms-pro/reader-enable", json=body))
    assert any("stays encrypted" in n for n in res["data"]["notes"])
