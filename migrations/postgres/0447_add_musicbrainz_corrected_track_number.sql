-- depends on: 0443_add_musicbrainz_artist_renames.sql
-- MusicBrainz Delivery 2. Additive; no stored row is changed here.
--
-- The track number a track is shown at while its renumbering waits to be written, beside corrected_title and
-- corrected_artist (0198): the shown (applied or waiting) track_number change of that track, null where nothing
-- renumbers it. The corrections store writes it album by album, with the other corrected values, so a listen sent
-- to Last.fm carries it by the track's key. Rollback leaves the column unused.
alter table library.local_tracks
  add column if not exists corrected_track_number integer
    check (corrected_track_number is null or corrected_track_number between 1 and 9999);
