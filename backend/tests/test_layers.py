from __future__ import annotations

import io

import pikepdf
import pymupdf

from .conftest import download, make_pdf, upload

# Saving renumbers objects, so every response reports xrefs of its *output* file. Tests therefore
# look layers up by name in the file they are about to operate on.


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _png_bytes(size: int = 24, gray: int = 90) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, size, size), 0)
    pix.clear_with(gray)
    return pix.tobytes("png")


def _layered_pdf() -> tuple[bytes, int, int]:
    """Two pages; layer A (on) and layer B (off) carrying text, an image and an annotation."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    a = doc.add_ocg("Layer A", on=1)
    b = doc.add_ocg("Layer B", on=0)
    page.insert_text((72, 72), "visible text", fontsize=14, oc=a)
    page.insert_text((72, 120), "hidden text", fontsize=14, oc=b)
    page.insert_text((72, 160), "plain text", fontsize=14)
    page.insert_image(pymupdf.Rect(100, 300, 200, 400), stream=_png_bytes(), oc=b)
    annot = page.add_rect_annot(pymupdf.Rect(300, 300, 400, 400))
    annot.set_colors(stroke=(1, 0, 0))
    annot.update()
    annot.set_oc(b)
    page2 = doc.new_page(width=595, height=842)
    page2.insert_text((72, 72), "page two on A", fontsize=14, oc=a)
    data = doc.tobytes()
    doc.close()
    return data, a, b


def _layers(client, file_id: str) -> dict:
    r = client.get(f"/api/layers/{file_id}")
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _by_name(data: dict) -> dict[str, dict]:
    return {layer["name"]: layer for layer in data["layers"]}


def _ids(client, file_id: str) -> dict[str, int]:
    return {layer["name"]: layer["xref"] for layer in _layers(client, file_id)["layers"]}


def _fid(r) -> str:
    assert r.status_code == 200, r.text
    return r.json()["outputs"][0]["file_id"]


# ---- listing -----------------------------------------------------------------------------------


def test_list_layers(client):
    data, a, b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    d = _layers(client, f["file_id"])  # listing does not rewrite the file: xrefs are the original ones
    assert d["has_layers"] and d["layer_count"] == 2 and d["hidden_count"] == 1
    by = _by_name(d)
    assert by["Layer A"]["xref"] == a and by["Layer A"]["on"] is True and by["Layer A"]["pages"] == [1, 2]
    assert by["Layer B"]["xref"] == b and by["Layer B"]["on"] is False and by["Layer B"]["pages"] == [1]
    assert by["Layer A"]["locked"] is False and by["Layer A"]["intent"] == "View"
    assert by["Layer B"]["print"] == "inherit"
    assert [n["xref"] for n in d["order"]] == [a, b]
    assert d["base_state"] == "on" and d["rb_groups"] == []


def test_list_without_layers_and_errors(client):
    f = upload(client, make_pdf(2), "plain.pdf")
    d = _layers(client, f["file_id"])
    assert d["has_layers"] is False and d["layers"] == []
    r = client.post("/api/layers/visibility", json={"file_id": f["file_id"], "changes": [{"xref": 5, "on": False}]})
    assert r.status_code == 400 and "no layers" in r.json()["detail"]
    assert client.get("/api/layers/" + "0" * 32).status_code == 404
    txt = upload(client, b"hello", "note.txt", "text/plain")
    assert client.get(f"/api/layers/{txt['file_id']}").status_code == 400


# ---- visibility / rename / lock / create / reorder -------------------------------------------------


def test_visibility_default_and_usage(client):
    data, a, b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    body = {"file_id": f["file_id"], "changes": [{"xref": a, "on": False}, {"xref": b, "on": True}]}
    r = client.post("/api/layers/visibility", json=body)
    fid = _fid(r)
    assert r.json()["data"]["hidden_count"] == 1
    ids = _ids(client, fid)
    # the reported xrefs refer to the output file
    assert {c["name"]: c["xref"] for c in r.json()["data"]["changed"]} == ids
    doc = _open(download(client, r.json()["outputs"][0]))
    assert doc.get_layer() == {"on": [ids["Layer B"]], "off": [ids["Layer A"]]}
    assert "hidden text" in doc[0].get_text() and "visible text" not in doc[0].get_text()
    d = _by_name(_layers(client, fid))
    assert d["Layer A"]["on"] is False and d["Layer B"]["on"] is True

    r = client.post(
        "/api/layers/visibility",
        json={"file_id": f["file_id"], "changes": [{"xref": b, "on": False}], "apply_to": "print"},
    )
    fid = _fid(r)
    nb = _ids(client, fid)["Layer B"]
    pdf = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    ocg = pdf.get_object((nb, 0))
    assert ocg.Usage.Print.PrintState == pikepdf.Name.OFF
    as_ = pdf.Root.OCProperties.D.AS
    assert any(u.Event == pikepdf.Name.Print and any(o.objgen[0] == nb for o in u.OCGs) for u in as_)
    assert pdf.Root.OCProperties.D.OFF[0].objgen[0] == nb  # default visibility untouched
    d = _by_name(_layers(client, fid))
    assert d["Layer B"]["print"] == "off" and d["Layer B"]["export"] == "inherit"

    r = client.post(
        "/api/layers/visibility",
        json={"file_id": f["file_id"], "changes": [{"xref": b, "on": True}], "apply_to": "all"},
    )
    d = _by_name(_layers(client, _fid(r)))
    assert d["Layer B"] == {**d["Layer B"], "on": True, "print": "on", "export": "on", "view": "on"}

    r = client.post("/api/layers/visibility", json={"file_id": f["file_id"], "changes": [{"xref": 999, "on": True}]})
    assert r.status_code == 404
    assert client.post("/api/layers/visibility", json={"file_id": f["file_id"], "changes": []}).status_code == 422


def test_rename_lock_create(client):
    data, a, _b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    r = client.post("/api/layers/rename", json={"file_id": f["file_id"], "xref": a, "name": "Dimensions"})
    fid = _fid(r)
    ids = _ids(client, fid)
    assert set(ids) == {"Dimensions", "Layer B"}
    d = r.json()["data"]
    assert d["xref"] == ids["Dimensions"] and d["old_name"] == "Layer A" and d["name"] == "Dimensions"
    assert _open(download(client, r.json()["outputs"][0])).get_ocgs()[ids["Dimensions"]]["name"] == "Dimensions"
    body = {"file_id": fid, "xref": ids["Dimensions"], "name": "  "}
    assert client.post("/api/layers/rename", json=body).status_code == 400
    assert client.post("/api/layers/rename", json={"file_id": fid, "xref": 77, "name": "x"}).status_code == 404

    r = client.post("/api/layers/lock", json={"file_id": fid, "xref": ids["Layer B"], "locked": True})
    fid = _fid(r)
    ids = _ids(client, fid)
    assert r.json()["data"]["locked_layers"] == [ids["Layer B"]]
    assert _by_name(_layers(client, fid))["Layer B"]["locked"] is True
    r = client.post("/api/layers/lock", json={"file_id": fid, "xref": ids["Layer B"], "locked": False})
    assert _by_name(_layers(client, _fid(r)))["Layer B"]["locked"] is False

    r = client.post("/api/layers/create", json={"file_id": fid, "name": "Notes", "on": False, "intent": "design"})
    new_fid = _fid(r)
    new = r.json()["data"]["xref"]
    assert r.json()["data"]["layer_count"] == 3
    d = _layers(client, new_fid)
    by = _by_name(d)
    assert by["Notes"]["xref"] == new and by["Notes"]["on"] is False and by["Notes"]["intent"] == "Design"
    assert by["Notes"]["pages"] == [] and by["Notes"]["in_panel"] is True
    assert [n["name"] for n in d["order"]] == ["Dimensions", "Layer B", "Notes"]

    # creating a layer in a document without layers builds /OCProperties from scratch
    plain = upload(client, make_pdf(1), "plain.pdf")
    r = client.post("/api/layers/create", json={"file_id": plain["file_id"], "name": "First"})
    d = _layers(client, _fid(r))
    assert d["layer_count"] == 1 and d["layers"][0]["name"] == "First" and d["layers"][0]["on"] is True
    assert d["layers"][0]["xref"] == r.json()["data"]["xref"]
    assert client.post("/api/layers/create", json={"file_id": plain["file_id"], "name": " "}).status_code == 400


def test_reorder_with_groups(client):
    data, _a, _b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    r = client.post("/api/layers/create", json={"file_id": f["file_id"], "name": "C"})
    fid = _fid(r)
    ids = _ids(client, fid)
    a, b, c = ids["Layer A"], ids["Layer B"], ids["C"]
    r = client.post("/api/layers/reorder", json={"file_id": fid, "order": [c, ["Drawings", b, a]]})
    out_fid = _fid(r)
    tree = r.json()["data"]["order"]
    assert tree[0]["name"] == "C"
    assert tree[1]["xref"] is None and tree[1]["name"] == "Drawings"
    assert [n["name"] for n in tree[1]["children"]] == ["Layer B", "Layer A"]
    assert tree == _layers(client, out_fid)["order"]  # response xrefs match the output file
    pdf = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    order = pdf.Root.OCProperties.D.Order
    assert str(order[0].Name) == "C" and str(order[1][0]) == "Drawings" and str(order[1][1].Name) == "Layer B"

    # a layer parented under another layer (OCG followed by an array)
    r = client.post("/api/layers/reorder", json={"file_id": fid, "order": [a, [b]]})
    tree = r.json()["data"]["order"]
    assert tree == _layers(client, _fid(r))["order"]
    assert tree[0]["name"] == "Layer A" and [n["name"] for n in tree[0]["children"]] == ["Layer B"]
    assert tree[1]["name"] == "C" and "appended" in r.json()["warnings"][0]

    assert client.post("/api/layers/reorder", json={"file_id": fid, "order": [a, a]}).status_code == 400
    assert client.post("/api/layers/reorder", json={"file_id": fid, "order": [a, 4242]}).status_code == 404
    assert client.post("/api/layers/reorder", json={"file_id": fid, "order": ["label", a]}).status_code == 400


# ---- flatten / delete / merge ----------------------------------------------------------------------


def test_flatten_visible_only_matches_rendering(client):
    data, _a, b = _layered_pdf()
    original = _open(data)
    before = [p.get_pixmap().samples for p in original]
    assert "hidden text" not in original[0].get_text()  # present in the file, but not displayed
    f = upload(client, data, "layers.pdf")
    r = client.post("/api/layers/flatten", json={"file_id": f["file_id"], "mode": "visible-only"})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["layers_removed"] == 2 and d["hidden_layers"] == [{"input_xref": b, "name": "Layer B"}]
    assert d["removed_annotations"] == 1 and d["removed_xobjects"] == 1
    raw = download(client, r.json()["outputs"][0])
    out = _open(raw)
    assert out.get_ocgs() == {} and out.page_count == 2
    text = out[0].get_text()
    assert "visible text" in text and "plain text" in text and "hidden text" not in text
    assert "page two on A" in out[1].get_text()
    assert out[0].get_images() == [] and len(list(out[0].annots())) == 0
    assert out[0].get_oc_items() == []
    assert [p.get_pixmap().samples for p in out] == before
    assert b"/OCProperties" not in raw

    r = client.post("/api/layers/flatten", json={"file_id": f["file_id"], "mode": "all"})
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.get_ocgs() == {} and "hidden text" in out[0].get_text() and len(out[0].get_images()) == 1
    assert len(list(out[0].annots())) == 1

    plain = upload(client, make_pdf(1), "plain.pdf")
    assert client.post("/api/layers/flatten", json={"file_id": plain["file_id"]}).status_code == 400


def test_flatten_evaluates_ocmd_and_nested_forms(client):
    doc = pymupdf.open()
    page = doc.new_page()
    a = doc.add_ocg("A", on=1)
    b = doc.add_ocg("B", on=0)
    all_on = doc.set_ocmd(ocgs=[a, b], policy="AllOn")
    any_on = doc.set_ocmd(ocgs=[a, b], policy="AnyOn")
    not_b = doc.set_ocmd(ve=["not", b])
    page.insert_text((72, 72), "needs both", oc=all_on)
    page.insert_text((72, 100), "needs one", oc=any_on)
    page.insert_text((72, 130), "not b", oc=not_b)
    # a visible form XObject that itself contains hidden optional content
    inner = pymupdf.open()
    ip = inner.new_page(width=200, height=100)
    ib = inner.add_ocg("inner hidden", on=0)
    ip.insert_text((10, 30), "inner shown")
    ip.insert_text((10, 60), "inner hidden", oc=ib)
    page.show_pdf_page(pymupdf.Rect(300, 300, 500, 400), inner, 0)
    # show_pdf_page copies the inner OCG without registering it; register it (hidden) in /OCProperties
    known = set(doc.get_ocgs())
    copied = [x for x in range(1, doc.xref_length()) if doc.xref_get_key(x, "Type") == ("name", "/OCG")]
    (inner_x,) = [x for x in copied if x not in known]
    cat = doc.pdf_catalog()
    refs = " ".join(f"{x} 0 R" for x in [a, b, inner_x])
    doc.xref_set_key(cat, "OCProperties/OCGs", f"[{refs}]")
    doc.xref_set_key(cat, "OCProperties/D/OFF", f"[{b} 0 R {inner_x} 0 R]")
    doc.xref_set_key(cat, "OCProperties/D/ON", f"[{a} 0 R]")
    data = doc.tobytes()
    page = _open(data)[0]
    # MuPDF does not apply an OCMD's /P /AllOn policy (it renders "needs both" although B is off); the
    # spec and Acrobat hide it, as the flattener does. Compare the rendering below that line only.
    clip = pymupdf.Rect(0, 80, page.rect.width, page.rect.height)
    before = page.get_pixmap(clip=clip).samples
    assert "inner hidden" not in page.get_text()
    f = upload(client, data, "ocmd.pdf")
    assert _layers(client, f["file_id"])["layer_count"] == 3
    r = client.post("/api/layers/flatten", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    text = out[0].get_text()
    assert "needs both" not in text and "needs one" in text and "not b" in text
    assert "inner shown" in text and "inner hidden" not in text
    assert out.get_ocgs() == {} and out[0].get_pixmap(clip=clip).samples == before
    # with every layer switched on first, "flatten all" keeps all content
    ids = _ids(client, f["file_id"])
    body = {"file_id": f["file_id"], "changes": [{"xref": x, "on": True} for x in ids.values()]}
    r = client.post("/api/layers/visibility", json=body)
    r = client.post("/api/layers/flatten", json={"file_id": _fid(r), "mode": "all"})
    text = _open(download(client, r.json()["outputs"][0]))[0].get_text()
    assert "needs both" in text and "inner hidden" in text and "not b" in text


def test_delete_layer_modes(client):
    data, _a, b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    # unwrap: content stays, just no longer optional
    r = client.post("/api/layers/delete", json={"file_id": f["file_id"], "xref": b, "remove_content": False})
    fid = _fid(r)
    assert r.json()["data"]["layer_count"] == 1 and r.json()["data"]["removed_xobjects"] == 0
    a = _ids(client, fid)["Layer A"]
    out = _open(download(client, r.json()["outputs"][0]))
    assert list(out.get_ocgs()) == [a] and "hidden text" in out[0].get_text()
    assert len(out[0].get_images()) == 1 and len(list(out[0].annots())) == 1
    assert {x for _n, x, _k in out[0].get_oc_items()} == {a}
    pdf = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    assert len(pdf.Root.OCProperties.OCGs) == 1 and len(pdf.Root.OCProperties.D.Order) == 1

    # remove content: hidden layer and everything on it disappears
    r = client.post("/api/layers/delete", json={"file_id": f["file_id"], "xref": b, "remove_content": True})
    fid = _fid(r)
    a = _ids(client, fid)["Layer A"]
    out = _open(download(client, r.json()["outputs"][0]))
    assert list(out.get_ocgs()) == [a]
    assert "hidden text" not in out[0].get_text() and "visible text" in out[0].get_text()
    assert out[0].get_images() == [] and len(list(out[0].annots())) == 0

    # deleting the last layer removes /OCProperties entirely
    r = client.post("/api/layers/delete", json={"file_id": fid, "xref": a})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["layer_count"] == 0
    assert b"/OCProperties" not in download(client, r.json()["outputs"][0])
    assert client.post("/api/layers/delete", json={"file_id": f["file_id"], "xref": 4242}).status_code == 404


def test_merge_layers(client):
    data, a, b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    r = client.post("/api/layers/merge", json={"file_id": f["file_id"], "source_xrefs": [b], "target_xref": a})
    merged_fid = _fid(r)
    assert r.json()["data"]["merged"] == [{"input_xref": b, "name": "Layer B"}] and r.json()["data"]["layer_count"] == 1
    na = _ids(client, merged_fid)["Layer A"]
    assert r.json()["data"]["target"] == {"xref": na, "name": "Layer A"}
    out = _open(download(client, r.json()["outputs"][0]))
    assert list(out.get_ocgs()) == [na]
    assert {x for _n, x, _k in out[0].get_oc_items()} == {na}
    img_xref = out[0].get_images()[0][0]
    assert out.get_oc(img_xref) == na
    assert next(out[0].annots()).get_oc() == na
    d = _by_name(_layers(client, merged_fid))
    assert list(d) == ["Layer A"] and d["Layer A"]["pages"] == [1, 2]
    # Everything now toggles with the single layer: hide it and flatten -> only the plain text remains.
    body = {"file_id": merged_fid, "changes": [{"xref": na, "on": False}]}
    r = client.post("/api/layers/visibility", json=body)
    r = client.post("/api/layers/flatten", json={"file_id": _fid(r)})
    out = _open(download(client, r.json()["outputs"][0]))
    assert out[0].get_text().strip() == "plain text" and out[0].get_images() == []

    bad = {"file_id": f["file_id"], "source_xrefs": [a], "target_xref": a}
    assert client.post("/api/layers/merge", json=bad).status_code == 400
    bad = {"file_id": f["file_id"], "source_xrefs": [999], "target_xref": a}
    assert client.post("/api/layers/merge", json=bad).status_code == 404


# ---- move page content / import -------------------------------------------------------------------


def test_move_page_content(client):
    f = upload(client, make_pdf(3, "Legacy"), "legacy.pdf")
    before = [p.get_pixmap().samples for p in _open(make_pdf(3, "Legacy"))]
    body = {"file_id": f["file_id"], "pages": "1-2", "layer_name": "Scan"}
    r = client.post("/api/layers/move-page-content", json=body)
    out_fid = _fid(r)
    xref = r.json()["data"]["xref"]
    assert r.json()["data"]["pages_wrapped"] == 2
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.get_ocgs()[xref]["name"] == "Scan"
    assert {x for _n, x, _k in out[0].get_oc_items()} == {xref} and out[2].get_oc_items() == []
    assert [p.get_pixmap().samples for p in out] == before
    d = _by_name(_layers(client, out_fid))
    assert d["Scan"]["pages"] == [1, 2] and d["Scan"]["xref"] == xref
    # hide it and flatten: pages 1-2 become blank, page 3 untouched
    body = {"file_id": out_fid, "changes": [{"xref": xref, "on": False}]}
    r = client.post("/api/layers/visibility", json=body)
    r = client.post("/api/layers/flatten", json={"file_id": _fid(r)})
    out = _open(download(client, r.json()["outputs"][0]))
    assert not out[0].get_text().strip() and not out[1].get_text().strip() and "Legacy page 3" in out[2].get_text()
    # reuse an existing layer by xref
    body = {"file_id": out_fid, "pages": "3", "layer_xref": xref}
    r = client.post("/api/layers/move-page-content", json=body)
    assert _by_name(_layers(client, _fid(r)))["Scan"]["pages"] == [1, 2, 3]
    body = {"file_id": out_fid, "pages": "1", "layer_xref": 4242}
    assert client.post("/api/layers/move-page-content", json=body).status_code == 404
    body = {"file_id": f["file_id"], "pages": "9-x"}
    assert client.post("/api/layers/move-page-content", json=body).status_code == 400


def test_import_pdf_and_image_as_layer(client):
    target = upload(client, make_pdf(2, "Target"), "target.pdf")
    source = upload(client, make_pdf(2, "Overlay"), "overlay.pdf")
    body = {
        "file_id": target["file_id"],
        "source_file_id": source["file_id"],
        "source_pages": "1",
        "target_pages": "all",
        "layer_name": "Overlay",
        "position": {"x": 50, "y": 400, "scale": 0.5},
    }
    r = client.post("/api/layers/import", json=body)
    out_fid = _fid(r)
    d = r.json()["data"]
    assert d["name"] == "Overlay" and d["appended"] is False
    assert d["placed"] == [{"source_page": 1, "target_page": 1}, {"source_page": 1, "target_page": 2}]
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.page_count == 2 and out.get_ocgs()[d["xref"]]["name"] == "Overlay"
    assert "Overlay page 1" in out[0].get_text() and "Target page 2" in out[1].get_text()
    xobjs = out[0].get_xobjects()
    assert xobjs and out.get_oc(xobjs[0][0]) == d["xref"]
    # the imported art is scaled to half the source page and placed at (50, 400)
    blocks = [blk for blk in out[0].get_text("blocks") if "Overlay page 1" in blk[4]]
    assert blocks and blocks[0][0] > 50 and blocks[0][1] > 400
    listed = _by_name(_layers(client, out_fid))
    assert listed["Overlay"]["pages"] == [1, 2] and listed["Overlay"]["xref"] == d["xref"]

    # append: one new page per source page, art fitted to the page, layer initially hidden
    body = {"file_id": target["file_id"], "source_file_id": source["file_id"], "target_pages": "append", "on": False}
    r = client.post("/api/layers/import", json=body)
    out_fid = _fid(r)
    d = r.json()["data"]
    assert d["appended"] is True and d["page_count"] == 4 and d["name"] == "overlay"
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.page_count == 4 and out.get_layer()["off"] == [d["xref"]]
    assert out[3].get_text() == ""  # hidden layer -> nothing displayed
    assert not out[2].get_pixmap().samples.count(0)  # rendered page stays white
    r = client.post("/api/layers/visibility", json={"file_id": out_fid, "changes": [{"xref": d["xref"], "on": True}]})
    assert "Overlay page 2" in _open(download(client, r.json()["outputs"][0]))[3].get_text()

    # image source
    png = upload(client, _png_bytes(40, 30), "stamp.png", "image/png")
    body = {"file_id": target["file_id"], "source_file_id": png["file_id"], "target_pages": "2", "position": "fit"}
    r = client.post("/api/layers/import", json=body)
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    imgs = out[1].get_images()
    assert len(imgs) == 1 and out.get_oc(imgs[0][0]) == r.json()["data"]["xref"] and out[0].get_images() == []

    # errors
    txt = upload(client, b"hello", "note.txt", "text/plain")
    body = {"file_id": target["file_id"], "source_file_id": txt["file_id"]}
    assert client.post("/api/layers/import", json=body).status_code == 400
    body = {"file_id": target["file_id"], "source_file_id": source["file_id"], "source_pages": "9"}
    assert client.post("/api/layers/import", json=body).status_code == 400
    body = {"file_id": target["file_id"], "source_file_id": source["file_id"], "layer_xref": 4242}
    assert client.post("/api/layers/import", json=body).status_code == 404


# ---- generic tool-page entry point ---------------------------------------------------------------------


def test_run_actions(client):
    data, _a, _b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    r = client.post("/api/layers/run", json={"file_id": f["file_id"], "action": "list"})
    assert r.status_code == 200, r.text
    assert r.json()["outputs"] == [] and r.json()["data"]["layer_count"] == 2

    r = client.post("/api/layers/run", json={"file_id": f["file_id"], "action": "show-all"})
    assert _layers(client, _fid(r))["hidden_count"] == 0
    assert _open(download(client, r.json()["outputs"][0]))[0].get_text().count("text") == 3
    r = client.post("/api/layers/run", json={"file_id": f["file_id"], "action": "hide-all"})
    assert _layers(client, _fid(r))["hidden_count"] == 2
    assert _open(download(client, r.json()["outputs"][0]))[0].get_text().strip() == "plain text"

    r = client.post("/api/layers/run", json={"file_id": f["file_id"], "action": "flatten-visible"})
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.get_ocgs() == {} and "hidden text" not in out[0].get_text()
    r = client.post("/api/layers/run", json={"file_id": f["file_id"], "action": "flatten-all"})
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.get_ocgs() == {} and "hidden text" in out[0].get_text()

    src = upload(client, make_pdf(1, "Stamp"), "stamp.pdf")
    body = {
        "file_id": f["file_id"],
        "action": "import-as-layer",
        "source_file_id": src["file_id"],
        "target_pages": "1",
        "layer_name": "Stamp",
        "position": "custom",
        "x": 10,
        "y": 10,
        "scale": 0.25,
    }
    r = client.post("/api/layers/run", json=body)
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert len(out.get_ocgs()) == 3 and "Stamp page 1" in out[0].get_text()
    r = client.post("/api/layers/run", json={"file_id": f["file_id"], "action": "import-as-layer"})
    assert r.status_code == 400
    plain = upload(client, make_pdf(1), "plain.pdf")
    assert client.post("/api/layers/run", json={"file_id": plain["file_id"], "action": "show-all"}).status_code == 400


def test_plan_metadata_registered():
    from app import plans

    assert plans.TOOL_TIERS["layers"] == "pro"
    assert plans.route_tool("POST", "/api/layers/flatten") == "layers"
    assert plans.route_tool("GET", "/api/layers/{file_id}") is None
    assert any("Layers" in line for line in plans.FEATURES["pro"])


def test_flatten_drops_annotation_with_hidden_appearance(client):
    """/OC on the normal appearance stream (not the annotation) still hides the annotation."""
    data, _a, b = _layered_pdf()
    doc = _open(data)
    annot = doc[1].add_rect_annot(pymupdf.Rect(50, 300, 150, 400))
    annot.update()
    data = doc.tobytes()
    pdf = pikepdf.open(io.BytesIO(data))
    page = pdf.pages[1]
    ap = page.obj.Annots[0].AP.N
    ap.OC = pdf.get_object((b, 0))
    buf = io.BytesIO()
    pdf.save(buf)
    f = upload(client, buf.getvalue(), "ap.pdf")
    r = client.post("/api/layers/flatten", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["removed_annotations"] == 2
    out = _open(download(client, r.json()["outputs"][0]))
    assert len(list(out[1].annots())) == 0


def test_import_layered_source_warns(client):
    data, _a, _b = _layered_pdf()
    source = upload(client, data, "layered.pdf")
    target = upload(client, make_pdf(1, "Target"), "target.pdf")
    body = {"file_id": target["file_id"], "source_file_id": source["file_id"], "source_pages": "2", "target_pages": "1"}
    r = client.post("/api/layers/import", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] and "own layers" in r.json()["warnings"][0]
    assert _ids(client, _fid(r)) == {"layered": r.json()["data"]["xref"]}


# ---- review fixes: shared resources, text advance, rotation, edge cases ---------------------------


def _pike_bytes(pdf: pikepdf.Pdf) -> bytes:
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _helv(pdf: pikepdf.Pdf) -> pikepdf.Object:
    return pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica)
    )


def _ocgs(pdf: pikepdf.Pdf, *layers: tuple[str, bool]) -> list[pikepdf.Object]:
    ocgs = [pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name=pikepdf.String(n))) for n, _ in layers]
    pairs = list(zip(ocgs, layers, strict=True))
    pdf.Root.OCProperties = pikepdf.Dictionary(
        OCGs=ocgs,
        D=pikepdf.Dictionary(
            ON=[o for o, (_n, on) in pairs if on],
            OFF=[o for o, (_n, on) in pairs if not on],
            Order=ocgs,
        ),
    )
    return ocgs


def _shared_resources_pdf() -> bytes:
    """Two pages sharing one indirect /Resources (fonts, /Properties, a hidden image XObject)."""
    pdf = pikepdf.new()
    a, b = _ocgs(pdf, ("A", True), ("B", False))
    img = pdf.make_stream(b"\x00\x00\xff", Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image, Width=1, Height=1)
    img.BitsPerComponent, img.ColorSpace, img.OC = 8, pikepdf.Name.DeviceRGB, b
    res = pdf.make_indirect(
        pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=_helv(pdf)),
            Properties=pikepdf.Dictionary(MC0=a, MC1=b),
            XObject=pikepdf.Dictionary(Im1=img),
        )
    )
    for i in range(2):
        cs = (
            f"/OC /MC0 BDC BT /F1 14 Tf 72 700 Td (visible{i}) Tj ET EMC "
            f"/OC /MC1 BDC BT /F1 14 Tf 72 650 Td (SECRET{i}) Tj ET EMC "
            "q 100 0 0 100 50 50 cm /Im1 Do Q"
        ).encode()
        page = pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 595, 842], Resources=res)
        page.Contents = pdf.make_stream(cs)
        pdf.pages.append(pikepdf.Page(page))
    return _pike_bytes(pdf)


def test_flatten_and_delete_with_shared_resources(client):
    data = _shared_resources_pdf()
    original = _open(data)
    before = [p.get_pixmap().samples for p in original]
    assert all("SECRET" not in p.get_text() for p in original)
    f = upload(client, data, "shared.pdf")
    assert _by_name(_layers(client, f["file_id"]))["B"]["pages"] == [1, 2]

    r = client.post("/api/layers/flatten", json={"file_id": f["file_id"], "mode": "visible-only"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["removed_xobjects"] == 1
    raw = download(client, r.json()["outputs"][0])
    out = _open(raw)
    texts = [p.get_text() for p in out]
    assert all("SECRET" not in t for t in texts) and all(f"visible{i}" in t for i, t in enumerate(texts))
    assert [p.get_pixmap().samples for p in out] == before
    pdf = pikepdf.open(io.BytesIO(raw))
    for page in pdf.pages:  # no page keeps a Do for the removed image
        assert b"/Im1" not in page.Contents.read_bytes()

    ids = _ids(client, f["file_id"])
    body = {"file_id": f["file_id"], "xref": ids["B"], "remove_content": True}
    r = client.post("/api/layers/delete", json=body)
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    texts = [p.get_text() for p in out]
    assert all("SECRET" not in t for t in texts) and all(f"visible{i}" in t for i, t in enumerate(texts))
    assert [p.get_pixmap().samples for p in out] == before


def _bt_pdf(content: bytes) -> bytes:
    pdf = pikepdf.new()
    (b,) = _ocgs(pdf, ("B", False))
    res = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=_helv(pdf)), Properties=pikepdf.Dictionary(MC1=b))
    page = pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 595, 842], Resources=res)
    page.Contents = pdf.make_stream(content)
    pdf.pages.append(pikepdf.Page(page))
    return _pike_bytes(pdf)


def test_flatten_keeps_position_of_text_after_hidden_text_in_same_block(client):
    contents = [
        (b"BT /F1 14 Tf 72 700 Td /OC /MC1 BDC (HIDDENWORD ) Tj EMC (after) Tj ET", "after"),
        (
            b"BT /F1 14 Tf 2 Tc 3 Tw 120 Tz 72 700 Td /OC /MC1 BDC [(HID) -250 (DEN WORD )] TJ EMC (after) Tj ET",
            "after",
        ),
        (b'BT /F1 12 Tf 14 TL 72 700 Td (line1) Tj /OC /MC1 BDC 1 0.5 (HIDDEN) " EMC (tail) Tj ET', "tail"),
        (b"BT /F1 12 Tf 14 TL 72 700 Td /OC /MC1 BDC (HIDDEN) ' EMC (tail) Tj ET", "tail"),
    ]
    for content, kept in contents:
        data = _bt_pdf(content)
        before = _open(data)[0].get_pixmap().samples
        f = upload(client, data, "bt.pdf")
        r = client.post("/api/layers/flatten", json={"file_id": f["file_id"]})
        assert r.status_code == 200, r.text
        out = _open(download(client, r.json()["outputs"][0]))[0]
        assert "HID" not in out.get_text() and kept in out.get_text().replace(" ", "")
        assert out.get_pixmap().samples == before, content


def test_flatten_text_advance_with_embedded_cid_font(client):
    """Identity-H CID font with /W widths: the hidden glyphs' advance is taken from /W."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_font(fontname="TR", fontbuffer=pymupdf.Font("tiro").buffer)
    page.insert_text((72, 120), "WWiW Wi", fontname="TR", fontsize=14)
    data0 = doc.tobytes()
    font = pymupdf.Font("tiro")

    def gids(s: str) -> str:
        return "".join(f"{font.has_glyph(ord(ch)):04X}" for ch in s)

    pdf = pikepdf.open(io.BytesIO(data0))
    (b,) = _ocgs(pdf, ("B", False))
    pg = pdf.pages[0]
    fonts = pg.Resources.Font
    (fname,) = [k for k, v in fonts.items() if v.Subtype == pikepdf.Name.Type0]
    pg.Resources.Properties = pikepdf.Dictionary(MC1=b)
    cs = f"BT {fname} 14 Tf 72 700 Td /OC /MC1 BDC <{gids('WWiW')}> Tj EMC <{gids('Wi')}> Tj ET".encode()
    pg.obj.Contents = pdf.make_stream(cs)
    data = _pike_bytes(pdf)
    before = _open(data)[0].get_pixmap().samples
    f = upload(client, data, "cid.pdf")
    r = client.post("/api/layers/flatten", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    assert _open(download(client, r.json()["outputs"][0]))[0].get_pixmap().samples == before


def test_flatten_rewrites_tiling_pattern_content(client):
    pdf = pikepdf.new()
    (b,) = _ocgs(pdf, ("B", False))
    pat = pdf.make_stream(b"/OC /MC1 BDC BT /F1 8 Tf 0 2 Td (SECRET) Tj ET EMC 0 0 1 rg 0 0 4 4 re f")
    pat.Type, pat.PatternType, pat.PaintType, pat.TilingType = pikepdf.Name.Pattern, 1, 1, 1
    pat.BBox, pat.XStep, pat.YStep = [0, 0, 40, 10], 40, 10
    pat.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=_helv(pdf)), Properties=pikepdf.Dictionary(MC1=b))
    res = pikepdf.Dictionary(Pattern=pikepdf.Dictionary(P1=pat))
    page = pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 200, 200], Resources=res)
    page.Contents = pdf.make_stream(b"/Pattern cs /P1 scn 0 0 200 200 re f")
    pdf.pages.append(pikepdf.Page(page))
    f = upload(client, _pike_bytes(pdf), "pattern.pdf")
    r = client.post("/api/layers/flatten", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    out = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    stream = out.pages[0].Resources.Pattern.P1.read_bytes()
    assert b"SECRET" not in stream and b"re" in stream and "/OCProperties" not in out.Root


def _rotated_target() -> bytes:
    doc = pymupdf.open()
    p = doc.new_page(width=300, height=1200)
    p.insert_text((20, 40), "tall target")
    p.set_rotation(90)
    return doc.tobytes()


def _visible_bbox(page: pymupdf.Page, needle: str) -> pymupdf.Rect:
    """Bounding box of a text line as the (rotated) page is displayed."""
    for blk in page.get_text("dict")["blocks"]:
        for line in blk.get("lines", []):
            if any(needle in s["text"] for s in line["spans"]):
                return pymupdf.Rect(line["bbox"]) * page.rotation_matrix
    raise AssertionError(f"{needle} not found")


def test_import_onto_rotated_page(client):
    tgt = upload(client, _rotated_target(), "rot.pdf")
    s = pymupdf.open()
    s.new_page(width=200, height=100).insert_text((10, 50), "STAMP")
    src = upload(client, s.tobytes(), "stamp.pdf")
    base = {"file_id": tgt["file_id"], "source_file_id": src["file_id"], "target_pages": "1"}
    r = client.post("/api/layers/import", json={**base, "position": "fit"})
    assert r.status_code == 200, r.text
    page = _open(download(client, r.json()["outputs"][0]))[0]
    assert page.rotation == 90 and "STAMP" in page.get_text()
    bbox = _visible_bbox(page, "STAMP")
    assert page.rect.contains(bbox)
    assert bbox.width > bbox.height  # reads left to right as the page is displayed

    r = client.post("/api/layers/import", json={**base, "position": {"x": 10, "y": 20, "scale": 1}})
    page = _open(download(client, r.json()["outputs"][0]))[0]
    bbox = _visible_bbox(page, "STAMP")
    assert 10 < bbox.x0 < 40 and 20 < bbox.y0 < 80 and bbox.width > bbox.height

    wide = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 20), 0)
    wide.clear_with(30)
    png = upload(client, wide.tobytes("png"), "stamp.png", "image/png")
    r = client.post("/api/layers/import", json={**base, "source_file_id": png["file_id"]})
    assert r.status_code == 200, r.text
    page = _open(download(client, r.json()["outputs"][0]))[0]
    (img,) = page.get_images()
    (rect,) = page.get_image_rects(img[0])
    visible = rect * page.rotation_matrix
    assert page.rect.contains(visible) and visible.width > visible.height  # upright 40x20 image


def test_import_placement_validation(client):
    tgt = upload(client, make_pdf(1, "Target"), "target.pdf")
    src = upload(client, make_pdf(1, "Overlay"), "overlay.pdf")
    base = {"file_id": tgt["file_id"], "source_file_id": src["file_id"], "target_pages": "1"}
    r = client.post("/api/layers/import", json={**base, "position": {"x": 0, "y": 0, "scale": 1e12}})
    assert r.status_code == 422
    r = client.post("/api/layers/import", json={**base, "position": {"x": 1e300, "y": 0, "scale": 1}})
    assert r.status_code == 422
    r = client.post("/api/layers/import", json={**base, "position": {"x": 5000, "y": 5000, "scale": 0.1}})
    assert r.status_code == 400 and "outside" in r.json()["detail"]


def test_move_page_content_without_content_is_rejected(client):
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    f = upload(client, doc.tobytes(), "blank.pdf")
    r = client.post("/api/layers/move-page-content", json={"file_id": f["file_id"]})
    assert r.status_code == 400 and "no content" in r.json()["detail"]


def test_run_import_with_encrypted_source_and_hidden_layer(client):
    s = pymupdf.open()
    s.new_page().insert_text((72, 72), "Secret stamp")
    enc = s.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    src = upload(client, enc, "enc.pdf")
    tgt = upload(client, make_pdf(1, "Target"), "target.pdf")
    body = {
        "file_id": tgt["file_id"],
        "action": "import-as-layer",
        "source_file_id": src["file_id"],
        "target_pages": "1",
    }
    assert client.post("/api/layers/run", json=body).status_code == 401
    r = client.post("/api/layers/run", json={**body, "source_password": "u", "on": False, "layer_name": "Stamp"})
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.get_layer()["off"] == [r.json()["data"]["xref"]] and "Secret stamp" not in out[0].get_text()


def test_list_reports_alternate_configs_and_panel(client):
    data, _a, b = _layered_pdf()
    pdf = pikepdf.open(io.BytesIO(data))
    ob = pdf.get_object((b, 0))
    pdf.Root.OCProperties.Configs = [
        pikepdf.Dictionary(Name=pikepdf.String("Print view"), BaseState=pikepdf.Name.OFF, ON=[ob]),
    ]
    f = upload(client, _pike_bytes(pdf), "configs.pdf")
    d = _layers(client, f["file_id"])
    ids = {layer["name"]: layer["xref"] for layer in d["layers"]}
    (cfg,) = d["alternate_configs"]
    assert cfg["name"] == "Print view" and cfg["base_state"] == "off"
    assert cfg["on"] == [ids["Layer B"]] and cfg["off"] == [ids["Layer A"]]
    assert [(i["text"], i["on"]) for i in d["panel"]] == [("Layer A", True), ("Layer B", False)]


# ---- viewer-reading wave: nested reorder, groups, usage, preserve_source_layers --------------------


def test_nested_reorder_with_layer_nodes(client):
    data, _a, _b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    fid = _fid(client.post("/api/layers/create", json={"file_id": f["file_id"], "name": "C"}))
    ids = _ids(client, fid)
    a, b, c = ids["Layer A"], ids["Layer B"], ids["C"]
    order = [{"xref": c, "children": [{"xref": a, "children": []}]}, {"label": "Group", "children": [{"xref": b}]}]
    r = client.post("/api/layers/reorder", json={"file_id": fid, "order": order})
    tree = r.json()["data"]["order"]
    assert tree == _layers(client, _fid(r))["order"]
    assert tree[0]["name"] == "C" and [n["name"] for n in tree[0]["children"]] == ["Layer A"]
    assert tree[1]["xref"] is None and tree[1]["name"] == "Group"
    assert [n["name"] for n in tree[1]["children"]] == ["Layer B"]
    assert not r.json()["warnings"]
    # a layer node with no children writes no empty array
    pdf = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    order_arr = pdf.Root.OCProperties.D.Order
    assert len(order_arr) == 3 and isinstance(order_arr[1], pikepdf.Array) and len(order_arr[1]) == 1
    bad = {"file_id": fid, "order": [{"xref": "x", "children": []}]}
    assert client.post("/api/layers/reorder", json=bad).status_code == 400


def test_create_group(client):
    data, _a, _b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    fid = _fid(client.post("/api/layers/create", json={"file_id": f["file_id"], "name": "C"}))
    ids = _ids(client, fid)
    a, b, c = ids["Layer A"], ids["Layer B"], ids["C"]
    r = client.post("/api/layers/group", json={"file_id": fid, "name": "Annotations", "children": [b, c]})
    out = _fid(r)
    tree = r.json()["data"]["order"]
    assert tree == _layers(client, out)["order"]
    assert tree[0]["name"] == "Layer A"
    assert tree[1]["xref"] is None and tree[1]["name"] == "Annotations"
    assert [n["name"] for n in tree[1]["children"]] == ["Layer B", "C"]

    # empty group nested under a layer
    ids = _ids(client, out)
    r = client.post("/api/layers/group", json={"file_id": out, "name": "Empty", "parent": ids["Layer A"]})
    tree = r.json()["data"]["order"]
    assert tree[0]["name"] == "Layer A" and tree[0]["children"][0]["name"] == "Empty"
    assert tree[0]["children"][0]["xref"] is None
    assert tree == _layers(client, _fid(r))["order"]

    assert client.post("/api/layers/group", json={"file_id": fid, "name": "x", "children": [a, a]}).status_code == 400
    assert client.post("/api/layers/group", json={"file_id": fid, "name": "x", "children": [9999]}).status_code == 404
    bad = {"file_id": fid, "name": "x", "parent": a, "children": [a]}
    assert client.post("/api/layers/group", json=bad).status_code == 400


def test_print_and_export_usage(client):
    data, _a, _b = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    ids = _ids(client, f["file_id"])
    body = {"file_id": f["file_id"], "changes": [{"xref": ids["Layer A"], "on": False}], "apply_to": "print"}
    fid = _fid(client.post("/api/layers/visibility", json=body))
    by = _by_name(_layers(client, fid))
    assert by["Layer A"]["print"] == "off" and by["Layer A"]["export"] == "inherit" and by["Layer A"]["on"] is True
    ids = _ids(client, fid)
    body = {"file_id": fid, "changes": [{"xref": ids["Layer A"], "on": True}], "apply_to": "export"}
    fid = _fid(client.post("/api/layers/visibility", json=body))
    assert _by_name(_layers(client, fid))["Layer A"]["export"] == "on"
    # "when visible": the usage entry and its /AS registration go away
    ids = _ids(client, fid)
    body = {"file_id": fid, "changes": [{"xref": ids["Layer A"], "inherit": True}], "apply_to": "print"}
    r = client.post("/api/layers/visibility", json=body)
    fid = _fid(r)
    by = _by_name(_layers(client, fid))
    assert by["Layer A"]["print"] == "inherit" and by["Layer A"]["export"] == "on"
    pdf = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    events = [str(u.Event) for u in pdf.Root.OCProperties.D.AS]
    assert events == ["/Export"]

    # the properties dialog: one save for name, intent, default state and usage
    ids = _ids(client, fid)
    body = {
        "file_id": fid,
        "xref": ids["Layer B"],
        "name": "Notes",
        "intent": "design",
        "on": True,
        "view": "on",
        "print": "off",
        "export": "inherit",
    }
    r = client.post("/api/layers/properties", json=body)
    out = _fid(r)
    layer = r.json()["data"]["layer"]
    assert layer["name"] == "Notes" and layer["intent"] == "Design" and layer["on"] is True
    assert layer["view"] == "on" and layer["print"] == "off" and layer["export"] == "inherit"
    by = _by_name(_layers(client, out))
    assert by["Notes"]["xref"] == layer["xref"] and by["Notes"]["print"] == "off"
    assert by["Notes"] == layer  # described from the saved file, in its numbering
    bad = {"file_id": out, "xref": layer["xref"], "print": "sometimes"}
    assert client.post("/api/layers/properties", json=bad).status_code == 422


def test_import_preserve_source_layers(client):
    data, _a, _b = _layered_pdf()
    source = upload(client, data, "layered.pdf")
    target = upload(client, make_pdf(1, "Target"), "target.pdf")
    body = {
        "file_id": target["file_id"],
        "source_file_id": source["file_id"],
        "source_pages": "1",
        "target_pages": "1",
        "layer_name": "Overlay",
        "position": {"x": 10, "y": 20, "scale": 0.5},
        "preserve_source_layers": True,
    }
    r = client.post("/api/layers/import", json=body)
    out = _fid(r)
    assert not r.json()["warnings"]
    children = r.json()["data"]["child_layers"]
    assert {c["name"]: c["on"] for c in children} == {"Layer A": True, "Layer B": False}
    d = _layers(client, out)
    by = _by_name(d)
    assert set(by) == {"Overlay", "Layer A", "Layer B"}
    assert by["Overlay"]["xref"] == r.json()["data"]["xref"]
    assert {c["layer_id"] for c in children} == {by["Layer A"]["xref"], by["Layer B"]["xref"]}
    assert by["Layer B"]["on"] is False and by["Layer A"]["pages"] == [1]
    assert d["order"][0]["name"] == "Overlay"
    assert sorted(n["name"] for n in d["order"][0]["children"]) == ["Layer A", "Layer B"]
    # hidden child content stays hidden in the rendering, visible child content shows
    text = _open(download(client, r.json()["outputs"][0]))[0].get_text()
    assert "visible text" in text

    # without the option, the old behaviour: one layer and a warning
    body["preserve_source_layers"] = False
    r = client.post("/api/layers/import", json=body)
    assert r.json()["warnings"] and set(_ids(client, _fid(r))) == {"Overlay"}
