"""Page ingestion + OCR. Produces page images and word boxes in page-image pixel space."""
import html
import os
import re
import subprocess
from typing import List, Optional, Tuple

import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageOps

MIN_WIDTH = 1600   # upscale small images so Tesseract has enough pixels
MAX_DIM = 3600
PDF_DPI = 200
MAX_PDF_PAGES = 10
OCR_PSM = os.environ.get("OCR_PSM", "11,6")  # passes, merged: 11 = sparse text, 6 = uniform block (catches lone digits)
OCR_LANG = os.environ.get("OCR_LANG", "eng")
RECOVER = os.environ.get("OCR_RECOVER", "1") not in ("0", "false", "no")   # second-chance reads for bars / small text
TRIAL_PAGE_LIMIT = int(os.environ.get("TRIAL_PAGE_LIMIT", "0") or "0") or None  # trial builds: reject docs with more pages


class PageLimitExceeded(Exception):
    """Raised before OCR starts when a document has more pages than a trial build allows."""
    def __init__(self, count: int, limit: int):
        self.count, self.limit = count, limit
        super().__init__(
            f"This is a trial version limited to {limit} page{'s' if limit != 1 else ''} per document "
            f"(this file has {count}). Contact us for the full version."
        )


def pdf_page_count(path: str) -> int:
    from pdf2image import pdfinfo_from_path
    info = pdfinfo_from_path(path, poppler_path=POPPLER_PATH)
    return int(info.get("Pages", 1))

# Tesseract location: env var, else common Windows install paths (when not on PATH)
import shutil as _sh
_cmd = os.environ.get("TESSERACT_CMD")
if not _cmd and not _sh.which("tesseract"):
    for _p in (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
        if os.path.exists(_p):
            _cmd = _p
            break
if _cmd:
    pytesseract.pytesseract.tesseract_cmd = _cmd
POPPLER_PATH = os.environ.get("POPPLER_PATH") or None


def _fix_tessdata():
    """Point TESSDATA_PREFIX at the folder that really holds <lang>.traineddata.
    A common Windows problem: the variable is set to the install dir instead of its 'tessdata' subfolder."""
    lang = OCR_LANG.split("+")[0]
    have = lambda d: bool(d) and os.path.exists(os.path.join(d, lang + ".traineddata"))
    cur = os.environ.get("TESSDATA_PREFIX", "")
    exe = _cmd or _sh.which("tesseract") or ""
    base = os.path.dirname(exe) if exe else ""
    candidates = [cur, os.path.join(cur, "tessdata") if cur else "",
                  os.path.join(base, "tessdata") if base else "", base,
                  "/usr/share/tesseract-ocr/5/tessdata", "/usr/share/tesseract-ocr/4.00/tessdata",
                  "/usr/share/tessdata", "/usr/local/share/tessdata"]
    for d in candidates:
        if have(d):
            if d != cur:
                os.environ["TESSDATA_PREFIX"] = d
            return
    # nothing found: leave as is; _explain() in main.py tells the user what to install


_fix_tessdata()


def load_image(path: str) -> Image.Image:
    img = Image.open(path)
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size
    scale = 1.0
    if w < MIN_WIDTH:
        scale = MIN_WIDTH / w
    if max(w, h) * scale > MAX_DIM:
        scale = MAX_DIM / max(w, h)
    if abs(scale - 1.0) > 0.01:
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
    return deskew(img) if RECOVER else img


def skew_angle(gray: np.ndarray, limit: float = 6.0) -> float:
    """Estimated page skew in degrees (positive = text runs downhill to the right), by maximising the sharpness of
    the horizontal ink profile. Rows of text only line up in one orientation, which is what grouping words into
    lines (and table rows) relies on: a 0.7 degree skew already shifts the far end of a 1400 px row by 17 px."""
    h, w = gray.shape
    s = 900.0 / max(w, 1) if w > 900 else 1.0
    small = cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s != 1.0 else gray
    ink = (cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1] > 0).astype(np.float32)
    if ink.mean() < 0.002:
        return 0.0
    hh, ww = ink.shape

    def score(a):
        M = cv2.getRotationMatrix2D((ww / 2, hh / 2), a, 1.0)
        r = cv2.warpAffine(ink, M, (ww, hh), flags=cv2.INTER_LINEAR)
        prof = r.sum(axis=1)
        return float(np.sum(np.diff(prof) ** 2))

    coarse = max(np.arange(-limit, limit + 0.01, 0.5), key=score)
    fine = max(np.arange(coarse - 0.5, coarse + 0.51, 0.1), key=score)
    return float(fine) if score(fine) > 1.03 * score(0.0) else 0.0      # only if clearly better than "straight"


def deskew(img: Image.Image, min_angle: float = 0.25) -> Image.Image:
    """Straighten a scanned page. No-op for pages that are already straight (the normal case for PDFs / screenshots)."""
    gray = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2GRAY)
    a = skew_angle(gray)
    if abs(a) < min_angle:
        return img
    h, w = gray.shape
    M = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
    out = cv2.warpAffine(np.array(img), M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return Image.fromarray(out)


def pdf_to_images(path: str) -> List[Image.Image]:
    from pdf2image import convert_from_path
    return convert_from_path(path, dpi=PDF_DPI, last_page=MAX_PDF_PAGES, poppler_path=POPPLER_PATH)


def strip_lines(gray: np.ndarray) -> np.ndarray:
    """Erase table borders / rules: they make Tesseract skip or garble the text inside bordered tables."""
    bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    # pale grid lines fall on the wrong side of Otsu when the page has a dark bar; the black-hat finds them anyway
    thin = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
    bw = cv2.bitwise_or(bw, (thin > 28).astype(np.uint8) * 255)
    h, w = gray.shape
    hor = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, w // 25), 1)))
    ver = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(40, h // 25))))
    mask = cv2.dilate(cv2.bitwise_or(hor, ver), np.ones((3, 3), np.uint8))
    out = gray.copy()
    out[mask > 0] = 255
    return out


def _prep(img: Image.Image) -> np.ndarray:
    gray = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2GRAY)
    gray = strip_lines(gray)
    return cv2.fastNlMeansDenoising(gray, None, 8, 7, 21)


_JUNK = re.compile(r"^[|\[\]{}_~`¦\\/]+$")


def is_junk(text: str) -> bool:
    """Ruling lines are often read as '|', '_' or '[' tokens; they are never real content."""
    return bool(_JUNK.match(text))


def _overlap(a, b) -> float:
    x = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    y = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return (x * y) / max(1, min(a[2] * a[3], b[2] * b[3]))


def _one_pass(gray: np.ndarray, psm: str) -> List[dict]:
    data = pytesseract.image_to_data(
        gray, lang=OCR_LANG, config=f"--psm {psm} -c preserve_interword_spaces=1",
        output_type=pytesseract.Output.DICT,
    )
    words = []
    for i, text in enumerate(data["text"]):
        text = (text or "").strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not text or conf < 20 or is_junk(text):
            continue
        x, y, w, h = (int(data[k][i]) for k in ("left", "top", "width", "height"))
        if w <= 0 or h <= 0:
            continue
        words.append({"text": text, "bbox": [x, y, w, h], "conf": round(conf, 1)})
    return words


def ocr_words(img: Image.Image, engine: Optional[str] = None) -> List[dict]:
    """Read a page. `engine` = None/"tesseract" uses the built-in multi-pass Tesseract pipeline below;
    any other id is delegated to app.ocr_engines (EasyOCR, PaddleOCR, ...)."""
    if engine and engine != "tesseract":
        from . import ocr_engines
        return ocr_engines.read_words(engine, img)
    gray = _prep(img)
    words: List[dict] = []
    for psm in [p.strip() for p in OCR_PSM.split(",") if p.strip()]:
        for w in _one_pass(gray, psm):
            if not any(_overlap(w["bbox"], o["bbox"]) > 0.3 for o in words):
                words.append(w)
    if RECOVER:
        from . import recover
        try:
            words = recover.enhance(img, words)      # light-on-dark header bars, small print
        except Exception:                            # recovery must never make a readable page unreadable
            import logging
            logging.getLogger("invoice").exception("OCR recovery failed; using the first-pass words")
    return words


_WORD_RE = re.compile(
    r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', re.S
)
_PAGE_RE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)"')


def pdf_text_words(pdf_path: str, page_no: int, img_size: Tuple[int, int]) -> List[dict]:
    """Words from a PDF's embedded text layer (exact, no OCR). Empty list for scanned PDFs."""
    try:
        out = subprocess.run(
            ["pdftotext", "-f", str(page_no), "-l", str(page_no), "-bbox", pdf_path, "-"],
            capture_output=True, text=True, timeout=60,
        ).stdout
    except Exception:
        return []
    m = _PAGE_RE.search(out)
    if not m:
        return []
    sx = img_size[0] / float(m.group(1))
    sy = img_size[1] / float(m.group(2))
    words = []
    for x0, y0, x1, y1, t in _WORD_RE.findall(out):
        t = html.unescape(t).strip()
        if not t:
            continue
        x, y = float(x0) * sx, float(y0) * sy
        w, h = (float(x1) - float(x0)) * sx, (float(y1) - float(y0)) * sy
        words.append({"text": t, "bbox": [int(x), int(y), max(1, int(w)), max(1, int(h))], "conf": 99.0})
    return words
