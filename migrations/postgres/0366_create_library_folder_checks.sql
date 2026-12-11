-- Additive: the background library folder check that replaces the watcher catch-up's forced
-- full scan (owner, 2026-12-09: the watcher never starts a full library scan on its own).
-- One row per library: the roots requested for a check, the roots of the check in progress,
-- its phase, keyset cursor and progress, written after every batch so a restart resumes.
-- Root ids are the configured roots' ids, so the row never grows with the library.
-- No rows are written at migration time; nothing is inferred. Rollback leaves the table unused.
create table if not exists library.library_folder_checks (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  requested_root_ids text[] not null default '{}',
  running_root_ids text[] not null default '{}',
  root_id text,
  phase text,
  cursor text,
  processed integer not null default 0,
  total integer not null default 0,
  requested_at timestamptz,
  started_at timestamptz,
  finished_at timestamptz,
  updated_at timestamptz not null default now(),
  constraint library_folder_checks_phase_check check (phase is null or phase in ('walk', 'missing')),
  constraint library_folder_checks_progress_check check (processed >= 0 and total >= 0)
);

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.library_folder_checks to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.library_folder_checks to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.library_folder_checks to album_haven_migrator;
  end if;
end $$;
