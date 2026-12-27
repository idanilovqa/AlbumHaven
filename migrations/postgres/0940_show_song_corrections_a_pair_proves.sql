-- depends on: 0456_add_musicbrainz_correction_refresh_runs.sql
-- MusicBrainz Delivery 2: compare rules version 17. On a partial match (an album holding part of a release, or a
-- release part of an album) a track whose own pair proves the song has its title and artist corrected like one of a
-- certain match: a waiting value is shown, and the tracks' artists apply once every pair agrees. The comparison
-- stores which rows those are.
--
-- The column has a constant default, so adding it writes no row; its lock on the table is held for an instant, once
-- the statements running on the table have ended. Only the albums of a partial match are marked for the comparison,
-- as one run per library (0456); a library that has such a run is left as it is. No decision or tag is changed.
-- Rollback: alter table library.local_album_musicbrainz_correction_rows drop column pair_proven;
alter table library.local_album_musicbrainz_correction_rows
  add column if not exists pair_proven boolean not null default false;

do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in
    select libraries.id from library.libraries
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = libraries.id and earlier.reason = 'rules-17')
    order by libraries.id
  loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'rules-17') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select albums.id, run
    from library.local_album_musicbrainz_releases decision
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key
    where decision.library_id = library and decision.state = 'release' and decision.certainty_tier = 'cautious';
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
