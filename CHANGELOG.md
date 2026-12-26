# Changelog

## 2.1.1 — Google Lens fix

- Google Lens upload switched to HTTP/2 (`httpx[http2]`) with browser headers and retries.
- Follows the Lens redirect chain, requests the **Exact matches** tab (`udm=48`) and parses server-rendered visual matches into title/URL results.
- Detects Google JS/anti-bot/sorry pages. Instead of throwing them away, returns status `manual` with the fresh one-time Lens result URL; the existing UI button opens it in the user's normal browser.
- Optional `GEOSLED_GOOGLE_PROXY` allows a clean HTTP/HTTPS proxy for fully automatic parsing.
- Added unit tests for the HTML parser and blocked-page detection.

## 2.1.0 — small-settlement parsing

- Reads already saved reverse-search raw text before making new requests.
- Extracts urban settlements, villages and towns from Russian Yandex result cards (`городской посёлок`, `посёлок`, `село`, `деревня`, `гпт` etc.) and verifies them with Nominatim.
- Understands suffix street forms (`Лесная ул., 10`) as well as prefix forms (`улица Лесная, 10`).
- Returns an exact address candidate when found and checks it with blind multi-panorama validation.
- Supports versioned object-reverse cache and re-merges cached candidates after hint changes.

## 2.0.0 — per-object reverse search

- Automatic object crops: shopfront/sign strips, OCR-expanded signage, coloured facades, building tops, full buildings; bounded crops with surroundings saved under `object_crops/`.
- Priority Yandex reverse search per crop with early stop on a city or address.
- Existing reverse raw text is parsed first; no extra request is made when it already contains a usable address.
- Address candidates are geocoded via Nominatim and validated with blind panorama comparison.
- Autopilot starts automatically after upload, hint changes and rejected candidates; no manual search button is required.
- Autopilot crash on empty primary candidate fixed.

## 1.9.0 — traceability and honest refusals

- Added the step-by-step `decision_log` and “Decision trail” UI panel.
- Added `photo_memory`: user-entered hints are remembered by exact photo SHA-256 and restored on re-upload; machine guesses are never stored.
- Overpass city scope is taken only from user hints or photo memory; without it, only existing candidates are panorama-checked.
- Candidates rejected by panorama mismatch are removed from the active answer list; if none remains, the result is `not found` rather than a false address.
- One broad floors query replaces redundant strict requests; panorama audit stops at the first strong match.
- Reject/hint requests return immediately while Autopilot runs in the background.

## 1.8.0 — automatic Overpass + blind panorama audit

- Autopilot runs after normal analysis, hints and feedback without any button press.
- Ranking considers combinations of neighbours, uniformity of floor count, footprint area and compactness instead of trusting a single noisy vision-model estimate.
- Blind panorama comparison: candidate names and user hints are removed from the vision prompt.
- Per-candidate × panorama verdict cache instead of reusing one verdict for other candidates.
- Retry for truncated JSON; unparsed responses are `unknown`, not `mismatch`.
- Rejected groups are not resurrected; distance and address-tail checks cover nearby group variants.

## 1.7.0 — Overpass Turbo-style building search

- Vision model writes a structured scene profile: visible volumes, floors, facade/roof colours and materials.
- Generates progressively relaxed Overpass QL queries and links to open them in Overpass Turbo.
- Fetches building footprints with `out geom` for ways and relations; computes area, perimeter, rectangle dimensions and orientation.
- Compares groups by level counts, known OSM tags, layout and footprint size.
- Adds the `upgrade` path for “What if” candidate checks and user rejection feedback.

## 1.6.0 — local vision and photo tools

- Local YOLO11n ONNX objects; approximate building facade regions refined by the local VLM.
- Server-side zoom up to 12× using source pixels; local ×2 fast upscale.
- Local VLM scene description, building crops and attribute prompts.
- Search candidates can be confirmed/rejected; the history is stored locally.

## 1.5.0 — hints, Overpass and panoramas

- User hints for country/region/city/street/house/clue and rejection feedback.
- Yandex Maps list search and cards, Overpass integration, panorama fetching/tiling.
- Confidence labels, anchor and reference-object handling; smart candidate ranking.

## Earlier versions

- OCR pipeline (RapidOCR PP-OCRv5 Cyrillic + Tesseract tessdata_best), metadata/EXIF and GPS.
- Local Ollama vision-model analysis and chat.
- Sun/shadow calculations, weather archive, coordinate/UTM/DEM tools, OSM nearby objects and measurements.
- Leaflet-based map, local history, JSON reports and browser E2E harness (not included in the public tree if it references local checks).
