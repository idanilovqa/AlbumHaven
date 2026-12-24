"""The Edits Queue's file step: the renames a written track order makes, and the moves into disc folders a bonus
disc's item makes, on disk.

Each moved file first takes a hidden temporary name in its own folder, then its new name, so files that swap
names both move. A name is never replaced: a file found at a new name stops the step, and every name changed
so far is put back. A step is recorded (its files' identities included) before its album's tags are written;
after a crash, ``roll_forward`` finds each file by its identity at its old, temporary or new name and
finishes the renames.

Only the given files are touched: no folder is listed. A new name's folder that does not exist yet is made, and
made folders are removed again when the step is put back.

A found track's relocation (``relocate_file``) moves one file into another folder, maybe on another drive: there it
is copied under a hidden temporary name, the copy's size and contents are checked against the original, the copy
takes its new name, and only then is the original removed.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import ntpath
import os
import posixpath
import shutil
from collections.abc import Iterable, Mapping
from datetime import date
from uuid import uuid4

from music_app.services.moved_cue_sheets import (
    SHEETS_SQL, carry_moved_sheets, plan_sheet_rows, record_moved_sheets, refused, sheet_paths)
from music_app.services.musicbrainz_one_file import CUE_STEP, SPLIT_STEP
from music_app.services.storage_devices import file_identity, own_new_name, same_file_name

_TEMP_PREFIX = ".album-haven-rename-"


class FileStepFailed(RuntimeError):
    """The step stopped; the message says why, readably, and the files keep the names they had."""


def _paths(path: str):
    return ntpath if "\\" in path else posixpath


def _name(path: str) -> str:
    return _paths(path).basename(path)


def _identity(path: str) -> tuple[int, int] | None:
    try:
        return file_identity(path, os.stat(path))
    except OSError:
        return None


def plan_moves(renames: Iterable[tuple[str, str]]) -> list[dict[str, object]]:
    """Each (old path, new path) as a move with its temporary name and its file's identity, as recorded."""
    moves = []
    for source, target in renames:
        folder = _paths(source).dirname(source)
        identity = _identity(source)
        moves.append({"source": source, "target": target,
                      "temp": _paths(source).join(folder, f"{_TEMP_PREFIX}{uuid4().hex}{os.path.splitext(source)[1]}"),
                      "volume_id": identity[0] if identity else None,
                      "object_id": identity[1] if identity else None})
    return moves


def _rename(source: str, target: str) -> None:
    """``source`` to ``target``, never over another file."""
    if os.path.lexists(target):
        raise FileExistsError(target)
    os.rename(source, target)


def _make_folders(moves: Iterable[Mapping[str, object]]) -> list[str]:
    """The new names' folders not there yet, made; returns them, outermost first."""
    made: list[str] = []
    for move in moves:
        missing, folder = [], _paths(str(move["target"])).dirname(str(move["target"]))
        while folder and not os.path.isdir(folder):
            missing.append(folder)
            folder = _paths(folder).dirname(folder)
        for folder in reversed(missing):
            os.mkdir(folder)
            made.append(folder)
    return made


def execute_renames(moves: list[Mapping[str, object]]) -> None:
    """Every move's file from its old name through its temporary one to its new one; on any failure every name
    is put back and ``FileStepFailed`` says why."""
    sources = {str(move["source"]) for move in moves}
    for move in moves:
        target = str(move["target"])
        if target not in sources and os.path.lexists(target) and not own_new_name(target, sources):
            raise FileStepFailed(f"Renaming {_name(str(move['source']))} to {_name(target)} would replace another file.")
    done: list[tuple[str, str]] = []
    made: list[str] = []
    try:
        try:
            made = _make_folders(moves)
        except OSError as error:
            raise FileStepFailed(f"A folder for {_name(str(moves[0]['source']))} could not be made: "
                                 f"{error.strerror or error}.") from error
        for phase in (("source", "temp"), ("temp", "target")):
            for move in moves:
                source, target = str(move[phase[0]]), str(move[phase[1]])
                try:
                    _rename(source, target)
                except FileExistsError as error:
                    raise FileStepFailed(f"Renaming {_name(str(move['source']))} to {_name(str(move['target']))}"
                                         " would replace another file.") from error
                except OSError as error:
                    raise FileStepFailed(f"{_name(str(move['source']))} could not be renamed: "
                                         f"{error.strerror or error}.") from error
                done.append((source, target))
    except FileStepFailed:
        for source, target in reversed(done):
            os.rename(target, source)
        for folder in reversed(made):
            with contextlib.suppress(OSError):
                os.rmdir(folder)
        raise


def plan_relocation(source: str, target: str) -> dict[str, object]:
    """One found track's move into another folder, as recorded: its temporary name sits in the new folder."""
    identity = _identity(source)
    folder = _paths(target).dirname(target)
    return {"source": source, "target": target,
            "temp": _paths(target).join(folder, f"{_TEMP_PREFIX}{uuid4().hex}{os.path.splitext(source)[1]}"),
            "volume_id": identity[0] if identity else None, "object_id": identity[1] if identity else None}


def _same_device(source: str, folder: str) -> bool:
    return os.stat(source).st_dev == os.stat(folder).st_dev


def _digest(path: str) -> tuple[int, str]:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return os.path.getsize(path), digest.hexdigest()


def relocate_file(move: Mapping[str, object], *, same_device=_same_device) -> None:
    """The file from its old path to its new one, never over another file. On its own drive it is renamed; on
    another it is copied to the temporary name, checked (size and contents), renamed, and the original removed.
    On any failure the original stays, and the copy and the folders made are removed."""
    source, target, temp = str(move["source"]), str(move["target"]), str(move["temp"])
    name = _name(source)
    if os.path.lexists(target):
        raise FileStepFailed(f"Moving {name} would replace another file.")
    made: list[str] = []
    try:
        try:
            made = _make_folders([move])
        except OSError as error:
            raise FileStepFailed(f"A folder for {name} could not be made: {error.strerror or error}.") from error
        try:
            if same_device(source, _paths(target).dirname(target)):
                _rename(source, target)
                return
            shutil.copyfile(source, temp)
            shutil.copystat(source, temp)
            if _digest(temp) != _digest(source):
                raise FileStepFailed(f"The copy of {name} did not match it, so it was not moved.")
            _rename(temp, target)
        except FileExistsError as error:
            raise FileStepFailed(f"Moving {name} would replace another file.") from error
        except OSError as error:
            raise FileStepFailed(f"{name} could not be moved: {error.strerror or error}.") from error
    except FileStepFailed:
        with contextlib.suppress(OSError):
            os.remove(temp)
        for folder in reversed(made):
            with contextlib.suppress(OSError):
                os.rmdir(folder)
        raise
    # Copied and checked: the original goes. Should that fail, the step stays planned for recovery to finish.
    os.remove(source)


def roll_forward(moves: list[Mapping[str, object]]) -> None:
    """Finish a recorded step a crash interrupted: each file, found by its identity at its old, temporary or new
    name, ends at its new name. A file found nowhere, or without an identity to find it by, stops it. A new name that
    differs only in case also finds a file still at its old one: that file is renamed (again, when it already was)."""
    def holds(path: str, move: Mapping[str, object]) -> bool:
        identity = _identity(path)
        return identity is not None and identity == (move["volume_id"], move["object_id"])

    for move in moves:
        if move["volume_id"] is None:
            raise FileStepFailed(f"{_name(str(move['source']))} cannot be found again: its drive has no file IDs.")
    places = []
    for move in moves:
        place = next((key for key in ("target", "temp", "source") if holds(str(move[key]), move)), None)
        if place == "target" and same_file_name(str(move["source"]), str(move["target"])):
            place = "source"
        if place is None:
            raise FileStepFailed(f"{_name(str(move['source']))} is no longer in its folder.")
        places.append(place)
    try:
        _make_folders(move for move, place in zip(moves, places) if place != "target")
        for move, place in zip(moves, places):
            if place == "source":
                _rename(str(move["source"]), str(move["temp"]))
        for move, place in zip(moves, places):
            if place != "target":
                _rename(str(move["temp"]), str(move["target"]))
    except OSError as error:
        raise FileStepFailed(f"The renames could not be finished: {error.strerror or error}.") from error


def recycle_bin_available(path: str) -> bool:
    """Whether the drive holding ``path`` has a Recycle Bin (Windows only; a network drive has none)."""
    if os.name != "nt":
        return False
    import ctypes

    class _BinInfo(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("i64Size", ctypes.c_int64), ("i64NumItems", ctypes.c_int64)]

    info = _BinInfo(ctypes.sizeof(_BinInfo), 0, 0)
    drive = ntpath.splitdrive(path)[0]
    return bool(drive) and ctypes.windll.shell32.SHQueryRecycleBinW(drive + "\\", ctypes.byref(info)) == 0


def move_to_recycle_bin(path: str) -> None:
    """``path`` to the Recycle Bin, with no window shown; OSError when the shell refused."""
    import ctypes
    from ctypes import wintypes

    class _FileOperation(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", ctypes.c_uint), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    fo_delete, allow_undo, silent, no_confirmation, no_error_ui = 3, 0x40, 0x4, 0x10, 0x400
    operation = _FileOperation(None, fo_delete, path + "\0", None, allow_undo | silent | no_confirmation | no_error_ui,
                               False, None, None)
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if result or operation.fAnyOperationsAborted or os.path.lexists(path):
        raise OSError(result or 0, "The Recycle Bin refused it")


def has_audio(path: str) -> bool:
    """Whether ``path`` reads as audio with a length now."""
    import mutagen

    try:
        audio = mutagen.File(path)
    except Exception:
        return False
    return bool(audio is not None and getattr(audio.info, "length", 0) and audio.info.length > 0)


def plan_removal(path: str, root_path: str, *, today, recycle_bin=recycle_bin_available) -> dict[str, object]:
    """A broken file's removal, as recorded: to the Recycle Bin where its drive has one, otherwise to its root's
    trash folder, under the day's date and its place in the root."""
    from music_app.services.library_trash import TRASH_FOLDER

    identity = _identity(path)
    paths = _paths(path)
    relative_folder = paths.dirname(paths.relpath(path, root_path))
    return {"source": path, "recycle": bool(recycle_bin(path)),
            "trash_folder": paths.join(root_path, TRASH_FOLDER, today.isoformat(), relative_folder),
            "volume_id": identity[0] if identity else None, "object_id": identity[1] if identity else None}


def remove_broken_file(move: Mapping[str, object], *, has_audio=has_audio, recycle=move_to_recycle_bin) -> None:
    """Move a broken file out of the library, never deleting it for good; ``FileStepFailed`` says why it stayed."""
    source = str(move["source"])
    name = _name(source)
    if not os.path.isfile(source):
        raise FileStepFailed(f"{name} is no longer in its folder.")
    if has_audio(source):
        raise FileStepFailed(f"{name} plays now, so it was not removed.")
    if move["recycle"]:
        try:
            recycle(source)
        except OSError as error:
            raise FileStepFailed(f"{name} could not be moved to the Recycle Bin: {error.strerror or error}.") from error
        return
    folder = str(move["trash_folder"])
    stem, extension = os.path.splitext(name)
    try:
        os.makedirs(folder, exist_ok=True)
        for copy in range(1, 1000):
            target = _paths(folder).join(folder, name if copy == 1 else f"{stem} ({copy}){extension}")
            if not os.path.lexists(target):
                _rename(source, target)
                return
        raise FileExistsError(folder)
    except OSError as error:
        raise FileStepFailed(f"{name} could not be moved to the trash: {error.strerror or error}.") from error


# The step's record, on the caller's connection: one keyed statement each.
_RECORD_SQL = """
    insert into library.musicbrainz_file_steps (library_id, album_key, kind, moves, request_id)
    values (%(library_id)s, %(album_key)s, %(kind)s, %(moves)s::jsonb, %(request_id)s::uuid)
    returning id
"""
# A step that moves files, recorded with the CUE sheets that go along read beside it (by the files' paths): one
# statement, each row the step's id and one sheet, or no sheet.
_RECORD_WITH_SHEETS_SQL = f"""
    with step as ({_RECORD_SQL})
    select step.id, sheets.* from step left join ({SHEETS_SQL}) sheets on true
"""
_PLANNED_SHEETS_SQL = "update library.musicbrainz_file_steps set moves = %(moves)s::jsonb where id = %(id)s"
_FINISH_SQL = """
    update library.musicbrainz_file_steps set state = %(state)s, reason = %(reason)s, updated_at = now()
    where id = %(id)s and state = 'planned'
"""
# The partial index on planned steps answers this.
_PLANNED_SQL = """
    select id, library_id, album_key, kind, moves, request_id::text as request_id
    from library.musicbrainz_file_steps where state = 'planned' order by id limit %(limit)s
"""
# The unique private_path index answers this.
_RELATIVE_PATHS_SQL = """
    select private_path, relative_path from library.local_track_files where private_path = any(%(paths)s::text[])
"""


def _mapping(row: object) -> Mapping[str, object]:
    return row if isinstance(row, Mapping) else {str(key): row[key] for key in row.keys()}


def record_step(connection, *, library_id: int, album_key: str, kind: str, moves: list[Mapping[str, object]],
                request_id: str | None) -> int:
    return int(_mapping(connection.execute(_RECORD_SQL, {
        "library_id": int(library_id), "album_key": str(album_key), "kind": kind, "moves": json.dumps(list(moves)),
        "request_id": request_id}).fetchone())["id"])


def finish_step(connection, step_id: int, state: str, reason: str | None = None) -> bool:
    """A planned step done, failed (with its reason) or cancelled; False when it was no longer planned."""
    return connection.execute(_FINISH_SQL, {"id": int(step_id), "state": state, "reason": reason}).rowcount == 1


def planned_steps(connection, limit: int = 50) -> list[Mapping[str, object]]:
    return [dict(_mapping(row)) for row in connection.execute(_PLANNED_SQL, {"limit": int(limit)}).fetchall()]


def repoint_renamed(connection, moves: list[Mapping[str, object]], *, library_id: int | None = None,
                    config: Mapping[str, object] | None = None, begun: bool = False) -> int:
    """Give each renamed file's track and file rows its new path and relative path, through its temporary name
    so files that swapped names both move, and publish them in this transaction (library_file_changes);
    returns how many moved. ``begun``: begin_file_change ran in this transaction."""
    from music_app.services.library_file_changes import FileChange, apply_file_change
    from music_app.services.moved_track_files import repoint_track_files

    relative = {str(_mapping(row)["private_path"]): str(_mapping(row)["relative_path"] or "")
                for row in connection.execute(_RELATIVE_PATHS_SQL,
                                              {"paths": [str(move["source"]) for move in moves]}).fetchall()}

    def renamed(move):
        # The new path under the same root: the old path less its relative part is the root.
        source, target, old = str(move["source"]), str(move["target"]), relative.get(str(move["source"]))
        if not old or not source.endswith(old):
            return None
        root = source[:len(source) - len(old)]
        return target[len(root):] if target.startswith(root) else None

    if library_id is None:
        from music_app.services.scoped_relation_projection import _CONTEXT, _first_row

        library_id = int(_first_row(connection.execute(_CONTEXT))["library_id"])
    repoint_track_files(connection, [{"old_path": move["source"], "new_path": move["temp"]} for move in moves])
    return int(apply_file_change(connection, library_id, FileChange(action="Renamed", moves=tuple(
        {"old_path": move["temp"], "new_path": move["target"], "relative_path": renamed(move)} for move in moves
    )), config=config, begun=begun)["moved"])


# A moved file's old path names its track for this long: a page loaded before the move plays it from its new file.
MOVED_PATH_DAYS = 30
_MOVED_PATH_SQL = """
    insert into library.local_track_file_moves (library_id, old_path_key, track_id, moved_at, expires_at, old_file_id)
    values (%(library_id)s, library.local_path_key(%(old_path)s), %(track_id)s, now(), now() + make_interval(days => %(days)s),
            %(old_file_id)s)
    on conflict (library_id, old_path_key) do update
    set track_id = excluded.track_id, moved_at = excluded.moved_at, expires_at = excluded.expires_at,
        old_file_id = coalesce(excluded.old_file_id, library.local_track_file_moves.old_file_id)
"""
# Each move prunes a bounded batch of expired moved paths (the expires_at index answers it).
_PRUNE_MOVED_PATHS_SQL = """
    delete from library.local_track_file_moves where ctid = any(array(
      select ctid from library.local_track_file_moves where expires_at <= now() limit 100))
"""


def record_moved_paths(connection, library_id: int, tracks_by_old_path: Mapping[str, int],
                       file_ids: Mapping[str, int] | None = None) -> None:
    """Each moved file's old path names its track for MOVED_PATH_DAYS, and so does the id of a file row the move
    replaced (``file_ids`` by old path), which playback references name; a bounded batch of expired ones goes."""
    for old_path, track_id in tracks_by_old_path.items():
        old_file_id = (file_ids or {}).get(str(old_path))
        connection.execute(_MOVED_PATH_SQL, {"library_id": int(library_id), "old_path": str(old_path),
                                             "track_id": int(track_id), "days": MOVED_PATH_DAYS,
                                             "old_file_id": None if old_file_id is None else int(old_file_id)})
    if tracks_by_old_path:
        connection.execute(_PRUNE_MOVED_PATHS_SQL)


def finish_relocations(connection, step_id: int, moves: list[Mapping[str, object]], *, library_id: int,
                       config: Mapping[str, object] | None = None, publish: bool = True) -> None:
    """Relocated files' track and file rows take their new paths, roots and relative paths, published in this
    transaction (library_file_changes); a track's old path keeps naming it for a while; the step is done. The
    caller ran begin_file_change in this transaction. Rows are matched by old path, so publishing the same moves again changes
    nothing. Without ``publish`` the caller's own publication follows; until it commits, the rows' triggers keep
    their albums in the relation journal."""
    from music_app.services.library_file_changes import FileChange, apply_file_change
    from music_app.services.moved_track_files import repoint_track_files

    changed = tuple({"old_path": move["source"], "new_path": move["target"], "relative_path": move["relative_path"],
                     "root_id": move["root_id"], "track_id": move.get("track_id")} for move in moves)
    if publish:
        apply_file_change(connection, library_id, FileChange(action="Moved", moves=changed), config=config,
                          begun=True)
    else:
        repoint_track_files(connection, changed)
        record_moved_paths(connection, library_id, {
            str(move["old_path"]): int(move["track_id"]) for move in changed if move["track_id"] is not None})
    finish_step(connection, step_id, "done")


# A planned rename step's tag save: completed, its renames are finished; never received or undone, it is cancelled;
# still in progress (or in recovery), it waits.
_SAVE_DONE = frozenset({"completed"})
_SAVE_GONE = frozenset({None, "rolled_back", "reconciled_external"})
# The steps that rename files after their tag save: a track order's renames, a bonus disc's moves.
_RENAMES = frozenset({"rename", "move"})
# Undo from Log History putting renamed or moved files back: no tag save, so a crash always finishes it.
UNDO_RENAME = "undo_rename"
# The steps whose files carry their CUE sheets along (moved_cue_sheets).
_CARRIES_SHEETS = frozenset({*_RENAMES, UNDO_RENAME, "relocate"})


class FileStepsPostgres:
    """The writer's file steps: recorded, run under a media-write reservation with the watcher's events for their
    files suppressed, and finished in the transaction that repoints their tracks."""

    def __init__(self, config: Mapping[str, object], *, connect=None, roots=None, retire=None, today=None,
                 remove=remove_broken_file, count=None) -> None:
        from music_app.services.postgres_connections import leased_connection

        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection
        self._roots = roots
        self._retire = retire
        self._today = today or date.today
        self._remove = remove
        self._count = count

    def _root_of(self, path: str) -> tuple[str, str] | None:
        """The configured root (id, path) innermost around ``path``."""
        from music_app.services.library_roots import get_library_roots

        key = os.path.normcase(path)
        found = None
        for root in self._roots if self._roots is not None else get_library_roots(dict(self._config)):
            root_path = str(root.get("path") or "").rstrip("\\/")
            root_key = os.path.normcase(root_path)
            if root_path and key.startswith(root_key) and key[len(root_key):len(root_key) + 1] in ("\\", "/") \
                    and (found is None or len(root_path) > len(found[1])):
                found = (str(root.get("id") or ""), root_path)
        return found

    def _retire_removed(self, root_id: str, path: str) -> None:
        if self._retire is not None:
            self._retire(root_id, path)
            return
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresScanCacheAdapter(dict(self._config)).persist_targeted_inventory_mutation(
            root_id=root_id, active_file_entries={}, deleted_paths=(path,))

    def remove_broken(self, *, library_id: int, album_key: str, track: Mapping[str, object]) -> str | None:
        """Move an approved broken file out of the library and retire its track; the readable reason it stayed,
        or None. A failure past the move leaves the step planned: recovery publishes the file's removal."""
        from music_app.services.library_watch_suppression import suppress_library_watch_events
        from music_app.services.save_tasks import (
            acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys)

        path = str(track["path"])
        root = self._root_of(path)
        if root is None:
            return f"{_name(path)} is not in a library folder, so it was not removed."
        move = {**plan_removal(path, root[1], today=self._today()), "root_id": root[0],
                "disc_number": int(track["disc_number"] or 0), "track_number": int(track["track_number"] or 0)}
        step = self.record(library_id=library_id, album_key=album_key, kind="trash", moves=[move], request_id=None)
        reservation = acquire_structural_tag_edit_reservation(structural_tag_edit_resource_keys(album_key, {path}))
        if reservation is None:
            reason = f"{_name(path)} is being saved, so it was not removed."
            self.finish(step, "failed", reason)
            return reason
        try:
            with suppress_library_watch_events({path}):
                try:
                    self._remove(move)
                except FileStepFailed as error:
                    self.finish(step, "failed", str(error))
                    return str(error)
                self._retire_removed(root[0], path)
            self.finish(step, "done")
        finally:
            reservation.release()
        return None

    def relocate(self, *, library_id: int, album_key: str, move: Mapping[str, object],
                 files=relocate_file, recorded: list[int] | None = None) -> str | None:
        """Move a found track's file into the album folder the user named ({track_id, source, parent_path,
        folder_name, file_name}) and repoint its track; the readable reason it stayed, or None. The parent is checked
        again here. A failure past the move leaves the step planned: recovery finishes it. A finished step's id is
        added to ``recorded`` (its Undo)."""
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.library_watch_suppression import suppress_library_watch_events
        from music_app.services.musicbrainz_release_folders import FolderRefused, resolve_parent_folder
        from music_app.services.library_file_changes import begin_file_change
        from music_app.services.save_tasks import (
            acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys)

        source = str(move["source"])
        try:
            parent = resolve_parent_folder(str(move["parent_path"]), self._configured_roots())
        except FolderRefused as error:
            return str(error)
        paths = _paths(parent["path"])
        target = paths.join(parent["path"], str(move["folder_name"]), str(move["file_name"]))
        planned = {**plan_relocation(source, target), "track_id": int(move["track_id"]), "root_id": parent["root_id"],
                   "relative_path": paths.relpath(target, parent["root_path"])}
        step = self.record(library_id=library_id, album_key=album_key, kind="relocate", moves=[planned],
                           request_id=None)
        touched = {source, target, str(planned["temp"])}
        if reason := refused([planned]):
            self.finish(step, "failed", reason)
            return reason
        reservation = acquire_structural_tag_edit_reservation(structural_tag_edit_resource_keys(album_key, touched))
        if reservation is None:
            reason = f"{_name(source)} is being saved, so it was not moved."
            self.finish(step, "failed", reason)
            return reason
        try:
            with suppress_library_watch_events(touched | sheet_paths([planned])):
                try:
                    files(planned)
                except FileStepFailed as error:
                    self.finish(step, "failed", str(error))
                    return str(error)
                sheets = carry_moved_sheets(self._config, [planned], self._root_of)
                with self._connect(self._database_url) as connection:
                    begin_file_change(connection, library_id)
                    record_moved_sheets(self._config, connection, library_id, sheets)
                    finish_relocations(connection, step, [planned], library_id=library_id, config=self._config)
        finally:
            reservation.release()
        self._count_moved([(source, target)])
        queue_journaled_relation_drain(self._config)
        if recorded is not None:
            recorded.append(step)
        return None

    def relocate_many(self, *, library_id: int, album_key: str, moves: list[Mapping[str, object]],
                      reserved: bool = False, files=relocate_file, publish: bool = True) -> None:
        """Move a list of files ({source, target, track_id or None}) as one recorded step, each into a configured
        library root, and publish their rows once: file and track rows repointed by old path, the old paths of
        tracks kept, both folders' counts followed, and the keyed relation drain queued. ``reserved`` says the caller
        already holds the structural reservation on the album and these paths; otherwise it is taken here. Without
        ``publish`` the rows are only repointed: the caller publishes the albums and queues the drain.

        Raises FileStepFailed with the readable reason when the list cannot move: files already moved are put
        back and nothing is published. Should putting one back fail, or the process stop part-way, the step stays
        planned and recovery publishes the files that did move and leaves the others where they are."""
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.library_watch_suppression import suppress_library_watch_events
        from music_app.services.library_file_changes import begin_file_change
        from music_app.services.save_tasks import (
            acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys)

        planned = []
        for move in moves:
            source, target = str(move["source"]), str(move["target"])
            root = self._root_of(target)
            if root is None:
                raise FileStepFailed(f"{_name(target)} would not be in a library folder, so nothing was moved.")
            planned.append({**plan_relocation(source, target), "root_id": root[0],
                            "relative_path": _paths(target).relpath(target, root[1]),
                            "track_id": None if move.get("track_id") is None else int(move["track_id"])})
        if not planned:
            return
        step = self.record(library_id=library_id, album_key=album_key, kind="relocate", moves=planned,
                           request_id=None)
        touched = {str(move[key]) for move in planned for key in ("source", "target", "temp")}
        if reason := refused(planned):
            self.finish(step, "failed", reason)
            raise FileStepFailed(reason)
        touched |= sheet_paths(planned)
        reservation = None
        if not reserved:
            reservation = acquire_structural_tag_edit_reservation(structural_tag_edit_resource_keys(album_key, touched))
            if reservation is None:
                reason = f"{_name(str(planned[0]['source']))} is being saved, so nothing was moved."
                self.finish(step, "failed", reason)
                raise FileStepFailed(reason)
        try:
            with suppress_library_watch_events(touched):
                done: list[Mapping[str, object]] = []
                try:
                    for move in planned:
                        files(move)
                        done.append(move)
                except FileStepFailed as error:
                    for move in reversed(done):
                        # Left planned when a file cannot go back: recovery publishes where each file is.
                        relocate_file(plan_relocation(str(move["target"]), str(move["source"])))
                    self.finish(step, "failed", str(error))
                    raise
                sheets = carry_moved_sheets(self._config, planned, self._root_of)
                with self._connect(self._database_url) as connection:
                    begin_file_change(connection, library_id)
                    record_moved_sheets(self._config, connection, library_id, sheets)
                    finish_relocations(connection, step, planned, library_id=library_id, config=self._config,
                                       **({} if publish else {"publish": False}))
        finally:
            if reservation is not None:
                reservation.release()
        self._count_moved([(str(move["source"]), str(move["target"])) for move in planned])
        if publish:
            queue_journaled_relation_drain(self._config)

    def _recover_relocation(self, step: Mapping[str, object]) -> str | None:
        """A relocation a crash interrupted: each file whose move finished (found at its new name, or a checked copy
        there) is published at it; every other file stays where it was and any copy is removed."""
        from music_app.services.library_file_changes import begin_file_change

        moved = []
        for move in step["moves"]:
            source, target, temp = str(move["source"]), str(move["target"]), str(move["temp"])
            if os.path.lexists(target) and not same_file_name(source, target) \
                    and (not os.path.lexists(source) or _digest(target) == _digest(source)):
                if os.path.lexists(source):
                    os.remove(source)  # The checked copy took its new name before the crash.
                moved.append(move)
            else:
                with contextlib.suppress(OSError):
                    os.remove(temp)
        if not moved:
            self.finish(int(step["id"]), "cancelled")
            return None
        sheets = carry_moved_sheets(self._config, moved, self._root_of)
        with self._connect(self._database_url) as connection:
            begin_file_change(connection, int(step["library_id"]))
            record_moved_sheets(self._config, connection, int(step["library_id"]), sheets)
            finish_relocations(connection, int(step["id"]), moved, library_id=int(step["library_id"]),
                               config=self._config)
        self._count_moved([(str(move["source"]), str(move["target"])) for move in moved])
        return None

    def _configured_roots(self) -> list[Mapping[str, object]]:
        from music_app.services.library_roots import get_library_roots

        return list(self._roots if self._roots is not None else get_library_roots(dict(self._config)))

    def _count_moved(self, moved: list[tuple[str, str]]) -> None:
        """Every folder the moved files left or entered follows them, as a watcher event would: one write (one
        transaction) for the whole list, whatever its length."""
        if self._count is not None:
            self._count(moved)
            return
        from music_app.services.folder_file_counts import FolderFileCountStore, FolderReading

        changes: dict[str, int] = {}
        for source, target in moved:
            changes[source] = changes.get(source, 0) - 1
            changes[target] = changes.get(target, 0) + 1
        FolderFileCountStore(self._config).record_request(None, FolderReading(changes=changes))

    def record(self, *, library_id: int, album_key: str, kind: str, moves, request_id: str | None) -> int:
        """The step recorded; a step that moves files records, with them, the CUE sheets that go along
        (moved_cue_sheets), read in the same connection."""
        with self._connect(self._database_url) as connection:
            if kind not in _CARRIES_SHEETS:
                return record_step(connection, library_id=library_id, album_key=album_key, kind=kind, moves=moves,
                                   request_id=request_id)
            # One statement while no sheet goes along; the step's sheets are added to it in this transaction.
            rows = [_mapping(row) for row in connection.execute(_RECORD_WITH_SHEETS_SQL, {
                "library_id": int(library_id), "album_key": str(album_key), "kind": kind,
                "moves": json.dumps(list(moves)), "request_id": request_id,
                "paths": [str(move["source"]) for move in moves]}).fetchall()]
            step = int(rows[0]["id"])
            if plan_sheet_rows(rows, moves):
                connection.execute(_PLANNED_SHEETS_SQL, {"id": step, "moves": json.dumps(list(moves))})
            return step

    def finish(self, step_id: int, state: str, reason: str | None = None) -> bool:
        with self._connect(self._database_url) as connection:
            return finish_step(connection, step_id, state, reason)

    def rename(self, step_id: int, moves: list[Mapping[str, object]], files=execute_renames) -> str | None:
        """Rename the step's files with ``files`` (``execute_renames``, or ``roll_forward`` in recovery) and repoint
        their tracks; the readable reason it failed, or None. A failure past the renames leaves it planned."""
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.library_watch_suppression import suppress_library_watch_events
        from music_app.services.library_file_changes import begin_file_change
        from music_app.services.save_tasks import (
            acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys)

        paths = {str(move[key]) for move in moves for key in ("source", "temp", "target")}
        if reason := refused(moves):
            self.finish(step_id, "failed", reason)
            return reason
        reservation = acquire_structural_tag_edit_reservation(structural_tag_edit_resource_keys(None, paths))
        try:
            with suppress_library_watch_events(paths | sheet_paths(moves)):
                try:
                    files(moves)
                except FileStepFailed as error:
                    self.finish(step_id, "failed", str(error))
                    return str(error)
                sheets = carry_moved_sheets(self._config, moves, self._root_of)
                with self._connect(self._database_url) as connection:
                    library_id = _mapping(connection.execute(
                        "select library_id from library.musicbrainz_file_steps where id = %(id)s",
                        {"id": int(step_id)}).fetchone())["library_id"]
                    begin_file_change(connection, int(library_id))
                    record_moved_sheets(self._config, connection, int(library_id), sheets)
                    repoint_renamed(connection, moves, library_id=int(library_id), config=self._config, begun=True)
                    finish_step(connection, step_id, "done")
        finally:
            if reservation is not None:
                reservation.release()
        queue_journaled_relation_drain(self._config)
        return None

    def recover(self) -> list[tuple[int, str | None]]:
        """Finish or cancel the planned steps a crash left, by their tag save's outcome; (step, reason) for each
        one resolved. Run only by the writer's own task, between albums."""
        from music_app.services.musicbrainz_one_file_steps import OneFileSteps
        from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

        OneFileSteps(self._config, connect=self._connect).release_gone_originals()
        with self._connect(self._database_url) as connection:
            steps = planned_steps(connection)
        if not steps:
            return []
        statuses = PostgresTagEditIntentRepository(self._config).request_statuses(
            [str(step["request_id"]) for step in steps if step["request_id"]])
        resolved = []
        for step in steps:
            status = statuses.get(str(step["request_id"])) if step["request_id"] else None
            if step["kind"] in _RENAMES and status in _SAVE_DONE:
                resolved.append((int(step["id"]), self.rename(int(step["id"]), list(step["moves"]), roll_forward)))
            elif step["kind"] == UNDO_RENAME:
                resolved.append((int(step["id"]), self.rename(int(step["id"]), list(step["moves"]), roll_forward)))
            elif step["kind"] in _RENAMES and status in _SAVE_GONE:
                self.finish(int(step["id"]), "cancelled")
                resolved.append((int(step["id"]), None))
            elif step["kind"] == "relocate":
                resolved.append((int(step["id"]), self._recover_relocation(step)))
            elif step["kind"] in (CUE_STEP, SPLIT_STEP):
                resolved.append((int(step["id"]), OneFileSteps(self._config, connect=self._connect).recover(step)))
            elif step["kind"] == "trash":
                # Moved out but not yet retired: retired now. Still in place: never moved.
                [move] = step["moves"]
                if os.path.lexists(str(move["source"])):
                    self.finish(int(step["id"]), "cancelled")
                else:
                    self._retire_removed(str(move["root_id"]), str(move["source"]))
                    self.finish(int(step["id"]), "done")
                resolved.append((int(step["id"]), None))
        return resolved
