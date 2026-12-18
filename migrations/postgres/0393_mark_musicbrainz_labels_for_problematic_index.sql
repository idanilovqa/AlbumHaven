-- depends on: 0392_store_musicbrainz_corrections_to_write.sql
-- MusicBrainz Delivery 2: the Problematic Files index stores the library owner's MusicBrainz album labels.
--
-- "MusicBrainz has no info" (an automatic album flag, 0191), "MBID: Extra local tracks" (a leftover set with
-- outcome none, 0288) and "Data Correction Needed" (an album in the stored "needed" correction group, 0260)
-- were laid over every Problematic Files page by three more statements, one of them reading every flagged album
-- in the library. The index now keeps them in each album's item, so a change to one of their inputs marks the
-- album through the journal the index already drains (0188), in the writer's own transaction: every writer,
-- each FK cascade (an album rekey reaches the child rows with the new key) and any later writer are covered. A
-- deleted album is marked by its own delete (0108's local_albums trigger); its cascaded child rows no longer
-- name an album and mark nothing. An update that changes no label input marks nothing.
--
-- Data only: no rows change here. The index's builder version (12) backfills every item once, with progress.

-- What a row of a watched table says about its album's labels; null for a row that says nothing (an artist flag,
-- a correction group other than "needed").
create or replace function library.musicbrainz_label_input(watched text, row_value jsonb)
returns jsonb language sql immutable set search_path = pg_catalog as $$
  select case watched
    when 'musicbrainz_contribution_flags' then case when row_value ->> 'target_kind' = 'album'
      then jsonb_build_array(row_value -> 'source', row_value -> 'reason') end
    when 'local_album_musicbrainz_leftovers' then jsonb_build_array(row_value -> 'folder', row_value -> 'outcome')
    when 'local_album_musicbrainz_corrections' then jsonb_build_array(
      row_value -> 'correction_count', row_value -> 'auto_count', row_value -> 'review_count',
      row_value -> 'review_whole')
    when 'local_album_musicbrainz_correction_groups' then case when row_value ->> 'section' = 'needed'
      then jsonb_build_array(row_value -> 'grouping') end
  end
$$;

-- Marks the albums whose label inputs the statement changed: the keys of inserted or deleted rows that say
-- something, and of updated rows whose key or inputs differ before and after (a rekey marks the new key).
create or replace function library.mark_musicbrainz_label_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  if tg_op = 'INSERT' then
    for selected in
      select distinct albums.library_id, albums.id from new_rows
      join library.local_albums albums
        on albums.library_id = new_rows.library_id and albums.album_key = new_rows.album_key
      where library.musicbrainz_label_input(tg_table_name, to_jsonb(new_rows)) is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct albums.library_id, albums.id from old_rows
      join library.local_albums albums
        on albums.library_id = old_rows.library_id and albums.album_key = old_rows.album_key
      where library.musicbrainz_label_input(tg_table_name, to_jsonb(old_rows)) is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  else
    for selected in
      with after_rows as (
        select new_rows.library_id, new_rows.album_key,
               library.musicbrainz_label_input(tg_table_name, to_jsonb(new_rows)) as input
        from new_rows
      ), before_rows as (
        select old_rows.library_id, old_rows.album_key,
               library.musicbrainz_label_input(tg_table_name, to_jsonb(old_rows)) as input
        from old_rows
      ), changed as (
        (select * from after_rows except select * from before_rows)
        union
        (select * from before_rows except select * from after_rows)
      )
      select distinct albums.library_id, albums.id from changed
      join library.local_albums albums
        on albums.library_id = changed.library_id and albums.album_key = changed.album_key
      where changed.input is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  end if;
  return null;
end $$;

do $$
declare
  watched text;
  operation text;
begin
  foreach watched in array array['musicbrainz_contribution_flags', 'local_album_musicbrainz_leftovers',
                                 'local_album_musicbrainz_corrections', 'local_album_musicbrainz_correction_groups']
  loop
    foreach operation in array array['insert', 'update', 'delete'] loop
      execute format('drop trigger if exists %I on library.%I', watched || '_problematic_' || operation, watched);
      execute format(
        'create trigger %I after %s on library.%I referencing %s for each statement'
        ' execute function library.mark_musicbrainz_label_albums()',
        watched || '_problematic_' || operation, operation, watched,
        case operation when 'insert' then 'new table as new_rows'
                       when 'delete' then 'old table as old_rows'
                       else 'old table as old_rows new table as new_rows' end);
    end loop;
  end loop;
end $$;
