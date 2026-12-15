-- depends on: 0190_create_musicbrainz_release_identity.sql
-- MusicBrainz Delivery 2: a one-time keyed requeue. An album decided as one disc of a
-- multi-disc release now takes that disc's own release when MusicBrainz has one that fits, so
-- each artist with such an automatic decision gets one album-release job (insert-only, never
-- over an active job). The matcher compares its albums again; no decision, match or album row
-- changes here, and the owner's choices are never requeued.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select albums.library_id, albums.artist_id, 'artist', 'musicbrainz_album_releases', 'standalone_disc_release',
       'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.disc_position is not null and decision.decision_source = 'automatic'
  and albums.artist_id is not null
group by albums.library_id, albums.artist_id
order by albums.library_id, albums.artist_id
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;
