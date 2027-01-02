-- depends on: 0192_create_musicbrainz_album_credits_and_artist_groups.sql
-- An artist credited with others on every matched album is settled by his own name (a composer beside the
-- orchestra and its conductor). Artists still without a confident match who have a matched album whose release
-- credits more than one artist are looked at again: one ordinary album-release job per artist, never over an active
-- job. With MusicBrainz unreachable such a job waits and is tried again, as any other; nothing fails.
-- A match a person made is never replaced by a job.
-- Data only: jobs are inserted; no match, decision or tag is changed here. Rollback: delete the queued jobs of the
-- reason.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct albums.library_id, albums.artist_id, 'artist', 'musicbrainz_album_releases', 'artist_among_credited',
       'queued', now(), now(), now()
from library.local_albums albums
join library.local_album_musicbrainz_releases decisions
  on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
 and decisions.state = 'release'
left join library.local_artist_musicbrainz_matches matches
  on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
where albums.artist_id is not null
  and (matches.local_artist_id is null
       or matches.decision_source = 'automatic'
          and matches.state in ('pending', 'ambiguous', 'not_found', 'manual_review'))
  and (select count(distinct credits.artist_mbid) from library.local_album_musicbrainz_credits credits
       where credits.library_id = albums.library_id and credits.album_key = albums.album_key) > 1
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;
