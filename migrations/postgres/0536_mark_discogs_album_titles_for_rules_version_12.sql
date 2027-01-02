-- depends on: 0404_compare_discogs_only_albums.sql
-- MusicBrainz Delivery 4, comparison rules version 12. Data only: insert-only refresh marks; no row is changed or
-- deleted here. The background refresh compares the marked albums again; approved decisions and Tag exceptions are
-- kept by the comparison itself.
--
-- An album title Discogs proposes now applies by itself where it keeps the old title whole and adds to it, or where
-- the release is the album beyond doubt. The albums holding such a row waiting for approval are marked once.

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
join library.local_album_musicbrainz_corrections compared
  on compared.library_id = albums.library_id and compared.album_key = albums.album_key
 and compared.source = 'discogs'
where exists (
  select 1 from library.local_album_musicbrainz_correction_rows correction
  where correction.library_id = albums.library_id and correction.album_key = albums.album_key
    and correction.field = 'album' and correction.mode = 'review');
