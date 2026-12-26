"""The separation pass applies the stored bonus-only joins (album_bonus_joins): no file moves, only which album a
song is on.

``bonus_join_steps`` decides, for each stored record of the pass's albums:

- ``join``: a joined record not applied yet, whose two sides are still the songs decided (songs_signature), with
  every bonus song on the bonus album, moves the bonus songs onto the main album. While the two albums hold user
  choices that differ (CHOICES_DIFFER_SQL) or the songs changed, it stays decided and not applied; the pass looks
  again when either album changes or the matcher decides it again (0484).
- An applied join stands while its main album holds a song of its own with a file and at least one of the bonus
  songs. The matcher does not decide it again: the emptied bonus album is in none of its jobs.
- ``end`` (``album_changed``): an applied join whose main album is gone (renamed, re-keyed or removed), holds
  none of its own songs any more, or holds none of the bonus songs any more (their files were deleted, or their
  tags put them on another album). Its songs go back to the bonus album, except a song whose album tag names the
  album it is on (Edit Tags renamed the joined album, the bonus songs with it): that song is where its tags put
  it, as a scan would have it. A song on a third album while the main album stands stays there too: the join
  did not put it there.
- ``apart`` (``album_changed``): a join never applied whose main album is gone.
- ``back``: a join the user took apart (Undo) is no longer applied, and its songs still on the main album go back
  to the bonus album; when no album has the main album's key any more, the songs its row took along do. None when
  they already left it, or when the bonus album's row is gone.

Each record is read by its albums' keys and locked for the transaction; nothing reads the library.

``apply_bonus_joins`` makes it so. The bonus album's row stays while it is joined (the empty-album retirement
leaves it: RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL), with its id, key and all it holds for itself, so its songs go
back to the same album; only its album rating is carried to a main album that holds none for that account, and
leaves it again when the songs go back unless it was changed since. A join ended leaves no empty row: the bonus
album none of whose songs came back, and a main album left without a song, are retired as empty albums are. A
join, and an applied join the pass ends, each write a Log History line; the user's Undo writes its own
(musicbrainz_history_undo).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from music_app.services.album_bonus_joins import songs_signature


@dataclass(frozen=True)
class Step:
    """What the pass does with one record: ``kind`` (join, end, apart or back), the record's bonus album, the
    songs that move (to the main album for a join, else back to the bonus album) and the reason a join ends."""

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
        on_main = tuple(sorted(int(song["track_id"]) for song in away if song.get("current_key") == main_key))
        # The songs the join holds: those on the main album, or, once no album has its key (re-keyed, removed),
        # those its row took along. A song on another album while the main album stands was put there by
        # something else (the user's Edit Tags move) and stays there.
        held = tuple(sorted(int(song["track_id"]) for song in away if not song.get("tag_names_album")
                            and (not record.get("main_exists") or song.get("current_key") == main_key)))
        if record["state"] != "joined":
            if record.get("applied"):
                back = on_main if record.get("main_exists") else held
                steps.append(Step("back", bonus_key, back if record.get("bonus_exists") else ()))
        elif record.get("applied"):
            if record.get("main_exists") and record.get("main_own_live") and on_main:
                continue
            steps.append(Step("end", bonus_key, held if record.get("bonus_exists") else (), "album_changed"))
        elif not record.get("main_exists"):
            steps.append(Step("apart", bonus_key, (), "album_changed"))
        elif _as_decided(record, songs) and not away and not record.get("choices_differ"):
            steps.append(Step("join", bonus_key, tuple(sorted(int(song["track_id"]) for song in songs))))
    return steps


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
    carried = (select jsonb_agg(jsonb_build_object('id', carried.id, 'account_id', carried.account_id,
                                                   'rating', carried.rating, 'updated_at', carried.updated_at))
               from carried
               join carrying on carrying.account_id = carried.account_id
                and carrying.main_album_key = carried.album_key
               where carrying.bonus_album_key = joins.bonus_album_key)
from joined
where joins.library_id = joined.library_id and joins.bonus_album_key = joined.bonus_album_key
"""
# No longer applied: the carried ratings unchanged since leave the main album, and a join the pass ends (a reason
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
)
update library.album_bonus_joins joins
set state = 'apart', reason = coalesce(ended.reason, joins.reason),
    decided_at = case when ended.reason is null then joins.decided_at else now() end,
    applied_at = null, carried = null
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
        not_applied = [step for step in steps if step.kind != "join"]
        if not_applied:
            cursor.execute(_NOT_APPLIED_SQL, {**parameters, "keys": [step.bonus_key for step in not_applied],
                                              "reasons": [step.reason for step in not_applied]})
        moves = [(track_id, str(records[step.bonus_key]["main_album_key"]) if step.kind == "join" else step.bonus_key)
                 for step in steps for track_id in step.track_ids]
        changed = {str(row["key"]) for row in cursor.execute(_MOVE_SQL, {
            **parameters, "track_ids": [move[0] for move in moves], "keys": [move[1] for move in moves]}).fetchall()
        } if moves else set()
        joined = [step.bonus_key for step in steps if step.kind == "join"]
        if joined:
            cursor.execute(_JOINED_SQL, {**parameters, "keys": joined})
        # A join no longer applied keeps no empty row: the bonus album none of whose songs came back (its ratings
        # go to the one album its songs are on), and a main album left without a song. The retirement's own rule
        # (no track, no applied join) decides; a row that holds a track stays.
        retire_vacated_local_albums(connection, [
            vacated for step in steps if step.kind in ("end", "back")
            for vacated in _left_empty(records[step.bonus_key])])
        entries = [_history_entry(step, records[step.bonus_key]) for step in steps]
        if any(entries):
            append_many(connection, int(library_id), [entry for entry in entries if entry])
    return tuple(sorted(changed))


def _left_empty(record: Mapping[str, object]) -> list[tuple[int, int | None]]:
    """The albums an ended join may have left empty, each with the album its songs went to (none for several)."""
    elsewhere = {int(song["current_album_id"]) for song in record.get("bonus_songs") or []
                 if song.get("tag_names_album") and song.get("current_key") != record["bonus_album_key"]}
    vacated = [(int(record["bonus_album_id"]), next(iter(elsewhere)) if len(elsewhere) == 1 else None)
               ] if record.get("bonus_album_id") is not None else []
    if record.get("main_album_id") is not None:
        vacated.append((int(record["main_album_id"]), None))
    return vacated


def songs_text(count: int) -> str:
    return "1 bonus song" if count == 1 else f"{count} bonus songs"


def _history_entry(step: Step, record: Mapping[str, object]) -> dict[str, object] | None:
    """The step's Log History line: a join, or an applied join the pass ended; None for a join never applied, one
    whose songs are gone with their files, and the user's Undo, which writes its own."""
    from music_app.services import musicbrainz_history as history
    from music_app.services.musicbrainz_history_undo import ref

    songs = list(record.get("bonus_songs") or [])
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
    elsewhere = [song for song in songs if song.get("current_key") != record["bonus_album_key"]]
    stayed = sorted({str(song.get("current_title") or "") for song in elsewhere})
    if stayed and not step.track_ids:
        why = (": their album tag was changed" if all(song.get("tag_names_album") for song in elsewhere)
               else f", no longer of {main_title}")
        message = f"The bonus songs of {bonus_title} are songs of {', '.join(stayed)} now{why}. No file was moved."
    else:
        why = (f"the files of {main_title} are gone" if record.get("main_exists") and record.get("main_songs")
               else f"{main_title or 'its main album'} was renamed or removed")
        message = f"The bonus songs of {bonus_title} are on their own album again: {why}. No file was moved."
    return history.entry("album_bonus_join_ended", album=album, files=files, count=len(songs), message=message)
