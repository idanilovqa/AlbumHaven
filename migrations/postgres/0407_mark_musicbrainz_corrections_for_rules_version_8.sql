-- depends on: 0404_compare_discogs_only_albums.sql
-- MusicBrainz Delivery 2, comparison rules version 8 (owner, 2026-12-14). Data only: insert-only refresh
-- marks; no row is changed or deleted here. The background refresh compares the marked albums again;
-- approved decisions and Tag exceptions are kept by the comparison itself (an approved or kept change is
-- never withheld).
--
-- The albums whose stored rows the new rules may classify, withdraw or re-make are marked once: artist rows
-- ("joined" only where one credit holds every artist of the other; a track artist under another credited
-- form of its own keeps its tag), album titles (numerals, a.k.a.), and track titles changed only in
-- punctuation (wrappers) or by a version word (now only where the track's length agrees), naming a
-- featured artist, or holding a numeral.

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
where exists (
  select 1 from library.local_album_musicbrainz_correction_rows correction
  where correction.library_id = albums.library_id and correction.album_key = albums.album_key
    and (correction.field in ('album', 'album_artist', 'artist')
         or (correction.field = 'title'
             and (correction.kind in ('punctuation', 'edition_suffix')
                  or correction.current_value ~* '\m(feat|ft|featuring)\M'
                  or correction.current_value ~ '[0-9]'
                  or correction.proposed_value ~ '\m[IVXivx]+\M'))));
