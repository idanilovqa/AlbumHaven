"""The search rows' background pass stays flat in library size (bounded-interaction contract).

The pass backfills when no ready rows exist, then evaluates the marked albums, a batch at a time. One batch
is one evaluation: its statements must not grow with the library, the whole pass runs on one connection of
its own, and it never takes a lease from the browse pool."""
from __future__ import annotations

from types import SimpleNamespace

from tests.py.bounded_interactions import CountingConnection, OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

INTERACTION = "py:services/search_index.py#_maintain"
BATCH = 5  # so the small library takes 2 batches and the production-size one 12
# Beside its batches a pass runs a fixed handful of statements (its lock, the state row, the last empty read),
# and beside its evaluation a batch runs a fixed handful too (its albums or marks, its progress or its clearing).
PASS_STATEMENTS = 14
BATCH_STATEMENTS = 7


def _counted_pass(fixture, monkeypatch):
    from contextlib import contextmanager

    from music_app.services import library_browse_postgres as browse
    from music_app.services import search_index

    monkeypatch.setattr(search_index, "BATCH", BATCH)
    counted = SimpleNamespace(counts=OperationCounts(), own=[], batches=[], fresh=browse._connect)
    open_worker, pooled = search_index._worker_connection, browse._pooled_connection

    def worker_connection(repository):
        counted.own.append(repository)
        return CountingConnection(open_worker(repository), counted.counts)

    @contextmanager
    def counted_pool(*args, **kwargs):
        counted.counts.pool_leases += 1
        with pooled(*args, **kwargs) as connection:
            yield connection

    def counted_fresh(url):
        counted.own.append(url)  # any other connection is one too many
        return counted.fresh(url)

    evaluate = search_index.evaluate

    def counted_batch(*args, **kwargs):
        before = counted.counts.sql_statements
        try:
            return evaluate(*args, **kwargs)
        finally:
            counted.batches.append(counted.counts.sql_statements - before)

    monkeypatch.setattr(search_index, "_worker_connection", worker_connection)
    monkeypatch.setattr(browse, "_pooled_connection", counted_pool)
    monkeypatch.setattr(browse, "_connect", counted_fresh)
    monkeypatch.setattr(search_index, "evaluate", counted_batch)
    return counted


def test_the_pass_holds_one_connection_of_its_own_and_its_batches_stay_flat(watcher_repair_inventory, monkeypatch):
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import search_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    counted = _counted_pass(fixture, monkeypatch)

    def run(albums):
        fixture.seed(*(fixture.entry(f"Artist {index:03d}/Album {index:03d}/01.flac", artist=f"Artist {index:03d}",
                                     album=f"Album {index:03d}") for index in range(albums)))
        assert relations.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect).get("ready")
        with counted.fresh(fixture.setup_url) as connection:  # each size starts with no rows: the backfill runs
            connection.execute("delete from library.search_index_state")
            connection.execute("delete from library.search_index_dirty_albums")
        repository = PostgresLibraryBrowseRepository(fixture.config)
        measured = OperationCounts()
        # The backfill pass (no rows yet), then a pass evaluating a mark on every album.
        for setup in (None, "select library.mark_search_album_dirty(library_id, id) from library.local_albums"):
            if setup:
                with counted.fresh(fixture.setup_url) as connection:
                    connection.execute(setup)
            counted.own.clear()
            counted.batches.clear()
            counted.counts.sql_statements = counted.counts.pool_leases = 0
            search_index._maintain(repository)
            assert search_index._RETRY_NOT_BEFORE.get(repository._database_url) is None, "the pass failed"
            assert counted.own == [repository], f"one connection of its own per pass, opened {len(counted.own)}"
            assert len(counted.batches) >= albums // BATCH, counted.batches
            with counted.fresh(fixture.setup_url) as connection:
                state = connection.execute(
                    """select (select status from library.search_index_state) as status,
                              (select count(*) from library.search_index_albums) as album_rows,
                              (select count(*) from library.search_index_dirty_albums) as marks"""
                ).fetchone()
            assert state["status"] == "ready" and state["album_rows"] >= albums and state["marks"] == 0, dict(state)
            # The whole pass: its fixed statements and a fixed number for each batch, nothing per album.
            assert counted.counts.sql_statements <= PASS_STATEMENTS + BATCH_STATEMENTS * len(counted.batches), (
                counted.counts.sql_statements, counted.batches)
            measured.pool_leases += counted.counts.pool_leases
            # Per batch, not per pass: the most statements any one evaluation ran.
            measured.sql_statements = max(measured.sql_statements, *counted.batches)
        print(f"{albums} albums: largest evaluation {measured.sql_statements} statements, "
              f"{measured.pool_leases} pool leases")
        return measured

    entry = _checked_in_entries()[INTERACTION]
    measure_scale_pair(
        interaction_id=INTERACTION,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )
