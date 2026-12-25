-- depends on: 0472_keep_series_marks_and_skip_repeated_relation_marks.sql
-- Function only. library.mark_relation_album_dirty marked every changed album for the Series tree, once per
-- changed album, track and file row: a scan paid a mark and its repeats for each album although only an album
-- with a MusicBrainz decision can belong to a series. The mark is now made only for an album that has a decision
-- under its key or already has rows in the tree (so a change that takes it out of a series is still evaluated).
-- An album that gets a decision later is marked by the decisions' own trigger (0398), as before. Both checks are
-- keyed and read nothing for an album without either.
--
-- The album's key is read once and used by the three statements that each read it.
--
-- Changes no rows. Rollback: reapply 0472's definition of the function.

create or replace function library.mark_relation_album_dirty(
  selected_library_id bigint, selected_album_id bigint, previous_key text default null
) returns void language plpgsql security definer set search_path = pg_catalog as $$
declare
  selected_key text;
  selected_keys text[];
begin
  perform library.mark_problematic_album_dirty(selected_library_id, selected_album_id);
  select albums.album_key into selected_key from library.local_albums albums
    where albums.library_id=selected_library_id and albums.id=selected_album_id;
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
