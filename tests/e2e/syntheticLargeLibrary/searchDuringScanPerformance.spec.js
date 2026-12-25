import { expect, test } from '../support/performanceFixtures.js';

import {
  expectLongTaskBudget,
  expectTimingBudget,
  longTaskKey,
  measureInteractionToPaint,
  performanceTimingBudget,
} from '../helpers/index.js';
import {
  requirePostgresRuntimeEnv,
  waitForPostgresBrowseWarmRoot,
  waitForStartupWarmupComplete,
} from '../helpers/realAppBenchmarkHelpers.js';

// The released «Ремиксы» MP3s are real files, so the album stays in the library through a full rescan. That
// rescan marks the fixture's logical-only files missing for several minutes; the shard restores the database
// after this target, so the case ends with the scan still running.
const QUERY = 'Ремиксы';
const ARTIST = 'ДДТ';
const ALBUM = 'Ремиксы';
// Search latency (owner, 12-01, sandbox2): a search naming an artist exactly serves that artist's whole page with its
// family, duplicate warnings and Loose Tracks answer. During a scan it waited on per-search index maintenance and
// a library-wide Loose Tracks read (2.9 s); the owner's during-scan budget applies.
const EXACT_ARTIST_QUERY = ARTIST;
const BUDGETS = Object.freeze(Object.fromEntries(['idleSearchMs', 'scanSearchMs', 'scanArtistSearchMs'].map(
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
    const measurements = {};
    const timedSearch = async (key, query = QUERY) => {
      let submittedAt = 0;
      const measurement = await measureInteractionToPaint(
        page,
        () => searchToolbarActions.search(query, { recordSubmissionBoundary() { submittedAt = Date.now(); } }),
        // What the user sees: the album card shows under its artist. A request-quiet wait would also count the
        // scan's own gallery refreshes, which do not hide the result.
        () => galleryActions.waitForFirstAlbumVisibleUnderHeading(ARTIST, { album: ALBUM, timeout: 120000 }),
      );
      measurements[key] = { ...measurement, query, submittedMs: Date.now() - submittedAt };
    };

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

    await stepLogger.step('Start a full rescan and search while it runs', async () => {
      await appBarActions.triggerFullRescanAndWaitForBusy();
      await timedSearch('scanSearchMs');
      // The comparison only means something if the scan was still running when the result showed.
      expect(await appBarActions.isScanIndicatorBusy(), 'the full rescan was still running at the result').toBe(true);
    });

    await stepLogger.step('Search an artist by its exact name while the rescan runs', async () => {
      await searchToolbarActions.clearSearch({ submitWithEnter: true });
      await searchToolbarActions.waitForQuery('', { timeout: 120000 });
      await timedSearch('scanArtistSearchMs', EXACT_ARTIST_QUERY);
      expect(await appBarActions.isScanIndicatorBusy(), 'the full rescan was still running at the result').toBe(true);
    });

    for (const [key, measurement] of Object.entries(measurements)) {
      await searchDuringScanLocalReport.recordTimingCheckpoint({
        key,
        label: key,
        timingMs: measurement.submittedMs,
        details: {
          query: measurement.query, interactionMs: measurement.durationMs,
          maxLongTaskMs: measurement.maxLongTaskMs, longFrames: measurement.longFrames,
        },
      });
    }
    searchDuringScanLocalReport.setMetricsPayload({
      query: QUERY,
      idleSearchMs: measurements.idleSearchMs.submittedMs,
      scanSearchMs: measurements.scanSearchMs.submittedMs,
      scanArtistSearchMs: measurements.scanArtistSearchMs.submittedMs,
      idleSearchMaxLongTaskMs: measurements.idleSearchMs.maxLongTaskMs,
      scanSearchMaxLongTaskMs: measurements.scanSearchMs.maxLongTaskMs,
    });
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
