"""Free OpenStreetMap Nominatim search / reverse geocoding with a local cache."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

from . import config
from .util import atomic_write_json, clean_text, read_json

USER_AGENT = "GeoSled/1.0 (local desktop photo research app)"
ENDPOINT = "https://nominatim.openstreetmap.org"
SEARCH_TTL = 7 * 24 * 3600
REVERSE_TTL = 30 * 24 * 3600


class GeoError(RuntimeError):
    pass


class GeoService:
    def __init__(self, cache_dir: Path | None = None):
        self.cache_dir = Path(cache_dir or config.CACHE_DIR)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_file = self.cache_dir / "geocode.json"
        self._lock = threading.Lock()
        self._last_request = 0.0
        self._cache = read_json(self.cache_file, {}) or {}
        if not isinstance(self._cache, dict):
            self._cache = {}
        self._cache.setdefault("search", {})
        self._cache.setdefault("reverse", {})
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.7"})

    def _persist(self) -> None:
        try:
            atomic_write_json(self.cache_file, self._cache)
        except OSError:
            pass

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < 1.05:
            time.sleep(1.05 - elapsed)
        self._last_request = time.monotonic()

    @staticmethod
    def _friendly_network_error(exc: Exception) -> GeoError:
        if isinstance(exc, requests.Timeout):
            return GeoError("OpenStreetMap не ответил вовремя. Попробуйте ещё раз позже.")
        return GeoError("Не удалось связаться с OpenStreetMap. Проверьте подключение к интернету.")

    def _get(self, path: str, params: dict) -> dict:
        with self._lock:
            self._throttle()
            try:
                r = self.session.get(ENDPOINT + path, params=params, timeout=(6, 25))
            except requests.RequestException as exc:
                raise self._friendly_network_error(exc) from exc
        if r.status_code == 429:
            raise GeoError("OpenStreetMap временно ограничил запросы (слишком часто). Подождите минуту.")
        if r.status_code >= 400:
            raise GeoError(f"OpenStreetMap вернул ошибку {r.status_code}. Попробуйте позже.")
        try:
            return r.json()
        except ValueError as exc:
            raise GeoError("OpenStreetMap вернул неожиданный ответ.") from exc

    @staticmethod
    def _normalize_search_item(item: dict) -> dict:
        address = item.get("address") or {}
        display = clean_text(item.get("display_name"), 420)
        rendered = _osm_type_label(item.get("type"))
        name = clean_text(item.get("name") or "", 180)
        if not name:
            name = clean_text(display.split(",")[0] if display else "", 180)
        return {
            "id": f"osm:{item.get('osm_type', '')}:{item.get('osm_id', '')}",
            "name": name,
            "display_name": display,
            "lat": round(float(item["lat"]), 6),
            "lon": round(float(item["lon"]), 6),
            "type": item.get("type") or "",
            "type_label": rendered,
            "category": item.get("class") or item.get("category") or "",
            "address": {k: clean_text(v, 180) for k, v in address.items() if isinstance(v, str)},
            "boundingbox": item.get("boundingbox"),
        }

    def search(self, query: str, limit: int = 6) -> list[dict]:
        q = clean_text(query, 220)
        if len(q) < 2:
            raise GeoError("Введите название места, адрес или координаты.")
        key = f"{q.lower()}|{limit}"
        now = time.time()
        with self._lock:
            hit = self._cache.get("search", {}).get(key)
            if hit and now - hit.get("ts", 0) < SEARCH_TTL:
                return hit.get("data") or []
        params = {
            "q": q,
            "format": "jsonv2",
            "addressdetails": 1,
            "namedetails": 0,
            "limit": max(1, min(limit, 10)),
            "accept-language": "ru",
        }
        try:
            raw = self._get("/search", params)
        except GeoError:
            # A stale cache is better than nothing when the network is unavailable.
            with self._lock:
                hit = self._cache.get("search", {}).get(key)
                if hit:
                    return hit.get("data") or []
            raise
        normalized = [self._normalize_search_item(x) for x in raw if isinstance(x, dict) and "lat" in x and "lon" in x]
        with self._lock:
            self._cache.setdefault("search", {})[key] = {"ts": now, "data": normalized}
            if len(self._cache["search"]) > 300:
                for old_key in list(self._cache["search"])[:100]:
                    self._cache["search"].pop(old_key, None)
            self._persist()
        return normalized

    def reverse(self, lat: float, lon: float) -> dict:
        key = f"{lat:.5f},{lon:.5f}"
        now = time.time()
        with self._lock:
            hit = self._cache.get("reverse", {}).get(key)
            if hit and now - hit.get("ts", 0) < REVERSE_TTL:
                return hit.get("data") or {}
        params = {
            "lat": f"{lat:.7f}",
            "lon": f"{lon:.7f}",
            "format": "jsonv2",
            "addressdetails": 1,
            "zoom": 18,
            "accept-language": "ru",
        }
        try:
            raw = self._get("/reverse", params)
        except GeoError:
            with self._lock:
                hit = self._cache.get("reverse", {}).get(key)
                if hit:
                    return hit.get("data") or {}
            raise
        address = raw.get("address") or {}
        address = {k: clean_text(v, 180) for k, v in address.items() if isinstance(v, str)}
        locality = (
            address.get("city") or address.get("town") or address.get("village")
            or address.get("municipality") or address.get("hamlet") or address.get("county") or ""
        )
        street = " ".join(x for x in (address.get("road", ""), address.get("house_number", "")) if x).strip()
        label = " · ".join(x for x in (locality, street) if x) or clean_text(raw.get("display_name"), 160)
        data = {
            "display_name": clean_text(raw.get("display_name"), 500),
            "label": clean_text(label, 220),
            "address": address,
            "category": raw.get("category") or raw.get("class") or "",
            "type": raw.get("type") or "",
            "name": clean_text(raw.get("name") or "", 180),
            "lat": round(float(raw.get("lat", lat)), 7),
            "lon": round(float(raw.get("lon", lon)), 7),
        }
        with self._lock:
            self._cache.setdefault("reverse", {})[key] = {"ts": now, "data": data}
            if len(self._cache["reverse"]) > 500:
                for old_key in list(self._cache["reverse"])[:100]:
                    self._cache["reverse"].pop(old_key, None)
            self._persist()
        return data


def _osm_type_label(kind: str | None) -> str:
    return {
        "country": "страна", "state": "регион", "county": "район", "city": "город",
        "town": "город", "village": "село", "hamlet": "посёлок", "suburb": "район",
        "neighbourhood": "квартал", "road": "улица", "house_number": "дом", "house": "дом",
        "building": "здание", "amenity": "объект", "shop": "магазин", "tourism": "достопримечательность",
        "attraction": "достопримечательность", "peak": "вершина", "waterway": "водный объект",
        "railway": "железная дорога", "station": "станция", "airport": "аэропорт",
        "administrative": "административная единица", "residential": "жилой район",
        "university": "университет", "school": "школа", "postcode": "индекс",
    }.get(kind or "", kind or "место")


_geo_singleton: GeoService | None = None


def get_geo() -> GeoService:
    global _geo_singleton
    if _geo_singleton is None:
        _geo_singleton = GeoService()
    return _geo_singleton
