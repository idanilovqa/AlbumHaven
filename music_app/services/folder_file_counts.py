"""How many audio and other files each library folder holds (migration 0362).

The Delete dialog of a duplicate copy states what its folder deletion removes from these stored counts,
without reading the disk. They come from folders actually read: a library scan's discovery walk
(``record_scan``) and the one-time backfill that walks each root once with progress
(``FolderFileCountBackfill``); and from the watcher's own events (``record_request``), with no listing of
its own: +1 for a file created, -1 for one deleted, -1 and +1 for one moved, the rows of a folder deleted or
moved away dropped, and a folder that appeared counted by the walk the watcher pass makes of it anyway.
Drift from a missed event is corrected by the Delete confirmation's disk check and by watcher catch-up.
A request never counts files.

A row holds the counts of the files directly in its folder; a folder and everything below it is one
``"C"``-order key range. ``counted_at`` orders writers: an older reading never replaces a newer one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import threading

from music_app.services.library_trash import is_trash_folder
from music_app.services.postgres_connections import pooled_connection

_LOGGER = logging.getLogger(__name__)

_LIBRARY_SQL = """select libraries.id from library.libraries as libraries
join app.bootstrap_owners as owners on owners.account_id = libraries.owner_account_id
where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
and libraries.library_kind = 'local' limit 1"""


def folder_key_sql(path_expression: str) -> str:
    """A folder's key: how ``album_local_membership.physical_album_folder_sql`` keys a file's folder."""
    return f"""(case when library.local_path_style({path_expression}) = 'windows'
      then replace(library.local_path_key({path_expression}), chr(92), '/')
      else library.local_path_key({path_expression}) end)"""


def at_or_below_sql(key_expression: str, folder_expression: str) -> str:
    """Whether ``key_expression`` is the folder ``folder_expression`` or below it, as 0362's index reads it."""
    return f"""({key_expression} = {folder_expression}
      or ({key_expression} collate "C" >= {folder_expression} || '/'
          and {key_expression} collate "C" < {folder_expression} || '0'))"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class FolderReading:
    """Folders read: each one's (audio, other, read at); and the folders whose stored rows are replaced
    from ``at``: the folder and everything below it that this reading did not list (gone or deleted)."""

    counts: dict[str, tuple[int, int, datetime]] = field(default_factory=dict)
    replaced: dict[str, datetime] = field(default_factory=dict)
    complete: bool = True
    # File path: net files created (+) or deleted (-) there, applied to its folder's stored counts.
    changes: dict[str, int] = field(default_factory=dict)

    def totals(self) -> tuple[int, int]:
        return (sum(value[0] for value in self.counts.values()), sum(value[1] for value in self.counts.values()))


def read_folder(folder: Path, audio_extensions: Iterable[str]) -> tuple[int, int, list[Path]] | None:
    """One listing: the audio and other files directly in ``folder`` and its subfolders; None when it cannot
    be listed. Links are never followed or counted."""
    audio_extensions = audio_extensions if isinstance(audio_extensions, (set, frozenset)) else set(audio_extensions)
    audio = other = 0
    subfolders: list[Path] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    if not is_trash_folder(entry.name):
                        subfolders.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    if os.path.splitext(entry.name)[1].casefold() in audio_extensions:
                        audio += 1
                    else:
                        other += 1
    except OSError:
        return None
    return audio, other, subfolders


def walk_folder(
    folder: Path, audio_extensions: Iterable[str], reading: FolderReading | None = None,
    *, stopped: Callable[[], bool] = lambda: False, on_folder: Callable[[int], None] | None = None,
) -> FolderReading:
    """Read ``folder`` and every folder below it into ``reading``; its stored subtree is replaced only when every
    folder of it could be read (``complete``)."""
    reading = reading if reading is not None else FolderReading()
    audio_extensions = {str(extension).casefold() for extension in audio_extensions}
    started = utc_now()
    complete = True
    stack = [folder]
    while stack:
        if stopped():
            reading.complete = False
            return reading
        current = stack.pop()
        at = utc_now()
        listed = read_folder(current, audio_extensions)
        if listed is None:
            # A subfolder removed meanwhile has nothing to count; any other unread folder keeps its stored rows.
            complete = complete and current != folder and not current.exists()
            continue
        audio, other, subfolders = listed
        reading.counts[str(current)] = (audio, other, at)
        stack.extend(subfolders)
        if on_folder is not None:
            on_folder(len(reading.counts))
    if complete:
        reading.replaced[str(folder)] = started
    else:
        reading.complete = False
    return reading


_WRITE_SQL = f"""
    with library as materialized ({_LIBRARY_SQL}),
    incoming as materialized (
      select distinct on (folder_key) folder_key, audio_file_count, other_file_count, counted_at
      from (
        select {folder_key_sql("path")} as folder_key, audio as audio_file_count, other as other_file_count, counted_at
        from unnest(%(paths)s::text[], %(audio)s::integer[], %(other)s::integer[], %(times)s::timestamptz[])
          as incoming(path, audio, other, counted_at)
      ) keyed
      where folder_key <> ''
      order by folder_key, counted_at desc
    ),
    scopes as materialized (
      select {folder_key_sql("path")} as folder_key, at
      from unnest(%(scopes)s::text[], %(scope_times)s::timestamptz[]) as scopes(path, at)
    ),
    changes as materialized (
      select {folder_key_sql("folder")} as folder_key, {folder_key_sql("path")} as path_key, audio, other
      from unnest(%(change_paths)s::text[], %(change_folders)s::text[], %(change_audio)s::integer[],
                  %(change_other)s::integer[]) as changes(path, folder, audio, other)
    ),
    -- A file event changes its folder's row, unless the pass read the folder (incoming) or dropped it
    -- (scopes), or the "file" is a stored folder (Windows reports a deleted folder as a deleted file).
    folder_changes as materialized (
      select changes.folder_key, sum(changes.audio)::integer as audio, sum(changes.other)::integer as other,
             exists (select 1 from library.local_folder_file_counts counts
                     where counts.library_id = library.id and counts.folder_key = changes.folder_key) as stored,
             exists (select 1 from library.local_folder_file_count_backfills backfills,
                       unnest(backfills.completed_root_keys) as roots(root_key)
                     where backfills.library_id = library.id
                       and {at_or_below_sql("changes.folder_key", "roots.root_key")}) as backfilled
      from changes cross join library
      where changes.folder_key <> ''
        and not exists (select 1 from library.local_folder_file_counts counts
                        where counts.library_id = library.id and counts.folder_key = changes.path_key)
        and not exists (select 1 from incoming where incoming.folder_key = changes.folder_key)
        and not exists (select 1 from scopes where scopes.folder_key <> ''
                        and {at_or_below_sql("changes.folder_key", "scopes.folder_key")})
      group by changes.folder_key, library.id
      having sum(changes.audio) <> 0 or sum(changes.other) <> 0
    ),
    changed as (
      update library.local_folder_file_counts counts
      set audio_file_count = greatest(0, counts.audio_file_count + folder_changes.audio),
          other_file_count = greatest(0, counts.other_file_count + folder_changes.other),
          counted_at = greatest(counts.counted_at, now())
      from library, folder_changes
      where counts.library_id = library.id and counts.folder_key = folder_changes.folder_key
        and folder_changes.stored
      returning 1
    ),
    -- A folder first seen through its files' events, under a root the backfill already counted.
    appeared as (
      insert into library.local_folder_file_counts
        (library_id, folder_key, audio_file_count, other_file_count, counted_at)
      select library.id, folder_changes.folder_key, greatest(0, folder_changes.audio),
             greatest(0, folder_changes.other), now()
      from folder_changes cross join library
      where not folder_changes.stored and folder_changes.backfilled
      on conflict (library_id, folder_key) do nothing
      returning 1
    ),
    removed as (
      delete from library.local_folder_file_counts counts
      using library, scopes
      where counts.library_id = library.id and scopes.folder_key <> ''
        and {at_or_below_sql("counts.folder_key", "scopes.folder_key")}
        and counts.counted_at < scopes.at
        and not exists (select 1 from incoming where incoming.folder_key = counts.folder_key)
      returning 1
    ),
    written as (
      insert into library.local_folder_file_counts as counts
        (library_id, folder_key, audio_file_count, other_file_count, counted_at)
      select library.id, incoming.folder_key, incoming.audio_file_count, incoming.other_file_count, incoming.counted_at
      from incoming cross join library
      on conflict (library_id, folder_key) do update
        set audio_file_count = excluded.audio_file_count, other_file_count = excluded.other_file_count,
            counted_at = excluded.counted_at
        where counts.counted_at <= excluded.counted_at
          and (counts.audio_file_count, counts.other_file_count)
            is distinct from (excluded.audio_file_count, excluded.other_file_count)
      returning 1
    ),
    completed as (
      insert into library.local_folder_file_count_backfills as backfills (library_id, completed_root_keys, completed_at)
      select library.id, array[{folder_key_sql("%(completed_root)s::text")}],
             case when {folder_key_sql("%(completed_root)s::text")} = all(
                    select {folder_key_sql("root")} from unnest(%(all_roots)s::text[]) as roots(root))
                  then now() end
      from library where %(completed_root)s::text is not null
      on conflict (library_id) do update set
        completed_root_keys = (select array_agg(distinct key order by key)
                               from unnest(backfills.completed_root_keys || excluded.completed_root_keys) key),
        completed_at = coalesce(backfills.completed_at, case when (
          select bool_and({folder_key_sql("root")} = any(backfills.completed_root_keys || excluded.completed_root_keys))
          from unnest(%(all_roots)s::text[]) as roots(root)) then now() end),
        updated_at = now()
      returning 1
    )
    select (select count(*) from removed) as removed, (select count(*) from written) as written,
           (select count(*) from changed) + (select count(*) from appeared) as changed
"""

_BACKFILL_STATE_SQL = f"""
    select roots.root, coalesce({folder_key_sql("roots.root")} = any(backfills.completed_root_keys), false) as done,
           backfills.completed_at is not null as completed
    from unnest(%(roots)s::text[]) as roots(root)
    left join library.local_folder_file_count_backfills backfills
      on backfills.library_id = ({_LIBRARY_SQL})
"""


def audio_extensions(config: Mapping[str, object]) -> set[str]:
    return {str(extension).casefold() for extension in config.get("SUPPORTED_EXTENSIONS", ()) or ()}


class FolderFileCountStore:
    """Writes readings of library folders (one statement on one pooled lease)."""

    def __init__(self, config: Mapping[str, object], *, connect: Callable | None = None):
        self._database_url = config.get("ALBUM_HAVEN_APP_DATABASE_URL")
        self._connect = connect or pooled_connection
        self.audio_extensions = audio_extensions(config)

    @property
    def available(self) -> bool:
        return bool(self._database_url)

    def write(self, reading: FolderReading, *, completed_root: str | None = None,
              all_roots: Iterable[str] = ()) -> None:
        changes = sorted((path, change) for path, change in reading.changes.items() if change)
        if not reading.counts and not reading.replaced and not changes and completed_root is None:
            return
        items = sorted(reading.counts.items())
        scopes = sorted(reading.replaced.items())

        def audio(path: str) -> bool:
            return os.path.splitext(path)[1].casefold() in self.audio_extensions
        with self._connect(self._database_url) as connection:
            connection.execute(_WRITE_SQL, {
                "paths": [path for path, _value in items],
                "audio": [value[0] for _path, value in items],
                "other": [value[1] for _path, value in items],
                "times": [value[2] for _path, value in items],
                "scopes": [path for path, _at in scopes],
                "scope_times": [at for _path, at in scopes],
                "change_paths": [path for path, _change in changes],
                "change_folders": [str(Path(path).parent) for path, _change in changes],
                "change_audio": [change if audio(path) else 0 for path, change in changes],
                "change_other": [0 if audio(path) else change for path, change in changes],
                "completed_root": completed_root,
                "all_roots": sorted(str(root) for root in all_roots),
            })

    def record_request(self, request: object, reading: FolderReading | None = None) -> None:
        """A watcher pass: the folders it walked anyway (``reading``), the folders its request deleted or moved
        away (rows dropped), and its file events (counts changed). No folder is listed here. A failure is
        logged; the pass goes on."""
        if not self.available:
            return
        reading = reading if reading is not None else FolderReading()
        at = utc_now()
        for path in getattr(request, "deleted_subtrees", ()) or ():
            reading.replaced.setdefault(str(path), at)
        for move in getattr(request, "moves", ()) or ():
            if getattr(move, "is_directory", False):
                reading.replaced.setdefault(str(getattr(move, "source")), at)
        for path, change in getattr(request, "file_count_changes", ()) or ():
            reading.changes[str(path)] = reading.changes.get(str(path), 0) + int(change)
        try:
            self.write(reading)
        except Exception:
            _LOGGER.warning("Unable to record the file counts of changed library folders.", exc_info=True)

    def backfill_state(self, roots: Iterable[str]) -> dict[str, bool] | None:
        """Each root's backfill state; None once every root was walked."""
        roots = sorted(str(root) for root in roots)
        with self._connect(self._database_url) as connection:
            rows = connection.execute(_BACKFILL_STATE_SQL, {"roots": roots}).fetchall()
        if rows and all(row["completed"] for row in rows):
            return None
        return {str(row["root"]): bool(row["done"]) for row in rows}


def record_scan(config: Mapping[str, object], readings: Mapping[str, FolderReading],
                *, all_roots: Iterable[str], complete_roots: Iterable[str]) -> None:
    """After a scan's discovery: each root's folders as it listed them. A root it read whole replaces its
    stored rows and counts as backfilled (of ``all_roots``, the configured ones); any other root only updates
    the folders it listed."""
    store = FolderFileCountStore(config)
    if not store.available:
        return
    complete = {str(root) for root in complete_roots}
    all_roots = sorted(str(root) for root in all_roots)
    for root, reading in sorted(readings.items()):
        if root not in complete or not reading.complete:
            reading.replaced.clear()
        try:
            store.write(reading, completed_root=root if root in complete and reading.complete else None,
                        all_roots=all_roots)
        except Exception:
            _LOGGER.warning("Unable to record the file counts of a scanned library root.", exc_info=True)


# On unless set to 0; the Python test suite turns it off so a background walk never races another test's
# database reset (backfill tests run it directly).
BACKFILL_ENABLED_KEY = "ALBUM_HAVEN_FOLDER_FILE_COUNT_BACKFILL_ENABLED"

# In worker mode the backfill is this job, run by the worker's scan lane (a sandbox on a database copy, which runs
# no scan lane, never walks the library). One waiting job at a time; web queues it at each start.
BACKFILL_JOB_KIND = "library.folder-file-counts"

# Per database: the running backfill's progress (roots walked, roots in all, folders listed so far).
_PROGRESS: dict[str, dict[str, int]] = {}
_PROGRESS_LOCK = threading.Lock()
_PROGRESS_FIELDS = ("roots_done", "roots_total", "folders_counted")


def _in_worker(config: Mapping[str, object]) -> bool:
    from music_app.worker import web_runs_background

    return not web_runs_background(config)


def backfill_progress(config: Mapping[str, object]) -> dict[str, int] | None:
    """The running one-time backfill's progress; None when none runs. In worker mode it is the job row's (one
    read of the live-kind index)."""
    if _in_worker(config):
        from music_app.worker import job_store

        progress = (job_store(config).live_job(BACKFILL_JOB_KIND) or {}).get("progress") or {}
        return {key: int(progress.get(key) or 0) for key in _PROGRESS_FIELDS} if progress else None
    with _PROGRESS_LOCK:
        progress = _PROGRESS.get(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))
        return dict(progress) if progress is not None else None


class FolderFileCountBackfill:
    """The one-time walk of every library root that fills the stored counts, root by root, with progress
    (``backfill_progress``, shown on /status and in the Delete dialog). A root walked whole is recorded, so an
    interrupted backfill resumes at the next root; a completed one never runs again (scans and the watcher
    keep the counts current)."""

    def __init__(self, config: Mapping[str, object], *, logger: logging.Logger | None = None,
                 store: FolderFileCountStore | None = None, roots: Callable[[], list[Path]] | None = None):
        self._config = config
        self._logger = logger or _LOGGER
        self._store = store or FolderFileCountStore(config)
        self._roots = roots or self._configured_roots
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _configured_roots(self) -> list[Path]:
        from music_app.services.library_roots import iter_library_root_paths

        return list(iter_library_root_paths(dict(self._config)))

    def start(self) -> None:
        """Starts the walk on its own thread, or in worker mode queues it for the worker (one upsert)."""
        enabled = str(self._config.get(BACKFILL_ENABLED_KEY, os.environ.get(BACKFILL_ENABLED_KEY, "1")))
        if enabled.strip() == "0" or not self._store.available or self._thread is not None:
            return
        if _in_worker(self._config):
            from music_app.worker import enqueue

            try:
                enqueue(self._config, BACKFILL_JOB_KIND, dedupe_key="local")
            except Exception:
                # As a failed walk does, this never stops start-up; the next start queues it again.
                self._logger.warning("Folder file count backfill could not be queued; it is queued at the next start.",
                                     exc_info=True)
            return
        self._thread = threading.Thread(target=self.run, name="albumhaven-folder-file-counts", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def run(self, *, stopped: Callable[[], bool] | None = None,
            report: Callable[[dict[str, int]], None] | None = None) -> bool:
        """Walk every root not yet walked; True when the backfill is complete. `stopped` adds a stop signal to
        `stop()`'s and `report` receives each progress change (the worker's job row)."""
        stop_requested = self._stop.is_set if stopped is None else (lambda: self._stop.is_set() or stopped())
        identity = str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        try:
            roots = [str(root) for root in self._roots()]
            state = self._store.backfill_state(roots)
            if state is None:
                return True
            pending = [root for root in roots if not state.get(root)]
            progress = {"roots_done": len(roots) - len(pending), "roots_total": len(roots), "folders_counted": 0}
            with _PROGRESS_LOCK:
                _PROGRESS[identity] = progress
            if report is not None:
                report(dict(progress))
            self._logger.info("Folder file count backfill started roots=%s pending=%s", len(roots), len(pending))
            counted_before = 0
            for root in pending:
                def on_folder(count: int, base=counted_before) -> None:
                    with _PROGRESS_LOCK:
                        progress["folders_counted"] = base + count
                    if report is not None:
                        report(dict(progress))
                reading = walk_folder(Path(root), self._store.audio_extensions,
                                      stopped=stop_requested, on_folder=on_folder)
                if stop_requested():
                    return False
                counted_before += len(reading.counts)
                if not reading.complete:
                    self._logger.warning("Folder file count backfill could not read all of a library root.")
                    reading.replaced.clear()
                self._store.write(reading, completed_root=root if reading.complete else None, all_roots=roots)
                with _PROGRESS_LOCK:
                    progress["roots_done"] += 1
                if report is not None:
                    report(dict(progress))
            self._logger.info("Folder file count backfill finished folders=%s", counted_before)
            return self._store.backfill_state(roots) is None
        except Exception:
            self._logger.warning("Folder file count backfill failed; it resumes at the next start.", exc_info=True)
            return False
        finally:
            with _PROGRESS_LOCK:
                _PROGRESS.pop(identity, None)


def run_backfill_job(context) -> None:
    """The worker's backfill (worker mode): the same walk, its progress on the job row, stopped with the runner.
    As in process, an unfinished walk resumes at its next unwalked root when web queues it at its next start;
    the job never repeats a walk on its own."""
    from music_app.worker.runner import JobStopped

    backfill = FolderFileCountBackfill(context.config, logger=context.logger)
    backfill.run(stopped=context.stop_requested, report=lambda progress: context.progress(**progress))
    if context.stop_requested():
        raise JobStopped()
