"""The one-time backfill of stored file identities (design 2026-12-08, migration 0358).

New and changed files get their identity from the scan's own metadata read. Files indexed before 0358 have none:
this pass stats each of them once, in primary-key batches from a saved cursor, and writes the (volume, object)
pair of every batch in one statement. A file whose size or modification time differs from what is stored is
skipped: the watcher re-reads it, and that read stores its identity. A file on a volume without persistent file
IDs is checked and keeps a null identity (it locks on its path).

The pass runs in the background after start-up (FileIdentityBackfillOwner), yields while a library scan runs,
commits its cursor and counts per batch, and stops for good at its completion marker (completed_at). It never
runs on a request, on start-up's critical path or as a deploy step. Its progress is the Library status line
"Recording file identities". The identity columns feed no projection, so its writes mark nothing.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Mapping
from typing import Any

from music_app.services.storage_devices import file_identity

_LOGGER = logging.getLogger("music_app")

BATCH_SIZE = 500
BATCH_PAUSE_SECONDS = 0.2
SCAN_WAIT_SECONDS = 30.0
FAILED_RETRY_SECONDS = 600.0

_LIBRARY_SQL = """
    select libraries.id
    from app.bootstrap_owners owners
    join library.libraries libraries
      on libraries.owner_account_id = owners.account_id
     and libraries.name = 'Local Library'
     and libraries.library_kind = 'local'
    where owners.owner_key = 'local-bootstrap-owner'
    limit 1
"""

_STATE_SQL = """
    select status, after_track_file_id, checked, identified, total
    from library.file_identity_backfill_state
    where library_id = %(library_id)s
"""

# The published files without an identity, by primary key from the cursor.
_FILES_FROM = """
    from library.local_track_files files
    where files.scan_cache_stale is false
      and files.file_object_id is null
"""

_TOTAL_SQL = "select count(*) as total" + _FILES_FROM

_BATCH_SQL = """
    select files.id, files.private_path, files.file_size_bytes,
      extract(epoch from files.modified_at)::double precision as modified_at_epoch
""" + _FILES_FROM + """
      and files.id > %(after)s
    order by files.id
    limit %(limit)s
"""

# One statement per batch. A row the scan re-read meanwhile (a new modification time, or an identity already
# stored) is left as the scan wrote it.
_WRITE_SQL = """
    update library.local_track_files files
    set file_volume_id = checked.volume_id,
        file_object_id = checked.object_id,
        file_identity_checked_at = now()
    from unnest(%(ids)s::bigint[], %(volume_ids)s::bigint[], %(object_ids)s::numeric[], %(epochs)s::float8[])
      as checked(id, volume_id, object_id, modified_at_epoch)
    where files.id = checked.id
      and files.file_object_id is null
      and extract(epoch from files.modified_at)::double precision = checked.modified_at_epoch
"""

_START_SQL = """
    insert into library.file_identity_backfill_state (library_id, status, total)
    values (%(library_id)s, 'running', %(total)s)
    on conflict (library_id) do nothing
"""

_ADVANCE_SQL = """
    update library.file_identity_backfill_state
    set after_track_file_id = %(after)s,
        checked = checked + %(checked)s,
        identified = identified + %(identified)s,
        status = 'running', error = null, updated_at = now()
    where library_id = %(library_id)s and status <> 'completed'
"""

_COMPLETE_SQL = """
    update library.file_identity_backfill_state
    set status = 'completed', completed_at = now(), error = null, updated_at = now()
    where library_id = %(library_id)s and status <> 'completed'
"""

_FAIL_SQL = """
    update library.file_identity_backfill_state
    set status = 'failed', error = %(error)s, updated_at = now()
    where library_id = %(library_id)s and status <> 'completed'
"""


def _value(row: object, key: str) -> Any:
    return row[key] if isinstance(row, Mapping) else getattr(row, key)


def check_file(row: Mapping[str, object]) -> tuple[int, int] | None | bool:
    """The file's identity; None when its volume keeps no file IDs; False when it is skipped.

    Skipped: gone, unreadable, or changed on disk since it was stored (the watcher re-reads it).
    """
    path = str(_value(row, "private_path"))
    try:
        stat = os.stat(path)
    except OSError:
        return False
    stored_size = _value(row, "file_size_bytes")
    stored_mtime = _value(row, "modified_at_epoch")
    if stored_size is None or int(stored_size) != stat.st_size or stored_mtime is None \
            or abs(float(stored_mtime) - stat.st_mtime) > 0.001:
        return False
    return file_identity(path, stat)


def progress_fields(state: Mapping[str, object] | None) -> dict[str, object]:
    """The Library status fields of a state row: the line shows only while the pass runs."""
    running = bool(state) and str(_value(state, "status")) in ("running", "failed")
    return {
        "file_identity_backfill_in_progress": running,
        "file_identity_backfill_checked": int(_value(state, "checked") or 0) if running else 0,
        "file_identity_backfill_total": int(_value(state, "total") or 0) if running else 0,
    }


def library_id(connection: Any) -> int | None:
    row = connection.execute(_LIBRARY_SQL).fetchone()
    return int(_value(row, "id")) if row is not None else None


def read_state(connection: Any, selected_library_id: int) -> Mapping[str, object] | None:
    return connection.execute(_STATE_SQL, {"library_id": selected_library_id}).fetchone()


def start(connection: Any, selected_library_id: int) -> Mapping[str, object] | None:
    """The pass's state row, created with its total the first time; None once completed."""
    state = read_state(connection, selected_library_id)
    if state is None:
        total = int(_value(connection.execute(_TOTAL_SQL).fetchone(), "total") or 0)
        connection.execute(_START_SQL, {"library_id": selected_library_id, "total": total})
        connection.commit()
        state = read_state(connection, selected_library_id)
    if state is None or str(_value(state, "status")) == "completed":
        return None
    return state


def run_batch(
    connection: Any,
    selected_library_id: int,
    state: Mapping[str, object],
    *,
    check: Callable[[Mapping[str, object]], tuple[int, int] | None | bool] = check_file,
    limit: int = BATCH_SIZE,
) -> bool:
    """Stat one batch from the cursor and store the identities found; True when the pass is complete."""
    rows = connection.execute(
        _BATCH_SQL, {"after": int(_value(state, "after_track_file_id") or 0), "limit": int(limit)},
    ).fetchall()
    if not rows:
        connection.execute(_COMPLETE_SQL, {"library_id": selected_library_id})
        connection.commit()
        return True
    ids: list[int] = []
    volume_ids: list[int] = []
    object_ids: list[str] = []
    epochs: list[float] = []
    for row in rows:
        identity = check(row)
        if not identity:
            continue  # skipped, or a volume without persistent file IDs: stays null, locks on its path
        ids.append(int(_value(row, "id")))
        volume_ids.append(int(identity[0]))
        object_ids.append(str(int(identity[1])))
        epochs.append(float(_value(row, "modified_at_epoch")))
    identified = 0
    if ids:
        identified = connection.execute(
            _WRITE_SQL, {"ids": ids, "volume_ids": volume_ids, "object_ids": object_ids, "epochs": epochs},
        ).rowcount
    connection.execute(_ADVANCE_SQL, {
        "library_id": selected_library_id, "after": max(int(_value(row, "id")) for row in rows),
        "checked": len(rows), "identified": max(int(identified or 0), 0),
    })
    connection.commit()
    return False


class FileIdentityBackfillOwner:
    """The background owner of the one-time pass: batches until the completion marker, then stops for good."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        scan_running: Callable[[], bool],
        progress: Callable[[dict[str, object]], None],
        connect: Callable[[], Any] | None = None,
        logger: logging.Logger | None = None,
    ):
        self._config = config
        self._scan_running = scan_running
        self._progress = progress
        self._connect = connect
        self._logger = logger or _LOGGER
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _connection(self) -> Any:
        if self._connect is not None:
            return self._connect()
        from music_app.services.postgres_connections import leased_connection

        # One background-pool lease for the whole pass, never a request connection.
        return leased_connection(str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""), workload="background")

    def step(self, connection: Any) -> float | None:
        """One batch on the pass's connection: seconds until the next one, or None once the pass is complete."""
        if self._scan_running():
            return SCAN_WAIT_SECONDS
        selected_library_id = library_id(connection)
        if selected_library_id is None:
            return None
        try:
            state = start(connection, selected_library_id)
            if state is None:
                self._progress(progress_fields(None))
                return None
            self._progress(progress_fields(state))
            complete = run_batch(connection, selected_library_id, state)
            self._progress(progress_fields(None if complete else read_state(connection, selected_library_id)))
            return None if complete else BATCH_PAUSE_SECONDS
        except Exception as error:
            connection.rollback()
            connection.execute(_FAIL_SQL, {"library_id": selected_library_id, "error": type(error).__name__})
            connection.commit()
            self._logger.exception("File identity backfill failed; it resumes from its cursor after its retry wait.")
            return FAILED_RETRY_SECONDS

    def _run(self) -> None:
        try:
            with self._connection() as connection:
                wait = 0.0
                while not self._stop.wait(wait):
                    wait = self.step(connection)
                    if wait is None:
                        return
        except Exception:
            # The database itself was unavailable: the cursor is kept, and the next start resumes from it.
            self._logger.exception("File identity backfill stopped: the database was unavailable; it resumes on the next start.")

    def start(self) -> None:
        if self._config.get("SHARED_LIBRARY_BROWSE_ONLY") or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="albumhaven-file-identity-backfill", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 30.0) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout)
