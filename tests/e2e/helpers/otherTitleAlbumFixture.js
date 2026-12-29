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

// An album the fixture MusicBrainz has only under another title (isolatedLibraryApp.py,
// MUSICBRAINZ_OTHER_TITLE_RELEASES): its songs in their order, but two of the files 8 and 9 seconds longer than the
// release says, so that the match is no certain one. The first title lacks its capitals: a change that needs no
// approval on any match.
export const OTHER_TITLE = {
  artist: 'Corvane Hollow', album: 'Copper Sundial', released: 'Night Ferry Almanac', year: '1998',
  release: '0e2e0001-0000-4000-8000-000000000268',
  misspelt: { tagged: 'lamplighter reel', released: 'Lamplighter Reel' },
  songs: [['lamplighter reel', 20], ['Seven Tin Swallows', 33], ['The Orchard Tide', 30], ['Marrow and Pine', 44],
    ['Widow of the Weir', 28], ['Last Boat to Ansgar', 33]],
};

const GENERATE = String.raw`
import json, subprocess, sys
from pathlib import Path
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

folder, album = Path(sys.argv[1]), json.loads(sys.argv[2])
folder.mkdir(parents=True)
files = []
for number, (title, seconds) in enumerate(album["songs"], start=1):
    audio = folder / f"{number:02d} - {title}.mp3"
    tags = {"artist": album["artist"], "album_artist": album["artist"], "album": album["album"], "title": title,
            "track": number, "date": album["year"]}
    subprocess.run([resolve_ffmpeg_executable(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={300 + 40 * number}:duration={seconds}", "-c:a", "libmp3lame", "-b:a", "48k",
                    *(part for name, value in tags.items() for part in ("-metadata", f"{name}={value}")), str(audio)],
                   check=True, capture_output=True, timeout=120)
    files.append(str(audio))
print(json.dumps(files))
`;

// Each file's album and title tags, as the file holds them.
const READ_TAGS = String.raw`
import json, sys
from mutagen.id3 import ID3

print(json.dumps([{"album": str(tags["TALB"].text[0]), "title": str(tags["TIT2"].text[0])}
                  for tags in map(ID3, json.loads(sys.argv[1]))]))
`;

async function runPython(script, args) {
  const { stdout } = await promisify(execFile)(resolvePlaywrightPython(process.env), ['-c', script, ...args],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  return JSON.parse(stdout.trim().split(/\r?\n/).at(-1));
}

// While the app is stopped, before the scan that indexes it.
export async function createOtherTitleAlbumFixture() {
  const owned = path.join(resolveWritableFixtureMediaRoot(), 'cases', 'album-other-title');
  const folder = path.join(owned, OTHER_TITLE.artist, OTHER_TITLE.album);
  return { owned, files: await runPython(GENERATE, [folder, JSON.stringify(OTHER_TITLE)]) };
}

export const readOtherTitleTags = ({ files }) => runPython(READ_TAGS, [JSON.stringify(files)]);

export async function removeOtherTitleAlbumFixture({ owned }) {
  if (existsSync(owned)) await fs.rm(owned, { recursive: true });
}
