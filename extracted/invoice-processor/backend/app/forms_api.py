"""HTTP routes for the handwritten / filled-forms module (mounted by main.py under /api/forms)."""
import csv
import io
import json
import logging
import os
import shutil
from pathlib import Path

import cv2
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from . import forms, htr, ocr, store

log = logging.getLogger("invoice.forms")
ALLOWED = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}
MAX_UPLOAD = 15 * 1024 * 1024


def err(msg, status=400):
    return JSONResponse({"error": msg}, status_code=status)


async def _read_upload(request):
    form = await request.form()
    f = form.get("file")
    if f is None or not hasattr(f, "read"):
        return None, None, None, err("No file uploaded (field name must be 'file').")
    name = os.path.basename(f.filename or "upload")
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED:
        return None, None, None, err(f"Unsupported file type {ext or '(none)'}.", 415)
    raw = await f.read()
    if not raw or len(raw) > MAX_UPLOAD:
        return None, None, None, err("Empty file." if not raw else "File too large (max 15 MB).", 413 if raw else 400)
    return form, name, (ext, raw), None


# ------------------------------------------------------------------ status
async def engines(request):
    return JSONResponse(htr.status())


# ------------------------------------------------------------------ templates
async def tpl_create(request):
    form, name, up, bad = await _read_upload(request)
    if bad:
        return bad
    ext, raw = up
    tid = store.new_id()
    d = forms.tpl_dir(tid)
    d.mkdir(parents=True, exist_ok=True)
    try:
        src = d / f"blank{ext}"
        src.write_bytes(raw)
        img = await run_in_threadpool(forms.read_page, str(src), ext)
        cv2.imwrite(str(d / "ref.png"), img)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        log.exception("template upload failed")
        from .main import _explain
        return err(_explain(e), 422)
    t = {"id": tid, "name": (form.get("name") or Path(name).stem)[:120], "created": store.now(),
         "width": img.shape[1], "height": img.shape[0], "fields": []}
    forms.save_template(t)
    return JSONResponse(t)


async def tpl_list(request):
    return JSONResponse(forms.list_templates())


def _tpl(request):
    try:
        return forms.load_template(request.path_params["tid"])
    except KeyError:
        return None


async def tpl_get(request):
    t = _tpl(request)
    return JSONResponse(t) if t else err("Not found", 404)


def _clean_field(f, W, H, used):
    ftype = f.get("type", "text")
    if ftype not in forms.FIELD_TYPES:
        raise ValueError("bad type")
    x, y, w, h = [int(round(float(v))) for v in f["bbox"]]
    x, y = max(0, min(x, W - 5)), max(0, min(y, H - 5))
    w, h = max(5, min(w, W - x)), max(5, min(h, H - y))
    base = forms._slug(str(f.get("name") or f.get("label") or "field"))[:60]
    name, k = base, 2
    while name in used:
        name, k = f"{base}_{k}", k + 1
    used.add(name)
    return {
        "id": str(f.get("id") or store.new_id()[:8])[:20], "name": name, "label": str(f.get("label", ""))[:200],
        "type": ftype, "bbox": [x, y, w, h], "handwritten": bool(f.get("handwritten", True)),
        "multiline": bool(f.get("multiline", False)),
        "choices": [str(c)[:100] for c in (f.get("choices") or [])][:50],
        "date_order": "MDY" if f.get("date_order") == "MDY" else "DMY",
    }


async def tpl_update(request):
    t = _tpl(request)
    if not t:
        return err("Not found", 404)
    body = await request.json()
    if "name" in body:
        t["name"] = str(body["name"])[:120] or t["name"]
    if "fields" in body:
        used = set()
        try:
            t["fields"] = [_clean_field(f, t["width"], t["height"], used) for f in body["fields"]]
        except (KeyError, TypeError, ValueError):
            return err("Malformed field")
    forms.save_template(t)
    return JSONResponse(t)


async def tpl_delete(request):
    try:
        shutil.rmtree(forms.tpl_dir(request.path_params["tid"]), ignore_errors=True)
    except KeyError:
        return err("Not found", 404)
    return JSONResponse({"ok": True})


async def tpl_image(request):
    try:
        p = forms.tpl_dir(request.path_params["tid"]) / "ref.png"
    except KeyError:
        return err("Not found", 404)
    return FileResponse(p) if p.exists() else err("Not found", 404)


async def tpl_suggest(request):
    t = _tpl(request)
    if not t:
        return err("Not found", 404)

    def work():
        img = cv2.imread(str(forms.tpl_dir(t["id"]) / "ref.png"))
        from PIL import Image
        words = ocr.ocr_words(Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)))
        return forms.suggest_fields(img, words)

    try:
        return JSONResponse({"fields": await run_in_threadpool(work)})
    except Exception as e:
        log.exception("suggest failed")
        from .main import _explain
        return err(_explain(e), 422)


# ------------------------------------------------------------------ submissions
async def process(request):
    t = _tpl(request)
    if not t:
        return err("Template not found", 404)
    if not t["fields"]:
        return err("This template has no fields yet. Add fields before processing forms.", 422)
    form, name, up, bad = await _read_upload(request)
    if bad:
        return bad
    ext, raw = up
    sid = store.new_id()
    d = forms.sub_dir(sid)
    d.mkdir(parents=True, exist_ok=True)

    def work():
        src = d / f"original{ext}"
        src.write_bytes(raw)
        return forms.process(t, forms.read_page(str(src), ext), name, sid)

    try:
        sub = await run_in_threadpool(work)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        log.exception("form processing failed")
        from .main import _explain
        return err(_explain(e), 422)
    return JSONResponse(sub)


def _sub(request):
    try:
        return forms.load_submission(request.path_params["sid"])
    except KeyError:
        return None


async def sub_list(request):
    return JSONResponse(forms.list_submissions(request.query_params.get("template")))


async def sub_get(request):
    s = _sub(request)
    return JSONResponse(s) if s else err("Not found", 404)


async def sub_update(request):
    s = _sub(request)
    if not s:
        return err("Not found", 404)
    body = await request.json()
    edits = {str(e["field_id"]): str(e.get("text", ""))[:5000] for e in body.get("values", []) if "field_id" in e}
    edited = set()
    for v in s["values"]:
        if v["field_id"] in edits and edits[v["field_id"]] != v["text"]:
            v["text"] = edits[v["field_id"]]
            v["edited"], v["confidence"] = True, 1.0
            v["status"] = "ok" if v["text"].strip() or v["type"] in ("checkbox", "signature") else "empty"
            edited.add(v["field_id"])
    out = {}
    if body.get("confirm"):
        s["status"] = "reviewed"            # values nobody edited and still flagged "review" stay flagged in exports
        out["samples_saved"] = await run_in_threadpool(forms.save_samples, s, {v["field_id"] for v in s["values"] if v.get("edited")})
    forms.save_submission(s)
    return JSONResponse({"submission": s, **out})


async def sub_delete(request):
    try:
        shutil.rmtree(forms.sub_dir(request.path_params["sid"]), ignore_errors=True)
    except KeyError:
        return err("Not found", 404)
    return JSONResponse({"ok": True})


async def sub_aligned(request):
    try:
        p = forms.sub_dir(request.path_params["sid"]) / "aligned.png"
    except KeyError:
        return err("Not found", 404)
    return FileResponse(p) if p.exists() else err("Not found", 404)


async def sub_crop(request):
    try:
        fid = request.path_params["fid"]
        if not store.valid_id(fid.ljust(12, "0")) and not fid.isalnum():
            return err("Not found", 404)
        p = forms.sub_dir(request.path_params["sid"]) / "crops" / f"{fid}.png"
    except KeyError:
        return err("Not found", 404)
    return FileResponse(p) if p.exists() else err("Not found", 404)


async def sub_export(request):
    s = _sub(request)
    if not s:
        return err("Not found", 404)
    stem = Path(s["filename"]).stem
    if request.query_params.get("format") == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["name", "label", "type", "value", "confidence", "status"])
        for v in s["values"]:
            w.writerow([v["name"], v["label"], v["type"], v["text"], v["confidence"], v["status"]])
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{stem}.csv"'})
    payload = {"template": s["template_name"], "filename": s["filename"], "status": s["status"],
               "fields": {v["name"]: v["text"] for v in s["values"]},
               "details": [{k: v[k] for k in ("name", "label", "type", "text", "confidence", "status")} for v in s["values"]]}
    return Response(json.dumps(payload, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{stem}.json"'})


async def samples_zip(request):
    data = await run_in_threadpool(forms.export_samples_zip, request.query_params.get("template"))
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="handwriting-training-samples.zip"'})


routes = [
    Route("/api/forms/engines", engines),
    Route("/api/forms/templates", tpl_create, methods=["POST"]),
    Route("/api/forms/templates", tpl_list, methods=["GET"]),
    Route("/api/forms/templates/{tid}", tpl_get, methods=["GET"]),
    Route("/api/forms/templates/{tid}", tpl_update, methods=["PUT"]),
    Route("/api/forms/templates/{tid}", tpl_delete, methods=["DELETE"]),
    Route("/api/forms/templates/{tid}/image.png", tpl_image),
    Route("/api/forms/templates/{tid}/suggest", tpl_suggest, methods=["POST"]),
    Route("/api/forms/templates/{tid}/process", process, methods=["POST"]),
    Route("/api/forms/submissions", sub_list, methods=["GET"]),
    Route("/api/forms/submissions/{sid}", sub_get, methods=["GET"]),
    Route("/api/forms/submissions/{sid}", sub_update, methods=["PUT"]),
    Route("/api/forms/submissions/{sid}", sub_delete, methods=["DELETE"]),
    Route("/api/forms/submissions/{sid}/aligned.png", sub_aligned),
    Route("/api/forms/submissions/{sid}/crops/{fid}.png", sub_crop),
    Route("/api/forms/submissions/{sid}/export", sub_export),
    Route("/api/forms/samples.zip", samples_zip),
]
