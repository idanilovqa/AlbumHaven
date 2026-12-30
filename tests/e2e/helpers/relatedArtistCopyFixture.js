import { execFile } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';
import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';
import { executeFixtureSql } from './seriesTreeFixture.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const OWNER_PATTERN = /^E2E Related Artist Copy [a-z0-9]+$/u;
const CYRILLIC_DIGITS = 'абвгдежзиклмнопр';

export const RELATED_COPY_TITLES = ['Первая песня', 'Вторая песня', 'Третья песня'];
// The two copies' album titles differ only in case: one duplicate identity, two Problematic Files entries.
export const BAND_ALBUM = 'Тихий Свет';
export const SOLO_ALBUM = 'Тихий свет';

// Owner, 2026-12-07: one release copied under a band and under a member's solo name. The band's copy names the
// member (his full name) on every track; the solo copy is filed under his short solo name, so only the stored
// Artist Family relates the two album artists: the link made by hand once the scan has found both.
const GENERATE = `
import json, shutil, sys
from pathlib import Path
from mutagen.id3 import ID3, TALB, TPE1, TPE2, TIT2, TRCK, TDRC
root = Path(sys.argv[1]).resolve(strict=True)
owner = root / sys.argv[2]
names = json.loads(sys.argv[3])
if owner.exists():
    raise RuntimeError("Owned related-artist copy fixture already exists")
source = next(root.rglob("*.mp3"), None)
if source is None:
    raise RuntimeError("Related-artist copy fixture requires one generated MP3 source")
copies = {
    "band": (owner / names["band"] / names["band_album"], names["band_album"], names["band"], names["member"]),
    "solo": (owner / names["solo"] / names["solo_folder"], names["solo_album"], names["solo"], names["solo"]),
}
for folder, album, album_artist, track_artist in copies.values():
    for number, title in enumerate(names["titles"], start=1):
        destination = folder / f"{number:02d}.mp3"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        tags = ID3(destination)
        tags.clear()
        for frame in [TALB(encoding=3, text=[album]), TPE1(encoding=3, text=[track_artist]),
                      TPE2(encoding=3, text=[album_artist]), TIT2(encoding=3, text=[title]),
                      TRCK(encoding=3, text=[str(number)]), TDRC(encoding=3, text=["2019"])]:
            tags.add(frame)
        tags.save(destination)
print(json.dumps({"owner": str(owner), "band_folder": str(copies["band"][0]), "solo_folder": str(copies["solo"][0])}))
`;

export async function createRelatedArtistCopyFixture(owner) {
  if (!OWNER_PATTERN.test(owner)) throw new Error('Invalid fixture ownership name');
  // Synthetic Cyrillic names, unique to this run: the hex of the owner's id spelled in Cyrillic letters.
  const suffix = [...owner.split(' ').pop().slice(0, 8)].map(digit => CYRILLIC_DIGITS[parseInt(digit, 16)]).join('');
  const names = {
    band: `Тихий Сад ${suffix}`,
    member: `Иван Ветров ${suffix}`,
    solo: `Ветров ${suffix}`,
    band_album: BAND_ALBUM,
    solo_album: SOLO_ALBUM,
    solo_folder: `${SOLO_ALBUM} — сольно`,
    titles: RELATED_COPY_TITLES,
  };
  const mediaRoot = resolveWritableFixtureMediaRoot();
  const { stdout } = await execFileAsync(
    resolvePlaywrightPython(process.env),
    ['-c', GENERATE, mediaRoot, owner, JSON.stringify(names)],
    { encoding: 'utf8', windowsHide: true, env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' } },
  );
  // The generator's absolute folder paths win over the bare folder names they were built from.
  return { ...names, ...JSON.parse(stdout), suffix, mediaRoot };
}

// Links the band and the member's solo name both ways, as the library's owner does.
export async function linkRelatedArtistCopyArtists({ band, solo }) {
  const name = (value) => `'${value.replaceAll("'", "''")}'`;
  const linked = Number(await executeFixtureSql(`with linked as (
    insert into library.local_artist_family_links (library_id, artist_id, related_artist_id, source_family)
    select artist.library_id, artist.id, related.id, 'manual' from library.local_artists artist
    join library.local_artists related on related.library_id = artist.library_id and related.id <> artist.id
    where artist.name in (${name(band)}, ${name(solo)}) and related.name in (${name(band)}, ${name(solo)})
    returning 1) select count(*) from linked`));
  if (linked !== 2) throw new Error(`Expected both ways of one family link, made ${linked}.`);
}

export async function removeRelatedArtistCopyFixture(fixture) {
  const resolved = path.resolve(fixture.owner);
  if (path.dirname(resolved) !== path.resolve(fixture.mediaRoot) || !OWNER_PATTERN.test(path.basename(resolved))) {
    throw new Error('Unsafe fixture removal');
  }
  await fs.rm(resolved, { recursive: true });
}
