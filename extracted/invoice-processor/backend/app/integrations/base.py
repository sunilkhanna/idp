"""The contract every connector implements, plus the HTTP helper they share.

A connector is one class in one file. It declares its settings as `fields` (the UI renders the form from
them, so no frontend work is needed for a new connector), and implements whichever of these it supports:

    status()                    -> {"connected": bool, "account": str, "detail": str}
    authorize_url(redirect, st) -> str          (OAuth connectors: the sign-in page to open)
    finish_authorize(params, redirect_uri)      (OAuth callback)
    options()                   -> {field_key: [{"value", "label"}]}   (choices that come from the remote system)
    test()                      -> {"ok": True, "detail": str}
    push(doc, invoice)          -> {"ref": str, "id": str, "url": str, "message": str}
    disconnect()

`self.ctx` gives it its saved `config` (visible in the UI), `secrets` (tokens, never sent to the browser),
`state` (anything else) and `save()`. Network access goes through `self.ctx.http`, which tests replace.
"""
from __future__ import annotations

import json
import mimetypes
import secrets as _secrets
import urllib.error
import urllib.parse
import urllib.request


class IntegrationError(Exception):
    """A problem worth showing the user as-is (bad settings, remote error, not connected...)."""


def field(key, label, type="text", *, help="", default=None, options=None, secret=False, required=False,
          dynamic=False, show_if=None):
    """One setting. type: text | password | select | bool | number. `dynamic=True` means the choices come
    from `options()` once connected. `show_if={"other_key": value}` hides it unless that setting matches."""
    return {"key": key, "label": label, "type": type, "help": help, "default": default, "options": options or [],
            "secret": secret or type == "password", "required": required, "dynamic": dynamic, "show_if": show_if}


class Context:
    def __init__(self, integration_id, record, saver, http):
        self.id = integration_id
        self.record = record          # {"enabled", "config", "secrets", "state"}
        self._saver = saver
        self.http = http

    @property
    def config(self):
        return self.record.setdefault("config", {})

    @property
    def secrets(self):
        return self.record.setdefault("secrets", {})

    @property
    def state(self):
        return self.record.setdefault("state", {})

    def save(self):
        self._saver(self.id, self.record)


class Integration:
    id = ""
    label = ""
    vendor = ""
    category = "accounting"
    description = ""
    docs_url = ""
    oauth = False
    fields: list = []
    capabilities = ("push",)      # "push": send approved documents out; "intake": bring new files in
    intake_mode = "poll"          # "poll": the intake worker asks every few minutes; "webhook": the remote side calls us
    requires = ()                 # optional Python packages: (("import_name", "pip-name"), ...)
    PUSH_FIELDS = [
        field("push_on_approve", "Send automatically when a document is approved", "bool", default=False,
              help="Approved by a reviewer or by the workflow. You can always send by hand from the document."),
        field("skip_if_sent", "Never send the same document twice", "bool", default=True),
    ]
    INTAKE_FIELDS = [
        field("intake_enabled", "Read new invoices that arrive here", "bool", default=False,
              help="New files go through OCR, the workflow rules and into the review queue."),
        field("poll_interval", "Check for new files every", "select", default="300", options=[
            {"value": v, "label": l} for v, l in (("60", "1 minute"), ("300", "5 minutes"), ("900", "15 minutes"), ("3600", "1 hour"))],
            show_if={"intake_enabled": True}),
    ]

    @classmethod
    def common_fields_for(cls):
        out = []
        if "intake" in cls.capabilities:
            out += [f for f in cls.INTAKE_FIELDS if cls.intake_mode == "poll" or f["key"] == "intake_enabled"]
        if "push" in cls.capabilities:
            out += cls.PUSH_FIELDS
        return out

    @classmethod
    def available(cls):
        """(True, "") or (False, "pip install ...") when an optional package is missing."""
        import importlib.util
        missing = [pip for mod, pip in cls.requires if importlib.util.find_spec(mod) is None]
        return (not missing, ("pip install " + " ".join(missing)) if missing else "")

    def __init__(self, ctx: Context):
        self.ctx = ctx

    # -- description for the UI -------------------------------------------------------------------
    @classmethod
    def all_fields(cls):
        return list(cls.fields) + cls.common_fields_for()

    @classmethod
    def defaults(cls):
        return {f["key"]: f["default"] for f in cls.all_fields() if f["default"] is not None}

    @classmethod
    def describe(cls):
        ok, hint = cls.available()
        return {"id": cls.id, "label": cls.label, "vendor": cls.vendor, "category": cls.category,
                "description": cls.description, "docs_url": cls.docs_url, "oauth": cls.oauth,
                "capabilities": list(cls.capabilities), "intake_mode": cls.intake_mode if "intake" in cls.capabilities else None,
                "available": ok, "install": hint,
                "fields": [dict(f) for f in cls.all_fields()]}

    # -- behaviour (override) ---------------------------------------------------------------------
    def status(self) -> dict:
        return {"connected": False, "account": "", "detail": ""}

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        raise IntegrationError(f"{self.label} does not use sign-in.")

    def finish_authorize(self, params: dict, redirect_uri: str):
        raise IntegrationError(f"{self.label} does not use sign-in.")

    def options(self) -> dict:
        return {}

    def test(self) -> dict:
        return {"ok": True, "detail": "Nothing to test."}

    def push(self, doc: dict, invoice: dict) -> dict:
        raise IntegrationError(f"{self.label} cannot receive documents yet.")

    # intake (capability "intake"): return new files; the intake worker does the rest
    def fetch_new(self, seen: set) -> list:
        """[{"key": unique id incl. version, "name": file name, "data": bytes, "meta": {...}}]"""
        return []

    def ack(self, item: dict, ok: bool):
        """Called after an item was read (ok) or failed: move / delete / mark it on the remote side."""

    # webhook intake (intake_mode "webhook")
    def webhook_verify(self, query: dict):
        """GET handshake. Return the text to answer with, or None to refuse."""
        return None

    def webhook(self, headers: dict, body: bytes) -> list:
        """POST from the remote side. Return items like fetch_new()."""
        return []

    def after_received(self, item: dict, doc: dict | None, error: str | None):
        """Optional: tell the sender (e.g. a WhatsApp reply)."""

    def disconnect(self):
        self.ctx.secrets.clear()
        self.ctx.state.clear()
        self.ctx.save()

    # -- helpers ----------------------------------------------------------------------------------
    def require(self, *keys):
        missing = [k for k in keys if not str(self.ctx.config.get(k) or "").strip()]
        if missing:
            labels = {f["key"]: f["label"] for f in self.all_fields()}
            raise IntegrationError("Set " + ", ".join(labels.get(k, k) for k in missing) + " first.")


def new_state() -> str:
    return _secrets.token_urlsafe(24)


def http_request(method, url, *, headers=None, params=None, json_body=None, form=None, files=None, data=None,
                 raw=False, timeout=40):
    """Small urllib wrapper -> (status, parsed JSON or text; bytes if raw). `files` = {field: (filename, bytes)};
    `data` = a ready request body (bytes) with its Content-Type set in headers."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    headers = dict(headers or {})
    if data is not None:
        pass
    elif json_body is not None:
        data = json.dumps(json_body).encode()
        headers.setdefault("Content-Type", "application/json")
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif files:
        boundary = "----ip" + _secrets.token_hex(12)
        parts = []
        for name, (fname, blob) in files.items():
            ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
            parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{fname}"\r\n'
                          f"Content-Type: {ctype}\r\n\r\n").encode() + blob + b"\r\n")
        data = b"".join(parts) + f"--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body, status = resp.read(), resp.status
    except urllib.error.HTTPError as e:
        body, status = e.read(), e.code
    except urllib.error.URLError as e:
        raise IntegrationError(f"Could not reach {urllib.parse.urlparse(url).netloc}: {e.reason}")
    if raw and status < 400:
        return status, body
    try:
        return status, json.loads(body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        return status, body.decode(errors="replace")
