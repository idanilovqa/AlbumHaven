-- depends on: 0530_create_album_discogs_editions.sql
-- depends on: 0403_queue_albums_without_an_artist.sql
-- MusicBrainz Delivery 4, once: every artist with albums that have files, and every such album without an artist,
-- gets one queued Discogs edition check; every artist with a Discogs identity has its Discogs artist read again
-- for its members and bands. Insert-only and idempotent: an active job is kept, nothing is inferred here, and
-- the jobs run last of all background work, within Discogs' rate limit. The background log states how many still
-- wait. From now on an artist is queued when its albums are decided.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct albums.library_id, albums.artist_id, 'artist', 'discogs_album_editions',
       'discogs_editions_backfill', 'queued', now(), now(), now()
from library.local_albums albums
where albums.artist_id is not null
  and exists (select 1 from library.local_tracks tracks
              where tracks.library_id = albums.library_id and tracks.album_id = albums.id)
on conflict do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select albums.library_id, albums.id, 'album', 'discogs_album_editions',
       'discogs_editions_backfill', 'queued', now(), now(), now()
from library.local_albums albums
where albums.artist_id is null
  and exists (select 1 from library.local_tracks tracks
              where tracks.library_id = albums.library_id and tracks.album_id = albums.id)
on conflict do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select identities.library_id, identities.local_artist_id, 'artist', 'discogs_artist_identity',
       'discogs_relationships_backfill', 'queued', now(), now(), now()
from library.local_artist_discogs_identities identities
where identities.state = 'found'
on conflict do nothing;
