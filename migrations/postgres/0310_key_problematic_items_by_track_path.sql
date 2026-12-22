-- 0310_key_problematic_items_by_track_path.sql
-- depends on: 0188_create_problematic_files_index.sql, 0295_keep_loose_track_rows.sql
-- Additive. Loose Tracks marks a track with the Problematic Files "!" only when an indexed item lists the
-- track's path, read per path through this index (never the whole list). The Loose Tracks store build keeps
-- its progress on its state row, so the page can say how far the one-time build has come. Rollback leaves
-- the index and the columns unused.

create index if not exists problematic_index_items_track_paths_idx
  on library.problematic_index_items using gin ((item -> 'track_paths'));

-- progress_after, build_started_at and build_horizon let a build a restart stopped continue after its last
-- committed batch, with its first start's horizon and start time, instead of reading the library again.
alter table library.non_album_track_store_state
  add column if not exists progress_done bigint,
  add column if not exists progress_total bigint,
  add column if not exists progress_after bigint,
  add column if not exists build_started_at timestamptz,
  add column if not exists build_horizon text;

-- The one-time Loose Tracks build finds its candidate tracks through the loader's eligibility branches. Each has
-- an index: 0045 (stored album), 0294 (membership problems) and this one, the scanned-exception branch with the
-- loader's exact predicate (0067's leaves out Custom Collection, so it cannot serve it).
create index if not exists local_track_files_active_scanned_loose_exception_idx
  on library.local_track_files (track_id)
  where scan_cache_stale is false
    and lower(btrim(coalesce(metadata #>> '{scan_cache,file_entry,exception_type}', '')))
      in ('interview', 'non-album rarity', 'non album rarity', 'custom collection');

-- The tables' grants (0188, 0295) cover the new index and columns.
