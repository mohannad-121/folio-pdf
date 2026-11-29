from __future__ import annotations

import datetime as _dt
import json

import pymupdf

from .conftest import download, make_pdf, upload


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _info(doc: pymupdf.Document, key: str) -> str | None:
    kind, value = doc.xref_get_key(-1, "Info")
    if kind != "xref":
        return None
    k, v = doc.xref_get_key(int(value.split()[0]), key)
    return v if k == "string" else None


def _blank_pdf(pages: int = 2) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page(width=612, height=792)
    return doc.tobytes()


def _image_pdf() -> bytes:
    """One page with text, a vector rectangle and a raster image (to prove removal leaves them alone)."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Contract body text", fontsize=12)
    page.draw_rect(pymupdf.Rect(72, 100, 300, 160), color=(0, 0, 1), fill=(0.9, 0.9, 1))
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 40), 0)
    pix.clear_with(120)
    page.insert_image(pymupdf.Rect(320, 100, 440, 180), pixmap=pix)
    return doc.tobytes()


def _rotated_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Landscape scan", fontsize=12)
    page.set_rotation(90)
    return doc.tobytes()


def _stamp(client, ids: list[str], **opts) -> dict:
    r = client.post("/api/legal/bates", json={"file_ids": ids, **opts})
    assert r.status_code == 200, r.text
    return r.json()


# ---- numbering -------------------------------------------------------------------------------


def test_bates_runs_continuously_across_files(client):
    a = upload(client, make_pdf(3, "Alpha"), "a.pdf")
    b = upload(client, make_pdf(3, "Beta"), "b.pdf")
    res = _stamp(client, [a["file_id"], b["file_id"]], prefix="ABC", start=1, digits=6)
    assert len(res["outputs"]) == 2
    assert res["data"]["next_number"] == 7 and res["data"]["next_label"] == "ABC000007"
    assert res["data"]["pages_stamped"] == 6
    ranges = res["data"]["ranges"]
    assert [(r["file"], r["first"], r["last"], r["count"]) for r in ranges] == [
        ("a.pdf", "ABC000001", "ABC000003", 3),
        ("b.pdf", "ABC000004", "ABC000006", 3),
    ]
    assert ranges[0]["pages"] == "1-3" and ranges[1]["first_number"] == 4
    assert res["outputs"][0]["name"] == "a-bates.pdf"

    doc_a = _open(download(client, res["outputs"][0]))
    doc_b = _open(download(client, res["outputs"][1]))
    for i in range(3):
        assert f"ABC00000{i + 1}" in doc_a[i].get_text()
        assert f"ABC00000{i + 4}" in doc_b[i].get_text()
        assert "Alpha page" in doc_a[i].get_text()  # original content kept
    # searchable text, not an annotation
    assert doc_a[0].search_for("ABC000001") and not list(doc_a[0].annots())
    # stamp sits in the bottom-right corner by default
    rect = doc_a[0].search_for("ABC000001")[0]
    assert rect.x1 <= 595 - 36 + 1 and rect.y1 >= 842 - 36 - 12
    # Info record
    assert _info(doc_a, "FolioBates") == "ABC|1|3"
    assert _info(doc_b, "FolioBates") == "ABC|4|6"
    spec = json.loads(_info(doc_b, "FolioBatesSpec"))[-1]
    assert spec["position"] == "bottom-right" and spec["pages"] == "1-3" and spec["first"] == 4


def test_padding_start_suffix_extra_and_date(client):
    f = upload(client, make_pdf(2), "doc.pdf")
    res = _stamp(
        client,
        [f["file_id"]],
        prefix="DEF-",
        suffix="-X",
        start=42,
        digits=4,
        extra_text="CONFIDENTIAL",
        date=True,
        position="top-left",
        font="cour",
        font_size=9,
        color="#ff0000",
    )
    doc = _open(download(client, res["outputs"][0]))
    today = _dt.date.today().isoformat()
    t0, t1 = doc[0].get_text(), doc[1].get_text()
    assert "DEF-0042-X" in t0 and "DEF-0043-X" in t1
    assert "CONFIDENTIAL" in t0 and today in t0
    assert res["data"]["ranges"][0]["first"] == "DEF-0042-X" and res["data"]["next_number"] == 44
    rect = doc[0].search_for("DEF-0042-X")[0]
    assert rect.x0 >= 35 and rect.y0 < 60  # top-left
    spans = [s for b in doc[0].get_text("dict")["blocks"] for ln in b.get("lines", []) for s in ln["spans"]]
    stamp = next(s for s in spans if "DEF-0042-X" in s["text"])
    assert "Cour" in stamp["font"] and stamp["color"] == 0xFF0000


def test_rename_outputs_to_range(client):
    a = upload(client, make_pdf(3), "a.pdf")
    b = upload(client, make_pdf(2), "b.pdf")
    res = _stamp(client, [a["file_id"], b["file_id"]], prefix="ABC", also_rename=True)
    assert [o["name"] for o in res["outputs"]] == ["ABC000001-000003.pdf", "ABC000004-000005.pdf"]
    assert [r["output"] for r in res["data"]["ranges"]] == ["ABC000001-000003.pdf", "ABC000004-000005.pdf"]


def test_pages_and_skip_first_pages(client):
    f = upload(client, make_pdf(5), "doc.pdf")
    res = _stamp(client, [f["file_id"]], prefix="P", digits=3, skip_first_pages=1, pages="1-4")
    doc = _open(download(client, res["outputs"][0]))
    assert "P001" not in doc[0].get_text()  # skipped cover page
    assert "P001" in doc[1].get_text() and "P003" in doc[3].get_text()
    assert "P0" not in doc[4].get_text()  # outside the selection
    assert res["data"]["ranges"][0]["pages"] == "2-4" and res["data"]["next_number"] == 4
    assert res["data"]["ranges"][0]["count"] == 3
    # selection that leaves nothing to stamp -> warning, no record
    res = _stamp(client, [f["file_id"]], prefix="Q", skip_first_pages=9)
    assert res["warnings"] and res["data"]["ranges"][0]["count"] == 0
    assert _info(_open(download(client, res["outputs"][0])), "FolioBates") is None


def test_exhibit_and_page_of_total_styles(client):
    a = upload(client, make_pdf(2), "a.pdf")
    b = upload(client, make_pdf(2), "b.pdf")
    res = _stamp(client, [a["file_id"], b["file_id"]], style="exhibit", prefix="Exhibit ", start=26, also_rename=True)
    assert [o["name"] for o in res["outputs"]] == ["Exhibit Z.pdf", "Exhibit AA.pdf"]
    assert res["data"]["next_number"] == 28 and res["data"]["next_label"] == "Exhibit AB"
    doc_b = _open(download(client, res["outputs"][1]))
    assert "Exhibit AA" in doc_b[0].get_text() and "Exhibit AA" in doc_b[1].get_text()
    assert res["data"]["ranges"][0]["first"] == "Exhibit Z" and res["data"]["ranges"][0]["last"] == "Exhibit Z"

    res = _stamp(client, [a["file_id"], b["file_id"]], style="page-of-total", position="bottom-center")
    doc_a = _open(download(client, res["outputs"][0]))
    doc_b = _open(download(client, res["outputs"][1]))
    assert "Page 1 of 2" in doc_a[0].get_text() and "Page 2 of 2" in doc_a[1].get_text()
    assert "Page 1 of 2" in doc_b[0].get_text()  # restarts per document
    assert res["outputs"][0]["name"] == "a-numbered.pdf"


def test_rotated_page_gets_upright_stamp(client):
    f = upload(client, _rotated_pdf(), "scan.pdf")
    res = _stamp(client, [f["file_id"]], prefix="ROT", digits=3)
    doc = _open(download(client, res["outputs"][0]))
    page = doc[0]
    assert page.rotation == 90 and "ROT001" in page.get_text()
    rect = page.search_for("ROT001")[0] * page.rotation_matrix  # displayed coordinates
    rect.normalize()
    assert rect.x1 <= page.rect.width - 36 + 1 and rect.y1 >= page.rect.height - 36 - 12


def test_bates_rejects_bad_input(client):
    f = upload(client, make_pdf(1), "doc.pdf")
    fid = f["file_id"]
    assert client.post("/api/legal/bates", json={}).status_code == 400
    assert client.post("/api/legal/bates", json={"file_id": fid, "color": "red"}).status_code == 400
    assert client.post("/api/legal/bates", json={"file_id": fid, "pages": "9-2"}).status_code == 400
    assert client.post("/api/legal/bates", json={"file_id": fid, "prefix": "a\nb"}).status_code == 400
    assert client.post("/api/legal/bates", json={"file_id": fid, "style": "exhibit", "start": 0}).status_code == 400
    assert client.post("/api/legal/bates", json={"file_id": fid, "position": "middle"}).status_code == 422
    assert client.post("/api/legal/bates", json={"file_id": fid, "digits": 0}).status_code == 422
    txt = upload(client, b"hello", "note.txt", "text/plain")
    assert client.post("/api/legal/bates", json={"file_id": txt["file_id"]}).status_code == 400
    # double stamping is allowed but flagged
    once = _stamp(client, [fid], prefix="ABC")
    twice = _stamp(client, [once["outputs"][0]["file_id"]], prefix="ABC")
    assert any("already" in w for w in twice["warnings"])


# ---- removal ---------------------------------------------------------------------------------


def test_remove_restores_textless_pages(client):
    f = upload(client, _blank_pdf(2), "blank.pdf")
    res = _stamp(client, [f["file_id"]], prefix="ABC", extra_text="CONFIDENTIAL", date=True)
    stamped = _open(download(client, res["outputs"][0]))
    assert stamped[0].get_text().strip() and stamped[1].get_text().strip()

    r = client.post("/api/legal/bates/remove", json={"file_id": res["outputs"][0]["file_id"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["data"]["removed"] == 2 and out["data"]["files"][0]["source"] == "recorded"
    assert out["data"]["files"][0]["pages"] == "1-2"
    assert out["outputs"][0]["name"] == "blank-unstamped.pdf"
    clean = _open(download(client, out["outputs"][0]))
    assert clean.page_count == 2
    assert clean[0].get_text().strip() == "" and clean[1].get_text().strip() == ""
    assert not clean[0].get_drawings()  # no white fill left behind
    assert _info(clean, "FolioBates") is None and _info(clean, "FolioBatesSpec") is None


def test_remove_keeps_other_content(client):
    original = _open(_image_pdf())
    f = upload(client, _image_pdf(), "contract.pdf")
    res = _stamp(client, [f["file_id"]], prefix="CON", position="top-center", pages="1")
    r = client.post("/api/legal/bates/remove", json={"file_ids": [res["outputs"][0]["file_id"]]})
    assert r.status_code == 200, r.text
    clean = _open(download(client, r.json()["outputs"][0]))
    assert clean[0].get_text().strip() == original[0].get_text().strip()
    assert len(clean[0].get_images(full=True)) == len(original[0].get_images(full=True)) == 1
    assert len(clean[0].get_drawings()) == len(original[0].get_drawings()) == 1
    assert "CON000001" not in clean[0].get_text()


def test_remove_needs_record_or_description(client):
    f = upload(client, make_pdf(2), "plain.pdf")
    r = client.post("/api/legal/bates/remove", json={"file_id": f["file_id"]})
    assert r.status_code == 400 and "no AM PDF Editor Bates record" in r.json()["detail"]

    # A stamp made by another tool (no record) can still be removed by describing it.
    doc = _open(make_pdf(2))
    for i, page in enumerate(doc):
        page.insert_text((450, 820), f"XYZ00{i + 1}", fontsize=10)
    foreign = upload(client, doc.tobytes(), "foreign.pdf")
    r = client.post(
        "/api/legal/bates/remove",
        json={"file_id": foreign["file_id"], "prefix": "XYZ", "digits": 3, "position": "bottom-right"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["removed"] == 2 and r.json()["data"]["files"][0]["source"] == "pattern"
    clean = _open(download(client, r.json()["outputs"][0]))
    assert "XYZ001" not in clean[0].get_text() and "page 1" in clean[0].get_text()

    # Wrong description removes nothing and says so.
    r = client.post("/api/legal/bates/remove", json={"file_id": foreign["file_id"], "prefix": "NOPE"})
    assert r.status_code == 200 and r.json()["data"]["removed"] == 0 and r.json()["warnings"]


def test_remove_does_not_touch_body_text_that_looks_like_a_number(client):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 400), "See ABC000001 in the body", fontsize=11)  # mid-page: not a stamp
    f = upload(client, doc.tobytes(), "body.pdf")
    res = _stamp(client, [f["file_id"]], prefix="ABC")
    r = client.post("/api/legal/bates/remove", json={"file_id": res["outputs"][0]["file_id"]})
    clean = _open(download(client, r.json()["outputs"][0]))
    assert clean[0].get_text().count("ABC000001") == 1 and "in the body" in clean[0].get_text()
    assert r.json()["data"]["removed"] == 1


# ---- search ----------------------------------------------------------------------------------


def test_search_by_prefix_range_and_regex(client):
    a = upload(client, make_pdf(3), "a.pdf")
    b = upload(client, make_pdf(3), "b.pdf")
    res = _stamp(client, [a["file_id"], b["file_id"]], prefix="ABC")
    ids = [o["file_id"] for o in res["outputs"]]

    r = client.post("/api/legal/bates/search", json={"file_ids": ids, "prefix": "ABC"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["count"] == 6 and data["pages_scanned"] == 6 and not data["truncated"]
    assert [(h["file"], h["page"], h["number"]) for h in data["hits"]] == [
        ("a-bates.pdf", 1, 1),
        ("a-bates.pdf", 2, 2),
        ("a-bates.pdf", 3, 3),
        ("b-bates.pdf", 1, 4),
        ("b-bates.pdf", 2, 5),
        ("b-bates.pdf", 3, 6),
    ]
    assert data["files"][1]["recorded"] == "ABC|4|6" and data["files"][1]["lowest"] == 4

    # number range narrows the hits
    body = {"file_ids": ids, "prefix": "ABC", "number_from": 3, "number_to": 4}
    hits = client.post("/api/legal/bates/search", json=body).json()["data"]["hits"]
    assert [(h["file"], h["page"]) for h in hits] == [("a-bates.pdf", 3), ("b-bates.pdf", 1)]

    # no prefix given: falls back to the recorded one
    r = client.post("/api/legal/bates/search", json={"file_ids": ids, "number_from": 6})
    assert [h["match"] for h in r.json()["data"]["hits"]] == ["ABC000006"]

    # regex with a capture group
    r = client.post("/api/legal/bates/search", json={"file_ids": ids[:1], "pattern": r"ABC(\d{6})", "pages": "2"})
    assert [h["number"] for h in r.json()["data"]["hits"]] == [2]

    # max_hits truncation
    r = client.post("/api/legal/bates/search", json={"file_ids": ids, "prefix": "ABC", "max_hits": 2})
    d = r.json()["data"]
    assert d["truncated"] and len(d["hits"]) == 2 and d["count"] == 6 and r.json()["warnings"]


def test_search_errors(client):
    f = upload(client, make_pdf(1), "plain.pdf")
    fid = f["file_id"]
    r = client.post("/api/legal/bates/search", json={"file_id": fid})
    assert r.status_code == 400 and "prefix" in r.json()["detail"]
    r = client.post("/api/legal/bates/search", json={"file_id": fid, "pattern": "ABC("})
    assert r.status_code == 400 and "regular expression" in r.json()["detail"]
    r = client.post("/api/legal/bates/search", json={"file_id": fid, "prefix": "A", "number_from": 5, "number_to": 1})
    assert r.status_code == 400
    r = client.post("/api/legal/bates/search", json={"file_id": fid, "prefix": "ABC"})
    assert r.status_code == 200 and r.json()["data"]["count"] == 0 and r.json()["outputs"] == []


def test_plan_metadata_registered():
    from app import plans

    assert plans.TOOL_TIERS["bates-numbering"] == "pro"
    assert plans.route_tool("POST", "/api/legal/bates") == "bates-numbering"
    assert plans.route_tool("POST", "/api/legal/bates/remove") == "bates-remove"
    assert plans.route_tool("POST", "/api/legal/bates/search") == "bates-search"
    assert "bates-search" in plans.NON_TASK_TOOLS and "bates-numbering" in plans.MULTI_INPUT_TOOLS


# ---- robustness ------------------------------------------------------------------------------


def _remove(client, fid: str, **opts) -> dict:
    r = client.post("/api/legal/bates/remove", json={"file_id": fid, **opts})
    assert r.status_code == 200, r.text
    return r.json()


def _search(client, fid: str, **opts) -> dict:
    r = client.post("/api/legal/bates/search", json={"file_id": fid, **opts})
    assert r.status_code == 200, r.text
    return r.json()["data"]


BODY = "Hello Folio page 1\nThe quick brown fox jumps over the lazy dog."


def test_non_latin_labels_stay_searchable_and_removable(client):
    cases = [
        {"prefix": "ABC-", "extra_text": "سري"},
        {"prefix": "Ä-", "suffix": "-机密", "extra_text": "Пример سري"},
        {"prefix": "ABC-", "extra_text": "Ελληνικά"},
        {"prefix": "ABC-", "extra_text": "סודי ביותר"},
    ]
    for opts in cases:
        f = upload(client, make_pdf(1), "doc.pdf")
        res = _stamp(client, [f["file_id"]], **opts)
        out_id = res["outputs"][0]["file_id"]
        page = _open(download(client, res["outputs"][0]))[0]
        text = page.get_text()
        assert page.search_for(opts["prefix"] + "000001"), (opts, text)  # Latin part extracts exactly
        assert "\x00" not in text and "\xad" not in text
        if "Ελληνικά" in opts["extra_text"]:
            assert "Ελληνικά" in text
        if "机密" in opts.get("suffix", ""):
            assert "-机密" in text and "Пример" in text

        hits = _search(client, out_id)["hits"]
        assert [h["number"] for h in hits] == [1], opts

        out = _remove(client, out_id)
        assert out["data"]["removed"] == 1 and not out["warnings"], opts
        clean = _open(download(client, out["outputs"][0]))[0].get_text()
        assert clean.strip() == BODY, (opts, clean)


def test_remove_finds_stamps_after_pages_were_inserted(client):
    f = upload(client, make_pdf(3), "doc.pdf")
    res = _stamp(client, [f["file_id"]], prefix="X", pages="1")
    doc = _open(download(client, res["outputs"][0]))
    doc.insert_page(0, text="New cover page")
    moved = upload(client, doc.tobytes(), "moved.pdf")
    out = _remove(client, moved["file_id"])
    assert out["data"]["removed"] == 1 and out["data"]["files"][0]["pages"] == "2" and not out["warnings"]
    clean = _open(download(client, out["outputs"][0]))
    assert "X000001" not in clean[1].get_text() and "page 1" in clean[1].get_text()
    assert _info(clean, "FolioBates") is None


def test_record_is_kept_when_nothing_was_removed(client):
    f = upload(client, make_pdf(2), "doc.pdf")
    res = _stamp(client, [f["file_id"]], prefix="GONE")
    # strip the stamps by hand (simulating another tool) but keep the Info record
    doc = _open(download(client, res["outputs"][0]))
    for page in doc:
        page.add_redact_annot(page.rect)
        page.apply_redactions()
    stripped = upload(client, doc.tobytes(), "stripped.pdf")
    out = _remove(client, stripped["file_id"])
    assert out["data"]["removed"] == 0 and any("record was kept" in w for w in out["warnings"])
    kept = _open(download(client, out["outputs"][0]))
    assert _info(kept, "FolioBates") == "GONE|1|2"
    assert out["data"]["files"][0]["records_left"] == 1


def test_double_stamp_keeps_both_records(client):
    f = upload(client, make_pdf(1), "doc.pdf")
    one = _stamp(client, [f["file_id"]], prefix="ONE")
    two = _stamp(client, [one["outputs"][0]["file_id"]], prefix="TWO", position="top-right")
    doc = _open(download(client, two["outputs"][0]))
    records = json.loads(_info(doc, "FolioBatesSpec"))
    assert [r["prefix"] for r in records] == ["ONE", "TWO"] and _info(doc, "FolioBates") == "TWO|1|1"

    latest = _remove(client, two["outputs"][0]["file_id"], latest_only=True)
    text = _open(download(client, latest["outputs"][0]))[0].get_text()
    assert "TWO000001" not in text and "ONE000001" in text
    assert latest["data"]["files"][0]["records_left"] == 1

    rest = _remove(client, latest["outputs"][0]["file_id"])
    text = _open(download(client, rest["outputs"][0]))[0].get_text()
    assert "ONE000001" not in text and "page 1" in text
    assert rest["data"]["files"][0]["records_left"] == 0

    both = _remove(client, two["outputs"][0]["file_id"])
    text = _open(download(client, both["outputs"][0]))[0].get_text()
    assert both["data"]["removed"] == 2 and "ONE0" not in text and "TWO0" not in text


def test_remove_keeps_body_text_under_the_stamp(client):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((440, 806), "XXXXXXXXXXXX", fontsize=10)  # runs under the bottom-right stamp
    f = upload(client, doc.tobytes(), "footer.pdf")
    res = _stamp(client, [f["file_id"]], prefix="ABC")
    out = _remove(client, res["outputs"][0]["file_id"])
    assert _open(download(client, out["outputs"][0]))[0].get_text().strip() == "XXXXXXXXXXXX"


def test_remove_falls_back_to_text_when_streams_were_merged(client):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((300, 806), "Footer note", fontsize=10)  # same baseline, left of the stamp
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), 0)
    page.insert_image(pymupdf.Rect(300, 780, 560, 830), pixmap=pix)
    f = upload(client, doc.tobytes(), "merged.pdf")
    res = _stamp(client, [f["file_id"]], prefix="ABC", extra_text="سري")
    stamped = _open(download(client, res["outputs"][0]))
    stamped[0].clean_contents()  # another tool merges the content streams: the tag is gone
    assert len(stamped[0].get_contents()) == 1
    merged = upload(client, stamped.tobytes(), "merged.pdf")
    out = _remove(client, merged["file_id"])
    assert out["data"]["removed"] == 1 and not out["warnings"]
    clean = _open(download(client, out["outputs"][0]))
    assert clean[0].get_text().strip() == "Footer note"
    assert len(clean[0].get_images()) == 1


def test_date_format_must_be_single_line(client):
    f = upload(client, make_pdf(1), "doc.pdf")
    body = {"file_id": f["file_id"], "prefix": "N", "date": True, "date_format": "%Y\n%m"}
    assert client.post("/api/legal/bates", json=body).status_code == 400
    body["date_format"] = "%d %B %Y"
    res = client.post("/api/legal/bates", json=body).json()
    out = _remove(client, res["outputs"][0]["file_id"])
    assert _open(download(client, out["outputs"][0]))[0].get_text().strip() == BODY


def test_label_that_does_not_fit_is_kept_on_the_page(client):
    doc = pymupdf.open()
    doc.new_page(width=72, height=2000)
    f = upload(client, doc.tobytes(), "narrow.pdf")
    res = _stamp(client, [f["file_id"]], prefix="SZ")
    assert any("did not fit" in w for w in res["warnings"])
    page = _open(download(client, res["outputs"][0]))[0]
    rect = page.search_for("SZ000001")[0]
    assert rect.x0 >= 0 and rect.y1 <= page.rect.height


def test_encrypted_input_stays_encrypted(client):
    doc = pymupdf.open(stream=make_pdf(1))
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    f = upload(client, data, "secret.pdf")
    assert client.post("/api/legal/bates", json={"file_id": f["file_id"]}).status_code == 401
    res = _stamp(client, [f["file_id"]], password="u", prefix="S")
    out = _open(download(client, res["outputs"][0]))
    assert out.needs_pass and out.authenticate("u") and "S000001" in out[0].get_text()
    rem = _remove(client, res["outputs"][0]["file_id"], password="u")
    clean = _open(download(client, rem["outputs"][0]))
    assert clean.needs_pass and clean.authenticate("u") and "S000001" not in clean[0].get_text()


def test_corrupt_pdf_is_a_400(client):
    f = upload(client, b"%PDF-1.4 garbage", "fake.pdf")
    for url, body in [
        ("/api/legal/bates", {}),
        ("/api/legal/bates/remove", {"prefix": "A"}),
        ("/api/legal/bates/search", {"prefix": "A"}),
    ]:
        r = client.post(url, json={"file_id": f["file_id"], **body})
        assert r.status_code == 400, (url, r.text)


def test_rename_keeps_the_whole_prefix(client):
    f = upload(client, make_pdf(2), "doc.pdf")
    res = _stamp(client, [f["file_id"]], prefix='A/B:C*?"<>|', also_rename=True)
    assert res["outputs"][0]["name"] == "A_B_C______000001-000002.pdf"


def test_search_uses_recorded_style_and_stamp_band(client):
    f = upload(client, make_pdf(2), "doc.pdf")
    res = _stamp(client, [f["file_id"]], style="exhibit", prefix="Exhibit ", start=3)
    hits = _search(client, res["outputs"][0]["file_id"])["hits"]
    assert [(h["page"], h["match"], h["number"]) for h in hits] == [(1, "Exhibit C", 3), (2, "Exhibit C", 3)]

    res = _stamp(client, [f["file_id"]], style="page-of-total")
    hits = _search(client, res["outputs"][0]["file_id"])["hits"]
    assert [h["match"] for h in hits] == ["Page 1 of 2", "Page 2 of 2"]

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 300), "Invoice 123456 total 999999")
    g = upload(client, doc.tobytes(), "invoice.pdf")
    res = _stamp(client, [g["file_id"]])  # empty prefix
    hits = _search(client, res["outputs"][0]["file_id"])["hits"]
    assert [h["match"] for h in hits] == ["000001"]


def test_search_rejects_catastrophic_regex(client):
    import time

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "a" * 28 + "!")
    f = upload(client, doc.tobytes(), "redos.pdf")
    started = time.monotonic()
    for pattern in [r"(a+)+$", r"(a|aa)*$", r"(\w*)*$", r"\w*\w*\w*!", r"(a)\1"]:
        r = client.post("/api/legal/bates/search", json={"file_id": f["file_id"], "pattern": pattern})
        assert r.status_code == 400, pattern
    assert time.monotonic() - started < 5
    assert _search(client, f["file_id"], pattern=r"a+(!)")["count"] == 1
