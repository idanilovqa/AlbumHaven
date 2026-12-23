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
const RELATIVE_PATH = `substring(${SLASHED_PATH} from '${ALBUM_CACHE}(.*)$')`;

function lines(output) {
  return output.split(/\r?\n/u).map((line) => line.trim()).filter(Boolean);
}

// Waits until every one of these previews has its inventory row. The app writes a new preview's row after the
// cover answered, from a queue, so a row can still be waiting; one written while the test holds the rows would
// wait on them with the storage row locked, and the move could not stage its list.
export async function waitForRecordedAlbumPreviews(relatives, { timeout = 30_000 } = {}) {
  const expected = [...new Set(relatives)].sort();
  let recorded = [];
  await expect.poll(async () => {
    recorded = lines(await runIsolatedSetupStatement(`
      select distinct ${RELATIVE_PATH}
      from app.generated_preview_inventory inventory
      where ${SLASHED_PATH} like any (${likeAnyAlbumPreview(expected)})
      order by 1;
    `));
    return expected.filter((relative) => !recorded.includes(relative));
  }, { timeout, intervals: [100, 250, 500], message: 'every generated preview should have its inventory row' }).toEqual([]);
  return recorded;
}

// Holds the inventory rows of these previews until release() commits or dispose() rolls back. FOR NO KEY UPDATE, not
// FOR UPDATE: staging inserts the move's items, whose foreign key takes FOR KEY SHARE on these rows and must pass
// (run 51310082298 waited there until the hold ended); the move's own update of a row in complete_item still waits.
export function holdRecordedPreviews(relatives) {
  return holdStructuralSavePersistence({
    lockSql: `SELECT count(*) FROM (SELECT inventory.id FROM app.generated_preview_inventory inventory
      WHERE ${SLASHED_PATH} LIKE ANY (${likeAnyAlbumPreview(relatives)}) FOR NO KEY UPDATE) held;`,
  });
}

// The held preview the move waits on. A session that waits for a row lock holds that row's tuple lock; the move
// is the one whose own transaction has already marked this operation's item for that preview (complete_item
// updates the item before its inventory row), so a recorder waiting on a held row is never taken for the move.
export async function previewTheMoveWaitsOn({ timeout = 60_000 } = {}) {
  let waitingOn = [];
  await expect.poll(async () => {
    waitingOn = lines(await runIsolatedSetupStatement(`
      select ${RELATIVE_PATH}
      from pg_locks waiting
      join app.generated_preview_inventory inventory
        on inventory.ctid = format('(%s,%s)', waiting.page, waiting.tuple)::tid
      join pg_locks own
        on own.pid = waiting.pid and own.locktype = 'transactionid' and own.granted
      join app.generated_preview_storage storage on storage.storage_key = 1
      join app.generated_preview_relocation_items item
        on item.operation_id = storage.operation_id
        and item.inventory_id = inventory.id
        and item.xmax::text = own.transactionid::text
      where waiting.locktype = 'tuple'
        and waiting.granted
        and waiting.database = (select oid from pg_database where datname = current_database())
        and waiting.relation = 'app.generated_preview_inventory'::regclass;
    `));
    return waitingOn.length;
  }, { timeout, intervals: [100, 250, 500], message: 'the preview move should wait on a held preview' }).toBeGreaterThan(0);
  expect(waitingOn, 'the move waits on one held preview').toHaveLength(1);
  return waitingOn[0];
}
