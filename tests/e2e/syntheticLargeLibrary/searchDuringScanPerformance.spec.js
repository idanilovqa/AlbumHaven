import { expect, test } from '../support/performanceFixtures.js';

import { expectLongTaskBudget, expectTimingBudget, longTaskKey, performanceTimingBudget } from '../helpers/index.js';
import {
  requirePostgresRuntimeEnv,
  waitForPostgresBrowseWarmRoot,
  waitForStartupWarmupComplete,
} from '../helpers/realAppBenchmarkHelpers.js';
import { QUERY, SCAN_STEPS, searchDuringScanSteps, watchScanSteps } from './searchDuringScanSteps.js';

const BUDGETS = Object.freeze(Object.fromEntries(['idleSearchMs', 'scanSearchMs', 'scanArtistSearchMs'].map(
  (key) => [key, performanceTimingBudget(`search-during-scan.${key}`)],
)));
// A trivial read during the scan: the scan shares the server's process here, and has to let requests go first.
const PRESS_KEYS = SCAN_STEPS.flatMap((step) => ['P50Ms', 'P95Ms', 'MaxMs'].map((statistic) => `${step}Press${statistic}`));
const PRESS_BUDGETS = Object.freeze(Object.fromEntries(PRESS_KEYS.map(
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
    requirePostgresRuntimeEnv('the search during scan benchmark');
    const steps = searchDuringScanSteps({ appBarActions, galleryActions, page, searchToolbarActions, stepLogger });
    const { measurements, timedSearch } = steps;

    await stepLogger.step('Warm the real app root', async () => {
      await galleryActions.goto('/');
      await galleryActions.switchToAllArtistsFromHome();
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

    const marks = watchScanSteps();
    await steps.searchDuringFullRescan();
    const presses = await steps.samplePressesByScanStep(marks);
    const pressTimings = Object.fromEntries(SCAN_STEPS.flatMap((step) => [
      [`${step}PressP50Ms`, presses[step].p50Ms],
      [`${step}PressP95Ms`, presses[step].p95Ms],
      [`${step}PressMaxMs`, presses[step].maxMs],
    ]));

    await steps.recordMeasurements(searchDuringScanLocalReport, presses);
    searchDuringScanLocalReport.setMetricsPayload({
      query: QUERY,
      idleSearchMs: measurements.idleSearchMs.submittedMs,
      scanSearchMs: measurements.scanSearchMs.submittedMs,
      scanArtistSearchMs: measurements.scanArtistSearchMs.submittedMs,
      idleSearchMaxLongTaskMs: measurements.idleSearchMs.maxLongTaskMs,
      scanSearchMaxLongTaskMs: measurements.scanSearchMs.maxLongTaskMs,
      ...pressTimings,
      presses,
    });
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
