"""A suite's parts in track titles, read one way for the matcher and the Edits Queue's compare.

A suite is two or more tracks sharing a name, each with an index that ascends: "One: X", "X, Part 1 - Y",
"X, Part I - Y", "X I: Y", "X 1: Y", "X1", "X Part 1", "X (Part I)", "X Part One: Y", "X A) Y", with any
separator. An index is a number word, a Roman or Arabic numeral, a letter, or one of those after "Part".
Pure text work: nothing here reads a file or the database.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Literal

IndexKind = Literal["word", "roman", "arabic", "letter", "part"]
Numeral = Literal["word", "roman", "arabic"]

_WORDS = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen"
          " seventeen eighteen nineteen twenty").split()
_WORD_INDEX = {word: number for number, word in enumerate(_WORDS, start=1)}
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50}
_DASHES = "\\-\u2013\u2014"
_SEPARATOR = rf"[:.{_DASHES}]"
_WORD = "|".join(_WORDS)

# "One: X", "Two - X", "IV. X": the index first, then the rest of the title.
_PREFIX = re.compile(rf"^(?P<index>{_WORD}|[IVXL]{{1,5}})\s*{_SEPARATOR}\s+(?P<rest>\S.*)$", re.IGNORECASE)
# "X, Part 1 - Y", "X (Part II)", "X Part One: Y", "X, Pt. 2".
_PART = re.compile(
    rf"^(?P<name>.*?[^\s,:{_DASHES}(])[\s,:{_DASHES}]*\(?\s*\b(?:part|pt\.?)\s*"
    rf"(?P<index>\d{{1,2}}|[ivxl]{{1,5}}\b|(?:{_WORD})\b)\s*\)?\s*(?:{_SEPARATOR}\s*(?P<song>.*))?$",
    re.IGNORECASE)
# "X A) Y": a capital letter closed by a bracket.
_LETTER = re.compile(rf"^(?P<name>.*?\S)\s+(?P<index>[A-Z])\)\s*(?:{_SEPARATOR}?\s*(?P<song>.*))?$")
# "X II: Y", "X III": a capital Roman numeral after the name.
_ROMAN = re.compile(rf"^(?P<name>.*?[^\s,])[\s,]+(?P<index>[IVXL]{{1,5}})\s*(?:{_SEPARATOR}\s*(?P<song>.*))?$")
# "X 3: Y", "X1", "X (3)": an Arabic number after the name.
_ARABIC = re.compile(
    rf"^(?P<name>.*?[^\s\d,(])[\s,]*\(?(?P<index>\d{{1,2}})\)?\s*(?:{_SEPARATOR}\s*(?P<song>.*))?$")
# A name ending in "Part" holds no suite name: "Part 2" alone, "X Part Zero".
_PART_WORD_LAST = re.compile(r"(?:^|\s)(?:part|pt\.?)$", re.IGNORECASE)


@dataclass(frozen=True)
class SuitePart:
    """One track's place in a suite. ``name`` is "" for an index in front with no name after it;
    ``part_numeral`` says how the number after "Part" is written (None for every other kind)."""

    name: str
    index: int
    kind: IndexKind
    numeral: str
    song: str
    placement: Literal["prefix", "suffix"]
    part_numeral: Numeral | None = None


def _roman(text: str) -> int | None:
    """A Roman numeral's value, or None for letters that are not one written canonically."""
    values = [_ROMAN_VALUES[letter] for letter in text.lower()]
    total = sum(-value if later > value else value for value, later in zip(values, [*values[1:], 0]))
    return total if total > 0 and _to_roman(total) == text.lower() else None


def _to_roman(number: int) -> str:
    out = ""
    for value, letters in ((50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while number >= value:
            out, number = out + letters, number - value
    return out


def _index(text: str) -> tuple[int, Numeral] | None:
    folded = text.lower()
    if folded.isdigit():
        return (int(folded), "arabic") if int(folded) > 0 else None
    if folded in _WORD_INDEX:
        return _WORD_INDEX[folded], "word"
    value = _roman(text)
    return (value, "roman") if value else None


def parse_suite_title(title: object) -> SuitePart | None:
    """The suite part a title names on its own, or None. Whether it belongs to a suite is the album's call
    (``album_suites``): "Here Am I" parses as part I of "Here Am"."""
    text = " ".join(str(title or "").split())
    if found := _PREFIX.match(text):
        index = _index(found.group("index"))
        if index:
            name, song = _head_and_song(found.group("rest"))
            return SuitePart(name, index[0], index[1], found.group("index"), song, "prefix")
    if found := _PART.match(text):
        index = _index(found.group("index"))
        return SuitePart(found.group("name"), index[0], "part", found.group("index"), _song(found), "suffix",
                         index[1]) if index else None
    if found := _LETTER.match(text):
        return SuitePart(found.group("name"), ord(found.group("index")) - ord("A") + 1, "letter",
                         found.group("index"), _song(found), "suffix")
    for pattern, kind in ((_ROMAN, "roman"), (_ARABIC, "arabic")):
        if (found := pattern.match(text)) and (index := _index(found.group("index"))) and index[1] == kind \
                and not _PART_WORD_LAST.search(found.group("name")):
            return SuitePart(found.group("name"), index[0], kind, found.group("index"), _song(found), "suffix")
    return None


def _song(found: re.Match[str]) -> str:
    return (found.group("song") or "").strip()


_HEAD = re.compile(rf"^(?P<head>.*?\S)\s*(?::\s|\s[{_DASHES}]\s)\s*(?P<song>\S.*)$")


def _head_and_song(rest: str) -> tuple[str, str]:
    """After an index in front: "Lantern Field - Glass Harbor" may be a suite name and its song; the album
    decides (``album_suites``). Here the head is kept as the name only when a separator follows it."""
    found = _HEAD.match(rest)
    return (found.group("head"), found.group("song")) if found else ("", rest)


def fold(text: object) -> str:
    """A name in one form for grouping: no accents, case or punctuation."""
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    letters = "".join(char if char.isalnum() else " " for char in decomposed if not unicodedata.combining(char))
    return " ".join(letters.casefold().split())


def suite_key(part: SuitePart) -> tuple[str, int]:
    """The suite's folded name and the part's index, the same whatever form writes them."""
    return fold(part.name), part.index


def strip_suite(title: object, part: SuitePart | None) -> str:
    """The song a suite title names once its suite name and index are dropped; the whole title when it names
    no song of its own ("X III") or is no suite part."""
    return part.song if part is not None and part.song else str(title or "")


def album_suites(titles: Iterable[object]) -> list[SuitePart | None]:
    """Each title's suite part, aligned with ``titles``: a part counts only within a suite, two or more titles
    sharing its folded name whose indexes, in track order, are distinct and ascend. An index in front with no
    shared name counts in a run of two or more consecutive titles numbered that way, ascending."""
    titles = list(titles)
    parts = [parse_suite_title(title) for title in titles]
    found: list[SuitePart | None] = [None] * len(parts)
    named: dict[str, list[int]] = {}
    for position, part in enumerate(parts):
        if part is not None and part.name:
            named.setdefault(fold(part.name), []).append(position)
    for positions in named.values():
        if len(positions) > 1 and _ascending(parts[position].index for position in positions):
            for position in positions:
                found[position] = parts[position]
    # An index in front whose head no other title shares: the head is the song, the suite has no name.
    run: list[int] = []
    for position, part in enumerate([*parts, None]):
        unnamed = part is not None and part.placement == "prefix" and found[position] is None
        if unnamed and (not run or (part.kind == parts[run[-1]].kind and part.index > parts[run[-1]].index)):
            run.append(position)
            continue
        if len(run) > 1:
            for kept in run:
                prefix = parts[kept]
                found[kept] = SuitePart("", prefix.index, prefix.kind, prefix.numeral,
                                        " - ".join(filter(None, (prefix.name, prefix.song))), "prefix")
        run = [position] if unnamed else []
    return found


def _ascending(indexes: Iterable[int]) -> bool:
    indexes = list(indexes)
    return all(later > earlier for earlier, later in zip(indexes, indexes[1:]))
