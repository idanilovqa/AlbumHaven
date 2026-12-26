"""Albums whose saved cover selection uses a file, read by key (migration 0381).

A cover replace or delete must not touch an image that any album's saved selection uses, by path or by file
identity (a hard or symbolic link reaching the same file). library.ordered_cover_sources holds each such album's
source paths, kept in step by a row trigger on library.local_albums. This module reads the albums whose sources
match the touched files, and records the sources' file identities in the background.

A source whose identity is not yet recorded (a new or renamed path, or every source saved before 0381 until the
first pass finishes) is read on every check, so the check never misses an album; the pass keeps that set small.
The exact check still runs in Python (cover_mutation.assert_ordered_sources_untouched) on the albums read here.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from music_app.services.storage_devices import file_identity

_LOGGER = logging.getLogger("music_app")

BATCH_SIZE = 500
BATCH_PAUSE_SECONDS = 0.2
IDLE_SECONDS = 60.0
FAILED_RETRY_SECONDS = 600.0

# Physical files can be represented by more than one library. Do not scope ownership by the bootstrap library or
# lock those other album rows: their source keys, acquired before album locks, coordinate concurrent owners.
# Each arm reads by key: the path key, the file identity, the sources the app cannot place (path key ''), and the
# small table of sources whose identity is not recorded yet. Each album is then read by its id (offset 0 keeps
# that lookup per row; the planner would otherwise scan every album).
_OWNERS_SQL = """
    with matched as (
      select sources.album_id from library.ordered_cover_sources sources
      where sources.path_key = any(array(
        select library.local_path_key(touched.path) from unnest(%(paths)s::text[]) as touched(path)))
      union
      select sources.album_id from library.ordered_cover_sources sources
      where sources.path_key = ''
      union
      select sources.album_id from library.ordered_cover_sources sources
      where sources.file_object_id = any(%(object_ids)s::numeric[])
        and sources.file_volume_id = any(%(volume_ids)s::bigint[])
      union
      select waits.album_id from library.ordered_cover_source_waits waits
    )
    select album.id as album_id, album.cover_path, album.metadata,
           array(select file.private_path from library.local_tracks track
                 join library.local_track_files file on file.track_id = track.id
                 where track.album_id = album.id and track.library_id = album.library_id) as track_paths
    from matched
    cross join lateral (
      select keyed.id, keyed.library_id, keyed.cover_path, keyed.metadata from library.local_albums keyed
      where keyed.id = matched.album_id offset 0
    ) as album
    where jsonb_typeof(album.metadata) = 'object'
      and album.metadata ? 'selected_covers'
"""

_BACKLOG_SQL = "select count(*) as total from library.ordered_cover_source_waits"

_BATCH_SQL = """
    select album_id, source_path from library.ordered_cover_source_waits
    order by album_id, source_path
    limit %(limit)s
"""

# One statement per batch: store each identity and end its wait. A source the trigger removed meanwhile is gone
# with its wait; one it added again waits for the next batch.
_WRITE_SQL = """
    with checked as (
      select * from unnest(%(album_ids)s::bigint[], %(paths)s::text[], %(volume_ids)s::bigint[],
                           %(object_ids)s::numeric[]) as checked(album_id, source_path, volume_id, object_id)
    ), stored as (
      update library.ordered_cover_sources sources
      set file_volume_id = checked.volume_id, file_object_id = checked.object_id
      from checked
      where sources.album_id = checked.album_id and sources.source_path = checked.source_path
    )
    delete from library.ordered_cover_source_waits waits
    using checked
    where waits.album_id = checked.album_id and waits.source_path = checked.source_path
"""


def _value(row: object, key: str) -> Any:
    return row[key] if isinstance(row, Mapping) else getattr(row, key)


def _identity(path: str) -> tuple[int, int] | None:
    """The file's stored identity, or None: missing, unplaceable ('') or on a volume without file IDs."""
    if not path:
        return None
    try:
        return file_identity(path, os.stat(path))
    except OSError:
        return None


def load_source_owners(connection: Any, affected_paths: Iterable[Path]) -> list[Mapping[str, object]]:
    """The albums with a saved selection whose sources may be the touched files, for the exact check."""
    paths: set[str] = set()
    volume_ids: list[int] = []
    object_ids: list[str] = []
    for path in affected_paths:
        absolute = Path(os.path.abspath(path))
        # Like cover_source_keys: the lexical path, its resolved target, and the file's identity.
        paths.update((str(absolute), str(absolute.resolve(strict=False))))
        identity = _identity(str(absolute))
        if identity is not None:
            volume_ids.append(int(identity[0]))
            object_ids.append(str(int(identity[1])))
    return connection.execute(_OWNERS_SQL, {
        "paths": sorted(paths), "volume_ids": volume_ids, "object_ids": object_ids,
    }).fetchall()


def backlog(connection: Any) -> int:
    return int(_value(connection.execute(_BACKLOG_SQL).fetchone(), "total") or 0)


def record_batch(connection: Any, *, limit: int = BATCH_SIZE) -> int:
    """Stat one batch of sources without a recorded identity and store what was found; the rows checked."""
    rows = connection.execute(_BATCH_SQL, {"limit": int(limit)}).fetchall()
    if not rows:
        return 0
    album_ids, paths, volume_ids, object_ids = [], [], [], []
    for row in rows:
        path = str(_value(row, "source_path"))
        identity = _identity(path)
        album_ids.append(int(_value(row, "album_id")))
        paths.append(path)
        volume_ids.append(int(identity[0]) if identity else None)
        object_ids.append(str(int(identity[1])) if identity else None)
    connection.execute(_WRITE_SQL, {
        "album_ids": album_ids, "paths": paths, "volume_ids": volume_ids, "object_ids": object_ids,
    })
    connection.commit()
    return len(rows)


def progress_fields(checked: int = 0, total: int = 0) -> dict[str, object]:
    """The Library status fields: the line shows only while a pass runs."""
    running = total > 0
    return {
        "cover_identity_in_progress": running,
        "cover_identity_checked": min(checked, total) if running else 0,
        "cover_identity_total": total if running else 0,
    }


class OrderedCoverSourceIdentityOwner:
    """Records the identities of saved-selection sources in the background, batch by batch.

    The first pass after 0381 records every saved source once, with its Library status line. Afterwards each
    wake reads the backlog by its partial index and records only the sources added or renamed since.
    """

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        progress: Callable[[dict[str, object]], None],
        connect: Callable[[], Any] | None = None,
        logger: logging.Logger | None = None,
    ):
        self._config = config
        self._progress = progress
        self._connect = connect
        self._logger = logger or _LOGGER
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _connection(self) -> Any:
        if self._connect is not None:
            return self._connect()
        from music_app.services.postgres_connections import leased_connection

        # A background-pool lease for one pass, never a request connection.
        return leased_connection(str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""), workload="background")

    def run_pass(self, connection: Any) -> None:
        """Record the current backlog in batches, showing progress, until none is left or the owner stops."""
        total = backlog(connection)
        connection.commit()
        checked = 0
        try:
            while total and not self._stop.is_set():
                self._progress(progress_fields(checked, total))
                done = record_batch(connection)
                if not done:
                    return
                checked += done
                total = max(total, checked)
                self._stop.wait(BATCH_PAUSE_SECONDS)
        finally:
            self._progress(progress_fields())

    def _run(self) -> None:
        wait = 0.0
        while not self._stop.wait(wait):
            try:
                # Leased per pass and returned before the idle wait: the job platform shares this pool.
                with self._connection() as connection:
                    try:
                        self.run_pass(connection)
                        wait = IDLE_SECONDS
                    except Exception:
                        connection.rollback()
                        self._logger.exception("Cover source identities were not recorded; retrying later.")
                        wait = FAILED_RETRY_SECONDS
            except Exception:
                # At start too: a database that was down then is retried, and each failure is logged.
                self._logger.exception("Cover source identities could not lease a connection; retrying later.")
                wait = FAILED_RETRY_SECONDS

    def start(self) -> None:
        if self._config.get("SHARED_LIBRARY_BROWSE_ONLY") or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="albumhaven-cover-source-identity", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 30.0) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout)


# Worker mode: the pass runs in the worker (covers lane) and its Library status line is announced to web.
PROGRESS_ANNOUNCEMENT = "cover_identity_progress"
_PROGRESS_FIELDS = tuple(progress_fields())


def hosted_identity_owner(runner) -> OrderedCoverSourceIdentityOwner:
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, announce_to_web, database_url

    def announce(fields: dict[str, object]) -> None:
        try:
            with leased_connection(database_url(runner.config), workload=DATABASE_WORKLOAD) as connection:
                announce_to_web(connection, PROGRESS_ANNOUNCEMENT, fields=fields)
                connection.commit()
        except Exception:
            runner.logger.warning("The cover source identity progress could not be announced to web.", exc_info=True)

    return OrderedCoverSourceIdentityOwner(runner.config, progress=announce, logger=runner.logger)


def web_announcements(library_state: dict[str, object]) -> dict[str, Callable[[Mapping[str, object]], None]]:
    def progress(message: Mapping[str, object]) -> None:
        fields = message.get("fields")
        if isinstance(fields, Mapping):
            library_state.update({name: fields[name] for name in _PROGRESS_FIELDS if name in fields})

    return {PROGRESS_ANNOUNCEMENT: progress}
