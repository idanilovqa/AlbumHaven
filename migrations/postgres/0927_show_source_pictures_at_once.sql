-- 0927_show_source_pictures_at_once.sql
-- depends on: 0919_remember_met_albums_and_artists.sql
--
-- A reviewed album shows the picture its review shows until its own cover is found (owner, 2027-01-01): finding the
-- cover waits for one lookup after another, the review's picture is already known.
-- integration.release_catalog.cover_provisional: the cover is such a picture; the lookup still searches for the cover.
-- integration.release_catalog.source_picture_at: when the reviews' pictures were tried, once.
--
-- Rollback: drop the two indexes and the two columns.

alter table integration.release_catalog
  add column if not exists cover_provisional boolean not null default false,
  add column if not exists source_picture_at timestamptz;

create index if not exists release_catalog_source_picture_idx
  on integration.release_catalog (hidden_reason, id) where cover_url = '' and source_picture_at is null;

-- Albums without any picture are looked up first.
create index if not exists release_catalog_lookup_coverless_idx
  on integration.release_catalog ((cover_url <> ''), hidden_reason, lookup_due_at, id) where lookup_due_at is not null;
