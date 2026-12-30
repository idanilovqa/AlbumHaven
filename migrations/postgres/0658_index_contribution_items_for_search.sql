-- depends on: 0655_give_each_user_their_own_contributions.sql
-- depends on: 0124_index_accent_insensitive_artist_search.sql
-- MusicBrainz Delivery 8: the MusicBrainz editor's list is searched by title and artist. Each item keeps the text
-- the search tests, folded by library.fold_search_accents, the folding of the gallery's artist search: letter case
-- of every script by ICU, whatever the cluster's locale is, and Latin accents. The column is generated, so every
-- write of a row keeps it current, and adding it fills the existing rows of this one table in the same statement.
--
-- The trigram index is over the text's UTF-8 bytes in hex, not over the text: where the database's character type
-- is C, trigrams are cut from ASCII letters and digits only, so a Cyrillic title would have none and every search
-- for one would read the whole index. Hex digits are ASCII everywhere. A match found there can start in the middle
-- of a byte, so the read tests the text itself as well.

alter table library.musicbrainz_contribution_items
  add column if not exists search_text text
    generated always as (library.fold_search_accents(coalesce(title, '') || ' ' || coalesce(artist, ''))) stored;

create or replace function library.search_text_hex(value text)
returns text
language sql
immutable
parallel safe
strict
security invoker
set search_path = pg_catalog
as $function$
  select encode(convert_to(value, 'UTF8'), 'hex')
$function$;

revoke all on function library.search_text_hex(text) from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant execute on function library.search_text_hex(text) to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant execute on function library.search_text_hex(text) to album_haven_migrator;
  end if;
end
$privileges$;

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
    'create index if not exists musicbrainz_contribution_items_search_trgm '
    'on library.musicbrainz_contribution_items using gin (library.search_text_hex(search_text) %I.gin_trgm_ops)',
    trigram_schema
  );
end
$indexes$;

-- The table's grants (0650) cover the new column.
