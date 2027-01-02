// One album in two folders (two copies) whose songs show what MusicBrainz knows of them, for FTC-MBID-087: a cover
// of another band's song, a guest, and a song the release names where the tag says "Untitled". The files are written
// under one uniquely owned folder of the run's own media copy and found by the normal full scan; the MusicBrainz rows
// are seeded into the run's own isolated database, as a finished matching run leaves them, and the app's own
// comparison of the album then stores the corrected title from them.
import { execFile } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { executeFixtureSql } from './seriesTreeFixture.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');

const OWNER_PREFIX = 'E2E Copy Shown Songs ';
export const COPY_ALBUM = 'Twice Pressed';
export const COPY_FOLDERS = ['First pressing', 'Second pressing'];
export const ORIGINAL_BAND = 'Ironvale';
export const GUEST = 'Solo Voice';
// What each copy's tab shows, in order: the shown title, the cover text and the guest line.
export const SHOWN_SONGS = [
  { tag: 'Steel Gate', title: 'Steel Gate', cover: `(${ORIGINAL_BAND} cover)`, guest: '' },
  { tag: 'Own Song', title: 'Own Song', cover: '', guest: `feat. ${GUEST}` },
  { tag: 'Untitled', title: 'Lantern Quay', cover: '', guest: '' },
];

const GENERATE = `
import json, shutil, sys
from pathlib import Path
from mutagen.id3 import ID3, TALB, TPE1, TPE2, TIT2, TRCK, TPOS, TDRC
from PIL import Image
root = Path(sys.argv[1]).resolve(strict=True)
owner = root / sys.argv[2]
if owner.exists():
    raise RuntimeError("Owned copy fixture already exists")
source = next(root.rglob("*.mp3"), None)
if source is None:
    raise RuntimeError("The copy fixture requires one generated MP3 source")
for folder in json.loads(sys.argv[4]):
    for number, title in enumerate(json.loads(sys.argv[5]), start=1):
        destination = owner / folder / f"{number:02d}.mp3"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        tags = ID3(destination)
        tags.clear()
        for frame in [TALB(encoding=3, text=[sys.argv[3]]), TPE1(encoding=3, text=[sys.argv[2]]),
                      TPE2(encoding=3, text=[sys.argv[2]]), TIT2(encoding=3, text=[title]),
                      TRCK(encoding=3, text=[str(number)]), TPOS(encoding=3, text=["1"]),
                      TDRC(encoding=3, text=["2026"])]:
            tags.add(frame)
        tags.save(destination)
    Image.new("RGB", (1200, 1200), "teal").save(owner / folder / "cover.png")
print(json.dumps({"owner": str(owner)}))
`;

// The application's own comparison of the seeded album, as the worker that matched it would ask for: it stores the
// release's title for the song the files call "Untitled". Prints how many albums it compared, each file's stored
// corrected title by track number, and the rows the comparison stored (field, track, kind, mode).
const COMPARE = `
import json
import sys
import psycopg
from psycopg.rows import dict_row
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

with psycopg.connect(sys.argv[1], row_factory=dict_row) as connection:
    albums = [row["id"] for row in connection.execute(
        "select albums.id from library.local_albums albums"
        " join library.local_album_musicbrainz_releases decided"
        "   on decided.library_id = albums.library_id and decided.album_key = albums.album_key"
        " where decided.release_mbid = md5('copy-shown-songs-release-')::uuid").fetchall()]
repository = MusicBrainzCorrectionsPostgresRepository(
    {"ALBUM_HAVEN_APP_DATABASE_URL": sys.argv[1]},
    connect=lambda url: psycopg.connect(url, row_factory=dict_row))
compared = repository.refresh(album_ids=albums) if albums else 0
with psycopg.connect(sys.argv[1], row_factory=dict_row) as connection:
    titles = [[row["track_number"], row["corrected_title"]] for row in connection.execute(
        "select track_number, corrected_title from library.local_tracks where album_id = any(%s)"
        " order by track_number, id", (albums,)).fetchall()]
    rows = [[row["field"], row["track_number"], row["kind"], row["mode"]] for row in connection.execute(
        "select stored.field, stored.track_number, stored.kind, stored.mode"
        " from library.local_album_musicbrainz_correction_rows stored"
        " join library.local_albums albums"
        "   on albums.library_id = stored.library_id and albums.album_key = stored.album_key"
        " where albums.id = any(%s) order by stored.field, stored.track_number", (albums,)).fetchall()]
print(json.dumps({"compared": compared, "titles": titles, "rows": rows}))
`;

const sql = (value) => `'${String(value).replaceAll("'", "''")}'`;
const owned = (kind, n = "''") => `md5('copy-shown-songs-${kind}-' || ${n})::uuid`;
const NUMBERS = SHOWN_SONGS.map((_song, index) => index + 1).join(', ');

export async function createCopyShownSongsFiles(artist) {
  if (!new RegExp(`^${OWNER_PREFIX}[a-z0-9]+$`, 'u').test(artist)) throw new Error('Invalid fixture ownership name');
  const mediaRoot = resolveWritableFixtureMediaRoot();
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', GENERATE, mediaRoot, artist,
    COPY_ALBUM, JSON.stringify(COPY_FOLDERS), JSON.stringify(SHOWN_SONGS.map((song) => song.tag))], {
    encoding: 'utf8', windowsHide: true,
  });
  return { ...JSON.parse(stdout), artist, album: COPY_ALBUM, mediaRoot };
}

export async function removeCopyShownSongsFiles(fixture) {
  const resolved = path.resolve(fixture.owner);
  if (path.dirname(resolved) !== path.resolve(fixture.mediaRoot)
      || !path.basename(resolved).startsWith(OWNER_PREFIX)) throw new Error('Unsafe fixture removal');
  await fs.rm(resolved, { recursive: true });
}

export async function removeCopyShownSongsRows() {
  const ofSeededAlbum = (row) => `exists (
    select 1 from library.local_album_musicbrainz_releases decided
    where decided.release_mbid = ${owned('release')} and decided.library_id = ${row}.library_id
      and decided.album_key = ${row}.album_key)`;
  await executeFixtureSql(`
    delete from library.local_album_musicbrainz_correction_groups stored where ${ofSeededAlbum('stored')};
    delete from library.local_album_musicbrainz_correction_rows stored where ${ofSeededAlbum('stored')};
    delete from library.local_album_musicbrainz_correction_decisions stored where ${ofSeededAlbum('stored')};
    delete from library.local_album_musicbrainz_corrections stored where ${ofSeededAlbum('stored')};
    delete from library.local_album_musicbrainz_releases where release_mbid = ${owned('release')};
    delete from integration.musicbrainz_releases where mbid = ${owned('release')};
    delete from integration.musicbrainz_release_groups where mbid = ${owned('group')};
    delete from integration.musicbrainz_recording_covers
    where recording_mbid in (select ${owned('recording', 'n')} from unnest(array[${NUMBERS}]) n);
    delete from integration.musicbrainz_work_originals where work_mbid = ${owned('work', '1')};`);
}

// The scanned album (one album holding both folders' files) matched to a release of its three songs, with what the
// cover-credit worker stores for them: song 1 covers a work whose original band is found, song 2 credits a guest in
// both copies' files, and the release names song 3, which the files call "Untitled".
export async function seedCopyShownSongsRows(fixture) {
  await removeCopyShownSongsRows();
  const titles = `case songs.n ${SHOWN_SONGS.map((song, index) => `when ${index + 1} then ${sql(song.title)}`).join(' ')} end`;
  const seeded = await executeFixtureSql(`
    with album as (
      select albums.id, albums.library_id, albums.album_key, albums.title
      from library.local_albums albums
      join library.local_artists artists on artists.id = albums.artist_id
      where artists.name = ${sql(fixture.artist)} and albums.title = ${sql(COPY_ALBUM)}
    ), songs as (
      select tracks.track_number as n, max(tracks.duration_seconds) as seconds
      from library.local_tracks tracks join album on album.id = tracks.album_id
      group by tracks.track_number
    ), groups as (
      insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)
      select ${owned('group')}, album.title, 'Album', now() from album where (select count(*) from album) = 1
      returning mbid
    ), releases as (
      insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media, refreshed_at)
      select ${owned('release')}, groups.mbid, album.title,
             jsonb_build_array(jsonb_build_object('position', 1, 'format', 'CD', 'track_count', (select count(*) from songs),
               'tracks', (select jsonb_agg(jsonb_build_object('position', songs.n, 'title', ${titles},
                            'length', (greatest(coalesce(songs.seconds, 1), 1) * 1000)::bigint,
                            'recording_id', ${owned('recording', 'songs.n')}::text) order by songs.n)
                          from songs))),
             now()
      from album cross join groups
      returning mbid, release_group_mbid
    ), decisions as (
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
        release_mbid, match_quality, track_order_differs, track_pairing, signals, decision_source, matcher_version,
        observed_at, track_recordings)
      select album.library_id, album.album_key, 'release', releases.release_group_mbid, releases.mbid,
             'order_exact', false,
             (select jsonb_agg(jsonb_build_object('disc_number', 1, 'track_number', songs.n,
                                                  'release_disc', 1, 'release_position', songs.n) order by songs.n) from songs),
             '{track_list,track_count}', 'automatic', 2, now(),
             (select jsonb_agg(jsonb_build_object('disc_number', 1, 'track_number', songs.n,
                                                  'recording_mbid', ${owned('recording', 'songs.n')}::text)
                               order by songs.n) from songs)
      from album cross join releases
      returning album_key
    ), covers as (
      insert into integration.musicbrainz_recording_covers (recording_mbid, cover_of_work_mbid, refreshed_at)
      select ${owned('recording', 'n')}, case when n = 1 then ${owned('work', '1')} end, now()
      from unnest(array[${NUMBERS}]) n where (select count(*) from decisions) = 1
      returning recording_mbid
    ), originals as (
      insert into integration.musicbrainz_work_originals (work_mbid, state, original_artist_credit, checked_at)
      select ${owned('work', '1')}, 'found', ${sql(ORIGINAL_BAND)}, now()
      where (select count(*) from covers) = ${SHOWN_SONGS.length}
      returning work_mbid
    ), guests as (
      update library.local_tracks tracks
      set metadata = coalesce(tracks.metadata, '{}'::jsonb) || jsonb_build_object('secondaryCredit', ${sql(`feat. ${GUEST}`)})
      from album where tracks.album_id = album.id and tracks.track_number = 2 and (select count(*) from originals) = 1
      returning 1
    )
    select (select count(*) from songs) || ' songs, ' || (select count(*) from guests) || ' guest files'`);
  const expected = `${SHOWN_SONGS.length} songs, ${COPY_FOLDERS.length} guest files`;
  if (String(seeded || '').trim() !== expected) {
    throw new Error(`The scanned copies are not one album of ${expected}: seeded "${seeded}".`);
  }
  const databaseUrl = String(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', COMPARE, databaseUrl],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  const stored = JSON.parse(stdout);
  const corrected = SHOWN_SONGS.flatMap((song, index) => (song.tag === song.title ? [] : [[index + 1, song.title]]));
  const wanted = corrected.flatMap((entry) => COPY_FOLDERS.map(() => entry));
  const got = stored.titles.filter(([, title]) => title !== null);
  if (stored.compared !== 1 || JSON.stringify(got) !== JSON.stringify(wanted)) {
    throw new Error(`The comparison of the seeded album did not store the corrected title for each copy's file: ${stdout.trim()}`);
  }
}
