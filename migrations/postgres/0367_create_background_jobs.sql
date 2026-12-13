-- 0367_create_background_jobs.sql
-- Background work out of the server process, slice 1 (owner approved the design "as recommended",
-- 2026-12-09): the job platform the worker process and the in-process runner share. Nothing moves yet.
--
-- * background_jobs: one row per queued or finished piece of background work. A lane claims the next due
--   job of its kinds with `for update skip locked`, holds a 60 s lease it extends while it runs, and a job
--   whose lease expired (its worker died) is claimed again. At most one job per (kind, dedupe_key) waits at a
--   time, so a running job plus one trailing request coalesce as the in-memory flags did. Finished rows
--   carry expires_at and are pruned in bounded batches.
-- * worker_instances: one row per running worker or in-process runner: roles, code version and heartbeat,
--   read by /status and /health. A row whose heartbeat stops is stale; stale rows are pruned.
-- * album_haven_jobs: an insert or re-queue notifies the waiting lanes; a lane also polls every 5 s, so a
--   lost notification only delays a job.
--
-- Additive only; no rows change at migration time. Rollback:
--   drop table if exists ops.background_jobs;
--   drop table if exists ops.worker_instances;
--   drop function if exists ops.notify_background_job();

-- jsonb-bound: per job
create table if not exists ops.background_jobs (
  id bigint generated always as identity primary key,
  kind text not null check (kind ~ '^[a-z][a-z0-9_.-]{0,63}$'),
  dedupe_key text check (dedupe_key is null or char_length(dedupe_key) between 1 and 256),
  payload jsonb not null default '{}'::jsonb check (jsonb_typeof(payload) = 'object' and pg_column_size(payload) <= 8192),
  state text not null default 'queued' check (
    state in ('queued', 'running', 'retry_wait', 'succeeded', 'failed', 'cancelled')
  ),
  priority integer not null default 100,
  run_after timestamptz not null default now(),
  attempts integer not null default 0 check (attempts >= 0),
  max_attempts integer not null default 5 check (max_attempts between 1 and 100),
  lease_owner text check (lease_owner is null or char_length(lease_owner) between 1 and 128),
  lease_expires_at timestamptz,
  heartbeat_at timestamptz,
  progress jsonb not null default '{}'::jsonb check (jsonb_typeof(progress) = 'object' and pg_column_size(progress) <= 2048),
  last_error text check (last_error is null or char_length(last_error) <= 2048),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  started_at timestamptz,
  finished_at timestamptz,
  expires_at timestamptz,
  check (
    (state = 'running' and lease_owner is not null and lease_expires_at is not null)
    or (state <> 'running' and lease_owner is null and lease_expires_at is null)
  ),
  check ((state in ('succeeded', 'failed', 'cancelled')) = (finished_at is not null))
);

-- One waiting job per kind and key: an enqueue while one waits merges into it.
create unique index if not exists background_jobs_waiting_dedupe_idx
  on ops.background_jobs (kind, dedupe_key)
  where state in ('queued', 'retry_wait') and dedupe_key is not null;
-- The claim: the next due waiting job, by priority.
create index if not exists background_jobs_due_idx
  on ops.background_jobs (priority, run_after, id)
  where state in ('queued', 'retry_wait');
-- Expired leases: jobs whose worker stopped heartbeating.
create index if not exists background_jobs_running_lease_idx
  on ops.background_jobs (lease_expires_at, id)
  where state = 'running';
-- /status: the live jobs of one kind.
create index if not exists background_jobs_live_kind_idx
  on ops.background_jobs (kind, id)
  where state in ('queued', 'running', 'retry_wait');
-- Bounded prune of finished rows.
create index if not exists background_jobs_expires_idx
  on ops.background_jobs (expires_at, id)
  where expires_at is not null;

-- jsonb-bound: per worker instance
create table if not exists ops.worker_instances (
  instance_id text primary key check (char_length(instance_id) between 1 and 128),
  mode text not null check (mode in ('web', 'worker', 'inprocess')),
  pid integer not null check (pid > 0),
  host text not null check (char_length(host) between 1 and 255),
  roles text[] not null default '{}',
  code_version text not null check (char_length(code_version) between 1 and 128),
  lanes jsonb not null default '{}'::jsonb check (jsonb_typeof(lanes) = 'object' and pg_column_size(lanes) <= 4096),
  started_at timestamptz not null default now(),
  ready_at timestamptz,
  heartbeat_at timestamptz not null default now(),
  stopping_at timestamptz
);

create index if not exists worker_instances_heartbeat_idx
  on ops.worker_instances (heartbeat_at);

create or replace function ops.notify_background_job() returns trigger
language plpgsql
as $$
begin
  perform pg_notify('album_haven_jobs', new.kind);
  return null;
end
$$;

drop trigger if exists background_jobs_notify_insert on ops.background_jobs;
create trigger background_jobs_notify_insert
  after insert on ops.background_jobs
  for each row when (new.state = 'queued')
  execute function ops.notify_background_job();

drop trigger if exists background_jobs_notify_requeue on ops.background_jobs;
create trigger background_jobs_notify_requeue
  after update of state, run_after on ops.background_jobs
  for each row when (new.state = 'queued' and new.run_after <= now())
  execute function ops.notify_background_job();

revoke all on ops.background_jobs, ops.worker_instances from public;
revoke all on function ops.notify_background_job() from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on ops.background_jobs, ops.worker_instances to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on ops.background_jobs, ops.worker_instances to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on ops.background_jobs, ops.worker_instances to album_haven_migrator;
  end if;
end
$$;
