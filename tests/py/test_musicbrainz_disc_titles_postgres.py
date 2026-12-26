"""0771 and compare rules 15 on real Postgres: only the albums whose title or edition the rules may change are compared
again, and a disc's label leaves the album title."""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services import musicbrainz_correction_kinds as kinds
from music_app.services import musicbrainz_corrections_postgres as store
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import (
    BOX, NOW, RELEASE, MusicBrainzCorrectionsPostgresRepository, _credit, _decide, _medium, _rows, _seed, _store_group,
    _store_release)

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "postgres" / \
    "0771_compare_album_titles_of_single_discs_again.sql"


def _own_rows(repository):
    return [row[:3] for row in _rows(repository, "rel-cedar") if row[0] in ("album", "edition")]


def _refreshed_by_rules_14(monkeypatch, *, release_title, disc_title, disc_position, tag="Amber Cedar"):
    """rel-cedar compared under rules 14, which took a disc's title for the album's and every bracket for the title's."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _store_group(connection)
        _store_release(connection, RELEASE, release_title, _credit("Amberline"), [
            _medium(1, ("One", "Amberline")), {**_medium(2, ("Two", "Amberline")), "title": disc_title}])
        connection.execute("update library.local_albums set title = %s where album_key = 'rel-cedar'", (tag,))
        _decide(connection, "rel-cedar", disc_position=disc_position)
        # Another decided album with a title correction, which these rules leave alone.
        _store_release(connection, BOX, "Harbor Field Box", _credit("Amberline"), [_medium(1, ("One", "Amberline"))])
        _decide(connection, "rel-harbor", release=BOX)
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    with monkeypatch.context() as old_rules:
        old_rules.setattr(kinds, "takes_disc_title", lambda *_args: True)
        old_rules.setattr(kinds, "keeps_own_title", lambda *_args: False)
        old_rules.setattr(kinds, "split_added_edition", lambda title, *_others: (title, ""))
        old_rules.setattr(store, "_SIGNATURES_SQL", store._SIGNATURES_SQL.replace(
            f"'rules-{store.COMPARE_RULES_VERSION}'", "'rules-14'"))
        repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        # A second run, and one after the refresh, mark nothing.
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        marked = connection.execute(
            "select albums.album_key, runs.reason, runs.total_albums from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id"
            " join library.musicbrainz_correction_refresh_runs runs on runs.id = marks.run_id").fetchall()
    return repository, [tuple(row.values()) for row in marked]


@pytest.mark.parametrize(("release_title", "disc_title", "disc_position", "tag", "before", "after"), [
    ("Amber Cedar", "bonus disc", 2, "Amber Cedar", [("album", "Amber Cedar", "bonus disc")], []),
    ("Amber Cedar", "", 2, "Umber Cedar", [("album", "Umber Cedar", "Amber Cedar")], []),
    ("Amber Cedar [Bonus Tracks]", "", None, "Amber Cedar", [("album", "Amber Cedar", "Amber Cedar [Bonus Tracks]")],
     [("edition", "", "Bonus Tracks")]),
])
def test_0771_marks_an_album_the_new_title_rules_change_and_the_refresh_corrects_it(
        monkeypatch, release_title, disc_title, disc_position, tag, before, after):
    repository, marked = _refreshed_by_rules_14(monkeypatch, release_title=release_title, disc_title=disc_title,
                                                disc_position=disc_position, tag=tag)
    assert _own_rows(repository) == before
    assert marked == [("rel-cedar", "rules-15", 1)]
    assert repository.refresh(observed_at=NOW) == 1
    assert _own_rows(repository) == after
    with repository._connect(repository._database_url) as connection:
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
    assert repository.refresh(observed_at=NOW) == 0


@pytest.mark.parametrize("disc_position", [None, 2])
def test_0771_marks_no_album_whose_title_the_rules_leave(monkeypatch, disc_position):
    _repository, marked = _refreshed_by_rules_14(monkeypatch, release_title="Amber Cedar", disc_title="",
                                                 disc_position=disc_position)
    assert marked == []
