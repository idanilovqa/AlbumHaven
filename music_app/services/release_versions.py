"""Which recordings and which part an album or a release names itself.

An instrumental take is never the vocal one, and a part of a series is never another part, whatever else agrees. A
file is instrumental when its title or its album's says so; a release track when its title, its recording's note, its
disc's title, the release's title or the release's note does.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping

from music_app.services.musicbrainz_evidence import (
    _CYRILLIC_NUMBER_WORDS, _DISC_MARKER, _NUMBER_WORDS, _ROMAN, _numbers_as_digits, fold)

_WORD = r"\b(?:instrumentals?|instr?|karaoke|инструментал\w*|инстр)\b"
_INSTRUMENTAL = re.compile(_WORD, re.IGNORECASE)
# The same word as SQL finds it, in a note or title of a release.
INSTRUMENTAL_IN_TITLE = "instr|karaoke|инстр"
_BRACKETED = re.compile(r"[(\[][^)\]]*[)\]]")
# What may stand between the word and the end of a title it describes whole.
_TAKE = re.compile(_WORD + r"[\s.]*(?:version|mix|edit|take|demo|версия)?[\s.]*$", re.IGNORECASE)


def names_instrumental(*texts: object) -> bool:
    """Whether a title or note of an album, a release or a disc says it is instrumental."""
    return any(_INSTRUMENTAL.search(str(text or "")) for text in texts)


# A text that speaks of instrumental tracks beside others: "with an instrumental bonus disc", "Harbour + Instrumentals",
# "vocal and instrumental versions".
_BESIDE_OTHERS = re.compile(
    r"\b(?:with|incl\w*|plus)\b[^,;()]*" + _WORD + r"|(?:\band\b|[+&/])\s*" + _WORD
    + "|" + _WORD + r"\s*(?:\band\b|[+&/])\s*vocals?\b|" + _WORD + r"[^,;()]*\bbonus (?:dis[ck]|cd|tracks?)\b"
    r"|\bbonus (?:dis[ck]|cd|tracks?)\b[^,;()]*" + _WORD, re.IGNORECASE)


def whole_instrumental(text: object) -> bool:
    """Whether a release's title or note says so of the whole release, not of a disc or some tracks of it."""
    return names_instrumental(text) and not _BESIDE_OTHERS.search(str(text or ""))


def _instrumental_title(title: object) -> bool:
    """Whether a song's title says so of the whole song: in its closing brackets or words, never in one part of a
    joined title ("a. Tide (instrumental), b. Shore")."""
    text = str(title or "")
    if not _INSTRUMENTAL.search(text):
        return False
    closing, end = [], len(text.rstrip())
    for bracket in reversed(list(_BRACKETED.finditer(text))):
        if text[bracket.end():end].strip():
            break
        closing.append(bracket.group())
        end = bracket.start()
    return names_instrumental(*closing) or bool(_TAKE.search(text[:end]))


def is_instrumental(track: Mapping[str, object]) -> bool | None:
    """Whether a file or release track is instrumental, by its own title or as marked from what holds it
    (``marked_instrumental``); None where it is unclear: a title with the word in one part of it, or a file whose
    album holds the title twice and says nothing of which it is."""
    if track.get("instrumental") or _instrumental_title(track.get("title")):
        return True
    return None if track.get("held_twice") or names_instrumental(track.get("title")) else False


def marked_instrumental(tracks: Iterable[dict[str, object]], *names: object) -> list[dict[str, object]]:
    """``tracks``, each marked instrumental where one of ``names`` (its album's title, or its disc's and release's
    titles and notes) says so."""
    return [{**track, "instrumental": True} for track in tracks] if names_instrumental(*names) else list(tracks)


def marked_files(tracks: Iterable[dict[str, object]], album_title: object) -> list[dict[str, object]]:
    """An album's files, marked by its title; of two under one title (the song, and its take on an instrumental
    disc) neither says which it is."""
    files = marked_instrumental(tracks, album_title)
    held = Counter(fold(track.get("title")) for track in files)
    return [{**track, "held_twice": True} if held[fold(track.get("title"))] > 1 else track for track in files]


def may_pair(local: Mapping[str, object], remote: Mapping[str, object]) -> bool:
    """Both instrumental or neither, as far as each says."""
    ours, theirs = is_instrumental(local), is_instrumental(remote)
    return ours is None or theirs is None or ours == theirs


def _song_named(title: object) -> str:
    """A song's title without the words saying it is instrumental."""
    text = _BRACKETED.sub(lambda bracket: "" if names_instrumental(bracket.group()) else bracket.group(), str(title or ""))
    return fold(_TAKE.sub("", text)) or fold(title)


def holds_other_take(remote_tracks: Iterable[Mapping[str, object]], remote: Mapping[str, object]) -> bool:
    """Whether a release lists ``remote``'s song a second time as the other take, instrumental or vocal."""
    song, take = _song_named(remote.get("title")), is_instrumental(remote)
    return any(is_instrumental(other) != take and _song_named(other.get("title")) == song for other in remote_tracks)


def mostly_other_recordings(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """Whether more than half of the songs that could pair by count cannot, one side's being instrumental."""
    ours, theirs = (Counter(map(is_instrumental, tracks)) for tracks in (local_tracks, remote_tracks))
    pairable = min(ours[True], theirs[True]) + min(ours[False], theirs[False]) + ours[None] + theirs[None]
    return 2 * pairable < min(len(local_tracks), len(remote_tracks))


_NUMERAL = r"(\d{1,2}|[ivx]{1,5})"
# Folded titles write Cyrillic letters as Latin ones: "Часть 1" is "chast 1".
_MARKED_PART = re.compile(
    r"\b(?:vol|volume|part|pt|chapter|book|episode|act|season|tom|chast|ch|vypusk)\s*" + _NUMERAL + r"\b")
# "Первая часть", as digits.
_PART_NAMED_AFTER = re.compile(r"\b(\d{1,2}) (?:chast|tom|vypusk)\b")
# A number closing the title or the name before its subtitle; a larger one is a year, an age or an address.
_CLOSING_PART = re.compile(r"(?<!\d )(?<!\bno )(?<=\w )(\d{1,2}|[ivx]{2,5})$")
_LARGEST_CLOSING_PART = 20
_SUBTITLE = re.compile(r"\s*(?::|\s[-–—]\s|[(\[]).*$", re.DOTALL)
# A leading disc number, a record's size ('10"') and a catalogue number ("ABC-1") count nothing.
_NO_PART = re.compile(r"^\s*(?i:cd|disc|disk)\s*\d+|\b\d{1,2}\s*(?:\"|''|″|”|inch\b)|\b[A-Z]{2,}-\d+\b")
_RUSSIAN_ORDINALS = {word: number for number, stem in enumerate(
    "перв втор трет четверт пят шест седьм восьм девят десят".split(), start=1)
    for word in (fold(stem + ending) for ending in ("ый", "ой", "ий", "ая", "ья", "ое", "ье"))}


def _either_case(pattern: str) -> str:
    """``pattern`` of letters and sets of letters ("дв[ае]"), each in both cases: a database's locale may fold no Cyrillic."""
    return re.sub(r"\[(\w+)\]|(\w)", lambda found: f"[{(letters := found[1] or found[2])}{letters.upper()}]", pattern)


# A title that may name a part, as SQL reads it too: every title ``_named_part`` finds a part in, and some more.
# Among them the words of the other script that were read as numbers before 15 ("Odin", "Тень").
_PART_WORDS = "[ivxIVX]{1,5}|" + _either_case("|".join([*_NUMBER_WORDS, *_CYRILLIC_NUMBER_WORDS]))
_CYRILLIC_PART_WORDS = _either_case("од[ин]|дв[ае]|тр[ие]|четы|четв|пят|шест|сем|седьм|вос[еь]м|девят|десят|перв|втор|тен")
PART_IN_TITLE = "[0-9\u2160-\u217f]|(^|[^a-zA-Z])(" + _PART_WORDS + ")($|[^a-zA-Z])|[a-z][IVX]{1,5}($|[^a-zA-Z])" \
    "|(^|[^а-яёА-ЯЁ])(" + _CYRILLIC_PART_WORDS + ")"


def with_digits(title: object) -> str:
    """The folded title with its number words as digits, each script's by its own words."""
    text, folded = str(title or ""), fold(title)
    # Each script's own words: folded, "Odin" is the Russian for one and "Тень" an English ten.
    if re.search("[a-zA-Z]", text):
        folded = _numbers_as_digits(folded, _NUMBER_WORDS)
    if re.search("[а-яёА-ЯЁ]", text):
        folded = _numbers_as_digits(folded, {**_CYRILLIC_NUMBER_WORDS, **_RUSSIAN_ORDINALS})
    return folded


def _number(numeral: str) -> int | None:
    numeral = _ROMAN.get(numeral, numeral)
    return int(numeral) if numeral.isdigit() else None


def _named_part(title: object) -> tuple[int, str] | None:
    """The part an album title names and the series' name before it: "Harbour Vol. 2: Tide" is 2 of "harbour"."""
    text = _NO_PART.sub(" ", _DISC_MARKER.sub("", str(title or "")))
    whole = with_digits(text)
    marked = _MARKED_PART.search(whole) or _PART_NAMED_AFTER.search(whole)
    if marked and (number := _number(marked.group(1))) is not None:
        return number, whole[:marked.start()].strip()
    for name in (text, _SUBTITLE.sub("", text)):
        folded = with_digits(name)
        closing = _CLOSING_PART.search(folded)
        number = _number(closing.group(1)) if closing else None
        if number is not None and 0 < number <= _LARGEST_CLOSING_PART:
            return number, folded[:closing.start()].strip()
    return None


def album_loses_part(current: object, proposed: object) -> bool:
    """Whether a new album title drops the part number the old one names."""
    named = _named_part(current)
    return named is not None and named[0] not in _numbers([proposed])


def song_loses_part(current: object, proposed: object) -> bool:
    """Whether a new song title drops a number the old one gives behind a word for it ("Pt. 2") and names none
    itself: another number is a change to judge, and a bare closing number may be anything."""
    title = with_digits(current)
    return bool(_MARKED_PART.search(title) or _PART_NAMED_AFTER.search(title)) and not _numbers([proposed])


def _numbers(texts: Iterable[object]) -> set[int]:
    return {number for text in texts for word in with_digits(text).split()
            for number in [_number(word) if not word[0].isdigit() else int(re.match(r"\d+", word).group())]
            if number is not None}


def names_another_part(album_title: object, names: Iterable[object], *, disc: object = None,
                       release_title: object = None) -> bool:
    """Whether the album's title names a part that nothing about the release does: neither ``names`` (its title and
    note, its group's title, its disc's) nor, for one disc of a set titled as the series, the ``disc``'s place."""
    named = _named_part(album_title)
    if named is None:
        return False
    number, series = named
    if number in _numbers(name for name in names if name):
        return False
    return not (disc and int(disc) == number and series and with_digits(release_title).startswith(series))


def songs_prove_part(signals: Iterable[str]) -> bool:
    """Whether a release that names no part is the numbered album all the same: its songs and their lengths agree."""
    return {"track_list", "durations"} <= set(signals)


def names_other_part(album_title: object, names: Iterable[object]) -> bool:
    """Whether one of ``names`` gives a part of its own that is not the one the album's title names."""
    named = _named_part(album_title)
    return named is not None and any(other[0] != named[0] for other in map(_named_part, names) if other)


def same_series(album_title: object, series: object) -> bool:
    """Whether the album's title names a part of the series of this name."""
    named = _named_part(album_title)
    return named is not None and named[1] == with_digits(series)


# The words that name a recording of its own, each with its Russian form. An edition's words ("remastered",
# "deluxe") name a pressing and are none of them.
_KEPT_WORDS = {kind: re.compile(rf"\b(?:{words})\b", re.IGNORECASE) for kind, words in {
    "instrumental": r"instrumentals?|instr?|karaoke|инструментал\w*|инстр|караоке",
    "live": r"live|concert|en vivo|ao vivo|концерт\w*|живой звук|живьём|живьем",
    "remix": r"(?:re)?mix(?:es|ed)?|ремикс\w*|микс",
    "demo": r"demos?|демо",
    "acoustic": r"acoustic|unplugged|акустик\w*|акустическ\w*",
    "orchestral": r"orchestral|оркестров\w*",
    "voices": r"a ?cap+ella|а ?капп?елла",
    "session": r"sessions?|сессия",
    "rehearsal": r"rehearsals?|репетиц\w*",
    "edit": r"edit|(?:radio|single) version|радиоверсия",
    "extended": r"extended|расширенная версия",
    "re-recorded": r"re-?recorded|re-?recording|перезапис\w*"}.items()}
# The song's or album's own mix, named to tell it from others.
_OWN_MIX = re.compile(r"\b(?:original|album|main|stereo|mono|remaster(?:ed)?) mix\b", re.IGNORECASE)
_DASH = re.compile(r"\s+[-–—]\s+")


def _versions_named(title: object) -> set[str]:
    text = _OWN_MIX.sub(" ", str(title or ""))
    return {kind for kind, words in _KEPT_WORDS.items() if words.search(text)}


# What a marker's brackets may say that is never added by itself: an edition, a guest, or a version the rule leaves out.
_BESIDE_MARKER = re.compile(r"\b(?:remaster\w*|re-?issue\w*|deluxe|edition|anniversary|limited|bonus|expanded|feat|ft"
                            r"|featuring|karaoke|караоке|vivo)\b", re.IGNORECASE)


def without_added_marker(current: object, proposed: str) -> str | None:
    """``proposed`` without the closing brackets, or last words after a dash, that say it is a live, remixed, demo,
    acoustic or instrumental version where the old title says none; None where it adds no such marker, adds other
    words with it, or drops one the old title has."""
    ours, theirs = _versions_named(current), _versions_named(proposed)
    added = theirs - ours
    if not added or ours - theirs or not added <= _ADDED_MARKERS:
        return None
    markers = [bracket for bracket in _BRACKETED.finditer(proposed) if _versions_named(bracket.group()) & added]
    dash = list(_DASH.finditer(proposed))
    if markers:
        start, end = markers[0].start(), markers[-1].end()
    elif dash:
        start, end = dash[-1].start(), len(proposed)
    else:
        return None
    if proposed[end:].strip() or _BESIDE_MARKER.search(proposed[start:end]) or added & _versions_named(proposed[:start]):
        return None
    return proposed[:start].strip()


def with_version_words(current: object, proposed: str) -> str | None:
    """``proposed`` with the words of the old title naming its version that it dropped, as the old title writes them:
    its brackets ("Shore (Live)" for "Shore") or its last words after a dash. None where such a word is part of the
    name itself: the old title stays."""
    lost = _versions_named(current) - _versions_named(proposed)
    if not lost:
        return proposed
    text = str(current or "").strip()
    brackets = [bracket.group() for bracket in _BRACKETED.finditer(text) if _versions_named(bracket.group()) & lost]
    if lost <= _versions_named(" ".join(brackets)):
        return " ".join([proposed, *brackets])
    dash = list(_DASH.finditer(text))
    if dash and not brackets and lost <= _versions_named(text[dash[-1].end():]):
        return proposed + text[dash[-1].start():]
    return None


# The versions whose songs are other performances or mixes of the plain ones, under the same titles.
_OTHER_PERFORMANCES = frozenset({"live", "remix", "demo", "acoustic"})


_ADDED_MARKERS = _OTHER_PERFORMANCES | {"instrumental"}


def _performances(*titles: object) -> set[str]:
    return set().union(*map(_versions_named, titles)) & _OTHER_PERFORMANCES


def whole_performance(tracks: Iterable[Mapping[str, object]], *names: object) -> set[str]:
    """The versions ("live", "remix", "demo", "acoustic") an album or release is whole: named by its own ``names``
    or by more than half of its tracks."""
    songs = list(tracks)
    named = Counter(kind for track in songs for kind in _performances(track.get("title")))
    return _performances(*names) | {kind for kind, count in named.items() if 2 * count > len(songs)}


def is_other_performance(album: Mapping[str, object], tracks: Iterable[Mapping[str, object]], *names: object) -> bool:
    """Whether an album whole of live, remixed, demo or acoustic versions meets a release that says so nowhere: the
    plain album, whose songs share their titles."""
    ours = whole_performance(album.get("tracks") or (), album.get("title"))
    return bool(ours) and not ours & whole_performance(tracks, *names)


def one_sided_performance(local: Mapping[str, object], remote: Mapping[str, object], whole: set[str]) -> bool:
    """Whether one title alone names a live, remix, demo or acoustic version that its album is not ``whole`` of."""
    return bool((_performances(local.get("title")) ^ _performances(remote.get("title"))) - whole)
