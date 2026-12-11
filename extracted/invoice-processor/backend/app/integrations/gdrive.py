"""Google Drive: read invoices from a Drive folder, upload approved documents to another folder.

Setup: in console.cloud.google.com enable the Google Drive API, create an OAuth client of type "Web application"
with the redirect URI shown in the app, and add yourself as a test user on the consent screen (or publish it).
"""
from __future__ import annotations

import json
import mimetypes
import secrets
from datetime import datetime

from .base import IntegrationError, field
from .registry import register
from .storage import FileStoreConnector, OAuth2Mixin, storage_fields

API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
COMMON = {"supportsAllDrives": "true"}


def _ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


@register
class GoogleDrive(OAuth2Mixin, FileStoreConnector):
    id = "gdrive"
    label = "Google Drive"
    vendor = "Google"
    description = "Read invoices from a Google Drive folder, and upload approved documents to another."
    docs_url = "https://developers.google.com/drive/api/guides/about-sdk"
    oauth_scope = "https://www.googleapis.com/auth/drive"
    oauth_extra = {"access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"}
    fields = [
        field("client_id", "OAuth client ID", required=True, help="…apps.googleusercontent.com"),
        field("client_secret", "OAuth client secret", "password", required=True),
    ] + storage_fields("Inbox folder", None, None, None, kind="folder")

    def endpoints(self):
        return "https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token"

    def on_connected(self):
        u = self.api("GET", API + "/about", params={"fields": "user"}).get("user", {})
        self.ctx.state["account"] = u.get("emailAddress") or u.get("displayName") or ""

    def options(self):
        r = self.api("GET", API + "/files", params={**COMMON, "includeItemsFromAllDrives": "true", "pageSize": 300, "orderBy": "name",
                                                     "q": f"mimeType='{FOLDER}' and trashed=false", "fields": "files(id,name)"})
        folders = [{"value": f["id"], "label": f["name"]} for f in r.get("files", [])]
        self.ctx.state["folders"] = {f["value"]: f["label"] for f in folders}
        self.ctx.save()
        return {"inbox": folders, "processed": folders, "outbox": folders}

    def test(self):
        notes = []
        for k in ("inbox", "outbox"):
            fid = self.ctx.config.get(k)
            if fid:
                f = self.api("GET", f"{API}/files/{fid}", params={**COMMON, "fields": "id,name,mimeType"})
                notes.append(f"{k}: {f.get('name')} ✓")
        return {"ok": True, "detail": f"Signed in as {self.ctx.state.get('account') or 'your account'}. " + ", ".join(notes)}

    def location(self):
        fid = self.ctx.config.get("outbox")
        return "Drive folder " + (self.ctx.state.get("folders", {}).get(fid) or fid or "?")

    def list_inbox(self):
        self.require("inbox")
        q = f"'{self.ctx.config['inbox']}' in parents and trashed=false and mimeType!='{FOLDER}'"
        r = self.api("GET", API + "/files", params={**COMMON, "includeItemsFromAllDrives": "true", "pageSize": 200, "q": q,
                                                     "fields": "files(id,name,size,modifiedTime,md5Checksum,mimeType)"})
        out = []
        for f in r.get("files", []):
            if f.get("mimeType", "").startswith("application/vnd.google-apps"):
                continue                                     # Google Docs/Sheets have no file to read
            out.append({"key": f"{f['id']}:{f.get('md5Checksum', f.get('modifiedTime', ''))}", "name": f["name"],
                        "size": int(f["size"]) if f.get("size") else None, "modified": _ts(f.get("modifiedTime")), "id": f["id"]})
        return sorted(out, key=lambda e: e["modified"] or 0)

    def read(self, e):
        data = self.api("GET", f"{API}/files/{e['id']}", params={**COMMON, "alt": "media"}, raw=True)
        if not isinstance(data, (bytes, bytearray)):
            raise IntegrationError("Could not download the file from Google Drive.")
        return bytes(data)

    def finish(self, e, action):
        if action == "delete":
            self.api("PATCH", f"{API}/files/{e['id']}", params=COMMON, json_body={"trashed": True})
        elif action == "move":
            dest = self.ctx.config.get("processed")
            if not dest:
                raise IntegrationError("Choose the processed folder.")
            self.api("PATCH", f"{API}/files/{e['id']}", params={**COMMON, "addParents": dest, "removeParents": self.ctx.config["inbox"]}, json_body={})

    def put(self, name, data):
        self.require("outbox")
        b = "ip" + secrets.token_hex(8)
        meta = json.dumps({"name": name, "parents": [self.ctx.config["outbox"]]}).encode()
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        body = (f"--{b}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n").encode() + meta + \
               (f"\r\n--{b}\r\nContent-Type: {ctype}\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
        self.api("POST", UPLOAD, params={**COMMON, "uploadType": "multipart"}, data=body,
                 headers={"Content-Type": f"multipart/related; boundary={b}"})
