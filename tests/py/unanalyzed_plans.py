"""Whole-library reads measured on a freshly written library, before any planner statistics.

A first import, a deploy or a full rebuild runs whole-library reads before autovacuum has analyzed the new rows.
Their plans then rest on default estimates (one row for a materialized result), so a read's shape must make its
work grow with the library whatever the planner believes. ``node_work`` counts that work as the rows every plan
node produced over all its loops, the ones its filters removed included (EXPLAIN ANALYZE); ``assert_linear``
compares it at two sizes with statistics proven absent.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

TABLES = ("local_track_files", "local_tracks", "local_albums", "local_artists", "local_album_featured_artists",
          "non_album_track_marks")
_REMOVED = ("Rows Removed by Filter", "Rows Removed by Join Filter", "Rows Removed by Index Recheck")
_BULK_SAVE_ANALYZE = "library.analyze_bulk_scan_save_tables()"


def _run(setup_url, statement):
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(statement)


def statistics_rows(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            "select count(*) as n from pg_stats where schemaname = 'library' and tablename = any(%s)",
            (list(TABLES),),
        ).fetchone()["n"]


def node_work(plan):
    """Each plan node's rows over all its loops, the ones it kept and the ones its filters removed: a nested loop
    that rescans an unindexed result multiplies here even when its filter keeps nothing."""
    work, stack = [], [plan]
    while stack:
        node = stack.pop()
        loops = node.get("Actual Loops", 1)
        rows = (node.get("Actual Rows", 0) + sum(node.get(key, 0) for key in _REMOVED)) * loops
        name = " ".join(str(part) for part in (
            node["Node Type"], node.get("CTE Name") or node.get("Relation Name") or "", node.get("Alias") or "")
            if part)
        work.append((rows, name))
        stack.extend(node.get("Plans", ()))
    return work


def measured_read(runtime_url, sql, params, settings=()):
    """The read's node work and its rows, on the app's runtime role with the caller's session ``settings``."""
    with isolatedPostgres._connect(runtime_url) as connection:
        for setting in settings:
            connection.execute(setting)
        (plan,) = connection.execute("explain (analyze, format json) " + sql, params).fetchone().values()
        rows = connection.execute(sql, params).fetchall()
    return node_work(plan[0]["Plan"]), rows


def assert_linear(measured):
    """Linear work grows by the size ratio; a join of two unindexed results grows by its square."""
    (small_size, small), (large_size, large) = sorted(measured.items())
    small_rows, large_rows = (sum(rows for rows, _name in work) for work in (small, large))
    growth = large_size / small_size
    largest = {size: sorted(work, reverse=True)[:3] for size, work in measured.items()}
    assert large_rows <= small_rows * growth * 1.5, {
        "rows": {small_size: small_rows, large_size: large_rows}, "largest nodes": largest}


@pytest.fixture
def unanalyzed_library(monkeypatch, tmp_path):
    """``seed(entries_for, after=None)``: an empty database with autovacuum off on TABLES, then the scan snapshot
    of ``entries_for(music_dir)`` and ``after(setup_connection)``. Yields ``(seed, setup_url, runtime_url)``."""
    import config as app_config
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.asgi_testing import create_test_asgi_app

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    seeded = []

    def seed(entries_for, after=None):
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            for table in TABLES:
                # Nothing may analyze the new rows before the plan is read.
                connection.execute(f"alter table library.{table} set (autovacuum_enabled = false)")
            connection.commit()
        monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        seeded.append(None)
        app = create_test_asgi_app(tmp_path / f"app-{len(seeded)}", monkeypatch)
        config = app.state.config
        config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_url
        music_dir = Path(config["MUSIC_DIR"])
        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [{"id": "intents-main", "path": str(music_dir), "layout_mode": "artist"}],
            "hoarding_library_roots": [], "new_arrivals_roots": []})
        # A bulk save analyzes its tables through this function (0486). Without it the save writes the same rows and
        # leaves them never analyzed, as a server does where the function is missing.
        _run(setup_url, f"alter function {_BULK_SAVE_ANALYZE} rename to analyze_bulk_scan_save_tables_away")
        try:
            PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
                entries_for(music_dir), "unanalyzed-plans", 1.0, observed_library_root_ids={"intents-main"})
        finally:
            _run(setup_url, "alter function library.analyze_bulk_scan_save_tables_away() "
                            "rename to analyze_bulk_scan_save_tables")
        if after is not None:
            with isolatedPostgres._connect(setup_url) as connection:
                after(connection)
                connection.commit()

    try:
        yield seed, setup_url, runtime_url
    finally:
        with isolatedPostgres._connect(setup_url) as connection:
            for table in TABLES:
                connection.execute(f"alter table library.{table} reset (autovacuum_enabled)")
            connection.commit()
        isolatedPostgres.reset_application_tables(setup_url)
