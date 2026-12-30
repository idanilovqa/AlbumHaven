-- depends on: 0256_add_album_latin_titles.sql
-- Additive only: two partial indexes.
--
-- A corrected title in its original script shows its Latin form beside it, as a title in the tags does. The few albums
-- and tracks with such a title are found by these indexes, so the background steps that fetch and store the forms never
-- read every album or track. The pattern is
-- music_app.services.track_transliteration._BEYOND_LATIN, written identically.
create index if not exists local_albums_beyond_latin_corrected_title_idx
  on library.local_albums (library_id)
  where corrected_title ~ '[^\x01-\u024f\u0400-\u052f\u1e00-\u1eff\u2000-\u206f]';
create index if not exists local_tracks_beyond_latin_corrected_title_idx
  on library.local_tracks (library_id, album_id)
  where corrected_title ~ '[^\x01-\u024f\u0400-\u052f\u1e00-\u1eff\u2000-\u206f]';
