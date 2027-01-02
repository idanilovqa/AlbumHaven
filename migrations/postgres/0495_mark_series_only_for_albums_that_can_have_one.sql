-- depends on: 0472_keep_series_marks_and_skip_repeated_relation_marks.sql
-- Functions and triggers only; changes no rows. The file keeps its first name: besides narrowing the Series mark
-- (1) it now also makes the relation marks run once per statement (2).
--
-- 1. library.mark_relation_album_dirty marked every changed album for the Series tree, once per changed album,
--    track and file row, although only an album with a MusicBrainz decision can belong to a series. The mark is
--    now made only for an album that has a decision under its key or already has rows in the tree (so a change
--    that takes it out of a series is still evaluated). An album that gets a decision later is marked by the
--    decisions' own trigger (0398), as before. The album's key is read once.
--
-- 2. The album, track, file and featured-artist triggers called that function once per changed row. A session
--    keeps the plans its first calls made, so a session that began while library.local_albums held a row or two
--    read the whole table for each later row: 15,000 featured-artist rows inserted in one statement read 112
--    million album rows (63 s) on a database never analyzed, 45,000 (3 s) with statistics. Those triggers now run
--    once per statement over its changed rows. A statement that changed more than a handful of rows marks its
--    albums in one set statement planned at that moment, from the sizes the tables then have
--    (library.mark_relation_albums_dirty); a smaller one still calls the per-album function, which now plans its
--    lookups by key only, so a save that writes row by row no longer depends on the plans of its first rows.
--
-- The marks are the same rows either way: the same albums (album zero for a track without one), the same keys,
-- revision and generation, the same conditions, in the same transaction. The exception-override, artist and root
-- triggers keep their per-row form (0108), and file updates keep 0321's.
--
-- Rollback: reapply 0472's definition of the function, 0108's four per-row triggers and 0321's file triggers; drop
-- library.capture_relation_album_statement() and library.mark_relation_albums_dirty(bigint[], bigint[], text[]).

create or replace function library.mark_relation_album_dirty(
  selected_library_id bigint, selected_album_id bigint, previous_key text default null
) returns void language plpgsql security definer set search_path = pg_catalog
-- Every statement below finds its rows by key. Without this a session keeps the plan of its first calls, and on
-- a library of a row or two that plan reads the albums table whole, then does so for each later album.
set enable_seqscan = off as $$
declare
  selected_key text;
  selected_keys text[];
begin
  perform library.mark_problematic_album_dirty(selected_library_id, selected_album_id);
  -- By the album's id alone, so that only the primary key can serve it; the library is checked on the row found.
  select case when albums.library_id=selected_library_id then albums.album_key end into selected_key
    from library.local_albums albums where albums.id=selected_album_id;
  if selected_album_id > 0 and (
      exists (select 1 from library.series_tree_albums stored
              where stored.library_id=selected_library_id and stored.album_id=selected_album_id)
      or exists (select 1 from library.local_album_musicbrainz_releases decisions
                 where decisions.library_id=selected_library_id
                   and decisions.album_key in (selected_key, previous_key))) then
    perform library.mark_series_tree_album_dirty(selected_library_id, selected_album_id);
  end if;
  selected_keys := array(select key from unnest(array[previous_key, selected_key]) key where key is not null);
  perform 1 from library.local_relation_dirty_albums dirty
    where dirty.library_id=selected_library_id and dirty.album_id=coalesce(selected_album_id,0)
      and dirty.first_gallery_generation is not null
      and dirty.album_keys @> selected_keys
    for no key update;
  if found then return; end if;
  update library.local_relation_dirty_albums dirty
    set album_keys=array(select distinct key from unnest(dirty.album_keys || selected_keys) key)
    where dirty.library_id=selected_library_id and dirty.album_id=coalesce(selected_album_id,0)
      and dirty.first_gallery_generation is not null;
  if found then return; end if;
  insert into library.local_relation_dirty_albums
    (library_id,album_id,album_keys,first_inventory_revision,first_gallery_generation)
  -- Zero explicitly journals detached-track changes; it never represents an album.
  select libraries.id,coalesce(selected_album_id,0),
    array(select distinct key from unnest(selected_keys) key),
    coalesce(nullif(libraries.metadata->>'inventory_mutation_revision','')::bigint,0),
    state.generation - case when state.last_invalidation_xid=pg_current_xact_id() then 1 else 0 end
  from library.libraries
  left join library.gallery_projection_state state on state.library_id=libraries.id
  where libraries.id=selected_library_id
  on conflict(library_id,album_id) do update set
    album_keys=array(select distinct key from unnest(library.local_relation_dirty_albums.album_keys || excluded.album_keys) key),
    first_inventory_revision=least(library.local_relation_dirty_albums.first_inventory_revision,excluded.first_inventory_revision),
    first_gallery_generation=least(library.local_relation_dirty_albums.first_gallery_generation,excluded.first_gallery_generation);
end $$;

-- The same marks for many albums at once. The arrays run in parallel: one element per changed row.
create or replace function library.mark_relation_albums_dirty(
  selected_library_ids bigint[], selected_album_ids bigint[], previous_keys text[]
) returns void language plpgsql security definer
-- Planned at each call: the arrays' sizes and the tables' sizes of that moment decide the plan, never an earlier one.
set search_path = pg_catalog set plan_cache_mode = force_custom_plan as $$
begin
  -- Each changed album is read once: its key joins the keys its rows came with. The three marks are then made
  -- from that one list, in one statement.
  with changed as materialized (
    -- The key is looked up per album by its id alone: a join here read every album of the library once the
    -- planner preferred hashing them, and only the primary key can serve this lookup.
    select rows.library_id, rows.album_id,
      array(select distinct key from unnest(rows.previous_keys || (
        select case when albums.library_id = rows.library_id then albums.album_key end
        from library.local_albums albums where albums.id = rows.album_id)) key where key is not null) as album_keys
    from (
      select given.library_id, coalesce(given.album_id, 0) as album_id, array_agg(given.previous_key) as previous_keys
      from unnest(selected_library_ids, selected_album_ids, previous_keys) as given(library_id, album_id, previous_key)
      where given.library_id is not null
      group by 1, 2
    ) rows
  ), problematic as (
    -- As library.mark_problematic_album_dirty (0294): albums only, never album zero.
    insert into library.problematic_index_dirty_albums (library_id, album_id)
    select changed.library_id, changed.album_id from changed where changed.album_id > 0 order by 1, 2
    on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid
      where library.problematic_index_dirty_albums.marked_xid is distinct from excluded.marked_xid
  ), series as (
    insert into library.series_tree_dirty_albums (library_id, album_id)
    select changed.library_id, changed.album_id from changed
    where changed.album_id > 0
      and (exists (select 1 from library.series_tree_albums stored
                   where stored.library_id = changed.library_id and stored.album_id = changed.album_id)
           or exists (select 1 from library.local_album_musicbrainz_releases decisions
                      where decisions.library_id = changed.library_id
                        and decisions.album_key = any(changed.album_keys)))
    order by 1, 2
    on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid
      where library.series_tree_dirty_albums.marked_xid is distinct from excluded.marked_xid
  )
  -- One journal row per album, as the per-album function leaves it: a row already published for this
  -- generation keeps its revision and generation and only gains keys; one that is not takes the earlier of both.
  insert into library.local_relation_dirty_albums as dirty
    (library_id, album_id, album_keys, first_inventory_revision, first_gallery_generation)
  select libraries.id, changed.album_id, changed.album_keys,
    coalesce(nullif(libraries.metadata->>'inventory_mutation_revision','')::bigint, 0),
    state.generation - case when state.last_invalidation_xid = pg_current_xact_id() then 1 else 0 end
  from changed
  join library.libraries on libraries.id = changed.library_id
  left join library.gallery_projection_state state on state.library_id = libraries.id
  -- An album whose row already holds these keys for a published generation is left alone, before the library
  -- and its generation are read for it (the per-album function returns there too).
  where not exists (select 1 from library.local_relation_dirty_albums held
                    where held.library_id = changed.library_id and held.album_id = changed.album_id
                      and held.first_gallery_generation is not null and held.album_keys @> changed.album_keys)
  order by 1, 2
  on conflict (library_id, album_id) do update set
    album_keys = array(select distinct key from unnest(dirty.album_keys || excluded.album_keys) key),
    first_inventory_revision = case when dirty.first_gallery_generation is not null then dirty.first_inventory_revision
      else least(dirty.first_inventory_revision, excluded.first_inventory_revision) end,
    first_gallery_generation = coalesce(dirty.first_gallery_generation, excluded.first_gallery_generation)
    where dirty.first_gallery_generation is null or not (dirty.album_keys @> excluded.album_keys);
end $$;
revoke all on function library.mark_relation_albums_dirty(bigint[], bigint[], text[]) from public;

-- One statement's changed albums, tracks, files or featured artists, marked once. The comparisons are 0108's.
create or replace function library.capture_relation_album_statement()
returns trigger language plpgsql security definer set search_path = pg_catalog
-- The one stored table read here, a file's track, is found by key (see library.mark_relation_album_dirty).
set enable_seqscan = off as $$
declare
  library_ids bigint[]; album_ids bigint[]; keys text[]; track_ids bigint[]; position integer;
begin
  if tg_table_name = 'local_albums' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(id), array_agg(album_key) into library_ids, album_ids, keys
      from relation_new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(id), array_agg(album_key) into library_ids, album_ids, keys
      from relation_old_rows;
    else
      select array_agg(side.library_id), array_agg(side.id), array_agg(side.album_key) into library_ids, album_ids, keys
      from relation_old_rows o join relation_new_rows n using (id),
        lateral (values (o.library_id, o.id, o.album_key), (n.library_id, n.id, n.album_key)) side(library_id, id, album_key)
      where (o.artist_id, o.album_key, o.title, o.release_year, o.cover_path, o.metadata)
        is distinct from (n.artist_id, n.album_key, n.title, n.release_year, n.cover_path, n.metadata);
    end if;
  elsif tg_table_name = 'local_tracks' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from relation_new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from relation_old_rows;
    else
      select array_agg(side.library_id), array_agg(side.album_id) into library_ids, album_ids
      from relation_old_rows o join relation_new_rows n using (id),
        lateral (values (o.library_id, o.album_id), (n.library_id, n.album_id)) side(library_id, album_id)
      where (o.album_id, o.artist_id, o.title, o.disc_number, o.track_number, o.duration_seconds, o.metadata)
        is distinct from (n.album_id, n.artist_id, n.title, n.disc_number, n.track_number, n.duration_seconds, n.metadata);
    end if;
  elsif tg_table_name = 'local_track_files' then
    -- Inserts and deletes only (updates: 0321). A file whose track is already gone names no album, as before.
    if tg_op = 'INSERT' then
      select array_agg(distinct track_id) into track_ids from relation_new_rows;
    else
      select array_agg(distinct track_id) into track_ids from relation_old_rows;
    end if;
    select array_agg(tracks.library_id), array_agg(tracks.album_id) into library_ids, album_ids
    from library.local_tracks tracks where tracks.id = any(track_ids);
  elsif tg_table_name = 'local_album_featured_artists' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from relation_new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from relation_old_rows;
    else
      select array_agg(side.library_id), array_agg(side.album_id) into library_ids, album_ids
      from relation_old_rows o join relation_new_rows n using (id),
        lateral (values (o.library_id, o.album_id), (n.library_id, n.album_id)) side(library_id, album_id)
      where (o.album_id, o.artist_id, o.featured_kind, o.metadata->'relation_evidence_kind')
        is distinct from (n.album_id, n.artist_id, n.featured_kind, n.metadata->'relation_evidence_kind');
    end if;
  end if;
  if library_ids is null then return null; end if;
  if keys is null then keys := array_fill(null::text, array[cardinality(library_ids)]); end if;
  if cardinality(library_ids) > 8 then
    perform library.mark_relation_albums_dirty(library_ids, album_ids, keys);
  else
    for position in 1 .. cardinality(library_ids) loop
      perform library.mark_relation_album_dirty(library_ids[position], album_ids[position], keys[position]);
    end loop;
  end if;
  return null;
end $$;
revoke all on function library.capture_relation_album_statement() from public;

do $triggers$
declare
  target record; operation text; transition text; name text;
begin
  for target in select * from (values
      ('local_albums', 'local_albums_relation_dirty', array['insert', 'update', 'delete']),
      ('local_tracks', 'local_tracks_relation_dirty', array['insert', 'update', 'delete']),
      ('local_track_files', 'local_files_relation_dirty', array['insert', 'delete']),
      ('local_album_featured_artists', 'local_featured_relation_dirty', array['insert', 'update', 'delete'])
    ) as targets(table_name, row_trigger, operations)
  loop
    foreach operation in array target.operations loop
      transition := case operation
        when 'insert' then 'new table as relation_new_rows'
        when 'delete' then 'old table as relation_old_rows'
        else 'old table as relation_old_rows new table as relation_new_rows' end;
      -- The insert trigger keeps the per-row trigger's name (tests that copy a library switch it off by that
      -- name); the others add their operation.
      name := target.row_trigger || case operation when 'insert' then '' else '_' || operation end;
      execute format('drop trigger if exists %I on library.%I', name, target.table_name);
      execute format('create trigger %I after %s on library.%I referencing %s for each statement '
                     'execute function library.capture_relation_album_statement()',
                     name, operation, target.table_name, transition);
    end loop;
  end loop;
end
$triggers$;
