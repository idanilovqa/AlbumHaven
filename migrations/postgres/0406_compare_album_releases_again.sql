-- depends on: 0190_create_musicbrainz_release_identity.sql
-- MusicBrainz Delivery 2: each decision keeps its release group's data, and a one-time keyed
-- requeue compares albums again under the new release choice. Only automatic decisions are
-- requeued (one album-release job per artist, insert-only, never over an active job); no
-- decision, match or album row changes here. Rollback leaves the columns unused.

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

-- Each artist's reason is its first that applies: an album decided on one disc of a multi-disc
-- release (its own release may fit), a release whose order, title or credit differs from the
-- album's (another release of its group may fit as well and agree), an unresolved album whose
-- track titles carry part markers ("Pt.1" now agrees with "pt. I"), then any release decision
-- without its group's data.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select candidates.library_id, candidates.artist_id, 'artist', 'musicbrainz_album_releases',
       (array['standalone_disc_release', 'release_choice', 'track_title_forms', 'release_group_data'])
         [min(candidates.priority)],
       'queued', now(), now(), now()
from (
  select albums.library_id, albums.artist_id,
         case
           when decision.disc_position is not null then 1
           when decision.state = 'release' and (
             decision.match_quality = 'reordered'
             or lower(regexp_replace(release.title, '[^[:alnum:]]+', '', 'g'))
                <> lower(regexp_replace(albums.title, '[^[:alnum:]]+', '', 'g'))
             or lower(regexp_replace(credit.text, '[^[:alnum:]]+', '', 'g'))
                not in (lower(regexp_replace(coalesce(artists.name, ''), '[^[:alnum:]]+', '', 'g')),
                        lower(regexp_replace(coalesce(remote.canonical_name, ''), '[^[:alnum:]]+', '', 'g'))))
             then 2
           when decision.state = 'unresolved' and exists (
             select 1 from library.local_tracks tracks
             where tracks.library_id = albums.library_id and tracks.album_id = albums.id
               and tracks.title ~* '\m(pt|part)\.?\s*([0-9]{1,2}|[ivx]{1,5})\M') then 3
           when decision.state = 'release' and decision.group_titles is null then 4
         end as priority
  from library.local_album_musicbrainz_releases decision
  join library.local_albums albums
    on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
  left join integration.musicbrainz_releases release on release.mbid = decision.release_mbid
  left join integration.musicbrainz_artists remote on remote.mbid = decision.artist_mbid
  left join lateral (
    select string_agg(coalesce(part.value->>'name', '') || coalesce(part.value->>'join_phrase', ''), ''
                      order by part.ordinality) as text
    from jsonb_array_elements(case when jsonb_typeof(release.artist_credit) = 'array'
                                   then release.artist_credit else '[]'::jsonb end)
         with ordinality as part(value, ordinality)
  ) credit on true
  where decision.decision_source = 'automatic'
) candidates
where candidates.priority is not null
group by candidates.library_id, candidates.artist_id
order by candidates.library_id, candidates.artist_id
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;
