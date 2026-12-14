-- depends on: 0397_settle_same_name_musicbrainz_album_credit_matches.sql
-- MusicBrainz Delivery 2 (owner, 2026-12-14).
--
-- 1. A local collaboration ("A & B", "A feat. B", "A/B") whose albums, matched to releases by
--    their tracklists, all credit the same MusicBrainz artists, each one a part of the local name
--    and every part credited, is that credit: its match row takes the state 'collaboration' (no
--    single artist MBID) and the credit, with each artist's MBID, is stored here. Nothing waits
--    for review. Undo ('undone') restores the match row as it was (prior_match) and the same
--    collaboration is never made again; the owner's own choice always wins.
-- jsonb-bound: per local artist (its credit, at most 32 artists; its albums' evidence)
create table if not exists library.local_artist_musicbrainz_collaborations (
  library_id bigint not null,
  local_artist_id bigint not null,
  -- [{"artist_mbid", "name", "artist_name", "join_phrase"}], in MusicBrainz's credit order.
  credit jsonb not null check (jsonb_typeof(credit) = 'array' and jsonb_array_length(credit) between 2 and 32),
  album_evidence jsonb not null check (jsonb_typeof(album_evidence) = 'array'),
  status text not null check (status in ('auto', 'undone')),
  prior_match jsonb check (prior_match is null or jsonb_typeof(prior_match) = 'object'),
  matched_at timestamptz not null,
  reviewed_at timestamptz,
  primary key (library_id, local_artist_id),
  foreign key (library_id, local_artist_id)
    references library.local_artists (library_id, id) on delete cascade
);

comment on table library.local_artist_musicbrainz_collaborations is
  'Local collaborations settled as their albums'' MusicBrainz credit, kept for Undo.';

revoke all on table library.local_artist_musicbrainz_collaborations from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.local_artist_musicbrainz_collaborations
      to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.local_artist_musicbrainz_collaborations to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.local_artist_musicbrainz_collaborations
      to album_haven_migrator;
  end if;
end
$privileges$;

alter table library.local_artist_musicbrainz_matches
  drop constraint if exists local_artist_musicbrainz_matches_state_check;
alter table library.local_artist_musicbrainz_matches
  add constraint local_artist_musicbrainz_matches_state_check check (
    state in ('pending', 'matched', 'ambiguous', 'not_found', 'conflict', 'manual_review', 'per_album',
              'collaboration')
  );

-- 2. An album whose matched release credits fewer or other artists than its local collaboration
--    tag, where Discogs's release credit names them all, keeps its release match and its tag and
--    is flagged "MBID: Remote info update needed" with its own reason.
alter table library.musicbrainz_contribution_flags
  drop constraint if exists musicbrainz_contribution_flags_reason_check;
alter table library.musicbrainz_contribution_flags
  add constraint musicbrainz_contribution_flags_reason_check
  check (reason in ('missing_from_musicbrainz', 'owner_marked', 'musicbrainz_credit_differs'));

-- 3. One-time keyed backfill: each artist still without a confident match, whose name joins
--    several artists and which has an album matched to a release, gets one album-release job
--    (insert-only, never over an active job). After its albums the matcher settles it when the
--    credits name it part by part; the queue's progress shows it. No match, album or flag row
--    changes here, and nothing is inferred as the owner's choice.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct artists.library_id, artists.id, 'artist', 'musicbrainz_album_releases',
       'musicbrainz_collaboration', 'queued', now(), now(), now()
from library.local_artists artists
join library.local_albums albums on albums.library_id = artists.library_id and albums.artist_id = artists.id
join library.local_album_musicbrainz_releases decisions
  on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key and decisions.state = 'release'
left join library.local_artist_musicbrainz_matches matches
  on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
where (matches.local_artist_id is null
       or (matches.decision_source = 'automatic'
           and matches.state in ('pending', 'ambiguous', 'not_found', 'manual_review')))
  -- The matcher's own collaboration joins (musicbrainz_evidence._COLLABORATION); the rule decides.
  and artists.name ~* '\s(&|and|und|et|y|и|with|feat\.?|ft\.?|featuring|vs\.?|x|meets|\+|-|–)\s|,\s|/|;|×|\s·\s'
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;
