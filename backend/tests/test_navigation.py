from __future__ import annotations

import io

import pikepdf
import pymupdf

from .conftest import download, make_pdf, upload


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _out_doc(client, res: dict) -> pymupdf.Document:
    return _open(download(client, res["outputs"][0]))


# ---- page labels ----------------------------------------------------------------------------


def test_page_labels_roman_front_matter_and_readback(client):
    f = upload(client, make_pdf(6), "book.pdf")
    r = client.get(f"/api/navigation/page-labels/{f['file_id']}")
    assert r.status_code == 200, r.text
    assert r.json()["has_labels"] is False and [x["label"] for x in r.json()["labels"]] == [
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
    ]

    r = client.post(
        "/api/navigation/page-labels",
        json={"file_id": f["file_id"], "mode": "roman-front-matter", "front_pages": 2},
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert [x["label"] for x in res["data"]["labels"]] == ["i", "ii", "1", "2", "3", "4"]
    assert res["outputs"][0]["name"] == "book-labeled.pdf"
    doc = _out_doc(client, res)
    assert [p.get_label() for p in doc] == ["i", "ii", "1", "2", "3", "4"]
    assert doc[0].get_text().startswith("Hello Folio page 1")  # content untouched

    r = client.get(f"/api/navigation/page-labels/{res['outputs'][0]['file_id']}")
    body = r.json()
    assert body["has_labels"] is True
    assert body["ranges"] == [
        {"start_page": 1, "style": "r", "prefix": "", "first_number": 1},
        {"start_page": 3, "style": "D", "prefix": "", "first_number": 1},
    ]


def test_page_labels_compact_syntax_structured_and_clear(client):
    f = upload(client, make_pdf(6), "doc.pdf")
    r = client.post(
        "/api/navigation/page-labels",
        json={"file_id": f["file_id"], "ranges": "1:r; 3:D:1; 5:A:Appendix-"},
    )
    assert r.status_code == 200, r.text
    doc = _out_doc(client, r.json())
    assert [p.get_label() for p in doc] == ["i", "ii", "1", "2", "Appendix-A", "Appendix-B"]

    structured = [
        {"start_page": 1, "style": "none", "prefix": "Cover "},
        {"start_page": 2, "style": "R", "first_number": 4},
        {"start_page": 4, "style": "a", "prefix": "x-", "first_number": 2},
    ]
    r = client.post("/api/navigation/page-labels", json={"file_id": f["file_id"], "ranges": structured})
    assert r.status_code == 200, r.text
    labels = [x["label"] for x in r.json()["data"]["labels"]]
    assert labels == ["Cover ", "IV", "V", "x-b", "x-c", "x-d"]

    out = r.json()["outputs"][0]
    r = client.post("/api/navigation/page-labels", json={"file_id": out["file_id"], "mode": "clear"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["ranges"] == []
    assert [p.get_label() for p in _out_doc(client, r.json())] == ["", "", "", "", "", ""]


def test_page_labels_validation(client):
    f = upload(client, make_pdf(4), "doc.pdf")
    fid = f["file_id"]
    assert client.post("/api/navigation/page-labels", json={"file_id": fid, "ranges": "2:D"}).status_code == 400
    assert (
        client.post("/api/navigation/page-labels", json={"file_id": fid, "ranges": "1:D; 3:r; 2:D"}).status_code == 400
    )
    assert client.post("/api/navigation/page-labels", json={"file_id": fid, "ranges": "1:Q"}).status_code == 400
    assert client.post("/api/navigation/page-labels", json={"file_id": fid, "ranges": "1:D; 9:D"}).status_code == 400
    assert client.post("/api/navigation/page-labels", json={"file_id": fid, "ranges": ""}).status_code == 400
    assert (
        client.post(
            "/api/navigation/page-labels", json={"file_id": fid, "mode": "roman-front-matter", "front_pages": 5}
        ).status_code
        == 400
    )
    assert client.post("/api/navigation/page-labels", json={"ranges": "1:D"}).status_code == 400
    assert client.post("/api/navigation/page-labels", json={"file_id": "0" * 32, "ranges": "1:D"}).status_code == 404


# ---- named destinations -----------------------------------------------------------------------


def test_destinations_add_resolve_through_link_rename_remove(client):
    f = upload(client, make_pdf(4), "doc.pdf")
    fid = f["file_id"]
    r = client.get(f"/api/navigation/destinations/{fid}")
    assert r.status_code == 200 and r.json()["count"] == 0

    body = {
        "file_id": fid,
        "destinations": [
            {"name": "chap2", "page": 2},
            {"name": "zoomy", "page": 3, "kind": "XYZ", "x": 50, "y": 100, "zoom": 1.5},
        ],
    }
    r = client.post("/api/navigation/destinations", json=body)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["added"] == ["chap2", "zoomy"] and res["data"]["count"] == 2
    by_name = {d["name"]: d for d in res["data"]["destinations"]}
    assert (
        by_name["chap2"]["page"] == 2 and by_name["chap2"]["kind"] == "Fit" and by_name["chap2"]["status"] == "unused"
    )
    z = by_name["zoomy"]
    assert z["page"] == 3 and z["kind"] == "XYZ" and z["x"] == 50 and z["y"] == 100 and z["zoom"] == 1.5
    assert z["coords"] == [50.0, 742.0, 1.5]  # PDF user space: 842 - 100
    out1 = res["outputs"][0]
    names = _out_doc(client, res).resolve_names()
    assert names["chap2"]["page"] == 1 and names["zoomy"]["page"] == 2

    # a link to the named destination resolves to page 2
    r = client.post(
        "/api/navigation/links",
        json={
            "file_id": out1["file_id"],
            "links": [{"page": 1, "rect": [72, 60, 300, 80], "kind": "named", "name": "chap2"}],
        },
    )
    assert r.status_code == 200, r.text
    link_row = r.json()["data"]["links"][0]
    assert link_row["kind"] == "named" and link_row["name"] == "chap2" and link_row["target_page"] == 2
    out2 = r.json()["outputs"][0]
    doc = _open(download(client, out2))
    ln = doc[0].get_links()[0]
    assert ln["kind"] == pymupdf.LINK_NAMED and ln["nameddest"] == "chap2"
    assert doc.resolve_names()["chap2"]["page"] == 1

    r = client.get(f"/api/navigation/destinations/{out2['file_id']}")
    by_name = {d["name"]: d for d in r.json()["destinations"]}
    assert by_name["chap2"]["links"] == 1 and by_name["chap2"]["status"] == "used"
    assert r.json()["unused"] == ["zoomy"] and r.json()["dangling"] == []

    # single-entry shorthand updates an existing name
    r = client.post("/api/navigation/destinations", json={"file_id": out2["file_id"], "name": "zoomy", "page": 4})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["updated"] == ["zoomy"]
    out3 = r.json()["outputs"][0]

    # rename repoints the link
    r = client.post(
        "/api/navigation/destinations/rename", json={"file_id": out3["file_id"], "name": "chap2", "new_name": "intro"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["references_updated"] == 1
    out4 = r.json()["outputs"][0]
    doc = _open(download(client, out4))
    assert doc[0].get_links()[0]["nameddest"] == "intro" and doc.resolve_names()["intro"]["page"] == 1
    assert "chap2" not in doc.resolve_names()

    # remove via the dedicated endpoint and via action=remove on the generic one
    r = client.post("/api/navigation/destinations/remove", json={"file_id": out4["file_id"], "names": "zoomy, nope"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["removed"] == ["zoomy"] and any("nope" in w for w in r.json()["warnings"])
    out5 = r.json()["outputs"][0]
    r = client.post(
        "/api/navigation/destinations", json={"file_id": out5["file_id"], "action": "remove", "names": ["intro"]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["count"] == 0 and any("still used" in w for w in r.json()["warnings"])
    assert r.json()["data"]["dangling"] == ["intro"]

    # errors
    assert (
        client.post("/api/navigation/destinations/remove", json={"file_id": fid, "names": ["ghost"]}).status_code == 404
    )
    assert (
        client.post(
            "/api/navigation/destinations/rename", json={"file_id": fid, "name": "ghost", "new_name": "x"}
        ).status_code
        == 404
    )
    assert (
        client.post("/api/navigation/destinations", json={"file_id": fid, "name": "bad", "page": 99}).status_code == 400
    )
    assert client.post("/api/navigation/destinations", json={"file_id": fid}).status_code == 400


def test_destinations_keep_existing_and_legacy_entries(client):
    import pikepdf

    doc = _open(make_pdf(3))
    data = doc.tobytes()
    pdf = pikepdf.open(__import__("io").BytesIO(data))
    pdf.Root.Dests = pikepdf.Dictionary(old=pikepdf.Array([pdf.pages[2].obj, pikepdf.Name.Fit]))
    nt = pikepdf.NameTree.new(pdf)
    nt["tree"] = pikepdf.Array([pdf.pages[1].obj, pikepdf.Name.FitH, 700])
    pdf.Root.Names = pikepdf.Dictionary(Dests=nt.obj)
    buf = __import__("io").BytesIO()
    pdf.save(buf)
    f = upload(client, buf.getvalue(), "legacy.pdf")

    r = client.get(f"/api/navigation/destinations/{f['file_id']}")
    rows = {d["name"]: d for d in r.json()["destinations"]}
    assert rows["old"]["source"] == "legacy" and rows["old"]["page"] == 3
    assert rows["tree"]["kind"] == "FitH" and rows["tree"]["y"] == 142  # 842 - 700

    r = client.post("/api/navigation/destinations", json={"file_id": f["file_id"], "name": "new", "page": 1})
    assert r.status_code == 200, r.text
    assert any("legacy" in w for w in r.json()["warnings"])
    names = _out_doc(client, r.json()).resolve_names()
    assert {k: v["page"] for k, v in names.items()} == {"old": 2, "tree": 1, "new": 0}


# ---- links ----------------------------------------------------------------------------------


def test_links_add_list_update_remove(client):
    f = upload(client, make_pdf(3), "doc.pdf")
    fid = f["file_id"]
    links = [
        {
            "page": 1,
            "rect": [72, 50, 200, 70],
            "kind": "uri",
            "uri": "www.example.com",
            "border_width": 1,
            "border_color": "#ff0000",
        },
        {
            "page": 1,
            "rect": [72, 80, 200, 100],
            "kind": "page",
            "target_page": 3,
            "fit": "XYZ",
            "x": 10,
            "y": 100,
            "zoom": 2,
        },
        {"page": 1, "rect": [72, 110, 200, 130], "kind": "page", "target_page": 2},
        {
            "page": 2,
            "rect": [72, 50, 200, 70],
            "kind": "remote",
            "file": "other.pdf",
            "target_page": 5,
            "new_window": True,
            "border_style": "dashed",
            "border_width": 2,
            "highlight": "outline",
        },
        {"page": 2, "rect": [72, 80, 200, 100], "kind": "remote", "file": "other.pdf", "remote_name": "sec1"},
        {
            "page": 2,
            "rect": [72, 110, 200, 130],
            "kind": "mailto",
            "email": "ada@example.com",
            "subject": "Hi there",
            "body": "a&b",
        },
    ]
    r = client.post("/api/navigation/links", json={"file_id": fid, "links": links})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["created"] == 6 and len(res["data"]["xrefs"]) == 6
    out = res["outputs"][0]

    r = client.get(f"/api/navigation/links/{out['file_id']}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 6 and body["kinds"] == {"uri": 1, "page": 2, "remote": 2, "mailto": 1}
    rows = body["links"]
    uri = rows[0]
    assert uri["kind"] == "uri" and uri["uri"] == "https://www.example.com" and uri["rect"] == [72, 50, 200, 70]
    assert uri["border_width"] == 1 and uri["border_color"] == "#ff0000" and uri["border_style"] == "solid"
    xyz = rows[1]
    assert xyz["kind"] == "page" and xyz["target_page"] == 3 and xyz["view"]["kind"] == "XYZ"
    assert xyz["view"]["x"] == 10 and xyz["view"]["y"] == 100 and xyz["view"]["zoom"] == 2
    assert rows[2]["view"]["kind"] == "Fit" and rows[2]["target_page"] == 2 and rows[2]["border_width"] == 0
    remote = rows[3]
    assert remote["kind"] == "remote" and remote["file"] == "other.pdf" and remote["target_page"] == 5
    assert remote["new_window"] is True and remote["border_style"] == "dashed" and remote["highlight"] == "outline"
    assert rows[4]["remote_name"] == "sec1" and rows[4]["target"] == "other.pdf #sec1"
    mail = rows[5]
    assert (
        mail["kind"] == "mailto"
        and mail["email"] == "ada@example.com"
        and mail["subject"] == "Hi there"
        and mail["body"] == "a&b"
    )
    assert mail["uri"] == "mailto:ada@example.com?subject=Hi%20there&body=a%26b"

    doc = _open(download(client, out))
    fl = doc[0].get_links()
    assert fl[0]["uri"] == "https://www.example.com" and fl[1]["page"] == 2 and fl[2]["page"] == 1
    assert "/Fit" in doc.xref_get_key(fl[2]["xref"], "A/D")[1]
    assert doc.xref_get_key(fl[0]["xref"], "C") == ("array", "[1 0 0]")
    assert doc[0].get_text().startswith("Hello Folio page 1")

    # update appearance only keeps the xref; changing the destination recreates the annotation
    xref = rows[0]["xref"]
    r = client.post(
        "/api/navigation/links/update",
        json={"file_id": out["file_id"], "page": 1, "xref": xref, "border_width": 3, "highlight": "push"},
    )
    assert r.status_code == 200, r.text
    upd = r.json()["data"]["links"][0]
    assert (
        upd["xref"] == xref
        and upd["border_width"] == 3
        and upd["highlight"] == "push"
        and upd["uri"] == "https://www.example.com"
    )
    out2 = r.json()["outputs"][0]
    r = client.post(
        "/api/navigation/links/update",
        json={"file_id": out2["file_id"], "page": 1, "xref": xref, "kind": "page", "target_page": 2},
    )
    assert r.status_code == 200, r.text
    upd = r.json()["data"]["links"][0]
    assert upd["kind"] == "page" and upd["target_page"] == 2 and upd["rect"] == [72, 50, 200, 70]
    out3 = r.json()["outputs"][0]
    assert client.get(f"/api/navigation/links/{out3['file_id']}").json()["count"] == 6

    # remove by xref, then everything on page 2
    r = client.post(
        "/api/navigation/links/remove", json={"file_id": out3["file_id"], "xrefs": [rows[1]["xref"], rows[2]["xref"]]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["removed"] == 2
    out4 = r.json()["outputs"][0]
    r = client.post("/api/navigation/links/remove", json={"file_id": out4["file_id"], "all": True, "page": 2})
    assert r.json()["data"]["removed"] == 3
    left = client.get(f"/api/navigation/links/{r.json()['outputs'][0]['file_id']}").json()
    assert left["count"] == 1 and left["links"][0]["page"] == 1

    # errors
    assert (
        client.post(
            "/api/navigation/links/update", json={"file_id": fid, "page": 1, "xref": 999999, "border_width": 1}
        ).status_code
        == 404
    )
    assert client.post("/api/navigation/links/remove", json={"file_id": fid, "xrefs": [999999]}).status_code == 404
    assert client.post("/api/navigation/links/remove", json={"file_id": fid}).status_code == 400
    bad = [{"page": 1, "rect": [0, 0, 10, 10], "kind": "page", "target_page": 42}]
    assert client.post("/api/navigation/links", json={"file_id": fid, "links": bad}).status_code == 400
    bad = [{"page": 1, "rect": [0, 0, 10, 10], "kind": "uri"}]
    assert client.post("/api/navigation/links", json={"file_id": fid, "links": bad}).status_code == 400
    bad = [{"page": 1, "rect": [0, 0, 10, 10], "kind": "mailto", "email": "not-an-email"}]
    assert client.post("/api/navigation/links", json={"file_id": fid, "links": bad}).status_code == 400
    bad = [{"page": 9, "rect": [0, 0, 10, 10], "kind": "uri", "uri": "https://x.y"}]
    assert client.post("/api/navigation/links", json={"file_id": fid, "links": bad}).status_code == 400


def test_links_on_rotated_page_use_displayed_space(client):
    doc = _open(make_pdf(1))
    doc[0].set_rotation(90)
    f = upload(client, doc.tobytes(), "rot.pdf")
    rect = [100, 20, 300, 40]
    r = client.post(
        "/api/navigation/links",
        json={"file_id": f["file_id"], "links": [{"page": 1, "rect": rect, "kind": "uri", "uri": "https://a.b"}]},
    )
    assert r.status_code == 200, r.text
    row = r.json()["data"]["links"][0]
    assert row["rect"] == rect
    out = _out_doc(client, r.json())
    assert list(pymupdf.Rect(out[0].get_links()[0]["from"]).normalize()) == rect


# ---- auto-link ------------------------------------------------------------------------------


def _text_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Visit https://example.com/path?a=1. Mail me: ada@example.com, thanks", fontsize=11)
    page.insert_text((72, 100), "Also see www.folio.test/docs (and ftp://files.example.org/x).", fontsize=11)
    page.insert_text((72, 130), "No links here, just a sentence ending with a period.", fontsize=11)
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Second page: https://second.example/page", fontsize=11)
    return doc.tobytes()


def test_autolink_creates_links_once(client):
    f = upload(client, _text_pdf(), "text.pdf")
    r = client.post("/api/navigation/autolink", json={"file_id": f["file_id"], "underline": True})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["created"] == 5
    targets = {ln["target"] for ln in data["links"]}
    assert targets == {
        "https://example.com/path?a=1",
        "mailto:ada@example.com",
        "https://www.folio.test/docs",
        "ftp://files.example.org/x",
        "https://second.example/page",
    }
    assert {ln["page"] for ln in data["links"]} == {1, 2}
    out = r.json()["outputs"][0]
    doc = _open(download(client, out))
    links = doc[0].get_links()
    assert len(links) == 4 and all(ln["kind"] == pymupdf.LINK_URI for ln in links)
    url_link = next(ln for ln in links if ln["uri"] == "https://example.com/path?a=1")
    hit = doc[0].search_for("https://example.com/path?a=1")[0]
    assert pymupdf.Rect(url_link["from"]).intersects(hit)
    assert doc.xref_get_key(url_link["xref"], "BS/S") == ("name", "/U")
    assert doc[0].get_text().startswith("Visit https://example.com/path?a=1.")

    # a second pass finds everything already linked
    r = client.post("/api/navigation/autolink", json={"file_id": out["file_id"]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["created"] == 0 and r.json()["data"]["skipped_existing"] == 5

    # restrict kinds and pages
    r = client.post("/api/navigation/autolink", json={"file_id": f["file_id"], "urls": False, "pages": "1"})
    assert r.json()["data"]["created"] == 1 and r.json()["data"]["links"][0]["kind"] == "mailto"
    assert (
        client.post(
            "/api/navigation/autolink", json={"file_id": f["file_id"], "urls": False, "emails": False}
        ).status_code
        == 400
    )
    assert client.post("/api/navigation/autolink", json={"file_id": f["file_id"], "pages": "zz"}).status_code == 400


def test_destinations_report_bookmark_references_and_rename(client):
    import io

    import pikepdf

    pdf = pikepdf.open(io.BytesIO(make_pdf(3)))
    nt = pikepdf.NameTree.new(pdf)
    nt["toc-target"] = pikepdf.Array([pdf.pages[2].obj, pikepdf.Name.Fit])
    nt["orphan"] = pikepdf.Array([pdf.pages[0].obj, pikepdf.Name.Fit])
    pdf.Root.Names = pikepdf.Dictionary(Dests=nt.obj)
    outlines = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Outlines, Count=2))
    item = pdf.make_indirect(
        pikepdf.Dictionary(Title=pikepdf.String("Chapter"), Parent=outlines, Dest=pikepdf.String("toc-target"))
    )
    missing = pdf.make_indirect(
        pikepdf.Dictionary(
            Title=pikepdf.String("Broken"),
            Parent=outlines,
            Prev=item,
            A=pikepdf.Dictionary(S=pikepdf.Name.GoTo, D=pikepdf.String("nowhere")),
        )
    )
    item.Next = missing
    outlines.First, outlines.Last = item, missing
    pdf.Root.Outlines = outlines
    buf = io.BytesIO()
    pdf.save(buf)
    f = upload(client, buf.getvalue(), "toc.pdf")

    r = client.get(f"/api/navigation/destinations/{f['file_id']}")
    assert r.status_code == 200, r.text
    body = r.json()
    rows = {d["name"]: d for d in body["destinations"]}
    assert rows["toc-target"]["bookmarks"] == 1 and rows["toc-target"]["page"] == 3
    assert body["unused"] == ["orphan"] and body["dangling"] == ["nowhere"]

    r = client.post(
        "/api/navigation/destinations/rename",
        json={"file_id": f["file_id"], "renames": [{"name": "toc-target", "new_name": "chapter-3"}]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["references_updated"] == 1
    doc = _out_doc(client, r.json())
    toc = doc.get_toc()
    assert toc[0][1] == "Chapter" and toc[0][2] == 3
    assert doc.resolve_names()["chapter-3"]["page"] == 2

    # renaming onto an existing name is refused
    r = client.post(
        "/api/navigation/destinations/rename",
        json={"file_id": f["file_id"], "name": "toc-target", "new_name": "orphan"},
    )
    assert r.status_code == 400


def test_links_list_and_update_named_and_other_actions(client):
    doc = _open(make_pdf(2))
    page = doc[0]
    page.insert_link({"kind": pymupdf.LINK_LAUNCH, "from": pymupdf.Rect(10, 10, 50, 30), "file": "notes.txt"})
    f = upload(client, doc.tobytes(), "acts.pdf")
    r = client.get(f"/api/navigation/links/{f['file_id']}")
    assert r.status_code == 200, r.text
    assert r.json()["kinds"] == {"launch": 1} and r.json()["links"][0]["file"] == "notes.txt"

    xref = r.json()["links"][0]["xref"]
    r = client.post(
        "/api/navigation/links/update",
        json={"file_id": f["file_id"], "page": 1, "xref": xref, "kind": "named", "name": "missing-dest"},
    )
    assert r.status_code == 200, r.text
    row = r.json()["data"]["links"][0]
    assert row["kind"] == "named" and row["name"] == "missing-dest" and row["status"] == "dangling"
    assert client.get("/api/navigation/links/" + "0" * 32).status_code == 404


def test_destinations_on_encrypted_pdf_keep_encryption(client):
    doc = _open(make_pdf(2))
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="own")
    f = upload(client, data, "locked.pdf")
    body = {"file_id": f["file_id"], "name": "p2", "page": 2}
    assert client.post("/api/navigation/destinations", json=body).status_code in (400, 401)
    r = client.post("/api/navigation/destinations", json={**body, "password": "pw"})
    assert r.status_code == 200, r.text
    out = _out_doc(client, r.json())
    assert out.needs_pass
    assert out.authenticate("pw") and out.resolve_names()["p2"]["page"] == 1
    links = [{"page": 1, "rect": [72, 50, 200, 70], "kind": "named", "name": "p2"}]
    r = client.post(
        "/api/navigation/links", json={"file_id": r.json()["outputs"][0]["file_id"], "password": "pw", "links": links}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["links"][0]["target_page"] == 2


# ---- escaping, unicode, regressions -------------------------------------------------------------


def _link_actions(data: bytes) -> list:
    import pikepdf

    out = []
    with pikepdf.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            for a in page.obj.get("/Annots", []):
                if a.get("/Subtype") == "/Link":
                    out.append(a.get("/A"))
        return [
            {str(k): (str(v) if not isinstance(v, pikepdf.Dictionary) else dict(v)) for k, v in a.items()} for a in out
        ]


BS = chr(92)  # a backslash
SLASHED = "back" + BS + "slash)"


def test_link_strings_cannot_inject_pdf_objects(client):
    f = upload(client, make_pdf(3), "doc.pdf")
    fid = f["file_id"]
    rect = [50, 50, 200, 80]
    links = [
        {"page": 1, "rect": rect, "kind": "uri", "uri": "https://a.example)/S/JavaScript/JS(app.alert(1)"},
        {"page": 1, "rect": rect, "kind": "uri", "uri": "https://x.y/a" + BS + "b"},
        {"page": 1, "rect": rect, "kind": "named", "name": "a)/S/JavaScript/JS(app.alert(2)"},
        {"page": 1, "rect": rect, "kind": "remote", "file": "x.pdf)/S/Launch/F(calc.exe", "target_page": 1},
    ]
    r = client.post("/api/navigation/links", json={"file_id": fid, "links": links})
    assert r.status_code == 200, r.text
    rows = r.json()["data"]["links"]
    assert [x["kind"] for x in rows] == ["uri", "uri", "named", "remote"]
    assert rows[0]["uri"] == "https://a.example)/S/JavaScript/JS(app.alert(1)"
    assert rows[1]["uri"] == "https://x.y/a" + BS + "b"
    assert rows[2]["name"] == "a)/S/JavaScript/JS(app.alert(2)"
    assert rows[3]["file"] == "x.pdf)/S/Launch/F(calc.exe"
    data = download(client, r.json()["outputs"][0])
    for a in _link_actions(data):
        assert "/JS" not in a and a["/S"] in ("/URI", "/GoTo", "/GoToR")


def test_named_link_to_unicode_destination_resolves(client):
    f = upload(client, make_pdf(4), "doc.pdf")
    r = client.post(
        "/api/navigation/destinations",
        json={
            "file_id": f["file_id"],
            "destinations": [
                {"name": "Kapitel-Ü", "page": 3},
                {"name": "章节一", "page": 2},
                {"name": SLASHED, "page": 4},
            ],
        },
    )
    assert r.status_code == 200, r.text
    fid = r.json()["outputs"][0]["file_id"]
    rect = [50, 50, 200, 80]
    links = [
        {"page": 1, "rect": rect, "kind": "named", "name": "Kapitel-Ü"},
        {"page": 1, "rect": [50, 100, 200, 130], "kind": "named", "name": "章节一"},
        {"page": 1, "rect": [50, 150, 200, 180], "kind": "named", "name": SLASHED},
        {"page": 1, "rect": [50, 200, 200, 230], "kind": "remote", "file": "Résumé (final).pdf", "target_page": 2},
    ]
    r = client.post("/api/navigation/links", json={"file_id": fid, "links": links})
    assert r.status_code == 200, r.text
    rows = r.json()["data"]["links"]
    assert [(x.get("name"), x.get("target_page"), x.get("status")) for x in rows[:3]] == [
        ("Kapitel-Ü", 3, None),
        ("章节一", 2, None),
        (SLASHED, 4, None),
    ]
    assert rows[3]["file"] == "Résumé (final).pdf" and rows[3]["target_page"] == 2
    data = download(client, r.json()["outputs"][0])
    import pikepdf

    with pikepdf.open(io.BytesIO(data)) as pdf:
        tree = list(pdf.Root.Names.Dests.Names)
        keys = {bytes(tree[i]) for i in range(0, len(tree), 2)}
        link_names = [bytes(a.A.D) for a in pdf.pages[0].Annots if a.A.S == "/GoTo"]
    # the link strings are byte-identical to the name-tree keys (how viewers match them)
    assert len(link_names) == 3 and set(link_names) == keys
    # PyMuPDF's get_links mis-decodes non-ASCII named dests itself, so only check the ASCII one there
    doc = _open(data)
    assert [ln.get("page") for ln in doc[0].get_links() if ln.get("nameddest") == SLASHED] == [3]
    r = client.get(f"/api/navigation/destinations/{r.json()['outputs'][0]['file_id']}")
    d = r.json()
    assert d["dangling"] == [] and d["unused"] == [] and d["count"] == 3


def test_autolink_url_containing_email_wins(client):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Link https://x.example/?to=bob@corp.com end", fontsize=11)
    page.insert_text((72, 140), "Mail alice@corp.com", fontsize=11)
    f = upload(client, doc.tobytes(), "t.pdf")
    r = client.post("/api/navigation/autolink", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    targets = sorted(x["target"] for x in r.json()["data"]["links"])
    assert targets == ["https://x.example/?to=bob@corp.com", "mailto:alice@corp.com"]


def test_link_update_keeps_style_and_xyz_nulls(client):
    f = upload(client, make_pdf(4), "doc.pdf")
    r = client.post(
        "/api/navigation/links",
        json={
            "file_id": f["file_id"],
            "links": [
                {"page": 1, "rect": [50, 50, 200, 80], "kind": "page", "target_page": 2, "fit": "XYZ", "y": 100},
                {
                    "page": 1,
                    "rect": [50, 100, 200, 130],
                    "kind": "remote",
                    "file": "o.pdf",
                    "target_page": 1,
                    "fit": "XYZ",
                    "y": 50,
                },
            ],
        },
    )
    assert r.status_code == 200, r.text
    rows = r.json()["data"]["links"]
    v = rows[0]["view"]
    assert v["kind"] == "XYZ" and v["x"] is None and abs(v["y"] - 100) < 0.5
    assert v["coords"][0] is None and v["coords"][2] is None
    data = download(client, r.json()["outputs"][0])
    d = _link_actions(data)[1]["/D"]
    assert "null" in d.lower() or "None" in d

    fid = r.json()["outputs"][0]["file_id"]
    xref = rows[0]["xref"]
    r = client.post(
        "/api/navigation/links/update",
        json={
            "file_id": fid,
            "page": 1,
            "xref": xref,
            "highlight": "push",
            "border_width": 2,
            "border_color": "#ff0000",
        },
    )
    assert r.status_code == 200, r.text
    fid = r.json()["outputs"][0]["file_id"]
    r = client.post(
        "/api/navigation/links/update",
        json={"file_id": fid, "page": 1, "xref": xref, "kind": "page", "target_page": 4},
    )
    assert r.status_code == 200, r.text
    row = r.json()["data"]["links"][0]
    assert row["target_page"] == 4
    assert row["highlight"] == "push" and row["border_width"] == 2 and row["border_color"] == "#ff0000"

    r = client.post(
        "/api/navigation/links/remove", json={"file_id": r.json()["outputs"][0]["file_id"], "xrefs": [row["xref"]]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["removed"] == 1 and len(r.json()["data"]["links"]) == 1


def test_page_labels_numeric_prefix_whitespace_and_all_roman(client):
    f = upload(client, make_pdf(4), "doc.pdf")
    fid = f["file_id"]
    r = client.post("/api/navigation/page-labels", json={"file_id": fid, "ranges": "1:D::2024-; 3:none:Cover "})
    assert r.status_code == 200, r.text
    assert [x["label"] for x in r.json()["data"]["labels"]] == ["2024-1", "2024-2", "Cover ", "Cover "]
    r = client.post("/api/navigation/page-labels", json={"file_id": fid, "ranges": "1:D:2024"})
    assert [x["label"] for x in r.json()["data"]["labels"]] == ["2024", "2025", "2026", "2027"]
    assert client.post("/api/navigation/page-labels", json={"file_id": fid, "ranges": "1:D:x:y"}).status_code == 400
    r = client.post(
        "/api/navigation/page-labels", json={"file_id": fid, "mode": "roman-front-matter", "front_pages": 4}
    )
    assert r.status_code == 200, r.text
    assert [x["label"] for x in r.json()["data"]["labels"]] == ["i", "ii", "iii", "iv"]


# ---- articles ---------------------------------------------------------------------------------------


def _pike(data: bytes):
    return pikepdf.open(io.BytesIO(data))


def _beads_in_order(thread) -> list:
    first = thread.F
    out, bead = [first], first.N
    while bead.objgen != first.objgen and len(out) < 100:
        out.append(bead)
        bead = bead.N
    return out


def test_articles_create_list_update_delete(client):
    f = upload(client, make_pdf(3), "articles.pdf")
    fid = f["file_id"]
    r = client.get(f"/api/navigation/articles/{fid}")
    assert r.status_code == 200 and r.json() == {"count": 0, "articles": []}

    beads = [
        {"page": 1, "rect": [72, 72, 300, 400]},
        {"page": 1, "rect": [310, 72, 520, 400]},
        {"page": 3, "rect": [72, 100, 520, 700]},
    ]
    r = client.post("/api/navigation/articles", json={"file_id": fid, "title": "Lead story", "beads": beads})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["index"] == 0 and data["articles"][0]["title"] == "Lead story"
    got = data["articles"][0]["beads"]
    assert [b["page"] for b in got] == [1, 1, 3]
    assert got[0]["rect"] == [72.0, 72.0, 300.0, 400.0] and got[2]["rect"] == [72.0, 100.0, 520.0, 700.0]
    out1 = r.json()["outputs"][0]
    listed = client.get(f"/api/navigation/articles/{out1['file_id']}").json()
    assert listed["count"] == 1 and listed["articles"][0]["beads"] == got

    with _pike(download(client, out1)) as pdf:
        (thread,) = list(pdf.Root.Threads)
        assert thread.Type == "/Thread" and str(thread.I.Title) == "Lead story"
        chain = _beads_in_order(thread)
        assert len(chain) == 3
        # circular: /N forward, /V backward, every bead knows its thread, page and rect
        for i, bead in enumerate(chain):
            assert bead.Type == "/Bead"
            assert bead.N.objgen == chain[(i + 1) % 3].objgen
            assert bead.V.objgen == chain[(i - 1) % 3].objgen
            assert bead.T.objgen == thread.objgen
        assert chain[0].P.objgen == pdf.pages[0].obj.objgen and chain[2].P.objgen == pdf.pages[2].obj.objgen
        # PDF user space (bottom-left origin): displayed top 72 on an 842 pt page is y = 770
        assert [float(v) for v in chain[0].R] == [72.0, 442.0, 300.0, 770.0]
        # each page's /B lists its beads in order
        assert [b.objgen for b in pdf.pages[0].obj.B] == [chain[0].objgen, chain[1].objgen]
        assert "/B" not in pdf.pages[1].obj
        assert [b.objgen for b in pdf.pages[2].obj.B] == [chain[2].objgen]

    # a second article, then retitle and replace the first one's beads
    r = client.post(
        "/api/navigation/articles",
        json={"file_id": out1["file_id"], "beads": [{"page": 2, "rect": [50, 50, 200, 200]}]},
    )
    out2 = r.json()["outputs"][0]
    assert r.json()["data"]["title"] == "Article 2" and r.json()["data"]["index"] == 1
    r = client.put(
        "/api/navigation/articles/0",
        json={"file_id": out2["file_id"], "title": "Renamed", "beads": [{"page": 2, "rect": [300, 300, 500, 500]}]},
    )
    assert r.status_code == 200, r.text
    arts = r.json()["data"]["articles"]
    assert arts[0]["title"] == "Renamed" and arts[0]["beads"] == [{"page": 2, "rect": [300.0, 300.0, 500.0, 500.0]}]
    assert arts[1]["title"] == "Article 2"
    out3 = r.json()["outputs"][0]
    with _pike(download(client, out3)) as pdf:
        assert "/B" not in pdf.pages[0].obj and "/B" not in pdf.pages[2].obj  # stale beads are gone
        assert len(pdf.pages[1].obj.B) == 2
        t0 = pdf.Root.Threads[0]
        assert t0.F.N.objgen == t0.F.objgen and t0.F.V.objgen == t0.F.objgen  # one bead links to itself
        assert not [o for o in pdf.objects if isinstance(o, pikepdf.Dictionary) and o.get("/Type") == "/Bead"][2:]

    # retitle only keeps the beads
    r = client.put("/api/navigation/articles/1", json={"file_id": out3["file_id"], "title": "Sidebar"})
    out4 = r.json()["outputs"][0]
    assert r.json()["data"]["articles"][1]["beads"] == arts[1]["beads"]

    # delete the first article: its bead leaves page 2's /B, the other stays
    r = client.request("DELETE", "/api/navigation/articles/0", json={"file_id": out4["file_id"]})
    assert r.status_code == 200, r.text
    arts = r.json()["data"]["articles"]
    assert [a["title"] for a in arts] == ["Sidebar"]
    with _pike(download(client, r.json()["outputs"][0])) as pdf:
        assert len(pdf.Root.Threads) == 1 and len(pdf.pages[1].obj.B) == 1
        assert pdf.pages[1].obj.B[0].objgen == pdf.Root.Threads[0].F.objgen
        out5 = r.json()["outputs"][0]
    r = client.request("DELETE", "/api/navigation/articles/0", json={"file_id": out5["file_id"]})
    with _pike(download(client, r.json()["outputs"][0])) as pdf:
        assert "/Threads" not in pdf.Root and "/B" not in pdf.pages[1].obj


def test_articles_validation_and_gating(client):
    from app import plans

    f = upload(client, make_pdf(2), "a.pdf")
    fid = f["file_id"]
    bad_page = {"file_id": fid, "beads": [{"page": 5, "rect": [0, 0, 100, 100]}]}
    assert client.post("/api/navigation/articles", json=bad_page).status_code == 400
    off_page = {"file_id": fid, "beads": [{"page": 1, "rect": [900, 900, 1000, 1000]}]}
    assert client.post("/api/navigation/articles", json=off_page).status_code == 400
    assert client.post("/api/navigation/articles", json={"file_id": fid, "beads": []}).status_code == 422
    assert client.put("/api/navigation/articles/0", json={"file_id": fid, "title": "x"}).status_code == 404
    assert client.put("/api/navigation/articles/0", json={"file_id": fid}).status_code == 400
    assert client.request("DELETE", "/api/navigation/articles/3", json={"file_id": fid}).status_code == 404
    assert plans.ROUTE_TOOLS[("PUT", "/api/navigation/articles/{index}")] == "articles"
    assert plans.ROUTE_TOOLS[("DELETE", "/api/navigation/articles/{index}")] == "articles"
    assert plans.TOOL_TIERS["articles"] == "plus"


def test_articles_on_rotated_page_round_trip(client):
    import pymupdf as fitz

    doc = fitz.open()
    doc.new_page(width=595, height=842).set_rotation(90)
    data = doc.tobytes()
    f = upload(client, data, "rot.pdf")
    bead = {"page": 1, "rect": [100, 50, 400, 300]}
    r = client.post("/api/navigation/articles", json={"file_id": f["file_id"], "beads": [bead]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["articles"][0]["beads"][0]["rect"] == [100.0, 50.0, 400.0, 300.0]


def test_list_articles_by_post_keeps_password_out_of_url(client):
    doc = pymupdf.open(stream=make_pdf(2), filetype="pdf")
    f = upload(client, doc.tobytes(), "a.pdf")
    doc.close()
    r = client.post(
        "/api/navigation/articles",
        json={"file_id": f["file_id"], "title": "Story", "beads": [{"page": 1, "rect": [50, 50, 200, 200]}]},
    )
    assert r.status_code == 200, r.text
    data = download(client, r.json()["outputs"][0])
    with pikepdf.open(io.BytesIO(data)) as pdf:
        buf = io.BytesIO()
        pdf.save(buf, encryption=pikepdf.Encryption(owner="o", user="u"))
    locked = upload(client, buf.getvalue(), "locked.pdf")
    assert client.post("/api/navigation/articles/list", json={"file_id": locked["file_id"]}).status_code == 401
    ok = client.post("/api/navigation/articles/list", json={"file_id": locked["file_id"], "password": "u"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["count"] == 1 and ok.json()["articles"][0]["title"] == "Story"
