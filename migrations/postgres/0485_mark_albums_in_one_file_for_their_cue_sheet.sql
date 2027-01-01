-- depends on: 0260_bound_musicbrainz_correction_reads.sql
-- MusicBrainz Delivery 2. No stored row is changed here; albums are only marked for the corrections refresh.
--
-- An album held in one file now gets its CUE sheet row applied by itself (mode 'auto') beside its split row, so it
-- shows as its songs before any split is approved. The albums stored with a one-file row get their rows compared
-- again once each: the keyed refresh stores the sheet row, and hands each album to the writer, which writes its
-- sheet album by album. Nothing is written here and no pass over the library runs at startup.
--
-- Safe to run again: an album already marked and not yet refreshed is not marked twice.
--
-- Rollback: nothing to undo; the albums marked here are compared once more, which changes nothing for an album
-- whose rows hold.

insert into library.musicbrainz_correction_refresh_marks (album_id)
select distinct albums.id
from library.local_album_musicbrainz_correction_rows correction
join library.local_albums albums
  on albums.library_id = correction.library_id and albums.album_key = correction.album_key
where (correction.kind = 'one_file_split' or (correction.kind = 'one_file_cue' and correction.mode = 'review'))
  and not exists (select 1 from library.musicbrainz_correction_refresh_marks marked where marked.album_id = albums.id);
