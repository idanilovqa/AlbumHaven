-- depends on: 0456_add_musicbrainz_correction_refresh_runs.sql
-- MusicBrainz Delivery 2: compare rules version 12 reaches any compared album.
--
-- Version 12 corrects an album's title, year and album artist together, by the match's stored certainty, and
-- keeps a title's own wording where the source's would end inside its bracket. Either can change any compared
-- album's rows, so each album with a MusicBrainz decision or a Discogs match is marked once, as one run per
-- library (0456), and the Edits Queue shows how far the refresh is. Data only: marks and run rows are inserted;
-- no correction row, decision or tag is changed here.

do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in select id from library.libraries order by id loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'rules-12') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select albums.id, run
    from library.local_albums albums
    where albums.library_id = library
      and (exists (select 1 from library.local_album_musicbrainz_releases decision
                   where decision.library_id = albums.library_id and decision.album_key = albums.album_key)
           or exists (select 1 from library.local_album_discogs_releases fallback
                      where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
           or exists (select 1 from library.local_album_discogs_lookups lookup
                      where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                        and lookup.state = 'found'));
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
