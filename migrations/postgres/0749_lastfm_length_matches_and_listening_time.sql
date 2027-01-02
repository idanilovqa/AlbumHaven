-- A name the matcher left open whose one similar song is exactly as long as Last.fm says the played one is: its plays
-- count on that song, and the row stays (section 'length', on no screen) so the length is not asked for again.
-- The table holds a few thousand rows per account: the new check reads them once. Rollback:
--   delete from integration.lastfm_unmatched_names where section = 'length';
--   alter table integration.lastfm_unmatched_names drop constraint lastfm_unmatched_names_section_check,
--     add constraint lastfm_unmatched_names_section_check check (section in ('need', 'version', 'split', 'none'));
alter table integration.lastfm_unmatched_names drop constraint if exists lastfm_unmatched_names_section_check;
alter table integration.lastfm_unmatched_names add constraint lastfm_unmatched_names_section_check
  check (section in ('need', 'version', 'split', 'none', 'length'));

-- The time the account's placed plays lasted: the lengths of their library songs added up. Kept by the matching run,
-- which adds what each run changed; null until a run has added it up once. Rollback:
--   alter table integration.lastfm_import_state drop column if exists listened_seconds;
alter table integration.lastfm_import_state add column if not exists listened_seconds double precision;
