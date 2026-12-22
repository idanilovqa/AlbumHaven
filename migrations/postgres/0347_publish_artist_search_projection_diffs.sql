-- 0347_publish_artist_search_projection_diffs.sql
-- U6.3b (owner decision 2026-12-04, "Only what changed"): a Full Rescan's relation publication writes only the
-- rows that differ. The app role cannot write either artist-search projection table (0084 revokes it; 0111
-- grants only execute), so these two security definer functions publish the full desired row set as a diff in
-- one statement each: they delete the library's rows whose key is no longer desired and write only the desired
-- rows whose canonical_artist_name or builder_version differ. Unchanged rows are filtered out before
-- `on conflict`, which would lock (and log) them even when an update `where` refuses them.
--
-- source_fingerprint and relations_last_built are not compared, so on an unchanged row they say when that row
-- was last written. Current readers take both from library.local_relation_compatibility_state (0111's
-- local_artist_search_projection_current view), and nothing reads the legacy table's per-row stamps.
--
-- Validation and bounds are 0084/0111's replace_* functions'. Additive: no rows change and no index is added
-- (every comparison is a primary-key lookup). Rollback: drop both functions; older builds call replace_*.

create or replace function library.publish_local_artist_search_projection_diff(
  projection_rows jsonb,
  projection_builder_version text,
  projection_source_fingerprint text,
  projection_relations_last_built double precision
)
returns integer
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
  selected_library_id bigint;
  changed_row_count integer := 0;
begin
  if jsonb_typeof(projection_rows) is distinct from 'array' then
    raise exception 'projection_rows must be a JSON array';
  end if;
  if jsonb_array_length(projection_rows) > 100000 then
    raise exception 'projection_rows exceeds the bounded row limit';
  end if;
  if pg_column_size(projection_rows) > 67108864 then
    raise exception 'projection_rows exceeds the bounded byte limit';
  end if;
  if btrim(coalesce(projection_builder_version, '')) = ''
     or btrim(coalesce(projection_source_fingerprint, '')) = ''
     or projection_relations_last_built is null then
    raise exception 'projection publication metadata is required';
  end if;
  if octet_length(projection_builder_version) > 128 then
    raise exception 'projection builder version exceeds the bounded byte limit';
  end if;
  if projection_source_fingerprint !~ '^[0-9a-f]{64}$' then
    raise exception 'projection source fingerprint must be a lowercase SHA-256 digest';
  end if;
  if projection_relations_last_built in (
    'NaN'::double precision,
    'Infinity'::double precision,
    '-Infinity'::double precision
  ) then
    raise exception 'projection relations timestamp must be finite';
  end if;
  if exists (
    select 1
    from jsonb_to_recordset(projection_rows) as rows(normalized_artist_key text, canonical_artist_name text)
    where btrim(coalesce(rows.normalized_artist_key, '')) = ''
       or btrim(coalesce(rows.canonical_artist_name, '')) = ''
       or octet_length(rows.normalized_artist_key) > 1024
       or octet_length(rows.canonical_artist_name) > 4096
  ) then
    raise exception 'projection rows contain invalid or oversized artist values';
  end if;
  if exists (
    select rows.normalized_artist_key
    from jsonb_to_recordset(projection_rows) as rows(normalized_artist_key text, canonical_artist_name text)
    group by rows.normalized_artist_key
    having count(*) > 1
  ) then
    raise exception 'projection rows contain duplicate normalized keys';
  end if;

  select libraries.id
  into strict selected_library_id
  from app.bootstrap_owners
  join library.libraries
    on library.libraries.owner_account_id = app.bootstrap_owners.account_id
   and library.libraries.name = 'Local Library'
   and library.libraries.library_kind = 'local'
  where app.bootstrap_owners.owner_key = 'local-bootstrap-owner';

  with desired as (
    select * from jsonb_to_recordset(projection_rows) as rows(normalized_artist_key text, canonical_artist_name text)
  ),
  removed as (
    delete from library.local_artist_search_projection as stored
    where stored.library_id = selected_library_id
      and not exists (select 1 from desired where desired.normalized_artist_key = stored.normalized_artist_key)
    returning 1
  ),
  written as (
    insert into library.local_artist_search_projection (
      library_id, normalized_artist_key, canonical_artist_name, builder_version, source_fingerprint,
      relations_last_built
    )
    select selected_library_id, desired.normalized_artist_key, desired.canonical_artist_name,
      projection_builder_version, projection_source_fingerprint, projection_relations_last_built
    from desired
    where not exists (
      select 1 from library.local_artist_search_projection as stored
      where stored.library_id = selected_library_id
        and stored.normalized_artist_key = desired.normalized_artist_key
        and stored.canonical_artist_name = desired.canonical_artist_name
        and stored.builder_version = projection_builder_version
    )
    on conflict (library_id, normalized_artist_key) do update
    set canonical_artist_name = excluded.canonical_artist_name,
        builder_version = excluded.builder_version,
        source_fingerprint = excluded.source_fingerprint,
        relations_last_built = excluded.relations_last_built
    returning 1
  )
  select (select count(*) from removed) + (select count(*) from written) into changed_row_count;
  return changed_row_count;
end;
$$;

create or replace function library.publish_local_artist_search_projection_diff_current(
  projection_rows jsonb,
  projection_builder_version text,
  projection_source_fingerprint text,
  projection_relations_last_built double precision
)
returns integer
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
  selected_library_id bigint;
  changed_row_count integer := 0;
begin
  if jsonb_typeof(projection_rows) is distinct from 'array' then
    raise exception 'projection_rows must be a JSON array';
  end if;
  if jsonb_array_length(projection_rows) > 100000 then
    raise exception 'projection_rows exceeds the bounded row limit';
  end if;
  if pg_column_size(projection_rows) > 67108864 then
    raise exception 'projection_rows exceeds the bounded byte limit';
  end if;
  if btrim(coalesce(projection_builder_version, '')) = ''
     or btrim(coalesce(projection_source_fingerprint, '')) = ''
     or projection_relations_last_built is null then
    raise exception 'projection publication metadata is required';
  end if;
  if octet_length(projection_builder_version) > 128 then
    raise exception 'projection builder version exceeds the bounded byte limit';
  end if;
  if projection_source_fingerprint !~ '^[0-9a-f]{64}$' then
    raise exception 'projection source fingerprint must be a lowercase SHA-256 digest';
  end if;
  if projection_relations_last_built in (
    'NaN'::double precision,
    'Infinity'::double precision,
    '-Infinity'::double precision
  ) then
    raise exception 'projection relations timestamp must be finite';
  end if;
  if exists (
    select 1
    from jsonb_to_recordset(projection_rows) as rows(normalized_artist_key text, canonical_artist_name text)
    where btrim(coalesce(rows.normalized_artist_key, '')) = ''
       or btrim(coalesce(rows.canonical_artist_name, '')) = ''
       or octet_length(rows.normalized_artist_key) > 1024
       or octet_length(rows.canonical_artist_name) > 4096
  ) then
    raise exception 'projection rows contain invalid or oversized artist values';
  end if;
  if exists (
    select rows.normalized_artist_key
    from jsonb_to_recordset(projection_rows) as rows(normalized_artist_key text, canonical_artist_name text)
    group by rows.normalized_artist_key
    having count(*) > 1
  ) then
    raise exception 'projection rows contain duplicate normalized keys';
  end if;

  select libraries.id
  into strict selected_library_id
  from app.bootstrap_owners
  join library.libraries
    on library.libraries.owner_account_id = app.bootstrap_owners.account_id
   and library.libraries.name = 'Local Library'
   and library.libraries.library_kind = 'local'
  where app.bootstrap_owners.owner_key = 'local-bootstrap-owner';

  with desired as (
    select * from jsonb_to_recordset(projection_rows) as rows(normalized_artist_key text, canonical_artist_name text)
  ),
  removed as (
    delete from library.local_artist_search_projection_current_entries as stored
    where stored.library_id = selected_library_id
      and not exists (select 1 from desired where desired.normalized_artist_key = stored.normalized_artist_key)
    returning 1
  ),
  written as (
    insert into library.local_artist_search_projection_current_entries (
      library_id, normalized_artist_key, canonical_artist_name, builder_version, source_fingerprint,
      relations_last_built
    )
    select selected_library_id, desired.normalized_artist_key, desired.canonical_artist_name,
      projection_builder_version, projection_source_fingerprint, projection_relations_last_built
    from desired
    where not exists (
      select 1 from library.local_artist_search_projection_current_entries as stored
      where stored.library_id = selected_library_id
        and stored.normalized_artist_key = desired.normalized_artist_key
        and stored.canonical_artist_name = desired.canonical_artist_name
        and stored.builder_version = projection_builder_version
    )
    on conflict (library_id, normalized_artist_key) do update
    set canonical_artist_name = excluded.canonical_artist_name,
        builder_version = excluded.builder_version,
        source_fingerprint = excluded.source_fingerprint,
        relations_last_built = excluded.relations_last_built
    returning 1
  )
  select (select count(*) from removed) + (select count(*) from written) into changed_row_count;
  return changed_row_count;
end;
$$;

-- The per-row stamps now mean "last written" (see the header); the view's stamps are the publication's.
comment on column library.local_artist_search_projection.source_fingerprint is
  'Source fingerprint of the publication that last wrote this row (U6.3b: unchanged rows are not rewritten).';
comment on column library.local_artist_search_projection.relations_last_built is
  'relations_last_built of the publication that last wrote this row (U6.3b: unchanged rows are not rewritten).';
comment on column library.local_artist_search_projection_current_entries.source_fingerprint is
  'Source fingerprint of the publication that last wrote this row (U6.3b); readers use the view''s, from local_relation_compatibility_state.';
comment on column library.local_artist_search_projection_current_entries.relations_last_built is
  'relations_last_built of the publication that last wrote this row (U6.3b); readers use the view''s, from local_relation_compatibility_state.';

revoke all on function library.publish_local_artist_search_projection_diff(jsonb, text, text, double precision),
  library.publish_local_artist_search_projection_diff_current(jsonb, text, text, double precision) from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.publish_local_artist_search_projection_diff(jsonb, text, text, double precision),
      library.publish_local_artist_search_projection_diff_current(jsonb, text, text, double precision)
      to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant execute on function library.publish_local_artist_search_projection_diff(jsonb, text, text, double precision),
      library.publish_local_artist_search_projection_diff_current(jsonb, text, text, double precision)
      to album_haven_migrator;
  end if;
end $$;
