"""Whether a page's track list is an album's files: exactly, or with a difference that can be named.

A difference needs more proof: the page's title and artist are then the album's, letter for letter (case, accents and
punctuation aside). So are they where an equal number of tracks agrees in its titles for a part only: then every length
must be the file's in its place, to the second. No year is looked at: a year in the files' tags may be wrong.

- missing: every file is the page's track with the file's own number, by title and length; the page lists more. A page
  that numbers several discs straight through is compared in order instead. A lone title track is on every release of
  that name, a single as much as the album, and says nothing.
- longer: the same, and the files are the page's first tracks, so nothing in the files themselves is missing.
- extra: every page track is among the files, in order; other files are not on the page.
Names agree letter for letter, or as a Japanese one reads in Latin letters.

Two files with each other's lengths are the page's tracks under exchanged titles. From five songs on, every file may also be
some seconds longer than its track: gaps or silence were added.

- joined: each file is as long as a run of the page's tracks, all of them used once and in order (a file for a side or
  a disc). A title is compared only where a file is one track; more than half the files being one track of
  another name is another album. Where the page puts its tracks under headings, each file may be a heading instead: its
  title, and the sum of the tracks under it. The files may also be in another order than the page, when they fill it in one
  way only. And where every file shows by its own title which tracks it is, by their titles or by a range ("Track 1-5"),
  the page's album title may be another: then the one in the files' tags is wrong.

An album search also takes files that hold each song of the page once more as a karaoke or instrumental version: those are
copies, not tracks the page lacks. The page's names are then the album's, and it may give no lengths at all.

Which version a title names, and which part of a series, is read by the rules every source shares (``release_versions``). An
instrumental album is never the one with singing, nor a live, demo, acoustic or remixed one the plain one, nor a part of a
series one that names no part or another. A single song that names its version on one side only is the same where the lengths
agree, unless the page has the instrumental and the song both (``_same_recordings``).
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import groupby

from music_app.services.musicbrainz_evidence import fold, name_keys, title_share
from music_app.services.musicbrainz_track_order import same_track_title, track_length_agrees
from music_app.services.release_versions import (
    _versions_named, holds_other_take, marked_files, marked_instrumental, may_pair, mostly_other_recordings, names_another_part,
    one_sided_performance, whole_performance)
from music_app.services.track_transliteration import romaji_reads_as

EXACT, MISSING, LONGER, EXTRA, JOINED = "exact", "missing", "longer", "extra", "joined"
TRACK_LIMIT = 200
SAME_TITLE_SHARE = 0.6
# Of an equal number of tracks, this share must agree; below this many, the album's title must agree too.
_AGREE_SHARE = 0.9
_TITLE_COUNTS_BELOW = 4
# With this share of the titles, the lengths alone settle it: all in place, this close, from as many different ones.
_SOME_TITLES_SHARE = 1 / 3
_SAME_LENGTH_SECONDS = 1
_LENGTHS_FROM = 6
_EXTRA_FROM_TRACKS = 4
_RUN_FROM = 3
_SINGLE = re.compile(r"(?<=\S)\s*[(\[](?:single|ep|e\.p\.)[)\]]\s*$", re.IGNORECASE)  # What the release is, not part of its title.
NO_LENGTHS = "The page gives no lengths."
# Two titles count as exchanged only where each length is this far from its own title's.
_EXCHANGED_FROM_SECONDS = 15
_LONGER_FROM, _LONGER_SECONDS = 5, 15
# A release of one song: under its title this far from its length at most, however the rest agrees.
LONE_SECONDS = 15
# Another cut of a song, where no length tells them apart, beside the versions every source knows.
_CUT_WORDS = frozenset(fold("version ver take edited версия").split())
# The shared rules read these versions in English and Russian only.
_JAPANESE_VERSIONS = {"インストゥルメンタル": "instrumental", "インスト": "instrumental", "カラオケ": "karaoke", "ライブ": "live", "ライヴ": "live",
                      "リミックス": "remix", "デモ": "demo"}
_JAPANESE_VERSION = re.compile("|".join(_JAPANESE_VERSIONS))
_JOINED_WITHIN_SECONDS = 10
# "Song (Karaoke)", "Song - Instrumental Version".
_COPY = re.compile(r"\s*[(\[（~–—-]\s*(?:original\s+)?(karaoke|instrumental|off[ -]?vocal|カラオケ|インストゥルメンタル)"
                   r"(?:\s+(?:version|ver\.?|mix))?\s*[)\]）~]?\s*$", re.IGNORECASE)
_COPY_WORDS = {"カラオケ": "karaoke", "インストゥルメンタル": "instrumental"}
_RANGE = re.compile(r"(?<!\d)(\d{1,3})\s*(?:[-–—~&+]|to|and)\s*(\d{1,3})(?!\d)", re.IGNORECASE)
_WAVE_DASH = re.compile("[\u301c\uff5e]")
# How many places are tried when files are fitted to a page in any order.
_COVER_STEPS = 2_000
_VARIOUS = frozenset().union(*(name_keys(name) for name in ("Various Artists", "Various", "VA", "Разные исполнители")))


@dataclass(frozen=True)
class Match:
    kind: str
    places: dict[int, int]  # The file (its index) each page track (its index) is; for 'joined', is in.
    difference: int = 0  # How many tracks only one side has; for 'exact', the files that are copies.
    note: str | None = None  # What differs, for the reader.
    cuts: tuple[dict[str, int], ...] = ()  # 'joined': for each page track its file's disc and number, and its start in ms.


def is_various(artist: object) -> bool:
    return bool(name_keys(str(artist or "")) & _VARIOUS)


def same_name(own: object, given: object) -> bool:
    """An artist's or album's name, letter for letter, or the same name in Japanese and as it is read."""
    names = [_WAVE_DASH.sub(" ", str(name or "")) for name in (own, given)]
    return bool(fold(own)) and fold(own) == fold(given) or romaji_reads_as(*names, share=1)


def plain_title(title: object) -> str:
    return _SINGLE.sub("", str(title or ""))


def _read(title: object) -> str:
    """A title with its Japanese words for a version as the shared rules read them."""
    return _JAPANESE_VERSION.sub(lambda word: f" {_JAPANESE_VERSIONS[word[0]]} ", str(title or ""))


_Tracks = list[dict[str, object]]


def _sides(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object) -> tuple[_Tracks, _Tracks, set[str], set[str]]:
    """The files and the page's tracks, each marked instrumental where its own title, its album's or its heading says so, and
    the versions (live, demo, acoustic, remix) each side is whole."""
    own, given = _read(album.get("title")), _read(title)
    files = marked_files([{**file, "title": _read(file.get("title"))} for file in album.get("tracks") or []], own)
    listed = [marked for track in tracks for marked in marked_instrumental(
        [{**track, "title": _read(track.get("title"))}], given, _read(track.get("section")))]
    return files, listed, whole_performance(files, own), whole_performance(listed, given)


def is_another_take(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object) -> bool:
    """Whether one side is instrumental and the other not."""
    files, listed, _own, _given = _sides(album, tracks, title)
    return mostly_other_recordings(files, listed)


def _is_another_album(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object, places: Iterable[int] = ()) -> bool:
    """``is_another_take``, or only one side is live, a demo, acoustic or a remix, or the album's title names a part of a series
    that the page's title does not. The files may be one disc of the page (the tracks ``places``), whose number is then the part."""
    _files, _listed, own, given = _sides(album, tracks, title)
    discs = {int(tracks[index].get("disc") or 1) for index in places}
    disc = discs.pop() if len(discs) == 1 and len({track.get("disc") or 1 for track in tracks}) > 1 else None
    return bool(title) and names_another_part(album.get("title"), [title, *{track.get("section") for track in tracks}], disc=disc, release_title=title) \
        or bool(own) != bool(given) or is_another_take(album, tracks, title)


def _same_recordings(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object, places: Mapping[int, int]) -> dict[int, int]:
    """The pairs of one recording. None between two albums of another version or part, nor between two that name their versions
    otherwise where a file has no pair of its length."""
    if _is_another_album(album, tracks, title, places):
        return {}
    files, listed, own, given = _sides(album, tracks, title)

    def lengths_agree(index: int, place: int) -> bool:
        return bool(files[place].get("duration_seconds") and listed[index].get("length")) and track_length_agrees(files[place], listed[index])

    def same(index: int, place: int) -> bool:
        either_take = may_pair(files[place], listed[index])
        if either_take and not one_sided_performance(files[place], listed[index], own | given):
            return True
        # The word may only have been left out of the other title.
        return lengths_agree(index, place) and (either_take or not holds_other_take(listed, listed[index]))
    if own != given and (len(places) < max(len(files), len(listed)) or not all(lengths_agree(index, place) for index, place in places.items())):
        return {}
    return {index: place for index, place in places.items() if same(index, place)}


def match_page(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object,
               artist: object) -> Match | None:
    """``album``: title, artist, tracks in order. ``tracks``: the page's [{disc, title, length in milliseconds}], each with
    the ``section`` it stands under where the page has headings."""
    found = _fitted(album, tracks, title, artist)
    if found is None or not (same := _same_recordings(album, tracks, title, found.places)):
        return None
    if found.kind == JOINED or same == found.places:  # A file that holds several tracks has a title of its own.
        return found
    # One track of the whole list may be left without its pair, as where its title is another.
    apart = len(found.places) - len(same)
    return replace(found, places=same) if found.kind == EXACT and len(tracks) >= _TITLE_COUNTS_BELOW \
        and apart <= max(1, len(tracks) * (1 - _AGREE_SHARE)) else None


def _fitted(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object, artist: object) -> Match | None:
    local = album.get("tracks") or []
    if not local or not tracks or max(len(local), len(tracks)) > TRACK_LIMIT:
        return None
    if len(local) == len(tracks) and (found := _exchanged(local, tracks)):
        return found
    if len(local) == len(tracks) and (places := _same_tracks(album, local, tracks, title)):
        return Match(EXACT, places)
    if len(local) == len(tracks) and (found := _longer_files(album, local, tracks, title, artist)):
        return found
    if found := _headed(album, local, tracks, title):
        return found
    same_artist = same_name(album.get("artist"), artist)
    same_title = same_name(album.get("title"), title)
    # The tags may add an edition's words to the page's title.
    if same_artist and not same_title and len(tracks) > len(local) \
            and f"{fold(album.get('title'))} ".startswith(f"{fold(title) or '?'} ") and (found := _numbered_run(local, tracks)):
        return found
    if not same_artist or not same_title:
        return _in_any_order(local, tracks, told=True, same_artist=same_artist) if len(tracks) > len(local) else None
    if len(tracks) == len(local):
        return _lone_song(local, tracks) or _same_lengths(local, tracks) or _copied(local, tracks)
    if len(tracks) < len(local):
        return _copied(local, tracks) or _extra(local, tracks)
    title_track = len(local) == 1 and fold(local[0].get("title")) == fold(album.get("title"))
    if not title_track and (found := _missing(local, tracks) or _numbered_run(local, tracks) or _parts_of_suites(local, tracks)):
        return found
    # Without titles to compare the names carry the proof: a short or shared one does not.
    carries = not is_various(artist) and len(
        set(fold(f"{album.get('title')} {album.get('artist')}").split())) >= 2
    return _joined(local, tracks) or _in_any_order(local, tracks) if carries else None


def match_titles(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object, artist: object) -> Match | None:
    """For a catalogue's release alone (Discogs, MusicBrainz), where it gives no length of any track: the same artist, album
    title and number of tracks, and every track title in its place, no version of one named on one side only."""
    local = album.get("tracks") or []
    named = [(album.get("title"), title), *((file.get("title"), track.get("title")) for file, track in zip(local, tracks))]
    # A lone title says nothing.
    if not 2 <= len(local) == len(tracks) <= TRACK_LIMIT or any(track.get("length") for track in tracks) \
            or not same_name(album.get("artist"), artist) or title_share(album.get("title"), title) < SAME_TITLE_SHARE and not same_name(album.get("title"), title) \
            or not all(same_track_title(own, given) for own, given in named[1:]) \
            or any(versions_named(own) != versions_named(given) for own, given in named) \
            or _is_another_album(album, tracks, title):
        return None
    return Match(EXACT, {index: index for index in range(len(tracks))}, 0, NO_LENGTHS)


def longer_edition(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object, artist: object) -> dict[int, int] | None:
    """Under the same artist and title, a list that has every file in the same order, whatever its number, and more tracks:
    the file each track is."""
    local = album.get("tracks") or []
    if not _RUN_FROM <= len(local) < len(tracks) <= TRACK_LIMIT or not same_name(album.get("artist"), artist) \
            or not same_name(album.get("title"), title) or (found := _in_order(local, tracks)) is None \
            or len(_same_recordings(album, tracks, title, {index: place for place, index in found.items()})) < len(local):
        return None
    return {index: place for place, index in found.items()}


def match_whole(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object, artist: object) -> Match | None:
    """For a list no page's text bears out: the same artist and album title, and every track in its place by title and length."""
    local = album.get("tracks") or []
    if not 0 < len(local) == len(tracks) <= TRACK_LIMIT or not same_name(album.get("artist"), artist) \
            or not same_name(plain_title(album.get("title")), plain_title(title)) or not all(_agrees(file, track) for file, track in zip(local, tracks)) \
            or any(versions_named(file.get("title")) != versions_named(track.get("title")) for file, track in zip(local, tracks)) \
            or _is_another_album(album, tracks, title):
        return None
    return Match(EXACT, {index: index for index in range(len(tracks))})


def preference(page: Mapping[str, object]) -> tuple[bool, bool, int, bool, bool, int]:
    """Sorts the pages that fit: those that write their titles as they are, then the exact ones, then the fewest differences,
    then those with nothing to explain, then the artist's own, then the original release."""
    return bool(page.get("titles_cleaned")), page["match_kind"] != EXACT, page["difference"], page["match_note"] is not None, \
        not page.get("artists_own"), int(page["year"] or 9999)


def _agrees(file: Mapping[str, object], track: Mapping[str, object]) -> bool:
    # The length, cheap to compare, goes before the title.
    return track_length_agrees(file, track) and same_track_title(file.get("title"), track.get("title"))


def _same_tracks(album: Mapping[str, object], local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]],
                 title: object) -> dict[int, int] | None:
    if len(local) < _TITLE_COUNTS_BELOW and title_share(plain_title(album.get("title")), plain_title(title)) < SAME_TITLE_SHARE:
        return None
    left = list(range(len(tracks)))
    places: dict[int, int] = {}
    for place, file in enumerate(local):
        # Its own place first, then any other.
        found = next((index for index in sorted(left, key=lambda index: index != place) if _agrees(file, tracks[index])), None)
        if found is not None:
            left.remove(found)
            places[found] = place
    return places if len(places) >= len(local) * _AGREE_SHARE else None


def _exchanged(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]]) -> Match | None:
    """Every title in its place and every length too, but for two files, each as long as the other's track and far from
    its own."""
    unlike = [place for place, (file, track) in enumerate(zip(local, tracks)) if not track_length_agrees(file, track)]
    if len(unlike) != 2 or len(local) < _TITLE_COUNTS_BELOW \
            or not all(same_track_title(file.get("title"), track.get("title")) for file, track in zip(local, tracks)):
        return None
    one, other = unlike
    if not track_length_agrees(local[one], tracks[other]) or not track_length_agrees(local[other], tracks[one]) \
            or any(abs(seconds_longer(local[place], tracks[place])) < _EXCHANGED_FROM_SECONDS for place in unlike):
        return None
    # What is heard decides, not the title.
    places = {**{index: index for index in range(len(tracks))}, one: other, other: one}
    return Match(EXACT, places, 0, f"\u201c{str(local[one]['title'])[:50]}\u201d and \u201c{str(local[other]['title'])[:50]}\u201d have each other's length; "
                                   "their titles are probably exchanged.")


def seconds_longer(file: Mapping[str, object], track: Mapping[str, object]) -> float:
    return float(file.get("duration_seconds") or 0) - float(track.get("length") or 0) / 1000


def _numbered_run(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]]) -> Match | None:
    """The files are some tracks of one of the page's discs, each by its number there, its title and its length."""
    discs: dict[int, list[int]] = {}
    for index, track in enumerate(tracks):
        discs.setdefault(int(track.get("disc") or 1), []).append(index)
    numbers = [int(file.get("track_number") or 0) for file in local]
    if len(local) < _RUN_FROM or len(set(numbers)) < len(numbers) or min(numbers) < 1 \
            or len({file.get("disc_number") or 1 for file in local}) > 1:
        return None
    for listed in discs.values():
        if max(numbers) <= len(listed) and all(_agrees(file, tracks[listed[number - 1]]) for file, number in zip(local, numbers)):
            return _part({listed[number - 1]: place for place, number in enumerate(numbers)}, tracks)
    return None


def _longer_files(album: Mapping[str, object], local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]],
                  title: object, artist: object) -> Match | None:
    """The same songs in the same order by the same artist, and no file shorter than its track: gaps or silence were added.
    The songs carry the proof, so the album's title may be a translation. An artist's other names (``album``'s
    ``artist_names``) are asked for only when the rest fits."""
    longer = [seconds_longer(file, track) for file, track in zip(local, tracks)]
    if len(local) < _LONGER_FROM or not all(track.get("length") and (track_length_agrees(file, track) or 0 < more <= _LONGER_SECONDS)
                                            for file, track, more in zip(local, tracks, longer)) \
            or not all(same_track_title(file.get("title"), track.get("title")) for file, track in zip(local, tracks)) \
            or any(versions_named(own) != versions_named(given) for own, given in (
                (album.get("title"), title), *((file.get("title"), track.get("title")) for file, track in zip(local, tracks)))):
        return None
    others = album.get("artist_names")
    if not same_name(album.get("artist"), artist) and not any(same_name(name, artist) for name in (others() if others else ())):
        return None
    return Match(EXACT, {index: index for index in range(len(tracks))}, 0,
                 f"The files are up to {round(max(longer))} seconds longer than the page's tracks.")


def lone_song_agrees(file: Mapping[str, object], track: Mapping[str, object]) -> bool:
    """Whether the one song of an album can be the one of a page: some seconds apart only under the same title."""
    return not file.get("duration_seconds") or not track.get("length") or track_length_agrees(file, track) \
        or abs(seconds_longer(file, track)) <= LONE_SECONDS and same_track_title(file.get("title"), track.get("title")) \
        and versions_named(file.get("title")) == versions_named(track.get("title"))


def _lone_song(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]]) -> Match | None:
    (file, *more), track = local, tracks[0]
    if more or not file.get("duration_seconds") or not track.get("length") or track_length_agrees(file, track) or not lone_song_agrees(file, track):
        return None
    return Match(EXACT, {0: 0}, 0, f"The file is {round(abs(seconds_longer(file, track)))} seconds {'longer' if seconds_longer(file, track) > 0 else 'shorter'} than the page's track.")


def versions_named(title: object) -> frozenset[str]:
    """The versions and other cuts a title names."""
    title = _read(title)
    return frozenset(_versions_named(title)) | _CUT_WORDS.intersection(fold(title).split())


def _same_lengths(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]]) -> Match | None:
    """The parts of a suite named another way, for one: the titles differ, and every length says the same track."""
    pairs = [(float(file.get("duration_seconds") or 0), float(track.get("length") or 0) / 1000) for file, track in zip(local, tracks)]
    if not all(own and given and abs(own - given) <= _SAME_LENGTH_SECONDS for own, given in pairs) \
            or len({round(own) for own, _given in pairs}) < _LENGTHS_FROM:
        return None
    unlike = sum(not same_track_title(file.get("title"), track.get("title")) for file, track in zip(local, tracks))
    if len(local) - unlike < len(local) * _SOME_TITLES_SHARE:
        return None
    return Match(EXACT, {index: index for index in range(len(tracks))}, 0,
                 f"{_counted(unlike, 'track title')} {'differs' if unlike == 1 else 'differ'}; every length agrees.")


def _missing(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]]) -> Match | None:
    count: Counter[int] = Counter()
    numbered = {}
    for index, track in enumerate(tracks):
        disc = int(track.get("disc") or 1)
        count[disc] += 1
        numbered[disc, count[disc]] = index
    places = {}
    for place, file in enumerate(local):
        index = numbered.get((int(file.get("disc_number") or 1), file.get("track_number")))
        if index is None or index in places or not _agrees(file, tracks[index]):
            break
        places[index] = place
    if len(places) < len(local):
        found = _in_order(local, tracks) if len(count) == 1 and len({file.get("disc_number") or 1 for file in local}) > 1 else None
        if found is None:
            return None
        places = {index: place for place, index in found.items()}
    return _part(places, tracks)


def _parts_of_suites(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]]) -> Match | None:
    """The page writes a suite's name before its parts ("Suite: Part"), the files only the part."""
    if len(local) < _RUN_FROM or not any(": " in str(track["title"]) for track in tracks):
        return None
    found = _missing(local, [{**track, "title": str(track["title"]).split(": ", 1)[-1]} for track in tracks])
    return found and replace(found, note=f"{found.note} The page writes a suite's name before its parts.")


def _part(places: dict[int, int], tracks: Sequence[Mapping[str, object]]) -> Match:
    more = len(tracks) - len(places)
    if set(places) == set(range(len(places))):
        return Match(LONGER, places, more, f"The page lists {_counted(more, 'more track')}.")
    return Match(MISSING, places, more, f"{_counted(more, 'track')} of {len(tracks)} missing.")


def _extra(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]]) -> Match | None:
    if len(tracks) < max(_EXTRA_FROM_TRACKS, len(local) / 2):
        return None
    places = _in_order(tracks, local)
    if places is None:
        return None
    more = len(local) - len(tracks)
    return Match(EXTRA, places, more, f"{_counted(more, 'file')} {'is' if more == 1 else 'are'} not on the page.")


def _copied(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]]) -> Match | None:
    """The page's songs, and each of them once more in every other version among the files. The page lists the same versions
    or none."""
    (songs, copies), (listed, listed_copies) = _versions(local), _versions(tracks)
    timed = any(track.get("length") for track in tracks)
    if not copies or len(songs) != len(listed) or listed_copies and listed_copies.keys() != copies.keys() \
            or not timed and len(songs) == 1:  # A lone title without a length says nothing.
        return None

    def same(place: int, index: int) -> bool:
        return _agrees(local[place], tracks[index]) if timed else same_track_title(local[place].get("title"), tracks[index].get("title"))
    places = dict(zip(listed, songs))
    titles = sorted(fold(local[place].get("title")) for place in songs)
    for version, copied in copies.items():
        if sorted(title for title, _place in copied) != titles:
            return None
        if listed_copies:
            if len(listed_copies[version]) != len(songs):
                return None
            # The version of the song that stands at the same place in the page's list of songs.
            by_title = {title: place for title, place in copied}
            named = [title for title, _index in listed_copies[version]]
            if named != [fold(tracks[index].get("title")) for index in listed]:
                return None
            places |= {index: by_title[fold(local[song].get("title"))] for (_title, index), song in zip(listed_copies[version], songs)}
    if listed_copies and not timed and any(index != place for index, place in places.items()):
        return None  # Without lengths the order is part of the proof.
    if not all(same(place, index) for index, place in places.items()):
        return None
    more = len(local) - len(songs)
    return Match(EXACT, places, more, " ".join((
        f"{_counted(more, 'file')} {'is a karaoke or instrumental version' if more == 1 else 'are karaoke or instrumental versions'} of its songs.",
        *(() if timed else (NO_LENGTHS,)))))


def _versions(tracks: Sequence[Mapping[str, object]]) -> tuple[list[int], dict[str, list[tuple[str, int]]]]:
    """The places of the songs, and by the word for it each other version: its song's title and its place."""
    songs, copies = [], {}
    for place, track in enumerate(tracks):
        title = str(track.get("title") or "")
        if version := _COPY.search(title):
            word = version[1].casefold()
            copies.setdefault(_COPY_WORDS.get(word, word), []).append((fold(title[:version.start()]), place))
        else:
            songs.append(place)
    return songs, copies


def _in_order(few: Sequence[Mapping[str, object]], many: Sequence[Mapping[str, object]]) -> dict[int, int] | None:
    """Where in ``many`` each of ``few`` is, in the same order; files and page tracks either way round."""
    places, at = {}, 0
    for index, one in enumerate(few):
        while at < len(many) and not (_agrees(one, many[at]) if "duration_seconds" in one else _agrees(many[at], one)):
            at += 1
        if at == len(many):
            return None
        places[index] = at
        at += 1
    return places


def _headed(album: Mapping[str, object], local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]],
            title: object) -> Match | None:
    """Each file is one heading of the page: by its title, and by the sum of the tracks under it."""
    parts = [(section, list(run)) for section, run in groupby(range(len(tracks)), key=lambda index: tracks[index].get("section"))]
    if len(parts) != len(local) or len(tracks) == len(local) or not all(track.get("length") for track in tracks) \
            or title_share(album.get("title"), title) < SAME_TITLE_SHARE:
        return None
    places, cuts = {}, []
    for place, (file, (section, run)) in enumerate(zip(local, parts)):
        start = 0
        for index in run:
            places[index] = place
            cuts.append(_cut(file, place, start))
            start += int(tracks[index]["length"])
        if not section or not same_track_title(file.get("title"), section) \
                or abs(start / 1000 - float(file.get("duration_seconds") or 0)) > _JOINED_WITHIN_SECONDS:
            return None
    return Match(JOINED, places, 0, f"{len(tracks)} tracks in {_counted(len(local), 'file')}.", tuple(cuts))


def _cut(file: Mapping[str, object], place: int, start: int) -> dict[str, int]:
    return {"disc": int(file.get("disc_number") or 1), "number": int(file.get("file_track_number", file.get("track_number")) or place + 1), "start": start}


def _joined(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]]) -> Match | None:
    lengths = [float(track.get("length") or 0) / 1000 for track in tracks]
    if not all(lengths):
        return None
    places, cuts, index, strangers = {}, [], 0, 0
    for place, file in enumerate(local):
        whole, start, first = float(file.get("duration_seconds") or 0), 0.0, index
        # Up to the track end nearest to the file's: the next one is taken only when it comes closer.
        while index < len(tracks) and (start == 0 or abs(start + lengths[index] - whole) < abs(start - whole)):
            places[index] = place
            cuts.append(_cut(file, place, round(start * 1000)))
            start += lengths[index]
            index += 1
        if not start or abs(start - whole) > _JOINED_WITHIN_SECONDS:
            return None
        strangers += index == first + 1 and not same_track_title(file.get("title"), tracks[first].get("title"))
    if index < len(tracks) or strangers * 2 > len(local):
        return None
    return Match(JOINED, places, 0, f"{len(tracks)} tracks in {_counted(len(local), 'file')}.", tuple(cuts))


def _in_any_order(local: Sequence[Mapping[str, object]], tracks: Sequence[Mapping[str, object]], *, told: bool = False,
                  same_artist: bool = True) -> Match | None:
    """The files fill the page in one way only, each with one track or a run of them. ``told``: the names do not carry the
    proof, so each file's own title must tell which tracks it is, and without the artist two must be a track's own title."""
    if not all(track.get("length") for track in tracks):
        return None
    runs: dict[int, list[tuple[int, int]]] = {}  # By the first track: (file, the track after its last).
    for place, file in enumerate(local):
        fitting = _runs(file, tracks)
        for start, end, shown in [run for run in fitting if run[2]] or ([] if told else fitting):
            if shown or end - start > 1:  # One track of another name is another song.
                runs.setdefault(start, []).append((place, end))
    covers, steps = [], [0]

    def fill(start: int, chosen: tuple[tuple[int, int, int], ...]) -> None:
        steps[0] += 1
        if len(covers) > 1 or steps[0] > _COVER_STEPS:
            return
        if start == len(tracks):
            if len(chosen) == len(local):
                covers.append(chosen)
            return
        used = {place for place, _start, _end in chosen}
        for place, end in runs.get(start, ()):
            if place not in used:
                fill(end, (*chosen, (place, start, end)))
    fill(0, ())
    if len(covers) != 1 or steps[0] > _COVER_STEPS:
        return None
    titled = sum(end - start == 1 for _place, start, end in covers[0])
    if told and titled < (1 if same_artist else 2):
        return None
    places, cuts = {}, []
    for place, start, end in covers[0]:
        at = 0
        for index in range(start, end):
            places[index] = place
            cuts.append(_cut(local[place], place, at))
            at += int(tracks[index]["length"])
    return Match(JOINED, places, 0, f"{len(tracks)} tracks in {_counted(len(local), 'file')}."
                 + (" The page's album title or artist is not the files'." if told else ""), tuple(cuts))


def _runs(file: Mapping[str, object], tracks: Sequence[Mapping[str, object]]) -> list[tuple[int, int, bool]]:
    """Every run of tracks as long as the file: its first track, the one after its last, and whether the file's title
    tells that it is this run."""
    whole, title, found = float(file.get("duration_seconds") or 0), f" {fold(file.get('title'))} ", []
    ranges = {(int(first), int(last)) for first, last in _RANGE.findall(str(file.get("title") or ""))}
    for start in range(len(tracks)):
        length = 0.0
        for end in range(start + 1, len(tracks) + 1):
            length += float(tracks[end - 1]["length"]) / 1000
            if length - whole > _JOINED_WITHIN_SECONDS:
                break
            if end == start + 1:
                if _agrees(file, tracks[start]):
                    found.append((start, end, True))
            elif whole - length <= _JOINED_WITHIN_SECONDS:
                names = [fold(track.get("title")) for track in tracks[start:end]]
                found.append((start, end, (start + 1, end) in ranges or all(name and f" {name} " in title for name in names)))
    return found


def _counted(number: int, one: str) -> str:
    return f"{number} {one}{'' if number == 1 else 's'}"
