-- depends on: 0456_add_musicbrainz_correction_refresh_runs.sql
-- MusicBrainz Delivery 2: release rules version 14 and compare rules version 13 reach the albums they can change.
--
-- 1. An instrumental take never matches the vocal one, an album of live, remixed, demo or acoustic versions never
--    the plain album, and a numbered part needs its number on the release. The idle sweep makes the less than
--    certain decisions again by their version; the certain ones these rules can change are queued here, one
--    album-release job per artist (or per album without one), never over an active job.
-- 2. A title keeps the words naming its version and its part number and takes only the capitals its language
--    writes, no tag loses an accent, a known release group's original year applies, and so does a version marker the
--    release's song has on a certain match. Only an album with a stored row that breaks one of these is
--    marked to be compared again, as one run per library (0456), so the Edits Queue shows how far it is.
-- Texts are read under one Unicode collation, so words and capitals beyond ASCII are recognised whatever the
-- database's locale.
-- Data only: jobs, marks and run rows are inserted; no decision, correction row or tag is changed here.

create temporary table rechecked_albums on commit drop as
select albums.library_id, albums.id as album_id, albums.artist_id
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
where decision.decision_source = 'automatic' and decision.state = 'release'
  and (concat_ws(' ', albums.title, releases.title, releases.disambiguation, releases.media::text) collate "und-x-icu"
         ~* '\m(instrumentals?|instr?|karaoke|инструментал\w*|инстр)\M'
       or exists (select 1 from library.local_tracks tracks
                  where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                    and tracks.title collate "und-x-icu" ~* '\m(instrumentals?|instr?|karaoke|инструментал\w*|инстр)\M')
       or (lower(regexp_replace(albums.title collate "und-x-icu", '[^[:alnum:]]+', '', 'g'))
             <> lower(regexp_replace(coalesce(releases.title, '') collate "und-x-icu", '[^[:alnum:]]+', '', 'g'))
           and albums.title collate "und-x-icu" ~* ('\m(vol|volume|part|pt|chapter|book|episode|act|season|том|часть|ч|выпуск)\M'
             || '|\m([0-9]{1,2}|[ivx]{2,5}|one|two|three|four|five|six|seven|eight|nine|ten)\M\s*($|[:(\[]|\s[-–—]\s)'))
       -- Live, remixed, demo or acoustic versions: an album of them decided without agreeing lengths, or a song whose
       -- length differs from the one it is paired with.
       or ((not 'durations' = any(decision.signals)
            or exists (select 1 from jsonb_array_elements(decision.track_pairing) pairs(pair)
                       where abs((pairs.pair ->> 'length_delta_s')::numeric) > 3))
           and (concat_ws(' ', albums.title, releases.media::text) collate "und-x-icu"
                  ~* '\m(live|concert|(re)?mix(es|ed)?|demos?|acoustic|unplugged|концерт\w*|ремикс\w*|демо|акуст\w*)\M'
                or exists (select 1 from library.local_tracks tracks
                           where tracks.library_id = albums.library_id and tracks.album_id = albums.id and tracks.title collate "und-x-icu"
                             ~* '\m(live|concert|(re)?mix(es|ed)?|demos?|acoustic|unplugged|концерт\w*|ремикс\w*|демо|акуст\w*)\M')))
       -- One disc whose title's year the release may lack.
       or (decision.disc_position is not null and albums.title ~ '\m(19|20)[0-9]{2}\M'));

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct library_id, artist_id, 'artist', 'musicbrainz_album_releases', 'version_and_part_rules', 'queued',
       now(), now(), now()
from rechecked_albums where artist_id is not null
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select library_id, album_id, 'album', 'musicbrainz_album_releases', 'version_and_part_rules', 'queued',
       now(), now(), now()
from rechecked_albums where artist_id is null
on conflict (library_id, local_album_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
do nothing;

do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in select id from library.libraries order by id loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'rules-13') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select distinct albums.id, run
    from (select raw.library_id, raw.album_key, raw.field, raw.mode, raw.kind,
                 raw.current_value collate "und-x-icu" as current_value,
                 raw.proposed_value collate "und-x-icu" as proposed_value
          from library.local_album_musicbrainz_correction_rows raw) stored
    join library.local_album_musicbrainz_corrections corrections
      on corrections.library_id = stored.library_id and corrections.album_key = stored.album_key
    join library.local_albums albums
      on albums.library_id = stored.library_id and albums.album_key = stored.album_key
    where stored.library_id = library and (
      -- The original year of an album known by its release group alone, still waiting.
      stored.field = 'year' and stored.mode = 'review' and exists (
        select 1 from library.local_album_musicbrainz_releases decision
        where decision.library_id = stored.library_id and decision.album_key = stored.album_key
          and decision.state = 'release_group')
      -- A song's title that waits only to add a version marker on a certain match, which now applies.
      or stored.field = 'title' and stored.mode = 'review' and corrections.source = 'musicbrainz' and exists (
        select 1 from library.local_album_musicbrainz_releases decision
        where decision.library_id = stored.library_id and decision.album_key = stored.album_key
          and decision.state = 'release' and decision.certainty_tier is null)
      and exists (
        select 1 from unnest(array[
          '\m(live|concert|vivo|концерт\w*|живой|живь[её]м)\M', '\m((re)?mix(es|ed)?|ремикс\w*|микс)\M', '\m(demos?|демо)\M',
          '\m(acoustic|unplugged|акустик\w*|акустическ\w*)\M', '\m(instrumentals?|instr?|karaoke|инструментал\w*|инстр|караоке)\M'
        ]) markers(marker)
        where stored.proposed_value ~* markers.marker and stored.current_value !~* markers.marker)
      or stored.field in ('album', 'album_artist', 'title', 'artist')
      and stored.kind not in ('placeholder', 'sequence_title', 'suite_part', 'artist_rename')
      and (
        -- An accent the new value leaves out.
        length(regexp_replace(stored.current_value, '[^À-ÖØ-öø-žёЁ]', '', 'g'))
          > length(regexp_replace(stored.proposed_value, '[^À-ÖØ-öø-žёЁ]', '', 'g'))
        -- Discogs changing capitals alone, or a title written in capitals whole.
        or (corrections.source = 'discogs' and stored.kind in ('case', 'case_spacing'))
        or (stored.field in ('album', 'title') and (
          (stored.proposed_value = upper(stored.proposed_value) and stored.current_value <> upper(stored.current_value))
          -- A word that names the version, or a number, that the new title no longer has.
          or (stored.current_value ~* ('\m(instrumentals?|instr?|karaoke|live|concert|(re)?mix(es|ed)?|demos?|acoustic|unplugged'
                || '|orchestral|cappella|capella|sessions?|rehearsals?|edit|radio|single|extended|re-?record(ed|ing)'
                || '|инстр\w*|караоке|концерт\w*|ремикс\w*|микс|демо|акустич\w*|оркестров\w*|репетиц\w*|vivo|живой|живь[её]м)\M')
              and stored.kind not in ('case', 'spacing', 'case_spacing', 'punctuation', 'accents'))
          or (stored.current_value ~* '\m([0-9]{1,2}|[ivx]{1,5}|one|two|three|four|five|six|seven|eight|nine|ten)\M'
              and stored.kind not in ('case', 'spacing', 'case_spacing', 'punctuation', 'accents'))
          -- A word recased against its language: a small English word or a Cyrillic one raised, or by Discogs another
          -- lowered (MusicBrainz lowers by its own guideline).
          or exists (
            select 1
            from regexp_split_to_table(stored.current_value, '[^[:alnum:]]+') own(word)
            join regexp_split_to_table(stored.proposed_value, '[^[:alnum:]]+') new(word)
              on lower(own.word) = lower(new.word) and own.word <> new.word
            where (left(own.word, 1) = lower(left(own.word, 1)) and left(new.word, 1) <> lower(left(new.word, 1))
                   and own.word ~ '^((a|an|the|and|but|or|nor|as|at|by|for|in|of|on|to|via|per)$|[а-яё])')
               or (left(own.word, 1) <> lower(left(own.word, 1)) and new.word ~ '^[a-z]'
                   and corrections.source = 'discogs'))))));
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
