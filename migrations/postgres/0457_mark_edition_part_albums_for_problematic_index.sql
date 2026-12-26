-- depends on: 0454_mark_editions_musicbrainz_lacks_for_problematic_index.sql
-- depends on: 0434_mark_edition_gap_albums_for_problematic_index.sql
-- MusicBrainz Delivery 2: albums holding parts of one edition no album holds whole (the matcher's
-- 'release_part_elsewhere' signal) list "MBID: Other disc in another album" in the Problematic Files index, each naming
-- the others. 0434's sibling trigger marks the albums decided on a changed release only where they have a disc
-- position; two halves of one disc have none. It now also marks the albums carrying that signal, and a change of the
-- signal itself marks the release's albums. The trigger and its index stay 0434's. Nothing is marked once: the
-- matcher writes the signal as it decides, and each decision it writes marks its release's albums.

-- 0434's body, with the part signal.
create or replace function library.mark_edition_sibling_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  releases uuid[];
  selected record;
begin
  -- Each branch names only the transition tables its own trigger has.
  if tg_op = 'INSERT' then
    select array_agg(new_rows.release_mbid) into releases from new_rows where new_rows.state = 'release';
  elsif tg_op = 'DELETE' then
    select array_agg(old_rows.release_mbid) into releases from old_rows where old_rows.state = 'release';
  else
    select array_agg(changed.release_mbid) into releases
    from new_rows join old_rows using (library_id, album_key)
    cross join lateral (values (old_rows.release_mbid), (new_rows.release_mbid)) changed(release_mbid)
    where (old_rows.state, old_rows.release_mbid, old_rows.disc_position,
           'release_part_elsewhere' = any(old_rows.signals))
          is distinct from (new_rows.state, new_rows.release_mbid, new_rows.disc_position,
                            'release_part_elsewhere' = any(new_rows.signals));
  end if;
  for selected in
    select distinct albums.library_id, albums.id
    from library.local_album_musicbrainz_releases decisions
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.release_mbid = any(releases) and decisions.state = 'release'
      and (decisions.disc_position is not null or 'release_part_elsewhere' = any(decisions.signals))
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end $$;
revoke all on function library.mark_edition_sibling_albums() from public;
