"""Matches that are certain although something about them differs (matcher 16), each on both sides of its guard.

The songs, their count and their lengths carry a match: a release credited to another artist, a retitled track or
lengths at another speed is then certain. An edition with bonus files beside its own tracks is certain; an
incomplete copy is where its own track numbers skip the missing tracks. Titles alone never make one certain.
Hand-built tracklists with invented names; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_signals
from music_app.services.musicbrainz_release_identity import certainty_marker
from music_app.services.musicbrainz_track_order import release_signals
from tests.py.test_musicbrainz_every_edition import _local

TITLES = [f"Saltwind {name}" for name in ("Anchor", "Beacon", "Cove", "Drift", "Eddy", "Foam", "Gull", "Haven")]
SECONDS = [201, 233, 178, 244, 262, 190, 305, 221]
WHOLE = {"track_list", "track_count", "durations"}


def _release(titles=TITLES, seconds=SECONDS):
    return {"first_release_date": "1984", "tracks": [
        {"title": title, "length": length * 1000} for title, length in zip(titles, seconds)]}


def _numbered(indexes):
    """The release's tracks at ``indexes``, each file numbered as its track is."""
    local = _local([TITLES[index] for index in indexes], [SECONDS[index] for index in indexes])
    for track, index in zip(local["tracks"], indexes):
        track["track_number"] = index + 1
    return local


# The credit ----------------------------------------------------------------------------------------------

def test_another_artist_s_credit_is_certain_when_songs_count_and_lengths_agree():
    assert certainty_marker("release", WHOLE | {"artist_differs", "year"}) == (None, None)


def test_another_artist_s_credit_stays_to_check_without_agreeing_lengths_or_count():
    assert certainty_marker("release", {"track_list", "track_count", "lengths_unknown", "artist_differs"}) \
        == ("owner_check", ["artist_differs"])
    assert certainty_marker("release", {"track_list", "track_count", "recording_sample", "artist_differs"}) \
        == ("owner_check", ["artist_differs"])
    assert certainty_marker("release", {"track_list", "durations", "incomplete", "artist_differs"}) \
        == ("owner_check", ["artist_differs", "incomplete"])
    assert certainty_marker("release_group", WHOLE | {"artist_differs"}) == ("owner_check", ["artist_differs"])


def test_few_songs_under_another_title_and_credit_stay_to_check():
    signals = WHOLE | {"artist_differs", "recording_sample"}
    assert certainty_marker("release", signals) == (None, None)
    assert certainty_marker("release", signals | {"few_songs"}) == ("owner_check", ["artist_differs"])


def test_another_credit_on_titles_headed_by_their_work_stays_to_check():
    # A concerto's movements credited to the composer against the performers' tag: the songs cannot tell.
    movements = [f"Harbour Concerto: {part}" for part in ("I. Allegro", "II. Largo", "III. Presto")] \
        + [f"Tide Sonata: {part}" for part in ("I. Andante", "II. Vivace")]
    seconds = [311, 204, 268, 340, 195]
    signals = album_signals(_local(movements, seconds), _release(movements, seconds)) | {"artist_differs"}
    assert WHOLE | {"headed_works"} <= signals
    assert certainty_marker("release", signals) == ("owner_check", ["artist_differs"])
    plain = ["Anchor Light", "Beacon Hill", "Cove Road", "Drift Line"]
    assert "headed_works" not in album_signals(_local(plain, SECONDS[:4]), _release(plain, SECONDS[:4]))


# A retitled track ----------------------------------------------------------------------------------------

def test_a_retitled_track_is_certain_when_every_length_agrees_and_cautious_in_a_shorter_copy():
    assert certainty_marker("release", WHOLE | {"renamed_track"}) == (None, None)
    assert certainty_marker("release", {"track_list", "durations", "incomplete", "renamed_track"}) \
        == ("cautious", ["incomplete", "renamed_track"])


# Bonus files ---------------------------------------------------------------------------------------------

def test_an_edition_with_bonus_files_is_certain_and_cautious_beside_a_retitled_track():
    local = _local(TITLES + ["Saltwind Anchor (Demo)", "Saltwind Cove (Live)"], SECONDS + [188, 240])
    signals = album_signals(local, _release())
    assert {"superset", "bonus_extras"} <= signals
    assert certainty_marker("release", signals) == (None, None)
    assert certainty_marker("release", signals | {"renamed_track"}) == ("cautious", ["bonus_extras", "renamed_track"])


# An incomplete copy --------------------------------------------------------------------------------------

def test_a_copy_whose_track_numbers_skip_the_missing_tracks_is_certain():
    signals = album_signals(_numbered([0, 1, 3, 4, 6, 7]), _release())
    assert {"incomplete", "numbered_gaps"} <= signals
    assert certainty_marker("release", signals) == (None, None)


def test_a_shorter_copy_numbered_without_a_gap_stays_cautious():
    first_six = album_signals(_numbered([0, 1, 2, 3, 4, 5]), _release())
    assert "incomplete" in first_six and "numbered_gaps" not in first_six
    assert certainty_marker("release", first_six) == ("cautious", ["incomplete"])
    # The same songs as the skipping copy, numbered 1 to 6: the numbers say nothing.
    renumbered = _numbered([0, 1, 3, 4, 6, 7])
    for number, track in enumerate(renumbered["tracks"], 1):
        track["track_number"] = number
    signals = album_signals(renumbered, _release())
    assert "incomplete" in signals and "numbered_gaps" not in signals


def test_a_skipping_copy_with_another_song_at_a_number_stays_cautious():
    local = _numbered([0, 1, 3, 4, 6, 7])
    local["tracks"][2]["track_number"] = 3  # "Drift" numbered as "Cove"
    assert "numbered_gaps" not in album_signals(local, _release())


# Lengths in one proportion, or all off one way -------------------------------------------------------------

def test_lengths_three_percent_off_in_one_proportion_are_the_release_s():
    local = _local(TITLES, [round(length * 1.03, 1) for length in SECONDS])
    signals = release_signals(local, _release())
    assert WHOLE | {"speed_shifted"} <= signals and "tracks_differ" not in signals
    assert certainty_marker("release", signals) == (None, None)


def test_a_proportion_most_songs_keep_is_one_and_one_only_half_keep_is_none():
    most = [length * 1.07 for length in SECONDS]
    most[3] += 9
    assert "speed_shifted" in album_signals(_local(TITLES, most), _release())
    half = [length * (1.07 if index % 2 else 0.96) for index, length in enumerate(SECONDS)]
    signals = album_signals(_local(TITLES, half), _release())
    assert "speed_shifted" not in signals and "durations" not in signals


def test_lengths_most_songs_keep_one_offset_of_are_no_proportion():
    # Twenty seconds shorter, song for song, is another master, however near one ratio the songs come.
    shorter = album_signals(_local(TITLES, [length - 20 for length in SECONDS]), _release())
    assert "speed_shifted" not in shorter and "durations" not in shorter and "lengths_differ" in shorter
    ragged = [length - 4 for length in SECONDS[:-1]] + [SECONDS[-1]]
    assert "durations" not in album_signals(_local(TITLES, ragged), _release())


def test_a_proportion_past_a_tenth_or_under_other_titles_is_none():
    far = album_signals(_local(TITLES, [length * 1.14 for length in SECONDS]), _release())
    assert "speed_shifted" not in far and "durations" not in far
    other = [f"Tidewater {index}" for index in range(len(TITLES))]
    assert "speed_shifted" not in album_signals(_local(other, [length * 1.03 for length in SECONDS]), _release())


def test_every_length_off_one_way_by_up_to_fifteen_seconds_agrees_and_further_does_not():
    longer = [length + extra for length, extra in zip(SECONDS, (11, 10, 9, 13, 7, 4, 12, 8))]
    signals = release_signals(_local(TITLES, longer), _release())
    assert WHOLE | {"length_offset"} <= signals and "tracks_differ" not in signals
    assert certainty_marker("release", signals) == (None, None)
    further = album_signals(_local(TITLES, [length + 19 for length in SECONDS]), _release())
    assert "durations" not in further and "lengths_differ" in further


def test_lengths_off_both_ways_are_no_agreement():
    mixed = [length + extra for length, extra in zip(SECONDS, (11, -10, 9, -13, 7, -4, 12, -8))]
    assert "durations" not in album_signals(_local(TITLES, mixed), _release())


# What stays short of certain -----------------------------------------------------------------------------

def test_the_closest_edition_proven_lengths_one_unknown_song_and_a_part_copy_stay_cautious():
    for evidence in ("closest_edition", "lengths_proven", "one_song_length_unknown"):
        assert certainty_marker("release", WHOLE | {evidence}) == ("cautious", [evidence])
    assert certainty_marker("release", {"track_list", "durations", "incomplete", "partial_copy", "numbered_gaps"}) \
        == ("cautious", ["partial_copy"])
