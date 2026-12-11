"""Turn an extracted document into one normalized invoice that every accounting connector can use.

    {"vendor", "number", "date", "due_date", "po_number", "currency", "subtotal", "tax", "shipping",
     "discount", "total", "lines": [{"description", "quantity", "rate", "amount"}], "warnings": [...]}

Dates come out as YYYY-MM-DD (or None), amounts as floats (or None). A connector maps this to its own API,
so the parsing of OCR text happens once, here.
"""
from __future__ import annotations

import re
from datetime import date, datetime

from .. import serialize

_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_CURRENCY = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY", "A$": "AUD", "C$": "CAD",
             "rs": "INR", "inr": "INR", "usd": "USD", "eur": "EUR", "gbp": "GBP", "aud": "AUD", "cad": "CAD", "sar": "SAR", "aed": "AED"}


def parse_amount(text):
    """'$4,815.72' -> 4815.72 ; '1.234,50 €' -> 1234.5 ; '₹ 1,23,456' -> 123456 ; '(12.00)' -> -12.0"""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip()
    neg = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = re.sub(r"[^\d,.\s]", "", s).strip().replace(" ", "")
    if not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        dec = "." if s.rfind(".") > s.rfind(",") else ","
    elif "," in s:
        dec = "," if re.search(r",\d{1,2}$", s) and not re.search(r",\d{3}", s) else None
    elif s.count(".") > 1:
        dec = None
    else:
        dec = "."
    if dec == ",":
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "") if dec == "." else s.replace(",", "").replace(".", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def parse_date(text, day_first=True):
    """Common invoice formats -> 'YYYY-MM-DD'. OCR's O-for-0 is forgiven. Returns None if unsure."""
    if not text:
        return None
    s = re.sub(r"(?<=\d)o|o(?=\d)", "0", str(text).strip().lower())      # OCR: 'O3 Dec 2O26'
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s).replace(",", " ")
    m = re.search(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b", s)
    if m:
        y, mo, d = map(int, m.groups())
        return _ok(y, mo, d)
    m = re.search(r"\b(\d{1,2})[-/. ]([a-z]{3,9})[-/. ](\d{2,4})\b", s)
    if m and m.group(2)[:3] in _MONTHS:
        return _ok(_year(m.group(3)), _MONTHS[m.group(2)[:3]], int(m.group(1)))
    m = re.search(r"\b([a-z]{3,9})[ .](\d{1,2})[ ]+(\d{4})\b", s)
    if m and m.group(1)[:3] in _MONTHS:
        return _ok(int(m.group(3)), _MONTHS[m.group(1)[:3]], int(m.group(2)))
    m = re.search(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\b", s)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), _year(m.group(3))
        d, mo = (a, b) if (day_first and a <= 31) or b > 12 else (b, a)
        if mo > 12:
            d, mo = mo, d
        return _ok(y, mo, d)
    return None


def _year(s):
    y = int(s)
    return y + 2000 if y < 100 else y


def _ok(y, m, d):
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def parse_currency(*texts):
    for t in texts:
        if not t:
            continue
        low = str(t).lower()
        for sym, code in _CURRENCY.items():
            if sym in (low if sym.isalpha() else str(t)):
                return code
    return None


_DESC = ("description", "item", "items", "particulars", "product", "service", "details", "name")
_QTY = ("qty", "quantity", "units", "hours", "hrs", "no")
_RATE = ("rate", "unit price", "price", "unit cost", "cost", "unit")
_AMT = ("amount", "total", "line total", "value", "net")


def _col(cols, words):
    low = [c.lower().strip() for c in cols]
    for w in words:
        for i, c in enumerate(low):
            if c == w:
                return cols[i]
    for w in words:
        for i, c in enumerate(low):
            if w in c:
                return cols[i]
    return None


def line_items(doc):
    """Rows of the first table that looks like line items."""
    for t in serialize.table_dicts(doc):
        cols = t["columns"]
        d, q, r, a = _col(cols, _DESC), _col(cols, _QTY), _col(cols, _RATE), _col(cols, _AMT)
        if r == a:
            r = None
        if not (d and (a or r)):
            continue
        out = []
        for row in t["rows"]:
            desc = (row.get(d) or "").strip()
            qty = parse_amount(row.get(q)) if q else None
            rate = parse_amount(row.get(r)) if r else None
            amt = parse_amount(row.get(a)) if a else None
            if not desc and amt is None and rate is None:
                continue
            if desc.lower().startswith(("subtotal", "total", "tax", "vat", "gst")):
                continue
            qty = qty if qty not in (None, 0) else 1.0
            if rate is None and amt is not None:
                rate = round(amt / qty, 4)
            if amt is None and rate is not None:
                amt = round(rate * qty, 2)
            out.append({"description": desc or "Item", "quantity": qty, "rate": rate or 0.0, "amount": amt or 0.0})
        if out:
            return out
    return []


def invoice_from_doc(doc: dict, day_first=True) -> dict:
    f = serialize.field_map(doc)
    vendor = f.get("vendor_name") or (doc.get("template") or {}).get("name")
    inv = {
        "vendor": (vendor or "").strip() or None,
        "number": (f.get("invoice_number") or "").strip() or None,
        "date": parse_date(f.get("invoice_date"), day_first),
        "due_date": parse_date(f.get("due_date"), day_first),
        "po_number": f.get("po_number"),
        "currency": (f.get("currency") or "").upper()[:3] or parse_currency(f.get("total"), f.get("subtotal")),
        "subtotal": parse_amount(f.get("subtotal")),
        "tax": parse_amount(f.get("tax")),
        "shipping": parse_amount(f.get("shipping")),
        "discount": parse_amount(f.get("discount")),
        "total": parse_amount(f.get("total")),
        "terms": f.get("payment_terms"),
        "lines": line_items(doc),
        "filename": doc.get("filename"),
        "warnings": [],
    }
    if not inv["vendor"]:
        inv["warnings"].append("No vendor name found (add a 'Vendor' field, or teach the layout).")
    if inv["number"] and (not re.search(r"\d", inv["number"]) or inv["number"].endswith(":")):
        inv["warnings"].append(f"'{inv['number']}' does not look like an invoice number (no digits); fix the field.")
        inv["number"] = None
    elif not inv["number"]:
        inv["warnings"].append("No invoice number found.")
    if f.get("invoice_date") and not inv["date"]:
        inv["warnings"].append(f"Could not read the invoice date '{f.get('invoice_date')}'.")
    if inv["total"] is None:
        inv["warnings"].append("No total found.")
    return inv


def today():
    return datetime.now().date().isoformat()
