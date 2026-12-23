-- 0378_index_casefold_sensitive_track_files.sql
-- Additive only. On PostgreSQL 17, duplicate_identity_text folds with lower(), not casefold(), so the duplicate
-- candidate read (library_browse_postgres._duplicate_candidate_album_ids_for_keys_sql, pg17_casefold_files) also
-- takes the files whose album or album-artist text holds a character the two treat differently. That regex
-- matched no index, so on 17 every album-details or Edit Tags folder read walked every track file of the library
-- (audit 2026-12-09, BI-20 contracts). This partial index holds only those files, and its predicate is the read's
-- filter verbatim (the class is _CASEFOLD_SENSITIVE_CLASS; test_postgres_migrations keeps the two equal), so the
-- read scans only them. On PostgreSQL 18 the read never takes that arm, and the index holds the same few rows.
-- Delete this index with the PostgreSQL 17 arm (P9-CI-024).
--
-- Changes no rows. A large database may prebuild the same index name concurrently, in autocommit, before
-- applying this migration. Rollback: drop the index; the read is then correct again, just unindexed on 17.

create index if not exists local_track_files_casefold_sensitive_idx
on library.local_track_files (track_id)
where scan_cache_stale is false
  and scan_file_entry_is_object is true
  and (scan_file_album ~ '[µßŉſǰͅΐΣΰςϐ-ϑϕ-ϖϰ-ϱϵևᎠ-Ᏽᏸ-ᏽᲀ-ᲈẖ-ẛẞὐὒὔὖᾀ-ᾯᾲ-ᾴᾶ-ᾷᾼιῂ-ῄῆ-ῇῌῒ-ΐῖ-ῗῢ-ῤῦ-ῧῲ-ῴῶ-ῷῼꭰ-ꮿﬀ-ﬆﬓ-ﬗ]'
       or scan_file_album_artist ~ '[µßŉſǰͅΐΣΰςϐ-ϑϕ-ϖϰ-ϱϵևᎠ-Ᏽᏸ-ᏽᲀ-ᲈẖ-ẛẞὐὒὔὖᾀ-ᾯᾲ-ᾴᾶ-ᾷᾼιῂ-ῄῆ-ῇῌῒ-ΐῖ-ῗῢ-ῤῦ-ῧῲ-ῴῶ-ῷῼꭰ-ꮿﬀ-ﬆﬓ-ﬗ]');
