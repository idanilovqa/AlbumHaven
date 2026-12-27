"""The files the app replaced or took out of the library, and what became of each (library.replaced_files).

A step publishes its change first; ``move_to_bin`` then puts the old file in the Recycle Bin, as one more file
operation of the step, and ``record`` stores the outcome in the transaction that ends the step. Until then scans leave
the file's path alone (its 'original' handoff), and go on doing so for a file the bin cannot take. A file in use leaves
its step open, and the writer's retry of open steps tries it again. Every statement is keyed.

The finished split or conversion itself (library.replaced_file_changes) holds what became of each old file, for its
Edits Queue row and its Log History entry: ``record`` starts it, ``log_change`` writes the entry, and an outcome that
changes later writes both again.
"""
from __future__ import annotations

import json
import ntpath
import os
import sys
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from music_app.services.musicbrainz_corrections_postgres import leaving_hour_sql
from music_app.services.recycle_bin import GONE, KEPT, NOT_MOVED, SWITCHED_OFF, UNSUPPORTED, is_recorded_file, take
from music_app.services.replaced_file_texts import old_files_text

_RECORD_SQL = """
    insert into library.replaced_files (
      library_id, path_key, path, root_id, album_key, kind, step_id, volume_id, object_id, size_bytes, mtime_ns,
      change_id, state, reason)
    select %(library_id)s, library.local_path_key(%(path)s), %(path)s, %(root_id)s, %(album_key)s, %(kind)s,
           %(step_id)s, %(volume_id)s, %(object_id)s, %(size_bytes)s, %(mtime_ns)s, %(change_id)s, %(state)s, %(reason)s
    on conflict (library_id, path_key) do update
      set path = excluded.path, root_id = excluded.root_id, album_key = excluded.album_key, kind = excluded.kind,
          step_id = excluded.step_id, volume_id = excluded.volume_id, object_id = excluded.object_id,
          size_bytes = excluded.size_bytes, mtime_ns = excluded.mtime_ns, change_id = excluded.change_id,
          state = excluded.state, reason = excluded.reason, recorded_at = now()
"""
_ONE_SQL = """
    select change_id, state, reason from library.replaced_files
    where library_id = %(library_id)s and path_key = library.local_path_key(%(path)s) and step_id = %(step_id)s
"""
# The change of a step's old file, while its album is in the library. Its other files join it by the write's run; the
# same change written again later starts anew.
_START_CHANGE_SQL = """
    insert into library.replaced_file_changes as change (
      library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, made, run_id,
      old_files, search_text)
    select albums.library_id, albums.album_key, %(field)s, %(disc_number)s, %(track_number)s, %(current_value)s,
           %(proposed_value)s, %(kind)s, %(made)s, %(run_id)s::uuid, %(old_file)s::jsonb,
           -- What its queue row was found by, so a search still finds it (0774). Read by the row's own key.
           (select correction.search_text from library.local_album_musicbrainz_correction_rows correction
            where correction.library_id = albums.library_id and correction.album_key = albums.album_key
              and correction.field = %(field)s and correction.disc_number = %(disc_number)s
              and correction.track_number = %(track_number)s and correction.current_value = %(current_value)s
              and correction.proposed_value = %(proposed_value)s limit 1)
    from library.local_albums albums
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
    on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value) do update
      set old_files = case when change.run_id = excluded.run_id then change.old_files || excluded.old_files
                           else excluded.old_files end,
          log_entry = case when change.run_id = excluded.run_id then change.log_entry end,
          cleared_at = case when change.run_id = excluded.run_id then change.cleared_at end,
          run_id = excluded.run_id, made = excluded.made
    returning id
"""
# What became of one old file, on its change. The change leaves the queue 7 days after its last file was settled, and
# never by itself while one could not be moved; a failure first heard of now is shown even where the change
# was cleared before.
_SETTLE_CHANGE_SQL = f"""
    update library.replaced_file_changes change
    set old_files = settled.old_files,
        leaves_at = case when exists (select 1 from jsonb_each(settled.old_files) file
                                      where file.value ->> 'state' = 'not_moved') then 'infinity'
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
_KEEP_LOG_ENTRY_SQL = "update library.replaced_file_changes set log_entry = %(entry)s::jsonb where id = %(change_id)s"
_ALBUM_NAMES_SQL = """
    select albums.title as album_title,
           (select artists.name from library.local_artists artists where artists.id = albums.artist_id) as artist_name
    from library.local_albums albums where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
"""


def move_to_bin(config: Mapping[str, object], file: Mapping[str, object], *, platform: str = sys.platform,
                windows=None) -> tuple[str, str | None] | None:
    """Put a step's old file (``musicbrainz_file_steps.plan_removal``, its ``root_id`` and ``root_path``) in the Recycle
    Bin: what became of it (state, reason), or None when its drive does not answer. Only after its change is published
    and checked, with no database connection held. It stays in its folder on a system without a bin the app knows, and
    unless the server's switch (ALBUM_HAVEN_RECYCLE_BIN_ENABLED) is on."""
    recorded = {"path": str(file["source"]), "root_path": file.get("root_path") or "", "volume_id": file.get("volume_id"),
                "object_id": file.get("object_id"), "size_bytes": file.get("size"), "mtime_ns": file.get("mtime_ns")}
    cannot = (UNSUPPORTED if platform != "win32"
              else None if config.get("ALBUM_HAVEN_RECYCLE_BIN_ENABLED") is True else SWITCHED_OFF)
    if cannot is None and recorded["size_bytes"] is not None:
        return take(recorded, windows)
    if not os.path.lexists(recorded["path"]):
        return GONE, None
    if recorded["size_bytes"] is None or not is_recorded_file(recorded):
        return KEPT, None  # Another file has its name.
    return NOT_MOVED, cannot


def record(connection: Any, *, library_id: int, album_key: str, kind: str, step_id: int, file: Mapping[str, object],
           state: str, reason: str | None = None, queue_row: Mapping[str, object] | None = None) -> bool:
    """Store what became of a step's old file, and with it its finished change's queue row and Log History entry; its
    path is read by scans again unless the file stays there because the bin cannot take it. ``queue_row``: the Edits
    Queue row whose change this was, with the ``run_id`` of its write and the format it ``made``. True when a finished
    change now says something else, so its album's queue counts are due; the same outcome again changes nothing."""
    from music_app.services.library_file_changes import release_originals

    path = str(file["source"])
    key = {"library_id": int(library_id), "path": path, "step_id": int(step_id)}
    before = connection.execute(_ONE_SQL, key).fetchone()
    before = None if before is None else dict(before)
    if before is not None and (before["state"], before["reason"]) == (state, reason):
        return False
    old_file = json.dumps({str(int(step_id)): {"name": ntpath.basename(path), "state": state, "reason": reason}})
    change_id = None if before is None else before["change_id"]
    if before is None and queue_row is not None:
        started = connection.execute(_START_CHANGE_SQL, {
            **{name: queue_row[name] for name in ("field", "disc_number", "track_number", "current_value",
                                                  "proposed_value", "kind", "run_id")},
            "made": queue_row.get("made"), "library_id": int(library_id), "album_key": str(album_key),
            "old_file": old_file}).fetchone()
        change_id = None if started is None else dict(started)["id"]
    connection.execute(_RECORD_SQL, {
        **key, "root_id": str(file["root_id"]), "album_key": str(album_key), "kind": kind,
        "volume_id": file.get("volume_id"), "object_id": file.get("object_id"), "size_bytes": file.get("size"),
        "mtime_ns": file.get("mtime_ns"), "change_id": change_id, "state": state, "reason": reason})
    if state != NOT_MOVED:
        release_originals(connection, library_id, step_id)
    change = None if change_id is None else connection.execute(_SETTLE_CHANGE_SQL, {
        "change_id": int(change_id), "step": str(int(step_id)), "now": datetime.now(timezone.utc),
        "failed": state == NOT_MOVED and before is None, "old_file": old_file}).fetchone()
    change = None if change is None else dict(change)
    if change is not None and change["log_entry"] is not None:
        _append(connection, library_id, _with_old_files(change["log_entry"], change["old_files"]))
    if state == NOT_MOVED:  # One entry for one file: a file in use that the bin then cannot take has its new reason.
        _log_not_moved(connection, library_id, album_key, step_id, path, str(reason))
    return change is not None and change["album_key"] is not None


def log_change(connection: Any, *, library_id: int, album_key: str, queue_row: Mapping[str, object],
               entry: Mapping[str, object]) -> None:
    """Write the Log History ``entry`` of a finished split or conversion, ending in what is known of its old files, and
    keep it, so that it is written again when that changes."""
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
    """Whether something is stored of the step's old file already (it was in use)."""
    return connection.execute(_ONE_SQL, {
        "library_id": int(library_id), "step_id": int(step_id), "path": str(path)}).fetchone() is not None
