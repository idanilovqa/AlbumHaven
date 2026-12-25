"""One album whose files spell its title two ways in one folder: a one-letter typo in some files' album tag.

In one album folder (the build's bucket container) and one edition, the files of two album titles that differ by
one letter (one added, dropped or changed, or two neighbours swapped) are one album when they have the same album
artists and years and no disc and track number in common. The smaller set joins the larger, whose title the album
keeps; on a tie they stay apart. Titles shorter than ``_SHORTEST_TITLE`` letters never join ("Tide", "Tides").
A difference that is a number is never a typo: a digit added, dropped, changed or swapped, or one roman numeral
for another ("Title" and "Title2", "Vol. 1" and "Vol. 2", "II" and "III") counts albums or parts.
An album whose title a user set in Edit Tags (``titles_set_by_user``, held for the build by
``user_titled_albums.titles_set_by_user_for_build``) never joins and is never joined.

Decided from one folder's tags alone. Titles a typo apart share a title with one character that is no digit
deleted, so each title is compared only with those: never with every other title of the folder, and never with
a title that differs from it by a digit, which a folder of numbered albums holds for every title.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from contextvars import ContextVar
import re

_SHORTEST_TITLE = 6

BucketKey = tuple[str, str, str]  # (container, folded album title, folded edition)
TitleIdentity = tuple[str, str, str]  # (folded album artist, folded album title, folded edition)

# The titles a user set in Edit Tags, among those of the build in progress. Empty outside such a build.
titles_set_by_user: ContextVar[frozenset[TitleIdentity]] = ContextVar("album_haven_titles_set_by_user",
                                                                     default=frozenset())


def _one_edit_apart(left: str, right: str) -> bool:
    if left == right or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        differing = [index for index, (a, b) in enumerate(zip(left, right)) if a != b]
        return len(differing) == 1 or (
            len(differing) == 2 and differing[1] == differing[0] + 1
            and left[differing[0]] == right[differing[1]] and left[differing[1]] == right[differing[0]])
    shorter, longer = sorted((left, right), key=len)
    return any(longer[:index] + longer[index + 1:] == shorter for index in range(len(longer)))


_ROMAN_NUMERAL = re.compile(r"(?=[ivxlcdm])m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})", re.IGNORECASE)
_WORD = re.compile(r"\w+")


def _numbering_apart(left: str, right: str) -> bool:
    """Whether what differs between two titles one edit apart is a number: a digit on either side, or the one
    word that differs being a roman numeral in both."""
    start = 0
    while start < min(len(left), len(right)) and left[start] == right[start]:
        start += 1
    end = 0
    while end < min(len(left), len(right)) - start and left[-1 - end] == right[-1 - end]:
        end += 1
    if any(letter.isdigit() for letter in left[start:len(left) - end] + right[start:len(right) - end]):
        return True
    left_words, right_words = _WORD.findall(left), _WORD.findall(right)
    if len(left_words) != len(right_words):
        return False
    differing = [(a, b) for a, b in zip(left_words, right_words) if a != b]
    return len(differing) == 1 and all(_ROMAN_NUMERAL.fullmatch(word) for word in differing[0])


def _deletions(title: str) -> set[str]:
    """The title, and the title with one character that is no digit deleted. Where a digit is what differs the
    titles are numbering apart, so no key is needed to find them."""
    return {title, *(title[:index] + title[index + 1:] for index in range(len(title)) if not title[index].isdigit())}


def _typo_candidates(titles: Iterable[str]) -> dict[str, set[str]]:
    """For each title, the others one edit apart from it that numbering does not tell apart."""
    by_variant: dict[str, list[str]] = defaultdict(list)
    for title in titles:
        for variant in _deletions(title):
            by_variant[variant].append(title)
    return {title: {other for other in {other for variant in _deletions(title) for other in by_variant[variant]}
                    if other != title and _one_edit_apart(title, other) and not _numbering_apart(title, other)}
            for title in titles}


def join_title_typos(
    buckets: MutableMapping[BucketKey, list[dict[str, object]]],
    *, artist_key: Callable[[object], str], number: Callable[[object], int | None],
) -> None:
    """Moves each typo bucket's files into the bucket of the title it misspells, in place."""
    set_by_user = titles_set_by_user.get()
    by_place: dict[tuple[str, str], list[BucketKey]] = defaultdict(list)
    for key, files in buckets.items():
        if set_by_user and any(
                (artist_key(entry.get("album_artist") or entry.get("artist")), key[1], key[2]) in set_by_user
                for entry in files):
            continue
        if len(key[1]) >= _SHORTEST_TITLE:
            by_place[(key[0], key[2])].append(key)
    for keys in by_place.values():
        if len(keys) < 2:
            continue
        by_title = {key[1]: key for key in keys}
        candidates = _typo_candidates(by_title)
        for key in sorted(keys, key=lambda item: (len(buckets.get(item) or ()), item)):
            files = buckets.get(key)
            if not files:
                continue
            homes = [other for other in map(by_title.__getitem__, candidates[key[1]])
                     if len(buckets.get(other) or ()) > len(files) and _one_album(files, buckets[other],
                                                                                   artist_key, number)]
            if len(homes) == 1:
                buckets[homes[0]].extend(buckets.pop(key))


def _one_album(left: list[Mapping[str, object]], right: list[Mapping[str, object]],
               artist_key: Callable[[object], str], number: Callable[[object], int | None]) -> bool:
    def credits(files):
        return {artist_key(entry.get("album_artist") or entry.get("artist")) for entry in files}

    def years(files):
        return {number(entry.get("year")) for entry in files}

    def positions(files):
        found = set()
        for entry in files:
            track = number(entry.get("track_number"))
            if not track:
                return None
            found.add((number(entry.get("disc_number")) or 1, track))
        return found

    left_positions, right_positions = positions(left), positions(right)
    return (credits(left) == credits(right) and years(left) == years(right)
            and left_positions is not None and right_positions is not None
            and not left_positions & right_positions)
