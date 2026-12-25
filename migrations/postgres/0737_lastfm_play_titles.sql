-- Imported play names by title: a song can be credited to someone else on Last.fm, so when the library gains a song its
-- plays are looked up by title. Additive only. Rollback:
--   drop index if exists integration.lastfm_play_names_title_idx;
create index if not exists lastfm_play_names_title_idx
  on integration.lastfm_play_names (account_id, md5(lower(btrim(title))));
