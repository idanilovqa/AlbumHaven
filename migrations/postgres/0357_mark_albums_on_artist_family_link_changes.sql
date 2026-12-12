-- depends on: 0294_mark_loose_groups_for_problematic_index.sql
-- Owner rule (2026-11-19): stored duplicate results follow every input album by album through the journal.
-- Since 0356 (owner, 2026-12-07) a link in the stored Artist Family joins copies under related album artists:
-- an album of one linked artist and an album of the other with the same folded title, the candidates of the
-- duplicate read's family arm. So a link that is added, removed or re-pointed marks exactly those albums of its
-- two artists for the Problematic Files drain, which re-evaluates them and their duplicate peers. An album whose
-- title the other artist has no album of cannot change and stays unmarked: a link costs its title matches, never
-- both artists' discographies (a save that relinks a 60-album artist once marked all 60, and the save then
-- stored duplicate results for every one of them before its commit). A metadata-only rewrite (the projection's
-- relations_last_built stamp) and the legacy folder_derived_runtime links the Gallery never reads mark nothing.
-- Each side reads both artists' albums once by local_albums_artist_id_idx. No rows change at migration time.
create or replace function library.capture_artist_family_link_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'UPDATE' and (old.library_id, old.artist_id, old.related_artist_id, old.source_family)
    is not distinct from (new.library_id, new.artist_id, new.related_artist_id, new.source_family) then
    return null;
  end if;
  -- One keyed statement per side of the change: both artists' albums by artist id, each title folded once, and
  -- only the titles both artists hold are marked.
  if tg_op <> 'INSERT' and old.source_family <> 'folder_derived_runtime' then
    perform library.mark_problematic_album_dirty(old.library_id, titled.id)
    from (
      select albums.id, min(albums.artist_id) over same_title <> max(albums.artist_id) over same_title as shared
      from library.local_albums albums
      where albums.artist_id = any(array[old.artist_id, old.related_artist_id]) and albums.library_id = old.library_id
      window same_title as (partition by library.duplicate_identity_text(albums.title))
    ) titled
    where titled.shared;
  end if;
  if tg_op <> 'DELETE' and new.source_family <> 'folder_derived_runtime' then
    perform library.mark_problematic_album_dirty(new.library_id, titled.id)
    from (
      select albums.id, min(albums.artist_id) over same_title <> max(albums.artist_id) over same_title as shared
      from library.local_albums albums
      where albums.artist_id = any(array[new.artist_id, new.related_artist_id]) and albums.library_id = new.library_id
      window same_title as (partition by library.duplicate_identity_text(albums.title))
    ) titled
    where titled.shared;
  end if;
  return null;
end $$;

drop trigger if exists artist_family_links_problematic_dirty on library.local_artist_family_links;
create trigger artist_family_links_problematic_dirty
  after insert or update or delete on library.local_artist_family_links
  for each row execute function library.capture_artist_family_link_changes();
drop trigger if exists artist_family_links_current_problematic_dirty on library.local_artist_family_links_current;
create trigger artist_family_links_current_problematic_dirty
  after insert or update or delete on library.local_artist_family_links_current
  for each row execute function library.capture_artist_family_link_changes();
