"""Table detection and extraction.

One code path does the work: `extract_region(words, bbox, edges, gray)` turns a rectangular region
into a grid of cells. Auto-detection only has to find the region; the UI reuses the same function
when the user draws a table, resizes it, or drags a column divider.

Column edges come from (in order): explicit edges -> ruled vertical lines in the image ->
vertical white-space gaps between the words ("projection").
Row bands come from ruled horizontal lines (if the table is fully ruled) or from text lines,
with wrapped continuation lines merged into the row above.
"""
import bisect
import re
import statistics
import uuid
from typing import List, Optional

import cv2
import numpy as np

from .extract import AMOUNT_RE, DATE_RE, _LEX_INDEX, group_lines, norm_label, split_segments, union, words_in_box

HEADER_WORDS = {
    "description", "item", "items", "qty", "quantity", "qnty", "unit", "price", "rate", "amount", "total",
    "tax", "vat", "gst", "hsn", "sku", "sr", "no", "#", "discount", "disc", "particulars", "product",
    "service", "details", "uom", "code", "cgst", "sgst", "igst", "net", "gross", "hours", "days", "date", "sl",
}
STRONG = {"description", "item", "items", "qty", "quantity", "qnty", "unit", "price", "rate", "particulars",
          "product", "hsn", "sku", "service", "hours", "uom"}
STOP_LABELS = {"subtotal", "tax", "total", "discount", "shipping"}   # canonical lexicon names that end a table


def _uid() -> str:
    return uuid.uuid4().hex[:10]


# ------------------------------------------------------------------ header / end-of-table heuristics
def _hits(texts: List[str]):
    hits = strong = 0
    for t in texts:
        toks = set(re.findall(r"[a-z#]+", t.lower()))
        if toks & HEADER_WORDS:
            hits += 1
        if toks & STRONG:
            strong += 1
    return hits, strong


def looks_like_header(texts: List[str], min_cols=3) -> bool:
    texts = [t for t in texts if t.strip()]
    if len(texts) < min_cols:
        return False
    hits, strong = _hits(texts)
    digits = sum(len(re.findall(r"\d", t)) for t in texts)
    return hits >= 2 and strong >= 1 and digits <= 2


def _valueish(t: str) -> bool:
    return bool(re.search(r"\d", t))


def _is_stop_line(ln: dict) -> bool:
    first = ln["segs"][0]["text"]
    n = norm_label(first.rstrip(":"))
    if _LEX_INDEX.get(n) in STOP_LABELS:
        return True
    if re.match(r"^[A-Za-z][A-Za-z .#/&'-]{1,30}:\s", ln["segs"][0]["text"] + " ") and len(ln["segs"]) <= 2:
        return True       # "Payment Terms: Net 30" below the table
    return False


# ------------------------------------------------------------------ ruling lines (bordered tables)
def _clusters(idx: np.ndarray) -> List[float]:
    if idx.size == 0:
        return []
    out, start, prev = [], idx[0], idx[0]
    for v in idx[1:]:
        if v - prev > 3:
            out.append((start + prev) / 2.0); start = v
        prev = v
    out.append((start + prev) / 2.0)
    return out


def ruling(gray: np.ndarray, bbox, pad=10):
    """Interior vertical (xs) and horizontal (ys) ruling lines inside bbox, in page coordinates."""
    H, W = gray.shape[:2]
    x0, y0 = max(0, int(bbox[0] - pad)), max(0, int(bbox[1] - pad))
    x1, y1 = min(W, int(bbox[0] + bbox[2] + pad)), min(H, int(bbox[1] + bbox[3] + pad))
    crop = gray[y0:y1, x0:x1]
    if crop.size == 0 or crop.shape[0] < 10 or crop.shape[1] < 10:
        return [], []
    _, bw = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Otsu alone loses pale grid lines whenever a dark header bar drags the threshold down. A black-hat picks out
    # any thin dark structure regardless of what else is on the page, so combine both.
    thin = cv2.morphologyEx(crop, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
    bw = cv2.bitwise_or(bw, (thin > 28).astype(np.uint8) * 255)
    w, h = crop.shape[1], crop.shape[0]
    hor = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, int(w * 0.55)), 1)))
    ver = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(15, int(h * 0.55)))))
    ys = [y0 + v for v in _clusters(np.where(hor.sum(axis=1) > 0)[0])]
    xs = [x0 + v for v in _clusters(np.where(ver.sum(axis=0) > 0)[0])]
    m = 6
    xs = [x for x in xs if bbox[0] + m < x < bbox[0] + bbox[2] - m]
    ys = [y for y in ys if bbox[1] + m < y < bbox[1] + bbox[3] - m]
    return xs, ys


# ------------------------------------------------------------------ columns
def projection_edges(ws: List[dict], x0: int, x1: int) -> List[int]:
    med = statistics.median(w["bbox"][3] for w in ws)
    thr = max(0.9 * med, 10)
    iv = sorted((w["bbox"][0], w["bbox"][0] + w["bbox"][2]) for w in ws)
    merged = [list(iv[0])]
    for a, b in iv[1:]:
        if a - merged[-1][1] <= thr:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [int(x0)] + [int((merged[i][1] + merged[i + 1][0]) / 2) for i in range(len(merged) - 1)] + [int(x1)]


def _intervals(ws: List[dict], thr: float):
    iv = sorted((w["bbox"][0], w["bbox"][0] + w["bbox"][2]) for w in ws)
    merged = [list(iv[0])]
    for a, b in iv[1:]:
        if a - merged[-1][1] <= thr:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def smart_edges(ws: List[dict], x0: int, x1: int) -> List[int]:
    """Column edges for tables without ruling lines.

    Plain projection over ALL words breaks when a heading is left-aligned but its numbers are right-aligned (the
    heading becomes a column of its own), and when a heading was not read at all. So: take the column structure
    from the BODY rows, and use the heading's own segments only to widen those columns when the counts agree."""
    lines = group_lines(ws)
    if len(lines) < 3:
        return projection_edges(ws, x0, x1)
    med = statistics.median(w["bbox"][3] for w in ws)
    thr = max(0.9 * med, 10)
    body = _intervals([w for l in lines[1:] for w in l["words"]], thr)
    segs = split_segments(lines[0])
    hdr = [[s_["bbox"][0], s_["bbox"][0] + s_["bbox"][2]] for s_ in segs]
    if len(hdr) == len(body):                      # same number of columns: widen each by its heading
        body = [[min(a[0], b[0]), max(a[1], b[1])] for a, b in zip(body, hdr)]
    elif len(hdr) > len(body):                     # heading has MORE parts than the body: fall back to everything
        return projection_edges(ws, x0, x1)
    return [int(x0)] + [int((body[i][1] + body[i + 1][0]) / 2) for i in range(len(body) - 1)] + [int(x1)]


def _clip_edges(edges, x0, x1) -> List[int]:
    inner = sorted({int(e) for e in edges[1:-1] if x0 + 4 < e < x1 - 4})
    return [int(x0)] + inner + [int(x1)]


def _col_of(edges, cx) -> int:
    return max(0, min(len(edges) - 2, bisect.bisect_right(edges, cx) - 1))


def _cell(wlist: List[dict]) -> dict:
    if not wlist:
        return {"text": "", "bbox": None}
    text = " ".join(" ".join(w["text"] for w in l["words"]) for l in group_lines(wlist))
    return {"text": text, "bbox": union([w["bbox"] for w in wlist])}


def _col_type(texts: List[str]) -> str:
    vals = [t.strip() for t in texts if t.strip()]
    if not vals:
        return "text"
    amt = sum(1 for v in vals if AMOUNT_RE.match(v))
    dt = sum(1 for v in vals if DATE_RE.match(v))
    if dt / len(vals) >= 0.6:
        return "date"
    if amt / len(vals) >= 0.6:
        return "amount" if any(re.search(r"[$€£₹.,]", v) for v in vals) else "number"
    return "text"


# ------------------------------------------------------------------ the core
def extract_region(words: List[dict], bbox, edges: Optional[List[int]] = None, gray: Optional[np.ndarray] = None,
                   header: Optional[bool] = None, page: int = 0, source: str = "auto") -> Optional[dict]:
    bbox = [int(round(v)) for v in bbox]
    ws = words_in_box(words, bbox, margin=2)
    if not ws or bbox[2] < 10 or bbox[3] < 6:
        return None
    x0, x1 = bbox[0], bbox[0] + bbox[2]

    xs, ys = ([], [])
    if gray is not None:
        xs, ys = ruling(gray, bbox)
    if edges and len(edges) >= 2:
        edges = _clip_edges(edges, x0, x1)
    elif xs:
        edges = _clip_edges([x0] + xs + [x1], x0, x1)
    else:
        edges = smart_edges(ws, x0, x1)

    # --- row groups
    ruled_rows = len(ys) >= 3
    if ruled_rows:
        bounds = [bbox[1]] + sorted(ys) + [bbox[1] + bbox[3]]
        groups = [[] for _ in range(len(bounds) - 1)]
        for w in ws:
            cy = w["bbox"][1] + w["bbox"][3] / 2
            groups[max(0, min(len(groups) - 1, bisect.bisect_right(bounds, cy) - 1))].append(w)
        groups = [g for g in groups if g]
    else:
        groups = [l["words"] for l in group_lines(ws)]

    def row_of(g):
        cols = [[] for _ in range(len(edges) - 1)]
        for w in g:
            cols[_col_of(edges, w["bbox"][0] + w["bbox"][2] / 2)].append(w)
        ys0 = min(w["bbox"][1] for w in g); ys1 = max(w["bbox"][1] + w["bbox"][3] for w in g)
        return {"y0": int(ys0), "y1": int(ys1), "cells": [_cell(c) for c in cols], "_h": statistics.median(w["bbox"][3] for w in g)}

    rows = [row_of(g) for g in groups]
    if not rows:
        return None

    # --- header?
    first_texts = [c["text"] for c in rows[0]["cells"]]
    has_header = looks_like_header(first_texts, min_cols=2) if header is None else bool(header)
    ncol = len(edges) - 1
    if has_header:
        hdr = rows.pop(0)
    else:
        hdr = {"y0": rows[0]["y0"], "y1": rows[0]["y0"],
               "cells": [{"text": f"Column {i + 1}", "bbox": None} for i in range(ncol)]}

    # --- merge wrapped continuation lines (text-line mode only)
    if not ruled_rows:
        merged: List[dict] = []
        for r in rows:
            nonempty = [i for i, c in enumerate(r["cells"]) if c["text"].strip()]
            prev = merged[-1] if merged else None
            if (prev and len(nonempty) == 1 and sum(1 for c in prev["cells"] if c["text"].strip()) >= 2
                    and (r["y0"] - prev["y1"]) < 0.8 * r["_h"]
                    and re.search(r"[A-Za-z]", r["cells"][nonempty[0]]["text"])
                    and re.search(r"[A-Za-z]{3}", prev["cells"][nonempty[0]]["text"])):   # continues a text column
                i = nonempty[0]
                pc, rc = prev["cells"][i], r["cells"][i]
                pc["text"] = (pc["text"] + " " + rc["text"]).strip()
                pc["bbox"] = union([b for b in (pc["bbox"], rc["bbox"]) if b])
                prev["y1"] = max(prev["y1"], r["y1"])
                continue
            merged.append(r)
        rows = merged

    rows = [r for r in rows if any(c["text"].strip() for c in r["cells"])]
    if not rows:
        return None
    for r in rows:
        r.pop("_h", None)
    hdr.pop("_h", None)

    cols = [{"type": _col_type([r["cells"][i]["text"] for r in rows])} for i in range(ncol)]
    filled = sum(1 for r in rows for c in r["cells"] if c["text"].strip()) / max(1, len(rows) * ncol)
    conf = round(min(1.0, (0.55 + 0.35 * min(1.0, filled * 1.4)) * (1.0 if has_header else 0.8)), 2)
    return {
        "id": _uid(), "page": page, "bbox": bbox, "edges": edges, "has_header": has_header,
        "header": hdr, "rows": rows, "columns": cols, "confidence": conf, "source": source,
    }



# ------------------------------------------------------------------ OCR repair using what we know about tables
_VOCAB = sorted(HEADER_WORDS | {"id", "name", "code", "number", "part", "size", "weight", "unit", "units", "balance", "due",
                                "order", "reference", "ref", "type", "status", "notes", "remarks", "currency"})


def _lev1(a: str, b: str) -> bool:
    """True when a and b differ by at most one substitution, insertion or deletion."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    a, b = (a, b) if len(a) < len(b) else (b, a)
    return any(a == b[:i] + b[i + 1:] for i in range(len(b)))


def snap_header(text: str) -> str:
    """Fix one-letter OCR slips in column headings using the heading vocabulary: 'Qry' -> 'Qty', 'Untt Price' ->
    'Unit Price', 'item Code' -> 'Item Code'. Only touches words that are not already a known heading word."""
    out = []
    for tok in text.split():
        core = re.sub(r"[^A-Za-z]", "", tok)
        low = core.lower()
        if len(core) >= 3 and low not in _VOCAB:
            cand = [v for v in _VOCAB if len(v) >= 3 and v != low and _lev1(low, v) and v[0] == low[0]]
            if len(cand) == 1:
                tok = tok.replace(core, cand[0].capitalize() if core[:1].isupper() else cand[0])
        out.append(tok)
    res = " ".join(out)
    return res[:1].upper() + res[1:] if res and res.split()[0].lower() in _VOCAB else res


_TO_LETTER = {"€": "E", "0": "O", "5": "S", "1": "I", "8": "B", "2": "Z", "|": "I"}
_TO_DIGIT = {"O": "0", "o": "0", "S": "5", "I": "1", "l": "1", "B": "8", "Z": "2"}


def _shape(t: str) -> str:
    return "".join("9" if c.isdigit() else "a" if c.isalpha() else c for c in t)


def repair_columns(t: dict) -> int:
    """Codes like 'A-1001' share one shape down a column. When one cell differs only by look-alike characters
    ('€-5005', 'A-1O01') it is corrected to the column's shape. Returns the number of cells changed."""
    n = 0
    for ci in range(len(t["edges"]) - 1):
        cells = [r["cells"][ci] for r in t["rows"] if ci < len(r["cells"]) and r["cells"][ci]["text"].strip()]
        if len(cells) < 4:
            continue
        shapes = [_shape(c["text"].strip()) for c in cells]
        dom = max(set(shapes), key=shapes.count)
        if shapes.count(dom) < 0.6 * len(shapes) or not re.search(r"[9a]", dom) or " " in dom:
            continue
        for c in cells:
            txt = c["text"].strip()
            if _shape(txt) == dom or len(txt) != len(dom):
                continue
            fixed = []
            for ch, want in zip(txt, dom):
                if want == "9" and not ch.isdigit():
                    ch = _TO_DIGIT.get(ch, ch)
                elif want == "a" and not ch.isalpha():
                    ch = _TO_LETTER.get(ch, ch)
                fixed.append(ch)
            new = "".join(fixed)
            if _shape(new) == dom:
                c["raw"], c["text"], c["repaired"] = c.get("raw", txt), new, True
                n += 1
    return n


def polish(t: dict) -> int:
    """Vocabulary / shape repairs that need no image. Idempotent; remembers the original text in cell['raw']."""
    n = repair_columns(t)
    if t.get("has_header"):
        for c in t["header"]["cells"]:
            new = snap_header(c["text"]) if c["text"].strip() else c["text"]
            if new != c["text"]:
                c["raw"], c["text"], c["repaired"] = c.get("raw", c["text"]), new, True
                n += 1
    return n


# ------------------------------------------------------------------ auto detection
def detect(words: List[dict], page: int = 0, gray: Optional[np.ndarray] = None) -> List[dict]:
    if not words:
        return []
    lines = group_lines(words)
    for ln in lines:
        ln["segs"] = split_segments(ln)
    tables, i, used = [], 0, set()
    while i < len(lines):
        ln = lines[i]
        if not looks_like_header([s["text"] for s in ln["segs"]]):
            i += 1
            continue
        body = []
        last_bottom = ln["bbox"][1] + ln["bbox"][3]
        j = i + 1
        while j < len(lines):
            nx = lines[j]
            gap = nx["bbox"][1] - last_bottom
            lone_text = len(nx["segs"]) == 1 and not _valueish(nx["segs"][0]["text"])
            if gap > 5 * nx["h"] or (gap > 2.5 * nx["h"] and lone_text) or _is_stop_line(nx):
                break
            if looks_like_header([s["text"] for s in nx["segs"]]):
                break
            body.append(nx)
            last_bottom = nx["bbox"][1] + nx["bbox"][3]
            j += 1
        # need at least one row that looks like data: >=2 cells and some numeric content
        data_rows = [b for b in body if len(b["segs"]) >= 2 and any(_valueish(s["text"]) for s in b["segs"])]
        if data_rows:
            box = union([ln["bbox"]] + [b["bbox"] for b in body])
            box = [box[0] - 4, box[1] - 4, box[2] + 8, box[3] + 8]
            t = extract_region(words, box, gray=gray, header=True, page=page)
            if t and len(t["edges"]) >= 3 and t["rows"]:
                tables.append(t)
                used.update(range(i, j))
                i = j
                continue
        i += 1
    tables.extend(_headerless(words, lines, used, page, gray))
    return sorted(tables, key=lambda t: t["bbox"][1])


# ------------------------------------------------------------------ export helpers


def _headerless(words, lines, used, page, gray) -> List[dict]:
    """Tables whose heading could not be read at all (or has none): three or more consecutive lines that each split
    into 3+ cells and carry numbers. The columns are named 'Column n' until a heading is recovered or typed in."""
    def cand(k):
        ln = lines[k]
        return (k not in used and len(ln["segs"]) >= 3 and sum(_valueish(s_["text"]) for s_ in ln["segs"]) >= 2
                and not _is_stop_line(ln))
    out, k = [], 0
    while k < len(lines):
        if not cand(k):
            k += 1
            continue
        j = k
        while j + 1 < len(lines) and cand(j + 1) and lines[j + 1]["bbox"][1] - (lines[j]["bbox"][1] + lines[j]["bbox"][3]) <= 2.5 * lines[j + 1]["h"]:
            j += 1
        if j - k + 1 >= 3:
            box = union([lines[m]["bbox"] for m in range(k, j + 1)])
            t = extract_region(words, [box[0] - 4, box[1] - 4, box[2] + 8, box[3] + 8], gray=gray, header=False, page=page)
            if t and len(t["edges"]) >= 4 and len(t["rows"]) >= 3:
                t["headerless"] = True
                out.append(t)
        k = j + 1
    return out


def column_names(t: dict) -> List[str]:
    names, seen = [], {}
    for i, c in enumerate(t["header"]["cells"]):
        n = c["text"].strip() or f"Column {i + 1}"
        seen[n] = seen.get(n, 0) + 1
        names.append(n if seen[n] == 1 else f"{n} ({seen[n]})")
    return names


def table_rows_as_dicts(t: dict) -> List[dict]:
    names = column_names(t)
    return [{names[i]: r["cells"][i]["text"] for i in range(min(len(names), len(r["cells"])))} for r in t["rows"]]


# ------------------------------------------------------------------ learning
def learnable(t: dict, W: int, H: int) -> dict:
    return {
        "region": [t["bbox"][0] / W, t["bbox"][1] / H, t["bbox"][2] / W, t["bbox"][3] / H],
        "edges": [e / W for e in t["edges"]],
        "header": [c["text"] for c in t["header"]["cells"]] if t.get("has_header") else None,
        "has_header": bool(t.get("has_header")),
    }


def from_template(tts: List[dict], W: int, H: int, words: List[dict], gray, auto: List[dict], page=0) -> List[dict]:
    """Rebuild tables from learned columns/regions. If auto-detection found a table at the same
    place, its vertical extent is kept (row count varies per invoice); otherwise the stored region is used."""
    out = []
    for tt in tts:
        rx, ry, rw, rh = tt["region"]
        region = [rx * W, ry * H, rw * W, rh * H]
        match = None
        for a in auto:
            ov_y = min(a["bbox"][1] + a["bbox"][3], region[1] + region[3]) - max(a["bbox"][1], region[1])
            if ov_y > 0.3 * min(a["bbox"][3], region[3]) and abs(a["bbox"][0] - region[0]) < 0.1 * W:
                match = a
                break
        if match:
            region = [region[0], match["bbox"][1], region[2], match["bbox"][3]]
        edges = [e * W for e in tt["edges"]]
        t = extract_region(words, region, edges=edges, gray=gray, header=tt.get("has_header"), page=page, source="template")
        if t:
            out.append(t)
    return out
