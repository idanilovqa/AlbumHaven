// A matched MusicBrainz release whose recordings cover other bands' songs, for the "(Band cover)" case, seeded into
// the run's own isolated database. The functional-core release has no MusicBrainz data and is never changed: every
// row here is owned by the "Band Cover Fixture" title or an md5-derived identifier, and removed afterwards, even on
// failure.
import { executeFixtureSql, FIXTURE_LIBRARY_SQL } from './seriesTreeFixture.js';

const PREFIX = 'Band Cover Fixture';
export const BAND_COVER_ARTIST = 'Functional Balance Artist 03';
export const ORIGINAL_BAND = 'Ironvale';

const sql = (value) => `'${String(value).replaceAll("'", "''")}'`;
const recording = (n) => `md5('band-cover-fixture-recording-' || ${n})::uuid`;
const work = (n) => `md5('band-cover-fixture-work-' || ${n})::uuid`;
const SEEDED = '1, 2, 3, 4';

export async function removeBandCoverFixture() {
  await executeFixtureSql(`
    delete from library.local_album_musicbrainz_releases decisions
    using integration.musicbrainz_release_groups groups
    where decisions.release_group_mbid = groups.mbid and groups.title like '${PREFIX} %';
    delete from integration.musicbrainz_releases where title like '${PREFIX} %';
    delete from integration.musicbrainz_release_groups where title like '${PREFIX} %';
    delete from integration.musicbrainz_recording_covers
    where recording_mbid in (select ${recording('n')} from unnest(array[${SEEDED}]) n);
    delete from integration.musicbrainz_work_originals
    where work_mbid in (select ${work('n')} from unnest(array[${SEEDED}]) n);`);
}

// Matches the artist's first album with four or more plainly numbered tracks of different titles to a release, as a
// finished matching run leaves it, and stores what the cover-credit worker would for its first four tracks:
//   1. a cover of another band's song, whose original band is found;
//   2. a cover whose original band is the album's own artist;
//   3. a cover whose original band cannot be told;
//   4. a recording that is no cover.
// Returns the album's title and those four track titles, in that order.
export async function seedBandCoverFixture() {
  await removeBandCoverFixture();
  const lines = await executeFixtureSql(`
    with album as (
      select albums.id, albums.album_key, albums.title, artists.name as artist
      from library.local_albums albums
      join library.local_artists artists on artists.id = albums.artist_id
      where albums.library_id = (${FIXTURE_LIBRARY_SQL}) and artists.name = ${sql(BAND_COVER_ARTIST)}
        and not exists (select 1 from library.local_album_musicbrainz_releases decided
                        where decided.library_id = albums.library_id and decided.album_key = albums.album_key)
        -- One disc, every track numbered once and titled apart: a track's number is its place on the release.
        and (select count(*) >= 4 and count(*) = count(distinct tracks.track_number)
                    and count(*) = count(distinct lower(tracks.title))
                    and bool_and(tracks.track_number > 0 and coalesce(tracks.disc_number, 0) in (0, 1))
             from library.local_tracks tracks where tracks.album_id = albums.id)
      order by albums.title, albums.album_key limit 1
    ), tracks as (
      select tracks.title, tracks.track_number, tracks.duration_seconds,
             row_number() over (order by tracks.track_number) as n
      from library.local_tracks tracks join album on album.id = tracks.album_id
    ), groups as (
      insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)
      select md5('band-cover-fixture-group')::uuid, '${PREFIX} ' || album.title, 'Album', now() from album
      returning mbid
    ), releases as (
      insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media, refreshed_at)
      select md5('band-cover-fixture-release')::uuid, groups.mbid, '${PREFIX} ' || album.title,
             jsonb_build_array(jsonb_build_object('position', 1, 'format', 'CD', 'tracks', (
               select jsonb_agg(jsonb_build_object(
                        'position', tracks.track_number, 'title', tracks.title,
                        'length', (tracks.duration_seconds * 1000)::bigint,
                        'recording_id', ${recording('tracks.n')}::text) order by tracks.track_number)
               from tracks))),
             now()
      from album cross join groups
      returning mbid, release_group_mbid
    ), decisions as (
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
        release_mbid, match_quality, decision_source, matcher_version, observed_at, track_recordings)
      select (${FIXTURE_LIBRARY_SQL}), album.album_key, 'release', releases.release_group_mbid, releases.mbid,
             'order_exact', 'automatic', 2, now(),
             (select jsonb_agg(jsonb_build_object('disc_number', 1, 'track_number', tracks.track_number,
                                                  'recording_mbid', ${recording('tracks.n')}::text)
                               order by tracks.track_number) from tracks)
      from album cross join releases
      returning album_key
    ), covers as (
      insert into integration.musicbrainz_recording_covers (recording_mbid, cover_of_work_mbid, refreshed_at)
      select ${recording('n')}, case when n <= 3 then ${work('n')} end, now()
      from unnest(array[${SEEDED}]) n where (select count(*) from decisions) = 1
      returning recording_mbid
    ), originals as (
      insert into integration.musicbrainz_work_originals (work_mbid, state, original_artist_credit, checked_at)
      select ${work('n')}, case when n = 3 then 'undetermined' else 'found' end,
             case n when 1 then ${sql(ORIGINAL_BAND)} when 2 then (select artist from album) end, now()
      from unnest(array[1, 2, 3]) n where (select count(*) from covers) = 4
      returning work_mbid
    )
    select album.title || E'\\n' || (select string_agg(tracks.title, E'\\n' order by tracks.n) from tracks where tracks.n <= 4)
    from album where (select count(*) from originals) = 3`);
  const [album, ...titles] = String(lines || '').split(/\r?\n/);
  if (!album || titles.length !== 4) {
    throw new Error(`${BAND_COVER_ARTIST} has no single-disc album of four numbered tracks to seed.`);
  }
  return { album, covered: titles[0], ownSong: titles[1], undetermined: titles[2], noCover: titles[3] };
}
