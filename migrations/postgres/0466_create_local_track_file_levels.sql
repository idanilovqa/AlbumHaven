-- depends on: 0403_queue_albums_without_an_artist.sql
-- Additive. An album held as one file is cut in the real gaps between its songs: the file is decoded once in the
-- background into its loudness, one byte per CUE frame (1/75 s), so finding the cuts never decodes on a request.
-- This row keeps those levels for the file's size and modification time and the way they were measured
-- (analyzer_version), or, for a file that could not be decoded, its readable reason, so that file is not tried again
-- until it changes. A changed file is measured again. It holds no user choice. Rollback leaves the table unused.
create table if not exists library.local_track_file_levels (
  track_file_id bigint primary key references library.local_track_files(id) on delete cascade,
  file_size_bytes bigint not null,
  modified_at_ns bigint not null,
  analyzer_version text not null,
  frame_count integer,
  levels bytea,
  problem text,
  measured_at timestamptz not null default now(),
  constraint local_track_file_levels_measured_check check (
    (levels is not null and frame_count > 0 and octet_length(levels) = frame_count and problem is null)
    or (levels is null and frame_count is null and char_length(problem) between 1 and 1024))
);

-- The measuring jobs share the enrichment queue (claim, lease, finish) under a job kind of their own, each keyed by
-- the file it measures: a file that goes takes its job with it.
alter table ops.metadata_enrichment_jobs
  add column if not exists local_track_file_id bigint references library.local_track_files(id) on delete cascade;
alter table ops.metadata_enrichment_jobs drop constraint if exists metadata_enrichment_jobs_target_kind_check;
alter table ops.metadata_enrichment_jobs
  add constraint metadata_enrichment_jobs_target_kind_check check (target_kind in ('artist', 'album', 'track_file'));
alter table ops.metadata_enrichment_jobs drop constraint if exists metadata_enrichment_jobs_one_target_check;
alter table ops.metadata_enrichment_jobs
  add constraint metadata_enrichment_jobs_one_target_check check (
    (target_kind = 'artist' and local_artist_id is not null and local_album_id is null and local_track_file_id is null)
    or (target_kind = 'album' and local_album_id is not null and local_artist_id is null and local_track_file_id is null)
    or (target_kind = 'track_file' and local_track_file_id is not null and local_artist_id is null
        and local_album_id is null));
create unique index if not exists metadata_enrichment_jobs_active_track_file_idx
  on ops.metadata_enrichment_jobs (library_id, local_track_file_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null;
-- How far the measuring is: its kind's jobs by when they were queued.
create index if not exists metadata_enrichment_jobs_track_file_progress_idx
  on ops.metadata_enrichment_jobs (library_id, job_kind, created_at)
  where local_track_file_id is not null;

-- Explicit, never default privileges. The app never deletes a row: a removed track file takes its levels with it
-- (the foreign key's cascade runs with the owner's rights).
revoke all on table library.local_track_file_levels from public;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on library.local_track_file_levels to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_track_file_levels to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_track_file_levels to album_haven_migrator;
  end if;
end $$;

-- One-time backfill, insert-only, by key: the one file of each album the matcher decided is one file holding its whole
-- release, whatever its format, gets one measuring job, behind the jobs the matcher queues from now on (priority 0).
-- An album with a working CUE sheet shows as its tracks and is not one file. No album, row or decision changes.
insert into ops.metadata_enrichment_jobs (
  library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
  updated_at)
select albums.library_id, file.id, 'track_file', 'one_file_levels', 'one_file_backfill', 'queued', 0,
       now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
join library.local_tracks tracks on tracks.album_id = albums.id
join library.local_track_files file on file.track_id = tracks.id
where decision.state = 'release' and 'whole_release_in_one_file' = any(decision.signals)
  and (select count(*) from library.local_tracks every_track where every_track.album_id = albums.id) = 1
on conflict (library_id, local_track_file_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
do nothing;
