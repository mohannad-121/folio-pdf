from __future__ import annotations

import io
import json
import shutil

import pikepdf
import pymupdf
import pytest

from .conftest import download, make_pdf, upload

HAS_GS = any(shutil.which(c) for c in ("gs", "gswin64c", "gswin32c"))


@pytest.fixture(scope="module", autouse=True)
def _private_db(client, tmp_path_factory):
    """Saved profiles go to a throwaway SQLite database, never to a configured server database."""
    from app import db

    path = tmp_path_factory.mktemp("preflight-db") / "preflight.db"
    db.init_db(f"sqlite:///{path.as_posix()}")
    yield
    db.init_db()


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _rgb_image(w: int = 50, h: int = 50, value: int = 120) -> pymupdf.Pixmap:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), 0)
    pix.clear_with(value)
    return pix


def _problem_pdf(pages: int = 2) -> bytes:
    """Unembedded Helvetica, 4 pt text, a 0.1 pt hairline, a 50 px RGB image over 200 pt, no TrimBox."""
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), f"Preflight page {i + 1}", fontsize=18)
        page.insert_text((72, 100), "tiny print", fontsize=4)
        page.draw_line((72, 200), (400, 200), color=(0, 0, 0), width=0.1)
        page.insert_image(pymupdf.Rect(72, 300, 272, 500), pixmap=_rgb_image())
    data = doc.tobytes()
    doc.close()
    return data


def _result(data: dict, check: str) -> dict:
    return next(r for r in data["results"] if r["check"] == check)


def _run(client, fid: str, **body) -> dict:
    r = client.post("/api/preflight/run", json={"file_id": fid, **body})
    assert r.status_code == 200, r.text
    return r.json()["data"]


# ---- profiles ---------------------------------------------------------------------------------------


def test_builtin_profiles_and_catalog(client):
    r = client.get("/api/preflight/profiles")
    assert r.status_code == 200
    body = r.json()
    ids = {p["id"] for p in body["profiles"] if p["builtin"]}
    assert {"digital-print", "sheetfed-offset", "web-screen", "pdfa-2b", "pdfx-1a", "pdfx-4", "pdfua",
            "magazine-ads", "newspaper-ads", "large-format", "custom"} <= ids
    offset = next(p for p in body["profiles"] if p["id"] == "sheetfed-offset")
    tac = next(c for c in offset["checks"] if c["check"] == "ink_coverage")
    assert tac["severity"] == "error" and tac["params"]["max_tac"] == 320
    custom = next(p for p in body["profiles"] if p["id"] == "custom")
    assert len(custom["checks"]) == len(body["checks"]) >= 35
    assert client.get("/api/preflight/checks").json()["checks"][0]["params"] is not None


def test_profile_crud_persists_and_validates(client):
    checks = [{"check": "hairlines", "severity": "error", "params": {"min_width_pt": 0.5}},
              {"check": "fonts_not_embedded"}]
    r = client.post("/api/preflight/profiles", json={"name": "My press", "description": "house", "checks": checks})
    assert r.status_code == 200, r.text
    prof = r.json()
    assert prof["builtin"] is False and prof["checks"][0]["params"]["min_width_pt"] == 0.5
    assert prof["checks"][1]["severity"] == "error"  # default severity filled in
    pid = prof["id"]

    listed = client.get("/api/preflight/profiles").json()["profiles"]
    assert any(p["id"] == pid and p["name"] == "My press" for p in listed)

    # duplicate name, unknown check, bad parameter
    assert client.post("/api/preflight/profiles", json={"name": "My press", "checks": checks}).status_code == 409
    assert client.post("/api/preflight/profiles", json={"name": "X", "checks": [{"check": "nope"}]}).status_code == 422
    bad = [{"check": "hairlines", "params": {"min_width_pt": 99}}]
    assert client.post("/api/preflight/profiles", json={"name": "Y", "checks": bad}).status_code == 422
    bad = [{"check": "hairlines", "params": {"colour": 1}}]
    assert client.post("/api/preflight/profiles", json={"name": "Y", "checks": bad}).status_code == 422

    # update (rename + new checks given as a JSON string, like the generic form posts)
    r = client.put(f"/api/preflight/profiles/{pid}", json={
        "name": "My press v2", "checks": json.dumps([{"check": "trim_box_missing", "severity": "warning"}])})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "My press v2" and [c["check"] for c in r.json()["checks"]] == ["trim_box_missing"]

    # run by saved name and by id
    fid = upload(client, _problem_pdf(1), "p.pdf")["file_id"]
    data = _run(client, fid, profile_name="My press v2")
    assert data["profile"]["id"] == pid and _result(data, "trim_box_missing")["status"] == "warn"
    assert _run(client, fid, profile_id=pid)["profile"]["name"] == "My press v2"

    # copy of a built-in
    r = client.post("/api/preflight/profiles", json={"name": "Offset copy", "based_on": "sheetfed-offset"})
    assert r.status_code == 200 and len(r.json()["checks"]) > 10
    copy_id = r.json()["id"]

    assert client.put("/api/preflight/profiles/digital-print", json={"name": "z"}).status_code == 400
    assert client.delete(f"/api/preflight/profiles/{pid}").status_code == 200
    assert client.delete(f"/api/preflight/profiles/{pid}").status_code == 404
    assert client.delete(f"/api/preflight/profiles/{copy_id}").status_code == 200
    assert not any(p["id"] == pid for p in client.get("/api/preflight/profiles").json()["profiles"])
    assert client.post("/api/preflight/run", json={"file_id": fid, "profile_id": pid}).status_code == 404


# ---- run ----------------------------------------------------------------------------------------------


def test_run_finds_expected_problems(client):
    fid = upload(client, _problem_pdf(2), "problems.pdf")["file_id"]
    data = _run(client, fid, profile_id="sheetfed-offset")
    assert data["verdict"] == "fail"
    s = data["summary"]
    assert s["errors"] >= 3 and s["passed"] >= 1
    assert sum(s.values()) == len(data["results"])

    fonts = _result(data, "fonts_not_embedded")
    assert fonts["status"] == "fail" and fonts["count"] == 1 and "Helvetica" in fonts["hits"][0]["detail"]

    small = _result(data, "small_text")
    assert small["status"] == "warn" and small["count"] == 2
    assert {h["page"] for h in small["hits"]} == {1, 2} and "4.00 pt" in small["hits"][0]["detail"]

    hair = _result(data, "hairlines")
    assert hair["status"] == "warn" and hair["count"] == 2
    rect = hair["hits"][0]["rect"]
    assert rect[0] == pytest.approx(72, abs=1) and rect[1] == pytest.approx(200, abs=1)

    low = _result(data, "image_low_res")
    assert low["count"] == 2 and "18 ppi" in low["hits"][0]["detail"]

    rgb = _result(data, "rgb_used")
    assert rgb["status"] == "fail" and rgb["count"] >= 2
    assert all("RGB" in h["detail"] for h in rgb["hits"])

    trim = _result(data, "trim_box_missing")
    assert trim["status"] == "fail" and trim["count"] == 2
    assert _result(data, "bleed")["count"] == 2
    assert _result(data, "encryption")["status"] == "pass"
    assert _result(data, "javascript")["status"] == "pass"
    assert _result(data, "page_size_uniform")["status"] == "pass"

    doc = data["document"]
    assert doc["page_count"] == 2 and doc["output_intent"] == [] and "A4" in doc["page_sizes"][0]["size"]
    # results are ordered: failures first
    order = [r["status"] for r in data["results"]]
    assert order.index("fail") < order.index("pass")


def test_run_page_selection_and_inline_checks(client):
    fid = upload(client, _problem_pdf(3), "p3.pdf")["file_id"]
    checks = [{"check": "hairlines", "severity": "info", "params": {"min_width_pt": 0.05}},
              {"check": "small_text", "params": {"min_size_pt": 5}},
              {"check": "page_count_parity", "params": {"multiple_of": 4}}]
    data = _run(client, fid, checks=checks, pages="2-3")
    assert data["profile"]["id"] == "inline"
    assert _result(data, "hairlines")["status"] == "pass"  # 0.1 pt >= 0.05 pt
    small = _result(data, "small_text")
    assert small["count"] == 2 and {h["page"] for h in small["hits"]} == {2, 3}
    parity = _result(data, "page_count_parity")
    assert parity["status"] == "info" and "3 pages" in parity["message"]
    # checks may arrive as a JSON string from the generic form's textarea
    data = _run(client, fid, checks=json.dumps(checks[:1]))
    assert [r["check"] for r in data["results"]] == ["hairlines"]


def test_custom_profile_runs_every_check(client):
    for pdf in (_problem_pdf(2), _rich_pdf()):
        fid = upload(client, pdf, "all.pdf")["file_id"]
        data = _run(client, fid, profile_id="custom")
        assert len(data["results"]) == len(client.get("/api/preflight/checks").json()["checks"])
        broken = [r["check"] for r in data["results"] if r["message"] == "Check failed to run"]
        assert broken == []
        for r in data["results"]:
            assert r["status"] in ("pass", "fail", "warn", "info") and len(r["hits"]) <= 200


def test_hits_are_capped(client):
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(260):
        page.draw_line((10, 10 + i * 3), (100, 10 + i * 3), width=0.05)
    fid = upload(client, doc.tobytes(), "many.pdf")["file_id"]
    res = _run(client, fid, checks=[{"check": "hairlines"}])["results"][0]
    assert res["count"] == 260 and len(res["hits"]) == 200 and res["hits_truncated"] is True
    assert "first 200 of 260" in res["message"]


def test_run_errors(client):
    fid = upload(client, _problem_pdf(1), "e.pdf")["file_id"]
    assert client.post("/api/preflight/run", json={"file_id": fid, "profile_id": "nope"}).status_code == 404
    assert client.post("/api/preflight/run", json={"file_id": fid, "pages": "9-"}).status_code == 400
    assert client.post("/api/preflight/run", json={"file_id": fid, "checks": "{oops"}).status_code == 422
    txt = upload(client, b"hello", "n.txt", "text/plain")["file_id"]
    assert client.post("/api/preflight/run", json={"file_id": txt}).status_code == 400
    r = client.post("/api/preflight/run", json={"file_id": fid, "profile_name": "missing"})
    assert r.status_code == 404


def _rich_pdf() -> bytes:
    """JavaScript, annotations, a form field, a hidden layer, transparency, overprint, a spot colour,
    rotation, a white-on-white text run, an empty page and an attachment."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Rich page", fontsize=14)
    page.insert_text((72, 120), "secret white", fontsize=12, color=(1, 1, 1))
    page.draw_rect(pymupdf.Rect(300, 300, 400, 400), color=(1, 0, 0), fill=(0, 0, 1), fill_opacity=0.5)
    ocg = doc.add_ocg("Hidden notes", on=False)
    page.insert_text((72, 500), "hidden layer text", fontsize=12, oc=ocg)
    page.add_text_annot((500, 100), "A comment")
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.field_name = "name"
    w.rect = pymupdf.Rect(72, 600, 272, 630)
    page.add_widget(w)
    doc.new_page(width=595, height=842)  # empty
    p3 = doc.new_page(width=842, height=595)
    p3.insert_text((72, 72), "Landscape", fontsize=12)
    p3.set_rotation(90)
    doc.embfile_add("data.txt", b"payload")
    data = doc.tobytes()
    doc.close()

    pdf = pikepdf.open(io.BytesIO(data))
    pdf.Root.OpenAction = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)"))
    pg = pdf.pages[0]
    gs = pikepdf.Dictionary(Type=pikepdf.Name.ExtGState, OP=True, op=True, OPM=1)
    spot = pikepdf.Array([pikepdf.Name.Separation, pikepdf.Name("/PANTONE 185 C"), pikepdf.Name.DeviceCMYK,
                          pdf.make_stream(b"{0 exch 1 exch 0 exch 0 exch}",
                                          FunctionType=4, Domain=[0, 1], Range=[0, 1, 0, 1, 0, 1, 0, 1])])
    res = pg.obj.Resources
    res.ExtGState = res.get("/ExtGState", pikepdf.Dictionary())
    res.ExtGState.GSop = gs
    res.ColorSpace = pikepdf.Dictionary(CS0=spot)
    pg.contents_add(pdf.make_stream(b"q /GSop gs /CS0 cs 1 scn 400 700 50 50 re f Q"), prepend=False)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def test_run_document_checks(client):
    fid = upload(client, _rich_pdf(), "rich.pdf")["file_id"]
    checks = [{"check": c} for c in (
        "javascript", "annotations", "hidden_layers", "transparency", "overprint", "colorspaces", "spot_colors",
        "page_rotation", "invisible_text", "empty_pages", "embedded_files", "title_missing", "language_missing",
        "not_tagged", "images_without_alt", "pdf_version", "output_intent_missing", "page_size_uniform",
        "page_size_allowed", "boxes_not_nested", "encryption", "file_size", "xmp_missing", "cmyk_used",
        "ink_coverage", "type3_fonts", "fonts_not_subset", "image_high_res", "image_compression")]
    checks.append({"check": "spot_colors", "params": {"max_spots": 0}})
    data = _run(client, fid, checks=checks)

    js = _result(data, "javascript")
    assert js["status"] == "fail" and "open action" in js["hits"][0]["detail"]
    ann = _result(data, "annotations")
    details = " | ".join(h["detail"] for h in ann["hits"])
    assert "Text annotation" in details and "form field 'name'" in details
    assert "printable" in ann["message"]
    assert "Hidden notes" in _result(data, "hidden_layers")["hits"][0]["detail"]
    assert any("opacity" in h["detail"] for h in _result(data, "transparency")["hits"])
    assert _result(data, "overprint")["count"] == 1
    cs = _result(data, "colorspaces")
    assert any("PANTONE 185 C" in h["detail"] for h in cs["hits"])
    spots = [r for r in data["results"] if r["check"] == "spot_colors"]
    assert {r["status"] for r in spots} == {"pass", "warn"}
    rot = _result(data, "page_rotation")
    assert rot["count"] == 1 and rot["hits"][0]["page"] == 3
    inv = _result(data, "invisible_text")
    assert any("white on a white" in h["detail"] for h in inv["hits"])
    assert [h["page"] for h in _result(data, "empty_pages")["hits"]] == [2]
    assert _result(data, "embedded_files")["count"] == 1
    assert _result(data, "title_missing")["status"] == "warn"
    assert _result(data, "language_missing")["status"] == "warn"
    assert _result(data, "not_tagged")["status"] == "warn"
    assert _result(data, "page_size_uniform")["count"] == 0  # the landscape page is rotated to portrait
    assert _result(data, "page_size_allowed")["status"] == "pass"  # A4 both ways
    assert _result(data, "boxes_not_nested")["status"] == "pass"
    assert _result(data, "cmyk_used")["status"] == "pass"  # a spot fill is not CMYK, whatever its alternate
    assert _result(data, "ink_coverage")["status"] == "pass"


# ---- fixups -----------------------------------------------------------------------------------------------


def test_fix_hairlines_rerun_and_render(client):
    fid = upload(client, _problem_pdf(2), "hair.pdf")["file_id"]
    r = client.post("/api/preflight/fix", json={"file_id": fid, "fix_hairlines": True, "hairline_min_width_pt": 0.5})
    assert r.status_code == 200, r.text
    res = r.json()
    fix = res["data"]["fixes"][0]
    assert fix["fixup"] == "fix_hairlines" and fix["changed"] == 2
    hair = _result(res["data"]["preflight"], "hairlines")
    assert hair["status"] == "pass" and hair["count"] == 0

    out = download(client, res["outputs"][0])
    doc = _open(out)
    page = doc[0]
    # the line is still drawn, now 0.5 pt wide, and the rest of the page is untouched
    drawings = [d for d in page.get_drawings() if d.get("width") is not None and d["type"] == "s"]
    assert any(d["width"] == pytest.approx(0.5) for d in drawings)
    assert "Preflight page 1" in page.get_text() and page.get_images()
    pix = page.get_pixmap(dpi=144, clip=pymupdf.Rect(100, 195, 300, 205), colorspace=pymupdf.csGRAY)
    assert min(pix.samples) < 200
    # independent re-run with a full profile agrees
    fid2 = upload(client, out, "hair-fixed.pdf")["file_id"]
    data = _run(client, fid2, checks=[{"check": "hairlines", "params": {"min_width_pt": 0.5}}])
    assert data["results"][0]["status"] == "pass"


def test_fix_hairlines_in_forms_and_under_scaling(client):
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    page.insert_text((20, 20), "x")
    data = doc.tobytes()
    pdf = pikepdf.open(io.BytesIO(data))
    form = pdf.make_stream(b"0 w 0 0 m 100 0 l S", Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Form,
                           BBox=[0, 0, 100, 100])
    pg = pdf.pages[0]
    pg.obj.Resources.XObject = pikepdf.Dictionary(Fm0=form)
    # 1 w under a 0.1 scale is a 0.1 pt stroke on paper; the form is drawn twice but rewritten once
    pg.contents_add(pdf.make_stream(b"q 1 w 0.1 0 0 0.1 0 0 cm 100 100 m 1000 100 l S Q "
                                    b"q 1 0 0 1 10 150 cm /Fm0 Do Q q 1 0 0 1 10 200 cm /Fm0 Do Q"), prepend=False)
    buf = io.BytesIO()
    pdf.save(buf)
    fid = upload(client, buf.getvalue(), "forms.pdf")["file_id"]
    before = _run(client, fid, checks=[{"check": "hairlines"}])
    assert before["results"][0]["count"] == 3

    r = client.post("/api/preflight/fix", json={"file_id": fid, "fix_hairlines": True})
    assert r.status_code == 200, r.text
    assert _result(r.json()["data"]["preflight"], "hairlines")["count"] == 0
    out = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    assert b"2.5 w" in out.pages[0].Contents.read_bytes()  # 1 w under a 0.1 scale -> 2.5 w = 0.25 pt
    assert b"0.25 w" in out.pages[0].Resources.XObject.Fm0.read_bytes()


def _with_content(content: bytes, setup=None, size: float = 300) -> bytes:
    """A one-page PDF whose content is ``content``; ``setup(pdf, page)`` may add resources."""
    doc = pymupdf.open()
    doc.new_page(width=size, height=size).insert_text((20, 20), "x")
    pdf = pikepdf.open(io.BytesIO(doc.tobytes()))
    pg = pdf.pages[0]
    if setup:
        setup(pdf, pg)
    pg.contents_add(pdf.make_stream(content), prepend=False)
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _hairline_count(client, fid: str, **params) -> int:
    return _run(client, fid, checks=[{"check": "hairlines", "params": params}])["results"][0]["count"]


def test_fix_hairlines_form_drawn_at_two_scales(client):
    def setup(pdf, pg):
        form = pdf.make_stream(b"0.5 w 0 0 m 100 0 l S", Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Form,
                               BBox=[0, 0, 100, 100])
        pg.obj.Resources.XObject = pikepdf.Dictionary(Fm0=form)

    data = _with_content(b"q 1 0 0 1 10 50 cm /Fm0 Do Q q 0.1 0 0 0.1 10 100 cm /Fm0 Do Q", setup)
    fid = upload(client, data, "scales.pdf")["file_id"]
    assert _hairline_count(client, fid) == 1  # 0.05 pt on paper the second time
    r = client.post("/api/preflight/fix-hairlines", json={"file_id": fid, "min_width_pt": 0.25})
    assert r.status_code == 200, r.text
    assert _result(r.json()["data"]["preflight"], "hairlines")["count"] == 0
    fid2 = upload(client, download(client, r.json()["outputs"][0]), "scales-fixed.pdf")["file_id"]
    assert _hairline_count(client, fid2) == 0


def test_fix_hairlines_inherited_width_fixed_at_call_site(client):
    """A form without its own ``w`` inherits the caller's width: only the thin call is changed."""
    def setup(pdf, pg):
        form = pdf.make_stream(b"0 0 m 100 0 l S", Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Form,
                               BBox=[0, 0, 100, 100])
        pg.obj.Resources.XObject = pikepdf.Dictionary(Fm0=form)

    data = _with_content(b"q 3 w 1 0 0 1 10 50 cm /Fm0 Do Q q 0.1 w 1 0 0 1 10 100 cm /Fm0 Do Q "
                         b"0 0 1 RG 10 250 m 200 250 l S", setup)
    fid = upload(client, data, "inherit.pdf")["file_id"]
    assert _hairline_count(client, fid) == 1
    r = client.post("/api/preflight/fix-hairlines", json={"file_id": fid})
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    widths = sorted(round(d["width"], 2) for d in out[0].get_drawings() if d["type"] == "s")
    assert widths == [0.25, 1.0, 3.0]  # thick call untouched, page default 1 pt untouched


def test_hairlines_in_annotations_and_patterns(client):
    def setup(pdf, pg):
        pat = pdf.make_stream(b"0.05 w 0 0 m 10 10 l S", Type=pikepdf.Name.Pattern, PatternType=1, PaintType=1,
                              TilingType=1, BBox=[0, 0, 10, 10], XStep=10, YStep=10, Resources=pikepdf.Dictionary())
        pg.obj.Resources.Pattern = pikepdf.Dictionary(P0=pat)

    data = _with_content(b"/Pattern cs /P0 scn 50 150 100 100 re f", setup)
    doc = _open(data)
    annot = doc[0].add_line_annot((20, 280), (280, 280))
    annot.set_border(width=0.1)
    annot.update()
    fid = upload(client, doc.tobytes(), "annots.pdf")["file_id"]
    hits = _run(client, fid, checks=[{"check": "hairlines"}])["results"][0]["hits"]
    assert any("Line annotation" in h["detail"] for h in hits)
    assert any("annotation" not in h["detail"] for h in hits)  # the pattern cell stroke

    r = client.post("/api/preflight/fix-hairlines", json={"file_id": fid})
    assert r.status_code == 200, r.text
    assert _result(r.json()["data"]["preflight"], "hairlines")["count"] == 0
    assert "border width raised on 1 annotation" in r.json()["data"]["fixes"][0]["detail"]
    pdf = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    assert float(pdf.pages[0].Annots[0].BS.W) == pytest.approx(0.25)
    assert client.post("/api/preflight/fix-hairlines", json={"file_id": fid, "min_width_pt": 5}).status_code == 422


def test_bookmark_javascript_found_and_removed(client):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Chapter")
    doc.set_toc([[1, "Chapter", 1], [2, "Nested", 1]])
    pdf = pikepdf.open(io.BytesIO(doc.tobytes()))
    nested = pdf.Root.Outlines.First.First
    nested.A = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert('o')"))
    buf = io.BytesIO()
    pdf.save(buf)
    fid = upload(client, buf.getvalue(), "bm.pdf")["file_id"]
    js = _run(client, fid, checks=[{"check": "javascript"}])["results"][0]
    assert js["status"] == "fail" and "bookmark 'Nested'" in js["hits"][0]["detail"]
    r = client.post("/api/preflight/fix", json={"file_id": fid, "remove_javascript": True})
    assert r.status_code == 200, r.text
    assert _result(r.json()["data"]["preflight"], "javascript")["status"] == "pass"
    out = pikepdf.open(io.BytesIO(download(client, r.json()["outputs"][0])))
    assert "/A" not in out.Root.Outlines.First.First and str(out.Root.Outlines.First.First.Title) == "Nested"


def test_ink_coverage_large_page_and_rotated_rects(client):
    # a 200 x 200 inch page cannot be rendered at the requested dpi: it is checked at a lower one
    data = _with_content(b"1 1 1 1 k 100 100 4900 4900 re f", size=14400)
    fid = upload(client, data, "huge.pdf")["file_id"]
    ink = _run(client, fid, checks=[{"check": "ink_coverage", "params": {"dpi": 100}}])["results"][0]
    assert ink["status"] == "warn" and "max 400%" in ink["message"] and "checked at" in ink["hits"][0]["detail"]

    # on a rotated page, ink and hairline rects share the unrotated frame used by every other hit
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.draw_line((100, 400), (300, 400), width=0.1)
    page.set_rotation(90)
    pdf = pikepdf.open(io.BytesIO(doc.tobytes()))
    pdf.pages[0].contents_add(pdf.make_stream(b"1 1 1 1 k 400 600 100 100 re f"), prepend=False)
    buf = io.BytesIO()
    pdf.save(buf)
    fid = upload(client, buf.getvalue(), "rot.pdf")["file_id"]
    data = _run(client, fid, checks=[{"check": "ink_coverage", "params": {"dpi": 72}}, {"check": "hairlines"}])
    ink_rect = _result(data, "ink_coverage")["hits"][0]["rect"]
    hair_rect = _result(data, "hairlines")["hits"][0]["rect"]
    assert ink_rect == pytest.approx([400, 100, 500, 200], abs=2)  # PDF y 600-700 -> top-left y 100-200
    assert hair_rect == pytest.approx([100, 400, 300, 400], abs=1)


def test_fix_boxes_title_language_js_annots(client):
    fid = upload(client, _rich_pdf(), "My_Brochure.pdf")["file_id"]
    r = client.post("/api/preflight/fix", json={
        "file_id": fid, "set_trim_from_crop": True, "set_bleed_from_trim": True, "bleed_mm": 3,
        "set_document_title_from_filename": True, "set_language": "en-GB", "remove_javascript": True,
        "remove_annotations": True, "keep_links": True, "set_pdf_version": "1.6", "set_output_intent": "sRGB",
        "remove_hidden_layers_content": True,
    })
    assert r.status_code == 200, r.text
    res = r.json()
    fixes = {f["fixup"]: f for f in res["data"]["fixes"]}
    assert fixes["set_trim_from_crop"]["changed"] == 3
    assert fixes["remove_javascript"]["changed"] >= 1
    assert fixes["remove_annotations"]["changed"] == 1
    assert fixes["remove_hidden_layers_content"]["changed"] >= 1
    # the MediaBox has no room for bleed: the BleedBox is clamped and the user is told
    assert any("MediaBox is too small" in w for w in res["warnings"])
    rerun = res["data"]["preflight"]
    for check in ("trim_box_missing", "javascript", "title_missing", "language_missing", "output_intent_missing",
                  "pdf_version", "hidden_layers"):
        assert _result(rerun, check)["status"] == "pass", check

    data = download(client, res["outputs"][0])
    pdf = pikepdf.open(io.BytesIO(data))
    assert "/TrimBox" in pdf.pages[0].obj and "/BleedBox" in pdf.pages[0].obj
    assert str(pdf.Root.Lang) == "en-GB" and str(pdf.docinfo.Title) == "My Brochure"
    assert pdf.Root.ViewerPreferences.DisplayDocTitle is True
    assert "/OpenAction" not in pdf.Root and pdf.pdf_version == "1.6"
    oi = pdf.Root.OutputIntents[0]
    assert str(oi.S) == "/GTS_PDFA1" and int(oi.DestOutputProfile.N) == 3
    assert "/OCProperties" not in pdf.Root
    doc = _open(data)
    text = doc[0].get_text()
    assert "Rich page" in text and "hidden layer text" not in text
    assert [a.type[1] for a in doc[0].annots()] == []  # comment removed
    assert len(list(doc[0].widgets())) == 1  # form fields are not annotations to remove


def test_fix_flatten_forms_and_bleed_within_media(client):
    doc = pymupdf.open()
    page = doc.new_page(width=640, height=880)
    page.set_cropbox(pymupdf.Rect(20, 20, 615, 862))
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.field_name = "who"
    w.field_value = "Ada Lovelace"
    w.rect = pymupdf.Rect(72, 100, 300, 130)
    page.add_widget(w)
    fid = upload(client, doc.tobytes(), "form.pdf")["file_id"]
    r = client.post("/api/preflight/fix", json={"file_id": fid, "flatten_form_fields": True,
                                                "set_trim_from_crop": True, "set_bleed_from_trim": True})
    assert r.status_code == 200, r.text
    res = r.json()
    assert not [w for w in res["warnings"] if "MediaBox" in w]
    out = _open(download(client, res["outputs"][0]))
    assert len(list(out[0].widgets())) == 0 and "Ada Lovelace" in out[0].get_text()
    assert _result(res["data"]["preflight"], "bleed")["status"] == "pass"
    assert out[0].bleedbox.width == pytest.approx(595 + 2 * 3 * 72 / 25.4, abs=0.1)


def test_fix_validation_and_optional_fixups(client):
    fid = upload(client, make_pdf(1), "v.pdf")["file_id"]
    assert client.post("/api/preflight/fix", json={"file_id": fid}).status_code == 400
    assert client.post("/api/preflight/fix", json={"file_id": fid, "set_language": "not a tag!"}).status_code == 422
    r = client.post("/api/preflight/fix", json={"file_id": fid, "set_output_intent": "FOGRA39", "embed_fonts": True})
    assert r.status_code == 200, r.text
    warnings = " ".join(r.json()["warnings"])
    assert "FOLIO_ICC_FOGRA39" in warnings
    if not HAS_GS:
        assert "Ghostscript" in warnings


# ---- convert colours ----------------------------------------------------------------------------------------


def test_convert_colors_rasterize_gray(client):
    fid = upload(client, _problem_pdf(2), "colour.pdf")["file_id"]
    r = client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "gray", "method": "rasterize",
                                                           "dpi": 72})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["method"] == "rasterize" and res["warnings"]
    doc = _open(download(client, res["outputs"][0]))
    assert doc.page_count == 2
    for page in doc:
        imgs = page.get_images(full=True)
        assert len(imgs) == 1 and pymupdf.Pixmap(doc, imgs[0][0]).n == 1  # one grey raster, RGB image gone
        assert "Preflight page" in page.get_text()  # invisible text layer kept
        assert all(s["type"] == 3 for s in page.get_texttrace())
        pix = page.get_pixmap(dpi=36)
        samples = pix.samples
        assert all(samples[i] == samples[i + 1] == samples[i + 2] for i in range(0, len(samples), 3))


def test_convert_colors_rasterize_cmyk_pages_and_black(client):
    fid = upload(client, _problem_pdf(3), "c.pdf")["file_id"]
    r = client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "cmyk", "method": "rasterize",
                                                           "pages": "2", "dpi": 72, "preserve_black": True})
    assert r.status_code == 200, r.text
    doc = _open(download(client, r.json()["outputs"][0]))
    assert doc.page_count == 3
    assert pymupdf.Pixmap(doc, doc[0].get_images()[0][0]).n == 3  # untouched page keeps its RGB image
    assert len(doc[1].get_images(full=True)) == 1
    pix = pymupdf.Pixmap(doc, doc[1].get_images(full=True)[0][0])
    assert pix.n == 4
    # pure black text rendered as K only
    import numpy as np

    px = np.frombuffer(pix.samples, dtype=np.uint8).reshape(-1, 4)
    assert ((px == (0, 0, 0, 255)).all(axis=1)).any()


def test_convert_colors_auto_and_errors(client):
    fid = upload(client, make_pdf(1), "a.pdf")["file_id"]
    r = client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "rgb", "dpi": 72})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["method"] == ("ghostscript" if HAS_GS else "native")
    if not HAS_GS:
        r = client.post("/api/preflight/convert-colors", json={"file_id": fid, "method": "ghostscript"})
        assert r.status_code == 501 and "FOLIO_GS_BIN" in r.json()["detail"]
    assert client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "lab"}).status_code == 422
    assert client.post("/api/preflight/convert-colors", json={"file_id": fid, "pages": "5"}).status_code == 400


def test_convert_colors_large_page_is_capped(client, monkeypatch):
    from app.tools import preflight

    monkeypatch.setattr(preflight, "MAX_RASTER_PIXELS", 2_000_000)
    data = _with_content(b"1 0 0 rg 100 100 2000 2000 re f", size=2384)
    fid = upload(client, data, "poster.pdf")["file_id"]
    r = client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "cmyk", "method": "rasterize",
                                                           "dpi": 600})
    assert r.status_code == 200, r.text
    assert any("too large to rasterise at 600 dpi" in w for w in r.json()["warnings"])
    doc = _open(download(client, r.json()["outputs"][0]))
    pix = pymupdf.Pixmap(doc, doc[0].get_images(full=True)[0][0])
    assert pix.n == 4 and pix.width * pix.height <= 2_000_000


def _non_grey(pix: pymupdf.Pixmap) -> int:
    s = pix.samples
    return sum(1 for i in range(0, len(s), 3) if not (s[i] == s[i + 1] == s[i + 2]))


def test_convert_colors_annotations(client):
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    page.insert_text((40, 60), "Highlighted words", fontsize=14)
    page.add_highlight_annot(pymupdf.Rect(38, 45, 200, 65))
    sq = page.add_rect_annot(pymupdf.Rect(50, 120, 200, 220))
    sq.set_colors(stroke=(0, 0.6, 0), fill=(0, 0, 1))
    sq.update()
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(40, 250, 140, 270), "uri": "https://x.org"})
    fid = upload(client, doc.tobytes(), "annots.pdf")["file_id"]

    body = {"file_id": fid, "target": "gray", "method": "rasterize", "dpi": 72}
    r = client.post("/api/preflight/convert-colors", json=body)
    assert r.status_code == 200, r.text
    assert any("kept live with their original colours" in w for w in r.json()["warnings"])
    kept = _open(download(client, r.json()["outputs"][0]))
    assert len(list(kept[0].annots())) == 2

    r = client.post("/api/preflight/convert-colors", json={**body, "flatten_annotations": True})
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert list(out[0].annots()) == [] and len(out[0].get_links()) == 1
    assert _non_grey(out[0].get_pixmap(dpi=36, annots=True)) == 0
    assert "Highlighted words" in out[0].get_text()


@pytest.mark.skipif(not HAS_GS, reason="Ghostscript is not installed")
def test_convert_colors_ghostscript_gray(client):
    fid = upload(client, _problem_pdf(1), "g.pdf")["file_id"]
    r = client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "gray", "method": "ghostscript"})
    assert r.status_code == 200, r.text
    doc = _open(download(client, r.json()["outputs"][0]))
    assert "Preflight page 1" in doc[0].get_text()


# ---- report -------------------------------------------------------------------------------------------------


def test_report_pdf(client):
    fid = upload(client, _problem_pdf(2), "report-me.pdf")["file_id"]
    r = client.post("/api/preflight/report", json={"file_id": fid, "profile_id": "sheetfed-offset"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["summary"]["errors"] >= 3
    out = res["outputs"][0]
    assert out["name"] == "report-me-preflight-report.pdf"
    doc = _open(download(client, out))
    assert doc.page_count >= 2
    first = doc[0].get_text(flags=0)  # flags=0 expands ligatures
    assert "Preflight report" in first and "Sheetfed offset CMYK" in first and "Errors found" in first
    text = "".join(p.get_text(flags=0) for p in doc)
    assert "Fonts not embedded" in text and "p. 1" in text and "Helvetica" in text
    assert client.post("/api/preflight/report", json={"file_id": fid, "profile_id": "zzz"}).status_code == 404


# ---- production checks, linked fixups and native colour conversion -------------------------------------------


def _press_pdf() -> bytes:
    """RGB text, small rich black, small black that knocks out, and a white box set to overprint."""
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    page = pdf.pages[0]
    page.obj.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                       BaseFont=pikepdf.Name.Helvetica,
                                                       Encoding=pikepdf.Name.WinAnsiEncoding)),
        ExtGState=pikepdf.Dictionary(GS1=pikepdf.Dictionary(Type=pikepdf.Name.ExtGState, OP=True, op=True)))
    page.obj.Contents = pdf.make_stream(
        b"BT /F1 10 Tf 1 0 0 rg 72 700 Td (RGB text) Tj ET\n"
        b"BT /F1 8 Tf 0.6 0.5 0.4 1 k 72 680 Td (Rich black) Tj ET\n"
        b"BT /F1 8 Tf 0 0 0 1 k 72 660 Td (Black small) Tj ET\n"
        b"q /GS1 gs 0 0 0 0 k 100 500 50 50 re f Q\n")
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_catalog_has_production_checks_and_fixups(client):
    body = client.get("/api/preflight/checks").json()
    ids = {c["id"] for c in body["checks"]}
    new = {"text_rgb_or_spot", "rich_black_text", "black_text_not_overprinting", "white_overprint", "image_colorspace",
           "image_16bit", "jpx_used", "icc_version", "lab_used", "transparency_pdfx", "ocg_used",
           "form_transparency_group", "annotations_in_trim", "missing_glyphs", "invalid_fonts", "type1_fonts",
           "postscript_xobjects", "weak_encryption", "pdfa_forbidden_actions", "pdfa_annotation_flags",
           "pdfa_interpolate", "pdfa_file_id", "pdfa_lzw", "pdfa_identification"}
    assert new <= ids and len(new) >= 20 and len(ids) >= 55
    fixups = {f["id"] for f in body["fixups"]}
    assert {"downsample_images", "flatten_transparency", "convert_colors_cmyk", "remove_white_overprint",
            "set_black_text_overprint", "convert_to_pdfx", "remove_embedded_files", "remove_metadata",
            "set_trim_from_media"} <= fixups
    white = next(c for c in body["checks"] if c["id"] == "white_overprint")
    assert white["default_fixups"] == ["remove_white_overprint"]


def test_press_checks_report_page_and_bbox(client):
    fid = upload(client, _press_pdf(), "press.pdf")["file_id"]
    checks = [{"check": c} for c in ("text_rgb_or_spot", "rich_black_text", "black_text_not_overprinting",
                                     "white_overprint", "type1_fonts", "pdfa_identification")]
    data = _run(client, fid, checks=checks)
    for cid, text_y in (("text_rgb_or_spot", 142), ("rich_black_text", 162), ("black_text_not_overprinting", 182)):
        res = _result(data, cid)
        assert res["count"] == 1, (cid, res)
        hit = res["hits"][0]
        assert hit["page"] == 1 and hit["bbox"] == hit["rect"]
        x0, y0, x1, y1 = hit["bbox"]
        assert x0 == pytest.approx(72, abs=1) and y0 < text_y < y1, (cid, hit)
    white = _result(data, "white_overprint")
    assert white["status"] == "fail" and white["hits"][0]["bbox"] == pytest.approx([100, 292, 150, 342], abs=0.5)
    assert _result(data, "type1_fonts")["count"] == 1
    assert _result(data, "pdfa_identification")["status"] == "fail"


def test_overprint_fixups_and_trim_from_media(client):
    fid = upload(client, _press_pdf(), "press.pdf")["file_id"]
    r = client.post("/api/preflight/fix", json={"file_id": fid, "remove_white_overprint": True,
                                                "set_black_text_overprint": True, "black_text_max_size_pt": 9,
                                                "set_trim_from_media": True, "trim_inset_mm": 5})
    assert r.status_code == 200, r.text
    res = r.json()
    fixes = {f["fixup"]: f for f in res["data"]["fixes"]}
    assert fixes["remove_white_overprint"]["changed"] == 1 and fixes["set_black_text_overprint"]["changed"] == 1
    recheck = {x["check"]: x["status"] for x in res["data"]["preflight"]["results"]}
    assert recheck["white_overprint"] == "pass" and recheck["black_text_not_overprinting"] == "pass"
    out = _open(download(client, res["outputs"][0]))
    inset = 5 * 72 / 25.4
    assert out[0].trimbox.x0 == pytest.approx(inset, abs=0.05) and out[0].trimbox.width == pytest.approx(
        595 - 2 * inset, abs=0.05)
    # the rich black text (not pure K) and RGB text keep knocking out
    data = _run(client, res["outputs"][0]["file_id"], checks=[{"check": "rich_black_text"}])
    assert _result(data, "rich_black_text")["count"] == 1


def test_profile_linked_fixups_run_only_for_failing_checks(client):
    fid = upload(client, _press_pdf(), "press.pdf")["file_id"]
    body = {"name": "Linked fixups", "checks": [
        {"check": "white_overprint", "fixups": ["remove_white_overprint"]},
        {"check": "trim_box_missing", "fixups": ["set_trim_from_media"]},
        {"check": "hairlines"},  # passes, so its default fixup must not run
        {"check": "black_text_not_overprinting", "fixups": []},  # failing but nothing linked
    ]}
    r = client.post("/api/preflight/profiles", json=body)
    assert r.status_code == 200, r.text
    prof = r.json()
    assert prof["checks"][2]["fixups"] == ["fix_hairlines"] and prof["checks"][3]["fixups"] == []
    r = client.post("/api/preflight/fix-profile", json={"file_id": fid, "profile_id": prof["id"]})
    assert r.status_code == 200, r.text
    res = r.json()
    assert {x["fixup"] for x in res["data"]["linked"]} == {"remove_white_overprint", "set_trim_from_media"}
    assert {f["fixup"] for f in res["data"]["fixes"]} == {"remove_white_overprint", "set_trim_from_media"}
    after = {x["check"]: x["status"] for x in res["data"]["preflight"]["results"]}
    assert after["white_overprint"] == "pass" and after["trim_box_missing"] == "pass"
    assert after["black_text_not_overprinting"] != "pass"
    bad = {"name": "Bad", "checks": [{"check": "white_overprint", "fixups": ["nope"]}]}
    assert client.post("/api/preflight/profiles", json=bad).status_code == 422
    client.delete(f"/api/preflight/profiles/{prof['id']}")


def test_structural_fixups_embedded_files_metadata_pdfx_and_flatten(client):
    doc = _open(make_pdf(1, "Fixups"))
    doc.embfile_add("notes.txt", b"secret notes")
    doc.set_metadata({"title": "Private", "author": "Someone"})
    doc[0].draw_rect(pymupdf.Rect(100, 300, 300, 400), color=None, fill=(0, 0, 1), fill_opacity=0.4)
    fid = upload(client, doc.tobytes(), "fix.pdf")["file_id"]
    r = client.post("/api/preflight/fix", json={"file_id": fid, "remove_embedded_files": True,
                                                "remove_metadata": True, "flatten_transparency": True,
                                                "convert_to_pdfx": "x-4"})
    assert r.status_code == 200, r.text
    res = r.json()
    fixes = {f["fixup"]: f for f in res["data"]["fixes"]}
    assert fixes["remove_embedded_files"]["changed"] == 1 and fixes["flatten_transparency"]["changed"] == 1
    raw = download(client, res["outputs"][0])
    out = _open(raw)
    assert out.embfile_count() == 0 and "Fixups page 1" in out[0].get_text()
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        assert str(pdf.docinfo["/GTS_PDFXVersion"]) == "PDF/X-4"
        assert pdf.docinfo.get("/Author") is None
        assert str(pdf.Root.OutputIntents[0].S) == "/GTS_PDFX"
        from app.flattener import transparent_pages

        assert transparent_pages(pdf) == []
    recheck = {x["check"]: x["status"] for x in res["data"]["preflight"]["results"]}
    assert recheck["embedded_files"] == "pass" and recheck["transparency"] == "pass"
    assert recheck["output_intent_missing"] == "pass"


def test_downsample_fixup_reuses_optimizer(client):
    from PIL import Image

    img = Image.new("RGB", (1200, 1200), (200, 30, 30))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    doc = _open(make_pdf(1))
    doc[0].insert_image(pymupdf.Rect(72, 200, 216, 344), stream=buf.getvalue())  # 1200 px / 2 in = 600 ppi
    fid = upload(client, doc.tobytes(), "big.pdf")["file_id"]
    r = client.post("/api/preflight/fix", json={"file_id": fid, "downsample_images": True,
                                                "downsample_above_ppi": 450, "downsample_target_ppi": 300})
    assert r.status_code == 200, r.text
    assert next(f for f in r.json()["data"]["fixes"] if f["fixup"] == "downsample_images")["changed"] == 1
    out = _open(download(client, r.json()["outputs"][0]))
    (info,) = out[0].get_images(full=True)
    assert info[2] == 600  # 2 in at 300 ppi


def _rgb_art_pdf() -> bytes:
    from PIL import Image

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.draw_rect(pymupdf.Rect(72, 72, 200, 200), color=None, fill=(1, 0, 0))
    page.insert_text((72, 300), "Black text", fontsize=12, color=(0, 0, 0))
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (0, 128, 255)).save(buf, "PNG")
    page.insert_image(pymupdf.Rect(300, 300, 400, 400), stream=buf.getvalue())
    return doc.tobytes()


def _content(raw: bytes) -> bytes:
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        c = pdf.pages[0].Contents
        return b"".join(x.read_bytes() for x in (c if isinstance(c, pikepdf.Array) else [c]))


def test_convert_colors_native_vector_and_images(client):
    fid = upload(client, _rgb_art_pdf(), "art.pdf")["file_id"]
    r = client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "cmyk", "method": "native",
                                                           "destination": "fogra39"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["method"] == "native" and res["data"]["converted"]["images"] == 1
    raw = download(client, res["outputs"][0])
    content = _content(raw).decode()
    red = next(line for line in content.splitlines() if line.endswith(" k") and not line.startswith("0 0 0 1"))
    c, m, y, k = (float(v) for v in red.split()[:4])
    assert c < 0.1 and m > 0.85 and y > 0.85 and k < 0.1  # the RGB red rectangle is now a CMYK k operator
    assert " rg" not in content and "0 0 0 1 k" in content  # pure black stays 100% K
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        (xo,) = pdf.pages[0].Resources.XObject.values()
        assert xo.ColorSpace == "/DeviceCMYK"
        im = pikepdf.PdfImage(xo).as_pil_image()
        assert im.mode == "CMYK"
        c0, m0, y0, k0 = im.getpixel((5, 5))
        assert c0 > 150 and y0 < 40  # (0, 128, 255) is a cyan-blue
    assert "Black text" in _open(raw)[0].get_text()


def test_convert_colors_native_options(client):
    fid = upload(client, _rgb_art_pdf(), "art.pdf")["file_id"]
    # text excluded: its colour is restored around the text, the rectangle is converted
    r = client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "gray", "method": "native",
                                                           "convert_images": False, "preserve_black": False,
                                                           "intent": "perceptual"})
    assert r.status_code == 200, r.text
    raw = download(client, r.json()["outputs"][0])
    content = _content(raw).decode()
    assert " g\n" in content or content.rstrip().endswith(" g")
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        (xo,) = pdf.pages[0].Resources.XObject.values()
        assert xo.ColorSpace != pikepdf.Name.DeviceGray  # images were not selected
    bad = client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "gray", "method": "native",
                                                             "destination": "fogra39"})
    assert bad.status_code == 422


def test_generated_icc_profiles_load():
    from PIL import Image, ImageCms

    from app.tools import preflight

    cmyk = ImageCms.ImageCmsProfile(io.BytesIO(preflight.generic_cmyk_icc()))
    srgb = ImageCms.createProfile("sRGB")
    t = ImageCms.buildTransform(srgb, cmyk, "RGB", "CMYK", renderingIntent=1)
    c, m, y, k = ImageCms.applyTransform(Image.new("RGB", (1, 1), (255, 0, 0)), t).getpixel((0, 0))
    assert c < 25 and m > 220 and y > 220
    gray = ImageCms.ImageCmsProfile(io.BytesIO(preflight.gray22_icc()))
    g = ImageCms.buildTransform(srgb, gray, "RGB", "L")
    assert 100 < ImageCms.applyTransform(Image.new("RGB", (1, 1), (128, 128, 128)), g).getpixel((0, 0)) < 160


def test_convert_colors_native_shadings_converted_or_rasterised(tmp_path):
    from app.tools import preflight

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(300, 300))
    fn0 = pdf.make_stream(bytes([255, 0, 0, 0, 0, 255]))  # a sampled function: not convertible as vectors
    fn0.FunctionType, fn0.Domain, fn0.Range, fn0.Size, fn0.BitsPerSample = 0, [0, 1], [0, 1, 0, 1, 0, 1], [2], 8
    sampled = pikepdf.Dictionary(ShadingType=2, ColorSpace=pikepdf.Name.DeviceRGB, Coords=[0, 0, 300, 0],
                                 Function=fn0, Extend=[True, True])
    expo = pikepdf.Dictionary(ShadingType=2, ColorSpace=pikepdf.Name.DeviceRGB, Coords=[0, 0, 300, 0],
                              Function=pikepdf.Dictionary(FunctionType=2, Domain=[0, 1], C0=[1, 0, 0], C1=[0, 0, 1],
                                                          N=1))
    pdf.pages[0].obj.Resources = pikepdf.Dictionary(Shading=pikepdf.Dictionary(S0=sampled, S1=expo))
    pdf.pages[0].obj.Contents = pdf.make_stream(b"q 0 0 300 150 re W n /S0 sh Q q 0 150 300 150 re W n /S1 sh Q")
    src = tmp_path / "shade.pdf"
    pdf.save(src)
    data, stats, warnings = preflight.convert_native(src, None, [0], "cmyk", preflight.generic_cmyk_icc())
    assert stats["shadings"] == 1 and stats["shadings_rasterized"] == 1
    assert any("rasterised" in w for w in warnings)
    with pikepdf.open(io.BytesIO(data)) as out:
        res = out.pages[0].Resources
        assert res.Shading.S1.ColorSpace == "/DeviceCMYK" and float(res.Shading.S1.Function.C0[1]) > 0.9
        (img,) = res.XObject.values()
        assert img.ColorSpace == "/DeviceCMYK"
    pix = _open(data)[0].get_pixmap(dpi=36)
    assert pix.pixel(5, 40)[0] > 200 and pix.pixel(5, 120)[0] > 200  # both still start red


def test_convert_colors_rejects_malformed_custom_icc(client):
    fid = upload(client, make_pdf(1, "ICC"), "icc.pdf")["file_id"]
    bad = b"\0" * 16 + b"CMYK" + b"\0" * 16 + b"acsp" + b"\0" * 200
    icc = upload(client, bad, "x.icc")["file_id"]
    r = client.post("/api/preflight/convert-colors", json={"file_id": fid, "target": "cmyk", "method": "native",
                                                           "destination": "custom", "icc_file_id": icc})
    assert r.status_code == 422, r.text
    assert "ICC profile" in r.json()["detail"]


def test_profile_trim_fixup_uses_the_inset_parameter(client):
    fid = upload(client, _press_pdf(), "press.pdf")["file_id"]
    checks = [{"check": "trim_box_missing", "params": {"trim_inset_mm": 4}, "fixups": ["set_trim_from_media"]}]
    r = client.post("/api/preflight/fix-profile", json={"file_id": fid, "checks": checks})
    assert r.status_code == 200, r.text
    res = r.json()
    fix = next(f for f in res["data"]["fixes"] if f["fixup"] == "set_trim_from_media")
    assert "4 mm" in fix["detail"]
    out = _open(download(client, res["outputs"][0]))
    assert out[0].trimbox.x0 == pytest.approx(4 * 72 / 25.4, abs=0.05)
