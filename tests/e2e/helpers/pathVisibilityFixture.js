import { execFile } from 'node:child_process';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';
import { createAlbumSourceOwnershipFixture } from './albumSourceOwnershipFixture.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);

export const LOOSE_INTERVIEW_TITLE = 'Path Visibility Interview';
export const LOOSE_INTERVIEW_SECTION = 'Interviews';

// One loose track, marked the way Edit Tags marks it (the Album Haven exception tag in the file).
const ADD_LOOSE_INTERVIEW = `
import sys
import shutil
from pathlib import Path
from mutagen.id3 import ID3, TALB, TPE1, TPE2, TIT2, TRCK, TDRC, TXXX
owner = Path(sys.argv[1]).resolve(strict=True)
destination = owner / "Interviews" / "01.mp3"
destination.parent.mkdir()
shutil.copyfile(owner / "Real Album" / "CD1" / "1.mp3", destination)
tags = ID3(destination)
tags.clear()
for frame in [TALB(encoding=3, text=["Path Visibility Interviews"]), TPE1(encoding=3, text=[owner.name]),
              TPE2(encoding=3, text=[owner.name]), TIT2(encoding=3, text=[sys.argv[2]]),
              TRCK(encoding=3, text=["1"]), TDRC(encoding=3, text=["2026"]),
              TXXX(encoding=3, desc="AlbumHavenException", text=["Interview"])]:
    tags.add(frame)
tags.save(destination)
`;

/**
 * The album-source ownership media (a duplicated album and a soundtrack with a guest copy, which Problematic
 * Files lists with two folders) plus one loose Interview track, all under one uniquely owned folder.
 */
export async function createPathVisibilityFixture(artist) {
  const fixture = await createAlbumSourceOwnershipFixture(artist);
  await execFileAsync(resolvePlaywrightPython(process.env), ['-c', ADD_LOOSE_INTERVIEW, fixture.owner, LOOSE_INTERVIEW_TITLE], {
    encoding: 'utf8', windowsHide: true,
  });
  const folder = (name) => path.join(fixture.owner, name);
  return {
    ...fixture,
    duplicateFolders: [folder('Real Album'), folder('Complete copy')],
    soundtrackFolders: [folder('Soundtrack'), folder('Soundtrack stray')],
    looseTitle: LOOSE_INTERVIEW_TITLE,
    // The library-relative path Loose Tracks shows in its File path column.
    looseDisplayPath: path.join(path.relative(fixture.mediaRoot, fixture.owner), 'Interviews', '01.mp3'),
  };
}
