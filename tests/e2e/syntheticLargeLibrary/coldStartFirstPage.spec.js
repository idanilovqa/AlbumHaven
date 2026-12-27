import { performance } from 'node:perf_hooks';

import { expect, test } from '../support/performanceFixtures.js';
import { readyClock, startClock, stopClock } from '../helpers/clockScope.js';

import { expectTimingBudget, performanceTimingBudget } from '../helpers/index.js';
import { readStartupDiagnostics } from '../helpers/appOpenAllArtistsHelpers.js';
import { readFirstStartWork, seedLooseTracksBuildScale } from '../helpers/postgresProjectionFixture.js';
import { readPreparationNotePercents, sampleLooseTracksPreparationStatus } from '../helpers/looseTracksPreparation.js';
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

    await readyClock();
    const startedAt = startClock();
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
        // All Artists already holds this artist's heading and cards, so the plain check can pass on the old
        // gallery. The covers wait after it needs covers in a shown gallery and so still held the clock.
        await galleryActions.waitForSelectedArtistGallery(firstArtist, { requireShownGallery: true, timeout: 120000 });
        await galleryActions.waitForVisibleGalleryCoversLoaded({ minimumCount: 1, timeout: 120000 });
        timings.firstArtistOpenMs = performance.now() - clickedAt;
        timings.firstPageReadyMs = performance.now() - startedAt;
        await stopClock();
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
        relationsReadyAtMs,
        `The relationship build finished after the first artist opened (${Math.round(timings.firstPageReadyMs)} ms)`,
      ).toBeGreaterThan(timings.firstPageReadyMs);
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

  // Owner-approved 2026-11-29: the "Preparing Loose Tracks… N%" note on a real in-app build (no mocked status).
  // Production reaches it when the deploy step was skipped or interrupted before its Loose Tracks part, or an update
  // changed the store's builder: the app serves and its start-up owner rebuilds the store meanwhile.
  test('FTC-LOOSE-PREP-001P Loose Tracks shows its build progress while start-up rebuilds a store the deploy step skipped', async ({
    artistPageSettingsActions,
    galleryActions,
    managedAppLifecycle,
    stepLogger,
  }, testInfo) => {
    requirePostgresRuntimeEnv('the Loose Tracks build progress check');
    const { artistPageSettings } = artistPageSettingsActions;
    // The page stays open across the restart, as a listener's would: its status poll then carries the build.
    await stepLogger.step('Open library-wide Loose Tracks on the built store', async () => {
      await galleryActions.goto('/loose-tracks');
      await expect(artistPageSettings.nonAlbumTrackRows.first()).toBeVisible({ timeout: FIRST_START_BUILD_TIMEOUT_MS });
    });

    const startedAt = performance.now();
    const status = sampleLooseTracksPreparationStatus(galleryActions, startedAt);
    let frames = [];
    try {
      await stepLogger.step('Restart on many seeded loose tracks and an outdated store, skipping its deploy part, and record every frame until the build ends', async () => {
        frames = await artistPageSettingsActions.recordLooseTracksFrames(async () => {
          await managedAppLifecycle.stop();
          try {
            await seedLooseTracksBuildScale();
          } finally {
            await managedAppLifecycle.restartWithoutLooseTracksDeployStep();
          }
        }, async () => {
          await expect.poll(() => status.samples.some((sample) => Number.isFinite(sample.percent)), {
            timeout: FIRST_START_BUILD_TIMEOUT_MS, intervals: [250],
          }).toBe(true);
          await expect.poll(() => (status.samples.length ? status.samples.at(-1).percent : 'none'), {
            timeout: FIRST_START_BUILD_TIMEOUT_MS, intervals: [250],
          }).toBe(null);
          await expect(artistPageSettings.looseTracksPreparationNote).toHaveCount(0, { timeout: FIRST_START_BUILD_TIMEOUT_MS });
          await expect(artistPageSettings.nonAlbumTrackRows.first()).toBeVisible({ timeout: FIRST_START_BUILD_TIMEOUT_MS });
        });
      });
    } finally {
      await status.stop();
      await testInfo.attach('loose-tracks-build-evidence.json', {
        body: Buffer.from(JSON.stringify({ status: status.samples, frames }, null, 2)),
        contentType: 'application/json',
      });
    }

    const reported = status.samples.filter((sample) => Number.isFinite(sample.percent));
    const buildObservedMs = reported.length ? reported.at(-1).atMs - reported[0].atMs : 0;
    console.log(`[FTC-LOOSE-PREP-001P] build seen in /status for ${buildObservedMs} ms over ${reported.length} samples`);
    await stepLogger.step('/status reported the build progress and the note showed a rising percentage', async () => {
      expect(reported.length, '/status reported loose_tracks_preparation').toBeGreaterThan(0);
      expect(reported.filter((sample, index) => index > 0 && sample.percent < reported[index - 1].percent)).toEqual([]);
      const percents = readPreparationNotePercents(frames);
      expect(percents.length, `The page showed the build note (build seen for ${buildObservedMs} ms)`).toBeGreaterThan(0);
      expect(percents.every(Number.isInteger), JSON.stringify(percents)).toBe(true);
      expect(percents.filter((percent, index) => index > 0 && percent < percents[index - 1]), 'never decreases').toEqual([]);
      expect(percents.at(-1), `rises (${JSON.stringify([...new Set(percents)])})`).toBeGreaterThan(percents[0]);
    });

    await stepLogger.step('The note goes when the build ends and the real rows show, with no empty frame', async () => {
      const lastNote = frames.findLastIndex((frame) => frame.preparationNote);
      expect(frames.slice(lastNote + 1).length, 'frames were recorded after the note went').toBeGreaterThan(0);
      expect(frames.filter((frame) => frame.subtitle === '0 tracks' || frame.nothingFound || frame.emptyState),
        'no frame shows an empty Loose Tracks or Nothing found').toEqual([]);
      const final = frames.at(-1);
      expect(final.preparationNote).toBe('');
      expect(final.rows).toBeGreaterThan(0);
      expect(final.subtitle).toMatch(/^[1-9][\d,]* tracks?$/u);
    });
  });
});
