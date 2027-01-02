-- depends on: 0930_add_musicbrainz_correction_decision_runs.sql
-- depends on: 0939_correct_loose_track_tags.sql
-- MusicBrainz Delivery 2: two things the Edits Queue has to remember. Needs 0930 and 0939. No row is read or changed.
--
-- 1. A selection may reach past what the page has read; 0930's background run decides those changes. The run keeps, of
--    each kind selected to its end, where the page's last read ended and when the queue was read: [{"section", "kind",
--    "after_title", "after_key", "after_track", "before", "changes", "seen_at"}]. Null is a run over whole sections, as
--    every run before.
-- 2. A loose track has one row a tag (0939), so another value found after an Undo takes the undone row's place. The row
--    then remembers that Undo: while the tag holds the same value, whatever is found waits for approval.

-- jsonb-bound: per run, one entry for each kind of change selected (at most 100)
alter table library.musicbrainz_correction_decision_runs add column if not exists rests jsonb;

comment on column library.musicbrainz_correction_decision_runs.rests is
  'The kinds a selection covers past the page''s last read, each with its place; null for whole sections.';

alter table library.local_track_musicbrainz_corrections
  add column if not exists after_undo boolean not null default false;
