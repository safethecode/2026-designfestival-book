"""Make full-bleed chapter artwork from local work photographs."""

from hashlib import blake2b
from math import ceil, exp, sqrt
from pathlib import Path
from random import Random

from PIL import Image, ImageColor, ImageEnhance, ImageFilter, ImageOps


WIDTH = 1450
HEIGHT = round(WIDTH * 180 / 265)
BASE = (16, 19, 23)
MATTING = (224, 222, 217)
MAX_PIXELS = 45_000_000


def photo_previews(paths, edge):
    previews = []
    seen = set()
    for path in dict.fromkeys(paths):
        try:
            with Image.open(path) as source:
                if source.width * source.height > MAX_PIXELS:
                    continue
                source.draft("RGB", (edge, edge))
                source.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                photo = ImageOps.exif_transpose(source).convert("RGBA")
        except (OSError, ValueError, Image.DecompressionBombError):
            continue

        key = (photo.size, blake2b(photo.tobytes(), digest_size=12).digest())
        if key in seen:
            continue
        seen.add(key)
        background = Image.new("RGB", photo.size, MATTING)
        background.paste(photo, mask=photo.getchannel("A"))
        previews.append(background)
    return previews


def divide(length, parts, gap, random):
    """Divide a dimension with modest, seeded variation in each interval."""
    available = length - gap * (parts - 1)
    weights = [random.uniform(0.77, 1.23) for _ in range(parts)]
    scale = available / sum(weights)
    position = 0.0
    for index, weight in enumerate(weights):
        start = round(position) + index * gap
        position += weight * scale
        end = round(position) + index * gap
        yield start, end


def color_grade(wall, palette):
    """Darken the center gradually while retaining the photograph colors."""
    tint = ImageColor.getcolor(palette, "RGB")
    shadow = tuple(round(base * 0.77 + color * 0.23) for base, color in zip(BASE, tint))
    wall = ImageEnhance.Color(wall).enhance(0.83)
    mask = Image.new("L", (128, 87))
    intensities = []
    for y in range(mask.height):
        dy = (2 * y / (mask.height - 1) - 1) / 0.57
        for x in range(mask.width):
            dx = (2 * x / (mask.width - 1) - 1) / 0.78
            light = 0.72 - 0.31 * exp(-1.35 * (dx * dx + dy * dy))
            intensities.append(round(light * 255))
    mask.putdata(intensities)
    veil = Image.new("RGB", wall.size, shadow)
    return Image.composite(wall, veil, mask.resize(wall.size, Image.Resampling.BILINEAR))


def build_collage(paths: list[Path], palette: str) -> Image.Image:
    """Return a 265:180 RGB photo wall for a page with centered white type."""
    preview_edge = round(max(160, min(460, sqrt(WIDTH * HEIGHT / max(len(paths), 1)) * 2.5)))
    photos = photo_previews(paths, preview_edge)
    wall = Image.new("RGB", (WIDTH, HEIGHT), BASE)
    if not photos:
        return color_grade(wall, palette)

    random = Random(2026)
    random.shuffle(photos)
    tile_count = len(photos)
    rows = max(1, round(sqrt(tile_count * 1.29 * HEIGHT / WIDTH)))
    gap = 4 if tile_count < 160 else 3
    row_intervals = divide(HEIGHT, rows, gap, random)
    tile_index = 0
    for row, (top, bottom) in enumerate(row_intervals):
        columns = ceil((tile_count - tile_index) / (rows - row))
        for left, right in divide(WIDTH, columns, gap, random):
            photo = photos[tile_index]
            size = (right - left, bottom - top)
            center = (random.uniform(0.38, 0.62), random.uniform(0.38, 0.62))
            wall.paste(ImageOps.fit(photo, size, Image.Resampling.LANCZOS, centering=center), (left, top))
            tile_index += 1

    blur_radius = max(5, min(14, HEIGHT / rows * 0.095))
    return color_grade(wall.filter(ImageFilter.GaussianBlur(blur_radius)), palette)
