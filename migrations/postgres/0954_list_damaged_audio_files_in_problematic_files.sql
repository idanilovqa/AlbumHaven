-- depends on: 0188_create_problematic_files_index.sql, 0294_mark_loose_groups_for_problematic_index.sql,
--   0321_mark_track_file_updates_per_statement.sql
-- Problematic Files lists "Damaged audio file": a file that opened, holds bytes, and in which no reader found a second of audio.
-- The label is judged from audio_read_problem of the file's own scan entry; nothing here stores it a second time.
--
-- 1. library.audio_read_check_backfill holds the cursor, counts, unreached files and completion marker of the one-time
--    pass that reads the stored files without a length or of length 0 (music_app/services/audio_read_check_backfill.py). It runs after start-up.
-- 2. An empty file no longer lists what its missing tags would say, so the items of the albums and folders that hold
--    one are marked once and written again. This infers nothing from the data.
--
-- Rollback: drop the table.

create table if not exists library.audio_read_check_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  after_track_id bigint not null default 0,
  total bigint not null default 0 check (total >= 0),
  checked bigint not null default 0 check (checked >= 0),
  damaged bigint not null default 0 check (damaged >= 0),
  walked boolean not null default false,
  -- The files the walk could not reach, tried again at later starts: never more than the check allows.
  unreached_file_ids bigint[] not null default '{}' check (cardinality(unreached_file_ids) <= 1000),
  retries integer not null default 0 check (retries >= 0),
  started_at timestamptz not null default now(),
  completed_at timestamptz
);

revoke all on library.audio_read_check_backfill from public;

do $$
declare selected record;
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on library.audio_read_check_backfill to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.audio_read_check_backfill to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.audio_read_check_backfill to album_haven_migrator;
  end if;

  for selected in
    select distinct tracks.library_id, tracks.album_id
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    where files.file_size_bytes = 0 and files.scan_cache_stale is false
    order by 1, 2
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id);
  end loop;
  -- One without an album is listed with its folder's loose tracks.
  for selected in
    select distinct files.library_root_id, files.scan_physical_parent
    from library.local_track_files files
    where files.file_size_bytes = 0 and files.scan_cache_stale is false
      and nullif(files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null
    order by 1, 2
  loop
    perform library.mark_problematic_loose_group(selected.library_root_id, selected.scan_physical_parent);
  end loop;
end $$;
