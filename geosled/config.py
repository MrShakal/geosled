"""Paths and external executables used by GeoSled."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

APP_ID = "geosled"
APP_NAME = "ГеоСлед"
VERSION = "2.1.0"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT.parent.parent
OSINT_DIR = WORKSPACE / "osint"
TESSDATA_DIR = OSINT_DIR / "tessdata"
_data_env = os.environ.get("GEOSLED_DATA_DIR")
if _data_env:
    DATA_DIR = Path(_data_env).resolve()
elif (ROOT / "data").is_dir():
    DATA_DIR = (ROOT / "data").resolve()
elif (ROOT.parent / "geosled-data").is_dir():
    # Local multi-GB working data kept outside the source checkout.
    DATA_DIR = (ROOT.parent / "geosled-data").resolve()
else:
    DATA_DIR = (ROOT / "data").resolve()
JOBS_DIR = DATA_DIR / "jobs"
CACHE_DIR = DATA_DIR / "cache"
LOG_DIR = DATA_DIR / "logs"
STATIC_DIR = ROOT / "static"
TEMPLATE_DIR = ROOT / "templates"
_models_env = os.environ.get("GEOSLED_MODELS_DIR")
if _models_env:
    MODELS_DIR = Path(_models_env).resolve()
elif (ROOT / "models").is_dir():
    MODELS_DIR = (ROOT / "models").resolve()
elif (ROOT.parent / "geosled-runtime" / "models").is_dir():
    # Optional heavyweight assets kept outside the source checkout locally.
    MODELS_DIR = (ROOT.parent / "geosled-runtime" / "models").resolve()
else:
    # Fresh clone: `python tools/fetch_models.py` will populate this folder.
    MODELS_DIR = (ROOT / "models").resolve()
TESSDATA_BEST_DIR = MODELS_DIR / "tessdata_best"
RAPID_MODELS_DIR = MODELS_DIR / "rapidocr"
RAPID_CYRILLIC_MODEL = RAPID_MODELS_DIR / "cyrillic_PP-OCRv5_rec_mobile.onnx"
RAPID_CYRILLIC_DICT = RAPID_MODELS_DIR / "ppocrv5_cyrillic_dict.txt"
GAZETTEER_DIR = ROOT / "geosled" if (ROOT / "geosled" / "russia-cities.json").is_file() else MODELS_DIR

MAX_UPLOAD_BYTES = 100 * 1024 * 1024
PREVIEW_MAX_SIDE = 1800
THUMB_MAX_SIDE = 640
OCR_MAX_SIDE = 2600

TESSERACT_CANDIDATES = [
    Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
    Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
]

EDGE_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]


def _first_existing(paths: list[Path | None]) -> Path | None:
    for p in paths:
        if p and Path(p).exists():
            return Path(p)
    return None


def find_tesseract() -> Path | None:
    env = os.environ.get("GEOSLED_TESSERACT")
    which = shutil.which("tesseract")
    return _first_existing(
        [Path(env) if env else None, Path(which) if which else None, *TESSERACT_CANDIDATES]
    )


def find_node() -> Path | None:
    env = os.environ.get("GEOSLED_NODE")
    which = shutil.which("node")
    home_runtime = (
        Path.home()
        / ".dsh"
        / "dsh-runtimes"
        / "dsh-primary-runtime"
        / "dependencies"
        / "node"
        / "bin"
        / "node.exe"
    )
    return _first_existing([Path(env) if env else None, Path(which) if which else None, home_runtime])


def find_edge() -> Path | None:
    env = os.environ.get("GEOSLED_EDGE")
    which = shutil.which("msedge")
    return _first_existing(
        [Path(env) if env else None, Path(which) if which else None, *EDGE_CANDIDATES]
    )


def find_yandex_script() -> Path | None:
    env = os.environ.get("GEOSLED_YANDEX_SCRIPT")
    return _first_existing(
        [Path(env) if env else None, ROOT / "geosled" / "yandex.mjs", OSINT_DIR / "yandex.mjs"]
    )


def ensure_dirs() -> None:
    for d in (DATA_DIR, JOBS_DIR, CACHE_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)


OCR_LANGS = [
    {"code": "rus+eng", "label": "Русский + English"},
    {"code": "eng", "label": "English"},
    {"code": "ukr+eng", "label": "Українська + English"},
    {"code": "kaz+eng", "label": "Қазақша + English"},
    {"code": "deu+eng", "label": "Deutsch + English"},
    {"code": "fra+eng", "label": "Français + English"},
    {"code": "spa+eng", "label": "Español + English"},
    {"code": "tur+eng", "label": "Türkçe + English"},
    {"code": "pol+eng", "label": "Polski + English"},
]


def available_ocr_langs() -> list[dict[str, str]]:
    """Return OCR presets whose traineddata files are installed."""
    installed = set()
    if TESSDATA_DIR.is_dir():
        installed = {p.stem for p in TESSDATA_DIR.glob("*.traineddata")}
    out = []
    for item in OCR_LANGS:
        parts = item["code"].split("+")
        if all(part in installed for part in parts):
            out.append(item)
    return out or [{"code": "eng", "label": "English"}]
