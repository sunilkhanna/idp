#!/usr/bin/env python3
"""Build the one-file Windows installer.

    python build.py                      -> dist/InvoiceProcessor-Setup-<version>.exe  (needs Go 1.22+, internet for the first run)
    python build.py --wheels             -> also bundles the Python packages so setup works fully offline
                                            (run this on a machine that can reach PyPI)
    python build.py --sim                -> a Linux/macOS build of the same installer that SIMULATES Windows (for testing)
    python build.py --fake               -> tiny placeholder payload instead of the real downloads (fast, for UI testing)

What goes inside the .exe (all embedded, verified by SHA-256):
    app.tar.gz       backend + prebuilt web UI
    python.tar.gz    standalone CPython (python-build-standalone) without debug symbols
    tesseract-setup.exe   UB Mannheim Tesseract installer, run silently
    poppler.tar.gz   Poppler for Windows (PDF to image)
    InvoiceProcessor.exe  the launcher / uninstaller, built from cmd/launcher
Nothing is downloaded when the installer runs, except the Python libraries (unless --wheels).
"""
import argparse, gzip, hashlib, io, json, os, platform, shutil, subprocess, sys, tarfile, urllib.request, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
GO = HERE / "go"
CACHE = HERE / ".cache"
DIST = HERE / "dist"
PAYLOAD = GO / "cmd" / "setup" / "payload"

DOWNLOADS = {
    "python": dict(
        file="python-3.12.8-win64.tar.gz", version="3.12.8",
        url="https://github.com/astral-sh/python-build-standalone/releases/download/20241206/cpython-3.12.8+20241206-x86_64-pc-windows-msvc-install_only.tar.gz",
        sha256="767b4be3ddf6b99e5ade519789c1615c191d8cf99d5aff4685cc18b48931f1e6"),
    "tesseract": dict(
        file="tesseract-setup-5.4.0.20240606.exe", version="5.4.0.20240606",
        url="https://github.com/UB-Mannheim/tesseract/releases/download/v5.4.0.20240606/tesseract-ocr-w64-setup-5.4.0.20240606.exe",
        sha256="c885fff6998e0608ba4bb8ab51436e1c6775c2bafc2559a19b423e18678b60c9"),
    "poppler": dict(
        file="poppler-24.08.0-0.zip", version="24.08.0",
        url="https://github.com/oschwartz10612/poppler-windows/releases/download/v24.08.0-0/Release-24.08.0-0.zip",
        sha256="58a6f9ae269756231d2f9aa6cba39d75fec6deacaf3c4a50683383b5f3d5a527"),
}


HOST_OS = platform.system().lower()
HOST_ARCH = {"x86_64": "amd64", "AMD64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine(), "amd64")


def say(msg): print(f"[build] {msg}", flush=True)


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(key: str) -> Path:
    d = DOWNLOADS[key]
    dest = CACHE / d["file"]
    CACHE.mkdir(exist_ok=True)
    if not dest.exists():
        say(f"downloading {d['file']} ...")
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(d["url"], timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        tmp.rename(dest)
    got = sha(dest)
    if got != d["sha256"]:
        dest.unlink()
        sys.exit(f"SHA-256 mismatch for {d['file']}:\n  expected {d['sha256']}\n  got      {got}\nThe download was removed; refusing to continue.")
    return dest


def tar_filter(name):
    return not (name.endswith(".pdb") or "/__pycache__/" in name or name.endswith(".pyc") or "/Lib/test/" in name
                or "/Lib/idlelib/" in name or "/Lib/turtledemo/" in name or name.startswith("python/include/"))


def write_targz(dest: Path, entries):
    """entries: iterable of (arcname, bytes_or_path, is_dir). Reproducible (sorted, mtime 0)."""
    with open(dest, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, compresslevel=9) as gz, tarfile.open(fileobj=gz, mode="w") as tf:
        for arc, src, is_dir in sorted(entries, key=lambda e: e[0]):
            ti = tarfile.TarInfo(arc)
            ti.mtime = 0
            if is_dir:
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(ti)
            else:
                data = src if isinstance(src, bytes) else Path(src).read_bytes()
                ti.size, ti.mode = len(data), 0o755 if arc.endswith((".exe", ".dll")) else 0o644
                tf.addfile(ti, io.BytesIO(data))


def pack_python(src: Path, out: Path):
    say("repacking Python without debug symbols ...")
    keep = n = 0
    with tarfile.open(src) as tin, open(out, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, compresslevel=9) as gz, tarfile.open(fileobj=gz, mode="w") as tout:
        for m in tin:
            n += 1
            if not m.name.startswith("python/"):
                sys.exit(f"unexpected entry in the Python archive: {m.name}")
            if m.isdir() or (m.isreg() and tar_filter(m.name)):
                tout.addfile(m, tin.extractfile(m) if m.isreg() else None)
                keep += 1
    say(f"  kept {keep} of {n} entries -> {out.stat().st_size / 1e6:.0f} MB")


def pack_poppler(src: Path, out: Path):
    ents = []
    with zipfile.ZipFile(src) as z:
        for i in z.infolist():
            arc = "poppler/" + i.filename.rstrip("/")
            ents.append((arc, b"" if i.is_dir() else z.read(i), i.is_dir()))
    write_targz(out, ents)


def build_frontend(esbuild: str | None):
    fe = ROOT / "frontend"
    dist = fe / "dist"
    npm = shutil.which("npm")
    if npm and (fe / "node_modules" / ".bin").exists():
        say("building the web UI with vite ...")
        subprocess.run([npm, "run", "build"], cwd=fe, check=True)
    elif esbuild:
        say("bundling the web UI with esbuild ...")
        shutil.rmtree(dist, ignore_errors=True)
        (dist / "assets").mkdir(parents=True)
        env = dict(os.environ)
        subprocess.run([esbuild, "src/main.jsx", "--bundle", "--minify", "--outfile=dist/assets/app.js", "--jsx=automatic",
                        "--loader:.js=jsx", '--define:process.env.NODE_ENV="production"', "--log-level=warning"], cwd=fe, check=True, env=env)
        (dist / "index.html").write_text('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                                         '<title>Invoice Processor</title><link rel="stylesheet" href="/assets/app.css"></head><body><div id="root"></div>'
                                         '<script src="/assets/app.js"></script></body></html>')
        if not (dist / "assets" / "app.css").exists():           # esbuild emits css next to the js when it is imported
            shutil.copy(fe / "src" / "styles.css", dist / "assets" / "app.css")
    elif npm:
        say("installing web UI dependencies (npm install) ...")
        subprocess.run([npm, "install"], cwd=fe, check=True)
        subprocess.run([npm, "run", "build"], cwd=fe, check=True)
    else:
        sys.exit("Cannot build the web UI: install Node.js (https://nodejs.org) or pass --esbuild /path/to/esbuild.")
    if not (dist / "index.html").exists():
        sys.exit("The web UI build did not produce frontend/dist/index.html")
    return dist


def _compiled_app(be: Path) -> Path:
    """Compile backend/app/*.py to standalone .pyc (no source alongside) in a scratch copy, so the
    installer ships bytecode instead of the original source. A .pyc with no matching .py is loaded by
    Python's SourcelessFileLoader with no further checks, so this needs no source at run time -- but it is
    obfuscation, not real protection: decompilers (e.g. uncompyle6/decompyle3/pycdc) can recover
    near-original source from it."""
    py = os.environ.get("PY312") or shutil.which("python3.12") or shutil.which("python3") or sys.executable
    ver = subprocess.run([py, "-c", "import sys; print(sys.version_info[:2])"], capture_output=True, text=True, check=True).stdout
    if "(3, 12)" not in ver:
        sys.exit(f"compiling the app needs a Python 3.12 interpreter to match the bundled runtime "
                  f"(found {py}: {ver.strip()}). Install python3.12 or pass it via the PY312 env var.")
    staging = CACHE / "app-compiled"
    shutil.rmtree(staging, ignore_errors=True)
    shutil.copytree(be / "app", staging / "app", ignore=shutil.ignore_patterns("__pycache__", "tests", ".pytest_cache"))
    subprocess.run([py, "-m", "compileall", "-q", "-b", "-f", str(staging / "app")], check=True)
    for p in staging.rglob("*.py"):
        p.unlink()
    shutil.rmtree(staging / "app" / "__pycache__", ignore_errors=True)
    return staging


def pack_app(dist: Path, out: Path):
    ents = []
    be = ROOT / "backend"
    staging = _compiled_app(be)
    for p in sorted((staging / "app").rglob("*")):
        if p.is_file():
            ents.append((f"backend/app/{p.relative_to(staging / 'app').as_posix()}", p, False))
    ents.append(("backend/requirements.txt", be / "requirements.txt", False))
    for p in sorted(dist.rglob("*")):
        if p.is_file():
            ents.append((f"frontend/dist/{p.relative_to(dist).as_posix()}", p, False))
    for extra in ("README.md",):
        if (ROOT / extra).exists():
            ents.append((extra, ROOT / extra, False))
    dirs = {str(Path(a).parent.as_posix()) for a, _, _ in ents}
    ents = [(a, s, d) for a, s, d in ents] + [(d, b"", True) for d in {x for dd in dirs for x in _parents(dd)}]
    write_targz(out, ents)
    return (be / "requirements.txt").read_bytes()


def _parents(d):
    parts = Path(d).parts
    return ["/".join(parts[: i + 1]) for i in range(len(parts)) if parts[: i + 1] and parts[0] != "."]


def pack_wheels(out: Path, req: Path):
    wheels = CACHE / "wheels"
    shutil.rmtree(wheels, ignore_errors=True)
    wheels.mkdir(parents=True)
    say("downloading Windows wheels for offline setup (needs access to PyPI) ...")
    subprocess.run([sys.executable, "-m", "pip", "download", "-r", str(req), "--dest", str(wheels), "--platform", "win_amd64",
                    "--python-version", "3.12", "--implementation", "cp", "--abi", "cp312", "--only-binary=:all:"], check=True)
    write_targz(out, [(f"wheels/{p.name}", p, False) for p in wheels.iterdir()] + [("wheels", b"", True)])


def go_build(goos: str, goarch: str, pkg: str, out: Path, version: str, gui: bool):
    env = dict(os.environ, GOOS=goos, GOARCH=goarch, CGO_ENABLED="0", GOFLAGS="-mod=mod")
    ld = f"-s -w -X invoiceproc/installer/internal/core.Version={version}" + (" -H=windowsgui" if gui and goos == "windows" else "")
    say(f"go build {pkg} ({goos}/{goarch}) ...")
    subprocess.run(["go", "build", "-trimpath", "-ldflags", ld, "-o", str(out), pkg], cwd=GO, check=True, env=env)


def fake_payload():
    say("writing a tiny FAKE payload (for UI testing only)")
    write_targz(PAYLOAD / "app.tar.gz", [("backend/app/main.py", b"print('fake')", False), ("backend/requirements.txt", b"starlette\n", False), ("frontend/dist/index.html", b"<html>", False)])
    write_targz(PAYLOAD / "python.tar.gz", [("python/python.exe", b"fake", False)])
    write_targz(PAYLOAD / "poppler.tar.gz", [("poppler/p/Library/bin/pdftoppm.exe", b"fake", False)])
    (PAYLOAD / "tesseract-setup.exe").write_bytes(b"MZ fake")
    (PAYLOAD / "InvoiceProcessor.exe").write_bytes(b"MZ fake launcher")
    return b"starlette\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", default="1.0.0")
    ap.add_argument("--wheels", action="store_true", help="bundle Python packages (offline setup); needs PyPI access")
    ap.add_argument("--sim", action="store_true", help="build for THIS machine, simulating Windows (testing)")
    ap.add_argument("--fake", action="store_true", help="tiny placeholder payload (testing)")
    ap.add_argument("--esbuild", default=os.environ.get("ESBUILD"), help="path to esbuild, if vite/npm is not available")
    ap.add_argument("--trial-pages", type=int, default=0, metavar="N",
                     help="build a trial installer: documents over N pages are refused (for sending to a client to evaluate)")
    a = ap.parse_args()
    if not shutil.which("go"):
        sys.exit("Go is required to build the installer: https://go.dev/dl/")
    DIST.mkdir(exist_ok=True)
    dist = None if a.fake else build_frontend(a.esbuild)      # fail early, before touching the payload folder
    if not a.fake:
        fetch("python"), fetch("tesseract"), fetch("poppler")
    for f in PAYLOAD.iterdir():
        if f.name != "README.txt":
            f.unlink()

    if a.fake:
        req = fake_payload()
        py_sig = tess_sig = pop_sig = "fake"
    else:
        py, tess, pop = fetch("python"), fetch("tesseract"), fetch("poppler")
        req = pack_app(dist, PAYLOAD / "app.tar.gz")
        pack_python(py, PAYLOAD / "python.tar.gz")
        pack_poppler(pop, PAYLOAD / "poppler.tar.gz")
        shutil.copy(tess, PAYLOAD / "tesseract-setup.exe")
        if a.wheels:
            pack_wheels(PAYLOAD / "wheels.tar.gz", ROOT / "backend" / "requirements.txt")
        py_sig, tess_sig, pop_sig = (DOWNLOADS[k]["sha256"][:16] for k in ("python", "tesseract", "poppler"))

    # the launcher / uninstaller that the shortcuts run (Windows build, or a host build when simulating)
    if a.sim:
        go_build(HOST_OS, HOST_ARCH, "./cmd/launcher", PAYLOAD / "InvoiceProcessor.exe", a.version, False)
    else:
        go_build("windows", "amd64", "./cmd/launcher", PAYLOAD / "InvoiceProcessor.exe", a.version, True)

    manifest = dict(version=a.version, python=DOWNLOADS["python"]["version"], pythonSig=py_sig, tesseractSig=tess_sig, popplerSig=pop_sig,
                    requirementsHash=hashlib.sha256(req).hexdigest()[:16], hasWheels=(PAYLOAD / "wheels.tar.gz").exists(),
                    trialPageLimit=a.trial_pages)
    (PAYLOAD / "manifest.json").write_text(json.dumps(manifest, indent=2))

    if a.sim:
        out = DIST / f"setup-sim-{a.version}"
        go_build(HOST_OS, HOST_ARCH, "./cmd/setup", out, a.version, False)
    else:
        suffix = f"-Trial{a.trial_pages}pg" if a.trial_pages else ""
        out = DIST / f"InvoiceProcessor-Setup-{a.version}{suffix}.exe"
        go_build("windows", "amd64", "./cmd/setup", out, a.version, True)
    say(f"done: {out}  ({out.stat().st_size / 1e6:.0f} MB)" + (f"  [TRIAL: max {a.trial_pages} pages/doc]" if a.trial_pages else ""))
    say("SHA-256: " + sha(out))


if __name__ == "__main__":
    main()
