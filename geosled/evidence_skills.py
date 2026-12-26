"""v1.5 photo-geolocation skills: verifiable external evidence and scoring helpers.

These building blocks add to v1.4:
- a Yandex Maps *list* skill for named monuments/laurels/playgrounds (one public
  search returns many concrete businesses with exact coordinates and categories);
- local building-height evidence from OSM (aerial/upper-floor view has to see
  5–11 storey blocks and a playground; ground-level candidates with no tall
  buildings nearby are demoted);
- deterministic confidence icons/labels so a geocoder hit, a fuzzy VLM comment
  and an actual panorama match never look equally certain;
- "no claim without a source": each candidate stores provenance and checks.
"""
from __future__ import annotations

import math
import re
from typing import Any

from .hints import _haversine_m, _norm, _tokens, candidate_key, ensure_user_state


def candidate_confidence_label(candidate: dict) -> dict:
    """Return a compact, explicit confidence chip for the primary card."""
    if candidate.get("is_gps"):
        return {"level": "gps", "label": "EXIF GPS", "note": "Координаты из файла; их стоит сверить с фото."}
    if candidate.get("user_confirmed") or candidate.get("confirmed"):
        return {"level": "confirmed", "label": "Подтверждено вами",
                "note": "Ваша отметка; при желании её можно снять."}
    if candidate.get("is_user_answer"):
        return {"level": "user", "label": "Ваш ответ",
                "note": "Координата подставлена по вашему ответу, а не выведена приложением."}
    if candidate.get("overpass_scene"):
        pano_g = candidate.get("pano_match") or {}
        try:
            ps_g = int(float(pano_g.get("score") or 0))
        except (TypeError, ValueError):
            ps_g = 0
        if candidate.get("pano_verified") is True and ps_g >= 70:
            return {"level": "strong", "label": f"Дома совпали с панорамой ~{ps_g}%",
                    "note": "Слепая сверка с несколькими ближайшими панорамами дала сильное совпадение; проверьте панораму глазами."}
        if candidate.get("pano_mismatch"):
            return {"level": "refuted", "label": "Группа не подтверждена панорамой",
                    "note": "Ближайшие панорамы не показали сцену с фото; версия понижена."}
        return {"level": "group", "label": "Группа зданий по геометрии",
                "note": "Число, этажность и расположение контуров OSM сравнены с фото; панорама пока не подтвердила."}
    if candidate.get("building_prompt") or candidate.get("building_unverified"):
        if candidate.get("building_unverified"):
            return {"level": "building", "label": "Дом по описанию — не проверен",
                    "note": "OSM не содержит материала/цвета крыши для этого здания; выберите панораму для проверки."}
        return {"level": "building", "label": "Дом по описанию",
                "note": "Совпадение признаков OSM и локального ИИ — гипотеза, не подтверждённое место."}
    pano = candidate.get("pano_match") or {}
    pim = float(pano.get("score") or 0) if pano.get("score") is not None else 0.0
    if candidate.get("pano_mismatch"):
        return {"level": "refuted", "label": "Панорама не совпала",
                "note": "Панорамная сверка говорит против этой версии; сравните вручную."}
    if pano.get("same_place") is True and pim >= 70:
        return {"level": "strong", "label": f"Панорама: совпадение ~{int(round(pim))}%",
                "note": "Совпадение оценено локальной vision-моделью; проверьте панораму глазами."}
    if pano.get("same_place") is True or pim >= 60:
        return {"level": "plausible", "label": f"Панорама: похоже, ~{int(round(pim))}%",
                "note": "Неуверенное совпадение ИИ; сверьте детали."}
    score = int(candidate.get("score") or 0)
    if candidate.get("is_hint_anchor") or candidate.get("precision") in ("city", "region", "country"):
        return {"level": "area", "label": "Город/район — не адрес",
                "note": "Это уровень города/региона, а не место съёмки. Нужны ориентиры."}
    if candidate.get("precision") == "house":
        return {"level": "lookup", "label": "Найдено по адресу",
                "note": "Адрес найден по геокодеру/OCR/ИИ; пока не проверен панорамой."}
    return {"level": "lookup", "label": "Кандидат из открытых данных",
            "note": "Версия по открытым данным, а не подтверждённое место."}


def coordinates_distance_m(a: dict, b: dict) -> float:
    try:
        return _haversine_m(float(a["lat"]), float(a["lon"]), float(b["lat"]), float(b["lon"]))
    except (KeyError, TypeError, ValueError):
        return float("inf")


def name_similarity(query: str, candidate: dict) -> float:
    """0..1 overlap of meaningful query tokens against candidate title/display."""
    q = [t for t in _tokens(query) if len(t) >= 4]
    if not q:
        return 0.0
    name = _norm(" ".join(str(x or "") for x in (candidate.get("title"), candidate.get("poi_name"),
                                                 candidate.get("name"), candidate.get("display_name"))))
    found = sum(1 for t in q if (t[:5] if len(t) >= 5 else t) in name)
    return found / len(q)


def yandex_card_to_candidate(card: dict, query: str, city: str, region: str,
                             anchor: dict | None) -> dict:
    """Convert a parsed Yandex Maps business card to a GeoSled candidate.

    No Nominatim request: the Yandex card itself carries exact organisation
    coordinates in [lon, lat] order.
    """
    from .location import _empty_address, _normalize_city, _plain_display
    addr = _empty_address()
    addr["country"] = "Россия"
    addr["region"] = region
    addr["city"] = city
    full = str(card.get("full_address") or card.get("address") or "")
    # Try to parse the city/street from Yandex's formatted address.
    parts = [re.sub(r"\s+", " ", p).strip() for p in full.split(",") if p.strip()]
    city_norm = _norm(city)
    for part in parts:
        low = part.lower()
        if any(x in low for x in ("область", "обл.", "край", "республика")):
            if not addr["region"]:
                addr["region"] = part
        elif city_norm and city_norm in _norm(part):
            addr["city"] = _normalize_city(part)
    street = ""
    house = ""
    for i, part in enumerate(parts):
        mh = re.fullmatch(r"(?:д\.?\s*)?(\d+[А-Яа-яA-Za-z]?(?:[/\-]\d+[А-Яа-яA-Za-z]?)?)(?:\s+(?:к|корп\.?|стр\.?|с)\s*\d+[А-Яа-яA-Za-z]?)?", part, re.IGNORECASE)
        if mh and i > 0:
            house = mh.group(1)
            street = parts[i - 1]
            break
    if street and not re.match(r"^(?:область|город|район|микрорайон|посёлок|поселок|деревня)\b", street, re.IGNORECASE):
        addr["street"] = street
        addr["house"] = house
    # Yandex may show only «Ленинградская обл., Примерск, ул. Пионерская» —
    # address without house is still the street.
    if not addr["street"]:
        for part in parts:
            if re.search(r"(?:ул\.|улица|просп\.|проспект|пр-т|переул|шоссе|бульвар|наб\.|площадь|проезд|мкр\.|микрорайон)\b",
                         part, re.IGNORECASE) and city_norm not in _norm(part):
                addr["street"] = re.sub(r"^(?:ул\.|улица)\s+", "улица ", part, flags=re.IGNORECASE).strip()
                break
    precision = "house" if (addr["street"] and addr["house"]) else "street" if addr["street"] else "city"
    title = str(card.get("title") or card.get("name") or query)[:160]
    category = str(card.get("category") or card.get("categories")[0] if card.get("categories") else "")
    display = f"{title}, {_plain_display(addr)}" if _plain_display(addr) else f"{title} ({category or 'место'})"
    cat_id = str(card.get("id") or f"{card.get('lat')},{card.get('lon')}")
    c = {
        "id": f"yandex:list:{cat_id}",
        "lat": float(card["lat"]), "lon": float(card["lon"]),
        "address": addr, "display_name": display[:420], "precision": precision,
        "source": "Яндекс.Карты · список мест (ИИ/DOM)",
        "score": 86, "confidence": "medium",
        "evidence": [f"Яндекс.Карты: {title}" + (f" — {category}" if category else ""),
                     f"Запрос: «{query}»"],
        "sources": ["Яндекс.Карты", "ИИ-анализ" if query else "OCR"],
        "poi_name": title, "title": title,
        "yandex_id": str(card.get("id") or ""),
        "category": category,
        "categories": list(card.get("categories") or []),
        "has_yandex_panorama": bool(card.get("panorama")),
        "hint_matched": bool(city or region),
    }
    if card.get("rating") is not None:
        c["yandex_rating"] = card.get("rating")
    return c


def osm_building_matches_view(place: dict, buildings: list[dict] | None, radius_m: float = 320.0,
                              min_levels: int = 5) -> dict:
    """Assess whether a photo taken from an upper floor could see tall blocks nearby."""
    try:
        plat, plon = float(place["lat"]), float(place["lon"])
    except (KeyError, TypeError, ValueError):
        return {"checked": False, "tall_count": 0, "evidence": []}
    levels = []
    for b in buildings or []:
        tags = b.get("tags") or {}
        lv = None
        for key in ("building:levels", "levels"):
            val = tags.get(key) or b.get(key)
            if val:
                m = re.search(r"\d+", str(val))
                if m:
                    lv = int(m.group(0))
                    break
        if lv is None:
            h = None
            for key in ("height",):
                m = re.search(r"\d+(?:[.,]\d+)?", str(tags.get(key) or b.get(key) or ""))
                if m:
                    h = float(m.group(0).replace(",", "."))
            if h:
                lv = int(round(h / 3.1))
        if lv is None or lv < min_levels:
            continue
        blat = b.get("lat")
        blon = b.get("lon")
        if blat is None or blon is None:
            center = b.get("center") or {}
            blat = center.get("lat")
            blon = center.get("lon")
        try:
            d = _haversine_m(plat, plon, float(blat), float(blon))
        except (KeyError, TypeError, ValueError):
            continue
        if d <= radius_m:
            levels.append({"distance_m": round(d, 1), "levels": lv,
                           "name": str(b.get("name") or b.get("title") or "здание")[:80],
                           "address": str(tags.get("addr:street") or "") + " " + str(tags.get("addr:housenumber") or "")})
    levels.sort(key=lambda x: x["distance_m"])
    return {
        "checked": True, "tall_count": len(levels), "closest_m": levels[0]["distance_m"] if levels else None,
        "nearest": levels[:3], "radius_m": radius_m, "min_levels": min_levels,
        "evidence": ([f"OSM: {levels[0]['levels']}-эт. дом в {round(levels[0]['distance_m'])} м от точки"]
                     if levels else [f"OSM: в {round(radius_m)} м нет домов {min_levels}+ этажей"]),
    }


def panorama_match_quality(match: dict | None) -> str:
    if not isinstance(match, dict):
        return "unknown"
    if match.get("parse_ok") is False or match.get("same_place") is None:
        return "unknown"
    try:
        score = float(match.get("score"))
    except (TypeError, ValueError):
        score = 0.0
    if match.get("same_place") is True and score >= 70:
        return "strong"
    if match.get("same_place") is True and score >= 50:
        return "plausible"
    if score < 35 or match.get("same_place") is False:
        return "mismatch"
    return "weak"


def has_tall_blocks_nearby(buildings: list[dict] | None, place: dict, radius_m: float = 320.0) -> bool:
    """True if OSM has at least one 5+ floor building within radius."""
    result = osm_building_matches_view(place, buildings, radius_m=radius_m)
    return bool(result.get("tall_count"))


def quality_from_pano_score(score: float | None, same_place: bool | None) -> str:
    if score is None:
        return "unknown"
    if same_place is True and score >= 70:
        return "strong"
    if same_place is True and score >= 50:
        return "plausible"
    if score < 35 or same_place is False:
        return "mismatch"
    return "weak"


def attach_confidence_fields(loc: dict) -> None:
    """Mutate location candidates with the latest confidence chip fields."""
    for c in [loc.get("primary")] + list(loc.get("candidates") or []):
        if not isinstance(c, dict):
            continue
        chip = candidate_confidence_label(c)
        c["confidence_label"] = chip["label"]
        c["confidence_note"] = chip["note"]
        c["confidence_level"] = chip["level"]
