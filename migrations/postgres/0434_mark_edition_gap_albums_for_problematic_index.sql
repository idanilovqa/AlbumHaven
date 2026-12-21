-- depends on: 0430_mark_unlinked_albums_for_problematic_index.sql
-- MusicBrainz Delivery 2: an album decided on an exact edition lists in the Problematic Files index the edition's
-- tracks its files lack ("MBID: Missing tracks"), its audio discs no file holds ("MBID: Missing CD"; a video disc no
-- file holds is a bonus disc and no problem), read from the decision's stored pairing (0410) and the release's discs.
-- The same inputs give three more: a best-fit decision (no edition matches) lists the release tracks several local
-- tracks add up to ("MBID: No matching edition"), an exact edition's track several files hold as its parts lists
-- them with their summed length ("MBID: Tracks need combining"), and a release repeating one title and one length to
-- the second (a length copied on MusicBrainz) is "MBID: Remote info update needed".
--
-- Their inputs mark the album through the journal the index drains (0188), in the writer's own transaction:
--   * the album's decision: 0393's trigger, with one more watched table and the columns the labels read;
--   * another album's decision on the same release, which may hold a disc this album lacks: the albums decided on
--     the release, found through 0190's index on decisions by release;
--   * the release's discs: the albums decided on it, through the same index.
-- An update that changes nothing read marks nothing. The albums any of the three may list now are marked once
-- below: that recomputes their items, and infers nothing from the data.

-- 0430's body with the decisions (each column the labels read).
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
                             row_value -> 'no_matching_edition') end
  end
$$;

do $$
declare operation text;
begin
  foreach operation in array array['insert', 'update', 'delete'] loop
    execute format('drop trigger if exists %I on library.local_album_musicbrainz_releases',
                   'local_album_musicbrainz_releases_problematic_' || operation);
    execute format(
      'create trigger %I after %s on library.local_album_musicbrainz_releases referencing %s for each statement'
      ' execute function library.mark_musicbrainz_label_albums()',
      'local_album_musicbrainz_releases_problematic_' || operation, operation,
      case operation when 'insert' then 'new table as new_rows'
                     when 'delete' then 'old table as old_rows'
                     else 'old table as old_rows new table as new_rows' end);
  end loop;
end $$;

-- Marks the albums decided on a release whose decisions come, go, or change their release or disc.
create or replace function library.mark_edition_sibling_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  releases uuid[];
  selected record;
begin
  -- Each branch names only the transition tables its own trigger has.
  if tg_op = 'INSERT' then
    select array_agg(new_rows.release_mbid) into releases from new_rows where new_rows.state = 'release';
  elsif tg_op = 'DELETE' then
    select array_agg(old_rows.release_mbid) into releases from old_rows where old_rows.state = 'release';
  else
    select array_agg(changed.release_mbid) into releases
    from new_rows join old_rows using (library_id, album_key)
    cross join lateral (values (old_rows.release_mbid), (new_rows.release_mbid)) changed(release_mbid)
    where (old_rows.state, old_rows.release_mbid, old_rows.disc_position)
          is distinct from (new_rows.state, new_rows.release_mbid, new_rows.disc_position);
  end if;
  for selected in
    select distinct albums.library_id, albums.id
    from library.local_album_musicbrainz_releases decisions
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.release_mbid = any(releases) and decisions.state = 'release'
      and decisions.disc_position is not null
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end $$;
revoke all on function library.mark_edition_sibling_albums() from public;

do $$
declare operation text;
begin
  foreach operation in array array['insert', 'update', 'delete'] loop
    execute format('drop trigger if exists %I on library.local_album_musicbrainz_releases',
                   'local_album_musicbrainz_releases_edition_siblings_' || operation);
    execute format(
      'create trigger %I after %s on library.local_album_musicbrainz_releases referencing %s for each statement'
      ' execute function library.mark_edition_sibling_albums()',
      'local_album_musicbrainz_releases_edition_siblings_' || operation, operation,
      case operation when 'insert' then 'new table as new_rows'
                     when 'delete' then 'old table as old_rows'
                     else 'old table as old_rows new table as new_rows' end);
  end loop;
end $$;

-- Marks the albums decided on a release whose discs are stored or change.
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
    where old_rows.media is distinct from new_rows.media;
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

drop trigger if exists musicbrainz_releases_problematic_insert on integration.musicbrainz_releases;
create trigger musicbrainz_releases_problematic_insert after insert on integration.musicbrainz_releases
  referencing new table as new_rows
  for each statement execute function library.mark_edition_gap_albums();
drop trigger if exists musicbrainz_releases_problematic_update on integration.musicbrainz_releases;
create trigger musicbrainz_releases_problematic_update after update on integration.musicbrainz_releases
  referencing old table as old_rows new table as new_rows
  for each statement execute function library.mark_edition_gap_albums();

-- Once: the albums decided on an edition that may lack a track or a disc, sum tracks or repeat a length now.
do $$
declare selected record;
begin
  for selected in
    select albums.library_id, albums.id
    from library.local_album_musicbrainz_releases decisions
    join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.state = 'release'
      and (not decisions.no_matching_edition
           and (exists (select 1 from jsonb_array_elements(decisions.unpaired_release_positions) unpaired(pair)
                        where not (pair ? 'track_number'))
                or jsonb_array_length(coalesce(releases.media, '[]'::jsonb)) > 1)
           or jsonb_array_length(decisions.track_pairing) > (
                select count(distinct (pair ->> 'release_disc', pair ->> 'release_position'))
                from jsonb_array_elements(decisions.track_pairing) pairs(pair))
           or exists (select 1
                      from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) media(medium)
                      cross join lateral jsonb_array_elements(coalesce(medium -> 'tracks', '[]'::jsonb)) tracks(track)
                      where (track ->> 'length')::numeric > 0
                      group by library.duplicate_identity_text(track ->> 'title'),
                               round((track ->> 'length')::numeric / 1000)
                      having count(*) > 1))
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
