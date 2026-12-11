"""Intake from connectors: polls every enabled "intake" connector when it is due, and reads whatever they (or a
webhook) hand in through the same OCR pipeline as uploads, the watched folder and email.

Jobs are listed per connector on the Integrations page. A file is recognised by its key (name + version) and by
its content hash, so it is never read twice, even if it is uploaded again under another name.
"""
from __future__ import annotations

import hashlib
import logging
import queue
import threading
import time
from pathlib import Path

from .. import store
from . import store as istore
from .base import IntegrationError
from .registry import REGISTRY, instance
from .storage import ALLOWED, MAX_BYTES

log = logging.getLogger("invoice.intake")


class IntakeWorker:
    def __init__(self):
        self.processor_for = None          # set by main: source -> processor(doc_id, name, raw, engine) -> doc
        self.q = queue.Queue()
        self.thread = None
        self.stop_evt = threading.Event()
        self.lock = threading.RLock()

    # ---- lifecycle ---------------------------------------------------------------------------------
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_evt.clear()
        self.thread = threading.Thread(target=self._run, name="intake", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_evt.set()
        self.q.put(None)

    def _run(self):
        while not self.stop_evt.is_set():
            try:
                job = self.q.get(timeout=2)
            except queue.Empty:
                job = False
            if job is None:
                break
            try:
                if job:
                    self.run_job(*job)
                else:
                    self.poll_due()
            except Exception:  # noqa: BLE001
                log.exception("intake worker")

    # ---- polling -----------------------------------------------------------------------------------
    def due(self):
        now, out = time.time(), []
        for iid, cls in REGISTRY.items():
            if "intake" not in cls.capabilities or cls.intake_mode != "poll":
                continue
            rec = istore.load(iid)
            cfg = {**cls.defaults(), **rec.get("config", {})}
            if not (rec.get("enabled") and cfg.get("intake_enabled")):
                continue
            last = float(rec.get("state", {}).get("intake", {}).get("last_poll", 0))
            if now - last >= float(cfg.get("poll_interval") or 300):
                out.append(iid)
        return out

    def poll_due(self):
        for iid in self.due():
            self.poll(iid)

    def poll(self, iid) -> dict:
        """Ask one connector for new files and queue them. Returns {"found", "error"}."""
        it = instance(iid)
        seen = istore.seen(iid)
        info = it.ctx.state.setdefault("intake", {})
        info["last_poll"] = time.time()
        found, error = 0, None
        try:
            if not it.available()[0]:
                raise IntegrationError(f"{it.label} needs: {it.available()[1]}")
            for item in it.fetch_new(seen):
                istore.add_seen(iid, item["key"])
                self.submit(iid, item)
                found += 1
        except IntegrationError as e:
            error = str(e)
        except Exception as e:  # noqa: BLE001
            log.exception("poll %s", iid)
            error = f"Unexpected error: {e}"
        info.update(last_error=error, last_found=found)
        it.ctx.save()
        return {"found": found, "error": error}

    # ---- jobs --------------------------------------------------------------------------------------
    def submit(self, iid, item, inline=False):
        job = {"id": store.new_id(), "integration": iid, "name": Path(item["name"]).name[:200], "size": len(item.get("data") or b""),
               "state": "queued", "doc_id": None, "error": None, "added": store.now(), "meta": item.get("meta", {})}
        istore.save_job(job)
        if inline or not (self.thread and self.thread.is_alive()):
            self.run_job(job["id"], iid, item)
        else:
            self.q.put((job["id"], iid, item))
        return job

    def run_job(self, job_id, iid, item):
        it = instance(iid)
        istore.update_job(job_id, state="processing")
        doc, error = None, None
        try:
            data, name = item.get("data") or b"", Path(item["name"]).name
            if Path(name).suffix.lower() not in ALLOWED:
                raise IntegrationError(f"Not an invoice file type ({Path(name).suffix or 'no extension'}).")
            if not data or len(data) > MAX_BYTES:
                raise IntegrationError("Empty file." if not data else "File too large (max 15 MB).")
            digest = hashlib.sha256(data).hexdigest()
            dup = istore.seen_hash(iid, digest)
            if dup:
                istore.update_job(job_id, state="duplicate", doc_id=dup, finished=store.now(), error=None,
                                  note="Same content as a file already read, so it was not read again.")
                it.ack(item, True)
                return
            if not self.processor_for:
                raise IntegrationError("The OCR pipeline is not running.")
            doc_id = store.new_id()
            try:
                doc = self.processor_for(iid)(doc_id, name, data, "default")
            except Exception:
                store.delete_doc(doc_id)
                raise
            doc["source"] = {**(doc.get("source") or {}), "type": iid, "integration": it.label, **item.get("meta", {})}
            store.save_doc(doc)
            istore.add_hash(iid, digest, doc_id)
            istore.update_job(job_id, state="ready", doc_id=doc_id, finished=store.now())
            info = it.ctx.state.setdefault("intake", {})
            info["received"] = int(info.get("received", 0)) + 1
            it.ctx.save()
        except Exception as e:  # noqa: BLE001
            error = str(e) if isinstance(e, IntegrationError) else self._explain(e)
            istore.update_job(job_id, state="failed", error=error, finished=store.now())
        try:
            it.ack(item, error is None)
        except Exception as e:  # noqa: BLE001
            log.warning("ack failed for %s: %s", iid, e)
        try:
            it.after_received(item, doc, error)
        except Exception as e:  # noqa: BLE001
            log.warning("after_received failed for %s: %s", iid, e)

    @staticmethod
    def _explain(e):
        try:
            from ..main import _explain
            return _explain(e)
        except Exception:  # noqa: BLE001
            return str(e) or e.__class__.__name__


worker = IntakeWorker()
