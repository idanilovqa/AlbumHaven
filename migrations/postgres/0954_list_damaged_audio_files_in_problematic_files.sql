-- depends on: 0188_create_problematic_files_index.sql, 0294_mark_loose_groups_for_problematic_index.sql,
--   0321_mark_track_file_updates_per_statement.sql
-- Problematic Files lists "Damaged audio file": a file that opened, holds bytes, and in which no reader found audio.
--
-- 1. library.local_track_file_read_problems mirrors audio_read_problem of a file's scan entry, as 0116 does for text
--    corrections: a row per damaged file only, so the list never opens every file's stored entry. Triggers keep it.
-- 2. local_tracks_without_length_idx holds the tracks without a length, and library.audio_read_check_backfill the
--    cursor, counts and completion marker of the one-time pass that reads the stored files behind them
--    (music_app/services/audio_read_check_backfill.py). It runs after start-up, never here.
-- 3. An empty file no longer lists what its missing tags would say, so the albums that hold one are marked once and
--    their items written again. This infers nothing from the data.
--
-- Rollback: drop the two triggers, the two functions, both tables and the index.

-- jsonb-bound: per track file (its cause and one flag)
create table if not exists library.local_track_file_read_problems (
  track_file_id bigint primary key references library.local_track_files(id) on delete cascade,
  audio_read_problem jsonb not null check (jsonb_typeof(audio_read_problem) = 'object'),
  updated_at timestamptz not null default now()
);

create or replace function library.sync_local_track_file_read_problem()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  if jsonb_typeof(new.metadata #> '{scan_cache,file_entry,audio_read_problem}') = 'object' then
    insert into library.local_track_file_read_problems (track_file_id, audio_read_problem)
    values (new.id, new.metadata #> '{scan_cache,file_entry,audio_read_problem}')
    on conflict (track_file_id) do update
      set audio_read_problem = excluded.audio_read_problem, updated_at = now();
  end if;
  return null;
end $$;

create or replace function library.sync_track_file_read_problem_updates()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  with changed as materialized (
    select n.id, n.metadata #> '{scan_cache,file_entry,audio_read_problem}' as problem
    from read_problem_old_files o join read_problem_new_files n using (id)
    where o.metadata is distinct from n.metadata
      and (o.metadata #> '{scan_cache,file_entry,audio_read_problem}')
        is distinct from (n.metadata #> '{scan_cache,file_entry,audio_read_problem}')
  ), cleared as (
    delete from library.local_track_file_read_problems stored using changed
    where stored.track_file_id = changed.id and jsonb_typeof(changed.problem) is distinct from 'object'
  )
  insert into library.local_track_file_read_problems (track_file_id, audio_read_problem)
  select changed.id, changed.problem from changed where jsonb_typeof(changed.problem) = 'object'
  on conflict (track_file_id) do update
    set audio_read_problem = excluded.audio_read_problem, updated_at = now();
  return null;
end $$;

drop trigger if exists local_track_files_sync_read_problem on library.local_track_files;
create trigger local_track_files_sync_read_problem after insert on library.local_track_files
  for each row execute function library.sync_local_track_file_read_problem();
drop trigger if exists local_track_files_sync_read_problem_update on library.local_track_files;
create trigger local_track_files_sync_read_problem_update after update on library.local_track_files
  referencing old table as read_problem_old_files new table as read_problem_new_files
  for each statement execute function library.sync_track_file_read_problem_updates();

create index if not exists local_tracks_without_length_idx
  on library.local_tracks (library_id, id) where duration_seconds is null;

create table if not exists library.audio_read_check_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  after_track_id bigint not null default 0,
  total bigint not null default 0 check (total >= 0),
  checked bigint not null default 0 check (checked >= 0),
  damaged bigint not null default 0 check (damaged >= 0),
  unreachable bigint not null default 0 check (unreachable >= 0),
  started_at timestamptz not null default now(),
  completed_at timestamptz
);

revoke all on library.local_track_file_read_problems, library.audio_read_check_backfill from public;

do $$
declare selected record;
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.local_track_file_read_problems to album_haven_app;
    grant select, insert, update on library.audio_read_check_backfill to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_track_file_read_problems, library.audio_read_check_backfill
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_track_file_read_problems, library.audio_read_check_backfill
      to album_haven_migrator;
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
