-- depends on: 0524_keep_every_musicbrainz_label_input.sql
-- depends on: 0600_create_local_album_types.sql
-- "MBID: Unknown album type" belongs to a matched album only: one MusicBrainz was not matched for has the labels of the
-- missing match instead (music_app/services/musicbrainz_problem_labels.py).
-- 1. An album's match with a release group alone is an input of its labels now, so gaining or losing one marks the album
--    for the Problematic Files index. The function is 0524's body with that one case added. A later migration that
--    replaces it starts from this body.
-- 2. Once: the unmatched albums without a type are marked, and the next pass takes the label off their rows. Marks only.
-- Rollback: re-run 0524's create or replace function.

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
                             row_value -> 'no_matching_edition', row_value -> 'signals', row_value -> 'diagnostic')
      when row_value ->> 'state' = 'release_group' then jsonb_build_array('release_group') end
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

insert into library.problematic_index_dirty_albums (library_id, album_id)
select albums.library_id, albums.id
from library.local_album_types types
join library.local_albums albums on albums.id = types.album_id
where types.album_type = 'unknown'
  and not exists (select 1 from library.local_album_musicbrainz_releases decisions
                  where decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
                    and decisions.state in ('release', 'release_group'))
order by 1, 2
on conflict (library_id, album_id) do nothing;
