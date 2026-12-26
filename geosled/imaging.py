"""Validated image opening, preview generation, and HEIC support."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from . import config

try:
    from pillow_heif import register_heif_opener

    HEIF_AVAILABLE = True
except Exception:  # pragma: no cover - optional at runtime
    register_heif_opener = None
    HEIF_AVAILABLE = False

_heif_registered = False

ALLOWED_FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "TIFF": ".tif", "BMP": ".bmp",
                   "HEIF": ".heic", "MPO": ".jpg", "GIF": ".gif"}
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".heic", ".heif", ".gif"}


def register_formats() -> None:
    global _heif_registered
    if HEIF_AVAILABLE and not _heif_registered and register_heif_opener is not None:
        try:
            register_heif_opener()
            _heif_registered = True
        except Exception:
            pass


def _to_rgb(im: Image.Image) -> Image.Image:
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (244, 241, 233))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return im.convert("RGB")


def prepare(job_dir: Path, uploaded_path: Path, original_name: str) -> dict:
    """Validate an uploaded image and create normalized JPEG previews.

    Returns the file block used by job state. The original is kept untouched
    under a short, safe name chosen from the *detected* format.
    """
    register_formats()
    try:
        with Image.open(uploaded_path) as src:
            src.load()
            fmt = (src.format or "").upper()
            if fmt == "MPO":
                fmt = "JPEG"
            if fmt not in ALLOWED_FORMATS:
                raise ValueError(f"Формат {fmt or 'неизвестен'} не поддерживается")
            n_frames = getattr(src, "n_frames", 1)
            oriented = ImageOps.exif_transpose(src)
            width, height = oriented.size
            if width < 8 or height < 8:
                raise ValueError("Изображение слишком маленькое")
            rgb = _to_rgb(oriented)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        # Pillow sometimes embeds absolute file paths in its messages; do not
        # surface those through the browser.
        raise ValueError("Не удалось прочитать изображение: файл повреждён или это не поддерживаемый формат.") from exc
    except Image.DecompressionBombError as exc:
        raise ValueError("Изображение слишком большое для безопасной обработки") from exc

    preview = rgb.copy()
    preview.thumbnail((config.PREVIEW_MAX_SIDE, config.PREVIEW_MAX_SIDE), Image.Resampling.LANCZOS)
    preview.save(job_dir / "preview.jpg", "JPEG", quality=90, optimize=True, progressive=True)

    thumb = rgb.copy()
    thumb.thumbnail((config.THUMB_MAX_SIDE, config.THUMB_MAX_SIDE), Image.Resampling.LANCZOS)
    thumb.save(job_dir / "thumb.jpg", "JPEG", quality=82, optimize=True)

    safe_ext = ALLOWED_FORMATS.get(fmt, ".img")
    original_path = job_dir / f"original{safe_ext}"
    if uploaded_path.resolve() != original_path.resolve():
        uploaded_path.replace(original_path)

    return {
        "name": (original_name or "photo")[:240],
        "original": original_path.name,
        "preview": "preview.jpg",
        "thumb": "thumb.jpg",
        "format": fmt,
        "width": width,
        "height": height,
        "frames": n_frames,
        "preview_width": preview.width,
        "preview_height": preview.height,
    }
