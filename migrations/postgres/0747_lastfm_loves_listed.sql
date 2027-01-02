-- How many loved songs Last.fm listed at the last complete read; null until one ended. Additive only. Rollback:
--   alter table integration.lastfm_import_state drop column if exists loves_listed;
alter table integration.lastfm_import_state add column if not exists loves_listed integer;
