"""Microsoft SharePoint / OneDrive (Microsoft Graph): read invoices from a folder in a document library or
OneDrive, upload approved documents to another folder.

Setup: in portal.azure.com → App registrations, add a Web app with the redirect URI shown in the app, create a
client secret, and add the delegated permissions offline_access, User.Read, Files.ReadWrite.All, Sites.Read.All.
"""
from __future__ import annotations

import urllib.parse
from datetime import datetime

from .base import IntegrationError, field
from .registry import register
from .storage import FileStoreConnector, OAuth2Mixin, storage_fields

GRAPH = "https://graph.microsoft.com/v1.0"
SMALL = 4 * 1024 * 1024


def _ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def _path(p):
    p = "/" + (p or "").strip().strip("/")
    return p


@register
class SharePoint(OAuth2Mixin, FileStoreConnector):
    id = "sharepoint"
    label = "SharePoint / OneDrive"
    vendor = "Microsoft 365"
    description = "Read invoices from a SharePoint or OneDrive folder, and upload approved documents to another."
    docs_url = "https://learn.microsoft.com/graph/api/resources/onedrive"
    oauth_scope = "offline_access User.Read Files.ReadWrite.All Sites.Read.All"
    fields = [
        field("tenant", "Tenant", default="common", help="Your tenant ID or domain (e.g. contoso.onmicrosoft.com). 'common' works for most."),
        field("client_id", "Application (client) ID", required=True),
        field("client_secret", "Client secret", "password", required=True),
        field("drive_id", "Library / drive", "select", dynamic=True, required=True, help="Your OneDrive, or a document library of a site you follow."),
    ] + storage_fields("Inbox folder", "/Invoices/Inbox", "/Invoices/Approved", "/Invoices/Processed")

    def endpoints(self):
        t = (self.ctx.config.get("tenant") or "common").strip()
        base = f"https://login.microsoftonline.com/{urllib.parse.quote(t)}/oauth2/v2.0"
        return base + "/authorize", base + "/token"

    def _token_call(self, form):
        super()._token_call({**form, "scope": self.oauth_scope})

    def on_connected(self):
        me = self.api("GET", GRAPH + "/me")
        self.ctx.state["account"] = me.get("userPrincipalName") or me.get("displayName") or ""
        if not self.ctx.config.get("drive_id"):
            try:
                self.ctx.config["drive_id"] = self.api("GET", GRAPH + "/me/drive")["id"]
            except IntegrationError:
                pass

    def _d(self):
        self.require("drive_id")
        return f"{GRAPH}/drives/{self.ctx.config['drive_id']}"

    def options(self):
        drives = []
        try:
            d = self.api("GET", GRAPH + "/me/drive")
            drives.append({"value": d["id"], "label": "My OneDrive"})
        except IntegrationError:
            pass
        sites = []
        for path in ("/sites/root", ):
            try:
                sites.append(self.api("GET", GRAPH + path))
            except IntegrationError:
                pass
        try:
            sites += self.api("GET", GRAPH + "/me/followedSites").get("value", [])[:25]
        except IntegrationError:
            pass
        seen = {x["value"] for x in drives}
        for s in sites:
            try:
                for d in self.api("GET", f"{GRAPH}/sites/{s['id']}/drives").get("value", []):
                    if d["id"] not in seen:
                        seen.add(d["id"])
                        drives.append({"value": d["id"], "label": f"{s.get('displayName') or s.get('name')} · {d.get('name')}"})
            except IntegrationError:
                continue
        return {"drive_id": drives}

    def test(self):
        d = self.api("GET", self._d())
        notes = []
        for k in ("inbox", "outbox"):
            p = self.ctx.config.get(k)
            if p:
                try:
                    self.api("GET", f"{self._d()}/root:{urllib.parse.quote(_path(p))}")
                    notes.append(f"{p} ✓")
                except IntegrationError:
                    notes.append(f"{p} missing" + (" (will be created)" if k == "outbox" else ""))
        return {"ok": True, "detail": f"Connected to '{d.get('name')}'. " + ", ".join(notes)}

    def location(self):
        return self.ctx.config.get("outbox") or "/"

    def list_inbox(self):
        p = _path(self.ctx.config.get("inbox"))
        url = f"{self._d()}/root/children" if p == "/" else f"{self._d()}/root:{urllib.parse.quote(p)}:/children"
        r = self.api("GET", url, params={"$top": 200})
        out = []
        for it in r.get("value", []):
            if "file" not in it:
                continue
            out.append({"key": f"{it['id']}:{it.get('eTag', '')}", "name": it["name"], "size": it.get("size"),
                        "modified": _ts(it.get("lastModifiedDateTime")), "id": it["id"], "download": it.get("@microsoft.graph.downloadUrl")})
        return sorted(out, key=lambda e: e["modified"] or 0)

    def read(self, e):
        if e.get("download"):
            status, data = self.ctx.http("GET", e["download"], raw=True)
            if status < 400 and isinstance(data, (bytes, bytearray)):
                return bytes(data)
        data = self.api("GET", f"{self._d()}/items/{e['id']}/content", raw=True)
        if not isinstance(data, (bytes, bytearray)):
            raise IntegrationError("Could not download the file from SharePoint.")
        return bytes(data)

    def _folder_id(self, path):
        p = _path(path)
        try:
            return self.api("GET", f"{self._d()}/root:{urllib.parse.quote(p)}")["id"]
        except IntegrationError:
            parent, name = p.rsplit("/", 1)
            parent_url = f"{self._d()}/root/children" if not parent else f"{self._d()}/root:{urllib.parse.quote(parent)}:/children"
            if parent:
                self._folder_id(parent)
            return self.api("POST", parent_url, json_body={"name": name, "folder": {}, "@microsoft.graph.conflictBehavior": "fail"})["id"]

    def finish(self, e, action):
        if action == "delete":
            self.api("DELETE", f"{self._d()}/items/{e['id']}")
        elif action == "move":
            fid = self._folder_id(self.ctx.config.get("processed") or "/Processed")
            self.api("PATCH", f"{self._d()}/items/{e['id']}", params={"@microsoft.graph.conflictBehavior": "rename"},
                     json_body={"parentReference": {"id": fid}})

    def put(self, name, data):
        target = urllib.parse.quote(_path(self.ctx.config.get("outbox")).rstrip("/") + "/" + name)
        if len(data) <= SMALL:
            self.api("PUT", f"{self._d()}/root:{target}:/content", data=data, headers={"Content-Type": "application/octet-stream"})
            return
        sess = self.api("POST", f"{self._d()}/root:{target}:/createUploadSession", json_body={"item": {"@microsoft.graph.conflictBehavior": "replace"}})
        status, r = self.ctx.http("PUT", sess["uploadUrl"], data=data, headers={"Content-Length": str(len(data)), "Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}"})
        if status >= 400:
            raise IntegrationError(f"SharePoint upload failed (HTTP {status}).")
