"""What the decided edition says about an album's tracklist in the persisted Problematic Files index (real Postgres).

- No edition has the album's tracklist: the closest one (a best fit) lists its tracks that several local tracks add
  up to, as "MBID: Edition missing on MusicBrainz".
- MusicBrainz's own data: tracks of the decided edition sharing one title and one length to the second (a length
  copied from one to another) are "MBID: Remote info update needed".
- The exact edition has one track where several files pair (its parts, merged): "MBID: Tracks need combining", with
  each file and their summed length as the proof.

Both are read by key from the decision and its release; a changed decision or release marks the album.
"""
from __future__ import annotations

import pytest
from psycopg.types.json import Jsonb

from tests.py.test_problematic_index_edition_gaps_postgres import RELEASE, _decide, _pair, _release
from tests.py.test_problematic_albums import _ready_problematic_index
from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    _album,
    _by_name,
    _clear_marks,
    _marked,
    _page,
    _sql,
    labelled_library,
    watcher_repair_inventory,
)

EDITION_MISSING = "MBID: Edition missing on MusicBrainz"
REMOTE_INFO = "MBID: Remote info update needed"
TRACKS_NEED_COMBINING = "MBID: Tracks need combining"
SUITE_PARTS = (("Harbor Suite I", 300), ("Harbor Suite II", 310), ("Harbor Suite III", 289), ("Coda", 200))


@pytest.fixture
def suite_library(watcher_repair_inventory, monkeypatch):
    """A four-file album whose first three files are the parts of one release track."""
    from music_app.services import library_browse_postgres as browse, problematic_index

    fixture = watcher_repair_inventory
    entries = []
    for number, (title, seconds) in enumerate(SUITE_PARTS, 1):
        entry = fixture.entry(f"Owner/Suite Album/{number:02}.flac", album="Suite Album")
        entry.update(title=title, track_number=number, duration_seconds=seconds)
        entries.append(entry)
    fixture.seed(*entries)
    fixture.database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
    _ready_problematic_index(fixture.database_url)
    problematic_index.wait_for_background_work()
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    fixture.repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url, problematic_index.ENABLED_KEY: "1",
    })
    return fixture


def _medium(position, tracks):
    return {"position": position, "title": None, "format": "CD", "track_count": len(tracks),
            "tracks": [{"position": index, "title": title, "length": length}
                       for index, (title, length) in enumerate(tracks, 1)]}


def _merged(release_position, track, delta):
    return {**_pair(1, release_position, track=track), "length_delta_s": delta, "joined": "merged"}


def test_live_a_best_fit_edition_lists_the_tracks_your_tracks_add_up_to(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, [("First Act", 2_365_000), ("Second Act", 1_593_000)])])
    _clear_marks(fixture)

    _decide(fixture, quiet, no_matching_edition=True, unpaired=[],
            pairing=[_merged(1, 1, -1.5), _merged(1, 2, -1.5), _merged(1, 3, -1.5), _pair(1, 2, track=4)])

    assert _marked(fixture, quiet)
    item = _by_name(_page(fixture))["Quiet Album"]
    assert EDITION_MISSING in item["problem_reasons"], "the best fit's summed tracks name no edition matching"
    assert TRACKS_NEED_COMBINING not in item["problem_reasons"] and "musicbrainz_tracks_to_combine" not in item
    assert item["musicbrainz_edition_mapping"] == {
        "album_key": quiet["album_key"], "release_mbid": RELEASE,
        "musicbrainz_url": f"https://musicbrainz.org/release/{RELEASE}",
        "tracks": [{"disc": 1, "position": 1, "title": "First Act", "length_s": 2365,
                    "local_tracks": [1, 2, 3], "local_s": 2363.5}]}, "a track one file holds is no summed track"
    assert "musicbrainz_edition_gaps" not in item
    assert "musicbrainz_edition_mapping" not in _by_name(_page(fixture, owner=False))["Quiet Album"]

    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_musicbrainz_releases set track_pairing = %(pairing)s"
                  " where album_key = %(album_key)s", {**quiet, "pairing": Jsonb([_pair(1, 1), _pair(1, 2, track=2)])})
    assert _marked(fixture, quiet)
    item = _by_name(_page(fixture))["Quiet Album"]
    assert EDITION_MISSING not in item["problem_reasons"] and "musicbrainz_edition_mapping" not in item


def test_live_an_exact_edition_repeating_a_title_and_its_length_needs_a_remote_update(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, [("Opening", 301_000), ("Interlude", 162_000), ("Second Light", 250_000),
                                   ("interlude", 162_400), ("Third Tide", 240_000), ("Interlude", 201_000)])])
    _decide(fixture, quiet, unpaired=[],
            pairing=[{**_pair(1, 2, track=2), "length_delta_s": -62.0}, _pair(1, 4, track=4)])

    item = _by_name(_page(fixture))["Quiet Album"]
    assert REMOTE_INFO in item["problem_reasons"]
    assert item["musicbrainz_copied_lengths"] == {
        "album_key": quiet["album_key"], "release_mbid": RELEASE,
        "musicbrainz_url": f"https://musicbrainz.org/release/{RELEASE}",
        "tracks": [{"disc": 1, "position": 2, "title": "Interlude", "length_s": 162, "local_s": 100.0},
                   {"disc": 1, "position": 4, "title": "interlude", "length_s": 162, "local_s": 162.4}]}, (
        "the same title at another length is no copy")
    assert [row["name"] for row in _page(fixture, reasons=(REMOTE_INFO,), query="quiet")["items"]] == ["Quiet Album"]
    assert "musicbrainz_copied_lengths" not in _by_name(_page(fixture, owner=False))["Quiet Album"]

    _clear_marks(fixture)
    _release(fixture, [_medium(1, [("Opening", 301_000), ("Interlude", 100_000), ("Second Light", 250_000),
                                   ("interlude", 162_400), ("Third Tide", 240_000), ("Interlude", 201_000)])])
    assert _marked(fixture, quiet), "a corrected release marks its albums"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert REMOTE_INFO not in item["problem_reasons"] and "musicbrainz_copied_lengths" not in item


def test_live_a_title_repeated_without_lengths_is_no_copy(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, [("Interlude", None), ("Interlude", None), ("Quiet Album", 200_000)])])
    _decide(fixture, quiet, unpaired=[], pairing=[_pair(1, 3)])

    item = _by_name(_page(fixture))["Quiet Album"]
    assert "musicbrainz_copied_lengths" not in item, "a missing length is the length label's own case"


def test_live_an_exact_edition_track_several_files_hold_needs_combining_with_the_proof(suite_library):
    fixture = suite_library
    suite = _album(fixture, "Suite Album")
    [second] = _sql(fixture, "select id from library.local_tracks where album_id = %(id)s and track_number = 2", suite)
    _release(fixture, [_medium(1, [("Harbor Suite", 900_000), ("Coda", 200_000)])])
    _clear_marks(fixture)

    _decide(fixture, suite, unpaired=[], pairing=[
        _merged(1, 1, -1.0),
        # The file itself names the part when the entry carries it (a number shared by untagged files).
        {**_merged(1, 9, -1.0), "local_track_id": second["id"]},
        _merged(1, 3, -1.0), _pair(1, 2, track=4)])

    assert _marked(fixture, suite)
    item = _by_name(_page(fixture))["Suite Album"]
    assert TRACKS_NEED_COMBINING in item["problem_reasons"]
    assert EDITION_MISSING not in item["problem_reasons"] and "musicbrainz_edition_mapping" not in item
    assert item["musicbrainz_tracks_to_combine"] == {
        "album_key": suite["album_key"], "release_mbid": RELEASE,
        "musicbrainz_url": f"https://musicbrainz.org/release/{RELEASE}",
        "tracks": [{"disc": 1, "position": 1, "title": "Harbor Suite", "length_s": 900, "local_s": 899.0,
                    "files": [{"track_number": 1, "title": "Harbor Suite I", "length_s": 300},
                              {"track_number": 2, "title": "Harbor Suite II", "length_s": 310},
                              {"track_number": 3, "title": "Harbor Suite III", "length_s": 289}]}]}
    assert [row["name"] for row in _page(fixture, reasons=(TRACKS_NEED_COMBINING,), query="suite")["items"]] == [
        "Suite Album"]
    owner_free = _by_name(_page(fixture, owner=False))["Suite Album"]
    assert "musicbrainz_tracks_to_combine" not in owner_free
    assert TRACKS_NEED_COMBINING not in owner_free["problem_reasons"]

    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_musicbrainz_releases set track_pairing = %(pairing)s"
                  " where album_key = %(album_key)s",
         {**suite, "pairing": Jsonb([_pair(1, 1), _pair(1, 2, track=4)])})
    assert _marked(fixture, suite)
    item = _by_name(_page(fixture))["Suite Album"]
    assert TRACKS_NEED_COMBINING not in item["problem_reasons"] and "musicbrainz_tracks_to_combine" not in item


@pytest.mark.parametrize("by_id", [False, True], ids=["by_number", "by_track_id"])
def test_live_one_file_holding_a_medley_track_needs_no_combining(suite_library, by_id):
    """MusicBrainz's medley pairs one file once per segment, each entry merged: one file is nothing to join."""
    fixture = suite_library
    suite = _album(fixture, "Suite Album")
    [first] = _sql(fixture, "select id from library.local_tracks where album_id = %(id)s and track_number = 1", suite)
    _release(fixture, [_medium(1, [("Harbor Suite I / Harbor Suite II", 300_000), ("Coda", 200_000)])])
    segment = {**_merged(1, 1, 0.0), **({"local_track_id": first["id"]} if by_id else {})}
    _decide(fixture, suite, unpaired=[], pairing=[segment, segment, segment, _pair(1, 2, track=4)])

    item = _by_name(_page(fixture)).get("Suite Album", {"problem_reasons": []})
    assert TRACKS_NEED_COMBINING not in item["problem_reasons"] and "musicbrainz_tracks_to_combine" not in item


def test_live_two_full_length_copies_of_one_medley_need_no_combining(suite_library):
    """Two files each as long as the release track are copies of it, not its parts: they don't add up to it."""
    fixture = suite_library
    suite = _album(fixture, "Suite Album")
    _sql(fixture, "update library.local_tracks set duration_seconds = 299 where album_id = %(id)s and track_number = 2",
         suite)
    _release(fixture, [_medium(1, [("Harbor Suite I / Harbor Suite II", 300_000), ("Coda", 200_000)])])
    # Old rows carry no local_track_id: the files are told apart by their track numbers.
    _decide(fixture, suite, unpaired=[], pairing=[_merged(1, 1, 299.0), _merged(1, 2, 299.0), _pair(1, 2, track=4)])

    item = _by_name(_page(fixture)).get("Suite Album", {"problem_reasons": []})
    assert TRACKS_NEED_COMBINING not in item["problem_reasons"] and "musicbrainz_tracks_to_combine" not in item
