-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- A track's artist tag is evidence of which recording it is, so a changed one marks its album as a changed title
-- does (0560). Only the artist: a rescan that writes the same tags, or another tag, marks nothing.
-- Additive; rollback: drop the trigger.
drop trigger if exists track_identity_track_artist on library.local_tracks;
create trigger track_identity_track_artist
  after update of metadata on library.local_tracks
  for each row when ((old.metadata ->> 'artist') is distinct from (new.metadata ->> 'artist'))
  execute function library.mark_track_identity_album();
