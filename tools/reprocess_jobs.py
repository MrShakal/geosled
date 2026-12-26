"""Re-run OCR, all three search engines and address resolution for existing jobs.

Run after upgrading the app or updating the OCR/search pipeline:
    python tools/reprocess_jobs.py [job_id ...]
Without ids it processes all finished jobs in the active data directory.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from geosled import ocr_engine  # noqa: E402
from geosled.analysis import AnalysisService, SEARCH_ENGINES, _set_stage, search_busy  # noqa: E402


def wait_done(svc: AnalysisService, job_id: str, timeout: float = 300.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = svc.store.get(job_id)
        if state and not search_busy(state):
            return state
        time.sleep(0.7)
    raise TimeoutError(f"job {job_id} did not finish in {timeout}s")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--timeout", type=float, default=360.0)
    args = ap.parse_args()
    svc = AnalysisService()
    ids = args.ids or [s["id"] for s in svc.store.list_states()]
    for job_id in ids:
        state = svc.store.get(job_id)
        if not state:
            print("missing", job_id, flush=True)
            continue
        if state.get("status") in ("queued", "running") or search_busy(state):
            print("skip busy", job_id, flush=True)
            continue
        job_dir = svc.store.job_dir(job_id)
        lang = (state.get("options") or {}).get("ocr_lang", "rus+eng")
        print(f"\n[{job_id}] {state['file'].get('name')} — OCR…", flush=True)
        try:
            result = ocr_engine.analyze(job_dir, job_dir / state["file"]["original"], lang)
            result["regions"] = []
            def apply(s: dict) -> None:
                s["ocr"] = result
                _set_stage(s, "ocr", "done" if result.get("status") == "done" else "error")
            svc.store.mutate(job_id, apply)
            for line in (result.get("lines") or [])[:8]:
                print("   ", round(line["conf"]), line["text"], flush=True)
        except Exception as exc:
            print("   OCR failed:", exc, flush=True)
        print("   search: Яндекс + Google + Bing…", flush=True)
        try:
            svc.start_search(job_id, list(SEARCH_ENGINES))
            state = wait_done(svc, job_id, args.timeout)
            eng = (state.get("search") or {}).get("engines") or {}
            for name, data in eng.items():
                print(f"   {name}: {data.get('status')} results={len(data.get('results') or [])} error={str(data.get('error') or '')[:90]}", flush=True)
            loc = state.get("location") or {}
            prim = loc.get("primary") or {}
            print("   location:", prim.get("display_name") or "—", "| confidence:", prim.get("confidence"), flush=True)
        except Exception as exc:
            print("   search failed:", exc, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
