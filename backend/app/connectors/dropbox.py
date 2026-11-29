"""Dropbox (API v2). Folder ids are Dropbox ``id:...`` values; the root folder is ``""``."""

from __future__ import annotations

import json

from .base import (
    CHUNK_SIZE,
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
)

API = "https://api.dropboxapi.com/2"
CONTENT = "https://content.dropboxapi.com/2"


def _arg(value: dict) -> str:
    # Dropbox-API-Arg must be ASCII: json.dumps escapes everything else as \uXXXX.
    return json.dumps(value, ensure_ascii=True)


class Dropbox(Provider):
    id = "dropbox"
    name = "Dropbox"
    auth_url = "https://www.dropbox.com/oauth2/authorize"
    token_url = "https://api.dropboxapi.com/oauth2/token"
    scopes = ("account_info.read", "files.metadata.read", "files.content.read", "files.content.write")
    allowed_hosts = ("dropboxapi.com", "dropbox.com", "dropboxusercontent.com")
    env_vars = ("FOLIO_DROPBOX_APP_KEY", "FOLIO_DROPBOX_APP_SECRET")
    console_url = "https://www.dropbox.com/developers/apps"
    supports_revoke = True

    @property
    def client_id(self) -> str:
        return connector_settings.dropbox_app_key

    @property
    def client_secret(self) -> str:
        return connector_settings.dropbox_app_secret

    def authorize_params(self) -> dict[str, str]:
        return {"token_access_type": "offline"}

    # Dropbox revokes with the (short-lived) access token: the caller refreshes it first.
    revoke_with_access_token = True

    def revoke(self, tokens: TokenSet) -> None:
        # A 401 means the access token expired (AuthExpired -> refresh and retry), not "revoked".
        with self.http(tokens.access_token) as h:
            h.request("POST", f"{API}/auth/token/revoke")

    # -- helpers --
    def _item(self, e: dict) -> Item:
        kind = "folder" if e.get(".tag") == "folder" else "file"
        name = str(e.get("name") or "")
        return Item(
            id=str(e.get("id") or e.get("path_lower") or ""),
            name=name,
            kind=kind,  # type: ignore[arg-type]
            mime=None,
            size=as_int(e.get("size")),
            modified=iso_time(e.get("server_modified")),
            path=e.get("path_display"),
            icon=icon_for(name, None, kind),  # type: ignore[arg-type]
        )

    @staticmethod
    def _path(folder_id: str) -> str:
        if not folder_id or folder_id in ("root", "/"):
            return ""
        return check_id(folder_id, "folder id")

    def _folder_path(self, token: str, folder_id: str) -> str:
        """The display path of a folder (uploads need a path, not an id)."""
        path = self._path(folder_id)
        if not path:
            return ""
        with self.http(token) as h:
            meta = h.json("POST", f"{API}/files/get_metadata", json_body={"path": path})
        if meta.get(".tag") != "folder":
            raise ProviderError("That Dropbox item is not a folder", 400, "not_folder")
        return str(meta.get("path_display") or meta.get("path_lower") or "")

    # -- API --
    def account(self, token: str) -> Account:
        with self.http(token) as h:
            body = h.json("POST", f"{API}/users/get_current_account")
        name = body.get("name") or {}
        return Account(str(body.get("account_id") or ""), body.get("email"), name.get("display_name"))

    def list(self, token: str, folder_id: str, page_token: str | None) -> Listing:
        with self.http(token) as h:
            if page_token:
                body = h.json("POST", f"{API}/files/list_folder/continue", json_body={"cursor": page_token})
                folder = None
            else:
                path = self._path(folder_id)
                body = h.json(
                    "POST",
                    f"{API}/files/list_folder",
                    json_body={"path": path, "limit": 200, "include_non_downloadable_files": False},
                )
                folder = None
                if path:
                    folder = self._item(h.json("POST", f"{API}/files/get_metadata", json_body={"path": path}))
        items = [self._item(e) for e in body.get("entries") or [] if isinstance(e, dict) and e.get(".tag") != "deleted"]
        items.sort(key=lambda i: (i.kind != "folder", i.name.lower()))
        return Listing(items, body.get("cursor") if body.get("has_more") else None, folder)

    def search(self, token: str, q: str, page_token: str | None) -> Listing:
        with self.http(token) as h:
            if page_token:
                body = h.json("POST", f"{API}/files/search/continue_v2", json_body={"cursor": page_token})
            else:
                body = h.json(
                    "POST",
                    f"{API}/files/search_v2",
                    json_body={"query": q, "options": {"max_results": 100, "file_status": "active"}},
                )
        items = []
        for m in body.get("matches") or []:
            meta = ((m or {}).get("metadata") or {}).get("metadata")
            if isinstance(meta, dict):
                items.append(self._item(meta))
        return Listing(items, body.get("cursor") if body.get("has_more") else None)

    def download(self, token: str, item_id: str, limit: int) -> Download:
        path = check_id(item_id)
        with self.http(token) as h:
            meta = h.json("POST", f"{API}/files/get_metadata", json_body={"path": path})
            if meta.get(".tag") != "file":
                raise ProviderError("Folders cannot be imported; open the folder and pick files", 400, "is_folder")
            size = as_int(meta.get("size"))
            if size is not None and size > limit:
                raise TooLarge(limit)
            data, _ = h.download(
                "POST", f"{CONTENT}/files/download", limit, headers={"Dropbox-API-Arg": _arg({"path": path})}
            )
        return Download(str(meta.get("name") or "document"), data, None)

    def upload(self, token: str, folder_id: str, name: str, data: bytes, conflict: str) -> Item:
        folder = self._folder_path(token, folder_id)
        commit = {
            "path": f"{folder}/{name}",
            "mode": "overwrite" if conflict == "overwrite" else "add",
            "autorename": conflict != "overwrite",
            "mute": False,
        }
        octet = {"Content-Type": "application/octet-stream"}
        with self.http(token) as h:
            if len(data) < self.session_threshold:
                out = h.json(
                    "POST", f"{CONTENT}/files/upload", content=data, headers={**octet, "Dropbox-API-Arg": _arg(commit)}
                )
                return self._item({**out, ".tag": "file"})
            first = data[:CHUNK_SIZE]
            start = h.json(
                "POST",
                f"{CONTENT}/files/upload_session/start",
                content=first,
                headers={**octet, "Dropbox-API-Arg": _arg({"close": False})},
            )
            session_id = start.get("session_id")
            if not session_id:
                raise ProviderError("Dropbox did not open an upload session")
            offset = len(first)
            while len(data) - offset > CHUNK_SIZE:
                chunk = data[offset : offset + CHUNK_SIZE]
                h.request(
                    "POST",
                    f"{CONTENT}/files/upload_session/append_v2",
                    content=chunk,
                    headers={
                        **octet,
                        "Dropbox-API-Arg": _arg({"cursor": {"session_id": session_id, "offset": offset}}),
                    },
                )
                offset += len(chunk)
            rest = data[offset:]
            out = h.json(
                "POST",
                f"{CONTENT}/files/upload_session/finish",
                content=rest,
                headers={
                    **octet,
                    "Dropbox-API-Arg": _arg({"cursor": {"session_id": session_id, "offset": offset}, "commit": commit}),
                },
            )
        return self._item({**out, ".tag": "file"})
