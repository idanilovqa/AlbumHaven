-- depends on: 0422_create_album_separation_parts.sql
-- Additive: the one-time regroup backfill's progress per library (MusicBrainz Delivery 2, album grouping).
-- The backfill re-decides albums scanned before the current grouping rules, in keyed batches by album id,
-- started by the user or as the one-time backfill, never at startup, on a request or in a watcher pass.
-- last_album_id is the resume point: each committed batch moves it, so a restart resumes after the last finished
-- batch. A row of the current version with status 'ready' is the completion marker. No rows are written at
-- migration time and nothing is inferred from existing data. Rollback leaves the table unused.
create table if not exists library.album_regroup_backfill_state (
  library_id bigint primary key references library.libraries (id) on delete cascade,
  version integer not null,
  status text not null,
  last_album_id bigint not null default 0,
  done integer not null default 0,
  total integer not null default 0,
  updated_at timestamptz not null default now(),
  constraint album_regroup_backfill_state_status_check check (status in ('building', 'ready')),
  constraint album_regroup_backfill_state_progress_check check (done >= 0 and total >= 0 and last_album_id >= 0)
);

comment on table library.album_regroup_backfill_state is
  'One-time regroup backfill progress: resume point, counts and completion marker per library.';

revoke all on table library.album_regroup_backfill_state from public;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.album_regroup_backfill_state to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.album_regroup_backfill_state to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.album_regroup_backfill_state to album_haven_migrator;
  end if;
end $$;
