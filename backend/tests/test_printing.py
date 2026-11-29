from __future__ import annotations

import io

import pikepdf
import pymupdf
import pytest

from app.tools.printing import MM, ghostscript_bin

from .conftest import download, make_pdf, upload

A4 = (210 * MM, 297 * MM)


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _labelled(pages: int, width: float = 595, height: float = 842) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=width, height=height)
        page.insert_text((72, 72), f"Label{i + 1:02d}", fontsize=18)
        page.insert_text((72, 120), "The quick brown fox jumps over the lazy dog.", fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def _labels(doc: pymupdf.Document) -> list[str | None]:
    out = []
    for page in doc:
        words = [w[4] for w in page.get_text("words") if w[4].startswith("Label")]
        out.append(words[0] if words else None)
    return out


def _prepare(client, fid: str, **opts) -> dict:
    r = client.post("/api/printing/prepare", json={"file_id": fid, **opts})
    assert r.status_code == 200, r.text
    return r.json()


# ---- prepare --------------------------------------------------------------------------------------


def test_prepare_fits_letter_pages_onto_a4(client):
    f = upload(client, _labelled(3, 612, 792), "letter.pdf")
    res = _prepare(client, f["file_id"], paper="A4", scaling="fit")
    assert res["data"]["sheets"] == 3 and res["data"]["paper_mm"] == [210.0, 297.0]
    out = _open(download(client, res["outputs"][0]))
    assert out.page_count == 3
    for page in out:
        assert abs(page.rect.width - A4[0]) < 0.1 and abs(page.rect.height - A4[1]) < 0.1
        blocks = page.get_text("blocks")
        assert blocks, "content must survive as text (vector placement, not a raster)"
        for b in blocks:
            assert page.rect.contains(pymupdf.Rect(b[:4]))
    assert _labels(out) == ["Label01", "Label02", "Label03"]
    # Already scaled to the paper: the viewer must not rescale.
    cat = out.pdf_catalog()
    assert out.xref_get_key(cat, "ViewerPreferences/PrintScaling") == ("name", "/None")
    # Letter is wider and shorter than A4: fit scales by the width ratio and centres vertically.
    placement = res["data"]["placements"][0]
    assert placement["scale_percent"] == pytest.approx(A4[0] / 612 * 100, abs=0.2)


def test_prepare_actual_size_shrink_and_custom(client):
    f = upload(client, _labelled(1, 842, 1191), "a3.pdf")  # A3 page on A4 paper
    actual = _prepare(client, f["file_id"], scaling="actual")
    assert actual["data"]["placements"][0]["scale_percent"] == 100.0
    assert any("cropped" in w for w in actual["warnings"])
    shrink = _prepare(client, f["file_id"], scaling="shrink-oversized")
    assert shrink["data"]["placements"][0]["scale_percent"] < 100
    small = upload(client, _labelled(1, 300, 400), "small.pdf")
    keep = _prepare(client, small["file_id"], scaling="shrink-oversized")
    assert keep["data"]["placements"][0]["scale_percent"] == 100.0
    custom = _prepare(client, small["file_id"], scaling="custom", percent=50, center=False, margin_mm=10)
    out = _open(download(client, custom["outputs"][0]))
    words = [w for w in out[0].get_text("words") if w[4] == "Label01"]
    assert words and words[0][0] == pytest.approx(10 * MM + 72 * 0.5, abs=2)


def test_prepare_orientation_and_auto_rotate(client):
    f = upload(client, _labelled(1, 842, 595), "landscape.pdf")
    auto = _open(download(client, _prepare(client, f["file_id"])["outputs"][0]))
    assert auto[0].rect.width > auto[0].rect.height  # auto picks landscape paper
    res = _prepare(client, f["file_id"], orientation="portrait", auto_rotate=True)
    assert res["data"]["placements"][0]["rotated"] is True
    page = _open(download(client, res["outputs"][0]))[0]
    assert page.rect.width < page.rect.height
    res = _prepare(client, f["file_id"], orientation="portrait", auto_rotate=False)
    assert res["data"]["placements"][0]["rotated"] is False


def test_prepare_custom_paper_and_crop_marks(client):
    f = upload(client, _labelled(1), "doc.pdf")
    res = _prepare(client, f["file_id"], paper="custom", w_mm=250, h_mm=350, crop_marks=True, paper_tray_note="Tray 2")
    out = _open(download(client, res["outputs"][0]))
    assert abs(out[0].rect.width - 250 * MM) < 0.1 and abs(out[0].rect.height - 350 * MM) < 0.1
    assert len(out[0].get_drawings()) >= 1  # crop marks
    assert res["data"]["paper_tray_note"] == "Tray 2" and out.metadata["keywords"] == "Tray 2"
    r = client.post("/api/printing/prepare", json={"file_id": f["file_id"], "paper": "custom"})
    assert r.status_code == 400 and "w_mm" in r.json()["detail"]


def test_prepare_manual_duplex_front_and_back_order(client):
    f = upload(client, _labelled(5), "five.pdf")
    front = _prepare(client, f["file_id"], duplex="manual-front")
    out = _open(download(client, front["outputs"][0]))
    assert _labels(out) == ["Label01", "Label03", "Label05"]
    assert "pass 1 of 2" in front["data"]["duplex_instructions"]
    assert out.xref_get_key(out.pdf_catalog(), "ViewerPreferences/Duplex") == ("name", "/Simplex")

    back = _prepare(client, f["file_id"], duplex="manual-back")
    out = _open(download(client, back["outputs"][0]))
    # Pages 2 and 4, reversed, with a blank back for the odd last front so the stack stays aligned.
    assert _labels(out) == [None, "Label04", "Label02"]
    assert back["data"]["sheets"] == 3 and "pass 2 of 2" in back["data"]["duplex_instructions"]

    in_order = _prepare(client, f["file_id"], duplex="manual-back", manual_reverse_back=False, manual_flip="short-edge")
    out = _open(download(client, in_order["outputs"][0]))
    assert _labels(out) == ["Label02", "Label04", None]
    assert "rotated 180" in in_order["data"]["duplex_instructions"]


def test_prepare_duplex_copies_and_reverse(client):
    f = upload(client, _labelled(3), "three.pdf")
    res = _prepare(client, f["file_id"], duplex="long-edge", copies_collated=2)
    out = _open(download(client, res["outputs"][0]))
    assert _labels(out) == ["Label01", "Label02", "Label03", None] * 2
    assert res["data"]["sheets"] == 4
    assert out.xref_get_key(out.pdf_catalog(), "ViewerPreferences/Duplex") == ("name", "/DuplexFlipLongEdge")

    rev = _open(download(client, _prepare(client, f["file_id"], reverse_order=True)["outputs"][0]))
    assert _labels(rev) == ["Label03", "Label02", "Label01"]
    # Duplex reverse keeps front/back pairs together.
    rev2 = _open(
        download(client, _prepare(client, f["file_id"], reverse_order=True, duplex="short-edge")["outputs"][0])
    )
    assert _labels(rev2) == ["Label03", None, "Label01", "Label02"]


def _toc_doc() -> bytes:
    doc = _open(_labelled(6))
    doc.set_toc(
        [
            [1, "Intro", 1],
            [1, "Chapter A", 2],
            [2, "A.1 Details", 3],
            [1, "Chapter B", 4],
            [1, "Appendix", 6],
        ]
    )
    return doc.tobytes()


def test_prepare_bookmark_and_odd_even_selection(client):
    f = upload(client, _toc_doc(), "book.pdf")
    res = _prepare(client, f["file_id"], pages="bookmarks:^chapter")
    assert res["data"]["source_pages"] == [2, 3, 4, 5]
    assert _labels(_open(download(client, res["outputs"][0]))) == ["Label02", "Label03", "Label04", "Label05"]
    res = _prepare(client, f["file_id"], pages="bookmarks:details|appendix")
    assert res["data"]["source_pages"] == [3, 6]
    assert _prepare(client, f["file_id"], pages="even")["data"]["source_pages"] == [2, 4, 6]
    assert _prepare(client, f["file_id"], pages="odd")["data"]["source_pages"] == [1, 3, 5]

    r = client.post("/api/printing/prepare", json={"file_id": f["file_id"], "pages": "bookmarks:nothing-here"})
    assert r.status_code == 400
    r = client.post("/api/printing/prepare", json={"file_id": f["file_id"], "pages": "bookmarks:(unclosed"})
    assert r.status_code == 400 and "pattern" in r.json()["detail"]
    plain = upload(client, make_pdf(2), "plain.pdf")
    r = client.post("/api/printing/prepare", json={"file_id": plain["file_id"], "pages": "bookmarks:x"})
    assert r.status_code == 400 and "no bookmarks" in r.json()["detail"]


def _layered_pdf() -> bytes:
    """Two layers: 'ScreenOnly' is visible on screen but has /Usage /Print /PrintState /OFF;
    'Hidden' is off in the default configuration."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    screen = doc.add_ocg("ScreenOnly", on=True)
    hidden = doc.add_ocg("Hidden", on=False)
    page.insert_text((72, 72), "AlwaysText", fontsize=14)
    page.insert_text((72, 120), "ScreenText", fontsize=14, oc=screen)
    page.insert_text((72, 170), "HiddenText", fontsize=14, oc=hidden)
    data = doc.tobytes()
    doc.close()
    pdf = pikepdf.open(io.BytesIO(data))
    for g in pdf.Root.OCProperties.OCGs:
        if str(g.Name) == "ScreenOnly":
            g.Usage = pikepdf.Dictionary(Print=pikepdf.Dictionary(PrintState=pikepdf.Name.OFF))
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_prepare_layers_modes(client):
    f = upload(client, _layered_pdf(), "layers.pdf")

    def text(mode: str) -> str:
        res = _prepare(client, f["file_id"], layers=mode)
        assert res["data"]["layers"]["layers"] == 2
        return _open(download(client, res["outputs"][0]))[0].get_text()

    printed = text("print-visibility")
    assert "AlwaysText" in printed and "ScreenText" not in printed and "HiddenText" not in printed
    current = text("current")
    assert "ScreenText" in current and "HiddenText" not in current
    everything = text("all")
    assert "ScreenText" in everything and "HiddenText" in everything


def _commented_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Important claim without a source.", fontsize=12)
    hl = page.add_highlight_annot(page.search_for("Important claim")[0])
    hl.set_info(content="Needs a citation", title="Reviewer")
    hl.update()
    note = page.add_text_annot((400, 300), "Check the totals on this page")
    note.set_info(title="Ada")
    note.update()
    sq = page.add_rect_annot(pymupdf.Rect(100, 400, 200, 450))
    sq.set_info(content="Screen-only box", title="Ada")
    sq.set_flags(0)  # no Print flag: only "document and markups" prints it
    sq.update()
    page2 = doc.new_page(width=595, height=842)
    page2.insert_text((72, 100), "Second page without comments.", fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def test_prepare_comment_modes(client):
    f = upload(client, _commented_pdf(), "review.pdf")
    none = _prepare(client, f["file_id"], print_comments="none")
    assert none["data"]["annotations_removed"] == 3 and none["data"]["annotations_baked"] == 0
    doc_mode = _prepare(client, f["file_id"], print_comments="document")
    # Acrobat "Document": page content and form fields only, even for comments with the Print flag.
    assert doc_mode["data"]["annotations_baked"] == 0 and doc_mode["data"]["annotations_removed"] == 3
    markups = _prepare(client, f["file_id"], print_comments="document-and-markups")
    assert markups["data"]["annotations_baked"] == 3
    out = _open(download(client, markups["outputs"][0]))
    assert not list(out[0].annots())  # flattened into the page content

    summary = _prepare(client, f["file_id"], print_comments="summary")
    assert summary["data"]["comments"] == 3 and summary["data"]["summary_pages"] == 1
    out = _open(download(client, summary["outputs"][0]))
    assert out.page_count == 3
    last = out[-1].get_text()
    assert "Comment summary" in last and "Needs a citation" in last and "Reviewer" in last
    assert "Check the totals" in last and "Important claim" in last  # marked text is quoted


def test_prepare_form_fields_grayscale_and_print_as_image(client):
    doc = _open(_labelled(1))
    w = pymupdf.Widget()
    w.field_name, w.field_type = "name", pymupdf.PDF_WIDGET_TYPE_TEXT
    w.rect, w.field_value = pymupdf.Rect(72, 200, 300, 230), "FieldValue"
    doc[0].add_widget(w)
    doc[0].draw_rect(pymupdf.Rect(72, 300, 200, 400), color=(1, 0, 0), fill=(1, 0, 0))
    f = upload(client, doc.tobytes(), "form.pdf")

    shown = _open(download(client, _prepare(client, f["file_id"])["outputs"][0]))
    assert "FieldValue" in shown[0].get_text() and not list(shown[0].widgets())
    hidden = _open(download(client, _prepare(client, f["file_id"], include_form_fields="none")["outputs"][0]))
    assert "FieldValue" not in hidden[0].get_text()

    gray = _prepare(client, f["file_id"], grayscale=True)
    assert gray["data"]["grayscale"] == "recolor"
    pix = _open(download(client, gray["outputs"][0]))[0].get_pixmap(dpi=36)
    r, g, b = pix.pixel(int(pix.width * 0.25), int(pix.height * 0.42))
    assert r == g == b

    raster = _prepare(client, f["file_id"], print_as_image_dpi=72)
    page = _open(download(client, raster["outputs"][0]))[0]
    assert page.get_text().strip() == "" and page.get_images()


def test_prepare_errors(client):
    r = client.post("/api/printing/prepare", json={"file_id": "0" * 32})
    assert r.status_code == 404
    f = upload(client, make_pdf(2), "x.pdf")
    r = client.post("/api/printing/prepare", json={"file_id": f["file_id"], "pages": "9-"})
    assert r.status_code == 400
    r = client.post("/api/printing/prepare", json={"file_id": f["file_id"], "copies_collated": 0})
    assert r.status_code == 422


# ---- poster ---------------------------------------------------------------------------------------


def _poster_source() -> bytes:
    doc = _open(_labelled(2))
    for page in doc:
        # A solid square straddling the overlap zone between tile columns 1 and 2.
        page.draw_rect(pymupdf.Rect(318, 100, 328, 110), color=(0, 0, 0), fill=(0, 0, 0))
    return doc.tobytes()


def _dark(pix: pymupdf.Pixmap, rect: tuple[int, int, int, int]) -> bool:
    x0, y0, x1, y1 = rect
    return any(pix.pixel(x, y)[0] < 80 for x in range(x0, x1) for y in range(y0, y1))


def test_poster_tiles_two_by_two_with_overlap(client):
    f = upload(client, _poster_source(), "poster.pdf")
    r = client.post(
        "/api/printing/poster",
        json={
            "file_id": f["file_id"],
            "tile_scale": 180,
            "paper": "A4",
            "orientation": "portrait",
            "overlap_mm": 10,
            "margin_mm": 0,
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["tiles_x"] == 2 and res["data"]["tiles_y"] == 2
    assert res["data"]["sheets"] == 8  # 4 sheets per page, two pages
    out = _open(download(client, res["outputs"][0]))
    assert out.page_count == 8
    for page in out:
        assert abs(page.rect.width - A4[0]) < 0.1
    # The square (source x 318-328 -> poster 572-590 pt) is on tile 1 and, thanks to the
    # 10 mm overlap (step 566.9 pt), also on the left edge of tile 2.
    t1 = out[0].get_pixmap(dpi=72, colorspace=pymupdf.csGRAY)
    t2 = out[1].get_pixmap(dpi=72, colorspace=pymupdf.csGRAY)
    assert _dark(t1, (574, 182, 588, 196))
    assert _dark(t2, (7, 182, 21, 196))
    assert not _dark(t2, (40, 182, 60, 196))


def test_poster_target_width_labels_and_marks(client):
    f = upload(client, _poster_source(), "poster.pdf")
    r = client.post(
        "/api/printing/poster",
        json={
            "file_id": f["file_id"],
            "pages": "1",
            "target_width_mm": 600,
            "paper": "A3",
            "cut_marks": True,
            "labels": True,
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["pages"][0]["poster_mm"][0] == pytest.approx(600, abs=0.2)
    assert data["sheets"] == data["tiles_x"] * data["tiles_y"] >= 2
    out = _open(download(client, r.json()["outputs"][0]))
    assert "tile row 1/" in out[0].get_text()
    assert out[0].get_drawings()


def test_poster_rejects_impossible_layout(client):
    f = upload(client, make_pdf(1), "p.pdf")
    r = client.post(
        "/api/printing/poster", json={"file_id": f["file_id"], "margin_mm": 50, "overlap_mm": 100, "paper": "A5"}
    )
    assert r.status_code == 400


# ---- with comments --------------------------------------------------------------------------------


def test_with_comments_sidebar(client):
    f = upload(client, _commented_pdf(), "review.pdf")
    r = client.post("/api/printing/with-comments", json={"file_id": f["file_id"], "layout": "sidebar"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["comments"] == 3 and res["data"]["connector_lines"] == 3
    out = _open(download(client, res["outputs"][0]))
    assert out.page_count == 2
    first = out[0]
    text = first.get_text()
    assert "Needs a citation" in text and "Reviewer" in text and "Check the totals" in text
    # The page itself is scaled to 70 % on the left; comment text sits in the right column.
    words = [w for w in first.get_text("words") if w[4] == "citation"]
    assert words and words[0][0] > first.rect.width * 0.7
    assert [c["author"] for c in res["data"]["comment_list"]] == ["Reviewer", "Ada", "Ada"]

    skip = client.post(
        "/api/printing/with-comments",
        json={"file_id": f["file_id"], "layout": "sidebar", "include_pages_without_comments": False},
    )
    assert skip.json()["data"]["output_pages"] == 1


def test_with_comments_inline_and_errors(client):
    f = upload(client, _commented_pdf(), "review.pdf")
    r = client.post("/api/printing/with-comments", json={"file_id": f["file_id"], "layout": "inline-flattened"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["note_callouts"] == 3
    out = _open(download(client, res["outputs"][0]))
    text = out[0].get_text()
    assert "Check the totals" in text and "Needs a citation" in text and not list(out[0].annots())

    plain = upload(client, make_pdf(1), "plain.pdf")
    r = client.post(
        "/api/printing/with-comments",
        json={"file_id": plain["file_id"], "include_pages_without_comments": False},
    )
    assert r.status_code == 400
    r = client.post("/api/printing/with-comments", json={"file_id": plain["file_id"], "font_size": 2})
    assert r.status_code == 422


# ---- separations ----------------------------------------------------------------------------------


def _cyan_pdf(pages: int = 2) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page(width=300, height=300)
        page.draw_rect(pymupdf.Rect(50, 50, 250, 250), color=None, fill=(0, 1, 1))  # RGB cyan
    data = doc.tobytes()
    doc.close()
    return data


def test_separations_one_sheet_per_plate_per_page(client):
    f = upload(client, _cyan_pdf(2), "cyan.pdf")
    r = client.post("/api/printing/separations", json={"file_id": f["file_id"], "dpi": 50})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["sheets"] == 8
    out = _open(download(client, res["outputs"][0]))
    assert out.page_count == 8
    assert "Cyan plate - page 1" in out[0].get_text() and "Black plate - page 2" in out[7].get_text()
    rows = res["data"]["rows"]
    cov = {(row["page"], row["plate"]): row["coverage_percent"] for row in rows}
    assert cov[(1, "Cyan")] > 20 and cov[(1, "Magenta")] < cov[(1, "Cyan")] / 4
    assert out[0].get_images() and len(out[0].get_drawings()) >= 4  # plate image + registration marks

    two = client.post(
        "/api/printing/separations", json={"file_id": f["file_id"], "plates": "cyan, K", "pages": "1", "dpi": 40}
    )
    assert two.status_code == 200 and two.json()["data"]["sheets"] == 2
    assert two.json()["data"]["plates"] == ["Cyan", "Black"]


@pytest.mark.skipif(ghostscript_bin() is not None, reason="checks the behaviour without Ghostscript")
def test_separations_spot_plates_need_ghostscript(client):
    f = upload(client, _cyan_pdf(1), "cyan.pdf")
    r = client.post("/api/printing/separations", json={"file_id": f["file_id"], "plates": ["PANTONE 185 C"], "dpi": 40})
    assert r.status_code == 501 and "Ghostscript" in r.json()["detail"]
    r = client.post("/api/printing/separations", json={"file_id": f["file_id"], "plates": ["C", "Gold"], "dpi": 40})
    assert r.status_code == 200 and r.json()["data"]["sheets"] == 1
    assert any("Ghostscript" in w for w in r.json()["warnings"])
    r = client.post("/api/printing/separations", json={"file_id": f["file_id"], "plates": []})
    assert r.status_code == 400


@pytest.mark.skipif(ghostscript_bin() is None, reason="Ghostscript is not installed")
def test_separations_with_ghostscript(client):
    f = upload(client, _cyan_pdf(1), "cyan.pdf")
    r = client.post(
        "/api/printing/separations", json={"file_id": f["file_id"], "plates": ["C", "M", "Y", "K", "Spot"], "dpi": 40}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["sheets"] == 4


# ---- presets --------------------------------------------------------------------------------------


def test_presets_written_and_read(client):
    f = upload(client, make_pdf(5), "doc.pdf")
    r = client.get(f"/api/printing/presets/{f['file_id']}")
    assert r.status_code == 200 and r.json()["duplex"] is None
    r = client.post(
        "/api/printing/presets",
        json={
            "file_id": f["file_id"],
            "print_scaling": "none",
            "duplex": "duplex-flip-long",
            "pick_tray_by_pdf_size": True,
            "num_copies": 3,
            "print_page_range": [[1, 2], [4, 5]],
            "print_clip": "trim",
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert set(res["data"]["changed"]) >= {"PrintScaling", "Duplex", "PickTrayByPDFSize", "NumCopies", "PrintPageRange"}
    out_id = res["outputs"][0]["file_id"]
    prefs = client.get(f"/api/printing/presets/{out_id}").json()
    assert prefs["print_scaling"] == "none" and prefs["duplex"] == "duplex-flip-long"
    assert prefs["pick_tray_by_pdf_size"] is True and prefs["num_copies"] == 3
    assert prefs["print_page_range"] == [[1, 2], [4, 5]] and prefs["print_clip"] == "trim"
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        vp = pdf.Root.ViewerPreferences
        assert vp.PrintScaling == pikepdf.Name("/None") and vp.Duplex == pikepdf.Name.DuplexFlipLongEdge
        assert list(vp.PrintPageRange) == [1, 2, 4, 5]
        assert pdf.pdf_version >= "1.7"
        assert len(pdf.pages) == 5

    # Text ranges from the generic form, and clearing.
    r = client.post(
        "/api/printing/presets", json={"file_id": out_id, "print_page_range": "2-3, 5", "duplex": "simplex"}
    )
    prefs = client.get(f"/api/printing/presets/{r.json()['outputs'][0]['file_id']}").json()
    assert prefs["print_page_range"] == [[2, 3], [5, 5]] and prefs["duplex"] == "simplex" and prefs["num_copies"] == 3
    r = client.post("/api/printing/presets", json={"file_id": out_id, "clear": True})
    prefs = client.get(f"/api/printing/presets/{r.json()['outputs'][0]['file_id']}").json()
    assert prefs["duplex"] is None and prefs["print_page_range"] is None


def test_presets_errors_and_encryption(client):
    f = upload(client, make_pdf(3), "doc.pdf")
    r = client.post("/api/printing/presets", json={"file_id": f["file_id"], "print_page_range": "2-9"})
    assert r.status_code == 400
    r = client.post("/api/printing/presets", json={"file_id": f["file_id"]})
    assert r.status_code == 400
    assert client.get("/api/printing/presets/" + "0" * 32).status_code == 404

    enc = _open(make_pdf(2)).tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="owner")
    e = upload(client, enc, "locked.pdf")
    assert client.post("/api/printing/presets", json={"file_id": e["file_id"], "num_copies": 2}).status_code == 401
    r = client.post("/api/printing/presets", json={"file_id": e["file_id"], "password": "pw", "num_copies": 2})
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.needs_pass  # encryption is preserved


# ---- info -----------------------------------------------------------------------------------------


def test_page_info_mixed_sizes(client):
    doc = pymupdf.open()
    doc.new_page(width=595.28, height=841.89)
    doc.new_page(width=595.28, height=841.89)
    doc.new_page(width=792, height=612)
    f = upload(client, doc.tobytes(), "mixed.pdf")
    r = client.get(f"/api/printing/info/{f['file_id']}")
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["page_count"] == 3 and info["mixed_sizes"] is True
    assert info["suggested_paper"] == "A4"
    assert [p["paper"] for p in info["pages"]] == ["A4", "A4", "Letter"]
    assert info["pages"][2]["orientation"] == "landscape" and info["pages"][0]["width_mm"] == 210.0
    assert info["pages"][2]["width_in"] == 11.0
    assert info["sheets_duplex"] == 2 and info["sheets_simplex"] == 3

    big = pymupdf.open()
    big.new_page(width=2000, height=3000)
    b = upload(client, big.tobytes(), "big.pdf")
    info = client.get(f"/api/printing/info/{b['file_id']}").json()
    assert info["mixed_sizes"] is False and "Poster" in info["suggestion_note"]
    assert client.get("/api/printing/info/" + "0" * 32).status_code == 404


def test_rotated_pages_are_placed_as_displayed(client):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.draw_rect(pymupdf.Rect(0, 0, 100, 100), color=(0, 0, 0), fill=(0, 0, 0))
    page.set_rotation(90)  # displayed landscape; the square shows at the top-right
    f = upload(client, doc.tobytes(), "rotated.pdf")
    res = _prepare(client, f["file_id"], paper="A4", orientation="landscape")
    out = _open(download(client, res["outputs"][0]))
    assert out[0].rect.width > out[0].rect.height
    pix = out[0].get_pixmap(dpi=36, colorspace=pymupdf.csGRAY)
    assert pix.pixel(pix.width - 10, 10)[0] < 80 and pix.pixel(10, 10)[0] > 200
    r = client.post(
        "/api/printing/poster", json={"file_id": f["file_id"], "tile_scale": 100, "margin_mm": 0, "paper": "A3"}
    )
    assert r.status_code == 200, r.text
    tile = _open(download(client, r.json()["outputs"][0]))[0].get_pixmap(dpi=36, colorspace=pymupdf.csGRAY)
    assert r.json()["data"]["sheets"] == 1 and tile.pixel(411, 10)[0] < 80  # image spans x 0-842 pt


# ---- review fixes -----------------------------------------------------------------------------------


def _yellow_pixels(page: pymupdf.Page) -> int:
    pix = page.get_pixmap(dpi=50, alpha=False)
    data = pix.samples
    n = 0
    for i in range(0, len(data), 3):
        r, g, b = data[i], data[i + 1], data[i + 2]
        if r > 200 and g > 200 and b < 120:
            n += 1
    return n


def _stamped_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Important claim without a source.", fontsize=12)
    page.add_highlight_annot(page.search_for("Important claim")[0]).update()
    page.add_stamp_annot(pymupdf.Rect(300, 500, 500, 560), stamp=0).update()
    data = doc.tobytes()
    doc.close()
    return data


def test_document_mode_leaves_markups_out(client):
    f = upload(client, _stamped_pdf(), "stamped.pdf")
    counts = {}
    for mode in ("none", "document", "document-and-stamps", "document-and-markups"):
        res = _prepare(client, f["file_id"], print_comments=mode, paper="A4", scaling="actual")
        counts[mode] = (res["data"]["annotations_baked"], _yellow_pixels(_open(download(client, res["outputs"][0]))[0]))
    assert counts["none"] == (0, 0)
    assert counts["document"] == (0, 0)  # the highlight has the Print flag but is a comment
    assert counts["document-and-stamps"][0] == 1 and counts["document-and-stamps"][1] == 0
    assert counts["document-and-markups"][0] == 2 and counts["document-and-markups"][1] > 50


UNICODE_NOTE = "Unicode: café Привет 中文 مرحبا Ελληνικά"


def _unicode_commented_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Important claim without a source.", fontsize=12)
    hl = page.add_highlight_annot(page.search_for("Important claim")[0])
    hl.set_info(content=UNICODE_NOTE, title="Иван Петров")
    hl.update()
    data = doc.tobytes()
    doc.close()
    return data


def _normalised_text(doc: pymupdf.Document) -> str:
    import unicodedata

    # Shaped Arabic is extracted as presentation forms; NFKC maps them back to the base letters.
    return unicodedata.normalize("NFKC", " ".join(page.get_text() for page in doc))


def test_comment_summary_and_sidebar_keep_non_latin_text(client):
    f = upload(client, _unicode_commented_pdf(), "unicode.pdf")
    summary = _prepare(client, f["file_id"], print_comments="summary")
    raw = download(client, summary["outputs"][0])
    text = _normalised_text(_open(raw))
    for word in ("café", "Привет", "中文", "مرحبا", "Ελληνικά", "Иван Петров"):
        assert word in text, word
    assert len(raw) < 1_500_000  # fallback fonts are subset, not embedded whole

    for layout in ("sidebar", "inline-flattened"):
        r = client.post("/api/printing/with-comments", json={"file_id": f["file_id"], "layout": layout})
        assert r.status_code == 200, r.text
        text = _normalised_text(_open(download(client, r.json()["outputs"][0])))
        for word in ("Привет", "中文", "مرحبا", "Ελληνικά"):
            assert word in text, (layout, word)


def test_manual_back_blank_matches_its_front_orientation(client):
    f = upload(client, _labelled(3, 842, 595), "landscape.pdf")
    back = _prepare(client, f["file_id"], duplex="manual-back")
    out = _open(download(client, back["outputs"][0]))
    assert _labels(out) == [None, "Label02"]
    sizes = {(round(p.rect.width), round(p.rect.height)) for p in out}
    assert sizes == {(842, 595)}


def _hidden_run_pdf() -> bytes:
    pdf = pikepdf.new()
    ocg = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name=pikepdf.String("L1")))
    pdf.Root.OCProperties = pikepdf.Dictionary(
        OCGs=pikepdf.Array([ocg]), D=pikepdf.Dictionary(OFF=pikepdf.Array([ocg]), Order=pikepdf.Array([ocg]))
    )
    font = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica)
    )
    content = b"BT /F1 12 Tf 72 700 Td /OC /L1 BDC (HIDDEN) Tj EMC (VISIBLE) Tj ET"
    page = pikepdf.Dictionary(
        Type=pikepdf.Name.Page,
        MediaBox=pikepdf.Array([0, 0, 595, 842]),
        Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font), Properties=pikepdf.Dictionary(L1=ocg)),
        Contents=pdf.make_stream(content),
    )
    pdf.pages.append(pikepdf.Page(page))
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_hidden_layer_text_keeps_following_text_in_place(client):
    f = upload(client, _hidden_run_pdf(), "hidden-run.pdf")
    res = _prepare(client, f["file_id"], paper="A4", scaling="actual", layers="print-visibility")
    page = _open(download(client, res["outputs"][0]))[0]
    words = {w[4]: w for w in page.get_text("words")}
    assert "HIDDEN" not in page.get_text() and "VISIBLE" in words
    # Sheet is A4 (595.3 x 841.9) with the 595 x 842 page centred at 100 %: x offset ~ 0.
    expected = 72 + pymupdf.get_text_length("HIDDEN", fontname="helv", fontsize=12)
    assert abs(words["VISIBLE"][0] - expected) < 1.5, words["VISIBLE"]


def test_poster_row_labels_stay_unique():
    from app.tools.printing import _row_letters

    assert [_row_letters(i) for i in (0, 25, 26, 27, 51, 52, 701, 702)] == [
        "A", "Z", "AA", "AB", "AZ", "BA", "ZZ", "AAA",
    ]  # fmt: skip
    assert len({_row_letters(i) for i in range(2000)}) == 2000


def test_raster_renders_are_pixel_capped(client, monkeypatch):
    from app.tools import printing

    assert printing.capped_dpi(pymupdf.Rect(0, 0, 14400, 14400), 600) <= 40
    assert printing.capped_dpi(pymupdf.Rect(0, 0, 595, 842), 300) == 300
    monkeypatch.setattr(printing, "MAX_PIXELS", 250_000)
    f = upload(client, _cyan_pdf(1), "cyan.pdf")
    r = client.post("/api/printing/separations", json={"file_id": f["file_id"], "dpi": 300, "plates": ["C"]})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["dpi"] < 300 and any("too large" in w for w in res["warnings"])
    img = _open(download(client, res["outputs"][0]))[0].get_images()[0]
    assert img[2] * img[3] <= 250_000
    res = _prepare(client, f["file_id"], print_as_image_dpi=300)
    assert any("too large to rasterise" in w for w in res["warnings"])


# ---- viewer print dialog: custom percent, pages per sheet, layers as shown -----------------------------


def test_prepare_custom_percent(client):
    f = upload(client, _labelled(1), "one.pdf")
    res = _prepare(client, f["file_id"], paper="A4", scaling="custom", percent=50)
    assert res["data"]["percent"] == 50 and res["data"]["placements"][0]["scale_percent"] == 50.0
    out = _open(download(client, res["outputs"][0]))
    words = [w for w in out[0].get_text("words") if w[4].startswith("Label")]
    # the 18 pt label is half size, and the page is centred on the sheet
    assert words and abs((words[0][3] - words[0][1]) - 0.5 * 18 * 1.16) < 3
    res = _prepare(client, f["file_id"], scaling="fit")
    assert res["data"]["percent"] is None


def test_prepare_pages_per_sheet_orders_and_borders(client):
    f = upload(client, _labelled(5), "five.pdf")
    res = _prepare(client, f["file_id"], paper="A4", pages_per_sheet=4, nup_borders=True)
    data = res["data"]
    assert data["pages_per_sheet"] == 4 and data["output_pages"] == 2
    assert data["placements"][0]["source_pages"] == [1, 2, 3, 4] and data["placements"][1]["source_pages"] == [5]
    out = _open(download(client, res["outputs"][0]))
    assert out.page_count == 2
    page = out[0]
    assert abs(page.rect.width - A4[0]) < 1 and abs(page.rect.height - A4[1]) < 1
    pos = {w[4]: (w[0], w[1]) for w in page.get_text("words") if w[4].startswith("Label")}
    assert set(pos) == {"Label01", "Label02", "Label03", "Label04"}
    # horizontal: 1 2 / 3 4
    assert pos["Label01"][0] < pos["Label02"][0] and abs(pos["Label01"][1] - pos["Label02"][1]) < 1
    assert pos["Label03"][1] > pos["Label01"][1] and pos["Label03"][0] < pos["Label04"][0]
    assert len([d for d in page.get_drawings() if d.get("items")]) >= 4  # one border per page

    def layout(order: str) -> dict[str, tuple[float, float]]:
        r = _prepare(client, f["file_id"], pages_per_sheet=4, nup_order=order)
        pg = _open(download(client, r["outputs"][0]))[0]
        return {w[4]: (w[0], w[1]) for w in pg.get_text("words") if w[4].startswith("Label")}

    v = layout("vertical")  # 1 3 / 2 4
    assert abs(v["Label01"][0] - v["Label02"][0]) < 1 and v["Label02"][1] > v["Label01"][1]
    assert v["Label03"][0] > v["Label01"][0]
    hr = layout("horizontal-reversed")  # 2 1 / 4 3
    assert hr["Label01"][0] > hr["Label02"][0] and abs(hr["Label01"][1] - hr["Label02"][1]) < 1
    vr = layout("vertical-reversed")  # 3 1 / 4 2
    assert vr["Label01"][0] > vr["Label03"][0] and vr["Label02"][1] > vr["Label01"][1]


def test_prepare_two_up_landscape_sheet_and_duplex_copies(client):
    f = upload(client, _labelled(3), "three.pdf")
    res = _prepare(client, f["file_id"], paper="A4", pages_per_sheet=2, duplex="long-edge", copies_collated=2)
    data = res["data"]
    # 3 pages, 2-up -> 2 faces per copy (already even), 2 copies -> 4 faces
    assert data["output_pages"] == 4
    out = _open(download(client, res["outputs"][0]))
    assert out[0].rect.width > out[0].rect.height  # two portrait pages side by side on landscape paper
    assert _labels(out) == ["Label01", "Label03", "Label01", "Label03"]
    for n in (6, 9, 16):
        r = _prepare(client, f["file_id"], pages_per_sheet=n)
        assert r["data"]["output_pages"] == 1
    assert client.post("/api/printing/prepare", json={"file_id": f["file_id"], "pages_per_sheet": 3}).status_code == 422


def test_prepare_layers_as_shown(client):
    data = _layered_pdf()
    f = upload(client, data, "layers.pdf")
    with pikepdf.open(io.BytesIO(data)) as pdf:
        xrefs = {str(o.Name): o.objgen[0] for o in pdf.Root.OCProperties.OCGs}
    states = {str(xrefs["Hidden"]): True, str(xrefs["ScreenOnly"]): False}
    res = _prepare(client, f["file_id"], layers="current", layer_states=states)
    text = _open(download(client, res["outputs"][0]))[0].get_text()
    assert "HiddenText" in text and "ScreenText" not in text
    res = _prepare(client, f["file_id"], layers="current")
    assert "HiddenText" not in _open(download(client, res["outputs"][0]))[0].get_text()
