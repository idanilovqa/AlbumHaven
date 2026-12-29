-- depends on: 0111_add_relation_projection_compatibility.sql
-- 0491_keep_relation_indexes_without_pending_lists.sql
-- Additive. A relation publication finds the albums and entries that hold a name or a connection key through
-- the array GIN indexes of 0108 and 0111, one lookup per value, and rewrites the rows of the albums it
-- publishes. With GIN fast update, entries written since the last vacuum wait in each index's pending list,
-- which every lookup scans whole: a journal replay of 250 albums a batch read more index blocks with every
-- batch until autovacuum emptied the lists, and its batches went from under 2 s to 10 s. Entries now go
-- straight into these eight indexes, and the pending lists left by earlier writes are flushed once here, as
-- 0317 did for the Problematic Files index. The ninth GIN index of these tables, 0341's trigram index
-- local_relation_alias_names_folded_trgm_idx, keeps its pending list: no lookup of a publication goes through
-- it, the replay's batches stay level with it, and with it off as well the writes of one album's publication
-- touch 266 buffers instead of 192 (174 before this migration). It changes no rows. Each ALTER INDEX holds
-- an ACCESS EXCLUSIVE lock on its index until this migration commits, so a statement that plans a read of
-- its table waits that long; other tables are not locked. A pending list is at most gin_pending_list_limit
-- (4 MB by default): with the facts of 15,000 albums and 20,000 entries a table all waiting in the lists,
-- the eight flushes took 1.2 s on PostgreSQL 18. Rollback can leave the setting.

alter index library.local_relation_connections_idx set (fastupdate = off);
alter index library.local_relation_low_value_idx set (fastupdate = off);
alter index library.local_relation_entry_artists_idx set (fastupdate = off);
alter index library.local_relation_entry_connections_idx set (fastupdate = off);
alter index library.local_relation_entry_low_values_idx set (fastupdate = off);
alter index library.local_relation_compatibility_entries_artist_names_idx set (fastupdate = off);
alter index library.local_relation_compatibility_entries_connection_keys_idx set (fastupdate = off);
alter index library.local_relation_compatibility_entries_low_value_keys_idx set (fastupdate = off);

select gin_clean_pending_list('library.local_relation_connections_idx'::regclass);
select gin_clean_pending_list('library.local_relation_low_value_idx'::regclass);
select gin_clean_pending_list('library.local_relation_entry_artists_idx'::regclass);
select gin_clean_pending_list('library.local_relation_entry_connections_idx'::regclass);
select gin_clean_pending_list('library.local_relation_entry_low_values_idx'::regclass);
select gin_clean_pending_list('library.local_relation_compatibility_entries_artist_names_idx'::regclass);
select gin_clean_pending_list('library.local_relation_compatibility_entries_connection_keys_idx'::regclass);
select gin_clean_pending_list('library.local_relation_compatibility_entries_low_value_keys_idx'::regclass);
