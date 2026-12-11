import os, re, subprocess, sys, time, json, shutil
from pathlib import Path
from playwright.sync_api import sync_playwright
SETUP, SP = sys.argv[1], Path(sys.argv[2])
errors = []

def start(args, root, env_extra=None):
    env = dict(os.environ, SIM_ROOT=str(root), **(env_extra or {}))
    p = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in p.stdout:
        m = re.search(r"SETUP-URL (\S+)", line)
        if m: return p, m.group(1)
    raise SystemExit("no URL printed")

def page(b, url):
    pg = b.new_page(viewport={"width": 900, "height": 760})
    pg.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type in ("error", "warning") else None)
    pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    pg.goto(url); return pg

with sync_playwright() as pw:
    b = pw.chromium.launch()
    # ---------- 1. happy path, slow so progress is visible
    root = SP / "sim1"; shutil.rmtree(root, ignore_errors=True)
    p, url = start([SETUP], root); print("URL token required:", "t=" in url)
    # security: no token / wrong host
    import urllib.request, urllib.error
    base = url.split("/?")[0]
    for u, hdr in ((base + "/api/state", {}), (base + "/api/state", {"X-Token": "nope"}), (base + "/", {})):
        try: urllib.request.urlopen(urllib.request.Request(u, headers=hdr)); print("UNEXPECTED OK", u)
        except urllib.error.HTTPError as e: print("blocked:", e.code, u.replace(base, "") or "/")
    pg = page(b, url); pg.wait_for_selector("#v-options:not(.hide)")
    print("options title:", pg.title(), "| dir:", pg.input_value("#dir"), "| button:", pg.inner_text("#install"))
    pg.screenshot(path=str(SP / "i1_options.png"))
    pg.fill("#dir", "relative/path"); pg.click("#install"); pg.wait_for_function("document.getElementById('direrr').innerText.length>0")
    print("bad path message:", pg.inner_text("#direrr")[:80])
    pg.fill("#dir", str(root / "My Apps" / "Invoice Processor")); pg.check("#rapid")
    pg.click("#install"); pg.wait_for_selector("#v-progress:not(.hide)")
    seen = set(); shot = False; t0 = time.time()
    while time.time() - t0 < 90:
        pct = int(pg.inner_text("#pct").rstrip("%")); cur = pg.inner_text("#cur"); seen.add(cur)
        if not shot and 30 <= pct <= 80: pg.screenshot(path=str(SP / "i2_progress.png")); shot = True; print("mid-progress:", pct, "%", "|", cur)
        if pg.is_visible("#act-done"): break
        time.sleep(0.25)
    print("finished at", pg.inner_text("#pct"), "| steps seen:", len([s for s in seen if s]), "| title:", pg.inner_text("#oktitle"))
    pg.screenshot(path=str(SP / "i3_done.png"))
    states = pg.eval_on_selector_all("#steps li", "els=>els.map(e=>e.className)"); print("step states:", states)
    inst = root / "My Apps" / "Invoice Processor"; print("installed files:", sorted(x.name for x in inst.iterdir()))
    pg.click("#launch"); time.sleep(1); print("launch recorded:", "launch" in (root / "sim-actions.log").read_text())
    p.wait(timeout=10); print("setup process exited:", p.returncode)

    # ---------- 2. failure then retry
    root2 = SP / "sim2"; shutil.rmtree(root2, ignore_errors=True)
    p, url = start([SETUP], root2, {"SIM_FAIL": "deps:3", "SIM_FAST": "1"}); pg = page(b, url); pg.wait_for_selector("#v-options:not(.hide)")
    pg.click("#install"); pg.wait_for_selector("#act-fail:not(.hide)", timeout=60000)
    print("FAIL banner:", pg.inner_text("#banner")[:140]); print("log path shown:", pg.inner_text("#logpath")[:70]); pg.screenshot(path=str(SP / "i4_failed.png"))
    print("pct frozen at:", pg.inner_text("#pct"), "| bar class:", pg.get_attribute("#bar", "class"))
    pg.click("#retry"); pg.wait_for_selector("#act-done:not(.hide)", timeout=60000); print("after retry:", pg.inner_text("#oktitle"))
    pg.click("#close1"); p.wait(timeout=10)

    # ---------- 3. update over existing install, then uninstall via launcher
    p, url = start([SETUP], root2, {"SIM_FAST": "1"}); pg = page(b, url); pg.wait_for_selector("#v-options:not(.hide)")
    print("existing banner:", pg.inner_text("#existing")[:110], "| button:", pg.inner_text("#install"))
    pg.click("#install"); pg.wait_for_selector("#act-done:not(.hide)", timeout=60000)
    skipped = pg.eval_on_selector_all("#steps li.skipped .t", "els=>els.map(e=>e.textContent)"); print("update skipped:", skipped)
    pg.click("#close1"); p.wait(timeout=10)
    inst2 = Path(json.load(open(root2 / "registry.json"))["Dir"]); (root2 / "ProgramData/InvoiceProcessor/data").mkdir(parents=True, exist_ok=True); (root2 / "ProgramData/InvoiceProcessor/data/d.json").write_text("x")
    p, url = start([str(inst2 / "InvoiceProcessor.exe"), "--uninstall"], root2, {"SIM_FAST": "1"}); pg = page(b, url); pg.wait_for_selector("#v-confirm:not(.hide)")
    print("uninstall title:", pg.title()); pg.screenshot(path=str(SP / "i5_uninstall.png"))
    pg.click("#uninstall"); pg.wait_for_selector("#act-undone:not(.hide)", timeout=60000); print("uninstall:", pg.inner_text("#oktitle"))
    pg.click("#close3"); p.wait(timeout=10)
    print("install dir gone:", not inst2.exists(), "| data kept:", (root2 / "ProgramData/InvoiceProcessor/data/d.json").exists(), "| registry gone:", not (root2 / "registry.json").exists())
    print("errors:", errors)
