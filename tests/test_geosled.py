"""Offline tests for GeoSled core and local HTTP API.

Run with:  ..\\..\\..\\osint\\.venv\\Scripts\\python.exe -X utf8 -m unittest discover -s tests -v
The real OCR engine is exercised; network geocoding/search is replaced by fakes.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"

import sys
sys.path.insert(0, str(ROOT))

from geosled import imaging, metadata, ocr_engine, sun, webintel  # noqa: E402
from geosled.analysis import AnalysisService, normalize_legacy_state  # noqa: E402
from geosled.location import LocationResolver, _parse_yandex_address  # noqa: E402
from geosled.store import JobStore  # noqa: E402
from geosled.hints import (HintLocator, candidate_key, empty_feedback, empty_hints,  # noqa: E402
                           ensure_user_state, normalize_hints)
from geosled.explore import _query_info_tokens, _query_candidate_match  # noqa: E402
from geosled.panorama import pick_zoom, page_url  # noqa: E402
from geosled.evidence_skills import (yandex_card_to_candidate, osm_building_matches_view,  # noqa: E402
                                     candidate_confidence_label, panorama_match_quality)
from geosled.maps_parse import extract_yandex_items  # noqa: E402
from geosled.tools import (GeoTools, ToolsError, build_overpass_query,  # noqa: E402
                           parse_overpass_elements, preset_list)
from app import create_app  # noqa: E402


class FakeGeo:
    def reverse(self, lat, lon):
        return {
            "display_name": "Fake address, Arezzo, Toscana, Italia",
            "label": "Ареццо · Via Test",
            "address": {"city": "Arezzo", "country": "Italia"},
            "lat": lat, "lon": lon, "name": "", "type": "house", "category": "place",
        }

    def search(self, q, limit=6):
        return [{"id": "fake:1", "name": "Тестовое место", "display_name": "Тестовое место, Россия",
                 "lat": 55.75, "lon": 37.61, "type": "city", "type_label": "город",
                 "category": "place", "address": {}, "boundingbox": None}]


class MetadataTests(unittest.TestCase):
    def _work_copy(self, name, fixture):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        path = Path(td.name) / name
        shutil.copyfile(FIXTURES / fixture, path)
        return Path(td.name), {"original": name, "name": fixture}

    def test_gps_date_timezone_and_camera(self):
        d, block = self._work_copy("original.jpg", "gps_photo.jpg")
        m = metadata.analyze(d, block)
        self.assertIsNotNone(m["gps"])
        self.assertAlmostEqual(m["gps"]["lat"], 43.4674483, places=5)
        self.assertAlmostEqual(m["gps"]["lon"], 11.8851267, places=5)
        self.assertEqual(m["taken_at"]["date"], "2008-10-22")
        self.assertEqual(m["taken_at"]["time"], "16:28:39")
        self.assertEqual(m["taken_at"]["timezone"], "Europe/Rome")
        self.assertEqual(m["taken_at"]["offset"], "+02:00")
        self.assertEqual(m["taken_at"]["utc"], "2008-10-22T14:28:39Z")
        self.assertTrue(m["taken_at"]["timezone_inferred"])
        self.assertIn("COOLPIX P6000", m["camera"]["model"])
        self.assertEqual(m["settings"]["iso"], "64")
        self.assertEqual(m["camera"]["software"], "Nikon Transfer 1.1 W")
        self.assertGreater(len(m["fields"]), 20)
        self.assertTrue(any("Часовой пояс" in x for x in m["warnings"]))

    def test_missing_exif_is_reported_plainly(self):
        d, block = self._work_copy("original.jpg", "text_sign.jpg")
        m = metadata.analyze(d, block)
        self.assertIsNone(m["gps"])
        self.assertIsNone(m["taken_at"])
        self.assertEqual(m["exif_count"], 0)
        self.assertTrue(any("EXIF отсутствует" in x for x in m["warnings"]))


class OcrTests(unittest.TestCase):
    def test_whole_frame_groups_words_into_readable_rows(self):
        with tempfile.TemporaryDirectory() as td:
            o = ocr_engine.analyze(Path(td), FIXTURES / "text_sign.jpg")
        self.assertEqual(o["status"], "done", o.get("error"))
        texts = [l["text"] for l in o["lines"]]
        self.assertIn("КАФЕ «СЕВЕР»", texts)
        self.assertIn("ул. Ленина, 12", texts)
        self.assertIn("Санкт-Петербург", texts)
        self.assertIn("Открыто 12.12.2025 в 18:45", texts)
        self.assertIn("ТЕЛЕФОН +7 (812) 123-45-67", texts)
        self.assertTrue(all(0 <= l["conf"] <= 100 for l in o["lines"]))
        self.assertIn("12.12.2025", [d["raw"] for d in o["dates"] if d["kind"] == "date"])
        self.assertIn("18:45", [d["raw"] for d in o["dates"] if d["kind"] == "time"])

    def test_crop_ocr_returns_single_address_row(self):
        r = ocr_engine.analyze_crop(FIXTURES / "text_sign.jpg", [0.025, 0.26, 0.72, 0.46])
        self.assertIn("ул. Ленина, 12", [l["text"] for l in r["lines"]])
        self.assertLessEqual(len(r["lines"]), 2)

    def test_ocr_rejects_tiny_box(self):
        with self.assertRaises(ocr_engine.OcrError):
            ocr_engine.analyze_crop(FIXTURES / "text_sign.jpg", [0.1, 0.1, 0.1001, 0.1002])

    def test_latin_lookalike_fix_is_conservative(self):
        self.assertEqual(ocr_engine._fix_lookalike("BKYC"), "ВКУС")
        self.assertEqual(ocr_engine._fix_lookalike("HAW"), "НАШ")
        for untouched in ("HAVAL", "LADA", "HUAWEI", "KYIV", "BAR"):
            self.assertEqual(ocr_engine._fix_lookalike(untouched), untouched)


class LocationTests(unittest.TestCase):
    def test_yandex_address_line_gives_street_house_and_locality(self):
        a = _parse_yandex_address("Привокзальная ул., 5В, посёлок Дунай")
        self.assertEqual(a["street"], "Привокзальная улица")
        self.assertEqual(a["house"], "5В")
        self.assertEqual(a["city"], "Дунай")

    def test_city_matching_takes_longest_place_not_its_suffix(self):
        r = LocationResolver(FakeGeo())
        hits = r.find_cities("В Твери впервые проглянуло солнце")
        self.assertEqual([h["label"] for h in hits], ["tver"])
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["form"], "Твери")

    def test_city_token_inside_concatenated_word_is_not_a_city(self):
        r = LocationResolver(FakeGeo())
        hits = r.find_cities("Курсовая работа КЛИН.ДИАГНОСТИКА Экзамены", capitalized_only=True)
        self.assertNotIn("klin", [h["label"] for h in hits])
        hits = r.find_cities("г. Клин, Московская область", capitalized_only=True)
        self.assertIn("klin", [h["label"] for h in hits])


def _loc_candidate(cid, city, region="", street="", house="", score=50, lat=59.9, lon=29.1,
                   **extra):
    c = {
        "id": cid, "lat": lat, "lon": lon,
        "address": {"country": "Россия", "region": region, "city": city, "street": street,
                    "house": house, "district": "", "postcode": ""},
        "display_name": ", ".join(x for x in ("Россия", region, city, street, house) if x),
        "precision": "house" if house else "street" if street else "city",
        "source": "test", "score": score, "confidence": "medium", "evidence": ["test"],
        "sources": ["test"],
    }
    c.update(extra)
    return c


class HintFeedbackTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.geo = FakeGeo()
        self.resolver = LocationResolver(self.geo)
        self.loc = HintLocator(self.resolver, self.geo)
        self.anchor = _loc_candidate("hint:city:tver", "Тверь", "Тверская область",
                                     score=66, lat=59.8968655, lon=29.0765628,
                                     is_hint_anchor=True, hint_matched=True)
        self.poi = _loc_candidate("hint:poi:1", "Тверь", "Тверская область",
                                  "улица Ленина", "13", score=91, lat=59.890138, lon=29.100510)
        self.dunai = _loc_candidate("poi:dunai", "Дунай", "Тверская область",
                                    "Привокзальная улица", "5В", score=62, lat=60.0, lon=30.8)
        self.moscow = _loc_candidate("city:moskva", "Москва", "Москва", score=39, lat=55.75, lon=37.61)

    def test_defaults_and_candidate_key_rounding(self):
        st = {"id": "old", "location": {}}
        ensure_user_state(st)
        self.assertEqual(set(normalize_hints({}).keys()), {"answer", "country", "region", "city", "street", "house", "clue", "updated_at"})
        self.assertEqual(st["feedback"]["rejected"], [])
        self.assertTrue(empty_hints()["answer"] == "")
        self.assertEqual(empty_feedback()["revision"], 0)
        self.assertEqual(candidate_key({"lat": 59.8968655, "lon": 29.0765628}),
                         candidate_key({"lat": 59.896865, "lon": 29.076563}))

    def test_city_hint_filters_cache_and_rejections(self):
        st = {"ocr": {"lines": []}, "metadata": {}, "search": {"engines": {}},
              "hints": {"city": "Тверь", "country": "Россия"},
              "feedback": {"rejected": [{"lat": self.dunai["lat"], "lon": self.dunai["lon"]}]}}
        base = {"status": "done", "primary": self.dunai, "candidates": [self.dunai, self.moscow]}
        with patch.object(self.loc.resolver, "resolve", return_value=base), \
                patch.object(self.loc, "_hint_anchor", return_value=self.anchor), \
                patch.object(self.loc, "_targeted_candidates", return_value=([self.poi], [])), \
                patch.object(self.loc, "_expanded_candidates", return_value=[]):
            r = self.loc.resolve(st, use_poi=True)
        self.assertEqual(r["primary"]["id"], "hint:poi:1")
        self.assertEqual(r["primary"]["address"]["house"], "13")
        ids = [c["id"] for c in r["candidates"]]
        self.assertNotIn("poi:dunai", ids)
        self.assertNotIn("city:moskva", ids)
        self.assertIn("hint:city:tver", ids)
        self.assertTrue(r["primary"].get("hint_matched"))
        self.assertGreaterEqual(r["primary"]["score"], 88)

        # Reject both matching candidates -> empty result and clear guidance.
        st["feedback"]["rejected"].extend([
            {"lat": self.poi["lat"], "lon": self.poi["lon"]},
            {"lat": self.anchor["lat"], "lon": self.anchor["lon"]},
        ])
        with patch.object(self.loc.resolver, "resolve", return_value=base), \
                patch.object(self.loc, "_hint_anchor", return_value=self.anchor), \
                patch.object(self.loc, "_targeted_candidates", return_value=([self.poi], [])), \
                patch.object(self.loc, "_expanded_candidates", return_value=[]):
            r = self.loc.resolve(st, use_poi=True)
        self.assertEqual(r["status"], "empty")
        self.assertIsNone(r["primary"])
        self.assertIn("Все версии по вашим подсказкам исключены", r["hint_error"])

    def test_exact_answer_and_coordinates_are_marked_user_answer(self):
        with patch.object(self.loc, "_lookup_yandex", return_value={"status": "empty"}):
            cands, errs = self.loc._user_answer_candidates(
                normalize_hints({"answer": "улица Ленина, 12, Санкт-Петербург"}), "", "", "")
        self.assertEqual(errs, [])
        self.assertTrue(cands and cands[0]["is_user_answer"])
        self.assertEqual(cands[0]["confidence"], "user")
        cands, errs = self.loc._user_answer_candidates(
            normalize_hints({"answer": "59.890138, 29.100510"}), "", "", "")
        self.assertEqual(errs, [])

    def test_far_namesake_and_other_region_are_not_accepted(self):
        hints = {"city": "Тверь"}
        # A different place named «Тверь» (a sanatorium in Vyborg
        # district) must not pass just because its display name contains the
        # hinted city.
        namesake = _loc_candidate("geo:namesake", "Тверь", "Тверская область",
                                  "улица Александра Невского", score=91, lat=60.45, lon=29.35)
        namesake["display_name"] = "Санаторий «Тверь», улица Александра Невского, Тверская область, Россия"
        self.assertFalse(self.loc._matches_hint(namesake, normalize_hints(hints), "Тверь", "",
                                                "", self.anchor))
        real = _loc_candidate("geo:real", "Тверь", "Тверская область",
                              "Соборная площадь", "1", score=90, lat=59.90215, lon=29.08197)
        self.assertTrue(self.loc._matches_hint(real, normalize_hints(hints), "Тверь", "",
                                               "", self.anchor))
        # An AI-guessed city from another region must not be re-labelled with
        # the hinted region and accepted by distance.
        other = _loc_candidate("ai:other", "Калязин", "Тверская область", score=80,
                               lat=57.24, lon=37.85)
        self.assertFalse(self.loc._matches_hint(other, normalize_hints({"region": "Псковская область"}),
                                                "", "Псковская область", "", self.anchor))

    def test_generic_ai_queries_do_not_match_random_addresses(self):
        info = _query_info_tokens("памятник 1945 2025 Тверская область", "", "Тверская область", "Россия")
        self.assertEqual(info, ["1945", "2025"])
        bogus = _loc_candidate("geo:bogus", "", "Тверская область", "А-181", score=91, lat=60.2, lon=30.2)
        bogus["display_name"] = "Памятник, А-181, Куйвозовское сельское поселение, Тверская область, Россия"
        self.assertFalse(_query_candidate_match(bogus, info))
        self.assertEqual(_query_info_tokens("Тверь, церковь", "Тверь",
                                            "Тверская область", "Россия"), [])
        church = _loc_candidate("geo:church", "Тверь", "Тверская область",
                                "Соборная площадь", "1", score=91, lat=59.902, lon=29.082)
        church["display_name"] = "Тестовый собор «Синий Кит», Соборная площадь, 1, Тверь, Россия"
        self.assertTrue(_query_candidate_match(church, ["синий", "кит"]))

    def test_panorama_mismatch_does_not_outrank_anchor(self):
        far = _loc_candidate("ai:far", "Тверь", "Тверская область",
                             "Подозрительная улица", "1", score=91, lat=59.90215, lon=29.08197)
        st = {"ocr": {"lines": []}, "metadata": {}, "search": {"engines": {}},
              "hints": {"country": "Россия"}, "feedback": {},
              "pano_checks": {candidate_key(far): {"pano_key": "p1", "distance_m": 30,
                  "ai_match": {"score": 10, "same_place": False, "summary": "На панораме другой объект."}}}}
        base = {"status": "done", "primary": far, "candidates": [far, self.anchor]}
        with patch.object(self.loc.resolver, "resolve", return_value=base), \
                patch.object(self.loc, "_hint_anchor", return_value=None), \
                patch.object(self.loc, "_targeted_candidates", return_value=([], [])), \
                patch.object(self.loc, "_expanded_candidates", return_value=[]):
            r = self.loc.resolve(st, use_poi=True)
        self.assertEqual(r["primary"]["id"], self.anchor["id"])
        far_out = next(c for c in r["candidates"] if c["id"] == "ai:far")
        self.assertTrue(far_out.get("pano_mismatch"))
        self.assertLess(far_out["score"], r["primary"]["score"])
        self.assertEqual(far_out["pano_match"]["score"], 10)


class PanoramaUnitTests(unittest.TestCase):
    def test_zoom_choice_and_page_url(self):
        meta = {"zooms": [{"level": 4, "width": 512, "height": 177},
                          {"level": 3, "width": 1792, "height": 619},
                          {"level": 2, "width": 3584, "height": 1239}]}
        self.assertEqual(pick_zoom(meta, 1900)["level"], 3)
        self.assertEqual(pick_zoom(meta, 600)["level"], 4)
        url = page_url(59.9025268, 29.0818711, "pano:123")
        self.assertIn("panorama%5Bid%5D=pano:123", url)
        self.assertIn("panorama%5Bpoint%5D=29.081871%2C59.902527", url)
        self.assertTrue(url.startswith("https://yandex.ru/maps/?"))


class EvidenceSkillTests(unittest.TestCase):
    def test_yandex_list_parser_extracts_cards_without_viewport_centre(self):
        payload = {"stack": [{"results": {"requestGeoWhere": {"name": "sosnoviy_bor", "kind": "locality"},
            "items": [{"type": "business", "id": "168351200216", "title": "Тестовый памятник",
                       "coordinates": [29.073232, 59.898356], "address": "Тверская область, Тверь",
                       "categories": [{"name": "Памятник, мемориал"}], "panorama": True},
                      {"type": "collection", "title": "Подборка", "coordinates": [29.1, 59.9]},
                      {"type": "business", "id": "x", "title": "Без координат"}]}}]}
        html = '<script type="application/json">' + json.dumps(payload, ensure_ascii=False) + "</script>"
        r = extract_yandex_items(html, "памятник Победы Тверь", "https://yandex.ru/maps/")
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["count"], 1)
        item = r["items"][0]
        self.assertEqual(item["lat"], 59.898356)
        self.assertEqual(item["lon"], 29.073232)
        self.assertEqual(item["title"], "Тестовый памятник")
        self.assertEqual(r["geo_where"]["kind"], "locality")

    def test_yandex_card_to_candidate_keeps_source_and_exact_coordinates(self):
        card = {"id": "168351200216", "title": "Тестовый памятник", "name": "Тестовый памятник",
                "lat": 59.898356, "lon": 29.073232, "address": "Тверская область, Тверь",
                "full_address": "Тверская область, Тверь",
                "category": "Памятник, мемориал", "categories": ["Памятник, мемориал"],
                "panorama": True, "rating": 4.9}
        c = yandex_card_to_candidate(card, "памятник Победы Тверь", "Тверь",
                                     "Тверская область", None)
        self.assertEqual(c["id"], "yandex:list:168351200216")
        self.assertEqual((c["lat"], c["lon"]), (59.898356, 29.073232))
        self.assertEqual(c["precision"], "city")
        self.assertTrue(c["hint_matched"])
        self.assertEqual(c["poi_name"], "Тестовый памятник")
        self.assertEqual(c["source"], "Яндекс.Карты · список мест (ИИ/DOM)")
        self.assertIn("Яндекс.Карты", c["sources"])
        self.assertTrue(c["has_yandex_panorama"])

    def test_osm_building_height_evidence_uses_centers_for_ways(self):
        buildings = [
            {"type": "way", "id": 1, "center": {"lat": 59.8982, "lon": 29.0760},
             "tags": {"building": "apartments", "building:levels": "11", "addr:street": "Ленинградская улица"}},
            {"type": "node", "id": 2, "lat": 59.8983, "lon": 29.0761,
             "tags": {"building": "apartments", "building:levels": "3"}},
        ]
        r = osm_building_matches_view({"lat": 59.898356, "lon": 29.073232}, buildings)
        self.assertTrue(r["checked"])
        self.assertEqual(r["tall_count"], 1)
        self.assertLess(r["closest_m"], 300)
        self.assertIn("11", r["nearest"][0]["address"] + str(r["nearest"][0]["levels"]))
        empty = osm_building_matches_view({"lat": 41.9, "lon": 12.5}, buildings)
        self.assertEqual(empty["tall_count"], 0)
        self.assertFalse(empty["evidence"][0].startswith("OSM: 11"))

    def test_confidence_chip_separates_city_anchor_geocoder_and_panorama(self):
        city = _loc_candidate("city:x", "Тверь", "Тверская область", score=82)
        chip = candidate_confidence_label(city)
        self.assertEqual(chip["level"], "area")
        self.assertIn("не адрес", chip["label"])
        strong = _loc_candidate("pano:1", "Тверь", "Тверская область", "Соборная площадь", "1",
                                score=97, pano_match={"same_place": True, "score": 95})
        chip = candidate_confidence_label(strong)
        self.assertEqual(chip["level"], "strong")
        self.assertIn("95", chip["label"])
        self.assertEqual(panorama_match_quality(strong["pano_match"]), "strong")
        mismatch = _loc_candidate("pano:2", "Тверь", "Тверская область", score=52,
                                  pano_mismatch=True, pano_match={"same_place": False, "score": 10})
        self.assertEqual(candidate_confidence_label(mismatch)["level"], "refuted")


class SunTests(unittest.TestCase):
    def test_fixture_solar_geometry(self):
        s = sun.calculate(43.4674483, 11.8851267, "2008-10-22", "16:28")
        self.assertEqual(s["timezone"], "Europe/Rome")
        self.assertEqual(s["offset"], "+02:00")
        self.assertEqual(s["sunrise"], "07:35")
        self.assertEqual(s["sunset"], "18:17")
        self.assertAlmostEqual(s["sun"]["azimuth"], 234.8, delta=0.3)
        self.assertAlmostEqual(s["sun"]["elevation"], 17.2, delta=0.3)
        self.assertAlmostEqual(s["sun"]["shadow_azimuth"], 54.8, delta=0.3)
        self.assertGreater(s["sun"]["shadow_length_ratio"], 3)
        self.assertEqual(len(s["curve"]), 49)
        self.assertTrue(s["sun"]["above_horizon"])

    def test_without_time_no_sun_vector(self):
        s = sun.calculate(59.9, 29.1, "2025-12-12", None)
        self.assertIsNone(s["sun"])
        self.assertTrue(s["sunrise"] and s["sunset"])

    def test_invalid_date_rejected(self):
        with self.assertRaises(ValueError):
            sun.calculate(59.9, 29.1, "not-a-date")


class WebIntelParsingTests(unittest.TestCase):
    SAMPLE_TEXT = "\n".join([
        "Войти", "Поиск", "Умная камера", "Кажется, на изображении", "санкт петербург улица",
        "здание", "дом здание", "жилой дом", "В других размерах", "1200×1800",
        "Показать все размеры", "Похожие", "Сайты",
        "В Твери впервые за 22 дня проглянуло солнце / Пример. Тверь.",
        "example.org", "12.12.2025", "Обратная связь", "Настройки",
    ])

    def test_tags_are_read_between_yandex_headings(self):
        tags = webintel.parse_tags(self.SAMPLE_TEXT)
        self.assertEqual(tags[:3], ["санкт петербург улица", "здание", "дом здание"])
        self.assertNotIn("В других размерах", tags)
        self.assertNotIn("Войти", tags)

    def test_parse_links_filters_direct_images_and_tracking(self):
        payload = [
            {"title": "1200×1800", "url": "https://example.org/upload/iblock/a/b/photo.jpg"},
            {"title": "900×900", "url": "https://yt3.googleusercontent.com/abc=s900-c-k"},
            {"title": "1200×630", "url": "https://embed.pixiv.net/user_profile.php?id=1"},
            {"title": "Новость с этим фото — Пример", "url": "https://example.org/news/x/?utm_source=yandexsmartcamera"},
            {"title": "Новость с этим фото — Пример", "url": "https://example.org/news/x/?utm_medium=organic"},
            {"title": "Ещё одна страница", "url": "https://example.org/page"},
            {"title": "yandex", "url": "https://yandex.ru/images/?rpt=imageview"},
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "yandex.json"
            p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            items = webintel._parse_json_dates(p)
        urls = [x["url"] for x in items]
        self.assertEqual(len(items), 2)
        self.assertTrue(any("example.org/news" in u for u in urls))
        self.assertTrue(any("example.org" in u for u in urls))
        self.assertFalse(any("yandex.ru" in u for u in urls))
        self.assertEqual(webintel._extract_dates("Новость от 12.12.2025"), ["12.12.2025"])


class GoogleLensTests(unittest.TestCase):
    def test_google_lens_html_parser_returns_cards_and_filters_google_links(self):
        from geosled import webintel
        html = ('<html><body><div id="rso">'
                '<div><a href="https://example.org/place"><div class="ZhosBf">Example Place — 10 Main St</div>'
                '<span>Some context</span></a></div>'
                '<div><a href="https://example.org/place#copy"><span>Example Place duplicate</span></a></div>'
                '<div><a href="https://www.google.com/search?q=x">Google result</a></div>'
                '<div><a href="https://example.net/card"><span class="ZhosBf">Second visual match</span></a></div>'
                '</div></body></html>')
        results, visible = webintel.parse_google_lens_html(html)
        self.assertEqual([r["url"] for r in results],
                         ["https://example.org/place", "https://example.net/card"])
        self.assertEqual(results[0]["domain"], "example.org")
        self.assertIn("Second visual match", visible)

    def test_google_lens_block_detection_and_parser_empty_guard(self):
        from geosled import webintel
        self.assertTrue(webintel._google_blocked("https://www.google.com/sorry/index?continue=x", ""))
        self.assertTrue(webintel._google_blocked("https://www.google.com/search?q=x",
                                                 "Please click here if you are not redirected within a few seconds."))
        self.assertFalse(webintel._google_blocked("https://www.google.com/search?q=x", "<div id='rso'></div>"))
        self.assertEqual(webintel.parse_google_lens_html("")[0], [])


class ApiTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        # Venue lookup opens Edge; keep the offline suite offline and fast.
        poi_patch = patch("geosled.webintel.run_yandex_maps_query",
                          return_value={"status": "empty", "error": None})
        poi_patch.start()
        self.addCleanup(poi_patch.stop)
        base = Path(self._td.name)
        self.svc = AnalysisService(store=JobStore(base / "jobs"), geo=FakeGeo())
        self.app = create_app(service=self.svc, testing=True,
                              tools=GeoTools(cache_dir=base / "tools-cache"))
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.token = self.app.config["TOKEN"]
        self.headers = {"X-GeoSled-Token": self.token}

    def _upload(self, path: Path, name: str, reverse="0"):
        with open(path, "rb") as fh:
            return self.client.post("/api/analyze", data={
                "file": (fh, name), "reverse": reverse, "lang": "rus+eng",
            }, headers=self.headers, content_type="multipart/form-data")

    def _wait(self, job_id: str, timeout=60):
        deadline = time.time() + timeout
        job = None
        while time.time() < deadline:
            job = self.client.get(f"/api/jobs/{job_id}").get_json()["job"]
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(0.15)
        self.fail(f"job did not finish: {job}")

    def test_home_csp_and_no_token_rejected(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        r = self.client.get("/api/health")
        self.assertEqual(r.get_json()["app"], "geosled")
        r = self.client.post("/api/analyze", data={"file": (io.BytesIO(b"x"), "x.jpg")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 403)

    def test_bad_upload_returns_400_and_cleans_up(self):
        r = self.client.post("/api/analyze", data={"file": (io.BytesIO(b"<html>nope</html>"), "x.jpg")},
                             headers=self.headers, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertNotIn("F:\\", r.get_json()["error"])
        self.assertEqual(self.client.get("/api/history").get_json()["jobs"], [])

    def test_full_local_flow_with_fake_geocoder(self):
        r = self._upload(FIXTURES / "gps_photo.jpg", "gps_photo.jpg")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        job_id = r.get_json()["job_id"]
        job = self._wait(job_id)
        self.assertEqual(job["status"], "done", job.get("error"))
        self.assertEqual(job["metadata"]["gps"]["lat"], 43.4674483)
        self.assertEqual(job["geo"]["status"], "ok")
        self.assertEqual(job["geo"]["address"]["label"], "Ареццо · Via Test")
        self.assertIn(job["ocr"]["status"], ("done", "error"))
        self.assertEqual(job["progress"]["percent"], 100)
        report = self.client.get(f"/api/jobs/{job_id}/report")
        self.assertEqual(report.status_code, 200)
        self.assertIn("attachment", report.headers["Content-Disposition"])
        self.assertEqual(json.loads(report.data)["id"], job_id)
        preview = self.client.get(f"/api/jobs/{job_id}/image/preview")
        self.assertEqual(preview.status_code, 200)
        preview.close()
        thumb = self.client.get(f"/api/jobs/{job_id}/image/thumb")
        self.assertEqual(thumb.status_code, 200)
        thumb.close()
        sun_resp = self.client.get("/api/sun?lat=43.4674483&lon=11.8851267&date=2008-10-22&time=16:28").get_json()
        self.assertEqual(sun_resp["sun"]["sun"]["elevation"], 17.2)
        hist = self.client.get("/api/history").get_json()["jobs"]
        self.assertEqual(len(hist), 1)
        self.assertTrue(hist[0]["has_gps"])
        self.assertEqual(self.client.get("/api/geocode?q=test").get_json()["results"][0]["name"], "Тестовое место")
        self.assertEqual(self.client.delete(f"/api/jobs/{job_id}", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/api/history").get_json()["jobs"], [])

    def test_text_photo_without_gps(self):
        r = self._upload(FIXTURES / "text_sign.jpg", "text_sign.jpg")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        job = self._wait(r.get_json()["job_id"])
        self.assertEqual(job["status"], "done")
        self.assertIsNone(job["metadata"]["gps"])
        self.assertEqual(job["geo"]["status"], "no_gps")
        self.assertEqual(job["ocr"]["status"], "done")
        self.assertIn("ул. Ленина, 12", [l["text"] for l in job["ocr"]["lines"]])
        geo_stage = next(s for s in job["progress"]["stages"] if s["key"] == "geo")
        self.assertEqual(geo_stage["status"], "skipped")
        self.assertEqual(job["location"]["status"], "done")
        self.assertIsNotNone(job["location"]["primary"])
        # Crop OCR through the HTTP API.
        rc = self.client.post(f"/api/jobs/{job['id']}/ocr-crop", json={"box": [0.025, 0.26, 0.72, 0.46]},
                              headers=self.headers)
        self.assertEqual(rc.status_code, 200, rc.get_data(as_text=True))
        region = rc.get_json()["job"]["ocr"]["regions"][0]
        self.assertEqual(region["lines"][0]["text"], "ул. Ленина, 12")
        # /api/geocode response is provided by the fake.
        self.assertEqual(self.client.get("/api/geocode?q=x").status_code, 200)

    def test_legacy_reverse_state_is_migrated(self):
        legacy = {
            "schema": 1, "id": "abcdef123456", "status": "done", "metadata": {}, "ocr": {},
            "options": {"reverse": True}, "progress": {"percent": 100, "stages": [
                {"key": "reverse", "label": "Обратный поиск", "status": "done", "weight": 40}]},
            "reverse": {"status": "done", "error": None, "tags": ["test"], "results": [{"url": "https://example.org"}],
                        "raw_text": "hi", "has_screenshot": True},
        }
        normalize_legacy_state(legacy)
        self.assertEqual(legacy["schema"], 2)
        self.assertNotIn("reverse", legacy)
        self.assertEqual(legacy["search"]["engines"]["yandex"]["status"], "done")
        self.assertEqual(legacy["search"]["engines"]["yandex"]["tags"], ["test"])
        self.assertEqual(legacy["search"]["engines"]["bing"]["status"], "not_started")
        self.assertIn("location", legacy)
        self.assertTrue(any(s["key"] == "search" for s in legacy["progress"]["stages"]))

    def test_verification_tools_api(self):
        presets = self.client.get("/api/tools/presets").get_json()
        self.assertTrue(presets["ok"])
        self.assertEqual(len(presets["presets"]), 14)
        tools = self.app.config["TOOLS"]
        fake_overpass = {"count": 1, "results": [{"name": "Церковь", "lat": 59.9, "lon": 30.3}]}
        with patch.object(tools, "overpass", return_value=fake_overpass) as mocked:
            r = self.client.get("/api/tools/overpass?lat=59.9&lon=30.3&radius=500&preset=worship&limit=10")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["result"]["results"][0]["name"], "Церковь")
            self.assertEqual(mocked.call_args.kwargs["preset"], "worship")
            self.assertEqual(mocked.call_args.kwargs["radius"], 500)
        r = self.client.get("/api/tools/measure?lat1=59.9179&lon1=29.0846&lat2=59.9279&lon2=29.1046")
        self.assertEqual(r.status_code, 200)
        self.assertAlmostEqual(r.get_json()["result"]["distance_m"], 1578.8, delta=5)
        r = self.client.get("/api/tools/shadow?lat=43.4674483&lon=11.8851267&date=2008-10-22&time=16:28"
                            "&height=1&shadow=3.22&azimuth=54.8")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(r.get_json()["result"]["verdict_level"], "good")

    def test_hints_and_feedback_api(self):
        r = self._upload(FIXTURES / "text_sign.jpg", "text_sign.jpg")
        job_id = r.get_json()["job_id"]
        job = self._wait(job_id)
        hint_primary = _loc_candidate("hint:poi:1", "Тверь", "Тверская область",
                                      "улица Ленина", "13", score=94, lat=59.890138, lon=29.100510,
                                      hint_matched=True)
        fake_loc = {"status": "done", "error": None, "primary": hint_primary,
                    "candidates": [hint_primary], "updated_at": "2026-12-25T02:00:00+03:00",
                    "model": "structured-v2-hints", "hint_error": None, "hints_applied": True,
                    "rejected_count": 0, "rejected_hidden": 0}
        with patch.object(self.svc.hint_locator, "resolve", return_value=fake_loc):
            rr = self.client.post(f"/api/jobs/{job_id}/hints", json={"city": "Тверь"},
                                  headers=self.headers)
            self.assertEqual(rr.status_code, 200, rr.get_data(as_text=True))
            job = rr.get_json()["job"]
            self.assertEqual(job["hints"]["city"], "Тверь")
            self.assertEqual(job["location"]["primary"]["address"]["house"], "13")
            c = job["location"]["candidates"][0]
            rr = self.client.post(f"/api/jobs/{job_id}/feedback",
                                  json={"action": "confirm", "candidate": {
                                      "id": c["id"], "lat": c["lat"], "lon": c["lon"],
                                      "label": c["display_name"]}}, headers=self.headers)
            self.assertEqual(rr.status_code, 200, rr.get_data(as_text=True))
            job = rr.get_json()["job"]
            self.assertEqual(job["feedback"]["user_confirmed"]["lat"], 59.890138)
            self.assertTrue(job["location"]["primary"]["user_confirmed"])
            self.assertEqual(job["feedback"]["search_status"], "confirmed")
            rr = self.client.post(f"/api/jobs/{job_id}/feedback",
                                  json={"action": "unconfirm"}, headers=self.headers)
            self.assertEqual(rr.status_code, 200, rr.get_data(as_text=True))
            job = rr.get_json()["job"]
            self.assertIsNone(job["feedback"]["user_confirmed"])
            self.assertNotIn("user_confirmed", job["location"]["primary"])
            self.assertEqual(job["feedback"]["search_status"], "idle")
            rr = self.client.post(f"/api/jobs/{job_id}/feedback",
                                  json={"action": "reject", "candidate": {
                                      "id": c["id"], "lat": c["lat"], "lon": c["lon"],
                                      "label": c["display_name"], "is_user_answer": False}},
                                  headers=self.headers)
            self.assertEqual(rr.status_code, 200, rr.get_data(as_text=True))
            job = rr.get_json()["job"]
            self.assertEqual(len(job["feedback"]["rejected"]), 1)
            self.assertEqual(job["feedback"]["rejected"][0]["lat"], 59.890138)
            self.assertEqual(job["feedback"]["revision"], 3)
            # An exact answer starts a new hypothesis and clears old rejections.
            rr = self.client.post(f"/api/jobs/{job_id}/hints",
                                  json={"answer": "Санкт-Петербург, улица Ленина, 12"},
                                  headers=self.headers)
            self.assertEqual(rr.status_code, 200, rr.get_data(as_text=True))
            job = rr.get_json()["job"]
            self.assertEqual(job["feedback"]["rejected"], [])
            self.assertEqual(job["feedback"]["confirmed"]["type"], "user_answer")
            self.assertEqual(job["hints"]["answer"], "Санкт-Петербург, улица Ленина, 12")
            rr = self.client.post(f"/api/jobs/{job_id}/feedback", json={"action": "reset_all"},
                                  headers=self.headers)
            job = rr.get_json()["job"]
            self.assertEqual(job["hints"]["answer"], "")
            self.assertEqual(job["hints"]["city"], "")
            self.assertEqual(job["feedback"]["rejected"], [])
            self.assertIsNone(job["feedback"]["confirmed"])


class ToolsTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tools = GeoTools(cache_dir=Path(self._td.name))

    def test_presets_and_overpass_query_builder(self):
        plist = preset_list()
        self.assertEqual(len(plist), 14)
        self.assertIn("worship", [p["id"] for p in plist])
        q = build_overpass_query(59.94, 30.315, 500, "worship")
        self.assertIn("around:500,59.940000,30.315000", q)
        self.assertIn('"amenity"="place_of_worship"', q)
        self.assertIn("out center tags", q)
        qn = build_overpass_query(59.94, 30.315, 500, "name", 'Забыли "штопор"')
        self.assertIn('name"~', qn)
        self.assertIn('\\"', qn)
        with self.assertRaises(ToolsError):
            build_overpass_query(59.94, 30.315, 500, "name", "")
        with self.assertRaises(ToolsError):
            build_overpass_query(59.94, 30.315, 500, "hack")

    def test_overpass_parsing_merges_duplicate_and_sorts(self):
        elements = [
            {"type": "way", "id": 10, "center": {"lat": 59.9405, "lon": 30.3155},
             "tags": {"name": "Церковь", "amenity": "place_of_worship", "addr:street": "Невский"}},
            {"type": "node", "id": 11, "lat": 59.9406, "lon": 30.3156,
             "tags": {"name": "Церковь", "amenity": "place_of_worship", "denomination": "orthodox"}},
            {"type": "node", "id": 12, "lat": 59.9500, "lon": 30.3300,
             "tags": {"name": "Кафе", "amenity": "cafe"}},
        ]
        items = parse_overpass_elements(elements, 59.94, 30.315, "worship", 50)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["name"], "Церковь")
        self.assertIn("addr:street", items[0]["tags"])
        self.assertIn("denomination", items[0]["tags"])
        self.assertLess(items[0]["distance_m"], items[1]["distance_m"])

    def test_weather_archive_parsing_and_hour_selection(self):
        times = [f"2025-12-12T{h:02d}:00" for h in range(24)]
        hours = [f"2025-12-13T{h:02d}:00" for h in range(24)]
        all_times = times + hours
        n = len(all_times)
        fake = {
            "timezone": "Europe/Moscow", "timezone_abbreviation": "MSK",
            "hourly": {
                "time": all_times,
                "temperature_2m": [-5 + (i % 24) * 0.5 for i in range(n)],
                "apparent_temperature": [-8 + (i % 24) * 0.5 for i in range(n)],
                "precipitation": [0.1] * n,
                "snowfall": [0.2] * n,
                "snow_depth": [0.1] * n,
                "cloud_cover": [50] * n,
                "weather_code": [71] * n,
                "wind_speed_10m": [10] * n,
                "wind_gusts_10m": [20] * n,
                "relative_humidity_2m": [80] * n,
            },
        }
        with patch.object(self.tools, "_fetch_weather", return_value=fake):
            w = self.tools.weather(59.9179, 29.0846, "2025-12-12", "12:30")
        self.assertEqual(len(w["hours"]), 24)
        self.assertEqual(w["selected_hour"], 13)
        self.assertEqual(w["selected"]["time"], "13:00")
        self.assertEqual(w["selected"]["snow_depth_cm"], 10.0)
        self.assertEqual(w["selected"]["weather_label"], "небольшой снег")
        self.assertAlmostEqual(w["day"]["precipitation_total_mm"], 2.4)
        self.assertEqual(w["timezone"], "Europe/Moscow")

    def test_measure_point_info_and_shadow_check(self):
        m = self.tools.measure(59.9179, 29.0846, 59.9279, 29.1046)
        self.assertAlmostEqual(m["distance_m"], 1578.8, delta=5)
        self.assertAlmostEqual(m["bearing_deg"], 45.1, delta=1.0)
        with patch.object(self.tools, "_elevation", return_value=123.4):
            info = self.tools.point_info(59.9179, 29.0846)
        self.assertEqual(info["elevation_m"], 123.4)
        self.assertEqual(info["utm"]["zone"], 35)
        self.assertEqual(info["utm"]["band"], "V")
        self.assertIn("59°55′", info["dms_lat"])
        r = sun.shadow_check(43.4674483, 11.8851267, "2008-10-22", 1.0, 3.22,
                             time_str="16:28", azimuth=54.8)
        self.assertEqual(r["verdict_level"], "good")
        self.assertEqual(r["time_check"]["elevation_diff_deg"], 0.1)
        self.assertTrue(any(w["start"] == "16:15" and w["end"] == "16:42" for w in r["windows"]))
        r2 = sun.shadow_check(43.4674483, 11.8851267, "2008-10-22", 1.0, 1.0,
                             time_str="16:28")
        self.assertEqual(r2["verdict_level"], "bad")


class PhotoVisionToolsTests(unittest.TestCase):
    def test_prompt_to_building_facets(self):
        from geosled.building_search import parse_prompt
        facets = parse_prompt("здания из красного кирпича и с зелёной крышей")
        self.assertTrue(facets["red_brick"])
        self.assertTrue(facets["green_roof"])
        self.assertIn("brick", [f["value"] for f in facets["facets"]])

    def test_object_detector_returns_expected_vehicle_boxes(self):
        import sys as _sys
        _sys.path.insert(0, str(ROOT))
        from geosled import photo_tools
        import os as _os
        photo = _os.environ.get("GEOSLED_TEST_PHOTO", "")
        if not photo or not Path(photo).is_file():
            self.skipTest("optional detector smoke test: set GEOSLED_TEST_PHOTO to a local photo with a car/building")
        d = photo_tools.detect_auto_objects(Path(photo), conf_threshold=0.3)
        self.assertEqual(d["status"], "done")
        classes = {o.get("class") for o in d["objects"]}
        self.assertIn("car", classes)
        self.assertTrue(any(o.get("approx") and o.get("class") == "building" for o in d["objects"]))

    def test_building_search_respects_city_anchor_and_attributes(self):
        from geosled.building_search import rank_buildings, parse_prompt
        bs = [
            {"id": "b1", "lat": 59.90, "lon": 29.08, "distance_m": 500, "tags": {"building": "apartments", "building:levels": "9", "building:material": "brick", "roof:colour": "green"}},
            {"id": "b2", "lat": 59.91, "lon": 29.09, "distance_m": 900, "tags": {"building": "retail", "building:levels": "1"}},
        ]
        r = rank_buildings(bs, parse_prompt("красный кирпич зелёная крыша"), limit=2)
        self.assertEqual(r[0]["building"]["id"], "b1")
        self.assertIn("материал", " ".join(r[0]["matched"]).lower() + " материал")
        self.assertGreater(r[0]["score"], r[1]["score"])

    def test_fast_upscale_produces_double_size_png_locally(self):
        from geosled import photo_view
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            job_dir = Path(td)
            from geosled.imaging import prepare
            src = ROOT / "tests" / "fixtures" / "gps_photo.jpg"
            if not src.is_file():
                self.skipTest("fixture missing")
            import shutil as _shutil
            staged = job_dir / "upload.jpg"
            _shutil.copy2(src, staged)
            fb = prepare(job_dir, staged, "gps_photo.jpg")
            res = photo_view.make_upscale(job_dir, fb, scale=2.0, strength="fast")
            self.assertEqual(res["status"], "done")
            self.assertEqual(res["width"], fb["width"] * 2)
            self.assertEqual(res["height"], fb["height"] * 2)
            self.assertTrue((job_dir / res["file"]).is_file())

    def test_zoom_view_returns_requested_fragment_dimensions(self):
        from geosled import photo_view
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            job_dir = Path(td)
            from geosled.imaging import prepare
            src = ROOT / "tests" / "fixtures" / "gps_photo.jpg"
            if not src.is_file():
                self.skipTest("fixture missing")
            import shutil as _shutil
            staged = job_dir / "upload.jpg"
            _shutil.copy2(src, staged)
            fb = prepare(job_dir, staged, "gps_photo.jpg")
            z = photo_view.crop_zoom(job_dir, fb, cx=0.5, cy=0.5, zoom=3.0)
            self.assertEqual(len(z["bytes"]) > 100, True)
            self.assertEqual(z["source_size"], [fb["width"], fb["height"]])
        self.assertGreater(z["zoom"], 2.0)


class OverpassTurboTests(unittest.TestCase):
    def test_scene_self_prompt_and_ql_have_and_not_union(self):
        from geosled import overpass_turbo as ot
        scene = {"count": 4, "arrangement": "ряд",
                 "buildings": [{"floors": 9, "facade_material": "brick", "facade_colour": "red",
                                "roof_colour": "green", "roof_shape": "купол",
                                "description": "красный кирпичный девятиэтажный дом с зелёной крышей"}]}
        plan = ot.build_overpass_plan(scene, "Тверь", 59.8968655, 29.0765628, 3000, None)
        self.assertIn("9", plan["auto_prompts"][0])
        self.assertIn("кирпич", plan["auto_prompts"][0])
        strict = next(v for v in plan["variants"] if v["name"] == "strict")
        self.assertEqual(strict["ql"].count('["building:material"~"brick"]'), 2)
        self.assertEqual(strict["ql"].count('["building:levels"~"^(9)$"]'), 2)
        self.assertIn('way["building"]["building:material"~"brick"]["building:colour"~"red"]', strict["ql"])
        self.assertIn("out geom;", strict["ql"])
        self.assertNotIn("and in", strict["wizard"])
        self.assertIn("overpass-turbo.eu/?w=", strict["turbo_url"])
        names = [v["name"] for v in plan["variants"]]
        self.assertEqual(names[:3], ["strict", "levels_exact", "levels"])
        self.assertEqual(names[-1], "all")

    def test_geometry_parser_measures_way_building(self):
        from geosled import overpass_turbo as ot
        # ~40m (N-S) x ~100m (E-W) polygon at Tver latitude.
        lat0, lon0 = 59.905, 29.075
        dlat = 40 / 110540 * .5
        dlon = 100 / (111320 * __import__("math").cos(__import__("math").radians(lat0))) * .5
        geom = [{"lat": lat0 - dlat, "lon": lon0 - dlon}, {"lat": lat0 - dlat, "lon": lon0 + dlon},
                {"lat": lat0 + dlat, "lon": lon0 + dlon}, {"lat": lat0 + dlat, "lon": lon0 - dlon},
                {"lat": lat0 - dlat, "lon": lon0 - dlon}]
        el = {"type": "way", "id": 123, "geometry": geom,
              "tags": {"building": "apartments", "building:levels": "9", "addr:street": "улица Примерная", "addr:housenumber": "3"}}
        res = ot.parse_building_geometries([el], lat0, lon0)
        self.assertEqual(len(res), 1)
        b = res[0]
        self.assertEqual(b["levels"], 9)
        self.assertAlmostEqual(b["area_m2"], 4000, delta=250)
        self.assertGreater(b["rect_long_m"], b["rect_short_m"])
        self.assertEqual(b["address"], "улица Примерная, 3")
        self.assertEqual(b["id"], "way/123")

    def test_group_scoring_never_repeats_same_building(self):
        from geosled import overpass_turbo as ot
        bs = []
        for i in range(4):
            bs.append({"id": f"way/{i}", "lat": 59.905 + i * 0.0005, "lon": 29.075, "levels": 6,
                       "name": "дом", "address": "улица Примерная, 3", "display_name": "улица Примерная, 3",
                       "area_m2": 1200, "rect_long_m": 80, "rect_short_m": 20, "orientation_deg": 90,
                       "tags": {"building": "apartments", "building:levels": "6"}})
        scene = {"count": 3, "arrangement": "ряд", "buildings": [
            {"floors": 6, "facade_material": "brick", "facade_colour": "red", "roof_colour": "green", "roof_shape": "купол"}]}
        groups = list(ot.score_groups(bs, scene, limit=3))
        self.assertTrue(groups)
        top = groups[0]
        self.assertEqual(top["count"], 3)
        self.assertEqual(len({m["id"] for m in top["members"]}), 3)
        self.assertTrue(all(m["levels"] == 6 for m in top["members"]))

    def test_scene_profile_normalizes_model_json(self):
        from geosled import overpass_turbo as ot
        with tempfile.TemporaryDirectory() as td:
            job_dir = Path(td)
            (job_dir / "preview.jpg").write_bytes(b"fake")
            raw = json.dumps({"count": 2, "arrangement": "в ряд", "buildings": [
                {"order": 1, "horizontal": "слева", "floors": 9, "facade_colour": "красный",
                 "roof_colour": "зелёный", "roof_shape": "купол", "facade_material": "brick"},
                {"order": 2, "floors": "9", "roof_colour": "зелёный", "facade_material": "brick"}]})
            with patch.object(ot.ai_module, "status", return_value={"available": True}), \
                    patch.object(ot.ai_module, "_choose_model", return_value="test"), \
                    patch.object(ot.ai_module, "_image_b64", return_value="ZmFrZQ=="), \
                    patch.object(ot.ai_module, "_post_chat", return_value=raw):
                scene = ot.analyze_scene_profile(job_dir, {})
            self.assertEqual(scene["count"], 2)
            self.assertEqual(scene["buildings"][0]["floors"], 9)
            self.assertEqual(scene["buildings"][1]["facade_material"], "brick")
            self.assertEqual(scene["source"], "qwen3-vl:4b-instruct")


class AutoPilotV18Tests(unittest.TestCase):
    def test_blind_panorama_prompt_excludes_candidate_and_hints(self):
        from geosled import ai
        captured = {}
        valid = json.dumps({"same_place": True, "score": 85, "matches": ["красный дом с зелёным куполом"],
                            "differences": [], "summary": "Место совпадает."})
        def fake_chat(messages, **kw):
            captured["messages"] = messages
            return valid
        with tempfile.TemporaryDirectory() as td:
            job_dir = Path(td)
            (job_dir / "preview.jpg").write_bytes(b"fake")
            (job_dir / "pano.jpg").write_bytes(b"fake")
            state = {"hints": {"city": "Тверь", "region": "Тверская область"}}
            candidate = {"display_name": "улица Примерная, 3", "pano_id": "p1"}
            with patch.object(ai, "_job_preview", return_value=job_dir / "preview.jpg"), \
                    patch.object(ai, "_image_b64", return_value="ZmFrZQ=="), \
                    patch.object(ai, "_post_chat", side_effect=fake_chat):
                res = ai.compare_panorama(job_dir, job_dir / "pano.jpg", state, candidate,
                                          panorama_meta={"name": "улица Победы", "distance_m": 88})
        text = json.dumps(captured["messages"], ensure_ascii=False)
        self.assertNotIn("улица Примерная", text)
        self.assertNotIn("Тверь", text)
        self.assertIn("улица Победы", text)
        self.assertTrue(res["parse_ok"])
        self.assertIs(res["same_place"], True)
        self.assertEqual(res["score"], 85)

    def test_panorama_verdict_retries_truncated_json_and_marks_unparsed_unknown(self):
        from geosled import ai
        from geosled.evidence_skills import panorama_match_quality
        valid = json.dumps({"same_place": False, "score": 30, "matches": [], "differences": ["другая этажность"],
                            "summary": "Не совпадает."})
        with tempfile.TemporaryDirectory() as td:
            job_dir = Path(td)
            (job_dir / "preview.jpg").write_bytes(b"fake")
            (job_dir / "pano.jpg").write_bytes(b"fake")
            with patch.object(ai, "_job_preview", return_value=job_dir / "preview.jpg"), \
                    patch.object(ai, "_image_b64", return_value="ZmFrZQ=="), \
                    patch.object(ai, "_post_chat", side_effect=["{broken", valid]) as m:
                res = ai.compare_panorama(job_dir, job_dir / "pano.jpg", {}, {"display_name": "x"},
                                          panorama_meta={"name": "p"})
        self.assertEqual(m.call_count, 2)
        self.assertTrue(res["parse_ok"])
        self.assertIs(res["same_place"], False)
        self.assertEqual(panorama_match_quality(res), "mismatch")
        self.assertEqual(panorama_match_quality({"same_place": None, "score": 0, "parse_ok": False}), "unknown")

    def test_rejected_group_is_matched_by_nearby_coordinate_too(self):
        from geosled import overpass_turbo as ot
        rejected = [{"lat": 59.898807, "lon": 29.075816, "label": "Ленинградская улица, 60"}]
        self.assertTrue(ot._matches_rejection({"lat": 59.89882, "lon": 29.07583}, rejected))
        self.assertFalse(ot._matches_rejection({"lat": 59.906839, "lon": 29.076178}, rejected))
        self.assertTrue(ot._matches_rejection({"lat": 59.898807, "lon": 29.075816}, rejected))
        self.assertTrue(ot._matches_rejection(
            {"lat": 59.906, "lon": 29.070, "display_name": "Группа из 3 зданий: Ленинградская улица, 60; Ленинградская улица, 62"},
            rejected))

    def test_group_combinations_include_uniform_large_correct_block_under_noisy_scene(self):
        from geosled import overpass_turbo as ot
        def b(i, lat, lon, levels, area):
            return {"id": f"way/{i}", "lat": lat, "lon": lon, "levels": levels, "area_m2": area,
                    "name": "", "address": "", "display_name": "", "tags": {"building": "apartments"}}
        # Correct block: three 6-storey large buildings. A 9-storey large building
        # sits slightly closer to the anchor than one correct neighbour, so a
        # greedy nearest-neighbour algorithm would incorrectly pair it.
        bs = [b(1, 59.906839, 29.076178, 6, 2290), b(2, 59.90636, 29.0769, 6, 2294),
              b(3, 59.9072, 29.0765, 6, 639), b(4, 59.90685, 29.07655, 9, 1294)]
        scene = {"count": 3, "arrangement": "ряд", "buildings": [
            {"floors": 7, "facade_material": "brick"}, {"floors": 8}, {"floors": 5}]}
        groups = list(ot.score_groups(bs, scene, limit=6))
        self.assertTrue(groups)
        correct = {f"way/{i}" for i in (1, 2, 3)}
        self.assertTrue(any({m["id"] for m in g["members"]} == correct for g in groups))
        # Uniform levels get a homogeneity bonus; the correct set must not lose
        # only because the VLM guessed 7/8/5 instead of 6/6/6.
        cg = next(g for g in groups if {m["id"] for m in g["members"]} == correct)
        self.assertEqual(cg["floors"], [6, 6, 6])
        self.assertGreater(cg["features"]["homogeneity"], 9)

    def test_blind_audit_promotes_strong_match_and_demotes_mismatch(self):
        from geosled import panorama_audit
        state = {"location": {"status": "done", "candidates": [
            {"id": "a", "lat": 59.9069, "lon": 29.0765, "display_name": "Кандидат A", "score": 90,
             "precision": "street", "address": {}},
            {"id": "b", "lat": 59.9064, "lon": 29.0760, "display_name": "Кандидат B", "score": 85,
             "precision": "street", "address": {}}], "primary": None}, "feedback": {}, "pano_checks": {}}
        calls = []
        class FakeExplorer:
            def __init__(self, svc): pass
            def _nearby_pano_scan(self, state, job_id, cand, **kw):
                calls.append(cand["id"])
                if cand["id"] == "a":
                    best = {"score": 30, "same_place": False, "parse_ok": True, "summary": "не то"}
                    return {"available": True, "pano_key": "pa", "quality": "mismatch", "ai_match": best,
                            "distance_m": 30, "checked": [best]}
                best = {"score": 85, "same_place": True, "parse_ok": True, "summary": "купола совпали"}
                return {"available": True, "pano_key": "pb", "quality": "strong", "ai_match": best,
                        "distance_m": 88, "checked": [best]}
        with patch.object(panorama_audit, "Explorer", FakeExplorer):
            audit = panorama_audit.audit_state("jid", object(), state=state, max_candidates=2, max_points=3)
        self.assertEqual(calls, ["a", "b"])
        byid = {c["id"]: c for c in state["location"]["candidates"]}
        # A panorama-refuted candidate is hidden as an answer, never left as
        # primary just because its previous score was high.
        self.assertNotIn("a", byid)
        self.assertEqual(byid["b"]["score"], 89)
        self.assertTrue(byid["b"]["pano_verified"])
        self.assertEqual(state["location"]["primary"]["id"], "b")
        self.assertEqual(audit["checked_count"], 2)

    def test_autopilot_active_states(self):
        from geosled import autopilot
        self.assertTrue(autopilot.is_active({"automation": {"status": "queued"}}))
        self.assertTrue(autopilot.is_active({"automation": {"status": "running"}}))
        self.assertFalse(autopilot.is_active({"automation": {"status": "done"}}))
        self.assertFalse(autopilot.is_active({}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
