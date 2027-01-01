-- depends on: 0530_create_album_discogs_editions.sql
-- MusicBrainz Delivery 4: tells an artist Discogs lacks from one it only names, finds a target's failed Discogs
-- checks by key, and keeps where a release's images are. Additive only; nothing is inferred for stored rows.

-- For a 'not_found' answer: whether Discogs lists an artist of that name whose releases are not these albums.
-- Null on an answer stored before this migration: then it is not known, and is never read as "Discogs lacks it".
alter table library.local_artist_discogs_identities add column if not exists name_on_discogs boolean;

-- jsonb-bound: per release, at most 60. [{"type": "primary" | "secondary", "url", "thumb_url", "width", "height"}],
-- the primary first. Null: not read since this migration; empty: Discogs has none. Addresses only, no picture.
alter table integration.discogs_releases add column if not exists images jsonb
  check (images is null or (jsonb_typeof(images) = 'array' and jsonb_array_length(images) <= 60));

create index if not exists metadata_enrichment_jobs_exhausted_artist_idx
  on ops.metadata_enrichment_jobs (library_id, local_artist_id, job_kind)
  where state = 'exhausted' and local_artist_id is not null;
create index if not exists metadata_enrichment_jobs_exhausted_album_idx
  on ops.metadata_enrichment_jobs (library_id, local_album_id, job_kind)
  where state = 'exhausted' and local_album_id is not null;
