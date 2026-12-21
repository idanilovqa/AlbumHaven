"""One album whose files spell its title two ways in one folder is one album.

In one album folder, the files of two album titles that differ by one letter (one added, dropped, changed or
two swapped), with the same album artist, edition and year and no disc and track number in common, are one album
under the title most of its files carry. Titles of under six letters, or with any position in common, stay two
albums. Decided from the tags in one folder alone.
"""
from __future__ import annotations

from music_app.services.library import build_albums_from_file_cache

FOLDER = r"D:\Music\Downloads\Singer One - 1993 - Gospel Of Poets"


def _cache(*groups, folder=FOLDER, artist="Singer One", year=1993):
    cache = {}
    for album, numbers, *rest in groups:
        for number in numbers:
            path = rf"{folder}\{number:02d}. {album} Song {number}.mp3"
            cache[path] = {"path": path, "title": f"Song {number}", "track_number": number, "disc_number": None,
                           "artist": artist, "album_artist": rest[0] if rest else artist, "album": album,
                           "edition": "", "year": year, "duration_seconds": 200}
    return cache


def _albums(cache):
    return {album.name: sorted(track.track_number for track in album.tracks)
            for album in build_albums_from_file_cache(cache)}


def test_a_one_letter_title_typo_in_one_folder_is_the_same_album():
    assert _albums(_cache(("Gospel Of Poets", range(3, 13)), ("Gospel Of Peots", (1, 2)))) == {
        "Gospel Of Poets": list(range(1, 13))}


def test_a_dropped_letter_is_the_same_album_and_the_majority_title_wins():
    assert _albums(_cache(("Gospel Of Poet", (1, 2, 3)), ("Gospel Of Poets", range(4, 9)))) == {
        "Gospel Of Poets": list(range(1, 9))}


def test_titles_sharing_a_track_number_stay_two_albums():
    assert _albums(_cache(("Gospel Of Poets", range(1, 11)), ("Gospel Of Peots", (2, 11)))) == {
        "Gospel Of Poets": list(range(1, 11)), "Gospel Of Peots": [2, 11]}


def test_titles_further_apart_stay_two_albums():
    assert _albums(_cache(("Gospel Of Poets", range(3, 13)), ("Gospel Of Pilots", (1, 2)))) == {
        "Gospel Of Poets": list(range(3, 13)), "Gospel Of Pilots": [1, 2]}


def test_short_titles_stay_two_albums():
    assert _albums(_cache(("Tides", range(3, 9)), ("Tide", (1, 2)))) == {
        "Tides": list(range(3, 9)), "Tide": [1, 2]}


def test_another_album_artist_stays_its_own_album():
    assert _albums(_cache(("Gospel Of Poets", range(3, 13)), ("Gospel Of Peots", (1, 2), "Singer Two"))) == {
        "Gospel Of Poets": list(range(3, 13)), "Gospel Of Peots": [1, 2]}


def test_other_folders_never_join():
    cache = {**_cache(("Gospel Of Poets", range(3, 13))),
             **_cache(("Gospel Of Peots", (1, 2)), folder=r"D:\Music\Elsewhere\Gospel")}
    assert _albums(cache) == {"Gospel Of Poets": list(range(3, 13)), "Gospel Of Peots": [1, 2]}
