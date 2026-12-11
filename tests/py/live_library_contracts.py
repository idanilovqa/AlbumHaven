"""Shared setup for route contracts measured on a throwaway Postgres library (audit 2026-12-09).

A route is measured through the real app and its own pooled connections (`counting_library_sql`), on a library
of a given album count, while the in-memory library mirror is populated at the same size with collections that
count every album or file entry a request walks or copies. Use with the `watcher_repair_inventory` fixture.
"""
from __future__ import annotations

from collections.abc import KeysView
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import OperationCounts
from tests.py.test_isolated_postgres_live import _clone_first_album_rows, _finish_live_startup


class CountingAlbums(list):
    """The in-memory album list: walking or copying it counts `candidate_rows`."""

    counts = OperationCounts()

    def __iter__(self):
        for album in super().__iter__():
            self.counts.candidate_rows += 1
            yield album


class CountingFileCache(dict):
    """The in-memory file cache: walking or copying it counts `membership_rows`; a keyed read does not."""

    counts = OperationCounts()

    def __iter__(self):
        for path in super().__iter__():
            self.counts.membership_rows += 1
            yield path

    def keys(self):
        return KeysView(self)

    def items(self):
        return [(path, self[path]) for path in self]

    def values(self):
        return [self[path] for path in self]

    def copy(self):
        return dict(self.items())


def filler_entry(fixture, index: int) -> dict[str, object]:
    artist = f"Artist {index % 1500:04d}"
    entry = fixture.entry(f"{artist}/Album {index:05d}/01.flac", artist=artist, album=f"Album {index:05d}")
    entry["album_artist"] = artist
    return entry


def seed_scaled_library(
    fixture, albums: int, entries: list[dict[str, object]], *, root_settings: dict[str, object] | None = None,
) -> None:
    """A fresh library of `albums` albums: `entries` and one filler album through a scan's save, then filler
    albums cloned from that one's rows (publishing thousands through the save takes minutes). `root_settings`
    replaces the fixture's main and hoard roots."""
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)
    PostgresLibraryRootSettingsStore(fixture.config).save_settings(root_settings or {
        "main_library_roots": [fixture.roots[0]], "hoarding_library_roots": [fixture.roots[1]], "new_arrivals_roots": [],
    })
    own_albums = len({(entry["album_artist"], entry["album"]) for entry in entries if entry.get("album")})
    fillers = albums - own_albums
    assert fillers >= 1, "a scaled library holds at least one filler album"
    fixture.seed(filler_entry(fixture, 0), *entries)
    if fillers > 1:
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            _clone_first_album_rows(connection, fillers)
        _finish_live_startup(fixture.config)
    # Statistics for the library as seeded, as autovacuum keeps them in production: a plan chosen on the
    # statistics of the empty baseline would scan tables an index answers.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("analyze")


def populate_memory_mirror(app, albums: int, counts: OperationCounts) -> None:
    """The in-memory mirror at `albums` albums (as after a scan), counting into `counts`."""
    from music_app.services.library_album_index import publish_library_albums

    album_list = CountingAlbums(
        SimpleNamespace(key=f"memory {index:05d}", tracks=[SimpleNamespace(path=f"/memory/{index:05d}.flac")])
        for index in range(albums)
    )
    file_cache = CountingFileCache({f"/memory/{index:05d}.flac": {"path": f"/memory/{index:05d}.flac"}
                                    for index in range(albums)})
    publish_library_albums(app.state.library_state, album_list)
    app.state.library_state["file_cache"] = file_cache
    album_list.counts = file_cache.counts = counts


def live_app(fixture, root: Path, monkeypatch):
    """The real app, on the fixture's database."""
    import config as app_config
    from tests.py.asgi_testing import create_test_asgi_app

    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    app = create_test_asgi_app(root, monkeypatch)
    app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = fixture.runtime_url
    return app


@contextmanager
def counting_library_sql(monkeypatch, counts: OperationCounts):
    """`counting_postgres`, also naming the statements that read table rows (see `print_scan_breakdown`)."""
    from tests.py import bounded_interactions
    from tests.py.live_route_scans import counting_postgres

    count = bounded_interactions._count_scanned_rows
    by_statement = vars(counts).setdefault("scanned_by_statement", {})

    def named(connection, measured, query, params):
        before = measured.scanned_rows
        count(connection, measured, query, params)
        if measured.scanned_rows > before:
            statement = " ".join(str(bounded_interactions._query_text(query)).split())[:240]
            by_statement[statement] = by_statement.get(statement, 0) + measured.scanned_rows - before

    with monkeypatch.context() as patch, counting_postgres(monkeypatch, counts):
        patch.setattr(bounded_interactions, "_count_scanned_rows", named)
        yield counts


def measure_live_scans(interaction_id: str, run) -> None:
    """Measures `run` at the interaction's registered sizes against its registered `scanned_rows` budget and
    growth (BI-20); each run's reading statements are printed for a failing contract's report."""
    from tests.py.bounded_interactions import measure_scale_pair
    from tests.py.test_library_route_bounded_contracts import _registered

    def printed(size: int) -> OperationCounts:
        counts = run(size)
        print_scan_breakdown(interaction_id, size, counts)
        return counts

    measure_scale_pair(run=printed, **_registered(interaction_id))


def print_scan_breakdown(label: str, cardinality: int, counts: OperationCounts) -> None:
    """The statements that read table rows in one measured run, printed for a failing contract's report."""
    by_statement = vars(counts).get("scanned_by_statement", {})
    print(f"{label} at {cardinality}: sql_statements={counts.sql_statements} scanned_rows={counts.scanned_rows}")
    for statement, rows in sorted(by_statement.items(), key=lambda item: -item[1]):
        print(f"  {rows:>8}  {statement}")
