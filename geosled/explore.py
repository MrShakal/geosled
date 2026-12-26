"""Iterative candidate discovery: local AI + Yandex Maps + OSM + Yandex Panoramas.

The automatic resolver in location.py is deterministic. This module adds the
"keep searching after a wrong answer" loop:

1. The local vision model describes the photo and proposes search queries.
2. Queries are geocoded and (when useful) looked up in Yandex Maps.
3. If a city is known, named OSM landmarks of relevant categories are added.
4. The best new candidates are compared with the nearest Yandex panorama by
   the vision model; panorama photos are stored locally.

Everything is stored in result.json: discovered candidates, AI analysis,
panoramas, panorama checks and search round bookkeeping.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from . import ai as ai_module
from . import panorama as pano_module
from .hints import (HintLocator, _all_tokens_match, _empty_address, _fields_from_osm,
                    _haversine_m, _norm, _plain_display, _tokens, candidate_key,
                    ensure_user_state)
from .evidence_skills import (candidate_confidence_label, osm_building_matches_view,
                              panorama_match_quality, yandex_card_to_candidate)
from .tools import GeoTools
from .util import clean_text, now_iso

MAX_ROUNDS = 12
MAX_DISCOVERED = 40

PRESET_PATTERNS = [
    ("worship", r"церк|храм|собор|часовн|православ|купол|крест|монастыр"),
    ("landmark", r"памятник|монумент|стел|мемориал|обелиск|скульптур|архитектур|достопримечат|инсталляц|арт[- ]?объект"),
    ("education", r"школ|лицей|гимназ|детск\w*\s+сад|библиотек|институт|университет|колледж"),
    ("shop", r"торгов|тц\b|магазин|супермаркет|рынок|кафе|ресторан|аптек|азс|заправк|автосалон|автосервис|автомойк"),
    ("transport", r"остановк|автобус|вокзал|станц|парковк"),
    ("rail", r"железн|ж/д|\bжд\b|поезд|платформ|рельс"),
    ("bridge", r"мост|путепровод|эстакад"),
    ("tower", r"вышк|мачта|телеком|антенн"),
    ("power", r"лэп|опор|лини\w*\s+электр|подстанц"),
    ("water", r"водо[её]м|пруд|озер|река|набережн|фонтан|водонапор"),
    ("industrial", r"промзон|завод|труб|котельн|фабрик|склад"),
]

# Words that describe a *type* of place rather than name it. A geocoder will
# happily return a bar called «Флаги» for a query «сквер с флагами», so generic
# descriptive queries are not sent to the geocoder at all: those are handled by
# the Overpass landmark search around the known city instead.
GENERIC_QUERY_TOKENS = {
    "область", "район", "округ", "город", "поселок", "деревня", "село", "микрорайон",
    "улица", "проспект", "переулок", "шоссе", "бульвар", "набережная", "площадь", "проезд",
    "россия", "российский", "церковь", "храм", "собор", "часовня", "монастырь",
    "памятник", "монумент", "стела", "мемориал", "обелиск", "скульптура", "инсталляция",
    "арка", "сквер", "парк", "парковая", "зона", "флаги", "флагами", "флаг", "знамя",
    "дома", "здание", "жилые", "жилой", "лес", "лесная", "деревья", "дорога", "дороге",
    "автомобиль", "машина", "прицеп", "белый", "золотой", "купол", "новый", "старый", "большой",
    "победы", "победа", "животные", "люди", "день", "утро", "вечер", "зима", "весна", "лето", "осень",
}


def _query_info_tokens(query: str, city: str, region: str, country: str) -> list[str]:
    geo = _tokens(" ".join(x for x in (city, region, country) if x))
    out = []
    for t in _tokens(query):
        if t in GENERIC_QUERY_TOKENS:
            continue
        if t.isdigit() and len(t) < 4:
            continue
        if t in geo or any(len(g) >= 4 and (t[:5] == g[:5]) for g in geo):
            continue
        if t not in out:
            out.append(t)
    return out


def _query_candidate_match(candidate: dict, info: list[str]) -> bool:
    if not info:
        return False
    text = _norm(" ".join(str(x or "") for x in (candidate.get("display_name"), candidate.get("poi_name"),
                                                 candidate.get("source"))))
    def _has(t: str) -> bool:
        return (t[:5] if len(t) >= 5 else t) in text
    matched = [t for t in info if _has(t)]
    if len(info) >= 2:
        return len(matched) >= min(2, len(info))
    return len(info[0]) >= 6 and bool(matched)


class Explorer:
    def __init__(self, service):
        self.svc = service
        self.store = service.store
        self.resolver = service.resolver
        self.locator: HintLocator = service.hint_locator
        self.geo = service.geo
        self.tools = GeoTools()

    # ------------------------------------------------------------------ helpers
    def _city_info(self, state: dict) -> tuple[dict, str, str, str, dict | None]:
        hints = state["hints"]
        city = clean_text(hints.get("city") or "", 120).strip()
        region = clean_text(hints.get("region") or "", 160).strip()
        clue = clean_text(hints.get("clue") or "", 300).strip()
        if clue and not city and not region:
            hits = self.resolver.find_cities(clue, capitalized_only=False, min_population=10000)
            if len(hits) == 1:
                city = hits[0]["form"]
        anchor = None
        if city or region:
            try:
                anchor = self.locator._hint_anchor(hints, city, region)
            except Exception:
                anchor = None
        return hints, city, region, clue, anchor

    def _accept(self, state: dict, c: dict, city: str, region: str, hint_anchor: dict | None) -> bool:
        hints = state["hints"]
        if city or region or hints.get("country"):
            try:
                return self.locator._matches_hint(c, hints, city, region, hints.get("country") or "", hint_anchor)
            except Exception:
                return True
        return True

    def _add(self, state: dict, c: dict, city: str, region: str, anchor: dict | None) -> bool:
        if not isinstance(c, dict) or c.get("lat") is None or c.get("lon") is None:
            return False
        if not self._accept(state, c, city, region, anchor):
            return False
        key = candidate_key(c)
        if not key:
            return False
        rejected = {candidate_key(x) for x in state["feedback"].get("rejected", [])}
        if key in rejected:
            return False
        existing = state["discovered"]
        for old in existing:
            if candidate_key(old) == key:
                return False
            if _norm(old.get("display_name")) == _norm(c.get("display_name")):
                return False
        c.setdefault("evidence", [])
        c.setdefault("sources", [])
        c["discovered_at"] = now_iso()
        existing.append(c)
        if len(existing) > MAX_DISCOVERED:
            del existing[:-MAX_DISCOVERED]
        return True

    def _candidate_from_geo(self, res: dict, score: float, evidence: list[str], sources: list[str],
                            *, city: str = "", source_label: str = "ИИ-поиск · геокодер") -> dict:
        c = self.locator._candidate_from_geo(
            res, score, evidence, sources, city_hint=city, hint_matched=bool(city),
            source_label=source_label,
        )
        return c

    def _presets_for(self, state: dict, analysis: dict | None) -> list[str]:
        bits = []
        if analysis:
            bits += [str(x) for x in (analysis.get("clues") or [])]
            bits += [str(x) for x in (analysis.get("signs") or [])]
            bits += [str(x) for x in (analysis.get("search_queries") or [])]
            bits.append(str(analysis.get("summary") or ""))
            for g in analysis.get("place_guesses") or []:
                bits += [str(g.get("place") or ""), str(g.get("why") or "")]
        bits += [str(x.get("text") or "") for x in ((state.get("ocr") or {}).get("lines") or [])[:20]]
        bits.append(str((state.get("hints") or {}).get("clue") or ""))
        text = " ".join(bits).lower()
        out = []
        for preset, pattern in PRESET_PATTERNS:
            if re.search(pattern, text, flags=re.IGNORECASE):
                out.append(preset)
        return out

    def _osm_candidates(self, state: dict, preset: str, anchor: dict, city: str, region: str,
                        analysis: dict | None, limit: int = 8) -> list[dict]:
        out = []
        try:
            res = self.tools.overpass(float(anchor["lat"]), float(anchor["lon"]), 3200, preset, limit=40)
        except Exception:
            return out
        clue_text = ""
        if analysis:
            clue_text = str(analysis.get("summary") or "")[:140]
        ai_bits = []
        if analysis:
            ai_bits = [str(x)[:120] for x in (analysis.get("clues") or [])[:2]]
        for o in res.get("results") or []:
            name = clean_text(o.get("name") or "", 160)
            if not name or name == "Объект OSM":
                continue
            # Skip bare address objects and unnamed buildings.
            if (re.match(r"^(?:улица|проспект|переулок|шоссе|бульвар|набережная|площадь|проезд|деревня|посёлок|село)\b",
                         name, flags=re.IGNORECASE)
                    or re.match(r"^.*(?:улица|проспект|переулок|шоссе|бульвар|набережная|площадь|проезд)\b.*,\s*\d",
                                name, flags=re.IGNORECASE)):
                continue
            tags = o.get("tags") or {}
            anchor_addr = anchor.get("address") or {}
            a = _empty_address()
            a["country"] = "Россия"
            # Prefer the region/city of the actual Overpass anchor. Filling
            # these from the user's hint would turn Калязин into «Ленинградская
            # область» and hide a contradiction.
            a["region"] = clean_text(tags.get("addr:state") or anchor_addr.get("region") or region or "", 160)
            a["city"] = clean_text(tags.get("addr:city") or anchor_addr.get("city") or city or "", 120)
            a["street"] = clean_text(tags.get("addr:street") or "", 160)
            a["house"] = clean_text(tags.get("addr:housenumber") or "", 40)
            precision = "house" if (a["street"] and a["house"]) else "street" if a["street"] else "city"
            disp = f"{name}, {_plain_display(a)}" if _plain_display(a) else f"{name} ({o.get('category')})"
            c = {
                "id": f"ai:osm:{preset}:{o.get('id')}",
                "lat": float(o["lat"]), "lon": float(o["lon"]), "address": a,
                "display_name": clean_text(disp, 420), "precision": precision,
                "source": f"OpenStreetMap · ИИ-ориентир ({preset})",
                "score": 82, "confidence": "medium",
                "evidence": ai_bits + [f"OpenStreetMap: {name} — {o.get('category')}"],
                "sources": ["ИИ-анализ", "OpenStreetMap", "Подсказка пользователя"],
                "poi_name": name, "hint_matched": True,
            }
            if not any(candidate_key(x) == candidate_key(c) for x in out):
                out.append(c)
            if len(out) >= limit:
                break
        return out

    # -------------------------------------------------------------- panorama
    def _attach_pano(self, state: dict, job_id: str, candidate: dict, *, compare: bool = True) -> dict:
        """Capture nearest Yandex panorama and optionally compare it with the photo."""
        lat, lon = candidate.get("lat"), candidate.get("lon")
        if lat is None or lon is None:
            return {"available": False, "reason": "no_coords"}
        job_dir = self.store.job_dir(job_id)
        try:
            pano = pano_module.capture(job_dir, float(lat), float(lon))
        except Exception as exc:
            return {"available": False, "reason": "error", "message": str(exc)[:300]}
        if not pano.get("available"):
            return pano
        key = pano["key"]
        pstate = state["panoramas"].setdefault(key, {})
        for k, v in pano.items():
            if k not in ("fresh",):
                pstate[k] = v
        ckey = candidate_key(candidate)
        checks = state["pano_checks"].setdefault(ckey, {})
        checks.update({"pano_key": key, "distance_m": pano.get("distance_m"), "checked_at": now_iso()})
        state["panoramas"][key]["key"] = key
        # v1.8: comparison depends on the candidate too! A panorama previously
        # compared with a different candidate must not be reused wholesale.
        existing_match = checks.get("ai_match") if checks.get("pano_key") == key else None
        if compare and (
            not existing_match
            or not existing_match.get("summary")
            or existing_match.get("parse_ok") is False
        ):
            try:
                st = ai_module.status(autostart=True)
                if st.get("available"):
                    pimg = job_dir / pano["image_file"]
                    candidate["pano_id"] = key
                    match = ai_module.compare_panorama(job_dir, pimg, state, candidate, panorama_meta=pstate)
                    pstate["ai_match"] = match
                    checks["ai_match"] = match
                else:
                    pstate["ai_error"] = st.get("message") or "ИИ недоступен"
            except Exception as exc:
                pstate["ai_error"] = str(exc)[:300]
        if checks.get("pano_key") == key and checks.get("ai_match"):
            pstate["ai_match"] = checks["ai_match"]
        return {"available": True, "pano_key": key, "name": pano.get("name"),
                "distance_m": pano.get("distance_m"), "captured_at": pano.get("captured_at"),
                "ai_match": pstate.get("ai_match"), "ai_error": pstate.get("ai_error"),
                "page_url": pano.get("page_url")}

    def _apply_pano_fields(self, state: dict, loc: dict) -> None:
        checks = state.get("pano_checks") or {}
        for c in loc.get("candidates") or []:
            pc = checks.get(candidate_key(c))
            if not pc:
                continue
            c["pano_id"] = pc.get("pano_key")
            c["pano_distance_m"] = pc.get("distance_m")
            c["pano_match"] = pc.get("ai_match")

    def _nearby_pano_scan(self, state: dict, job_id: str, cand: dict, *, compare: bool = True,
                          max_points: int = 6, include_night: bool = True) -> dict:
        """v1.5: compare a candidate with several nearby panoramas.

        A single nearest panorama can be from another street/yard and produce a
        false mismatch even for a correct building. We sample up to 6 unique
        panorama IDs around the candidate (within ~220 m) and keep the best
        vision match; the result records every checked panorama.
        """
        lat, lon = float(cand["lat"]), float(cand["lon"])
        try:
            metas = pano_module.search_nearby(lat, lon, radius_m=230, max_points=max_points)
        except Exception as exc:
            return {"available": False, "reason": "scan_error", "message": str(exc)[:240], "checked": []}
        if not metas:
            empty_res = {"available": False, "reason": "no_panorama", "message": "Рядом с точкой нет уличных панорам.", "checked": []}
            if include_night:
                try:
                    empty_res["night_height"] = self._night_height_check(state, job_id, cand)
                except Exception:
                    pass
            return empty_res
        # Deterministic OSM height/playground clue for night upper-floor photos.
        night_height = {}
        if include_night:
            try:
                night_height = self._night_height_check(state, job_id, cand)
            except Exception:
                night_height = {}
        job_dir = self.store.job_dir(job_id)
        checked = []
        best = None
        best_quality = "unknown"
        ai_ok = bool(ai_module.status(autostart=True).get("available")) if compare else False
        ckey = candidate_key(cand)
        candidate_checks = state["pano_checks"].setdefault(ckey, {})
        # Per-candidate comparison cache. This replaces the old pano-wide
        # pstate["ai_match"] reuse, which could attribute one candidate's
        # panorama verdict to another house at the same street.
        matches_by_pano = candidate_checks.setdefault("matches_by_pano", {})
        candidate_checks["scan_started_at"] = now_iso()
        for idx, meta in enumerate(metas[:max_points]):
            try:
                st = pano_module.capture_meta(job_dir, meta)
            except Exception as exc:
                checked.append({"name": meta.get("name") or "Панорама", "error": str(exc)[:140],
                                "available": False, "distance_m": meta.get("distance_to_point_m")})
                continue
            if not st.get("available"):
                checked.append({"name": meta.get("name") or "Панорама", "error": st.get("message") or "нет файла",
                                "available": False, "distance_m": meta.get("distance_to_point_m")})
                continue
            key = st["key"]
            pstate = state["panoramas"].setdefault(key, {})
            for k, v in st.items():
                if k != "fresh":
                    pstate[k] = v
            pstate["key"] = key
            pstate["distance_to_point_m"] = meta.get("distance_to_point_m")
            # Compare only if this candidate was not yet compared with this
            # exact panorama. Verdicts for other candidates are irrelevant.
            match = matches_by_pano.get(key) if compare else None
            if compare and ai_ok and (not match or match.get("parse_ok") is False):
                try:
                    cand["pano_id"] = key
                    match = ai_module.compare_panorama(job_dir, job_dir / st["image_file"], state, cand, panorama_meta=pstate)
                    matches_by_pano[key] = match
                except Exception as exc:
                    pstate["ai_error"] = str(exc)[:260]
                    match = None
            if match:
                pstate["ai_match"] = match
                try:
                    ms = float(match.get("score") or 0)
                except (TypeError, ValueError):
                    ms = 0.0
                qual = panorama_match_quality(match)
                checked.append({
                    "pano_key": key, "name": pstate.get("name") or meta.get("name") or "Панорама",
                    "distance_m": meta.get("distance_to_point_m", pstate.get("distance_to_point_m")),
                    "captured_at": pstate.get("captured_at"), "score": ms,
                    "same_place": match.get("same_place"), "quality": qual,
                    "summary": str(match.get("summary") or "")[:500],
                    "matches": list(match.get("matches") or [])[:4],
                    "differences": list(match.get("differences") or [])[:4],
                })
                rank = {"strong": 3, "plausible": 2, "weak": 1, "unknown": 0, "mismatch": -1}.get(qual, 0)
                brank = {"strong": 3, "plausible": 2, "weak": 1, "unknown": 0, "mismatch": -1}.get(best_quality, 0)
                if best is None or rank > brank or (rank == brank and ms > float(best.get("score") or 0)):
                    best = {"pano_key": key, **match,
                            "distance_m": meta.get("distance_to_point_m", pstate.get("distance_to_point_m")),
                            "panorama_distance_m": meta.get("distance_to_point_m", pstate.get("distance_to_point_m")),
                            "quality": qual}
                    best_quality = qual
            else:
                checked.append({"pano_key": key, "name": pstate.get("name") or meta.get("name") or "Панорама",
                                "distance_m": meta.get("distance_to_point_m", pstate.get("distance_to_point_m")),
                                "captured_at": pstate.get("captured_at"), "same_place": None, "score": None,
                                "quality": "unknown", "summary": pstate.get("ai_error") or "Панорама загружена."})
        checks = candidate_checks
        checks["matches_by_pano"] = matches_by_pano
        if best is not None:
            # Contract expected by resolve(): pano_key + ai_match.
            checks["night_height"] = night_height
            checks["pano_key"] = best["pano_key"]
            checks["distance_m"] = best.get("distance_m")
            checks["ai_match"] = {k: v for k, v in best.items() if k not in ("pano_key", "distance_m", "quality")}
            checks["scan"] = checked
            checks["best_quality"] = best_quality
            checks["checked_at"] = now_iso()
            return {"available": True, "pano_key": best["pano_key"], "name": best.get("panorama_name") or "Панорама",
                    "distance_m": best.get("distance_m"), "captured_at": best.get("panorama_date"),
                    "ai_match": checks["ai_match"], "quality": best_quality, "checked": checked,
                    "night_height": night_height}
        return {"available": False, "reason": "no_comparable", "message": "На панорамах рядом нет ИИ-сравнения.", "checked": checked,
                "night_height": night_height}

    def _night_height_check(self, state: dict, job_id: str, cand: dict) -> dict:
        """Attach deterministic building-height/playground census to panorama scan.

        Runs only for photos the local model clearly describes as night/upper-floor.
        Uses the public Overpass plus OSM's building:levels tags. This is a
        supporting clue, not proof of camera point: a panorama from street level
        can be mismatched for a photo taken from a flat in the same block.
        """
        analysis = (state.get("ai") or {}).get("analysis") or {}
        clues = " ".join([str(analysis.get("summary") or "")] + [str(x) for x in (analysis.get("clues") or [])]).lower()
        if not any(w in clues for w in ("ноч", "высот", "верхн", "этаж", "балкон", "вид из окна", "с высоты", "многоэтаж")):
            return {"checked": False, "reason": "not_upper_floor_scene"}
        try:
            tool = self.tools
            r = tool.overpass(float(cand["lat"]), float(cand["lon"]), 1000, "buildings", limit=120)
        except Exception as exc:
            return {"checked": False, "reason": "overpass_error", "message": str(exc)[:220]}
        els = r.get("results") or []
        # Rebuild raw-like objects from GeoTools result shape (lat/lon + tags)
        bld = []
        for b in els:
            tg = b.get("tags") or {}
            if not (tg.get("building") or tg.get("leisure") == "playground"):
                continue
            bld.append({"lat": b.get("lat"), "lon": b.get("lon"), "tags": tg, "name": b.get("name")})
        from .evidence_skills import osm_building_matches_view
        view = osm_building_matches_view(cand, bld, radius_m=340.0, min_levels=5)
        # Count playgrounds nearby from same Overpass payload.
        play = []
        for b in bld:
            tg = b.get("tags") or {}
            if tg.get("leisure") != "playground":
                continue
            try:
                d = _haversine_m(float(cand["lat"]), float(cand["lon"]), float(b["lat"]), float(b["lon"]))
            except Exception:
                continue
            if d <= 340:
                play.append({"distance_m": round(d, 1), "name": b.get("name") or "детская площадка"})
        play.sort(key=lambda x: x["distance_m"])
        view = dict(view)
        view["playgrounds"] = play[:4]
        view["playground_count"] = len(play)
        view["source"] = "OpenStreetMap · Overpass (здания, building:levels, playground)"
        view["cached"] = bool(r.get("cached"))
        evidence = list(view.get("evidence") or [])
        if play:
            evidence.append(f"OSM: детская площадка в {int(round(play[0]['distance_m']))} м от точки")
        view["evidence"] = evidence
        checks = state.setdefault("location_checks", {})
        checks[candidate_key(cand)] = {"night_height": view, "checked_at": now_iso()}
        return view

    def _pick_pano_targets(self, state: dict, loc: dict, limit: int = 1) -> list[dict]:
        checks = state.get("pano_checks") or {}
        out = []
        for c in loc.get("candidates") or []:
            if candidate_key(c) in checks:
                continue
            if c.get("precision") not in ("house", "street"):
                continue
            if c.get("is_gps"):
                continue
            out.append(c)
            if len(out) >= limit:
                break
        return out

    def check_candidate_panorama(self, job_id: str, candidate_ref: dict | None = None,
                                 *, compare: bool = True) -> tuple[dict | None, dict]:
        state = self.store.get(job_id)
        if not state:
            return None, {"available": False, "reason": "no_job"}
        ensure_user_state(state)
        loc = state.get("location") or {}
        cand = None
        if candidate_ref:
            cid = str(candidate_ref.get("id") or "")
            lat, lon = candidate_ref.get("lat"), candidate_ref.get("lon")
            for c in loc.get("candidates") or []:
                if cid and c.get("id") == cid:
                    cand = c
                    break
                if lat is not None and lon is not None and candidate_key(c) == candidate_key({"lat": lat, "lon": lon}):
                    cand = c
                    break
        if cand is None:
            cand = loc.get("primary")
        if cand is None:
            return state, {"available": False, "reason": "no_candidate"}
        res = self._attach_pano(state, job_id, cand, compare=compare)
        if res.get("available"):
            # Re-resolve to apply panorama fields and any AI-match score boost.
            loc2 = self.locator.resolve(state, use_poi=False)
            state["location"] = loc2
            self._apply_pano_fields(state, loc2)
        def save(s: dict) -> None:
            ensure_user_state(s)
            for key in ("panoramas", "pano_checks"):
                s[key] = state[key]
            s["location"] = state.get("location") or loc
            s["feedback"] = state["feedback"]
        state = self.store.mutate(job_id, save)
        return state, res

    # ------------------------------------------------------------------- round
    def search_queries(self, job_id: str, queries: list[str], *, label: str = "ИИ-чат") -> dict | None:
        """Run ad-hoc search queries proposed by the chat model and add candidates."""
        state = self.store.get(job_id)
        if not state:
            return None
        ensure_user_state(state)
        fb = state["feedback"]
        if fb.get("user_confirmed"):
            return state
        hints, city, region, clue, anchor = self._city_info(state)
        country = clean_text(hints.get("country") or "", 80)
        tried = list(fb.get("tried_queries") or [])
        tried_set = set(tried)
        added = 0
        used = []
        for raw_q in (queries or [])[:4]:
            q = clean_text(raw_q, 180)
            if len(q) < 3:
                continue
            info_tokens = _query_info_tokens(q, city, region, country)
            if not info_tokens:
                continue
            used.append(q)
            if q.lower() not in tried_set:
                tried_set.add(q.lower())
                tried.append(q.lower())
            got = False
            for res in self.locator._search_geo(q, 4)[:3]:
                c = self._candidate_from_geo(
                    res, 86.0, [f"{label}: «{q}»", "Результат геокодера по запросу ИИ"],
                    ["ИИ-анализ", "OpenStreetMap/геокодер"], city=city,
                    source_label="OpenStreetMap · запрос из ИИ-чата")
                if not _query_candidate_match(c, info_tokens):
                    continue
                if self._add(state, c, city, region, anchor):
                    added += 1
                    got = True
            if got:
                continue
            key = "ym:" + q.lower()
            if key in tried_set:
                continue
            tried_set.add(key)
            tried.append(key)
            try:
                poi = self.locator._lookup_yandex(q)
            except Exception:
                poi = None
            if isinstance(poi, dict) and poi.get("status") == "done":
                c = self.locator._candidate_from_poi(
                    poi, query=q, city_hint=city, region_hint=region, score=88.0,
                    evidence=[f"{label}: «{q}»"], sources=["ИИ-анализ", "Яндекс.Карты"],
                    source_label="Яндекс.Карты · запрос из ИИ-чата")
                if c:
                    c["hint_matched"] = bool(city or region)
                    if _query_candidate_match(c, info_tokens) and self._add(state, c, city, region, anchor):
                        added += 1
        loc = self.locator.resolve(state, use_poi=False)
        fb["tried_queries"] = tried[-80:]
        fb["search_status"] = "found" if added else "paused"
        if added:
            fb["search_message"] = f"{label}: добавлено новых версий — {added}. Проверьте карточки на вкладке «Место»."
        else:
            fb["search_message"] = f"{label}: по запросам {', '.join('«'+q+'»' for q in used[:3])} новых версий не найдено."
        state["location"] = loc
        def save(s: dict) -> None:
            ensure_user_state(s)
            s["location"] = loc
            s["discovered"] = state["discovered"]
            s["feedback"] = fb
            s["ai"] = state["ai"]
        return self.store.mutate(job_id, save)

    def run_round(self, job_id: str, trigger: str = "more") -> dict | None:
        state = self.store.get(job_id)
        if not state:
            return None
        ensure_user_state(state)
        fb = state["feedback"]
        hints = state["hints"]
        if fb.get("user_confirmed"):
            fb["search_status"] = "confirmed"
            fb["search_message"] = "Вы подтвердили версию — поиск остановлен."
            return self.store.mutate(job_id, lambda s: s.update({"feedback": fb}))
        round_no = int(fb.get("search_round") or 0)
        if round_no >= MAX_ROUNDS:
            fb["search_status"] = "exhausted"
            fb["search_message"] = "Все доступные стратегии поиска испробованы. Уточните подсказку или спросите ИИ в чате."
            return self.store.mutate(job_id, lambda s: s.update({"feedback": fb}))

        job_dir = self.store.job_dir(job_id)
        hints, city, region, clue, anchor = self._city_info(state)
        country = clean_text(hints.get("country") or "", 80)
        tried = list(fb.get("tried_queries") or [])
        tried_set = set(tried)
        ai_state = state["ai"]
        ai_st = ai_module.status(autostart=True)
        ai_ok = bool(ai_st.get("available"))
        analysis = ai_state.get("analysis") if isinstance(ai_state.get("analysis"), dict) else None
        notes: list[str] = []
        added = 0
        errors: list[str] = []
        conflict_notes: list[str] = []

        # 1) Local vision analysis (once; cached in the job).
        if ai_ok and analysis is None:
            try:
                analysis = ai_module.analyze_photo(job_dir, state)
                ai_state["analysis"] = analysis
                ai_state["error"] = None
                ai_state["analyzed_at"] = analysis.get("analyzed_at")
                notes.append("ИИ разобрал фото и предложил зацепки")
            except Exception as exc:
                ai_state["error"] = str(exc)[:400]
                errors.append(str(exc)[:160])
                analysis = None
        # If hints imply a city, or AI guessed a city inside the hinted region,
        # use it as an Overpass anchor for named landmarks.
        osm_anchor = anchor if (anchor and anchor.get("precision") == "city") else None
        if osm_anchor is None and analysis and region and not city:
            for guess in (analysis.get("place_guesses") or [])[:4]:
                gcity = clean_text(guess.get("city") or "", 120)
                if not gcity:
                    continue
                hits = self.resolver.find_cities(gcity, capitalized_only=False, min_population=1000)
                if not hits:
                    continue
                rec = self.resolver._city_by_label.get(hits[0]["label"])
                if not rec:
                    continue
                cand_anchor = self.resolver._city_candidate(
                    rec, 60, [f"Город, предложенный ИИ: «{gcity}»"], ["ИИ-анализ"])
                if self.locator._matches_hint(cand_anchor, hints, "", region, country, anchor):
                    osm_anchor = cand_anchor
                    # Add city hypothesis as a candidate too.
                    cand_anchor["hint_matched"] = True
                    if self._add(state, cand_anchor, city, region, anchor):
                        added += 1
                    break
                else:
                    conflict_notes.append(
                        f"ИИ предполагает «{gcity}» ({cand_anchor.get('display_name', '')[:120]}), "
                        "но это противоречит вашей подсказке региона/города.")

        # 2) AI search queries / hypotheses. Also fall back to OCR cues if the
        # model is unavailable.
        queries: list[str] = []
        if analysis:
            queries += [clean_text(q, 160) for q in (analysis.get("search_queries") or []) if clean_text(q, 160)]
            for guess in (analysis.get("place_guesses") or [])[:2]:
                parts = [clean_text(guess.get(k) or "", 100) for k in ("place", "city", "region")]
                q = ", ".join(x for x in parts if x)
                if q and q not in queries:
                    queries.append(q)
        else:
            cues = self.locator._poi_cues(state)
            suffix = city or region
            for cue in cues[:2]:
                q = f"{cue} {suffix}".strip()
                if q:
                    queries.append(q)
            if clue:
                queries.append(clue)
        queries = list(dict.fromkeys(queries))
        pending = [q for q in queries if q.lower() not in tried_set][:6]
        new_from_query: dict[str, bool] = {}
        for q in pending[:4]:
            tried_set.add(q.lower())
            tried.append(q.lower())
            info_tokens = _query_info_tokens(q, city, region, country)
            if not info_tokens:
                # Descriptive/generic query — do not let a geocoder return a
                # random object that happens to contain a common word.
                new_from_query[q] = False
                continue
            ev = [f"ИИ-поиск: «{q}»" if analysis else f"Поиск по зацепке: «{q}»"]
            srcs = ["ИИ-анализ", "OpenStreetMap/геокодер"] if analysis else ["OCR", "OpenStreetMap/геокодер"]
            got = False
            for res in self.locator._search_geo(q, 4)[:3]:
                c = self._candidate_from_geo(res, 84.0, ev, srcs, city=city)
                if not _query_candidate_match(c, info_tokens):
                    continue
                if self._add(state, c, city, region, anchor):
                    added += 1
                    got = True
            new_from_query[q] = got
        # 2b) v1.5: one Yandex Maps LIST query (public rendered search) for the
        # leading specific query. It returns named monuments/playgrounds/complexes
        # with exact coordinates, not only a single redirected POI or Nominatim.
        list_done = False
        list_records: list[dict] = []
        for q in pending[:4]:
            if list_done:
                break
            if not _query_info_tokens(q, city, region, country):
                continue
            list_key = "ymlist:" + q.lower()
            if list_key in tried_set:
                continue
            q_toks = _query_info_tokens(q, city, region, country)
            generic_prefixes = ("детск", "площад", "парков", "мемор", "памят", "жил", "комплекс",
                                "этаж", "дом", "здани", "ночн", "пейзаж", "городск", "фото", "высот",
                                "вид", "лето", "весн", "парк", "улиц", "росси", "флаги", "флаг")
            specific_terms = [t for t in q_toks if len(t) >= 6 and t not in GENERIC_QUERY_TOKENS
                              and not any(t.startswith(g) for g in generic_prefixes)]
            if not specific_terms:
                continue
            # Keep specific_terms visible to the result loop below even when
            # no exact-name Yandex hit is found.
            list_done = True
            tried_set.add(list_key)
            tried.append(list_key)
            try:
                from .webintel import run_yandex_maps_list
                lst = run_yandex_maps_list(q, timeout=50, limit=24)
            except Exception:
                lst = None
            if isinstance(lst, dict) and lst.get("status") == "done":
                for card in (lst.get("items") or [])[:24]:
                    try:
                        c = yandex_card_to_candidate(card, q, city, region, anchor)
                    except Exception:
                        continue
                    # A query can return unrelated or off-region objects. Keep
                    # those that match the distinctive query tokens and the
                    # user's region/city constraints.
                    list_records.append(c)
                # Filter parsed list candidates by distinctive query terms in
                # the title/category (never by city or address alone).
                for c in list_records:
                    name_bits = _norm(str(c.get("poi_name") or "") + " " + str(c.get("category") or ""))
                    matched = [t for t in specific_terms if (t[:5] if len(t) >= 5 else t) in name_bits
                               or (t.isdigit() and t in name_bits)]
                    if not matched:
                        continue
                    c["precision"] = "street" if c.get("address", {}).get("street") else "city"
                    c["reference_object"] = True
                    # Reference object (monument/playground) is not the camera
                    # point. Keep it as a checkable clue, never a confident
                    # primary address; geospatial evidence decides later.
                    c["score"] = 68 if city else 74
                    if self._add(state, c, city, region, anchor):
                        added += 1
                # Endpoint can return "done" with several named results; the
                # first call per round is enough.
        # One Yandex Maps lookup per round when geocoding didn't resolve a query.
        ym_done = False
        for q in pending[:4]:
            if ym_done or new_from_query.get(q):
                continue
            key = "ym:" + q.lower()
            if key in tried_set:
                continue
            if not _query_info_tokens(q, city, region, country):
                continue
            tried_set.add(key)
            tried.append(key)
            ym_done = True
            try:
                poi = self.locator._lookup_yandex(q)
            except Exception:
                poi = None
            if isinstance(poi, dict) and poi.get("status") == "done":
                # Do not demand exact name tokens here: the query is a semantic
                # clue from the model; the hint filter below still applies.
                c = self.locator._candidate_from_poi(
                    poi, query=q, city_hint=city, region_hint=region, score=88.0,
                    evidence=[f"ИИ-поиск в Яндекс.Картах: «{q}»"] + ([f"ИИ: {str(analysis.get('summary') or '')[:140]}"] if analysis else []),
                    sources=["ИИ-анализ", "Яндекс.Карты"], source_label="Яндекс.Карты · ИИ-поиск")
                if c:
                    c["hint_matched"] = bool(city or region)
                    if _query_candidate_match(c, _query_info_tokens(q, city, region, country)) and self._add(state, c, city, region, anchor):
                        added += 1
            if not got:
                # Try the OSM name search for this query if Yandex didn't resolve.
                for res in self.locator._search_geo(q, 3)[:1]:
                    c = self._candidate_from_geo(res, 83.0, [f"Поиск по названию: «{q}»"],
                                                 ["ИИ-анализ", "OpenStreetMap"], city=city,
                                                 source_label="OpenStreetMap · ИИ-поиск")
                    if not _query_candidate_match(c, _query_info_tokens(q, city, region, country)):
                        continue
                    if self._add(state, c, city, region, anchor):
                        added += 1
            break
        # 3) Named OSM landmarks around a known city, using categories the
        # vision model mentioned (e.g. церковь, памятник, школа, ТЦ).
        if osm_anchor and (city or analysis):
            presets = self._presets_for(state, analysis)
            if not presets and analysis:
                presets = ["worship", "landmark"]
            ac_key = f"{float(osm_anchor['lat']):.4f},{float(osm_anchor['lon']):.4f}"
            done_presets = 0
            for preset in presets:
                if done_presets >= 2:
                    break
                okey = f"osm:{preset}:{ac_key}"
                if okey in tried_set:
                    continue
                tried_set.add(okey)
                tried.append(okey)
                done_presets += 1
                for c in self._osm_candidates(state, preset, osm_anchor, city, region, analysis, limit=8):
                    if self._add(state, c, city, region, anchor):
                        added += 1

        # 4) Merge everything, sort, and automatically compare the best new
        # precise candidate with its nearest Yandex panorama.
        loc = self.locator.resolve(state, use_poi=False)
        pano_targets = self._pick_pano_targets(state, loc, limit=1)
        pano_note = ""
        for cand in pano_targets:
            res = self._attach_pano(state, job_id, cand, compare=ai_ok)
            if res.get("available"):
                m = res.get("ai_match") or {}
                if m.get("summary"):
                    pano_note = f"; панорама «{res.get('name')}»: ИИ-сходство {m.get('score')}%"
                else:
                    pano_note = f"; найдена панорама «{res.get('name')}» ({res.get('distance_m')} м)"
                break
        loc = self.locator.resolve(state, use_poi=False)
        self._apply_pano_fields(state, loc)

        # 5) Bookkeeping and persistence.
        round_no += 1
        fb["search_round"] = round_no
        fb["tried_queries"] = tried[-80:]
        fb["search_status"] = "found" if added else "paused"
        if added:
            fb["search_message"] = (f"Раунд {round_no}: добавлено новых версий — {added}"
                                    + (f"; {pano_note.lstrip('; ')}" if pano_note else "")
                                    + ". Если ни одна не подходит — нажмите «Ответ неверный» или «Искать ещё»."
                                    )
        else:
            fb["search_message"] = ("Раунд " + str(round_no) + ": новых версий пока нет. "
                                    + ("Попробуйте уточнить город/улицу в подсказках или нажмите «Искать ещё»." if analysis else
                                       "Локальный ИИ недоступен; использованы обычные зацепки. Нажмите «Искать ещё» или уточните подсказку."))
        ai_state["last_error"] = (errors[0] if errors else None)
        if conflict_notes:
            fb["search_message"] = (fb.get("search_message") or "") + " " + " ".join(conflict_notes[:2])
        state["location"] = loc
        state["discovered"] = state["discovered"]
        state["feedback"] = fb
        state["ai"] = ai_state
        def save(s: dict) -> None:
            ensure_user_state(s)
            s["location"] = loc
            s["discovered"] = state["discovered"]
            s["feedback"] = fb
            s["ai"] = ai_state
            s["panoramas"] = state["panoramas"]
            s["pano_checks"] = state["pano_checks"]
        state = self.store.mutate(job_id, save)
        return state
