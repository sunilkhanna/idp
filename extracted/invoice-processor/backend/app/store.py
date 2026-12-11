"""Tiny JSON-file storage: documents, learned templates, learned labels."""
import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DOCS_DIR = DATA_DIR / "docs"
_lock = threading.RLock()
_ID_RE = re.compile(r"^[a-f0-9]{12}$")


def init():
    DOCS_DIR.mkdir(parents=True, exist_ok=True)


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def valid_id(i: str) -> bool:
    return bool(_ID_RE.match(i or ""))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def doc_dir(doc_id: str) -> Path:
    if not valid_id(doc_id):
        raise KeyError(doc_id)
    return DOCS_DIR / doc_id


def _read(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write(path: Path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj))
    tmp.replace(path)


# ---- documents -------------------------------------------------------------
def save_doc(doc: dict):
    with _lock:
        d = doc_dir(doc["id"])
        d.mkdir(parents=True, exist_ok=True)
        _write(d / "doc.json", doc)


def load_doc(doc_id: str) -> dict:
    with _lock:
        doc = _read(doc_dir(doc_id) / "doc.json", None)
    if doc is None:
        raise KeyError(doc_id)
    return doc


def list_docs() -> list:
    out = []
    with _lock:
        for d in DOCS_DIR.iterdir() if DOCS_DIR.exists() else []:
            doc = _read(d / "doc.json", None)
            if doc:
                out.append({
                    "id": doc["id"], "filename": doc["filename"], "created": doc["created"],
                    "status": doc.get("status"), "fields": len(doc.get("fields", [])),
                    "template": doc.get("template"), "pages": len(doc.get("pages", [])),
                })
    return sorted(out, key=lambda d: d["created"], reverse=True)


def delete_doc(doc_id: str):
    with _lock:
        shutil.rmtree(doc_dir(doc_id), ignore_errors=True)


# ---- templates & learned labels --------------------------------------------
def load_templates() -> list:
    with _lock:
        return _read(DATA_DIR / "templates.json", [])


def save_templates(t: list):
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _write(DATA_DIR / "templates.json", t)


def load_learned() -> dict:
    with _lock:
        return _read(DATA_DIR / "learned.json", {"labels": {}})


def save_learned(l: dict):
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _write(DATA_DIR / "learned.json", l)


# public helpers for other modules (forms)
read_json = _read
write_json = _write
lock = _lock
