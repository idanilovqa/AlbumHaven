-- depends on: 0774_add_edits_queue_search_text.sql
-- MusicBrainz Delivery 2: the Edits Queue's search also finds the waiting look ups.
--
-- A look up keeps the names it is found by, its artist's and, for an album's, its title, in the search key of 0774.
-- The app writes them as it queues one; those waiting now take theirs from 0774's one-time fill. The trigram index
-- holds the waiting look ups alone, as the queue's own index does (0194). No row is read or changed here.

alter table ops.musicbrainz_lookup_requests
  add column if not exists search_text text;

do $migration$
declare
  trigram_schema name;
begin
  select namespace.nspname into trigram_schema
  from pg_catalog.pg_extension as extension
  join pg_catalog.pg_namespace as namespace on namespace.oid = extension.extnamespace
  where extension.extname = 'pg_trgm';
  if trigram_schema is null then
    raise exception using errcode = '42704', message = 'Required extension pg_trgm is not installed.';
  end if;

  execute pg_catalog.format(
    $index$
      create index if not exists musicbrainz_lookup_requests_search_idx
        on ops.musicbrainz_lookup_requests
        using gin (search_text %I.gin_trgm_ops) where state = 'queued'
    $index$, trigram_schema);
end
$migration$;
