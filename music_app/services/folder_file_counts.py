"""How many audio and other files each library folder holds (migration 0361).

The Delete dialog of a duplicate copy states what its folder deletion removes from these stored counts,
without reading the disk. They are written only from folders actually read: a library scan's discovery
walk (``record_scan``), the watcher's passes for the folders an event names (``record_request``, one listing
per changed folder, and a walk of a folder that appeared), and the one-time backfill that walks each root
once with progress (``FolderFileCountBackfill``). A request never counts files.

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
    """Whether ``key_expression`` is the folder ``folder_expression`` or below it, as 0361's index reads it."""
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


def reading_for_request(request: object, audio_extensions: Iterable[str]) -> FolderReading:
    """The folders a watcher request names, each listed once: the folder of every changed, deleted or moved
    path; a folder that appeared (a path its folder lists as a subfolder, or a moved folder's destination) is
    walked; a deleted folder's rows, and a moved folder's source rows, are replaced by nothing."""
    audio_extensions = {str(extension).casefold() for extension in audio_extensions}
    reading = FolderReading()
    parents: dict[str, Path] = {}
    walks: dict[str, Path] = {}
    changed: list[Path] = [Path(path) for path in getattr(request, "paths", ()) or ()]
    for path in getattr(request, "deleted_paths", ()) or ():
        parents.setdefault(str(Path(path).parent), Path(path).parent)
    for path in getattr(request, "deleted_subtrees", ()) or ():
        reading.replaced[str(Path(path))] = utc_now()
        parents.setdefault(str(Path(path).parent), Path(path).parent)
    for move in getattr(request, "moves", ()) or ():
        source, destination = Path(getattr(move, "source")), Path(getattr(move, "destination"))
        if getattr(move, "is_directory", False):
            reading.replaced[str(source)] = utc_now()
        parents.setdefault(str(source.parent), source.parent)
        changed.append(destination)
    for path in changed:
        parents.setdefault(str(path.parent), path.parent)
    named = {str(path) for path in changed}
    for key, parent in sorted(parents.items()):
        at = utc_now()
        listed = read_folder(parent, audio_extensions)
        if listed is None:
            # A folder that is gone has no files left; one that cannot be read keeps its stored counts.
            if not parent.exists():
                reading.replaced[key] = at
            continue
        audio, other, subfolders = listed
        reading.counts[key] = (audio, other, at)
        for subfolder in subfolders:
            if str(subfolder) in named:
                walks.setdefault(str(subfolder), subfolder)
    for _key, folder in sorted(walks.items()):
        walk_folder(folder, audio_extensions, reading)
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
    select (select count(*) from removed) as removed, (select count(*) from written) as written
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
        if not reading.counts and not reading.replaced and completed_root is None:
            return
        items = sorted(reading.counts.items())
        scopes = sorted(reading.replaced.items())
        with self._connect(self._database_url) as connection:
            connection.execute(_WRITE_SQL, {
                "paths": [path for path, _value in items],
                "audio": [value[0] for _path, value in items],
                "other": [value[1] for _path, value in items],
                "times": [value[2] for _path, value in items],
                "scopes": [path for path, _at in scopes],
                "scope_times": [at for _path, at in scopes],
                "completed_root": completed_root,
                "all_roots": sorted(str(root) for root in all_roots),
            })

    def record_request(self, request: object) -> None:
        """A watcher pass: the folders its request names. A failure is logged; the pass goes on."""
        if not self.available:
            return
        try:
            self.write(reading_for_request(request, self.audio_extensions))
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

# Per database: the running backfill's progress (roots walked, roots in all, folders listed so far).
_PROGRESS: dict[str, dict[str, int]] = {}
_PROGRESS_LOCK = threading.Lock()


def backfill_progress(config: Mapping[str, object]) -> dict[str, int] | None:
    """The running one-time backfill's progress in this process; None when none runs."""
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
        enabled = str(self._config.get(BACKFILL_ENABLED_KEY, os.environ.get(BACKFILL_ENABLED_KEY, "1")))
        if enabled.strip() == "0" or not self._store.available or self._thread is not None:
            return
        self._thread = threading.Thread(target=self.run, name="albumhaven-folder-file-counts", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def run(self) -> bool:
        """Walk every root not yet walked; True when the backfill is complete."""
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
            self._logger.info("Folder file count backfill started roots=%s pending=%s", len(roots), len(pending))
            counted_before = 0
            for root in pending:
                def on_folder(count: int, base=counted_before) -> None:
                    with _PROGRESS_LOCK:
                        progress["folders_counted"] = base + count
                reading = walk_folder(Path(root), self._store.audio_extensions,
                                      stopped=self._stop.is_set, on_folder=on_folder)
                if self._stop.is_set():
                    return False
                counted_before += len(reading.counts)
                if not reading.complete:
                    self._logger.warning("Folder file count backfill could not read all of a library root.")
                    reading.replaced.clear()
                self._store.write(reading, completed_root=root if reading.complete else None, all_roots=roots)
                with _PROGRESS_LOCK:
                    progress["roots_done"] += 1
            self._logger.info("Folder file count backfill finished folders=%s", counted_before)
            return self._store.backfill_state(roots) is None
        except Exception:
            self._logger.warning("Folder file count backfill failed; it resumes at the next start.", exc_info=True)
            return False
        finally:
            with _PROGRESS_LOCK:
                _PROGRESS.pop(identity, None)
