"""User-entered hints remembered by the exact SHA-256 of the photo.

This lets a re-upload of the same image recall the city the user already
typed (without carrying any machine guess from another file).
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from . import config
from .util import atomic_write_json, now_iso

_lock = threading.Lock()

FIELDS = ("country", "region", "city", "street", "house", "clue", "answer")


def _path() -> Path:
    return config.DATA_DIR / "photo_memory.json"


def _read() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def recall(sha256: str | None) -> dict | None:
    if not sha256:
        return None
    with _lock:
        rec = _read().get(str(sha256))
    if not isinstance(rec, dict):
        return None
    fields = {k: str(v) for k, v in (rec.get("fields") or {}).items() if k in FIELDS and v}
    return {**rec, "fields": fields} if fields else None


def remember(sha256: str | None, hints: dict, *, job_id: str = "") -> None:
    if not sha256:
        return
    fields = {k: str((hints or {}).get(k) or "").strip() for k in FIELDS}
    fields = {k: v for k, v in fields.items() if v}
    with _lock:
        data = _read()
        if fields:
            data[str(sha256)] = {"fields": fields, "job_id": job_id, "remembered_at": now_iso()}
            try:
                atomic_write_json(_path(), data)
            except Exception:
                pass


def remember_if_empty(sha256: str | None, hints: dict, *, job_id: str = "") -> None:
    if not recall(sha256):
        remember(sha256, hints, job_id=job_id)
