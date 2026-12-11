"""Heuristic key/value detection from OCR word boxes.

Strategies (highest confidence first):
  1. "Key: Value" on one line (colon pairs, several per line supported)
  2. "Key:" with an address-like block underneath (Bill To:, Ship To:)
  3. Column-header row with a value row beneath (INVOICE # | DATE | DUE DATE)
  4. Two-cell rows separated by a wide gap (Subtotal ........ $100.00)
  5. A known label alone on a line with the value underneath
  6. Vendor name guess from the largest text near the top
"""
import difflib
import re
import statistics
import uuid
from typing import Dict, List, Optional, Set

LEXICON: Dict[str, List[str]] = {
    "invoice_number": ["invoice number", "invoice no", "invoice #", "invoice id", "inv no", "inv #",
                       "inv number", "invoice num", "bill no", "bill number", "document number", "doc no"],
    "invoice_date": ["invoice date", "date of issue", "issue date", "date issued", "bill date", "date", "inv date"],
    "due_date": ["due date", "payment due", "date due", "due on", "pay by", "due"],
    "po_number": ["po number", "po no", "po #", "purchase order", "purchase order no", "po", "po ref"],
    "subtotal": ["subtotal", "sub total", "net amount", "net total", "amount before tax"],
    "tax": ["tax", "vat", "gst", "sales tax", "tax amount", "igst", "cgst", "sgst", "hst", "vat amount"],
    "discount": ["discount"],
    "shipping": ["shipping", "freight", "shipping and handling", "shipping & handling", "delivery charge"],
    "total": ["total", "total due", "amount due", "balance due", "grand total", "total amount",
              "invoice total", "amount payable", "total payable", "total amount due"],
    "currency": ["currency"],
    "payment_terms": ["payment terms", "terms", "net terms"],
    "bill_to": ["bill to", "billed to", "invoice to", "customer", "sold to", "client"],
    "ship_to": ["ship to", "shipped to", "deliver to"],
    "vendor_name": ["from", "vendor", "supplier", "seller", "issued by", "remit to"],
    "tax_id": ["vat number", "vat no", "vat id", "tax id", "tax number", "gstin", "gst no", "gst number",
               "ein", "tin", "pan", "abn"],
    "email": ["email", "e-mail"],
    "phone": ["phone", "tel", "telephone", "mobile"],
    "website": ["website", "web"],
    "bank_account": ["account number", "account no", "iban", "bank account", "acct no"],
    "customer_id": ["customer id", "customer no", "customer number", "client id", "account id"],
}
BLOCK_KEYS = {"bill_to", "ship_to", "vendor_name"}
TABLE_WORDS = {"description", "qty", "quantity", "unit", "price", "amount", "rate", "item", "items", "hsn", "sku"}

DATE_RE = re.compile(
    r"^(\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}|\d{1,2}[ -](jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[ -,]*\d{2,4}"
    r"|(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? \d{1,2},? \d{2,4})$", re.I)
AMOUNT_RE = re.compile(r"^[-(]?[$€£₹]?\s?[A-Z]{0,3}\s?[$€£₹]?\s?\d[\d,]*(\.\d{1,2})?\)?%?$")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")

_LEX_INDEX: Dict[str, str] = {}


def norm_label(s: str) -> str:
    s = re.sub(r"\([^)]*\)", " ", s.lower())  # "Tax (10%)" -> "tax"
    s = s.replace("&", " and ").replace("-", " ")
    s = re.sub(r"[.:]", "", s)
    s = re.sub(r"[^\w# ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


for _name, _aliases in LEXICON.items():
    for _a in _aliases:
        _LEX_INDEX[norm_label(_a)] = _name


def canonical_name(label: str) -> str:
    n = norm_label(label)
    if n in _LEX_INDEX:
        return _LEX_INDEX[n]
    return re.sub(r"[^a-z0-9]+", "_", n.replace("#", " number ")).strip("_") or "field"


def infer_type(text: str) -> str:
    t = text.strip()
    if DATE_RE.match(t):
        return "date"
    if EMAIL_RE.fullmatch(t):
        return "email"
    if AMOUNT_RE.match(t) and re.search(r"\d", t):
        return "amount"
    if re.search(r"\d", t) and re.search(r"[A-Za-z]", t) and len(t) < 30 and " " not in t:
        return "id"
    return "text"


# ---------------------------------------------------------------- geometry
def union(boxes) -> List[int]:
    x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes); y1 = max(b[1] + b[3] for b in boxes)
    return [int(x0), int(y0), int(x1 - x0), int(y1 - y0)]


def center_in(word_box, box, margin=0) -> bool:
    cx = word_box[0] + word_box[2] / 2
    cy = word_box[1] + word_box[3] / 2
    return box[0] - margin <= cx <= box[0] + box[2] + margin and box[1] - margin <= cy <= box[1] + box[3] + margin


def words_in_box(words: List[dict], box, margin=3) -> List[dict]:
    hit = [w for w in words if center_in(w["bbox"], box, margin)]
    return sorted(hit, key=lambda w: (round(w["bbox"][1] / max(1, w["bbox"][3]) ), w["bbox"][0]))


def text_of(words: List[dict]) -> str:
    """Join words in reading order, line by line."""
    if not words:
        return ""
    lines = group_lines(words)
    return ", ".join(" ".join(w["text"] for w in l["words"]) for l in lines) if len(lines) > 1 else \
        " ".join(w["text"] for w in lines[0]["words"])


# ---------------------------------------------------------------- lines
def group_lines(words: List[dict]) -> List[dict]:
    ws = sorted(words, key=lambda w: w["bbox"][1] + w["bbox"][3] / 2)
    lines: List[dict] = []
    for w in ws:
        cy = w["bbox"][1] + w["bbox"][3] / 2
        placed = False
        for ln in reversed(lines[-3:]):
            if abs(cy - ln["cy"]) < 0.55 * max(ln["h"], w["bbox"][3]):
                ln["words"].append(w)
                ys = [x["bbox"][1] + x["bbox"][3] / 2 for x in ln["words"]]
                ln["cy"] = sum(ys) / len(ys)
                ln["h"] = statistics.median(x["bbox"][3] for x in ln["words"])
                placed = True
                break
        if not placed:
            lines.append({"words": [w], "cy": cy, "h": w["bbox"][3]})
    for ln in lines:
        ln["words"].sort(key=lambda w: w["bbox"][0])
        ln["bbox"] = union([w["bbox"] for w in ln["words"]])
    lines.sort(key=lambda l: l["cy"])
    return lines


def split_segments(line: dict) -> List[dict]:
    """Split a line into cells separated by wide horizontal gaps."""
    thr = max(1.4 * line["h"], 24)
    segs, cur = [], [line["words"][0]]
    for prev, w in zip(line["words"], line["words"][1:]):
        gap = w["bbox"][0] - (prev["bbox"][0] + prev["bbox"][2])
        if gap > thr:
            segs.append(cur); cur = [w]
        else:
            cur.append(w)
    segs.append(cur)
    return [{"words": s, "bbox": union([w["bbox"] for w in s]),
             "text": " ".join(w["text"] for w in s)} for s in segs]


def is_value_like(text: str) -> bool:
    t = text.strip()
    return bool(re.search(r"\d", t)) or bool(EMAIL_RE.search(t))


def is_label_like(text: str, known: Set[str]) -> bool:
    t = text.strip().rstrip(":")
    n = norm_label(t)
    if n in _LEX_INDEX or n in known:
        return True
    t = re.sub(r"\([^)]*\)", "", t).strip()
    if len(t) > 40 or len(t.split()) > 5 or not re.search(r"[A-Za-z]", t):
        return False
    return len(re.findall(r"\d", t)) <= 1 and AMOUNT_RE.match(t) is None and not DATE_RE.match(t)


def is_known(text: str, known: Set[str]) -> bool:
    n = norm_label(text.rstrip(":"))
    return n in _LEX_INDEX or n in known


# ---------------------------------------------------------------- field building
def _conf(words: List[dict]) -> float:
    return sum(w["conf"] for w in words) / (100.0 * max(1, len(words)))


def make_field(key_words, value_words, strength, source="auto", key_text=None, key_box=None, value_box=None):
    kb = key_box or (union([w["bbox"] for w in key_words]) if key_words else None)
    vb = value_box or union([w["bbox"] for w in value_words])
    ktext = key_text if key_text is not None else " ".join(w["text"] for w in key_words).strip()
    ktext = ktext.strip().rstrip(":").strip()
    vtext = text_of(value_words)
    allw = list(key_words) + list(value_words)
    conf = round(min(1.0, _conf(allw) * strength + (0.08 if is_known(ktext, set()) else 0)), 2)
    return {
        "id": uuid.uuid4().hex[:10],
        "key": {"text": ktext, "bbox": kb},
        "value": {"text": vtext, "bbox": vb},
        "type": infer_type(vtext),
        "confidence": conf,
        "source": source,
        "_wids": [id(w) for w in allw],
    }


def _split_colon_word(w: dict):
    """'Date:2024-01-01' -> ('Date:', '2024-01-01') as pseudo words with proportional boxes."""
    t = w["text"]
    i = t.find(":")
    if i <= 0 or i == len(t) - 1:
        return None
    x, y, bw, bh = w["bbox"]
    frac = (i + 1) / len(t)
    left = {"text": t[: i + 1], "bbox": [x, y, max(1, int(bw * frac)), bh], "conf": w["conf"]}
    right = {"text": t[i + 1:], "bbox": [x + int(bw * frac), y, max(1, bw - int(bw * frac)), bh], "conf": w["conf"]}
    return left, right


def _colon_index(words: List[dict]) -> List[int]:
    idx = []
    for i, w in enumerate(words):
        t = w["text"]
        if ":" not in t:
            continue
        if re.search(r"\d:\d", t) or t.lower().startswith(("http", "mailto")):
            continue
        idx.append(i)
    return idx


def extract_fields(words: List[dict], page_w: int, page_h: int, known_labels: Optional[Set[str]] = None) -> List[dict]:
    known = known_labels or set()
    if not words:
        return []
    lines = group_lines(words)
    for ln in lines:
        ln["segs"] = split_segments(ln)
    used: Set[int] = set()
    fields: List[dict] = []

    def free(ws):
        return all(id(w) not in used for w in ws)

    def claim(f):
        used.update(f["_wids"])
        fields.append(f)

    # ---- 1/2. colon pairs ------------------------------------------------
    for li, ln in enumerate(lines):
        for seg in ln["segs"]:
            ws = list(seg["words"])
            # expand 'Date:2024' glued words
            expanded = []
            for w in ws:
                sp = _split_colon_word(w) if not re.search(r"\d:\d", w["text"]) and not w["text"].lower().startswith("http") else None
                if sp:
                    expanded.extend(sp)
                else:
                    expanded.append(w)
            ws = expanded
            cidx = _colon_index(ws)
            if not cidx:
                continue
            prev_end = 0
            for n, ci in enumerate(cidx):
                # key = up to 4 words ending at the colon, not crossing previous value start
                kstart = max(prev_end, ci - 3)
                kw = ws[kstart: ci + 1]
                if len(kw) > 1 and n > 0:
                    # shrink the key to trailing non-value words
                    j = len(kw) - 1
                    while j > 0 and not is_value_like(kw[j - 1]["text"]):
                        j -= 1
                    kw = kw[j:] if j > 0 else kw
                nxt = cidx[n + 1] if n + 1 < len(cidx) else len(ws)
                # value ends before next key words
                vend = nxt
                if n + 1 < len(cidx):
                    j = nxt
                    while j - 1 > ci + 1 and not is_value_like(ws[j - 1]["text"]) and nxt - (j - 1) <= 3:
                        j -= 1
                    vend = j
                vw = ws[ci + 1: vend]
                key_part = kw[:-1] + [dict(kw[-1], text=kw[-1]["text"].rstrip(":"))] if kw[-1]["text"].endswith(":") else kw
                ktext = " ".join(w["text"] for w in key_part).strip()
                if not ktext or not re.search(r"[A-Za-z]", ktext) or len(ktext.split()) > 5:
                    prev_end = ci + 1
                    continue
                if vw:
                    if free([w for w in kw + vw if w in seg["words"]]):
                        claim(make_field(kw, vw, 1.0, key_text=ktext))
                else:
                    block = _block_below(lines, li, seg, used, known)
                    if block and free(kw):
                        f = make_field(kw, block, 0.85, key_text=ktext)
                        claim(f)
                prev_end = ci + 1 if vw else ci + 1

    # ---- 3. header row + value row --------------------------------------
    for li, ln in enumerate(lines[:-1]):
        segs = [s for s in ln["segs"] if free(s["words"])]
        if len(segs) < 2 or not all(is_label_like(s["text"], known) for s in segs):
            continue
        tw = sum(1 for s in segs for w in s["text"].lower().split() if w.strip(":") in TABLE_WORDS)
        if tw >= 2:
            continue
        if sum(1 for s in segs if is_known(s["text"], known)) < max(1, len(segs) // 2):
            continue
        nxt = lines[li + 1]
        if nxt["bbox"][1] - (ln["bbox"][1] + ln["bbox"][3]) > 2.2 * ln["h"]:
            continue
        for s in segs:
            cand = [c for c in nxt["segs"] if free(c["words"]) and _xoverlap(s["bbox"], c["bbox"]) > 0.25]
            if cand and is_known(s["text"], known):
                claim(make_field(s["words"], cand[0]["words"], 0.9))

    # ---- 4. two-cell rows -------------------------------------------------
    for ln in lines:
        segs = ln["segs"]
        if len(segs) != 2 or not free(segs[0]["words"] + segs[1]["words"]):
            continue
        a, b = segs
        if (is_known(a["text"], known) and b["text"].strip()) or \
                (is_label_like(a["text"], known) and is_value_like(b["text"]) and not is_label_like(b["text"], known)):
            claim(make_field(a["words"], b["words"], 0.85 if is_known(a["text"], known) else 0.7))

    # ---- 4b. known labels inside wider rows (e.g. totals aligned right of a table row) --
    for ln in lines:
        segs = ln["segs"]
        if len(segs) < 3:
            continue
        for i in range(len(segs) - 1):
            a, b = segs[i], segs[i + 1]
            if is_known(a["text"], known) and norm_label(a["text"]) in _LEX_INDEX \
                    and _LEX_INDEX[norm_label(a["text"])] in {"subtotal", "tax", "total", "discount", "shipping"} \
                    and free(a["words"] + b["words"]) and is_value_like(b["text"]):
                claim(make_field(a["words"], b["words"], 0.75))

    # ---- 5. known label alone, value below -----------------------------------
    for li, ln in enumerate(lines[:-1]):
        for seg in ln["segs"]:
            if not free(seg["words"]) or not is_known(seg["text"], known):
                continue
            block = _block_below(lines, li, seg, used, known, max_lines=1 if _LEX_INDEX.get(norm_label(seg["text"])) not in BLOCK_KEYS else 6)
            if block:
                claim(make_field(seg["words"], block, 0.75))

    # ---- 6. vendor guess ----------------------------------------------------
    if not any(canonical_name(f["key"]["text"]) == "vendor_name" for f in fields):
        top = [l for l in lines if l["cy"] < 0.22 * page_h and free(l["words"]) and re.search(r"[A-Za-z]{3}", " ".join(w["text"] for w in l["words"]))]
        top = [l for l in top if norm_label(" ".join(w["text"] for w in l["words"])) not in ("invoice", "tax invoice")]
        if top:
            best = max(top, key=lambda l: l["h"] * min(len(l["words"]), 4))
            seg = max(split_segments(best), key=lambda s: s["bbox"][3] * len(s["text"]))
            f = make_field([], seg["words"], 0.6, key_text="Vendor")
            f["key"]["bbox"] = None
            f["confidence"] = round(min(f["confidence"], 0.6), 2)
            f["source"] = "auto"
            fields.append(f)

    # reading order + cleanup
    for f in fields:
        f.pop("_wids", None)
    fields.sort(key=lambda f: ((f["key"]["bbox"] or f["value"]["bbox"])[1], (f["key"]["bbox"] or f["value"]["bbox"])[0]))
    return fields


def _xoverlap(a, b) -> float:
    lo = max(a[0], b[0]); hi = min(a[0] + a[2], b[0] + b[2])
    return max(0, hi - lo) / max(1, min(a[2], b[2]))


def _block_below(lines, li, seg, used, known, max_lines=6) -> List[dict]:
    """Collect left-aligned lines under a key (address blocks)."""
    h = lines[li]["h"]
    out: List[dict] = []
    last_bottom = seg["bbox"][1] + seg["bbox"][3]
    kx = seg["bbox"][0]
    col_w = max(seg["bbox"][2], 6 * h)
    for ln in lines[li + 1: li + 1 + max_lines + 2]:
        if len(out) and len({w["bbox"][1] for w in out}) >= 0 and (ln["bbox"][1] - last_bottom) > 1.4 * h:
            break
        if not len(out) and (ln["bbox"][1] - last_bottom) > 2.2 * h:
            break
        cand = [s for s in ln["segs"] if abs(s["bbox"][0] - kx) <= 3 * h and all(id(w) not in used for w in s["words"])]
        if not cand:
            break
        s = cand[0]
        if len(s["words"]) and (":" in s["text"] and re.match(r"^[A-Za-z .#]{2,25}:", s["text"])):
            break
        if is_known(s["text"], known) and out:
            break
        if s["bbox"][0] + s["bbox"][2] > kx + col_w + 8 * h:
            # very wide row = probably table, not an address
            if not out:
                break
        out.extend(s["words"])
        last_bottom = s["bbox"][1] + s["bbox"][3]
        if len({round(w["bbox"][1] / max(1, h)) for w in out}) >= max_lines:
            break
    return out


# ---------------------------------------------------------------- label search (used by templates)
def find_label(words: List[dict], label: str, near: Optional[List[float]] = None, thresh=0.82) -> Optional[List[int]]:
    """Locate a label's words on the page (fuzzy). Returns bbox of best match, nearest to `near`."""
    target = norm_label(label)
    if not target:
        return None
    n = len(target.split())
    best = None
    for ln in group_lines(words):
        ws = ln["words"]
        for size in {max(1, n - 1), n, n + 1}:
            for i in range(0, len(ws) - size + 1):
                win = ws[i: i + size]
                cand = norm_label(" ".join(w["text"] for w in win))
                if not cand:
                    continue
                r = difflib.SequenceMatcher(None, target, cand).ratio()
                if r < thresh:
                    continue
                box = union([w["bbox"] for w in win])
                dist = 0.0
                if near:
                    dist = abs(box[0] - near[0]) + abs(box[1] - near[1])
                score = (-r, dist) if not near else (dist, -r)
                if best is None or score < best[0]:
                    best = (score, box)
    return best[1] if best else None
