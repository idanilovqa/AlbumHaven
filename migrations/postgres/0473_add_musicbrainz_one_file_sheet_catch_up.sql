-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- MusicBrainz Delivery 2. A new table; no stored row is changed and nothing is backfilled.
-- An album held as one file gets its CUE sheet written without a click once its file is measured
-- (musicbrainz_corrections_writer_asgi.py). Albums measured while writing to files was off, or while the writer
-- was not running, are found by a catch-up at the writer's start: it walks the library's CUE sheet rows by album
-- key on local_album_musicbrainz_correction_rows_kind_idx (0198), one page at a time, and keeps here how far it got,
-- so a stop in the middle goes on from there:
--   after_album_key  the last album the pass handed to the writer; null when no pass is under way.
--   finished_at      when the last pass reached the end.
-- Rollback leaves the table unused: each start then walks the rows from the first album again.
create table if not exists ops.musicbrainz_one_file_sheet_catch_up (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  after_album_key text check (after_album_key is null or char_length(after_album_key) between 1 and 4096),
  finished_at timestamptz,
  updated_at timestamptz not null
);

revoke all on table ops.musicbrainz_one_file_sheet_catch_up from public;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table ops.musicbrainz_one_file_sheet_catch_up to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table ops.musicbrainz_one_file_sheet_catch_up to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update on table ops.musicbrainz_one_file_sheet_catch_up to album_haven_migrator;
  end if;
end $$;
