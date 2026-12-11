"""Connector framework + Zoho Books, against a fake Zoho (no network).
Run from backend/:  python -m unittest tests.test_integrations -v"""
import os, sys, tempfile, time, unittest, urllib.parse
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

from starlette.testclient import TestClient  # noqa: E402
from app import events, store  # noqa: E402
from app.integrations import mapping, registry, store as istore, sync  # noqa: E402
from app.main import app  # noqa: E402


def fld(k, v, page=0):
    return {"id": k[:6], "page": page, "key": {"text": k, "bbox": [0, 0, 1, 1]}, "value": {"text": v, "bbox": [1, 0, 2, 1]},
            "type": "text", "confidence": 0.95, "source": "auto"}


def table(rows):
    cells = lambda vals: {"cells": [{"text": v, "bbox": None} for v in vals]}  # noqa: E731
    return {"id": "t1", "page": 0, "bbox": [0, 0, 1, 1], "edges": [0, 1, 2, 3, 4], "has_header": True,
            "header": cells(["Description", "Qty", "Unit price", "Amount"]), "rows": [cells(r) for r in rows],
            "columns": ["Description", "Qty", "Unit price", "Amount"]}


def make_doc(fields, tables=(), name="acme.pdf"):
    d = {"id": store.new_id(), "filename": name, "created": store.now(), "status": "extracted", "pages": [],
         "fields": fields, "tables": list(tables), "template": {"name": "Acme Supplies", "score": 0.95}}
    store.save_doc(d)
    store.doc_dir(d["id"]).joinpath("original.pdf").write_bytes(b"%PDF-1.4 fake")
    return d


class FakeZoho:
    """Records calls; answers like Zoho Books v3."""
    def __init__(self):
        self.calls, self.vendors, self.bills = [], [], []

    def __call__(self, method, url, headers=None, params=None, json_body=None, form=None, files=None, timeout=40):
        u = urllib.parse.urlparse(url)
        self.calls.append((method, u.netloc + u.path, dict(params or {}), json_body, form, files))
        if u.path == "/oauth/v2/token":
            if form["grant_type"] == "authorization_code":
                return 200, {"access_token": "AT1", "refresh_token": "RT1", "api_domain": "https://www.zohoapis.in", "expires_in": 3600}
            return 200, {"access_token": "AT2", "expires_in": 3600}
        p = u.path.replace("/books/v3", "")
        if p == "/organizations":
            return 200, {"code": 0, "organizations": [{"organization_id": "600", "name": "Harbor Logistics", "currency_code": "INR"}]}
        if p == "/chartofaccounts":
            return 200, {"code": 0, "chartofaccounts": [{"account_id": "11", "account_name": "Office Supplies", "account_type": "expense"},
                                                       {"account_id": "12", "account_name": "Sales", "account_type": "income"}]}
        if p == "/settings/taxes":
            return 200, {"code": 0, "taxes": [{"tax_id": "77", "tax_name": "GST18", "tax_percentage": 18}]}
        if p == "/contacts" and method == "GET":
            name = (params or {}).get("contact_name_contains", "").casefold()
            return 200, {"code": 0, "contacts": [v for v in self.vendors if name in v["contact_name"].casefold()]}
        if p == "/contacts" and method == "POST":
            v = {"contact_id": str(900 + len(self.vendors)), "contact_name": json_body["contact_name"]}
            self.vendors.append(v)
            return 201, {"code": 0, "contact": v}
        if p == "/bills" and method == "GET":
            return 200, {"code": 0, "bills": [b for b in self.bills if b["bill_number"] == params.get("bill_number") and b["vendor_id"] == params.get("vendor_id")]}
        if p == "/bills" and method == "POST":
            if not json_body.get("line_items"):
                return 400, {"code": 4, "message": "line items required"}
            total = round(sum(i["quantity"] * i["rate"] for i in json_body["line_items"]) + (json_body.get("adjustment") or 0), 2)
            b = {"bill_id": str(5000 + len(self.bills)), "bill_number": json_body["bill_number"], "vendor_id": json_body["vendor_id"], "total": total, "body": json_body}
            self.bills.append(b)
            return 201, {"code": 0, "bill": b}
        if p.endswith("/attachment"):
            return 200, {"code": 0, "message": "attached"}
        return 404, {"code": 1, "message": "not found " + p}


class MappingTest(unittest.TestCase):
    def test_amounts(self):
        for s, v in [("$4,815.72", 4815.72), ("1.234,50 €", 1234.5), ("₹ 1,23,456", 123456.0), ("(12.00)", -12.0), ("abc", None), ("12,50", 12.5)]:
            self.assertEqual(mapping.parse_amount(s), v, s)

    def test_dates(self):
        for s, v in [("03 Nov 2026", "2026-11-03"), ("O3 Dec 2O26", "2026-12-03"), ("2026-11-03", "2026-11-03"), ("03/04/2026", "2026-04-03"),
                     ("November 3, 2026", "2026-11-03"), ("31.12.26", "2026-12-31"), ("next week", None)]:
            self.assertEqual(mapping.parse_date(s), v, s)
        self.assertEqual(mapping.parse_date("03/04/2026", day_first=False), "2026-03-04")

    def test_invoice(self):
        d = make_doc([fld("Invoice Number", "INV-1"), fld("Invoice Date", "03 Nov 2026"), fld("Total", "$116.00"), fld("Tax", "$16.00")],
                     [table([["Paper", "2", "25.00", "50.00"], ["Toner", "1", "50.00", "50.00"], ["Subtotal", "", "", "100.00"]])])
        inv = mapping.invoice_from_doc(d)
        self.assertEqual((inv["vendor"], inv["number"], inv["date"], inv["total"], inv["tax"]), ("Acme Supplies", "INV-1", "2026-11-03", 116.0, 16.0))
        self.assertEqual([l["description"] for l in inv["lines"]], ["Paper", "Toner"])
        self.assertEqual(inv["currency"], "USD")


class ZohoTest(unittest.TestCase):
    def setUp(self):
        for f in ("integrations.json", "integration_sent.json", "integration_log.json"):
            (store.DATA_DIR / f).unlink(missing_ok=True)
        self.fake = FakeZoho()
        registry.HTTP["request"] = self.fake
        self.c = TestClient(app)
        self.c.put("/api/integrations/zoho_books", json={"enabled": True, "config": {"client_id": "CID", "client_secret": "SECRET", "data_center": "in"}})

    def connect(self):
        r = self.c.post("/api/integrations/zoho_books/connect").json()
        q = urllib.parse.parse_qs(urllib.parse.urlparse(r["authUrl"]).query)
        self.assertTrue(r["authUrl"].startswith("https://accounts.zoho.in/oauth/v2/auth"))
        self.assertEqual((q["access_type"][0], q["scope"][0]), ("offline", "ZohoBooks.fullaccess.all"))
        cb = self.c.get("/api/integrations/oauth/callback", params={"code": "C1", "state": q["state"][0], "accounts-server": "https://accounts.zoho.in"})
        self.assertEqual(cb.status_code, 200, cb.text)
        self.c.put("/api/integrations/zoho_books", json={"config": {"expense_account_id": "11"}})

    def test_connect_masks_secrets_and_picks_org(self):
        self.connect()
        z = next(i for i in self.c.get("/api/integrations").json()["integrations"] if i["id"] == "zoho_books")
        self.assertTrue(z["status"]["connected"])
        self.assertEqual(z["config"]["organization_id"], "600")
        self.assertEqual(z["config"]["client_secret"], "")
        self.assertTrue(z["config"]["client_secret__set"])
        self.assertNotIn("RT1", str(z))
        # a blank secret in a later save keeps the stored one
        self.c.put("/api/integrations/zoho_books", json={"config": {"client_secret": ""}})
        self.assertEqual(istore.load("zoho_books")["config"]["client_secret"], "SECRET")
        opts = self.c.get("/api/integrations/zoho_books/options").json()["options"]
        self.assertEqual([o["value"] for o in opts["expense_account_id"]], ["11"])
        self.assertTrue(self.c.post("/api/integrations/zoho_books/test").json()["ok"])

    def test_push_creates_vendor_bill_and_attachment(self):
        self.connect()
        d = make_doc([fld("Invoice Number", "INV-9"), fld("Invoice Date", "03 Nov 2026"), fld("Due Date", "O3 Dec 2O26"), fld("Total", "$116.01"), fld("Tax", "16.00")],
                     [table([["Paper", "2", "25.00", "50.00"], ["Toner", "1", "50.00", "50.00"]])])
        r = self.c.post(f"/api/integrations/zoho_books/push/{d['id']}").json()
        self.assertTrue(r["ok"], r)
        body = self.fake.bills[0]["body"]
        self.assertEqual((body["bill_number"], body["date"], body["due_date"], body["vendor_id"]), ("INV-9", "2026-11-03", "2026-12-03", "900"))
        self.assertEqual([i["description"] for i in body["line_items"]], ["Paper", "Toner", "Tax"])
        self.assertAlmostEqual(body["adjustment"], 0.01)
        self.assertEqual(self.fake.bills[0]["total"], 116.01)
        self.assertTrue(any(c[1].endswith("/attachment") and c[5] for c in self.fake.calls))
        self.assertIn("books.zoho.in/app/600#/bills/5000", r["url"])
        # second send is skipped, a forced one finds the existing bill instead of duplicating it
        self.assertTrue(self.c.post(f"/api/integrations/zoho_books/push/{d['id']}").json()["skipped"])
        r3 = self.c.post(f"/api/integrations/zoho_books/push/{d['id']}", json={"force": True}).json()
        self.assertIn("already in Zoho Books", r3["message"])
        self.assertEqual(len(self.fake.bills), 1)
        self.assertEqual(len(self.fake.vendors), 1)

    def test_missing_number_fails_cleanly(self):
        self.connect()
        d = make_doc([fld("Total", "$10")])
        r = self.c.post(f"/api/integrations/zoho_books/push/{d['id']}")
        self.assertEqual(r.status_code, 422)
        self.assertIn("invoice number", r.json()["message"])
        bad = make_doc([fld("Invoice Number", "Invoice Date:"), fld("Total", "$10")])
        msg = self.c.post(f"/api/integrations/zoho_books/push/{bad['id']}").json()["message"]
        self.assertIn("does not look like an invoice number", msg)
        self.assertFalse(self.c.get("/api/integrations/zoho_books/log").json()["log"][0]["ok"])

    def test_token_refresh(self):
        self.connect()
        rec = istore.load("zoho_books"); rec["secrets"]["expires_at"] = time.time() - 10; istore.save("zoho_books", rec)
        self.assertTrue(self.c.post("/api/integrations/zoho_books/test").json()["ok"])
        self.assertEqual(istore.load("zoho_books")["secrets"]["access_token"], "AT2")

    def test_send_on_approve_via_event(self):
        self.connect()
        self.c.put("/api/integrations/zoho_books", json={"config": {"push_on_approve": True}})
        d = make_doc([fld("Invoice Number", "INV-77"), fld("Total", "$5.00")])
        sync.worker.stop(); sync.worker.thread = None              # run inline
        events.emit("document.approved", doc=d, by="reviewer")
        self.assertEqual([b["bill_number"] for b in self.fake.bills], ["INV-77"])
        self.assertTrue(istore.for_doc(d["id"])["zoho_books"]["ok"])

    def test_preview(self):
        d = make_doc([fld("Invoice Number", "INV-5"), fld("Total", "1.234,50 €")])
        p = self.c.get(f"/api/integrations/zoho_books/preview/{d['id']}").json()
        self.assertEqual((p["number"], p["total"], p["currency"]), ("INV-5", 1234.5, "EUR"))


if __name__ == "__main__":
    unittest.main()
