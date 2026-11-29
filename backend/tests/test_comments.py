"""Comments & review module: threads, states, groups, advanced comment kinds, summaries, XFDF/FDF, migration."""

from __future__ import annotations

import csv
import io
import math
import struct
import wave

import pikepdf
import pymupdf
import pytest

from .conftest import download, make_pdf, upload


def _commented_pdf(pages: int = 3) -> bytes:
    """A PDF with real text, a highlight (author Alice) and a sticky note (author Bob)."""
    doc = pymupdf.open("pdf", make_pdf(pages))
    page = doc[0]
    quads = page.search_for("quick brown fox", quads=True)
    h = page.add_highlight_annot(quads=quads)
    h.set_info(title="Alice", content="Check this phrase", subject="Highlight")
    h.update()
    n = doc[1].add_text_annot((300, 300), "Please rewrite", icon="Comment")
    n.set_info(title="Bob")
    n.update()
    data = doc.tobytes()
    doc.close()
    return data


def _wav(seconds: float = 0.1, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(int(rate * seconds))
        )
        w.writeframes(frames)
    return buf.getvalue()


def _png() -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 20), 0)
    pix.set_rect(pix.irect, (200, 30, 30))
    return pix.tobytes("png")


def _threads(client, file_id: str, **params) -> dict:
    r = client.get(f"/api/comments/{file_id}", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _post(client, path: str, body: dict, status: int = 200) -> dict:
    r = client.post(f"/api/comments/{path}", json=body)
    assert r.status_code == status, r.text
    return r.json()


def _root(data: dict, subtype: str) -> dict:
    return next(c for c in data["comments"] if c["subtype"] == subtype)


@pytest.fixture
def commented(client) -> dict:
    return upload(client, _commented_pdf(), "review.pdf")


# ---- listing ------------------------------------------------------------------------------------


def test_list_threads_and_quoted_text(client, commented):
    data = _threads(client, commented["file_id"])
    assert data["totals"]["comments"] == 2
    hl = _root(data, "Highlight")
    assert hl["author"] == "Alice" and hl["type"] == "highlight" and hl["page"] == 1
    assert hl["quoted_text"] == "quick brown fox"
    assert hl["state"] == {"review": "None", "marked": False}
    assert len(hl["rect"]) == 4
    note = _root(data, "Text")
    assert note["type"] == "note" and note["author"] == "Bob" and note["page"] == 2
    # popups are not comments
    assert all(c["subtype"] != "Popup" for c in data["comments"])
    assert data["totals"]["by_author"] == {"Alice": 1, "Bob": 1}


def test_list_filters(client, commented):
    fid = commented["file_id"]
    assert [c["author"] for c in _threads(client, fid, author="alice")["comments"]] == ["Alice"]
    assert [c["subtype"] for c in _threads(client, fid, type="note")["comments"]] == ["Text"]
    assert _threads(client, fid, page="2")["totals"]["comments"] == 1
    assert _threads(client, fid, q="rewrite")["totals"]["comments"] == 1
    assert _threads(client, fid, q="quick brown")["totals"]["comments"] == 1  # matches quoted text
    assert _threads(client, fid, since="2999-01-01")["totals"]["comments"] == 0
    assert _threads(client, fid, state="open")["totals"]["comments"] == 2
    r = client.get(f"/api/comments/{fid}", params={"since": "not a date"})
    assert r.status_code == 422


def test_list_tool_rows(client, commented):
    res = _post(client, "list", {"file_id": commented["file_id"]})
    assert res["data"]["totals"]["comments"] == 2
    assert {row["author"] for row in res["data"]["comments"]} == {"Alice", "Bob"}


# ---- reply / update / delete --------------------------------------------------------------------


def test_reply_thread(client, commented):
    hl = _root(_threads(client, commented["file_id"]), "Highlight")
    res = _post(client, "reply", {"file_id": commented["file_id"], "parent_xref": hl["xref"],
                                  "contents": "Agreed, will fix", "author": "Carol"})
    new_id = res["outputs"][0]["file_id"]
    reply_xref = res["data"]["xref"]
    data = _threads(client, new_id)
    hl2 = _root(data, "Highlight")
    assert hl2["xref"] == hl["xref"]  # xrefs survive the save
    assert len(hl2["replies"]) == 1
    rep = hl2["replies"][0]
    assert rep["xref"] == reply_xref and rep["author"] == "Carol" and rep["contents"] == "Agreed, will fix"
    assert rep["in_reply_to"] == hl["xref"] and rep["type"] == "reply"
    assert data["totals"]["comments"] == 2 and data["totals"]["replies"] == 1
    # raw PDF: /IRT + /RT /R and Acrobat's reply flags
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        obj = pdf.get_object(reply_xref, 0)
        assert obj.RT == pikepdf.Name.R and obj.IRT.objgen[0] == hl["xref"] and int(obj.F) == 28
    # reply to a reply nests
    res2 = _post(client, "reply", {"file_id": new_id, "parent_xref": reply_xref, "contents": "Thanks"})
    nested = _root(_threads(client, res2["outputs"][0]["file_id"]), "Highlight")["replies"][0]["replies"]
    assert [r["contents"] for r in nested] == ["Thanks"]


def test_reply_unknown_parent(client, commented):
    r = client.post("/api/comments/reply", json={"file_id": commented["file_id"], "parent_xref": 99999,
                                                  "contents": "x"})
    assert r.status_code == 404


def test_update_comment(client, commented):
    hl = _root(_threads(client, commented["file_id"]), "Highlight")
    res = _post(client, "update", {"file_id": commented["file_id"], "xref": hl["xref"], "contents": "New text",
                                   "author": "Dana", "subject": "Fix", "color": "#00ff00", "opacity": 0.5,
                                   "flags": {"locked": True}})
    assert set(res["data"]["changed"]) >= {"contents", "author", "subject", "color", "opacity", "flags"}
    hl2 = _root(_threads(client, res["outputs"][0]["file_id"]), "Highlight")
    assert hl2["contents"] == "New text" and hl2["author"] == "Dana" and hl2["subject"] == "Fix"
    assert hl2["color"] == "#00ff00" and hl2["opacity"] == 0.5
    assert hl2["flags"]["locked"] and hl2["flags"]["print"]
    assert hl2["modified"]


def test_update_validation(client, commented):
    hl = _root(_threads(client, commented["file_id"]), "Highlight")
    r = client.post("/api/comments/update", json={"file_id": commented["file_id"], "xref": hl["xref"]})
    assert r.status_code == 422
    r = client.post("/api/comments/update", json={"file_id": commented["file_id"], "xref": hl["xref"],
                                                   "flags": ["bogus"]})
    assert r.status_code == 422
    note = _root(_threads(client, commented["file_id"]), "Text")
    res = _post(client, "update", {"file_id": commented["file_id"], "xref": note["xref"], "rect": "100,100,120,120"})
    moved = _root(_threads(client, res["outputs"][0]["file_id"]), "Text")
    assert moved["rect"][0] == pytest.approx(100, abs=1)


def test_delete_with_and_without_replies(client, commented):
    fid = commented["file_id"]
    hl = _root(_threads(client, fid), "Highlight")
    res = _post(client, "reply", {"file_id": fid, "parent_xref": hl["xref"], "contents": "R1"})
    fid2 = res["outputs"][0]["file_id"]
    # delete keeping replies: the reply becomes a top-level comment
    res = _post(client, "delete", {"file_id": fid2, "xrefs": [hl["xref"]], "delete_replies": False})
    data = _threads(client, res["outputs"][0]["file_id"])
    assert {c["contents"] for c in data["comments"]} == {"R1", "Please rewrite"}
    # delete with replies removes the whole thread
    res = _post(client, "delete", {"file_id": fid2, "xrefs": [hl["xref"]]})
    assert res["data"]["count"] == 2
    data = _threads(client, res["outputs"][0]["file_id"])
    assert [c["subtype"] for c in data["comments"]] == ["Text"] and data["totals"]["replies"] == 0
    r = client.post("/api/comments/delete", json={"file_id": fid, "xrefs": [123456]})
    assert r.status_code == 404


# ---- states ------------------------------------------------------------------------------------


def test_review_and_marked_states(client, commented):
    fid = commented["file_id"]
    hl = _root(_threads(client, fid), "Highlight")
    res = _post(client, "state", {"file_id": fid, "xref": hl["xref"], "review": "Accepted", "author": "Eve"})
    assert res["data"]["state"]["review"] == "Accepted"
    fid2 = res["outputs"][0]["file_id"]
    res = _post(client, "resolve", {"file_id": fid2, "xref": hl["xref"], "author": "Eve"})
    fid3 = res["outputs"][0]["file_id"]
    res = _post(client, "state", {"file_id": fid3, "xref": hl["xref"], "marked": True})
    data = _threads(client, res["outputs"][0]["file_id"])
    hl2 = _root(data, "Highlight")
    assert hl2["state"] == {"review": "Completed", "marked": True}
    assert [h["state"] for h in hl2["state_history"]] == ["Accepted", "Completed", "Marked"]
    assert hl2["replies"] == []  # state annotations are not replies
    assert data["totals"]["comments"] == 2
    assert _threads(client, res["outputs"][0]["file_id"], state="completed")["totals"]["comments"] == 1
    # the raw state annotation follows the spec
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        st = pdf.get_object(hl2["state_history"][1]["xref"], 0)
        assert str(st.State) == "Completed" and str(st.StateModel) == "Review" and str(st.T) == "Eve"
        assert st.IRT.objgen[0] == hl["xref"] and int(st.F) & 2


def test_state_validation(client, commented):
    hl = _root(_threads(client, commented["file_id"]), "Highlight")
    r = client.post("/api/comments/state", json={"file_id": commented["file_id"], "xref": hl["xref"]})
    assert r.status_code == 422
    r = client.post("/api/comments/state", json={"file_id": commented["file_id"], "xref": hl["xref"],
                                                  "review": "Maybe"})
    assert r.status_code == 422


def test_read_state(client, commented):
    hl = _root(_threads(client, commented["file_id"]), "Highlight")
    res = _post(client, "read-state", {"file_id": commented["file_id"], "xref": hl["xref"], "unread": True})
    data = _threads(client, res["outputs"][0]["file_id"])
    assert _root(data, "Highlight")["unread"] is True and _root(data, "Text")["unread"] is False
    assert data["totals"]["unread"] == 1
    res = _post(client, "read-state", {"file_id": res["outputs"][0]["file_id"], "all": True, "unread": False})
    assert _threads(client, res["outputs"][0]["file_id"])["totals"]["unread"] == 0
    r = client.post("/api/comments/read-state", json={"file_id": commented["file_id"], "unread": True})
    assert r.status_code == 422


# ---- groups --------------------------------------------------------------------------------------


def test_group_and_ungroup(client):
    doc = pymupdf.open("pdf", make_pdf(1))
    a = doc[0].add_rect_annot((100, 300, 200, 400))
    b = doc[0].add_circle_annot((250, 300, 350, 400))
    xa, xb = a.xref, b.xref
    f = upload(client, doc.tobytes(), "shapes.pdf")
    doc.close()
    res = _post(client, "group", {"file_id": f["file_id"], "xrefs": [xa, xb]})
    assert res["data"] == {**res["data"], "leader": xa, "members": [xb]}
    data = _threads(client, res["outputs"][0]["file_id"])
    lead = next(c for c in data["comments"] if c["xref"] == xa)
    member = next(c for c in data["comments"] if c["xref"] == xb)
    assert lead["group_members"] == [xb] and member["group"] == xa
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        assert pdf.get_object(xb, 0).RT == pikepdf.Name.Group
    res2 = _post(client, "ungroup", {"file_id": res["outputs"][0]["file_id"], "xrefs": [xa]})
    data = _threads(client, res2["outputs"][0]["file_id"])
    assert all(c["group"] is None for c in data["comments"])
    r = client.post("/api/comments/group", json={"file_id": f["file_id"], "xrefs": [xa]})
    assert r.status_code == 422


# ---- advanced comment kinds ---------------------------------------------------------------------------


def test_add_callout(client, commented):
    res = _post(client, "add", {"file_id": commented["file_id"], "kind": "callout", "page": 1,
                                "rect": [350, 200, 520, 250], "points": [[120, 125], [300, 225]],
                                "text": "Look here", "author": "Fay", "color": "#cc0000"})
    xref = res["data"]["xref"]
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        obj = pdf.get_object(xref, 0)
        assert obj.Subtype == pikepdf.Name.FreeText and obj.IT == pikepdf.Name.FreeTextCallout
        assert len(obj.CL) in (4, 6) and obj.LE == pikepdf.Name.OpenArrow
        assert str(obj.Contents) == "Look here" and str(obj.T) == "Fay"
    item = next(c for c in _threads(client, res["outputs"][0]["file_id"])["comments"] if c["xref"] == xref)
    assert item["type"] == "callout"


def test_add_cloud_and_polygon(client, commented):
    res = _post(client, "add", {"file_id": commented["file_id"], "kind": "cloud", "page": 1,
                                "rect": "100,300,300,400", "cloud_intensity": 2})
    xref = res["data"]["xref"]
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        obj = pdf.get_object(xref, 0)
        assert obj.Subtype == pikepdf.Name.Square and obj.BE.S == pikepdf.Name.C and int(obj.BE.I) == 2
    res = _post(client, "add", {"file_id": commented["file_id"], "kind": "polygon", "page": 1, "cloudy": True,
                                "cloud_intensity": "2",
                                "points": "100,500; 200,450; 300,520; 180,600"})
    item = next(c for c in _threads(client, res["outputs"][0]["file_id"])["comments"]
                if c["xref"] == res["data"]["xref"])
    assert item["subtype"] == "Polygon" and item["type"] == "cloud" and len(item["vertices"]) == 4
    res = _post(client, "add", {"file_id": commented["file_id"], "kind": "polyline", "page": 1,
                                "points": "100,500; 200,450"})
    assert res["data"]["xref"]
    r = client.post("/api/comments/add", json={"file_id": commented["file_id"], "kind": "polygon",
                                                "points": "1,2; 3,4"})
    assert r.status_code == 422


def test_add_text_box_note_stamp(client, commented):
    fid = commented["file_id"]
    res = _post(client, "add", {"file_id": fid, "kind": "text-box", "page": 2, "rect": [72, 600, 300, 650],
                                "text": "Plain box", "fill_color": "#ffffcc"})
    item = next(c for c in _threads(client, res["outputs"][0]["file_id"])["comments"]
                if c["xref"] == res["data"]["xref"])
    assert item["type"] == "text-box" and item["contents"] == "Plain box"
    res = _post(client, "add", {"file_id": fid, "kind": "stamp", "page": 1, "stamp_name": "Approved"})
    assert res["data"]["xref"]
    img = upload(client, _png(), "logo.png", "image/png")
    res = _post(client, "add", {"file_id": fid, "kind": "stamp", "page": 1, "rect": [100, 600, 200, 650],
                                "attachment_file_id": img["file_id"]})
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        stamp = pdf.get_object(res["data"]["xref"], 0)
        assert stamp.Subtype == pikepdf.Name.Stamp and "/AP" in stamp
    res = _post(client, "add", {"file_id": fid, "kind": "stamp", "page": 1, "stamp_name": "Reviewed by QA"})
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        assert str(pdf.get_object(res["data"]["xref"], 0).Name) == "/ReviewedbyQA"
    res = _post(client, "add", {"file_id": fid, "kind": "note", "page": 3, "point": "50,50", "contents": "Hi"})
    assert res["data"]["pages"] == [3]


def test_add_insert_text_caret(client, commented):
    res = _post(client, "add", {"file_id": commented["file_id"], "kind": "insert-text", "page": 1,
                                "search_text": "lazy", "text": "very "})
    xref = res["data"]["xref"]
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        obj = pdf.get_object(xref, 0)
        assert obj.Subtype == pikepdf.Name.Caret and obj.Sy == pikepdf.Name.P and str(obj.Contents) == "very "
    item = next(c for c in _threads(client, res["outputs"][0]["file_id"])["comments"] if c["xref"] == xref)
    assert item["type"] == "insert-text" and item["subject"] == "Inserted Text"


def test_add_replace_text_grouped(client, commented):
    res = _post(client, "add", {"file_id": commented["file_id"], "kind": "replace-text", "page": 1,
                                "search_text": "brown", "text": "red", "author": "Gil"})
    caret, strike = res["data"]["xrefs"]
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        s = pdf.get_object(strike, 0)
        c = pdf.get_object(caret, 0)
        assert s.Subtype == pikepdf.Name.StrikeOut and c.Subtype == pikepdf.Name.Caret
        assert s.IRT.objgen[0] == caret and s.RT == pikepdf.Name.Group
        assert str(c.Contents) == "red"
    data = _threads(client, res["outputs"][0]["file_id"])
    lead = next(x for x in data["comments"] if x["xref"] == caret)
    member = next(x for x in data["comments"] if x["xref"] == strike)
    assert lead["type"] == "replace-text" and lead["group_members"] == [strike]
    assert member["group"] == caret and member["quoted_text"] == "brown"


def test_add_delete_text(client, commented):
    res = _post(client, "add", {"file_id": commented["file_id"], "kind": "delete-text", "page": 1,
                                "search_text": "jumps", "contents": "remove"})
    item = next(c for c in _threads(client, res["outputs"][0]["file_id"])["comments"]
                if c["xref"] == res["data"]["xref"])
    assert item["subtype"] == "StrikeOut" and item["type"] == "delete-text" and item["subject"] == "Cross-Out"
    r = client.post("/api/comments/add", json={"file_id": commented["file_id"], "kind": "delete-text",
                                                "search_text": "not in the document"})
    assert r.status_code == 422


def test_add_file_comment_embeds_bytes(client, commented):
    payload = b"invoice,total\nA-1,42\n"
    att = upload(client, payload, "data.csv", "text/csv")
    res = _post(client, "add", {"file_id": commented["file_id"], "kind": "file", "page": 2, "point": [80, 80],
                                "attachment_file_id": att["file_id"], "icon": "Paperclip", "author": "Hal"})
    xref = res["data"]["xref"]
    out = pymupdf.open("pdf", download(client, res["outputs"][0]))
    page = out[1]
    annot = page.load_annot(xref)
    assert annot.type[1] == "FileAttachment" and annot.get_file() == payload
    out.close()
    item = next(c for c in _threads(client, res["outputs"][0]["file_id"])["comments"] if c["xref"] == xref)
    assert item["type"] == "file" and item["file"]["name"] == "data.csv"
    r = client.post("/api/comments/add", json={"file_id": commented["file_id"], "kind": "file"})
    assert r.status_code == 422


def test_add_sound_comment(client, commented):
    wav = upload(client, _wav(), "memo.wav", "audio/wav")
    res = _post(client, "add", {"file_id": commented["file_id"], "kind": "sound", "page": 1, "point": [60, 60],
                                "attachment_file_id": wav["file_id"], "icon": "Mic"})
    xref = res["data"]["xref"]
    with pikepdf.open(io.BytesIO(download(client, res["outputs"][0]))) as pdf:
        obj = pdf.get_object(xref, 0)
        assert obj.Subtype == pikepdf.Name.Sound and obj.Name == pikepdf.Name.Mic
        snd = obj.Sound
        assert int(snd.R) == 8000 and int(snd.B) == 16 and snd.E == pikepdf.Name.Signed
        assert len(snd.read_bytes()) == 800 * 2
    item = next(c for c in _threads(client, res["outputs"][0]["file_id"])["comments"] if c["xref"] == xref)
    assert item["type"] == "sound" and item["sound"]["bits"] == "16"
    bad = upload(client, b"not audio at all", "x.wav", "audio/wav")
    r = client.post("/api/comments/add", json={"file_id": commented["file_id"], "kind": "sound",
                                                "attachment_file_id": bad["file_id"]})
    assert r.status_code == 422


# ---- set author / migrate ------------------------------------------------------------------------


def test_set_author(client, commented):
    res = _post(client, "set-author", {"file_id": commented["file_id"], "old_author": "Alice", "new_author": "A. L."})
    assert res["data"]["changed"] == 1
    data = _threads(client, res["outputs"][0]["file_id"])
    assert sorted(c["author"] for c in data["comments"]) == ["A. L.", "Bob"]
    res = _post(client, "set-author", {"file_id": commented["file_id"], "new_author": "Team"})
    assert {c["author"] for c in _threads(client, res["outputs"][0]["file_id"])["comments"]} == {"Team"}
    res = _post(client, "set-author", {"file_id": commented["file_id"], "old_author": "Nobody", "new_author": "X"})
    assert res["warnings"]


def test_migrate_comments(client, commented):
    hl = _root(_threads(client, commented["file_id"]), "Highlight")
    src = _post(client, "reply", {"file_id": commented["file_id"], "parent_xref": hl["xref"], "contents": "Fix it"})
    target = upload(client, make_pdf(2, "Revision two"), "rev2.pdf")
    res = _post(client, "migrate", {"source_file_id": src["outputs"][0]["file_id"],
                                    "target_file_id": target["file_id"]})
    assert res["data"]["migrated"] == 3 and res["warnings"]  # page counts differ (3 vs 2)
    data = _threads(client, res["outputs"][0]["file_id"])
    assert data["page_count"] == 2 and data["totals"]["comments"] == 2
    hl2 = _root(data, "Highlight")
    assert [r["contents"] for r in hl2["replies"]] == ["Fix it"]
    # the target's own page content is untouched
    out = pymupdf.open("pdf", download(client, res["outputs"][0]))
    assert "Revision two page 1" in out[0].get_text()
    out.close()
    r = client.post("/api/comments/migrate", json={"source_file_id": commented["file_id"]})
    assert r.status_code == 422


# ---- XFDF / FDF ------------------------------------------------------------------------------------


def _rich_doc(client) -> tuple[dict, dict]:
    """Upload a document with a thread, a state, a group and several comment kinds."""
    f = upload(client, _commented_pdf(), "rich.pdf")
    fid = f["file_id"]
    hl = _root(_threads(client, fid), "Highlight")
    fid = _post(client, "reply", {"file_id": fid, "parent_xref": hl["xref"], "contents": "Reply one",
                                  "author": "Ivy"})["outputs"][0]["file_id"]
    fid = _post(client, "state", {"file_id": fid, "xref": hl["xref"], "review": "Rejected",
                                  "author": "Ivy"})["outputs"][0]["file_id"]
    fid = _post(client, "add", {"file_id": fid, "kind": "replace-text", "page": 1, "search_text": "lazy",
                                "text": "sleepy"})["outputs"][0]["file_id"]
    fid = _post(client, "add", {"file_id": fid, "kind": "callout", "page": 1, "rect": [350, 300, 520, 350],
                                "text": "Callout text"})["outputs"][0]["file_id"]
    att = upload(client, b"hello attachment", "note.txt", "text/plain")
    fid = _post(client, "add", {"file_id": fid, "kind": "file", "page": 3, "point": [70, 70],
                                "attachment_file_id": att["file_id"]})["outputs"][0]["file_id"]
    fid = _post(client, "add", {"file_id": fid, "kind": "cloud", "page": 2,
                                "rect": [100, 400, 300, 500]})["outputs"][0]["file_id"]
    return {"file_id": fid}, _threads(client, fid)


def _shape(data: dict) -> tuple:
    def walk(c):
        return (c["subtype"], c["author"], c["contents"], c["state"]["review"], c["group"] is not None,
                tuple(sorted(walk(r) for r in c["replies"])))

    return tuple(sorted(walk(c) for c in data["comments"]))


def test_xfdf_roundtrip(client):
    f, before = _rich_doc(client)
    res = _post(client, "export", {"file_id": f["file_id"], "format": "xfdf"})
    xfdf = download(client, res["outputs"][0])
    assert b"http://ns.adobe.com/xfdf/" in xfdf and b"<highlight" in xfdf and b'replyType="reply"' in xfdf
    assert b'statemodel="Review"' in xfdf and b'replyType="group"' in xfdf and b"<fileattachment" in xfdf
    assert b'<f href="' in xfdf
    xf = res["outputs"][0]["file_id"]
    fresh = upload(client, make_pdf(3), "fresh.pdf")
    res = _post(client, "import", {"file_id": fresh["file_id"], "xfdf_file_id": xf})
    after = _threads(client, res["outputs"][0]["file_id"])
    assert after["totals"]["comments"] == before["totals"]["comments"]
    assert after["totals"]["replies"] == before["totals"]["replies"]
    assert after["totals"]["by_type"] == before["totals"]["by_type"]
    assert _shape(after) == _shape(before)
    hl = _root(after, "Highlight")
    assert hl["state"]["review"] == "Rejected" and hl["replies"][0]["contents"] == "Reply one"
    # the attached file came through
    out = pymupdf.open("pdf", download(client, res["outputs"][0]))
    page = out[2]
    fa = next(a for a in page.annots() if a.type[1] == "FileAttachment")
    assert fa.get_file() == b"hello attachment"
    out.close()


def test_import_replace_and_offset(client):
    f, before = _rich_doc(client)
    xf = _post(client, "export", {"file_id": f["file_id"]})["outputs"][0]["file_id"]
    # replace mode on the same document: same comments, not doubled
    res = _post(client, "import", {"file_id": f["file_id"], "xfdf_file_id": xf, "mode": "replace"})
    assert res["data"]["removed"] > 0
    assert _threads(client, res["outputs"][0]["file_id"])["totals"]["comments"] == before["totals"]["comments"]
    # merge mode doubles them (new names are generated for colliding NM ids)
    res = _post(client, "import", {"file_id": f["file_id"], "xfdf_file_id": xf})
    assert _threads(client, res["outputs"][0]["file_id"])["totals"]["comments"] == 2 * before["totals"]["comments"]
    # offset pushes page-3 comments off the end
    fresh = upload(client, make_pdf(3), "fresh.pdf")
    res = _post(client, "import", {"file_id": fresh["file_id"], "xfdf_file_id": xf, "offset_pages": 1})
    assert res["data"]["skipped_pages"] >= 1 and res["warnings"]


def test_fdf_roundtrip(client):
    f, before = _rich_doc(client)
    res = _post(client, "export", {"file_id": f["file_id"], "format": "fdf"})
    fdf = download(client, res["outputs"][0])
    assert fdf.startswith(b"%FDF-1.2") and b"/FDF" in fdf and b"/Page 0" in fdf
    fresh = upload(client, make_pdf(3), "fresh.pdf")
    res = _post(client, "import", {"file_id": fresh["file_id"], "xfdf_file_id": res["outputs"][0]["file_id"]})
    assert res["data"]["format"] == "fdf"
    after = _threads(client, res["outputs"][0]["file_id"])
    assert after["totals"]["comments"] == before["totals"]["comments"]
    assert after["totals"]["replies"] == before["totals"]["replies"]
    assert _root(after, "Highlight")["state"]["review"] == "Rejected"


def test_import_rejects_garbage(client, commented):
    junk = upload(client, b"just some text", "junk.txt", "text/plain")
    r = client.post("/api/comments/import", json={"file_id": commented["file_id"], "xfdf_file_id": junk["file_id"]})
    assert r.status_code == 422
    bad = upload(client, b"<?xml version='1.0'?><notxfdf/>", "bad.xfdf", "application/xml")
    r = client.post("/api/comments/import", json={"file_id": commented["file_id"], "xfdf_file_id": bad["file_id"]})
    assert r.status_code == 422
    # entity expansion / external entities are not resolved
    evil = upload(client, b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
                          b'<xfdf xmlns="http://ns.adobe.com/xfdf/"><annots><text page="0" rect="1,1,20,20">'
                          b"<contents>&e;</contents></text></annots></xfdf>", "evil.xfdf", "application/xml")
    res = _post(client, "import", {"file_id": commented["file_id"], "xfdf_file_id": evil["file_id"]})
    data = _threads(client, res["outputs"][0]["file_id"])
    assert all("root:" not in c["contents"] for c in data["comments"])


def test_export_author_filter(client):
    f, _before = _rich_doc(client)
    res = _post(client, "export", {"file_id": f["file_id"], "author": "Alice"})
    assert res["data"]["comments"] == 1 and res["data"]["replies_and_states"] == 2  # reply + state


# ---- summary -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("layout", ["document-and-comments-with-connectors", "side-by-side",
                                    "pages-with-sequence-numbers", "comments-only"])
def test_summary_layouts(client, layout):
    f, _before = _rich_doc(client)
    res = _post(client, "summary", {"file_id": f["file_id"], "layout": layout, "paper": "Letter"})
    pdf = pymupdf.open("pdf", download(client, res["outputs"][0]))
    text = " ".join(p.get_text() for p in pdf)
    assert "Check this phrase" in text and "Reply one" in text and "Please rewrite" in text
    assert "Summary of Comments" in text
    if layout != "comments-only":
        assert pdf.page_count >= 3 + 1
    pdf.close()


def test_summary_options_and_tables(client):
    f, before = _rich_doc(client)
    res = _post(client, "summary", {"file_id": f["file_id"], "layout": "comments-only", "sort": "author",
                                    "include_replies": False, "include_author": False, "font_size": 8})
    text = " ".join(p.get_text() for p in pymupdf.open("pdf", download(client, res["outputs"][0])))
    assert "Reply one" not in text and "Check this phrase" in text
    res = _post(client, "summary", {"file_id": f["file_id"], "format": "csv"})
    rows = list(csv.DictReader(io.StringIO(download(client, res["outputs"][0]).decode("utf-8-sig"))))
    assert len(rows) == before["totals"]["comments"] + before["totals"]["replies"]
    assert any(r["Contents"] == "Reply one" and r["Reply to"] for r in rows)
    res = _post(client, "summary", {"file_id": f["file_id"], "format": "xlsx"})
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(download(client, res["outputs"][0])))
    assert wb.active.max_row == len(rows) + 1
    r = client.post("/api/comments/summary", json={"file_id": f["file_id"], "layout": "poster"})
    assert r.status_code == 422


def test_summary_without_comments(client):
    f = upload(client, make_pdf(2), "clean.pdf")
    res = _post(client, "summary", {"file_id": f["file_id"], "layout": "document-and-comments-with-connectors"})
    assert res["outputs"][0]["page_count"] == 3
    res = _post(client, "summary", {"file_id": f["file_id"], "layout": "side-by-side", "include_empty_pages": False})
    assert res["outputs"][0]["page_count"] == 1


def test_unknown_file(client):
    r = client.get("/api/comments/" + "0" * 32)
    assert r.status_code == 404


# ---- robustness (review fixes) -----------------------------------------------------------------------


def test_import_skips_degenerate_rects(client, commented):
    xfdf = (b'<?xml version="1.0"?><xfdf xmlns="http://ns.adobe.com/xfdf/"><annots>'
            b'<square page="0" rect="10,10,10,10"/><circle page="0" rect="10,10,10,50"/>'
            b'<freetext page="0" rect="10,10,10,10"><contents>x</contents></freetext>'
            b'<stamp page="0" rect="10,10,10,10" icon="Approved"/>'
            b'<square page="0" rect="1e308,0,1e308,5"/>'
            b'<text page="0" rect="100,100,120,120"><contents>Survivor</contents></text>'
            b"</annots></xfdf>")
    xf = upload(client, xfdf, "degenerate.xfdf", "application/xml")
    fresh = upload(client, make_pdf(1), "fresh.pdf")
    res = _post(client, "import", {"file_id": fresh["file_id"], "xfdf_file_id": xf["file_id"]})
    assert len(res["warnings"]) >= 5
    data = _threads(client, res["outputs"][0]["file_id"])
    assert [c["contents"] for c in data["comments"]] == ["Survivor"]


def test_summary_text_extracts_cleanly_with_unicode(client):
    fid = upload(client, make_pdf(1), "u.pdf")["file_id"]
    fid = _post(client, "add", {"file_id": fid, "kind": "note", "point": [100, 100], "author": "Zoë",
                                "contents": "Callout text “quoted” – well-known 日本語"})[
        "outputs"][0]["file_id"]
    root = _threads(client, fid)["comments"][0]["xref"]
    fid = _post(client, "reply", {"file_id": fid, "parent_xref": root, "contents": "Привет мир"})[
        "outputs"][0]["file_id"]
    res = _post(client, "summary", {"file_id": fid, "layout": "comments-only"})
    text = "".join(p.get_text() for p in pymupdf.open("pdf", download(client, res["outputs"][0])))
    assert "\xa0" not in text and "\xad" not in text
    assert "Callout text “quoted”" in text and "well-known" in text and "日本語" in text
    assert "Привет мир" in text
    assert "Reply from Reply" not in text and "Summary of Comments" in text


def test_text_edit_page_out_of_range(client, commented):
    for kind in ("replace-text", "insert-text", "delete-text"):
        r = client.post("/api/comments/add", json={"file_id": commented["file_id"], "kind": kind,
                                                    "search_text": "fox", "text": "x", "page": 99})
        assert r.status_code == 422, r.text


def test_huge_coordinates_rejected(client, commented):
    for body in ({"kind": "cloud", "rect": [0, 0, 1e12, 1e12]}, {"kind": "note", "point": [1e300, 1e300]},
                 {"kind": "polygon", "points": "0,0 1e9,0 0,1e9"}):
        r = client.post("/api/comments/add", json={"file_id": commented["file_id"], **body})
        assert r.status_code == 422, r.text
    r = client.post("/api/comments/update", json={"file_id": commented["file_id"], "xref": 1, "rect": [0, 0, 1e9, 5]})
    assert r.status_code == 422


def test_callout_stays_on_small_pages(client):
    doc = pymupdf.open()
    doc.new_page(width=300, height=1200)
    doc.new_page(width=100, height=100)
    fid = upload(client, doc.tobytes(), "small.pdf")["file_id"]
    fid = _post(client, "add", {"file_id": fid, "kind": "callout", "page": 1, "rect": [50, 50, 200, 100],
                                "text": "Left"})["outputs"][0]["file_id"]
    fid = _post(client, "add", {"file_id": fid, "kind": "callout", "page": 2, "text": "Tiny"})["outputs"][0]["file_id"]
    out = pymupdf.open("pdf", download(client, {"download_url": f"/api/files/{fid}/download"}))
    for page in out:
        a = next(page.annots())
        cl = [float(v) for v in out.xref_get_key(a.xref, "CL")[1].strip("[]").split()]
        assert all(v >= 0 for v in cl), cl
        assert page.rect.contains(a.rect) or page.rect.intersect(a.rect).get_area() >= 0.9 * a.rect.get_area()


def test_invalid_since_rejected(client, commented):
    r = client.get(f"/api/comments/{commented['file_id']}", params={"since": "2026-13-45"})
    assert r.status_code == 422
    assert client.get(f"/api/comments/{commented['file_id']}", params={"since": "2020-01-31"}).status_code == 200


def test_xfdf_roundtrip_keeps_box_rects(client):
    fid = upload(client, make_pdf(1), "boxes.pdf")["file_id"]
    fid = _post(client, "add", {"file_id": fid, "kind": "text-box", "rect": [50, 150, 200, 200],
                                "text": "box"})["outputs"][0]["file_id"]
    fid = _post(client, "add", {"file_id": fid, "kind": "stamp", "stamp_name": "Reviewed by QA",
                                "rect": [100, 300, 250, 340]})["outputs"][0]["file_id"]
    before = {c["type"]: c["rect"] for c in _threads(client, fid)["comments"]}
    assert before["stamp"] == pytest.approx([100, 300, 250, 340], abs=0.01)
    cur = fid
    for _ in range(2):  # repeated cycles must not drift
        xf = _post(client, "export", {"file_id": cur, "format": "xfdf"})["outputs"][0]["file_id"]
        fresh = upload(client, make_pdf(1), "fresh.pdf")
        cur = _post(client, "import", {"file_id": fresh["file_id"], "xfdf_file_id": xf})["outputs"][0]["file_id"]
        after = {c["type"]: c["rect"] for c in _threads(client, cur)["comments"]}
        for k, r in before.items():
            assert after[k] == pytest.approx(r, abs=0.05), (k, after[k], r)


# ---- right-to-left comments in the summary ------------------------------------------------------

_ARABIC = "مرحبا هذا تعليق بالعربية"
_HEBREW = "שלום זו הערה בעברית"


def _rtl_doc() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Body text", fontsize=12)
    a = page.add_text_annot((100, 200), _ARABIC)
    a.set_info(title="Reviewer")
    a.update()
    h = page.add_text_annot((100, 300), _HEBREW)
    h.set_info(title="Reviewer")
    h.update()
    data = doc.tobytes()
    doc.close()
    return data


def _line_of(pdf: pymupdf.Document, needle: str):
    """(text, chars) of the first text line whose NFKC text contains ``needle``."""
    import unicodedata

    for page in pdf:
        for b in page.get_text("rawdict")["blocks"]:
            for ln in b.get("lines", []):
                chars = [c for sp in ln["spans"] for c in sp["chars"]]
                text = unicodedata.normalize("NFKC", "".join(c["c"] for c in chars)).replace("\xa0", " ")
                if needle in text:
                    return text, chars, page
    raise AssertionError(f"{needle!r} not found")


@pytest.mark.parametrize("layout", ["comments-only", "side-by-side"])
def test_summary_rtl_paragraphs(client, layout):
    from app.tools.comments import has_rtl

    assert has_rtl(_ARABIC) and has_rtl(_HEBREW) and not has_rtl("Plain English")
    f = upload(client, _rtl_doc(), "rtl.pdf")
    res = _post(client, "summary", {"file_id": f["file_id"], "layout": layout})
    pdf = pymupdf.open("pdf", download(client, res["outputs"][0]))
    # Hebrew: extracted in logical order, glyphs run right to left and the paragraph is right-aligned.
    text, chars, page = _line_of(pdf, "שלום")
    assert _HEBREW in text
    assert chars[0]["origin"][0] > chars[-1]["origin"][0]
    # Arabic: logical order (words without lam ligatures extract identically with every font).
    text, chars, page = _line_of(pdf, "مرحبا")
    assert text.index("مرحبا") < text.index("هذا") < text.index("تعليق")
    first, last = chars[0], chars[-1]
    assert first["origin"][0] > last["origin"][0]
    # right-aligned: the line ends (on the right) near the right edge of its column, far from the left
    right_edge = max(c["bbox"][2] for c in chars)
    left_edge = min(c["bbox"][0] for c in chars)
    col_right = page.rect.width - 36
    col_left = page.rect.width * (0.58 if layout != "comments-only" else 0)
    assert col_right - right_edge < 12 and left_edge - col_left > 50
    pdf.close()
