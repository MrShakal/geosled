"""v1.7 Overpass Turbo–style scene search.

The local model writes its own query prompts from what it sees in the photo:
number of buildings, facade material/colour, roof colour/shape and floors.
Those prompts are compiled to Overpass QL (Turbo Wizard syntax is also shown
for opening on overpass-turbo.eu), run against Overpass API, and the returned
building footprints (``out geom``) are scored as spatial groups.

This is a local implementation of the Turbo features useful for GEOINT:
tag equality/regex/existence, boolean unions, ``around`` / ``area`` / ``bbox``,
``out geom`` (way + relation members), geometry measurement, limit/count,
shortcut-style place resolution, and Turbo URL generation.  It does not
pretend OSM has attributes that are absent in the data.
"""
from __future__ import annotations

import base64
import copy
import itertools
import statistics
import hashlib
import json
import math
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote_plus

import cv2
import numpy as np
import requests
from shapely.geometry import Polygon, MultiPolygon
from shapely.ops import unary_union

from . import ai as ai_module, config
from .hints import candidate_key, ensure_user_state, _haversine_m
from .tools import OVERPASS_ENDPOINTS
from .util import clean_text, now_iso

_cache_lock = threading.Lock()
_mem: dict[str, dict] = {}
_NO_DATA = "нет данных в OSM"


def _cache_file() -> Path:
    return config.CACHE_DIR / "overpass_turbo_cache.json"


def _read_cache() -> dict:
    try:
        data = json.loads(_cache_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_cache(cache: dict) -> None:
    try:
        config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _cache_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_cache_file())
    except Exception:
        pass


def run_query(ql: str, timeout: int = 55, use_cache: bool = True, ttl: int = 12 * 3600) -> dict:
    """Run an Overpass QL via public mirrors with cache and stale fallback."""
    q = (ql or "").strip()
    if not q:
        return {"status": "error", "error": "Пустой запрос Overpass QL.", "elements": []}
    key = hashlib.sha1(q.encode("utf-8")).hexdigest()
    now = time.time()
    if use_cache:
        hit = _read_cache().get(key)
        if hit and now - float(hit.get("ts") or 0) < ttl:
            return {**hit, "cached": True}
        with _cache_lock:
            mem = _mem.get(key)
            if mem and now - mem.get("ts", 0) < ttl:
                return {**mem, "cached": True}
    last = ""
    for endpoint in OVERPASS_ENDPOINTS:
        t0 = time.monotonic()
        try:
            r = requests.post(endpoint, data={"data": q}, timeout=(8, timeout),
                              headers={"User-Agent": "GeoSled/1.7 (local GEOINT; personal use)"})
            if r.status_code != 200:
                last = f"HTTP {r.status_code}"
                continue
            j = r.json()
            if not isinstance(j, dict) or not isinstance(j.get("elements"), list):
                last = "неожиданный ответ"
                continue
            result = {"status": "done", "elements": j["elements"], "count": len(j["elements"]),
                      "endpoint": endpoint, "query": q, "seconds": round(time.monotonic() - t0, 2),
                      "ts": now, "warning": str(j.get("remark") or "")[:240], "cached": False}
            with _cache_lock:
                _mem[key] = result
                cache = _read_cache()
                cache[key] = result
                if len(cache) > 150:
                    for old in sorted(cache, key=lambda k: cache[k].get("ts", 0))[:40]:
                        cache.pop(old, None)
                _write_cache(cache)
            return result
        except Exception as exc:
            last = str(exc)[:150]
            continue
    # stale cache (returns explicitly flagged)
    old = _read_cache().get(key)
    if old:
        return {**old, "cached": True, "stale": True,
                "warning": "Overpass сейчас недоступен; использован сохранённый результат."}
    return {"status": "error", "elements": [], "count": 0,
            "error": "Overpass API не ответил: " + (last or "нет ответа")}


def _area_from_result(geo_result: dict) -> tuple[str | None, str]:
    """Build an Overpass area id from GeoService/Nominatim normalized result."""
    ident = str(geo_result.get("id") or "")
    m = re.search(r"osm:relation:(\d+)", ident)
    if m:
        return f"360{m.group(1)}", f"area:id=360{m.group(1)}"
    return None, ""


def _parse_levels(tags: dict) -> int | None:
    for key in ("building:levels", "levels"):
        m = re.search(r"\d+", str(tags.get(key) or ""))
        if m:
            try:
                return int(m.group(0))
            except ValueError:
                pass
    h = re.search(r"\d+(?:[.,]\d+)?", str(tags.get("height") or ""))
    if h:
        try:
            return int(round(float(h.group(0).replace(",", ".")) / 3.1))
        except ValueError:
            pass
    return None


def _local_xy(lat: float, lon: float, lat0: float, lon0: float) -> tuple[float, float]:
    return ((lon - lon0) * 111_320 * math.cos(math.radians(lat0)),
            (lat - lat0) * 110_540)


def _xy_to_lonlat(x: float, y: float, lat0: float, lon0: float) -> tuple[float, float]:
    return (lat0 + y / 110_540.0, lon0 + x / (111_320 * max(0.15, math.cos(math.radians(lat0)))))


def _polygon_for_element(el: dict) -> tuple[Polygon | MultiPolygon | None, list[tuple[float, float]]]:
    """Return polygon + outer vertices (lon,lat) from `out geom` element."""
    typ = el.get("type")
    points: list[tuple[float, float]] = []
    polygons: list[Polygon] = []
    if typ == "way":
        geom = el.get("geometry") or []
        points = [(float(g["lon"]), float(g["lat"])) for g in geom if g and g.get("lat") is not None and g.get("lon") is not None]
        if len(points) >= 3:
            try:
                p = Polygon(points)
                if not p.is_valid:
                    p = p.buffer(0)
                if p.area > 0:
                    polygons.append(p)
            except Exception:
                pass
    elif typ == "relation":
        for member in el.get("members") or []:
            if member.get("type") != "way" or member.get("role") not in ("outer", "", None):
                continue
            geom = member.get("geometry") or []
            pts = [(float(g["lon"]), float(g["lat"])) for g in geom if g and g.get("lat") is not None and g.get("lon") is not None]
            if len(pts) >= 3:
                try:
                    p = Polygon(pts)
                    if not p.is_valid:
                        p = p.buffer(0)
                    if p.area > 0:
                        polygons.append(p)
                        points += pts
                except Exception:
                    pass
    if not polygons:
        return None, points
    try:
        merged = unary_union(polygons)
    except Exception:
        merged = polygons[0]
    return merged, points


def parse_building_geometries(elements: list[dict], center_lat: float, center_lon: float) -> list[dict]:
    """Measure ways/relations from `out geom` into local building records."""
    out = []
    seen = set()
    for el in elements or []:
        tags = el.get("tags") if isinstance(el.get("tags"), dict) else {}
        if not tags.get("building"):
            continue
        oid = f"{el.get('type')}/{el.get('id')}"
        if oid in seen:
            continue
        seen.add(oid)
        poly, vertices = _polygon_for_element(el)
        if not vertices:
            continue
        lat0 = sum(p[1] for p in vertices) / len(vertices)
        lon0 = sum(p[0] for p in vertices) / len(vertices)
        lx, ly = _local_xy(lat0, lon0, center_lat, center_lon)
        dist = math.hypot(lx, ly)
        area = 0.0
        perimeter = 0.0
        rect_short = rect_long = None
        orientation = None
        if poly is not None and not poly.is_empty:
            try:
                # Project to local planning coordinates for metric area.
                def proj(lon, lat):
                    return _local_xy(lat, lon, lat0, lon0)
                # shapely has geometry.transform in v2; fallback to manual area by local ring points
                local_ring = [_local_xy(lat, lon, lat0, lon0) for lon, lat in vertices]
                plocal = Polygon(local_ring)
                if not plocal.is_valid:
                    plocal = plocal.buffer(0)
                area = float(plocal.area)
                perimeter = float(plocal.length)
                if area > 0:
                    c = plocal.centroid
                    lat0, lon0 = _xy_to_lonlat(c.x, c.y, lat0, lon0)
                    lx, ly = _local_xy(lat0, lon0, center_lat, center_lon)
                    dist = math.hypot(lx, ly)
                rect = cv2.minAreaRect(np.asarray(local_ring, dtype=np.float32))
                rw, rh = rect[1]
                rect_short, rect_long = sorted([float(rw), float(rh)])
                orientation = round(float(rect[2]) % 180, 1)
            except Exception:
                pass
        levels = _parse_levels(tags)
        height = None
        hm = re.search(r"\d+(?:[.,]\d+)?", str(tags.get("height") or ""))
        if hm:
            try:
                height = float(hm.group(0).replace(",", "."))
            except ValueError:
                pass
        if height is None and levels:
            height = round(levels * 3.1, 1)
        street = str(tags.get("addr:street") or "")
        house = str(tags.get("addr:housenumber") or "")
        name = str(tags.get("name") or "").strip()
        address = ", ".join(x for x in (street, house) if x)
        display = name or address or str(tags.get("building") or "здание")
        if address and name:
            display = f"{name}, {address}"
        out.append({
            "id": oid, "type": el.get("type"), "osm_id": el.get("id"), "lat": round(lat0, 6), "lon": round(lon0, 6),
            "name": name, "address": address, "display_name": display,
            "levels": levels, "height_m": height, "area_m2": round(area, 1),
            "perimeter_m": round(perimeter, 1), "distance_m": round(dist, 1),
            "rect_short_m": round(rect_short, 1) if rect_short else None,
            "rect_long_m": round(rect_long, 1) if rect_long else None,
            "orientation_deg": orientation,
            "tags": tags, "polygon": [{"lat": lat, "lon": lon} for lon, lat in vertices],
            "osm_url": f"https://www.openstreetmap.org/{oid}",
        })
    out.sort(key=lambda x: x["distance_m"])
    return out


def analyze_scene_profile(job_dir: Path, state: dict) -> dict:
    """Have the VLM write a structured self-prompt: buildings, attributes, arrangement."""
    cache = job_dir / "overpass_scene.json"
    if cache.is_file():
        try:
            d = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("buildings") is not None:
                return d
        except Exception:
            pass
    img = job_dir / "preview.jpg"
    profile = {"buildings": [], "count": 0, "arrangement": "", "source": "fallback", "generated_at": now_iso()}
    if img.is_file() and ai_module.status(autostart=True).get("available"):
        prompt = (
            "Посмотри на фото. Перечисли РАЗДЕЛЬНЫЕ здания или отдельные башни/фасадные объёмы — "
            "не автомобили, не дорожные знаки, не магазины на первом этаже. Если комплекс состоит "
            "из нескольких визуально разных корпусов/башен с отдельными крышами, перечисли каждый. "
            "Строго JSON: {\"buildings\":[{\"order\":1,\"horizontal\":\"слева|в центре|справа\","
            "\"floors\":число или null,\"facade_colour\":\"...\",\"roof_colour\":\"...\",\"roof_shape\":\"...\","
            "\"facade_material\":\"brick|panel|plaster|other|null\",\"features\":\"...\",\"description\":\"...\"}],"
            "\"arrangement\":\"как расположены здания\",\"count\":число}. Не угадывай город и адрес. "
            "Если сомневаешься в числе — укажи наиболее вероятное по видимым крышам/корпусам."
        )
        try:
            messages = [
                {"role": "system", "content": "Ты — GEOINT-аналитик. Отвечай по-русски, только JSON."},
                {"role": "user", "content": prompt,
                 "images": [ai_module._image_b64(img, max_side=1024)]},
            ]
            raw = ai_module._post_chat(messages, fmt="json", timeout=170, num_predict=900)
            data = ai_module._json_from_text(raw)
            buildings = data.get("buildings") if isinstance(data.get("buildings"), list) else []
            norm = []
            for i, b in enumerate(buildings[:8]):
                if not isinstance(b, dict):
                    continue
                floors = b.get("floors")
                try:
                    floors = int(floors) if floors not in (None, "", 0) else None
                except (TypeError, ValueError):
                    floors = None
                norm.append({
                    "order": int(b.get("order") or i + 1), "horizontal": str(b.get("horizontal") or "")[:40],
                    "floors": floors, "facade_colour": str(b.get("facade_colour") or "")[:60],
                    "roof_colour": str(b.get("roof_colour") or "")[:60], "roof_shape": str(b.get("roof_shape") or "")[:80],
                    "facade_material": str(b.get("facade_material") or "")[:40],
                    "features": str(b.get("features") or "")[:300], "description": str(b.get("description") or "")[:400],
                })
            if norm:
                profile = {"buildings": norm, "count": len(norm), "arrangement": str(data.get("arrangement") or "")[:300],
                           "source": "qwen3-vl:4b-instruct", "model": ai_module._choose_model() or "", "generated_at": now_iso()}
        except Exception as exc:
            profile["error"] = str(exc)[:260]
    if not profile["buildings"]:
        # fallback from detected facade regions / overall AI analysis
        vo = job_dir / "vision_objects.json"
        objs = []
        try:
            objs = json.loads(vo.read_text(encoding="utf-8")).get("objects") or []
        except Exception:
            pass
        for o in objs:
            if o.get("class") != "building":
                continue
            profile["buildings"].append({"order": len(profile["buildings"]) + 1, "horizontal": "",
                                         "floors": o.get("floors_visible"), "facade_colour": o.get("facade_colour") or "",
                                         "roof_colour": o.get("roof_colour") or "", "roof_shape": o.get("roof_shape") or "",
                                         "facade_material": o.get("facade_material") or "", "features": "", "description": o.get("visual_summary") or ""})
        profile["count"] = len(profile["buildings"])
    try:
        cache.write_text(json.dumps(profile, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    return profile


def _norm_word(s: str) -> str:
    return str(s or "").lower().replace("ё", "е").strip()


def _material_value(text: str) -> str | None:
    t = _norm_word(text)
    if "кирпич" in t or "brick" in t:
        return "brick"
    if "панел" in t or "panel" in t:
        return "panel"
    if "штукатур" in t or "plaster" in t:
        return "plaster"
    if "бетон" in t or "concrete" in t or "монолит" in t:
        return "concrete"
    if "дер" in t or "wood" in t:
        return "wood"
    return None


def _colour_value(text: str) -> str | None:
    t = _norm_word(text)
    if "красн" in t or "red" in t:
        return "red"
    if "коричн" in t or "brown" in t or "беж" in t or "beige" in t:
        return "brown"
    if "бел" in t or "white" in t:
        return "white"
    if "сер" in t or "grey" in t or "gray" in t:
        return "grey"
    if "желт" in t or "yellow" in t or "orange" in t or "оранж" in t:
        return "yellow"
    if "зелен" in t or "green" in t:
        return "green"
    if "син" in t or "blue" in t:
        return "blue"
    if "черн" in t or "black" in t:
        return "black"
    return None


def _roof_shape_value(text: str) -> str | None:
    t = _norm_word(text)
    if "купол" in t or "dome" in t:
        return "dome"
    if "шатр" in t or "пирам" in t or "конус" in t or "остроконеч" in t:
        return "pyramidal|cone"
    if "плоск" in t or "flat" in t:
        return "flat"
    if "двускат" in t or "скат" in t or "gabled" in t or "щипц" in t:
        return "gabled|hipped"
    return None


def _quote(v: str) -> str:
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_overpass_plan(scene: dict, city: str, center_lat: float, center_lon: float,
                        radius_m: int = 3000, area_expr: str | None = None) -> dict:
    """Turn VLM observations into Turbo-style self-prompts and Overpass QL."

    Returns progressively relaxed query variants. The QL uses only public
    Overpass features, so the exact same query can be opened in Overpass Turbo.
    """
    obs = [b for b in (scene.get("buildings") or []) if isinstance(b, dict)]
    floors = sorted({int(b["floors"]) for b in obs if isinstance(b.get("floors"), int) and 1 <= b["floors"] <= 60})
    materials = sorted({m for m in (_material_value(b.get("facade_material") or b.get("description") or "") for b in obs) if m})
    fac_cols = sorted({m for m in (_colour_value(b.get("facade_colour") or "") for b in obs) if m})
    roof_cols = sorted({m for m in (_colour_value(b.get("roof_colour") or "") for b in obs) if m})
    roof_shapes = sorted({s for s in (_roof_shape_value(b.get("roof_shape") or b.get("description") or "") for b in obs) if s})
    count = len(obs) or int(scene.get("count") or 0)
    # A common single building or group: derive prompt summaries.
    prompts = {
        "kitchen": "Фото: " + str(count) + " зданий" + ("; этажность " + ", ".join(map(str, floors)) if floors else "")
                   + ("; материал " + ", ".join(materials) if materials else "")
                   + ("; фасады " + ", ".join(fac_cols) if fac_cols else "")
                   + ("; крыши " + ", ".join(roof_cols + roof_shapes) if roof_cols or roof_shapes else ""),
        "model": scene.get("source") or "vision",
        "buildings": obs,
        "city": city,
        "radius_m": radius_m,
        "auto_prompts": [],
        "variants": [],
    }
    prefix = f"[out:json][timeout:35];"
    # Spatial filter as Overpass `around` (works without area polygons) or an area if a relation is known.
    if area_expr:
        spatial = f"(area:{area_expr});"
        spatial_note = f"area({area_expr})"
        pre = f"area(id:{area_expr})->.searchArea;\n"
        sp = "(area.searchArea)"
        # area id of city relation from Nominatim; note `area:id=360...` is QL accepted on all current servers
        # Use `area.id` alternative is not needed.
    else:
        spatial_note = f"around:{int(radius_m)},{center_lat:.6f},{center_lon:.6f}"
        sp = f"(around:{int(radius_m)},{center_lat:.6f},{center_lon:.6f})"
        pre = ""
    base = f'(way["building"]{sp};relation["building"]{sp};);'
    out = "out geom;"
    variants = []
    def add(name: str, wizard: str, tag_filters: list[str], rationale: str = ""):
        joined = "".join(tag_filters)
        if not joined:
            ql = prefix + "\n" + pre + base + "\n" + out
        else:
            # All attribute filters must be ANDed on each element. Earlier
            # draft emitted one union member per tag, which is OR — wrong.
            ql = prefix + "\n" + pre + "(\n" + f'  way["building"]{joined}{sp};\n' + \
                 f'  relation["building"]{joined}{sp};\n);\n' + out
        variants.append({"name": name, "wizard": wizard, "ql": ql,
                         "turbo_url": "https://overpass-turbo.eu/?w=" + quote_plus(wizard) + "&R",
                         "rationale": rationale})
    # Level expressions (exact observed plus nearby tolerance):
    lv_re = "|".join(map(str, floors)) if floors else ""
    base_wiz = ("building in " + city) if not floors else ("building and building:levels~\"^(" + lv_re + ")$\" in " + city)
    # strict attributes
    filters = []
    if materials:
        filters.append('["building:material"~' + _quote("|".join(materials)) + "]")
    if fac_cols:
        filters.append('["building:colour"~' + _quote("|".join(fac_cols)) + "]")
    if roof_cols:
        # OSM roof:colour values usually words: red/green/brown/grey; don't include Russian in regex
        filters.append('["roof:colour"~' + _quote("|".join(roof_cols)) + "]")
    if roof_shapes:
        filters.append('["roof:shape"~' + _quote("|".join(roof_shapes)) + "]")
    if floors:
        filters.append('["building:levels"~' + _quote("^(" + lv_re + ")$") + "]")
    if filters:
        wiz_parts = []
        if materials:
            wiz_parts.append("building:material=" + next(iter(materials)))
        if fac_cols:
            wiz_parts.append("building:colour=" + next(iter(fac_cols)))
        if roof_cols:
            wiz_parts.append("roof:colour=" + next(iter(roof_cols)))
        if roof_shapes:
            wiz_parts.append('roof:shape~"^(' + next(iter(roof_shapes)) + ')$"')
        if floors:
            wiz_parts.append('building:levels~"^(' + lv_re + ')$"')
        wiz = " and ".join(["building"] + wiz_parts) + " in " + city
        add("strict", wiz, filters, "Все признаки из фото. В OSM часто нет цвета/материала — запрос может вернуть 0.")
    # structural: levels + building present (no colour/material) - usually real candidates
    if floors:
        exact_re = "|".join(str(x) for x in sorted(set(floors)))
        # ±2 floors: the 4B vision model often misses a floor by one or two.
        near_levels = sorted(set(floors + [max(1, x - d) for x in floors for d in (1, 2)] +
                                   [x + d for x in floors for d in (1, 2)]))
        near_re = "|".join(str(x) for x in near_levels)
        exact_filter = '["building:levels"~' + _quote("^(" + exact_re + ")$") + "]"
        near_filter = '["building:levels"~' + _quote("^(" + near_re + ")$") + "]"
        add("levels_exact", f'building and building:levels~"^({exact_re})$" in {city}', [exact_filter],
            "Только точная этажность из фото.")
        add("levels", f'building and building:levels~"^({near_re})$" in {city}', [near_filter],
            "Этажность ±1 (OSM округляет этажи по-разному). Цвет/материал проверяются по панорамам/ИИ.")
    # all buildings in radius for geometric comparison
    add("all", "building in " + city, [], "Все здания округи для поиска группы по числу/расположению.")
    prompts["variants"] = variants
    prompts["observed"] = {"floors": floors, "materials": materials, "facade_colours": fac_cols,
                           "roof_colours": roof_cols, "roof_shapes": roof_shapes, "count": count}
    prompts["spatial"] = spatial_note
    prompts["prefix"] = prefix + "\n" + pre
    mat_ru = {"brick": "кирпич", "panel": "панели", "plaster": "штукатурка", "concrete": "бетон", "wood": "дерево"}
    col_ru = {"red": "красный", "brown": "коричневый", "white": "белый", "grey": "серый", "yellow": "жёлтый",
              "green": "зелёный", "blue": "синий", "black": "чёрный"}
    shape_ru = {"dome": "купол", "pyramidal|cone": "шатровая/конус", "flat": "плоская", "gabled|hipped": "скатная"}
    prompts["auto_prompts"] = [
        f"На фото зданий: {count}; этажность: {', '.join(map(str, floors)) or 'не определена'}; "
        f"материал: {', '.join(mat_ru.get(x, x) for x in materials) or 'не определён'}; "
        f"фасады: {', '.join(col_ru.get(x, x) for x in fac_cols) or '—'}; "
        f"крыши: {', '.join([col_ru.get(x, x) for x in roof_cols] + [shape_ru.get(x, x) for x in roof_shapes]) or '—'}; "
        f"искать в {city}, радиус {radius_m} м."
    ]
    return prompts


def _intersection_poly(center_lat: float, center_lon: float, radius_m: int = 3000) -> list[float]:
    # bbox helper around a centre (for optional Turbo {{bbox}} usage/documentation)
    dlat = radius_m / 110_540.0
    dlon = radius_m / (111_320.0 * max(0.15, math.cos(math.radians(center_lat))))
    return [center_lat - dlat, center_lon - dlon, center_lat + dlat, center_lon + dlon]


def _attribute_hits(b: dict, obs: dict) -> tuple[float, list[str], list[str]]:
    tags = b.get("tags") or {}
    text = " ".join(str(v) for v in tags.values()).lower().replace("ё", "е")
    matched, missing = [], []
    score = 0.0
    target_mat = _material_value(obs.get("facade_material") or obs.get("description") or "")
    mat = _norm_word(tags.get("building:material") or tags.get("building:material:outer") or "")
    if target_mat:
        if mat:
            if target_mat in mat: score += 2; matched.append("материал совпал: " + mat)
            else: score -= 1
        else: missing.append("материал " + target_mat)
    target_roof = _colour_value(obs.get("roof_colour") or "")
    rc = _norm_word(tags.get("roof:colour") or "")
    if target_roof:
        if rc:
            if target_roof in rc: score += 2; matched.append("цвет крыши совпал: " + rc)
            else: score -= 1
        else: missing.append("цвет крыши " + target_roof)
    target_shape = _roof_shape_value(obs.get("roof_shape") or obs.get("description") or "")
    rs = _norm_word(tags.get("roof:shape") or "")
    if target_shape and rs:
        if any(x in rs for x in target_shape.split("|")): score += 2; matched.append("форма крыши: " + rs)
        else: score -= 0.5
    target_fac = _colour_value(obs.get("facade_colour") or "")
    fc = _norm_word(tags.get("building:colour") or "")
    if target_fac and fc:
        if target_fac in fc: score += 1; matched.append("цвет фасада: " + fc)
        else: score -= 0.5
    elif target_fac:
        missing.append("цвет фасада " + target_fac)
    return score, matched, missing


def _group_score_features(chosen: list[dict], scene: dict, floors: list[int], coords: dict, obs: list[dict]) -> dict:
    """Features for comparing a group of OSM footprints with the photo scene.

    VLM floor counts are noisy (a 6-floor building is often called 5/7/8).
    Therefore the architectural group priors — equal-height neighbours and a
    substantial footprint — are stronger than an exact per-building floor zip.
    Raw panorama comparison later arbitrates between the shortlisted group.
    """
    levels = [int(b["levels"]) for b in chosen if isinstance(b.get("levels"), (int, float))]
    if len(levels) != len(chosen) or not floors:
        level_fit, hom, spread_diff = 0.0, 0.0, 0.0
    else:
        md = abs(statistics.mean(levels) - statistics.mean(floors))
        std = statistics.pstdev(levels)
        spread_diff = abs((max(levels) - min(levels)) - (max(floors) - min(floors)))
        level_fit = max(0.0, 5.0 - md * 2.0 - spread_diff * 0.5)
        hom = 10.0 * (1.0 - min(1.0, std / 2.5))
    attrs = 0.0
    for b in chosen:
        hits, _, _ = _attribute_hits(b, obs[0] if obs else {})
        attrs += hits
    area = sum(float(b.get("area_m2") or 0) for b in chosen) / max(1, len(chosen))
    area_bonus = min(8.0, math.log10(max(10.0, area) / 100.0) * 5.5)
    pts = [coords[b["id"]] for b in chosen if b["id"] in coords]
    if len(pts) < 2:
        collinear, compact, spread = 0.0, 0.0, 0.0
    else:
        arrival = np.asarray(pts, dtype=float)
        cov = np.cov((arrival - arrival.mean(axis=0)).T)
        eig = sorted(np.linalg.eigvalsh(cov))
        collinear = min(1.0, max(0.0, (eig[-1] / max(1e-6, eig[0]) - 1.0) / 10.0))
        cx = sum(p[0] for p in pts) / len(pts); cy = sum(p[1] for p in pts) / len(pts)
        spread = max(math.hypot(x - cx, y - cy) for x, y in pts)
        compact = max(0.0, 1.0 - spread / 460.0)
    typ = sum(1 for b in chosen if str((b.get("tags") or {}).get("building") or "").lower()
              in ("apartments", "residential", "dormitory", "house")) * 0.7
    return {"floor_fit": level_fit, "homogeneity": hom, "area_bonus": area_bonus,
            "attributes": attrs, "collinearity_bonus": 3.0 * collinear, "compactness_bonus": 3.0 * compact,
            "type_bonus": typ, "spread_m": round(spread, 1), "area_mean_m2": round(area, 1),
            "floor_std": round(statistics.pstdev(levels), 2) if levels else None}


def score_groups(buildings: list[dict], scene: dict, *, max_radius_m: float = 460.0, limit: int = 10):
    """Compare *candidate groups of distinct buildings* with the photo scene.

    v1.8: for each anchor consider neighbourhood combinations (not only the
    nearest N−1). The correct group may contain a same-height building 100 m
    away while a taller building is 93 m away. Exact VLM floor guesses are
    down-weighted; uniform height and a large footprint describe a residential
    block much more reliably. Blind panorama matching validates shortlisted
    groups afterwards.
    """
    obs = [b for b in (scene.get("buildings") or []) if isinstance(b, dict)]
    n = max(1, min(4, int(scene.get("count") or len(obs) or 1)))
    floors = [int(b["floors"]) for b in obs if isinstance(b.get("floors"), (int, float)) and b["floors"] >= 2]
    if n == 1:
        for b in buildings:
            if not b.get("levels"):
                continue
            hits, matched, missing = _attribute_hits(b, obs[0] if obs else {})
            target_level = floors[0] if floors else None
            lvscore = 0.0
            if target_level and b.get("levels"):
                lvscore = 3 if b["levels"] == target_level else 1.5 if abs(b["levels"] - target_level) <= 1 else -2
            score = 42.0 + hits * 2 + lvscore
            yield {"anchor": b, "members": [b], "score": round(score, 2), "matched": matched,
                   "missing": missing, "floors": b.get("levels"), "count": 1,
                   "layout_note": "одно здание", "layout": {"spread_m": 0.0}}
        return
    # Looser pool: ±2 floors around VLM estimates. Exact levels still drive a
    # small bonus below; the pool must never lose the actual 6-floor block if
    # the model said 5/7/8.
    if floors:
        pool = [b for b in buildings if b.get("levels") and
                min(abs(int(b["levels"]) - f) for f in floors) <= 2]
    else:
        pool = [b for b in buildings if b.get("levels")]
    if not pool:
        return
    lat0 = sum(b["lat"] for b in pool) / len(pool); lon0 = sum(b["lon"] for b in pool) / len(pool)
    coords = {b["id"]: _local_xy(b["lat"], b["lon"], lat0, lon0) for b in pool}
    by_id = {b["id"]: b for b in pool}
    candidates = []
    seen_sets = set()
    shape_desc = str(scene.get("arrangement") or "").lower()
    for anchor in pool:
        ax, ay = coords[anchor["id"]]
        neighbours = []
        for b in pool:
            if b["id"] == anchor["id"]:
                continue
            bx, by = coords[b["id"]]
            d = math.hypot(bx - ax, by - ay)
            if d <= max_radius_m:
                neighbours.append((d, b))
        neighbours.sort(key=lambda x: x[0])
        if len(neighbours) < n - 1:
            continue
        nearest = [b for _, b in neighbours[:7]]
        for combo in itertools.combinations(nearest, n - 1):
            chosen = [anchor, *combo]
            member_ids = frozenset(b["id"] for b in chosen)
            if len(member_ids) != n or member_ids in seen_sets:
                continue
            seen_sets.add(member_ids)
            f = _group_score_features(chosen, scene, floors, coords, obs)
            row_bonus = f["collinearity_bonus"] if any(w in shape_desc for w in ("ряд", "лини", "параллел", "вдоль")) else f["collinearity_bonus"] * 0.4
            score = 28.0 + f["floor_fit"] + f["area_bonus"] + f["homogeneity"] + f["attributes"] + row_bonus + f["compactness_bonus"] + f["type_bonus"]
            candidates.append({"anchor": anchor, "members": chosen, "score": round(score, 2),
                               "matched": [], "missing": [], "floors": [b.get("levels") for b in chosen],
                               "count": n, "features": {k: round(v, 2) if isinstance(v, (float, int)) else v for k, v in f.items()},
                               "layout": {"collinearity": round(f["collinearity_bonus"] / 3.0, 2),
                                          "spread_m": f["spread_m"], "mean_area_m2": f["area_mean_m2"]},
                               "layout_note": "ряд/линия" if f["collinearity_bonus"] > 1.35 else "компактная группа"})
    candidates.sort(key=lambda x: -x["score"])
    out = []
    for g in candidates:
        # Distinct member sets only. Previously a 30 m centroid de-dup could
        # throw away the correct 3,1,5 group in favour of a wrongly paired 9-floor neighbour.
        gx = sum(b["lat"] for b in g["members"]) / len(g["members"])
        gy = sum(b["lon"] for b in g["members"]) / len(g["members"])
        g["center_lat"], g["center_lon"] = gx, gy
        out.append(g)
        if len(out) >= max(1, int(limit)):
            break
    yield from out

def _matches_rejection(place: dict, rejected: list[dict]) -> bool:
    """Exact key OR within 25 m of a rejected version (same building block)."""
    key = candidate_key(place)
    if any(candidate_key(x) == key for x in rejected if isinstance(x, dict)):
        return True
    display = str(place.get("display_name") or "").lower().replace("ё", "е")
    for x in rejected:
        if not isinstance(x, dict):
            continue
        # Same street address can produce slightly different centroid keys for
        # nearby group combinations. Compare the trailing address part too.
        parts = [p.strip() for p in str(x.get("label") or "").lower().replace("ё", "е").split(",") if p.strip()]
        tail = ", ".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "")
        if len(tail) >= 8 and re.search(r"\d", tail) and tail in display:
            return True
    try:
        lat, lon = float(place["lat"]), float(place["lon"])
    except Exception:
        return False
    for x in rejected:
        if not isinstance(x, dict) or x.get("lat") is None:
            continue
        try:
            if _haversine_m(lat, lon, float(x["lat"]), float(x["lon"])) <= 25.0:
                return True
        except Exception:
            continue
    return False


def _merge_traces(live: dict, local: dict) -> None:
    """Keep feedback events written while the worker was busy, chronological."""
    combined = list(live.get("decision_log") or [])
    seen = {(e.get("at"), e.get("stage"), e.get("title"), e.get("detail")) for e in combined if isinstance(e, dict)}
    for e in (local.get("decision_log") or []):
        if not isinstance(e, dict):
            continue
        key = (e.get("at"), e.get("stage"), e.get("title"), e.get("detail"))
        if key not in seen:
            combined.append(e)
            seen.add(key)
    combined.sort(key=lambda e: str(e.get("at") or ""))
    live["decision_log"] = combined[-260:]


def auto_search(job_id: str, svc, *, city: str | None = None, region: str | None = None, radius_m: int = 3000,
                prompt: str | None = None, max_groups: int = 10, progress=None,
                skip_groups: bool = False) -> dict:
    """Automatic full loop: scene → self-prompts → Overpass QL → groups → panoramas."""
    from . import visual_search, panorama as pano
    state = svc.store.get(job_id)
    if not state:
        raise KeyError("job not found")
    ensure_user_state(state)
    job_dir = svc.store.job_dir(job_id)
    def notify(**info):
        if progress:
            try:
                progress(info)
            except Exception:
                pass
    # Fast path: an exact address from a per-object Yandex crop is a strong
    # hypothesis on its own. Blind-check it with panoramas first; only if it
    # fails should the slower scene/Overpass wardrobe be opened.
    if skip_groups:
        from . import panorama_audit, trace
        existing_here = list((state.get("location") or {}).get("candidates") or [])
        if existing_here:
            notify(stage="panoramas", detail="Адрес найден реверс-поиском по автокропу; слепо проверяю его панорамами…")
            trace.append(state, "decision", "Адрес из реверс-поиска по объекту",
                         "Точный адрес получен автоматическим реверс-поиском (общий кадр или автокроп объекта); проверяю его панорамами без подсказок адреса.")
            audit = panorama_audit.audit_state(job_id, svc, state=state, max_candidates=min(6, len(existing_here)),
                                               max_points=3, progress=progress)
            merged = list((state.get("location") or {}).get("candidates") or [])
            rep2 = {"prompt": "Overpass-поиск не понадобился: адрес получен обратным поиском по объекту.",
                    "auto_prompts": [], "scene": None, "city": city or "", "region": region or "",
                    "center": None, "radius_m": 0, "plan": {"spatial": "реверс по автокропу", "variants": [], "prefix": ""},
                    "buildings_parsed": 0, "groups": [], "pano_audit": audit,
                    "top_candidates": [{"id": c.get("id"), "score": c.get("score"), "display_name": c.get("display_name"),
                                        "pano_quality": c.get("pano_quality"), "pano_best_score": c.get("pano_best_score")}
                                       for c in merged],
                    "status": "done" if merged else "empty", "generated_at": now_iso()}
            def save_fast(s: dict):
                ensure_user_state(s)
                loc2 = dict(s.get("location") or {})
                loc2["candidates"] = merged
                if merged:
                    loc2["primary"] = merged[0]; loc2["status"] = "done"; loc2["hint_error"] = None
                else:
                    loc2["primary"] = None; loc2["status"] = "not_found"
                    loc2["message"] = "Адрес из реверс-поиска по объекту не подтверждён панорамой; запускаю Overpass-поиск по сцене."
                s["location"] = loc2
                s["panoramas"] = state.get("panoramas") or s.get("panoramas") or {}
                s["pano_checks"] = state.get("pano_checks") or s.get("pano_checks") or {}
                s["overpass_turbo"] = rep2
                _merge_traces(s, state)
                try:
                    from .evidence_skills import attach_confidence_fields
                    attach_confidence_fields(loc2)
                except Exception:
                    pass
            state = svc.store.mutate(job_id, save_fast)
            return {"ok": True, "job": state, "report": rep2, "candidates": merged, "audit": audit}
    from . import trace
    # 1 Trusted geographic scope: user hints or hints recalled from this exact
    # photo hash. NEVER derive the Overpass city from a machine geocoder guess:
    # on a real check that moved the search to the wrong city and produced two
    # confidently wrong answers after panorama mismatches.
    hints = state.get("hints") or {}
    loc = state.get("location") or {}
    primary = loc.get("primary") or {}
    city = (city or hints.get("city") or "").strip()
    region = (region or hints.get("region") or "").strip()
    city_source = "реверс-поиск по автокропу объекта" if city and city != (hints.get("city") or "").strip() else ("подсказка пользователя / память фото" if city else "нет")
    if not city:
        # Without reliable city only blind-validate the ordinary candidates.
        notify(stage="panoramas", detail="Города нет в подсказках — проверяю обычные версии панорамами, без Overpass.")
        from . import panorama_audit
        trace.append(state, "scope", "Область Overpass не задана",
                     "В подсказках нет города, а машинный кандидат нельзя использовать как область поиска. "
                     "Сначала слепая панорамная сверка уже найденных версий; неподтверждённые будут скрыты.")
        try:
            audit = panorama_audit.audit_state(job_id, svc, state=state, max_candidates=6, max_points=3, progress=progress)
        except Exception as exc:
            audit = {"status": "error", "error": str(exc)[:300], "results": [], "checked_count": 0}
        merged = list((state.get("location") or {}).get("candidates") or [])
        loc2 = dict(state.get("location") or {})
        loc2["candidates"] = merged
        if merged:
            loc2["primary"] = merged[0]; loc2["status"] = "done"
        else:
            loc2["primary"] = None; loc2["status"] = "not_found"
            loc2["message"] = "Панорамы не подтвердили ни одну версию. Нужен город или ориентир для поиска по домам."
        report = {"prompt": "Поиск по контурам пропущен: нет надёжного города.", "auto_prompts": [],
                  "scene": None, "city": "", "center": None, "radius_m": 0,
                  "plan": {"spatial": "нет", "variants": [], "prefix": ""},
                  "buildings_parsed": 0, "groups": [], "pano_audit": audit,
                  "top_candidates": [{"id": c.get("id"), "score": c.get("score"), "display_name": c.get("display_name"),
                                      "pano_quality": c.get("pano_quality"), "pano_best_score": c.get("pano_best_score")}
                                     for c in merged],
                  "status": "needs_city", "generated_at": now_iso()}
        trace.append(state, "scope", "Итог без города", "Overpass Turbo не запускался; проверены только обычные версии.")
        def save_nocity(s):
            ensure_user_state(s)
            live_rej = (s.get("feedback") or {}).get("rejected") or []
            live_conf = s.get("feedback", {}).get("user_confirmed")
            live_ck = candidate_key(live_conf) if isinstance(live_conf, dict) else None
            allowed = [c for c in merged if candidate_key(c) == live_ck or not _matches_rejection(c, live_rej)]
            live_loc = dict(s.get("location") or {})
            live_loc["candidates"] = allowed
            if live_ck:
                live_loc["primary"] = next((c for c in allowed if candidate_key(c) == live_ck), live_conf)
            elif allowed:
                live_loc["primary"] = allowed[0]; live_loc["status"] = "done"
            else:
                live_loc["primary"] = None; live_loc["status"] = "not_found"
                live_loc["message"] = "Панорамы не подтвердили ни одну версию. Нужен город или ориентир для поиска по домам."
            s["location"] = live_loc
            s["panoramas"] = state.get("panoramas") or s.get("panoramas") or {}
            s["pano_checks"] = state.get("pano_checks") or s.get("pano_checks") or {}
            s["overpass_turbo"] = report
            _merge_traces(s, state)
            try:
                from .evidence_skills import attach_confidence_fields
                attach_confidence_fields(live_loc)
            except Exception:
                pass
        state = svc.store.mutate(job_id, save_nocity)
        return {"ok": True, "job": state, "report": report, "candidates": merged, "audit": audit}
    # 2 Derive the bounded area from the city gazetteer only.
    anchor = None; geo_area_expr = None
    trace.append(state, "scope", "Город для Overpass", f"«{city}» ({city_source}); область ограничена справочником городов и Nominatim, не текущим POI.")
    try:
        anchor = svc.hint_locator._hint_anchor({"city": city, "region": region}, city, region)
    except Exception:
        anchor = None
    try:
        from .geo import get_geo
        hits = get_geo().search(f"{city}, {region}" if region else city, 3)
        for h in hits:
            if h.get("type") in ("administrative", "city", "town", "village", "municipality") or h.get("category") in ("boundary", "place"):
                area, _ = _area_from_result(h)
                if area:
                    geo_area_expr = area
                    if anchor is None:
                        anchor = {"lat": h["lat"], "lon": h["lon"]}
                    break
    except Exception:
        pass
    centre = anchor
    if not centre or centre.get("lat") is None:
        trace.append(state, "scope", "Город не найден в справочнике", f"«{city}» не дал координат; Overpass не запускался.")
        return {"ok": False, "error": "Город из подсказки не найден в справочнике; Overpass не запускался."}
    # 3 Scene analysis only when a reliable area exists.
    scene = analyze_scene_profile(job_dir, state)
    prompt_text = "На фото зданий: " + str(scene.get("count") or 0) + "; этажность: " + (" ,".join(str(x.get("floors")) for x in (scene.get("buildings") or []) if x.get("floors")) or "—")
    trace.append(state, "scene", "Локальный ИИ описал здания на фото", prompt_text + ". Это гипотеза восприятия; этажи могут ошибаться на 1–2.", {"count": scene.get("count")})
    notify(stage="overpass", detail=f"ИИ описал сцену ({scene.get('count') or 0} объёмов); составляю запросы Overpass Turbo…")
    lat, lon = float(centre["lat"]), float(centre["lon"])
    # If the user gave a clue/answer intersection, geocode it and use a smaller around.
    clue = str(hints.get("clue") or "").strip()
    if clue and not hints.get("answer"):
        try:
            from .geo import get_geo
            gh = get_geo().search(f"{clue}, {city}", 2)
            if gh:
                lat, lon = float(gh[0]["lat"]), float(gh[0]["lon"])
                radius_m = min(radius_m, 1200)
        except Exception:
            pass
    # 3 build plan
    plan = build_overpass_plan(scene, city, lat, lon, radius_m=radius_m, area_expr=None)
    if area_expr := geo_area_expr:
        try:
            # area id path: query using area(id:360...)->.searchArea; (area.searchArea)
            plan = build_overpass_plan(scene, city, lat, lon, radius_m=radius_m, area_expr=area_expr)
        except Exception:
            plan = build_overpass_plan(scene, city, lat, lon, radius_m=radius_m, area_expr=None)
    # 4 execute variants. Strict may be empty because OSM often lacks colour
    # tags; levels query carries most useful candidates. The huge "all" query
    # is only a last resort, saving minutes on a city area.
    variants = plan.get("variants") or []
    # If area-based query fails (rare area id), fallback to around variant.
    runs = []
    all_elements: list[dict] = []
    for v in [x for x in variants if x["name"] != "all"]:
        # Only the broad floors/window query is actually sent. In live data
        # strict (colours) was always 0 and levels_exact once queued for almost
        # 3 minutes while levels returned a superset in 57 s. Filtering exact
        # floors happens locally on the received geometry.
        if v["name"] != "levels":
            runs.append({"name": v["name"], "wizard": v["wizard"], "turbo_url": v["turbo_url"],
                         "status": "skipped", "count": 0,
                         "error": "Не запускался отдельно: используется общий запрос levels; точные признаки фильтруются локально.",
                         "ql": v["ql"]})
            continue
        notify(stage="overpass", detail=f"Overpass Turbo: выполняю запрос «{v['name']}»…")
        res = run_query(v["ql"], timeout=55)
        if isinstance(res, dict) and res.get("status") != "done" and "area" in v.get("ql", ""):
            # retry around variant by replacing area refs
            v2 = v.copy(); v2["ql"] = re.sub(r"area\(id:\d+\)->\.searchArea;\n", "", v2["ql"])
            v2["ql"] = v2["ql"].replace("(area.searchArea)", f"(around:{radius_m},{lat:.6f},{lon:.6f})")
            res = run_query(v2["ql"], timeout=55)
        runs.append({"name": v["name"], "wizard": v["wizard"], "turbo_url": v["turbo_url"],
                     "status": res.get("status") if isinstance(res, dict) else "error",
                     "count": len(res.get("elements") or []) if isinstance(res, dict) else 0,
                     "error": res.get("error") if isinstance(res, dict) else "", "ql": v["ql"]})
        if isinstance(res, dict) and res.get("status") == "done":
            all_elements.extend(res.get("elements") or [])
        trace.append(state, "overpass", f"Overpass Turbo · {v['name']}",
                     f"Статус: {res.get('status')}; элементов: {len(res.get('elements') or [])}; "
                     f"область: {plan.get('spatial')}; запрос: {v['wizard']}",
                     {"name": v["name"], "status": res.get("status"), "count": len(res.get("elements") or [])})
    trace.append(state, "overpass", "Получена геометрия зданий",
                 f"Запрошено out geom; разобрано контуров: {len({x.get('type','') + '/' + str(x.get('id')) for x in all_elements if isinstance(x.get('tags'), dict) and x.get('tags', {}).get('building')})}.")
    # 5 parse geometry & group ranking
    buildings = parse_building_geometries(all_elements, lat, lon)
    # dedupe by id
    bb = {b["id"]: b for b in buildings}
    buildings = list(bb.values())
    # Generate a larger pool because user-rejected groups must not come back.
    groups = list(score_groups(buildings, scene, max_radius_m=460.0, limit=max_groups * 4))
    all_variant = next((x for x in variants if x["name"] == "all"), None)
    if not groups and all_variant is not None:
        res = run_query(all_variant["ql"], timeout=55)
        runs.append({"name": "all", "wizard": all_variant["wizard"], "turbo_url": all_variant["turbo_url"],
                     "status": res.get("status") if isinstance(res, dict) else "error",
                     "count": len(res.get("elements") or []) if isinstance(res, dict) else 0,
                     "error": res.get("error") if isinstance(res, dict) else "", "ql": all_variant["ql"]})
        if isinstance(res, dict) and res.get("status") == "done":
            all_elements.extend(res.get("elements") or [])
            buildings = list({b["id"]: b for b in parse_building_geometries(all_elements, lat, lon)}.values())
            groups = list(score_groups(buildings, scene, max_radius_m=460.0, limit=max_groups * 4))
    elif all_variant is not None:
        runs.append({"name": "all", "wizard": all_variant["wizard"], "turbo_url": all_variant["turbo_url"],
                     "status": "skipped", "count": 0,
                     "error": "Не запускался: уровневых кандидатов уже достаточно для сравнения групп.",
                     "ql": all_variant["ql"]})
    # 6 Build candidates. Rejected groups (same rounded coordinates) are
    # excluded so an automatic rerun never resurrects a version you rejected.
    rejected_list = (state.get("feedback") or {}).get("rejected") or []
    rejected_keys = {candidate_key(x) for x in rejected_list
                     if isinstance(x, dict) and x.get("lat") is not None}
    usable_groups = []
    for g in groups:
        key = candidate_key({"lat": round(g["center_lat"], 6), "lon": round(g["center_lon"], 6)})
        rejected_here = (state.get("feedback") or {}).get("rejected") or []
        group_names = "; ".join(str(m.get("display_name") or m.get("address") or "").lower().replace("ё", "е")
                                for m in g["members"])
        label_rejected = False
        for x in rejected_here:
            if not isinstance(x, dict):
                continue
            parts = [p.strip() for p in str(x.get("label") or "").lower().replace("ё", "е").split(",") if p.strip()]
            tail = ", ".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "")
            if len(tail) >= 8 and re.search(r"\d", tail) and tail in group_names:
                label_rejected = True
                break
        if label_rejected or key in rejected_keys or _matches_rejection({"lat": round(g["center_lat"], 6), "lon": round(g["center_lon"], 6)}, rejected_here):
            continue
        usable_groups.append(g)
        if len(usable_groups) >= max_groups:
            break
    groups = usable_groups
    notify(stage="groups", detail=f"Overpass: получено {len(buildings)} контуров; сравниваю группы домов…")
    trace.append(state, "groups", "Сравнение групп зданий",
                 f"Контуров OSM: {len(buildings)}; отброшено отклонённых/повторных гипотез: {len(rejected_keys)}; "
                 f"в шорт-лист вошло групп: {len(groups)}. "
                 + " | ".join(f"{idx+1}) {g['anchor'].get('display_name')} [{','.join(str(x) for x in g.get('floors', []))}] "
                              f"балл {round(g.get('score', 0), 1)}" for idx, g in enumerate(groups[:3])))
    candidates = []
    for i, g in enumerate(groups):
        anchor_b = g["anchor"]; members = g["members"]
        addr = {"country": "Россия", "region": region, "district": "", "city": city,
                "street": str(anchor_b.get("tags", {}).get("addr:street") or ""),
                "house": str(anchor_b.get("tags", {}).get("addr:housenumber") or ""), "postcode": ""}
        # Multiple OSM ways may share one postal address (different корпуса),
        # so append short OSM ids to avoid indistinguishable duplicate names.
        names = []
        for m in members:
            nm = m.get("display_name") or m.get("id")
            if names.count(nm) or sum(1 for x in members if (x.get("display_name") or x.get("id")) == nm) > 1:
                nm = f"{nm} [{m['id']}]"
            names.append(nm)
        display = f"Группа из {len(members)} зданий: " + "; ".join(names)[:300]
        c = {"id": "overpass-group:" + ",".join(m["id"] for m in members)[:200], "lat": round(g["center_lat"], 6),
             "lon": round(g["center_lon"], 6), "address": addr, "display_name": display[:420],
             "precision": "street" if addr["street"] else "city", "source": "Overpass Turbo · сравнение групп зданий",
             # Comparable 72-point raw score is rescaled to the common 0..100
             # candidate scale; geometry group result is stronger than a lone
             # reference POI and deserves to be shown first.
             # raw score: ~45 base + levels + attributes + layout. Normalize
             # against the practical maximum (~72) so a strong geometric group
             # is comparable and can beat a lone reference POI.
             "score": int(max(50, min(94, round(g["score"] / 58.0 * 100)))),
             "confidence": "medium",
             "evidence": [f"Группа из {len(members)} зданий; этажность OSM: {g.get('floors')}",
                          f"Геометрическое сходство сцены: {round(g.get('score', 0) / 58.0 * 100)}% "
                          f"(сырой балл {g.get('score')} из ~58); расположение: {g.get('layout_note')}; "
                          f"типичная площадь {round((g.get('layout') or {}).get('mean_area_m2') or 0)} м²",
                          "Члены: " + "; ".join(names)[:240]],
             "sources": ["OpenStreetMap/Overpass", "Геометрия зданий", "Локальный ИИ", "Фото"],
             "group": {"count": len(members), "members": [{"id": m["id"], "display_name": m.get("display_name"),
                                                           "levels": m.get("levels"), "area_m2": m.get("area_m2"),
                                                           "rect_long_m": m.get("rect_long_m"), "rect_short_m": m.get("rect_short_m"),
                                                           "orientation_deg": m.get("orientation_deg"), "tags": m.get("tags")}
                                                          for m in members],
                       "layout": g.get("layout"), "score": g.get("score")},
             "hint_matched": True, "overpass_scene": True}
        if _matches_rejection(c, rejected_list):
            # Already rejected by the user (same point or same street tail).
            continue
        candidates.append(c)
        g["candidate"] = c
    # 7 Merge with active candidates, then blindly validate the shortlist with
    # several nearby panoramas for EVERY candidate. No manual button is needed:
    # this runs in the background AutoPilot after upload and after hints.
    existing = [c for c in ((state.get("location") or {}).get("candidates") or [])
                if isinstance(c, dict) and candidate_key(c) not in rejected_keys]
    by_key = {candidate_key(c): c for c in existing}
    for c in candidates:
        by_key[candidate_key(c)] = c
    merged = sorted(by_key.values(), key=lambda c: -int(c.get("score") or 0))[:max(10, max_groups + 2)]
    confirmed = (state.get("feedback") or {}).get("user_confirmed")
    old_primary = (state.get("location") or {}).get("primary")
    keep_confirmed = None
    if isinstance(confirmed, dict) and confirmed.get("lat") is not None:
        key = candidate_key(confirmed)
        keep_confirmed = by_key.get(key) or old_primary
    if keep_confirmed is not None:
        merged = [keep_confirmed] + [c for c in merged if candidate_key(c) != candidate_key(keep_confirmed)]
    # Work on the live state map while scanning; the store is written once at
    # the end. Progress updates go through the AutoPilot callback.
    state.setdefault("location", {})["candidates"] = merged
    if merged:
        state["location"]["primary"] = keep_confirmed if keep_confirmed is not None else merged[0]
    audit = {"status": "skipped", "checked_count": 0, "results": []}
    try:
        from . import panorama_audit
        audit = panorama_audit.audit_state(job_id, svc, state=state, max_candidates=min(8, max(1, len(merged))),
                                           max_points=3, progress=progress)
        merged = list((state.get("location") or {}).get("candidates") or [])
    except Exception as exc:
        # Audit failure must not wipe geometry candidates.
        audit = {"status": "error", "error": str(exc)[:300], "results": []}
    try:
        from .evidence_skills import attach_confidence_fields
        attach_confidence_fields({"primary": merged[0] if merged else None, "candidates": merged})
    except Exception:
        pass
    if merged:
        best = merged[0]
        trace.append(state, "decision", "Итог автопоиска",
                     f"Ответ: «{str(best.get('display_name') or '')[:220]}»; балл {best.get('score')}; "
                     f"панорама {best.get('pano_quality') or 'нет вердикта'} {best.get('pano_best_score') if best.get('pano_best_score') is not None else '—'}%. "
                     f"Показано проверенных кандидатов: {len(merged)}.",
                     {"score": best.get("score"), "pano_quality": best.get("pano_quality")})
    else:
        trace.append(state, "decision", "Надёжный ответ не найден",
                     "Панорамная сверка не подтвердила ни одного кандидата; ложный ответ не показывается.")
    report = {"prompt": prompt or plan.get("auto_prompts", [""])[0], "auto_prompts": plan.get("auto_prompts"),
              "scene": scene, "city": city, "center": {"lat": lat, "lon": lon}, "radius_m": radius_m,
              "plan": {"spatial": plan.get("spatial"), "variants": runs, "prefix": plan.get("prefix")},
              "buildings_parsed": len(buildings), "groups": [g for g in groups],
              "top_candidates": [{"id": c["id"], "score": c.get("score"), "display_name": c.get("display_name"),
                                  "pano_quality": c.get("pano_quality"), "pano_best_score": c.get("pano_best_score")}
                                 for c in merged],
              "pano_audit": audit, "rejected_filtered": len(rejected_keys),
              "status": "done" if merged else "empty", "generated_at": now_iso()}
    # Persist live state: user may confirm or reject while the worker is busy.
    def save(s: dict):
        ensure_user_state(s)
        live_rej_list = [x for x in (s.get("feedback", {}).get("rejected") or []) if isinstance(x, dict)]
        live_rejected = {candidate_key(x) for x in live_rej_list if x.get("lat") is not None}
        live_conf = s.get("feedback", {}).get("user_confirmed")
        live_ck = candidate_key(live_conf) if isinstance(live_conf, dict) else None
        allowed = [c for c in merged if candidate_key(c) == live_ck or not _matches_rejection(c, live_rej_list)]
        loc2 = dict(s.get("location") or {})
        loc2["candidates"] = allowed
        if live_ck:
            old = (s.get("location") or {}).get("primary")
            kp = next((c for c in allowed if candidate_key(c) == live_ck), old or live_conf)
            if kp and all(candidate_key(c) != candidate_key(kp) for c in allowed):
                allowed.insert(0, kp); loc2["candidates"] = allowed
            loc2["primary"] = kp
        elif allowed:
            loc2["primary"] = allowed[0]
        if allowed:
            loc2["status"] = "done"; loc2["hint_error"] = None
        s["location"] = loc2
        s["panoramas"] = state.get("panoramas") or s.get("panoramas") or {}
        s["pano_checks"] = state.get("pano_checks") or s.get("pano_checks") or {}
        s["overpass_turbo"] = report
        _merge_traces(s, state)
        disc = s.setdefault("discovered", [])
        keys = {candidate_key(x) for x in disc if isinstance(x, dict)}
        for c in allowed:
            if candidate_key(c) not in keys and candidate_key(c) not in live_rejected:
                disc.append(copy.deepcopy(c)); keys.add(candidate_key(c))
        if len(disc) > 55:
            del disc[:-55]
        try:
            from .evidence_skills import attach_confidence_fields
            attach_confidence_fields(loc2)
        except Exception:
            pass
        s["updated_at"] = now_iso()
    state = svc.store.mutate(job_id, save)
    return {"ok": True, "job": state, "report": report, "candidates": merged, "audit": audit}

def overpass_turbo_link(ql: str) -> str:
    """Build a link that opens raw QL on overpass-turbo.eu (the Q parameter is URL-encoded)."""
    return "https://overpass-turbo.eu/?Q=" + quote_plus(ql) + "&R"
