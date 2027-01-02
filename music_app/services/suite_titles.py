"""A suite's parts in track titles, read one way for the matcher and the Edits Queue's compare.

A suite is two or more tracks sharing a name, each with an index that ascends: "One: X", "X, Part 1 - Y",
"X, Part I - Y", "X I: Y", "X 1: Y", "X1", "X Part 1", "X (Part I)", "X (Part 1) Y", "X Part One: Y",
"X A) Y", with any separator. An index is a number word, a Roman or Arabic numeral, a letter, or one of
those after "Part".
Pure text work: nothing here reads a file or the database.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Iterable, Literal

from music_app.services.filename_evidence import TRACK_WORDS

IndexKind = Literal["word", "roman", "arabic", "letter", "part"]
Numeral = Literal["word", "roman", "arabic"]

_WORDS = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen"
          " seventeen eighteen nineteen twenty").split()
_WORD_INDEX = {word: number for number, word in enumerate(_WORDS, start=1)}
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10}
# Roman indexes run from I to XXXIX.
_ROMAN_MAX = 39
_DASHES = "\\-\u2013\u2014"
_SEPARATOR = rf"[:.{_DASHES}]"
_WORD = "|".join(_WORDS)

# "One: X", "Two - X", "IV. X": the index first, then the rest of the title.
_PREFIX = re.compile(rf"^(?P<index>{_WORD}|[IVX]{{1,6}})\s*{_SEPARATOR}\s+(?P<rest>\S.*)$", re.IGNORECASE)
# "X, Part 1 - Y", "X (Part II)", "X (Part 1) Y", "X Part One: Y", "X, Pt. 2". A song follows a separator, or a
# closing bracket alone.
_PART = re.compile(
    rf"^(?P<name>.*?[^\s,:{_DASHES}(])[\s,:{_DASHES}]*\(?\s*\b(?:part|pt\.?)\s*"
    rf"(?P<index>\d{{1,2}}|[ivx]{{1,6}}\b|(?:{_WORD})\b)\s*\)?\s*(?:(?:{_SEPARATOR}|(?<=\))|(?<=\)\s))\s*(?P<song>.*))?$",
    re.IGNORECASE)
# "X A) Y": a capital letter closed by a bracket.
_LETTER = re.compile(rf"^(?P<name>.*?\S)\s+(?P<index>[A-Z])\)\s*(?:{_SEPARATOR}?\s*(?P<song>.*))?$")
# "X II: Y", "X III", "X (II)": a capital Roman numeral after the name.
_ROMAN = re.compile(
    rf"^(?P<name>.*?[^\s,(])[\s,]+\(?(?P<index>[IVX]{{1,6}})\)?\s*(?:{_SEPARATOR}\s*(?P<song>.*))?$")
# "X 3: Y", "X1", "X (3)": an Arabic number after the name.
_ARABIC = re.compile(
    rf"^(?P<name>.*?[^\s\d,(])[\s,]*\(?(?P<index>\d{{1,2}})\)?\s*(?:{_SEPARATOR}\s*(?P<song>.*))?$")
# A name ending in "Part" or a catalogue word holds no suite name: "Part 2" alone, "Symphony No. 2".
_NOT_A_NAME_END = re.compile(r"(?:^|\s)(?:part|pt|no|nr|op|opus|vol|bwv|kv|hob)\.?$", re.IGNORECASE)
# The separator a song follows: a title written "X A) Song" takes " - ".
_SONG_SEPARATOR = re.compile(rf"^\s*{_SEPARATOR}")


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
    # The title after the index as written (its separator and song), and whether a bare number was bracketed.
    tail: str = ""
    bracketed: bool = False


def _roman(text: str) -> int | None:
    """A Roman numeral's value, or None for letters that are not one written canonically."""
    values = [_ROMAN_VALUES[letter] for letter in text.lower()]
    total = sum(-value if later > value else value for value, later in zip(values, [*values[1:], 0]))
    return total if 0 < total <= _ROMAN_MAX and _to_roman(total) == text.lower() else None


def _to_roman(number: int) -> str:
    out = ""
    for value, letters in ((10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while number >= value:
            out, number = out + letters, number - value
    return out


def roman_numeral(number: int) -> str:
    """A part number as a capital Roman numeral: 2 is "II"."""
    return _to_roman(int(number)).upper()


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
            return SuitePart(name, index[0], index[1], found.group("index"), song, "prefix",
                             tail=text[found.end("index"):])
    if found := _PART.match(text):
        index = _index(found.group("index"))
        return SuitePart(found.group("name"), index[0], "part", found.group("index"), _song(found), "suffix",
                         index[1], _tail(text, found)) if index else None
    if found := _LETTER.match(text):
        return SuitePart(found.group("name"), ord(found.group("index")) - ord("A") + 1, "letter",
                         found.group("index"), _song(found), "suffix", tail=_tail(text, found))
    for pattern, kind in ((_ROMAN, "roman"), (_ARABIC, "arabic")):
        if (found := pattern.match(text)) and (index := _index(found.group("index"))) and index[1] == kind \
                and not _NOT_A_NAME_END.search(found.group("name")):
            bracketed = text[found.start("index") - 1:found.start("index")] == "("
            return SuitePart(found.group("name"), index[0], kind, found.group("index"), _song(found), "suffix",
                             tail=_tail(text, found), bracketed=bracketed)
    return None


def _song(found: re.Match[str]) -> str:
    return (found.group("song") or "").strip()


def _tail(text: str, found: re.Match[str]) -> str:
    """The title after a suffix index, past its closing bracket."""
    tail = text[found.end("index"):]
    return tail.lstrip()[1:] if tail.lstrip().startswith(")") else tail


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


# Generic numbered titles name no suite: "Track 3", in any language a ripping program writes it, "Song 3", "Untitled 2".
_GENERIC_NAMES = frozenset({"song", "untitled", "unknown", "audio track", *map(fold, TRACK_WORDS.split("|"))})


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
        if part is not None and part.name and fold(part.name) not in _GENERIC_NAMES:
            named.setdefault(fold(part.name), []).append(position)
    for positions in named.values():
        if len(positions) > 1 and parts[positions[0]].index == 1 \
                and _ascending(parts[position].index for position in positions):
            for position in positions:
                found[position] = parts[position]
    # An index in front whose head no other title shares: the head is the song, the suite has no name.
    run: list[int] = []
    for position, part in enumerate([*parts, None]):
        unnamed = part is not None and part.placement == "prefix" and found[position] is None
        if unnamed and (not run or (part.kind == parts[run[-1]].kind and part.index > parts[run[-1]].index)):
            run.append(position)
            continue
        if len(run) > 1 and parts[run[0]].index == 1:
            for kept in run:
                prefix = parts[kept]
                found[kept] = replace(prefix, name="", song=" - ".join(filter(None, (prefix.name, prefix.song))))
        run = [position] if unnamed else []
    return found


def _ascending(indexes: Iterable[int]) -> bool:
    indexes = list(indexes)
    return all(later > earlier for earlier, later in zip(indexes, indexes[1:]))


# Index forms written another way: a bare number, a letter.
_REWRITTEN = frozenset({"arabic", "letter"})


def _in_words(part: SuitePart) -> bool:
    return part.kind == "word" or part.part_numeral == "word"


def song_separator(part: SuitePart | None) -> str | None:
    """The text a suite part writes between its index and its song (": ", " - "), or None when it names no song."""
    return part.tail[:len(part.tail) - len(part.song)] if part is not None and part.song else None


def suite_form(title: object, part: SuitePart | None, song: str | None = None, separator: str = " - ") -> str:
    """A suite title in the one form for its index, with ``song`` in place of its own song (after " - " when it names none). A
    bare number is Roman ("X1" is "X I"); a letter, a bracketed index and any "Part" read ", Part" ("X A)" is
    "X, Part I", "X (3)" is "X, Part 3"); number words, Roman numerals and an index in front stay as written."""
    if part is None:
        return str(title or "")
    tail = part.tail
    if song and part.song:
        tail = tail[:len(tail) - len(part.song)] + song
    elif song:
        tail = f"{tail}{separator}{song}"
    if part.placement == "prefix":
        return part.numeral + tail
    if tail.strip() and not _SONG_SEPARATOR.match(tail):
        tail = " - " + tail.strip()
    index = {
        "roman": f", Part {part.numeral}" if part.bracketed else f" {part.numeral}",
        "word": f" {part.numeral}",
        "arabic": f", Part {part.index}" if part.bracketed else f" {_to_roman(part.index).upper()}",
        "letter": f", Part {_to_roman(part.index).upper()}",
        "part": f", Part {part.numeral}",
    }[part.kind]
    return part.name + index + tail


def suite_title(local_title: object, local_part: SuitePart | None, remote_title: object,
                remote_part: SuitePart | None, *, separator: str = " - ") -> str:
    """The title a track takes when the release's is ``remote_title``: whichever side names the suite keeps its
    name and index, in the one form (``suite_form``). A local suite part keeps its name and index and takes the
    release's song in place of its own, or after ``separator`` when it names none ("X III - Song"). The
    release's suite is taken whole. With both, the release's form wins, but number words
    stay from whichever side writes them, and a song only one side names is kept."""
    if local_part is not None and remote_part is not None:
        # The release's form, unless the tags write the index in words where it does not, or name it ("Part 1",
        # Roman) where the release writes a form that is rewritten anyway ("X (1)", "X A)").
        if (_in_words(local_part) and not _in_words(remote_part)) or (
                remote_part.kind in _REWRITTEN and local_part.kind not in _REWRITTEN):
            return suite_form(local_title, local_part, remote_part.song or None)
        return suite_form(remote_title, remote_part, None if remote_part.song else local_part.song or None)
    if local_part is not None:
        # The release names the suite alone ("Sanctuary" for "Sanctuary (1)"): the part keeps its index.
        song = None if fold(remote_title) == fold(local_part.name) else str(remote_title or "").strip()
        return suite_form(local_title, local_part, song, separator)
    if remote_part is not None:
        return suite_form(remote_title, remote_part)
    return str(remote_title or "")


def suite_runs(titles: Iterable[object]) -> list[tuple[int, int, str]]:
    """The album's runs of consecutive suite parts: (start, end exclusive, suite name), each run one suite whose
    indexes rise by one from track to track. A track between two parts, or a skipped index, ends a run; a run
    of one track is still a part of a suite the album holds elsewhere."""
    runs: list[tuple[int, int, str]] = []
    previous: SuitePart | None = None
    for position, part in enumerate(album_suites(titles)):
        if part is not None and previous is not None and runs and runs[-1][1] == position \
                and fold(part.name) == fold(previous.name) and part.index == previous.index + 1:
            runs[-1] = (runs[-1][0], position + 1, runs[-1][2])
        elif part is not None:
            runs.append((position, position + 1, part.name))
        previous = part
    return runs


def suite_name_in(title: object, name: object) -> bool:
    """Whether a title holds a suite's name as whole words, folded as suites group: "Cords" is in "Cords (Suite
    in Five Parts)", not in "Discords"."""
    folded = fold(name)
    return bool(folded) and f" {folded} " in f" {fold(title)} "


# A suite head in front of a song: an index ("One", "II", "Part 1"), then any name the album's titles share
# ("One: Hedgehog Caught - Song", "II - Feast - i - Song"). A bare Arabic number in front is a track number.
_HEAD_INDEX = re.compile(
    rf"^(?:(?:part|pt\.?)\s*(?:\d{{1,2}}|[ivx]{{1,6}}|{_WORD})|{_WORD}|[IVX]{{1,6}})(?=\s*{_SEPARATOR}\s)", re.IGNORECASE)
_HEAD_BREAK = re.compile(rf"\s*[:.]\s+|\s+[{_DASHES}]\s+")


def _head_index(title: str) -> int | None:
    found = _HEAD_INDEX.match(title)
    if found is None:
        return None
    index = _index(re.sub(r"^(?:part|pt\.?)\s*", "", found.group(0), flags=re.IGNORECASE))
    return index[0] if index else None


def suite_heads(titles: Iterable[object]) -> list[tuple[str, str] | None]:
    """Each title's suite head and the song after it, aligned with ``titles``: (head with its separator, song).
    A head is an index in front, through the longest name another title shares after the same index. It counts
    only where two or more titles carry one and their indexes, in track order, start at 1 and never fall."""
    texts = [" ".join(str(title or "").split()) for title in titles]
    indexes = [_head_index(text) for text in texts]
    held = [index for index in indexes if index is not None]
    if len(held) < 2 or held[0] != 1 or any(later < earlier for earlier, later in zip(held, held[1:])):
        return [None] * len(texts)
    folded = [fold(text) for text in texts]
    heads: list[tuple[str, str] | None] = []
    for position, (text, index) in enumerate(zip(texts, indexes)):
        if index is None:
            heads.append(None)
            continue
        breaks = list(_HEAD_BREAK.finditer(text))
        cut = breaks[0]
        for candidate in breaks[1:]:
            prefix = fold(text[:candidate.start()]) + " "
            if any(other.startswith(prefix) for at, other in enumerate(folded) if at != position):
                cut = candidate
        heads.append((text[:cut.end()], text[cut.end():]))
    return heads


def respelled(text: str, name: str) -> str | None:
    """``text`` with the words that fold to ``name`` written as ``name`` writes them; None when it lacks them."""
    # Words only: a lone dash or colon between them folds to nothing and is never part of the name.
    words = [word for word in re.finditer(r"\S+", text) if fold(word.group(0))]
    wanted = fold(name)
    for start in range(len(words)):
        for end in range(start, len(words)):
            span = text[words[start].start():words[end].end()]
            if fold(span) == wanted:
                return text[:words[start].start()] + name.strip() + text[words[end].end():]
            if len(fold(span)) > len(wanted):
                break
    return None


def richer_title(local_title: object, source_title: object) -> str | None:
    """A local title that begins with the source's whole and says more ("Interlude - Glass" for "Interlude"):
    the local title with the source's spelling of the part both hold. None for any other title."""
    local, source = " ".join(str(local_title or "").split()), " ".join(str(source_title or "").split())
    if not fold(source) or not f"{fold(local)} ".startswith(f"{fold(source)} ") or fold(local) == fold(source):
        return None
    return respelled(local, source)


def headed_suite_title(head: tuple[str, str] | None, local_title: object, source_title: object) -> str | None:
    """The title a track with a suite head (``suite_heads``) takes from its source: the head stays, the song is the
    source's. A source naming only the suite keeps the local title, in the source's spelling of that name.
    None without a head."""
    if head is None:
        return None
    source = " ".join(str(source_title or "").split())
    if not source:
        return str(local_title or "")
    head_respelled = respelled(head[0], source)
    if head_respelled is not None:
        return head_respelled + head[1]
    return head[0] + source
