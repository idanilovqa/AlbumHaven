-- Additive: the startup credit repair finds the active files whose stored text may hold lost or mis-decoded
-- characters ("??" written for non-Latin text in a Latin-1 tag) by this partial index, never by a table sweep.
-- On a 163k-file library it holds about a hundred rows. It records no user choice; rollback leaves it unused.
create index if not exists local_track_files_lost_text_candidate_idx
  on library.local_track_files (id)
  where scan_cache_stale is false and scan_file_text_mojibake_candidate is true;
