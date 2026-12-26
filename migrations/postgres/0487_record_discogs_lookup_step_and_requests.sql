-- depends on: 0272_create_album_discogs_lookups.sql
-- MusicBrainz Delivery 2. Two nullable columns; no row is changed. Each album's Discogs lookup records the step of the
-- search that found its release (null when none did) and how many requests the lookup sent. An answer recorded before
-- this keeps both null: unknown, never guessed. Rollback: drop the two columns.
alter table library.local_album_discogs_lookups
  add column if not exists search_step text check (search_step is null or char_length(search_step) between 1 and 32),
  add column if not exists request_count smallint check (request_count is null or request_count >= 0);
