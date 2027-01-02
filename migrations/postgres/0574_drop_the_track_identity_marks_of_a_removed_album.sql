-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- A mark (0560) has no foreign key, so an album removed before the worker read its marks left them behind. They go
-- with the album, whatever removes it: a statement that deletes albums also deletes their marks, by the index.
-- A mark the worker is reading now is skipped, so neither waits for the other: the worker deletes it itself.
-- Additive; rollback: drop the trigger, its function and the index.
create index if not exists track_identity_marks_album_idx on library.track_identity_marks (album_id);

-- Security definer: every writer that removes albums drops their marks, without a grant on the marks.
create or replace function library.drop_track_identity_marks_of_removed_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog
-- A short queue is read by the index too, never as a whole.
set enable_seqscan = off as $$
begin
  delete from library.track_identity_marks
  where id = any(array(
    select marks.id from library.track_identity_marks marks
    where marks.album_id = any(array(select removed.id from track_identity_removed removed))
    for update skip locked));
  return null;
end;
$$;
revoke all on function library.drop_track_identity_marks_of_removed_albums() from public;

drop trigger if exists track_identity_album_removed on library.local_albums;
create trigger track_identity_album_removed
  after delete on library.local_albums
  referencing old table as track_identity_removed
  for each statement execute function library.drop_track_identity_marks_of_removed_albums();

-- The marks earlier removals left.
delete from library.track_identity_marks marks
where not exists (select 1 from library.local_albums albums where albums.id = marks.album_id);
