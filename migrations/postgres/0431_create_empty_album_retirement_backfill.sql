-- Additive: the one-time in-app retirement of local album rows that hold no track and no user
-- decision (music_app/services/empty_album_retirement_backfill.py). Saves, scans and the watcher
-- retire the rows they empty in their own transaction; this pass removes the ones earlier code
-- left behind, in keyed batches by album id, with the guards of
-- empty_local_album_retirement.RETIREMENT_GUARDS. One row per library: the cursor, the counts
-- shown while it runs and, once completed_at is set, the marker that keeps it from running again.
-- No row changes at migration time. Rollback: drop table library.empty_album_retirement_backfill.
create table if not exists library.empty_album_retirement_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total_albums bigint not null check (total_albums >= 0),
  after_album_id bigint not null default 0,
  checked_albums bigint not null default 0 check (checked_albums >= 0),
  retired_albums bigint not null default 0 check (retired_albums >= 0),
  kept_albums bigint not null default 0 check (kept_albums >= 0),
  started_at timestamptz not null default now(),
  completed_at timestamptz
);

comment on table library.empty_album_retirement_backfill is
  'The one-time retirement of empty, undecided local album rows: cursor, progress and completion marker.';

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.empty_album_retirement_backfill to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.empty_album_retirement_backfill to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.empty_album_retirement_backfill to album_haven_migrator;
  end if;
end $$;
