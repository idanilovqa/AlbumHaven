import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { after, test } from 'node:test';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';

import { FIRST_AUDIBLE_MP3_PY } from '../e2e/helpers/fixtureMediaRoot.js';

const { resolvePlaywrightPython } = createRequire(import.meta.url)('../../scripts/playwright-python.cjs');
const FIXTURE_ROOT = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-audible-source-'));

after(() => fs.rmSync(FIXTURE_ROOT, { recursive: true, force: true }));

function writeFile(relativePath, content = 'mp3') {
  const filePath = path.join(FIXTURE_ROOT, relativePath);
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, content);
}

function firstAudible(exclude, environment = { ALBUM_HAVEN_FIXTURE_ROOT: FIXTURE_ROOT }) {
  const script = `import sys\nfrom pathlib import Path\n${FIRST_AUDIBLE_MP3_PY}
media = Path(sys.argv[1])
found = first_audible_mp3(media, exclude=sys.argv[2] or None)
print("" if found is None else found.relative_to(media).as_posix())
`;
  const env = { ...process.env, ALBUM_HAVEN_FIXTURE_ROOT: '', ...environment, PYTHONIOENCODING: 'utf-8' };
  return execFileSync(resolvePlaywrightPython(process.env), ['-c', script, path.join(FIXTURE_ROOT, 'media'), exclude || ''], {
    encoding: 'utf8', env, windowsHide: true,
  }).trim();
}

test('helpers copy the first audible MP3, skipping the released silent stand-ins', () => {
  // A released silent file, a released audible one, and a file the listing does not know (a case's own).
  writeFile('media/!!!/Three Bangs/01 - Track 1.mp3');
  writeFile('media/Audible Artist/Album/01 - Tone.mp3');
  writeFile('media/Owned Case/01.mp3');
  const row = (privatePath, materialization) => JSON.stringify({ privatePath, metadata: { materialization } });
  writeFile('database/local_track_files.jsonl', [
    row('media/!!!/Three Bangs/01 - Track 1.mp3', 'silent-generated-media'),
    row('media/Audible Artist/Album/01 - Tone.mp3', 'audible-generated-media'),
  ].join('\n') + '\n');

  // Each call leaves one eligible file, so the result does not depend on the directory order.
  assert.equal(firstAudible('Owned Case'), 'Audible Artist/Album/01 - Tone.mp3', 'the silent file is skipped');
  assert.equal(firstAudible('Audible Artist'), 'Owned Case/01.mp3', 'an unlisted file counts; an excluded folder does not');
  fs.rmSync(path.join(FIXTURE_ROOT, 'media', 'Audible Artist'), { recursive: true });
  fs.rmSync(path.join(FIXTURE_ROOT, 'media', 'Owned Case'), { recursive: true });
  assert.equal(firstAudible(), '', 'only silent files leave no source');
  // Without a released listing (a locally generated fixture) every MP3 counts.
  assert.equal(firstAudible(undefined, {}), '!!!/Three Bangs/01 - Track 1.mp3');
});
