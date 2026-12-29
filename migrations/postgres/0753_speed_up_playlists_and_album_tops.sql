-- depends on: 0752_playlists_and_album_tops.sql
-- Whole-library playlists open and import fast. No song, file or saved list is lost; a previewed file nobody
-- answered yet has to be chosen again.
-- Rollback: recreate app.playlist_import_items and local_track_files_basename_idx as 0752 has them, drop index if
--   exists library.local_track_files_playlist_idx and app.saved_list_items_lost_idx, and drop the two columns added here.

-- How long a playlist plays, kept as songs are added and removed: opening it never adds up its songs.
alter table app.saved_lists add column if not exists playing_seconds numeric not null default 0;

update app.saved_lists lists set playing_seconds = played.seconds
from (select items.list_id, coalesce(sum(tracks.duration_seconds), 0) as seconds
      from app.saved_list_items items join library.local_tracks tracks on tracks.id = items.track_id
      group by items.list_id) played
where played.list_id = lists.id and lists.kind = 'playlist';

-- Opening a list looks for the entries whose song's row is gone: these few, never the whole list.
create index if not exists saved_list_items_lost_idx on app.saved_list_items (list_id) where track_id is null;

-- A read file waits as one row: its songs in their order.
drop table if exists app.playlist_import_items;
delete from app.playlist_imports;
alter table app.playlist_imports add column if not exists track_ids bigint[] not null default '{}';

-- The file name finds a playlist's songs from the index alone: the table's rows are wide.
create index if not exists local_track_files_playlist_idx
  on library.local_track_files ((lower(btrim(regexp_replace(coalesce(private_path, ''), '^.*[\\/]', '')))))
  include (track_id, private_path)
  where scan_cache_stale is false;

drop index if exists library.local_track_files_basename_idx;
