-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- MusicBrainz Delivery 2. No stored row is changed and nothing is backfilled; one nullable column is added.
-- A CUE sheet the app replaces is kept, as it was, beside the new one under a name no scanner or player reads as
-- a sheet ("<name>.cue.inactive", or the next free "<name>.cue.<n>.inactive"); Undo makes exactly that copy the
-- active sheet again (musicbrainz_one_file_steps.py, write_cue and undo_cue_write):
--   inactive_path  the copy's path; null when the write replaced no sheet.
-- A nullable column with no default rewrites no row and holds its lock only for the catalog change. Rollback leaves
-- the column unused: an Undo then writes the old sheet back from previous_content, byte for byte, and leaves the
-- copy where it is.
alter table library.musicbrainz_written_cue_sheets
  add column if not exists inactive_path text
    check (inactive_path is null or char_length(inactive_path) between 1 and 4096);
