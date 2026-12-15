-- MusicBrainz Delivery 2 (owner, 2026-12-15). A release whose tracklist is malformed is compared from the album's
-- Discogs release instead; MBID Info says so with the decision signal 'musicbrainz_tracklist_malformed'. A change
-- of a decision's signals now marks its album, as 0260's decision trigger does for its compared columns, so the
-- background refresh compares it again. No row is changed here.

drop trigger if exists musicbrainz_correction_decision_signals_update on library.local_album_musicbrainz_releases;
create trigger musicbrainz_correction_decision_signals_update
  after update of signals on library.local_album_musicbrainz_releases
  for each row when (old.signals is distinct from new.signals)
  execute function library.mark_musicbrainz_correction_album();
