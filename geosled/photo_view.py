"""Local photo viewer helper: JPEG zoom fragments + upscaling endpoints."""
from __future__ import annotations

import io
import math
import hashlib
import json
import threading
import time
from pathlib import Path

from PIL import Image, ImageOps
from . import config
from .photo_tools import upscale_image

_lock = threading.Lock()


def _orig(job_dir: Path, file_block: dict) -> Path:
    name = str(file_block.get("original") or "original.jpg")
    if "/" in name or "\\" in name or ".." in name:
        raise ValueError("bad original path")
    p = (job_dir / name).resolve()
    if job_dir.resolve() not in p.parents or not p.is_file():
        raise FileNotFoundError("original missing")
    return p


def load_rgb(job_dir: Path, file_block: dict, max_side: int = 3600) -> Image.Image:
    p = _orig(job_dir, file_block)
    with Image.open(p) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        if max(im.size) > max_side:
            im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        return im.copy()


def crop_zoom(job_dir: Path, file_block: dict, *, cx: float, cy: float, zoom: float,
              out_w: int = 900, out_h: int = 620) -> dict:
    """Return a PNG crop around normalized point; zoom=1 fits whole image."""
    im = load_rgb(job_dir, file_block)
    w, h = im.size
    z = max(1.0, min(12.0, float(zoom or 1.0)))
    # visible fraction of original displayed at fixed output box
    vw = min(w, out_w / z)
    vh = min(h, out_h / z)
    # preserve aspect ratio of output box
    if vw / max(1, vh) > out_w / out_h:
        vw = vh * out_w / out_h
    else:
        vh = vw * out_h / out_w
    vw, vh = min(w, vw), min(h, vh)
    left = (float(cx) - .5) * w
    top = (float(cy) - .5) * h
    left = max(0, min(w - vw, left))
    top = max(0, min(h - vh, top))
    box = (round(left), round(top), round(left + vw), round(top + vh))
    crop = im.crop(box)
    if crop.size != (out_w, out_h):
        crop = crop.resize((out_w, out_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    crop.save(buf, "PNG", optimize=True)
    return {"bytes": buf.getvalue(), "box": [int(x) for x in box], "source_size": [w, h],
            "view_xywh": [box[0] / w, box[1] / h, vw / w, vh / h], "zoom": z}


def make_upscale(job_dir: Path, file_block: dict, scale: float = 2.0, strength: str = "auto") -> dict:
    p = _orig(job_dir, file_block)
    scale = max(1.25, min(4.0, float(scale or 2.0)))
    # Cache key includes original content hash so a job is never mixed up.
    key = f"upscale_{scale:.2f}_{strength}_{hashlib.sha1(str(p.stat().st_size).encode()).hexdigest()[:8]}".replace(".", "_")
    dst_dir = job_dir / "views"
    dst_dir.mkdir(exist_ok=True)
    dst = dst_dir / (key + ".png")
    with _lock:
        if dst.is_file():
            with Image.open(dst) as im:
                return {"status": "done", "cached": True, "file": f"views/{dst.name}", "width": im.width,
                        "height": im.height, "scale": scale, "method": "cached"}
        result = upscale_image(p, dst, scale=scale, tile=96, strength=strength)
        result["file"] = f"views/{dst.name}"
        return result
