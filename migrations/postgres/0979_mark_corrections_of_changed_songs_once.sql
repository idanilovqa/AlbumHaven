-- depends on: 0260_bound_musicbrainz_correction_reads.sql
-- depends on: 0428_keep_discogs_artist_header_details.sql
-- depends on: 0969_ask_for_a_songs_discogs_match_by_its_album.sql
-- A change of a song's title, artist, album or numbers marks its album to be compared again with its MusicBrainz
-- release (0260), and those or its length with its Discogs release (0404, 0428). Both triggers ran once per song, so
-- an edit of 150 songs asked for the same album 300 times and left 300 marks. One trigger now runs once per
-- statement and leaves one mark per album: for the same changes, under the same conditions, in the same transaction.
--
-- Inserted and deleted songs, disc names, broken files and every other table keep their triggers, and
-- library.mark_musicbrainz_correction_album() and library.mark_discogs_correction_album() stay as they are.
-- Changes no rows.
--
-- Rollback: create the two triggers of 0260 and 0428 again; drop this trigger and its function.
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
  -- A length alone is compared with Discogs only (0428).
  where (marked.beside_length and exists (
          select 1 from library.local_album_musicbrainz_releases decision
          where decision.library_id = album.library_id and decision.album_key = album.album_key))
     or coalesce(
          (select true from library.local_album_discogs_releases fallback
           where fallback.library_id = album.library_id and fallback.album_key = album.album_key),
          (select true from library.local_album_discogs_lookups lookup
           where lookup.library_id = album.library_id and lookup.album_key = album.album_key
             and lookup.state = 'found'), false)
  order by album.id;
  return null;
end $$;
revoke all on function library.mark_correction_albums_of_changed_songs() from public;

drop trigger if exists musicbrainz_correction_track_update on library.local_tracks;
drop trigger if exists discogs_correction_track_update on library.local_tracks;
drop trigger if exists correction_songs_update on library.local_tracks;
create trigger correction_songs_update after update on library.local_tracks
  referencing old table as correction_old_songs new table as correction_new_songs
  for each statement execute function library.mark_correction_albums_of_changed_songs();
