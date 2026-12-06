"""SMALL-11 / COV-005 (owner decisions D1 and D3, 2026-12-05): editions in one folder are separate releases.

D1 "Editions only": same-title tracks of one folder split by year only when disc/track numbers repeat across the
years; tracks that merely disagree on the year stay one album with an unresolved year ("Inconsistent year").
D3 "Carry to each edition": a proven manual cover choice reaches every resulting edition, still explicit.
"""
from __future__ import annotations

from music_app.services.library import build_albums_from_file_cache, one_folder_edition_years


def _entry(path, album, year, number, disc=1, **extra):
    return {"path": path, "mtime": 1.0, "size": 1, "album": album, "album_artist": "Artist", "artist": "Artist",
            "title": path.rsplit("/", 1)[-1], "track_number": number, "disc_number": disc, "year": year,
            "duration_seconds": 10, **extra}


def _albums(entries):
    return {album.key: album for album in build_albums_from_file_cache({entry["path"]: entry for entry in entries})}


def test_two_editions_in_one_folder_become_two_year_keyed_releases():
    albums = _albums([
        _entry("M/Artist/Shared/2003-01.mp3", "Shared", 2003, 1),
        _entry("M/Artist/Shared/2003-02.mp3", "Shared", 2003, 2),
        _entry("M/Artist/Shared/2013-01.mp3", "Shared", 2013, 1),
        _entry("M/Artist/Shared/2013-02.mp3", "Shared", 2013, 2),
    ])
    assert sorted(albums) == ["artist::shared::year::2003", "artist::shared::year::2013"]
    assert sorted(len(album.tracks) for album in albums.values()) == [2, 2]


def test_a_mistagged_single_album_stays_one_album_with_an_unresolved_year():
    albums = _albums([
        _entry("M/Artist/Mis/01.mp3", "Mis", 2001, 1),
        _entry("M/Artist/Mis/02.mp3", "Mis", 2002, 2),
        _entry("M/Artist/Mis/03.mp3", "Mis", 2001, 3),
    ])
    assert list(albums) == ["artist::mis::year::unresolved"]
    assert len(albums["artist::mis::year::unresolved"].tracks) == 3


def test_a_track_without_a_year_or_number_keeps_the_folder_as_one_album():
    assert one_folder_edition_years([
        {"year": 2003, "track_number": 1}, {"year": 2013, "track_number": 1}, {"year": None, "track_number": 2},
    ]) is None
    assert one_folder_edition_years([
        {"year": 2003, "track_number": 1}, {"year": 2013, "track_number": 1}, {"year": 2013, "track_number": None},
    ]) is None


def test_disc_numbers_tell_positions_apart():
    # Disc 1 track 1 of 2003 and disc 2 track 1 of 2013 are different positions: one mistagged two-disc album.
    assert one_folder_edition_years([
        {"year": 2003, "track_number": 1, "disc_number": 1}, {"year": 2013, "track_number": 1, "disc_number": 2},
    ]) is None
    assert one_folder_edition_years([
        {"year": 2003, "track_number": 1, "disc_number": 1}, {"year": 2013, "track_number": 1, "disc_number": 1},
    ]) == {2003: [{"year": 2003, "track_number": 1, "disc_number": 1}],
           2013: [{"year": 2013, "track_number": 1, "disc_number": 1}]}


def test_a_proven_manual_cover_reaches_every_edition_still_explicit():
    cover = {"cover_path": "M/Artist/Shared/cover.jpg", "cover_selection_origin": "user"}
    albums = _albums([
        _entry("M/Artist/Shared/2003-01.mp3", "Shared", 2003, 1, **cover),
        _entry("M/Artist/Shared/2013-01.mp3", "Shared", 2013, 1, **cover),
    ])
    assert {album.cover_selection_origin for album in albums.values()} == {"user"}
    assert {str(album.cover_path).replace("\\", "/") for album in albums.values()} == {"M/Artist/Shared/cover.jpg"}
