-- 0353_create_track_length_correction_state.sql
--
-- LIB-010 (owner, 2026-12-05): a one-time correction of stored MP3 lengths. Lengths read before the fix came
-- from the MP3 header: a VBR file without a header read too short, and a truncated file read its header's full
-- length without saying so. The correction re-checks each MP3 once (owner option A2: a header that agrees with
-- the audio needs no read), re-publishes the files whose length or completeness changes through the watcher's
-- own reconciliation, and marks the incomplete ones.
--
-- One row per library: the pass's cursor (the last checked track file id), its counts for the Library status
-- line, and completed_at, the completion marker. A completed row means the pass never runs again. The pass runs
-- in the background after start-up, resumes from its cursor, and never runs on a request, at start-up's
-- critical path or as a deploy step.

create table if not exists library.track_length_correction_state (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  status text not null check (status in ('running', 'completed', 'failed')),
  after_track_file_id bigint not null default 0,
  checked bigint not null default 0 check (checked >= 0),
  corrected bigint not null default 0 check (corrected >= 0),
  incomplete bigint not null default 0 check (incomplete >= 0),
  total bigint not null default 0 check (total >= 0),
  error text,
  started_at timestamptz not null default now(),
  completed_at timestamptz,
  updated_at timestamptz not null default now(),
  constraint track_length_correction_completed_marker
    check ((status = 'completed') = (completed_at is not null))
);

revoke all on library.track_length_correction_state from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on library.track_length_correction_state to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.track_length_correction_state to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.track_length_correction_state to album_haven_migrator;
  end if;
end $$;
