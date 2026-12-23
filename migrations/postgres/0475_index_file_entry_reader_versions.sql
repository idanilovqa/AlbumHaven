-- 0475_index_file_entry_reader_versions.sql
-- Additive: the startup metadata repair check asks whether any active file entry needs its file read (a reader
-- version before the oldest read-free one or after the running reader's, no usable version, or a current entry
-- without the keys a current reader writes). It answered by reading every file row when the answer is "no",
-- the normal case. These two immutable functions name the stored version and those keys, and one partial index
-- holds them, so the check answers with four probes of the index: the lowest and highest version, the entries
-- without one, and the current entries missing keys. The thresholds stay in the query; the index never changes
-- with the reader. It records no user choice; rollback leaves it unused.
create or replace function library.file_entry_reader_version(metadata jsonb)
returns integer
language sql
immutable
parallel safe
as $$
  select case
    when jsonb_typeof(metadata #> '{scan_cache,file_entry,metadata_schema_version}') = 'number'
     and (metadata #>> '{scan_cache,file_entry,metadata_schema_version}') ~ '^[0-9]{1,9}$'
    then (metadata #>> '{scan_cache,file_entry,metadata_schema_version}')::integer
  end
$$;

create or replace function library.file_entry_has_reader_keys(metadata jsonb)
returns boolean
language sql
immutable
parallel safe
as $$
  select coalesce((metadata #> '{scan_cache,file_entry}') ?& array['release_date', 'compilation_tag'], false)
$$;

create index if not exists local_track_files_reader_state_idx
  on library.local_track_files (library.file_entry_reader_version(metadata), library.file_entry_has_reader_keys(metadata))
  where scan_cache_stale is false
    and scan_file_entry_is_object is true
    and metadata #> '{scan_cache,file_entry}' ? 'path';
