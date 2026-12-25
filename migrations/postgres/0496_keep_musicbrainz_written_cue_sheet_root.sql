-- depends on: 0478_key_musicbrainz_written_cue_sheets_by_file.sql
-- MusicBrainz Delivery 2. No stored row is changed and nothing is backfilled; two nullable columns are added.
-- A written CUE sheet keeps the library root it was written under, so its Undo reads no root row:
--   root_id    the root's id as indexing names it, when the sheet was written
--   root_path  that root's path then
-- Both are null for a sheet written before this migration. The Undo uses them only while the running server holds
-- that root, at that path, among its configured roots and the sheet still lies under it; any other sheet's root is
-- found as before, among the configured roots. Neither is a reference: a root removed since is simply not held.
-- The table holds one row per sheet the app wrote and not yet undone. Rollback leaves the columns: no reader
-- requires them.
alter table library.musicbrainz_written_cue_sheets
  add column if not exists root_id text,
  add column if not exists root_path text;
