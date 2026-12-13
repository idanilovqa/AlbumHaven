import { expect, test } from '../support/performanceFixtures.js';

import {
  expectTimingBudget,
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
const LIBRARY_SUMMARY = `${LIBRARY_LOOSE_TRACKS} tracks`;
const ARTIST_SUMMARY = `${ARTIST_LOOSE_TRACKS} tracks · ${ARTIST} and family`;
// The main-thread freeze guard the synthetic-large interaction targets share.
const MAX_INTERACTION_LONG_TASK_MS = 200;
const BUDGETS = Object.freeze(Object.fromEntries([
  'libraryWideOpenMs', 'libraryWideReopenMs', 'artistOpenMs', 'artistPhoneOpenMs',
].map((key) => [key, performanceTimingBudget(`loose-tracks-open.${key}`)])));

test.describe('FTC-LOOSE-PERF-001P synthetic-large Loose Tracks open', () => {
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
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
    });

    await stepLogger.step('Open library-wide Loose Tracks to its first rows', async () => {
      await artistPageSettingsActions.prepareLibraryWideNonAlbumTracks();
      await timedOpen(
        'libraryWideOpenMs',
        page,
        () => artistPageSettingsActions.clickLibraryWideNonAlbumTracks(),
        () => artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: LIBRARY_SUMMARY }),
        // The freeze guard watches until every row is in the page; the time is to the first rows.
        () => artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: LIBRARY_SUMMARY, rowCount: LIBRARY_LOOSE_TRACKS }),
      );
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
      expect.soft(
        measurement.maxLongTaskMs,
        `${key} produced a ${measurement.maxLongTaskMs} ms browser main-thread task. `
          + `Longest frames: ${JSON.stringify(measurement.longFrames)}`,
      ).toBeLessThanOrEqual(MAX_INTERACTION_LONG_TASK_MS);
      looseTracksOpenLocalReport.recordTerminalTimingOutcome(
        BUDGETS[key].metricId,
        key,
        expectTimingBudget(expect.soft, measurement.durationMs, BUDGETS[key], key),
      );
    }
    looseTracksOpenLocalReport.recordContractCompletion();
  });
});
