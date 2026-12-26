"""Yandex panoramas: nearest-panorama lookup, tile stitching and page links.

Uses the public Yandex Maps panorama metadata endpoint (no API key):
  https://api-maps.yandex.ru/services/panoramas/1.x/?l=stv&lang=ru_RU&ll=lon,lat&provider=streetview&origin=userAction

For a candidate point this returns the nearest street panorama. Its tiles are
downloaded from pano.maps.yandex.net and stitched into a locally stored JPEG.
The image can then be shown in the app and compared with the user's photo by the
local vision model (see ai.py) or by the person.
"""
from __future__ import annotations

import hashlib
import io
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests
from PIL import Image

from . import config
from .util import atomic_write_json, clean_text, now_iso, read_json

API = "https://api-maps.yandex.ru/services/panoramas/1.x/"
TILE_BASE = "https://pano.maps.yandex.net"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9",
           "Referer": "https://yandex.ru/maps/"}
MAX_DISTANCE_M = 400.0
_lock = threading.Lock()
_last_request = 0.0
_meta_cache: dict[str, tuple[float, dict | None]] = {}


class PanoramaError(RuntimeError):
    pass


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _throttle() -> None:
    global _last_request
    with _lock:
        elapsed = time.monotonic() - _last_request
        if elapsed < 1.2:
            time.sleep(1.2 - elapsed)
        _last_request = time.monotonic()


def _iso(ts) -> str | None:
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat(timespec="seconds")
    except Exception:
        return None


def nearest(lat: float, lon: float, timeout: int = 30) -> dict | None:
    """Return metadata of the nearest Yandex street panorama, or None."""
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise PanoramaError("Координаты вне диапазона.")
    key = f"{lat:.5f},{lon:.5f}"
    now = time.monotonic()
    with _lock:
        hit = _meta_cache.get(key)
    if hit and now - hit[0] < 1800:
        return hit[1]
    params = {"l": "stv", "lang": "ru_RU", "ll": f"{lon:.6f},{lat:.6f}",
              "provider": "streetview", "origin": "userAction"}
    last = ""
    for attempt in range(3):
        _throttle()
        try:
            r = requests.get(API, params=params, headers=HEADERS, timeout=(6, timeout))
        except requests.RequestException as exc:
            last = str(exc)[:120]
            time.sleep(1.2 + attempt)
            continue
        if r.status_code == 429:
            last = "Яндекс временно ограничил запросы к панорамам (429)."
            time.sleep(2.5 + attempt * 2)
            continue
        if r.status_code != 200:
            last = f"HTTP {r.status_code}"
            time.sleep(1.0)
            continue
        try:
            payload = r.json()
        except ValueError:
            last = "неожиданный ответ"
            continue
        data = ((payload.get("data") or {}).get("Data") or {}) if isinstance(payload, dict) else {}
        point = data.get("Point") or {}
        coords = point.get("coordinates") or []
        images = data.get("Images") or {}
        if len(coords) < 2 or not images.get("imageId") or not images.get("Zooms"):
            # No panorama near the requested point.
            with _lock:
                _meta_cache[key] = (now, None)
            return None
        plat, plon = float(coords[1]), float(coords[0])
        zooms = []
        for z in images.get("Zooms") or []:
            try:
                zooms.append({"level": int(z["level"]), "width": int(z["width"]), "height": int(z["height"])})
            except (KeyError, TypeError, ValueError):
                continue
        zooms.sort(key=lambda z: z["width"], reverse=True)
        if not zooms:
            with _lock:
                _meta_cache[key] = (now, None)
            return None
        tiles = images.get("Tiles") or {}
        result = {
            "panorama_id": data.get("panoramaId") or "",
            "name": clean_text(point.get("name") or "", 200),
            "lat": plat, "lon": plon,
            "requested_lat": lat, "requested_lon": lon,
            "distance_m": round(_haversine_m(lat, lon, plat, plon), 1),
            "captured_at": _iso(data.get("timestamp")),
            "image_id": images.get("imageId"),
            "tile_width": int(tiles.get("width") or 256),
            "tile_height": int(tiles.get("height") or 256),
            "zooms": zooms,
            "view": data.get("View") or {},
            "equirectangular": data.get("EquirectangularProjection") or {},
            "page_url": page_url(plat, plon, data.get("panoramaId") or ""),
        }
        with _lock:
            _meta_cache[key] = (now, result)
        return result
    raise PanoramaError(f"Яндекс.Панорамы недоступны: {last or 'нет ответа'}")


def page_url(lat: float, lon: float, panorama_id: str = "") -> str:
    pano = f"&panorama%5Bid%5D={panorama_id}" if panorama_id else ""
    return ("https://yandex.ru/maps/?l=stv%2Csta&ll="
            f"{lon:.6f}%2C{lat:.6f}&z=18{pano}"
            f"&panorama%5Bpoint%5D={lon:.6f}%2C{lat:.6f}"
            "&panorama%5Bfull%5D=true&panorama%5Bspan%5D=130.0%2C80.0")


def pick_zoom(meta: dict, target_width: int = 1900) -> dict:
    zooms = meta.get("zooms") or []
    if not zooms:
        raise PanoramaError("В панораме нет уровней детализации.")
    # Largest level not wider than the target, at least ~1200 px wide.
    for z in zooms:
        if z["width"] <= target_width and z["width"] >= 1100:
            return z
    smaller = [z for z in zooms if z["width"] <= target_width]
    return max(smaller, key=lambda z: z["width"]) if smaller else min(zooms, key=lambda z: z["width"])


def _fetch_tile(url: str, timeout: int = 25) -> Image.Image | None:
    for attempt in range(2):
        try:
            r = requests.get(url, headers=HEADERS, timeout=(5, timeout))
            if r.status_code == 200:
                return Image.open(io.BytesIO(r.content)).convert("RGB")
        except Exception:
            pass
        time.sleep(0.5)
    return None


def capture(job_dir: Path, lat: float, lon: float, *, force: bool = False,
            max_distance_m: float = MAX_DISTANCE_M, target_width: int = 1900) -> dict:
    """Find and stitch the nearest Yandex panorama into job_dir/panoramas/<key>/."""
    meta = nearest(lat, lon)
    if meta is None:
        return {"available": False, "reason": "no_panorama",
                "message": "Рядом с этой точкой в Яндекс.Картах нет уличной панорамы."}
    if meta["distance_m"] > max_distance_m:
        return {"available": False, "reason": "too_far", "distance_m": meta["distance_m"],
                "message": f"Ближайшая панорама — в {int(round(meta['distance_m']))} м от точки; "
                           "она слишком далеко для уверенной сверки."}
    key = hashlib.sha1((meta["panorama_id"] or f"{meta['lat']},{meta['lon']}").encode()).hexdigest()[:12]
    pdir = Path(job_dir) / "panoramas" / key
    pdir.mkdir(parents=True, exist_ok=True)
    img_path = pdir / "panorama.jpg"
    meta_path = pdir / "meta.json"
    if not force and img_path.is_file() and meta_path.is_file():
        stored = read_json(meta_path, {}) or {}
        if stored.get("panorama_id") == meta["panorama_id"]:
            out = dict(stored)
            out.update({"available": True, "key": key, "fresh": False})
            return out
    zoom = pick_zoom(meta, target_width)
    tw, th = meta.get("tile_width") or 256, meta.get("tile_height") or 256
    nx = math.ceil(zoom["width"] / tw)
    ny = math.ceil(zoom["height"] / th)
    canvas = Image.new("RGB", (nx * tw, ny * th), (30, 32, 34))
    urls = []
    for x in range(nx):
        for y in range(ny):
            urls.append((x, y, f"{TILE_BASE}/{meta['image_id']}/{zoom['level']}.{x}.{y}"))
    ok = 0
    with ThreadPoolExecutor(max_workers=6, thread_name_prefix="geosled-pano") as pool:
        for (x, y, _url), tile in zip(urls, pool.map(lambda u: _fetch_tile(u[2]), urls)):
            if tile is not None:
                canvas.paste(tile, (x * tw, y * th))
                ok += 1
    if ok < max(1, len(urls) * 0.6):
        raise PanoramaError("Не удалось загрузить плитки панорамы (сервис неполный ответ).")
    canvas = canvas.crop((0, 0, zoom["width"], zoom["height"]))
    canvas.save(img_path, "JPEG", quality=88)
    stored = {
        "key": key, "available": True, "panorama_id": meta["panorama_id"],
        "name": meta.get("name") or "Панорама", "lat": meta["lat"], "lon": meta["lon"],
        "requested_lat": meta["requested_lat"], "requested_lon": meta["requested_lon"],
        "distance_m": meta["distance_m"], "captured_at": meta.get("captured_at"),
        "image_file": f"panoramas/{key}/panorama.jpg",
        "width": zoom["width"], "height": zoom["height"], "zoom": zoom["level"],
        "tiles_ok": ok, "tiles_total": len(urls),
        "page_url": meta["page_url"], "fetched_at": now_iso(),
        "source": "Яндекс.Панорамы",
    }
    atomic_write_json(meta_path, stored)
    out = dict(stored)
    out["fresh"] = True
    return out


def capture_meta(job_dir: Path, meta: dict, *, force: bool = False,
                 target_width: int = 1900) -> dict:
    """Stitch a panorama from an already-resolved metadata dict (no new lookup)."""
    if not meta or not meta.get("image_id") or not meta.get("zooms"):
        return {"available": False, "reason": "no_metadata", "message": "Нет метаданных панорамы."}
    mid = meta.get("panorama_id") or f"{meta['lat']},{meta['lon']}"
    key = hashlib.sha1(mid.encode()).hexdigest()[:12]
    pdir = Path(job_dir) / "panoramas" / key
    pdir.mkdir(parents=True, exist_ok=True)
    img_path = pdir / "panorama.jpg"
    meta_path = pdir / "meta.json"
    if not force and img_path.is_file() and meta_path.is_file():
        stored = read_json(meta_path, {}) or {}
        if stored.get("panorama_id") == mid:
            out = dict(stored)
            out.update({"available": True, "key": key, "fresh": False})
            return out
    m = dict(meta)
    try:
        from .util import atomic_write_json
        # capture() calls nearest() itself; bypass by writing a private key cache.
        from . import panorama as _self
        # Use the nearest cache: exact cache key uses 5 decimals.
        _self._meta_cache[f"{float(m.get('requested_lat', m['lat'])):.5f},{float(m.get('requested_lon', m['lon'])):.5f}"] = (time.monotonic(), m)
        return capture(Path(job_dir), float(m.get("requested_lat", m["lat"])), float(m.get("requested_lon", m["lon"])),
                       force=force, max_distance_m=450, target_width=target_width)
    except Exception as exc:
        return {"available": False, "reason": "error", "message": str(exc)[:300]}


def search_nearby(lat: float, lon: float, radius_m: float = 250.0, max_points: int = 6) -> list[dict]:
    """Find distinct nearby street panoramas by walking a small local grid.

    Yandex's nearest lookup returns one panorama per point. Sampling around a
    candidate street gives several distinct panorama IDs, which we can compare
    with the photo. Grid offsets are clustered to avoid duplicate requests.
    """
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return []
    found: dict[str, dict] = {}
    # Sample centre, four bearings at ~100 m, diagonals at ~200 m.
    offsets = [(0, 0), (100, 0), (-100, 0), (0, 100), (0, -100),
               (70, 70), (-70, 70), (70, -70), (-70, -70),
               (200, 0), (-200, 0), (0, 200), (0, -200)]
    for dn, de in offsets:
        if abs(dn) > radius_m or abs(de) > radius_m:
            continue
        plat = lat + dn / 111320.0
        plon = lon + de / (111320.0 * max(0.1, math.cos(math.radians(lat))))
        try:
            meta = nearest(plat, plon)
        except Exception:
            continue
        if not meta or meta["distance_m"] > 420:
            continue
        # Keep panorama candidates inside the requested search area relative
        # to the centre (not just the sample offset).
        dist_center = _haversine_m(lat, lon, meta["lat"], meta["lon"])
        if dist_center > radius_m + 80:
            continue
        pid = meta.get("panorama_id") or f"{meta['lat']},{meta['lon']}"
        if pid in found:
            continue
        meta = dict(meta)
        meta["distance_to_point_m"] = round(dist_center, 1)
        found[pid] = meta
        if len(found) >= max_points:
            break
    return sorted(found.values(), key=lambda m: m.get("distance_to_point_m", 9999))
