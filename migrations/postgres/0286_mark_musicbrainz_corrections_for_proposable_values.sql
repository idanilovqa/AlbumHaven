-- depends on: 0282_add_musicbrainz_original_year_corrections.sql
-- MusicBrainz Delivery 2, S4. Data only: inserts refresh marks, changes no row.
--
-- Comparison rules version 4 never proposes an original year later than the tag's, a MusicBrainz
-- special purpose value ("[untitled]", "[silence]"), or a Latin value for one written in another
-- script. Albums holding such a stored correction are marked once, so the background refresh
-- compares them under the new rules: what the rules no longer propose is withdrawn and the tag shows
-- again, while a change the library owner approved or kept stays. One pass over the stored correction rows,
-- not over the library; a rules version alone compares nothing.

insert into library.musicbrainz_correction_refresh_marks (album_id)
select distinct albums.id
from library.local_album_musicbrainz_correction_rows correction
join library.local_albums albums
  on albums.library_id = correction.library_id and albums.album_key = correction.album_key
where (correction.field = 'year' and correction.current_value ~ '^[0-9]{4}$'
       and correction.proposed_value > correction.current_value)
   or correction.proposed_value ~ '^\[[^]]+\]$'
   -- Greek, Cyrillic, Armenian, Hebrew, Arabic, Thai, Georgian, Hangul, kana and CJK letters.
   or (correction.current_value ~ '[Ͱ-֏֐-ۿ฀-๿Ⴀ-ჿ぀-ヿ㐀-鿿가-힯]'
       and correction.proposed_value !~ '[Ͱ-֏֐-ۿ฀-๿Ⴀ-ჿ぀-ヿ㐀-鿿가-힯]');
