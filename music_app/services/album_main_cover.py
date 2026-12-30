"""Which cover is an album's own, among the fronts of its editions, and whether a picture shows another only in part.

An album's page is about the album, not about the edition its files are from, and some editions have odd covers: the main
artwork in a small frame, say. The front the archive gives a release group can be such a one too, so it only decides where
the editions themselves do not.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from io import BytesIO
from operator import mul

from PIL import Image, ImageStat, UnidentifiedImageError

from music_app.services.cover_paper_strip import may_have_a_strip
from music_app.services.picture_signature import may_be_one_design, same_picture

# Pictures compared for one album: more different fronts than this say nothing certain.
_KINDS = 8
# The size both pictures are compared at, and the frame's side: under seven eighths it is more than a border.
_SIZE, _SMALLEST, _LARGEST = 96, 32, 84
_STEP = 4
_AGREES, _MORE_THAN_WHOLE = 0.9, 0.15
_LEAST_CONTRAST = 8
# Of 255, in red, green or blue: two scans of one artwork differ less on the whole.
_COLOURS_APART = 40

Front = Mapping[str, object]


def main_cover(fronts: Sequence[Front], group_front: Callable[[], Front | None], shows_other: Callable[[Front, Front], bool]) -> Front | None:
    """The front the original and most editions share, else the release group's, unless that only shows a front as old as
    itself in a frame. None: no cover is certainly the main one. ``fronts``: one for each edition, oldest first.
    ``shows_other(picture, artwork)``: whether the first shows the second in a frame."""
    designs = _designs(fronts)
    if not designs:
        return None
    ranked = sorted(designs, key=len, reverse=True)
    oldest = _year(fronts[0])
    if len(ranked[0]) > 1 and (len(ranked) == 1 or len(ranked[0]) > len(ranked[1])) and any(_year(front) == oldest for front in ranked[0]):
        return _best_scan(ranked[0])
    listed = group_front()
    of_group = next((design for design in designs if listed is not None and any(front is listed for front in design)), None)
    if of_group is None:
        return _best_scan(designs[0]) if len(designs) == 1 else None
    for other in designs:
        if other is not of_group and _year(other[0]) <= _year(of_group[0]) and shows_other(listed, other[0]):
            return _best_scan(other)
    return _best_scan(of_group, first=listed)


def is_main(main: Front | None, signature: object) -> bool:
    """Whether a picture is the main cover in whatever scan, and does not show it only in a frame or in part."""
    if not main:
        return False
    return same_picture(signature, main["signature"]) or may_be_one_design(signature, main["signature"]) \
        and not any(same_picture(signature, framed) for framed in main["framed"])


def _year(front: Front) -> int:
    return int(front["year"] or 9999)


def _designs(fronts: Sequence[Front]) -> list[list[Front]]:
    """The fronts by artwork, whatever scan. None when they are too many to tell."""
    designs: list[list[Front]] = []
    for front in fronts:
        design = next((design for design in designs if any(
            same_picture(front["signature"], known["signature"]) for known in design)), None) \
            or next((design for design in designs if may_be_one_design(front["signature"], design[0]["signature"])), None)
        if design is not None:
            design.append(front)
        else:
            designs.append([front])
    return designs if len(designs) <= _KINDS else []


def _best_scan(design: Sequence[Front], *, first: Front | None = None) -> Front:
    """Of the scans of one artwork, one without a paper strip that most editions have; then ``first``, then the oldest."""
    scans: list[list[Front]] = []
    for front in sorted(design, key=lambda front: front is not first):
        scan = next((scan for scan in scans if same_picture(front["signature"], scan[0]["signature"])), None)
        if scan is not None:
            scan.append(front)
        elif len(scans) < _KINDS:
            scans.append([front])

    def rank(scan: list[Front]) -> tuple[bool, int]:
        return any(may_have_a_strip(scan[0]["signature"], other[0]["signature"]) for other in scans), -len(scan)
    return min(scans, key=rank)[0]


def shows_in_a_frame(picture: bytes, artwork: bytes) -> bool:
    """Whether ``picture`` shows the whole ``artwork``, but clearly smaller than itself: in a frame, or beside other things.
    The other way round it tells that ``artwork`` is only a part of ``picture``."""
    coloured = _small(picture), _small(artwork)
    if None in coloured:
        return False
    large, small = (image.convert("L") for image in coloured)
    if min(ImageStat.Stat(image).stddev[0] for image in (large, small)) < _LEAST_CONTRAST:
        return False
    coarse = _cells(small, (0, 0, _SIZE, _SIZE), 12)
    if coarse is None:
        return False
    places = [(side, left, top) for side in range(_SMALLEST, _LARGEST + 1, _STEP)
              for left in range(0, _SIZE - side + 1, _STEP) for top in range(0, _SIZE - side + 1, _STEP)]
    best = sorted(places, key=lambda place: -_alike(large, place, coarse, 12))[:3]
    fine = _cells(small, (0, 0, _SIZE, _SIZE), 24)
    near = {(side + wider, left + right, top + down) for side, left, top in best
            for wider in (-2, 0, 2) for right in (-2, 0, 2) for down in (-2, 0, 2)
            if side + wider <= _LARGEST and 0 <= left + right <= _SIZE - side - wider and 0 <= top + down <= _SIZE - side - wider}
    if not near:
        return False
    side, left, top = place = max(near, key=lambda place: _alike(large, place, fine, 24))
    found = _alike(large, place, fine, 24)
    if found < _AGREES or found - _alike(large, (_SIZE, 0, 0), fine, 24) < _MORE_THAN_WHOLE:
        return False
    # Two artworks can be laid out alike; one artwork keeps its colours.
    colours = ImageStat.Stat(coloured[0].crop((left, top, left + side, top + side))).mean, ImageStat.Stat(coloured[1]).mean
    return all(abs(one - other) <= _COLOURS_APART for one, other in zip(*colours))


def _small(raw: bytes) -> Image.Image | None:
    try:
        with Image.open(BytesIO(raw)) as image:
            return image.convert("RGB").resize((_SIZE, _SIZE), Image.Resampling.BOX)
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError):
        return None


def _alike(picture: Image.Image, place: tuple[int, int, int], artwork: Sequence[float], cells: int) -> float:
    """How alike the light and dark parts of the artwork and of one square of the picture lie; 1 is the same."""
    side, left, top = place
    square = _cells(picture, (left, top, left + side, top + side), cells)
    return sum(map(mul, square, artwork)) if square is not None else 0.0


def _cells(picture: Image.Image, box: tuple[int, int, int, int], cells: int) -> list[float] | None:
    values = picture.resize((cells, cells), Image.Resampling.BOX, box=box).tobytes()
    mean = sum(values) / len(values)
    apart = [value - mean for value in values]
    size = math.sqrt(sum(map(mul, apart, apart)))
    # A plain area agrees with any other.
    return [value / size for value in apart] if size >= _LEAST_CONTRAST * cells else None
