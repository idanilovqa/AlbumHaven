-- depends on: 0434_mark_edition_gap_albums_for_problematic_index.sql
-- MusicBrainz Delivery 2, album grouping: a local album that is the bonus disc of another local album's edition.
--
-- The release matcher decides such an album on that edition with its disc position (0190) and the diagnostic
-- 'bonus_disc_of_local_album' (album_bonus_discs), which a release decision may now carry. Problematic Files lists it as "MBID: Bonus disc of another
-- album" until the Edits Queue item that adds the disc to the main album is applied, and Album Details names the
-- main album. The diagnostic is one of the decision's columns the album's labels read, so 0434's trigger on the
-- decisions marks the album when it changes. Dismissing that item stores a 'bonus_disc' exception on the bonus
-- album (the Edits Queue's field), which ends the label, so the exceptions table marks its album too; its other
-- fields say nothing about the labels and mark nothing.
--
-- Data only for new decisions: no album holds this diagnostic before the matcher writes it, so nothing is marked
-- or re-indexed here and nothing is inferred from existing rows.

alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_diagnostic_check;

alter table library.local_album_musicbrainz_releases
  add constraint local_album_musicbrainz_releases_diagnostic_check check (
    diagnostic is null
    or diagnostic in ('no_title_match', 'tracks_differ', 'title_only', 'budget_exhausted', 'artist_differs',
                      'duplicate', 'musicbrainz_tracklist_malformed', 'bonus_disc_of_local_album')
  );

-- 0190's state check kept every release decision's diagnostic null; a release may now name this one, the only
-- diagnostic that describes a decided release rather than why none was decided.
alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_check;

alter table library.local_album_musicbrainz_releases
  add constraint local_album_musicbrainz_releases_check check (
    (state = 'release' and release_group_mbid is not null and release_mbid is not null
     and (diagnostic is null or (diagnostic = 'bonus_disc_of_local_album' and disc_position is not null)))
    or (state = 'release_group' and release_group_mbid is not null and release_mbid is null and diagnostic is null)
    or (state = 'unresolved' and release_group_mbid is null and release_mbid is null and diagnostic is not null
        and diagnostic <> 'bonus_disc_of_local_album')
  );

-- 0434's body, with the decision's diagnostic among the columns the labels read.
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
                             row_value -> 'no_matching_edition', row_value -> 'diagnostic') end
    when 'local_album_tag_exceptions' then case when row_value ->> 'field' = 'bonus_disc'
      then jsonb_build_array(row_value -> 'user_value', row_value -> 'musicbrainz_value') end
  end
$$;

do $$
declare operation text;
begin
  foreach operation in array array['insert', 'update', 'delete'] loop
    execute format('drop trigger if exists %I on library.local_album_tag_exceptions',
                   'local_album_tag_exceptions_problematic_' || operation);
    execute format(
      'create trigger %I after %s on library.local_album_tag_exceptions referencing %s for each statement'
      ' execute function library.mark_musicbrainz_label_albums()',
      'local_album_tag_exceptions_problematic_' || operation, operation,
      case operation when 'insert' then 'new table as new_rows'
                     when 'delete' then 'old table as old_rows'
                     else 'old table as old_rows new table as new_rows' end);
  end loop;
end $$;
