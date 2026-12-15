-- depends on: 0190_create_musicbrainz_release_identity.sql
-- MusicBrainz Delivery 2: each release decision keeps its release group's data, written when the
-- album is decided. A one-time keyed requeue fills it lazily: one album-release job per artist
-- with an automatic release decision (insert-only, never over an active job). No decision, match
-- or album row changes here. Rollback leaves the columns unused.

-- jsonb-bound: per album, at most the 100 releases of its group that one browse returns.
-- group_titles: [{"release_mbid", "title"}]; group_credits: [{"release_mbid", "artist_credit":
-- [{"name", "artist_mbid", "join_phrase"}]}], in the same order; group_track_titles: for each
-- track of the decided release, keyed "medium:position", that song's title on every release in
-- the same order (null where a release lacks it). All null until the album is decided again.
alter table library.local_album_musicbrainz_releases
  add column if not exists group_titles jsonb check (group_titles is null or jsonb_typeof(group_titles) = 'array'),
  add column if not exists group_credits jsonb
    check (group_credits is null or jsonb_typeof(group_credits) = 'array'),
  add column if not exists group_track_titles jsonb
    check (group_track_titles is null or jsonb_typeof(group_track_titles) = 'object');

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select albums.library_id, albums.artist_id, 'artist', 'musicbrainz_album_releases', 'release_group_data',
       'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.decision_source = 'automatic' and decision.state = 'release' and decision.group_titles is null
  and albums.artist_id is not null
group by albums.library_id, albums.artist_id
order by albums.library_id, albums.artist_id
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;
