-- depends on: 0439_mark_bonus_disc_albums_for_problematic_index.sql
-- depends on: 0454_mark_editions_musicbrainz_lacks_for_problematic_index.sql
-- MusicBrainz Delivery 2: 0450 rebuilt library.musicbrainz_label_input from 0434's body, so it lost what 0439 had
-- added, and 0454 kept 0450's body: a decision's 'diagnostic' (a bonus disc or a boxset part of other local albums)
-- among the values a change of local_album_musicbrainz_releases is compared on, and the 'bonus_disc' exceptions of
-- local_album_tag_exceptions, whose 0439 triggers still run. Since 0450 a changed diagnostic, and a dismissed or
-- restored bonus-disc Edits Queue item, marked no album, so the Problematic Files index kept the album's old
-- "MBID: Bonus disc of another album" until something else marked it. This is 0454's body with both again.
-- An update that changes nothing read marks nothing. The albums whose items may have been left behind are marked
-- once below, by key: that recomputes their items and infers nothing from the data. They are those whose decision
-- carries a diagnostic, those holding a bonus-disc exception, and those whose stored item still lists the label:
-- a diagnostic that went away since 0450 left exactly that item behind. 'boxset_part_of_local_albums' feeds no
-- label of its own; "MBID: Bonus disc of another album" is the one label a diagnostic gives.
-- Rollback: re-run 0454's create or replace function.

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
    when 'local_album_musicbrainz_releases' then case when row_value ->> 'state' = 'release'
      then jsonb_build_array(row_value -> 'release_mbid', row_value -> 'disc_position',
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

-- Once: the albums whose decision carries a diagnostic, those holding a bonus-disc exception, and those whose
-- stored Problematic Files item still lists the bonus-disc label.
do $$
declare selected record;
begin
  for selected in
    select albums.library_id, albums.id
    from library.local_album_musicbrainz_releases decisions
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.diagnostic is not null
    union
    select albums.library_id, albums.id
    from library.local_album_tag_exceptions exceptions
    join library.local_albums albums
      on albums.library_id = exceptions.library_id and albums.album_key = exceptions.album_key
    where exceptions.field = 'bonus_disc'
    union
    select items.library_id, items.album_id
    from library.problematic_index_items items
    where items.album_id is not null
      and items.item -> 'problem_reasons' ? 'MBID: Bonus disc of another album'
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
