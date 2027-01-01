-- depends on: 0760_move_album_title_editions_to_the_edition_tag.sql
-- MusicBrainz Delivery 2: a waiting correction no longer shows everywhere at once.
--
-- An album's title, edition, artist and year show the tags until the change is approved, and so does a song's title, artist,
-- track and disc number where the match is not certain. The shown values are stored beside the tags
-- (local_albums.corrected_*, local_tracks.corrected_*), so only an album that stores one for a waiting row of these
-- kinds is marked, as one run per library (0456): the background refresh derives its values again in batches, compares
-- nothing, and the Edits Queue shows how far it is.
-- Data only: marks and run rows are inserted; no decision, correction row or tag is changed.

do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in select id from library.libraries order by id loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'waiting-values') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select distinct albums.id, run
    from library.local_album_musicbrainz_correction_rows waiting
    join library.local_albums albums
      on albums.library_id = waiting.library_id and albums.album_key = waiting.album_key
    where waiting.library_id = library and waiting.mode = 'review'
      and (waiting.field = 'album' and albums.corrected_title is not null
           or waiting.field = 'album_artist'
              and (albums.corrected_album_artist is not null or waiting.kind = 'artist_rename')
           or waiting.field = 'edition' and albums.corrected_edition is not null
           or waiting.field = 'year' and albums.corrected_release_year is not null
           or waiting.field in ('title', 'artist', 'track_number') and not exists (
                select 1 from library.local_album_musicbrainz_releases decision
                where decision.library_id = waiting.library_id and decision.album_key = waiting.album_key
                  and decision.state = 'release' and decision.certainty_tier is null));
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
