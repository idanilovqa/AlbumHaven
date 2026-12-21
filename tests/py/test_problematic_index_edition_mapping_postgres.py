"""What the decided edition says about an album's tracklist in the persisted Problematic Files index (real Postgres).

- No edition has the album's tracklist: the closest one (a best fit) lists its tracks that several local tracks add
  up to, as "MBID: No matching edition".
- MusicBrainz's own data: tracks of the decided edition sharing one title and one length to the second (a length
  copied from one to another) are "MBID: Remote info update needed".

Both are read by key from the decision and its release; a changed decision or release marks the album.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from tests.py.test_problematic_index_edition_gaps_postgres import RELEASE, _decide, _pair, _release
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

NO_MATCHING_EDITION = "MBID: No matching edition"
REMOTE_INFO = "MBID: Remote info update needed"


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
    assert NO_MATCHING_EDITION in item["problem_reasons"], "the best fit's summed tracks name no edition matching"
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
    assert NO_MATCHING_EDITION not in item["problem_reasons"] and "musicbrainz_edition_mapping" not in item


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
