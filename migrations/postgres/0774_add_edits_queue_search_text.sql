-- depends on: 0769_add_replaced_files_for_the_recycle_bin.sql
-- MusicBrainz Delivery 2: the Edits Queue's search box.
--
-- Each queue row keeps the text it is found by: its album's artist and title, its song and its values before and
-- after, in the search key the app compares by (case, Latin accents, punctuation and spacing ignored), one name per
-- line. A finished split or conversion keeps its row's text. A trigram index on that text answers a search without
-- reading the queue.
--
-- The comparison writes the text with an album's rows. The rows stored before this take theirs from the app's
-- one-time fill, a batch at a time from their own stored values; the two small indexes of the rows without a text are
-- how it finds its next batch, and they empty as it goes. Columns and indexes only: no row is read or changed here.

alter table library.local_album_musicbrainz_correction_rows
  add column if not exists search_text text;

alter table library.replaced_file_changes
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
      create index if not exists local_album_musicbrainz_correction_rows_search_idx
        on library.local_album_musicbrainz_correction_rows
        using gin (search_text %I.gin_trgm_ops)
    $index$, trigram_schema);
  execute pg_catalog.format(
    $index$
      create index if not exists replaced_file_changes_search_idx
        on library.replaced_file_changes
        using gin (search_text %I.gin_trgm_ops)
    $index$, trigram_schema);

  create index if not exists local_album_musicbrainz_correction_rows_unsearched_idx
    on library.local_album_musicbrainz_correction_rows (library_id, album_key) where search_text is null;
  create index if not exists replaced_file_changes_unsearched_idx
    on library.replaced_file_changes (id) where search_text is null;
end
$migration$;
