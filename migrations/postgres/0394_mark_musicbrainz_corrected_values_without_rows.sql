-- depends on: 0393_mark_musicbrainz_labels_for_problematic_index.sql
-- MusicBrainz Delivery 2, S4. Data only: inserts refresh marks, changes no row.
--
-- A refresh batch synced the shown values (local_albums.corrected_title, corrected_album_artist and
-- corrected_release_year; local_tracks.corrected_title and corrected_artist) only for the albums whose comparison
-- changed, though it cleared every album's mark. An album that lost its match or its year proposal in a batch where
-- another album changed kept the value it showed before. Those values are derived from the stored correction rows
-- alone (nothing else writes them), so an album showing a value with no stored row of that field is marked once,
-- and the fixed refresh syncs it again. Marking an album whose value turns out to be backed only repeats an
-- unchanged sync.

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
where (albums.corrected_title is not null and not exists (
         select 1 from library.local_album_musicbrainz_correction_rows correction
         where correction.library_id = albums.library_id and correction.album_key = albums.album_key
           and correction.field = 'album'))
   or (albums.corrected_album_artist is not null and not exists (
         select 1 from library.local_album_musicbrainz_correction_rows correction
         where correction.library_id = albums.library_id and correction.album_key = albums.album_key
           and correction.field = 'album_artist'))
   or (albums.corrected_release_year is not null and not exists (
         select 1 from library.local_album_musicbrainz_correction_rows correction
         where correction.library_id = albums.library_id and correction.album_key = albums.album_key
           and correction.field = 'year'))
   or exists (
         select 1 from library.local_tracks tracks
         where tracks.album_id = albums.id
           and ((tracks.corrected_title is not null and not exists (
                   select 1 from library.local_album_musicbrainz_correction_rows correction
                   where correction.library_id = albums.library_id and correction.album_key = albums.album_key
                     and correction.field = 'title'))
             or (tracks.corrected_artist is not null and not exists (
                   select 1 from library.local_album_musicbrainz_correction_rows correction
                   where correction.library_id = albums.library_id and correction.album_key = albums.album_key
                     and correction.field = 'artist'))));
