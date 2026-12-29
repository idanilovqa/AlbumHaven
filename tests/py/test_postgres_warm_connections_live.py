"""Warm request pools on a throwaway database (11-25): each request-path pool, and each pool a user's save
leases from (FTC-TAGS-032P), keeps its minimum open past the idle timeout, and the start-up warm-up runs every
workload's first-request reads on each kept connection, read-only and without a failure, before the first
request borrows one."""
import collections
import contextlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.asgi_testing import run_asgi_request
from tests.py.test_isolated_postgres_live import (
    _dedicated_database_urls_or_skip,
    _finish_live_startup,
)

# Pool key suffix (workload, then a nested lease's depth) -> connections it keeps.
_WARM_POOLS = {
    ("browse",): 2, ("default",): 2, ("cover-references",): 2, ("cover_inventory",): 2, ("track-references",): 2,
    ("session",): 1, ("save",): 1, ("save", 1): 1, ("browse", 1): 1, ("playback",): 1,
}


def _entry(music_dir, relative, number):
    path = Path(music_dir) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"media fixture")
    return {"path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size, "album": "Warm Album",
            "album_artist": "Owner", "artist": "Owner", "title": f"Song {number}", "track_number": number,
            "disc_number": 1, "duration_seconds": 180, "year": 2026, "edition": "", "album_rating": 0,
            "library_root_id": "warm-main", "library_root_category": "main_library", "exception_type": None}


@pytest.fixture
def warm_app(monkeypatch, tmp_path):
    import config as app_config
    from music_app.services import postgres_connections
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.asgi_testing import create_test_asgi_app

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
    monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
    app = create_test_asgi_app(tmp_path / "app", monkeypatch)
    config = app.state.config
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_url
    music_dir = Path(config["MUSIC_DIR"])
    PostgresLibraryRootSettingsStore(config).save_settings({
        "main_library_roots": [{"id": "warm-main", "path": str(music_dir), "layout_mode": "artist"}],
        "hoarding_library_roots": [], "new_arrivals_roots": []})
    entries = [_entry(music_dir, f"Owner/Warm Album/{number:02d}.flac", number) for number in (1, 2, 3)]
    PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
        {entry["path"]: entry for entry in entries}, "warm-root-identity", 1.0,
        observed_library_root_ids={"warm-main"})
    _finish_live_startup(config)
    postgres_connections.close_pools()
    try:
        yield app, setup_url, runtime_url
    finally:
        postgres_connections.close_pools()
        isolatedPostgres.reset_application_tables(setup_url)


@contextlib.contextmanager
def _statements_by_connection():
    """Every statement each app connection executes, by connection."""
    seen = collections.defaultdict(list)
    original = psycopg.Connection.execute

    def execute(self, query, params=None, *args, **kwargs):
        seen[id(self)].append(query if isinstance(query, str) else repr(query))
        return original(self, query, params, *args, **kwargs)

    psycopg.Connection.execute = execute
    try:
        yield seen
    finally:
        psycopg.Connection.execute = original


def _app_backends(setup_url, runtime_url):
    role = runtime_url.split("//", 1)[1].split("@", 1)[0]
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            "select count(*) as count from pg_stat_activity where usename = %s and datname = current_database()",
            (role,),
        ).fetchone()["count"]


def test_live_twelve_gallery_pages_at_once_all_answer_and_ask_for_no_connection_while_holding_one(
    warm_app, monkeypatch,
):
    from music_app.services import musicbrainz_correction_display, postgres_connections

    app, _setup_url, _runtime_url = warm_app
    held_when_asking = []
    lend = postgres_connections.gallery_addition_connection

    def watched(database_url):
        held_when_asking.append(postgres_connections._held.get(threading.get_ident(), 0))
        return lend(database_url)

    monkeypatch.setattr(musicbrainz_correction_display, "gallery_addition_connection", watched)

    def answer(_number):
        return run_asgi_request(app, "GET", "/view-data", query={"artist": "Owner", "payload_tier": "gallery_summary"})

    with ThreadPoolExecutor(12) as together:
        answers = list(together.map(answer, range(12)))

    assert [status for status, _headers, _body in answers] == [200] * 12
    assert all(b"Warm Album" in body for _status, _headers, body in answers)
    assert held_when_asking == [0] * 12


def test_live_the_start_page_and_home_leave_the_kept_plans_of_every_gallery_connection(warm_app):
    from music_app.services import postgres_connections
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.postgres_first_requests import first_request_warmers

    app, _setup_url, runtime_url = warm_app
    postgres_connections.prewarm_connection_pool(runtime_url, warmers=first_request_warmers(app.state.config))
    pool = postgres_connections._pools[(runtime_url, "browse")]

    def kept():
        # Each connection's kept statements and when their plans were made.
        plans = {}
        for connection in list(pool._pool):
            plans[connection.info.backend_pid] = {
                (row["name"], row["prepare_time"]) for row in connection.execute(
                    "select name, prepare_time from pg_prepared_statements", prepare=False).fetchall()}
            connection.commit()
        return plans

    before = kept()
    assert len(before) == 2 and all(len(plans) >= 3 for plans in before.values()), before
    repository = PostgresLibraryBrowseRepository(app.state.config)
    reads = {
        "start page": lambda: run_asgi_request(app, "GET", "/")[0] == 200,
        "gallery": lambda: run_asgi_request(app, "GET", "/view-data")[0] == 200,
        "Home's totals": repository.build_root_source_totals_payload,
        "artist tree": repository.build_root_sidebar_payload,
    }
    for name, read in reads.items():
        for _connection in before:  # the pool lends each idle connection in turn
            assert read(), name
        after = kept()
        assert all(plans <= after.get(backend, set()) for backend, plans in before.items()), (name, before, after)


def test_live_a_read_that_ends_with_a_rollback_loses_the_kept_plans(warm_app, monkeypatch):
    # The proof that the test above can fail: with the rollback back, the start page's read already empties them.
    from music_app.services import library_browse_postgres

    monkeypatch.setattr(library_browse_postgres, "end_read", lambda connection: connection.rollback())
    with pytest.raises(AssertionError, match="start page"):
        test_live_the_start_page_and_home_leave_the_kept_plans_of_every_gallery_connection(warm_app)


def test_live_warm_up_runs_every_first_request_read_on_each_kept_connection_before_the_first_request(
    warm_app, monkeypatch, caplog,
):
    from music_app.services import postgres_connections
    from music_app.services.album_cover_candidate_snapshots_postgres import _get_for_album_context_sql
    from music_app.services.library_browse_postgres import _cover_state_rows_by_track_paths_sql
    from music_app.services.postgres_first_requests import first_request_warmers

    app, setup_url, runtime_url = warm_app
    config = app.state.config
    monkeypatch.setattr(postgres_connections, "_MAX_IDLE_SECONDS", 0.2)
    caplog.set_level(logging.DEBUG, logger="music_app.services.postgres_first_requests")
    caplog.set_level(logging.WARNING, logger="music_app.services.postgres_connections")

    with _statements_by_connection() as executed:
        postgres_connections.prewarm_connection_pool(runtime_url, warmers=first_request_warmers(config))
        pools = {key: postgres_connections._pools[(runtime_url, *key)] for key in _WARM_POOLS}
        kept = {key: list(pool._pool) for key, pool in pools.items()}

    assert not [record.getMessage() for record in caplog.records], "every warm-up read succeeds read-only"
    listed = {
        "browse": _cover_state_rows_by_track_paths_sql(),
        "default": _get_for_album_context_sql(),
        "cover-references": "select library_id, private_path, kind, reference from library.cover_references",
        "cover_inventory": "from library.local_cover_inventory_contexts",
        "track-references": "from library.track_references",
        # A save's track and file reads; its session lease's connection is never reused, so never warmed.
        "save": "with edited_files as materialized",
    }
    for key, connections in kept.items():
        if key[0] == "session":
            continue  # Checked below: it replaces the connection the warm-up returned in the background.
        assert len(connections) >= _WARM_POOLS[key], key
        if key[0] == "playback":
            continue  # Kept open so a press never pays for connecting; its keyed reads need no warm-up.
        for connection in connections:
            statements = executed[id(connection)]
            assert any(listed[key[0]] in statement for statement in statements), (key, statements)

    # The first request borrows a connection that already ran its reads: the one its lease wraps (owner, 12-09).
    with postgres_connections.pooled_connection(runtime_url, workload="browse") as first_request:
        assert id(first_request._connection) in {id(connection) for connection in kept[("browse",)]}
        # The search statement's kept plan is made: a first search does not wait for it. A text without three
        # letters or digits in a row is planned for itself, so no other plan is kept.
        planned = first_request.execute("select generic_plans, custom_plans from pg_prepared_statements"
                                        " where statement like '%search_candidate_album_ids%'").fetchall()
        assert len(planned) == 1, planned
        assert all(row["generic_plans"] and not row["custom_plans"] for row in planned), planned
        # So are the plans of Album Details' two large statements.
        for part in ("file_mixed_album_folder", "album_decision"):
            planned = first_request.execute("select generic_plans, custom_plans from pg_prepared_statements"
                                            " where strpos(statement, %s) > 0", (part,), prepare=False).fetchall()
            assert [(row["generic_plans"] > 0, row["custom_plans"]) for row in planned] == [(True, 0)], (part, planned)

    # Idle past several idle periods: every warm pool still holds its minimum, and nothing more.
    time.sleep(1.5)
    assert {key: pool.get_stats()["pool_size"] for key, pool in pools.items()} == _WARM_POOLS
    assert _app_backends(setup_url, runtime_url) == sum(_WARM_POOLS.values())
