-- depends on: 0434_mark_edition_gap_albums_for_problematic_index.sql
-- MusicBrainz Delivery 2: an album matched to a rare edition lists "MBID: Rare edition" in the Problematic Files
-- index: its decided MusicBrainz release is a bootleg or a pseudo-release, or its Discogs release (a found lookup or
-- a kept fallback) is an unofficial release. An album of one file the matcher found to hold a whole release (its
-- decision's 'whole_release_in_one_file' signal) lists "Album in one file: split suggested".
--
-- Its inputs mark the album through the journal the index drains (0188), in the writer's own transaction:
--   * the album's decision: 0393's trigger already watches it, now also its signals;
--   * the release's status: 0434's trigger on releases, now also comparing the status;
--   * the album's Discogs release: 0393's trigger, on the two tables that name it;
--   * that release's formats: the albums that name it, through 0404's indexes on both tables by release.
-- An update that changes nothing read marks nothing. The albums the label may list now are marked once below: that
-- recomputes their items, and infers nothing from the data.

-- 0434's body with the decision's signals and the album's Discogs release.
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
                             row_value -> 'no_matching_edition', row_value -> 'signals') end
    when 'local_album_discogs_lookups' then case when row_value ->> 'state' = 'found'
      then jsonb_build_array(row_value -> 'discogs_release_id') end
    when 'local_album_discogs_releases' then jsonb_build_array(row_value -> 'discogs_release_id')
  end
$$;

do $$
declare
  watched text;
  operation text;
begin
  foreach watched in array array['local_album_discogs_lookups', 'local_album_discogs_releases'] loop
    foreach operation in array array['insert', 'update', 'delete'] loop
      execute format('drop trigger if exists %I on library.%I', watched || '_problematic_' || operation, watched);
      execute format(
        'create trigger %I after %s on library.%I referencing %s for each statement'
        ' execute function library.mark_musicbrainz_label_albums()',
        watched || '_problematic_' || operation, operation, watched,
        case operation when 'insert' then 'new table as new_rows'
                       when 'delete' then 'old table as old_rows'
                       else 'old table as old_rows new table as new_rows' end);
    end loop;
  end loop;
end $$;

-- 0434's body, also when a release's status changes.
create or replace function library.mark_edition_gap_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed uuid[];
  selected record;
begin
  -- Each branch names only the transition tables its own trigger has.
  if tg_op = 'INSERT' then
    select array_agg(new_rows.mbid) into changed from new_rows;
  else
    select array_agg(new_rows.mbid) into changed from new_rows join old_rows using (mbid)
    where old_rows.media is distinct from new_rows.media or old_rows.status is distinct from new_rows.status;
  end if;
  for selected in
    select distinct albums.library_id, albums.id
    from library.local_album_musicbrainz_releases decisions
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.release_mbid = any(changed) and decisions.state = 'release'
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end $$;
revoke all on function library.mark_edition_gap_albums() from public;

-- Marks the albums naming a Discogs release whose formats are stored or change.
create or replace function library.mark_rare_discogs_release_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed bigint[];
  selected record;
begin
  if tg_op = 'INSERT' then
    select array_agg(new_rows.id) into changed from new_rows;
  else
    select array_agg(new_rows.id) into changed from new_rows join old_rows using (id)
    where old_rows.formats is distinct from new_rows.formats;
  end if;
  for selected in
    select albums.library_id, albums.id
    from library.local_album_discogs_lookups lookups
    join library.local_albums albums
      on albums.library_id = lookups.library_id and albums.album_key = lookups.album_key
    where lookups.discogs_release_id = any(changed) and lookups.state = 'found'
    union
    select albums.library_id, albums.id
    from library.local_album_discogs_releases kept
    join library.local_albums albums
      on albums.library_id = kept.library_id and albums.album_key = kept.album_key
    where kept.discogs_release_id = any(changed)
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end $$;
revoke all on function library.mark_rare_discogs_release_albums() from public;

drop trigger if exists discogs_releases_problematic_insert on integration.discogs_releases;
create trigger discogs_releases_problematic_insert after insert on integration.discogs_releases
  referencing new table as new_rows
  for each statement execute function library.mark_rare_discogs_release_albums();
drop trigger if exists discogs_releases_problematic_update on integration.discogs_releases;
create trigger discogs_releases_problematic_update after update on integration.discogs_releases
  referencing old table as old_rows new table as new_rows
  for each statement execute function library.mark_rare_discogs_release_albums();

-- Once: the albums on a rare edition, or of one file holding a whole release, now.
do $$
declare selected record;
begin
  for selected in
    select albums.library_id, albums.id
    from library.local_album_musicbrainz_releases decisions
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.state = 'release' and 'whole_release_in_one_file' = any(decisions.signals)
    union
    select albums.library_id, albums.id
    from library.local_album_musicbrainz_releases decisions
    join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.state = 'release' and lower(releases.status) in ('bootleg', 'pseudo-release')
    union
    select albums.library_id, albums.id
    from integration.discogs_releases releases
    join library.local_album_discogs_lookups lookups
      on lookups.discogs_release_id = releases.id and lookups.state = 'found'
    join library.local_albums albums
      on albums.library_id = lookups.library_id and albums.album_key = lookups.album_key
    where releases.formats @> '[{"descriptions": ["Unofficial Release"]}]'
    union
    select albums.library_id, albums.id
    from integration.discogs_releases releases
    join library.local_album_discogs_releases kept on kept.discogs_release_id = releases.id
    join library.local_albums albums
      on albums.library_id = kept.library_id and albums.album_key = kept.album_key
    where releases.formats @> '[{"descriptions": ["Unofficial Release"]}]'
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
