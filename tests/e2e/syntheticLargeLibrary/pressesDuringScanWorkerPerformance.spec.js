import { expect, test } from '../support/performanceFixtures.js';

import { expectTimingBudget, performanceTimingBudget, readLiveBackgroundWork } from '../helpers/index.js';
import {
  requirePostgresRuntimeEnv,
  waitForPostgresBrowseWarmRoot,
  waitForStartupWarmupComplete,
} from '../helpers/realAppBenchmarkHelpers.js';
import { QUERY, searchDuringScanSteps } from './searchDuringScanSteps.js';

// With background work out of the server process: while a full scan
// runs, trivial reads take at most 50 ms at the 95th percentile and at most 250 ms (the event-loop watchdog's
// limit); search keeps its existing budgets during a scan. The two read limits are the hard ceilings of their
// hosted ("ci") contract rows, which the recorded history is taken from. The local contract must add 200 ms of
// grace to every target, so the limits are also asserted as they stand.
const PRESS_P95_LIMIT_MS = 50;
const PRESS_MAX_LIMIT_MS = 250;
const SCAN_JOB_KIND = 'library.scan';
// The searches carry the during-scan budgets of the in-process target (search-during-scan).
const BUDGETS = Object.freeze(Object.fromEntries(
  ['scanSearchMs', 'scanArtistSearchMs', 'pressP50Ms', 'pressP95Ms', 'pressMaxMs'].map(
    (key) => [key, performanceTimingBudget(`presses-during-scan-worker.${key}`)],
  ),
));

test.describe('FTC-SCAN-PRESSES-001P synthetic-large presses during a full rescan in the worker process', () => {
  test('a trivial read and a search stay fast while the worker process runs a full rescan', async ({
    appBarActions,
    galleryActions,
    navigationPanelActions,
    page,
    pressesDuringScanWorkerLocalReport,
    searchToolbarActions,
    stepLogger,
  }) => {
    requirePostgresRuntimeEnv('the presses during a worker scan benchmark');
    const steps = searchDuringScanSteps({ appBarActions, galleryActions, page, searchToolbarActions, stepLogger });
    const { measurements } = steps;

    await stepLogger.step('Warm the real app root', async () => {
      await galleryActions.goto('/');
      await galleryActions.switchToAllArtistsFromHome();
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
      // The searches are compared with the in-process target's, which start after the startup warmup.
      await waitForStartupWarmupComplete(galleryActions.galleryPage);
    });

    await stepLogger.step('The server runs in worker mode with its worker process ready', async () => {
      await expect.poll(() => readLiveBackgroundWork(page), {
        message: 'one ready worker process beside the server',
        timeout: 120000,
      }).toMatchObject({ mode: 'worker', readyWorkers: 1 });
      expect(await appBarActions.isScanIndicatorBusy()).toBe(false);
    });

    await steps.searchDuringFullRescan();

    await stepLogger.step('The full rescan runs as a job of the worker process', async () => {
      const background = await readLiveBackgroundWork(page);
      expect(background.runningJobKinds, 'the scan is a running job of the worker').toContain(SCAN_JOB_KIND);
      expect(background.readyWorkers, 'the worker process is still up').toBe(1);
    });

    const sampled = await steps.samplePressesDuringScan();
    const presses = sampled.press;

    await steps.recordMeasurements(pressesDuringScanWorkerLocalReport, sampled);
    pressesDuringScanWorkerLocalReport.setMetricsPayload({
      query: QUERY,
      scanSearchMs: measurements.scanSearchMs.submittedMs,
      scanArtistSearchMs: measurements.scanArtistSearchMs.submittedMs,
      scanSearchMaxLongTaskMs: measurements.scanSearchMs.maxLongTaskMs,
      pressP50Ms: presses.p50Ms,
      pressP95Ms: presses.p95Ms,
      pressMaxMs: presses.maxMs,
      pressTimeline: presses.timeline,
      pressP95LimitMs: PRESS_P95_LIMIT_MS,
      pressMaxLimitMs: PRESS_MAX_LIMIT_MS,
    });
    steps.expectNoLongMainThreadTask();
    // Every row is written before the limits below are judged.
    const timings = {
      scanSearchMs: measurements.scanSearchMs.submittedMs,
      scanArtistSearchMs: measurements.scanArtistSearchMs.submittedMs,
      pressP50Ms: presses.p50Ms,
      pressP95Ms: presses.p95Ms,
      pressMaxMs: presses.maxMs,
    };
    for (const [key, timingMs] of Object.entries(timings)) {
      pressesDuringScanWorkerLocalReport.recordTerminalTimingOutcome(
        BUDGETS[key].metricId,
        key,
        expectTimingBudget(expect.soft, timingMs, BUDGETS[key], key),
      );
    }
    // On the local timing contract these two are what holds the limits (see the top of the file).
    expect.soft(presses.p95Ms, `the 95th percentile of ${presses.count} trivial reads during the scan (ms)`)
      .toBeLessThanOrEqual(PRESS_P95_LIMIT_MS);
    expect.soft(presses.maxMs, `the slowest of ${presses.count} trivial reads during the scan (ms)`)
      .toBeLessThanOrEqual(PRESS_MAX_LIMIT_MS);
    pressesDuringScanWorkerLocalReport.recordContractCompletion();
  });
});
