-- depends on: 0269_index_stray_decision_lookups.sql
-- Copies of an album's songs (copy_folder_links): a folder of loose copies is classified once per changed
-- folder, and an album that is an incomplete copy of a fuller album links to it (incomplete_copy_of), as a
-- stray copy links to its owner (0269). Additive only; no row is written or inferred here: the one-time pass
-- with the duplicate results' backfill (and its progress) classifies every folder and links every album.
--
-- This ordinary build allows reads and blocks writes to library.local_tracks and library.local_albums until
-- it commits. A large database may prebuild the same index names concurrently, in autocommit, first.
-- library.duplicate_identity_text follows the server's ICU version, as in 0269: reindex after changing it.

-- A song's copies elsewhere: the same folded title at the same track number, within 2 s.
create index if not exists local_tracks_title_identity_number_idx
  on library.local_tracks ((library.duplicate_identity_text(title)), track_number, duration_seconds)
  where track_number is not null;

-- The incomplete copies linked to an album.
create index if not exists local_albums_incomplete_copy_owner_idx
  on library.local_albums (library_id, (metadata #>> '{incomplete_copy_of,album_id}'))
  where metadata #>> '{incomplete_copy_of,album_id}' is not null;

-- One row per folder holding live files, keyed as 0088's physical-parent index keys a file's folder.
-- A container of loose copies holds files of at least 3 albums and at least 3 files, and at least 75 %
-- of its files have a copy in another folder (the same folded title, disc and track number, within 2 s).
create table if not exists library.local_folder_copy_classes (
  library_id bigint not null references library.libraries(id) on delete cascade,
  library_root_id bigint not null references library.library_roots(id) on delete cascade,
  folder_key text not null,
  file_count integer not null,
  album_count integer not null,
  copy_file_count integer not null,
  is_copy_container boolean not null,
  classified_at timestamptz not null default now(),
  primary key (library_id, library_root_id, folder_key),
  constraint local_folder_copy_classes_counts_check check (
    file_count > 0 and album_count >= 0 and copy_file_count between 0 and file_count
  )
);

create index if not exists local_folder_copy_classes_container_idx
  on library.local_folder_copy_classes (library_id, library_root_id, folder_key)
  where is_copy_container;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.local_folder_copy_classes to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_folder_copy_classes to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_folder_copy_classes to album_haven_migrator;
  end if;
end $$;
