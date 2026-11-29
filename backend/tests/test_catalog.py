from __future__ import annotations

import gzip
import io
import json
import shutil
import uuid

import pymupdf
import pytest

from app.tools.catalog import EMBED_NAME, build_fts_query, pdf_date_iso

from .conftest import download, make_pdf, upload, wait_job


def _pdf(
    pages: list[str],
    *,
    title: str = "",
    author: str = "",
    toc=None,
    comment: str | None = None,
    comment_author: str = "Reviewer",
    field: tuple[str, str] | None = None,
    attachment: str | None = None,
    mod_date: str | None = None,
) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page(width=595, height=842)
        page.insert_textbox(pymupdf.Rect(72, 72, 520, 760), text, fontsize=11)
    meta = {"title": title, "author": author}
    if mod_date:
        meta["modDate"] = mod_date
    doc.set_metadata(meta)
    if toc:
        doc.set_toc(toc)
    if comment:
        annot = doc[len(pages) - 1].add_text_annot((300, 400), comment)
        annot.set_info(title=comment_author)
        annot.update()
    if field:
        w = pymupdf.Widget()
        w.field_name, w.field_value = field
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(72, 780, 300, 800)
        doc[0].add_widget(w)
    if attachment:
        doc.embfile_add(attachment, b"hello", filename=attachment, desc="supporting spreadsheet")
    data = doc.tobytes()
    doc.close()
    return data


ALPHA = _pdf(
    [
        "Quarterly revenue grew strongly across the northern region.",
        "The aurora borealis was visible from the observatory last winter.",
        "Closing remarks about budgets.",
    ],
    title="Alpha report",
    author="Ada Lovelace",
    toc=[[1, "Introduction", 1], [1, "Celestial observations", 2]],
    comment="Please double-check the zeppelin figures",
    field=("customer_name", "Grace Hopper"),
    attachment="ledger-2024.xlsx",
    mod_date="D:20240315120000Z",
)
BETA = _pdf(
    ["Machine learning pipelines need careful monitoring.", "Gradient descent converges slowly on noisy data."],
    title="Beta notes",
    author="Alan Turing",
    mod_date="D:20210101090000Z",
)


def _create(client, name: str | None = None, **options) -> dict:
    r = client.post(
        "/api/catalog/indexes",
        json={"name": name or f"Library {uuid.uuid4().hex[:6]}", "description": "test", "options": options},
    )
    assert r.status_code == 200, r.text
    return r.json()["index"]


def _add(client, index_id: str, *pdfs: tuple[bytes, str]) -> dict:
    ids = [upload(client, data, name)["file_id"] for data, name in pdfs]
    r = client.post(f"/api/catalog/indexes/{index_id}/add", json={"file_ids": ids})
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json())
    assert job["state"] == "done", job
    return job["result"]


def _search(client, index_id: str, q: str, **kw) -> dict:
    r = client.post("/api/catalog/search", json={"index_ids": [index_id], "q": q, **kw})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def library(client):
    index = _create(client)
    res = _add(client, index["id"], (ALPHA, "alpha.pdf"), (BETA, "beta.pdf"))
    docs = {d["name"]: d["doc_id"] for d in res["data"]["added"]}
    return index, docs


def test_create_list_get_and_duplicate_name(client):
    shelf = f"Unique shelf {uuid.uuid4().hex[:8]}"
    index = _create(client, shelf, stemming="none", stop_words=True)
    assert index["options"]["stemming"] == "none" and index["options"]["stop_words"] is True
    assert index["doc_count"] == 0
    r = client.post("/api/catalog/indexes", json={"name": shelf})
    assert r.status_code == 409
    listed = client.get("/api/catalog/indexes").json()["indexes"]
    assert any(i["id"] == index["id"] for i in listed)
    stats = client.get(f"/api/catalog/indexes/{index['id']}").json()
    assert stats["documents"] == [] and stats["segments"]["text"] == 0
    assert client.get(f"/api/catalog/indexes/{uuid.uuid4()}").status_code == 404
    assert client.post("/api/catalog/indexes", json={"name": "   "}).status_code == 422


def test_add_two_documents_and_search_text(client, library):
    index, docs = library
    stats = client.get(f"/api/catalog/indexes/{index['id']}").json()
    assert stats["index"]["doc_count"] == 2 and stats["index"]["page_count"] == 5
    assert stats["segments"]["text"] == 5
    assert stats["segments"]["comments"] == 1 and stats["segments"]["bookmarks"] == 2
    assert stats["segments"]["fields"] == 1 and stats["segments"]["metadata"] == 2
    assert stats["segments"]["attachments"] == 1

    res = _search(client, index["id"], "aurora")
    assert res["total_docs"] == 1
    hit_doc = res["results"][0]
    assert hit_doc["doc_id"] == docs["alpha.pdf"] and hit_doc["name"] == "alpha.pdf"
    hit = hit_doc["hits"][0]
    assert hit["page"] == 2 and hit["scope"] == "text"
    assert "<mark>aurora</mark>" in hit["snippet"]
    assert res["took_ms"] >= 0

    res = _search(client, index["id"], "gradient")
    assert [d["doc_id"] for d in res["results"]] == [docs["beta.pdf"]]
    assert res["results"][0]["hits"][0]["page"] == 2

    # Porter stemming: "converge" finds "converges"; prefix search works too.
    assert _search(client, index["id"], "converge")["total_docs"] == 1
    assert _search(client, index["id"], "pipel*")["total_docs"] == 1
    # Boolean operators.
    assert _search(client, index["id"], "aurora OR gradient")["total_docs"] == 2
    assert _search(client, index["id"], "aurora AND gradient")["total_docs"] == 0
    assert _search(client, index["id"], "revenue NOT gradient")["total_docs"] == 1


def test_phrase_proximity_and_case(client, library):
    index, docs = library
    res = _search(client, index["id"], '"aurora borealis"')
    assert res["total_docs"] == 1 and res["results"][0]["hits"][0]["page"] == 2
    assert _search(client, index["id"], '"borealis aurora"')["total_docs"] == 0
    # Proximity: words within N tokens of each other.
    assert _search(client, index["id"], "machine monitoring", proximity=5)["total_docs"] == 1
    assert _search(client, index["id"], "machine monitoring", proximity=1)["total_docs"] == 0
    # Match case is a post-filter on the indexed text.
    assert _search(client, index["id"], "Gradient", match_case=True)["total_docs"] == 1
    assert _search(client, index["id"], "GRADIENT", match_case=True)["total_docs"] == 0
    # Whole words off turns words into prefix searches.
    assert _search(client, index["id"], "observ", whole_words=False, scope=["text"])["total_docs"] == 1
    # Punctuation is quoted instead of breaking the FTS5 syntax.
    assert _search(client, index["id"], "ledger-2024")["total_docs"] == 1


def test_scopes_and_filters(client, library):
    index, docs = library
    res = _search(client, index["id"], "zeppelin", scope=["comments"])
    assert res["total_docs"] == 1
    hit = res["results"][0]["hits"][0]
    assert hit["scope"] == "comments" and hit["author"] == "Reviewer" and hit["page"] == 3
    assert _search(client, index["id"], "zeppelin", scope=["text"])["total_docs"] == 0

    bm = _search(client, index["id"], "celestial", scope=["bookmarks"])["results"][0]["hits"][0]
    assert bm["scope"] == "bookmarks" and bm["page"] == 2
    fld = _search(client, index["id"], "hopper", scope=["fields"])["results"][0]["hits"][0]
    assert fld["scope"] == "fields" and "customer_name" in fld["snippet"]
    meta = _search(client, index["id"], "lovelace", scope=["metadata"])["results"][0]
    assert meta["doc_id"] == docs["alpha.pdf"] and meta["hits"][0]["page"] is None
    att = _search(client, index["id"], "ledger", scope=["attachments"])["results"][0]
    assert att["doc_id"] == docs["alpha.pdf"]

    # Document filters.
    assert _search(client, index["id"], "the OR data", filters={"author": "turing"})["total_docs"] == 1
    assert _search(client, index["id"], "the OR data", filters={"title_contains": "alpha"})["total_docs"] == 1
    after = _search(client, index["id"], "the OR data", filters={"modified_after": "2023-01-01"})
    assert [d["doc_id"] for d in after["results"]] == [docs["alpha.pdf"]]
    before = _search(client, index["id"], "the OR data", filters={"modified_before": "2021-12-31", "author": ""})
    assert [d["doc_id"] for d in before["results"]] == [docs["beta.pdf"]]


def test_search_all_pagination_and_errors(client, library):
    index, _ = library
    r = client.post("/api/catalog/search", json={"index_ids": "all", "q": "the OR data", "page_size": 1})
    assert r.status_code == 200
    body = r.json()
    assert body["total_docs"] >= 2 and len(body["results"]) == 1 and body["pages"] >= 2
    r = client.post("/api/catalog/search", json={"index_ids": [str(uuid.uuid4())], "q": "x"})
    assert r.status_code == 404
    r = client.post("/api/catalog/search", json={"index_ids": [index["id"]], "q": "AND OR"})
    assert r.status_code == 400
    r = client.post("/api/catalog/search", json={"index_ids": [index["id"]], "q": "x", "scope": ["nope"]})
    assert r.status_code == 422


def test_export_csv(client, library):
    index, _ = library
    r = client.post("/api/catalog/search/export", json={"index_ids": [index["id"]], "q": "aurora OR gradient"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["rows"] == 2
    text = download(client, res["outputs"][0]).decode("utf-8-sig")
    lines = text.strip().splitlines()
    assert lines[0].startswith("index,document,doc_id")
    assert any("alpha.pdf" in ln and "aurora" in ln for ln in lines[1:])


def test_download_document_for_viewer(client, library):
    index, docs = library
    r = client.get(f"/api/catalog/documents/{docs['alpha.pdf']}/download", params={"page": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["page"] == 2 and body["viewer_url"] == f"/view/{body['file']['file_id']}?page=2"
    pdf = pymupdf.open(stream=download(client, body["file"]), filetype="pdf")
    assert pdf.page_count == 3 and "aurora" in pdf[1].get_text()
    # Cached: a second click reuses the same stored file; out-of-range pages are clamped.
    again = client.get(f"/api/catalog/documents/{docs['alpha.pdf']}/download", params={"page": 99}).json()
    assert again["file"]["file_id"] == body["file"]["file_id"] and again["page"] == 3
    assert client.get(f"/api/catalog/documents/{uuid.uuid4().hex}/download").status_code == 404


def test_duplicate_skipped_and_bad_input(client, library):
    index, _ = library
    res = _add(client, index["id"], (ALPHA, "alpha-copy.pdf"))
    assert res["data"]["added"] == [] and "already indexed" in res["data"]["skipped"][0]["reason"]
    png = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), 0).tobytes("png")
    img = upload(client, png, "x.png", "image/png")
    r = client.post(f"/api/catalog/indexes/{index['id']}/add", json={"file_ids": [img["file_id"]]})
    assert r.status_code == 400
    r = client.post(f"/api/catalog/indexes/{index['id']}/add", json={"file_ids": []})
    assert r.status_code == 400


def test_remove_rebuild_purge(client, library):
    index, docs = library
    r = client.post(f"/api/catalog/indexes/{index['id']}/remove", json={"doc_ids": [docs["beta.pdf"]]})
    assert r.status_code == 200, r.text
    assert r.json()["index"]["doc_count"] == 1 and r.json()["index"]["deleted_count"] == 1
    assert _search(client, index["id"], "gradient")["total_docs"] == 0
    r = client.post(f"/api/catalog/indexes/{index['id']}/remove", json={"doc_ids": ["0" * 32]})
    assert r.status_code == 404

    # Change the tokenizer, then rebuild: stemming is off afterwards.
    r = client.put(f"/api/catalog/indexes/{index['id']}", json={"options": {"stemming": "none"}})
    assert r.status_code == 200 and r.json()["index"]["needs_rebuild"] is True
    assert _search(client, index["id"], "observe")["total_docs"] == 1  # still the porter table
    r = client.post(f"/api/catalog/indexes/{index['id']}/rebuild", json={})
    job = wait_job(client, r.json())
    assert job["state"] == "done", job
    data = job["result"]["data"]
    assert data["rebuilt"] == 1 and data["purged"] == 1 and data["index"]["needs_rebuild"] is False
    assert _search(client, index["id"], "observe")["total_docs"] == 0
    assert _search(client, index["id"], "observatory")["total_docs"] == 1
    stats = client.get(f"/api/catalog/indexes/{index['id']}").json()
    assert [d["name"] for d in stats["documents"]] == ["alpha.pdf"]

    # Remove + purge drops the document and its stored copy.
    client.post(f"/api/catalog/indexes/{index['id']}/remove", json={"doc_ids": [docs["alpha.pdf"]]})
    r = client.post(f"/api/catalog/indexes/{index['id']}/purge")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["purged"] == 1 and body["index"]["doc_count"] == 0 and body["index"]["deleted_count"] == 0
    assert client.get(f"/api/catalog/documents/{docs['alpha.pdf']}/download").status_code == 404


def test_update_reindexes_changed_documents(client, library):
    index, docs = library
    changed = _pdf(["The beta notes now discuss quantum annealing."], title="Beta notes v2")
    ids = [
        upload(client, changed, "beta.pdf")["file_id"],
        upload(client, ALPHA, "alpha.pdf")["file_id"],
        upload(client, make_pdf(1, "Gamma"), "gamma.pdf")["file_id"],
    ]
    r = client.post(f"/api/catalog/indexes/{index['id']}/update", json={"file_ids": ids})
    job = wait_job(client, r.json())
    assert job["state"] == "done", job
    data = job["result"]["data"]
    assert [d["doc_id"] for d in data["updated"]] == [docs["beta.pdf"]]
    assert [d["name"] for d in data["unchanged"]] == ["alpha.pdf"]
    assert [d["name"] for d in data["added"]] == ["gamma.pdf"]
    assert _search(client, index["id"], "annealing")["results"][0]["doc_id"] == docs["beta.pdf"]
    assert _search(client, index["id"], "gradient")["total_docs"] == 0
    assert data["index"]["doc_count"] == 3
    r = client.post(f"/api/catalog/indexes/{index['id']}/update", json={"file_ids": ids[:1], "doc_ids": []})
    assert r.status_code == 400


def test_delete_index(client):
    index = _create(client)
    _add(client, index["id"], (BETA, "beta.pdf"))
    r = client.delete(f"/api/catalog/indexes/{index['id']}")
    assert r.status_code == 200 and r.json()["documents_removed"] == 1
    assert client.get(f"/api/catalog/indexes/{index['id']}").status_code == 404
    assert client.delete(f"/api/catalog/indexes/{index['id']}").status_code == 404


def test_stop_words_option(client):
    index = _create(client, stop_words=True)
    _add(client, index["id"], (BETA, "beta.pdf"))
    res = _search(client, index["id"], "the gradient")
    assert res["total_docs"] == 1 and any("Ignored common words" in w for w in res["warnings"])
    r = client.post("/api/catalog/search", json={"index_ids": [index["id"]], "q": "the of"})
    assert r.status_code == 400


def test_query_builder():
    assert build_fts_query("alpha beta").fts == "alpha AND beta"
    assert build_fts_query("(a OR b) c").fts == "( a OR b ) AND c"
    assert build_fts_query("c (a OR b) NOT d").fts == "c AND ( a OR b ) NOT d"
    assert build_fts_query("(common OR) filler").fts == "( common ) AND filler"
    assert build_fts_query("common AND (").fts == "common"
    assert build_fts_query("(a b").fts == "( a AND b )"
    assert build_fts_query("a) b").fts == "a AND b"
    pq = build_fts_query("x OR y", proximity=3)
    assert pq.fts == "x OR y" and pq.notes and "Proximity" in pq.notes[0]
    assert build_fts_query('"a b" OR c*').fts == '"a b" OR c*'
    assert build_fts_query("e-mail").fts == '"e-mail"'
    assert build_fts_query("alpha beta", proximity=4).fts == "NEAR(alpha beta, 4)"
    assert build_fts_query("alpha", whole_words=False).fts == "alpha*"
    assert build_fts_query("the cat AND the", stop_words=True).fts == "cat"
    assert pdf_date_iso("D:20240131120000+01'00'") == "2024-01-31T12:00:00"
    assert pdf_date_iso("garbage") is None


def test_embedded_index(client):
    pdf = _pdf(["Alpha bravo charlie.", "Delta echo foxtrot.", "Golf hotel India bravo."])
    src = upload(client, pdf, "big.pdf")
    r = client.post("/api/catalog/search-embedded", json={"file_id": src["file_id"], "q": "bravo"})
    assert r.status_code == 422
    r = client.post("/api/catalog/embed", json={"file_id": src["file_id"]})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["attachment"] == EMBED_NAME and res["data"]["words"] > 5
    out = res["outputs"][0]
    data = download(client, out)
    doc = pymupdf.open(stream=data, filetype="pdf")
    assert EMBED_NAME in doc.embfile_names()
    payload = json.loads(gzip.decompress(doc.embfile_get(EMBED_NAME)))
    assert payload["words"]["bravo"] == [1, 3]
    assert doc[0].get_text().strip().startswith("Alpha bravo")  # page content untouched

    def q(query: str, **kw) -> dict:
        r = client.post("/api/catalog/search-embedded", json={"file_id": out["file_id"], "q": query, **kw})
        assert r.status_code == 200, r.text
        return r.json()["data"]

    assert [h["page"] for h in q("bravo")["hits"]] == [1, 3]
    assert [h["page"] for h in q("bravo hotel")["hits"]] == [3]
    assert [h["page"] for h in q('"echo foxtrot"')["hits"]] == [2]
    assert q('"foxtrot echo"')["hits"] == []
    assert [h["page"] for h in q("fox*")["hits"]] == [2]
    assert [h["page"] for h in q("bravo NOT golf")["hits"]] == [1]
    assert [h["page"] for h in q("alpha OR delta")["hits"]] == [1, 2]
    assert q("india", match_case=True)["hits"] == []
    assert "bravo" in q("bravo")["hits"][0]["snippet"].lower()
    # Re-embedding replaces the index instead of adding a second one.
    again = client.post("/api/catalog/embed", json={"file_id": out["file_id"]}).json()
    assert again["data"]["replaced_existing"] is True


def test_encrypted_documents_need_the_password(client):
    doc = pymupdf.open(stream=_pdf(["Confidential merger plans for Project Kestrel."]), filetype="pdf")
    locked = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="s3cret", owner_pw="owner")
    index = _create(client)
    res = _add(client, index["id"], (locked, "locked.pdf"))
    assert res["data"]["added"] == [] and "password" in res["data"]["skipped"][0]["reason"]
    fid = upload(client, locked, "locked.pdf")["file_id"]
    r = client.post(f"/api/catalog/indexes/{index['id']}/add", json={"file_ids": [fid], "password": "s3cret"})
    job = wait_job(client, r.json())
    assert job["state"] == "done" and len(job["result"]["data"]["added"]) == 1
    assert _search(client, index["id"], "kestrel")["total_docs"] == 1


@pytest.mark.skipif(shutil.which("tesseract") is not None, reason="checks the no-Tesseract fallback")
def test_ocr_missing_text_degrades_without_tesseract(client):
    doc = pymupdf.open()
    page = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), 0)
    pix.clear_with(180)
    page.insert_image(pymupdf.Rect(72, 72, 300, 300), pixmap=pix)
    index = _create(client, ocr_missing_text=True)
    res = _add(client, index["id"], (doc.tobytes(), "scan.pdf"))
    assert len(res["data"]["added"]) == 1
    assert any("Tesseract" in w for w in res["warnings"])


def test_grouped_boolean_queries(client, library):
    index, docs = library
    res = _search(client, index["id"], "(aurora OR gradient) observatory")
    assert [d["doc_id"] for d in res["results"]] == [docs["alpha.pdf"]]
    assert not any("literally" in w for w in res["warnings"])
    res = _search(client, index["id"], "(machine OR zeppelin) (pipelines OR descent)")
    assert [d["doc_id"] for d in res["results"]] == [docs["beta.pdf"]]
    # A broken query falls back to its words, without turning operators into required words.
    res = _search(client, index["id"], "NEAR(gradient noisy")
    assert res["total_docs"] == 1 and "NEAR" not in res["query"]
    res = _search(client, index["id"], "xylophone OR gradient", proximity=3)
    assert res["total_docs"] == 1 and any("Proximity" in w for w in res["warnings"])


def test_stop_words_are_per_index_and_unicode_author_filter(client):
    stop = _create(client, stop_words=True)
    keep = _create(client, stop_words=False)
    _add(client, stop["id"], (BETA, "beta.pdf"))
    zoe = _pdf(["The theory of the gradient field."], title="Notes", author="Zoë Ångström")
    _add(client, keep["id"], (zoe, "zoe.pdf"))
    body = {"index_ids": [stop["id"], keep["id"]], "q": '"the gradient"'}
    r = client.post("/api/catalog/search", json=body)
    assert r.status_code == 200, r.text
    names = {d["name"] for d in r.json()["results"]}
    assert "zoe.pdf" in names  # phrase kept intact for the index without stop words
    # Only stop words: the stop-word index has nothing to search, the other still answers.
    r = client.post("/api/catalog/search", json={"index_ids": [stop["id"], keep["id"]], "q": "the"})
    assert r.status_code == 200 and {d["name"] for d in r.json()["results"]} == {"zoe.pdf"}
    for author in ("zoë", "ZOË", "ångström"):
        res = _search(client, keep["id"], "gradient", filters={"author": author})
        assert res["total_docs"] == 1, author
    assert _search(client, keep["id"], "gradient", filters={"title_contains": "NOTES"})["total_docs"] == 1


def test_get_index_does_not_touch_updated(client, library):
    index, _ = library
    first = client.get(f"/api/catalog/indexes/{index['id']}").json()["index"]["updated"]
    second = client.get(f"/api/catalog/indexes/{index['id']}").json()["index"]["updated"]
    assert first == second


def test_embed_keeps_encryption_and_detects_changes(client):
    doc = pymupdf.open(stream=_pdf(["Kestrel nesting sites.", "Second page text."]), filetype="pdf")
    locked = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="own")
    src = upload(client, locked, "locked.pdf")
    r = client.post("/api/catalog/embed", json={"file_id": src["file_id"], "password": "pw"})
    assert r.status_code == 200, r.text
    out = r.json()["outputs"][0]
    saved = pymupdf.open(stream=download(client, out), filetype="pdf")
    assert saved.needs_pass and saved.authenticate("pw")
    assert EMBED_NAME in saved.embfile_names()
    r = client.post("/api/catalog/search-embedded", json={"file_id": out["file_id"], "q": "kestrel", "password": "pw"})
    assert r.status_code == 200, r.text
    assert [h["page"] for h in r.json()["data"]["hits"]] == [1] and r.json()["warnings"] == []

    # Same page count, different text: the content fingerprint flags the index as stale.
    plain = upload(client, _pdf(["Alpha bravo.", "Charlie delta."]), "plain.pdf")
    out = client.post("/api/catalog/embed", json={"file_id": plain["file_id"]}).json()["outputs"][0]
    edited = pymupdf.open(stream=download(client, out), filetype="pdf")
    edited[1].insert_text((72, 400), "Echo foxtrot added later.")
    changed = upload(client, edited.tobytes(), "changed.pdf")
    r = client.post("/api/catalog/search-embedded", json={"file_id": changed["file_id"], "q": "alpha"})
    assert r.status_code == 200 and any("different version" in w for w in r.json()["warnings"])


def test_embedded_search_short_words_are_scanned(client):
    src = upload(client, _pdf(["Vitamin A dosage.", "Nothing here.", "Year 2024 summary."]), "short.pdf")
    out = client.post(
        "/api/catalog/embed", json={"file_id": src["file_id"], "min_word_length": 3, "include_numbers": False}
    ).json()["outputs"][0]

    def q(query: str) -> dict:
        r = client.post("/api/catalog/search-embedded", json={"file_id": out["file_id"], "q": query})
        assert r.status_code == 200, r.text
        return r.json()

    res = q('"vitamin a"')
    assert [h["page"] for h in res["data"]["hits"]] == [1] and any("scanned" in w for w in res["warnings"])
    res = q("2024")
    assert [h["page"] for h in res["data"]["hits"]] == [3] and any("numbers" in w for w in res["warnings"])
    assert q("vitamin")["warnings"] == []


# ---- tags / signatures / custom / xmp scopes and the embedded index lifecycle -----------------

_XMP = """<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/"
     xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/"
     xmp:CreatorTool="Quillwright Studio" xmpMM:DocumentID="uuid:1234">
   <dc:rights><rdf:Alt><rdf:li xml:lang="x-default">Copyright Marmalade Holdings</rdf:li></rdf:Alt></dc:rights>
   <dc:subject><rdf:Bag><rdf:li>periwinkle</rdf:li><rdf:li>budget</rdf:li></rdf:Bag></dc:subject>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""


def _jpeg_with_exif() -> bytes:
    from PIL import Image

    img = Image.new("RGB", (40, 30), (200, 80, 40))
    exif = Image.Exif()
    exif[0x010F] = "Hasselblad"
    exif[0x013B] = "Octavia Quint"
    exif[0x8298] = "Copyright Quint Photo"
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif.tobytes())
    return buf.getvalue()


def _rich_pdf() -> bytes:
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 72), "Plain body text on the first page.", fontsize=11)
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 72), "Second page body.", fontsize=11)
    p2.insert_image(pymupdf.Rect(72, 100, 272, 250), stream=_jpeg_with_exif())
    # Structure tree: Document -> Figure (Alt on page 2) + Span (ActualText on page 1).
    root, docel, fig, span = (doc.get_new_xref() for _ in range(4))
    doc.update_object(
        fig,
        f"<< /Type /StructElem /S /Figure /P {docel} 0 R /Pg {doc[1].xref} 0 R "
        "/Alt (Diagram of the tangerine pipeline) /K 0 >>",
    )
    doc.update_object(
        span,
        f"<< /Type /StructElem /S /Span /P {docel} 0 R /Pg {doc[0].xref} 0 R "
        "/ActualText (xylophone ligature) /K 1 >>",
    )
    doc.update_object(docel, f"<< /Type /StructElem /S /Document /P {root} 0 R /K [{span} 0 R {fig} 0 R] >>")
    doc.update_object(root, f"<< /Type /StructTreeRoot /K {docel} 0 R >>")
    doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", f"{root} 0 R")
    doc.xref_set_key(doc.pdf_catalog(), "MarkInfo", "<< /Marked true >>")
    # A signed signature field (signature dictionary only; nothing cryptographic is checked).
    w = pymupdf.Widget()
    w.field_name = "approver"
    w.field_type = pymupdf.PDF_WIDGET_TYPE_SIGNATURE
    w.rect = pymupdf.Rect(72, 700, 272, 760)
    doc[0].add_widget(w)
    sig = doc.get_new_xref()
    doc.update_object(
        sig,
        "<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached "
        "/Name (Rosalind Vantablack) /Reason (Quarterly approval) "
        "/Location (Reykjavik) /M (D:20240610083000Z) /Contents <00> /ByteRange [0 0 0 0] >>",
    )
    widget = next(doc[0].widgets(types=[pymupdf.PDF_WIDGET_TYPE_SIGNATURE]))
    doc.xref_set_key(widget.xref, "V", f"{sig} 0 R")
    # Custom Info keys and an XMP packet.
    doc.set_metadata({"title": "Rich scopes"})
    info = int(doc.xref_get_key(-1, "Info")[1].split()[0])
    doc.xref_set_key(info, "Department", "(Cartography wing)")
    doc.xref_set_key(info, "ProjectCode", "(ZX-quokka)")
    doc.set_xml_metadata(_XMP)
    data = doc.tobytes()
    doc.close()
    return data


def test_extract_new_scopes_directly():
    from app.tools.catalog import (
        IndexOptions,
        extract,
        extract_custom_info,
        extract_image_exif,
        extract_signatures,
        extract_tags,
        extract_xmp,
    )

    doc = pymupdf.open(stream=_rich_pdf(), filetype="pdf")
    tags = extract_tags(doc)
    assert ("Span: xylophone ligature", 1) in tags
    assert ("Figure: Diagram of the tangerine pipeline", 2) in tags
    [(sig_text, sig_page, signer)] = extract_signatures(doc)
    assert sig_page == 1 and signer == "Rosalind Vantablack"
    assert "Reason: Quarterly approval" in sig_text and "Location: Reykjavik" in sig_text
    assert "2024-06-10" in sig_text
    custom = extract_custom_info(doc)
    assert "Department: Cartography wing" in custom and "ProjectCode: ZX-quokka" in custom
    assert not any(c.startswith("Title") for c in custom)
    [(exif_text, exif_page)] = extract_image_exif(doc)
    assert exif_page == 2 and "Hasselblad" in exif_text and "Octavia Quint" in exif_text
    xmp = " | ".join(extract_xmp(doc))
    assert "Quillwright Studio" in xmp and "periwinkle, budget" in xmp and "Marmalade" in xmp
    assert "uuid:1234" not in xmp  # identifiers are not indexed
    # Options switch the scopes off.
    off = extract(
        doc,
        IndexOptions(include_tags=False, include_signatures=False, include_custom_metadata=False, include_xmp=False),
    )
    assert not {s for _c, _p, s, _a in off.segments} & {"tags", "signatures", "custom", "xmp"}
    doc.close()


def test_xmp_with_entities_is_ignored():
    from app.tools.catalog import extract_xmp

    doc = pymupdf.open()
    doc.new_page()
    doc.set_xml_metadata('<!DOCTYPE x [<!ENTITY a "boom">]><x:xmpmeta xmlns:x="adobe:ns:meta/">&a;</x:xmpmeta>')
    assert extract_xmp(doc) == []
    doc.close()


def test_search_new_scopes(client):
    index = _create(client)
    res = _add(client, index["id"], (_rich_pdf(), "rich.pdf"))
    assert res["data"]["added"]
    stats = client.get(f"/api/catalog/indexes/{index['id']}").json()
    for scope in ("tags", "signatures", "custom", "xmp"):
        assert stats["segments"][scope] >= 1, scope

    tag = _search(client, index["id"], "tangerine", scope=["tags"])["results"][0]["hits"][0]
    assert tag["scope"] == "tags" and tag["page"] == 2
    assert _search(client, index["id"], "tangerine", scope=["text"])["total_docs"] == 0
    sig = _search(client, index["id"], "reykjavik", scope=["signatures"])["results"][0]["hits"][0]
    assert sig["scope"] == "signatures" and sig["author"] == "Rosalind Vantablack" and sig["page"] == 1
    cus = _search(client, index["id"], "cartography", scope=["custom"])["results"][0]["hits"][0]
    assert cus["scope"] == "custom"
    exif = _search(client, index["id"], "hasselblad", scope=["custom"])["results"][0]["hits"][0]
    assert exif["page"] == 2
    xmp = _search(client, index["id"], "periwinkle", scope=["xmp"])["results"][0]["hits"][0]
    assert xmp["scope"] == "xmp"
    assert _search(client, index["id"], "quillwright", scope=["metadata"])["total_docs"] == 0

    # Turning a scope off marks the index for rebuild and the rebuilt index drops it.
    r = client.put(f"/api/catalog/indexes/{index['id']}", json={"options": {"include_xmp": False}})
    assert r.status_code == 200, r.text
    job = wait_job(client, client.post(f"/api/catalog/indexes/{index['id']}/rebuild", json={}).json())
    assert job["state"] == "done", job
    assert _search(client, index["id"], "periwinkle")["total_docs"] == 0


def test_embedded_index_candidates_staleness_and_remove(client):
    src = upload(client, _pdf(["Alpha bravo.", "Charlie delta.", "Alpha again."]), "embed-life.pdf")
    out = client.post("/api/catalog/embed", json={"file_id": src["file_id"]}).json()["outputs"][0]
    data = download(client, out)
    doc = pymupdf.open(stream=data, filetype="pdf")
    payload = json.loads(gzip.decompress(doc.embfile_get(EMBED_NAME)))
    assert payload["version"] == 2 and len(payload["text_digest"]) == 64
    doc.close()

    r = client.post(
        "/api/catalog/search-embedded", json={"file_id": out["file_id"], "q": "alpha", "candidates_only": True}
    )
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["candidates"] == [1, 3] and d["hits"] == [] and d["stale"] is False and d["page_count"] == 3

    # Re-saving without touching the text renumbers objects but is not "stale" (text digest matches).
    resaved = pymupdf.open(stream=data, filetype="pdf")
    resaved.set_metadata({"title": "Renamed"})
    again = upload(client, resaved.tobytes(garbage=4, deflate=True), "resaved.pdf")
    d2 = client.post("/api/catalog/search-embedded", json={"file_id": again["file_id"], "q": "alpha"}).json()
    assert d2["data"]["stale"] is False and d2["warnings"] == []

    # Changing the text makes it stale.
    resaved[1].insert_text((72, 500), "Echo foxtrot.")
    changed = upload(client, resaved.tobytes(), "changed2.pdf")
    d3 = client.post("/api/catalog/search-embedded", json={"file_id": changed["file_id"], "q": "alpha"}).json()
    assert d3["data"]["stale"] is True
    resaved.close()

    # Remove the embedded index.
    r = client.post("/api/catalog/embed/remove", json={"file_id": out["file_id"]})
    assert r.status_code == 200, r.text
    cleaned = pymupdf.open(stream=download(client, r.json()["outputs"][0]), filetype="pdf")
    assert EMBED_NAME not in cleaned.embfile_names() and cleaned.page_count == 3
    cleaned.close()
    r = client.post("/api/catalog/embed/remove", json={"file_id": r.json()["outputs"][0]["file_id"]})
    assert r.status_code == 422
    # Other attachments survive.
    with_att = upload(client, _pdf(["One."], attachment="keep.txt"), "att.pdf")
    emb = client.post("/api/catalog/embed", json={"file_id": with_att["file_id"]}).json()["outputs"][0]
    rem = client.post("/api/catalog/embed/remove", json={"file_id": emb["file_id"]}).json()["outputs"][0]
    kept = pymupdf.open(stream=download(client, rem), filetype="pdf")
    assert kept.embfile_names() == ["keep.txt"]
    kept.close()
