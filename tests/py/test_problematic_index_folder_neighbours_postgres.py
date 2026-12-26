"""An evaluation of the Problematic Files index writes only the albums it was asked for (real Postgres).

The rows of an album come with those of every other album in its folder: they show which copies and which mixed
folder the album has. Those neighbours' own labels and copies are not read, so an item built for one lacks them.
It must never replace the neighbour's complete row.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_albums import _ready_problematic_index
from tests.py.test_problematic_index_musicbrainz_labels_postgres import (
    NO_INFO,
    _album,
    _by_name,
    _clear_marks,
    _flag,
    _marked,
    _page,
    _sql,
)

MIGRATION_0778 = (Path(__file__).resolve().parents[2] / "migrations/postgres"
                  / "0778_mark_problematic_rows_written_for_a_folder_neighbour.sql")


@pytest.fixture
def shared_folder(watcher_repair_inventory, monkeypatch):
    """Two labelled albums and a loose track in one folder, each album's row complete and no mark waiting."""
    from music_app.services import library_browse_postgres as browse, problematic_index

    fixture = watcher_repair_inventory
    entries = []
    for album, titles in (("First Album", ("One", "Two", "Three")), ("Second Album", ("Four",))):
        for number, title in enumerate(titles, start=1):
            entry = fixture.entry(f"Owner/Shared/{album} - {number:02d}.flac", album=album, artist=f"{album} Artist")
            entry.update(album_artist=f"{album} Artist", title=title, track_number=number, year=2026)
            entries.append(entry)
    stray = fixture.entry("Owner/Shared/stray.flac", artist="")
    stray["album_artist"] = ""
    fixture.seed(*entries, stray)
    fixture.database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
    _ready_problematic_index(fixture.database_url)
    problematic_index.wait_for_background_work()
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    fixture.repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url, problematic_index.ENABLED_KEY: "1",
    })
    fixture.albums = [_album(fixture, "First Album"), _album(fixture, "Second Album")]
    for album in fixture.albums:
        _flag(fixture, album)
    # Each album alone, the way a save marks it: its row is then its own complete evaluation.
    fixture.complete = {}
    for album in fixture.albums:
        _clear_marks(fixture)
        _mark(fixture, album)
        listed = _by_name(_page(fixture))
        assert not _marked(fixture, album), "the read evaluated the marked album"
        [name] = [name for name, item in listed.items() if item.get("musicbrainz_album_key") == album["album_key"]]
        assert NO_INFO in listed[name]["problem_reasons"]
        fixture.complete[album["id"]] = _stored(fixture, album)
        assert len(fixture.complete[album["id"]]) == 1
    return fixture


def _mark(fixture, album):
    _sql(fixture, "select library.mark_problematic_album_dirty(%(library_id)s, %(id)s)", dict(album))


def _stored(fixture, album):
    return [row["stored"] for row in _sql(
        fixture, "select to_jsonb(items)::text as stored from library.problematic_index_items items"
                 " where album_id = %(id)s order by item_key", dict(album))]


@pytest.mark.parametrize("marked", [0, 1], ids=["first", "second"])
def test_live_evaluating_one_album_leaves_its_folder_neighbours_row_as_it_is(shared_folder, marked):
    fixture = shared_folder
    album, neighbour = fixture.albums[marked], fixture.albums[1 - marked]
    _clear_marks(fixture)
    # The neighbour's complete row, whatever the fixture's own evaluations left.
    _mark(fixture, neighbour)
    _page(fixture)
    assert _stored(fixture, neighbour) == fixture.complete[neighbour["id"]]

    _mark(fixture, album)
    _page(fixture)

    assert not _marked(fixture, album)
    assert _stored(fixture, neighbour) == fixture.complete[neighbour["id"]], "the neighbour's row was rewritten"
    assert _stored(fixture, album) == fixture.complete[album["id"]], "the marked album is evaluated in full"


def test_live_evaluating_a_loose_group_leaves_the_albums_of_its_folder_as_they_are(shared_folder):
    fixture = shared_folder
    for album in fixture.albums:
        _mark(fixture, album)
    _page(fixture)
    before = [_stored(fixture, album) for album in fixture.albums]
    [group] = _sql(fixture, "update library.problematic_loose_groups set marked_xid = pg_current_xact_id()"
                            " returning item_key")

    _page(fixture)

    assert not _sql(fixture, "select 1 from library.problematic_loose_groups where marked_xid is not null")
    assert _sql(fixture, "select 1 from library.problematic_index_items where item_key = %(item_key)s", dict(group))
    assert [_stored(fixture, album) for album in fixture.albums] == before


def test_live_a_backfill_batch_leaves_the_albums_of_other_batches_as_they_are(shared_folder, monkeypatch):
    """Each album in a batch of its own: a later batch reads the earlier one's album as a neighbour."""
    from music_app.services import problematic_index

    fixture = shared_folder
    monkeypatch.setattr(problematic_index, "BACKFILL_BATCH", 1)
    with problematic_index._worker_connection(fixture.repository) as connection:
        problematic_index._backfill(fixture.repository, connection, fixture.albums[0]["library_id"])

    assert {album["id"]: _stored(fixture, album) for album in fixture.albums} == fixture.complete


def test_live_0778_marks_the_rows_a_neighbours_evaluation_wrote_and_no_complete_one(shared_folder):
    fixture = shared_folder
    damaged, complete = fixture.albums

    def marked_after_the_migration():
        _clear_marks(fixture)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute(MIGRATION_0778.read_text(encoding="utf-8"))
        return [row["album_id"] for row in _sql(
            fixture, "select album_id from library.problematic_index_dirty_albums order by album_id")]

    for album in fixture.albums:
        _mark(fixture, album)
    _page(fixture)
    assert marked_after_the_migration() == [], "complete rows are left alone"

    # As a neighbour's evaluation left it: no label and no duplicate identity.
    _sql(fixture, "update library.problematic_index_items set duplicate_identities = '{}',"
                  " item = (item - 'musicbrainz_album_key') || jsonb_build_object('problem_reasons',"
                  " (item -> 'problem_reasons') - %(label)s::text) where album_id = %(id)s",
         {**damaged, "label": NO_INFO})
    assert _stored(fixture, damaged) != fixture.complete[damaged["id"]]
    assert marked_after_the_migration() == [damaged["id"]]

    _page(fixture)
    assert _stored(fixture, damaged) == fixture.complete[damaged["id"]], "its next evaluation restores the row"
    assert _stored(fixture, complete) == fixture.complete[complete["id"]]

    # A missing album's row has no identity by right: none of its files is live.
    _sql(fixture, "update library.problematic_index_items set duplicate_identities = '{}' where album_id = %(id)s",
         dict(complete))
    _sql(fixture, "delete from library.local_track_files files using library.local_tracks tracks"
                  " where tracks.id = files.track_id and tracks.album_id = %(id)s", dict(complete))
    assert marked_after_the_migration() == []
