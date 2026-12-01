#!/usr/bin/env python3
"""Audit the landscape book against its page manifest and source catalogues."""

import argparse
from collections import Counter, defaultdict
from itertools import combinations, pairwise
import json
import math
from pathlib import Path
import re
import unicodedata

from PIL import Image, ImageDraw
import pymupdf


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output/pdf"
PAGE_SIZE_MM = (265, 180)
POINTS_PER_MM = 72 / 25.4
PAGE_KINDS = {"cover", "contents", "roster", "section", "brand", "spot"}
SECTION_NAMES = {"디자인브랜드", "영 디자이너 프로모션", "디자인 스페셜리스트", "서울디자인스팟"}
VISIBLE_PROFILE_LINKS = {"목차", "차례", "작업 출처", "지도", "장소 지도", "관련 자료", "참가 페이지", "부스배치도", "브랜드관", "헤이팝"}
PROFILE_KINDS = {"brand", "spot"}
TEXT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
MIN_PHOTO_SIDE_MM = 14
MIN_PHOTO_PIXELS = 96
BENTO_BOUNDS = pymupdf.Rect(34, 116, PAGE_SIZE_MM[0] * POINTS_PER_MM - 34, 466)
BENTO_GAP = 10
GEOMETRY_TOLERANCE = 0.05
VIEW_COMMAND = re.compile(r"/(Fit\w*|XYZ)(?=\s|\])")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def catalogue():
    brands = defaultdict(set)
    for row in read_json(ROOT / "data/exhibitors.json")["exhibitors"]:
        brands[row["name_ko"]].add(row["slug"])
    for row in read_json(ROOT / "data/floor-plan-supplement.json")["entries"]:
        brands.setdefault(row["name_ko"], set())
    spots = read_json(ROOT / "data/seoul-design-spots.json")["spots"]
    return {"brand": dict(brands), "spot": {row["name_ko"]: set() for row in spots}}


def normalize(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def check_manifest(pdf, manifest, expected, errors):
    if (manifest.get("width_mm"), manifest.get("height_mm")) != PAGE_SIZE_MM:
        errors.append("Manifest dimensions must be 265 × 180 mm.")

    records = manifest["pages"]
    if [record["page"] for record in records] != list(range(1, len(pdf) + 1)):
        errors.append("Manifest must describe each PDF page once and in PDF order.")

    kinds = Counter(record["kind"] for record in records)
    print("Page counts: " + ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items())))
    expected_total = 3 + len(SECTION_NAMES) + sum(map(len, expected.values()))
    if len(pdf) != expected_total:
        errors.append(f"Expected {expected_total} pages, found {len(pdf)}.")
    if [record["kind"] for record in records[:3]] != ["cover", "contents", "roster"]:
        errors.append("Pages 1–3 must be the cover, contents, and participant roster.")
    if any(kinds[kind] != 1 for kind in ("cover", "contents", "roster")):
        errors.append("The book requires one cover, one contents page, and one participant roster.")
    for record in records:
        if record["kind"] == "contents" and record["name"] != "목차":
            errors.append("The contents page must be titled 목차.")
        if record["kind"] == "roster" and record["name"] != "참가사":
            errors.append("The participant roster must be titled 참가사.")
    sections = Counter(record["name"] for record in records if record["kind"] == "section")
    if sections != Counter(SECTION_NAMES):
        errors.append("The book requires one opening page for each of its four sections.")
    if len(records) > 3 and records[3]["kind"] != "section":
        errors.append("The first section must open immediately after the participant roster.")
    for index, record in enumerate(records):
        if record["kind"] != "section":
            continue
        profile_kind = "spot" if record["name"] == "서울디자인스팟" else "brand"
        if index + 1 >= len(records) or records[index + 1]["kind"] != profile_kind:
            errors.append(f"Page {record['page']} must be followed by a {profile_kind} profile.")
    for kind in kinds.keys() - PAGE_KINDS:
        errors.append(f"Unknown manifest page kind: {kind!r}.")
    if len(expected["spot"]) != 40:
        errors.append("The source catalogue must include all 40 Seoul Design Spots.")

    for kind, names in expected.items():
        group = [record for record in records if record["kind"] == kind]
        seen = Counter(record["name"] for record in group)
        seen_slugs = Counter(record.get("slug") for record in group if record.get("slug"))
        for name in sorted(names.keys() - seen.keys()):
            errors.append(f"Missing {kind} page for {name}.")
        for name, count in seen.items():
            if name not in names:
                errors.append(f"Unexpected {kind} page for {name}.")
            elif count != 1:
                errors.append(f"Found {count} {kind} pages for {name}.")
        for slug, count in seen_slugs.items():
            if count != 1:
                errors.append(f"Found {count} {kind} pages with slug {slug!r}.")
        for record in group:
            slugs = names.get(record["name"])
            if slugs and record.get("slug") not in slugs:
                errors.append(f"Wrong roster slug on page {record['page']} for {record['name']}.")
    return records


def destination_policy(document, xref, key):
    if not 0 < xref < document.xref_length():
        return None
    key_type, value = document.xref_get_key(xref, key)
    if key_type == "null":
        return None
    if key_type == "xref":
        return destination_policy(document, int(value.split()[0]), "D")
    if key_type == "dict":
        return destination_policy(document, xref, f"{key}/D")
    view = VIEW_COMMAND.search(value)
    if key_type != "array" or view is None:
        return "unknown destination"
    if view[1] != "XYZ":
        return view[1]
    parameters = value[view.end():].rstrip("] ").split()
    if len(parameters) != 3:
        return "invalid XYZ"
    if parameters[-1] == "null":
        return "XYZ preserve zoom"
    try:
        zoom = float(parameters[-1])
    except ValueError:
        return "invalid XYZ"
    if not math.isfinite(zoom) or zoom < 0:
        return "invalid XYZ"
    return "XYZ preserve zoom" if zoom == 0 else f"XYZ {zoom:g}×"


def check_navigation(pdf, records, errors):
    catalog = pdf.pdf_catalog()
    if pdf.xref_get_key(catalog, "PageLayout") != ("name", "/SinglePage"):
        errors.append("PDF catalog /PageLayout must be /SinglePage.")
    policies = Counter()
    opening_policy = destination_policy(pdf, catalog, "OpenAction")
    if opening_policy:
        policies[opening_policy] += 1

    outline = pdf.get_toc(simple=False)
    outline_targets = set()
    for _, _, number, location in outline:
        if not 1 <= number <= len(pdf):
            errors.append(f"Outline destination outside the book: page {number}.")
            continue
        outline_targets.add(number)
        xref = location["xref"]
        policy = destination_policy(pdf, xref, "Dest") or destination_policy(pdf, xref, "A/D")
        policies[policy or "unknown destination"] += 1

    missing_outline = [record["page"] for record in records
                       if record["kind"] in {"roster", "section", *PROFILE_KINDS}
                       and record["page"] not in outline_targets]
    if missing_outline:
        errors.append("Missing outline entries for pages " + ", ".join(map(str, missing_outline)) + ".")

    links_by_page = Counter()
    targets_by_page = defaultdict(set)
    web_links_by_page = Counter()
    index_pages = {record["page"] for record in records if record["kind"] in {"contents", "roster"}}
    roster_pages = {record["page"] for record in records if record["kind"] == "roster"}
    roster_names = {record["page"]: record["name"] for record in records if record["kind"] == "brand"}
    for number, page in enumerate(pdf, 1):
        roster_boxes = []
        roster_text = page.get_textpage() if number in roster_pages else None
        for link in page.get_links():
            links_by_page[number] += link["kind"] == pymupdf.LINK_GOTO
            web_links_by_page[number] += link["kind"] == pymupdf.LINK_URI
            if link["kind"] != pymupdf.LINK_GOTO:
                continue
            targets_by_page[number].add(link["page"] + 1)
            if not 0 <= link["page"] < len(pdf) or not page.rect.contains(link["from"]):
                errors.append(f"Invalid jump on page {number}.")
            xref = link["xref"]
            policy = destination_policy(pdf, xref, "Dest") or destination_policy(pdf, xref, "A/D")
            policies[policy or "unknown destination"] += 1
            if number in index_pages and policy != "Fit":
                errors.append(f"Index page {number} has a jump without page fitting.")
            if number in roster_pages and link["page"] + 1 in roster_names:
                name = roster_names[link["page"] + 1]
                box = link["from"]
                roster_boxes.append(box)
                if normalize(name) not in normalize(page.get_textbox(box, textpage=roster_text)):
                    errors.append(f"Roster jump to {name} does not cover its participant name.")
        if any(overlaps(first, second) for first, second in combinations(roster_boxes, 2)):
            errors.append(f"Roster page {number} has overlapping participant links.")

    contents_targets = {record["page"] for record in records if record["kind"] in {"roster", "section"}}
    roster_targets = set(roster_names)
    for record in records:
        page = record["page"]
        if record["kind"] == "contents":
            if links_by_page[page] != 5 or targets_by_page[page] != contents_targets:
                errors.append(f"Contents page {page} must link directly to the roster and four section covers.")
            if web_links_by_page[page]:
                errors.append(f"Contents page {page} has external source links.")
        elif record["kind"] == "roster":
            if links_by_page[page] != len(roster_targets) or targets_by_page[page] != roster_targets:
                errors.append(f"Roster page {page} must link once to each participant page.")
        elif record["kind"] == "cover" and links_by_page[page]:
            errors.append(f"Cover page {page} has an internal jump.")
        elif record["kind"] in PROFILE_KINDS and links_by_page[page]:
            errors.append(f"Profile page {page} has an in-page navigation link.")
    invalid = [policy for policy in policies if policy != "Fit" and not policy.startswith("XYZ ")]
    if invalid:
        errors.append("Unsupported zoom policies: " + ", ".join(invalid) + ".")
    if len(policies) > 1:
        errors.append("Internal navigation uses more than one page zoom policy.")
    print(f"Navigation: {sum(links_by_page.values())} internal links, {len(outline)} outline entries, "
          f"{sum(web_links_by_page.values())} web links, opening view {opening_policy or 'viewer default'}.")
    if policies:
        print("Destination zoom: " + ", ".join(f"{kind} ({count})" for kind, count in policies.items()))


def overlaps(first, second, tolerance=1):
    shared = first & second
    return shared.width > tolerance and shared.height > tolerance


def matched_images(boxes, available):
    matches = []
    for box in boxes:
        candidates = []
        for index, (rect, pixels) in enumerate(available):
            coverage = (box & rect).get_area() / min(box.get_area(), rect.get_area())
            if coverage >= 0.85:
                distance = abs((box.x0 + box.x1) - (rect.x0 + rect.x1))
                distance += abs((box.y0 + box.y1) - (rect.y0 + rect.y1))
                candidates.append((distance, index))
        if not candidates:
            continue
        _, index = min(candidates)
        rect, pixels = available.pop(index)
        matches.append((box & rect, pixels))
    return matches


def check_photos(page, record, errors, warnings):
    photos = record["photo_count"]
    label = f"Page {record['page']} {record['name']}"
    if type(photos) is not int or photos < 0:
        errors.append(f"{label} has an invalid photo count.")
        return []

    if photos == 0:
        warnings["missing"].append(label)
        return []

    available = []
    for info in page.get_image_info():
        rect = pymupdf.Rect(info["bbox"])
        if not rect.is_empty and rect.intersects(page.rect):
            available.append((rect, min(info["width"], info["height"])))

    boxes = [pymupdf.Rect(box) for box in record.get("photo_boxes", [])]
    if "photo_boxes" in record:
        if len(boxes) != photos or any(box.is_empty or not page.rect.contains(box) for box in boxes):
            errors.append(f"{label} has invalid or missing photo bounds.")
            return []
        if any(overlaps(first, second) for first, second in combinations(boxes, 2)):
            warnings["overlap"].append(label)
        matches = matched_images(boxes, available)
    else:
        matches = available
        if any(overlaps(first, second) for (first, _), (second, _) in combinations(available, 2)):
            warnings["overlap"].append(label)

    if len(matches) < photos:
        errors.append(f"{label} marks {photos} work photos but only {len(matches)} matched PDF images.")
    usable = [rect for rect, pixels in matches
              if pixels >= MIN_PHOTO_PIXELS
              and min(rect.width, rect.height) >= MIN_PHOTO_SIDE_MM * POINTS_PER_MM]
    if len(usable) < photos:
        warnings["small"].append(f"{label} ({len(usable)}/{photos} photos meet the size threshold)")
    return [rect for rect, _ in matches]


def grid_void(bounds, cells):
    # Half a gutter from neighboring cells meets at the middle of a valid gap.
    pad = BENTO_GAP / 2 + GEOMETRY_TOLERANCE
    expanded = [(cell + (-pad, -pad, pad, pad)) & bounds for cell in cells]
    x_edges = sorted({bounds.x0, bounds.x1, *(x for cell in expanded for x in (cell.x0, cell.x1))})
    y_edges = sorted({bounds.y0, bounds.y1, *(y for cell in expanded for y in (cell.y0, cell.y1))})
    for left, right in pairwise(x_edges):
        if right - left <= GEOMETRY_TOLERANCE:
            continue
        for top, bottom in pairwise(y_edges):
            if bottom - top <= GEOMETRY_TOLERANCE:
                continue
            point = pymupdf.Point((left + right) / 2, (top + bottom) / 2)
            if not any(cell.contains(point) for cell in expanded):
                return point
    return None


def check_bento(record, photo_boxes, errors):
    label = f"Page {record['page']} {record['name']}"
    if len(photo_boxes) < 2:
        errors.append(f"{label} must show at least two image cells.")

    if not record.get("caption_box"):
        errors.append(f"{label} is missing caption geometry for the Bento grid.")
        return
    cells = [*photo_boxes, pymupdf.Rect(record["caption_box"])]
    bounds = BENTO_BOUNDS + (-GEOMETRY_TOLERANCE, -GEOMETRY_TOLERANCE,
                            GEOMETRY_TOLERANCE, GEOMETRY_TOLERANCE)
    if any(cell.is_empty or not bounds.contains(cell) for cell in cells):
        errors.append(f"{label} has cells outside the Bento grid.")
        return
    if any(overlaps(first, second, GEOMETRY_TOLERANCE) for first, second in combinations(cells, 2)):
        errors.append(f"{label} has overlapping Bento cells.")
    point = grid_void(BENTO_BOUNDS, cells)
    if point is not None:
        errors.append(f"{label} has an empty Bento area near ({point.x:.1f}, {point.y:.1f}) pt.")


def check_roster(page, lines, expected_names, errors):
    labels = {normalize(line) for line in lines}
    if normalize("참가사") not in labels:
        errors.append("The participant roster has no extractable 참가사 title.")
    if page.get_image_info():
        errors.append("The participant roster must consist of text.")
    names = sorted(name for name in expected_names if normalize(name) not in labels)
    if names:
        errors.append(f"The participant roster is missing {len(names)} names: {', '.join(names)}.")


def check_pages(pdf, records, expected, errors, warnings):
    for number, page in enumerate(pdf, 1):
        actual = (page.rect.width / POINTS_PER_MM, page.rect.height / POINTS_PER_MM)
        if any(abs(measured - target) > 0.3 for measured, target in zip(actual, PAGE_SIZE_MM)):
            errors.append(f"Page {number} is {actual[0]:.2f} × {actual[1]:.2f} mm.")

    profile_records = [record for record in records if record["kind"] in PROFILE_KINDS]
    caption_profile = next((record for record in profile_records if "caption_box" in record), None)
    caption_box = caption_profile["caption_box"] if caption_profile else None
    for record in records:
        if not 1 <= record["page"] <= len(pdf):
            continue
        page = pdf[record["page"] - 1]
        lines = [line["spans"] for block in page.get_text("dict", flags=TEXT_FLAGS)["blocks"]
                 for line in block.get("lines", [])]
        spans = [span for line in lines for span in line]
        labels = [" ".join(span["text"].split()) for span in spans]
        if record["kind"] == "cover":
            if {"차례 열기", "목차 열기"} & set(labels):
                errors.append("The cover shows a visible contents link label.")
            continue
        if record["kind"] == "contents":
            if "목차" not in labels or "차례" in labels:
                errors.append("The contents page must show the title 목차.")
            if {"자료", "공식 참가사", "부스배치도"} & set(labels) or labels.count("서울디자인스팟") != 1:
                errors.append("The contents page must show the place category once and omit the old source row.")
            continue
        if record["kind"] == "roster":
            grouped = ["".join(span["text"] for span in line) for line in lines]
            check_roster(page, [*grouped, *labels], expected["brand"], errors)
            continue
        if record["kind"] not in {"section", *PROFILE_KINDS}:
            continue
        if normalize(record["name"]) not in normalize(page.get_text()):
            errors.append(f"Page {record['page']} has no extractable name for {record['name']}.")
        if record["kind"] == "section":
            check_section_cover(page, record, spans, errors)
        else:
            link_labels = set(labels) & VISIBLE_PROFILE_LINKS
            if link_labels:
                errors.append(f"Page {record['page']} shows link labels: {', '.join(sorted(link_labels))}.")
            if caption_profile:
                check_caption_box(page, record, caption_box, spans, errors)
        photo_boxes = check_photos(page, record, errors, warnings)
        if record["kind"] in PROFILE_KINDS:
            check_bento(record, photo_boxes, errors)


def check_caption_box(page, record, expected, spans, errors):
    box = record.get("caption_box")
    label = f"Page {record['page']} {record['name']}"
    if box != expected:
        errors.append(f"{label} must use the same caption rectangle as every profile.")
        return
    rect = pymupdf.Rect(box)
    if rect.is_empty or not page.rect.contains(rect):
        errors.append(f"{label} has an invalid caption rectangle.")
        return
    if rect.x0 < page.rect.width / 2 or rect.y0 < page.rect.height / 2 or abs(rect.height - 117) > 4:
        errors.append(f"{label} must use a lower-right caption rectangle about 117 pt high.")
    unassigned = [span for span in spans
                  if rect.contains(pymupdf.Point(span["origin"]))
                  and span.get("alpha", 255) > 0 and span["text"].strip()]
    for text_kind, top, size, spacing, max_rows, has_character in (
        ("title", 12, 14.5, 16, 2, str.isalnum),
        ("body description", 46, 10.3, 14, 4, str.isalpha),
    ):
        for row in range(max_rows):
            baseline = rect.y0 + top + row * spacing + 0.8 * size
            current_row = sorted((span for span in unassigned
                                  if abs(span["origin"][1] - baseline) <= 0.25
                                  and abs(span["size"] - size) <= 0.1),
                                 key=lambda span: span["origin"][0])
            cursor = rect.x0 + 17
            text = ""
            for span in current_row:
                span_box = pymupdf.Rect(span["bbox"])
                if abs(span["origin"][0] - cursor) <= 1 and rect.contains(span_box):
                    text += span["text"]
                    cursor = span_box.x1
                    unassigned.remove(span)
            if row == 0 and not any(map(has_character, text)):
                errors.append(f"{label} is missing a caption {text_kind}.")
    if unassigned:
        extra = ", ".join(span["text"].strip() for span in unassigned)
        errors.append(f"{label} has caption text outside the title and body rows: {extra}.")
    if any(overlaps(rect, pymupdf.Rect(photo)) for photo in record.get("photo_boxes", [])):
        errors.append(f"{label} shows a photo overlapping the caption rectangle.")


def check_section_cover(page, record, spans, errors):
    label = f"Section cover {record['page']} {record['name']}"
    if record["photo_count"] != 1:
        errors.append(f"{label} must contain one rendered collage.")
    collage_count = record.get("collage_count")
    if collage_count is not None and (type(collage_count) is not int or collage_count < 2):
        errors.append(f"{label} must use multiple source photos in the collage.")

    display = [span for span in spans if span["size"] >= 24 and span.get("alpha", 255) >= 200]
    if normalize(record["name"]) not in normalize(" ".join(span["text"] for span in display)):
        errors.append(f"{label} is missing a legible display title.")
        return
    box = pymupdf.Rect(display[0]["bbox"])
    for span in display[1:]:
        box |= pymupdf.Rect(span["bbox"])
    midpoint = (box.tl + box.br) / 2
    if (abs(midpoint.x - page.rect.width / 2) > page.rect.width * 0.10
            or abs(midpoint.y - page.rect.height / 2) > page.rect.height * 0.20):
        errors.append(f"{label} title is away from the center of the page.")


def preview(pdf, records, path, pages):
    if pages is None:
        samples = [1, 2, 3, *(record["page"] for record in records if record["kind"] == "section")]
        for kind in ("brand", "spot"):
            numbers = [record["page"] for record in records if record["kind"] == kind]
            if numbers:
                samples.extend((numbers[0], numbers[len(numbers) // 2], numbers[-1]))
        pages = sorted(set(samples))
    if any(not 1 <= number <= len(pdf) for number in pages):
        raise ValueError("Preview page numbers must fall within the PDF page range.")

    columns = min(2, len(pages))
    tile_width, tile_height = 720, 490
    margin = 24
    rows = (len(pages) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * (tile_width + margin) + margin,
                              rows * (tile_height + 46) + margin), "#e8e6e1")
    draw = ImageDraw.Draw(sheet)
    for index, number in enumerate(pages):
        row, column = divmod(index, columns)
        left = margin + column * (tile_width + margin)
        top = margin + row * (tile_height + 46)
        page = pdf[number - 1]
        zoom = min(tile_width / page.rect.width, tile_height / page.rect.height)
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB)
        image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
        sheet.paste(image, (left, top))
        draw.text((left, top + tile_height + 10), f"PAGE {number:03d}", fill="#43403d")

    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)
    print(f"Preview: {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", nargs="?", type=Path, default=OUTPUT / "sdf-2026-book.pdf")
    parser.add_argument("--manifest", type=Path, default=OUTPUT / "sdf-2026-layout.json")
    parser.add_argument("--preview", type=Path, help="render a contact sheet to this path")
    parser.add_argument("--preview-pages", nargs="+", type=int, help="PDF page numbers for the sheet")
    parser.add_argument("--require-photos", action="store_true", help="fail if a profile lacks a work photo")
    args = parser.parse_args()

    errors, warnings = [], defaultdict(list)
    with pymupdf.open(args.pdf) as pdf:
        if not pdf.is_pdf or not len(pdf):
            parser.error("a PDF with at least one page is required")
        expected = catalogue()
        records = check_manifest(pdf, read_json(args.manifest), expected, errors)
        check_pages(pdf, records, expected, errors, warnings)
        check_navigation(pdf, records, errors)
        if args.preview:
            preview(pdf, records, args.preview, args.preview_pages)

    for kind, labels in warnings.items():
        descriptions = {"missing": "profiles without work photos", "overlap": "profiles with overlapping photos",
                        "small": "profiles with small or low-resolution photos"}
        print(f"Photo review: {len(labels)} {descriptions[kind]}.")
        for label in labels:
            print(f"  {label}")
    if args.require_photos and warnings["missing"]:
        errors.append(f"{len(warnings['missing'])} profiles have no work photos.")

    for error in errors:
        print(f"Check failed: {error}")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
