-- depends on: 0512_correct_tags_from_web_pages.sql
-- depends on: 0979_mark_corrections_of_changed_songs_once.sql
-- MusicBrainz Delivery 3: an album compared with a web page only (0512) is marked to be compared again when its songs
-- change, their lengths alone included. 0979 replaced the per-song triggers that marked it by one trigger per statement,
-- whose function knows MusicBrainz and Discogs only. That function is replaced whole, with this one condition added;
-- its trigger stays. Changes no rows.
--
-- Rollback: restore the function of 0979.
create or replace function library.mark_correction_albums_of_changed_songs()
returns trigger language plpgsql security definer
-- A session keeps the plan its first call made, often for one song. Neither may that plan read every album (no
-- sequential scan), nor compare each old row with each new one (a full join is never a nested loop; the two sides
-- of an update hold the same songs, so it finds what a plain join finds).
set search_path = pg_catalog set enable_seqscan = off as $$
begin
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select album.id
  from (
    select sides.album_id, bool_or(changed.beside_length) as beside_length
    from (
      select o.album_id as old_album_id, n.album_id as new_album_id,
             (o.title, o.artist_id, o.album_id, o.disc_number, o.track_number)
               is distinct from (n.title, n.artist_id, n.album_id, n.disc_number, n.track_number) as beside_length
      from correction_old_songs o full join correction_new_songs n using (id)
      where (o.title, o.artist_id, o.album_id, o.disc_number, o.track_number, o.duration_seconds)
        is distinct from (n.title, n.artist_id, n.album_id, n.disc_number, n.track_number, n.duration_seconds)
    ) changed
    cross join lateral (values (changed.old_album_id), (changed.new_album_id)) as sides(album_id)
    where sides.album_id is not null
    group by sides.album_id
  ) marked
  cross join lateral (
    select albums.id, albums.library_id, albums.album_key
    from library.local_albums albums where albums.id = marked.album_id
    offset 0
  ) album
  -- A length alone is compared with Discogs (0428) and with a web page (0512) only.
  where (marked.beside_length and exists (
          select 1 from library.local_album_musicbrainz_releases decision
          where decision.library_id = album.library_id and decision.album_key = album.album_key))
     or coalesce(
          (select true from library.local_album_discogs_releases fallback
           where fallback.library_id = album.library_id and fallback.album_key = album.album_key),
          (select true from library.local_album_discogs_lookups lookup
           where lookup.library_id = album.library_id and lookup.album_key = album.album_key
             and lookup.state = 'found'),
          (select true from library.web_release_pages pages
           where pages.library_id = album.library_id and pages.album_key = album.album_key
             and pages.file_pairs is not null limit 1), false)
  order by album.id;
  return null;
end $$;
revoke all on function library.mark_correction_albums_of_changed_songs() from public;
