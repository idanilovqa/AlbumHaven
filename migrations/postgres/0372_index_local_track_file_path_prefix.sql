-- 0372_index_local_track_file_path_prefix.sql
-- Additive only. A move or deleted-folder publication reads the files under one folder
-- (scan_cache_persistence._load_targeted_subtree_track_paths_sql). The path normalization in that read hid it
-- from every index, so each move read every track file of the library (audit 2026-12-09, H24). The read now
-- bounds the raw private_path to the folder's byte range in each separator spelling (`~>=~`, `~<~`), which this
-- pattern-ops index answers whatever the database collation; the exact starts_with test stays as the filter.
--
-- Changes no rows. A large database may prebuild the same index name concurrently, in autocommit, before
-- applying this migration. Rollback: drop the index; the read is then correct again, just unindexed.

create index if not exists local_track_files_private_path_prefix_idx
on library.local_track_files (private_path text_pattern_ops);
