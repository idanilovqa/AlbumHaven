-- depends on: 0967_ask_again_the_albums_release_rules_19_can_change.sql
-- MusicBrainz Delivery 2: albums that may belong to another release group of their own year are looked up again.
--
-- An edition of the album's year keeps an album in a group begun in another year only when it fits the files as well
-- as the group of that year does (matcher 19). Looked up again, whichever version decided them, are the automatic
-- decisions with every sign that rule needs: a certain release,
-- undated or of another year than the album's, in a group begun in another year; and either a stored group of the
-- same title and artist begun in the album's year, or an album of another year decided into the same group.
-- One album-release job is queued per artist (or per album without one), never over an active job. A release a person
-- chose is never replaced by a job.
-- Data only: jobs are inserted; no decision, correction or tag is changed here. Rollback: delete the queued jobs of
-- the reason.

create temporary table albums_beside_their_year on commit drop as
with decided as materialized (
  select albums.id, albums.library_id, albums.artist_id, albums.release_year, decision.release_group_mbid,
         lower(btrim(groups.title)) as title, releases.artist_credit -> 0 ->> 'artist_mbid' as credited
  from library.local_album_musicbrainz_releases decision
  join library.local_albums albums
    on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
  join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
  where decision.decision_source = 'automatic' and decision.state = 'release' and decision.disc_position is null
    and decision.signals @> array['track_count', 'track_list'] and not 'incomplete' = any(decision.signals)
    and left(groups.first_release_date, 4)::integer <> albums.release_year
    and left(releases.release_date, 4)::integer is distinct from albums.release_year
), begun as materialized (
  -- Each stored group by its title, first credited artist and first year.
  select distinct groups.mbid, lower(btrim(groups.title)) as title, left(groups.first_release_date, 4)::integer as year,
         releases.artist_credit -> 0 ->> 'artist_mbid' as credited
  from integration.musicbrainz_release_groups groups
  join integration.musicbrainz_releases releases on releases.release_group_mbid = groups.mbid
  where groups.first_release_date is not null
)
select found.id as album_id, found.library_id, found.artist_id
from decided found
where exists (select 1 from begun
              where begun.title = found.title and begun.credited = found.credited and begun.year = found.release_year
                and begun.mbid <> found.release_group_mbid)
   or exists (select 1 from library.local_album_musicbrainz_releases beside
              join library.local_albums other
                on other.library_id = beside.library_id and other.album_key = beside.album_key
              where beside.library_id = found.library_id and beside.release_group_mbid = found.release_group_mbid
                and beside.state = 'release' and other.id <> found.id and other.release_year <> found.release_year);

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct library_id, artist_id, 'artist', 'musicbrainz_album_releases', 'group_of_its_year', 'queued',
       now(), now(), now()
from albums_beside_their_year where artist_id is not null
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select library_id, album_id, 'album', 'musicbrainz_album_releases', 'group_of_its_year', 'queued', now(), now(), now()
from albums_beside_their_year where artist_id is null
on conflict (library_id, local_album_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
do nothing;
