-- depends on: 0930_add_musicbrainz_correction_decision_runs.sql
-- MusicBrainz Delivery 2: an Undo all of the Edits Queue is told in Log History with how many changes it undid.
--
-- A run's progress (checked_changes) never passes its total and ends at it, so it is no count of what the run
-- decided: a change decided by hand meanwhile is passed, not decided. This column is that count, added to by each
-- batch in the transaction that decides it.
-- A new column with a constant default: no row is read or rewritten, and the table holds one row a run.

alter table library.musicbrainz_correction_decision_runs
  add column if not exists decided_changes bigint not null default 0 check (decided_changes >= 0);

comment on column library.musicbrainz_correction_decision_runs.decided_changes is
  'How many changes the run decided itself, batch by batch.';
