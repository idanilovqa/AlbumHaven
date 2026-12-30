-- depends on: 0321_mark_track_file_updates_per_statement.sql
-- depends on: 0360_create_library_double_index_records.sql
-- Four triggers of library.local_track_files run once per update and match each changed row's old form with its new one.
-- A session keeps the plan of its first call. Where that call changed one row or none (a save of one song; an upsert of
-- new files, which fires them with no row), the plan compared each old row with each new one, and every later statement
-- of the session did so too: the time grows with the square of the files a statement changes.
--
-- A full join is never planned that way. Both sides of an update hold the same rows, so it finds what the plain join
-- found: the same marks, under the same conditions, in the same transaction. Changes no rows.
--
-- Replacing a function locks no table and does not wait for a running scan: a call under way ends with the old body, the
-- next one takes the new. The rename trigger of library.local_artists (0369) has the same join and keeps it: a scan
-- writes one artist per statement, a save only the artists of its songs.
--
-- Rollback: the functions of 0321 and 0360, again.

-- 1. Only the join changes, in the definition the database holds now: a later migration may have written the rest anew.
--    A function that already matches this way stays as it is; one with neither join stops the migration.
do $$
declare
  target record;
  definition text;
begin
  for target in select * from (values
      ('capture_relation_file_updates', 'relation_old_files\s+o', 'join\s+relation_new_files\s+n\s+using\s*\(id\)'),
      ('capture_loose_track_file_updates', 'loose_old_files\s+o', 'join\s+loose_new_files\s+n\s+using\s*\(id\)'),
      ('mark_file_identity_alias_albums', 'new_files\s+n', 'join\s+old_files\s+o\s+on\s+o\.id\s*=\s*n\.id')
    ) as targets(function_name, one_side, other_side)
  loop
    definition := pg_get_functiondef(format('library.%I()', target.function_name)::regprocedure);
    continue when definition ~ (target.one_side || '\s+full\s+' || target.other_side)
      and definition !~ (target.one_side || '\s+' || target.other_side);
    if definition !~ (target.one_side || '\s+' || target.other_side) then
      raise exception 'library.%() does not match its changed rows as expected', target.function_name;
    end if;
    execute regexp_replace(definition, '(' || target.one_side || ')\s+(' || target.other_side || ')', '\1 full \2', 'g');
  end loop;
end $$;

-- 2. This one asks something of one side alone, which would turn the full join back into a plain one: the rows are matched
--    first, and asked afterwards. It is written whole, so only over the body of 0321, told by its text without line breaks.
do $$
declare
  body text := (select prosrc from pg_proc where oid = 'library.sync_track_file_text_correction_updates()'::regprocedure);
begin
  if body ~ 'corrections_old_files\s+o\s+full\s+join\s+corrections_new_files\s+n\s+using\s*\(id\)' then
    return;
  end if;
  if md5(regexp_replace(body, '\s+', ' ', 'g')) <> '599bff1323c1bf6a22ca7253eb607179' then
    raise exception 'library.%() does not match its changed rows as expected', 'sync_track_file_text_correction_updates';
  end if;
  execute $function$
create or replace function library.sync_track_file_text_correction_updates()
returns trigger language plpgsql set search_path = pg_catalog as $body$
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
end $body$
  $function$;
end $$;
