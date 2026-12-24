-- depends on: 0369_count_musicbrainz_artist_present_albums.sql
-- 0486_analyze_tables_during_bulk_scan_saves.sql
-- A full scan save writes the whole library in one transaction on one connection. Its row-by-row upserts and the
-- triggers they fire keep the plans made while the tables were empty or tiny, so each row read whole tables again: a
-- first scan's reads grew with the square of its albums (8.2 million rows at 2,000 albums, 74 million where the
-- tables were last analyzed at one album), and a rescan before the server's first analyze with their cube (a billion
-- rows, 97 s, at 1,000 albums). ANALYZE inside that transaction makes the session plan again, by key.
--
-- Only a table's owner may analyze it, and the app role does not own these. This function lets the app do exactly
-- that and nothing more: no argument, a fixed search_path with the temporary schema named last,
-- these seven tables, EXECUTE for the app role only. The app calls it from a bulk save alone (music_app/services/bulk_save_statistics.py).
-- The scan worker runs inside the app and connects as the app role. A worker moved to a role of its own would need
-- EXECUTE as well; this migration does not grant it.
--
-- Locks: ANALYZE holds SHARE UPDATE EXCLUSIVE on each table until the save commits. Reads and row writes go on. Only
-- another ANALYZE or VACUUM, a concurrent index build and schema changes on these tables conflict with it, and
-- skip_locked leaves out a table whose lock another session holds instead of waiting for it.
--
-- Function only; no rows change. Rollback: drop function library.analyze_bulk_scan_save_tables();
-- without it the app saves as before and logs one line per bulk save.
create or replace function library.analyze_bulk_scan_save_tables() returns void
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  analyze (skip_locked) library.local_artists, library.local_albums, library.local_album_featured_artists,
    library.local_tracks, library.local_track_files, library.local_relation_dirty_albums,
    library.musicbrainz_artist_attention;
end $$;
revoke all on function library.analyze_bulk_scan_save_tables() from public;

do $grant$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.analyze_bulk_scan_save_tables() to album_haven_app;
  end if;
end $grant$;
