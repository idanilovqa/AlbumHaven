-- 0358_add_local_track_file_identity.sql
--
-- Stored file identity, step 1 (owner-approved design 2026-12-08, internal
-- docs/superpowers/specs/2026-12-08-file-identity-save-locks-design.md). A track file's system identity is read
-- once, when the library indexes the file, and stored here; save locks, the watcher, duplicate removal and the
-- root-overlap check later read it instead of resolving paths on disk.
--
-- * file_volume_id: the Windows volume serial number or POSIX st_dev, as a signed 64-bit value.
-- * file_object_id: the Windows file ID (64-bit index or 128-bit ReFS ID) or POSIX st_ino.
-- * file_identity_checked_at: when the file was last read from disk for its identity.
--
-- Null means "not known": not yet backfilled, or the volume reports no persistent file IDs (FAT/exFAT, some
-- network shares). Nothing is inferred from other columns, and existing rows stay null until the background
-- backfill stats them.
--
-- The identity index is non-unique on purpose: two rows with one identity are an alias (one file under two paths),
-- which the scan reports instead of failing on. The path-key index serves lookups of a path the way the database
-- compares paths (library.local_path_key), for rows whose identity is still unknown.
--
-- library.file_identity_backfill_state holds the one-time backfill's cursor, counts for its Library status line, and
-- completed_at, its completion marker: a completed row means the pass never runs again. The backfill runs in the
-- background after start-up, never on a request, at start-up's critical path or as a deploy step.
--
-- Rollback: drop the state table, both indexes and the three columns.

alter table library.local_track_files
  add column if not exists file_volume_id bigint,
  add column if not exists file_object_id numeric(39, 0),
  add column if not exists file_identity_checked_at timestamptz;

alter table library.local_track_files
  drop constraint if exists local_track_files_identity_pair;
alter table library.local_track_files
  add constraint local_track_files_identity_pair
  check ((file_volume_id is null) = (file_object_id is null)
         and (file_object_id is null or file_object_id > 0));

create index if not exists local_track_files_identity_idx
  on library.local_track_files (file_volume_id, file_object_id)
  where file_object_id is not null;

create index if not exists local_track_files_path_key_idx
  on library.local_track_files (library.local_path_key(private_path));

create table if not exists library.file_identity_backfill_state (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  status text not null check (status in ('running', 'completed', 'failed')),
  after_track_file_id bigint not null default 0,
  checked bigint not null default 0 check (checked >= 0),
  identified bigint not null default 0 check (identified >= 0),
  total bigint not null default 0 check (total >= 0),
  error text,
  started_at timestamptz not null default now(),
  completed_at timestamptz,
  updated_at timestamptz not null default now(),
  constraint file_identity_backfill_completed_marker
    check ((status = 'completed') = (completed_at is not null))
);

revoke all on library.file_identity_backfill_state from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on library.file_identity_backfill_state to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.file_identity_backfill_state to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.file_identity_backfill_state to album_haven_migrator;
  end if;
end $$;
