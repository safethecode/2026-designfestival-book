"""Fit participant photographs around a fixed landscape caption."""

from itertools import permutations
from math import exp, isfinite, sqrt
from random import Random


Rect = tuple[float, float, float, float]
Photo = tuple[int, Rect]
GAP = 10.0
CAPTION_HEIGHT = 117.0
CAPTION_LEFT = 0.59


def split(rect: Rect, fractions: tuple[float, ...], axis: int) -> tuple[Rect, ...]:
    x, y, width, height = rect
    cells = []
    if axis == 0:
        available = width - (len(fractions) - 1) * GAP
        for fraction in fractions:
            span = available * fraction
            cells.append((x, y, span, height))
            x += span + GAP
    else:
        available = height - (len(fractions) - 1) * GAP
        for fraction in fractions:
            span = available * fraction
            cells.append((x, y, width, span))
            y += span + GAP
    return tuple(cells)


def partitions(rect: Rect, count: int) -> tuple[tuple[Rect, ...], ...]:
    if count == 1:
        return ((rect,),)

    equal = (1 / count,) * count
    options = []
    for axis in (0, 1):
        options.append(split(rect, equal, axis))
        if count == 2:
            for share in (0.44, 0.56, 0.61, 0.39):
                options.append(split(rect, (share, 1 - share), axis))
        else:
            leading, trailing = split(rect, (0.54, 0.46), axis)
            options.append((leading, *split(trailing, (0.5, 0.5), 1 - axis)))
            leading, trailing = split(rect, (0.46, 0.54), axis)
            options.append((*split(leading, (0.5, 0.5), 1 - axis), trailing))
    return tuple(options)


def candidate_groups(count: int, bounds: Rect, caption: Rect) -> tuple[list[tuple[Rect, ...]], ...]:
    x, y, width, height = bounds
    caption_x, caption_y, caption_width, _ = caption
    left_width = caption_x - x - GAP
    upper_height = caption_y - y - GAP
    left = (x, y, left_width, height)
    upper = (x, y, width, upper_height)
    upper_right = (caption_x, y, caption_width, upper_height)
    lower_left = (x, caption_y, left_width, CAPTION_HEIGHT)
    minimum = min(77.0, left_width / 3.5, upper_height / 3.5)
    groups = []
    for first, second in ((left, upper_right), (upper, lower_left)):
        for first_count in range(1, count):
            second_count = count - first_count
            options = [
                (*first_cells, *second_cells)
                for first_cells in partitions(first, first_count)
                for second_cells in partitions(second, second_count)
                if min(min(cell[2:]) for cell in (*first_cells, *second_cells)) >= minimum
            ]
            if options:
                groups.append(options)
    return tuple(groups)


def retention(aspect: float, rect: Rect) -> float:
    ratio = rect[2] / rect[3]
    return min(aspect, ratio) / max(aspect, ratio)


def plan_bento(aspects: list[float], bounds: Rect, variant_seed: int = 0) -> tuple[list[Photo], Rect]:
    """Return up to four source-indexed pictures and one fixed caption rectangle.

    Coordinates use a top-left origin. Cell proportions favor retaining as much
    of the source as possible when cropping to fill.
    """
    x, y, width, height = bounds
    if not all(map(isfinite, bounds)) or width * CAPTION_LEFT <= GAP or height <= CAPTION_HEIGHT + GAP:
        raise ValueError("Bento bounds must be finite and leave room for pictures above and left of the caption.")

    caption_left = width * CAPTION_LEFT
    caption = (x + caption_left, y + height - CAPTION_HEIGHT, width - caption_left, CAPTION_HEIGHT)
    indexed = [(index, ratio) for index, ratio in enumerate(aspects) if isfinite(ratio) and ratio > 0][:4]
    if len(indexed) < 2:
        raise ValueError("A filled Bento grid requires at least two photo views.")

    page_area = width * height
    orderings = tuple(permutations(indexed))
    options = []
    for group in candidate_groups(len(indexed), bounds, caption):
        best = None
        for photos in group:
            areas = [cell[2] * cell[3] for cell in photos]
            weights = [sqrt(area) for area in areas]
            total_weight = sum(weights)
            coverage = sum(areas) / page_area
            largest = max(areas)
            for ordered in orderings:
                fits = [retention(ratio, cell) for (_, ratio), cell in zip(ordered, photos)]
                average_fit = sum(fit * weight for fit, weight in zip(fits, weights)) / total_weight
                lead_area = areas[ordered.index(indexed[0])]
                score = 0.73 * average_fit + 0.27 * min(fits) + 0.16 * coverage + 0.045 * lead_area / largest
                if best is None or score > best[0]:
                    best = (score, photos, ordered)
        if best is not None:
            options.append(best)
    if not options:
        raise ValueError("Bento bounds cannot fit the pictures and caption.")

    peak = max(option[0] for option in options)
    viable = [option for option in options if option[0] >= peak - 0.065]
    weights = [exp(31 * (option[0] - peak)) for option in viable]
    _, photos, ordered = Random(variant_seed).choices(viable, weights=weights)[0]
    return [(index, cell) for (index, _), cell in zip(ordered, photos)], caption
