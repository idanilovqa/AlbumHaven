// Seeds Delivery 2's tag-warning cases into the run's own isolated database, after its checkpoint restore and
// before its app starts (through musicbrainzIdentityFixture.js --case, as every "musicbrainz:" scenario is): one
// fixture album matched to a MusicBrainz release whose titles are the album's own (so the editor opens with no
// difference), optionally one track already differing, and the band's other albums matched to release groups (the
// titles row 11 knows). Every identifier is derived from the album key.
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { resolvePsqlCommands } from './postgresClientCommand.js';

const execFileAsync = promisify(execFile);
// Seeded decisions are manual, as a match picked by hand is: the release matcher rewrites only automatic ones, and it
// re-decides every automatic decision of a band once any album of the band is due, whatever its version.
const SEEDED_MATCHER_VERSION = 999;

function literal(value) {
  return `convert_from(decode('${Buffer.from(String(value)).toString('base64')}','base64'),'UTF8')`;
}

async function sql(statement) {
  const connection = resolveIsolatedE2ESetupConnection(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL);
  const env = { ...process.env, PGCLIENTENCODING: 'UTF8' };
  delete env.PGDATABASE;
  if (connection.password) env.PGPASSWORD = connection.password;
  const commands = resolvePsqlCommands(env, process.platform);
  for (let index = 0; index < commands.length; index += 1) {
    try {
      const result = await execFileAsync(commands[index], ['--no-psqlrc', '--quiet', '--tuples-only', '--no-align',
        `--dbname=${connection.databaseTarget}`, '--set=ON_ERROR_STOP=1', '--command', statement],
      { env, windowsHide: true, encoding: 'utf8' });
      return String(result.stdout || '').trim();
    } catch (error) {
      if (error?.code !== 'ENOENT' || index === commands.length - 1) throw error;
    }
  }
  return '';
}

const ALBUM = (artist, album) => `(select albums.id, albums.library_id, albums.album_key, albums.title
  from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
  where artists.name = ${literal(artist)} and albums.title = ${literal(album)}
    and exists (select 1 from library.local_tracks tracks where tracks.album_id = albums.id)
  order by albums.id limit 1)`;

// The album's match: a release titled and credited as the album is tagged, one medium of its tracks in order.
// ``differingTitle`` renames that track number on the release, so the editor opens with a difference (row 6).
export async function seedMatchedRelease({ artist, album, year = '2026', differingTitle = null }) {
  const seeded = await sql(`
    with picked as ${ALBUM(artist, album)},
    group_row as (
      insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)
      select md5('mbtw-group-' || album_key)::uuid, title, ${literal(year)}, now() from picked
      on conflict (mbid) do update set title = excluded.title returning mbid
    ), release_row as (
      insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date, artist_credit, media,
                                                    refreshed_at)
      select md5('mbtw-release-' || picked.album_key)::uuid, md5('mbtw-group-' || picked.album_key)::uuid, picked.title,
             ${literal(year)},
             jsonb_build_array(jsonb_build_object('name', ${literal(artist)}, 'artist_name', ${literal(artist)},
                                                  'joinphrase', '')),
             jsonb_build_array(jsonb_build_object('position', 1, 'tracks', (
               select jsonb_agg(jsonb_build_object('position', tracks.track_number,
                 'title', case when ${differingTitle ? `tracks.track_number = ${Number(differingTitle.track)}` : 'false'}
                               then ${differingTitle ? literal(differingTitle.title) : 'null'} else tracks.title end,
                 'length', greatest(coalesce(tracks.duration_seconds, 1), 1) * 1000) order by tracks.track_number)
               from library.local_tracks tracks where tracks.album_id = picked.id)))
             , now()
      from picked, group_row
      on conflict (mbid) do update set media = excluded.media returning mbid
    )
    -- The release lists the album's tracks in its order (order_exact): its tracks pair by position, as the
    -- matcher pairs an exact tracklist, so a renamed track is still the same track.
    insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
      release_mbid, disc_position, original_year, match_quality, decision_source, matcher_version, observed_at)
    select picked.library_id, picked.album_key, 'release', group_row.mbid, release_row.mbid, 1, ${literal(year)}::smallint,
      'order_exact', 'manual', ${SEEDED_MATCHER_VERSION}, now()
    from picked, group_row, release_row
    on conflict (library_id, album_key) do update set state = 'release', release_group_mbid = excluded.release_group_mbid,
      release_mbid = excluded.release_mbid, original_year = excluded.original_year, match_quality = excluded.match_quality
    returning album_key`);
  if (!seeded) throw new Error(`No fixture album ${artist} / ${album} with tracks to match.`);
  return { albumKey: seeded };
}

// Pairs each of a matched album's songs with its place on the release (seedMatchedRelease lists them in order).
async function seedTrackPairing({ artist, album }) {
  const paired = await sql(`
    with picked as ${ALBUM(artist, album)}
    update library.local_album_musicbrainz_releases decisions
    set track_pairing = (
      select jsonb_agg(jsonb_build_object('local_track_id', tracks.id, 'track_number', tracks.track_number,
        'disc_number', coalesce(tracks.disc_number, 1), 'release_disc', 1, 'release_position', tracks.track_number,
        'length_delta_s', 0, 'joined', false) order by tracks.track_number)
      from library.local_tracks tracks where tracks.album_id = picked.id)
    from picked where decisions.library_id = picked.library_id and decisions.album_key = picked.album_key
    returning decisions.album_key`);
  if (!paired) throw new Error(`No match of ${artist} / ${album} to pair.`);
}

// Sets every file of ``album`` apart, as a scan does that finds them to be copies of ``original``'s songs outside its
// folder: the same titles and lengths. Returns the release the original is matched to.
export async function setAlbumApartAsCopies({ artist, album, original }) {
  const release = await sql(`
    with copied as ${ALBUM(artist, album)}, held as ${ALBUM(artist, original)},
    songs as (
      select tracks.title, tracks.duration_seconds, row_number() over (order by tracks.track_number, tracks.id) as place,
             count(*) over () as total
      from library.local_tracks tracks join held on tracks.album_id = held.id
    ), copies as (
      select tracks.id, row_number() over (order by tracks.track_number, tracks.id) as place
      from library.local_tracks tracks join copied on tracks.album_id = copied.id
    ), pairs as (
      select copies.id, songs.title, songs.duration_seconds
      from copies join songs on songs.place = (copies.place - 1) % songs.total + 1
    ), renamed as (
      update library.local_tracks tracks set title = pairs.title, duration_seconds = pairs.duration_seconds
      from pairs where tracks.id = pairs.id returning tracks.id
    ), apart as (
      update library.local_track_files files
      set metadata = jsonb_set(files.metadata, '{scan_cache,file_entry}', (files.metadata #> '{scan_cache,file_entry}')
        || jsonb_build_object('title', pairs.title,
                              'local_album_membership_problem', 'Duplicate track outside album folder'))
      from pairs where files.track_id = pairs.id returning files.id
    )
    select decisions.release_mbid from library.local_album_musicbrainz_releases decisions, held
    where decisions.library_id = held.library_id and decisions.album_key = held.album_key
      and (select count(*) from apart) > 0 and (select count(*) from renamed) > 0`);
  if (!release) throw new Error(`No files of ${artist} / ${album} to set apart, or no release of ${original}.`);
  return release;
}

// The band's other albums, each matched to a release group titled ``title``: what row 11 knows about the band.
export async function seedKnownReleaseGroups({ artist, albums }) {
  for (const { album, title } of albums) {
    const seeded = await sql(`
      with picked as ${ALBUM(artist, album)},
      group_row as (
        insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)
        select md5('mbtw-group-' || album_key)::uuid, ${literal(title)}, '2026', now() from picked
        on conflict (mbid) do update set title = excluded.title returning mbid
      )
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
        decision_source, matcher_version, observed_at)
      select picked.library_id, picked.album_key, 'release_group', group_row.mbid, 'manual', ${SEEDED_MATCHER_VERSION}, now()
      from picked, group_row
      on conflict (library_id, album_key) do nothing
      returning album_key`);
    if (!seeded) throw new Error(`No fixture album ${artist} / ${album} to match to a release group.`);
  }
}

// What the save left: the album's match, and the tag exceptions it recorded (rows 7–8).
export async function readMatchAndExceptions({ artist, album }) {
  return JSON.parse(await sql(`
    with picked as ${ALBUM(artist, album)}
    select jsonb_build_object(
      'match', (select decisions.state from library.local_album_musicbrainz_releases decisions, picked
                where decisions.library_id = picked.library_id and decisions.album_key = picked.album_key),
      'exceptions', coalesce((select jsonb_agg(jsonb_build_object('field', exceptions.field,
                                'user_value', exceptions.user_value, 'musicbrainz_value', exceptions.musicbrainz_value)
                                order by exceptions.field)
                              from library.local_album_tag_exceptions exceptions, picked
                              where exceptions.library_id = picked.library_id
                                and exceptions.album_key = picked.album_key), '[]'::jsonb))`) || 'null');
}

export const TAG_WARNINGS = {
  artist: 'Album Rating Contract',
  album: 'Rating Absent',
  differingAlbum: 'Rating Zero',
  unmatchedAlbum: 'Rating Malformed',
  differingTrack: { track: 3, title: 'Lanterns Over Quillmere' },
  // The band's other album, known to MusicBrainz by a title no local album has (row 11's suggestion).
  knownTitle: 'Rating Rehearsals',
  year: '2026',
};

// The band is matched too (a manual match, as Delivery 1 seeds one): an unmatched band is looked up when the app
// starts, and the fake provider's "not found" would turn every one of its albums unresolved mid-test.
const BAND_MBID = '0e2e0001-0000-4000-8000-0000000000b1';

async function matched(fixture) {
  await fixture.matchArtist(TAG_WARNINGS.artist, { mbid: BAND_MBID, name: TAG_WARNINGS.artist });
  await seedMatchedRelease({ artist: TAG_WARNINGS.artist, album: TAG_WARNINGS.album, year: TAG_WARNINGS.year });
}

// Each receives musicbrainzIdentityFixture.js's fixture.
export const TAG_WARNING_CASES = {
  'FTC-MBTW-001': async (fixture) => {
    await matched(fixture);
    await seedMatchedRelease({ artist: TAG_WARNINGS.artist, album: TAG_WARNINGS.differingAlbum, year: TAG_WARNINGS.year,
      differingTitle: TAG_WARNINGS.differingTrack });
  },
  'FTC-MBTW-002': matched,
  'FTC-MBTW-003': matched,
  'FTC-MBTW-004': async (fixture) => {
    await matched(fixture);
    await seedKnownReleaseGroups({ artist: TAG_WARNINGS.artist,
      albums: [{ album: TAG_WARNINGS.unmatchedAlbum, title: TAG_WARNINGS.knownTitle }] });
  },
  'FTC-MBTW-005': matched,
  'FTC-MBTW-006': matched,
  'FTC-MBTW-007': matched,
  // Two matched albums of the band: one renamed to a name of its own, one renamed onto the band's third album.
  'FTC-MBID-088': async (fixture) => {
    await matched(fixture);
    await seedMatchedRelease({ artist: TAG_WARNINGS.artist, album: TAG_WARNINGS.differingAlbum, year: TAG_WARNINGS.year });
  },
  // Look ups from the album menu (musicbrainzLookup.functional.spec.js): one album matched, its others not.
  'FTC-MBID-049': matched,
  // A look up of an album whose files are all copies of the matched album's songs.
  'FTC-MBID-053': async (fixture) => {
    await matched(fixture);
    await seedTrackPairing({ artist: TAG_WARNINGS.artist, album: TAG_WARNINGS.album });
  },
};
