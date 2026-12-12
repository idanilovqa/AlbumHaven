-- depends on: 0125_add_local_cover_inventory.sql
-- Additive (owner rule, 2026-12-08): Cover Look Up compares each image's stored picture signature. Listings
-- stored before signatures existed are read again by a one-time background pass, a primary-key batch of
-- library.local_cover_inventories at a time. This row is its cursor, its progress and, once completed_at is
-- set, the completion marker that keeps it from ever running again. It holds no user choice.
-- Rollback leaves the table unused.
create table if not exists library.local_cover_signature_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total_folders bigint not null,
  walked_folders bigint not null default 0,
  after_root_path text,
  completed_at timestamptz,
  constraint local_cover_signature_backfill_counts_check check (total_folders >= 0 and walked_folders >= 0)
);

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on library.local_cover_signature_backfill to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_cover_signature_backfill to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_cover_signature_backfill to album_haven_migrator;
  end if;
end $$;
