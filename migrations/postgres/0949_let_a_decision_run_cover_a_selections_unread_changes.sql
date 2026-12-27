-- depends on: 0930_add_musicbrainz_correction_decision_runs.sql
-- MusicBrainz Delivery 2: a selection in the Edits Queue may reach past what the page has read. Needs 0930, whose
-- background run decides those changes.
--
-- The run keeps, of each kind selected to its end, where the page's last read ended and when the queue was read:
-- [{"section", "kind", "after_title", "after_key", "after_track", "before", "changes", "seen_at"}]. Null is a run over
-- whole sections, as every run before. One entry a kind, so it never grows with the library. No row is read or changed.

-- jsonb-bound: per run, one entry for each kind of change selected (at most 100)
alter table library.musicbrainz_correction_decision_runs add column if not exists rests jsonb;

comment on column library.musicbrainz_correction_decision_runs.rests is
  'The kinds a selection covers past the page''s last read, each with its place; null for whole sections.';
