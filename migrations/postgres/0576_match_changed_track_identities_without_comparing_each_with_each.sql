-- depends on: 0568_list_three_more_unclear_recordings_in_problematic_files.sql
-- All tracks of an album are stored in one statement, and a folder of loose files is one album of any size. The
-- trigger that marks the album in Problematic Files matched each row's old form with its new one by a plain join. A
-- session keeps the plan of its first call; where that call changed one track, every later one compared each old row
-- with each new one. A full join is never planned that way, and an update has the same rows on both sides: the same
-- albums are marked under the same conditions. Changes no rows.
-- Rollback: run 0568's function definition again.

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
    -- Matched apart from the tracks, and by conditions that hold without a value of either row: another would let the
    -- planner turn the full join into a plain one, which may compare each row with each.
    for selected in
      with changed as materialized (
        select new_rows.track_id
        from new_rows full join old_rows using (track_id)
        where (old_rows.reason in ('title_conflict', 'length_conflict', 'credit_conflict',
              'position_unclear', 'recording_missing', 'provider_exhausted')
               or new_rows.reason in ('title_conflict', 'length_conflict', 'credit_conflict',
                   'position_unclear', 'recording_missing', 'provider_exhausted'))
          and (old_rows.reason, old_rows.release_mbid) is distinct from (new_rows.reason, new_rows.release_mbid)
      )
      select distinct tracks.library_id, tracks.album_id
      from changed join library.local_tracks tracks on tracks.id = changed.track_id
      where tracks.album_id is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.album_id); end loop;
  end if;
  return null;
end $$;
revoke all on function library.mark_unclear_recording_albums() from public;
