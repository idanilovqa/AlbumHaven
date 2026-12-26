"""A full rescan reads the stored file list in pages, and a page costs its own rows, not the library's.

Real Postgres: whether a page is read through the path's index is the planner's choice.
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest

from music_app.services import scan_cache_persistence
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

PAGE_ROWS = 100


class _CountingPages:
    """The read's own connection; notes the file and track rows each page statement reads."""

    def __init__(self, connection, pages):
        self._connection, self._pages = connection, pages

    def _rows_read(self) -> dict[str, int]:
        return {row["relname"]: row["rows"] for row in self._connection.execute(
            "select relname, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as rows from pg_stat_xact_user_tables"
            " where relid in ('library.local_track_files'::regclass, 'library.local_tracks'::regclass)").fetchall()}

    def execute(self, sql, params=None):
        if "private_path > %(after)s" not in str(sql):
            return self._connection.execute(sql, params)
        before = self._rows_read()
        cursor = self._connection.execute(sql, params)
        self._pages.append({table: rows - before[table] for table, rows in self._rows_read().items()})
        return cursor

    def __getattr__(self, name):
        return getattr(self._connection, name)


@pytest.mark.parametrize("analysed", [False, True], ids=["as-seeded", "analysed"])
@pytest.mark.parametrize("files", [400, 1600])
def test_live_a_page_of_the_stored_files_reads_its_own_rows_at_two_library_sizes(
    watcher_repair_inventory, monkeypatch, files, analysed,  # noqa: F811
):
    from music_app.services.library_roots import library_root_cache_identity

    fixture = watcher_repair_inventory
    entries = [fixture.entry(f"Owner/Album {index // 20:03d}/{index % 20 + 1:02d}.flac", album=f"Album {index // 20:03d}")
               for index in range(files)]
    fixture.seed(*entries)
    identity = library_root_cache_identity(fixture.config)
    fixture.adapter.save_snapshot({item["path"]: item for item in entries}, identity, 1.0,
                                  observed_library_root_ids={root["id"] for root in fixture.roots})
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # Files the read leaves out stand in the middle of its walk.
        left_out = {row["private_path"] for row in connection.execute(
            "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true')"
            " where private_path = any(%s) returning private_path",
            ([entries[index]["path"] for index in range(90, 110)],)).fetchall()}
    assert len(left_out) == 20
    if analysed:
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.commit()
            connection.autocommit = True
            connection.execute("vacuum (analyze) library.local_track_files")

    pages: list[dict[str, int]] = []

    @contextmanager
    def connect(url):
        with isolatedPostgres._connect(url) as connection:
            # A parallel worker's reads are not in this transaction's own numbers.
            connection.execute("set max_parallel_workers_per_gather = 0")
            connection.commit()
            yield _CountingPages(connection, pages)

    monkeypatch.setattr(scan_cache_persistence, "_SNAPSHOT_PAGE_ROWS", PAGE_ROWS)
    stored = scan_cache_persistence.PostgresScanCacheAdapter(fixture.config, connect=connect).load_snapshot_strict(identity)[0]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        in_order = [row["private_path"] for row in connection.execute(
            "select private_path from library.local_track_files order by private_path").fetchall()]
    assert list(stored) == [path for path in in_order if path not in left_out], "every file once, in path order"
    assert len(pages) == files // PAGE_ROWS + 1
    # A file is met in the walk and read once by its id; its track is read once. The few rows more are the
    # planner's own: it looks at the ends of the path's index to price the walk.
    planner_rows = 10
    assert max(page["local_track_files"] for page in pages) <= 2 * PAGE_ROWS + planner_rows, pages
    assert max(page["local_tracks"] for page in pages) <= PAGE_ROWS + planner_rows, pages
