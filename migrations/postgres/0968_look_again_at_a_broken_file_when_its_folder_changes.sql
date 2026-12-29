-- depends on: 0188_create_problematic_files_index.sql, 0294_mark_loose_groups_for_problematic_index.sql,
--   0954_list_damaged_audio_files_in_problematic_files.sql
-- Problematic Files marks a broken file (0 bytes, or no sound found in it, 0954) "Duplicate files" too when a good file
-- of the same song lies beside it. The good file belongs to an album of its own, whose change marks only that album,
-- so the broken file's entry is marked here when a file of its folder comes, goes, moves, breaks or is mended.
--
-- 1. An index of the broken files alone, by root and folder: a handful of rows in a library.
-- 2. Once per statement, the folders of the rows whose place or state changed are looked up in that index. A tag save
--    changes neither and stops at the comparison; a folder without a broken file costs one empty lookup.
-- 3. Only a broken file whose name has a number in common with the changed file's is marked: no other can be its copy.
-- 4. Whether a folder holds several albums is said of each album in it. An album that arrives is marked itself, and its
--    evaluation tells the others; when an album's files leave a folder, one album still in it is marked in their place.
--    A loose song marks its folder (0294), whose evaluation takes one of its albums with it.
-- 5. The entries of the broken files there are now are marked once. Nothing is inferred from the data.
--
-- Rollback: drop the three triggers, the four functions and the index.

create index if not exists local_track_files_broken_folder_idx
on library.local_track_files (library_root_id, scan_physical_parent)
where scan_cache_stale is false
  and (file_size_bytes = 0 or jsonb_typeof(metadata #> '{scan_cache,file_entry,audio_read_problem}') = 'object');

-- The whole numbers in a file's name, without its ending and leading zeros. The track number the app reads from a name
-- (filename_evidence.parse_file_name) is always one of them.
create or replace function library.file_name_numbers(file_path text)
returns text[] language sql immutable parallel safe set search_path = pg_catalog as $$
  select array_remove(array(
    select distinct ltrim(found[1], '0')
    from regexp_matches(regexp_replace(regexp_replace(file_path, '^.*[\\/]', ''), '\.[^.]*$', ''), '[0-9]+', 'g') found), '')
$$;
revoke all on function library.file_name_numbers(text) from public;

-- Marks the entries a changed file can matter to: each other broken file in its folder whose name has a number in
-- common with it, the album's, or the folder's own for a file listed with the loose tracks. A broken file's own change
-- marks its entry as every file's does. Without paths, every broken file of the folders.
-- Each folder asks the index by its key, and each broken file its song ("offset 0"): joined as tables, the planner may
-- read every broken file of the library instead. The changed names are read only where a folder has a broken file.
create or replace function library.mark_broken_files_of_folders(root_ids bigint[], folders text[], file_paths text[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  for selected in
    with broken as materialized (
      select changed.root_id, changed.folder, found.track_id, found.private_path, found.is_loose,
        library.file_name_numbers(found.private_path) as numbers
      from (select distinct given.root_id, given.folder from unnest(root_ids, folders) given(root_id, folder)) changed
      cross join lateral (
        select files.track_id, files.private_path,
          nullif(files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null as is_loose
        from library.local_track_files files
        where files.library_root_id = changed.root_id and files.scan_physical_parent = changed.folder
          and files.scan_cache_stale is false
          and (files.file_size_bytes = 0
            or jsonb_typeof(files.metadata #> '{scan_cache,file_entry,audio_read_problem}') = 'object')
        offset 0) found
    ), named as materialized (
      select given.root_id, given.folder, given.path, number
      from unnest(root_ids, folders, file_paths) given(root_id, folder, path)
      cross join lateral unnest(library.file_name_numbers(given.path)) number
      where exists (select 1 from broken)
    )
    select distinct songs.library_id, songs.album_id, broken.root_id, broken.folder
    from broken
    cross join lateral (
      select tracks.library_id, tracks.album_id from library.local_tracks tracks
      where tracks.id = broken.track_id offset 0) songs
    where (songs.album_id is not null or broken.is_loose)
      and (file_paths is null or exists (
        select 1 from named
        where named.root_id = broken.root_id and named.folder = broken.folder
          and named.path <> broken.private_path and named.number = any(broken.numbers)))
    order by 1, 2, 3, 4
  loop
    if selected.album_id is null then
      perform library.mark_problematic_loose_group(selected.root_id, selected.folder);
    else
      perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id);
    end if;
  end loop;
end $$;
revoke all on function library.mark_broken_files_of_folders(bigint[], text[], text[]) from public;

-- Marks one album of each folder: evaluating it finds the others whose entries the folder's change concerns. The folder's
-- files are read by its index key (0088's expression) up to the first one of an album: loose songs may lie before it.
create or replace function library.mark_an_album_of_folders(root_ids bigint[], folders text[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  for selected in
    select distinct found.library_id, found.album_id
    from (select distinct given.root_id, given.folder from unnest(root_ids, folders) given(root_id, folder)) changed
    cross join lateral (
      select songs.library_id, songs.album_id
      from (
        select files.track_id from library.local_track_files files
        where files.library_root_id = changed.root_id and files.scan_cache_stale is false
          and regexp_replace(case when library.local_path_style(files.private_path) = 'windows'
            then replace(library.local_path_key(files.private_path), chr(92), '/')
            else library.local_path_key(files.private_path) end, '/[^/]*$', '') = changed.folder
        offset 0) files
      cross join lateral (
        select tracks.library_id, tracks.album_id from library.local_tracks tracks
        where tracks.id = files.track_id offset 0) songs
      where songs.album_id is not null
      limit 1) found
    order by 1, 2
  loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
end $$;
revoke all on function library.mark_an_album_of_folders(bigint[], text[]) from public;

create or replace function library.mark_broken_file_companions()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  root_ids bigint[];
  folders text[];
  file_paths text[];
  left_root_ids bigint[];
  left_folders text[];
begin
  if tg_op = 'INSERT' then
    select array_agg(library_root_id), array_agg(scan_physical_parent), array_agg(private_path)
      into root_ids, folders, file_paths
    from companion_new_files where scan_cache_stale is false;
  elsif tg_op = 'DELETE' then
    select array_agg(library_root_id), array_agg(scan_physical_parent), array_agg(private_path)
      into root_ids, folders, file_paths
    from companion_old_files where scan_cache_stale is false;
    select array_agg(library_root_id), array_agg(scan_physical_parent) into left_root_ids, left_folders
    from companion_old_files where scan_cache_stale is false
      and nullif(metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is null;
  else
    with moved as (
      select o.library_root_id as old_root, o.scan_physical_parent as old_folder, o.private_path as old_path,
        o.scan_cache_stale as old_stale,
        nullif(o.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is null as of_an_album,
        n.library_root_id as new_root, n.scan_physical_parent as new_folder,
        n.private_path as new_path, n.scan_cache_stale as new_stale
      from companion_old_files o join companion_new_files n using (id)
      where (o.library_root_id, o.private_path, o.scan_cache_stale, o.file_size_bytes = 0)
              is distinct from (n.library_root_id, n.private_path, n.scan_cache_stale, n.file_size_bytes = 0)
         or o.metadata #> '{scan_cache,file_entry,audio_read_problem}'
              is distinct from n.metadata #> '{scan_cache,file_entry,audio_read_problem}'
    )
    select array_agg(changed.root_id), array_agg(changed.folder), array_agg(changed.path),
        array_agg(changed.root_id) filter (where changed.has_left),
        array_agg(changed.folder) filter (where changed.has_left)
      into root_ids, folders, file_paths, left_root_ids, left_folders
    from (select old_root as root_id, old_folder as folder, old_path as path,
            of_an_album and (new_stale is not false
              or (old_root, old_folder) is distinct from (new_root, new_folder)) as has_left
          from moved where old_stale is false
          union select new_root, new_folder, new_path, false from moved where new_stale is false) changed;
  end if;
  if root_ids is not null then perform library.mark_broken_files_of_folders(root_ids, folders, file_paths); end if;
  if left_root_ids is not null then perform library.mark_an_album_of_folders(left_root_ids, left_folders); end if;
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

select library.mark_broken_files_of_folders(array_agg(broken.library_root_id), array_agg(broken.scan_physical_parent), null)
from (select distinct library_root_id, scan_physical_parent from library.local_track_files
      where scan_cache_stale is false
        and (file_size_bytes = 0
          or jsonb_typeof(metadata #> '{scan_cache,file_entry,audio_read_problem}') = 'object')) broken;
