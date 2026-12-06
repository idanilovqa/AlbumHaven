-- 0354_create_one_folder_edition_repair_state.sql
--
-- SMALL-11 / COV-005 (owner decisions D1-D3, 2026-12-05): editions in one folder are separate releases. A folder
-- whose same-title tracks carry two years used to become one album keyed '<release>::year::unresolved'. Albums
-- published from now on split by year when the years are editions (disc/track numbers repeat across years); this
-- state drives the one-time journaled repair of the albums published before that.
--
-- The repair walks only albums keyed '::year::unresolved', in id order from its cursor, checks their tracks with
-- the same rule and re-publishes the editions' folders through the watcher's own reconciliation, so the unresolved
-- album retires and the year-keyed releases appear by the normal publication. No applied key is renamed. A
-- mistagged single album (each position once) is left as it is. completed_at is the completion marker: a
-- completed row means the repair never runs again. It runs in the background after start-up, never on a request,
-- start-up's critical path or a deploy step; its progress is the Library status line "Separating editions".

create table if not exists library.one_folder_edition_repair_state (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  status text not null check (status in ('running', 'completed', 'failed')),
  after_album_id bigint not null default 0,
  checked bigint not null default 0 check (checked >= 0),
  separated bigint not null default 0 check (separated >= 0),
  total bigint not null default 0 check (total >= 0),
  error text,
  started_at timestamptz not null default now(),
  completed_at timestamptz,
  updated_at timestamptz not null default now(),
  constraint one_folder_edition_repair_completed_marker
    check ((status = 'completed') = (completed_at is not null))
);

revoke all on library.one_folder_edition_repair_state from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on library.one_folder_edition_repair_state to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.one_folder_edition_repair_state to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.one_folder_edition_repair_state to album_haven_migrator;
  end if;
end $$;
