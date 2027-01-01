"""A loose track whose missing album tag the app filled stays a loose track.

The app stores the album it wrote with the file (``kept_loose_album``). While the file's album tag still says it, the
file is grouped exactly like an untagged one: never an album, never part of one, and never counted among its folder's
album titles. A tag changed by a person no longer equals it, and the ordinary rules apply.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from music_app.models.library import Track
from music_app.services.album_local_membership import LONE_TRACK_LABEL, rejected_local_album_paths
from music_app.services.cache import deserialize_file_entry, serialize_file_entry
from music_app.services.library import build_albums_from_file_cache


def _file(folder, name, *, album, filled=False, number=1, **changes):
    track = Track(**{"path": Path(folder) / f"{name}.flac", "title": name, "track_number": number, "disc_number": 1,
                     "artist": "Copper Tide", "album_artist": "Copper Tide", "album": album, "year": 2001,
                     "duration_seconds": 200 + number, **changes})
    entry = {**asdict(track), "path": str(track.path)}
    return {**entry, "kept_loose_album": album} if filled else entry


def _albums(entries):
    return {album.name: sorted(track.title for track in album.tracks)
            for album in build_albums_from_file_cache({entry["path"]: entry for entry in entries})}


def test_a_filled_track_is_no_album_of_its_own():
    assert _albums([_file("songs", "Harbour Glass", album="Salt Roads", filled=True)]) == {}


def test_a_filled_track_never_joins_the_local_album_of_that_name():
    entries = [_file("Salt Roads", "First Light", album="Salt Roads", number=1),
               _file("Salt Roads", "Low Water", album="Salt Roads", number=2),
               _file("songs", "Harbour Glass", album="Salt Roads", number=3, filled=True)]
    assert _albums(entries) == {"Salt Roads": ["First Light", "Low Water"]}


def test_two_filled_tracks_of_one_album_do_not_form_it():
    assert _albums([_file("songs", "Harbour Glass", album="Salt Roads", number=3, filled=True),
                    _file("songs", "Low Water", album="Salt Roads", number=2, filled=True)]) == {}


def test_filled_tracks_do_not_turn_a_neighbours_lone_file_loose():
    entries = [_file("mixed", "Kept One", album="Kept Album", number=3),
               _file("mixed", "Kept Two", album="Kept Album", number=4),
               _file("mixed", "Stray Song", album="Stray Album", number=12),
               _file("mixed", "Harbour Glass", album="Salt Roads", number=7, filled=True)]
    labels = rejected_local_album_paths(entries)
    assert LONE_TRACK_LABEL not in labels.values(), "two album titles in the folder, as before the tag was filled"
    assert labels.get(entries[3]["path"]), "the filled track carries a label, so Loose Tracks lists it"


def test_a_person_changing_the_album_tag_ends_it():
    entry = _file("songs", "Harbour Glass", album="Salt Roads", filled=True)
    assert _albums([{**entry, "album": "My Harbour Songs"}]) == {"My Harbour Songs": ["Harbour Glass"]}


def test_the_stored_scan_entry_keeps_the_filled_album():
    entry = {**_file("songs", "Harbour Glass", album="Salt Roads", filled=True), "mtime": 1.0, "size": 10}
    assert deserialize_file_entry(serialize_file_entry(entry)).get("kept_loose_album") == "Salt Roads"


def test_problematic_files_lists_no_problem_for_a_filled_track():
    from music_app.services.library_browse_postgres import _physical_file_problem_reasons

    entry = _file("songs", "Harbour Glass", album="Salt Roads", filled=True)
    label = rejected_local_album_paths([entry]).get(entry["path"])
    assert label, "the filled track is labelled"
    assert list(_physical_file_problem_reasons({**entry, "local_album_membership_problem": label}, {})) == []


def test_a_watched_change_read_again_from_the_file_keeps_the_filled_album():
    from music_app.services.scan_cache_persistence import _with_kept_loose_albums

    filled = _file("songs", "Harbour Glass", album="Salt Roads", filled=True)
    path, read_again = filled["path"], _file("songs", "Harbour Glass", album="Salt Roads")
    other = _file("songs", "Low Water", album="Second Tide")

    entries = _with_kept_loose_albums({path: read_again, other["path"]: other}, {path: filled, other["path"]: other})

    assert _albums(entries.values()) == {"Second Tide": ["Low Water"]}
    assert "kept_loose_album" not in entries[other["path"]]


def test_a_scan_stores_a_filled_track_on_no_album_beside_the_album_of_that_name():
    """The row builder gives a file no album holds an album of its own from its tag, or the stored one of that name."""
    from music_app.services.scan_cache_persistence import _inventory_rows_from_albums

    def stored(entries):
        by_path = {entry["path"]: {**entry, "mtime": 1.0, "size": 10} for entry in entries}
        _artists, albums, featured, tracks, files = _inventory_rows_from_albums(
            by_path, build_albums_from_file_cache(by_path))
        return ([row["title"] for row in albums], {row["title"]: row["album_key"] is not None for row in tracks},
                len(featured), len(files))

    filled = _file("songs", "Harbour Glass", album="Salt Roads", number=3, filled=True)
    assert stored([filled]) == ([], {"Harbour Glass": False}, 0, 1)
    assert stored([_file("Salt Roads", "First Light", album="Salt Roads", number=1),
                   _file("Salt Roads", "Low Water", album="Salt Roads", number=2), filled])[:2] == (
        ["Salt Roads"], {"First Light": True, "Low Water": True, "Harbour Glass": False})
    assert stored([{**filled, "album": "My Harbour Songs"}])[:2] == (["My Harbour Songs"], {"Harbour Glass": True})
