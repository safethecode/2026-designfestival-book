#!/usr/bin/env python3
"""Build the landscape, one-participant-per-page SDF 2026 book."""
import argparse
from collections import defaultdict
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlparse

import pymupdf
from PIL import Image, ImageFont, ImageOps
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from bento_layout import plan_bento
from chapter_collage import build_collage

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output/pdf"
DATA = ROOT / "data"
WIDTH_MM, HEIGHT_MM = 265, 180
W, H = WIDTH_MM * mm, HEIGHT_MM * mm
LEFT, RIGHT = 34, W - 34
INK, MUTED, PAPER = "#000000", "#363636", "#FFFFFF"
SDF_GREEN, SDF_YELLOW = "#00E43D", "#FFD200"
SDF_PINK, SDF_BLUE, SDF_CYAN = "#FF4EFF", "#2D45FC", "#00C3FF"
BOUNDS = (LEFT, 116, RIGHT - LEFT, 350)
GAP = 10
TILE_RADIUS = 4
CATEGORIES = {
    "디자인브랜드": ("Design Brand", "#E1FBE7", "#006621", SDF_GREEN),
    "영 디자이너 프로모션": ("Young Designer Promotion", "#FCE6FC", "#7F007F", SDF_PINK),
    "디자인 스페셜리스트": ("Design Specialist", "#E8ECFF", "#293BC3", SDF_BLUE),
    "서울디자인스팟": ("Seoul Design Spot", "#E1F7FE", "#005879", SDF_CYAN),
}
SPOT_TYPES = {
    "Space": "공간", "Product": "제품", "Brand": "브랜드",
    "Experience": "경험", "Local": "지역",
}
HELVETICA, HEAVY, MONO = "Helvetica", "Helvetica-Bold", "Courier-Bold"
BASE_FONTS = {HELVETICA, HEAVY, MONO}
FONT_MASKS = {}
EVENT = "https://seoul.designfestival.co.kr/sdf/overview/"


def load_json(path, default=None):
    if not path.is_file() and default is not None:
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def clean(value):
    return " ".join(unicodedata.normalize("NFC", str(value or "")).split())


def register_fonts(directory):
    for name, filenames in (
        ("Body", ("Pretendard-Medium.ttf", "NanumSquareR.ttf")),
        ("Bold", ("Pretendard-ExtraBold.ttf", "NanumSquareB.ttf")),
        ("Display", ("Pretendard-Black.ttf", "NanumSquareEB.ttf")),
    ):
        path = next((directory / filename for filename in filenames
                     if (directory / filename).is_file()), None)
        if path is None:
            raise SystemExit(f"Missing font ({', '.join(filenames)}) in {directory}. Use --font-dir.")
        pdfmetrics.registerFont(TTFont(name, path))
        FONT_MASKS[name] = ImageFont.truetype(path, 28)
    for fallback in (
        directory / "Arial Unicode.ttf",
        Path("/Library/Fonts/Arial Unicode.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
    ):
        if fallback.is_file():
            pdfmetrics.registerFont(TTFont("Fallback", fallback))
            FONT_MASKS["Fallback"] = ImageFont.truetype(fallback, 28)
            break


@lru_cache(maxsize=16384)
def glyph(font, value):
    if font in BASE_FONTS:
        if 32 <= ord(value) < 256 or value in "–—‘’“”·€":
            return font, value
        font = "Body"
    codepoint = ord(value)
    hanja = 0x3400 <= codepoint <= 0x9FFF or 0xF900 <= codepoint <= 0xFAFF
    check_ink = hanja or 0xAC00 <= codepoint <= 0xD7A3
    for family in (("Fallback", font) if hanja else (font, "Fallback")):
        if family not in FONT_MASKS or codepoint not in pdfmetrics.getFont(family).face.charWidths:
            continue
        if not check_ink or FONT_MASKS[family].getmask(value).getbbox() is not None:
            return family, value
    return font, "?"


def runs(value, font):
    previous, buffer = None, []
    for char in value:
        family, char = glyph(font, char)
        if previous != family and buffer:
            yield previous, "".join(buffer)
            buffer.clear()
        buffer.append(char)
        previous = family
    if buffer:
        yield previous, "".join(buffer)


def measure(value, font, size):
    return sum(pdfmetrics.stringWidth(part, family, size) for family, part in runs(value, font))


def wrap(value, width, size, font, max_lines):
    lines = []
    pending = clean(value)
    while pending and len(lines) < max_lines:
        if measure(pending, font, size) <= width:
            lines.append(pending)
            break
        cut = 1
        while cut < len(pending) and measure(pending[:cut + 1], font, size) <= width:
            cut += 1
        word_break = pending.rfind(" ", 0, cut + 1)
        if word_break > cut / 2:
            cut = word_break
        line = pending[:cut].rstrip()
        pending = pending[cut:].lstrip()
        if len(lines) == max_lines - 1:
            while line and measure(line + "…", font, size) > width:
                line = line[:-1].rstrip()
            line = line.rstrip(",.") + "…"
        lines.append(line)
    return lines


def excerpt(value, words_limit=20):
    text = clean(value)
    if not text:
        return ""
    sentences = re.split(r"(?<=[.!?。])\s+", text)
    intro = sentences[0]
    if len(sentences) > 1 and len(intro) < 34:
        intro += " " + sentences[1]
    words = intro.split()
    if len(words) > words_limit:
        return " ".join(words[:words_limit]).rstrip(".,") + "…"
    return intro


def host(url):
    return urlparse(url or "").netloc.removeprefix("www.")


@lru_cache(maxsize=2048)
def size_of(path):
    try:
        with Image.open(ROOT / path) as photo:
            if photo.width * photo.height > 46_000_000:
                return None
            rotated = photo.getexif().get(274, 1) in {5, 6, 7, 8}
            return (photo.height, photo.width) if rotated else photo.size
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def usable_assets(assets):
    result = {}
    for asset in assets:
        path = asset.get("path")
        if path and path not in result and size_of(path):
            result[path] = asset
    return list(result.values())


def project_assets(project):
    items = list(project.get("images", []))
    if project.get("image_path"):
        items.insert(0, {
            "path": project["image_path"], "url": project.get("image_source_url"),
            "credit": project.get("image_credit"),
        })
    for item in project.get("detail_images", []):
        items.append({
            "path": item.get("image_path"), "url": item.get("image_source_url"),
            "credit": item.get("image_credit"),
        })
    return usable_assets(items)


def gallery(entry):
    title_cards = {"e36f5e37d45ec4c4.png", "eff23b13d1fca436.jpg", "7e039fbf7fb7512d.jpg"}
    works = [asset for asset in entry.get("images", []) if asset.get("role") == "work"]
    actual = [asset for asset in works if Path(asset.get("path") or "").name not in title_cards]
    return usable_assets(actual)


def enrich_project(project, images):
    source = project.get("source_url")
    secondary = project.get("secondary_source_url")
    return {
        "title": clean(project.get("project_title")),
        "text": clean(project.get("description_ko")),
        "date": clean(project.get("date_label") or project.get("year")),
        "images": images,
        "source": source,
        "secondary": secondary,
        "source_name": project.get("source_label") or host(source),
        "credit": project.get("image_credit") or next(
            (asset["credit"] for asset in images if asset.get("credit")), ""),
    }


def brand_data(official, floor, projects, missing, floor_projects):
    by_slug = defaultdict(list)
    by_name = defaultdict(list)
    for project in projects:
        key = urlparse(project.get("festival_url") or "").path.rstrip("/").split("/")[-1]
        by_slug[key].append(project)
    for project in missing:
        by_slug[project["slug"]].insert(0, project)
    for project in floor_projects:
        by_name[clean(project["name_ko"])].append(project)

    grouped = defaultdict(list)
    for entry in [*official, *floor]:
        grouped[clean(entry["name_ko"])].append(entry)

    result = []
    for name, entries in grouped.items():
        base = next((entry for entry in entries if entry.get("slug") == "heaz-10"), entries[0])
        slug = base.get("slug") or "booth-" + base["booth"] + "-" + name
        categories = [base["category_ko"], *(item["category_ko"] for item in entries if item is not base)]
        official_photos = usable_assets([image for entry in entries for image in gallery(entry)])
        candidates = [*[work for entry in entries for work in by_slug.get(entry.get("slug"), [])],
                      *by_name.get(name, [])]
        work = None
        for candidate in candidates:
            images = project_assets(candidate)
            if not images:
                continue
            content = enrich_project(candidate, images)
            if work is None or len(images) > len(work["images"]):
                work = content
        # A show-specific gallery usually has better context than a single outside photo.
        if name == "피그랩" or (work is None or (len(work["images"]) < 2 and len(official_photos) >= 2)):
            history = work if name == "피그랩" else None
            work = {
                "title": clean(base.get("headline_ko")),
                "text": excerpt(base.get("description_ko")),
                "date": "",
                "images": official_photos,
                "source": base.get("profile_source_url") or base.get("source_url"),
                "source_name": ("서울디자인페스티벌" if base.get("slug") else "공식 부스배치도"),
                "credit": "",
            }
            if history:
                work["secondary"] = history["source"]
                work["text"] = (
                    "달팽이 커터에는 폐목재를, 거북이 병따개에는 폐어망에서 얻은 나일론을 썼다. "
                    "딱따구리의 숲을 본뜬 연필꽂이까지, 쓰임새가 있는 도구에 재료가 나온 환경과 생물의 이야기를 담았다."
                )
        tags = [clean(tag.get("ko")) for tag in base.get("tags", []) if tag.get("ko")]
        official_links = [(item.get("source_url"), item["category_ko"]) for item in entries]
        result.append({
            "name": name, "slug": slug, "kind": "brand", "category": base["category_ko"],
            "categories": list(dict.fromkeys(categories)),
            "name_en": clean(base.get("name_en")), "work": work, "booth": base.get("booth"),
            "official_links": official_links, "tags": tags,
        })
    return result


def spot_data(spots):
    result = []
    for index, spot in enumerate(spots, 1):
        kind = spot.get("category", "")
        result.append({
            "name": clean(spot["name_ko"]), "slug": f"spot-{index:02}", "kind": "spot",
            "category": "서울디자인스팟", "categories": ["서울디자인스팟"],
            "name_en": "", "address": clean(spot.get("address")), "map": spot.get("map_url"),
            "tags": [SPOT_TYPES.get(kind, kind)], "official_links": [],
            "work": {
                "title": clean(spot.get("address")),
                "text": excerpt(spot.get("description_ko")),
                "images": usable_assets(spot.get("images", [])),
                "source": spot.get("source_url"), "source_name": "헤이팝",
                "date": "", "credit": "",
            },
        })
    return result


def add_work_photos(profiles, additions):
    by_slug = {row["slug"]: row for row in additions}
    for profile in profiles:
        addition = by_slug.get(profile["slug"])
        if not addition:
            continue
        work = profile["work"]
        work["images"] = usable_assets([*work["images"], *addition.get("images", [])])
        if addition.get("source_url") and not work.get("secondary"):
            work["secondary"] = addition["source_url"]


def apply_caption_edits(profiles, edits):
    by_slug = {edit["slug"]: edit for edit in edits}
    missing = []
    for profile in profiles:
        work = profile["work"]
        edit = by_slug.get(profile["slug"])
        if edit:
            work["title"] = clean(edit["title"])
            work["text"] = clean(edit["text"])
            work["caption_source"] = edit["source_url"]
        if not work["title"] or not work["text"]:
            missing.append(profile["name"])
    if missing:
        raise ValueError("Missing caption title or body for: " + ", ".join(missing))


def image_palette(photo, mist):
    rgba = photo.convert("RGBA")
    rgba.thumbnail((46, 46))
    samples = rgba.convert("RGB").quantize(colors=5)
    colors, palette = samples.getcolors(), samples.getpalette()
    if not colors or not palette:
        return mist
    _, index = max(colors)
    rgb = tuple(palette[index * 3:index * 3 + 3])
    if max(rgb) < 55:
        return "#D9D8D1"
    return "#" + "".join(f"{round(232 * .77 + channel * .23):02x}" for channel in rgb)


@lru_cache(maxsize=28)
def jpeg_for(path, ratio, max_width, tint, detail):
    with Image.open(ROOT / path) as source:
        photo = ImageOps.exif_transpose(source)
        photo.thumbnail((2000, 1950), Image.Resampling.LANCZOS)
        if photo.mode in ("RGBA", "LA") or "transparency" in photo.info:
            rgba = photo.convert("RGBA")
            photo = Image.new("RGB", rgba.size, image_palette(rgba, tint))
            photo.paste(rgba, mask=rgba.getchannel("A"))
        else:
            photo = photo.convert("RGB")
        bleed = .17 if detail else 0
        visible_width = (1 - 2 * bleed) * min(photo.width, photo.height * ratio)
        scale_width = max(1, min(max_width, round(visible_width)))
        size = (scale_width, max(1, round(scale_width / ratio)))
        picture = ImageOps.fit(photo, size, method=Image.Resampling.LANCZOS, bleed=bleed)
        stream = BytesIO()
        picture.save(stream, format="JPEG", quality=84 if max_width > 1000 else 81, optimize=True)
        stream.seek(0)
        return ImageReader(stream)


def aspect(asset):
    width, height = size_of(asset["path"])
    return width / height


class Book:
    def __init__(self, output, manifest, pages):
        self.output, self.manifest = output, manifest
        self.pages = pages
        output.parent.mkdir(parents=True, exist_ok=True)
        self.pdf = canvas.Canvas(str(output), pagesize=(W, H), pdfVersion=(1, 5), pageCompression=1)
        self.pdf.setTitle("서울디자인페스티벌 2026 기록집")
        self.pdf.setCreator("서울디자인페스티벌 2026 기록집 편집본")
        self.pdf.setSubject("2026 서울디자인페스티벌 참가사 작업 및 서울디자인스팟")
        self.pdf.setCatalogEntry("Lang", "ko-KR")
        self.records = []
        self.failed = set()

    def rect(self, x, y, width, height, color, radius=0):
        self.pdf.setFillColor(HexColor(color))
        if radius:
            self.pdf.roundRect(x, H - y - height, width, height, radius, fill=1, stroke=0)
        else:
            self.pdf.rect(x, H - y - height, width, height, fill=1, stroke=0)

    def label(self, x, y, value, size, font="Body", color=INK, align="left", max_width=None, tracking=0):
        value = clean(value)
        if not value:
            return 0
        raw = measure(value, font, size)
        tracking_space = tracking * (len(value) - 1)
        if max_width and raw + tracking_space > max_width:
            size *= (max_width - tracking_space) / raw
        width = measure(value, font, size) + tracking_space
        if align == "right":
            x -= width
        elif align == "center":
            x -= width / 2
        self.pdf.setFillColor(HexColor(color))
        for family, chunk in runs(value, font):
            row = self.pdf.beginText(x, H - y - size * 0.80)
            row.setFont(family, size)
            row.setCharSpace(tracking)
            row.textOut(chunk)
            self.pdf.drawText(row)
            x += measure(chunk, family, size) + len(chunk) * tracking
        return width

    def link(self, url, x, y, width, height):
        if url and urlparse(url).scheme in ("http", "https"):
            self.pdf.linkURL(url, (x, H - y - height, x + width, H - y), relative=0, thickness=0)

    def jump(self, target, x, y, width, height):
        self.pdf.linkRect("", target, (x, H - y - height, x + width, H - y),
                          relative=0, thickness=0)

    def start(self, kind, title, slug, color=PAPER):
        self.rect(0, 0, W, H, color)
        self.pdf.bookmarkPage(slug, fit="Fit")
        self.records.append({
            "page": len(self.records) + 1, "kind": kind, "name": title, "slug": slug,
            "photo_count": 0, "photo_boxes": [], "assets": [],
        })

    def end(self):
        self.pdf.showPage()

    def photo(self, asset, x, y, width, height, mist, pixels=840):
        try:
            image = jpeg_for(asset["path"], round(width / height, 5), pixels, mist,
                             asset.get("detail", False))
        except (OSError, ValueError, Image.DecompressionBombError):
            self.failed.add(asset.get("path"))
            return False
        self.pdf.saveState()
        clip = self.pdf.beginPath()
        clip.roundRect(x, H - y - height, width, height, TILE_RADIUS)
        self.pdf.clipPath(clip, fill=0, stroke=0)
        self.pdf.drawImage(image, x, H - y - height, width, height)
        self.pdf.restoreState()
        record = self.records[-1]
        record["photo_count"] += 1
        record["photo_boxes"].append([round(n, 3) for n in (x, y, x + width, y + height)])
        record["assets"].append(asset["path"])
        if asset.get("detail"):
            record.setdefault("detail_tiles", []).append(record["photo_count"] - 1)
        self.link(asset.get("url"), x, y, width, height)
        return True

    def cover(self):
        self.start("cover", "표지", "cover")
        self.pdf.addOutlineEntry("표지", "cover")
        self.rect(0, 0, 385, H, SDF_GREEN)
        self.label(LEFT, 32, "제25회 서울디자인페스티벌", 13, "Display")
        self.label(LEFT - 3, 88, "SEOUL", 74, HEAVY, tracking=-3.1)
        self.label(LEFT - 3, 152, "DESIGN", 74, HEAVY, tracking=-3.1)
        self.label(LEFT - 3, 216, "FESTIVAL", 74, HEAVY, tracking=-3.1, max_width=370)
        self.label(LEFT - 2, 290, "2026", 86, HEAVY, tracking=-4)
        self.label(LEFT, 401, "2026.11.26–29  ·  코엑스 Hall A", 10.5, "Bold")
        self.link(EVENT, LEFT, 398, 195, 20)

        chosen = {row["name"]: row["work"]["images"] for row in self.pages}
        portraits = [("더블유지앤비", 0), ("피그랩", 1), ("(주)헤즈", 0)]
        x, y = 409, 33
        for (name, index), (dx, dy, width, ht) in zip(
            portraits, ((0, 0, RIGHT - x, 254), (0, 264, 149, 179), (159, 264, RIGHT - x - 159, 179)),
        ):
            assets = chosen.get(name, [])
            if assets:
                self.photo(assets[min(index, len(assets) - 1)], x + dx, y + dy, width, ht,
                           "#EDEDED", pixels=1150)
        self.end()

    def contents(self, sections):
        self.start("contents", "목차", "contents")
        self.pdf.addOutlineEntry("목차", "contents")
        self.label(LEFT, 35, "서울디자인페스티벌 2026", 12, "Bold", MUTED)
        self.label(LEFT - 2, 58, "목차", 50, "Display")
        self.rect(LEFT, 134, RIGHT - LEFT, 49, SDF_YELLOW, TILE_RADIUS)
        self.label(LEFT + 19, 149, "참가사", 18, "Display")
        self.label(RIGHT - 20, 153, "003", 12, MONO, INK, "right")
        self.jump("roster", LEFT, 134, RIGHT - LEFT, 49)
        card_width = (RIGHT - LEFT - GAP) / 2
        for i, (category, first, last, key) in enumerate(sections):
            english, _, _, fill = CATEGORIES[category]
            ink = PAPER if fill == SDF_BLUE else INK
            x, y = LEFT + (i % 2) * (card_width + GAP), 193 + (i // 2) * 130
            self.rect(x, y, card_width, 120, fill, TILE_RADIUS)
            self.label(x + 19, y + 22, category, 23, "Display", ink)
            self.label(x + 20, y + 58, english, 10.5, HELVETICA, ink)
            self.label(x + card_width - 20, y + 91, f"{first:03}–{last:03}", 12, MONO, ink, "right")
            self.jump(key, x, y, card_width, 120)
        self.end()

    def roster(self, grouped):
        self.start("roster", "참가사", "roster")
        self.pdf.addOutlineEntry("참가사", "roster")
        self.label(LEFT - 2, 32, "참가사", 44, "Display")
        gutter = 14
        column_width = (RIGHT - LEFT - 5 * gutter) / 6
        origin = [LEFT + column * (column_width + gutter) for column in range(6)]
        row_top, leading = 109, 10.85
        brand, young, specialist = (
            "디자인브랜드", "영 디자이너 프로모션", "디자인 스페셜리스트",
        )

        def heading(category, column, y):
            self.label(origin[column], y, category, 11, "Display",
                       CATEGORIES[category][2], max_width=column_width + 13)

        def names(items, column, y):
            x = origin[column]
            for index, item in enumerate(items):
                top = y + index * leading
                width = self.label(x, top, item["name"], 9.3, max_width=column_width)
                self.jump(item["slug"], x, top - 1, width + 2, leading)
            return y + len(items) * leading

        heading(brand, 0, 87)
        heading(young, 4, 87)
        brands = grouped[brand]
        for column in range(4):
            first = (len(brands) * column + 2) // 4
            last = (len(brands) * (column + 1) + 2) // 4
            names(brands[first:last], column, row_top)
        young_designers, specialists = grouped[young], grouped[specialist]
        halfway = min(len(young_designers), (len(young_designers) + len(specialists) + 3) // 2)
        names(young_designers[:halfway], 4, row_top)
        header_top = names(young_designers[halfway:], 5, row_top) + 7
        heading(specialist, 5, header_top)
        names(specialists, 5, header_top + 19)
        self.label(RIGHT, 482, "003", 9, MONO, MUTED, "right")
        self.end()

    def section_cover(self, category, key, profiles):
        self.start("section", category, key, CATEGORIES[category][2])
        self.pdf.addOutlineEntry(category, key, level=0, closed=True)
        paths = list(dict.fromkeys(asset["path"] for item in profiles for asset in item["work"]["images"]))
        collage = build_collage([ROOT / path for path in paths], CATEGORIES[category][3])
        stream = BytesIO()
        collage.save(stream, format="JPEG", quality=85, optimize=True)
        stream.seek(0)
        self.pdf.drawImage(ImageReader(stream), 0, 0, W, H)
        record = self.records[-1]
        record["photo_count"] = 1
        record["photo_boxes"] = [[0, 0, round(W, 3), round(H, 3)]]
        record["collage_count"] = len(paths)
        size = 59
        self.label(W / 2, (H - size) / 2, category, size, "Display",
                   "#FFFCF3", "center", max_width=RIGHT - LEFT - 25)
        self.end()

    def info_card(self, item, x, y, width, height, fill):
        self.rect(x, y, width, height, fill, TILE_RADIUS)
        pad = 17
        work = item["work"]
        content_width = width - 2 * pad
        for index, row in enumerate(wrap(work["title"], content_width, 14.5, "Display", 2)):
            self.label(x + pad, y + 12 + index * 16, row, 14.5, "Display")
        for index, row in enumerate(wrap(work["text"], content_width, 10.3, "Body", 4)):
            self.label(x + pad, y + 46 + index * 14, row, 10.3, "Body")

    def participant(self, item, variant_seed):
        name, slug, kind = item["name"], item["slug"], item["kind"]
        _, fill, _, vivid = CATEGORIES[item["category"]]
        self.start(kind, name, slug)
        self.pdf.addOutlineEntry(name, slug, level=1)
        category = " · ".join(item["categories"])
        category_width = measure(category, "Bold", 10)
        self.rect(LEFT, 21, category_width + 16, 18, vivid, 2)
        self.label(LEFT + 8, 25, category, 10, "Bold", PAPER if vivid == SDF_BLUE else INK)
        self.label(LEFT - 2, 46, name, 43, "Display", max_width=RIGHT - LEFT)
        if item["name_en"] and item["name_en"].casefold() != name.casefold():
            self.label(LEFT, 93, item["name_en"], 11, HELVETICA, MUTED, max_width=RIGHT - LEFT)
        work = item["work"]
        assets = work["images"][:4]
        if not assets:
            raise RuntimeError(f"No work photo available for {name}.")
        if len(assets) == 1:
            assets = [assets[0], {**assets[0], "detail": True}]
        record = self.records[-1]
        record["sources"] = {
            "work": work.get("source"), "publisher": work.get("source_name"),
            "credit": work.get("credit"), "date": work.get("date"),
            "caption": work.get("caption_source") or work.get("source"),
            "related": work.get("secondary"), "program": item["official_links"],
            "map": item.get("map"),
        }
        tiles, caption = plan_bento([aspect(asset) for asset in assets], BOUNDS, variant_seed)
        for index, (x, y, width, height) in tiles:
            pixels = int(min(1400, max(650, width * 3.23)))
            if not self.photo(assets[index], x, y, width, height, fill, pixels=pixels):
                raise RuntimeError(f"Could not fill the photo cell for {name}: {assets[index]['path']}")
        x, y, width, height = caption
        record["caption_box"] = [round(n, 3) for n in (x, y, x + width, y + height)]
        self.info_card(item, *caption, fill)
        self.label(RIGHT, 482, f"{len(self.records):03}", 9, MONO, MUTED, "right")
        self.end()

    def build(self):
        grouped = defaultdict(list)
        for item in self.pages:
            grouped[item["category"]].append(item)
        sections, next_page = [], 4
        for index, category in enumerate(CATEGORIES):
            rows = grouped[category]
            if rows:
                if category != "서울디자인스팟":
                    rows.sort(key=lambda item: item["name"].casefold())
                sections.append((category, next_page, next_page + len(rows), f"section-{index}"))
                next_page += len(rows) + 1
        self.cover()
        self.contents(sections)
        self.roster(grouped)
        for category, _, _, key in sections:
            rows = grouped[category]
            self.section_cover(category, key, rows)
            for variant_seed, item in enumerate(rows):
                self.participant(item, variant_seed)
        self.pdf.save()
        with pymupdf.open(self.output) as document:
            document.set_pagelayout("SinglePage")
            document.xref_set_key(document.pdf_catalog(), "OpenAction",
                                  f"[{document.page_xref(0)} 0 R /Fit]")
            document.saveIncr()
        result = {
            "width_mm": WIDTH_MM, "height_mm": HEIGHT_MM, "pages": self.records,
            "failed_assets": sorted(self.failed),
        }
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        self.manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        missing = [rec["name"] for rec in self.records if rec["kind"] in {"brand", "spot"} and not rec["photo_count"]]
        print(f"{self.output} · {len(self.records)} pages · {len(self.pages)} profiles")
        if missing:
            print(f"Missing work images ({len(missing)}): " + ", ".join(missing))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT / "sdf-2026-book.pdf")
    parser.add_argument("--manifest", type=Path, default=OUT / "sdf-2026-layout.json")
    parser.add_argument("--font-dir", type=Path, default=DATA / "fonts")
    parser.add_argument("--exhibitors", type=Path, default=DATA / "exhibitors.json")
    parser.add_argument("--spots", type=Path, default=DATA / "seoul-design-spots.json")
    parser.add_argument("--floor-supplement", type=Path, default=DATA / "floor-plan-supplement.json")
    args = parser.parse_args()
    register_fonts(args.font_dir)
    official = load_json(args.exhibitors)
    spots = load_json(args.spots)
    floor = load_json(args.floor_supplement)
    projects = [*load_json(DATA / "research-projects.json", []),
                *load_json(DATA / "additional-projects.json", [])]
    missing = load_json(DATA / "catalog-work-supplement.json", [])
    floor_projects = load_json(DATA / "floor-projects.json", [])
    if len({item["slug"] for item in official["exhibitors"]}) != official["expected_count"]:
        raise SystemExit("Official exhibitor roster is incomplete.")
    if len({item["name_ko"] for item in spots["spots"]}) != spots["expected_count"]:
        raise SystemExit("Curated spot roster is incomplete.")
    pages = [
        *brand_data(official["exhibitors"], floor["entries"], projects, missing, floor_projects),
        *spot_data(spots["spots"]),
    ]
    add_work_photos(pages, [
        *load_json(DATA / "fill-work-images-a.json", []),
        *load_json(DATA / "fill-work-images-b.json", []),
    ])
    apply_caption_edits(pages, load_json(DATA / "caption-edits.json", []))
    Book(args.output, args.manifest, pages).build()


if __name__ == "__main__":
    main()
