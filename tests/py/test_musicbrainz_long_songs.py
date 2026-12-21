"""A long song's length agrees within 1 % (matcher 12): a 754 s file is the 748 s recording of its single, as a
whole-release file is. A short song still needs 3 s. Names and lengths invented."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_signals
from music_app.services.musicbrainz_release_identity import _decision


def _album(seconds):
    return {"id": 900005, "title": "Copper Sky", "year": 2011,
            "tracks": [{"title": "Copper Sky", "duration_seconds": seconds, "track_number": 1, "disc_number": 1}]}


def _single(seconds):
    return {"track_count": 1, "first_release_date": "2011", "tracks": [{"title": "Copper Sky", "length": seconds * 1000}]}


def test_a_long_song_within_one_percent_of_its_single_is_that_single():
    album = _album(754)
    signals = album_signals(album, _single(748))
    assert {"durations", "track_list", "year"} <= signals
    decided = _decision(album, {"title": "exact", "group": {"id": "g", "secondary_types": []},
                                "signals": sorted(signals), "level": "strong", "release_id": "r", "disc": None})
    assert decided["state"] == "release"


def test_negative_a_short_song_off_by_six_seconds_has_no_length_agreement():
    assert "durations" not in album_signals(_album(216), _single(210))
