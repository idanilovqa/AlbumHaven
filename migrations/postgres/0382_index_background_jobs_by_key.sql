-- depends on: 0367_create_background_jobs.sql
-- Background work out of the server process, slice 2 (owner approved the design "as recommended", 2026-12-09):
-- in worker mode a Last.fm Submit is a job keyed by '<account>:<library>' (a reconnection by
-- '<account>:reconnect'), and the Integrations page shows the account's Submit state from its latest such job,
-- finished ones included (a failed Submit names its error until the next one). This index serves that read: the
-- jobs of one kind whose key starts with one account's prefix, newest first. The job table is small (finished rows
-- are pruned in bounded batches), so a plain build inside the migration is brief.
--
-- Additive only; no rows change. Rollback:
--   drop index if exists ops.background_jobs_kind_key_idx;

create index if not exists background_jobs_kind_key_idx
  on ops.background_jobs (kind, dedupe_key text_pattern_ops, id)
  where dedupe_key is not null;
