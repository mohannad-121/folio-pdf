"""Microsoft OneDrive and SharePoint document libraries (Microsoft Graph v1.0).

Ids are namespaced so one browser can walk both:

* ``""``                   - the user's OneDrive root, plus a virtual "SharePoint sites" folder
* ``sites``                - SharePoint sites the user follows (or can find)
* ``site|<site-id>``       - the document libraries (drives) of a site
* ``drive|<drive-id>``     - the root of a drive
* ``<drive-id>|<item-id>`` - a drive item (file or folder)
"""

from __future__ import annotations

from urllib.parse import quote

from .base import (
    CHUNK_SIZE,
    Account,
    Download,
    Item,
    Listing,
    Provider,
    ProviderError,
    TooLarge,
    as_int,
    check_id,
    connector_settings,
    icon_for,
    iso_time,
    read_json,
)

GRAPH = "https://graph.microsoft.com/v1.0"
SELECT = "id,name,size,lastModifiedDateTime,file,folder,package,parentReference,webUrl"


def _seg(value: str) -> str:
    return quote(check_id(value), safe="")


class OneDrive(Provider):
    id = "onedrive"
    name = "OneDrive & SharePoint"
    scopes = ("offline_access", "openid", "email", "User.Read", "Files.ReadWrite.All", "Sites.Read.All")
    # Graph, the sign-in service, and the hosts its pre-authenticated download / upload URLs live on.
    allowed_hosts = (
        "graph.microsoft.com",
        "login.microsoftonline.com",
        "sharepoint.com",
        "1drv.com",
        "1drv.ms",
        "onedrive.com",
        "live.com",
        "live.net",
        "svc.ms",
        "microsoftpersonalcontent.com",
        "files.1drv.com",
    )
    env_vars = ("FOLIO_MS_CLIENT_ID", "FOLIO_MS_CLIENT_SECRET", "FOLIO_MS_TENANT")
    console_url = "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade"

    @property
    def tenant(self) -> str:
        t = (connector_settings.ms_tenant or "common").strip()
        return check_id(t, "tenant") if t else "common"

    @property
    def auth_url(self) -> str:  # type: ignore[override]
        return f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/authorize"

    @property
    def token_url(self) -> str:  # type: ignore[override]
        return f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token"

    @property
    def client_id(self) -> str:
        return connector_settings.ms_client_id

    @property
    def client_secret(self) -> str:
        return connector_settings.ms_client_secret

    def authorize_params(self) -> dict[str, str]:
        return {"response_mode": "query", "prompt": "select_account"}

    def _token_request(self, form, previous=None):  # noqa: ANN001 - Microsoft wants the scope on every token call
        return super()._token_request({**form, "scope": " ".join(self.scopes)}, previous)

    # Graph has no per-grant token revocation (revokeSignInSessions signs the user out everywhere),
    # so disconnecting only deletes the stored tokens; users can remove the app at myapps.microsoft.com.

    # -- helpers --
    @staticmethod
    def _parse(item_id: str) -> tuple[str, str]:
        drive, sep, item = check_id(item_id).partition("|")
        if not sep or not drive or not item or drive in ("site", "drive"):
            raise ProviderError("Invalid OneDrive item id", 400, "invalid_id")
        return drive, item

    def _item(self, d: dict, drive_hint: str | None = None) -> Item:
        kind = "folder" if "folder" in d else "file"
        name = str(d.get("name") or "")
        drive = ((d.get("parentReference") or {}).get("driveId")) or drive_hint or ""
        parent_path = (d.get("parentReference") or {}).get("path") or ""
        if ":" in parent_path:
            parent_path = parent_path.split(":", 1)[1] or "/"
        mime = (d.get("file") or {}).get("mimeType")
        return Item(
            id=f"{drive}|{d.get('id')}",
            name=name,
            kind=kind,  # type: ignore[arg-type]
            mime=mime,
            size=as_int(d.get("size")) if kind == "file" else None,
            modified=iso_time(d.get("lastModifiedDateTime")),
            path=(parent_path.rstrip("/") + "/" + name) if parent_path else None,
            icon=icon_for(name, mime, kind),  # type: ignore[arg-type]
            web_url=d.get("webUrl"),
        )

    def _children_url(self, folder_id: str) -> tuple[str, str | None]:
        if not folder_id or folder_id == "root":
            return f"{GRAPH}/me/drive/root/children", None
        if folder_id.startswith("drive|"):
            drive = folder_id[6:]
            return f"{GRAPH}/drives/{_seg(drive)}/root/children", drive
        drive, item = self._parse(folder_id)
        return f"{GRAPH}/drives/{_seg(drive)}/items/{_seg(item)}/children", drive

    def _page(self, h, url: str, page_token: str | None, params: dict | None) -> dict:  # noqa: ANN001
        if page_token:
            # Graph paging hands back a full @odata.nextLink; it must stay on graph.microsoft.com.
            h.check_url(page_token)
            if not page_token.startswith(GRAPH + "/"):
                raise ProviderError("Invalid page token", 400, "invalid_page_token")
            return h.json("GET", page_token)
        return h.json("GET", url, params=params)

    # -- API --
    def account(self, token: str) -> Account:
        with self.http(token) as h:
            me = h.json("GET", f"{GRAPH}/me", params={"$select": "id,displayName,mail,userPrincipalName"})
        return Account(str(me.get("id") or ""), me.get("mail") or me.get("userPrincipalName"), me.get("displayName"))

    def list(self, token: str, folder_id: str, page_token: str | None) -> Listing:
        folder_id = folder_id or ""
        with self.http(token) as h:
            if folder_id == "sites":
                body = self._page(h, f"{GRAPH}/sites", page_token, {"search": "*", "$top": "100"})
                items = [
                    Item(
                        id=f"site|{s.get('id')}",
                        name=str(s.get("displayName") or s.get("name") or "Site"),
                        kind="folder",
                        icon="site",
                        web_url=s.get("webUrl"),
                    )
                    for s in body.get("value") or []
                    if isinstance(s, dict) and s.get("id")
                ]
                folder = Item(id="sites", name="SharePoint sites", kind="folder", icon="site")
                return Listing(items, body.get("@odata.nextLink"), None if page_token else folder)
            if folder_id.startswith("site|"):
                site = folder_id[5:]
                body = self._page(
                    h, f"{GRAPH}/sites/{_seg(site)}/drives", page_token, {"$select": "id,name,webUrl,driveType"}
                )
                items = [
                    Item(
                        id=f"drive|{d.get('id')}",
                        name=str(d.get("name") or "Documents"),
                        kind="folder",
                        icon="drive",
                        web_url=d.get("webUrl"),
                    )
                    for d in body.get("value") or []
                    if isinstance(d, dict) and d.get("id")
                ]
                folder = None
                if not page_token:
                    s = h.json("GET", f"{GRAPH}/sites/{_seg(site)}", params={"$select": "id,displayName,webUrl"})
                    folder = Item(id=folder_id, name=str(s.get("displayName") or "Site"), kind="folder", icon="site")
                return Listing(items, body.get("@odata.nextLink"), folder)
            url, drive = self._children_url(folder_id)
            body = self._page(h, url, page_token, {"$top": "200", "$select": SELECT})
            items = [self._item(d, drive) for d in body.get("value") or [] if isinstance(d, dict)]
            items.sort(key=lambda i: (i.kind != "folder", i.name.lower()))
            folder = None
            if not page_token and folder_id and not folder_id.startswith("drive|"):
                d, i = self._parse(folder_id)
                folder = self._item(
                    h.json("GET", f"{GRAPH}/drives/{_seg(d)}/items/{_seg(i)}", params={"$select": SELECT}), d
                )
            elif not folder_id and not page_token:
                items.insert(0, Item(id="sites", name="SharePoint sites", kind="folder", icon="site"))
        return Listing(items, body.get("@odata.nextLink"), folder)

    def search(self, token: str, q: str, page_token: str | None) -> Listing:
        expr = q.replace("'", "''")
        url = f"{GRAPH}/me/drive/root/search(q='{quote(expr, safe='')}')"
        with self.http(token) as h:
            body = self._page(h, url, page_token, {"$top": "100", "$select": SELECT})
        items = [self._item(d) for d in body.get("value") or [] if isinstance(d, dict)]
        return Listing(items, body.get("@odata.nextLink"))

    def download(self, token: str, item_id: str, limit: int) -> Download:
        drive, item = self._parse(item_id)
        with self.http(token) as h:
            meta = h.json("GET", f"{GRAPH}/drives/{_seg(drive)}/items/{_seg(item)}")
            if "folder" in meta or "file" not in meta:
                raise ProviderError("Folders cannot be imported; open the folder and pick files", 400, "is_folder")
            size = as_int(meta.get("size"))
            if size is not None and size > limit:
                raise TooLarge(limit)
            pre = meta.get("@microsoft.graph.downloadUrl")
            if isinstance(pre, str) and pre:
                data, _ = h.download("GET", pre, limit, auth=False)  # pre-authenticated, short-lived
            else:
                data, _ = h.download("GET", f"{GRAPH}/drives/{_seg(drive)}/items/{_seg(item)}/content", limit)
        return Download(str(meta.get("name") or "document"), data, (meta.get("file") or {}).get("mimeType"))

    def _parent_base(self, folder_id: str) -> tuple[str, str | None]:
        """Graph path addressing the destination folder (``.../items/{id}`` or ``.../root``)."""
        if not folder_id or folder_id == "root":
            return f"{GRAPH}/me/drive/root", None
        if folder_id in ("sites",) or folder_id.startswith("site|"):
            raise ProviderError("Pick a document library or folder to save into", 400, "not_folder")
        if folder_id.startswith("drive|"):
            drive = folder_id[6:]
            return f"{GRAPH}/drives/{_seg(drive)}/root", drive
        drive, item = self._parse(folder_id)
        return f"{GRAPH}/drives/{_seg(drive)}/items/{_seg(item)}", drive

    def upload(self, token: str, folder_id: str, name: str, data: bytes, conflict: str) -> Item:
        base, drive = self._parent_base(folder_id)
        behavior = "replace" if conflict == "overwrite" else "rename"
        target = f"{base}:/{quote(name, safe='')}:"
        with self.http(token) as h:
            if len(data) < self.session_threshold:
                out = h.json(
                    "PUT",
                    f"{target}/content",
                    params={"@microsoft.graph.conflictBehavior": behavior},
                    content=data,
                    headers={"Content-Type": "application/octet-stream"},
                )
                return self._item(out, drive)
            session = h.json(
                "POST",
                f"{target}/createUploadSession",
                json_body={"item": {"@microsoft.graph.conflictBehavior": behavior, "name": name}},
            )
            upload_url = session.get("uploadUrl")
            if not isinstance(upload_url, str) or not upload_url:
                raise ProviderError("OneDrive did not open an upload session")
            total = len(data)
            offset = 0
            # Fragments must be multiples of 320 KiB (CHUNK_SIZE is); the upload URL is pre-authenticated.
            while offset < total:
                chunk = data[offset : offset + CHUNK_SIZE]
                end = offset + len(chunk) - 1
                resp = h.request(
                    "PUT",
                    upload_url,
                    auth=False,
                    content=chunk,
                    headers={
                        "Content-Range": f"bytes {offset}-{end}/{total}",
                        "Content-Type": "application/octet-stream",
                    },
                )
                if resp.status_code in (200, 201):
                    return self._item(read_json(resp), drive)
                body = read_json(resp)
                ranges = body.get("nextExpectedRanges") or []
                offset = int(str(ranges[0]).split("-", 1)[0]) if ranges else end + 1
        raise ProviderError("OneDrive did not confirm the upload")
