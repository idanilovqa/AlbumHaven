"""SMALL-11 / COV-005: the one-time repair of editions merged in one folder (owner D1-D3, 2026-12-05; 0354).

Albums published before the fix kept two editions of one folder as one album keyed '<release>::year::unresolved'.
This repair walks only such albums, in id order from a saved cursor, and checks their tracks with the publication's
own rule (library.one_folder_edition_years: disc/track numbers repeat across years). An album of editions has its
tracks re-published through the watcher's own reconciliation (the path Album Details "Re-scan" uses): the
unresolved album retires and the year-keyed releases appear by the normal publication, each with the proven manual
cover its tracks carry (D3). No applied key is renamed and this module writes no library rows. A mistagged single
album (each position once) is left as it is.

The repair runs in the background after start-up (OneFolderEditionRepairOwner) on one background-pool lease, yields
while a library scan runs, commits its cursor and counts per batch and stops for good at its completion marker. Its
progress is the Library status line "Separating editions".
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from music_app.services.library import one_folder_edition_years
from music_app.services.library_event_coordinator import TargetedReconciliationRequest

_LOGGER = logging.getLogger("music_app")

BATCH_SIZE = 50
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
    select status, after_album_id, checked, separated, total
    from library.one_folder_edition_repair_state
    where library_id = %(library_id)s
"""

_UNRESOLVED = "library.local_albums.album_key like '%%::year::unresolved'"

_TOTAL_SQL = f"""
    select count(*) as total from library.local_albums
    where library.local_albums.library_id = %(library_id)s and {_UNRESOLVED}
"""

_ALBUMS_SQL = f"""
    select library.local_albums.id from library.local_albums
    where library.local_albums.library_id = %(library_id)s and {_UNRESOLVED}
      and library.local_albums.id > %(after)s
    order by library.local_albums.id
    limit %(limit)s
"""

# The tracks of the batch's albums with the year, disc and track number their files were published with.
_TRACKS_SQL = """
    select tracks.album_id, files.private_path, files.metadata ->> 'library_root_id' as root_id,
      files.scan_file_year as year,
      tracks.track_number, tracks.disc_number
    from library.local_tracks tracks
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
    join library.library_roots roots on roots.id = files.library_root_id and roots.is_active is true
    where tracks.album_id = any(%(album_ids)s::bigint[])
"""

_START_SQL = """
    insert into library.one_folder_edition_repair_state (library_id, status, total)
    values (%(library_id)s, 'running', %(total)s)
    on conflict (library_id) do nothing
"""

_ADVANCE_SQL = """
    update library.one_folder_edition_repair_state
    set after_album_id = %(after)s, checked = checked + %(checked)s, separated = separated + %(separated)s,
        status = 'running', error = null, updated_at = now()
    where library_id = %(library_id)s and status <> 'completed'
"""

_COMPLETE_SQL = """
    update library.one_folder_edition_repair_state
    set status = 'completed', completed_at = now(), error = null, updated_at = now()
    where library_id = %(library_id)s and status <> 'completed'
"""

_FAIL_SQL = """
    update library.one_folder_edition_repair_state
    set status = 'failed', error = %(error)s, updated_at = now()
    where library_id = %(library_id)s and status <> 'completed'
"""


def _value(row: object, key: str) -> Any:
    return row[key] if isinstance(row, Mapping) else getattr(row, key)


def progress_fields(state: Mapping[str, object] | None) -> dict[str, object]:
    """The Library status fields of a state row: the line shows only while the repair runs."""
    running = bool(state) and str(_value(state, "status")) in ("running", "failed")
    return {
        "edition_repair_in_progress": running,
        "edition_repair_checked": int(_value(state, "checked") or 0) if running else 0,
        "edition_repair_total": int(_value(state, "total") or 0) if running else 0,
    }


def library_id(connection: Any) -> int | None:
    row = connection.execute(_LIBRARY_SQL).fetchone()
    return int(_value(row, "id")) if row is not None else None


def read_state(connection: Any, selected_library_id: int) -> Mapping[str, object] | None:
    return connection.execute(_STATE_SQL, {"library_id": selected_library_id}).fetchone()


def start(connection: Any, selected_library_id: int) -> Mapping[str, object] | None:
    """The repair's state row, created with its total the first time; None once completed."""
    state = read_state(connection, selected_library_id)
    if state is None:
        total = int(_value(connection.execute(_TOTAL_SQL, {"library_id": selected_library_id}).fetchone(), "total") or 0)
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
    limit: int = BATCH_SIZE,
) -> bool:
    """Check one batch of unresolved-year albums and re-publish the editions; True when the repair is complete."""
    album_ids = [int(_value(row, "id")) for row in connection.execute(_ALBUMS_SQL, {
        "library_id": selected_library_id, "after": int(_value(state, "after_album_id") or 0), "limit": int(limit),
    }).fetchall()]
    if not album_ids:
        connection.execute(_COMPLETE_SQL, {"library_id": selected_library_id})
        connection.commit()
        return True
    tracks_by_album: dict[int, list[Mapping[str, object]]] = defaultdict(list)
    for row in connection.execute(_TRACKS_SQL, {"album_ids": album_ids}).fetchall():
        tracks_by_album[int(_value(row, "album_id"))].append(row)
    # Requests name the root by its definition id, as the watcher does; publication stores it on each file.
    paths_by_root: dict[str, set[Path]] = defaultdict(set)
    separated = 0
    for album_id in album_ids:
        tracks = tracks_by_album.get(album_id, [])
        if not tracks or one_folder_edition_years(tracks) is None or not all(_value(track, "root_id") for track in tracks):
            continue
        separated += 1
        for track in tracks:
            paths_by_root[str(_value(track, "root_id"))].add(Path(str(_value(track, "private_path"))))
    # Re-published outside this transaction: a batch redone after a crash finds the editions already split
    # (their albums no longer unresolved) and counts nothing twice.
    for root_id, paths in sorted(paths_by_root.items()):
        reconcile(TargetedReconciliationRequest(root_id=root_id, paths=frozenset(paths)))
    connection.execute(_ADVANCE_SQL, {
        "library_id": selected_library_id, "after": max(album_ids), "checked": len(album_ids), "separated": separated,
    })
    connection.commit()
    return False


class OneFolderEditionRepairOwner:
    """The background owner of the one-time repair: batches until the completion marker, then stops for good."""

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

        # One background-pool lease for the whole repair, never a request connection.
        return leased_connection(str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""), workload="background")

    def step(self, connection: Any) -> float | None:
        """One batch on the repair's connection: seconds until the next one, or None once it is complete."""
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
            self._logger.exception("Edition repair failed; it resumes from its cursor after its retry wait.")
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
            self._logger.exception("Edition repair stopped: the database was unavailable; it resumes on the next start.")

    def start(self) -> None:
        if self._config.get("SHARED_LIBRARY_BROWSE_ONLY") or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="albumhaven-edition-repair", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 30.0) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout)
