"""Download optional local model assets for GeoSled.

The Git repository intentionally contains no binary model weights.  Run:

    python tools/fetch_models.py
    python tools/fetch_models.py --with-swin     # optional sharp upscaler

Files are verified by SHA-256.  The small Russian city gazetteer is bundled in
``geosled/`` and needs no download.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent


def _target(models_dir: Path, rel: str) -> Path:
    return models_dir / rel


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# Required for the full OCR/object experience.  If some are absent, GeoSled
# degrades gracefully (system Tesseract / no YOLO objects / no AI explanations).
ASSETS = [
    {
        "rel": "objects/yolo11n.onnx", "bytes": 10930182,
        "sha256": "634279b40c07c6391472c51ad45b81ebc48706a9a1fe72dd3396322acd0c053b",
        "url": "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx",
        "license": "Ultralytics YOLO11n — AGPL-3.0 or Enterprise licence; not covered by the MIT licence of GeoSled.",
    },
    {
        "rel": "rapidocr/cyrillic_PP-OCRv5_rec_mobile.onnx", "bytes": 8074092,
        "sha256": "90f761b4bfcce0c8c561c0cb5c887b0971d3ec01c32164bdf7374a35b0982711",
        "url": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/cyrillic_PP-OCRv5_rec_mobile.onnx",
        "license": "RapidOCR / PaddleOCR PP-OCRv5 Cyrillic recognition model — see RapidAI/RapidOCR and PaddlePaddle/PaddleOCR licences.",
    },
    {
        "rel": "rapidocr/ppocrv5_cyrillic_dict.txt", "bytes": 2781,
        "sha256": "db40aa52ceb112055be80c694afdf655d5d2c4f7873704524cc16a447ca913ba",
        "url": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/paddle/PP-OCRv5/rec/cyrillic_PP-OCRv5_rec_mobile/ppocrv5_cyrillic_dict.txt",
        "license": "RapidOCR / PaddleOCR dictionary.",
    },
    {
        "rel": "tessdata_best/rus.traineddata", "bytes": 15301764,
        "sha256": "b617eb6830ffabaaa795dd87ea7fd251adfe9cf0efe05eb9a2e8128b7728d6b6",
        "url": "https://github.com/tesseract-ocr/tessdata_best/raw/main/rus.traineddata",
        "license": "tessdata_best (Tesseract OCR) — Apache-2.0.",
    },
    {
        "rel": "tessdata_best/eng.traineddata", "bytes": 15400601,
        "sha256": "8280aed0782fe27257a68ea10fe7ef324ca0f8d85bd2fd145d1c2b560bcb66ba",
        "url": "https://github.com/tesseract-ocr/tessdata_best/raw/main/eng.traineddata",
        "license": "tessdata_best (Tesseract OCR) — Apache-2.0.",
    },
    {
        "rel": "objects/swin2sr-x2-quantized.onnx", "bytes": 21471413,
        "sha256": "83cff83efba9df253c5d11cda5b944d0ce4d4ef595d2669dc268421519fe34ec",
        "url": "https://huggingface.co/Xenova/swin2SR-classical-sr-x2-64/resolve/main/onnx/model_quantized.onnx",
        "optional": True,
        "license": "Swin2SR classical SR x2 (Xenova quantized ONNX) — Apache-2.0; optional, slow CPU fallback.",
    },
]


def _download(asset: dict, models_dir: Path) -> bool:
    dst = _target(models_dir, asset["rel"])
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and _sha256(dst) == asset["sha256"]:
        print(f"[ok] {asset['rel']} already present")
        return True
    tmp = dst.with_suffix(dst.suffix + ".part")
    print(f"[..] {asset['rel']} ({asset['bytes'] / 1048576:.1f} MiB)")
    try:
        with requests.get(asset["url"], stream=True, timeout=(15, 180), allow_redirects=True,
                          headers={"User-Agent": "GeoSled-model-installer/2.1"}) as r:
            r.raise_for_status()
            with tmp.open("wb") as fh:
                for chunk in r.iter_content(1024 * 512):
                    if chunk:
                        fh.write(chunk)
        got = _sha256(tmp)
        if got != asset["sha256"]:
            tmp.unlink(missing_ok=True)
            print(f"[!!] checksum mismatch for {asset['rel']}: {got}")
            return False
        tmp.replace(dst)
        print(f"[ok] {asset['rel']} verified")
        return True
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        print(f"[!!] {asset['rel']}: {exc}")
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--with-swin", action="store_true", help="also download the optional slow Swin2SR upscaler")
    ap.add_argument("--check", action="store_true", help="only verify assets, do not download")
    ap.add_argument("--models-dir", type=Path, default=None, help="override target directory")
    args = ap.parse_args()
    models_dir = args.models_dir or (Path(os.environ["GEOSLED_MODELS_DIR"]) if os.environ.get("GEOSLED_MODELS_DIR") else ROOT / "models")
    models_dir = models_dir.resolve()
    print(f"Models directory: {models_dir}")
    ok = True
    for a in ASSETS:
        if a.get("optional") and not args.with_swin and not args.check:
            continue
        dst = _target(models_dir, a["rel"])
        if args.check:
            good = dst.is_file() and _sha256(dst) == a["sha256"]
            print(f"[{'ok' if good else '--'}] {a['rel']}")
            if not good and not a.get("optional"):
                ok = False
        else:
            good = _download(a, models_dir)
            if not good and not a.get("optional"):
                ok = False
    if not ok:
        print("Some required assets could not be fetched. Check network/URLs and retry.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
