"""A tiny in-process event bus, so features don't import each other.

Producers announce what happened; any module can react without the producer knowing about it:

    events.on("document.approved", handler)        # handler(doc=..., by=...)
    events.emit("document.approved", doc=doc, by="reviewer")

Events in use:
  document.processed   doc, source           a new document was read (upload / watch / email)
  document.approved    doc, by               approved by a reviewer ("reviewer") or the workflow ("workflow")
  document.rejected    doc, by
  document.reopened    doc, by               sent back to review

Handlers run synchronously, in registration order. A failing handler is logged and never breaks the
producer or the other handlers. Handlers that do slow work (network) should queue it, as integrations do.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict

log = logging.getLogger("invoice.events")
_handlers = defaultdict(list)
_lock = threading.RLock()


def on(event: str, handler=None):
    """Subscribe; usable as a decorator: @events.on("document.approved")."""
    def add(fn):
        with _lock:
            if fn not in _handlers[event]:
                _handlers[event].append(fn)
        return fn
    return add(handler) if handler else add


def off(event: str, handler):
    with _lock:
        if handler in _handlers[event]:
            _handlers[event].remove(handler)


def emit(event: str, **payload) -> int:
    """Call every handler for `event`. Returns how many ran without error."""
    with _lock:
        handlers = list(_handlers[event])
    ok = 0
    for fn in handlers:
        try:
            fn(**payload)
            ok += 1
        except Exception:  # noqa: BLE001 - one feature must not break another
            log.exception("handler %s for %s failed", getattr(fn, "__name__", fn), event)
    return ok


def handlers(event: str) -> list:
    with _lock:
        return list(_handlers[event])
