-- depends on: 0392_store_musicbrainz_corrections_to_write.sql
-- MusicBrainz Delivery 2: the library's Data Corrections setting decides what Write to files writes.
--
-- Each album stores one more 'write' group, 'chosen', holding its approved rows: with Display only, Write to files
-- and the hourly run write those alone; with "Write in tags" they write the 'rows' group (approved, and applied
-- automatically). Albums holding an approved decision are marked once, so the background refresh stores the new
-- group for them. Only a recorded approval marks an album; no other data stands for one. An album already marked
-- is not marked again.

insert into library.musicbrainz_correction_refresh_marks (album_id)
select distinct albums.id
from library.local_album_musicbrainz_correction_decisions decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.decision = 'approved'
  and not exists (select 1 from library.musicbrainz_correction_refresh_marks marks where marks.album_id = albums.id);
