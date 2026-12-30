"""The covers the app changed by itself for a certain problem: one row per change (migration 0722), written in the
transaction that keeps the replaced cover for Undo, with one Log History entry. The rows are history and stay. Undo is
offered for ``UNDO_DAYS`` from the change; after that a row is listed as applied, without it. No path leaves here: the
readers give what a list shows."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from music_app.services.log_history import HistoryScope
from music_app.services.log_history_postgres import APPEND_CTE, append_params
from music_app.services.postgres_connections import pooled_connection

# An image file of the album's folder was selected as it is; the certain release's own front was downloaded and written.
OWN_FROM_FOLDER, OWN_FROM_RELEASE = "own_from_folder", "own_from_release"
# A cover the paid look called wrong gave way to one that is proven the album's.
WRONG_BY_ANSWER = "wrong_by_answer"
# A cover the app put in gave way to a larger copy of the same picture.
BETTER_COPY = "better_copy"
# An album without a cover got one: nothing gave way, no file is kept, and Undo is the choice of no cover.
PUT_IN = "put_in"
# A replacement that had no row (made before changes were recorded, or by a look that stopped before its record).
RECORDED_LATER, RECORDED_LATER_REASON = "recorded_later", "Replaced by the cover check."
UNDO_DAYS = 7
PAGE, PAGE_LIMIT = 50, 100

_RECORD_SQL = """
    insert into library.album_cover_changes (
      library_id, album_id, kind, reason, previous_cover_path, previous_cover_revision, previous_cover_origin,
      kept_cover_path, new_cover_path, new_cover_width, new_cover_height)
    values (%(library_id)s, %(album_id)s, %(kind)s, %(reason)s, nullif(%(previous_path)s, ''), nullif(%(previous_revision)s, ''),
            nullif(%(previous_origin)s, ''), %(kept)s, %(new_path)s, %(width)s, %(height)s)
"""
# Undo is there until ``undo_until``, while the album still keeps that very picture for it (its state row, by its key).
# ``ended_as``: 'undone', the cover the album had was chosen again; 'replaced_by_user', another one was chosen in the app.
UNDO_UNTIL_SQL = f"changes.changed_at + interval '{UNDO_DAYS} days'"
# A cover put in where there was none is still the one shown: the app's own, and no later change of the album's.
_PUT_IN_SHOWN = """(states.replaced_cover_path is null and nullif(albums.cover_path, '') is not null
                                   and library.cover_is_the_apps(albums.id, albums.metadata)
                                   and not exists (select 1 from library.album_cover_changes later
                                                   where later.album_id = changes.album_id and later.id > changes.id))"""
_TOLD = f"""changes.id, changes.album_id, changes.kind, changes.reason, changes.changed_at, changes.ended_at, changes.ended_as,
           changes.new_cover_width as width, changes.new_cover_height as height, {UNDO_UNTIL_SQL} as undo_until,
           coalesce(changes.ended_at is null and now() < {UNDO_UNTIL_SQL}
                    and case when changes.kind = '{PUT_IN}' then {_PUT_IN_SHOWN}
                             else states.replaced_cover_path = changes.kept_cover_path end, false) as can_undo"""
_LAST_SQL = f"""
    select {_TOLD}
    from library.album_cover_changes changes
    join library.local_albums albums on albums.id = changes.album_id
    left join library.album_cover_states states on states.album_id = changes.album_id
    where changes.album_id = %(album_id)s
    order by changes.id desc limit 1
"""
# Newest first, by the primary key: a keyset page, with each album's names by its own primary key. The names are those
# of the list of applied corrections (musicbrainz_corrections_asgi._queue_page). Each lookup is made per row (offset 0): the
# planner reads rows of its own to weigh a merge of whole tables.
_PAGE_SQL = f"""
    select {_TOLD}, albums.album_key, coalesce(albums.corrected_title, albums.title) as album_title,
           coalesce(albums.corrected_album_artist, artists.name, albums.metadata ->> 'album_artist', '') as artist_name,
           coalesce(albums.corrected_release_year, albums.release_year) as year
    from library.album_cover_changes changes
    cross join lateral (select * from library.local_albums where id = changes.album_id offset 0) albums
    left join lateral (select name from library.local_artists
                       where library_id = albums.library_id and id = albums.artist_id offset 0) artists on true
    left join lateral (select replaced_cover_path from library.album_cover_states
                       where album_id = changes.album_id offset 0) states on true
    where changes.library_id = %(library_id)s and (%(before)s::bigint is null or changes.id < %(before)s::bigint)
    order by changes.id desc limit %(limit)s
"""


# One album, by its key: the replacement its state row keeps a picture for, where no row records it.
UNRECORDED_SQL = """not exists (select 1 from library.album_cover_changes changes
                                where changes.album_id = albums.id and changes.kept_cover_path = states.replaced_cover_path)"""
_RECORD_LATER_SQL = f"""
    insert into library.album_cover_changes (library_id, album_id, kind, reason, kept_cover_path, new_cover_path,
                                             new_cover_width, new_cover_height)
    select albums.library_id, albums.id, %(kind)s, %(reason)s, states.replaced_cover_path, albums.cover_path,
           case when jsonb_typeof(albums.metadata -> 'local_cover_width') = 'number'
                then nullif((albums.metadata ->> 'local_cover_width')::integer, 0) end,
           case when jsonb_typeof(albums.metadata -> 'local_cover_height') = 'number'
                then nullif((albums.metadata ->> 'local_cover_height')::integer, 0) end
    from library.album_cover_states states join library.local_albums albums on albums.id = states.album_id
    where states.album_id = %(album_id)s and states.replaced_cover_path is not null and nullif(albums.cover_path, '') is not null
      and {UNRECORDED_SQL}
"""


def record_replacement_later(connection: Any, album_id: int) -> None:
    """The row of a replacement that has none, from what the album keeps of it: one keyed statement, and nothing where
    a row is there. No Log History entry: when it was made is not known."""
    connection.execute(_RECORD_LATER_SQL, {"album_id": int(album_id), "kind": RECORDED_LATER, "reason": RECORDED_LATER_REASON})


def record_cover_change(connection: Any, album: Mapping[str, object], kept: str | None, change: Mapping[str, object]) -> None:
    """One row and one Log History entry for a cover the app changed by itself, in the caller's transaction.
    ``change``: its ``kind`` and ``reason``, and the new cover's ``path``, ``width`` and ``height``. ``kept``:
    the file that keeps the old picture; None for a cover put in where there was none, which replaced nothing."""
    before = album if kept is not None else {}
    connection.execute(_RECORD_SQL, {
        "library_id": album["library_id"], "album_id": album["album_id"], "kind": change["kind"], "reason": change["reason"],
        "previous_path": str(before.get("cover_path") or ""), "previous_revision": str(before.get("cover_revision") or ""),
        "previous_origin": str(before.get("cover_origin") or ""), "kept": kept, "new_path": str(change["path"]),
        "width": change.get("width"), "height": change.get("height")})
    # Names only, as everything Log History shows.
    action, event_type = ("Cover replaced", "cover_replaced") if kept is not None else ("Cover found", "cover_put_in")
    entry = {"action": action, "event_type": event_type, "source": "server", "level": "info",
             "message": str(change["reason"]), "artist": str(album.get("artist") or ""), "album": str(album.get("title") or ""),
             "timestamp": datetime.now(timezone.utc)}
    connection.execute(f"with {APPEND_CTE} select revision from logged",
                       append_params(entry, scope=HistoryScope(library_id=int(album["library_id"]))))


def _url(config: Mapping[str, object]) -> str:
    return str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()


def _shown(row: Mapping[str, object]) -> dict[str, object]:
    return {**row, **{name: row[name] and row[name].isoformat() for name in ("changed_at", "ended_at", "undo_until")}}


def last_cover_change(config: Mapping[str, object], album_id: int) -> dict[str, object] | None:
    """The album's last automatic cover change, by its key; None for an album whose cover the app never changed."""
    with pooled_connection(_url(config)) as connection:
        row = connection.execute(_LAST_SQL, {"album_id": int(album_id)}).fetchone()
    return None if row is None else _shown(row)


def applied_cover_changes(
    config: Mapping[str, object], library_id: int, *, before: int | None = None, limit: int = PAGE,
) -> dict[str, object]:
    """One page of one library's automatic cover changes, newest first: ``changes``, and ``next_before``, the ``before``
    of the next page (None at the end). One row more than the page is read to tell whether there is one."""
    limit = max(1, min(int(limit), PAGE_LIMIT))
    with pooled_connection(_url(config)) as connection:
        rows = connection.execute(_PAGE_SQL, {"library_id": int(library_id), "before": before, "limit": limit + 1}).fetchall()
    page = [_shown(row) for row in rows[:limit]]
    return {"changes": page, "next_before": page[-1]["id"] if len(rows) > limit else None}
