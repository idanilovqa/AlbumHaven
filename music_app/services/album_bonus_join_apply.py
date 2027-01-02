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
  (``carried``), and shows its cover on the main album when that one was chosen in the app and the main album's
  was not, or when the main album has none (COVER_ON_BONUS_JOIN_SQL); where both were chosen in the app, the main
  album shows both (album_bonus_join_covers). No cover is marked chosen by it, no cover holds a join apart, and
  the main album shows its own again when the join is no longer applied. When the join is no longer applied, that copy leaves the main album if it is unchanged and the
  bonus row still holds the original. A bonus row left without a song is then: retired into the one album all
  its songs are on (its ratings follow them, by the retirement's own carry); kept, when its songs are on several
  albums (no successor is guessed here); retired alone only when none of its songs exists any more. So no step
  that moves nothing drops a rating the user gave while its songs exist on one album.

``bonus_join_steps`` decides, for each stored record of the pass's albums:

- ``join``: a joined record not applied yet, whose two sides are still the songs decided (songs_signature), with
  every bonus song on the bonus album, moves the bonus songs onto the main album. While the two albums hold user
  choices that differ (BONUS_JOIN_CHOICES_DIFFER_SQL) or the songs changed, it stays decided and not applied; the pass looks
  again when either album changes or the matcher decides it again (0484).
- An applied join stands while its main album holds a song of its own with a file and at least one bonus song is
  on the joined row or on the bonus album. The matcher does not decide it again: the emptied bonus album is in
  none of its jobs.
- ``again``: bonus songs of a standing join found on the bonus album go back onto the main album, in the same
  transaction as the write that put them there. A scan writes from the file entries it read at its start: a join
  applied while it runs is not in them, and its next save groups the songs by their tags. So do bonus songs found
  on a part album of the main album, where the folder rule put them before it left a join's songs alone; that part
  album, left empty, is retired into the main album. No Log History line.
- ``follow``: an applied join whose main album holds no song of its own any more, all of them (``main_track_ids``,
  those that still exist) being on one other album, or on the same row under another key: the main album was given
  another title, edition or artist. The join names that album from then on and the bonus songs go there, in the same
  transaction as the rename. It stays the same record, so its Log History entry still takes it apart. It does not
  follow onto an album whose other songs or joins contradict the bonus songs (``_contradicts``).
- ``end`` (``album_changed``): an applied join that no longer stands (the main album's songs split over several
  albums, or gone, or no bonus song left). The songs the rule allows go back.
- ``apart`` (``album_changed``): a join never applied whose main album is gone.
- ``superseded`` (``album_changed``): an applied join all of whose songs a join of the same main album, applied later
  or by this pass, names too. The songs were joined once more under another album title: the later join stands, and
  this one ends without moving a song and without a Log History line. Its album's rating follows the songs. Undo of
  its entry takes the later join apart (musicbrainz_history_undo).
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

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from music_app.services.album_bonus_joins import songs_signature
from music_app.services.musicbrainz_evidence import fold


@dataclass(frozen=True)
class Step:
    """What the pass does with one record: ``kind`` (join, again, follow, superseded, end, apart or back), the
    record's bonus album, the songs that move (to the main album for a join or again, to ``target_key`` for a follow,
    else back to the bonus album) and the reason a join ends."""

    kind: str
    bonus_key: str
    track_ids: tuple[int, ...] = ()
    reason: str | None = None
    target_key: str | None = None


def bonus_join_steps(records: Iterable[Mapping[str, object]]) -> list[Step]:
    steps: list[Step] = []
    records = list(records)
    followed: set[tuple[str, int]] = set()  # The discs these steps put on an album.
    for record in records:
        bonus_key, main_key = str(record["bonus_album_key"]), str(record.get("main_album_key") or "")
        songs = list(record.get("bonus_songs") or [])
        away = [song for song in songs if song.get("current_key") != bonus_key]
        row = record.get("joined_row_id")
        on_row = [song for song in away if row is not None and song.get("current_album_id") == row]
        if record["state"] == "joined" and _later_join(record, records):
            steps.append(Step("superseded", bonus_key, (), "album_changed"))
        elif record["state"] != "joined":
            if record.get("applied"):
                back = _ids(on_row)
                steps.append(Step("back", bonus_key, back if record.get("bonus_exists") else ()))
        elif record.get("applied"):
            if record.get("main_exists") and record.get("main_own_live"):
                home = _ids(song for song in songs if song.get("current_key") == bonus_key or _on_a_part(song, main_key))
                if home and row == record.get("main_album_id"):
                    steps.append(Step("again", bonus_key, home))
                    continue
                if on_row:
                    continue
            elif (target := record.get("renamed_to")) and not _contradicts(record, target, followed):
                target_key = str(target["album_key"])
                standing = [song for song in songs
                            if song in on_row or song.get("current_key") in (bonus_key, target_key)]
                if standing:
                    steps.append(Step("follow", bonus_key, _ids(
                        song for song in standing if song.get("current_key") != target_key), target_key=target_key))
                    if record.get("bonus_disc"):
                        followed.add((target_key, int(record["bonus_disc"])))
                    continue
            back = _ids(song for song in on_row if not song.get("tag_names_album"))
            steps.append(Step("end", bonus_key, back if record.get("bonus_exists") else (), "album_changed"))
        elif not record.get("main_exists"):
            steps.append(Step("apart", bonus_key, (), "album_changed"))
        elif _joins_now(record):
            steps.append(Step("join", bonus_key, tuple(sorted(int(song["track_id"]) for song in songs))))
    return steps


def _joins_now(record: Mapping[str, object]) -> bool:
    """Whether the pass applies the decided join now."""
    songs = list(record.get("bonus_songs") or [])
    return bool(record["state"] == "joined" and not record.get("applied") and record.get("main_exists")
                and _as_decided(record, songs) and not record.get("choices_differ")
                and all(song.get("current_key") == record["bonus_album_key"] for song in songs))


def _later_join(record: Mapping[str, object],
                records: Iterable[Mapping[str, object]]) -> Mapping[str, object] | None:
    """The join that took over all songs of the applied ``record``: of the same main album, applied after it (also
    one the user takes apart now) or applied by this pass; the latest of several."""
    if not record.get("applied"):
        return None
    songs = set(record.get("bonus_track_ids") or [])
    later = [other for other in records
             if other is not record and songs and other.get("main_album_key") == record.get("main_album_key")
             and songs <= set(other.get("bonus_track_ids") or [])
             and (_joins_now(other) or other.get("applied") and _applied_order(other) > _applied_order(record))]
    return max(later, key=lambda other: (not other.get("applied"), _applied_order(other)), default=None)


def _applied_order(record: Mapping[str, object]) -> tuple[float, int]:
    applied_at = record.get("applied_at")
    return (applied_at.timestamp() if applied_at else 0.0, int(record.get("id") or 0))


def _on_a_part(song: Mapping[str, object], main_key: str) -> bool:
    """Whether the bonus song is on a part album of the join's main album: where the folder rule put it while it did
    not know the songs of a join."""
    return str(song.get("current_key") or "").startswith(f"{main_key}::part::")


def _contradicts(record: Mapping[str, object], target: Mapping[str, object], followed: set[tuple[str, int]]) -> bool:
    """Whether the album that now holds the main album's songs has no place for the bonus songs: it has that disc
    already (a join's, or songs of its own), one of its other songs is one of them, or, for loose bonus songs, one
    stands at their place."""
    disc = int(record.get("bonus_disc") or 0)
    if disc and (disc in (target.get("joined_discs") or []) or (str(target["album_key"]), disc) in followed):
        return True
    songs = record.get("bonus_songs") or []
    titles = {fold(song.get("title")) for song in songs}
    places = {(song.get("disc_number") or 1, song["track_number"]) for song in songs if song.get("track_number")}
    return any(fold(other.get("title")) in titles
               or (other.get("disc_number") == disc if disc
                   else (other.get("disc_number") or 1, other.get("track_number")) in places)
               for other in target.get("other_songs") or [])


def _ids(songs: Iterable[Mapping[str, object]]) -> tuple[int, ...]:
    return tuple(sorted(int(song["track_id"]) for song in songs))


def _as_decided(record: Mapping[str, object], songs: list[Mapping[str, object]]) -> bool:
    return (sorted(int(song["track_id"]) for song in songs)
            == sorted(int(track_id) for track_id in record.get("bonus_track_ids") or [])
            and songs_signature(songs) == record.get("bonus_signature")
            and songs_signature(record.get("main_songs") or []) == record.get("main_signature"))


# The records naming the given albums, as bonus or main album, locked for the transaction (a concurrent Undo's
# record is read as it committed), each with both sides' songs as they are now, the main album's shown title,
# its own songs (without those of any join applied to it), whether one has a file, and whether the two albums hold
# user choices that differ.
# Keyed: the given albums by id, their records by the primary key and by album_bonus_joins_main_album_idx (one arm
# each), then each record's albums and their tracks. With a given bonus album's record come the applied joins of its
# main album that name one of its songs: the same songs joined before, under another title.
def _records_sql() -> str:
    from music_app.services.album_bonus_joins import disc_of_release_sql
    from music_app.services.album_bonus_join_covers import BOTH_CHOSEN_SQL
    from music_app.services.album_part_carry_over import BONUS_JOIN_CHOICES_DIFFER_SQL
    from music_app.services.musicbrainz_corrections_postgres import shown_rows_column_sql

    return f"""
with given as materialized (
  select album_key from library.local_albums where library_id = %(library_id)s and id = any(%(album_ids)s::bigint[])
), named as materialized (
  -- One lookup for each album: a join over a batch of them read every record.
  select found.bonus_album_key from given cross join lateral (
    select joins.bonus_album_key from library.album_bonus_joins joins
    where joins.library_id = %(library_id)s and joins.bonus_album_key = given.album_key offset 0) found
  union
  select found.bonus_album_key from given cross join lateral (
    select joins.bonus_album_key from library.album_bonus_joins joins
    where joins.library_id = %(library_id)s and joins.main_album_key = given.album_key offset 0) found
  union
  select found.bonus_album_key from given cross join lateral (
    select others.bonus_album_key
    from library.album_bonus_joins joins
    join library.album_bonus_joins others
      on others.library_id = joins.library_id and others.main_album_key = joins.main_album_key
     and others.applied_at is not null and others.bonus_track_ids && joins.bonus_track_ids
    where joins.library_id = %(library_id)s and joins.bonus_album_key = given.album_key offset 0) found
)
select joins.id, joins.bonus_album_key, joins.main_album_key, joins.state, joins.reason, joins.bonus_track_ids,
  joins.bonus_signature, joins.main_signature, joins.applied_at is not null as applied, joins.applied_at,
  joins.bonus_disc, joins.main_track_ids, {disc_of_release_sql()} as disc_of_release,
  main.id as main_album_id, main.id is not null as main_exists, main.title as main_title,
  coalesce(joins.main_album_id, main.id) as joined_row_id,
  {shown_rows_column_sql("main")} as main_shown,
  bonus.id as bonus_album_id, bonus.id is not null as bonus_exists, bonus.title as bonus_title,
  bonus.metadata ->> 'edition' as bonus_edition,
  artists.name as artist_name, editions.title as edition_title,
  -- A song of its own that is compared (COMPARED_TRACK_SQL's first rule): one with a file not gone, or with none.
  exists (select 1 from library.local_tracks own
          cross join lateral (select count(*) as files, coalesce(bool_or(files.scan_cache_stale is false), false) as live
                              from library.local_track_files files where files.track_id = own.id) held
          where own.album_id = main.id and own.id <> all(joins.bonus_track_ids) and own.id <> all(aside.track_ids)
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
  array(select own.id
        from (select tracks.id from library.local_tracks tracks where tracks.album_id = main.id offset 0) own
        where own.id <> all(joins.bonus_track_ids) and own.id <> all(aside.track_ids) order by own.id) as main_own_ids,
  bonus.id is not null and main.id is not null and {BONUS_JOIN_CHOICES_DIFFER_SQL} as choices_differ,
  {BOTH_CHOSEN_SQL} as both_chosen
from library.album_bonus_joins joins
left join library.local_albums main
  on main.library_id = joins.library_id and main.album_key = joins.main_album_key
left join library.local_albums bonus
  on bonus.library_id = joins.library_id and bonus.album_key = joins.bonus_album_key
left join library.local_artists artists on artists.id = coalesce(main.artist_id, bonus.artist_id)
left join integration.musicbrainz_releases editions on editions.mbid = joins.release_mbid
cross join lateral (select array[main, bonus] as albums) families
-- The songs of the other joins applied to the main album: on its row, and not its own.
cross join lateral (
  select array(select song.track_id
               from library.album_bonus_joins others cross join lateral unnest(others.bonus_track_ids) song(track_id)
               where others.library_id = joins.library_id and others.main_album_key = joins.main_album_key
                 and others.bonus_album_key <> joins.bonus_album_key
                 and others.state = 'joined' and others.applied_at is not null) as track_ids) aside
where joins.library_id = %(library_id)s and joins.bonus_album_key = any(array(select bonus_album_key from named))
order by joins.bonus_album_key
for update of joins
"""


# Where the main album's own songs are, for joins whose main album holds none of them any more: the one album that holds
# all that still exist, with its songs that are neither theirs nor a join's, and the discs joined to it. No row when they
# are on several albums, on the bonus album, on an album itself joined to another, or have no file left.
_RENAMED_TO_SQL = """
select joins.bonus_album_key, target.id as album_id, target.album_key,
  (select coalesce(jsonb_agg(jsonb_build_object('title', tracks.title, 'disc_number', tracks.disc_number,
                                                'track_number', tracks.track_number)), '[]'::jsonb)
   from (select tracks.* from library.local_tracks tracks where tracks.album_id = target.id offset 0) tracks
   where tracks.id <> all(joins.main_track_ids) and tracks.id <> all(joins.bonus_track_ids)
     and tracks.id <> all(there.track_ids)) as other_songs,
  there.discs as joined_discs
from library.album_bonus_joins joins
cross join lateral (
  select min(tracks.album_id) as album_id
  from library.local_tracks tracks
  where tracks.id = any(joins.main_track_ids) and tracks.library_id = joins.library_id
  having min(tracks.album_id) = max(tracks.album_id)) moved
join library.local_albums target on target.id = moved.album_id and target.library_id = joins.library_id
 and target.album_key <> joins.bonus_album_key
cross join lateral (
  select coalesce(array_agg(distinct others.bonus_disc) filter (where others.bonus_disc is not null), '{}') as discs,
         coalesce(array_agg(song.track_id), '{}') as track_ids
  from library.album_bonus_joins others cross join lateral unnest(others.bonus_track_ids) song(track_id)
  where others.library_id = joins.library_id and others.main_album_key = target.album_key
    and others.bonus_album_key <> joins.bonus_album_key
    and others.state = 'joined' and others.applied_at is not null) there
where joins.library_id = %(library_id)s and joins.bonus_album_key = any(%(keys)s::text[])
  and not exists (select 1 from library.album_bonus_joins itself
                  where itself.library_id = joins.library_id and itself.bonus_album_key = target.album_key
                    and itself.applied_at is not null)
  and exists (select 1 from library.local_track_files files
              where files.track_id = any(joins.main_track_ids) and files.scan_cache_stale is false)
"""
# The join names the album its main album's songs are on now. A rating it carried is named there too, while it is still
# that rating: on the row this transaction gave another key, or in the copy a retirement made with its time.
_FOLLOWED_SQL = """
update library.album_bonus_joins joins
set main_album_key = target.album_key, main_album_id = target.id,
    carried = (select jsonb_agg(jsonb_build_object('id', held.id, 'account_id', held.account_id,
                                                   'rating', held.rating, 'updated_at', held.updated_at))
               from jsonb_to_recordset(coalesce(joins.carried, '[]'::jsonb))
                 as was(id bigint, account_id bigint, rating smallint, updated_at timestamptz)
               join app.album_ratings held on held.library_id = joins.library_id
                and held.album_key = target.album_key and held.account_id = was.account_id
                and held.rating is not distinct from was.rating
                and (held.updated_at = was.updated_at or (held.id = was.id and held.updated_at = now())))
from unnest(%(keys)s::text[], %(targets)s::text[]) as given(bonus_album_key, target_key)
join library.local_albums target on target.library_id = %(library_id)s and target.album_key = given.target_key
where joins.library_id = %(library_id)s and joins.bonus_album_key = given.bonus_album_key
"""
# The main album's own songs a join does not name yet: the songs added since its decision, or all of them for a join
# decided before the record named any. One that left the album stays named while it exists, so a main album split in
# several saves reads as split.
_OWN_SONGS_SQL = """
update library.album_bonus_joins joins
set main_track_ids = array(
  select song.id from unnest(joins.main_track_ids) song(id)
  union
  select added.id::bigint from jsonb_array_elements_text(given.track_ids) added(id)
  order by 1)
from jsonb_to_recordset(%(own)s::jsonb) as given(bonus_album_key text, track_ids jsonb)
-- The keys as a list too: by it the records are read by their primary key, whatever the planner takes ``own`` for.
where joins.library_id = %(library_id)s and joins.bonus_album_key = any(%(keys)s::text[])
  and joins.bonus_album_key = given.bonus_album_key
"""


# Joined: its album ratings carried to the main album, which holds none for that account (one statement for the
# batch). The main album takes one rating per account: of several bonus albums joined to it in one batch, the first
# by key carries its rating, and that record alone names it (it leaves with that record's songs).
def _joined_sql() -> str:
    from music_app.services.album_bonus_join_covers import SHOWN_SQL
    from music_app.services.album_part_carry_over import COVER_ON_BONUS_JOIN_SQL

    return _JOINED_SQL.replace("__COVER__", COVER_ON_BONUS_JOIN_SQL).replace("__COVERS__", SHOWN_SQL)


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
), covered as (
  __COVER__
), shown as (
  __COVERS__
)
update library.album_bonus_joins joins
set applied_at = now(),
    (main_album_id, main_title) = (
      select main.id, main.title from library.local_albums main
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
# apart for none (the user's, whose reason stays). A bonus album without its own artist's credit gets it back: a full
# scan took it while the album held no song, and the Gallery lists an album by its credits.
_NOT_APPLIED_SQL = """
with ended as (
  select joins.library_id, joins.bonus_album_key, joins.main_album_key, joins.main_album_id, joins.carried,
         given.reason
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
), uncovered as (
  __COVER__
), credited as (
  insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind, metadata)
  select ended.library_id, bonus.id, bonus.artist_id, 'owner', '{"source": "runtime_scan_cache"}'::jsonb
  from ended
  cross join lateral (
    select albums.id, albums.artist_id from library.local_albums albums
    where albums.library_id = ended.library_id and albums.album_key = ended.bonus_album_key
    offset 0) bonus
  where bonus.artist_id is not null and not exists (
    select 1 from library.local_album_featured_artists held
    where held.album_id = bonus.id and held.featured_kind = 'owner')
  on conflict (library_id, album_id, artist_id, featured_kind) do nothing
)
update library.album_bonus_joins joins
set state = 'apart', reason = coalesce(ended.reason, joins.reason),
    decided_at = case when ended.reason is null then joins.decided_at else now() end,
    applied_at = null, carried = null, main_album_id = null, main_track_ids = null, main_title = null
from ended
where joins.library_id = ended.library_id and joins.bonus_album_key = ended.bonus_album_key
"""


def _not_applied_sql() -> str:
    from music_app.services.album_part_carry_over import COVER_BACK_SQL

    return _NOT_APPLIED_SQL.replace("__COVER__", COVER_BACK_SQL)


_MOVE_SQL = "select library.move_album_part_tracks(%(library_id)s, %(track_ids)s::bigint[], %(keys)s::text[]) as key"


def _planned(cursor: Any, parameters: Mapping[str, object], ids: list[int], *, reads_only: bool = False):
    """The records naming the albums, what the pass does for them, and the songs their joins are to name."""
    sql = _records_sql()
    if reads_only:
        sql = sql.replace("\nfor update of joins\n", "\n")
    records = {str(row["bonus_album_key"]): row
               for row in cursor.execute(sql, {**parameters, "album_ids": ids}).fetchall()}
    if renamed := [key for key, record in records.items() if _main_songs_left(record)]:
        for row in cursor.execute(_RENAMED_TO_SQL, {**parameters, "keys": renamed}).fetchall():
            records[str(row["bonus_album_key"])]["renamed_to"] = row
    steps = bonus_join_steps(records.values())
    return records, steps, _own_songs_to_name(records, steps)


def bonus_joins_to_write(connection: Any, library_id: int, album_ids: Iterable[int]) -> set[int]:
    """Reads only, and locks no record: the given albums apply_bonus_joins would write for."""
    from psycopg.rows import dict_row

    ids = {int(album_id) for album_id in album_ids}
    if not ids:
        return set()
    with connection.cursor(row_factory=dict_row) as cursor:
        records, steps, own = _planned(cursor, {"library_id": int(library_id)}, sorted(ids), reads_only=True)
    found: set[int] = set()
    for key in {step.bonus_key for step in steps} | {item["bonus_album_key"] for item in own}:
        named = ids & {records[key]["bonus_album_id"], records[key]["main_album_id"]}
        if not named:
            return ids  # Reached through another join's songs: the batch as it was read.
        found |= named
    return found


def apply_bonus_joins(connection: Any, library_id: int, album_ids: Iterable[int]) -> tuple[str, ...]:
    """Apply the stored bonus-only joins naming the given albums, in the caller's transaction; returns the album
    keys whose songs moved. One keyed read, a second for a main album that lost all its own songs, and writes only
    for a record that changes: the records, one move of every song, the albums left empty, and the Log History
    lines."""
    from psycopg.rows import dict_row

    from music_app.services.album_bonus_join_covers import both_chosen_covers
    from music_app.services.empty_local_album_retirement import retire_vacated_local_albums
    from music_app.services.log_history_postgres import append_many

    ids = sorted({int(album_id) for album_id in album_ids})
    if not ids:
        return ()
    parameters = {"library_id": int(library_id)}
    with connection.cursor(row_factory=dict_row) as cursor:
        records, steps, own = _planned(cursor, parameters, ids)
        if own:
            _name_own_songs(cursor, parameters, own)
        if not steps:
            return ()
        follows = [step for step in steps if step.kind == "follow"]
        not_applied = [step for step in steps if step.kind not in ("join", "again", "follow")]
        if not_applied:
            cursor.execute(_not_applied_sql(), {**parameters, "keys": [step.bonus_key for step in not_applied],
                                              "reasons": [step.reason for step in not_applied]})
        moves = [(track_id, step.target_key or (str(records[step.bonus_key]["main_album_key"])
                                                if step.kind in ("join", "again") else step.bonus_key))
                 for step in steps for track_id in step.track_ids]
        changed = {str(row["key"]) for row in cursor.execute(_MOVE_SQL, {
            **parameters, "track_ids": [move[0] for move in moves], "keys": [move[1] for move in moves]}).fetchall()
        } if moves else set()
        joined = [step.bonus_key for step in steps if step.kind == "join"]
        if joined:
            covers = both_chosen_covers(cursor, int(library_id), [records[key] for key in joined])
            cursor.execute(_joined_sql(), {**parameters, "keys": joined, "covers": covers})
        # A join no longer applied: the bonus album left without a song follows the rating rule (the module's),
        # and a main album left without a song is retired. The retirement's own rule (no track, no applied join)
        # decides; a row that holds a track stays.
        retire_vacated_local_albums(connection, [
            vacated for step in steps if step.kind in ("end", "back")
            for vacated in _left_empty(records[step.bonus_key], step)] + [
            # The songs' album before they were joined under another title: its ratings follow them.
            (int(records[step.bonus_key]["bonus_album_id"]), _songs_album(_later_join(
                records[step.bonus_key], records.values())))
            for step in steps if step.kind == "superseded" and records[step.bonus_key].get("bonus_album_id")] + [
            # A part album of the main album that gave a standing join its songs back.
            (int(song["current_album_id"]), int(records[step.bonus_key]["main_album_id"]))
            for step in steps if step.kind == "again" for song in records[step.bonus_key].get("bonus_songs") or []
            if _on_a_part(song, str(records[step.bonus_key]["main_album_key"]))] + [
            # The row a renamed main album's songs left, empty now that its bonus songs follow: its ratings go along.
            (int(records[step.bonus_key]["joined_row_id"]), int(records[step.bonus_key]["renamed_to"]["album_id"]))
            for step in follows
            if records[step.bonus_key]["joined_row_id"] not in (None, records[step.bonus_key]["renamed_to"]["album_id"])])
        if follows:
            cursor.execute(_FOLLOWED_SQL, {**parameters, "keys": [step.bonus_key for step in follows],
                                           "targets": [step.target_key for step in follows]})
        entries = [_history_entry(step, records[step.bonus_key]) for step in steps]
        if any(entries):
            append_many(connection, int(library_id), [entry for entry in entries if entry])
    return tuple(sorted(changed))


def _main_songs_left(record: Mapping[str, object]) -> bool:
    """Whether an applied join's main album holds no song of its own any more, while the join says which those were."""
    return bool(record["state"] == "joined" and record.get("applied") and record.get("main_track_ids")
                and not record.get("main_own_ids"))


def _own_songs_to_name(records: Mapping[str, Mapping[str, object]], steps: list[Step]) -> list[dict[str, object]]:
    """The joins applied after ``steps`` whose main album holds own songs they do not name, with those songs. A join
    that names none gets them only while they are still the songs decided (``_songs_as_decided``)."""
    kinds = {step.bonus_key: step.kind for step in steps}
    return [{"bonus_album_key": key, "track_ids": record["main_own_ids"]} for key, record in records.items()
            if (kinds.get(key) in ("join", "again") or (key not in kinds and record.get("applied")))
            and set(record.get("main_own_ids") or []) - set(record.get("main_track_ids") or [])
            and (record.get("main_track_ids") or _songs_as_decided(record))]


def _name_own_songs(cursor: Any, parameters: Mapping[str, object], own: list[dict[str, object]]) -> None:
    cursor.execute(_OWN_SONGS_SQL, {
        **parameters, "keys": [item["bonus_album_key"] for item in own], "own": json.dumps(own)})


def _songs_as_decided(record: Mapping[str, object]) -> bool:
    """Whether the main album's songs still give the decision's signature, made with or without the songs of the other
    joins on it."""
    songs, own = record.get("main_songs") or [], set(record.get("main_own_ids") or [])
    return record.get("main_signature") in (
        songs_signature(songs), songs_signature(song for song in songs if int(song["track_id"]) in own))


# The applied joins after ``after`` up to ``last`` (ids) that name no song of their main album, by those albums' ids.
_UNNAMED_SONGS_SQL = """
select array_agg(distinct main.id) as album_ids
from (select joins.main_album_key from library.album_bonus_joins joins
      where joins.library_id = %(library_id)s and joins.id > %(after)s and joins.id <= %(last)s
        and joins.state = 'joined' and joins.applied_at is not null and joins.main_track_ids is null) unnamed
join library.local_albums main on main.library_id = %(library_id)s and main.album_key = unnamed.main_album_key
"""


def name_main_songs(connection: Any, library_id: int, after: int, last: int) -> int:
    """For the joins with ids after ``after`` up to ``last`` that were applied before a join named its main album's own
    songs: name them where they are still the songs decided. A join whose main album changed since is left without, and
    ends when that album is renamed. Returns how many were named; two keyed reads and one write for the batch."""
    from psycopg.rows import dict_row

    with connection.cursor(row_factory=dict_row) as cursor:
        ids = cursor.execute(_UNNAMED_SONGS_SQL, {"library_id": int(library_id), "after": int(after),
                                                  "last": int(last)}).fetchone()["album_ids"]
        if not ids:
            return 0
        records = {str(row["bonus_album_key"]): row for row in cursor.execute(
            _records_sql(), {"library_id": int(library_id), "album_ids": ids}).fetchall()
            if row["state"] == "joined" and row["applied"] and not row["main_track_ids"]}
        own = _own_songs_to_name(records, [])
        if own:
            _name_own_songs(cursor, {"library_id": int(library_id)}, own)
    return len(own)


def _songs_album(record: Mapping[str, object]) -> int:
    """The album a join's songs are on after the pass: its main album, or its bonus album once taken apart."""
    return int(record["main_album_id" if record["state"] == "joined" else "bonus_album_id"])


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


def songs_text(count: int, *, full_disc: bool = False) -> str:
    songs = "song" if full_disc else "bonus song"
    return f"1 {songs}" if count == 1 else f"{count} {songs}s"


def _history_entry(step: Step, record: Mapping[str, object]) -> dict[str, object] | None:
    """The step's Log History line: a join, or an applied join the pass ended; None for a join never applied, one
    whose songs are gone with their files, songs put on their main album again or joined
    once more since, and the user's Undo, which writes its own. The files are named in the order of their songs."""
    from music_app.services import musicbrainz_history as history
    from music_app.services.album_bonus_joins import is_full_disc
    from music_app.services.musicbrainz_history_undo import ref

    songs = sorted(record.get("bonus_songs") or [], key=lambda song: (
        song.get("disc_number") or 0, song.get("track_number") or 0, str(song.get("path") or "")))
    if step.kind not in ("join", "end") or not songs:
        return None
    main_title = history.shown_album_title(record.get("main_title"), record.get("main_shown"))
    bonus_title = str(record.get("bonus_title") or "")
    full_disc = is_full_disc(record.get("disc_of_release"), bonus_title, record.get("bonus_edition"))
    event, the_songs = ("album_disc_join", "The songs") if full_disc else ("album_bonus_join", "The bonus songs")
    files = [song.get("path") for song in songs]
    if step.kind == "join":
        edition = f" (edition: {record['edition_title']})" if record.get("edition_title") else ""
        return history.entry(
            event, album={"album_title": main_title, "artist_name": record.get("artist_name")},
            files=files, count=len(songs), undo_ref=ref("bonus_join", [record["id"]]),
            message=f"{songs_text(len(songs), full_disc=full_disc)} of {bonus_title} joined {main_title}{edition}."
                    " No file was moved.")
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
            message = f"{the_songs} of {bonus_title} are on their own album again: {why}."
        else:
            verb = "is on its" if len(back) == 1 else "are on their"
            message = (f"{songs_text(len(back), full_disc=full_disc)} of {bonus_title} {verb} own album again: {why}."
                       f" The other songs are songs of {names} now.")
    elif not record.get("bonus_exists") and len(on_joined) == len(stayed):
        message = f"{the_songs} of {bonus_title} stay songs of {names}: {bonus_title} is no longer in the library."
    elif all(song.get("tag_names_album") for song in stayed):
        message = f"{the_songs} of {bonus_title} now belong to {names}, where you moved them."
    else:
        left = "" if on_joined else f", no longer of {main_title}"
        message = f"{the_songs} of {bonus_title} are songs of {names} now{left}."
    moved = back or stayed
    return history.entry(f"{event}_ended", album=album, files=[song.get("path") for song in moved],
                         count=len(moved), message=f"{message} No file was moved.")
