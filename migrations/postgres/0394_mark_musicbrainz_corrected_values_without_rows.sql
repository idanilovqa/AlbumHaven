-- depends on: 0393_mark_musicbrainz_labels_for_problematic_index.sql
-- MusicBrainz Delivery 2, S4. Data only: inserts refresh marks, changes no row (two sets, below).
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

-- Comparison rules version 7 never proposes a value in another script that holds a Latin tag's own text
-- ("アンダー・ファイア = Under Fire" for "Under Fire"). Albums holding a stored row with a Latin current value and a
-- proposed value in another script are marked once; the test is looser than the rule, so an original-script
-- restoration it keeps is only compared again unchanged.
insert into library.musicbrainz_correction_refresh_marks (album_id)
select distinct albums.id
from library.local_album_musicbrainz_correction_rows correction
join library.local_albums albums
  on albums.library_id = correction.library_id and albums.album_key = correction.album_key
-- Greek, Cyrillic, Armenian, Hebrew, Arabic, Thai, Georgian, Hangul, kana and CJK letters, as 0286.
where correction.proposed_value ~ '[Ͱ-֏֐-ۿ฀-๿Ⴀ-ჿ぀-ヿ㐀-鿿가-힯]'
  and correction.current_value !~ '[Ͱ-֏֐-ۿ฀-๿Ⴀ-ჿ぀-ヿ㐀-鿿가-힯]';
