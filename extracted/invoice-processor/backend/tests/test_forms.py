"""Offline tests for the handwritten-forms module (OpenCV only; no Tesseract / models needed).
Run from backend/:  python -m unittest discover -s tests -v"""
import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

import cv2
import numpy as np

from app import forms, htr  # noqa: E402


def blank_form():
    img = np.full((1100, 800, 3), 255, np.uint8)
    cv2.putText(img, "REGISTRATION FORM", (60, 90), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 0), 3)
    cv2.putText(img, "Name:", (60, 220), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)
    cv2.line(img, (200, 230), (740, 230), (0, 0, 0), 2)                       # underline
    cv2.putText(img, "Phone:", (60, 340), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)
    cv2.rectangle(img, (200, 300), (500, 350), (0, 0, 0), 2)                  # box
    cv2.rectangle(img, (200, 430), (232, 462), (0, 0, 0), 2)                  # checkbox
    cv2.putText(img, "Agree", (245, 455), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)
    for i in range(6):                                                        # extra printed structure to anchor alignment
        cv2.putText(img, f"Section {i + 1} terms and conditions apply", (60, 560 + i * 60), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
    return img


def words_of(img):
    return [{"text": t, "bbox": b, "conf": 99} for t, b in [
        ("Name:", [60, 195, 105, 30]), ("Phone:", [60, 315, 115, 30]), ("Agree", [245, 430, 95, 30])]]


def scan_of(img, pen=True):
    s = img.copy()
    if pen:
        cv2.putText(s, "Maria", (215, 222), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.4, (150, 40, 20), 3)
        cv2.line(s, (206, 436), (228, 458), (150, 40, 20), 3); cv2.line(s, (228, 436), (206, 458), (150, 40, 20), 3)   # tick the box
    M = cv2.getRotationMatrix2D((400, 550), 2.0, 0.96); M[0, 2] += 20; M[1, 2] -= 14
    s = cv2.warpAffine(s, M, (800, 1100), borderValue=(230, 230, 230))
    return cv2.GaussianBlur(s, (0, 0), 0.7)


class AlignmentTests(unittest.TestCase):
    def test_aligns_rotated_scaled_scan(self):
        ref = blank_form()
        aligned, info = forms.align(scan_of(ref), ref)
        self.assertTrue(info["ok"], info)
        self.assertGreater(info["score"], 0.8)

    def test_handwriting_isolated_from_printed_form(self):
        ref = blank_form()
        aligned, info = forms.align(scan_of(ref), ref)
        hand = forms.isolate_ink(aligned, ref)
        name = hand[190:240, 205:500]
        title = hand[40:110, 60:600]
        self.assertGreater((name > 0).mean(), 0.02)          # pen strokes survive
        self.assertLess((title > 0).mean(), 0.003)           # printed title is gone
        line_strip = hand[226:236, 300:700]
        self.assertLess((line_strip > 0).mean(), 0.02)       # the underline is gone

    def test_wrong_page_scores_low(self):
        ref = blank_form()
        other = np.full_like(ref, 255)
        cv2.putText(other, "A completely different page", (80, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
        self.assertLess(forms.align(other, ref)[1]["score"], 0.45)


class SuggestTests(unittest.TestCase):
    def test_suggests_underline_box_and_checkbox(self):
        img = blank_form()
        fs = forms.suggest_fields(img, words_of(img))
        kinds = {f["name"]: f for f in fs}
        self.assertIn("name", kinds)
        self.assertIn("phone", kinds)
        self.assertEqual(kinds["agree"]["type"], "checkbox")
        self.assertEqual(len([f for f in fs if f["type"] == "checkbox"]), 1)
        self.assertTrue(all(isinstance(f["multiline"], bool) for f in fs))     # must be JSON serialisable
        import json; json.dumps(fs)


class ReadingTests(unittest.TestCase):
    def field(self, **kw):
        return {"id": "f1", "name": "x", "label": "X", "type": "text", "handwritten": True, **kw}

    def test_checkbox(self):
        empty = np.zeros((30, 30), np.uint8)
        ticked = empty.copy(); cv2.line(ticked, (4, 4), (26, 26), 255, 3); cv2.line(ticked, (26, 4), (4, 26), 255, 3)
        self.assertEqual(forms.read_field(self.field(type="checkbox"), empty)["text"], "unchecked")
        self.assertEqual(forms.read_field(self.field(type="checkbox"), ticked)["text"], "checked")

    def test_signature(self):
        sig = np.zeros((40, 300), np.uint8); cv2.polylines(sig, [np.array([[5, 30], [60, 5], [120, 35], [250, 10]])], False, 255, 3)
        self.assertEqual(forms.read_field(self.field(type="signature"), sig)["text"], "present")
        self.assertEqual(forms.read_field(self.field(type="signature"), np.zeros((40, 300), np.uint8))["text"], "absent")

    def test_empty_field(self):
        r = forms.read_field(self.field(), np.zeros((40, 300), np.uint8))
        self.assertEqual((r["status"], r["text"]), ("empty", ""))

    def test_number_cleanup(self):
        self.assertEqual(forms.clean_number("9B76S43 2lO")[0], "9876543210")
        self.assertLess(forms.clean_number("abc")[1], 0.5)

    def test_dates(self):
        self.assertEqual(forms.parse_date("14/03/1990"), "1990-03-14")
        self.assertEqual(forms.parse_date("03/04/90", "MDY"), "1990-03-04")
        self.assertEqual(forms.parse_date("03/04/90", "DMY"), "1990-04-03")
        self.assertEqual(forms.parse_date("l4-O3-l99O"), "1990-03-14")             # OCR confusions
        self.assertEqual(forms.parse_date("5 Mar 2001"), "2001-03-05")
        self.assertEqual(forms.parse_date("2001-03-05"), "2001-03-05")
        self.assertIsNone(forms.parse_date("31/02/2000"))
        self.assertIsNone(forms.parse_date("hello"))

    def test_choice_snapping(self):
        ch = ["Cardiology", "Neurology", "Orthopedics"]
        self.assertEqual(forms.snap_choice("Ondioloay", ch)[0], "Cardiology")
        self.assertEqual(forms.snap_choice("neuro", ch)[0], "Neurology")
        self.assertLess(forms.snap_choice("zzzzzz", ch)[1], 0.5)


class EngineTests(unittest.TestCase):
    def test_plugged_engine_is_used_and_not_degraded(self):
        class Fake(htr.Engine):
            name, handwriting = "fake", True
            def recognize(self, ink, kind="text", multiline=False):
                return "Jane Doe", 0.93
        old = htr.ENGINES["trocr"]
        htr.ENGINES["trocr"] = Fake()
        try:
            ink = np.zeros((40, 300), np.uint8); cv2.rectangle(ink, (10, 10), (150, 30), 255, -1)
            r = forms.read_field({"id": "f", "name": "n", "type": "text", "handwritten": True}, ink)
            self.assertEqual((r["text"], r["engine"], r["status"]), ("Jane Doe", "fake", "ok"))
            self.assertFalse(htr.status()["degraded"])
        finally:
            htr.ENGINES["trocr"] = old

    def test_fallback_is_flagged_for_review(self):
        os.environ["FORMS_HTR"] = "tesseract"
        try:
            self.assertTrue(htr.pick(True)[1])
            self.assertFalse(htr.pick(False)[1])
        finally:
            os.environ.pop("FORMS_HTR")

    def test_line_splitter(self):
        img = np.full((120, 200), 255, np.uint8); img[10:30, 20:180] = 0; img[70:95, 20:150] = 0
        self.assertEqual(len(htr.split_lines(img)), 2)


if __name__ == "__main__":
    unittest.main()


class SamplesTests(unittest.TestCase):
    def test_only_verified_values_become_training_samples(self):
        from app import store
        tid, sid = "aaaaaaaaaaaa", "bbbbbbbbbbbb"
        ref = blank_form()
        forms.tpl_dir(tid).mkdir(parents=True, exist_ok=True); cv2.imwrite(str(forms.tpl_dir(tid) / "ref.png"), ref)
        forms.sub_dir(sid).mkdir(parents=True, exist_ok=True); cv2.imwrite(str(forms.sub_dir(sid) / "aligned.png"), scan_of(ref, pen=True))
        box = [205, 190, 300, 50]
        mk = lambda fid, status, edited: {"field_id": fid, "name": fid, "type": "text", "text": "Maria", "raw": "Mar1a",
                                           "status": status, "edited": edited, "bbox": box}
        sub = {"id": sid, "template_id": tid,
               "values": [mk("good", "ok", False), mk("fixed", "review", True), mk("guess", "review", False)]}
        n = forms.save_samples(sub, {"fixed"})
        self.assertEqual(n, 2)                                   # 'guess' (unverified, low confidence) is skipped
        import zipfile, io
        z = zipfile.ZipFile(io.BytesIO(forms.export_samples_zip(tid)))
        names = " ".join(z.namelist())
        self.assertIn("good", names); self.assertIn("fixed", names); self.assertNotIn("guess", names)
