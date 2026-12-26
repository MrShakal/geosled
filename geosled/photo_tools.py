"""Local image tools for v1.6: object boxes, upscaling, curated building attributes.

Models run locally (OpenCV DNN / ONNX Runtime). No network access here.
The layer returns regions for cars, traffic lights, etc. Buildings are found
by colour/edge/vertical structure because YOLO11 classes do not include 'home'.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps

from . import config

_lock = threading.Lock()
_sessions: dict[str, Any] = {}

COCO_CLASSES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
    "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag",
    "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite", "baseball bat",
    "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle", "wine glass", "cup", "fork",
    "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange", "broccoli", "carrot", "hot dog",
    "pizza", "donut", "cake", "chair", "couch", "potted plant", "bed", "dining table", "toilet", "tv",
    "laptop", "mouse", "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush",
]
RU_LABELS = {"car": "автомобиль", "truck": "грузовик", "bus": "автобус", "traffic light": "светофор",
             "stop sign": "дорожный знак", "person": "человек", "bicycle": "велосипед",
             "motorcycle": "мотоцикл", "train": "поезд", "bench": "скамейка", "potted plant": "растение"}

OBJECT_MODEL = config.MODELS_DIR / "objects" / "yolo11n.onnx"
UPSCALE_MODEL = config.MODELS_DIR / "objects" / "swin2sr-x2-quantized.onnx"


def _session(path: Path) -> ort.InferenceSession:
    key = str(path)
    with _lock:
        if key not in _sessions:
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            import os as _os
            opts.intra_op_num_threads = min(6, max(1, _os.cpu_count() or 4))
            _sessions[key] = ort.InferenceSession(key, sess_options=opts, providers=["CPUExecutionProvider"])
        return _sessions[key]


def _imread(path: Path) -> np.ndarray:
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            return cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)
    except Exception:
        return np.zeros((1, 1, 3), dtype=np.uint8)


def detect_objects(image: str | Path, conf_threshold: float = 0.25, iou: float = 0.45) -> dict:
    """Run local YOLO11n; polygons are absolute pixel boxes + class names."""
    path = Path(image)
    if not OBJECT_MODEL.is_file():
        return {"status": "unavailable", "error": "Нет модели объектов YOLO11n.", "objects": []}
    try:
        im = _imread(path)
        h, w = im.shape[:2]
        if min(h, w) < 16:
            return {"status": "error", "error": "Изображение слишком мало.", "objects": []}
        net = cv2.dnn.readNetFromONNX(str(OBJECT_MODEL))
        resized = cv2.resize(im, (640, 640), interpolation=cv2.INTER_AREA)
        blob = cv2.dnn.blobFromImage(resized, 1 / 255.0, (640, 640), (0, 0, 0), swapRB=True, crop=False)
        net.setInput(blob)
        raw = net.forward()[0].T  # 8400 x 84 (x,y,w,h + 80 class scores) in 640 space
        boxes, scores, classes = [], [], []
        for row in raw:
            cls_scores = np.asarray(row[4:])
            cls = int(cls_scores.argmax())
            score = float(cls_scores[cls])
            if score < max(0.05, float(conf_threshold)):
                continue
            cx, cy, bw, bh = [float(x) for x in row[:4]]
            x = (cx - bw / 2) * w / 640
            y = (cy - bh / 2) * h / 640
            # Small distant objects (cars in a street) are often confused by
            # a fixed 640 resize. Keep them only with stronger confidence.
            if score < 0.34 and bw * bh < 640 * 640 * 0.004:
                continue
            boxes.append([max(0, int(math.floor(x))), max(0, int(math.floor(y))),
                          min(w, int(math.ceil(x + bw * w / 640))), min(h, int(math.ceil(y + bh * h / 640)))])
            scores.append(score)
            classes.append(cls)
        kept = cv2.dnn.NMSBoxes(boxes, scores, max(0.05, float(conf_threshold)), float(iou))
        objects = []
        for i in (kept.flatten().tolist() if isinstance(kept, np.ndarray) else list(kept)):
            cls = COCO_CLASSES[classes[i]] if classes[i] < len(COCO_CLASSES) else str(classes[i])
            x0, y0, x1, y1 = boxes[i]
            objects.append({
                "class": cls, "label": RU_LABELS.get(cls, cls), "confidence": round(scores[i], 3),
                "box": [x0, y0, x1, y1], "box_norm": [round(x0 / w, 4), round(y0 / h, 4),
                                                         round(x1 / w, 4), round(y1 / h, 4)],
            })
        objects.sort(key=lambda o: -o["confidence"])
        return {"status": "done", "engine": "YOLO11n ONNX · CPU", "objects": objects[:80],
                "count": len(objects), "width": w, "height": h}
    except Exception as exc:
        return {"status": "error", "error": str(exc)[:240], "objects": []}


def detect_auto_objects(image: str | Path, conf_threshold: float = 0.25) -> dict:
    """Detect COCO objects and also propose facade-level building regions.

    Building regions are explicitly approximate and are refined by the local
    vision model; they are not treated as detected named buildings.
    """
    det = detect_objects(image, conf_threshold=conf_threshold)
    if det.get("status") != "done":
        return det
    im = _imread(Path(image))
    h, w = im.shape[:2]
    objects = list(det.get("objects") or [])
    # Building regions should not overlap the single moving car much; filter
    # boxes sitting mostly below the road horizon / bottom 22%.
    for idx, region in enumerate(building_regions(image, limit=10)):
        x0, y0, x1, y1 = region["box"]
        if y1 > h * .88 and (y1 - y0) < h * .18:
            continue
        # if silhouette dominated by a car box (>55% overlap), keep it out of
        # building proposals so we never call a car a house.
        reject = False
        for ob in objects:
            if ob.get("class") not in ("car", "truck", "bus"):
                continue
            ox0, oy0, ox1, oy1 = ob["box"]
            ix, iy = max(0, min(x1, ox1) - max(x0, ox0)), max(0, min(y1, oy1) - max(y0, oy0))
            if ix * iy > 0.45 * max(1, (x1 - x0) * (y1 - y0)):
                reject = True
                break
        if reject:
            continue
        region["id"] = f"auto:building:{idx}"
        region["auto"] = True
        region["confidence"] = 0.45
        region["approx"] = True
        region["note"] = "Приблизительная область здания по контурам/фасаду (не адрес)."
        objects.append(region)
    # sort: accurate COCO first, then facade proposals
    objects.sort(key=lambda o: (0 if not o.get("approx") else 1, -float(o.get("confidence") or o.get("score") or 0) / 100))
    return {"status": "done", "engine": det.get("engine"), "objects": objects, "count": len(objects),
            "width": w, "height": h, "building_regions_are_approximate": True}


def _color_name(hsv: np.ndarray) -> str:
    """Rough colour of a masked HSV region (H 0..179, S/V 0..255)."""
    if hsv.size == 0:
        return "unknown"
    h = float(np.median(hsv[:, 0]))
    s, v = float(np.median(hsv[:, 1])), float(np.median(hsv[:, 2]))
    if s < 46 and v < 105:
        return "black"
    if s < 42:
        return "white" if v > 170 else "grey"
    if h < 12 or h >= 166:
        return "red"
    if h < 24:
        return "brown"
    if h < 42:
        return "orange"
    if h < 86:
        return "green"
    if h < 132:
        return "blue"
    return "red"


def building_color_hints(image: str | Path, box: list[int]) -> dict:
    """Estimate facade and roof colours for a box. Useful as clues, not proof."""
    im = _imread(Path(image))
    h, w = im.shape[:2]
    x0, y0, x1, y1 = [int(max(0, v)) for v in box]
    x0, x1 = min(x0, w - 1), min(max(x0 + 1, x1), w)
    y0, y1 = min(y0, h - 1), min(max(y0 + 1, y1), h)
    crop = im[y0:y1, x0:x1]
    if crop.size == 0:
        return {"facade_colour": "unknown", "roof_colour": "unknown"}
    bh, bw = crop.shape[:2]
    # use mid/lower facade, skip sky/top roof and too-low edge road
    fa = crop[int(bh * 0.22):int(bh * 0.88), max(0, int(bw * 0.05)):max(1, int(bw * 0.95))]
    hsv = cv2.cvtColor(fa, cv2.COLOR_BGR2HSV)
    facade = _color_name(hsv.reshape(-1, 3))
    roof = _color_name(cv2.cvtColor(crop[:max(2, int(bh * 0.14)), :], cv2.COLOR_BGR2HSV).reshape(-1, 3))
    return {"facade_colour": facade, "roof_colour": roof}


def building_regions(image: str | Path, limit: int = 12) -> list[dict]:
    """Find building-sized regions with edges + vertical facade structure.

    The detector is intentionally conservative and only proposes regions for
    the local vision model to label; it never invents an address. We use sky
    area and saturation masks so brick blocks are usually picked even if the
    model did not make a dedicated "house" class.
    """
    im = _imread(Path(image))
    h, w = im.shape[:2]
    if h < 80 or w < 80:
        return []
    small = cv2.resize(im, (min(480, w), int(min(480, w) * h / w)), interpolation=cv2.INTER_AREA)
    sh, sw = small.shape[:2]
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    # sky detection: bright low-saturation upper area or blue sky
    sky = (hsv[:, :, 2] > 145) & (hsv[:, :, 1] < 55)
    sky |= ((hsv[:, :, 0] > 85) & (hsv[:, :, 0] < 128) & (hsv[:, :, 1] > 45) & (hsv[:, :, 2] > 120))
    # non-sky mask; sky typically connected from top, but fog can be grey.
    non_sky = (~sky).astype(np.uint8)
    # ignore bottom 8% (car hood / dashboard) and strip narrow components
    non_sky[int(sh * .92):, :] = 0
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, sw // 45), max(3, sh // 50)))
    mask = cv2.morphologyEx(non_sky, cv2.MORPH_CLOSE, kernel)
    # red/brown/grey high-contrast areas as façades
    edges = cv2.Canny(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 55, 140)
    density = cv2.blur(edges.astype(np.float32), (max(7, sw // 32), max(7, sw // 32)))
    arch = (density > 11).astype(np.uint8)
    arch &= non_sky
    arch = cv2.dilate(arch, cv2.getStructuringElement(cv2.MORPH_RECT, (max(7, sw // 14), max(11, sh // 14))))
    # (a) low-frequency edge density blocks, (b) sky/non-sky vertical divisions
    # using x gradients. This catches typical facades without merging whole frame.
    xcol = edges.mean(axis=0)
    yrow = edges.mean(axis=1)
    # make mask of columns with sustained texture
    active_x = (xcol > max(18.0, float(np.percentile(xcol, 55)))).astype(np.uint8)
    active_y = (yrow > max(11.0, float(np.percentile(yrow, 40)))).astype(np.uint8)
    # First estimate a skyline / ground band to split buildings into separate
    # facade blocks, not entire image-width strips. Work on scaled RGB.
    grey = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    # vertical Sobel edges: facades have strong vertical edges
    sx = cv2.Sobel(grey, cv2.CV_32F, 1, 0, ksize=3)
    sy = cv2.Sobel(grey, cv2.CV_32F, 0, 1, ksize=3)
    vx = cv2.blur(np.abs(sx), (max(5, sw // 70), max(5, sh // 16)))
    vy = cv2.blur(np.abs(sy), (max(7, sw // 50), max(5, sh // 70)))
    # Strong facade texture: vertical edges + enough non-sky
    facade = (vx > np.percentile(vx, 58)).astype(np.uint8)
    facade &= non_sky
    # Column ranges of contiguous vertical facade support. Use run-length
    # smoothing then split at gaps or building jumps.
    col_active = (facade.mean(axis=0) > .06).astype(np.uint8)
    runs = []
    pos = 0
    while pos < sw:
        if not col_active[pos]:
            pos += 1
            continue
        start = pos
        while pos < sw and col_active[pos]:
            pos += 1
        if pos - start >= max(12, int(sw * .05)):
            runs.append((start, pos))
    if not runs:
        runs = [(0, sw)]
    candidates = []
    for (rx0, rx1) in runs:
        # find rows with the longest building-like run in this x-range
        band = (facade[:, rx0:rx1].mean(axis=1) > .045)
        row_runs = []
        p = 0
        while p < sh:
            if not band[p]:
                p += 1
                continue
            s0 = p
            while p < sh and band[p]:
                p += 1
            if p - s0 >= max(10, int(sh * .05)):
                row_runs.append((s0, p))
        # split each vertical run into building-width chunks by activity valleys
        for (ry0, ry1) in row_runs:
            rw, rh = rx1 - rx0, ry1 - ry0
            if rw * rh < sw * sh * .004 or rw / max(1, rh) > 4.5:
                continue
            # if wide and contains multiple adjacent buildings (e.g. brick blocks),
            # create 2–4 overlapping subregions at ~aspect 0.55-1.3.
            n = max(1, int(round((rw / max(1, rh)) / 0.65)))
            n = min(4, n)
            for k in range(n):
                bx0 = rx0 + int(rw * k / n)
                bx1 = rx0 + int(rw * (k + 1) / n)
                # use full row band, clamp vertical ends to facade support
                yvals = np.where(facade[ry0:ry1, bx0:bx1].mean(axis=1) > .035)[0]
                if len(yvals) < 5:
                    continue
                by0 = ry0 + int(yvals[0])
                by1 = ry0 + int(yvals[-1]) + 1
                x0, y0, x1, y1 = int(bx0 * w / sw), int(by0 * h / sh), int(bx1 * w / sw), int(by1 * h / sh)
                if (x1 - x0) < 24 or (y1 - y0) < 28:
                    continue
                crop_hsv = hsv[by0:by1, bx0:bx1]
                # facade material: saturation of mid/lower region (red-orange
                # brick has higher chroma than flat grey panels)
                region = crop_hsv[int((by1-by0)*.2):max(int((by1-by0)*.85), int((by1-by0)*.2)+1)]
                if region.size == 0:
                    continue
                saturation = float(np.median(region[:, :, 1]))
                hue = float(np.median(region[:, :, 0]))
                if saturation < 30:
                    mat = "panel_or_white"
                elif (hue < 18 or hue > 160) and saturation >= 45:
                    mat = "red_brick_or_tile"
                elif hue < 30 and saturation >= 35:
                    mat = "beige_or_brown_brick"
                else:
                    mat = "painted_facade"
                col = building_color_hints(Path(image), [x0, y0, x1, y1])
                # Use strongly pink/red facade as red-brick clue only (UI says clue)
                red_frac = float((((region[:, :, 0] < 18) | (region[:, :, 0] > 165)) & (region[:, :, 1] > 45)).mean())
                score = round(red_frac * 100 + (rw * rh) / (sw * sh) * 10, 1)
                candidates.append({"label": "building", "class": "building",
                                   "box": [x0, y0, x1, y1],
                                   "box_norm": [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)],
                                   "score": score, "appearance": mat, "red_fraction": round(red_frac, 3), **col})
    candidates.sort(key=lambda x: -x["score"])
    # NMS: keep overlapping boxes apart.
    out: list[dict] = []
    for cand in candidates:
        x0, y0, x1, y1 = cand["box"]
        area = max(1, (x1 - x0) * (y1 - y0))
        duplicate = False
        for old in out:
            ox0, oy0, ox1, oy1 = old["box"]
            ix, iy = max(0, min(x1, ox1) - max(x0, ox0)), max(0, min(y1, oy1) - max(y0, oy0))
            if ix * iy / area > .55:
                duplicate = True
                break
        if not duplicate:
            out.append(cand)
        if len(out) >= max(1, int(limit)):
            break
    return out


def upscale_image(src: str | Path, dst: str | Path, scale: float = 2.0, tile: int = 128,
                  strength: str = "auto") -> dict:
    """Local upscale. 'auto' uses Swin2SR x2 tiled on CPU (reliable, honest), Lanczos fallback."""
    started = time.monotonic()
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        w, h = im.size
        method = "lanczos"
        scale_value = max(1.0, min(4.0, float(scale or 2.0)))
        if abs(scale_value - 2.0) < 1e-6 and strength != "fast" and UPSCALE_MODEL.is_file():
            try:
                session = _session(UPSCALE_MODEL)
                inp_name = session.get_inputs()[0].name
                arr = np.asarray(im)
                out_h, out_w = h * 2, w * 2
                output = np.zeros((out_h, out_w, 3), dtype=np.uint8)
                # Tile only with 4px overlap. Swin2SR quantized CPU is ~1.4s per 128 tile.
                step = max(32, int(tile))
                t0 = time.monotonic()
                for y in range(0, h, step):
                    for x in range(0, w, step):
                        eh, ew = min(step, h - y), min(step, w - x)
                        # padding to multiple of 8, random crop padding then crop
                        ph = int(math.ceil(eh / 8.0) * 8)
                        pw = int(math.ceil(ew / 8.0) * 8)
                        patch = arr[y:y + eh, x:x + ew]
                        if ph != eh or pw != ew:
                            padded = np.pad(patch, ((0, ph - eh), (0, pw - ew), (0, 0)), mode="reflect")
                        else:
                            padded = patch
                        xin = np.ascontiguousarray(np.transpose(padded.astype(np.float32) / 255.0, (2, 0, 1))[None])
                        res = session.run(None, {inp_name: xin})[0][0]
                        rgb = np.clip(np.transpose(res, (1, 2, 0))[:eh * 2, :ew * 2], 0, 1)
                        output[y * 2:(y + eh) * 2, x * 2:(x + ew) * 2] = (rgb * 255 + 0.5).astype(np.uint8)
                if time.monotonic() - t0 > 8.0 and (y > 0 or x > 0):
                            raise TimeoutError("upscale time budget exceeded")
                im = Image.fromarray(output)
                method = "swin2sr-x2 (CPU, tiled)"
            except Exception:
                method = "lanczos (fallback)"
        tw = max(1, int(round(w * scale_value)))
        th = max(1, int(round(h * scale_value)))
        if method != "swin2sr-x2 (CPU, tiled)":
            im = im.resize((tw, th), Image.Resampling.LANCZOS)
        im.save(dst, "PNG", optimize=True)
    return {"status": "done", "scale": scale_value, "method": method, "width": im.width, "height": im.height,
            "seconds": round(time.monotonic() - started, 2), "source": str(src.name), "file": dst.name}


# Prompt → OSM building attributes. OSM has no robust colour tags in most regions;
# colours are not guessed as hard filters, and the UI reports missing attributes.
BUILDING_PROMPT_TERMS: dict[str, dict] = {
    "материал": {
        "кирпич": ("brick", ["brick", "кирпич", "brickwork"]),
        "панель": ("panel", ["panel", "панель"]),
        "монолит": ("concrete", ["monolith", "монолит", "concrete", "железобетон"]),
        "штукатурка": ("plaster", ["plaster", "штукатурка", "stucco"]),
        "дерево": ("wood", ["wood", "дерево", "timber"]),
    },
    "крыша": {
        "зелёная": ("green", ["green", "зелён", "зелен"]),
        "красная": ("red", ["red", "красн"]),
        "синяя": ("blue", ["blue", "син"]),
        "серая": ("grey", ["grey", "gray", "сер"]),
        "коричневая": ("brown", ["brown", "коричн"]),
        "белая": ("white", ["white", "бел"]),
        "плоская": ("flat", ["flat", "плоск"]),
        "шатровая": ("pyramidal", ["pyramidal", "пирам", "шатр", "tower"]),
        "скатная": ("gabled", ["gabled", "skillion", "скатн", "двускат"]),
        "купол": ("dome", ["dome", "купол"]),
    },
    "цвет": {
        "красный": ("red", ["красн", "red", "кирпичн", "brick"]),
        "белый": ("white", ["бел", "white"]),
        "серый": ("grey", ["сер", "grey", "gray"]),
        "жёлтый": ("yellow", ["желт", "жёлт", "yellow", "beige", "беж"]),
        "синий": ("blue", ["син", "blue"]),
        "коричневый": ("brown", ["коричн", "brown"]),
        "зелёный": ("green", ["зелен", "зелён", "green"]),
    },
    "тип": {
        "жилой дом": ("residential", ['["building"~"apartments|residential|house|dormitory"]']),
        "многоэтажка": ("residential", ['["building"~"apartments|residential|dormitory"]']),
        "квартирный": ("residential", ['["building"~"apartments|residential|dormitory"]']),
        "высотка": ("highrise", ['["building"~"apartments|residential|commercial|office|yes"]']),
        "дом": ("any", ['["building"]']),
        "церковь": ("church", ['["building"~"church|chapel|cathedral"]', '["amenity"="place_of_worship"]']),
        "храм": ("church", ['["building"~"church|chapel|cathedral"]', '["amenity"="place_of_worship"]']),
    },
}


def parse_building_prompt(prompt: str) -> dict:
    """Extract OSM-relevant facets from a free-form Russian building prompt."""
    p = str(prompt or "").lower().replace("ё", "е")
    facets = []
    # whole prompt concepts
    highrise = any(w in p for w in ("высотк", "многоэтаж", "этажн", "небоскреб"))
    # OSM roof/facade colour tags are usually absent; expose terms as soft
    # description for image matching instead of pretending OSM knows them.
    # Parse contextual object phrases: in Russian «красного кирпича» and
    # «зелёной крышей» use genitive/instrumental endings; don't treat stems
    # «красн»/«зелён» from an unrelated colour as a roof colour. First split
    # roof phrase and facade phrase.
    roof_part = p
    facade_part = p
    m_roof = __import__("re").search(r"(?:крыш\w*|купол\w*|кровл\w*)[,:]?\s+([а-я]+)", p)
    # The adjective usually precedes «крышей»: "с зеленой крышей".
    m_adj_roof = __import__("re").search(r"([а-я]+)\s+(?:крыш\w*|купол\w*|кровл\w*)", p)
    m_adj_facade = __import__("re").search(r"(?:кирпич\w*|фасад\w*|стен\w*|здани\w*)\s*(?:из|с|со)?\s*([а-я]+)|([а-я]+)\s+(?:кирпич\w*|фасад\w*)", p)
    for kind, values in BUILDING_PROMPT_TERMS.items():
        for word, (value, keys) in values.items():
            if kind == "крыша":
                matched = word in p if word.endswith(("ая", "ая".replace("ая", "яя"))) else False
                # match adjectives by inflected stem only in the roof-associated window
                matched = False
                window = ""
                if m_adj_roof:
                    # capture words around the building noun: 14 chars should include colour adjective
                    window = p[max(0, m_adj_roof.start() - 16):m_adj_roof.end() + 4]
                matched = any(k in window for k in (keys[0],)) or word in window
                if matched or ((word in p and any(x in p for x in ("крыш", "купол", "кровл")) and kind == "крыша" and any(k in p[max(0,p.find("крыш")-25):p.find("крыш")+5] if "крыш" in p else "" for k in keys))):
                    facets.append({"kind": kind, "value": value, "word": word})
            elif kind in ("материал", "тип"):
                if any(k in p for k in keys):
                    facets.append({"kind": kind, "value": value, "word": word})
            elif kind == "цвет":
                # keep colour facets only if colour word is near building material/facade
                window = p
                if any(w in p for w in ("из красного кирпича", "красного кирпич")):
                    window = "из красного кирпича"
                elif any(w in p for w in ("из белого", "из серого", "из желтого", "из жёлтого", "из синего")):
                    window = p[:min(len(p), 60)]
                else:
                    window = ""
                if word in window and any(k in window for k in keys):
                    facets.append({"kind": kind, "value": value, "word": word})
    # dedupe
    uniq = []
    seen = set()
    for f in facets:
        k = (f["kind"], f["value"])
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    # Parse roof-green wording separately from facade-green; user example "зеленой крышей".
    green_roof = "green" in [f["value"] for f in uniq if f["kind"] == "крыша"] or "зелен" in p and ("крыш" in p or "купол" in p)
    red_brick = ("red" in [f["value"] for f in uniq if f["kind"] == "материал"] or "brick" in [f["value"] for f in uniq if f["kind"] == "материал"]
                 or ("кирпич" in p and ("красн" in p or not any(w in p for w in ("бел","серый","жёлт","желт")))))
    return {"prompt": str(prompt or ""), "facets": uniq, "green_roof": green_roof,
            "red_brick": red_brick, "highrise": highrise,
            "osm_filters": {"red_brick": red_brick, "green_roof": green_roof, "highrise": highrise}}
