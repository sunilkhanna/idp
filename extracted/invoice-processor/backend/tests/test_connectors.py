"""Intake connectors (WhatsApp, SFTP, S3, SharePoint/OneDrive, Google Drive) and the review queue, against fakes.
Run from backend/:  python -m unittest tests.test_connectors -v"""
import hashlib, hmac, io, json, os, sys, tempfile, time, unittest, urllib.parse
from types import SimpleNamespace
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

from starlette.testclient import TestClient  # noqa: E402
from app import store, workflow  # noqa: E402
from app.integrations import intake, registry, store as istore  # noqa: E402
from app.integrations.s3 import S3  # noqa: E402
from app.integrations.sftp import SFTP  # noqa: E402
from app.main import app  # noqa: E402

PDF = b"%PDF-1.4 invoice " * 10
OLD = time.time() - 3600


def fld(k, v, c=0.95):
    return {"id": k[:6], "page": 0, "key": {"text": k, "bbox": [0, 0, 1, 1]}, "value": {"text": v, "bbox": [1, 0, 2, 1]},
            "type": "text", "confidence": c, "source": "auto"}


def fake_processor(source):
    def run(doc_id, name, raw, engine):
        doc = {"id": doc_id, "filename": name, "created": store.now(), "status": "extracted", "pages": [], "tables": [],
               "fields": [fld("Invoice Number", "INV-1"), fld("Invoice Date", "03 Nov 2026"), fld("Total", "$10.00")],
               "template": None, "engine": {"label": "fake"}}
        store.doc_dir(doc_id).mkdir(parents=True, exist_ok=True)
        store.doc_dir(doc_id).joinpath("original.pdf").write_bytes(raw)
        store.save_doc(doc)
        return doc
    return run


def reset():
    for f in store.DATA_DIR.glob("integration*.json"):
        f.unlink()
    intake.worker.processor_for = fake_processor
    intake.worker.thread = None              # run jobs inline


def enable(iid, **cfg):
    rec = istore.load(iid)
    rec["enabled"] = True
    rec["config"].update({"intake_enabled": True, **cfg})
    istore.save(iid, rec)


# ---- fakes --------------------------------------------------------------------------------------
class FakeSFTP:
    def __init__(self, files):
        self.files = dict(files)          # path -> bytes
        self.dirs = {"/invoices/inbox"}
    def listdir_attr(self, d):
        return [SimpleNamespace(filename=p.rsplit("/", 1)[1], st_size=len(b), st_mtime=OLD, st_mode=0o100644)
                for p, b in self.files.items() if p.rsplit("/", 1)[0] == d]
    def getfo(self, p, buf): buf.write(self.files[p])
    def stat(self, p):
        if p not in self.dirs and p not in self.files:
            raise IOError(p)
    def mkdir(self, p): self.dirs.add(p)
    def rename(self, a, b): self.files[b] = self.files.pop(a)
    def remove(self, p):
        if p not in self.files:
            raise IOError(p)
        del self.files[p]
    def putfo(self, buf, p): self.files[p] = buf.read()
    def close(self): pass


class FakeS3:
    def __init__(self, objs):
        self.objs = dict(objs)
    def list_objects_v2(self, Bucket, Prefix, MaxKeys=1000):
        from datetime import datetime, timezone
        return {"Contents": [{"Key": k, "Size": len(v), "ETag": hashlib.md5(v).hexdigest(), "LastModified": datetime.fromtimestamp(OLD, timezone.utc)}
                             for k, v in self.objs.items() if k.startswith(Prefix)]}
    def get_object(self, Bucket, Key): return {"Body": io.BytesIO(self.objs[Key])}
    def copy_object(self, Bucket, Key, CopySource): self.objs[Key] = self.objs[CopySource["Key"]]
    def delete_object(self, Bucket, Key): self.objs.pop(Key, None)
    def put_object(self, Bucket, Key, Body, ContentType=None): self.objs[Key] = Body


class FakeHTTP:
    """Microsoft Graph + Google Drive + Meta Graph, just enough of each."""
    def __init__(self):
        self.calls, self.uploads, self.moved, self.sent = [], {}, [], []
    def __call__(self, method, url, headers=None, params=None, json_body=None, form=None, files=None, data=None, raw=False, timeout=40):
        u = urllib.parse.urlparse(url); p = u.path; params = dict(params or {})
        self.calls.append((method, u.netloc + p, params))
        if p.endswith("/token"):
            return 200, {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600}
        # Microsoft Graph
        if u.netloc == "graph.microsoft.com":
            if p == "/v1.0/me": return 200, {"userPrincipalName": "ap@contoso.com"}
            if p == "/v1.0/me/drive": return 200, {"id": "D1", "name": "OneDrive"}
            if p.endswith("/children") and method == "GET":
                return 200, {"value": [{"id": "I1", "name": "inv.pdf", "size": len(PDF), "file": {}, "eTag": "e1",
                                        "lastModifiedDateTime": "2020-01-01T00:00:00Z", "@microsoft.graph.downloadUrl": "https://dl.example/I1"},
                                       {"id": "F1", "name": "sub", "folder": {}}]}
            if p.endswith(":/content") and method == "PUT": self.uploads[p] = data; return 201, {"id": "N"}
            if method == "PATCH": self.moved.append(p); return 200, {"id": "I1"}
            if "/root:" in p and method == "GET": return 200, {"id": "FOLDER", "name": "x"}
            if p.startswith("/v1.0/drives/D1") and method == "GET": return 200, {"id": "D1", "name": "OneDrive"}
        if u.netloc == "dl.example":
            return 200, PDF
        # Google Drive
        if u.netloc == "www.googleapis.com":
            if p == "/drive/v3/about": return 200, {"user": {"emailAddress": "me@gmail.com"}}
            if p == "/drive/v3/files" and method == "GET":
                return 200, {"files": [{"id": "G1", "name": "scan.jpg", "size": str(len(PDF)), "modifiedTime": "2020-01-01T00:00:00Z", "md5Checksum": "m", "mimeType": "image/jpeg"},
                                       {"id": "G2", "name": "Notes", "mimeType": "application/vnd.google-apps.document"}]}
            if p == "/drive/v3/files/G1" and params.get("alt") == "media": return 200, PDF
            if p == "/drive/v3/files/G1" and method == "PATCH": self.moved.append(params); return 200, {"id": "G1"}
            if p == "/upload/drive/v3/files": self.uploads[p] = data; return 200, {"id": "U"}
        # Meta Graph (WhatsApp)
        if u.netloc == "graph.facebook.com":
            if p.endswith("/MEDIA1"): return 200, {"url": "https://lookaside.example/MEDIA1", "mime_type": "application/pdf"}
            if p.endswith("/messages"): self.sent.append(json_body); return 200, {"messages": [{"id": "x"}]}
            if p.endswith("/PN1"): return 200, {"display_phone_number": "+91 98000 00000", "verified_name": "Harbor"}
        if u.netloc == "lookaside.example":
            return 200, PDF
        return 404, {"error": {"message": "unhandled " + url}}


class IntakeTest(unittest.TestCase):
    def setUp(self):
        reset()
        self.fs = FakeSFTP({"/invoices/inbox/a.pdf": PDF, "/invoices/inbox/b.txt": b"x", "/invoices/inbox/c.pdf": PDF})
        SFTP.client_factory = staticmethod(lambda cfg: self.fs)
        SFTP.requires = ()                    # the fake stands in for paramiko
        enable("sftp", host="h", username="u", password="p")

    def test_sftp_poll_reads_moves_and_dedupes(self):
        r = intake.worker.poll("sftp")
        self.assertEqual(r, {"found": 2, "error": None})                       # b.txt is not an invoice type
        jobs = {j["name"]: j for j in istore.jobs("sftp")}
        self.assertEqual(jobs["a.pdf"]["state"], "ready")
        self.assertEqual(jobs["c.pdf"]["state"], "duplicate")                  # same bytes as a.pdf
        doc = store.load_doc(jobs["a.pdf"]["doc_id"])
        self.assertEqual(doc["source"]["type"], "sftp")
        self.assertEqual(workflow.source_of(doc), "sftp")
        self.assertIn("/invoices/processed/a.pdf", self.fs.files)
        self.assertEqual(intake.worker.poll("sftp")["found"], 0)              # nothing new
        self.assertIn("sftp", workflow.source_labels())

    def test_sftp_push(self):
        doc = store.load_doc(intake.worker.submit("sftp", {"key": "k", "name": "z.pdf", "data": PDF + b"1"}, inline=True)["id"] and istore.jobs("sftp")[0]["doc_id"])
        from app.integrations import sync
        rec = istore.load("sftp"); rec["config"]["push_format"] = "both"; istore.save("sftp", rec)
        res = sync.push_now("sftp", doc["id"])
        self.assertTrue(res["ok"], res)
        out = [p for p in self.fs.files if p.startswith("/invoices/approved/")]
        self.assertEqual(sorted(x.rsplit(".", 1)[1] for x in out), ["csv", "json", "pdf"])

    def test_due_respects_interval(self):
        self.assertIn("sftp", intake.worker.due())
        intake.worker.poll("sftp")
        self.assertNotIn("sftp", intake.worker.due())


class S3Test(unittest.TestCase):
    def test_poll_and_push(self):
        reset()
        fake = FakeS3({"invoices/inbox/x.pdf": PDF, "invoices/inbox/sub/y.pdf": PDF, "other/z.pdf": PDF})
        S3.client_factory = staticmethod(lambda cfg: fake)
        S3.requires = ()
        enable("s3", bucket="b")
        self.assertEqual(intake.worker.poll("s3")["found"], 1)
        self.assertIn("invoices/processed/x.pdf", fake.objs)
        self.assertNotIn("invoices/inbox/x.pdf", fake.objs)
        from app.integrations import sync
        doc_id = istore.jobs("s3")[0]["doc_id"]
        self.assertTrue(sync.push_now("s3", doc_id)["ok"])
        self.assertTrue(any(k.startswith("invoices/approved/") and k.endswith(".json") for k in fake.objs))


class OAuthStorageTest(unittest.TestCase):
    def setUp(self):
        reset()
        self.http = FakeHTTP()
        registry.HTTP["request"] = self.http
        self.c = TestClient(app)

    def connect(self, iid):
        self.c.put(f"/api/integrations/{iid}", json={"enabled": True, "config": {"client_id": "C", "client_secret": "S", "intake_enabled": True}})
        r = self.c.post(f"/api/integrations/{iid}/connect").json()
        st = urllib.parse.parse_qs(urllib.parse.urlparse(r["authUrl"]).query)["state"][0]
        self.assertEqual(self.c.get("/api/integrations/oauth/callback", params={"code": "X", "state": st}).status_code, 200)

    def test_sharepoint(self):
        self.connect("sharepoint")
        pub = registry.public("sharepoint")
        self.assertEqual((pub["status"]["account"], pub["config"]["drive_id"]), ("ap@contoso.com", "D1"))
        self.assertEqual(self.c.post("/api/integrations/sharepoint/poll").json()["found"], 1)
        self.assertTrue(self.http.moved)
        doc_id = istore.jobs("sharepoint")[0]["doc_id"]
        self.assertTrue(self.c.post(f"/api/integrations/sharepoint/push/{doc_id}").json()["ok"])
        self.assertTrue(any("/Invoices/Approved/" in urllib.parse.unquote(k) for k in self.http.uploads))

    def test_google_drive(self):
        self.connect("gdrive")
        self.c.put("/api/integrations/gdrive", json={"config": {"inbox": "IN", "processed": "DONE", "outbox": "OUT"}})
        self.assertEqual(self.c.post("/api/integrations/gdrive/poll").json()["found"], 1)    # the Google Doc is skipped
        self.assertEqual(self.http.moved[0]["addParents"], "DONE")
        doc_id = istore.jobs("gdrive")[0]["doc_id"]
        self.assertTrue(self.c.post(f"/api/integrations/gdrive/push/{doc_id}").json()["ok"])
        body = self.http.uploads["/upload/drive/v3/files"]
        self.assertIn(b'"parents": ["OUT"]', body)


class WhatsAppTest(unittest.TestCase):
    def setUp(self):
        reset()
        self.http = FakeHTTP()
        registry.HTTP["request"] = self.http
        self.c = TestClient(app)
        self.c.put("/api/integrations/whatsapp", json={"enabled": True, "config": {"phone_number_id": "PN1", "access_token": "T",
                                                                                   "app_secret": "APPSECRET", "verify_token": "VT", "intake_enabled": True}})

    def test_verify_handshake(self):
        ok = self.c.get("/api/integrations/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "VT", "hub.challenge": "42"})
        self.assertEqual((ok.status_code, ok.text), (200, "42"))
        self.assertEqual(self.c.get("/api/integrations/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "no", "hub.challenge": "1"}).status_code, 403)

    def test_message_with_pdf(self):
        body = json.dumps({"entry": [{"changes": [{"value": {"contacts": [{"wa_id": "919800000000", "profile": {"name": "Acme"}}], "messages": [
            {"from": "919800000000", "id": "wamid.1", "timestamp": "1", "type": "document", "document": {"id": "MEDIA1", "filename": "inv.pdf", "mime_type": "application/pdf"}},
            {"from": "919800000000", "id": "wamid.2", "type": "text", "text": {"body": "hi"}}]}}]}]}).encode()
        bad = self.c.post("/api/integrations/whatsapp/webhook", content=body, headers={"X-Hub-Signature-256": "sha256=00"})
        self.assertEqual(bad.status_code, 401)
        sig = "sha256=" + hmac.new(b"APPSECRET", body, hashlib.sha256).hexdigest()
        r = self.c.post("/api/integrations/whatsapp/webhook", content=body, headers={"X-Hub-Signature-256": sig})
        self.assertEqual(r.status_code, 200)
        jobs = istore.jobs("whatsapp")
        self.assertEqual([j["state"] for j in jobs], ["ready"])
        doc = store.load_doc(jobs[0]["doc_id"])
        self.assertEqual((doc["source"]["from"], doc["source"]["sender_name"]), ("919800000000", "Acme"))
        self.assertIn("received your invoice inv.pdf", self.http.sent[0]["text"]["body"])
        self.c.post("/api/integrations/whatsapp/webhook", content=body, headers={"X-Hub-Signature-256": sig})   # Meta retries
        self.assertEqual(len(istore.jobs("whatsapp")), 1)


class ReviewTest(unittest.TestCase):
    def setUp(self):
        for d in list(store.DOCS_DIR.iterdir()):
            import shutil; shutil.rmtree(d)
        self.c = TestClient(app)

    def mk(self, fields, status="extracted", template=None, name="a.pdf"):
        d = {"id": store.new_id(), "filename": name, "created": store.now(), "status": status, "pages": [], "tables": [],
             "fields": fields, "template": template}
        store.save_doc(d)
        time.sleep(1.05)                     # created has 1 s resolution; keep the order stable
        return d

    def test_queue_compare_bulk(self):
        tpl = {"name": "Acme", "score": 0.9}
        prev = self.mk([fld("Invoice Number", "INV-1"), fld("Invoice Date", "01 Oct 2026"), fld("Total", "$100.00"), fld("Bank Account", "111")], "reviewed", tpl)
        clean = self.mk([fld("Invoice Number", "INV-2"), fld("Invoice Date", "01 Nov 2026"), fld("Total", "$120.00"), fld("Bank Account", "999")], template=tpl)
        bad = self.mk([fld("Invoice Number", "INV-3"), fld("Total", "$5", 0.3)], name="bad.pdf")
        q = self.c.get("/api/review/queue").json()
        self.assertEqual(q["counts"], {"all": 2, "exceptions": 1, "clean": 1})
        self.assertEqual([i["id"] for i in q["items"]], [clean["id"], bad["id"]])
        ex = self.c.get("/api/review/queue", params={"filter": "exceptions"}).json()["items"][0]
        self.assertTrue(any("invoice_date" in r for r in ex["exceptions"]))
        self.assertIn("1 unsure field(s)", ex["exceptions"])
        cmp_ = self.c.get(f"/api/review/{clean['id']}/compare").json()
        self.assertEqual(cmp_["previous"]["id"], prev["id"])
        rows = {r["name"]: r for r in cmp_["rows"]}
        self.assertTrue(rows["bank_account"]["changed"])                        # bank details changed: worth a look
        self.assertFalse(rows["invoice_number"]["changed"])                     # expected to differ every time
        r = self.c.post("/api/review/bulk", json={"ids": [clean["id"], prev["id"]], "action": "approve"}).json()
        self.assertEqual((r["done"], r["failed"]), (1, 1))
        self.assertEqual(store.load_doc(clean["id"])["status"], "reviewed")
        self.assertIn("in bulk", workflow.events(5)[0]["message"])
        self.assertEqual(self.c.post("/api/review/bulk", json={"ids": [], "action": "nope"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
