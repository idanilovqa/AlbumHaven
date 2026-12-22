import { expect, test } from '../support/baseFixtures.js';
import { expectTimingBudget } from '../helpers/timingBudget.js';
import {
  removeGalleryHeaderOfAnOlderBuilder,
  seedGalleryHeaderOfAnOlderBuilder,
} from '../helpers/postgresProjectionFixture.js';

// Owner (2026-12-08, Sandbox1): "Problematic Files ... reload details page all the time. I opened Прекрасная
// Любовь there, and it constantly reloads" and "every item in the navigation panels of every setting tab is also
// slow ... You should have caught this by E2E". The library carried a gallery header an older gallery builder had
// left behind; the status poll's coverage check restarted a whole-library gallery catch-up for it every 10 s, and
// each catch-up batch moved the inventory revision, so every open page refetched its lists and the open detail.
// With that header in place, an idle open detail sends nothing over a fixed window, the inventory revision stays
// put, the status poll keeps its idle cadence, and each list item opens within the focused Problematic Files
// budget (1000 ms target + 200 ms grace).
const IDLE_WINDOW_MS = 25_000;
// The idle status cadence is 3 s: a 25 s window holds at most nine polls, plus one in flight at each edge.
const IDLE_STATUS_POLLS_MAX = Math.ceil(IDLE_WINDOW_MS / 3000) + 2;
const ITEM_READY_BUDGET = Object.freeze({ targetMaximum: 1000, graceMs: 200 });
const ITEMS_MEASURED = 3;

test('FTC-UTIL-PROBLEMS-024 an open Problematic Files detail stays put and list items open within budget while a stale gallery header is present', { tag: ['@area:problematic-files', '@runner-exclusive'] }, async ({
  galleryActions,
  page,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
}) => {
  test.setTimeout(240_000);
  const requests = [];
  const revisions = [];
  page.on('request', (request) => {
    if (request.resourceType() !== 'fetch') return;
    const url = new URL(request.url());
    requests.push({ at: Date.now(), path: url.pathname, search: url.search });
  });
  page.on('response', (response) => {
    if (new URL(response.url()).pathname !== '/status') return;
    response.json().then((status) => revisions.push({
      at: Date.now(), revision: Number(status.inventory_mutation_revision || 0),
      gallery: status.relations_source === 'gallery' && status.relations_in_progress === true,
    }), () => {});
  });

  try {
    await stepLogger.step('A gallery header of an older builder is in the library, as on a long-lived deployment', async () => {
      await seedGalleryHeaderOfAnOlderBuilder();
    });

    await stepLogger.step('Open Problematic Files and one album detail', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true, timeout: 60_000 });
      await utilityProblematicFilesActions.selectListItemByIndex(0);
    });

    await stepLogger.step('Over an idle window the open detail and its list are not read again', async () => {
      // Let at least one coverage check (every 10 s) run before and during the window.
      await page.waitForTimeout(12_000);
      const windowStart = Date.now();
      await page.waitForTimeout(IDLE_WINDOW_MS);
      const inWindow = requests.filter((request) => request.at >= windowStart);
      const detailReads = inWindow.filter((request) => request.path.startsWith('/utilities/problematic-files/detail'));
      const listReads = inWindow.filter((request) => request.path === '/utilities/problematic-files');
      const statusReads = inWindow.filter((request) => request.path === '/status');
      const windowRevisions = revisions.filter((entry) => entry.at >= windowStart);
      const described = `requests: ${inWindow.map((request) => request.path + request.search).join(', ')}`;
      expect(detailReads, `the open detail was read again while idle; ${described}`).toEqual([]);
      expect(listReads, `the Problematic Files list was read again while idle; ${described}`).toEqual([]);
      expect(new Set(windowRevisions.map((entry) => entry.revision)).size,
        `the inventory revision moved while nothing changed: ${JSON.stringify(windowRevisions)}`).toBeLessThanOrEqual(1);
      expect(windowRevisions.some((entry) => entry.gallery),
        'a whole-library gallery catch-up ran for a header it cannot patch').toBe(false);
      expect(statusReads.length, `the status poll left its idle cadence; ${described}`)
        .toBeLessThanOrEqual(IDLE_STATUS_POLLS_MAX);
    });

    await stepLogger.step('Each list item opens its populated detail within the focused budget', async () => {
      const timings = [];
      for (let index = 1; index <= ITEMS_MEASURED; index += 1) {
        const startedAt = performance.now();
        await utilityProblematicFilesActions.selectListItemByIndex(index);
        timings.push(Math.round(performance.now() - startedAt));
      }
      console.log(`PROBLEMATIC_ITEM_READY_MS ${JSON.stringify(timings)}`);
      for (const [index, readyMs] of timings.entries()) {
        expectTimingBudget(expect, readyMs, ITEM_READY_BUDGET, `Problematic Files item ${index + 1}`);
      }
    });
  } finally {
    await removeGalleryHeaderOfAnOlderBuilder();
  }
});
