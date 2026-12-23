-- depends on: 0367_create_background_jobs.sql
-- Background work out of the server process, slice 4 part 2 (owner approved Q57 "as recommended", 2026-12-21):
-- a process that died without its graceful stop (a reboot, a kill) left its ops.worker_instances row looking
-- like a stale live process for a day. A graceful stop still deletes its own row. Now:
--
-- * process_started_at: the OS creation time of the row's pid, written at registration. A pid that runs again
--   with another creation time is a different process (pid reuse), so the row's own process is gone.
-- * unclean_stop_at: when another process found the row's process gone: on the same host by pid and creation
--   time, on any host by a heartbeat older than 90 s. Its running jobs are queued again at that moment.
--
-- Rows are still pruned a day after their last heartbeat. Existing rows keep null in both columns (their process
-- start is unknown; nothing is inferred). Additive only; no rows change. Rollback:
--   drop index if exists ops.worker_instances_open_heartbeat_idx;
--   alter table ops.worker_instances drop column if exists unclean_stop_at,
--     drop column if exists process_started_at;

alter table ops.worker_instances
  add column if not exists process_started_at timestamptz,
  add column if not exists unclean_stop_at timestamptz;

-- The rows not yet found stopped, by heartbeat: the unclean-stop check reads this range.
create index if not exists worker_instances_open_heartbeat_idx
  on ops.worker_instances (heartbeat_at)
  where unclean_stop_at is null;
