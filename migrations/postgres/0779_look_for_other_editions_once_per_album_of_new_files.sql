-- depends on: 0766_flag_albums_with_another_local_edition.sql
-- MusicBrainz Delivery 2: a scan writes the files of many songs in one statement, and 0766 looked for another edition of
-- their album once for each. Now once for each album of the statement. Files that change or go keep their row triggers,
-- whose conditions skip the rows of every other write.
--
-- Rollback: drop the trigger and the function, and restore 0766's local_track_files_other_edition_added.

create or replace function library.capture_local_edition_files_added()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_local_album_editions(added.album_id)
  from (
    -- By key for each song, whatever row count is planned for the statement's files.
    select distinct (select tracks.album_id from library.local_tracks tracks where tracks.id = files.track_id) as album_id
    from edition_added_files files
    where files.scan_cache_stale is false
  ) added;
  return null;
end;
$$;
revoke all on function library.capture_local_edition_files_added() from public;

drop trigger if exists local_track_files_other_edition_added on library.local_track_files;
create trigger local_track_files_other_edition_added
  after insert on library.local_track_files
  referencing new table as edition_added_files
  for each statement execute function library.capture_local_edition_files_added();
