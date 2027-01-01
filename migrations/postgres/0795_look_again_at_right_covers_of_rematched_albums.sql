-- depends on: 0720_look_again_at_anothers_cover_after_a_release_change.sql
-- depends on: 0724_wait_for_a_releases_covers_once.sql
-- A cover that came with its album and was found right was found right for the release the album was matched to. When
-- the album comes to another release or release group, it gets one more look, free of charge: asked_from_state keeps
-- where it was, and a look that finds nothing to say puts it back there. Additive only: nothing stored is changed, and
-- nothing is put in a queue here.
-- Rollback: create wait_for_cover_of_release again as 0700 has it and wait_for_covers_of of five parameters as 0724 has
-- it, and drop look_again_at_right_covers and wait_for_covers_of of six parameters.

-- 0724's, in the same one read of the album. With "rematched", which says that the album came to another release, one
-- whose own cover was found right gets its free look too. A cover chosen in the app is left alone.
create or replace function library.wait_for_covers_of(
  wanted_album_ids bigint[], changed_library_id bigint, changed_album_keys text[], from_states text[],
  editions_too boolean, rematched boolean)
returns void language sql set search_path = pg_catalog as $$
  with albums as materialized (
    select found.id, nullif(found.cover_path, '') is null as missing,
           coalesce(found.metadata ->> 'remote_cover_url', '') <> '' as linked,
           not library.cover_is_settled(found.metadata)
             and (nullif(found.cover_path, '') is null or library.cover_is_the_apps(found.id, found.metadata)) as is_open,
           library.cover_is_chosen(found.metadata) as chosen
    from (
      select id, cover_path, metadata from library.local_albums where id = any(wanted_album_ids)
      union all
      select id, cover_path, metadata from library.local_albums
      where library_id = changed_library_id and album_key = any(changed_album_keys)
    ) found
  ), locked as (
    select states.album_id, states.lease_owner is not null as leased,
           free.look as free_look, free.was_right,
           case when free.look then 3
                when states.state = 'waiting' and states.priority = 0 then 0
                when states.state = 'waiting' and states.priority = 3 and (albums.linked or not albums.missing) then 3
                when albums.missing then 1 else 2 end as wanted_priority,
           states.state = 'waiting' and not states.by_id_done and states.attempt_count = 0
             and states.next_attempt_at <= now() as waits_already,
           states.priority, states.requeued
    from albums join library.album_cover_states states on states.album_id = albums.id
    cross join lateral (
      select states.lease_owner is null and not albums.is_open and (albums.linked or not albums.missing)
             and (editions_too and states.state = 'not_sure' and states.other_recording is not null
                  or rematched and states.state = 'confirmed' and not albums.chosen) as look,
             states.state = 'confirmed' as was_right
    ) free
    where states.state = any(from_states) and (states.state = 'waiting' or albums.is_open) or free.look
    order by states.album_id for update of states
  ), waiting as (
    update library.album_cover_states states
    set state = 'waiting', by_id_done = false, attempt_count = 0, next_attempt_at = now(),
        priority = locked.wanted_priority, requeued = locked.leased,
        free_look = states.free_look or locked.free_look,
        asked_from_state = case when not locked.free_look then states.asked_from_state when locked.was_right then states.state end,
        asked_from_priority = case when not locked.free_look then states.asked_from_priority when locked.was_right then states.priority end,
        waiting_since = case when states.state = 'waiting' then states.waiting_since else now() end
    from locked
    where states.album_id = locked.album_id
      and not (locked.waits_already and locked.priority = locked.wanted_priority and locked.requeued = locked.leased)
  )
  insert into library.album_edition_checks as checks (album_id)
  select albums.id from albums where editions_too order by albums.id
  on conflict (album_id) do update
  set state = 'waiting', pictures_done = false, open_pictures = 0, attempt_count = 0, next_attempt_at = now(),
      requeued = checks.lease_owner is not null, main_cover = null, main_looked_for = null
  where not (checks.state = 'waiting' and not checks.pictures_done and checks.open_pictures = 0
             and checks.attempt_count = 0 and checks.next_attempt_at <= now()
             and checks.requeued = (checks.lease_owner is not null)
             and checks.main_cover is null and checks.main_looked_for is null)
$$;

create or replace function library.wait_for_covers_of(
  wanted_album_ids bigint[], changed_library_id bigint, changed_album_keys text[], from_states text[],
  editions_too boolean)
returns void language sql set search_path = pg_catalog as $$
  select library.wait_for_covers_of(wanted_album_ids, changed_library_id, changed_album_keys, from_states, editions_too, false)
$$;

-- By key, for albums that came to another release before this migration: that look, and nothing else.
create or replace function library.look_again_at_right_covers(changed_library_id bigint, changed_album_keys text[])
returns void language sql set search_path = pg_catalog as $$
  select library.wait_for_covers_of('{}', changed_library_id, changed_album_keys, '{}', false, true)
$$;

revoke all on function library.wait_for_covers_of(bigint[], bigint, text[], text[], boolean, boolean),
  library.look_again_at_right_covers(bigint, text[]) from public;

-- 0700's, which also says whether the album came to another release. A match taken away gives the look nothing to go by;
-- the next match brings it, also where the row of the one before was deleted.
create or replace function library.wait_for_cover_of_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'UPDATE' and (old.release_mbid, old.release_group_mbid, old.decision_source <> 'automatic' or old.certainty_tier is null)
      is not distinct from (new.release_mbid, new.release_group_mbid, new.decision_source <> 'automatic' or new.certainty_tier is null) then
    return null;
  end if;
  if tg_op = 'DELETE' then
    perform library.wait_for_cover_of_release_change(old.library_id, array[old.album_key]);
  elsif coalesce(new.release_mbid, new.release_group_mbid) is not null
      and (tg_op = 'INSERT' or (old.release_mbid, old.release_group_mbid) is distinct from (new.release_mbid, new.release_group_mbid)) then
    perform library.wait_for_covers_of('{}', new.library_id, array[new.album_key],
                                       array['waiting', 'confirmed', 'not_sure', 'not_found', 'released_without_cover'], true, true);
  else
    perform library.wait_for_cover_of_release_change(new.library_id, array[new.album_key]);
  end if;
  return null;
end $$;
