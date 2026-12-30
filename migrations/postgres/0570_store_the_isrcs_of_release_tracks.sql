-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- A release track's ISRCs are kept with it, so a file whose ISRC may name its recording is judged from the stored
-- release (read by release, the table's key) and MusicBrainz is not asked again each time.
-- Null: the release was stored before its ISRCs were read. Such a release is read once more only when a file in
-- doubt carries an ISRC; nothing is filled for the whole library.
-- Additive; rollback: drop the column.
alter table integration.musicbrainz_release_recordings add column if not exists isrcs text[];
