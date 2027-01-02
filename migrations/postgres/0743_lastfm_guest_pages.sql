-- Last.fm keeps "Band feat. Guest" as an artist of its own. Its songs are the band's, so the band has that page too.
-- main_key: the key of the artist before the guest (song_names.main_artist_key); null for a name without a guest.
-- Additive only. Rollback:
--   delete from integration.lastfm_artist_page_links link using integration.lastfm_artist_pages page
--     where link.joined and page.id = link.page_id and page.main_key is not null;
--   alter table integration.lastfm_artist_pages drop column if exists main_key;
alter table integration.lastfm_artist_pages
  add column if not exists main_key text
    generated always as (substring(name_key from '^(.+?) (?:feat|ft|featuring) .')) stored;

create index if not exists lastfm_artist_pages_main_key_idx
  on integration.lastfm_artist_pages (main_key) where main_key is not null;
