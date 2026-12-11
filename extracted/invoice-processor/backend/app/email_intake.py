"""Gmail / Outlook inbox intake: polls a configured folder/label for new mail with attachments, OCRs
each attachment through the normal pipeline, and lands the result in the same human-review queue as the
watched-folder (see watcher.py, which this module mirrors closely).

Nothing here talks to Anthropic or any third party except the mail provider's own API (Gmail / Microsoft
Graph), using OAuth2 with PKCE so no client secret has to be trusted at runtime for Gmail's "Desktop app"
client type (Outlook still accepts one if the registered app needs it). Tokens are stored locally in
DATA_DIR/email_accounts.json, next to the app's other local config -- like the rest of this app, there is
no server-side component and nothing leaves the machine except the direct calls to Google / Microsoft.
"""
import base64
import hashlib
import json
import logging
import os
import queue
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import ocr_engines, store

log = logging.getLogger("invoice.email")

ALLOWED = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}
MAX_BYTES = 15 * 1024 * 1024
MAX_JOBS = 500
POLL_TICK = 5.0          # how often the loop wakes up to check whether any account is due
MIN_INTERVAL, MAX_INTERVAL = 30, 3600
AFTER = ("markRead", "archive", "none")
PROVIDERS = ("gmail", "outlook")
PENDING_TTL = 600        # seconds an OAuth state stays valid

PROVIDER_INFO = {
    "gmail": dict(
        label="Gmail / Google Workspace",
        auth_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        scope="https://www.googleapis.com/auth/gmail.modify https://www.googleapis.com/auth/userinfo.email",
        default_folder="INBOX",
        console="https://console.cloud.google.com/apis/credentials  ->  Create credentials -> OAuth client ID -> "
                "Application type: Desktop app. Enable the Gmail API first (APIs & Services -> Library).",
    ),
    "outlook": dict(
        label="Outlook / Microsoft 365",
        auth_url="https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        token_url="https://login.microsoftonline.com/common/oauth2/v2.0/token",
        scope="offline_access Mail.ReadWrite User.Read",
        default_folder="inbox",
        console="https://portal.azure.com -> Azure Active Directory -> App registrations -> New registration "
                "(Supported account types: Accounts in any organizational directory and personal Microsoft "
                "accounts). Add a Redirect URI of type 'Mobile and desktop applications'.",
    ),
}


class EmailError(Exception):
    """A problem the person can fix (bad settings, not connected, provider rejected the request)."""


# ---- tiny HTTP helper (stdlib only -- no extra dependency for a few REST calls) -------------------
def _http(method, url, *, headers=None, data=None, form=None, timeout=30):
    body = None
    headers = dict(headers or {})
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif data is not None:
        body = json.dumps(data).encode()
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"error": raw.decode(errors="replace")[:500]}
        return e.code, parsed
    except urllib.error.URLError as e:
        raise EmailError(f"Could not reach {urllib.parse.urlparse(url).netloc}: {e.reason}")


def _pkce_pair():
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _err_text(provider: str, status: int, body: dict) -> str:
    msg = body.get("error_description") or body.get("error", {}).get("message") if isinstance(body.get("error"), dict) else None
    msg = msg or body.get("error") or f"HTTP {status}"
    return f"{PROVIDER_INFO[provider]['label']} said: {msg}"


class EmailWatcher:
    """`processor(doc_id, filename, raw_bytes, engine) -> doc` is injected (main.process), same as Watcher."""

    def __init__(self, processor=None):
        self.processor = processor
        self.accounts = []          # list of account dicts, including tokens -- see _default_account()
        self.jobs = []
        self.lock = threading.RLock()
        self.q = queue.Queue()
        self.stop_evt = threading.Event()
        self.wake = threading.Event()
        self.threads = []
        self.current = None
        self.pending = {}           # state -> {accountId, verifier, redirectUri, provider, expires}
        self.done = {}              # "accountId|messageId|attachmentIndex" -> job id (de-dupe across polls)
        self.blobs = {}             # job id -> raw attachment bytes, kept in memory only (never written to disk)

    # ---- persistence ---------------------------------------------------------------
    def load(self):
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with self.lock:
            self.accounts = store._read(store.DATA_DIR / "email_accounts.json", [])
            self.jobs = store._read(store.DATA_DIR / "email_jobs.json", [])
            self.done = {f"{j.get('accountId')}|{j.get('messageId')}|{j.get('attIndex')}": j["id"]
                         for j in self.jobs if j.get("messageId")}

    def _save_accounts(self):
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store._write(store.DATA_DIR / "email_accounts.json", self.accounts)

    def _save_jobs(self):
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store._write(store.DATA_DIR / "email_jobs.json", self.jobs[-MAX_JOBS:])

    # ---- lifecycle ---------------------------------------------------------------
    def start(self):
        if self.threads:
            return
        self.load()
        self.stop_evt.clear()
        self.threads = [threading.Thread(target=self._poll_loop, name="email-poll", daemon=True),
                        threading.Thread(target=self._work_loop, name="email-work", daemon=True)]
        for t in self.threads:
            t.start()

    def stop(self):
        self.stop_evt.set()
        self.wake.set()
        self.q.put("")
        for t in self.threads:
            t.join(timeout=3)
        self.threads = []

    # ---- account CRUD ---------------------------------------------------------------
    def _find(self, account_id):
        return next((a for a in self.accounts if a["id"] == account_id), None)

    @staticmethod
    def _public(a: dict) -> dict:
        """Never hand tokens or the client secret to the frontend."""
        return {k: a.get(k) for k in ("id", "label", "provider", "enabled", "folder", "folderName", "engine",
                                      "interval", "after", "clientId", "connectedEmail", "connected",
                                      "lastChecked", "lastError", "created")}

    def list_accounts(self):
        with self.lock:
            return [self._public(a) for a in self.accounts]

    def add_account(self, body: dict) -> dict:
        provider = str(body.get("provider") or "").strip().lower()
        if provider not in PROVIDERS:
            raise EmailError("provider must be 'gmail' or 'outlook'")
        client_id = str(body.get("clientId") or "").strip()
        if not client_id:
            raise EmailError("Enter the OAuth Client ID from your Google / Microsoft app registration.")
        engine = str(body.get("engine") or "default").strip().lower()
        try:
            ocr_engines.resolve(engine)
        except ocr_engines.EngineUnavailable as e:
            raise EmailError(str(e))
        a = {
            "id": store.new_id(), "provider": provider, "label": str(body.get("label") or PROVIDER_INFO[provider]["label"]).strip()[:80],
            "enabled": False, "folder": str(body.get("folder") or PROVIDER_INFO[provider]["default_folder"]),
            "folderName": None, "engine": engine, "after": body.get("after") if body.get("after") in AFTER else "markRead",
            "interval": min(MAX_INTERVAL, max(MIN_INTERVAL, int(body.get("interval") or 120))),
            "clientId": client_id, "clientSecret": str(body.get("clientSecret") or "").strip() or None,
            "connectedEmail": None, "connected": False, "tokens": None,
            "lastChecked": None, "lastError": None, "nextCheck": 0, "created": store.now(),
        }
        with self.lock:
            self.accounts.append(a)
            self._save_accounts()
        return self._public(a)

    def update_account(self, account_id: str, body: dict) -> dict:
        a = self._find(account_id)
        if not a:
            raise KeyError(account_id)
        with self.lock:
            if "label" in body:
                a["label"] = str(body["label"]).strip()[:80] or a["label"]
            if "folder" in body:
                a["folder"] = str(body["folder"])
                a["folderName"] = body.get("folderName") or None
            if "engine" in body:
                engine = str(body["engine"]).strip().lower()
                try:
                    ocr_engines.resolve(engine)
                except ocr_engines.EngineUnavailable as e:
                    raise EmailError(str(e))
                a["engine"] = engine
            if "after" in body:
                if body["after"] not in AFTER:
                    raise EmailError("'after' must be one of: " + ", ".join(AFTER))
                a["after"] = body["after"]
            if "interval" in body:
                try:
                    a["interval"] = min(MAX_INTERVAL, max(MIN_INTERVAL, int(body["interval"])))
                except (TypeError, ValueError):
                    raise EmailError("'interval' must be a number of seconds")
            if "clientId" in body and str(body["clientId"]).strip():
                a["clientId"] = str(body["clientId"]).strip()
            if "clientSecret" in body:
                a["clientSecret"] = str(body["clientSecret"]).strip() or None
            if "enabled" in body:
                if body["enabled"] and not a.get("connected"):
                    raise EmailError("Connect this account before turning it on.")
                a["enabled"] = bool(body["enabled"])
                a["nextCheck"] = 0
            self._save_accounts()
        self.wake.set()
        return self._public(a)

    def remove_account(self, account_id: str):
        with self.lock:
            self.accounts = [a for a in self.accounts if a["id"] != account_id]
            self._save_accounts()

    def disconnect(self, account_id: str) -> dict:
        a = self._find(account_id)
        if not a:
            raise KeyError(account_id)
        with self.lock:
            a.update(tokens=None, connected=False, connectedEmail=None, enabled=False)
            self._save_accounts()
        return self._public(a)

    # ---- OAuth ---------------------------------------------------------------
    def begin_connect(self, account_id: str, redirect_uri: str) -> str:
        a = self._find(account_id)
        if not a:
            raise KeyError(account_id)
        info = PROVIDER_INFO[a["provider"]]
        verifier, challenge = _pkce_pair()
        state = secrets.token_urlsafe(24)
        self.pending[state] = {"accountId": account_id, "verifier": verifier, "redirectUri": redirect_uri,
                               "provider": a["provider"], "expires": time.time() + PENDING_TTL}
        q = {
            "client_id": a["clientId"], "redirect_uri": redirect_uri, "response_type": "code",
            "scope": info["scope"], "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            "access_type": "offline", "prompt": "consent",        # harmless extra params Microsoft ignores
        }
        return info["auth_url"] + "?" + urllib.parse.urlencode(q)

    def finish_connect(self, code: str, state: str) -> dict:
        """Exchange the authorization code for tokens. Returns the account's public view, or raises EmailError."""
        pend = self.pending.pop(state, None)
        if not pend or pend["expires"] < time.time():
            raise EmailError("This sign-in link expired. Go back and press Connect again.")
        a = self._find(pend["accountId"])
        if not a:
            raise EmailError("That account no longer exists.")
        provider, info = a["provider"], PROVIDER_INFO[a["provider"]]
        form = {"client_id": a["clientId"], "code": code, "redirect_uri": pend["redirectUri"],
                "grant_type": "authorization_code", "code_verifier": pend["verifier"]}
        if a.get("clientSecret"):
            form["client_secret"] = a["clientSecret"]
        status, body = _http("POST", info["token_url"], form=form)
        if status != 200 or "access_token" not in body:
            raise EmailError(_err_text(provider, status, body))
        tokens = {"access_token": body["access_token"], "refresh_token": body.get("refresh_token"),
                  "expiry": time.time() + int(body.get("expires_in", 3600)) - 60}
        if not tokens["refresh_token"]:
            raise EmailError("Google/Microsoft did not return a long-lived token. Remove this account's prior "
                             "authorization in your Google/Microsoft account security settings, then connect again.")
        email = self._whoami(provider, tokens["access_token"])
        with self.lock:
            a.update(tokens=tokens, connected=True, connectedEmail=email, lastError=None)
            self._save_accounts()
        self.wake.set()
        return self._public(a)

    @staticmethod
    def _whoami(provider: str, access_token: str) -> str:
        hdr = {"Authorization": f"Bearer {access_token}"}
        if provider == "gmail":
            status, body = _http("GET", "https://www.googleapis.com/gmail/v1/users/me/profile", headers=hdr)
            return body.get("emailAddress", "") if status == 200 else ""
        status, body = _http("GET", "https://graph.microsoft.com/v1.0/me?$select=mail,userPrincipalName", headers=hdr)
        return (body.get("mail") or body.get("userPrincipalName") or "") if status == 200 else ""

    def _ensure_token(self, a: dict) -> str:
        """Returns a valid access token, refreshing it first if it is near expiry. Raises EmailError if the
        account needs to be reconnected (the provider revoked or rejected the refresh token)."""
        tok = a.get("tokens")
        if not tok:
            raise EmailError("Not connected.")
        if tok["expiry"] > time.time():
            return tok["access_token"]
        info = PROVIDER_INFO[a["provider"]]
        form = {"client_id": a["clientId"], "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"}
        if a.get("clientSecret"):
            form["client_secret"] = a["clientSecret"]
        status, body = _http("POST", info["token_url"], form=form)
        if status != 200 or "access_token" not in body:
            with self.lock:
                a.update(connected=False, lastError="The connection expired or was revoked. Reconnect this account.")
                self._save_accounts()
            raise EmailError(a["lastError"])
        tok["access_token"] = body["access_token"]
        tok["expiry"] = time.time() + int(body.get("expires_in", 3600)) - 60
        if body.get("refresh_token"):
            tok["refresh_token"] = body["refresh_token"]
        with self.lock:
            self._save_accounts()
        return tok["access_token"]

    def list_folders(self, account_id: str) -> list:
        a = self._find(account_id)
        if not a:
            raise KeyError(account_id)
        token = self._ensure_token(a)
        hdr = {"Authorization": f"Bearer {token}"}
        if a["provider"] == "gmail":
            status, body = _http("GET", "https://www.googleapis.com/gmail/v1/users/me/labels", headers=hdr)
            if status != 200:
                raise EmailError(_err_text("gmail", status, body))
            return [{"id": l["id"], "name": l.get("name", l["id"])} for l in body.get("labels", [])
                    if l.get("type") in ("system", "user")]
        status, body = _http("GET", "https://graph.microsoft.com/v1.0/me/mailFolders?$top=100&$select=id,displayName",
                              headers=hdr)
        if status != 200:
            raise EmailError(_err_text("outlook", status, body))
        return [{"id": f["id"], "name": f["displayName"]} for f in body.get("value", [])]

    # ---- polling ---------------------------------------------------------------
    def _poll_loop(self):
        while not self.stop_evt.is_set():
            try:
                self._tick()
            except Exception:
                log.exception("email poll tick failed")
            self.wake.wait(POLL_TICK)
            self.wake.clear()

    def _tick(self):
        now = time.time()
        with self.lock:
            due = [a for a in self.accounts if a.get("enabled") and a.get("connected") and a.get("nextCheck", 0) <= now]
        for a in due:
            try:
                self._poll_account(a)
                with self.lock:
                    a["lastChecked"] = store.now()
                    a["lastError"] = None
            except EmailError as e:
                with self.lock:
                    a["lastChecked"] = store.now()
                    a["lastError"] = str(e)
                log.warning("email account %s: %s", a["id"], e)
            except Exception as e:
                with self.lock:
                    a["lastChecked"] = store.now()
                    a["lastError"] = f"Unexpected error: {e}"
                log.exception("email account %s failed", a["id"])
            with self.lock:
                a["nextCheck"] = time.time() + a["interval"]
                self._save_accounts()

    def _poll_account(self, a: dict):
        msgs = self._gmail_fetch(a) if a["provider"] == "gmail" else self._outlook_fetch(a)
        for msg in msgs:
            for i, att in enumerate(msg["attachments"]):
                key = f"{a['id']}|{msg['id']}|{i}"
                with self.lock:
                    if key in self.done:
                        continue
                ext = Path(att["filename"]).suffix.lower()
                if ext not in ALLOWED or att["size"] > MAX_BYTES or att["size"] == 0:
                    continue
                self._enqueue(a, msg, i, att)
            # mark handled regardless of whether any attachment matched, so we don't re-scan it forever
            self._apply_after(a, msg["id"])

    def _enqueue(self, a: dict, msg: dict, i: int, att: dict):
        job = {"id": store.new_id(), "accountId": a["id"], "provider": a["provider"], "label": a["label"],
               "messageId": msg["id"], "attIndex": i, "from": msg["from"], "subject": msg["subject"],
               "received": msg["received"], "name": att["filename"], "size": att["size"],
               "state": "queued", "doc_id": None, "error": None, "added": store.now(), "finished": None,
               "engine": a["engine"]}
        with self.lock:
            self.jobs.append(job)
            self.done[f"{a['id']}|{msg['id']}|{i}"] = job["id"]
            self.blobs[job["id"]] = att.get("data")      # raw bytes: kept in memory only, never persisted
            self._save_jobs()
        self.q.put(job["id"])

    # ---- provider fetchers ---------------------------------------------------------------
    def _gmail_fetch(self, a: dict) -> list:
        token = self._ensure_token(a)
        hdr = {"Authorization": f"Bearer {token}"}
        q = urllib.parse.urlencode({"labelIds": a["folder"], "q": "has:attachment is:unread", "maxResults": 20})
        status, body = _http("GET", f"https://www.googleapis.com/gmail/v1/users/me/messages?{q}", headers=hdr)
        if status != 200:
            raise EmailError(_err_text("gmail", status, body))
        out = []
        for ref in body.get("messages", []):
            status, m = _http("GET", f"https://www.googleapis.com/gmail/v1/users/me/messages/{ref['id']}?format=full",
                              headers=hdr)
            if status != 200:
                continue
            headers = {h["name"].lower(): h["value"] for h in m.get("payload", {}).get("headers", [])}
            atts = []
            for part in _walk_gmail_parts(m.get("payload", {})):
                fn = part.get("filename")
                body_ref = part.get("body", {})
                if not fn or not body_ref.get("attachmentId"):
                    continue
                size = body_ref.get("size", 0)
                if Path(fn).suffix.lower() not in ALLOWED or size > MAX_BYTES or size == 0:
                    continue
                status2, raw = _http("GET", f"https://www.googleapis.com/gmail/v1/users/me/messages/{ref['id']}"
                                             f"/attachments/{body_ref['attachmentId']}", headers=hdr)
                if status2 != 200:
                    continue
                data = base64.urlsafe_b64decode(raw["data"] + "=" * (-len(raw["data"]) % 4))
                atts.append({"filename": fn, "size": len(data), "data": data})
            out.append({"id": ref["id"], "from": headers.get("from", ""), "subject": headers.get("subject", "(no subject)"),
                       "received": headers.get("date", ""), "attachments": atts})
        return out

    def _outlook_fetch(self, a: dict) -> list:
        token = self._ensure_token(a)
        hdr = {"Authorization": f"Bearer {token}"}
        q = urllib.parse.urlencode({"$filter": "hasAttachments eq true and isRead eq false", "$top": "20",
                                    "$select": "id,subject,from,receivedDateTime"})
        status, body = _http("GET", f"https://graph.microsoft.com/v1.0/me/mailFolders/{a['folder']}/messages?{q}",
                             headers=hdr)
        if status != 200:
            raise EmailError(_err_text("outlook", status, body))
        out = []
        for m in body.get("value", []):
            status2, al = _http("GET", f"https://graph.microsoft.com/v1.0/me/messages/{m['id']}/attachments", headers=hdr)
            atts = []
            if status2 == 200:
                for att in al.get("value", []):
                    if att.get("@odata.type") != "#microsoft.graph.fileAttachment" or att.get("isInline"):
                        continue
                    fn = att.get("name", "attachment")
                    if Path(fn).suffix.lower() not in ALLOWED or not att.get("contentBytes"):
                        continue
                    data = base64.b64decode(att["contentBytes"])
                    if not data or len(data) > MAX_BYTES:
                        continue
                    atts.append({"filename": fn, "size": len(data), "data": data})
            frm = (m.get("from") or {}).get("emailAddress", {})
            out.append({"id": m["id"], "from": f"{frm.get('name', '')} <{frm.get('address', '')}>".strip(" <>"),
                       "subject": m.get("subject") or "(no subject)", "received": m.get("receivedDateTime", ""),
                       "attachments": atts})
        return out

    def _apply_after(self, a: dict, message_id: str):
        try:
            token = self._ensure_token(a)
        except EmailError:
            return
        hdr = {"Authorization": f"Bearer {token}"}
        if a["after"] == "none":
            return
        if a["provider"] == "gmail":
            remove = ["UNREAD"] + (["INBOX"] if a["after"] == "archive" else [])
            _http("POST", f"https://www.googleapis.com/gmail/v1/users/me/messages/{message_id}/modify",
                 headers=hdr, data={"removeLabelIds": remove})
        else:
            _http("PATCH", f"https://graph.microsoft.com/v1.0/me/messages/{message_id}", headers=hdr,
                 data={"isRead": True})
            if a["after"] == "archive":
                _http("POST", f"https://graph.microsoft.com/v1.0/me/messages/{message_id}/move", headers=hdr,
                     data={"destinationId": "archive"})

    # ---- processing (mirrors watcher.run_job) ---------------------------------------------------------------
    def _job(self, job_id):
        with self.lock:
            return next((j for j in self.jobs if j["id"] == job_id), None)

    def _work_loop(self):
        while not self.stop_evt.is_set():
            job_id = self.q.get()
            if not job_id or self.stop_evt.is_set():
                continue
            job = self._job(job_id)
            if job and job["state"] == "queued":
                try:
                    self.run_job(job)
                except Exception:
                    log.exception("unexpected email worker error")

    def run_job(self, job: dict):
        with self.lock:
            job.update(state="processing", error=None)
            self.current = job["id"]
            self._save_jobs()
        try:
            raw = self.blobs.pop(job["id"], None)
            if not raw:
                raise EmailError("The attachment data was lost (server restarted mid-job). Not retryable.")
            doc_id = store.new_id()
            try:
                doc = self.processor(doc_id, job["name"], raw, job.get("engine") or "default")
            except Exception:
                store.delete_doc(doc_id)
                raise
            doc["source"] = {"type": "email", "provider": job["provider"], "account": job["label"],
                             "from": job["from"], "subject": job["subject"]}
            store.save_doc(doc)
            with self.lock:
                job.update(state="ready", doc_id=doc_id, finished=store.now())
        except Exception as e:
            log.exception("email job failed: %s", job["name"])
            with self.lock:
                job.update(state="failed", error=self._explain(e), finished=store.now())
        with self.lock:
            self.current = None
            self._save_jobs()

    @staticmethod
    def _explain(e: Exception) -> str:
        if isinstance(e, EmailError):
            return str(e)
        try:
            from .main import _explain
            return _explain(e)
        except Exception:
            return str(e) or e.__class__.__name__

    def retry(self, job_id: str):
        job = self._job(job_id)
        if not job:
            raise KeyError(job_id)
        raise EmailError("The original message has already been marked handled; re-download it by hand, "
                         "or turn 'when done' to 'leave unread' for this account and send the mail again.")

    def forget(self, job_id: str):
        with self.lock:
            self.jobs = [j for j in self.jobs if j["id"] != job_id]
            self._save_jobs()

    # ---- views ---------------------------------------------------------------
    def inbox(self) -> list:
        out = []
        with self.lock:
            jobs = list(self.jobs)
        for j in reversed(jobs):
            item = {k: j.get(k) for k in ("id", "accountId", "provider", "label", "from", "subject", "received",
                                          "name", "size", "state", "doc_id", "error", "added", "finished", "engine")}
            item["review"] = None
            if j.get("doc_id") and j["state"] == "ready":
                try:
                    d = store.load_doc(j["doc_id"])
                except KeyError:
                    item["state"], item["error"] = "failed", "The document was deleted."
                    out.append(item)
                    continue
                st = d.get("status")
                item["review"] = {"reviewed": "approved", "rejected": "rejected"}.get(st, "needs_review")
                fields = d.get("fields", [])
                item.update(fields=len(fields), tables=len(d.get("tables", [])),
                           low=sum(1 for f in fields if (f.get("confidence") or 0) < 0.6))
            out.append(item)
        return out

    def status(self) -> dict:
        with self.lock:
            counts = {}
            for j in self.jobs:
                counts[j["state"]] = counts.get(j["state"], 0) + 1
            return {"accounts": self.list_accounts(), "counts": counts,
                   "queued": counts.get("queued", 0) + counts.get("processing", 0), "current": self.current}


def _walk_gmail_parts(payload):
    if payload.get("filename"):
        yield payload
    for part in payload.get("parts", []) or []:
        yield from _walk_gmail_parts(part)
