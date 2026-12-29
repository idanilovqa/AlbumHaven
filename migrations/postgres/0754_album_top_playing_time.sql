-- depends on: 0753_speed_up_playlists_and_album_tops.sql
-- An Album Top plays as long as its albums do. Lists made before this kept the length of one song per album.
-- No list or entry changes; the length is only shown.
-- Rollback: none needed.
update app.saved_lists lists set playing_seconds = coalesce((
  select sum(songs.duration_seconds)
  from app.saved_list_items items
  join library.local_tracks entries on entries.id = items.track_id
  join library.local_tracks songs on songs.album_id = entries.album_id
  where items.list_id = lists.id), 0)
where lists.kind = 'album_top';
