-- depends on: 0426_mark_artist_undecided_albums_for_problematic_index.sql
-- MusicBrainz Delivery 2, row 8: an album unlinked from MusicBrainz (0271) is listed under "Data Correction Needed" in
-- the Problematic Files index, with the release groups suggested for it (0427's, the ones MusicBrainz Info lists),
-- until a match is picked.
--
-- The index keeps them in the album's item (musicbrainz_problem_labels), and their inputs mark the album through the
-- journal the index drains (0188), in the writer's own transaction:
--   * the unlink itself, and its end when a match is picked: 0393's trigger, with one more watched table;
--   * the album's suggested release groups: the same trigger, with another;
--   * a suggested release group's shown title or year: the albums it is suggested for, found through the new
--     index on suggestions by release group.
-- An update that changes nothing shown marks nothing. The albums unlinked now are marked once below: that recomputes
-- their items, and infers nothing from the data.

create index if not exists local_album_musicbrainz_release_suggestions_group_idx
  on library.local_album_musicbrainz_release_suggestions (release_group_mbid);

-- 0426's body with the unlinks (only their presence is shown) and the suggestions (each shown column).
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
  end
$$;

do $$
declare
  watched text;
  operation text;
begin
  foreach watched in array array['local_album_release_unlinks', 'local_album_musicbrainz_release_suggestions'] loop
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

-- Marks the albums a release group is suggested for when its shown title or year changes.
create or replace function library.mark_suggested_release_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  for selected in
    select distinct albums.library_id, albums.id
    from (select n.mbid from old_rows o join new_rows n using (mbid)
          where (o.title, o.first_release_date) is distinct from (n.title, n.first_release_date)) changed
    join library.local_album_musicbrainz_release_suggestions suggestions
      on suggestions.release_group_mbid = changed.mbid
    join library.local_albums albums
      on albums.library_id = suggestions.library_id and albums.album_key = suggestions.album_key
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end $$;
revoke all on function library.mark_suggested_release_albums() from public;

drop trigger if exists musicbrainz_release_groups_problematic_update on integration.musicbrainz_release_groups;
create trigger musicbrainz_release_groups_problematic_update after update on integration.musicbrainz_release_groups
  referencing old table as old_rows new table as new_rows
  for each statement execute function library.mark_suggested_release_albums();

-- Once: the albums unlinked now (only those the user unlinked by hand).
do $$
declare selected record;
begin
  for selected in
    select albums.library_id, albums.id from library.local_album_release_unlinks unlinks
    join library.local_albums albums on albums.library_id = unlinks.library_id and albums.album_key = unlinks.album_key
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
