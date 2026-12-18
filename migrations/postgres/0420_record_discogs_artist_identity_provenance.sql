-- depends on: 0191_create_discogs_fallback_identity.sql
-- Where an artist's Discogs identity came from (owner, 2026-12-16): 'discogs_fallback' (the artist fallback
-- found it for an artist MusicBrainz did not find), 'musicbrainz_relationship' (the matched MusicBrainz
-- artist's Discogs URL relationship), 'album_matches' (every Discogs release matched to the artist's
-- albums credits this one Discogs artist; less than certain, so it carries 0417's marker shape).
-- conflicting_discogs_artist_id flags another Discogs artist the other path names; the identity is never
-- replaced by it.
alter table library.local_artist_discogs_identities
  add column if not exists source text,
  add column if not exists certainty_tier text,
  add column if not exists uncertain_evidence text[],
  add column if not exists conflicting_discogs_artist_id bigint;

alter table library.local_artist_discogs_identities
  drop constraint if exists local_artist_discogs_identities_source_check;
alter table library.local_artist_discogs_identities
  add constraint local_artist_discogs_identities_source_check check (
    (source is null or source in ('discogs_fallback', 'musicbrainz_relationship', 'album_matches'))
    and ((certainty_tier is null and uncertain_evidence is null)
         or (certainty_tier = 'cautious' and cardinality(uncertain_evidence) > 0))
    and (conflicting_discogs_artist_id is null
         or (conflicting_discogs_artist_id > 0 and conflicting_discogs_artist_id is distinct from discogs_artist_id)));

-- The artist fallback has been this table's only writer since 0191, so every existing row is its answer.
update library.local_artist_discogs_identities set source = 'discogs_fallback' where source is null;

-- Identities in conflict, read per library.
create index if not exists local_artist_discogs_identities_conflict_idx
  on library.local_artist_discogs_identities (library_id, local_artist_id)
  where conflicting_discogs_artist_id is not null;

-- Once, for the artists that already have evidence: one queued identity job per artist whose matched
-- MusicBrainz artist has a Discogs link, or whose albums have a matched Discogs release. Insert-only and
-- idempotent: an artist with an active identity job keeps it. The job decides from that evidence when it
-- runs; nothing is inferred here. From now on a new match or a found album release queues the artist.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct evidence.library_id, evidence.local_artist_id, 'artist', 'discogs_artist_identity',
       'discogs_identity_backfill', 'queued', now(), now(), now()
from (
  select matches.library_id, matches.local_artist_id
  from library.local_artist_musicbrainz_matches matches
  join integration.musicbrainz_artists remote on remote.mbid = matches.artist_mbid
  where matches.state = 'matched' and remote.discogs_artist_id is not null
  union
  select albums.library_id, albums.artist_id
  from library.local_albums albums
  join (select library_id, album_key from library.local_album_discogs_lookups where state = 'found'
        union select library_id, album_key from library.local_album_discogs_releases) found
    on found.library_id = albums.library_id and found.album_key = albums.album_key
  where albums.artist_id is not null
) evidence
on conflict do nothing;
