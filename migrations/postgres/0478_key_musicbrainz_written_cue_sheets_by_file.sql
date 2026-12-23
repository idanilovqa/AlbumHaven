-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- MusicBrainz Delivery 2. No stored row is changed and nothing is backfilled; one column is added and the key moved.
-- An album held as several long files, each a run of its release's tracks, gets a CUE sheet per file: each written
-- sheet is keyed by its own path, and keeps its part, the file's place in the decision's runs (1, 2, ...), which is
-- also its Edits Queue row's track number. An album held as one file keeps part 0, as every sheet written before
-- this migration has, so each stored row keeps its album's one sheet.
--   part  0 for the album's only file, else the file's place in its runs; one sheet per part.
-- The table holds one row per album written to so far; its keys are rebuilt in the same short transaction. Rollback
-- leaves the column and the keys: part 0 rows read as before.
alter table library.musicbrainz_written_cue_sheets
  add column if not exists part smallint not null default 0 check (part between 0 and 500);

alter table library.musicbrainz_written_cue_sheets
  drop constraint if exists musicbrainz_written_cue_sheets_pkey,
  add constraint musicbrainz_written_cue_sheets_pkey primary key (library_id, album_key, cue_path),
  add constraint musicbrainz_written_cue_sheets_part_key unique (library_id, album_key, part);
