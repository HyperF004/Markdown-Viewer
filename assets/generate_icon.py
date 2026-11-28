"""Generate the Markdown Viewer icon set.

Design: macOS-style squircle in the app's brand blue, with a white "M" and a
down arrow (the Markdown glyph) so the mark stays legible at 16 px.
Run: py assets/generate_icon.py
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT_DIR = Path(__file__).resolve().parent
ICO_PATH = OUT_DIR / "markdown-viewer.ico"
PNG_PATH = OUT_DIR / "markdown-viewer-256.png"
PREVIEW_PATH = OUT_DIR / "icon-preview.png"

SUPERSAMPLE = 4
BASE = 1024  # 256 px target rendered at 4x for clean edges

TOP_COLOR = (58, 160, 255)  # #3AA0FF
BOTTOM_COLOR = (0, 98, 230)  # #0062E6


def load_font(size, bold=True):
    candidates = [
        "C:/Windows/Fonts/seguisb.ttf",  # Segoe UI Semibold: matches the arrow weight
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def vertical_gradient(size, top, bottom):
    gradient = Image.new("RGBA", (1, size))
    for y in range(size):
        ratio = y / max(1, size - 1)
        gradient.putpixel(
            (0, y),
            tuple(round(top[i] + (bottom[i] - top[i]) * ratio) for i in range(3)) + (255,),
        )
    return gradient.resize((size, size), Image.Resampling.BILINEAR)


def squircle(draw, box, radius, fill):
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def render(size, target=None):
    """Render one icon at `size` px. `target` is the final pixel size, used to
    enlarge the mark slightly so 16-32 px stay readable."""
    boost = 1.18 if (target or size) <= 32 else 1.0
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # --- body: squircle with vertical gradient -------------------------------
    inset = round(size * 0.055)
    box = (inset, inset, size - inset, size - inset)
    radius = round((size - 2 * inset) * 0.235)
    mask = Image.new("L", (size, size), 0)
    squircle(ImageDraw.Draw(mask), box, radius, 255)

    body = vertical_gradient(size, TOP_COLOR, BOTTOM_COLOR)
    canvas.paste(body, (0, 0), mask)

    draw = ImageDraw.Draw(canvas)

    # --- soft top light: linear falloff, no visible seam ---------------------
    sheen = Image.new("RGBA", (1, size))
    for y in range(size):
        ratio = min(1.0, y / (size * 0.55))
        alpha = round(46 * (1 - ratio) ** 1.7)
        sheen.putpixel((0, y), (255, 255, 255, alpha))
    sheen = sheen.resize((size, size), Image.Resampling.BILINEAR)
    sheen.putalpha(Image.composite(sheen.getchannel("A"), Image.new("L", (size, size), 0), mask))
    canvas = Image.alpha_composite(canvas, sheen)

    # --- mark: white "M" + down arrow ---------------------------------------
    draw = ImageDraw.Draw(canvas)
    white = (255, 255, 255, 255)
    font = load_font(round(size * 0.47 * boost), bold=True)
    left, top, right, bottom = draw.textbbox((0, 0), "M", font=font)
    text_w, text_h = right - left, bottom - top

    stroke = size * 0.092 * boost  # arrow stem thickness, matches the M strokes
    arrow_w = size * 0.195 * boost
    arrow_h = text_h * 0.96
    gap = size * 0.05 * boost

    total_w = text_w + gap + arrow_w
    start_x = (size - total_w) / 2
    text_x = start_x - left
    text_y = (size - text_h) / 2 - top - size * 0.012

    draw.text((text_x, text_y), "M", font=font, fill=white)

    m_bottom = text_y + bottom
    ax = start_x + text_w + gap
    head_h = size * 0.16
    stem_h = arrow_h - head_h
    stem_top = m_bottom - arrow_h
    stem_x = ax + (arrow_w - stroke) / 2
    draw.rounded_rectangle(
        (stem_x, stem_top, stem_x + stroke, stem_top + stem_h + stroke * 0.4),
        radius=stroke * 0.35,
        fill=white,
    )
    tip = m_bottom
    draw.polygon(
        [
            (ax + arrow_w / 2, tip),
            (ax, stem_top + stem_h - stroke * 0.05),
            (ax + arrow_w, stem_top + stem_h - stroke * 0.05),
        ],
        fill=white,
    )
    return canvas


def make_icon(size):
    big = render(BASE, size)
    return big.resize((size, size), Image.Resampling.LANCZOS)


def preview(images):
    """Contact sheet: 256 px hero + the small sizes at real pixel size."""
    pad = 24
    hero = images[256]
    small = [images[16], images[24], images[32], images[48], images[64]]
    width = hero.width + 3 * pad + sum(image.width + pad for image in small)
    height = max(hero.height, 64) + 2 * pad
    sheet = Image.new("RGBA", (width, height), (245, 245, 247, 255))
    sheet.paste(hero, (pad, (height - hero.height) // 2), hero)
    x = pad + hero.width + pad * 2
    for image in small:
        sheet.paste(image, (x, (height - image.height) // 2), image)
        x += image.width + pad
    sheet.save(PREVIEW_PATH)
    return PREVIEW_PATH


def main():
    sizes = (16, 20, 24, 32, 40, 48, 64, 128, 256)
    images = {size: make_icon(size) for size in sizes}
    images[256].save(PNG_PATH)
    ordered = [images[size] for size in sizes]
    ordered[-1].save(ICO_PATH, sizes=[(size, size) for size in sizes], append_images=ordered[:-1])
    print(f"Wrote {ICO_PATH}")
    print(f"Wrote {PNG_PATH}")
    print(f"Wrote {preview(images)}")


if __name__ == "__main__":
    main()
