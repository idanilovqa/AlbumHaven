-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- A recording that MusicBrainz relates to another (an edit, a music video, a remaster) is shown with its year, and a
-- video is named as one. Both come with the relation in the same answer and are kept with it, read by the
-- recording that is shown (the table's key); the related recording itself is not looked up.
-- Null: the relation was stored before these were kept, or MusicBrainz gives none. Such a row is filled when its
-- recording is read again as stale; nothing is filled for the whole library.
-- Additive; rollback: drop the two columns.
alter table integration.musicbrainz_recording_relations
  add column if not exists first_release_date text,
  add column if not exists video boolean;
