-- depends on: 0717_tell_paper_strips_on_covers.sql
-- MusicBrainz Delivery 9: an album's main cover is the one its original and most of its editions share, not that of the
-- edition the files are from. It is found free of charge while the fronts of the editions are read.
-- Additive only. Rollback: drop the columns and take the function of 0703.
alter table library.album_edition_checks
  -- One front of an edition (address, page, year, signature) and the signatures of those that show it in a frame or in part.
  -- Null: none is certain.
  -- jsonb-bound: per album, one front and at most 8 signatures.
  add column if not exists main_cover jsonb,
  -- The release group it was looked for in: after another match it counts no more.
  add column if not exists main_looked_for text check (main_looked_for is null or char_length(main_looked_for) between 1 and 64);

-- As in 0703, and what was found for the release group the album had before is gone.
create or replace function library.wait_for_edition_covers(changed_library_id bigint, changed_album_keys text[])
returns void language sql set search_path = pg_catalog as $$
  insert into library.album_edition_checks as checks (album_id)
  select albums.id from library.local_albums albums
  where albums.library_id = changed_library_id and albums.album_key = any(changed_album_keys)
  order by albums.id
  on conflict (album_id) do update
  set state = 'waiting', pictures_done = false, open_pictures = 0, attempt_count = 0, next_attempt_at = now(),
      requeued = checks.lease_owner is not null, main_cover = null, main_looked_for = null
$$;

-- Once, in one pass: albums whose editions were read before are looked at again. Pictures that were read are not read again.
update library.album_edition_checks
set state = 'waiting', pictures_done = false, open_pictures = 0, attempt_count = 0, next_attempt_at = now(), requeued = lease_owner is not null
where state <> 'added' and main_looked_for is null;
