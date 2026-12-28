-- depends on: 0456_add_musicbrainz_correction_refresh_runs.sql
-- A folder of copies, of another disc, or with a song at a taken place is proposed no move, and a song leaves a shared
-- folder only where that folder is another album's (why_folder_stays, mark_other_albums_folders). The rules only take
-- folder rows and "Album in multiple folders" away, so only the albums that have one are marked:
-- 1. an album with a stored folder row the user has not decided on, to be compared again, as one run per library (0456);
-- 2. an album listed with "Album in multiple folders", for Problematic Files' next pass.
-- Each album is then read by key in the background. Marks only: no row, decision or file is changed here.
-- Rollback: none is needed; a mark only asks for one more comparison.
do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in
    select libraries.id from library.libraries
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = libraries.id and earlier.reason = 'folders-of-discs')
    order by libraries.id
  loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'folders-of-discs') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select distinct albums.id, run
    from library.local_album_musicbrainz_correction_rows stored
    join library.local_albums albums on albums.library_id = stored.library_id and albums.album_key = stored.album_key
    left join library.local_album_musicbrainz_correction_decisions decision
      on decision.library_id = stored.library_id and decision.album_key = stored.album_key
     and decision.field = stored.field and decision.current_value = stored.current_value
     and decision.proposed_value = stored.proposed_value
    where stored.library_id = library and stored.kind in ('album_folder', 'release_folder') and decision.album_key is null;
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;

insert into library.problematic_index_dirty_albums (library_id, album_id)
select distinct items.library_id, items.album_id
from library.problematic_index_items items
where items.album_id is not null and items.item -> 'problem_reasons' ? 'Album in multiple folders'
order by 1, 2
on conflict (library_id, album_id) do nothing;
