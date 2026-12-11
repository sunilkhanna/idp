"""HTTP API for connectors. Generic: works for every connector in `integrations.REGISTRY`."""
from __future__ import annotations

import time
from contextlib import asynccontextmanager

from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from . import integrations as I
from .email_api import _RESULT_HTML
from .integrations import intake, mapping, registry, store as istore, sync
from .integrations.base import IntegrationError, new_state
from . import store

PENDING = {}            # oauth state -> (integration id, redirect uri, expires)
CALLBACK = "/api/integrations/oauth/callback"


def err(msg, status=400):
    return JSONResponse({"error": msg}, status_code=status)


@asynccontextmanager
async def lifespan(app):
    sync.worker.start()
    intake.worker.start()
    try:
        yield
    finally:
        sync.worker.stop()
        intake.worker.stop()


def _redirect_uri(request):
    return str(request.url.replace(path=CALLBACK, query=""))


def _known(request):
    iid = request.path_params["iid"]
    if iid not in I.REGISTRY:
        raise KeyError(iid)
    return iid


async def list_all(request):
    return JSONResponse({"integrations": I.describe_all(), "redirect_uri": _redirect_uri(request), "queued": sync.worker.pending()})


async def update(request):
    try:
        iid = _known(request)
        body = await request.json()
    except KeyError:
        return err("Unknown integration", 404)
    except ValueError:
        return err("Invalid JSON")
    cls = I.get(iid)
    rec = istore.load(iid)
    fields = {f["key"]: f for f in cls.all_fields()}
    for k, v in (body.get("config") or {}).items():
        f = fields.get(k)
        if not f:
            continue
        if f["secret"] and not v:            # blank secret = keep the saved one
            continue
        if f["type"] == "bool":
            v = bool(v)
        elif f["type"] == "number":
            try:
                v = float(v)
            except (TypeError, ValueError):
                return err(f"{f['label']} must be a number")
        else:
            v = str(v).strip()[:500]
        if k == "data_center" and v != rec["config"].get(k):     # a different region means a different account
            rec["secrets"].clear()
            rec["state"].clear()
        rec["config"][k] = v
    if "enabled" in body:
        rec["enabled"] = bool(body["enabled"])
    istore.save(iid, rec)
    return JSONResponse(registry.public(iid))


async def connect(request):
    try:
        it = registry.instance(_known(request))
    except KeyError:
        return err("Unknown integration", 404)
    state, ru = new_state(), _redirect_uri(request)
    try:
        url = it.authorize_url(ru, state)
    except IntegrationError as e:
        return err(str(e))
    now = time.time()
    for k in [k for k, v in PENDING.items() if v[2] < now]:
        PENDING.pop(k, None)
    PENDING[state] = (it.id, ru, now + 600)
    return JSONResponse({"authUrl": url, "redirectUri": ru})


async def oauth_callback(request):
    q = dict(request.query_params)
    pend = PENDING.pop(q.get("state", ""), None)
    if not pend or pend[2] < time.time():
        return HTMLResponse(_RESULT_HTML.format(title="Sign-in link expired", detail="Go back and press Connect again."), status_code=400)
    iid, ru, _ = pend
    it = registry.instance(iid)
    try:
        await run_in_threadpool(it.finish_authorize, q, ru)
    except IntegrationError as e:
        return HTMLResponse(_RESULT_HTML.format(title="Could not connect", detail=str(e)), status_code=400)
    rec = istore.load(iid)
    if not rec.get("enabled"):
        rec["enabled"] = True
        istore.save(iid, rec)
    return HTMLResponse(_RESULT_HTML.format(title="Connected!", detail=f"{it.label} is connected. Pick your settings in Invoice Processor."))


async def disconnect(request):
    try:
        it = registry.instance(_known(request))
    except KeyError:
        return err("Unknown integration", 404)
    it.disconnect()
    return JSONResponse(registry.public(it.id))


async def options(request):
    try:
        it = registry.instance(_known(request))
        return JSONResponse({"options": await run_in_threadpool(it.options)})
    except KeyError:
        return err("Unknown integration", 404)
    except IntegrationError as e:
        return err(str(e))


async def test(request):
    try:
        it = registry.instance(_known(request))
        return JSONResponse(await run_in_threadpool(it.test))
    except KeyError:
        return err("Unknown integration", 404)
    except IntegrationError as e:
        return JSONResponse({"ok": False, "detail": str(e)})


async def push(request):
    try:
        iid = _known(request)
        body = await request.json() if (await request.body()) else {}
        result = await run_in_threadpool(sync.push_now, iid, request.path_params["doc_id"], bool(body.get("force")), "manual")
    except KeyError:
        return err("Not found", 404)
    except ValueError:
        return err("Invalid JSON")
    return JSONResponse(result, status_code=200 if result.get("ok") else 422)


async def preview(request):
    """What would be sent: the normalized invoice, plus warnings. No network."""
    try:
        _known(request)
        doc = store.load_doc(request.path_params["doc_id"])
    except KeyError:
        return err("Not found", 404)
    cfg = registry.instance(request.path_params["iid"]).ctx.config
    return JSONResponse(mapping.invoice_from_doc(doc, day_first=cfg.get("date_order", "dmy") != "mdy"))


async def log(request):
    iid = request.path_params.get("iid")
    if iid and iid not in I.REGISTRY:
        return err("Unknown integration", 404)
    return JSONResponse({"log": istore.log_rows(iid, int(request.query_params.get("limit", 100)))})


async def poll(request):
    """Check an intake connector for new files right now."""
    try:
        iid = _known(request)
    except KeyError:
        return err("Unknown integration", 404)
    if "intake" not in I.get(iid).capabilities:
        return err("This connector does not receive files.")
    return JSONResponse(await run_in_threadpool(intake.worker.poll, iid))


async def intake_jobs(request):
    try:
        iid = _known(request)
    except KeyError:
        return err("Unknown integration", 404)
    return JSONResponse({"jobs": istore.jobs(iid, int(request.query_params.get("limit", 30)))})


async def webhook(request):
    """Webhook intake (e.g. WhatsApp). GET = the provider's verification handshake; POST = new messages."""
    from starlette.responses import PlainTextResponse
    try:
        iid = _known(request)
    except KeyError:
        return err("Unknown integration", 404)
    it = registry.instance(iid)
    if request.method == "GET":
        answer = it.webhook_verify(dict(request.query_params))
        return PlainTextResponse(answer) if answer is not None else PlainTextResponse("Forbidden", status_code=403)
    if not it.ctx.record.get("enabled") or not it.ctx.config.get("intake_enabled"):
        return PlainTextResponse("ok")          # acknowledge so the provider does not retry forever
    body = await request.body()
    try:
        items = await run_in_threadpool(it.webhook, dict(request.headers), body)
    except IntegrationError as e:
        istore.log({"integration": iid, "ok": False, "message": f"Webhook: {e}", "trigger": "webhook"})
        return PlainTextResponse(str(e), status_code=401 if "signature" in str(e).lower() else 200)
    seen = istore.seen(iid)
    for item in items:
        if item.get("key") in seen:
            continue
        istore.add_seen(iid, item["key"])
        intake.worker.submit(iid, item)
    return PlainTextResponse("ok")


async def for_doc(request):
    return JSONResponse({"sent": istore.for_doc(request.path_params["doc_id"])})


routes = [
    Route("/api/integrations", list_all),
    Route("/api/integrations/log", log),
    Route(CALLBACK, oauth_callback),
    Route("/api/integrations/{iid}", update, methods=["PUT"]),
    Route("/api/integrations/{iid}/connect", connect, methods=["POST"]),
    Route("/api/integrations/{iid}/disconnect", disconnect, methods=["POST"]),
    Route("/api/integrations/{iid}/options", options),
    Route("/api/integrations/{iid}/test", test, methods=["POST"]),
    Route("/api/integrations/{iid}/log", log),
    Route("/api/integrations/{iid}/push/{doc_id}", push, methods=["POST"]),
    Route("/api/integrations/{iid}/preview/{doc_id}", preview),
    Route("/api/integrations/{iid}/poll", poll, methods=["POST"]),
    Route("/api/integrations/{iid}/intake", intake_jobs),
    Route("/api/integrations/{iid}/webhook", webhook, methods=["GET", "POST"]),
    Route("/api/documents/{doc_id}/integrations", for_doc),
]
