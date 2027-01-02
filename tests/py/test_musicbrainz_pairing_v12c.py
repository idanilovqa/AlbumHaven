"""Matcher 12, third feedback batch: pairing on a look-alike of a release whose one track joins two titled parts."""
from __future__ import annotations

from music_app.services.musicbrainz_track_order import pair_tracks

TITLES = ["Tianmen", "Calm", "Journey East", "Harbour Theme", "Drifting Dune", "Scent Of Rain", "Harbour Fantasy",
          "Hours", "Flying Lanterns"]
SECONDS = [350, 329, 247, 236, 160, 205, 334, 283, 282]


def _release(last_title):
    titles = [*TITLES, last_title, "Bell Gate", "Dusk"]
    seconds = [*SECONDS, 460, 164, 342]
    return {"media": [{"position": 1, "tracks": [{"position": n, "title": t, "length": (s + 1) * 1000}
                                                 for n, (t, s) in enumerate(zip(titles, seconds), start=1)]}]}


def _local(last_title):
    titles = [*TITLES, last_title, "Bell Gate", "Dusk"]
    seconds = [*SECONDS, 460, 164, 342]
    return [{"title": t, "duration_seconds": s, "disc_number": None, "track_number": n}
            for n, (t, s) in enumerate(zip(titles, seconds), start=1)]


def test_one_file_holding_a_release_track_of_two_joined_parts_is_one_pair_not_a_merge():
    paired = pair_tracks(_local("Harbour Theme: Andante&Long Road"), _release("Harbour Theme: Andante / Long Road"))
    assert [(p["track_number"], p["release_position"]) for p in paired["pairing"]] == [(n, n) for n in range(1, 13)]
    assert paired["quality"] == "order_exact" and not paired["missing"] and not paired["unpaired"]
    assert [p["track_number"] for p in paired["pairing"] if p["joined"]] == []


def test_a_file_holding_only_one_part_of_a_joined_release_track_is_still_merged():
    paired = pair_tracks(_local("Andante"), _release("Andante / Long Road"))
    tenth = next(p for p in paired["pairing"] if p["track_number"] == 10)
    assert (tenth["release_position"], tenth["joined"]) == (10, "merged")


def _offset_signals(offsets):
    from music_app.services.musicbrainz_evidence import album_signals
    titles = ["Orbit", "Coastline", "City Lights Dance", "Tide", "Halo", "Glass On The Lake", "Union"]
    seconds = [312, 232, 258, 197, 242, 162, 221]
    remote = [{"position": n, "title": t, "length": s * 1000} for n, (t, s) in enumerate(zip(titles, seconds), start=1)]
    local = [{"title": t, "duration_seconds": s + o, "track_number": n}
             for n, (t, s, o) in enumerate(zip(titles, seconds, offsets), start=1)]
    return album_signals({"tracks": local}, {"tracks": remote})


def test_every_title_agreeing_with_lengths_longer_by_a_consistent_rip_offset_is_length_agreement():
    signals = _offset_signals([8, 6, 6, 5, 4, 4, 7])
    assert {"track_list", "track_count", "durations"} <= signals and "lengths_differ" not in signals
    assert "durations" in _offset_signals([-8, -6, -6, -5, -4, -4, -7]), "shorter by one offset alike"


def test_lengths_off_both_ways_or_past_fifteen_seconds_are_no_rip_offset():
    assert "durations" not in _offset_signals([6, -5, 6, 5, -4, 4, 7])
    assert "durations" not in _offset_signals([19, 18, 17, 18, 19, 17, 18])
    # Matcher 16: up to 15 s one way agrees.
    assert "length_offset" in _offset_signals([14, 13, 12, 13, 14, 12, 13])


def test_a_bonus_track_from_another_edition_is_proposed_that_editions_title():
    from music_app.services.musicbrainz_correction_kinds import compare_album
    album = {"title": "Cedar", "artist_name": "Harbour Lights", "release_title": "Cedar", "release_credit": "Harbour Lights",
             "media": [{"position": 1, "tracks": [{"position": 1, "title": "Opening", "length": 200000}]}],
             "tracks": [{"disc_number": 1, "track_number": 1, "title": "Opening", "artist": "Harbour Lights"},
                        {"disc_number": 1, "track_number": 2, "title": "Before The Tide (bonus)", "artist": "Harbour Lights"},
                        {"disc_number": 1, "track_number": 3, "title": "Night Ferry", "artist": "Harbour Lights"}],
             "pairing": {"match_quality": "order_exact", "pairs": [
                 {"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1}]},
             "edition_titles": [{"disc_number": 1, "track_number": 2, "proposed": "Before The Tide (outtake)"},
                                {"disc_number": 1, "track_number": 3, "proposed": "Night Ferry"}]}
    rows = [(row["field"], row["track_number"], row["proposed_value"]) for row in compare_album(album)["rows"]]
    assert rows == [("title", 2, "Before The Tide (outtake)")]


def test_lengths_in_one_ratio_are_a_speed_shift_not_a_rip_offset():
    from music_app.services.musicbrainz_evidence import album_signals
    titles = ["Orbit", "Coastline", "City Lights Dance", "Tide", "Halo", "Glass On The Lake", "Union"]
    seconds = [312, 232, 258, 197, 242, 162, 221]
    remote = [{"position": n, "title": t, "length": s * 1000} for n, (t, s) in enumerate(zip(titles, seconds), start=1)]
    local = [{"title": t, "duration_seconds": round(s * 1.02, 1), "track_number": n}
             for n, (t, s) in enumerate(zip(titles, seconds), start=1)]
    assert {"durations", "speed_shifted"} <= album_signals({"tracks": local}, {"tracks": remote})


def test_an_edition_whose_lengths_fit_outranks_an_earlier_one_fitting_only_by_a_rip_offset():
    from music_app.services.musicbrainz_evidence import album_signals
    from music_app.services.musicbrainz_release_identity import preferred_release
    titles = ["Orbit", "Coastline", "City Lights Dance", "Tide", "Halo", "Glass On The Lake", "Union"]
    seconds = [312, 232, 258, 197, 242, 162, 221]

    def edition(mbid, date, offsets):
        return {"id": mbid, "date": date, "title": "Cedar", "media": [{"position": 1, "tracks": [
            {"position": n, "title": t, "length": (s + o) * 1000}
            for n, (t, s, o) in enumerate(zip(titles, seconds, offsets), start=1)]}]}

    album = {"title": "Cedar", "tracks": [{"title": t, "duration_seconds": s, "disc_number": 1, "track_number": n}
                                          for n, (t, s) in enumerate(zip(titles, seconds), start=1)]}
    offset = edition("00000000-0000-4000-8000-0000000000e1", "1988", [4, 3, 3, 3, 4, 4, 4])
    fitting = edition("00000000-0000-4000-8000-0000000000e2", "2023", [0, 0, 1, 1, 1, 1, 0])
    assert {"durations", "length_offset"} <= album_signals(album, {"tracks": offset["media"][0]["tracks"]})
    assert preferred_release(album, offset, [offset, fitting], ("", "")) == fitting
