-- Additive: the keyed duplicate read finds one release copied under two album artists (owner, 2026-12-06:
-- ДДТ's album with Юрий Шевчук on every track, and Юрий Шевчук's own copy) by looking up the files whose
-- track artist is the requested album artist, with the same title and year. 0093's index keys the album
-- artist; this one keys the track artist with the same identity helpers and predicate, so both directions stay
-- index lookups, never a table sweep. It records no user choice and changes no rows; rollback leaves it unused.
create index if not exists local_track_files_active_track_artist_duplicate_identity_idx
  on library.local_track_files (
    library.duplicate_identity_text(scan_file_artist),
    library.duplicate_identity_text(scan_file_album),
    library.duplicate_identity_year(scan_file_year)
  )
  include (track_id)
  where scan_cache_stale is false
    and scan_file_entry_is_object is true;
