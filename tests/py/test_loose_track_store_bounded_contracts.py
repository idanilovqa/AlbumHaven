"""The Loose Tracks store's background owners hold their own connections, never a lease per batch (case 64, BI-05).

Both entrypoints run ``loose_track_store.prepare``: the start-up owner thread and the loose-tracks utility
prewarm. A build loads every batch on the connection it holds for the whole build, and a drain batch on the
connection it opened for that batch. The loader leases a connection of its own only when none is passed;
the contract counts every pool lease and every fallback connection, and each batch's statements, at two
library sizes.
"""
from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

from tests.py.bounded_interactions import CountingConnection, OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _loose_library,
    isolatedPostgres,
    watcher_repair_inventory,
)

OWNER = "py:services/loose_track_store.py#LooseTrackStoreOwner._run"
PREWARM = "py:services/library_browse_postgres.py#PostgresLibraryBrowseRepository._run_utility_projection_prewarm"
BATCH = 5  # so the small library takes 2 build batches and the production-size one 400


def _counted_store(fixture, monkeypatch):
    """A repository whose owned connections are counted, with every pool lease and loader fallback counted."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services import loose_track_store, postgres_connections

    monkeypatch.setattr(loose_track_store, "BUILD_BATCH", BATCH)
    monkeypatch.setattr(loose_track_store, "DRAIN_BATCH", BATCH)
    counted = SimpleNamespace(counts=OperationCounts(), opened=0, held=[], loads=[], drains=[])
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    owned = repository._owned_connection_context

    @contextmanager
    def counted_owned():
        counted.opened += 1
        with owned() as connection:
            yield CountingConnection(connection, counted.counts)

    pooled = browse._pooled_connection

    @contextmanager
    def counted_pool(*args, **kwargs):
        counted.counts.pool_leases += 1
        with pooled(*args, **kwargs) as connection:
            yield connection

    leased = postgres_connections.leased_connection

    def counted_lease(database_url, *, workload="default", **options):
        counted.held.append(workload)
        return leased(database_url, workload=workload, **options)

    inventory = repository._inventory_repository
    own_inventory_connection = inventory._connect_to_database

    def counted_inventory_connection():
        # The loader's own connection (a lease from the shared pool in production): what a batch must never take.
        counted.counts.pool_leases += 1
        return own_inventory_connection()

    load, drain = loose_track_store._load_candidates, loose_track_store.drain

    def counted_load(*args, **kwargs):
        counted.loads.append(counted.counts.sql_statements)
        return load(*args, **kwargs)

    def counted_drain(*args, **kwargs):
        before = counted.counts.sql_statements
        try:
            return drain(*args, **kwargs)
        finally:
            counted.drains.append(counted.counts.sql_statements - before)

    monkeypatch.setattr(repository, "_owned_connection_context", counted_owned)
    monkeypatch.setattr(browse, "_pooled_connection", counted_pool)
    monkeypatch.setattr(postgres_connections, "leased_connection", counted_lease)
    monkeypatch.setattr(inventory, "_connect_to_database", counted_inventory_connection)
    monkeypatch.setattr(loose_track_store, "_load_candidates", counted_load)
    monkeypatch.setattr(loose_track_store, "drain", counted_drain)
    return repository, counted


def _count_pass(fixture, counted, measured, run_once, *, builds=False, loose=0):
    """Counts one entrypoint pass that leaves the store ready with every mark drained; ``builds`` when it builds
    the store first, from ``loose`` tracks."""
    _start_counting(counted)
    run_once()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        state = connection.execute("select status from library.non_album_track_store_state").fetchone()
        marks = connection.execute("select count(*) as marks from library.non_album_track_marks").fetchone()
    assert state["status"] == "ready" and marks["marks"] == 0, "the pass left a ready store and drained every mark"
    drain_batches = len(counted.drains)
    # The state read, then (a build only) its state write and its batch connection, then one connection per drain
    # batch, the last finding nothing. A build's lock is held on one maintenance lease, whatever its batches.
    expected = 1 + (2 if builds else 0) + drain_batches
    assert counted.opened == expected, f"opened {counted.opened} connections, expected {expected}"
    assert counted.held == (['maintenance'] if builds else []), counted.held
    build_loads = counted.loads[: len(counted.loads) - (drain_batches - 1)]
    build_batches = [after - before for before, after in zip(build_loads, build_loads[1:])]
    if builds:
        # Only the loose half is read (owner, 2026-11-29): the album tracks are never candidates.
        assert len(build_loads) >= loose // BATCH, build_loads
    measured.pool_leases += counted.counts.pool_leases
    # Per batch, not per pass: the most statements any one build or drain batch ran.
    measured.sql_statements = max(measured.sql_statements, *build_batches, *counted.drains)


def _start_counting(counted):
    counted.opened, counted.held, counted.loads, counted.drains = 0, [], [], []
    counted.counts.sql_statements = counted.counts.pool_leases = 0


# Library size -> what each entrypoint costs there. Both run on one library a size, seeded by the first test that
# needs it: only the counts outlive that test, never its database.
_MEASURED: dict[int, dict[str, OperationCounts]] = {}


def _measure_entrypoints(fixture, monkeypatch, tracks) -> dict[str, OperationCounts]:
    """The prewarm on a library with no store, the owner's start-up build, then each entrypoint's drain of a mark
    on every track."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services import loose_track_store

    loose = tracks // 2
    _loose_library(fixture, tracks - loose, loose=loose)
    with isolatedPostgres._connect(fixture.setup_url) as connection:  # each size starts with no store
        connection.execute("delete from library.non_album_track_store_state")
    repository, counted = _counted_store(fixture, monkeypatch)
    requeued = []
    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "queue_utility_projection_prewarm",
                        lambda self, kind: requeued.append(kind))

    def prewarm():
        cache_key = repository._utility_projection_cache_key("loose-tracks")
        repository._run_utility_projection_prewarm(
            "loose-tracks", cache_key, browse._UTILITY_PROJECTION_GENERATIONS.get(cache_key, 0),
        )
        assert requeued == [], "the prewarm ran once, with no replay"

    def own():
        owner = loose_track_store.LooseTrackStoreOwner(fixture.config, repository_factory=lambda: repository)
        assert owner.run_once() is None, "the pass failed"

    def mark_every_track():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("select library.mark_loose_track(library_id, id) from library.local_tracks")

    measured = {OWNER: OperationCounts(), PREWARM: OperationCounts()}
    # A read or a write queues the prewarm's drain: it never builds the store (no request starts a whole-library
    # build), so with none it reads the state and stops.
    _start_counting(counted)
    prewarm()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select 1 from library.non_album_track_store_state").fetchone() is None, (
            "a queued drain built the store")
    assert counted.opened == 1 and counted.held == [] and counted.loads == [], "it read the state and loaded nothing"
    _count_pass(fixture, counted, measured[OWNER], own, builds=True, loose=loose)
    for interaction_id, run_once in ((OWNER, own), (PREWARM, prewarm)):
        mark_every_track()
        _count_pass(fixture, counted, measured[interaction_id], run_once)
    for interaction_id, counts in measured.items():
        print(f"{interaction_id.rsplit('#')[-1]}, {tracks} tracks: largest batch {counts.sql_statements} statements,"
              f" {counts.pool_leases} pool leases")
    assert loose_track_store.BUILD_BATCH == BATCH
    return measured


def _measure_store(fixture, monkeypatch, interaction_id):
    def run(tracks):
        if tracks not in _MEASURED:
            _MEASURED[tracks] = _measure_entrypoints(fixture, monkeypatch, tracks)
        return _MEASURED[tracks][interaction_id]

    entry = _checked_in_entries()[interaction_id]
    measure_scale_pair(
        interaction_id=interaction_id,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )


def test_the_store_owner_builds_and_drains_on_connections_of_its_own_and_its_batches_stay_flat(
    watcher_repair_inventory, monkeypatch,
):
    _measure_store(watcher_repair_inventory, monkeypatch, OWNER)


def test_the_loose_tracks_prewarm_never_builds_and_drains_on_connections_of_its_own_and_its_batches_stay_flat(
    watcher_repair_inventory, monkeypatch,
):
    _measure_store(watcher_repair_inventory, monkeypatch, PREWARM)
