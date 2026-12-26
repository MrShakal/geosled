"""Find a venue on Yandex Maps from a sign/business name recognised by OCR
(or a list of landmarks in "list:" mode).

Run as a subprocess so Playwright/Edge cannot hang the analysis worker:
    python -m geosled.poi_search "КАФЕ ПРИМЕР"
    python -m geosled.poi_search "list:памятник Победы Примерск"
Prints one JSON object to stdout.
"""
from __future__ import annotations

import json
import os
import re
import sys
from urllib.parse import parse_qs, quote_plus, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from geosled import config  # noqa: E402

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36")


def _parse_list(page, query: str) -> dict:
    """Parse business cards from embedded JSON; never trust the map centre."""
    raw = query.split(":", 1)[1].strip() if ":" in query else query
    from geosled.maps_parse import extract_yandex_items
    return extract_yandex_items(page.content(), raw, page.url or "")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        query = " ".join(sys.argv[1:]).strip()
        if len(query) < 2:
            print(json.dumps({"status": "error", "error": "empty query"}, ensure_ascii=False))
            return 0
        edge = config.find_edge()
        if not edge:
            print(json.dumps({"status": "error", "error": "Edge не найден"}, ensure_ascii=False))
            return 0
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=str(edge), headless=True,
                                        args=["--disable-gpu", "--no-first-run", "--hide-scrollbars"])
            ctx = browser.new_context(viewport={"width": 1360, "height": 900}, locale="ru-RU", user_agent=UA)
            page = ctx.new_page()
            is_list = query.lower().startswith("list:")
            search_q = query.split(":", 1)[1].strip() if is_list else query
            url_path = ("?mode=search&text=" if is_list else "?text=") + quote_plus(search_q)
            page.goto("https://yandex.ru/maps/" + url_path,
                      wait_until="commit", timeout=20000)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=7000)
            except Exception:
                pass
            # A single organisation redirects to /org/...; a list query stays on
            # the map. Give Yandex a few seconds to resolve the search.
            for _ in range(10):
                if not is_list and "/org/" in page.url:
                    break
                page.wait_for_timeout(600)
            page.wait_for_timeout(500)
            url = page.url
            title = page.title()
            body = page.locator("body").inner_text()
            low = body.lower()
            if any(x in low for x in ("подтвердите, что вы не робот", "вы не робот", "captcha")):
                result = {"status": "error", "error": "Яндекс.Карты запросили проверку.", "query": query}
            elif is_list:
                result = _parse_list(page, query)
                result["query"] = search_q
            elif "/org/" not in url:
                result = {"status": "empty", "query": query, "url": url[:500], "title": title[:300],
                          "error": None}
            else:
                m = re.search(r"(?:\bll=)(-?\d+(?:\.\d+)?)(?:%2C|,)(-?\d+(?:\.\d+)?)", url)
                map_center = None
                if m:
                    map_center = [float(m.group(1)), float(m.group(2))]
                addr_match = re.search(r"Адрес\s*\n([^\n]+)", body)
                address_text = addr_match.group(1).strip() if addr_match else ""
                clean_title = re.sub(r"\s*[—–-]\s*Яндекс\s*Карты.*$", "", title).strip()
                name = clean_title.split(",")[0].strip() if clean_title else query
                result = {
                    "status": "done",
                    "query": query, "name": name, "title": clean_title, "address_text": address_text,
                    "map_center": map_center, "url": url[:800], "error": None,
                }
            print(json.dumps(result, ensure_ascii=False))
    except Exception as exc:
        try:
            print(json.dumps({"status": "error", "error": str(exc)[:300]}, ensure_ascii=False))
        except Exception:
            pass
    # Playwright/Edge sometimes lingers on Windows after the request is done.
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
