"""HTTP API for Gmail / Outlook inbox intake."""
from contextlib import asynccontextmanager

from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from . import store
from .email_intake import EmailError, EmailWatcher, PROVIDER_INFO

watcher = EmailWatcher()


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
    return {"status": watcher.status(), "items": watcher.inbox(), "providers": PROVIDER_INFO}


async def overview(request):
    return JSONResponse(_payload())


async def add_account(request):
    try:
        body = await request.json()
        watcher.add_account(body if isinstance(body, dict) else {})
    except EmailError as e:
        return err(str(e))
    except ValueError:
        return err("Invalid JSON")
    return JSONResponse(_payload())


async def update_account(request):
    try:
        body = await request.json()
        watcher.update_account(request.path_params["account_id"], body if isinstance(body, dict) else {})
    except KeyError:
        return err("Not found", 404)
    except EmailError as e:
        return err(str(e))
    except ValueError:
        return err("Invalid JSON")
    return JSONResponse(_payload())


async def remove_account(request):
    watcher.remove_account(request.path_params["account_id"])
    return JSONResponse(_payload())


async def disconnect_account(request):
    try:
        watcher.disconnect(request.path_params["account_id"])
    except KeyError:
        return err("Not found", 404)
    return JSONResponse(_payload())


async def connect(request):
    """Returns the Google/Microsoft sign-in URL to open in a browser tab."""
    redirect_uri = str(request.url.replace(path="/api/email/oauth/callback", query=""))
    try:
        url = watcher.begin_connect(request.path_params["account_id"], redirect_uri)
    except KeyError:
        return err("Not found", 404)
    return JSONResponse({"authUrl": url, "redirectUri": redirect_uri})


_RESULT_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>Invoice Processor</title>
<style>body{{font:16px -apple-system,Segoe UI,sans-serif;display:flex;align-items:center;justify-content:center;
height:100vh;margin:0;background:#0f1115;color:#e7e9ee}}div{{text-align:center;max-width:420px;padding:24px}}
h1{{font-size:20px}}p{{color:#9aa1ae}}</style></head><body><div>
<h1>{title}</h1><p>{detail}</p><p>You can close this tab and go back to Invoice Processor.</p>
</div><script>setTimeout(()=>{{try{{window.close()}}catch(e){{}}}},1500)</script></body></html>"""


async def oauth_callback(request):
    code = request.query_params.get("code")
    state = request.query_params.get("state")
    oauth_error = request.query_params.get("error_description") or request.query_params.get("error")
    if oauth_error:
        return HTMLResponse(_RESULT_HTML.format(title="Sign-in was not completed", detail=oauth_error), status_code=400)
    if not code or not state:
        return HTMLResponse(_RESULT_HTML.format(title="Sign-in link is incomplete", detail="Missing code or state."), status_code=400)
    try:
        a = watcher.finish_connect(code, state)
    except EmailError as e:
        return HTMLResponse(_RESULT_HTML.format(title="Could not connect", detail=str(e)), status_code=400)
    return HTMLResponse(_RESULT_HTML.format(title="Connected!", detail=f"Signed in as {a.get('connectedEmail') or 'your account'}."))


async def folders(request):
    try:
        return JSONResponse({"folders": watcher.list_folders(request.path_params["account_id"])})
    except KeyError:
        return err("Not found", 404)
    except EmailError as e:
        return err(str(e))


async def scan_now(request):
    with watcher.lock:
        for a in watcher.accounts:
            a["nextCheck"] = 0
    watcher.wake.set()
    return JSONResponse({"ok": True})


async def retry(request):
    try:
        watcher.retry(request.path_params["job_id"])
    except KeyError:
        return err("Not found", 404)
    except EmailError as e:
        return err(str(e))
    return JSONResponse(_payload())


async def forget(request):
    watcher.forget(request.path_params["job_id"])
    return JSONResponse(_payload())


routes = [
    Route("/api/email", overview),
    Route("/api/email/accounts", add_account, methods=["POST"]),
    Route("/api/email/accounts/{account_id}", update_account, methods=["PUT"]),
    Route("/api/email/accounts/{account_id}", remove_account, methods=["DELETE"]),
    Route("/api/email/accounts/{account_id}/disconnect", disconnect_account, methods=["POST"]),
    Route("/api/email/accounts/{account_id}/connect", connect, methods=["POST"]),
    Route("/api/email/accounts/{account_id}/folders", folders),
    Route("/api/email/oauth/callback", oauth_callback),
    Route("/api/email/scan", scan_now, methods=["POST"]),
    Route("/api/email/jobs/{job_id}/retry", retry, methods=["POST"]),
    Route("/api/email/jobs/{job_id}", forget, methods=["DELETE"]),
]
