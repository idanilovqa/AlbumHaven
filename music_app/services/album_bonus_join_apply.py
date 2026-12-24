"""The separation pass applies the stored bonus-only joins (album_bonus_joins): no file moves, only which album a
song is on.

``bonus_join_steps`` decides, for each stored record of the pass's albums:

- ``join``: a joined record whose two sides are still the songs decided (songs_signature), with every bonus song
  on the bonus album, moves the bonus songs onto the main album, unless the two albums hold user choices that
  differ (CHOICES_DIFFER_SQL: ``apart``, ``choices_differ``).
- ``apart`` (``album_changed``): a joined record whose main album is gone (renamed or removed) ends.
- ``back``: the songs of a record no longer joined that are still on the main album go back to the bonus album.

Songs changed since the decision wait for the matcher's next decision, which the change queued. Each record is
read by its albums' keys; nothing reads the library.

``apply_bonus_joins`` makes it so. The bonus album's row stays while it is joined (the empty-album retirement
leaves it: RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL), with its id, key and all it holds for itself, so its songs go
back to the same album; only its album rating is carried to a main album that holds none for that account, and
leaves it again when the songs go back unless it was changed since. A join, and one ended by changed songs or a
gone main album, each write a Log History line; the user's Undo writes its own (musicbrainz_history_undo).
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from music_app.services.album_bonus_joins import songs_signature


def bonus_join_steps(records: Iterable[Mapping[str, object]]) -> list[tuple]:
    steps: list[tuple] = []
    for record in records:
        bonus_key, main_key = str(record["bonus_album_key"]), str(record.get("main_album_key") or "")
        track_ids = sorted(int(track_id) for track_id in record.get("bonus_track_ids") or [])
        songs = list(record.get("bonus_songs") or [])
        on_main = sorted(int(song["track_id"]) for song in songs if main_key and song.get("current_key") == main_key)
        if record["state"] != "joined":
            if on_main:
                steps.append(("back", bonus_key, on_main, main_key))
            continue
        if not record.get("main_exists"):
            steps.append(("apart", bonus_key, "album_changed"))
            continue
        holds = (sorted(int(song["track_id"]) for song in songs) == track_ids
                 and songs_signature(songs) == record.get("bonus_signature")
                 and songs_signature(record.get("main_songs") or []) == record.get("main_signature"))
        if not holds or any(song.get("current_key") != bonus_key for song in songs):
            continue
        if record.get("choices_differ"):
            steps.append(("apart", bonus_key, "choices_differ"))
        else:
            steps.append(("join", bonus_key, track_ids, main_key))
    return steps


# The records naming the given albums, as bonus or main album, each with both sides' songs as they are now, the
# main album's shown title, and whether the two albums hold user choices that differ (CHOICES_DIFFER_SQL).
# Keyed: the primary key and album_bonus_joins_main_album_idx, then each record's albums and their tracks.
def _records_sql() -> str:
    from music_app.services.album_part_carry_over import CHOICES_DIFFER_SQL
    from music_app.services.musicbrainz_corrections_postgres import shown_rows_column_sql

    return f"""
with given as materialized (
  select album_key from library.local_albums where library_id = %(library_id)s and id = any(%(album_ids)s::bigint[])
)
select joins.id, joins.bonus_album_key, joins.main_album_key, joins.state, joins.reason, joins.bonus_track_ids,
  joins.bonus_signature, joins.main_signature, joins.applied_at is not null as applied,
  main.id as main_album_id, main.id is not null as main_exists, main.title as main_title,
  {shown_rows_column_sql("main")} as main_shown, bonus.id as bonus_album_id,
  coalesce(bonus.title, joins.bonus_album ->> 'title') as bonus_title,
  artists.name as artist_name, editions.title as edition_title,
  (select coalesce(jsonb_agg(jsonb_build_object(
            'track_id', tracks.id, 'title', tracks.title, 'disc_number', tracks.disc_number,
            'track_number', tracks.track_number, 'duration_seconds', tracks.duration_seconds,
            'current_key', albums.album_key,
            'path', (select files.private_path from library.local_track_files files
                     where files.track_id = tracks.id order by files.id limit 1))), '[]'::jsonb)
   from unnest(joins.bonus_track_ids) wanted(id)
   join library.local_tracks tracks on tracks.id = wanted.id and tracks.library_id = joins.library_id
   join library.local_albums albums on albums.id = tracks.album_id) as bonus_songs,
  (select coalesce(jsonb_agg(jsonb_build_object(
            'track_id', tracks.id, 'title', tracks.title, 'disc_number', tracks.disc_number,
            'track_number', tracks.track_number, 'duration_seconds', tracks.duration_seconds)), '[]'::jsonb)
   from (select tracks.* from library.local_tracks tracks where tracks.album_id = main.id offset 0) tracks
   where tracks.id <> all(joins.bonus_track_ids)) as main_songs,
  bonus.id is not null and main.id is not null and {CHOICES_DIFFER_SQL} as choices_differ
from library.album_bonus_joins joins
left join library.local_albums main
  on main.library_id = joins.library_id and main.album_key = joins.main_album_key
left join library.local_albums bonus
  on bonus.library_id = joins.library_id and bonus.album_key = joins.bonus_album_key
left join library.local_artists artists on artists.id = coalesce(main.artist_id, bonus.artist_id)
left join integration.musicbrainz_releases editions on editions.mbid = joins.release_mbid
cross join lateral (select array[main, bonus] as albums) families
where joins.library_id = %(library_id)s
  and (joins.bonus_album_key in (select album_key from given) or joins.main_album_key in (select album_key from given))
order by joins.bonus_album_key
"""


# Joined: the bonus album as it is, and its album ratings carried to the main album, which holds none for that
# account (one statement for the batch).
_JOINED_SQL = """
with joined as (
  select joins.library_id, joins.bonus_album_key, joins.main_album_key
  from library.album_bonus_joins joins
  where joins.library_id = %(library_id)s and joins.bonus_album_key = any(%(keys)s::text[])
), carried as (
  insert into app.album_ratings (account_id, library_id, album_key, rating, provenance, metadata)
  select rated.account_id, joined.library_id, joined.main_album_key, rated.rating, rated.provenance, rated.metadata
  from joined
  join app.album_ratings rated on rated.library_id = joined.library_id and rated.album_key = joined.bonus_album_key
  where rated.rating is not null and not exists (
    select 1 from app.album_ratings held where held.library_id = joined.library_id
      and held.album_key = joined.main_album_key and held.account_id = rated.account_id)
  returning id, account_id, album_key, rating, updated_at
)
update library.album_bonus_joins joins
set applied_at = now(),
    bonus_album = (select jsonb_build_object('artist_id', bonus.artist_id, 'title', bonus.title,
                                             'release_year', bonus.release_year, 'metadata', bonus.metadata)
                   from library.local_albums bonus
                   where bonus.library_id = joins.library_id and bonus.album_key = joins.bonus_album_key),
    carried = (select jsonb_agg(jsonb_build_object('id', carried.id, 'account_id', carried.account_id,
                                                   'rating', carried.rating, 'updated_at', carried.updated_at))
               from carried where carried.album_key = joins.main_album_key)
from joined
where joins.library_id = joined.library_id and joins.bonus_album_key = joined.bonus_album_key
"""
# Apart: none of its songs is on the main album, so nothing stays applied.
_APART_SQL = """
update library.album_bonus_joins
set state = 'apart', reason = reasons.reason, decided_at = now(), applied_at = null, carried = null
from unnest(%(keys)s::text[], %(reasons)s::text[]) reasons(bonus_album_key, reason)
where album_bonus_joins.library_id = %(library_id)s and album_bonus_joins.bonus_album_key = reasons.bonus_album_key
"""
# Back: the bonus album's row again should it be gone, its carried ratings unchanged since off the main album,
# and the record no longer applied. Then its songs move.
_BACK_SQL = """
with back as (
  select joins.* from library.album_bonus_joins joins
  where joins.library_id = %(library_id)s and joins.bonus_album_key = any(%(keys)s::text[])
), remade as (
  insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)
  select back.library_id, (back.bonus_album ->> 'artist_id')::bigint, back.bonus_album_key,
         back.bonus_album ->> 'title', (back.bonus_album ->> 'release_year')::integer,
         coalesce(back.bonus_album -> 'metadata', '{}'::jsonb)
  from back where back.bonus_album is not null
  on conflict (library_id, album_key) do nothing
), uncarried as (
  delete from app.album_ratings ratings
  using back cross join lateral jsonb_to_recordset(coalesce(back.carried, '[]'::jsonb))
    as carried(id bigint, account_id bigint, rating smallint, updated_at timestamptz)
  where ratings.id = carried.id and ratings.album_key = back.main_album_key
    and ratings.rating is not distinct from carried.rating and ratings.updated_at = carried.updated_at
)
update library.album_bonus_joins joins set applied_at = null, carried = null
from back where joins.library_id = back.library_id and joins.bonus_album_key = back.bonus_album_key
"""
_MOVE_SQL = "select library.move_album_part_tracks(%(library_id)s, %(track_ids)s::bigint[], %(keys)s::text[]) as key"


def shown_album_title(title: object, shown: object) -> str:
    """The album's title as shown: an album title correction shown (applied or waiting), else its tag."""
    rows = json.loads(shown) if isinstance(shown, str) else list(shown or [])
    for row in rows:
        if row.get("field") == "album" and not row.get("track_number") and row.get("proposed_value"):
            return str(row["proposed_value"])
    return str(title or "")


def apply_bonus_joins(connection: Any, library_id: int, album_ids: Iterable[int]) -> tuple[str, ...]:
    """Apply the stored bonus-only joins naming the given albums, in the caller's transaction; returns the album
    keys whose songs moved. One keyed read, and writes only for a record that changes: the records, one move of
    every song, and the Log History lines."""
    from psycopg.rows import dict_row

    from music_app.services.empty_local_album_retirement import retire_vacated_local_albums
    from music_app.services.log_history_postgres import append_many

    ids = sorted({int(album_id) for album_id in album_ids})
    if not ids:
        return ()
    parameters = {"library_id": int(library_id)}
    with connection.cursor(row_factory=dict_row) as cursor:
        records = {str(row["bonus_album_key"]): row for row in cursor.execute(
            _records_sql(), {**parameters, "album_ids": ids}).fetchall()}
        steps = bonus_join_steps(records.values())
        if not steps:
            return ()
        by_kind: dict[str, list[tuple]] = {"join": [], "apart": [], "back": []}
        for step in steps:
            by_kind[step[0]].append(step)
        if by_kind["apart"]:
            cursor.execute(_APART_SQL, {**parameters, "keys": [step[1] for step in by_kind["apart"]],
                                        "reasons": [step[2] for step in by_kind["apart"]]})
            # A bonus album whose songs are all gone (deleted with its main album) is no longer kept: retired as
            # any empty album is, so no empty row stays behind. One whose songs still exist stays, for them.
            retire_vacated_local_albums(connection, [
                (int(records[step[1]]["bonus_album_id"]), None) for step in by_kind["apart"]
                if records[step[1]].get("bonus_album_id") is not None and not records[step[1]].get("bonus_songs")])
        if by_kind["back"]:
            cursor.execute(_BACK_SQL, {**parameters, "keys": [step[1] for step in by_kind["back"]]})
        moves = [(track_id, step[3] if step[0] == "join" else step[1])
                 for step in by_kind["join"] + by_kind["back"] for track_id in step[2]]
        changed = {str(row["key"]) for row in cursor.execute(_MOVE_SQL, {
            **parameters, "track_ids": [move[0] for move in moves], "keys": [move[1] for move in moves]}).fetchall()
        } if moves else set()
        if by_kind["join"]:
            cursor.execute(_JOINED_SQL, {**parameters, "keys": [step[1] for step in by_kind["join"]]})
        entries = [_history_entry(step, records[step[1]]) for step in steps]
        if any(entries):
            append_many(connection, int(library_id), [entry for entry in entries if entry])
    return tuple(sorted(changed))


def _history_entry(step: tuple, record: Mapping[str, object]) -> dict[str, object] | None:
    """The step's Log History line: a join, or a join ended by changed songs or a gone main album; None for a join
    never applied, and for the user's Undo, which writes its own."""
    from music_app.services import musicbrainz_history as history

    kind = step[0]
    if kind == "apart" and not record.get("applied") or kind == "back" and record.get("reason") == "user_apart":
        return None
    if kind == "apart" and step[2] == "choices_differ":
        return None
    main_title = shown_album_title(record.get("main_title"), record.get("main_shown"))
    bonus_title = str(record.get("bonus_title") or "")
    songs = list(record.get("bonus_songs") or [])
    album = {"album_title": main_title if kind == "join" else bonus_title, "artist_name": record.get("artist_name")}
    if kind == "join":
        edition = f" (edition: {record['edition_title']})" if record.get("edition_title") else ""
        return history.entry("album_bonus_join", album=album, files=[song.get("path") for song in songs],
                             count=len(songs), undo_ref=history_ref(record),
                             message=f"{len(songs)} bonus songs of {bonus_title} joined {main_title}{edition}. "
                                     "No file was moved.")
    why = (f"{main_title or 'its main album'} was renamed or removed" if kind == "apart"
           else "their songs changed, so they are no longer bonus songs of that edition")
    return history.entry("album_bonus_join_ended", album=album, files=[song.get("path") for song in songs],
                         count=len(songs), message=f"The bonus songs of {bonus_title} are on their own album again: "
                                                   f"{why}. No file was moved.")


def history_ref(record: Mapping[str, object]) -> str:
    """The join's Undo reference in Log History (musicbrainz_history_undo)."""
    return f"bonus_join:{int(record['id'])}"
