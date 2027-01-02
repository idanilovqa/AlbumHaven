-- The songs without a public Last.fm count, for their own list in Problematic Files. Additive only. Rollback:
--   drop index if exists integration.lastfm_popularity_no_plays_idx;
create index if not exists lastfm_popularity_no_plays_idx
  on integration.lastfm_popularity (local_id) where kind = 'track' and plays = 0;
