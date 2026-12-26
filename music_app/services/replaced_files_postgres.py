"""The files the app replaced or took out of the library, on their way to the Recycle Bin (library.replaced_files).

A step publishes its change first; ``hand_over`` then records the old file here, in the transaction that finishes the
step, and the file stays in its folder, ignored by scans (its path's 'original' handoff). ``waiting`` gives a helper in
the signed-in desktop session (or this server, where it runs in one) a few files at a time, each only while the songs'
new files are there and nobody plays it; ``report`` takes its answer (services/recycle_bin.take). The path is read by scans again once the file is out of
its folder, or left there for good; a file the bin cannot take stays ignored. Every statement is keyed.

The finished split or conversion itself (library.replaced_file_changes) holds what became of each old file, for its
Edits Queue row and its Log History entry: ``hand_over`` starts it, ``log_change`` writes the entry, and each file
settled writes both again.
"""
from __future__ import annotations

import json
import ntpath
import os
import sys
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from music_app.services.musicbrainz_corrections_postgres import (
    leaving_hour_sql, lock_corrections, recount_albums)
from music_app.services.recycle_bin import (
    GONE, IN_BIN, IN_USE, KEPT, NOT_MOVED, SWITCHED_OFF, UNKNOWN, UNSUPPORTED, is_recorded_file)
from music_app.services.replaced_file_texts import WAITING, old_files_text

# The most files one request of the helper is given.
BATCH = 10

_HAND_OVER_SQL = """
    insert into library.replaced_files as held (
      library_id, path_key, path, root_id, album_key, kind, step_id, volume_id, object_id, size_bytes, mtime_ns,
      track_ids, change_id, state, reason, reported_at)
    select %(library_id)s, library.local_path_key(%(path)s), %(path)s, %(root_id)s, %(album_key)s, %(kind)s,
           %(step_id)s, %(volume_id)s, %(object_id)s, %(size_bytes)s, %(mtime_ns)s,
           coalesce((select array_agg(tracks.id order by tracks.id) from library.local_tracks tracks
                     where tracks.library_id = %(library_id)s and tracks.track_key = any(%(new_paths)s::text[])),
                    '{}'),
           %(change_id)s, %(state)s, %(reason)s, case when %(state)s = 'waiting' then null else now() end
    on conflict (library_id, path_key) do update
      set path = excluded.path, root_id = excluded.root_id, album_key = excluded.album_key, kind = excluded.kind,
          step_id = excluded.step_id, volume_id = excluded.volume_id, object_id = excluded.object_id,
          size_bytes = excluded.size_bytes, mtime_ns = excluded.mtime_ns, track_ids = excluded.track_ids,
          change_id = excluded.change_id, state = excluded.state, reason = excluded.reason,
          created_at = now(), reported_at = excluded.reported_at
      where held.step_id <> excluded.step_id
"""
# A page of the partial index on the open files; ``again`` adds the ones that were in use.
_OPEN_SQL = """
    select library_id, step_id, path, album_key, root_id, change_id, volume_id, object_id, size_bytes, mtime_ns,
           track_ids, state, reason
    from library.replaced_files
    where library_id = %(library_id)s and step_id > %(after)s
      and (state = 'waiting' or (%(again)s and reason = 'in_use')) and (state = 'waiting' or reason = 'in_use')
    order by step_id limit %(limit)s
"""
_TRACK_FILES_SQL = """
    select files.track_id, files.private_path from library.local_track_files files
    where files.track_id = any(%(track_ids)s::bigint[])
"""
_ONE_SQL = """
    select library_id, step_id, path, album_key, change_id, volume_id, object_id, size_bytes, mtime_ns, state, reason
    from library.replaced_files
    where library_id = %(library_id)s and path_key = library.local_path_key(%(path)s)
      and step_id = %(step_id)s for update
"""
_REPORT_SQL = """
    update library.replaced_files set state = %(state)s, reason = %(reason)s, reported_at = now()
    where library_id = %(library_id)s and path_key = library.local_path_key(%(path)s)
      and step_id = %(step_id)s
"""
# The change of a step's old file, while its album is in the library. Its other files join it by the write's run; the
# same change written again later starts anew. A step recorded a second time changes nothing.
_START_CHANGE_SQL = """
    insert into library.replaced_file_changes as change (
      library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, made, run_id,
      old_files)
    select albums.library_id, albums.album_key, %(field)s, %(disc_number)s, %(track_number)s, %(current_value)s,
           %(proposed_value)s, %(kind)s, %(made)s, %(run_id)s::uuid, %(old_file)s::jsonb
    from library.local_albums albums
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
    on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value) do update
      set old_files = case when change.run_id = excluded.run_id then excluded.old_files || change.old_files
                           else excluded.old_files end,
          log_entry = case when change.run_id = excluded.run_id then change.log_entry end,
          cleared_at = case when change.run_id = excluded.run_id then change.cleared_at end,
          leaves_at = case when change.run_id = excluded.run_id and change.old_files ? %(step)s then change.leaves_at
                           else 'infinity' end,
          run_id = excluded.run_id, made = excluded.made
    returning id
"""
# What became of one old file, on its change. The change leaves the queue 7 days after its last file was settled, and
# never by itself while one waits or could not be moved; a failure first heard of now is shown even where the change
# was cleared before.
_SETTLE_CHANGE_SQL = f"""
    update library.replaced_file_changes change
    set old_files = settled.old_files,
        leaves_at = case when exists (select 1 from jsonb_each(settled.old_files) file
                                      where file.value ->> 'state' in ('waiting', 'not_moved')) then 'infinity'
                         else {leaving_hour_sql("%(now)s::timestamptz")} end,
        cleared_at = case when %(failed)s then null else change.cleared_at end
    from (select id, old_files || %(old_file)s::jsonb as old_files
          from library.replaced_file_changes where id = %(change_id)s and old_files ? %(step)s for update) settled
    where change.id = settled.id
    returning change.album_key, change.old_files, change.log_entry
"""
_CHANGE_TO_LOG_SQL = """
    select id, old_files from library.replaced_file_changes
    where library_id = %(library_id)s and album_key = %(album_key)s and field = %(field)s
      and disc_number = %(disc_number)s and track_number = %(track_number)s and current_value = %(current_value)s
      and proposed_value = %(proposed_value)s and run_id = %(run_id)s::uuid for update
"""
# Open pages read the change's sentence again (their live event stream, 0189).
_TELL_PAGES_SQL = "select library.note_change(%(library_id)s::bigint, null::bigint, 'edits_queue')"
_KEEP_LOG_ENTRY_SQL = "update library.replaced_file_changes set log_entry = %(entry)s::jsonb where id = %(change_id)s"
_ALBUM_NAMES_SQL = """
    select albums.title as album_title,
           (select artists.name from library.local_artists artists where artists.id = albums.artist_id) as artist_name
    from library.local_albums albums where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
"""


class ReportRefused(ValueError):
    """A report that does not fit what the app sees or already knows; nothing was changed."""


def cannot_be_handed(config: Mapping[str, object], *, platform: str = sys.platform) -> str | None:
    """Why no helper can take files here, or None: a system without one, or the operator's switch
    (ALBUM_HAVEN_RECYCLE_BIN_ENABLED, on unless set off)."""
    if platform != "win32":
        return UNSUPPORTED
    return SWITCHED_OFF if config.get("ALBUM_HAVEN_RECYCLE_BIN_ENABLED") is False else None


def hand_over(connection: Any, *, library_id: int, album_key: str, kind: str, step_id: int,
              file: Mapping[str, object], new_paths: Iterable[str] = (), queue_row: Mapping[str, object] | None = None,
              cannot: str | None = None) -> bool:
    """Record a published step's old file (``musicbrainz_file_steps.plan_removal`` and its ``root_id``) for the helper,
    or, with ``cannot``, as one that stays in its folder for that reason. ``queue_row``: the Edits Queue row whose
    change this was, with the ``run_id`` of its write and the format it ``made``; True when its finished change is
    kept, so its album's queue counts are due. A second time for one step changes nothing."""
    path, state = str(file["source"]), WAITING if cannot is None else NOT_MOVED
    change = None
    if queue_row is not None:
        change = connection.execute(_START_CHANGE_SQL, {
            **{key: queue_row[key] for key in ("field", "disc_number", "track_number", "current_value",
                                               "proposed_value", "kind", "run_id")},
            "made": queue_row.get("made"), "library_id": int(library_id), "album_key": str(album_key),
            "step": str(int(step_id)), "old_file": _old_file(step_id, path, state, cannot)}).fetchone()
    recorded = connection.execute(_HAND_OVER_SQL, {
        "library_id": int(library_id), "path": str(file["source"]), "root_id": str(file["root_id"]),
        "album_key": str(album_key), "kind": kind, "step_id": int(step_id), "volume_id": file.get("volume_id"),
        "object_id": file.get("object_id"), "size_bytes": int(file["size"]), "mtime_ns": int(file["mtime_ns"]),
        "new_paths": [str(path) for path in new_paths],
        "change_id": None if change is None else int(dict(change)["id"]), "state": state, "reason": cannot})
    if cannot is not None and recorded.rowcount:
        _log_not_moved(connection, library_id, album_key, step_id, path, cannot)
    return change is not None


def _old_file(step_id: int, path: str, state: str, reason: str | None) -> str:
    return json.dumps({str(int(step_id)): {"name": ntpath.basename(path), "state": state, "reason": reason}})


def log_change(connection: Any, *, library_id: int, album_key: str, queue_row: Mapping[str, object],
               entry: Mapping[str, object]) -> None:
    """Write the Log History ``entry`` of a finished split or conversion, ending in what is known of its old files, and
    keep it, so that it is written again when more is known."""
    entry = {**entry, "id": uuid4().hex, "timestamp": datetime.now(timezone.utc).isoformat()}
    change = connection.execute(_CHANGE_TO_LOG_SQL, {
        **{key: queue_row[key] for key in ("field", "disc_number", "track_number", "current_value", "proposed_value",
                                           "run_id")},
        "library_id": int(library_id), "album_key": str(album_key)}).fetchone()
    if change is None:
        _append(connection, library_id, entry)  # Its old file was gone before, or its album is.
        return
    change = dict(change)
    connection.execute(_KEEP_LOG_ENTRY_SQL, {"change_id": int(change["id"]), "entry": json.dumps(entry)})
    _append(connection, library_id, _with_old_files(entry, change["old_files"]))


def _with_old_files(entry: Mapping[str, object], old_files: Mapping[str, object]) -> dict[str, object]:
    said = old_files_text(old_files.values())
    return {**entry, "message": f"{entry['message']}. {said}" if said else entry["message"]}


def _append(connection: Any, library_id: int, entry: Mapping[str, object]) -> None:
    from music_app.services.log_history_postgres import append_many

    append_many(connection, int(library_id), [entry])


def _log_not_moved(connection: Any, library_id: int, album_key: str, step_id: int, path: str, reason: str) -> None:
    """The failure's own Log History entry, one per old file."""
    from music_app.services.musicbrainz_history import entry

    album = connection.execute(_ALBUM_NAMES_SQL, {
        "library_id": int(library_id), "album_key": str(album_key)}).fetchone()
    said = old_files_text([{"name": ntpath.basename(path), "state": NOT_MOVED, "reason": reason}])
    _append(connection, library_id, {
        **entry("old_file_not_moved", album={} if album is None else dict(album), files=[path], message=said),
        "id": f"old-file-{int(step_id)}", "level": "warning"})


def is_recorded(connection: Any, library_id: int, step_id: int, path: str) -> bool:
    """Whether the step's old file was handed over."""
    return connection.execute(_ONE_SQL, {
        "library_id": int(library_id), "step_id": int(step_id), "path": str(path)}).fetchone() is not None


def page(connection: Any, config: Mapping[str, object], library_id: int, *, may_write: bool, after: int,
         again: bool) -> dict[str, object]:
    """``waiting`` for whoever moves the files, with the drive's file ID as a number; none while this server may not
    change files (``may_write``): a copy of a library names files that are not its own."""
    from music_app.services.library_roots import get_library_roots

    if not may_write or cannot_be_handed(config) is not None:
        return {"files": [], "next_after": None, "open": False}
    found = waiting(connection, library_id, get_library_roots(dict(config)), after=after, again=again, config=config)
    return {**found, "files": [{**file, "object_id": None if file["object_id"] is None else int(file["object_id"])}
                               for file in found["files"]]}


def waiting(connection: Any, library_id: int, roots: Iterable[Mapping[str, object]], *, after: int = 0,
            again: bool = False, config: Mapping[str, object] | None = None) -> dict[str, object]:
    """The next files for the helper after step ``after``: {"files": [...], "next_after": step id or None, "open":
    whether any was open, given or not}. ``again``: also the ones that were in use. A file being played, one whose root is not configured now and one whose songs' new
    files cannot be seen now are left for a later request. A file whose song has lost its new file is the only whole
    copy left: it is kept for good, and scans read it again."""
    from music_app.services.library_file_changes import originals_playing

    rows = [dict(row) for row in connection.execute(_OPEN_SQL, {
        "library_id": int(library_id), "after": int(after), "again": bool(again), "limit": BATCH}).fetchall()]
    if not rows:
        return {"files": [], "next_after": None, "open": False}
    root_paths = {str(root.get("id") or ""): str(root.get("path") or "").rstrip("\\/") for root in roots}
    playing = originals_playing(connection, library_id, {str(row["path"]) for row in rows}, config=config)
    track_ids = sorted({int(track_id) for row in rows for track_id in row["track_ids"]})
    new_files: dict[int, list[str]] = {}
    if track_ids:
        for found in connection.execute(_TRACK_FILES_SQL, {"track_ids": track_ids}).fetchall():
            new_files.setdefault(int(found["track_id"]), []).append(str(found["private_path"]))
    files, left = [], []
    for row in rows:
        root_path = root_paths.get(str(row["root_id"]))
        if not root_path or str(row["path"]) in playing:
            continue
        state = _new_files_state(row["track_ids"], new_files, root_path)
        if state == "missing":
            left.append(row)
        elif state == "there":
            files.append({key: row[key] for key in (
                "step_id", "path", "volume_id", "object_id", "size_bytes", "mtime_ns")} | {"root_path": root_path})
    if left:
        lock_corrections(connection)
        for row in left:
            found = connection.execute(_ONE_SQL, {key: row[key] for key in (
                "library_id", "step_id", "path")}).fetchone()
            if found is not None and _is_open(dict(found)):  # Not settled by a report meanwhile.
                settle(connection, dict(found), KEPT, None)
    return {"files": files, "next_after": int(rows[-1]["step_id"]) if len(rows) == BATCH else None, "open": True}


def _is_open(row: Mapping[str, object]) -> bool:
    return row["state"] == WAITING or row["reason"] == IN_USE


def _new_files_state(track_ids: Iterable[int], new_files: Mapping[int, list[str]], root_path: str) -> str:
    """Whether every song that took over from the old file has a file on disk: "there", "missing", or "unseen" while
    its drive does not answer."""
    from music_app.services.library_reachability import MISSING_DELETED, missing_reason_for_path

    unseen = False
    for track_id in track_ids:
        paths = new_files.get(int(track_id), [])
        if any(os.path.isfile(path) for path in paths):
            continue
        if all(missing_reason_for_path(root_path, path) == MISSING_DELETED for path in paths):
            return "missing"
        unseen = True
    return "unseen" if unseen else "there"


def report(connection: Any, library_id: int, step_id: int, path: str, state: str,
           reason: str | None = None) -> dict[str, object]:
    """The helper's answer for one file, named as ``waiting`` gave it (its step and path); the row as it is now, with
    ``first`` True only when this is the first word on it (its Log History line is written once). ``ReportRefused`` for
    a file not open, or said to be out of its folder while the recorded file is still there."""
    from music_app.services import recycle_bin

    reasons = {recycle_bin.TOO_LARGE, recycle_bin.NO_ROOM, SWITCHED_OFF, recycle_bin.NO_BIN, IN_USE,
               recycle_bin.REFUSED}
    if state not in (IN_BIN, NOT_MOVED, KEPT, GONE, UNKNOWN) or (state == NOT_MOVED) != (reason in reasons) \
            or (state != NOT_MOVED and reason is not None):
        raise ReportRefused("not a result")
    lock_corrections(connection)
    found = connection.execute(_ONE_SQL, {
        "library_id": int(library_id), "step_id": int(step_id), "path": str(path)}).fetchone()
    if found is None:
        raise ReportRefused("no such file")
    row = dict(found)
    if (row["state"], row["reason"]) == (state, reason):
        return {**row, "first": False}  # Said again: the first answer was lost, or the file is still in use.
    if not _is_open(row):
        raise ReportRefused("already settled")
    if state in (IN_BIN, GONE, UNKNOWN) and is_recorded_file(row):
        raise ReportRefused("the file is still in its folder")
    settle(connection, row, state, reason)
    return {**row, "state": state, "reason": reason, "first": row["state"] == WAITING}


def settle(connection: Any, row: Mapping[str, object], state: str, reason: str | None) -> None:
    """The file's state, its path read by scans again unless it stays there because the bin cannot take it, and its
    finished change's queue row and Log History entry. The caller holds the queue's lock (``lock_corrections``)."""
    from music_app.services.library_file_changes import release_originals

    library_id, step_id, path = int(row["library_id"]), int(row["step_id"]), str(row["path"])
    first_failure = state == NOT_MOVED and row["state"] == WAITING
    connection.execute(_REPORT_SQL, {
        "library_id": library_id, "step_id": step_id, "path": path, "state": state, "reason": reason})
    if state != NOT_MOVED:
        release_originals(connection, library_id, step_id)
    change = None if row["change_id"] is None else connection.execute(_SETTLE_CHANGE_SQL, {
        "change_id": int(row["change_id"]), "step": str(step_id), "now": datetime.now(timezone.utc),
        "failed": first_failure, "old_file": _old_file(step_id, path, state, reason)}).fetchone()
    if change is not None:
        change = dict(change)
        connection.execute(_TELL_PAGES_SQL, {"library_id": library_id})
        if change["log_entry"] is not None:
            _append(connection, library_id, _with_old_files(change["log_entry"], change["old_files"]))
        if change["album_key"] is not None:
            recount_albums(connection, [str(change["album_key"])])
    if state == NOT_MOVED:  # One entry for one file: a file in use that the bin then cannot take has its new reason.
        _log_not_moved(connection, library_id, str(row["album_key"]), step_id, path, str(reason))
