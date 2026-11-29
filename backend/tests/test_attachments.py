from __future__ import annotations

import hashlib

import pikepdf
import pymupdf
import pytest

from app.tools import attachments as mod

from .conftest import download, make_pdf, upload

CSV = b"name,qty\nwidget,3\ngadget,7\n"
PNG = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 30), 0).tobytes("png")


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _attach(client, host: dict, *files: dict, **extra) -> dict:
    body = {"file_ids": [host["file_id"], *(f["file_id"] for f in files)], **extra}
    r = client.post("/api/attachments/add", json=body)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def host(client) -> dict:
    return upload(client, make_pdf(2, "Host"), "report.pdf")


@pytest.fixture
def csv(client) -> dict:
    return upload(client, CSV, "data.csv", "text/csv")


@pytest.fixture
def png(client) -> dict:
    return upload(client, PNG, "chart.png", "image/png")


# ---- helpers ------------------------------------------------------------------------------------


def test_safe_name_and_dates():
    assert mod.safe_name("../../etc/passwd") == "passwd"
    assert mod.safe_name("C:\\Users\\x\\bad\x00name.txt") == "badname.txt"
    assert mod.safe_name("  .hidden. ") == "hidden"
    assert mod.safe_name("") == "attachment"
    assert mod.safe_name("é résumé.pdf") == "é résumé.pdf"
    assert len(mod.safe_name("a" * 300 + ".txt")) == 200
    assert mod.pdf_date_iso("D:20240131120000+01'00'") == "2024-01-31T12:00:00+01:00"
    assert mod.pdf_date_iso("D:20240131") == "2024-01-31T00:00:00+00:00"
    assert mod.pdf_date_iso("") is None and mod.pdf_date_iso(None) is None
    assert mod.pdf_date_now().startswith("D:20")
    assert mod.guess_mime(b"x", "a.csv") == "text/csv"
    assert mod.guess_mime(b"%PDF-1.4", "noext") in ("application/pdf", "application/octet-stream")


# ---- add + list + extract ------------------------------------------------------------------------


def test_add_two_attachments_list_and_extract_identical(client, host, csv, png):
    res = _attach(client, host, csv, png, descriptions="Sales data\nQ3 chart")
    assert res["data"]["attachment_count"] == 2
    added = {a["name"]: a for a in res["data"]["added"]}
    assert added["data.csv"]["size"] == len(CSV) and added["data.csv"]["mime"] == "text/csv"
    assert added["chart.png"]["size"] == len(PNG) and added["chart.png"]["mime"] == "image/png"
    assert added["data.csv"]["description"] == "Sales data" and added["chart.png"]["description"] == "Q3 chart"
    out = res["outputs"][0]
    assert out["name"] == "report-with-attachments.pdf" and out["page_count"] == 2

    # The host's pages are untouched.
    doc = _open(download(client, out))
    assert doc.page_count == 2 and "Host page 1" in doc[0].get_text()
    assert sorted(doc.embfile_names()) == ["chart.png", "data.csv"]
    doc.close()

    # Spec-complete filespec: relationship + mime + dates + checksum.
    pdf = pikepdf.open(mod.store.path(out["file_id"]))
    spec = pdf.attachments["data.csv"]
    assert str(spec.relationship) == "/Supplement"
    assert str(spec.obj.UF) == "data.csv" and str(spec.obj.F) == "data.csv"
    af = spec.get_file()
    assert af.mime_type == "text/csv" and af.size == len(CSV) and str(af.obj.Params.CreationDate).startswith("D:20")
    pdf.close()

    # GET listing shows both with sizes.
    r = client.get(f"/api/attachments/{out['file_id']}")
    assert r.status_code == 200, r.text
    lst = r.json()
    assert lst["count"] == 2 and lst["annotations"] == [] and lst["page_count"] == 2
    rows = {e["name"]: e for e in lst["embedded"]}
    assert rows["data.csv"]["size"] == len(CSV) and rows["chart.png"]["size"] == len(PNG)
    assert rows["data.csv"]["mime"] == "text/csv" and rows["chart.png"]["mime"] == "image/png"
    assert rows["data.csv"]["checksum"] == hashlib.sha256(CSV).hexdigest()
    assert rows["data.csv"]["description"] == "Sales data" and rows["data.csv"]["relationship"] == "Supplement"
    assert rows["data.csv"]["created"] and rows["data.csv"]["modified"] and isinstance(rows["data.csv"]["xref"], int)

    # POST /list mirrors it as a ToolResult.
    r = client.post("/api/attachments/list", json={"file_id": out["file_id"]})
    assert r.status_code == 200 and r.json()["data"]["count"] == 2 and r.json()["outputs"] == []

    # extract-one by name returns identical bytes with the stored mime.
    r = client.post("/api/attachments/extract-one", json={"file_id": out["file_id"], "name": "data.csv"})
    assert r.status_code == 200, r.text
    one = r.json()
    assert one["outputs"][0]["name"] == "data.csv" and one["outputs"][0]["content_type"] == "text/csv"
    assert one["data"]["source"] == "embedded" and one["data"]["sha256"] == hashlib.sha256(CSV).hexdigest()
    assert download(client, one["outputs"][0]) == CSV

    # ...and by xref.
    r = client.post("/api/attachments/extract-one", json={"file_id": out["file_id"], "xref": rows["chart.png"]["xref"]})
    assert r.status_code == 200, r.text
    assert download(client, r.json()["outputs"][0]) == PNG
    assert r.json()["outputs"][0]["content_type"] == "image/png"

    r = client.post("/api/attachments/extract-one", json={"file_id": out["file_id"], "name": "nope.txt"})
    assert r.status_code == 404
    assert client.post("/api/attachments/extract-one", json={"file_id": out["file_id"]}).status_code == 400


def test_add_explicit_host_and_attachment_ids(client, host, csv):
    r = client.post(
        "/api/attachments/add",
        json={
            "file_id": host["file_id"],
            "attachment_file_ids": [csv["file_id"]],
            "description": "d",
            "relationship": "Data",
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["added"][0]["description"] == "d"
    lst = client.get(f"/api/attachments/{res['outputs'][0]['file_id']}").json()
    assert lst["embedded"][0]["relationship"] == "Data"


def test_add_errors(client, host, csv, monkeypatch):
    # No PDF among the inputs.
    r = client.post("/api/attachments/add", json={"file_ids": [csv["file_id"]]})
    assert r.status_code == 400 and "PDF" in r.json()["detail"]
    # Nothing to attach.
    r = client.post("/api/attachments/add", json={"file_id": host["file_id"]})
    assert r.status_code == 400
    # Self-attach.
    r = client.post("/api/attachments/add", json={"file_id": host["file_id"], "attachment_file_ids": [host["file_id"]]})
    assert r.status_code == 400 and "itself" in r.json()["detail"]
    # Unknown file.
    r = client.post("/api/attachments/add", json={"file_id": host["file_id"], "attachment_file_ids": ["0" * 32]})
    assert r.status_code == 404
    # Duplicate name without overwrite -> 409; with overwrite it replaces.
    first = _attach(client, host, csv)
    out = first["outputs"][0]
    r = client.post("/api/attachments/add", json={"file_id": out["file_id"], "attachment_file_ids": [csv["file_id"]]})
    assert r.status_code == 409
    r = client.post(
        "/api/attachments/add",
        json={"file_id": out["file_id"], "attachment_file_ids": [csv["file_id"]], "overwrite": True},
    )
    assert r.status_code == 200 and r.json()["data"]["attachment_count"] == 1 and r.json()["warnings"]
    # Over the size cap.
    monkeypatch.setattr(mod.settings, "max_upload_bytes", 10)
    r = client.post("/api/attachments/add", json={"file_id": host["file_id"], "attachment_file_ids": [csv["file_id"]]})
    assert r.status_code == 413 and r.json()["detail"]["code"] == "file_too_large"


def test_listing_errors(client, csv):
    assert client.get(f"/api/attachments/{csv['file_id']}").status_code == 400  # not a PDF
    assert client.get("/api/attachments/" + "f" * 32).status_code == 404
    doc = _open(make_pdf(1))
    enc = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    doc.close()
    locked = upload(client, enc, "locked.pdf")
    assert client.get(f"/api/attachments/{locked['file_id']}").status_code == 401
    r = client.get(f"/api/attachments/{locked['file_id']}", params={"password": "pw"})
    assert r.status_code == 200 and r.json()["count"] == 0


# ---- remove / replace / update ---------------------------------------------------------------


def test_remove(client, host, csv, png):
    out = _attach(client, host, csv, png)["outputs"][0]
    r = client.post("/api/attachments/remove", json={"file_id": out["file_id"], "names": "data.csv"})
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"removed": ["data.csv"], "attachment_count": 1}
    doc = _open(download(client, r.json()["outputs"][0]))
    assert doc.embfile_names() == ["chart.png"] and doc.page_count == 2
    doc.close()
    r = client.post("/api/attachments/remove", json={"file_id": out["file_id"], "names": ["data.csv", "missing.txt"]})
    assert r.status_code == 404
    assert client.post("/api/attachments/remove", json={"file_id": out["file_id"], "names": ""}).status_code == 400


def test_replace(client, host, csv, png):
    out = _attach(client, host, csv, descriptions=["orig"])["outputs"][0]
    r = client.post(
        "/api/attachments/replace",
        json={"file_id": out["file_id"], "name": "data.csv", "attachment_file_id": png["file_id"]},
    )
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["name"] == "data.csv" and d["size"] == len(PNG) and d["mime"] == "image/png" and d["description"] == "orig"
    new = r.json()["outputs"][0]
    lst = client.get(f"/api/attachments/{new['file_id']}").json()
    assert [e["name"] for e in lst["embedded"]] == ["data.csv"] and lst["embedded"][0]["mime"] == "image/png"
    one = client.post("/api/attachments/extract-one", json={"file_id": new["file_id"], "name": "data.csv"}).json()
    assert download(client, one["outputs"][0]) == PNG

    # keep_name=False takes the new file's name.
    r = client.post(
        "/api/attachments/replace",
        json={"file_id": out["file_id"], "name": "data.csv", "attachment_file_id": png["file_id"], "keep_name": False},
    )
    assert r.status_code == 200 and r.json()["data"]["name"] == "chart.png"
    lst = client.get(f"/api/attachments/{r.json()['outputs'][0]['file_id']}").json()
    assert [e["name"] for e in lst["embedded"]] == ["chart.png"]

    r = client.post(
        "/api/attachments/replace",
        json={"file_id": out["file_id"], "name": "nope", "attachment_file_id": png["file_id"]},
    )
    assert r.status_code == 404


def test_update_rename_and_describe(client, host, csv, png):
    out = _attach(client, host, csv, png)["outputs"][0]
    r = client.post(
        "/api/attachments/update",
        json={"file_id": out["file_id"], "name": "data.csv", "new_name": "../sales 2026.csv", "description": "Renamed"},
    )
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["previous_name"] == "data.csv" and d["name"] == "sales 2026.csv" and d["description"] == "Renamed"
    assert d["size"] == len(CSV) and d["mime"] == "text/csv"
    new = r.json()["outputs"][0]
    pdf = pikepdf.open(mod.store.path(new["file_id"]))
    assert sorted(pdf.attachments.keys()) == ["chart.png", "sales 2026.csv"]
    spec = pdf.attachments["sales 2026.csv"]
    assert str(spec.obj.F) == "sales 2026.csv" and str(spec.obj.UF) == "sales 2026.csv"
    assert spec.get_file().read_bytes() == CSV
    pdf.close()

    # Name collisions and missing targets.
    body = {"file_id": new["file_id"], "name": "chart.png", "new_name": "sales 2026.csv"}
    r = client.post("/api/attachments/update", json=body)
    assert r.status_code == 409
    r = client.post("/api/attachments/update", json={"file_id": new["file_id"], "name": "zzz", "description": "x"})
    assert r.status_code == 404
    r = client.post("/api/attachments/update", json={"file_id": new["file_id"], "name": "chart.png"})
    assert r.status_code == 400
    # Relationship only.
    body = {"file_id": new["file_id"], "name": "chart.png", "relationship": "Source"}
    r = client.post("/api/attachments/update", json=body)
    assert r.status_code == 200 and r.json()["data"]["relationship"] == "Source"


# ---- page annotations ------------------------------------------------------------------------


def test_annotate_and_remove_annotations(client, host, csv, png):
    r = client.post(
        "/api/attachments/annotate",
        json={
            "file_id": host["file_id"],
            "attachment_file_id": csv["file_id"],
            "page": 2,
            "x": 100,
            "y": 150,
            "icon": "Paperclip",
            "author": "Ada",
            "contents": "Raw numbers behind the table",
            "description": "CSV export",
        },
    )
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["page"] == 2 and d["icon"] == "Paperclip" and d["name"] == "data.csv" and d["size"] == len(CSV)
    assert d["author"] == "Ada" and d["contents"] == "Raw numbers behind the table" and d["mime"] == "text/csv"
    assert d["rect"][0] == 100 and d["rect"][1] == 150
    out = r.json()["outputs"][0]
    assert out["name"] == "report-file-attached.pdf"

    doc = _open(download(client, out))
    page2 = doc[1]  # keep the page alive while its annotations are inspected
    assert doc.page_count == 2 and "Host page 2" in page2.get_text()
    annots = list(page2.annots())
    assert len(annots) == 1 and annots[0].type[1] == "FileAttachment"
    a = annots[0]
    assert a.info["name"] == "Paperclip" and a.info["title"] == "Ada"
    assert a.file_info["filename"] == "data.csv" and a.get_file() == CSV
    assert doc.xref_get_key(a.xref, "FS/AFRelationship") == ("name", "/Supplement")
    assert list(doc[0].annots()) == [] and doc.embfile_names() == []
    xref = a.xref
    doc.close()

    # The listing reports it as an annotation row (not an embedded file).
    lst = client.get(f"/api/attachments/{out['file_id']}").json()
    assert lst["embedded"] == [] and lst["count"] == 1
    row = lst["annotations"][0]
    assert row["page"] == 2 and row["xref"] == xref and row["name"] == "data.csv" and row["size"] == len(CSV)

    # extract-one by annotation xref.
    one = client.post("/api/attachments/extract-one", json={"file_id": out["file_id"], "xref": xref})
    assert one.status_code == 200, one.text
    assert one.json()["data"]["source"] == "annotation" and download(client, one.json()["outputs"][0]) == CSV

    # A second one on page 1 with an explicit rect, then remove by xref / by page / all.
    r = client.post(
        "/api/attachments/annotate",
        json={
            "file_id": out["file_id"],
            "attachment_file_id": png["file_id"],
            "page": 1,
            "rect": [50, 50, 80, 80],
            "icon": "Graph",
        },
    )
    assert r.status_code == 200, r.text
    two = r.json()["outputs"][0]
    lst = client.get(f"/api/attachments/{two['file_id']}").json()
    assert sorted(a["page"] for a in lst["annotations"]) == [1, 2]

    r = client.post("/api/attachments/annotations/remove", json={"file_id": two["file_id"], "xrefs": [xref]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["count"] == 1 and r.json()["data"]["removed"][0]["name"] == "data.csv"
    lst = client.get(f"/api/attachments/{r.json()['outputs'][0]['file_id']}").json()
    assert [a["page"] for a in lst["annotations"]] == [1]

    r = client.post("/api/attachments/annotations/remove", json={"file_id": two["file_id"], "pages": "1"})
    assert r.status_code == 200 and r.json()["data"]["count"] == 1
    r = client.post("/api/attachments/annotations/remove", json={"file_id": two["file_id"], "all": True})
    assert r.status_code == 200 and r.json()["data"]["count"] == 2
    doc = _open(download(client, r.json()["outputs"][0]))
    assert all(list(p.annots()) == [] for p in doc)
    doc.close()

    assert client.post("/api/attachments/annotations/remove", json={"file_id": two["file_id"]}).status_code == 400
    r = client.post("/api/attachments/annotations/remove", json={"file_id": two["file_id"], "xrefs": [999999]})
    assert r.status_code == 404
    r = client.post("/api/attachments/annotations/remove", json={"file_id": host["file_id"], "all": True})
    assert r.status_code == 404


def test_annotate_errors(client, host, csv):
    base = {"file_id": host["file_id"], "attachment_file_id": csv["file_id"]}
    assert client.post("/api/attachments/annotate", json={**base, "page": 9}).status_code == 404
    assert client.post("/api/attachments/annotate", json={**base, "rect": [1, 2, 3]}).status_code == 422
    assert client.post("/api/attachments/annotate", json={**base, "rect": [10, 10, 10, 10]}).status_code == 422
    assert client.post("/api/attachments/annotate", json={**base, "x": 5000, "y": 5000}).status_code == 422
    assert client.post("/api/attachments/annotate", json={**base, "icon": "Star"}).status_code == 422
    r = client.post("/api/attachments/annotate", json={**base, "attachment_file_id": host["file_id"]})
    assert r.status_code == 400


def test_plan_metadata_merged():
    from app import plans

    for (_m, path), tool in mod.ROUTE_TOOLS.items():
        assert plans.ROUTE_TOOLS[("POST", path)] == tool and tool in plans.TOOL_TIERS
    assert plans.route_tool("GET", "/api/attachments/{file_id}") is None
    assert "attach-files" in plans.MULTI_INPUT_TOOLS and "list-attachments" in plans.NON_TASK_TOOLS
    assert any("Attach files" in f for f in plans.FEATURES["plus"])


# ---- regressions from review ----------------------------------------------------------------


def test_descriptions_keep_commas_and_blank_lines(client, host, csv, png):
    res = _attach(client, host, csv, png, descriptions="Sales, Q3 numbers\nSecond")
    assert [a["description"] for a in res["data"]["added"]] == ["Sales, Q3 numbers", "Second"]
    res = _attach(client, host, csv, png, descriptions="\nSecond only")
    assert [a["description"] for a in res["data"]["added"]] == ["", "Second only"]


def test_replace_keep_name_false_refuses_collision(client, host):
    one = upload(client, b"one", "one.txt", "text/plain")
    two = upload(client, b"two", "two.txt", "text/plain")
    other_two = upload(client, b"another two", "two.txt", "text/plain")
    out = _attach(client, host, one, two)["outputs"][0]
    body = {
        "file_id": out["file_id"],
        "name": "one.txt",
        "attachment_file_id": other_two["file_id"],
        "keep_name": False,
    }
    r = client.post("/api/attachments/replace", json=body)
    assert r.status_code == 409


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_annotate_uses_displayed_coordinates_on_rotated_pages(client, csv, rotation):
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=800)
    page.set_rotation(rotation)
    data = doc.tobytes()
    doc.close()
    src = upload(client, data, "rot.pdf")
    body = {"file_id": src["file_id"], "attachment_file_id": csv["file_id"], "x": 36, "y": 36, "size": 20}
    r = client.post("/api/attachments/annotate", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["rect"] == [36, 36, 56, 56]
    out = _open(download(client, r.json()["outputs"][0]))
    pg = out[0]
    a = next(pg.annots())
    visual = a.rect * pg.rotation_matrix
    assert abs(visual.x0 - 36) < 0.01 and abs(visual.y0 - 36) < 0.01
    assert pg.mediabox.contains(a.rect)  # stored inside the page, so it is actually shown
    out.close()
    # Inside the MediaBox width but outside the displayed page (or vice versa) is rejected.
    w = 800 if rotation in (90, 270) else 300
    r = client.post("/api/attachments/annotate", json={**body, "x": w - 10})
    assert r.status_code == 422


def test_annotate_rejects_huge_coordinates(client, host, csv):
    base = {"file_id": host["file_id"], "attachment_file_id": csv["file_id"]}
    assert client.post("/api/attachments/annotate", json={**base, "x": 1e308, "y": 1e308}).status_code == 422
    assert client.post("/api/attachments/annotate", json={**base, "rect": [0, 0, 1e300, 5]}).status_code == 422


def test_encryption_is_preserved(client, csv):
    doc = _open(make_pdf(1))
    enc = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    doc.close()
    locked = upload(client, enc, "locked.pdf")
    r = client.post("/api/attachments/add", json={"file_ids": [locked["file_id"], csv["file_id"]], "password": "u"})
    assert r.status_code == 200, r.text
    added = r.json()["outputs"][0]
    out = _open(download(client, added))
    assert out.needs_pass and out.authenticate("u") and out.embfile_names() == ["data.csv"]
    out.close()
    body = {"file_id": added["file_id"], "attachment_file_id": csv["file_id"], "password": "u"}
    r = client.post("/api/attachments/annotate", json=body)
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.needs_pass and out.authenticate("u")
    assert [a.type[1] for a in out[0].annots()] == ["FileAttachment"]
    out.close()


def test_extract_neutralises_active_mime_and_listing_caps_bombs(client, host, monkeypatch):
    pdf = pikepdf.open(mod.store.path(host["file_id"]))
    pdf.attachments["x.bin"] = pikepdf.AttachedFileSpec(pdf, b"<script>alert(1)</script>", mime_type="text/html")
    pdf.attachments["bomb.bin"] = pikepdf.AttachedFileSpec(pdf, b"\0" * 200_000, filename="bomb.bin")
    import io

    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    src = upload(client, buf.getvalue(), "crafted.pdf")
    r = client.post("/api/attachments/extract-one", json={"file_id": src["file_id"], "name": "x.bin"})
    assert r.status_code == 200, r.text
    assert r.json()["outputs"][0]["content_type"] == "application/octet-stream"
    assert mod.safe_mime("text/csv") == "text/csv" and mod.safe_mime("bad mime") == "application/octet-stream"

    monkeypatch.setattr(mod.settings, "max_upload_bytes", 100_000)
    lst = client.get(f"/api/attachments/{src['file_id']}").json()
    rows = {e["name"]: e for e in lst["embedded"]}
    assert rows["bomb.bin"]["too_large"] is True and rows["bomb.bin"]["checksum"] is None
    assert rows["x.bin"]["checksum"] is not None
    r = client.post("/api/attachments/extract-one", json={"file_id": src["file_id"], "name": "bomb.bin"})
    assert r.status_code == 413


def test_update_blank_relationship_means_keep(client, host, csv):
    out = _attach(client, host, csv, relationship="Data")["outputs"][0]
    body = {"file_id": out["file_id"], "name": "data.csv", "new_name": "d2.csv", "relationship": ""}
    r = client.post("/api/attachments/update", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["relationship"] == "Data" and r.json()["data"]["name"] == "d2.csv"


def test_listing_flags_risky_attachments(client, host, csv):
    import io

    pdf = pikepdf.open(mod.store.path(host["file_id"]))
    pdf.attachments["setup.exe"] = pikepdf.AttachedFileSpec(pdf, b"MZ\x90\x00", filename="setup.exe")
    pdf.attachments["page.html"] = pikepdf.AttachedFileSpec(pdf, b"<html></html>", filename="page.html")
    pdf.attachments["data.csv"] = pikepdf.AttachedFileSpec(pdf, CSV, filename="data.csv")
    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    src = upload(client, buf.getvalue(), "risky.pdf")
    lst = client.get(f"/api/attachments/{src['file_id']}").json()
    rows = {e["name"]: e for e in lst["embedded"]}
    assert rows["setup.exe"]["risky"] is True
    assert rows["page.html"]["risky"] is True
    assert rows["data.csv"]["risky"] is False
    assert lst["risky_count"] == 2
    assert mod.is_risky("x.SVG") and mod.is_risky("x.bin", "text/html") and not mod.is_risky("a.pdf")
