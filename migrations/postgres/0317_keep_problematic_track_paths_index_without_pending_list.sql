-- 0317_keep_problematic_track_paths_index_without_pending_list.sql
-- depends on: 0310_key_problematic_items_by_track_path.sql
-- Additive. Loose Tracks reads each listed track's Problematic Files entry through 0310's GIN index, one
-- lookup per path. With GIN fast update, entries written since the last vacuum wait in the index's pending
-- list, which every lookup scans whole: right after the Problematic Files index was rebuilt, a library-wide
-- page of 926 loose tracks spent seconds there. Entries now go straight into the index, and the pending list
-- left by earlier writes is flushed once here. It changes no rows. Rollback can leave the setting.

alter index library.problematic_index_items_track_paths_idx set (fastupdate = off);
select gin_clean_pending_list('library.problematic_index_items_track_paths_idx'::regclass);
