"""An edition beside more copies of its songs, and an edition one of whose titles the files spell otherwise
(matcher 11).

Copies at a place: when an edition's tracks all pair in order against one file per disc and track place,
lengths within 3 s, the album is that edition however many more files share those places; the second files
at a place are local extras. Renamed track: in an edition with extra files or a part of one, a track whose
title still differs, its length fitting at its place in the order, does not block an edition whose other
tracks are the same songs; the edition's title is then an ordinary title correction.
Hand-built groups; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_signals
from tests.py.test_musicbrainz_every_edition import SECONDS, TITLES, _local, _tracks
from tests.py.test_musicbrainz_partial_and_extra_editions import _decided


def _signals(local, titles=TITLES, seconds=SECONDS):
    return album_signals(local, {"first_release_date": "1972", "tracks": [
        {"title": track["title"], "length": track["length"]} for track in _tracks(titles, seconds)]})


def _at_places(files):
    """Files given as (place, title, seconds), in place order."""
    return {"title": "Vela", "tracks": [{"title": title, "duration_seconds": seconds, "disc_number": 1,
                                         "track_number": place} for place, title, seconds in files]}


# Rule 1: one file per place -------------------------------------------------------------------------

def _three_versions_a_place():
    files = []
    for place, (title, seconds) in enumerate(zip(TITLES, SECONDS), start=1):
        files += [(place, title, seconds), (place, f"{title} (Demo)", seconds + 40), (place, f"{title} (Live)", seconds + 70)]
    return _at_places(files)


def test_an_edition_paired_once_per_place_decides_however_many_more_files_share_its_places():
    signals = _signals(_three_versions_a_place())
    assert {"superset", "bonus_extras"} <= signals
    decided = _decided(signals)
    assert decided["state"] == "release"


def test_the_fitting_file_at_a_place_pairs_wherever_it_sits_among_the_places_files():
    files = []
    for place, (title, seconds) in enumerate(zip(TITLES, SECONDS), start=1):
        # The remaster sorts first at its place and is 9 s off; the album version fits.
        files += [(place, f"{title} (Remastered)", seconds + 9), (place, title, seconds),
                  (place, f"{title} (Instrumental)", seconds - 30)]
    assert "bonus_extras" in _signals(_at_places(files))


def test_a_place_with_no_file_of_its_edition_track_or_two_tracks_at_one_place_decide_nothing():
    off = _three_versions_a_place()
    for track in off["tracks"]:
        if track["track_number"] == 4:
            track["duration_seconds"] += 20  # no file at place 4 within 3 s of "Lantern Field"
    assert not {"superset", "bonus_extras"} & _signals(off)
    # Places 3 and 4 merged into one place: two edition tracks never pair at one place.
    merged = _three_versions_a_place()
    for track in merged["tracks"]:
        if track["track_number"] >= 4:
            track["track_number"] -= 1
    assert "bonus_extras" not in _signals(merged)


def test_an_album_whose_places_hold_one_file_each_keeps_the_earlier_share_of_extras():
    # Six edition songs and eight unrelated songs after them, one file a place: the edition holds
    # less than half of the album, as before, so it is no edition of it.
    local = _local(TITLES + [f"Night Ferry {number}" for number in range(8)], SECONDS + [150 + number for number in range(8)])
    assert "superset" not in _signals(local)


# Rule 2: bracketed version words, and one renamed track ----------------------------------------------

def test_bracketed_version_words_on_either_side_leave_the_song_the_same():
    titles = [f"{title} (Remastered 2011)" for title in TITLES]
    local = _local([f"{title} (Live)" for title in TITLES] + ["Night Ferry"], SECONDS + [201])
    assert {"superset", "bonus_extras"} <= _signals(local, titles)


def test_one_track_titled_otherwise_with_its_length_in_place_keeps_the_edition_with_extras():
    local = _local(TITLES[:4] + ["Untitled"] + TITLES[5:] + ["Night Ferry"], SECONDS + [201])
    signals = _signals(local)
    assert {"superset", "bonus_extras", "renamed_track"} <= signals
    assert _decided(signals)["state"] == "release"


def test_one_renamed_track_keeps_an_incomplete_copy_but_never_makes_a_partial_one():
    titles = [*TITLES, "Night Ferry", "Last Lantern", "Cedar Coda", "Amber Reprise"]
    seconds = [*SECONDS, 201, 233, 178, 144]
    most = _local(titles[:3] + ["Something Else Entirely"] + titles[4:8], seconds[:8])
    assert {"incomplete", "renamed_track"} <= _signals(most, titles, seconds)
    # A few files of a longer edition never pair a renamed track: the other file is a local extra beside a
    # part of the edition (three files at least), and two files alone decide nothing.
    few = _local([titles[0], "Track 05", titles[7], titles[8]], [seconds[0], seconds[4], seconds[7], seconds[8]])
    assert {"incomplete", "partial_copy"} <= _signals(few, titles, seconds) and "renamed_track" not in _signals(
        few, titles, seconds)
    two = _local([titles[0], "Track 05", titles[7]], [seconds[0], seconds[4], seconds[7]])
    assert "incomplete" not in _signals(two, titles, seconds)


def test_a_renamed_track_needs_its_length_in_place_and_is_never_two_tracks():
    late = _local(TITLES[:4] + ["Untitled"] + TITLES[5:] + ["Night Ferry"], SECONDS[:4] + [SECONDS[4] + 5] + SECONDS[5:] + [201])
    assert "superset" not in _signals(late)
    two = _local(TITLES[:2] + ["Untitled", "Unknown"] + TITLES[4:] + ["Night Ferry"], SECONDS + [201])
    assert "superset" not in _signals(two)
    # Beside a renamed track, three tracks paired by title at least.
    two = _local(TITLES[:2] + ["Untitled", "Night Ferry", "Last Lantern"], SECONDS[:3] + [201, 233])
    assert "superset" not in _signals(two, TITLES[:3], SECONDS[:3])
    three = _local(TITLES[:2] + ["Untitled", TITLES[3], "Night Ferry"], SECONDS[:4] + [201])
    assert {"superset", "renamed_track"} <= _signals(three, TITLES[:4], SECONDS[:4])
