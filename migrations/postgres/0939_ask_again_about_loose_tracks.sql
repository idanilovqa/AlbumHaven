-- depends on: 0761_match_loose_tracks_with_musicbrainz.sql
-- MusicBrainz Delivery 2: a loose track's stored match is asked again after 30 days, one whose artist had no match
-- after 7, a batch at a time while the loose track queue is empty (musicbrainz_loose_tracks_postgres.queue_due).
-- These two indexes give each batch, the longest ago first. No row is read or changed here.
-- Rollback: drop the two indexes.
create index if not exists local_track_musicbrainz_matches_asked_idx
  on library.local_track_musicbrainz_matches (library_id, observed_at, track_id)
  where written_at is null and decision is distinct from 'undone';
create index if not exists local_track_musicbrainz_matches_unmatched_idx
  on library.local_track_musicbrainz_matches (library_id, observed_at, track_id)
  where reason = 'artist_not_matched';
