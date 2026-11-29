from __future__ import annotations

import io

import pikepdf
import pymupdf
from pikepdf import Array, Dictionary, Name, NameTree, String

from app.tools.scripting import SNIPPETS, analyze_js, lint_js

from .conftest import download, make_pdf, upload

LAUNCH_JS = 'app.launchURL("http://example.com/collect", true);'
KEYSTROKE_JS = "if (!event.willCommit) event.change = event.change.toUpperCase();"
PAGE_JS = 'console.println("page opened");'


def _form_pdf() -> bytes:
    """Two pages with text fields 'name' and 'total' and a check box (built with PyMuPDF)."""
    doc = pymupdf.open(stream=make_pdf(2), filetype="pdf")
    page = doc[0]
    for name, rect in (("name", (72, 200, 300, 222)), ("total", (72, 240, 300, 262))):
        w = pymupdf.Widget()
        w.field_name = name
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(*rect)
        page.add_widget(w)
    cb = pymupdf.Widget()
    cb.field_name = "agree"
    cb.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    cb.rect = pymupdf.Rect(72, 280, 90, 298)
    page.add_widget(cb)
    data = doc.tobytes()
    doc.close()
    return data


def _js(pdf: pikepdf.Pdf, code: str) -> pikepdf.Object:
    return pdf.make_indirect(Dictionary(S=Name.JavaScript, JS=String(code)))


def _scripted_pdf() -> bytes:
    """Document JS (launchURL) + page 1 open action + keystroke script on field 'name'."""
    pdf = pikepdf.open(io.BytesIO(_form_pdf()))
    nt = NameTree.new(pdf)
    nt["init"] = _js(pdf, LAUNCH_JS)
    pdf.Root.Names = Dictionary(JavaScript=nt.obj)
    pdf.pages[0].obj.AA = Dictionary(O=_js(pdf, PAGE_JS))
    for f in pdf.Root.AcroForm.Fields:
        if str(f.T) == "name":
            f.AA = Dictionary(K=_js(pdf, KEYSTROKE_JS))
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _hostile_pdf() -> bytes:
    """Open action GoTo chained to JS, catalog will-close JS, a Launch link and a JS link."""
    pdf = pikepdf.open(io.BytesIO(_scripted_pdf()))
    p1, p2 = pdf.pages[0].obj, pdf.pages[1].obj
    goto = Dictionary(S=Name.GoTo, D=Array([p2, Name.Fit]), Next=_js(pdf, 'app.alert("hi");'))
    pdf.Root.OpenAction = pdf.make_indirect(goto)
    pdf.Root.AA = Dictionary(WC=_js(pdf, "this.saveAs('/c/evil.pdf');"))
    launch = Dictionary(
        Type=Name.Annot,
        Subtype=Name.Link,
        Rect=Array([72, 600, 200, 620]),
        A=Dictionary(S=Name.Launch, F=String("cmd.exe"), Win=Dictionary(F=String("cmd.exe"), P=String("/c calc"))),
    )
    jslink = Dictionary(
        Type=Name.Annot,
        Subtype=Name.Link,
        Rect=Array([72, 640, 200, 660]),
        A=_js(pdf, "var s = unescape('%u9090%u9090%u9090%u9090%u9090%u9090%u9090%u9090%u9090');"),
    )
    weblink = Dictionary(
        Type=Name.Annot,
        Subtype=Name.Link,
        Rect=Array([72, 680, 200, 700]),
        A=Dictionary(S=Name.URI, URI=String("https://folio.example/")),
    )
    annots = p2.get("/Annots") or Array()
    for a in (launch, jslink, weblink):
        annots.append(pdf.make_indirect(a))
    p2.Annots = annots
    p1.AA.C = _js(pdf, "1;")
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _inv(client, file_id: str) -> dict:
    r = client.get(f"/api/scripting/{file_id}")
    assert r.status_code == 200, r.text
    return r.json()


def _pike(client, out: dict) -> pikepdf.Pdf:
    return pikepdf.open(io.BytesIO(download(client, out)))


# ---- inventory ---------------------------------------------------------------------------------


def test_inventory_lists_scripts_and_flags_launch_url(client):
    f = upload(client, _scripted_pdf(), "scripted.pdf")
    inv = _inv(client, f["file_id"])
    assert inv["page_count"] == 2
    assert [(s["name"], s["code"]) for s in inv["document_scripts"]] == [("init", LAUNCH_JS)]
    assert inv["document_scripts"][0]["syntax"] == "ok"
    assert [(a["page"], a["event"], a["code"]) for a in inv["page_actions"]] == [(1, "open", PAGE_JS)]
    fa = inv["field_actions"]
    assert [(a["field"], a["event"], a["trigger"], a["code"]) for a in fa] == [("name", "keystroke", "K", KEYSTROKE_JS)]
    assert inv["javascript_count"] == 3
    assert inv["risk_level"] == "high"
    launch = [r for r in inv["risks"] if r["check"] == "launch-url"]
    assert launch and launch[0]["severity"] == "high" and launch[0]["status"] == "fail"
    assert "init" in launch[0]["location"]


def test_inventory_clean_pdf_is_low_risk_and_errors(client):
    f = upload(client, make_pdf(1), "clean.pdf")
    inv = _inv(client, f["file_id"])
    assert inv["risk_level"] == "low" and inv["javascript_count"] == 0 and inv["open_action"] is None
    assert inv["document_scripts"] == [] and inv["risks"] == []

    txt = upload(client, b"not a pdf", "a.txt", "text/plain")
    assert client.get(f"/api/scripting/{txt['file_id']}").status_code == 400
    assert client.get("/api/scripting/" + "0" * 32).status_code == 404

    doc = pymupdf.open(stream=make_pdf(1), filetype="pdf")
    enc = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    e = upload(client, enc, "locked.pdf")
    assert client.get(f"/api/scripting/{e['file_id']}").status_code == 401
    assert client.get(f"/api/scripting/{e['file_id']}", params={"password": "pw"}).status_code == 200


def test_inventory_open_action_chain_doc_events_and_annotations(client):
    f = upload(client, _hostile_pdf(), "hostile.pdf")
    inv = _inv(client, f["file_id"])
    oa = inv["open_action"]
    assert oa["type"] == "GoTo" and oa["page"] == 2
    assert [c["type"] for c in oa["chain"]] == ["GoTo", "JavaScript"]
    assert [(a["event"], a["type"]) for a in inv["document_actions"]] == [("will-close", "JavaScript")]
    assert {(a["page"], a["event"]) for a in inv["page_actions"]} == {(1, "open"), (1, "close")}
    types = sorted(a["type"] for a in inv["annotation_actions"])
    assert types == ["JavaScript", "Launch", "URI"]
    checks = {r["check"]: r["severity"] for r in inv["risks"]}
    assert checks["launch-action"] == "high"
    assert checks["shellcode"] == "high"
    assert checks["unescape"] == "medium"
    assert checks["save-as"] == "medium"
    assert checks["web-links"] == "low"
    launch = next(a for a in inv["annotation_actions"] if a["type"] == "Launch")
    assert "cmd.exe" in launch["target"] and "/c calc" in launch["target"]


# ---- document scripts --------------------------------------------------------------------------


def test_add_replace_and_remove_document_scripts(client):
    f = upload(client, make_pdf(1), "doc.pdf")
    r = client.post(
        "/api/scripting/document",
        json={
            "file_id": f["file_id"],
            "scripts": {"helpers": "function add(a, b) { return a + b; }", "init": "var x = 1;"},
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert sorted(res["data"]["added"]) == ["helpers", "init"] and res["data"]["replaced"] == []
    out = res["outputs"][0]
    assert out["name"] == "doc-scripts.pdf" and out["page_count"] == 1
    inv = _inv(client, out["file_id"])
    assert {s["name"]: s["code"] for s in inv["document_scripts"]} == {
        "helpers": "function add(a, b) { return a + b; }",
        "init": "var x = 1;",
    }

    # Replace one, with a syntax error reported as a warning; a long script is stored as a stream.
    long_code = "var data = [" + ",".join(str(i) for i in range(2000)) + "];"
    r = client.post(
        "/api/scripting/document",
        json={"file_id": out["file_id"], "scripts": {"init": "if (x {", "big": long_code}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["replaced"] == ["init"] and r.json()["data"]["added"] == ["big"]
    assert any("Script 'init'" in w for w in r.json()["warnings"])
    out2 = r.json()["outputs"][0]
    with _pike(client, out2) as pdf:
        tree = NameTree(pdf.Root.Names.JavaScript)
        assert isinstance(tree["big"].JS, pikepdf.Stream)
    inv = _inv(client, out2["file_id"])
    scripts = {s["name"]: s for s in inv["document_scripts"]}
    assert scripts["big"]["code"] == long_code
    assert scripts["init"]["syntax"].startswith("line 1")

    r = client.post("/api/scripting/document/remove", json={"file_id": out2["file_id"], "names": ["init", "nope"]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["removed"] == ["init"] and "nope" in r.json()["warnings"][0]
    inv = _inv(client, r.json()["outputs"][0]["file_id"])
    assert sorted(s["name"] for s in inv["document_scripts"]) == ["big", "helpers"]

    assert (
        client.post("/api/scripting/document/remove", json={"file_id": f["file_id"], "names": ["x"]}).status_code == 404
    )
    bad = client.post("/api/scripting/document", json={"file_id": f["file_id"], "scripts": {"a": "  "}})
    assert bad.status_code == 400
    assert client.post("/api/scripting/document", json={"file_id": f["file_id"], "scripts": {}}).status_code == 422


def test_removing_last_script_drops_name_tree(client):
    f = upload(client, _scripted_pdf(), "s.pdf")
    r = client.post("/api/scripting/document/remove", json={"file_id": f["file_id"], "names": ["init"]})
    assert r.status_code == 200
    with _pike(client, r.json()["outputs"][0]) as pdf:
        assert "/JavaScript" not in pdf.Root.Names


# ---- open action -------------------------------------------------------------------------------


def test_open_action_js_goto_and_remove(client):
    f = upload(client, make_pdf(3), "o.pdf")
    fid = f["file_id"]
    r = client.post("/api/scripting/open-action", json={"file_id": fid, "page": 2, "zoom": 150})
    assert r.status_code == 200, r.text
    with _pike(client, r.json()["outputs"][0]) as pdf:
        dest = pdf.Root.OpenAction
        assert isinstance(dest, Array) and dest[0].objgen == pdf.pages[1].obj.objgen
        assert dest[1] == Name.XYZ and float(dest[4]) == 1.5
    inv = _inv(client, r.json()["outputs"][0]["file_id"])
    assert inv["open_action"]["page"] == 2 and "150%" in inv["open_action"]["target"]

    r = client.post("/api/scripting/open-action", json={"file_id": fid, "page": 3, "zoom": "fit-width"})
    with _pike(client, r.json()["outputs"][0]) as pdf:
        assert pdf.Root.OpenAction[1] == Name.FitH

    r = client.post("/api/scripting/open-action", json={"file_id": fid, "js": 'app.alert("Welcome");'})
    assert r.status_code == 200
    out = r.json()["outputs"][0]
    inv = _inv(client, out["file_id"])
    assert inv["open_action"]["type"] == "JavaScript" and inv["open_action"]["code"] == 'app.alert("Welcome");'

    r = client.post("/api/scripting/open-action", json={"file_id": fid, "js": "this.zoom = 100;", "page": 1})
    assert r.json()["data"]["open_action"]["type"] == "GoTo+JavaScript"
    inv = _inv(client, r.json()["outputs"][0]["file_id"])
    assert [c["type"] for c in inv["open_action"]["chain"]] == ["GoTo", "JavaScript"]

    r = client.post("/api/scripting/open-action/remove", json={"file_id": out["file_id"]})
    assert r.status_code == 200 and r.json()["data"]["removed"]["open_action"] == "JavaScript"
    assert _inv(client, r.json()["outputs"][0]["file_id"])["open_action"] is None

    assert client.post("/api/scripting/open-action/remove", json={"file_id": fid}).status_code == 404
    assert client.post("/api/scripting/open-action", json={"file_id": fid}).status_code == 400
    assert client.post("/api/scripting/open-action", json={"file_id": fid, "page": 9}).status_code == 400
    assert (
        client.post("/api/scripting/open-action", json={"file_id": fid, "page": 1, "zoom": "huge"}).status_code == 400
    )


# ---- page actions ------------------------------------------------------------------------------


def test_page_actions_add_append_and_remove(client):
    f = upload(client, make_pdf(3), "p.pdf")
    r = client.post(
        "/api/scripting/page-actions", json={"file_id": f["file_id"], "page": 2, "event": "close", "js": "var a = 1;"}
    )
    assert r.status_code == 200, r.text
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/page-actions",
        json={"file_id": out["file_id"], "page": 2, "event": "close", "js": "var b = 2;", "mode": "append"},
    )
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/page-actions", json={"file_id": out["file_id"], "page": 3, "event": "open", "js": "1;"}
    )
    out = r.json()["outputs"][0]
    inv = _inv(client, out["file_id"])
    rows = [(a["page"], a["event"], a["code"]) for a in inv["page_actions"]]
    assert rows == [(2, "close", "var a = 1;"), (2, "close", "var b = 2;"), (3, "open", "1;")]

    r = client.post(
        "/api/scripting/page-actions/remove", json={"file_id": out["file_id"], "pages": "2", "event": "close"}
    )
    assert r.status_code == 200 and r.json()["data"]["removed"]["page_actions"] == 2
    inv = _inv(client, r.json()["outputs"][0]["file_id"])
    assert [(a["page"], a["event"]) for a in inv["page_actions"]] == [(3, "open")]

    assert client.post("/api/scripting/page-actions/remove", json={"file_id": f["file_id"]}).status_code == 404
    assert (
        client.post("/api/scripting/page-actions", json={"file_id": f["file_id"], "page": 7, "js": "1;"}).status_code
        == 400
    )
    bad_event = client.post(
        "/api/scripting/page-actions", json={"file_id": f["file_id"], "page": 1, "event": "x", "js": "1;"}
    )
    assert bad_event.status_code == 422


# ---- field actions -----------------------------------------------------------------------------


def test_field_actions_events_calculation_order_and_remove(client):
    f = upload(client, _form_pdf(), "form.pdf")
    fid = f["file_id"]
    r = client.post(
        "/api/scripting/field-actions",
        json={"file_id": fid, "field": "name", "event": "validate", "js": "event.rc = true;"},
    )
    assert r.status_code == 200, r.text
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/field-actions",
        json={
            "file_id": out["file_id"],
            "field": "total",
            "event": "C",
            "js": 'event.value = this.getField("name").value;',
        },
    )
    assert r.json()["data"]["event"] == "calculate"
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/field-actions",
        json={"file_id": out["file_id"], "field": "agree", "event": "mouse-up", "js": "this.pageNum = 1;"},
    )
    assert r.json()["data"]["widgets"] == 1
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/field-actions", json={"file_id": out["file_id"], "field": "agree", "event": "Fo", "js": "1;"}
    )
    out = r.json()["outputs"][0]

    with _pike(client, out) as pdf:
        fields = {str(x.T): x for x in pdf.Root.AcroForm.Fields}
        agree = fields["agree"]
        widget = agree.Kids[0] if "/Kids" in agree else agree
        assert widget.A.S == Name.JavaScript and "/Fo" in widget.AA
        assert [x.objgen for x in pdf.Root.AcroForm.CO] == [fields["total"].objgen]
    inv = _inv(client, out["file_id"])
    rows = {(a["field"], a["event"]) for a in inv["field_actions"]}
    assert rows == {("name", "validate"), ("total", "calculate"), ("agree", "mouse-up"), ("agree", "focus")}
    calc = next(a for a in inv["field_actions"] if a["event"] == "calculate")
    assert calc["calc_order"] == 1 and calc["page"] == 1

    r = client.post("/api/scripting/field-actions/remove", json={"file_id": out["file_id"], "field": "total"})
    assert r.status_code == 200 and r.json()["data"]["removed"]["field_actions"] == 1
    with _pike(client, r.json()["outputs"][0]) as pdf:
        assert "/CO" not in pdf.Root.AcroForm
    r = client.post("/api/scripting/field-actions/remove", json={"file_id": out["file_id"], "event": "mouse-up"})
    inv = _inv(client, r.json()["outputs"][0]["file_id"])
    assert ("agree", "mouse-up") not in {(a["field"], a["event"]) for a in inv["field_actions"]}
    r = client.post("/api/scripting/field-actions/remove", json={"file_id": out["file_id"]})
    assert r.json()["data"]["removed"]["field_actions"] == 4

    missing = client.post("/api/scripting/field-actions", json={"file_id": fid, "field": "nope", "js": "1;"})
    assert missing.status_code == 404 and "name" in missing.json()["detail"]
    bad = client.post(
        "/api/scripting/field-actions", json={"file_id": fid, "field": "name", "event": "hover", "js": "1;"}
    )
    assert bad.status_code == 400
    no_form = upload(client, make_pdf(1), "plain.pdf")
    r = client.post("/api/scripting/field-actions", json={"file_id": no_form["file_id"], "field": "x", "js": "1;"})
    assert r.status_code == 404 and "no form fields" in r.json()["detail"]
    assert client.post("/api/scripting/field-actions/remove", json={"file_id": fid}).status_code == 404


# ---- remove all --------------------------------------------------------------------------------


def test_remove_all_leaves_no_javascript(client):
    f = upload(client, _scripted_pdf(), "s.pdf")
    r = client.post("/api/scripting/remove-all", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["removed"]["document_scripts"] == 1
    assert data["removed"]["page_actions"] == 1
    assert data["removed"]["field_actions"] == 1
    assert data["remaining_javascript"] == 0 and data["risk_level_after"] == "low"
    out = r.json()["outputs"][0]
    assert out["name"] == "s-no-js.pdf"
    inv = _inv(client, out["file_id"])
    assert inv["javascript_count"] == 0
    assert inv["document_scripts"] == [] and inv["page_actions"] == [] and inv["field_actions"] == []
    # Everything else is preserved: pages, text and the form fields.
    doc = pymupdf.open(stream=download(client, out), filetype="pdf")
    assert doc.page_count == 2 and "Hello Folio page 1" in doc[0].get_text()
    assert sorted(w.field_name for w in doc[0].widgets()) == ["agree", "name", "total"]


def test_remove_all_keeps_navigation_and_optionally_strips_launch(client):
    f = upload(client, _hostile_pdf(), "h.pdf")
    r = client.post("/api/scripting/remove-all", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["removed"]["open_action"] == 1 and data["removed"]["document_actions"] == 1
    assert data["removed"]["annotation_actions"] == 1 and data["removed"]["launch_actions"] == 0
    assert data["remaining_javascript"] == 0
    inv = _inv(client, r.json()["outputs"][0]["file_id"])
    assert (
        inv["open_action"]["type"] == "GoTo" and inv["open_action"]["page"] == 2 and "chain" not in inv["open_action"]
    )
    assert sorted(a["type"] for a in inv["annotation_actions"]) == ["Launch", "URI"]
    assert inv["risk_level"] == "high"  # the Launch link is still there

    r = client.post("/api/scripting/remove-all", json={"file_id": f["file_id"], "strip_launch": True})
    data = r.json()["data"]
    assert data["removed"]["launch_actions"] == 1
    inv = _inv(client, r.json()["outputs"][0]["file_id"])
    assert [a["type"] for a in inv["annotation_actions"]] == ["URI"]
    assert inv["risk_level"] == "low" and inv["document_actions"] == []

    assert client.post("/api/scripting/remove-all", json={}).status_code == 422


# ---- lint, analysis and snippets ---------------------------------------------------------------


def test_lint_flags_unbalanced_braces(client):
    r = client.post("/api/scripting/lint", json={"code": "function f() {\n  if (x) {\n    return 1;\n}\n"})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["valid"] is False and d["error_count"] >= 1
    assert any("Unclosed '{'" in p["message"] and p["status"] == "fail" for p in d["problems"])

    d = client.post("/api/scripting/lint", json={"code": "var a = (1 + 2];"}).json()["data"]
    assert not d["valid"] and any("Mismatched ']'" in p["message"] for p in d["problems"])
    d = client.post("/api/scripting/lint", json={"code": "var s = 'abc;\nvar t = 1;"}).json()["data"]
    assert any("Unterminated string" in p["message"] for p in d["problems"])
    d = client.post("/api/scripting/lint", json={"code": "/* never closed"}).json()["data"]
    assert not d["valid"]


def test_lint_valid_code_unknown_globals_and_fields(client):
    code = (
        "var total = 0, count;\n"
        "function sum(a, b) { return a + b; }\n"
        "var re = /a\\/b[/]c/g;\n"
        "var o = {key: 'v', 'x': 2};\n"
        "for (var k in o) { total = sum(total, o[k]); }\n"
        'var f = this.getField("name");\n'
        'var g = getField("missing");\n'
        "event.value = Math.round(total) / 2;\n"
        "app.alert(util.printd('yyyy', new Date()) + mystery);\n"
    )
    d = lint_js(code)
    assert d["valid"] is True, d["problems"]
    unknown = [p["message"] for p in d["problems"] if p["severity"] == "warning"]
    assert len(unknown) == 1 and "'mystery'" in unknown[0]
    assert lint_js(code, known_globals=["mystery"])["warning_count"] == 0
    assert lint_js("var t = `a ${ {x: 1}.x } b`;")["valid"] is True

    f = upload(client, _form_pdf(), "form.pdf")
    r = client.post("/api/scripting/lint", json={"code": code, "file_id": f["file_id"]})
    msgs = [p["message"] for p in r.json()["data"]["problems"]]
    assert any("getField('missing')" in m for m in msgs)
    assert not any("getField('name')" in m for m in msgs)

    d = client.post("/api/scripting/lint", json={"code": LAUNCH_JS}).json()["data"]
    assert d["valid"] and d["risk_level"] == "high"


def test_analyze_js_obfuscation_patterns():
    checks = {f["check"] for f in analyze_js("var s = String.fromCharCode(" + ",".join(["97"] * 12) + "); eval(s);")}
    assert {"obfuscation-charcode", "eval"} <= checks
    checks = {f["check"] for f in analyze_js("var p = '" + "A" * 1500 + "';")}
    assert "obfuscation-long-string" in checks
    checks = {f["check"] for f in analyze_js("this.exportDataObject({cName: 'a.exe', nLaunch: 2});")}
    assert "export-data-object" in checks
    checks = {f["check"] for f in analyze_js("util.readFileIntoStream('/etc/passwd'); this.mailDoc(true);")}
    assert {"util-file-access", "mail"} <= checks
    assert analyze_js("event.value = 1 + 2;") == []


def test_snippets_are_valid_and_safe(client):
    r = client.get("/api/scripting/snippets")
    assert r.status_code == 200
    snips = r.json()["snippets"]
    ids = {s["id"] for s in snips}
    assert {
        "sum-fields",
        "validate-email",
        "todays-date",
        "show-hide-field",
        "print-dialog",
        "go-to-page",
        "set-required",
    } <= ids
    for s in SNIPPETS:
        res = lint_js(s["code"])
        assert res["valid"], (s["id"], res["problems"])
        assert res["warning_count"] == 0, (s["id"], res["problems"])
        assert res["risk_level"] == "low", s["id"]


# ---- generic form entry point ------------------------------------------------------------------


def test_run_endpoint_actions(client):
    f = upload(client, _scripted_pdf(), "run.pdf")
    fid = f["file_id"]
    r = client.post("/api/scripting/run", json={"file_id": fid, "action": "list"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["risk_level"] == "high" and r.json()["warnings"] and r.json()["outputs"] == []

    r = client.post(
        "/api/scripting/run", json={"file_id": fid, "action": "add-document-script", "name": "x", "code": "var y = 2;"}
    )
    assert r.status_code == 200 and r.json()["data"]["added"] == ["x"]
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/run",
        json={
            "file_id": out["file_id"],
            "action": "add-field-action",
            "field": "name",
            "field_event": "format",
            "code": "1;",
        },
    )
    assert r.status_code == 200 and r.json()["data"]["event"] == "format"
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/run", json={"file_id": out["file_id"], "action": "add-page-action", "page": 2, "code": "1;"}
    )
    assert r.status_code == 200
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/run", json={"file_id": out["file_id"], "action": "set-open-action", "page": 2, "zoom": "fit"}
    )
    assert r.status_code == 200
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/run", json={"file_id": out["file_id"], "action": "remove-document-script", "name": "x"}
    )
    assert r.json()["data"]["removed"] == ["x"]
    r = client.post(
        "/api/scripting/run", json={"file_id": out["file_id"], "action": "remove-all", "strip_launch": True}
    )
    assert r.status_code == 200 and r.json()["data"]["remaining_javascript"] == 0
    r = client.post(
        "/api/scripting/run", json={"file_id": r.json()["outputs"][0]["file_id"], "action": "remove-open-action"}
    )
    assert r.status_code == 200

    assert (
        client.post(
            "/api/scripting/run", json={"file_id": fid, "action": "add-document-script", "code": "1;"}
        ).status_code
        == 400
    )
    assert (
        client.post("/api/scripting/run", json={"file_id": fid, "action": "add-page-action", "code": "1;"}).status_code
        == 400
    )
    assert client.post("/api/scripting/run", json={"file_id": fid, "action": "nope"}).status_code == 422


def test_plan_metadata_registered():
    from app import plans

    assert plans.TOOL_TIERS["javascript-manager"] == "pro"
    assert plans.route_tool("POST", "/api/scripting/remove-all") == "javascript-manager"
    assert "javascript-lint" in plans.NON_TASK_TOOLS


def test_merged_field_widget_and_remove_all_events_via_run(client):
    """A field dictionary that is also its widget (no /Kids), as many authoring tools write it."""
    pdf = pikepdf.open(io.BytesIO(make_pdf(1)))
    widget = pdf.make_indirect(
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Widget,
            FT=Name.Tx,
            T=String("email"),
            Rect=Array([72, 300, 300, 322]),
            P=pdf.pages[0].obj,
            AA=Dictionary(V=_js(pdf, "event.rc = /@/.test(event.value);"), Bl=_js(pdf, "1;")),
        )
    )
    pdf.pages[0].obj.Annots = Array([widget])
    pdf.Root.AcroForm = Dictionary(Fields=Array([widget]))
    buf = io.BytesIO()
    pdf.save(buf)
    f = upload(client, buf.getvalue(), "merged.pdf")
    inv = _inv(client, f["file_id"])
    assert sorted((a["field"], a["event"], a["page"]) for a in inv["field_actions"]) == [
        ("email", "blur", 1),
        ("email", "validate", 1),
    ]
    assert inv["annotation_actions"] == []  # the widget is reported once, as a field

    r = client.post(
        "/api/scripting/run",
        json={
            "file_id": f["file_id"],
            "action": "add-field-action",
            "field": "email",
            "field_event": "mouse-up",
            "code": "1;",
        },
    )
    out = r.json()["outputs"][0]
    assert len(_inv(client, out["file_id"])["field_actions"]) == 3
    r = client.post(
        "/api/scripting/run",
        json={"file_id": out["file_id"], "action": "remove-field-actions", "field": "email", "field_event": "all"},
    )
    assert r.status_code == 200 and r.json()["data"]["removed"]["field_actions"] == 3
    assert _inv(client, r.json()["outputs"][0]["file_id"])["field_actions"] == []


# ---- regression tests ----------------------------------------------------------------------------


def _save(pdf: pikepdf.Pdf) -> bytes:
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_remove_all_strips_shared_action_object(client):
    """One indirect JS action used by the open action and both pages' /AA must go everywhere."""
    pdf = pikepdf.open(io.BytesIO(make_pdf(2)))
    shared = _js(pdf, "app.launchURL('http://x');")
    pdf.Root.OpenAction = shared
    for pg in pdf.pages:
        pg.obj.AA = Dictionary(O=shared)
    f = upload(client, _save(pdf), "shared.pdf")
    r = client.post("/api/scripting/remove-all", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["remaining_javascript"] == 0 and d["risk_level_after"] == "low"
    assert d["removed"]["open_action"] == 1 and d["removed"]["page_actions"] == 2
    assert not r.json()["warnings"]
    out = _pike(client, r.json()["outputs"][0])
    assert "/OpenAction" not in out.Root
    assert all("/AA" not in pg.obj for pg in out.pages)


def test_remove_all_shared_action_in_chain_keeps_goto(client):
    pdf = pikepdf.open(io.BytesIO(make_pdf(2)))
    shared = _js(pdf, "app.alert(1);")
    goto = pdf.make_indirect(Dictionary(S=Name.GoTo, D=Array([pdf.pages[1].obj, Name.Fit]), Next=shared))
    pdf.Root.OpenAction = goto
    pdf.pages[0].obj.AA = Dictionary(O=goto, C=shared)
    f = upload(client, _save(pdf), "chain.pdf")
    r = client.post("/api/scripting/remove-all", json={"file_id": f["file_id"]})
    assert r.status_code == 200 and r.json()["data"]["remaining_javascript"] == 0
    out = _pike(client, r.json()["outputs"][0])
    assert out.Root.OpenAction.S == Name.GoTo and "/Next" not in out.Root.OpenAction
    assert out.pages[0].obj.AA.O.S == Name.GoTo and "/C" not in out.pages[0].obj.AA


def test_utf8_field_names_from_pymupdf(client):
    doc = pymupdf.open(stream=make_pdf(1), filetype="pdf")
    w = pymupdf.Widget()
    w.field_name = "unicodé"
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.rect = pymupdf.Rect(72, 72, 200, 92)
    doc[0].add_widget(w)
    f = upload(client, doc.tobytes(), "uni.pdf")
    doc.close()
    r = client.post(
        "/api/scripting/field-actions", json={"file_id": f["file_id"], "field": "unicodé", "event": "K", "js": "1;"}
    )
    assert r.status_code == 200, r.text
    g = upload(client, download(client, r.json()["outputs"][0]), "uni2.pdf")
    assert [a["field"] for a in _inv(client, g["file_id"])["field_actions"]] == ["unicodé"]
    lint = client.post(
        "/api/scripting/lint", json={"code": "this.getField('unicodé').value = 1;", "file_id": f["file_id"]}
    ).json()
    assert not [p for p in lint["data"]["problems"] if "unicod" in p["message"]]


def test_inventory_reports_bookmark_and_unlisted_actions(client):
    pdf = pikepdf.open(io.BytesIO(make_pdf(1)))
    outlines = pdf.make_indirect(Dictionary(Type=Name.Outlines))
    item = pdf.make_indirect(
        Dictionary(
            Title=String("Attachments"),
            Parent=outlines,
            A=_js(pdf, "this.exportDataObject({cName:'a', nLaunch:2});"),
        )
    )
    outlines.First = outlines.Last = item
    outlines.Count = 1
    pdf.Root.Outlines = outlines
    # An annotation that is reachable (via /Root) but not in any page's /Annots.
    pdf.Root.Extra = Dictionary(A=_js(pdf, "app.alert(2);"))
    f = upload(client, _save(pdf), "bm.pdf")
    inv = _inv(client, f["file_id"])
    assert inv["bookmark_action_count"] == 1 and inv["bookmark_actions"][0]["bookmark"] == "Attachments"
    assert inv["other_action_count"] == 1
    assert inv["javascript_count"] == 2
    assert inv["risk_level"] == "high"
    assert any(x["check"] == "export-data-object" and "Bookmark" in x["location"] for x in inv["risks"])
    r = client.post("/api/scripting/remove-all", json={"file_id": f["file_id"]})
    assert r.json()["data"]["remaining_javascript"] == 0


def test_risk_patterns_catch_bracket_and_alias_access():
    for code in (
        "app['launchURL']('http://x')",
        "var f = app.launchURL; f('x');",
    ):
        assert any(x["check"] == "launch-url" for x in analyze_js(code)), code
    assert any(x["check"] == "submit-form" for x in analyze_js("this['submitForm']({cURL:'x'})"))
    assert any(x["check"] == "obfuscation-computed-member" for x in analyze_js("app['launch' + 'URL']('x')"))
    assert any(x["check"] == "eval" for x in analyze_js("var e = eval; e(s);"))
    assert not analyze_js('this.getField("total").value = 1;')


def test_lint_regex_after_condition():
    assert lint_js("if (x) /'/.test(s);")["valid"]
    assert lint_js("while (a) /[)]/.exec(b);")["valid"]
    assert lint_js("var r = (a) / 2 / (b);")["valid"]


def test_run_default_events_remove_everything(client):
    f = upload(client, _hostile_pdf(), "hostile.pdf")
    r = client.post(
        "/api/scripting/run",
        json={"file_id": f["file_id"], "action": "remove-page-actions", "page_event": "default"},
    )
    assert r.status_code == 200 and r.json()["data"]["removed"]["page_actions"] == 2
    r = client.post(
        "/api/scripting/run",
        json={"file_id": f["file_id"], "action": "remove-field-actions", "field_event": "default"},
    )
    assert r.status_code == 200, r.text
    g = upload(client, download(client, r.json()["outputs"][0]), "nofield.pdf")
    assert _inv(client, g["file_id"])["field_actions"] == []


# ---- document actions and calculation order -------------------------------------------------------


def test_document_actions_set_append_list_and_remove(client):
    f = upload(client, _form_pdf(), "form.pdf")
    r = client.post(
        "/api/scripting/document-actions",
        json={"file_id": f["file_id"], "event": "will-save", "js": 'console.println("saving");'},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"event": "will-save", "mode": "replace"}
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/document-actions",
        json={"file_id": out["file_id"], "event": "will-save", "js": "1;", "mode": "append"},
    )
    out = r.json()["outputs"][0]
    r = client.post(
        "/api/scripting/document-actions", json={"file_id": out["file_id"], "event": "did-print", "js": "2;"}
    )
    out = r.json()["outputs"][0]
    with _pike(client, out) as pdf:
        aa = pdf.Root.AA
        assert set(aa.keys()) == {"/WS", "/DP"}
        assert str(aa.WS.JS) == 'console.println("saving");' and str(aa.WS.Next.JS) == "1;"
    inv = _inv(client, out["file_id"])
    events = [(a["event"], a["code"]) for a in inv["document_actions"]]
    assert ("will-save", 'console.println("saving");') in events and ("did-print", "2;") in events
    assert inv["calc_order"] == []

    r = client.post("/api/scripting/document-actions/remove", json={"file_id": out["file_id"], "event": "will-save"})
    assert r.status_code == 200 and r.json()["data"]["removed"]["document_actions"] == 2
    out2 = r.json()["outputs"][0]
    with _pike(client, out2) as pdf:
        assert set(pdf.Root.AA.keys()) == {"/DP"}
    r = client.post("/api/scripting/document-actions/remove", json={"file_id": out2["file_id"]})
    with _pike(client, r.json()["outputs"][0]) as pdf:
        assert "/AA" not in pdf.Root
    none = client.post("/api/scripting/document-actions/remove", json={"file_id": f["file_id"], "event": "all"})
    assert none.status_code == 404
    bad = client.post("/api/scripting/document-actions", json={"file_id": f["file_id"], "event": "open", "js": "1;"})
    assert bad.status_code == 422
    body = {"file_id": f["file_id"], "event": "will-close", "js": " "}
    empty = client.post("/api/scripting/document-actions", json=body)
    assert empty.status_code == 400


def test_document_actions_through_run(client):
    f = upload(client, _form_pdf(), "form.pdf")
    r = client.post(
        "/api/scripting/run",
        json={"file_id": f["file_id"], "action": "add-document-action", "doc_event": "will-close", "code": "3;"},
    )
    assert r.status_code == 200, r.text
    out = r.json()["outputs"][0]
    with _pike(client, out) as pdf:
        assert str(pdf.Root.AA.WC.JS) == "3;"
    r = client.post("/api/scripting/run", json={"file_id": out["file_id"], "action": "remove-document-action"})
    assert r.status_code == 200 and r.json()["data"]["removed"]["document_actions"] == 1
    body = {"file_id": f["file_id"], "action": "add-document-action", "code": "1;"}
    missing = client.post("/api/scripting/run", json=body)
    assert missing.status_code == 400


def test_calc_order_endpoint_and_run(client):
    f = upload(client, _form_pdf(), "form.pdf")
    fid = f["file_id"]
    for field in ("total", "name"):
        r = client.post(
            "/api/scripting/field-actions",
            json={"file_id": fid, "field": field, "event": "calculate", "js": "event.value = 1;"},
        )
        fid = r.json()["outputs"][0]["file_id"]
    assert _inv(client, fid)["calc_order"] == ["total", "name"]
    r = client.post("/api/scripting/calc-order", json={"file_id": fid, "order": ["name"]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["calc_order"] == ["name", "total"]
    assert r.json()["data"]["appended"] == ["total"]
    out = r.json()["outputs"][0]
    assert _inv(client, out["file_id"])["calc_order"] == ["name", "total"]
    r = client.post("/api/scripting/calc-order", json={"file_id": fid, "order": ["total", "agree", "name"]})
    assert r.status_code == 200
    assert any("agree" in w for w in r.json()["warnings"])
    assert client.post("/api/scripting/calc-order", json={"file_id": fid, "order": ["nope"]}).status_code == 400
    r = client.post("/api/scripting/run", json={"file_id": fid, "action": "set-calc-order", "order": "name, total"})
    assert r.status_code == 200 and r.json()["data"]["calc_order"] == ["name", "total"]
    plain = upload(client, make_pdf(1), "plain.pdf")
    r = client.post("/api/scripting/calc-order", json={"file_id": plain["file_id"], "order": ["x"]})
    assert r.status_code == 404
