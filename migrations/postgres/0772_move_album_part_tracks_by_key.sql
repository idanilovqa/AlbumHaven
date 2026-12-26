-- depends on: 0464_queue_album_separation.sql
-- library.move_album_part_tracks (0464) again, with the same result and keyed reads. Its joins were left to the
-- planner's row estimates, which know nothing about the arrays' lengths: splitting twenty albums in a library of
-- four thousand read every track twice and every album three times. Each moved track and each album is now looked
-- up by its key (lateral ... offset 0 keeps the lookup per row, whatever the statistics say), and each update
-- names the given track ids.
create or replace function library.move_album_part_tracks(
  target_library_id bigint,
  track_ids bigint[],
  target_keys text[]
)
returns setof text
language plpgsql
as $$
begin
  perform set_config('album_haven.album_separation_move', 'on', true);

  insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)
  select target_library_id, base.artist_id, targets.target_key, base.title, base.release_year, base.metadata
  from (select distinct target_key from unnest(target_keys) as target_key
        where position('::part::' in target_key) > 0) as targets
  cross join lateral (
    select albums.artist_id, albums.title, albums.release_year, albums.metadata
    from library.local_albums as albums
    where albums.library_id = target_library_id
      and albums.album_key = split_part(targets.target_key, '::part::', 1)
    offset 0) as base
  on conflict (library_id, album_key) do nothing;

  return query
  with moves as (
    select * from unnest(track_ids, target_keys) as moves(track_id, target_key)
  ), previous as (
    select moves.track_id, held.album_id, albums.album_key
    from moves
    cross join lateral (
      select tracks.album_id from library.local_tracks as tracks
      where tracks.id = moves.track_id and tracks.library_id = target_library_id
      offset 0) as held
    cross join lateral (
      select albums.album_key from library.local_albums as albums where albums.id = held.album_id
      offset 0) as albums
  ), targets as (
    select moves.track_id, albums.id as album_id, moves.target_key as album_key
    from moves
    cross join lateral (
      select albums.id from library.local_albums as albums
      where albums.library_id = target_library_id and albums.album_key = moves.target_key
      offset 0) as albums
  ), moved as (
    update library.local_tracks as tracks
    set album_id = targets.album_id
    from targets
    where tracks.id = any(track_ids)
      and tracks.id = targets.track_id
      and tracks.library_id = target_library_id
      and tracks.album_id is distinct from targets.album_id
    returning tracks.id as track_id, targets.album_id, targets.album_key
  ), exceptions as (
    update library.local_album_tag_exceptions as exceptions
    set album_key = moved.album_key
    from moved
    where exceptions.library_id = target_library_id
      and exceptions.local_track_id = any(track_ids)
      and exceptions.local_track_id = moved.track_id
      and exceptions.album_key is distinct from moved.album_key
    returning exceptions.id
  ), assertions as (
    update library.local_mbid_assertions as assertions
    set album_id = moved.album_id
    from moved
    where assertions.track_id = any(track_ids)
      and assertions.track_id = moved.track_id
      and assertions.target_kind = 'track'
      and assertions.album_id is distinct from moved.album_id
    returning assertions.id
  ), changed as (
    select albums.artist_id, touched.album_id
    from (select moved.album_id from moved
          union
          select previous.album_id from previous join moved using (track_id)) as touched
    cross join lateral (
      select albums.artist_id from library.local_albums as albums
      where albums.id = touched.album_id and albums.library_id = target_library_id
      offset 0) as albums
  ), compared_artists as (
    -- The albums the tracks left and joined hold other songs now: their artist's albums are compared with
    -- MusicBrainz again, one job per artist, as for a new album. A job already leased may have read the old
    -- songs: it is flagged, and its end queues the comparison again (0464).
    insert into ops.metadata_enrichment_jobs as jobs (
      library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
    select distinct target_library_id, changed.artist_id, 'artist', 'musicbrainz_album_releases', 'album_separated',
           'queued', now(), now(), now()
    from changed where changed.artist_id is not null
    on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
    do update set compare_again = true where jobs.state = 'leased'
    returning jobs.id
  ), compared_albums as (
    -- An album with no artist has its own job (0403), flagged the same way.
    insert into ops.metadata_enrichment_jobs as jobs (
      library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
    select target_library_id, changed.album_id, 'album', 'musicbrainz_album_releases', 'album_separated',
           'queued', now(), now(), now()
    from changed where changed.artist_id is null
    on conflict (library_id, local_album_id, job_kind)
      where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
    do update set compare_again = true where jobs.state = 'leased'
    returning jobs.id
  )
  select moved.album_key from moved
  union
  select previous.album_key from previous join moved using (track_id);

  perform set_config('album_haven.album_separation_move', '', true);
end;
$$;
