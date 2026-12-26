-- depends on: 0448_add_musicbrainz_release_folder_moves.sql
-- MusicBrainz Delivery 2: 0448 indexed library.local_file_folder_key(private_path) on every file row. After
-- inlining that is 0088's physical-parent expression, but on a full index, and PostgreSQL gathers statistics for an
-- index expression only on a full index: the folder key got statistics it never had, a dense folder made every
-- folder-equality join look large, and the targeted Problematic Files reads went from 0088's index and key lookups
-- to hash joins over a scan of every file and track.
--
-- 0448's index goes; its one reader by key, the local_folder_file_counts branch of
-- library.mark_musicbrainz_folder_albums, reads through 0088's index instead: the library's roots (a handful), then
-- the folder keys within each. It reads live files only, as 0088's index holds: a stale file is a missing one, so a
-- folder's count means nothing to its album until the file is back, and the file's return marks its album then:
-- the file row's update trigger now also fires when the file goes from stale to live. Only that way: a drive that
-- goes missing stales a whole root's files in one statement, and a stale file marks nothing.
--
-- Rollback: re-run 0448's function, its musicbrainz_folder_file_update trigger and its create index.

create or replace function library.mark_musicbrainz_folder_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'local_folder_file_counts' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select distinct tracks.album_id
    from library.library_roots roots
    join library.local_track_files files on files.library_root_id = roots.id
    join library.local_tracks tracks on tracks.id = files.track_id
    join library.local_albums albums on albums.id = tracks.album_id
    where roots.library_id = case when TG_OP = 'DELETE' then old.library_id else new.library_id end
      and files.scan_cache_stale is false
      and library.local_file_folder_key(files.private_path) in (
            case when TG_OP <> 'INSERT' then old.folder_key end, case when TG_OP <> 'DELETE' then new.folder_key end)
      and exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  else  -- local_track_files, one statement's rows (a scan writes many at once)
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select distinct tracks.album_id
    from library.local_tracks tracks
    join library.local_albums albums on albums.id = tracks.album_id
    where tracks.id in (select changed.track_id from folder_changed_files changed)
      and exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  end if;
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_folder_albums() from public;

drop trigger if exists musicbrainz_folder_file_update on library.local_track_files;
create trigger musicbrainz_folder_file_update
  after update of private_path, track_id, metadata on library.local_track_files
  for each row when ((old.private_path, old.track_id) is distinct from (new.private_path, new.track_id)
                     or (old.scan_cache_stale and not new.scan_cache_stale))
  execute function library.mark_musicbrainz_folder_file_update();

drop index if exists library.local_track_files_folder_key_idx;
