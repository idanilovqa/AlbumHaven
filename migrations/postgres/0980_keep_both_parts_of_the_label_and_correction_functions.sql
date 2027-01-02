-- depends on: 0512_correct_tags_from_web_pages.sql
-- depends on: 0524_keep_every_musicbrainz_label_input.sql
-- depends on: 0958_mark_albums_whose_musicbrainz_label_was_renamed.sql
-- depends on: 0969_ask_for_a_songs_discogs_match_by_its_album.sql
-- MusicBrainz Delivery 3: two functions that Delivery 2 and Delivery 3 each replace whole, with the parts of both. The
-- one applied last had left the other's out, whichever that was, so this follows all four.
--
-- 1. library.musicbrainz_label_input: 0958's body, which reads a decided release group too, and 0524's research answers
--    and web facts. Without those two an answer or a fact marks no album for the Problematic Files index.
-- 2. library.mark_discogs_correction_album: 0969's body, which asks for an album's Discogs match by key, and 0512's web
--    page whose tracks are paired with the album's files, asked by its key as well (web_release_pages_pairs_idx). An
--    album may have several such pages, so one is enough. Without it a changed tag of an album corrected by a web page
--    alone is not compared again.
--
-- A later migration that replaces either function starts from this body. No stored row is changed and nothing is marked.
-- Rollback: run 0958's and 0969's functions again.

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

create or replace function library.mark_discogs_correction_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'discogs_releases' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id
    from (select fallback.library_id, fallback.album_key from library.local_album_discogs_releases fallback
          where fallback.discogs_release_id = new.id
          union
          select lookup.library_id, lookup.album_key from library.local_album_discogs_lookups lookup
          where lookup.discogs_release_id = new.id and lookup.state = 'found') linked
    join library.local_albums albums
      on albums.library_id = linked.library_id and albums.album_key = linked.album_key;
  elsif TG_TABLE_NAME = 'local_tracks' and TG_OP = 'UPDATE' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.id in (old.album_id, new.album_id)
      and coalesce(
        (select true from library.local_album_discogs_releases fallback
         where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key),
        (select true from library.local_album_discogs_lookups lookup
         where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
           and lookup.state = 'found'),
        (select true from library.web_release_pages pages
         where pages.library_id = albums.library_id and pages.album_key = albums.album_key
           and pages.file_pairs is not null limit 1), false);
  elsif TG_TABLE_NAME = 'local_tracks' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.id in (select changed.album_id from discogs_changed_rows changed)
      and coalesce(
        (select true from library.local_album_discogs_releases fallback
         where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key),
        (select true from library.local_album_discogs_lookups lookup
         where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
           and lookup.state = 'found'),
        (select true from library.web_release_pages pages
         where pages.library_id = albums.library_id and pages.album_key = albums.album_key
           and pages.file_pairs is not null limit 1), false);
  elsif TG_TABLE_NAME = 'local_albums' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select new.id
    where coalesce(
        (select true from library.local_album_discogs_releases fallback
         where fallback.library_id = new.library_id and fallback.album_key = new.album_key),
        (select true from library.local_album_discogs_lookups lookup
         where lookup.library_id = new.library_id and lookup.album_key = new.album_key
           and lookup.state = 'found'),
        (select true from library.web_release_pages pages
         where pages.library_id = new.library_id and pages.album_key = new.album_key
           and pages.file_pairs is not null limit 1), false);
  elsif TG_TABLE_NAME = 'local_artists' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.id in (
        select credited.id from library.local_albums credited where credited.artist_id = new.id
        union
        select tracks.album_id from library.local_tracks tracks where tracks.artist_id = new.id)
      and coalesce(
        (select true from library.local_album_discogs_releases fallback
         where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key),
        (select true from library.local_album_discogs_lookups lookup
         where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
           and lookup.state = 'found'),
        (select true from library.web_release_pages pages
         where pages.library_id = albums.library_id and pages.album_key = albums.album_key
           and pages.file_pairs is not null limit 1), false);
  elsif TG_OP = 'DELETE' then  -- local_album_discogs_releases or _lookups: the album lost its release
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.library_id = old.library_id and albums.album_key = old.album_key;
  else
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.library_id = new.library_id and albums.album_key = new.album_key;
  end if;
  return null;
end;
$$;
revoke all on function library.mark_discogs_correction_album() from public;
