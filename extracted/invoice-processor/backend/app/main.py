"""Invoice Processor API (Starlette). Run: uvicorn app.main:app --port 8000"""
import contextlib
import csv
import logging
import io
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from PIL import Image
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import cv2

from . import batch_api, email_api, events, forms_api, insights_api, integrations_api, review_api, learning, ocr, ocr_engines, recover, serialize, store, tables, workflow
from .extract import canonical_name, extract_fields, norm_label

MAX_UPLOAD = 15 * 1024 * 1024
ALLOWED = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}
FRONTEND_DIST = Path(os.environ.get("FRONTEND_DIST") or Path(__file__).resolve().parents[2] / "frontend" / "dist")


log = logging.getLogger("invoice")


def _explain(e: Exception) -> str:
    """Turn common setup problems into an actionable message."""
    name = type(e).__name__
    if isinstance(e, (ocr_engines.EngineUnavailable, ocr_engines.EngineError, ocr.PageLimitExceeded)):
        return str(e)
    if name == "TesseractNotFoundError" or "tesseract is not installed" in str(e).lower():
        return ("Tesseract OCR was not found. Install it and add it to PATH, or set the TESSERACT_CMD "
                "environment variable to the full path of tesseract.exe.")
    if "traineddata" in str(e) or "TESSDATA_PREFIX" in str(e) or "load any languages" in str(e):
        return ("Tesseract can't find its language data (eng.traineddata). Set the TESSDATA_PREFIX environment "
                "variable to the 'tessdata' folder, e.g. C:\\Users\\<you>\\AppData\\Local\\Programs\\Tesseract-OCR\\tessdata, "
                "and check that eng.traineddata exists in it (re-run the installer and tick 'English' if not).")
    if name in ("PDFInfoNotInstalledError", "PDFPageCountError") or "poppler" in str(e).lower():
        return "Poppler was not found (needed for PDFs). Install it and add its bin folder to PATH, or set POPPLER_PATH."
    if name in ("UnidentifiedImageError",):
        return "This file is not a valid image or PDF."
    return f"Processing failed: {name}: {e}"


def err(msg, status=400):
    return JSONResponse({"error": msg}, status_code=status)


def _get_doc(doc_id):
    try:
        return store.load_doc(doc_id)
    except KeyError:
        return None


# ---- processing ---------------------------------------------------------------
_TEXT_FIRST = ("", "default", "auto", "text-layer")      # requests that may use a PDF's embedded text


def read_page(src, ext, i, img, requested, resolved, state):
    """Words for one page -> (words, method, engine_used).
    `state` remembers the engine picked by "auto" so the comparison only runs on the first scanned page."""
    if ext == ".pdf" and requested in _TEXT_FIRST:
        words = ocr.pdf_text_words(str(src), i + 1, img.size)
        if len(words) >= 5:
            return words, "text-layer", "text-layer"
    eng = resolved
    if eng == ocr_engines.AUTO:
        if "auto" not in state:
            best, reports = ocr_engines.compare(img)
            state["auto"], state["report"] = best, ocr_engines.strip_private(reports)
            hit = next((r for r in reports if r["id"] == best and r["_words"]), None)
            return (hit["_words"] if hit else ocr.ocr_words(img, best)), "ocr", best
        eng = state["auto"]
    elif eng == ocr_engines.TEXT_LAYER:
        eng = ocr_engines.default_id()
    return ocr.ocr_words(img, eng), "ocr", eng


def _engine_info(requested, pages, state, seconds):
    used = next((p["engine"] for p in pages if p["method"] == "ocr"), "text-layer")
    label = "PDF text layer" if used == "text-layer" else ocr_engines.ENGINES[used].label
    info = {"requested": requested or "default", "used": used, "label": label, "seconds": round(seconds, 1)}
    if state.get("report"):
        info["comparison"] = state["report"]
    return info


def process(doc_id: str, filename: str, raw: bytes, requested: str = "default") -> dict:
    requested = (requested or "default").strip().lower()
    resolved = ocr_engines.resolve(requested)
    d = store.doc_dir(doc_id)
    d.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix.lower()
    src = d / f"original{ext}"
    src.write_bytes(raw)

    if ext == ".pdf":
        if ocr.TRIAL_PAGE_LIMIT:
            count = ocr.pdf_page_count(str(src))
            if count > ocr.TRIAL_PAGE_LIMIT:
                raise ocr.PageLimitExceeded(count, ocr.TRIAL_PAGE_LIMIT)
        images = ocr.pdf_to_images(str(src))
    else:
        images = [ocr.load_image(str(src))]
        if ocr.TRIAL_PAGE_LIMIT and len(images) > ocr.TRIAL_PAGE_LIMIT:
            raise ocr.PageLimitExceeded(len(images), ocr.TRIAL_PAGE_LIMIT)

    t0, state, pages = time.time(), {}, []
    for i, img in enumerate(images):
        if ext == ".pdf" and ocr.RECOVER and len(ocr.pdf_text_words(str(src), i + 1, img.size)) < 5:
            img = ocr.deskew(img)               # scanned page: straighten it (pages with a text layer are left alone)
        img.save(d / f"page-{i}.png")
        words, method, used = read_page(src, ext, i, img, requested, resolved, state)
        for j, w in enumerate(words):
            w["id"] = j
        pages.append({"index": i, "width": img.size[0], "height": img.size[1], "words": words,
                      "method": method, "engine": used})

    doc = {"id": doc_id, "filename": filename, "created": store.now(), "status": "extracted",
           "pages": pages, "fields": [], "template": None,
           "engine": _engine_info(requested, pages, state, time.time() - t0)}
    run_extraction(doc)
    store.save_doc(doc)
    return doc


def reread(doc: dict, requested: str) -> dict:
    """Re-run OCR on an existing document with another engine, then re-extract (edits are replaced)."""
    requested = (requested or "default").strip().lower()
    resolved = ocr_engines.resolve(requested)
    d = store.doc_dir(doc["id"])
    src = next(d.glob("original.*"))
    ext = src.suffix.lower()
    t0, state = time.time(), {}
    for p in doc["pages"]:
        img = Image.open(d / f"page-{p['index']}.png").convert("RGB")
        words, method, used = read_page(src, ext, p["index"], img, requested, resolved, state)
        for j, w in enumerate(words):
            w["id"] = j
        p.update({"words": words, "method": method, "engine": used})
    doc["engine"] = _engine_info(requested, doc["pages"], state, time.time() - t0)
    run_extraction(doc)
    doc["status"] = "extracted"
    store.save_doc(doc)
    return doc


def _page_rgb(doc_id: str, n: int):
    bgr = cv2.imread(str(store.doc_dir(doc_id) / f"page-{n}.png"), cv2.IMREAD_COLOR)
    return None if bgr is None else cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


def _gray(doc_id: str, n: int):
    return cv2.imread(str(store.doc_dir(doc_id) / f"page-{n}.png"), cv2.IMREAD_GRAYSCALE)


def run_extraction(doc: dict):
    """(Re)run detection on page 0 + apply any matching learned template. Other pages: detection only."""
    known = set(store.load_learned()["labels"].keys())
    all_fields = []
    for p in doc["pages"]:
        fs = extract_fields(p["words"], p["width"], p["height"], known)
        for f in fs:
            f["page"] = p["index"]
        all_fields.extend(fs)
    first = [f for f in all_fields if f["page"] == 0]
    doc["auto_labels"] = sorted({norm_label(f["key"]["text"]) for f in first})
    doc["header_tokens"] = learning.header_tokens(doc["pages"][0]["words"], doc["pages"][0]["height"])
    doc["page_tokens"] = learning.page_tokens(doc["pages"][0]["words"])
    doc["template"] = learning.match_template(doc["header_tokens"], doc["auto_labels"], doc["page_tokens"])
    if doc["template"]:
        merged = learning.apply_template(doc["template"]["id"], doc["pages"][0], first)
        for f in merged:
            f["page"] = 0
        all_fields = merged + [f for f in all_fields if f["page"] != 0]
    doc["fields"] = all_fields

    # ---- tables
    auto_tables = []
    fallback = ocr_engines.fallback_engine()
    for p in doc["pages"]:
        found = tables.detect(p["words"], p["index"], _gray(doc["id"], p["index"]))
        rgb = _page_rgb(doc["id"], p["index"]) if found and ocr.RECOVER else None
        if rgb is not None:
            recover.refine_tables(found, rgb, fallback)      # re-read empty / doubtful cells, repair headings
        auto_tables.extend(found)
    tpl = next((t for t in store.load_templates() if doc["template"] and t["id"] == doc["template"]["id"]), None)
    if tpl and tpl.get("tables_learned"):
        p0 = doc["pages"][0]
        learned = tables.from_template(tpl.get("tables", []), p0["width"], p0["height"], p0["words"],
                                       _gray(doc["id"], 0), [t for t in auto_tables if t["page"] == 0])
        auto_tables = learned + [t for t in auto_tables if t["page"] != 0]
    doc["tables"] = auto_tables


# ---- routes -------------------------------------------------------------------
async def health(request):
    return JSONResponse({"ok": True, "tesseract": str(ocr.pytesseract.get_tesseract_version())})


async def upload(request: Request):
    form = await request.form()
    f = form.get("file")
    if f is None or not hasattr(f, "read"):
        return err("No file uploaded (field name must be 'file').")
    name = os.path.basename(f.filename or "upload")
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED:
        return err(f"Unsupported file type {ext or '(none)'}. Use PDF, PNG, JPG, TIFF, BMP or WEBP.", 415)
    raw = await f.read()
    if len(raw) > MAX_UPLOAD:
        return err("File too large (max 15 MB).", 413)
    if not raw:
        return err("Empty file.")
    engine = str(form.get("engine") or "default")
    try:
        ocr_engines.resolve(engine)
    except ocr_engines.EngineUnavailable as e:
        return err(str(e), 400)
    doc_id = store.new_id()
    try:
        doc = await run_in_threadpool(process, doc_id, name, raw, engine)
        events.emit("document.processed", doc=doc, source="upload")   # workflow rules, integrations, ...
        store.save_doc(doc)
    except Exception as e:
        store.delete_doc(doc_id)  # don't leave a half-processed folder behind
        log.exception("Processing failed for %s", name)
        return err(_explain(e), 422)
    return JSONResponse(doc)


async def list_docs(request):
    return JSONResponse(store.list_docs())


async def get_doc(request):
    doc = _get_doc(request.path_params["doc_id"])
    return JSONResponse(doc) if doc else err("Not found", 404)


async def page_image(request):
    try:
        d = store.doc_dir(request.path_params["doc_id"])
        n = int(request.path_params["n"])
    except (KeyError, ValueError):
        return err("Not found", 404)
    p = d / f"page-{n}.png"
    return FileResponse(p) if p.exists() else err("Not found", 404)


async def save_fields(request):
    doc = _get_doc(request.path_params["doc_id"])
    if not doc:
        return err("Not found", 404)
    body = await request.json()
    fields = body.get("fields")
    if not isinstance(fields, list):
        return err("'fields' must be a list")
    clean = []
    for f in fields:
        try:
            clean.append({
                "id": str(f["id"])[:20],
                "page": int(f.get("page", 0)),
                "key": {"text": str(f["key"].get("text", ""))[:200], "bbox": _box(f["key"].get("bbox"))},
                "value": {"text": str(f["value"].get("text", ""))[:2000], "bbox": _box(f["value"].get("bbox"))},
                "type": str(f.get("type", "text"))[:20],
                "confidence": float(f.get("confidence", 1.0)),
                "source": str(f.get("source", "manual"))[:20],
            })
        except (KeyError, TypeError, ValueError, AttributeError):
            return err("Malformed field")
    doc["fields"] = clean
    if isinstance(body.get("tables"), list):
        try:
            doc["tables"] = [_clean_table(t) for t in body["tables"]]
        except (KeyError, TypeError, ValueError, AttributeError):
            return err("Malformed table")
    doc["status"] = "reviewed"
    result = {}
    if body.get("learn"):
        doc["template"] = learning.learn(doc)
        result["learned"] = doc["template"]
    events.emit("document.approved", doc=doc, by="reviewer", learned=bool(body.get("learn")))
    store.save_doc(doc)
    return JSONResponse({"doc": doc, **result})


def _clean_cell(c):
    return {"text": str(c.get("text", ""))[:2000], "bbox": _box(c.get("bbox")) if c.get("bbox") else None}


def _clean_row(r):
    return {"y0": int(r.get("y0", 0)), "y1": int(r.get("y1", 0)), "cells": [_clean_cell(c) for c in r["cells"]]}


def _clean_table(t):
    ncol = len(t["edges"]) - 1
    rows = [_clean_row(r) for r in t["rows"]]
    hdr = _clean_row(t["header"])
    if ncol < 1 or any(len(r["cells"]) != ncol for r in rows + [hdr]):
        raise ValueError("column count mismatch")
    return {"id": str(t["id"])[:20], "page": int(t.get("page", 0)), "bbox": _box(t["bbox"]),
            "edges": [int(round(float(e))) for e in t["edges"]], "has_header": bool(t.get("has_header")),
            "header": hdr, "rows": rows, "columns": [{"type": str(c.get("type", "text"))[:12]} for c in t.get("columns", [])][:ncol]
            or [{"type": "text"}] * ncol,
            "confidence": float(t.get("confidence", 1.0)), "source": str(t.get("source", "manual"))[:20]}


def _box(b):
    if b is None:
        return None
    b = [int(round(float(v))) for v in b]
    if len(b) != 4 or b[2] <= 0 or b[3] <= 0:
        raise ValueError("bad bbox")
    return b


async def reextract(request):
    doc = _get_doc(request.path_params["doc_id"])
    if not doc:
        return err("Not found", 404)
    await run_in_threadpool(run_extraction, doc)
    doc["status"] = "extracted"
    store.save_doc(doc)
    return JSONResponse(doc)


async def engines_list(request):
    return JSONResponse(ocr_engines.info())


async def reocr(request):
    doc = _get_doc(request.path_params["doc_id"])
    if not doc:
        return err("Not found", 404)
    body = await request.json()
    engine = str(body.get("engine") or "default")
    try:
        ocr_engines.resolve(engine)
        doc = await run_in_threadpool(reread, doc, engine)
    except ocr_engines.EngineUnavailable as e:
        return err(str(e), 400)
    except Exception as e:
        log.exception("Re-read failed")
        return err(_explain(e), 422)
    return JSONResponse(doc)


async def compare_engines(request):
    """Run several OCR engines on one page and report what each finds (document is not modified)."""
    doc = _get_doc(request.path_params["doc_id"])
    if not doc:
        return err("Not found", 404)
    body = await request.json() if request.headers.get("content-length", "0") != "0" else {}
    ids = body.get("engines") or None
    try:
        n = int(body.get("page", 0))
        img = Image.open(store.doc_dir(doc["id"]) / f"page-{n}.png").convert("RGB")
        if ids:
            for i in ids:
                if i not in ocr_engines.ENGINES:
                    raise ocr_engines.EngineUnavailable(f"Unknown OCR engine '{i}'.")
                ocr_engines.resolve(i)
    except ocr_engines.EngineUnavailable as e:
        return err(str(e), 400)
    except (ValueError, FileNotFoundError):
        return err("Bad page", 400)
    best, reports = await run_in_threadpool(ocr_engines.compare, img, ids)
    return JSONResponse({"best": best, "page": n, "current": (doc.get("engine") or {}).get("used"),
                         "reports": ocr_engines.strip_private(reports)})


async def rebuild_table(request):
    """(Re)extract a table from a region. Used by the UI for: draw table, resize, drag column divider."""
    doc = _get_doc(request.path_params["doc_id"])
    if not doc:
        return err("Not found", 404)
    body = await request.json()
    try:
        n = int(body.get("page", 0))
        page = doc["pages"][n]
        bbox = [float(v) for v in body["bbox"]]
        edges = body.get("edges")
        edges = [float(e) for e in edges] if edges else None
    except (KeyError, IndexError, TypeError, ValueError):
        return err("Bad request")
    gray = _gray(doc["id"], n)
    header = body.get("header")
    reread = str(body.get("reread") or "").strip().lower()
    eng = None
    if reread:
        # Second chance for this table only: "enhanced" = Tesseract with light-on-dark fix + upscale, or any
        # installed engine id (RapidOCR, EasyOCR, ...) to let a neural model read the region.
        try:
            eng = None if reread in ("enhanced", "tesseract") else ocr_engines.resolve(reread)
        except ocr_engines.EngineUnavailable as e:
            return err(str(e), 400)
        rgb = _page_rgb(doc["id"], n)
        if rgb is None:
            return err("Page image missing", 404)
        try:
            page["words"] = await run_in_threadpool(recover.reread_table_words, page["words"], rgb, bbox, eng)
        except ocr_engines.EngineError as e:
            return err(str(e), 422)
        store.save_doc(doc)
    t = await run_in_threadpool(tables.extract_region, page["words"], bbox, edges, gray, header, n, "manual")
    if not t:
        return err("No text found in that area.", 422)
    if reread:
        rgb = _page_rgb(doc["id"], n)
        t["recovered"] = await run_in_threadpool(recover.refine_tables, [t], rgb, eng)
    if body.get("id"):
        t["id"] = str(body["id"])[:20]
    return JSONResponse(t)


async def delete_doc(request):
    try:
        store.delete_doc(request.path_params["doc_id"])
    except KeyError:
        return err("Not found", 404)
    return JSONResponse({"ok": True})


_export_rows = serialize.export_rows          # kept for older imports


async def export(request):
    doc = _get_doc(request.path_params["doc_id"])
    if not doc:
        return err("Not found", 404)
    rows = _export_rows(doc)
    stem = Path(doc["filename"]).stem
    tid = request.query_params.get("table")
    if tid is not None:
        t = next((x for x in doc.get("tables", []) if x["id"] == tid), None)
        if not t:
            return err("Table not found", 404)
        names = tables.column_names(t)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(names)
        for r in t["rows"]:
            w.writerow([c["text"] for c in r["cells"]])
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{stem}-table-{doc["tables"].index(t) + 1}.csv"'})
    if request.query_params.get("format") == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["name", "label", "value", "type", "confidence", "page"])
        w.writeheader(); w.writerows(rows)
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{stem}.csv"'})
    payload = {"filename": doc["filename"], "fields": {r["name"]: r["value"] for r in rows}, "details": rows,
               "tables": [{"id": t["id"], "page": t.get("page", 0), "columns": tables.column_names(t),
                           "rows": tables.table_rows_as_dicts(t)} for t in doc.get("tables", [])]}
    return Response(json.dumps(payload, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{stem}.json"'})


async def list_templates(request):
    return JSONResponse([{"id": t["id"], "name": t["name"], "samples": t["samples"],
                          "fields": len(t["fields"]), "labels": t["labels"],
                          "negatives": t.get("negatives", []), "updated": t.get("updated")}
                         for t in store.load_templates()])


async def delete_template(request):
    tid = request.path_params["tid"]
    tpls = store.load_templates()
    new = [t for t in tpls if t["id"] != tid]
    if len(new) == len(tpls):
        return err("Not found", 404)
    store.save_templates(new)
    return JSONResponse({"ok": True})


store.init()
routes = [
    Route("/api/health", health),
    Route("/api/documents", upload, methods=["POST"]),
    Route("/api/documents", list_docs, methods=["GET"]),
    Route("/api/documents/{doc_id}", get_doc, methods=["GET"]),
    Route("/api/documents/{doc_id}", save_fields, methods=["PUT"]),
    Route("/api/documents/{doc_id}", delete_doc, methods=["DELETE"]),
    Route("/api/documents/{doc_id}/pages/{n:int}.png", page_image),
    Route("/api/documents/{doc_id}/reextract", reextract, methods=["POST"]),
    Route("/api/documents/{doc_id}/reocr", reocr, methods=["POST"]),
    Route("/api/documents/{doc_id}/compare", compare_engines, methods=["POST"]),
    Route("/api/ocr/engines", engines_list),
    Route("/api/documents/{doc_id}/table", rebuild_table, methods=["POST"]),
    Route("/api/documents/{doc_id}/export", export),
    Route("/api/templates", list_templates),
    Route("/api/templates/{tid}", delete_template, methods=["DELETE"]),
]
# ---- feature modules -----------------------------------------------------------------------------
# Each feature is a module with `routes` and, if it runs background work, a `lifespan(app)` context.
# To add a feature: write the module, then add it here. Features talk to each other through `events`.
MODULES = [
    forms_api,          # handwritten / filled-forms module
    batch_api,          # watched-folder intake + review
    email_api,          # Gmail / Outlook inbox intake
    insights_api,       # dashboard, workflow rules, generate (bulk export)
    integrations_api,   # connectors: Zoho Books, WhatsApp, SFTP, S3, SharePoint/OneDrive, Google Drive
    review_api,         # review queue: exceptions first, side-by-side compare, bulk approve
]
for m in MODULES:
    routes += m.routes


def _intake(source):
    """A processor for an intake channel: read the file, then announce it so the workflow etc. can react."""
    def run(*a):
        doc = process(*a)
        events.emit("document.processed", doc=doc, source=source)
        return doc
    return run


batch_api.watcher.processor = _intake("watch")
integrations_api.intake.worker.processor_for = _intake      # connectors that receive files (SFTP, S3, WhatsApp, ...)
email_api.watcher.processor = _intake("email")
if FRONTEND_DIST.exists():
    routes.append(Mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend"))


@asynccontextmanager
async def lifespan(app):
    async with contextlib.AsyncExitStack() as stack:
        for m in MODULES:
            if hasattr(m, "lifespan"):
                await stack.enter_async_context(m.lifespan(app))
        yield


app = Starlette(routes=routes, lifespan=lifespan, middleware=[
    Middleware(CORSMiddleware, allow_origins=os.environ.get("CORS_ORIGINS", "http://localhost:5173,https://idp-frontend-ofj3.onrender.com").split(","),
               allow_methods=["*"], allow_headers=["*"]),
])
