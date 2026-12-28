import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import fs from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';

import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');

// Folders of songs without an artist, an album or a title tag, named as such files are. The songs of the first two are
// those of a release the fixture MusicBrainz has (isolatedLibraryApp.py, MUSICBRAINZ_UNTAGGED_RELEASES), each file as
// long as the release says. WHOLE holds all of its release, PART all but the last song, OWN songs of no release.
export const WHOLE = {
  artist: 'Ember Lighthouse', album: 'Glass Weather',
  songs: [['Paper Lantern Sky', 20], ['Nine Cold Bridges', 26], ['The Copper Rain', 32], ['Winter Telegraph', 38],
    ['Slow Meridian', 44]],
};
export const PART = {
  artist: 'Vesper Mill', album: 'Orchard Radio',
  songs: [['Signal Tree', 23], ['A Room of Bells', 29], ['Grain Elevator Hymn', 35], ['Late Frost', 41]],
};
export const OWN = { folder: 'Kitchen recordings', songs: [['Kettle Sketch', 17], ['Stairwell Hum', 19]] };
// The year is the one tag the files have.
export const YEAR = '1998';
export const fileTitle = (place, title) => `${String(place + 1).padStart(2, '0')} - ${title}`;

const GENERATE = String.raw`
import json, subprocess, sys
from pathlib import Path
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

for number, (path, seconds) in enumerate(json.loads(sys.argv[1])):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([resolve_ffmpeg_executable(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={300 + 20 * number}:duration={seconds}", "-c:a", "libmp3lame", "-b:a", "48k",
                    "-metadata", f"date={sys.argv[2]}", path], check=True, capture_output=True, timeout=120)
`;

// While the app is stopped, before the scan that indexes them.
export async function createUntaggedFoldersFixture() {
  const owned = path.join(resolveWritableFixtureMediaRoot(), 'cases', 'untagged-folders');
  const files = [WHOLE, PART, OWN].flatMap(({ folder, artist, album, songs }) => songs.map(([title, seconds], place) => [
    path.join(owned, folder || `${artist} - ${album}`, `${fileTitle(place, title)}.mp3`), seconds]));
  await promisify(execFile)(resolvePlaywrightPython(process.env), ['-c', GENERATE, JSON.stringify(files), YEAR],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  return { owned };
}

export async function removeUntaggedFoldersFixture({ owned }) {
  if (existsSync(owned)) await fs.rm(owned, { recursive: true });
}
