-- depends on: 0463_restore_musicbrainz_label_inputs.sql
-- An album MusicBrainz has no release of has the one label "MBID: Album not found"; "MBID: Edition missing on
-- MusicBrainz" is for an album whose release group is known. So a decided release group is a label input too: an album
-- that gains or loses one is marked.
--
-- Rollback: run 0463's function again.
create or replace function library.musicbrainz_label_input(watched text, row_value jsonb)
returns jsonb language sql immutable set search_path = pg_catalog as $$
  select case watched
    when 'musicbrainz_contribution_flags' then case when row_value ->> 'target_kind' = 'album'
      then jsonb_build_array(row_value -> 'source', row_value -> 'reason') end
    when 'local_album_musicbrainz_leftovers' then jsonb_build_array(row_value -> 'folder', row_value -> 'outcome')
    when 'local_album_musicbrainz_corrections' then jsonb_build_array(
      row_value -> 'correction_count', row_value -> 'auto_count', row_value -> 'review_count',
      row_value -> 'review_whole')
    when 'local_album_musicbrainz_correction_groups' then case when row_value ->> 'section' = 'needed'
      then jsonb_build_array(row_value -> 'grouping') end
    when 'local_album_artist_suggestions' then jsonb_build_array(
      row_value -> 'artist_mbid', row_value -> 'found_count', row_value -> 'sampled_count',
      row_value -> 'folder_album', row_value -> 'favoured')
    when 'local_album_release_unlinks' then jsonb_build_array()
    when 'local_album_musicbrainz_release_suggestions' then jsonb_build_array(
      row_value -> 'rank', row_value -> 'release_group_mbid', row_value -> 'title_agrees',
      row_value -> 'tracks_agree', row_value -> 'track_count')
    when 'local_album_musicbrainz_releases' then case row_value ->> 'state'
      when 'release_group' then jsonb_build_array(row_value -> 'release_group_mbid')
      when 'release' then jsonb_build_array(row_value -> 'release_mbid', row_value -> 'disc_position',
                             row_value -> 'track_pairing', row_value -> 'unpaired_release_positions',
                             row_value -> 'no_matching_edition', row_value -> 'signals',
                             row_value -> 'diagnostic') end
    when 'local_album_discogs_lookups' then case
      when row_value ->> 'state' = 'found' or row_value ->> 'mb_needs_update' is not null then jsonb_build_array(
        case when row_value ->> 'state' = 'found' then row_value -> 'discogs_release_id' end,
        row_value -> 'mb_needs_update') end
    when 'local_album_discogs_releases' then jsonb_build_array(row_value -> 'discogs_release_id')
    when 'local_album_tag_exceptions' then case when row_value ->> 'field' = 'bonus_disc'
      then jsonb_build_array(row_value -> 'user_value', row_value -> 'musicbrainz_value') end
  end
$$;

-- Once: the albums whose stored item carries a renamed reason or the edition label, by the index's own rows. Their
-- marks are evaluated album by album; until then the reads name them by the present labels.
do $$
declare selected record;
begin
  for selected in
    select items.library_id, items.album_id
    from library.problematic_index_items items
    where items.album_id is not null
      and items.item -> 'problem_reasons' ?| array['Album not found', 'MusicBrainz has no info',
        'MusicBrainz: artist undecided', 'MBID: Edition missing on MusicBrainz']
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id);
  end loop;
end $$;
