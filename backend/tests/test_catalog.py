from __future__ import annotations

import gzip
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
