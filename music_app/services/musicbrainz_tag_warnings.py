"""How far an edit goes against MusicBrainz (Delivery 2, three levels for
artist names). ``static/js/runtime/musicbrainz-tag-warnings.js`` answers the same for each keystroke;
``tests/fixtures/musicbrainz/tag-warning-cases.json`` holds the two together.

Titles follow Data Correction's kinds. An artist name has three levels: one letter is a typo
(hint); two or three letters, up to half the name, is a hint that still asks before saving; a
word added, removed or replaced, or anything more, is a big difference (panel, and asks).
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from music_app.services.artist_credit_parts import collapsed_release
from music_app.services.musicbrainz_correction_kinds import (
    AUTO_KINDS,
    classify,
    comparable,
    credited_album_artist,
    edit_distance,
    paired_tracks,
    plain_letters,
    released_track_artist,
)
from music_app.services.musicbrainz_release_identity_postgres import parse_track_pairing

_MAX_LETTERS = 3


def warning_level(field: str, value: object, musicbrainz: object) -> str:
    """same, hint (the line under the field) or panel."""
    if not str(musicbrainz or "").strip() or comparable(value) == comparable(musicbrainz):
        return "same"
    if not plain_letters(comparable(value)) and not plain_letters(comparable(musicbrainz)):
        # Symbols alone have no letters to be near on.
        return "panel"
    if field in ("album", "title"):
        return "hint" if classify(field, value, musicbrainz) in AUTO_KINDS else "panel"
    return "hint" if _artist_letters(value, musicbrainz) is not None else "panel"


def asks_first(field: str, value: object, musicbrainz: object) -> bool:
    """Whether saving this change, the album's or a song's name or artist, opens the confirm dialog: a big
    difference (an edition suffix excepted), or an artist name two or three letters away."""
    level = warning_level(field, value, musicbrainz)
    if field not in ("album", "album_artist", "artist", "title") or level == "same":
        return False
    if field in ("album", "title"):
        return level == "panel" and classify(field, value, musicbrainz) != "edition_suffix"
    return level == "panel" or (_artist_letters(value, musicbrainz) or 0) > 1


def editor_values(release: Mapping[str, object], tracks: Iterable[Mapping[str, object]]) -> dict[str, object] | None:
    """What Edit Tags compares each tag against, from album details' release row: the release (as the
    confirm dialog names it), its title, its album artist as credited, and each local track's title and artist on the
    release, as Edit Tags knows the track, paired as Data Correction pairs them. A release group match has no tracklist or
    credit: only its title. None without a match."""
    state = release.get("state")
    if state not in ("release", "release_group"):
        return None
    title = str(release.get("release_title") or release.get("group_title") or "").strip()
    if not title:
        return None
    collapsed = collapsed_release(release.get("artist_credit"), release.get("media"))
    artist = credited_album_artist(collapsed["release_credit_parts"]) if state == "release" else ""
    pairs = paired_tracks({"media": collapsed["media"], "disc_position": release.get("disc_position"),
                           "pairing": parse_track_pairing(release), "tracks": list(tracks)}) if state == "release" else []
    year = release.get("original_year")
    named = f"{artist} – {title}" if artist else title
    return {"album_key": release.get("album_key"), "release": f"{named} ({year})" if year else named,
            "album": title, "album_artist": artist,
            "tracks": {_editor_identity(local): str(remote.get("title") or "")
                       for _disc, _number, local, remote in pairs if _editor_identity(local) and remote.get("title")},
            "track_artists": {_editor_identity(local): named_artist for _disc, _number, local, remote in pairs
                              if _editor_identity(local)
                              and (named_artist := released_track_artist(remote, collapsed["release_credit_parts"]))}}


def _editor_identity(track: Mapping[str, object]) -> str:
    """How Edit Tags knows a track (getTagEditorTrackIdentity): its path, else its CUE segment."""
    return str(track.get("path") or track.get("cue_segment_ref") or "")


def _artist_letters(value: object, musicbrainz: object) -> int | None:
    """Letters between two artist names that are near; None when they are not."""
    mine, theirs = comparable(value), comparable(musicbrainz)
    left, right = plain_letters(mine), plain_letters(theirs)
    if left == right:
        return 0
    my_words, their_words = _words(mine), _words(theirs)
    if len(my_words) != len(their_words):
        return None
    for my_word, their_word in zip(my_words, their_words):
        allowed = max(1, min(_MAX_LETTERS, len(their_word) // 2))
        if edit_distance(my_word, their_word, limit=allowed) > allowed:
            return None
    letters = edit_distance(left, right, limit=_MAX_LETTERS)
    if letters <= 1 or (letters <= _MAX_LETTERS and letters * 2 <= len(right)):
        return letters
    return None


def _words(text: str) -> list[str]:
    words = (plain_letters(word) for word in re.split(r"\s+", text))
    return [word for word in words if word]
