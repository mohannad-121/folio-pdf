"""Action Wizard: CRUD, catalog, chained runs (each / all modes, jobs, zip), import/export, samples,
watched folders and plan gating."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pymupdf
import pytest

from .conftest import download, make_pdf, signup, upload, wait_job

ROTATE_WATERMARK = {
    "name": "Rotate and stamp",
    "description": "Rotate every page and add a watermark",
    "steps": [
        {"endpoint": "/api/organize/rotate", "options": {"angle": 90}},
        {"endpoint": "/api/edit/watermark", "options": {"text": "CONFIDENTIAL", "opacity": 0.4, "font_size": 40}},
    ],
}


@pytest.fixture(scope="module", autouse=True)
def _actions_db(client, tmp_path_factory):
    """Keep this module's rows in a throwaway SQLite database."""
    from app import db

    path = tmp_path_factory.mktemp("actions-db")
    db.init_db(f"sqlite:///{path.as_posix()}/actions.db")
    yield
    db.init_db()


def _two_files(client) -> list[str]:
    a = upload(client, make_pdf(2, "Alpha"), "alpha.pdf")
    b = upload(client, make_pdf(3, "Beta"), "beta.pdf")
    return [a["file_id"], b["file_id"]]


def _create(client, body: dict) -> dict:
    r = client.post("/api/actions", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _run(client, action_id: str, file_ids: list[str], **extra) -> dict:
    r = client.post(f"/api/actions/{action_id}/run", json={"file_ids": file_ids, **extra})
    assert r.status_code == 200, r.text
    job = r.json()
    assert "job_id" in job
    done = wait_job(client, job)
    assert done["state"] == "done", done
    return done["result"]


def _open(client, f: dict) -> pymupdf.Document:
    return pymupdf.open("pdf", download(client, f))


# ---- catalog -------------------------------------------------------------------------------


def test_catalog_lists_rotate_with_schema(client):
    r = client.get("/api/actions/catalog")
    assert r.status_code == 200
    steps = {s["endpoint"]: s for s in r.json()["steps"]}
    rotate = steps["/api/organize/rotate"]
    assert rotate["accepts"] == {"single": True, "multiple": True}
    assert rotate["async"] is False
    fields = {f["name"]: f for f in rotate["fields"]}
    assert "file_id" not in fields and "file_ids" not in fields
    assert fields["angle"]["kind"] == "enum" and fields["angle"]["options"] == [90, 180, 270]
    assert fields["angle"]["default"] == 90
    assert fields["pages"]["kind"] == "string"
    assert "angle" in rotate["schema"]["properties"]
    # Jobs are flagged, merge takes many files, and the actions API cannot call itself.
    assert steps["/api/optimize/compress"]["async"] is True
    assert steps["/api/organize/merge"]["input_modes"] == ["each", "all"]
    assert not any(e.startswith("/api/actions") or e.startswith("/api/files") for e in steps)
    # Watermark's image option is recognised as a file field.
    wm = {f["name"]: f for f in steps["/api/edit/watermark"]["fields"]}
    assert wm["image_file_id"]["kind"] == "file"
    assert wm["under"]["kind"] == "boolean" and wm["opacity"]["kind"] == "number"


# ---- CRUD ----------------------------------------------------------------------------------


def test_crud_and_validation(client):
    created = _create(client, ROTATE_WATERMARK)
    aid = created["id"]
    assert created["name"] == "Rotate and stamp"
    assert [s["endpoint"] for s in created["steps"]] == ["/api/organize/rotate", "/api/edit/watermark"]
    assert created["steps"][0]["input_mode"] == "each" and created["steps"][0]["stop_on_error"] is True
    assert created["output"]["naming"] == "{name}_{action}"
    assert created["warnings"] == []

    listed = client.get("/api/actions").json()["actions"]
    assert any(a["id"] == aid for a in listed)
    assert client.get(f"/api/actions/{aid}").json()["name"] == "Rotate and stamp"

    upd = client.put(
        f"/api/actions/{aid}",
        json={**ROTATE_WATERMARK, "name": "Renamed", "steps": ROTATE_WATERMARK["steps"][:1], "output": {"zip": True}},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["name"] == "Renamed" and len(upd.json()["steps"]) == 1 and upd.json()["output"]["zip"] is True

    dup = client.post(f"/api/actions/{aid}/duplicate")
    assert dup.status_code == 200 and dup.json()["name"] == "Renamed (copy)"

    assert client.delete(f"/api/actions/{aid}").status_code == 200
    assert client.get(f"/api/actions/{aid}").status_code == 404
    assert client.delete(f"/api/actions/{dup.json()['id']}").status_code == 200


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [{"endpoint": "/api/files"}],
        [{"endpoint": "/api/actions/run-adhoc"}],
        [{"endpoint": "https://evil.example/api/x"}],
        [{"endpoint": "/api/organize/rotate", "input_mode": "sometimes"}],
    ],
)
def test_create_rejects_bad_steps(client, steps):
    r = client.post("/api/actions", json={"name": "Bad", "steps": steps})
    assert r.status_code == 422


def test_unknown_endpoint_and_bad_template(client):
    r = client.post("/api/actions", json={"name": "Odd", "steps": [{"endpoint": "/api/nope/thing"}]})
    assert r.status_code == 200
    assert "not available" in r.json()["warnings"][0]
    client.delete(f"/api/actions/{r.json()['id']}")
    r = client.post("/api/actions", json={**ROTATE_WATERMARK, "output": {"naming": "{name"}})
    assert r.status_code == 422
    assert client.get("/api/actions/00000000-0000-4000-8000-000000000000").status_code == 404
    assert client.get("/api/actions/not-a-uuid").status_code == 404


# ---- runs ----------------------------------------------------------------------------------


def test_run_rotate_watermark_on_two_files(client):
    aid = _create(client, ROTATE_WATERMARK)["id"]
    ids = _two_files(client)
    result = _run(client, aid, ids)
    outs = result["outputs"]
    assert len(outs) == 2
    assert [o["name"] for o in outs] == ["alpha_rotate-and-stamp.pdf", "beta_rotate-and-stamp.pdf"]
    for o, pages in zip(outs, (2, 3), strict=True):
        doc = _open(client, o)
        assert doc.page_count == pages
        for page in doc:
            assert page.rotation == 90
            assert "CONFIDENTIAL" in page.get_text()
        assert "Alpha" in doc[0].get_text() or "Beta" in doc[0].get_text()  # original content kept
        doc.close()
    data = result["data"]
    assert data["status"] == "pass" and data["files_in"] == 2 and data["files_out"] == 2
    assert [s["status"] for s in data["steps"]] == ["pass", "pass"]
    assert [s["calls"] for s in data["steps"]] == [2, 2]
    assert all(isinstance(s["duration_ms"], int) for s in data["steps"])
    assert data["steps"][0]["endpoint"] == "/api/organize/rotate"
    assert [p["source"] for p in data["per_file"]] == ["alpha.pdf", "beta.pdf"]
    assert data["per_file"][0]["outputs"] == ["alpha_rotate-and-stamp.pdf"]


def test_all_mode_merge_collapses_to_one_output(client):
    aid = _create(
        client,
        {
            "name": "Rotate then merge",
            "steps": [
                {"endpoint": "/api/organize/rotate", "options": {"angle": 180}},
                {"endpoint": "/api/organize/merge", "input_mode": "all"},
            ],
            "output": {"naming": "bundle"},
        },
    )["id"]
    result = _run(client, aid, _two_files(client))
    assert len(result["outputs"]) == 1
    assert result["outputs"][0]["name"] == "bundle.pdf"
    doc = _open(client, result["outputs"][0])
    assert doc.page_count == 5
    assert all(p.rotation == 180 for p in doc)
    doc.close()
    assert result["data"]["steps"][1]["calls"] == 1
    assert result["data"]["per_file"][-1]["source"] == "(combined)"


def test_fan_out_overrides_zip_and_async_step(client):
    aid = _create(
        client,
        {
            "name": "Split and pack",
            "steps": [
                {"endpoint": "/api/organize/split", "options": {"mode": "single"}},
                {"endpoint": "/api/organize/rotate", "options": {"angle": 90}},
                {"endpoint": "/api/optimize/compress", "options": {"level": "low"}},
            ],
            "output": {"naming": "{name}_p{index}", "zip": True, "zip_name": "pack"},
        },
    )["id"]
    ids = _two_files(client)
    result = _run(client, aid, ids, overrides={"1": {"angle": 270}})
    assert len(result["outputs"]) == 1, [(s["status"], s["error"]) for s in result["data"]["steps"]]
    assert result["outputs"][0]["name"] == "pack.zip"
    zf = zipfile.ZipFile(io.BytesIO(download(client, result["outputs"][0])))
    names = sorted(zf.namelist())
    assert names == sorted(["alpha_p1.pdf", "alpha_p2.pdf", "beta_p1.pdf", "beta_p2.pdf", "beta_p3.pdf"])
    doc = pymupdf.open("pdf", zf.read("beta_p3.pdf"))
    assert doc.page_count == 1 and doc[0].rotation == 270
    doc.close()
    steps = result["data"]["steps"]
    assert [s["calls"] for s in steps] == [2, 5, 5]  # split fanned out; compress (a job) was polled
    assert steps[2]["status"] == "pass"
    assert result["data"]["zipped"] is True


def test_stop_on_error_and_continue(client):
    bad_protect = {"endpoint": "/api/security/protect", "options": {}}  # no password -> 400
    rotate = {"endpoint": "/api/organize/rotate", "options": {"angle": 90}}
    aid = _create(client, {"name": "Stops", "steps": [bad_protect, rotate]})["id"]
    ids = _two_files(client)
    result = _run(client, aid, ids)
    data = result["data"]
    assert result["outputs"] == []
    assert data["status"] == "fail"
    assert data["steps"][0]["status"] == "fail" and "password" in data["steps"][0]["error"].lower()
    assert data["steps"][1]["status"] == "skipped"
    assert data["per_file"][0]["status"] == "fail"

    aid2 = _create(client, {"name": "Keeps going", "steps": [{**bad_protect, "stop_on_error": False}, rotate]})["id"]
    result = _run(client, aid2, ids)
    assert len(result["outputs"]) == 2
    assert result["data"]["status"] == "partial"
    assert result["data"]["steps"][0]["status"] == "fail"
    assert result["data"]["steps"][1]["status"] == "pass"
    assert any("failed" in w for w in result["warnings"])


def test_all_mode_on_single_file_endpoint_fails_cleanly(client):
    aid = _create(
        client, {"name": "Wrong mode", "steps": [{"endpoint": "/api/edit/flatten-annotations", "input_mode": "all"}]}
    )
    assert aid["warnings"]
    result = _run(client, aid["id"], _two_files(client))
    assert result["data"]["steps"][0]["status"] == "fail"
    assert "one file at a time" in result["data"]["steps"][0]["error"]


def test_report_step_passes_files_through(client):
    aid = _create(
        client,
        {
            "name": "Count then rotate",
            "steps": [
                {"endpoint": "/api/review/word-count"},
                {"endpoint": "/api/organize/rotate", "options": {"angle": 90}},
            ],
        },
    )["id"]
    result = _run(client, aid, _two_files(client)[:1])
    assert len(result["outputs"]) == 1
    assert result["data"]["steps"][0]["status"] == "pass"
    assert "data" in result["data"]["steps"][0]


def test_run_errors(client):
    aid = _create(client, ROTATE_WATERMARK)["id"]
    r = client.post(f"/api/actions/{aid}/run", json={})
    assert r.status_code == 400
    r = client.post(f"/api/actions/{aid}/run", json={"file_ids": ["0" * 32]})
    assert r.status_code == 404
    ids = _two_files(client)
    r = client.post(f"/api/actions/{aid}/run", json={"file_ids": ids, "overrides": {"7": {"angle": 90}}})
    assert r.status_code == 422
    r = client.post("/api/actions/00000000-0000-4000-8000-000000000000/run", json={"file_ids": ids})
    assert r.status_code == 404


def test_run_adhoc_with_json_steps(client):
    ids = _two_files(client)
    steps = json.dumps([{"endpoint": "/api/organize/rotate", "options": {"angle": 270}}])
    r = client.post("/api/actions/run-adhoc", json={"file_ids": ids, "steps": steps, "naming": "{name}_turned"})
    assert r.status_code == 200, r.text
    result = wait_job(client, r.json())["result"]
    assert [o["name"] for o in result["outputs"]] == ["alpha_turned.pdf", "beta_turned.pdf"]
    doc = _open(client, result["outputs"][0])
    assert doc[0].rotation == 270
    doc.close()

    aid = _create(client, ROTATE_WATERMARK)["id"]
    r = client.post("/api/actions/run-adhoc", json={"file_id": ids[0], "action_id": aid})
    assert wait_job(client, r.json())["result"]["outputs"][0]["name"] == "alpha_rotate-and-stamp.pdf"

    assert client.post("/api/actions/run-adhoc", json={"file_ids": ids}).status_code == 400
    assert client.post("/api/actions/run-adhoc", json={"file_ids": ids, "steps": "[not json"}).status_code == 422
    bad = json.dumps([{"endpoint": "/api/files"}])
    assert client.post("/api/actions/run-adhoc", json={"file_ids": ids, "steps": bad}).status_code == 422


# ---- import / export / samples ----------------------------------------------------------------


def test_export_import_roundtrip(client):
    created = _create(client, {**ROTATE_WATERMARK, "output": {"naming": "{name}-{date}", "zip": True}})
    r = client.get(f"/api/actions/{created['id']}/export")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.folio-action.json"')
    doc = r.json()
    assert doc["format"] == "folio-action" and doc["version"] == 1

    up = upload(client, r.content, "exported.json", "application/json")
    imp = client.post("/api/actions/import", json={"json_file_id": up["file_id"]})
    assert imp.status_code == 200, imp.text
    assert imp.json()["count"] == 1
    imported = imp.json()["imported"][0]
    assert imported["id"] != created["id"]
    assert imported["name"] == created["name"]
    assert imported["steps"] == created["steps"]
    assert imported["output"] == created["output"]

    # Inline import of a bundle, with rename disabled for bundles.
    bundle = {"actions": [doc, {**doc, "name": "Second"}]}
    imp2 = client.post("/api/actions/import", json={"action": bundle})
    assert imp2.status_code == 200 and imp2.json()["count"] == 2


def test_import_errors(client):
    bad = upload(client, b"{not json", "bad.json", "application/json")
    assert client.post("/api/actions/import", json={"json_file_id": bad["file_id"]}).status_code == 422
    wrong = upload(client, json.dumps({"format": "acrobat-sequ", "name": "x", "steps": []}).encode(), "w.json")
    assert client.post("/api/actions/import", json={"json_file_id": wrong["file_id"]}).status_code == 422
    nosteps = upload(client, json.dumps({"name": "x", "steps": []}).encode(), "n.json")
    r = client.post("/api/actions/import", json={"json_file_id": nosteps["file_id"]})
    assert r.status_code == 422 and "steps" in r.json()["detail"]
    assert client.post("/api/actions/import", json={}).status_code == 400


def test_samples_and_install(client):
    r = client.get("/api/actions/samples")
    assert r.status_code == 200
    samples = {s["id"]: s for s in r.json()["samples"]}
    assert set(samples) == {"archive", "publish", "legal-production", "clean-scan", "accessible"}
    assert samples["publish"]["available"] is True
    assert [s["endpoint"] for s in samples["publish"]["steps"]] == [
        "/api/optimize/compress",
        "/api/edit/watermark",
        "/api/security/protect",
    ]
    assert samples["legal-production"]["steps"][0]["input_mode"] == "all"
    # "check" falls back to the built-in accessibility audit when no dedicated module is installed.
    assert samples["accessible"]["steps"][1]["available"] is True

    inst = client.post("/api/actions/samples/legal-production/install")
    assert inst.status_code == 200, inst.text
    action = inst.json()
    assert action["source"] == "legal-production" and action["output"]["zip"] is True
    assert client.post("/api/actions/samples/nope/install").status_code == 404

    # The installed sample runs end to end: Bates numbers continue across both files.
    result = _run(client, action["id"], _two_files(client))
    assert result["data"]["status"] == "pass", result["data"]
    assert result["outputs"][0]["name"].startswith("production_") and result["outputs"][0]["name"].endswith(".zip")
    zf = zipfile.ZipFile(io.BytesIO(download(client, result["outputs"][0])))
    texts = []
    for n in sorted(zf.namelist()):
        d = pymupdf.open("pdf", zf.read(n))
        texts.append(" ".join(p.get_text() for p in d))
        d.close()
    joined = " ".join(texts)
    assert "PROD000001" in joined and "PROD000005" in joined


# ---- watched folders ------------------------------------------------------------------------


def test_watcher_single_scan_processes_stable_file(client, tmp_path):
    from app.tools import actions

    aid = _create(client, {"name": "Watch rotate", "steps": [{"endpoint": "/api/organize/rotate"}]})["id"]
    inbox, outbox = tmp_path / "in", tmp_path / "out"
    inbox.mkdir()
    folder = actions._Folder(
        id="test-watch",
        origin="db",
        owner=None,
        path=str(inbox),
        action_id=aid,
        output_path=str(outbox),
        pattern="*.pdf",
        delete_source=True,
    )
    (inbox / "scan.pdf").write_bytes(make_pdf(2, "Watched"))
    (inbox / "notes.txt").write_text("ignored")

    assert actions.watcher.scan_once([folder]) == []  # first sighting: wait for a stable size
    events = actions.watcher.scan_once([folder])
    assert len(events) == 1, events
    ev = events[0]
    assert ev["status"] == "pass" and ev["file"] == "scan.pdf"
    out = outbox / "scan_watch-rotate.pdf"
    assert ev["outputs"] == [out.name]
    assert out.exists()
    with pymupdf.open(out) as doc:
        assert doc.page_count == 2 and doc[0].rotation == 90
    assert not (inbox / "scan.pdf").exists()  # delete_source
    assert (inbox / "notes.txt").exists()

    log_lines = Path(actions.watcher.log_path).read_text(encoding="utf-8").splitlines()
    assert any(json.loads(line)["file"] == "scan.pdf" for line in log_lines)

    # A file kept in place is processed once, not on every poll.
    keep = actions._Folder(
        id="test-keep",
        origin="db",
        owner=None,
        path=str(inbox),
        action_id=aid,
        output_path=str(outbox),
        pattern="*.pdf",
        delete_source=False,
    )
    (inbox / "again.pdf").write_bytes(make_pdf(1))
    actions.watcher.scan_once([keep])
    assert len(actions.watcher.scan_once([keep])) == 1
    assert actions.watcher.scan_once([keep]) == []
    assert (inbox / "again.pdf").exists() and (outbox / "again_watch-rotate.pdf").exists()


def test_watcher_reports_missing_action(client, tmp_path):
    from app.tools import actions

    inbox = tmp_path / "in"
    inbox.mkdir()
    folder = actions._Folder(
        id="test-missing",
        origin="db",
        owner=None,
        path=str(inbox),
        action_id="00000000-0000-4000-8000-000000000000",
        output_path=str(tmp_path / "out"),
    )
    (inbox / "a.pdf").write_bytes(make_pdf(1))
    actions.watcher.scan_once([folder])
    events = actions.watcher.scan_once([folder])
    assert events[0]["status"] == "fail" and "not found" in events[0]["error"]


def test_watch_folder_api(client, tmp_path):
    aid = _create(client, {"name": "Watched", "steps": [{"endpoint": "/api/organize/rotate"}]})["id"]
    inbox, outbox = tmp_path / "inbox", tmp_path / "outbox"
    inbox.mkdir()
    body = {"path": str(inbox), "action_id": aid, "output_path": str(outbox), "poll_seconds": 60}
    r = client.post("/api/actions/watch/folders", json=body)
    assert r.status_code == 200, r.text
    fid = r.json()["id"]
    assert outbox.is_dir()

    listed = client.get("/api/actions/watch/folders").json()["folders"]
    assert any(f["id"] == fid for f in listed)
    status = client.get("/api/actions/watch/status").json()
    assert status["source"] == "db" and status["runtime_config"] is True
    assert status["poller_running"] is True
    assert any(f["id"] == fid for f in status["folders"])

    upd = client.put(f"/api/actions/watch/folders/{fid}", json={**body, "pattern": "*.pdf;*.PDF", "enabled": False})
    assert upd.status_code == 200 and upd.json()["enabled"] is False

    # The action cannot be deleted while a folder uses it.
    assert client.delete(f"/api/actions/{aid}").status_code == 409

    (inbox / "x.pdf").write_bytes(make_pdf(1))
    assert client.post("/api/actions/watch/scan").status_code == 200

    assert client.delete(f"/api/actions/watch/folders/{fid}").status_code == 200
    assert client.delete(f"/api/actions/watch/folders/{fid}").status_code == 404

    # Validation: relative or missing paths, same folder, unknown action.
    assert client.post("/api/actions/watch/folders", json={**body, "path": "relative/dir"}).status_code == 422
    assert (
        client.post("/api/actions/watch/folders", json={**body, "path": str(tmp_path / "missing")}).status_code == 422
    )
    assert client.post("/api/actions/watch/folders", json={**body, "output_path": str(inbox)}).status_code == 422
    bad_action = {**body, "action_id": "00000000-0000-4000-8000-000000000000"}
    assert client.post("/api/actions/watch/folders", json=bad_action).status_code == 404
    sample = client.post("/api/actions/watch/folders", json={**body, "action_id": "sample:publish"})
    assert sample.status_code == 200
    client.delete(f"/api/actions/watch/folders/{sample.json()['id']}")


def test_env_watch_folders_settings(monkeypatch, tmp_path):
    from app.tools import actions

    raw = json.dumps([{"path": str(tmp_path), "action_id": "sample:publish", "output_path": str(tmp_path / "o")}])
    monkeypatch.setenv("FOLIO_WATCH_FOLDERS", raw)
    cfg = actions.ActionsSettings()
    assert cfg.watch_folders[0].action_id == "sample:publish"
    assert cfg.watch_folders[0].poll_seconds == 10 and cfg.watch_folders[0].delete_source is False
    monkeypatch.setattr(actions, "actions_settings", cfg)
    folders = actions.effective_folders()
    assert [f.id for f in folders] == ["env-1"]
    allowed, reason = actions._runtime_config_allowed()
    assert not allowed and "FOLIO_WATCH_FOLDERS" in reason


# ---- plan gating (keep last: it swaps the database) ------------------------------------------------


def test_free_plan_cannot_use_actions(bclient):
    signup(bclient, "free-actions@example.com")
    r = bclient.post("/api/actions", json=ROTATE_WATERMARK)
    assert r.status_code == 402
    assert r.json()["detail"]["required_plan"] == "pro"
    r = bclient.post("/api/actions/run-adhoc", json={"steps": "[]"})
    assert r.status_code == 402
    assert bclient.get("/api/actions/catalog").status_code == 200


def test_pro_plan_runs_steps_as_the_caller(bclient):
    """Steps run in-process under the caller's identity, so their own gating sees the Pro plan."""
    from app.entitlements import usage_today

    from .conftest import set_plan

    me = signup(bclient, "pro-actions@example.com")
    uid = me["user"]["id"]
    set_plan(uid, "pro")
    aid = _create(bclient, ROTATE_WATERMARK)["id"]
    ids = _two_files(bclient)
    before = usage_today(uid)
    result = _run(bclient, aid, ids)
    assert len(result["outputs"]) == 2 and result["data"]["status"] == "pass"
    assert usage_today(uid) == before + 4  # 2 files x 2 steps, each counted as the caller's task


# ---- prompts, instruction steps, step-wise runs ---------------------------------------------------


def test_prompt_and_instruction_steps_validate(client):
    body = {
        "name": "Ask and pause",
        "steps": [
            {"endpoint": "/api/organize/rotate", "options": {"angle": 90}, "prompt_user": True},
            {"kind": "instruction", "message": "  Check the rotation, then continue.  ", "options": {"x": 1}},
            {"endpoint": "/api/edit/watermark", "options": {"text": "OK"}},
        ],
    }
    a = _create(client, body)
    assert a["steps"][0]["prompt_user"] is True
    inst = a["steps"][1]
    assert inst["kind"] == "instruction" and inst["message"] == "Check the rotation, then continue."
    assert inst["endpoint"] == "" and inst["options"] == {}
    assert not any("Step 2" in w for w in a["warnings"])
    # an instruction needs a message, a tool step needs an endpoint
    for bad in ({"kind": "instruction", "message": "  "}, {"kind": "tool"}):
        r = client.post("/api/actions", json={"name": "bad", "steps": [bad]})
        assert r.status_code == 422, r.text


def test_overrides_from_prompt_answers_are_applied(client):
    a = _create(client, {"name": "Prompted rotate", "steps": [
        {"endpoint": "/api/organize/rotate", "options": {"angle": 90}, "prompt_user": True}]})
    f = upload(client, make_pdf(1), "p.pdf")
    res = _run(client, a["id"], [f["file_id"]], overrides={"0": {"angle": 180, "file_id": "ignored"}})
    with _open(client, res["outputs"][0]) as d:
        assert d[0].rotation == 180
    res = _run(client, a["id"], [f["file_id"]])  # without answers the saved options apply
    with _open(client, res["outputs"][0]) as d:
        assert d[0].rotation == 90
    # an instruction step takes no overrides
    b = _create(client, {"name": "Inst", "steps": [{"kind": "instruction", "message": "Look"},
                                                    {"endpoint": "/api/organize/rotate"}]})
    r = client.post(f"/api/actions/{b['id']}/run", json={"file_ids": [f["file_id"]], "overrides": {"0": {"a": 1}}})
    assert r.status_code == 422


def test_step_wise_run_pauses_and_resumes_in_order(client):
    a = _create(client, {"name": "Two pauses", "steps": [
        {"endpoint": "/api/organize/rotate", "options": {"angle": 90}},
        {"kind": "instruction", "message": "First check", "label": "Check 1"},
        {"endpoint": "/api/organize/rotate", "options": {"angle": 90}},
        {"kind": "instruction", "message": "Second check"},
        {"endpoint": "/api/edit/watermark", "options": {"text": "DONE"}},
    ]})
    f = upload(client, make_pdf(2), "seg.pdf")
    first = _run(client, a["id"], [f["file_id"]], pause_at_instructions=True)
    d1 = first["data"]
    assert d1["status"] == "paused" and d1["paused_at"] == 1 and d1["instruction"] == "First check"
    assert d1["label"] == "Check 1" and first["outputs"] == []
    assert [s["status"] for s in d1["steps"]] == ["pass", "paused"]
    assert len(d1["resume_token"]) >= 40
    with _open(client, d1["current"][0]) as d:  # the intermediate file can be inspected
        assert d[0].rotation == 90

    # a made-up token is refused
    assert client.post("/api/actions/runs/resume", json={"resume_token": "x" * 43}).status_code == 404

    job = client.post("/api/actions/runs/resume", json={"resume_token": d1["resume_token"]})
    assert job.status_code == 200, job.text
    second = wait_job(client, job.json())["result"]
    d2 = second["data"]
    assert d2["status"] == "paused" and d2["paused_at"] == 3 and d2["instruction"] == "Second check"
    assert [s["status"] for s in d2["steps"]] == ["pass", "pass", "pass", "paused"]
    assert d2["steps"][1]["confirmed"] is True
    # a token works once
    assert client.post("/api/actions/runs/resume", json={"resume_token": d1["resume_token"]}).status_code == 404

    job = client.post("/api/actions/runs/resume", json={"resume_token": d2["resume_token"]})
    final = wait_job(client, job.json())["result"]
    assert final["data"]["status"] == "pass"
    assert [s["index"] for s in final["data"]["steps"]] == [1, 2, 3, 4, 5]
    with _open(client, final["outputs"][0]) as d:
        assert d[0].rotation == 180 and "DONE" in d[0].get_text()

    # without pause_at_instructions the instructions are skipped and the run completes in one go
    once = _run(client, a["id"], [f["file_id"]])
    assert once["data"]["status"] == "pass"
    assert [s["status"] for s in once["data"]["steps"]] == ["pass", "skipped", "pass", "skipped", "pass"]

    # discard
    p = _run(client, a["id"], [f["file_id"]], pause_at_instructions=True)["data"]
    assert client.post("/api/actions/runs/discard", json={"resume_token": p["resume_token"]}).json()["discarded"]
    assert client.post("/api/actions/runs/resume", json={"resume_token": p["resume_token"]}).status_code == 404


def test_paused_run_expires(client, monkeypatch):
    from app.tools import actions

    a = _create(client, {"name": "Expiring", "steps": [{"kind": "instruction", "message": "Wait"},
                                                        {"endpoint": "/api/organize/rotate"}]})
    f = upload(client, make_pdf(1), "e.pdf")
    p = _run(client, a["id"], [f["file_id"]], pause_at_instructions=True)["data"]
    monkeypatch.setattr(actions, "PAUSE_TTL_SECONDS", -1)
    assert client.post("/api/actions/runs/resume", json={"resume_token": p["resume_token"]}).status_code == 410


def test_watched_folder_skips_instruction_steps(client, tmp_path):
    from app.tools import actions

    aid = _create(client, {"name": "Watch inst", "steps": [
        {"kind": "instruction", "message": "Nobody is watching"},
        {"endpoint": "/api/organize/rotate", "options": {"angle": 270}}]})["id"]
    inbox, outbox = tmp_path / "in", tmp_path / "out"
    inbox.mkdir()
    folder = actions._Folder(id="inst", origin="db", owner=None, path=str(inbox), action_id=aid,
                             output_path=str(outbox))
    (inbox / "w.pdf").write_bytes(make_pdf(1))
    actions.watcher.scan_once([folder])
    events = actions.watcher.scan_once([folder])
    assert len(events) == 1 and events[0]["status"] == "pass", events
    with pymupdf.open(outbox / events[0]["outputs"][0]) as d:
        assert d[0].rotation == 270


# ---- organization-shared actions ------------------------------------------------------------------


def _login(c, email: str) -> tuple[str, dict]:
    import uuid

    from .conftest import make_token

    sub = str(uuid.uuid4())
    h = {"Authorization": "Bearer " + make_token(sub, email, name=email.split("@")[0])}
    assert c.get("/api/auth/me", headers=h).status_code == 200
    return sub, h


def test_org_shared_actions_read_only_run_and_duplicate(aclient):
    from app.db import session_scope
    from app.models.actions import SavedAction
    from app.models.teams import Membership, Organization, SharedResource

    owner_id, owner = _login(aclient, "boss@acme.test")
    member_id, member = _login(aclient, "dev@acme.test")
    _, stranger = _login(aclient, "eve@else.test")
    r = aclient.post("/api/actions", json={"name": "Team rotate", "steps": [
        {"endpoint": "/api/organize/rotate", "options": {"angle": 90}, "prompt_user": True}]}, headers=owner)
    assert r.status_code == 200, r.text
    aid = r.json()["id"]
    with session_scope() as s:
        org = Organization(name="Acme", slug="acme-actions", owner_user_id=owner_id)
        s.add(org)
        s.flush()
        s.add(Membership(org_id=org.id, user_id=owner_id, role="owner"))
        s.add(Membership(org_id=org.id, user_id=member_id, role="member"))
        s.add(SharedResource(org_id=org.id, kind="action", ref_id=aid, label="Team rotate", shared_by=owner_id))
        org_id = org.id

    lst = aclient.get("/api/actions", headers=member).json()
    assert lst["shared_count"] == 1
    sh = next(a for a in lst["actions"] if a["id"] == aid)
    assert sh["read_only"] is True and sh["shared"]["org_name"] == "Acme" and sh["shared"]["org_id"] == org_id
    # the owner sees it once, as their own
    own = [a for a in aclient.get("/api/actions", headers=owner).json()["actions"] if a["id"] == aid]
    assert len(own) == 1 and own[0]["read_only"] is False
    # outsiders see nothing
    assert all(a["id"] != aid for a in aclient.get("/api/actions", headers=stranger).json()["actions"])
    assert aclient.get(f"/api/actions/{aid}", headers=stranger).status_code == 404
    f = upload(aclient, make_pdf(1), "team.pdf")
    r = aclient.post(f"/api/actions/{aid}/run", json={"file_ids": [f["file_id"]]}, headers=stranger)
    assert r.status_code == 404

    # read-only for members: get / run / duplicate yes, edit / delete no
    assert aclient.get(f"/api/actions/{aid}", headers=member).json()["read_only"] is True
    assert aclient.put(f"/api/actions/{aid}", json={"name": "x", "steps": [{"endpoint": "/api/organize/rotate"}]},
                       headers=member).status_code == 404
    assert aclient.delete(f"/api/actions/{aid}", headers=member).status_code == 404
    job = aclient.post(f"/api/actions/{aid}/run", json={"file_ids": [f["file_id"]], "overrides": {"0": {"angle": 180}}},
                       headers=member)
    assert job.status_code == 200, job.text
    done = wait_job(aclient, job.json())
    assert done["state"] == "done", done
    with pymupdf.open("pdf", aclient.get(done["result"]["outputs"][0]["download_url"]).content) as d:
        assert d[0].rotation == 180
    dup = aclient.post(f"/api/actions/{aid}/duplicate", headers=member)
    assert dup.status_code == 200 and dup.json()["name"] == "Team rotate" and dup.json()["read_only"] is False
    mine = aclient.get(f"/api/actions/{dup.json()['id']}", headers=member).json()
    assert mine["steps"][0]["prompt_user"] is True and mine["read_only"] is False

    # once the sharer leaves the organization, the share stops working (teams.can_use_shared)
    from sqlalchemy import delete

    with session_scope() as s:
        s.execute(delete(Membership).where(Membership.org_id == org_id, Membership.user_id == owner_id))
    assert aclient.get(f"/api/actions/{aid}", headers=member).status_code == 404
    assert all(a["id"] != aid for a in aclient.get("/api/actions", headers=member).json()["actions"])
    assert aclient.post(f"/api/actions/{aid}/run", json={"file_ids": [f["file_id"]]}, headers=member).status_code == 404
    assert aclient.post(f"/api/actions/{aid}/duplicate", headers=member).status_code == 404
    with session_scope() as s:
        s.add(Membership(org_id=org_id, user_id=owner_id, role="owner"))
    assert aclient.get(f"/api/actions/{aid}", headers=member).status_code == 200

    # a stale share (the action no longer belongs to the sharer) is not served
    with session_scope() as s:
        s.get(SavedAction, aid).owner = "someone-else"
    assert aclient.get(f"/api/actions/{aid}", headers=member).status_code == 404
    assert all(a["id"] != aid for a in aclient.get("/api/actions", headers=member).json()["actions"])


def test_run_completed_webhook_event(client, tmp_path, monkeypatch):
    from app.tools import actions, webhooks

    seen: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(webhooks, "emit", lambda owner, event, data: seen.append((owner, event, data)))
    a = _create(client, {"name": "Hooked", "steps": [{"kind": "instruction", "message": "Check"},
                                                      {"endpoint": "/api/organize/rotate"}]})
    f = upload(client, make_pdf(1), "hook.pdf")
    paused = _run(client, a["id"], [f["file_id"]], pause_at_instructions=True)["data"]
    assert not seen  # a paused run has not finished yet
    wait_job(client, client.post("/api/actions/runs/resume", json={"resume_token": paused["resume_token"]}).json())
    assert [e for _, e, _ in seen] == ["watch.run.completed"]
    assert seen[0][0] and seen[0][2]["status"] == "pass" and seen[0][2]["source"] == "run"

    inbox, outbox = tmp_path / "in", tmp_path / "out"
    inbox.mkdir()
    from app.db import session_scope
    from app.models.actions import SavedAction

    with session_scope() as s:
        row_owner = s.get(SavedAction, a["id"]).owner
    folder = actions._Folder(id="hook", origin="db", owner=row_owner, path=str(inbox), action_id=a["id"],
                             output_path=str(outbox))
    (inbox / "w.pdf").write_bytes(make_pdf(1))
    actions.watcher.scan_once([folder])
    actions.watcher.scan_once([folder])
    watch = [d for _, e, d in seen if d.get("source") == "watch"]
    assert watch and watch[0]["file"] == "w.pdf" and watch[0]["folder_id"] == "hook" and watch[0]["written"]
