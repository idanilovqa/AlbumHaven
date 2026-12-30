"""The track list a web page writes, read by the app itself: every title with its length, in order.

One reader for the two ways sites write a list: numbered tracks ("1.", "A1", "2-03"), each followed by its title and
then its length, and plain lines that end in a length. It reads a list only when it is sure where that begins and ends.
A track without a length, a length that is nobody's, a second list, an edition's extra tracks or a text that stops
within the list make it answer None.
"""
from __future__ import annotations

import re

_CLOCK = re.compile(r"(?<![\d:.])(?:(\d{1,2}):)?(\d{1,3}):([0-5]\d)(?![\d:])")
_LABEL = re.compile(r"^(?:(?P<disc>\d{1,2})[-.](?P<of_disc>\d{1,2})|(?P<side>[A-Z])(?P<of_side>\d{0,2})|(?P<number>\d{1,3}))"
                    r"(?:[.)]+\s*|\s+|$)(?P<rest>.*)$")
_COUNT = {word: number for number, words in enumerate((
    "1 i one a", "2 ii two b", "3 iii three c", "4 iv four d", "5 v five e", "6 vi six f", "7 vii seven g", "8 viii eight h"), 1)
    for word in words.split()} | {"первая": 1, "вторая": 2, "третья": 3, "четвёртая": 4}
_KIND = r"(disc|disk|cd|lp|диск|side|seite|face|lado|сторона)"
_PART = re.compile(rf"^\W*(?:{_KIND}\W*(\w+)|(\w+)\W+{_KIND})\b", re.IGNORECASE)
_SIDES = frozenset({"side", "seite", "face", "lado", "сторона"})
_TOTAL = re.compile(r"\b(?:total|length|duration|playing time|gesamt\w*|durée|durata|общее время|длительность|всего|итого)\b", re.IGNORECASE)
_EDITION = re.compile(r"\b(?:bonus|editions?|re-?issues?|re-?master\w*|deluxe|version|hidden|бонус\w*|издани\w*|переиздани\w*)\b", re.IGNORECASE)
_LINK, _MARKS = re.compile(r"!?\[([^\[\]]{0,500})\]\([^)\s]{0,2000}\)"), re.compile(r"\*\*|__|^#{1,6}\s+")
_EDGES = " \t-–—―·•|:;,(["
# What stands right before a list of one track, which nothing else tells from any other numbered line.
_SONGS_OF_ALBUM = re.compile(r"^(?:песни в альбоме|треклист|список композиций|track ?list(?:ing)?|songs? (?:in|on) (?:the|this) album)\W*$", re.IGNORECASE)
# From a track's number to its length, and from there to the next number, there are at most this many lines.
_NEAR = 12
_TRACK_LIMIT = 200


class _Unsure(Exception):
    pass


def page_tracks(text: str) -> list[dict[str, object]] | None:
    """``[{disc, title, length in milliseconds}]``, or None when the page has no list this reader is sure of."""
    lines = [line for raw in text.splitlines() for part in _LINK.sub(r"\1", raw).split("|")
             if (line := " ".join(_MARKS.sub("", part.strip()).split())) and re.search(r"\w", line)]
    try:
        lists, place = [], 0
        while place < len(lines):
            tracks, end = _numbered(lines, place)
            if len(tracks) < 2 and not (tracks and place and _SONGS_OF_ALBUM.match(lines[place - 1])):
                tracks, end = _plain(lines, place)
            if tracks:
                if end >= len(lines):
                    return None  # Nothing follows the list: the text may have been cut off within it.
                if tracks not in lists:
                    lists.append(tracks)
            place = max(end, place + 1)
    except _Unsure:
        return None
    return lists[0] if len(lists) == 1 and len(lists[0]) <= _TRACK_LIMIT else None


def _label(line: str) -> tuple[tuple[str, int, int], str] | None:
    """A track number as (kind, disc or side, number), and the rest of its line."""
    match = _LABEL.match(line)
    if match is None:
        return None
    if match["disc"]:
        return ("disc", int(match["disc"]), int(match["of_disc"])), match["rest"]
    if match["side"]:
        return ("side", ord(match["side"]) - 64, int(match["of_side"] or 0)), match["rest"]
    return ("number", 0, int(match["number"])), match["rest"]


def part_heading(line: str) -> tuple[str, int] | None:
    """A heading that starts a disc or a side: which."""
    match = _PART.match(line)
    count = _COUNT.get((match[2] or match[3]).casefold()) if match else None
    return ("side" if (match[1] or match[4]).casefold() in _SIDES else "disc", count) if count else None


def _numbered(lines: list[str], place: int) -> tuple[list[dict[str, object]], int]:
    """The numbered list that begins at ``place`` and the line after it; no tracks when none begins there."""
    first = _label(lines[place])
    if first is None or (first[0][1], first[0][2]) not in ((0, 1), (1, 1), (1, 0)):
        return [], place
    disc = 1
    for line in lines[max(0, place - 2):place]:
        if (part := part_heading(line)) and part[1] != 1:
            raise _Unsure  # The page begins with a later disc.
    tracks: list[dict[str, object]] = []
    label, rest = first
    while True:
        track, end = _track(lines, place, label, rest)
        if track is None:
            if len(tracks) < 1:
                return [], place
            raise _Unsure  # A track of the list has no length.
        tracks.append({"disc": label[1] if label[0] == "disc" else disc, **track})
        following = _following(lines, end, label, disc)
        if following is None:
            return tracks, end + _total_lines(lines, end) if len(tracks) > 1 else end
        place, label, rest, disc = following


def _follows(label: tuple[str, int, int], other: tuple[str, int, int]) -> bool:
    kind, group, number = label
    return other[0] == kind and (number > 0 and other[1:] == (group, number + 1)
                                 or kind != "number" and other[1] == group + 1 and other[2] == min(number, 1))


def _track(lines: list[str], place: int, label: tuple[str, int, int], rest: str) -> tuple[dict[str, object] | None, int]:
    """The track numbered at ``place``: its title is the first text after the number, its length the first after that."""
    title = ""
    for index in range(place, min(place + _NEAR, len(lines))):
        line = rest if index == place else lines[index]
        if index > place and (other := _label(line)) and title and _follows(label, other[0]) \
                and (other[1] or index + 1 >= len(lines) or not _CLOCK.fullmatch(lines[index + 1])):  # Else how often it was played.
            return None, index
        clocks = list(_CLOCK.finditer(line))
        if len(clocks) > 1:
            return None, index
        before = line[:clocks[0].start()] if clocks else line
        title = title or _title(before)
        if clocks:
            return ({"title": title, "length": _milliseconds(clocks[0])}, index + 1) if title else (None, index)
    return None, place


def _following(lines: list[str], place: int, label: tuple[str, int, int], disc: int) \
        -> tuple[int, tuple[str, int, int], str, int] | None:
    """Where the next track's number stands, with that number and its disc; None when the list has ended."""
    part = None
    doubtful = False
    for index in range(place, min(place + _NEAR, len(lines))):
        line = lines[index]
        other = _label(line)
        if other and (_follows(label, other[0]) or part and label[0] == "number" and other[0] == ("number", 0, 1)):
            if doubtful:
                raise _Unsure
            return index, other[0], other[1], disc
        if found := part_heading(line):
            if found[0] == "disc":
                if found[1] != disc + 1:
                    if found[1] != 1:
                        raise _Unsure
                    return None
                disc += 1
            part = found
        elif _EDITION.search(line) or _CLOCK.search(line) and not (
                _TOTAL.search(line) or index > place and _TOTAL.search(lines[index - 1])):
            doubtful = True
    if part:
        raise _Unsure  # Another disc or side is announced and its tracks cannot be read.
    return None


def _total_lines(lines: list[str], place: int) -> int:
    """How many lines after the list give its total time, which is no track's."""
    if place < len(lines) and _TOTAL.search(lines[place]):
        return 1 if _CLOCK.search(lines[place]) or place + 1 >= len(lines) or not _CLOCK.search(lines[place + 1]) else 2
    return 0


def _plain(lines: list[str], place: int) -> tuple[list[dict[str, object]], int]:
    """At least three lines in a row that each end in their only length."""
    tracks: list[dict[str, object]] = []
    disc, end = 1, place
    for index in range(place, len(lines)):
        line = lines[index]
        if tracks and (part := part_heading(line)) and not _CLOCK.search(line):
            if part[0] == "disc":
                if part[1] != disc + 1:
                    break
                disc += 1
            continue
        clocks = list(_CLOCK.finditer(line))
        title = _title(line[:clocks[0].start()]) if clocks else ""
        if len(clocks) != 1 or not title or line[clocks[0].end():].strip(" )].") or _TOTAL.match(title):
            break
        tracks.append({"disc": disc, "title": title, "length": _milliseconds(clocks[0])})
        end = index + 1
    if len(tracks) < 3:
        return [], place
    if end < len(lines) and _EDITION.search(lines[end]) and any(_CLOCK.search(line) for line in lines[end:end + _NEAR]):
        raise _Unsure
    return tracks, end + _total_lines(lines, end)


def _title(text: str) -> str:
    title = text.strip(_EDGES)
    if len(title) > 2 and title[0] + title[-1] in ('""', "“”", "«»", "„“", "''"):
        title = title[1:-1].strip()
    return title[:512] if re.search(r"\w", title) else ""


def _milliseconds(match: re.Match[str]) -> int:
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return ((hours * 60 + minutes) * 60 + seconds) * 1000


__all__ = ["page_tracks", "part_heading"]
