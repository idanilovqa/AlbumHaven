-- 0959_index_albums_with_selected_covers.sql
-- Additive only. A save that changes a loose song's album or artist, or an exception on it, asks which albums hold an
-- ordered cover selection (scan_cache_persistence._ordered_cover_edit_updates_conflict_sql). No index served that
-- question, so it read every album of the library: 4,008 rows with 2,001 albums and 12,008 with 6,001. This index holds
-- only the albums the question is about; its condition is the statement's own, word for word, so the statement stays as
-- it is and the index serves it with and without statistics. Its one column is the library, which every album of a
-- library shares: the planner then expects the rows in table order.
--
-- Records no user choice and changes no rows. A large database may prebuild the same index name concurrently, in
-- autocommit, before applying this migration. Rollback: drop the index; the read is then correct again, just
-- unindexed.

create index if not exists local_albums_ordered_covers_idx
  on library.local_albums (library_id)
  where coalesce((jsonb_typeof(metadata) = 'object' and metadata ? 'selected_covers'), false);
