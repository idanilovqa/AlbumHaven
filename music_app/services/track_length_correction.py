"""LIB-010: the one-time correction of stored MP3 lengths (owner, 2026-12-05; migration 0353).

Lengths read before the fix came from the MP3 header. This pass checks every MP3 track file once, in id order
from a saved cursor, with the scan's own A2 decision (mp3_duration.stored_mp3_length): a header that agrees
with the audio needs no read. A file whose length or completeness differs from what is stored is re-published
through the watcher's own reconciliation (the path Album Details "Re-scan" uses), so every projection updates
through the change journal; this module writes no library rows itself. A file changed on disk since it was
stored is skipped: the watcher re-reads it anyway.

The pass runs in the background after start-up (TrackLengthCorrectionOwner), yields while a library scan runs,
commits its cursor and counts per batch, and stops for good at its completion marker (completed_at). It never
runs on a request, on start-up's critical path or as a deploy step. Its progress is the Library status line
"Checking MP3 lengths".
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from music_app.services.library_event_coordinator import TargetedReconciliationRequest
from music_app.services.mp3_duration import stored_mp3_length

_LOGGER = logging.getLogger("music_app")

BATCH_SIZE = 200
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
    select status, after_track_file_id, checked, corrected, incomplete, total
    from library.track_length_correction_state
    where library_id = %(library_id)s
"""

# The MP3 track files of active roots, by primary key from the cursor; one batch per call.
_MP3_FILES_FROM = """
    from library.local_track_files files
    join library.library_roots roots
      on roots.id = files.library_root_id and roots.is_active is true
    where files.scan_cache_stale is false
      and lower(files.private_path) like '%%.mp3'
"""

_TOTAL_SQL = "select count(*) as total" + _MP3_FILES_FROM

_BATCH_SQL = """
    select files.id, files.private_path, files.metadata ->> 'library_root_id' as root_id,
      -- The size and mtime the file was published with, as the watcher compares them.
      files.metadata #>> '{scan_cache,file_entry,size}' as file_size_bytes,
      files.metadata #>> '{scan_cache,file_entry,mtime}' as modified_at_epoch,
      files.metadata #>> '{scan_cache,file_entry,duration_seconds}' as duration_seconds,
      coalesce(files.metadata #>> '{scan_cache,file_entry,audio_incomplete}', '') = 'true' as audio_incomplete
""" + _MP3_FILES_FROM + """
      and files.id > %(after)s
    order by files.id
    limit %(limit)s
"""

_START_SQL = """
    insert into library.track_length_correction_state (library_id, status, total)
    values (%(library_id)s, 'running', %(total)s)
    on conflict (library_id) do nothing
"""

_ADVANCE_SQL = """
    update library.track_length_correction_state
    set after_track_file_id = %(after)s,
        checked = checked + %(checked)s,
        corrected = corrected + %(corrected)s,
        incomplete = incomplete + %(incomplete)s,
        status = 'running', error = null, updated_at = now()
    where library_id = %(library_id)s and status <> 'completed'
"""

_COMPLETE_SQL = """
    update library.track_length_correction_state
    set status = 'completed', completed_at = now(), error = null, updated_at = now()
    where library_id = %(library_id)s and status <> 'completed'
"""

_FAIL_SQL = """
    update library.track_length_correction_state
    set status = 'failed', error = %(error)s, updated_at = now()
    where library_id = %(library_id)s and status <> 'completed'
"""


def _value(row: object, key: str) -> Any:
    return row[key] if isinstance(row, Mapping) else getattr(row, key)


def _int(value: object) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def check_file(row: Mapping[str, object]) -> tuple[int, bool] | None:
    """The file's (length, incomplete) as a scan would store it now, or None when it is skipped."""
    path = Path(str(_value(row, "private_path")))
    try:
        stat = path.stat()
    except OSError:
        return None
    stored_size = _int(_value(row, "file_size_bytes"))
    stored_mtime = _value(row, "modified_at_epoch")
    if stored_size != stat.st_size or stored_mtime is None or abs(float(stored_mtime) - stat.st_mtime) > 0.001:
        return None  # changed on disk since it was stored: the watcher re-reads it
    try:
        return stored_mp3_length(path)
    except Exception:  # noqa: BLE001 - an unreadable or corrupt file is skipped, never the end of the pass
        return None


def progress_fields(state: Mapping[str, object] | None) -> dict[str, object]:
    """The Library status fields of a state row: the line shows only while the pass runs."""
    running = bool(state) and str(_value(state, "status")) in ("running", "failed")
    return {
        "mp3_length_check_in_progress": running,
        "mp3_length_check_checked": int(_value(state, "checked") or 0) if running else 0,
        "mp3_length_check_total": int(_value(state, "total") or 0) if running else 0,
        "mp3_length_check_corrected": int(_value(state, "corrected") or 0) if running else 0,
        "mp3_length_check_incomplete": int(_value(state, "incomplete") or 0) if running else 0,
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
    reconcile: Callable[[TargetedReconciliationRequest], object],
    check: Callable[[Mapping[str, object]], tuple[int, bool] | None] = check_file,
    limit: int = BATCH_SIZE,
) -> bool:
    """Check one batch from the cursor and re-publish its changed files; True when the pass is complete."""
    rows = connection.execute(
        _BATCH_SQL, {"after": int(_value(state, "after_track_file_id") or 0), "limit": int(limit)},
    ).fetchall()
    if not rows:
        connection.execute(_COMPLETE_SQL, {"library_id": selected_library_id})
        connection.commit()
        return True
    # Requests name the root by its definition id, as the watcher does; publication stores it on each file.
    changed: dict[str, set[Path]] = defaultdict(set)
    corrected = incomplete = 0
    for row in rows:
        result = check(row)
        if result is None:
            continue
        seconds, now_incomplete = result
        stored_seconds = _int(_value(row, "duration_seconds"))
        stored_incomplete = _value(row, "audio_incomplete") is True
        if (seconds == stored_seconds and now_incomplete == stored_incomplete) or not _value(row, "root_id"):
            continue
        changed[str(_value(row, "root_id"))].add(Path(str(_value(row, "private_path"))))
        corrected += int(seconds != stored_seconds)
        incomplete += int(now_incomplete and not stored_incomplete)
    # Re-published outside this transaction: a batch redone after a crash re-checks against the published
    # lengths, finds nothing to change and counts nothing twice.
    for root_id, paths in sorted(changed.items()):
        reconcile(TargetedReconciliationRequest(root_id=root_id, paths=frozenset(paths)))
    connection.execute(_ADVANCE_SQL, {
        "library_id": selected_library_id, "after": max(int(_value(row, "id")) for row in rows),
        "checked": len(rows), "corrected": corrected, "incomplete": incomplete,
    })
    connection.commit()
    return False


class TrackLengthCorrectionOwner:
    """The background owner of the one-time pass: batches until the completion marker, then stops for good."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        reconcile: Callable[[TargetedReconciliationRequest], object],
        scan_running: Callable[[], bool],
        progress: Callable[[dict[str, object]], None],
        connect: Callable[[], Any] | None = None,
        logger: logging.Logger | None = None,
    ):
        self._config = config
        self._reconcile = reconcile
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
            complete = run_batch(connection, selected_library_id, state, reconcile=self._reconcile)
            self._progress(progress_fields(None if complete else read_state(connection, selected_library_id)))
            return None if complete else BATCH_PAUSE_SECONDS
        except Exception as error:
            connection.rollback()
            connection.execute(_FAIL_SQL, {"library_id": selected_library_id, "error": type(error).__name__})
            connection.commit()
            self._logger.exception("MP3 length check failed; it resumes from its cursor after its retry wait.")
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
            self._logger.exception("MP3 length check stopped: the database was unavailable; it resumes on the next start.")

    def start(self) -> None:
        if self._config.get("SHARED_LIBRARY_BROWSE_ONLY") or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="albumhaven-mp3-length-check", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 30.0) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout)
