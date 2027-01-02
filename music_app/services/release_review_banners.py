"""The rating The Prog Mind prints inside a picture: a wide banner whose right end reads "9.25/10".

Every banner is drawn with one font at one size, so a digit is known by its box and its amount of white. Whatever does
not measure like a digit seen before gives no rating; nothing is guessed.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from io import BytesIO

from PIL import Image, UnidentifiedImageError

_BANNER_SIZE = (760, 100)
_PICTURE = re.compile(r'data-orig-file="(https://[^"]+)"[^>]*?data-orig-size="(\d+),(\d+)"')
_WHITE = 238
_RATING_FROM = 0.62  # of the banner's width; the artist and the title stand to its left
# (top below the closing 0's top, height, width, white pixels) of each sign; 3 and 4 were never printed so far.
_SIGNS = {
    "0": (0, 42, 38, 549), "1": (0, 42, 22, 325), "2": (0, 42, 34, 453), "5": (-3, 53, 29, 475), "6": (-8, 51, 30, 525),
    "7": (0, 49, 30, 404), "8": (-8, 50, 30, 638), "9": (0, 50, 31, 524), ".": (34, 9, 8, 68), "/": (-15, 66, 20, 245),
}


def banner_addresses(document: str) -> list[str]:
    """The rating banners of a page, in the order they stand on it."""
    return list(dict.fromkeys(
        address for address, width, height in _PICTURE.findall(document) if (int(width), int(height)) == _BANNER_SIZE))


def page_banner_rating(document: str, fetch: Callable[[str], bytes | None]) -> str:
    """The rating of a page with one banner. A page with several reviews several albums: none of them is its own."""
    banners = banner_addresses(document)
    return banner_rating(fetch(banners[0]) or b"") if len(banners) == 1 else ""


def _white_shapes(image: Image.Image) -> list[tuple[int, int, int, int, int]]:
    """(left, top, right, bottom, pixels) of each white shape at the banner's right end, from left to right."""
    width, height = image.size
    start = round(width * _RATING_FROM)
    pixels = image.crop((start, 0, width, height)).tobytes()
    span = width - start
    white = {at for at in range(span * height) if min(pixels[at * 3:at * 3 + 3]) >= _WHITE}
    shapes = []
    while white:
        waiting, shape = [white.pop()], []
        while waiting:
            at = waiting.pop()
            shape.append(at)
            column = at % span
            for beside, inside in ((at + 1, column < span - 1), (at - 1, column > 0), (at + span, True), (at - span, True)):
                if inside and beside in white:
                    white.remove(beside)
                    waiting.append(beside)
        rows, columns = [at // span for at in shape], [at % span for at in shape]
        if len(shape) > 40:
            shapes.append((min(columns), min(rows), max(columns), max(rows), len(shape)))
    return sorted(shapes)


def banner_rating(picture: bytes) -> str:
    """The rating a banner prints, as "9.25 / 10"; '' when the picture is no such banner."""
    try:
        with Image.open(BytesIO(picture)) as image:
            if image.size != _BANNER_SIZE:
                return ""
            shapes = _white_shapes(image.convert("RGB"))
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return ""
    if len(shapes) < 4:
        return ""
    base, text = shapes[-1][1], ""
    for left, top, right, bottom, amount in shapes:
        measured = (top - base, bottom - top, right - left, amount)
        sign = next((sign for sign, known in _SIGNS.items()
                     if all(abs(a - b) <= 2 for a, b in zip(measured[:3], known)) and abs(amount - known[3]) <= 20), "?")
        text += sign
    # A word of the title may reach into the rating's end of the banner; the rating is what stands last.
    rating = re.search(r"(?:^|\?)(10|\d(?:\.\d{1,2})?)/10$", text)
    return f"{rating[1]} / 10" if rating else ""
