from __future__ import annotations

import json
import random

import pymupdf
import pytest

from .conftest import download, make_pdf, upload, wait_job

VOCAB = (
    "account balance ledger river mountain silver copper violet planet orbit signal vector matrix harbor "
    "garden lantern meadow canyon glacier summit falcon otter badger willow cedar maple birch spruce "
    "engine piston turbine rotor stator gasket valve nozzle sensor relay switch cable socket anchor "
    "contract clause tenant landlord invoice payment schedule warranty liability notice consent party "
    "quartz basalt granite marble shale slate gypsum feldspar mica topaz amber coral pearl ivory"
).split()


def _lines(page_no: int, n_lines: int = 8, per_line: int = 9) -> list[str]:
    rng = random.Random(1000 + page_no)
    return [" ".join(rng.choice(VOCAB) for _ in range(per_line)) for _ in range(n_lines)]


def _add_page(doc: pymupdf.Document, page_no: int, replace: tuple[str, str] | None = None, header: bool = False):
    page = doc.new_page(width=595, height=842)
    lines = _lines(page_no)
    if replace:
        lines[0] = lines[0].replace(replace[0], replace[1], 1)
    page.insert_text((72, 90), f"Section {page_no}", fontsize=18)
    for k, line in enumerate(lines):
        page.insert_text((72, 140 + 18 * k), line, fontsize=11)
    if header:
        page.insert_text((72, 30), "ACME Corp confidential report", fontsize=9)
        page.insert_text((280, 820), f"Page {doc.page_count}", fontsize=9)
    return page


def _doc(pages: list[int | tuple[int, tuple[str, str]]], header: bool = False, header_text: str | None = None) -> bytes:
    doc = pymupdf.open()
    for p in pages:
        if isinstance(p, tuple):
            _add_page(doc, p[0], p[1], header)
        else:
            _add_page(doc, p, None, header)
    if header_text:
        for page in doc:
            page.insert_text((72, 44), header_text, fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


def _first_word(page_no: int) -> str:
    return _lines(page_no)[0].split()[0]


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


@pytest.fixture(scope="module")
def ab(client):
    """A = pages 1..5; B = A with page 2 removed, page 4 moved before 3, a new page at the end, a word changed on p1."""
    w = _first_word(1)
    a = upload(client, _doc([1, 2, 3, 4, 5]), "old.pdf")
    b = upload(client, _doc([(1, (w, "zeppelin")), 4, 3, 5, 99]), "new.pdf")
    return a, b, w


def _compare(client, a, b, **body):
    r = client.post("/api/comparison/compare", json={"file_ids": [a["file_id"], b["file_id"]], **body})
    assert r.status_code == 200, r.text
    return r.json()


def test_page_alignment_and_text_replace(client, ab):
    a, b, w = ab
    res = _compare(client, a, b)
    data = res["data"]
    pairs = data["pairs"]
    by_old = {p["old_page"]: p for p in pairs if p["old_page"] is not None}
    assert by_old[1]["status"] == "matched" and by_old[1]["new_page"] == 1
    assert by_old[2]["status"] == "deleted" and by_old[2]["new_page"] is None
    assert by_old[5]["status"] == "matched" and by_old[5]["new_page"] == 4
    # page 4 now sits before page 3: one of them is aligned in order, the other is reported as moved
    statuses = {by_old[3]["status"], by_old[4]["status"]}
    assert statuses == {"matched", "moved"}
    assert by_old[3]["new_page"] == 3 and by_old[4]["new_page"] == 2
    inserted = [p for p in pairs if p["status"] == "inserted"]
    assert [p["new_page"] for p in inserted] == [5]
    assert len(pairs) == 6

    changes = data["changes"]
    types = {c["type"] for c in changes}
    assert {"page-deleted", "page-inserted", "page-moved", "text-replace"} <= types
    rep = [c for c in changes if c["type"] == "text-replace"]
    assert len(rep) == 1
    c = rep[0]
    assert c["old_page"] == 1 and c["new_page"] == 1 and c["page"] == 1
    assert c["old"] == w and c["new"] == "zeppelin"
    assert c["old_rects"] and c["new_rects"] and len(c["old_rects"][0]) == 4
    # change ids are sequential and the summary is consistent
    assert [ch["id"] for ch in changes] == list(range(1, len(changes) + 1))
    s = data["summary"]
    assert s["total"] == len(changes)
    assert s["by_type"]["text-replace"] == 1 and s["by_type"]["page-deleted"] == 1
    assert s["pages_matched"] == 4 and s["pages_moved"] == 1
    assert s["pages_inserted"] == 1 and s["pages_deleted"] == 1
    assert 0 < s["similarity_percent"] < 100
    assert data["mode"] == "text-and-graphics"

    # report PDF: cover + one sheet per pair + change list
    out = res["outputs"]
    assert len(out) == 1 and out[0]["name"] == "comparison-report.pdf"
    rep_doc = _open(download(client, out[0]))
    assert rep_doc.page_count == 1 + len(pairs) + 1 == data["report_pages"]
    assert rep_doc[1].rect.width > rep_doc[1].rect.height  # landscape sheets
    assert "Document comparison report" in rep_doc[0].get_text()
    assert "List of changes" in rep_doc[-1].get_text()
    assert "zeppelin" in rep_doc[-1].get_text()
    assert "Section 2" in rep_doc[-1].get_text()  # excerpt of the deleted page fits its cell


def test_identical_documents(client):
    f = upload(client, _doc([1, 2, 3]), "same.pdf")
    g = upload(client, _doc([1, 2, 3]), "same2.pdf")
    data = _compare(client, f, g, report="json")["data"]
    assert data["summary"]["total"] == 0
    assert data["summary"]["similarity_percent"] == 100
    assert [p["status"] for p in data["pairs"]] == ["matched"] * 3


def test_ignore_case(client):
    w = _first_word(1)
    a = upload(client, _doc([1, 2]), "a.pdf")
    b = upload(client, _doc([(1, (w, w.upper())), 2]), "b.pdf")
    strict = _compare(client, a, b, report="json")["data"]
    assert [c["type"] for c in strict["changes"]] == ["text-replace"]
    assert strict["changes"][0]["new"] == w.upper()
    loose = _compare(client, a, b, report="json", options={"ignore_case": True})["data"]
    assert loose["summary"]["total"] == 0
    # the generic form posts options flat
    flat = _compare(client, a, b, report="json", ignore_case=True)["data"]
    assert flat["summary"]["total"] == 0


def test_ignore_punctuation_and_whitespace(client):
    def doc(text: str) -> bytes:
        d = pymupdf.open()
        d.new_page().insert_text((72, 100), text, fontsize=12)
        return d.tobytes()

    a = upload(client, doc("The data base is ready, really."), "a.pdf")
    b = upload(client, doc("The database is ready really!"), "b.pdf")
    data = _compare(client, a, b, report="json", mode="text")["data"]
    assert data["summary"]["total"] >= 2
    data = _compare(
        client, a, b, report="json", mode="text", options={"ignore_punctuation": True, "ignore_whitespace": True}
    )["data"]
    assert data["summary"]["total"] == 0


def test_headers_footers_and_regions(client):
    a = upload(client, _doc([1, 2, 3], header=True, header_text="Draft A"), "a.pdf")
    b = upload(client, _doc([1, 2, 3], header=True, header_text="Final B"), "b.pdf")
    data = _compare(client, a, b, report="json", mode="text")["data"]
    assert data["summary"]["by_type"].get("text-replace") == 3
    data = _compare(client, a, b, report="json", mode="text", ignore_headers_footers=True)["data"]
    assert data["summary"]["total"] == 0
    # the same thing through an ignore region given as text
    data = _compare(client, a, b, report="json", mode="text", ignore_regions="both:*: 0,36,595,50")["data"]
    assert data["summary"]["total"] == 0
    data = _compare(
        client, a, b, report="json", mode="text", options={"ignore_regions": [{"page": 1, "rect": [0, 36, 595, 50]}]}
    )["data"]
    assert data["summary"]["total"] == 2


def test_formatting_change(client):
    def doc(size: float, color) -> bytes:
        d = pymupdf.open()
        p = d.new_page()
        p.insert_text((72, 100), "Quarterly", fontsize=12)
        p.insert_text((150, 100), "revenue", fontsize=size, color=color)
        p.insert_text((72, 130), "grew strongly this period across regions", fontsize=12)
        return d.tobytes()

    a = upload(client, doc(12, (0, 0, 0)), "a.pdf")
    b = upload(client, doc(14, (1, 0, 0)), "b.pdf")
    data = _compare(client, a, b, report="json", mode="text")["data"]
    fmt = [c for c in data["changes"] if c["type"] == "formatting"]
    assert len(fmt) == 1 and fmt[0]["old"] == "revenue"
    assert "size 12" in fmt[0]["new"] and "colour" in fmt[0]["new"]
    off = _compare(client, a, b, report="json", mode="text", detect_formatting=False)["data"]
    assert off["summary"]["total"] == 0


def _png(color: tuple[int, int, int], size=(80, 60)) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, *size), 0)
    pix.set_rect(pix.irect, color)
    return pix.tobytes("png")


def _graphics_doc(variant: int) -> bytes:
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((72, 72), "Site plan with legend and figures for the north wing", fontsize=12)
    p.insert_text((72, 90), "All dimensions in millimetres unless noted otherwise", fontsize=10)
    p.insert_image(pymupdf.Rect(72, 120, 232, 240), stream=_png((200, 30, 30)))
    p.draw_rect(pymupdf.Rect(300, 120, 500, 240), color=(0, 0, 1), width=1.5)
    p.draw_line((72, 300), (500, 300), color=(0, 0, 0), width=1)
    if variant == 1:
        p.draw_rect(pymupdf.Rect(300, 120, 520, 260), color=(0, 0, 1), width=1.5)  # resized rectangle
        p.insert_image(pymupdf.Rect(72, 400, 232, 520), stream=_png((30, 160, 30)))  # new image
        p.draw_oval(pymupdf.Rect(400, 600, 500, 700), color=(1, 0, 0), fill=(1, 0.8, 0.8))  # new shape
    return d.tobytes()


def test_graphics_diff(client):
    a = upload(client, _graphics_doc(0), "plan-a.pdf")
    b = upload(client, _graphics_doc(1), "plan-b.pdf")
    data = _compare(client, a, b, mode="text-and-graphics", report="both")["data"]
    types = [c["type"] for c in data["changes"]]
    assert "image-added" in types
    assert types.count("vector-changed") >= 2
    assert "text-replace" not in types and "image-removed" not in types
    added = next(c for c in data["changes"] if c["type"] == "image-added")
    x0, y0, x1, y1 = added["new_rects"][0]
    assert abs(x0 - 72) < 2 and abs(y0 - 400) < 2 and abs(x1 - 232) < 2
    # text mode ignores graphics entirely
    text_only = _compare(client, a, b, mode="text", report="json")["data"]
    assert text_only["summary"]["total"] == 0


def test_json_report_and_swap(client, ab):
    a, b, w = ab
    res = _compare(client, a, b, report="both", swap=True)
    names = [o["name"] for o in res["outputs"]]
    assert names == ["comparison-report.pdf", "comparison-report.json"]
    payload = json.loads(download(client, res["outputs"][1]))
    assert payload["files"] == {"old": "new.pdf", "new": "old.pdf"}
    ch = next(c for c in payload["changes"] if c["type"] == "text-replace")
    assert ch["old"]["text"] == "zeppelin" and ch["new"]["text"] == w
    assert ch["old"]["page"] == 1 and ch["new"]["rects"]
    # swapped: the extra page of the old (now "new") document is an insertion
    assert payload["summary"]["pages_inserted"] == 1 and payload["summary"]["pages_deleted"] == 1
    by_new = {p["new_page"]: p for p in payload["pairs"] if p["new_page"]}
    assert by_new[2]["status"] == "inserted"


def test_page_selection_and_old_new_ids(client, ab):
    a, b, _ = ab
    r = client.post(
        "/api/comparison/compare",
        json={"old_file_id": a["file_id"], "new_file_id": b["file_id"], "old_pages": "1", "new_pages": "1",
              "report": "json"},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert len(data["pairs"]) == 1 and data["summary"]["total"] == 1
    assert data["changes"][0]["type"] == "text-replace"


def test_moved_pages_off(client, ab):
    a, b, _ = ab
    data = _compare(client, a, b, report="json", match_moved_pages=False)["data"]
    st = [p["status"] for p in data["pairs"]]
    assert "moved" not in st
    assert st.count("deleted") == 2 and st.count("inserted") == 2


def test_annotate(client, ab):
    a, b, w = ab
    r = client.post("/api/comparison/annotate", json={"file_ids": [a["file_id"], b["file_id"]]})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["annotations_added"] >= 3
    out = res["outputs"][0]
    assert out["name"] == "new-compared.pdf" and out["page_count"] == 5
    doc = _open(download(client, out))
    annots = [(page.number, a.type[1], a.info) for page in doc for a in page.annots()]
    assert annots and all(info["title"] == "AM PDF Editor Compare" for _, _, info in annots)
    hl = [info for pno, t, info in annots if pno == 0 and t == "Highlight"]
    assert hl and "zeppelin" in hl[0]["content"] and w in hl[0]["content"]
    # inserted page is framed, moved page carries a note, the deletion is noted on the following page
    assert any(pno == 4 and t == "Square" for pno, t, _ in annots)
    notes = [info["content"] for _, t, info in annots if t == "Text"]
    assert any("moved" in n.lower() for n in notes)
    assert any("deleted" in n.lower() and "2" in n for n in notes)
    # the page content itself is untouched
    src = _open(download(client, b))
    assert doc[0].get_text() == src[0].get_text()


def test_scanned_mode(client):
    def scan(variant: int) -> bytes:
        src = pymupdf.open()
        p = src.new_page(width=300, height=400)
        p.draw_rect(pymupdf.Rect(30, 30, 270, 80), fill=(0.2, 0.2, 0.2))
        p.draw_rect(pymupdf.Rect(30, 120, 150, 200), fill=(0.4, 0.4, 0.4))
        if variant:
            p.draw_rect(pymupdf.Rect(170, 250, 260, 340), fill=(0, 0, 0))
        pix = p.get_pixmap(dpi=100)
        out = pymupdf.open()
        q = out.new_page(width=300, height=400)
        q.insert_image(q.rect, stream=pix.tobytes("png"))
        return out.tobytes()

    a = upload(client, scan(0), "scan-a.pdf")
    b = upload(client, scan(1), "scan-b.pdf")
    data = _compare(client, a, b, report="json")["data"]
    assert data["mode"] == "scanned"
    ch = data["changes"]
    assert len(ch) == 1 and ch[0]["type"] == "image-changed"
    x0, y0, x1, y1 = ch[0]["new_rects"][0]
    assert 160 <= x0 <= 175 and 240 <= y0 <= 255 and 255 <= x1 <= 270 and 335 <= y1 <= 350
    same = _compare(client, a, upload(client, scan(0), "scan-c.pdf"), report="json")["data"]
    assert same["summary"]["total"] == 0


def test_presentation_mode_moved_text_box(client):
    def slide(x: float) -> bytes:
        d = pymupdf.open()
        p = d.new_page(width=960, height=540)
        p.insert_text((60, 80), "Roadmap for next year", fontsize=28)
        p.insert_text((x, 300), "Launch the partner portal", fontsize=18)
        return d.tobytes()

    a = upload(client, slide(60), "deck-a.pdf")
    b = upload(client, slide(200), "deck-b.pdf")
    data = _compare(client, a, b, report="json")["data"]
    assert data["mode"] == "presentation"
    moved = [c for c in data["changes"] if c["type"] == "formatting" and "moved" in (c["new"] or "")]
    assert len(moved) == 1


def test_background_job(client, ab):
    a, b, _ = ab
    r = client.post(
        "/api/comparison/compare", json={"file_ids": [a["file_id"], b["file_id"]], "background": True, "report": "json"}
    )
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json())
    assert job["state"] == "done", job
    assert job["result"]["data"]["summary"]["pages_deleted"] == 1


def test_modes_endpoint(client):
    r = client.get("/api/comparison/modes")
    assert r.status_code == 200
    values = [m["value"] for m in r.json()["modes"]]
    assert values == [
        "auto", "text", "content-flow", "text-and-graphics", "scanned", "presentation", "drawing", "spreadsheet"
    ]
    assert all(m["description"] for m in r.json()["modes"])
    assert "page-moved" in [t["value"] for t in r.json()["change_types"]]


def test_errors(client, ab):
    a, b, _ = ab
    r = client.post("/api/comparison/compare", json={"file_ids": [a["file_id"]]})
    assert r.status_code == 400
    r = client.post("/api/comparison/compare", json={})
    assert r.status_code == 400
    r = client.post("/api/comparison/compare", json={"file_ids": [a["file_id"], b["file_id"]], "old_pages": "9-"})
    assert r.status_code == 400 and "old" in r.json()["detail"]
    r = client.post("/api/comparison/compare", json={"file_ids": [a["file_id"], b["file_id"]], "mode": "magic"})
    assert r.status_code == 422
    r = client.post(
        "/api/comparison/compare", json={"file_ids": [a["file_id"], b["file_id"]], "ignore_regions": "nonsense"}
    )
    assert r.status_code == 422
    r = client.post("/api/comparison/compare", json={"file_ids": [a["file_id"], b["file_id"]], "visual_dpi": 300})
    assert r.status_code == 422
    txt = upload(client, b"plain text", "notes.txt", "text/plain")
    r = client.post("/api/comparison/annotate", json={"file_ids": [a["file_id"], txt["file_id"]]})
    assert r.status_code == 400 and "notes.txt" in r.json()["detail"]
    r = client.post("/api/comparison/compare", json={"file_ids": [a["file_id"], "0" * 32]})
    assert r.status_code == 404


def test_generic_form_defaults(client):
    """What the generic ToolPage posts: file_ids plus flat option values (some empty)."""
    a = upload(client, make_pdf(2, "Alpha"), "a.pdf")
    b = upload(client, make_pdf(3, "Alpha"), "b.pdf")
    body = {
        "file_ids": [a["file_id"], b["file_id"]],
        "mode": "auto",
        "report": "pdf",
        "old_pages": "all",
        "new_pages": "all",
        "ignore_regions": "",
        "ignore_case": False,
        "visual_dpi": 60,
    }
    r = client.post("/api/comparison/compare", json=body)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["summary"]["pages_inserted"] == 1
    assert data["pairs"][-1] == {"old_page": None, "new_page": 3, "status": "inserted", "similarity": 0.0, "changes": 1}


def test_rotated_pages(client):
    w = _first_word(1)
    da, db = _open(_doc([1, 2])), _open(_doc([(1, (w, "zeppelin")), 2]))
    for d in (da, db):
        d[0].set_rotation(90)
    a = upload(client, da.tobytes(), "rot-a.pdf")
    b = upload(client, db.tobytes(), "rot-b.pdf")
    data = _compare(client, a, b, report="pdf")["data"]
    rep = [c for c in data["changes"] if c["type"] == "text-replace"]
    assert len(rep) == 1 and rep[0]["new"] == "zeppelin" and data["summary"]["total"] == 1
    x0, y0, x1, y1 = rep[0]["new_rects"][0]
    assert x1 - x0 < y1 - y0  # vertical on the displayed (rotated) page
    r = client.post("/api/comparison/annotate", json={"file_ids": [a["file_id"], b["file_id"]]})
    assert r.status_code == 200, r.text
    doc = _open(download(client, r.json()["outputs"][0]))
    page = doc[0]
    hl = [a for a in page.annots() if a.type[1] == "Highlight"]
    assert len(hl) == 1
    words = [wd for wd in page.get_text("words") if wd[4] == "zeppelin"]
    assert pymupdf.Rect(words[0][:4]).intersects(hl[0].rect)


def test_spreadsheet_detection(client):
    def sheet(value: str) -> bytes:
        d = pymupdf.open()
        p = d.new_page()
        for r in range(12):
            y = 80 + r * 20
            p.draw_line((60, y), (540, y), width=0.5)
            for c in range(4):
                p.insert_text(
                    (66 + c * 120, y + 14), value if (r, c) == (5, 2) else f"{(r + 1) * (c + 3) * 101:,}", fontsize=9
                )
        for c in range(5):
            p.draw_line((60 + c * 120, 80), (60 + c * 120, 320), width=0.5)
        return d.tobytes()

    a = upload(client, sheet("1,818"), "q1.xlsx.pdf")
    b = upload(client, sheet("1,881"), "q1-rev.xlsx.pdf")
    data = _compare(client, a, b, report="json")["data"]
    assert data["mode"] == "spreadsheet"
    assert [(c["type"], c["old"], c["new"]) for c in data["changes"]] == [("text-replace", "1,818", "1,881")]


# ---- review fixes -----------------------------------------------------------------------------


def _one_line(text: str, fontname: str = "helv") -> bytes:
    d = pymupdf.open()
    p = d.new_page()
    if fontname == "cjk":
        p.insert_font(fontname="cjk", fontbuffer=pymupdf.Font("cjk").buffer)
    p.insert_text((72, 100), text, fontsize=12, fontname=fontname)
    return d.tobytes()


def test_short_text_document_is_not_scanned(client):
    """A one-line born-digital page (no images) is a text page: auto mode must still diff the words."""
    a = upload(client, _one_line("Invoice total due: 1,250 USD"), "inv-a.pdf")
    b = upload(client, _one_line("Invoice total due: 1,520 USD"), "inv-b.pdf")
    data = _compare(client, a, b, report="json")["data"]
    assert data["mode"] == "text-and-graphics" and "short text" in data["mode_reason"]
    assert [(c["type"], c["old"], c["new"]) for c in data["changes"]] == [("text-replace", "1,250", "1,520")]
    # forcing scanned mode still uses the text layer when both pages have one
    data = _compare(client, a, b, report="json", mode="scanned")["data"]
    assert [(c["type"], c["old"], c["new"]) for c in data["changes"]] == [("text-replace", "1,250", "1,520")]
    # non-Latin one-liners too
    a = upload(client, _one_line("Привет мир", "cjk"), "ru-a.pdf")
    b = upload(client, _one_line("Привет МИР", "cjk"), "ru-b.pdf")
    data = _compare(client, a, b, report="json")["data"]
    assert [(c["type"], c["old"], c["new"]) for c in data["changes"]] == [("text-replace", "мир", "МИР")]


def test_report_pdf_keeps_non_latin_text(client):
    a = upload(client, _one_line("Привет мир 日本語 текст", "cjk"), "отчёт.pdf")
    b = upload(client, _one_line("Привет МИР 日本語 текст", "cjk"), "報告.pdf")
    res = _compare(client, a, b, report="pdf")
    rep = _open(download(client, res["outputs"][0]))
    listing = rep[-1].get_text()
    assert "мир" in listing and "МИР" in listing and "?" not in listing
    # file names are sanitised by the store, so check non-Latin names on the report builder itself
    from app.tools.comparison import CompareOptions, Comparison, build_report

    da, db = _open(_one_line("Привет мир", "cjk")), _open(_one_line("Привет МИР", "cjk"))
    report = build_report(Comparison(da, db, [0], [0], "text", CompareOptions()), ("отчёт.pdf", "報告.pdf"))
    for pno in (0, 1):
        text = report[pno].get_text()
        assert "отчёт.pdf" in text and "報告.pdf" in text


def _dense(edit, pages: int = 3, lines: int = 30, per_line: int = 12) -> bytes:
    d = pymupdf.open()
    for pg in range(pages):
        rng = random.Random(pg)
        p = d.new_page()
        for k in range(lines):
            toks = [rng.choice(VOCAB) for _ in range(per_line)]
            toks = [edit(i, t) for i, t in enumerate(toks)]
            p.insert_text((40, 50 + (760 / lines) * k), " ".join(toks), fontsize=7)
    return d.tobytes()


def test_heavily_edited_pages_are_paired(client):
    a = upload(client, _dense(lambda i, t: t), "heavy-a.pdf")
    b = upload(client, _dense(lambda i, t: t + "Q" if i % 2 else t), "heavy-b.pdf")
    for mode in ("text", "auto"):
        data = _compare(client, a, b, report="json", mode=mode)["data"]
        assert [(p["old_page"], p["new_page"], p["status"]) for p in data["pairs"]] == [
            (1, 1, "matched"),
            (2, 2, "matched"),
            (3, 3, "matched"),
        ]
        assert data["summary"]["by_type"].get("text-replace", 0) >= 3


def test_unpaired_gap_lists_deletions_first(client, ab):
    a, b, _ = ab
    data = _compare(client, a, b, report="json", match_moved_pages=False)["data"]
    seq = [(p["old_page"], p["new_page"], p["status"]) for p in data["pairs"]]
    assert seq.index((2, None, "deleted")) + 1 == seq.index((None, 2, "inserted"))


@pytest.mark.parametrize("mode", ["presentation", "drawing", "spreadsheet"])
def test_layout_modes_keep_text_page_alignment(client, ab, mode):
    """Text-rich pages are matched on their words in every mode, not on look-alike layouts."""
    a, b, _ = ab
    data = _compare(client, a, b, report="json", mode=mode)["data"]
    by_old = {p["old_page"]: p for p in data["pairs"] if p["old_page"] is not None}
    assert by_old[2]["status"] == "deleted"
    assert {by_old[3]["status"], by_old[4]["status"]} == {"matched", "moved"}
    assert data["summary"]["by_type"].get("text-replace") == 1
    assert data["summary"]["by_type"].get("page-moved") == 1


def test_background_requests_are_validated_first(client, ab):
    a, b, _ = ab
    body = {"file_ids": [a["file_id"], b["file_id"]], "background": True}
    r = client.post("/api/comparison/compare", json={**body, "old_pages": "99"})
    assert r.status_code == 400 and "old" in r.json()["detail"]
    r = client.post("/api/comparison/compare", json={**body, "file_ids": [a["file_id"], "f" * 32]})
    assert r.status_code == 404
    r = client.post("/api/comparison/annotate", json={**body, "new_pages": "0"})
    assert r.status_code == 400


def test_corrupt_pdf_is_rejected(client, ab):
    a, _, _ = ab
    bad = upload(client, b"%PDF-1.4\n garbage garbage", "corrupt.pdf")
    r = client.post("/api/comparison/compare", json={"file_ids": [a["file_id"], bad["file_id"]]})
    assert r.status_code in (400, 422), r.text
    assert "corrupt.pdf" in r.json()["detail"]


def test_pixel_diff_raster_is_capped(monkeypatch):
    from app.tools import comparison as cmpmod

    sizes: list[int] = []
    real = cmpmod._render_gray

    def spy(page, z):
        arr = real(page, z)
        sizes.append(arr.size)
        return arr

    monkeypatch.setattr(cmpmod, "_render_gray", spy)
    small = pymupdf.open()
    small.new_page(width=50, height=50).insert_text((5, 20), "x", fontsize=8)
    huge = pymupdf.open()
    huge.new_page(width=14400, height=14400).draw_rect(pymupdf.Rect(100, 100, 9000, 9000), fill=(0, 0, 0))
    opts = cmpmod.CompareOptions(visual_dpi=100)
    regions, frac = cmpmod.pixel_regions(small[0], huge[0], opts, cmpmod.MODE_PARAMS["text-and-graphics"], [], [])
    assert sizes and max(sizes) <= cmpmod.MAX_DIFF_PIXELS * 1.01
    assert regions and frac > 0


def test_lcs_ratio():
    from app.tools.comparison import lcs_ratio

    a = "a b c d e f".split()
    assert lcs_ratio(a, a) == 1.0
    assert lcs_ratio(a, []) == 0.0
    assert lcs_ratio(a, "a x c y e z".split()) == 0.5
    assert lcs_ratio("a b c".split(), "c b a".split()) == pytest.approx(1 / 3)


def test_report_with_many_changes_is_fast(client):
    """Thousands of changes: the change list is one Story table, sheets draw marks as grouped paths."""
    import time

    a = upload(client, _dense(lambda i, t: t, pages=6, lines=50), "many-a.pdf")
    b = upload(client, _dense(lambda i, t: t.upper() if i % 4 == 0 else t, pages=6, lines=50), "many-b.pdf")
    t0 = time.perf_counter()
    res = _compare(client, a, b, report="both", mode="text", background=False)
    elapsed = time.perf_counter() - t0
    data = res["data"]
    assert data["summary"]["total"] > 500
    rep = _open(download(client, res["outputs"][0]))
    assert rep.page_count == data["report_pages"] == 1 + 6 + (rep.page_count - 7)
    assert "List of changes" in rep[7].get_text() and "continued" in rep[-1].get_text()
    payload = json.loads(download(client, res["outputs"][1]))
    assert len(payload["changes"]) == data["summary"]["total"]
    assert elapsed < 60  # was minutes before the Story/grouped-path rewrite; generous for loaded CI machines


# ---- report_types filtering and content-flow mode ---------------------------------------------


def test_report_types_filter_pdf_json_and_annotations(client, ab):
    a, b, w = ab
    full = _compare(client, a, b, report="json")["data"]
    assert {"text-replace", "page-inserted"} <= {c["type"] for c in full["changes"]}
    res = _compare(client, a, b, report="both", report_types=["text-replace"])
    data = res["data"]
    # the on-screen list keeps everything; the reports only hold the chosen types
    assert len(data["changes"]) == len(full["changes"]) and data["report_types"] == ["text-replace"]
    payload = json.loads(download(client, res["outputs"][1]))
    assert payload["changes"] and {c["type"] for c in payload["changes"]} == {"text-replace"}
    assert payload["summary"]["total"] == len(payload["changes"]) and payload["report_types"] == ["text-replace"]
    report = _open(download(client, res["outputs"][0]))
    assert "zeppelin" in "".join(page.get_text() for page in report)
    # without unchanged sheets, only the pair holding a chosen change gets a sheet
    only = _compare(client, a, b, include_unchanged_pages=False, report_types=["text-replace"])["outputs"][0]
    every = _compare(client, a, b, include_unchanged_pages=False)["outputs"][0]
    assert only["page_count"] < every["page_count"]
    # annotated copy: only highlights for the replaced word, no page frames or deletion notes
    r = client.post(
        "/api/comparison/annotate",
        json={"file_ids": [a["file_id"], b["file_id"]], "report_types": ["text-replace"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["annotations"] == {"Highlight": 1}
    # unknown types are rejected
    bad = client.post(
        "/api/comparison/compare", json={"file_ids": [a["file_id"], b["file_id"]], "report_types": ["nope"]}
    )
    assert bad.status_code == 422


def _flow_doc(lines: list[str], per_page: list[int], numbered: bool = True) -> bytes:
    doc = pymupdf.open()
    i = 0
    for n in per_page:
        page = doc.new_page(width=595, height=842)
        for k in range(n):
            page.insert_text((72, 120 + 22 * k), lines[i], fontsize=11)
            i += 1
        if numbered:
            page.insert_text((280, 815), f"Page {doc.page_count}", fontsize=9)
            page.insert_text((72, 40), "Annual review draft", fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


def test_content_flow_ignores_reflow_across_page_break(client):
    lines = _lines(7, n_lines=16)
    old = upload(client, _flow_doc(lines, [10, 6]), "flow-old.pdf")
    new = upload(client, _flow_doc(lines, [8, 8]), "flow-new.pdf")
    per_page = _compare(client, old, new, report="json", mode="text")["data"]
    assert per_page["summary"]["total"] > 0  # lines 9-10 look deleted on p1 and inserted on p2
    flow = _compare(client, old, new, report="json", mode="content-flow")["data"]
    assert flow["mode"] == "content-flow" and flow["summary"]["total"] == 0, flow["changes"]

    # a real edit is still found and mapped to the page and rects where it now lives
    edited = list(lines)
    edited[9] = edited[9] + " zeppelin"
    new2 = upload(client, _flow_doc(edited, [8, 8]), "flow-new2.pdf")
    res = _compare(client, old, new2, report="both", mode="content-flow")
    ch = res["data"]["changes"]
    assert len(ch) == 1 and ch[0]["type"] == "text-insert" and ch[0]["new"] == "zeppelin"
    assert ch[0]["new_page"] == 2 and ch[0]["new_rects"]
    assert res["outputs"][0]["name"] == "comparison-report.pdf"
