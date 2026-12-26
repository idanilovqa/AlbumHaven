-- depends on: 0294_mark_loose_groups_for_problematic_index.sql
-- Problematic Files rows that an evaluation of another album in the same folder wrote without their labels, copies
-- and duplicate identities (since 0188's index). Their albums are marked, so that the next pass evaluates each in full.
--
-- Such a row is known by itself: an album with a live, readable file always has at least one duplicate identity,
-- and a full evaluation stores it. An album without such a file (a missing one) keeps a row with none and is left alone.
-- Marks only: no stored row changes here, and nothing is rebuilt. It reads the listed items, and each such album's
-- tracks and files by key.
-- Rollback: none is needed; a mark only asks for one more evaluation.

insert into library.problematic_index_dirty_albums (library_id, album_id)
select distinct items.library_id, items.album_id
from library.problematic_index_items items
where items.album_id is not null
  and items.duplicate_identities = '{}'::text[]
  -- A value, not an exists(): that may be answered by reading every track of the library.
  and coalesce((
    select true
    from library.local_tracks tracks
    cross join lateral (
      select 1 from library.local_track_files files
      where files.track_id = tracks.id
        and files.scan_cache_stale is false
        and files.scan_file_entry_is_object is true
      limit 1
    ) readable
    where tracks.album_id = items.album_id
      and tracks.library_id = items.library_id
    limit 1
  ), false)
order by 1, 2
on conflict (library_id, album_id) do nothing;
