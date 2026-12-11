"""HTTP API for the watched-folder inbox and the human review step."""
import csv
import io
import json
from contextlib import asynccontextmanager

from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import events, store, workflow  # noqa: F401  (workflow registers its event handlers)
from .watcher import ConfigError, Watcher

watcher = Watcher()
REVIEW_TO_STATUS = {"approved": "reviewed", "rejected": "rejected", "needs_review": "extracted"}


def err(msg, status=400):
    return JSONResponse({"error": msg}, status_code=status)


@asynccontextmanager
async def lifespan(app):
    watcher.start()
    try:
        yield
    finally:
        watcher.stop()


def _payload():
    return {"status": watcher.status(), "items": watcher.inbox()}


async def overview(request):
    return JSONResponse(_payload())


async def configure(request):
    try:
        body = await request.json()
        watcher.configure(body if isinstance(body, dict) else {})
    except ConfigError as e:
        return err(str(e))
    except ValueError:
        return err("Invalid JSON")
    return JSONResponse(_payload())


async def scan_now(request):
    watcher.wake.set()
    return JSONResponse({"ok": True})


async def retry(request):
    try:
        watcher.retry(request.path_params["job_id"])
    except KeyError:
        return err("Not found", 404)
    except ConfigError as e:
        return err(str(e))
    return JSONResponse(_payload())


async def forget(request):
    watcher.forget(request.path_params["job_id"])
    return JSONResponse(_payload())


async def set_review(request):
    """Approve / reject a document without editing it (editing + Save approves it automatically)."""
    try:
        body = await request.json()
        status = REVIEW_TO_STATUS[body.get("review")]
        doc = store.load_doc(request.path_params["doc_id"])
    except KeyError:
        return err("Not found or unknown review state", 404)
    except ValueError:
        return err("Invalid JSON")
    doc["status"] = status
    review = body.get("review")
    events.emit({"approved": "document.approved", "rejected": "document.rejected",
                 "needs_review": "document.reopened"}[review], doc=doc, by="reviewer")
    store.save_doc(doc)
    return JSONResponse({"ok": True, "status": status})


async def export_batch(request):
    """Everything approved so far, as one CSV / JSON (filter with ?status=approved|rejected|needs_review|all)."""
    from .serialize import export_rows as _export_rows
    want = request.query_params.get("status", "approved")
    docs = []
    for item in watcher.inbox():
        if item.get("review") and (want == "all" or item["review"] == want):
            try:
                docs.append(store.load_doc(item["doc_id"]))
            except KeyError:
                pass
    seen, uniq = set(), []
    for d in docs:                                  # duplicates point at the same doc
        if d["id"] not in seen:
            seen.add(d["id"])
            uniq.append(d)
    if request.query_params.get("format") == "json":
        out = [{"document": d["filename"], "id": d["id"], "fields": {r["name"]: r["value"] for r in _export_rows(d)}}
               for d in uniq]
        return Response(json.dumps(out, indent=2), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="batch.json"'})
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["document", "name", "label", "value", "type", "confidence", "page"])
    w.writeheader()
    for d in uniq:
        for r in _export_rows(d):
            w.writerow({"document": d["filename"], **r})
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="batch.csv"'})


routes = [
    Route("/api/batch", overview),
    Route("/api/batch/config", configure, methods=["PUT"]),
    Route("/api/batch/scan", scan_now, methods=["POST"]),
    Route("/api/batch/export", export_batch),
    Route("/api/batch/jobs/{job_id}/retry", retry, methods=["POST"]),
    Route("/api/batch/jobs/{job_id}", forget, methods=["DELETE"]),
    Route("/api/documents/{doc_id}/review", set_review, methods=["POST"]),
]
