from __future__ import annotations

import datetime as dt
import io

import pymupdf
import pytest

from .conftest import download, make_pdf, upload


def png_bytes(color="red", size=(40, 40)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def open_out(client, res: dict, idx: int = 0) -> pymupdf.Document:
    return pymupdf.open("pdf", download(client, res["outputs"][idx]))


def form_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    w = pymupdf.Widget()
    w.field_name = "name"
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.rect = pymupdf.Rect(72, 72, 300, 100)
    page.add_widget(w)
    w = pymupdf.Widget()
    w.field_name = "agree"
    w.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    w.rect = pymupdf.Rect(72, 120, 92, 140)
    page.add_widget(w)
    return doc.tobytes()


# ---- inspectors ---------------------------------------------------------------


def test_text_spans_images_links_annotations(client):
    doc = pymupdf.open("pdf", make_pdf(1))
    page = doc[0]
    page.insert_image(pymupdf.Rect(300, 300, 400, 400), stream=png_bytes())
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 60, 200, 80), "uri": "https://example.com"})
    a = page.add_highlight_annot(page.search_for("quick")[0])
    a.set_info(content="note", title="tester")
    a.update()
    f = upload(client, doc.tobytes())
    fid = f["file_id"]

    spans = client.get(f"/api/edit/text-spans/{fid}/1").json()
    assert spans["width"] == 595 and spans["blocks"]
    span = spans["blocks"][0]["lines"][0]["spans"][0]
    assert "Hello Folio" in span["text"] and span["color"] == "#000000" and span["size"] == 18

    imgs = client.get(f"/api/edit/images/{fid}/1").json()
    assert len(imgs) == 1 and imgs[0]["xref"] > 0 and imgs[0]["width"] == 40

    links = client.get(f"/api/edit/links/{fid}").json()
    assert links == [
        {
            "page": 1,
            "xref": links[0]["xref"],
            "rect": [72.0, 60.0, 200.0, 80.0],
            "kind": "uri",
            "uri": "https://example.com",
        }
    ]

    annots = client.get(f"/api/edit/annotations/{fid}").json()
    assert len(annots) == 1
    assert annots[0]["type"] == "Highlight" and annots[0]["author"] == "tester" and annots[0]["contents"] == "note"
    assert client.get(f"/api/edit/text-spans/{fid}/9").status_code == 404


# ---- /apply ---------------------------------------------------------------------


def test_apply_mixed_ops(client):
    doc = pymupdf.open("pdf", make_pdf(3))
    # add form fields on page 1 so form_value has something to set
    page = doc[0]
    w = pymupdf.Widget()
    w.field_name = "name"
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.rect = pymupdf.Rect(72, 400, 300, 430)
    page.add_widget(w)
    doc[1].insert_text((72, 300), "TOPSECRET", fontsize=14)
    pdf = upload(client, doc.tobytes())
    img = upload(client, png_bytes("blue"), "sig.png", "image/png")
    secret_rect = list(doc[1].search_for("TOPSECRET")[0])
    fox_rect = list(doc[0].search_for("quick brown fox")[0])

    ops = [
        {"type": "highlight", "page": 1, "rects": [fox_rect], "color": "#00ff00", "author": "me", "contents": "hi"},
        {"type": "ink", "page": 1, "paths": [[[10, 10], [50, 60], [90, 20]]], "color": "#0000ff", "width": 3},
        {"type": "rect", "page": 1, "rect": [300, 300, 400, 350], "stroke": "#ff0000", "fill": "#ffff00"},
        {"type": "arrow", "page": 1, "from": [100, 500], "to": [200, 550]},
        {"type": "note", "page": 1, "point": [500, 50], "contents": "a note"},
        {"type": "freetext", "page": 1, "rect": [72, 600, 300, 640], "text": "Free text here", "color": "#ff0000"},
        {"type": "text", "page": 1, "rect": [72, 650, 400, 700], "text": "BAKEDTEXT", "font_size": 14},
        {"type": "image", "page": 1, "rect": [400, 600, 500, 700], "image_file_id": img["file_id"]},
        {"type": "link", "page": 1, "rect": [72, 650, 400, 700], "uri": "https://folio.example"},
        {"type": "link", "page": 1, "rect": [72, 700, 200, 720], "target_page": 2},
        {"type": "redact", "page": 2, "rects": [secret_rect]},
        {"type": "replace_text", "page": 1, "rect": fox_rect, "text": "slow red cat"},
        {"type": "form_value", "field_name": "name", "value": "Jane Doe"},
        {"type": "rotate_page", "page": 2, "angle": 90},
        {"type": "set_metadata", "title": "Edited title"},
        {"type": "delete_page", "page": 3},
    ]
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["applied"] == len(ops), res["warnings"]
    assert res["data"]["failed"] == 0
    assert res["outputs"][0]["name"] == "sample-edited.pdf"
    out = open_out(client, res)
    assert out.page_count == 2
    p1, p2 = out[0], out[1]
    assert p2.rotation == 90
    assert "TOPSECRET" not in p2.get_text()
    text1 = p1.get_text()
    assert "BAKEDTEXT" in text1
    assert "slow red cat" in text1 and "quick brown fox" not in text1
    assert "lazy dog" in text1  # rest of the line survived the replace
    types = sorted(a.type[1] for a in p1.annots())
    assert types == ["FreeText", "Highlight", "Ink", "Line", "Square", "Text"]
    links = p1.get_links()
    assert {ln.get("uri") for ln in links if ln["kind"] == pymupdf.LINK_URI} == {"https://folio.example"}
    assert any(ln["kind"] == pymupdf.LINK_GOTO for ln in links)
    assert len(p1.get_images()) == 1
    assert out.metadata["title"] == "Edited title"
    names = {w.field_name: w.field_value for w in p1.widgets()}
    assert names["name"] == "Jane Doe"


def test_apply_image_replace_delete_and_annot_updates(client):
    doc = pymupdf.open("pdf", make_pdf(1))
    doc[0].insert_image(pymupdf.Rect(300, 300, 400, 400), stream=png_bytes("red"))
    a = doc[0].add_rect_annot(pymupdf.Rect(10, 10, 50, 50))
    a.update()
    b = doc[0].add_circle_annot(pymupdf.Rect(60, 10, 100, 50))
    b.update()
    data = doc.tobytes()
    doc = pymupdf.open("pdf", data)
    xref = doc[0].get_image_info(xrefs=True)[0]["xref"]
    annots = list(doc[0].annots())
    pdf = upload(client, data)
    img = upload(client, png_bytes("green", (80, 20)), "new.png", "image/png")
    ops = [
        {"type": "replace_image", "page": 1, "xref": xref, "image_file_id": img["file_id"]},
        {"type": "update_annot", "page": 1, "xref": annots[0].xref, "contents": "updated", "color": "#00ff00"},
        {"type": "delete_annot", "page": 1, "xref": annots[1].xref},
        {"type": "insert_blank_page", "after_page": 0},
        {"type": "erase", "page": 2, "rect": [60, 100, 400, 140]},
    ]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    out = open_out(client, res)
    assert out.page_count == 2
    page = out[1]  # original page is now second
    infos = page.get_image_info()
    assert infos and infos[0]["width"] == 80
    remaining = list(page.annots())
    assert len(remaining) == 1 and remaining[0].info["content"] == "updated"
    assert "lazy dog" not in page.get_text()  # erased
    assert "Hello Folio" in page.get_text()


def test_apply_unknown_op_and_strict(client):
    pdf = upload(client, make_pdf(1))
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": [{"type": "teleport", "page": 1}]})
    assert r.status_code == 422
    bad = [{"type": "delete_annot", "page": 1, "xref": 99999}]
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": bad})
    assert r.status_code == 200
    assert r.json()["data"]["failed"] == 1 and "op #1 (delete_annot)" in r.json()["warnings"][0]
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": bad, "strict": True})
    assert r.status_code == 422


def test_apply_stamp(client):
    pdf = upload(client, make_pdf(2))
    ops = [
        {
            "type": "stamp",
            "page": 1,
            "rect": [60, 200, 260, 270],
            "text": "Approved",
            "subtext": "27 NOV 2026 · Folio",
            "color": "#16a34a",
        },
        {"type": "stamp", "page": 2, "rect": [300, 400, 480, 460], "text": "paid", "rotate": -12, "opacity": 0.6},
    ]
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops, "strict": True})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["applied"] == 2
    out = open_out(client, r.json())
    hit = out[0].search_for("APPROVED")  # label is upper-cased
    assert hit and pymupdf.Rect(60, 200, 260, 270).contains(hit[0])
    assert out[0].search_for("27 NOV 2026")
    assert out[1].search_for("PAID")
    # Validation: empty label and out-of-range tilt are rejected.
    for bad in ({"text": ""}, {"text": "X", "rotate": 90}):
        op = {"type": "stamp", "page": 1, "rect": [10, 10, 100, 50], **bad}
        assert client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": [op]}).status_code == 422


def _page_labels(doc: pymupdf.Document) -> list[str]:
    return [p.get_text().split()[3] for p in doc]  # make_pdf writes "Hello Folio page N"


def test_apply_reorder_pages_moves_page_and_keeps_its_edits(client):
    pdf = upload(client, make_pdf(10))
    order = [1, 2, 3, 4, 5, 6, 8, 7, 9, 10]  # page 7 dragged to 8th place
    ops = [
        # Edits address original page numbers, whatever their position in the list.
        {"type": "text", "page": 7, "rect": [72, 300, 300, 330], "text": "NOTE ON SEVEN"},
        {"type": "reorder_pages", "order": order},
        {"type": "delete_page", "page": 2},
    ]
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops, "strict": True})
    assert r.status_code == 200, r.text
    out = open_out(client, r.json())
    assert _page_labels(out) == ["1", "3", "4", "5", "6", "8", "7", "9", "10"]
    assert out[6].search_for("NOTE ON SEVEN")  # the note travelled with page 7


def test_apply_reorder_pages_validation(client):
    pdf = upload(client, make_pdf(3))
    bad = {"type": "reorder_pages", "order": [1, 1, 3]}
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": [bad]})
    assert r.status_code == 200 and r.json()["data"]["failed"] == 1
    # Combined with an inserted page the order no longer lines up: skipped with a warning.
    ops = [{"type": "insert_blank_page", "page": 1, "after_page": 1}, {"type": "reorder_pages", "order": [3, 2, 1]}]
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops})
    assert any("page order not applied" in w for w in r.json()["warnings"])
    assert open_out(client, r.json()).page_count == 4


@pytest.mark.parametrize("page_rotation", [0, 90, 180, 270])
def test_stamp_lands_where_placed_on_rotated_pages(page_rotation):
    from app.tools.edit import draw_stamp, from_page_space

    doc = pymupdf.open()
    page = doc.new_page()
    page.set_rotation(page_rotation)
    target = pymupdf.Rect(100, 150, 300, 230)  # displayed space
    draw_stamp(page, target, "Received", "2026-11-27", tilt=0)
    hits = page.search_for("RECEIVED")
    assert hits
    shown = from_page_space(page, hits[0])
    assert target.contains(shown), (shown, target)


def test_apply_flatten(client):
    pdf = upload(client, make_pdf(1))
    ops = [{"type": "freetext", "page": 1, "rect": [72, 300, 300, 340], "text": "flat"}]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops, "flatten": True}).json()
    out = open_out(client, res)
    assert list(out[0].annots()) == []
    assert "flat" in out[0].get_text()


def test_coordinate_helper_rotated_page(client):
    from app.tools.edit import from_page_space, to_page_space

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.set_rotation(90)
    assert page.rect.width == 842  # displayed space is landscape
    # unit tests of the helper itself
    r = to_page_space(page, pymupdf.Rect(0, 0, 842, 595))
    assert r == pymupdf.Rect(0, 0, 595, 842)
    # 90 degrees clockwise: the unrotated top-left corner is displayed at the top-right,
    # and the displayed top-left corner is the unrotated bottom-left.
    pt = to_page_space(page, (842, 0))
    assert abs(pt.x) < 1e-6 and abs(pt.y) < 1e-6
    pt = to_page_space(page, (0, 0))
    assert abs(pt.x) < 1e-6 and abs(pt.y - 842) < 1e-6
    assert to_page_space(pymupdf.open().new_page(), (1, 2)) == pymupdf.Point(1, 2)

    pdf = upload(client, doc.tobytes())
    target = [500, 100, 800, 160]
    link_rect = [600, 400, 700, 450]
    ops = [
        {"type": "text", "page": 1, "rect": target, "text": "ROTATEDTEXT", "font_size": 14},
        {"type": "highlight", "page": 1, "rects": [target]},
        {"type": "link", "page": 1, "rect": link_rect, "uri": "https://rot.example"},
        {"type": "crop_page", "page": 1, "rect": [0, 0, 842, 400]},
    ]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    out = open_out(client, res)
    p = out[0]
    assert p.rotation == 90
    assert p.rect.width == 842 and p.rect.height == 400  # crop honoured in displayed space
    # search_for() reports unrotated coordinates; mapped to displayed space it must land in the target box
    hits = p.search_for("ROTATEDTEXT")
    assert hits and pymupdf.Rect(target).contains(from_page_space(p, hits[0])), hits
    hl = next(a for a in p.annots())
    assert from_page_space(p, hl.rect).intersects(pymupdf.Rect(target))
    # a link given in displayed space must come back in displayed space
    links = p.get_links()
    assert links and pymupdf.Rect(links[0]["from"]).intersects(pymupdf.Rect(link_rect)), links
    # and the rendered page (displayed space) really has ink inside the target box, reading horizontally
    pix = p.get_pixmap(alpha=False, clip=pymupdf.Rect(target))
    dark = [(i % pix.width, i // pix.width) for i, px in enumerate(pix.samples[::3]) if px < 128]
    assert dark, "no ink rendered inside the requested rect"
    xs, ys = {x for x, _ in dark}, {y for _, y in dark}
    assert max(xs) - min(xs) > 3 * (max(ys) - min(ys)), "text should run horizontally in displayed space"
    # the viewer-facing inspectors also report displayed-space boxes
    spans = client.get(f"/api/edit/text-spans/{res['outputs'][0]['file_id']}/1").json()
    span_box = pymupdf.Rect(spans["blocks"][0]["lines"][0]["spans"][0]["bbox"])
    assert pymupdf.Rect(target).contains(span_box), span_box
    annots = client.get(f"/api/edit/annotations/{res['outputs'][0]['file_id']}").json()
    assert pymupdf.Rect(annots[0]["rect"]).intersects(pymupdf.Rect(target))


# ---- form tools -------------------------------------------------------------------


def test_watermark_text_center_tile_and_image(client, uploaded):
    fid = uploaded["file_id"]
    r = client.post("/api/edit/watermark", json={"file_id": fid, "text": "CONFIDENTIAL", "opacity": 0.4})
    assert r.status_code == 200, r.text
    out = open_out(client, r.json())
    hits = out[0].search_for("CONFIDENTIAL")
    assert len(hits) >= 1
    r = client.post(
        "/api/edit/watermark", json={"file_ids": [fid], "text": "DRAFT", "position": "tile", "rotation": 30}
    )
    out = open_out(client, r.json())
    assert len(out[1].search_for("DRAFT")) > 4
    img = upload(client, png_bytes("red"), "wm.png", "image/png")
    r = client.post("/api/edit/watermark", json={"file_id": fid, "image_file_id": img["file_id"], "under": True})
    out = open_out(client, r.json())
    assert len(out[0].get_images()) == 1
    assert client.post("/api/edit/watermark", json={"file_id": fid}).status_code == 422


@pytest.mark.parametrize("page_rotation", [0, 90])
@pytest.mark.parametrize("position", ["center", "top", "tile"])
def test_text_watermark_is_drawn_with_base14_font(position, page_rotation):
    # Regression: insert_textbox silently drew nothing when Helvetica's line height overflowed the box.
    from app.tools.edit import WatermarkRequest, _text_watermark

    doc = pymupdf.open()
    page = doc.new_page()
    page.set_rotation(page_rotation)
    angle = 0 if position == "top" else 45  # a 45° stamp at the top edge runs partly off the page
    _text_watermark(page, WatermarkRequest(text="CONFIDENTIAL", position=position, rotation=angle, font="helv"))
    assert page.search_for("CONFIDENTIAL")


def test_page_numbers(client, uploaded):
    r = client.post(
        "/api/edit/page-numbers",
        json={"file_id": uploaded["file_id"], "format": "Page {n} of {total}", "position": "bottom-right"},
    )
    assert r.status_code == 200, r.text
    out = open_out(client, r.json())
    hit = out[1].search_for("Page 2 of 3")
    assert len(hit) == 1 and hit[0].y0 > 700 and hit[0].x1 > 400
    r = client.post("/api/edit/page-numbers", json={"file_id": uploaded["file_id"], "format": "{roman}", "start": 4})
    assert out and open_out(client, r.json())[0].search_for("iv")


def test_header_footer(client, uploaded):
    today = dt.date.today().isoformat()
    r = client.post(
        "/api/edit/header-footer",
        json={
            "file_id": uploaded["file_id"],
            "header_left": "Date: {date}",
            "header_right": "{filename}",
            "footer_center": "{n}/{total}",
            "footer_right": "{bates}",
            "bates_start": 100,
            "bates_prefix": "FOL",
        },
    )
    assert r.status_code == 200, r.text
    out = open_out(client, r.json())
    t = out[2].get_text()
    assert f"Date: {today}" in t and "sample.pdf" in t and "3/3" in t and "FOL000102" in t


def test_background(client, uploaded):
    r = client.post("/api/edit/background", json={"file_id": uploaded["file_id"], "color": "#ff0000"})
    assert r.status_code == 200, r.text
    out = open_out(client, r.json())
    pix = out[0].get_pixmap(matrix=pymupdf.Matrix(0.2, 0.2))
    assert pix.pixel(2, 2)[:3] == (255, 0, 0)
    assert "Hello Folio" in out[0].get_text()
    img = upload(client, png_bytes("blue", (20, 30)), "bg.png", "image/png")
    r = client.post("/api/edit/background", json={"file_id": uploaded["file_id"], "image_file_id": img["file_id"]})
    assert len(open_out(client, r.json())[0].get_images()) == 1


def test_metadata(client, uploaded):
    fid = uploaded["file_id"]
    r = client.post("/api/edit/metadata", json={"file_id": fid, "title": "T", "author": "A", "keywords": "k1, k2"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["metadata"]["title"] == "T"
    out_id = r.json()["outputs"][0]["file_id"]
    md = client.get(f"/api/edit/metadata/{out_id}").json()
    assert md["metadata"]["author"] == "A" and md["page_count"] == 3
    r = client.post("/api/edit/metadata", json={"file_id": out_id, "strip": True, "subject": "only"})
    meta = r.json()["data"]["metadata"]
    assert meta.get("title") in ("", None) and meta["subject"] == "only"


def test_bookmarks_set_and_auto(client, uploaded):
    fid = uploaded["file_id"]
    outline = "Intro|1\n  Background|2\n  Method|2\nResults|3"
    r = client.post("/api/edit/bookmarks", json={"file_id": fid, "outline": outline})
    assert r.status_code == 200, r.text
    out_id = r.json()["outputs"][0]["file_id"]
    toc = client.get(f"/api/edit/bookmarks/{out_id}").json()
    assert toc == [
        {"level": 1, "title": "Intro", "page": 1},
        {"level": 2, "title": "Background", "page": 2},
        {"level": 2, "title": "Method", "page": 2},
        {"level": 1, "title": "Results", "page": 3},
    ]
    # auto: the 18pt "Hello Folio page N" lines are headings relative to the 11pt body
    r = client.post("/api/edit/bookmarks", json={"file_id": fid, "auto": True})
    toc = r.json()["data"]["toc"]
    assert [t["title"] for t in toc] == ["Hello Folio page 1", "Hello Folio page 2", "Hello Folio page 3"]
    assert [t["page"] for t in toc] == [1, 2, 3]
    r = client.post("/api/edit/bookmarks", json={"file_id": fid, "outline": [{"level": 1, "title": "X", "page": 2}]})
    assert r.json()["data"]["toc"] == [{"level": 1, "title": "X", "page": 2}]


def test_crop_auto_and_margins(client, uploaded):
    fid = uploaded["file_id"]
    r = client.post("/api/edit/crop", json={"file_id": fid, "auto": True})
    assert r.status_code == 200, r.text
    out = open_out(client, r.json())
    p = out[0]
    assert p.rect.width < 595 and p.rect.height < 400
    assert p.cropbox.width < p.mediabox.width
    assert "Hello Folio" in p.get_text()
    r = client.post(
        "/api/edit/crop", json={"file_id": fid, "top": 10, "bottom": 20, "left": 30, "right": 40, "pages": "1"}
    )
    out = open_out(client, r.json())
    assert (out[0].rect.width, out[0].rect.height) == (525, 812)
    assert out[1].rect.width == 595


def test_resize_a4_letter_custom(client):
    doc = pymupdf.open()
    doc.new_page(width=400, height=400).insert_text((50, 50), "square")
    pdf = upload(client, doc.tobytes())
    r = client.post("/api/edit/resize", json={"file_id": pdf["file_id"], "size": "A4"})
    assert r.status_code == 200, r.text
    out = open_out(client, r.json())
    assert (round(out[0].rect.width), round(out[0].rect.height)) == (595, 842)
    assert "square" in out[0].get_text()
    r = client.post("/api/edit/resize", json={"file_id": pdf["file_id"], "size": "Letter", "landscape": True})
    out = open_out(client, r.json())
    assert (round(out[0].rect.width), round(out[0].rect.height)) == (792, 612)
    r = client.post("/api/edit/resize", json={"file_id": pdf["file_id"], "size": "custom", "width": 100, "height": 200})
    assert open_out(client, r.json())[0].rect.height == 200
    assert client.post("/api/edit/resize", json={"file_id": pdf["file_id"], "size": "custom"}).status_code == 422


def test_remove_and_flatten_annotations(client):
    doc = pymupdf.open("pdf", make_pdf(1))
    page = doc[0]
    page.add_highlight_annot(page.search_for("quick")[0]).update()
    page.add_rect_annot(pymupdf.Rect(10, 10, 50, 50)).update()
    pdf = upload(client, doc.tobytes())
    r = client.post("/api/edit/remove-annotations", json={"file_id": pdf["file_id"], "types": ["Square"]})
    assert r.json()["data"]["removed"] == 1
    assert [a.type[1] for a in open_out(client, r.json())[0].annots()] == ["Highlight"]
    r = client.post("/api/edit/flatten-annotations", json={"file_id": pdf["file_id"]})
    assert list(open_out(client, r.json())[0].annots()) == []


def test_form_value_checkbox(client):
    pdf = upload(client, form_pdf())
    ops = [{"type": "form_value", "field_name": "agree", "value": True}]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    out = open_out(client, res)
    vals = {w.field_name: w.field_value for w in out[0].widgets()}
    assert vals["agree"] == "Yes"


def test_apply_non_latin_text_uses_fallback_font(client, uploaded):
    ops = [
        {"type": "text", "page": 1, "rect": [72, 300, 500, 340], "text": "你好世界 Привет", "font_size": 16},
        {"type": "text", "page": 1, "rect": [72, 350, 500, 390], "text": "مرحبا بالعالم", "font_size": 16},
    ]
    res = client.post("/api/edit/apply", json={"file_id": uploaded["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    assert any("fallback font" in w for w in res["warnings"])
    out = open_out(client, res)
    assert out[0].search_for("你好世界") and "Привет" in out[0].get_text()


# ---- text styles, embedded fonts, blocks ------------------------------------------------


def _spans(page: pymupdf.Page) -> list[dict]:
    return [sp for b in page.get_text("dict")["blocks"] for ln in b.get("lines", []) for sp in ln["spans"]]


def test_styled_font_mapping():
    from app.tools.edit import font_style, styled_font

    assert styled_font("helv", bold=True) == "hebo"
    assert styled_font("helv", bold=True, italic=True) == "hebi"
    assert styled_font("tiro", italic=True) == "tiit"
    assert styled_font("tibo", bold=False) == "tiro"
    assert styled_font("cour", bold=True) == "cobo"
    assert styled_font("cobi", italic=False) == "cobo"
    assert styled_font("heit") == "heit"
    assert font_style("tibi") == ("tiro", True, True)


def test_apply_bold_italic_fonts_and_decorations(client, uploaded):
    doc = pymupdf.open("pdf", make_pdf(1))
    fox = list(doc[0].search_for("quick brown fox")[0])
    ops = [
        {"type": "replace_text", "page": 1, "rect": fox, "text": "BOLDSERIF", "font": "tiro", "bold": True},
        {"type": "text", "page": 1, "rect": [72, 300, 400, 330], "text": "BOLDITALIC", "font": "hebi", "font_size": 14},
        {"type": "text", "page": 1, "rect": [72, 340, 400, 370], "text": "MONOITALIC", "font": "cour", "italic": True},
        {
            "type": "text",
            "page": 1,
            "rect": [72, 400, 400, 430],
            "text": "UNDERLINED",
            "font_size": 14,
            "underline": True,
            "strike": True,
            "color": "#ff0000",
        },
        {
            "type": "freetext",
            "page": 1,
            "rect": [72, 500, 400, 540],
            "text": "Rich & bold\nsecond",
            "font": "helv",
            "bold": True,
            "underline": True,
        },
    ]
    res = client.post("/api/edit/apply", json={"file_id": uploaded["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    page = open_out(client, res)[0]
    fonts = {sp["text"].strip(): sp["font"] for sp in _spans(page)}
    assert fonts["BOLDSERIF"] == "Times-Bold"
    assert fonts["BOLDITALIC"] == "Helvetica-BoldOblique"
    assert fonts["MONOITALIC"] == "Courier-Oblique"
    # underline + strike-through strokes were drawn across the inserted line
    line = page.search_for("UNDERLINED")[0]
    strokes = [d for d in page.get_drawings() if d["rect"].x0 <= line.x0 + 1 and d["rect"].x1 >= line.x1 - 1]
    assert len(strokes) == 2
    ys = sorted(d["rect"].y0 for d in strokes)
    assert line.y0 < ys[0] < line.y1 - 2  # strike-through inside the glyphs
    assert ys[1] > ys[0] + 3  # underline below it
    ft = next(a for a in page.annots() if a.type[1] == "FreeText")
    obj = page.parent.xref_object(ft.xref)
    assert "font-weight:bold" in obj and "underline" in obj
    assert ft.info["content"] == "Rich & bold\nsecond"


def _embedded_font_pdf(subset: bool = False) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_font(fontname="DroidF", fontbuffer=pymupdf.Font("cjk").buffer)
    page.insert_text((72, 100), "Embedded typeface sample", fontname="DroidF", fontsize=14)
    if subset:
        doc.subset_fonts()
    return doc.tobytes(garbage=3, deflate=True)


def test_text_spans_report_embedded_font_and_replace_reuses_it(client):
    pdf = upload(client, _embedded_font_pdf())
    fid = pdf["file_id"]
    spans = client.get(f"/api/edit/text-spans/{fid}/1").json()
    span = spans["blocks"][0]["lines"][0]["spans"][0]
    assert span["embedded"] is True and span["font_xref"] > 0
    original_font = span["font"]
    assert original_font != "Helvetica"
    ops = [
        {
            "type": "replace_text",
            "page": 1,
            "rect": span["bbox"],
            "text": "Replaced with the same face",
            "font_xref": span["font_xref"],
            "font_size": span["size"],
        }
    ]
    res = client.post("/api/edit/apply", json={"file_id": fid, "ops": ops}).json()
    assert res["data"]["failed"] == 0 and not res["warnings"], res["warnings"]
    page = open_out(client, res)[0]
    new = [sp for sp in _spans(page) if "Replaced" in sp["text"]]
    assert new and new[0]["font"] == original_font


def test_subset_font_without_cmap_is_reused_for_shown_characters(client):
    data = _embedded_font_pdf(subset=True)
    doc = pymupdf.open("pdf", data)
    xref = doc[0].get_fonts()[0][0]
    # the subset program has no Unicode cmap: a plain glyph lookup finds nothing
    assert not pymupdf.Font(fontbuffer=doc.extract_font(xref)[3]).has_glyph(ord("E"))
    pdf = upload(client, data)
    fid = pdf["file_id"]
    span = client.get(f"/api/edit/text-spans/{fid}/1").json()["blocks"][0]["lines"][0]["spans"][0]
    # every character below is already shown in the subset ("Embedded typeface sample")
    op = {"type": "replace_text", "page": 1, "rect": span["bbox"], "text": "Embedded space taped"}
    ops = [{**op, "font_xref": span["font_xref"]}]
    res = client.post("/api/edit/apply", json={"file_id": fid, "ops": ops}).json()
    assert res["data"]["failed"] == 0 and not res["warnings"], res["warnings"]
    page = open_out(client, res)[0]
    assert "Embedded space taped" in page.get_text()
    new = [sp for sp in _spans(page) if "taped" in sp["text"]]
    strip = lambda n: n.split("+", 1)[-1]  # noqa: E731
    # MuPDF may truncate long font names: compare the shared prefix
    got, want = strip(new[0]["font"]) if new else "", strip(span["font"])
    assert got and (got.startswith(want) or want.startswith(got)), (got, want)
    assert new[0]["font"] != "Helvetica"


def test_replace_text_falls_back_when_embedded_font_lacks_glyphs(client):
    pdf = upload(client, _embedded_font_pdf(subset=True))
    fid = pdf["file_id"]
    span = client.get(f"/api/edit/text-spans/{fid}/1").json()["blocks"][0]["lines"][0]["spans"][0]
    assert span["font_xref"]
    # only the letters of "type" are in the subset ("Embedded typeface sample")
    op = {"type": "replace_text", "page": 1, "rect": span["bbox"], "text": "type Quiz!"}
    ops = [{**op, "font_xref": span["font_xref"]}]
    res = client.post("/api/edit/apply", json={"file_id": fid, "ops": ops}).json()
    assert res["data"]["failed"] == 0
    warn = next(w for w in res["warnings"] if "lacks glyphs" in w)
    assert warn.endswith("'!Qiuz'; used a standard font instead"), warn
    page = open_out(client, res)[0]
    assert [sp["font"] for sp in _spans(page) if "Quiz" in sp["text"]] == ["Helvetica"]


def test_replace_text_multiline_block_with_alignment(client):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_textbox(pymupdf.Rect(72, 100, 372, 160), "First old line\nSecond old line", fontsize=12)
    pdf = upload(client, doc.tobytes())
    spans = client.get(f"/api/edit/text-spans/{pdf['file_id']}/1").json()
    block = spans["blocks"][0]
    assert len(block["lines"]) == 2
    rect = [72, block["bbox"][1], 372, block["bbox"][3]]
    ops = [
        {
            "type": "replace_text",
            "page": 1,
            "rect": rect,
            "text": "Alpha line\nBeta line\nGamma",
            "font_size": 12,
            "align": "center",
            "line_height": 1.15,
        }
    ]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    out = open_out(client, res)[0]
    assert "old line" not in out.get_text()
    lines = [ln for b in out.get_text("dict")["blocks"] for ln in b["lines"]]
    got = ["".join(sp["text"] for sp in ln["spans"]).strip() for ln in lines]
    assert got == ["Alpha line", "Beta line", "Gamma"]
    # centred in the box, stacked top to bottom
    mids = [(ln["bbox"][0] + ln["bbox"][2]) / 2 for ln in lines]
    assert all(abs(m - 223) < 4 for m in mids), mids
    assert lines[0]["bbox"][1] < lines[1]["bbox"][1] < lines[2]["bbox"][1]


# ---- edit_image ---------------------------------------------------------------------------


def _rgba_png(size=(60, 20)) -> bytes:
    from PIL import Image

    img = Image.new("RGBA", size, (0, 0, 255, 255))
    img.paste((255, 0, 0, 128), (0, 0, size[0] // 2, size[1]))  # left half: semi-transparent red
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _rgb_png_red_left() -> bytes:
    from PIL import Image

    img = Image.new("RGB", (40, 20), (0, 0, 255))
    img.paste((255, 0, 0), (0, 0, 20, 20))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _image_pdf(png: bytes, rect=(100, 100, 400, 200), rotation: int = 0) -> tuple[bytes, int]:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    xref = page.insert_image(pymupdf.Rect(*rect), stream=png)
    page.set_rotation(rotation)
    return doc.tobytes(), xref


def _only_image(page: pymupdf.Page):
    """(xref, smask, width, height) of the one image the page actually shows (1x1 placeholders aside)."""
    shown = [i for i in page.get_image_info(xrefs=True) if i["width"] > 1]
    assert len(shown) == 1, shown
    xref = shown[0]["xref"]
    smask = next(it[1] for it in page.get_images(full=True) if it[0] == xref)
    return xref, smask, shown[0]["width"], shown[0]["height"]


def test_edit_image_crop_and_rotate_keeps_smask(client):
    data, xref = _image_pdf(_rgba_png())
    pdf = upload(client, data)
    op = {"type": "edit_image", "page": 1, "xref": xref, "crop": [0, 0, 0.5, 1], "rotate": 90}
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": [op]}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    out = open_out(client, res)
    page = out[0]
    item = _only_image(page)
    new_xref, smask, w, h = item[0], item[1], item[2], item[3]
    assert (w, h) == (20, 30)  # 30x20 crop, turned a quarter
    assert smask > 0  # transparency survived
    alpha = pymupdf.Pixmap(out, smask)
    assert 120 <= alpha.pixel(0, 0)[0] <= 136  # the semi-transparent half was kept
    # footprint: the left half of the box (100..250 x 100..200), turned about its centre
    bbox = page.get_image_rects(new_xref)[0]
    assert abs(bbox.width - 100) < 1 and abs(bbox.height - 150) < 1
    assert abs((bbox.x0 + bbox.x1) / 2 - 175) < 1 and abs((bbox.y0 + bbox.y1) / 2 - 150) < 1


def test_edit_image_flip_and_grayscale_in_place(client):
    data, xref = _image_pdf(_rgb_png_red_left())
    pdf = upload(client, data)
    ops = [{"type": "edit_image", "page": 1, "xref": xref, "flip_h": True}]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    out = open_out(client, res)
    pix = pymupdf.Pixmap(out, _only_image(out[0])[0])
    assert (pix.width, pix.height) == (40, 20)
    assert pix.pixel(0, 0)[:3] == (0, 0, 255) and pix.pixel(39, 0)[:3] == (255, 0, 0)

    ops = [{"type": "edit_image", "page": 1, "xref": xref, "flip_v": True, "grayscale": 1, "rotate": 180}]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    out = open_out(client, res)
    pix = pymupdf.Pixmap(out, _only_image(out[0])[0])
    px = pix.pixel(0, 0)
    assert len(set(px[:3])) == 1 if pix.n >= 3 else True  # grey now


def test_edit_image_on_rotated_page_uses_displayed_orientation(client):
    from PIL import Image

    data, xref = _image_pdf(_rgb_png_red_left(), rotation=90)
    pdf = upload(client, data)
    fid = pdf["file_id"]
    # the viewer endpoint serves the image as it is displayed: quarter-turned, red on top
    r = client.get(f"/api/edit/image/{fid}/1/{xref}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    shown = Image.open(io.BytesIO(r.content)).convert("RGB")
    assert shown.size == (20, 40)
    assert shown.getpixel((10, 2)) == (255, 0, 0) and shown.getpixel((10, 37)) == (0, 0, 255)
    orig = client.get(f"/api/edit/image/{fid}/1/{xref}?original=true")
    assert orig.status_code == 200 and "attachment" in orig.headers["content-disposition"]
    assert client.get(f"/api/edit/image/{fid}/1/99999").status_code == 404
    # crop the displayed top half -> only red remains
    op = {"type": "edit_image", "page": 1, "xref": xref, "crop": [0, 0, 1, 0.5]}
    res = client.post("/api/edit/apply", json={"file_id": fid, "ops": [op]}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    out = open_out(client, res)
    pix = pymupdf.Pixmap(out, _only_image(out[0])[0])
    colors = {pix.pixel(x, y)[:3] for x in range(pix.width) for y in range(pix.height)}
    assert colors == {(255, 0, 0)}


def test_edit_image_validation(client):
    data, xref = _image_pdf(_rgba_png())
    pdf = upload(client, data)
    bad = {"type": "edit_image", "page": 1, "xref": xref, "crop": [0.5, 0, 0.2, 1]}
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": [bad]})
    assert r.status_code == 422
    missing = {"type": "edit_image", "page": 1, "xref": 99999, "rotate": 90}
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": [missing]}).json()
    assert res["data"]["failed"] == 1 and "not shown on page" in res["warnings"][0]


def _shared_image_pdf() -> tuple[bytes, int]:
    """One image xref shown twice on page 1 and once on page 2."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    xref = page.insert_image(pymupdf.Rect(100, 100, 400, 200), stream=_rgb_png_red_left())
    page.insert_image(pymupdf.Rect(100, 400, 400, 500), xref=xref)
    doc.new_page(width=595, height=842).insert_image(pymupdf.Rect(50, 50, 350, 150), xref=xref)
    return doc.tobytes(), xref


def _shown(page: pymupdf.Page) -> list[tuple[int, int, int, tuple[float, ...]]]:
    """(xref, width, height, bbox) of every visible image placement, top to bottom."""
    out = [
        (i["xref"], i["width"], i["height"], tuple(round(v) for v in i["bbox"]))
        for i in page.get_image_info(xrefs=True)
        if i["width"] > 1
    ]
    return sorted(out, key=lambda t: t[3][1])


def test_edit_image_crop_only_changes_the_selected_placement(client):
    data, xref = _shared_image_pdf()
    pdf = upload(client, data)
    op = {"type": "edit_image", "page": 1, "xref": xref, "crop": [0, 0, 0.5, 1], "bbox": [100, 400, 400, 500]}
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": [op]}).json()
    assert res["data"]["failed"] == 0 and not res["warnings"], res["warnings"]
    out = open_out(client, res)
    top, bottom = _shown(out[0])
    assert top[1:] == (40, 20, (150, 100, 350, 200))  # the other copy is untouched
    assert bottom[0] != top[0] and bottom[1:] == (20, 20, (150, 400, 250, 500))
    (second,) = _shown(out[1])  # and so is the one on page 2, still the same image object
    assert second == (top[0], 40, 20, (100, 50, 300, 150))


def test_edit_image_flip_of_shared_image_keeps_other_copies(client):
    data, xref = _shared_image_pdf()
    pdf = upload(client, data)
    op = {"type": "edit_image", "page": 1, "xref": xref, "flip_h": True, "bbox": [100, 100, 400, 200]}
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": [op]}).json()
    assert res["data"]["failed"] == 0 and not res["warnings"], res["warnings"]
    out = open_out(client, res)
    top, bottom = _shown(out[0])
    assert top[0] != bottom[0] and top[3] == (150, 100, 350, 200)
    assert _shown(out[1])[0][0] == bottom[0]
    flipped = pymupdf.Pixmap(out, top[0])
    assert flipped.pixel(0, 0)[:3] == (0, 0, 255) and flipped.pixel(39, 0)[:3] == (255, 0, 0)
    original = pymupdf.Pixmap(out, bottom[0])
    assert original.pixel(0, 0)[:3] == (255, 0, 0)


def test_original_image_download_checks_the_page(client):
    data, xref = _image_pdf(_rgba_png())
    doc = pymupdf.open("pdf", data)
    doc.new_page()
    pdf = upload(client, doc.tobytes())
    fid = pdf["file_id"]
    assert client.get(f"/api/edit/image/{fid}/1/{xref}?original=true").status_code == 200
    assert client.get(f"/api/edit/image/{fid}/2/{xref}?original=true").status_code == 404


@pytest.mark.parametrize("rotation", [90, 270])
def test_replace_text_keeps_direction_of_vertical_text_on_rotated_page(client, rotation):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((100, 120), "Original text", fontsize=12)  # runs up/down the displayed page
    page.set_rotation(rotation)
    pdf = upload(client, doc.tobytes())
    fid = pdf["file_id"]
    span = client.get(f"/api/edit/text-spans/{fid}/1").json()["blocks"][0]["lines"][0]["spans"][0]
    ops = [{"type": "replace_text", "page": 1, "rect": span["bbox"], "text": "Rotated new"}]
    res = client.post("/api/edit/apply", json={"file_id": fid, "ops": ops}).json()
    assert res["data"]["failed"] == 0 and not res["warnings"], res["warnings"]
    out = open_out(client, res)[0]
    lines = [ln for b in out.get_text("dict")["blocks"] for ln in b["lines"]]
    assert [sp["text"] for ln in lines for sp in ln["spans"]] == ["Rotated new"]
    assert tuple(round(v) for v in lines[0]["dir"]) == (1, 0)  # same direction as the original line


def test_replace_text_block_grows_into_box_without_shrinking(client):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_textbox(pymupdf.Rect(72, 100, 300, 160), "1. First\n2. Second\n3. Third", fontsize=12)
    page.insert_text((400, 200), "Neighbour", fontsize=12)  # inside the grown box's band, outside its rect
    pdf = upload(client, doc.tobytes())
    block = client.get(f"/api/edit/text-spans/{pdf['file_id']}/1").json()["blocks"][0]
    rect = block["bbox"]
    ops = [
        {
            "type": "replace_text",
            "page": 1,
            "rect": rect,
            "box": [rect[0], rect[1], rect[0] + 200, rect[1] + 4 * 12 * 1.2 + 4],
            "text": "1. First\n2. Second\n3. Third\n4. Fourth added line",
            "font_size": 12,
            "line_height": 1.2,
        }
    ]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0 and not res["warnings"], res["warnings"]
    out = open_out(client, res)[0]
    lines = [ln for b in out.get_text("dict")["blocks"] for ln in b["lines"]]
    texts = ["".join(sp["text"] for sp in ln["spans"]) for ln in lines]
    assert "4. Fourth added line" in texts  # not wrapped
    sizes = {round(sp["size"]) for ln in lines for sp in ln["spans"] if sp["text"].strip()}
    assert sizes == {12}  # nothing was shrunk
    assert "Neighbour" in out.get_text()  # only the original rect was erased


def test_edit_image_resize_moves_the_image_into_rect(client):
    data, xref = _image_pdf(_rgba_png())
    pdf = upload(client, data)
    op = {"type": "edit_image", "page": 1, "xref": xref, "rect": [100, 100, 250, 150], "grayscale": 1}
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": [op]}).json()
    assert res["data"]["failed"] == 0 and not res["warnings"], res["warnings"]
    out = open_out(client, res)
    new_xref, smask, w, h = _only_image(out[0])
    assert (w, h) == (60, 20) and smask > 0  # same pixels (and transparency), smaller footprint
    bbox = out[0].get_image_rects(new_xref)[0]
    assert [round(v) for v in bbox] == [100, 100, 250, 150]


# ---- measurements + vector drawings ------------------------------------------------------------


def test_measure_op_writes_measure_dictionary(client):
    pdf = upload(client, make_pdf(1))
    scale = {"doc_value": 1, "doc_unit": "in", "real_value": 10, "real_unit": "ft", "precision": 1}
    ops = [
        {"type": "measure", "page": 1, "kind": "distance", "points": [[72, 200], [216, 200]], "scale": scale},
        {"type": "measure", "page": 1, "kind": "perimeter", "points": [[72, 300], [144, 300], [144, 372]],
         "scale": scale},
        {"type": "measure", "page": 1, "kind": "area", "points": [[300, 300], [372, 300], [372, 372], [300, 372]],
         "scale": scale, "fill": "#fde68a", "author": "Ada"},
    ]
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["applied"] == 3, res["warnings"]
    out = open_out(client, res)
    annots = {a.type[1]: a for a in out[0].annots()}
    assert set(annots) == {"Line", "PolyLine", "Polygon"}
    line, poly, area = annots["Line"], annots["PolyLine"], annots["Polygon"]
    # 144 pt = 2 in = 20 ft; perimeter 2 in = 20 ft; area 1 sq in = 100 sq ft
    assert line.info["content"] == "20.0 ft"
    assert poly.info["content"] == "20.0 ft"
    assert area.info["content"] == "100.0 sq ft" and area.info["title"] == "Ada"
    assert area.info["subject"] == "Area Measurement"
    for a, intent in ((line, "LineDimension"), (poly, "PolyLineDimension"), (area, "PolygonDimension")):
        assert out.xref_get_key(a.xref, "IT") == ("name", "/" + intent)
        assert out.xref_get_key(a.xref, "Measure/Subtype") == ("name", "/RL")
        assert out.xref_get_key(a.xref, "Measure/R")[1] == "1 in = 10 ft"
        x_fmt = out.xref_get_key(a.xref, "Measure/X")[1]
        assert "/U(ft)" in x_fmt.replace(" ", "") and "/C.138888" in x_fmt.replace(" ", "")
    assert "/U(sq ft)" in out.xref_get_key(area.xref, "Measure/A")[1].replace("/U (", "/U(")
    assert out.xref_get_key(line.xref, "Cap") == ("bool", "true")


def test_measure_op_is_a_free_annotation_op(client):
    """Measurement comments are gated like the other markup ops, and the client sees the tier."""
    from app import plans

    assert plans.op_tier("measure") == "free"
    assert plans.op_tier("measure") == plans.op_tier("polygon")
    data = client.get("/api/plans").json()
    assert data["op_tiers"]["measure"] == "free"


def test_measure_op_validation(client):
    pdf = upload(client, make_pdf(1))
    bad = [{"type": "measure", "page": 1, "kind": "area", "points": [[0, 0], [10, 10]]}]
    r = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": bad})
    assert r.status_code == 422
    bad = [{"type": "measure", "page": 1, "kind": "distance", "points": [[0, 0], [10, 10], [20, 0]]}]
    assert client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": bad}).status_code == 422


def test_page_drawings_returns_segments_in_displayed_space(client):
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    page.draw_line((50, 50), (150, 50))
    page.draw_rect(pymupdf.Rect(200, 100, 300, 200))
    page.draw_bezier((10, 250), (40, 200), (80, 200), (110, 250))
    page.set_rotation(90)
    pdf = upload(client, doc.tobytes())
    r = client.get(f"/api/edit/drawings/{pdf['file_id']}/1")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["width"] == 300 and data["height"] == 400 and data["truncated"] is False
    segs = data["segments"]
    # 1 line + 4 rect edges + 4 curve chords
    assert len(segs) == 9
    # rotated 90 degrees: unrotated (x, y) -> displayed (300 - y, x)
    assert [250.0, 50.0, 250.0, 150.0] in segs or [250.0, 150.0, 250.0, 50.0] in segs
    assert client.get(f"/api/edit/drawings/{pdf['file_id']}/5").status_code == 404


# ---- form designer: update_field / delete_field / field-details ---------------------------------


def _designer_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    for name, kind, rect in (
        ("name", pymupdf.PDF_WIDGET_TYPE_TEXT, (72, 72, 300, 100)),
        ("agree", pymupdf.PDF_WIDGET_TYPE_CHECKBOX, (72, 120, 92, 140)),
        ("color", pymupdf.PDF_WIDGET_TYPE_COMBOBOX, (72, 160, 220, 180)),
    ):
        w = pymupdf.Widget()
        w.field_name = name
        w.field_type = kind
        w.rect = pymupdf.Rect(rect)
        if kind == pymupdf.PDF_WIDGET_TYPE_COMBOBOX:
            w.choice_values = ["Red", "Blue"]
        page.add_widget(w)
    w = pymupdf.Widget()
    w.field_name = "total"
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.rect = pymupdf.Rect(72, 200, 200, 220)
    a = page.add_widget(w)
    doc.xref_set_key(
        a.xref,
        "AA",
        r'<< /F << /S /JavaScript /JS (AFNumber_Format\(2, 0, 0, 0, "$", true\);) >> '
        r'/C << /S /JavaScript /JS (AFSimple_Calculate\("SUM", new Array\("a", "b"\)\);) >> '
        r"/V << /S /JavaScript /JS (AFRange_Validate\(true, 0, true, 100\);) >> >>",
    )
    return doc.tobytes()


def test_field_details_reports_designer_properties(client):
    pdf = upload(client, _designer_pdf())
    r = client.get(f"/api/edit/field-details/{pdf['file_id']}")
    assert r.status_code == 200, r.text
    data = r.json()
    by = {f["name"]: f for f in data["fields"]}
    assert set(by) == {"name", "agree", "color", "total"}
    assert by["name"]["type"] == "text" and by["name"]["widget"] == 0 and by["name"]["tab_index"] == 0
    assert by["agree"]["export_value"] and by["agree"]["type"] == "checkbox"
    assert [o["label"] for o in by["color"]["options"]] == ["Red", "Blue"]
    fmt = by["total"]["format"]
    assert fmt["kind"] == "number" and fmt["decimals"] == 2 and fmt["currency_symbol"] == "$"
    assert by["total"]["calculate"]["op"] == "sum" and by["total"]["calculate"]["fields"] == ["a", "b"]
    val = by["total"]["validate"]
    assert val["kind"] == "range" and val["min"] == 0.0 and val["max"] == 100.0
    assert data["tabs"]["1"] is None


def test_update_field_moves_restyles_and_renames(client):
    pdf = upload(client, _designer_pdf())
    ops = [
        {"type": "update_field", "page": 1, "field_name": "name", "rect": [100, 300, 320, 330], "tooltip": "Your name",
         "required": True, "align": "center", "font": "cour", "font_size": 14, "fill_color": "#ffff00",
         "visibility": "noprint", "name": "full_name"},
        {"type": "update_field", "field_name": "color", "options": [["r", "Red"], ["g", "Green"]]},
        {"type": "form_value", "field_name": "name", "value": "Ada"},
    ]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    fid = res["outputs"][0]["file_id"]
    by = {f["name"]: f for f in client.get(f"/api/edit/field-details/{fid}").json()["fields"]}
    f = by["full_name"]
    assert "name" not in by
    assert [round(v) for v in f["rect"]] == [100, 300, 320, 330]
    assert f["tooltip"] == "Your name" and f["required"] is True and f["align"] == "center"
    assert f["font"] == "cour" and f["font_size"] == 14 and f["fill_color"] == "#ffff00"
    assert f["visibility"] == "noprint" and f["value"] == "Ada"
    assert by["color"]["options"] == [{"value": "r", "label": "Red"}, {"value": "g", "label": "Green"}]


def test_update_field_validation_and_delete(client):
    pdf = upload(client, _designer_pdf())
    bad = [{"type": "update_field", "field_name": "agree", "options": ["x"]}]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": bad}).json()
    assert res["data"]["failed"] == 1 and "options apply" in res["warnings"][0]
    clash = [{"type": "update_field", "field_name": "agree", "name": "color"}]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": clash}).json()
    assert any("already exists" in w for w in res["warnings"])
    ops = [
        {"type": "delete_field", "page": 1, "field_name": "agree"},
        {"type": "update_field", "field_name": "color", "readonly": True},
    ]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    out = open_out(client, res)
    names = {w.field_name: w for w in out[0].widgets()}
    assert "agree" not in names and names["color"].field_flags & 1
    missing = [{"type": "update_field", "field_name": "nope", "required": True}]
    res = client.post("/api/edit/apply", json={"file_id": pdf["file_id"], "ops": missing, "strict": True})
    assert res.status_code == 422


def test_update_field_button_action(client):
    pdf = upload(client, _designer_pdf())
    added = client.post(
        "/api/forms-pro/add-fields",
        json={"file_id": pdf["file_id"], "fields": [{"type": "button", "name": "go", "rect": [72, 400, 160, 420]}]},
    )
    assert added.status_code == 200, added.text
    fid = added.json()["outputs"][0]["file_id"]
    ops = [{"type": "update_field", "field_name": "go", "caption": "Visit", "action": {"type": "uri", "url": "https://example.com"}}]
    res = client.post("/api/edit/apply", json={"file_id": fid, "ops": ops}).json()
    assert res["data"]["failed"] == 0, res["warnings"]
    by = {f["name"]: f for f in client.get(f"/api/edit/field-details/{res['outputs'][0]['file_id']}").json()["fields"]}
    assert by["go"]["type"] == "button" and by["go"]["caption"] == "Visit"
    assert by["go"]["action"] == {"type": "uri", "url": "https://example.com"}
    bad = [{"type": "update_field", "field_name": "name", "action": {"type": "reset"}}]
    res = client.post("/api/edit/apply", json={"file_id": fid, "ops": bad}).json()
    assert res["data"]["failed"] == 1


def test_designer_ops_share_the_create_form_tier(client):
    from app import plans

    assert plans.op_tier("update_field") == plans.tool_tier("create-form")
    assert plans.op_tier("delete_field") == plans.tool_tier("create-form")


def test_field_details_recovers_simplified_notation():
    """A forms-pro simplified-notation calculation is reported back as its expression."""
    from app.tools.edit import parse_calculation
    from app.tools.forms_advanced import sfn_to_js

    for expr in ("(Price * Qty) - Discount", "max(a, b) / 2", '"Unit price" * 1.5e2'):
        got = parse_calculation(sfn_to_js(expr, set()))
        assert got["kind"] == "sfn" and got["expression"] == expr
        # and it round-trips to the same script
        assert sfn_to_js(got["expression"], set()) == got["script"]
    # anything else stays a custom script
    assert parse_calculation("event.value = foo();")["kind"] == "custom"
    mixed = 'event.value = (+this.getField("a").value || 0) + alert(1);'
    assert parse_calculation(mixed)["kind"] == "custom"
