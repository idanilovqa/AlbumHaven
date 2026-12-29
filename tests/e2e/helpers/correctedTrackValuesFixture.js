// One fixture album matched to a release, with applied MusicBrainz data corrections on three of its tracks, for the
// cases that read a corrected title and a corrected artist in Album Details, seeded into the run's own isolated
// database. The functional-core release has no MusicBrainz data and is never changed: every row here is a
// correction row of the one chosen album or is owned by the "Corrected Values Fixture" title, and removed
// afterwards, even on failure.
import { execFile } from 'node:child_process';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { executeFixtureSql, FIXTURE_LIBRARY_SQL } from './seriesTreeFixture.js';

const { resolvePlaywrightPython } = createRequire(import.meta.url)('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');

// Its album's titles are apart: most fixture albums name their tracks "… Track 1" to "… Track 18", where the first is
// part of the tenth.
export const CORRECTED_VALUES_ARTIST = 'Album Haven Last.fm Fixture';
export const OUTSIDE_GUEST = 'Mira Halden';

const sql = (value) => `'${String(value).replaceAll("'", "''")}'`;
// Accented text as ASCII: an argument to psql on Windows is read in the ANSI code page, not as UTF-8.
const accents = (value) => `convert_from(decode('${Buffer.from(value).toString('base64')}', 'base64'), 'UTF8')`;
const PREFIX = 'Corrected Values Fixture';
// The seeded album: the one decided on the fixture's release group. The application may compare it again at any time
// and store its rows and comparison anew, so nothing of it is told by a value of its own.
const OF_SEEDED_ALBUM = (row) => `exists (
  select 1 from library.local_album_musicbrainz_releases decided
  join integration.musicbrainz_release_groups groups on groups.mbid = decided.release_group_mbid
  where groups.title like '${PREFIX} %' and decided.library_id = ${row}.library_id
    and decided.album_key = ${row}.album_key)`;
// The Edits Queue lists an album from its stored groups and totals, which the application's own step stores from
// the album's rows and comparison.
const REGROUP = `
import sys
import psycopg
from psycopg.rows import dict_row
from music_app.services.musicbrainz_corrections_postgres import lock_corrections, recount_albums

with psycopg.connect(sys.argv[1], row_factory=dict_row) as connection:
    lock_corrections(connection)
    recount_albums(connection, [sys.argv[2]])
`;

async function regroupAlbum(albumKey) {
  const databaseUrl = String(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  await execFileAsync(resolvePlaywrightPython(process.env), ['-c', REGROUP, databaseUrl, albumKey],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
}
const credit = (...parts) => `jsonb_build_array(${parts.map(([name, join]) =>
  `jsonb_build_object('name', ${name}, 'join_phrase', ${sql(join)}, 'artist_mbid', md5('corrected-values-fixture-' || ${name})::uuid::text)`).join(', ')})`;

export async function removeCorrectedTrackValuesFixture() {
  // One transaction, so no comparison of the application's finds the album half removed.
  const comparedAlbum = await executeFixtureSql(`
    select stored.album_key from library.local_album_musicbrainz_corrections stored where ${OF_SEEDED_ALBUM('stored')};
    update library.local_tracks tracks set corrected_title = null, corrected_artist = null
    from library.local_albums albums
    where albums.id = tracks.album_id and ${OF_SEEDED_ALBUM('albums')};
    delete from library.local_album_musicbrainz_correction_rows correction where ${OF_SEEDED_ALBUM('correction')};
    delete from library.local_album_musicbrainz_correction_decisions correction where ${OF_SEEDED_ALBUM('correction')};
    delete from library.local_album_musicbrainz_corrections stored where ${OF_SEEDED_ALBUM('stored')};
    delete from library.local_album_musicbrainz_releases decisions
    using integration.musicbrainz_release_groups groups
    where decisions.release_group_mbid = groups.mbid and groups.title like '${PREFIX} %';
    delete from integration.musicbrainz_releases where title like '${PREFIX} %';
    delete from integration.musicbrainz_release_groups where title like '${PREFIX} %';`);
  // After its rows: the album's groups and totals then leave the Edits Queue.
  if (comparedAlbum) await regroupAlbum(comparedAlbum);
}

// Stores what a matching run leaves for the artist's first single-disc album of three or more numbered tracks: a
// release whose tracks credit their artists as below, and the corrections that follow from it:
//   1. a title whose correction differs from the tag by accents alone (applied by itself);
//   2. "<album artist> feat. <guest> & <outside>": a guest with a gallery in the library and a name it does not hold;
//   3. "<guest>, <second guest> & <outside>": two library artists and that name.
// Returns the album, each track's tag title, the accented title shown for the first, and the two guests' names.
// `queued`: the Edits Queue lists the three corrections too, as applied. Each names the tag's own value, as the
// application's comparison does: it compares the album again soon after an Undo, which holds for that value alone.
export async function seedCorrectedTrackValuesFixture({ queued = false } = {}) {
  await removeCorrectedTrackValuesFixture();
  const lines = await executeFixtureSql(`
    with album as (
      select albums.id, albums.library_id, albums.album_key, albums.title, artists.name as artist
      from library.local_albums albums
      join library.local_artists artists on artists.id = albums.artist_id
      where albums.library_id = (${FIXTURE_LIBRARY_SQL}) and artists.name = ${sql(CORRECTED_VALUES_ARTIST)}
        and not exists (select 1 from library.local_album_musicbrainz_correction_rows stored
                        where stored.library_id = albums.library_id and stored.album_key = albums.album_key)
        and not exists (select 1 from library.local_album_musicbrainz_releases decided
                        where decided.library_id = albums.library_id and decided.album_key = albums.album_key)
        -- One disc, every track numbered once and titled apart: a row is found by its number and by its title.
        and (select count(*) >= 3 and count(*) = count(distinct tracks.track_number)
                    and count(*) = count(distinct lower(tracks.title))
                    and bool_and(tracks.track_number > 0 and coalesce(tracks.disc_number, 0) in (0, 1)
                                 and tracks.title ~ '[aeiou]')
             from library.local_tracks tracks where tracks.album_id = albums.id)
        and not exists (select 1 from library.local_tracks one join library.local_tracks other
                          on other.album_id = one.album_id and other.id <> one.id
                         and position(lower(one.title) in lower(other.title)) > 0
                        where one.album_id = albums.id)
      order by albums.title, albums.album_key limit 1
    ), guests as (
      -- Two other artists with galleries of their own, whose names a credit line keeps in one piece.
      select artists.name, row_number() over (order by artists.name) as n from library.local_artists artists, album
      where artists.library_id = album.library_id and artists.name <> album.artist
        and artists.name ~ '^[A-Za-z]' and artists.name !~ '[/;,&]' and artists.name !~* '\\m(feat|featuring|with)\\M'
        and exists (select 1 from library.local_albums owned where owned.artist_id = artists.id)
      order by artists.name limit 2
    ), guest as (
      select (select name from guests where n = 1) as name, (select name from guests where n = 2) as second
    ), tracks as (
      select tracks.id, tracks.title, tracks.track_number, tracks.duration_seconds,
             coalesce(nullif(tracks.disc_number, 0), 1) as disc,
             translate(tracks.title, 'aeiouAEIOU', ${accents('áéíóúÁÉÍÓÚ')}) as accented,
             tagged.name as artist,
             row_number() over (order by tracks.track_number) as n
      from library.local_tracks tracks join album on album.id = tracks.album_id
      join library.local_artists tagged on tagged.id = tracks.artist_id
    ), credits as (
      select tracks.n, tracks.track_number, tracks.title, tracks.duration_seconds,
             case tracks.n
               when 2 then ${credit(['album.artist', ' feat. '], ['guest.name', ' & '], [sql(OUTSIDE_GUEST), ''])}
               when 3 then ${credit(['guest.name', ', '], ['guest.second', ' & '], [sql(OUTSIDE_GUEST), ''])}
               else ${credit(['album.artist', ''])} end as artist_credit
      from tracks cross join album cross join guest where guest.second is not null
    ), groups as (
      insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)
      select md5('corrected-values-fixture-group')::uuid, '${PREFIX} ' || album.title, 'Album', now() from album
      returning mbid
    ), releases as (
      insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media, refreshed_at)
      select md5('corrected-values-fixture-release')::uuid, groups.mbid, '${PREFIX} ' || album.title,
             jsonb_build_array(jsonb_build_object('position', 1, 'format', 'CD', 'tracks', (
               select jsonb_agg(jsonb_build_object(
                        'position', credits.track_number, 'title', credits.title,
                        'length', (credits.duration_seconds * 1000)::bigint,
                        'artist_credit', credits.artist_credit) order by credits.track_number)
               from credits))),
             now()
      from album cross join groups
      returning mbid, release_group_mbid
    ), decisions as (
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
        release_mbid, match_quality, decision_source, matcher_version, observed_at)
      select album.library_id, album.album_key, 'release', releases.release_group_mbid, releases.mbid,
             'order_exact', 'automatic', 2, now()
      from album cross join releases
      returning album_key
    ), stored as (
      insert into library.local_album_musicbrainz_correction_rows
        (library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, mode)
      select album.library_id, album.album_key, case tracks.n when 1 then 'title' else 'artist' end, tracks.disc,
             tracks.track_number, case tracks.n when 1 then tracks.title else tracks.artist end,
             case tracks.n when 1 then tracks.accented
                           when 2 then album.artist || ' feat. ' || guest.name || ' & ' || ${sql(OUTSIDE_GUEST)}
                           else guest.name || ', ' || guest.second || ' & ' || ${sql(OUTSIDE_GUEST)} end,
             case tracks.n when 1 then 'accents' else 'track_artist_joined' end, 'auto'
      from album cross join guest join tracks on tracks.n <= 3
      where (select count(*) from decisions) = 1
      returning track_number, field, proposed_value
    ), compared as (
      insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature, source,
        correction_count, auto_count, review_count, review_whole, computed_at)
      select album.library_id, album.album_key, 'corrected-values-fixture', 'musicbrainz', 3, 3, 0, false, now()
      from album where ${queued ? 'true' : 'false'} and (select count(*) from stored) = 3
    ), shown as (
      -- The values search and the gallery lookup read beside the tags, as the corrections' own refresh writes them.
      update library.local_tracks tracks
      set corrected_title = case when stored.field = 'title' then stored.proposed_value end,
          corrected_artist = case when stored.field = 'artist' then stored.proposed_value end
      from stored, album
      where tracks.album_id = album.id and tracks.track_number = stored.track_number
      returning tracks.id
    )
    select album.album_key || E'\\n' || album.title || E'\\n' || guest.name || E'\\n' || guest.second || E'\\n'
           || (select string_agg(tracks.title, E'\\n' order by tracks.n) from tracks where tracks.n <= 3)
           || E'\\n' || (select tracks.accented from tracks where tracks.n = 1)
    from album cross join guest where (select count(*) from shown) = 3`);
  const [albumKey, album, guest, secondGuest, accentTag, guestTrack, threeNamesTrack, accented] = String(lines || '')
    .split(/\r?\n/);
  if (!album || !accented || accented === accentTag) {
    throw new Error(`${CORRECTED_VALUES_ARTIST} has no single-disc album of three numbered tracks with titles apart to seed.`);
  }
  if (queued) await regroupAlbum(albumKey);
  return {
    album, guest, secondGuest, accentTag, accented, guestTrack, threeNamesTrack,
    // The corrected artists of those two tracks, as the Edits Queue lists them.
    guestCredit: `${CORRECTED_VALUES_ARTIST} feat. ${guest} & ${OUTSIDE_GUEST}`,
    threeNamesCredit: `${guest}, ${secondGuest} & ${OUTSIDE_GUEST}`,
  };
}
