-- 0322_order_user_cover_saves.sql
-- depends on: 0001_create_current_stack_schemas.sql
-- Owner, 2026-12-01: "Can instead the most new cover save be applied for the album? Also, if user set the cover
-- during the scan - that takes priority over whatever scan might have selected".
--
-- A user's cover save takes its accepted order from cover_save_order when the user's choice is accepted, before
-- it waits for any lock. Under the publication lock it applies only if no newer accepted save has applied to the
-- same album (album_cover_save_orders.accepted_order) or, when it would write the clicked file back, to the same
-- file (cover_file_save_claims). An older save that finishes late is dropped and the newest pick stays.
--
-- Every committed cover change of an album also records the cover mutation revision it committed at
-- (changed_revision). A scan whose publication finds the revision moved adopts the stored covers of exactly the
-- albums changed since it started, so a cover the user set during the scan wins and the scan is not thrown away.
--
-- Rows are written only by saves from now on: no backfill, so nothing infers a user's choice from stored data.
-- Rollback: drop both tables and the sequence.

create sequence if not exists library.cover_save_order;

create table if not exists library.album_cover_save_orders (
  album_id bigint primary key references library.local_albums(id) on delete cascade,
  -- The newest accepted user save applied to this album's cover; null after only automatic changes.
  accepted_order bigint,
  changed_revision bigint not null
);
create index if not exists album_cover_save_orders_changed_revision_idx
  on library.album_cover_save_orders (changed_revision);

create table if not exists library.cover_file_save_claims (
  -- library.local_path_key of the image file a user's save selected.
  path_key text primary key,
  accepted_order bigint not null
);

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant usage, select on sequence library.cover_save_order to album_haven_app;
    grant select, insert, update, delete on library.album_cover_save_orders, library.cover_file_save_claims
      to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.album_cover_save_orders, library.cover_file_save_claims to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on sequence library.cover_save_order to album_haven_migrator;
    grant all privileges on library.album_cover_save_orders, library.cover_file_save_claims to album_haven_migrator;
  end if;
end $$;
