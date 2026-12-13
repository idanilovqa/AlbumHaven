-- depends on: 0295_keep_loose_track_rows.sql
-- 0361_page_loose_track_rows.sql
-- The library-wide Loose Tracks list reads one page at a time by key, and its counts without reading every
-- stored row (owner decision, 2026-12-08).
--
-- list_key: the row's place in the list (its first listed file's section, artist, year, title and path, as
-- the application orders them), compared byte-wise; null when the track lists no file. The keyset index
-- serves "the next page after (list_key, track_id)".
-- tally: one entry per listed file (root, source category, section, length). Statement triggers keep
-- library.non_album_track_tallies, one row per library, root, category and section, current by the
-- difference each write makes, so the list's counts and lengths are a read of a few tally rows.
--
-- Existing rows keep null list_key and tally (they list nothing and count nothing) until the store's
-- builder version change rewrites each one once at the next start, with its visible progress.

-- jsonb-bound: per track
alter table library.non_album_track_rows
  add column if not exists list_key text collate "C",
  add column if not exists tally jsonb;

create index if not exists non_album_track_rows_list_key
  on library.non_album_track_rows (library_id, list_key, track_id)
  where list_key is not null;

create table if not exists library.non_album_track_tallies (
  library_id bigint not null references library.libraries(id) on delete cascade,
  root_id bigint not null,
  library_category text not null,
  exception_type text not null,
  collection_name text not null,
  tracks bigint not null default 0,
  duration_seconds double precision not null default 0,
  primary key (library_id, root_id, library_category, exception_type, collection_name)
);

-- The difference a statement made: each new row's entries added, each old row's entries taken away. Locked in
-- key order, so concurrent writers never wait on each other in a cycle.
create or replace function library.tally_loose_track_rows()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'INSERT' then
    insert into library.non_album_track_tallies as tallies
      (library_id, root_id, library_category, exception_type, collection_name, tracks, duration_seconds)
    select rows.library_id, entry.root_id, entry.library_category, entry.exception_type, entry.collection_name,
      count(*), coalesce(sum(entry.duration_seconds), 0)
    from new_rows rows
    cross join lateral jsonb_to_recordset(coalesce(rows.tally, '[]'::jsonb)) as entry(
      root_id bigint, library_category text, exception_type text, collection_name text, duration_seconds double precision)
    group by 1, 2, 3, 4, 5 order by 1, 2, 3, 4, 5
    on conflict (library_id, root_id, library_category, exception_type, collection_name) do update
      set tracks = tallies.tracks + excluded.tracks,
        duration_seconds = tallies.duration_seconds + excluded.duration_seconds;
  elsif tg_op = 'UPDATE' then
    insert into library.non_album_track_tallies as tallies
      (library_id, root_id, library_category, exception_type, collection_name, tracks, duration_seconds)
    select library_id, root_id, library_category, exception_type, collection_name,
      sum(sign), coalesce(sum(sign * duration_seconds), 0)
    from (
      select rows.library_id, 1 as sign, entry.*
      from new_rows rows
      cross join lateral jsonb_to_recordset(coalesce(rows.tally, '[]'::jsonb)) as entry(
        root_id bigint, library_category text, exception_type text, collection_name text, duration_seconds double precision)
      union all
      select rows.library_id, -1 as sign, entry.*
      from old_rows rows
      cross join lateral jsonb_to_recordset(coalesce(rows.tally, '[]'::jsonb)) as entry(
        root_id bigint, library_category text, exception_type text, collection_name text, duration_seconds double precision)
    ) changes
    group by 1, 2, 3, 4, 5
    having sum(sign) <> 0 or coalesce(sum(sign * duration_seconds), 0) <> 0
    order by 1, 2, 3, 4, 5
    on conflict (library_id, root_id, library_category, exception_type, collection_name) do update
      set tracks = tallies.tracks + excluded.tracks,
        duration_seconds = tallies.duration_seconds + excluded.duration_seconds;
  else
    update library.non_album_track_tallies tallies
    set tracks = tallies.tracks - gone.tracks, duration_seconds = tallies.duration_seconds - gone.duration_seconds
    from (
      select rows.library_id, entry.root_id, entry.library_category, entry.exception_type, entry.collection_name,
        count(*) as tracks, coalesce(sum(entry.duration_seconds), 0) as duration_seconds
      from old_rows rows
      cross join lateral jsonb_to_recordset(coalesce(rows.tally, '[]'::jsonb)) as entry(
        root_id bigint, library_category text, exception_type text, collection_name text, duration_seconds double precision)
      group by 1, 2, 3, 4, 5 order by 1, 2, 3, 4, 5
    ) gone
    where tallies.library_id = gone.library_id and tallies.root_id = gone.root_id
      and tallies.library_category = gone.library_category and tallies.exception_type = gone.exception_type
      and tallies.collection_name = gone.collection_name;
  end if;
  return null;
end $$;

drop trigger if exists non_album_track_rows_tally_insert on library.non_album_track_rows;
create trigger non_album_track_rows_tally_insert after insert on library.non_album_track_rows
  referencing new table as new_rows
  for each statement execute function library.tally_loose_track_rows();
drop trigger if exists non_album_track_rows_tally_update on library.non_album_track_rows;
create trigger non_album_track_rows_tally_update after update on library.non_album_track_rows
  referencing old table as old_rows new table as new_rows
  for each statement execute function library.tally_loose_track_rows();
drop trigger if exists non_album_track_rows_tally_delete on library.non_album_track_rows;
create trigger non_album_track_rows_tally_delete after delete on library.non_album_track_rows
  referencing old table as old_rows
  for each statement execute function library.tally_loose_track_rows();

revoke all on library.non_album_track_tallies from public;
revoke all on function library.tally_loose_track_rows() from public;

do $$
begin
  -- Only the security-definer triggers write tallies; the app and read-only roles read them.
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select on library.non_album_track_tallies to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.non_album_track_tallies to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.non_album_track_tallies to album_haven_migrator;
  end if;
end $$;
-- The rows table's grants (0295) cover its new columns.
