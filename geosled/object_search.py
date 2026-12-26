"""v2.0 — automatic per-object Yandex reverse image search.

Whole-frame reverse search is dominated by cars/sky.  We build object crops
from automatic facade/saliency/OCR proposals, search the most informative crops
separately, and turn an address found in Yandex's result text into a geocoded
candidate. No user hints or manual crop selection are needed.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

import cv2
import numpy as np

from . import webintel
from .hints import candidate_key, ensure_user_state
from .location import _empty_address, _normalize_street_text, _parse_yandex_address, _plain_display
from .util import now_iso


def _clip(box: tuple[float, float, float, float], w: int, h: int) -> list[int]:
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    x0, x1 = max(0, min(w - 1, x0)), max(1, min(w, x1))
    y0, y1 = max(0, min(h - 1, y0)), max(1, min(h, y1))
    return [x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)]


def _iou(a: list[int], b: list[int]) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0])); iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / max(1, union)


def _colour_salience(im: np.ndarray) -> list[list[int]]:
    """Wide saturated sign/facade patches (no text recognition required)."""
    h, w = im.shape[:2]
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    mask = ((s > 85) & (v > 55)).astype(np.uint8) * 255
    # Sky/grass exclusion: keep the visually busy middle band and wide components.
    mask[: int(h * .10)] = 0
    mask[int(h * .86):] = 0
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 7)))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 3)))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        x, y, bw, bh = cv2.boundingRect(c)
        ar = (bw * bh) / (w * h)
        if ar < .006 or ar > .30 or bw < w * .05 or bh < h * .025:
            continue
        if bw / max(1, bh) < 1.15:  # signs/storefronts are wide; skip colored vertical objects
            continue
        if bw > w * .9 and bh < h * .12:
            continue
        pad_x, pad_y = int(bw * .04), int(bh * .45)
        out.append((ar, _clip((x - pad_x, y - pad_y, x + bw + pad_x, y + bh + pad_y), w, h)))
    out.sort(key=lambda x: -x[0])
    return [b for _, b in out[:3]]


def propose_crops(job_dir: Path, state: dict, *, max_crops: int = 10) -> list[dict]:
    """Return ranked object-specific crop descriptions (absolute box)."""
    from . import visual_search
    job_dir = Path(job_dir)
    objs_path = job_dir / "vision_objects.json"
    try:
        data = json.loads(objs_path.read_text(encoding="utf-8"))
    except Exception:
        data = None
    if not data:
        try:
            data = visual_search.analyze_photo_objects(job_dir, state, job_id=state.get("id"))
        except Exception:
            data = {"objects": []}
    original = job_dir / str((state.get("file") or {}).get("original") or "original.jpg")
    im = cv2.imread(str(original))
    if im is None:
        return []
    h, w = im.shape[:2]
    proposals: list[dict] = []
    shop_words = ("супермаркет", "магазин", "торгов", "кафе", "ресторан", "закусоч", "аптек", "банк",
                  "макдоналд", "вкусно", "пятёроч", "пятероч", "перекрёст", "перекрест", "kari", "центр", "офис", "автозаправ")
    for o in data.get("objects") or []:
        if o.get("class") != "building" or not o.get("box"):
            continue
        x0, y0, x1, y1 = [int(v) for v in o["box"]]; bw, bh = x1 - x0, y1 - y0
        summary = " ".join([str(o.get("visual_summary") or ""), str(o.get("analysis") or ""), str(o.get("appearance") or "")]).lower()
        is_shop = any(word in summary for word in shop_words)
        is_tall = int(o.get("floors_visible") or 0) >= 5 or "многоэтаж" in summary or "высот" in summary
        top_fraction = .42 if is_shop else (.32 if is_tall else .50)
        mx = max(24, int(bw * .16))
        # (a) building band: façade/sign area with a small surrounding territory
        box = _clip((x0 - mx, y0 - bh * .02, x1 + mx, y0 + bh * top_fraction), w, h)
        proposals.append({"box": box, "kind": "facade_band",
                          "label": "магазин/вывеска" if is_shop else ("верх фасада" if is_tall else "фасад"),
                          "description": str(o.get("visual_summary") or "")[:120], "priority": 130 if is_shop else (100 if is_tall else 70)})
        if is_shop:
            # (b) tighter upper strip around signage, still with context on sides
            strip = _clip((x0 - int(bw * .25), y0 - bh * .02, x1 + int(bw * .25), y0 + bh * .32), w, h)
            proposals.append({"box": strip, "kind": "sign_strip", "label": "вывеска магазина",
                              "description": str(o.get("visual_summary") or "")[:120], "priority": 135})
        proposals.append({"box": _clip((x0 - mx * .4, y0 - bh * .02, x1 + mx * .4, y1), w, h), "kind": "object",
                          "label": "здание целиком" if not is_shop else "магазин целиком",
                          "description": str(o.get("visual_summary") or "")[:100], "priority": 60 if not is_shop else 80})
    # OCR labels: expand a small word box to the whole sign with nearby context.
    for i, line in enumerate((state.get("ocr") or {}).get("lines") or []):
        text = str(line.get("text") or "").strip(); b = line.get("box")
        if not text or not isinstance(b, (list, tuple)) or len(b) != 4:
            continue
        bx, by, bw, bh = [float(v) for v in b]
        box = _clip((bx - bw * 3.5, by - bh * 2.0, bx + bw * 4.5, by + bh * 5.0), w, h)
        proposals.append({"box": box, "kind": "ocr_sign", "label": f"вывеска/текст «{text[:40]}»", "description": text,
                          "priority": 125})
    for i, box in enumerate(_colour_salience(im)):
        proposals.append({"box": box, "kind": "colour_sign", "label": "цветной фасад/вывеска",
                          "description": "самая заметная насыщенная область кадра", "priority": 55 - i * 5})
    for o in data.get("objects") or []:
        cls = o.get("class")
        if cls == "building" or not o.get("box") or cls not in ("car", "bus", "truck", "traffic light", "stop sign"):
            continue
        x0, y0, x1, y1 = [int(v) for v in o["box"]]; bw, bh = x1 - x0, y1 - y0
        mx, my = max(22, int(bw * .25)), max(18, int(bh * .25))
        proposals.append({"box": _clip((x0 - mx, y0 - my, x1 + mx, y1 + my), w, h), "kind": "small_object",
                          "label": o.get("label") or o.get("class") or "объект",
                          "description": "транспорт/знак — вспомогательная область", "priority": 20})
    proposals.sort(key=lambda x: -x["priority"])
    out, seen = [], []
    for p in proposals:
        if any(_iou(p["box"], q) > .72 for q in seen):
            continue
        seen.append(p["box"]); p = dict(p); out.append(p)
        if len(out) >= max_crops:
            break
    return out


def create_crop_files(job_dir: Path, state: dict, proposals: list[dict]) -> list[dict]:
    from PIL import Image
    job_dir = Path(job_dir); original = job_dir / str((state.get("file") or {}).get("original") or "original.jpg")
    out = []
    with Image.open(original) as im:
        im = im.convert("RGB")
        for i, p in enumerate(proposals):
            x0, y0, x1, y1 = p["box"]
            cid = f"obj{i+1:02d}_{p['kind']}"
            d = job_dir / "object_crops" / cid; d.mkdir(parents=True, exist_ok=True)
            cp = d / "crop.jpg"; im.crop((x0, y0, x1, y1)).save(cp, "JPEG", quality=94)
            rec = dict(p); rec.update({"id": cid, "file": f"object_crops/{cid}/crop.jpg", "width": x1 - x0, "height": y1 - y0})
            out.append(rec)
    return out


def _extract_streets(text: str, resolver) -> list[tuple[str, str]]:
    out = []
    def add(street: str, house: str):
        st = _normalize_street_text(street)
        if len(st) >= 4 and house:
            out.append((st, house))
    try:
        for fr in resolver.extract_street_fragments(text):
            frag = str(fr.get("fragment") or "").strip(" .,")
            m = re.match(r"(.{4,100}?)(?:,\s*(?:д\.?\s*)?(\d+[а-яёa-z]?(?:[/\-]\d+[а-яёa-z]?)?))?\s*$", frag, re.IGNORECASE)
            if m and m.group(2):
                add(m.group(1), m.group(2))
    except Exception:
        pass
    # Suffix street pattern common in Yandex result cards: "Лесная ул., 10".
    types = r"(?:ул(?:ица)?|пр-т|просп(?:ект)?|пер(?:еулок)?|б-р|бульвар|ш(?:оссе)?|пр-д|проезд|наб(?:ережная)?|пл(?:ощадь)?)"
    pat = re.compile(r"(?i)([А-ЯЁ][А-Яа-яЁё\-]+(?:\s+[А-ЯЁ][А-Яа-яЁё\-]+)?)\s+" + types + r"\.?\s*,\s*(?:д\.?\s*)?(\d+[а-яёa-z]?(?:[/\-]\d+[а-яёa-z]?)?)")
    names = {"ул": "улица", "улица": "улица", "пр": "проспект", "пр-т": "проспект", "просп": "проспект", "проспект": "проспект",
             "пер": "переулок", "переулок": "переулок", "б-р": "бульвар", "бульвар": "бульвар", "ш": "шоссе", "шоссе": "шоссе",
             "пр-д": "проезд", "проезд": "проезд", "наб": "набережная", "набережная": "набережная", "пл": "площадь", "площадь": "площадь"}
    for m in pat.finditer(text):
        typ = re.search(r"(?i)(ул(?:ица)?|пр-т|просп(?:ект)?|пер(?:еулок)?|б-р|бульвар|ш(?:оссе)?|пр-д|проезд|наб(?:ережная)?|пл(?:ощадь)?)\s*\.?\s*,\s*$", m.group(0)[:m.start(2)-m.start(0)])
        tk = (typ.group(1).lower().strip(".") if typ else "ул")
        suffix = names.get(tk, "улица")
        add(m.group(1) + " " + suffix, m.group(2))
    # de-dup preserving order, more frequent first
    counts = {}
    for x in out:
        counts[x] = counts.get(x, 0) + 1
    return sorted(dict.fromkeys(out), key=lambda x: -counts[x])


def _place_from_reverse(raw_text: str, tags: list[str], resolver, geo) -> dict:
    """Extract a locality/address even if it is a village not in the city registry."""
    text = str(raw_text or "")
    extra = " ".join(tags or [])
    # Region from Russian text or Yandex tags ("ленинградская область").
    region_hint = ""
    mreg = re.search(r"(?i)(ленинградск\w*\s+област\w*)", text + " " + extra)
    if mreg:
        region_hint = "Ленинградская область"
    # Small town / village / urban settlement patterns (words before the name).
    loc_pat = re.compile(r"(?i)(?:городской\s+пос[её]лок|рабочий\s+пос[её]лок|пос[её]лок|село|сельское\s+поселение|деревня|станица|пгт|пос\.)\s+([А-ЯЁ][а-яё\-]+(?:\s+[А-ЯЁ][а-яё\-]+)?)")
    loc_counts = {}
    for m in loc_pat.finditer(text):
        name = m.group(1).strip().rstrip(".,;")
        if len(name) >= 3 and not name.lower().startswith(("в ", "на ")):
            loc_counts[name] = loc_counts.get(name, 0) + 1
    locality = max(loc_counts, key=loc_counts.get) if loc_counts else ""
    major_city = ""
    try:
        resolver._load()
        counts = {}
        for hit in resolver.find_cities(text + "\n" + extra, capitalized_only=False):
            c = resolver._city_by_label.get(hit.get("label"))
            if not c:
                continue
            slug = c.get("label"); counts.setdefault(slug, {"city": c, "count": 0})["count"] += 1
        if counts and not locality:
            top = max(counts.values(), key=lambda x: (x["count"], int(x["city"].get("population") or 0)))
            major_city = str(top["city"].get("name") or "")
            if not region_hint:
                region_hint = str((top["city"].get("region") or {}).get("fullname") or "")
    except Exception:
        pass
    locality_obj = None
    if locality:
        try:
            qloc = (locality + ", " + region_hint) if region_hint else locality
            hits = geo.search(qloc, 5)
            # Prefer a populated place, not a lake/other object of the same name.
            for h in hits:
                disp = str(h.get("display_name") or "")
                typ = str(h.get("type") or "").lower()
                if locality.lower() in disp.lower() and (typ in ("town", "village", "hamlet", "city", "municipality") or h.get("category") == "place"):
                    locality_obj = h
                    break
            if locality_obj is None and hits:
                locality_obj = hits[0]
            if locality_obj:
                if not region_hint:
                    mr = re.search(r"(?i)([А-ЯЁ][а-яё\-]+\s+область)", str(locality_obj.get("display_name") or ""))
                    if mr: region_hint = mr.group(1)
        except Exception:
            pass
    if locality and not locality_obj:
        # Can't geocode the settlement yet — still report its name as a lead.
        return {"city": locality, "region": region_hint, "address": None, "kind": "locality", "reason": "locality_geocode_failed"}
    base_name = locality if locality else major_city
    if not base_name:
        return {"city": "", "region": region_hint, "address": None, "kind": "none", "reason": "reverse_no_locality"}
    # Streets via existing parser plus suffix-style regex (Лесная ул., 10).
    valid = _extract_streets(text, resolver)
    if valid:
        street, house = valid[0]
        q = f"{street}, {house}, {base_name}" + (f", {region_hint}" if region_hint and region_hint.lower() not in base_name.lower() else "")
        try:
            hits = geo.search(q, 4)
        except Exception:
            hits = []
        if hits:
            top_hit = next((h for h in hits if base_name.lower() in str(h.get("display_name") or "").lower()), hits[0])
            display = str(top_hit.get("display_name") or "")
            parsed = _parse_yandex_address(display)
            addr = _empty_address()
            for k, v in parsed.items():
                if v:
                    addr[k] = v
            addr["country"] = "Россия"; addr["city"] = base_name
            if region_hint: addr["region"] = region_hint
            addr["street"] = street; addr["house"] = house
            return {"city": base_name, "region": region_hint or addr.get("region") or "", "kind": "address",
                    "address": {"lat": float(top_hit["lat"]), "lon": float(top_hit["lon"]), "address": addr,
                                "display_name": display or f"{base_name}, {street}, {house}",
                                "precision": "house" if house else "street", "fragment": f"{street}, {house}"}}
    # City/locality only: useful as Overpass scope.
    return {"city": base_name, "region": region_hint, "address": None, "kind": "locality" if locality else "city",
            "reason": "reverse_locality_only"}

def run(job_id: str, svc, state: dict | None = None, *, progress=None, max_search: int = 4) -> dict:
    """Auto-crop → per-crop Yandex reverse → geocode → merge candidates. Idempotent cache."""
    if state is None:
        state = svc.store.get(job_id) or {}
    ensure_user_state(state)
    job_dir = Path(svc.store.job_dir(job_id))
    old = state.get("object_reverse") or {}
    if old.get("status") == "done" and old.get("version") == 3:
        cached_cands = [c for c in (old.get("candidates") or []) if isinstance(c, dict)]
        if cached_cands:
            def remerge(s: dict):
                ensure_user_state(s)
                rej = (s.get("feedback") or {}).get("rejected") or []
                conf = (s.get("feedback") or {}).get("user_confirmed")
                ck = candidate_key(conf) if isinstance(conf, dict) else None
                loc = dict(s.get("location") or {})
                existing = [c for c in (loc.get("candidates") or []) if isinstance(c, dict)]
                keys = {candidate_key(c) for c in existing}
                for c in cached_cands:
                    k = candidate_key(c)
                    if k not in keys and (k == ck or not any(candidate_key(x) == k for x in rej)):
                        existing.append(c); keys.add(k)
                existing.sort(key=lambda c: (0 if ck and candidate_key(c) == ck else 1, -int(c.get("score") or 0)))
                loc["candidates"] = existing
                if existing:
                    loc["primary"] = existing[0]; loc["status"] = "done"
                s["location"] = loc
                disc = s.setdefault("discovered", [])
                dkeys = {candidate_key(x) for x in disc if isinstance(x, dict)}
                for c in cached_cands:
                    if candidate_key(c) not in dkeys:
                        disc.append(dict(c)); dkeys.add(candidate_key(c))
            svc.store.mutate(job_id, remerge)
        return svc.store.get(job_id).get("object_reverse") or old
    results = []; candidates = []
    chosen_city = ""; chosen_region = ""
    # v2.1: first mine the ALREADY-PAID whole-image reverse results. A raw
    # result may contain a complete small-town address like «Лесная ул., 10,
    # посёлок Примерный» even when the parser found only a broad region.
    for ename, eng in (((state.get("search") or {}).get("engines") or {}).items()):
        if not isinstance(eng, dict) or eng.get("status") != "done":
            continue
        raw0 = str(eng.get("raw_text") or "")
        if not raw0:
            # Search results loaded from older snapshots may not carry raw text;
            # the yandex.txt artifact is still in the job directory.
            if ename == "yandex" and (job_dir / "yandex.txt").is_file():
                raw0 = (job_dir / "yandex.txt").read_text(encoding="utf-8", errors="replace")
        if not raw0:
            continue
        try:
            found0 = _place_from_reverse(raw0, list(eng.get("tags") or []), svc.resolver, svc.geo)
        except Exception:
            continue
        if found0.get("address"):
            a0 = found0["address"]; c0 = {"id": f"object-reverse:whole:{ename}", "lat": a0["lat"], "lon": a0["lon"],
                    "address": a0["address"], "display_name": a0["display_name"], "precision": a0["precision"],
                    "source": "Яндекс.Картинки · разбор общего реверс-поиска", "score": 95, "confidence": "medium",
                    "evidence": ["Общий реверс-поиск Яндекса уже содержал адрес в тексте выдачи.",
                                 f"Из текста извлечён адрес: {a0.get('fragment')}", "Результат геокодирован через OpenStreetMap Nominatim."],
                    "sources": ["Яндекс.Картинки", "OpenStreetMap Nominatim"], "hint_matched": True}
            candidates.append(c0); chosen_city = found0.get("city") or ""; chosen_region = found0.get("region") or ""
            results.append({"id": f"whole:{ename}", "label": "общий реверс-поиск (сырой текст)", "kind": "existing_reverse",
                            "status": "done", "tags": list(eng.get("tags") or [])[:20], "place": found0})
            break
    proposals = propose_crops(job_dir, state, max_crops=10)
    crops = create_crop_files(job_dir, state, proposals)
    search_crops = [] if candidates else crops[:max_search]
    try:
        for idx, crop in enumerate(search_crops):
            if progress:
                try:
                    progress({"stage": "objects", "index": idx + 1, "total": min(max_search, len(crops)),
                              "detail": f"Реверс-поиск по объекту: {crop.get('label')} ({crop.get('kind')})…"})
                except Exception:
                    pass
            cdir = job_dir / "object_crops" / crop["id"]
            t0 = time.monotonic()
            try:
                r = webintel.run_yandex_reverse(cdir.resolve(), (cdir / "crop.jpg").resolve(), timeout=170)
                raw = str(r.get("raw_text") or "")
                # Keep artifact summary compact; full Yandex text stays in object_crops/<id>/yandex.txt.
                found = _place_from_reverse(raw, list(r.get("tags") or []), svc.resolver, svc.geo)
                crop["search"] = {"status": "done", "tags": list(r.get("tags") or [])[:20], "results": len(r.get("results") or []),
                                  "text_excerpt": raw[:1800], "place": found, "seconds": round(time.monotonic() - t0, 1)}
                if found.get("address"):
                    a = found["address"]; city = found.get("city") or ""; region = found.get("region") or ""
                    c = {"id": f"object-reverse:{crop['id']}", "lat": a["lat"], "lon": a["lon"], "address": a["address"],
                         "display_name": a["display_name"], "precision": a["precision"],
                         "source": "Яндекс.Картинки · реверс по автоматическому кропу",
                         "score": 95, "confidence": "medium",
                         "evidence": [f"Автоматически выделен объект «{crop.get('label')}» ({crop.get('kind')}).",
                                      f"Реверс-поиск Яндекса по этому кропу нашёл адрес: {a.get('fragment')}",
                                      "Адрес геокодирован через OpenStreetMap Nominatim."],
                         "sources": ["Яндекс.Картинки", "OpenStreetMap Nominatim", "Автообъект"],
                         "crop_id": crop["id"], "object_crop": crop["box"], "hint_matched": True}
                    candidates.append(c)
                if found.get("city"):
                    chosen_city = found["city"]; chosen_region = found.get("region") or ""
                results.append({"id": crop["id"], "label": crop.get("label"), "kind": crop.get("kind"), "box": crop.get("box"),
                                "status": "done", "tags": crop["search"]["tags"], "place": found, "seconds": crop["search"]["seconds"]})
                if found.get("address"):
                    break  # exact address found; don't waste minutes on secondary crops
                if found.get("kind") == "locality" and found.get("city"):
                    chosen_city = found["city"]; chosen_region = found.get("region") or ""
                    break  # small town/village is a much stronger clue than a generic big city
            except Exception as exc:
                crop["search"] = {"status": "error", "error": str(exc)[:260], "seconds": round(time.monotonic() - t0, 1)}
                results.append({"id": crop["id"], "label": crop.get("label"), "kind": crop.get("kind"), "box": crop.get("box"),
                                "status": "error", "error": str(exc)[:220]})
    finally:
        report = {"status": "done", "version": 3, "generated_at": now_iso(), "city": chosen_city, "region": chosen_region,
                  "crops": [{k: v for k, v in c.items() if k != "file"} for c in crops],
                  "searched": results[:max_search], "candidates": candidates}
        def save(s: dict):
            ensure_user_state(s)
            s["object_reverse"] = report
            # merge new candidates
            existing = list((s.get("location") or {}).get("candidates") or [])
            by_key = {candidate_key(c): c for c in existing if isinstance(c, dict)}
            for c in candidates:
                by_key[candidate_key(c)] = c
            if candidates:
                loc = dict(s.get("location") or {})
                loc["candidates"] = sorted(by_key.values(), key=lambda c: -int(c.get("score") or 0))
                if not loc.get("primary") and loc["candidates"]:
                    loc["primary"] = loc["candidates"][0]; loc["status"] = "done"
                s["location"] = loc
                disc = s.setdefault("discovered", [])
                keys = {candidate_key(x) for x in disc if isinstance(x, dict)}
                for c in candidates:
                    if candidate_key(c) not in keys:
                        disc.append(c); keys.add(candidate_key(c))
            try:
                from . import trace
                trace.append(s, "objects", "Автоматический реверс по объектам",
                             f"Предложено кропов: {len(crops)}; выполнено поисков: {len(results)}. "
                             + "; ".join(f"{x.get('label')}: {x.get('status')}" + (f" -> {x.get('place',{}).get('city','')}" if x.get('status') == 'done' else "") for x in results[:4]),
                             {"city": chosen_city, "candidates": len(candidates)})
            except Exception:
                pass
        state = svc.store.mutate(job_id, save)
        report = state.get("object_reverse") or report
    return report
