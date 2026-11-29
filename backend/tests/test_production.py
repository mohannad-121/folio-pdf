from __future__ import annotations

import io

import pikepdf
import pymupdf
import pytest

from app.tools import production

from .conftest import download, make_pdf, upload

SPOT = "PANTONE 185 C"


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _cyan_pdf() -> bytes:
    """One A4 page: some black text and a pure 100% cyan rectangle drawn in DeviceCMYK."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Production test", fontsize=18)
    page.draw_rect(pymupdf.Rect(100, 200, 300, 400), color=None, fill=(1, 0, 0, 0))
    data = doc.tobytes()
    doc.close()
    return data


def _spot_pdf() -> bytes:
    """A page painting a rectangle with a Separation spot ink (DeviceCMYK alternate, type 2 tint)."""
    base = make_pdf(1)
    pdf = pikepdf.open(io.BytesIO(base))
    page = pdf.pages[0]
    tint = pdf.make_indirect(
        pikepdf.Dictionary(
            FunctionType=2,
            Domain=[0, 1],
            C0=[0, 0, 0, 0],
            C1=[0, 0.91, 0.76, 0],
            N=1,
        )
    )
    cs = pikepdf.Array([pikepdf.Name.Separation, pikepdf.Name("/" + SPOT), pikepdf.Name.DeviceCMYK, tint])
    res = page.obj.Resources
    res.ColorSpace = pikepdf.Dictionary(CS0=cs)
    page.contents_add(pdf.make_stream(b"q /CS0 cs 0.5 scn 100 100 200 200 re f Q"), prepend=False)
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _image_pdf() -> bytes:
    """A page with a 200x100 px RGB image placed at 2x1 inches -> 100 ppi."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 100), 0)
    pix.clear_with(120)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(pymupdf.Rect(72, 72, 72 + 144, 72 + 72), stream=pix.tobytes("png"))
    page.insert_text((72, 300), "caption", fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def _boxes(client, file_id: str) -> dict:
    r = client.get(f"/api/production/boxes/{file_id}")
    assert r.status_code == 200, r.text
    return r.json()


# ---- page boxes ----------------------------------------------------------------------------------


def test_read_boxes_defaults(client):
    f = upload(client, make_pdf(2))
    d = _boxes(client, f["file_id"])
    assert d["page_count"] == 2
    assert d["units"]["pt_per_mm"] == pytest.approx(72 / 25.4)
    p = d["pages"][0]
    assert p["explicit"] == ["media"]
    for name in ("media", "crop", "bleed", "trim", "art"):
        assert (p[name]["x0"], p[name]["y0"], p[name]["x1"], p[name]["y1"]) == (0, 0, 595, 842)
    assert p["media"]["width_mm"] == pytest.approx(209.9, abs=0.1)


def test_read_boxes_inherited_media_box(client):
    """A MediaBox on the /Pages node is inherited by pages that lack one."""
    pdf = pikepdf.open(io.BytesIO(make_pdf(1)))
    page = pdf.pages[0].obj
    del page["/MediaBox"]
    pdf.Root.Pages.MediaBox = pikepdf.Array([0, 0, 300, 400])
    buf = io.BytesIO()
    pdf.save(buf)
    f = upload(client, buf.getvalue(), "inherit.pdf")
    p = _boxes(client, f["file_id"])["pages"][0]
    assert (p["media"]["x1"], p["media"]["y1"]) == (300, 400)
    assert p["trim"]["x1"] == 300


def test_set_trim_margins_and_absolute(client):
    f = upload(client, make_pdf(2))
    r = client.post(
        "/api/production/boxes",
        json={
            "file_id": f["file_id"],
            "pages": "1",
            "box": "trim",
            "mode": "margins",
            "unit": "pt",
            "top": 10,
            "right": 20,
            "bottom": 30,
            "left": 40,
        },
    )
    assert r.status_code == 200, r.text
    row = r.json()["data"]["pages"][0]
    assert (row["trim"]["x0"], row["trim"]["y0"], row["trim"]["x1"], row["trim"]["y1"]) == (40, 30, 575, 832)
    assert "trim" in row["explicit"]
    out = upload(client, download(client, r.json()["outputs"][0]), "trimmed.pdf")
    boxes = _boxes(client, out["file_id"])["pages"]
    assert boxes[0]["trim"]["x0"] == 40 and "trim" not in boxes[1]["explicit"]

    r = client.post(
        "/api/production/boxes",
        json={
            "file_id": out["file_id"],
            "box": "art",
            "mode": "absolute",
            "unit": "mm",
            "x0": 20,
            "y0": 20,
            "x1": 100,
            "y1": 150,
        },
    )
    assert r.status_code == 200, r.text
    art = r.json()["data"]["pages"][0]["art"]
    assert art["x0"] == pytest.approx(20 * 72 / 25.4, abs=0.01)
    assert art["width_mm"] == pytest.approx(80, abs=0.05)


def test_set_bleed_offset_from_trim_and_remove(client):
    f = upload(client, make_pdf(1))
    r = client.post(
        "/api/production/boxes",
        json={"file_id": f["file_id"], "box": "trim", "mode": "center-page-size", "width_mm": 180, "height_mm": 270},
    )
    assert r.status_code == 200, r.text
    trim = r.json()["data"]["pages"][0]["trim"]
    assert trim["width_mm"] == pytest.approx(180, abs=0.05)
    assert (trim["x0"] + trim["x1"]) / 2 == pytest.approx(297.5, abs=0.01)
    f2 = upload(client, download(client, r.json()["outputs"][0]), "t.pdf")
    r = client.post(
        "/api/production/boxes",
        json={"file_id": f2["file_id"], "box": "bleed", "mode": "offset-from", "from_box": "trim", "offset_mm": 3},
    )
    assert r.status_code == 200, r.text
    bleed = r.json()["data"]["pages"][0]["bleed"]
    assert bleed["width_mm"] == pytest.approx(186, abs=0.05)
    f3 = upload(client, download(client, r.json()["outputs"][0]), "b.pdf")
    r = client.post("/api/production/boxes", json={"file_id": f3["file_id"], "box": "bleed", "mode": "remove"})
    assert r.status_code == 200, r.text
    row = r.json()["data"]["pages"][0]
    assert "bleed" not in row["explicit"] and "trim" in row["explicit"]


def test_add_bleed_keeps_content_in_place(client):
    src = _cyan_pdf()
    f = upload(client, src, "cyan.pdf")
    r = client.post("/api/production/boxes", json={"file_id": f["file_id"], "mode": "add-bleed", "bleed_mm": 3})
    assert r.status_code == 200, r.text
    d = 3 * 72 / 25.4
    row = r.json()["data"]["pages"][0]
    assert row["media"]["x0"] == pytest.approx(-d, abs=0.01)
    assert row["media"]["x1"] == pytest.approx(595 + d, abs=0.01)
    assert (row["trim"]["x0"], row["trim"]["y0"], row["trim"]["x1"], row["trim"]["y1"]) == (0, 0, 595, 842)
    assert row["bleed"]["x0"] == row["media"]["x0"]

    out = download(client, r.json()["outputs"][0])
    before = _open(src)[0].get_text("words")[0]
    page = _open(out)[0]
    after = page.get_text("words")[0]
    # PyMuPDF reports positions relative to the CropBox top-left; convert both to PDF user space.
    crop = row["crop"]
    x_pdf = after[0] + crop["x0"]
    y_pdf = crop["y1"] - after[3]
    assert x_pdf == pytest.approx(before[0], abs=0.05)
    assert y_pdf == pytest.approx(842 - before[3], abs=0.05)
    assert after[4] == before[4]


def test_boxes_nesting_validation_and_force(client):
    f = upload(client, make_pdf(1))
    body = {
        "file_id": f["file_id"],
        "box": "trim",
        "mode": "absolute",
        "unit": "pt",
        "x0": -50,
        "y0": 0,
        "x1": 500,
        "y1": 800,
    }
    r = client.post("/api/production/boxes", json=body)
    assert r.status_code == 422
    assert "force" in r.json()["detail"]
    r = client.post("/api/production/boxes", json={**body, "force": True})
    assert r.status_code == 200, r.text


def test_boxes_errors(client):
    f = upload(client, make_pdf(1))
    r = client.post("/api/production/boxes", json={"file_id": f["file_id"], "box": "media", "mode": "remove"})
    assert r.status_code == 400
    r = client.post("/api/production/boxes", json={"file_id": f["file_id"], "mode": "absolute", "x0": 1})
    assert r.status_code == 400
    r = client.post("/api/production/boxes", json={"file_id": f["file_id"], "mode": "margins", "pages": "9"})
    assert r.status_code == 400
    r = client.get("/api/production/boxes/does-not-exist")
    assert r.status_code in (400, 404)


# ---- printer's marks ----------------------------------------------------------------------------


def test_marks_drawn_and_media_extended(client):
    src = _cyan_pdf()
    f = upload(client, src, "cyan.pdf")
    n_before = len(_open(src)[0].get_drawings())
    r = client.post(
        "/api/production/marks",
        json={
            "file_id": f["file_id"],
            "marks": {"crop": True, "bleed": True, "registration": True, "color_bars": True, "page_info": True},
            "extend_media": True,
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["pages"][0]["media_extended"] is True
    assert data["plates"] == ["Cyan", "Magenta", "Yellow", "Black"]
    out = download(client, r.json()["outputs"][0])
    page = _open(out)[0]
    assert len(page.get_drawings()) > n_before + 20
    boxes = _boxes(client, upload(client, out, "m.pdf")["file_id"])["pages"][0]
    assert boxes["media"]["x0"] < -20 and boxes["media"]["x1"] > 615
    # the trim keeps the original page extent, so imposition still knows the finished size
    assert (boxes["trim"]["x0"], boxes["trim"]["x1"], boxes["trim"]["y1"]) == (0, 595, 842)
    assert "Plates: Cyan" in page.get_text()
    # registration marks really are 100/100/100/100 (k operator with four ones)
    assert b"1 1 1 1 K" in page.read_contents()


def test_marks_without_extend_warns(client):
    f = upload(client, make_pdf(1))
    r = client.post(
        "/api/production/marks",
        json={
            "file_id": f["file_id"],
            "crop_marks": True,
            "registration_marks": False,
            "extend_media": False,
            "style": "japanese",
            "color": "black",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["warnings"]
    out = _open(download(client, r.json()["outputs"][0]))[0]
    assert out.mediabox.width == pytest.approx(595)
    assert len(out.get_drawings()) > 0


def test_marks_require_a_mark(client):
    f = upload(client, make_pdf(1))
    r = client.post(
        "/api/production/marks",
        json={
            "file_id": f["file_id"],
            "marks": {"crop": False, "bleed": False, "registration": False, "color_bars": False, "page_info": False},
        },
    )
    assert r.status_code == 400


# ---- separations / output preview -----------------------------------------------------------------


def test_separations_cyan_rectangle(client):
    f = upload(client, _cyan_pdf(), "cyan.pdf")
    r = client.post(
        "/api/production/separations",
        json={"file_id": f["file_id"], "page": 1, "dpi": 36, "engine": "mupdf", "inline_png": True},
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    plates = {p["name"]: p for p in data["plates"]}
    assert list(plates) == ["Cyan", "Magenta", "Yellow", "Black"]
    # 200x200 pt of 595x842 is about 8% of the page
    assert plates["Cyan"]["coverage_percent"] == pytest.approx(200 * 200 / (595 * 842) * 100, abs=1.5)
    assert plates["Magenta"]["coverage_percent"] < 0.1
    assert plates["Yellow"]["coverage_percent"] < 0.1
    assert plates["Cyan"]["png"].startswith("data:image/png;base64,")
    tac = data["tac"]
    assert tac["max_tac_percent"] == pytest.approx(100, abs=1)
    assert tac["percent_over"] == 0 and tac["status"] == "pass"
    outputs = r.json()["outputs"]
    assert len(outputs) == 5 and all(o["content_type"] == "image/png" for o in outputs)


def test_separations_tac_over_limit_and_spot_listing(client):
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    page.draw_rect(pymupdf.Rect(0, 0, 100, 200), color=None, fill=(1, 1, 1, 1))  # 400% rich black
    f = upload(client, doc.tobytes(), "rich.pdf")
    r = client.post("/api/production/separations", json={"file_id": f["file_id"], "dpi": 36, "tac_threshold": 300})
    assert r.status_code == 200, r.text
    tac = r.json()["data"]["tac"]
    assert tac["max_tac_percent"] > 300
    assert tac["percent_over"] == pytest.approx(50, abs=3)
    assert tac["status"] == "fail"

    f = upload(client, _spot_pdf(), "spot.pdf")
    r = client.post("/api/production/separations", json={"file_id": f["file_id"], "dpi": 36, "engine": "mupdf"})
    assert r.status_code == 200, r.text
    spots = r.json()["data"]["spot_colors"]
    assert [s["name"] for s in spots] == [SPOT]
    # without Ghostscript the spot folds into its alternate: magenta + yellow
    plates = {p["name"]: p for p in r.json()["data"]["plates"]}
    assert plates["Magenta"]["coverage_percent"] > 0


def test_separations_errors(client, monkeypatch):
    f = upload(client, make_pdf(1))
    r = client.post("/api/production/separations", json={"file_id": f["file_id"], "page": 5})
    assert r.status_code == 404
    r = client.post("/api/production/separations", json={"file_id": f["file_id"], "dpi": 600})
    assert r.status_code == 422
    monkeypatch.setattr(production, "ghostscript_bin", lambda: None)
    r = client.post("/api/production/separations", json={"file_id": f["file_id"], "engine": "ghostscript"})
    assert r.status_code == 501


@pytest.mark.skipif(production.ghostscript_bin() is None, reason="Ghostscript is not installed")
def test_separations_ghostscript_spot_plate(client):
    f = upload(client, _spot_pdf(), "spot.pdf")
    r = client.post("/api/production/separations", json={"file_id": f["file_id"], "dpi": 36, "engine": "ghostscript"})
    assert r.status_code == 200, r.text
    assert SPOT in [p["name"] for p in r.json()["data"]["plates"]]


# ---- object inspector ------------------------------------------------------------------------------


def test_object_inspector_image_ppi(client):
    f = upload(client, _image_pdf(), "img.pdf")
    r = client.post("/api/production/objects", json={"file_id": f["file_id"], "page": 1, "filter": "all"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["summary"]["images"] == 1
    img = data["images"][0]
    assert img["ppi"] == pytest.approx(100, abs=0.5)
    assert "RGB" in img["colorspace"] and img["bpc"] == 8
    assert img["pixels"] == "200×100"
    assert data["text"][0]["font"] and data["text"][0]["size"] == pytest.approx(12)
    assert data["text"][0]["render_mode"] == "fill"

    r = client.post("/api/production/objects", json={"file_id": f["file_id"], "filter": "images"})
    assert "text" not in r.json()["data"]


def test_object_inspector_vectors_colorspace(client):
    f = upload(client, _cyan_pdf(), "cyan.pdf")
    r = client.post("/api/production/objects", json={"file_id": f["file_id"], "filter": "vector"})
    assert r.status_code == 200, r.text
    vec = r.json()["data"]["vectors"]
    assert len(vec) == 1 and vec[0]["fill_colorspace"] == "DeviceCMYK"
    assert vec[0]["bbox"] == [100, 200, 300, 400]
    r = client.post("/api/production/objects", json={"file_id": f["file_id"], "page": 3})
    assert r.status_code == 404
    r = client.post("/api/production/objects", json={"file_id": f["file_id"], "filter": "bogus"})
    assert r.status_code == 422


# ---- inks --------------------------------------------------------------------------------------------


def test_list_inks_process_and_spot(client):
    f = upload(client, _spot_pdf(), "spot.pdf")
    r = client.get(f"/api/production/inks/{f['file_id']}")
    assert r.status_code == 200, r.text
    d = r.json()
    names = [i["name"] for i in d["inks"]]
    assert names[:4] == ["Cyan", "Magenta", "Yellow", "Black"] and SPOT in names
    spot = next(i for i in d["inks"] if i["name"] == SPOT)
    assert spot["type"] == "spot" and spot["pages"] == [1]
    assert spot["alternate"] == "DeviceCMYK" and spot["tint_transform"] == "exponential"
    assert d["spot_count"] == 1
    black = next(i for i in d["inks"] if i["name"] == "Black")
    assert black["pages"] == [1]  # the text

    r = client.post("/api/production/inks", json={"file_id": f["file_id"]})
    assert r.status_code == 200 and r.json()["data"]["spot_count"] == 1


def test_remap_spot_to_process(client):
    f = upload(client, _spot_pdf(), "spot.pdf")
    r = client.post("/api/production/inks/remap", json={"file_id": f["file_id"], "spot_name": SPOT, "target": "cmyk"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["converted_to_process"] == [SPOT] and data["remaining_spots"] == []
    out = download(client, r.json()["outputs"][0])
    pdf = pikepdf.open(io.BytesIO(out))
    content = pdf.pages[0].Contents.read_bytes()
    # tint 0.5 of C0=[0 0 0 0] C1=[0 .91 .76 0] -> 0 .455 .38 0 k
    assert b"0 0.455 0.38 0 k" in content
    assert b"/CS0" not in content
    # the rendering is unchanged
    before = _open(_spot_pdf())[0].get_pixmap(dpi=24, colorspace=pymupdf.csCMYK).samples
    after = _open(out)[0].get_pixmap(dpi=24, colorspace=pymupdf.csCMYK).samples
    diff = max(abs(a - b) for a, b in zip(before, after, strict=True))
    assert diff <= 3


def test_remap_spot_to_other_spot_and_errors(client):
    f = upload(client, _spot_pdf(), "spot.pdf")
    r = client.post("/api/production/inks/remap", json={"file_id": f["file_id"], "spot_name": SPOT, "target": "Red"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["remaining_spots"] == ["Red"]
    r = client.post("/api/production/inks/remap", json={"file_id": f["file_id"], "spot_name": "Nope", "target": "cmyk"})
    assert r.status_code == 404


# ---- trap presets ------------------------------------------------------------------------------------


def test_trap_presets_crud_and_assign(client):
    r = client.post("/api/production/trap-presets", json={"name": "Coated 0.3", "width_pt": 0.3, "black_width_pt": 0.6})
    assert r.status_code == 201, r.text
    preset = r.json()
    assert preset["width_pt"] == 0.3 and preset["join_style"] == "miter"
    # same name updates in place
    r = client.post(
        "/api/production/trap-presets", json={"name": "Coated 0.3", "width_pt": 0.35, "join_style": "round"}
    )
    assert r.status_code == 201 and r.json()["id"] == preset["id"] and r.json()["join_style"] == "round"
    r = client.get("/api/production/trap-presets")
    assert r.status_code == 200
    assert preset["id"] in [p["id"] for p in r.json()["presets"]]

    f = upload(client, make_pdf(2))
    r = client.post("/api/production/trap-presets/assign", json={"file_id": f["file_id"], "preset_id": preset["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["preset"]["width_pt"] == 0.35
    out = download(client, r.json()["outputs"][0])
    pdf = pikepdf.open(io.BytesIO(out))
    info = str(pdf.trailer.Info.FolioTrapPreset)
    assert '"width_pt":0.35' in info and '"join_style":"round"' in info
    with pdf.open_metadata() as meta:
        xmp = str(meta)
    assert "foliopdf.app/ns/trap" in xmp
    assert str(pdf.pages[0].obj.FolioTrapPreset) == "Coated 0.3"

    r = client.delete(f"/api/production/trap-presets/{preset['id']}")
    assert r.status_code == 204
    r = client.delete(f"/api/production/trap-presets/{preset['id']}")
    assert r.status_code == 404
    r = client.post("/api/production/trap-presets/assign", json={"file_id": f["file_id"], "preset_id": preset["id"]})
    assert r.status_code == 404


def test_trap_preset_validation_and_inline_assign(client):
    r = client.post("/api/production/trap-presets", json={"name": "bad", "width_pt": -1})
    assert r.status_code == 422
    r = client.post("/api/production/trap-presets", json={"name": "x", "join_style": "zigzag"})
    assert r.status_code == 422
    f = upload(client, make_pdf(1))
    r = client.post(
        "/api/production/trap-presets/assign",
        json={"file_id": f["file_id"], "name": "Inline", "width_pt": 0.2, "save_preset": True},
    )
    assert r.status_code == 200, r.text
    saved = r.json()["data"]["saved_preset_id"]
    assert saved
    try:
        names = [p["name"] for p in client.get("/api/production/trap-presets").json()["presets"]]
        assert "Inline" in names
    finally:
        # the configured database may be persistent: leave no rows behind
        assert client.delete(f"/api/production/trap-presets/{saved}").status_code == 204


def test_trap_preset_unicode_name_is_a_text_string(client):
    name = "Héllo 日本 (x)"
    f = upload(client, make_pdf(1))
    r = client.post("/api/production/trap-presets/assign", json={"file_id": f["file_id"], "name": name})
    assert r.status_code == 200, r.text
    pdf = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    assert str(pdf.pages[0].obj.FolioTrapPreset) == name
    body = '{"file_id": "' + f["file_id"] + '", "width_pt": NaN}'
    r = client.post("/api/production/trap-presets/assign", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 422


# ---- review fixes: shared resources, clipped marks, limits, per-span colour spaces, gating -------


def _shared_spot_pdf() -> bytes:
    """Two pages pointing at ONE indirect /Resources dict that defines the spot as /CS0."""
    pdf = pikepdf.new()
    tint = pdf.make_indirect(pikepdf.Dictionary(FunctionType=2, Domain=[0, 1], C0=[0, 0, 0, 0], C1=[0, 1, 0, 0], N=1))
    cs = pikepdf.Array([pikepdf.Name.Separation, pikepdf.Name("/Spot Red"), pikepdf.Name.DeviceCMYK, tint])
    res = pdf.make_indirect(pikepdf.Dictionary(ColorSpace=pikepdf.Dictionary(CS0=cs)))
    for _ in range(2):
        page = pikepdf.Dictionary(
            Type=pikepdf.Name.Page,
            MediaBox=[0, 0, 200, 200],
            Resources=res,
            Contents=pdf.make_stream(b"/CS0 cs 0.5 scn 0 0 100 100 re f"),
        )
        pdf.pages.append(pikepdf.Page(page))
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _magenta(data: bytes, pno: int) -> float:
    page = _open(data)[pno]
    pix = page.get_pixmap(dpi=24, colorspace=pymupdf.csCMYK, alpha=False)
    m = pix.samples[1 :: pix.n]
    return sum(m) / len(m) / 255 * 100


@pytest.mark.parametrize("pages", ["all", "1"])
def test_remap_shared_resources_keeps_other_pages(client, pages):
    src = _shared_spot_pdf()
    assert _magenta(src, 1) > 5
    f = upload(client, src, "shared.pdf")
    r = client.post(
        "/api/production/inks/remap",
        json={"file_id": f["file_id"], "spot_name": "Spot Red", "target": "cmyk", "pages": pages},
    )
    assert r.status_code == 200, r.text
    out = download(client, r.json()["outputs"][0])
    # both pages still paint the same magenta, whatever the selection
    for pno in (0, 1):
        assert _magenta(out, pno) == pytest.approx(_magenta(src, pno), abs=1)
    pdf = pikepdf.open(io.BytesIO(out))
    data = r.json()["data"]
    if pages == "all":
        assert data["converted_to_process"] == ["Spot Red"]
        assert "/CS0" not in pdf.pages[0].Resources.ColorSpace
        assert b"/CS0" not in pdf.pages[1].Contents.read_bytes()
    else:
        # page 2 still selects /CS0 from the shared dict: it must stay, with a warning
        assert "/CS0" in pdf.pages[1].Resources.ColorSpace
        assert b"/CS0 cs" in pdf.pages[1].Contents.read_bytes()
        assert b"/CS0" not in pdf.pages[0].Contents.read_bytes()
        assert data["still_defined"] == ["Spot Red"]
        assert any("page(s) 2" in w for w in r.json()["warnings"])


def test_marks_visible_when_cropbox_smaller_than_media(client):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((100, 100), "x", fontsize=10)
    page.set_cropbox(pymupdf.Rect(50, 50, 545, 792))
    f = upload(client, doc.tobytes(), "cropped.pdf")
    r = client.post("/api/production/marks", json={"file_id": f["file_id"], "extend_media": True})
    assert r.status_code == 200, r.text
    assert not r.json()["warnings"]
    assert r.json()["data"]["pages"][0]["media_extended"] is True
    out = download(client, r.json()["outputs"][0])
    boxes = _boxes(client, upload(client, out, "m.pdf")["file_id"])["pages"][0]
    trim, crop = boxes["trim"], boxes["crop"]
    # the old CropBox is now the trim, and the visible area covers the marks around it
    assert (trim["x0"], trim["y0"], trim["x1"], trim["y1"]) == (50, 50, 545, 792)
    assert crop["x0"] < 50 - 27 and crop["x1"] > 545 + 27
    # the marks render (inside the visible area): many more inked pixels than the one letter

    def inked(data: bytes) -> int:
        pix = _open(data)[0].get_pixmap(dpi=144, colorspace=pymupdf.csGRAY, alpha=False)
        return sum(1 for v in pix.samples if v < 200)

    assert inked(out) > inked(doc.tobytes()) + 200


def test_marks_page_info_full_plate_list(client):
    f = upload(client, make_pdf(1), "a4.pdf")
    r = client.post("/api/production/marks", json={"file_id": f["file_id"], "page_info": True})
    assert r.status_code == 200, r.text
    text = _open(download(client, r.json()["outputs"][0]))[0].get_text()
    assert "Plates: Cyan, Magenta, Yellow, Black" in text
    assert "a4.pdf" in text


def test_marks_sheet_limit(client):
    doc = pymupdf.open()
    doc.new_page(width=14400, height=14400)
    f = upload(client, doc.tobytes(), "huge.pdf")
    r = client.post("/api/production/marks", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["pages"][0]["media_extended"] is False
    assert any("PDF limit" in w for w in r.json()["warnings"])
    r = client.post("/api/production/marks", json={"file_id": f["file_id"], "bleed_mm": 1e9, "bleed_marks": True})
    assert r.status_code == 422


def test_boxes_reject_non_finite_and_out_of_limits(client):
    fid = upload(client, make_pdf(1))["file_id"]
    body = (
        '{"file_id": "%s", "mode": "absolute", "box": "trim", "unit": "pt", "x0": 0, "y0": 0, "x1": Infinity, "y1": 1}'
    )
    r = client.post("/api/production/boxes", content=body % fid, headers={"content-type": "application/json"})
    assert r.status_code == 422
    absolute = {"file_id": fid, "mode": "absolute", "box": "trim", "unit": "pt", "y0": 0, "x1": 1, "y1": 1}
    r = client.post("/api/production/boxes", json={**absolute, "x0": -1e300, "force": True})
    assert r.status_code == 422
    r = client.post("/api/production/boxes", json={**absolute, "unit": "in", "x0": -1000, "force": True})
    assert r.status_code == 422
    r = client.post("/api/production/boxes", json={"file_id": fid, "mode": "add-bleed", "bleed_mm": 1e7})
    assert r.status_code == 422
    doc = pymupdf.open()
    doc.new_page(width=14400, height=14400)
    big = upload(client, doc.tobytes(), "big.pdf")
    r = client.post("/api/production/boxes", json={"file_id": big["file_id"], "mode": "add-bleed", "bleed_mm": 50})
    assert r.status_code == 422 and "14400" in r.json()["detail"]


def test_object_inspector_text_colorspace_per_span(client):
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    page.insert_text((20, 40), "rgb red", color=(1, 0, 0))
    page.insert_text((20, 80), "cmyk cyan", color=(1, 0, 0, 0))
    page.insert_text((20, 120), "rgb green", color=(0, 1, 0))
    f = upload(client, doc.tobytes(), "mixed.pdf")
    r = client.post("/api/production/objects", json={"file_id": f["file_id"], "filter": "text"})
    assert r.status_code == 200, r.text
    spans = {t["text"]: t["fill_colorspace"] for t in r.json()["data"]["text"]}
    assert spans == {"rgb red": "DeviceRGB", "cmyk cyan": "DeviceCMYK", "rgb green": "DeviceRGB"}


def test_read_only_routes_are_gated():
    from app import plans

    assert plans.route_tool("GET", "/api/production/boxes/{file_id}") == "page-boxes"
    assert plans.route_tool("GET", "/api/production/inks/{file_id}") == "ink-manager"
    assert plans.route_tool("DELETE", "/api/production/trap-presets/{preset_id}") == "trap-presets-save"
    assert plans.tool_tier("ink-manager") == "pro"


class _Proc:
    def __init__(self, code: int) -> None:
        self.returncode = code
        self.stderr = "" if code == 0 else "boom"


def test_ghostscript_command_passes_password(monkeypatch, tmp_path):
    seen: dict = {}

    def fake_run(cmd, timeout=None):
        seen["cmd"] = cmd
        return _Proc(1)

    monkeypatch.setattr(production, "run", fake_run)
    with pytest.raises(RuntimeError):
        production._plates_ghostscript("gs", tmp_path / "in.pdf", 0, 72, tmp_path, "s3cret")
    assert "-sPDFPassword=s3cret" in seen["cmd"] and seen["cmd"][-1].endswith("in.pdf")


def test_ghostscript_plate_parsing(monkeypatch, tmp_path):
    """tiffsep writes sep(<colorant>).tif with 255 = paper; plates come back as ink (255 = solid)."""
    from PIL import Image

    def fake_run(cmd, timeout=None):
        Image.new("L", (10, 5), 255).save(tmp_path / "sep(Cyan).tif")
        Image.new("L", (10, 5), 0).save(tmp_path / "sep(PANTONE 185 C).tif")
        return _Proc(0)

    monkeypatch.setattr(production, "run", fake_run)
    plates, w, h = production._plates_ghostscript("gs", tmp_path / "in.pdf", 0, 72, tmp_path)
    assert (w, h) == (10, 5)
    assert int(plates["Cyan"].max()) == 0 and int(plates["PANTONE 185 C"].min()) == 255


# ---- transparency flattener (app.flattener), Flattener Preview and presets ---------------------------------


def _glass_pdf() -> bytes:
    """Text above and under one translucent rectangle, plus text far away from it."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Heading stays vector", fontsize=20, fontname="tiro")
    page.insert_text((80, 420), "Under the glass", fontsize=14, fontname="helv")
    page.draw_rect(pymupdf.Rect(60, 380, 300, 460), color=None, fill=(1, 0, 0), fill_opacity=0.5)
    page.insert_text((80, 445), "Over the glass", fontsize=14, fontname="cour")
    data = doc.tobytes()
    doc.close()
    return data


def test_region_flattening_keeps_vector_text_and_removes_transparency(tmp_path):
    from app import flattener

    src = tmp_path / "glass.pdf"
    src.write_bytes(_glass_pdf())
    with pikepdf.open(src) as pdf:
        assert flattener.transparent_pages(pdf) == [0]
        an = flattener.analyze_page(pdf.pages[0])
        assert an.ok and len(an.transparent) == 1 and an.transparent[0].kind == "path"
        assert len(an.regions) == 1
    dst = tmp_path / "flat.pdf"
    rep = flattener.flatten_file(src, None, dst, flattener.preset_options("high"))
    assert rep["flattened"] == 1 and rep["pages"][0]["mode"] == "regions"
    with pikepdf.open(dst) as pdf:
        assert flattener.transparent_pages(pdf) == []  # no ExtGState alpha, soft mask or blend mode left
        assert "/Group" not in pdf.pages[0].obj
        images = list(pdf.pages[0].Resources.XObject.keys())
        assert len(images) == 1  # one raster for the one region
    out = _open(dst.read_bytes())
    text = out[0].get_text()
    for words in ("Heading stays vector", "Under the glass", "Over the glass"):
        assert words in text  # every text stays extractable
    fonts = {f[3] for f in out[0].get_fonts()}
    assert {"Times-Roman", "Helvetica", "Courier"} <= fonts  # in the original fonts
    # the heading is far from the region and stays live, visible vector text
    spans = [s for b in out[0].get_text("dict")["blocks"] for line in b.get("lines", []) for s in line["spans"]]
    heading = next(s for s in spans if "Heading" in s["text"])
    assert heading["font"].startswith("Times") and heading["alpha"] == 255
    # the translucent red is baked into the raster
    pix = out[0].get_pixmap(dpi=72)
    r, g, b = pix.pixel(250, 400)
    assert r > 200 and 100 < g < 160 and 100 < b < 160


def test_flattener_text_to_outlines_and_full_page_fallback(tmp_path, monkeypatch):
    from app import flattener

    src = tmp_path / "glass.pdf"
    src.write_bytes(_glass_pdf())
    with pikepdf.open(src) as pdf:
        an = flattener.analyze_page(pdf.pages[0])
    low = flattener.preset_options("low")
    high = flattener.preset_options("high")
    assert {o.index for o in an.outlined_text(low)} > {o.index for o in an.outlined_text(high)}
    # region detection failure falls back to rasterising the whole page, text kept as invisible text
    monkeypatch.setattr(flattener, "analyze_page", lambda page, opts=None: flattener.PageAnalysis(False, error="boom"))
    dst = tmp_path / "full.pdf"
    rep = flattener.flatten_file(src, None, dst, low)
    assert rep["pages"][0]["mode"] == "full-page" and any("boom" in w for w in rep["warnings"])
    assert "Under the glass" in _open(dst.read_bytes())[0].get_text()


def test_flattener_preview_highlights_and_counts(client):
    fid = upload(client, _glass_pdf(), "glass.pdf")["file_id"]
    counts = None
    for hl in ("transparent-objects", "affected-objects", "rasterized-regions", "text-outlined"):
        r = client.post("/api/production/flattener-preview", json={"file_id": fid, "page": 1, "highlight": hl,
                                                                   "preset": "high", "dpi": 48})
        assert r.status_code == 200, r.text
        res = r.json()
        assert res["data"]["png"].startswith("data:image/png;base64,") and res["outputs"][0]["name"].endswith(".png")
        counts = res["data"]["counts"]
    assert counts["transparent-objects"] == 1 and counts["rasterized-regions"] == 1
    assert counts["text-outlined"] == 1  # the text under the glass; the text over it stays live
    r = client.post("/api/production/flattener-preview", json={"file_id": fid, "preset": "low", "dpi": 48,
                                                               "highlight": "text-outlined"})
    assert r.json()["data"]["counts"]["text-outlined"] == 2
    assert client.post("/api/production/flattener-preview", json={"file_id": fid, "page": 9}).status_code == 404
    assert client.post("/api/production/flattener-preview",
                       json={"file_id": fid, "highlight": "bogus"}).status_code == 422


def test_flattener_presets_crud_and_apply(client):
    r = client.get("/api/production/flattener-presets")
    assert r.status_code == 200 and {p["id"] for p in r.json()["presets"]} >= {"low", "medium", "high"}
    r = client.post("/api/production/flattener-presets", json={"name": "Press 2400", "line_art_dpi": 2400,
                                                               "raster_dpi": 400})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert r.json()["settings"]["line_art_dpi"] == 2400
    assert client.post("/api/production/flattener-presets", json={"name": "high"}).status_code == 422
    assert client.post("/api/production/flattener-presets", json={"name": "x", "raster_dpi": 5}).status_code == 422
    fid = upload(client, _glass_pdf(), "glass.pdf")["file_id"]
    r = client.post("/api/production/flattener-presets/apply", json={"file_id": fid, "preset": pid, "pages": "1",
                                                                      "settings": {"line_art_dpi": 300}})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["preset"] == "Press 2400" and res["data"]["settings"]["line_art_dpi"] == 300
    assert res["data"]["pages"][0]["dpi"] == [400]
    raw = download(client, res["outputs"][0])
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        from app.flattener import transparent_pages

        assert transparent_pages(pdf) == []
    assert "Over the glass" in _open(raw)[0].get_text()
    assert client.delete(f"/api/production/flattener-presets/{pid}").status_code == 204
    assert client.delete(f"/api/production/flattener-presets/{pid}").status_code == 404
    r = client.post("/api/production/flattener-presets/apply", json={"file_id": fid, "preset": pid})
    assert r.status_code == 404


def test_separations_plate_metadata_boxes_and_overprint_warning(client, monkeypatch):
    monkeypatch.setattr(production, "ghostscript_bin", lambda: None)
    doc = _open(_cyan_pdf())
    doc[0].set_trimbox(pymupdf.Rect(20, 20, 575, 822))
    fid = upload(client, doc.tobytes(), "cyan.pdf")["file_id"]
    r = client.post("/api/production/separations", json={"file_id": fid, "dpi": 24, "simulate_overprint": True})
    assert r.status_code == 200, r.text
    res = r.json()
    plates = {p["name"]: p for p in res["data"]["plates"]}
    assert plates["Cyan"]["cmyk"] == [100.0, 0.0, 0.0, 0.0] and plates["Cyan"]["rgb"].startswith("#")
    sizes = {(p["png"][:30]) for p in res["data"]["plates"]}
    assert sizes  # every plate is inlined
    assert res["data"]["boxes"]["trim"] == [20.0, 20.0, 575.0, 822.0]
    assert res["data"]["boxes"]["media"] == [0.0, 0.0, 595.0, 842.0]
    assert res["data"]["overprint_simulated"] is False
    assert any("Overprint simulation needs Ghostscript" in w for w in res["warnings"])


def test_colorspace_objects_from_preflight_scan(client):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.draw_rect(pymupdf.Rect(100, 100, 200, 200), color=None, fill=(1, 0, 0))  # DeviceRGB
    page.draw_rect(pymupdf.Rect(300, 100, 400, 200), color=None, fill=(0, 1, 0, 0))  # DeviceCMYK
    page.insert_text((72, 400), "Gray text", fontsize=12, color=(0.5,))
    fid = upload(client, doc.tobytes(), "cs.pdf")["file_id"]
    r = client.post("/api/production/colorspace-objects", json={"file_id": fid, "page": 1})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["counts"]["DeviceRGB"] >= 1 and data["counts"]["DeviceCMYK"] >= 1 and data["counts"]["DeviceGray"] >= 1
    rgb = next(o for o in data["objects"] if o["colorspace"] == "DeviceRGB")
    assert rgb["bbox"] == pytest.approx([100, 100, 200, 200], abs=0.5)
    gray_text = next(o for o in data["objects"] if o["colorspace"] == "DeviceGray" and o["kind"] == "text")
    assert gray_text["bbox"][1] < 400 < gray_text["bbox"][3] + 2
    assert client.post("/api/production/colorspace-objects", json={"file_id": fid, "page": 3}).status_code == 404


def test_flattener_preset_names_and_page_overflow_warning(client):
    for name in ("Low resolution", "high resolution ", "MEDIUM"):
        assert client.post("/api/production/flattener-presets", json={"name": name}).status_code == 422
    fid = upload(client, _glass_pdf(), "glass.pdf")["file_id"]
    r = client.post("/api/production/flattener-presets/apply", json={"file_id": fid, "preset": "low",
                                                                      "pages": "1-999"})
    assert r.status_code == 200, r.text
    assert any("beyond 1" in w for w in r.json()["warnings"])


def test_flattener_renders_cmyk_regions_in_cmyk_documents(tmp_path):
    from app import flattener

    doc = pymupdf.open()
    doc.new_page(width=300, height=300)
    src = tmp_path / "src.pdf"
    doc.save(src)
    doc.close()
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pg = pdf.pages[0]
        gs = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.ExtGState, ca=0.5))
        pg.obj.Resources = pikepdf.Dictionary(ExtGState=pikepdf.Dictionary(GS1=gs))
        pg.obj.Contents = pdf.make_stream(b"0 0 0 1 k 20 20 100 100 re f q /GS1 gs 0.8 0.1 0 0 k 50 50 100 100 re f Q")
        assert flattener.blending_space(pdf, pg) == "cmyk"
        pdf.save(src)
    dst = tmp_path / "flat.pdf"
    rep = flattener.flatten_file(src, None, dst, flattener.preset_options("low"))
    assert rep["flattened"] == 1
    with pikepdf.open(dst) as pdf:
        spaces = {str(x.get("/ColorSpace")) for x in pdf.pages[0].images.values()}
        assert spaces == {"/DeviceCMYK"}
    rgb = flattener.preset_options("low", {"raster_colorspace": "rgb"})
    flattener.flatten_file(src, None, dst, rgb)
    with pikepdf.open(dst) as pdf:
        assert {str(x.get("/ColorSpace")) for x in pdf.pages[0].images.values()} == {"/DeviceRGB"}
