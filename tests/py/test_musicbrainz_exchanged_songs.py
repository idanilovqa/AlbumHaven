"""Two songs whose files hold each other's audio, and files named by the track numbers they hold."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_release_identity import sampled_titles
from music_app.services.musicbrainz_track_order import exchanged_songs, pair_tracks, release_signals
from tests.py.test_musicbrainz_track_order import CHOSEN, EXACT, OTHER, _decide

SONGS = [("Copper Tide", 201), ("Willow Stair", 188), ("Low Fern", 365), ("Paper Heron", 268), ("Glass Orchard", 262)]


def _files(songs=SONGS, **lengths):
    return [{"id": 900000 + number, "title": title, "duration_seconds": lengths.get(title.split()[0], seconds),
             "disc_number": 1, "track_number": number} for number, (title, seconds) in enumerate(songs, 1)]


def _release(songs=SONGS, release_id=CHOSEN):
    return {"id": release_id, "title": "Harbour", "status": "Official", "artist_credit": [], "media": [{
        "position": 1, "title": None, "track_count": len(songs), "tracks": [
            {"position": number, "title": title, "length": seconds * 1000 if seconds else None, "artist_credit": []}
            for number, (title, seconds) in enumerate(songs, 1)]}]}


CROSSED = _files(Low=267, Paper=364)


def test_two_files_that_hold_each_others_song_pair_crosswise_with_a_cause_of_their_own():
    paired = exchanged_songs(CROSSED, _release())
    assert (paired["quality"], paired["cause"], paired["missing"], paired["unpaired"]) == (
        "reordered", "songs_exchanged", [], [])
    assert [(row["local_track_id"], row["release_position"], row["length_delta_s"]) for row in paired["pairing"]] == [
        (900001, 1, 0.0), (900002, 2, 0.0), (900003, 4, -1.0), (900004, 3, -1.0), (900005, 5, 0.0)]


@pytest.mark.parametrize("files, songs", [
    (_files(), SONGS),  # nothing exchanged
    (_files(Low=267, Paper=276), [*SONGS[:2], ("Low Fern", 278), *SONGS[3:]]),  # too close to tell
    (_files(Low=267, Paper=364, Glass=300), SONGS),  # a third file differs
    (_files(Low=260, Paper=364), SONGS),  # one does not fit the other's track
    (_files([*SONGS[:4], ("Moth", 262)], Low=267, Paper=364), SONGS),  # another title differs
    (CROSSED[:4], SONGS),  # a file missing
    (CROSSED, [*SONGS[:4], ("Glass Orchard", 0)]),  # a length unknown
])
def test_anything_less_certain_is_no_exchange(files, songs):
    assert exchanged_songs(files, _release(songs)) is None


def test_every_edition_with_known_lengths_must_say_the_same():
    swapped = [*SONGS[:2], ("Low Fern", 268), ("Paper Heron", 365), SONGS[4]]
    assert exchanged_songs(CROSSED, _release(), [_release(), _release(swapped, EXACT)]) is None
    reordered = [SONGS[4], *swapped[:4]]
    assert exchanged_songs(CROSSED, _release(), [_release(reordered, EXACT)]) is None, "in any order"
    unknown = [(title, 0) for title, _seconds in SONGS]
    assert exchanged_songs(CROSSED, _release(), [_release(), _release(unknown, OTHER), _release(SONGS[:3], EXACT)])


def test_a_decided_album_stores_the_exchange():
    result, _calls, _releases = _decide(CROSSED, _release(), [_release()], {}, title="Harbour")
    edition = result["edition"]
    assert (edition["match_quality"], edition["track_order_cause"], edition["no_matching_edition"]) == (
        "reordered", "songs_exchanged", False)


# Files named by track numbers ------------------------------------------------------------------------

NINE = [("Dawn", 300), ("Reed", 310), ("Stone", 420), ("River", 402), ("Ash", 310), ("Moon", 440), ("Wind", 446),
        ("Linden Walk", 262), ("Everlong Road", 374)]
JOINED = [("Everlong Road", 372), ("Linden Walk", 259), ("World Suite Track 1-5", 1734), ("World Suite Track 6-7", 886)]


def test_files_named_by_track_numbers_hold_those_tracks():
    files = _files(JOINED)
    paired = pair_tracks(files, _release(NINE))
    assert [(row["track_number"], row["release_position"], row["joined"]) for row in paired["pairing"]] == [
        (1, 9, False), (2, 8, False), (3, 1, "split"), (4, 6, "split")]
    assert paired["missing"] == [] and paired["unpaired"] == []
    signals = release_signals({"title": "World of Harbour", "tracks": files},
                              {"tracks": _release(NINE)["media"][0]["tracks"]})
    assert {"track_list", "track_count", "durations"} <= signals and "tracks_differ" not in signals


def test_track_numbers_whose_lengths_do_not_add_up_hold_nothing():
    files = _files([*JOINED[:2], ("World Suite Track 1-5", 1600), JOINED[3]])
    assert pair_tracks(files, _release(NINE))["unpaired"] == [2]
    assert pair_tracks(_files([*JOINED[:3], ("World Suite Track 6-12", 886)]), _release(NINE))["unpaired"] == [3]


def test_a_file_named_by_track_numbers_is_no_song_to_search_for():
    assert sampled_titles({"tracks": _files(JOINED)}) == ["Everlong Road", "Linden Walk"]
