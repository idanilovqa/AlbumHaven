-- depends on: 0700_create_cover_judgments.sql
-- depends on: 0703_create_edition_covers.sql
-- depends on: 0719_look_twice_at_wrong_covers.sql
-- MusicBrainz Delivery 9: an album told that it shows the cover of another recording is looked at again, free of
-- charge, when its decided release changes: what was said of its cover was said by the release it had. Additive only;
-- nothing stored is changed, and nothing is put in a queue here.
-- Rollback: restore wait_for_cover_of_release_change of 0703, then drop the column.

alter table library.album_cover_states
  -- The look the album waits for was asked for by nothing that may cost. When it is done and nobody may be asked about
  -- the cover, the album does not go on waiting for an answer.
  add column if not exists free_look boolean not null default false,
  -- Where the album was when "Check cover" put it first in line: a free look that finds nothing to say, while nobody
  -- may be asked, puts it back there with all that was said of its cover.
  add column if not exists asked_from_state text,
  add column if not exists asked_from_priority smallint;

-- 0703's, which looks at the album's editions anew too, and one statement more: wait_for_cover leaves out a cover that came with its album, so one told as another
-- recording's waits for the look at existing covers again. By key: the albums by (library_id, album_key), their
-- states by album_id.
create or replace function library.wait_for_cover_of_release_change(changed_library_id bigint, changed_album_keys text[])
returns void language sql set search_path = pg_catalog as $$
  select library.wait_for_cover(array(select albums.id from library.local_albums albums
                                      where albums.library_id = changed_library_id and albums.album_key = any(changed_album_keys)),
                                array['waiting', 'confirmed', 'not_sure', 'not_found', 'released_without_cover']);
  select library.wait_for_edition_covers(changed_library_id, changed_album_keys);
  update library.album_cover_states states
  set state = 'waiting', priority = 3, by_id_done = false, attempt_count = 0, next_attempt_at = now(), waiting_since = now(),
      free_look = true
  from library.local_albums albums
  where albums.library_id = changed_library_id and albums.album_key = any(changed_album_keys)
    and states.album_id = albums.id and states.state = 'not_sure' and states.other_recording is not null
    and states.lease_owner is null
    and (nullif(albums.cover_path, '') is not null or nullif(albums.metadata ->> 'remote_cover_url', '') is not null)
$$;
