-- depends on: 0484_apply_album_bonus_joins.sql
-- The folder rule once made the songs of some applied bonus-only joins a part album of their main album (it did not
-- know a join's songs). The one-time pass 'bonus_joins' (album_bonus_join_queue_pass, version 3) queues those joins
-- too: a join is waiting when it is joined and not applied, as before, or applied with one of its songs on another
-- album than its main album. Each song is looked up by its id; the batch is the next stored joins by id, as before.
-- This file only replaces the function; nothing is changed or computed when it is applied.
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
  from (select batch.id, batch.bonus_album_key, batch.main_album_key,
               batch.state = 'joined' and (batch.applied_at is null or exists (
                 select 1 from unnest(batch.bonus_track_ids) song(track_id)
                 join library.local_tracks tracks on tracks.id = song.track_id
                 join library.local_albums albums on albums.id = tracks.album_id
                 where albums.album_key is distinct from batch.main_album_key)) as waiting
        from (select joins.id, joins.bonus_album_key, joins.main_album_key, joins.state, joins.applied_at,
                     joins.bonus_track_ids
              from library.album_bonus_joins joins
              where joins.library_id = target_library_id and joins.id > after_id
              order by joins.id limit batch_rows) batch) stored;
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
