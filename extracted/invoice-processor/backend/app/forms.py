"""Handwritten / filled-form processing.

Pipeline for a filled form:
  1. ALIGN   the scan to the blank template page (SIFT + RANSAC homography, ECC fallback),
             so field boxes drawn once on the blank form land on the right place of every scan.
  2. ISOLATE the handwriting: ink on the scan that is NOT part of the printed blank form
             (blank-form subtraction), so labels, boxes and underlines don't confuse the recognizer.
  3. READ    each field by type: checkbox / signature by ink density, everything else via a recognizer
             engine (see htr.py), then validate / normalise (numbers, dates, choice lists).
  4. REVIEW  low-confidence fields are flagged; corrections are saved as training samples.
"""
import difflib
import io
import json
import re
import zipfile
from datetime import date
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

from . import htr, ocr, store

FIELD_TYPES = ("text", "number", "date", "choice", "checkbox", "signature")
REVIEW_BELOW = 0.6


# ============================================================ storage
def root() -> Path:
    return store.DATA_DIR / "forms"


def tpl_dir(tid: str) -> Path:
    if not store.valid_id(tid):
        raise KeyError(tid)
    return root() / "templates" / tid


def sub_dir(sid: str) -> Path:
    if not store.valid_id(sid):
        raise KeyError(sid)
    return root() / "submissions" / sid


def load_template(tid: str) -> dict:
    t = store.read_json(tpl_dir(tid) / "template.json", None)
    if t is None:
        raise KeyError(tid)
    return t


def save_template(t: dict):
    d = tpl_dir(t["id"])
    d.mkdir(parents=True, exist_ok=True)
    store.write_json(d / "template.json", t)


def list_templates() -> List[dict]:
    out = []
    base = root() / "templates"
    for d in base.iterdir() if base.exists() else []:
        t = store.read_json(d / "template.json", None)
        if t:
            out.append({"id": t["id"], "name": t["name"], "created": t["created"],
                        "fields": len(t["fields"]), "width": t["width"], "height": t["height"]})
    return sorted(out, key=lambda t: t["created"], reverse=True)


def load_submission(sid: str) -> dict:
    s = store.read_json(sub_dir(sid) / "submission.json", None)
    if s is None:
        raise KeyError(sid)
    return s


def save_submission(s: dict):
    d = sub_dir(s["id"])
    d.mkdir(parents=True, exist_ok=True)
    store.write_json(d / "submission.json", s)


def list_submissions(template_id: Optional[str] = None) -> List[dict]:
    out = []
    base = root() / "submissions"
    for d in base.iterdir() if base.exists() else []:
        s = store.read_json(d / "submission.json", None)
        if s and (template_id is None or s["template_id"] == template_id):
            out.append({"id": s["id"], "template_id": s["template_id"], "template_name": s.get("template_name"),
                        "filename": s["filename"], "created": s["created"], "status": s["status"],
                        "review": sum(1 for v in s["values"] if v["status"] == "review")})
    return sorted(out, key=lambda s: s["created"], reverse=True)


# ============================================================ images
def to_bgr(pil) -> np.ndarray:
    return cv2.cvtColor(np.array(pil.convert("RGB")), cv2.COLOR_RGB2BGR)


def read_page(path: str, ext: str) -> np.ndarray:
    if ext == ".pdf":
        pil = ocr.pdf_to_images(path)[0]
    else:
        pil = ocr.load_image(path)
    return to_bgr(pil)


def _gray(img: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img


def ink_mask(gray: np.ndarray) -> np.ndarray:
    """Binary mask (255 = ink) robust to uneven lighting / scanner shadows."""
    g = cv2.GaussianBlur(gray, (3, 3), 0)
    return cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 41, 14)


# ============================================================ 1. alignment
def _ink_cover(ref_gray: np.ndarray, other_gray: np.ndarray) -> float:
    """Share of the blank form's printed ink that is also present (within 3px) in the other image."""
    r, o = ink_mask(ref_gray), ink_mask(other_gray)
    o_d = cv2.dilate(o, np.ones((7, 7), np.uint8))
    total = int((r > 0).sum())
    return float(((r > 0) & (o_d > 0)).sum()) / total if total else 0.0


def align(filled: np.ndarray, ref: np.ndarray) -> Tuple[np.ndarray, dict]:
    H, W = ref.shape[:2]
    g1, g2 = _gray(filled), _gray(ref)
    info = {"method": "none", "inliers": 0, "matches": 0}
    best = None

    try:
        sift = cv2.SIFT_create(nfeatures=5000)
        k1, d1 = sift.detectAndCompute(g1, None)
        k2, d2 = sift.detectAndCompute(g2, None)
        if d1 is not None and d2 is not None and len(k1) >= 10 and len(k2) >= 10:
            knn = cv2.BFMatcher().knnMatch(d1, d2, k=2)
            good = [m[0] for m in knn if len(m) == 2 and m[0].distance < 0.75 * m[1].distance]
            info["matches"] = len(good)
            if len(good) >= 12:
                src = np.float32([k1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
                dst = np.float32([k2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
                M, mask = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
                if M is not None and int(mask.sum()) >= 12 and abs(np.linalg.det(M[:2, :2])) > 0.2:
                    warped = cv2.warpPerspective(filled, M, (W, H), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255))
                    best = (warped, {"method": "sift-homography", "inliers": int(mask.sum()), "matches": len(good)})
    except cv2.error:
        pass

    if best is None:      # ECC affine on a size-matched copy (works on sparse, line-only forms)
        try:
            base = cv2.resize(filled, (W, H), interpolation=cv2.INTER_AREA)
            s = 0.5
            a = cv2.resize(_gray(base), None, fx=s, fy=s).astype(np.float32)
            b = cv2.resize(g2, None, fx=s, fy=s).astype(np.float32)
            a, b = cv2.GaussianBlur(a, (5, 5), 0), cv2.GaussianBlur(b, (5, 5), 0)
            warp = np.eye(2, 3, dtype=np.float32)
            cc, warp = cv2.findTransformECC(b, a, warp, cv2.MOTION_AFFINE,
                                            (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-5), None, 5)
            warp[:, 2] /= s
            warped = cv2.warpAffine(base, warp, (W, H), flags=cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP,
                                    borderValue=(255, 255, 255))
            best = (warped, {"method": "ecc-affine", "inliers": 0, "matches": info["matches"], "cc": round(float(cc), 3)})
        except cv2.error:
            pass

    if best is None:
        best = (cv2.resize(filled, (W, H), interpolation=cv2.INTER_AREA), {"method": "resize", "inliers": 0, "matches": info["matches"]})

    aligned, info = best
    # sanity: a resize-only fallback may still be right for already-aligned scans, so also try it
    plain = cv2.resize(filled, (W, H), interpolation=cv2.INTER_AREA)
    score = _ink_cover(g2, _gray(aligned))
    plain_score = _ink_cover(g2, _gray(plain))
    if plain_score > score + 0.02:
        aligned, info, score = plain, {"method": "resize", "inliers": 0, "matches": info.get("matches", 0)}, plain_score
    info["score"] = round(score, 3)
    info["ok"] = score >= 0.45
    return aligned, info


# ============================================================ 2. handwriting isolation
def isolate_ink(aligned: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """Ink that is on the scan but not on the blank form. 255 = handwriting."""
    filled = ink_mask(_gray(aligned))
    printed = cv2.dilate(ink_mask(_gray(ref)), np.ones((7, 7), np.uint8))   # tolerance for small misalignment
    hand = cv2.bitwise_and(filled, cv2.bitwise_not(printed))
    hand = cv2.morphologyEx(hand, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))   # re-join strokes cut at form lines
    n, lab, stats, _ = cv2.connectedComponentsWithStats(hand, connectivity=8)
    keep = np.zeros_like(hand)
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < 14:
            continue                                   # specks / scanner noise
        if (w > 40 and h <= 3) or (h > 40 and w <= 3):
            continue                                   # thin residue of a misaligned form line
        keep[lab == i] = 255
    return keep


# ============================================================ 3. reading fields
def _clip(b, W, H):
    x, y, w, h = [int(round(v)) for v in b]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + w), min(H, y + h)
    return x0, y0, max(1, x1 - x0), max(1, y1 - y0)


_NUM_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "l": "1", "I": "1", "|": "1", "!": "1",
                          "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2", "G": "6", "g": "9", "q": "9"})


def clean_number(raw: str) -> Tuple[str, float]:
    t = raw.strip().translate(_NUM_FIX)
    t = re.sub(r"[^0-9.,\-/$()+%]", "", t)          # also drops spaces: "98765 43210" -> "9876543210"
    ok = bool(re.search(r"\d", t))
    return t, (1.0 if ok else 0.3)


_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(raw: str, order: str = "DMY") -> Optional[str]:
    """Return ISO date or None. Digits-only confusions (O->0 etc.) are fixed; two-digit years -> 19xx/20xx."""
    t = raw.strip().translate(_NUM_FIX) if re.fullmatch(r"[0-9OolIS|!BZ/.\- ]+", raw.strip()) else raw.strip()
    d = m = y = None
    mt = re.fullmatch(r"(\d{1,4})\s*[/.\-\s]\s*(\d{1,2})\s*[/.\-\s]\s*(\d{1,4})", t)
    if mt:
        a, b, c = int(mt.group(1)), int(mt.group(2)), int(mt.group(3))
        if len(mt.group(1)) == 4:
            y, m, d = a, b, c
        else:
            if order == "MDY":
                m, d, y = a, b, c
            else:
                d, m, y = a, b, c
            if y < 100:
                y += 2000 if y <= (date.today().year % 100) else 1900
    else:
        mn = re.fullmatch(r"(\d{1,2})\s*(?:st|nd|rd|th)?\s*[\- ]?\s*([A-Za-z]{3,9})\.?,?\s*[\- ]?\s*(\d{2,4})", t)
        if mn and mn.group(2)[:3].lower() in _MONTHS:
            d, m, y = int(mn.group(1)), _MONTHS[mn.group(2)[:3].lower()], int(mn.group(3))
            if y < 100:
                y += 2000 if y <= (date.today().year % 100) else 1900
    try:
        return date(y, m, d).isoformat() if y else None
    except (ValueError, TypeError):
        return None


def snap_choice(raw: str, choices: List[str]) -> Tuple[str, float]:
    if not choices:
        return raw, 1.0
    r = raw.strip().lower()
    best, score = raw, 0.0
    for c in choices:
        s = difflib.SequenceMatcher(None, r, c.lower()).ratio()
        if c.lower().startswith(r) and len(r) >= 2:
            s = max(s, 0.85)
        if s > score:
            best, score = c, s
    return (best, score) if score >= 0.6 else (raw, score * 0.5)


def read_field(f: dict, ink_crop: np.ndarray) -> dict:
    """ink_crop: 255 = handwriting, same size as the field box. Returns the value record (no crop path)."""
    kind = f["type"]
    ratio = float((ink_crop > 0).mean()) if ink_crop.size else 0.0
    rec = {"field_id": f["id"], "name": f["name"], "label": f.get("label", ""), "type": kind,
           "text": "", "raw": "", "confidence": 1.0, "status": "ok", "engine": None, "ink": round(ratio, 4), "edited": False,
           "multiline": bool(f.get("multiline"))}

    if kind == "checkbox":
        h, w = ink_crop.shape[:2]
        inner = ink_crop[int(h * 0.18): int(h * 0.82), int(w * 0.18): int(w * 0.82)]
        r = float((inner > 0).mean()) if inner.size else 0.0
        rec["ink"] = round(r, 4)
        rec["text"] = "checked" if r > 0.06 else "unchecked"
        rec["confidence"] = 0.95 if (r > 0.12 or r < 0.015) else 0.6
        rec["engine"] = "ink-density"
    elif kind == "signature":
        rec["text"] = "present" if ratio > 0.01 else "absent"
        rec["confidence"] = 0.9 if (ratio > 0.03 or ratio < 0.003) else 0.6
        rec["engine"] = "ink-density"
    else:
        if ratio < 0.002 or int((ink_crop > 0).sum()) < 20:
            rec["status"] = "empty"
            return rec
        eng, degraded = htr.pick(f.get("handwritten", True))
        clean = 255 - ink_crop
        text, conf = eng.recognize(clean, kind, bool(f.get("multiline")))
        rec["engine"] = eng.name
        rec["raw"] = text
        if degraded:
            conf *= 0.6                      # handwriting through a printed-text engine: don't trust it
            rec["degraded"] = True
        if kind == "number":
            text, q = clean_number(text)
            conf *= q
        elif kind == "date":
            iso = parse_date(text, f.get("date_order", "DMY"))
            if iso:
                text = iso
            else:
                conf *= 0.5
        elif kind == "choice":
            text, s = snap_choice(text, f.get("choices", []))
            conf = min(1.0, 0.4 * conf + 0.6 * s) if s >= 0.6 else conf * 0.5
        else:
            text = re.sub(r"[ \t]+", " ", text).strip()
        rec["text"], rec["confidence"] = text, round(max(0.0, min(1.0, conf)), 3)
        if not text:
            rec["status"] = "empty" if ratio < 0.004 else "review"
    if rec["status"] != "empty" and rec["confidence"] < REVIEW_BELOW:
        rec["status"] = "review"
    rec["confidence"] = round(rec["confidence"], 3)
    return rec


def process(tpl: dict, filled: np.ndarray, filename: str, sid: str) -> dict:
    ref = cv2.imread(str(tpl_dir(tpl["id"]) / "ref.png"))
    aligned, info = align(filled, ref)
    hand = isolate_ink(aligned, ref)
    d = sub_dir(sid)
    (d / "crops").mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(d / "aligned.png"), aligned)
    H, W = ref.shape[:2]
    values = []
    for f in tpl["fields"]:
        x, y, w, h = _clip(f["bbox"], W, H)
        crop = hand[y: y + h, x: x + w]
        rec = read_field(f, crop)
        pad = 6
        view = aligned[max(0, y - pad): y + h + pad, max(0, x - pad): x + w + pad]     # what a human reviewer sees
        cv2.imwrite(str(d / "crops" / f"{f['id']}.png"), view)
        rec["bbox"] = [x, y, w, h]
        values.append(rec)
    sub = {"id": sid, "template_id": tpl["id"], "template_name": tpl["name"], "filename": filename,
           "created": store.now(), "status": "extracted", "alignment": info, "engine": htr.status(),
           "width": W, "height": H, "values": values}
    save_submission(sub)
    return sub


# ============================================================ field suggestion on a blank form
def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "field"


def _guess_type(label: str, w: int, h: int, box: bool) -> str:
    l = label.lower()
    if re.search(r"signature|sign here|signed", l):
        return "signature"
    if re.search(r"\bdate\b|dob|birth|d\.o\.b|expiry|valid", l):
        return "date"
    if re.search(r"phone|mobile|tel\b|contact no|amount|age\b|zip|pin ?code|postal|salary|income|aadhaar|account no|number\b|\bno\b", l):
        return "number"
    return "text"


def suggest_fields(img: np.ndarray, words: List[dict]) -> List[dict]:
    """Find fill-in areas on a blank form: boxes, checkboxes and underlines, labelled from nearby printed text."""
    gray = _gray(img)
    H, W = gray.shape
    bw = ink_mask(gray)
    lh = int(np.median([w["bbox"][3] for w in words])) if words else 24
    lh = max(18, min(lh, 60))

    hor = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, W // 40), 1)))
    ver = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(12, lh // 2))))
    # closed rectangles need shorter line segments than underlines do (a checkbox edge may be only ~30px)
    hor_s = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(12, lh // 2), 1)))
    lines = cv2.dilate(cv2.bitwise_or(hor_s, ver), np.ones((3, 3), np.uint8))

    # --- closed rectangles = interior regions bounded by lines
    n, lab, stats, _ = cv2.connectedComponentsWithStats(cv2.bitwise_not(lines), connectivity=4)
    boxes = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if x <= 1 or y <= 1 or x + w >= W - 1 or y + h >= H - 1:
            continue
        if area / float(w * h) < 0.85 or area > 0.25 * W * H:
            continue
        if (bw[y + 2: y + h - 2, x + 2: x + w - 2] > 0).mean() > 0.08:
            continue                                   # an entry box on a blank form is empty
        if max(18, 0.55 * lh) <= w <= 60 and max(18, 0.55 * lh) <= h <= 60 and 0.75 <= w / h <= 1.33:
            boxes.append(("checkbox", [x + 2, y + 2, w - 4, h - 4]))
        elif w >= 60 and h >= 0.8 * lh:
            boxes.append(("box", [x + 3, y + 3, w - 6, h - 6]))

    # --- underlines (not the edges of boxes already found)
    contours, _ = cv2.findContours(hor, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    unders = []
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w < max(60, W * 0.05) or h > 6:
            continue
        on_box = any(b[1] - 14 <= y <= b[1] + b[3] + 14 and x < b[0] + b[2] + 10 and x + w > b[0] - 10 for k, b in boxes if k == "box")
        if on_box:
            continue
        top = max(0, y - int(lh * 1.7))
        unders.append(("line", [x, top, w, y - top - 1]))

    words = [w for w in words if re.search(r"[A-Za-z0-9]", w["text"])]      # drop stray punctuation / box edges read as "|"

    def row_words(cy, tol):
        return [w for w in words if abs(w["bbox"][1] + w["bbox"][3] / 2 - cy) <= tol]

    def label_for(kind, b):
        x, y, w, h = b
        cy = y + h / 2
        if kind == "checkbox":                                      # option text sits to the right
            cand = sorted([wd for wd in row_words(cy, max(h, lh) * 0.7) if wd["bbox"][0] >= x + w - 2 and wd["bbox"][0] - (x + w) < lh * 2.2],
                          key=lambda wd: wd["bbox"][0])
            out, edge = [], x + w
            for wd in cand:
                if wd["bbox"][0] - edge > lh * 1.4:
                    break
                out.append(wd["text"]); edge = wd["bbox"][0] + wd["bbox"][2]
            if out:
                return " ".join(out).strip(":")
        ref_y = y + h - lh * 0.5 if kind == "line" else y + min(h / 2, lh * 0.3)   # tall boxes: label is top-aligned
        left = sorted([wd for wd in row_words(ref_y, lh * (0.8 if kind == "line" else 1.1)) if wd["bbox"][0] + wd["bbox"][2] <= x + 6],
                      key=lambda wd: -wd["bbox"][0])
        out, edge = [], x
        for wd in left:
            if edge - (wd["bbox"][0] + wd["bbox"][2]) > (lh * 12 if not out else lh * 1.6):   # nearest word may be far; the rest must be adjacent
                break
            out.insert(0, wd["text"]); edge = wd["bbox"][0]
        if out:
            return " ".join(out).strip(": ")
        above = [wd for wd in words if y - lh * 3 <= wd["bbox"][1] + wd["bbox"][3] <= y + 4
                 and x - 30 <= wd["bbox"][0] + wd["bbox"][2] / 2 <= x + w + 30]
        if above:
            ymax = max(wd["bbox"][1] for wd in above)
            line = sorted([wd for wd in above if abs(wd["bbox"][1] - ymax) < lh * 0.6], key=lambda wd: wd["bbox"][0])
            return " ".join(wd["text"] for wd in line).strip(": ")
        return ""

    out, seen = [], set()
    for kind, b in sorted(boxes + unders, key=lambda kb: (kb[1][1], kb[1][0])):
        # printed words inside the region (e.g. a label printed on the underline): start after them
        inside = [wd for wd in words if b[0] <= wd["bbox"][0] + wd["bbox"][2] / 2 <= b[0] + b[2] and b[1] <= wd["bbox"][1] + wd["bbox"][3] / 2 <= b[1] + b[3]]
        if kind != "checkbox" and inside:
            right = max(wd["bbox"][0] + wd["bbox"][2] for wd in inside)
            if right < b[0] + b[2] * 0.6:
                nx = right + 6
                b = [nx, b[1], b[0] + b[2] - nx, b[3]]
            else:
                continue                                           # printed text fills the box: not an entry area
        if b[2] < 10 or b[3] < 8:
            continue
        label = label_for(kind, b)
        ftype = "checkbox" if kind == "checkbox" else _guess_type(label, b[2], b[3], kind == "box")
        name = _slug(label) if label else f"field_{len(out) + 1}"
        base, k = name, 2
        while name in seen:
            name, k = f"{base}_{k}", k + 1
        seen.add(name)
        multiline = bool(kind == "box" and b[3] > 2.4 * lh)
        out.append({"id": store.new_id()[:8], "name": name, "label": label, "type": ftype, "bbox": [int(v) for v in b],
                    "handwritten": True, "multiline": multiline, "choices": [], "date_order": "DMY"})
    return out


# ============================================================ training samples (learning from corrections)
def save_samples(sub: dict, edited_ids: set) -> int:
    """Store (crop image, text) pairs - the dataset for fine-tuning a recognizer. Only human-corrected values and
    confidently-read values are kept; unverified low-confidence guesses are skipped."""
    base = root() / "samples" / sub["template_id"]
    base.mkdir(parents=True, exist_ok=True)
    src = sub_dir(sub["id"])
    ref = cv2.imread(str(tpl_dir(sub["template_id"]) / "ref.png"))
    aligned = cv2.imread(str(src / "aligned.png"))
    hand = isolate_ink(aligned, ref) if aligned is not None and ref is not None else None
    n = 0
    meta = base / "labels.jsonl"
    done = set()
    if meta.exists():
        done = {json.loads(l)["file_name"] for l in meta.read_text().splitlines() if l.strip()}
    with meta.open("a") as fh:
        for v in sub["values"]:
            if v["type"] in ("checkbox", "signature") or v["status"] == "empty" and not v["text"]:
                continue
            if v["status"] == "review" and not v.get("edited"):
                continue            # an unverified low-confidence guess must never become "ground truth"
            fn = f"{sub['id']}_{v['field_id']}.png"
            if fn in done or hand is None:
                continue
            x, y, w, h = v["bbox"]
            cv2.imwrite(str(base / fn), 255 - hand[y: y + h, x: x + w])
            fh.write(json.dumps({"file_name": fn, "text": v["text"], "field": v["name"], "type": v["type"],
                                 "engine_text": v.get("raw", ""), "corrected": v["field_id"] in edited_ids}) + "\n")
            n += 1
    return n


def export_samples_zip(template_id: Optional[str] = None) -> bytes:
    buf = io.BytesIO()
    base = root() / "samples"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        rows = ["file_name,text"]
        for d in sorted(base.iterdir()) if base.exists() else []:
            if template_id and d.name != template_id:
                continue
            for line in (d / "labels.jsonl").read_text().splitlines() if (d / "labels.jsonl").exists() else []:
                r = json.loads(line)
                z.write(d / r["file_name"], f"images/{r['file_name']}")
                rows.append(f"images/{r['file_name']},\"{r['text'].replace(chr(34), chr(34) * 2)}\"")
        z.writestr("metadata.csv", "\n".join(rows) + "\n")
        z.writestr("README.txt", "Image/text pairs from corrected handwritten forms. 'metadata.csv' follows the Hugging Face "
                   "'imagefolder' format and can be used to fine-tune TrOCR (see the project README).\n")
    return buf.getvalue()
