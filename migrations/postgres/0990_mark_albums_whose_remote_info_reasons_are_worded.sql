-- depends on: 0958_mark_albums_whose_musicbrainz_label_was_renamed.sql
-- "MBID: Remote info update needed" now words two more of its reasons in an album's details: a credit that names one
-- artist twice, and a work's parts numbered in another style. An album's item stores its reasons, so the albums that
-- carry one of the two are evaluated again.
--
-- Data only: marks, one per album, evaluated album by album by the index's own pass. No function or trigger changes.
-- Rollback: nothing to undo; a mark only asks for an evaluation.
do $$
declare selected record;
begin
  for selected in
    select distinct albums.library_id, albums.id
    from library.musicbrainz_contribution_flags flags
    join library.local_albums albums
      on albums.library_id = flags.library_id and albums.album_key = flags.album_key
    where flags.target_kind = 'album' and flags.source = 'automatic'
      and flags.reason in ('credit_repeats_artist', 'part_number_style')
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
