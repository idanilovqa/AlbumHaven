"""The files the app replaced or took out of the library, on their way to the Recycle Bin (library.replaced_files).

A step publishes its change first; ``hand_over`` then records the old file here, in the transaction that finishes the
step, and the file stays in its folder, ignored by scans (its path's 'original' handoff). ``waiting`` gives a helper in
the signed-in desktop session a few files at a time, each only while the songs' new files are there and nobody plays
it; ``report`` takes its answer (services/recycle_bin.take). The path is read by scans again once the file is out of
its folder, or left there for good; a file the bin cannot take stays ignored. Every statement is keyed.
"""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Mapping
from typing import Any

from music_app.services.recycle_bin import (
    GONE, IN_BIN, IN_USE, KEPT, NOT_MOVED, SWITCHED_OFF, UNKNOWN, UNSUPPORTED, is_recorded_file)

WAITING = "waiting"
# The most files one request of the helper is given.
BATCH = 10

_HAND_OVER_SQL = """
    insert into library.replaced_files as held (
      library_id, path_key, path, root_id, album_key, kind, step_id, volume_id, object_id, size_bytes, mtime_ns,
      track_ids, queue_row, state, reason, reported_at)
    select %(library_id)s, library.local_path_key(%(path)s), %(path)s, %(root_id)s, %(album_key)s, %(kind)s,
           %(step_id)s, %(volume_id)s, %(object_id)s, %(size_bytes)s, %(mtime_ns)s,
           coalesce((select array_agg(tracks.id order by tracks.id) from library.local_tracks tracks
                     where tracks.library_id = %(library_id)s and tracks.track_key = any(%(new_paths)s::text[])),
                    '{}'),
           %(queue_row)s::jsonb, %(state)s, %(reason)s, case when %(state)s = 'waiting' then null else now() end
    on conflict (library_id, path_key) do update
      set path = excluded.path, root_id = excluded.root_id, album_key = excluded.album_key, kind = excluded.kind,
          step_id = excluded.step_id, volume_id = excluded.volume_id, object_id = excluded.object_id,
          size_bytes = excluded.size_bytes, mtime_ns = excluded.mtime_ns, track_ids = excluded.track_ids,
          queue_row = excluded.queue_row, state = excluded.state, reason = excluded.reason,
          created_at = now(), reported_at = excluded.reported_at
      where held.step_id <> excluded.step_id
"""
# A page of the partial index on the open files; ``again`` adds the ones that were in use at the last start.
_OPEN_SQL = """
    select library_id, step_id, path, root_id, kind, volume_id, object_id, size_bytes, mtime_ns, track_ids, state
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
    select library_id, step_id, path, root_id, kind, volume_id, object_id, size_bytes, mtime_ns, track_ids, state,
           reason
    from library.replaced_files
    where library_id = %(library_id)s and path_key = library.local_path_key(%(path)s)
      and step_id = %(step_id)s for update
"""
_REPORT_SQL = """
    update library.replaced_files set state = %(state)s, reason = %(reason)s, reported_at = now()
    where library_id = %(library_id)s and path_key = library.local_path_key(%(path)s)
      and step_id = %(step_id)s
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
              cannot: str | None = None) -> None:
    """Record a published step's old file (``musicbrainz_file_steps.plan_removal`` and its ``root_id``) for the helper,
    or, with ``cannot``, as one that stays in its folder for that reason. A second time for one step changes nothing."""
    connection.execute(_HAND_OVER_SQL, {
        "library_id": int(library_id), "path": str(file["source"]), "root_id": str(file["root_id"]),
        "album_key": str(album_key), "kind": kind, "step_id": int(step_id), "volume_id": file.get("volume_id"),
        "object_id": file.get("object_id"), "size_bytes": int(file["size"]), "mtime_ns": int(file["mtime_ns"]),
        "new_paths": [str(path) for path in new_paths],
        "queue_row": None if queue_row is None else json.dumps(dict(queue_row)),
        "state": WAITING if cannot is None else NOT_MOVED, "reason": cannot})


def is_recorded(connection: Any, library_id: int, step_id: int, path: str) -> bool:
    """Whether the step's old file was handed over."""
    return connection.execute(_ONE_SQL, {
        "library_id": int(library_id), "step_id": int(step_id), "path": str(path)}).fetchone() is not None


def waiting(connection: Any, library_id: int, roots: Iterable[Mapping[str, object]], *, after: int = 0,
            again: bool = False, config: Mapping[str, object] | None = None) -> dict[str, object]:
    """The next files for the helper after step ``after``: {"files": [...], "next_after": step id or None}. ``again``:
    also the ones that were in use. A file being played, one whose root is not configured now and one whose songs' new
    files cannot be seen now are left for a later request. A file whose song has lost its new file is the only whole
    copy left: it is kept for good, and scans read it again."""
    from music_app.services.library_file_changes import originals_playing

    rows = [dict(row) for row in connection.execute(_OPEN_SQL, {
        "library_id": int(library_id), "after": int(after), "again": bool(again), "limit": BATCH}).fetchall()]
    if not rows:
        return {"files": [], "next_after": None}
    root_paths = {str(root.get("id") or ""): str(root.get("path") or "").rstrip("\\/") for root in roots}
    playing = originals_playing(connection, library_id, {str(row["path"]) for row in rows}, config=config)
    track_ids = sorted({int(track_id) for row in rows for track_id in row["track_ids"]})
    new_files: dict[int, list[str]] = {}
    if track_ids:
        for found in connection.execute(_TRACK_FILES_SQL, {"track_ids": track_ids}).fetchall():
            new_files.setdefault(int(found["track_id"]), []).append(str(found["private_path"]))
    files = []
    for row in rows:
        root_path = root_paths.get(str(row["root_id"]))
        if not root_path or str(row["path"]) in playing:
            continue
        state = _new_files_state(row["track_ids"], new_files, root_path)
        if state == "missing":
            settle(connection, row, KEPT, None)
        elif state == "there":
            files.append({key: row[key] for key in (
                "step_id", "path", "volume_id", "object_id", "size_bytes", "mtime_ns")} | {"root_path": root_path})
    return {"files": files, "next_after": int(rows[-1]["step_id"]) if len(rows) == BATCH else None}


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
    found = connection.execute(_ONE_SQL, {
        "library_id": int(library_id), "step_id": int(step_id), "path": str(path)}).fetchone()
    if found is None:
        raise ReportRefused("no such file")
    row = dict(found)
    if row["state"] != WAITING and row["reason"] != IN_USE:
        if (row["state"], row["reason"]) == (state, reason):
            return {**row, "first": False}  # Said again: the answer to the first time was lost.
        raise ReportRefused("already settled")
    if state in (IN_BIN, GONE, UNKNOWN) and is_recorded_file(row):
        raise ReportRefused("the file is still in its folder")
    settle(connection, row, state, reason)
    return {**row, "state": state, "reason": reason, "first": row["state"] == WAITING}


def settle(connection: Any, row: Mapping[str, object], state: str, reason: str | None) -> None:
    """The file's state, and its path read by scans again unless it stays there because the bin cannot take it."""
    from music_app.services.library_file_changes import release_originals

    keyed = {"library_id": int(row["library_id"]), "step_id": int(row["step_id"])}
    connection.execute(_REPORT_SQL, {**keyed, "path": str(row["path"]), "state": state, "reason": reason})
    if state != NOT_MOVED:
        release_originals(connection, keyed["library_id"], keyed["step_id"])
