"""Draw the GeoSled application icon with Pillow and write .ico + PNG."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent


def draw_icon(size: int = 1024) -> Image.Image:
    ss = 4
    W = size * ss
    im = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    u = W / 1024
    bg = (31, 68, 55, 255)
    cream = (244, 239, 227, 255)
    orange = (238, 108, 59, 255)
    # Rounded tile
    d.rounded_rectangle((34 * u, 34 * u, 990 * u, 990 * u), radius=238 * u, fill=bg)
    # Subtle inset border
    d.rounded_rectangle((54 * u, 54 * u, 970 * u, 970 * u), radius=220 * u,
                        outline=(255, 255, 255, 26), width=max(2, int(3 * u)))
    cx, cy = 512 * u, 455 * u
    # Radar rings
    for r, width, alpha in ((322, 20, 220), (210, 13, 125), (105, 11, 85)):
        d.ellipse((cx - r * u, cy - r * u, cx + r * u, cy + r * u),
                  outline=(*cream[:3], alpha), width=int(width * u))
    # Crosshair arms
    for x0, y0, x1, y1 in ((512, 75, 512, 220), (512, 690, 512, 812),
                           (112, 455, 262, 455), (762, 455, 912, 455)):
        d.line((x0 * u, y0 * u, x1 * u, y1 * u), fill=cream, width=int(23 * u))
    # Pin body / stem
    d.ellipse((cx - 105 * u, cy - 105 * u, cx + 105 * u, cy + 105 * u), fill=(255, 253, 246, 240))
    d.rounded_rectangle((cx - 27 * u, cy + 70 * u, cx + 27 * u, cy + 442 * u), radius=27 * u, fill=orange)
    d.ellipse((cx - 48 * u, cy - 48 * u, cx + 48 * u, cy + 48 * u), fill=orange)
    d.ellipse((cx - 20 * u, cy - 20 * u, cx + 20 * u, cy + 20 * u), fill=bg)
    # Small accent dot up-right
    d.ellipse((742 * u, 193 * u, 802 * u, 253 * u), fill=orange)
    return im.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    size = 1024
    im = draw_icon(size)
    out_dir = ROOT / "static" / "img"
    out_dir.mkdir(parents=True, exist_ok=True)
    im.resize((512, 512), Image.Resampling.LANCZOS).save(out_dir / "app-icon.png")
    im.resize((256, 256), Image.Resampling.LANCZOS).save(
        out_dir / "favicon.ico", format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    (ROOT / "data").mkdir(exist_ok=True)
    im.resize((256, 256), Image.Resampling.LANCZOS).save(
        ROOT / "data" / "app.ico", format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    im.resize((256, 256), Image.Resampling.LANCZOS).save(out_dir / "app-icon-256.png")
    print("icons written")


if __name__ == "__main__":
    main()
