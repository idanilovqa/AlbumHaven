"""The Loose Tracks store reads the whole library once: the one-time build. A restart with a current store reads
nothing, a second preparation while one build runs does not start another, and a build stopped by a restart
continues after its last committed batch instead of starting again."""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

TRACKS = 5


class _Stopped(BaseException):
    """A process stopped mid-build (a restart): no exception handler of the build runs."""


@pytest.fixture
def store(watcher_repair_inventory, monkeypatch):
    from music_app.services import library_browse_postgres as browse, loose_track_store

    fixture = watcher_repair_inventory
    fixture.seed(*(fixture.entry(f"Owner/Loose/{track:02d}.flac", album="") for track in range(TRACKS)))
    monkeypatch.setattr(loose_track_store, "BUILD_BATCH", 2)
    fixture.repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    fixture.loaded = []
    load = loose_track_store._load_candidates

    def counted(inventory, connection, track_ids=None):
        fixture.loaded.extend(track_ids or ())
        return load(inventory, connection, track_ids)

    monkeypatch.setattr(loose_track_store, "_load_candidates", counted)
    fixture.full_load = load
    fixture.prepare = lambda: loose_track_store.prepare(
        fixture.repository._inventory_repository, fixture.repository._owned_connection_context)
    fixture.build = lambda progress=None: loose_track_store.build(
        fixture.repository._inventory_repository, fixture.repository._owned_connection_context, progress=progress)
    return fixture


def _loose_paths(fixture):
    payload = fixture.repository.build_library_loose_tracks_payload(query_params={})
    return sorted(track["path"] for track in payload["library_non_album_tracks"])


def _state(fixture):
    from music_app.services import loose_track_store

    with fixture.repository._owned_connection_context() as connection:
        return loose_track_store.load_state(connection)


def test_live_a_restart_with_a_current_store_reads_no_track(store):
    store.prepare()
    assert len(store.loaded) == TRACKS, "the one-time build reads each track once"
    store.loaded.clear()

    store.prepare()  # the next start-up's owner pass

    assert store.loaded == [], "a current store is reused: no whole-library pass"
    assert len(_loose_paths(store)) == TRACKS


def test_live_another_databases_open_transaction_leaves_no_covered_mark_for_the_next_start(store):
    """The build drops the marks its batches cover. A transaction open in another database on the server
    holds back the server-wide snapshot horizon but writes no mark here, so it must not keep those marks."""
    from tests.py.another_database import connect_to_another_database

    with connect_to_another_database(store.setup_url) as other:
        other.execute("select pg_current_xact_id()")  # an open transaction with an id, older than the marks
        store.seed(*(store.entry(f"Owner/Loose/{track:02d}.flac", album="") for track in range(TRACKS + 1)))
        store.prepare()
        # A mark the build left behind is drained at once, reading its track a second time.
        assert sorted(store.loaded) == sorted(set(store.loaded)) and len(store.loaded) == TRACKS + 1, (
            "the one-time build reads each track once, and no mark it covered is drained after it")
        store.loaded.clear()

        store.prepare()  # the next start-up's owner pass, while the other transaction is still open
        other.rollback()

    assert store.loaded == [], "a mark the build covered is not drained again"
    assert len(_loose_paths(store)) == TRACKS + 1


def test_live_a_second_preparation_while_one_build_runs_starts_no_second_pass(store):
    """A save or read queues the store's owner while the start-up build runs: it must not build again."""
    second = []

    def during_build(stage, **_values):
        if stage == "batch" and not second:
            second.append(True)
            store.prepare()

    store.build(progress=during_build)

    assert sorted(store.loaded) == sorted(set(store.loaded)) and len(store.loaded) == TRACKS, (
        "each track is read once, by the one running build")
    assert _state(store)["status"] == "ready"
    assert len(_loose_paths(store)) == TRACKS


def test_live_a_build_stopped_by_a_restart_continues_after_its_last_committed_batch(store):
    def stop_after_first_batch(stage, **_values):
        if stage == "batch":
            raise _Stopped()

    with pytest.raises(_Stopped):
        store.build(progress=stop_after_first_batch)
    first = list(store.loaded)
    assert _state(store)["status"] == "building", "precondition: the stopped build left its state"
    store.loaded.clear()

    store.prepare()  # the restarted app's owner pass

    assert not set(store.loaded) & set(first), "the committed batch is not read again"
    assert len(first) + len(store.loaded) == TRACKS, "the rest is read once"
    assert _state(store)["status"] == "ready"
    assert len(_loose_paths(store)) == TRACKS, "the resumed build keeps the first batch's rows"


def test_live_the_deploy_step_leaves_the_store_ready_so_the_first_start_reads_no_track(store, monkeypatch):
    """The pre-start step (scripts/prepare_duplicate_results.py, run by deploys and the test harness) builds the
    store with the Problematic Files index, so neither the first start nor a measurement overlaps that build."""
    import io

    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from scripts import prepare_duplicate_results

    monkeypatch.setenv("ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED", "1")
    output = io.StringIO()

    def step(*arguments):
        return prepare_duplicate_results.main(
            list(arguments), stdout=output, stderr=io.StringIO(),
            repository_factory=lambda: PostgresLibraryBrowseRepository(store.config),
        )

    assert step("--check") == 1, "a missing store is not ready to serve"
    assert step() == 0, output.getvalue()
    assert _state(store)["status"] == "ready", "the step leaves the store ready"
    assert "loose_tracks_store=ready" in output.getvalue()
    assert step("--check") == 0
    store.loaded.clear()

    store.prepare()  # the first start's owner pass

    assert store.loaded == [], "the first start reads no track"
    assert len(_loose_paths(store)) == TRACKS


def test_live_the_one_time_build_reads_only_candidate_tracks_and_stores_what_a_full_read_stores(store, monkeypatch):
    """Owner (2026-11-29): the build reads only tracks that may be loose, never every track of the library."""
    from music_app.services import loose_track_store

    store.seed(
        *(store.entry(f"Owner/Loose/{track:02d}.flac", album="") for track in range(TRACKS)),
        *(store.entry(f"Owner/Album {album}/{track:02d}.flac", album=f"Album {album}")
          for album in range(8) for track in range(5)),
        store.entry("Owner/Rarities/01.flac", album="Kept Album", exception="Non-album rarity"),
        store.entry("Owner/Collected/01.flac", album="Kept Album", exception="Custom Collection"),
    )
    with store.repository._owned_connection_context() as connection:
        all_tracks = [row["id"] for row in connection.execute("select id from library.local_tracks order by id")]
        full_read = loose_track_store._rows_by_track(
            store.full_load(store.repository._inventory_repository, connection, all_tracks))
    assert len(all_tracks) == TRACKS + 40 + 2

    store.build()

    assert sorted(store.loaded) == sorted(full_read), "only the tracks that may be loose are read"
    assert _state(store)["progress_total"] == len(full_read), "the percent counts candidate tracks"
    with store.repository._owned_connection_context() as connection:
        stored = {row["track_id"]: row["track"] for row in connection.execute(
            "select track_id, track from library.non_album_track_rows")}
    as_stored = loose_track_store._jsonable({str(key): track for key, track in stored.items()})
    assert as_stored == loose_track_store._jsonable(full_read), "the same store as a full read"


def test_live_candidate_tracks_are_found_through_indexes_never_a_whole_table_read(store):
    from music_app.services.library_inventory_postgres import _non_album_candidate_track_ids_sql

    with store.repository._owned_connection_context() as connection:
        connection.execute("set local enable_seqscan = off")
        plan = "\n".join(row["QUERY PLAN"] for row in connection.execute(
            "explain " + _non_album_candidate_track_ids_sql(count=False),
            {"after": 0, "limit": 500, "track_id_count": 0, "track_ids": []}))
    for table in ("local_track_files", "local_tracks"):
        assert f"Seq Scan on {table}" not in plan, plan
