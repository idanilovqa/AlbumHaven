-- depends on: 0700_create_cover_judgments.sql
-- MusicBrainz Delivery 9: a cover that came with its album can be checked too, when an administrator starts that
-- check. Additive only. Such a check only tells: nothing here, and nothing that reads it, changes a cover.

-- While waiting. 3: the album's existing cover is looked at, after every album without a settled cover.
alter table library.album_cover_states drop constraint if exists album_cover_states_priority_check;
alter table library.album_cover_states add constraint album_cover_states_priority_check check (priority in (0, 1, 2, 3));

-- These albums, where they are in one of these states, are looked at again soon. An album that waits for the check of
-- its existing cover goes on waiting for that, while it has one.
create or replace function library.wait_for_cover(wanted_album_ids bigint[], from_states text[])
returns void language sql set search_path = pg_catalog as $$
  with locked as (
    select states.album_id, nullif(albums.cover_path, '') is null as missing
    from library.album_cover_states states
    join library.local_albums albums on albums.id = states.album_id
    where states.album_id = any(wanted_album_ids) and states.state = any(from_states)
      and (states.state = 'waiting' or not library.cover_is_settled(albums.metadata)
           and (nullif(albums.cover_path, '') is null or library.cover_is_the_apps(albums.id, albums.metadata)))
    order by states.album_id for update of states
  )
  update library.album_cover_states states
  set state = 'waiting', by_id_done = false, attempt_count = 0, next_attempt_at = now(),
      priority = case when states.state = 'waiting' and states.priority = 0 then 0
                      when states.state = 'waiting' and states.priority = 3 and not locked.missing then 3
                      when locked.missing then 1 else 2 end,
      requeued = states.lease_owner is not null,
      waiting_since = case when states.state = 'waiting' then states.waiting_since else now() end
  from locked where states.album_id = locked.album_id
$$;

-- The queue's order (0700's index): existing covers wait behind every album without a settled cover.
drop index if exists library.album_cover_states_due_idx;
create index album_cover_states_due_idx
  on library.album_cover_states ((priority > 0), (priority = 3), by_id_done, priority, next_attempt_at, album_id) where state = 'waiting';
