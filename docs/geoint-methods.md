# GEOINT methodology

GeoSled is a local workbench for reasoning about *where and when* a photo could
have been taken. This document describes the generic method used by the app.
It intentionally contains **no user photos, check history, addresses or
screenshots**.

## 1. Evidence hierarchy

1. **File facts** — EXIF date/time, camera, GPS if present, image size.
2. **Visible text** — storefront signs, street signs, documents, vehicle plates;
   RapidOCR + Tesseract on the whole image and user-selected crops.
3. **Independent reverse-search evidence** — Yandex Smart Camera, Google Lens,
   Bing Visual Search; the text/tags and result cards are evidence, not truth.
4. **Object-specific evidence** — automatic per-object crops with surroundings:
   a shopfront/sign strip, OCR-expanded sign, colour-salient facade, building
   top or whole building. Each crop may be searched separately.
5. **Map evidence** — Nominatim/GeoService, Yandex Maps cards, OpenStreetMap;
   city/region gazetteer for declensions and namesakes.
6. **Street-level verification** — nearby Yandex panoramas, compared blindly
   with the original photo by the local vision model.
7. **Structural evidence** — Overpass building geometry (`out geom`): number
   of visible volumes, floor counts, footprint area, compactness and layout.

A single geocoder hit is a hypothesis. A confirmed answer should combine
independent evidence and preferably a strong panorama match.

## 2. Automatic per-object reverse search

`object_search.propose_crops` groups visual regions and proposes up to 10
bounded crops. For every crop the box, kind, label and reason are kept. The
highest-priority crops are searched first; the loop stops on the first exact
address or small settlement, otherwise it tries the next crop.

From Yandex's rich result text the parser extracts:

- major cities using the offline Russian city directory;
- small settlements using patterns such as `городской посёлок`, `посёлок`,
  `село`, `деревня`, `пгт` and verifies them through Nominatim;
- streets in prefix (`улица Лесная, 10`) and suffix (`Лесная ул., 10`) forms,
  plus region names in Russian or tags.

Before spending on new crops, the app re-parses already saved raw reverse
results. Reverse-search verdicts are cached per candidate × panorama.

## 3. Panorama verification

A candidate is compared with several nearby street panoramas (up to three by
default, within a bounded radius). The comparison prompt deliberately excludes
candidate names, addresses and user hints: only the source photo, panorama and
capture metadata are provided. The model returns `same_place`, a 0–100 score,
matched and mismatched details. Strong matches promote a candidate; a mismatch
is recorded and removes the candidate from the active answer list. If none is
confirmed, the result is “location not determined”.

The local model can be wrong: treat the panorama verdict as a visual clue and
open the panorama yourself.

## 4. Overpass Turbo-style structural search

When reverse evidence is insufficient, the local VLM describes visible buildings
and the app compiles several Overpass queries:

- exact observed floors;
- a wider floor window (VLM floor estimates are noisy by ±1–2);
- all buildings as a last resort;
- optional strict colour/material/roof filters where OSM actually stores them.

Queries use standard Overpass QL, `around` or an area id, and `out geom`. Ways
and relation outer geometries are parsed into image-local metric polygons.
From those the app computes area, perimeter, minimum rotated rectangle and
orientation. Candidate groups combine distinct neighbouring buildings; scores
include uniform floor count, footprint area, collinearity/compactness, type and
known OSM tags. Missing OSM colours are never treated as matches.

For a realistic building-only check, OSM often lacks colours and materials; the
result is explicitly marked as a hypothesis. OSM data can be incomplete or
outdated; respect the Overpass API usage policy and cache results.

## 5. Traceability and feedback

Every check stores a `decision_log`: upload/hash, metadata/OCR/search summary,
the city and its source, generated queries, geometry counts, group shortlist,
individual panorama scores and the final decision. The UI shows this as a
chronological “Decision trail”. It is an operational log, not hidden model
reasoning.

User hints and feedback are explicit evidence. Confirmed answers are never
overwritten by automation. Rejected candidates are excluded from future
automatic attempts. User-entered hints are remembered by the exact photo hash;
machine guesses are not.

## 6. Privacy and responsible use

- The web UI binds to `127.0.0.1`; job photos/history stay in the local data dir.
- Automatic reverse search sends selected crops to Yandex Images; the optional
  engines may send images to Google/Bing; map and weather tools call public
  services. Do not process private photos if you do not consent to that.
- The public repository must not contain user check data. Keep `data/`, model
  weights and local backups out of Git (see `.gitignore`).
- Use the tool lawfully and ethically; do not expose personal data or addresses
  of third parties.


## Google Lens

Google Lens is best-effort. The client uploads the photo to `lens.google.com/v3/upload`,
switches to the Exact-matches tab and parses the readable HTML when Google serves it.
Google can require JavaScript or present a traffic-verification page; this is detected
explicitly. In that case the app returns a manual result with the fresh one-time Lens URL,
which can be opened in the normal browser. For automatic parsing from a flagged network,
set `GEOSLED_GOOGLE_PROXY` to an HTTP/HTTPS proxy on a clean egress IP; optional proxies
are not bundled. Do not bypass a CAPTCHA programmatically.
