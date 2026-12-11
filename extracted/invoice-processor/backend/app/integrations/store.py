"""Persistence for connectors: settings + tokens (integrations.json), what was sent where (integration_sent.json)
and a sync log (integration_log.json, last 500 entries). All under DATA_DIR, written atomically."""
from __future__ import annotations

import threading

from .. import store

_lock = threading.RLock()
LOG_MAX = 500


def _p(name):
    return store.DATA_DIR / name


def load_all() -> dict:
    with _lock:
        return store.read_json(_p("integrations.json"), {})


def load(integration_id: str) -> dict:
    rec = load_all().get(integration_id) or {}
    rec.setdefault("enabled", False)
    rec.setdefault("config", {})
    rec.setdefault("secrets", {})
    rec.setdefault("state", {})
    return rec


def save(integration_id: str, record: dict):
    with _lock:
        data = load_all()
        data[integration_id] = record
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.write_json(_p("integrations.json"), data)


# ---- what has been sent -------------------------------------------------------------------------
def sent(integration_id: str | None = None) -> dict:
    with _lock:
        data = store.read_json(_p("integration_sent.json"), {})
    return data.get(integration_id, {}) if integration_id else data


def mark_sent(integration_id: str, doc_id: str, result: dict):
    with _lock:
        data = store.read_json(_p("integration_sent.json"), {})
        data.setdefault(integration_id, {})[doc_id] = result
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.write_json(_p("integration_sent.json"), data)


def for_doc(doc_id: str) -> dict:
    """{integration_id: last result} for one document."""
    return {iid: m[doc_id] for iid, m in sent().items() if doc_id in m}


# ---- log ------------------------------------------------------------------------------------------
def log(entry: dict):
    with _lock:
        rows = store.read_json(_p("integration_log.json"), [])
        rows.append({"at": store.now(), **entry})
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.write_json(_p("integration_log.json"), rows[-LOG_MAX:])


def log_rows(integration_id: str | None = None, limit: int = 100) -> list:
    with _lock:
        rows = store.read_json(_p("integration_log.json"), [])
    rows = [r for r in rows if not integration_id or r.get("integration") == integration_id]
    return list(reversed(rows))[:limit]


# ---- intake: what was already taken, and the job list -------------------------------------------
SEEN_MAX = 5000
JOBS_MAX = 500


def seen(integration_id: str) -> set:
    with _lock:
        return set(store.read_json(_p("integration_seen.json"), {}).get(integration_id, {}).get("keys", []))


def add_seen(integration_id: str, key: str):
    with _lock:
        data = store.read_json(_p("integration_seen.json"), {})
        rec = data.setdefault(integration_id, {"keys": [], "hashes": {}})
        if key not in rec["keys"]:
            rec["keys"] = (rec["keys"] + [key])[-SEEN_MAX:]
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.write_json(_p("integration_seen.json"), data)


def seen_hash(integration_id: str, digest: str):
    with _lock:
        doc_id = store.read_json(_p("integration_seen.json"), {}).get(integration_id, {}).get("hashes", {}).get(digest)
    if doc_id:
        try:
            store.load_doc(doc_id)
            return doc_id
        except KeyError:
            return None
    return None


def add_hash(integration_id: str, digest: str, doc_id: str):
    with _lock:
        data = store.read_json(_p("integration_seen.json"), {})
        rec = data.setdefault(integration_id, {"keys": [], "hashes": {}})
        rec.setdefault("hashes", {})[digest] = doc_id
        if len(rec["hashes"]) > SEEN_MAX:
            rec["hashes"] = dict(list(rec["hashes"].items())[-SEEN_MAX:])
        store.write_json(_p("integration_seen.json"), data)


def _jobs():
    return store.read_json(_p("integration_intake.json"), [])


def save_job(job: dict):
    with _lock:
        rows = _jobs()
        rows.append(job)
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.write_json(_p("integration_intake.json"), rows[-JOBS_MAX:])


def update_job(job_id: str, **patch):
    with _lock:
        rows = _jobs()
        for r in rows:
            if r["id"] == job_id:
                r.update(patch)
        store.write_json(_p("integration_intake.json"), rows)


def jobs(integration_id: str | None = None, limit: int = 50) -> list:
    with _lock:
        rows = _jobs()
    rows = [r for r in rows if not integration_id or r["integration"] == integration_id]
    return list(reversed(rows))[:limit]
