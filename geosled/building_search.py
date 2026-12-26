"""v1.6 building-attribute search: prompt → OSM candidates → local visual ranking."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from . import photo_tools, ai as ai_module
from .hints import _norm, candidate_key, ensure_user_state, _haversine_m, _plain_display, _empty_address


def parse_prompt(prompt: str) -> dict:
    return photo_tools.parse_building_prompt(prompt)


def _tag_text(b: dict) -> str:
    tg = b.get("tags") or {}
    return " ".join(f"{k}={v}" for k, v in tg.items() if v is not None).lower()


def _building_levels(b: dict) -> int | None:
    tg = b.get("tags") or {}
    for k in ("building:levels", "levels"):
        m = re.search(r"\d+", str(tg.get(k) or b.get(k) or ""))
        if m:
            return int(m.group(0))
    h = re.search(r"\d+(?:[.,]\d+)?", str(tg.get("height") or b.get("height") or ""))
    if h:
        return int(round(float(h.group(0).replace(",", ".")) / 3.1))
    return None


def rank_buildings(buildings: list[dict], facets: dict, *, limit: int = 12) -> list[dict]:
    """Rank OSM buildings by explicitly known attributes, never inventing colours.

    OSM in many Russian towns has building:levels/building but lacks colour,
    roof:colour or building:material. We still return all candidates with a
    status: 'unverified_*' fields show what could not be checked. This lets the
    local vision/model compare actual panoramas instead of fabricating matches.
    """
    scored = []
    for b in buildings:
        tg = b.get("tags") or {}
        text = _tag_text(b)
        score, matched, missing, contradictions = 0.0, [], [], []
        material = str(tg.get("building:material") or "").lower()
        roof_shape = str(tg.get("roof:shape") or "").lower()
        roof_colour = str(tg.get("roof:colour") or "").lower()
        building_colour = str(tg.get("building:colour") or "").lower()
        btype = str(tg.get("building") or "").lower()
        lv = _building_levels(b)
        if facets.get("red_brick"):
            if material:
                if "brick" in material:
                    score += 2; matched.append("OSM: материал кирпичный")
                else:
                    contradictions.append(f"OSM материал = {material}")
                    score -= 2
            else:
                missing.append("материал (building:material) не указан в OSM")
        if facets.get("green_roof"):
            if roof_colour or roof_shape:
                if any(w in (roof_colour + " " + roof_shape) for w in ("green", "зел", "green_roof")):
                    score += 2; matched.append("OSM: крыша зелёная")
                elif roof_colour:
                    contradictions.append(f"OSM цвет крыши = {roof_colour}")
            else:
                missing.append("цвет/форма крыши не указаны в OSM")
        if facets.get("highrise"):
            if lv is not None:
                if lv >= 9:
                    score += 1.5; matched.append(f"OSM: {lv} этажей")
                else:
                    contradictions.append(f"OSM: {lv} этажей")
                    score -= 1.5
            else:
                missing.append("этажность не указана")
        for f in facets.get("facets") or []:
            kind, val = f.get("kind"), f.get("value")
            if kind == "тип" and val in ("church", "residential", "highrise"):
                if val == "church" and any(w in (btype + " " + text) for w in ("church", "chapel", "cathedral", "place_of_worship")):
                    score += 2; matched.append("OSM: церковь/храм")
                elif val == "residential" and btype in ("apartments", "residential", "dormitory", "house"):
                    score += 1; matched.append("OSM: жилой дом")
            if kind == "крыша" and val in ("flat", "pyramidal", "gabled", "dome") and roof_shape:
                if val == "pyramidal" and roof_shape not in ("pyramidal", "dome", "tower"):
                    contradictions.append(f"OSM roof:shape = {roof_shape}")
                    score -= 2
                elif val in roof_shape:
                    score += 2; matched.append(f"OSM: roof:shape = {roof_shape}")
            if kind in ("цвет", "крыша") and val in ("red", "green", "blue", "grey", "brown", "white"):
                colour = " ".join((roof_colour, building_colour)).lower()
                if colour and val in colour:
                    score += 1; matched.append(f"OSM: цвет {val}")
        score -= max(0, len(contradictions)) * 0.75
        # Buildings in the city need distance normalization, huge random
        # warehouse far away must not win because of a generic fallback score.
        distance = b.get("distance_m")
        if distance is not None:
            try:
                score += max(0.0, 1.0 - float(distance) / 3800.0)
            except (TypeError, ValueError):
                pass
        scored.append({"building": b, "score": round(score, 2),
                       "matched": matched, "missing": list(dict.fromkeys(missing)),
                       "contradictions": contradictions,
                       "levels": lv, "osm_tags": tg})
    scored.sort(key=lambda x: (-x["score"], x.get("levels") or 0))
    return scored[:max(1, int(limit))]


def prompt_to_candidate(building: dict, city: str, region: str, rank: dict, prompt: str) -> dict:
    tg = building.get("tags") or {}
    a = _empty_address()
    a["country"] = "Россия"
    a["region"] = str(tg.get("addr:state") or region or "")
    a["city"] = str(tg.get("addr:city") or city or "")
    a["street"] = str(tg.get("addr:street") or "")
    a["house"] = str(tg.get("addr:housenumber") or "")
    name = building.get("name") or (f"{a['street']} {a['house']}".strip() if a["street"] else "Здание")
    if "Объект OSM" in name or not name.strip():
        name = "Здание без названия (OSM)"
    precision = "house" if (a["street"] and a["house"]) else "street" if a["street"] else "city"
    b = {
        "id": "building:" + str(building.get("id") or f"{building.get('lat')},{building.get('lon')}"),
        "lat": float(building["lat"]), "lon": float(building["lon"]), "address": a,
        "display_name": f"{name}, {_plain_display(a)}" if _plain_display(a) else name,
        "precision": precision, "source": "OpenStreetMap · поиск здания по описанию",
        "score": 72, "confidence": "medium",
        "evidence": [f"OSM-здание по запросу: «{prompt}»"] + list(rank.get("matched") or [])[:3],
        "sources": ["OpenStreetMap", "Описание зданий", "Локальный ИИ"],
        "poi_name": name, "building_levels": rank.get("levels"),
        "building_attributes_missing": rank.get("missing") or [],
        "building_attributes_contradictions": rank.get("contradictions") or [],
        "building_prompt": prompt, "hint_matched": True,
    }
    if not rank.get("matched"):
        b["building_unverified"] = True
        b["evidence"].append("В OSM не найдено подтверждённых признаков материала/крыши; это только кандидат по местоположению.")
    if rank.get("missing"):
        b["building_attributes_missing"] = rank["missing"]
    if building.get("osm_url"):
        b["osm_url"] = building["osm_url"]
    return b


def prompt_queries(prompt: str, city: str, region: str) -> list[str]:
    """Only safe, map-searchable text queries (never auto-run arbitrary data)."""
    p = (prompt or "").strip()
    q = [f"{city} {p}".strip()]
    if "кирпич" in p:
        q.append(f"красный кирпичный дом {city}")
    if "крыш" in p and ("зелен" in p or "зелён" in p or "шатр" in p):
        q.append(f"дом с зелёной крышей {city}")
    return list(dict.fromkeys(q))
