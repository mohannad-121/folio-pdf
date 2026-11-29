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
    r = client.post("/api/standards/pdfx", json={"file_id": f["file_id"], "flavor": "x-4", "output_intent": "sRGB"})
    assert r.status_code == 501
    assert "Ghostscript" in r.json()["detail"] and "FOLIO_GS_BIN" in r.json()["detail"]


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
