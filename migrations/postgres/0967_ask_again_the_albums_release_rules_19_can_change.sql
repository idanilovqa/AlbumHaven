-- depends on: 0476_record_album_bonus_joins.sql
-- MusicBrainz Delivery 2: the albums release rules version 19 can change are looked up again, and no others.
--
-- Each rule names its albums from what is stored. One album-release job is queued per artist (or per album without
-- one), never over an active job, so an album two rules name is asked once; the existing paced queue runs them and
-- shows how far it is. A job compares all of its artist's albums. An artist named only for its certain albums gets
-- a job that sends no request (reason certain_album_artist): the stored release already says whose the album is. It
-- stands first, so a lookup asked for meanwhile is not kept out for long.
-- A release, an artist or a correction a person chose is never replaced by a job.
-- An album artist another artist's name replaces waits for approval from compare rules 22 on: the albums with such a
-- change applied by itself are marked to be compared again, as one run per library (0456).
-- Data only: jobs, marks and run rows are inserted; no decision, correction or tag is changed here. Rollback: delete
-- the queued jobs of the two reasons.

create temporary table release_rules_19_albums on commit drop as
with decided as materialized (
  select albums.id, albums.library_id, albums.artist_id, albums.title, albums.release_year, decision.state,
         decision.release_mbid, decision.release_group_mbid, decision.diagnostic, decision.signals,
         decision.match_quality, decision.certainty_tier, decision.track_pairing, decision.artist_mbid,
         (select count(*) from library.local_tracks tracks
          where tracks.library_id = albums.library_id and tracks.album_id = albums.id) as songs
  from library.local_album_musicbrainz_releases decision
  join library.local_albums albums
    on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  where decision.decision_source = 'automatic'
), crossed as (
  -- Two songs or more, in order, each under a title that is another song's of the release.
  select found.id
  from decided found
  join integration.musicbrainz_releases releases on releases.mbid = found.release_mbid
  cross join lateral (
    select count(*) as titles
    from jsonb_array_elements(coalesce(found.track_pairing, '[]'::jsonb)) pairs(pair)
    join library.local_tracks tracks
      on tracks.id = (pairs.pair ->> 'local_track_id')::bigint and tracks.album_id = found.id
    where lower(btrim(tracks.title)) <> ''
      and exists (select 1 from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) medium,
                       jsonb_array_elements(coalesce(medium -> 'tracks', '[]'::jsonb)) track
                  where lower(btrim(track ->> 'title')) = lower(btrim(tracks.title)))
      and not exists (select 1 from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) medium,
                           jsonb_array_elements(coalesce(medium -> 'tracks', '[]'::jsonb)) track
                      where medium ->> 'position' = pairs.pair ->> 'release_disc'
                        and track ->> 'position' = pairs.pair ->> 'release_position'
                        and lower(btrim(track ->> 'title')) = lower(btrim(tracks.title)))) other
  where found.state = 'release' and found.match_quality = 'order_exact' and other.titles >= 2
), songs_alone as (
  -- Fewer than five songs, another title and another credit nothing else settles.
  select found.id
  from decided found
  join integration.musicbrainz_releases releases on releases.mbid = found.release_mbid
  where found.state = 'release' and found.songs < 5 and 'artist_differs' = any(found.signals)
    and not (found.signals && array['related_artist', 'linked_artist', 'track_artist', 'no_artist_named', 'folder_artist'])
    and lower(btrim(found.title)) <> lower(btrim(releases.title))
), second_disc as (
  -- Numbers that repeat without a disc tag, with a file no pair names as long as its number on a further disc.
  select found.id
  from decided found
  join integration.musicbrainz_releases releases on releases.mbid = found.release_mbid
  where found.state = 'release' and jsonb_array_length(coalesce(releases.media, '[]'::jsonb)) > 1
    and not exists (select 1 from library.local_tracks tracks
                    where tracks.library_id = found.library_id and tracks.album_id = found.id
                      and coalesce(tracks.disc_number, 0) <> 0)
    and exists (select 1 from library.local_tracks tracks
                where tracks.library_id = found.library_id and tracks.album_id = found.id
                  and tracks.track_number is not null group by tracks.track_number having count(*) > 1)
    and exists (select 1 from library.local_tracks tracks
                join jsonb_array_elements(releases.media) medium on (medium ->> 'position')::integer > 1
                cross join jsonb_array_elements(coalesce(medium -> 'tracks', '[]'::jsonb)) track
                where tracks.library_id = found.library_id and tracks.album_id = found.id
                  and not coalesce(found.track_pairing, '[]'::jsonb)
                        @> jsonb_build_array(jsonb_build_object('local_track_id', tracks.id))
                  and track ->> 'position' = tracks.track_number::text
                  and abs(tracks.duration_seconds::numeric - (track ->> 'length')::numeric / 1000) <= 3)
), contested as (
  -- One release group for two local albums of different years whose songs of one place and title differ in length.
  select distinct found.id
  from decided found
  join decided other
    on other.library_id = found.library_id and other.release_group_mbid = found.release_group_mbid
   and other.id <> found.id and other.release_year <> found.release_year and other.state = 'release'
  cross join lateral (
    select count(*) as songs,
           percentile_cont(0.5) within group (order by abs(mine.duration_seconds - theirs.duration_seconds)) as gap
    from library.local_tracks mine
    join library.local_tracks theirs
      on theirs.album_id = other.id and theirs.track_number = mine.track_number
     and coalesce(nullif(theirs.disc_number, 0), 1) = coalesce(nullif(mine.disc_number, 0), 1)
     and lower(btrim(theirs.title)) = lower(btrim(mine.title))
    where mine.album_id = found.id and mine.duration_seconds > 0 and theirs.duration_seconds > 0) shared
  where found.state = 'release' and shared.songs >= 3 and shared.gap > 3
), fits_by_songs as (
  select found.id
  from decided found
  where found.state = 'unresolved' and found.diagnostic = 'no_title_match' and found.songs >= 4
    and (exists (select 1 from library.local_artist_musicbrainz_matches matches
                 where matches.library_id = found.library_id and matches.local_artist_id = found.artist_id
                   and matches.state = 'matched')
         or exists (select 1 from library.local_albums albums
                    join library.local_album_artist_identities identities
                      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
                    where albums.id = found.id))
), joinable as (
  -- A smaller album of one artist and release group with no join decision yet.
  select small.id
  from decided small
  join library.local_albums named on named.id = small.id
  where small.release_group_mbid is not null and small.artist_id is not null and small.songs > 0
    and exists (select 1 from decided larger
                where larger.library_id = small.library_id and larger.artist_id = small.artist_id
                  and larger.release_group_mbid = small.release_group_mbid and larger.id <> small.id
                  and larger.songs > small.songs)
    and not exists (select 1 from library.album_bonus_joins joins
                    where joins.library_id = small.library_id and joins.bonus_album_key = named.album_key)
), certain_artist as (
  -- A certain album of one credited artist without an artist of its own: its stored release says whose it is.
  select found.id
  from decided found
  join library.local_albums named on named.id = found.id
  join integration.musicbrainz_releases releases on releases.mbid = found.release_mbid
  where found.state = 'release' and found.match_quality = 'order_exact' and found.certainty_tier is null
    and found.artist_mbid is null and jsonb_array_length(releases.artist_credit) = 1
    and not exists (select 1 from library.local_album_artist_identities identities
                    where identities.library_id = named.library_id and identities.album_key = named.album_key)
), listed as (
  select id, 'crossed_titles' as rule from crossed
  union all select id, 'songs_alone' from songs_alone
  union all select id, 'second_disc' from second_disc
  union all select id, 'contested_group' from contested
  union all select id, 'fits_by_songs' from fits_by_songs
  union all select id, 'album_join' from joinable
  union all select id, 'certain_artist' from certain_artist
)
select albums.library_id, albums.id as album_id, albums.artist_id, bool_or(listed.rule <> 'certain_artist') as lookup
from listed join library.local_albums albums on albums.id = listed.id
group by albums.library_id, albums.id, albums.artist_id;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select library_id, artist_id, 'artist', 'musicbrainz_album_releases',
       case when bool_or(lookup) then 'release_rules_19' else 'certain_album_artist' end, 'queued',
       case when bool_or(lookup) then now() else timestamptz '2000-01-01 00:00+00' end, now(), now()
from release_rules_19_albums where artist_id is not null
group by library_id, artist_id
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select library_id, album_id, 'album', 'musicbrainz_album_releases',
       case when lookup then 'release_rules_19' else 'certain_album_artist' end, 'queued',
       case when lookup then now() else timestamptz '2000-01-01 00:00+00' end, now(), now()
from release_rules_19_albums where artist_id is null
on conflict (library_id, local_album_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
do nothing;

do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in select id from library.libraries order by id loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'rules-22') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select distinct albums.id, run
    from library.local_album_musicbrainz_correction_rows correction
    join library.local_albums albums
      on albums.library_id = correction.library_id and albums.album_key = correction.album_key
    where correction.library_id = library and correction.field = 'album_artist'
      and correction.kind = 'album_artist_renamed' and correction.mode = 'auto';
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
