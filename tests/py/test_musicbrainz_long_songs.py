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


def test_among_editions_whose_lengths_agree_the_closest_fit_outranks_one_agreeing_only_by_one_percent():
    # Two editions of one year list the album's titles; the earlier is 3.4 s short on every long track (agreeing
    # only within 1 %), the later within 2 s. The closer one is the album's; the earlier wins only a true tie.
    from music_app.services.musicbrainz_release_identity import preferred_release

    titles = ["Lantern Rise", "Brightwater", "Ochre Fields", "Night Orchard", "Salt Road"]
    seconds = [512.0, 468.0, 530.0, 497.0, 455.0]
    album = {"id": 900331, "title": "Ochre Fields", "year": 2004,
             "tracks": [{"id": 9003310 + index, "title": title, "duration_seconds": length, "disc_number": 1,
                         "track_number": index} for index, (title, length) in enumerate(zip(titles, seconds), 1)]}

    def edition(mbid, date, offset):
        return {"id": mbid, "date": date, "title": "Ochre Fields",
                "media": [{"position": 1, "tracks": [{"position": index, "title": title, "length": (length + offset) * 1000}
                                                     for index, (title, length) in enumerate(zip(titles, seconds), 1)]}]}

    earlier, closer = edition("e-early", "2004-01-15", -3.4), edition("e-close", "2004-07-01", 1.5)
    assert preferred_release(album, earlier, [earlier, closer], ("", ""), original_year=2004) == closer
    assert preferred_release(album, closer, [earlier, closer], ("", ""), original_year=2004) is None
    # Both within 3 s: a median more than a second closer first; else they fit alike, the earlier one.
    near = edition("e-near", "2004-01-15", -2.8)
    assert preferred_release(album, near, [near, closer], ("", ""), original_year=2004) == closer
    alike = edition("e-alike", "2004-01-15", -2.0)
    assert preferred_release(album, closer, [alike, closer], ("", ""), original_year=2004) == alike
