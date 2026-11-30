import { performance } from 'node:perf_hooks';

import { expect, test } from '../support/performanceFixtures.js';

import { expectTimingBudget, performanceTimingBudget } from '../helpers/index.js';
import { readStartupDiagnostics } from '../helpers/appOpenAllArtistsHelpers.js';
import { readFirstStartWork, resetLooseTrackStoreToPre0300 } from '../helpers/postgresProjectionFixture.js';
import { requirePostgresRuntimeEnv } from '../helpers/realAppBenchmarkHelpers.js';

const CASE_ID = 'FTC-GALLERY-STARTUP-008P';
const FIRST_PAGE_BUDGET = Object.freeze(performanceTimingBudget('cold-start.firstPageReadyMs'));
const STATUS_SAMPLE_INTERVAL_MS = 500;
const FIRST_START_BUILD_TIMEOUT_MS = 180000;

// Read-only /status samples while the first start builds: whether the one-time work showed its progress.
function sampleStatus(galleryActions, startedAt) {
  const samples = [];
  let stopped = false;
  const done = (async () => {
    while (!stopped) {
      try {
        const status = await galleryActions.readStatusPayload();
        samples.push({
          atMs: Math.round(performance.now() - startedAt),
          relationsReady: Boolean(status?.relation_projection?.ready),
          relationsInProgress: Boolean(status?.relations_in_progress),
          relationsPhase: String(status?.relations_phase || ''),
          relationsProcessed: Number(status?.relations_processed || 0),
          relationsTotal: Number(status?.relations_total || 0),
        });
      } catch (error) {
        samples.push({ atMs: Math.round(performance.now() - startedAt), error: String(error?.message || error) });
      }
      await new Promise((resolve) => setTimeout(resolve, STATUS_SAMPLE_INTERVAL_MS));
    }
  })();
  return { samples, async stop() { stopped = true; await done; } };
}

test.describe(`${CASE_ID} synthetic-large cold first start after a deploy`, () => {
  test('First page, populated gallery and first artist open while the first start builds', async ({
    coldStartLocalReport,
    galleryActions,
    managedAppLifecycle,
    navigationPanelActions,
    page,
    stepLogger,
  }, testInfo) => {
    requirePostgresRuntimeEnv('the cold-start benchmark');

    // The runner restored the deploy state (migrations plus scripts/prepare_duplicate_results.py) and started the
    // app. Restart it so the first page is requested the way a deploy's first start serves it.
    await stepLogger.step('Stop the app on the deploy state and start it again', async () => {
      await managedAppLifecycle.stop();
      try {
        const work = await readFirstStartWork();
        expect(work, 'Only the deploy step ran: relationships and gallery scopes are still for the first start')
          .toEqual({ relationStates: 0, galleryHeaders: 0 });
      } finally {
        await managedAppLifecycle.restart();
      }
    });

    const startedAt = performance.now();
    const status = sampleStatus(galleryActions, startedAt);
    const timings = {};
    let firstArtist = '';
    let startupDiagnostics = null;
    try {
      await stepLogger.step('Open the app and wait for the populated gallery', async () => {
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForInitialAllArtistsSections({
          minimumHeadingCount: 1,
          requireScrollable: false,
          timeout: 120000,
        });
        await galleryActions.waitForVisibleGalleryCoversLoaded({ minimumCount: 1, timeout: 120000 });
        timings.galleryPopulatedMs = performance.now() - startedAt;
      });
      startupDiagnostics = await readStartupDiagnostics(page, {
        coverImageSelector: galleryActions.galleryPage.albumCard.coverImageSelector,
      });
      timings.htmlResponseMs = startupDiagnostics.navigation?.responseEnd ?? null;

      await stepLogger.step('Open the first artist in the tree', async () => {
        const clickedAt = performance.now();
        firstArtist = await navigationPanelActions.selectSidebarArtistAt(0);
        await navigationPanelActions.waitForSidebarSelection(firstArtist, { timeout: 120000 });
        await galleryActions.waitForSelectedArtistGallery(firstArtist, { timeout: 120000 });
        await galleryActions.waitForVisibleGalleryCoversLoaded({ minimumCount: 1, timeout: 120000 });
        timings.firstArtistOpenMs = performance.now() - clickedAt;
        timings.firstPageReadyMs = performance.now() - startedAt;
      });

      await stepLogger.step('Let the first start finish its one-time relationship build', async () => {
        await expect.poll(
          async () => (await galleryActions.readRelationProjectionReadiness()).ready,
          { timeout: FIRST_START_BUILD_TIMEOUT_MS, intervals: [500] },
        ).toBe(true);
        timings.relationsReadyObservedMs = performance.now() - startedAt;
      });
    } finally {
      await status.stop();
      await testInfo.attach('cold-start-status-samples.json', {
        body: Buffer.from(JSON.stringify(status.samples, null, 2)),
        contentType: 'application/json',
      });
    }

    // The earlier of the sampler and the readiness poll: either may see it first.
    const relationsReadyAtMs = Math.min(
      status.samples.find((sample) => sample.relationsReady)?.atMs ?? Infinity,
      timings.relationsReadyObservedMs,
    );
    const progressSamples = status.samples.filter((sample) => sample.relationsInProgress);
    await stepLogger.step('The first page did not wait for the one-time build, which showed its progress', async () => {
      expect(
        timings.firstPageReadyMs,
        `The first artist opened (${Math.round(timings.firstPageReadyMs)} ms) before the relationship build finished`,
      ).toBeLessThan(relationsReadyAtMs);
      expect(progressSamples.length, 'The relationship build reported its progress in /status').toBeGreaterThan(0);
      expect(progressSamples.every((sample) => sample.relationsTotal > 0 && sample.relationsPhase)).toBe(true);
    });

    await coldStartLocalReport.recordTimingCheckpoint({
      key: 'cold-start-first-page-ready',
      label: 'Cold first start: first page, gallery and first artist ready',
      timingMs: timings.firstPageReadyMs,
      details: { firstArtist, ...timings, startupPhases: startupDiagnostics?.phases },
    });
    coldStartLocalReport.setMetricsPayload({
      ...timings,
      firstArtist,
      startupDiagnostics,
      relationsReadyAtMs,
      relationBuildProgressSamples: progressSamples.length,
      relationBuildObservedMs: progressSamples.length
        ? progressSamples.at(-1).atMs - progressSamples[0].atMs
        : 0,
    });
    coldStartLocalReport.recordTerminalTimingOutcome(
      FIRST_PAGE_BUDGET.metricId,
      'firstPageReadyMs',
      expectTimingBudget(expect.soft, timings.firstPageReadyMs, FIRST_PAGE_BUDGET, 'Cold first page ready'),
    );
    coldStartLocalReport.recordContractCompletion();
  });
  // Owner (2026-11-29): a start whose Loose Tracks store is outdated (an update that changes its builder) rebuilds
  // it in the background while serving; the page says how far it has come. Pre-start setup seeds the store as the
  // previous builder left it (migration 0300's rebuild), as the Loose Tracks search spec does.
  test('Loose Tracks shows its preparation progress while start-up rebuilds an outdated store', async ({
    artistPageSettingsActions,
    galleryActions,
    managedAppLifecycle,
    page,
    stepLogger,
  }, testInfo) => {
    requirePostgresRuntimeEnv('the Loose Tracks preparation note');
    const { artistPageSettings } = artistPageSettingsActions;

    await stepLogger.step('Stop the app, leave the Loose Tracks store as the previous builder built it, restart', async () => {
      await page.goto('about:blank');
      await managedAppLifecycle.stop();
      try {
        expect(await resetLooseTrackStoreToPre0300()).toBeGreaterThan(0);
      } finally {
        await managedAppLifecycle.restart();
      }
    });

    const listRequests = [];
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (url.pathname === '/library/loose-tracks' && !url.searchParams.has('artist')) {
        listRequests.push({ atMs: performance.now(), url: url.search });
      }
    });

    await stepLogger.step('Open library-wide Loose Tracks while the store is rebuilt', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks({ timeout: 30000 });
    });

    const openedAt = performance.now();
    const frames = await artistPageSettings.recordPreparationNoteFrames({ timeoutMs: 180000 });
    await testInfo.attach('loose-tracks-preparation-frames.json', {
      body: Buffer.from(JSON.stringify(frames)),
      contentType: 'application/json',
    });

    const noteFrames = frames.filter((frame) => frame.note !== null);
    const percents = noteFrames.map((frame) => Number(/^Preparing Loose Tracks… (\d+)%$/.exec(frame.note)?.[1]));
    const goneIndex = frames.findIndex((frame, index) => index > 0 && frame.note === null && frames[index - 1].note !== null);
    await stepLogger.step('The note showed a rising percentage, then gave way to the rows', async () => {
      expect(noteFrames.length, 'The preparation note was visible while the store was rebuilt').toBeGreaterThan(0);
      expect(percents.every(Number.isInteger), `Every note carries a percentage: ${JSON.stringify(noteFrames.slice(0, 3))}`)
        .toBe(true);
      expect(percents.every((percent, index) => index === 0 || percent >= percents[index - 1]), 'Never goes down')
        .toBe(true);
      expect(percents.at(-1), 'Rises at least once').toBeGreaterThan(percents[0]);
      expect(goneIndex, 'The note disappears when the build finishes').toBeGreaterThan(0);
      expect(frames.slice(goneIndex).every((frame) => frame.note === null), 'and stays gone').toBe(true);
      await expect(artistPageSettings.nonAlbumTrackTotal).toHaveText(/[1-9][\d,]* tracks?/);
      await expect(artistPageSettings.nonAlbumTrackRows.first()).toBeVisible();
    });

    await stepLogger.step('Exactly one finished-list request after the build ends', async () => {
      const goneAtMs = openedAt + frames[goneIndex].atMs - 50;
      await page.waitForTimeout(2000); // settle window: any further list request would have started by now
      expect(listRequests.filter((request) => request.atMs >= goneAtMs)).toHaveLength(1);
    });
  });
});
