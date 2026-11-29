"""PDF standards: compliance checker, PDF/X output, PDF/UA and PDF/E declaration, output intents."""

from __future__ import annotations

import io
import struct

import pikepdf
import pymupdf
import pytest

from app.tools import standards as st

from .conftest import download, make_pdf, upload, wait_job

GS_PRESENT = st.ghostscript_binary() is not None


# ---- fixtures ---------------------------------------------------------------------------------


def _embedded_font_pdf(color=(0.8, 0.0, 0.0), title: str = "Archive copy") -> bytes:
    """One page whose only font is embedded (the Nimbus Roman buffer shipped with PyMuPDF)."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_font(fontname="F1", fontbuffer=pymupdf.Font("tiro").buffer)
    page.insert_text((72, 72), "Archived with Folio", fontname="F1", fontsize=14, color=color)
    doc.set_metadata({"title": title, "author": "Ada Lovelace"})
    data = doc.tobytes()
    doc.close()
    return data


def _pdfa2b_pdf() -> bytes:
    """A PDF/A-2b candidate: embedded font, sRGB output intent, XMP with pdfaid kept in sync with Info."""
    pdf = pikepdf.open(io.BytesIO(_embedded_font_pdf()))
    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        meta["pdfaid:part"] = "2"
        meta["pdfaid:conformance"] = "B"
    prof, ident = st.resolve_intent("sRGB")
    st.set_output_intents(pdf, prof, ident, ["GTS_PDFA1"])
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _tagged_pdf(*, alt: bool = True, headings=("H1", "H2"), table_th: bool = True) -> bytes:
    """A tagged PDF: every content operator inside marked content, a structure tree with headings,
    a figure and a table, /Lang and /StructParents."""
    base = pikepdf.open(io.BytesIO(_embedded_font_pdf(color=(0, 0, 0))))
    page = base.pages[0]
    page.contents_coalesce()
    body = page.obj.Contents.read_bytes()
    page.obj.Contents = base.make_stream(
        b"/P <</MCID 0>> BDC\n" + body + b"\nEMC\n/Artifact BMC 0 0 1 rg 0 0 5 5 re f EMC\n"
    )
    page.obj.StructParents = 0

    root = base.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot))
    doc_el = base.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Document, P=root))
    kids = []
    for h in headings:
        kids.append(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name("/" + h), P=doc_el))
    para = pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.P, P=doc_el, Pg=page.obj, K=0)
    kids.append(para)
    fig = pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Figure, P=doc_el)
    if alt:
        fig.Alt = pikepdf.String("A red square")
    kids.append(fig)
    cell = pikepdf.Name.TH if table_th else pikepdf.Name.TD
    tr = pikepdf.Dictionary(
        Type=pikepdf.Name.StructElem,
        S=pikepdf.Name.TR,
        K=pikepdf.Array([pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=cell)]),
    )
    kids.append(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Table, P=doc_el, K=pikepdf.Array([tr])))
    doc_el.K = pikepdf.Array([base.make_indirect(k) for k in kids])
    root.K = doc_el
    root.ParentTree = pikepdf.Dictionary(Nums=pikepdf.Array([0, pikepdf.Array([doc_el.K[len(headings)]])]))
    base.Root.StructTreeRoot = root
    base.Root.MarkInfo = pikepdf.Dictionary(Marked=True)
    base.Root.Lang = pikepdf.String("en-US")
    buf = io.BytesIO()
    base.save(buf)
    return buf.getvalue()


def _with_javascript(data: bytes) -> bytes:
    pdf = pikepdf.open(io.BytesIO(data))
    pdf.Root.OpenAction = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.Action, S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)"))
    )
    launch = pikepdf.Dictionary(S=pikepdf.Name.Launch, F=pikepdf.String("calc.exe"))
    pdf.pages[0].obj.Annots = pdf.make_indirect(
        pikepdf.Array(
            [
                pdf.make_indirect(
                    pikepdf.Dictionary(
                        Type=pikepdf.Name.Annot,
                        Subtype=pikepdf.Name.Link,
                        Rect=pikepdf.Array([10, 10, 50, 50]),
                        F=4,
                        A=launch,
                    )
                )
            ]
        )
    )
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _fake_cmyk_icc() -> bytes:
    """A structurally valid ICC header (output class, CMYK, Lab PCS) with an empty tag table."""
    header = bytearray(128)
    header[4:8] = b"lcms"
    header[8:12] = bytes([2, 0x10, 0, 0])
    header[12:16] = b"prtr"
    header[16:20] = b"CMYK"
    header[20:24] = b"Lab "
    header[36:40] = b"acsp"
    body = bytes(header) + struct.pack(">I", 0)
    return struct.pack(">I", len(body)) + body[4:]


def _rule(data: dict, standard: str, rule_id: str) -> dict:
    hits = [r for r in data["rules"] if r["standard"] == standard and r["id"] == rule_id]
    assert hits, f"no rule {standard}:{rule_id} in {[(r['standard'], r['id']) for r in data['rules']]}"
    return hits[0]


def _xmp(pdf_bytes: bytes) -> dict:
    with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
        return dict(pdf.open_metadata())


@pytest.fixture(autouse=True)
def _no_verapdf(monkeypatch):
    """Keep results deterministic: tests that want veraPDF patch it in explicitly."""
    monkeypatch.setattr(st, "verapdf_binary", lambda: None)


# ---- check ------------------------------------------------------------------------------------


def test_check_plain_pdf_flags_fonts_and_output_intent(client):
    doc = pymupdf.open("pdf", make_pdf(1))
    doc[0].insert_text((72, 200), "Red text", color=(1, 0, 0))
    f = upload(client, doc.tobytes())
    r = client.post("/api/standards/check", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    body = r.json()
    data = body["data"]
    assert data["claimed"] == []
    assert data["checked_against"] == ["PDF/A-2b", "PDF/X-4", "PDF/UA-1"]
    assert data["compliant"] is False
    assert any("claims no PDF standard" in w for w in body["warnings"])
    fonts = _rule(data, "pdfa-2b", "fonts-embedded")
    assert fonts["status"] == "fail" and any("Helvetica" in h for h in fonts["hits"])
    oi = _rule(data, "pdfa-2b", "output-intent")
    assert oi["status"] == "fail" and "DeviceRGB" in oi["hits"]
    assert _rule(data, "pdfx-4", "output-intent")["status"] == "fail"
    assert _rule(data, "pdfx-4", "page-boxes")["status"] == "fail"
    assert _rule(data, "pdfx-4", "trapped")["status"] == "fail"
    assert _rule(data, "pdfua-1", "tagged")["status"] == "fail"
    assert all(r["source"] == "folio" for r in data["rules"])
    assert data["verapdf"]["available"] is False


def test_check_pdfa_fixture_passes(client):
    f = upload(client, _pdfa2b_pdf())
    r = client.post("/api/standards/check", json={"file_id": f["file_id"], "standard": "auto"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["claimed"] == ["PDF/A-2b"]
    assert data["checked_against"] == ["PDF/A-2b"]
    failed = [x for x in data["rules"] if x["status"] == "fail"]
    assert data["compliant"] is True, failed
    for rule in ("identification", "fonts-embedded", "output-intent", "xmp-metadata", "info-xmp-consistent",
                 "document-id", "javascript", "lzw", "file-header"):  # fmt: skip
        assert _rule(data, "pdfa-2b", rule)["status"] == "pass", rule
    assert data["output_intents"][0]["subtype"] == "GTS_PDFA1"
    assert data["output_intents"][0]["profile_components"] == 3


def test_check_explicit_standard_reports_wrong_claim_and_transparency(client):
    pdf = pikepdf.open(io.BytesIO(_pdfa2b_pdf()))
    pdf.pages[0].obj.Resources.ExtGState = pikepdf.Dictionary(
        GS1=pikepdf.Dictionary(Type=pikepdf.Name.ExtGState, ca=0.5)
    )
    buf = io.BytesIO()
    pdf.save(buf)
    f = upload(client, buf.getvalue())
    data = client.post("/api/standards/check", json={"file_id": f["file_id"], "standard": "pdfa-1b"}).json()["data"]
    assert data["checked_against"] == ["PDF/A-1b"]
    assert _rule(data, "pdfa-1b", "identification")["status"] == "fail"
    assert _rule(data, "pdfa-1b", "transparency")["status"] == "fail"
    assert _rule(data, "pdfa-1b", "pdf-version")["status"] == "fail"  # PyMuPDF writes 1.7
    # PDF/A-2 allows transparency
    data2 = client.post("/api/standards/check", json={"file_id": f["file_id"], "standard": "pdfa-2b"}).json()["data"]
    assert data2["compliant"] is True
    assert not [r for r in data2["rules"] if r["id"] == "transparency"]


def test_check_flags_javascript_and_launch(client):
    f = upload(client, _with_javascript(_pdfa2b_pdf()))
    data = client.post("/api/standards/check", json={"file_id": f["file_id"]}).json()["data"]
    assert data["compliant"] is False
    assert _rule(data, "pdfa-2b", "javascript")["status"] == "fail"
    actions = _rule(data, "pdfa-2b", "forbidden-actions")
    assert actions["status"] == "fail" and any("Launch" in h for h in actions["hits"])


def test_check_pdfx_boxes_and_annotations(client):
    pdf = pikepdf.open(io.BytesIO(_embedded_font_pdf()))
    page = pdf.pages[0].obj
    page.TrimBox = pikepdf.Array([20, 20, 575, 822])
    page.BleedBox = pikepdf.Array([-10, -10, 605, 852])  # larger than the MediaBox
    page.Annots = pikepdf.Array(
        [pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Square, Rect=[100, 100, 200, 200], F=4)]
    )
    buf = io.BytesIO()
    pdf.save(buf)
    f = upload(client, buf.getvalue())
    data = client.post("/api/standards/check", json={"file_id": f["file_id"], "standard": "pdfx-4"}).json()["data"]
    assert _rule(data, "pdfx-4", "page-boxes")["status"] == "pass"
    nest = _rule(data, "pdfx-4", "box-nesting")
    assert nest["status"] == "fail" and any("BleedBox outside MediaBox" in h for h in nest["hits"])
    assert _rule(data, "pdfx-4", "annotations")["status"] == "fail"


def test_check_pdfua_structure_rules(client):
    good = upload(client, _tagged_pdf())
    data = client.post("/api/standards/check", json={"file_id": good["file_id"], "standard": "pdfua-1"}).json()["data"]
    for rule in ("tagged", "struct-tree", "lang", "untagged-content", "figures-alt", "headings", "tables",
                 "fonts-embedded"):  # fmt: skip
        assert _rule(data, "pdfua-1", rule)["status"] == "pass", (rule, _rule(data, "pdfua-1", rule))
    bad = upload(client, _tagged_pdf(alt=False, headings=("H1", "H3"), table_th=False))
    data = client.post("/api/standards/check", json={"file_id": bad["file_id"], "standard": "pdfua-1"}).json()["data"]
    assert _rule(data, "pdfua-1", "figures-alt")["status"] == "fail"
    heads = _rule(data, "pdfua-1", "headings")
    assert heads["status"] == "fail" and "H1 followed by H3" in heads["hits"]
    assert _rule(data, "pdfua-1", "tables")["status"] == "fail"


def test_check_merges_verapdf_report(client, monkeypatch):
    import subprocess

    report = {
        "report": {
            "jobs": [
                {
                    "validationResult": [
                        {
                            "compliant": False,
                            "profileName": "PDF/A-2B validation profile",
                            "details": {
                                "ruleSummaries": [
                                    {
                                        "ruleStatus": "FAILED",
                                        "specification": "ISO 19005-2:2011",
                                        "clause": "6.2.11.4.1",
                                        "testNumber": 1,
                                        "failedChecks": 2,
                                        "description": "The font programs for all fonts shall be embedded",
                                        "checks": [{"context": "root/document[0]/pages[0]/fonts[0]"}],
                                    }
                                ]
                            },
                        }
                    ]
                }
            ]
        }
    }
    calls = []

    def fake_run(cmd, timeout=600, cwd=None):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout="INFO noise\n" + __import__("json").dumps(report), stderr="")

    monkeypatch.setattr(st, "verapdf_binary", lambda: "verapdf")
    monkeypatch.setattr(st, "run", fake_run)
    f = upload(client, _pdfa2b_pdf())
    data = client.post("/api/standards/check", json={"file_id": f["file_id"]}).json()["data"]
    assert calls and calls[0][:5] == ["verapdf", "--format", "json", "--flavour", "2b"]
    vera = [r for r in data["rules"] if r["source"] == "verapdf"]
    assert {r["id"] for r in vera} == {"verapdf", "6.2.11.4.1-1"}
    assert data["summary"][0]["source"] == "verapdf"
    assert data["compliant"] is False  # veraPDF is authoritative
    assert data["verapdf"]["available"] is True


def test_check_errors(client):
    r = client.post("/api/standards/check", json={"file_id": "0" * 32})
    assert r.status_code == 404
    f = upload(client, make_pdf(1))
    r = client.post("/api/standards/check", json={"file_id": f["file_id"], "standard": "pdfz-9"})
    assert r.status_code == 422
    txt = upload(client, b"hello", name="notes.txt", ctype="text/plain")
    assert client.post("/api/standards/check", json={"file_id": txt["file_id"]}).status_code == 400
    doc = pymupdf.open("pdf", make_pdf(1))
    locked = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    lf = upload(client, locked)
    assert client.post("/api/standards/check", json={"file_id": lf["file_id"]}).status_code == 401
    ok = client.post("/api/standards/check", json={"file_id": lf["file_id"], "password": "u", "standard": "pdfx-4"})
    assert ok.status_code == 200
    assert _rule(ok.json()["data"], "pdfx-4", "encryption")["status"] == "fail"


# ---- PDF/X ------------------------------------------------------------------------------------


def test_pdfx_without_ghostscript_returns_501(client, monkeypatch):
    monkeypatch.setattr(st, "ghostscript_binary", lambda: None)
    f = upload(client, make_pdf(1))
    r = client.post("/api/standards/pdfx", json={"file_id": f["file_id"], "flavor": "x-3", "output_intent": "sRGB"})
    assert r.status_code == 501
    detail = r.json()["detail"]
    assert "Ghostscript" in detail and "FOLIO_GS_BIN" in detail and "PDF/X-4 works without it" in detail


def _x4_source() -> bytes:
    """Helvetica text (not embedded), document JavaScript, a hidden note, a link and a form field."""
    doc = pymupdf.open("pdf", make_pdf(2))
    page = doc[0]
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.field_name = "name"
    w.field_value = "Ada"
    w.rect = pymupdf.Rect(72, 300, 272, 320)
    page.add_widget(w)
    note = page.add_text_annot((400, 400), "internal note")
    note.set_flags(0)  # not printing
    note.update()
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 60, 200, 80), "uri": "https://example.com"})
    data = doc.tobytes()
    doc.close()
    pdf = pikepdf.open(io.BytesIO(data))
    pdf.Root.OpenAction = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.Action, S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)"))
    )
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_pdfx4_native_pipeline_without_ghostscript(client, monkeypatch):
    monkeypatch.setattr(st, "ghostscript_binary", lambda: None)
    src = _x4_source()
    f = upload(client, src, name="flyer.pdf")
    r = client.post(
        "/api/standards/pdfx",
        json={"file_id": f["file_id"], "flavor": "x-4", "output_intent": "sRGB", "title": "Flyer", "bleed_mm": 3},
    )
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json(), timeout=120)
    assert job["state"] == "done", job
    res = job["result"]
    data = res["data"]
    assert data["engine"] == "native" and data["pdfx_version"] == "PDF/X-4"
    failed = [x for x in data["rules"] if x["status"] == "fail"]
    assert data["compliant"] is True, failed
    for rule in ("identification", "fonts-embedded", "output-intent", "page-boxes", "box-nesting", "trapped",
                 "javascript", "annotations", "metadata", "pdf-version"):  # fmt: skip
        assert _rule(data, "pdfx-4", rule)["status"] == "pass", (rule, _rule(data, "pdfx-4", rule))
    assert any("JavaScript" in w for w in res["warnings"]) and any("Embedded" in w for w in res["warnings"])
    out = download(client, res["outputs"][0])
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert pdf.pdf_version == "1.6" and "/AcroForm" not in pdf.Root and "/OpenAction" not in pdf.Root
        page = pdf.pages[0].obj
        trim, bleed = [float(v) for v in page.TrimBox], [float(v) for v in page.BleedBox]
        assert bleed[0] <= trim[0] and bleed[2] >= trim[2]
        subs = [str(a.Subtype) for a in page.get("/Annots", [])]
        assert "/Text" not in subs and "/Widget" not in subs  # hidden note removed, field flattened
        link = next(a for a in page.Annots if str(a.Subtype) == "/Link")
        assert not int(link.get("/F", 0)) & 4  # links never print
        assert str(pdf.Root.OutputIntents[0].S) == "/GTS_PDFX"
        assert pdf.open_metadata()["pdfxid:GTS_PDFXVersion"] == "PDF/X-4"
    doc = pymupdf.open("pdf", out)
    assert "Ada" in doc[0].get_text() and "quick brown fox" in doc[0].get_text()  # flattened field value kept
    fonts = doc[0].get_fonts()
    assert fonts and all(f[1] != "n/a" for f in fonts)  # every font has a font program
    doc.close()


def test_pdfx4_native_refuses_fonts_it_cannot_embed(client, monkeypatch):
    monkeypatch.setattr(st, "ghostscript_binary", lambda: "gs")  # prefer_native forces the pikepdf path
    pdf = pikepdf.open(io.BytesIO(make_pdf(1)))
    for f in pdf.pages[0].obj.Resources.Font.values():
        f.Subtype = pikepdf.Name.TrueType
        f.BaseFont = pikepdf.Name("/Verdana")
    buf = io.BytesIO()
    pdf.save(buf)
    f = upload(client, buf.getvalue())
    r = client.post("/api/standards/pdfx", json={"file_id": f["file_id"], "flavor": "x-4", "prefer_native": True})
    assert r.status_code == 422 and "Verdana" in r.json()["detail"]


def test_embed_standard_fonts_keeps_rendering():
    src = make_pdf(1)
    pdf = pikepdf.open(io.BytesIO(src))
    embedded, missing = st.embed_standard_fonts(pdf)
    assert embedded == ["Helvetica"] and missing == []
    buf = io.BytesIO()
    pdf.save(buf)
    a = pymupdf.open("pdf", src)[0].get_pixmap(dpi=50).samples
    b = pymupdf.open("pdf", buf.getvalue())[0].get_pixmap(dpi=50).samples
    diff = sum(1 for x, y in zip(a, b, strict=True) if abs(x - y) > 64)
    assert diff < len(a) * 0.01


def test_pdfx_validates_output_intent(client, monkeypatch, tmp_path):
    monkeypatch.setattr(st.std_settings, "icc_dir", "")
    f = upload(client, make_pdf(1))
    r = client.post("/api/standards/pdfx", json={"file_id": f["file_id"], "flavor": "x-1a", "output_intent": "sRGB"})
    assert r.status_code == 400 and "CMYK" in r.json()["detail"]
    r = client.post("/api/standards/pdfx", json={"file_id": f["file_id"], "output_intent": "FOGRA39"})
    assert r.status_code == 400
    assert "FOLIO_ICC_DIR" in r.json()["detail"] and "sRGB" in r.json()["detail"]
    r = client.post("/api/standards/pdfx", json={"file_id": f["file_id"], "output_intent": "custom"})
    assert r.status_code == 400
    bogus = upload(client, b"not a profile" * 20, name="x.icc", ctype="application/vnd.iccprofile")
    r = client.post(
        "/api/standards/pdfx",
        json={"file_id": f["file_id"], "output_intent": "custom", "icc_file_id": bogus["file_id"]},
    )
    assert r.status_code == 400 and "ICC" in r.json()["detail"]


def test_apply_pdfx_writes_identification(tmp_path):
    src = tmp_path / "in.pdf"
    src.write_bytes(_pdfa2b_pdf())
    prof, ident = st.resolve_intent("sRGB")
    out = tmp_path / "x4.pdf"
    warnings = st.apply_pdfx(src, out, "x-4", prof, ident, "Print run", trapped=False)
    assert any("TrimBox" in w for w in warnings)
    an = st.open_analysis(out)
    try:
        data, _ = st.check_document(an, "pdfx-4", use_verapdf=False)
        assert an.version == "1.6"
    finally:
        an.close()
    for rule in ("identification", "output-intent", "page-boxes", "trapped", "metadata", "fonts-embedded", "colors"):
        assert _rule(data, "pdfx-4", rule)["status"] == "pass", (rule, _rule(data, "pdfx-4", rule))
    assert data["compliant"] is True
    with pikepdf.open(out) as pdf:
        assert str(pdf.docinfo["/GTS_PDFXVersion"]) == "PDF/X-4"
        assert pdf.docinfo["/Trapped"] == pikepdf.Name("/False")
        assert "/TrimBox" in pdf.pages[0].obj
        kinds = sorted(str(oi.S) for oi in pdf.Root.OutputIntents)
        assert kinds == ["/GTS_PDFA1", "/GTS_PDFX"]  # PDF/A claim kept, one shared profile
        assert pdf.Root.OutputIntents[0].DestOutputProfile.objgen == pdf.Root.OutputIntents[1].DestOutputProfile.objgen
        assert pdf.open_metadata()["pdfxid:GTS_PDFXVersion"] == "PDF/X-4"

    # X-3 forces PDF 1.4 without object streams and uses the Info key for identification
    out3 = tmp_path / "x3.pdf"
    st.apply_pdfx(src, out3, "x-3", prof, ident, None, trapped=True)
    an = st.open_analysis(out3)
    try:
        data3, _ = st.check_document(an, "pdfx-3", use_verapdf=False)
    finally:
        an.close()
    assert data3["pdf_version"] == "1.4"
    assert _rule(data3, "pdfx-3", "identification")["status"] == "pass"
    assert _rule(data3, "pdfx-3", "trapped")["status"] == "pass"


def test_pdfx_job_flow_with_stubbed_ghostscript(client, monkeypatch):
    """The whole job (def file, gs call, pikepdf finishing, re-check) with gs replaced by a copy."""
    import shutil
    import subprocess

    seen: list[list[str]] = []

    def fake_gs(cmd, timeout=600, cwd=None):
        seen.append(cmd)
        out = next(c.split("=", 1)[1] for c in cmd if c.startswith("-sOutputFile="))
        shutil.copyfile(cmd[-1], out)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(st, "ghostscript_binary", lambda: "gs")
    monkeypatch.setattr(st, "run", fake_gs)
    f = upload(client, _embedded_font_pdf(), name="poster.pdf")
    r = client.post(
        "/api/standards/pdfx",
        json={"file_id": f["file_id"], "flavor": "x-3", "output_intent": "sRGB", "title": "Poster", "trapped": True},
    )
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json())
    assert job["state"] == "done", job
    res = job["result"]
    assert seen and "-dPDFX" in seen[0] and "-sColorConversionStrategy=RGB" in seen[0]
    assert res["outputs"][0]["name"] == "poster-pdfx3.pdf"
    data = res["data"]
    assert data["pdfx_version"] == "PDF/X-3:2003"
    assert data["checked_against"] == ["PDF/X-3"]
    for rule in ("identification", "pdf-version", "output-intent", "page-boxes", "trapped", "fonts-embedded"):
        assert _rule(data, "pdfx-3", rule)["status"] == "pass", (rule, _rule(data, "pdfx-3", rule))
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        assert pdf.pdf_version == "1.4"
        assert pdf.docinfo["/Trapped"] == pikepdf.Name("/True")
        assert str(pdf.docinfo["/Title"]) == "Poster"


def test_pdfx_ghostscript_def_file():
    prof, ident = st.resolve_intent("sRGB")
    from pathlib import Path

    ps = st.pdfx_def_ps(Path("C:/icc/out (1).icc"), prof, ident, "x-3", "Ünïcode title", True)
    assert "/GTS_PDFXVersion (PDF/X-3:2003)" in ps
    assert "/ICCProfile (C:/icc/out \\(1\\).icc) def" in ps
    assert "<FEFF" in ps and "/Trapped /True" in ps
    cmd = st.ghostscript_pdfx_cmd("gs", Path("a.pdf"), Path("b.pdf"), Path("d.ps"), Path("/t/o.icc"), "x-1a", prof,
                                  True, None)  # fmt: skip
    assert "-dPDFX" in cmd and "-sColorConversionStrategy=CMYK" in cmd and "-dHaveTransparency=false" in cmd
    cmd4 = st.ghostscript_pdfx_cmd("gs", Path("a.pdf"), Path("b.pdf"), Path("d.ps"), Path("/t/o.icc"), "x-4", prof,
                                   False, None)  # fmt: skip
    assert "-dPDFX" not in cmd4 and "-dCompatibilityLevel=1.6" in cmd4 and "d.ps" not in cmd4


@pytest.mark.skipif(not GS_PRESENT, reason="Ghostscript is not installed")
def test_pdfx_conversion_with_ghostscript(client):
    f = upload(client, make_pdf(2))
    r = client.post(
        "/api/standards/pdfx",
        json={"file_id": f["file_id"], "flavor": "x-4", "output_intent": "sRGB", "title": "Print"},
    )
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json(), timeout=300)
    assert job["state"] == "done", job
    res = job["result"]
    assert res["data"]["pdfx_version"] == "PDF/X-4"
    assert _rule(res["data"], "pdfx-4", "identification")["status"] == "pass"
    assert _rule(res["data"], "pdfx-4", "fonts-embedded")["status"] == "pass"
    out = download(client, res["outputs"][0])
    assert _xmp(out)[st._q("pdfxid:GTS_PDFXVersion")] == "PDF/X-4"


# ---- PDF/UA declaration -----------------------------------------------------------------------


def test_declare_pdfua_on_tagged_document(client):
    f = upload(client, _tagged_pdf())
    r = client.post("/api/standards/pdfua/declare", json={"file_id": f["file_id"], "title": "Annual report",
                                                          "lang": "en-GB"})  # fmt: skip
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["data"]["compliant"] is True
    assert body["data"]["lang"] == "en-GB"
    out = download(client, body["outputs"][0])
    xmp = _xmp(out)
    assert xmp[st._q("pdfuaid:part")] == "1"
    assert xmp[st._q("dc:title")] == "Annual report"
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert str(pdf.Root.Lang) == "en-GB"
        assert bool(pdf.Root.ViewerPreferences.DisplayDocTitle) is True
        assert str(pdf.docinfo.Title) == "Annual report"
    # and the checker now sees the claim
    f2 = upload(client, out)
    data = client.post("/api/standards/check", json={"file_id": f2["file_id"]}).json()["data"]
    assert data["claimed"] == ["PDF/UA-1"]
    assert data["compliant"] is True, [x for x in data["rules"] if x["status"] == "fail"]


def test_declare_pdfua_refuses_untagged_unless_forced(client):
    f = upload(client, make_pdf(1))
    r = client.post("/api/standards/pdfua/declare", json={"file_id": f["file_id"], "title": "T", "lang": "en"})
    assert r.status_code == 422
    assert "tagged" in r.json()["detail"]
    r = client.post("/api/standards/pdfua/declare", json={"file_id": f["file_id"], "lang": "en-US", "force": True})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["compliant"] is False
    assert any("force" in w for w in r.json()["warnings"])
    assert _xmp(download(client, r.json()["outputs"][0]))[st._q("pdfuaid:part")] == "1"
    bad = client.post(
        "/api/standards/pdfua/declare", json={"file_id": f["file_id"], "lang": "english!!", "force": True}
    )
    assert bad.status_code == 400


# ---- PDF/E declaration ------------------------------------------------------------------------


def test_declare_pdfe(client):
    f = upload(client, _embedded_font_pdf())
    r = client.post("/api/standards/pdfe/declare", json={"file_id": f["file_id"], "title": "Drawing 42"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["data"]["declared"] == "PDF/E-1"
    assert any("1.6" in w for w in body["warnings"])
    out = download(client, body["outputs"][0])
    assert out.startswith(b"%PDF-1.6")
    assert _xmp(out)[st._q("pdfe:ISO_PDFEVersion")] == "PDF/E-1"
    f2 = upload(client, out)
    data = client.post("/api/standards/check", json={"file_id": f2["file_id"]}).json()["data"]
    assert "PDF/E-1" in data["claimed"]
    assert _rule(data, "pdfe-1", "identification")["status"] == "pass"
    assert _rule(data, "pdfe-1", "pdf-version")["status"] == "pass"


def test_declare_pdfe_refuses_javascript(client):
    f = upload(client, _with_javascript(_embedded_font_pdf()))
    r = client.post("/api/standards/pdfe/declare", json={"file_id": f["file_id"]})
    assert r.status_code == 422 and "javascript" in r.json()["detail"]
    r = client.post("/api/standards/pdfe/declare", json={"file_id": f["file_id"], "force": True})
    assert r.status_code == 200 and r.json()["data"]["compliant"] is False


# ---- output intents ---------------------------------------------------------------------------


def test_output_intent_srgb_and_listing(client):
    f = upload(client, make_pdf(1))
    empty = client.get(f"/api/standards/output-intents/{f['file_id']}")
    assert empty.status_code == 200 and empty.json()["data"]["count"] == 0
    r = client.post("/api/standards/output-intent", json={"file_id": f["file_id"], "profile": "sRGB"})
    assert r.status_code == 200, r.text
    out = r.json()["outputs"][0]
    listing = client.get(f"/api/standards/output-intents/{out['file_id']}").json()["data"]
    assert listing["count"] == 2
    assert {i["subtype"] for i in listing["output_intents"]} == {"GTS_PDFA1", "GTS_PDFX"}
    first = listing["output_intents"][0]
    assert first["has_profile"] and first["profile_components"] == 3 and first["profile_color_space"] == "RGB"
    assert first["output_condition_identifier"] == "sRGB IEC61966-2.1"
    with pikepdf.open(io.BytesIO(download(client, out))) as pdf:
        a, b = pdf.Root.OutputIntents
        assert a.DestOutputProfile.objgen == b.DestOutputProfile.objgen
    assert client.get(f"/api/standards/output-intents/{'1' * 32}").status_code == 404


def test_output_intent_custom_icc_and_icc_dir(client, monkeypatch, tmp_path):
    f = upload(client, make_pdf(1))
    icc = upload(client, _fake_cmyk_icc(), name="press.icc", ctype="application/vnd.iccprofile")
    r = client.post(
        "/api/standards/output-intent",
        json={"file_id": f["file_id"], "profile": "custom", "icc_file_id": icc["file_id"], "subtype": "GTS_PDFX",
              "identifier": "My Press 2026", "condition": "Uncoated house stock"},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    intents = r.json()["data"]["output_intents"]
    assert len(intents) == 1
    assert intents[0]["subtype"] == "GTS_PDFX" and intents[0]["profile_components"] == 4
    assert intents[0]["output_condition_identifier"] == "My Press 2026"

    monkeypatch.setattr(st.std_settings, "icc_dir", "")
    r = client.post("/api/standards/output-intent", json={"file_id": f["file_id"], "profile": "SWOP"})
    assert r.status_code == 400 and "FOLIO_ICC_DIR" in r.json()["detail"]
    (tmp_path / "USWebCoatedSWOP.icc").write_bytes(_fake_cmyk_icc())
    monkeypatch.setattr(st.std_settings, "icc_dir", str(tmp_path))
    r = client.post("/api/standards/output-intent", json={"file_id": f["file_id"], "profile": "SWOP",
                                                          "subtype": "GTS_PDFA1"})  # fmt: skip
    assert r.status_code == 200, r.text
    oi = r.json()["data"]["output_intents"][0]
    assert oi["output_condition_identifier"] == "CGATS TR 001" and oi["profile_color_space"] == "CMYK"
    bad = client.post("/api/standards/output-intent", json={"file_id": f["file_id"], "profile": "Wide-Gamut"})
    assert bad.status_code == 400


def test_parse_icc_rejects_non_profiles():
    with pytest.raises(ValueError):
        st.parse_icc(b"\x00" * 200)
    prof = st.parse_icc(_fake_cmyk_icc())
    assert (prof.n, prof.color_space, prof.device_class) == (4, "CMYK", "prtr")
    assert st.srgb_profile().n == 3


# ---- PDF/E conversion -------------------------------------------------------------------------


def _pdfe_source() -> bytes:
    """JavaScript, a Launch link, a Screen annotation carrying a movie file and a PRC 3D annotation,
    encrypted with a user password."""
    pdf = pikepdf.open(io.BytesIO(_with_javascript(make_pdf(1))))
    page = pdf.pages[0].obj
    movie = pdf.make_stream(b"FAKEMOVIE" * 50)
    movie.Type = pikepdf.Name.EmbeddedFile
    spec = pikepdf.Dictionary(Type=pikepdf.Name.Filespec, F=pikepdf.String("clip.mp4"), UF=pikepdf.String("clip.mp4"),
                              EF=pikepdf.Dictionary(F=movie))  # fmt: skip
    rendition = pikepdf.Dictionary(S=pikepdf.Name.MR, C=pikepdf.Dictionary(S=pikepdf.Name.MCD, D=spec))
    screen = pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Screen, Rect=[100, 400, 300, 550], F=4,
                                A=pikepdf.Dictionary(S=pikepdf.Name.Rendition, R=rendition, OP=0))  # fmt: skip
    prc = pdf.make_stream(b"PRC" + b"\x00" * 64)
    prc.Type, prc.Subtype = pikepdf.Name("/3D"), pikepdf.Name.PRC
    three_d = pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name("/3D"), Rect=[300, 400, 500, 550],
                                 F=4, **{"/3DD": prc})  # fmt: skip
    page.Annots.append(pdf.make_indirect(screen))
    page.Annots.append(pdf.make_indirect(three_d))
    buf = io.BytesIO()
    pdf.save(buf, encryption=pikepdf.Encryption(user="u", owner="o"))
    return buf.getvalue()


def test_pdf_to_pdfe_native(client):
    f = upload(client, _pdfe_source(), name="drawing.pdf")
    assert client.post("/api/standards/pdfe", json={"file_id": f["file_id"]}).status_code == 401
    r = client.post("/api/standards/pdfe", json={"file_id": f["file_id"], "password": "u", "title": "Drawing A-1"})
    assert r.status_code == 200, r.text
    body = r.json()
    data = body["data"]
    failed = [x for x in data["rules"] if x["status"] == "fail"]
    assert data["compliant"] is True, failed
    assert data["pdf_version"] == "1.6" and data["multimedia_removed"] == 2 and data["files_attached"] == 2
    for rule in ("identification", "javascript", "forbidden-actions", "fonts-embedded", "xmp-metadata", "pdf-version"):
        assert _rule(data, "pdfe-1", rule)["status"] == "pass", rule
    assert any("Encryption removed" in w for w in body["warnings"])
    out = download(client, body["outputs"][0])
    assert out.startswith(b"%PDF-1.6")
    with pikepdf.open(io.BytesIO(out)) as pdf:
        assert not pdf.is_encrypted
        assert sorted(pdf.attachments.keys()) == ["clip.mp4", "model-p1.prc"]
        assert pdf.attachments["clip.mp4"].get_file().read_bytes() == b"FAKEMOVIE" * 50
        subs = [str(a.Subtype) for a in pdf.pages[0].obj.Annots]
        assert "/Screen" not in subs and "/3D" not in subs and "/Link" in subs
        assert "/A" not in pdf.pages[0].obj.Annots[0]  # the Launch action is gone, the link stays
    assert _xmp(out)[st._q("pdfe:ISO_PDFEVersion")] == "PDF/E-1"
    body = {"file_id": f["file_id"], "password": "u", "multimedia": "remove"}
    removed = client.post("/api/standards/pdfe", json=body)
    assert removed.status_code == 200 and removed.json()["data"]["files_attached"] == 0


# ---- newer standards: identification and declaration ----------------------------------------


@pytest.mark.parametrize(
    ("std", "label", "source"),
    [
        ("pdfa-4", "PDF/A-4", "font"),
        ("pdfa-4f", "PDF/A-4f", "font"),
        ("pdfa-4e", "PDF/A-4e", "font"),
        ("pdfua-2", "PDF/UA-2", "tagged"),
        ("pdfx-4p", "PDF/X-4p", "font"),
        ("pdfx-5g", "PDF/X-5g", "font"),
        ("pdfx-5n", "PDF/X-5n", "font"),
        ("pdfx-6", "PDF/X-6", "font"),
    ],
)
def test_declare_and_identify_new_standards(client, std, label, source):
    src = _tagged_pdf() if source == "tagged" else _embedded_font_pdf()
    f = upload(client, src)
    body = {"file_id": f["file_id"], "standard": std, "title": "Spec sheet", "lang": "en-US"}
    if std in ("pdfx-4p", "pdfx-5n"):
        missing = client.post("/api/standards/declare", json=body)
        assert missing.status_code == 422 and "profile_url" in missing.json()["detail"]
        body["profile_url"] = "https://www.color.org/srgbprofiles.xalter"
    r = client.post("/api/standards/declare", json=body)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["declared"] == label and label in data["claimed"]
    failed = [x for x in data["rules"] if x["status"] == "fail"]
    assert data["compliant"] is True, failed
    out = download(client, r.json()["outputs"][0])
    xmp = _xmp(out)
    if std.startswith("pdfa-4"):
        assert out.startswith(b"%PDF-2.0")
        assert xmp[st._q("pdfaid:part")] == "4" and xmp[st._q("pdfaid:rev")] == "2020"
    if std == "pdfua-2":
        assert out.startswith(b"%PDF-2.0") and xmp[st._q("pdfuaid:part")] == "2"
        with pikepdf.open(io.BytesIO(out)) as pdf:
            assert str(pdf.Root.StructTreeRoot.Namespaces[0].NS) == st.PDF2_SSN
    if std.startswith("pdfx-"):
        assert xmp[st._q("pdfxid:GTS_PDFXVersion")] == label
        with pikepdf.open(io.BytesIO(out)) as pdf:
            oi = pdf.Root.OutputIntents[-1]
            assert ("/DestOutputProfileRef" in oi) == (std in ("pdfx-4p", "pdfx-5n"))
            assert ("/DestOutputProfile" in oi) == (std not in ("pdfx-4p", "pdfx-5n"))
            assert pdf.pdf_version == ("2.0" if std == "pdfx-6" else "1.6")
    # the checker identifies the claim in auto mode and checks it
    g = upload(client, out)
    chk = client.post("/api/standards/check", json={"file_id": g["file_id"]}).json()["data"]
    assert label in chk["claimed"] and label in chk["checked_against"]
    assert _rule(chk, std, "identification")["status"] == "pass"


def test_declare_refuses_failures_unless_forced(client):
    f = upload(client, make_pdf(1))  # Helvetica is not embedded
    r = client.post("/api/standards/declare", json={"file_id": f["file_id"], "standard": "pdfa-4"})
    assert r.status_code == 422 and "fonts-embedded" in r.json()["detail"]
    r = client.post("/api/standards/declare", json={"file_id": f["file_id"], "standard": "pdfa-4", "force": True})
    assert r.status_code == 200 and r.json()["data"]["compliant"] is False
    r = client.post("/api/standards/declare", json={"file_id": f["file_id"], "standard": "pdfua-2"})
    assert r.status_code == 422 and "tagged" in r.json()["detail"]
    bad_url = {"file_id": f["file_id"], "standard": "pdfx-4p", "profile_url": "file:///etc/passwd"}
    assert client.post("/api/standards/declare", json=bad_url).status_code == 422
    unknown = {"file_id": f["file_id"], "standard": "pdfq-1"}
    assert client.post("/api/standards/declare", json=unknown).status_code == 422


def test_new_standards_rules_on_plain_file(client):
    f = upload(client, _embedded_font_pdf())
    for std in ("pdfa-4", "pdfx-6", "pdfua-2", "pdfx-4p"):
        data = client.post("/api/standards/check", json={"file_id": f["file_id"], "standard": std}).json()["data"]
        assert data["checked_against"] == [st.STANDARD_LABELS[std]]
        assert _rule(data, std, "identification")["status"] == "fail"
        if std in ("pdfa-4", "pdfx-6", "pdfua-2"):
            assert _rule(data, std, "pdf-version")["status"] == "fail"  # PDF 2.0 based
    data = client.post("/api/standards/check", json={"file_id": f["file_id"], "standard": "pdfua-2"}).json()["data"]
    assert _rule(data, "pdfua-2", "namespaces")["status"] == "fail"
    assert _rule(data, "pdfua-2", "tagged")["status"] == "fail"


def test_verapdf_flavours_for_new_standards(client, monkeypatch):
    import json
    import subprocess

    assert st.VERAPDF_FLAVOURS["pdfua-2"] == "ua2" and st.VERAPDF_FLAVOURS["pdfa-4"] == "4"
    assert st.VERAPDF_FLAVOURS["pdfa-4f"] == "4f" and st.VERAPDF_FLAVOURS["pdfa-4e"] == "4e"
    calls = []
    result = {"compliant": True, "profileName": "PDF/UA-2", "details": {}}
    report = {"report": {"jobs": [{"validationResult": [result]}]}}

    def fake_run(cmd, timeout=600, cwd=None):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(report), stderr="")

    monkeypatch.setattr(st, "verapdf_binary", lambda: "verapdf")
    monkeypatch.setattr(st, "run", fake_run)
    f = upload(client, _embedded_font_pdf())
    for std, fl in (("pdfua-2", "ua2"), ("pdfa-4f", "4f")):
        client.post("/api/standards/check", json={"file_id": f["file_id"], "standard": std})
        assert calls[-1][3:5] == ["--flavour", fl]


@pytest.mark.skipif(st.verapdf_binary() is None, reason="veraPDF is not installed")
def test_real_verapdf_on_declared_pdfa4(client, monkeypatch):
    monkeypatch.undo()
    f = upload(client, _embedded_font_pdf())
    r = client.post("/api/standards/declare", json={"file_id": f["file_id"], "standard": "pdfa-4", "force": True})
    g = upload(client, download(client, r.json()["outputs"][0]))
    data = client.post("/api/standards/check", json={"file_id": g["file_id"], "standard": "pdfa-4"}).json()["data"]
    assert data["verapdf"]["available"] is True
