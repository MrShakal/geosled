"""Local EXIF / XMP / GPS / capture-time extraction."""
from __future__ import annotations

import math
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from PIL import ExifTags, Image

from .util import clean_text, now_utc

LABELS = {
    # Image / base IFD
    270: ("Описание изображения", "Основное"),
    271: ("Производитель камеры", "Камера"),
    272: ("Модель камеры", "Камера"),
    274: ("Ориентация", "Изображение"),
    282: ("Разрешение по X", "Изображение"),
    283: ("Разрешение по Y", "Изображение"),
    296: ("Единица разрешения", "Изображение"),
    305: ("Программа обработки", "Камера"),
    306: ("Дата изменения файла (EXIF)", "Даты"),
    315: ("Автор", "Авторство"),
    33432: ("Авторское право", "Авторство"),
    34665: ("Смещение EXIF-каталога", "Служебное"),
    34853: ("Смещение GPS-каталога", "Служебное"),
    # Exif IFD
    33434: ("Выдержка", "Съёмочные параметры"),
    33437: ("Диафрагма", "Съёмочные параметры"),
    34850: ("Режим экспозиции", "Съёмочные параметры"),
    34855: ("ISO", "Съёмочные параметры"),
    36864: ("Версия EXIF", "Служебное"),
    36867: ("Дата и время съёмки", "Даты"),
    36868: ("Дата и время оцифровки", "Даты"),
    36880: ("Часовой пояс изменения", "Даты"),
    36881: ("Часовой пояс съёмки", "Даты"),
    36882: ("Часовой пояс оцифровки", "Даты"),
    37121: ("Конфигурация компонентов", "Служебное"),
    37377: ("Выдержка (APEX)", "Съёмочные параметры"),
    37378: ("Диафрагма (APEX)", "Съёмочные параметры"),
    37380: ("Смещение экспозиции", "Съёмочные параметры"),
    37381: ("Максимальная диафрагма", "Съёмочные параметры"),
    37382: ("Расстояние до объекта", "Съёмочные параметры"),
    37383: ("Режим измерения", "Съёмочные параметры"),
    37384: ("Источник света", "Съёмочные параметры"),
    37385: ("Вспышка", "Съёмочные параметры"),
    37386: ("Фокусное расстояние", "Съёмочные параметры"),
    37520: ("Доли секунды изменения", "Даты"),
    37521: ("Доли секунды съёмки", "Даты"),
    37522: ("Доли секунды оцифровки", "Даты"),
    40960: ("Версия FlashPix", "Служебное"),
    40961: ("Цветовое пространство", "Изображение"),
    40962: ("Ширина пикселей", "Изображение"),
    40963: ("Высота пикселей", "Изображение"),
    41486: ("Фокусное расстояние в 35-мм экв.", "Съёмочные параметры"),
    41487: ("Разрешение по X фокальной плоскости", "Съёмочные параметры"),
    41488: ("Единица фокальной плоскости", "Съёмочные параметры"),
    41495: ("Тип сенсора", "Съёмочные параметры"),
    41986: ("Режим экспозиции", "Съёмочные параметры"),
    41987: ("Баланс белого", "Съёмочные параметры"),
    41989: ("Фокусное расстояние (35-мм экв.)", "Съёмочные параметры"),
    41990: ("Сюжетная программа", "Съёмочные параметры"),
    41991: ("Контраст", "Съёмочные параметры"),
    41992: ("Насыщенность", "Съёмочные параметры"),
    41993: ("Резкость", "Съёмочные параметры"),
    42016: ("Уникальный идентификатор изображения", "Служебное"),
    42032: ("Владелец камеры", "Авторство"),
    42033: ("Серийный номер камеры", "Камера"),
    42034: ("Объектив", "Камера"),
    42035: ("Производитель объектива", "Камера"),
    42036: ("Модель объектива", "Камера"),
    42037: ("Серийный номер объектива", "Камера"),
    42038: ("Поправка объектива", "Камера"),
    # GPS IFD
    0: ("Версия GPS", "GPS"),
    1: ("Широта: север/юг", "GPS"),
    2: ("Широта", "GPS"),
    3: ("Долгота: восток/запад", "GPS"),
    4: ("Долгота", "GPS"),
    5: ("Высота: над/под уровнем моря", "GPS"),
    6: ("Высота", "GPS"),
    7: ("Время GPS (UTC)", "GPS"),
    8: ("Спутники", "GPS"),
    9: ("Статус GPS", "GPS"),
    10: ("Режим измерения", "GPS"),
    11: ("Точность DOP", "GPS"),
    12: ("Единица скорости", "GPS"),
    13: ("Скорость", "GPS"),
    14: ("Направление движения: ориентир", "GPS"),
    15: ("Направление движения", "GPS"),
    16: ("Направление камеры: ориентир", "GPS"),
    17: ("Направление камеры", "GPS"),
    18: ("Геодезическая система", "GPS"),
    19: ("Широта назначения: север/юг", "GPS"),
    20: ("Широта назначения", "GPS"),
    21: ("Долгота назначения: восток/запад", "GPS"),
    22: ("Долгота назначения", "GPS"),
    23: ("Азимут на цель: ориентир", "GPS"),
    24: ("Азимут на цель", "GPS"),
    25: ("Расстояние до цели: единица", "GPS"),
    26: ("Расстояние до цели", "GPS"),
    27: ("Метод обработки", "GPS"),
    28: ("Область информации", "GPS"),
    29: ("Дата GPS (UTC)", "GPS"),
    30: ("Дифференциальная коррекция", "GPS"),
    31: ("Погрешность позиции", "GPS"),
}

DATE_ORIGINAL = 36867
DATE_DIGITIZED = 36868
DATE_CHANGED = 306
OFFSET_ORIGINAL = 36881
OFFSET_GENERAL = 36880
OFFSET_DIGITIZED = 36882
SUB_SEC_ORIGINAL = 37521
EXIF_IFD = ExifTags.IFD.Exif
GPS_IFD = ExifTags.IFD.GPSInfo

EDITORS = ("photoshop", "lightroom", "gimp", "snapseed", "picsart", "facetune", "canva", "affinity")
MESSENGERS = ("whatsapp", "telegram", "instagram", "viber", "signal", "snapseed", "screenshot")


class _SafeJSON:
    """Convert PIL/exif values to JSON-safe primitives."""

    @classmethod
    def convert(cls, value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            if isinstance(value, float) and not math.isfinite(value):
                return str(value)
            return value
        if isinstance(value, bytes):
            try:
                text = value.decode("utf-8").rstrip("\x00")
                if all(ch.isprintable() or ch in "\r\n\t" for ch in text):
                    return text.strip()
            except UnicodeDecodeError:
                pass
            return "0x" + value[:64].hex()
        if isinstance(value, dict):
            return {str(k): cls.convert(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [cls.convert(v) for v in value]
        try:
            numerator = getattr(value, "numerator", None)
            denominator = getattr(value, "denominator", None)
            if numerator is not None and denominator:
                return float(numerator) / float(denominator)
        except Exception:
            pass
        return clean_text(value, 500)


def _tag_name(tag_id: int) -> str:
    try:
        return ExifTags.TAGS.get(tag_id, f"0x{tag_id:04X}")
    except Exception:
        return f"0x{tag_id:04X}"


def _label(tag_id: int) -> str:
    item = LABELS.get(tag_id)
    return item[0] if item else _tag_name(tag_id)


def _group(tag_id: int) -> str:
    item = LABELS.get(tag_id)
    return item[1] if item else "EXIF"


def _fmt_rational(value: Any) -> str | None:
    try:
        if hasattr(value, "numerator"):
            n, d = value.numerator, value.denominator
            if d == 1:
                return str(int(n))
            return f"{n}/{d}"
        f = float(value)
        if not math.isfinite(f):
            return None
        if abs(f - round(f)) < 1e-9:
            return str(int(round(f)))
        return f"{f:.4g}"
    except Exception:
        return None


def _human_value(tag_id: int, value: Any, exif_ifd: dict) -> str:
    """Human-friendly value for the metadata table."""
    try:
        if isinstance(value, bytes):
            value = _SafeJSON.convert(value)
        if isinstance(value, str) and not value.strip():
            return "—"
        if tag_id == 33434:  # exposure time seconds
            f = float(value)
            if f > 0:
                return "1/" + str(int(round(1 / f))) + " с" if f < 0.5 else f"{f:.2f} с"
            return str(value)
        if tag_id == 33437:
            return f"f/{float(value):.1f}".replace(".", ",")
        if tag_id in (37377, 37378):  # APEX values
            return f"{float(value):.2f}".replace(".", ",")
        if tag_id == 40961:
            return {1: "sRGB", 2: "Adobe RGB", 65535: "не указано"}.get(int(float(value)), str(value))
        if tag_id == 37385:
            v = int(value)
            return "сработала" if v & 1 else "не сработала"
        if tag_id == 41986:
            return {0: "авто", 1: "ручная", 2: "брекетинг", 3: "авто + вспышка"}.get(int(value), str(value))
        if tag_id == 41987:
            return {0: "авто", 1: "дневной свет", 2: "облачно", 3: "лампа накаливания", 4: "люминесцентная"}.get(int(value), str(value))
        if tag_id in (37520, 37521, 37522):
            return str(value).lstrip("0") or "0"
        if tag_id == 37386:
            return f"{float(value):.1f} мм".replace(".", ",")
        if tag_id in (41486, 41989):
            return f"{float(value):.0f} мм".replace(".", ",")
        if tag_id in (36867, 36868, 306):
            return _pretty_exif_date(str(value))
        if tag_id == 274:
            return {1: "обычная", 2: "зеркально по горизонтали", 3: "поворот 180°", 6: "поворот 90° по часовой",
                    8: "поворот 90° против часовой", 5: "зеркало + 90°", 7: "зеркало + 90°"}.get(int(value), str(value))
        if tag_id in (282, 283):
            return f"{float(value):g} dpi"
        if isinstance(value, float):
            return f"{value:.4f}".rstrip("0").rstrip(".").replace(".", ",")
        return clean_text(value, 600)
    except Exception:
        return clean_text(_SafeJSON.convert(value), 600)


def _pretty_exif_date(raw: str) -> str:
    m = re.match(r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", raw.strip())
    if m:
        return f"{m.group(3)}.{m.group(2)}.{m.group(1)} {m.group(4)}:{m.group(5)}:{m.group(6)}"
    return raw


def _parse_exif_dt(raw: Any) -> datetime | None:
    s = str(raw or "").strip().strip("\x00")
    m = re.match(r"^(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})", s)
    if not m:
        return None
    try:
        y, mo, d, h, mi, se = map(int, m.groups())
        if not (1980 <= y <= now_utc().year + 1):
            return None
        return datetime(y, mo, d, h, mi, se)
    except ValueError:
        return None


def _parse_offset(raw: Any) -> str | None:
    s = str(raw or "").strip()
    m = re.match(r"^([+-])(\d{2}):?(\d{2})$", s)
    if not m:
        return None
    try:
        hours, minutes = int(m.group(2)), int(m.group(3))
        if hours <= 14 and minutes < 60:
            return f"{m.group(1)}{hours:02d}:{minutes:02d}"
    except Exception:
        pass
    return None


def _offset_delta(offset: str) -> timezone:
    sign = 1 if offset[0] == "+" else -1
    h, m = int(offset[1:3]), int(offset[4:6])
    return timezone(sign * timedelta(hours=h, minutes=m))


def _gps_degrees(values: Any, ref: Any) -> float | None:
    try:
        if isinstance(values, (tuple, list)):
            d, m, s = (float(v) for v in values)
            dec = d + m / 60.0 + s / 3600.0
        else:
            dec = float(values)
        if str(ref or "").strip().upper() in ("S", "W"):
            dec = -dec
        return dec
    except Exception:
        return None


def _parse_gps(gps: dict) -> dict | None:
    lat = _gps_degrees(gps.get(2), gps.get(1))
    lon = _gps_degrees(gps.get(4), gps.get(3))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if abs(lat) < 1e-7 and abs(lon) < 1e-7:
        return None
    out: dict[str, Any] = {"lat": round(lat, 7), "lon": round(lon, 7), "source": "EXIF GPS"}
    alt = gps.get(6)
    if alt is not None:
        try:
            alt_val = float(alt)
            if int(gps.get(5, 0) or 0) == 1:
                alt_val = -alt_val
            out["altitude_m"] = round(alt_val, 1)
        except Exception:
            pass
    try:
        if gps.get(17) is not None:
            out["img_direction_deg"] = round(float(gps.get(17)), 1)
    except Exception:
        pass
    datum = gps.get(18)
    if datum:
        out["datum"] = clean_text(datum, 80)
    return out


def _gps_utc(gps: dict) -> datetime | None:
    date_raw = gps.get(29)
    time_raw = gps.get(7)
    if not date_raw or not time_raw:
        return None
    dm = re.match(r"^(\d{4}):(\d{2}):(\d{2})", str(date_raw).strip())
    if not dm or not isinstance(time_raw, (tuple, list)) or len(time_raw) < 2:
        return None
    try:
        y, mo, d = map(int, dm.groups())
        h = int(float(time_raw[0]))
        mi = int(float(time_raw[1]))
        sec = int(float(time_raw[2])) if len(time_raw) > 2 else 0
        return datetime(y, mo, d, h, mi, sec, tzinfo=timezone.utc)
    except Exception:
        return None


def _timezone_for(lat: float, lon: float) -> str | None:
    try:
        finder = _get_timezone_finder()
        name = finder.timezone_at(lng=lon, lat=lat)
        if not name:
            name = finder.closest_timezone_at(lng=lon, lat=lat)
        if name:
            ZoneInfo(name)  # validate
        return name
    except Exception:
        return None


_TZ_FINDER = None


def _get_timezone_finder():
    global _TZ_FINDER
    if _TZ_FINDER is None:
        from timezonefinder import TimezoneFinder

        _TZ_FINDER = TimezoneFinder()
    return _TZ_FINDER


def _build_taken_at(dt: datetime, raw: str, source: str, offset_raw: str | None,
                    gps: dict | None) -> dict:
    record: dict[str, Any] = {
        "raw": raw,
        "source": source,
        "date": dt.strftime("%Y-%m-%d"),
        "time": dt.strftime("%H:%M:%S"),
    }
    tz_name = None
    if gps:
        tz_name = _timezone_for(gps["lat"], gps["lon"])
        record["timezone"] = tz_name
    offset = _parse_offset(offset_raw)
    if offset:
        aware = dt.replace(tzinfo=_offset_delta(offset))
        record["offset"] = offset
        record["offset_source"] = "EXIF"
        record["timezone_inferred"] = False
    elif tz_name and gps:
        try:
            aware = dt.replace(tzinfo=ZoneInfo(tz_name))
            record["offset"] = aware.strftime("%z")[:3] + ":" + aware.strftime("%z")[3:]
            record["offset_source"] = "определён по координатам"
            record["timezone_inferred"] = True
        except Exception:
            record["timezone_inferred"] = False
            aware = None
    else:
        record["timezone_inferred"] = False
        aware = None
    record["iso"] = aware.isoformat(timespec="seconds") if aware else dt.isoformat(timespec="seconds")
    record["utc"] = aware.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if aware else None
    return record


def _date_from_filename(name: str) -> list[dict]:
    out = []
    base = os.path.basename(name)
    patterns = [
        (r"(?<!\d)(20\d{2}|19\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:[_\-\sT]?([01]\d|2[0-3])([0-5]\d)([0-5]\d))?", "YYYYMMDD"),
        (r"(?<!\d)(20\d{2}|19\d{2})[-_.](0[1-9]|1[0-2])[-_.](0[1-9]|[12]\d|3[01])", "YYYY-MM-DD"),
        (r"(?<!\d)(0[1-9]|[12]\d|3[01])[-_.](0[1-9]|1[0-2])[-_.](20\d{2}|19\d{2})", "DD-MM-YYYY"),
    ]
    for pattern, kind in patterns:
        for m in re.finditer(pattern, base):
            try:
                if kind == "YYYYMMDD":
                    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    hh, mm, ss = m.group(4), m.group(5), m.group(6)
                elif kind == "YYYY-MM-DD":
                    y, mo, d, hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3)), None, None, None
                else:
                    y, mo, d, hh, mm, ss = int(m.group(3)), int(m.group(2)), int(m.group(1)), None, None, None
                dt = datetime(y, mo, d)
                item = {"date": dt.strftime("%Y-%m-%d"), "source": "Имя файла", "raw": m.group(0), "kind": "filename"}
                if hh is not None:
                    item["time"] = f"{hh}:{mm}:{ss}"
                out.append(item)
            except Exception:
                continue
    # de-duplicate
    seen = set()
    result = []
    for item in out:
        key = (item["date"], item.get("time"))
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result[:4]


def _xmp_fields(im: Image.Image) -> list[dict]:
    fields = []
    try:
        xmp = im.getxmp() or {}
    except Exception:
        xmp = {}

    def walk(obj: Any, prefix: str = "") -> None:
        if len(fields) >= 80:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, f"{prefix}.{k}" if prefix else str(k))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                walk(v, f"{prefix}[{i}]")
        elif isinstance(obj, (str, int, float)):
            text = clean_text(obj, 500)
            if text and prefix and not prefix.endswith("_attrs") and "about" not in prefix.lower():
                fields.append({"source": "XMP", "key": prefix, "value": text})

    walk(xmp)
    if not fields:
        # Pillow could not parse XMP (e.g. defusedxml missing) — read raw header.
        raw = im.info.get("xmp")
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if isinstance(raw, str) and raw:
            for tag, value in re.findall(r"<([A-Za-z0-9_]+:[A-Za-z0-9_]+)[^>]*>([^<]{1,400})</\1>", raw)[:80]:
                text = clean_text(value, 500)
                if text:
                    fields.append({"source": "XMP", "key": tag, "value": text})
    # de-dupe exact pairs
    seen = set()
    unique = []
    for f in fields:
        key = (f["key"], f["value"])
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique[:80]


def _png_and_generic_text(im: Image.Image) -> list[dict]:
    skip = {"exif", "xmp", "icc_profile", "photoshop", "adobe", "adobe_transform", "jfif",
            "jfif_version", "jfif_unit", "jfif_density", "dpi", "progression", "progressive",
            "jpeg_component_sampling", "loop", "duration", "transparency", "background"}
    fields = []
    for key, value in im.info.items():
        if key.lower() in skip or isinstance(value, (bytes, bytearray)):
            continue
        if isinstance(value, (str, int, float)):
            text = clean_text(value, 600)
            if text and len(text) < 600:
                fields.append({"source": "Метаданные контейнера", "key": str(key), "value": text})
    return fields[:40]


def _filename_source(meta: dict) -> str:
    """Which software likely handled the file, judging by Software tag."""
    sw = str(meta.get("software") or "").lower()
    for ed in EDITORS:
        if ed in sw:
            return ed
    for m in MESSENGERS:
        if m in sw:
            return m
    return ""


def _clean_make_model(make: str, model: str) -> tuple[str, str]:
    make_s, model_s = clean_text(make), clean_text(model)
    if make_s and model_s.lower().startswith(make_s.lower()):
        model_s = model_s[len(make_s):].strip()
    return make_s, model_s


def analyze(job_dir: Path, file_block: dict) -> dict:
    """Read all locally available metadata from the original image."""
    original_path = job_dir / file_block["original"]
    warnings: list[str] = []
    fields: list[dict] = []
    dates: list[dict] = []
    camera: dict[str, Any] = {}
    gps = None
    taken_at = None

    with Image.open(original_path) as im:
        exif = im.getexif()
        try:
            exif_ifd = dict(exif.get_ifd(EXIF_IFD) or {})
        except Exception:
            exif_ifd = {}
        try:
            gps_ifd = dict(exif.get_ifd(GPS_IFD) or {})
        except Exception:
            gps_ifd = {}

        # --- table rows -------------------------------------------------
        for tag_id, raw_value in exif.items():
            if tag_id in (EXIF_IFD, GPS_IFD):
                continue
            val = _human_value(tag_id, raw_value, exif_ifd)
            fields.append({"group": _group(tag_id), "label": _label(tag_id),
                           "key": _tag_name(tag_id), "value": val})
        for tag_id, raw_value in exif_ifd.items():
            val = _human_value(tag_id, raw_value, exif_ifd)
            fields.append({"group": _group(tag_id), "label": _label(tag_id),
                           "key": _tag_name(tag_id), "value": val})
        for tag_id, raw_value in gps_ifd.items():
            if tag_id in (1, 2, 3, 4):
                continue
            val = _human_value(tag_id, raw_value, exif_ifd)
            fields.append({"group": "GPS", "label": _label(tag_id),
                           "key": _tag_name(tag_id), "value": val})

        # --- camera -----------------------------------------------------
        make_raw = exif.get(271) or exif_ifd.get(42035) or ""
        model_raw = exif.get(272) or exif_ifd.get(42036) or ""
        make_s, model_s = _clean_make_model(str(make_raw), str(model_raw))
        camera = {
            "make": make_s or None,
            "model": model_s or None,
            "lens": clean_text(exif_ifd.get(42036) or exif_ifd.get(42034) or "", 160) or None,
            "software": clean_text(exif.get(305) or "", 160) or None,
            "artist": clean_text(exif.get(315) or "", 160) or None,
            "copyright": clean_text(exif.get(33432) or "", 240) or None,
        }
        settings = {}
        try:
            if exif_ifd.get(33437) is not None:
                settings["aperture"] = f"f/{float(exif_ifd[33437]):.1f}".replace(".", ",")
            if exif_ifd.get(33434) is not None:
                t = float(exif_ifd[33434])
                settings["shutter"] = ("1/" + str(int(round(1 / t))) + " с") if 0 < t < 0.5 else f"{t:.2f} с".replace(".", ",")
            if exif_ifd.get(34855) is not None:
                settings["iso"] = str(int(float(exif_ifd[34855])))
            if exif_ifd.get(37386) is not None:
                settings["focal_mm"] = round(float(exif_ifd[37386]), 1)
            if exif_ifd.get(41989) is not None or exif_ifd.get(41486) is not None:
                settings["focal_35_mm"] = int(float(exif_ifd.get(41989) or exif_ifd.get(41486)))
        except Exception:
            pass

        # --- GPS --------------------------------------------------------
        gps = _parse_gps(gps_ifd)
        gps_dt = _gps_utc(gps_ifd)

        # --- dates ------------------------------------------------------
        dt_original = _parse_exif_dt(exif_ifd.get(DATE_ORIGINAL))
        dt_digitized = _parse_exif_dt(exif_ifd.get(DATE_DIGITIZED))
        dt_changed = _parse_exif_dt(exif.get(DATE_CHANGED))
        offset_original = exif_ifd.get(OFFSET_ORIGINAL) or exif_ifd.get(OFFSET_GENERAL) or exif_ifd.get(OFFSET_DIGITIZED)
        if dt_original is not None:
            taken_at = _build_taken_at(dt_original, str(exif_ifd.get(DATE_ORIGINAL)), "EXIF DateTimeOriginal",
                                       offset_original, gps)
            dates.append(taken_at)
        if dt_digitized is not None:
            rec = _build_taken_at(dt_digitized, str(exif_ifd.get(DATE_DIGITIZED)), "EXIF DateTimeDigitized",
                                  exif_ifd.get(OFFSET_DIGITIZED) or offset_original, gps)
            if not taken_at or (rec["date"], rec["time"]) != (taken_at["date"], taken_at["time"]):
                dates.append(rec)
            if taken_at is None:
                taken_at = rec
        if dt_changed is not None and (dt_original is None or dt_changed != dt_original):
            rec = _build_taken_at(dt_changed, str(exif.get(DATE_CHANGED)), "EXIF DateTime (изменение файла)",
                                  exif_ifd.get(OFFSET_GENERAL), gps)
            rec["kind"] = "modified"
            dates.append(rec)
        if gps_dt is not None:
            gps_rec = {"raw": gps_dt.strftime("%Y:%m:%d %H:%M:%S"), "source": "EXIF GPS-время (UTC)",
                       "date": gps_dt.strftime("%Y-%m-%d"), "time": gps_dt.strftime("%H:%M:%S"),
                       "timezone": "UTC", "offset": "+00:00", "offset_source": "GPS",
                       "timezone_inferred": False, "iso": gps_dt.isoformat(timespec="seconds").replace("+00:00", "Z"),
                       "utc": gps_dt.isoformat(timespec="seconds").replace("+00:00", "Z"), "kind": "gps_utc"}
            dates.append(gps_rec)
            if taken_at is None:
                taken_at = {
                    "raw": gps_rec["raw"], "source": "EXIF GPS-время (UTC)",
                    "date": gps_rec["date"], "time": gps_rec["time"],
                    "timezone": "UTC", "offset": "+00:00", "offset_source": "GPS",
                    "timezone_inferred": False, "iso": gps_rec["iso"], "utc": gps_rec["utc"],
                }

        # --- other containers ------------------------------------------
        other_fields = _xmp_fields(im) + _png_and_generic_text(im)
        for item in other_fields:
            fields.append({"group": "XMP / контейнер", "label": item["key"], "key": item["key"],
                           "value": clean_text(item["value"], 600)})

        exif_count = len(exif) + len(exif_ifd) + len(gps_ifd)

    # --- filename & file timestamps ------------------------------------
    name_dates = _date_from_filename(file_block.get("name", ""))
    dates.extend(name_dates)
    try:
        st = os.stat(original_path)
        created = getattr(st, "st_birthtime", None) or st.st_ctime
        modified = st.st_mtime
        file_times = {
            "created": datetime.fromtimestamp(created).astimezone().isoformat(timespec="seconds"),
            "modified": datetime.fromtimestamp(modified).astimezone().isoformat(timespec="seconds"),
        }
    except Exception:
        file_times = {}

    # --- warnings -------------------------------------------------------
    if exif_count == 0 and not other_fields:
        warnings.append("EXIF отсутствует. Дату и место съёмки по метаданным узнать нельзя — "
                        "это обычное дело для фото из мессенджеров и соцсетей.")
    elif dt_original is None and dt_digitized is None:
        warnings.append("EXIF не содержит исходной даты съёмки (DateTimeOriginal). "
                        "Дата изменения файла не равна дате съёмки.")
    if exif_count and not gps:
        warnings.append("В EXIF нет координат GPS. Место придётся устанавливать по содержанию кадра.")
    if gps:
        decimals = len(str(gps["lon"]).split(".")[-1])
        if decimals <= 2:
            warnings.append("Координаты GPS указаны с малой точностью — возможна ошибка в километры.")
    sw = camera.get("software")
    if sw:
        lower = sw.lower()
        if any(ed in lower for ed in EDITORS):
            warnings.append(f"Следы редактирования в поле Software: {sw}. Метаданные могли измениться.")
        elif any(m in lower for m in MESSENGERS):
            warnings.append(f"Файл обработан программой «{sw}» — часть метаданных могла быть удалена.")
    if taken_at:
        try:
            year = int(taken_at["date"][:4])
            if year < 1990 or year > now_utc().year + 1:
                warnings.append("Дата съёмки выглядит подозрительно — проверьте настройки часов камеры.")
        except Exception:
            pass
        if taken_at.get("timezone") is None and taken_at.get("utc") is None:
            warnings.append("Часовой пояс съёмки неизвестен: время показано как местное время камеры без смещения UTC.")
        if taken_at.get("timezone_inferred"):
            warnings.append("Часовой пояс определён по координатам, а не записан в EXIF. "
                            "У границы пояса или в час перевода часов возможна неточность.")
    if gps and gps.get("datum") and gps["datum"].upper() not in ("WGS-84", "WGS84"):
        warnings.append(f"Геодезическая система снимка: {gps['datum']} (не WGS-84) — координаты могут требовать пересчёта.")

    # date hints are not assertions that the shot was taken then
    for item in dates:
        if item.get("kind") not in ("modified", "filename", "gps_utc"):
            item.setdefault("kind", "capture")

    return {
        "exif_count": exif_count,
        "camera": camera,
        "settings": settings,
        "gps": gps,
        "taken_at": taken_at,
        "dates": dates,
        "date_hints": name_dates,
        "file_times": file_times,
        "fields": fields,
        "warnings": warnings,
        "xmp_count": len(other_fields),
    }
