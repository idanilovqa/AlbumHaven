"""The Edits Queue's file step: the renames a written track order makes, on disk.

Each moved file first takes a hidden temporary name in its own folder, then its new name, so files that swap
names both move. A name is never replaced: a file found at a new name stops the step, and every name changed
so far is put back. A step is recorded (its files' identities included) before its album's tags are written;
after a crash, ``roll_forward`` finds each file by its identity at its old, temporary or new name and
finishes the renames.

Only the given files are touched: no folder is listed.
"""
from __future__ import annotations

import json
import ntpath
import os
import posixpath
from collections.abc import Iterable, Mapping
from uuid import uuid4

from music_app.services.storage_devices import file_identity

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


def execute_renames(moves: list[Mapping[str, object]]) -> None:
    """Every move's file from its old name through its temporary one to its new one; on any failure every name
    is put back and ``FileStepFailed`` says why."""
    sources = {str(move["source"]) for move in moves}
    for move in moves:
        target = str(move["target"])
        if target not in sources and os.path.lexists(target):
            raise FileStepFailed(f"Renaming {_name(str(move['source']))} to {_name(target)} would replace another file.")
    done: list[tuple[str, str]] = []
    try:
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
        raise


def roll_forward(moves: list[Mapping[str, object]]) -> None:
    """Finish a recorded step a crash interrupted: each file, found by its identity at its old, temporary or new
    name, ends at its new name. A file found nowhere, or without an identity to find it by, stops it."""
    def holds(path: str, move: Mapping[str, object]) -> bool:
        identity = _identity(path)
        return identity is not None and identity == (move["volume_id"], move["object_id"])

    for move in moves:
        if move["volume_id"] is None:
            raise FileStepFailed(f"{_name(str(move['source']))} cannot be found again: its drive has no file IDs.")
    places = []
    for move in moves:
        place = next((key for key in ("target", "temp", "source") if holds(str(move[key]), move)), None)
        if place is None:
            raise FileStepFailed(f"{_name(str(move['source']))} is no longer in its folder.")
        places.append(place)
    try:
        for move, place in zip(moves, places):
            if place == "source":
                _rename(str(move["source"]), str(move["temp"]))
        for move, place in zip(moves, places):
            if place != "target":
                _rename(str(move["temp"]), str(move["target"]))
    except OSError as error:
        raise FileStepFailed(f"The renames could not be finished: {error.strerror or error}.") from error


# The step's record, on the caller's connection: one keyed statement each.
_RECORD_SQL = """
    insert into library.musicbrainz_file_steps (library_id, album_key, kind, moves, request_id)
    values (%(library_id)s, %(album_key)s, %(kind)s, %(moves)s::jsonb, %(request_id)s::uuid)
    returning id
"""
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


def repoint_renamed(connection, moves: list[Mapping[str, object]]) -> int:
    """Give each renamed file's track and file rows its new path and relative path, through its temporary name
    so files that swapped names both move; returns how many moved. The caller holds the publication lock."""
    from music_app.services.moved_track_files import repoint_track_files

    relative = {str(_mapping(row)["private_path"]): str(_mapping(row)["relative_path"] or "")
                for row in connection.execute(_RELATIVE_PATHS_SQL,
                                              {"paths": [str(move["source"]) for move in moves]}).fetchall()}

    def renamed(move):
        old = relative.get(str(move["source"]))
        if not old:
            return None
        return _paths(old).join(_paths(old).dirname(old), _name(str(move["target"])))

    repoint_track_files(connection, [{"old_path": move["source"], "new_path": move["temp"]} for move in moves])
    return len(repoint_track_files(connection, [
        {"old_path": move["temp"], "new_path": move["target"], "relative_path": renamed(move)} for move in moves]))


# A planned rename step's tag save: completed, its renames are finished; never received or undone, it is cancelled;
# still in progress (or in recovery), it waits.
_SAVE_DONE = frozenset({"completed"})
_SAVE_GONE = frozenset({None, "rolled_back", "reconciled_external"})


class FileStepsPostgres:
    """The writer's file steps: recorded, run under a media-write reservation with the watcher's events for their
    files suppressed, and finished in the transaction that repoints their tracks."""

    def __init__(self, config: Mapping[str, object], *, connect=None) -> None:
        from music_app.services.postgres_connections import leased_connection

        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection

    def record(self, *, library_id: int, album_key: str, kind: str, moves, request_id: str | None) -> int:
        with self._connect(self._database_url) as connection:
            return record_step(connection, library_id=library_id, album_key=album_key, kind=kind, moves=moves,
                               request_id=request_id)

    def finish(self, step_id: int, state: str, reason: str | None = None) -> bool:
        with self._connect(self._database_url) as connection:
            return finish_step(connection, step_id, state, reason)

    def rename(self, step_id: int, moves: list[Mapping[str, object]], files=execute_renames) -> str | None:
        """Rename the step's files with ``files`` (``execute_renames``, or ``roll_forward`` in recovery) and repoint
        their tracks; the readable reason it failed, or None. A failure past the renames leaves it planned."""
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.library_watch_suppression import suppress_library_watch_events
        from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
        from music_app.services.save_tasks import (
            acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys)

        paths = {str(move[key]) for move in moves for key in ("source", "temp", "target")}
        reservation = acquire_structural_tag_edit_reservation(structural_tag_edit_resource_keys(None, paths))
        try:
            with suppress_library_watch_events(paths):
                try:
                    files(moves)
                except FileStepFailed as error:
                    self.finish(step_id, "failed", str(error))
                    return str(error)
                with self._connect(self._database_url) as connection:
                    connection.execute(inventory_publication_advisory_lock_sql())
                    repoint_renamed(connection, moves)
                    finish_step(connection, step_id, "done")
        finally:
            if reservation is not None:
                reservation.release()
        queue_journaled_relation_drain(self._config)
        return None

    def recover(self) -> list[tuple[int, str | None]]:
        """Finish or cancel the planned steps a crash left, by their tag save's outcome; (step, reason) for each
        one resolved. Run only by the writer's own task, between albums."""
        from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

        with self._connect(self._database_url) as connection:
            steps = planned_steps(connection)
        if not steps:
            return []
        statuses = PostgresTagEditIntentRepository(self._config).request_statuses(
            [str(step["request_id"]) for step in steps if step["request_id"]])
        resolved = []
        for step in steps:
            status = statuses.get(str(step["request_id"])) if step["request_id"] else None
            if step["kind"] == "rename" and status in _SAVE_DONE:
                resolved.append((int(step["id"]), self.rename(int(step["id"]), list(step["moves"]), roll_forward)))
            elif step["kind"] == "rename" and status in _SAVE_GONE:
                self.finish(int(step["id"]), "cancelled")
                resolved.append((int(step["id"]), None))
        return resolved
