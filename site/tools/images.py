#!/usr/bin/env python3
"""Make the website's pictures from Kazeni's artwork and from captured frames.

Not needed to build the site: the results are committed in site/assets and site/root.
Needs Pillow and NumPy. Run from the repository root:

    python3 site/tools/images.py --frames DIRECTORY

FRAMES holds the full-size captures listed in SHOTS. Without --frames only the
artwork, icons and social picture are made again.
"""

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / "design/assets"
SITE = ROOT / "site"
OUT = SITE / "assets/img"
INK, IVORY = (12, 42, 51), (255, 246, 230)

LOSSLESS = 100  # For plain windows and text. It is hardly larger and stays exact.

# The largest width is that of the frame, so that a screen with a high density shows every pixel.
# Name: (frame, crop box in frame pixels or None, widths, quality)
SHOTS = {
    "mission": ("running-green.png", None, (900, 1720, 3200), LOSSLESS),
    "mission-tall": ("running-green.png", (1230, 340, 3144, 1640), (720, 1280), 94),
    "step-ask": ("launch.png", (60, 85, 1210, 1005), (460, 920), 94),
    "step-work": ("running-red.png", (1236, 862, 2036, 1502), (460, 800), 94),
    "step-watch": ("studio-control.png", (2200, 100, 3284, 967), (460, 920), 94),
    "step-review": ("closed-changes.png", (1938, 660, 3348, 1788), (460, 920), 94),
    "studio": ("studio-control.png", (0, 0, 3284, 1928), (900, 1720, 3284), LOSSLESS),
    "studio-tall": ("studio-control.png", (620, 110, 3224, 1928), (720, 1280), 94),
    "phone": ("mission-phone.png", (0, 0, 1170, 2274), (390, 780, 1170), 92),
    "ci": ("ci.png", None, (900, 1720, 3000), LOSSLESS),
    "ci-tall": ("ci.png", (40, 780, 2480, 1530), (720, 1280), 94),
    "tiles": ("tiles.png", None, (900, 1720, 2560), LOSSLESS),
    "tiles-tall": ("tiles.png", (0, 0, 1284, 1600), (720, 1284), LOSSLESS),
    "launcher": ("launcher.png", None, (900, 1280), 94),
    "screenshot-review": ("editor.png", None, (900, 1280), 92),
    "overview": ("overview-order.png", None, (900, 1280), 92),
    "theme-wind": ("theme-wind.png", None, (900, 1720, 2560), 90),
    "theme-orbit": ("theme-orbit.png", None, (900, 1720, 2560), 92),
    "theme-porcelain": ("theme-porcelain.png", None, (900, 1720, 2560), 94),
    "store": ("store.png", None, (900, 1720, 2560), LOSSLESS),
    "add-apps": ("add-apps.png", None, (900, 1720, 2560), 94),
    "settings": ("settings.png", None, (900, 1720, 2560), LOSSLESS),
    "login": ("login.png", None, (900, 1720, 2560), 92),
}


def cut(frame, box):
    """Crop a frame. Where the box is larger, continue the background of the frame."""
    left, top, right, bottom = box
    picture = Image.new("RGB", (right - left, bottom - top), frame.getpixel((0, 0)))
    picture.paste(frame, (-left, -top))
    return picture


def save(picture, name, widths, quality):
    for old in OUT.glob(name + "-*.webp"):
        if old.stem.removeprefix(name + "-").isdigit():
            old.unlink()
    for width in widths:
        width = min(width, picture.width)
        copy = picture.resize((width, round(picture.height * width / picture.width)), Image.LANCZOS)
        # Scaling adds shades between the pixels, so only the full size stays small without loss.
        exact = quality == LOSSLESS and width == picture.width
        copy.save(OUT / f"{name}-{width}.webp", quality=quality if exact else min(quality, 94), method=6,
                  alpha_quality=90, lossless=exact)


def ramp(value, stops):
    """Colour a 0..1 map with a gradient given as (position, "#rrggbb") pairs."""
    points = [stop[0] for stop in stops]
    return np.stack([np.interp(value, points, [int(stop[1][at:at + 2], 16) / 255 for stop in stops])
                     for at in (1, 3, 5)], -1)


def night(picture):
    """Print the Wind landscape again in moonlight. The sun becomes the moon and the pagoda stays lit."""
    source = np.asarray(picture.convert("RGB")).astype(float) / 255
    height, width, _ = source.shape
    # The positions of the sun and the pagoda count in the pixels of the 1672 wide original.
    size = width / 1672
    y, x = np.mgrid[:height, :width] / size
    light = source @ [.3, .59, .11]
    warmth = np.clip(source[..., 0] - source[..., 2], 0, 1)
    sky = (np.clip((warmth - .30) / .28, 0, 1) * np.clip((light - .42) / .2, 0, 1))[..., None]
    land = ramp(light, [(0, "#020d14"), (.25, "#0a2432"), (.5, "#1f4a5e"), (.72, "#6d95a3"), (.9, "#c9dbdb"),
                        (1, "#eef3ea")])
    air = ramp(np.clip(y * size / height * 1.9, 0, 1), [(0, "#0d2233"), (.45, "#143247"), (1, "#2f5b6e")])
    air = air * (1 + (light - .70)[..., None] * 2.2)
    result = land * (1 - sky) + air * sky
    distance = np.hypot(x - 613.6, y - 254)
    moon = np.clip(50.5 - distance, 0, 1)[..., None]
    result = result * (1 - moon) + np.array([.965, .925, .82]) * (1 + (light - .38)[..., None] * .35) * moon
    result += np.exp(-np.clip(distance - 49, 0, None) / 70)[..., None] * .16 * (1 - moon) * sky * np.array([1, .95, .8])
    box = (x > 1335) & (x < 1545) & (y > 300) & (y < 505)
    lamp = np.clip((source[..., 0] - source[..., 1] * 1.25 - .24) / .2, 0, 1) * np.clip((source[..., 0] - .45) / .25, 0, 1)
    lamp = Image.fromarray((lamp * box * 255).astype("uint8")).filter(ImageFilter.GaussianBlur(.6 * size))
    lamp = np.asarray(lamp)[..., None] / 255
    result = result * (1 - lamp) + np.clip(source * np.array([1.02, .86, .6]), 0, 1) * lamp
    return Image.fromarray((np.clip(result, 0, 1) * 255).astype("uint8"))


def foxes():
    """Cut the four poses from the sheet and remove its stray, half-transparent pixels."""
    sheet = Image.open(ART / "fox.png")
    boxes = {"alert": (0, 0), "asleep": (627, 0), "happy": (0, 627), "curious": (627, 627)}
    poses = {}
    for name, (left, top) in boxes.items():
        pose = sheet.crop((left, top, left + 627, top + 627))
        alpha = pose.getchannel("A").point(lambda value: max(0, min(255, int((value - 150) * 255 / 90))))
        body = alpha.point(lambda value: 255 if value > 128 else 0)
        body = body.filter(ImageFilter.MinFilter(9)).filter(ImageFilter.MaxFilter(15)).filter(ImageFilter.GaussianBlur(1))
        pose.putalpha(ImageChops.darker(alpha, body))
        poses[name] = pose.crop(pose.getbbox())
    return poses


def blown(picture, width=1600):
    """Let the wind take a frame: rows of pixels slide to the right and thin out."""
    picture = picture.convert("RGB")
    picture = picture.resize((width, round(picture.height * width / picture.width)), Image.LANCZOS)
    source = np.asarray(picture).astype(float)
    height = source.shape[0]
    canvas = round(width * 1.3)
    random = np.random.default_rng(7)
    colour = np.zeros((height, canvas, 3))
    alpha = np.zeros((height, canvas))
    x = np.arange(canvas)
    row = 0
    while row < height:
        band = int(random.integers(2, 9))
        # A gust lifts the upper part first.
        front = width * (.36 + .34 * row / height + random.normal(0, .07))
        reach = canvas * random.uniform(.10, .52)
        moved = np.clip((x - front) / reach, 0, 1)
        origin = np.clip(np.where(x < front, x, front + (x - front) * .5), 0, width - 1).astype(int)
        solid = np.where(x < front, 1.0, (1 - moved) ** 1.6 * random.uniform(.55, 1))
        # Beyond the front, leave gaps so that the paper shows between the strips.
        if random.random() < .42:
            solid = np.where(x < front, 1.0, solid * .12)
        end = min(height, row + band)
        colour[row:end] = source[row:end][:, origin]
        alpha[row:end] = solid
        row = end
    result = Image.fromarray(np.dstack([colour, alpha * 255]).astype("uint8"), "RGBA")
    corner = Image.new("L", (canvas * 2, height * 2), 0)
    ImageDraw.Draw(corner).rounded_rectangle((0, 0, canvas * 2 + 80, height * 2 - 1), 40, fill=255)
    result.putalpha(ImageChops.darker(result.getchannel("A"), corner.resize(result.size, Image.LANCZOS)))
    return result


def mark(size, colour, background=None, scale=.62, radius=0.0):
    """Draw the two strokes of the K. The curves match design/assets/kazeni.svg."""
    big = size * 4
    result = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(result)
    if background:
        draw.rounded_rectangle((0, 0, big - 1, big - 1), big * radius, fill=background)

    def curve(start, first, second, end):
        steps = np.linspace(0, 1, 40)[:, None]
        points = map(np.array, (start, first, second, end))
        a, b, c, d = points
        return (1 - steps) ** 3 * a + 3 * (1 - steps) ** 2 * steps * b + 3 * (1 - steps) * steps ** 2 * c + steps ** 3 * d

    long = np.vstack([[(8, 88), (8, 29)], curve((8, 29), (8, 14), (17, 7), (30, 6)), [(30, 47)],
                      curve((30, 47), (43, 35), (50, 6), (79, 6)), [(91, 6)], curve((91, 6), (61, 23), (50, 77), (8, 88))])
    short = np.vstack([curve((38, 74), (46, 68), (52, 61), (57, 54)), curve((57, 54), (72, 58), (74, 80), (92, 86)),
                       curve((92, 86), (63, 95), (55, 71), (38, 74))])
    factor = big * scale / 92
    for stroke in (long, short):
        points = (stroke - np.array([50, 47])) * factor + big / 2
        draw.polygon([tuple(point) for point in points], fill=colour)
    return result.resize((size, size), Image.LANCZOS)


def icons():
    path = (ART / "kazeni.svg").read_text()
    strokes = path[path.index("<path"):path.rindex("</svg>")].strip()
    (SITE / "root/icon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
        "<style>path{fill:#11594d}@media (prefers-color-scheme:dark){path{fill:#ffb17a}}</style>"
        f"{strokes}</svg>\n")
    paper = (255, 253, 247, 255)
    green = (17, 89, 77, 255)
    mark(180, green, paper, .6).convert("RGB").save(SITE / "root/apple-touch-icon.png", optimize=True)
    mark(512, green, paper, .56).convert("RGB").save(SITE / "root/icon-512.png", optimize=True)
    small = [mark(size, green, paper, .8, .2) for size in (48, 32, 16)]
    small[0].save(SITE / "root/favicon.ico", sizes=[(48, 48), (32, 32), (16, 16)], append_images=small[1:])


def social(wind):
    """Make the 1200 x 630 picture for link previews."""
    scale = 1200 / wind.width
    print_ = wind.convert("RGB").resize((1200, round(wind.height * scale)), Image.LANCZOS)
    picture = Image.new("RGB", (1200, 630), (252, 165, 94))
    top = 630 - 500
    fade = Image.new("L", print_.size, 255)
    ImageDraw.Draw(fade).rectangle((0, 0, 1200, 60), fill=0)
    fade = Image.fromarray(np.clip((np.arange(print_.height)[:, None] - 4) * 5, 0, 255).repeat(1200, 1).astype("uint8"))
    picture.paste(print_, (0, top), fade)
    draw = ImageDraw.Draw(picture)

    def text(at, words, size, weight):
        font = ImageFont.truetype(str(ROOT / "desktop/Manrope.ttf"), size)
        font.set_variation_by_axes([weight])
        draw.text(at, words, font=font, fill=INK)

    badge = mark(64, INK + (255,), scale=.92)
    picture.paste(badge, (56, 40), badge)
    text((132, 48), "Kazeni OS", 34, 800)
    text((54, 122), "A desktop for you and your agents", 60, 800)
    picture.save(SITE / "assets/social.jpg", quality=86, optimize=True, progressive=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--frames", type=Path)
    frames = parser.parse_args().frames
    OUT.mkdir(parents=True, exist_ok=True)
    wind = Image.open(ART / "wind.webp").convert("RGB")
    moonlit = night(wind)
    tall = tuple(round(value * wind.width / 1672) for value in (520, 40, 1560, 900))
    save(wind, "wind", (1000, 1800, 3200), 74)
    save(moonlit, "wind-night", (1000, 1800, 3200), 76)
    save(wind.crop(tall), "wind-tall", (520, 1200), 78)
    save(moonlit.crop(tall), "wind-tall-dark", (520, 1200), 80)
    for name, pose in foxes().items():
        save(pose, "fox-" + name, (240, 480), 84)
    icons()
    social(wind)
    if frames:
        for name, (file, box, widths, quality) in SHOTS.items():
            if not (frames / file).exists():
                print("No frame", file)
                continue
            frame = Image.open(frames / file).convert("RGB")
            save(cut(frame, box) if box else frame, name, widths, quality)
        if (frames / "last.png").exists():
            save(blown(Image.open(frames / "last.png")), "step-gone", (560, 1200), 90)


if __name__ == "__main__":
    main()
