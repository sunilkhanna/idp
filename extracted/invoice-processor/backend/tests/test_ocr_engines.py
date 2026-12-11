"""Offline tests for the OCR engine layer. The neural engines are not installed in CI, so their *result parsers* are
tested against the documented output formats of each library, and engine selection is tested with fake engines.
Run from backend/:  python -m unittest discover -s tests -v"""
import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
from app import ocr_engines as oe  # noqa: E402

POLY = lambda x, y, w, h: [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


class ParserTests(unittest.TestCase):
    def test_split_line_divides_box_by_character_width(self):
        ws = oe.split_line("Invoice No: 123", [100, 50, 300, 30], 90)
        self.assertEqual([w["text"] for w in ws], ["Invoice", "No:", "123"])
        self.assertEqual(ws[0]["bbox"][0], 100)
        self.assertTrue(all(a["bbox"][0] + a["bbox"][2] <= b["bbox"][0] for a, b in zip(ws, ws[1:])))   # no overlap
        self.assertLessEqual(ws[-1]["bbox"][0] + ws[-1]["bbox"][2], 401)
        self.assertEqual({w["bbox"][1] for w in ws}, {50})

    def test_easyocr_format(self):
        out = oe.parse_easyocr([(POLY(10, 20, 200, 30), "Total Due", 0.97), (POLY(300, 20, 90, 30), "$1,215.50", 0.88), (POLY(0, 0, 5, 5), "  ", 0.5)])
        self.assertEqual([w["text"] for w in out], ["Total", "Due", "$1,215.50"])
        self.assertAlmostEqual(out[0]["conf"], 97.0)
        self.assertEqual(out[2]["bbox"], [300, 20, 90, 30])

    def test_rapidocr_old_and_new_formats(self):
        old = ([[POLY(10, 10, 100, 20), "Hello world", "0.95"]], [0.1])
        self.assertEqual([w["text"] for w in oe.parse_rapidocr(old)], ["Hello", "world"])
        self.assertEqual(oe.parse_rapidocr((None, None)), [])

        class Out:   # rapidocr >= 1.4
            boxes = [np.array(POLY(5, 5, 60, 20), dtype=float)]; txts = ["Qty"]; scores = [0.99]
        self.assertEqual(oe.parse_rapidocr(Out())[0]["bbox"], [5, 5, 60, 20])

        class Empty:
            boxes = None; txts = None; scores = None
        self.assertEqual(oe.parse_rapidocr(Empty()), [])

    def test_paddleocr_2x_and_3x_formats(self):
        v2 = [[[POLY(10, 10, 120, 24), ("Invoice Date", 0.99)], [POLY(200, 10, 100, 24), ("2024-03-15", 0.97)]]]
        self.assertEqual([w["text"] for w in oe.parse_paddleocr(v2)], ["Invoice", "Date", "2024-03-15"])
        v3 = [{"rec_texts": ["Subtotal", "$10.00"], "rec_scores": [0.9, 0.8],
               "rec_polys": [np.array(POLY(10, 10, 80, 20)), np.array(POLY(120, 10, 60, 20))]}]
        out = oe.parse_paddleocr(v3)
        self.assertEqual([w["text"] for w in out], ["Subtotal", "$10.00"])
        self.assertAlmostEqual(out[1]["conf"], 80.0)
        self.assertEqual(oe.parse_paddleocr([None]), [])
        self.assertEqual(oe.parse_paddleocr([]), [])

    def test_doctr_relative_geometry(self):
        export = {"pages": [{"blocks": [{"lines": [{"words": [
            {"value": "Total", "confidence": 0.99, "geometry": ((0.1, 0.2), (0.2, 0.25))},
            {"value": "", "confidence": 0.5, "geometry": ((0.3, 0.2), (0.4, 0.25))}]}]}]}]}
        out = oe.parse_doctr(export, 1000, 2000)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["bbox"], [100, 400, 100, 100])


class FakeEngine(oe.Engine):
    def __init__(self, id, words, ok=True, boom=False):
        self.id, self.label, self._w, self._ok, self._boom = id, id.title(), words, ok, boom

    def available(self):
        return (True, "") if self._ok else (False, "Not installed. Install with: pip install fake")

    def read(self, img):
        if self._boom:
            raise RuntimeError("model download failed")
        return [dict(w) for w in self._w]


def W(text, x, y, conf=90, w=None):
    return {"text": text, "bbox": [x, y, w or 12 * len(text), 24], "conf": conf}


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(oe.ENGINES)
        good = [W("Invoice", 40, 40), W("No:", 150, 40), W("INV-1", 200, 40), W("Date:", 40, 80), W("2024-01-02", 120, 80),
                W("Total", 40, 120), W("Due:", 130, 120), W("$10.00", 200, 120)]
        poor = [W("lnvoice", 40, 40, 55), W("INV-1", 200, 40, 60)]
        oe.ENGINES.clear()
        oe.ENGINES.update({"tesseract": FakeEngine("tesseract", poor), "good": FakeEngine("good", good, ),
                           "missing": FakeEngine("missing", [], ok=False), "broken": FakeEngine("broken", [], boom=True)})
        self.img = Image.new("RGB", (800, 600), "white")

    def tearDown(self):
        oe.ENGINES.clear(); oe.ENGINES.update(self._saved)

    def test_resolve(self):
        self.assertEqual(oe.resolve(None), "tesseract")
        self.assertEqual(oe.resolve("auto"), "auto")
        self.assertEqual(oe.resolve("good"), "good")
        with self.assertRaises(oe.EngineUnavailable) as c:
            oe.resolve("missing")
        self.assertIn("pip install fake", str(c.exception))
        with self.assertRaises(oe.EngineUnavailable):
            oe.resolve("nope")

    def test_read_words_wraps_failures(self):
        with self.assertRaises(oe.EngineError) as c:
            oe.read_words("broken", self.img)
        self.assertIn("model download failed", str(c.exception))
        self.assertEqual(len(oe.read_words("good", self.img)), 8)

    def test_normalisation_clamps_and_sorts(self):
        oe.ENGINES["good"]._w = [W("b", 700, 500, w=500), W("a", -20, 10)]
        out = oe.read_words("good", self.img)
        self.assertEqual([w["text"] for w in out], ["a", "b"])
        self.assertTrue(all(w["bbox"][0] >= 0 and w["bbox"][0] + w["bbox"][2] <= 800 for w in out))

    def test_compare_picks_the_engine_that_finds_more(self):
        best, reports = oe.compare(self.img)       # default = every available engine
        self.assertEqual(best, "good")
        by = {r["id"]: r for r in reports}
        self.assertGreater(by["good"]["fields"], by["tesseract"]["fields"])
        self.assertNotIn("missing", by)             # unavailable engines are skipped, not reported as failures
        self.assertIsNotNone(by["broken"]["error"])  # failures are reported, not raised
        self.assertEqual(reports[0]["id"], "good")
        self.assertTrue(any("INV-1" in p for p in by["good"]["preview"]))

    def test_compare_with_all_failing_returns_default(self):
        oe.ENGINES.pop("good")
        best, reports = oe.compare(self.img, ["broken"])
        self.assertEqual(best, "tesseract")


if __name__ == "__main__":
    unittest.main()
