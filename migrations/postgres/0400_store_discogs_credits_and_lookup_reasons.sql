-- depends on: 0272_create_album_discogs_lookups.sql
-- MusicBrainz Delivery 2: Discogs cross-checks an album whose MusicBrainz release credits another
-- artist ('credit_disagrees') or was decided for an artist MusicBrainz is unsure of
-- ('artist_unsure'), besides an album MusicBrainz lacks ('no_title_match'). Columns only: no row
-- changes. Before this migration the lookup asked only about albums MusicBrainz lacks, so that is
-- the reason of every row already stored. Rollback leaves both columns unused.

-- [{"id", "name", "anv", "join"}] in credit order, as Discogs credits the release.
-- jsonb-bound: per release
alter table integration.discogs_releases
  add column if not exists artists jsonb not null default '[]'::jsonb check (jsonb_typeof(artists) = 'array');

alter table library.local_album_discogs_lookups
  add column if not exists reason text not null default 'no_title_match'
    check (reason in ('no_title_match', 'credit_disagrees', 'artist_unsure'));
