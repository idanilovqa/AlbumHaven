-- 0318_index_loose_track_rows_for_search.sql
-- A search answer says whether any loose track matches, from an indexed lookup instead of reading the
-- whole Loose Tracks store. Each row keeps the text the loose-track search matcher tests, as the
-- application normalizes it: search_folded holds its files' artist names folded like an artist search
-- (accents folded), search_plain its other searched values lowercased, one value per line. The build and
-- the mark drain write them; the store's builder version change rewrites every row once at the next start.

alter table library.non_album_track_rows
  add column if not exists search_folded text not null default '',
  add column if not exists search_plain text not null default '';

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
    'create index if not exists non_album_track_rows_search_folded_trgm '
    'on library.non_album_track_rows using gin (search_folded %I.gin_trgm_ops)',
    trigram_schema
  );
  execute pg_catalog.format(
    'create index if not exists non_album_track_rows_search_plain_trgm '
    'on library.non_album_track_rows using gin (search_plain %I.gin_trgm_ops)',
    trigram_schema
  );
end
$indexes$;

-- The table's grants (0295) cover the new columns.
