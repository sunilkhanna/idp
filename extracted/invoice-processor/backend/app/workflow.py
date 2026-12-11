"""Processing workflow: rules that run after a document is read, and actions that run when it is approved.

Pipeline:  Intake (upload / directory / email) -> OCR -> Extract -> Validate -> Review -> Approved -> Export

* **Validate** checks every new document against the rules below (required fields present, confidence,
  learned layout match). The result is stored on the document as `doc["workflow"]`.
* **Auto-approve** (off by default) skips human review when every check passes.
* **Export on approve** writes the approved document to an output folder as JSON and/or CSV,
  whether it was approved by a person or automatically.

Config lives in DATA_DIR/workflow.json, the event log in DATA_DIR/workflow_log.json (last 300 events).
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import threading
from pathlib import Path

from . import events as bus, store

log = logging.getLogger("invoice.workflow")
SOURCES = ("upload", "watch", "email")
SOURCE_LABEL = {"upload": "Manual upload", "watch": "Directory", "email": "Email"}
DEFAULTS = {
    "validate": True,
    "required_fields": ["invoice_number", "invoice_date", "total"],
    "min_confidence": 0.6,           # a field below this counts as "unsure"
    "max_low_fields": 0,             # how many unsure fields are tolerated
    "auto_approve": {
        "enabled": False,
        "sources": ["watch", "email"],
        "require_template": True,    # only documents matched to a learned layout
        "min_template_score": 0.8,
    },
    "export_on_approve": {
        "enabled": False,
        "dir": os.environ.get("EXPORT_DIR", ""),
        "format": "json",            # json | csv | both
    },
}
_lock = threading.RLock()
LOG_MAX = 300


class WorkflowError(ValueError):
    pass


def _path() -> Path:
    return store.DATA_DIR / "workflow.json"


def _log_path() -> Path:
    return store.DATA_DIR / "workflow_log.json"


def _merge(base: dict, over: dict) -> dict:
    out = json.loads(json.dumps(base))
    for k, v in (over or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = {**out[k], **{kk: vv for kk, vv in v.items() if kk in out[k]}}
        elif k in out:
            out[k] = v
    return out


def load_config() -> dict:
    with _lock:
        return _merge(DEFAULTS, store.read_json(_path(), {}))


def save_config(body: dict) -> dict:
    cfg = _merge(load_config(), body if isinstance(body, dict) else {})
    try:
        cfg["validate"] = bool(cfg["validate"])
        req = cfg["required_fields"]
        if isinstance(req, str):
            req = req.split(",")
        cfg["required_fields"] = [str(x).strip().lower().replace(" ", "_") for x in req if str(x).strip()][:30]
        cfg["min_confidence"] = min(1.0, max(0.0, float(cfg["min_confidence"])))
        cfg["max_low_fields"] = max(0, int(cfg["max_low_fields"]))
        aa = cfg["auto_approve"]
        aa["enabled"] = bool(aa["enabled"])
        aa["sources"] = [s for s in aa["sources"] if s in source_labels()]
        aa["require_template"] = bool(aa["require_template"])
        aa["min_template_score"] = min(1.0, max(0.0, float(aa["min_template_score"])))
        ex = cfg["export_on_approve"]
        ex["enabled"] = bool(ex["enabled"])
        ex["dir"] = str(ex["dir"] or "").strip()
        if ex["format"] not in ("json", "csv", "both"):
            raise WorkflowError("Export format must be json, csv or both.")
    except (TypeError, ValueError) as e:
        raise WorkflowError(str(e) if isinstance(e, WorkflowError) else "Invalid workflow settings.")
    if ex["enabled"]:
        if not ex["dir"]:
            raise WorkflowError("Choose an output folder for export on approve.")
        p = Path(ex["dir"]).expanduser()
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise WorkflowError(f"Cannot create the output folder: {e}")
        if not os.access(p, os.W_OK):
            raise WorkflowError("The output folder is not writable by the backend.")
    with _lock:
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.write_json(_path(), cfg)
    record("config", "Workflow settings changed")
    return cfg


# ---- event log -------------------------------------------------------------------
def record(kind: str, message: str, doc: dict | None = None):
    ev = {"at": store.now(), "kind": kind, "message": message}
    if doc:
        ev.update(doc_id=doc.get("id"), filename=doc.get("filename"), source=source_of(doc))
    with _lock:
        events = store.read_json(_log_path(), [])
        events.append(ev)
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.write_json(_log_path(), events[-LOG_MAX:])


def events(limit: int = 50) -> list:
    with _lock:
        return list(reversed(store.read_json(_log_path(), [])))[:limit]


# ---- rules -------------------------------------------------------------------
def source_labels() -> dict:
    """Every intake channel: the built-in three plus each connector that can receive files."""
    out = dict(SOURCE_LABEL)
    try:
        from .integrations import REGISTRY
        out.update({iid: cls.label for iid, cls in REGISTRY.items() if "intake" in cls.capabilities})
    except Exception:  # noqa: BLE001
        pass
    return out


def source_of(doc: dict) -> str:
    t = (doc.get("source") or {}).get("type")
    return t or "upload"


def evaluate(doc: dict, cfg: dict | None = None) -> dict:
    """Run the validation rules. Returns {"passed", "checks": [{id, label, ok, detail}], "missing", "low"}."""
    from .extract import canonical_name
    cfg = cfg or load_config()
    fields = doc.get("fields", [])
    names = {canonical_name(f["key"]["text"]) for f in fields
             if f.get("key", {}).get("text") and (f.get("value", {}).get("text") or "").strip()}
    missing = [r for r in cfg["required_fields"] if r not in names]
    low = sum(1 for f in fields if (f.get("confidence") or 0) < cfg["min_confidence"])
    checks = [
        {"id": "extracted", "label": "Fields were found", "ok": bool(fields) or bool(doc.get("tables")),
         "detail": f"{len(fields)} field(s), {len(doc.get('tables', []))} table(s)"},
        {"id": "required", "label": "Required fields present", "ok": not missing,
         "detail": "all present" if not missing else "missing: " + ", ".join(missing)},
        {"id": "confidence", "label": f"Unsure fields ≤ {cfg['max_low_fields']}", "ok": low <= cfg["max_low_fields"],
         "detail": f"{low} field(s) below {round(cfg['min_confidence'] * 100)}% confidence"},
    ]
    aa = cfg["auto_approve"]
    if aa["require_template"]:
        t = doc.get("template") or {}
        score = float(t.get("score") or 0)
        checks.append({"id": "layout", "label": "Matches a learned layout", "ok": bool(t) and score >= aa["min_template_score"],
                       "detail": f"{t.get('name')} ({round(score * 100)}%)" if t else "new layout"})
    return {"passed": all(c["ok"] for c in checks), "checks": checks, "missing": missing, "low": low,
            "at": store.now()}


def after_processing(doc: dict, source: str) -> dict:
    """Called once a new document has been read. Mutates and returns `doc` (the caller saves it)."""
    cfg = load_config()
    doc.setdefault("source", {"type": source})
    if not cfg["validate"]:
        record("processed", f"Read from {source_labels().get(source, source)}", doc)
        return doc
    result = evaluate(doc, cfg)
    doc["workflow"] = result
    aa = cfg["auto_approve"]
    if aa["enabled"] and source in aa["sources"] and result["passed"]:
        doc["status"] = "reviewed"
        doc["workflow"]["auto_approved"] = True
        record("auto_approved", "Passed every check, approved without review", doc)
        bus.emit("document.approved", doc=doc, by="workflow")
    else:
        failed = [c["detail"] for c in result["checks"] if not c["ok"]]
        record("needs_review", ("Sent to review: " + "; ".join(failed)) if failed else "Passed every check, sent to review", doc)
    return doc


def on_approved(doc: dict, cfg: dict | None = None):
    """Export an approved document if export-on-approve is on. Never raises (logs the failure instead)."""
    cfg = cfg or load_config()
    ex = cfg["export_on_approve"]
    if not ex["enabled"] or not ex["dir"]:
        return None
    try:
        files = export_files(doc, Path(ex["dir"]).expanduser(), ex["format"])
        doc.setdefault("workflow", {})["exported"] = {"at": store.now(), "files": files}
        record("exported", "Exported to " + ", ".join(Path(f).name for f in files), doc)
        return files
    except Exception as e:  # noqa: BLE001 - an export problem must not block approval
        log.exception("export failed")
        record("export_failed", f"Export failed: {e}", doc)
        return None


def export_files(doc: dict, folder: Path, fmt: str) -> list:
    from .serialize import export_rows as _export_rows
    folder.mkdir(parents=True, exist_ok=True)
    stem = "".join(c if c.isalnum() or c in "-_." else "_" for c in Path(doc["filename"]).stem)[:80] or "document"
    stem = f"{stem}-{doc['id']}"
    rows = _export_rows(doc)
    out = []
    if fmt in ("json", "both"):
        p = folder / f"{stem}.json"
        p.write_text(json.dumps(document_payload(doc, rows), indent=2))
        out.append(str(p))
    if fmt in ("csv", "both"):
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["name", "label", "value", "type", "confidence", "page"])
        w.writeheader(); w.writerows(rows)
        p = folder / f"{stem}.csv"
        p.write_text(buf.getvalue())
        out.append(str(p))
    return out


def document_payload(doc: dict, rows: list | None = None) -> dict:
    from .serialize import export_rows as _export_rows
    from . import tables
    rows = rows if rows is not None else _export_rows(doc)
    return {"id": doc["id"], "document": doc["filename"], "created": doc.get("created"),
            "status": doc.get("status"), "source": source_of(doc),
            "layout": (doc.get("template") or {}).get("name"),
            "fields": {r["name"]: r["value"] for r in rows},
            "tables": [{"columns": tables.column_names(t), "rows": tables.table_rows_as_dicts(t)}
                       for t in doc.get("tables", [])]}


def stages(docs: list, batch_status: dict, email_status: dict) -> list:
    """Live count of documents at each pipeline stage."""
    reading = (batch_status.get("queued") or 0) + (email_status.get("queued") or 0)
    by = {"extracted": 0, "reviewed": 0, "rejected": 0}
    auto = exported = invalid = 0
    for d in docs:
        by[d.get("status")] = by.get(d.get("status"), 0) + 1
        wf = d.get("workflow") or {}
        auto += 1 if wf.get("auto_approved") else 0
        exported += 1 if wf.get("exported") else 0
        invalid += 1 if d.get("status") == "extracted" and wf and not wf.get("passed", True) else 0
    return [
        {"id": "intake", "label": "Intake", "count": len(docs) + reading, "detail": "upload · directory · email"},
        {"id": "ocr", "label": "OCR & extract", "count": reading, "detail": "being read now"},
        {"id": "validate", "label": "Validate", "count": invalid, "detail": "failed a rule"},
        {"id": "review", "label": "Human review", "count": by.get("extracted", 0), "detail": "waiting"},
        {"id": "approved", "label": "Approved", "count": by.get("reviewed", 0), "detail": f"{auto} automatically"},
        {"id": "export", "label": "Export", "count": exported, "detail": "written to folder"},
    ]


# ---- event subscriptions: the workflow reacts to what other modules announce ----------------------
@bus.on("document.processed")
def _on_processed(doc, source, **_):
    after_processing(doc, source)


@bus.on("document.approved")
def _on_approved(doc, by="reviewer", learned=False, bulk=False, **_):
    if by != "workflow":
        record("approved", "Approved by a reviewer" + (" in bulk" if bulk else "") + (" (layout learned)" if learned else ""), doc)
    on_approved(doc)


@bus.on("document.rejected")
def _on_rejected(doc, bulk=False, **_):
    record("rejected", "Rejected by a reviewer" + (" in bulk" if bulk else ""), doc)


@bus.on("document.reopened")
def _on_reopened(doc, **_):
    record("needs_review", "Sent back to review", doc)
