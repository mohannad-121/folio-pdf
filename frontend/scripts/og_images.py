"""Generate the Open Graph share images (1200x630) committed under frontend/public/og/.

    backend/.venv/Scripts/python.exe frontend/scripts/og_images.py

Writes og/default.png (brand + tagline) and og/<categoryId>.png for every catalog category. The
prerender (scripts/prerender.mjs) points tool pages at their category's image. Re-run after adding a
category or changing the logo; the images are committed so builds need no Python.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent  # frontend/
OUT = ROOT / "public" / "og"
LOGO = ROOT / "public" / "logo.png"
W, H = 1200, 630

# Mirrors CATEGORY_LABELS in src/lib/tools.ts (English: share images are not localised).
CATEGORIES = {
    "organize": "Organize PDF",
    "convert-to": "Convert to PDF",
    "convert-from": "Convert from PDF",
    "edit": "Edit PDF",
    "optimize": "Optimize PDF",
    "security": "PDF Security",
    "forms-sign": "Forms & Sign",
    "review": "Review & Compare",
    "production": "Print Production",
    "collaborate": "Share & Collaborate",
    "automate": "Automate & AI",
}

FONT_DIRS = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts", Path("/usr/share/fonts/truetype/dejavu"), Path("/Library/Fonts")]


def font(names: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for d in FONT_DIRS:
        for n in names:
            p = d / n
            if p.exists():
                return ImageFont.truetype(str(p), size)
    return ImageFont.load_default(size)


BOLD = ["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"]
REGULAR = ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"]


def gradient() -> Image.Image:
    """Diagonal near-black -> deep red, with a soft red glow on the right."""
    top, bottom = (12, 10, 16), (150, 18, 30)
    img = Image.new("RGB", (W, H))
    px = img.load()
    for y in range(H):
        for x in range(W):
            t = min(1.0, max(0.0, (x / W) * 0.65 + (y / H) * 0.35))
            t = t * t * (3 - 2 * t)
            px[x, y] = tuple(int(a + (b - a) * t) for a, b in zip(top, bottom))
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse((700, -200, 1500, 600), fill=90)
    from PIL import ImageFilter

    glow = glow.filter(ImageFilter.GaussianBlur(120))
    red = Image.new("RGB", (W, H), (239, 68, 68))
    return Image.composite(red, img, glow)


def logo(size: int) -> Image.Image:
    im = Image.open(LOGO).convert("RGBA")
    return im.resize((size, size), Image.LANCZOS)


def render(title: str, subtitle: str, eyebrow: str | None, path: Path) -> None:
    img = gradient().convert("RGBA")
    d = ImageDraw.Draw(img)
    # Brand row
    lg = logo(96)
    img.alpha_composite(lg, (80, 80))
    d.text((196, 98), "AM PDF Editor", font=font(BOLD, 44), fill=(255, 255, 255))
    if eyebrow:
        d.text((80, 270), eyebrow.upper(), font=font(BOLD, 30), fill=(252, 165, 165))
    # Title, shrunk until it fits on one line
    size = 96
    f = font(BOLD, size)
    while d.textlength(title, font=f) > W - 160 and size > 40:
        size -= 4
        f = font(BOLD, size)
    d.text((80, 315 if eyebrow else 280), title, font=f, fill=(255, 255, 255))
    d.text((80, 470), subtitle, font=font(REGULAR, 38), fill=(229, 231, 235))
    # Footer rule
    d.rectangle((80, 560, 200, 566), fill=(239, 68, 68))
    img.convert("RGB").save(path, "PNG", optimize=True)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    render("Every PDF tool in one place", "Edit, convert, merge, compress and sign PDFs online", None, OUT / "default.png")
    for cid, label in CATEGORIES.items():
        render(label, "Online PDF tools that work in your browser", "PDF tools", OUT / f"{cid}.png")
    print(f"wrote {len(CATEGORIES) + 1} images to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
