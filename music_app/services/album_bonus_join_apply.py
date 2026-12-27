"""The separation pass applies the stored bonus-only joins (album_bonus_joins): no file moves, only which album a
song is on.

The one rule for songs and ratings
----------------------------------
A join puts the bonus songs on one album row, the joined row, and remembers it by id (``main_album_id``; a row
keeps its id when its key changes in place).

- Songs. A step moves only bonus songs that are on the joined row, and only back to the bonus album's row. A
  bonus song on any other row was put there by something else (the user's Edit Tags move, a rename that made a
  new row, a scan) and is never moved, whatever became of the main album. Of the songs on the joined row, a step
  of the pass (``end``) also leaves one whose album tag names that album (Edit Tags renamed the joined album in
  place, the bonus songs with it); the user's Undo (``back``) takes every one.
- Ratings. The bonus album's row keeps everything it holds (album and disc ratings among it) for as long as the
  row exists; the join only copies its album rating to a main album that holds none for that account
  (``carried``). When the join is no longer applied, that copy leaves the main album if it is unchanged and the
  bonus row still holds the original. A bonus row left without a song is then: retired into the one album all
  its songs are on (its ratings follow them, by the retirement's own carry); kept, when its songs are on several
  albums (no successor is guessed here); retired alone only when none of its songs exists any more. So no step
  that moves nothing drops a rating the user gave while its songs exist on one album.

``bonus_join_steps`` decides, for each stored record of the pass's albums:

- ``join``: a joined record not applied yet, whose two sides are still the songs decided (songs_signature), with
  every bonus song on the bonus album, moves the bonus songs onto the main album. While the two albums hold user
  choices that differ (CHOICES_DIFFER_SQL) or the songs changed, it stays decided and not applied; the pass looks
  again when either album changes or the matcher decides it again (0484).
- An applied join stands while its main album holds a song of its own with a file and at least one bonus song is
  on the joined row or on the bonus album. The matcher does not decide it again: the emptied bonus album is in
  none of its jobs.
- ``again``: bonus songs of a standing join found on the bonus album go back onto the main album, in the same
  transaction as the write that put them there. A scan writes from the file entries it read at its start: a join
  applied while it runs is not in them, and its next save groups the songs by their tags. No Log History line.
- ``end`` (``album_changed``): an applied join that no longer stands (the main album renamed, re-keyed or
  removed, without a song of its own, or without a bonus song). The songs the rule allows go back.
- ``apart`` (``album_changed``): a join never applied whose main album is gone.
- ``back``: a join the user took apart (Undo) is no longer applied; the songs the rule allows go back, none when
  the bonus album's row is gone.

Each record is read by its albums' keys and locked for the transaction; nothing reads the library.

``apply_bonus_joins`` makes it so. The bonus album's row stays while it is joined (the empty-album retirement
leaves it: RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL), with its id and key, so its songs go back to the same album. A
main album left without a song is retired as empty albums are. A join, and an applied join the pass ends, each
write a Log History line that counts the songs that moved and names the albums the others are on; the user's
Undo writes its own (musicbrainz_history_undo).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from music_app.services.album_bonus_joins import songs_signature


@dataclass(frozen=True)
class Step:
    """What the pass does with one record: ``kind`` (join, again, end, apart or back), the record's bonus album, the
    songs that move (to the main album for a join or again, else back to the bonus album) and the reason a join ends."""

    kind: str
    bonus_key: str
    track_ids: tuple[int, ...] = ()
    reason: str | None = None


def bonus_join_steps(records: Iterable[Mapping[str, object]]) -> list[Step]:
    steps: list[Step] = []
    for record in records:
        bonus_key, main_key = str(record["bonus_album_key"]), str(record.get("main_album_key") or "")
        songs = list(record.get("bonus_songs") or [])
        away = [song for song in songs if song.get("current_key") != bonus_key]
        row = record.get("joined_row_id")
        on_row = [song for song in away if row is not None and song.get("current_album_id") == row]
        if record["state"] != "joined":
            if record.get("applied"):
                back = _ids(on_row)
                steps.append(Step("back", bonus_key, back if record.get("bonus_exists") else ()))
        elif record.get("applied"):
            if record.get("main_exists") and record.get("main_own_live"):
                home = _ids(song for song in songs if song.get("current_key") == bonus_key)
                if home and row == record.get("main_album_id"):
                    steps.append(Step("again", bonus_key, home))
                    continue
                if on_row:
                    continue
            back = _ids(song for song in on_row if not song.get("tag_names_album"))
            steps.append(Step("end", bonus_key, back if record.get("bonus_exists") else (), "album_changed"))
        elif not record.get("main_exists"):
            steps.append(Step("apart", bonus_key, (), "album_changed"))
        elif _as_decided(record, songs) and not away and not record.get("choices_differ"):
            steps.append(Step("join", bonus_key, tuple(sorted(int(song["track_id"]) for song in songs))))
    return steps


def _ids(songs: Iterable[Mapping[str, object]]) -> tuple[int, ...]:
    return tuple(sorted(int(song["track_id"]) for song in songs))


def _as_decided(record: Mapping[str, object], songs: list[Mapping[str, object]]) -> bool:
    return (sorted(int(song["track_id"]) for song in songs)
            == sorted(int(track_id) for track_id in record.get("bonus_track_ids") or [])
            and songs_signature(songs) == record.get("bonus_signature")
            and songs_signature(record.get("main_songs") or []) == record.get("main_signature"))


# The records naming the given albums, as bonus or main album, locked for the transaction (a concurrent Undo's
# record is read as it committed), each with both sides' songs as they are now, the main album's shown title,
# whether it holds a song of its own with a file, and whether the two albums hold user choices that differ.
# Keyed: the given albums by id, their records by the primary key and by album_bonus_joins_main_album_idx (one arm
# each), then each record's albums and their tracks.
def _records_sql() -> str:
    from music_app.services.album_part_carry_over import CHOICES_DIFFER_SQL
    from music_app.services.musicbrainz_corrections_postgres import shown_rows_column_sql

    return f"""
with given as materialized (
  select album_key from library.local_albums where library_id = %(library_id)s and id = any(%(album_ids)s::bigint[])
), named as materialized (
  select joins.bonus_album_key from given
  join library.album_bonus_joins joins
    on joins.library_id = %(library_id)s and joins.bonus_album_key = given.album_key
  union
  select joins.bonus_album_key from given
  join library.album_bonus_joins joins
    on joins.library_id = %(library_id)s and joins.main_album_key = given.album_key
)
select joins.id, joins.bonus_album_key, joins.main_album_key, joins.state, joins.reason, joins.bonus_track_ids,
  joins.bonus_signature, joins.main_signature, joins.applied_at is not null as applied,
  main.id as main_album_id, main.id is not null as main_exists, main.title as main_title,
  coalesce(joins.main_album_id, main.id) as joined_row_id,
  {shown_rows_column_sql("main")} as main_shown,
  bonus.id as bonus_album_id, bonus.id is not null as bonus_exists, bonus.title as bonus_title,
  artists.name as artist_name, editions.title as edition_title,
  -- A song of its own that is compared (COMPARED_TRACK_SQL's first rule): one with a file not gone, or with none.
  exists (select 1 from library.local_tracks own
          cross join lateral (select count(*) as files, coalesce(bool_or(files.scan_cache_stale is false), false) as live
                              from library.local_track_files files where files.track_id = own.id) held
          where own.album_id = main.id and own.id <> all(joins.bonus_track_ids)
            and (held.files = 0 or held.live)) as main_own_live,
  (select coalesce(jsonb_agg(jsonb_build_object(
            'track_id', tracks.id, 'title', tracks.title, 'disc_number', tracks.disc_number,
            'track_number', tracks.track_number, 'duration_seconds', tracks.duration_seconds,
            'current_key', albums.album_key, 'current_album_id', albums.id, 'current_title', albums.title,
            'tag_names_album', coalesce(lower(btrim(files.album_tag)) = lower(btrim(albums.title)), false),
            'path', files.private_path)), '[]'::jsonb)
   from unnest(joins.bonus_track_ids) wanted(id)
   join library.local_tracks tracks on tracks.id = wanted.id and tracks.library_id = joins.library_id
   join library.local_albums albums on albums.id = tracks.album_id
   left join lateral (select found.private_path, found.metadata #>> '{{scan_cache,file_entry,album}}' as album_tag
                      from library.local_track_files found
                      where found.track_id = tracks.id order by found.id limit 1) files on true) as bonus_songs,
  (select coalesce(jsonb_agg(jsonb_build_object(
            'track_id', tracks.id, 'title', tracks.title, 'disc_number', tracks.disc_number,
            'track_number', tracks.track_number, 'duration_seconds', tracks.duration_seconds)), '[]'::jsonb)
   from (select tracks.* from library.local_tracks tracks where tracks.album_id = main.id offset 0) tracks
   where tracks.id <> all(joins.bonus_track_ids)) as main_songs,
  bonus.id is not null and main.id is not null and {CHOICES_DIFFER_SQL} as choices_differ
from named
join library.album_bonus_joins joins
  on joins.library_id = %(library_id)s and joins.bonus_album_key = named.bonus_album_key
left join library.local_albums main
  on main.library_id = joins.library_id and main.album_key = joins.main_album_key
left join library.local_albums bonus
  on bonus.library_id = joins.library_id and bonus.album_key = joins.bonus_album_key
left join library.local_artists artists on artists.id = coalesce(main.artist_id, bonus.artist_id)
left join integration.musicbrainz_releases editions on editions.mbid = joins.release_mbid
cross join lateral (select array[main, bonus] as albums) families
order by joins.bonus_album_key
for update of joins
"""


# Joined: its album ratings carried to the main album, which holds none for that account (one statement for the
# batch). The main album takes one rating per account: of several bonus albums joined to it in one batch, the first
# by key carries its rating, and that record alone names it (it leaves with that record's songs).
_JOINED_SQL = """
with joined as (
  select joins.library_id, joins.bonus_album_key, joins.main_album_key
  from library.album_bonus_joins joins
  where joins.library_id = %(library_id)s and joins.bonus_album_key = any(%(keys)s::text[])
    and joins.state = 'joined'
), carrying as (
  select distinct on (rated.account_id, joined.main_album_key)
         rated.account_id, joined.library_id, joined.main_album_key, joined.bonus_album_key, rated.rating,
         rated.provenance, rated.metadata
  from joined
  join app.album_ratings rated on rated.library_id = joined.library_id and rated.album_key = joined.bonus_album_key
  where rated.rating is not null and not exists (
    select 1 from app.album_ratings held where held.library_id = joined.library_id
      and held.album_key = joined.main_album_key and held.account_id = rated.account_id)
  order by rated.account_id, joined.main_album_key, joined.bonus_album_key
), carried as (
  insert into app.album_ratings (account_id, library_id, album_key, rating, provenance, metadata)
  select account_id, library_id, main_album_key, rating, provenance, metadata from carrying
  returning id, account_id, album_key, rating, updated_at
)
update library.album_bonus_joins joins
set applied_at = now(),
    main_album_id = (select main.id from library.local_albums main
                     where main.library_id = joins.library_id and main.album_key = joins.main_album_key),
    carried = (select jsonb_agg(jsonb_build_object('id', carried.id, 'account_id', carried.account_id,
                                                   'rating', carried.rating, 'updated_at', carried.updated_at))
               from carried
               join carrying on carrying.account_id = carried.account_id
                and carrying.main_album_key = carried.album_key
               where carrying.bonus_album_key = joins.bonus_album_key)
from joined
where joins.library_id = joined.library_id and joins.bonus_album_key = joined.bonus_album_key
"""
# No longer applied: the carried ratings unchanged since leave the main album while the bonus album's row still
# holds the original, and a join the pass ends (a reason
# given) is recorded apart. Only a record still as the pass read it: one joined for a reason given, one already
# apart for none (the user's, whose reason stays).
_NOT_APPLIED_SQL = """
with ended as (
  select joins.library_id, joins.bonus_album_key, joins.main_album_key, joins.carried, given.reason
  from unnest(%(keys)s::text[], %(reasons)s::text[]) given(bonus_album_key, reason)
  join library.album_bonus_joins joins
    on joins.library_id = %(library_id)s and joins.bonus_album_key = given.bonus_album_key
   and (joins.state = 'joined') = (given.reason is not null)
), uncarried as (
  delete from app.album_ratings ratings
  using ended cross join lateral jsonb_to_recordset(coalesce(ended.carried, '[]'::jsonb))
    as carried(id bigint, account_id bigint, rating smallint, updated_at timestamptz)
  where ratings.id = carried.id and ratings.album_key = ended.main_album_key
    and ratings.rating is not distinct from carried.rating and ratings.updated_at = carried.updated_at
    and exists (select 1 from library.local_albums bonus where bonus.library_id = ended.library_id
                and bonus.album_key = ended.bonus_album_key)
)
update library.album_bonus_joins joins
set state = 'apart', reason = coalesce(ended.reason, joins.reason),
    decided_at = case when ended.reason is null then joins.decided_at else now() end,
    applied_at = null, carried = null, main_album_id = null
from ended
where joins.library_id = ended.library_id and joins.bonus_album_key = ended.bonus_album_key
"""
_MOVE_SQL = "select library.move_album_part_tracks(%(library_id)s, %(track_ids)s::bigint[], %(keys)s::text[]) as key"


def apply_bonus_joins(connection: Any, library_id: int, album_ids: Iterable[int]) -> tuple[str, ...]:
    """Apply the stored bonus-only joins naming the given albums, in the caller's transaction; returns the album
    keys whose songs moved. One keyed read, and writes only for a record that changes: the records, one move of
    every song, the albums a join that ended left empty, and the Log History lines."""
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
        not_applied = [step for step in steps if step.kind not in ("join", "again")]
        if not_applied:
            cursor.execute(_NOT_APPLIED_SQL, {**parameters, "keys": [step.bonus_key for step in not_applied],
                                              "reasons": [step.reason for step in not_applied]})
        moves = [(track_id, str(records[step.bonus_key]["main_album_key"])
                  if step.kind in ("join", "again") else step.bonus_key)
                 for step in steps for track_id in step.track_ids]
        changed = {str(row["key"]) for row in cursor.execute(_MOVE_SQL, {
            **parameters, "track_ids": [move[0] for move in moves], "keys": [move[1] for move in moves]}).fetchall()
        } if moves else set()
        joined = [step.bonus_key for step in steps if step.kind == "join"]
        if joined:
            cursor.execute(_JOINED_SQL, {**parameters, "keys": joined})
        # A join no longer applied: the bonus album left without a song follows the rating rule (the module's),
        # and a main album left without a song is retired. The retirement's own rule (no track, no applied join)
        # decides; a row that holds a track stays.
        retire_vacated_local_albums(connection, [
            vacated for step in steps if step.kind in ("end", "back")
            for vacated in _left_empty(records[step.bonus_key], step)])
        entries = [_history_entry(step, records[step.bonus_key]) for step in steps]
        if any(entries):
            append_many(connection, int(library_id), [entry for entry in entries if entry])
    return tuple(sorted(changed))


def _left_empty(record: Mapping[str, object], step: Step) -> list[tuple[int, int | None]]:
    """The albums a join no longer applied may have left empty, each with the album its ratings follow: for the
    bonus album the one album all its songs are on (none when no song of it exists any more; the row is left out,
    and so kept, when they are on several), for the main album none."""
    stayed = {int(song["current_album_id"]) for song in record.get("bonus_songs") or []
              if song.get("current_key") != record["bonus_album_key"]
              and int(song["track_id"]) not in step.track_ids}
    vacated = []
    if record.get("bonus_album_id") is not None and not step.track_ids and len(stayed) <= 1:
        vacated.append((int(record["bonus_album_id"]), next(iter(stayed), None)))
    if record.get("main_album_id") is not None:
        vacated.append((int(record["main_album_id"]), None))
    return vacated


def songs_text(count: int) -> str:
    return "1 bonus song" if count == 1 else f"{count} bonus songs"


def _history_entry(step: Step, record: Mapping[str, object]) -> dict[str, object] | None:
    """The step's Log History line: a join, or an applied join the pass ended; None for a join never applied, one
    whose songs are gone with their files, songs put on their main album again, and the user's Undo, which writes
    its own. The files are named in the order of their songs."""
    from music_app.services import musicbrainz_history as history
    from music_app.services.musicbrainz_history_undo import ref

    songs = sorted(record.get("bonus_songs") or [], key=lambda song: (
        song.get("disc_number") or 0, song.get("track_number") or 0, str(song.get("path") or "")))
    if step.kind not in ("join", "end") or not songs:
        return None
    main_title = history.shown_album_title(record.get("main_title"), record.get("main_shown"))
    bonus_title = str(record.get("bonus_title") or "")
    files = [song.get("path") for song in songs]
    if step.kind == "join":
        edition = f" (edition: {record['edition_title']})" if record.get("edition_title") else ""
        return history.entry(
            "album_bonus_join", album={"album_title": main_title, "artist_name": record.get("artist_name")},
            files=files, count=len(songs), undo_ref=ref("bonus_join", [record["id"]]),
            message=f"{songs_text(len(songs))} of {bonus_title} joined {main_title}{edition}. No file was moved.")
    album = {"album_title": bonus_title, "artist_name": record.get("artist_name")}
    stayed = [song for song in songs if song.get("current_key") != record["bonus_album_key"]
              and int(song["track_id"]) not in step.track_ids]
    # On their own album again: moved there by the step, or by the scan that found the main album changed.
    back = [song for song in songs if song not in stayed]
    names = ", ".join(sorted({str(song.get("current_title") or "") for song in stayed}))
    on_joined = [song for song in stayed if song.get("current_album_id") == record.get("joined_row_id")]
    if back:
        why = (f"the files of {main_title} are gone" if record.get("main_exists") and record.get("main_songs") and not record.get("main_own_live")
               else f"{main_title or 'its main album'} was renamed or removed")
        if not stayed:
            message = f"The bonus songs of {bonus_title} are on their own album again: {why}."
        else:
            verb = "is on its" if len(back) == 1 else "are on their"
            message = (f"{songs_text(len(back))} of {bonus_title} {verb} own album again: {why}. The other songs "
                       f"are songs of {names} now.")
    elif not record.get("bonus_exists") and len(on_joined) == len(stayed):
        message = f"The bonus songs of {bonus_title} stay songs of {names}: {bonus_title} is no longer in the library."
    elif all(song.get("tag_names_album") for song in stayed):
        message = f"The bonus songs of {bonus_title} now belong to {names}, where you moved them."
    else:
        left = "" if on_joined else f", no longer of {main_title}"
        message = f"The bonus songs of {bonus_title} are songs of {names} now{left}."
    moved = back or stayed
    return history.entry("album_bonus_join_ended", album=album, files=[song.get("path") for song in moved],
                         count=len(moved), message=f"{message} No file was moved.")
