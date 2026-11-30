import { expect, test } from '../support/performanceFixtures.js';

import {
  expectTimingBudget,
  measureInteractionToPaint,
  performanceTimingBudget,
} from '../helpers/index.js';
import { requirePostgresRuntimeEnv, waitForPostgresBrowseWarmRoot } from '../helpers/realAppBenchmarkHelpers.js';

// The released «Ремиксы» MP3s are real files, so the album stays in the library through a full rescan. That
// rescan marks the fixture's logical-only files missing for several minutes; the shard restores the database
// after this target, so the case ends with the scan still running.
const QUERY = 'Ремиксы';
const ARTIST = 'ДДТ';
const ALBUM = 'Ремиксы';
// The main-thread freeze guard the synthetic-large interaction targets share.
const MAX_INTERACTION_LONG_TASK_MS = 200;
const BUDGETS = Object.freeze(Object.fromEntries(['idleSearchMs', 'scanSearchMs'].map(
  (key) => [key, performanceTimingBudget(`search-during-scan.${key}`)],
)));

test.describe('FTC-SEARCH-SCAN-001P synthetic-large search during a full rescan', () => {
  test('a search during a full rescan shows its first result as fast as without the scan', async ({
    appBarActions,
    galleryActions,
    navigationPanelActions,
    page,
    searchDuringScanLocalReport,
    searchToolbarActions,
    stepLogger,
  }) => {
    requirePostgresRuntimeEnv('the search during scan benchmark');
    const measurements = {};
    const timedSearch = async (key) => {
      let submittedAt = 0;
      const measurement = await measureInteractionToPaint(
        page,
        () => searchToolbarActions.search(QUERY, { recordSubmissionBoundary() { submittedAt = Date.now(); } }),
        // What the user sees: the album card shows under its artist. A request-quiet wait would also count the
        // scan's own gallery refreshes, which do not hide the result.
        () => galleryActions.waitForFirstAlbumVisibleUnderHeading(ARTIST, { album: ALBUM, timeout: 120000 }),
      );
      measurements[key] = { ...measurement, submittedMs: Date.now() - submittedAt };
    };

    await stepLogger.step('Warm the real app root', async () => {
      await galleryActions.goto('/');
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
    });

    await stepLogger.step('Search with no scan running to the first expected result', async () => {
      expect(await appBarActions.isScanIndicatorBusy()).toBe(false);
      await timedSearch('idleSearchMs');
      await searchToolbarActions.clearSearch({ submitWithEnter: true });
      await searchToolbarActions.waitForQuery('', { timeout: 120000 });
      await navigationPanelActions.clickAllArtists();
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
    });

    let scanStartedAt = 0;
    let scanStartupMs = 0;
    await stepLogger.step('Start a full rescan and search while it runs', async () => {
      await appBarActions.triggerFullRescanAndWaitForBusy();
      scanStartedAt = Date.now();
      await timedSearch('scanSearchMs');
      // The comparison only means something if the scan was still running when the result showed.
      expect(await appBarActions.isScanIndicatorBusy(), 'the full rescan was still running at the result').toBe(true);
    });

    await stepLogger.step('Record how long the rescan took to load its cache and walk the roots', async () => {
      await appBarActions.waitForScanPastPhase('discovering');
      scanStartupMs = Date.now() - scanStartedAt;
    });

    for (const [key, measurement] of Object.entries(measurements)) {
      await searchDuringScanLocalReport.recordTimingCheckpoint({
        key,
        label: key,
        timingMs: measurement.submittedMs,
        details: {
          query: QUERY, interactionMs: measurement.durationMs,
          maxLongTaskMs: measurement.maxLongTaskMs, longFrames: measurement.longFrames,
        },
      });
    }
    await searchDuringScanLocalReport.recordTimingCheckpoint({
      key: 'scanStartupMs',
      label: 'Full rescan start-up (cache load and root walk), diagnostic',
      timingMs: scanStartupMs,
    });
    searchDuringScanLocalReport.setMetricsPayload({
      scanStartupMs,
      query: QUERY,
      idleSearchMs: measurements.idleSearchMs.submittedMs,
      scanSearchMs: measurements.scanSearchMs.submittedMs,
      idleSearchMaxLongTaskMs: measurements.idleSearchMs.maxLongTaskMs,
      scanSearchMaxLongTaskMs: measurements.scanSearchMs.maxLongTaskMs,
    });
    for (const [key, measurement] of Object.entries(measurements)) {
      expect.soft(
        measurement.maxLongTaskMs,
        `${key} produced a ${measurement.maxLongTaskMs} ms browser main-thread task. `
          + `Longest frames: ${JSON.stringify(measurement.longFrames)}`,
      ).toBeLessThanOrEqual(MAX_INTERACTION_LONG_TASK_MS);
      searchDuringScanLocalReport.recordTerminalTimingOutcome(
        BUDGETS[key].metricId,
        key,
        expectTimingBudget(expect.soft, measurement.submittedMs, BUDGETS[key], key),
      );
    }
    searchDuringScanLocalReport.recordContractCompletion();
  });
});
