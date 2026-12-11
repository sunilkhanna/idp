"""Dashboard, workflow and generate (bulk export) endpoints."""
import csv
import io
import json
from datetime import date, datetime, timedelta, timezone

from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import batch_api, email_api, store, workflow
from .integrations import store as istore

STATUS_OF = {"approved": "reviewed", "needs_review": "extracted", "rejected": "rejected"}
REVIEW_OF = {v: k for k, v in STATUS_OF.items()}
FORMATS = {"summary_csv", "fields_csv", "lines_csv", "json"}


def err(msg, status=400):
    return JSONResponse({"error": msg}, status_code=status)


def all_docs() -> list:
    out = []
    with store.lock:
        for d in store.DOCS_DIR.iterdir() if store.DOCS_DIR.exists() else []:
            doc = store.read_json(d / "doc.json", None)
            if doc:
                out.append(doc)
    return sorted(out, key=lambda d: d.get("created", ""), reverse=True)


def _day(iso: str):
    try:
        return datetime.fromisoformat(iso).astimezone(timezone.utc).date()
    except (TypeError, ValueError):
        return None


def summary(doc: dict) -> dict:
    fields = doc.get("fields", [])
    confs = [f.get("confidence") or 0 for f in fields]
    wf = doc.get("workflow") or {}
    return {"id": doc["id"], "filename": doc["filename"], "created": doc.get("created"),
            "status": doc.get("status"), "review": REVIEW_OF.get(doc.get("status"), "needs_review"),
            "source": workflow.source_of(doc), "source_info": doc.get("source"),
            "fields": len(fields), "tables": len(doc.get("tables", [])), "pages": len(doc.get("pages", [])),
            "low": sum(1 for c in confs if c < 0.6),
            "confidence": round(sum(confs) / len(confs), 3) if confs else None,
            "template": doc.get("template"), "engine": (doc.get("engine") or {}).get("label"),
            "sent": {k: {"ok": v.get("ok"), "ref": v.get("ref"), "url": v.get("url")} for k, v in istore.for_doc(doc["id"]).items()},
            "workflow": {"passed": wf.get("passed"), "auto_approved": bool(wf.get("auto_approved")),
                         "exported": bool(wf.get("exported")),
                         "failed": [c["label"] for c in wf.get("checks", []) if not c["ok"]]}}


# ---- dashboard ------------------------------------------------------------------
async def dashboard(request):
    docs = all_docs()
    sums = [summary(d) for d in docs]
    bstat, estat = batch_api.watcher.status(), email_api.watcher.status()
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=i) for i in range(13, -1, -1)]
    daily = {d: {"date": d.isoformat(), "received": 0, "approved": 0} for d in days}
    for s in sums:
        dd = _day(s["created"])
        if dd in daily:
            daily[dd]["received"] += 1
            if s["status"] == "reviewed":
                daily[dd]["approved"] += 1
    confs = [s["confidence"] for s in sums if s["confidence"] is not None]
    failed = (bstat.get("counts", {}).get("failed", 0) + estat.get("counts", {}).get("failed", 0))
    totals = {
        "documents": len(sums),
        "needs_review": sum(1 for s in sums if s["review"] == "needs_review"),
        "approved": sum(1 for s in sums if s["review"] == "approved"),
        "rejected": sum(1 for s in sums if s["review"] == "rejected"),
        "auto_approved": sum(1 for s in sums if s["workflow"]["auto_approved"]),
        "exported": sum(1 for s in sums if s["workflow"]["exported"]),
        "failed": failed, "reading": (bstat.get("queued") or 0) + (estat.get("queued") or 0),
        "pages": sum(s["pages"] for s in sums), "low_fields": sum(s["low"] for s in sums),
        "avg_confidence": round(sum(confs) / len(confs), 3) if confs else None,
        "templates": len(store.load_templates()),
    }
    labels = workflow.source_labels()
    by_source = {k: sum(1 for s in sums if s["source"] == k) for k in labels}
    by_source = {k: v for k, v in by_source.items() if v or k in workflow.SOURCES}
    tpls = sorted(store.load_templates(), key=lambda t: t.get("samples", 0), reverse=True)[:5]
    return JSONResponse({
        "totals": totals, "by_source": by_source, "source_labels": labels, "daily": list(daily.values()),
        "monitors": {
            "directory": {k: bstat.get(k) for k in ("running", "last_scan", "error", "queued", "counts")}
                         | {"path": bstat["config"].get("path"), "enabled": bstat["config"].get("enabled")},
            "email": [{k: a.get(k) for k in ("id", "label", "provider", "connected", "enabled", "lastChecked",
                                              "lastError", "connectedEmail", "folderName", "interval")}
                      for a in estat.get("accounts", [])],
        },
        "recent": sums[:8], "events": workflow.events(12),
        "layouts": [{"name": t["name"], "samples": t.get("samples", 0)} for t in tpls],
        "workflow": workflow.load_config(),
    })


# ---- workflow -----------------------------------------------------------------
async def get_workflow(request):
    docs = all_docs()
    return JSONResponse({"config": workflow.load_config(), "sources": workflow.source_labels(),
                         "stages": workflow.stages(docs, batch_api.watcher.status(), email_api.watcher.status()),
                         "events": workflow.events(60)})


async def put_workflow(request):
    try:
        body = await request.json()
        workflow.save_config(body)
    except workflow.WorkflowError as e:
        return err(str(e))
    except ValueError:
        return err("Invalid JSON")
    return await get_workflow(request)


async def evaluate_doc(request):
    try:
        doc = store.load_doc(request.path_params["doc_id"])
    except KeyError:
        return err("Not found", 404)
    return JSONResponse(workflow.evaluate(doc))


async def revalidate(request):
    """Re-run the validation rules on every document still waiting for review (after the rules change)."""
    n = 0
    for doc in all_docs():
        if doc.get("status") == "extracted":
            doc["workflow"] = {**(doc.get("workflow") or {}), **workflow.evaluate(doc)}
            store.save_doc(doc)
            n += 1
    workflow.record("revalidated", f"Rules re-checked on {n} waiting document(s)")
    return JSONResponse({"ok": True, "checked": n})


# ---- generate -------------------------------------------------------------------
def _parse_date(s):
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        raise ValueError(f"Bad date {s!r} (use YYYY-MM-DD)")


def select_docs(q) -> list:
    status, source = q.get("status", "approved"), q.get("source", "all")
    d0, d1 = _parse_date(q.get("from")), _parse_date(q.get("to"))
    term = (q.get("q") or "").strip().lower()
    out = []
    for d in all_docs():
        if status != "all" and d.get("status") != STATUS_OF.get(status):
            continue
        if source != "all" and workflow.source_of(d) != source:
            continue
        day = _day(d.get("created"))
        if (d0 and (not day or day < d0)) or (d1 and (not day or day > d1)):
            continue
        if term and term not in d["filename"].lower() and term not in ((d.get("template") or {}).get("name") or "").lower():
            continue
        out.append(d)
    return out


def build(fmt: str, docs: list):
    """-> (columns, rows) for the CSV formats, or the JSON payload."""
    from .serialize import export_rows as _export_rows
    from . import tables
    if fmt == "json":
        return None, [workflow.document_payload(d) for d in docs]
    meta = ["document", "id", "created", "status", "source", "layout"]
    base = lambda d: {"document": d["filename"], "id": d["id"], "created": d.get("created"),  # noqa: E731
                      "status": REVIEW_OF.get(d.get("status"), d.get("status")), "source": workflow.source_of(d),
                      "layout": (d.get("template") or {}).get("name") or ""}
    if fmt == "fields_csv":
        cols = ["document", "id", "name", "label", "value", "type", "confidence", "page"]
        return cols, [{"document": d["filename"], "id": d["id"], **r} for d in docs for r in _export_rows(d)]
    if fmt == "lines_csv":
        cols, rows = meta + ["table", "row"], []
        for d in docs:
            for ti, t in enumerate(d.get("tables", []), 1):
                for ri, r in enumerate(tables.table_rows_as_dicts(t), 1):
                    for k in r:
                        if k not in cols:
                            cols.append(k)
                    rows.append({**base(d), "table": ti, "row": ri, **r})
        return cols, rows
    # summary_csv: one row per document, one column per field name
    req = workflow.load_config()["required_fields"]
    cols, rows = meta + list(req), []
    for d in docs:
        row = base(d)
        for r in _export_rows(d):
            if r["name"] not in cols:
                cols.append(r["name"])
            row.setdefault(r["name"], r["value"])
        rows.append(row)
    return cols, rows


async def generate(request):
    q = request.query_params
    fmt = q.get("format", "summary_csv")
    if fmt not in FORMATS:
        return err("Unknown format")
    try:
        docs = select_docs(q)
    except ValueError as e:
        return err(str(e))
    cols, rows = build(fmt, docs)
    if q.get("preview"):
        return JSONResponse({"documents": len(docs), "rows": len(rows), "columns": cols or [],
                             "sample": rows[:6], "format": fmt})
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    workflow.record("generated", f"Generated {fmt.replace('_', ' ')} for {len(docs)} document(s)")
    if fmt == "json":
        return Response(json.dumps(rows, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="invoices-{stamp}.json"'})
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader(); w.writerows(rows)
    name = {"summary_csv": "summary", "fields_csv": "fields", "lines_csv": "line-items"}[fmt]
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="invoices-{name}-{stamp}.csv"'})


async def documents(request):
    """Document list with source / review / confidence, for the Documents screen."""
    return JSONResponse([summary(d) for d in all_docs()])


routes = [
    Route("/api/dashboard", dashboard),
    Route("/api/workflow", get_workflow, methods=["GET"]),
    Route("/api/workflow", put_workflow, methods=["PUT"]),
    Route("/api/workflow/revalidate", revalidate, methods=["POST"]),
    Route("/api/workflow/evaluate/{doc_id}", evaluate_doc),
    Route("/api/generate", generate),
    Route("/api/documents-summary", documents),
]
