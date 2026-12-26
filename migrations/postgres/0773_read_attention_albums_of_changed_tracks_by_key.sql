-- depends on: 0369_count_musicbrainz_artist_present_albums.sql
-- The artists of the albums that gained or lost a track, as in 0369: the same artists, refreshed in the same order.
-- 0369 joined the changed album ids to library.local_albums by an estimated count, so a change of a few dozen
-- tracks could read every album of the library. Each album is now read by its id (lateral ... offset 0 keeps the
-- lookup per album, whatever the estimate says). The triggers stay 0369's.
create or replace function library.capture_musicbrainz_attention_track_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  if tg_op = 'INSERT' then
    for selected in
      select distinct owners.library_id, owners.artist_id
      from (select distinct album_id from attention_new_tracks) tracks
      cross join lateral (
        select albums.library_id, albums.artist_id from library.local_albums albums
        where albums.id = tracks.album_id and albums.artist_id is not null
        offset 0) owners
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct owners.library_id, owners.artist_id
      from (select distinct album_id from attention_old_tracks) tracks
      cross join lateral (
        select albums.library_id, albums.artist_id from library.local_albums albums
        where albums.id = tracks.album_id and albums.artist_id is not null
        offset 0) owners
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  else
    for selected in
      with changed as (
        select o.album_id as old_album_id, n.album_id as new_album_id
        from attention_old_tracks o full join attention_new_tracks n using (id)
        where o.album_id is distinct from n.album_id
      ), album_ids as (
        select old_album_id as album_id from changed union select new_album_id from changed
      )
      select distinct owners.library_id, owners.artist_id
      from album_ids
      cross join lateral (
        select albums.library_id, albums.artist_id from library.local_albums albums
        where albums.id = album_ids.album_id and albums.artist_id is not null
        offset 0) owners
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  end if;
  return null;
end $$;
revoke all on function library.capture_musicbrainz_attention_track_changes() from public;
