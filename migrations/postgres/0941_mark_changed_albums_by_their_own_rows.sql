-- depends on: 0495_mark_series_only_for_albums_that_can_have_one.sql
-- library.mark_relation_albums_dirty (0495) again, with the same marks and keyed reads. It left out the albums
-- already in the relation queue, and looked for the albums of the Series tree, with "exists" conditions the planner
-- may answer by reading the whole table: 40 songs moved in one statement read a queue of 4,041 rows whole. Each
-- changed album now looks up its own rows (a scalar subquery with limit 1 is run once per album, whatever the
-- statistics say).
--
-- Function only; no rows change, and its owner and grants stay. Nothing in 0943 to 0947 defines this function or a
-- column it reads, so this file may run before or after them.
-- Rollback: reapply 0495's definition of the function.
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
      and coalesce(
        (select true from library.series_tree_albums stored
         where stored.library_id = changed.library_id and stored.album_id = changed.album_id limit 1),
        (select true from unnest(changed.album_keys) as held(album_key)
         cross join lateral (
           select 1 from library.local_album_musicbrainz_releases decisions
           where decisions.library_id = changed.library_id and decisions.album_key = held.album_key
           offset 0) as decided
         limit 1),
        false)
    order by 1, 2
    on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid
      where library.series_tree_dirty_albums.marked_xid is distinct from excluded.marked_xid
  ), unqueued as materialized (
    -- An album whose row already holds these keys for a published generation is left alone, before the library
    -- and its generation are read for it (the per-album function returns there too).
    select changed.library_id, changed.album_id, changed.album_keys
    from changed
    where (select true from library.local_relation_dirty_albums held
           where held.library_id = changed.library_id and held.album_id = changed.album_id
             and held.first_gallery_generation is not null and held.album_keys @> changed.album_keys
           limit 1) is null
  )
  -- One journal row per album, as the per-album function leaves it: a row already published for this
  -- generation keeps its revision and generation and only gains keys; one that is not takes the earlier of both.
  insert into library.local_relation_dirty_albums as dirty
    (library_id, album_id, album_keys, first_inventory_revision, first_gallery_generation)
  select libraries.id, unqueued.album_id, unqueued.album_keys,
    coalesce(nullif(libraries.metadata->>'inventory_mutation_revision','')::bigint, 0),
    state.generation - case when state.last_invalidation_xid = pg_current_xact_id() then 1 else 0 end
  from unqueued
  join library.libraries on libraries.id = unqueued.library_id
  left join library.gallery_projection_state state on state.library_id = libraries.id
  order by 1, 2
  on conflict (library_id, album_id) do update set
    album_keys = array(select distinct key from unnest(dirty.album_keys || excluded.album_keys) key),
    first_inventory_revision = case when dirty.first_gallery_generation is not null then dirty.first_inventory_revision
      else least(dirty.first_inventory_revision, excluded.first_inventory_revision) end,
    first_gallery_generation = coalesce(dirty.first_gallery_generation, excluded.first_gallery_generation)
    where dirty.first_gallery_generation is null or not (dirty.album_keys @> excluded.album_keys);
end $$;
