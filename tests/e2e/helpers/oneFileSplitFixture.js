import { randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import fs from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';

import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');

export const ONE_FILE_SONGS = ['Harbor Gate', 'Low Tide Signal', 'Copper Morning'];

// An album held as one MP3: each song a tone of its own (3 s), then 0.6 s of silence, as a release in one file.
const GENERATE = String.raw`
import json, subprocess, sys
from pathlib import Path
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

folder, artist, album, clash = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
folder.mkdir(parents=True)
audio = folder / f"{album}.mp3"
tone = "0.5*lt(mod(t\\,3.6)\\,3)*sin(2*PI*(440+220*floor(t/3.6))*t)"
subprocess.run([resolve_ffmpeg_executable(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                f"aevalsrc={tone}|{tone}:s=44100:d=10.8", "-c:a", "libmp3lame", "-metadata", f"artist={artist}",
                "-metadata", f"album_artist={artist}", "-metadata", f"album={album}", "-metadata", f"title={album}",
                "-metadata", "date=2011", str(audio)], check=True, capture_output=True, timeout=120)
if clash:
    # A folder already named like the first new file: the split refuses before it touches the original.
    (folder / clash).mkdir()
print(json.dumps({"audio": str(audio)}))
`;

// After a scan indexed it: the album matched to its three-song release held in one file, its file measured by the
// levels lane's own measuring, and its Edits Queue rows compared, as after a matching run.
const MATCH = String.raw`
import json, sys
from pathlib import Path
import psycopg
from psycopg.rows import dict_row
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from music_app.services.one_file_gaps import measure_levels
from music_app.services.one_file_levels_postgres import PostgresOneFileLevels, file_identity

database_url, audio, artist, album, group, release = sys.argv[1:7]
songs = json.loads(sys.argv[7])
connect = lambda url: psycopg.connect(url, row_factory=dict_row)
config = {"ALBUM_HAVEN_APP_DATABASE_URL": database_url}
with connect(database_url) as connection:
    found = connection.execute(
        "select albums.id, albums.album_key from library.local_track_files files"
        " join library.local_tracks tracks on tracks.id = files.track_id"
        " join library.local_albums albums on albums.id = tracks.album_id where files.private_path = %s",
        (audio,)).fetchone()
    credit = [{"name": artist, "artist_name": artist, "join_phrase": ""}]
    media = [{"position": 1, "tracks": [{"position": number, "title": title, "artist_credit": credit, "length": 3600}
                                        for number, title in enumerate(songs, start=1)]}]
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, %s, now())", (group, album))
    connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit,"
                       " media, refreshed_at) values (%s, %s, %s, %s, %s, now())",
                       (release, group, album, json.dumps(credit), json.dumps(media)))
    # The app runs with its workers on: its matcher may have stored its own decision for the new album already, and
    # would decide the album again under an older matcher version. The fixture's decision replaces it, pinned.
    connection.execute("delete from library.local_album_musicbrainz_releases decided using library.local_albums albums"
                       " where albums.id = %s and decided.library_id = albums.library_id"
                       " and decided.album_key = albums.album_key", (found["id"],))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, matcher_version, observed_at, match_quality, signals)"
        " select library_id, album_key, 'release', %s, %s, 999, now(), 'order_exact',"
        " array['durations', 'whole_release_in_one_file'] from library.local_albums where id = %s",
        (group, release, found["id"]))
path = Path(audio)
PostgresOneFileLevels(config, connect=connect).put(
    path, measure_levels(path, ffmpeg_executable=resolve_ffmpeg_executable()), file_identity(path))
MusicBrainzCorrectionsPostgresRepository(config, connect=connect).refresh(album_ids=[found["id"]])
print(json.dumps({"albumKey": found["album_key"]}))
`;

// The file each of the album's songs is played from, as the library holds it: {title: path}.
const SONG_FILES = String.raw`
import json, sys
import psycopg

with psycopg.connect(sys.argv[1]) as connection:
    found = connection.execute(
        "select tracks.title, files.private_path from library.local_albums albums"
        " join library.local_tracks tracks on tracks.album_id = albums.id"
        " join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false"
        " where albums.album_key = %s", (sys.argv[2],)).fetchall()
print(json.dumps(dict(found)))
`;

async function runPython(script, args) {
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', script, ...args],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true, maxBuffer: 1024 * 1024 });
  return JSON.parse(stdout.trim().split(/\r?\n/).at(-1));
}

// Made while the app is stopped, before the scan that indexes it. `clash`: the split's first new file name is
// already taken (by a folder), so its Write to files fails.
export async function createOneFileSplitFixture({ clash = false } = {}) {
  const token = randomUUID().replaceAll('-', '').slice(0, 8);
  const artist = `Marlow Kite E2E ${token}`;
  const album = `Tidewater Hours ${token}`;
  // Each case's own copy (test-data-matrix.json): the written split's, or the refused one's.
  const owned = path.join(resolveWritableFixtureMediaRoot(), 'cases', clash ? 'one-file-split-refused' : 'one-file-split-written');
  const folder = path.join(owned, artist, album);
  const { audio } = await runPython(GENERATE, [folder, artist, album, clash ? `01 - ${ONE_FILE_SONGS[0]}.mp3` : '']);
  return { owned, folder, artist, album, audio, token,
    parts: ONE_FILE_SONGS.map((song, index) => path.join(folder, `0${index + 1} - ${song}.mp3`)) };
}

// Matches the scanned album to its release in one file; its split then waits in the Edits Queue.
export async function matchOneFileSplitFixture(fixture) {
  const databaseUrl = String(process.env.DATABASE_MIGRATOR_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  const group = `00000000-0000-4000-8000-${fixture.token.padStart(12, '0')}`;
  const release = `00000000-0000-4000-9000-${fixture.token.padStart(12, '0')}`;
  const { albumKey } = await runPython(MATCH, [databaseUrl, fixture.audio, fixture.artist, fixture.album, group,
    release, JSON.stringify(ONE_FILE_SONGS)]);
  return albumKey;
}

// Pages name a file by an opaque mark, so the songs' real files are read from the library.
export async function readOneFileSplitSongFiles(fixture) {
  const databaseUrl = String(process.env.DATABASE_MIGRATOR_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  return runPython(SONG_FILES, [databaseUrl, fixture.albumKey]);
}

// The album folder's files, by name.
export async function listOneFileSplitFolder(fixture) {
  return (await fs.readdir(fixture.folder)).sort();
}

export async function readOneFileAudio(fixture) {
  return fs.readFile(fixture.audio);
}

export async function readOneFileSheet(fixture) {
  return fs.readFile(path.join(fixture.folder, `${fixture.album}.cue`));
}

// Where the root's trash folder keeps this case's files: under each day's date, at their place in the root.
async function trashedCaseFolders(fixture) {
  const root = resolveWritableFixtureMediaRoot();
  const trash = path.join(root, '.album-haven-trash');
  const days = existsSync(trash) ? await fs.readdir(trash) : [];
  return days.map((day) => path.join(trash, day, path.relative(root, fixture.owned))).filter(existsSync);
}

export async function removeOneFileSplitFixture(fixture) {
  if (existsSync(fixture.owned)) await fs.rm(fixture.owned, { recursive: true });
  for (const folder of await trashedCaseFolders(fixture)) await fs.rm(folder, { recursive: true });
}
