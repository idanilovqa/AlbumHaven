"""An album held as one file (an image or a single rip) whose length is a release's total: that release,
marked so a split can be suggested. Each fixture is named for the library album whose shape it copies,
with invented titles."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_level, album_signals
from music_app.services.musicbrainz_release_identity import _decision

GROUP, RELEASE = "5a1e0000-0000-4000-8000-000000000001", "5a1e0000-0000-4000-8000-0000000000a1"
# album_1308635: one ISO image of a six-track release, 41:12 in all.
RELEASE_TRACKS = [("Azure Gate", 412), ("Salt Lantern", 389), ("Glass Moth", 455), ("Long Drift", 401),
                  ("Night Ferry", 366), ("Ember Coast", 449)]
TOTAL = sum(seconds for _title, seconds in RELEASE_TRACKS)


def _album(seconds, *, image=True, year=2014):
    return {"id": 1308635, "title": "Azure Gate", "year": year,
            "tracks": [{"id": 1, "title": "Azure Gate", "duration_seconds": seconds, "track_number": 1,
                        "image": image}]}


def _remote(tracks=RELEASE_TRACKS):
    return {"first_release_date": "2014", "track_count": len(tracks),
            "tracks": [{"title": title, "length": seconds * 1000} for title, seconds in tracks]}


def _evidence(album, signals):
    return {"title": "exact", "group": {"id": GROUP, "title": "Azure Gate"}, "signals": sorted(signals),
            "level": album_level("exact", signals), "release_id": RELEASE, "disc": None}


def test_album_1308635_an_image_as_long_as_the_release_is_that_release_marked_whole_in_one_file():
    album = _album(TOTAL + 1)
    signals = album_signals(album, _remote())
    assert "whole_release_in_one_file" in signals
    decision = _decision(album, _evidence(album, signals))
    assert (decision["state"], decision["release_mbid"]) == ("release", RELEASE)
    assert "whole_release_in_one_file" in decision["signals"]


def test_album_410541_one_plain_file_as_long_as_the_release_is_that_release_too():
    album = _album(TOTAL - 2, image=False)
    signals = album_signals(album, _remote())
    decision = _decision(album, _evidence(album, signals))
    assert (decision["state"], decision["release_mbid"]) == ("release", RELEASE)


def test_album_1308630_negative_one_file_of_another_length_is_no_release():
    album = _album(TOTAL + 240)
    signals = album_signals(album, _remote())
    assert "whole_release_in_one_file" not in signals
    assert _decision(album, _evidence(album, signals))["state"] != "release"


def test_album_1308633_negative_one_song_as_long_as_a_one_track_release_is_no_whole_release():
    album = _album(412, image=False)
    assert "whole_release_in_one_file" not in album_signals(album, _remote(RELEASE_TRACKS[:1]))
