import { execFile } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';
import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const OWNER_PATTERN = /^E2E Format Copies [a-z0-9]+$/u;
export const SAME_FOLDER_COPIES_ALBUM = 'Format Copies Release';
export const SAME_FOLDER_COPIES_TITLES = ['First Copy Song', 'Second Copy Song', 'Third Copy Song'];

// One album folder holding the same three 30-second tracks twice, as MP3 (silent 128 kbps frames) and as FLAC
// (STREAMINFO only), all tagged with one album identity.
const GENERATE = `
import json, struct, sys
from pathlib import Path
from mutagen.flac import FLAC
from mutagen.id3 import ID3, TALB, TPE1, TPE2, TIT2, TRCK, TDRC
root = Path(sys.argv[1]).resolve(strict=True)
owner = root / sys.argv[2]
album, titles = sys.argv[3], json.loads(sys.argv[4])
if owner.exists():
    raise RuntimeError("Owned same-folder copies fixture already exists")
seconds = 30
mp3_frame = bytes.fromhex("fffb9064") + bytes(413)  # MPEG-1 Layer III, 128 kbps, 44.1 kHz: 1152 samples
folder = owner / album
folder.mkdir(parents=True)
mp3_paths, flac_paths = [], []
for number, title in enumerate(titles, start=1):
    mp3 = folder / f"{number:02d} {title}.mp3"
    mp3.write_bytes(mp3_frame * round(seconds * 44100 / 1152))
    tags = ID3()
    for frame in [TALB(encoding=3, text=[album]), TPE1(encoding=3, text=[sys.argv[2]]),
                  TPE2(encoding=3, text=[sys.argv[2]]), TIT2(encoding=3, text=[title]),
                  TRCK(encoding=3, text=[str(number)]), TDRC(encoding=3, text=["2026"])]:
        tags.add(frame)
    tags.save(mp3)
    flac = folder / f"{number:02d} {title}.flac"
    streaminfo = struct.pack(">HH", 4096, 4096) + bytes(6)
    packed = (44100 << 44) | (1 << 41) | (15 << 36) | (seconds * 44100)
    streaminfo += packed.to_bytes(8, "big") + bytes(16)
    flac.write_bytes(b"fLaC" + bytes((0x80,)) + len(streaminfo).to_bytes(3, "big") + streaminfo + bytes(4096))
    audio = FLAC(flac)
    audio.update({"title": [title], "album": [album], "artist": [sys.argv[2]], "albumartist": [sys.argv[2]],
                  "tracknumber": [str(number)], "date": ["2026"]})
    audio.save()
    mp3_paths.append(str(mp3))
    flac_paths.append(str(flac))
print(json.dumps({"owner": str(owner), "seconds": seconds, "mp3Paths": mp3_paths, "flacPaths": flac_paths}))
`;

export async function createSameFolderCopiesFixture(artist) {
  if (!OWNER_PATTERN.test(artist)) throw new Error('Invalid fixture ownership name');
  const mediaRoot = resolveWritableFixtureMediaRoot();
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), [
    '-c', GENERATE, mediaRoot, artist, SAME_FOLDER_COPIES_ALBUM, JSON.stringify(SAME_FOLDER_COPIES_TITLES),
  ], { encoding: 'utf8', windowsHide: true });
  return { ...JSON.parse(stdout), artist, mediaRoot };
}

export async function removeSameFolderCopiesFixture(fixture) {
  const resolved = path.resolve(fixture.owner);
  if (path.dirname(resolved) !== path.resolve(fixture.mediaRoot) || !OWNER_PATTERN.test(path.basename(resolved))) {
    throw new Error('Unsafe fixture removal');
  }
  await fs.rm(resolved, { recursive: true });
}
