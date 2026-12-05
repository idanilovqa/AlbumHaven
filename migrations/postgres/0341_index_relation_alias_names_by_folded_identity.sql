-- 0341_index_relation_alias_names_by_folded_identity.sql
-- Search latency (owner, 2026-12-04, "as for aleas by key - do it now"): a search reads the artist aliases it
-- needs by key instead of loading the library's whole alias map (about 19k names on the owner's library):
--   * the aliases whose folded name contains the query, through a trigram index;
--   * the aliases of the artist names in its result rows, through an equality index.
-- Both index the folded identity of the alias and canonical names of the relation projection: whitespace runs
-- collapsed, then library.fold_search_accents (0117b/0124), the folding the search matcher applies to them.
-- The matcher in the application keeps the final say over these candidates.
--
-- No backfill: the indexes build from the existing rows, and the projection writers keep them current per row.
-- Rollback:
--   drop index if exists library.local_relation_alias_names_folded_trgm_idx;
--   drop index if exists library.local_relation_alias_names_folded_idx;

do $indexes$
declare
  trigram_schema text;
begin
  select namespace.nspname into trigram_schema
  from pg_catalog.pg_extension extension
  join pg_catalog.pg_namespace namespace on namespace.oid = extension.extnamespace
  where extension.extname = 'pg_trgm';

  if trigram_schema is null then
    raise exception 'Extension pg_trgm is not installed.';
  end if;

  execute pg_catalog.format(
    'create index if not exists local_relation_alias_names_folded_trgm_idx '
    'on library.local_relation_projection_entries using gin ('
    'library.fold_search_accents(pg_catalog.regexp_replace(entry_key, ''\s+'', '' '', ''g'')) %I.gin_trgm_ops) '
    'where section in (''alias_to_canonical'', ''canonical_to_aliases'')',
    trigram_schema
  );
end
$indexes$;

create index if not exists local_relation_alias_names_folded_idx
  on library.local_relation_projection_entries (
    library_id,
    section,
    library.fold_search_accents(pg_catalog.regexp_replace(entry_key, '\s+', ' ', 'g'))
  )
  where section in ('alias_to_canonical', 'canonical_to_aliases');
