-- depends on: 0720_look_again_at_anothers_cover_after_a_release_change.sql
-- depends on: 0724_wait_for_a_releases_covers_once.sql
-- A cover that came with its album and was found right was found right for the release the album was matched to. When
-- the album comes to another release or release group, it gets one more look, free of charge: asked_from_state keeps
-- where it was, and a look that finds nothing to say puts it back there. Additive only: nothing stored is changed, and
-- nothing is put in a queue here.
-- Rollback: create wait_for_cover_of_release again as 0700 has it, and drop look_again_at_right_covers.

-- By key: the albums by (library_id, album_key), their states by album_id. A cover chosen in the app is left alone. An
-- album that waits already goes on waiting as it does.
create or replace function library.look_again_at_right_covers(changed_library_id bigint, changed_album_keys text[])
returns void language sql set search_path = pg_catalog as $$
  update library.album_cover_states states
  set state = 'waiting', priority = 3, by_id_done = false, attempt_count = 0, next_attempt_at = now(), waiting_since = now(),
      free_look = true, asked_from_state = states.state, asked_from_priority = states.priority
  from library.local_albums albums
  where albums.library_id = changed_library_id and albums.album_key = any(changed_album_keys)
    and states.album_id = albums.id and states.state = 'confirmed' and states.lease_owner is null
    and not library.cover_is_chosen(albums.metadata)
    and (nullif(albums.cover_path, '') is not null or nullif(albums.metadata ->> 'remote_cover_url', '') is not null)
$$;

revoke all on function library.look_again_at_right_covers(bigint, text[]) from public;

-- 0700's, and one statement more. A match taken away gives the look nothing to go by; the next match brings it.
create or replace function library.wait_for_cover_of_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'UPDATE' and (old.release_mbid, old.release_group_mbid, old.decision_source <> 'automatic' or old.certainty_tier is null)
      is not distinct from (new.release_mbid, new.release_group_mbid, new.decision_source <> 'automatic' or new.certainty_tier is null) then
    return null;
  end if;
  if tg_op = 'DELETE' then
    perform library.wait_for_cover_of_release_change(old.library_id, array[old.album_key]);
    return null;
  end if;
  perform library.wait_for_cover_of_release_change(new.library_id, array[new.album_key]);
  if coalesce(new.release_mbid, new.release_group_mbid) is not null
      and (tg_op = 'INSERT' or (old.release_mbid, old.release_group_mbid) is distinct from (new.release_mbid, new.release_group_mbid)) then
    perform library.look_again_at_right_covers(new.library_id, array[new.album_key]);
  end if;
  return null;
end $$;
