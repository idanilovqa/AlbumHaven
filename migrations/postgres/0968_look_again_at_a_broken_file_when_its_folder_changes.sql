-- depends on: 0188_create_problematic_files_index.sql, 0294_mark_loose_groups_for_problematic_index.sql,
--   0954_list_damaged_audio_files_in_problematic_files.sql
-- Problematic Files marks a broken file (0 bytes, or no sound found in it, 0954) "Duplicate files" too when a good file
-- of the same song lies beside it. The good file belongs to an album of its own, whose change marks only that album,
-- so the broken file's entry is marked here when a file of its folder comes, goes, moves, breaks or is mended.
--
-- 1. An index of the broken files alone, by root and folder: a handful of rows in a library.
-- 2. Once per statement, the folders of the rows whose place or state changed are looked up in that index. A tag save
--    changes neither and stops at the comparison; a folder without a broken file costs one empty lookup.
-- 3. The entries of the broken files there are now are marked once. Nothing is inferred from the data.
--
-- Rollback: drop the three triggers, the function and the index.

create index if not exists local_track_files_broken_folder_idx
on library.local_track_files (library_root_id, scan_physical_parent)
where scan_cache_stale is false
  and (file_size_bytes = 0 or jsonb_typeof(metadata #> '{scan_cache,file_entry,audio_read_problem}') = 'object');

-- Marks the entries of the broken files in these folders: the album's, or the folder's own for a file without one.
-- Each folder asks the index by its key, and each broken file its song ("offset 0"): joined as tables, the planner may
-- read every broken file of the library instead.
create or replace function library.mark_broken_files_of_folders(root_ids bigint[], folders text[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  for selected in
    select distinct tracks.library_id, tracks.album_id, changed.root_id as library_root_id,
      changed.folder as scan_physical_parent
    from unnest(root_ids, folders) changed(root_id, folder)
    cross join lateral (
      select files.track_id from library.local_track_files files
      where files.library_root_id = changed.root_id and files.scan_physical_parent = changed.folder
        and files.scan_cache_stale is false
        and (files.file_size_bytes = 0
          or jsonb_typeof(files.metadata #> '{scan_cache,file_entry,audio_read_problem}') = 'object')
      offset 0) broken
    cross join lateral (
      select named.library_id, named.album_id from library.local_tracks named
      where named.id = broken.track_id offset 0) tracks
    order by 1, 2, 3, 4
  loop
    if selected.album_id is null then
      perform library.mark_problematic_loose_group(selected.library_root_id, selected.scan_physical_parent);
    else
      perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id);
    end if;
  end loop;
end $$;
revoke all on function library.mark_broken_files_of_folders(bigint[], text[]) from public;

create or replace function library.mark_broken_file_companions()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  root_ids bigint[];
  folders text[];
begin
  if tg_op = 'INSERT' then
    select array_agg(changed.library_root_id), array_agg(changed.scan_physical_parent) into root_ids, folders
    from (select distinct library_root_id, scan_physical_parent from companion_new_files
          where scan_cache_stale is false) changed;
  elsif tg_op = 'DELETE' then
    select array_agg(changed.library_root_id), array_agg(changed.scan_physical_parent) into root_ids, folders
    from (select distinct library_root_id, scan_physical_parent from companion_old_files
          where scan_cache_stale is false) changed;
  else
    with moved as (
      select o.library_root_id as old_root, o.scan_physical_parent as old_folder, o.scan_cache_stale as old_stale,
        n.library_root_id as new_root, n.scan_physical_parent as new_folder, n.scan_cache_stale as new_stale
      from companion_old_files o join companion_new_files n using (id)
      where (o.library_root_id, o.private_path, o.scan_cache_stale, o.file_size_bytes = 0)
              is distinct from (n.library_root_id, n.private_path, n.scan_cache_stale, n.file_size_bytes = 0)
         or o.metadata #> '{scan_cache,file_entry,audio_read_problem}'
              is distinct from n.metadata #> '{scan_cache,file_entry,audio_read_problem}'
    )
    select array_agg(changed.root_id), array_agg(changed.folder) into root_ids, folders
    from (select old_root as root_id, old_folder as folder from moved where old_stale is false
          union select new_root, new_folder from moved where new_stale is false) changed;
  end if;
  if root_ids is not null then perform library.mark_broken_files_of_folders(root_ids, folders); end if;
  return null;
end $$;
revoke all on function library.mark_broken_file_companions() from public;

drop trigger if exists local_track_files_broken_companion_added on library.local_track_files;
create trigger local_track_files_broken_companion_added after insert on library.local_track_files
  referencing new table as companion_new_files
  for each statement execute function library.mark_broken_file_companions();
drop trigger if exists local_track_files_broken_companion_removed on library.local_track_files;
create trigger local_track_files_broken_companion_removed after delete on library.local_track_files
  referencing old table as companion_old_files
  for each statement execute function library.mark_broken_file_companions();
drop trigger if exists local_track_files_broken_companion_changed on library.local_track_files;
create trigger local_track_files_broken_companion_changed after update on library.local_track_files
  referencing old table as companion_old_files new table as companion_new_files
  for each statement execute function library.mark_broken_file_companions();

select library.mark_broken_files_of_folders(array_agg(broken.library_root_id), array_agg(broken.scan_physical_parent))
from (select distinct library_root_id, scan_physical_parent from library.local_track_files
      where scan_cache_stale is false
        and (file_size_bytes = 0
          or jsonb_typeof(metadata #> '{scan_cache,file_entry,audio_read_problem}') = 'object')) broken;
