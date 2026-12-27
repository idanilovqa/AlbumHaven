-- depends on: 0266_mark_problematic_albums_named_by_rule_keys.sql
-- A cover task's save marked its album through albums.id = split_part(task_key, ':', 1)::bigint,
-- guarded only by a regex in the same OR. Seen in auto plan mode: from a session's fifth task
-- save on, PL/pgSQL keeps a generic plan that reads every album on each save, and a key whose
-- number is past bigint fails its save in every plan. Possible, never observed in use: with that
-- generic plan the cast can run as an index condition before the regex, so a normal task's key
-- (uuid hex) fails the save with "invalid input syntax for type bigint". The album id is now read
-- only after the key matches, a number past bigint names no album, and a save without one
-- queries no album. Only this function changes, from 0266's version; its triggers and every
-- other branch stay.

create or replace function library.capture_problematic_input_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  selected record;
  key_number numeric;
  old_album bigint;
  new_album bigint;
begin
  if tg_table_name = 'ignored_repairs' then
    for selected in
      with rule_keys as (
        select old.library_id as library_id, old.repair_key as repair_key, old.metadata ->> 'album_key' as album_key
        where tg_op <> 'INSERT'
        union all
        select new.library_id, new.repair_key, new.metadata ->> 'album_key'
        where tg_op <> 'DELETE'
      ), identities as (
        select library_id, repair_key, album_key,
          case when strpos(repair_key, '::problem-album::') > 0
               then split_part(repair_key, '::problem-album::', 1) end as album_identity
        from rule_keys
      )
      select albums.library_id, albums.id from identities
      join library.local_albums albums on albums.library_id = identities.library_id
       and albums.album_key in (
         identities.album_key, identities.album_identity,
         regexp_replace(identities.album_identity, '::year::[0-9]{4}$', ''))
      union
      select identities.library_id, 0 from identities
      where starts_with(coalesce(identities.album_identity, identities.repair_key), 'loose-source::')
      union
      select tracks.library_id, coalesce(tracks.album_id, 0) from identities
      join library.local_track_files files on files.private_path = split_part(identities.repair_key, '::', 1)
      join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = identities.library_id
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  elsif tg_table_name = 'separate_releases' then
    for selected in select albums.library_id, albums.id from library.local_albums albums
      where (tg_op <> 'INSERT' and albums.library_id = old.library_id
             and (albums.album_key = old.release_key or starts_with(albums.album_key, old.release_key || '::')))
         or (tg_op <> 'DELETE' and albums.library_id = new.library_id
             and (albums.album_key = new.release_key or starts_with(albums.album_key, new.release_key || '::')))
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  elsif tg_table_name = 'album_ratings' then
    if tg_op = 'UPDATE' and (old.library_id, old.album_key, old.rating, old.account_id)
      is not distinct from (new.library_id, new.album_key, new.rating, new.account_id) then return null; end if;
    for selected in select albums.library_id, albums.id from library.local_albums albums
      where (tg_op <> 'INSERT' and albums.library_id = old.library_id and albums.album_key = old.album_key)
         or (tg_op <> 'DELETE' and albums.library_id = new.library_id and albums.album_key = new.album_key)
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  else
    if tg_op = 'UPDATE' and (old.library_id, old.task_key, old.status, old.metadata)
      is not distinct from (new.library_id, new.task_key, new.status, new.metadata) then return null; end if;
    -- Read the album id only from a key the pattern matched, so no plan ever casts
    -- another key (normal tasks are uuid hex); a number past bigint names no album.
    if tg_op <> 'INSERT' and old.task_key ~ '^[0-9]+:search_spotify$' then
      key_number := split_part(old.task_key, ':', 1)::numeric;
      if key_number <= 9223372036854775807 then old_album := key_number::bigint; end if;
    end if;
    if tg_op <> 'DELETE' and new.task_key ~ '^[0-9]+:search_spotify$' then
      key_number := split_part(new.task_key, ':', 1)::numeric;
      if key_number <= 9223372036854775807 then new_album := key_number::bigint; end if;
    end if;
    if old_album is null and new_album is null then return null; end if;
    for selected in select albums.library_id, albums.id from library.local_albums albums
      where (albums.library_id = old.library_id and albums.id = old_album)
         or (albums.library_id = new.library_id and albums.id = new_album)
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  end if;
  return null;
end $$;
