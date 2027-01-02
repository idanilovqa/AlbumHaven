-- depends on: 0481_mark_release_group_title_changes.sql
-- Saving a release group marks the albums of its releases when its title changed (0481). The function asked for the
-- changed title and joined the releases to their decisions in one statement, so a session planned that join at a save
-- that changed no title. Planning it reads the first and last row of each table's release index, and whether such a
-- row costs a table read depends on what was written near it since the last vacuum. The changed titles are now looked
-- for first, and releases and decisions are read, or planned for, only when there is one.
--
-- The albums marked stay the same, and no stored row changes.
--
-- Rollback: create the function again as 0481 has it.
create or replace function library.mark_musicbrainz_release_group_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  retitled uuid[];
begin
  select array_agg(new_rows.mbid) into retitled
  from release_group_changed_rows new_rows
  join release_group_old_rows old_rows on old_rows.mbid = new_rows.mbid
  where old_rows.title is distinct from new_rows.title;
  if retitled is null then
    return null;
  end if;
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id
  from integration.musicbrainz_releases releases
  join library.local_album_musicbrainz_releases decision on decision.release_mbid = releases.mbid
  join library.local_albums albums
    on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  where releases.release_group_mbid = any(retitled);
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_release_group_albums() from public;
