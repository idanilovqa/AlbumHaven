-- depends on: 0930_add_musicbrainz_correction_decision_runs.sql
-- MusicBrainz Delivery 2: an Approve all started where moving files is not allowed passes the changes that move files.
--
-- A run decides its changes batch by batch in the background, after the request that started it. Whether that
-- request may move files is kept with the run, so every batch passes folder changes and bonus discs by.
-- A new column with a constant default: no row is read or rewritten, and the table holds one row a run.

alter table library.musicbrainz_correction_decision_runs
  add column if not exists passes_file_moves boolean not null default false;

comment on column library.musicbrainz_correction_decision_runs.passes_file_moves is
  'Whether the run passes by the changes that move files: started where moving files is not allowed.';
