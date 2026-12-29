-- depends on: 0404_compare_discogs_only_albums.sql
-- MusicBrainz Delivery 2: a changed song asks for its own album's Discogs match only. What is marked stays the same.
--
-- 0404's function asked "a match by the artist, or one by a lookup" as two EXISTS tests. Before the lookups have
-- statistics PostgreSQL expects few found ones and reads them all, once for each changed song of an album without a
-- match by its artist. Each is now a value read by the table's primary key.
--
-- No row is changed. Rollback: run 0404's function again.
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
           and lookup.state = 'found'), false);
  elsif TG_TABLE_NAME = 'local_tracks' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.id in (select changed.album_id from discogs_changed_rows changed)
      and coalesce(
        (select true from library.local_album_discogs_releases fallback
         where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key),
        (select true from library.local_album_discogs_lookups lookup
         where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
           and lookup.state = 'found'), false);
  elsif TG_TABLE_NAME = 'local_albums' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select new.id
    where coalesce(
        (select true from library.local_album_discogs_releases fallback
         where fallback.library_id = new.library_id and fallback.album_key = new.album_key),
        (select true from library.local_album_discogs_lookups lookup
         where lookup.library_id = new.library_id and lookup.album_key = new.album_key
           and lookup.state = 'found'), false);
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
           and lookup.state = 'found'), false);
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
