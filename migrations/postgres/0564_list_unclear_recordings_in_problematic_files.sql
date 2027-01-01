-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- depends on: 0188_create_problematic_files_index.sql
-- MusicBrainz Delivery 5. Additive: one trigger function with its three triggers, and a one-time mark.
--
-- Problematic Files lists an album whose tracks have an unclear recording ("MBID: Recordings unclear": the edition
-- has another title or length at the track's place, or the place is unclear). Its index is kept album by album, so
-- a track identity that becomes, stops being or changes such a case marks its album there; a result stored again
-- unchanged marks nothing. A track deleted with its identity marks through the track's own triggers.
--
-- Rollback: drop the three triggers and the function; the label's code then lists by a full rebuild only.

create or replace function library.mark_unclear_recording_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  selected record;
begin
  -- Each branch names only the transition tables its own trigger has.
  if tg_op = 'INSERT' then
    for selected in
      select distinct tracks.library_id, tracks.album_id
      from new_rows join library.local_tracks tracks on tracks.id = new_rows.track_id
      where new_rows.reason in ('title_conflict', 'length_conflict', 'position_unclear') and tracks.album_id is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct tracks.library_id, tracks.album_id
      from old_rows join library.local_tracks tracks on tracks.id = old_rows.track_id
      where old_rows.reason in ('title_conflict', 'length_conflict', 'position_unclear') and tracks.album_id is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
  else
    for selected in
      select distinct tracks.library_id, tracks.album_id
      from new_rows join old_rows using (track_id)
      join library.local_tracks tracks on tracks.id = new_rows.track_id
      where tracks.album_id is not null
        and (old_rows.reason in ('title_conflict', 'length_conflict', 'position_unclear')
             or new_rows.reason in ('title_conflict', 'length_conflict', 'position_unclear'))
        and (old_rows.reason, old_rows.release_mbid) is distinct from (new_rows.reason, new_rows.release_mbid)
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
  end if;
  return null;
end $$;
revoke all on function library.mark_unclear_recording_albums() from public;

drop trigger if exists unclear_recordings_problematic_insert on library.local_track_identities;
create trigger unclear_recordings_problematic_insert after insert on library.local_track_identities
  referencing new table as new_rows
  for each statement execute function library.mark_unclear_recording_albums();
drop trigger if exists unclear_recordings_problematic_update on library.local_track_identities;
create trigger unclear_recordings_problematic_update after update on library.local_track_identities
  referencing old table as old_rows new table as new_rows
  for each statement execute function library.mark_unclear_recording_albums();
drop trigger if exists unclear_recordings_problematic_delete on library.local_track_identities;
create trigger unclear_recordings_problematic_delete after delete on library.local_track_identities
  referencing old table as old_rows
  for each statement execute function library.mark_unclear_recording_albums();

-- 0560's first pass may have stored such tracks already: their albums are indexed again, once.
do $$
declare
  selected record;
begin
  for selected in
    select distinct tracks.library_id, tracks.album_id
    from library.local_track_identities identity
    join library.local_tracks tracks on tracks.id = identity.track_id
    where identity.state = 'unresolved' and tracks.album_id is not null
      and identity.reason in ('title_conflict', 'length_conflict', 'position_unclear')
  loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
end $$;
