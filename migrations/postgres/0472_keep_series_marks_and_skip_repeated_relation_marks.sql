-- depends on: 0377_skip_repeated_relation_album_marks.sql, 0398_create_series_tree_projection.sql
-- Function only. 0377 and 0398 each replace library.mark_relation_album_dirty from 0188's body: 0377 returns early
-- when the journal row already holds every key, 0398 marks the album for the Series tree. Whichever ran last undid
-- the other, so this is 0377's body with 0398's mark, before the early return.
--
-- Changes no rows. Rollback: reapply 0398's definition of the function.

create or replace function library.mark_relation_album_dirty(
  selected_library_id bigint, selected_album_id bigint, previous_key text default null
) returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_problematic_album_dirty(selected_library_id, selected_album_id);
  perform library.mark_series_tree_album_dirty(selected_library_id, selected_album_id);
  perform 1 from library.local_relation_dirty_albums dirty
    where dirty.library_id=selected_library_id and dirty.album_id=coalesce(selected_album_id,0)
      and dirty.first_gallery_generation is not null
      and dirty.album_keys @> array(select key from unnest(array[previous_key,
        (select albums.album_key from library.local_albums albums
          where albums.library_id=selected_library_id and albums.id=selected_album_id)]) key
        where key is not null)
    for no key update;
  if found then return; end if;
  update library.local_relation_dirty_albums dirty
    set album_keys=array(select distinct key from unnest(dirty.album_keys || array[previous_key,
      (select albums.album_key from library.local_albums albums
        where albums.library_id=selected_library_id and albums.id=selected_album_id)]) key
      where key is not null)
    where dirty.library_id=selected_library_id and dirty.album_id=coalesce(selected_album_id,0)
      and dirty.first_gallery_generation is not null;
  if found then return; end if;
  insert into library.local_relation_dirty_albums
    (library_id,album_id,album_keys,first_inventory_revision,first_gallery_generation)
  -- Zero explicitly journals detached-track changes; it never represents an album.
  select libraries.id,coalesce(selected_album_id,0),
    array(select distinct key from unnest(array[previous_key,albums.album_key]) key where key is not null),
    coalesce(nullif(libraries.metadata->>'inventory_mutation_revision','')::bigint,0),
    state.generation - case when state.last_invalidation_xid=pg_current_xact_id() then 1 else 0 end
  from library.libraries
  left join library.local_albums albums on albums.library_id=libraries.id and albums.id=selected_album_id
  left join library.gallery_projection_state state on state.library_id=libraries.id
  where libraries.id=selected_library_id
  on conflict(library_id,album_id) do update set
    album_keys=array(select distinct key from unnest(library.local_relation_dirty_albums.album_keys || excluded.album_keys) key),
    first_inventory_revision=least(library.local_relation_dirty_albums.first_inventory_revision,excluded.first_inventory_revision),
    first_gallery_generation=least(library.local_relation_dirty_albums.first_gallery_generation,excluded.first_gallery_generation);
end $$;
