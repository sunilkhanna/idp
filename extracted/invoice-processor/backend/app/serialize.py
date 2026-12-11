"""How a document is turned into plain rows / dicts for exports and integrations. No web or OCR imports,
so any module can use it without pulling in the app."""
from __future__ import annotations

from . import tables
from .extract import canonical_name


def export_rows(doc: dict) -> list:
    """One row per field: canonical name (deduplicated), label, value, type, confidence, page."""
    seen, rows = {}, []
    for f in doc.get("fields", []):
        name = canonical_name(f["key"]["text"]) if f["key"]["text"] else "field"
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1:
            name = f"{name}_{seen[name]}"
        rows.append({"name": name, "label": f["key"]["text"], "value": f["value"]["text"],
                     "type": f.get("type", "text"), "confidence": f.get("confidence"), "page": f.get("page", 0)})
    return rows


def field_map(doc: dict) -> dict:
    """{canonical_name: value}, first occurrence of each name wins; empty values are skipped."""
    out = {}
    for f in doc.get("fields", []):
        k, v = f["key"]["text"], (f["value"]["text"] or "").strip()
        if k and v:
            out.setdefault(canonical_name(k), v)
    return out


def table_dicts(doc: dict) -> list:
    """Every table as {columns, rows: [ {column: text} ]}."""
    return [{"id": t.get("id"), "page": t.get("page", 0), "columns": tables.column_names(t),
             "rows": tables.table_rows_as_dicts(t)} for t in doc.get("tables", [])]
