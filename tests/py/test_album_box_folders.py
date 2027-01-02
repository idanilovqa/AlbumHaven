"""A box folder's CD folders, each pair tagged as its own concert, are one box album.

In one album folder (CD folders fold to it), the buckets whose album titles share the part before ": ", whose
files all sit in disc folders on different discs, and whose credits share their leading name, are one album: the
shared title and the shared name, each disc subtitled with its own title's rest. The stored tags never change.
"""
from __future__ import annotations

from music_app.services.library import build_albums_from_file_cache

BOX = r"D:\Music\Pianist\2008. Quite Great! [CD LR 910~6]"
CONCERTS = {1: ("Pianist With Band A", "Quite Great!: Hall One, October 21, 1988"),
            3: ("Pianist With Guest B, Guest C", "Quite Great!: Hall One, October 22, 1988"),
            5: ("Pianist With Guest B", "Quite Great!: Club Two, October 23, 1988")}


def _cache(concerts=CONCERTS, folder=lambda disc: f"CD{disc}"):
    cache = {}
    for first, (artist, title) in concerts.items():
        for disc in (first, first + 1):
            path = rf"{BOX}\{folder(disc)}\01. Set {disc}.flac"
            cache[path] = {"path": path, "title": f"Set {disc}", "track_number": 1, "disc_number": disc,
                           "artist": artist, "album_artist": artist, "album": title, "edition": "", "year": 2008,
                           "duration_seconds": 3000}
    return cache


def test_the_cd_folders_of_a_box_are_one_album_under_the_shared_title_and_name():
    cache = _cache()
    [album] = build_albums_from_file_cache(cache)
    assert (album.name, album.album_artist) == ("Quite Great!", "Pianist")
    assert [(track.disc_number, track.disc_subtitle) for track in sorted(album.tracks, key=lambda t: t.disc_number)] == [
        (1, "Hall One, October 21, 1988"), (2, "Hall One, October 21, 1988"),
        (3, "Hall One, October 22, 1988"), (4, "Hall One, October 22, 1988"),
        (5, "Club Two, October 23, 1988"), (6, "Club Two, October 23, 1988")]
    assert {entry["album"] for entry in cache.values()} == {title for _artist, title in CONCERTS.values()}


def test_albums_outside_disc_folders_stay_apart():
    assert len(build_albums_from_file_cache(_cache(folder=lambda disc: f"Set {disc}"))) == 3


def test_credits_without_a_shared_name_stay_apart():
    concerts = {1: ("Pianist With Band A", "Quite Great!: Hall One"), 3: ("Drummer With Band A", "Quite Great!: Hall Two")}
    assert len(build_albums_from_file_cache(_cache(concerts))) == 2
