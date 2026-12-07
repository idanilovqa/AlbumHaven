-- 0344_create_gallery_membership_change_log.sql
-- Owner, 2026-12-04 ("I want the gallery to be updated on the fly on UI, even with restore case"): a gallery
-- membership header behind the relation journal (a restored database, an interrupted startup, a startup
-- preparation that published from a snapshot older than a scan) catches up by key, never by a whole-scope
-- rebuild in the drain or at a scan's end.
--
-- * gallery_membership_change_log: the albums each relation publication patched into membership, at the
--   gallery generation it published. A header at generation g catches up with the albums logged above g.
-- * gallery_membership_change_log_state.covered_from_generation: the log holds every change published above
--   this generation. The drain prunes the log below the oldest header and raises it to match; a header older
--   than it has a gap the log cannot fill.
-- * gallery_membership_catch_up: the cursor of the one-time background catch-up that fills such a gap, album by
--   album in bounded batches, resumable after an interruption.
--
-- No backfill: the log starts empty and covers changes from the current generation on. Rollback:
--   drop table if exists library.gallery_membership_catch_up;
--   drop table if exists library.gallery_membership_change_log;
--   drop table if exists library.gallery_membership_change_log_state;

create table if not exists library.gallery_membership_change_log_state (
  library_id bigint primary key references library.gallery_projection_state(library_id) on delete cascade,
  covered_from_generation bigint not null check (covered_from_generation >= 0)
);

create table if not exists library.gallery_membership_change_log (
  library_id bigint not null references library.gallery_projection_state(library_id) on delete cascade,
  generation bigint not null check (generation >= 0),
  album_id bigint not null default 0,
  album_keys text[] not null default '{}',
  primary key (library_id, generation, album_id)
);

create table if not exists library.gallery_membership_catch_up (
  library_id bigint primary key references library.gallery_projection_state(library_id) on delete cascade,
  scope_keys text[] not null,
  after_album_key text not null default '',
  albums_done bigint not null default 0 check (albums_done >= 0),
  albums_total bigint not null default 0 check (albums_total >= 0),
  started_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- The log covers everything published from now on.
insert into library.gallery_membership_change_log_state (library_id, covered_from_generation)
select library_id, generation from library.gallery_projection_state
on conflict (library_id) do nothing;

revoke all on library.gallery_membership_change_log_state, library.gallery_membership_change_log,
  library.gallery_membership_catch_up from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.gallery_membership_change_log_state,
      library.gallery_membership_change_log, library.gallery_membership_catch_up to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.gallery_membership_change_log_state, library.gallery_membership_change_log,
      library.gallery_membership_catch_up to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on library.gallery_membership_change_log_state, library.gallery_membership_change_log,
      library.gallery_membership_catch_up to album_haven_migrator;
  end if;
end
$$;
