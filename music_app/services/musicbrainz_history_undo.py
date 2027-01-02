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
  the later edits are lost. The album fields a corrections write saved to its images' album go back as tags do: each
  still holding the written value goes back, one changed again since only once asked, an empty one to empty.

Only what cannot be done is left out: a file gone or not found, or a file whose old name another file took (never
replaced). The others go back once the user is asked, naming what stays; Undo is refused only when nothing can go
back, or when files that swapped names depend on one that cannot. Every check runs again at the click, under the
album's lock: an answer given to values that changed since is asked again (its ``token`` no longer matches).

An undo ends as the Edits Queue's own Undo does: the rows the write wrote (``musicbrainz_write_rows``) are recorded
undone by their change, so the next comparison and Write to files leave the old values.
Then one Log History entry and the write's undone mark are written in one statement. Should that fail after the files
went back, a second Undo finds them already as before, writes nothing to them, and records the undo. Splits and
removed broken files name no write: they have no Undo.

- A MusicBrainz release picked by hand (``release_choice:<id>``): the album's stored MusicBrainz rows as they were
  before it, while the album still holds that choice (musicbrainz_release_choice).
A tag write can also go back a queue row at a time (``rows``): the files and tags that row was written into, by the
write's record of its rows. ``held`` is the queue's "Undo write": the file alone goes back, and the row waits for
approval again instead of being undone.

Bounded: keyed reads of the write's record and rows, the write's own files read or moved, one statement recording the
rows undone and one recording the undo.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import ntpath
import os
import re
import weakref
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

from music_app.services import musicbrainz_history as history
from music_app.services.album_bonus_joins import disc_of_release_sql, is_full_disc
from music_app.services.log_history_postgres import APPEND_CTE, append_params
from music_app.services.musicbrainz_correction_kinds import comparable, plain_letters
from music_app.services.musicbrainz_corrections_search import search_text
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.musicbrainz_release_choice import CHANGED_SINCE, UNDO_KIND, undo_choice
from music_app.services.musicbrainz_write_runs import LINK_CTES
from music_app.services.storage_devices import own_new_name

_LOGGER = logging.getLogger(__name__)

_REF = re.compile(r"^(tags|steps|cue_sheet|cue_tags|bonus_join|release_choice):([0-9]{1,19}(?:,[0-9]{1,19}){0,99})$")
# The Edit Tags fields a tag write records, as Log History names them.
_FIELD_LABELS = {"album": "Album", "edition": "Edition", "album_artist": "Album artist", "title": "Title", "artist": "Artist", "year": "Year",
                 "track_number": "Track number", "disc_number": "Disc number", "total_discs": "Disc total",
                 "disc_subtitle": "Disc subtitle", "genre": "Genre"}
# File steps whose files go back by name (a track order's renames, a bonus disc's moves into disc folders), and the
# found tracks' relocations, which may cross drives.
_RENAMED = frozenset({"rename", "move"})
_RELOCATED = "relocate"

NOT_RECORDED = "This write is no longer recorded, so it cannot be undone."
ALREADY_APART = "These bonus songs are already back on their own album."
# The bonus album's row is gone, and its name with it: no record of the join keeps the name.
BONUS_ALBUM_GONE = "Cannot undo: the bonus album is no longer in the library. Nothing was changed."
# The same two of a joined full disc.
DISC_ALREADY_APART = "This disc is already back on its own album."
DISC_ALBUM_GONE = "Cannot undo: the disc's own album is no longer in the library. Nothing was changed."


def _joined_full_disc(record: Mapping[str, object]) -> bool:
    """Whether a join's record is of a full disc. An album whose row is gone keeps its title in its key."""
    [row] = record["rows"]
    title = row.get("album_title") or str(row.get("album_key") or "").partition("::")[2]
    return is_full_disc(row.get("disc_of_release"), title, row.get("edition"))


def _taken_apart_message(title: str, count: int, main_title: str, elsewhere: Sequence[str] = (), *,
                         full_disc: bool = False) -> str:
    """The Undo's Log History line, by the songs that went back; when none did, the albums they are on
    (``elsewhere``), or that they had left already."""
    if not count and elsewhere:
        return (f"The {'songs' if full_disc else 'bonus songs'} of {title} are songs of {', '.join(elsewhere)} now."
                " No file was moved.")
    if not count:
        return (f"{'Songs' if full_disc else 'Bonus songs'} of {title} are no longer shown under"
                f" {main_title or 'their main album'}. They had already left it, so nothing was moved.")
    from music_app.services.album_bonus_join_apply import songs_text

    songs = songs_text(count, full_disc=full_disc)
    if count == 1:
        return (f"{songs} is on {title} again, apart from the album it was joined to. It is not joined again"
                " by itself. No file was moved.")
    return (f"{songs} are on {title} again, apart from the album they were joined to. They are not"
            " joined again by themselves. No file was moved.")
LIBRARY_BUSY = "The library is being updated. Try again in a moment."


def parse_ref(value: object) -> tuple[str, list[int]] | None:
    """An entry's ``undo_ref`` as (kind, record ids), or None when it names none."""
    match = _REF.match(value) if isinstance(value, str) else None
    if not match:
        return None
    ids = [int(part) for part in match.group(2).split(",")]
    # A bonus-only join is one record, and so is a chosen release.
    return None if match.group(1) in {"bonus_join", UNDO_KIND} and len(ids) != 1 else (match.group(1), ids)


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
        _LOGGER.exception("A MusicBrainz tag write was not recorded for its Undo.")
        return None
    return ref("tags", [_mapping(row)["id"]])


# With the files and tags each was written into it also stays in the Edits Queue, as written: under the album its songs
# are in now (a written title gave it another key, or put them on another album), with what its compared row was found
# and joined by.
_RECORD_WRITE_ROWS_SQL = """
    with written as (
      select * from jsonb_to_recordset(%(rows)s::jsonb) as written(
        album_key text, field text, disc_number integer, track_number integer, current_value text, proposed_value text,
        kind text, mode text, local_track_id bigint, track_ids bigint[], tags text[], search_text text)
    ), listed as (
      insert into library.replaced_file_changes as change (
        library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, mode, extra,
        joined_kind, local_track_id, run_id, old_files, undo_ref, search_text, leaves_at)
      select distinct on (written.field, written.disc_number, written.track_number, written.current_value,
                          written.proposed_value)
             album.library_id, album.album_key, written.field, written.disc_number, written.track_number,
             written.current_value, written.proposed_value, written.kind, written.mode, coalesce(compared.extra, false),
             compared.joined_kind, written.local_track_id, gen_random_uuid(), '{}'::jsonb, %(undo_ref)s,
             coalesce(compared.search_text, written.search_text),
             LEAVING_HOUR
      from written
      join library.local_tracks track on track.id = written.track_ids[1]
      join library.local_albums album on album.id = track.album_id
      left join lateral (
        select correction.extra, correction.joined_kind, correction.search_text
        from library.local_album_musicbrainz_correction_rows correction
        where correction.library_id = album.library_id and correction.album_key = album.album_key
          and correction.field = written.field and correction.disc_number = written.disc_number
          and correction.track_number = written.track_number and correction.current_value = written.current_value
          and correction.proposed_value = written.proposed_value limit 1
      ) compared on true
      on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value) do update
        set kind = excluded.kind, mode = excluded.mode, extra = excluded.extra, joined_kind = excluded.joined_kind,
            local_track_id = excluded.local_track_id, undo_ref = excluded.undo_ref, search_text = excluded.search_text,
            leaves_at = excluded.leaves_at, cleared_at = null
    )
    insert into library.musicbrainz_write_rows
      (library_id, undo_ref, album_key, field, disc_number, track_number, current_value, proposed_value, track_ids, tags)
    select %(library_id)s, %(undo_ref)s, written.album_key, written.field, written.disc_number, written.track_number,
           written.current_value, written.proposed_value, written.track_ids, written.tags
    from written
    on conflict do nothing
"""
_ROW_KEYS = ("album_key", "field", "disc_number", "track_number", "current_value", "proposed_value")


def record_write_rows(config: Mapping[str, object], *, library_id: int, undo_ref: str | None,
                      rows, album_key: str, album: Mapping[str, object] | None = None,
                      files: Mapping[int, tuple[list[int], list[str]]] | None = None,
                      linked: Mapping[str, object] | None = None, connect=None) -> None:
    """Record the Edits Queue rows a write wrote (each named by its change), under its entry's reference, so its
    undo records them undone; one statement, never raises. ``files``: by a row's place, the tracks and the tags it was
    written into; such a row stays in the queue as written, and can be undone alone. ``linked``: the write run they
    belong to (WriteRun.params), stored with them."""
    rows = [{**{key: row.get(key) for key in _ROW_KEYS}, "album_key": str(row.get("album_key") or album_key),
             "disc_number": int(row.get("disc_number") or 0), "track_number": int(row.get("track_number") or 0),
             "kind": row.get("kind"), "mode": row.get("mode"), "local_track_id": row.get("local_track_id"),
             **dict(zip(("track_ids", "tags"), (files or {}).get(place, (None, None)))),
             "search_text": search_text(((album or {}).get("artist_name"), (album or {}).get("album_title"),
                                         row.get("current_value"), row.get("proposed_value")))}
            for place, row in enumerate(rows or ())]
    if not undo_ref or not rows:
        return
    from music_app.services.musicbrainz_corrections_postgres import leaving_hour_sql
    from music_app.services.postgres_connections import leased_connection

    statement = _RECORD_WRITE_ROWS_SQL.replace("LEAVING_HOUR", leaving_hour_sql("now()"))
    if linked:
        statement = statement.replace("with written as", f"with {LINK_CTES}, written as", 1)
    try:
        with (connect or leased_connection)(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
            connection.execute(statement, {"library_id": int(library_id), "undo_ref": undo_ref,
                                           "rows": json.dumps(rows), **(linked or {})})
    except Exception:
        _LOGGER.exception("The rows of a MusicBrainz write were not recorded for its Undo.")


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
# The rows the write wrote, by their change (recorded undone after the undo).
_WRITE_ROWS_SQL = """
    select written.album_key, written.field, written.disc_number, written.track_number, written.current_value,
           written.proposed_value, written.track_ids, written.tags, written.undone_at is not null as undone
    from library.musicbrainz_write_rows written
    where written.library_id = %(library_id)s and written.undo_ref = %(undo_ref)s
"""
# A moved file found again by its track.
_TRACK_PATHS_SQL = """
    select distinct on (files.track_id) files.track_id, files.private_path
    from library.local_track_files files
    where files.track_id = any(%(track_ids)s::bigint[]) and files.scan_cache_stale is false
    order by files.track_id, files.id
"""
_CUE_SHEET_SQL = _active_library_cte() + f"""
    select written.id, written.library_id, written.album_key, written.part, written.cue_path, written.audio_path,
           written.content, written.previous_content as previous, written.inactive_path, written.tracks,
           (select albums.id from library.local_albums albums
             where albums.library_id = written.library_id and albums.album_key = written.album_key) as album_id,
           {_album_sql("written")}
    from library.musicbrainz_written_cue_sheets written
    join active_library on active_library.library_id = written.library_id
    where written.id = %(ids)s[1]
"""
_CUE_TAGS_SQL = _active_library_cte() + f"""
    select sheet.id, sheet.library_id, sheet.album_key, sheet.cue_path, sheet.previous_content as previous,
           sheet.content, sheet.inactive_path, sheet.images, sheet.album_fields, {_album_sql("sheet")}
    from library.musicbrainz_cue_sheet_writes sheet
    join active_library on active_library.library_id = sheet.library_id
    where sheet.id = any(%(ids)s::bigint[])
    order by sheet.id
"""
# A bonus-only join (album_bonus_joins, applied by the separation pass) by its record's id; its album is the bonus
# album, whose row the join keeps. Its songs may have been joined to the same album once more since, under another
# album title (the pass keeps the later join: album_bonus_join_apply, ``superseded``): then the join they are in now.
_BONUS_JOIN_SQL = _active_library_cte() + f"""
    select joins.id, joins.library_id, joins.bonus_album_key as album_key, joins.state, joins.reason,
           joins.applied_at is not null as applied, {disc_of_release_sql()} as disc_of_release,
           (select albums.metadata ->> 'edition' from library.local_albums albums
             where albums.library_id = joins.library_id and albums.album_key = joins.bonus_album_key) as edition,
           {_album_sql("joined")}
    from library.album_bonus_joins entry
    join active_library on active_library.library_id = entry.library_id
    left join lateral (
      select later.id from library.album_bonus_joins later
      where later.library_id = entry.library_id and later.main_album_key = entry.main_album_key
        and later.state = 'joined' and later.applied_at is not null and later.id <> entry.id
        and entry.bonus_track_ids <@ later.bonus_track_ids and entry.reason is distinct from 'user_apart'
        and (entry.applied_at is null or (later.applied_at, later.id) > (entry.applied_at, entry.id))
      order by later.applied_at desc, later.id desc limit 1) standing on true
    join library.album_bonus_joins joins on joins.id = coalesce(standing.id, entry.id)
    cross join lateral (select joins.library_id, joins.bonus_album_key as album_key) joined
    where entry.id = %(ids)s[1]
"""
# A release picked by hand (musicbrainz_release_choice), and whether the album still holds that choice.
_RELEASE_CHOICE_SQL = _active_library_cte() + f"""
    select choices.id, choices.library_id, choices.album_key, groups.title as release_title,
           exists (select 1 from library.local_album_musicbrainz_releases decided
                   where decided.library_id = choices.library_id and decided.album_key = choices.album_key
                     and decided.decision_source = 'manual' and decided.decided_at = choices.chosen_at) as standing,
           {_album_sql("choices")}
    from library.musicbrainz_release_choices choices
    join active_library on active_library.library_id = choices.library_id
    left join integration.musicbrainz_release_groups groups on groups.mbid = choices.release_group_mbid
    where choices.id = %(ids)s[1]
"""
# The undo's Log History entry and its undone mark, in one statement: no undo without its entry.
_UNDONE_SQL = f"""
    with {APPEND_CTE}
    insert into library.musicbrainz_undone_writes (library_id, undo_ref, undone_at, undone_by_account_id)
    select %(library_id)s, %(undo_ref)s, now(), %(actor)s
    -- Of a write undone a row at a time, once its last one is.
    where %(whole)s or not exists (select 1 from library.musicbrainz_write_rows written
                                   where written.library_id = %(library_id)s and written.undo_ref = %(undo_ref)s
                                     and written.undone_at is null)
    on conflict (library_id, undo_ref) do nothing
"""
# The join taken apart by the user, if still applied: the ids of its two albums, whether the bonus album still has
# its row, and its songs that are not on it (by track: a song without a file row is a song all the same).
_TAKE_APART_SQL = """
    with taken as (
      update library.album_bonus_joins set state = 'apart', reason = 'user_apart', decided_at = now()
      where id = %(id)s and state = 'joined' and applied_at is not null
      returning library_id, bonus_album_key, main_album_key, bonus_track_ids
    )
    select (select array_agg(albums.id) from library.local_albums albums
            where albums.library_id = taken.library_id
              and albums.album_key in (taken.bonus_album_key, taken.main_album_key)) as album_ids,
           (select array_agg(tracks.id)
            from library.local_tracks tracks
            join library.local_albums held on held.id = tracks.album_id
            where tracks.id = any(taken.bonus_track_ids) and tracks.library_id = taken.library_id
              and held.album_key <> taken.bonus_album_key) as away,
           exists (select 1 from library.local_albums bonus where bonus.library_id = taken.library_id
                   and bonus.album_key = taken.bonus_album_key) as bonus_exists,
           (select main.title from library.local_albums main where main.library_id = taken.library_id
              and main.album_key = taken.main_album_key) as main_title
    from taken
"""
# What the Undo gave back: of the songs that were away, those on the bonus album now and their files, and the
# albums the others are on.
_GIVEN_BACK_SQL = """
    select count(distinct tracks.id) filter (where held.album_key = %(bonus_key)s) as songs,
           array_agg(files.private_path order by files.private_path)
             filter (where held.album_key = %(bonus_key)s and files.private_path is not null) as paths,
           array_agg(distinct held.title order by held.title) filter (where held.album_key <> %(bonus_key)s) as elsewhere
    from library.local_tracks tracks
    join library.local_albums held on held.id = tracks.album_id
    left join library.local_track_files files on files.track_id = tracks.id
    where tracks.id = any(%(away)s::bigint[]) and held.library_id = %(library_id)s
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


def trades_places(rows: Sequence[Mapping[str, object]]) -> bool:
    """Whether a tag write's fields gave one file the title or the number another file gave up (a track order): put
    back in part, two files would hold one."""
    for field in ("title", "track_number"):
        changed = [(row["track_id"], *(plain_letters(comparable(row[side])) or str(row[side] or "").strip()
                                       for side in ("old_value", "new_value")))
                   for row in rows if row["field"] == field]
        taken = {new: track for track, old, new in changed if new and new != old}
        if any(old != new and taken.get(old, track) != track for track, old, new in changed):
            return True
    return False


class HistoryUndo:
    """Assess and perform Undo of one Log History entry's write. ``write_tags`` saves tag updates through the Edit
    Tags pipeline (the corrections writer's own save); the other collaborators default to the app's."""

    def __init__(self, config: Mapping[str, object], *, connect=None, read=None, exists=os.path.lexists,
                 identity=None, file_steps=None, one_file=None, repository=None, cue=None,
                 write_tags: Callable[..., Awaitable[bool]] | None = None,
                 now: Callable[[], datetime] | None = None) -> None:
        from music_app.services.postgres_connections import leased_connection

        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection
        self._read = read
        self._exists = exists
        self._identity = identity or _file_identity
        self._file_steps = file_steps
        self._one_file = one_file
        self._repository = repository
        self._cue_service = cue
        self._write_tags = write_tags
        self._now = now or (lambda: datetime.now(timezone.utc))

    # -- What an undo would do -----------------------------------------------------------------------------------

    def load(self, undo_ref: str) -> dict[str, object] | None:
        """The write's record and the rows it wrote (keyed reads), or None when the entry names none."""
        parsed = parse_ref(undo_ref)
        if parsed is None:
            return None
        kind, ids = parsed
        sql = {"tags": _TAG_WRITE_SQL, "steps": _STEPS_SQL, "cue_sheet": _CUE_SHEET_SQL, "cue_tags": _CUE_TAGS_SQL,
               "bonus_join": _BONUS_JOIN_SQL, UNDO_KIND: _RELEASE_CHOICE_SQL}[kind]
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
            written = [dict(_mapping(row)) for row in connection.execute(_WRITE_ROWS_SQL, {
                "library_id": int(rows[0]["library_id"]), "undo_ref": undo_ref}).fetchall()] if rows else []
        if not rows or (kind != "tags" and len(rows) != len(ids)):
            return {"kind": kind, "ids": ids, "undo_ref": undo_ref, "rows": [], "album_key": None}
        first = rows[0]
        # A row undone alone took its tags back: they may hold a later write's values by now.
        undone = _tags_of(row for row in written if row.get("undone"))
        written = [row for row in written if not row.get("undone")]
        kept = _tags_of(written)
        if undone:
            rows = [row for row in rows if (tag := (row["track_id"], row["field"])) not in undone or tag in kept]
        return {"kind": kind, "ids": ids, "undo_ref": undo_ref, "rows": rows, "library_id": int(first["library_id"]),
                "album_key": str(first["album_key"]), "undone": bool(first["undone"]), "written_rows": written,
                "album": {"album_title": first.get("album_title"), "artist_name": first.get("artist_name")}}

    def plan(self, record: Mapping[str, object]) -> dict[str, object]:
        """What Undo would do now: {"state": "undone" | "refused" | "ready", "reason", "questions", "token"} with the
        work it would do (``work``, not sent to the browser)."""
        if record.get("undone"):
            return {"state": "undone"}
        if not record["rows"]:
            return {"state": "refused", "reason": NOT_RECORDED}
        planner = {"tags": self._plan_tags, "steps": self._plan_steps, "cue_sheet": self._plan_sheet,
                   "cue_tags": self._plan_sheets, "bonus_join": self._plan_bonus_join,
                   UNDO_KIND: self._plan_release_choice}[str(record["kind"])]
        plan = planner(record)
        if plan["state"] == "ready":
            plan["token"] = _token(plan["questions"])
        return plan

    @staticmethod
    def _part(record: Mapping[str, object], rows: Sequence[Mapping[str, object]]) -> dict[str, object]:
        """The write's record with only the picked ``rows`` and the tags they were written into. A row is named by
        its change without its album: the write is one album's, which may have had another key then."""
        picked = {tuple(row[key] for key in _ROW_KEYS[1:]) for row in rows}
        written = [row for row in record.get("written_rows") or () if row.get("track_ids")
                   and tuple(row[key] for key in _ROW_KEYS[1:]) in picked]
        tags = _tags_of(written)
        return {**record, "written_rows": written, "part": True,
                "rows": [row for row in record["rows"] if (row.get("track_id"), row.get("field")) in tags]
                if written else []}

    def _plan_bonus_join(self, record) -> dict[str, object]:
        """A join still applied goes back at once: its songs to their own album, which the join kept with all it
        holds, never joined again by itself. One already taken apart is undone; one the pass ended is refused."""
        [row] = record["rows"]
        if row["state"] == "apart" and row["reason"] == "user_apart":
            return {"state": "undone"}
        if row["state"] != "joined" or not row["applied"]:
            return {"state": "refused", "reason": DISC_ALREADY_APART if _joined_full_disc(record) else ALREADY_APART}
        return {"state": "ready", "questions": [], "work": {}}

    def _plan_release_choice(self, record) -> dict[str, object]:
        """A chosen release goes back at once while the album still holds it."""
        if not record["rows"][0]["standing"]:
            return {"state": "refused", "reason": CHANGED_SINCE}
        return {"state": "ready", "questions": [], "work": {}}

    def _plan_tags(self, record) -> dict[str, object]:
        from music_app.services.metadata import read_editable_tag_values

        read = self._read or read_editable_tag_values
        by_file: dict[str, list[Mapping[str, object]]] = {}
        missing: list[str] = []
        # Of a whole write's Undo, which asks nothing: the tags left as they are, and why.
        unasked, kept, stays = bool(record.get("unasked")), set(), []
        for row in record["rows"]:
            current = row.get("current_path")
            if not current or not self._exists(str(current)):
                kept.add((row["track_id"], row["field"]))
                if _name(row["path"]) not in missing:
                    missing.append(_name(row["path"]))
                continue
            by_file.setdefault(str(current), []).append(row)
        several = len(by_file) + len(missing) > 1
        updates: dict[str, dict[str, str]] = {}
        questions, changes = [], []
        for path, rows in by_file.items():
            try:
                now = read(Path(path), {str(row["field"]) for row in rows})
            except Exception:
                missing.append(_name(path))
                kept.update((row["track_id"], row["field"]) for row in rows)
                continue
            for row in rows:
                field, old, new = str(row["field"]), str(row["old_value"]), str(row["new_value"])
                value = str(now.get(field) or "")
                if value == old:
                    continue  # Already as before the write.
                label = _FIELD_LABELS[field]
                if several:
                    label = f"{_name(path)}: {label}"
                if value != new and unasked:
                    kept.add((row["track_id"], row["field"]))
                    stays.append(f"{_name(path)}: the {_FIELD_LABELS[field].lower()} was "
                                 + (f"changed to '{value}' afterwards" if value else "cleared afterwards"))
                    continue
                if value != new:
                    questions.append({"label": label, "current": value, "old": old,
                                      "message": _changed_again(label, value, old)})
                updates.setdefault(path, {})[field] = old
                changes.append(f"{label}: {_shown_value(value)} → {_shown_value(old)}")
        if missing and not by_file:
            return {"state": "refused", "reason": _none_left(missing, "no tags were put back")}
        if unasked:
            stays += [f"{name} is no longer in the library" for name in missing]
            if kept and trades_places(record["rows"]):  # Put back in part, two files would hold one place.
                updates, changes, kept = {}, [], {(row["track_id"], row["field"]) for row in record["rows"]}
            return {"state": "ready", "questions": [], "stays": stays, "kept": kept,
                    "work": {"updates": updates, "changes": changes}}
        questions = [_left_out(name, "its tags stay as they are", "Put back the other files' tags?")
                     for name in missing] + questions
        return {"state": "ready", "questions": questions,
                "work": {"updates": updates, "changes": changes}}

    def _plan_steps(self, record) -> dict[str, object]:
        kinds = {str(row["kind"]) for row in record["rows"]}
        if not kinds <= _RENAMED | {_RELOCATED} or len(kinds) != 1 \
                or any(row["state"] != "done" for row in record["rows"]):
            return {"state": "refused", "reason": "These files were not moved by a finished step, so they cannot be "
                                                  "moved back."}
        moves, questions, left, again = [], [], [], []
        for row in record["rows"]:
            for move in row["moves"]:
                source, target = str(move["source"]), str(move["target"])
                if "current" in move:
                    current = move["current"]
                elif self._exists(target):
                    current = target
                else:
                    # No track to find it by: a file at its old name that is this file is already back.
                    current = source if self._exists(source) and move.get("volume_id") is not None and \
                        self._identity(source) == (move["volume_id"], move["object_id"]) else None
                if current and str(current) == source:
                    continue  # Already back (an earlier undo whose record failed).
                if not current or not self._exists(str(current)) or self._replaced(str(current), move):
                    left.append((_name(target), None))
                    continue
                if str(current) != target and record.get("unasked"):
                    again.append(f"{_name(target)} was moved or renamed again afterwards")
                    continue
                if str(current) != target:
                    questions.append({"label": _name(source), "current": str(current), "old": source,
                                      "message": f"{_name(source)} was moved or renamed again after this, to "
                                                 f"{_folder(current)}. Move it back from there?"})
                moves.append({"source": str(current), "target": source, "track_id": move.get("track_id")})
        # A file whose old name is taken stays, and so does a file whose old name only it would have freed (a swap).
        while True:
            leaving = {move["source"] for move in moves}
            blocked = [move for move in moves if move["target"] not in leaving and self._exists(move["target"])
                       and not own_new_name(move["target"], leaving)]
            if not blocked:
                break
            for move in blocked:
                moves.remove(move)
                left.append((_name(move["source"]), _name(move["target"])))
        if again and not moves and not left:
            return {"state": "refused", "reason": f"{'; '.join(again)}."}
        if left and not moves:
            name, taken = left[0]
            return {"state": "refused", "reason": f"Another file is already named {taken}, so nothing was moved back."
                    if taken else f"{name} can no longer be found, so nothing was moved back."}
        if record.get("unasked"):
            return {"state": "ready", "questions": [], "stays": again + [
                f"{name} stays where it is, as another file is already named {taken}" if taken
                else f"{name} can no longer be found" for name, taken in left],
                "work": {"moves": moves, "relocated": kinds == {_RELOCATED}}}
        questions = [{"label": name, "current": taken or "missing", "old": "",
                      "message": f"{name} stays where it is, as another file is already named {taken}. Move the "
                                 "other files back?" if taken else
                                 f"{name} can no longer be found. Move the other files back?"}
                     for name, taken in left] + questions
        return {"state": "ready", "questions": questions,
                "work": {"moves": moves, "relocated": kinds == {_RELOCATED}}}

    def _replaced(self, path: str, move: Mapping[str, object]) -> bool:
        """Whether the file at ``path`` is another one than the step moved: on the drive it was on, by its identity. A
        file moved to another drive is a copy with an identity of its own."""
        now = self._identity(path) if move.get("volume_id") is not None else None
        return now is not None and now[0] == move["volume_id"] and now[1] != move["object_id"]

    def _plan_sheet(self, record) -> dict[str, object]:
        """The CUE sheet the app wrote: removed (or the one it replaced put back)."""
        [row] = record["rows"]
        path, previous = str(row["cue_path"]), row.get("previous")
        current = _read_bytes(path)
        if current == (bytes(previous) if previous is not None else None):
            return {"state": "ready", "questions": [], "work": {"sheets": [{**row, "expected": None}]}}
        if current is None:
            return {"state": "refused", "reason": f"{_name(path)} is no longer there, so it was not put back."}
        questions = [] if current == bytes(row["content"]) else [_edited(path, current)]
        if questions and record.get("unasked"):
            return {"state": "refused", "reason": f"{_name(path)} was edited afterwards."}
        return {"state": "ready", "questions": questions, "work": {"sheets": [{**row, "expected": current}]}}

    def _plan_sheets(self, record) -> dict[str, object]:
        """The CUE sheets corrections were written into: each back to its bytes from before, and the album fields the
        write saved to its images' album back to their old values."""
        sheets, albums, questions, missing, changes, stays = [], [], [], [], [], []
        images = sorted({str(image) for row in record["rows"] for image in row.get("images") or []})
        now = self._cue().image_sheet_fields(images) if images else {}
        for row in record["rows"]:
            path = str(row["cue_path"])
            current = _read_bytes(path)
            if current is None:
                missing.append(_name(path))
                continue
            asked, told = [], []
            fields = _album_fields_back(row, now, asked, told)
            edited = current not in (bytes(row["previous"]), bytes(row["content"]))
            if record.get("unasked") and (edited or asked):
                stays += [f"{_name(path)} was edited afterwards"] if edited else [
                    f"{_name(path)}: the {question['label'].lower()} was changed afterwards" for question in asked]
                continue
            if current != bytes(row["previous"]):  # Else already back.
                if edited:
                    questions.append(_edited(path, current))
                sheets.append({**row, "expected": current})
            questions += asked
            changes += told
            if fields:
                albums.append({"images": list(row.get("images") or []), "fields": fields})
        if missing and not sheets and not albums:
            return {"state": "refused", "reason": f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} no "
                                                  f"longer there, so {'it was' if len(missing) == 1 else 'they were'} "
                                                  "not put back."}
        if record.get("unasked"):
            stays += [f"{name} is no longer there" for name in missing]
            if stays and not sheets and not albums:
                return {"state": "refused", "reason": f"{'; '.join(stays)}."}
            return {"state": "ready", "questions": [], "stays": stays,
                    "work": {"sheets": sheets, "albums": albums, "changes": changes}}
        questions = [{"label": name, "current": "missing", "old": "",
                      "message": f"{name} is no longer there. Put back the other CUE sheets?"}
                     for name in missing] + questions
        return {"state": "ready", "questions": questions,
                "work": {"sheets": sheets, "albums": albums, "changes": changes}}

    def _cue(self):
        if self._cue_service is None:
            from music_app.services.cue_corrections import CueCorrectionService

            self._cue_service = CueCorrectionService(self._config)
        return self._cue_service

    def assess(self, undo_ref: str) -> dict[str, object] | None:
        """The entry's Undo as the browser shows it on select, or None when it has none."""
        record = self.load(undo_ref)
        if record is None:
            return None
        return _shown(self.plan(record))

    # -- Undo ----------------------------------------------------------------------------------------------------

    async def undo(self, undo_ref: str, *, actor_account_id: int | None, confirm: str | None = None,
                   rows: Sequence[Mapping[str, object]] | None = None, held: bool = False,
                   unasked: bool = False, run=None) -> dict[str, object]:
        """Undo the write: {"undone": True}, {"ask": {questions, token}} while it needs the user's answer (or the
        answer was to values that changed since), or {"refused": reason}. ``rows``: only these of its queue rows;
        ``held``: they wait for approval again, and the app goes on showing them. ``unasked``: a whole write goes back,
        and this is one of its writes: what changed since stays as it is, and the answer tells it ({"undone": True,
        "back": the changes undone, "stays": [why], "album"}; "passed" where it was undone before)."""
        from starlette.concurrency import run_in_threadpool

        run = run or run_in_threadpool
        record = await run(self.load, undo_ref)
        if record is None:
            return {"refused": NOT_RECORDED}
        async with album_lock(str(record.get("album_key") or undo_ref)):
            record = await run(self.load, undo_ref)
            if rows is not None:
                record = self._part(record, rows)
            title = str((record.get("album") or {}).get("album_title") or "")
            plan = await run(self.plan, {**record, "unasked": True} if unasked else record)
            if plan["state"] == "undone":
                return {"undone": True, "passed": True} if unasked else {"undone": True}
            if plan["state"] == "refused":
                return {"refused": plan["reason"], "album": title} if unasked else {"refused": plan["reason"]}
            told = {"stays": plan.get("stays") or [], "album": title} if unasked else {}
            if plan.get("kept"):
                record = _without_kept(record, plan["kept"])
                if not plan["work"]["updates"] and not record["written_rows"]:
                    return {"undone": True, "back": 0, **told}
            if plan["questions"] and confirm != plan["token"]:
                return {"ask": _shown(plan)}
            kind = record["kind"]
            if kind == "tags":
                reason = await self._put_back_tags(record, plan["work"], actor_account_id)
            elif kind == "steps":
                reason = await run(self._move_back, record, plan["work"])
            elif kind in {"bonus_join", UNDO_KIND}:
                # Its entry and undone mark commit with the change itself.
                undo = self._take_apart if kind == "bonus_join" else self._drop_choice
                reason = await run(undo, record, actor_account_id)
                return {"refused": reason} if reason else {"undone": True}
            else:
                reason = await run(self._put_back_sheets, record, plan["work"], actor_account_id)
            if reason:
                return {"refused": reason}
            # As the queue's own Undo ends: the written rows recorded undone; then the entry and its mark.
            await run(self._settle, record, actor_account_id, held)
            if kind != "cue_sheet":
                await run(self._mark, record, actor_account_id, *_entry(kind, record, plan["work"]))
        return {"undone": True, "back": len(record.get("written_rows") or []), **told} if unasked else {"undone": True}

    def _settle(self, record, actor_account_id, held: bool = False) -> None:
        rows = record.get("written_rows") or []
        if not rows:
            return
        repository = self._repository
        if repository is None:
            from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

            repository = MusicBrainzCorrectionsPostgresRepository(self._config)
        repository.undo_written(library_id=int(record["library_id"]), actor_account_id=actor_account_id,
                                observed_at=self._now(), rows=[{key: row[key] for key in _ROW_KEYS} for row in rows],
                                undo_ref=str(record["undo_ref"]), held=held)

    def _mark(self, record, actor_account_id, event_type: str, files, message: str) -> None:
        logged = append_params(history.entry(event_type, album=record["album"], files=files, message=message),
                               scope=history.scope(library_id=int(record["library_id"]), account_id=actor_account_id))
        with self._connect(self._database_url) as connection:
            connection.execute(_UNDONE_SQL, {"library_id": int(record["library_id"]), "undo_ref": record["undo_ref"],
                                             "actor": actor_account_id, "whole": not record.get("part"), **logged})

    def _take_apart(self, record, actor_account_id) -> str | None:
        """One transaction, under the publication locks the separation pass takes: the join recorded taken apart
        by the user (user_apart: the matcher, the pass and a scan leave it apart), its songs back on their own
        album (album_bonus_join_apply), the albums published, and the undo's entry and mark."""
        from music_app.services import relation_projection_postgres as relations
        from music_app.services.album_bonus_join_apply import apply_bonus_joins
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.scoped_relation_projection import (
            _CONTEXT, _first_row, publish_affected_relation_projection)

        library_id = int(record["library_id"])
        full_disc = _joined_full_disc(record)
        with self._connect(self._database_url) as connection:
            connection.execute(relations.inventory_publication_advisory_lock_sql(caller="musicbrainz_undo"))
            connection.execute(relations.relation_projection_advisory_lock_sql())
            context = _first_row(connection.execute(_CONTEXT))
            row = _first_row(connection.execute(_TAKE_APART_SQL, {"id": int(record["rows"][0]["id"])}))
            if context is None or row is None:
                connection.rollback()
                if context is None:
                    return LIBRARY_BUSY
                return DISC_ALREADY_APART if full_disc else ALREADY_APART
            row = _mapping(row)
            away = [int(track_id) for track_id in row["away"] or []]
            if away and not row["bonus_exists"]:
                # No album to give the songs back to: the join stays as it is.
                connection.rollback()
                return DISC_ALBUM_GONE if full_disc else BONUS_ALBUM_GONE
            changed = apply_bonus_joins(connection, library_id, [int(album_id) for album_id in row["album_ids"] or []])
            try:
                if changed:
                    ids = [int(_mapping(found)["id"]) for found in connection.execute(
                        "select id from library.local_albums where library_id = %(library_id)s"
                        " and album_key = any(%(keys)s::text[])",
                        {"library_id": library_id, "keys": list(changed)}).fetchall()]
                    publish_affected_relation_projection(connection, album_ids=ids, album_keys=list(changed),
                                                         reason="album_bonus_join_undo", config=self._config,
                                                         context=context)
            except relations.RelationReconciliationRequired:
                connection.rollback()
                return LIBRARY_BUSY
            title = str(record["album"].get("album_title") or "")
            back = _mapping(_first_row(connection.execute(_GIVEN_BACK_SQL, {
                "away": away, "library_id": library_id, "bonus_key": str(record["album_key"])})))
            logged = append_params(history.entry(
                "album_disc_join_undo" if full_disc else "album_bonus_join_undo", album=record["album"],
                files=[str(path) for path in back["paths"] or []], count=int(back["songs"]),
                message=_taken_apart_message(title, int(back["songs"]), str(row.get("main_title") or ""),
                                             [str(name) for name in back["elsewhere"] or []], full_disc=full_disc)),
                scope=history.scope(library_id=library_id, account_id=actor_account_id))
            connection.execute(_UNDONE_SQL, {"library_id": library_id, "undo_ref": record["undo_ref"],
                                             "actor": actor_account_id, "whole": True, **logged})
            connection.commit()
        if changed:
            # Undone before the Gallery took in a scan: its albums stay journaled, and this brings them there.
            queue_journaled_relation_drain(self._config)
        return None

    def _drop_choice(self, record, actor_account_id) -> str | None:
        """One transaction: the album's MusicBrainz rows as they were before the choice, the entry and the mark."""
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.library_browse_postgres import schedule_musicbrainz_correction_refresh

        library_id, [row] = int(record["library_id"]), record["rows"]
        with self._connect(self._database_url) as connection:
            if reason := undo_choice(connection, int(row["id"]), actor_account_id=actor_account_id, now=self._now()):
                connection.rollback()
                return reason
            logged = append_params(history.entry("musicbrainz_release_choice_undo", album=record["album"],
                                                 message=str(row.get("release_title") or "")),
                                   scope=history.scope(library_id=library_id, account_id=actor_account_id))
            connection.execute(_UNDONE_SQL, {"library_id": library_id, "undo_ref": record["undo_ref"],
                                             "actor": actor_account_id, "whole": True, **logged})
            connection.commit()
        # As after a save: the album's journaled marks and its comparison, by key and off the response path.
        queue_journaled_relation_drain(self._config)
        schedule_musicbrainz_correction_refresh(self._database_url)
        return None

    async def _put_back_tags(self, record, work, actor_account_id) -> str | None:
        updates = work["updates"]
        if not updates:
            return None  # Already as before.
        if self._write_tags is None:
            return "Writing to files is turned off on this server."
        album = {**record["album"], "library_id": record["library_id"]}
        if not await self._write_tags(album, record["album_key"], updates, actor_account_id,
                                      all_or_nothing=trades_places(record["rows"])):
            return "The tags could not be put back."
        return None

    def _move_back(self, record, work) -> str | None:
        from music_app.services.disc_folder_moves import remove_left_disc_folders
        from music_app.services.musicbrainz_file_steps import UNDO_RENAME, FileStepFailed, plan_moves

        moves = work["moves"]
        if not moves:
            return None  # Already back.
        steps = self._file_steps
        if steps is None:
            from music_app.services.musicbrainz_file_steps import FileStepsPostgres

            steps = FileStepsPostgres(self._config)
        library_id, album_key = int(record["library_id"]), str(record["album_key"])
        if work["relocated"]:
            try:
                steps.relocate_many(library_id=library_id, album_key=album_key, moves=moves)
            except FileStepFailed as error:
                return str(error)
            # A disc folder made for a joined album goes once its files are back.
            remove_left_disc_folders(str(move["source"]) for move in moves)
            return None
        planned = plan_moves([(move["source"], move["target"]) for move in moves])
        for move, plan in zip(moves, planned):
            plan["track_id"] = move.get("track_id")
        step = steps.record(library_id=library_id, album_key=album_key, kind=UNDO_RENAME, moves=planned,
                            request_id=None)
        return steps.rename(step, planned)

    def _put_back_sheets(self, record, work, actor_account_id) -> str | None:
        steps = self._one_file
        if steps is None:
            from music_app.services.musicbrainz_one_file_steps import OneFileSteps

            steps = OneFileSteps(self._config)
        if record["kind"] == "cue_sheet":
            # Its entry, the row undone and the undone mark are one statement of its own.
            [sheet] = work["sheets"]
            return steps.undo_cue_write(sheet, actor_account_id=actor_account_id, undo_ref=record["undo_ref"])
        reason = steps.put_back_sheets(work["sheets"]) if work["sheets"] else None
        if reason:
            return reason
        for album in work["albums"]:
            try:
                self._cue().put_back_sheet_fields(library_id=int(record["library_id"]), images=album["images"],
                                                  sheet_fields=album["fields"])
            except Exception:
                _LOGGER.exception("Undo %s: the album fields were not put back.", record["undo_ref"])
                return "The CUE sheet was put back, but its album fields could not be."
        return None


def _without_kept(record: Mapping[str, object], kept: set[tuple[object, object]]) -> dict[str, object]:
    """The record without the queue rows whose every written tag is ``kept`` in the files: they stay written, and so
    does the write, whose own Undo still asks about them."""
    recorded = {(row["track_id"], row["field"]) for row in record["rows"]}
    rows = [row for row in record["written_rows"] if not (tags := _tags_of([row]) & recorded) or not tags <= kept]
    return {**record, "written_rows": rows, "part": len(rows) < len(record["written_rows"])}


def _tags_of(rows) -> set[tuple[object, object]]:
    """The tags the write's ``rows`` were written into, each as (track id, field)."""
    return {(track_id, tag) for row in rows for track_id in row.get("track_ids") or () for tag in row.get("tags") or ()}


def _album_fields_back(row, now, questions, changes) -> dict[str, str]:
    """The album fields of one sheet's write to put back, given what the indexed images' albums hold ``now``: each not
    already holding its old value, asked first when it holds neither the written value nor the old (``questions``,
    ``changes``). Its images' album no longer indexed: only the sheet goes back."""
    album_fields = row.get("album_fields") or {}
    if isinstance(album_fields, str):
        album_fields = json.loads(album_fields)
    held = next((now[str(image)] for image in sorted(row.get("images") or []) if str(image) in now), None)
    if not album_fields or held is None:
        return {}
    back = {}
    for field, written in album_fields.items():
        old, new, value = str(written["old"]), str(written["new"]), str(held.get(field) or "")
        if value == old:
            continue  # Already as before the write.
        label = _FIELD_LABELS[field]
        if value != new:
            questions.append({"label": label, "current": value, "old": old,
                              "message": _changed_again(label, value, old)})
        back[field] = old
        changes.append(f"{label}: {_shown_value(value)} → {_shown_value(old)}")
    return back


def _file_identity(path: str):
    from music_app.services.musicbrainz_file_steps import _identity

    return _identity(path)


def _shown_value(value: str) -> str:
    return value if value else history.EMPTY


def _changed_again(label: str, value: str, old: str) -> str:
    if not value:
        return f"{label} was cleared after this. Put back '{old}'?"
    if not old:
        return f"{label} was changed to '{value}' after this. Put it back to empty?"
    return f"{label} was changed to '{value}' after this. Put back '{old}'?"


def _edited(path: str, current: bytes) -> dict[str, object]:
    return {"label": _name(path), "current": hashlib.sha256(current).hexdigest(), "old": "",
            "message": f"{_name(path)} was edited after this. Putting it back loses those edits."}


def _left_out(name: str, what: str, rest: str) -> dict[str, object]:
    return {"label": name, "current": "missing", "old": "",
            "message": f"{name} is no longer in the library, so {what}. {rest}"}


def _none_left(names: list[str], what: str) -> str:
    return f"{names[0]} is no longer in the library, so {what}." if len(names) == 1 else \
        f"{', '.join(names)} are no longer in the library, so {what}."


def _entry(kind: str, record, work) -> tuple[str, list[str], str]:
    """The undo's Log History entry: its type, its files and its message."""
    if kind == "tags":
        return "musicbrainz_correction_undo", list(work["updates"]), "; ".join(work["changes"])
    if kind == "steps":
        moves = work["moves"]
        event = "file_move_undo" if work["relocated"] or {row["kind"] for row in record["rows"]} == {"move"} \
            else "file_rename_undo"
        return event, [move["target"] for move in moves], "; ".join(
            f"{_name(move['source'])} → {_name(move['target'])}" for move in moves)
    sheets = work["sheets"] or record["rows"]
    return "musicbrainz_correction_undo", [sheet["cue_path"] for sheet in sheets], "; ".join(
        [f"{_name(sheet['cue_path'])} put back" for sheet in sheets] + work.get("changes", []))


def _shown(plan: Mapping[str, object]) -> dict[str, object]:
    """The plan as the browser reads it: its state, reason or questions and token; never the work or a path."""
    shown = {key: plan[key] for key in ("state", "reason", "token") if key in plan}
    if "questions" in plan:
        shown["questions"] = [{"label": question["label"], "message": question["message"]}
                              for question in plan["questions"]]
    return shown
