-- depends on: 0476_record_album_bonus_joins.sql
-- depends on: 0464_queue_album_separation.sql
-- The separation pass applies the bonus-only joins (album_bonus_join_apply.py). A record gets:
-- - an id, which its Log History entry names for Undo;
-- - when the join was applied (applied_at): until its songs are back, the empty bonus album row is kept (never
--   retired as empty albums are), so it keeps its id, key and everything it holds for itself;
-- - the album ratings carried to the main album, which held none for that account (carried: account, rating,
--   updated_at): one still unchanged leaves the main album again when the songs go back;
-- - the reasons the pass and the user end a join with: the main album is gone or holds none of its own songs
--   (album_changed), the user took it apart (user_apart).
-- A record written or changed queues its albums for the pass, and so does a join decided again while it is not
-- applied (its songs changed since, or the two albums hold user choices that differ: the pass looks again). A
-- main album removed or given another key queues the bonus albums joined to it. The main album index covers
-- every state: the songs of a join that ended are found by it. A bonus album row kept for a join is found by
-- album_bonus_joins_pkey (the empty-album retirement predicate).
alter table library.album_bonus_joins add column if not exists id bigint generated always as identity;
alter table library.album_bonus_joins add column if not exists applied_at timestamptz;
-- The album row the join put the songs on, while it is applied: only songs on that row ever go back (a row keeps
-- its id when its key changes in place). No foreign key: the record outlives the row, and an id is not reused.
alter table library.album_bonus_joins add column if not exists main_album_id bigint;
-- jsonb-bound: per account (one album rating each)
alter table library.album_bonus_joins add column if not exists carried jsonb;
-- Where the join's edition holds each bonus song (track_id, disc, position), null without an edition of both;
-- Album Details shows the songs by it.
-- jsonb-bound: per album (one place per bonus song of the one bonus album)
alter table library.album_bonus_joins add column if not exists bonus_places jsonb;
-- The disc the bonus songs are shown as, after the main album's discs, when their files are numbered from 1 again;
-- null for loose bonus tracks.
alter table library.album_bonus_joins add column if not exists bonus_disc integer;
create unique index if not exists album_bonus_joins_id_idx on library.album_bonus_joins (id);

alter table library.album_bonus_joins drop constraint if exists album_bonus_joins_reason_check;
alter table library.album_bonus_joins add constraint album_bonus_joins_reason_check check (reason in (
  'uncertain_match', 'songs_overlap', 'not_on_one_edition', 'several_mains', 'bonus_numbers_unclear', 'main_disc',
  'album_changed', 'user_apart'));
-- 0476 asked an edition of every join; the bonus files' own numbers or name may decide one that no edition holds.
alter table library.album_bonus_joins drop constraint if exists album_bonus_joins_check;
alter table library.album_bonus_joins drop constraint if exists album_bonus_joins_joined_check;
alter table library.album_bonus_joins add constraint album_bonus_joins_joined_check check (
  (state = 'joined') = (main_album_key is not null and main_signature is not null and reason is null));

-- A join the user took apart holds for its songs, whatever key their album has later (a scan adopting a canonical
-- key, an album-tag edit): the matcher finds the user's record by a song of its decision.
create index if not exists album_bonus_joins_user_apart_songs_idx on library.album_bonus_joins
  using gin (bonus_track_ids) where reason = 'user_apart';

drop index if exists library.album_bonus_joins_main_idx;
create index if not exists album_bonus_joins_main_album_idx on library.album_bonus_joins (library_id, main_album_key);

create or replace function library.queue_album_bonus_joins()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  library_ids bigint[];
  album_keys text[];
begin
  -- A decision written or changed, or a join not applied decided again; the pass's own record of applying a
  -- join (applied_at, carried) is neither.
  -- (A statement on the insert trigger cannot name old_rows, so each operation has its own.)
  if tg_op = 'INSERT' then
    select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
    from new_rows rows
    cross join lateral (values (rows.library_id, rows.bonus_album_key), (rows.library_id, rows.main_album_key))
      changed(library_id, album_key);
  else
    select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
    from new_rows rows
    join old_rows earlier on earlier.library_id = rows.library_id and earlier.bonus_album_key = rows.bonus_album_key
    cross join lateral (values (rows.library_id, rows.bonus_album_key), (rows.library_id, rows.main_album_key),
                               (earlier.library_id, earlier.main_album_key)) changed(library_id, album_key)
    where (earlier.state, earlier.main_album_key, earlier.bonus_signature, earlier.main_signature)
          is distinct from (rows.state, rows.main_album_key, rows.bonus_signature, rows.main_signature)
       or (rows.state = 'joined' and rows.applied_at is null and rows.decided_at is distinct from earlier.decided_at);
  end if;
  if album_keys is not null then
    perform library.queue_album_separation_families(library_ids, album_keys, false);
  end if;
  return null;
end
$$;

drop trigger if exists album_bonus_joins_queue_insert on library.album_bonus_joins;
create trigger album_bonus_joins_queue_insert after insert on library.album_bonus_joins
  referencing new table as new_rows for each statement execute function library.queue_album_bonus_joins();
drop trigger if exists album_bonus_joins_queue_update on library.album_bonus_joins;
create trigger album_bonus_joins_queue_update after update on library.album_bonus_joins
  referencing old table as old_rows new table as new_rows for each statement
  execute function library.queue_album_bonus_joins();

revoke all on function library.queue_album_bonus_joins() from public;

-- A main album removed (all its files gone, or retired once empty) queues the bonus albums joined to it: the pass
-- ends those joins and retires a bonus album left without songs, so no empty row stays behind.
create or replace function library.queue_album_bonus_joins_of_removed_mains()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  library_ids bigint[];
  album_keys text[];
begin
  select array_agg(joins.library_id), array_agg(joins.bonus_album_key) into library_ids, album_keys
  from old_rows removed
  join library.album_bonus_joins joins
    on joins.library_id = removed.library_id and joins.main_album_key = removed.album_key
  where joins.applied_at is not null;
  if album_keys is not null then
    perform library.queue_album_separation_families(library_ids, album_keys, false);
  end if;
  return null;
end
$$;

drop trigger if exists album_bonus_joins_queue_removed_mains on library.local_albums;
create trigger album_bonus_joins_queue_removed_mains after delete on library.local_albums
  referencing old table as old_rows for each statement
  execute function library.queue_album_bonus_joins_of_removed_mains();

revoke all on function library.queue_album_bonus_joins_of_removed_mains() from public;

-- The same for a main album given another key in place (a scan adopting its canonical key): per re-keyed row, one
-- lookup by the key it had.
create or replace function library.queue_album_bonus_joins_of_rekeyed_main()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.queue_album_separation_families(array_agg(joins.library_id), array_agg(joins.bonus_album_key), false)
  from library.album_bonus_joins joins
  where joins.library_id = old.library_id and joins.main_album_key = old.album_key and joins.applied_at is not null
  having count(*) > 0;
  return null;
end
$$;

drop trigger if exists album_bonus_joins_queue_rekeyed_main on library.local_albums;
create trigger album_bonus_joins_queue_rekeyed_main after update of album_key on library.local_albums
  for each row when (old.album_key is distinct from new.album_key)
  execute function library.queue_album_bonus_joins_of_rekeyed_main();

revoke all on function library.queue_album_bonus_joins_of_rekeyed_main() from public;

-- A join stored before these triggers existed (0476 alone) waits in no queue. The one-time pass 'bonus_joins'
-- (album_bonus_join_queue_pass, after the three passes of 0464) queues them once per library: the next stored joins
-- by id after its resume point, and the albums of those joined and not applied queued in the same statement.
alter table library.one_time_grouping_passes drop constraint if exists one_time_grouping_passes_pass_check;
alter table library.one_time_grouping_passes add constraint one_time_grouping_passes_pass_check
  check (pass in ('regroup', 'carry', 'copy_labels', 'bonus_joins'));

create or replace function library.queue_stored_album_bonus_joins(
  target_library_id bigint, after_id bigint, batch_rows integer
) returns table (last_id bigint, seen integer, queued integer)
language plpgsql security definer set search_path = pg_catalog as $$
declare
  album_keys text[];
begin
  select max(stored.id), count(*)::integer, (count(*) filter (where stored.waiting))::integer,
         array_agg(stored.bonus_album_key) filter (where stored.waiting)
           || array_agg(stored.main_album_key) filter (where stored.waiting)
    into last_id, seen, queued, album_keys
  from (select joins.id, joins.bonus_album_key, joins.main_album_key,
               joins.state = 'joined' and joins.applied_at is null as waiting
        from library.album_bonus_joins joins
        where joins.library_id = target_library_id and joins.id > after_id
        order by joins.id limit batch_rows) stored;
  if album_keys is not null then
    perform library.queue_album_separation_families(
      array_fill(target_library_id, array[cardinality(album_keys)]), album_keys, false);
  end if;
  return next;
end $$;

revoke all on function library.queue_stored_album_bonus_joins(bigint, bigint, integer) from public;
do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant execute on function library.queue_stored_album_bonus_joins(bigint, bigint, integer) to album_haven_app;
  end if;
end $privileges$;

-- Undo of a join from Log History is recorded as the other undone writes are, named "bonus_join:<record id>".
alter table library.musicbrainz_undone_writes
  drop constraint if exists musicbrainz_undone_writes_undo_ref_check;
alter table library.musicbrainz_undone_writes add constraint musicbrainz_undone_writes_undo_ref_check check (
  undo_ref ~ '^(tags|steps|cue_sheet|cue_tags):[0-9]{1,19}(,[0-9]{1,19}){0,99}$' or undo_ref ~ '^bonus_join:[0-9]{1,19}$');
