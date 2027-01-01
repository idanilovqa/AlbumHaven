-- depends on: 0507_approve_ai_runs.sql
-- MusicBrainz Delivery 3: a tag or an album without a genre is taken before it is asked about, so that two server
-- processes never pay for the same one. Albums are leased in the research queue already (0500); these two kinds of
-- question have no queue row. Additive only: every row starts untaken.
alter table ops.ai_run_items add column if not exists taken_until timestamptz;
