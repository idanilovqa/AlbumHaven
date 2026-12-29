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

// Songs outside any album, each with a misspelled title: MusicBrainz has the other one, and the change waits.
export const LOOSE_SONGS = [
  { tagged: 'Harbuor Lamp', released: 'Harbour Lamp' },
  { tagged: 'Copper Feild', released: 'Copper Field' },
  { tagged: 'Quiet Watre', released: 'Quiet Water' },
];

// Each song a file of its own, a 3 s tone, without an album tag: the scan labels it "Missing album", which makes it a loose
// track to the matcher. One tagged "Non-Album Tracks" gets no such label.
const GENERATE = String.raw`
import json, subprocess, sys
from pathlib import Path
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

folder, artist, songs = Path(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3])
folder.mkdir(parents=True)
files = []
for number, song in enumerate(songs, start=1):
    audio = folder / f"{song['tagged']}.mp3"
    subprocess.run([resolve_ffmpeg_executable(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={330 + 110 * number}:sample_rate=44100:duration=3", "-c:a", "libmp3lame",
                    "-metadata", f"artist={artist}", "-metadata", f"title={song['tagged']}",
                    "-metadata", "date=2012", str(audio)],
                   check=True, capture_output=True, timeout=120)
    files.append(str(audio))
print(json.dumps({"files": files}))
`;

// After a scan indexed them, while the app is stopped: the songs' matches and changes, stored by the app's own store as
// its matcher does. The texts a search reads are then filled for the changes that were seeded without them, by the
// app's own one-time fill, which in a library made for the tests ended before there were any.
const MATCH = String.raw`
import json, sys
from datetime import datetime, timezone
import psycopg
from psycopg.rows import dict_row
from music_app.services.loose_album_scope import LOOSE_FILE_SQL
from music_app.services.musicbrainz_corrections_search import FILL_REASON, fill_search_texts
from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

database_url, artist = sys.argv[1:3]
files, songs = json.loads(sys.argv[3]), json.loads(sys.argv[4])
connect = lambda url: psycopg.connect(url, row_factory=dict_row)
with connect(database_url) as connection:
    found = {row["private_path"]: row for row in connection.execute(
        f"select files.private_path, tracks.library_id, tracks.id as track_id,"
        f" tracks.duration_seconds, {LOOSE_FILE_SQL} as loose"
        f" from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id"
        f" where files.private_path = any(%s) and files.scan_cache_stale is false", (files,)).fetchall()}
    if set(found) != set(files) or not all(row["loose"] for row in found.values()):
        raise RuntimeError(f"{len(found)} of {len(files)} songs are in the library,"
                           f" {sum(bool(row['loose']) for row in found.values())} of them outside an album")
jobs = LooseTrackJobs({"ALBUM_HAVEN_APP_DATABASE_URL": database_url}, connect=connect)
for path, song in zip(files, songs, strict=True):
    row = found[path]
    # The values the matcher asks with: asked again with the same ones, it leaves the song's match as it is.
    jobs.store({"library_id": row["library_id"], "track_id": row["track_id"], "title": song["tagged"], "artist": artist,
                "album": "", "year": "2012", "duration_seconds": row["duration_seconds"] or 0},
               {"state": "review"},
               [{"field": "title", "state": "review", "current_value": song["tagged"], "proposed_value": song["released"]}],
               reason="matched", observed_at=datetime.now(timezone.utc))
with connect(database_url) as connection:
    connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = %s", (FILL_REASON,))
while True:
    with connect(database_url) as connection:
        if not fill_search_texts(connection):
            break
print(json.dumps({"changes": len(files)}))
`;

async function runPython(script, args) {
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', script, ...args],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true, maxBuffer: 1024 * 1024 });
  return JSON.parse(stdout.trim().split(/\r?\n/).at(-1));
}

// Made while the app is stopped, before the scan that indexes them.
export async function createLooseTrackChangesFixture() {
  const artist = `Marlow Kite Loose ${randomUUID().replaceAll('-', '').slice(0, 8)}`;
  // This case's own copy (test-data-matrix.json).
  const owned = path.join(resolveWritableFixtureMediaRoot(), 'cases', 'edits-queue-loose-filter');
  const { files } = await runPython(GENERATE, [path.join(owned, artist), artist, JSON.stringify(LOOSE_SONGS)]);
  return { owned, artist, files };
}

export async function storeLooseTrackChanges(fixture) {
  const databaseUrl = String(process.env.DATABASE_MIGRATOR_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  await runPython(MATCH, [databaseUrl, fixture.artist, JSON.stringify(fixture.files), JSON.stringify(LOOSE_SONGS)]);
}

export async function removeLooseTrackChangesFixture(fixture) {
  if (existsSync(fixture.owned)) await fs.rm(fixture.owned, { recursive: true });
}
