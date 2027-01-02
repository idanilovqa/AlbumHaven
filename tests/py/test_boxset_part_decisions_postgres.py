"""A local album that is one part of a box release held as several local albums is decided on the box with its
first disc and the diagnostic boxset_part_of_local_albums (0442, real Postgres); the decision marks the album."""
from __future__ import annotations

import psycopg
import pytest

from tests.py.test_problematic_index_bonus_disc_postgres import DELUXE, _decide, _releases
from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    _album,
    _clear_marks,
    _marked,
    _sql,
    labelled_library,
    watcher_repair_inventory,
)


def test_live_a_box_part_decision_is_stored_with_its_first_disc_and_marks_the_album(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _releases(fixture)
    _clear_marks(fixture)
    _decide(fixture, quiet, release=DELUXE, disc_position=2, diagnostic="boxset_part_of_local_albums")
    assert _marked(fixture, quiet)


def test_live_a_box_part_needs_its_first_disc(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _releases(fixture)
    with pytest.raises(psycopg.errors.CheckViolation):
        _decide(fixture, quiet, release=DELUXE, disc_position=None, diagnostic="boxset_part_of_local_albums")
