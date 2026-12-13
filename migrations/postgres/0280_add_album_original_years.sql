-- depends on: 0190_create_musicbrainz_release_identity.sql
-- MusicBrainz Delivery 2: an album's original release year and its remaster or remix year.
-- The matcher writes them with the album's release decision. Additive only, and no backfill:
-- rows fill as albums are next matched.
alter table library.local_album_musicbrainz_releases
  -- The release group's first-release year.
  add column if not exists original_year smallint check (original_year is null or original_year between 1000 and 9999),
  -- A specific remaster or remix year, shown second; never written to tags.
  add column if not exists edition_year smallint check (edition_year is null or edition_year between 1000 and 9999),
  add column if not exists edition_kind text check (edition_kind is null or edition_kind in ('remaster', 'remix'));

alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_edition_year_kind_check;
alter table library.local_album_musicbrainz_releases
  add constraint local_album_musicbrainz_releases_edition_year_kind_check
  check ((edition_year is null) = (edition_kind is null));
