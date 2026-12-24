"""Real-Postgres route measurements (BI-20, audit 2026-12-09).

A route that reaches SQL on a library table proves, on a real database, how many table rows Postgres read to
answer it: every connection the route takes, from the shared pool or opened directly, is counted with
`CountingConnection(..., scan_rows=True)` while the request runs.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import fields

from tests.py.bounded_interactions import CountingConnection, OperationCounts


class _ScanCountingConnection(CountingConnection):
    """Also forwards attribute writes (`connection.autocommit = True`) to the real connection."""

    def __setattr__(self, name: str, value) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._connection, name, value)



@contextmanager
def counting_postgres(monkeypatch, counts: OperationCounts):
    """Counts statements, rows and scanned table rows on every Postgres connection used inside the block.

    `counts` holds what the block itself ran. The gallery projection work it queues (the journaled relation
    drain and the full refresh, each its own entry) is held until the block ends and queued then, so none of its
    statements land in `counts` however the threads are timed. Before, the drain raced the request and part of
    it was counted, a few rows more or fewer on each run. Other work on the cache-write executor still runs:
    a save's finalize waits on its own cache write there, and that write is the route's.
    """
    import psycopg

    from music_app.services import gallery_projection_postgres, postgres_connections

    lease, connect = postgres_connections._lease_connection, psycopg.connect
    window = OperationCounts()

    @contextmanager
    def counted_lease(*args, **kwargs):
        with lease(*args, **kwargs) as connection:
            yield _ScanCountingConnection(connection, window, scan_rows=True)

    def counted_connect(*args, **kwargs):
        return _ScanCountingConnection(connect(*args, **kwargs), window, scan_rows=True)

    queue, held = gallery_projection_postgres._queue, []

    def held_queue(*args, **kwargs):
        held.append((args, kwargs))  # None is what _queue answers when the slot is already taken

    try:
        with monkeypatch.context() as patch:
            patch.setattr(postgres_connections, "_lease_connection", counted_lease)
            patch.setattr(psycopg, "connect", counted_connect)
            patch.setattr(gallery_projection_postgres, "_queue", held_queue)
            yield counts
    finally:
        for field in fields(OperationCounts):
            counts.count(field.name, getattr(window, field.name))
        for record in ("scanned_by_statement", "plan_by_statement", "sequential_scans"):
            counts.__dict__.setdefault(record, []).extend(getattr(window, record, ()))
        tables = counts.__dict__.setdefault("scanned_by_table", {})
        for table, read in getattr(window, "scanned_by_table", {}).items():
            tables[table] = tables.get(table, 0) + read
        for args, kwargs in held:
            queue(*args, **kwargs)


def settle_background_writes(*, rounds: int = 5) -> None:
    """Waits until the work a request queued on the cache-write executor, the journaled relation drain and the
    follow-ups it queues, has finished, so it cannot run into the next measurement."""
    from music_app.services import gallery_projection_postgres
    from music_app.services.cache import _CACHE_WRITE_EXECUTOR

    for _ in range(rounds):
        _CACHE_WRITE_EXECUTOR.submit(lambda: None).result(timeout=120)
        with gallery_projection_postgres._PENDING_LOCK:
            if not gallery_projection_postgres._PENDING:
                return
    raise AssertionError(f"queued gallery projection work did not settle: {sorted(gallery_projection_postgres._PENDING)}")


def live_asgi_app(fixture, tmp_path, monkeypatch):
    """The app in-process on the fixture's migrated library, as the fixture's owner."""
    import config

    from tests.py.asgi_testing import create_test_asgi_app

    # The database is known before the app is built, so the services it wires at build time use it too.
    database_url = str(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"])
    monkeypatch.setattr(config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", database_url)
    # Its own folder: the test app's default `music` folder would share the fixture's `Music` root on a
    # case-insensitive disk, and resolved paths would no longer match the stored ones.
    asgi_app = create_test_asgi_app(tmp_path / "app", monkeypatch)
    image_extensions = asgi_app.state.config["IMAGE_EXTENSIONS"]
    asgi_app.state.config.update(fixture.config)
    asgi_app.state.config["IMAGE_EXTENSIONS"] = image_extensions
    asgi_app.state.auth_policy_config = {**asgi_app.state.auth_policy_config, "ALBUM_HAVEN_APP_DATABASE_URL": database_url}
    actor = fixture.actor
    asgi_app.state.media_host_library_id = actor.current_library_id
    asgi_app.state.current_actor_resolver = type("Resolver", (), {"resolve": lambda _self, _token: actor})()
    return asgi_app


def add_filler_tracks(fixture, total_tracks: int) -> None:
    """Grows the library to `total_tracks` tracks, each with one file, in filler albums of 16 tracks.

    Spreading the tracks over albums keeps the per-album change journal from rewriting one row per track.
    """
    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        added = insert_filler_tracks(connection, fixture, total_tracks)
    if added:
        isolatedPostgres.settle_maintenance(fixture.setup_url)


def insert_filler_tracks(connection, fixture, total_tracks: int, *, skip_repeated_marks: bool = True) -> int:
    """`add_filler_tracks`' rows, written on `connection` in its open transaction; returns the tracks added.

    One statement inserts the filler albums, their tracks and the tracks' files. Each album's own insert journals
    it, so the marks of that album by its tracks and files repeat it in the same transaction, and a track of a
    titled album is never loose: the same row triggers a clone skips (`_REPEATED_CLONE_MARKS`) are skipped here,
    each re-enabled in the transaction that disabled it. With them on, the 160,000-track seed's one statement
    was still running 60 s into the playlist contract's 281 s (PR Gates 51516459140).
    `skip_repeated_marks=False` leaves them on: tests/py/test_filler_seed_identity_postgres.py proves that both
    ways leave every table the same rows.
    """
    from tests.py.test_isolated_postgres_live import _REPEATED_CLONE_MARKS

    album = connection.execute(
        "select a.library_id, a.artist_id, (select count(*) from library.local_tracks t "
        "where t.library_id = a.library_id) as tracks from library.local_albums a order by a.id limit 1"
    ).fetchone()
    missing = total_tracks - int(album["tracks"])
    if missing <= 0:
        return 0
    first = int(album["tracks"]) + 1
    skipped = [(table, trigger) for table, triggers in _REPEATED_CLONE_MARKS.items() for trigger in triggers
               ] if skip_repeated_marks else []
    with connection.transaction():
        for table, trigger in skipped:
            connection.execute(f"alter table library.{table} disable trigger {trigger}")
        connection.execute(
            """
            with numbers as (
              select n, (n - %(first)s) / 16 as album_number
              from generate_series(%(first)s, %(first)s + %(missing)s - 1) as n
            ), albums as (
              insert into library.local_albums (library_id, artist_id, album_key, title)
              select distinct %(library_id)s, %(artist_id)s::bigint,
                'filler-album-' || %(first)s || '-' || album_number, 'Filler Album ' || %(first)s || '-' || album_number
              from numbers
              returning id, album_key
            ), filler as (
              insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number)
              select %(library_id)s, albums.id, %(artist_id)s, 'filler-track-' || n, 'Filler ' || n, 1
              from numbers join albums on albums.album_key = 'filler-album-' || %(first)s || '-' || numbers.album_number
              returning id, track_key
            )
            insert into library.local_track_files (track_id, private_path, relative_path)
            select id, %(root)s || '/Filler/' || track_key || '.flac', 'Filler/' || track_key || '.flac' from filler
            """,
            {"library_id": album["library_id"], "artist_id": album["artist_id"],
             "missing": missing, "first": first, "root": fixture.roots[0]["path"]},
        )
        for table, trigger in skipped:
            connection.execute(f"alter table library.{table} enable trigger {trigger}")
    return missing
