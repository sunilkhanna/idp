"""Gmail / Outlook inbox intake tests. Drives EmailWatcher's methods directly (no real network, no sleeping
threads): app.email_intake._http is monkeypatched per test to stand in for the Gmail / Microsoft Graph REST
APIs. Run from backend/:  python -m unittest discover -s tests -v"""
import base64
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

from app import email_intake as EI, store  # noqa: E402

try:
    from PIL import Image, ImageDraw
    HAVE_PIL = True
except Exception:
    HAVE_PIL = False


def _png_bytes():
    img = Image.new("RGB", (240, 60), "white")
    ImageDraw.Draw(img).text((8, 18), "Invoice 999", fill="black")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def fake_processor(doc_id, name, raw, engine):
    if b"BOOM" in raw:
        raise RuntimeError("engine exploded")
    doc = {"id": doc_id, "filename": name, "status": "needs_review", "fields": [], "tables": []}
    store.save_doc(doc)
    return doc


class FakeGmail:
    """Canned responses for the handful of Gmail REST endpoints EmailWatcher calls."""

    def __init__(self, attachment=b"data", filename="inv.png"):
        self.attachment = attachment
        self.filename = filename
        self.calls = []
        self.messages = [{"id": "m1"}]

    def __call__(self, method, url, *, headers=None, data=None, form=None, timeout=30):
        self.calls.append((method, url))
        if url.endswith("/token"):
            if form.get("grant_type") == "refresh_token" and form.get("refresh_token") != "RT1":
                return 400, {"error": "invalid_grant"}
            return 200, {"access_token": "AT-" + str(len(self.calls)), "refresh_token": "RT1", "expires_in": 3600}
        if "profile" in url:
            return 200, {"emailAddress": "demo@example.com"}
        if "/messages?" in url:
            return 200, {"messages": self.messages}
        if url.endswith("/messages/m1?format=full"):
            return 200, {"payload": {
                "headers": [{"name": "From", "value": "Vendor <v@x.com>"}, {"name": "Subject", "value": "Your invoice"},
                            {"name": "Date", "value": "Mon, 1 Jan 2026"}],
                "parts": [{"filename": self.filename, "body": {"attachmentId": "a1", "size": len(self.attachment)}}],
            }}
        if "/attachments/a1" in url:
            return 200, {"data": base64.urlsafe_b64encode(self.attachment).decode()}
        if "/modify" in url:
            return 200, {}
        raise AssertionError("unexpected URL: " + url)


class Base(unittest.TestCase):
    def setUp(self):
        store.init()
        self.dir = Path(tempfile.mkdtemp())
        store.DATA_DIR = self.dir
        self.w = EI.EmailWatcher(fake_processor)
        self.w.load()
        self._orig_http = EI._http
        self.addCleanup(setattr, EI, "_http", self._orig_http)

    def connect(self, account, fake):
        EI._http = fake
        url = self.w.begin_connect(account["id"], "http://127.0.0.1:9/api/email/oauth/callback")
        self.assertIn("code_challenge=", url)
        state = url.split("state=")[1].split("&")[0]
        return self.w.finish_connect("authcode", state)


class AccountCrudTests(Base):
    def test_add_validates_provider_and_client_id(self):
        with self.assertRaises(EI.EmailError):
            self.w.add_account({"provider": "yahoo", "clientId": "x"})
        with self.assertRaises(EI.EmailError):
            self.w.add_account({"provider": "gmail"})  # no clientId

    def test_public_view_never_leaks_tokens_or_secret(self):
        a = self.w.add_account({"provider": "gmail", "clientId": "cid", "clientSecret": "shh"})
        pub = self.w.list_accounts()[0]
        self.assertNotIn("tokens", pub)
        self.assertNotIn("clientSecret", pub)
        self.assertEqual(pub["clientId"], "cid")

    def test_cannot_enable_before_connecting(self):
        a = self.w.add_account({"provider": "gmail", "clientId": "cid"})
        with self.assertRaises(EI.EmailError):
            self.w.update_account(a["id"], {"enabled": True})

    def test_remove_account(self):
        a = self.w.add_account({"provider": "outlook", "clientId": "cid"})
        self.w.remove_account(a["id"])
        self.assertEqual(self.w.list_accounts(), [])


@unittest.skipUnless(HAVE_PIL, "Pillow not installed")
class OAuthAndPollTests(Base):
    def setUp(self):
        super().setUp()
        self.account = self.w.add_account({"provider": "gmail", "clientId": "cid"})
        self.png = _png_bytes()

    def test_connect_then_poll_enqueues_and_processes(self):
        fake = FakeGmail(attachment=self.png)
        pub = self.connect(self.account, fake)
        self.assertEqual(pub["connectedEmail"], "demo@example.com")
        self.assertTrue(pub["connected"])

        self.w.update_account(self.account["id"], {"enabled": True})
        self.w._tick()
        self.assertEqual(len(self.w.jobs), 1)
        job = self.w.jobs[0]
        self.assertEqual(job["state"], "queued")
        self.assertEqual(job["from"], "Vendor <v@x.com>")

        self.w.run_job(job)
        self.assertEqual(job["state"], "ready")
        doc = store.load_doc(job["doc_id"])
        self.assertEqual(doc["source"]["type"], "email")
        self.assertEqual(doc["source"]["provider"], "gmail")
        item = self.w.inbox()[0]
        self.assertEqual(item["review"], "needs_review")

        self.assertTrue(any("/modify" in u for _, u in fake.calls))  # mark-as-read applied

    def test_second_poll_does_not_reenqueue_same_message(self):
        fake = FakeGmail(attachment=self.png)
        self.connect(self.account, fake)
        self.w.update_account(self.account["id"], {"enabled": True})
        self.w._tick()
        self.w._tick()
        self.assertEqual(len(self.w.jobs), 1)

    def test_disallowed_extension_is_skipped(self):
        fake = FakeGmail(attachment=b"not an image", filename="inv.exe")
        self.connect(self.account, fake)
        self.w.update_account(self.account["id"], {"enabled": True})
        self.w._tick()
        self.assertEqual(self.w.jobs, [])

    def test_oversized_attachment_is_skipped(self):
        fake = FakeGmail(attachment=b"x" * (EI.MAX_BYTES + 1))
        self.connect(self.account, fake)
        self.w.update_account(self.account["id"], {"enabled": True})
        self.w._tick()
        self.assertEqual(self.w.jobs, [])

    def test_processing_failure_is_recorded_and_doc_not_kept(self):
        fake = FakeGmail(attachment=b"BOOM" + self.png)
        self.connect(self.account, fake)
        self.w.update_account(self.account["id"], {"enabled": True})
        self.w._tick()
        job = self.w.jobs[0]
        self.w.run_job(job)
        self.assertEqual(job["state"], "failed")
        self.assertIn("exploded", job["error"])
        with self.assertRaises(KeyError):
            store.load_doc(job["doc_id"] or "nonexistent")

    def test_token_refresh_on_expiry(self):
        fake = FakeGmail(attachment=self.png)
        self.connect(self.account, fake)
        a = self.w._find(self.account["id"])
        old = a["tokens"]["access_token"]
        a["tokens"]["expiry"] = time.time() - 1
        new = self.w._ensure_token(a)
        self.assertNotEqual(old, new)

    def test_revoked_refresh_token_requires_reconnect(self):
        fake = FakeGmail(attachment=self.png)
        self.connect(self.account, fake)
        a = self.w._find(self.account["id"])
        a["tokens"]["refresh_token"] = "revoked"
        a["tokens"]["expiry"] = time.time() - 1
        with self.assertRaises(EI.EmailError):
            self.w._ensure_token(a)
        self.assertFalse(a["connected"])

    def test_expired_oauth_state_is_rejected(self):
        fake = FakeGmail(attachment=self.png)
        EI._http = fake
        url = self.w.begin_connect(self.account["id"], "http://x/cb")
        state = url.split("state=")[1].split("&")[0]
        self.w.pending[state]["expires"] = time.time() - 1
        with self.assertRaises(EI.EmailError):
            self.w.finish_connect("code", state)

    def test_provider_error_surfaces_message_and_is_not_fatal(self):
        def failing(method, url, **kw):
            if url.endswith("/token"):
                return 200, {"access_token": "AT1", "refresh_token": "RT1", "expires_in": 3600}
            if "profile" in url:
                return 200, {"emailAddress": "demo@example.com"}
            return 403, {"error": {"message": "insufficient permission"}}
        pub = self.connect(self.account, failing)
        self.assertTrue(pub["connected"])
        self.w.update_account(self.account["id"], {"enabled": True})
        self.w._tick()
        a = self.w._find(self.account["id"])
        self.assertIn("insufficient permission", a["lastError"])
        self.assertEqual(self.w.jobs, [])  # the tick didn't crash the loop


if __name__ == "__main__":
    unittest.main()
