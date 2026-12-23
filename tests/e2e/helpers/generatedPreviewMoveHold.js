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
  }, { timeout, intervals: [100, 250, 500], message: 'the preview move should wait on a held preview' }).toBeGreaterThan(0)
    .catch(async (error) => {
      // What the app's sessions wait on instead: which lock, held by whom, and the start of their statement.
      const waits = lines(await runIsolatedSetupStatement(`
        select concat_ws(' | ', activity.pid, activity.wait_event_type || ':' || activity.wait_event,
          coalesce(row_lock.relation, lock.relation)::regclass::text || ' (' || lock.locktype || ')',
          'blocked by ' || pg_blocking_pids(activity.pid)::text,
          left(regexp_replace(activity.query, '\\s+', ' ', 'g'), 80))
        from pg_stat_activity activity
        left join pg_locks lock on lock.pid = activity.pid and not lock.granted
        -- A first waiter on a row holds its tuple lock and waits on the holder's transaction.
        left join pg_locks row_lock on row_lock.pid = activity.pid and row_lock.locktype = 'tuple' and row_lock.granted
        where activity.datname = current_database() and activity.wait_event_type = 'Lock'
        order by activity.pid;
      `));
      error.message = `${error.message}\nThe app's lock waits instead: ${waits.length ? `\n  ${waits.join('\n  ')}` : 'none'}`;
      throw error;
    });
  expect(waitingOn, 'the move waits on one held preview').toHaveLength(1);
  return waitingOn[0];
}

const ALBUM_PREVIEW_PATH = "replace(inventory.album_preview_path, E'\\\\', '/')";

// The move's item for this preview as other sessions see it: its committed status, and its finished_at, which
// complete_item sets to its own transaction's start, just before it waits on the held row.
async function heldMoveItem(relative) {
  likeAnyAlbumPreview([relative]);
  const [status = '', finishedAt = '', expectedSha = '', actualSha = ''] = lines(await runIsolatedSetupStatement(`
    select item.status, coalesce(to_char(item.finished_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'), ''),
      item.expected_sha256, coalesce(item.actual_sha256, '')
    from app.generated_preview_relocation_items item
    join app.generated_preview_storage storage on storage.storage_key = 1 and item.operation_id = storage.operation_id
    join app.generated_preview_inventory inventory on inventory.id = item.inventory_id
    where ${ALBUM_PREVIEW_PATH} like '%${ALBUM_CACHE}${relative}';
  `)).join('|').split('|');
  return { status, finishedAt, expectedSha, actualSha };
}

// The move's item for this preview, for a log line: its status and checksums (short).
export async function describeHeldPreview(relative) {
  const { status, expectedSha, actualSha } = await heldMoveItem(relative);
  return { item: { status, expectedSha: expectedSha.slice(0, 12), actualSha: actualSha.slice(0, 12) || null } };
}

// Releases the hold on the preview the move waits on and records how long the move waited and that it finished
// only after the release: while held, its item still reads 'running' to everyone else.
export async function releaseTheMove(hold, relative) {
  const beforeRelease = await heldMoveItem(relative);
  expect(beforeRelease.status, 'the move has not finished the held preview before the release').toBe('running');
  await hold.release();
  const releasedAt = Date.now();
  let after = beforeRelease;
  await expect.poll(async () => (after = await heldMoveItem(relative)).status, {
    timeout: 30_000, message: 'the move should finish the held preview after the release',
  }).not.toBe('running');
  const record = {
    relative, statusBeforeRelease: beforeRelease.status, statusAfterRelease: after.status,
    waitedMs: releasedAt - Date.parse(after.finishedAt), releasedAt: new Date(releasedAt).toISOString(),
    moveWaitStartedAt: after.finishedAt,
  };
  console.log(`[preview-hold] ${JSON.stringify(record)}`);
  return record;
}
