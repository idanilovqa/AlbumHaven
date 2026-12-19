-- 0380_count_custom_collection_name_statistics.sql
-- Additive only. The Custom Collections tree finds file-stored collection names through 0183's partial index. Without
-- statistics on that name the planner guessed nearly every file carries one and read them all; these
-- statistics show it how few do, so the tree reads the index at any library size.
create statistics if not exists library.local_track_files_custom_collection_name_stats
  on (coalesce(metadata #>> '{scan_cache,file_entry,custom_collection_name}', ''))
  from library.local_track_files;

-- Statistics now only for files already stored; an empty table is left unanalysed, as a fresh one is.
do $$
begin
  if exists (select 1 from library.local_track_files) then
    analyze library.local_track_files;
  end if;
end
$$;
