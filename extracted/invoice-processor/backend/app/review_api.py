"""Reviewer productivity: one queue across every source, exceptions first, side-by-side comparison with the last
approved invoice from the same vendor, and bulk approve / reject.

An *exception* is a waiting document that fails a workflow rule (checked live against the current rules), has
fields the OCR was unsure of, or has nothing extracted. Everything else is *clean* and can be bulk-approved.
"""
from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.routing import Route

from . import events, learning, store, workflow
from .insights_api import all_docs, summary
from .serialize import field_map

ACTIONS = {"approve": ("reviewed", "document.approved"), "reject": ("rejected", "document.rejected")}


def err(msg, status=400):
    return JSONResponse({"error": msg}, status_code=status)


def exceptions_of(doc: dict, cfg: dict) -> list:
    """Human-readable reasons this document needs a closer look (empty = clean)."""
    reasons = []
    res = workflow.evaluate(doc, cfg)
    for c in res["checks"]:
        if not c["ok"] and c["id"] != "layout":            # "new layout" alone is not an exception
            reasons.append(c["detail"] if c["id"] != "confidence" else f"{res['low']} unsure field(s)")
    if res["low"] and not any("confidence" in r for r in reasons):
        reasons.append(f"{res['low']} unsure field(s)")
    return reasons


def _queue_items():
    cfg = workflow.load_config()
    items = []
    for d in all_docs():
        if d.get("status") != "extracted":
            continue
        s = summary(d)
        s["exceptions"] = exceptions_of(d, cfg)
        s["exception"] = bool(s["exceptions"])
        items.append(s)
    items.sort(key=lambda s: s.get("created") or "")         # oldest first: work in arrival order
    return items


async def queue(request):
    want = request.query_params.get("filter", "all")
    items = _queue_items()
    counts = {"all": len(items), "exceptions": sum(1 for i in items if i["exception"]), "clean": sum(1 for i in items if not i["exception"])}
    if want == "exceptions":
        items = [i for i in items if i["exception"]]
    elif want == "clean":
        items = [i for i in items if not i["exception"]]
    if request.query_params.get("light"):
        items = [{"id": i["id"], "doc_id": i["id"], "added": i["created"], "exception": i["exception"]} for i in items]
    return JSONResponse({"items": items, "counts": counts})


def _vendor_key(doc):
    t = (doc.get("template") or {}).get("name")
    v = field_map(doc).get("vendor_name")
    return (t or v or "").casefold().strip()


async def compare(request):
    """This document's fields next to the last approved document from the same vendor (learned layout or vendor field)."""
    try:
        doc = store.load_doc(request.path_params["doc_id"])
    except KeyError:
        return err("Not found", 404)
    key = _vendor_key(doc)
    prev = None
    if key:
        for d in all_docs():                                  # newest first
            if d["id"] != doc["id"] and d.get("status") == "reviewed" and _vendor_key(d) == key:
                prev = d
                break
    cur, old = field_map(doc), field_map(prev) if prev else {}
    names = list(dict.fromkeys(list(cur) + list(old)))
    conf = {}
    for f in doc.get("fields", []):
        from .extract import canonical_name
        conf.setdefault(canonical_name(f["key"]["text"]), f.get("confidence"))
    rows = [{"name": n, "current": cur.get(n), "previous": old.get(n), "confidence": conf.get(n),
             "changed": bool(cur.get(n) and old.get(n)) and cur[n].strip().casefold() != old[n].strip().casefold()
                        and n not in ("invoice_number", "invoice_date", "due_date", "total", "subtotal", "tax", "po_number"),
             "missing": n in old and not cur.get(n)} for n in names]
    return JSONResponse({"vendor": key or None, "rows": rows,
                         "previous": {"id": prev["id"], "filename": prev["filename"], "created": prev.get("created")} if prev else None})


async def bulk(request):
    try:
        body = await request.json()
    except ValueError:
        return err("Invalid JSON")
    action = body.get("action")
    if action not in ACTIONS:
        return err("action must be approve or reject")
    ids = [str(i) for i in (body.get("ids") or [])][:500]
    status, event = ACTIONS[action]
    results = []
    for i in ids:
        try:
            doc = store.load_doc(i)
        except KeyError:
            results.append({"id": i, "ok": False, "error": "not found"})
            continue
        if doc.get("status") != "extracted" and not body.get("force"):
            results.append({"id": i, "ok": False, "error": f"already {doc.get('status')}"})
            continue
        doc["status"] = status
        learned = False
        if action == "approve" and body.get("learn"):
            doc["template"] = learning.learn(doc)
            learned = True
        events.emit(event, doc=doc, by="reviewer", learned=learned, bulk=True)
        store.save_doc(doc)
        results.append({"id": i, "ok": True})
    done = sum(1 for r in results if r["ok"])
    return JSONResponse({"done": done, "failed": len(results) - done, "results": results})


routes = [
    Route("/api/review/queue", queue),
    Route("/api/review/bulk", bulk, methods=["POST"]),
    Route("/api/review/{doc_id}/compare", compare),
]
