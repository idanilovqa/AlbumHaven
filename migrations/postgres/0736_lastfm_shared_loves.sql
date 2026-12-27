-- shared: the love marks several different recordings of its title, so the heart can say that Last.fm counts them as
-- one. Written when songs are matched, read with the tie. Additive only. Rollback:
--   alter table integration.lastfm_love_tracks drop column if exists shared;
alter table integration.lastfm_love_tracks
  add column if not exists shared boolean not null default false;
