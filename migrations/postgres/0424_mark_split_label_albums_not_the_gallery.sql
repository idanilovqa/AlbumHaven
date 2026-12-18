-- depends on: 0398_create_series_tree_projection.sql
-- MusicBrainz Delivery 2, row 12: a change to a split label marks the albums whose label it can
-- change, never the whole gallery. 0258 bumped the library's gallery generation for any such change,
-- so assigning one album made the next read rebuild every album of the library.
--
-- The same statement triggers now journal albums through library.mark_relation_album_dirty (0398),
-- the per-album journal the scoped publication reads, which republishes each marked album with its
-- label. Labels step down when two groups of one artist would read the same, so a change to one album
-- can relabel the artist's other albums: the marks cover every album of each split artist it touches,
-- read through the artist and identity indexes, never the library.
-- - an album identity added, removed or naming another artist: the albums of that album's split artist;
-- - an artist entering or leaving the per_album state: that artist's albums;
-- - a MusicBrainz artist changing its disambiguation, area or type, or a country of it changing: the
--   albums of each split artist with an album that names it.
-- A re-check that changes none of these marks nothing. No stored value is read or inferred beyond
-- the rows a statement changed; there is no backfill.

create or replace function library.invalidate_gallery_projection_split_labels()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed_sql text;
  artists_sql text;
  selected record;
begin
  if TG_TABLE_NAME = 'local_artist_musicbrainz_matches' then
    changed_sql := case TG_OP
      when 'UPDATE' then 'select n.library_id, n.local_artist_id as artist_id from gallery_old_rows o
                          join gallery_new_rows n using (id)
                          where (o.state = ''per_album'') is distinct from (n.state = ''per_album'')'
      when 'INSERT' then 'select library_id, local_artist_id as artist_id from gallery_new_rows
                          where state = ''per_album'''
      else 'select library_id, local_artist_id as artist_id from gallery_old_rows where state = ''per_album''' end;
    artists_sql := changed_sql;
  elsif TG_TABLE_NAME = 'local_album_artist_identities' then
    changed_sql := case TG_OP
      when 'UPDATE' then 'select n.library_id, n.album_key from gallery_old_rows o join gallery_new_rows n
                          on n.library_id = o.library_id and n.album_key = o.album_key
                          where o.artist_mbid is distinct from n.artist_mbid'
      when 'INSERT' then 'select library_id, album_key from gallery_new_rows'
      else 'select library_id, album_key from gallery_old_rows' end;
    -- Only a per_album artist's albums carry a label.
    artists_sql := 'select albums.library_id, albums.artist_id from (' || changed_sql || ') changed
      join library.local_albums albums on albums.library_id = changed.library_id and albums.album_key = changed.album_key
      join library.local_artist_musicbrainz_matches matches
        on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
       and matches.state = ''per_album''';
  else
    if TG_TABLE_NAME = 'musicbrainz_artists' then
      changed_sql := case TG_OP
        when 'UPDATE' then 'select n.mbid from gallery_old_rows o join gallery_new_rows n using (mbid)
                            where (o.disambiguation, o.area_name, o.artist_kind)
                                  is distinct from (n.disambiguation, n.area_name, n.artist_kind)'
        else 'select null::uuid as mbid where false' end;
    else  -- musicbrainz_artist_countries
      changed_sql := case TG_OP
        when 'UPDATE' then 'select n.artist_mbid as mbid from gallery_old_rows o join gallery_new_rows n
                            using (artist_mbid, country_code)
                            where o.country_name is distinct from n.country_name'
        when 'INSERT' then 'select artist_mbid as mbid from gallery_new_rows'
        else 'select artist_mbid as mbid from gallery_old_rows' end;
    end if;
    -- The split artists with an album that names one of these MusicBrainz artists.
    artists_sql := 'select albums.library_id, albums.artist_id from (' || changed_sql || ') changed
      join library.local_album_artist_identities identities on identities.artist_mbid = changed.mbid
      join library.local_albums albums on albums.library_id = identities.library_id and albums.album_key = identities.album_key
      join library.local_artist_musicbrainz_matches matches
        on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
       and matches.state = ''per_album''';
  end if;
  for selected in execute 'select distinct albums.library_id, albums.id from (
      select distinct library_id, artist_id from (' || artists_sql || ') found) artists
      join library.local_albums albums on albums.artist_id = artists.artist_id
       and albums.library_id = artists.library_id'
  loop
    perform library.mark_relation_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end;
$$;
revoke all on function library.invalidate_gallery_projection_split_labels() from public;
