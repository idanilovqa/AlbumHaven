"""The one-time read of the stored files without a length or of length 0, for the "Broken Files" label (migration 0954).

A read records why it found no audio (``metadata.read_tags``). Files indexed before it did are unchanged, so no scan
reads them again; this pass reads those whose track has no length, or one of 0. No index names them, so it walks the tracks once by
their primary key, ``BATCH_TRACKS`` at a time: a batch reads track rows only, and opens the entry and the file of the
few without a length. The record goes into the file's scan entry; that write marks the file's own Problematic Files
item and no other. The cursor stands in ``library.audio_read_check_backfill`` and the counts on /status. A file it
cannot reach proves nothing: the pass remembers it, and each later start tries those files again, and no others, up
to ``MAX_RETRIES`` times. Once ``completed_at`` is set it never runs again. No batch begins beside a request or a
library scan, which reads the same disk.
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

BATCH_TRACKS = 2000
# Starts that try the unreached files again, and how many files one pass remembers (0954 checks the same bound).
# After either, a file is judged when it changes, as every other.
MAX_RETRIES = 5
MAX_UNREACHED = 1000
# On unless set to 0; the Python test suite turns it off (its tests run the pass directly).
ENABLED_KEY = "ALBUM_HAVEN_AUDIO_READ_CHECK_ENABLED"

_STATE_SQL = f"select * from library.audio_read_check_backfill where library_id = ({_LIBRARY_SQL})"
_START_SQL = f"""
    insert into library.audio_read_check_backfill (library_id, total)
    select selected.id, (select count(*) from library.local_tracks tracks where tracks.library_id = selected.id)
    from ({_LIBRARY_SQL}) as selected(id)
    on conflict (library_id) do nothing
"""
# One row per file to read, or one without a file; each names the batch's last track and its size. A track without a length
# asks for its files by key ("offset 0"): joined as tables, the planner may read every active file of the library.
_BATCH_SQL = """
    with batch as materialized (
      select tracks.id, (tracks.duration_seconds is null or tracks.duration_seconds <= 0) as no_length from library.local_tracks tracks
      where tracks.library_id = %(library_id)s and tracks.id > %(after)s
      order by tracks.id limit %(limit)s
    ), unread as (
      select files.id as file_id, files.private_path, files.file_size_bytes
      from batch
      cross join lateral (
        select stored.id, stored.library_root_id, stored.private_path, stored.file_size_bytes
        from library.local_track_files stored
        where stored.track_id = batch.id and stored.scan_cache_stale is false and stored.file_size_bytes > 0
          and jsonb_typeof(stored.metadata #> '{scan_cache,file_entry,audio_read_problem}') is distinct from 'object'
        offset 0) files
      join library.library_roots roots on roots.id = files.library_root_id and roots.is_active
      where batch.no_length
    )
    select edge.last_track_id, edge.tracks, unread.*
    from (select max(id) as last_track_id, count(*) as tracks from batch) edge
    left join unread on true
    order by unread.file_id
"""
_UNREACHED_SQL = """
    select files.id as file_id, files.private_path, files.file_size_bytes
    from library.local_track_files files
    join library.library_roots roots on roots.id = files.library_root_id and roots.is_active
    where files.id = any(%(ids)s) and files.scan_cache_stale is false and files.file_size_bytes > 0
    order by files.id
"""
# Only the file that was read: one changed since is the watcher's.
_RECORD_SQL = """
    update library.local_track_files files
    set metadata = jsonb_set(files.metadata, '{scan_cache,file_entry,audio_read_problem}', %(problem)s::jsonb)
    where files.id = %(file_id)s and files.private_path = %(path)s and files.file_size_bytes = %(size)s
      and files.scan_cache_stale is false
      and jsonb_typeof(files.metadata #> '{scan_cache,file_entry}') = 'object'
"""
_ADVANCE_SQL = f"""
    update library.audio_read_check_backfill
    set after_track_id = greatest(after_track_id, %(after)s), checked = checked + %(checked)s,
        damaged = damaged + %(damaged)s, walked = %(last)s,
        unreached_file_ids = (unreached_file_ids || %(unreached)s::bigint[])[1:{MAX_UNREACHED}],
        completed_at = case when %(last)s and cardinality(unreached_file_ids || %(unreached)s::bigint[]) = 0 then now() end
    where library_id = %(library_id)s
    returning *
"""
_RETRIED_SQL = f"""
    update library.audio_read_check_backfill
    set damaged = damaged + %(damaged)s, retries = retries + 1, unreached_file_ids = %(unreached)s::bigint[],
        completed_at = case when cardinality(%(unreached)s::bigint[]) = 0 or retries + 1 >= {MAX_RETRIES} then now() end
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
                 read: Callable[[Path], dict[str, object] | None] = audio_read_problem_of,
                 scan_running: Callable[[], bool] = lambda: False):
        self._config = config
        self._logger = logger or _LOGGER
        self._connect = connect or pooled_connection
        self._read = read
        self._scan_running = scan_running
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
        foreground_requests.wait_for_requests_and_scan(self._stop, self._scan_running)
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
                if state is None:
                    connection.execute(_START_SQL)
                    state = connection.execute(_STATE_SQL).fetchone()
            if state is None:
                return False
            if state["walked"]:
                state = self._retry(identity, state)
            while not state["walked"] and not self._stop.is_set():
                state = self._batch(identity, state)
                if not state["walked"]:
                    foreground_requests.wait_for_requests_and_scan(self._stop, self._scan_running)
            if self._stop.is_set():
                return False
            self._logger.info("Audio read check %s: checked=%s damaged=%s unreached=%s",
                              "finished" if state["completed_at"] else "tries the unreached files at the next start",
                              state["checked"], state["damaged"], len(state["unreached_file_ids"]))
            return state["completed_at"] is not None
        except Exception:
            self._logger.warning("Audio read check failed; it resumes at the next start.", exc_info=True)
            return False
        finally:
            with _PROGRESS_LOCK:
                _PROGRESS.pop(identity, None)

    def _batch(self, identity: str, state: Mapping[str, Any]) -> Mapping[str, Any]:
        """The next tracks; the files of those without a length are read."""
        with _PROGRESS_LOCK:
            _PROGRESS[identity] = {key: int(state[key]) for key in ("checked", "total", "damaged")}
        with self._connect(identity) as connection:
            rows = connection.execute(_BATCH_SQL, {
                "library_id": state["library_id"], "after": state["after_track_id"], "limit": BATCH_TRACKS}).fetchall()
        tracks = rows[0]["tracks"]
        return self._read_and_record(identity, state, [row for row in rows if row["file_id"] is not None], _ADVANCE_SQL, {
            "after": rows[0]["last_track_id"] or 0, "checked": tracks, "last": tracks < BATCH_TRACKS})

    def _retry(self, identity: str, state: Mapping[str, Any]) -> Mapping[str, Any]:
        """The files the walk could not reach, once more."""
        with self._connect(identity) as connection:
            rows = connection.execute(_UNREACHED_SQL, {"ids": state["unreached_file_ids"]}).fetchall()
        return self._read_and_record(identity, state, rows, _RETRIED_SQL, {})

    def _read_and_record(self, identity: str, state: Mapping[str, Any], rows: list[Mapping[str, Any]],
                         store_sql: str, progress: Mapping[str, object]) -> Mapping[str, Any]:
        """The files are read with no connection held, then recorded with the pass's state in one transaction."""
        found: list[dict[str, object]] = []
        unreached: list[int] = []
        for row in rows:
            if self._stop.is_set():
                return state  # nothing is stored: the next start reads these again
            path = Path(str(row["private_path"]))
            try:
                if path.stat().st_size != row["file_size_bytes"]:
                    continue
                problem = self._read(path)
            except OSError:
                unreached.append(row["file_id"])
                continue
            if problem:
                found.append({"file_id": row["file_id"], "path": row["private_path"],
                              "size": row["file_size_bytes"], "problem": json.dumps(problem)})
        with self._connect(identity) as connection, connection.transaction():
            damaged = 0
            if found:
                connection.execute(inventory_publication_advisory_lock_sql(caller="maintenance"))
                damaged = sum(connection.execute(_RECORD_SQL, item).rowcount for item in found)
            if damaged:
                connection.execute(_BUMP_INVENTORY_REVISION_SQL, {"library_id": state["library_id"]})
            return connection.execute(store_sql, {
                **progress, "library_id": state["library_id"], "damaged": damaged, "unreached": unreached}).fetchone()
