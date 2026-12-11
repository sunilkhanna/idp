"""Recovery layers for words that the first OCR pass misses.

Why Tesseract misses table text, and what each layer does about it
  1. Light text on a dark / coloured header bar. Tesseract assumes dark-on-light and usually returns nothing for
     the bar, so the whole table header is lost and the table is never detected.
        -> find_bars() locates filled bands, read_region() re-reads each one with the polarity flipped.
  2. Small or faint text (7-8 pt, grey ink). Too few pixels per letter.
        -> enhance() re-reads the page at 2x when the median word is small.
  3. A cell that is still empty although its row and column clearly exist.
        -> fill_cells() crops just that cell, upscales it, and reads it as a single line (digits-only whitelist
           for numeric columns).
  4. Anything Tesseract cannot read at all.
        -> an optional neural engine (RapidOCR / EasyOCR / PaddleOCR / docTR) is run on JUST the table region and
           its words are merged in (merge_words). Neural models read these cases far better, and running them only
           on the region keeps it fast.

Every function works in page-pixel coordinates and returns words shaped {"text", "bbox": [x, y, w, h], "conf"}.
"""
import re
import statistics
from typing import Callable, List, Optional, Sequence

import cv2
import numpy as np
import pytesseract

from . import ocr
from . import tables as tables_mod

NUMERIC_WL = "0123456789.,-+%/:"        # ASCII only: a non-ASCII whitelist makes Tesseract return nothing


# ------------------------------------------------------------------ geometry helpers
def _iou_min(a, b) -> float:
    """Intersection area over the smaller box (so a word inside a bigger one counts as overlapping)."""
    x = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    y = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return (x * y) / max(1, min(a[2] * a[3], b[2] * b[3]))


def _inside(w, box, margin=0) -> bool:
    cx, cy = w["bbox"][0] + w["bbox"][2] / 2, w["bbox"][1] + w["bbox"][3] / 2
    return box[0] - margin <= cx <= box[0] + box[2] + margin and box[1] - margin <= cy <= box[1] + box[3] + margin


def merge_words(base: List[dict], extra: List[dict], thr: float = 0.3, upgrade: bool = False) -> List[dict]:
    """Add words from `extra` that do not overlap anything already in `base`.
    With upgrade=True an overlapping word is replaced when the new reading is clearly more confident (a second,
    higher-resolution read of small print often turns '%' into '5%')."""
    out = list(base)
    for w in extra:
        hit = [k for k, o in enumerate(out) if _iou_min(w["bbox"], o["bbox"]) > thr]
        if not hit:
            out.append(w)
        elif upgrade and all(w.get("conf", 0) > out[k].get("conf", 0) + 8 for k in hit):
            for k in sorted(hit, reverse=True):
                del out[k]
            out.append(w)
    return out


def _renumber(words: List[dict]) -> List[dict]:
    words.sort(key=lambda w: (w["bbox"][1] // 10, w["bbox"][0]))
    for i, w in enumerate(words):
        w["id"] = i
    return words


# ------------------------------------------------------------------ polarity-aware region reading
def find_bars(gray: np.ndarray, min_w: int = 120, max_h: int = 130) -> List[List[int]]:
    """Boxes of wide, mostly-filled medium/dark bands: table header bars, banners, shaded titles."""
    h, w = gray.shape
    mask = (gray < 175).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))   # thin grid lines must not chain a table into one blob
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (41, 7)))
    n, _, stats, _ = cv2.connectedComponentsWithStats(closed, 8)
    bars = []
    for i in range(1, n):
        x, y, bw, bh, _ = stats[i]
        if bw < min_w or bh < 14 or bh > max_h or bw / bh < 3.5 or bw > 0.995 * w and bh > 0.5 * h:
            continue
        fill = mask[y:y + bh, x:x + bw].mean()
        # real bars are mostly filled even with light text knocked out of them; plain black text is only ~15-25 % ink
        if fill >= 0.45:
            bars.append([int(x), int(y), int(bw), int(bh)])
    return sorted(bars, key=lambda b: (b[1], b[0]))


def _text_dark_on_light(gray: np.ndarray) -> np.ndarray:
    """Return a copy whose text is dark on a light background, whatever the original polarity."""
    g = cv2.medianBlur(gray, 3)
    thr, _ = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    dark_share = float((g < thr).mean())
    if dark_share > 0.5:                     # background is the darker class -> invert
        g = 255 - g
    return cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]


def _tess(img: np.ndarray, psm: str, whitelist: Optional[str] = None) -> List[dict]:
    cfg = f"--psm {psm} -c preserve_interword_spaces=1"
    if whitelist:
        cfg += f" -c tessedit_char_whitelist={whitelist}"
    data = pytesseract.image_to_data(img, lang=ocr.OCR_LANG, config=cfg, output_type=pytesseract.Output.DICT)
    out = []
    for i, text in enumerate(data["text"]):
        text = (text or "").strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        w, h = int(data["width"][i]), int(data["height"][i])
        if text and conf >= 15 and w > 0 and h > 0 and not ocr.is_junk(text):
            out.append({"text": text, "bbox": [int(data["left"][i]), int(data["top"][i]), w, h], "conf": round(conf, 1)})
    return out


def read_region(img_rgb: np.ndarray, box: Sequence[int], scale: float = 2.0, psms: Sequence[str] = ("11", "6"),
                whitelist: Optional[str] = None, engine: Optional[str] = None, pad: int = 4) -> List[dict]:
    """Re-read one rectangle. Flips light-on-dark text, upscales, and maps words back to page coordinates.
    `engine` (an app.ocr_engines id) reads the raw crop instead of Tesseract, e.g. a neural engine."""
    H, W = img_rgb.shape[:2]
    x0, y0 = max(0, int(box[0]) - pad), max(0, int(box[1]) - pad)
    x1, y1 = min(W, int(box[0] + box[2]) + pad), min(H, int(box[1] + box[3]) + pad)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return []
    crop = img_rgb[y0:y1, x0:x1]
    s = scale
    if engine and engine != "tesseract":
        from PIL import Image
        from . import ocr_engines
        up = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC) if s != 1 else crop
        words = ocr_engines.read_words(engine, Image.fromarray(up))
    else:
        g = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
        g = _text_dark_on_light(g)
        g = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC) if s != 1 else g
        g = cv2.copyMakeBorder(g, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)   # Tesseract wants a margin
        words: List[dict] = []
        for psm in psms:
            words = merge_words(words, [dict(w, bbox=[w["bbox"][0] - 16, w["bbox"][1] - 16, w["bbox"][2], w["bbox"][3]])
                                         for w in _tess(g, psm, whitelist)])
    out = []
    for w in words:
        b = w["bbox"]
        out.append({"text": w["text"], "conf": w.get("conf", 80.0),
                    "bbox": [int(x0 + b[0] / s), int(y0 + b[1] / s), max(1, int(b[2] / s)), max(1, int(b[3] / s))]})
    return out


# ------------------------------------------------------------------ page level
def enhance(img, words: List[dict]) -> List[dict]:
    """Layers 1 and 2: light-on-dark bars, then small-text upscale. Cheap when the page has neither."""
    rgb = np.array(img.convert("RGB")) if hasattr(img, "convert") else img
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    words = list(words)

    for bar in find_bars(gray):
        got = read_region(rgb, bar, scale=2.0, pad=2)
        if got:
            # the first pass produced garbage or nothing here: the polarity-fixed read replaces it
            words = [w for w in words if not _inside(w, bar)] + [w for w in got if _inside(w, bar, margin=4)]

    hs = [w["bbox"][3] for w in words if len(w["text"]) > 1]
    if hs and statistics.median(hs) < 22:     # small print: look again at double size and keep what is new
        H, W = gray.shape
        extra = read_region(rgb, [0, 0, W, H], scale=2.0, psms=("6", "11"), pad=0) if W * H * 4 < 40e6 else []
        words = merge_words(words, extra, upgrade=True)
    return _renumber(words)


# ------------------------------------------------------------------ table level
def _numeric_col(texts: List[str]) -> bool:
    t = [x for x in texts if x.strip()]
    return len(t) >= 2 and sum(bool(re.fullmatch(r"[\s$€£+\-(]*\d[\d.,\s]*[%)]?", x)) for x in t) / len(t) >= 0.5


_NUM_RE = re.compile(r"[\s$€£+\-(]*\d[\d.,\s]*[%)]?")
MAX_RETRIES = 80                      # cell re-reads per table: keeps a pathological page from taking minutes


def _suspicious(text: str, numeric: bool) -> bool:
    """Text that is probably a misread: empty, a lone '%', a number with a gap inside ('2 20.00'), stray symbols."""
    t = text.strip()
    if not t:
        return True
    if not re.search(r"[A-Za-z0-9]", t):
        return True                                    # only symbols, e.g. a lone '%'
    if numeric:
        return not _NUM_RE.fullmatch(t) or bool(re.search(r"\d\s+\d{1,2}[.,]\d", t))
    return bool(re.search(r"[|\[\]{}_~]", t))


def _line_box(r: dict, ci: int, edges) -> List[int]:
    hs = [c["bbox"][3] for c in r["cells"] if c.get("bbox")]
    lh = statistics.median(hs) if hs else max(12, r["y1"] - r["y0"])
    y0 = min(r["y0"], r["y1"] - lh)
    return [edges[ci] + 2, int(y0 - 0.35 * lh), edges[ci + 1] - edges[ci] - 4, int(lh * 1.7)]


def fill_cells(table: dict, img, engine: Optional[str] = None) -> int:
    """Layers 3 + 4: re-read cells that are empty or look misread. Mutates `table`, returns how many changed.
    Tesseract gets a clean single-line crop at 3x (digits-only whitelist in numeric columns). If `engine` is given
    (a neural engine) it is tried on whatever is still empty or suspicious afterwards."""
    rgb = np.array(img.convert("RGB")) if hasattr(img, "convert") else img
    edges = table["edges"]
    if len(edges) < 3:
        return 0
    has_h = table.get("has_header")
    all_rows = ([table["header"]] if has_h else []) + table["rows"]
    num = [_numeric_col([r["cells"][c]["text"] for r in table["rows"] if c < len(r["cells"])]) for c in range(len(edges) - 1)]
    fixed, tries = 0, 0

    def attempt(r, ci, eng, wl):
        box = _line_box(r, ci, edges)
        got = read_region(rgb, box, scale=3.0, psms=("7",), whitelist=wl, engine=eng, pad=3)
        if not got and wl:                                  # a whitelist can leave nothing at all: try without
            got = read_region(rgb, box, scale=3.0, psms=("7",), engine=eng, pad=3)
        got = [w for w in got if _inside(w, box, margin=2)]
        got.sort(key=lambda w: w["bbox"][0])
        return got

    passes = [None] + ([engine] if engine and engine != "tesseract" else [])     # Tesseract first, then the neural engine
    for pass_engine in passes:
        for r in all_rows:
            filled = sum(1 for c in r["cells"] if c["text"].strip())
            if filled == 0 and r in table["rows"]:
                continue                              # an entirely empty row is a spacer, not missing data
            is_header = has_h and r is table["header"]
            for ci, c in enumerate(r["cells"]):
                numeric = num[ci] and not is_header
                if not _suspicious(c["text"], numeric) or tries >= MAX_RETRIES:
                    continue
                if is_header and filled == 0:
                    continue
                tries += 1
                got = attempt(r, ci, pass_engine, NUMERIC_WL if numeric else None)
                if not got:
                    continue
                text = " ".join(w["text"] for w in got)
                if c["text"].strip() and _suspicious(text, numeric):
                    continue                           # the retry is no better than what we had
                x0 = min(w["bbox"][0] for w in got); y0 = min(w["bbox"][1] for w in got)
                x1 = max(w["bbox"][0] + w["bbox"][2] for w in got); y1 = max(w["bbox"][1] + w["bbox"][3] for w in got)
                c.update(text=text, bbox=[int(x0), int(y0), int(x1 - x0), int(y1 - y0)], recovered=True)
                fixed += 1
    return fixed


def fill_header(table: dict, img, engine: Optional[str] = None) -> bool:
    """A table found without any readable header: read the band just above it (polarity-flipped, upscaled) and, if it
    yields words, use them as the header. Returns True when a header was set."""
    if table.get("has_header") or not table["rows"]:
        return False
    rgb = np.array(img.convert("RGB")) if hasattr(img, "convert") else img
    edges = table["edges"]
    first = table["rows"][0]
    hs = [c["bbox"][3] for c in first["cells"] if c.get("bbox")]
    lh = statistics.median(hs) if hs else 20
    band = [edges[0], int(first["y0"] - 3.2 * lh), edges[-1] - edges[0], int(2.8 * lh)]
    band[1] = max(0, band[1])
    words = read_region(rgb, band, scale=2.5, psms=("11", "6"), engine=engine if engine != "tesseract" else None, pad=2)
    words = [w for w in words if re.search(r"[A-Za-z]{2}", w["text"])]
    if len(words) < 2:
        return False
    cols = [[] for _ in range(len(edges) - 1)]
    for w in words:
        cx = w["bbox"][0] + w["bbox"][2] / 2
        k = max(0, min(len(cols) - 1, int(np.searchsorted(edges, cx, side="right")) - 1))
        cols[k].append(w)
    if sum(1 for c in cols if c) < 2:
        return False
    cells = []
    for c in cols:
        c.sort(key=lambda w: (w["bbox"][1] // 8, w["bbox"][0]))
        if c:
            x0 = min(w["bbox"][0] for w in c); y0 = min(w["bbox"][1] for w in c)
            x1 = max(w["bbox"][0] + w["bbox"][2] for w in c); y1 = max(w["bbox"][1] + w["bbox"][3] for w in c)
            cells.append({"text": " ".join(w["text"] for w in c), "bbox": [x0, y0, x1 - x0, y1 - y0], "recovered": True})
        else:
            cells.append({"text": "", "bbox": None})
    y0 = min(w["bbox"][1] for w in words); y1 = max(w["bbox"][1] + w["bbox"][3] for w in words)
    table["header"] = {"y0": int(y0), "y1": int(y1), "cells": cells}
    table["has_header"] = True
    tables_mod.polish(table)
    return True


def refine_tables(tbls: List[dict], img, engine: Optional[str] = None) -> int:
    """Run all table-level recovery on freshly detected tables. `engine` = optional neural fallback."""
    n = 0
    for t in tbls:
        try:
            if not t.get("has_header") and fill_header(t, img, engine):
                n += 1
            n += fill_cells(t, img, engine)
            n += tables_mod.polish(t)
        except Exception:
            import logging
            logging.getLogger("invoice").exception("table recovery failed")
    return n


def reread_table_words(words: List[dict], img, bbox: Sequence[int], engine: Optional[str] = None, scale: float = 2.5) -> List[dict]:
    """Layer 4 entry point: re-read the whole table rectangle and fold the result into the page words.
    - engine given (RapidOCR, EasyOCR, ...): the user chose it because Tesseract was wrong here, so its words
      REPLACE everything inside the rectangle (if it found anything).
    - no engine (enhanced Tesseract: light-on-dark fix + upscale): new words are added, weak old ones replaced,
      confident old ones kept."""
    rgb = np.array(img.convert("RGB")) if hasattr(img, "convert") else img
    box = list(bbox)
    got = [w for w in read_region(rgb, box, scale=scale, psms=("6", "11"), engine=engine, pad=6) if _inside(w, box, margin=6)]
    if not got:
        return words
    if engine and engine != "tesseract":
        return _renumber([w for w in words if not _inside(w, box)] + got)
    strong = [w for w in words if not _inside(w, box) or w.get("conf", 100) >= 60]
    return _renumber(merge_words(strong, got, upgrade=True))
