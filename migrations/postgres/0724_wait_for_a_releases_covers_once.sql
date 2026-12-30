-- depends on: 0713_replace_wrong_covers.sql
-- depends on: 0718_keep_main_covers_of_albums.sql
-- depends on: 0720_look_again_at_anothers_cover_after_a_release_change.sql
-- An album that comes to another release waits for its cover and its editions' covers, as 0713, 0718 and 0720 have it,
-- with fewer reads: the album is read once for all, and a row that already waits as it should is not written again.
--
-- Rollback: create wait_for_cover again as 0713 has it and wait_for_cover_of_release_change as 0720 has it, and drop
-- wait_for_covers_of.

-- The albums of these ids, and those of these keys in this library: where they are in one of these states, they are
-- looked at again soon. An album that waits for the check of its existing cover goes on waiting for that, while it has
-- one. With "editions_too" their editions are looked at anew as well, whatever the state of the cover, and an album told
-- that it shows another recording's cover gets its free look, also where the cover came with the album.
create or replace function library.wait_for_covers_of(
  wanted_album_ids bigint[], changed_library_id bigint, changed_album_keys text[], from_states text[],
  editions_too boolean)
returns void language sql set search_path = pg_catalog as $$
  with albums as materialized (
    select found.id, nullif(found.cover_path, '') is null as missing,
           coalesce(found.metadata ->> 'remote_cover_url', '') <> '' as linked,
           not library.cover_is_settled(found.metadata)
             and (nullif(found.cover_path, '') is null or library.cover_is_the_apps(found.id, found.metadata)) as is_open
    from (
      select id, cover_path, metadata from library.local_albums where id = any(wanted_album_ids)
      union all
      select id, cover_path, metadata from library.local_albums
      where library_id = changed_library_id and album_key = any(changed_album_keys)
    ) found
  ), locked as (
    select states.album_id, states.lease_owner is not null as leased,
           free.look as free_look,
           case when free.look then 3
                when states.state = 'waiting' and states.priority = 0 then 0
                when states.state = 'waiting' and states.priority = 3 and (albums.linked or not albums.missing) then 3
                when albums.missing then 1 else 2 end as wanted_priority,
           states.state = 'waiting' and not states.by_id_done and states.attempt_count = 0
             and states.next_attempt_at <= now() as waits_already,
           states.priority, states.requeued
    from albums join library.album_cover_states states on states.album_id = albums.id
    cross join lateral (
      select editions_too and states.state = 'not_sure' and not albums.is_open and states.other_recording is not null
             and states.lease_owner is null and (albums.linked or not albums.missing) as look
    ) free
    where states.state = any(from_states) and (states.state = 'waiting' or albums.is_open) or free.look
    order by states.album_id for update of states
  ), waiting as (
    update library.album_cover_states states
    set state = 'waiting', by_id_done = false, attempt_count = 0, next_attempt_at = now(),
        priority = locked.wanted_priority, requeued = locked.leased,
        free_look = states.free_look or locked.free_look,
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

create or replace function library.wait_for_cover(wanted_album_ids bigint[], from_states text[])
returns void language sql set search_path = pg_catalog as $$
  select library.wait_for_covers_of(wanted_album_ids, null, '{}', from_states, false)
$$;

create or replace function library.wait_for_cover_of_release_change(changed_library_id bigint, changed_album_keys text[])
returns void language sql set search_path = pg_catalog as $$
  select library.wait_for_covers_of('{}', changed_library_id, changed_album_keys,
                                    array['waiting', 'confirmed', 'not_sure', 'not_found', 'released_without_cover'], true)
$$;

revoke all on function library.wait_for_covers_of(bigint[], bigint, text[], text[], boolean) from public;
