"""Sending documents to connectors: right now (`push_now`) or in the background (`enqueue`).

On `document.approved`, every enabled connector with "Send automatically when approved" gets the document
queued. One background thread does the network work, so approving never waits on a remote API.
"""
from __future__ import annotations

import copy
import logging
import queue
import threading

from .. import events, store
from . import store as istore
from .base import IntegrationError
from .mapping import invoice_from_doc
from .registry import REGISTRY, instance

log = logging.getLogger("invoice.integrations")


def push_now(integration_id: str, doc_id: str, force: bool = False, trigger: str = "manual", doc: dict | None = None) -> dict:
    """Send one document. Returns the result that was recorded ({ok, ref, url, message, ...}).
    `doc` may be passed when the caller holds a newer copy than the one saved (approval in progress)."""
    it = instance(integration_id)
    doc = doc or store.load_doc(doc_id)              # KeyError if gone
    prev = istore.sent(integration_id).get(doc_id)
    if prev and prev.get("ok") and not force and it.ctx.config.get("skip_if_sent", True):
        return {**prev, "skipped": True, "message": f"Already sent ({prev.get('ref') or prev.get('id')})."}
    entry = {"integration": integration_id, "doc_id": doc_id, "filename": doc.get("filename"), "trigger": trigger}
    try:
        if not it.ctx.record.get("enabled"):
            raise IntegrationError(f"{it.label} is turned off.")
        inv = invoice_from_doc(doc, day_first=it.ctx.config.get("date_order", "dmy") != "mdy")
        out = it.push(doc, inv)
        result = {"ok": True, "at": store.now(), "ref": out.get("ref"), "id": out.get("id"), "url": out.get("url"),
                  "message": out.get("message") or "Sent.", "warnings": inv.get("warnings", [])}
    except IntegrationError as e:
        result = {"ok": False, "at": store.now(), "message": str(e)}
    except Exception as e:  # noqa: BLE001
        log.exception("push to %s failed", integration_id)
        result = {"ok": False, "at": store.now(), "message": f"Unexpected error: {e}"}
    if result["ok"] or not (prev and prev.get("ok")):   # a failed resend never hides an earlier success
        istore.mark_sent(integration_id, doc_id, result)
    istore.log({**entry, **{k: result.get(k) for k in ("ok", "ref", "url", "message")}})
    return result


class Worker:
    def __init__(self):
        self.q = queue.Queue()
        self.thread = None
        self.stop_evt = threading.Event()

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_evt.clear()
        self.thread = threading.Thread(target=self._run, name="integrations", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_evt.set()
        self.q.put(None)

    def enqueue(self, integration_id, doc_id, force=False, trigger="approve", doc=None):
        snap = copy.deepcopy(doc) if doc else None
        if self.thread and self.thread.is_alive():
            self.q.put((integration_id, doc_id, force, trigger, snap))
        else:                                        # no worker (tests, scripts): do it inline
            push_now(integration_id, doc_id, force, trigger, snap)

    def pending(self):
        return self.q.qsize()

    def _run(self):
        while not self.stop_evt.is_set():
            job = self.q.get()
            if job is None:
                break
            try:
                push_now(*job)
            except KeyError:
                pass
            except Exception:  # noqa: BLE001
                log.exception("integration worker")


worker = Worker()


@events.on("document.approved")
def _on_approved(doc, **_):
    for iid in REGISTRY:
        rec = istore.load(iid)
        if rec.get("enabled") and rec.get("config", {}).get("push_on_approve"):
            worker.enqueue(iid, doc["id"], trigger="approve", doc=doc)
