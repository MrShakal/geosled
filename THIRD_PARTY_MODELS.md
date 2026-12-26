# Third-party models and data

GeoSled's own source code is distributed under the MIT licence (see LICENSE).
The following third-party assets are **not bundled** in this repository and keep
their own licences. `tools/fetch_models.py` downloads them directly from the
official projects and verifies SHA-256 checksums.

| Model / dataset | Used for | Source | Licence / note |
|---|---|---|---|
| Ultralytics YOLO11n ONNX `yolo11n.onnx` | cars, people, traffic lights and other COCO objects | https://github.com/ultralytics/assets/releases/tag/v8.3.0 | Ultralytics licence: AGPL-3.0 or commercial Enterprise licence. Review before redistribution or commercial use. |
| RapidOCR / PaddleOCR PP-OCRv5 cyrillic `cyrillic_PP-OCRv5_rec_mobile.onnx` + dictionary | Russian storefront / sign text | https://github.com/RapidAI/RapidOCR and https://github.com/PaddlePaddle/PaddleOCR | Apache-2.0 (RapidOCR / PaddleOCR); model hosted on ModelScope by RapidAI. |
| Tesseract `tessdata_best` `rus.traineddata`, `eng.traineddata` | second-pass OCR of small text | https://github.com/tesseract-ocr/tessdata_best | Apache-2.0. |
| Swin2SR classical x2 quantized ONNX (optional) | optional slow sharp upscaling; default UI uses fast Lanczos | https://huggingface.co/Xenova/swin2SR-classical-sr-x2-64 | Apache-2.0 model card. |
| `russia-cities.json`, `russia-regions.json` | offline Russian city/region names, declensions and coordinates | included in `geosled/` | Public Russian administrative directory data; see provenance in git history. |

Runtime services (not bundled): OpenStreetMap Nominatim/Overpass/Tile servers,
Yandex Maps / Yandex Images, Google Lens, Bing Visual Search, Open-Meteo,
Esri World Imagery, Yandex Panoramas. Each has its own terms and rate limits.

The local vision model is not bundled: install Ollama and pull
`qwen3-vl:4b-instruct` yourself. Node.js and Microsoft Edge are used for the
Yandex Smart Camera automation; Tesseract OCR is optional when tessdata_best
is present.
