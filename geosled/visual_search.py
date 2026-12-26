"""v1.6: automatic multi-object vision analysis and attribute-driven building search.

Buildings and vehicles are detected automatically on upload; the local vision
model labels architectural attributes; the user's building description becomes
an OSM Overpass query and the best candidates get panorama comparisons.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import requests

from . import ai as ai_module, photo_tools, panorama as pano_module
from .building_search import parse_prompt, rank_buildings, prompt_to_candidate
from .hints import (candidate_key, ensure_user_state, _haversine_m, _empty_address, _plain_display,
                    _tokens, _norm)
from .util import clean_text, now_iso

_auto_lock = threading.Lock()


def _objects_path(job_dir: Path) -> Path:
    return job_dir / "vision_objects.json"


def _region_jpeg(image: Path, box: list[int], max_side: int = 760) -> bytes:
    im = cv2.imread(str(image))
    if im is None:
        raise ValueError("image missing")
    h, w = im.shape[:2]
    x0, y0, x1, y1 = [int(v) for v in box]
    x0, x1 = max(0, min(w - 1, x0)), max(1, min(w, x1))
    y0, y1 = max(0, min(h - 1, y0)), max(1, min(h, y1))
    crop = im[y0:y1, x0:x1]
    if crop.size == 0:
        raise ValueError("empty region")
    scale = min(1.6, max_side / max(1, max(crop.shape[:2])))
    if scale < 1.0:
        crop = cv2.resize(crop, None, None, scale, scale, interpolation=cv2.INTER_AREA)
    return cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()


def _describe_region(image: Path, obj: dict, whole_summary: str = "") -> dict:
    """Local vision pass over a cropped object; maps to concise semantic labels."""
    img = _region_jpeg(image, obj["box"])
    system = ("Ты — GEOINT-ассистент. Опиши только выбранный фрагмент. "
              "Не угадывай город и адрес; речь только о визуальных признаках. Верни JSON без markdown. "
              "Отвечай по-русски.")
    cls = obj.get("class") or "object"
    is_building = cls == "building"
    fields = (
        '"colours": ["основные цвета"], "roof_colour": "цвет крыши или null", "roof_shape": "форма крыши или null", '
        '"facade_material": "кирпич/белый/серый панельный/... или null (только если видно)", '
        '"floors_visible": 0, "features": ["окна, балконы, этажность, вывески, уникальные детали"], '
        '"generic": false'
        if is_building else
        '"short": "название или тип", "colours": [], "features": ["что видно"]'
    )
    prompt = f"Фрагмент с классом «{cls}». Опиши его для поиска места съёмки. Контекст всего кадра: {whole_summary[:300]}\n" \
             f"Верни JSON: {{{fields}, \"summary\": \"одна фраза\"}}."
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": prompt,
                 "images": [base64.b64encode(img).decode("ascii")]}]
    try:
        raw = ai_module._post_chat(messages, fmt="json", timeout=120, num_predict=300)
        data = ai_module._json_from_text(raw)
    except Exception as exc:
        data = {"summary": "", "error": str(exc)[:200]}
    out = dict(obj)
    out["analysis"] = data
    if is_building:
        out["colours"] = data.get("colours") if isinstance(data.get("colours"), list) else []
        out["roof_colour"] = data.get("roof_colour") or obj.get("roof_colour") or "не определено"
        out["roof_shape"] = data.get("roof_shape") or None
        out["facade_material"] = data.get("facade_material") or obj.get("appearance") or "не определено"
        out["floors_visible"] = data.get("floors_visible") or None
        out["label"] = "здание/дом"
        out["visual_summary"] = str(data.get("summary") or "")
    else:
        out["visual_summary"] = str(data.get("summary") or (data.get("short") or ""))
    return out


def analyze_photo_objects(job_dir: Path, state: dict, *, job_id: str | None = None) -> dict:
    """Detect cars/people/signs and approximate buildings; label crops locally."""
    file_block = state.get("file") or {}
    image = job_dir / str(file_block.get("original") or "original.jpg")
    if not image.is_file():
        raise FileNotFoundError("original photo missing")
    det = photo_tools.detect_auto_objects(image, conf_threshold=0.22)
    objects = list(det.get("objects") or [])
    # Only buildings are worth vision labelling when there are many cars.
    buildings = [o for o in objects if o.get("class") == "building"]
    buildings.sort(key=lambda o: -float(o.get("confidence", 0)))
    labels = []
    st = ai_module.status(autostart=True)
    if st.get("available"):
        whole = str(((state.get("ai") or {}).get("analysis") or {}).get("summary") or "")
        for o in buildings[:3]:  # first three largest regions
            labels.append(_describe_region(image, o, whole)[ "analysis"])
        for i, o in enumerate(buildings[:3]):
            if labels[i] and not labels[i].get("error"):
                o["analysis"] = labels[i]
                o["colours"] = labels[i].get("colours") if isinstance(labels[i].get("colours"), list) else []
                o["roof_colour"] = labels[i].get("roof_colour") or o.get("roof_colour")
                o["roof_shape"] = labels[i].get("roof_shape")
                o["facade_material"] = labels[i].get("facade_material") or o.get("appearance")
                o["floors_visible"] = labels[i].get("floors_visible")
                o["visual_summary"] = str(labels[i].get("summary") or "")
    # Give COCO objects stable ids.
    for i, o in enumerate(objects):
        if not o.get("id"):
            o["id"] = f"{'auto' if o.get('approx') else 'det'}:{o.get('class')}:{i}"
    out = {"status": "done", "engine": det.get("engine"), "objects": objects, "count": len(objects),
           "width": det.get("width"), "height": det.get("height"),
           "building_regions_are_approximate": True, "generated_at": now_iso()}
    job_dir.mkdir(parents=True, exist_ok=True)
    _objects_path(job_dir).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def objects_for_job(job_dir: Path) -> dict | None:
    p = _objects_path(job_dir)
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return None


def _region_overlay(base: Path, image: Path, obj: dict, dst: Path) -> Path:
    """Draw accent box for the selected object on a diagnostic image."""
    im = cv2.imread(str(image))
    if im is None:
        return base
    x0, y0, x1, y1 = obj.get("box") or [0, 0, 1, 1]
    thick = max(2, int(min(im.shape[:2]) * .004))
    color = (40, 170, 120) if obj.get("class") == "building" else (70, 140, 250)
    cv2.rectangle(im, (x0, y0), (x1, y1), color, thick)
    label = str(obj.get("label") or obj.get("class") or "объект")
    cv2.putText(im, label[:28], (x0 + 5, max(22, y0 - 8)), cv2.FONT_HERSHEY_SIMPLEX, .65, (15, 20, 20), 3, cv2.LINE_AA)
    cv2.putText(im, label[:28], (x0 + 5, max(22, y0 - 8)), cv2.FONT_HERSHEY_SIMPLEX, .65, (245, 245, 235), 1, cv2.LINE_AA)
    cv2.imwrite(str(dst), im, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return dst


def _building_color_similarity(prompt_facets: dict, obj: dict) -> float:
    """Text-level heuristic score (0..1), explicitly not ground truth."""
    text = " ".join(str(x) for x in (
        obj.get("facade_material"), obj.get("roof_colour"), obj.get("roof_shape"),
        obj.get("visual_summary"), " ".join(obj.get("colours") or []),
    )).lower().replace("ё", "е")
    good = 0
    total = 0
    if prompt_facets.get("red_brick"):
        total += 1
        if any(w in text for w in ("кирпич", "красн", "кирпичн", "brick")) and "не " not in text[:30]:
            good += 1
    if prompt_facets.get("green_roof"):
        total += 1
        rc = str(obj.get("roof_colour") or "").lower().replace("ё", "е")
        if any(w in rc or w in text for w in ("зелен", "зел", "green")):
            good += 1
        elif rc and rc not in ("не определено", "none", "unknown"):
            return 0.0
    return good / max(1, total)


def building_prompt_search(job_id: str, svc, prompt: str, *, max_check: int = 4) -> dict:
    """Run prompt -> Overpass buildings -> local visual rank -> panoramas.

    Returns a report and also saves the candidate list into the job under
    `building_search` so the normal location UI can show it.
    """
    state = svc.store.get(job_id)
    if not state:
        raise KeyError("job not found")
    ensure_user_state(state)
    facets = parse_prompt(prompt)
    hints = state.get("hints") or {}
    loc = state.get("location") or {}
    city = str(hints.get("city") or (loc.get("primary") or {}).get("address", {}).get("city") or "").strip()
    region = str(hints.get("region") or (loc.get("primary") or {}).get("address", {}).get("region") or "").strip()
    # Require a city or anchor to keep the OSM query bounded. Use a confirmed
    # city as the centre if present; otherwise try a geocoder hit from location.
    if not city and loc.get("primary"):
        city = str((loc["primary"].get("address") or {}).get("city") or "").strip()
    if not city:
        return {"ok": False, "error": "Для поиска зданий нужен город или подтверждённая городская область."}
    # Always anchor the OSM area on the country/town gazetteer's city point,
    # not on a previously picked POI: a "Перекрёсток" shop can lie outside the
    # real city limits. This was a v1.5 prototype bug (0 buildings returned).
    anchor = svc.hint_locator._hint_anchor(normalize_hint_with_city(hints, city), city, region)
    lat, lon = ((anchor or {}).get("lat"), (anchor or {}).get("lon"))
    if lat is None or lon is None:
        pa = loc.get("primary") or {}
        lat, lon = pa.get("lat"), pa.get("lon")
    if lat is None or lon is None:
        return {"ok": False, "error": "Не найдены координаты города для поиска зданий."}
    try:
        tool = svc.tool_for_school if False else None
    except Exception:
        tool = None
    from .tools import GeoTools
    gt = GeoTools()
    radius, limit = 3000, 120
    try:
        raw = gt.overpass(float(lat), float(lon), radius, "buildings", limit=limit)
    except Exception as exc:
        return {"ok": False, "error": f"Overpass не ответил: {exc}"}
    buildings = list(raw.get("results") or [])
    ranked = rank_buildings(buildings, facets, limit=min(12, len(buildings)))
    job_dir = svc.store.job_dir(job_id)
    # Local object analysis may already exist; run if absent.
    objs = objects_for_job(job_dir)
    if not objs:
        try:
            objs = analyze_photo_objects(job_dir, state, job_id=job_id)
        except Exception:
            objs = {"objects": []}
    building_objs = [o for o in objs.get("objects") or [] if o.get("class") == "building"]
    image = job_dir / str((state.get("file") or {}).get("original") or "original.jpg")
    # Visual re-rank candidates: local object description similarity + OSM tags.
    for r in ranked:
        r["visual_score"] = max((_building_color_similarity(facets, o) for o in building_objs), default=0.0)
        r["ranking_score"] = round(r["score"] + r["visual_score"] * 3.0, 2)
    ranked.sort(key=lambda r: -r["ranking_score"])
    # Generate candidates and panorama-check top max_check
    candidates = []
    pano_results = []
    best = None
    for i, rank in enumerate(ranked[:max_check]):
        b = rank["building"]
        c = prompt_to_candidate(b, city, region, rank, prompt)
        c["score"] = int(round(min(94, 66 + rank["ranking_score"] * 4 + (rank.get("visual_score") or 0) * 8)))
        c["evidence"] = list(c.get("evidence") or []) + list(rank.get("missing") or [])[:2]
        if rank.get("visual_score", 0) > 0:
            c["evidence"].append("Визуально похож на описанное здание (гипотеза локального ИИ).")
        candidates.append(c)
    # Panorama comparison for top candidates (nearest Yandex panorama).
    for c in candidates[:max_check]:
        try:
            pmeta = pano_module.nearest(c["lat"], c["lon"])
            pano_res = {"candidate_id": c["id"], "available": False}
            if pmeta and pmeta.get("distance_m", 9999) <= 400:
                st = pano_module.capture_meta(job_dir, pmeta)
                if st.get("available"):
                    c["pano_id"] = st["key"]
                    pano_state = state.setdefault("panoramas", {})
                    ps = pano_state.setdefault(st["key"], {})
                    for k, v in st.items():
                        if k != "fresh":
                            ps[k] = v
                    ps["distance_m"] = pmeta.get("distance_m")
                    pano_res.update({"available": True, "pano_key": st["key"], "distance_m": pmeta.get("distance_m"),
                                     "captured_at": pmeta.get("captured_at"), "name": pmeta.get("name")})
                    # local VLM may be busy; compare if available
                    if ai_module.status(autostart=False).get("available"):
                        try:
                            match = ai_module.compare_panorama(job_dir, job_dir / st["image_file"], state, c, panorama_meta=ps)
                            ps["ai_match"] = match
                            c["pano_match"] = match
                            pano_res["ai_match"] = match
                            if match.get("score") is not None:
                                c["score"] = min(97, int(c["score"]) + (max(0, int(match["score"]) // 10)))
                        except Exception as exc:
                            pano_res["ai_error"] = str(exc)[:240]
                    state.setdefault("pano_checks", {})[candidate_key(c)] = {
                        "pano_key": st["key"], "distance_m": pmeta.get("distance_m"), "ai_match": ps.get("ai_match"),
                        "checked_at": now_iso()}
            pano_results.append(pano_res)
        except Exception as exc:
            pano_results.append({"candidate_id": c["id"], "available": False, "error": str(exc)[:240]})
    # Merge into existing resolved location preserving other candidates.
    merged = _merge_building_candidates(loc.get("candidates") or [], candidates)
    merged.sort(key=lambda c: -int(c.get("score") or 0))

    def save(s: dict) -> None:
        ensure_user_state(s)
        loc_s = dict(s.get("location") or {})
        ls = s.setdefault("location", loc_s)
        ls["candidates"] = merged[:12]
        if merged:
            ls["primary"] = merged[0]
            ls["status"] = "done"
            ls["hint_error"] = None
        s["panoramas"] = state.get("panoramas") or {}
        s["pano_checks"] = state.get("pano_checks") or {}
        report = {"prompt": prompt, "facets": facets, "city": city, "radius_m": radius, "raw_buildings": len(raw.get("results") or []),
                  "truncated": bool(raw.get("truncated")), "attributes_in_osm": {
                      "building:levels": sum(1 for b in buildings if (b.get("tags") or {}).get("building:levels")),
                      "building:material": sum(1 for b in buildings if (b.get("tags") or {}).get("building:material")),
                      "roof:colour": sum(1 for b in buildings if (b.get("tags") or {}).get("roof:colour")),
                      "roof:shape": sum(1 for b in buildings if (b.get("tags") or {}).get("roof:shape")),
                      "building": sum(1 for b in buildings if (b.get("tags") or {}).get("building")),
                  }, "ranked": [{"id": c["id"], "name": c["display_name"], "osm_score": r["score"],
                                  "visual_score": r["visual_score"], "matched": r["matched"],
                                  "missing": r["missing"], "contradictions": r["contradictions"]}
                                 for r, c in zip(ranked[:max_check], candidates)],
                  "panoramas": pano_results, "generated_at": now_iso()}
        s["building_search"] = report
        s["updated_at"] = now_iso()

    state = svc.store.mutate(job_id, save)
    return {"ok": True, "job": state, "report": state.get("building_search") or {}}


def normalize_hint_with_city(hints: dict, city: str) -> dict:
    h = dict(hints or {})
    h["city"] = city
    return h


def _merge_building_candidates(existing: list[dict], new: list[dict]) -> list[dict]:
    out = list(existing)
    keys = {candidate_key(c) for c in out}
    for c in new:
        k = candidate_key(c)
        if k in keys:
            old = next((x for x in out if candidate_key(x) == k), None)
            if old and c.get("score", 0) > old.get("score", 0):
                old.update({x: c.get(x) for x in ("score", "evidence", "source", "pano_match", "pano_id") if x in c})
        else:
            out.append(c)
            keys.add(k)
    return out


def auto_analyze(job_dir: Path, state: dict, job_id: str | None = None) -> dict:
    """Automatic background analysis after upload: object boxes + overall photo notes."""
    result = {"objects": {"status": "pending", "objects": []}, "building_prompt": "", "building_search": None}
    try:
        result["objects"] = analyze_photo_objects(job_dir, state, job_id=job_id)
    except Exception as exc:
        result["objects"] = {"status": "error", "error": str(exc)[:300], "objects": []}
    # build a hint prompt from the building crops (free text, no addresses)
    building_objs = [o for o in result["objects"].get("objects") or [] if o.get("class") == "building"]
    building_objs.sort(key=lambda o: -float(o.get("confidence") or o.get("score") or 0))
    tops = building_objs[:2]
    if tops:
        o = tops[0]
        parts = []
        mat = o.get("facade_material") or o.get("appearance")
        if mat and "panel" not in str(mat):
            parts.append(str(mat).replace("red_brick_or_tile", "из красного кирпича").replace("beige_or_brown_brick", "коричневый"))
        if o.get("roof_colour") and o.get("roof_colour") not in ("не определено", "unknown", "grey", "white"):
            parts.append("крыша: " + str(o["roof_colour"]))
        if o.get("floors_visible"):
            parts.append(f"{o['floors_visible']} этажей")
        result["building_prompt"] = ", ".join(parts)
    result["status"] = "done" if result["objects"].get("status") == "done" else "error"
    return result
