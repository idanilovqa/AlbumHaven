"""One file of a longer album, in its own place with its own length, under the album's exact title and year,
is that album with tracks missing (matcher 12), unless the file is the title song (then it may be the
single). Names invented."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_level, album_signals
from music_app.services.musicbrainz_release_identity import _decision

GROUP, RELEASE = "0e1f0000-0000-4000-8000-000000000001", "0e1f0000-0000-4000-8000-0000000000a1"
REMOTE = [("Morning Pier", 272), ("Iron Gull", 262), ("Low Bridge", 334), ("Paper Lantern Bay", 256)]


def _decide(title, seconds, place, *, year=2010, album_title="Paper Lantern Bay"):
    album = {"id": 900003, "title": album_title, "year": year,
             "tracks": [{"id": 1, "title": title, "duration_seconds": seconds, "track_number": place,
                         "disc_number": None}]}
    remote = {"first_release_date": "2010-03-02", "track_count": len(REMOTE),
              "tracks": [{"title": name, "length": length * 1000} for name, length in REMOTE]}
    signals = album_signals(album, remote)
    evidence = {"title": "exact", "group": {"id": GROUP, "title": album_title, "secondary_types": []},
                "signals": sorted(signals), "level": album_level("exact", signals), "release_id": RELEASE,
                "disc": None}
    return _decision(album, evidence)


def test_one_file_in_its_place_of_the_albums_release_is_that_release_with_tracks_missing():
    decision = _decide("Morning Pier...", 271.0, 1)
    assert (decision["state"], decision["release_mbid"]) == ("release", RELEASE)
    assert "incomplete" in decision["signals"]


def test_the_title_song_another_place_length_or_year_decides_nothing():
    assert _decide("Paper Lantern Bay", 256.0, 4)["state"] == "unresolved"
    assert _decide("Morning Pier", 271.0, 2)["state"] == "unresolved"
    assert _decide("Morning Pier", 290.0, 1)["state"] == "unresolved"
    assert _decide("Morning Pier", 271.0, 1, year=2017)["state"] == "unresolved"


def test_one_file_of_disc_one_named_with_spaced_dashes_is_its_album_with_tracks_missing():
    album = {"id": 900001, "title": "Glasshouse", "year": 1999,
             "tracks": [{"id": 1, "title": "Copper Rain - 1", "duration_seconds": 72.0, "track_number": 1,
                         "disc_number": 1}]}
    listed = [("Copper Rain-1", 72), ("Tin Orchard", 301), ("Glasshouse", 288), ("Copper Rain-2", 95)]
    remote = {"first_release_date": "1999-05-14", "track_count": len(listed),
              "tracks": [{"title": name, "length": length * 1000} for name, length in listed]}
    signals = album_signals(album, remote)
    evidence = {"title": "exact", "group": {"id": GROUP, "title": "Glasshouse", "secondary_types": []},
                "signals": sorted(signals), "level": album_level("exact", signals), "release_id": RELEASE,
                "disc": None}
    decision = _decision(album, evidence)
    assert (decision["state"], decision["release_mbid"]) == ("release", RELEASE)
    assert "incomplete" in decision["signals"]
