-- 0314_index_auto_removal_touch_lookups.sql
-- A New Arrivals album whose files were all deleted is removed automatically only when nothing user-owned
-- refers to it (missing_album_auto_removal.py, owner decision 2026-11-08). That check runs inside the scan's
-- publication transaction, once per deleted file's track. Plays, play preferences, scrobbles and loves are
-- stored by track path (track_key) and often without a track id, and tag-edit intents name their files in
-- their change list, so these keyed indexes make each check a lookup instead of a table scan
-- (PR #159 review H3). Additive: no rows change and no user choice is recorded or inferred.
--
-- Existing large databases may prebuild the same exact indexes with CREATE INDEX CONCURRENTLY in autocommit
-- before applying this file; the `if not exists` forms then do nothing.

create index if not exists track_preferences_track_key_idx
  on app.track_preferences (track_key);

create index if not exists listen_history_track_key_idx
  on integration.listen_history (track_key);

create index if not exists pending_scrobbles_track_key_idx
  on integration.pending_scrobbles (track_key);

create index if not exists lastfm_loved_tracks_track_key_idx
  on integration.lastfm_loved_tracks (track_key);

create index if not exists saved_loop_orders_track_id_idx
  on app.saved_loop_orders (track_id);

-- Read as `changes @> [{"path": <file path>}]`: the files an intent edits, whatever its status.
create index if not exists tag_edit_intents_changes_path_idx
  on library.tag_edit_intents using gin (changes jsonb_path_ops);
