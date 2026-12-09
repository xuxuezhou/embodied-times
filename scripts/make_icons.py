"""Draw the app icons into docs/icons/: the page's grid on its light ground, a bold ET, and a short blue rule.

Dev-only, and macOS-only for the font. Needs Pillow, which is not in requirements.txt:
  .venv/bin/pip install pillow && .venv/bin/python scripts/make_icons.py
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "docs" / "icons"
FONT = ("/System/Library/Fonts/HelveticaNeue.ttc", 1)  # Helvetica Neue Bold, the closest macOS face to the page's Geist 800
GROUND, INK, TAG = (250, 250, 250), (17, 17, 17), (29, 78, 216)
GRID = (229, 229, 229)  # the page's rgba(60, 60, 60, .11) grid line over the ground
SS = 4  # draw at 4x, then downsample for clean edges
TRACK = -0.02  # letter spacing in em; the page's -.05em makes the E's arms touch the T at this weight


def mark(ink, rule, track: float) -> Image.Image:
    """ET in the page's tight tracking with a blue rule under the E, cropped to the ink."""
    font = ImageFont.truetype(*FONT[:1], 1000, index=FONT[1])
    layer = Image.new("RGBA", (2600, 1600), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.text((100, 0), "E", font=font, fill=ink)
    e_left = layer.getbbox()[0]
    draw.text((100 + font.getlength("E") + track * 1000, 0), "T", font=font, fill=ink)
    left, _, right, bottom = layer.getbbox()
    if rule:
        top = bottom + 110
        draw.rectangle([e_left, top, e_left + 0.42 * (right - left), top + 44], fill=rule)
    return layer.crop(layer.getbbox())


def place(img: Image.Image, m: Image.Image, width: float) -> None:
    """Scale the mark to `width` of the canvas and center it."""
    w = round(width * img.width)
    m = m.resize((w, round(m.height * w / m.width)), Image.LANCZOS)
    img.paste(m, ((img.width - m.width) // 2, (img.height - m.height) // 2), m)


def icon(px: int, width: float) -> Image.Image:
    S = px * SS
    img = Image.new("RGB", (S, S), GROUND)
    draw = ImageDraw.Draw(img)
    line = max(SS, round(S / 256))
    for k in (1, 2, 3):  # a 4 x 4 grid, the page's 120px grid scaled to the icon
        p = round(k * S / 4)
        draw.rectangle([p - line // 2, 0, p + line // 2, S], fill=GRID)
        draw.rectangle([0, p - line // 2, S, p + line // 2], fill=GRID)
    place(img, mark(INK, TAG, TRACK), width)
    return img.resize((px, px), Image.LANCZOS)


def badge(px: int) -> Image.Image:
    """Android's status-bar badge: only the alpha channel shows, so a white ET on transparent."""
    S = px * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    place(img, mark((255, 255, 255, 255), None, TRACK), 0.86)
    return img.resize((px, px), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    icon(192, 0.6).save(OUT / "icon-192.png", optimize=True)
    icon(512, 0.6).save(OUT / "icon-512.png", optimize=True)
    icon(512, 0.46).save(OUT / "icon-maskable-512.png", optimize=True)  # inside the 80% safe circle
    icon(180, 0.56).save(OUT / "apple-touch-icon.png", optimize=True)
    badge(96).save(OUT / "badge-96.png", optimize=True)
    for f in sorted(OUT.glob("*.png")):
        print(f, Image.open(f).size)


if __name__ == "__main__":
    main()
