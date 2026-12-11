"""Offline tests for table detection/extraction (no Tesseract needed).  python -m unittest discover -s tests -v"""
import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

from app import tables  # noqa: E402

CH = 12


def line(y, *cells, h=24):
    out = []
    for x, text in cells:
        for w in text.split(" "):
            out.append({"text": w, "bbox": [x, y, CH * len(w), h], "conf": 95.0})
            x += CH * (len(w) + 1)
    return out


def page():
    ws = []
    ws += line(100, (40, "Invoice No: 7"))
    ws += line(300, (40, "Description"), (500, "Qty"), (650, "Unit Price"), (900, "Amount"))
    ws += line(340, (40, "Widget"), (520, "2"), (700, "$5.00"), (950, "$10.00"))
    ws += line(380, (40, "Gadget with a long"), (520, "10"), (700, "$1.50"), (950, "$15.00"))
    ws += line(404, (40, "wrapped description"))                       # continuation line
    ws += line(444, (40, "Service"), (520, "1"), (700, "$80.00"), (950, "$80.00"))
    ws += line(560, (700, "Subtotal"), (950, "$105.00"))                 # ends the table
    ws += line(590, (700, "Total Due"), (950, "$105.00"))
    ws += line(700, (40, "Payment Terms: Net 30"))
    for i, w in enumerate(ws):
        w["id"] = i
    return ws


class TableTests(unittest.TestCase):
    def setUp(self):
        self.ws = page()
        self.found = tables.detect(self.ws)

    def test_finds_one_table_and_stops_before_totals(self):
        self.assertEqual(len(self.found), 1)
        t = self.found[0]
        self.assertEqual(tables.column_names(t), ["Description", "Qty", "Unit Price", "Amount"])
        self.assertEqual(len(t["rows"]), 3)
        self.assertNotIn("Subtotal", " ".join(c["text"] for r in t["rows"] for c in r["cells"]))

    def test_cells_and_wrapped_line(self):
        rows = tables.table_rows_as_dicts(self.found[0])
        self.assertEqual(rows[0], {"Description": "Widget", "Qty": "2", "Unit Price": "$5.00", "Amount": "$10.00"})
        self.assertEqual(rows[1]["Description"], "Gadget with a long wrapped description")
        self.assertEqual(rows[1]["Qty"], "10")

    def test_column_types(self):
        self.assertEqual([c["type"] for c in self.found[0]["columns"]], ["text", "number", "amount", "amount"])

    def test_key_value_header_row_is_not_a_table(self):
        ws = line(100, (40, "Invoice No"), (400, "Date"), (700, "Due Date")) + line(140, (40, "INV-1"), (400, "2024-01-01"), (700, "2024-02-01"))
        for i, w in enumerate(ws): w["id"] = i
        self.assertEqual(tables.detect(ws), [])

    def test_user_region_without_header(self):
        ws = line(100, (40, "Alpha"), (400, "10"), (700, "$5.00")) + line(140, (40, "Beta"), (400, "20"), (700, "$6.00"))
        for i, w in enumerate(ws): w["id"] = i
        t = tables.extract_region(ws, [30, 90, 800, 90])
        self.assertFalse(t["has_header"])
        self.assertEqual(tables.column_names(t), ["Column 1", "Column 2", "Column 3"])
        self.assertEqual(len(t["rows"]), 2)

    def test_explicit_edges_override_detection(self):
        t0 = self.found[0]
        merged = [t0["edges"][0], t0["edges"][1], t0["edges"][3], t0["edges"][4]]      # drop the Qty|Price divider
        t = tables.extract_region(self.ws, t0["bbox"], edges=merged, header=True)
        self.assertEqual(len(t["edges"]) - 1, 3)
        self.assertEqual(t["rows"][0]["cells"][1]["text"], "2 $5.00")                    # Qty + Price merged

    def test_empty_region(self):
        self.assertIsNone(tables.extract_region(self.ws, [0, 600, 50, 50]))

    def test_learned_template_rebuilds_longer_table(self):
        t0 = self.found[0]
        learned = tables.learnable(t0, 1200, 1600)
        ws = [w for w in self.ws if w["bbox"][1] < 540]                               # same invoice without the totals block
        ws += line(484, (40, "Extra row"), (520, "5"), (700, "$2.00"), (950, "$10.00"))
        for i, w in enumerate(ws): w["id"] = i
        auto = tables.detect(ws)
        out = tables.from_template([learned], 1200, 1600, ws, None, auto)
        self.assertEqual(len(out[0]["rows"]), 4)
        self.assertEqual(out[0]["source"], "template")


if __name__ == "__main__":
    unittest.main()
