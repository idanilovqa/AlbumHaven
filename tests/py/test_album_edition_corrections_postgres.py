"""An album title's edition moves to its edition tag, on real isolated PostgreSQL: the two rows are stored, shown,
approved and undone together, a write never joins two editions, and 0760 marks only the albums it can change."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import (
    BOX, _corrections, _credit, _decide, _medium, _rows, _store_release)
from tests.py.test_musicbrainz_release_identity_postgres import NOW

TITLE = "Harbor Field (Deluxe Edition)"
PLAIN = "00000000-0000-4000-8000-0000000000e1"


def _titled(monkeypatch, *, tier=None, title=TITLE):
    """rel-harbor, titled ``title`` and matched to the release "Harbor Field"."""
    setup_url, repository, _ids = _corrections(monkeypatch, harbor_tier=tier)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = %s where album_key = 'rel-harbor'", (title,))
        connection.execute("update integration.musicbrainz_releases set title = 'Harbor Field' where mbid = %s", (BOX,))
    repository.refresh(observed_at=NOW)
    return setup_url, repository, MusicBrainzCorrectionService(repository, now=lambda: NOW)


def _own(repository):
    return {row[0]: (row[1], row[2], row[5]) for row in _rows(repository, "rel-harbor") if row[0] in ("album", "edition")}


def _shown(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute("select corrected_title, corrected_edition from library.local_albums"
                                 " where album_key = 'rel-harbor'").fetchone()
    return row["corrected_title"], row["corrected_edition"]


def _change(field):
    current, proposed = {"album": (TITLE, "Harbor Field"), "edition": ("", "Deluxe Edition")}[field]
    return [{"album_key": "rel-harbor", "field": field, "disc_number": 0, "track_number": 0,
             "current_value": current, "proposed_value": proposed}]


def _both(state):
    return {"album": (TITLE, "Harbor Field", state), "edition": ("", "Deluxe Edition", state)}


@pytest.mark.parametrize("picked", ["album", "edition"])
def test_a_title_and_its_edition_apply_together_and_undo_of_either_takes_both(monkeypatch, picked):
    setup_url, repository, service = _titled(monkeypatch)
    assert _own(repository) == _both("applied") and _shown(setup_url) == ("Harbor Field", "Deluxe Edition")
    write = repository.album_write(album_key="rel-harbor")
    assert (write["edition"], write["year"]) == (None, 1993)

    assert service.decide_rows(action="undo", section="applied", rows=_change(picked), actor_account_id=None) == 2
    assert _own(repository) == _both("undone") and _shown(setup_url) == (None, None)
    repository.refresh(observed_at=NOW)
    assert _own(repository) == _both("undone")


@pytest.mark.parametrize("picked", ["album", "edition"])
def test_a_title_and_its_edition_wait_together_and_approving_either_approves_both(monkeypatch, picked):
    _setup_url, repository, service = _titled(monkeypatch, tier="cautious")
    assert _own(repository) == _both("pending")

    assert service.decide_rows(action="approve", section="review", rows=_change(picked), actor_account_id=None) == 2
    assert _own(repository) == _both("applied")


def test_an_edition_tag_is_read_and_added_to(monkeypatch):
    setup_url, repository, _service = _titled(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set metadata = %s, title = title || ' ' where album_key = 'rel-harbor'",
                           (json.dumps({"edition": "2011 Remaster"}),))
    repository.refresh(observed_at=NOW)
    assert _own(repository)["edition"] == ("2011 Remaster", "2011 Remaster, Deluxe Edition", "applied")


def test_a_write_is_refused_only_where_another_releases_album_holds_the_same_title_edition_and_year(monkeypatch):
    setup_url, repository, _service = _titled(monkeypatch)
    wanted = {"album_key": "rel-harbor", "title": "Harbor Field", "edition": "Deluxe Edition", "year": 1993}

    def held(edition, release):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_albums set title = 'harbor field', metadata = %s"
                               " where album_key = 'rel-cedar'", (json.dumps({"edition": edition}),))
            connection.execute("update library.local_album_musicbrainz_releases set release_mbid = %s"
                               " where album_key = 'rel-cedar'", (release,))
        return repository.other_edition_holds(**wanted)

    with isolatedPostgres._connect(setup_url) as connection:
        _store_release(connection, PLAIN, "Harbor Field", _credit("Amberline"), [_medium(1, ("Song 1", "Amberline"))])
    assert held("deluxe edition", PLAIN) is True
    assert held("deluxe edition", BOX) is False, "copies of one release join as before"
    assert held("", PLAIN) is False, "the plain album is another album"
    assert held("deluxe edition", PLAIN) and not repository.other_edition_holds(**{**wanted, "year": 1994})


def test_0760_marks_only_the_albums_that_may_name_an_edition(monkeypatch):
    setup_url, _repository, _service = _titled(monkeypatch)
    migration = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                 / "0760_move_album_title_editions_to_the_edition_tag.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(migration)
        marked = {row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id").fetchall()}
    assert marked == {"rel-harbor"}
