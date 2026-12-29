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

const numberedFile = (title, place) => `${String(place + 1).padStart(2, '0')} - ${title}`;

// Folders of songs without an artist, an album or a title tag, named as such files are. The songs of the first two are
// those of a release the fixture MusicBrainz has (isolatedLibraryApp.py, MUSICBRAINZ_UNTAGGED_RELEASES), each file as
// long as the release says. NAMED and KEPT are in folders that name an artist and an album: NAMED misspells its
// release's title, KEPT is of no release. The WORKS of a cycle are of no release either, their songs numbered on two
// discs each. The other folders name no artist and their songs have no numbers: WHOLE holds all of its release, PART
// all but the last song, OWN songs of no release.
export const NAMED = {
  artist: 'Linden Quarry', album: 'Paper Atlas', shown: 'Paper Atlass', folder: 'Linden Quarry - Paper Atlass',
  file: numberedFile,
  songs: [['Folded Coast', 22], ['Margin of Snow', 28], ['Compass Rose Waltz', 34], ['Uncharted Porch', 40]],
};
export const KEPT = {
  artist: 'Kestrel Row', album: 'Attic Tapes', folder: 'Kestrel Row - Attic Tapes',
  file: numberedFile,
  songs: [['Rafter Song', 18], ['Dust and Radio', 21], ['Trunk Lid', 25]],
};
const COMPOSER = 'Ilse Varga';
export const WORKS = [['Frost Opera', 12], ['Thaw Opera', 15]].map(([album, seconds], place) => ({
  artist: COMPOSER, album, folder: `${COMPOSER}/Winter Cycle/0${place + 1}-${album}`,
  songs: ['Overture of Rime', 'Lake Aria', 'Sleigh Duet', 'Last Icicle'].map((title, number) => [title, seconds + number]),
  file: (title, number) => {
    const disc = number < 2 ? 1 : 2;
    return `CD ${disc}/${album} - Disk ${disc} - 0${number % 2 + 1} - ${title}`;
  },
}));
export const WHOLE = {
  folder: 'Rip of Glass Weather', artist: 'Ember Lighthouse', album: 'Glass Weather',
  songs: [['Paper Lantern Sky', 20], ['Nine Cold Bridges', 26], ['The Copper Rain', 32], ['Winter Telegraph', 38],
    ['Slow Meridian', 44]],
};
export const PART = {
  folder: 'Rip of Orchard Radio', artist: 'Vesper Mill', album: 'Orchard Radio',
  songs: [['Signal Tree', 23], ['A Room of Bells', 29], ['Grain Elevator Hymn', 35], ['Late Frost', 41]],
};
export const OWN = { folder: 'Kitchen recordings', songs: [['Kettle Sketch', 17], ['Stairwell Hum', 19]] };
// The year is the one tag the files have.
export const YEAR = '1998';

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
  const files = [NAMED, KEPT, ...WORKS, WHOLE, PART, OWN].flatMap(({ folder, songs, file = (title) => title }) => (
    songs.map(([title, seconds], place) => [path.join(owned, folder, `${file(title, place)}.mp3`), seconds])));
  await promisify(execFile)(resolvePlaywrightPython(process.env), ['-c', GENERATE, JSON.stringify(files), YEAR],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  return { owned };
}

export async function removeUntaggedFoldersFixture({ owned }) {
  if (existsSync(owned)) await fs.rm(owned, { recursive: true });
}
