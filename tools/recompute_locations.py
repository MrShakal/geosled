"""Recompute address candidates for already-finished jobs.

Useful after resolver improvements, or to apply saved user hints/rejections to
old jobs. No photos are uploaded; only existing search results, OCR and hints
are used. A sign-name lookup in Yandex Maps may happen for jobs without a
precise address (cached for the duration of this run).

    python tools/recompute_locations.py [job_id ...]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from geosled.analysis import AnalysisService, search_busy  # noqa: E402
from geosled.hints import ensure_user_state  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*")
    args = ap.parse_args()
    svc = AnalysisService()
    ids = args.ids or [s["id"] for s in svc.store.list_states()]
    for job_id in ids:
        state = svc.store.get(job_id)
        if not state:
            print("missing", job_id)
            continue
        if state.get("status") in ("queued", "running") or search_busy(state):
            print("skip busy", job_id)
            continue
        ensure_user_state(state)
        started = time.time()
        print(f"[{job_id}] {state.get('file', {}).get('name')} …", flush=True)
        try:
            loc = svc.hint_locator.resolve(state, use_poi=True)
        except Exception as exc:
            print("   failed:", exc)
            continue
        def apply(s: dict) -> None:
            ensure_user_state(s)
            s["location"] = loc
        state = svc.store.mutate(job_id, apply)
        prim = (state.get("location") or {}).get("primary") or {}
        print("   →", prim.get("display_name") or "—", "|", prim.get("precision"), "|",
              prim.get("confidence"), "|", f"{time.time() - started:.1f}s", flush=True)
        if (state.get("location") or {}).get("hint_error"):
            print("   hint_error:", state["location"]["hint_error"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
