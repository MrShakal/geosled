"""Evidence tools for GEOINT verification.

Everything here is deliberately evidence-oriented: OpenStreetMap objects near a
candidate (Overpass), historical weather at a point/date (Open-Meteo), point
coordinates/UTM/elevation, and geodesic measuring. The functions return plain
dicts so the Flask layer and tests can use them directly.
"""
from __future__ import annotations

import copy
import math
import re
import threading
import time
from datetime import date as date_cls, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import requests

from . import config
from .util import atomic_write_json, clean_text, read_json

USER_AGENT = "GeoSled/1.2 (local GEOINT verification app; personal use)"

OVERPASS_ENDPOINTS = [
    "https://z.overpass-api.de/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
OVERPASS_TTL = 6 * 3600
WEATHER_TTL = 30 * 24 * 3600
WEATHER_RECENT_TTL = 6 * 3600
ELEVATION_TTL = 30 * 24 * 3600
MAX_RADIUS = 3000
MAX_LIMIT = 120


class ToolsError(RuntimeError):
    """A user-facing error from an evidence tool."""


# Fixed OSM tag presets. Keeping these server-side prevents arbitrary Overpass QL
# from being injected through the HTTP API while still covering the objects that
# matter most in photo geolocation.
PRESETS: dict[str, dict] = {
    "worship": {
        "label": "Церкви и храмы", "hint": "церковь, часовня, собор, храм",
        "selectors": [
            '["amenity"="place_of_worship"]',
            '["building"~"^(church|chapel|cathedral|temple)$"]',
        ],
    },
    "rail": {
        "label": "Железная дорога", "hint": "пути, платформы, станции",
        "selectors": [
            '["railway"~"^(rail|light_rail|subway|tram)$"]',
            '["railway"="platform"]',
            '["railway"="station"]',
        ],
    },
    "bridge": {
        "label": "Мосты и путепроводы", "hint": "bridge=yes, man_made=bridge",
        "selectors": ['["bridge"="yes"]', '["man_made"="bridge"]'],
    },
    "tower": {
        "label": "Вышки связи", "hint": "мачты, башни, телеком",
        "selectors": [
            '["man_made"~"^(tower|mast|communications_tower)$"]',
            '["tower:type"="communication"]',
        ],
    },
    "power": {
        "label": "ЛЭП и энергетика", "hint": "опоры, линии, подстанции",
        "selectors": ['["power"~"^(tower|pole|line|substation)$"]'],
    },
    "water": {
        "label": "Вода и водонапорные башни", "hint": "водоёмы, башни, охлаждение",
        "selectors": [
            '["natural"="water"]',
            '["man_made"~"^(water_tower|reservoir_covered|storage_tank)$"]',
            '["tower:type"="cooling"]',
            '["waterway"~"^(river|canal|stream)$"]',
        ],
    },
    "industrial": {
        "label": "Промзона и трубы", "hint": "заводы, трубы, промплощадки",
        "selectors": [
            '["landuse"="industrial"]',
            '["man_made"~"^(chimney|works|factory)$"]',
            '["building"="industrial"]',
        ],
    },
    "transport": {
        "label": "Остановки и транспорт", "hint": "остановки, парковки, станции",
        "selectors": [
            '["highway"="bus_stop"]',
            '["public_transport"="platform"]',
            '["amenity"="parking"]',
            '["railway"="station"]',
        ],
    },
    "education": {
        "label": "Школы и детсады", "hint": "школы, детсады, вузы, библиотеки",
        "selectors": ['["amenity"~"^(kindergarten|school|college|university|library)$"]'],
    },
    "shop": {
        "label": "Магазины и кафе", "hint": "shop, кафе, аптеки, банки, АЗС",
        "selectors": [
            '["shop"]',
            '["amenity"~"^(cafe|restaurant|fast_food|pharmacy|bank|fuel)$"]',
        ],
    },
    "landmark": {
        "label": "Памятники и ориентиры", "hint": "памятники, музеи, обзорные точки",
        "selectors": [
            '["tourism"~"^(attraction|viewpoint|monument|museum)$"]',
            '["historic"]',
        ],
    },
    "buildings": {
        "label": "Здания и этажность", "hint": "жилые дома, этажность, детские площадки — для оценки вида с высоты",
        "selectors": [
            '["building"]',
        ],
    },
    "playground": {
        "label": "Детские площадки", "hint": "leisure=playground — ориентир для жилых кварталов",
        "selectors": ['["leisure"="playground"]'],
    },
    # Special preset: search object names within the radius.
    "name": {
        "label": "По названию в OSM", "hint": "например, «Забыли штопор», «кафе»",
        "selectors": [],
    },
}


WMO_LABELS = {
    0: "ясно", 1: "преимущественно ясно", 2: "переменная облачность", 3: "облачно",
    45: "туман", 48: "туман с изморозью", 51: "слабая морось", 53: "морось", 55: "сильная морось",
    56: "ледяная морось", 57: "сильная ледяная морось", 61: "небольшой дождь", 63: "дождь",
    65: "сильный дождь", 66: "ледяной дождь", 67: "сильный ледяной дождь", 71: "небольшой снег",
    73: "снег", 75: "сильный снег", 77: "снежные зёрна", 80: "небольшие ливни",
    81: "ливни", 82: "сильные ливни", 85: "небольшие снежные ливни", 86: "снежные ливни",
    95: "гроза", 96: "гроза с градом", 99: "сильная гроза с градом",
}


def preset_list() -> list[dict]:
    return [{"id": key, "label": val["label"], "hint": val["hint"]}
            for key, val in PRESETS.items()]


def _now() -> float:
    return time.time()


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _validate_lat_lon(lat, lon) -> tuple[float, float]:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError) as exc:
        raise ToolsError("Широта и долгота должны быть числами.") from exc
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ToolsError("Координаты вне допустимого диапазона.")
    return lat, lon


def _regex_escape(text: str) -> str:
    """Escape a user phrase for an Overpass/PCRE name regex."""
    return re.sub(r'([.^$*+?()\[\]{}|\\"])', r"\\\1", text)


def build_overpass_query(lat: float, lon: float, radius: int = 500, preset: str = "worship",
                         q: str = "", limit: int = 50) -> str:
    lat, lon = _validate_lat_lon(lat, lon)
    if preset not in PRESETS:
        raise ToolsError("Неизвестный набор объектов OSM.")
    try:
        radius_i = int(radius)
        limit_i = int(limit)
    except (TypeError, ValueError) as exc:
        raise ToolsError("Радиус и лимит должны быть целыми числами.") from exc
    radius_i = max(10, min(MAX_RADIUS, radius_i))
    limit_i = max(1, min(MAX_LIMIT, limit_i))
    q_clean = clean_text(q or "", 80).strip()
    q_clean = q_clean.replace("\n", " ").replace("\r", " ")
    name_filter = f'["name"~"{_regex_escape(q_clean)}",i]' if q_clean else ""
    around = f"(around:{radius_i},{lat:.6f},{lon:.6f})"
    if preset == "name":
        if not q_clean:
            raise ToolsError("Для поиска по названию введите слово или название.")
        body = f"nwr{name_filter}{around};"
    else:
        clauses = ";".join(f"nwr{sel}{name_filter}{around}" for sel in PRESETS[preset]["selectors"])
        body = f"({clauses};);"
    return f"[out:json][timeout:25];{body}out center tags {limit_i};"


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _trim_tags(tags: dict | None) -> dict:
    out = {}
    for k, v in (tags or {}).items():
        if not isinstance(v, str):
            continue
        key = clean_text(k, 60)
        if not key:
            continue
        # Keep useful tags first, but never let one OSM object bloat the JSON.
        if k in {"name", "name:ru", "name:en", "amenity", "shop", "tourism", "historic", "railway",
                 "bridge", "man_made", "tower:type", "power", "operator", "brand", "religion",
                 "denomination", "building", "building:levels", "height", "ele", "addr:street",
                 "addr:housenumber", "addr:city", "addr:postcode", "opening_hours", "phone",
                 "website", "wikipedia", "description", "start_date", "tourism"}:
            out[key] = clean_text(v, 260)
    return out


def _category_for(tags: dict, preset_label: str) -> str:
    for key, value in (
        ("amenity", tags.get("amenity")), ("shop", tags.get("shop")), ("tourism", tags.get("tourism")),
        ("historic", tags.get("historic")), ("railway", tags.get("railway")), ("man_made", tags.get("man_made")),
        ("power", tags.get("power")), ("highway", tags.get("highway")), ("landuse", tags.get("landuse")),
    ):
        if value:
            return f"{key}: {value}"
    return preset_label


def parse_overpass_elements(elements: list[dict], lat: float, lon: float, preset: str = "",
                            limit: int = 50) -> list[dict]:
    parsed = []
    for el in elements or []:
        if not isinstance(el, dict):
            continue
        tags = el.get("tags") if isinstance(el.get("tags"), dict) else {}
        el_lat = el.get("lat")
        el_lon = el.get("lon")
        center = el.get("center") or {}
        if el_lat is None:
            el_lat = center.get("lat")
        if el_lon is None:
            el_lon = center.get("lon")
        if el_lat is None or el_lon is None:
            continue
        try:
            el_lat, el_lon = float(el_lat), float(el_lon)
        except (TypeError, ValueError):
            continue
        name = clean_text(tags.get("name:ru") or tags.get("name") or tags.get("brand") or tags.get("operator") or "", 180)
        osm_type = str(el.get("type") or "")
        osm_id = el.get("id")
        if not name:
            street = clean_text(tags.get("addr:street") or "", 80)
            house = clean_text(tags.get("addr:housenumber") or "", 20)
            name = (f"{street}, {house}" if street and house else clean_text(street, 120)) or "Объект OSM"
        preset_label = PRESETS.get(preset, {}).get("label", "Объект OSM")
        parsed.append({
            "id": f"{osm_type}/{osm_id}",
            "osm_type": osm_type,
            "osm_id": osm_id,
            "name": name,
            "category": _category_for(tags, preset_label),
            "lat": round(el_lat, 6),
            "lon": round(el_lon, 6),
            "distance_m": round(_haversine_m(lat, lon, el_lat, el_lon), 1),
            "tags": _trim_tags(tags),
            "osm_url": f"https://www.openstreetmap.org/{osm_type}/{osm_id}",
        })
    parsed.sort(key=lambda item: item["distance_m"])
    # The same church/cafe is often mapped twice: as a way/relation (building)
    # and as a POI node. Collapse same-name objects within 90 m and keep any
    # extra address tags from the duplicate on the surviving object.
    dedup: list[dict] = []
    for item in parsed:
        nk = re.sub(r"\W+", "", item["name"].lower())
        duplicate = None
        if nk:
            for kept in dedup:
                if (re.sub(r"\W+", "", kept["name"].lower()) == nk
                        and _haversine_m(item["lat"], item["lon"], kept["lat"], kept["lon"]) < 90):
                    duplicate = kept
                    break
        if duplicate is not None:
            for key, val in item["tags"].items():
                duplicate["tags"].setdefault(key, val)
            continue
        dedup.append(item)
    return dedup[:max(1, min(MAX_LIMIT, int(limit or 50)))]


class GeoTools:
    """Cached network-backed evidence tools (Overpass, Open-Meteo, coordinates)."""

    def __init__(self, cache_dir: Path | None = None):
        self.cache_dir = Path(cache_dir or config.CACHE_DIR)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_file = self.cache_dir / "tools_cache.json"
        self._lock = threading.Lock()
        self._cache = read_json(self.cache_file, {}) or {}
        if not isinstance(self._cache, dict):
            self._cache = {}
        for section in ("overpass", "weather", "elevation"):
            self._cache.setdefault(section, {})
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.7"})

    # ------------------------------------------------------------- cache helpers
    def _persist(self) -> None:
        try:
            atomic_write_json(self.cache_file, self._cache)
        except OSError:
            pass

    def _put(self, section: str, key: str, data: dict) -> None:
        with self._lock:
            store = self._cache.setdefault(section, {})
            store[key] = {"ts": _now(), "data": copy.deepcopy(data)}
            if len(store) > 200:
                for old in list(store)[:80]:
                    store.pop(old, None)
            self._persist()

    def _get(self, section: str, key: str, ttl: float, allow_stale: bool = False) -> dict | None:
        with self._lock:
            hit = (self._cache.get(section) or {}).get(key)
            if not hit:
                return None
            if _now() - hit.get("ts", 0) > ttl and not allow_stale:
                return None
            data = copy.deepcopy(hit.get("data") or {})
        return data

    # ------------------------------------------------------------- Overpass API
    def overpass(self, lat: float, lon: float, radius: int = 500, preset: str = "worship",
                 q: str = "", limit: int = 50) -> dict:
        lat, lon = _validate_lat_lon(lat, lon)
        if preset not in PRESETS:
            raise ToolsError("Неизвестный набор объектов OSM.")
        q_clean = clean_text(q or "", 80).strip()
        try:
            radius_i = max(10, min(MAX_RADIUS, int(radius)))
            limit_i = max(1, min(MAX_LIMIT, int(limit)))
        except (TypeError, ValueError) as exc:
            raise ToolsError("Радиус и лимит должны быть целыми числами.") from exc
        if preset == "name" and not q_clean:
            raise ToolsError("Для поиска по названию введите слово или название.")
        key = f"v3|{lat:.5f}|{lon:.5f}|{radius_i}|{preset}|{q_clean.lower()}|{limit_i}"
        hit = self._get("overpass", key, OVERPASS_TTL)
        if hit is not None:
            hit["cached"] = True
            return hit
        ql = build_overpass_query(lat, lon, radius_i, preset, q_clean, limit_i)
        last_error = ""
        payload = None
        used_endpoint = ""
        for endpoint in OVERPASS_ENDPOINTS:
            try:
                r = self.session.post(endpoint, data={"data": ql}, timeout=(4, 20))
                if r.status_code != 200:
                    last_error = f"HTTP {r.status_code}"
                    continue
                try:
                    candidate = r.json()
                except ValueError:
                    last_error = "не-JSON ответ"
                    continue
                if not isinstance(candidate, dict) or not isinstance(candidate.get("elements"), list):
                    last_error = "неожиданный формат"
                    continue
                remark = str(candidate.get("remark") or "")
                if remark and ("error" in remark.lower() or "timed out" in remark.lower()) and not candidate["elements"]:
                    last_error = clean_text(remark, 160)
                    continue
                payload = candidate
                used_endpoint = endpoint
                break
            except requests.RequestException as exc:
                last_error = str(exc)[:120]
                continue
            except Exception as exc:  # noqa: BLE001 - one bad mirror must not kill the query
                last_error = str(exc)[:120]
                continue
        if payload is None:
            stale = self._get("overpass", key, 10 ** 9, allow_stale=True)
            if stale is not None:
                stale["cached"] = True
                stale["stale"] = True
                stale["warning"] = ("Overpass API сейчас перегружен. Показаны последние полученные "
                                    "данные из локального кеша.")
                return stale
            raise ToolsError("Overpass API сейчас не отвечает (публичные серверы перегружены). "
                             "Попробуйте через 1–2 минуты, уменьшите радиус или повторите запрос.")
        raw_elements = payload.get("elements") or []
        results = parse_overpass_elements(raw_elements, lat, lon, preset, limit_i)
        data = {
            "center": {"lat": round(lat, 6), "lon": round(lon, 6)},
            "radius": radius_i,
            "preset": preset,
            "preset_label": PRESETS[preset]["label"],
            "query": q_clean,
            "limit": limit_i,
            "count": len(results),
            "truncated": len(raw_elements) >= limit_i,
            "results": results,
            "endpoint": urlparse(used_endpoint).netloc,
            "source": "OpenStreetMap · Overpass API (ODbL)",
            "fetched_at": _iso_now(),
            "cached": False,
        }
        self._put("overpass", key, data)
        return data

    # --------------------------------------------------------------- weather API
    @staticmethod
    def _parse_date(date_str: str) -> date_cls:
        try:
            day = date_cls.fromisoformat((date_str or "").strip())
        except Exception as exc:
            raise ToolsError("Укажите дату в формате ГГГГ-ММ-ДД.") from exc
        if not (1940 <= day.year <= 2100):
            raise ToolsError("Погодный архив доступен для дат с 1940 года.")
        return day

    @staticmethod
    def _weather_rows(hourly: dict) -> list[dict]:
        times = hourly.get("time") or []
        rows = []
        for i, stamp in enumerate(times):
            def val(name, idx=i):
                arr = hourly.get(name)
                return arr[idx] if isinstance(arr, list) and idx < len(arr) else None
            code = val("weather_code")
            snow_depth_m = val("snow_depth")
            try:
                snow_depth_cm = round(float(snow_depth_m) * 100, 1) if snow_depth_m is not None else None
            except (TypeError, ValueError):
                snow_depth_cm = None
            rows.append({
                "time": str(stamp)[11:16] if len(str(stamp)) >= 16 else str(stamp),
                "temperature_c": val("temperature_2m"),
                "apparent_c": val("apparent_temperature"),
                "precipitation_mm": val("precipitation"),
                "snowfall_cm": val("snowfall"),
                "snow_depth_cm": snow_depth_cm,
                "cloud_cover_pct": val("cloud_cover"),
                "weather_code": int(code) if code is not None else None,
                "weather_label": WMO_LABELS.get(int(code), "—") if code is not None else "—",
                "wind_kmh": val("wind_speed_10m"),
                "gust_kmh": val("wind_gusts_10m"),
                "humidity_pct": val("relative_humidity_2m"),
            })
        return rows

    def _fetch_weather(self, base: str, params: dict) -> dict | None:
        try:
            r = self.session.get(base, params=params, timeout=(6, 30))
            if r.status_code != 200:
                return None
            j = r.json()
            if not isinstance(j, dict) or j.get("error"):
                return None
            hourly = j.get("hourly") or {}
            if not hourly.get("time"):
                return None
            return j
        except (requests.RequestException, ValueError):
            return None

    def weather(self, lat: float, lon: float, date_str: str, time_str: str | None = None) -> dict:
        lat, lon = _validate_lat_lon(lat, lon)
        day = self._parse_date(date_str)
        clean_time = (time_str or "").strip()
        selected_hour = None
        if clean_time:
            m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", clean_time)
            if not m:
                raise ToolsError("Время должно быть в формате ЧЧ:ММ.")
            hh, mm = int(m.group(1)), int(m.group(2))
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                raise ToolsError("Проверьте часы и минуты.")
            selected_hour = hh if mm < 30 else min(23, hh + 1)
        else:
            clean_time = ""
        key = f"{lat:.4f}|{lon:.4f}|{day.isoformat()}|{clean_time}"
        hit = self._get("weather", key, WEATHER_TTL)
        if hit is not None:
            hit["cached"] = True
            return hit
        params = {
            "latitude": f"{lat:.5f}", "longitude": f"{lon:.5f}",
            "start_date": day.isoformat(), "end_date": day.isoformat(),
            "hourly": ("temperature_2m,apparent_temperature,precipitation,snowfall,snow_depth,"
                       "cloud_cover,weather_code,wind_speed_10m,wind_gusts_10m,relative_humidity_2m"),
            "timezone": "auto",
        }
        archive_url = "https://archive-api.open-meteo.com/v1/archive"
        forecast_url = "https://api.open-meteo.com/v1/forecast"
        raw = self._fetch_weather(archive_url, params)
        source_kind = "archive"
        source_url = archive_url
        source_label = "Open-Meteo Historical Weather API (архив, модель ERA5)"
        ttl = WEATHER_TTL
        if raw is None:
            # Archive lags by several days. For recent dates use Open-Meteo's
            # modelled reanalysis/forecast endpoint, clearly labelled as such.
            today = date_cls.today()
            if -2 <= (day - today).days <= 14:
                raw = self._fetch_weather(forecast_url, params)
                source_kind = "recent"
                source_url = forecast_url
                source_label = "Open-Meteo Forecast API (смоделированные данные для недавней даты)"
                ttl = WEATHER_RECENT_TTL
        if raw is None:
            stale = self._get("weather", key, 10 ** 9, allow_stale=True)
            if stale is not None:
                stale["cached"] = True
                stale["stale"] = True
                stale["warning"] = "Погодный сервис недоступен; показаны сохранённые данные."
                return stale
            raise ToolsError("Не удалось получить погоду за эту дату. Архив доступен с задержкой "
                             "несколько дней; для будущих дат данных нет.")
        hourly = raw.get("hourly") or {}
        times = hourly.get("time") or []
        wanted_idx = [i for i, t in enumerate(times) if str(t).startswith(day.isoformat())]
        if wanted_idx and len(wanted_idx) < len(times):
            hourly = {k: [v[i] for i in wanted_idx] if isinstance(v, list) else v for k, v in hourly.items()}
        rows = self._weather_rows(hourly)
        if not rows:
            raise ToolsError("Погодный сервис не вернул почасовые данные.")
        # Keep the date's 24 hours (archive), or the requested slice for recent dates.
        rows = [r for r in rows if r["time"] and r["time"][:2].isdigit()]
        selected = rows[selected_hour] if selected_hour is not None and selected_hour < len(rows) else None
        if selected_hour is not None and selected is None:
            selected_hour = None
        def nums(name):
            return [float(r[name]) for r in rows if isinstance(r.get(name), (int, float))]

        temps = nums("temperature_c")
        precip = nums("precipitation_mm")
        snowfall = nums("snowfall_cm")
        snowdepth = nums("snow_depth_cm")
        cloud = nums("cloud_cover_pct")
        wind = nums("wind_kmh")
        codes = [r["weather_code"] for r in rows if r.get("weather_code") is not None]
        dominant_code = max(set(codes), key=codes.count) if codes else None
        day_summary = {
            "temp_min_c": min(temps) if temps else None,
            "temp_max_c": max(temps) if temps else None,
            "precipitation_total_mm": round(sum(precip), 1) if precip else None,
            "snowfall_total_cm": round(sum(snowfall), 1) if snowfall else None,
            "snow_depth_max_cm": max(snowdepth) if snowdepth else None,
            "cloud_mean_pct": round(sum(cloud) / len(cloud)) if cloud else None,
            "wind_max_kmh": max(wind) if wind else None,
            "weather_code": dominant_code,
            "weather_label": WMO_LABELS.get(int(dominant_code), "—") if dominant_code is not None else "—",
        }
        data = {
            "lat": round(lat, 6), "lon": round(lon, 6), "date": day.isoformat(),
            "timezone": raw.get("timezone") or "", "timezone_abbr": raw.get("timezone_abbreviation") or "",
            "time": clean_time or None, "selected_hour": selected_hour,
            "selected": selected, "day": day_summary,
            "hours": rows,
            "source_kind": source_kind, "source_label": source_label, "source_url": source_url,
            "fetched_at": _iso_now(), "cached": False,
            "note": ("Архивный реанализ — это модельные данные, а не показания конкретной станции. "
                     "Они помогают проверить снег, облачность, осадки и температуру, но не заменяют "
                     "метеожурнал и не доказывают точку."),
        }
        self._put("weather", key, data)
        return data

    # ---------------------------------------------------------- point info + elevation
    def _elevation(self, lat: float, lon: float) -> float | None:
        key = f"{lat:.4f}|{lon:.4f}"
        hit = self._get("elevation", key, ELEVATION_TTL)
        if hit is not None:
            return hit.get("elevation_m")
        try:
            r = self.session.get("https://api.open-meteo.com/v1/elevation",
                                 params={"latitude": f"{lat:.5f}", "longitude": f"{lon:.5f}"},
                                 timeout=(5, 20))
            if r.status_code != 200:
                return None
            arr = r.json().get("elevation")
            if isinstance(arr, list) and arr and arr[0] is not None:
                elev = round(float(arr[0]), 1)
                self._put("elevation", key, {"elevation_m": elev})
                return elev
        except (requests.RequestException, ValueError, TypeError):
            return None
        return None

    def point_info(self, lat: float, lon: float) -> dict:
        lat, lon = _validate_lat_lon(lat, lon)
        from pyproj import Transformer
        from .sun import _tz_from_coords
        # Decimal degrees -> degrees/minutes/seconds.
        def dms(value: float, positive: str, negative: str) -> str:
            sign = positive if value >= 0 else negative
            v = abs(value)
            deg = int(v)
            minutes_full = (v - deg) * 60
            minutes = int(minutes_full)
            seconds = (minutes_full - minutes) * 60
            return f"{deg}°{minutes:02d}′{seconds:04.1f}″ {sign}"
        zone = int((lon + 180) // 6) + 1
        zone = max(1, min(60, zone))
        if lat >= 84:
            band = "Z"
        elif lat < -80:
            band = "A"
        else:
            band = "CDEFGHJKLMNPQRSTUVWX"[min(19, max(0, int((lat + 80) // 8)))]
        epsg = 32600 + zone if lat >= 0 else 32700 + zone
        try:
            tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
            easting, northing = tr.transform(lon, lat)
            utm_text = f"{zone}{band} {easting:.0f} {northing:.0f}"
            utm = {"zone": zone, "band": band, "epsg": epsg, "easting": round(easting, 1), "northing": round(northing, 1),
                   "text": utm_text}
        except Exception:
            utm = None
        try:
            tz = _tz_from_coords(lat, lon)
        except Exception:
            tz = None
        elevation = self._elevation(lat, lon)
        return {
            "lat": round(lat, 6), "lon": round(lon, 6),
            "decimal": f"{lat:.6f}, {lon:.6f}",
            "dms_lat": dms(lat, "с.ш.", "ю.ш."), "dms_lon": dms(lon, "в.д.", "з.д."),
            "dms_text": f"{dms(lat, 'с.ш.', 'ю.ш.')}, {dms(lon, 'в.д.', 'з.д.')}",
            "utm": utm, "elevation_m": elevation, "timezone": tz,
            "elevation_note": "Высота — по цифровой модели рельефа Open-Meteo (approx.), не из EXIF.",
        }

    def measure(self, lat1: float, lon1: float, lat2: float, lon2: float) -> dict:
        lat1, lon1 = _validate_lat_lon(lat1, lon1)
        lat2, lon2 = _validate_lat_lon(lat2, lon2)
        from pyproj import Geod
        geod = Geod(ellps="WGS84")
        azimuth, back_azimuth, distance = geod.inv(lon1, lat1, lon2, lat2)
        def label(deg: float) -> str:
            names = ["север", "северо-восток", "восток", "юго-восток", "юг", "юго-запад", "запад", "северо-запад"]
            return names[int(((deg % 360) + 22.5) // 45) % 8]
        return {
            "distance_m": round(abs(distance), 1),
            "distance_km": round(abs(distance) / 1000, 3),
            "bearing_deg": round(azimuth % 360, 1), "bearing_label": label(azimuth % 360),
            "back_bearing_deg": round(back_azimuth % 360, 1), "back_bearing_label": label(back_azimuth % 360),
            "lat1": round(lat1, 6), "lon1": round(lon1, 6),
            "lat2": round(lat2, 6), "lon2": round(lon2, 6),
        }
