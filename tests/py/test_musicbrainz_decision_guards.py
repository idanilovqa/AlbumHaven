"""Guards that keep a decision from resting on part of an album. Each fixture is named for the library
album whose shape it copies, with invented titles."""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import closest_edition

# album_2645: two bands' albums of one title merged into one local album: two folders, each numbered
# from 1. The release is one band's album and pairs only its folder.
FIRST = [("Stone Orchard", 381), ("Song of Ash", 403), ("Fable Lane", 405), ("Rust Hour", 254),
         ("Once a Harbour", 345), ("Paper Saints", 267)]
SECOND = [("Two Rivers Meet", 366), ("Lamp in the Window", 200), ("Mirela Gray", 205), ("Far Kettle Road", 224),
          ("Almost Morning", 271), ("Copper Wire", 259)]


def _tracks(rows, folder, start_id):
    return [{"id": start_id + number, "title": title, "duration_seconds": seconds, "disc_number": None,
             "track_number": number, "folder": folder} for number, (title, seconds) in enumerate(rows, start=1)]


def _edition(rows, edition_id="ed-1"):
    return {"id": edition_id, "title": "Twin Harbours", "date": "1998", "media": [{"position": 1, "tracks": [
        {"position": number, "title": title, "length": seconds * 1000}
        for number, (title, seconds) in enumerate(rows, start=1)]}]}


def test_album_2645_an_edition_pairing_one_of_two_merged_albums_is_never_the_closest():
    album = {"title": "Twin Harbours", "tracks": _tracks(FIRST, "1998 - Twin Harbours", 0) + _tracks(SECOND, "1997 - Twin Harbours", 100)}
    assert closest_edition(album, [_edition(FIRST)]) is None


def test_album_2645_negative_one_album_split_over_two_disc_folders_keeps_its_closest_edition():
    # Two folders numbered from 1 that one edition pairs both of: a two-disc album, not two albums.
    album = {"title": "Twin Harbours", "tracks": _tracks(FIRST, "CD1", 0) + _tracks(SECOND, "CD2", 100)}
    assert closest_edition(album, [_edition(FIRST + SECOND)])["id"] == "ed-1"


def test_album_410507_negative_two_numbered_discs_keep_an_edition_of_the_first_disc_as_closest():
    # CD1 and CD2 carry their own disc numbers: one album's discs, the edition holding only the first still closest.
    tracks = _tracks(FIRST, "CD1", 0) + _tracks(SECOND, "CD2", 100)
    for track in tracks:
        track["disc_number"] = 1 if track["folder"] == "CD1" else 2
    assert closest_edition({"title": "Twin Harbours", "tracks": tracks}, [_edition(FIRST)])["id"] == "ed-1"


def test_album_418763_negative_a_second_copy_repeating_the_songs_keeps_the_closest_edition():
    # Two editions of one album in two folders: the songs repeat, so the folders are copies, not two albums.
    album = {"title": "Twin Harbours", "tracks": _tracks(FIRST, "2017 reissue", 0) + _tracks(FIRST[:4], "1994 issue", 100)}
    assert closest_edition(album, [_edition(FIRST)])["id"] == "ed-1"
