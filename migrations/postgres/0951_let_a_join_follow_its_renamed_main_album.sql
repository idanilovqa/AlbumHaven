-- depends on: 0484_apply_album_bonus_joins.sql
-- A bonus-only join follows its main album when that gets another title, edition or artist (album_bonus_join_apply,
-- ``follow``), so its extra disc stays a disc of the album. The record only held a hash of the main album's songs. It
-- now names:
-- - the main album's own songs, so that "all of them are on one other album" is known and not guessed. Null: not known,
--   and such a join ends when its main album is renamed, as before. A decision writes them with the hash;
-- - the main album's title when it was joined: an extra disc without a name of its own ("... (Bonus Disc)") is told by
--   it, also after the album has another title.
alter table library.album_bonus_joins add column if not exists main_track_ids bigint[];
alter table library.album_bonus_joins add column if not exists main_title text;

-- A join applied before stands under its main album's title of now (another title ended it): one album read by its key
-- for each such join. Its songs stay null here, as the hash is not one SQL can compute: the one-time pass 'bonus_joins'
-- (album_bonus_join_queue_pass, version 2) names them, by key and in batches, only where they still give that hash.
update library.album_bonus_joins joins
set main_title = main.title
from library.local_albums main
where joins.state = 'joined' and joins.applied_at is not null
  and main.library_id = joins.library_id and main.album_key = joins.main_album_key;

-- 0484's trigger on main albums removed, with one lookup for each: a join over the removed rows read every record, and
-- several albums renamed at once now leave several emptied rows.
create or replace function library.queue_album_bonus_joins_of_removed_mains()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  library_ids bigint[];
  album_keys text[];
begin
  select array_agg(held.library_id), array_agg(held.bonus_album_key) into library_ids, album_keys
  from old_rows removed
  cross join lateral (
    select joins.library_id, joins.bonus_album_key from library.album_bonus_joins joins
    where joins.library_id = removed.library_id and joins.main_album_key = removed.album_key
      and joins.applied_at is not null offset 0) held;
  if album_keys is not null then
    perform library.queue_album_separation_families(library_ids, album_keys, false);
  end if;
  return null;
end
$$;

-- 0484's trigger on a main album given another key in place, which now takes its joins along in the same write: Album
-- Details finds them by that key, and the pass comes only after the save. Only a join of that very row whose named songs
-- are all still on it; any other waits for the pass, which decides. A carried rating the write moved too, by its new time.
create or replace function library.queue_album_bonus_joins_of_rekeyed_main()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.queue_album_separation_families(array_agg(joins.library_id), array_agg(joins.bonus_album_key), false)
  from library.album_bonus_joins joins
  where joins.library_id = old.library_id and joins.main_album_key = old.album_key and joins.applied_at is not null
  having count(*) > 0;
  if found then
    update library.album_bonus_joins joins
    set main_album_key = new.album_key,
        carried = (select jsonb_agg(jsonb_build_object('id', held.id, 'account_id', held.account_id,
                                                       'rating', held.rating, 'updated_at', held.updated_at))
                   from jsonb_to_recordset(coalesce(joins.carried, '[]'::jsonb))
                     as was(id bigint, account_id bigint, rating smallint, updated_at timestamptz)
                   join app.album_ratings held on held.library_id = joins.library_id
                    and held.album_key = new.album_key and held.account_id = was.account_id
                    and held.rating is not distinct from was.rating
                    and (held.updated_at = was.updated_at or (held.id = was.id and held.updated_at = now())))
    where joins.library_id = old.library_id and joins.main_album_key = old.album_key and joins.main_album_id = new.id
      and joins.state = 'joined' and joins.applied_at is not null and joins.main_track_ids is not null
      and not exists (select 1 from library.local_tracks tracks
                      where tracks.id = any(joins.main_track_ids) and tracks.album_id is distinct from new.id);
  end if;
  return null;
end
$$;
-- Rollback: re-run 0484's queue_album_bonus_joins_of_removed_mains and queue_album_bonus_joins_of_rekeyed_main, and drop
-- both columns; a join then ends when its main album gets another title, as before.
