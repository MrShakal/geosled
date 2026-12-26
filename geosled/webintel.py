"""Internet intelligence: Yandex reverse image search + lightweight page enrichment."""
from __future__ import annotations

import concurrent.futures
import base64
import ipaddress
import json
import os
import re
import socket
import subprocess
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests
from lxml import html as lxml_html
import sys

from . import config
from .util import clean_text, domain_of, now_iso

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".svg", ".tif", ".tiff")
TRACK_KEYS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "yclid",
              "ysclid", "fbclid", "gclid", "_openstat"}
MONTHS = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
DATE_RE = re.compile(
    r"\b(?:\d{1,2}[./]\d{1,2}[./](?:19|20)\d{2}|(?:19|20)\d{2}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{1,2}\s+(?:" + MONTHS + r")\s+(?:19|20)\d{2})\b", re.IGNORECASE
)
EXCLUDED_HOST_PARTS = (
    "googleusercontent.com", "ytimg.com", "ggpht.com", "fbcdn.net", "cdninstagram.com",
    "twimg.com", "tiktokcdn.com", "vkuserphoto.ru", "userapi.com", "licdn.com",
    "pinimg.com", "yt3.ggpht.com",
)
EXCLUDED_HOSTS = {"embed.pixiv.net", "i.pinimg.com", "pbs.twimg.com"}

NAV_LINES = {
    "войти", "поиск", "алиса ai", "картинки", "видео", "товары", "финансы", "квартиры",
    "переводчик", "все", "умная камера", "похожие", "сайты", "больше похожих", "смотреть все",
    "обратная связь", "справка", "настройки", "смотреть все размеры", "источники",
}


class ReverseError(RuntimeError):
    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code


def canonical_url(url: str) -> str:
    try:
        parsed = urlparse(url)
        query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                 if k.lower() not in TRACK_KEYS]
        query.sort()
        return urlunparse((parsed.scheme, parsed.netloc.lower(), parsed.path.rstrip("/"),
                           "", urlencode(query), ""))
    except Exception:
        return url


def _reasonable_url(url: str) -> bool:
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return False
        host = p.hostname.lower()
        if host == "localhost" or host.endswith(".local"):
            return False
        if host in EXCLUDED_HOSTS or any(part in host for part in EXCLUDED_HOST_PARTS):
            return False
        if any(host == x or host.endswith("." + x) for x in
               ("yandex.ru", "yandex.com", "yandex.net", "ya.ru", "yastatic.net", "yimg.com")):
            return False
        if p.path.lower().endswith(IMAGE_EXTENSIONS):
            return False
        return True
    except Exception:
        return False


def parse_tags(raw_text: str) -> list[str]:
    lines = [clean_text(x, 180) for x in (raw_text or "").splitlines()]
    lines = [x for x in lines if x]
    tags: list[str] = []
    starts = ("кажется, на изображении", "на изображении, вероятно", "возможно, на фото")
    start = next((i for i, x in enumerate(lines) if x.lower() in starts), None)
    if start is None:
        return []
    stops = ("похожие", "сайты", "в других размерах", "показать все размеры", "больше похожих")
    for line in lines[start + 1:]:
        low = line.lower()
        if low in stops or low.startswith("в других размерах") or low.startswith("показать все"):
            break
        if len(line) < 2 or len(line) > 90 or low in NAV_LINES or re.fullmatch(r"[\d\s×x]+", low):
            continue
        if line not in tags:
            tags.append(line)
        if len(tags) >= 12:
            break
    return tags


def _extract_dates(*texts: str) -> list[str]:
    found: list[str] = []
    for text in texts:
        if not text:
            continue
        for m in DATE_RE.finditer(str(text)):
            raw = clean_text(m.group(0))
            if raw not in found:
                found.append(raw)
            if len(found) >= 8:
                return found
    return found


def _iso_date_to_display(value: str) -> str:
    m = re.match(r"^((?:19|20)\d{2})-(\d{2})-(\d{2})", value)
    if m:
        return f"{m.group(3)}.{m.group(2)}.{m.group(1)}"
    return value


def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos[:8]:
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global:
                return False
        return True
    except Exception:
        return False


def _fetch_page(url: str, timeout: float = 7.0) -> dict:
    """Fetch public HTML metadata for a result. Never raises."""
    out: dict = {"ok": False, "title": None, "description": None, "site_name": None,
                 "published": None, "final_url": url}
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return out
        if not _public_host(parsed.hostname):
            return out
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
            "Accept-Language": "ru,en;q=0.7",
        }
        with requests.get(url, headers=headers, timeout=timeout, stream=True, allow_redirects=True) as r:
            out["final_url"] = r.url
            out["status"] = r.status_code
            if r.status_code >= 400:
                return out
            ctype = r.headers.get("Content-Type", "")
            if ctype and "html" not in ctype.lower():
                return out
            chunks = []
            total = 0
            for chunk in r.iter_content(65536):
                chunks.append(chunk)
                total += len(chunk)
                if total >= 1_800_000:
                    break
            raw = b"".join(chunks)
            encoding = r.encoding
            if not encoding or encoding.lower() == "iso-8859-1":
                m = re.search(br'charset=["\']?\s*([\w-]+)', raw[:5000], re.I)
                if m:
                    encoding = m.group(1).decode("ascii", "ignore")
                else:
                    encoding = "utf-8"
        text = raw.decode(encoding, "replace")
        doc = lxml_html.fromstring(text)

        def meta_value(*keys: str) -> str | None:
            wanted = {k.lower() for k in keys}
            for el in doc.xpath("//meta"):
                key = (el.get("property") or el.get("name") or el.get("itemprop") or "").lower()
                if key in wanted and el.get("content"):
                    val = clean_text(el.get("content"), 500)
                    if val:
                        return val
            return None

        title_candidates = [clean_text(x, 400) for x in doc.xpath("//title/text()")]
        out["title"] = meta_value("og:title", "twitter:title") or (title_candidates[0] if title_candidates else None)
        out["description"] = meta_value("og:description", "description", "twitter:description")
        out["site_name"] = meta_value("og:site_name", "application-name")
        published = meta_value("article:published_time", "datepublished", "publish-date", "date",
                               "dc.date.issued", "parsely-pub-date", "pubdate")
        # JSON-LD often has cleaner publication dates.
        if not published:
            for script in doc.xpath('//script[@type="application/ld+json"]/text()')[:10]:
                try:
                    data = json.loads(script.strip())
                except Exception:
                    continue
                stack = [data]
                while stack and not published:
                    cur = stack.pop()
                    if isinstance(cur, dict):
                        if isinstance(cur.get("datePublished"), str):
                            published = clean_text(cur["datePublished"], 80)
                            break
                        stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
                    elif isinstance(cur, list):
                        stack.extend(v for v in cur if isinstance(v, (dict, list)))
        out["published"] = published
        out["ok"] = True
    except Exception:
        return out
    return out


def _parse_json_dates(raw_json_path: Path) -> list[dict]:
    try:
        raw = json.loads(raw_json_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    items = raw if isinstance(raw, list) else raw.get("links", []) if isinstance(raw, dict) else []
    cleaned = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        title = clean_text(item.get("title") or "", 250)
        if not _reasonable_url(url):
            continue
        if re.fullmatch(r"\d{2,5}\s*[×x]\s*\d{2,5}", title, re.IGNORECASE):
            # Directly linked image, even when its URL has no image extension.
            continue
        canon = canonical_url(url)
        if canon in seen:
            continue
        seen.add(canon)
        cleaned.append({"url": url, "title": title, "domain": domain_of(url)})
    return cleaned[:12]


def _enrich(items: list[dict]) -> list[dict]:
    def enrich_one(item: dict) -> dict:
        page = _fetch_page(item["url"])
        title = item["title"]
        if not title or len(title) < 8 or title.lower() == item.get("domain", "").lower():
            title = page.get("title") or title
        description = page.get("description") or ""
        published = page.get("published")
        dates = _extract_dates(title, description, item["title"])
        if published:
            m = re.match(r"^((?:19|20)\d{2}-\d{2}-\d{2})", published)
            shown = _iso_date_to_display(m.group(1) if m else published)
            if shown not in dates:
                dates.insert(0, shown)
            published = shown if m else published
        return {
            **item,
            "title": clean_text(title, 360),
            "description": clean_text(description, 600),
            "site_name": page.get("site_name"),
            "published": published,
            "dates": dates[:8],
            "canonical_url": canonical_url(item["url"]),
            "fetched": bool(page.get("ok")),
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(enrich_one, item) for item in items[:10]]
        out = []
        for f in futures:
            try:
                out.append(f.result(timeout=18))
            except Exception:
                continue
    return out


def run_yandex_reverse(job_dir: Path, image_path: Path, timeout: int = 190) -> dict:
    """Run the existing, tested Yandex Smart Camera automation and parse its artifacts."""
    started = time.monotonic()
    node = config.find_node()
    edge = config.find_edge()
    script = config.find_yandex_script()
    if not node:
        raise ReverseError("Не найден Node.js. Обратный поиск недоступен.", "missing_node")
    if not edge:
        raise ReverseError("Не найден Microsoft Edge. Обратный поиск недоступен.", "missing_edge")
    if not script or not script.exists():
        raise ReverseError("Не найден скрипт обратного поиска yandex.mjs.", "missing_script")
    out_base = job_dir / "yandex"
    for suffix in (".json", ".txt", ".png"):
        try:
            (job_dir / ("yandex" + suffix)).unlink(missing_ok=True)
        except OSError:
            pass
    cmd = [str(node), str(script), str(image_path), str(out_base)]
    creationflags = CREATE_NO_WINDOW
    proc = subprocess.Popen(cmd, cwd=str(job_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", creationflags=creationflags)
    timed_out = False
    stdout, stderr = "", ""
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                           timeout=15, creationflags=creationflags)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except Exception:
            stdout, stderr = "", ""

    # The browser profile is temporary even if the Node cleanup never ran.
    for leftover in job_dir.glob("prof_y_*"):
        try:
            import shutil
            shutil.rmtree(leftover, ignore_errors=True)
        except Exception:
            pass

    txt_path, json_path, png_path = job_dir / "yandex.txt", job_dir / "yandex.json", job_dir / "yandex.png"
    raw_text = txt_path.read_text(encoding="utf-8", errors="replace") if txt_path.exists() else ""
    if timed_out:
        raise ReverseError("Яндекс не ответил за отведённое время. Попробуйте повторить поиск позже.", "timeout")
    low = raw_text.lower()
    if any(x in low for x in ("подтвердите, что вы не робот", "я не робот", "введите код с картинки",
                              "необычный трафик")) or ("captcha" in low and "картинки" in low):
        raise ReverseError("Яндекс запросил проверку «я не робот». Автоматический поиск сейчас недоступен — "
                           "можно открыть Яндекс.Картинки вручную и загрузить фото там.", "captcha")
    if not raw_text.strip() or not json_path.exists():
        detail = clean_text(stderr or stdout, 400)
        if "file input not found" in detail.lower():
            msg = "Страница Яндекса не открылась в ожидаемом виде. Сервис мог изменить интерфейс или временно не работать."
        else:
            msg = "Обратный поиск не дал результата." + (f" Детали: {detail}" if detail else "")
        raise ReverseError(msg, "failed")
    tags = parse_tags(raw_text)
    items = _parse_json_dates(json_path)
    results = _enrich(items) if items else []
    duration_ms = int((time.monotonic() - started) * 1000)
    return {
        "status": "done",
        "error": None,
        "error_code": None,
        "tags": tags,
        "results": results,
        "raw_text": raw_text,
        "raw_links_count": len(items),
        "has_screenshot": png_path.exists(),
        "searched_at": now_iso(),
        "duration_ms": duration_ms,
    }


# ---------------------------------------------------------------------------
# Bing Visual Search
# ---------------------------------------------------------------------------

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36")


def _decode_bing_result_url(href: str) -> str:
    """Bing wraps organic links in /ck/a?…&u=a1<base64 URL>."""
    try:
        parsed = urlparse(href)
        if "bing.com" in (parsed.hostname or "") and parsed.path.startswith("/ck/"):
            values = parse_qs(parsed.query).get("u") or []
            if values:
                val = values[0]
                if val.startswith("a1"):
                    val = val[2:]
                val += "=" * (-len(val) % 4)
                decoded = base64.urlsafe_b64decode(val).decode("utf-8", "replace")
                if decoded.startswith("http"):
                    return decoded
        return href
    except Exception:
        return href


def _visible_text(doc) -> str:
    for bad in doc.xpath("//script|//style|//noscript|//template"):
        bad.drop_tree()
    return "\n".join(clean_text(x) for x in doc.xpath("//body//text()") if clean_text(x))[:30000]


def run_bing_reverse(image_path: Path, timeout: int = 60) -> dict:
    """Upload an image to Bing Visual Search and parse the server-rendered page.

    Bing's endpoint redirects to a normal search page whose HTML already
    contains the organic results. We deliberately parse that response instead
    of loading the page in an automation browser, which Bing often challenges.
    """
    started = time.monotonic()
    s = requests.Session()
    s.headers.update({
        "User-Agent": BROWSER_UA,
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
    })
    try:
        image_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        r = s.post(
            "https://www.bing.com/images/search?view=detailv2&iss=sbiupload",
            files={"cbir": (None, "sbi"), "imageBin": (None, image_b64)},
            timeout=35,
        )
    except requests.RequestException as exc:
        raise ReverseError("Bing не ответил. Проверьте подключение к интернету.", "network") from exc
    if r.status_code >= 400:
        raise ReverseError(f"Bing вернул ошибку {r.status_code}. Попробуйте позже.", "http")
    try:
        doc = lxml_html.fromstring(r.text)
    except Exception as exc:
        raise ReverseError("Bing вернул неожиданную страницу.", "parse") from exc
    visible = _visible_text(doc)
    low = visible.lower()
    if ("решите испытание" in low or "verify you are human" in low or
            ("captcha" in low and "b_algo" not in r.text)):
        raise ReverseError("Bing запросил проверку «я не робот». Повторите позже или откройте Bing в браузере.", "captcha")
    query = ""
    try:
        q_values = parse_qs(urlparse(r.url).query).get("q") or []
        query = clean_text(q_values[0] if q_values else "", 160)
    except Exception:
        pass
    if not query:
        m = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.I | re.S)
        if m:
            query = clean_text(re.sub(r"<[^>]+>", " ", m.group(1)), 160)
            query = re.sub(r"\s*[-—|]\s*(Поиск|Search).*$", "", query, flags=re.I).strip()
    results: list[dict] = []
    seen: set[str] = set()
    for li in doc.xpath('//li[contains(@class,"b_algo")]')[:12]:
        anchors = li.xpath(".//h2//a[@href]")
        if not anchors:
            continue
        a = anchors[0]
        url = _decode_bing_result_url(a.get("href") or "")
        url = url.replace("&amp;", "&")
        title = clean_text(a.text_content(), 360)
        if not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        snippet = ""
        for p in li.xpath('.//div[contains(@class,"b_caption")]//p | .//p[contains(@class,"b_lineclamp")] | .//p'):
            text = clean_text(p.text_content())
            if text:
                snippet = text
                break
        results.append({
            "url": url, "title": title, "domain": domain_of(url), "description": snippet,
            "dates": _extract_dates(title, snippet),
        })
    # Bing sometimes returns a hidden block of unrelated results from another
    # market. Keep only pages that share a meaningful word with the query Bing
    # itself derived from the picture; an honest empty list is better than
    # unrelated Chinese pages under a Russian query.
    if query and results:
        stop = {"для", "или", "как", "что", "это", "the", "and", "with", "для"}
        qwords = [w for w in re.findall(r"[0-9A-Za-zА-Яа-яЁё]{3,}", query.lower()) if w not in stop]
        strong_words = [w for w in qwords if len(w) >= 5] or qwords
        def relevant(result: dict) -> bool:
            hay = (str(result.get("title") or "") + " " + str(result.get("description") or "")).lower()
            return any(w in hay or (len(w) >= 6 and w[:5] in hay) for w in strong_words)
        results = [r for r in results if relevant(r)]
    if results:
        results = _enrich(results[:8])
    tags = [query] if query and len(query) >= 2 else []
    return {
        "status": "done", "error": None, "error_code": None, "tags": tags, "results": results,
        "raw_text": visible, "raw_links_count": len(results), "has_screenshot": False,
        "query": query, "searched_at": now_iso(), "duration_ms": int((time.monotonic() - started) * 1000),
    }


# ---------------------------------------------------------------------------
# Google Lens
# ---------------------------------------------------------------------------

def _google_headers() -> dict:
    return {
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "accept-language": "en-US,en;q=0.9", "cache-control": "no-cache", "pragma": "no-cache",
        "referer": "https://www.google.com/",
        "sec-ch-ua": '"Google Chrome";v="125", "Chromium";v="125", "Not.A/Brand";v="24"',
        "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "document", "sec-fetch-mode": "navigate", "sec-fetch-site": "same-site",
        "sec-fetch-user": "?1", "upgrade-insecure-requests": "1",
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    }


def _google_blocked(url: str, html: str) -> bool:
    low = (html or "").lower(); u = str(url or "").lower()
    return ("/sorry/" in u or "unusual traffic" in low or "подозрительный трафик" in low
            or "/httpservice/retry/enablejs" in low or "emsg=sg_rel" in low
            or "if you're having trouble accessing google search" in low
            or "please click here if you are not redirected" in low)


def parse_google_lens_html(html: str, base_url: str = "https://www.google.com") -> tuple[list[dict], str]:
    """Parse server-rendered Google Lens exact-match results (when Google gives HTML)."""
    raw = html or ""
    try:
        doc = lxml_html.fromstring(raw)
    except Exception:
        return [], ""
    visible = " ".join(doc.text_content().split())[:30000]
    results, seen = [], set()
    for a in doc.xpath('//div[@id="rso"]//a[@href]'):
        href = (a.get("href") or "").strip()
        if not href or href.startswith("javascript:"):
            continue
        href = urljoin(base_url, href)
        host = (urlparse(href).hostname or "").lower()
        if not href.startswith("http") or not host or "google." in host or host.endswith("gstatic.com"):
            continue
        if any(part in host for part in EXCLUDED_HOST_PARTS) or host in EXCLUDED_HOSTS:
            continue
        # Google result cards carry the title in .ZhosBf (new layout); fallback to anchor text.
        title_nodes = a.xpath('.//*[contains(@class,"ZhosBf")]')
        title = " ".join((title_nodes[0].text_content() if title_nodes else a.text_content()).split())
        if len(title) < 4:
            continue
        canonical = href.split("#")[0]
        if canonical in seen:
            continue
        seen.add(canonical)
        results.append({"title": clean_text(title, 420), "url": href, "domain": domain_of(href),
                        "description": ""})
        if len(results) >= 24:
            break
    return results, visible


def run_google_reverse(image_path: Path, timeout: int = 70) -> dict:
    """Google Lens: upload → exact-match HTML → parse; blocked page → manual link.

    Google actively gates Lens/Search for datacenter and repeated automated
    traffic.  We first try HTTP/2 with realistic headers (directly or through
    GEOSLED_GOOGLE_PROXY). If Google returns its JS/captcha interstitial, we
    still return the fresh one-time Lens URL instead of an error: the UI can
    open it in the user's normal browser.
    """
    started = time.monotonic()
    try:
        import httpx
    except Exception as exc:
        raise ReverseError("Google Lens требует пакет httpx[http2] из requirements.txt.", "missing_dependency") from exc
    proxy = (os.environ.get("GEOSLED_GOOGLE_PROXY") or "").strip() or None
    timeout_cfg = httpx.Timeout(min(float(timeout), 45.0), connect=12.0)
    last_exc = None
    with_client = None
    try:
        with_client = httpx.Client(headers=_google_headers(), timeout=timeout_cfg, http2=True, proxy=proxy)
        client = with_client
        response = None
        for attempt in range(2):
            try:
                response = client.post(
                    "https://lens.google.com/v3/upload",
                    params={"stcs": str(int(time.time() * 1000)), "hl": "en"},
                    files={"encoded_image": (image_path.name, image_path.read_bytes(), "image/jpeg")},
                    follow_redirects=False,
                )
                break
            except Exception as exc:
                last_exc = exc
                time.sleep(0.7 if attempt == 0 else 0.1)
        if response is None:
            raise last_exc or RuntimeError("no response")
        if response.status_code >= 400:
            raise ReverseError(f"Google Lens вернул ошибку {response.status_code}. Попробуйте позже.", "http")
        location = response.headers.get("location") or ""
        # Follow relative/redirect hops until the Google Search Lens URL appears.
        hops = 0
        while location and "google.com/search" not in location and hops < 4:
            rr = client.get(urljoin("https://lens.google.com/", location), follow_redirects=False)
            location = rr.headers.get("location") or ""
            hops += 1
        if not location.startswith("http"):
            raise ReverseError("Google Lens не вернул ссылку на результаты. Попробуйте позже.", "parse")
        if "google.com/search" not in location or "vsrid" not in location:
            raise ReverseError("Google Lens не вернул идентификатор сессии результатов. Попробуйте позже.", "parse")
        # Switch to Exact match tab, then request HTML. Use duplicate-free state params.
        try:
            u = urlparse(location); q = parse_qs(u.query, keep_blank_values=True)
            for key in ("vsrid", "gsessionid", "lsessionid"):
                if q.get(key):
                    q[key] = [q[key][0]]
            q["udm"] = ["48"]; q["hl"] = ["en"]
            exact_url = urlunparse(u._replace(query=urlencode(q, doseq=True)))
            time.sleep(0.35)
            rr = client.get(exact_url, follow_redirects=True)
            html = rr.text or ""
            results, visible = parse_google_lens_html(html, "https://www.google.com")
            base = {"raw_links_count": len(results), "has_screenshot": False,
                    "result_url": exact_url, "searched_at": now_iso(),
                    "duration_ms": int((time.monotonic() - started) * 1000), "proxy": bool(proxy)}
            if results and not _google_blocked(str(rr.url), html):
                return {**base, "status": "done", "error": None, "error_code": None,
                        "tags": [], "results": results, "raw_text": visible,
                        "manual": False, "warning": None}
            blocked = _google_blocked(str(rr.url), html)
            msg = ("Google вернул страницу JavaScript/проверки трафика и не отдал результаты автоматически. "
                   "Ссылка на этот поиск готова: откройте её в обычном браузере; если появится капча — пройдите её. "
                   "Для полностью автоматического разбора задайте GEOSLED_GOOGLE_PROXY (HTTP/HTTPS-прокси с чистым IP)."
                   if blocked else
                   "Google принял снимок, но серверная выдача не содержала ссылок-результатов. Откройте ссылку в браузере.")
            return {**base, "status": "manual", "error": None, "error_code": "google_blocked" if blocked else None,
                    "tags": [], "results": [], "raw_text": msg, "manual": True, "warning": msg}
        except ReverseError:
            raise
        except Exception:
            # Upload succeeded; even if parsing failed, preserve the usable Lens URL.
            return {"status": "manual", "error": None, "error_code": "google_parse",
                    "tags": [], "results": [], "raw_text": "Google принял снимок; откройте ссылку результатов в браузере.",
                    "raw_links_count": 0, "has_screenshot": False, "result_url": location,
                    "manual": True, "searched_at": now_iso(),
                    "duration_ms": int((time.monotonic() - started) * 1000), "proxy": bool(proxy)}
    except ReverseError:
        raise
    except Exception as exc:
        detail = str(exc)[:220]
        raise ReverseError(f"Google Lens не ответил ({type(exc).__name__}: {detail}). Проверьте интернет или задайте GEOSLED_GOOGLE_PROXY.", "network") from exc
    finally:
        try:
            if with_client is not None:
                with_client.close()
        except Exception:
            pass

def run_yandex_maps_query(query: str, timeout: int = 55) -> dict:
    """Look up a venue by OCR sign text on Yandex Maps (headless Edge helper).

    Returns {status: done|empty|error, lat, lon, name, address_text, ...}.
    This is intentionally best-effort; the helper runs in a separate process
    because Playwright/Edge can linger on Windows.
    """
    started = time.monotonic()
    q = clean_text(query, 100)
    if len(q) < 3:
        return {"status": "empty", "error": "too short"}
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    cmd = [sys.executable, "-m", "geosled.poi_search", q]
    try:
        p = subprocess.Popen(cmd, cwd=str(config.ROOT), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, encoding="utf-8", errors="replace", env=env,
                             creationflags=CREATE_NO_WINDOW)
    except Exception as exc:
        return {"status": "error", "error": str(exc)[:200]}
    try:
        stdout, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, timeout=10,
                           creationflags=CREATE_NO_WINDOW)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
        try:
            stdout, _ = p.communicate(timeout=5)
        except Exception:
            stdout = ""
        return {"status": "error", "error": "Яндекс.Карты не ответили вовремя."}
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
            data["duration_ms"] = int((time.monotonic() - started) * 1000)
            return data
        except Exception:
            continue
    return {"status": "error", "error": "Яндекс.Карты вернули неожиданный ответ."}


def run_yandex_maps_list(query: str, timeout: int = 55, limit: int = 20) -> dict:
    """Search several Yandex Maps places (monuments, playgrounds, complexes).

    Reuses the hardened subprocess helper (headless Edge, timeout, no-key
    public page). Only parses real business cards embedded in the response.
    """
    q = clean_text(query, 130)
    if len(q) < 3:
        return {"status": "empty", "error": "too short", "items": []}
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    cmd = [sys.executable, "-m", "geosled.poi_search", "list:" + q]
    try:
        p = subprocess.Popen(cmd, cwd=str(config.ROOT), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, encoding="utf-8", errors="replace", env=env,
                             creationflags=CREATE_NO_WINDOW)
    except Exception as exc:
        return {"status": "error", "error": str(exc)[:200], "items": []}
    try:
        stdout, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, timeout=10,
                           creationflags=CREATE_NO_WINDOW)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
        try:
            stdout, _ = p.communicate(timeout=5)
        except Exception:
            stdout = ""
        return {"status": "error", "error": "Яндекс.Карты не ответили вовремя.", "items": []}
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
            if isinstance(data.get("items"), list):
                data["items"] = data["items"][:max(1, int(limit or 20))]
            return data
        except Exception:
            continue
    return {"status": "error", "error": "Яндекс.Карты вернули неожиданный ответ.", "items": []}
