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


# album_2124: twelve files of a fifteen-track release that many reissues hold alike: among editions pairing
# every file, the earliest, whichever the browse lists first.
def test_album_2124_among_editions_pairing_every_file_alike_the_earliest_wins():
    from music_app.services.musicbrainz_enrichment import _edition_rank

    songs = [("Glass Orchard", 250), ("Paper Kite", 227), ("Night Ferry", 320), ("Open Field", 184),
             ("Slow Clouds", 284), ("Iron Market", 424), ("Deep Well", 196), ("Small Warning", 208),
             ("Third Lantern", 360), ("Salt Shop", 94), ("North Yard", 100), ("South Yard", 268)]
    album = {"title": "Glass Orchard", "tracks": [{"id": n, "title": t, "duration_seconds": s, "track_number": n}
                                                 for n, (t, s) in enumerate(songs, start=1)]}
    extra = [{"title": f"Night Ferry (mix {n})", "length": 400000} for n in range(3)]

    def trial(offsets, edition_id):
        remote = [{"title": t, "length": (s + off) * 1000} for (t, s), off in zip(songs, offsets)] + extra
        return {"signals": {"durations", "incomplete", "track_list", "year"}, "level": "strong", "title": "exact",
                "remote": {"tracks": remote}, "release_id": edition_id}

    first = trial([4, 4, 1, 2, 3, 1, 1, 1, 3, 4, 5, 5], "first")
    reissue = trial([3, 2, 4, 2, 3, 0, 1, 1, 6, 4, 5, 5], "reissue")
    assert _edition_rank(first, album, "2001-04-18") > _edition_rank(reissue, album, "2004")
    assert _edition_rank(first, album, "2001-04-18") > _edition_rank(first, album, None)
