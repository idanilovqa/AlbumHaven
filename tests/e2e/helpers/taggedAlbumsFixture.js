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

// Whole albums of a case, for the app's own matcher: each song a tagged file as long as the case says.
const GENERATE = String.raw`
import json, subprocess, sys
from pathlib import Path
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

files = []
for album in json.loads(sys.argv[2]):
    folder = Path(sys.argv[1]) / album["artist"] / album.get("folder", album["album"])
    folder.mkdir(parents=True)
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

// Each file's tags, as the file holds them.
const READ_TAGS = String.raw`
import json, sys
from mutagen.id3 import ID3

frames = {"artist": "TPE1", "albumArtist": "TPE2", "album": "TALB", "title": "TIT2", "year": "TDRC"}
print(json.dumps([{name: str(tags[frame].text[0]) for name, frame in frames.items()}
                  for tags in map(ID3, json.loads(sys.argv[1]))]))
`;

async function runPython(script, args) {
  const { stdout } = await promisify(execFile)(resolvePlaywrightPython(process.env), ['-c', script, ...args],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true });
  return JSON.parse(stdout.trim().split(/\r?\n/).at(-1));
}

// While the app is stopped, before the scan that indexes them. An album is { artist, album, year, songs: [title, seconds] },
// with its folder's name where that is not the album's.
export async function createTaggedAlbums(caseFolder, albums) {
  const owned = path.join(resolveWritableFixtureMediaRoot(), 'cases', caseFolder);
  return { owned, files: await runPython(GENERATE, [owned, JSON.stringify(albums)]) };
}

export const readAlbumFileTags = ({ files }) => runPython(READ_TAGS, [JSON.stringify(files)]);

export async function removeTaggedAlbums({ owned }) {
  if (existsSync(owned)) await fs.rm(owned, { recursive: true });
}
