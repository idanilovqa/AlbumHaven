"""An album of a few long files, each holding several of the release's songs: which file holds which tracks."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_album_discogs_lookup import lookup_album
from music_app.services.musicbrainz_evidence import RELEASE_IN_SEVERAL_FILES, release_runs
from music_app.services.musicbrainz_track_order import file_runs, pair_tracks, release_signals
from tests.py.test_discogs_album_search import _album, _discogs, _release
from tests.py.test_musicbrainz_track_order import CHOSEN, _decide

SECONDS = [300, 310, 420, 402, 310, 446, 262, 374]
SONGS = [(f"Song {name}", seconds) for name, seconds in zip("ABCDEFGH", SECONDS)]
FIRST, SECOND = sum(SECONDS[:5]), sum(SECONDS[5:])


def _files(*seconds, discs=False):
    return [{"id": 900000 + number, "title": f"Side {number}", "duration_seconds": length,
             "disc_number": number if discs else 1, "track_number": 1 if discs else number}
            for number, length in enumerate(seconds, 1)]


def _mb(*discs):
    return {"id": CHOSEN, "title": "Harbour", "status": "Official", "artist_credit": [], "media": [
        {"position": number, "title": None, "track_count": len(songs), "tracks": [
            {"position": place, "title": title, "length": seconds * 1000, "artist_credit": []}
            for place, (title, seconds) in enumerate(songs, 1)]} for number, songs in enumerate(discs, 1)]}


def _tracks(songs=SONGS):
    return [{"title": title, "length": seconds * 1000 if seconds else None} for title, seconds in songs]


def test_each_file_holds_the_tracks_its_length_is_the_sum_of():
    assert release_runs(_files(FIRST + 4, SECOND - 3), _tracks()) == [range(0, 5), range(5, 8)]


@pytest.mark.parametrize("files, songs", [
    (_files(FIRST + 60, SECOND - 60), SONGS),  # no song ends there
    (_files(FIRST, SECOND + 40), SONGS),  # more than the release
    (_files(FIRST), SONGS[:5]),  # one file: the whole release in one file
    (_files(sum(SECONDS[:7]), SECONDS[7]), SONGS),  # one file is a single song
    (_files(FIRST, SECOND), [*SONGS[:7], ("Song H", 0)]),  # a length unknown
])
def test_anything_else_is_no_such_album(files, songs):
    assert release_runs(files, _tracks(songs)) == []


def test_of_several_ways_the_closest_is_taken():
    songs = [("A", 200), ("B", 200), ("C", 2), ("D", 200), ("E", 200)]
    assert release_runs(_files(402, 400), _tracks(songs)) == [range(0, 3), range(3, 5)]


def test_the_exact_title_and_the_sums_decide_the_release_and_name_each_files_tracks():
    result, _calls, _releases = _decide(_files(FIRST, SECOND), _mb(SONGS), [_mb(SONGS)], {}, title="Harbour")
    assert RELEASE_IN_SEVERAL_FILES in result["signals"]
    assert result["edition"]["file_runs"] == [
        {"local_track_id": 900001, "release_disc": 1, "release_position": 1, "count": 5},
        {"local_track_id": 900002, "release_disc": 1, "release_position": 6, "count": 3}]
    assert result["edition"]["unpaired_release_positions"] == [] and not result["edition"]["no_matching_edition"]


def test_a_file_per_disc_holds_that_disc_and_one_running_over_to_the_next_names_nothing():
    def runs(files, *discs):
        paired = pair_tracks(files, _mb(*discs))
        return [(run["release_disc"], run["release_position"], run["count"]) for run in file_runs(
            paired["pairing"], paired["missing"], paired["unpaired"], {n: len(disc) for n, disc in enumerate(discs, 1)})]

    assert runs(_files(FIRST, SECOND, discs=True), SONGS[:5], SONGS[5:]) == [(1, 1, 5), (2, 1, 3)]
    assert runs(_files(FIRST, SECOND), SONGS[:3], SONGS[3:]) == []
    # Without a file for a disc the release is not whole.
    assert runs(_files(sum(SECONDS[:3]), sum(SECONDS[3:5])), SONGS[:5], SONGS[5:]) == []


def test_an_album_of_single_songs_has_no_runs():
    files = [{**track, "title": title} for track, (title, _seconds) in zip(_files(*SECONDS), SONGS)]
    result, _calls, _releases = _decide(files, _mb(SONGS), [_mb(SONGS)], {}, title="Harbour")
    assert result["edition"]["file_runs"] == [] and RELEASE_IN_SEVERAL_FILES not in result["signals"]


def test_the_signals_leave_the_songs_uncompared():
    signals = release_signals({"title": "Harbour", "tracks": _files(FIRST, SECOND)}, {"tracks": _tracks()})
    assert {"durations", RELEASE_IN_SEVERAL_FILES} <= signals and not {"tracks_differ", "track_list"} & signals
    assert [row["joined"] for row in pair_tracks(_files(FIRST, SECOND), _mb(SONGS))["pairing"]] == ["split", "split"]


def _long(title="Harbour"):
    return _album([("Side 1", FIRST), ("Side 2", SECOND)], title=title)


def test_a_discogs_release_of_that_title_counts_and_keeps_the_runs():
    found = lookup_album(_long(), discogs=_discogs({700: _release("Harbour", SONGS)}, by_title=[700]))["album"]
    assert found["discogs_release_id"] == 700 and RELEASE_IN_SEVERAL_FILES in found["signals"]
    assert [(run["local_track_id"], run["release_position"], run["count"]) for run in found["file_runs"]] == [
        (900101, 1, 5), (900102, 6, 3)]
    # The exact title is needed: nothing else names the songs.
    assert lookup_album(_long("Harbor"), discogs=_discogs({700: _release("Harbour", SONGS)}, by_title=[700])
                        )["classification"] == "not_found"


def test_files_named_by_a_discogs_releases_headings_have_runs_too():
    headed = ["The Tide Suite", *SONGS[:5], "The Stair Suite", *SONGS[5:]]
    album = _album([("The Tide Suite", FIRST), ("The Stair Suite", SECOND)], title="Harbour Lightss")
    found = lookup_album(album, discogs=_discogs({700: _release("Harbour Lights", headed)}, by_title=[700]))["album"]
    assert [(run["release_position"], run["count"]) for run in found["file_runs"]] == [(1, 5), (6, 3)]
    assert RELEASE_IN_SEVERAL_FILES in found["signals"]
