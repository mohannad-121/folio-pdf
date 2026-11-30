"""Cloud storage for the Document Library (Supabase Storage), against a fake Storage API.

Nothing here talks to a real Supabase project: every request goes through ``httpx.MockTransport``.
"""

from __future__ import annotations

import io
import json
import shutil
import uuid

import httpx
import pytest

from app import auth, library_storage
from app.config import settings
from app.db import session_scope
from app.models.library import LibraryDocument
from app.models.library_sync import LibraryMissingFile
from app.tools import library as lib
from app.tools.library import service

from .conftest import make_pdf, signup

P = "/api/library"
BUCKET = "am-library"
SECRET = "sb_secret_test_only"


class FakeStorage:
    """In-memory Supabase Storage: buckets, objects, list, delete."""

    def __init__(self, bucket_exists: bool = False, public: bool = False) -> None:
        self.buckets: dict[str, dict] = {BUCKET: {"id": BUCKET, "public": public}} if bucket_exists else {}
        self.objects: dict[str, bytes] = {}  # "<bucket>/<key>" -> bytes
        self.calls: list[tuple[str, str]] = []
        self.down = False
        self.max_object = None
        self.headers_seen: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("storage down", request=request)
        path = request.url.path
        assert path.startswith("/storage/v1/"), path
        path = path[len("/storage/v1") :]
        self.calls.append((request.method, path))
        self.headers_seen.append(dict(request.headers))
        if request.headers.get("apikey") != SECRET:
            return httpx.Response(401, json={"statusCode": "401", "error": "Unauthorized"})
        m = request.method
        if path.startswith("/bucket"):
            parts = path.strip("/").split("/")
            if m == "GET" and len(parts) == 2:
                b = self.buckets.get(parts[1])
                if b is None:
                    return httpx.Response(400, json={"statusCode": "404", "error": "Bucket not found"})
                return httpx.Response(200, json=b)
            if m == "POST" and len(parts) == 1:
                body = json.loads(request.content)
                if body["id"] in self.buckets:
                    return httpx.Response(409, json={"statusCode": "409", "error": "Duplicate"})
                self.buckets[body["id"]] = {"id": body["id"], "public": body.get("public", False)}
                return httpx.Response(200, json={"name": body["id"]})
            if m == "PUT" and len(parts) == 2:
                self.buckets[parts[1]]["public"] = json.loads(request.content).get("public", False)
                return httpx.Response(200, json={"message": "ok"})
        if path.startswith("/object/list/"):
            bucket = path.split("/")[3]
            body = json.loads(request.content)
            prefix = body["prefix"].rstrip("/") + "/"
            seen: dict[str, dict] = {}
            for k in sorted(self.objects):
                b, key = k.split("/", 1)
                if b != bucket or not key.startswith(prefix):
                    continue
                rest = key[len(prefix) :]
                head = rest.split("/", 1)[0]
                if "/" in rest:
                    seen.setdefault(head, {"name": head, "id": None})
                else:
                    seen[head] = {"name": head, "id": str(uuid.uuid4()), "metadata": {"size": len(self.objects[k])}}
            items = list(seen.values())[body.get("offset", 0) :][: body.get("limit", 100)]
            return httpx.Response(200, json=items)
        if path.startswith("/object/"):
            rest = path[len("/object/") :]
            bucket, _, key = rest.partition("/")
            if bucket not in self.buckets:
                return httpx.Response(400, json={"statusCode": "404", "error": "Bucket not found"})
            if m == "DELETE" and not key:
                for k in json.loads(request.content)["prefixes"]:
                    self.objects.pop(f"{bucket}/{k}", None)
                return httpx.Response(200, json=[])
            full = f"{bucket}/{key}"
            if m == "POST":
                data = request.read()
                if self.max_object is not None and len(data) > self.max_object:
                    return httpx.Response(
                        400,
                        json={
                            "statusCode": "413",
                            "error": "Payload too large",
                            "message": "The object exceeded the maximum allowed size",
                        },
                    )
                self.objects[full] = data
                return httpx.Response(200, json={"Key": full})
            if m == "GET":
                if full not in self.objects:
                    return httpx.Response(
                        400, json={"statusCode": "404", "error": "not_found", "message": "Object not found"}
                    )
                return httpx.Response(200, content=self.objects[full])
        return httpx.Response(404, json={"error": f"unhandled {m} {path}"})

    def keys(self) -> list[str]:
        return sorted(k.split("/", 1)[1] for k in self.objects)


@pytest.fixture
def fake_storage(monkeypatch):
    fake = FakeStorage()
    monkeypatch.setattr(library_storage, "_transport", httpx.MockTransport(fake.handler))
    library_storage.reset()
    yield fake
    library_storage.reset()


def _store(base="https://proj.supabase.co"):
    return library_storage.SupabaseStorage(base, SECRET, BUCKET)


# ---- the client -------------------------------------------------------------------------------


def test_bucket_is_created_private_on_first_use(fake_storage, tmp_path):
    s = _store()
    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF-1.4 one")
    key = f"{'a' * 32}/{uuid.uuid4()}/v1.pdf"
    s.upload(key, f, "application/pdf")
    assert fake_storage.buckets[BUCKET]["public"] is False
    assert fake_storage.objects[f"{BUCKET}/{key}"] == b"%PDF-1.4 one"
    # the secret key travels in the apikey header only (new-style keys are not JWTs)
    assert all("authorization" not in h for h in fake_storage.headers_seen)
    # second upload does not re-check the bucket
    n = len(fake_storage.calls)
    s.upload(key.replace("v1", "v2"), f, "application/pdf")
    assert len(fake_storage.calls) == n + 1


def test_public_bucket_is_made_private(monkeypatch, tmp_path):
    fake = FakeStorage(bucket_exists=True, public=True)
    monkeypatch.setattr(library_storage, "_transport", httpx.MockTransport(fake.handler))
    s = _store()
    s.ensure_bucket()
    assert fake.buckets[BUCKET]["public"] is False


def test_download_list_delete(fake_storage, tmp_path):
    s = _store()
    doc = str(uuid.uuid4())
    prefix = f"{'b' * 32}/{doc}"
    src = tmp_path / "x.bin"
    src.write_bytes(b"hello")
    s.upload(f"{prefix}/v1.pdf", src)
    s.upload(f"{prefix}/v2.pdf", src)
    assert sorted(i["name"] for i in s.list(prefix)) == ["v1.pdf", "v2.pdf"]
    assert [i["name"] for i in s.list("b" * 32)] == [doc]
    out = tmp_path / "dl" / "v1.pdf"
    s.download(f"{prefix}/v1.pdf", out)
    assert out.read_bytes() == b"hello"
    with pytest.raises(library_storage.ObjectNotFound):
        s.download(f"{prefix}/v9.pdf", tmp_path / "nope.pdf")
    assert not (tmp_path / "nope.pdf").exists()
    s.delete_prefix(prefix)
    assert fake_storage.keys() == []


def test_keys_never_contain_user_text(fake_storage, tmp_path):
    s = _store()
    src = tmp_path / "x.bin"
    src.write_bytes(b"x")
    for bad in ("../etc/passwd", f"{'a' * 32}/../v1.pdf", f"{'a' * 32}/{uuid.uuid4()}/My File.pdf", "x/y/z"):
        with pytest.raises(ValueError):
            s.upload(bad, src)
    with pytest.raises(ValueError):
        s.list("../")


def test_storage_unreachable_raises_storage_error(fake_storage, tmp_path):
    fake_storage.down = True
    src = tmp_path / "x.bin"
    src.write_bytes(b"x")
    with pytest.raises(library_storage.StorageError):
        _store().upload(f"{'a' * 32}/{uuid.uuid4()}/v1.pdf", src)


def test_backend_selection(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "https://proj.supabase.co")
    monkeypatch.setattr(settings, "supabase_secret_key", "")
    assert library_storage.backend_name("auto") == "local"
    assert library_storage.backend_name("supabase") == "local"  # no secret key: refuse, stay local
    monkeypatch.setattr(settings, "supabase_secret_key", SECRET)
    assert library_storage.backend_name("") == "supabase"
    assert library_storage.backend_name("auto") == "supabase"
    assert library_storage.backend_name("local") == "local"
    monkeypatch.setattr(settings, "entitlement_url", "https://hosted.test")  # desktop engine: never
    assert library_storage.backend_name("auto") == "local"
    library_storage.reset()


def test_default_is_local_storage():
    # conftest switches Supabase off, so the suite runs on local storage.
    assert service.remote() is None


# ---- the library on Supabase storage ----------------------------------------------------------


@pytest.fixture
def cloud(aclient, fake_storage, monkeypatch):
    """Accounts on, library files in the fake Supabase Storage (cache wiped between steps)."""
    monkeypatch.setattr(settings, "supabase_secret_key", SECRET)
    monkeypatch.setattr(lib.library_settings, "storage", "auto")
    monkeypatch.setattr(lib, "_cleanup_inline", True)
    # MFA lookups use the Admin API once a secret key is set: answer "no factors" offline.
    auth._admin_transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"factors": []}))
    auth.reset_auth_caches()
    assert service.remote() is not None
    signup(aclient, f"cloud-{uuid.uuid4().hex[:6]}@example.com")
    yield aclient, fake_storage


def _upload(c, data: bytes, name: str = "report.pdf"):
    return c.post(f"{P}/documents/upload", files={"file": (name, io.BytesIO(data), "application/pdf")})


def _wipe_cache():
    shutil.rmtree(settings.data_dir / "library", ignore_errors=True)


def test_library_round_trip_survives_a_wiped_disk(cloud):
    c, fake = cloud
    data = make_pdf(2, text="Cloud")
    r = _upload(c, data)
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["available"] is True
    keys = fake.keys()
    assert len(keys) == 1 and keys[0].endswith(f"/{doc['id']}/v1.pdf")
    assert fake.buckets[BUCKET]["public"] is False

    _wipe_cache()  # Render restarts with an empty disk
    r = c.get(f"{P}/documents/{doc['id']}/download")
    assert r.status_code == 200 and r.content == data
    _wipe_cache()
    r = c.post(f"{P}/documents/{doc['id']}/open")
    assert r.status_code == 200, r.text
    assert c.get(r.json()["download_url"]).content == data

    # a new version goes to storage as v2; restoring v1 works from a wiped disk too
    v2 = make_pdf(1, text="Second")
    r = c.post(
        f"{P}/documents/{doc['id']}/versions/upload", files={"file": ("report.pdf", io.BytesIO(v2), "application/pdf")}
    )
    assert r.status_code == 200, r.text
    assert r.json()["document"]["current_version"] == 2
    assert len(fake.keys()) == 2
    _wipe_cache()
    r = c.post(f"{P}/documents/{doc['id']}/versions/1/restore")
    assert r.status_code == 200, r.text
    assert len(fake.keys()) == 3

    # permanent delete removes every object
    assert c.delete(f"{P}/documents/{doc['id']}").status_code == 200
    assert c.delete(f"{P}/documents/{doc['id']}/permanent").status_code == 200
    assert fake.keys() == []


def test_trash_purge_removes_objects(cloud):
    c, fake = cloud
    ids = [_upload(c, make_pdf(1, text=f"T{i}")).json()["id"] for i in range(2)]
    assert len(fake.keys()) == 2
    for i in ids:
        c.delete(f"{P}/documents/{i}")
    assert c.post(f"{P}/trash/empty").json()["deleted"] == 2
    assert fake.keys() == []


def test_owner_isolation(cloud):
    c, fake = cloud
    a = _upload(c, make_pdf(1, text="Owner A")).json()
    a_prefix = fake.keys()[0].split("/")[0]
    signup(c, f"other-{uuid.uuid4().hex[:6]}@example.com")
    b = _upload(c, make_pdf(1, text="Owner B")).json()
    prefixes = {k.split("/")[0] for k in fake.keys()}
    assert len(prefixes) == 2 and a_prefix in prefixes
    # B cannot read A's document (the API proxies every download with the owner check)
    assert c.get(f"{P}/documents/{a['id']}/download").status_code == 404
    assert c.get(f"{P}/documents/{b['id']}/download").status_code == 200


def test_quota_applies_with_cloud_storage(cloud, monkeypatch):
    c, fake = cloud
    monkeypatch.setattr(lib.library_settings, "quota_max_mb", 0)
    r = _upload(c, make_pdf(1))
    assert r.status_code == 413 and r.json()["detail"]["code"] == "quota_exceeded"
    assert fake.keys() == []


def test_storage_down_fails_cleanly(cloud):
    c, fake = cloud
    fake.down = True
    r = _upload(c, make_pdf(1, text="Down"))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "storage_unavailable"
    fake.down = False
    with session_scope() as s:
        assert not s.query(LibraryDocument).filter(LibraryDocument.name == "report.pdf").count()


def test_storage_size_limit_is_file_too_large(cloud):
    c, fake = cloud
    fake.max_object = 10
    r = _upload(c, make_pdf(1, text="Big"))
    assert r.status_code == 413 and r.json()["detail"]["code"] == "file_too_large"


def test_lost_files_are_reported_unavailable(cloud):
    c, fake = cloud
    good = _upload(c, make_pdf(1, text="Good")).json()
    lost = _upload(c, make_pdf(1, text="Lost")).json()
    # Simulate a row written to Render's ephemeral disk before cloud storage was on.
    for k in list(fake.objects):
        if lost["id"] in k:
            del fake.objects[k]
    _wipe_cache()
    r = c.post(f"{P}/documents/{lost['id']}/open")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "file_unavailable"
    items = {d["id"]: d for d in c.get(f"{P}/documents").json()["items"]}
    assert items[lost["id"]]["available"] is False and items[good["id"]]["available"] is True
    used = c.get(f"{P}/usage").json()["bytes_used"]
    assert used == good["size"]  # lost files do not take quota
    manifest = c.get(f"{P}/sync/manifest").json()
    assert {d["id"]: d["available"] for d in manifest["documents"]}[lost["id"]] is False
    # deleting it cleans up the marker
    assert c.delete(f"{P}/documents/{lost['id']}/permanent").status_code == 200
    with session_scope() as s:
        assert s.get(LibraryMissingFile, lost["id"]) is None


def test_scan_marks_documents_without_objects(cloud):
    c, fake = cloud
    keep = _upload(c, make_pdf(1, text="Keep")).json()
    gone = _upload(c, make_pdf(1, text="Gone")).json()
    fake.objects = {k: v for k, v in fake.objects.items() if gone["id"] not in k}
    from datetime import timedelta

    with session_scope() as s:
        assert service.scan_missing(s, min_age=timedelta(0)) == 1
        assert service.missing_ids(s, s.get(LibraryDocument, gone["id"]).owner) == {gone["id"]}
    with session_scope() as s:
        assert service.scan_missing(s, min_age=timedelta(0)) == 0  # already marked
    assert c.get(f"{P}/documents/{keep['id']}").json()["available"] is True
    assert c.get(f"{P}/documents/{gone['id']}").json()["available"] is False


def test_manifest_lists_documents_and_folders(cloud):
    c, _ = cloud
    f = c.post(f"{P}/folders", json={"name": "Contracts"}).json()
    d = c.post(
        f"{P}/documents/upload",
        files={"file": ("a.pdf", io.BytesIO(make_pdf(1)), "application/pdf")},
        data={"folder_id": f["id"]},
    ).json()
    c.delete(f"{P}/documents/{d['id']}")
    m = c.get(f"{P}/sync/manifest").json()
    doc = next(x for x in m["documents"] if x["id"] == d["id"])
    assert doc["trashed_at"] and doc["folder_id"] == f["id"] and doc["sha256"] == d["sha256"]
    assert any(x["id"] == f["id"] and x["name"] == "Contracts" for x in m["folders"])
    assert m["usage"]["quota_bytes"] > 0
