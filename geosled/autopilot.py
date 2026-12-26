"""v1.8 background AutoPilot: scene → Overpass → blind panorama audit.

No press of any button is required.  The service calls ``start`` after its
normal upload analysis, after hints are changed, after a rejection and after a
standalone web search.  Only the newest request is kept while a job is busy;
user confirmations and rejections are respected when the result is committed.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from .hints import ensure_user_state
from .util import now_iso

log = logging.getLogger("geosled.autopilot")

_lock = threading.Lock()
_running: set[str] = set()
_pending: dict[str, str] = {}


def enabled(svc: Any) -> bool:
    return bool(getattr(svc, "auto_enabled", False))


def is_active(state: dict | None) -> bool:
    a = (state or {}).get("automation") or {}
    return a.get("status") in ("queued", "running")


def _summary_detail(state: dict) -> str:
    rep = state.get("overpass_turbo") or {}
    aud = rep.get("pano_audit") or {}
    primary = (state.get("location") or {}).get("primary") or {}
    tried = aud.get("checked_count") or 0
    return (f"Автопоиск завершён: проверено панорамами {tried} кандидатов. "
            f"Лучший: {str(primary.get('display_name') or '—')[:180]}"
            + (f"; панорама {primary.get('pano_best_score')}%." if primary.get("pano_best_score") is not None else "."))


def _set(job_id: str, svc: Any, **fields: Any) -> dict | None:
    def apply(s: dict) -> None:
        ensure_user_state(s)
        a = s.setdefault("automation", {"version": 1})
        a.update(fields)
        a["version"] = 1
        s["updated_at"] = now_iso()
    try:
        return svc.store.mutate(job_id, apply)
    except Exception:
        log.exception("autopilot status write failed for %s", job_id)
        return None


def start(job_id: str, svc: Any, *, trigger: str = "upload") -> dict | None:
    """Schedule automatic Overpass + panorama work; return latest job state.

    Safe to call repeatedly (hints, rejection, search): one worker per job,
    with one pending rerun if new input arrives during a run.
    """
    if not enabled(svc):
        return svc.store.get(job_id)
    with _lock:
        if job_id in _running:
            _pending[job_id] = trigger
            return svc.store.get(job_id)
        _running.add(job_id)
    # Mark queued synchronously so the HTTP response already carries it.
    state = _set(job_id, svc, status="queued", trigger=trigger, stage="queued",
                 detail="Автопилот поставлен в очередь: ИИ опишет здания, Overpass найдёт контуры, панорамы проверят кандидатов.",
                 started_at=now_iso(), finished_at=None, error=None)
    try:
        from . import trace
        trace.append_to(job_id, svc, "automation", "Запущен автопилот",
                        f"Причина: {trigger}. Без нажатия пользователем кнопок поиска.")
    except Exception:
        pass
    threading.Thread(target=_worker, args=(job_id, svc, trigger), daemon=True,
                     name=f"geosled-autopilot-{job_id}").start()
    return state or svc.store.get(job_id)


def _worker(job_id: str, svc: Any, trigger: str) -> None:
    while True:
        _set(job_id, svc, status="running", trigger=trigger, stage="objects",
             detail="Автопилот: автоматически выделяю объекты и проверяю их реверс-поиском…", error=None)
        try:
            from . import overpass_turbo
            state = svc.store.get(job_id) or {}
            if (state.get("feedback") or {}).get("user_confirmed"):
                _set(job_id, svc, status="skipped", stage="done", finished_at=now_iso(),
                     detail="Автопоиск не нужен: место уже подтверждено пользователем.")
            else:
                def progress(info: dict) -> None:
                    stage = info.get("stage") or "panoramas"
                    idx, total = info.get("index"), info.get("total")
                    if stage == "panoramas" and idx and total:
                        detail = f"Слепая панорамная сверка: {idx}/{total} — {str(info.get('candidate') or '')[:150]}"
                    else:
                        detail = str(info.get("detail") or "Автопилот: ищу здания и проверяю панорамы…")
                    _set(job_id, svc, status="running", stage=stage, detail=detail,
                         candidates_total=total or None, candidates_checked=(int(idx) - 1) if idx else None)
                # v2.0: segment individual objects (shop sign/facade/tower/OCR
                # word) and reverse-search the most informative crops. This is
                # where a shop logo can reveal the city even with zero hints.
                city_arg = region_arg = None
                objrep = None
                try:
                    from . import object_search
                    objrep = object_search.run(job_id, svc, state, progress=progress)
                    state = svc.store.get(job_id) or state
                    rev_city = str((objrep or {}).get("city") or "").strip()
                    rev_region = str((objrep or {}).get("region") or "").strip()
                    hints_now = state.get("hints") or {}
                    if rev_city and not str(hints_now.get("city") or "").strip():
                        city_arg = rev_city
                        if rev_region and not str(hints_now.get("region") or "").strip():
                            region_arg = rev_region
                except Exception as exc:
                    log.exception("object reverse search failed for %s", job_id)
                    _set(job_id, svc, status="running", stage="objects", error=None,
                         detail=f"Реверс по отдельным объектам не удался: {str(exc)[:180]}. Продолжаю обычный автопилот.")
                exact = bool(objrep and any(c.get("precision") in ("house", "street")
                           for c in (objrep.get("candidates") or [])))
                res = overpass_turbo.auto_search(job_id, svc, progress=progress,
                                                 city=city_arg, region=region_arg, skip_groups=exact)
                # If the object-derived address failed blind panorama validation,
                # fall back to scene → Overpass groups (same automatic run).
                if exact and res.get("ok") and not ((res.get("job") or {}).get("location") or {}).get("candidates"):
                    res = overpass_turbo.auto_search(job_id, svc, progress=progress,
                                                     city=city_arg, region=region_arg, skip_groups=False)
                if not res.get("ok"):
                    _set(job_id, svc, status="skipped", stage="done", finished_at=now_iso(),
                         detail=str(res.get("error") or "Автопоиск пропущен."))
                else:
                    latest = res.get("job") or svc.store.get(job_id) or {}
                    rep = res.get("report") or {}
                    aud = rep.get("pano_audit") or {}
                    _set(job_id, svc, status="done", stage="done", finished_at=now_iso(),
                         detail=_summary_detail(latest), error=None,
                         primary=((latest.get("location") or {}).get("primary") or {}).get("display_name"),
                         candidates_checked=aud.get("checked_count") or 0,
                         candidates_count=len((latest.get("location") or {}).get("candidates") or []))
                    try:
                        from . import trace
                        trace.append_to(job_id, svc, "automation", "Автопилот завершён", _summary_detail(latest))
                    except Exception:
                        pass
        except Exception as exc:
            log.exception("autopilot failed for %s", job_id)
            _set(job_id, svc, status="error", stage="error", finished_at=now_iso(),
                 detail=f"Автопилот не завершился: {str(exc)[:280]}", error=str(exc)[:300])
            try:
                from . import trace
                trace.append_to(job_id, svc, "automation", "Ошибка автопилота", str(exc)[:500])
            except Exception:
                pass
        with _lock:
            trig = _pending.pop(job_id, None)
            if trig:
                trigger = trig
                continue
            _running.discard(job_id)
            return
