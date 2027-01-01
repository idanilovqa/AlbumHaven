-- depends on: 0564_list_unclear_recordings_in_problematic_files.sql
-- depends on: 0567_name_three_more_reasons_a_track_has_no_recording.sql
-- "MBID: Recordings unclear" in Problematic Files lists three more cases: the track at the file's place is by another
-- artist, the release has no recording at its place, and MusicBrainz never answered. 0564's function with the wider
-- list; its triggers stay. The albums that have such a track already are indexed again, once.
-- Rollback: run 0564's function definition again.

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
      where new_rows.reason in ('title_conflict', 'length_conflict', 'credit_conflict',
          'position_unclear', 'recording_missing', 'provider_exhausted') and tracks.album_id is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct tracks.library_id, tracks.album_id
      from old_rows join library.local_tracks tracks on tracks.id = old_rows.track_id
      where old_rows.reason in ('title_conflict', 'length_conflict', 'credit_conflict',
          'position_unclear', 'recording_missing', 'provider_exhausted') and tracks.album_id is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
  else
    for selected in
      select distinct tracks.library_id, tracks.album_id
      from new_rows join old_rows using (track_id)
      join library.local_tracks tracks on tracks.id = new_rows.track_id
      where tracks.album_id is not null
        and (old_rows.reason in ('title_conflict', 'length_conflict', 'credit_conflict',
            'position_unclear', 'recording_missing', 'provider_exhausted')
             or new_rows.reason in ('title_conflict', 'length_conflict', 'credit_conflict',
                 'position_unclear', 'recording_missing', 'provider_exhausted'))
        and (old_rows.reason, old_rows.release_mbid) is distinct from (new_rows.reason, new_rows.release_mbid)
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
  end if;
  return null;
end $$;
revoke all on function library.mark_unclear_recording_albums() from public;

do $$
declare
  selected record;
begin
  for selected in
    select distinct tracks.library_id, tracks.album_id
    from library.local_track_identities identity
    join library.local_tracks tracks on tracks.id = identity.track_id
    where identity.state = 'unresolved' and tracks.album_id is not null
      and identity.reason in ('credit_conflict', 'recording_missing', 'provider_exhausted')
  loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
end $$;
