-- depends on: 0478_key_musicbrainz_written_cue_sheets_by_file.sql
-- MusicBrainz Delivery 2. No stored row is changed and nothing is backfilled; one nullable column and its index.
-- A written CUE sheet keeps the library root it was written under, so its Undo reads that one root by its key
-- instead of every root of the library:
--   library_root_id  the root the sheet's album file was indexed under when the sheet was written; null for a sheet
--                    written before this migration and for one whose root was deleted since. A null root is found
--                    as before, among the configured roots.
-- The table holds one row per sheet the app wrote and not yet undone; the roots table a handful of rows. Rollback
-- leaves the column: no reader requires it.
alter table library.musicbrainz_written_cue_sheets
  add column if not exists library_root_id bigint references library.library_roots(id) on delete set null;

-- A root's delete finds the sheets under it by this index.
create index if not exists musicbrainz_written_cue_sheets_library_root_idx
  on library.musicbrainz_written_cue_sheets (library_root_id);
