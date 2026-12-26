"""Persistent human-readable decision trail for a GeoSled check."""
from __future__ import annotations

from .util import clean_text, now_iso

MAX_ENTRIES = 260


def append(state: dict, stage: str, title: str, detail: str = "", data: dict | None = None) -> None:
    log = state.setdefault("decision_log", [])
    if not isinstance(log, list):
        log = state["decision_log"] = []
    entry = {"at": now_iso(), "stage": str(stage)[:40], "title": clean_text(title, 240),
             "detail": clean_text(detail, 1800)}
    if data:
        # Keep the trace compact; only scalar/short-list facts.
        compact = {}
        for k, v in data.items():
            if isinstance(v, (str, int, float, bool)) or v is None:
                compact[k] = clean_text(str(v), 400) if isinstance(v, str) else v
            elif isinstance(v, list):
                compact[k] = [clean_text(str(x), 200) for x in v[:8]]
        entry["data"] = compact
    # Avoid exact consecutive duplicate noise from repeated background updates.
    if log and log[-1].get("stage") == entry["stage"] and log[-1].get("title") == entry["title"] and log[-1].get("detail") == entry["detail"]:
        return
    log.append(entry)
    if len(log) > MAX_ENTRIES:
        del log[:-MAX_ENTRIES]


def append_to(job_id: str, svc, stage: str, title: str, detail: str = "", data: dict | None = None) -> None:
    try:
        svc.store.mutate(job_id, lambda s: append(s, stage, title, detail, data))
    except Exception:
        pass
