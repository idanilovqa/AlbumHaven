import { expect, test } from '../support/performanceFixtures.js';

import { expectLongTaskBudget, expectTimingBudget, longTaskKey, performanceTimingBudget } from '../helpers/index.js';
import {
  requirePostgresRuntimeEnv,
  waitForPostgresBrowseWarmRoot,
  waitForStartupWarmupComplete,
} from '../helpers/realAppBenchmarkHelpers.js';
import { QUERY, searchDuringScanSteps } from './searchDuringScanSteps.js';

const BUDGETS = Object.freeze(Object.fromEntries(['idleSearchMs', 'scanSearchMs', 'scanArtistSearchMs'].map(
  (key) => [key, performanceTimingBudget(`search-during-scan.${key}`)],
)));
// A trivial read during the scan: the scan shares the server's process here, and has to let requests go first.
const PRESS_BUDGETS = Object.freeze(Object.fromEntries(['pressP50Ms', 'pressP95Ms', 'pressMaxMs'].map(
  (key) => [key, performanceTimingBudget(`search-during-scan.${key}`)],
)));
// The main-thread freeze guard of each search: its longest browser task, by its own budget.
const LONG_TASK_BUDGETS = Object.freeze(Object.fromEntries(Object.keys(BUDGETS).map(
  (key) => [key, performanceTimingBudget(`search-during-scan.${longTaskKey(key)}`)],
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
    test.setTimeout(600000);
    requirePostgresRuntimeEnv('the search during scan benchmark');
    const steps = searchDuringScanSteps({ appBarActions, galleryActions, page, searchToolbarActions, stepLogger });
    const { measurements, timedSearch } = steps;

    await stepLogger.step('Warm the real app root', async () => {
      await galleryActions.goto('/');
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
      // The idle baseline is a search with nothing else running: on a slower runner it otherwise lands inside
      // the server's startup warmup (relations, gallery projection, cover cache import) and competes with it.
      await waitForStartupWarmupComplete(galleryActions.galleryPage);
    });

    await stepLogger.step('Search with no scan running to the first expected result', async () => {
      expect(await appBarActions.isScanIndicatorBusy()).toBe(false);
      await timedSearch('idleSearchMs');
      await searchToolbarActions.clearSearch({ submitWithEnter: true });
      await searchToolbarActions.waitForQuery('', { timeout: 120000 });
      await navigationPanelActions.clickAllArtists();
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
    });

    await steps.searchDuringFullRescan();
    const presses = await steps.samplePressesDuringScan();

    await steps.recordMeasurements(searchDuringScanLocalReport, presses);
    searchDuringScanLocalReport.setMetricsPayload({
      query: QUERY,
      idleSearchMs: measurements.idleSearchMs.submittedMs,
      scanSearchMs: measurements.scanSearchMs.submittedMs,
      scanArtistSearchMs: measurements.scanArtistSearchMs.submittedMs,
      idleSearchMaxLongTaskMs: measurements.idleSearchMs.maxLongTaskMs,
      scanSearchMaxLongTaskMs: measurements.scanSearchMs.maxLongTaskMs,
      pressP50Ms: presses.p50Ms,
      pressP95Ms: presses.p95Ms,
      pressMaxMs: presses.maxMs,
      pressTimeline: presses.timeline,
      laterPresses: presses.later,
    });
    const pressTimings = { pressP50Ms: presses.p50Ms, pressP95Ms: presses.p95Ms, pressMaxMs: presses.maxMs };
    for (const [key, timingMs] of Object.entries(pressTimings)) {
      searchDuringScanLocalReport.recordTerminalTimingOutcome(
        PRESS_BUDGETS[key].metricId,
        key,
        expectTimingBudget(expect.soft, timingMs, PRESS_BUDGETS[key], key),
      );
    }
    for (const [key, measurement] of Object.entries(measurements)) {
      searchDuringScanLocalReport.recordTerminalTimingOutcome(
        LONG_TASK_BUDGETS[key].metricId,
        longTaskKey(key),
        expectLongTaskBudget(expect.soft, measurement, LONG_TASK_BUDGETS[key], key),
      );
      searchDuringScanLocalReport.recordTerminalTimingOutcome(
        BUDGETS[key].metricId,
        key,
        expectTimingBudget(expect.soft, measurement.submittedMs, BUDGETS[key], key),
      );
    }
    searchDuringScanLocalReport.recordContractCompletion();
  });
});
