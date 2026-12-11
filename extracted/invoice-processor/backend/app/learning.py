"""Document learning.

When a user reviews/corrects a document and clicks "Save & learn", we store a *template* for that
document layout (vendor): where each value sits relative to its label, plus which auto-detections
the user rejected. Later uploads that look like the same vendor are matched against the template
and the fields are re-placed from what was learned. We also keep a global set of confirmed labels
that makes the detector more eager to treat those labels as keys.
"""
import re
from typing import List, Optional

from . import store
from . import tables as tables_mod
from .extract import find_label, norm_label, union, words_in_box, text_of, infer_type, canonical_name

MATCH_THRESHOLD = 0.5
STOP = {"invoice", "date", "number", "bill", "tax", "page", "total", "from", "the", "and", "due", "amount", "for"}


# ---- fingerprints -----------------------------------------------------------
def header_tokens(words: List[dict], page_h: int) -> List[str]:
    toks = set()
    for w in words:
        if w["bbox"][1] + w["bbox"][3] / 2 < 0.22 * page_h:
            for t in re.findall(r"[a-z]{3,}", w["text"].lower()):
                if t not in STOP:
                    toks.add(t)
    return sorted(toks)


def page_tokens(words: List[dict]) -> List[str]:
    """All alphabetic tokens on the page (numbers ignored): a layout fingerprint that does not
    depend on the header having readable text."""
    return sorted({t for w in words for t in re.findall(r"[a-z]{3,}", w["text"].lower())})


def label_set(fields: List[dict]) -> List[str]:
    return sorted({norm_label(f["key"]["text"]) for f in fields if f["key"]["text"]})


def jaccard(a, b) -> float:
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a and b else 0.0


def match_template(htoks: List[str], labels: List[str], ptoks: Optional[List[str]] = None) -> Optional[dict]:
    best, best_s = None, 0.0
    for t in store.load_templates():
        lab = jaccard(labels, t.get("auto_labels") or t["labels"])   # like-for-like: auto labels vs auto labels
        s = 0.65 * jaccard(htoks, _tokens(t)) + 0.35 * lab
        if ptoks and t.get("page_counts"):
            # whole-page text: works even when the header is a logo / unreadable
            s = max(s, 0.8 * jaccard(ptoks, _ptokens(t)) + 0.2 * lab)
        if s > best_s:
            best, best_s = t, s
    if best and best_s >= MATCH_THRESHOLD:
        return {"id": best["id"], "name": best["name"], "score": round(best_s, 2)}
    return None


def _ptokens(t: dict) -> List[str]:
    half = t["samples"] / 2.0
    return [k for k, c in t["page_counts"].items() if c >= half]


def _tokens(t: dict) -> List[str]:
    half = t["samples"] / 2.0
    return [k for k, c in t["header_counts"].items() if c >= half]


# ---- apply -------------------------------------------------------------------
def apply_template(tid: str, page: dict, auto_fields: List[dict]) -> List[dict]:
    """Re-place fields on page 0 using a learned template. Returns merged field list."""
    t = next((x for x in store.load_templates() if x["id"] == tid), None)
    if not t:
        return auto_fields
    W, H, words = page["width"], page["height"], page["words"]
    placed: List[dict] = []
    for tf in t["fields"]:
        key_box = None
        if tf["key"]["text"] and tf["key"].get("rel"):
            near = [tf["key"]["abs"][0] * W, tf["key"]["abs"][1] * H]
            key_box = find_label(words, tf["key"]["text"], near=near)
        confidence = 0.9
        if key_box:
            r = tf["value"]["rel"]
            vbox = [key_box[0] + r[0] * W, key_box[1] + r[1] * W, r[2] * W, r[3] * W]
        else:
            a = tf["value"]["abs"]
            vbox = [a[0] * W, a[1] * H, a[2] * W, a[3] * H]
            confidence = 0.55
        inside = words_in_box(words, vbox, margin=4)
        if not inside:
            continue
        vb = union([w["bbox"] for w in inside])
        vtext = text_of(inside)
        kb = key_box
        if not kb and tf["key"].get("abs"):
            a = tf["key"]["abs"]
            kb_words = words_in_box(words, [a[0] * W, a[1] * H, a[2] * W, a[3] * H], margin=4)
            kb = union([w["bbox"] for w in kb_words]) if kb_words else None
        placed.append({
            "id": tf["id"], "key": {"text": tf["key"]["text"], "bbox": kb},
            "value": {"text": vtext, "bbox": vb}, "type": infer_type(vtext),
            "confidence": confidence, "source": "template",
        })
    negatives = set(t.get("negatives", []))
    taken = [f["value"]["bbox"] for f in placed]
    tkeys = {norm_label(f["key"]["text"]) for f in placed}
    kept = []
    for f in auto_fields:
        nk = norm_label(f["key"]["text"])
        if nk in negatives or nk in tkeys:
            continue
        if any(_overlap(f["value"]["bbox"], b) > 0.4 for b in taken):
            continue
        kept.append(f)
    out = placed + kept
    out.sort(key=lambda f: ((f["key"]["bbox"] or f["value"]["bbox"])[1], (f["key"]["bbox"] or f["value"]["bbox"])[0]))
    return out


def _overlap(a, b) -> float:
    x = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    y = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return (x * y) / max(1, min(a[2] * a[3], b[2] * b[3]))


# ---- learn -------------------------------------------------------------------
def learn(doc: dict) -> dict:
    """Update (or create) the template for this document and the global label memory."""
    page = doc["pages"][0]
    W, H = page["width"], page["height"]
    # templates are geometry on page 1 only (other pages have their own size)
    fields = [f for f in doc["fields"] if f.get("page", 0) == 0 and f["value"]["bbox"] and f["value"]["text"].strip()]
    seen, uniq = set(), []
    for f in fields:                      # drop exact duplicates (same label, same place)
        sig = (norm_label(f["key"]["text"]), tuple(round(v / 6) for v in f["value"]["bbox"]))
        if sig not in seen:
            seen.add(sig); uniq.append(f)
    fields = uniq
    final_labels = {norm_label(f["key"]["text"]) for f in fields}
    auto_labels = set(doc.get("auto_labels", []))
    rejected = auto_labels - final_labels

    tpls = store.load_templates()
    tid = (doc.get("template") or {}).get("id")
    t = next((x for x in tpls if x["id"] == tid), None)
    htoks = doc.get("header_tokens", [])
    if t is None:
        first = doc["fields"][0] if doc["fields"] else None
        vendor = next((f["value"]["text"] for f in doc["fields"] if canonical_name(f["key"]["text"]) == "vendor_name"), None)
        t = {"id": store.new_id(), "name": vendor or doc["filename"], "samples": 0,
             "header_counts": {}, "labels": [], "fields": [], "negatives": [], "created": store.now()}
        tpls.append(t)
    t["samples"] += 1
    for tok in htoks:
        t["header_counts"][tok] = t["header_counts"].get(tok, 0) + 1
    pc = t.setdefault("page_counts", {})
    for tok in doc.get("page_tokens", []):
        pc[tok] = pc.get(tok, 0) + 1
    t["auto_labels"] = sorted(auto_labels)
    t["labels"] = sorted(final_labels)
    t["negatives"] = sorted((set(t.get("negatives", [])) | rejected) - final_labels)
    t["updated"] = store.now()
    t["tables_learned"] = True            # the user's final tables are the truth for this layout (even if none)
    t["tables"] = [tables_mod.learnable(x, W, H) for x in doc.get("tables", []) if x.get("page", 0) == 0]
    t["fields"] = []
    for f in fields:
        kb, vb = f["key"]["bbox"], f["value"]["bbox"]
        tf = {"id": f["id"], "key": {"text": f["key"]["text"]}, "value": {
            "abs": [vb[0] / W, vb[1] / H, vb[2] / W, vb[3] / H]}}
        if kb:
            tf["key"]["abs"] = [kb[0] / W, kb[1] / H, kb[2] / W, kb[3] / H]
            tf["key"]["rel"] = True
            tf["value"]["rel"] = [(vb[0] - kb[0]) / W, (vb[1] - kb[1]) / W, vb[2] / W, vb[3] / W]
        t["fields"].append(tf)
    store.save_templates(tpls)

    learned = store.load_learned()
    for lab in final_labels:
        if lab:
            learned["labels"][lab] = learned["labels"].get(lab, 0) + 1
    store.save_learned(learned)
    return {"id": t["id"], "name": t["name"], "score": 1.0, "samples": t["samples"]}
