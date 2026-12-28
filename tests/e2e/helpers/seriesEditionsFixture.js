// A list that names one album of which the library holds two editions (migration 0957): two scanned albums of one
// invented artist (bonusJoinFixture.js makes and removes their files), matched to one release group, the original
// release's songs, and a manual version link, so that each edition is a tab of the other's Album Details. Every row
// is owned by the run's list name or its md5-derived identifiers and removed afterwards, even on failure.
import { executeFixtureSql, FIXTURE_LIBRARY_SQL } from './seriesTreeFixture.js';

// The original release's four songs; the other edition leaves two of them out and has one of its own.
export const NORTH_EDITION = { title: 'Harbour Lights (North Version)', songs: ['Harbour Lights', 'Slow Tide', 'Copper Bell', 'Night Ferry'] };
export const SOUTH_EDITION = { title: 'Harbour Lights (South Version)', songs: ['Harbour Lights', 'Slow Tide', 'Paper Boats'] };

const text = (value) => `'${String(value).replaceAll("'", "''")}'`;

export async function removeListedEditions(list) {
  if (!/^E2E Bonus Join [a-z0-9]+$/u.test(list.artist)) throw new Error('Invalid fixture ownership name');
  await executeFixtureSql(`
    delete from library.manual_versions where metadata ->> 'e2e_owner' = ${text(list.artist)};
    delete from library.local_album_musicbrainz_releases where release_group_mbid = '${list.group}'::uuid;
    delete from integration.musicbrainz_release_group_originals where release_group_mbid = '${list.group}'::uuid;
    delete from integration.musicbrainz_series where mbid = '${list.mbid}'::uuid;
    delete from integration.musicbrainz_release_groups where mbid = '${list.group}'::uuid`);
}

export async function listEditions(artist) {
  const [mbid, group] = (await executeFixtureSql(
    `select md5(${text(`${artist} list`)})::uuid || ' ' || md5(${text(`${artist} group`)})::uuid`)).split(' ');
  const list = { mbid, group, artist, name: `Example Press ${artist.slice(-8)}: The 100 Greatest Albums` };
  const original = JSON.stringify(NORTH_EDITION.songs.map((title, index) => [1, index + 1, title, null]));
  const owned = `
    select albums.library_id, albums.id, albums.album_key, albums.title from library.local_albums albums
    join library.local_artists artists on artists.id = albums.artist_id
    where albums.library_id = (${FIXTURE_LIBRARY_SQL}) and artists.name = ${text(artist)}`;
  await executeFixtureSql(`
    insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)
      values ('${group}', 'Harbour Lights', '1971-04-15', now());
    insert into integration.musicbrainz_series (mbid, name, series_type, member_count, refreshed_at)
      values ('${mbid}', ${text(list.name)}, 'Release group series', 100, now());
    insert into integration.musicbrainz_release_group_series (release_group_mbid, series_mbid, ordering_number, ordering_key)
      values ('${group}', '${mbid}', '7', 7);
    insert into integration.musicbrainz_release_group_originals (release_group_mbid, tracks, read_at)
      values ('${group}', ${text(original)}::jsonb, now());
    insert into library.manual_versions (library_id, child_key, parent_key, metadata)
      select south.library_id, south.album_key, north.album_key, jsonb_build_object('e2e_owner', ${text(artist)})
      from (${owned}) south join (${owned}) north on south.title = ${text(SOUTH_EDITION.title)} and north.title = ${text(NORTH_EDITION.title)}`);
  const decided = Number(await executeFixtureSql(`
    with decided as (
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
        decision_source, matcher_version, observed_at)
      select library_id, album_key, 'release_group', '${group}'::uuid, 'automatic', 2, now() from (${owned}) owned
      on conflict (library_id, album_key) do update set state = excluded.state,
        release_group_mbid = excluded.release_group_mbid, release_mbid = null, diagnostic = null
      returning 1)
    select count(*) from decided`));
  if (decided !== 2) throw new Error(`Expected the fixture's two scanned editions, found ${decided}.`);
  return list;
}
