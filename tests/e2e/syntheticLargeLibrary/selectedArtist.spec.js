import { performance } from 'node:perf_hooks';

import { expect, test } from '../support/performanceFixtures.js';
import { startClock, stopClock } from '../helpers/clockScope.js';

import {
  collectResponseTrafficDuringAction,
  expectPostgresLibraryBrowseTelemetry,
  evaluateTimingBudget,
  expectLongTaskBudget,
  expectTimingBudget,
  longTaskKey,
  expectTimingBudgetOutcome,
  formatTimingBudgetOutcome,
  measureActionTime,
  measureInteractionToPaint,
  observeInteractionBreakdown,
  performanceTimingBudget,
  publishJudgedTimings,
} from '../helpers/index.js';
import {
  flattenAlbums,
  readRuntimeView,
  requirePostgresRuntimeEnv,
  waitForPostgresBrowseWarmRoot,
  waitForStartupWarmupComplete,
} from '../helpers/realAppBenchmarkHelpers.js';
import { readStartupDiagnostics, recordSelectedStartup } from '../helpers/appOpenAllArtistsHelpers.js';
import { markRelationProjectionStale } from '../helpers/postgresProjectionFixture.js';

const CASE_ID = 'FTC-GALLERY-STARTUP-005Q';
const SELECTED_ARTIST_BUDGET = Object.freeze(
  performanceTimingBudget('selected-artist.selectedArtistApiMs'),
);
const ALBUM_DETAILS_BUDGET = Object.freeze(
  performanceTimingBudget('selected-artist.albumDetailsOpenMs'),
);
const ALBUM_DETAILS_PHASE_BUDGETS = Object.freeze(Object.fromEntries([
  'albumDetailsShellMs',
  'albumDetailsCoverMs',
].map((key) => [key, Object.freeze(performanceTimingBudget(`selected-artist.${key}`))])));
const ALBUM_DETAILS_CLOSE_BUDGET = Object.freeze(
  performanceTimingBudget('selected-artist.albumDetailsCloseMs'),
);
const INTERACTION_BUDGETS = Object.freeze(Object.fromEntries([
  'tagEditorFocusMs',
  'tagEditorTypingMs',
  'tagEditorCancelMs',
  'notificationDrawerOpenMs',
  'notificationDrawerCloseMs',
  'galleryReturnMs',
].map((key) => [key, Object.freeze(performanceTimingBudget(`selected-artist.${key}`))])));
// The main-thread freeze guard of each interaction and of the Album Details close: its longest browser task, by its own budget.
const LONG_TASK_BUDGETS = Object.freeze(Object.fromEntries([...Object.keys(INTERACTION_BUDGETS), 'albumDetailsCloseMs'].map(
  (key) => [key, Object.freeze(performanceTimingBudget(`selected-artist.${longTaskKey(key)}`))],
)));
const MAX_MOUNTED_SIDEBAR_ARTISTS = 160;
const MAX_TOTAL_DOM_NODES = 8000;
const MAX_SELECTED_ARTIST_VIEW_DATA_RESPONSES = 1;
const MAX_SELECTED_ARTIST_VIEW_DATA_BYTES = 2 * 1024 * 1024;
const TAG_TYPING_PROBE = 'perf';
const COLD_SELECTED_ARTIST = 'Neal Morse';
// The fixture links these artists by hand. Such links do not come from the relation projection.
const COLD_SELECTED_FAMILY = Object.freeze([
  'Cosmic Cathedral',
  "D'virgilio, Morse & Jennings",
  'Morse Portnoy George',
  'Neal Morse & The Resonance',
  'The Neal Morse Band',
  'The Prog World Orchestra',
]);
const COLD_SELECTED_GALLERY_BUDGET = Object.freeze(
  performanceTimingBudget('selected-artist.coldSelectedGalleryMs'),
);
const COLD_HOME_BUDGET = Object.freeze(
  performanceTimingBudget('selected-artist.coldHomeMs'),
);

// Passing runs must still publish the timing: the gate summary reads {metricId, actualMs} attachments.
// An over-target timing also publishes where its time went (`breakdown`, from observeInteractionBreakdown).
async function expectAttachedTimingBudget(testInfo, name, actualMs, budget, label, breakdown = null) {
  const outcome = evaluateTimingBudget(actualMs, budget);
  await testInfo.attach(name, {
    body: JSON.stringify({ label, ...outcome }, null, 2),
    contentType: 'application/json',
  });
  console.log(formatTimingBudgetOutcome(label, outcome));
  if (breakdown && !outcome.targetMet) {
    const body = JSON.stringify(breakdown, null, 2);
    await testInfo.attach(`${name}-breakdown.json`, { body, contentType: 'application/json' });
    console.log(`[${name}-breakdown] ${label} ${Math.round(actualMs)} ms\n${body}`);
  }
  return expectTimingBudgetOutcome(expect, outcome, label);
}

test.describe(`${CASE_ID} synthetic-large selected-artist browse`, () => {
  // No cover bytes are checked here, and reading them would hold up the timed presses.
  test.use({ readsCoverBytes: false });

  test.afterEach(async ({ navigationPanelActions }, testInfo) => {
    if (testInfo.status !== testInfo.expectedStatus) {
      const snapshot = await navigationPanelActions.navigationPanel.readSidebarSelectionSnapshot();
      await testInfo.attach('sidebar-selection-state.json', {
        body: Buffer.from(JSON.stringify(snapshot, null, 2)),
        contentType: 'application/json',
      });
    }
  });

  test('Stale projection keeps selected startup and superseding Home responsive', async ({
    galleryActions,
    managedAppLifecycle,
    navigationPanelActions,
    page,
    selectedArtistColdLocalReport,
    stepLogger,
  }, testInfo) => {
    requirePostgresRuntimeEnv('the stale-projection selected-artist benchmark');

    await stepLogger.step('Stop the isolated app, stale its relation projection, and restart it', async () => {
      await managedAppLifecycle.stop();
      try {
        await markRelationProjectionStale();
      } finally {
        await managedAppLifecycle.restart();
      }
    });

    const { sidebarArtistSelector, sidebarListSelector } = navigationPanelActions.navigationPanel;
    const [firstShown, selectedStartupMs] = await Promise.all([
      recordSelectedStartup(page, COLD_SELECTED_ARTIST, {
        headingSelector: galleryActions.galleryPage.artistHeadingSelector,
        albumCardSelector: galleryActions.galleryPage.albumCard.cardSelector,
        sidebarArtistSelector,
        sidebarListSelector,
      }),
      stepLogger.step(
        'Open one selected artist while the full projection rebuild runs',
        async () => measureActionTime(
          () => galleryActions.goto(
            `/?surface=albums&artist=${encodeURIComponent(COLD_SELECTED_ARTIST)}`,
          ),
          () => galleryActions.waitForSelectedArtistGallery(COLD_SELECTED_ARTIST, {
            timeout: 120000,
          }),
        ),
      ),
    ]);
    const selectedStartupDiagnostics = await readStartupDiagnostics(page, {
      coverImageSelector: galleryActions.galleryPage.albumCard.coverImageSelector,
    });
    const selectedGalleryReadyMs = selectedStartupDiagnostics.phases?.galleryReadyMs;
    await testInfo.attach('selected-startup-diagnostics.json', {
      body: Buffer.from(JSON.stringify({
        ...selectedStartupDiagnostics,
        measurements: {
          outerWallMs: selectedStartupMs,
          visibleGalleryMs: selectedGalleryReadyMs,
        },
      }, null, 2)),
      contentType: 'application/json',
    });
    expect(typeof selectedGalleryReadyMs).toBe('number');
    expect(Number.isFinite(selectedGalleryReadyMs)).toBe(true);
    selectedArtistColdLocalReport.recordMeasuredTiming(COLD_SELECTED_GALLERY_BUDGET, 'coldSelectedGalleryMs', selectedGalleryReadyMs);
    await expectAttachedTimingBudget(
      testInfo,
      'cold-selected-gallery-timing',
      selectedGalleryReadyMs,
      COLD_SELECTED_GALLERY_BUDGET,
      'Cold selected-artist gallery',
    );

    await stepLogger.step('Keep stale tree rows out of the selected startup view', async () => {
      // The page asks for the complete tree 350 ms after this view shows, so a later look may find it, rightly.
      expect(firstShown.projectionReady).toBe(false);
      // The family is stored apart from the stale projection, so it shows at once; no other artist does.
      expect(firstShown.treeArtists?.toSorted()).toEqual([COLD_SELECTED_ARTIST, ...COLD_SELECTED_FAMILY].toSorted());
    });

    // Kept for an over-target Home only: its requests, long tasks and frames, and phase marks.
    const homeBreakdown = await observeInteractionBreakdown(page, {
      sidebarSelectors: { sidebarArtistSelector, sidebarListSelector },
    });
    const homeMs = await stepLogger.step(
      'Supersede startup hydration through the visible Home control',
      async () => measureActionTime(
        () => {
          homeBreakdown.noteClockStart();
          return navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true });
        },
        () => Promise.all([
          navigationPanelActions.waitForSidebarSelection('', { timeout: 120000 }),
          galleryActions.waitForInitialAllArtistsSections({
            minimumHeadingCount: 1,
            requireScrollable: false,
            timeout: 120000,
          }),
        ]),
      ),
    );
    const homeTimeline = await homeBreakdown.stop();
    console.log(`[cold-home] startup follow-up at the press: ${homeTimeline.startupFollowupAtPress}`);
    selectedArtistColdLocalReport.recordMeasuredTiming(COLD_HOME_BUDGET, 'coldHomeMs', homeMs);
    await expectAttachedTimingBudget(
      testInfo,
      'cold-home-timing',
      homeMs,
      COLD_HOME_BUDGET,
      'Cold Home gallery',
      homeTimeline,
    );
    // Recorded in every run and judged by no budget.
    await selectedArtistColdLocalReport.recordTimingCheckpoint({
      key: 'recorded-measure',
      label: 'Cold Home press sent, from the start of its clock',
      timingMs: homeTimeline.pressAfterClockStartMs,
      details: { metricId: 'selected-artist.coldHomePressSentMs', homeMs },
    });
    await expect.poll(
      // parity-check: allow-read-only-measurement-evaluate -- observe startup hydration completion
      () => page.evaluate(() => ({
        awaiting: Boolean(state?.awaitingInitialDataRefresh),
        pending: state?.ui?.pendingStartupHydrationFollowup ?? null,
      })),
      { timeout: 5000 },
    ).toEqual({ awaiting: false, pending: null });

    await stepLogger.step('Hydrate the complete current tree after the background rebuild', async () => {
      await expect.poll(
        async () => (await galleryActions.readRelationProjectionReadiness()).ready,
        { timeout: 120000 },
      ).toBe(true);
      await navigationPanelActions.waitForSidebarFullyHydrated({ timeout: 120000 });
      await navigationPanelActions.waitForSidebarAndAllArtistsCountSynchronized({ timeout: 120000 });
      const view = await readRuntimeView(page);
      const artistNames = await navigationPanelActions.readHydratedSidebarArtistNames();
      expect(artistNames.length).toBeGreaterThan(100);
      expect(artistNames.length).toBe(Number(view.artist_count));
    });
    await publishJudgedTimings(selectedArtistColdLocalReport, [
      ['coldSelectedGalleryMs', 'Cold selected-artist gallery', COLD_SELECTED_GALLERY_BUDGET, selectedGalleryReadyMs],
      ['coldHomeMs', 'Cold Home gallery', COLD_HOME_BUDGET, homeMs],
    ]);
  });

  test('Selected artist UI reports library_browse telemetry and timing', async ({
    coverLookupActions,
    galleryActions,
    navigationPanelActions,
    page,
    selectedArtistFocusedLocalReport,
    stepLogger,
    tagEditorActions,
    trackModalActions,
  }) => {
    requirePostgresRuntimeEnv('the selected-artist benchmark');

    await stepLogger.step('Warm the real app root through the visible sidebar and gallery path', async () => {
      await galleryActions.goto('/');
      // The app this test shares may still be rebuilding the projection the previous test staled, when that test
      // stopped before its own wait. The root is then loaded again once the rebuild is done, so the refresh that
      // follows a rebuild can't land in the selection measured below.
      if ((await galleryActions.galleryPage.readStatusPayload())?.startup_warmup_complete !== true) {
        await waitForStartupWarmupComplete(galleryActions.galleryPage);
        await galleryActions.goto('/');
      }
      await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
    });

    const domMountMetrics = await stepLogger.step('Assert the hydrated large library keeps sidebar and document mounts bounded', async () => {
      // parity-check: allow-read-only-measurement-evaluate -- count mounted production DOM without changing it
      const metrics = await page.evaluate((selectors) => {
        const sidebarList = document.querySelector(selectors.sidebarListSelector);
        return {
          // The library's artist count: the windowed tree (0374) holds only the loaded window of it.
          libraryArtists: Number(state?.view?.artist_count) || 0,
          mountedSidebarArtists: document.querySelectorAll(selectors.sidebarArtistSelector).length,
          sidebarVirtualized: sidebarList?.dataset?.sidebarVirtualized === 'true',
          totalDomNodes: document.getElementsByTagName('*').length,
        };
      }, {
        sidebarArtistSelector: navigationPanelActions.navigationPanel.sidebarArtistSelector,
        sidebarListSelector: '#sidebar-list',
      });
      expect(metrics.libraryArtists).toBeGreaterThan(MAX_MOUNTED_SIDEBAR_ARTISTS);
      expect(metrics.sidebarVirtualized, 'Expected the synthetic-large artist sidebar to use its virtual window.').toBe(true);
      expect(metrics.mountedSidebarArtists).toBeGreaterThan(0);
      expect(metrics.mountedSidebarArtists).toBeLessThanOrEqual(MAX_MOUNTED_SIDEBAR_ARTISTS);
      expect(metrics.mountedSidebarArtists).toBeLessThan(metrics.libraryArtists);
      expect(metrics.totalDomNodes).toBeLessThanOrEqual(MAX_TOTAL_DOM_NODES);
      return metrics;
    });

    let selectedArtist = '';
    const selectedArtistTraffic = await stepLogger.step('Select one sidebar artist and wait for the gallery to switch visibly', async () => (
      collectResponseTrafficDuringAction(
        page,
        (response) => new URL(response.url()).pathname === '/view-data',
        () => measureActionTime(
          async () => {
            selectedArtist = await navigationPanelActions.selectSidebarArtistAt(0);
          },
          async () => {
            await navigationPanelActions.waitForSidebarSelection(selectedArtist, { timeout: 120000 });
            await galleryActions.waitForSelectedArtistGallery(selectedArtist, { requireShownGallery: true, timeout: 120000 });
            await galleryActions.waitForVisibleGalleryCoversLoaded({
              minimumCount: 1,
              timeout: 120000,
            });
          },
        ),
      )
    ));
    const selectedArtistApiMs = selectedArtistTraffic.result;

    const selectedArtistPayload = await readRuntimeView(page);
    let albums = [];
    let firstAlbumName = '';
    await stepLogger.step('Assert the selected artist UI came from library_browse with playable track paths', async () => {
      expect(selectedArtistPayload, 'Expected the selected-artist runtime view to be available after visible selection.').toBeTruthy();
      expectPostgresLibraryBrowseTelemetry(selectedArtistPayload, 'full');
      expect(String(selectedArtistPayload.selected_artist || '').trim()).not.toBe('');
      expect(String(selectedArtistPayload.selected_artist || '').trim().toLowerCase()).toBe(selectedArtist.toLowerCase());
      expect(Array.isArray(selectedArtistPayload.artist_groups)).toBe(true);
      expect(Number(selectedArtistPayload.album_count || 0)).toBeGreaterThan(0);
      albums = flattenAlbums(selectedArtistPayload.artist_groups);
      expect(albums.length).toBeGreaterThan(0);
      firstAlbumName = String(albums[0]?.name || '').trim();
      expect(firstAlbumName, 'Expected a visible selected-artist album name to open in the details modal.').not.toBe('');
    });

    const selectedArtistViewDataBytes = selectedArtistTraffic.responses.reduce(
      (total, response) => total + response.bodyBytes,
      0,
    );
    await stepLogger.step('Assert selected-artist navigation does not reload full-library view data', async () => {
      expect(selectedArtistTraffic.requests).toHaveLength(MAX_SELECTED_ARTIST_VIEW_DATA_RESPONSES);
      expect(selectedArtistTraffic.responses).toHaveLength(MAX_SELECTED_ARTIST_VIEW_DATA_RESPONSES);
      const [response] = selectedArtistTraffic.responses;
      const responseUrl = new URL(response.url);
      expect(response.status).toBe(200);
      expect(responseUrl.searchParams.get('artist')).toBe(selectedArtist);
      expect(responseUrl.searchParams.get('omit_sidebar')).toBe('1');
      expect(selectedArtistViewDataBytes).toBeLessThanOrEqual(MAX_SELECTED_ARTIST_VIEW_DATA_BYTES);
    });

    let trackModalSummary = null;
    let firstTrackPath = '';
    let albumDetailsShellMs = 0;
    let albumDetailsCoverMs = 0;
    const albumDetailsOpenMs = await stepLogger.step('Open one selected-artist album details modal and wait for playable tracks', async () => {
      const openedAt = startClock();
      await galleryActions.clickAlbumDetailsByAlbumName(firstAlbumName);
      await expect(trackModalActions.trackModal.dialog).toBeVisible({ timeout: 60000 });
      albumDetailsShellMs = performance.now() - openedAt;
      trackModalSummary = await trackModalActions.waitForLoadedSummary({ timeout: 60000 });
      firstTrackPath = String((await trackModalActions.readTrackAt(0)).path || '');
      const contentMs = performance.now() - openedAt;
      await trackModalActions.waitForDetailedCoverImageCheckpoint({ timeout: 60000 });
      albumDetailsCoverMs = performance.now() - openedAt;
      await stopClock();
      return contentMs;
    });

    await stepLogger.step('Assert the selected-artist details modal loaded real playable tracks', async () => {
      expect(trackModalSummary?.title, 'Expected the selected-artist album details modal title to load.').not.toBe('');
      expect(trackModalSummary?.trackRows, 'Expected selected-artist album details to render track rows.').toBeGreaterThan(0);
      expect(trackModalSummary?.playButtons, 'Expected selected-artist album details to render play buttons.').toBeGreaterThan(0);
      expect(firstTrackPath, 'Expected at least one playable track path after opening selected-artist album details.').not.toBe('');
    });

    const interactionMetrics = {};
    await stepLogger.step('Measure tag editor focus, typing, and immediate cancel paint', async () => {
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen();
      const input = tagEditorActions.tagEditor.albumNameInput;
      interactionMetrics.tagEditorFocusMs = await measureInteractionToPaint(
        page,
        () => input.focus(),
        () => expect(input).toBeFocused(),
      );
      const originalValue = await input.inputValue();
      interactionMetrics.tagEditorTypingMs = await measureInteractionToPaint(
        page,
        async () => {
          await input.press('End');
          await input.pressSequentially(TAG_TYPING_PROBE);
          for (let index = 0; index < TAG_TYPING_PROBE.length; index += 1) {
            await input.press('Backspace');
          }
        },
        () => Promise.all([
          expect(input).toBeFocused(),
          expect(input).toHaveValue(originalValue),
        ]),
      );
      interactionMetrics.tagEditorCancelMs = await measureInteractionToPaint(
        page,
        () => tagEditorActions.tagEditor.cancelButton.click(),
        () => expect(tagEditorActions.tagEditor.overlay).toBeHidden(),
      );
    });

    const albumCloseWatch = await trackModalActions.watchTimedClose({ targetMs: ALBUM_DETAILS_CLOSE_BUDGET.targetMaximum });
    const albumDetailsClose = await stepLogger.step('Close the selected-artist album details modal cleanly', async () => (
      measureInteractionToPaint(
        page,
        albumCloseWatch.clickClose,
        () => trackModalActions.waitForClosed({ timeout: 60000 }),
      )
    ));
    await albumCloseWatch.finish('albumDetailsCloseMs', Math.round(albumDetailsClose.durationMs));

    await stepLogger.step('Measure notification drawer and gallery return paint', async () => {
      interactionMetrics.notificationDrawerOpenMs = await measureInteractionToPaint(
        page,
        () => coverLookupActions.coverLookup.drawerButton.click(),
        () => coverLookupActions.coverLookup.waitForDrawerState(true),
      );
      interactionMetrics.notificationDrawerCloseMs = await measureInteractionToPaint(
        page,
        () => coverLookupActions.coverLookup.drawerCloseButton.click(),
        () => coverLookupActions.coverLookup.waitForDrawerState(false),
      );
      interactionMetrics.galleryReturnMs = await measureInteractionToPaint(
        page,
        () => navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true }),
        () => Promise.all([
          navigationPanelActions.waitForSidebarSelection('', { timeout: 60000 }),
          galleryActions.waitForInitialAllArtistsSections({ timeout: 60000 }),
        ]),
      );
    });

    await selectedArtistFocusedLocalReport.recordTimingCheckpoint({
      key: 'selected-artist-api',
      label: 'Selected artist UI ready',
      timingMs: selectedArtistApiMs,
      details: {
        phase: 'selected_artist',
        selectedArtist,
        returnedSelectedArtist: selectedArtistPayload.selected_artist,
        albumCount: Number(selectedArtistPayload.album_count || 0),
        artistGroupCount: selectedArtistPayload.artist_groups.length,
        firstAlbumName,
        persistenceBackend: selectedArtistPayload.persistence_backend,
        persistenceSeam: selectedArtistPayload.persistence_seam,
        viewDataSource: selectedArtistPayload.view_data_source,
      },
    });
    await selectedArtistFocusedLocalReport.recordTimingCheckpoint({
      key: 'selected-artist-album-details-open',
      label: 'Selected artist album details opened',
      timingMs: albumDetailsOpenMs,
      details: {
        phase: 'selected_artist_album_details',
        selectedArtist,
        firstAlbumName,
        firstTrackPath,
        trackRows: Number(trackModalSummary?.trackRows || 0),
        playButtons: Number(trackModalSummary?.playButtons || 0),
      },
    });
    await selectedArtistFocusedLocalReport.recordTimingCheckpoint({
      key: 'selected-artist-album-details-shell',
      label: 'Selected artist Album Details shell visible',
      timingMs: albumDetailsShellMs,
    });
    await selectedArtistFocusedLocalReport.recordTimingCheckpoint({
      key: 'selected-artist-album-details-cover',
      label: 'Selected artist Album Details decoded cover visible',
      timingMs: albumDetailsCoverMs,
    });
    for (const [key, label, timingMs] of [
      ['albumDetailsShellMs', 'Selected artist Album Details shell visible', albumDetailsShellMs],
      ['albumDetailsCoverMs', 'Selected artist Album Details decoded cover visible', albumDetailsCoverMs],
    ]) {
      selectedArtistFocusedLocalReport.recordTerminalTimingOutcome(
        ALBUM_DETAILS_PHASE_BUDGETS[key].metricId,
        key,
        expectTimingBudget(expect.soft, timingMs, ALBUM_DETAILS_PHASE_BUDGETS[key], label),
      );
    }

    selectedArtistFocusedLocalReport.setMetricsPayload({
      selectedArtistApiMs,
      albumDetailsShellMs,
      albumDetailsOpenMs,
      albumDetailsCoverMs,
      albumDetailsCloseMs: albumDetailsClose.durationMs,
      albumDetailsCloseMaxLongTaskMs: albumDetailsClose.maxLongTaskMs,
      domMountMetrics,
      selectedArtistViewDataRequestCount: selectedArtistTraffic.requests.length,
      selectedArtistViewDataBytes,
      tagEditorTypingCharacterCount: TAG_TYPING_PROBE.length,
      ...Object.fromEntries(Object.entries(interactionMetrics).map(([key, value]) => [key, value.durationMs])),
      selectedArtist,
      returnedSelectedArtist: selectedArtistPayload.selected_artist,
      albumCount: Number(selectedArtistPayload.album_count || 0),
      artistGroupCount: selectedArtistPayload.artist_groups.length,
      firstAlbumName,
      firstTrackPath,
      trackRows: Number(trackModalSummary?.trackRows || 0),
      playButtons: Number(trackModalSummary?.playButtons || 0),
      persistenceBackend: selectedArtistPayload.persistence_backend,
      persistenceSeam: selectedArtistPayload.persistence_seam,
      viewDataSource: selectedArtistPayload.view_data_source,
    });
    selectedArtistFocusedLocalReport.recordTerminalTimingOutcome(
      SELECTED_ARTIST_BUDGET.metricId,
      'selectedArtistApiMs',
      expectTimingBudget(expect.soft, selectedArtistApiMs, SELECTED_ARTIST_BUDGET, 'Selected artist UI readiness'),
    );
    for (const [key, measurement] of Object.entries(interactionMetrics)) {
      selectedArtistFocusedLocalReport.recordTerminalTimingOutcome(
        LONG_TASK_BUDGETS[key].metricId,
        longTaskKey(key),
        expectLongTaskBudget(expect.soft, measurement, LONG_TASK_BUDGETS[key], key),
      );
      selectedArtistFocusedLocalReport.recordTerminalTimingOutcome(
        INTERACTION_BUDGETS[key].metricId,
        key,
        expectTimingBudget(expect.soft, measurement.durationMs, INTERACTION_BUDGETS[key], key),
      );
    }
    selectedArtistFocusedLocalReport.recordTerminalTimingOutcome(
      ALBUM_DETAILS_BUDGET.metricId,
      'albumDetailsOpenMs',
      expectTimingBudget(expect.soft, albumDetailsOpenMs, ALBUM_DETAILS_BUDGET, 'Selected artist album details readiness'),
    );
    selectedArtistFocusedLocalReport.recordTerminalTimingOutcome(
      LONG_TASK_BUDGETS.albumDetailsCloseMs.metricId,
      'albumDetailsCloseLongTaskMs',
      expectLongTaskBudget(expect.soft, albumDetailsClose, LONG_TASK_BUDGETS.albumDetailsCloseMs, 'Closing album details'),
    );
    selectedArtistFocusedLocalReport.recordTerminalTimingOutcome(
      ALBUM_DETAILS_CLOSE_BUDGET.metricId,
      'albumDetailsCloseMs',
      expectTimingBudget(
        expect.soft,
        albumDetailsClose.durationMs,
        ALBUM_DETAILS_CLOSE_BUDGET,
        'Selected artist album details close',
      ),
    );
    selectedArtistFocusedLocalReport.recordContractCompletion();
  });

  test('FTC-ARTIST-FAMILY-004 keeps the IR8 / Sexoturica split release in the Devin Townsend family', async ({
    artistFamilyActions,
    galleryActions,
    navigationPanelActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    requirePostgresRuntimeEnv('the Devin Townsend split-release family guard');

    await stepLogger.step('Open Devin Townsend through search and the production family projection', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search('Devin Townsend');
      await navigationPanelActions.waitForSidebarSelection('Devin Townsend', { timeout: 120000 });
      await artistFamilyActions.waitForViewReady('Devin Townsend', {
        timeout: 120000,
        queryValue: 'Devin Townsend',
      });
    });

    await stepLogger.step('Hydrate the complete known family with every member selected by default', async () => {
      const runtimeView = await readRuntimeView(page);
      expect(runtimeView.related_artists).toEqual(['IR8']);
      await artistFamilyActions.expand();
      const familyTags = await artistFamilyActions.readChipTexts();
      expect(familyTags).toEqual(['Devin Townsend', 'IR8 / Sexoturica']);
      expect(await artistFamilyActions.readChipCountByName('IR8 / Sexoturica')).toBeGreaterThan(0);
      await artistFamilyActions.waitForAllChipsActive(familyTags);
    });

    await stepLogger.step('Keep the split release visible under its combined artist heading', async () => {
      await galleryActions.scrollToAlbumUnderHeading(
        'IR8 / Sexoturica',
        'IR8 vs Sexoturica',
      );
      await galleryActions.waitForAlbumVisibleUnderHeading(
        'IR8 / Sexoturica',
        'IR8 vs Sexoturica',
      );
    });
  });
});
