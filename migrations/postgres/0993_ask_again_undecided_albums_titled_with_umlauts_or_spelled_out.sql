-- depends on: 0967_ask_again_the_albums_release_rules_19_can_change.sql
-- Matcher 20 reads an album title with umlauts also with each spelled out ("oe" for "ö"), so a title tagged one way
-- finds the release titled the other. Looked up again are the albums the matcher left undecided whose title holds an
-- umlaut or the letters that spell one: one album-release job per artist (or per album without one), never over an
-- active job. A release a person chose is never replaced by a job.
-- Data only: jobs are inserted; no decision, correction or tag is changed here. Rollback: delete the queued jobs of
-- the reason.
create temporary table albums_titled_with_umlauts on commit drop as
select albums.id as album_id, albums.library_id, albums.artist_id
from library.local_album_musicbrainz_releases decisions
join library.local_albums albums
  on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
where decisions.state = 'unresolved' and decisions.decision_source = 'automatic'
  and albums.title ~* '(ae|oe|ue|ä|ö|ü)';

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct library_id, artist_id, 'artist', 'musicbrainz_album_releases', 'release_rules_20', 'queued',
       now(), now(), now()
from albums_titled_with_umlauts where artist_id is not null
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select library_id, album_id, 'album', 'musicbrainz_album_releases', 'release_rules_20', 'queued', now(), now(), now()
from albums_titled_with_umlauts where artist_id is null
on conflict (library_id, local_album_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
do nothing;
