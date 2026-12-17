-- depends on: 0171_create_musicbrainz_artist_enrichment.sql
-- MusicBrainz Delivery 2: an album with no local artist (a compilation, an "A / B" split) gets
-- its own album-release job in the shared enrichment queue, so it shares the artist jobs'
-- leases, retries and provider cooldown. A job targets exactly one artist or one album; artist
-- jobs and their active-job index are unchanged.
alter table ops.metadata_enrichment_jobs
  add column if not exists local_album_id bigint references library.local_albums(id) on delete cascade;
alter table ops.metadata_enrichment_jobs alter column local_artist_id drop not null;
alter table ops.metadata_enrichment_jobs drop constraint if exists metadata_enrichment_jobs_target_kind_check;
alter table ops.metadata_enrichment_jobs
  add constraint metadata_enrichment_jobs_target_kind_check check (target_kind in ('artist', 'album'));
alter table ops.metadata_enrichment_jobs drop constraint if exists metadata_enrichment_jobs_one_target_check;
alter table ops.metadata_enrichment_jobs
  add constraint metadata_enrichment_jobs_one_target_check check (
    (target_kind = 'artist' and local_artist_id is not null and local_album_id is null)
    or (target_kind = 'album' and local_album_id is not null and local_artist_id is null));
create unique index if not exists metadata_enrichment_jobs_active_album_idx
  on ops.metadata_enrichment_jobs (library_id, local_album_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null;

-- One-time backfill, insert-only: each album without an artist that has two songs or more and no
-- release decision yet gets one album-release job. No album, artist or decision row changes,
-- and nothing is inferred from the empty artist rows or their cover choices.
insert into ops.metadata_enrichment_jobs (
  library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select albums.library_id, albums.id, 'album', 'musicbrainz_album_releases', 'album_without_artist', 'queued',
       now(), now(), now()
from library.local_albums albums
where albums.artist_id is null
  and (select count(*) from library.local_tracks tracks where tracks.album_id = albums.id) >= 2
  and not exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key)
order by albums.id
on conflict (library_id, local_album_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
do nothing;
