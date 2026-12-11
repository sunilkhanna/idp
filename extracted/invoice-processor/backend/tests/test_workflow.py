"""Workflow rules, dashboard and generate endpoints. Run from backend/:  python -m unittest tests.test_workflow -v"""
import csv, io, json, os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

from starlette.testclient import TestClient  # noqa: E402
from app import store, workflow  # noqa: E402
from app.main import app  # noqa: E402


def field(key, value, conf=0.95):
    return {"id": key[:8], "page": 0, "key": {"text": key, "bbox": [0, 0, 1, 1]}, "value": {"text": value, "bbox": [1, 0, 2, 1]},
            "type": "text", "confidence": conf, "source": "auto"}


def make_doc(name, fields, template=None, source=None):
    doc = {"id": store.new_id(), "filename": name, "created": store.now(), "status": "extracted", "pages": [],
           "fields": fields, "tables": [], "template": template, "engine": {"label": "fake"}}
    if source:
        doc["source"] = {"type": source}
    return doc


GOOD = [field("Invoice Number", "INV-1"), field("Invoice Date", "2026-01-02"), field("Total", "$10.00")]


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        store.init()
        for p in store.DOCS_DIR.iterdir():
            import shutil; shutil.rmtree(p)
        for f in ("workflow.json", "workflow_log.json"):
            (store.DATA_DIR / f).unlink(missing_ok=True)
        self.c = TestClient(app)

    def test_validation_flags_missing_fields(self):
        r = workflow.evaluate(make_doc("a.pdf", [field("Invoice Number", "1")]))
        self.assertFalse(r["passed"])
        self.assertIn("total", r["missing"])

    def test_auto_approve_and_export(self):
        out = tempfile.mkdtemp()
        workflow.save_config({"auto_approve": {"enabled": True, "require_template": True, "min_template_score": 0.8},
                              "export_on_approve": {"enabled": True, "dir": out, "format": "both"}})
        ok = workflow.after_processing(make_doc("acme.pdf", GOOD, {"name": "Acme", "score": 0.93}), "watch")
        self.assertEqual(ok["status"], "reviewed")
        self.assertTrue(ok["workflow"]["auto_approved"])
        self.assertEqual(len(list(Path(out).iterdir())), 2)
        # no learned layout -> stays in review
        no = workflow.after_processing(make_doc("new.pdf", GOOD), "watch")
        self.assertEqual(no["status"], "extracted")
        # manual uploads are not in the default auto-approve sources
        up = workflow.after_processing(make_doc("up.pdf", GOOD, {"name": "Acme", "score": 0.99}), "upload")
        self.assertEqual(up["status"], "extracted")
        kinds = [e["kind"] for e in workflow.events()]
        self.assertIn("auto_approved", kinds); self.assertIn("exported", kinds)

    def test_bad_export_dir_rejected(self):
        r = self.c.put("/api/workflow", json={"export_on_approve": {"enabled": True, "dir": ""}})
        self.assertEqual(r.status_code, 400)

    def test_dashboard_and_generate(self):
        a = make_doc("a.pdf", GOOD, source="email"); a["status"] = "reviewed"; store.save_doc(a)
        b = make_doc("b.pdf", [field("Total", "$5", 0.3)]); store.save_doc(b)
        d = self.c.get("/api/dashboard").json()
        self.assertEqual(d["totals"]["documents"], 2)
        self.assertEqual(d["totals"]["approved"], 1)
        self.assertEqual(d["by_source"]["email"], 1)
        self.assertEqual(len(d["daily"]), 14)
        self.assertEqual(sum(x["received"] for x in d["daily"]), 2)

        p = self.c.get("/api/generate?format=summary_csv&status=approved&preview=1").json()
        self.assertEqual(p["documents"], 1)
        r = self.c.get("/api/generate?format=summary_csv&status=all")
        rows = list(csv.DictReader(io.StringIO(r.text)))
        self.assertEqual(len(rows), 2)
        self.assertIn("invoice_number", rows[0])
        j = self.c.get("/api/generate?format=json&status=all&source=email").json()
        self.assertEqual([x["document"] for x in j], ["a.pdf"])
        self.assertEqual(self.c.get("/api/generate?format=nope").status_code, 400)
        self.assertEqual(self.c.get("/api/generate?from=bad").status_code, 400)

        w = self.c.get("/api/workflow").json()
        self.assertEqual([s["id"] for s in w["stages"]], ["intake", "ocr", "validate", "review", "approved", "export"])
        docs = self.c.get("/api/documents-summary").json()
        self.assertEqual({x["source"] for x in docs}, {"email", "upload"})

    def test_review_endpoint_logs_and_exports(self):
        out = tempfile.mkdtemp()
        workflow.save_config({"export_on_approve": {"enabled": True, "dir": out, "format": "json"}})
        d = make_doc("c.pdf", GOOD); store.save_doc(d)
        self.c.post(f"/api/documents/{d['id']}/review", json={"review": "approved"})
        self.assertEqual(len(list(Path(out).glob("*.json"))), 1)
        self.assertEqual(store.load_doc(d["id"])["status"], "reviewed")


if __name__ == "__main__":
    unittest.main()
