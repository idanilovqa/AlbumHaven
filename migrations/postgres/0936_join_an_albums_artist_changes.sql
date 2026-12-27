-- depends on: 0774_add_edits_queue_search_text.sql
-- MusicBrainz Delivery 2: an album's album artist and all its tracks' artists changing alike are one change.
--
-- The comparison tells it as it stores an album's rows: each of those rows names the album artist's kind, under which
-- the Edits Queue lists and counts them. The rows stored before take theirs from the one-time fill of 0774. A column
-- only: no row is read or changed here.

alter table library.local_album_musicbrainz_correction_rows
  add column if not exists joined_kind text;
