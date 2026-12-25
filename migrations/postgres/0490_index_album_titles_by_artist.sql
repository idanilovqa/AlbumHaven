-- 0490_index_album_titles_by_artist.sql
-- Additive only. A structural save asks, twice per save, whether an album of the same artist with the saved
-- title already exists (scan_cache_persistence._ordered_cover_structural_identity_conflict_sql, for the source
-- album's artist and for the destination artist). The read keeps library_id out of its index conditions, so that
-- an unanalysed planner cannot walk a library_id-prefixed index; local_albums_semantic_identity_key therefore does
-- not serve it, and it read every album of the artist from the artist_id index: four rows per album of the artist
-- in each check. This index answers the same two predicates by key. Albums without an artist have
-- local_albums_artistless_title_idx for the matching lookup.
--
-- Records no user choice and changes no rows. A large database may prebuild the same index name concurrently, in
-- autocommit, before applying this migration. Rollback: drop the index; the read is then correct again, just
-- unindexed.

create index if not exists local_albums_artist_title_idx
  on library.local_albums (artist_id, lower(btrim(title)))
  where artist_id is not null;
