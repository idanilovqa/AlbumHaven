-- Two columns of an account's Last.fm import state. Additive only. Rollback:
--   alter table integration.lastfm_import_state drop column if exists unlove_sends;
--   alter table integration.lastfm_import_state drop column if exists matched_rules;

-- The account's choice: turning Love off in Album Haven also removes the love on Last.fm.
alter table integration.lastfm_import_state add column if not exists unlove_sends boolean not null default true;
-- Which version of the matching rules the stored plays were matched with; an older one is matched again.
alter table integration.lastfm_import_state add column if not exists matched_rules integer not null default 0;
