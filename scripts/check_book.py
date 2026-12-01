#!/usr/bin/env python3
"""Verify a book PDF and optionally render a page or spread contact sheet."""

import argparse
from collections import Counter
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw


POINTS_PER_MM = 72 / 25.4
SIZE_TOLERANCE_MM = 0.5


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def inspect_pdf(pdf, args):
    errors = []
    page_sizes = Counter()
    unexpected_sizes = []
    textless_pages = []
    text_by_page = []
    internal_links = 0
    web_links = 0

    for number, page in enumerate(pdf, start=1):
        width = page.rect.width / POINTS_PER_MM
        height = page.rect.height / POINTS_PER_MM
        page_sizes[(round(width, 1), round(height, 1))] += 1
        if args.expect_mm:
            expected_width, expected_height = args.expect_mm
            if max(abs(width - expected_width), abs(height - expected_height)) > SIZE_TOLERANCE_MM:
                unexpected_sizes.append(number)

        page_text = " ".join(page.get_text().split())
        text_by_page.append(page_text)
        if not page_text:
            textless_pages.append(number)

        for link in page.get_links():
            if link["kind"] == pymupdf.LINK_GOTO:
                internal_links += 1
            elif link["kind"] == pymupdf.LINK_URI and link.get("uri", "").startswith(("https://", "http://")):
                web_links += 1

    if args.expect_pages and pdf.page_count != args.expect_pages:
        errors.append(f"Expected {args.expect_pages} pages, found {pdf.page_count}.")
    if unexpected_sizes:
        expected_width, expected_height = args.expect_mm
        pages = ", ".join(map(str, unexpected_sizes))
        errors.append(f"Expected {expected_width:g} × {expected_height:g} mm on pages {pages}.")
    if web_links < args.min_web_links:
        errors.append(f"Expected at least {args.min_web_links} web links, found {web_links}.")
    for phrase in args.contains:
        normalized = " ".join(phrase.split())
        if not any(normalized in page_text for page_text in text_by_page):
            errors.append(f"Could not extract the expected text {phrase!r}.")

    print(f"Pages: {pdf.page_count}")
    for (width, height), count in page_sizes.items():
        print(f"Dimensions: {width:g} × {height:g} mm ({count} pages)")
    print(f"Links: {web_links} web, {internal_links} internal page jumps")
    if textless_pages:
        print("Pages without extractable text: " + ", ".join(map(str, textless_pages)))
    return errors


def contact_sheet(pdf, path, first, last, paired):
    thumbnail_width = 142
    thumbnail_height = 188
    gutter = 3
    margin = 20
    row_spacing = 34
    columns = 3 if paired else 5
    tile_width = 2 * thumbnail_width + gutter if paired else thumbnail_width

    if paired:
        slots = [(None, 1)]
        slots.extend((left, left + 1) for left in range(2, pdf.page_count + 1, 2))
    else:
        slots = [(number,) for number in range(1, pdf.page_count + 1)]

    spreads = [
        tuple(number if number and first <= number <= last else None for number in slot)
        for slot in slots
        if any(number and first <= number <= last for number in slot)
    ]
    columns = min(columns, len(spreads))
    rows = (len(spreads) + columns - 1) // columns
    width = margin + columns * (tile_width + margin)
    height = margin + rows * (thumbnail_height + row_spacing)
    sheet = Image.new("RGB", (width, height), "#e9e6e1")
    draw = ImageDraw.Draw(sheet)

    for position, spread in enumerate(spreads):
        row, column = divmod(position, columns)
        left = margin + column * (tile_width + margin)
        top = margin + row * (thumbnail_height + row_spacing)
        for slot, number in enumerate(spread):
            if number is None:
                continue

            page = pdf[number - 1]
            zoom = min(thumbnail_width / page.rect.width, thumbnail_height / page.rect.height)
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB)
            thumbnail = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            x = left + slot * (thumbnail_width + gutter)
            x += (thumbnail_width - thumbnail.width) // 2
            y = top + (thumbnail_height - thumbnail.height) // 2
            sheet.paste(thumbnail, (x, y))

        label = " + ".join(str(number) for number in spread if number is not None)
        draw.text((left, top + thumbnail_height + 5), label, fill="#3a3632")

    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)
    print(f"Contact sheet: {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--expect-pages", type=positive_int)
    parser.add_argument("--expect-mm", nargs=2, type=float, metavar=("WIDTH", "HEIGHT"))
    parser.add_argument("--contains", action="append", default=[], help="expected extractable phrase, repeatable")
    parser.add_argument("--min-web-links", type=int, default=0)
    parser.add_argument("--contact-sheet", type=Path)
    parser.add_argument("--first", type=positive_int, default=1, help="first thumbnail page, inclusive")
    parser.add_argument("--last", type=positive_int, help="last thumbnail page, inclusive")
    parser.add_argument("--paired", action="store_true", help="render the cover and facing pages together")
    args = parser.parse_args()

    with pymupdf.open(args.pdf) as pdf:
        if not pdf.is_pdf or pdf.page_count == 0:
            parser.error("a PDF with at least one page is required")
        errors = inspect_pdf(pdf, args)
        if args.contact_sheet:
            last = args.last or pdf.page_count
            if not args.first <= last <= pdf.page_count:
                parser.error(f"contact sheet page range must be within 1–{pdf.page_count}")
            contact_sheet(pdf, args.contact_sheet, args.first, last, args.paired)

    for error in errors:
        print(f"Check failed: {error}")
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
