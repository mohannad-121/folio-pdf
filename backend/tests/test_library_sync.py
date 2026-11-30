"""Desktop <-> account library sync (app.tools.library_sync) against a fake hosted library API.

The local engine side is the real library (SQLite, local files, owner "local"); the hosted side is
an in-memory implementation of the endpoints the sync uses, served through ``httpx.MockTransport``.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from email import policy
from email.parser import BytesParser

import httpx
import pytest

from app import db as app_db
from app.config import settings
from app.db import session_scope
from app.models.library import LibraryDocument, LibraryFolder, LibraryVersion
from app.models.library_sync import LibrarySyncLink
from app.tools import library as lib
from app.tools import library_sync as ls
from app.tools.library import service

from .conftest import make_pdf, make_token

HOSTED = "https://hosted.test"
ACCOUNT_A = "11111111-1111-4111-8111-111111111111"
ACCOUNT_B = "22222222-2222-4222-8222-222222222222"


# ---- fake hosted library -------------------------------------------------------------------------


class FakeHosted:
    """One account's cloud library, as the hosted API exposes it."""

    def __init__(self, quota: int = 500 * 1024 * 1024) -> None:
        self.docs: dict[str, dict] = {}
        self.versions: dict[str, list[bytes]] = {}
        self.folders: dict[str, dict] = {}
        self.quota = quota
        self.offline = False
        self.asleep = 0  # answer 503 this many times
        self.requests: list[str] = []
        self.tokens: set[str] = set()

    # website-side helpers
    def add_doc(self, data: bytes, name: str = "web.pdf", folder_id: str | None = None, **kw) -> dict:
        did = str(uuid.uuid4())
        self.docs[did] = {
            "id": did,
            "name": name,
            "folder_id": folder_id,
            "mime": "application/pdf",
            "size": len(data),
            "current_version": 1,
            "sha256": hashlib.sha256(data).hexdigest(),
            "starred": kw.get("starred", False),
            "tags": kw.get("tags", []),
            "trashed_at": None,
            "available": kw.get("available", True),
        }
        self.versions[did] = [data]
        return self.docs[did]

    def add_version(self, did: str, data: bytes) -> None:
        self.versions[did].append(data)
        d = self.docs[did]
        d.update(current_version=len(self.versions[did]), sha256=hashlib.sha256(data).hexdigest(), size=len(data))

    def add_folder(self, name: str, parent_id: str | None = None) -> dict:
        fid = str(uuid.uuid4())
        self.folders[fid] = {"id": fid, "name": name, "parent_id": parent_id, "trashed_at": None}
        return self.folders[fid]

    def used(self) -> int:
        return sum(len(b) for vs in self.versions.values() for b in vs)

    def live(self) -> list[dict]:
        return [d for d in self.docs.values() if not d["trashed_at"]]

    def by_name(self, name: str) -> dict:
        return next(d for d in self.docs.values() if d["name"] == name)

    # http
    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path}")
        if self.offline:
            raise httpx.ConnectError("offline", request=request)
        if self.asleep:
            self.asleep -= 1
            return httpx.Response(503, text="waking up")
        self.tokens.add(request.headers.get("authorization", ""))
        p = request.url.path.removeprefix("/api/library")
        m = request.method
        parts = p.strip("/").split("/")
        if m == "GET" and p == "/sync/manifest":
            return httpx.Response(
                200,
                json={
                    "documents": list(self.docs.values()),
                    "folders": list(self.folders.values()),
                    "usage": {"bytes_used": self.used(), "quota_bytes": self.quota},
                },
            )
        if parts[0] == "documents":
            if m == "POST" and p == "/documents/upload":
                form, files = _multipart(request)
                name, data = files["file"]
                if self.used() + len(data) > self.quota:
                    return _err(413, "quota_exceeded")
                d = self.add_doc(data, name, form.get("folder_id"))
                return httpx.Response(200, json=d)
            did = parts[1]
            d = self.docs.get(did)
            if d is None:
                return _err(404, "not_found")
            if m == "POST" and parts[2:] == ["versions", "upload"]:
                if d["trashed_at"]:
                    return _err(409, "trashed")
                _, files = _multipart(request)
                data = files["file"][1]
                if self.used() + len(data) > self.quota:
                    return _err(413, "quota_exceeded")
                self.add_version(did, data)
                return httpx.Response(200, json={"document": d})
            if m == "GET" and parts[2:] == ["download"]:
                v = int(request.url.params.get("version") or d["current_version"])
                if not d["available"]:
                    return _err(404, "file_unavailable")
                return httpx.Response(200, content=self.versions[did][v - 1])
            if m == "PATCH" and len(parts) == 2:
                if d["trashed_at"]:
                    return _err(409, "trashed")
                body = json.loads(request.content)
                if "folder_id" in body:
                    fid = body["folder_id"]
                    if fid and (fid not in self.folders or self.folders[fid]["trashed_at"]):
                        return _err(404, "folder_not_found")
                    d["folder_id"] = fid
                for k in ("name", "starred", "tags"):
                    if k in body:
                        d[k] = body[k]
                return httpx.Response(200, json=d)
            if m == "DELETE" and len(parts) == 2:
                d["trashed_at"] = d["trashed_at"] or "2026-11-30T00:00:00Z"
                return httpx.Response(200, json=d)
            if m == "POST" and parts[2:] == ["restore"]:
                d["trashed_at"] = None
                return httpx.Response(200, json=d)
        if parts[0] == "folders":
            if m == "POST" and len(parts) == 1:
                body = json.loads(request.content)
                f = self.add_folder(body["name"], body.get("parent_id"))
                return httpx.Response(200, json=f)
            f = self.folders.get(parts[1])
            if f is None:
                return _err(404, "folder_not_found")
            if m == "PATCH":
                body = json.loads(request.content)
                if "name" in body:
                    f["name"] = body["name"]
                if "parent_id" in body:
                    f["parent_id"] = body["parent_id"]
                return httpx.Response(200, json=f)
            if m == "DELETE":
                f["trashed_at"] = "2026-11-30T00:00:00Z"
                for d in self.docs.values():
                    if d["folder_id"] == f["id"] and not d["trashed_at"]:
                        d["trashed_at"] = f["trashed_at"]
                return httpx.Response(200, json={"trashed": True})
            if m == "POST" and parts[2:] == ["restore"]:
                f["trashed_at"] = None
                for d in self.docs.values():
                    if d["folder_id"] == f["id"]:
                        d["trashed_at"] = None
                return httpx.Response(200, json=f)
        return httpx.Response(404, json={"detail": f"unhandled {m} {p}"})


def _err(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"detail": {"code": code, "message": code}})


def _multipart(request: httpx.Request) -> tuple[dict, dict]:
    raw = request.read()
    msg = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + raw
    )
    form, files = {}, {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        payload = part.get_payload(decode=True)
        if filename is not None:
            files[name] = (filename, payload)
        else:
            form[name] = payload.decode()
    return form, files


class Router:
    """Serve a different fake library per signed-in account (bearer token -> account)."""

    def __init__(self) -> None:
        self.accounts: dict[str, FakeHosted] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "")[7:]
        sub = json.loads(_b64(token.split(".")[1]))["sub"]
        return self.accounts[sub].handler(request)


def _b64(s: str) -> bytes:
    import base64

    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ---- fixtures --------------------------------------------------------------------------------------


@pytest.fixture
def desk(monkeypatch, tmp_path):
    """A desktop engine (plans on, local owner) on a fresh database, talking to fake hosted libraries."""
    monkeypatch.setattr(settings, "entitlement_url", HOSTED)
    monkeypatch.setattr(settings, "supabase_url", "")
    app_db.init_db(f"sqlite:///{tmp_path.as_posix()}/desk.db")
    router = Router()
    router.accounts[ACCOUNT_A] = FakeHosted()
    router.accounts[ACCOUNT_B] = FakeHosted()
    monkeypatch.setattr(ls, "_transport", httpx.MockTransport(router.handler))
    monkeypatch.setattr(ls.worker, "autostart", False)
    ls.worker.sign_out()
    yield router
    ls.worker.sign_out()
    app_db.init_db()


def _token(sub: str = ACCOUNT_A, email: str = "ada@example.com") -> str:
    return make_token(sub, email)


def run(sub: str = ACCOUNT_A, email: str = "ada@example.com") -> ls.SyncResult:
    return ls.sync_account(sub, email, _token(sub, email))


def add_local(data: bytes | None = None, name: str = "local.pdf", folder_id: str | None = None, **kw) -> str:
    with session_scope() as s:
        d = service.import_bytes(
            s,
            "local",
            data or make_pdf(1, text=uuid.uuid4().hex),
            name,
            "application/pdf",
            folder_id,
            tags=kw.get("tags"),
        )
        d.starred = kw.get("starred", False)
        return d.id


def local(doc_id: str) -> LibraryDocument:
    with session_scope() as s:
        d = s.get(LibraryDocument, doc_id)
        if d is not None:
            s.expunge(d)
        return d


def local_by_name(name: str) -> LibraryDocument | None:
    with session_scope() as s:
        d = s.query(LibraryDocument).filter(LibraryDocument.name == name).one_or_none()
        if d is not None:
            s.expunge(d)
        return d


def local_bytes(doc_id: str, version: int | None = None) -> bytes:
    return service.document_path(local(doc_id), version).read_bytes()


def local_new_version(doc_id: str, data: bytes) -> None:
    with session_scope() as s:
        service.add_version(s, "local", doc_id, data, "save", name="x.pdf")


def link_of(local_id: str, account: str = ACCOUNT_A) -> LibrarySyncLink | None:
    with session_scope() as s:
        row = (
            s.query(LibrarySyncLink)
            .filter(LibrarySyncLink.account_id == account, LibrarySyncLink.local_id == local_id)
            .one_or_none()
        )
        if row is not None:
            s.expunge(row)
        return row


# ---- local -> cloud --------------------------------------------------------------------------------


def test_local_documents_and_folders_are_uploaded(desk):
    cloud = desk.accounts[ACCOUNT_A]
    with session_scope() as s:
        f = LibraryFolder(id=str(uuid.uuid4()), owner="local", name="Invoices")
        s.add(f)
        s.flush()
        fid = f.id
    a_bytes = make_pdf(2, text="A")
    a = add_local(a_bytes, "a.pdf", fid, starred=True, tags=["Tax"])
    b = add_local(name="b.pdf")
    res = run()
    assert res.uploaded == 2 and res.folders_created == 1 and not res.errors
    remote_a = cloud.by_name("a.pdf")
    assert cloud.versions[remote_a["id"]] == [a_bytes]
    assert remote_a["starred"] is True and remote_a["tags"] == ["Tax"]
    assert cloud.folders[remote_a["folder_id"]]["name"] == "Invoices"
    assert link_of(a).remote_id == remote_a["id"] and link_of(b) is not None
    # the bearer token is the user's own session
    assert all(t.startswith("Bearer ey") for t in cloud.tokens)

    again = run()
    assert again.uploaded == again.downloaded == again.versions_pushed == 0
    assert len(cloud.docs) == 2


def test_local_versions_are_pushed_as_versions(desk):
    cloud = desk.accounts[ACCOUNT_A]
    a = add_local(name="report.pdf")
    run()
    v2, v3 = make_pdf(1, text="v2"), make_pdf(1, text="v3")
    local_new_version(a, v2)
    local_new_version(a, v3)
    res = run()
    assert res.versions_pushed == 2 and res.conflicts == 0
    rid = link_of(a).remote_id
    assert cloud.versions[rid][1:] == [v2, v3]
    assert cloud.docs[rid]["current_version"] == 3
    assert run().versions_pushed == 0


def test_metadata_changes_propagate_to_the_cloud(desk):
    cloud = desk.accounts[ACCOUNT_A]
    a = add_local(name="draft.pdf")
    run()
    rid = link_of(a).remote_id
    with session_scope() as s:
        f = LibraryFolder(id=str(uuid.uuid4()), owner="local", name="Final")
        s.add(f)
        s.flush()
        d = s.get(LibraryDocument, a)
        d.name, d.folder_id, d.starred, d.tags = "final.pdf", f.id, True, ["done"]
    res = run()
    assert not res.errors
    r = cloud.docs[rid]
    assert r["name"] == "final.pdf" and r["starred"] and r["tags"] == ["done"]
    assert cloud.folders[r["folder_id"]]["name"] == "Final"
    # trash, then restore
    with session_scope() as s:
        lib._trash_doc(s.get(LibraryDocument, a), app_db.utcnow())
    run()
    assert cloud.docs[rid]["trashed_at"]
    with session_scope() as s:
        lib._restore_doc(s, s.get(LibraryDocument, a))
    run()
    assert cloud.docs[rid]["trashed_at"] is None


def test_permanent_local_delete_trashes_the_cloud_copy(desk):
    cloud = desk.accounts[ACCOUNT_A]
    a = add_local(name="gone.pdf")
    run()
    rid = link_of(a).remote_id
    with session_scope() as s:
        service.delete_document(s, s.get(LibraryDocument, a))
    res = run()
    assert res.trashed == 1 and cloud.docs[rid]["trashed_at"]
    assert link_of(a) is None


# ---- cloud -> local --------------------------------------------------------------------------------


def test_cloud_documents_are_downloaded(desk):
    cloud = desk.accounts[ACCOUNT_A]
    folder = cloud.add_folder("From the web")
    data = make_pdf(3, text="Web")
    r = cloud.add_doc(data, "web.pdf", folder["id"], starred=True, tags=["w"])
    cloud.add_doc(make_pdf(1), "lost.pdf", available=False)  # lost on the server: skipped
    cloud.docs[cloud.add_doc(make_pdf(1), "bin.pdf")["id"]]["trashed_at"] = "2026-01-01T00:00:00Z"
    res = run()
    assert res.downloaded == 1 and not res.errors
    d = local_by_name("web.pdf")
    assert d is not None and local_bytes(d.id) == data and d.page_count == 3
    assert d.starred and d.tags == ["w"]
    with session_scope() as s:
        assert s.get(LibraryFolder, d.folder_id).name == "From the web"
    assert local_by_name("lost.pdf") is None and local_by_name("bin.pdf") is None
    assert link_of(d.id).remote_id == r["id"]
    assert run().downloaded == 0


def test_cloud_versions_and_metadata_are_pulled(desk):
    cloud = desk.accounts[ACCOUNT_A]
    r = cloud.add_doc(make_pdf(1, text="one"), "web.pdf")
    run()
    d = local_by_name("web.pdf")
    v2, v3 = make_pdf(1, text="two"), make_pdf(1, text="three")
    cloud.add_version(r["id"], v2)
    cloud.add_version(r["id"], v3)
    folder = cloud.add_folder("Moved")
    cloud.docs[r["id"]].update(name="renamed.pdf", folder_id=folder["id"], starred=True)
    res = run()
    assert res.versions_pulled == 2 and not res.errors
    d = local(d.id)
    assert d.current_version == 3 and local_bytes(d.id) == v3 and local_bytes(d.id, 2) == v2
    assert d.name == "renamed.pdf" and d.starred
    with session_scope() as s:
        assert s.get(LibraryFolder, d.folder_id).name == "Moved"
        assert s.query(LibraryVersion).filter(LibraryVersion.doc_id == d.id).count() == 3
    # trashed on the website -> trashed here; a pull never pushes back
    cloud.docs[r["id"]]["trashed_at"] = "2026-11-30T00:00:00Z"
    run()
    assert local(d.id).trashed_at is not None
    assert run().versions_pushed == 0


def test_folder_rename_and_trash_propagate_both_ways(desk):
    cloud = desk.accounts[ACCOUNT_A]
    rf = cloud.add_folder("Shared")
    run()
    with session_scope() as s:
        lf = s.query(LibraryFolder).filter(LibraryFolder.name == "Shared").one()
        lf.name = "Shared (renamed here)"
        lid = lf.id
    run()
    assert cloud.folders[rf["id"]]["name"] == "Shared (renamed here)"
    cloud.folders[rf["id"]]["trashed_at"] = "2026-11-30T00:00:00Z"
    run()
    with session_scope() as s:
        assert s.get(LibraryFolder, lid).trashed_at is not None


def test_identical_bytes_are_linked_not_copied(desk):
    cloud = desk.accounts[ACCOUNT_A]
    data = make_pdf(1, text="same")
    cloud.add_doc(data, "Cloud name.pdf")
    a = add_local(data, "Local name.pdf")
    res = run()
    assert res.uploaded == 0 and res.downloaded == 0
    assert len(cloud.docs) == 1
    assert local(a).name == "Cloud name.pdf"  # the cloud's metadata wins


# ---- conflicts, quota, offline ---------------------------------------------------------------------


def test_conflict_keeps_both_copies(desk):
    cloud = desk.accounts[ACCOUNT_A]
    a = add_local(make_pdf(1, text="base"), "contract.pdf")
    run()
    rid = link_of(a).remote_id
    mine, theirs = make_pdf(1, text="edited here"), make_pdf(1, text="edited on the web")
    local_new_version(a, mine)
    cloud.add_version(rid, theirs)
    res = run()
    assert res.conflicts == 1 and not res.errors
    # the cloud keeps the original name and the web edit, and comes down as a document
    assert cloud.docs[rid]["name"] == "contract.pdf" and cloud.versions[rid][-1] == theirs
    web_copy = local_by_name("contract.pdf")
    assert web_copy is not None and local_bytes(web_copy.id) == theirs
    # the local edit survives as a conflict copy, here and in the cloud
    assert local(a).name == "contract (conflict copy from this computer).pdf"
    assert local_bytes(a) == mine
    up = cloud.by_name("contract (conflict copy from this computer).pdf")
    assert cloud.versions[up["id"]][-1] == mine
    # nothing was overwritten, and the next run is quiet
    nxt = run()
    assert nxt.conflicts == 0 and nxt.uploaded == 0 and nxt.downloaded == 0


def test_quota_exceeded_keeps_documents_local(desk):
    cloud = desk.accounts[ACCOUNT_A]
    small = make_pdf(1, text="fits")
    cloud.quota = len(small) + 10
    add_local(small, "fits.pdf")
    big = add_local(make_pdf(4, text="too big " * 50), "big.pdf")
    res = run()
    assert res.uploaded == 1
    assert [(x["id"], x["reason"]) for x in res.not_synced] == [(big, "quota_exceeded")]
    assert link_of(big) is None and local(big) is not None
    # the server's own 413 is handled the same way (e.g. usage changed since the manifest)
    cloud.quota = 10**9
    real = cloud.handler

    def strict(request):
        if request.url.path.endswith("/documents/upload"):
            return _err(413, "quota_exceeded")
        return real(request)

    desk.accounts[ACCOUNT_A] = type("Strict", (), {"handler": staticmethod(strict)})()
    res = run()
    assert res.not_synced and res.not_synced[0]["id"] == big and not res.errors
    desk.accounts[ACCOUNT_A] = cloud
    assert run().uploaded == 1  # room again: retried and uploaded


def test_offline_raises_and_worker_backs_off(desk):
    cloud = desk.accounts[ACCOUNT_A]
    cloud.offline = True
    with pytest.raises(ls.SyncOffline):
        run()
    now = [1000.0]
    w = ls.SyncWorker(clock=lambda: now[0])
    w.autostart = False
    w.set_session(ACCOUNT_A, "ada@example.com", _token())
    w.request(0)
    st = w.run_cycle()
    assert st["state"] == "offline" and w.next_due() == pytest.approx(1030.0)
    st = w.run_cycle()
    assert st["state"] == "offline" and w.next_due() == pytest.approx(1060.0)
    # the hosted API waking up (503) is "offline" too, not an error
    cloud.offline = False
    cloud.asleep = 1
    assert w.run_cycle()["state"] == "offline" and w.next_due() == pytest.approx(1120.0)
    add_local(name="later.pdf")
    st = w.run_cycle()
    assert st["state"] == "synced" and st["uploaded"] == 1 and w.failures == 0
    assert w.next_due() == pytest.approx(1000.0 + ls.SYNC_INTERVAL)
    # local changes are debounced
    w.local_changed()
    assert w.next_due() == pytest.approx(1000.0 + ls.DEBOUNCE)


def test_expired_session_waits_for_a_new_token(desk):
    w = ls.SyncWorker(clock=lambda: 0.0)
    w.autostart = False
    w.set_session(ACCOUNT_A, "ada@example.com", make_token(ACCOUNT_A, expires_in=-60))
    assert w.run_cycle()["state"] == "waiting"
    assert desk.accounts[ACCOUNT_A].requests == []
    w.set_session(ACCOUNT_A, "ada@example.com", _token())
    assert w.run_cycle()["state"] == "synced"


# ---- accounts ----------------------------------------------------------------------------------------


def test_switching_accounts_asks_before_uploading(desk):
    a_cloud, b_cloud = desk.accounts[ACCOUNT_A], desk.accounts[ACCOUNT_B]
    mine = add_local(name="mine.pdf")
    assert run().uploaded == 1  # first account on this machine: uploaded without asking
    a_cloud.add_doc(make_pdf(1, text="from A"), "from-a.pdf")
    run()

    res = run(ACCOUNT_B, "bob@example.com")
    assert res.uploaded == 0 and b_cloud.docs == {}
    assert sorted(res.pending) == sorted([mine, local_by_name("from-a.pdf").id])
    assert res.as_dict()["needs_confirmation"] == {"count": 2, "email": "bob@example.com"}

    # declined: never uploaded; a document created later as B is synced normally
    ls.decide(ACCOUNT_B, res.pending, upload=False)
    new_b = add_local(name="new-as-bob.pdf")
    res = run(ACCOUNT_B, "bob@example.com")
    assert res.uploaded == 1 and not res.pending
    assert [d["name"] for d in b_cloud.docs.values()] == ["new-as-bob.pdf"]
    assert link_of(new_b, ACCOUNT_B).remote_id

    # back to A: B's document is not pushed into A's library without asking either
    res = run()
    assert res.pending == [new_b] and len(a_cloud.docs) == 2
    ls.decide(ACCOUNT_A, res.pending, upload=True)
    assert run().uploaded == 1 and len(a_cloud.docs) == 3


def test_sync_api_on_the_desktop_engine(desk, client):
    r = client.get("/api/library/sync/status")
    assert r.status_code == 200 and r.json()["state"] == "signed_out"
    r = client.post("/api/library/sync/run")
    assert r.status_code == 200 and r.json()["state"] == "signed_out"


def test_sync_api_is_absent_elsewhere(client, monkeypatch):
    monkeypatch.setattr(settings, "entitlement_url", "")
    assert client.get("/api/library/sync/status").status_code == 404
    assert client.post("/api/library/sync/run").status_code == 404


def test_local_changes_schedule_a_sync(desk):
    w = ls.worker
    now = [50.0]
    w._clock = lambda: now[0]
    try:
        w.set_session(ACCOUNT_A, "ada@example.com", _token())
        add_local(name="poke.pdf")
        assert w.debounce_due == pytest.approx(50.0 + ls.DEBOUNCE)
        w.debounce_due = None
        with ls._local() as s:  # the sync's own writes do not re-trigger it
            service.import_bytes(s, "local", make_pdf(1), "internal.pdf", "application/pdf")
        assert w.debounce_due is None
    finally:
        w._clock = __import__("time").monotonic
        w.sign_out()


def test_sign_out_stops_syncing(desk):
    w = ls.SyncWorker(clock=lambda: 0.0)
    w.autostart = False
    w.set_session(ACCOUNT_A, "ada@example.com", _token())
    w.sign_out(ACCOUNT_B)  # another account's sign-out is ignored
    assert w.account_id == ACCOUNT_A
    w.sign_out(ACCOUNT_A)
    assert w.run_cycle() == {"state": "signed_out"} and w.snapshot(ACCOUNT_A) == {"state": "signed_out"}


def test_conflict_name():
    assert ls.conflict_name("a.pdf") == "a (conflict copy from this computer).pdf"
    assert ls.conflict_name("notes") == "notes (conflict copy from this computer)"
    assert len(ls.conflict_name("x" * 300 + ".pdf")) == 255


def test_merge3_prefers_the_side_that_changed():
    base = {"name": "a", "starred": False}
    merged, to_local, to_remote = ls.merge3({"name": "b", "starred": False}, {"name": "a", "starred": True}, base)
    assert merged == {"name": "b", "starred": True}
    assert to_local == {"starred": True} and to_remote == {"name": "b"}
    merged, to_local, to_remote = ls.merge3({"name": "local"}, {"name": "cloud"}, {"name": "base"})
    assert merged == {"name": "cloud"} and to_local == {"name": "cloud"} and to_remote == {}


def test_pending_documents_are_not_duplicated_from_the_new_account(desk):
    b_cloud = desk.accounts[ACCOUNT_B]
    data = make_pdf(1, text="in both accounts")
    mine = add_local(data, "shared.pdf")
    run()  # linked to A
    b_cloud.add_doc(data, "shared (B).pdf")
    res = run(ACCOUNT_B, "bob@example.com")
    assert res.pending == [mine] and res.downloaded == 0  # the bytes are already here
    ls.decide(ACCOUNT_B, res.pending, upload=True)
    res = run(ACCOUNT_B, "bob@example.com")
    assert res.uploaded == 0 and res.downloaded == 0 and len(b_cloud.docs) == 1
    assert link_of(mine, ACCOUNT_B).remote_id == next(iter(b_cloud.docs))
