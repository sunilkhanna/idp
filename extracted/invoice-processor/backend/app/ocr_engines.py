"""Pluggable OCR engines.

Every engine turns a page image into the same word list the rest of the app uses:
    [{"text": str, "bbox": [x, y, w, h] (page pixels), "conf": 0..100}, ...]

Engines (all open source):
  tesseract       default. Classic, great on clean printed text; our pipeline adds line-stripping + 2 passes.
  tesseract-fast  one pass, no preprocessing. ~4x faster, a bit less thorough.
  rapidocr        PaddleOCR models on ONNX Runtime. Light CPU install, very good on printed documents.
  easyocr         PyTorch. Robust on photos, skew and noisy scans.
  paddleocr       PaddlePaddle. Strong on dense documents, tables and many languages.
  doctr           PyTorch/TensorFlow. Word-level boxes, good on structured documents.

Neural engines are optional: nothing is imported until an engine is selected, and `info()` reports which are
installed. Engines that return text *lines* (EasyOCR, PaddleOCR, RapidOCR) are split into words so the key/value,
table and lasso logic keep working unchanged.

Env: OCR_ENGINE (default engine id), OCR_LANGS_ISO (two-letter codes for the neural engines, default "en"),
     OCR_GPU=1 (use the GPU where the library supports it).
"""
import importlib.util
import logging
import os
import re
import shutil
import threading
import time
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from . import ocr
from .extract import extract_fields, group_lines

log = logging.getLogger("invoice.ocr")
LANGS = [l.strip() for l in os.environ.get("OCR_LANGS_ISO", "en").split(",") if l.strip()]
USE_GPU = os.environ.get("OCR_GPU", "0") == "1"
AUTO = "auto"
DEFAULT = "default"
TEXT_LAYER = "text-layer"


class EngineUnavailable(Exception):
    """Selected engine is unknown or not installed (message includes the fix)."""


class EngineError(Exception):
    """Engine is installed but failed while running."""


# ------------------------------------------------------------------ helpers shared by adapters
_CHAR_W = {c: 0.45 for c in "ilI1|!.,:;'`"}
_CHAR_W.update({c: 0.6 for c in "tfjr()[]{}-"})
_CHAR_W.update({c: 1.5 for c in "mwMW@%"})


def poly_to_box(poly) -> List[int]:
    pts = np.asarray(poly, dtype=float).reshape(-1, 2)
    x0, y0 = pts.min(axis=0)
    x1, y1 = pts.max(axis=0)
    return [int(round(x0)), int(round(y0)), max(1, int(round(x1 - x0))), max(1, int(round(y1 - y0)))]


def split_line(text: str, box: List[int], conf: float) -> List[dict]:
    """Split a recognized line into words, dividing the box in proportion to estimated character widths."""
    toks = text.split()
    if not toks:
        return []
    x, y, w, h = box
    if len(toks) == 1:
        return [{"text": toks[0], "bbox": [x, y, w, h], "conf": round(conf, 1)}]
    weights = [sum(_CHAR_W.get(c, 1.0) for c in t) for t in toks]
    space = 0.55
    total = sum(weights) + space * (len(toks) - 1)
    out, cur = [], float(x)
    for t, wt in zip(toks, weights):
        tw = w * wt / total
        out.append({"text": t, "bbox": [int(round(cur)), y, max(1, int(round(tw))), h], "conf": round(conf, 1)})
        cur += tw + w * space / total
    return out


def _lines_to_words(items) -> List[dict]:
    words: List[dict] = []
    for poly, text, conf in items:
        text = (text or "").strip()
        if text:
            words.extend(split_line(text, poly_to_box(poly), float(conf) * 100.0 if float(conf) <= 1.0 else float(conf)))
    return words


# ------------------------------------------------------------------ result parsers (pure functions, unit-tested)
def parse_easyocr(result) -> List[dict]:
    """[(polygon, text, confidence 0..1), ...]"""
    return _lines_to_words((p, t, c) for p, t, c in result)


def parse_rapidocr(out) -> List[dict]:
    """rapidocr_onnxruntime: ([[poly, text, score], ...], elapse) | None ;  rapidocr>=1.4: object with boxes/txts/scores."""
    res = out[0] if isinstance(out, tuple) else out
    if res is None:
        return []
    if hasattr(res, "txts"):
        if res.txts is None or res.boxes is None:
            return []
        return _lines_to_words(zip(res.boxes, res.txts, res.scores))
    return _lines_to_words((p, t, float(s)) for p, t, s in res)


def parse_paddleocr(result) -> List[dict]:
    """2.x: [[ [poly, (text, conf)], ... ]]   3.x: [ {'rec_texts': [...], 'rec_scores': [...], 'rec_polys': [...]} ]"""
    if not result:
        return []
    page = result[0]
    if page is None:
        return []
    try:
        has_rec = "rec_texts" in page
    except TypeError:
        has_rec = False
    if has_rec:
        polys = page.get("rec_polys") if page.get("rec_polys") is not None else page.get("dt_polys")
        scores = page.get("rec_scores")
        return _lines_to_words(zip(polys, page["rec_texts"], scores if scores is not None else [0.9] * len(page["rec_texts"])))
    return _lines_to_words((poly, txt, conf) for poly, (txt, conf) in page)


def parse_doctr(export: dict, W: int, H: int) -> List[dict]:
    """docTR `result.export()`: pages -> blocks -> lines -> words with relative geometry."""
    words = []
    for page in export.get("pages", [])[:1]:
        for block in page.get("blocks", []):
            for line in block.get("lines", []):
                for w in line.get("words", []):
                    g = w["geometry"]
                    pts = [g[0], g[1]] if len(g) == 2 else g
                    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
                    x0, y0, x1, y1 = min(xs) * W, min(ys) * H, max(xs) * W, max(ys) * H
                    if w["value"].strip():
                        words.append({"text": w["value"].strip(),
                                      "bbox": [int(round(x0)), int(round(y0)), max(1, int(round(x1 - x0))), max(1, int(round(y1 - y0)))],
                                      "conf": round(float(w.get("confidence", 0.9)) * 100.0, 1)})
    return words


# ------------------------------------------------------------------ engine classes
class Engine:
    id = "base"
    label = "Base"
    blurb = ""
    best_for = ""
    speed = "medium"                 # fast | medium | slow (CPU)
    install = ""                     # shown to the user when missing
    modules: Tuple[str, ...] = ()    # python modules that must be importable

    def available(self) -> Tuple[bool, str]:
        missing = [m for m in self.modules if importlib.util.find_spec(m) is None]
        if missing:
            return False, f"Not installed ({', '.join(missing)}). Install with: {self.install}"
        return True, ""

    def read(self, img: Image.Image) -> List[dict]:
        raise NotImplementedError


class TesseractEngine(Engine):
    id = "tesseract"
    label = "Tesseract"
    blurb = "Classic open-source OCR. Our pipeline removes table lines and merges two passes."
    best_for = "Clean printed invoices, PDFs, scans of reasonable quality."
    speed = "medium"
    install = "install the Tesseract program (and pip install pytesseract)"

    def available(self):
        try:
            import pytesseract
            pytesseract.get_tesseract_version()
            return True, ""
        except Exception as e:
            return False, f"Tesseract not found ({type(e).__name__}). Install it and add it to PATH."

    def read(self, img):
        return ocr.ocr_words(img, "tesseract")


class TesseractFast(TesseractEngine):
    id = "tesseract-fast"
    label = "Tesseract (fast)"
    blurb = "Single pass, no preprocessing. Several times faster, may miss tiny or isolated text."
    best_for = "Large batches of clean documents."
    speed = "fast"

    def read(self, img):
        gray = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2GRAY)
        return ocr._one_pass(gray, "6")


class LazyEngine(Engine):
    """Loads its model on first use and keeps it in memory."""

    def __init__(self):
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        raise NotImplementedError

    def _run(self, model, img: Image.Image) -> List[dict]:
        raise NotImplementedError

    def read(self, img):
        with self._lock:
            if self._model is None:
                log.info("Loading OCR engine %s (first use may download model weights)...", self.id)
                self._model = self._load()
            model = self._model
        return self._run(model, img)


def _bgr(img: Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)


class RapidOCREngine(LazyEngine):
    id = "rapidocr"
    label = "RapidOCR"
    blurb = "PaddleOCR models running on ONNX Runtime. Small install, no PyTorch, fast on CPU."
    best_for = "Printed documents when you want better accuracy than Tesseract without a heavy install."
    speed = "fast"
    install = "pip install rapidocr-onnxruntime"

    def available(self):
        if importlib.util.find_spec("rapidocr_onnxruntime") or importlib.util.find_spec("rapidocr"):
            return True, ""
        return False, f"Not installed. Install with: {self.install}"

    def _load(self):
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError:
            from rapidocr import RapidOCR
        return RapidOCR()

    def _run(self, model, img):
        return parse_rapidocr(model(_bgr(img)))


class EasyOCREngine(LazyEngine):
    id = "easyocr"
    label = "EasyOCR"
    blurb = "PyTorch based; robust against skew, noise and photographed documents. 80+ languages."
    best_for = "Phone photos, noisy or skewed scans, mixed fonts."
    speed = "slow"
    install = "pip install easyocr"
    modules = ("easyocr",)

    def _load(self):
        import easyocr
        return easyocr.Reader(LANGS, gpu=USE_GPU, verbose=False)

    def _run(self, model, img):
        return parse_easyocr(model.readtext(_bgr(img), detail=1, paragraph=False))


class PaddleOCREngine(LazyEngine):
    id = "paddleocr"
    label = "PaddleOCR"
    blurb = "PaddlePaddle based; state-of-the-art accuracy on dense documents, strong multilingual support."
    best_for = "Dense invoices, small print, tables, Chinese/Japanese/Korean and other languages."
    speed = "medium"
    install = "pip install paddlepaddle paddleocr"
    modules = ("paddle", "paddleocr")

    def _load(self):
        from paddleocr import PaddleOCR
        lang = LANGS[0] if LANGS else "en"
        last = None
        for kw in ({"use_angle_cls": True, "lang": lang, "show_log": False},      # 2.x
                   {"use_textline_orientation": True, "lang": lang},               # 3.x
                   {"lang": lang}):
            try:
                return PaddleOCR(**kw)
            except (TypeError, ValueError) as e:
                last = e
        raise EngineError(f"Could not construct PaddleOCR: {last}")

    def _run(self, model, img):
        arr = _bgr(img)
        try:
            res = model.ocr(arr, cls=True)
        except TypeError:
            res = model.ocr(arr)
        words = parse_paddleocr(res)
        if not words and hasattr(model, "predict"):
            words = parse_paddleocr(model.predict(arr))
        return words


class DocTREngine(LazyEngine):
    id = "doctr"
    label = "docTR"
    blurb = "Mindee's document OCR (PyTorch or TensorFlow). Returns word-level boxes."
    best_for = "Structured documents and forms; clean word boundaries."
    speed = "slow"
    install = "pip install python-doctr[torch]"
    modules = ("doctr",)

    def available(self):
        ok, why = super().available()
        if not ok:
            return ok, why
        if not (importlib.util.find_spec("torch") or importlib.util.find_spec("tensorflow")):
            return False, f"docTR needs PyTorch or TensorFlow. Install with: {self.install}"
        return True, ""

    def _load(self):
        from doctr.models import ocr_predictor
        return ocr_predictor(pretrained=True)

    def _run(self, model, img):
        rgb = np.array(img.convert("RGB"))
        return parse_doctr(model([rgb]).export(), rgb.shape[1], rgb.shape[0])


ENGINES: Dict[str, Engine] = {e.id: e for e in (
    TesseractEngine(), TesseractFast(), RapidOCREngine(), EasyOCREngine(), PaddleOCREngine(), DocTREngine())}


# ------------------------------------------------------------------ public API
def default_id() -> str:
    d = os.environ.get("OCR_ENGINE", "tesseract")
    return d if d in ENGINES else "tesseract"


def fallback_engine() -> Optional[str]:
    """Neural engine used automatically on table cells Tesseract could not read (env OCR_FALLBACK_ENGINE, or the
    first installed of RapidOCR / EasyOCR / PaddleOCR / docTR when OCR_FALLBACK_ENGINE=auto). None = not configured."""
    want = os.environ.get("OCR_FALLBACK_ENGINE", "").strip().lower()
    if not want or want in ("0", "off", "none", "tesseract"):
        return None
    order = ["rapidocr", "easyocr", "paddleocr", "doctr"] if want == "auto" else [want]
    for eid in order:
        e = ENGINES.get(eid)
        if e and e.available()[0]:
            return eid
    return None


def info() -> dict:
    out = []
    for e in ENGINES.values():
        ok, why = e.available()
        out.append({"id": e.id, "label": e.label, "description": e.blurb, "best_for": e.best_for,
                    "speed": e.speed, "installed": ok, "reason": why, "install": e.install})
    return {"default": default_id(), "engines": out}


def resolve(requested: Optional[str]) -> str:
    """Validate a requested engine id: returns an engine id, AUTO or TEXT_LAYER. Raises EngineUnavailable."""
    r = (requested or DEFAULT).strip().lower()
    if r in (AUTO, TEXT_LAYER):
        return r
    if r == DEFAULT:
        r = default_id()
    if r not in ENGINES:
        raise EngineUnavailable(f"Unknown OCR engine '{requested}'. Choose one of: {', '.join(ENGINES)}.")
    ok, why = ENGINES[r].available()
    if not ok:
        raise EngineUnavailable(f"OCR engine '{ENGINES[r].label}' is not available. {why}")
    return r


def read_words(engine_id: str, img: Image.Image) -> List[dict]:
    """Run one engine and normalise its output (ints, clamped, reading order)."""
    eng = ENGINES[engine_id]
    ok, why = eng.available()
    if not ok:
        raise EngineUnavailable(f"OCR engine '{eng.label}' is not available. {why}")
    try:
        words = eng.read(img)
    except EngineUnavailable:
        raise
    except Exception as e:
        raise EngineError(f"OCR engine '{eng.label}' failed: {type(e).__name__}: {e}") from e
    W, H = img.size
    clean = []
    for w in words:
        t = (w.get("text") or "").strip()
        x, y, bw, bh = (int(round(v)) for v in w["bbox"])
        x, y = max(0, min(x, W - 1)), max(0, min(y, H - 1))
        bw, bh = max(1, min(bw, W - x)), max(1, min(bh, H - y))
        if t:
            clean.append({"text": t, "bbox": [x, y, bw, bh], "conf": float(w.get("conf", 90.0))})
    clean.sort(key=lambda w: (round(w["bbox"][1] / max(1, w["bbox"][3])), w["bbox"][0]))
    return clean


def _report(engine_id: str, img: Image.Image) -> dict:
    eng = ENGINES[engine_id]
    t0 = time.time()
    try:
        words = read_words(engine_id, img)
    except Exception as e:
        return {"id": engine_id, "label": eng.label, "error": str(e), "words": 0, "fields": 0, "conf": 0,
                "seconds": round(time.time() - t0, 1), "score": 0.0, "preview": [], "_words": []}
    secs = time.time() - t0
    fields = extract_fields([dict(w) for w in words], img.size[0], img.size[1]) if words else []
    conf = sum(w["conf"] for w in words) / len(words) if words else 0.0
    preview = [f'{f["key"]["text"]}: {f["value"]["text"]}' for f in fields[:6]]
    lines = group_lines(words) if words else []
    sample = [" ".join(w["text"] for w in l["words"])[:70] for l in lines[:3]]
    return {"id": engine_id, "label": eng.label, "words": len(words), "fields": len(fields), "conf": round(conf, 1),
            "seconds": round(secs, 1), "preview": preview, "sample": sample, "error": None, "score": 0.0, "_words": words}


def compare(img: Image.Image, engine_ids: Optional[List[str]] = None) -> Tuple[str, List[dict]]:
    """Run several engines on one page. Returns (best_engine_id, per-engine report sorted by score).
    Score is a heuristic (more key/value pairs and words found, higher confidence) - the UI shows the raw
    numbers and a preview so a human can overrule it."""
    ids = engine_ids or [i for i, e in ENGINES.items() if e.available()[0] and i != "tesseract-fast"]
    reports = [_report(i, img) for i in ids]
    ok = [r for r in reports if not r["error"] and r["words"]]
    if ok:
        mf = max(r["fields"] for r in ok) or 1
        mw = max(r["words"] for r in ok) or 1
        mc = max(r["conf"] for r in ok) or 1
        for r in ok:
            r["score"] = round(0.45 * r["fields"] / mf + 0.35 * r["words"] / mw + 0.20 * r["conf"] / mc, 3)
    reports.sort(key=lambda r: -r["score"])
    best = reports[0]["id"] if ok and reports else default_id()
    dflt = next((r for r in reports if r["id"] == default_id()), None)
    if ok and dflt and not dflt["error"] and reports[0]["score"] - dflt["score"] <= 0.02:
        best = dflt["id"]                 # a tie is not a reason to switch engines
    return best, reports


def strip_private(reports: List[dict]) -> List[dict]:
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in reports]
