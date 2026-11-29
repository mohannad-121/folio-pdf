from __future__ import annotations

import pymupdf

from .conftest import download, make_pdf, upload


def _open(data: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=data, filetype="pdf")


def _spans(page: pymupdf.Page) -> list[dict]:
    return [s for b in page.get_text("dict")["blocks"] for ln in b.get("lines", []) for s in ln["spans"]]


def _rich_pdf() -> bytes:
    """Two pages: mixed fonts, an image, a vector shape, a wrapped paragraph and a rotated line."""
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((72, 72), "Invoice for ACME Corp", fontsize=18, fontname="hebo")
    p.insert_text((72, 120), "The quick brown fox jumps over the lazy dog.", fontsize=11)
    p.insert_text((72, 150), "Contact ACME at acme@example.com or call ACME today.", fontsize=11, fontname="tiro")
    p.insert_text((72, 180), "Pacme is not a whole word match", fontsize=11, fontname="cour", color=(0, 0, 1))
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 40), 0)
    pix.clear_with(120)
    p.insert_image(pymupdf.Rect(300, 300, 420, 380), pixmap=pix)
    p.draw_rect(pymupdf.Rect(72, 400, 200, 450), color=(1, 0, 0), width=2)
    p.insert_text((400, 600), "Sideways ACME", fontsize=11, rotate=90)
    # a paragraph wrapped by insert_textbox so a phrase breaks across lines
    p.insert_textbox(
        pymupdf.Rect(72, 500, 220, 600),
        "Payment terms: net thirty days from the invoice date unless agreed otherwise.",
        fontsize=11,
    )
    q = doc.new_page(width=595, height=842)
    q.insert_text((72, 72), "Page two mentions ACME twice: ACME.", fontsize=12)
    q.insert_text((72, 100), "Teh recieve was definately late.", fontsize=12)
    q.insert_text((72, 130), "Reference QZXV is uppercase.", fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


# ---- find ----------------------------------------------------------------------------------------


def test_find_returns_pages_rects_and_context(client):
    f = upload(client, _rich_pdf(), "doc.pdf")
    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": "acme"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["total"] == 8 and len(data["matches"]) == 8
    first = data["matches"][0]
    assert first["page"] == 1 and first["text"] == "ACME" and "Invoice" in first["context"]
    x0, y0, x1, y1 = first["rect"]
    assert 72 <= x0 < x1 < 300 and 50 < y0 < y1 < 80
    assert {m["page"] for m in data["matches"]} == {1, 2}
    assert r.json()["outputs"] == []

    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": "acme", "pages": "2"})
    assert r.json()["data"]["total"] == 2

    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": "ACME", "case_sensitive": True})
    assert r.json()["data"]["total"] == 6  # "Pacme" and "acme@" are lowercase

    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": "acme", "whole_word": True})
    assert r.json()["data"]["total"] == 7  # drops "Pacme"; "@" is a word boundary, so "acme@" stays

    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": r"\b[a-z]+@[a-z.]+", "regex": True})
    assert [m["text"] for m in r.json()["data"]["matches"]] == ["acme@example.com"]


def test_find_matches_across_a_line_break(client):
    f = upload(client, _rich_pdf(), "doc.pdf")
    doc = _open(_rich_pdf())
    para = [ln for ln in doc[0].get_text().splitlines() if "Payment terms" in ln][0]
    words = para.split()
    # the phrase formed by the last word of line 1 and the first of line 2
    text = doc[0].get_text()
    nxt = text.splitlines()[text.splitlines().index(para) + 1]
    phrase = f"{words[-1]} {nxt.split()[0]}"
    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": phrase})
    assert r.status_code == 200, r.text
    m = r.json()["data"]["matches"]
    assert len(m) == 1 and m[0]["lines"] == 2 and m[0]["text"] == phrase


def test_find_errors(client):
    f = upload(client, make_pdf(1), "doc.pdf")
    assert client.post("/api/textops/find", json={"file_id": f["file_id"], "find": ""}).status_code == 422
    assert client.post("/api/textops/find", json={"find": "x"}).status_code == 400
    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": "(", "regex": True})
    assert r.status_code == 400 and "regular expression" in r.json()["detail"]
    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": "x", "pages": "9-3"})
    assert r.status_code == 400
    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": "zzz-nothing"})
    assert r.status_code == 200 and r.json()["data"]["total"] == 0


# ---- replace -------------------------------------------------------------------------------------


def test_replace_word_keeps_images_and_graphics(client):
    src = _rich_pdf()
    before = _open(src)
    imgs_before = before[0].get_images()
    draws_before = len(before[0].get_drawings())
    f = upload(client, src, "doc.pdf")
    body = {"file_id": f["file_id"], "find": "brown", "replace": "green"}
    r = client.post("/api/textops/replace", json=body)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["replacements"] == 1 and res["data"]["pages"] == [1] and res["data"]["unresolved"] == []
    assert res["outputs"][0]["name"] == "doc-replaced.pdf" and res["outputs"][0]["page_count"] == 2
    out = _open(download(client, res["outputs"][0]))
    text = out[0].get_text()
    assert "green" in text and "brown" not in text
    assert "The quick" in text and "fox jumps over the lazy dog." in text
    imgs_after = out[0].get_images()
    assert [i[1:6] for i in imgs_after] == [i[1:6] for i in imgs_before]  # same width, height, bpc, colourspace
    assert pymupdf.Pixmap(out, imgs_after[0][0]).samples == pymupdf.Pixmap(before, imgs_before[0][0]).samples
    assert len(out[0].get_drawings()) == draws_before
    # the replacement sits where the old word was, in the original size
    words = {w[4]: w for w in out[0].get_text("words")}
    old = {w[4]: w for w in before[0].get_text("words")}["brown"]
    assert abs(words["green"][0] - old[0]) < 0.5 and abs(words["green"][3] - old[3]) < 0.5
    spans = _spans(out[0])
    green = [s for s in spans if "green" in s["text"]][0]
    assert abs(green["size"] - 11) < 0.01  # narrower than "brown", so no shrinking
    assert green["font"] == "Helvetica"
    # the rest of the document is untouched
    assert "Teh recieve" in out[1].get_text()


def test_replace_multi_page_counts_fonts_and_colours(client):
    f = upload(client, _rich_pdf(), "doc.pdf")
    body = {"file_id": f["file_id"], "find": "ACME", "replace": "Globex", "whole_word": True, "case_sensitive": True}
    r = client.post("/api/textops/replace", json=body)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["replacements"] == 6 and data["pages"] == [1, 2]
    out = _open(download(client, r.json()["outputs"][0]))
    t1, t2 = out[0].get_text(), out[1].get_text()
    assert t1.count("Globex") == 4 and t2.count("Globex") == 2
    assert "ACME" not in t1 and "ACME" not in t2
    assert "Pacme" in t1 and "acme@example.com" in t1  # not whole words, kept
    spans = _spans(out[0])
    globex = [s for s in spans if s["text"].strip() == "Globex"]
    fonts = {s["font"] for s in globex}
    assert any("Bold" in fn for fn in fonts)  # heading replacement is bold
    assert any("Times" in fn for fn in fonts)  # serif line replacement uses a serif face
    sizes = sorted(s["size"] for s in globex)
    assert 15 <= sizes[-1] <= 18 and any(abs(sz - 11) < 0.5 for sz in sizes)  # "Globex" is a bit wider than "ACME"
    # rotated text is replaced along its own direction
    lines = [ln for b in out[0].get_text("dict")["blocks"] for ln in b.get("lines", [])]
    rot = [ln for ln in lines if any("Globex" in s["text"] for s in ln["spans"]) and ln["dir"][1] != 0]
    assert rot and abs(rot[0]["dir"][1]) == 1


def test_replace_regex_groups_whole_word_max_and_shrink(client):
    f = upload(client, _rich_pdf(), "doc.pdf")
    body = {"file_id": f["file_id"], "find": r"(\w+)@example\.com", "replace": r"\1@folio.test", "regex": True}
    r = client.post("/api/textops/replace", json=body)
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert "acme@folio.test" in out[0].get_text() and "example.com" not in out[0].get_text()

    body = {"file_id": f["file_id"], "find": "acme", "replace": "X", "max_replacements": 2}
    r = client.post("/api/textops/replace", json=body)
    assert r.json()["data"]["replacements"] == 2 and r.json()["data"]["pages"] == [1]
    out = _open(download(client, r.json()["outputs"][0]))
    assert out[0].get_text().count("ACME") == 2 and out[1].get_text().count("ACME") == 2

    # a much longer replacement shrinks to the width of the hole
    body = {"file_id": f["file_id"], "find": "brown", "replace": "extraordinarily chestnut", "whole_word": True}
    r = client.post("/api/textops/replace", json=body)
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    spans = _spans(out[0])
    sp = [s for s in spans if "chestnut" in s["text"]][0]
    assert sp["size"] <= 6
    assert any("still wider" in w for w in r.json()["warnings"])  # even at the minimum size it does not fit

    # without shrinking the size is kept and a warning says it may overlap
    body["shrink_to_fit"] = False
    r = client.post("/api/textops/replace", json=body)
    assert any("wider" in w for w in r.json()["warnings"])
    out = _open(download(client, r.json()["outputs"][0]))
    spans = _spans(out[0])
    assert abs([s for s in spans if "chestnut" in s["text"]][0]["size"] - 11) < 0.01

    # colour override and delete (empty replacement)
    body = {"file_id": f["file_id"], "find": "lazy", "replace": "sleepy", "color": "#ff0000"}
    r = client.post("/api/textops/replace", json=body)
    out = _open(download(client, r.json()["outputs"][0]))
    spans = _spans(out[0])
    assert [s for s in spans if "sleepy" in s["text"]][0]["color"] == 0xFF0000
    r = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": "lazy ", "replace": ""})
    out = _open(download(client, r.json()["outputs"][0]))
    assert r.json()["data"]["replacements"] == 1
    text = out[0].get_text()
    assert "lazy" not in text and "over the" in text and "dog." in text  # no reflow: a gap is left


def test_replace_across_line_break_falls_back_to_lines(client):
    src = _rich_pdf()
    doc = _open(src)
    lines = doc[0].get_text().splitlines()
    para = [ln for ln in lines if "Payment terms" in ln][0]
    nxt = lines[lines.index(para) + 1]
    phrase = f"{para.split()[-1]} {nxt.split()[0]}"
    f = upload(client, src, "doc.pdf")
    r = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": phrase, "replace": "sixty days"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["replacements"] == 1
    assert any("spanned 2 lines" in w for w in res["warnings"])
    out = _open(download(client, res["outputs"][0]))
    text = " ".join(out[0].get_text().split())
    assert "sixty days" in text and phrase not in text
    assert "Payment terms" in text and "agreed otherwise" in text


def test_replace_in_tightly_set_text_leaves_neighbouring_lines_alone(client):
    """Line boxes overlap when leading < ascender + descender; only the matched glyphs may go."""
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 100), "ALPHA BRAVO CHARLIE", fontsize=20)
    p.insert_text((72, 116), "DELTA ECHOS FOXTROT", fontsize=20)
    p.insert_text((72, 132), "GOLFS HOTEL INDIAS", fontsize=20)
    f = upload(client, doc.tobytes(), "tight.pdf")
    r = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": "ECHOS", "replace": "ECHO"})
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    text = out[0].get_text()
    assert "ALPHA BRAVO CHARLIE" in text and "GOLFS HOTEL INDIAS" in text
    assert "ECHO" in text and "ECHOS" not in text and "DELTA" in text and "FOXTROT" in text


def test_find_and_replace_on_rotated_page_use_unrotated_space(client):
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((72, 100), "Hello rotated world", fontsize=12)
    want = p.search_for("rotated")[0]
    p.set_rotation(90)
    f = upload(client, doc.tobytes(), "rot.pdf")
    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": "rotated"})
    x0, y0, x1, y1 = r.json()["data"]["matches"][0]["rect"]
    assert abs(x0 - want.x0) < 0.5 and abs(y1 - want.y1) < 0.5
    r = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": "rotated", "replace": "turned"})
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert out[0].rotation == 90
    words = {w[4]: w for w in out[0].get_text("words")}
    assert "rotated" not in words and abs(words["turned"][0] - want.x0) < 0.5


def test_replace_errors(client):
    f = upload(client, make_pdf(1), "doc.pdf")
    r = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": "nope-nothing", "replace": "x"})
    assert r.status_code == 404
    body = {"file_id": f["file_id"], "find": "Hello", "replace": "x", "color": "zzz"}
    r = client.post("/api/textops/replace", json=body)
    assert r.status_code == 400
    r = client.post(
        "/api/textops/replace", json={"file_id": f["file_id"], "find": "(Hello)", "replace": r"\2", "regex": True}
    )
    assert r.status_code == 400 and "replacement" in r.json()["detail"].lower()
    txt = upload(client, b"hello", "note.txt", "text/plain")
    body = {"file_id": txt["file_id"], "find": "h", "replace": "x"}
    assert client.post("/api/textops/replace", json=body).status_code == 400


# ---- spell check ---------------------------------------------------------------------------------


def test_spellcheck_finds_injected_misspellings(client):
    f = upload(client, _rich_pdf(), "doc.pdf")
    r = client.post("/api/textops/spellcheck", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["language"] == "en" and data["words_checked"] > 20
    by_word = {m["word"].lower(): m for m in data["misspellings"]}
    assert {"teh", "recieve", "definately"} <= set(by_word)
    assert "qzxv" not in by_word  # ALL CAPS is ignored by default
    assert "quick" not in by_word and "invoice" not in by_word
    teh = by_word["teh"]
    assert teh["page"] == 2 and teh["count"] == 1 and teh["suggestions"][0] == "the"
    assert "receive" in by_word["recieve"]["suggestions"] and "definitely" in by_word["definately"]["suggestions"]
    x0, y0, x1, y1 = teh["rect"]
    assert 70 <= x0 < x1 < 120 and 85 < y0 < y1 < 105
    assert teh["occurrences"] == [{"page": 2, "rect": teh["rect"]}]

    r = client.post("/api/textops/spellcheck", json={"file_id": f["file_id"], "ignore_words": "teh, recieve"})
    words = {m["word"].lower() for m in r.json()["data"]["misspellings"]}
    assert "teh" not in words and "recieve" not in words and "definately" in words

    r = client.post("/api/textops/spellcheck", json={"file_id": f["file_id"], "pages": "1"})
    assert "teh" not in {m["word"].lower() for m in r.json()["data"]["misspellings"]}

    r = client.post("/api/textops/spellcheck", json={"file_id": f["file_id"], "ignore_uppercase": False})
    assert "qzxv" in {m["word"].lower() for m in r.json()["data"]["misspellings"]}

    r = client.post("/api/textops/spellcheck", json={"file_id": f["file_id"], "language": "klingon"})
    assert r.status_code == 400 and "Unsupported language" in r.json()["detail"]


def test_spellcheck_fix_by_rect_and_by_word(client):
    f = upload(client, _rich_pdf(), "doc.pdf")
    check = client.post("/api/textops/spellcheck", json={"file_id": f["file_id"]}).json()["data"]
    by_word = {m["word"].lower(): m for m in check["misspellings"]}
    teh = by_word["teh"]
    body = {
        "file_id": f["file_id"],
        "corrections": [
            {"page": teh["page"], "rect": teh["rect"], "replacement": teh["suggestions"][0]},
            {"word": "recieve", "replacement": "receipt"},
            {"page": 2, "word": "definately", "replacement": "definitely"},
        ],
    }
    r = client.post("/api/textops/spellcheck/fix", json=body)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["replacements"] == 3 and res["data"]["pages"] == [2] and res["data"]["unresolved"] == []
    assert res["outputs"][0]["name"] == "doc-corrected.pdf"
    out = _open(download(client, res["outputs"][0]))
    text = " ".join(out[1].get_text().split())
    for w in ("The receipt", "definitely", "was late."):  # "Teh" -> "The": capitalisation follows the original
        assert w in text
    assert "Teh" not in text and "recieve" not in text and "definately" not in text
    assert "Page two mentions ACME twice" in text

    # unresolved: wrong word at that rect; nothing matched at all -> 404
    bad = {"page": 2, "rect": teh["rect"], "word": "xyz", "replacement": "a"}
    body = {"file_id": f["file_id"], "corrections": [bad]}
    r = client.post("/api/textops/spellcheck/fix", json=body)
    assert r.status_code == 404
    body = {"file_id": f["file_id"], "corrections": [{"page": 9, "word": "teh", "replacement": "the"}]}
    assert client.post("/api/textops/spellcheck/fix", json=body).status_code == 400
    body = {"file_id": f["file_id"], "corrections": [{"rect": [0, 0, 1, 1], "replacement": "the"}]}
    assert client.post("/api/textops/spellcheck/fix", json=body).status_code == 400
    body = {"file_id": f["file_id"], "corrections": []}
    assert client.post("/api/textops/spellcheck/fix", json=body).status_code == 422


def test_spellcheck_fix_accepts_text_corrections(client):
    """The generic tool form sends corrections as one 'wrong = right' per line."""
    f = upload(client, _rich_pdf(), "doc.pdf")
    body = {"file_id": f["file_id"], "corrections": "teh = the\n2: recieve -> receive\n\ndefinately=definitely"}
    r = client.post("/api/textops/spellcheck/fix", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["replacements"] == 3
    text = " ".join(_open(download(client, r.json()["outputs"][0]))[1].get_text().split())
    assert "The receive" in text and "definitely" in text and "Teh" not in text
    body["corrections"] = "no separator here"
    r = client.post("/api/textops/spellcheck/fix", json=body)
    assert r.status_code == 422 and "wrong = right" in r.text
    body["corrections"] = " \n "
    assert client.post("/api/textops/spellcheck/fix", json=body).status_code == 422


def test_plan_metadata_merged():
    from app import plans

    assert plans.TOOL_TIERS["find"] == "free" and plans.TOOL_TIERS["find-replace"] == "plus"
    assert plans.ROUTE_TOOLS[("POST", "/api/textops/replace")] == "find-replace"
    assert "find" in plans.NON_TASK_TOOLS and "spell-check" in plans.NON_TASK_TOOLS
    assert "spell-check-fix" not in plans.NON_TASK_TOOLS


# ---- review regressions --------------------------------------------------------------------------


def _one_page(*lines: tuple[tuple[float, float], str]) -> bytes:
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    for pos, text in lines:
        p.insert_text(pos, text, fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def _replace(client, file_id: str, **body):
    return client.post("/api/textops/replace", json={"file_id": file_id, **body})


def test_replace_keeps_pending_redactions_unapplied(client):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 72), "Keep this sentence visible", fontsize=11)
    p.insert_text((72, 300), "Change me", fontsize=11)
    p.add_redact_annot(pymupdf.Rect(70, 60, 200, 80), fill=(0, 0, 0))
    f = upload(client, doc.tobytes(), "pending.pdf")
    r = _replace(client, f["file_id"], find="Change", replace="Alter")
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    page = out[0]
    text = page.get_text()
    assert "Keep this sentence visible" in text and "Alter" in text and "Change" not in text
    annots = list(page.annots())
    assert [a.type[1] for a in annots] == ["Redact"]  # still pending, still a redaction
    assert abs(annots[0].rect.x0 - 70) < 1


def test_spellcheck_rect_covers_only_the_misspelled_part(client):
    src = _one_page(((72, 72), "This is a well-knwon fact."))
    f = upload(client, src, "hy.pdf")
    data = client.post("/api/textops/spellcheck", json={"file_id": f["file_id"]}).json()["data"]
    m = {x["word"]: x for x in data["misspellings"]}["knwon"]
    page = _open(src)[0]
    want = page.search_for("knwon")[0]
    assert abs(m["rect"][0] - want.x0) < 1 and abs(m["rect"][2] - want.x1) < 1
    token = page.search_for("well-knwon")[0]
    for corr in (
        {"page": 1, "rect": m["rect"], "replacement": "known"},
        {"page": 1, "rect": m["rect"], "word": "knwon", "replacement": "known"},
        # a whole-token rect plus the word still finds the right part
        {"page": 1, "rect": list(token), "word": "knwon", "replacement": "known"},
    ):
        r = client.post("/api/textops/spellcheck/fix", json={"file_id": f["file_id"], "corrections": [corr]})
        assert r.status_code == 200, r.text
        words = [w[4] for w in _open(download(client, r.json()["outputs"][0]))[0].get_text("words")]
        assert "knwon" not in " ".join(words) and any(w.startswith("well") for w in words), words
        assert "known" in " ".join(words)


def _line_text(page: pymupdf.Page) -> str:
    return " ".join(w[4] for w in sorted(page.get_text("words"), key=lambda w: w[0]))


def test_spellcheck_fix_keeps_sentence_capitalisation(client):
    f = upload(client, _one_page(((72, 72), "Teh end. And teh rest. TEH")), "cap.pdf")
    body = {"file_id": f["file_id"], "corrections": "teh = the"}
    r = client.post("/api/textops/spellcheck/fix", json=body)
    assert r.status_code == 200 and r.json()["data"]["replacements"] == 3
    text = _line_text(_open(download(client, r.json()["outputs"][0]))[0])
    assert "The end." in text and "And the rest." in text and "THE" in text
    body["match_case"] = False
    r = client.post("/api/textops/spellcheck/fix", json=body)
    text = _line_text(_open(download(client, r.json()["outputs"][0]))[0])
    assert text.count("the") == 3


def test_replace_diagonal_text_removes_every_old_glyph(client):
    doc = pymupdf.open()
    p = doc.new_page()
    morph = (pymupdf.Point(100, 400), pymupdf.Matrix(30))
    p.insert_text((100, 400), "Diagonal watermark sample", fontsize=24, morph=morph)
    f = upload(client, doc.tobytes(), "diag.pdf")
    r = _replace(client, f["file_id"], find="watermark", replace="stampmark")
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    chars = "".join(out[0].get_text().split())
    assert sorted(chars) == sorted("Diagonalstampmarksample")  # no leftover glyph of "watermark"
    text = out[0].get_text()
    assert "Diagonal" in text and "sample" in text and "stampmark" in text


def test_replace_keeps_invisible_ocr_text_invisible(client):
    doc = pymupdf.open()
    p = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), 0)
    pix.clear_with(255)
    p.insert_image(p.rect, pixmap=pix)
    p.insert_text((72, 72), "Invisible ocr layer", fontsize=12, render_mode=3)
    f = upload(client, doc.tobytes(), "scan.pdf")
    r = _replace(client, f["file_id"], find="ocr", replace="OCR", case_sensitive=True)
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert "OCR" in out[0].get_text() and "ocr" not in out[0].get_text()
    clip = out[0].get_pixmap(clip=pymupdf.Rect(60, 50, 250, 90))
    assert min(clip.samples) > 200  # nothing visible was painted
    assert {t["type"] for t in out[0].get_texttrace()} == {3}


def test_replace_unicode_beyond_latin1_and_undrawable_text(client):
    src = _one_page(((72, 72), "price EUR here"), ((72, 100), "naive word"))
    f = upload(client, src, "u.pdf")
    r = _replace(client, f["file_id"], find="EUR", replace="€ “x”")
    assert r.status_code == 200, r.text
    assert "€ “x”" in _open(download(client, r.json()["outputs"][0]))[0].get_text()

    r = _replace(client, f["file_id"], find="naive", replace="\U0001f600 ok")
    assert r.status_code == 422 and "glyphs" in r.json()["detail"]
    r = _replace(client, f["file_id"], find="naive", replace="سلام")
    assert r.status_code == 422 and "right-to-left" in r.json()["detail"]
    out = _open(download(client, _replace(client, f["file_id"], find="naive", replace="Наивный").json()["outputs"][0]))
    assert "Наивный" in out[0].get_text()


def test_replace_reports_partially_undrawable_matches(client):
    src = _one_page(((72, 72), "alpha beta"), ((72, 100), "gamma delta"), ((72, 140), "omega"))
    f = upload(client, src, "mix.pdf")
    r = client.post(
        "/api/textops/spellcheck/fix",
        json={
            "file_id": f["file_id"],
            "corrections": [
                {"word": "alpha", "replacement": "\U0001f600"},
                {"word": "omega", "replacement": "Omega"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["replacements"] == 1
    assert data["unresolved"] == [{"page": 1, "text": "alpha", "reason": data["unresolved"][0]["reason"]}]
    assert "glyphs" in data["unresolved"][0]["reason"]
    text = _open(download(client, r.json()["outputs"][0]))[0].get_text()
    assert "alpha" in text and "Omega" in text  # the undrawable fix left the original in place


def test_replace_reports_matches_joining_unrelated_lines(client):
    doc = pymupdf.open()
    p = doc.new_page()
    # two columns on one baseline: MuPDF puts them in one block, but they are not a wrapped paragraph
    p.insert_text((72, 100), "left column alpha", fontsize=11)
    p.insert_text((400, 100), "beta right column", fontsize=11)
    f = upload(client, doc.tobytes(), "cols.pdf")
    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": "alpha beta"})
    assert r.json()["data"]["total"] == 0
    r = _replace(client, f["file_id"], find="alpha beta", replace="X")
    assert r.status_code == 422 and "paragraph" in r.json()["detail"]
    r = _replace(client, f["file_id"], find=r"alpha\s+beta|right", regex=True, replace="X")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["replacements"] == 1
    assert data["unresolved"] == [{"page": 1, "text": "alpha beta", "reason": data["unresolved"][0]["reason"]}]
    assert "paragraph" in data["unresolved"][0]["reason"]
    text = _open(download(client, r.json()["outputs"][0]))[0].get_text()
    assert "alpha" in text and "beta" in text and "right" not in text


def test_find_phrase_wrapping_in_vertical_text_split_into_blocks(client):
    doc = pymupdf.open()
    p = doc.new_page()
    words = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november"
    p.insert_textbox(pymupdf.Rect(300, 100, 340, 400), words, fontsize=11, rotate=90)
    f = upload(client, doc.tobytes(), "vert.pdf")
    # every consecutive pair of words is findable, wherever the wrap or a block split falls
    split = words.split()
    for a, b in zip(split, split[1:], strict=False):
        r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": f"{a} {b}"})
        assert r.json()["data"]["total"] == 1, (a, b)


def test_regex_anchors_match_per_line(client):
    doc = pymupdf.open()
    p = doc.new_page()
    text = "First line of text that wraps over several lines here"
    p.insert_textbox(pymupdf.Rect(72, 72, 220, 200), text, fontsize=11)
    f = upload(client, doc.tobytes(), "para.pdf")
    r = client.post("/api/textops/find", json={"file_id": f["file_id"], "find": r"^\w+", "regex": True})
    found = [m["text"] for m in r.json()["data"]["matches"]]
    assert found == ["First", "over"]  # the paragraph wraps after "wraps"


def test_long_replacement_warnings_are_truncated(client):
    f = upload(client, _rich_pdf(), "doc.pdf")
    r = _replace(client, f["file_id"], find="brown", replace="x" * 5000)
    assert r.status_code == 200
    assert r.json()["warnings"] and all(len(w) < 200 for w in r.json()["warnings"])


def test_replace_keeps_password_protection(client):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Secret alpha", fontsize=12)
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    f = upload(client, data, "enc.pdf")
    r = _replace(client, f["file_id"], find="alpha", replace="beta", password="u")
    assert r.status_code == 200, r.text
    out = _open(download(client, r.json()["outputs"][0]))
    assert out.needs_pass and out.authenticate("u") and "beta" in out[0].get_text()
    assert any("password" in w for w in r.json()["warnings"])


def test_replace_only_touches_matched_runs_on_rotated_cropped_page(client):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 72), "alpha beta gamma", fontsize=12)
    p.insert_text((72, 300), "delta beta omega", fontsize=12)
    p.set_cropbox(pymupdf.Rect(10, 20, 500, 800))
    p.set_rotation(90)
    f = upload(client, doc.tobytes(), "crop.pdf")
    # the two matches' union covers both "beta"s, which must survive
    r = _replace(client, f["file_id"], find="alpha|omega", regex=True, replace="X")
    assert r.status_code == 200 and r.json()["data"]["replacements"] == 2
    words = sorted(w[4] for w in _open(download(client, r.json()["outputs"][0]))[0].get_text("words"))
    assert words == sorted(["X", "beta", "gamma", "delta", "beta", "X"])


# ---- original fonts (app.fontmatch) ------------------------------------------------------------------


def _embedded_pdf(subset: bool = False) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_font(fontname="DroidF", fontbuffer=pymupdf.Font("cjk").buffer)
    page.insert_text((72, 100), "Embedded typeface sample", fontname="DroidF", fontsize=14)
    page.insert_text((72, 140), "Standard Helvetica line", fontsize=12)
    if subset:
        doc.subset_fonts()
    return doc.tobytes(garbage=3, deflate=True)


def _no_installed_fonts(monkeypatch, files=()):
    from app import fontmatch

    monkeypatch.setattr(fontmatch, "font_index", lambda: fontmatch.FontIndex(list(files)))
    monkeypatch.setattr(fontmatch, "fc_match", lambda *a, **k: None)
    monkeypatch.setattr(fontmatch, "bundled_fonts", lambda: [])


def test_replace_keeps_embedded_font_when_every_glyph_is_present(client, monkeypatch):
    _no_installed_fonts(monkeypatch)
    f = upload(client, _embedded_pdf())
    res = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": "sample", "replace": "example"})
    assert res.status_code == 200, res.text
    page = _open(download(client, res.json()["outputs"][0]))[0]
    assert "example" in page.get_text() and "sample" not in page.get_text()
    new = [s for s in _spans(page) if "example" in s["text"]]
    assert new and "Droid" in new[0]["font"], [s["font"] for s in _spans(page)]
    # a standard (non-embedded) font stays base-14
    res = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": "Standard", "replace": "Usual"})
    page = _open(download(client, res.json()["outputs"][0]))[0]
    assert [s["font"] for s in _spans(page) if "Usual" in s["text"]] == ["Helvetica"]


def test_replace_reuses_subset_font_for_shown_characters(client, monkeypatch):
    _no_installed_fonts(monkeypatch)
    f = upload(client, _embedded_pdf(subset=True))
    # every letter of "taped" is already shown in the subset ("Embedded typeface sample")
    res = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": "sample", "replace": "taped"})
    page = _open(download(client, res.json()["outputs"][0]))[0]
    new = [s for s in _spans(page) if "taped" in s["text"]]
    assert new and "Droid" in new[0]["font"]
    # "Quiz" is not in the subset and nothing is installed: base-14
    res = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": "sample", "replace": "Quiz"})
    page = _open(download(client, res.json()["outputs"][0]))[0]
    assert [s["font"] for s in _spans(page) if "Quiz" in s["text"]] == ["Helvetica"]


def test_replace_uses_installed_family_when_subset_lacks_glyphs(client, monkeypatch, tmp_path):
    from app import fontmatch

    path = tmp_path / "DroidSansFallback.ttf"
    path.write_bytes(pymupdf.Font("cjk").buffer)
    installed = fontmatch.FontFile(path=str(path), family="Droid Sans Fallback", bold=False, italic=False)
    _no_installed_fonts(monkeypatch, [installed])
    f = upload(client, _embedded_pdf(subset=True))
    res = client.post("/api/textops/replace", json={"file_id": f["file_id"], "find": "sample", "replace": "Quiz"})
    assert res.status_code == 200, res.text
    page = _open(download(client, res.json()["outputs"][0]))[0]
    fonts = [s["font"] for s in _spans(page) if "Quiz" in s["text"]]
    assert fonts and fonts[0] != "Helvetica" and "Droid" in fonts[0], fonts
