"""Offline tests for the extraction + learning logic (no Tesseract needed).
Run from backend/:  python -m unittest discover -s tests -v
"""
import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

from app import extract, learning, store  # noqa: E402

CH = 12  # px per character


def line(y, *cells, h=24):
    """cells: (x, 'text with spaces'). Returns word dicts."""
    out = []
    for x, text in cells:
        for w in text.split(" "):
            out.append({"text": w, "bbox": [x, y, CH * len(w), h], "conf": 95.0})
            x += CH * (len(w) + 1)
    return out


def page():
    ws = []
    ws += line(40, (40, "ACME Corp"), h=40)
    ws += line(200, (600, "Invoice No: INV-9"))
    ws += line(230, (600, "Date:2024-01-02"))
    ws += line(300, (40, "Bill To:"))
    ws += line(330, (40, "Globex Inc"))
    ws += line(360, (40, "1 Main St"))
    ws += line(500, (40, "Description"), (500, "Qty"), (700, "Price"))
    ws += line(540, (40, "Widget"), (500, "2"), (700, "$5.00"))
    ws += line(700, (600, "Subtotal"), (900, "$10.00"))
    ws += line(730, (600, "Total Due"), (900, "$11.00"))
    for i, w in enumerate(ws):
        w["id"] = i
    return ws


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.fields = {extract.canonical_name(f["key"]["text"]): f for f in extract.extract_fields(page(), 1200, 1600)}

    def test_colon_pairs(self):
        self.assertEqual(self.fields["invoice_number"]["value"]["text"], "INV-9")
        self.assertEqual(self.fields["invoice_date"]["value"]["text"], "2024-01-02")  # glued 'Date:2024-01-02'

    def test_address_block(self):
        self.assertEqual(self.fields["bill_to"]["value"]["text"], "Globex Inc, 1 Main St")

    def test_totals_and_types(self):
        self.assertEqual(self.fields["total"]["value"]["text"], "$11.00")
        self.assertEqual(self.fields["total"]["type"], "amount")
        self.assertEqual(self.fields["invoice_date"]["type"], "date")

    def test_table_rows_not_paired(self):
        keys = [f["key"]["text"] for f in self.fields.values()]
        self.assertNotIn("Widget", keys)
        self.assertNotIn("Description", keys)

    def test_vendor_guess(self):
        self.assertEqual(self.fields["vendor_name"]["value"]["text"], "ACME Corp")

    def test_parenthetical_label_normalised(self):
        self.assertEqual(extract.norm_label("Tax (10%)"), "tax")
        self.assertEqual(extract.canonical_name("P.O. Number"), "po_number")


class LearningTests(unittest.TestCase):
    def test_learn_and_reapply(self):
        store.init()
        ws = page()
        doc = {"id": store.new_id(), "filename": "a.png", "template": None,
               "pages": [{"index": 0, "width": 1200, "height": 1600, "words": ws}]}
        doc["fields"] = extract.extract_fields(ws, 1200, 1600)
        doc["auto_labels"] = learning.label_set(doc["fields"])
        doc["header_tokens"] = learning.header_tokens(ws, 1600)
        doc["page_tokens"] = learning.page_tokens(ws)
        doc["fields"] = [f for f in doc["fields"] if f["key"]["text"] != "Subtotal"]  # user rejects Subtotal
        doc["fields"].append(dict(doc["fields"][0], id="dup"))  # duplicate must be ignored
        info = learning.learn(doc)
        self.assertEqual(info["samples"], 1)

        # same layout, different values -> template matches and rejected label stays rejected
        ws2 = [dict(w, text=w["text"].replace("INV-9", "INV-77")) for w in page()]
        auto = extract.extract_fields(ws2, 1200, 1600)
        m = learning.match_template(learning.header_tokens(ws2, 1600), learning.label_set(auto))
        self.assertIsNotNone(m)
        merged = learning.apply_template(m["id"], {"width": 1200, "height": 1600, "words": ws2}, auto)
        by = {extract.canonical_name(f["key"]["text"]): f for f in merged}
        self.assertEqual(by["invoice_number"]["value"]["text"], "INV-77")
        self.assertEqual(by["invoice_number"]["source"], "template")
        self.assertNotIn("subtotal", by)

        # logo-only header (no header text) must still match via whole-page fingerprint
        m2 = learning.match_template([], learning.label_set(auto), learning.page_tokens(ws2))
        self.assertIsNotNone(m2)

        # an unrelated vendor must not match
        other = line(40, (40, "Zephyr Logistics Ltd"), h=40) + line(200, (600, "Invoice No: 5"))
        for i, w in enumerate(other): w["id"] = i
        self.assertIsNone(learning.match_template(learning.header_tokens(other, 1600), ["invoice no"]))


if __name__ == "__main__":
    unittest.main()
