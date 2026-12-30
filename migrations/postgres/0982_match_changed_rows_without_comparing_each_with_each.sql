-- depends on: 0321_mark_track_file_updates_per_statement.sql
-- depends on: 0360_create_library_double_index_records.sql
-- depends on: 0431_retire_leftover_library_rows.sql
-- depends on: 0770_skip_separation_queries_that_queue_nothing.sql
-- depends on: 0947_read_an_album_once_when_its_release_is_saved.sql
-- depends on: 0968_look_again_at_a_broken_file_when_its_folder_changes.sql
-- The triggers that run once per statement match each changed row's old form with its new one. A session keeps the
-- plan of its first call. Where that call changed a single row, the plan compared each old row with each new one, and
-- every later statement of the session did so too: 3,000 files updated at once took 54 s instead of 1.6 s, and the
-- time grows with the square of the rows.
--
-- A full join is never planned that way. Both sides of an update hold the same rows, so it finds what the plain join
-- found: the same marks, under the same conditions, in the same transaction. Changes no rows.
--
-- Rollback: the functions of the migrations named above, again.

-- 1. Only the join changes, in the definition the database holds now, wherever the function has it and however its
--    lines are broken. A function without it, or with one left, stops the migration. (Where a condition asks something
--    of one side alone, as for ended enrichment jobs, the join is planned as before; those change a few at a time.)
do $$
declare
  target record;
  definition text;
begin
  for target in select * from (values
      ('capture_relation_file_updates', 'relation_old_files\s+o', 'join\s+relation_new_files\s+n\s+using\s*\(id\)'),
      ('capture_loose_track_file_updates', 'loose_old_files\s+o', 'join\s+loose_new_files\s+n\s+using\s*\(id\)'),
      ('mark_file_identity_alias_albums', 'new_files\s+n', 'join\s+old_files\s+o\s+on\s+o\.id\s*=\s*n\.id'),
      ('mark_broken_file_companions', 'companion_old_files\s+o', 'join\s+companion_new_files\s+n\s+using\s*\(id\)'),
      ('capture_relation_album_statement', 'relation_old_rows\s+o', 'join\s+relation_new_rows\s+n\s+using\s*\(id\)'),
      ('capture_album_separation_changes', 'new_rows\s+n', 'join\s+old_rows\s+o\s+on\s+o\.id\s*=\s*n\.id')
    ) as targets(function_name, one_side, other_side)
  loop
    definition := regexp_replace(
      pg_get_functiondef(format('library.%I()', target.function_name)::regprocedure),
      '(' || target.one_side || '\s+)(' || target.other_side || ')', '\1full \2', 'g');
    if definition ~ (target.one_side || '\s+' || target.other_side)
       or definition !~ (target.one_side || '\s+full\s+' || target.other_side) then
      raise exception 'library.%() does not match its changed rows as expected', target.function_name;
    end if;
    execute definition;
  end loop;
end $$;

-- 2. These two ask something of one side alone, which would turn the full join back into a plain one: the rows are
--    matched first, and asked afterwards.
create or replace function library.sync_track_file_text_correction_updates()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  with changed as materialized (
    select n.id, n.metadata #> '{scan_cache,file_entry,text_corrections}' as text_corrections
    from corrections_old_files o full join corrections_new_files n using (id)
    where (o.metadata #> '{scan_cache,file_entry,text_corrections}')
      is distinct from (n.metadata #> '{scan_cache,file_entry,text_corrections}')
  ), removed as (
    delete from library.local_track_file_text_corrections corrections
    using changed
    where corrections.track_file_id = changed.id and jsonb_typeof(changed.text_corrections) is distinct from 'object'
  )
  insert into library.local_track_file_text_corrections (track_file_id, text_corrections)
  select changed.id, changed.text_corrections from changed where jsonb_typeof(changed.text_corrections) = 'object'
  on conflict (track_file_id) do update
    set text_corrections = excluded.text_corrections, updated_at = now()
    where library.local_track_file_text_corrections.text_corrections is distinct from excluded.text_corrections;
  return null;
end $$;

create or replace function library.mark_left_local_artists()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
  -- Emptying a test database is not a library change, as for the change journal (0189).
  if current_setting('album_haven.suppress_change_events', true) = 'on' then
    return null;
  end if;
  if tg_op = 'DELETE' then
    insert into library.local_artist_retirement_marks (artist_id)
    select distinct left_rows.artist_id from artist_left_rows as left_rows where left_rows.artist_id is not null
    on conflict (artist_id) do nothing;
  else
    with changed as materialized (
      select left_rows.artist_id
      from artist_left_rows as left_rows
      full join artist_new_rows as new_rows on new_rows.id = left_rows.id
      where left_rows.artist_id is distinct from new_rows.artist_id
    )
    insert into library.local_artist_retirement_marks (artist_id)
    select distinct changed.artist_id from changed where changed.artist_id is not null
    on conflict (artist_id) do nothing;
  end if;
  return null;
end;
$$;
