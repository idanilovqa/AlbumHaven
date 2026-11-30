import { performance } from 'node:perf_hooks';

import { expect, test } from '../support/performanceFixtures.js';

import { expectTimingBudget, performanceTimingBudget } from '../helpers/index.js';
import { readStartupDiagnostics } from '../helpers/appOpenAllArtistsHelpers.js';
import { readFirstStartWork } from '../helpers/postgresProjectionFixture.js';
import { readPreparationNotePercents } from '../helpers/looseTracksPreparation.js';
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
          looseTracksPercent: Number.isFinite(Number(status?.loose_tracks_preparation?.percent))
            ? Number(status.loose_tracks_preparation.percent) : null,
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
    artistPageSettingsActions,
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
    let looseTracksFrames = [];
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

      // FTC-LOOSE-PREP-001P (owner-approved 2026-11-29, replacing the component-only check): after the timed first
      // page, Loose Tracks opens while the first start still builds its store, and every frame is recorded.
      await stepLogger.step('FTC-LOOSE-PREP-001P: open Loose Tracks while its one-time build runs, until it ends', async () => {
        await galleryActions.goto('/loose-tracks');
        timings.looseTracksOpenedAtMs = performance.now() - startedAt;
        looseTracksFrames = await artistPageSettingsActions.recordLooseTracksFrames(async () => {}, async () => {
          const { artistPageSettings } = artistPageSettingsActions;
          await expect(artistPageSettings.nonAlbumTrackRows.first()).toBeVisible({ timeout: FIRST_START_BUILD_TIMEOUT_MS });
          await expect(artistPageSettings.looseTracksPreparationNote).toHaveCount(0);
          await expect.poll(() => (status.samples.length ? status.samples.at(-1).looseTracksPercent : 'none'), {
            timeout: FIRST_START_BUILD_TIMEOUT_MS, intervals: [500],
          }).toBe(null);
        });
        timings.looseTracksRowsMs = performance.now() - startedAt;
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

    const looseProgress = status.samples.filter((sample) => Number.isFinite(sample.looseTracksPercent));
    await testInfo.attach('loose-tracks-build-frames.json', {
      body: Buffer.from(JSON.stringify(looseTracksFrames, null, 2)),
      contentType: 'application/json',
    });
    await stepLogger.step('FTC-LOOSE-PREP-001P: "Preparing Loose Tracks… N%" never went back and gave way to the rows', async () => {
      const seenFor = looseProgress.length ? looseProgress.at(-1).atMs - looseProgress[0].atMs : 0;
      expect(looseProgress.length, `/status reported loose_tracks_preparation (opened at ${Math.round(
        timings.looseTracksOpenedAtMs)} ms, seen for ${seenFor} ms)`).toBeGreaterThan(0);
      expect(looseProgress.filter((sample, index) => index > 0
        && sample.looseTracksPercent < looseProgress[index - 1].looseTracksPercent)).toEqual([]);
      const percents = readPreparationNotePercents(looseTracksFrames);
      expect(percents.length, `The page showed the build note (status saw the build for ${seenFor} ms)`).toBeGreaterThan(0);
      expect(percents.every(Number.isInteger), JSON.stringify(percents)).toBe(true);
      expect(percents.filter((percent, index) => index > 0 && percent < percents[index - 1])).toEqual([]);
      const lastNote = looseTracksFrames.findLastIndex((frame) => frame.preparationNote);
      expect(looseTracksFrames.slice(lastNote + 1).at(-1)?.rows, 'the real rows show once the build ends').toBeGreaterThan(0);
      expect(looseTracksFrames.filter((frame) => frame.subtitle === '0 tracks' || frame.nothingFound || frame.emptyState),
        'no frame shows an empty Loose Tracks or Nothing found').toEqual([]);
      expect(looseTracksFrames.at(-1).preparationNote).toBe('');
      expect(looseTracksFrames.at(-1).subtitle).toMatch(/^[1-9]\d* tracks?$/u);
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
      looseTracksBuildObservedMs: looseProgress.length ? looseProgress.at(-1).atMs - looseProgress[0].atMs : 0,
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
});
