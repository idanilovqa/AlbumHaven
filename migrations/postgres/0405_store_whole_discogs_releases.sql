-- depends on: 0403_queue_albums_without_an_artist.sql
-- MusicBrainz Delivery 2: a Discogs release a lookup found is kept whole, for tag proposals and
-- Album Details, from the one release request the lookup already makes: its writer, composer and
-- other credits, genres and styles, labels with catalog numbers, country, formats and release
-- date. A lookup's answer, and an artist fallback album, say how the local tracks pair with the
-- release. Additive columns; the only row change is an insert-only mark per artist so the
-- existing lookup or fallback job fetches each release found before this migration again, by its
-- id, as it next runs. Rollback leaves the columns unused and the marks as ordinary jobs.

-- jsonb-bound: per release. [{"id", "name", "anv", "role", "tracks"}]: "tracks" is the Discogs range
-- the credit applies to ("A1, A3"), null for the whole release. A track's own credits are
-- "extraartists" inside its tracks entry, [{"id", "name", "anv", "role"}].
alter table integration.discogs_releases
  add column if not exists extraartists jsonb not null default '[]'::jsonb
    check (jsonb_typeof(extraartists) = 'array'),
  add column if not exists genres text[] not null default '{}'::text[],
  add column if not exists styles text[] not null default '{}'::text[],
  -- jsonb-bound: per release. [{"id", "name", "catno"}]
  add column if not exists labels jsonb not null default '[]'::jsonb check (jsonb_typeof(labels) = 'array'),
  add column if not exists country text check (country is null or char_length(country) between 1 and 128),
  -- jsonb-bound: per release. [{"name", "qty", "descriptions", "text"}]
  add column if not exists formats jsonb not null default '[]'::jsonb check (jsonb_typeof(formats) = 'array'),
  -- To the precision Discogs knows: 'YYYY', 'YYYY-MM' or 'YYYY-MM-DD'.
  add column if not exists released text check (released is null or released ~ '^\d{4}(-\d{2}(-\d{2})?)?$'),
  -- 1: written with everything above; 0: written before this migration.
  add column if not exists details_version smallint not null default 0 check (details_version >= 0);

-- disc_position: null when the whole release matched, else the one disc that did.
-- jsonb-bound: per album. track_pairing: [{"disc_number", "track_number", "release_disc",
-- "release_position", "position"}], every paired local track (none when the pairing is
-- ambiguous); release_disc and release_position count within the release row's tracks, and
-- "position" is Discogs' own ("A1", "2-03").
alter table library.local_album_discogs_lookups
  add column if not exists disc_position integer check (disc_position is null or disc_position > 0),
  add column if not exists signals text[] not null default '{}'::text[],
  add column if not exists match_quality text
    check (match_quality is null or match_quality in ('order_exact', 'reordered', 'ambiguous')),
  add column if not exists track_pairing jsonb not null default '[]'::jsonb
    check (jsonb_typeof(track_pairing) = 'array');

alter table library.local_album_discogs_lookups
  drop constraint if exists local_album_discogs_lookups_pairing_check,
  add constraint local_album_discogs_lookups_pairing_check check (
    state = 'found' or (disc_position is null and signals = '{}'::text[] and match_quality is null
                        and track_pairing = '[]'::jsonb));

-- The artist fallback's albums (0191), the same way; their signals column already exists.
-- jsonb-bound: per album. track_pairing as above.
alter table library.local_album_discogs_releases
  add column if not exists disc_position integer check (disc_position is null or disc_position > 0),
  add column if not exists match_quality text
    check (match_quality is null or match_quality in ('order_exact', 'reordered', 'ambiguous')),
  add column if not exists track_pairing jsonb not null default '[]'::jsonb
    check (jsonb_typeof(track_pairing) = 'array');

-- One-time and insert-only: each artist with a release found before this migration gets one
-- job of the kind that found it, unless one is already active; the job fetches those releases
-- again by their ids.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select albums.library_id, albums.artist_id, 'artist', 'album_discogs_lookup', 'discogs_release_details', 'queued',
       now(), now(), now()
from library.local_album_discogs_lookups lookups
join integration.discogs_releases releases on releases.id = lookups.discogs_release_id
join library.local_albums albums on albums.library_id = lookups.library_id and albums.album_key = lookups.album_key
where lookups.state = 'found' and releases.details_version = 0 and albums.artist_id is not null
group by albums.library_id, albums.artist_id
order by albums.library_id, albums.artist_id
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select albums.library_id, albums.artist_id, 'artist', 'discogs_fallback', 'discogs_release_details', 'queued',
       now(), now(), now()
from library.local_album_discogs_releases stored
join integration.discogs_releases releases on releases.id = stored.discogs_release_id
join library.local_albums albums on albums.library_id = stored.library_id and albums.album_key = stored.album_key
where releases.details_version = 0 and albums.artist_id is not null
group by albums.library_id, albums.artist_id
order by albums.library_id, albums.artist_id
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;
