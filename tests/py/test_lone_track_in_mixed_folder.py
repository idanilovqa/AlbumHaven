"""A single track in a folder of unrelated tracks is a loose track, not an album.

A file is labelled "Single track in a folder of unrelated tracks" when its album has that one file in the given
entries, its physical folder holds files of at least three album titles, no other file there has its album title,
and the folder is no strict multi-album folder. Album titles are compared with their edition and without the album
artist, so a guest artist's song in an album's folder is never such a track. Decided from tags and folders alone.
"""
from __future__ import annotations

from music_app.services.album_local_membership import LONE_TRACK_LABEL, rejected_local_album_paths


def _file(folder, name, *, album, artist="Artist One", number=7, **changes):
    return {"path": f"D:/Music/{folder}/{name}.mp3", "title": name, "album": album, "album_artist": artist,
            "artist": artist, "track_number": number, "disc_number": 1, "year": 2001, "duration_seconds": 200,
            **changes}


def _labelled(entries):
    return {path for path, label in rejected_local_album_paths(entries).items() if label == LONE_TRACK_LABEL}


def test_each_lone_album_of_a_folder_of_three_album_titles_is_a_loose_track():
    entries = [_file("Random", "Kept One", album="Kept Album", number=3),
               _file("Random", "Kept Two", album="Kept Album", number=4),
               _file("Random", "Stray Song", album="Stray Album", artist="Artist Two", number=12),
               _file("Random", "Other Song", album="Other Album", artist="Artist Three", number=5)]
    assert _labelled(entries) == {"D:/Music/Random/Stray Song.mp3", "D:/Music/Random/Other Song.mp3"}


def test_two_album_titles_in_a_folder_make_no_loose_track():
    entries = [_file("Pair", "Kept One", album="Kept Album", number=3),
               _file("Pair", "Kept Two", album="Kept Album", number=4),
               _file("Pair", "Stray Song", album="Stray Album", number=12)]
    assert _labelled(entries) == set()


def test_a_lone_file_of_an_album_with_files_in_another_folder_stays_on_that_album():
    entries = [_file("Random", "Stray Song", album="Stray Album", number=12),
               _file("Random", "Other Song", album="Other Album", number=5),
               _file("Random", "Third Song", album="Third Album", number=9),
               _file("Stray Album", "Album Song", album="Stray Album", number=1)]
    assert "D:/Music/Random/Stray Song.mp3" not in _labelled(entries)
    assert _labelled(entries) == {"D:/Music/Random/Other Song.mp3", "D:/Music/Random/Third Song.mp3"}


def test_a_guest_artists_song_in_an_albums_folder_is_no_loose_track():
    entries = [*(_file("Score/disc 2", f"Cue {number}", album="Plain Score", artist="Composer One", number=number)
                 for number in (1, 2, 4)),
               _file("Score/disc 2", "Guest Song", album="Plain Score", artist="Guest Singer", number=3),
               _file("Score/disc 2", "Odd Song", album="Odd Album", number=6),
               _file("Score/disc 2", "Third Song", album="Third Album", number=9)]
    labelled = _labelled(entries)
    assert "D:/Music/Score/disc 2/Guest Song.mp3" not in labelled
    assert labelled == {"D:/Music/Score/disc 2/Odd Song.mp3", "D:/Music/Score/disc 2/Third Song.mp3"}


def test_a_folder_of_complete_singles_keeps_its_albums():
    entries = [_file("Singles", name, album=f"{name} Single", number=1, total_tracks=1)
               for name in ("First", "Second", "Third")]
    assert _labelled(entries) == set()


def test_an_edition_is_its_own_album_title():
    entries = [_file("Random", "Plain Song", album="Same Album", number=2),
               _file("Random", "Deluxe Song", album="Same Album", edition="Deluxe", number=14),
               _file("Random", "Third Song", album="Third Album", number=9)]
    assert _labelled(entries) == {"D:/Music/Random/Plain Song.mp3", "D:/Music/Random/Deluxe Song.mp3",
                                  "D:/Music/Random/Third Song.mp3"}
