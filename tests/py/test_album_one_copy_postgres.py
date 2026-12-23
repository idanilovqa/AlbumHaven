"""One copy's songs of an album, on real isolated PostgreSQL: from the stored duplicate results, and when these are out of
date first a wait and then the album's own files."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.album_one_copy_postgres import read_one_copy
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
SONGS = (("Copper Tide", 201), ("Willow Stair", 188), ("North Lantern Road", 254), ("Slow Ember", 58))


@pytest.fixture
def library(watcher_repair_inventory, monkeypatch):  # noqa: F811
    from music_app.services import problematic_index

    monkeypatch.setenv("ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED", "1")
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)  # A pass runs where a test runs it.
    return watcher_repair_inventory


def _copy(library, folder, *, suffix="flac", title="Harbour", disc=1, seconds=(0, 0, 0, 0)):
    entries = []
    for number, ((song, length), more) in enumerate(zip(SONGS, seconds), 1):
        entry = library.entry(f"Fen Arbour/{folder}/{number:02d}.{suffix}", artist="Fen Arbour", album=title)
        entry.update(album_artist="Fen Arbour", year=2001, track_number=number, disc_number=disc, title=song, duration_seconds=length + more)
        entries.append(entry)
    return entries


def _evaluate(library):
    """What the maintenance pass does: the stored results of every changed album."""
    from music_app.services import library_browse_postgres as browse, problematic_index

    problematic_index.prepare_for_serving(browse.PostgresLibraryBrowseRepository(library.config))


def _connect(library, setup=False):
    from tests.e2e.support import isolatedPostgres

    return isolatedPostgres._connect(library.setup_url if setup else library.runtime_url)


def _read(library, *, waiting=None, refresh_failed=False):
    """Every album of the library by title, in one statement."""
    with _connect(library) as connection:
        rows = connection.execute("select id, library_id from library.local_albums").fetchall()
        albums = read_one_copy(connection, rows[0]["library_id"], [row["id"] for row in rows], now=NOW, refresh_failed=refresh_failed,
                               waiting_since={row["id"]: waiting for row in rows} if waiting else {})
        assert len(albums) == len(rows)
    return {album["title"]: album for album in albums.values()}


def _mark(library):
    with _connect(library, setup=True) as connection:
        connection.execute("select library.mark_problematic_album_dirty(library_id, id) from library.local_albums")


def _once(album, songs=4, copies=4):
    assert not album["waits"] and [track["title"] for track in album["tracks"]] == [title for title, _length in SONGS][:songs]
    assert len(album["copies"]) == copies and not album["unpaired"]
    assert all(track["title"] == song["title"] and track["id"] != song["id"] for track, song in album["copies"])


def test_the_stored_result_gives_one_copy_of_each_album_in_one_statement(library):
    library.seed(
        *_copy(library, "2001 - Harbour"), *_copy(library, "Harbour (again)", seconds=(0, 0, 0, 6)),
        *_copy(library, "Two formats", title="Low Water"), *_copy(library, "Two formats", title="Low Water", suffix="mp3"),
        *_copy(library, "No disc number", title="Glass Weir"), *_copy(library, "Disc number", title="Glass Weir", disc=None),
        *_copy(library, "Once", title="Moth and Lamp"))
    _evaluate(library)
    albums = _read(library)
    assert set(albums) == {"Harbour", "Low Water", "Glass Weir", "Moth and Lamp"}
    for title in ("Harbour", "Low Water", "Glass Weir"):
        _once(albums[title])
    _once(albums["Moth and Lamp"], copies=0)
    track = albums["Low Water"]["tracks"][0]
    assert (track["folder"], track["artist"], track["disc_number"], track["track_number"], float(track["duration_seconds"])) == (
        "Fen Arbour/Two formats", "Fen Arbour", 1, 1, 201.0)
    assert _read(library) == albums, "the same data gives the same copy"


def test_an_out_of_date_result_waits_for_the_pass_a_day_at_most_and_is_then_not_used(library):
    library.seed(*_copy(library, "2001 - Harbour"), *_copy(library, "Harbour (again)", seconds=(0, 0, 0, 6)))
    _evaluate(library)
    _once(_read(library)["Harbour"])
    _mark(library)
    with _connect(library, setup=True) as connection:  # Whatever it still says.
        connection.execute("""update library.album_duplicate_results set result = jsonb_build_object('duplicate_sources', '[]'::jsonb)""")
    for since in (None, NOW, NOW - timedelta(hours=23)):
        waiting = _read(library, waiting=since)["Harbour"]
        assert waiting["waits"] and not waiting["tracks"] and not waiting["copies"]
    _once(_read(library, waiting=NOW - timedelta(days=1))["Harbour"])
    _once(_read(library, refresh_failed=True)["Harbour"])
    _evaluate(library)  # The refresh it waited for.
    _once(_read(library)["Harbour"])


def test_a_library_whose_results_are_not_filled_waits_the_same_way(library):
    library.seed(*_copy(library, "2001 - Harbour"), *_copy(library, "Harbour (again)"))
    _evaluate(library)
    for change in ("update library.album_duplicate_results_state set status = 'building'",
                   "update library.album_duplicate_results_state set status = 'ready', version = 'older'",
                   "delete from library.album_duplicate_results_state"):
        with _connect(library, setup=True) as connection:
            connection.execute(change)
        assert _read(library)["Harbour"]["waits"]
        _once(_read(library, waiting=NOW - timedelta(days=2))["Harbour"])


def test_the_reading_costs_one_statement_and_only_the_albums_asked_for(library):
    library.seed(*_copy(library, "2001 - Harbour"), *_copy(library, "Low Water", title="Low Water"))
    _evaluate(library)
    with _connect(library) as connection:
        row = connection.execute("select id, library_id from library.local_albums where title = 'Harbour'").fetchone()
        statements = []

        class Counted:
            def execute(self, *args):
                statements.append(args)
                return connection.execute(*args)

        albums = read_one_copy(Counted(), row["library_id"], [row["id"], row["id"], 0], now=NOW, waiting_since={}, refresh_failed=False)
    assert list(albums) == [row["id"]] and len(statements) == 1
