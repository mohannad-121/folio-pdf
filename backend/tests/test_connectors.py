"""Cloud storage connectors (app.tools.connectors + app.connectors.*) against an in-memory fake cloud.

Every provider HTTP call goes to :class:`FakeCloud` through ``httpx.MockTransport``; nothing touches
the network.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from .conftest import make_pdf, signup, upload

PROVIDERS = ("google", "dropbox", "onedrive", "box")
MB = 1024 * 1024


# ---- fake cloud -------------------------------------------------------------------------------------


def _multipart(req: httpx.Request) -> list[tuple[str, bytes]]:
    """(headers, content) of each part of a multipart body."""
    ctype = req.headers["content-type"]
    boundary = ctype.split("boundary=", 1)[1].strip('"').encode()
    out = []
    for part in req.content.split(b"--" + boundary)[1:]:
        if part.startswith(b"--"):
            break
        head, _, content = part.lstrip(b"\r\n").partition(b"\r\n\r\n")
        out.append((head.decode(), content[:-2] if content.endswith(b"\r\n") else content))
    return out


def _json(data, status: int = 200, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=data, headers=headers)


class FakeCloud:
    def __init__(self) -> None:
        self.n = 0
        self.challenges: dict[str, tuple[str, str]] = {}  # code -> (provider, challenge)
        self.access: dict[str, str] = {}  # access token -> provider
        self.refresh_tokens: dict[str, str] = {}  # refresh token -> provider
        self.refreshes: dict[str, int] = dict.fromkeys(PROVIDERS, 0)
        self.revoked: list[str] = []
        self.uploads: list[tuple[str, str, bytes, str]] = []  # provider, name, data, mode
        self.sessions: dict[str, dict] = {}
        self.requests: list[httpx.Request] = []
        self.pdf = make_pdf(2, "Cloud file")
        self.big = os.urandom(6 * MB)

    # -- tokens --
    def _issue(self, provider: str, refresh: str | None = None) -> dict:
        self.n += 1
        at = f"at-{provider}-{self.n}"
        self.access[at] = provider
        rt = refresh or f"rt-{provider}-{self.n}"
        self.refresh_tokens[rt] = provider
        return {"access_token": at, "refresh_token": rt, "expires_in": 3600, "token_type": "bearer", "scope": "x"}

    def expire_access(self) -> None:
        self.access.clear()

    def revoke_refresh(self) -> None:
        self.refresh_tokens.clear()

    def _authed(self, req: httpx.Request, provider: str) -> bool:
        auth = req.headers.get("authorization", "")
        return auth.startswith("Bearer ") and self.access.get(auth[7:]) == provider

    def _token(self, req: httpx.Request, provider: str) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        assert form["client_id"] == f"{provider}-id" and form["client_secret"] == f"{provider}-secret"
        if form["grant_type"] == "authorization_code":
            entry = self.challenges.pop(form.get("code", ""), None)
            if entry is None or entry[0] != provider:
                return _json({"error": "invalid_grant"}, 400)
            verifier = form["code_verifier"]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if challenge != entry[1]:
                return _json({"error": "invalid_grant", "error_description": "PKCE mismatch"}, 400)
            assert form["redirect_uri"].endswith(f"/api/connectors/{provider}/callback")
            if provider == "onedrive":
                assert "offline_access" in form["scope"]
            return _json(self._issue(provider))
        if form["grant_type"] == "refresh_token":
            rt = form["refresh_token"]
            if self.refresh_tokens.get(rt) != provider:
                return _json({"error": "invalid_grant"}, 400)
            self.refreshes[provider] += 1
            if provider == "box":  # Box rotates refresh tokens
                self.refresh_tokens.pop(rt)
                return _json(self._issue(provider))
            data = self._issue(provider, refresh=rt)
            if provider == "google":
                data.pop("refresh_token")  # Google does not resend it
            return _json(data)
        return _json({"error": "unsupported_grant_type"}, 400)

    # -- dispatch --
    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        host, path = req.url.host, req.url.path
        token_paths = {
            ("oauth2.googleapis.com", "/token"): "google",
            ("api.dropboxapi.com", "/oauth2/token"): "dropbox",
            ("login.microsoftonline.com", "/common/oauth2/v2.0/token"): "onedrive",
            ("api.box.com", "/oauth2/token"): "box",
        }
        if (host, path) in token_paths:
            return self._token(req, token_paths[(host, path)])
        if host == "oauth2.googleapis.com" and path == "/revoke":
            self.revoked.append("google")
            return _json({})
        if host == "api.box.com" and path == "/oauth2/revoke":
            self.revoked.append("box")
            return _json({})
        # Pre-signed download / upload URLs carry no bearer token.
        if host == "contoso.sharepoint.com":
            assert "authorization" not in req.headers
            return self._onedrive_presigned(req)
        if host == "dl.boxcloud.com":
            assert "authorization" not in req.headers
            return httpx.Response(200, content=self.pdf)
        if host.endswith("googleapis.com"):
            return self._google(req) if self._authed(req, "google") else _json({"error": {"message": "bad"}}, 401)
        if host.endswith("dropboxapi.com"):
            if path == "/2/auth/token/revoke" and self._authed(req, "dropbox"):
                self.revoked.append("dropbox")
                return _json(None)
            return self._dropbox(req) if self._authed(req, "dropbox") else _json({"error_summary": "expired"}, 401)
        if host == "graph.microsoft.com":
            return self._graph(req) if self._authed(req, "onedrive") else _json({"error": {"code": "x"}}, 401)
        if host in ("api.box.com", "upload.box.com"):
            return self._box(req) if self._authed(req, "box") else _json({"type": "error"}, 401)
        raise AssertionError(f"unexpected request {req.method} {req.url}")

    # -- Google Drive --
    def _google(self, req: httpx.Request) -> httpx.Response:
        path, params = req.url.path, req.url.params
        g_files = {
            "fold1": {"id": "fold1", "name": "Projects", "mimeType": "application/vnd.google-apps.folder"},
            "g1": {
                "id": "g1",
                "name": "report.pdf",
                "mimeType": "application/pdf",
                "size": str(len(self.pdf)),
                "modifiedTime": "2026-11-01T10:00:00.000Z",
            },
            "gdoc1": {"id": "gdoc1", "name": "Meeting notes", "mimeType": "application/vnd.google-apps.document"},
            "z1": {"id": "z1", "name": "backup.zip", "mimeType": "application/zip", "size": "10"},
        }
        if path == "/drive/v3/about":
            return _json({"user": {"emailAddress": "ada@gmail.example", "displayName": "Ada", "permissionId": "p1"}})
        if path == "/drive/v3/files" and req.method == "GET":
            q = params.get("q", "")
            if "name = 'report.pdf'" in q:
                return _json({"files": [{"id": "g1", "name": "report.pdf"}]})
            if "name contains 'report'" in q and "in parents" in q:
                return _json({"files": [{"name": "report.pdf"}, {"name": "report (2).pdf"}]})
            if " = '" in q:
                return _json({"files": []})
            if "name contains" in q:
                return _json({"files": [g_files["g1"]]})
            parent = re.search(r"'([^']+)' in parents", q).group(1)
            if parent == "root":
                return _json({"files": list(g_files.values()), "nextPageToken": "pt2"})
            return _json({"files": []})
        m = re.fullmatch(r"/drive/v3/files/([^/]+)(/export)?", path)
        if m and req.method == "GET":
            fid = m.group(1)
            if m.group(2):
                assert params["mimeType"] == "application/pdf"
                return httpx.Response(200, content=self.pdf)
            if params.get("alt") == "media":
                return httpx.Response(200, content=self.pdf)
            return _json(g_files[fid]) if fid in g_files else _json({"error": {"message": "nf"}}, 404)
        if path.startswith("/upload/drive/v3/files"):
            ut = params.get("uploadType")
            if ut == "multipart":
                parts = _multipart(req)
                meta = json.loads(parts[0][1])
                mode = "overwrite" if req.method == "PATCH" else "create"
                self.uploads.append(("google", meta["name"], parts[1][1], mode))
                return _json({"id": "new1", "name": meta["name"], "mimeType": "application/pdf", "size": "1"})
            if ut == "resumable":
                meta = json.loads(req.content)
                sid = f"s{len(self.sessions)}"
                self.sessions[sid] = {
                    "name": meta["name"],
                    "data": b"",
                    "total": int(req.headers["x-upload-content-length"]),
                }
                return httpx.Response(
                    200, headers={"Location": f"https://www.googleapis.com/upload/drive/v3/files?upload_id={sid}"}
                )
            sid = params.get("upload_id")
            if req.method == "PUT" and sid in self.sessions:
                s = self.sessions[sid]
                start, end, total = map(
                    int, re.match(r"bytes (\d+)-(\d+)/(\d+)", req.headers["content-range"]).groups()
                )
                assert start == len(s["data"]) and total == s["total"]
                s["data"] += req.content
                if end + 1 < total:
                    return httpx.Response(308, headers={"Range": f"bytes=0-{end}"})
                self.uploads.append(("google", s["name"], s["data"], "session"))
                return _json({"id": "big1", "name": s["name"], "mimeType": "application/pdf", "size": str(total)})
        raise AssertionError(f"unexpected google call {req.method} {req.url}")

    # -- Dropbox --
    def _dropbox(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        files = {
            "id:dfold": {".tag": "folder", "id": "id:dfold", "name": "Work", "path_display": "/Work"},
            "id:da1": {
                ".tag": "file",
                "id": "id:da1",
                "name": "a.pdf",
                "path_display": "/a.pdf",
                "size": len(self.pdf),
                "server_modified": "2026-10-01T09:00:00Z",
            },
            "id:dx": {".tag": "file", "id": "id:dx", "name": "movie.mp4", "path_display": "/movie.mp4", "size": 5},
        }
        body = json.loads(req.content) if req.headers.get("content-type", "").startswith("application/json") else None
        arg = json.loads(req.headers["dropbox-api-arg"]) if "dropbox-api-arg" in req.headers else None
        if path == "/2/users/get_current_account":
            return _json({"account_id": "dbid:1", "email": "ada@dropbox.example", "name": {"display_name": "Ada D"}})
        if path == "/2/files/list_folder":
            assert body["path"] == ""
            return _json({"entries": list(files.values()), "cursor": "c1", "has_more": True})
        if path == "/2/files/list_folder/continue":
            return _json({"entries": [], "cursor": "c2", "has_more": False})
        if path == "/2/files/get_metadata":
            return _json(files[body["path"]])
        if path == "/2/files/search_v2":
            return _json(
                {"matches": [{"metadata": {".tag": "metadata", "metadata": files["id:da1"]}}], "has_more": False}
            )
        if path == "/2/files/download":
            return httpx.Response(200, content=self.pdf, headers={"Dropbox-API-Result": json.dumps(files[arg["path"]])})
        if path == "/2/files/upload":
            self.uploads.append(("dropbox", arg["path"], req.content, arg["mode"]))
            return _json(
                {"id": "id:new", "name": arg["path"].rsplit("/", 1)[1], "path_display": arg["path"], "size": 1}
            )
        if path == "/2/files/upload_session/start":
            self.sessions["db"] = {"data": req.content}
            return _json({"session_id": "db"})
        if path == "/2/files/upload_session/append_v2":
            s = self.sessions[arg["cursor"]["session_id"]]
            assert arg["cursor"]["offset"] == len(s["data"])
            s["data"] += req.content
            return _json(None)
        if path == "/2/files/upload_session/finish":
            s = self.sessions[arg["cursor"]["session_id"]]
            assert arg["cursor"]["offset"] == len(s["data"])
            s["data"] += req.content
            self.uploads.append(("dropbox", arg["commit"]["path"], s["data"], "session"))
            return _json({"id": "id:big", "name": "big.pdf", "path_display": arg["commit"]["path"]})
        raise AssertionError(f"unexpected dropbox call {req.method} {req.url}")

    # -- Microsoft Graph --
    def _graph(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        item = {
            "id": "i1",
            "name": "plan.pdf",
            "size": len(self.pdf),
            "file": {"mimeType": "application/pdf"},
            "lastModifiedDateTime": "2026-09-09T09:09:09Z",
            "parentReference": {"driveId": "d1", "path": "/drive/root:"},
        }
        folder = {"id": "f1", "name": "Shared", "folder": {"childCount": 1}, "parentReference": {"driveId": "d1"}}
        if path == "/v1.0/me":
            return _json({"id": "u1", "displayName": "Ada M", "mail": "ada@contoso.example"})
        if path == "/v1.0/me/drive/root/children":
            return _json({"value": [item, folder], "@odata.nextLink": "https://graph.microsoft.com/v1.0/next?page=2"})
        if path.startswith("/v1.0/me/drive/root/search(q="):
            return _json({"value": [item]})
        if path == "/v1.0/next":
            return _json({"value": []})
        if path == "/v1.0/drives/d1/items/i1":
            return _json({**item, "@microsoft.graph.downloadUrl": self.ms_download_url})
        if path.startswith("/v1.0/me/drive/root:/") and path.endswith(":/content"):
            name = path[len("/v1.0/me/drive/root:/") : -len(":/content")]
            self.uploads.append(("onedrive", name, req.content, req.url.params["@microsoft.graph.conflictBehavior"]))
            return _json(
                {"id": "n1", "name": name, "size": len(req.content), "file": {}, "parentReference": {"driveId": "d1"}},
                201,
            )
        if path.endswith(":/createUploadSession"):
            name = path[len("/v1.0/me/drive/root:/") : -len(":/createUploadSession")]
            body = json.loads(req.content)
            self.sessions["ms"] = {"name": name, "data": b"", "mode": body["item"]["@microsoft.graph.conflictBehavior"]}
            return _json({"uploadUrl": "https://contoso.sharepoint.com/up/1"})
        raise AssertionError(f"unexpected graph call {req.method} {req.url}")

    ms_download_url = "https://contoso.sharepoint.com/dl/i1"

    def _onedrive_presigned(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.startswith("/dl/"):
            return httpx.Response(200, content=self.pdf)
        s = self.sessions["ms"]
        start, end, total = map(int, re.match(r"bytes (\d+)-(\d+)/(\d+)", req.headers["content-range"]).groups())
        assert start == len(s["data"]) and (end - start + 1) % (320 * 1024) == 0 or end + 1 == total
        s["data"] += req.content
        if end + 1 < total:
            return _json({"nextExpectedRanges": [f"{end + 1}-"]}, 202)
        self.uploads.append(("onedrive", s["name"], s["data"], "session"))
        return _json(
            {"id": "n2", "name": s["name"], "size": total, "file": {}, "parentReference": {"driveId": "d1"}}, 201
        )

    # -- Box --
    def _box(self, req: httpx.Request) -> httpx.Response:
        host, path = req.url.host, req.url.path
        entries = [
            {"type": "folder", "id": "11", "name": "Contracts"},
            {
                "type": "file",
                "id": "21",
                "name": "nda.pdf",
                "size": len(self.pdf),
                "modified_at": "2026-08-01T12:00:00-07:00",
                "path_collection": {"entries": [{"id": "0", "name": "All Files"}]},
            },
        ]
        if host == "api.box.com":
            if path == "/2.0/users/me":
                return _json({"id": "b1", "name": "Ada B", "login": "ada@box.example"})
            if path == "/2.0/folders/0/items":
                if req.url.params.get("fields") == "name":
                    return _json({"entries": [{"name": "report.pdf"}]})
                return _json({"entries": entries, "next_marker": None})
            if path == "/2.0/files/21":
                return _json(entries[1])
            if path == "/2.0/files/21/content":
                return httpx.Response(302, headers={"Location": "https://dl.boxcloud.com/d/21"})
            if path == "/2.0/search":
                return _json({"entries": entries[1:], "total_count": 1})
        if host == "upload.box.com":
            if path == "/api/2.0/files/content":
                parts = dict((re.search(r'name="([^"]+)"', h).group(1), c) for h, c in _multipart(req))
                attrs = json.loads(parts["attributes"])
                if attrs["name"] == "report.pdf":
                    return _json(
                        {
                            "type": "error",
                            "code": "item_name_in_use",
                            "context_info": {"conflicts": {"type": "file", "id": "77"}},
                        },
                        409,
                    )
                self.uploads.append(("box", attrs["name"], parts["file"], "create"))
                return _json({"entries": [{"type": "file", "id": "31", "name": attrs["name"], "size": 1}]}, 201)
            if path == "/api/2.0/files/77/content":
                parts = dict((re.search(r'name="([^"]+)"', h).group(1), c) for h, c in _multipart(req))
                self.uploads.append(("box", json.loads(parts["attributes"])["name"], parts["file"], "overwrite"))
                return _json({"entries": [{"type": "file", "id": "77", "name": "report.pdf"}]}, 201)
            if path == "/api/2.0/files/upload_sessions":
                body = json.loads(req.content)
                self.sessions["box"] = {"name": body["file_name"], "data": b"", "total": body["file_size"]}
                base = "https://upload.box.com/api/2.0/files/upload_sessions/S1"
                return _json(
                    {
                        "id": "S1",
                        "part_size": 2 * MB,
                        "session_endpoints": {"upload_part": base, "commit": base + "/commit"},
                    },
                    201,
                )
            if path == "/api/2.0/files/upload_sessions/S1" and req.method == "PUT":
                s = self.sessions["box"]
                digest = base64.b64encode(hashlib.sha1(req.content).digest()).decode()
                assert req.headers["digest"] == f"sha={digest}"
                s["data"] += req.content
                return _json({"part": {"part_id": str(len(s["data"])), "size": len(req.content)}})
            if path == "/api/2.0/files/upload_sessions/S1/commit":
                s = self.sessions["box"]
                assert len(json.loads(req.content)["parts"]) == -(-s["total"] // (2 * MB))
                self.uploads.append(("box", s["name"], s["data"], "session"))
                return _json({"entries": [{"type": "file", "id": "41", "name": s["name"], "size": s["total"]}]}, 201)
        raise AssertionError(f"unexpected box call {req.method} {req.url}")


# ---- fixtures ---------------------------------------------------------------------------------------


@pytest.fixture
def cloud(request, monkeypatch):
    """Configure all four providers against a fresh fake cloud (accounts off unless ``aclient``)."""
    from app.config import settings
    from app.connectors import base
    from app.db import session_scope
    from app.models.connectors import CloudAuthState, CloudConnection
    from app.tools import connectors as cx

    if "aclient" not in request.fixturenames:
        monkeypatch.setattr(settings, "supabase_url", "")
    monkeypatch.setattr(settings, "billing_enabled", False)
    cs = base.connector_settings
    for field_ in ("google_client", "ms_client", "box_client"):
        prov = field_.split("_")[0]
        prov = {"ms": "onedrive"}.get(prov, prov)
        monkeypatch.setattr(cs, f"{field_}_id", f"{prov}-id")
        monkeypatch.setattr(cs, f"{field_}_secret", f"{prov}-secret")
    monkeypatch.setattr(cs, "dropbox_app_key", "dropbox-id")
    monkeypatch.setattr(cs, "dropbox_app_secret", "dropbox-secret")
    monkeypatch.setattr(cs, "ms_tenant", "common")
    monkeypatch.setattr(cs, "public_api_url", "")
    monkeypatch.setattr(cs, "connector_bind_browser", True)
    monkeypatch.setattr(cs, "connector_external_flow", "auto")
    fake = FakeCloud()
    monkeypatch.setattr(base, "transport", httpx.MockTransport(fake))
    cx.callback_limiter.reset()
    cx.authorize_limiter.reset()
    cx.flows.reset()
    with session_scope() as s:
        s.query(CloudConnection).delete()
        s.query(CloudAuthState).delete()
    return fake


def connect(c: TestClient, fake: FakeCloud, provider: str) -> dict:
    r = c.get(f"/api/connectors/{provider}/authorize")
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    code = f"code-{provider}-{len(fake.challenges)}"
    fake.challenges[code] = (provider, q["code_challenge"])
    r = c.get(
        f"/api/connectors/{provider}/callback", params={"code": code, "state": q["state"]}, follow_redirects=False
    )
    assert r.status_code == 303, r.text
    assert f"connected={provider}" in r.headers["location"]
    return q


# ---- tests ------------------------------------------------------------------------------------------


def test_plan_metadata_is_merged():
    from app import plans

    assert plans.route_tool("POST", "/api/connectors/{provider}/import") == "cloud-import"
    assert plans.route_tool("POST", "/api/connectors/{provider}/export") == "cloud-export"
    assert {"cloud-import", "cloud-export"} <= set(plans.NON_TASK_TOOLS)


def test_unconfigured_providers_explain_setup(client, monkeypatch):
    from app.config import settings
    from app.connectors import base

    monkeypatch.setattr(settings, "supabase_url", "")
    for f in ("google_client_id", "dropbox_app_key", "ms_client_id", "box_client_id"):
        monkeypatch.setattr(base.connector_settings, f, "")
    r = client.get("/api/connectors/providers")
    assert r.status_code == 200
    provs = {p["id"]: p for p in r.json()["providers"]}
    assert list(provs) == list(PROVIDERS)
    for p in provs.values():
        assert p["configured"] is False and p["connected"] is False
        assert p["redirect_uri"] == f"http://testserver/api/connectors/{p['id']}/callback"
        assert p["env_vars"]
    assert "FOLIO_MS_TENANT" in provs["onedrive"]["env_vars"]
    r = client.get("/api/connectors/google/authorize")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "not_configured"
    assert client.get("/api/connectors/nope/authorize").status_code == 404


def test_public_api_url_override(client, cloud, monkeypatch):
    from app.connectors import base

    monkeypatch.setattr(base.connector_settings, "public_api_url", "https://pdf.example.com/")
    r = client.get("/api/connectors/providers")
    assert r.json()["providers"][0]["redirect_uri"] == "https://pdf.example.com/api/connectors/google/callback"


@pytest.mark.parametrize("provider", PROVIDERS)
def test_authorize_url_has_pkce_and_state(client, cloud, provider):
    r = client.get(f"/api/connectors/{provider}/authorize")
    assert r.status_code == 200
    url = r.json()["url"]
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert q["client_id"] == f"{provider}-id"
    assert q["response_type"] == "code"
    assert q["code_challenge_method"] == "S256"
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", q["code_challenge"])
    assert len(q["state"]) > 60 and q["state"].count(".") == 2
    assert q["redirect_uri"] == f"http://testserver/api/connectors/{provider}/callback"
    host = urlsplit(url).hostname
    expected = {
        "google": "accounts.google.com",
        "dropbox": "www.dropbox.com",
        "onedrive": "login.microsoftonline.com",
        "box": "account.box.com",
    }
    assert host == expected[provider]
    if provider == "google":
        assert q["access_type"] == "offline" and "drive" in q["scope"]
    if provider == "dropbox":
        assert q["token_access_type"] == "offline"
    if provider == "onedrive":
        assert "/common/" in url and "offline_access" in q["scope"] and "Files.ReadWrite.All" in q["scope"]
    assert r.cookies.get(f"folio_cx_{provider}") or client.cookies.get(f"folio_cx_{provider}")


@pytest.mark.parametrize("provider", PROVIDERS)
def test_full_flow(client, cloud, provider):
    from app.db import session_scope
    from app.models.connectors import CloudConnection

    connect(client, cloud, provider)
    provs = {p["id"]: p for p in client.get("/api/connectors/providers").json()["providers"]}
    assert provs[provider]["connected"] is True
    assert provs[provider]["account_email"].startswith("ada@")
    assert all(not p["connected"] for k, p in provs.items() if k != provider)

    # Tokens are stored encrypted, never in clear text, and never returned to the browser.
    with session_scope() as s:
        row = s.query(CloudConnection).filter_by(provider=provider).one()
        assert row.owner == "local"
        assert b"at-" not in row.token_enc and b"rt-" not in row.token_enc
    assert "at-" not in json.dumps(provs)

    # Browse: normalized items, PDFs + folders by default.
    r = client.get(f"/api/connectors/{provider}/list")
    assert r.status_code == 200, r.text
    listing = r.json()
    items = listing["items"]
    assert items and all(set(i) >= {"id", "name", "kind", "mime", "size", "modified", "path", "icon"} for i in items)
    kinds = {i["kind"] for i in items}
    assert kinds <= {"folder", "file"} and "folder" in kinds
    pdf = next(i for i in items if i["name"].endswith(".pdf"))
    assert pdf["kind"] == "file" and pdf["icon"] == "pdf" and pdf["size"] == len(cloud.pdf)
    assert pdf["modified"].endswith("Z")
    assert not any(i["name"].endswith((".zip", ".mp4")) for i in items)
    if provider in ("google", "dropbox"):
        everything = client.get(f"/api/connectors/{provider}/list", params={"filter": "all"}).json()["items"]
        assert len(everything) > len(items)
    if provider in ("google", "dropbox", "onedrive"):
        assert listing["next_page_token"]

    # Search
    r = client.get(f"/api/connectors/{provider}/search", params={"q": "report" if provider == "google" else "a"})
    assert r.status_code == 200 and r.json()["items"]

    # Import stores the provider's bytes in the upload store.
    r = client.post(f"/api/connectors/{provider}/import", json={"item_ids": [pdf["id"]]})
    assert r.status_code == 200, r.text
    files = r.json()["files"]
    assert len(files) == 1 and files[0]["name"] == pdf["name"] and files[0]["page_count"] == 2
    assert client.get(files[0]["download_url"]).content == cloud.pdf

    # Export a Folio file back (simple upload).
    out = upload(client, make_pdf(1, "Result"), "result.pdf")
    r = client.post(f"/api/connectors/{provider}/export", json={"file_id": out["file_id"], "name": "signed"})
    assert r.status_code == 200, r.text
    assert r.json()["item"]["name"].startswith("signed")
    prov, name, data, mode = cloud.uploads[-1]
    assert prov == provider and name.endswith("signed.pdf") and data == client.get(out["download_url"]).content
    assert mode in ("create", "add", "rename")


@pytest.mark.parametrize("provider", PROVIDERS)
def test_large_export_uses_session_upload(client, cloud, provider, monkeypatch):
    from app.connectors.box import Box

    monkeypatch.setattr(Box, "session_threshold", 4 * MB)  # Box's real minimum is 20 MB
    connect(client, cloud, provider)
    from app.storage import store

    sf = store.save_bytes(cloud.big, "big.pdf", "application/pdf")
    r = client.post(f"/api/connectors/{provider}/export", json={"file_id": sf.file_id})
    assert r.status_code == 200, r.text
    prov, name, data, mode = cloud.uploads[-1]
    assert (prov, mode) == (provider, "session") and name.endswith("big.pdf")
    assert data == cloud.big


def test_google_docs_are_exported_as_pdf(client, cloud):
    connect(client, cloud, "google")
    items = client.get("/api/connectors/google/list").json()["items"]
    doc = next(i for i in items if i["id"] == "gdoc1")
    assert doc["exportable"] is True and doc["icon"] == "doc"
    r = client.post("/api/connectors/google/import", json={"item_ids": ["gdoc1"]})
    assert r.status_code == 200, r.text
    f = r.json()["files"][0]
    assert f["name"] == "Meeting notes.pdf" and f["content_type"] == "application/pdf"
    assert any(req.url.path.endswith("/gdoc1/export") for req in cloud.requests)


def test_export_conflict_modes(client, cloud):
    connect(client, cloud, "google")
    connect(client, cloud, "box")
    out = upload(client, make_pdf(1), "report.pdf")
    # Google: rename picks a free numbered name; overwrite updates the existing file in place.
    r = client.post("/api/connectors/google/export", json={"file_id": out["file_id"], "conflict": "rename"})
    assert r.status_code == 200 and cloud.uploads[-1][1] == "report (3).pdf"
    r = client.post("/api/connectors/google/export", json={"file_id": out["file_id"], "conflict": "overwrite"})
    assert r.status_code == 200 and cloud.uploads[-1][1:4:2] == ("report.pdf", "overwrite")
    # Box answers 409 item_name_in_use; overwrite uploads a new version of that file.
    r = client.post("/api/connectors/box/export", json={"file_id": out["file_id"], "conflict": "overwrite"})
    assert r.status_code == 200 and cloud.uploads[-1][0::3] == ("box", "overwrite")
    r = client.post("/api/connectors/box/export", json={"file_id": out["file_id"], "conflict": "rename"})
    assert r.status_code == 200 and cloud.uploads[-1][1] == "report (2).pdf"


@pytest.mark.parametrize("provider", PROVIDERS)
def test_refresh_on_401(client, cloud, provider):
    connect(client, cloud, provider)
    cloud.expire_access()  # every issued access token is now rejected
    r = client.get(f"/api/connectors/{provider}/list")
    assert r.status_code == 200, r.text
    assert cloud.refreshes[provider] == 1
    # The refreshed token was persisted: no second refresh needed.
    assert client.get(f"/api/connectors/{provider}/list").status_code == 200
    assert cloud.refreshes[provider] == 1


@pytest.mark.parametrize("provider", ("google", "box"))
def test_refresh_before_expiry(client, cloud, provider):
    from app.db import session_scope
    from app.models.connectors import CloudConnection
    from app.tools.connectors import _load_tokens, vault

    connect(client, cloud, provider)
    with session_scope() as s:
        row = s.query(CloudConnection).filter_by(provider=provider).one()
        tokens = _load_tokens(row)
        tokens.expires_at = 1.0
        row.token_enc, row.key_id = vault.encrypt(tokens.to_json())
    assert client.get(f"/api/connectors/{provider}/list").status_code == 200
    assert cloud.refreshes[provider] == 1
    if provider == "box":  # rotated refresh token stored: a second refresh still works
        cloud.expire_access()
        assert client.get(f"/api/connectors/{provider}/list").status_code == 200
        assert cloud.refreshes[provider] == 2


def test_revoked_refresh_token_requires_reconnect(client, cloud):
    connect(client, cloud, "dropbox")
    cloud.expire_access()
    cloud.revoke_refresh()
    r = client.get("/api/connectors/dropbox/list")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "reconnect_required"
    provs = {p["id"]: p for p in client.get("/api/connectors/providers").json()["providers"]}
    assert provs["dropbox"]["connected"] and provs["dropbox"]["needs_reconnect"]
    connect(client, cloud, "dropbox")  # reconnecting clears the flag
    provs = {p["id"]: p for p in client.get("/api/connectors/providers").json()["providers"]}
    assert provs["dropbox"]["needs_reconnect"] is False


def test_state_mismatch_is_rejected(client, cloud):
    r = client.get("/api/connectors/google/authorize")
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.json()["url"]).query).items()}
    cloud.challenges["c1"] = ("google", q["code_challenge"])
    # Unknown state
    r = client.get("/api/connectors/google/callback", params={"code": "c1", "state": "x.1.y"}, follow_redirects=False)
    assert r.status_code == 400
    # Tampered signature
    nonce, exp, sig = q["state"].split(".")
    bad = f"{nonce}.{exp}.{'0' * len(sig)}"
    r = client.get("/api/connectors/google/callback", params={"code": "c1", "state": bad}, follow_redirects=False)
    assert r.status_code == 400
    # State issued for another provider
    r = client.get(
        "/api/connectors/dropbox/callback", params={"code": "c1", "state": q["state"]}, follow_redirects=False
    )
    assert r.status_code == 400
    # Missing state
    assert (
        client.get("/api/connectors/google/callback", params={"code": "c1"}, follow_redirects=False).status_code == 400
    )
    # The real state works once ...
    r = client.get(
        "/api/connectors/google/callback", params={"code": "c1", "state": q["state"]}, follow_redirects=False
    )
    assert r.status_code == 303 and "connected=google" in r.headers["location"]
    # ... and is single use.
    r = client.get(
        "/api/connectors/google/callback", params={"code": "c1", "state": q["state"]}, follow_redirects=False
    )
    assert r.status_code == 400


def test_callback_from_another_browser_is_rejected(client, cloud):
    from app.main import app

    r = client.get("/api/connectors/box/authorize")
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.json()["url"]).query).items()}
    cloud.challenges["c2"] = ("box", q["code_challenge"])
    with TestClient(app) as other:  # no state cookie
        r = other.get(
            "/api/connectors/box/callback", params={"code": "c2", "state": q["state"]}, follow_redirects=False
        )
    assert r.status_code == 400
    assert not client.get("/api/connectors/providers").json()["providers"][3]["connected"]


def test_expired_state_is_rejected(client, cloud):
    from datetime import timedelta

    from app.db import session_scope, utcnow
    from app.models.connectors import CloudAuthState

    r = client.get("/api/connectors/google/authorize")
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.json()["url"]).query).items()}
    with session_scope() as s:
        for row in s.query(CloudAuthState).all():
            row.expires_at = utcnow() - timedelta(minutes=1)
    r = client.get("/api/connectors/google/callback", params={"code": "c", "state": q["state"]}, follow_redirects=False)
    assert r.status_code == 400


def test_provider_error_redirects_back(client, cloud):
    r = client.get("/api/connectors/google/authorize")
    state = parse_qs(urlsplit(r.json()["url"]).query)["state"][0]
    r = client.get(
        "/api/connectors/google/callback", params={"error": "access_denied", "state": state}, follow_redirects=False
    )
    assert r.status_code == 303 and "error=access_denied" in r.headers["location"]
    # A bad code (PKCE mismatch at the token endpoint) is reported, not stored.
    r = client.get("/api/connectors/google/authorize")
    state = parse_qs(urlsplit(r.json()["url"]).query)["state"][0]
    cloud.challenges["c3"] = ("google", "wrong-challenge")
    r = client.get("/api/connectors/google/callback", params={"code": "c3", "state": state}, follow_redirects=False)
    assert r.status_code == 303 and "error=exchange_failed" in r.headers["location"]
    assert not client.get("/api/connectors/providers").json()["providers"][0]["connected"]


def test_return_to_must_be_this_site(client, cloud):
    r = client.get("/api/connectors/google/authorize", params={"return_to": "https://evil.example"})
    assert r.status_code == 400
    r = client.get(
        "/api/connectors/google/authorize", params={"return_to": "http://testserver", "return_path": "//evil"}
    )
    assert r.status_code == 400
    r = client.get(
        "/api/connectors/google/authorize", params={"return_to": "http://testserver", "return_path": "/tools/x"}
    )
    assert r.status_code == 200


def test_disconnect_revokes_and_deletes(client, cloud):
    for p in PROVIDERS:
        connect(client, cloud, p)
    for p in PROVIDERS:
        r = client.delete(f"/api/connectors/{p}")
        assert r.status_code == 200, r.text
        assert r.json()["revoked"] is (p != "onedrive")
    assert sorted(cloud.revoked) == ["box", "dropbox", "google"]
    assert not any(p["connected"] for p in client.get("/api/connectors/providers").json()["providers"])
    assert client.get("/api/connectors/google/list").status_code == 404
    assert client.delete("/api/connectors/google").status_code == 404


def test_import_size_cap(client, cloud, monkeypatch):
    from app.config import settings

    connect(client, cloud, "dropbox")
    monkeypatch.setattr(settings, "max_upload_bytes", 100)
    r = client.post("/api/connectors/dropbox/import", json={"item_ids": ["id:da1"]})
    assert r.status_code == 413 and r.json()["detail"]["code"] == "file_too_large"


def test_import_partial_failure_and_validation(client, cloud):
    connect(client, cloud, "dropbox")
    r = client.post("/api/connectors/dropbox/import", json={"item_ids": ["id:da1", "id:dfold"]})
    assert r.status_code == 200
    body = r.json()
    assert len(body["files"]) == 1 and body["errors"][0]["item_id"] == "id:dfold"
    assert client.post("/api/connectors/dropbox/import", json={"item_ids": []}).status_code == 422
    r = client.post("/api/connectors/dropbox/import", json={"item_ids": ["../../etc/passwd"]})
    assert r.status_code == 400


def test_import_can_save_to_library(client, cloud):
    connect(client, cloud, "box")
    r = client.post("/api/connectors/box/import", json={"item_ids": ["21"], "save_to_library": True})
    assert r.status_code == 200, r.text
    lib = r.json()["library"]
    assert lib["saved"] is True and lib["count"] == 1, lib


def test_unsafe_presigned_url_is_refused(client, cloud):
    connect(client, cloud, "onedrive")
    cloud.ms_download_url = "https://169.254.169.254/latest/meta-data"
    r = client.post("/api/connectors/onedrive/import", json={"item_ids": ["d1|i1"]})
    assert r.status_code == 502
    assert not any(req.url.host == "169.254.169.254" for req in cloud.requests)


def test_graph_page_token_must_stay_on_graph(client, cloud):
    connect(client, cloud, "onedrive")
    r = client.get("/api/connectors/onedrive/list", params={"page_token": "https://evil.example/v1.0/x"})
    assert r.status_code in (400, 502)
    r = client.get(
        "/api/connectors/onedrive/list", params={"page_token": "https://graph.microsoft.com/v1.0/next?page=2"}
    )
    assert r.status_code == 200 and r.json()["items"] == []


def test_callback_is_rate_limited(client, cloud):
    rs = [client.get("/api/connectors/google/callback", params={"state": "a.b.c"}) for _ in range(35)]
    codes = [r.status_code for r in rs]
    assert codes[0] == 400 and 429 in codes
    # A browser navigation: the limit answers with the HTML error page, not JSON.
    limited = rs[codes.index(429)]
    assert limited.headers["content-type"].startswith("text/html")
    assert "Too many sign-in attempts" in limited.text and limited.headers["retry-after"] == "60"


def test_connections_are_per_user(aclient, cloud):
    from app.main import app

    me = signup(aclient, "ada@example.com")
    connect(aclient, cloud, "google")
    provs = aclient.get("/api/connectors/providers").json()
    assert provs["providers"][0]["connected"] and provs["login_required"] is False

    with TestClient(app) as bob:
        signup(bob, "bob@example.com", "Bob")
        provs = bob.get("/api/connectors/providers").json()["providers"]
        assert not provs[0]["connected"]
        r = bob.get("/api/connectors/google/list")
        assert r.status_code == 404 and r.json()["detail"]["code"] == "not_connected"
        assert bob.post("/api/connectors/google/import", json={"item_ids": ["g1"]}).status_code == 404
        assert bob.delete("/api/connectors/google").status_code == 404

    with TestClient(app) as anon:
        assert anon.get("/api/connectors/google/list").status_code == 401
        assert anon.get("/api/connectors/google/authorize").status_code == 401
        assert anon.get("/api/connectors/providers").json()["login_required"] is True

    from app.db import session_scope
    from app.models.connectors import CloudConnection

    with session_scope() as s:
        assert s.query(CloudConnection).one().owner == me["user"]["id"]
    assert aclient.get("/api/connectors/google/list").status_code == 200


# ---- external (desktop) flow, atomic state, revoke, names ---------------------------------------------


def _state_and_code(fake: FakeCloud, url: str, provider: str, code: str) -> str:
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    fake.challenges[code] = (provider, q["code_challenge"])
    return q["state"]


@pytest.fixture
def local_client(cloud):
    """A client whose requests come from loopback, like the desktop app's window."""
    from app.main import app

    with TestClient(app, client=("127.0.0.1", 50123)) as c:
        yield c


@pytest.mark.parametrize("provider", PROVIDERS)
def test_external_flow_finishes_in_another_browser(local_client, cloud, provider):
    from app.main import app

    r = local_client.get(f"/api/connectors/{provider}/authorize", params={"mode": "external"})
    assert r.status_code == 200, r.text
    body = r.json()
    flow_id = body["flow_id"]
    assert "set-cookie" not in r.headers  # nothing to bind: consent happens in the system browser
    pending = local_client.get(f"/api/connectors/{provider}/flow/{flow_id}").json()
    assert pending == {"status": "pending", "error": None}
    state = _state_and_code(cloud, body["url"], provider, f"ext-{provider}")
    with TestClient(app, client=("127.0.0.1", 50999)) as system_browser:  # no cookies
        r = system_browser.get(
            f"/api/connectors/{provider}/callback",
            params={"code": f"ext-{provider}", "state": state},
            follow_redirects=False,
        )
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "is connected" in r.text and "go back to AM PDF Editor" in r.text
    assert local_client.get(f"/api/connectors/{provider}/flow/{flow_id}").json()["status"] == "connected"
    provs = {p["id"]: p for p in local_client.get("/api/connectors/providers").json()["providers"]}
    assert provs[provider]["connected"]
    # The state is single use in this flow too.
    r = local_client.get(f"/api/connectors/{provider}/callback", params={"code": "x", "state": state})
    assert r.status_code == 400


def test_external_flow_reports_errors(local_client, cloud):
    body = local_client.get("/api/connectors/google/authorize", params={"mode": "external"}).json()
    state = parse_qs(urlsplit(body["url"]).query)["state"][0]
    r = local_client.get("/api/connectors/google/callback", params={"error": "access_denied", "state": state})
    assert r.status_code == 400 and "Access was not granted" in r.text
    st = local_client.get(f"/api/connectors/google/flow/{body['flow_id']}").json()
    assert st == {"status": "error", "error": "access_denied"}
    # Unknown, malformed and other-provider flow ids are 404.
    assert local_client.get("/api/connectors/google/flow/" + "x" * 43).status_code == 404
    assert local_client.get("/api/connectors/google/flow/bad!id").status_code == 404
    assert local_client.get(f"/api/connectors/box/flow/{body['flow_id']}").status_code == 404


def test_external_flow_is_limited_to_the_local_machine(client, cloud, local_client, monkeypatch):
    from app.connectors import base

    # A remote (non-loopback) caller must use the cookie-bound browser flow.
    r = client.get("/api/connectors/google/authorize", params={"mode": "external"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "external_not_allowed"
    # Loopback through a reverse proxy is not the local machine either.
    r = local_client.get(
        "/api/connectors/google/authorize", params={"mode": "external"}, headers={"X-Forwarded-For": "203.0.113.9"}
    )
    assert r.status_code == 400
    monkeypatch.setattr(base.connector_settings, "connector_external_flow", "never")
    assert local_client.get("/api/connectors/google/authorize", params={"mode": "external"}).status_code == 400
    monkeypatch.setattr(base.connector_settings, "connector_external_flow", "always")
    assert client.get("/api/connectors/google/authorize", params={"mode": "external"}).status_code == 200


def test_external_flow_refused_with_accounts(aclient, cloud):
    from app.main import app

    signup(aclient, "ada@example.com")
    with TestClient(app, client=("127.0.0.1", 50124)) as local:
        local.headers.update(aclient.headers)
        r = local.get("/api/connectors/google/authorize", params={"mode": "external"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "external_not_allowed"


def test_concurrently_consumed_state_is_not_exchanged(client, cloud, monkeypatch):
    """Two callbacks with one state: only the request whose DELETE matched may exchange the code."""
    from app.db import session_scope
    from app.models.connectors import CloudAuthState
    from app.tools import connectors as cx

    r = client.get("/api/connectors/dropbox/authorize")
    state = _state_and_code(cloud, r.json()["url"], "dropbox", "race")
    real_decrypt = cx.vault.decrypt

    def racing_decrypt(token, key_id):
        out = real_decrypt(token, key_id)
        with session_scope() as s:  # the other request consumes the state first
            s.query(CloudAuthState).delete()
        return out

    monkeypatch.setattr(cx.vault, "decrypt", racing_decrypt)
    before = len(cloud.requests)
    r = client.get("/api/connectors/dropbox/callback", params={"code": "race", "state": state}, follow_redirects=False)
    assert r.status_code == 400 and "already used" in r.text
    assert len(cloud.requests) == before  # the token endpoint was never called
    assert "race" in cloud.challenges


def test_dropbox_disconnect_refreshes_before_revoking(client, cloud):
    connect(client, cloud, "dropbox")
    cloud.expire_access()  # the stored access token is dead (Dropbox tokens last ~4 hours)
    r = client.delete("/api/connectors/dropbox")
    assert r.status_code == 200 and r.json()["revoked"] is True
    assert cloud.refreshes["dropbox"] == 1 and cloud.revoked == ["dropbox"]


def test_dropbox_disconnect_does_not_claim_a_failed_revoke(client, cloud):
    connect(client, cloud, "dropbox")
    cloud.expire_access()
    cloud.revoke_refresh()  # cannot refresh: nothing was revoked at Dropbox
    r = client.delete("/api/connectors/dropbox")
    assert r.status_code == 200 and r.json() == {"ok": True, "revoked": False}
    assert cloud.revoked == []
    assert not client.get("/api/connectors/providers").json()["providers"][1]["connected"]


def test_export_name_strips_bidi_controls(client, cloud):
    from app.connectors.base import clean_filename

    assert clean_filename("a‮fdp.exe") == "afdp.exe"
    assert clean_filename("x⁦y​z\x7f") == "xyz_"
    connect(client, cloud, "dropbox")
    out = upload(client, make_pdf(1), "r.pdf")
    r = client.post(
        "/api/connectors/dropbox/export", json={"file_id": out["file_id"], "folder_id": "", "name": "a‮fdp.exe"}
    )
    assert r.status_code == 200, r.text
    assert cloud.uploads[-1][1].endswith("afdp.exe.pdf") and "‮" not in cloud.uploads[-1][1]
