// Series for the Series tree performance target (migration 0398), seeded into the run's own isolated
// database: the synthetic production-calibration release has no MusicBrainz data, and it is never
// changed. Every row is owned by its "Series Tree Performance" name or its md5-derived identifier,
// and removed afterwards, even on failure.
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

import { authenticatedPageGet } from './authenticatedPageRequest.js';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { resolvePsqlCommands } from './postgresClientCommand.js';

const execFileAsync = promisify(execFile);
const PREFIX = 'Series Tree Performance';
// 3,000 decided albums: 400 series of five, then ten lists (Featured In) of 100.
export const SERIES_TREE_SERIES = 400;
export const SERIES_TREE_LISTS = 10;
export const SERIES_TREE_ALBUMS = 3000;

// A text value for executeFixtureSql, as ASCII: an argument to psql on Windows is read in the ANSI code page, not as
// UTF-8.
export const fixtureText = (value) => (
  `convert_from(decode('${Buffer.from(String(value)).toString('base64')}', 'base64'), 'UTF8')`
);

export async function executeFixtureSql(sql, environment = process.env) {
  const connection = resolveIsolatedE2ESetupConnection(environment.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL);
  const childEnvironment = { ...environment, PGCLIENTENCODING: 'UTF8' };
  delete childEnvironment.PGDATABASE;
  if (connection.password) childEnvironment.PGPASSWORD = connection.password;
  const commands = resolvePsqlCommands(environment, process.platform);
  for (let index = 0; index < commands.length; index += 1) {
    try {
      const result = await execFileAsync(commands[index], [
        '--no-psqlrc', '--quiet', '--tuples-only', '--no-align',
        `--dbname=${connection.databaseTarget}`, '--set=ON_ERROR_STOP=1', '--command', sql,
      ], { encoding: 'utf8', env: childEnvironment, windowsHide: true });
      // psql ends its lines with a carriage return and a line feed on Windows.
      return String(result.stdout || '').replaceAll('\r\n', '\n').trim();
    } catch (error) {
      if (error?.code !== 'ENOENT' || index === commands.length - 1) throw error;
    }
  }
  throw new Error('No PostgreSQL client command was available.');
}

export const FIXTURE_LIBRARY_SQL = `
  select libraries.id from app.bootstrap_owners owners
  join library.libraries libraries on libraries.owner_account_id = owners.account_id
   and libraries.name = 'Local Library' and libraries.library_kind = 'local'
  where owners.owner_key = 'local-bootstrap-owner' limit 1`;

export async function removeSeriesTreeSeries() {
  await executeFixtureSql(`
    delete from library.local_album_musicbrainz_releases decisions
    using integration.musicbrainz_release_groups groups
    where decisions.release_group_mbid = groups.mbid and groups.title like '${PREFIX} %';
    delete from integration.musicbrainz_series where name like '${PREFIX} %';
    delete from integration.musicbrainz_release_groups where title like '${PREFIX} %';
  `);
  const left = Number(await executeFixtureSql(`
    select (select count(*) from integration.musicbrainz_series where name like '${PREFIX} %')
         + (select count(*) from integration.musicbrainz_release_groups where title like '${PREFIX} %')`));
  if (left !== 0) throw new Error(`${left} Series Tree Performance rows were left behind.`);
}

// Decides the first `albums` undecided visible albums by key on a release group each, and links them into
// `series` series of five and `lists` lists of `listSize`; returns the seeded series, largest first per kind. The
// defaults are the performance target's library; a functional case seeds a few series on its small library.
// `longSeriesName` names the second series with that suffix (a series name too long for any header line).
export async function seedSeriesTreeSeries({ albums = SERIES_TREE_ALBUMS, series: seriesCount = SERIES_TREE_SERIES,
  lists = SERIES_TREE_LISTS, listSize = 100, longSeriesName = '' } = {}) {
  await removeSeriesTreeSeries();
  const decided = Number(await executeFixtureSql(`
    with picked as (
      select albums.album_key, row_number() over (order by albums.album_key) as n
      from library.local_albums albums
      where albums.library_id = (${FIXTURE_LIBRARY_SQL}) and not (albums.metadata ? 'stray_duplicate_of')
        and not exists (select 1 from library.local_album_musicbrainz_releases decided
                        where decided.library_id = albums.library_id and decided.album_key = albums.album_key)
        and exists (select 1 from library.local_tracks tracks where tracks.album_id = albums.id)
      order by albums.album_key limit ${albums}
    ), groups as (
      insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)
      select md5('series-tree-rg-' || album_key)::uuid, '${PREFIX} ' || n, (1970 + n % 50)::text, now()
      from picked returning mbid
    ), series as (
      insert into integration.musicbrainz_series (mbid, name, series_type, member_count, refreshed_at)
      select md5('series-tree-series-' || s)::uuid, '${PREFIX} Series ' || lpad(s::text, 3, '0'),
             'Release group series', null, now() from generate_series(1, ${seriesCount}) s
      union all
      select md5('series-tree-list-' || s)::uuid, '${PREFIX} List ' || lpad(s::text, 2, '0'),
             'Release group series', ${listSize}, now() from generate_series(1, ${lists}) s
      returning mbid
    ), decisions as (
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
        decision_source, matcher_version, observed_at)
      select (${FIXTURE_LIBRARY_SQL}), album_key, 'release_group', md5('series-tree-rg-' || album_key)::uuid, 'automatic', 2, now()
      from picked where (select count(*) from groups) > 0
      returning 1
    )
    select count(*) from decisions where (select count(*) from series) > 0`));
  if (decided !== albums) throw new Error(`Seeded ${decided} decided albums, not ${albums}.`);
  await executeFixtureSql(`
    with picked as (
      select groups.mbid, row_number() over (order by groups.title collate "C") - 1 as n
      from integration.musicbrainz_release_groups groups where groups.title like '${PREFIX} %')
    insert into integration.musicbrainz_release_group_series (release_group_mbid, series_mbid, ordering_number,
      ordering_key)
    select mbid, case when n < ${seriesCount * 5}
                      then md5('series-tree-series-' || (1 + n / 5))::uuid
                      else md5('series-tree-list-' || (1 + (n - ${seriesCount * 5}) / ${listSize}))::uuid end,
           (1 + n % ${listSize})::text, 1 + n % ${listSize}
    from picked`);
  const longSeries = longSeriesName && seriesCount > 1
    ? { mbid: await executeFixtureSql("select md5('series-tree-series-2')::uuid::text"), name: `${PREFIX} ${longSeriesName}`, count: 5 }
    : null;
  if (longSeries) {
    await executeFixtureSql(`update integration.musicbrainz_series set name = '${longSeries.name.replaceAll("'", "''")}'
      where mbid = '${longSeries.mbid}'::uuid`);
  }
  return {
    longSeries,
    // The tree shows series first, then the lists under Featured In.
    firstSeries: `${PREFIX} Series 001`,
    largestList: { mbid: await executeFixtureSql("select md5('series-tree-list-1')::uuid::text"), name: `${PREFIX} List 01`, count: listSize },
    largestSeries: { mbid: await executeFixtureSql("select md5('series-tree-series-1')::uuid::text"), name: `${PREFIX} Series 001`, count: 5 },
    rows: seriesCount + lists,
  };
}

// Puts a seeded series' albums in a known order of their own and returns their album keys in the order the series
// gallery lists them: by year first, then by their number in the series. One album is the earliest year; the rest
// share a later year and are numbered against their titles, so neither the title nor the year alone gives the order.
export async function orderSeriesAlbums(seriesMbid) {
  const keys = await executeFixtureSql(`
    with members as (
      select links.release_group_mbid, albums.album_key,
             row_number() over (order by albums.title desc, albums.album_key desc) as position,
             count(*) over () as size
      from integration.musicbrainz_release_group_series links
      join library.local_album_musicbrainz_releases decisions on decisions.release_group_mbid = links.release_group_mbid
      join library.local_albums albums on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
      where links.series_mbid = '${seriesMbid}'::uuid and decisions.library_id = (${FIXTURE_LIBRARY_SQL})
    ), numbered as (
      update integration.musicbrainz_release_group_series links
      set ordering_key = members.position, ordering_number = members.position::text
      from members where links.release_group_mbid = members.release_group_mbid and links.series_mbid = '${seriesMbid}'::uuid
      returning 1
    ), dated as (
      update integration.musicbrainz_release_groups groups
      set first_release_date = case when members.position = members.size then '1970' else '1985' end
      from members where groups.mbid = members.release_group_mbid
      returning 1
    )
    select string_agg(album_key, E'\\n' order by (position <> size), position) from members
    where (select count(*) from numbered) > 0 and (select count(*) from dated) > 0`);
  return String(keys || '').split('\n').filter(Boolean);
}

// Whether the Series tree projection is complete for the seeded rows: its backfill finished and no
// marked album waits.
export async function seriesTreeProjectionSettled() {
  return (await executeFixtureSql(`
    select coalesce((select completed_at is not null from library.series_tree_backfill
                     where library_id = (${FIXTURE_LIBRARY_SQL})), false)
       and not exists (select 1 from library.series_tree_dirty_albums where library_id = (${FIXTURE_LIBRARY_SQL}))`)) === 't';
}

// The Series tree route answers OK within a minute, asked with the page's own session. A failure says what
// the last request got: its status and the start of its body, or that it threw.
export async function expectSeriesTreeAnswers(page, expect) {
  let last = 'no request finished';
  try {
    await expect.poll(async () => {
      try {
        const response = await authenticatedPageGet(page, new URL('/series-tree', page.url()).href,
          { headers: { Accept: 'application/json' } });
        last = `status ${response.status()}, body: ${(await response.text()).slice(0, 300)}`;
        return response.ok();
      } catch (error) {
        last = `the request threw: ${String(error?.message || error).slice(0, 300)}`;
        throw error;
      }
    }, { timeout: 60000 }).toBe(true);
  } catch (error) {
    throw new Error(`/series-tree gave no OK answer; the last request: ${last}`, { cause: error });
  }
}

// The local library's artists with albums, shortest and longest name first (for header layout cases).
export async function localArtistNamesByLength() {
  const rows = await executeFixtureSql(`
    select string_agg(name, E'\\n' order by length(name), name) from (
      select distinct artists.name from library.local_artists artists
      join library.local_albums albums on albums.artist_id = artists.id
      where artists.library_id = (${FIXTURE_LIBRARY_SQL}) and artists.name <> '') names`);
  return String(rows || '').split('\n').filter(Boolean);
}
