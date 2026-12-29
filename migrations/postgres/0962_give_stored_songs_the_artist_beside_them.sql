-- depends on: 0952_match_untagged_folders_with_musicbrainz.sql, 0761_match_loose_tracks_with_musicbrainz.sql
-- MusicBrainz Delivery 2: songs stored before two rules existed get what a scan would give them now.
--
-- library.placeholder_album_passes gains a second one-time pass: the songs stored without an artist, a step of them at
-- a time by id, read through that artist, are published again by the folders' lane while no scan runs. A song takes the
-- artist its folder and the songs beside it name; its tags stay as they were read, and no file is written.
-- The first pass, over the albums named by placeholders, starts again: a placeholder in any language beside an artist
-- counts as a missing album now too.
-- One loose-track job for each stored loose track nothing was ever stored for: its searches were refused each time, or
-- its first job is gone. Insert-only, by key, never over an active job and behind every job queued from now on.
-- Rollback: drop the two columns and delete the queued jobs of the reason.

alter table library.placeholder_album_passes
  add column if not exists after_track_id bigint not null default 0,
  add column if not exists songs_finished_at timestamptz;

update library.placeholder_album_passes set after_album_id = 0, finished_at = null;

insert into ops.metadata_enrichment_jobs (
  library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
  updated_at)
select stored.library_id, file.id, 'track_file', 'musicbrainz_loose_track', 'loose_track_never_answered', 'queued', -10,
       now(), now(), now()
from library.non_album_track_rows stored
cross join lateral (
  select files.id from library.local_track_files files
  where files.track_id = stored.track_id and files.scan_cache_stale is false
  order by files.id limit 1
) file
where not exists (select 1 from library.local_track_musicbrainz_matches matches
                  where matches.library_id = stored.library_id and matches.track_id = stored.track_id)
on conflict (library_id, local_track_file_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
do nothing;
