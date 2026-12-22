"""Undo from Log History of an Edits Queue write.

A Log History entry that names its write (``undo_ref``) offers Undo. Each kind puts back only what its own write
changed, read from that write's record by its id:

- Tags (``tags:<id>``): per file and field, the value the file held before the write, through an Edit Tags save. A
  field that still holds the value the write left goes back; the file's other fields and other changes stay. A field
  changed again since goes back only once the user is asked, naming its value now and the old one.
- File names and moves (``steps:<ids>``): each file from where it is now back to its old path, whatever tag or content
  edits came later. A file renamed or moved again since (its track's file is elsewhere) goes back only once asked.
- CUE sheets (``cue_sheet:<id>`` written by the app; ``cue_tags:<ids>``, corrections written into a sheet): the sheet
  as it was before, byte for byte (removed when there was none). A sheet edited since goes back only once asked, as
  the later edits are lost.

Undo is refused only when it cannot be done: a file gone or not found, or its old name taken by another file, which
is never replaced. The reason says which. Every check runs again at the click, under the album's lock: an answer
given to values that changed since is asked again (its ``token`` no longer matches). An undo writes one Log History
entry and its undone mark in one statement. Splits and removed broken files name no write: they have no Undo.

Bounded: one keyed read of the write's record, the write's own files read or moved, one statement recording it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import ntpath
import os
import re
import weakref
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from music_app.services import musicbrainz_history as history
from music_app.services.log_history_postgres import APPEND_CTE, append_params
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte

_REF = re.compile(r"^(tags|steps|cue_sheet|cue_tags):([0-9]{1,19}(?:,[0-9]{1,19}){0,99})$")
# The Edit Tags fields a tag write records, as Log History names them.
_FIELD_LABELS = {"album": "Album", "album_artist": "Album artist", "title": "Title", "artist": "Artist", "year": "Year",
                 "track_number": "Track number", "disc_number": "Disc number", "total_discs": "Disc total",
                 "disc_subtitle": "Disc subtitle"}
# File steps whose files go back by name (a track order's renames, a bonus disc's moves into disc folders), and the
# found tracks' relocations, which may cross drives.
_RENAMED = frozenset({"rename", "move"})
_RELOCATED = "relocate"

NOT_RECORDED = "This write is no longer recorded, so it cannot be undone."


def parse_ref(value: object) -> tuple[str, list[int]] | None:
    """An entry's ``undo_ref`` as (kind, record ids), or None when it names none."""
    match = _REF.match(value) if isinstance(value, str) else None
    return (match.group(1), [int(part) for part in match.group(2).split(",")]) if match else None


def ref(kind: str, ids) -> str | None:
    ids = [int(value) for value in ids]
    return f"{kind}:{','.join(str(value) for value in ids)}" if ids else None


# -- The album's lock --------------------------------------------------------------------------------------------------

_ALBUM_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


class album_lock:  # noqa: N801 - used as ``async with album_lock(key)``
    """One album's writes and undos one at a time in the writer's process (the only one that writes files)."""

    def __init__(self, album_key: str) -> None:
        self._key = str(album_key)
        self._lock: asyncio.Lock | None = None

    async def __aenter__(self):
        lock = _ALBUM_LOCKS.get(self._key)
        if lock is None:
            lock = _ALBUM_LOCKS[self._key] = asyncio.Lock()
        self._lock = lock
        await lock.acquire()
        return self

    async def __aexit__(self, *_exc) -> None:
        assert self._lock is not None
        self._lock.release()
        self._lock = None


# -- Recording a tag write -------------------------------------------------------------------------------------------

def read_fields(updates: Mapping[str, Mapping[str, object]], read=None) -> dict[str, dict[str, str]]:
    """Each updated file's written fields as the file holds them now ({path: {field: value}}); a file that cannot be
    read is left out (its write is then not recorded for Undo)."""
    from music_app.services.metadata import read_editable_tag_values

    read = read or read_editable_tag_values
    values: dict[str, dict[str, str]] = {}
    for path, fields in updates.items():
        wanted = {str(field) for field in fields if field in _FIELD_LABELS}
        try:
            found = read(Path(path), wanted)
        except Exception:
            continue
        values[str(path)] = {field: str(found.get(field) or "") for field in wanted}
    return values


_RECORD_TAG_WRITE_SQL = """
    with write as (
      insert into library.musicbrainz_tag_writes (library_id, album_key, written_at)
      values (%(library_id)s, %(album_key)s, now()) returning id
    ), fields as (
      insert into library.musicbrainz_tag_write_fields (write_id, track_id, path, field, old_value, new_value)
      select write.id, changed.track_id, changed.path, changed.field, changed.old_value, changed.new_value
      from write, jsonb_to_recordset(%(fields)s::jsonb) as changed(
        track_id bigint, path text, field text, old_value text, new_value text)
    )
    select id from write
"""


def tag_write_fields(before: Mapping[str, Mapping[str, str]], after: Mapping[str, Mapping[str, str]],
                     track_ids: Mapping[str, int]) -> list[dict[str, object]]:
    """The fields a write changed, per file of a known track: read before it and read back after it."""
    changed = []
    for path, old in before.items():
        new, track_id = after.get(path), track_ids.get(path)
        if new is None or track_id is None:
            continue
        for field, value in old.items():
            if field in new and new[field] != value:
                changed.append({"track_id": int(track_id), "path": path, "field": field, "old_value": value,
                                "new_value": new[field]})
    return changed


def record_tag_write(config: Mapping[str, object], *, library_id: int, album_key: str,
                     fields: list[Mapping[str, object]], connect=None) -> str | None:
    """Record one album's tag write for Undo; its ``undo_ref``, or None when nothing changed or it was not recorded
    (the write itself stands)."""
    if not fields:
        return None
    from music_app.services.postgres_connections import leased_connection

    try:
        with (connect or leased_connection)(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
            row = connection.execute(_RECORD_TAG_WRITE_SQL, {"library_id": int(library_id),
                                                             "album_key": str(album_key),
                                                             "fields": json.dumps(list(fields))}).fetchone()
    except Exception:
        return None
    return ref("tags", [_mapping(row)["id"]])


# -- Reading a write's record ----------------------------------------------------------------------------------------

def _album_sql(alias: str) -> str:
    return f"""(select albums.title from library.local_albums albums
             where albums.library_id = {alias}.library_id and albums.album_key = {alias}.album_key) as album_title,
           (select artists.name from library.local_albums albums
             join library.local_artists artists on artists.id = albums.artist_id
             where albums.library_id = {alias}.library_id and albums.album_key = {alias}.album_key) as artist_name,
           exists (select 1 from library.musicbrainz_undone_writes undone
                   where undone.library_id = {alias}.library_id and undone.undo_ref = %(undo_ref)s) as undone"""


# Each read names the write by its id in the active library; the primary keys and the track files' track index
# answer them.
_TAG_WRITE_SQL = _active_library_cte() + f"""
    select write.library_id, write.album_key, fields.track_id, fields.path, fields.field, fields.old_value,
           fields.new_value,
           (select files.private_path from library.local_track_files files
            where files.track_id = fields.track_id and files.scan_cache_stale is false
            order by files.id limit 1) as current_path,
           {_album_sql("write")}
    from library.musicbrainz_tag_writes write
    join active_library on active_library.library_id = write.library_id
    join library.musicbrainz_tag_write_fields fields on fields.write_id = write.id
    where write.id = %(ids)s[1]
    order by fields.path, fields.field
"""
_STEPS_SQL = _active_library_cte() + f"""
    select step.id, step.library_id, step.album_key, step.kind, step.state, step.moves, {_album_sql("step")}
    from library.musicbrainz_file_steps step
    join active_library on active_library.library_id = step.library_id
    where step.id = any(%(ids)s::bigint[])
    order by step.id
"""
# A moved file found again by its track.
_TRACK_PATHS_SQL = """
    select distinct on (files.track_id) files.track_id, files.private_path
    from library.local_track_files files
    where files.track_id = any(%(track_ids)s::bigint[]) and files.scan_cache_stale is false
    order by files.track_id, files.id
"""
_CUE_SHEET_SQL = _active_library_cte() + f"""
    select written.id, written.library_id, written.album_key, written.cue_path, written.audio_path, written.content,
           written.previous_content as previous, written.tracks, {_album_sql("written")}
    from library.musicbrainz_written_cue_sheets written
    join active_library on active_library.library_id = written.library_id
    where written.id = %(ids)s[1]
"""
_CUE_TAGS_SQL = _active_library_cte() + f"""
    select sheet.id, sheet.library_id, sheet.album_key, sheet.cue_path, sheet.previous_content as previous,
           sheet.content, {_album_sql("sheet")}
    from library.musicbrainz_cue_sheet_writes sheet
    join active_library on active_library.library_id = sheet.library_id
    where sheet.id = any(%(ids)s::bigint[])
    order by sheet.id
"""
# The undo's Log History entry and its undone mark, in one statement: no undo without its entry.
_UNDONE_SQL = f"""
    with {APPEND_CTE}
    insert into library.musicbrainz_undone_writes (library_id, undo_ref, undone_at, undone_by_account_id)
    values (%(library_id)s, %(undo_ref)s, now(), %(actor)s)
    on conflict (library_id, undo_ref) do nothing
"""
# The undone mark alone, beside a statement that writes the entry (the CUE sheet's undo).
UNDONE_MARK_CTE = """undone_mark as (
      insert into library.musicbrainz_undone_writes (library_id, undo_ref, undone_at, undone_by_account_id)
      select %(library_id)s, %(undo_ref)s, now(), %(actor)s where %(undo_ref)s::text is not null
      on conflict (library_id, undo_ref) do nothing
    )"""


def _mapping(row: object) -> Mapping[str, object]:
    return row if isinstance(row, Mapping) else {str(key): row[key] for key in row.keys()}


def _name(path: object) -> str:
    return ntpath.basename(str(path))


def _folder(path: object) -> str:
    return _name(ntpath.dirname(str(path)))


def _token(questions: list[Mapping[str, object]]) -> str:
    return hashlib.sha256(json.dumps(questions, sort_keys=True).encode()).hexdigest()


def _read_bytes(path: str) -> bytes | None:
    try:
        return Path(path).read_bytes()
    except OSError:
        return None


class HistoryUndo:
    """Assess and perform Undo of one Log History entry's write. ``write_tags`` saves tag updates through the Edit
    Tags pipeline (the corrections writer's own save); the other collaborators default to the app's."""

    def __init__(self, config: Mapping[str, object], *, connect=None, read=None, exists=os.path.lexists,
                 file_steps=None, one_file=None,
                 write_tags: Callable[..., Awaitable[bool]] | None = None) -> None:
        from music_app.services.postgres_connections import leased_connection

        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection
        self._read = read
        self._exists = exists
        self._file_steps = file_steps
        self._one_file = one_file
        self._write_tags = write_tags

    # -- What an undo would do -----------------------------------------------------------------------------------

    def load(self, undo_ref: str) -> dict[str, object] | None:
        """The write's record (one keyed read, two for moved files), or None when the entry names none."""
        parsed = parse_ref(undo_ref)
        if parsed is None:
            return None
        kind, ids = parsed
        sql = {"tags": _TAG_WRITE_SQL, "steps": _STEPS_SQL, "cue_sheet": _CUE_SHEET_SQL, "cue_tags": _CUE_TAGS_SQL}[kind]
        with self._connect(self._database_url) as connection:
            rows = [dict(_mapping(row)) for row in connection.execute(
                sql, {"ids": ids, "undo_ref": undo_ref}).fetchall()]
            if kind == "steps" and rows:
                for row in rows:
                    row["moves"] = row["moves"] if isinstance(row["moves"], list) else json.loads(str(row["moves"]))
                track_ids = sorted({int(move["track_id"]) for row in rows for move in row["moves"]
                                    if move.get("track_id") is not None})
                found = {int(_mapping(row)["track_id"]): str(_mapping(row)["private_path"])
                         for row in connection.execute(_TRACK_PATHS_SQL, {"track_ids": track_ids}).fetchall()} \
                    if track_ids else {}
                for row in rows:
                    for move in row["moves"]:
                        if move.get("track_id") is not None:
                            move["current"] = found.get(int(move["track_id"]))
        if not rows or (kind != "tags" and len(rows) != len(ids)):
            return {"kind": kind, "ids": ids, "undo_ref": undo_ref, "rows": [], "album_key": None}
        first = rows[0]
        return {"kind": kind, "ids": ids, "undo_ref": undo_ref, "rows": rows, "library_id": int(first["library_id"]),
                "album_key": str(first["album_key"]), "undone": bool(first["undone"]),
                "album": {"album_title": first.get("album_title"), "artist_name": first.get("artist_name")}}

    def plan(self, record: Mapping[str, object]) -> dict[str, object]:
        """What Undo would do now: {"state": "undone" | "refused" | "ready", "reason", "questions", "token"} with the
        work it would do (``work``, not sent to the browser)."""
        if record.get("undone"):
            return {"state": "undone"}
        if not record["rows"]:
            return {"state": "refused", "reason": NOT_RECORDED}
        planner = {"tags": self._plan_tags, "steps": self._plan_steps, "cue_sheet": self._plan_sheets,
                   "cue_tags": self._plan_sheets}[str(record["kind"])]
        plan = planner(record)
        if plan["state"] == "ready":
            plan["token"] = _token(plan["questions"])
        return plan

    def _plan_tags(self, record) -> dict[str, object]:
        from music_app.services.metadata import read_editable_tag_values

        read = self._read or read_editable_tag_values
        by_file: dict[str, list[Mapping[str, object]]] = {}
        for row in record["rows"]:
            current = row.get("current_path")
            if not current or not self._exists(str(current)):
                return {"state": "refused",
                        "reason": f"{_name(row['path'])} is no longer in the library, so no tags were put back."}
            by_file.setdefault(str(current), []).append(row)
        several = len(by_file) > 1
        updates: dict[str, dict[str, str]] = {}
        questions, changes = [], []
        for path, rows in by_file.items():
            try:
                now = read(Path(path), {str(row["field"]) for row in rows})
            except Exception:
                return {"state": "refused", "reason": f"{_name(path)} could not be read, so no tags were put back."}
            for row in rows:
                field, old, new = str(row["field"]), str(row["old_value"]), str(row["new_value"])
                value = str(now.get(field) or "")
                if value == old:
                    continue  # Already as before the write.
                label = _FIELD_LABELS[field]
                if several:
                    label = f"{_name(path)}: {label}"
                if value != new:
                    questions.append({"label": label, "current": value, "old": old,
                                      "message": f"{label} was changed to '{value}' after this. Put back '{old}'?"})
                updates.setdefault(path, {})[field] = old
                changes.append(f"{label}: {value} → {old}")
        return {"state": "ready", "questions": questions,
                "work": {"updates": updates, "changes": changes}}

    def _plan_steps(self, record) -> dict[str, object]:
        kinds = {str(row["kind"]) for row in record["rows"]}
        if not kinds <= _RENAMED | {_RELOCATED} or len(kinds) != 1 \
                or any(row["state"] != "done" for row in record["rows"]):
            return {"state": "refused", "reason": "These files were not moved by a finished step, so they cannot be "
                                                  "moved back."}
        moves, questions = [], []
        for row in record["rows"]:
            for move in row["moves"]:
                source, target = str(move["source"]), str(move["target"])
                current = move.get("current") if "current" in move else (target if self._exists(target) else None)
                if not current or not self._exists(str(current)):
                    return {"state": "refused",
                            "reason": f"{_name(target)} can no longer be found, so nothing was moved back."}
                if str(current) != target:
                    questions.append({"label": _name(source), "current": str(current), "old": source,
                                      "message": f"{_name(source)} was moved or renamed again after this, to "
                                                 f"{_folder(current)}. Move it back from there?"})
                moves.append({"source": str(current), "target": source,
                              "track_id": move.get("track_id")})
        leaving = {move["source"] for move in moves}
        for move in moves:
            if move["target"] not in leaving and self._exists(move["target"]):
                return {"state": "refused", "reason": f"Another file is already named {_name(move['target'])}, so "
                                                      "nothing was moved back."}
        return {"state": "ready", "questions": questions,
                "work": {"moves": moves, "relocated": kinds == {_RELOCATED}}}

    def _plan_sheets(self, record) -> dict[str, object]:
        sheets, questions = [], []
        for row in record["rows"]:
            path = str(row["cue_path"])
            current = _read_bytes(path)
            if current is None:
                return {"state": "refused", "reason": f"{_name(path)} is no longer there, so it was not put back."}
            if current != bytes(row["content"]):
                questions.append({"label": _name(path), "current": hashlib.sha256(current).hexdigest(), "old": "",
                                  "message": f"{_name(path)} was edited after this. Putting it back loses those "
                                             "edits."})
            sheets.append({**row, "expected": current})
        return {"state": "ready", "questions": questions, "work": {"sheets": sheets}}

    def assess(self, undo_ref: str) -> dict[str, object] | None:
        """The entry's Undo as the browser shows it on select, or None when it has none."""
        record = self.load(undo_ref)
        if record is None:
            return None
        return _shown(self.plan(record))

    # -- Undo ----------------------------------------------------------------------------------------------------

    async def undo(self, undo_ref: str, *, actor_account_id: int | None, confirm: str | None = None,
                   run=None) -> dict[str, object]:
        """Undo the write: {"undone": True}, {"ask": {questions, token}} while it needs the user's answer (or the
        answer was to values that changed since), or {"refused": reason}."""
        from starlette.concurrency import run_in_threadpool

        run = run or run_in_threadpool
        record = await run(self.load, undo_ref)
        if record is None:
            return {"refused": NOT_RECORDED}
        async with album_lock(str(record.get("album_key") or undo_ref)):
            record = await run(self.load, undo_ref)
            plan = await run(self.plan, record)
            if plan["state"] == "undone":
                return {"undone": True}
            if plan["state"] == "refused":
                return {"refused": plan["reason"]}
            if plan["questions"] and confirm != plan["token"]:
                return {"ask": _shown(plan)}
            kind = record["kind"]
            if kind == "tags":
                reason = await self._undo_tags(record, plan["work"], actor_account_id)
            elif kind == "steps":
                reason = await run(self._undo_steps, record, plan["work"], actor_account_id)
            else:
                reason = await run(self._undo_sheets, record, plan["work"], actor_account_id)
        return {"refused": reason} if reason else {"undone": True}

    def _mark(self, record, actor_account_id, event_type: str, *, files, message: str) -> None:
        logged = append_params(history.entry(event_type, album=record["album"], files=files, message=message),
                               scope=history.scope(library_id=int(record["library_id"]), account_id=actor_account_id))
        with self._connect(self._database_url) as connection:
            connection.execute(_UNDONE_SQL, {"library_id": int(record["library_id"]), "undo_ref": record["undo_ref"],
                                             "actor": actor_account_id, **logged})

    async def _undo_tags(self, record, work, actor_account_id) -> str | None:
        from starlette.concurrency import run_in_threadpool

        updates = work["updates"]
        if updates:
            if self._write_tags is None:
                return "Writing to files is turned off on this server."
            album = {**record["album"], "library_id": record["library_id"]}
            if not await self._write_tags(album, record["album_key"], updates, actor_account_id):
                return "The tags could not be put back."
        await run_in_threadpool(self._mark, record, actor_account_id, "musicbrainz_correction_undo",
                                files=list(updates), message="; ".join(work["changes"]))
        return None

    def _undo_steps(self, record, work, actor_account_id) -> str | None:
        from music_app.services.musicbrainz_file_steps import UNDO_RENAME, FileStepFailed, plan_moves

        steps = self._file_steps
        if steps is None:
            from music_app.services.musicbrainz_file_steps import FileStepsPostgres

            steps = FileStepsPostgres(self._config)
        moves = work["moves"]
        library_id, album_key = int(record["library_id"]), str(record["album_key"])
        if work["relocated"]:
            try:
                steps.relocate_many(library_id=library_id, album_key=album_key, moves=moves)
            except FileStepFailed as error:
                return str(error)
            event = "file_move_undo"
        else:
            planned = plan_moves([(move["source"], move["target"]) for move in moves])
            for move, plan in zip(moves, planned):
                plan["track_id"] = move.get("track_id")
            step = steps.record(library_id=library_id, album_key=album_key, kind=UNDO_RENAME, moves=planned,
                                request_id=None)
            reason = steps.rename(step, planned)
            if reason:
                return reason
            event = "file_move_undo" if {row["kind"] for row in record["rows"]} == {"move"} else "file_rename_undo"
        self._mark(record, actor_account_id, event, files=[move["target"] for move in moves],
                   message="; ".join(f"{_name(move['source'])} → {_name(move['target'])}" for move in moves))
        return None

    def _undo_sheets(self, record, work, actor_account_id) -> str | None:
        steps = self._one_file
        if steps is None:
            from music_app.services.musicbrainz_one_file_steps import OneFileSteps

            steps = OneFileSteps(self._config)
        if record["kind"] == "cue_sheet":
            [sheet] = work["sheets"]
            return steps.undo_cue_write(sheet, actor_account_id=actor_account_id, undo_ref=record["undo_ref"])
        reason = steps.put_back_sheets(work["sheets"])
        if reason:
            return reason
        self._mark(record, actor_account_id, "musicbrainz_correction_undo",
                   files=[sheet["cue_path"] for sheet in work["sheets"]],
                   message="; ".join(f"{_name(sheet['cue_path'])} put back" for sheet in work["sheets"]))
        return None


def _shown(plan: Mapping[str, object]) -> dict[str, object]:
    """The plan as the browser reads it: its state, reason or questions and token; never the work or a path."""
    shown = {key: plan[key] for key in ("state", "reason", "token") if key in plan}
    if "questions" in plan:
        shown["questions"] = [{"label": question["label"], "message": question["message"]}
                              for question in plan["questions"]]
    return shown
