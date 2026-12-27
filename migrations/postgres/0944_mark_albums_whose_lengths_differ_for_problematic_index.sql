-- depends on: 0450_mark_rare_edition_albums_for_problematic_index.sql
-- MusicBrainz Delivery 2: an album whose track lengths all differ from its release's in one way lists "MBID: Lengths
-- differ slightly". 0450's trigger marks an album whose decision's signals change; one decided with such a signal
-- before the label existed is marked once here. That recomputes its item, and infers nothing from the data.
do $$
declare selected record;
begin
  for selected in
    select albums.library_id, albums.id
    from library.local_album_musicbrainz_releases decisions
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.state = 'release' and decisions.signals && array['speed_shifted', 'length_offset']::text[]
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
