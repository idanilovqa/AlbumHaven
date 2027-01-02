-- depends on: 0476_record_album_bonus_joins.sql
-- depends on: 0993_ask_again_undecided_albums_titled_with_umlauts_or_spelled_out.sql
-- Matcher 22: whole discs of one release are one album also when the album of the earliest disc is titled as the
-- release and a later one by its disc's own name (album_bonus_joins). Looked up again are the albums held for one disc
-- of a release another local album holds another disc of, where the two are not joined yet: one album-release job per
-- artist (or per album without one), never over an active job. A job compares all of its artist's albums and decides
-- their joins. A release a person chose is never replaced by a job, and a disc a person keeps apart is not joined.
-- Data only: jobs are inserted; no decision, join, correction or tag is changed here. Rollback: delete the queued jobs
-- of the reason.
create temporary table albums_on_discs_of_one_release on commit drop as
select distinct albums.id as album_id, albums.library_id, albums.artist_id
from library.local_album_musicbrainz_releases decisions
join library.local_album_musicbrainz_releases sibling
  on sibling.library_id = decisions.library_id and sibling.release_mbid = decisions.release_mbid
 and sibling.album_key <> decisions.album_key and sibling.state = 'release'
 and sibling.disc_position <> decisions.disc_position
join library.local_albums albums
  on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
where decisions.state = 'release' and decisions.disc_position is not null
  and not exists (select 1 from library.album_bonus_joins joins
                  where joins.library_id = decisions.library_id and joins.state = 'joined'
                    and joins.bonus_album_key in (decisions.album_key, sibling.album_key));

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct library_id, artist_id, 'artist', 'musicbrainz_album_releases', 'release_rules_22', 'queued',
       now(), now(), now()
from albums_on_discs_of_one_release where artist_id is not null
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select library_id, album_id, 'album', 'musicbrainz_album_releases', 'release_rules_22', 'queued', now(), now(), now()
from albums_on_discs_of_one_release where artist_id is null
on conflict (library_id, local_album_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
do nothing;
