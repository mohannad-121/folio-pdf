from __future__ import annotations

import io
import uuid
from datetime import timedelta

import pytest

from app.db import session_scope, utcnow
from app.models.library import LibraryDocument, LibraryVersion
from app.tools import library as lib
from app.tools.library import service

from .conftest import make_pdf, signup, upload

P = "/api/library"


@pytest.fixture(autouse=True)
def _single_user(monkeypatch):
    """Accounts off (single-user "local" owner) unless a test opts into ``aclient``.

    A developer's backend/.env may enable Supabase; these tests must not depend on it.
    """
    from app.config import settings

    monkeypatch.setattr(settings, "supabase_url", "")


def _import(client, data: bytes | None = None, name: str = "report.pdf", **extra) -> dict:
    data = data if data is not None else make_pdf(2, text=f"Doc {uuid.uuid4().hex}")
    f = upload(client, data, name)
    r = client.post(f"{P}/documents/import", json={"file_id": f["file_id"], **extra})
    assert r.status_code == 200, r.text
    return r.json()


def _bytes_of(client, file_out: dict) -> bytes:
    r = client.get(file_out["download_url"])
    assert r.status_code == 200
    return r.content


def test_import_list_open_roundtrip(client):
    data = make_pdf(3, text="Roundtrip")
    doc = _import(client, data, "roundtrip-quarterly.pdf", tags=["Finance", "finance", "Q3"])
    assert doc["is_pdf"] and doc["page_count"] == 3 and doc["current_version"] == 1
    assert doc["tags"] == ["Finance", "Q3"]
    assert doc["size"] == len(data)

    listed = client.get(f"{P}/documents", params={"q": "roundtrip-quart"}).json()
    assert [d["id"] for d in listed["items"]] == [doc["id"]]
    assert client.get(f"{P}/documents", params={"q": "q3"}).json()["total"] >= 1
    assert client.get(f"{P}/documents", params={"q": "100%_x"}).json()["total"] == 0

    r = client.post(f"{P}/documents/{doc['id']}/open")
    assert r.status_code == 200, r.text
    fo = r.json()
    assert fo["page_count"] == 3 and fo["name"].endswith(".pdf")
    assert _bytes_of(client, fo) == data

    recent = client.get(f"{P}/recent").json()
    assert recent[0]["id"] == doc["id"] and recent[0]["last_opened"]

    dl = client.get(f"{P}/documents/{doc['id']}/download")
    assert dl.status_code == 200 and dl.content == data
    assert "roundtrip-quarterly.pdf" in dl.headers["content-disposition"]


def test_direct_upload_and_dedupe(client):
    data = make_pdf(1, text=f"dedupe {uuid.uuid4().hex}")
    r = client.post(f"{P}/documents/upload", files={"file": ("direct.pdf", io.BytesIO(data), "application/pdf")})
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["deduplicated"] is False and first["name"] == "direct.pdf"
    again = _import(client, data, "other.pdf", dedupe=True)
    assert again["deduplicated"] is True and again["id"] == first["id"]
    third = _import(client, data, "other.pdf")
    assert third["id"] != first["id"]


def test_versions_add_and_restore(client):
    v1 = make_pdf(1, text="Version one")
    v2 = make_pdf(4, text="Version two")
    doc = _import(client, v1, "versions.pdf")
    f2 = upload(client, v2, "edited.pdf")
    r = client.post(f"{P}/documents/{doc['id']}/versions", json={"file_id": f2["file_id"], "note": "edited"})
    assert r.status_code == 200, r.text
    assert r.json()["document"]["current_version"] == 2
    assert r.json()["document"]["page_count"] == 4

    versions = client.get(f"{P}/documents/{doc['id']}/versions").json()
    assert [v["version"] for v in versions] == [2, 1]
    assert versions[0]["current"] and versions[0]["note"] == "edited" and versions[0]["source"] == "save"

    old = client.post(f"{P}/documents/{doc['id']}/open", params={"version": 1, "track": False}).json()
    assert _bytes_of(client, old) == v1

    r = client.post(f"{P}/documents/{doc['id']}/versions/1/restore")
    assert r.status_code == 200, r.text
    assert r.json()["document"]["current_version"] == 3
    assert r.json()["version"]["source"] == "restore"
    cur = client.post(f"{P}/documents/{doc['id']}/open").json()
    assert _bytes_of(client, cur) == v1
    assert client.get(f"{P}/documents/{doc['id']}/download", params={"version": 2}).content == v2
    assert client.post(f"{P}/documents/{doc['id']}/versions/9/restore").status_code == 404

    bad = client.post(f"{P}/documents/{doc['id']}/versions", json={"file_id": f2["file_id"], "source": "../x"})
    assert bad.status_code == 400


def test_quota_exceeded(client, monkeypatch):
    monkeypatch.setattr(lib, "backend_name", lambda mode: "supabase")  # per-plan quotas budget the cloud
    used = client.get(f"{P}/usage").json()
    assert used["quota_bytes"] == 500 * 1024 * 1024  # billing off -> max tier
    monkeypatch.setattr(lib.library_settings, "quota_max_mb", 0)
    f = upload(client, make_pdf(1), "big.pdf")
    r = client.post(f"{P}/documents/import", json={"file_id": f["file_id"]})
    assert r.status_code == 413
    assert r.json()["detail"]["code"] == "quota_exceeded"
    r = client.post(f"{P}/documents/upload", files={"file": ("x.pdf", io.BytesIO(make_pdf(1)), "application/pdf")})
    assert r.status_code == 413


def test_quota_per_tier(client, monkeypatch):
    monkeypatch.setattr(lib, "backend_name", lambda mode: "supabase")  # per-plan quotas budget the cloud
    with session_scope() as s:
        assert service.quota_bytes(s, "local", "free") == 50 * 1024 * 1024
        assert service.quota_bytes(s, "local", "plus") == 500 * 1024 * 1024
        monkeypatch.setattr(lib.library_settings, "quota_pro_mb", 5)
        assert service.quota_bytes(s, "local", "pro") == 5 * 1024 * 1024


def test_patch_star_copy_and_sort(client):
    a = _import(client, name="alpha-sort.pdf")
    b = _import(client, name="beta-sort.pdf")
    r = client.patch(f"{P}/documents/{a['id']}", json={"name": "zeta-sort.pdf", "starred": True, "tags": ["x"]})
    assert r.status_code == 200 and r.json()["name"] == "zeta-sort.pdf" and r.json()["starred"]
    starred = client.get(f"{P}/documents", params={"starred": True}).json()
    assert a["id"] in [d["id"] for d in starred["items"]]
    names = [d["name"] for d in client.get(f"{P}/documents", params={"q": "-sort", "sort": "name"}).json()["items"]]
    assert names.index("beta-sort.pdf") < names.index("zeta-sort.pdf")
    assert client.patch(f"{P}/documents/{a['id']}", json={"name": "  "}).status_code == 400

    c = client.post(f"{P}/documents/{b['id']}/copy").json()
    assert c["name"] == "beta-sort (copy).pdf" and c["id"] != b["id"] and c["sha256"] == b["sha256"]

    page = client.get(f"{P}/documents", params={"page_size": 1, "page": 1}).json()
    assert len(page["items"]) == 1 and page["total"] >= 3


def test_folders_move_cycle_breadcrumbs_and_trash(client):
    root = client.post(f"{P}/folders", json={"name": f"Projects {uuid.uuid4().hex[:6]}"}).json()
    child = client.post(f"{P}/folders", json={"name": "Child", "parent_id": root["id"]}).json()
    grand = client.post(f"{P}/folders", json={"name": "Grand", "parent_id": child["id"]}).json()
    dup = client.post(f"{P}/folders", json={"name": "child", "parent_id": root["id"]})
    assert dup.status_code == 409

    r = client.patch(f"{P}/folders/{root['id']}", json={"parent_id": grand["id"]})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "folder_cycle"
    assert client.patch(f"{P}/folders/{root['id']}", json={"parent_id": root["id"]}).status_code == 400

    path = client.get(f"{P}/folders/{grand['id']}/path").json()
    assert [p["id"] for p in path] == [root["id"], child["id"], grand["id"]]

    doc = _import(client, name="in-folder.pdf", folder_id=grand["id"])
    listed = client.get(f"{P}/documents", params={"folder_id": grand["id"]}).json()
    assert [d["id"] for d in listed["items"]] == [doc["id"]]
    subs = client.get(f"{P}/folders", params={"parent_id": root["id"]}).json()
    assert [f["id"] for f in subs] == [child["id"]] and subs[0]["folder_count"] == 1

    # Move grand to the top level, then back.
    r = client.patch(f"{P}/folders/{grand['id']}", json={"parent_id": None})
    assert r.status_code == 200 and r.json()["parent_id"] is None
    client.patch(f"{P}/folders/{grand['id']}", json={"parent_id": child["id"]})

    # Deleting a folder trashes its contents; restoring it brings them back.
    r = client.delete(f"{P}/folders/{root['id']}")
    assert r.status_code == 200 and r.json()["documents"] == 1
    assert client.get(f"{P}/documents/{doc['id']}").json()["trashed_at"]
    trash_folders = [f["id"] for f in client.get(f"{P}/folders", params={"trashed": True}).json()]
    assert root["id"] in trash_folders and child["id"] not in trash_folders
    trash_docs = [d["id"] for d in client.get(f"{P}/documents", params={"trashed": True}).json()["items"]]
    assert doc["id"] not in trash_docs  # shown with its folder
    assert client.post(f"{P}/folders/{root['id']}/restore").status_code == 200
    assert client.get(f"{P}/documents/{doc['id']}").json()["trashed_at"] is None
    assert client.get(f"{P}/folders/{grand['id']}/path").json()[0]["id"] == root["id"]

    # Moving a document into a missing folder fails.
    assert client.patch(f"{P}/documents/{doc['id']}", json={"folder_id": str(uuid.uuid4())}).status_code == 404
    assert client.patch(f"{P}/documents/{doc['id']}", json={"folder_id": None}).json()["folder_id"] is None


def test_trash_restore_and_purge(client):
    doc = _import(client, name="trash-me.pdf")
    keep = _import(client, name="trash-keep.pdf")
    path = service.document_path(_load(doc["id"]))
    assert path.exists()

    assert client.delete(f"{P}/documents/{doc['id']}").json()["trashed_at"]
    ids = [d["id"] for d in client.get(f"{P}/documents").json()["items"]]
    assert doc["id"] not in ids
    trash = [d["id"] for d in client.get(f"{P}/documents", params={"trashed": True}).json()["items"]]
    assert doc["id"] in trash
    assert client.post(f"{P}/documents/{doc['id']}/restore").json()["trashed_at"] is None

    client.delete(f"{P}/documents/{doc['id']}")
    client.delete(f"{P}/documents/{keep['id']}")
    with session_scope() as s:
        s.get(LibraryDocument, doc["id"]).trashed_at = utcnow() - timedelta(days=31)
        s.get(LibraryDocument, keep["id"]).trashed_at = utcnow() - timedelta(days=2)
    with session_scope() as s:
        assert service.purge_trash(s) >= 1
    assert client.get(f"{P}/documents/{doc['id']}").status_code == 404
    assert not path.exists()
    with session_scope() as s:
        assert s.query(LibraryVersion).filter(LibraryVersion.doc_id == doc["id"]).count() == 0
    assert client.get(f"{P}/documents/{keep['id']}").status_code == 200

    gone = _import(client, name="perm.pdf")
    assert client.delete(f"{P}/documents/{gone['id']}/permanent").status_code == 200
    assert client.get(f"{P}/documents/{gone['id']}").status_code == 404

    assert client.post(f"{P}/trash/empty").status_code == 200
    assert client.get(f"{P}/documents/{keep['id']}").status_code == 404
    assert client.get(f"{P}/documents", params={"trashed": True}).json()["total"] == 0


def test_bulk_actions(client):
    folder = client.post(f"{P}/folders", json={"name": f"Bulk {uuid.uuid4().hex[:6]}"}).json()
    a, b = _import(client, name="bulk-a.pdf"), _import(client, name="bulk-b.pdf")
    ids = [a["id"], b["id"], "nope"]
    r = client.post(f"{P}/documents/bulk", json={"ids": ids, "action": "move", "folder_id": folder["id"]})
    assert r.status_code == 200 and r.json()["updated"] == 2 and r.json()["missing"] == ["nope"]
    assert client.get(f"{P}/documents", params={"folder_id": folder["id"]}).json()["total"] == 2
    client.post(f"{P}/documents/bulk", json={"ids": ids[:2], "action": "star"})
    assert client.get(f"{P}/documents/{a['id']}").json()["starred"]
    client.post(f"{P}/documents/bulk", json={"ids": ids[:2], "action": "trash"})
    assert client.get(f"{P}/documents/{b['id']}").json()["trashed_at"]
    client.post(f"{P}/documents/bulk", json={"ids": ids[:1], "action": "restore"})
    assert client.get(f"{P}/documents/{a['id']}").json()["trashed_at"] is None
    r = client.post(f"{P}/documents/bulk", json={"ids": ids[:2], "action": "delete"})
    assert r.json()["updated"] == 2
    assert client.get(f"{P}/documents/{a['id']}").status_code == 404
    assert client.post(f"{P}/documents/bulk", json={"ids": ids, "action": "explode"}).status_code == 422


def test_service_api_and_owner_isolation(client):
    with session_scope() as s:
        forged = service.import_bytes(s, "other-owner", make_pdf(1), "secret.pdf", "application/pdf", source="esign")
        forged_id = forged.id
        ver = service.add_version(s, "other-owner", forged_id, make_pdf(2), "tool:compress", "smaller")
        assert ver.version == 2
        sf = service.materialize(service.get_document(s, "other-owner", forged_id))
        assert sf.fs_path.read_bytes() == service.document_path(forged).read_bytes()
        assert service.owner_dir("other-owner") != service.owner_dir("local")
    # The local owner (accounts disabled) cannot see or touch it.
    assert client.get(f"{P}/documents/{forged_id}").status_code == 404
    assert client.post(f"{P}/documents/{forged_id}/open").status_code == 404
    assert client.delete(f"{P}/documents/{forged_id}").status_code == 404
    assert forged_id not in [d["id"] for d in client.get(f"{P}/documents", params={"page_size": 200}).json()["items"]]
    r = client.post(f"{P}/documents/bulk", json={"ids": [forged_id], "action": "trash"})
    assert r.json()["missing"] == [forged_id]
    assert client.get(f"{P}/documents/not-a-uuid").status_code == 404


def test_accounts_require_login_and_isolate(aclient):
    assert aclient.get(f"{P}/documents").status_code == 401
    signup(aclient, email="ada@example.com", name="Ada")
    doc = _import(aclient, name="ada.pdf")
    folder = aclient.post(f"{P}/folders", json={"name": "Ada"}).json()
    signup(aclient, email="eve@example.com", name="Eve")
    assert aclient.get(f"{P}/documents/{doc['id']}").status_code == 404
    assert aclient.get(f"{P}/documents").json()["total"] == 0
    assert aclient.get(f"{P}/folders/{folder['id']}/path").status_code == 404
    assert aclient.patch(f"{P}/folders/{folder['id']}", json={"name": "pwn"}).status_code == 404
    f = upload(aclient, make_pdf(1), "eve.pdf")
    r = aclient.post(f"{P}/documents/import", json={"file_id": f["file_id"], "folder_id": folder["id"]})
    assert r.status_code == 404


def _load(doc_id: str) -> LibraryDocument:
    with session_scope() as s:
        d = s.get(LibraryDocument, doc_id)
        s.expunge(d)
        return d


# ---- review fixes -------------------------------------------------------------------------------


def test_quota_reservation_blocks_concurrent_writes(client, monkeypatch):
    monkeypatch.setattr(lib, "backend_name", lambda mode: "supabase")  # per-plan quotas budget the cloud
    """Two open sessions cannot both pass the quota check against the same committed total."""
    from fastapi import HTTPException

    monkeypatch.setattr(lib.library_settings, "quota_free_mb", 1)
    owner = f"race-{uuid.uuid4().hex}"
    blob = b"%PDF-1.4\n" + b"0" * (600 * 1024)
    import app.db as dbm

    a, b = dbm._Session(), dbm._Session()
    try:
        service.import_bytes(a, owner, blob, "a.pdf", "application/pdf", tier="free")  # reserved, uncommitted
        with pytest.raises(HTTPException) as e:
            service.import_bytes(b, owner, blob, "b.pdf", "application/pdf", tier="free")
        assert e.value.status_code == 413 and e.value.detail["code"] == "quota_exceeded"
        a.rollback()  # releases a's reservation
        assert lib._reserved.get(owner, 0) == 0
        service.import_bytes(b, owner, blob, "b.pdf", "application/pdf", tier="free")
        b.commit()
        assert lib._reserved.get(owner, 0) == 0
    finally:
        a.close()
        b.close()
    with session_scope() as s:
        assert service.usage(s, owner, "free")["documents"] == 1
        # one session may write several documents; its own flushed rows are not double counted
        monkeypatch.setattr(lib.library_settings, "quota_free_mb", 2)
        service.import_bytes(s, owner, blob, "c.pdf", "application/pdf", tier="free")
        service.import_bytes(s, owner, blob, "d.pdf", "application/pdf", tier="free")  # 1.8 of 2 MB
        with pytest.raises(HTTPException):
            service.import_bytes(s, owner, blob, "e.pdf", "application/pdf", tier="free")


def test_quota_concurrent_http_imports(client, monkeypatch):
    monkeypatch.setattr(lib, "backend_name", lambda mode: "supabase")  # per-plan quotas budget the cloud
    from concurrent.futures import ThreadPoolExecutor

    with session_scope() as s:
        used = service.bytes_used(s, "local")
    monkeypatch.setattr(lib.library_settings, "quota_max_mb", used // (1024 * 1024) + 1)
    data = make_pdf(1, text="race") + b"%" + b"0" * (700 * 1024)
    f = upload(client, data, "race.pdf")

    def go(_):
        return client.post(f"{P}/documents/import", json={"file_id": f["file_id"]}).status_code

    with ThreadPoolExecutor(4) as pool:
        codes = list(pool.map(go, range(4)))
    assert codes.count(200) <= 1 and set(codes) <= {200, 413}
    assert lib._reserved.get("local", 0) == 0


def test_search_ignores_json_syntax_and_matches_unicode_tags(client):
    doc = _import(client, name="plain-name.pdf", tags=["Überblick", "alpha"])
    for q in ("[", "]", ",", '"', '", "'):
        ids = [d["id"] for d in client.get(f"{P}/documents", params={"q": q}).json()["items"]]
        assert doc["id"] not in ids, q
    ids = [d["id"] for d in client.get(f"{P}/documents", params={"q": "überb"}).json()["items"]]
    assert doc["id"] in ids


def test_http_cannot_claim_server_provenance(client):
    f = upload(client, make_pdf(1), "p.pdf")
    for src in ("esign", "share", "copy", "restore"):
        r = client.post(f"{P}/documents/import", json={"file_id": f["file_id"], "source": src})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_source"
    doc = _import(client, source="tool:ocr")
    r = client.post(f"{P}/documents/{doc['id']}/versions", json={"file_id": f["file_id"], "source": "esign"})
    assert r.status_code == 400
    with session_scope() as s:  # the service API may still record it
        d = service.import_bytes(s, "local", make_pdf(1), "signed.pdf", "application/pdf", source="esign")
        assert s.query(LibraryVersion).filter_by(doc_id=d.id).one().source == "esign"


def test_bidi_controls_are_stripped_from_names(client):
    f = upload(client, make_pdf(1), "plain.pdf")
    body = {"file_id": f["file_id"], "name": "evil\u202egpj.pdf", "tags": ["a\u2066b"]}
    r = client.post(f"{P}/documents/import", json=body)
    doc = r.json()
    assert doc["name"] == "evilgpj.pdf" and doc["tags"] == ["ab"]
    r = client.patch(f"{P}/documents/{doc['id']}", json={"name": "x\u200f\u202dy.pdf"})
    assert r.json()["name"] == "xy.pdf"


def test_inline_download_never_serves_active_content(client):
    with session_scope() as s:
        html_doc = service.import_bytes(s, "local", b"<script>alert(1)</script>", "x.html", "text/html")
        hid = html_doc.id
    r = client.get(f"{P}/documents/{hid}/download", params={"inline": True})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/octet-stream")
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff" and "sandbox" in r.headers["content-security-policy"]
    pdf = _import(client)
    r = client.get(f"{P}/documents/{pdf['id']}/download", params={"inline": True})
    assert r.headers["content-type"] == "application/pdf" and r.headers["content-disposition"].startswith("inline")


def test_trashed_documents_are_read_only(client):
    doc = _import(client)
    folder = client.post(f"{P}/folders", json={"name": f"live-{uuid.uuid4().hex[:8]}"}).json()
    assert client.delete(f"{P}/documents/{doc['id']}").status_code == 200
    for r in (
        client.patch(f"{P}/documents/{doc['id']}", json={"folder_id": folder["id"]}),
        client.patch(f"{P}/documents/{doc['id']}", json={"starred": True}),
        client.post(f"{P}/documents/{doc['id']}/copy"),
        client.post(f"{P}/documents/{doc['id']}/open"),
    ):
        assert r.status_code == 409 and r.json()["detail"]["code"] == "trashed"
    r = client.post(f"{P}/documents/bulk", json={"ids": [doc["id"]], "action": "move", "folder_id": folder["id"]})
    assert r.json()["skipped"] == [doc["id"]] and r.json()["updated"] == 0
    got = client.get(f"{P}/documents/{doc['id']}").json()
    assert got["folder_id"] is None and got["starred"] is False
    assert client.get(f"{P}/documents/{doc['id']}/download").status_code == 200  # still downloadable
    assert client.post(f"{P}/documents/{doc['id']}/restore").status_code == 200
    assert client.patch(f"{P}/documents/{doc['id']}", json={"starred": True}).status_code == 200


def test_thumbnail_renders_without_store_copies(client):
    from app.storage import store

    doc = _import(client, make_pdf(2, text="Thumb"))
    before = {p.name for p in store.root.iterdir()}
    r = client.get(f"{P}/documents/{doc['id']}/thumbnail", params={"width": 200})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    again = client.get(f"{P}/documents/{doc['id']}/thumbnail", params={"width": 200})
    assert again.content == r.content
    assert {p.name for p in store.root.iterdir()} == before
    with session_scope() as s:
        d = service.get_document(s, "local", doc["id"])
        assert list(service.doc_dir(d).glob("thumb-v1-*.png"))
        assert service.document_path(d).name == "v1.pdf"
    with session_scope() as s:
        other = service.import_bytes(s, "local", b"hello", "n.txt", "text/plain").id
    assert client.get(f"{P}/documents/{other}/thumbnail").status_code == 415
    with session_scope() as s:
        foreign = service.import_bytes(s, f"o-{uuid.uuid4().hex}", make_pdf(1), "f.pdf", "application/pdf").id
    assert client.get(f"{P}/documents/{foreign}/thumbnail").status_code == 404


def test_local_disk_library_uses_local_quota(monkeypatch):
    # Desktop app / self-hosted: files stay on the machine, so the cloud plan quotas do not apply.
    monkeypatch.setattr(lib, "backend_name", lambda mode: "local")
    monkeypatch.setattr(lib.library_settings, "quota_free_mb", 1)
    monkeypatch.setattr(lib.library_settings, "local_quota_mb", 7)
    assert lib.service.quota_bytes(None, "someone", "free") == 7 * 1024 * 1024


def test_saves_tell_the_user_in_notifications(aclient):
    """Every library save (upload, edit save, new version) lands in the user's notifications."""
    signup(aclient, email="nina@example.com", name="Nina")
    doc = _import(aclient, name="lease.pdf", source="upload")
    items = aclient.get("/api/notifications").json()["items"]
    saved = [n for n in items if n["kind"] == "library-saved"]
    assert saved and "lease.pdf" in saved[0]["title"] and "uploaded" in saved[0]["body"]
    assert saved[0]["link"].startswith("/library")

    f = upload(aclient, make_pdf(3), "lease.pdf")
    r = aclient.post(f"{P}/documents/{doc['id']}/versions", json={"file_id": f["file_id"], "source": "save"})
    assert r.status_code == 200, r.text
    kinds = [n["kind"] for n in aclient.get("/api/notifications").json()["items"]]
    assert "library-version" in kinds

    # Uploading the same bytes again (dedupe) adds nothing and says nothing new.
    before = aclient.get("/api/notifications").json()["total"]
    same = _bytes_of(aclient, aclient.post(f"{P}/documents/{doc['id']}/open").json())
    f2 = upload(aclient, same, "lease-again.pdf")
    r = aclient.post(f"{P}/documents/import", json={"file_id": f2["file_id"], "dedupe": True})
    assert r.json()["deduplicated"] is True
    assert aclient.get("/api/notifications").json()["total"] == before
