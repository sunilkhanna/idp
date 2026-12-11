"""Which connectors exist, and how to get a ready-to-use instance of one."""
from __future__ import annotations

from . import store as istore
from .base import Context, IntegrationError, http_request

REGISTRY: dict = {}
HTTP = {"request": http_request}     # tests swap HTTP["request"] for a fake


def register(cls):
    if not cls.id:
        raise ValueError("Integration needs an id")
    REGISTRY[cls.id] = cls
    return cls


def get(integration_id: str):
    cls = REGISTRY.get(integration_id)
    if not cls:
        raise KeyError(integration_id)
    return cls


def instance(integration_id: str):
    cls = get(integration_id)
    rec = istore.load(integration_id)
    rec["config"] = {**cls.defaults(), **rec["config"]}
    ctx = Context(integration_id, rec, istore.save, lambda *a, **k: HTTP["request"](*a, **k))
    return cls(ctx)


def public(integration_id: str) -> dict:
    """What the browser may see: description, settings (secrets masked), status. Never tokens."""
    cls, it = get(integration_id), instance(integration_id)
    cfg = dict(it.ctx.config)
    for f in cls.all_fields():
        if f["secret"] and cfg.get(f["key"]):
            cfg[f["key"]] = ""
            cfg[f["key"] + "__set"] = True
    try:
        st = it.status()
    except IntegrationError as e:
        st = {"connected": False, "account": "", "detail": str(e)}
    out = {**cls.describe(), "enabled": it.ctx.record.get("enabled", False), "config": cfg, "status": st,
           "sent": len(istore.sent(integration_id))}
    if "intake" in cls.capabilities:
        info = dict(it.ctx.state.get("intake", {}))
        out["intake"] = {"last_poll": info.get("last_poll"), "last_error": info.get("last_error"),
                         "last_found": info.get("last_found"), "received": info.get("received", 0)}
        if cls.intake_mode == "webhook":
            out["webhook_path"] = f"/api/integrations/{integration_id}/webhook"
    return out


def describe_all() -> list:
    return [public(i) for i in REGISTRY]
