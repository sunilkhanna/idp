"""Watched-folder batch intake.

A background thread polls a configured directory. A file counts as "arrived" only once its size and
modification time have stopped changing between two scans (so half-copied files are never read), it can be
opened, and it is not a temp file. Arrived files go onto a queue; ONE worker OCRs them one at a time
(OCR is CPU heavy) and each result lands in the review inbox as a normal document with status "extracted"
(= needs human review). Polling instead of OS file events keeps it working on network shares, Docker
bind mounts and Windows alike.

State lives in DATA_DIR/watch.json (settings) and DATA_DIR/watch_jobs.json (job log).
"""
import hashlib
import logging
import os
import queue
import shutil
import threading
import time
from pathlib import Path

from . import ocr_engines, store

log = logging.getLogger("invoice.watch")

ALLOWED = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}
MAX_BYTES = 15 * 1024 * 1024
SUBDIRS = ("processed", "failed")          # never scanned; used when after="move"
AFTER = ("move", "keep", "delete")
MAX_JOBS = 500
TEMP_PREFIXES = ("~$", ".", "._")
TEMP_SUFFIXES = (".tmp", ".part", ".partial", ".crdownload", ".download", ".swp", ".lock")

DEFAULTS = {
    "enabled": False,
    "path": "",
    "engine": "default",
    "after": "move",            # move -> processed/ or failed/ subfolder, keep -> leave in place, delete
    "recursive": False,
    "interval": 3.0,            # seconds between scans
    "skip_duplicates": True,    # same file content already ingested -> don't OCR again
}


def _env_defaults() -> dict:
    d = dict(DEFAULTS)
    if os.environ.get("WATCH_DIR"):
        d.update(path=os.environ["WATCH_DIR"], enabled=True)
    if os.environ.get("WATCH_ENGINE"):
        d["engine"] = os.environ["WATCH_ENGINE"]
    if os.environ.get("WATCH_AFTER") in AFTER:
        d["after"] = os.environ["WATCH_AFTER"]
    if os.environ.get("WATCH_INTERVAL"):
        try:
            d["interval"] = float(os.environ["WATCH_INTERVAL"])
        except ValueError:
            pass
    return d


class ConfigError(ValueError):
    pass


def is_temp(name: str) -> bool:
    low = name.lower()
    return name.startswith(TEMP_PREFIXES) or low.endswith(TEMP_SUFFIXES)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def unique_dest(folder: Path, name: str) -> Path:
    dest = folder / name
    n = 1
    while dest.exists():
        dest = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return dest


class Watcher:
    """`processor(doc_id, filename, raw_bytes, engine) -> doc` is injected (main.process)."""

    def __init__(self, processor=None):
        self.processor = processor
        self.lock = threading.RLock()
        self.q: "queue.Queue[str]" = queue.Queue()
        self.stop_evt = threading.Event()
        self.wake = threading.Event()
        self.threads: list = []
        self.config = dict(_env_defaults())
        self.jobs: list = []
        self.seen: dict = {}            # path -> (size, mtime_ns) from previous scan
        self.done: dict = {}            # "path|size|mtime" -> job id (so action="keep" doesn't reprocess)
        self.last_scan = None
        self.scan_error = None
        self.current = None

    # ---- persistence ---------------------------------------------------------------
    def load(self):
        with self.lock:
            saved = store.read_json(store.DATA_DIR / "watch.json", None)
            if isinstance(saved, dict):
                self.config.update({k: saved[k] for k in DEFAULTS if k in saved})
            jobs = store.read_json(store.DATA_DIR / "watch_jobs.json", [])
            # anything that was mid-flight when the server stopped is simply picked up again from the folder
            self.jobs = [j for j in jobs if j.get("state") not in ("queued", "processing")][-MAX_JOBS:]
            for j in self.jobs:
                if j.get("key"):
                    self.done[j["key"]] = j["id"]

    def _save_config(self):
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.write_json(store.DATA_DIR / "watch.json", self.config)

    def _save_jobs(self):
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.write_json(store.DATA_DIR / "watch_jobs.json", self.jobs[-MAX_JOBS:])

    # ---- configuration ---------------------------------------------------------------
    def configure(self, body: dict) -> dict:
        new = dict(self.config)
        if "path" in body:
            new["path"] = str(body["path"] or "").strip().strip('"')
        if "engine" in body:
            new["engine"] = str(body["engine"] or "default").strip().lower()
        if "after" in body:
            if body["after"] not in AFTER:
                raise ConfigError("'after' must be one of: " + ", ".join(AFTER))
            new["after"] = body["after"]
        for k in ("enabled", "recursive", "skip_duplicates"):
            if k in body:
                new[k] = bool(body[k])
        if "interval" in body:
            try:
                new["interval"] = min(60.0, max(1.0, float(body["interval"])))
            except (TypeError, ValueError):
                raise ConfigError("'interval' must be a number of seconds")
        if new["enabled"] or new["path"]:
            if not new["path"]:
                raise ConfigError("Enter the folder to watch.")
            p = Path(new["path"]).expanduser()
            if not p.is_dir():
                raise ConfigError(f"Folder not found (or not a directory): {p}. "
                                  "If the backend runs in Docker, the folder must be mounted into the container.")
            if not os.access(p, os.R_OK):
                raise ConfigError(f"No permission to read {p}")
            if new["after"] == "move" and not os.access(p, os.W_OK):
                raise ConfigError(f"No permission to write to {p} (needed to move finished files). "
                                  "Choose 'leave in place' or fix the folder permissions.")
            new["path"] = str(p)
        try:
            ocr_engines.resolve(new["engine"])
        except ocr_engines.EngineUnavailable as e:
            raise ConfigError(str(e))
        with self.lock:
            if new["path"] != self.config["path"]:
                self.seen.clear()
            self.config = new
            self._save_config()
        self.wake.set()
        return self.status()

    # ---- lifecycle ---------------------------------------------------------------
    def start(self):
        if self.threads:
            return
        self.load()
        self.stop_evt.clear()
        self.threads = [threading.Thread(target=self._scan_loop, name="watch-scan", daemon=True),
                        threading.Thread(target=self._work_loop, name="watch-work", daemon=True)]
        for t in self.threads:
            t.start()

    def stop(self):
        self.stop_evt.set()
        self.wake.set()
        self.q.put("")
        for t in self.threads:
            t.join(timeout=3)
        self.threads = []

    # ---- scanning ---------------------------------------------------------------
    def _candidates(self, root: Path, recursive: bool):
        stack = [root]
        while stack:
            d = stack.pop()
            try:
                entries = list(os.scandir(d))
            except OSError as e:
                if d == root:
                    raise
                log.warning("Cannot read %s: %s", d, e)
                continue
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False):
                        if recursive and not (d == root and e.name in SUBDIRS) and not e.name.startswith("."):
                            stack.append(Path(e.path))
                    elif e.is_file() and Path(e.name).suffix.lower() in ALLOWED and not is_temp(e.name):
                        yield Path(e.path), e.stat()
                except OSError:
                    continue

    def scan_once(self) -> int:
        """One scan; returns the number of newly queued files. Public so tests can drive it."""
        with self.lock:
            cfg = dict(self.config)
        if not cfg["enabled"] or not cfg["path"]:
            return 0
        root = Path(cfg["path"])
        queued, present = 0, set()
        try:
            for path, st in self._candidates(root, cfg["recursive"]):
                p = str(path)
                present.add(p)
                key = f"{p}|{st.st_size}|{st.st_mtime_ns}"
                sig = (st.st_size, st.st_mtime_ns)
                with self.lock:
                    if key in self.done or any(j["path"] == p and j["state"] in ("queued", "processing") for j in self.jobs):
                        continue
                    stable = self.seen.get(p) == sig
                    self.seen[p] = sig
                if not stable or st.st_size == 0:
                    continue                      # still changing (or empty): look again next scan
                try:
                    with open(path, "rb"):        # Windows keeps a lock while another program is writing
                        pass
                except OSError:
                    continue
                self._enqueue(path, st, key)
                queued += 1
            self.scan_error = None
        except OSError as e:
            self.scan_error = f"Cannot read watch folder: {e}"
            log.warning(self.scan_error)
        with self.lock:
            for p in list(self.seen):
                if p not in present:
                    del self.seen[p]
            self.last_scan = time.time()
        return queued

    def _enqueue(self, path: Path, st, key: str):
        job = {"id": store.new_id(), "name": path.name, "path": str(path), "key": key, "size": st.st_size,
               "state": "queued", "doc_id": None, "error": None, "added": store.now(), "finished": None,
               "engine": self.config["engine"], "attempts": 0}
        with self.lock:
            self.jobs.append(job)
            self._save_jobs()
        self.q.put(job["id"])

    def _scan_loop(self):
        while not self.stop_evt.is_set():
            try:
                self.scan_once()
            except Exception:
                log.exception("watch scan failed")
            self.wake.wait(self.config.get("interval", 3.0))
            self.wake.clear()

    # ---- processing ---------------------------------------------------------------
    def _job(self, job_id: str):
        with self.lock:
            return next((j for j in self.jobs if j["id"] == job_id), None)

    def _work_loop(self):
        while not self.stop_evt.is_set():
            job_id = self.q.get()
            if not job_id or self.stop_evt.is_set():
                continue
            job = self._job(job_id)
            if job and job["state"] == "queued":
                try:
                    self.run_job(job)
                except Exception:
                    log.exception("unexpected worker error")

    def _finish(self, job: dict, state: str, **kw):
        with self.lock:
            job.update(state=state, finished=store.now(), **kw)
            if job.get("key"):
                self.done[job["key"]] = job["id"]
            self.current = None
            self._save_jobs()

    def _dispose(self, job: dict, ok: bool):
        """Move / delete / keep the source file once it has been handled."""
        path = Path(job["path"])
        after = self.config["after"]
        try:
            if not path.exists():
                return
            if after == "delete" and ok:
                path.unlink()
            elif after in ("move", "delete"):          # failures are never deleted
                root = Path(self.config["path"])
                folder = root / ("processed" if ok else "failed")
                folder.mkdir(exist_ok=True)
                dest = unique_dest(folder, path.name)
                shutil.move(str(path), str(dest))
                job["path"] = str(dest)
        except OSError as e:
            log.warning("could not move %s: %s", path, e)
            job["note"] = f"Processed, but the file could not be moved: {e}"

    def run_job(self, job: dict):
        """Process a single queued job synchronously (the worker thread calls this)."""
        with self.lock:
            job.update(state="processing", error=None, attempts=job.get("attempts", 0) + 1)
            self.current = job["id"]
            self._save_jobs()
        path = Path(job["path"])
        try:
            if not path.exists():
                raise FileNotFoundError("The file disappeared before it could be read.")
            if path.stat().st_size > MAX_BYTES:
                raise ValueError(f"File too large (max {MAX_BYTES // (1024 * 1024)} MB).")
            digest = sha256(path)
            job["hash"] = digest
            if self.config["skip_duplicates"] and not job.get("force"):
                dup = self._find_duplicate(digest, job["id"])
                if dup:
                    self._finish(job, "duplicate", doc_id=dup, error=None,
                                 note="Same content as a document already in the inbox, so it was not read again.")
                    self._dispose(job, ok=True)
                    self._save_jobs()
                    return
            raw = path.read_bytes()
            doc_id = store.new_id()
            try:
                doc = self.processor(doc_id, job["name"], raw, job.get("engine") or self.config["engine"])
            except Exception:
                store.delete_doc(doc_id)
                raise
            doc["source"] = {"type": "watch", "job": job["id"], "path": job["path"], "hash": digest}
            store.save_doc(doc)
            self._finish(job, "ready", doc_id=doc_id)
            self._dispose(job, ok=True)
        except Exception as e:
            log.exception("watch job failed: %s", job["name"])
            self._finish(job, "failed", error=self._explain(e))
            self._dispose(job, ok=False)
        self._save_jobs()

    @staticmethod
    def _explain(e: Exception) -> str:
        try:
            from .main import _explain
            return _explain(e)
        except Exception:
            return str(e) or e.__class__.__name__

    def _find_duplicate(self, digest: str, own_job: str):
        with self.lock:
            for j in self.jobs:
                if j["id"] != own_job and j.get("hash") == digest and j["state"] == "ready" and j.get("doc_id"):
                    try:
                        store.load_doc(j["doc_id"])
                        return j["doc_id"]
                    except KeyError:
                        continue
        return None

    def retry(self, job_id: str) -> dict:
        job = self._job(job_id)
        if not job:
            raise KeyError(job_id)
        if job["state"] not in ("failed", "duplicate"):
            raise ConfigError("Only failed or duplicate files can be retried.")
        if not Path(job["path"]).exists():
            raise ConfigError("The file is no longer on disk. Drop it into the watch folder again.")
        with self.lock:
            job.update(state="queued", error=None, note=None, finished=None, force=True)
            self._save_jobs()
        self.q.put(job["id"])
        return job

    def forget(self, job_id: str):
        with self.lock:
            self.jobs = [j for j in self.jobs if j["id"] != job_id]
            self._save_jobs()

    # ---- views ---------------------------------------------------------------
    def status(self) -> dict:
        with self.lock:
            counts = {}
            for j in self.jobs:
                counts[j["state"]] = counts.get(j["state"], 0) + 1
            return {"config": dict(self.config), "running": bool(self.threads) and self.config["enabled"],
                    "last_scan": self.last_scan, "error": self.scan_error, "counts": counts,
                    "queued": counts.get("queued", 0) + counts.get("processing", 0),
                    "current": self.current}

    def inbox(self) -> list:
        """Jobs joined with their document's review state, newest first."""
        out = []
        with self.lock:
            jobs = list(self.jobs)
        for j in reversed(jobs):
            item = {k: j.get(k) for k in ("id", "name", "state", "doc_id", "error", "note", "added", "finished", "size", "engine")}
            item["review"] = None
            if j.get("doc_id") and j["state"] in ("ready", "duplicate"):
                try:
                    d = store.load_doc(j["doc_id"])
                except KeyError:
                    item["state"], item["error"] = "failed", "The document was deleted."
                    out.append(item)
                    continue
                st = d.get("status")
                item["review"] = {"reviewed": "approved", "rejected": "rejected"}.get(st, "needs_review")
                fields = d.get("fields", [])
                item.update(fields=len(fields), tables=len(d.get("tables", [])), pages=len(d.get("pages", [])),
                            low=sum(1 for f in fields if (f.get("confidence") or 0) < 0.6),
                            template=(d.get("template") or {}).get("name"),
                            engine_used=(d.get("engine") or {}).get("label"))
            out.append(item)
        return out
