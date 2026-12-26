"""User hints and negative feedback for address candidates.

The automatic resolver is deliberately conservative: without GPS every answer
is a hypothesis. This module lets the person who knows the answer help it:

* an exact answer / house+street (geocoded, marked as user-supplied);
* country / region / city / clue (filters and focuses new searches there);
* rejected candidates (removed from future attempts; the resolver searches the
  remaining versions and can run additional clue/POI lookups).
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any

from .location import (
    GEO_WORD_RE,
    STREET_RE,
    _POI_CACHE,
    _empty_address,
    _fields_from_osm,
    _is_form_or_generic_cue,
    _normalize_street_text,
    _overlap_ratio,
    _parse_yandex_address,
    _plain_display,
)
from .util import clean_text, now_iso

HINT_FIELDS = ("answer", "country", "region", "city", "street", "house", "clue")


def empty_hints() -> dict:
    out = {k: "" for k in HINT_FIELDS}
    out.update({"updated_at": None})
    return out


def empty_feedback() -> dict:
    return {"rejected": [], "confirmed": None, "revision": 0, "updated_at": None,
            "user_confirmed": None, "search_round": 0, "tried_queries": [],
            "search_status": "idle", "search_message": ""}


def normalize_hints(raw: Any) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    limits = {"answer": 240, "country": 80, "region": 120, "city": 120, "street": 160,
              "house": 40, "clue": 300}
    for key in HINT_FIELDS:
        out[key] = clean_text(str(raw.get(key) or ""), limits[key]).strip()
    out["updated_at"] = raw.get("updated_at") or None
    return out


def ensure_user_state(state: dict) -> dict:
    """Add hints/feedback defaults to old and new jobs in-place."""
    hints = normalize_hints(state.get("hints") if isinstance(state.get("hints"), dict) else {})
    if isinstance(state.get("hints"), dict) and state["hints"].get("updated_at"):
        hints["updated_at"] = state["hints"]["updated_at"]
    state["hints"] = hints
    fb = state.get("feedback") if isinstance(state.get("feedback"), dict) else {}
    rejected = fb.get("rejected") if isinstance(fb.get("rejected"), list) else []
    state["feedback"] = {
        "rejected": [x for x in rejected if isinstance(x, dict) and x.get("lat") is not None and x.get("lon") is not None],
        "confirmed": fb.get("confirmed") if isinstance(fb.get("confirmed"), dict) else None,
        "revision": int(fb.get("revision") or 0),
        "updated_at": fb.get("updated_at"),
        "user_confirmed": fb.get("user_confirmed") if isinstance(fb.get("user_confirmed"), dict) else None,
        "search_round": int(fb.get("search_round") or 0),
        "tried_queries": [str(x) for x in (fb.get("tried_queries") or [])][-80:],
        "search_status": str(fb.get("search_status") or "idle"),
        "search_message": str(fb.get("search_message") or "")[:500],
    }
    if not isinstance(state.get("discovered"), list):
        state["discovered"] = []
    if not isinstance(state.get("panoramas"), dict):
        state["panoramas"] = {}
    if not isinstance(state.get("pano_checks"), dict):
        state["pano_checks"] = {}
    ai_state = state.get("ai") if isinstance(state.get("ai"), dict) else {}
    ai_state.setdefault("analysis", None)
    ai_state.setdefault("chat", [])
    state["ai"] = ai_state
    return state


def candidate_key(c: dict) -> str:
    try:
        # Truncate (not round) to 5 decimals. A rejected coordinate stored with
        # 6 decimals and the original candidate with 7 decimals then always
        # agree, even exactly at a rounding boundary (59.896865/59.8968655).
        return f"{int(float(c.get('lat')) * 100000)},{int(float(c.get('lon')) * 100000)}"
    except (TypeError, ValueError):
        return ""


def hints_summary(hints: dict | None) -> str:
    h = normalize_hints(hints or {})
    bits = []
    for key, label in (("answer", "ответ"), ("country", "страна"), ("region", "регион"),
                       ("city", "город"), ("street", "улица"), ("house", "дом"), ("clue", "ориентир")):
        if h.get(key):
            bits.append(f"{label}: «{h[key]}»")
    return "; ".join(bits)


def _norm(value: Any) -> str:
    s = str(value or "").lower().replace("ё", "е")
    return re.sub(r"\s+", " ", re.sub(r"[^0-9a-zа-я]+", " ", s)).strip()


def _tokens(text: str, min_len: int = 3) -> list[str]:
    out = []
    for w in re.findall(r"[0-9A-Za-zА-Яа-яЁё]+", str(text or "").lower().replace("ё", "е")):
        if len(w) >= min_len or (w.isdigit() and len(w) >= 2):
            if w not in out:
                out.append(w)
    return out


def _all_tokens_match(required: str, haystack: str) -> bool:
    toks = _tokens(required)
    if not toks:
        return True
    hay = _norm(haystack)
    return all(t in hay for t in toks)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


class HintLocator:
    """Resolve candidates with optional user hints and rejected-version feedback."""

    def __init__(self, resolver, geo=None):
        self.resolver = resolver
        self.geo = geo or getattr(resolver, "geo", None)

    # ------------------------------------------------------------- small helpers
    def _search_geo(self, query: str, limit: int = 5) -> list[dict]:
        q = clean_text(query or "", 260).strip()
        if len(q) < 2:
            return []
        try:
            return self.geo.search(q, limit) or []
        except Exception:
            return []

    def _candidate_from_geo(self, result: dict, score: float, evidence: list[str],
                            sources: list[str], *, city_hint: str = "", is_user: bool = False,
                            hint_matched: bool = False, source_label: str | None = None) -> dict:
        c = self.resolver._osm_candidate(result, min(99.0, score), evidence, sources, "city")
        c["confidence"] = "user" if is_user else self.resolver._confidence(min(99.0, score))
        if is_user:
            c["is_user_answer"] = True
        if hint_matched:
            c["hint_matched"] = True
        if city_hint:
            c["address"]["city"] = c["address"].get("city") or clean_text(city_hint, 120)
        if source_label:
            c["source"] = source_label
        return c

    def _lookup_yandex(self, query: str) -> dict | None:
        q = clean_text(query or "", 100).strip()
        if not q:
            return None
        key = "hint:" + q.lower()
        if key in _POI_CACHE:
            return _POI_CACHE[key]
        try:
            from .webintel import run_yandex_maps_query
            result = run_yandex_maps_query(q)
        except Exception:
            result = {"status": "error", "error": "Яндекс.Карты недоступны"}
        _POI_CACHE[key] = result
        return result

    def _candidate_from_poi(self, poi: dict | None, *, query: str, city_hint: str = "",
                            region_hint: str = "", score: float = 90.0, evidence: list[str] | None = None,
                            sources: list[str] | None = None, is_user: bool = False,
                            source_label: str = "Яндекс.Карты · по подсказке") -> dict | None:
        if not isinstance(poi, dict) or poi.get("status") != "done":
            return None
        title = clean_text(poi.get("title") or poi.get("name") or "", 300)
        address_text = clean_text(poi.get("address_text") or "", 260)
        parsed = _parse_yandex_address(address_text)
        if not parsed.get("street") and title:
            tail = re.sub(r"^[^,]+,\s*(?:[^,]+,\s*)?", "", title)
            parsed = _parse_yandex_address(tail)
        searches: list[str] = []
        if parsed.get("street"):
            searches.append(", ".join(x for x in (
                _normalize_street_text(parsed.get("street") or ""), parsed.get("house") or "",
                parsed.get("city") or city_hint, parsed.get("region") or region_hint, "Россия",
            ) if x))
        if address_text:
            searches.append(address_text)
        if city_hint and parsed.get("street") and not parsed.get("city"):
            searches.append(", ".join(x for x in (
                _normalize_street_text(parsed["street"]), parsed.get("house") or "", city_hint,
                region_hint or "", "Россия") if x))
        chosen = None
        addr = _empty_address()
        best_street = None
        probe = f"{parsed.get('street') or ''} {parsed.get('house') or ''}".strip()
        for q in searches[:4]:
            for res in self._search_geo(q, 3):
                cand_addr = _fields_from_osm(res.get("address") or {})
                if probe and _overlap_ratio(probe, res.get("display_name") or "") >= 0.30:
                    chosen, addr = res, cand_addr
                    break
                if (parsed.get("street") and not best_street
                        and _overlap_ratio(_normalize_street_text(parsed["street"]),
                                           res.get("display_name") or "") >= 0.50
                        and cand_addr.get("street")):
                    best_street = (res, cand_addr)
            if chosen:
                break
        if not chosen and best_street:
            chosen, addr = best_street
        if not chosen:
            return None
        for key in ("country", "region", "city", "street", "house", "postcode"):
            if not addr.get(key) and parsed.get(key):
                addr[key] = parsed[key]
        if parsed.get("city"):
            addr["city"] = parsed["city"]
        if city_hint and not addr.get("city"):
            addr["city"] = clean_text(city_hint, 120)
        if region_hint and not addr.get("region"):
            addr["region"] = clean_text(region_hint, 160)
        precision = "house" if addr.get("house") else "street" if addr.get("street") else "city"
        name = clean_text(poi.get("name") or parsed.get("street") or query, 140)
        display = (name + ", " + _plain_display(addr)).strip(", ")
        cid = "hint:poi:" + "|".join(str(x or "").lower() for x in (
            parsed.get("city") or city_hint, addr.get("street"), addr.get("house"), round(float(chosen["lat"]), 4),
        ))
        c = {
            "id": cid, "lat": float(chosen["lat"]), "lon": float(chosen["lon"]), "address": addr,
            "display_name": clean_text(display, 420), "precision": precision,
            "source": source_label, "score": int(round(min(99.0, score))),
            "confidence": "user" if is_user else self.resolver._confidence(min(99.0, score)),
            "evidence": [], "sources": [], "poi_name": clean_text(poi.get("name") or "", 140),
        }
        if is_user:
            c["is_user_answer"] = True
        if evidence:
            c["evidence"] = [clean_text(e, 360) for e in evidence[:3]] + ([f"Организация в Яндекс.Картах: {title}"] if title else [])
        if sources:
            c["sources"] = sources[:5]
        return c

    def _poi_cues(self, state: dict) -> list[str]:
        """Likely venue/sign strings from OCR, strongest first."""
        candidates = []
        for line in ((state.get("ocr") or {}).get("lines") or []):
            if line.get("conf", 0) < 75:
                continue
            text = clean_text(line.get("text") or "", 90).strip(" .,:;")
            if not (3 <= len(text) <= 70) or re.search(r"\d", text):
                continue
            words = text.split()
            if not (2 <= len(words) <= 4):
                continue
            if STREET_RE.search(text) or GEO_WORD_RE.search(text):
                continue
            if _is_form_or_generic_cue(text):
                continue
            if text.lower() in {"добро пожаловать", "ваш вкус наш выбор", "открыто"}:
                continue
            if len(re.findall(r"[А-Яа-яЁёA-Za-z]", text)) < 4:
                continue
            candidates.append((float(line.get("conf") or 0) + len(text) * 0.2, text))
        candidates.sort(reverse=True)
        out = []
        for _, text in candidates:
            if text.lower() not in [x.lower() for x in out]:
                out.append(text)
        return out

    # -------------------------------------------------------------- user answer
    def _user_answer_candidates(self, hints: dict, city: str, region: str,
                                country: str) -> tuple[list[dict], list[str]]:
        answer = (hints.get("answer") or "").strip()
        street = (hints.get("street") or "").strip()
        house = (hints.get("house") or "").strip()
        q = answer
        if not q and street:
            st = street + (f", {house}" if house and _norm(house) not in _norm(street) else "")
            q = ", ".join(x for x in (st, city, region, country) if x)
        if not q:
            return [], []
        # 1) Direct coordinates.
        m = re.fullmatch(r"\s*(-?\d{1,2}(?:[.,]\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:[.,]\d+)?)\s*", q)
        if m:
            lat, lon = float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", "."))
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                addr = _empty_address()
                display = f"{lat:.6f}, {lon:.6f}"
                try:
                    rev = self.geo.reverse(lat, lon) or {}
                    addr = _fields_from_osm(rev.get("address") or {})
                    display = clean_text(rev.get("display_name") or display, 420)
                except Exception:
                    pass
                prec = "house" if addr.get("house") else "street" if addr.get("street") else "city" if addr.get("city") else "exact"
                return [{
                    "id": f"user:coords:{lat:.5f},{lon:.5f}", "lat": lat, "lon": lon, "address": addr,
                    "display_name": display, "precision": prec, "source": "Ответ пользователя · координаты",
                    "score": 100, "confidence": "user", "evidence": [f"Вы указали координаты: {lat:.5f}, {lon:.5f}"],
                    "sources": ["Ответ пользователя"], "is_user_answer": True, "hint_matched": True,
                }], []
        # 2) Nominatim search for the answer text.
        if city and street and _norm(city) not in _norm(q):
            q = q + ", " + city
        elif city and answer and _norm(city) not in _norm(answer) and not street:
            q = answer + ", " + city
        results = self._search_geo(q, 5)
        out: list[dict] = []
        evidence = [f"Указано пользователем: «{clean_text(q, 240)}»"]
        for i, res in enumerate(results[:4]):
            c = self._candidate_from_geo(
                res, 100.0 - i * 2.0, evidence, ["Ответ пользователя"],
                city_hint=city, is_user=True, hint_matched=True, source_label="Ответ пользователя · геокодер",
            )
            out.append(c)
        precise = any((c.get("address") or {}).get("street") or (c.get("address") or {}).get("house") for c in out)
        if not precise:
            # Named place / address may not be in OSM: ask Yandex Maps, then
            # geocode the address it returns.
            poi = self._lookup_yandex(q)
            pc = self._candidate_from_poi(
                poi, query=q, city_hint=city, region_hint=region, score=101.0,
                evidence=evidence, sources=["Ответ пользователя", "Яндекс.Карты"],
                is_user=True, source_label="Ответ пользователя · Яндекс.Карты",
            )
            if pc:
                out.insert(0, pc)
        # Keep the best 3 user-answer candidates; alternatives are still base.
        out.sort(key=lambda c: (c.get("score", 0), c.get("precision") == "house"), reverse=True)
        if not out:
            return [], [f"Не удалось геокодировать ответ «{clean_text(q, 120)}». Уточните адрес или введите координаты."]
        return out[:3], []

    # ------------------------------------------------------------------ hint anchor
    def _hint_anchor(self, hints: dict, city: str, region: str) -> dict | None:
        if city:
            hits = self.resolver.find_cities(city, capitalized_only=False, min_population=0)
            city_obj = None
            for h in hits:
                rec = self.resolver._city_by_label.get(h["label"])
                if rec and (_norm(rec.get("name")) == _norm(city)
                            or _norm(rec.get("name")) in _norm(city) or _norm(city) in _norm(rec.get("name"))):
                    city_obj = rec
                    break
            if city_obj is None and hits:
                city_obj = self.resolver._city_by_label.get(hits[0]["label"])
            if city_obj:
                c = self.resolver._city_candidate(
                    city_obj, 66.0, [f"Подсказка пользователя: город «{city}»"], ["Подсказка пользователя"],
                )
                c.update({"id": f"hint:city:{city_obj.get('label')}", "source": "Подсказка пользователя · город",
                          "is_hint_anchor": True, "hint_matched": True})
                return c
            q = ", ".join(x for x in (city, region, hints.get("country"), "Россия") if x)
            for res in self._search_geo(q, 3)[:2]:
                c = self._candidate_from_geo(
                    res, 64.0, [f"Подсказка пользователя: город «{city}»"], ["Подсказка пользователя"],
                    city_hint=city, hint_matched=True, source_label="Подсказка пользователя · город",
                )
                c["is_hint_anchor"] = True
                return c
        if region:
            q = ", ".join(x for x in (region, hints.get("country"), "Россия") if x)
            for res in self._search_geo(q, 3)[:2]:
                addr = _fields_from_osm(res.get("address") or {})
                if not addr.get("region"):
                    addr["region"] = clean_text(region, 160)
                c = self._candidate_from_geo(
                    res, 60.0, [f"Подсказка пользователя: регион «{region}»"], ["Подсказка пользователя"],
                    hint_matched=True, source_label="Подсказка пользователя · регион",
                )
                c["address"] = addr
                if not addr.get("city"):
                    c["precision"] = "region"
                c["display_name"] = _plain_display(addr) or clean_text(res.get("display_name") or "", 420)
                c["is_hint_anchor"] = True
                return c
        return None

    # --------------------------------------------------------- targeted new searches
    def _yandex_name_candidate(self, query: str, required_text: str, hints: dict,
                               city: str, region: str) -> dict | None:
        poi = self._lookup_yandex(query)
        if not isinstance(poi, dict) or poi.get("status") != "done":
            return None
        hay = " ".join(str(x or "") for x in (poi.get("title"), poi.get("name"), poi.get("address_text")))
        if not _all_tokens_match(required_text, hay):
            return None
        ev = []
        if hints.get("city"):
            ev.append(f"Город из подсказки: «{hints['city']}»")
        elif hints.get("region"):
            ev.append(f"Регион из подсказки: «{hints['region']}»")
        if hints.get("clue"):
            ev.append(f"Ориентир из подсказки: «{hints['clue']}»")
        ev.append(f"Название с фото: «{required_text}»")
        return self._candidate_from_poi(
            poi, query=query, city_hint=city, region_hint=region, score=91.0,
            evidence=ev, sources=["Подсказка пользователя", "Яндекс.Карты", "OCR"],
            source_label="Яндекс.Карты · по подсказке",
        )

    def _targeted_candidates(self, state: dict, hints: dict, city: str, region: str,
                             clue: str) -> tuple[list[dict], list[str]]:
        out: list[dict] = []
        errors: list[str] = []
        cues = self._poi_cues(state)
        suffix = city or region
        hint_ev = []
        if hints.get("city"):
            hint_ev.append(f"Город из подсказки: «{hints['city']}»")
        elif hints.get("region"):
            hint_ev.append(f"Регион из подсказки: «{hints['region']}»")
        if clue:
            hint_ev.append(f"Ориентир из подсказки: «{clue}»")

        # 1) A sign/venue name plus the user's city/region.
        if cues and suffix:
            for cue in cues[:2]:
                c = self._yandex_name_candidate(f"{cue} {suffix}", cue, hints, city, region)
                if c:
                    out.append(c)
                    break
                # OSM name search as a cheaper/secondary route.
                for res in self._search_geo(f"{cue}, {suffix}", 4)[:2]:
                    hay = " ".join(str(x or "") for x in (res.get("name"), res.get("display_name")))
                    if not _all_tokens_match(cue, hay):
                        continue
                    c2 = self._candidate_from_geo(
                        res, 86.0, hint_ev + [f"Название с фото: «{cue}»"],
                        ["Подсказка пользователя", "OpenStreetMap", "OCR"],
                        city_hint=city, hint_matched=True, source_label="OpenStreetMap · по подсказке",
                    )
                    out.append(c2)
                    break
                if any(c.get("source", "").startswith("Яндекс") for c in out):
                    break

        # 2) Street fragment from OCR + hinted city/region.
        ocr_lines = (state.get("ocr") or {}).get("lines") or []
        seen_frags = set()
        for line in ocr_lines if (city or region) else []:
            for frag in self.resolver.extract_street_fragments(line.get("text") or "")[:2]:
                f = frag["fragment"]
                if f.lower() in seen_frags:
                    continue
                seen_frags.add(f.lower())
                q = ", ".join(x for x in (f, city, region, hints.get("country")) if x)
                for res in self._search_geo(q, 3)[:2]:
                    if _overlap_ratio(f, res.get("display_name") or "") < 0.30:
                        continue
                    c = self._candidate_from_geo(
                        res, 88.0, hint_ev + [f"Адрес на фото: «{f}»"],
                        ["Подсказка пользователя", "OpenStreetMap", "OCR"],
                        city_hint=city, hint_matched=True, source_label="OpenStreetMap · по подсказке",
                    )
                    out.append(c)
                    break

        # 3) Free-form clue: geocode it and/or look up as a venue.
        if clue:
            q = clue
            if city and _norm(city) not in _norm(clue):
                q = f"{clue}, {city}"
            elif region and _norm(region) not in _norm(clue):
                q = f"{clue}, {region}"
            for res in self._search_geo(q, 4)[:2]:
                addr = _fields_from_osm(res.get("address") or {})
                if not any(addr.values()):
                    continue
                c = self._candidate_from_geo(
                    res, 84.0, hint_ev, ["Подсказка пользователя", "OpenStreetMap"],
                    city_hint=city, hint_matched=True, source_label="OpenStreetMap · по ориентиру",
                )
                out.append(c)
            if not out:
                poi = self._lookup_yandex(q)
                if isinstance(poi, dict) and poi.get("status") == "done":
                    hay = " ".join(str(x or "") for x in (poi.get("title"), poi.get("name"), poi.get("address_text")))
                    if _all_tokens_match(clue, hay) or not _tokens(clue):
                        c = self._candidate_from_poi(
                            poi, query=q, city_hint=city, region_hint=region, score=88.0,
                            evidence=hint_ev, sources=["Подсказка пользователя", "Яндекс.Карты"],
                            source_label="Яндекс.Карты · по ориентиру",
                        )
                        if c:
                            out.append(c)
        return out, errors

    # ------------------------------------------------------------ extra fallback
    def _expanded_candidates(self, state: dict, hints: dict, city: str, region: str,
                             rejected_keys: set[str], known_keys: set[str]) -> list[dict]:
        """When everything was rejected, try lower-ranked OCR names."""
        cues = self._poi_cues(state)
        suffix = city or region
        out: list[dict] = []
        for cue in cues[:4]:
            if not suffix:
                # top cue was already searched by the regular resolver; trying
                # it again is cheap (cached) but often comes back rejected.
                pass
            q = f"{cue} {suffix}".strip()
            c = self._yandex_name_candidate(q, cue, hints, city, region)
            if not c:
                continue
            if candidate_key(c) in rejected_keys or candidate_key(c) in known_keys:
                continue
            out.append(c)
            if len(out) >= 2:
                break
        return out

    # --------------------------------------------------------------- merge/match
    @staticmethod
    def _merge(candidates: list[dict]) -> list[dict]:
        merged: dict[str, dict] = {}
        for c in candidates:
            if not isinstance(c, dict) or c.get("lat") is None or c.get("lon") is None:
                continue
            try:
                c["lat"], c["lon"] = float(c["lat"]), float(c["lon"])
            except (TypeError, ValueError):
                continue
            a = c.get("address") or {}
            if c.get("precision") in ("house", "street"):
                key = "addr:" + "|".join(str(a.get(k) or "").lower() for k in ("city", "street", "house", "region"))
            elif c.get("precision") == "city" and a.get("city"):
                key = "city:" + "|".join(str(a.get(k) or "").lower() for k in ("city", "region"))
            else:
                key = "coord:" + candidate_key(c)
            if key not in merged:
                merged[key] = copy.deepcopy(c)
                continue
            old = merged[key]
            if c.get("score", 0) > old.get("score", 0):
                a_new, a_old = copy.deepcopy(c), old
                merged[key] = a_new
                old = a_new
                c = a_old
            for flag in ("is_user_answer", "is_gps", "hint_matched", "is_hint_anchor"):
                if c.get(flag):
                    old[flag] = True
            for e in c.get("evidence") or []:
                if e not in old.setdefault("evidence", []) and len(old["evidence"]) < 6:
                    old["evidence"].append(e)
            for s in c.get("sources") or []:
                if s not in old.setdefault("sources", []) and len(old["sources"]) < 6:
                    old["sources"].append(s)
            for extra in ("pano_id", "pano_match", "pano_distance_m", "user_confirmed", "confirmed"):
                if c.get(extra) is not None and old.get(extra) is None:
                    old[extra] = c[extra]
        return list(merged.values())

    def _matches_hint(self, c: dict, hints: dict, city: str, region: str, country: str,
                      anchor: dict | None) -> bool:
        a = c.get("address") or {}
        text = _norm(" ".join(str(x or "") for x in (
            c.get("display_name"), c.get("poi_name"), a.get("country"), a.get("region"),
            a.get("district"), a.get("city"), a.get("street"), a.get("house"),
        )))
        if city:
            cn = _norm(city)
            if anchor and c.get("lat") is not None:
                try:
                    if _haversine_m(float(c["lat"]), float(c["lon"]), float(anchor["lat"]), float(anchor["lon"])) <= 45000:
                        return True
                    # A namesake far outside the hinted city (e.g. «Санаторий
                    # Примерск» in another district) must not pass merely
                    # because the city name occurs in its address string.
                    return False
                except (TypeError, ValueError):
                    pass
            if cn and cn in text:
                return True
            return False
        if region:
            rn = _norm(region)
            ar = _norm((c.get("address") or {}).get("region") or "")
            if rn and ar:
                generic_region = r"\b(?:область|обл|край|республика|респ|район|округ|автономный)\b\s*"
                rh, ah = re.sub(generic_region, "", rn).strip(), re.sub(generic_region, "", ar).strip()
                if rh and ah and rh not in ah and ah not in rh:
                    # The candidate explicitly belongs to another region (for
                    # example AI guessed Калязин, Тверская область, while the
                    # user hinted Ленинградская область). A nearby distance
                    # must not override that contradiction.
                    return False
            if anchor and c.get("lat") is not None:
                try:
                    if _haversine_m(float(c["lat"]), float(c["lon"]), float(anchor["lat"]), float(anchor["lon"])) <= 600000:
                        return True
                    return False
                except (TypeError, ValueError):
                    pass
            if rn and rn in text:
                return True
            return False
        if country:
            cn = _norm(country)
            return bool(cn and cn in text)
        return True

    def _boost_hint(self, c: dict, hints: dict, city: str, region: str) -> None:
        c["hint_matched"] = True
        old = int(c.get("score") or 0)
        if c.get("is_hint_anchor"):
            c["score"] = max(old, 64)
        else:
            c["score"] = min(94, max(old, 78) + 8)
        ev = []
        if city:
            ev.append(f"Согласуется с подсказкой: город «{hints.get('city')}»")
        elif region:
            ev.append(f"Согласуется с подсказкой: регион «{hints.get('region')}»")
        elif hints.get("clue"):
            ev.append(f"Согласуется с ориентиром: «{hints.get('clue')}»")
        for e in ev:
            if e not in (c.get("evidence") or []) and len(c.get("evidence") or []) < 6:
                c.setdefault("evidence", []).append(e)
        c["confidence"] = self.resolver._confidence(c["score"])

    # ---------------------------------------------------------------------- main
    def resolve(self, state: dict, use_poi: bool = True) -> dict:
        ensure_user_state(state)
        hints = state["hints"]
        feedback = state["feedback"]
        rejected_keys = {candidate_key(x) for x in feedback.get("rejected", []) if candidate_key(x)}
        has_hints = any((hints.get(k) or "").strip() for k in HINT_FIELDS)
        discovered = [copy.deepcopy(c) for c in (state.get("discovered") or []) if isinstance(c, dict)]
        confirmed = feedback.get("user_confirmed") if isinstance(feedback.get("user_confirmed"), dict) else None
        pano_checks = state.get("pano_checks") if isinstance(state.get("pano_checks"), dict) else {}
        if not has_hints and not rejected_keys and not discovered and not confirmed and not pano_checks:
            return self.resolver.resolve(state, use_poi=use_poi)

        answer = (hints.get("answer") or "").strip()
        street = (hints.get("street") or "").strip()
        city = clean_text(hints.get("city") or "", 120).strip()
        region = clean_text(hints.get("region") or "", 160).strip()
        country = clean_text(hints.get("country") or "", 80).strip()
        clue = clean_text(hints.get("clue") or "", 300).strip()

        # A clue that contains exactly one known Russian city becomes a city hint.
        if clue and not city and not region:
            hits = self.resolver.find_cities(clue, capitalized_only=False, min_population=10000)
            if len(hits) == 1:
                city = hits[0]["form"]

        # When a hint exists, let HintLocator run the cue/POI lookup itself so
        # it can append the city/region and avoid a useless wrong-branch query.
        base = self.resolver.resolve(state, use_poi=bool(use_poi and not (answer or street or city or region or clue)))
        all_cands = [copy.deepcopy(c) for c in (base.get("candidates") or [])]
        all_cands.extend(discovered)
        hint_errors: list[str] = []
        user_cands: list[dict] = []
        anchor = None
        anchor_coords: dict | None = None

        if answer or street:
            user_cands, errs = self._user_answer_candidates(hints, city, region, country)
            hint_errors.extend(errs)
            all_cands.extend(user_cands)
        elif city or region or country or clue:
            anchor = self._hint_anchor(hints, city, region)
            if anchor:
                anchor_coords = anchor
                all_cands.append(anchor)
            if city or region or clue:
                targeted, errs = self._targeted_candidates(state, hints, city, region, clue)
                hint_errors.extend(errs)
                all_cands.extend(targeted)

        merged = self._merge(all_cands)

        # Apply user city/region/country as a hard search constraint unless an
        # explicit answer was supplied (then the answer itself is the anchor).
        if not user_cands and (city or region or country):
            kept = []
            for c in merged:
                if self._matches_hint(c, hints, city, region, country, anchor_coords):
                    self._boost_hint(c, hints, city, region)
                    kept.append(c)
            merged = kept
            if not merged:
                if not hint_errors:
                    hint_errors.append(
                        "По подсказке не найдено новых версий. Уточните город/улицу, укажите ориентир "
                        "или введите полный адрес в поле «Точный ответ»."
                    )
        elif not user_cands and clue and not (city or region or country):
            # Free-form clue alone: keep base candidates, boost any matching clue words.
            ctoks = [t for t in _tokens(clue, 4) if t not in {"бар", "кафе", "улица", "город"}]
            for c in merged:
                hay = _norm(" ".join(str(x or "") for x in (c.get("display_name"), c.get("poi_name"))))
                if ctoks and all(t in hay for t in ctoks):
                    c["hint_matched"] = True
                    c["score"] = min(94, int(c.get("score") or 0) + 15)

        # Rejected versions are excluded from all future attempts, including
        # user answers (the feedback endpoint clears an exact answer when it is
        # rejected, so the user can enter a new one).
        before_reject = len(merged)
        merged = [c for c in merged if candidate_key(c) not in rejected_keys]

        # If nothing remains, actively try lower-ranked OCR clues (new point).
        if not merged and (rejected_keys or city or region):
            known = {candidate_key(c) for c in all_cands}
            extra = self._expanded_candidates(state, hints, city, region, rejected_keys, known)
            if extra:
                merged = [c for c in self._merge(merged + extra)
                          if candidate_key(c) not in rejected_keys]

        ordered = sorted(merged, key=lambda c: (
            0 if c.get("is_user_answer") else 1,
            0 if c.get("is_gps") else 1,
            -float(c.get("score") or 0),
            0 if c.get("hint_matched") else 1,
            0 if c.get("precision") in ("house", "street") else 1,
        ))
        for c in ordered:
            pc = pano_checks.get(candidate_key(c))
            if not pc:
                continue
            c["pano_id"] = pc.get("pano_key")
            c["pano_distance_m"] = pc.get("distance_m")
            c["pano_match"] = pc.get("ai_match")
            m = pc.get("ai_match") or {}
            try:
                mscore = float(m.get("score")) if m.get("score") is not None else None
            except (TypeError, ValueError):
                mscore = None
            if mscore is not None and (m.get("same_place") or mscore >= 60):
                c["score"] = min(98, int(c.get("score") or 0) + min(10, max(2, int(mscore / 12))))
                ev = f"ИИ-сверка с панорамой: {str(m.get('summary') or '')[:200]}"
                if ev not in (c.get("evidence") or []) and len(c.get("evidence") or []) < 6:
                    c.setdefault("evidence", []).append(ev)
                c["confidence"] = self.resolver._confidence(c["score"])
            elif mscore is not None and mscore < 35 and m.get("same_place") is not True and not c.get("overpass_scene"):
                # Do not let a geocoder hit with a clearly different panorama
                # outrank a cautious region/city anchor. Keep it as a visible
                # alternative with its mismatch flag instead of hiding it.
                c["score"] = max(35, int(c.get("score") or 0) - 30)
                c["pano_mismatch"] = True
                c["confidence"] = self.resolver._confidence(c["score"])
                ev = f"Панорамная сверка не подтвердила место: {str(m.get('summary') or '')[:180]}"
                if ev not in (c.get("evidence") or []) and len(c.get("evidence") or []) < 6:
                    c.setdefault("evidence", []).append(ev)
        if pano_checks:
            ordered.sort(key=lambda c: (
                0 if c.get("is_user_answer") else 1,
                0 if c.get("is_gps") else 1,
                -float(c.get("score") or 0),
                0 if c.get("hint_matched") else 1,
                0 if c.get("precision") in ("house", "street") else 1,
            ))
        if confirmed:
            ckey = candidate_key(confirmed)
            hit = next((c for c in ordered if candidate_key(c) == ckey), None)
            if hit is None and confirmed.get("lat") is not None and confirmed.get("lon") is not None:
                rec = confirmed.get("candidate") if isinstance(confirmed.get("candidate"), dict) else {}
                if rec.get("lat") is not None and rec.get("lon") is not None:
                    hit = copy.deepcopy(rec)
                    hit.setdefault("id", "confirmed:" + ckey)
                    hit.setdefault("display_name", confirmed.get("display_name") or confirmed.get("label") or "")
                    hit.setdefault("address", confirmed.get("address") or _empty_address())
                    hit.setdefault("precision", confirmed.get("precision") or "city")
                    hit.setdefault("source", "Подтверждено пользователем")
                    hit.setdefault("score", 100)
                    hit.setdefault("confidence", "user")
                    hit.setdefault("evidence", ["Подтверждено пользователем"])
                    hit.setdefault("sources", ["Пользователь"])
            if hit is not None:
                hit["user_confirmed"] = True
                hit["confirmed"] = True
                ordered = [hit] + [c for c in ordered if c is not hit]
        ordered = ordered[:8]
        # v1.5: explicit confidence label/note is attached to every candidate
        # before returning. It is derived from the final panorama/user/GPS
        # state, not from raw geocoder score.
        try:
            from .evidence_skills import candidate_confidence_label
            for _c in ordered:
                _chip = candidate_confidence_label(_c)
                _c["confidence_label"] = _chip.get("label")
                _c["confidence_note"] = _chip.get("note")
                _c["confidence_level"] = _chip.get("level")
        except Exception:
            pass
        if not ordered and not hint_errors:
            if rejected_keys and has_hints:
                hint_errors.append(
                    "Все версии по вашим подсказкам исключены. Измените город, регион или ориентир "
                    "или введите точный адрес — приложение выполнит новый поиск."
                )
            elif rejected_keys and not has_hints:
                hint_errors.append(
                    "Все известные версии отклонены. Добавьте город, область или ориентир — "
                    "приложение выполнит новый поиск по подсказке."
                )
            elif has_hints:
                hint_errors.append(
                    "По подсказке не удалось найти новую точку. Уточните адрес или укажите координаты."
                )
        return {
            "status": "done" if ordered else "empty", "error": None,
            "primary": ordered[0] if ordered else None, "candidates": ordered,
            "updated_at": now_iso(), "model": "structured-v2-hints-v1.5",
            "hint_error": hint_errors[0] if hint_errors else None,
            "hints_applied": has_hints, "rejected_count": len(rejected_keys),
            "rejected_hidden": max(0, before_reject - len(merged)),
        }
