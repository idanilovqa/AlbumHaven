"""An album decided on a release whose lengths differ a little in one way (the matcher's 'speed_shifted' or
'length_offset' signal on its decision) is labelled "MBID: Lengths differ slightly" in the persisted Problematic
Files index (real Postgres), for the library owner only; a decision without either signal is not, and a changed
decision marks its album. Names invented.
"""
from __future__ import annotations

import pytest

from music_app.services import musicbrainz_problem_labels as labels
from tests.py.test_problematic_index_edition_gaps_postgres import _medium, _release
from tests.py.test_problematic_index_edition_parts_postgres import _decide_disc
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

SLIGHTLY = "MBID: Lengths differ slightly"


def _reasons(fixture, name, **page):
    return _by_name(_page(fixture, **page)).get(name, {}).get("problem_reasons", [])


@pytest.mark.parametrize("signal", labels.LENGTHS_DIFFER_SIGNALS)
def test_live_an_album_whose_lengths_differ_in_one_way_is_labelled_for_the_owner(labelled_library, signal):
    fixture = labelled_library
    _release(fixture, [_medium(1, ["Opening"])])
    plain = _album(fixture, "Plain Album")
    _clear_marks(fixture)
    _decide_disc(fixture, plain, None, signals=("track_list", "track_count", "durations", signal))
    assert _marked(fixture, plain), "a new decision marks its album"

    assert SLIGHTLY in _reasons(fixture, "Plain Album")
    assert SLIGHTLY not in _reasons(fixture, "Plain Album", owner=False)

    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_musicbrainz_releases set signals = %(signals)s"
                  " where album_key = %(album_key)s", {**plain, "signals": ["track_list", "track_count", "durations"]})
    assert _marked(fixture, plain), "a dropped signal marks the album"
    assert SLIGHTLY not in _reasons(fixture, "Plain Album")


def test_live_a_decision_with_lengths_that_agree_or_only_differ_is_not_labelled(labelled_library):
    fixture = labelled_library
    _release(fixture, [_medium(1, ["Opening"])])
    plain, quiet = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    _decide_disc(fixture, plain, None, signals=("track_list", "track_count", "durations"))
    _decide_disc(fixture, quiet, None, signals=("track_list", "track_count", "lengths_differ"))

    assert SLIGHTLY not in _reasons(fixture, "Plain Album")
    assert SLIGHTLY not in _reasons(fixture, "Quiet Album")
