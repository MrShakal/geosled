"""Local OCR for scene text.

RapidOCR (PP-OCRv5 Cyrillic) finds large stylised signs in photos. Tesseract
(best LSTM models for Russian/English) is kept as a second opinion for clean
text, extra small print, and the other OCR language presets. Overlapping lines
are reconciled using bounding boxes, so the result is one readable list rather
than two competing dumps.
"""
from __future__ import annotations

import csv
import io
import os
import re
import subprocess
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps

from . import config
from .util import clean_text, now_iso

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ENGINE_LABEL = "RapidOCR PP-OCRv5 + Tesseract"


class OcrError(RuntimeError):
    pass


def tesseract_info() -> dict:
    exe = config.find_tesseract()
    if not exe:
        return {"available": False, "version": None, "path": None,
                "message": "Tesseract не найден. Установите его или укажите GEOSLED_TESSERACT."}
    try:
        out = subprocess.run([str(exe), "--version"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=8,
                             creationflags=CREATE_NO_WINDOW)
        first = (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr) else ""
        return {"available": True, "version": clean_text(first, 160), "path": str(exe), "message": ""}
    except Exception as exc:
        return {"available": False, "version": None, "path": str(exe),
                "message": f"Tesseract не запускается: {exc}"}


@lru_cache(maxsize=1)
def rapidocr_info() -> dict:
    try:
        import rapidocr_onnxruntime

        model_ok = config.RAPID_CYRILLIC_MODEL.is_file() and config.RAPID_CYRILLIC_DICT.is_file()
        return {
            "available": True, "version": getattr(rapidocr_onnxruntime, "__version__", "unknown"),
            "cyrillic_model": model_ok,
            "message": "" if model_ok else "Cyrillic-модель RapidOCR не найдена — будет использован Tesseract.",
        }
    except Exception as exc:
        return {"available": False, "version": None, "cyrillic_model": False,
                "message": f"RapidOCR не установлен: {exc}"}


# ---------------------------------------------------------------------------
# Shared RapidOCR engines
# ---------------------------------------------------------------------------

_rapid_engines: dict[str, object] = {}
_rapid_engine_lock = threading.Lock()
_rapid_ops_lock = threading.Lock()


def _rapid_kind(lang: str) -> str | None:
    parts = set((lang or "rus+eng").split("+"))
    if parts & {"rus", "ukr", "bel", "kaz", "kir"}:
        return "cyrillic"
    if "eng" in parts:
        return "default"
    return None


def _get_rapid_engine(kind: str):
    if kind in _rapid_engines:
        return _rapid_engines[kind]
    with _rapid_engine_lock:
        if kind in _rapid_engines:
            return _rapid_engines[kind]
        engine = None
        try:
            if not rapidocr_info().get("available"):
                _rapid_engines[kind] = None
                return None
            from rapidocr_onnxruntime import RapidOCR

            if kind == "cyrillic" and config.RAPID_CYRILLIC_MODEL.is_file() and config.RAPID_CYRILLIC_DICT.is_file():
                engine = RapidOCR(
                    rec_model_path=str(config.RAPID_CYRILLIC_MODEL),
                    rec_keys_path=str(config.RAPID_CYRILLIC_DICT),
                    rec_batch_num=6,
                )
            elif kind == "default":
                engine = RapidOCR(rec_batch_num=6)
        except Exception:
            engine = None
        _rapid_engines[kind] = engine
        return engine


# ---------------------------------------------------------------------------
# Word spacing helpers for tight sign typography
# ---------------------------------------------------------------------------

_morph = None
_morph_checked = False


def _get_morph():
    global _morph, _morph_checked
    if _morph_checked:
        return _morph
    _morph_checked = True
    try:
        import pymorphy3

        _morph = pymorphy3.MorphAnalyzer()
    except Exception:
        _morph = None
    return _morph


@lru_cache(maxsize=30000)
def _is_known_word(word: str) -> bool:
    morph = _get_morph()
    if morph is None:
        return True
    try:
        return bool(morph.word_is_known(word))
    except Exception:
        return True


@lru_cache(maxsize=4000)
def _split_cyrillic_word(word: str) -> tuple[str, ...] | None:
    """Split a glued Cyrillic word into the fewest dictionary words (2–4)."""
    if not re.fullmatch(r"[А-Яа-яЁё]{8,30}", word):
        return None
    low = word.lower()
    if _is_known_word(low):
        return None
    n = len(low)
    sys_limit = 2**31
    best: list[tuple[str, ...] | None] = [None] * (n + 1)
    best[0] = ()
    for i in range(n):
        if best[i] is None:
            continue
        for j in range(i + 3, min(n, i + 24) + 1):
            if _is_known_word(low[i:j]):
                cand = best[i] + (low[i:j],)
                if len(cand) <= 4 and (best[j] is None or len(cand) < len(best[j])):
                    best[j] = cand
    result = best[n]
    if result and 2 <= len(result) <= 4:
        return result
    return None


def _respace_text(text: str) -> str:
    """Turn RapidOCR's glued sign text into readable spaced words."""
    text = clean_text(text)
    # «БАР24ЧАСА» → «БАР 24 ЧАСА»
    text = re.sub(r"(?<=[A-Za-zА-Яа-яЁё])(?=\d)|(?<=\d)(?=[A-Za-zА-Яа-яЁё])", " ", text)
    if _get_morph() is None:
        return text
    out = []
    for token in text.split(" "):
        m = re.search(r"[А-Яа-яЁё]{8,30}", token)
        if not m:
            out.append(token)
            continue
        core = m.group(0)
        parts = _split_cyrillic_word(core.lower())
        if parts:
            if core.isupper():
                parts = tuple(p.upper() for p in parts)
            elif core.istitle():
                parts = tuple(p.capitalize() for p in parts)
            token = token[:m.start()] + " ".join(parts) + token[m.end():]
        out.append(token)
    return clean_text(" ".join(out))


_LATIN_LOOKALIKES = str.maketrans({
    "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К", "M": "М",
    "O": "О", "P": "Р", "T": "Т", "X": "Х", "W": "Ш", "Y": "У",
})


def _fix_lookalike(text: str) -> str:
    """Fix all-caps Latin lookalikes that are unambiguous Russian dictionary words.

    Examples from real scene signs: BKYC → ВКУС, HAW → НАШ. Only tokens that
    contain W or Y and convert fully to a known Cyrillic word are touched, so
    brands such as HAVAL, BAR, LADA stay intact.
    """
    if _get_morph() is None:
        return text
    out = []
    for token in text.split(" "):
        if (len(token) >= 3 and token.isascii() and token.isalpha() and token.isupper()
                and ("W" in token or "Y" in token)
                and all(ord(ch) in _LATIN_LOOKALIKES for ch in token)):
            mapped = token.translate(_LATIN_LOOKALIKES)
            if _is_known_word(mapped.lower()):
                token = mapped
        out.append(token)
    return " ".join(out)


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def _norm_box(box: list[int] | tuple[float, ...], width: int, height: int) -> tuple[float, float, float, float]:
    return (box[0] / width, box[1] / height, (box[0] + box[2]) / width, (box[1] + box[3]) / height)


def _too_short(text: str) -> bool:
    compact = re.sub(r"[^0-9A-Za-zА-Яа-яЁё]", "", text or "")
    return len(compact) < 2 or (len(compact) == 2 and not compact.isdigit())


def _iou(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    aa = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    ab = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return inter / max(1e-9, aa + ab - inter)


def _inter_ratio(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Intersection over area of b."""
    inter = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area_b = max(1e-9, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / area_b


# ---------------------------------------------------------------------------
# RapidOCR
# ---------------------------------------------------------------------------

def _run_rapid(image_path: Path, lang: str) -> tuple[list[dict], str | None]:
    kind = _rapid_kind(lang)
    if kind is None:
        return [], None
    engine = _get_rapid_engine(kind)
    if engine is None:
        return [], None
    try:
        with _rapid_ops_lock:
            result, _ = engine(str(image_path))
    except Exception:
        return [], None
    if not result:
        return [], kind
    try:
        with Image.open(image_path) as im:
            width, height = im.size
    except Exception:
        return [], kind
    out = []
    for item in result:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        quad, raw_text, raw_score = item[0], item[1], item[2]
        try:
            score = float(raw_score)
            xs = [float(pt[0]) for pt in quad]
            ys = [float(pt[1]) for pt in quad]
        except Exception:
            continue
        text = _respace_text(str(raw_text or ""))
        if kind == "cyrillic":
            text = _fix_lookalike(text)
        if not text or score < 0.58 or _too_short(text):
            continue
        x0, y0, x1, y1 = max(0, min(xs)), max(0, min(ys)), min(width, max(xs)), min(height, max(ys))
        box = [int(round(x0)), int(round(y0)), int(round(x1 - x0)), int(round(y1 - y0))]
        out.append({
            "text": text, "conf": round(max(0.0, min(100.0, score * 100.0)), 1), "box": box,
            "norm": _norm_box(box, width, height), "engine": "RapidOCR", "words": [],
        })
    return out, kind


# ---------------------------------------------------------------------------
# Tesseract
# ---------------------------------------------------------------------------

def _tessdata_for(lang: str) -> Path:
    parts = set(str(lang or "").split("+"))
    if parts <= {"rus", "eng"} and config.TESSDATA_BEST_DIR.is_dir():
        if all((config.TESSDATA_BEST_DIR / f"{p}.traineddata").is_file() for p in parts):
            return config.TESSDATA_BEST_DIR
    return config.TESSDATA_DIR


def _run_tesseract(image_path: Path, psm: int, lang: str, tessdata_dir: Path | None = None) -> tuple[list[dict], str]:
    exe = config.find_tesseract()
    if not exe:
        raise OcrError("Tesseract не найден. OCR недоступен.")
    tessdata_dir = Path(tessdata_dir or _tessdata_for(lang))
    cmd = [str(exe), str(image_path), "stdout", "-l", lang, "--psm", str(psm)]
    if tessdata_dir.is_dir():
        cmd += ["--tessdata-dir", str(tessdata_dir)]
    cmd += ["-c", "tessedit_create_tsv=1"]
    env = dict(os.environ)
    env["OMP_THREAD_LIMIT"] = "2"
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=75, env=env,
                                creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise OcrError("Tesseract не успел обработать изображение за 75 секунд.") from exc
    except OSError as exc:
        raise OcrError(f"Не удалось запустить Tesseract: {exc}") from exc
    if result.returncode != 0 and not result.stdout.strip():
        raise OcrError(clean_text(result.stderr or "Tesseract завершился с ошибкой.", 300))
    return _parse_tsv(result.stdout), (result.stderr or "")


def _parse_tsv(tsv: str) -> list[dict]:
    reader = csv.reader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    next(reader, None)
    lines: dict[tuple, dict] = {}
    for row in reader:
        if len(row) < 12:
            continue
        try:
            level = int(row[0]); conf = float(row[10])
        except ValueError:
            continue
        text = (row[11] or "").strip()
        if level != 5 or not text or conf < 0:
            continue
        key = (row[1], row[2], row[3], row[4], row[5])
        try:
            left, top, width, height = int(row[6]), int(row[7]), int(row[8]), int(row[9])
        except ValueError:
            continue
        item = lines.setdefault(key, {"words": [], "left": left, "top": top,
                                      "right": left + width, "bottom": top + height})
        item["words"].append({"text": text, "conf": round(max(0.0, min(100.0, conf)), 1),
                              "box": [left, top, width, height]})
        item["left"] = min(item["left"], left); item["top"] = min(item["top"], top)
        item["right"] = max(item["right"], left + width); item["bottom"] = max(item["bottom"], top + height)
    out = []
    for item in lines.values():
        words = item["words"]
        text = clean_text(" ".join(w["text"] for w in words), 500)
        if not re.search(r"[A-Za-zА-Яа-яЁё0-9]{2,}", text):
            continue
        chars = sum(len(w["text"]) for w in words) or 1
        avg_conf = sum(w["conf"] * len(w["text"]) for w in words) / chars
        if avg_conf < 28:
            continue
        out.append({
            "text": text, "conf": round(avg_conf, 1),
            "box": [item["left"], item["top"], item["right"] - item["left"], item["bottom"] - item["top"]],
            "words": words, "score": round(sum(len(w["text"]) * (w["conf"] / 100.0) for w in words if w["conf"] >= 35), 1),
        })
    out.sort(key=lambda ln: (ln["box"][1] + ln["box"][3] / 2, ln["box"][0]))
    return _merge_visual_rows(out)


def _merge_visual_rows(lines: list[dict]) -> list[dict]:
    if len(lines) <= 1:
        return lines
    rows: list[dict] = []
    for line in lines:
        left, top, width, height = line["box"]
        right, bottom = left + width, top + height
        row = rows[-1] if rows else None
        if row is not None:
            overlap = min(bottom, row["bottom"]) - max(top, row["top"])
            shorter = max(1, min(height, row["bottom"] - row["top"]))
            if overlap / shorter >= 0.38:
                row["items"].append(line); row["left"] = min(row["left"], left); row["top"] = min(row["top"], top)
                row["right"] = max(row["right"], right); row["bottom"] = max(row["bottom"], bottom)
                continue
        rows.append({"items": [line], "left": left, "top": top, "right": right, "bottom": bottom})
    merged = []
    for row in rows:
        items = sorted(row["items"], key=lambda item: item["box"][0])
        if len(items) == 1:
            merged.append(items[0]); continue
        words = [w for item in items for w in item.get("words", [])]
        text = clean_text(" ".join(item["text"] for item in items), 500)
        total_chars = sum(len(item["text"]) for item in items) or 1
        conf = sum(item["conf"] * len(item["text"]) for item in items) / total_chars
        merged.append({"text": text, "conf": round(conf, 1),
                       "box": [row["left"], row["top"], row["right"] - row["left"], row["bottom"] - row["top"]],
                       "words": words, "score": round(sum(item.get("score", 0) for item in items), 1)})
    merged.sort(key=lambda item: (item["box"][1], item["box"][0]))
    return merged


def _prepare_tess_image(preview_path: Path, out_path: Path) -> tuple[int, int]:
    with Image.open(preview_path) as src:
        im = ImageOps.exif_transpose(src).convert("RGB")
        max_side = max(im.size)
        scale = 1.0
        if max_side > 2600:
            scale = 2600 / max_side
        elif max_side < 2000:
            scale = min(2.5, 2000 / max_side)
        if abs(scale - 1.0) > 0.01:
            im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.Resampling.LANCZOS)
        im.save(out_path, "PNG")
        return im.size


# ---------------------------------------------------------------------------
# Merging two OCR engines
# ---------------------------------------------------------------------------

def _cyrillic_count(text: str) -> int:
    return len(re.findall(r"[А-Яа-яЁё]", text))


def _merge_engine_lines(rapid: list[dict], tess: list[dict], lang: str) -> list[dict]:
    """Prefer a Tesseract reading only when it covers the same line well."""
    rows = list(rapid)
    used_tess: set[int] = set()
    wants_cyr = bool(set(lang.split("+")) & {"rus", "ukr", "bel", "kaz", "kir"})
    for r in rows:
        best = None
        for i, t in enumerate(tess):
            if i in used_tess or not t.get("norm"):
                continue
            iou = _iou(r["norm"], t["norm"])
            if iou > (best[0] if best else 0):
                best = (iou, i)
        if not best or best[0] < 0.30:
            continue
        iou, i = best
        alt = tess[i]
        used_tess.add(i)
        alt_text = alt["text"].strip()
        if not alt_text or alt.get("conf", 0) < 45:
            continue
        if _too_short(alt_text):
            continue
        improve = False
        # Tesseract often restores spaces and Cyrillic letters lost by the
        # Cyrillic scene model (BAW → ВАШ, BKyC → ВКУС).
        if wants_cyr and _cyrillic_count(alt_text) > _cyrillic_count(r["text"]):
            improve = True
        if (" " in alt_text) and (" " not in r["text"]) and alt.get("conf", 0) >= 60:
            improve = True
        if alt.get("conf", 0) > r["conf"] + 14 and len(alt_text) >= max(2, len(r["text"]) - 2):
            improve = True
        if improve:
            r["text"] = _respace_text(alt_text)
            r["conf"] = round(max(r["conf"], alt.get("conf", r["conf"])), 1)
            r["engine"] = "RapidOCR + Tesseract"
    for i, t in enumerate(tess):
        if i in used_tess or not t.get("norm") or t.get("conf", 0) < 68:
            continue
        # Never append a line that substantially overlaps any chosen line.
        if any(_inter_ratio(t["norm"], r["norm"]) > 0.22 or _iou(t["norm"], r["norm"]) > 0.12 for r in rows):
            continue
        # Reject obvious layout noise.
        text = _respace_text(t["text"])
        if _too_short(text):
            continue
        rows.append({**t, "text": text, "engine": "Tesseract"})
    rows.sort(key=lambda r: (r["box"][1] + r["box"][3] / 2, r["box"][0]))
    return rows


def _recognize(image_path: Path, lang: str, crop_mode: bool = False) -> tuple[list[dict], list[str]]:
    """Run both engines on one image, returning lines and engine names."""
    tess = config.find_tesseract() is not None
    rapid_lines, rapid_kind = _run_rapid(image_path, lang)
    tess_lines: list[dict] = []
    used_engines: list[str] = []
    if rapid_lines or rapid_kind:
        used_engines.append("RapidOCR")
    if tess:
        with tempfile.TemporaryDirectory(prefix="geosled_ocr_") as td:
            tmp_img = Path(td) / "input.png"
            try:
                with Image.open(image_path) as sim:
                    preview_w, preview_h = sim.size
                tw, th = _prepare_tess_image(image_path, tmp_img)
                raw_lines, _ = _run_tesseract(tmp_img, 6 if crop_mode else 11, lang)
                for ln in raw_lines:
                    b = ln["box"]
                    tb = [b[0], b[1], b[2], b[3]]
                    norm = _norm_box(tb, tw, th)
                    ln["norm"] = norm
                    # Put Tesseract boxes into the same preview-pixel system as
                    # RapidOCR before sorting/appending.
                    ln["box"] = [int(round(norm[0] * preview_w)), int(round(norm[1] * preview_h)),
                                 int(round((norm[2] - norm[0]) * preview_w)), int(round((norm[3] - norm[1]) * preview_h))]
                tess_lines = raw_lines
                if tess_lines:
                    used_engines.append("Tesseract")
            except OcrError:
                # If Tesseract fails but RapidOCR produced text, that is still useful.
                if not rapid_lines:
                    raise
    if crop_mode and (rapid_lines or tess_lines):
        # A crop typically contains a single sign/line. RapidOCR can split one
        # line into word fragments while Tesseract reads it whole; cluster
        # overlapping boxes and take the most informative, confident reading.
        candidates = list(rapid_lines) + [t for t in tess_lines if t.get("conf", 0) >= 48 and t.get("norm")]
        lines = _merge_crop_lines(candidates)
    elif rapid_lines:
        lines = _merge_engine_lines(rapid_lines, tess_lines, lang)
    else:
        # Fallback: Tesseract-only. Keep only high-confidence lines — on scene
        # photos without detected text, Tesseract tends to hallucinate fragments.
        lines = []
        for t in tess_lines:
            if t.get("conf", 0) >= 72 and not _too_short(t.get("text") or ""):
                lines.append({
                    "text": _respace_text(t["text"]), "conf": t["conf"],
                    "box": t["box"], "norm": t.get("norm"),
                    "engine": "Tesseract", "words": t.get("words", []),
                })
            if len(lines) >= 60:
                break
        lines.sort(key=lambda r: (r["box"][1] + r["box"][3] / 2, r["box"][0]))
    for line in lines:
        line.pop("score", None)
        line.pop("norm", None)
    return lines, used_engines


def _merge_crop_lines(lines: list[dict]) -> list[dict]:
    if len(lines) <= 1:
        return lines
    n = len(lines)
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        for j in range(i + 1, n):
            if _inter_ratio(lines[i]["norm"], lines[j]["norm"]) > 0.40 or \
                    _inter_ratio(lines[j]["norm"], lines[i]["norm"]) > 0.40:
                union(i, j)
    groups: dict[int, list[dict]] = {}
    for i, line in enumerate(lines):
        groups.setdefault(find(i), []).append(line)
    out = []
    for group in groups.values():
        def rank(item: dict) -> float:
            text = item.get("text", "")
            bonus = 3.0 if item.get("engine") == "Tesseract" and " " in text else 0.0
            return item.get("conf", 0) + min(22, len(text)) * 0.8 + bonus
        out.append(max(group, key=rank))
    out.sort(key=lambda item: (item["box"][1] + item["box"][3] / 2, item["box"][0]))
    return out


# ---------------------------------------------------------------------------
# Dates / times
# ---------------------------------------------------------------------------

def extract_date_mentions(lines: list[dict]) -> list[dict]:
    mentions: list[dict] = []
    seen = set()

    def add(kind: str, raw: str, norm: str | None) -> None:
        key = (kind, raw, norm)
        if key in seen:
            return
        seen.add(key)
        mentions.append({"kind": kind, "raw": raw, "normalized": norm})

    from datetime import date

    for line in lines:
        text = line.get("text", "")
        for m in re.finditer(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})(?!\d)", text):
            a, b, y = int(m.group(1)), int(m.group(2)), m.group(3)
            if len(y) == 2:
                y = "20" + y if int(y) < 70 else "19" + y
            year = int(y)
            if year < 1900 or year > 2100:
                continue
            for d, mo in ((a, b), (b, a)):
                if 1 <= mo <= 12 and 1 <= d <= 31:
                    try:
                        add("date", m.group(0), date(year, mo, d).isoformat())
                    except ValueError:
                        continue
                    break
        for m in re.finditer(r"(?<!\d)(19\d{2}|20\d{2})[./-](\d{1,2})[./-](\d{1,2})(?!\d)", text):
            try:
                add("date", m.group(0), date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat())
            except ValueError:
                continue
        for m in re.finditer(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)", text):
            add("time", m.group(0), f"{int(m.group(1)):02d}:{m.group(2)}")
    return mentions[:24]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def analyze(job_dir: Path, original_path: Path, lang: str = "rus+eng") -> dict:
    started = time.monotonic()
    preview = job_dir / "preview.jpg"
    if not config.find_tesseract() and not rapidocr_info().get("available"):
        return {"status": "error", "error": "OCR-движки не найдены (нужен Tesseract или RapidOCR).",
                "lines": [], "words": [], "dates": [], "lang": lang, "psm": None, "duration_ms": 0,
                "engine": None, "engines": []}
    try:
        # Prefer a full-quality, EXIF-oriented copy of the original. The preview
        # is a JPEG re-encode and loses small letter shapes (ВАШ → BAW etc.).
        with tempfile.TemporaryDirectory(prefix="geosled_full_") as td:
            image_path = preview if preview.is_file() else original_path
            try:
                with Image.open(original_path) as src:
                    oriented = ImageOps.exif_transpose(src).convert("RGB")
                    if max(oriented.size) > 2600:
                        ratio = 2600 / max(oriented.size)
                        oriented = oriented.resize((max(1, int(oriented.width * ratio)),
                                                    max(1, int(oriented.height * ratio))), Image.Resampling.LANCZOS)
                    full = Path(td) / "full.png"
                    oriented.save(full, "PNG")
                    image_path = full
            except Exception:
                if not image_path.is_file():
                    raise
            lines, engines = _recognize(image_path, lang, crop_mode=False)
        words = []
        for ln in lines:
            words.append({"text": ln["text"], "conf": ln["conf"], "box": ln["box"]})
        engine_label = " + ".join(engines) if engines else "OCR"
        return {
            "status": "done", "error": None, "lang": lang, "psm": None,
            "engine": engine_label, "engines": engines,
            "lines": lines, "words": words, "dates": extract_date_mentions(lines),
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    except OcrError as exc:
        return {"status": "error", "error": str(exc), "lines": [], "words": [], "dates": [],
                "lang": lang, "psm": None, "duration_ms": int((time.monotonic() - started) * 1000),
                "engine": None, "engines": []}
    except Exception as exc:
        return {"status": "error", "error": f"Ошибка OCR: {exc}", "lines": [], "words": [], "dates": [],
                "lang": lang, "psm": None, "duration_ms": int((time.monotonic() - started) * 1000),
                "engine": None, "engines": []}


def analyze_crop(preview_path: Path, box: list[float], lang: str = "rus+eng") -> dict:
    started = time.monotonic()
    if not config.find_tesseract() and not rapidocr_info().get("available"):
        raise OcrError("OCR-движки не найдены.")
    if not (isinstance(box, (list, tuple)) and len(box) == 4):
        raise OcrError("Не задана область для распознавания.")
    x0, y0, x1, y1 = (float(v) for v in box)
    x0, x1 = sorted((max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))))
    y0, y1 = sorted((max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))))
    if x1 - x0 < 0.008 or y1 - y0 < 0.005:
        raise OcrError("Слишком маленькая область — выделите фрагмент крупнее.")
    with Image.open(preview_path) as src:
        im = src.convert("RGB")
        W, H = im.size
        px = (max(0, int(x0 * W)), max(0, int(y0 * H)), min(W, int(round(x1 * W))), min(H, int(round(y1 * H))))
        crop = im.crop(px)
        if crop.width < 3 or crop.height < 3:
            raise OcrError("Выделенная область пуста.")
        long_side = max(crop.size)
        if long_side < 1200:
            scale = min(3.0, 1400.0 / max(1, long_side))
            crop = crop.resize((max(1, int(crop.width * scale)), max(1, int(crop.height * scale))), Image.Resampling.LANCZOS)
    with tempfile.TemporaryDirectory(prefix="geosled_crop_") as td:
        tmp_img = Path(td) / "crop.png"
        crop.save(tmp_img, "PNG")
        lines, engines = _recognize(tmp_img, lang, crop_mode=True)
    return {
        "id": f"r{int(time.time() * 1000)}", "box": [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
        "created_at": now_iso(), "lang": lang, "status": "done", "error": None,
        "engine": " + ".join(engines) if engines else "OCR", "engines": engines,
        "lines": lines, "dates": extract_date_mentions(lines),
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
