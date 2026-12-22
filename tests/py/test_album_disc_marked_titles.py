"""CD folders whose album tags carry their disc marker ("… (CD1)", "… (CD2)") are one album.

In one album folder, the buckets of album titles that differ only by a disc marker, with different discs, are one
album under the title without the marker, each file on the marker's disc. A lone marked title keeps its tag, and
the stored tags never change (Problematic Files still names the marker).
"""
from __future__ import annotations

from music_app.services.library import build_albums_from_file_cache

ARTIST = "Radio Orchestra, Conductor"


def _cache(*discs, disc_tags=None):
    cache = {}
    for disc, count in discs:
        for number in range(1, count + 1):
            path = rf"D:\Music\{ARTIST}\1892 - Ballet\CD{disc}\{number:02d}. Scene {disc}-{number}.flac"
            cache[path] = {"path": path, "title": f"Scene {disc}-{number}", "track_number": number,
                           "disc_number": (disc_tags or {}).get(disc), "artist": ARTIST, "album_artist": ARTIST,
                           "album": f"Composer: The Ballet Op.71 (CD{disc})", "edition": "", "year": 1892,
                           "duration_seconds": 200}
    return cache


def _albums(cache):
    return {album.name: sorted((track.disc_number, track.track_number) for track in album.tracks)
            for album in build_albums_from_file_cache(cache)}


def test_two_cd_folders_whose_titles_end_in_their_cd_marker_are_one_album_on_the_markers_discs():
    cache = _cache((1, 3), (2, 2))
    assert _albums(cache) == {"Composer: The Ballet Op.71": [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2)]}
    assert {entry["album"] for entry in cache.values()} == {"Composer: The Ballet Op.71 (CD1)",
                                                            "Composer: The Ballet Op.71 (CD2)"}, "tags unchanged"
    assert {entry["disc_number"] for entry in cache.values()} == {None}


def test_a_disc_tag_wins_over_the_marker():
    assert _albums(_cache((1, 1), (2, 1), disc_tags={1: 1, 2: 2})) == {
        "Composer: The Ballet Op.71": [(1, 1), (2, 1)]}


def test_a_lone_marked_title_keeps_its_name():
    assert _albums(_cache((2, 2))) == {"Composer: The Ballet Op.71 (CD2)": [(None, 1), (None, 2)]}
