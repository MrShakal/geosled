"""Manual smoke test against a running test server: python tests/smoke_api.py <base>."""
import json
import re
import sys
import time
from pathlib import Path

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8877"
ROOT = Path(__file__).resolve().parent.parent


def main():
    html = requests.get(BASE + "/", timeout=10).text
    tok = re.search(r'name="geosled-token" content="([^"]+)"', html).group(1)
    headers = {"X-GeoSled-Token": tok}
    for name, path in [
        ("gps_photo.jpg", ROOT / "tests/fixtures/gps_photo.jpg"),
        ("text_sign.jpg", ROOT / "tests/fixtures/text_sign.jpg"),
    ]:
        with open(path, "rb") as fh:
            r = requests.post(BASE + "/api/analyze",
                              files={"file": (name, fh, "image/jpeg")},
                              data={"reverse": "0", "lang": "rus+eng"},
                              headers=headers, timeout=30)
        print("UPLOAD", name, r.status_code, r.text[:180])
        jid = r.json().get("job_id")
        if not jid:
            continue
        for _ in range(80):
            job = requests.get(BASE + "/api/jobs/" + jid, timeout=10).json()["job"]
            if job["status"] not in ("queued", "running"):
                break
            time.sleep(0.4)
        meta = job.get("metadata") or {}
        ocr = job.get("ocr") or {}
        geo = job.get("geo") or {}
        print(" STATE", job["status"], job.get("error"))
        print(" GPS", meta.get("gps"), "taken", (meta.get("taken_at") or {}).get("iso"),
              "source", (meta.get("taken_at") or {}).get("source"))
        print(" GEO", geo.get("status"), (geo.get("error") or "")[:140],
              (geo.get("address") or {}).get("label"))
        print(" OCR", ocr.get("status"), ocr.get("psm"), len(ocr.get("lines") or []),
              "dates", ocr.get("dates"), "error", ocr.get("error"))
        print(" WARN", (meta.get("warnings") or [])[:2])
        print(" stages", [(s["key"], s["status"]) for s in job["progress"]["stages"]])
        if name == "text_sign.jpg":
            box = [0.03, 0.27, 0.68, 0.43]
            rc = requests.post(BASE + f"/api/jobs/{jid}/ocr-crop", json={"box": box},
                               headers=headers, timeout=60)
            print(" CROP", rc.status_code, rc.text[:140])
            if rc.ok:
                region = rc.json()["job"]["ocr"]["regions"][0]
                print("   region lines", [(l["text"], l["conf"]) for l in region["lines"]][:10])
    sun = requests.get(BASE + "/api/sun", params={
        "lat": 43.467448, "lon": 11.885127, "date": "2008-10-22", "time": "16:28"}).json()["sun"]
    print("SUN", json.dumps({k: sun.get(k) for k in ("sunrise", "sunset", "solar_noon", "day_length_min", "sun")},
                            ensure_ascii=False))
    geo = requests.get(BASE + "/api/geocode", params={"q": "Тверь"}).json()["results"]
    print("GEO", [x["display_name"] for x in geo[:2]])
    hist = requests.get(BASE + "/api/history").json()["jobs"]
    print("HIST", [(x["id"], x["file_name"], x["status"], x["has_gps"], x["ocr_lines"]) for x in hist])


if __name__ == "__main__":
    main()
