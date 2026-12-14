-- Additive: how many audio and other files each library folder held when it was last
-- read, so the Delete dialog of a duplicate copy states what its folder deletion removes
-- without reading the disk. One row per folder (counts of the files directly in it),
-- keyed as album_local_membership.physical_album_folder_sql keys a file's folder
-- (Windows paths folded and written with "/"). A scan, the watcher and the one-time
-- backfill write only folders they read; a row is never derived from track rows.
-- counted_at orders concurrent writers: an older reading never replaces a newer one.
-- The backfill row records each root walked and when every root was.
-- Rollback leaves both tables unused.
create table if not exists library.local_folder_file_counts (
  library_id bigint not null references library.libraries(id) on delete cascade,
  folder_key text not null,
  audio_file_count integer not null,
  other_file_count integer not null,
  counted_at timestamptz not null,
  primary key (library_id, folder_key),
  constraint local_folder_file_counts_check check (audio_file_count >= 0 and other_file_count >= 0)
);

-- A folder and everything below it is a "C"-order range (as 0292 reads cover inventories).
create index if not exists local_folder_file_counts_key_c_idx
on library.local_folder_file_counts (library_id, (folder_key collate "C"));

create table if not exists library.local_folder_file_count_backfills (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  completed_root_keys text[] not null default '{}',
  completed_at timestamptz,
  updated_at timestamptz not null default now()
);

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.local_folder_file_counts to album_haven_app;
    grant select, insert, update, delete on library.local_folder_file_count_backfills to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_folder_file_counts to album_haven_readonly;
    grant select on library.local_folder_file_count_backfills to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_folder_file_counts to album_haven_migrator;
    grant all privileges on library.local_folder_file_count_backfills to album_haven_migrator;
  end if;
end $$;
