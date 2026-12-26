"""Address resolution across EXIF GPS, OCR text, Yandex tags and web results.

The resolver builds structured candidates (country / region / city / street /
house) from independent clues. Without GPS every candidate is explicitly a
hypothesis, never a confirmed address.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path

from . import config
from .util import clean_text, domain_of, now_iso

log = logging.getLogger("geosled.location")
_POI_CACHE: dict[str, dict] = {}

STREET_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z])(?:ул(?:ица)?\.?|просп(?:ект)?\.?|пр-т|пр-кт|ш(?:оссе)?\.?|"
    r"пер(?:еулок)?\.?|бул(?:ьвар)?\.?|наб(?:ережная)?\.?|пл(?:ощадь)?\.?|проезд|аллея|"
    r"тракт|мкр(?:орайон)?\.?)\s+[А-ЯЁA-Z0-9][^,;|\n()]{1,70}",
    re.IGNORECASE,
)
HOUSE_RE = re.compile(
    r"\s*,\s*(?:д\.?\s*)?(\d+[А-Яа-яA-Za-z]?(?:[/\-]\d+[А-Яа-яA-Za-z]?)?"
    r"(?:\s*(?:к|корп\.?|стр\.?|с)\s*\d+[А-Яа-яA-Za-z]?)?)",
    re.IGNORECASE,
)
GEO_WORD_RE = re.compile(
    r"(?:улиц|улица|проспект|просп\.|переул|шоссе|бульвар|набережн|площад|проезд|аллея|"
    r"район|област|край|республик|город|пос[её]л|деревн|село|округ|станиц|хутор)", re.IGNORECASE)
COUNTRY_RE = re.compile(r"(?:россия|russia|италия|italy|германия|germany|франция|france|"
                        r"испания|spain|турция|turkey|казахстан|kazakhstan|беларусь|belarus|"
                        r"украина|ukraine|грузия|georgia|армения|armenia|китай|china|япония|japan)", re.IGNORECASE)


def _empty_address() -> dict:
    return {"country": "", "region": "", "district": "", "city": "", "street": "", "house": "", "postcode": ""}


_FORM_CUE_RE = re.compile(
    r"(?:фамили|имя|отчеств|рождени|работ|учеб|телефон|подпис|объяснени|протокол|заявлени|"
    r"анкет|гражданств|документ|паспорт|снилс|инн|место\s+жительств|образован|должност|"
    r"постановлени|сотрудник|полици|увд|омвд|мвд|росси[ия])",
    re.IGNORECASE,
)


def _is_form_or_generic_cue(text: str) -> bool:
    """Filter out form-field labels / legal boilerplate before a venue lookup."""
    t = clean_text(text or "", 120).strip()
    if not t:
        return True
    if _FORM_CUE_RE.search(t):
        return True
    # "г. Примерск ЛО", "п. Примерный", "ул. ..." are location text, not a venue.
    if re.match(r"^\s*(?:г\.|гор\.|города|пос\.|пос[её]лок|с\.|село|д\.|деревня|ст\.|р-н|район)\s+",
                t, re.IGNORECASE):
        return True
    return False


def _address_is_empty(addr: dict) -> bool:
    return not any(addr.get(k) for k in ("city", "street", "house", "region", "country"))


def _normalize_city(city: str) -> str:
    city = clean_text(city)
    city = re.sub(r"^(?:городской|муниципальный)\s+округ\s+", "", city, flags=re.IGNORECASE).strip()
    city = re.sub(r"^город\s+", "", city, flags=re.IGNORECASE).strip()
    return city


def _normalize_street_text(street: str) -> str:
    s = clean_text(street, 200)
    s = re.sub(r"(?<!\w)ул\.?(?=\s|$)", "улица", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<!\w)просп\.?(?=\s|$)|\bпр-т\.?", "проспект", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<!\w)бул\.?(?=\s|$)", "бульвар", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<!\w)наб\.?(?=\s|$)", "набережная", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<!\w)пер\.?(?=\s|$)", "переулок", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<!\w)пл\.?(?=\s|$)", "площадь", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<!\w)ш\.?(?=\s|$)", "шоссе", s, flags=re.IGNORECASE)
    return s.strip()


def _parse_yandex_address(text: str) -> dict:
    """Extract structured pieces from a free-form Yandex Maps address line."""
    out = _empty_address()
    parts = [clean_text(p, 160) for p in re.split(r",\s*", text or "") if clean_text(p, 160)]
    house_i = None
    for i, part in enumerate(parts):
        if re.fullmatch(r"(?:д\.?\s*)?\d+[А-Яа-яA-Za-z]?(?:[/\-]\d+[А-Яа-яA-Za-z]?)?"
                        r"(?:\s*(?:к|корп\.?|стр\.?|с)\s*\d+[А-Яа-яA-Za-z]?)?", part.strip(), re.IGNORECASE):
            out["house"] = re.sub(r"^д\.?\s*", "", part.strip(), flags=re.IGNORECASE)
            house_i = i
            break
    rest = parts
    if house_i is not None and house_i > 0:
        out["street"] = _normalize_street_text(parts[house_i - 1])
        rest = parts[:house_i - 1] + parts[house_i + 1:]
    localities = []
    for part in rest:
        low = part.lower()
        if re.search(r"(?:область|край|республика|автономный округ|округ)$", low):
            out["region"] = part
        elif low in ("россия", "russia"):
            out["country"] = part
        elif part != out.get("street"):
            localities.append(part)
    if localities:
        locality = localities[0]
        out["city"] = _normalize_city(re.sub(
            r"^(?:посёлок|поселок|деревня|село|станица|город|г\.)\s+", "", locality, flags=re.IGNORECASE))
        if out["city"].lower() in ("москва", "санкт-петербург", "севастополь") and not out["region"]:
            out["region"] = out["city"]
    return out


def _fields_from_osm(address: dict) -> dict:
    address = address or {}
    out = _empty_address()
    out["country"] = clean_text(address.get("country") or "", 120)
    region = clean_text(address.get("state") or address.get("region") or address.get("province") or
                        address.get("county") or "", 180)
    out["region"] = region
    city = clean_text(address.get("city") or address.get("town") or address.get("village") or
                      address.get("municipality") or address.get("hamlet") or "", 160)
    if not city and region in ("Санкт-Петербург", "Москва", "Севастополь"):
        city = region
    out["city"] = _normalize_city(city)
    out["district"] = clean_text(address.get("city_district") or address.get("district") or
                                 address.get("borough") or address.get("suburb") or
                                 address.get("quarter") or address.get("neighbourhood") or "", 160)
    out["street"] = clean_text(address.get("road") or address.get("pedestrian") or
                               address.get("street") or address.get("place") or "", 200)
    out["house"] = clean_text(address.get("house_number") or address.get("building") or "", 80)
    out["postcode"] = clean_text(address.get("postcode") or "", 30)
    return out


def _plain_display(address: dict, fallback: str = "") -> str:
    parts = []
    for key in ("country", "region", "district", "city", "street", "house"):
        val = address.get(key)
        if val and val not in parts:
            parts.append(val)
    return ", ".join(parts) or fallback


def _overlap_ratio(fragment: str, display_name: str) -> float:
    """How many distinctive address words/numbers appear in the geocoder hit."""
    def norm(s: str) -> str:
        s = s.lower().replace("ё", "е")
        return re.sub(r"[^a-zа-я0-9]+", " ", s)
    disp = norm(display_name)
    tokens = [t for t in norm(fragment).split() if len(t) >= 3 and not t.isdigit()]
    nums = re.findall(r"\d+[a-zа-я]?", fragment.lower())
    if not tokens:
        return 0.0
    found = sum(1 for t in tokens if t in disp)
    score = found / len(tokens)
    if nums:
        digit_key = nums[0].replace("ё", "е")
        if digit_key in re.sub(r"[^a-zа-я0-9]", "", disp) or digit_key.rstrip("a-zа-я") in disp:
            score += 0.25
        else:
            score -= 0.25
    return score


class LocationResolver:
    def __init__(self, geo):
        self.geo = geo
        self._cities: list[dict] = []
        self._city_by_label: dict[str, dict] = {}
        self._forms: dict[str, list[str]] = {}
        self._loaded = False
        self._load_lock = threading.Lock()

    # ------------------------------------------------------------------ data
    def _load(self) -> None:
        if self._loaded:
            return
        with self._load_lock:
            if self._loaded:
                return
            self._cities = []
            self._city_by_label = {}
            self._forms = {}
            path = config.GAZETTEER_DIR / "russia-cities.json"
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                log.warning("city gazetteer unavailable: %s", exc)
                data = []
            for city in data:
                label = str(city.get("label") or city.get("name") or "")
                if not label:
                    continue
                self._cities.append(city)
                self._city_by_label[label] = city
                forms = set()
                for value in (city.get("name"), city.get("name_alt")):
                    if value:
                        forms.add(str(value))
                for value in (city.get("namecase") or {}).values():
                    if value:
                        forms.add(str(value))
                for form in forms:
                    for variant in (form, form.replace("ё", "е"), form.replace("е", "ё")):
                        self._forms.setdefault(variant.lower(), [])
                        if label not in self._forms[variant.lower()]:
                            self._forms[variant.lower()].append(label)
            self._loaded = True

    # --------------------------------------------------------------- matching
    def find_cities(self, text: str, capitalized_only: bool = False, min_population: int = 0) -> list[dict]:
        self._load()
        if not text:
            return []
        tokens = list(re.finditer(r"[А-Яа-яЁё][А-Яа-яЁё\-]{1,}", text))
        found = []
        for i in range(len(tokens)):
            for n in (1, 2, 3):
                if i + n > len(tokens):
                    break
                if n > 1 and any(not re.fullmatch(r"\s+", text[tokens[k].end():tokens[k + 1].start()])
                                 for k in range(i, i + n - 1)):
                    continue
                phrase = " ".join(text[tokens[k].start():tokens[k].end()] for k in range(i, i + n))
                labels = self._forms.get(phrase.lower())
                if labels:
                    phrase_end = tokens[i + n - 1].end()
                    # "КЛИН.ДИАГНОСТИКА" is a medical term, not the town Клин.
                    # A dot immediately followed by a letter without a space is
                    # almost always an abbreviation/concatenation, not a city.
                    if (capitalized_only and phrase_end + 1 < len(text)
                            and text[phrase_end] == "." and text[phrase_end + 1].isalpha()):
                        continue
                    for label in labels:
                        city = self._city_by_label.get(label) or {}
                        if capitalized_only and not phrase[:1].isupper():
                            continue
                        if min_population and int(city.get("population") or 0) < min_population:
                            continue
                        found.append({"label": label, "start": tokens[i].start(), "end": tokens[i + n - 1].end(),
                                      "form": phrase})
                    break
        # Prefer longest non-overlapping matches.
        found.sort(key=lambda m: (m["start"], -(m["end"] - m["start"])))
        picked = []
        for m in found:
            if picked and m["start"] < picked[-1]["end"]:
                continue
            picked.append(m)
        return picked

    def extract_street_fragments(self, text: str) -> list[dict]:
        out = []
        for m in STREET_RE.finditer(text or ""):
            fragment = clean_text(m.group(0).strip(" .,:;-–—"))
            end = m.end()
            hm = HOUSE_RE.match(text, end)
            if hm:
                fragment += ", " + hm.group(1).strip()
                end = hm.end()
            out.append({"fragment": fragment, "start": m.start(), "end": end})
        # De-duplicate identical fragments in one text.
        seen = set()
        unique = []
        for f in out:
            if f["fragment"].lower() not in seen:
                seen.add(f["fragment"].lower())
                unique.append(f)
        return unique

    # --------------------------------------------------------------- candidates
    @staticmethod
    def _confidence(score: float, gps: bool = False) -> str:
        if gps:
            return "high"
        if score >= 78:
            return "medium"
        if score >= 48:
            return "medium"
        return "low"

    def _city_candidate(self, city: dict, score: float, evidence: list[str],
                        sources: list[str]) -> dict:
        region = city.get("region") or {}
        region_name = clean_text(region.get("fullname") or region.get("name") or "", 200)
        addr = _empty_address()
        addr["country"] = "Россия"
        addr["region"] = region_name
        addr["city"] = clean_text(city.get("name") or "", 160)
        coords = city.get("coords") or {}
        lat = float(coords.get("lat") or 0.0)
        lon = float(coords.get("lon") or 0.0)
        return {
            "id": f"city:{city.get('label') or city.get('name')}", "lat": lat, "lon": lon,
            "address": addr, "display_name": _plain_display(addr), "precision": "city",
            "source": "Реестр городов России", "score": int(round(score)),
            "confidence": self._confidence(score), "evidence": evidence[:5], "sources": sources[:5],
        }

    def _osm_candidate(self, result: dict, score: float, evidence: list[str],
                       sources: list[str], fallback_precision: str = "city") -> dict:
        addr = _fields_from_osm(result.get("address") or {})
        precision = fallback_precision
        if addr["house"]:
            precision = "house"
        elif addr["street"]:
            precision = "street"
        elif addr["city"]:
            precision = "city"
        elif addr["region"]:
            precision = "region"
        elif addr["country"]:
            precision = "country"
        return {
            "id": f"osm:{result.get('id') or (result.get('lat'), result.get('lon'))}",
            "lat": float(result.get("lat") or 0.0), "lon": float(result.get("lon") or 0.0),
            "address": addr, "display_name": clean_text(result.get("display_name") or _plain_display(addr), 420),
            "precision": precision, "source": "OpenStreetMap Nominatim", "score": int(round(score)),
            "confidence": self._confidence(score), "evidence": evidence[:5], "sources": sources[:5],
        }

    def _gps_candidate(self, state: dict) -> dict | None:
        gps = (state.get("metadata") or {}).get("gps")
        address_block = (state.get("geo") or {}).get("address")
        if not gps or not address_block:
            return None
        addr = _fields_from_osm(address_block.get("address") or {})
        return {
            "id": "gps", "lat": gps["lat"], "lon": gps["lon"], "address": addr,
            "display_name": clean_text(address_block.get("display_name") or _plain_display(addr), 420),
            "precision": "gps", "source": "EXIF GPS + OpenStreetMap", "score": 100,
            "confidence": "high", "is_gps": True,
            "evidence": ["Координаты взяты из EXIF GPS файла.", "Адрес получен обратным геокодированием OpenStreetMap."],
            "sources": ["EXIF GPS", "OpenStreetMap Nominatim"],
        }

    # --------------------------------------------------------------- sources
    @staticmethod
    def _web_sources(state: dict) -> list[dict]:
        """Flatten search engines into weighted text sources."""
        out = []
        engines = ((state.get("search") or {}).get("engines") or {})
        if not engines and state.get("reverse"):
            # compatibility with pre-v2 jobs
            engines = {"yandex": state.get("reverse") or {}}
        seen_urls = set()
        for engine in ("yandex", "bing", "google"):
            data = engines.get(engine) or {}
            if not data:
                continue
            name = {"yandex": "Яндекс", "bing": "Bing", "google": "Google"}[engine]
            for i, res in enumerate(data.get("results") or []):
                url = res.get("url") or res.get("canonical_url") or ""
                key = re.sub(r"[?#].*$", "", url).rstrip("/").lower()
                if key in seen_urls:
                    continue
                seen_urls.add(key)
                domain = res.get("domain") or domain_of(url)
                title = clean_text(res.get("title") or "", 420)
                desc = clean_text(res.get("description") or "", 700)
                if title:
                    out.append({"key": f"web:{engine}:{i}:title", "text": title, "weight": 1.0,
                                "label": f"Заголовок страницы {domain or name}", "source": domain or name})
                if desc:
                    out.append({"key": f"web:{engine}:{i}:desc", "text": desc, "weight": 0.55,
                                "label": f"Описание страницы {domain or name}", "source": domain or name})
            for i, tag in enumerate(data.get("tags") or []):
                text = clean_text(tag, 240)
                if text:
                    out.append({"key": f"tag:{engine}:{i}", "text": text, "weight": 0.45,
                                "label": f"Подпись {name}: «{text}»", "source": f"{name} · теги",
                                "is_tag": True, "engine": engine})
        return out

    # --------------------------------------------------------------- resolve
    def resolve(self, state: dict, use_poi: bool = True) -> dict:
        self._load()
        sources = self._web_sources(state)
        ocr_lines = (state.get("ocr") or {}).get("lines") or []
        ocr_sources = []
        for i, line in enumerate(ocr_lines):
            if line.get("conf", 0) < 55:
                continue
            text = clean_text(line.get("text") or "", 500)
            if text:
                ocr_sources.append({"key": f"ocr:{i}", "text": text, "weight": 0.45,
                                    "label": f"Текст на фото: «{text}»", "source": "OCR", "is_ocr": True})
        all_sources = sources + ocr_sources

        # City mentions, deduplicated per source.
        city_hits: dict[str, dict] = {}
        city_matches_by_source: dict[str, list[dict]] = {}
        for src in all_sources:
            is_loose = bool(src.get("is_tag") or src.get("is_ocr"))
            matches = self.find_cities(src["text"], capitalized_only=not is_loose,
                                       min_population=30000 if is_loose else 0)
            city_matches_by_source[src["key"]] = matches
            labels_in_source = []
            for m in matches:
                if m["label"] in labels_in_source:
                    continue
                labels_in_source.append(m["label"])
                city = self._city_by_label.get(m["label"])
                if not city:
                    continue
                # OCR-only common words need a real town/city, not a tiny place
                if src.get("is_ocr") and int(city.get("population") or 0) < 30000:
                    continue
                hit = city_hits.setdefault(m["label"], {"weight": 0.0, "evidence": [], "sources": [], "keys": set()})
                if src["key"] not in hit["keys"]:
                    hit["keys"].add(src["key"])
                    hit["weight"] += src.get("weight", 0.5)
                    if src["label"] not in hit["evidence"]:
                        hit["evidence"].append(src["label"])
                    if src["source"] not in hit["sources"]:
                        hit["sources"].append(src["source"])

        candidates: dict[str, dict] = {}
        for label, hit in city_hits.items():
            city = self._city_by_label.get(label)
            if not city:
                continue
            score = 20 + min(40, hit["weight"] * 13.0)
            if any(e.startswith("Заголовок страницы") for e in hit["evidence"]):
                score += 6
            candidates[f"city:{label}"] = self._city_candidate(city, score, hit["evidence"], hit["sources"])

        # OCR lines are one image: a city on one line can be the context for a
        # street on another (e.g. «Санкт-Петербург» + «ул. Ленина, 12»).
        ocr_context_cities: list[dict] = []
        for source in ocr_sources:
            for match in city_matches_by_source.get(source["key"], []):
                city = self._city_by_label.get(match["label"])
                if city and city["label"] not in [c.get("label") for c in ocr_context_cities]:
                    ocr_context_cities.append(city)

        # Geocode street fragments with city context present in the same text.
        address_queries: dict[str, dict] = {}
        for src in all_sources:
            if src["weight"] < 0.5 and not src.get("is_ocr"):
                continue
            fragments = self.extract_street_fragments(src["text"])
            if not fragments:
                continue
            matches = city_matches_by_source.get(src["key"], [])
            # only real city-level records, not tiny OCR false positives
            cities = [self._city_by_label[m["label"]] for m in matches if m["label"] in self._city_by_label]
            if not cities and src.get("is_ocr"):
                cities = ocr_context_cities
            if not cities:
                continue
            for frag in fragments[:3]:
                for city in cities[:2]:
                    query = f"{frag['fragment']}, {city['name']}"
                    qkey = query.lower().replace("ё", "е")
                    if qkey not in address_queries:
                        address_queries[qkey] = {"query": query, "fragment": frag["fragment"],
                                                 "city": city, "evidence": [], "sources": [], "score": 0.0,
                                                 "keys": set()}
                    aq = address_queries[qkey]
                    if src["key"] not in aq["keys"]:
                        aq["keys"].add(src["key"])
                        aq["evidence"].append(src["label"])
                        aq["sources"].append(src["source"])
                        aq["score"] += src["weight"] * 18.0
                        if src["source"] == "OCR":
                            aq["score"] += 4.0

        # Geocode geographic Yandex/Bing tags (e.g. «санкт петербург проспект ветеранов»).
        tag_queries: dict[str, dict] = {}
        for src in sources:
            if not src.get("is_tag"):
                continue
            text = src["text"]
            if not (self.find_cities(text, min_population=30000) or STREET_RE.search(text) or COUNTRY_RE.search(text)):
                continue
            qkey = text.lower().replace("ё", "е")
            if qkey not in tag_queries:
                tag_queries[qkey] = {"query": text, "evidence": [src["label"]], "sources": [src["source"]],
                                     "score": 47.0, "keys": {src["key"]}}
            else:
                if src["key"] not in tag_queries[qkey]["keys"]:
                    tag_queries[qkey]["keys"].add(src["key"])
                    tag_queries[qkey]["score"] += 7.0
                    if src["label"] not in tag_queries[qkey]["evidence"]:
                        tag_queries[qkey]["evidence"].append(src["label"])

        # Execute network searches (GeoService throttles Nominatim to 1 req/sec).
        def add_osm_result(result: dict, base_score: float, evidence: list[str], sources_: list[str],
                           fragment: str | None, city_hint: dict | None, fallback_precision: str = "city") -> None:
            addr = _fields_from_osm(result.get("address") or {})
            if fragment and _overlap_ratio(fragment, result.get("display_name") or "") < 0.30:
                return
            if fragment and not (addr.get("street") or addr.get("house") or addr.get("city")):
                return
            score = base_score
            if fragment and addr.get("house"):
                score += 14.0
            elif fragment and addr.get("street"):
                score += 9.0
            if city_hint:
                # Corroboration bonus if the geocoded city matches the city context.
                cname = _normalize_city(city_hint.get("name") or "")
                if cname and cname.lower() in (result.get("display_name") or "").lower():
                    score += 5.0
            cid = f"osm:{result.get('id') or (result.get('lat'), result.get('lon'))}"
            cand = self._osm_candidate(result, min(91.0, score), evidence, sources_, fallback_precision)
            if cid in candidates:
                prev = candidates[cid]
                prev["score"] = min(91, max(prev["score"], cand["score"]) + 2)
                prev["confidence"] = self._confidence(prev["score"])
                for e in evidence:
                    if e not in prev["evidence"] and len(prev["evidence"]) < 5:
                        prev["evidence"].append(e)
            else:
                candidates[cid] = cand

        for aq in address_queries.values():
            try:
                results = self.geo.search(aq["query"], 3)
            except Exception:
                continue
            for result in results[:2]:
                add_osm_result(result, min(72.0, 38.0 + aq["score"]), aq["evidence"], aq["sources"],
                               aq["fragment"], aq["city"], "street")

        for tq in tag_queries.values():
            try:
                results = self.geo.search(tq["query"], 3)
            except Exception:
                continue
            for result in results[:1]:
                add_osm_result(result, min(70.0, tq["score"]), tq["evidence"], tq["sources"],
                               None, None, "city")

        # If OCR saw a business/sign name and we still have no precise address,
        # try Yandex Maps for an organisation with that name. This is the
        # "Забыли штопор" / "Кафе Север" route: a sign name can resolve to a POI
        # with a street and house number even when the photo has no GPS.
        has_precise = any(c.get("precision") == "house" for c in candidates.values())
        has_gps = bool((state.get("metadata") or {}).get("gps"))
        if use_poi and not has_precise and not has_gps and ocr_lines:
            poi_candidates = []
            for line in ocr_lines:
                if line.get("conf", 0) < 78:
                    continue
                text = clean_text(line.get("text") or "", 90).strip(" .,:;")
                if not (3 <= len(text) <= 70) or re.search(r"\d", text):
                    continue
                words = text.split()
                if not (2 <= len(words) <= 4):
                    continue
                if STREET_RE.search(text) or GEO_WORD_RE.search(text):
                    continue
                if _is_form_or_generic_cue(text):
                    continue
                if text.lower() in {"добро пожаловать", "ваш вкус наш выбор", "открыто"}:
                    continue
                if len(re.findall(r"[А-Яа-яЁёA-Za-z]", text)) < 4:
                    continue
                poi_candidates.append((line.get("conf", 0) + len(text) * 0.2, text))
            poi_candidates.sort(reverse=True)
            if poi_candidates:
                sign_text = poi_candidates[0][1]
                try:
                    if sign_text.lower() in _POI_CACHE:
                        poi = _POI_CACHE[sign_text.lower()]
                    else:
                        from .webintel import run_yandex_maps_query
                        poi = run_yandex_maps_query(sign_text)
                        _POI_CACHE[sign_text.lower()] = poi
                except Exception:
                    poi = None
                if poi and poi.get("status") == "done" and (poi.get("address_text") or poi.get("title")):
                    parsed = _parse_yandex_address(poi.get("address_text") or "")
                    if not parsed.get("street"):
                        title_tail = re.sub(r"^[^,]+,\s*(?:[^,]+,\s*)?", "", poi.get("title") or "")
                        parsed = _parse_yandex_address(poi.get("address_text") or title_tail)
                    # The ll= parameter on a Yandex Maps page is the viewport
                    # centre, not the organisation coordinates. Geocode the
                    # address text via Nominatim for a reliable point.
                    queries = []
                    if parsed.get("street"):
                        q1 = ", ".join(x for x in (parsed.get("street"), parsed.get("house"), parsed.get("city"),
                                                   parsed.get("region"), "Россия") if x)
                        queries.append(q1)
                    if poi.get("address_text"):
                        queries.append(clean_text(poi["address_text"], 200))
                    chosen = None
                    addr = _empty_address()
                    for query in queries:
                        try:
                            results = self.geo.search(query, 3)
                        except Exception:
                            results = []
                        for res in results:
                            cand_addr = _fields_from_osm(res.get("address") or {})
                            probe = f"{parsed.get('street') or ''} {parsed.get('house') or ''}".strip()
                            if probe and _overlap_ratio(probe, res.get("display_name") or "") < 0.30:
                                continue
                            if not probe and not cand_addr.get("street"):
                                continue
                            chosen = res
                            addr = cand_addr
                            break
                        if chosen:
                            break
                    if chosen:
                        for key in ("country", "region", "city", "street", "house", "postcode"):
                            if not addr.get(key) and parsed.get(key):
                                addr[key] = parsed[key]
                        if parsed.get("city"):
                            # Prefer the human locality from Yandex (e.g. «Дунай»)
                            # over Nominatim's administrative municipality.
                            addr["city"] = parsed["city"]
                        precision = "house" if addr.get("house") else "street" if addr.get("street") else "city"
                        title = clean_text(poi.get("title") or poi.get("name") or sign_text, 300)
                        display = (clean_text(parsed.get("street") and (poi.get("name") or sign_text) or poi.get("name") or sign_text, 140)
                                   + ", " + _plain_display(addr)).strip(", ")
                        cid = f"poi:yandex:{clean_text(poi.get('name') or sign_text, 80).lower()}:{addr.get('city','')}"
                        candidates[cid] = {
                            "id": cid, "lat": float(chosen["lat"]), "lon": float(chosen["lon"]), "address": addr,
                            "display_name": display, "precision": precision,
                            "source": "Яндекс.Карты · название с вывески", "score": 62,
                            "confidence": self._confidence(62),
                            "evidence": [f"С вывески распознано: «{sign_text}»",
                                         f"Организация в Яндекс.Картах: {title}"],
                            "sources": ["OCR", "Яндекс.Карты"], "poi_name": clean_text(poi.get("name") or "", 140),
                        }

        gps_candidate = self._gps_candidate(state)
        if gps_candidate:
            candidates[gps_candidate["id"]] = gps_candidate

        # Remove city-level duplicates when a more precise candidate in the same
        # city already exists; transfer its evidence to the precise candidate.
        def city_key(cand: dict) -> str:
            return (cand.get("address") or {}).get("city", "").strip().lower()

        precise_cities = {city_key(c) for c in candidates.values()
                          if c.get("precision") in ("house", "street") and city_key(c)}
        for cid in list(candidates.keys()):
            cand = candidates[cid]
            if cand.get("precision") == "city" and city_key(cand) in precise_cities:
                del candidates[cid]

        # Merge candidates that geocoded to the same building/street.
        deduped: dict[str, dict] = {}
        for cand in candidates.values():
            addr = cand.get("address") or {}
            if cand.get("precision") in ("house", "street"):
                key = "addr:" + "|".join(str(addr.get(k) or "").lower() for k in
                                          ("city", "street", "house", "region"))
            elif cand.get("precision") == "city":
                key = "city:" + "|".join(str(addr.get(k) or "").lower() for k in ("city", "region"))
            else:
                key = cand["id"]
            if key not in deduped or cand.get("score", 0) > deduped[key].get("score", 0):
                if key in deduped:
                    old = deduped[key]
                    for e in old.get("evidence", []):
                        if e not in cand["evidence"] and len(cand["evidence"]) < 5:
                            cand["evidence"].append(e)
                deduped[key] = cand
            else:
                for e in cand.get("evidence", []):
                    if e not in deduped[key]["evidence"] and len(deduped[key]["evidence"]) < 5:
                        deduped[key]["evidence"].append(e)
        candidates = deduped

        ordered = sorted(candidates.values(), key=lambda c: (
            1 if c.get("is_gps") else 0, c.get("score", 0), c.get("precision") == "house"), reverse=True)
        # Prefer a candidate with a complete city/region for equal-ish scores by
        # sorting once more only among non-GPS candidates; GPS always stays first.
        gps = next((c for c in ordered if c.get("is_gps")), None)
        rest = [c for c in ordered if not c.get("is_gps")]
        rest.sort(key=lambda c: (c.get("score", 0), bool(c["address"].get("city")),
                                 c.get("precision") == "house"), reverse=True)
        ordered = ([gps] if gps else []) + rest
        ordered = ordered[:8]

        primary = ordered[0] if ordered else None
        return {
            "status": "done" if ordered else "empty", "error": None,
            "primary": primary, "candidates": ordered, "updated_at": now_iso(),
            "model": "structured-v1",
        }
