"""Pluggable recognizers for cropped form fields.

Every engine takes a *clean ink image* (black ink on white, printed form lines already removed) and
returns (text, confidence 0..1). Engines:

  tesseract - works everywhere, good for printed / block-letter entries, WEAK on cursive handwriting.
  trocr     - Microsoft TrOCR (Hugging Face transformers + PyTorch). Much better on handwriting.
              Needs:  pip install torch transformers   (first use downloads ~1.3 GB of model weights)
              Model:  env TROCR_MODEL (default microsoft/trocr-base-handwritten)

Selection: env FORMS_HTR = auto (default: trocr if installed, else tesseract) | trocr | tesseract.
To add another engine (EasyOCR, PaddleOCR, a fine-tuned model, a cloud API) subclass `Engine` and
register it in ENGINES.
"""
import importlib.util
import os
import re
import threading
from typing import List, Tuple

import cv2
import numpy as np
import pytesseract

from . import ocr


class Engine:
    name = "base"
    handwriting = False   # True if it is meant for handwriting

    def available(self) -> bool:
        return True

    def recognize(self, ink: np.ndarray, kind: str = "text", multiline: bool = False) -> Tuple[str, float]:
        raise NotImplementedError


def _pad(ink: np.ndarray, m: int = 16) -> np.ndarray:
    return cv2.copyMakeBorder(ink, m, m, m, m, cv2.BORDER_CONSTANT, value=255)


def split_lines(ink: np.ndarray) -> List[np.ndarray]:
    """Split a multi-line crop into text lines using the horizontal ink projection."""
    dark = (ink < 128).sum(axis=1)
    h = ink.shape[0]
    thr = max(1, int(0.01 * ink.shape[1]))
    lines, start = [], None
    for y in range(h):
        if dark[y] > thr and start is None:
            start = y
        elif dark[y] <= thr and start is not None:
            if y - start >= 6:
                lines.append((start, y))
            start = None
    if start is not None and h - start >= 6:
        lines.append((start, h))
    # merge fragments closer than 4px (i dots, descenders)
    merged: List[list] = []
    for a, b in lines:
        if merged and a - merged[-1][1] < 4:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    return [ink[max(0, a - 3): min(h, b + 3)] for a, b in merged] or [ink]


class TesseractEngine(Engine):
    name = "tesseract"
    handwriting = False

    def recognize(self, ink, kind="text", multiline=False):
        img = _pad(ink)
        if img.shape[0] < 120:                       # small crops: scale up so glyphs are ~40px tall
            f = 2.5 if img.shape[0] < 70 else 1.6
            img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
        cfg = f"--psm {6 if multiline else 7}"
        if kind == "number":
            cfg += " -c tessedit_char_whitelist=0123456789.,-/$()+%"
        data = pytesseract.image_to_data(img, lang=ocr.OCR_LANG, config=cfg, output_type=pytesseract.Output.DICT)
        words, confs, last_line = [], [], None
        for i, t in enumerate(data["text"]):
            t = (t or "").strip()
            try:
                c = float(data["conf"][i])
            except (TypeError, ValueError):
                c = -1
            if not t or c < 0:
                continue
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            if last_line is not None and key != last_line:
                words.append("\n")
            last_line = key
            words.append(t)
            confs.append(c / 100.0)
        text = " ".join(words).replace(" \n ", "\n").strip()
        return text, (sum(confs) / len(confs) if confs else 0.0)


class TrOCREngine(Engine):
    name = "trocr"
    handwriting = True
    _lock = threading.Lock()
    _model = None
    _processor = None

    def available(self) -> bool:
        return importlib.util.find_spec("transformers") is not None and importlib.util.find_spec("torch") is not None

    @classmethod
    def _load(cls):
        with cls._lock:
            if cls._model is None:
                import torch
                from transformers import TrOCRProcessor, VisionEncoderDecoderModel
                name = os.environ.get("TROCR_MODEL", "microsoft/trocr-base-handwritten")
                cls._processor = TrOCRProcessor.from_pretrained(name)
                cls._model = VisionEncoderDecoderModel.from_pretrained(name)
                cls._device = "cuda" if torch.cuda.is_available() else "cpu"
                cls._model.to(cls._device).eval()
        return cls._model, cls._processor

    def _line(self, line_img: np.ndarray) -> Tuple[str, float]:
        import math
        import torch
        from PIL import Image
        model, proc = self._load()
        pil = Image.fromarray(_pad(line_img, 8)).convert("RGB")
        pixel_values = proc(images=pil, return_tensors="pt").pixel_values.to(self._device)
        with torch.no_grad():
            out = model.generate(pixel_values, max_new_tokens=64, num_beams=3,
                                 return_dict_in_generate=True, output_scores=True)
        text = proc.batch_decode(out.sequences, skip_special_tokens=True)[0].strip()
        try:
            scores = model.compute_transition_scores(out.sequences, out.scores, out.beam_indices, normalize_logits=False)
            conf = math.exp(float(scores[0].sum() / max(1, (scores[0] != 0).sum())))
        except Exception:
            conf = 0.7
        return text, max(0.0, min(1.0, conf))

    def recognize(self, ink, kind="text", multiline=False):
        parts = split_lines(ink) if multiline else [ink]
        res = [self._line(p) for p in parts]
        text = "\n".join(t for t, _ in res if t).strip()
        confs = [c for t, c in res if t]
        return text, (min(confs) if confs else 0.0)


ENGINES = {"tesseract": TesseractEngine(), "trocr": TrOCREngine()}


def pick(handwritten: bool) -> Tuple[Engine, bool]:
    """Return (engine, degraded). degraded=True when a handwriting field has to use Tesseract."""
    want = os.environ.get("FORMS_HTR", "auto").lower()
    tess = ENGINES["tesseract"]
    if not handwritten:
        return tess, False
    if want == "tesseract":
        return tess, True
    trocr = ENGINES["trocr"]
    if want in ("auto", "trocr") and trocr.available():
        return trocr, False
    return tess, True


def status() -> dict:
    eng, degraded = pick(True)
    return {
        "handwriting_engine": eng.name,
        "degraded": degraded,
        "available": [n for n, e in ENGINES.items() if e.available()],
        "hint": ("Handwriting is being read with Tesseract, which is unreliable on cursive. "
                 "Run `pip install torch transformers` and restart to enable TrOCR.") if degraded else None,
    }
