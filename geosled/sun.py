"""Solar geometry for consistency checks: azimuth, altitude, sunrise/sunset, shadows."""
from __future__ import annotations

import math
from datetime import date as date_cls, datetime, time as time_cls, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from astral import Observer
from astral.sun import azimuth as sun_azimuth, elevation, noon, sunrise, sunset

from .util import clean_text

_TF = None


def _tz_from_coords(lat: float, lon: float) -> str | None:
    global _TF
    try:
        if _TF is None:
            from timezonefinder import TimezoneFinder

            _TF = TimezoneFinder()
        return _TF.timezone_at(lng=lon, lat=lat) or _TF.closest_timezone_at(lng=lon, lat=lat)
    except Exception:
        return None


def _label(deg: float) -> str:
    names = ["север", "северо-восток", "восток", "юго-восток", "юг", "юго-запад",
             "запад", "северо-запад"]
    return names[int(((deg % 360) + 22.5) // 45) % 8]


def _clock(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def calculate(lat: float, lon: float, date_str: str, time_str: str | None = None,
              tz_name: str | None = None) -> dict:
    """Calculate solar data. Raises ValueError with a user-facing message."""
    try:
        lat, lon = float(lat), float(lon)
    except Exception as exc:
        raise ValueError("Широта и долгота должны быть числами.") from exc
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Координаты вне допустимого диапазона.")
    clean_date = (date_str or "").strip()
    try:
        day = date_cls.fromisoformat(clean_date)
    except Exception as exc:
        raise ValueError("Укажите дату в формате ГГГГ-ММ-ДД.") from exc
    if not (1900 <= day.year <= 2100):
        raise ValueError("Дата должна быть в диапазоне 1900–2100.")

    tz_name = (tz_name or "").strip() or _tz_from_coords(lat, lon)
    if not tz_name:
        raise ValueError("Не удалось определить часовой пояс по координатам.")
    try:
        tzinfo = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("Неизвестный часовой пояс.") from exc

    time_clean = (time_str or "").strip()
    if time_clean:
        try:
            t = time_cls.fromisoformat(time_clean)
        except Exception as exc:
            raise ValueError("Укажите время в формате ЧЧ:ММ.") from exc
        local_dt = datetime(day.year, day.month, day.day, t.hour, t.minute, tzinfo=tzinfo)
    else:
        local_dt = None

    observer = Observer(latitude=lat, longitude=lon)
    polar = False
    sunrise_s = sunset_s = noon_s = None
    try:
        sr = sunrise(observer, date=day, tzinfo=tzinfo)
        ss = sunset(observer, date=day, tzinfo=tzinfo)
        noon_dt = noon(observer, date=day, tzinfo=tzinfo)
        sunrise_s, sunset_s, noon_s = _clock(sr), _clock(ss), _clock(noon_dt)
        day_len = int(round((ss - sr).total_seconds() / 60))
    except ValueError:
        polar = True
        day_len = None
        try:
            noon_dt = noon(observer, date=day, tzinfo=tzinfo)
            noon_s = _clock(noon_dt)
        except Exception:
            pass

    curve = []
    for minutes in range(0, 1441, 30):
        dt = datetime(day.year, day.month, day.day, tzinfo=tzinfo) + timedelta(minutes=minutes)
        try:
            el = float(elevation(observer, dt))
        except Exception:
            el = 0.0
        curve.append({"time": f"{minutes // 60:02d}:{minutes % 60:02d}", "elevation": round(el, 1)})
    elevations = [c["elevation"] for c in curve]
    if polar:
        polar_kind = "day" if min(elevations) > -0.833 else "night" if max(elevations) < -0.833 else "twilight"
    else:
        polar_kind = None

    result = {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "date": day.isoformat(),
        "timezone": tz_name,
        "offset": datetime(day.year, day.month, day.day, 12, tzinfo=tzinfo).strftime("%z")[:3] + ":" +
                  datetime(day.year, day.month, day.day, 12, tzinfo=tzinfo).strftime("%z")[3:],
        "sunrise": sunrise_s,
        "sunset": sunset_s,
        "solar_noon": noon_s,
        "day_length_min": day_len,
        "polar": polar,
        "polar_kind": polar_kind,
        "curve": curve,
        "sun": None,
    }
    if local_dt is not None:
        try:
            az = float(sun_azimuth(observer, local_dt)) % 360
            el = float(elevation(observer, local_dt))
        except Exception as exc:
            raise ValueError(f"Не удалось рассчитать положение Солнца: {exc}") from exc
        above = el > 0
        shadow_az = (az + 180) % 360
        ratio = (1.0 / math.tan(math.radians(el))) if el > 0.2 else None
        result["time"] = local_dt.strftime("%H:%M")
        result["sun"] = {
            "azimuth": round(az, 1),
            "azimuth_label": _label(az),
            "elevation": round(el, 1),
            "above_horizon": above,
            "state": "sun above horizon" if above else "sun below horizon",
            "shadow_azimuth": round(shadow_az, 1) if above else None,
            "shadow_azimuth_label": _label(shadow_az) if above else None,
            "shadow_length_ratio": round(ratio, 2) if above and ratio is not None else None,
        }
    return result


def _angle_diff(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def shadow_check(lat: float, lon: float, date_str: str, height: float, shadow: float,
                 time_str: str | None = None, azimuth: float | None = None,
                 tz_name: str | None = None) -> dict:
    """Chronolocation check: does a measured object/shadow pair fit a time?

    height and shadow must be in the same units. azimuth is the compass bearing
    the shadow points to (from north, clockwise), not the Sun's azimuth.
    Returns matching time windows for the date and, when a time is supplied,
    the exact comparison at that time.
    """
    base = calculate(lat, lon, date_str, time_str, tz_name)
    try:
        h = float(height)
        l = float(shadow)
    except (TypeError, ValueError) as exc:
        raise ValueError("Высота объекта и длина тени должны быть числами.") from exc
    if not (h > 0 and l > 0):
        raise ValueError("Высота объекта и длина тени должны быть больше нуля.")
    ratio = l / h
    observed_el = math.degrees(math.atan2(h, l))
    if observed_el < 0.5:
        raise ValueError("Такой угол почти у горизонта не проверить: измерьте тень точнее.")
    if observed_el > 89.0:
        raise ValueError("Проверьте измерения: тень слишком короткая для такой высоты объекта.")
    az_obs = None
    if azimuth is not None and str(azimuth).strip() != "":
        try:
            az_obs = float(azimuth) % 360.0
        except (TypeError, ValueError) as exc:
            raise ValueError("Азимут тени должен быть числом от 0 до 360.") from exc
    day = date_cls.fromisoformat(base["date"])
    tzinfo = ZoneInfo(base["timezone"])
    observer = Observer(latitude=float(lat), longitude=float(lon))
    tolerance = 2.0
    marks: list[dict] = []
    for minute in range(1440):
        dt = datetime(day.year, day.month, day.day, tzinfo=tzinfo) + timedelta(minutes=minute)
        try:
            el = float(elevation(observer, dt))
            az = float(sun_azimuth(observer, dt)) % 360.0
        except Exception:
            continue
        if el <= 0.2:
            continue
        if abs(el - observed_el) <= tolerance:
            shadow_az = (az + 180.0) % 360.0
            marks.append({"minute": minute, "el": el, "shadow_az": shadow_az,
                          "az_diff": _angle_diff(shadow_az, az_obs) if az_obs is not None else None})
    windows: list[dict] = []
    current: list[dict] = []
    for mark in marks:
        if current and mark["minute"] - current[-1]["minute"] > 2:
            windows.append(current)
            current = []
        current.append(mark)
    if current:
        windows.append(current)
    out_windows = []
    for win in windows[:12]:
        mid = win[len(win) // 2]
        start_m = win[0]["minute"]
        end_m = min(1439, win[-1]["minute"] + 1)
        def clock(minute: int) -> str:
            return f"{minute // 60:02d}:{minute % 60:02d}"
        item = {
            "start": clock(start_m), "end": clock(end_m),
            "midpoint": clock(mid["minute"]),
            "sun_elevation_deg": round(mid["el"], 1),
            "shadow_azimuth_deg": round(mid["shadow_az"], 1),
            "shadow_azimuth_label": _label(mid["shadow_az"]),
            "azimuth_match": None,
            "azimuth_diff_deg": None,
        }
        if az_obs is not None:
            diff = _angle_diff(mid["shadow_az"], az_obs)
            item["azimuth_diff_deg"] = round(diff, 1)
            item["azimuth_match"] = diff <= 25.0
        out_windows.append(item)
    # When the observer gave a shadow bearing but no time, good bearing windows
    # are the useful chronolocation answer. Keep the others only as context.
    if az_obs is not None and out_windows:
        matching = [w for w in out_windows if w["azimuth_match"]]
        if matching:
            out_windows.sort(key=lambda w: (0 if w["azimuth_match"] else 1, w["start"]))
        else:
            out_windows.sort(key=lambda w: (w["azimuth_diff_deg"] if w["azimuth_diff_deg"] is not None else 999))

    time_check = None
    verdict = ""
    level = "info"
    if base.get("sun"):
        s = base["sun"]
        cal_el = float(s["elevation"])
        deltas = round(abs(cal_el - observed_el), 1)
        predicted_ratio = s.get("shadow_length_ratio")
        tc = {
            "time": base["time"],
            "sun_elevation_deg": round(cal_el, 1),
            "sun_azimuth_deg": s.get("azimuth"),
            "sun_azimuth_label": s.get("azimuth_label"),
            "predicted_shadow_ratio": predicted_ratio,
            "shadow_azimuth_deg": s.get("shadow_azimuth"),
            "shadow_azimuth_label": s.get("shadow_azimuth_label"),
            "elevation_diff_deg": deltas,
            "observed_azimuth_deg": round(az_obs, 1) if az_obs is not None else None,
            "azimuth_diff_deg": round(_angle_diff(s["shadow_azimuth"], az_obs), 1)
            if az_obs is not None and s.get("shadow_azimuth") is not None else None,
            "above_horizon": bool(s.get("above_horizon")),
        }
        if not tc["above_horizon"]:
            level = "bad"
            verdict = ("В указанное время Солнце под горизонтом — тень такой длины на открытой "
                       "местности невозможна. Проверьте дату, время и часовой пояс.")
        elif deltas <= 2.0:
            level = "good"
            verdict = (f"Свет и тень совпадают: расчётная высота Солнца {cal_el:.1f}°, "
                       f"измеренная по тени {observed_el:.1f}° (расхождение {deltas:.1f}°).")
        elif deltas <= 5.0:
            level = "warn"
            verdict = (f"Близко к совпадению: расчётная высота Солнца {cal_el:.1f}°, "
                       f"измеренная {observed_el:.1f}° (расхождение {deltas:.1f}°). "
                       "Учтите наклон земли, неточность высоты и время на часах.")
        else:
            level = "bad"
            verdict = (f"Не совпадает: расчётная высота Солнца {cal_el:.1f}°, "
                       f"измеренная по тени {observed_el:.1f}° (расхождение {deltas:.1f}°). "
                       "Этот свет не мог дать такую тень в указанное время.")
        if az_obs is not None and tc["azimuth_diff_deg"] is not None:
            adiff = tc["azimuth_diff_deg"]
            if adiff > 30.0 and level in ("good", "warn"):
                level = "warn" if adiff <= 50.0 else "bad"
                verdict += (f" Азимут тени расходится с расчётным на {adiff:.0f}° — "
                            "проверьте часовой пояс и направление тени на снимке.")
            elif adiff <= 15.0:
                verdict += f" Азимут тени совпадает (расхождение {adiff:.1f}°)."
        time_check = tc
    if not base.get("sun"):
        if out_windows:
            matching = [w for w in out_windows if w.get("azimuth_match")]
            if az_obs is not None and matching:
                level = "info"
                verdict = f"С такой тенью и азимутом подходят интервалы: {matching[0]['start']}–{matching[0]['end']}."
            elif az_obs is not None and not matching:
                level = "warn"
                verdict = ("Высота тени в этот день достигается, но указанный азимут тени "
                           "не совпадает ни с одним интервалом. Проверьте дату/широту или азимут.")
            else:
                level = "info"
                verdict = f"Такая тень возможна в интервале {out_windows[0]['start']}–{out_windows[0]['end']}."
        else:
            level = "bad"
            verdict = ("В этот день на этой широте Солнце не поднимается на нужную высоту — "
                       "тень такой длины не получится. Проверьте H/L, дату или широту.")
    notes = [
        "H — высота объекта (от земли до верха), L — длина его тени по земле; единицы могут быть любыми, важно отношение L/H.",
        "Измеренная высота Солнца = arctan(H / L). Расчёт считается для центра даты/времени по часовому поясу места.",
        "Допуск сравнения ±2° на погрешность измерений; наклонный рельеф, край тени и округление часов могут увеличить ошибку.",
        "Совпадение тени — независимая проверка версии о месте/времени, но не доказательство: проверяйте и другие признаки.",
    ]
    return {
        "lat": round(float(lat), 6), "lon": round(float(lon), 6),
        "date": base["date"], "time": base.get("time"), "timezone": base["timezone"], "offset": base["offset"],
        "sunrise": base.get("sunrise"), "sunset": base.get("sunset"),
        "input": {
            "height": h, "shadow": l, "shadow_ratio": round(ratio, 3),
            "observed_elevation_deg": round(observed_el, 1),
            "observed_shadow_azimuth_deg": round(az_obs, 1) if az_obs is not None else None,
            "tolerance_deg": tolerance,
        },
        "time_check": time_check,
        "windows": out_windows,
        "verdict": verdict, "verdict_level": level, "notes": notes,
    }
