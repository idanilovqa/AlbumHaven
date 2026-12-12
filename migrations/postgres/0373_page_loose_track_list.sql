-- 0373_page_loose_track_list.sql
-- depends on: 0318_index_loose_track_rows_for_search.sql
-- Additive. Library-wide Loose Tracks arrive a page at a time (audit 2026-12-09, owner-approved paging 2026-12-10).
-- The read took every stored row of the library, up to the loader's cap of 5,000, for each request; now it reads
-- one keyset page and the sections' counts by key.
--
-- 1. library.loose_track_list_rows: one row per listed file of a stored Loose Tracks row, with the section and sort
--    key the page shows it under. The store writes them into each file of its row as '_list'
--    (library_browse_postgres.non_album_list_fields); a row trigger on library.non_album_track_rows expands them
--    here whenever a store row is written or deleted, so the list never differs from the store. Keyed for paging
--    by (root, category, section, sort key); a page reads at most its own rows per active root and category.
-- 2. library.loose_track_list_counts: (library, root, category, section) -> how many files and how long. A row
--    trigger on the list rows keeps it current per file, so the page names every section's count and length by key.
--
-- Nothing is backfilled here: store rows written before this carry no '_list' and list nothing. The store's builder
-- version 5 rewrites every stored row once at start-up, with the Loose Tracks preparation progress the page already
-- shows; until it is done the page lists the rows written so far as partial, as during any build.
--
-- Rollback: drop both triggers and both tables, and return the store to builder version 4.

-- jsonb-bound: per file
create table if not exists library.loose_track_list_rows (
  library_id bigint not null references library.libraries(id) on delete cascade,
  track_id bigint not null,
  file_index integer not null check (file_index >= 0),
  root_id bigint not null,
  category text not null,
  section_rank smallint not null check (section_rank between 0 and 3),
  section_type text collate "C" not null,
  section_collection text collate "C" not null,
  sort_artist text collate "C" not null,
  sort_year integer not null,
  sort_title text collate "C" not null,
  duration_seconds double precision,
  candidate jsonb not null,
  primary key (library_id, track_id, file_index),
  constraint loose_track_list_rows_candidate_object check (jsonb_typeof(candidate) = 'object')
);

create index if not exists loose_track_list_rows_page_idx
  on library.loose_track_list_rows (
    library_id, root_id, category, section_rank, section_type, section_collection,
    sort_artist, sort_year, sort_title, track_id, file_index
  );

create table if not exists library.loose_track_list_counts (
  library_id bigint not null references library.libraries(id) on delete cascade,
  root_id bigint not null,
  category text not null,
  section_rank smallint not null,
  section_type text collate "C" not null,
  section_collection text collate "C" not null,
  file_count bigint not null check (file_count >= 0),
  duration_seconds double precision not null,
  primary key (library_id, root_id, category, section_rank, section_type, section_collection)
);

-- A store row's listed files: its old ones go, its new ones come, by its key.
create or replace function library.list_loose_track_files()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op <> 'INSERT' then
    delete from library.loose_track_list_rows
    where library_id = old.library_id and track_id = old.track_id;
  end if;
  if tg_op <> 'DELETE' then
    insert into library.loose_track_list_rows (
      library_id, track_id, file_index, root_id, category, section_rank, section_type, section_collection,
      sort_artist, sort_year, sort_title, duration_seconds, candidate)
    select new.library_id, new.track_id, (files.ordinality - 1)::integer,
      (files.value -> '_list' ->> 'root_id')::bigint, files.value -> '_list' ->> 'category',
      (files.value -> '_list' ->> 'section_rank')::smallint, files.value -> '_list' ->> 'section_type',
      files.value -> '_list' ->> 'section_collection', files.value -> '_list' ->> 'sort_artist',
      (files.value -> '_list' ->> 'sort_year')::integer, files.value -> '_list' ->> 'sort_title',
      (files.value -> '_list' ->> 'duration_seconds')::double precision, files.value - '_list'
    from jsonb_array_elements(
      case when jsonb_typeof(new.track -> 'files') = 'array' then new.track -> 'files' else '[]'::jsonb end
    ) with ordinality as files(value, ordinality)
    where jsonb_typeof(files.value -> '_list') = 'object';
  end if;
  return null;
end $$;

drop trigger if exists non_album_track_rows_list_files on library.non_album_track_rows;
create trigger non_album_track_rows_list_files
  after insert or delete on library.non_album_track_rows
  for each row execute function library.list_loose_track_files();
drop trigger if exists non_album_track_rows_list_files_updated on library.non_album_track_rows;
create trigger non_album_track_rows_list_files_updated
  after update on library.non_album_track_rows
  for each row when ((old.library_id, old.track_id, old.track) is distinct from (new.library_id, new.track_id, new.track))
  execute function library.list_loose_track_files();

create or replace function library.count_loose_track_list_rows()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op <> 'INSERT' then
    update library.loose_track_list_counts counts
    set file_count = counts.file_count - 1,
      duration_seconds = counts.duration_seconds - coalesce(old.duration_seconds, 0)
    where counts.library_id = old.library_id and counts.root_id = old.root_id and counts.category = old.category
      and counts.section_rank = old.section_rank and counts.section_type = old.section_type
      and counts.section_collection = old.section_collection;
  end if;
  if tg_op <> 'DELETE' then
    insert into library.loose_track_list_counts (
      library_id, root_id, category, section_rank, section_type, section_collection, file_count, duration_seconds)
    values (new.library_id, new.root_id, new.category, new.section_rank, new.section_type, new.section_collection,
      1, coalesce(new.duration_seconds, 0))
    on conflict (library_id, root_id, category, section_rank, section_type, section_collection)
      do update set file_count = library.loose_track_list_counts.file_count + 1,
        duration_seconds = library.loose_track_list_counts.duration_seconds + excluded.duration_seconds;
  end if;
  return null;
end $$;

drop trigger if exists loose_track_list_rows_counts on library.loose_track_list_rows;
create trigger loose_track_list_rows_counts
  after insert or update or delete on library.loose_track_list_rows
  for each row execute function library.count_loose_track_list_rows();

revoke all on library.loose_track_list_rows, library.loose_track_list_counts from public;
revoke all on function library.list_loose_track_files() from public;
revoke all on function library.count_loose_track_list_rows() from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select on library.loose_track_list_rows, library.loose_track_list_counts to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.loose_track_list_rows, library.loose_track_list_counts to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.loose_track_list_rows, library.loose_track_list_counts to album_haven_migrator;
  end if;
end $$;
