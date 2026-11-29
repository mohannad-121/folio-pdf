"""Google Drive (Drive API v3). Native Docs/Sheets/Slides/Drawings are exported as PDF on import."""

from __future__ import annotations

import json
import uuid
from urllib.parse import quote

from .base import (
    CHUNK_SIZE,
    PDF_MIME,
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
    split_name,
    unique_name,
)

API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
FIELDS = "id,name,mimeType,size,modifiedTime,webViewLink,parents"
#: Native Google formats that can be exported as PDF (the export endpoint caps them at 10 MB).
EXPORTABLE = {
    "application/vnd.google-apps.document",
    "application/vnd.google-apps.spreadsheet",
    "application/vnd.google-apps.presentation",
    "application/vnd.google-apps.drawing",
}
_ICON = {
    "application/vnd.google-apps.document": "doc",
    "application/vnd.google-apps.spreadsheet": "sheet",
    "application/vnd.google-apps.presentation": "slides",
    "application/vnd.google-apps.drawing": "image",
}


def _q(value: str) -> str:
    """Quote a string literal for a Drive ``q`` expression."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


class GoogleDrive(Provider):
    id = "google"
    name = "Google Drive"
    auth_url = "https://accounts.google.com/o/oauth2/v2/auth"
    token_url = "https://oauth2.googleapis.com/token"
    revoke_url = "https://oauth2.googleapis.com/revoke"
    scopes = ("openid", "email", "profile", "https://www.googleapis.com/auth/drive")
    allowed_hosts = ("googleapis.com", "accounts.google.com", "googleusercontent.com")
    env_vars = ("FOLIO_GOOGLE_CLIENT_ID", "FOLIO_GOOGLE_CLIENT_SECRET")
    console_url = "https://console.cloud.google.com/apis/credentials"
    supports_revoke = True

    @property
    def client_id(self) -> str:
        return connector_settings.google_client_id

    @property
    def client_secret(self) -> str:
        return connector_settings.google_client_secret

    def authorize_params(self) -> dict[str, str]:
        # offline + consent: Google only issues a refresh token on the first consent otherwise.
        return {"access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"}

    def revoke(self, tokens: TokenSet) -> None:
        with self.http() as h:
            h.request(
                "POST",
                self.revoke_url,
                auth=False,
                data={"token": tokens.refresh_token or tokens.access_token},
                ok=(400,),
            )

    # -- helpers --
    def _item(self, f: dict) -> Item:
        mime = f.get("mimeType") or ""
        kind = "folder" if mime == FOLDER_MIME else "file"
        name = str(f.get("name") or "Untitled")
        exportable = mime in EXPORTABLE
        return Item(
            id=str(f.get("id")),
            name=name,
            kind=kind,
            mime=mime or None,
            size=as_int(f.get("size")),
            modified=iso_time(f.get("modifiedTime")),
            path=None,
            icon=_ICON.get(mime) or icon_for(name, mime, kind),  # type: ignore[arg-type]
            web_url=f.get("webViewLink"),
            exportable=exportable,
        )

    def _files(self, token: str, q: str, page_token: str | None, order: str = "folder,name") -> Listing:
        params = {
            "q": q,
            "fields": f"nextPageToken,files({FIELDS})",
            "pageSize": "200",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
            "corpora": "allDrives",
        }
        if order:
            params["orderBy"] = order
        if page_token:
            params["pageToken"] = page_token
        with self.http(token) as h:
            body = h.json("GET", f"{API}/files", params=params)
        items = [self._item(f) for f in body.get("files") or [] if isinstance(f, dict)]
        return Listing(items, body.get("nextPageToken") or None)

    # -- API --
    def account(self, token: str) -> Account:
        with self.http(token) as h:
            body = h.json("GET", f"{API}/about", params={"fields": "user(emailAddress,displayName,permissionId)"})
        user = body.get("user") or {}
        return Account(
            str(user.get("permissionId") or user.get("emailAddress") or ""),
            user.get("emailAddress"),
            user.get("displayName"),
        )

    def list(self, token: str, folder_id: str, page_token: str | None) -> Listing:
        folder = check_id(folder_id or "root", "folder id")
        listing = self._files(token, f"{_q(folder)} in parents and trashed = false", page_token)
        if folder != "root" and not page_token:
            with self.http(token) as h:
                meta = h.json(
                    "GET",
                    f"{API}/files/{quote(folder, safe='')}",
                    params={"fields": FIELDS, "supportsAllDrives": "true"},
                )
            listing.folder = self._item(meta)
        return listing

    def search(self, token: str, q: str, page_token: str | None) -> Listing:
        return self._files(token, f"name contains {_q(q)} and trashed = false", page_token, order="")

    def download(self, token: str, item_id: str, limit: int) -> Download:
        fid = quote(check_id(item_id), safe="")
        with self.http(token) as h:
            meta = h.json("GET", f"{API}/files/{fid}", params={"fields": FIELDS, "supportsAllDrives": "true"})
            mime = meta.get("mimeType") or ""
            name = str(meta.get("name") or "document")
            if mime == FOLDER_MIME:
                raise ProviderError("Folders cannot be imported; open the folder and pick files", 400, "is_folder")
            if mime in EXPORTABLE:
                data, _ = h.download("GET", f"{API}/files/{fid}/export", limit, params={"mimeType": PDF_MIME})
                return Download(name if name.lower().endswith(".pdf") else f"{name}.pdf", data, PDF_MIME)
            if mime.startswith("application/vnd.google-apps."):
                raise ProviderError("This Google file type cannot be exported as PDF", 400, "unsupported_type")
            size = as_int(meta.get("size"))
            if size is not None and size > limit:
                raise TooLarge(limit)
            data, _ = h.download(
                "GET", f"{API}/files/{fid}", limit, params={"alt": "media", "supportsAllDrives": "true"}
            )
            return Download(name, data, mime or None)

    def _siblings(self, token: str, folder: str, name: str) -> list[dict]:
        q = f"{_q(folder)} in parents and trashed = false and name = {_q(name)}"
        with self.http(token) as h:
            body = h.json(
                "GET",
                f"{API}/files",
                params={
                    "q": q,
                    "fields": "files(id,name)",
                    "supportsAllDrives": "true",
                    "includeItemsFromAllDrives": "true",
                    "corpora": "allDrives",
                },
            )
        return [f for f in body.get("files") or [] if isinstance(f, dict)]

    def _taken_names(self, token: str, folder: str, name: str) -> list[str]:
        stem, _ = split_name(name)
        q = f"{_q(folder)} in parents and trashed = false and name contains {_q(stem)}"
        with self.http(token) as h:
            body = h.json(
                "GET",
                f"{API}/files",
                params={
                    "q": q,
                    "fields": "files(name)",
                    "pageSize": "1000",
                    "supportsAllDrives": "true",
                    "includeItemsFromAllDrives": "true",
                    "corpora": "allDrives",
                },
            )
        return [str(f.get("name")) for f in body.get("files") or [] if isinstance(f, dict)]

    def upload(self, token: str, folder_id: str, name: str, data: bytes, conflict: str) -> Item:
        folder = check_id(folder_id or "root", "folder id")
        mime = "application/pdf" if name.lower().endswith(".pdf") else "application/octet-stream"
        existing = self._siblings(token, folder, name)
        target_id: str | None = None
        if existing:
            if conflict == "overwrite":
                target_id = check_id(str(existing[0].get("id")))
            else:
                name = unique_name(name, self._taken_names(token, folder, name))
        meta: dict = {"name": name}
        if target_id is None:
            meta["parents"] = [folder]
        method = "PATCH" if target_id else "POST"
        base = f"{UPLOAD}/{quote(target_id, safe='')}" if target_id else UPLOAD
        params = {"fields": FIELDS, "supportsAllDrives": "true"}
        with self.http(token) as h:
            if len(data) < self.session_threshold:
                boundary = "folio" + uuid.uuid4().hex
                body = (
                    f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
                    + json.dumps(meta).encode()
                    + f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode()
                    + data
                    + f"\r\n--{boundary}--\r\n".encode()
                )
                out = h.json(
                    method,
                    base,
                    params={**params, "uploadType": "multipart"},
                    content=body,
                    headers={"Content-Type": f"multipart/related; boundary={boundary}"},
                )
                return self._item(out)
            # Resumable upload: open a session, then PUT the bytes in chunks with Content-Range.
            start = h.request(
                method,
                base,
                params={**params, "uploadType": "resumable"},
                json_body=meta,
                headers={"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(len(data))},
            )
            session = start.headers.get("location")
            if not session:
                raise ProviderError("Google Drive did not open an upload session")
            h.check_url(session)
            total = len(data)
            offset = 0
            while offset < total:
                chunk = data[offset : offset + CHUNK_SIZE]
                end = offset + len(chunk) - 1
                resp = h.request(
                    "PUT",
                    session,
                    auth=True,
                    content=chunk,
                    ok=(308,),
                    headers={"Content-Range": f"bytes {offset}-{end}/{total}"},
                )
                if resp.status_code == 308:
                    rng = resp.headers.get("range")  # "bytes=0-12345"
                    offset = int(rng.rsplit("-", 1)[1]) + 1 if rng else end + 1
                    continue
                return self._item(read_json(resp))
            raise ProviderError("Google Drive did not confirm the upload")
