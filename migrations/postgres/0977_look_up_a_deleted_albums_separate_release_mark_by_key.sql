-- depends on: 0431_retire_leftover_library_rows.sql
-- Deleting an album row deletes the marks keyed by its album key (0431). The clean-up of its separate-release mark
-- joined the marks and the albums in one statement. A session keeps the plan it makes first, and in some sessions
-- that plan read every album of the library at each deletion, whether a mark existed or not: about 9 ms among 14,700
-- albums. The mark is now looked for first, by its key, and other albums are read only when there is one.
--
-- What is deleted stays the same, and no stored row changes.
--
-- Rollback: create the function again as 0431 has it.
create or replace function library.delete_retired_album_key_rows()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
  delete from ops.cover_lookup_tasks as outcomes
  using retired_album_rows as retired
  where outcomes.metadata ->> 'source_family' = 'automatic_cover_provider_outcomes_v1'
    and outcomes.library_id = retired.library_id
    and split_part(outcomes.task_key, ':', 1) = retired.id::text;
  delete from ops.cover_lookup_tasks as notifications
  using retired_album_rows as retired
  where notifications.metadata ->> 'source_family' in (
      'cover_lookup_notifications', 'runtime_cover_lookup_notifications_adapter', 'obsolete_cover_lookup_notifications')
    and notifications.library_id = retired.library_id
    and notifications.album_key = retired.album_key;
  -- Marks keyed by the album key: only when no album holds that key any more (a family key stays while
  -- another album of the family does).
  delete from library.manual_versions as version
  using retired_album_rows as retired
  where version.library_id = retired.library_id
    and (version.child_key = retired.album_key or version.parent_key = retired.album_key)
    and not exists (select 1 from library.local_albums as album
                    where album.library_id = retired.library_id and album.album_key = retired.album_key);
  delete from library.ignored_versions as ignored
  using retired_album_rows as retired
  where ignored.library_id = retired.library_id and ignored.version_key = retired.album_key
    and not exists (select 1 from library.local_albums as album
                    where album.library_id = retired.library_id and album.album_key = retired.album_key);
  -- Asked by itself: joined with the albums in one statement, the albums were read first.
  if exists (select 1 from retired_album_rows as retired
             join library.separate_releases as separate_release
               on separate_release.library_id = retired.library_id and separate_release.release_key = retired.album_key)
  then
    delete from library.separate_releases as separate_release
    using retired_album_rows as retired
    where separate_release.library_id = retired.library_id and separate_release.release_key = retired.album_key
      and not exists (select 1 from library.local_albums as album
                      where album.library_id = retired.library_id
                        and (album.album_key = retired.album_key
                             or starts_with(album.album_key, retired.album_key || '::')));
  end if;
  return null;
end;
$$;
