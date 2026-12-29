"""The song a loose track is, by the names its file and its folder give: for one without an artist or a title tag.

A file name is read in every way it is usually written ("Artist - Title", "Title - Artist", "Title.Artist.1998"), with
and without what stands in brackets, and MusicBrainz is asked for each reading; the title and the length decide. A song
is certain where the file names its artist and its title as MusicBrainz does and the length agrees. A name spelled
otherwise, a title followed by its lyrics, an artist only the folder names, or a title and a length alone wait for a
person. Nothing is found where several songs fit.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from music_app.services.filename_evidence import (
    comparable_title,
    is_placeholder,
    names_no_artist_folder,
    parse_album_folder,
    parse_file_name,
    title_missing,
)
from music_app.services.musicbrainz_correction_kinds import edit_distance, plain_letters, plain_letters_spaced
from music_app.services.musicbrainz_evidence import name_relation, title_agreement, version_kinds
from music_app.services.musicbrainz_loose_tracks import (
    ANSWERED,
    CERTAIN_SECONDS,
    NOTHING,
    decide_loose_track,
    of_its_artist,
    seconds_apart,
    title_for_name,
    with_its_year,
)
from music_app.services.musicbrainz_track_order import same_track_title

_DASHES = re.compile(r"\s+[-–—]\s+")
_NOTE = re.compile(r"\s*[(\[][^()\[\]]*[)\]]")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_LETTERS = re.compile(r"[^\W\d_]{2}")
# Readings of one name that are asked about, and artists of one reading: each is a request or two.
_MAX_READINGS, _MAX_ARTISTS = 6, 5
# Words after a title that make it a title with its lyrics, and the letters such a title takes.
_LYRICS_WORDS, _BEGUN_LETTERS = 4, 4
# How far a misspelt artist may be from the name matched, and the letters it takes for that to mean anything.
_ARTIST_EDITS, _ARTIST_LETTERS = 2, 6


def named_by_its_file(track: Mapping[str, object]) -> dict[str, object]:
    """The track with the ``readings`` of its names: each a ``title``, the ``artist`` or None, and whether the file or
    its tag names that artist (``sure``). None where both tags are there, or the title tag is not one of them."""
    return {**track, "readings": _readings(track)}


def _readings(track: Mapping[str, object]) -> list[dict[str, object]]:
    name = str(track.get("file_name") or "")
    tagged = None if is_placeholder("artist", track.get("artist")) else str(track["artist"])
    untitled = title_missing(track.get("title"), name)
    parsed = parse_file_name(name)
    if tagged and not untitled or not parsed or not parsed["title"]:
        return []
    text = comparable_title(str(parsed["title"]))
    pairs = [(text, parsed["artist"])] if parsed["artist"] else _pairs(text)
    if tagged:
        pairs = [(title, tagged) for title, artist in [*pairs, (text, None)]
                 if not artist or plain_letters(str(artist)) == plain_letters(tagged)]
        folder_artist = None
    else:
        folder_artist = _folder_artist(track) if not any(artist for _title, artist in pairs) else None
    found = []
    for title, artist in pairs:
        for spelling in (title, _without_notes(title)):
            reading = {"title": spelling, "artist": artist or folder_artist, "sure": bool(artist)}
            if reading not in found and _LETTERS.search(spelling) and not is_placeholder("title", spelling) \
                    and not (artist and is_placeholder("artist", artist)) \
                    and (untitled or same_track_title(track.get("title"), spelling)):
                found.append(reading)
    return found[:_MAX_READINGS]


def _pairs(text: str) -> list[tuple[str, str | None]]:
    parts = _DASHES.split(text)
    if len(parts) == 2:
        return [(parts[1], parts[0]), (parts[0], parts[1])]
    if len(parts) > 2:
        return [(" - ".join(parts[1:]), parts[0]), (parts[-1], parts[0]), (parts[-1], parts[-2])]
    parts = text.split(".")
    if len(parts) > 2 and _YEAR.fullmatch(parts[-1].strip()):
        parts.pop()
    if len(parts) == 2 and not parts[1].startswith(" ") and all(map(_LETTERS.search, parts)):
        return [(parts[0], parts[1]), (parts[1], parts[0])]
    return [(text, None)]


def _without_notes(title: str) -> str:
    """The title without what stands in brackets ("(cover of a band)"), but with a version it names ("(Live)")."""
    return " ".join(_NOTE.sub(lambda note: note[0] if version_kinds(note[0]) else " ", title).split())


def _folder(track: Mapping[str, object]) -> str:
    """The file's folder below its library root."""
    path, root = (str(track.get(key) or "").replace("\\", "/") for key in ("private_path", "root_path"))
    root = root.rstrip("/") + "/"
    return path[len(root):].rpartition("/")[0] if len(root) > 1 and path.casefold().startswith(root.casefold()) else ""


def _folder_artist(track: Mapping[str, object]) -> str | None:
    """The artist of "Artist - Album" or "Artist/1999 - Album", or of a folder that is named by the artist alone."""
    names = parse_album_folder(_folder(track))
    artist = names["artist_hint"] or (None if names["year"] else names["album"])
    return None if not artist or names_no_artist_folder(str(artist)) else str(artist)


# -- the look-ups -------------------------------------------------------------------------------------------------------
class _NotAnswered(Exception):
    """MusicBrainz did not answer: the track is asked about again later."""


def match_named_song(track: Mapping[str, object], client) -> tuple[str, dict[str, object]]:
    """What MusicBrainz says of the track's ``readings``, as ``match_loose_track``: the names as they are written
    first, then spelled otherwise, and a title that comes without an artist by its length."""
    readings = track["readings"]
    try:
        waiting = {}
        for reading in readings:
            if reading["artist"]:
                found = _as_written(track, reading, client)
                if found and found["state"] == "certain":
                    return "complete", found
                _add(waiting, found)
        if not waiting:
            for reading in readings:
                if reading["artist"]:
                    _add(waiting, _spelled_otherwise(track, reading, client))
        if not waiting and not any(reading["sure"] for reading in readings):
            for title in dict.fromkeys(reading["title"] for reading in readings):
                _add(waiting, _by_its_length(track, str(title), client))
        # Several songs that fit are no answer.
        return "complete", next(iter(waiting.values())) if len(waiting) == 1 else dict(NOTHING)
    except _NotAnswered as error:
        return str(error), dict(NOTHING)


def _add(waiting: dict[object, dict[str, object]], found: dict[str, object] | None) -> None:
    if found:
        waiting.setdefault((found.get("artist"), plain_letters(str(found["title"]))), found)


def _answer(found: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    if found.get("classification") not in ANSWERED and not found.get(key):
        raise _NotAnswered(str(found.get("classification")))
    return list(found.get(key) or [])


def _as_written(track: Mapping[str, object], reading: Mapping[str, object], client) -> dict[str, object] | None:
    """The song of exactly one artist of that very name, or of the artist the file is tagged with and matched to."""
    if track.get("artist_mbid"):
        classification, decision = of_its_artist({**track, "title": reading["title"]}, client)
        if classification != "complete":
            raise _NotAnswered(classification)
        if decision["state"] == "none":
            return None
        if decision["title"] and title_agreement(reading["title"], decision["title"]) != "exact":
            decision["state"] = "review"
        return _titled(track, reading, decision)
    songs = _songs(_answer(client.search_recordings(reading["title"], [], credit_name=reading["artist"]),
                           "recordings"), reading["title"], track)
    by_artist: dict[tuple[object, str], list[Mapping[str, object]]] = {}
    for credit, recording in songs:
        if plain_letters(credit[1]) == plain_letters(str(reading["artist"])):
            by_artist.setdefault(credit, []).append(recording)
    if len(by_artist) != 1:
        return None
    [(artist, recordings)] = by_artist.items()
    same = [recording for recording in recordings if title_agreement(reading["title"], recording["title"]) == "exact"]
    return _decided(track, reading, artist, same or recordings, client, certain=reading["sure"] and bool(same))


def _spelled_otherwise(track: Mapping[str, object], reading: Mapping[str, object], client) -> dict[str, object] | None:
    """The song of an artist whose name is near the one read, or known by it, with a title near the one read or at its
    beginning (its lyrics follow): always for a person to approve."""
    if track.get("artist_mbid"):
        artists = [track["artist_mbid"]]
    else:
        artists = [candidate["mbid"] for candidate in _answer(
            client.search_artists(reading["artist"], fuzzy=True, max_pages=1), "candidates")
            if _near_name(str(reading["artist"]), candidate)][:_MAX_ARTISTS]
    if not artists:
        return None
    recordings = _answer(client.search_recordings(reading["title"], artists, any_words=True, limit=100), "recordings")
    fitting: dict[str, list[tuple[tuple[object, str], Mapping[str, object]]]] = {}
    for title, titled in _beginnings(str(reading["title"]), recordings):
        fitting[title] = [(artist, recording) for artist, recording in _songs(titled, title, track, CERTAIN_SECONDS)
                          if artist[0] in artists]
    # The longest title that begins the name: "Harbour Glass" before "Harbour".
    title = max((title for title, songs in fitting.items() if songs), key=len, default=None)
    if title is None or len({artist for artist, _recording in fitting[title]}) != 1:
        return None
    return _decided(track, {**reading, "title": title}, fitting[title][0][0],
                    [recording for _artist, recording in fitting[title]], client)


def _by_its_length(track: Mapping[str, object], title: str, client) -> dict[str, object] | None:
    """The one artist's song of exactly this title and length, whatever the artist: for a person to approve."""
    seconds = float(track.get("duration_seconds") or 0)
    if not seconds:
        return None
    found = client.search_recordings(title, [], seconds=seconds, limit=100)
    songs = [(artist, recording) for artist, recording in _songs(
        _answer(found, "recordings"), title, track, CERTAIN_SECONDS) if same_track_title(title, recording["title"])]
    if found.get("truncated") or len({artist for artist, _recording in songs}) != 1:
        return None
    return _decided(track, {"title": title}, songs[0][0], [recording for _artist, recording in songs], client)


def _songs(recordings: Iterable[Mapping[str, object]], title: object, track: Mapping[str, object],
           seconds: float | None = None) -> list[tuple[tuple[object, str], Mapping[str, object]]]:
    """The recordings of one artist alone that are the track's song under ``title``, each with that artist."""
    named = {**track, "title": title}
    return [(credit[0], recording) for recording in recordings
            for credit in [list(zip(recording.get("artist_mbids") or (), recording.get("artist_names") or ()))]
            if len(credit) == 1 and (apart := seconds_apart(named, recording)) is not None
            and (seconds is None or apart <= seconds)]


def _decided(track: Mapping[str, object], reading: Mapping[str, object], artist: tuple[object, str],
             recordings: list[Mapping[str, object]], client, *, certain: bool = False) -> dict[str, object] | None:
    album = "" if is_placeholder("album", track.get("album")) else track["album"]
    if not album and (held := parse_album_folder(_folder(track))["album"]):
        recordings = [_on_album(recording, str(held)) for recording in recordings]
    decision = decide_loose_track({**track, "title": reading["title"], "artist": artist[1], "artist_mbid": artist[0],
                                   "album": album}, recordings=recordings)
    if decision["state"] == "none":
        return None
    if not certain:
        decision["state"] = "review"
    classification, decision = with_its_year(track, decision, client)
    if classification != "complete":
        raise _NotAnswered(classification)
    return _titled(track, reading, decision if track.get("artist_mbid") else {**decision, "artist": artist[1]})


def _on_album(recording: Mapping[str, object], album: str) -> Mapping[str, object]:
    """The recording on the releases of the album its folder names, where it is on one."""
    held = [release for release in recording.get("releases") or []
            if same_track_title(album, (release.get("release_group") or {}).get("title"))]
    return {**recording, "releases": held} if held else recording


def _titled(track: Mapping[str, object], reading: Mapping[str, object],
            decision: dict[str, object]) -> dict[str, object]:
    if not title_missing(track.get("title"), str(track["file_name"])):
        return decision
    found = decision["title"] or reading["title"]
    return {**decision, "title": title_for_name(reading["title"], str(found)), "untitled": True}


def _near_name(name: str, candidate: Mapping[str, object]) -> bool:
    if name_relation(name, dict(candidate)) in {"same", "spelling"}:
        return True
    read, letters = (plain_letters(plain_letters_spaced(text)) for text in (name, candidate["canonical_name"]))
    return len(letters) >= _ARTIST_LETTERS and edit_distance(read, letters, limit=_ARTIST_EDITS) <= _ARTIST_EDITS


def _beginnings(title: str, recordings: list[Mapping[str, object]]
                ) -> list[tuple[str, list[Mapping[str, object]]]]:
    """The title as it is read, with every recording, and each beginning of it that lyrics follow, with the recordings
    of as many words."""
    words, by_length = title.split(), {}
    for recording in recordings:
        by_length.setdefault(len(str(recording.get("title") or "").split()), []).append(recording)
    begun = [(" ".join(words[:count]).rstrip(" ,.;:-–—"), titled) for count, titled in by_length.items()
             if 0 < count <= len(words) - _LYRICS_WORDS]
    return [(title, recordings), *((beginning, titled) for beginning, titled in begun
                                   if len(plain_letters(beginning)) >= _BEGUN_LETTERS)]
