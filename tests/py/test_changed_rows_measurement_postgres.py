"""Trial only, never merged: what 0904 changes for a publication, a marked folder and a save of one song."""
from __future__ import annotations

import re
import statistics
from pathlib import Path
from time import perf_counter

import pytest

from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

SONGS = 40_000
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
SOURCES = {
    "capture_relation_file_updates": "0321_mark_track_file_updates_per_statement.sql",
    "capture_loose_track_file_updates": "0321_mark_track_file_updates_per_statement.sql",
    "sync_track_file_text_correction_updates": "0321_mark_track_file_updates_per_statement.sql",
    "mark_file_identity_alias_albums": "0360_create_library_double_index_records.sql",
}


class OneSession:
    """Lends one open connection again and again, as the app's pool does: a block ends its transaction only."""

    def __init__(self, url):
        self.connection = isolatedPostgres._connect(url)

    def __call__(self, *_args, **_kwargs):
        return self

    def __enter__(self):
        return self.connection

    def __exit__(self, kind, _error, _trace):
        self.connection.rollback() if kind else self.connection.commit()


def _entries(root, changed=0, version=0, added=0):
    entries = {}
    for number in range(SONGS + 10 * added):
        album = number // 10
        path = str(Path(root) / f"Band {album // 10:04d}" / f"Album {album:05d}" / f"{number % 10 + 1:02d}.flac")
        entries[path] = {
            "path": path, "mtime": 1_700_000_000.0 + (version if number < changed else 0), "size": 1000,
            "album": f"Album {album:05d}", "album_artist": f"Band {album // 10:04d}",
            "artist": f"Band {album // 10:04d}", "title": f"Song {number:05d}", "track_number": number % 10 + 1,
            "disc_number": 1, "duration_seconds": 60, "year": 2020, "edition": "", "album_rating": 0,
            "library_root_id": "repair-main", "library_root_category": "main_library", "exception_type": None}
    return entries


def test_measure(watcher_repair_inventory, capsys):  # noqa: F811
    fixture = watcher_repair_inventory

    def say(text):
        with capsys.disabled():
            print(f"[changed-rows] {text}", flush=True)

    root = fixture.roots[0]["path"]
    started = perf_counter()
    fixture.adapter.save_snapshot(_entries(root), "watcher-repair", 1.0,
                                  observed_library_root_ids={item["id"] for item in fixture.roots})
    from tests.py.test_isolated_postgres_live import _finish_live_startup
    _finish_live_startup(fixture.config)
    say(f"library of {SONGS} songs ready in {perf_counter() - started:.0f} s")
    definitions = {"after": [], "before": []}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.autocommit = True
        connection.execute("analyze")
        for name, source in SOURCES.items():
            definitions["after"].append(connection.execute(
                "select pg_get_functiondef(%s::regprocedure) as text", (f"library.{name}()",)).fetchone()["text"])
            definitions["before"].append(re.search(
                rf"create or replace function library\.{name}\(\).*?\nend \$\$;",
                (MIGRATIONS / source).read_text(encoding="utf-8"), re.S).group(0))

    def install(state):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            for text in definitions[state]:
                connection.execute(text)
            connection.commit()

    version = added = 0

    def publish(session, entries, paths=None):
        adapter = persistence.PostgresScanCacheAdapter(fixture.config, connect=session)
        begun = perf_counter()
        adapter.save_snapshot(entries, "watcher-repair", 2.0, publish_paths=paths,
                              observed_library_root_ids={item["id"] for item in fixture.roots})
        return perf_counter() - begun

    def publication(state, changed, first):
        nonlocal version, added
        install(state)
        session = OneSession(fixture.runtime_url)
        try:
            began = "in a new session"
            if first == "one song":
                version += 1
                entries = _entries(root, 1, version, added)
                one = publish(session, entries, {next(iter(entries))})
                began = f"after one changed song ({one:.2f} s)"
            elif first == "new album":
                # Its files are inserted: the update triggers fire with no row.
                added += 1
                entries = _entries(root, 0, 0, added)
                one = publish(session, entries, set(list(entries)[-10:]))
                began = f"after one new album ({one:.2f} s)"
            version += 1
            seconds = publish(session, _entries(root, changed, version, added))
        finally:
            session.connection.close()
        say(f"publication changed={changed} {began} {state}: {seconds:.2f} s")

    # A removed folder: the one statement the watcher marks all its files with, rolled back each time.
    for state in ("before", "after", "before", "after"):
        install(state)
        for count in (10, 30, 100, 300, 1000, 3000):
            with isolatedPostgres._connect(fixture.runtime_url) as connection:
                ids = [row["id"] for row in connection.execute(
                    "select id from library.local_track_files order by id limit %s", (count,)).fetchall()]

                def mark(chosen):
                    begun = perf_counter()
                    connection.execute(persistence._mark_missing_track_files_sql(), {
                        "ids": chosen, "reasons": ["deleted"] * len(chosen), "source": persistence._SOURCE,
                        "published_at": None}).fetchall()
                    return (perf_counter() - begun) * 1000

                fresh = mark(ids)
                connection.rollback()
            with isolatedPostgres._connect(fixture.runtime_url) as connection:
                mark(ids[:1])
                connection.rollback()
                after_one = mark(ids)
                connection.rollback()
            with isolatedPostgres._connect(fixture.runtime_url) as connection:
                mark([-1])
                after_none = mark(ids)
                connection.rollback()
            say(f"mark files={count} {state}: new session {fresh:.0f} ms, after one file {after_one:.0f} ms, "
                f"after no file {after_none:.0f} ms")

    # One song: the same statement for one file, 200 times in one session.
    for state in ("before", "after", "before", "after"):
        install(state)
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            chosen = [row["id"] for row in connection.execute(
                "select id from library.local_track_files order by id limit 201").fetchall()]
            times = []
            for file_id in chosen:
                begun = perf_counter()
                connection.execute(persistence._mark_missing_track_files_sql(), {
                    "ids": [file_id], "reasons": ["deleted"], "source": persistence._SOURCE,
                    "published_at": None}).fetchall()
                times.append((perf_counter() - begun) * 1000)
                connection.rollback()
        say(f"one file {state}: first {times[0]:.1f} ms, then median {statistics.median(times[1:]):.2f} ms, "
            f"slowest {max(times[1:]):.2f} ms")

    for first in ("one song", "new album"):
        for state in ("before", "after", "before", "after"):
            publication(state, 3000, first)
    for state in ("before", "after"):
        publication(state, 3000, None)
    for state in ("after", "before"):
        publication(state, SONGS, "new album")
