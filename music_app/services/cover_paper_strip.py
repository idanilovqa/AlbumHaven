"""Whether one of two pictures of one artwork has a paper strip laid over it, as Japanese releases have one (an obi).

A strip covers the artwork from edge to edge along one side, mostly the left one. So the two pictures agree everywhere
but in a band along one edge, and the band ends in a straight line which only the picture with the strip has. That proves
three things at once: it is the same artwork, the other picture shows it whole, and it is a flat front like this one.
Such a scan often shows the spine of the case beyond the strip too, so that the front takes only the rest of its width.

Signatures (``may_have_a_strip``) tell which pictures are worth a look and cost nothing; the pictures themselves
(``has_a_strip_over``) decide. Both tell which of the two has it. Neither tells a strip from a banner printed or stuck along an edge: something else has to say
that it is paper.
"""
from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageChops, ImageStat, UnidentifiedImageError

from music_app.services.picture_signature import GRID, picture_grid, same_picture

_TURNS = (None, Image.Transpose.FLIP_LEFT_RIGHT, Image.Transpose.TRANSPOSE, Image.Transpose.TRANSVERSE)
# In cells of a signature: the strip's width.
_NARROWEST, _WIDEST = 2, 7
_REST_AGREES = 0.8
_BAND_DIFFERS = 12
# Of the pictures compared: their size, and the strip's width as a part of it.
_SIZE = 96
_NARROW, _WIDE = 0.07, 0.45
# How far one scan may lie beside the other.
_SHIFTS = (-3, 0, 3)
# The part of the scan that the spine takes.
_SPINES = (0, 0.04, 0.08, 0.12, 0.16)
# Of 255: how much the artwork beside the strip may differ, and the strip must; and the light's jump at its edge.
_SAME, _COVERED, _JUMP = 16, 24, 18
# The part of the height the edge is seen along, and how much less of it the other picture may show.
_EDGE, _EDGE_MORE = 0.6, 0.25
_LEAST_CONTRAST = 8


def may_have_a_strip(signature: object, other: object) -> bool:
    """Whether ``other`` may show the artwork of ``signature`` whole, where that has a band over one edge."""
    grids = picture_grid(signature), picture_grid(other)
    if None in grids or same_picture(signature, other):
        return False
    shapes = [width / height for width, height, _cells in grids]
    if not 0.88 < shapes[0] / shapes[1] < 1.14:
        return False
    first, second = ([sum(cells[at:at + 3]) / 3 for at in range(0, len(cells), 3)] for _width, _height, cells in grids)
    covered = _line_of_a_band(first, second)
    # Moved for a spine, the whole picture's own lines can look like a band's end too: the clearer line is the strip's.
    return covered > 0 and covered > _line_of_a_band(second, first)


def _line_of_a_band(first: list[float], second: list[float]) -> float:
    """How clearly a band that only the first picture has ends in a line, along whichever edge; 0: it has none."""
    return max(_band_differs(_columns(first, turn), _columns(second, turn)) for turn in range(4))


def _columns(cells: list[float], turn: int) -> list[list[float]]:
    """The cells as lines along an edge, that edge first: left, right, top, bottom."""
    lines = [cells[at::GRID] for at in range(GRID)] if turn < 2 else [cells[at:at + GRID] for at in range(0, GRID * GRID, GRID)]
    return lines[::-1] if turn % 2 else lines


def _band_differs(first: list[list[float]], second: list[list[float]]) -> float:
    return max(_band_differs_beyond(_without_spine(first, spine), second) for spine in _SPINES)


def _without_spine(lines: list[list[float]], spine: float) -> list[list[float]]:
    """The lines beyond the spine, spread over the full width."""
    if not spine:
        return lines
    spread = []
    for place in range(GRID):
        at = min(GRID - 1.0, spine * GRID + (place + 0.5) * (1 - spine) - 0.5)
        near, part = int(at), at - int(at)
        spread.append([a * (1 - part) + b * part for a, b in zip(lines[near], lines[min(GRID - 1, near + 1)])])
    return spread


def _band_differs_beyond(first: list[list[float]], second: list[list[float]]) -> float:
    if _fit(*([cell for line in lines[_WIDEST:] for cell in line] for lines in (first, second))) is None:
        return 0
    for width in range(_NARROWEST, _WIDEST + 1):
        one, other = ([cell for line in lines[width:] for cell in line] for lines in (first, second))
        fit = _fit(one, other)
        if fit is None:
            continue
        gain, shift = fit
        rest = _mean([abs(a - (b * gain + shift)) for a, b in zip(one, other)])
        band = _mean([abs(a - (b * gain + shift)) for lines in zip(first[:width], second[:width]) for a, b in zip(*lines)])
        if band - rest >= _BAND_DIFFERS:
            return _ends_in_a_line(first, second)
    return 0


def _ends_in_a_line(first: list[list[float]], second: list[list[float]]) -> float:
    """How much more of one straight line along the edge the light jumps at in the first picture than in the second: that
    tells which of the two has the band. 0: at none."""
    def along(lines: list[list[float]], at: int) -> float:
        return sum(abs(a - b) > _JUMP for a, b in zip(lines[at + 1], lines[at - 2])) / GRID
    lines = [(along(first, at), along(second, at)) for at in range(_NARROWEST, _WIDEST + 2)]
    return max((one - other for one, other in lines if one >= _EDGE and one - other >= _EDGE_MORE), default=0)


def _fit(one: list[float], other: list[float]) -> tuple[float, float] | None:
    """What gives ``other`` the light of ``one``, or None when their light and dark parts do not lie alike."""
    means = _mean(one), _mean(other)
    spreads = [_mean([(value - mean) ** 2 for value in values]) ** 0.5 for values, mean in zip((one, other), means)]
    if min(spreads) < 6:  # A plain area agrees with any other.
        return None
    together = _mean([(a - means[0]) * (b - means[1]) for a, b in zip(one, other)])
    if together < _REST_AGREES * spreads[0] * spreads[1]:
        return None
    gain = min(2.5, max(0.4, spreads[0] / spreads[1]))
    return gain, means[0] - means[1] * gain


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def has_a_strip_over(covered: bytes, whole: bytes) -> bool:
    """Whether ``covered`` shows the artwork of ``whole`` under a strip along one edge, and ``whole`` has none there."""
    first, second = _small(covered), _small(whole)
    if first is None or second is None:
        return False
    return any(_strip_at_left(*((picture if turn is None else picture.transpose(turn)) for picture in (first, second))) for turn in _TURNS)


def _small(raw: bytes) -> Image.Image | None:
    try:
        with Image.open(BytesIO(raw)) as image:
            return image.convert("L").resize((_SIZE, _SIZE), Image.Resampling.BOX)
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError):
        return None


def _strip_at_left(covered: Image.Image, whole: Image.Image) -> bool:
    fronts = [covered.resize((_SIZE, _SIZE), Image.Resampling.BILINEAR, box=(spine * _SIZE, 0, _SIZE, _SIZE)) for spine in _SPINES]
    laid = [_laid_over(front, whole, right, down) for front in fronts for right in _SHIFTS for down in _SHIFTS]
    rest, contrast, covered, whole = min(laid, key=lambda one: one[0])
    if rest > _SAME or contrast < _LEAST_CONTRAST:
        return False
    differs = ImageChops.difference(covered, whole)
    columns = list(differs.resize((differs.width, 1), Image.Resampling.BOX).tobytes())
    # Artwork as light as the paper hardly differs under it, so the strip need not end where the difference is greatest.
    return any(_mean(columns[width:]) <= _SAME and _mean(columns[:width]) >= _COVERED
               and (edge := _edge(covered, width)) >= _EDGE and edge - _edge(whole, width) >= _EDGE_MORE
               for width in range(int(len(columns) * _NARROW), int(len(columns) * _WIDE)))


def _laid_over(covered: Image.Image, whole: Image.Image, right: int, down: int) -> tuple[float, float, Image.Image, Image.Image]:
    """How much the right halves differ with ``whole`` moved so far and given the light of ``covered``, the contrast
    there, and the two parts that lie over each other."""
    width, height = _SIZE - abs(right), _SIZE - abs(down)
    covered = covered.crop((max(0, right), max(0, down), max(0, right) + width, max(0, down) + height))
    whole = whole.crop((max(0, -right), max(0, -down), max(0, -right) + width, max(0, -down) + height))
    half = (int(width * _WIDE), 0, width, height)
    light, other = (ImageStat.Stat(picture.crop(half)) for picture in (covered, whole))
    gain = min(3, max(1 / 3, light.stddev[0] / max(1, other.stddev[0])))
    shift = light.mean[0] - gain * other.mean[0]
    whole = whole.point([max(0, min(255, round(value * gain + shift))) for value in range(256)])
    differs = ImageStat.Stat(ImageChops.difference(covered, whole).crop(half)).mean[0]
    return differs, min(light.stddev[0], other.stddev[0]), covered, whole


def _edge(picture: Image.Image, width: int) -> float:
    """The part of the height along which the light jumps at one straight line near ``width``."""
    cells, high = picture.load(), picture.height
    return max(sum(abs(cells[line + 2, row] - cells[line - 1, row]) > _JUMP for row in range(high)) / high
               for line in range(max(1, width - 3), min(picture.width - 3, width + 3)))
