-- depends on: 0493_recheck_albums_for_version_part_and_capital_rules.sql
-- MusicBrainz Delivery 4: compare rules version 14 reaches the albums compared with a Discogs release.
--
-- Such an album now follows the title rules of version 13 whole: its songs take the version markers Discogs names,
-- its title's edition words become its edition, and its Discogs master's original year applies. An album compared
-- with MusicBrainz that a Discogs release also matched takes that release's version markers where Discogs knows more
-- of it. Each is marked once, as one run per library (0456), so the Edits Queue shows how far the refresh is. Data
-- only: marks and run rows are inserted; no correction row, decision or tag is changed here.

do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in select id from library.libraries order by id loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'rules-14') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select albums.id, run
    from library.local_album_musicbrainz_corrections compared
    join library.local_albums albums
      on albums.library_id = compared.library_id and albums.album_key = compared.album_key
    where compared.library_id = library and (compared.source = 'discogs'
      or exists (select 1 from library.local_album_discogs_releases found
                 where found.library_id = compared.library_id and found.album_key = compared.album_key)
      or exists (select 1 from library.local_album_discogs_lookups found
                 where found.library_id = compared.library_id and found.album_key = compared.album_key
                   and found.state = 'found'));
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
