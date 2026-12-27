-- depends on: 0769_add_replaced_files_for_the_recycle_bin.sql
-- MusicBrainz Delivery 2: the Edits Queue's search box.
--
-- Each queue row keeps the text it is found by: its album's artist and title, its song and its values before and
-- after, in the search key the app compares by (case, Latin accents, punctuation and spacing ignored), one name per
-- line. A finished split or conversion keeps its row's text. A trigram index on that text answers a search without
-- reading the queue.
--
-- The comparison writes the text with an album's rows (rules version 16). The albums that have rows now are marked
-- once, as one run per library (0456), so the Edits Queue shows how far their texts are; until an album is compared
-- again a search does not find its rows. Only albums in the queue are marked. Data only beyond the two columns and
-- indexes: marks and run rows are inserted; no correction row, decision or tag is changed here.

alter table library.local_album_musicbrainz_correction_rows
  add column if not exists search_text text;

alter table library.replaced_file_changes
  add column if not exists search_text text;

do $migration$
declare
  trigram_schema name;
  library bigint;
  run bigint;
  marked bigint;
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

  for library in
    select libraries.id from library.libraries
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = libraries.id and earlier.reason = 'rules-16')
    order by libraries.id
  loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'rules-16') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select albums.id, run
    from library.local_album_musicbrainz_corrections stored
    join library.local_albums albums
      on albums.library_id = stored.library_id and albums.album_key = stored.album_key
    where stored.library_id = library and stored.correction_count > 0;
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$migration$;
