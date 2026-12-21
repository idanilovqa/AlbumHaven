-- depends on: 0268_create_album_duplicate_results.sql
-- An album whose stored duplicate result has copies but whose Problematic Files item does not list
-- "Duplicate files" (a duplicate-results version that rewrote the stored results marked no album, so the item
-- kept what the previous version found) is marked once for evaluation by a background pass of keyed batches over
-- the stored results, by album id. This row is its cursor and progress and, once completed_at is set, the
-- completion marker that keeps it from ever running again. Each batch commits on its own, so an interrupted pass
-- resumes where it stopped. It holds derived data only, no user choice; rollback leaves the table unused.
create table if not exists library.problematic_duplicate_item_repair (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total bigint not null check (total >= 0),
  checked bigint not null default 0 check (checked >= 0),
  marked bigint not null default 0 check (marked >= 0),
  after_album_id bigint,
  started_at timestamptz not null,
  completed_at timestamptz
);

comment on table library.problematic_duplicate_item_repair is
  'The one-time marking of albums whose stored copies lack a Problematic Files item: cursor, progress and completion marker.';

revoke all on table library.problematic_duplicate_item_repair from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table library.problematic_duplicate_item_repair to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.problematic_duplicate_item_repair to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.problematic_duplicate_item_repair to album_haven_migrator;
  end if;
end $privileges$;
