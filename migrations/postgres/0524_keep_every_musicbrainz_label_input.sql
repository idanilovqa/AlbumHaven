-- depends on: 0501_show_album_research_answers.sql
-- depends on: 0502_create_web_facts.sql
-- MusicBrainz Delivery 3: library.musicbrainz_label_input once more, whole. 0501 defined it with the research answers
-- and the web facts; a Delivery 2 migration with a lower number that restores the same function from its own body may
-- reach a database after 0501 and would then leave those two out, so an answer or a fact would mark no album for the
-- Problematic Files index. This is 0501's body unchanged: every input an earlier migration reads, and those two. A later
-- migration that replaces the function starts from this body. No stored row is changed and nothing is marked: the
-- inputs of a database that had 0501's body are the same before and after.
-- Rollback: re-run 0501's create or replace function.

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
                             row_value -> 'no_matching_edition', row_value -> 'signals', row_value -> 'diagnostic') end
    when 'local_album_tag_exceptions' then case when row_value ->> 'field' = 'bonus_disc'
      then jsonb_build_array(row_value -> 'user_value', row_value -> 'musicbrainz_value') end
    when 'local_album_discogs_lookups' then case
      when row_value ->> 'state' = 'found' or row_value ->> 'mb_needs_update' is not null then jsonb_build_array(
        case when row_value ->> 'state' = 'found' then row_value -> 'discogs_release_id' end,
        row_value -> 'mb_needs_update') end
    when 'local_album_discogs_releases' then jsonb_build_array(row_value -> 'discogs_release_id')
    when 'research_answers' then case when row_value ->> 'is_current' = 'true'
        and (row_value ->> 'verdict' in ('not_sure', 'not_found')
             or row_value ->> 'verdict' = 'not_same' and row_value ->> 'proposed_release_mbid' is null)
      then jsonb_build_array(row_value -> 'verdict', row_value -> 'reason', row_value -> 'check_note',
                             row_value -> 'sources', row_value -> 'replacements') end
    -- 0502's facts: what the "remote info update needed" labels say a provider lacks.
    when 'web_facts' then case when row_value ->> 'musicbrainz_has_at' is null and row_value ->> 'field' <> 'note'
      then jsonb_build_array(row_value -> 'field', row_value -> 'site', row_value -> 'url') end
  end
$$;
