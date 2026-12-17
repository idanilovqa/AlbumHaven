import { execFile } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';
import { FIRST_AUDIBLE_MP3_PY, resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const OWNER_PATTERN = /^E2E Album Details [a-z0-9]+$/u;

export const NAMED_DISC_ALBUM = 'Barndomens Stigar Fixture';
export const NAMED_DISC_SUBTITLE = 'Waiting Paths';
export const LONG_TITLE_ALBUM = `${'An Exceptionally Long Album Title That Keeps Going '.repeat(4)}Until It Ends`;
export const CREDIT_ALBUM = 'Credit Motion Fixture';
export const LONG_GUEST = 'The Extraordinarily Long Named Northern Lights Philharmonic Orchestra And Choir Of The Midnight Sun Summer Festival Of Aurora Borealis And The Royal Ensemble Of Unreasonably Long Names';
export const SHORT_GUEST = 'Kim';

// One owned album artist with three albums, written as tagged copies of one generated MP3 before the app starts:
// - a two-disc album whose second disc has its own name (disc subtitle) and whose folders sort the second disc first;
// - an album with a very long title;
// - an album whose first track credits a very long featured guest and whose second credits a short one.
const GENERATE = `
import json, shutil, sys
from pathlib import Path
${FIRST_AUDIBLE_MP3_PY}
from mutagen.id3 import ID3, TALB, TPE1, TPE2, TIT2, TRCK, TDRC, TPOS, TSST
root = Path(sys.argv[1]).resolve(strict=True)
owner_name = sys.argv[2]
spec = json.loads(sys.argv[3])
owner = root / owner_name
if owner.exists():
    raise RuntimeError("Owned Album Details fixture already exists")
source = first_audible_mp3(root)
if source is None:
    raise RuntimeError("Album Details fixture requires one generated MP3 source")
for track in spec:
    destination = owner / Path(*track["path"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    tags = ID3(destination)
    tags.clear()
    frames = [TALB(encoding=3, text=[track["album"]]), TPE1(encoding=3, text=[track.get("artist") or owner_name]),
              TPE2(encoding=3, text=[owner_name]), TIT2(encoding=3, text=[track["title"]]),
              TRCK(encoding=3, text=[str(track["number"])]), TDRC(encoding=3, text=["2026"])]
    if track.get("disc"):
        frames.append(TPOS(encoding=3, text=[track["disc"]]))
    if track.get("discSubtitle"):
        frames.append(TSST(encoding=3, text=[track["discSubtitle"]]))
    for frame in frames:
        tags.add(frame)
    tags.save(destination)
print(json.dumps({"owner": str(owner)}))
`;

function fixtureTracks(owner) {
  return [
    // The second disc's folder sorts first; the disc tags, not the folder names, set the order.
    { path: [NAMED_DISC_ALBUM, 'B - First Disc', '01.mp3'], album: NAMED_DISC_ALBUM, title: 'Stigar One', number: 1, disc: '1/2' },
    { path: [NAMED_DISC_ALBUM, 'B - First Disc', '02.mp3'], album: NAMED_DISC_ALBUM, title: 'Stigar Two', number: 2, disc: '1/2' },
    { path: [NAMED_DISC_ALBUM, 'A - Second Disc', '01.mp3'], album: NAMED_DISC_ALBUM, title: 'Paths One', number: 1, disc: '2/2', discSubtitle: NAMED_DISC_SUBTITLE },
    { path: [NAMED_DISC_ALBUM, 'A - Second Disc', '02.mp3'], album: NAMED_DISC_ALBUM, title: 'Paths Two', number: 2, disc: '2/2', discSubtitle: NAMED_DISC_SUBTITLE },
    { path: ['Long Title', '01.mp3'], album: LONG_TITLE_ALBUM, title: 'Long One', number: 1 },
    { path: ['Long Title', '02.mp3'], album: LONG_TITLE_ALBUM, title: 'Long Two', number: 2 },
    { path: [CREDIT_ALBUM, '01.mp3'], album: CREDIT_ALBUM, title: 'Credit One', number: 1, artist: `${owner} feat. ${LONG_GUEST}` },
    { path: [CREDIT_ALBUM, '02.mp3'], album: CREDIT_ALBUM, title: 'Credit Two', number: 2, artist: `${owner} feat. ${SHORT_GUEST}` },
  ];
}

export async function createAlbumDetailsOwnerFixture(artist) {
  if (!OWNER_PATTERN.test(artist)) throw new Error('Invalid fixture ownership name');
  const mediaRoot = resolveWritableFixtureMediaRoot();
  const { stdout } = await execFileAsync(
    resolvePlaywrightPython(process.env),
    ['-c', GENERATE, mediaRoot, artist, JSON.stringify(fixtureTracks(artist))],
    { encoding: 'utf8', windowsHide: true },
  );
  return { ...JSON.parse(stdout), artist, mediaRoot };
}

export async function removeAlbumDetailsOwnerFixture(fixture) {
  const resolved = path.resolve(fixture.owner);
  if (path.dirname(resolved) !== path.resolve(fixture.mediaRoot) || !OWNER_PATTERN.test(path.basename(resolved))) {
    throw new Error('Unsafe fixture removal');
  }
  await fs.rm(resolved, { recursive: true });
}
