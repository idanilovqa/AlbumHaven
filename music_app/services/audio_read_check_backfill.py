"""The one-time read of the stored files without a length, for the "Damaged audio file" label (migration 0954).

A read records why it found no audio (``metadata.read_tags``). Files indexed before it did are unchanged, so no scan
reads them again; this pass reads those whose track has no length, through ``local_tracks_without_length_idx``, and
stores the record in the file's scan entry, whose triggers list it in Problematic Files. It walks them in keyed batches
from the cursor in ``library.audio_read_check_backfill`` and shows its counts on /status. A file it cannot reach proves
nothing: the pass then stays open and the next start tries again. Once ``completed_at`` is set it never runs again.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any

from music_app.services import foreground_requests
from music_app.services.empty_album_retirement_backfill import _BUMP_INVENTORY_REVISION_SQL, _LIBRARY_SQL
from music_app.services.metadata import audio_read_problem_of
from music_app.services.postgres_connections import pooled_connection
from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

_LOGGER = logging.getLogger(__name__)

BATCH_SIZE = 50
# On unless set to 0; the Python test suite turns it off (its tests run the pass directly).
ENABLED_KEY = "ALBUM_HAVEN_AUDIO_READ_CHECK_ENABLED"

_STATE_SQL = f"select * from library.audio_read_check_backfill where library_id = ({_LIBRARY_SQL})"
_START_SQL = f"""
    insert into library.audio_read_check_backfill (library_id, total)
    select selected.id, (select count(*) from library.local_tracks tracks
                         where tracks.library_id = selected.id and tracks.duration_seconds is null)
    from ({_LIBRARY_SQL}) as selected(id)
    on conflict (library_id) do update
      set after_track_id = 0, total = excluded.total, checked = 0, unreachable = 0
      where library.audio_read_check_backfill.completed_at is null
"""
# A track's own files; a CUE track has none, its image file belongs to another track.
_BATCH_SQL = """
    with batch as materialized (
      select tracks.id from library.local_tracks tracks
      where tracks.library_id = %(library_id)s and tracks.duration_seconds is null and tracks.id > %(after)s
      order by tracks.id limit %(limit)s
    )
    select batch.id as track_id, files.id as file_id, files.private_path, files.file_size_bytes
    from batch left join library.local_track_files files
      on files.track_id = batch.id and files.scan_cache_stale is false and files.file_size_bytes > 0
     and jsonb_typeof(files.metadata #> '{scan_cache,file_entry}') = 'object'
     and not exists (select 1 from library.local_track_file_read_problems recorded
                     where recorded.track_file_id = files.id)
    order by batch.id
"""
# Only the file that was read: one changed since is the watcher's.
_RECORD_SQL = """
    update library.local_track_files files
    set metadata = jsonb_set(files.metadata, '{scan_cache,file_entry,audio_read_problem}', %(problem)s::jsonb)
    where files.id = %(file_id)s and files.private_path = %(path)s and files.file_size_bytes = %(size)s
      and files.scan_cache_stale is false
      and jsonb_typeof(files.metadata #> '{scan_cache,file_entry}') = 'object'
"""
_ADVANCE_SQL = """
    update library.audio_read_check_backfill
    set after_track_id = greatest(after_track_id, %(after)s), checked = checked + %(checked)s,
        damaged = damaged + %(damaged)s, unreachable = unreachable + %(unreachable)s,
        completed_at = case when %(last)s and unreachable + %(unreachable)s = 0 then now() end
    where library_id = %(library_id)s
    returning *
"""

# Per database: the running pass's progress, for /status.
_PROGRESS: dict[str, dict[str, object]] = {}
_PROGRESS_LOCK = threading.Lock()


def backfill_progress(config: Mapping[str, object]) -> dict[str, object] | None:
    """The running pass's progress in this process; None when none runs."""
    with _PROGRESS_LOCK:
        progress = _PROGRESS.get(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))
        return dict(progress) if progress is not None else None


class AudioReadCheckBackfill:
    """Starts the pass on a thread of its own at app start; it stops at once when the marker is set."""

    def __init__(self, config: Mapping[str, object], *, logger: logging.Logger | None = None,
                 connect: Callable[..., Any] | None = None,
                 read: Callable[[Path], dict[str, object] | None] = audio_read_problem_of):
        self._config = config
        self._logger = logger or _LOGGER
        self._connect = connect or pooled_connection
        self._read = read
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, *, after_seconds: float = 0) -> None:
        enabled = str(self._config.get(ENABLED_KEY, os.environ.get(ENABLED_KEY, "1"))).strip()
        if (enabled == "0" or self._thread is not None or self._config.get("SHARED_LIBRARY_BROWSE_ONLY")
                or not str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()):
            return
        self._thread = threading.Thread(target=self._run_when_quiet, args=(after_seconds,),
                                        name="albumhaven-audio-read-check", daemon=True)
        self._thread.start()

    def _run_when_quiet(self, after_seconds: float) -> None:
        if self._stop.wait(after_seconds):
            return
        foreground_requests.wait_between_requests(self._stop)
        if not self._stop.is_set():
            self.run()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def run(self) -> bool:
        """Every remaining file; True when the pass is complete."""
        identity = str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        try:
            with self._connect(identity) as connection, connection.transaction():
                state = connection.execute(_STATE_SQL).fetchone()
                if state is not None and state["completed_at"] is not None:
                    return True
                if state is None or state["unreachable"]:
                    connection.execute(_START_SQL)
                    state = connection.execute(_STATE_SQL).fetchone()
            while state is not None and not self._stop.is_set():
                state, last = self._batch(identity, state)
                if last:
                    self._logger.info("Audio read check %s: checked=%s damaged=%s unreachable=%s",
                                      "finished" if state["completed_at"] else "resumes at the next start",
                                      state["checked"], state["damaged"], state["unreachable"])
                    return state["completed_at"] is not None
                foreground_requests.step_aside()
            return False
        except Exception:
            self._logger.warning("Audio read check failed; it resumes at the next start.", exc_info=True)
            return False
        finally:
            with _PROGRESS_LOCK:
                _PROGRESS.pop(identity, None)

    def _batch(self, identity: str, state: Mapping[str, Any]) -> tuple[Mapping[str, Any], bool]:
        """The next tracks: their files are read with no connection held, then recorded in one transaction."""
        with _PROGRESS_LOCK:
            _PROGRESS[identity] = {key: int(state[key]) for key in ("checked", "total", "damaged")}
        with self._connect(identity) as connection:
            rows = connection.execute(_BATCH_SQL, {
                "library_id": state["library_id"], "after": state["after_track_id"], "limit": BATCH_SIZE}).fetchall()
        found: list[dict[str, object]] = []
        unreachable = 0
        for row in rows:
            if self._stop.is_set():
                return state, False  # this batch is read again at the next start
            if row["file_id"] is None:
                continue
            path = Path(str(row["private_path"]))
            try:
                if path.stat().st_size != row["file_size_bytes"]:
                    continue
                problem = self._read(path)
            except OSError:
                unreachable += 1
                continue
            if problem:
                found.append({"file_id": row["file_id"], "path": row["private_path"],
                              "size": row["file_size_bytes"], "problem": json.dumps(problem)})
        tracks = {row["track_id"] for row in rows}
        last = len(tracks) < BATCH_SIZE
        with self._connect(identity) as connection, connection.transaction():
            damaged = 0
            if found:
                connection.execute(inventory_publication_advisory_lock_sql(caller="maintenance"))
                damaged = sum(connection.execute(_RECORD_SQL, item).rowcount for item in found)
            if damaged:
                connection.execute(_BUMP_INVENTORY_REVISION_SQL, {"library_id": state["library_id"]})
            advanced = connection.execute(_ADVANCE_SQL, {
                "library_id": state["library_id"], "after": max(tracks, default=0), "checked": len(tracks),
                "damaged": damaged, "unreachable": unreachable, "last": last}).fetchone()
        return advanced, last
