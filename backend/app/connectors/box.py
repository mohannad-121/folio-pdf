"""Box (Content API 2.0). The root folder id is ``0``.

Box only offers chunked upload sessions for files of 20 MB and more, so smaller files always use
the single-request upload. Refresh tokens rotate: every refresh returns a new one.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time

from .base import (
    Account,
    Download,
    Item,
    Listing,
    Provider,
    ProviderError,
    TokenSet,
    TooLarge,
    as_int,
    check_id,
    connector_settings,
    icon_for,
    iso_time,
    read_json,
    unique_name,
)

API = "https://api.box.com/2.0"
UPLOAD = "https://upload.box.com/api/2.0"
FIELDS = "id,type,name,size,modified_at,path_collection,extension"
#: Box's minimum size for chunked upload sessions.
BOX_SESSION_MIN = 20 * 1024 * 1024


def _sha1_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha1(data, usedforsecurity=False).digest()).decode()


class Box(Provider):
    id = "box"
    name = "Box"
    auth_url = "https://account.box.com/api/oauth2/authorize"
    token_url = "https://api.box.com/oauth2/token"
    revoke_url = "https://api.box.com/oauth2/revoke"
    scopes = ()  # Box scopes are configured on the app in the developer console
    allowed_hosts = ("box.com", "boxcloud.com", "app.box.com")
    env_vars = ("FOLIO_BOX_CLIENT_ID", "FOLIO_BOX_CLIENT_SECRET")
    console_url = "https://app.box.com/developers/console"
    session_threshold = BOX_SESSION_MIN
    supports_revoke = True

    @property
    def client_id(self) -> str:
        return connector_settings.box_client_id

    @property
    def client_secret(self) -> str:
        return connector_settings.box_client_secret

    def revoke(self, tokens: TokenSet) -> None:
        with self.http() as h:
            h.request(
                "POST",
                self.revoke_url,
                auth=False,
                ok=(400,),
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "token": tokens.refresh_token or tokens.access_token,
                },
            )

    # -- helpers --
    def _item(self, e: dict) -> Item:
        kind = "folder" if e.get("type") == "folder" else "file"
        name = str(e.get("name") or "")
        entries = ((e.get("path_collection") or {}).get("entries")) or []
        parts = [str(p.get("name")) for p in entries if isinstance(p, dict) and str(p.get("id")) != "0"]
        path = "/" + "/".join([*parts, name]) if name else None
        return Item(
            id=str(e.get("id") or ""),
            name=name,
            kind=kind,  # type: ignore[arg-type]
            size=as_int(e.get("size")) if kind == "file" else None,
            modified=iso_time(e.get("modified_at")),
            path=path,
            icon=icon_for(name, None, kind),  # type: ignore[arg-type]
            web_url=f"https://app.box.com/{'folder' if kind == 'folder' else 'file'}/{e.get('id')}",
        )

    @staticmethod
    def _folder(folder_id: str) -> str:
        fid = folder_id or "0"
        if fid == "root":
            fid = "0"
        if not fid.isdigit():
            raise ProviderError("Invalid Box folder id", 400, "invalid_id")
        return fid

    # -- API --
    def account(self, token: str) -> Account:
        with self.http(token) as h:
            me = h.json("GET", f"{API}/users/me", params={"fields": "id,name,login"})
        return Account(str(me.get("id") or ""), me.get("login"), me.get("name"))

    def list(self, token: str, folder_id: str, page_token: str | None) -> Listing:
        fid = self._folder(folder_id)
        params = {"fields": FIELDS, "limit": "200", "usemarker": "true", "sort": "name"}
        if page_token:
            params["marker"] = check_id(page_token, "page token")
        with self.http(token) as h:
            body = h.json("GET", f"{API}/folders/{fid}/items", params=params)
            folder = None
            if fid != "0" and not page_token:
                folder = self._item(h.json("GET", f"{API}/folders/{fid}", params={"fields": FIELDS}))
        items = [
            self._item(e) for e in body.get("entries") or [] if isinstance(e, dict) and e.get("type") != "web_link"
        ]
        items.sort(key=lambda i: (i.kind != "folder", i.name.lower()))
        return Listing(items, body.get("next_marker") or None, folder)

    def search(self, token: str, q: str, page_token: str | None) -> Listing:
        offset = as_int(page_token) or 0
        with self.http(token) as h:
            body = h.json(
                "GET", f"{API}/search", params={"query": q, "fields": FIELDS, "limit": "100", "offset": str(offset)}
            )
        entries = [e for e in body.get("entries") or [] if isinstance(e, dict) and e.get("type") in ("file", "folder")]
        total = as_int(body.get("total_count")) or 0
        nxt = offset + 100
        return Listing([self._item(e) for e in entries], str(nxt) if nxt < total else None)

    def download(self, token: str, item_id: str, limit: int) -> Download:
        fid = check_id(item_id)
        if not fid.isdigit():
            raise ProviderError("Invalid Box file id", 400, "invalid_id")
        with self.http(token) as h:
            meta = h.json("GET", f"{API}/files/{fid}", params={"fields": "id,name,size"}, ok=())
            size = as_int(meta.get("size"))
            if size is not None and size > limit:
                raise TooLarge(limit)
            # /content answers 302 to a pre-signed dl.boxcloud.com URL (fetched without the token).
            data, _ = h.download("GET", f"{API}/files/{fid}/content", limit)
        return Download(str(meta.get("name") or "document"), data, None)

    def _conflict_id(self, resp_body: dict) -> str | None:
        ctx = (resp_body or {}).get("context_info") or {}
        conflicts = ctx.get("conflicts")
        if isinstance(conflicts, list):
            conflicts = conflicts[0] if conflicts else None
        if isinstance(conflicts, dict) and conflicts.get("id"):
            return str(conflicts["id"])
        return None

    def _names_in(self, token: str, fid: str) -> list[str]:
        names: list[str] = []
        marker: str | None = None
        with self.http(token) as h:
            for _ in range(20):
                params = {"fields": "name", "limit": "1000", "usemarker": "true"}
                if marker:
                    params["marker"] = marker
                body = h.json("GET", f"{API}/folders/{fid}/items", params=params)
                names += [str(e.get("name")) for e in body.get("entries") or [] if isinstance(e, dict)]
                marker = body.get("next_marker")
                if not marker:
                    break
        return names

    def _simple(self, token: str, fid: str, name: str, data: bytes, file_id: str | None) -> tuple[int, dict]:
        url = f"{UPLOAD}/files/{file_id}/content" if file_id else f"{UPLOAD}/files/content"
        attrs = {"name": name} if file_id else {"name": name, "parent": {"id": fid}}
        with self.http(token) as h:
            resp = h.request(
                "POST",
                url,
                params={"fields": FIELDS},
                ok=(409,),
                files={
                    "attributes": (None, json.dumps(attrs), "application/json"),
                    "file": (name, data, "application/octet-stream"),
                },
            )
            return resp.status_code, read_json(resp)

    def _session(self, token: str, fid: str, name: str, data: bytes, file_id: str | None) -> tuple[int, dict]:
        with self.http(token) as h:
            url = f"{UPLOAD}/files/{file_id}/upload_sessions" if file_id else f"{UPLOAD}/files/upload_sessions"
            body = {"file_size": len(data), "file_name": name}
            if not file_id:
                body["folder_id"] = fid
            resp = h.request("POST", url, json_body=body, ok=(409,))
            sess = read_json(resp)
            if resp.status_code == 409:
                return 409, sess
            part_size = as_int(sess.get("part_size")) or 8 * 1024 * 1024
            endpoints = sess.get("session_endpoints") or {}
            sid = sess.get("id")
            part_url = endpoints.get("upload_part") or f"{UPLOAD}/files/upload_sessions/{sid}"
            commit_url = endpoints.get("commit") or f"{UPLOAD}/files/upload_sessions/{sid}/commit"
            parts = []
            total = len(data)
            for offset in range(0, total, part_size):
                chunk = data[offset : offset + part_size]
                out = h.json(
                    "PUT",
                    part_url,
                    content=chunk,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Digest": f"sha={_sha1_b64(chunk)}",
                        "Content-Range": f"bytes {offset}-{offset + len(chunk) - 1}/{total}",
                    },
                )
                parts.append(out.get("part") or {})
            for _ in range(6):
                resp = h.request(
                    "POST",
                    commit_url,
                    json_body={"parts": parts},
                    ok=(202,),
                    headers={"Digest": f"sha={_sha1_b64(data)}"},
                )
                if resp.status_code != 202:
                    return resp.status_code, read_json(resp)
                time.sleep(min(5, as_int(resp.headers.get("retry-after")) or 1))
        raise ProviderError("Box did not finish processing the upload; try again shortly", 504)

    def upload(self, token: str, folder_id: str, name: str, data: bytes, conflict: str) -> Item:
        fid = self._folder(folder_id)
        send = self._session if len(data) >= self.session_threshold else self._simple
        status, body = send(token, fid, name, data, None)
        if status == 409:
            existing = self._conflict_id(body)
            if conflict == "overwrite" and existing:
                status, body = send(token, fid, name, data, check_id(existing))
            else:
                name = unique_name(name, self._names_in(token, fid))
                status, body = send(token, fid, name, data, None)
            if status == 409:
                raise ProviderError("A file with that name already exists in the Box folder", 409, "name_conflict")
        entries = body.get("entries") if isinstance(body, dict) else None
        entry = entries[0] if isinstance(entries, list) and entries else body
        return self._item({**entry, "type": "file"})
