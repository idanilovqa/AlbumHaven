import { expect, test } from '../support/performanceFixtures.js';

import {
  expectLongTaskBudget,
  expectTimingBudget,
  longTaskKey,
  measureInteractionToPaint,
  performanceTimingBudget,
} from '../helpers/index.js';
import { requirePostgresRuntimeEnv, waitForPostgresBrowseWarmRoot } from '../helpers/realAppBenchmarkHelpers.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { startRequestTimeline } from '../helpers/requestTimeline.js';

// The release's 2 loose tracks plus the 924 the looseTracksLargeLibrary fixture scenario seeds before start
// (tests/ci/fixture-scenarios.json).
const LIBRARY_LOOSE_TRACKS = 926;
const ARTIST = 'Synthetic Scale Artist 0020';
const ARTIST_LOOSE_TRACKS = 154;
// The library-wide list is read 100 rows at a time; its header always names all 926.
const LIBRARY_PAGE_ROWS = 100;
const LIBRARY_SUMMARY = `${LIBRARY_LOOSE_TRACKS} tracks`;
const ARTIST_SUMMARY = `${ARTIST_LOOSE_TRACKS} tracks · ${ARTIST} and family`;
const BUDGETS = Object.freeze(Object.fromEntries([
  'libraryWideOpenMs', 'libraryWideReopenMs', 'artistOpenMs', 'artistPhoneOpenMs',
].map((key) => [key, performanceTimingBudget(`loose-tracks-open.${key}`)])));
// The main-thread freeze guard of each open: its longest browser task, by its own budget.
const LONG_TASK_BUDGETS = Object.freeze(Object.fromEntries(Object.keys(BUDGETS).map(
  (key) => [key, performanceTimingBudget(`loose-tracks-open.${longTaskKey(key)}`)],
)));

test.describe('FTC-LOOSE-PERF-001P synthetic-large Loose Tracks open', () => {
  // No cover bytes are checked here, and reading them would hold up the phone's timed presses.
  test.use({ readsCoverBytes: false });

  test('library-wide and one artist Loose Tracks open on desktop and phone within budget and without freezing', async ({
    artistPageSettingsActions,
    freshBrowserSession,
    galleryActions,
    looseTracksOpenLocalReport,
    navigationPanelActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    requirePostgresRuntimeEnv('the Loose Tracks open benchmark');
    const measurements = {};
    const timedOpen = async (key, targetPage, click, ready, settle = null) => {
      const requests = startRequestTimeline(targetPage);
      const measurement = {
        ...await measureInteractionToPaint(targetPage, click, ready, { settle }),
        requests: requests.stop(),
      };
      measurements[key] = measurement;
      await looseTracksOpenLocalReport.recordTimingCheckpoint({
        key,
        label: key,
        timingMs: measurement.durationMs,
        details: { maxLongTaskMs: measurement.maxLongTaskMs, longFrames: measurement.longFrames, requests: measurement.requests },
      });
    };

    await stepLogger.step('Warm the real app root', async () => {
      await galleryActions.goto('/');
      await galleryActions.switchToAllArtistsFromHome();
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
    });

    await stepLogger.step('Open library-wide Loose Tracks to its first page of rows under the whole total', async () => {
      await artistPageSettingsActions.prepareLibraryWideNonAlbumTracks();
      // The time is to the first page's 100 rows, under a header that already names all 926.
      await timedOpen(
        'libraryWideOpenMs',
        page,
        () => artistPageSettingsActions.clickLibraryWideNonAlbumTracks(),
        () => artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: LIBRARY_SUMMARY, rowCount: LIBRARY_PAGE_ROWS }),
      );
    });

    await stepLogger.step('Scrolling reads the rest until all 926 rows are in the page, the header naming 926 throughout', async () => {
      await artistPageSettingsActions.scrollNonAlbumTracksUntilRows({
        summary: LIBRARY_SUMMARY, rowCount: LIBRARY_LOOSE_TRACKS,
      });
    });

    await stepLogger.step('Leave and reopen library-wide Loose Tracks', async () => {
      await artistPageSettingsActions.closeNonAlbumTracks();
      await artistPageSettingsActions.prepareLibraryWideNonAlbumTracks();
      await timedOpen(
        'libraryWideReopenMs',
        page,
        () => artistPageSettingsActions.clickLibraryWideNonAlbumTracks(),
        () => artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: LIBRARY_SUMMARY }),
        // The freeze guard watches until every row is in the page; the time is to the first rows.
        () => artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: LIBRARY_SUMMARY, rowCount: LIBRARY_LOOSE_TRACKS }),
      );
      await artistPageSettingsActions.closeNonAlbumTracks();
    });

    await stepLogger.step('Open one artist Loose Tracks to every row on desktop', async () => {
      // A search only auto-selects its top match; Non-album tracks belongs to an artist chosen in the tree.
      await searchToolbarActions.search(ARTIST);
      await navigationPanelActions.waitForSidebarSelection(ARTIST, { timeout: 120000 });
      await navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await galleryActions.waitForSelectedArtistGallery(ARTIST, { timeout: 120000, queryValue: ARTIST });
      await artistPageSettingsActions.prepareArtistNonAlbumTracks({ timeout: 120000 });
      await timedOpen(
        'artistOpenMs',
        page,
        () => artistPageSettingsActions.clickArtistNonAlbumTracks(),
        () => artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: ARTIST_SUMMARY, rowCount: ARTIST_LOOSE_TRACKS }),
      );
    });

    await stepLogger.step('Open the same artist Loose Tracks to every row on a phone', async () => {
      const phoneSession = await freshBrowserSession.create({ phone: true });
      const phone = new MobileLayoutPage(phoneSession.page);
      await phoneSession.galleryActions.goto('/');
      await phone.search(ARTIST);
      await phone.selectRailArtist(ARTIST);
      await phoneSession.artistPageSettingsActions.prepareArtistNonAlbumTracks({ timeout: 120000 });
      await timedOpen(
        'artistPhoneOpenMs',
        phoneSession.page,
        () => phoneSession.artistPageSettingsActions.clickArtistNonAlbumTracks(),
        () => phoneSession.artistPageSettingsActions.waitForNonAlbumTracksShown({
          summary: ARTIST_SUMMARY, rowCount: ARTIST_LOOSE_TRACKS,
        }),
      );
    });

    looseTracksOpenLocalReport.setMetricsPayload(Object.fromEntries(Object.entries(measurements).flatMap(
      ([key, measurement]) => [[key, measurement.durationMs], [`${key}MaxLongTaskMs`, measurement.maxLongTaskMs]],
    )));
    for (const [key, measurement] of Object.entries(measurements)) {
      looseTracksOpenLocalReport.recordTerminalTimingOutcome(
        LONG_TASK_BUDGETS[key].metricId,
        longTaskKey(key),
        expectLongTaskBudget(expect.soft, measurement, LONG_TASK_BUDGETS[key], key),
      );
      looseTracksOpenLocalReport.recordTerminalTimingOutcome(
        BUDGETS[key].metricId,
        key,
        expectTimingBudget(expect.soft, measurement.durationMs, BUDGETS[key], key),
      );
    }
    looseTracksOpenLocalReport.recordContractCompletion();
  });

  // The list is read 100 rows at a time, and its header names the whole list, never the rows read so far: after
  // each page, across a reopen that keeps the pages read, and once every row is in.
  test('FTC-LOOSE-PAGES-001 the library-wide Loose Tracks header names all 926 while its pages load', async ({
    artistPageSettingsActions,
    galleryActions,
    navigationPanelActions,
    page,
    stepLogger,
  }) => {
    requirePostgresRuntimeEnv('the paged Loose Tracks header case');
    await stepLogger.step('Open library-wide Loose Tracks: its first page under the whole total', async () => {
      await galleryActions.goto('/');
      await galleryActions.switchToAllArtistsFromHome();
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
      await artistPageSettingsActions.prepareLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.clickLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: LIBRARY_SUMMARY, rowCount: LIBRARY_PAGE_ROWS });
    });

    await stepLogger.step('Scrolling reads one more page; the header still names 926', async () => {
      await artistPageSettingsActions.scrollNonAlbumTracksUntilRows({
        summary: LIBRARY_SUMMARY, rowCount: 2 * LIBRARY_PAGE_ROWS,
      });
    });

    await stepLogger.step('A reopen keeps the pages read and names 926', async () => {
      await artistPageSettingsActions.closeNonAlbumTracks();
      await artistPageSettingsActions.prepareLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.clickLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.waitForNonAlbumTracksShown({
        summary: LIBRARY_SUMMARY, rowCount: 2 * LIBRARY_PAGE_ROWS,
      });
    });

    await stepLogger.step('Scrolling reads the rest until every row is in; the header names 926 throughout', async () => {
      await artistPageSettingsActions.scrollNonAlbumTracksUntilRows({
        summary: LIBRARY_SUMMARY, rowCount: LIBRARY_LOOSE_TRACKS,
      });
    });
  });
});
