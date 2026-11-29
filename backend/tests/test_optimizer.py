from __future__ import annotations

import io
import random

import pikepdf
import pymupdf
import pytest
from PIL import Image, ImageDraw

from .conftest import download, make_pdf, upload, wait_job

OPT = "/api/optimizer/optimize"
AUDIT = "/api/optimizer/audit"


# ---- fixtures -----------------------------------------------------------------------------------


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _noisy(size: int = 1200, mode: str = "RGB") -> Image.Image:
    rnd = random.Random(7)
    img = Image.new("RGB", (size, size))
    img.putdata([(rnd.randrange(256), rnd.randrange(80), rnd.randrange(256)) for _ in range(size * size)])
    return img.convert(mode) if mode != "RGB" else img


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _rich_pdf() -> bytes:
    """Two pages: a big RGB image, a highlight + note, a link, bookmarks and metadata (info + XMP)."""
    doc = _open(make_pdf(2, "Optimizer doc"))
    page = doc[0]
    page.insert_image(pymupdf.Rect(72, 200, 372, 500), stream=_png(_noisy()))  # 1200 px / 300 pt = 288 ppi
    page.add_highlight_annot(pymupdf.Rect(70, 55, 250, 80))
    page.add_text_annot((400, 100), "A sticky note")
    page.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(72, 600, 200, 620), "page": 1})
    doc.set_toc([[1, "Chapter one", 1], [1, "Chapter two", 2]])
    doc.set_metadata({"title": "Secret title", "author": "Someone"})
    doc.set_xml_metadata('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/'
                         '22-rdf-syntax-ns#"/></x:xmpmeta>')
    return doc.tobytes()


def _run(client, body: dict) -> dict:
    r = client.post(OPT, json=body)
    assert r.status_code == 200, r.text
    j = wait_job(client, r.json())
    assert j["state"] == "done", j
    return j["result"]


def _texts(doc: pymupdf.Document) -> list[str]:
    return [p.get_text() for p in doc]


def _image_xrefs(doc: pymupdf.Document) -> list[int]:
    return sorted({img[0] for p in doc for img in p.get_images(full=True)})


def _action(res: dict, name: str) -> dict:
    rows = [a for a in res["data"]["actions"] if a["action"] == name]
    assert rows, (name, res["data"]["actions"])
    return rows[0]


# ---- audit --------------------------------------------------------------------------------------


def test_audit_reports_categories(client):
    data = _rich_pdf()
    f = upload(client, data, "rich.pdf")
    r = client.post(AUDIT, json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["total_bytes"] == len(data)
    cats = {c["key"]: c for c in d["categories"]}
    for key in ("images", "fonts", "content", "annotations", "links", "navigation", "metadata", "overhead"):
        assert key in cats
    assert cats["images"]["bytes"] > 0 and cats["images"]["count"] >= 1
    assert cats["images"]["bytes"] > cats["content"]["bytes"]
    assert cats["annotations"]["count"] >= 2
    assert cats["links"]["count"] >= 1
    assert cats["navigation"]["bytes"] > 0
    assert cats["metadata"]["bytes"] > 0
    assert sum(c["bytes"] for c in d["categories"]) == len(data)
    assert 99.0 <= sum(c["percent"] for c in d["categories"]) <= 101.0
    assert d["images"] and d["images"][0]["count"] >= 1 and d["images"][0]["filter"]
    assert d["fonts"] and {"name", "embedded", "subset", "bytes"} <= set(d["fonts"][0])
    largest = d["largest_objects"]
    assert 0 < len(largest) <= 20
    assert largest[0]["bytes"] >= largest[-1]["bytes"]
    assert largest[0]["type"].startswith("Image") and largest[0]["page"] == 1
    assert d["page_count"] == 2


def test_audit_errors(client):
    assert client.post(AUDIT, json={}).status_code == 400
    assert client.post(AUDIT, json={"file_id": "0" * 32}).status_code == 404
    txt = upload(client, b"hello", "note.txt", "text/plain")
    assert client.post(AUDIT, json={"file_id": txt["file_id"]}).status_code == 400
    doc = _open(make_pdf(1))
    locked = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    lf = upload(client, locked, "locked.pdf")
    assert client.post(AUDIT, json={"file_id": lf["file_id"]}).status_code == 401
    ok = client.post(AUDIT, json={"file_id": lf["file_id"], "password": "pw"})
    assert ok.status_code == 200 and ok.json()["data"]["page_count"] == 1


# ---- presets ------------------------------------------------------------------------------------


def test_presets(client):
    r = client.get("/api/optimizer/presets")
    assert r.status_code == 200
    d = r.json()
    ids = [p["id"] for p in d["presets"]]
    assert ids == ["standard", "mobile", "print", "archive", "minimum"]
    by = {p["id"]: p for p in d["presets"]}
    assert by["archive"]["settings"]["images"]["color_dpi"] is None
    assert by["archive"]["settings"]["discard_objects"]["structure_tags"] is False
    assert by["minimum"]["settings"]["images"]["color_dpi"] < by["standard"]["settings"]["images"]["color_dpi"]
    assert d["default"] == "standard"


# ---- optimize: core ------------------------------------------------------------------------------


def test_optimize_downsamples_and_preserves(client):
    data = _rich_pdf()
    f = upload(client, data, "rich.pdf")
    res = _run(client, {"file_id": f["file_id"], "preset": "standard"})
    out = res["outputs"][0]
    assert out["name"] == "rich-optimized.pdf"
    assert out["size"] < len(data) * 0.6
    d = res["data"]
    assert d["original_size"] == len(data) and d["optimized_size"] == out["size"]
    assert d["images_downsampled"] == 1
    cats = {c["name"]: c for c in d["categories"]}
    assert cats["Images"]["after"] < cats["Images"]["before"]
    src, opt = _open(data), _open(download(client, out))
    assert opt.page_count == 2
    assert _texts(opt) == _texts(src)
    assert len(_image_xrefs(opt)) == len(_image_xrefs(src)) == 1
    info = opt[0].get_image_info()[0]
    assert info["width"] < 1200 and info["width"] >= 600 * 0.9  # ~150 ppi over 300 pt
    assert opt.get_toc() == src.get_toc()
    assert len(list(opt[0].annots())) == 2 and len(opt[0].get_links()) == 1
    assert opt.metadata["title"] == "Secret title"


def test_optimize_discard_comments_metadata_and_version(client):
    f = upload(client, _rich_pdf(), "rich.pdf")
    res = _run(
        client,
        {"file_id": f["file_id"], "discard_comments": True, "remove_metadata": True, "pdf_version": "1.4"},
    )
    raw = download(client, res["outputs"][0])
    assert raw.startswith(b"%PDF-1.4")
    opt = _open(raw)
    assert not list(opt[0].annots())
    assert len(opt[0].get_links()) == 1  # links are not comments
    assert not opt.metadata.get("title") and not opt.metadata.get("author")
    assert not opt.get_xml_metadata()
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        assert "/Metadata" not in pdf.Root and "/Info" not in pdf.trailer
        assert not any(isinstance(o, pikepdf.Stream) and o.get("/Type") == "/ObjStm" for o in pdf.objects)
    assert _action(res, "Discard comments")["status"] == "ok"
    assert any("Object streams" in w for w in res["warnings"])
    assert res["data"]["pdf_version"] == "1.4"


def test_optimize_version_2_and_linearize(client):
    f = upload(client, make_pdf(3), "plain.pdf")
    res = _run(client, {"file_id": f["file_id"], "preset": "archive", "pdf_version": "2.0", "linearize": True})
    raw = download(client, res["outputs"][0])
    assert raw.startswith(b"%PDF-2.0")
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        assert pdf.is_linearized
    assert res["data"]["linearized"] is True
    assert _texts(_open(raw)) == _texts(_open(make_pdf(3)))


def test_optimize_removes_unused_resources(client):
    doc = _open(make_pdf(1, "Unused"))
    doc[0].insert_image(pymupdf.Rect(72, 200, 172, 300), stream=_png(_noisy(300)))
    data = doc.tobytes()
    with pikepdf.open(io.BytesIO(data)) as pdf:
        page = pdf.pages[0]
        # Drop the image's Do from the content so the XObject is unused.
        ops = [i for i in pikepdf.parse_content_stream(page) if str(i.operator) != "Do"]
        page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(ops))
        buf = io.BytesIO()
        pdf.save(buf)
    data = buf.getvalue()
    assert len(_image_xrefs(_open(data))) == 1
    f = upload(client, data, "unused.pdf")
    res = _run(client, {"file_id": f["file_id"], "preset": "archive", "clean_up": {"remove_unused_resources": True}})
    raw = download(client, res["outputs"][0])
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        xobjs = pdf.pages[0].Resources.get("/XObject", {})
        assert len(xobjs.keys()) == 0
        assert not any(o.get("/Subtype") == "/Image" for o in pdf.objects if isinstance(o, pikepdf.Stream))
    assert len(raw) < len(data) / 2
    assert "Unused" in _open(raw)[0].get_text()


# ---- images ----------------------------------------------------------------------------------------


def test_soft_mask_is_preserved(client):
    rgba = _noisy(800).convert("RGBA")
    rgba.putalpha(Image.linear_gradient("L").resize((800, 800)))
    doc = _open(make_pdf(1, "Mask"))
    doc[0].insert_image(pymupdf.Rect(72, 200, 272, 400), stream=_png(rgba))  # 800 px / 200 pt = 288 ppi
    f = upload(client, doc.tobytes(), "mask.pdf")
    res = _run(client, {"file_id": f["file_id"], "color_dpi": 100})
    raw = download(client, res["outputs"][0])
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        images = [o for o in pdf.objects if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == "/Image"]
        base = [o for o in images if "/SMask" in o]
        assert len(base) == 1
        im = base[0]
        assert im.Filter == "/DCTDecode"
        assert int(im.Width) < 800
        mask = im.SMask
        assert int(mask.Width) == int(im.Width) and mask.Filter == "/FlateDecode"
    assert res["data"]["soft_masks_resampled"] == 1


def test_mono_images_use_ccitt(client):
    img = Image.new("1", (2400, 2400), 1)
    ImageDraw.Draw(img).rectangle((300, 300, 1200, 1200), fill=0)
    doc = _open(make_pdf(1, "Mono"))
    doc[0].insert_image(pymupdf.Rect(72, 200, 372, 500), stream=_png(img))  # 2400 px / 300 pt = 576 ppi
    data = doc.tobytes()
    f = upload(client, data, "mono.pdf")
    res = _run(client, {"file_id": f["file_id"], "images": {"mono_dpi": 300, "mono_compression": "ccitt"}})
    raw = download(client, res["outputs"][0])
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        im = next(o for o in pdf.objects if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == "/Image")
        assert im.Filter == "/CCITTFaxDecode" and int(im.BitsPerComponent) == 1
        assert 1150 <= int(im.Width) <= 1300
    out = _open(raw)
    pix = out[0].get_pixmap(dpi=72, colorspace=pymupdf.csGRAY)
    assert pix.pixel(72 + 70, 200 + 70)[0] < 60  # inside the black square
    assert pix.pixel(72 + 250, 200 + 250)[0] > 200  # white background


def test_jbig2_falls_back_with_warning(client):
    f = upload(client, make_pdf(1), "plain.pdf")
    res = _run(client, {"file_id": f["file_id"], "images": {"mono_compression": "jbig2"}})
    assert any("JBIG2" in w for w in res["warnings"])


def test_jpeg2000_compression(client):
    doc = _open(make_pdf(1, "JPX"))
    doc[0].insert_image(pymupdf.Rect(72, 200, 372, 500), stream=_png(_noisy(900)))
    f = upload(client, doc.tobytes(), "jpx.pdf")
    res = _run(client, {"file_id": f["file_id"], "color_compression": "jpeg2000", "color_dpi": 150})
    raw = download(client, res["outputs"][0])
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        im = next(o for o in pdf.objects if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == "/Image")
        assert im.Filter == "/JPXDecode"
    assert _open(raw)[0].get_pixmap(dpi=36).width > 0


# ---- transparency ----------------------------------------------------------------------------------


def test_flatten_transparency_keeps_text_searchable(client):
    doc = _open(make_pdf(2, "Glass"))
    doc[0].draw_rect(pymupdf.Rect(100, 300, 300, 400), color=(1, 0, 0), fill=(0, 0, 1), fill_opacity=0.4)
    data = doc.tobytes()
    f = upload(client, data, "glass.pdf")
    res = _run(client, {"file_id": f["file_id"], "flatten_transparency": True,
                        "transparency": {"raster_dpi": 150}, "preset": "archive"})
    assert "Pages 1 rasterised" in _action(res, "Flatten transparency")["detail"]
    raw = download(client, res["outputs"][0])
    out = _open(raw)
    assert "Glass page 1" in out[0].get_text() and "quick brown fox" in out[0].get_text()
    assert out[1].get_text() == _open(data)[1].get_text()  # page 2 untouched
    assert len(out[0].get_images()) == 1 and not out[1].get_images()
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        from app.tools.optimizer import transparent_pages

        assert transparent_pages(pdf) == []
    pix = out[0].get_pixmap(dpi=72)
    r, g, b = pix.pixel(200, 350)
    assert b > r and b > g  # the translucent blue box is baked in


# ---- discard objects / user data ---------------------------------------------------------------------


def _decorated_pdf() -> bytes:
    """A PDF with JS, open action, page labels, a thumbnail, named dests, an attachment and PieceInfo."""
    doc = _open(make_pdf(2, "Decor"))
    doc.embfile_add("notes.txt", b"attached notes")
    doc[0].add_file_annot((500, 500), b"annot file", "f.txt")
    doc.set_page_labels([{"startpage": 0, "prefix": "A-", "style": "D"}])
    data = doc.tobytes()
    with pikepdf.open(io.BytesIO(data)) as pdf:
        root = pdf.Root
        js = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert('hi')"))
        root.OpenAction = pdf.make_indirect(js)
        if "/Names" not in root:
            root.Names = pikepdf.Dictionary()
        root.Names.JavaScript = pikepdf.Dictionary(Names=pikepdf.Array([pikepdf.String("init"), pdf.make_indirect(
            pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("var x = 1;")))]))
        p2 = pdf.pages[1].obj
        root.Names.Dests = pikepdf.Dictionary(Names=pikepdf.Array([
            pikepdf.String("chap2"), pikepdf.Array([p2, pikepdf.Name.Fit]),
            pikepdf.String("orphan"), pikepdf.Array([p2, pikepdf.Name.Fit]),
        ]))
        link = pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link,
                                  Rect=[72, 600, 200, 620], Border=[0, 0, 0], Dest=pikepdf.String("chap2"))
        pdf.pages[0].obj.Annots.append(pdf.make_indirect(link))
        thumb = pdf.make_stream(b"\x80" * (16 * 16 * 3))
        thumb.Width, thumb.Height, thumb.BitsPerComponent = 16, 16, 8
        thumb.ColorSpace = pikepdf.Name.DeviceRGB
        for p in pdf.pages:
            p.obj.Thumb = thumb
            p.obj.PieceInfo = pikepdf.Dictionary(Illustrator=pikepdf.Dictionary(
                Private=pdf.make_stream(b"private" * 50), LastModified=pikepdf.String("D:2020")))
        root.PieceInfo = pikepdf.Dictionary(App=pikepdf.Dictionary(Private=pdf.make_stream(b"doc-private" * 20)))
        buf = io.BytesIO()
        pdf.save(buf)
    return buf.getvalue()


def test_discard_objects_and_user_data(client):
    data = _decorated_pdf()
    f = upload(client, data, "decor.pdf")
    before = client.post(AUDIT, json={"file_id": f["file_id"]}).json()["data"]
    bcats = {c["key"]: c for c in before["categories"]}
    assert bcats["thumbnails"]["bytes"] > 0 and bcats["javascript"]["bytes"] > 0
    assert bcats["attachments"]["bytes"] > 0 and bcats["pieceinfo"]["bytes"] > 0
    body = {
        "file_id": f["file_id"],
        "preset": "archive",
        "discard_objects": {
            "thumbnails": True, "javascript": True, "open_action": True, "page_labels": True,
            "named_destinations": True, "page_piece_info": True,
        },
        "discard_user_data": {"attachments": True, "private_app_data": True},
    }
    res = _run(client, body)
    raw = download(client, res["outputs"][0])
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        root = pdf.Root
        assert "/OpenAction" not in root and "/PageLabels" not in root and "/PieceInfo" not in root
        names = root.get("/Names", pikepdf.Dictionary())
        assert "/JavaScript" not in names and "/EmbeddedFiles" not in names and "/Dests" not in names
        for p in pdf.pages:
            assert "/Thumb" not in p.obj and "/PieceInfo" not in p.obj
        links = [a for a in pdf.pages[0].obj.Annots if a.Subtype == "/Link"]
        assert len(links) == 1
        dest = links[0].Dest
        assert isinstance(dest, pikepdf.Array) and dest[0].objgen == pdf.pages[1].obj.objgen
        assert not [a for a in pdf.pages[0].obj.Annots if a.Subtype == "/FileAttachment"]
    out = _open(raw)
    assert out.embfile_count() == 0
    assert _texts(out) == _texts(_open(data))
    cats = {c["name"]: c for c in res["data"]["categories"]}
    assert cats["Thumbnails"]["after"] == 0 and cats["JavaScript"]["after"] == 0
    assert cats["Attachments"]["after"] == 0
    for name in ("Discard thumbnails", "Discard JavaScript", "Discard attachments", "Discard named destinations"):
        assert _action(res, name)["status"] == "ok"


def test_remove_unreferenced_destinations(client):
    f = upload(client, _decorated_pdf(), "decor.pdf")
    res = _run(client, {"file_id": f["file_id"], "preset": "archive",
                        "clean_up": {"remove_unreferenced_destinations": True}})
    raw = download(client, res["outputs"][0])
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        keys = list(pikepdf.NameTree(pdf.Root.Names.Dests).keys())
        assert keys == ["chap2"]


def test_invalid_links_and_bookmarks_removed(client):
    doc = _open(make_pdf(2, "Broken"))
    doc.set_toc([[1, "Good", 1], [1, "Bad", 2], [2, "Child of bad", 2]])
    data = doc.tobytes()
    with pikepdf.open(io.BytesIO(data)) as pdf:
        bogus = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Pagex))
        # Point "Bad" at a non-page object and add a link to it.
        first = pdf.Root.Outlines.First
        bad = first.Next
        if "/A" in bad:
            del bad["/A"]
        bad.Dest = pikepdf.Array([bogus, pikepdf.Name.Fit])
        link = pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link, Rect=[72, 600, 200, 620],
                                  Dest=pikepdf.Array([bogus, pikepdf.Name.Fit]))
        pdf.pages[0].obj.Annots = pdf.make_indirect(pikepdf.Array([pdf.make_indirect(link)]))
        buf = io.BytesIO()
        pdf.save(buf)
    f = upload(client, buf.getvalue(), "broken.pdf")
    res = _run(client, {"file_id": f["file_id"], "preset": "archive"})
    out = _open(download(client, res["outputs"][0]))
    titles = [t[1] for t in out.get_toc()]
    assert "Bad" not in titles and "Good" in titles and "Child of bad" in titles
    assert not out[0].get_links()
    assert _action(res, "Remove invalid bookmarks")["detail"] == "1 removed"
    assert _action(res, "Remove invalid links")["detail"] == "1 removed"


def test_discard_hidden_layer_content(client):
    doc = _open(make_pdf(1, "Layers"))
    hidden = doc.add_ocg("Draft notes", on=False)
    shown = doc.add_ocg("Visible art", on=True)
    doc[0].insert_text((72, 300), "HIDDEN WATERMARK", fontsize=20, oc=hidden)
    doc[0].insert_text((72, 400), "SHOWN LAYER", fontsize=20, oc=shown)
    f = upload(client, doc.tobytes(), "layers.pdf")
    res = _run(client, {"file_id": f["file_id"], "preset": "archive",
                        "discard_user_data": {"hidden_layer_content": True}})
    out = _open(download(client, res["outputs"][0]))
    text = out[0].get_text()
    assert "HIDDEN WATERMARK" not in text and "SHOWN LAYER" in text and "Layers page 1" in text
    names = [v["name"] for v in out.get_ocgs().values()]
    assert names == ["Visible art"]


def test_forms_reset_and_flatten(client):
    doc = _open(make_pdf(1, "Form"))
    w = pymupdf.Widget()
    w.field_name, w.field_type = "name", pymupdf.PDF_WIDGET_TYPE_TEXT
    w.rect, w.field_value = pymupdf.Rect(72, 300, 300, 330), "Typed value"
    doc[0].add_widget(w)
    f = upload(client, doc.tobytes(), "form.pdf")

    res = _run(client, {"file_id": f["file_id"], "preset": "archive", "discard_user_data": {"form_data": True}})
    out = _open(download(client, res["outputs"][0]))
    widgets = list(out[0].widgets())
    assert len(widgets) == 1 and not widgets[0].field_value

    res = _run(client, {"file_id": f["file_id"], "preset": "archive", "discard_objects": {"form_fields": True}})
    out = _open(download(client, res["outputs"][0]))
    assert not list(out[0].widgets()) and not out.is_form_pdf
    assert "Typed value" in out[0].get_text()


def test_structure_tags_discarded(client):
    data = make_pdf(1, "Tagged")
    with pikepdf.open(io.BytesIO(data)) as pdf:
        p = pdf.pages[0].obj
        elem = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.P, Pg=p, K=0))
        pdf.Root.StructTreeRoot = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.StructTreeRoot, K=pikepdf.Array([elem]),
            ParentTree=pikepdf.Dictionary(Nums=pikepdf.Array([0, pikepdf.Array([elem])]))))
        pdf.Root.MarkInfo = pikepdf.Dictionary(Marked=True)
        p.StructParents = 0
        buf = io.BytesIO()
        pdf.save(buf)
    f = upload(client, buf.getvalue(), "tagged.pdf")
    audit = client.post(AUDIT, json={"file_id": f["file_id"]}).json()["data"]
    assert {c["key"]: c for c in audit["categories"]}["structure"]["count"] >= 2
    res = _run(client, {"file_id": f["file_id"], "preset": "minimum"})
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        assert "/StructTreeRoot" not in pdf.Root and "/MarkInfo" not in pdf.Root
        assert "/StructParents" not in pdf.pages[0].obj


def test_unembed_standard14(client):
    data = make_pdf(1, "Fonts")
    with pikepdf.open(io.BytesIO(data)) as pdf:
        font = pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name("/Helvetica-Bold"),
            Encoding=pikepdf.Name.WinAnsiEncoding,
            FontDescriptor=pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name.FontDescriptor, FontName=pikepdf.Name("/Helvetica-Bold"), Flags=32,
                FontBBox=[0, 0, 1000, 1000], ItalicAngle=0, Ascent=700, Descent=-200, CapHeight=700, StemV=80,
                FontFile3=pdf.make_stream(random.Random(3).randbytes(4000), Subtype=pikepdf.Name.Type1C))),
        )
        p = pdf.pages[0]
        p.Resources.Font.FB = pdf.make_indirect(font)
        p.contents_add(pdf.make_stream(b"BT /FB 14 Tf 72 700 Td (Bold words) Tj ET"))
        buf = io.BytesIO()
        pdf.save(buf)
    f = upload(client, buf.getvalue(), "fonts.pdf")
    audit = client.post(AUDIT, json={"file_id": f["file_id"]}).json()["data"]
    bold = next(r for r in audit["fonts"] if r["name"] == "Helvetica-Bold")
    assert bold["embedded"] is True and bold["bytes"] >= 4000
    res = _run(client, {"file_id": f["file_id"], "preset": "archive", "fonts": {"unembed_standard14": True}})
    raw = download(client, res["outputs"][0])
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        fd = pdf.pages[0].Resources.Font.FB.FontDescriptor
        assert "/FontFile3" not in fd
    assert "Bold words" in _open(raw)[0].get_text()
    assert _action(res, "Unembed standard fonts")["detail"] == "1 font(s)"


def test_font_subsetting(client):
    font = pymupdf.Font("helv")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_font(fontname="emb", fontbuffer=font.buffer)
    page.insert_text((72, 72), "Subset me please", fontname="emb", fontsize=14)
    data = doc.tobytes()
    f = upload(client, data, "font.pdf")
    res = _run(client, {"file_id": f["file_id"], "preset": "archive", "fonts": {"subset": True}})
    raw = download(client, res["outputs"][0])
    assert len(raw) < len(data)
    assert "Subset me please" in _open(raw)[0].get_text()


# ---- errors ------------------------------------------------------------------------------------------


def test_optimize_errors(client):
    assert client.post(OPT, json={"preset": "standard"}).status_code == 400
    assert client.post(OPT, json={"file_id": "0" * 32}).status_code == 404
    f = upload(client, make_pdf(1), "a.pdf")
    assert client.post(OPT, json={"file_id": f["file_id"], "preset": "huge"}).status_code == 422
    assert client.post(OPT, json={"file_id": f["file_id"], "images": {"colour_dpi": 100}}).status_code == 422
    assert client.post(OPT, json={"file_id": f["file_id"], "jpeg_quality": 0}).status_code == 422
    assert client.post(OPT, json={"file_id": f["file_id"], "pdf_version": "1.2"}).status_code == 422
    g = upload(client, make_pdf(1), "b.pdf")
    assert client.post(OPT, json={"file_ids": [f["file_id"], g["file_id"]]}).status_code == 400
    locked = _open(make_pdf(1)).tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    lf = upload(client, locked, "locked.pdf")
    assert client.post(OPT, json={"file_id": lf["file_id"]}).status_code == 401
    res = _run(client, {"file_id": lf["file_id"], "password": "pw"})
    assert any("not encrypted" in w for w in res["warnings"])
    assert not _open(download(client, res["outputs"][0])).needs_pass


@pytest.mark.parametrize("preset", ["standard", "mobile", "print", "archive", "minimum"])
def test_every_preset_produces_valid_pdf(client, preset):
    data = _rich_pdf()
    f = upload(client, data, "rich.pdf")
    res = _run(client, {"file_id": f["file_id"], "preset": preset})
    out = _open(download(client, res["outputs"][0]))
    assert out.page_count == 2
    assert _texts(out) == _texts(_open(data))
    assert res["data"]["preset"] == preset


# ---- regressions -------------------------------------------------------------------------------------


@pytest.mark.parametrize("mediabox", [None, (50, 30, 650, 830)])
def test_flatten_keeps_text_layer_aligned_on_cropped_pages(client, mediabox):
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    if mediabox:
        page.set_mediabox(pymupdf.Rect(*mediabox))
    page.insert_text((150, 200), "Cropped word", fontsize=14)
    page.draw_rect(pymupdf.Rect(120, 300, 300, 400), fill=(0, 0, 1), fill_opacity=0.5)
    page.set_cropbox(pymupdf.Rect(100, 100, 500, 600))
    data = doc.tobytes()
    before = {w[4]: w[:4] for w in _open(data)[0].get_text("words")}
    f = upload(client, data, "crop.pdf")
    res = _run(client, {"file_id": f["file_id"], "flatten_transparency": True, "preset": "archive"})
    out = _open(download(client, res["outputs"][0]))
    assert out[0].get_images()  # the page was rasterised
    after = {w[4]: w[:4] for w in out[0].get_text("words")}
    assert set(after) == {"Cropped", "word"}
    for word, box in before.items():
        assert abs(after[word][0] - box[0]) < 2 and abs(after[word][3] - box[3]) < 3, (word, box, after[word])


def test_downsample_threshold_below_target_never_upsamples(client):
    doc = _open(make_pdf(1, "Up"))
    doc[0].insert_image(pymupdf.Rect(72, 300, 312, 540), stream=_png(_noisy(400)))  # 400 px / 240 pt = 120 ppi
    data = doc.tobytes()
    f = upload(client, data, "up.pdf")
    res = _run(client, {"file_id": f["file_id"], "images": {
        "color_dpi": 150, "downsample_above_dpi": 100, "color_compression": "flate", "skip_if_larger": False}})
    out = _open(download(client, res["outputs"][0]))
    (img,) = out[0].get_images(full=True)
    assert (img[2], img[3]) == (400, 400)
    assert res["data"]["images_downsampled"] == 0


def test_optimize_damaged_pdf_is_422(client):
    f = upload(client, b"%PDF-1.7\n garbage garbage\n%%EOF", "g.pdf")
    assert client.post(AUDIT, json={"file_id": f["file_id"]}).status_code == 422
    assert client.post(OPT, json={"file_id": f["file_id"]}).status_code == 422


def test_discard_comments_keeps_popup_of_kept_attachment(client):
    doc = _open(make_pdf(1, "Pop"))
    doc[0].add_file_annot((500, 500), b"annot file", "f.txt")
    doc[0].add_text_annot((400, 100), "A sticky note")
    data = doc.tobytes()  # PyMuPDF gives both annotations a /Popup child
    with pikepdf.open(io.BytesIO(data)) as pdf:
        assert sorted(str(a.Subtype) for a in pdf.pages[0].obj.Annots).count("/Popup") == 2
    f = upload(client, data, "pop.pdf")
    res = _run(client, {"file_id": f["file_id"], "discard_comments": True, "preset": "archive"})
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        subs = sorted(str(a.Subtype) for a in pdf.pages[0].obj.Annots)
        assert subs == ["/FileAttachment", "/Popup"]
        fa = next(a for a in pdf.pages[0].obj.Annots if a.Subtype == "/FileAttachment")
        assert fa.Popup.Subtype == "/Popup" and fa.Popup.Parent.objgen == fa.objgen
