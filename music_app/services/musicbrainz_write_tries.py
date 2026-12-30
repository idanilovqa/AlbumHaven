"""Started writes of the Edits Queue that left changes unwritten, and when each is tried again (0972).

One row an album or loose track, made when its write starts and gone once its changes are written. Only what was
approved and started is ever in here. A change undone, no longer approved or replaced by another is not found by the
next try, and its row goes with it.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from music_app.services.musicbrainz_corrections_postgres import (
    _WRITE_GROUP_SQL, LOOSE_WRITTEN_NOW_SQL, WRITE_ALBUMS, WRITE_SECTION)
from music_app.services.musicbrainz_corrections_write import ROW_IDENTITY
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.postgres_connections import leased_connection

# How long after each failure the next try comes; after the last one there is none.
PAUSES = (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2), timedelta(hours=6), timedelta(hours=24))
TRIES = len(PAUSES) + 1
GIVEN_UP = f"Tried {TRIES} times. It goes with the next Write to files."
LOOSE_IDENTITY = ("field", "current_value", "proposed_value")


def album_item(album_id: object) -> str:
    return f"album:{int(album_id)}"


def track_item(track_id: object) -> str:
    return f"track:{int(track_id)}"


def named(rows: Iterable[Mapping[str, object]], names: tuple[str, ...] = ROW_IDENTITY) -> list[dict[str, object]]:
    """Each change by what names it alone, as the table keeps it."""
    return [{name: row[name] for name in names} for row in rows]


def told(reason: str, stored: Mapping[str, object]) -> str | None:
    """What Log History says of a failed try: its reason the first time and when it is another one, and with the last
    try that it was the last; None for a try that failed as the one before."""
    attempts, before = int(stored["attempts"]), int(stored["attempts_before"] or 0)
    if attempts == TRIES and before < TRIES:
        return f"{reason} {GIVEN_UP}"
    return reason if attempts == 1 or reason != stored["reason_before"] else None


# A write starts: each album and loose track it is to write, before the first. Started by a person it counts its tries
# anew; by the hourly run (not %(anew)s) one already here goes on as it was, and is returned, as one tried before.
# A write of everything reads its first page of albums in the same statement.
_STARTED = """
    , started as (
      insert into library.musicbrainz_write_tries as tries (
        library_id, album_id, track_id, account_id, started_at, rows, next_at)
      select library_id, album_id, track_id, %(account_id)s::bigint, %(now)s::timestamptz, rows, %(now)s::timestamptz
      from items
      on conflict (item) do update
        set account_id = excluded.account_id, started_at = excluded.started_at, next_at = excluded.next_at,
            rows = tries.rows || excluded.rows, attempts = 0, reason = null
        where %(anew)s::boolean
    ), tried as (
      select tries.item from library.musicbrainz_write_tries tries
      join active_library on active_library.library_id = tries.library_id
      where not %(anew)s::boolean and tries.attempts > 0
    )
"""
_START_ALL_SQL = _active_library_cte() + f"""
    , items as (
      select groups.library_id, albums.id as album_id, null::bigint as track_id, null::jsonb as rows
      from library.local_album_musicbrainz_correction_groups groups
      join library.local_albums albums on albums.library_id = groups.library_id and albums.album_key = groups.album_key
      where groups.library_id = (select library_id from active_library)
        and groups.section = '{WRITE_SECTION}' and groups.grouping = {_WRITE_GROUP_SQL}
      union all
      select changes.library_id, null, changes.track_id, jsonb_agg(jsonb_build_object(
               'field', changes.field, 'current_value', changes.current_value, 'proposed_value', changes.proposed_value))
      from active_library
      join library.local_track_musicbrainz_corrections changes on changes.library_id = active_library.library_id
      where changes.pending_write is not null and {LOOSE_WRITTEN_NOW_SQL}
      group by changes.library_id, changes.track_id
    )""" + _STARTED + f""", page as ({WRITE_ALBUMS})
    select (select jsonb_agg(to_jsonb(page) order by page.sort_title, page.album_key) from page) as albums,
           (select jsonb_agg(tried.item) from tried) as tried
"""
_START_PICKED_SQL = _active_library_cte() + """
    , picked as (
      select * from jsonb_to_recordset(%(picked)s::jsonb) as picked(album_key text, track_id bigint, rows jsonb)
    ), items as (
      select albums.library_id, albums.id as album_id, null::bigint as track_id, picked.rows
      from active_library cross join picked
      join library.local_albums albums on albums.library_id = active_library.library_id and albums.album_key = picked.album_key
      union all
      select tracks.library_id, null, tracks.id, picked.rows
      from active_library cross join picked
      join library.local_tracks tracks on tracks.id = picked.track_id and tracks.library_id = active_library.library_id
    )""" + _STARTED + "select item from tried"
# Written, or nothing left to write: an item whose changes were tried goes; one with others keeps those. ``rows`` left
# out: all of them were. Each read of the table names the items itself (done_items): by its key, whatever the planner
# takes ``done`` to hold.
_DONE = """
    done as materialized (
      select * from jsonb_to_recordset(%(done)s::jsonb) as done(item text, rows jsonb)
    ), held as materialized (
      select item, rows from library.musicbrainz_write_tries where item = any(%(done_items)s::text[])
    ), others as materialized (
      select held.item, jsonb_agg(other.change) as rows
      from done join held on held.item = done.item
      cross join lateral jsonb_array_elements(held.rows) as other(change)
      where not done.rows @> jsonb_build_array(other.change)
      group by held.item
    ), kept as (
      update library.musicbrainz_write_tries tries set rows = others.rows from others
      where tries.item = others.item and tries.item = any(%(done_items)s::text[])
    ), gone as (
      delete from library.musicbrainz_write_tries tries using done
      where tries.item = done.item and tries.item = any(%(done_items)s::text[]) and (done.rows is null or tries.rows is not null)
        and not exists (select 1 from others where others.item = done.item)
    )
"""
_DONE_SQL = "with " + _DONE + " select 1"
# Those due, the longest first, each with one of its files, whose drive is looked at once. The items written since the
# last look are taken off in the same statement, and are not among the due.
_DUE_SQL = _active_library_cte(owner=True) + ", " + _DONE + """
    , due as materialized (
      select tries.*, tries.account_id is not distinct from active_library.owner_account_id as owned
      from active_library
      join library.musicbrainz_write_tries tries
        on tries.library_id = active_library.library_id and tries.next_at <= %(now)s
       and tries.item <> all(%(done_items)s::text[])
      order by tries.next_at, tries.item limit %(limit)s
    )
    select due.item, due.album_id, due.track_id, due.account_id, due.started_at, due.rows, due.attempts, due.owned,
           albums.album_key, coalesce(song.private_path, own.private_path) as path
    from due
    left join library.local_albums albums on albums.id = due.album_id
    left join lateral (
      select files.private_path from library.local_tracks tracks
      join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
      where tracks.album_id = due.album_id limit 1) song on true
    left join lateral (
      select files.private_path from library.local_track_files files
      where files.track_id = due.track_id and files.scan_cache_stale is false limit 1) own on true
    order by due.next_at, due.item
"""
# A try that failed: the changes it left (``rows``) are due after the next pause. Others the item still has, which this
# try was not for, stay with it. A change that was not among those tried before counts its tries from the start.
_FAILED_SQL = """
    with old as materialized (
      select attempts, reason, rows from library.musicbrainz_write_tries where item = %(item)s
    ), counted as (
      select coalesce((select least(attempts + 1, %(tries)s::integer) from old
                       where attempts > 0 and rows @> %(rows)s::jsonb), 1) as attempts,
             %(rows)s::jsonb || coalesce((
               select jsonb_agg(other.change) from old cross join lateral jsonb_array_elements(old.rows) as other(change)
               where not %(tried)s::jsonb @> jsonb_build_array(other.change)
                 and not %(rows)s::jsonb @> jsonb_build_array(other.change)), '[]') as rows
    ), stored as (
      insert into library.musicbrainz_write_tries (
        library_id, album_id, track_id, account_id, started_at, rows, attempts, next_at, reason)
      select %(library_id)s::bigint, %(album_id)s::bigint, %(track_id)s::bigint, %(account_id)s::bigint,
             %(now)s::timestamptz, counted.rows, counted.attempts,
             coalesce(%(now)s::timestamptz + (%(pauses)s::interval[])[counted.attempts], 'infinity'), %(reason)s::text
      from counted
      on conflict (item) do update
        set rows = excluded.rows, attempts = excluded.attempts, next_at = excluded.next_at, reason = excluded.reason
    )
    select counted.attempts, old.attempts as attempts_before, old.reason as reason_before
    from counted left join old on true
"""
_WAIT_SQL = "update library.musicbrainz_write_tries set next_at = %(until)s::timestamptz where item = any(%(items)s::text[])"


def _done(done: Mapping[str, list[dict[str, object]] | None]) -> dict[str, object]:
    return {"done_items": list(done), "done": json.dumps(
        [{"item": item, **({} if rows is None else {"rows": rows})} for item, rows in done.items()])}


class WriteTries:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection
        self._may_write = config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True

    def _run(self, sql: str, params: Mapping[str, object], *, read: bool = True) -> list[dict[str, object]]:
        from psycopg.rows import dict_row

        with self._connect(self._database_url) as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                cursor.execute(sql, params)
                return [dict(row) for row in cursor.fetchall()] if read else []

    def start_all(self, *, account_id: int, anew: bool, now: datetime,
                  limit: int) -> tuple[list[dict[str, object]], frozenset[str]]:
        """Everything Write to files writes now: the first page of its albums, and the items the hourly run (not
        ``anew``) meets that were tried before."""
        [started] = self._run(_START_ALL_SQL, {
            "account_id": int(account_id), "now": now, "anew": bool(anew), "may_write": self._may_write,
            "after_title": "", "after_key": "", "limit": int(limit)})
        return started["albums"] or [], frozenset(started["tried"] or ())

    def start(self, *, account_id: int, albums: Iterable[Mapping[str, object]],
              loose: Iterable[Mapping[str, object]], now: datetime) -> None:
        """The picked rows of ``albums`` and ``loose`` tracks alone, counted anew."""
        picked: dict[tuple[str, object], list[dict[str, object]]] = {}
        for row in albums:
            picked.setdefault(("album_key", str(row["album_key"])), []).extend(named([row]))
        for row in loose:
            picked.setdefault(("track_id", int(row["track_id"])), []).extend(named([row], LOOSE_IDENTITY))
        self._run(_START_PICKED_SQL, {"account_id": int(account_id), "now": now, "anew": True, "picked": json.dumps(
            [{name: value, "rows": rows} for (name, value), rows in picked.items()])})

    def due(self, *, now: datetime, limit: int,
            done: Mapping[str, list[dict[str, object]] | None]) -> list[dict[str, object]]:
        """The items due; those ``done`` since the last look are taken off with it."""
        return self._run(_DUE_SQL, {"now": now, "limit": int(limit), **_done(done)})

    def failed(self, *, library_id: int, album_id: int | None = None, track_id: int | None = None, account_id: int,
               rows: list[dict[str, object]], tried: list[dict[str, object]], reason: str,
               now: datetime) -> str | None:
        """``rows`` of the ``tried`` ones were left as they were: tried again after the next pause. What Log History
        says of it (``told``)."""
        [stored] = self._run(_FAILED_SQL, {
            "item": album_item(album_id) if album_id is not None else track_item(track_id),
            "library_id": int(library_id), "album_id": album_id, "track_id": track_id, "account_id": int(account_id),
            "rows": json.dumps(rows), "tried": json.dumps(tried), "reason": reason[:1024], "now": now,
            "pauses": list(PAUSES), "tries": TRIES})
        return told(reason, stored)

    def done(self, done: Mapping[str, list[dict[str, object]] | None]) -> None:
        """Each item written, with the changes that were tried (None: every one it has)."""
        self._run(_DONE_SQL, _done(done), read=False)

    def wait(self, items: Iterable[str], *, until: datetime | None) -> None:
        """Not tried before ``until`` (None: not again by itself); no try is counted."""
        self._run(_WAIT_SQL, {"items": list(items), "until": until or "infinity"}, read=False)
