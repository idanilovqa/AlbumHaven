-- depends on: 0424_mark_split_label_albums_not_the_gallery.sql
-- MusicBrainz Delivery 2, row 12: the Problematic Files index stores "MusicBrainz: artist undecided".
--
-- The label and its candidate artists were laid only over a list the index did not serve, so a library the index
-- serves never showed them. The index now keeps them in the album's item (musicbrainz_problem_labels), and their
-- inputs mark the album through the journal the index drains (0188), in the writer's own transaction:
--   * the album's suggestions (0259): 0393's trigger, with one more watched table;
--   * the shown details of a suggested MusicBrainz artist (name, description, kind, country): the albums it is
--     suggested for, found through the new index on suggestions by artist;
--   * the artist's per_album state and the album's chosen identity: already marked, album by album, by 0424.
-- An update that changes nothing shown marks nothing. The albums that have suggestions now are marked once below:
-- that recomputes their items, and infers nothing from the data.

create index if not exists local_album_artist_suggestions_artist_idx
  on library.local_album_artist_suggestions (artist_mbid);

-- 0393's body with the suggestions: every column the candidates show.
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
  end
$$;

do $$
declare operation text;
begin
  foreach operation in array array['insert', 'update', 'delete'] loop
    execute format('drop trigger if exists %I on library.local_album_artist_suggestions',
                   'local_album_artist_suggestions_problematic_' || operation);
    execute format(
      'create trigger %I after %s on library.local_album_artist_suggestions referencing %s for each statement'
      ' execute function library.mark_musicbrainz_label_albums()',
      'local_album_artist_suggestions_problematic_' || operation, operation,
      case operation when 'insert' then 'new table as new_rows'
                     when 'delete' then 'old table as old_rows'
                     else 'old table as old_rows new table as new_rows' end);
  end loop;
end $$;

-- Marks the albums a changed MusicBrainz artist is suggested for: its shown name, description or kind, or one of
-- its countries (the candidate shows the first).
create or replace function library.mark_suggested_artist_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed_sql text;
  selected record;
begin
  if tg_table_name = 'musicbrainz_artists' then
    changed_sql := 'select n.mbid from old_rows o join new_rows n using (mbid)
                    where (o.canonical_name, o.disambiguation, o.artist_kind)
                          is distinct from (n.canonical_name, n.disambiguation, n.artist_kind)';
  else  -- musicbrainz_artist_countries
    changed_sql := case tg_op
      when 'INSERT' then 'select artist_mbid as mbid from new_rows'
      when 'DELETE' then 'select artist_mbid as mbid from old_rows'
      else 'select artist_mbid as mbid from (
              (select artist_mbid, country_code from new_rows except select artist_mbid, country_code from old_rows)
              union all
              (select artist_mbid, country_code from old_rows except select artist_mbid, country_code from new_rows)
            ) moved' end;
  end if;
  for selected in execute 'select distinct albums.library_id, albums.id
      from (select distinct mbid from (' || changed_sql || ') found) changed
      join library.local_album_artist_suggestions suggestions on suggestions.artist_mbid = changed.mbid
      join library.local_albums albums
        on albums.library_id = suggestions.library_id and albums.album_key = suggestions.album_key'
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end $$;
revoke all on function library.mark_suggested_artist_albums() from public;

drop trigger if exists musicbrainz_artists_problematic_update on integration.musicbrainz_artists;
create trigger musicbrainz_artists_problematic_update after update on integration.musicbrainz_artists
  referencing old table as old_rows new table as new_rows
  for each statement execute function library.mark_suggested_artist_albums();
drop trigger if exists musicbrainz_artist_countries_problematic_insert on integration.musicbrainz_artist_countries;
create trigger musicbrainz_artist_countries_problematic_insert after insert on integration.musicbrainz_artist_countries
  referencing new table as new_rows
  for each statement execute function library.mark_suggested_artist_albums();
drop trigger if exists musicbrainz_artist_countries_problematic_update on integration.musicbrainz_artist_countries;
create trigger musicbrainz_artist_countries_problematic_update after update on integration.musicbrainz_artist_countries
  referencing old table as old_rows new table as new_rows
  for each statement execute function library.mark_suggested_artist_albums();
drop trigger if exists musicbrainz_artist_countries_problematic_delete on integration.musicbrainz_artist_countries;
create trigger musicbrainz_artist_countries_problematic_delete after delete on integration.musicbrainz_artist_countries
  referencing old table as old_rows
  for each statement execute function library.mark_suggested_artist_albums();

-- Once: the albums that have suggestions now (a handful: only a split name's undecided albums have any).
do $$
declare selected record;
begin
  for selected in
    select distinct albums.library_id, albums.id from library.local_album_artist_suggestions suggestions
    join library.local_albums albums
      on albums.library_id = suggestions.library_id and albums.album_key = suggestions.album_key
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
