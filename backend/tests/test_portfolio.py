from __future__ import annotations

import io
import zipfile

import pikepdf
import pymupdf
import pytest

from .conftest import download, make_pdf, upload

TXT = b"Meeting notes\nItem one\nItem two\n"


def _png_bytes() -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 240, 120), 0)
    pix.clear_with(180)
    return pix.tobytes("png")


def _build_report() -> bytes:
    doc = pymupdf.open(stream=make_pdf(2, "Report"), filetype="pdf")
    doc.set_toc([[1, "Summary", 1], [1, "Details", 2]])
    return doc.tobytes()


REPORT = _build_report()  # built once: PDF saves embed timestamps/IDs, so rebuilding changes bytes


def _report_pdf() -> bytes:
    return REPORT


def _members(client, **opts) -> tuple[dict, dict, dict, dict]:
    pdf = upload(client, _report_pdf(), "report.pdf")
    png = upload(client, _png_bytes(), "chart.png", "image/png")
    txt = upload(client, TXT, "notes.txt", "text/plain")
    return pdf, png, txt, opts


def _create(client, **opts) -> dict:
    pdf, png, txt, _ = _members(client)
    body = {"file_ids": [pdf["file_id"], png["file_id"], txt["file_id"]], "title": "Q3 Pack", **opts}
    r = client.post("/api/portfolio/create", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _pike(client, out: dict) -> pikepdf.Pdf:
    return pikepdf.open(io.BytesIO(download(client, out)))


def _files(res: dict) -> dict[str, dict]:
    return {f["name"]: f for f in res["data"]["files"]}


def test_create_portfolio_structure(client):
    res = _create(
        client,
        description="Everything for the quarter",
        descriptions="report.pdf: The main report\nchart.png = Revenue chart",
        initial_view="tiles",
        sort_by="size",
        sort_order="desc",
    )
    out = res["outputs"][0]
    assert out["name"] == "Q3 Pack.pdf"
    data = res["data"]
    assert data["is_portfolio"] and data["count"] == 3
    assert data["initial_view"] == "tiles" and data["sort_by"] == "size" and data["sort_order"] == "desc"
    assert data["cover"] == "auto"
    files = _files(res)
    assert files["report.pdf"]["description"] == "The main report"
    assert files["chart.png"]["description"] == "Revenue chart"
    assert files["report.pdf"]["type"] == "PDF document"
    assert files["chart.png"]["type"] == "PNG image"
    assert files["notes.txt"]["type"] == "Text document" and files["notes.txt"]["size"] == len(TXT)

    with _pike(client, out) as pdf:
        assert pdf.pdf_version >= "1.7"
        coll = pdf.Root.Collection
        assert coll.View == pikepdf.Name.T
        schema = coll.Schema
        assert schema.FileName.Subtype == pikepdf.Name.F
        assert schema.Description.Subtype == pikepdf.Name.Desc
        assert schema.Size.Subtype == pikepdf.Name.Size
        assert schema.Modified.Subtype == pikepdf.Name.ModDate
        assert schema.FileType.Subtype == pikepdf.Name.S
        assert coll.Sort.S == pikepdf.Name.Size and bool(coll.Sort.A) is False
        assert "/D" not in coll  # the cover sheet opens first
        assert pdf.Root.PageMode == pikepdf.Name.UseAttachments
        assert len(pdf.attachments) == 3
        spec = pdf.attachments["report.pdf"]
        assert str(spec.obj.CI.FileType) == "PDF document"
        ef = spec.obj.EF.F
        assert ef.Subtype == pikepdf.Name("/application/pdf")
        assert int(ef.Params.Size) == len(REPORT) and ef.read_bytes() == REPORT
        assert "/CheckSum" in ef.Params and "/ModDate" in ef.Params
        assert str(pdf.docinfo.Title) == "Q3 Pack"

    cover = pymupdf.open(stream=download(client, out), filetype="pdf")
    text = cover[0].get_text()
    for name in ("Q3 Pack", "report.pdf", "chart.png", "notes.txt", "PDF document", "Revenue chart"):
        assert name in text, name
    assert cover.embfile_count() == 3


def test_create_with_folders_and_initial_document(client):
    res = _create(
        client,
        folders={"report.pdf": "Finance/2024", "chart.png": "Finance"},
        cover="none",
    )
    data = res["data"]
    assert data["folders"] == ["Finance", "Finance/2024"]
    files = _files(res)
    assert files["report.pdf"]["folder"] == "Finance/2024"
    assert files["chart.png"]["folder"] == "Finance"
    assert files["notes.txt"]["folder"] == ""
    # With no cover the first file opens initially.
    assert data["initial_document"] == "notes.txt"
    with _pike(client, res["outputs"][0]) as pdf:
        root_folder = pdf.Root.Collection.Folders
        assert root_folder.Type == pikepdf.Name.Folder and int(root_folder.ID) == 0
        finance = root_folder.Child
        assert str(finance.Name) == "Finance" and str(finance.Child.Name) == "2024"
        assert finance.Child.Parent.objgen == finance.objgen
        keys = set(pdf.attachments.keys())
        fin_id, sub_id = int(finance.ID), int(finance.Child.ID)
        assert keys == {"notes.txt", f"<{fin_id}>chart.png", f"<{sub_id}>report.pdf"}
        assert pdf.Root.Extensions.ADBE.ExtensionLevel == 3
        assert len(pdf.pages) == 1
        assert not pdf.check_pdf_syntax()


def test_create_custom_cover_and_validation(client):
    cover = upload(client, make_pdf(2, "Custom Cover"), "cover.pdf")
    pdf, png, txt, _ = _members(client)
    r = client.post(
        "/api/portfolio/create",
        json={"file_ids": [pdf["file_id"], txt["file_id"]], "cover": "file", "cover_file_id": cover["file_id"]},
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["outputs"][0]["page_count"] == 2 and res["data"]["cover"] == "custom"
    doc = pymupdf.open(stream=download(client, res["outputs"][0]), filetype="pdf")
    assert "Custom Cover page 1" in doc[0].get_text()

    # A file id can be passed as `cover` directly.
    r = client.post("/api/portfolio/create", json={"file_ids": [png["file_id"]], "cover": cover["file_id"]})
    assert r.status_code == 200 and r.json()["data"]["count"] == 1

    assert client.post("/api/portfolio/create", json={"file_ids": []}).status_code == 400
    r = client.post("/api/portfolio/create", json={"file_ids": [pdf["file_id"]], "cover": "file"})
    assert r.status_code == 400
    r = client.post("/api/portfolio/create", json={"file_ids": [pdf["file_id"]], "cover": "banana"})
    assert r.status_code == 400
    r = client.post("/api/portfolio/create", json={"file_ids": [pdf["file_id"]], "cover": txt["file_id"]})
    assert r.status_code == 400 and "cover" in r.json()["detail"]
    r = client.post("/api/portfolio/create", json={"file_ids": [pdf["file_id"]], "initial_view": "grid"})
    assert r.status_code == 422


def test_get_and_list(client):
    res = _create(client)
    fid = res["outputs"][0]["file_id"]
    r = client.get(f"/api/portfolio/{fid}")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["is_portfolio"] and data["count"] == 3
    assert [f["name"] for f in data["files"]] == ["chart.png", "notes.txt", "report.pdf"]  # sorted by name
    row = {f["name"]: f for f in data["files"]}["notes.txt"]
    assert row["mime"] == "text/plain" and row["key"] == "notes.txt" and len(row["sha256"]) == 64
    assert row["modified"] and row["created"]

    r = client.post("/api/portfolio/list", json={"file_id": fid})
    assert r.status_code == 200 and r.json()["data"]["count"] == 3 and not r.json()["warnings"]

    plain = upload(client, make_pdf(1), "plain.pdf")
    r = client.get(f"/api/portfolio/{plain['file_id']}")
    assert r.status_code == 200 and r.json()["is_portfolio"] is False and r.json()["count"] == 0
    r = client.post("/api/portfolio/list", json={"file_id": plain["file_id"]})
    assert r.status_code == 200 and r.json()["warnings"]
    assert client.get("/api/portfolio/" + "0" * 32).status_code == 404


def test_extract_identical_bytes(client):
    res = _create(client, folders="report.pdf: Docs")
    fid = res["outputs"][0]["file_id"]
    r = client.post("/api/portfolio/extract", json={"file_id": fid})
    assert r.status_code == 200, r.text
    outs = {o["name"]: o for o in r.json()["outputs"]}
    assert set(outs) == {"report.pdf", "chart.png", "notes.txt"}
    assert download(client, outs["notes.txt"]) == TXT
    assert download(client, outs["chart.png"]) == _png_bytes()
    assert download(client, outs["report.pdf"]) == _report_pdf()

    r = client.post("/api/portfolio/extract", json={"file_id": fid, "names": "Docs/report.pdf", "as_zip": True})
    assert r.status_code == 200, r.text
    zf = zipfile.ZipFile(io.BytesIO(download(client, r.json()["outputs"][0])))
    assert zf.namelist() == ["Docs/report.pdf"]
    assert zf.read("Docs/report.pdf") == _report_pdf()

    r = client.post("/api/portfolio/extract", json={"file_id": fid, "names": ["notes.txt"]})
    assert [o["name"] for o in r.json()["outputs"]] == ["notes.txt"]
    r = client.post("/api/portfolio/extract", json={"file_id": fid, "names": ["missing.doc"]})
    assert r.status_code == 404
    plain = upload(client, make_pdf(1), "plain.pdf")
    assert client.post("/api/portfolio/extract", json={"file_id": plain["file_id"]}).status_code == 404


def test_add_and_remove(client):
    res = _create(client)
    port = res["outputs"][0]
    extra = upload(client, b"a,b\n1,2\n", "data.csv", "text/csv")
    dup = upload(client, TXT + b"v2", "notes.txt", "text/plain")
    # Generic tool page: everything in file_ids, the portfolio is found among them.
    r = client.post(
        "/api/portfolio/add",
        json={
            "file_ids": [extra["file_id"], port["file_id"], dup["file_id"]],
            "descriptions": "data.csv: Raw numbers",
            "folder": "Data",
        },
    )
    assert r.status_code == 200, r.text
    res2 = r.json()
    assert res2["data"]["added"] == 2 and res2["data"]["count"] == 5
    files = {f["path"]: f for f in res2["data"]["files"]}
    assert files["Data/data.csv"]["description"] == "Raw numbers"
    assert "Data/notes.txt" in files and "notes.txt" in files
    cover_text = pymupdf.open(stream=download(client, res2["outputs"][0]), filetype="pdf")[0].get_text()
    assert "data.csv" in cover_text  # auto cover refreshed

    # Same name in the same folder: renamed unless overwrite.
    dup2 = upload(client, b"third", "notes.txt", "text/plain")
    r = client.post(
        "/api/portfolio/add", json={"file_id": res2["outputs"][0]["file_id"], "add_file_ids": [dup2["file_id"]]}
    )
    assert r.status_code == 200 and r.json()["warnings"]
    assert "notes (2).txt" in {f["name"] for f in r.json()["data"]["files"]}
    r = client.post(
        "/api/portfolio/add",
        json={"file_id": res2["outputs"][0]["file_id"], "add_file_ids": [dup2["file_id"]], "overwrite": True},
    )
    assert r.status_code == 200 and r.json()["data"]["replaced"] == 1 and r.json()["data"]["count"] == 5

    fid = res2["outputs"][0]["file_id"]
    r = client.post("/api/portfolio/remove", json={"file_id": fid, "names": "chart.png\nData"})
    assert r.status_code == 200, r.text
    res3 = r.json()
    assert sorted(res3["data"]["removed"]) == ["Data/data.csv", "Data/notes.txt", "chart.png"]
    assert {f["name"] for f in res3["data"]["files"]} == {"report.pdf", "notes.txt"}
    assert res3["data"]["folders"] == []
    with _pike(client, res3["outputs"][0]) as pdf:
        assert set(pdf.attachments.keys()) == {"report.pdf", "notes.txt"}
    cover_text = pymupdf.open(stream=download(client, res3["outputs"][0]), filetype="pdf")[0].get_text()
    assert "chart.png" not in cover_text

    r = client.post("/api/portfolio/remove", json={"file_id": fid, "names": ["nope.pdf"]})
    assert r.status_code == 404
    assert client.post("/api/portfolio/remove", json={"file_id": fid, "names": ""}).status_code == 400
    plain = upload(client, make_pdf(1), "plain.pdf")
    r = client.post("/api/portfolio/add", json={"file_ids": [plain["file_id"], extra["file_id"]]})
    assert r.status_code == 400
    r = client.post("/api/portfolio/add", json={"file_id": fid})
    assert r.status_code == 400


def test_update_member(client):
    res = _create(client, initial_document="notes.txt")
    fid = res["outputs"][0]["file_id"]
    assert res["data"]["initial_document"] == "notes.txt"
    r = client.post(
        "/api/portfolio/update",
        json={
            "file_id": fid,
            "name": "notes.txt",
            "new_name": "minutes",
            "description": "Board minutes",
            "folder": "Board",
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    row = {f["name"]: f for f in data["files"]}["minutes.txt"]
    assert row["folder"] == "Board" and row["description"] == "Board minutes"
    assert data["initial_document"] == row["key"] and row["key"].endswith(">minutes.txt")
    with _pike(client, r.json()["outputs"][0]) as pdf:
        spec = pdf.attachments[row["key"]].obj
        assert str(spec.UF) == "minutes.txt" and str(spec.Desc) == "Board minutes"
        assert spec.EF.F.read_bytes() == TXT

    fid2 = r.json()["outputs"][0]["file_id"]
    r = client.post(
        "/api/portfolio/update",
        json={"file_id": fid2, "name": "Board/minutes.txt", "folder": "/", "file_type": "Minutes"},
    )
    assert r.status_code == 200, r.text
    row = {f["name"]: f for f in r.json()["data"]["files"]}["minutes.txt"]
    assert row["folder"] == "" and row["type"] == "Minutes"
    assert r.json()["data"]["folders"] == ["Board"]  # empty folders are kept

    assert client.post("/api/portfolio/update", json={"file_id": fid2, "name": "nope"}).status_code == 404
    assert client.post("/api/portfolio/update", json={"file_id": fid2, "name": "chart.png"}).status_code == 400


def test_view_settings(client):
    res = _create(client)
    fid = res["outputs"][0]["file_id"]
    r = client.post(
        "/api/portfolio/view",
        json={
            "file_id": fid,
            "initial_view": "hidden",
            "sort_by": "modified",
            "initial_document": "report.pdf",
            "title": "Renamed",
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert (
        data["initial_view"] == "hidden" and data["sort_by"] == "modified" and data["initial_document"] == "report.pdf"
    )
    out = r.json()["outputs"][0]
    with _pike(client, out) as pdf:
        assert pdf.Root.Collection.View == pikepdf.Name.H
        assert pdf.Root.Collection.Sort.S == pikepdf.Name.Modified
    assert "Renamed" in pymupdf.open(stream=download(client, out), filetype="pdf")[0].get_text()

    r = client.post("/api/portfolio/view", json={"file_id": out["file_id"], "initial_document": "-"})
    assert r.status_code == 200 and r.json()["data"]["initial_document"] is None

    # A user cover can be swapped for a generated one.
    cover = upload(client, make_pdf(3, "Mine"), "cover.pdf")
    pdf_m, _png, _txt, _ = _members(client)
    r = client.post("/api/portfolio/create", json={"file_ids": [pdf_m["file_id"]], "cover_file_id": cover["file_id"]})
    custom = r.json()["outputs"][0]
    assert custom["page_count"] == 3
    r = client.post("/api/portfolio/view", json={"file_id": custom["file_id"], "regenerate_cover": True})
    assert r.status_code == 200 and r.json()["data"]["cover"] == "auto"
    assert r.json()["outputs"][0]["page_count"] == 1
    assert "report.pdf" in pymupdf.open(stream=download(client, r.json()["outputs"][0]), filetype="pdf")[0].get_text()

    plain = upload(client, make_pdf(1), "plain.pdf")
    assert client.post("/api/portfolio/view", json={"file_id": plain["file_id"]}).status_code == 400
    assert client.post("/api/portfolio/view", json={"file_id": fid, "sort_by": "colour"}).status_code == 422


def test_convert_to_merged(client):
    res = _create(client, folders={"chart.png": "Images"})
    fid = res["outputs"][0]["file_id"]
    cover_pages = res["outputs"][0]["page_count"]
    r = client.post("/api/portfolio/convert-to-merged", json={"file_id": fid})
    assert r.status_code == 200, r.text
    body = r.json()
    out = body["outputs"][0]
    assert out["page_count"] == cover_pages + 2 + 1
    assert body["data"]["attachments"] == ["notes.txt"]
    doc = pymupdf.open(stream=download(client, out), filetype="pdf")
    toc = doc.get_toc(simple=True)
    assert [1, "Cover", 1] in toc
    assert [1, "report", cover_pages + 1] in toc
    assert [2, "Summary", cover_pages + 1] in toc and [2, "Details", cover_pages + 2] in toc
    assert [1, "Images", cover_pages + 3] in toc and [2, "chart", cover_pages + 3] in toc
    assert doc.embfile_count() == 1 and doc.embfile_get(0) == TXT
    assert doc.xref_get_key(doc.pdf_catalog(), "Collection")[0] == "null"
    assert "Report page 1" in doc[cover_pages].get_text()

    r = client.post(
        "/api/portfolio/convert-to-merged", json={"file_id": fid, "include_cover": False, "keep_attachments": False}
    )
    assert r.status_code == 200
    doc = pymupdf.open(stream=download(client, r.json()["outputs"][0]), filetype="pdf")
    assert doc.page_count == 3 and doc.embfile_count() == 0

    plain = upload(client, make_pdf(1), "plain.pdf")
    assert client.post("/api/portfolio/convert-to-merged", json={"file_id": plain["file_id"]}).status_code == 400


def test_convert_text_only_portfolio_fails(client):
    txt = upload(client, TXT, "only.txt", "text/plain")
    r = client.post("/api/portfolio/create", json={"file_ids": [txt["file_id"]], "cover": "none"})
    assert r.status_code == 200
    r = client.post(
        "/api/portfolio/convert-to-merged",
        json={"file_id": r.json()["outputs"][0]["file_id"], "include_cover": False},
    )
    assert r.status_code == 422


@pytest.mark.skipif(
    __import__("app.tools.portfolio", fromlist=["_soffice_available"])._soffice_available(),
    reason="LibreOffice is installed; the fallback path is not taken",
)
def test_office_member_kept_without_libreoffice(client):
    docx = upload(client, b"PK\x03\x04 fake docx", "memo.docx")
    r = client.post("/api/portfolio/create", json={"file_ids": [docx["file_id"]]})
    assert r.status_code == 200
    r = client.post("/api/portfolio/convert-to-merged", json={"file_id": r.json()["outputs"][0]["file_id"]})
    assert r.status_code == 200
    assert r.json()["data"]["attachments"] == ["memo.docx"]
    assert any("LibreOffice" in w for w in r.json()["warnings"])


def test_plan_metadata_registered():
    from app import plans
    from app.tools import portfolio

    for (_m, path), tool in portfolio.ROUTE_TOOLS.items():
        assert plans.ROUTE_TOOLS[("POST", path)] == tool and plans.TOOL_TIERS[tool] == "plus"
    assert "create-portfolio" in plans.MULTI_INPUT_TOOLS and "portfolio-details" in plans.NON_TASK_TOOLS


def test_encrypted_portfolio_needs_password(client):
    res = _create(client)
    with _pike(client, res["outputs"][0]) as pdf:
        buf = io.BytesIO()
        pdf.save(buf, encryption=pikepdf.Encryption(owner="o", user="secret", R=6))
    locked = upload(client, buf.getvalue(), "locked.pdf")
    assert client.post("/api/portfolio/list", json={"file_id": locked["file_id"]}).status_code == 401
    r = client.post(
        "/api/portfolio/remove", json={"file_id": locked["file_id"], "names": "notes.txt", "password": "secret"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["count"] == 2
    assert any("password" in w for w in r.json()["warnings"])


def _txt_portfolio(client, files: dict[str, bytes]) -> str:
    ids = [upload(client, data, name, "text/plain")["file_id"] for name, data in files.items()]
    r = client.post("/api/portfolio/create", json={"file_ids": ids, "title": "T"})
    assert r.status_code == 200, r.text
    return r.json()["outputs"][0]["file_id"]


def _extract_one(client, fid: str, name: str) -> bytes:
    r = client.post("/api/portfolio/extract", json={"file_id": fid, "names": [name]})
    assert r.status_code == 200, r.text
    return download(client, r.json()["outputs"][0])


def test_rename_onto_existing_name_is_refused(client):
    fid = _txt_portfolio(client, {"a.txt": b"A", "b.txt": b"B"})
    for src, dst in (("a.txt", "b.txt"), ("b.txt", "a.txt"), ("a.txt", "B.TXT")):
        r = client.post("/api/portfolio/update", json={"file_id": fid, "name": src, "new_name": dst})
        assert r.status_code == 409, r.text
    # Moving into a folder that already holds the same name is refused too.
    r = client.post("/api/portfolio/update", json={"file_id": fid, "name": "a.txt", "folder": "Docs"})
    assert r.status_code == 200, r.text
    moved = r.json()["outputs"][0]["file_id"]
    r = client.post(
        "/api/portfolio/update", json={"file_id": moved, "name": "b.txt", "new_name": "a.txt", "folder": "Docs"}
    )
    assert r.status_code == 409
    # A free name still works and the other file is untouched.
    r = client.post("/api/portfolio/update", json={"file_id": fid, "name": "a.txt", "new_name": "c.txt"})
    assert r.status_code == 200, r.text
    out = r.json()["outputs"][0]["file_id"]
    assert _extract_one(client, out, "c.txt") == b"A"
    assert _extract_one(client, out, "b.txt") == b"B"


def test_text_mentioning_pdf_header_is_not_relabelled(client):
    fid = _txt_portfolio(client, {"pdfnotes.txt": b"Notes on the %PDF format header\n"})
    r = client.post("/api/portfolio/list", json={"file_id": fid})
    assert [f["name"] for f in r.json()["data"]["files"]] == ["pdfnotes.txt"]
    # A real PDF uploaded under an extension-less name gets .pdf; a .txt-named PDF keeps its name.
    pdf = upload(client, make_pdf(1), "scan")
    r = client.post("/api/portfolio/create", json={"file_ids": [pdf["file_id"]]})
    assert r.status_code == 200, r.text
    assert [f["name"] for f in r.json()["data"]["files"]] == ["scan.pdf"]


def test_extract_all_case_insensitive_and_comma_names(client):
    fid = _txt_portfolio(client, {"a.txt": b"A", "b.txt": b"B"})
    for token in ("ALL", "All", "all"):
        r = client.post("/api/portfolio/extract", json={"file_id": fid, "names": token})
        assert r.status_code == 200, r.text
        assert len(r.json()["outputs"]) == 2
    # Textarea input is split on newlines only, so names with commas survive.
    doc = pymupdf.open()
    doc.new_page()
    doc.embfile_add("Smith, John.txt", b"SJ", filename="Smith, John.txt")
    doc.embfile_add("x.txt", b"X", filename="x.txt")
    plain = upload(client, doc.tobytes(), "attached.pdf")
    r = client.post("/api/portfolio/view", json={"file_id": plain["file_id"], "initial_view": "details"})
    assert r.status_code == 200, r.text
    pf = r.json()["outputs"][0]["file_id"]
    r = client.post("/api/portfolio/extract", json={"file_id": pf, "names": "Smith, John.txt\nx.txt"})
    assert r.status_code == 200, r.text
    assert sorted(f["name"] for f in r.json()["data"]["files"]) == ["Smith, John.txt", "x.txt"]
    assert sorted(download(client, o) for o in r.json()["outputs"]) == [b"SJ", b"X"]


def test_cover_fonts_are_subset(client):
    ids = [upload(client, b"hello", "a.txt", "text/plain")["file_id"]]
    r = client.post("/api/portfolio/create", json={"file_ids": ids, "title": "日本"})
    assert r.status_code == 200, r.text
    assert r.json()["outputs"][0]["size"] < 300_000


# ---- custom fields and folder management (viewer portfolio browser) ---------------------------


def test_custom_fields_set_listed_and_cleared(client):
    res = _create(client)
    fid = res["outputs"][0]["file_id"]
    r = client.post(
        "/api/portfolio/update",
        json={
            "file_id": fid,
            "name": "report.pdf",
            "fields": {"Owner": "Ada", "Pages": 12, "Due": "2024-05-01T00:00:00"},
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    row = _files(r.json())["report.pdf"]
    assert row["fields"]["Owner"] == "Ada" and row["fields"]["Pages"] == 12
    assert row["fields"]["Due"].startswith("2024-05-01")
    schema = {f["key"]: f for f in data["schema"]}
    assert schema["Owner"]["subtype"] == "S" and schema["Pages"]["subtype"] == "N"
    assert "FileType" not in row["fields"]
    # numbers are validated against an existing number column; built-in columns are refused
    fid2 = r.json()["outputs"][0]["file_id"]
    bad = client.post("/api/portfolio/update", json={"file_id": fid2, "name": "report.pdf", "fields": {"Pages": "x"}})
    assert bad.status_code == 422
    bad = client.post("/api/portfolio/update", json={"file_id": fid2, "name": "report.pdf", "fields": {"Size": "1"}})
    assert bad.status_code == 422
    bad = client.post("/api/portfolio/update", json={"file_id": fid2, "name": "report.pdf", "fields": {"9x": "1"}})
    assert bad.status_code == 422
    r = client.post("/api/portfolio/update", json={"file_id": fid2, "name": "report.pdf", "fields": {"Owner": ""}})
    assert r.status_code == 200 and "Owner" not in _files(r.json())["report.pdf"]["fields"]
    # GET lists the same fields for the viewer
    got = client.get(f"/api/portfolio/{r.json()['outputs'][0]['file_id']}").json()
    assert {f["name"]: f for f in got["files"]}["report.pdf"]["fields"]["Pages"] == 12


def test_folders_create_rename_and_move_between(client):
    res = _create(client)
    fid = res["outputs"][0]["file_id"]
    r = client.post("/api/portfolio/folders", json={"file_id": fid, "action": "create", "path": "Finance/2024"})
    assert r.status_code == 200, r.text
    assert "Finance/2024" in r.json()["data"]["folders"]
    fid = r.json()["outputs"][0]["file_id"]
    dup = client.post("/api/portfolio/folders", json={"file_id": fid, "action": "create", "path": "finance/2024"})
    assert dup.status_code == 409
    # move a member into the new folder, then rename the parent: the member follows
    r = client.post("/api/portfolio/update", json={"file_id": fid, "name": "chart.png", "folder": "Finance/2024"})
    assert r.status_code == 200 and _files(r.json())["chart.png"]["folder"] == "Finance/2024"
    fid = r.json()["outputs"][0]["file_id"]
    r = client.post(
        "/api/portfolio/folders", json={"file_id": fid, "action": "rename", "path": "Finance", "new_path": "Money"}
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert _files(r.json())["chart.png"]["folder"] == "Money/2024"
    assert "Money/2024" in data["folders"] and not any(f.startswith("Finance") for f in data["folders"])
    fid = r.json()["outputs"][0]["file_id"]
    with _pike(client, r.json()["outputs"][0]) as pdf:
        key = _files(r.json())["chart.png"]["key"]
        assert pdf.attachments[key].obj.EF.F.read_bytes() == _png_bytes()
    # moving a folder into itself, renaming a missing folder, or onto an existing one is refused
    into = {"file_id": fid, "action": "rename", "path": "Money", "new_path": "Money/2024/x"}
    assert client.post("/api/portfolio/folders", json=into).status_code == 400
    missing = {"file_id": fid, "action": "rename", "path": "Nope", "new_path": "Other"}
    assert client.post("/api/portfolio/folders", json=missing).status_code == 404
    client.post("/api/portfolio/folders", json={"file_id": fid, "action": "create", "path": "Other"})
    r2 = client.post("/api/portfolio/folders", json={"file_id": fid, "action": "create", "path": "Other"})
    assert r2.status_code == 200
    fid3 = r2.json()["outputs"][0]["file_id"]
    clash = {"file_id": fid3, "action": "rename", "path": "Money", "new_path": "Other"}
    assert client.post("/api/portfolio/folders", json=clash).status_code == 409
