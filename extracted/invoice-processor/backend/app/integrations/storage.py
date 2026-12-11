"""Shared building blocks for connectors.

* `OAuth2Mixin`: authorization-code sign-in with refresh tokens (Microsoft, Google, ...).
* `FileStoreConnector`: anything that has folders of files (SFTP, S3, SharePoint/OneDrive, Google Drive).
  A subclass only says how to list / read / move / write a file; this class turns that into
  intake (new files in the inbox are read) and push (approved documents are written to the outbox).
"""
from __future__ import annotations

import csv
import io
import json
import time
import urllib.parse
from pathlib import Path

from .. import store
from .base import Integration, IntegrationError, field

ALLOWED = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}
MAX_BYTES = 15 * 1024 * 1024
SETTLE_SECONDS = 15          # a file must be this old before it is taken, so half-uploaded files are skipped
PER_POLL = 10


def safe_stem(doc):
    s = "".join(c if c.isalnum() or c in "-_." else "_" for c in Path(doc.get("filename") or "document").stem)[:80] or "document"
    return f"{s}-{doc['id']}"


def export_blobs(doc: dict, fmt: str = "json", original: bool = True) -> list:
    """[(file name, bytes)] for one approved document: JSON and/or CSV of its data, plus the original file."""
    from ..serialize import export_rows
    from ..workflow import document_payload
    stem, out = safe_stem(doc), []
    if fmt in ("json", "both"):
        out.append((stem + ".json", json.dumps(document_payload(doc), indent=2).encode()))
    if fmt in ("csv", "both"):
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["name", "label", "value", "type", "confidence", "page"])
        w.writeheader(); w.writerows(export_rows(doc))
        out.append((stem + ".csv", buf.getvalue().encode()))
    if original:
        try:
            src = next(iter(sorted(store.doc_dir(doc["id"]).glob("original.*"))), None)
        except KeyError:
            src = None
        if src:
            out.append((stem + src.suffix.lower(), src.read_bytes()))
    return out


def storage_fields(inbox_label, inbox_default, outbox_default, processed_default, kind="path"):
    """The folder settings every file store shares. kind="path": typed paths; kind="folder": picked from a list."""
    dyn = kind == "folder"
    return [
        field("inbox", inbox_label, "select" if dyn else "text", default=None if dyn else inbox_default, dynamic=dyn,
              help="New invoices are read from here.", show_if={"intake_enabled": True}),
        field("after_intake", "After a file is read", "select", default="move", options=[
            {"value": "move", "label": "Move it to the processed folder"}, {"value": "keep", "label": "Leave it where it is"},
            {"value": "delete", "label": "Delete it"}], show_if={"intake_enabled": True}),
        field("processed", "Processed folder", "select" if dyn else "text", default=None if dyn else processed_default, dynamic=dyn,
              show_if={"intake_enabled": True, "after_intake": "move"}),
        field("outbox", "Upload approved documents to", "select" if dyn else "text", default=None if dyn else outbox_default, dynamic=dyn),
        field("push_format", "Upload", "select", default="json", options=[
            {"value": "json", "label": "JSON (fields + tables)"}, {"value": "csv", "label": "CSV (one row per field)"},
            {"value": "both", "label": "JSON and CSV"}, {"value": "none", "label": "No data file"}]),
        field("push_original", "Also upload the original PDF / image", "bool", default=True),
    ]


class FileStoreConnector(Integration):
    capabilities = ("intake", "push")
    category = "storage"

    # ---- implement these --------------------------------------------------------------------------
    def list_inbox(self) -> list:
        """[{"key": stable id + version, "name", "size", "modified": epoch seconds or None, ...anything read() needs}]"""
        raise NotImplementedError

    def read(self, entry: dict) -> bytes:
        raise NotImplementedError

    def finish(self, entry: dict, action: str):
        """action: "move" (to the processed folder) | "delete"."""

    def put(self, name: str, data: bytes):
        raise NotImplementedError

    def location(self) -> str:
        return self.ctx.config.get("outbox") or ""

    # ---- generic intake / push -------------------------------------------------------------------
    def fetch_new(self, seen):
        now, items = time.time(), []
        for e in self.list_inbox():
            if e["key"] in seen or Path(e["name"]).suffix.lower() not in ALLOWED or e["name"].startswith(("~$", ".")):
                continue
            if e.get("size") and e["size"] > MAX_BYTES:
                continue
            if e.get("modified") and now - e["modified"] < SETTLE_SECONDS:
                continue
            items.append({"key": e["key"], "name": e["name"], "data": self.read(e), "meta": {"remote": e["name"]}, "entry": e})
            if len(items) >= PER_POLL:
                break
        return items

    def ack(self, item, ok):
        action = self.ctx.config.get("after_intake", "move")
        if ok and action in ("move", "delete") and item.get("entry"):
            self.finish(item["entry"], action)

    def push(self, doc, inv):
        cfg = self.ctx.config
        blobs = export_blobs(doc, cfg.get("push_format", "json"), cfg.get("push_original", True))
        if not blobs:
            raise IntegrationError("Nothing to upload: choose a data file or the original.")
        for name, data in blobs:
            self.put(name, data)
        where = self.location()
        return {"ref": blobs[0][0], "message": f"Uploaded {', '.join(n for n, _ in blobs)}" + (f" to {where}." if where else ".")}


class OAuth2Mixin:
    """Authorization-code OAuth with refresh tokens. Subclass sets oauth_scope and endpoints()."""
    oauth = True
    oauth_scope = ""
    oauth_extra: dict = {}

    def endpoints(self):
        """-> (authorize URL, token URL)"""
        raise NotImplementedError

    def on_connected(self):
        """Called after sign-in, e.g. to remember the account name."""

    def authorize_url(self, redirect_uri, state):
        self.require("client_id", "client_secret")
        auth, _ = self.endpoints()
        q = {"client_id": self.ctx.config["client_id"].strip(), "response_type": "code", "redirect_uri": redirect_uri,
             "scope": self.oauth_scope, "state": state, **self.oauth_extra}
        return auth + "?" + urllib.parse.urlencode(q)

    def _token_call(self, form):
        _, tok = self.endpoints()
        form = {"client_id": self.ctx.config.get("client_id", "").strip(), "client_secret": self.ctx.config.get("client_secret", "").strip(), **form}
        status, r = self.ctx.http("POST", tok, form=form)
        if not isinstance(r, dict) or not r.get("access_token"):
            msg = (r.get("error_description") or r.get("error")) if isinstance(r, dict) else r
            raise IntegrationError(f"{self.label} sign-in failed: {msg}")
        s = self.ctx.secrets
        s["access_token"] = r["access_token"]
        if r.get("refresh_token"):
            s["refresh_token"] = r["refresh_token"]
        s["expires_at"] = time.time() + int(r.get("expires_in", 3600))
        self.ctx.save()

    def finish_authorize(self, params, redirect_uri):
        if params.get("error"):
            raise IntegrationError(f"{self.label} said: {params.get('error_description') or params['error']}")
        if not params.get("code"):
            raise IntegrationError("No authorization code was returned.")
        self._token_call({"grant_type": "authorization_code", "code": params["code"], "redirect_uri": redirect_uri})
        if not self.ctx.secrets.get("refresh_token"):
            raise IntegrationError("No refresh token was returned; remove the app's access in your account and connect again.")
        self.ctx.state["connected_at"] = store.now()
        self.on_connected()
        self.ctx.save()

    def token(self):
        s = self.ctx.secrets
        if not s.get("refresh_token"):
            raise IntegrationError(f"{self.label} is not connected. Press Connect.")
        if s.get("access_token") and time.time() < float(s.get("expires_at", 0)) - 60:
            return s["access_token"]
        self._token_call({"grant_type": "refresh_token", "refresh_token": s["refresh_token"]})
        return s["access_token"]

    def api(self, method, url, *, retry=True, headers=None, **kw):
        h = {"Authorization": "Bearer " + self.token(), **(headers or {})}
        status, r = self.ctx.http(method, url, headers=h, **kw)
        if status == 401 and retry:
            self.ctx.secrets["expires_at"] = 0
            return self.api(method, url, retry=False, headers=headers, **kw)
        if status >= 400:
            msg = r
            if isinstance(r, dict):
                e = r.get("error")
                msg = (e.get("message") if isinstance(e, dict) else e) or r.get("error_description") or r
            raise IntegrationError(f"{self.label}: {msg} (HTTP {status})")
        return r

    def status(self):
        if not self.ctx.secrets.get("refresh_token"):
            return {"connected": False, "account": "", "detail": "Not connected."}
        a = self.ctx.state.get("account", "")
        return {"connected": True, "account": a, "detail": ("Signed in as " + a) if a else "Connected."}
