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
// The library-wide list's first answer (loose_track_store.LIST_PAGE_SIZE, migration 0373).
const FIRST_PAGE_ROWS = 50;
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
        // The freeze guard watches until the first page is in the page (0373: later pages come as it scrolls);
        // the time is to the first rows.
        () => artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: LIBRARY_SUMMARY, rowCount: FIRST_PAGE_ROWS }),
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
        // The freeze guard watches until the first page is in the page; the time is to the first rows.
        () => artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: LIBRARY_SUMMARY, rowCount: FIRST_PAGE_ROWS }),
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

test.describe('FTC-LOOSE-PAGE-001 synthetic-large library-wide Loose Tracks pages', () => {
  test('every loose track is reachable by scrolling, once, numbered in order, under whole-list counts', async ({
    artistPageSettingsActions,
    galleryActions,
    navigationPanelActions,
    page,
    stepLogger,
  }) => {
    requirePostgresRuntimeEnv('the Loose Tracks paging case');
    test.setTimeout(420000);
    const settings = artistPageSettingsActions.artistPageSettings;
    const looseRequests = [];
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (url.pathname === '/library/loose-tracks') looseRequests.push(url);
    });
    const sectionCounts = async () => (await settings.nonAlbumTracksModal.locator('.album-track-table__disc-count')
      .allTextContents()).map((text) => Number(/^(\d+)/.exec(text.trim())?.[1]));
    const rowNumbers = async () => (await settings.nonAlbumNumberCells.allTextContents())
      .map((text) => Number(text.trim()));
    // The page chrome names the list, and its first row starts fully below the page header (nothing clipped).
    const expectListTopUnobscured = async () => {
      await expect(page.getByRole('heading', { name: 'Loose Tracks', exact: true })).toBeVisible();
      await expect(settings.nonAlbumTracksSubtitle).toHaveText(LIBRARY_SUMMARY);
      const firstRow = settings.nonAlbumTrackRows.first();
      await expect(firstRow).toBeInViewport({ ratio: 1 });
      const [header, row] = await Promise.all([settings.nonAlbumPageHeader.boundingBox(), firstRow.boundingBox()]);
      expect(row.y, JSON.stringify({ header, row })).toBeGreaterThanOrEqual(header.y + header.height - 1);
    };

    await stepLogger.step('Open library-wide Loose Tracks: the first page, under every section\'s whole count', async () => {
      await galleryActions.goto('/');
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.waitForNonAlbumTracksShown({ summary: LIBRARY_SUMMARY, rowCount: FIRST_PAGE_ROWS });
      const counts = await sectionCounts();
      expect(counts.every((count) => count > 0)).toBe(true);
      expect(counts.reduce((sum, count) => sum + count, 0)).toBe(LIBRARY_LOOSE_TRACKS);
      await expect(settings.looseTracksSectionEnds.first()).toBeAttached();
      await expectListTopUnobscured();
      expect(await rowNumbers()).toEqual(Array.from({ length: FIRST_PAGE_ROWS }, (_, index) => index + 1));
    });

    await stepLogger.step('Scroll to the end: every loose track arrives once, in order', async () => {
      await artistPageSettingsActions.scrollLooseTracksToEnd(LIBRARY_LOOSE_TRACKS);
      expect(await rowNumbers()).toEqual(Array.from({ length: LIBRARY_LOOSE_TRACKS }, (_, index) => index + 1));
      // parity-check: allow-read-only-measurement-evaluate -- read each row's track path at once
      const paths = await settings.nonAlbumTrackRows.evaluateAll((rows) => (
        rows.map((row) => row.getAttribute('data-track-row-path'))));
      expect(new Set(paths).size).toBe(LIBRARY_LOOSE_TRACKS);
      // Each section holds exactly the rows its heading counts.
      const counts = await sectionCounts();
      for (const [index, count] of counts.entries()) {
        await expect(settings.nonAlbumTrackSections.nth(index).locator('[data-track-row-path]'))
          .toHaveCount(count);
      }
      // The last row shows whole inside the window.
      const lastRow = settings.nonAlbumTrackRows.last();
      await lastRow.scrollIntoViewIfNeeded();
      await expect(lastRow).toBeInViewport({ ratio: 1 });
      await expect(settings.nonAlbumTracksSubtitle).toHaveText(LIBRARY_SUMMARY);
    });

    await stepLogger.step('Each later page was asked once, by its section and position', async () => {
      const later = looseRequests.filter((url) => url.searchParams.has('section'));
      expect(later.length).toBeGreaterThanOrEqual(Math.ceil((LIBRARY_LOOSE_TRACKS - FIRST_PAGE_ROWS) / FIRST_PAGE_ROWS));
      const positions = later.map((url) => `${url.searchParams.get('section')}|${url.searchParams.get('after') || ''}`);
      expect(new Set(positions).size).toBe(positions.length);
      expect(later.every((url) => !url.searchParams.has('q'))).toBe(true);
    });

    await stepLogger.step('Scroll back to the top: the first row shows whole below the header, nothing reloaded', async () => {
      const requestsBefore = looseRequests.length;
      await settings.nonAlbumTrackRows.first().scrollIntoViewIfNeeded();
      await expectListTopUnobscured();
      await expect(settings.nonAlbumTrackRows).toHaveCount(LIBRARY_LOOSE_TRACKS);
      expect(looseRequests.length).toBe(requestsBefore);
    });
  });
});
