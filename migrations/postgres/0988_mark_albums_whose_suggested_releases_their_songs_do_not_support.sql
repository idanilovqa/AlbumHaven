-- depends on: 0975_suggest_releases_of_undecided_albums.sql
-- A release is proposed for an undecided album only when the album's songs support it: six in ten of its files agree
-- and at least two (one for an album of one song). The reads leave out a stored suggestion that does not pass, so
-- the Problematic Files item of an album that has one holds a count that is too high. A suggestion's track_count is
-- the album's number of files at its look-up, not the release's (that is release_track_count).
--
-- Once: those albums are marked, and their items are evaluated album by album. Nothing is deleted: an album's next
-- look-up replaces its suggestions. No function and no trigger changes.
--
-- Rollback: none needed; a mark only asks for an item to be computed again.
do $$
declare selected record;
begin
  for selected in
    select distinct albums.library_id, albums.id
    from library.local_album_musicbrainz_release_suggestions suggestions
    join library.local_album_musicbrainz_releases undecided
      on undecided.library_id = suggestions.library_id and undecided.album_key = suggestions.album_key
     and undecided.state = 'unresolved'
    join library.local_albums albums
      on albums.library_id = suggestions.library_id and albums.album_key = suggestions.album_key
    where not coalesce(suggestions.tracks_agree > 0
                       and suggestions.tracks_agree * 100 >= suggestions.track_count * 60
                       and suggestions.tracks_agree >= least(2, suggestions.track_count), false)
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
