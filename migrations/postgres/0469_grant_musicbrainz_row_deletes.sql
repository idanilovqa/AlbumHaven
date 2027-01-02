-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- The app's default privileges on a new table are select, insert and update. These tables' rows are also removed
-- by the app: an artist rename no album confirms any more, an undone artist match, an undone CUE sheet.
-- No stored row is changed here.

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant delete on library.local_artist_musicbrainz_renames to album_haven_app;
    grant delete on library.local_album_musicbrainz_artist_renames to album_haven_app;
    grant delete on library.local_artist_musicbrainz_matches to album_haven_app;
    grant delete on library.musicbrainz_written_cue_sheets to album_haven_app;
  end if;
end $$;
