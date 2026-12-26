"""Pure parser for Yandex Maps rendered search/list JSON.

The rendered page embeds a `<script type="application/json">` state with
`stack[].results.items` business cards. Individual items have an `id`, exact
display coordinates `[lon, lat]`, `title`, `address`, `fullAddress`, `categories`,
`panorama` info and more. The viewport centre (`ll`) must never be used as an
organisation coordinate.
"""
from __future__ import annotations

import html
import json
import re
from typing import Any


def _as_text(value: Any, limit: int = 260) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return ""
    text = html.unescape(str(value)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _parse_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _categories(item: dict) -> list[str]:
    out = []
    for c in item.get("categories") or []:
        if isinstance(c, dict):
            n = _as_text(c.get("name") or c.get("class") or "", 120)
            if n and n not in out:
                out.append(n)
    return out[:8]


def _item_card(item: dict) -> dict | None:
    if str(item.get("type") or "").lower() not in ("business", "org", "organization"):
        return None
    coords = item.get("coordinates")
    if not isinstance(coords, (list, tuple)) or len(coords) < 2:
        return None
    lon, lat = _parse_float(coords[0]), _parse_float(coords[1])
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    title = _as_text(item.get("title") or item.get("shortTitle") or "")
    if not title:
        return None
    address = _as_text(item.get("address") or "")
    full = _as_text(item.get("fullAddress") or "")
    # The address field is formatted street/city/region; fullAddress often has
    # the surrounding district context. Keep both: address first for parsing.
    cats = _categories(item)
    return {
        "id": str(item.get("id") or item.get("businessId") or ""),
        "type": "business", "title": title, "name": title,
        "lat": lat, "lon": lon,
        "address": address, "full_address": full,
        "categories": cats, "category": cats[0] if cats else "",
        "uri": _as_text(item.get("uri") or "", 200),
        "panorama": bool(item.get("panorama")),
        "index": item.get("index"),
        "description": _as_text(item.get("description") or "", 260),
        "rating": _parse_float(item.get("rating") or (item.get("ratingData") or {}).get("rating")),
    }


def _walk_items(obj: Any, out: list[dict]) -> None:
    if isinstance(obj, dict):
        if obj.get("type") in ("business", "org") and isinstance(obj.get("coordinates"), list):
            card = _item_card(obj)
            if card:
                out.append(card)
        for value in obj.values():
            if isinstance(value, (dict, list)):
                _walk_items(value, out)
    elif isinstance(obj, list):
        for value in obj:
            if isinstance(value, (dict, list)):
                _walk_items(value, out)


def extract_yandex_items(page_html: str, query: str, page_url: str = "",
                         limit: int = 20) -> dict:
    """Extract unique organisation/monument cards from Yandex Maps HTML."""
    scripts = re.findall(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>',
                         page_html or "", flags=re.IGNORECASE | re.DOTALL)
    cards: list[dict] = []
    geo_where = None
    for script in scripts[:4]:
        try:
            payload = json.loads(html.unescape(script))
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        for stack in payload.get("stack") or []:
            if not isinstance(stack, dict):
                continue
            results = stack.get("results")
            if not isinstance(results, dict):
                continue
            if geo_where is None and isinstance(results.get("requestGeoWhere"), dict):
                gw = results["requestGeoWhere"]
                geo_where = {"name": _as_text(gw.get("name") or gw.get("seoname") or ""),
                             "kind": _as_text(gw.get("kind") or "")}
            for item in results.get("items") or []:
                if isinstance(item, dict):
                    card = _item_card(item)
                    if card:
                        cards.append(card)
        # Some layouts keep cards in nested stacks/collections.
        if not cards:
            _walk_items(payload.get("stack") or [], cards)
    seen: dict[str, dict] = {}
    for card in cards:
        key = card["id"] or f"{card['lat']:.5f},{card['lon']:.5f}"
        if key not in seen:
            seen[key] = card
    unique = list(seen.values())[:max(1, int(limit or 20))]
    limited = "limited" in (page_html or "")[:300].lower() or not (page_html or "").strip()
    return {
        "status": "done" if unique else ("error" if limited else "empty"),
        "error": "Яндекс.Карты временно ограничили выдачу." if limited and not unique else None,
        "query": query, "source": "Яндекс.Карты · список мест", "items": unique,
        "count": len(unique), "geo_where": geo_where, "url": (page_url or "")[:800],
    }


def parse_yandex_categories(card: dict) -> list[str]:
    return [str(x) for x in (card.get("categories") or []) if x]
