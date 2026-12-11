"""Tests for the OCR recovery layers: tables whose headings Tesseract cannot read (light text on dark / coloured bars),
small print, skewed scans, misread cells. Images are drawn here, so no fixtures are needed.
Run from backend/:  python -m unittest discover -s tests -v"""
import os, shutil, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

import cv2, numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402
from app import ocr, ocr_engines, recover, tables  # noqa: E402

FONT, FONTB = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
HDR = ["Item Code", "Description", "Qty", "Unit Price", "Discount", "Amount"]
ROWS = [["A-1001", "Hydraulic valve assembly", "4", "220.00", "5%", "836.00"],
        ["B-2040", "Gasket pack (20 pcs)", "20", "3.40", "0%", "68.00"],
        ["C-3310", "Pressure sensor 0-10bar", "6", "41.25", "10%", "222.75"],
        ["D-4120", "Steel flange", "12", "18.90", "0%", "226.80"]]
XS = [60, 230, 640, 760, 930, 1070, 1230]
HAVE_TESS = shutil.which("tesseract") is not None and os.path.exists(FONT)


def table_image(bg=(20, 40, 90), fg=(255, 255, 255), grid=(120, 120, 120), size=22, header=True, rot=0.0, raw=False):
    img = Image.new("RGB", (1300, 600), "white"); d = ImageDraw.Draw(img)
    fh, fb = ImageFont.truetype(FONTB, size), ImageFont.truetype(FONT, size)
    y0, rh = 100, int(size * 2.4)
    if header:
        d.rectangle([XS[0], y0, XS[-1], y0 + rh], fill=bg)
        for i, h in enumerate(HDR):
            d.text((XS[i] + 10, y0 + rh // 2 - size // 2 - 2), h, font=fh, fill=fg)
    for r, row in enumerate(ROWS):
        y = y0 + rh * (r + 1 if header else r)
        for i, v in enumerate(row):
            x = XS[i] + 10 if i < 2 else XS[i + 1] - 10 - d.textlength(v, font=fb)
            d.text((x, y + rh // 2 - size // 2 - 2), v, font=fb, fill=(0, 0, 0))
    if grid:
        n = len(ROWS) + (1 if header else 0)
        for r in range(n + 1): d.line([XS[0], y0 + rh * r, XS[-1], y0 + rh * r], fill=grid)
        for x in XS: d.line([x, y0, x, y0 + rh * n], fill=grid)
    a = np.array(img)
    if rot:
        M = cv2.getRotationMatrix2D((650, 300), rot, 1); a = cv2.warpAffine(a, M, (1300, 600), borderValue=(255, 255, 255))
    out = tempfile.mktemp(suffix=".png"); Image.fromarray(a).save(out)
    return Image.open(out).convert("RGB") if raw else ocr.load_image(out)


def pipeline(img, engine=None):
    words = ocr.ocr_words(img)
    gray = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2GRAY)
    tb = tables.detect(words, 0, gray)
    recover.refine_tables(tb, img, engine)
    return words, tb


def grid_of(t):
    return [c["text"] for c in t["header"]["cells"]], [[c["text"] for c in r["cells"]] for r in t["rows"]]


@unittest.skipUnless(HAVE_TESS, "needs tesseract and DejaVu fonts")
class EndToEnd(unittest.TestCase):
    def check(self, img, min_cells=20):
        _, tb = pipeline(img)
        self.assertEqual(len(tb), 1)
        hdr, rows = grid_of(tb[0])
        self.assertEqual(hdr, HDR)
        ok = sum(a == b for r, tr in zip(rows, ROWS) for a, b in zip(r, tr))
        self.assertGreaterEqual(ok, min_cells, rows)
        return tb[0]

    def test_white_text_on_dark_navy_header(self):
        self.check(table_image())

    def test_white_text_on_orange_header_without_grid(self):
        self.check(table_image(bg=(230, 120, 20), grid=None))

    def test_dark_header_is_invisible_to_plain_tesseract(self):
        """Guards the reason this module exists: without the recovery pass the heading is not read at all."""
        img = table_image()
        gray = ocr._prep(img)
        plain = {w["text"].lower() for w in ocr._one_pass(gray, "11")}
        self.assertFalse({"description", "amount"} & plain)

    def test_skewed_scan_is_straightened(self):
        gray = lambda im: cv2.cvtColor(np.array(im), cv2.COLOR_RGB2GRAY)
        raw = table_image(rot=0.8, raw=True)
        self.assertAlmostEqual(abs(ocr.skew_angle(gray(raw))), 0.8, delta=0.3)       # detected on the raw scan
        straight = ocr.deskew(raw)
        self.assertLess(abs(ocr.skew_angle(gray(straight))), 0.3)                    # and removed
        self.check(table_image(rot=0.8), min_cells=18)                               # so the table reads cleanly

    def test_straight_page_is_not_touched(self):
        raw = table_image(raw=True)
        self.assertLess(abs(ocr.skew_angle(cv2.cvtColor(np.array(raw), cv2.COLOR_RGB2GRAY))), 0.25)
        self.assertIs(ocr.deskew(raw), raw)

    def test_grid_lines_do_not_become_tokens(self):
        words, _ = pipeline(table_image())
        self.assertFalse([w for w in words if ocr.is_junk(w["text"])])

    def test_unreadable_header_is_recovered_from_the_image(self):
        img = table_image()
        words = ocr.ocr_words(img)
        body = [w for w in words if w["bbox"][1] > 200]                  # pretend OCR missed the whole heading
        gray = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2GRAY)
        tb = tables.detect(body, 0, gray)
        self.assertEqual(len(tb), 1)
        self.assertFalse(tb[0]["has_header"])
        self.assertTrue(tb[0].get("headerless"))
        self.assertTrue(recover.fill_header(tb[0], img))
        self.assertEqual(grid_of(tb[0])[0], HDR)

    def test_table_without_any_header_row_is_still_extracted(self):
        img = table_image(header=False)
        words = ocr.ocr_words(img)
        tb = tables.detect(words, 0, cv2.cvtColor(np.array(img), cv2.COLOR_RGB2GRAY))
        self.assertEqual(len(tb), 1)
        self.assertEqual(len(tb[0]["rows"]), len(ROWS))
        self.assertEqual([c["text"] for c in tb[0]["header"]["cells"]][:2], ["Column 1", "Column 2"])

    def test_find_bars(self):
        gray = cv2.cvtColor(np.array(table_image()), cv2.COLOR_RGB2GRAY)
        bars = recover.find_bars(gray)
        self.assertEqual(len(bars), 1)
        plain = cv2.cvtColor(np.array(table_image(bg=(255, 255, 255), fg=(0, 0, 0))), cv2.COLOR_RGB2GRAY)
        self.assertEqual(recover.find_bars(plain), [])

    def test_empty_cell_is_re_read_from_the_image(self):
        img = table_image()
        _, tb = pipeline(img)
        t = tb[0]
        original = t["rows"][1]["cells"][3]["text"]
        t["rows"][1]["cells"][3].update(text="", bbox=None)
        self.assertGreaterEqual(recover.fill_cells(t, img), 1)
        self.assertEqual(t["rows"][1]["cells"][3]["text"], original)
        self.assertTrue(t["rows"][1]["cells"][3]["recovered"])


class Units(unittest.TestCase):
    def test_snap_header(self):
        self.assertEqual(tables.snap_header("Qry"), "Qty")
        self.assertEqual(tables.snap_header("Untt Price"), "Unit Price")
        self.assertEqual(tables.snap_header("item Code"), "Item Code")
        self.assertEqual(tables.snap_header("Hydraulic"), "Hydraulic")        # not near the vocabulary: left alone

    def test_repair_columns_fixes_lookalikes_only_in_patterned_columns(self):
        mk = lambda vals: {"edges": [0, 10, 20], "has_header": False,
                           "rows": [{"cells": [{"text": v}, {"text": "free text " + str(i)}]} for i, v in enumerate(vals)]}
        t = mk(["A-1001", "B-2040", "C-3310", "€-5005", "F-60O1"])
        self.assertEqual(tables.repair_columns(t), 2)
        self.assertEqual([r["cells"][0]["text"] for r in t["rows"]], ["A-1001", "B-2040", "C-3310", "E-5005", "F-6001"])
        self.assertEqual(t["rows"][3]["cells"][0]["raw"], "€-5005")
        t2 = mk(["alpha", "beta-1", "gamma 22", "delta", "x"])                  # no dominant shape: untouched
        self.assertEqual(tables.repair_columns(t2), 0)

    def test_merge_words_upgrade_only_when_clearly_better(self):
        base = [{"text": "%", "bbox": [10, 10, 20, 10], "conf": 40}]
        better = [{"text": "5%", "bbox": [10, 10, 24, 10], "conf": 90}]
        self.assertEqual(recover.merge_words(base, better)[0]["text"], "%")
        self.assertEqual(recover.merge_words(base, better, upgrade=True)[0]["text"], "5%")
        slight = [{"text": "9%", "bbox": [10, 10, 24, 10], "conf": 44}]
        self.assertEqual(recover.merge_words(base, slight, upgrade=True)[0]["text"], "%")

    def test_suspicious(self):
        s = recover._suspicious
        self.assertTrue(s("", True)); self.assertTrue(s("%", False)); self.assertTrue(s("2 20.00", True)); self.assertTrue(s("a|b", False))
        self.assertFalse(s("220.00", True)); self.assertFalse(s("5%", True)); self.assertFalse(s("Gasket pack", False))

    def test_junk_tokens(self):
        for t in ("|", "||", "_", "[", "¦"):
            self.assertTrue(ocr.is_junk(t))
        for t in ("-", "+", "I", "1", "A|B"):
            self.assertFalse(ocr.is_junk(t))


@unittest.skipUnless(HAVE_TESS, "needs tesseract and DejaVu fonts")
class NeuralFallback(unittest.TestCase):
    """The neural engines cannot be installed in CI, so a fake engine stands in for them."""

    def test_engine_is_used_for_cells_tesseract_cannot_read_and_is_given_the_crop(self):
        img = table_image()
        _, tb = pipeline(img)
        t = tb[0]
        cell = t["rows"][0]["cells"][1]
        cell.update(text="", bbox=None)
        seen = []

        def fake_read(engine_id, pil):
            seen.append((engine_id, pil.size))
            return [{"text": "Hydraulic valve", "bbox": [5, 5, 120, 20], "conf": 95.0}]
        real, real_tess = ocr_engines.read_words, recover._tess
        ocr_engines.read_words = fake_read
        recover._tess = lambda *a, **k: []                        # Tesseract finds nothing in that cell
        try:
            self.assertGreaterEqual(recover.fill_cells(t, img, engine="rapidocr"), 1)
        finally:
            ocr_engines.read_words, recover._tess = real, real_tess
        self.assertEqual(cell["text"], "Hydraulic valve")
        self.assertEqual(seen[0][0], "rapidocr")
        self.assertGreater(seen[0][1][0], 100)                    # a cell-sized crop, upscaled, not the whole page

    def test_region_reread_with_engine_replaces_words_in_the_box_only(self):
        words = [{"text": "junk", "bbox": [100, 100, 40, 12], "conf": 90.0}, {"text": "keep", "bbox": [900, 900, 40, 12], "conf": 90.0}]
        real = ocr_engines.read_words
        ocr_engines.read_words = lambda e, im: [{"text": "Qty", "bbox": [10, 10, 30, 12], "conf": 99.0}]
        try:
            out = recover.reread_table_words(words, np.full((1000, 1000, 3), 255, np.uint8), [90, 90, 200, 60], engine="easyocr")
        finally:
            ocr_engines.read_words = real
        self.assertEqual(sorted(w["text"] for w in out), ["Qty", "keep"])

    def test_fallback_engine_env(self):
        os.environ["OCR_FALLBACK_ENGINE"] = "nonexistent"
        try:
            self.assertIsNone(ocr_engines.fallback_engine())
            os.environ["OCR_FALLBACK_ENGINE"] = "off"
            self.assertIsNone(ocr_engines.fallback_engine())
        finally:
            del os.environ["OCR_FALLBACK_ENGINE"]


if __name__ == "__main__":
    unittest.main()
