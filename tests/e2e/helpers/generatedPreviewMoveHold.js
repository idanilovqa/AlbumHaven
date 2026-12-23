import { expect } from '@playwright/test';

import { runIsolatedSetupStatement } from './postgresProjectionFixture.js';
import { holdStructuralSavePersistence } from './structuralSavePollWindowHelpers.js';

// A preview move outruns any test that only watches it (run 51282626774: about 172 previews in 1.3 s), so
// FTC-PREVIEW-STORAGE-001 pauses it on rows the test holds. The move records every preview its moves pass in
// app.generated_preview_inventory, so it waits on the first held row it reaches, with its list already staged.

// Paths below an album's .album-haven folder, as hashTree names them: hex names only, so they go into SQL
// literals as they are.
const PREVIEW_RELATIVE = /^cover_variants\/[0-9a-f]{2}\/[0-9a-f]{40}\.(?:jpe?g|png|webp)$/u;
const ALBUM_CACHE = '/.album-haven/';

function likeAnyAlbumPreview(relatives) {
  for (const relative of relatives) {
    if (!PREVIEW_RELATIVE.test(relative)) throw new Error(`Not a preview path: ${relative}`);
  }
  return `array[${relatives.map((relative) => `'%${ALBUM_CACHE}${relative}'`).join(', ')}]`;
}

const SLASHED_PATH = "replace(inventory.current_path, E'\\\\', '/')";

// The previews among these that have an inventory row: only those does the move list.
export async function recordedAlbumPreviews(relatives) {
  const output = await runIsolatedSetupStatement(`
    select distinct substring(${SLASHED_PATH} from '${ALBUM_CACHE}(.*)$')
    from app.generated_preview_inventory inventory
    where ${SLASHED_PATH} like any (${likeAnyAlbumPreview(relatives)})
    order by 1;
  `);
  return output.split(/\r?\n/u).map((line) => line.trim()).filter(Boolean);
}

// Holds the inventory rows of these previews until release() commits or dispose() rolls back.
export function holdRecordedPreviews(relatives) {
  return holdStructuralSavePersistence({
    lockSql: `SELECT count(*) FROM (SELECT inventory.id FROM app.generated_preview_inventory inventory
      WHERE ${SLASHED_PATH} LIKE ANY (${likeAnyAlbumPreview(relatives)}) FOR UPDATE) held;`,
  });
}

// The held preview the move waits on: the session that waits for a row lock holds the row's tuple lock.
export async function previewTheMoveWaitsOn({ timeout = 60_000 } = {}) {
  let waitingOn = [];
  await expect.poll(async () => {
    const output = await runIsolatedSetupStatement(`
      select substring(${SLASHED_PATH} from '${ALBUM_CACHE}(.*)$')
      from pg_locks waiting
      join app.generated_preview_inventory inventory
        on inventory.ctid = format('(%s,%s)', waiting.page, waiting.tuple)::tid
      where waiting.locktype = 'tuple'
        and waiting.granted
        and waiting.database = (select oid from pg_database where datname = current_database())
        and waiting.relation = 'app.generated_preview_inventory'::regclass;
    `);
    waitingOn = output.split(/\r?\n/u).map((line) => line.trim()).filter(Boolean);
    return waitingOn.length;
  }, { timeout, intervals: [100, 250, 500], message: 'the preview move should wait on a held preview' }).toBeGreaterThan(0);
  expect(waitingOn, 'one session waits on the held previews: the move').toHaveLength(1);
  return waitingOn[0];
}
