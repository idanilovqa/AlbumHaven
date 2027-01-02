-- depends on: 0456_add_musicbrainz_correction_refresh_runs.sql
-- MusicBrainz Delivery 2: compare rules version 15. An album that is one disc of a larger release keeps its release's
-- title, or a name of the disc's own, instead of a disc's label ("bonus disc"), and edition words that only the release's
-- title adds ("[Bonus Tracks]") go to the edition tag.
--
-- Only the compared albums these rules may change are marked, as one run per library (0456): one disc of a release that
-- names it, one disc whose album title has a correction, and a release titled with a closing bracket its group lacks.
-- A library that has such a run is left as it is, so a second run marks nothing.
-- Data only: marks and run rows are inserted; no decision, correction row or tag is changed.

do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in
    select libraries.id from library.libraries
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = libraries.id and earlier.reason = 'rules-15')
    order by libraries.id
  loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'rules-15') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select albums.id, run
    from library.local_album_musicbrainz_releases decision
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key
    join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join integration.musicbrainz_release_groups release_groups on release_groups.mbid = releases.release_group_mbid
    where decision.library_id = library and decision.state = 'release'
      and (decision.disc_position is not null
             and (exists (select 1 from jsonb_array_elements(releases.media) medium
                          where (medium ->> 'position')::integer = decision.disc_position
                            and btrim(coalesce(medium ->> 'title', '')) <> '')
                  or exists (select 1 from library.local_album_musicbrainz_correction_rows correction
                             where correction.library_id = decision.library_id
                               and correction.album_key = decision.album_key and correction.field = 'album'))
           or releases.title ~ '[)\]]\s*$' and releases.title is distinct from release_groups.title);
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
