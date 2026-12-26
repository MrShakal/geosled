"""v1.8: automatic blind panorama audit of every shortlisted candidate.

Each candidate is compared with several nearby street panoramas. Verdicts are
cached per (candidate, panorama); a panorama judged for one address is never
reused as the verdict for another candidate. A strong blind match promotes a
candidate, while a full mismatch lowers it. No manual action is required.
"""
from __future__ import annotations

import time
from typing import Callable

from . import ai, panorama as pano_module
from .evidence_skills import attach_confidence_fields, panorama_match_quality
from .explore import Explorer
from .hints import candidate_key, ensure_user_state
from .util import now_iso

_QUALITY_RANK = {"strong": 4, "plausible": 3, "weak": 2, "unknown": 1, "mismatch": 0}


def audit_state(
    job_id: str,
    svc,
    *,
    state: dict | None = None,
    max_candidates: int = 8,
    max_points: int = 3,
    radius_m: float = 230.0,
    stop_on_strong: bool = True,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """Scan nearby panoramas for candidates and update scores/primary in state.

    The caller (AutoPilot) persists state. ``Explorer._nearby_pano_scan`` uses
    per-candidate caches and accepts an explicit skip for the night-height
    Overpass substep so daytime photos do not trigger extra network calls.
    """
    if state is None:
        state = svc.store.get(job_id) or {}
    ensure_user_state(state)
    explorer = Explorer(svc)
    loc = state.setdefault("location", {})
    candidates = [c for c in (loc.get("candidates") or []) if isinstance(c, dict) and c.get("lat") is not None]
    # Confirmed candidate stays first; all others audited by their current rank.
    confirmed = (state.get("feedback") or {}).get("user_confirmed")
    confirmed_key = candidate_key(confirmed) if isinstance(confirmed, dict) else None
    if confirmed_key:
        candidates.sort(key=lambda c: (0 if candidate_key(c) == confirmed_key else 1, -int(c.get("score") or 0)))
    else:
        candidates.sort(key=lambda c: -int(c.get("score") or 0))
    audited = candidates[:max(1, int(max_candidates))]
    results = []
    processed = []
    for idx, cand in enumerate(audited):
        if confirmed_key and candidate_key(cand) == confirmed_key:
            results.append({"candidate": cand.get("display_name"), "skipped": "user_confirmed"})
            processed.append(cand)
            continue
        started = time.monotonic()
        if progress:
            try:
                progress({"index": idx + 1, "total": len(audited), "candidate": str(cand.get("display_name") or "")[:130],
                          "stage": "panoramas"})
            except Exception:
                pass
        try:
            # Reuse stored scan for this exact candidate only if it was created
            # by this audit version and already has per-candidate pano verdicts.
            ckey = candidate_key(cand)
            old_check = (state.get("pano_checks") or {}).get(ckey) or {}
            if old_check.get("audit_version") == 2 and old_check.get("scan"):
                scan = {
                    "available": bool(old_check.get("pano_key")), "quality": old_check.get("best_quality") or old_check.get("quality"),
                    "pano_key": old_check.get("pano_key"), "ai_match": old_check.get("ai_match"),
                    "distance_m": old_check.get("distance_m"), "checked": old_check.get("scan"),
                }
                cached_scan = True
            else:
                scan = explorer._nearby_pano_scan(state, job_id, cand, compare=True,
                                                  max_points=max_points, include_night=False)
                cached_scan = False
            checked = scan.get("checked") or []
            best = scan.get("ai_match") or {}
            quality = scan.get("quality") or panorama_match_quality(best)
            old_score = int(cand.get("score") or 0)
            valid_best = bool(best and best.get("parse_ok") is not False and (best.get("score") is not None))
            pair_count = len((state.get("pano_checks", {}).get(ckey, {}).get("matches_by_pano") or {}))
            cand["pano_id"] = scan.get("pano_key") or cand.get("pano_id")
            cand["pano_distance_m"] = scan.get("distance_m")
            cand["pano_quality"] = quality
            cand["pano_match"] = best or None
            cand["pano_best_score"] = best.get("score") if best else None
            cand["pano_checked_at"] = now_iso()
            cand["pano_checked_count"] = len([x for x in checked if x.get("score") is not None])
            cand["pano_scan_total"] = len(checked)
            if not scan.get("available"):
                status = "no_panorama"
                cand["pano_verified"] = None
                cand.pop("pano_mismatch", None)
            elif quality == "strong":
                status = "strong_match"
                # Blind multi-frame match is the strongest available evidence.
                pscore = int(best.get("score") or 0)
                cand["score"] = max(old_score, min(97, 86 + max(0, (pscore - 70) // 4)))
                cand["pano_verified"] = True
                cand.pop("pano_mismatch", None)
            elif quality == "plausible":
                status = "plausible"
                cand["score"] = max(old_score, 82)
                cand["pano_verified"] = True
                cand.pop("pano_mismatch", None)
            elif quality == "mismatch":
                status = "mismatch"
                cand["score"] = min(old_score, 55)
                cand["pano_verified"] = False
                cand["pano_mismatch"] = True
            else:
                status = "unclear"
                cand["pano_verified"] = None
                cand.pop("pano_mismatch", None)
            # Record a concise evidence line for UI.
            ev = [str(x) for x in (cand.get("evidence") or []) if not str(x).startswith("Панорамная проверка:")]
            if status == "strong_match":
                ev.append(f"Панорамная проверка: сильное совпадение {best.get('score')}% — {str(best.get('summary') or '')[:180]}")
            elif status == "plausible":
                ev.append(f"Панорамная проверка: частичное совпадение {best.get('score')}%")
            elif status == "mismatch":
                ev.append(f"Панорамная проверка: не совпало ({best.get('score') if best else '—'}%) — {str(best.get('summary') or '')[:160]}")
            elif status == "no_panorama":
                ev.append("Панорамная проверка: уличной панорамы рядом не найдено.")
            cand["evidence"] = ev
            chk = state.setdefault("pano_checks", {}).setdefault(ckey, {})
            chk["audit_version"] = 2
            chk["checked_at"] = chk.get("checked_at") or now_iso()
            chk["best_quality"] = quality
            chk["pano_key"] = scan.get("pano_key")
            chk["ai_match"] = best or None
            chk["distance_m"] = scan.get("distance_m")
            results.append({"candidate": cand.get("display_name"), "key": ckey, "quality": quality,
                            "status": status, "score_before": old_score, "score_after": cand.get("score"),
                            "best_score": best.get("score") if best else None, "checked": len(checked),
                            "pano_key": scan.get("pano_key"), "cached_scan": cached_scan,
                            "seconds": round(time.monotonic() - started, 1)})
            processed.append(cand)
            try:
                from . import trace
                names = [f"{x.get('name') or 'панорама'} {x.get('distance_m')}м={x.get('score')}%" for x in checked]
                trace.append(state, "panorama", f"Панорамная сверка: {str(cand.get('display_name') or '')[:130]}",
                             f"Проверено панорам: {len(checked)}. " + ("; ".join(names) if names else "нет данных") +
                             f". Вердикт: {quality}; балл {old_score} → {cand.get('score')}.",
                             {"quality": quality, "best": best.get("score") if best else None,
                              "panoramas": names[:4]})
                if quality == "strong" and stop_on_strong:
                    trace.append(state, "panorama", "Найдено сильное совпадение — аудит остановлен",
                                 f"Кандидат «{str(cand.get('display_name') or '')[:150]}» подтверждён панорамой {best.get('score')}%; "
                                 "оставшиеся непроверенные варианты не показываются как ответ.")
            except Exception:
                pass
            if quality == "strong" and stop_on_strong:
                break
        except Exception as exc:
            results.append({"candidate": cand.get("display_name"), "quality": "error", "error": str(exc)[:240]})
            cand["pano_verified"] = None
            cand["pano_quality"] = "error"
            processed.append(cand)
    # Sort automatically: confirmed first; otherwise score desc, verified strong
    # first on ties. Keep all audited candidates plus any remaining active ones.
    def sort_key(c: dict):
        is_conf = 0 if confirmed_key and candidate_key(c) == confirmed_key else 1
        return (is_conf, -int(c.get("score") or 0), -_QUALITY_RANK.get(str(c.get("pano_quality") or "unknown"), 0))
    # Only candidates actually included in this panorama audit remain in the
    # active location list. Unaudited extras stay in `discovered` history but
    # are not presented as verified alternatives.
    audited_keys = {candidate_key(c) for c in processed}
    verified = [c for c in candidates if candidate_key(c) in audited_keys and
                (c.get("pano_verified") is True or (confirmed_key and candidate_key(c) == confirmed_key))]
    loc["candidates"] = sorted(verified, key=sort_key)
    if loc["candidates"]:
        loc["primary"] = loc["candidates"][0]
        loc["status"] = "done"
        loc["hint_error"] = None
    else:
        # A panorama mismatch is not an answer. It is better to say "место не
        # установлено" than to leave a refuted geocoder candidate as primary.
        loc["primary"] = None
        loc["status"] = "not_found"
        loc["hint_error"] = None
        loc["message"] = "Панорамная сверка не подтвердила ни одного кандидата. Нужны более точные признаки или городская подсказка."
        try:
            from . import trace
            trace.append(state, "decision", "Надёжный ответ не найден",
                         "Все проверенные панорамы не подтвердили сцену; кандидаты с несовпадением скрыты как ответ.")
        except Exception:
            pass
    attach_confidence_fields(loc)
    summary = {"status": "done", "checked_count": len(processed), "shortlisted": len(audited),
               "stopped_early": len(processed) < len(audited), "generated_at": now_iso(),
               "audited_keys": sorted(audited_keys), "results": results,
               "primary": (loc.get("primary") or {}).get("display_name")}
    state["pano_audit"] = summary
    return summary
