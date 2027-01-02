-- depends on: 0391_mark_musicbrainz_corrections_for_placeholder_tags.sql
-- MusicBrainz Delivery 2, S4: the Edits Queue's Write to files count, and approved rows kept waiting.
--
-- Each album stores one more group, section 'write', holding its rows Write to files writes (applied
-- automatically, or approved); the stored totals give the button's count without reading the library.
-- An approved row now stays in the "Waiting for approval" group until it is written. Compared albums with
-- stored changes are marked once, so the background refresh stores their groups under both rules.

alter table library.local_album_musicbrainz_correction_groups
  drop constraint if exists local_album_musicbrainz_correction_groups_section_check,
  add constraint local_album_musicbrainz_correction_groups_section_check
    check (section in ('applied', 'review', 'needed', 'write'));

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_album_musicbrainz_corrections stored
join library.local_albums albums
  on albums.library_id = stored.library_id and albums.album_key = stored.album_key
where stored.correction_count > 0;
