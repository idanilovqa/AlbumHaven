-- Last.fm pages that are one artist under several names point to the page heard most (lastfm_names.one_artist).
-- Every page keeps its own data, so a page is taken out again by clearing the pointer and the links that came by it.
-- Additive only. Rollback:
--   delete from integration.lastfm_artist_page_links where joined;
--   alter table integration.lastfm_artist_page_links drop column if exists joined, drop column if exists counted;
--   alter table integration.lastfm_artist_pages drop column if exists same_as_id;
--   alter table integration.lastfm_page_items drop column if exists mbid;
alter table integration.lastfm_artist_pages
  add column if not exists same_as_id bigint references integration.lastfm_artist_pages(id) on delete set null;

-- joined: the artist has the page only because the page is joined to one of its own. counted: false for a page that is
-- another one of the artist's in other capitals, which Last.fm answers with the same numbers.
alter table integration.lastfm_artist_page_links
  add column if not exists joined boolean not null default false,
  add column if not exists counted boolean not null default true;

-- The MusicBrainz id Last.fm gives an album or song, for matching those the library lacks.
alter table integration.lastfm_page_items add column if not exists mbid uuid;

create index if not exists lastfm_artist_pages_same_as_idx
  on integration.lastfm_artist_pages (same_as_id) where same_as_id is not null;
