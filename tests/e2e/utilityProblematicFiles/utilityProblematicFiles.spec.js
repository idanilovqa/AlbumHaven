import { assertCompactProblematicSummary } from '../helpers/problematicPayloadEvidence.js';
import { queueMusicBrainzLookup, seedMusicBrainzCorrections } from '../helpers/musicbrainzCorrectionsFixture.js';
import { expect, test } from '../support/performanceFixtures.js';
import { startClock, stopClock } from '../helpers/clockScope.js';
import { setProblematicCompleteListHeld } from '../helpers/coverLookupProviderHelpers.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { queryPersistedAlbumIdentity } from '../helpers/postgresAlbumIdentityHelpers.js';
import {
  framesWhere,
  recordProblematicRequests,
  startProblematicFrameRecorder,
} from '../helpers/problematicFrameRecorder.js';
import {
  chooseProblematicSearchWords,
  chooseWordAcrossSubset,
  rowsShowingWord,
} from '../helpers/problematicSearchTokens.js';

import {
  expectPostgresLibraryBrowseTelemetry,
  evaluateTimingBudget,
  expectTimingBudgetOutcome,
  formatTimingBudgetOutcome,
  measureProblematicFilesSettingsOpenWithNetworkEvidence,
  measureUtilityTabSwitch,
  partitionProblematicFilesRuntimeLogs,
  performanceTimingBudget,
  readCompletedResponseDurationMs,
  slowestTimingOutcome,
  summarizeProblematicFilesDiagnostics,
} from '../helpers/index.js';
import { performanceTestTimeout } from '../helpers/performanceTestTimeout.js';

const CASE_ID = 'FTC-UTIL-PROBLEMS-010';
const READY_BUDGET = Object.freeze(performanceTimingBudget('problematic-files-focused.readyMs'));
const READY_TARGET_MS = READY_BUDGET.targetMaximum;
const READY_GRACE_MS = READY_BUDGET.graceMs;
// The Edits Queue is usable (its kinds and their first changes on screen) within its own target, cold and warm.
const EDITS_QUEUE_BUDGET = Object.freeze(performanceTimingBudget('problematic-files-focused.editsQueueUsableMs'));
const SUMMARY_PATHNAME = '/utilities/problematic-files';
const DETAIL_PATHNAME = '/utilities/problematic-files/detail';
const PROBLEMATIC_PATHS = Object.freeze({ summaryPathname: SUMMARY_PATHNAME, detailPathname: DETAIL_PATHNAME });
// The owner's own no-match search (BUGFIX-13), the list's page size and the generated library's row count.
const NOTHING_WORD = 'attt';
const PAGE_SIZE = 50;
const LIBRARY_ROWS = 706;
const QUIET_MS = 2000;
const SEARCH_BUDGET = Object.freeze(performanceTimingBudget('problematic-files-focused.searchReadyMs'));
const REENTER_BUDGET = Object.freeze(performanceTimingBudget(
  'problematic-files-focused.cachedReenterMs',
));
// Album-level problems have no track to name; every other type names its tracks and their values (BUGFIX-30).
const ALBUM_LEVEL_TYPES = new Set(['Missing cover art', 'Album not found']);
const CORRECTION_PAGES_PATHNAME = '/api/musicbrainz/corrections/albums';
const DATA_CORRECTION_LABEL = 'Data Correction Needed';
// A full library's measured scale under compare rules version 12: about 14,500 albums hold stored MusicBrainz
// data corrections, about 3,900 of them waiting for review (the albums the label lists), in about 91,000 rows.
const CORRECTION_ALBUMS = 14500;
// The synthetic albums waiting for review; each listed fixture album may wait too.
const WAITING_SYNTHETIC_ALBUMS = 3870;
const LISTED_FIXTURE_ALBUMS = 300;

test.describe(`${CASE_ID} production-path utility problematic-files UI`, () => {
  // The fixture library has no missing album, so the Missing Albums step owns one.
  let missingAlbumFixture = null;
  test.afterEach(async ({ context, managedAppLifecycle }) => {
    const fixture = missingAlbumFixture;
    missingAlbumFixture = null;
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle });
  });


  test('Problematic Files renders populated Postgres summary and automatic detail', async ({
    context,
    galleryActions,
    managedAppLifecycle,
    page,
    problematicFilesFocusedLocalReport,
    settingsModalAppBarActions,
    stepLogger,
    testArtifacts,
    utilityProblematicFilesActions,
  }) => {
    expect(process.env.PLAYWRIGHT_ISOLATED_LIBRARY_APP).toBe('1');
    expect(process.env.ALBUM_HAVEN_PERSISTENCE_LIBRARY_BROWSE).toBe('postgres');

    await stepLogger.step('Open the isolated production app root', async () => {
      await galleryActions.goto('/');
      await utilityProblematicFilesActions.waitForIndexReady();
    });

    const networkEvidence = await stepLogger.step('Open Settings and wait for Problematic Files automatic detail', async () => (
      measureProblematicFilesSettingsOpenWithNetworkEvidence(
        page,
        settingsModalAppBarActions,
        utilityProblematicFilesActions,
        {
          timeout: 120000,
          summaryPathname: SUMMARY_PATHNAME,
          detailPathname: DETAIL_PATHNAME,
          onFirstVisible: (elapsed) => problematicFilesFocusedLocalReport.recordTextCheckpoint({
            key: 'problematic-files-first-visible-observed',
            label: 'Problematic Files first visible populated detail (diagnostic)',
            valueText: `${elapsed} ms from the Settings click boundary`,
          }),
        },
      )
    ));
    const {
      coverPreemptionWindow,
      detailRequestCount,
      readyMs,
      firstVisibleMs,
      summaryResponse,
      viewPreemptionWindow,
    } = networkEvidence;
    expect(summaryResponse.ok()).toBe(true);
    const summary = await summaryResponse.json();
    assertCompactProblematicSummary(summary);
    // The list is paged (BUGFIX-14): opening reads its first page and never the complete list.
    expect(networkEvidence.summaryRequestCount, 'One first page only').toBe(1);
    const firstSummary = summary.items[0];
    const detail = summary.initial_detail;
    let readinessOutcome;
    let detailReadinessOutcome;
    let missingAlbumReadinessOutcome;

    await stepLogger.step('Verify populated list, automatic detail, telemetry, layout, and timing ceiling', async () => {
      expectPostgresLibraryBrowseTelemetry(summary);
      expectPostgresLibraryBrowseTelemetry(detail);
      expect(summary.items).toHaveLength(summary.count);
      expect(summary.items.length).toBeGreaterThanOrEqual(2);
      expect(firstSummary.key).toBe(detail.key);
      expect(firstSummary.detail_loaded).toBe(false);
      expect(firstSummary.track_problem_rows).toBeUndefined();
      expect(firstSummary.repair_preview_rows).toBeUndefined();
      expect(firstSummary.problematic_track_paths).toBeUndefined();
      expect(detail.detail_loaded).toBe(true);
      expect(detailRequestCount).toBe(0);
      await utilityProblematicFilesActions.expectCoreLayoutVisible({ requirePopulated: true });
      const activeItem = await utilityProblematicFilesActions.readActiveListItem();
      const detailSummary = await utilityProblematicFilesActions.readSelectedDetailSummary();
      expect(detail.key).toBe(activeItem.key);
      expect(detail.name).toBe(detailSummary.title);
      expect(activeItem.title).toBe(detailSummary.title);
      expect(activeItem.meta).toBe([detailSummary.artist, detail.year].filter(Boolean).join(' · '));
      readinessOutcome = evaluateTimingBudget(readyMs, READY_BUDGET);
      expect(await utilityProblematicFilesActions.readErrorToastCount()).toBe(0);
    });

    await stepLogger.step('Measure a newly selected populated detail independently', async () => {
      const detailLoads = await utilityProblematicFilesActions.startDetailLoadObservation();
      const startedAt = startClock();
      const selected = await utilityProblematicFilesActions.selectListItemByIndex(1);
      const selectedDetail = await utilityProblematicFilesActions.readSelectedDetailSummary();
      detailReadinessOutcome = evaluateTimingBudget(performance.now() - startedAt, READY_BUDGET);
      await stopClock();
      // Owner: one click loads and shows its album's detail once, and it stays (no second load or render
      // when later list pages arrive).
      const { detailRequests, detailContentRenders } = await detailLoads.finish();
      expect(detailRequests).toEqual([selected.key]);
      expect(detailContentRenders).toBe(1);
      expect((await utilityProblematicFilesActions.readSelectedDetailSummary()).title).toBe(selectedDetail.title);
      expect(selectedDetail.title, 'The selected PF detail must render its album title.').not.toBe('');
      expect(selectedDetail.artist, 'The selected PF detail must render its artist.').not.toBe('');
      expect(selectedDetail.problemReasons.length, 'The selected PF detail must render its problems.').toBeGreaterThan(0);
    });

    await stepLogger.step('Measure Missing Albums and keep its selected row stable', async () => {
      // Create a uniquely named album, let the watcher index it, then remove its folder so the
      // library keeps it as an explicit missing album. Timing starts only once it is listed.
      const token = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
      missingAlbumFixture = await createWatchedAlbumFixture({
        artist: `PF Missing Artist ${token}`,
        album: `PF Missing Album ${token}`,
        year: 2003,
        trackTitles: ['PF Missing First', 'PF Missing Second'],
        ownedDirectoryName: 'problematic-files-missing-album',
        context,
        managedAppLifecycle,
      });
      const ownedAlbumReasons = async () => {
        const response = await authenticatedPageGet(
          page,
          `/utilities/problematic-files?q=${encodeURIComponent(`PF Missing Album ${token}`)}&limit=50`,
        );
        const payload = await response.json();
        return (payload.items || []).flatMap((item) => item.problem_reasons || []);
      };
      const ownedMissingAlbumCount = async () => (await ownedAlbumReasons())
        .filter((reason) => reason === 'Album not found').length;
      // The watcher must persist the album before its folder is removed.
      await expect.poll(async () => {
        const identity = await queryPersistedAlbumIdentity({
          artist: `PF Missing Artist ${token}`, album: `PF Missing Album ${token}`, year: 2003,
        });
        return identity.track_counts;
      }, {
        message: 'The watcher must index the owned album before it is removed.',
        timeout: 90000,
        intervals: [500, 1000, 2000],
      }).toEqual([2]);
      // Two more albums of the same artist, so the Album not found list has rows below the first (PERF-MISSING-ALBUMS).
      for (const suffix of ['B', 'C']) {
        await missingAlbumFixture.createSiblingAlbum({
          album: `PF Missing Album ${token} ${suffix}`, year: 2003, trackTitles: [`PF Missing ${suffix}`],
        });
        await expect.poll(async () => (await queryPersistedAlbumIdentity({
          artist: `PF Missing Artist ${token}`, album: `PF Missing Album ${token} ${suffix}`, year: 2003,
        })).track_counts, { timeout: 90000, intervals: [500, 1000, 2000] }).toEqual([1]);
      }
      // What the list asked for and was answered from here on, for a failure to explain itself.
      const listing = utilityProblematicFilesActions.startListingObservation(`PF Missing Album ${token}`);
      // Main Library albums: only New Arrivals removes an untouched deleted album by itself
      // (owner rule 2026-11-08, corrected 2026-11-18), so these stay listed as "Album not found".
      missingAlbumFixture.deleteArtistFolder();
      await expect.poll(async () => ownedAlbumReasons(), {
        message: 'The server must report the removed owned album as Album not found.',
        timeout: 120000,
        intervals: [500, 1000, 2000],
      }).toContain('Album not found');
      await expect.poll(ownedMissingAlbumCount, {
        message: 'The server must report all three removed owned albums as Album not found.',
        timeout: 120000,
        intervals: [500, 1000, 2000],
      }).toBe(3);
      await expect.poll(async () => utilityProblematicFilesActions.readProblemFilterValues(), {
        message: 'The removed owned album must be listed as Album not found.',
        timeout: 120000,
        intervals: [500, 1000, 2000],
      }).toContain('Album not found');
      const startedAt = startClock();
      await utilityProblematicFilesActions.applySingleProblemFilter('Album not found');
      try {
        await expect(utilityProblematicFilesActions.utilityProblematicFilesTab.sidebarListItems.first()).toBeVisible();
      } catch (error) {
        error.message += `\nProblematic Files listing since the folder was removed: ${JSON.stringify(await listing.read(), null, 2)}`;
        throw error;
      } finally {
        listing.stop();
      }
      const missingSelection = await utilityProblematicFilesActions.selectListItemByIndex(0);
      const missingDetail = await utilityProblematicFilesActions.readSelectedDetailSummary();
      missingAlbumReadinessOutcome = evaluateTimingBudget(performance.now() - startedAt, READY_BUDGET);
      await stopClock();
      expect(missingDetail.problemReasons).toContain('Album not found');

      const activeBefore = await utilityProblematicFilesActions.readActiveListItem();
      expect(activeBefore.key).toBe(missingSelection.key);
      expect(activeBefore.title).toBe(missingDetail.title);
      await utilityProblematicFilesActions.utilityProblematicFilesTab.searchSection.problemFilterButton.click();
      await expect(utilityProblematicFilesActions.utilityProblematicFilesTab.searchSection.problemFilterMenu).toBeVisible();
      await utilityProblematicFilesActions.utilityProblematicFilesTab.searchSection.problemFilterButton.click();
      await expect(utilityProblematicFilesActions.utilityProblematicFilesTab.searchSection.problemFilterMenu).toBeHidden();
      expect(await utilityProblematicFilesActions.readActiveListItem()).toEqual(activeBefore);
      expect(
        (await utilityProblematicFilesActions.readVisibleListItems()).some((item) => item.key === activeBefore.key),
        'The selected missing-album row must remain in the list after its detail opens.',
      ).toBe(true);

      // PERF-MISSING-ALBUMS (owner, 11-11): the second row clicked stays selected and listed through a refresh
      // of the open list, never jumping to the first. MISSING-ALBUM-REMOVE-RIGHTMOST: Remove from library last.
      const secondMissing = await utilityProblematicFilesActions.selectListItemByIndex(1);
      expect((await utilityProblematicFilesActions.readSelectedDetailSummary()).problemReasons).toContain('Album not found');
      const missingActions = await utilityProblematicFilesActions.readMissingAlbumActions();
      expect(missingActions.map((action) => action.label)).toEqual(['Re-scan', 'Keep as missing', 'Remove from library']);
      expect(Math.max(...missingActions.map((action) => action.right))).toBe(missingActions.at(-1).right);
      const frames = await startProblematicFrameRecorder(utilityProblematicFilesActions.utilityProblematicFilesTab);
      const refreshed = page.waitForResponse((response) => {
        const params = new URL(response.url()).searchParams;
        return new URL(response.url()).pathname === SUMMARY_PATHNAME && params.has('limit')
          && !params.has('cursor') && !params.has('artists');
      }, { timeout: 120000 });
      // A new album makes the watcher publish, and the open list refreshes.
      await missingAlbumFixture.createSiblingAlbum({
        album: `PF Missing Album ${token} Refresh`, year: 2003, trackTitles: ['PF Missing Refresh'],
      });
      await refreshed;
      await utilityProblematicFilesActions.waitForServerQueryAnswered();
      const refreshFrames = await frames.finish();
      expect(framesWhere(refreshFrames, (frame) => frame.activeKey !== secondMissing.key
        || !frame.keys.includes(secondMissing.key)), 'the clicked row stays selected and listed').toEqual([]);
      await utilityProblematicFilesActions.clearProblemFilter('Album not found');
    });

    await problematicFilesFocusedLocalReport.recordTimingCheckpoint({
      key: 'problematic-files-focused-api',
      label: 'Problematic Files tab ready',
      timingMs: readyMs,
      details: {
        phase: 'focused_utility_problematic_files',
        firstVisibleMs,
        problematicItemCount: summary.items.length,
        firstSummaryDetailLoaded: firstSummary.detail_loaded,
        initialDetailKey: detail.key,
        detailRequestCount,
        readyTargetMs: READY_TARGET_MS,
        readyGraceMs: READY_GRACE_MS,
        readyHardCeilingMs: READY_TARGET_MS + READY_GRACE_MS,
        readinessGraceUsed: readinessOutcome.graceUsed,
        readinessPerformanceStatus: readinessOutcome.status,
        persistenceBackend: summary.persistence_backend,
        persistenceSeam: summary.persistence_seam,
        viewDataSource: summary.view_data_source,
      },
    });
    problematicFilesFocusedLocalReport.recordTextCheckpoint({
      key: 'problematic-files-first-visible',
      label: 'Problematic Files first visible populated detail (diagnostic)',
      valueText: `${firstVisibleMs} ms from the same Settings click boundary; full readiness ${readyMs} ms`,
    });
    problematicFilesFocusedLocalReport.recordTextCheckpoint({
      key: 'problematic-files-focused-readiness-contract',
      label: 'Problematic Files focused readiness contract',
      valueText: formatTimingBudgetOutcome(
        'Problematic Files populated detail readiness',
        readinessOutcome,
      ),
    });
    const loadDiagnostics = await utilityProblematicFilesActions.readLoadDiagnostics();
    problematicFilesFocusedLocalReport.recordTextCheckpoint({
      key: 'problematic-files-load-diagnostics',
      label: 'Problematic Files request, parse, state, and render timings',
      valueText: summarizeProblematicFilesDiagnostics(loadDiagnostics),
    });
    const focusedMetrics = {
      firstVisibleMs,
      boundedResponseMs: await readCompletedResponseDurationMs(summaryResponse),
      summaryRequestCount: networkEvidence.summaryRequestCount,
      loadDiagnostics,
      problematicFilesApiMs: readyMs,
      problematicItemCount: summary.items.length,
      firstSummaryDetailLoaded: firstSummary.detail_loaded,
      initialDetailKey: detail.key,
      detailRequestCount,
      readyTargetMs: READY_TARGET_MS,
      readyGraceMs: READY_GRACE_MS,
      readyHardCeilingMs: READY_TARGET_MS + READY_GRACE_MS,
      readinessGraceUsed: readinessOutcome.graceUsed,
      readinessPerformanceStatus: readinessOutcome.status,
      readinessTargetMet: readinessOutcome.targetMet,
      selectedDetailReadyMs: detailReadinessOutcome.actualMs,
      selectedDetailReadinessPerformanceStatus: detailReadinessOutcome.status,
      missingAlbumReadyMs: missingAlbumReadinessOutcome.actualMs,
      missingAlbumReadinessPerformanceStatus: missingAlbumReadinessOutcome.status,
      persistenceBackend: summary.persistence_backend,
      persistenceSeam: summary.persistence_seam,
      viewDataSource: summary.view_data_source,
    };
    problematicFilesFocusedLocalReport.setMetricsPayload(focusedMetrics);

    await stepLogger.step('Verify runtime failures are clean or authenticated intentional cover cancellations', async () => {
      const runtimePartition = partitionProblematicFilesRuntimeLogs(
        testArtifacts.getRuntimeLogs(),
        coverPreemptionWindow,
        viewPreemptionWindow,
      );
      expect(runtimePartition.unexpectedRuntimeErrors).toEqual([]);
    });
    problematicFilesFocusedLocalReport.setMetricsPayload({
      ...focusedMetrics,
      benchmarkValidation: {
        selectedContract: READY_BUDGET.contractName,
        functionalChecksComplete: true,
        nonTimingChecksComplete: true,
        expectedMetricIds: [READY_BUDGET.metricId],
        results: [{
          key: 'readyMs',
          metricId: READY_BUDGET.metricId,
          contractName: READY_BUDGET.contractName,
          units: 'ms',
          actual: readyMs,
          targetMaximum: READY_BUDGET.targetMaximum,
          graceMs: READY_BUDGET.graceMs,
          hardCeiling: READY_BUDGET.hardCeiling,
          allowedMaximum: READY_BUDGET.hardCeiling,
          performanceStatus: readinessOutcome.status,
          passed: readinessOutcome.passed,
        }],
      },
    });
    // Timing verdicts follow the retained metrics so a hard failure keeps its evidence.
    expectTimingBudgetOutcome(expect, readinessOutcome, 'Problematic Files populated detail readiness');
    expectTimingBudgetOutcome(expect, detailReadinessOutcome, 'Problematic Files selected detail readiness');
    expectTimingBudgetOutcome(expect, missingAlbumReadinessOutcome, 'Problematic Files Missing Albums readiness');
  });

  test('Problematic Files paints its bounded first page before the complete tree and keeps the filter icon stable', async ({
    galleryActions,
    page,
    settingsModalAppBarActions,
    utilityProblematicFilesActions,
  }, testInfo) => {
    expect(process.env.PLAYWRIGHT_ISOLATED_LIBRARY_APP).toBe('1');
    expect(process.env.ALBUM_HAVEN_PERSISTENCE_LIBRARY_BROWSE).toBe('postgres');
    await galleryActions.goto('/');
    await utilityProblematicFilesActions.waitForIndexReady();
    // The earlier test leaves the complete list warm; holding it makes "bounded first" a
    // controlled precondition instead of a race the warm list always wins.
    await setProblematicCompleteListHeld(testInfo, true);

    let completeResponseReceived = false;
    const trackCompleteResponse = (response) => {
      const url = new URL(response.url());
      if (url.pathname === SUMMARY_PATHNAME && !url.searchParams.has('limit')) {
        completeResponseReceived = true;
      }
    };
    page.on('response', trackCompleteResponse);

    try {
      await settingsModalAppBarActions.prepareToOpenSettings();
      const firstPageStartedAt = startClock();
      const boundedResponse = page.waitForResponse((response) => {
        const url = new URL(response.url());
        return url.pathname === SUMMARY_PATHNAME && url.searchParams.has('limit');
      }, { timeout: 120000 });
      const openSettings = settingsModalAppBarActions.openSettings();
      await boundedResponse;
      await utilityProblematicFilesActions.waitForFirstVisible({ timeout: 120000 });
      const firstPageReadiness = evaluateTimingBudget(performance.now() - firstPageStartedAt, READY_BUDGET);
      await stopClock();
      await expect(utilityProblematicFilesActions.utilityProblematicFilesTab.sidebarListItems.first()).toBeVisible();
      expectTimingBudgetOutcome(expect, firstPageReadiness, 'Problematic Files first populated page readiness');
      expect(
        completeResponseReceived,
        'The bounded first page must paint before the complete background tree response arrives.',
      ).toBe(false);

      const filterSection = utilityProblematicFilesActions.utilityProblematicFilesTab.searchSection;
      const earlyFilterButton = filterSection.problemFilterButton;
      const earlyFilterMenu = filterSection.problemFilterMenu;
      await earlyFilterButton.click();
      await expect(earlyFilterMenu).toBeVisible();
      expect(
        completeResponseReceived,
        'The filter must open from bounded metadata before the complete response arrives.',
      ).toBe(false);
      const earlyOptions = filterSection.problemFilterMenuOptions;
      expect(await earlyOptions.count(), 'The bounded response must provide multiple usable filter types.').toBeGreaterThanOrEqual(2);
      const boundedDetail = await utilityProblematicFilesActions.readSelectedDetailSummary();
      const normalizeReason = (reason) => {
        const value = String(reason || '').trim();
        if (value === 'Inconsistent year' || value.startsWith('Year mismatch')) return 'Year mismatch';
        return value.startsWith('Incomplete track order:') ? 'Incomplete track order' : value;
      };
      const boundedReasons = new Set(boundedDetail.problemReasons.map(normalizeReason));
      const earlyOptionValues = await filterSection.readProblemFilterMenuValues();
      const retainedIndex = earlyOptionValues.findIndex((value) => boundedReasons.has(value));
      expect(retainedIndex, 'The bounded selected detail must expose one usable matching filter.').toBeGreaterThanOrEqual(0);
      const secondIndex = retainedIndex === 0 ? 1 : 0;
      const retainedOption = earlyOptions.nth(retainedIndex);
      const secondOption = earlyOptions.nth(secondIndex);
      await retainedOption.click();
      await expect(retainedOption).toHaveAttribute('aria-selected', 'true');
      await expect(earlyFilterMenu).toBeVisible();
      await secondOption.click();
      await expect(secondOption).toHaveAttribute('aria-selected', 'true');
      await expect(earlyFilterMenu).toBeVisible();
      await secondOption.click();
      await expect(secondOption).toHaveAttribute('aria-selected', 'false');
      await expect(retainedOption).toHaveAttribute('aria-selected', 'true');
      await expect(earlyFilterMenu).toBeVisible();
      await earlyFilterButton.click();
      await expect(earlyFilterMenu).toBeHidden();
      const activeBeforeComplete = await utilityProblematicFilesActions.readActiveListItem();
      await setProblematicCompleteListHeld(testInfo, false);

      await openSettings;
      await utilityProblematicFilesActions.waitForReady({ timeout: 120000, requirePopulated: true });
      expect(await utilityProblematicFilesActions.readActiveListItem()).toEqual(activeBeforeComplete);
      expect(
        (await utilityProblematicFilesActions.readVisibleListItems())
          .some((item) => item.key === activeBeforeComplete.key),
        'The bounded selected row must remain visible when complete PF work settles.',
      ).toBe(true);
      await earlyFilterButton.click();
      await expect(earlyFilterMenu).toBeVisible();
      const settledOptions = filterSection.problemFilterMenuOptions;
      const settledOptionValues = await filterSection.readProblemFilterMenuValues();
      expect(settledOptionValues.length).toBeGreaterThanOrEqual(earlyOptionValues.length);
      const settledRetainedIndex = settledOptionValues.indexOf(earlyOptionValues[retainedIndex]);
      expect(settledRetainedIndex).toBeGreaterThanOrEqual(0);
      const settledRetainedOption = settledOptions.nth(settledRetainedIndex);
      await expect(settledRetainedOption).toHaveAttribute('aria-selected', 'true');
      await settledRetainedOption.click();
      await expect(settledRetainedOption).toHaveAttribute('aria-selected', 'false');
      await earlyFilterButton.click();
      await expect(earlyFilterMenu).toBeHidden();

      const filterButton = filterSection.problemFilterButton;
      const filterControl = filterSection.problemFilterControl;
      const filterIcon = filterSection.problemFilterIcon;
      const filterMenu = filterSection.problemFilterMenu;
      const baseline = await filterIcon.boundingBox();
      expect(baseline, 'Expected a measurable Problematic Files filter icon.').toBeTruthy();

      for (let attempt = 0; attempt < 3; attempt += 1) {
        await filterButton.click();
        await expect(filterMenu).toBeVisible();
        const openBox = await filterIcon.boundingBox();
        expect(openBox, 'Expected the filter icon to remain measurable while open.').toBeTruthy();
        for (const property of ['x', 'y', 'width', 'height']) {
          expect(
            Math.abs(openBox[property] - baseline[property]),
            `Opening Filters must not move or resize the SVG ${property}.`,
          ).toBeLessThanOrEqual(0.5);
        }
        await expect(filterButton).toHaveClass(/trigger-anchor-open/);
        await expect(filterControl).not.toHaveClass(/trigger-anchor-open/);
        await expect(filterMenu).toHaveClass(/trigger-anchor-surface/);
        await expect(filterButton).toHaveAttribute('data-trigger-anchor-edge', /^(top|bottom)$/);
        await expect(filterMenu).toHaveAttribute('data-trigger-anchor-edge', /^(top|bottom)$/);
        const edge = await filterButton.getAttribute('data-trigger-anchor-edge');
        expect(edge).toBe(await filterMenu.getAttribute('data-trigger-anchor-edge'));
        const anchorBox = await filterButton.boundingBox();
        const menuBox = await filterMenu.boundingBox();
        expect(anchorBox, 'Expected a measurable open filter anchor.').toBeTruthy();
        expect(menuBox, 'Expected a measurable open filter menu.').toBeTruthy();
        const connectedGap = edge === 'bottom'
          ? Math.abs((menuBox.y + menuBox.height) - anchorBox.y)
          : Math.abs(menuBox.y - (anchorBox.y + anchorBox.height));
        expect(connectedGap, 'The trigger and menu must retain a continuous connected edge.').toBeLessThanOrEqual(2);
        expect(anchorBox.x + anchorBox.width).toBeGreaterThanOrEqual(menuBox.x);
        expect(anchorBox.x).toBeLessThanOrEqual(menuBox.x + menuBox.width);

        await filterButton.click();
        await expect(filterMenu).toBeHidden();
        const closedBox = await filterIcon.boundingBox();
        expect(closedBox, 'Expected the filter icon to remain measurable after closing.').toBeTruthy();
        for (const property of ['x', 'y', 'width', 'height']) {
          expect(
            Math.abs(closedBox[property] - baseline[property]),
            `Closing Filters must restore the SVG ${property} without jitter.`,
          ).toBeLessThanOrEqual(0.5);
        }
      }
    } finally {
      page.off('response', trackCompleteResponse);
      await setProblematicCompleteListHeld(testInfo, false);
    }
  });

  // Owner-approved 2026-11-29 (S5, S-PF-1, P2-PF-1/2, P1-P3, P9, S11): BUGFIX-13/14/25/28/30, UI-013, PERF-5,
  // PF-COLD-FIRST-PAGE, PF-FIRST-PAGE-LATEST, INT-004/005, NEW-PF-SEARCH-PAGES-01, PF-FILTER-CLICK.
  test('FTC-UTIL-PROBLEMS-016 search before the complete list and paging and filters stay complete and bounded and Rules re-entry reloads nothing', async ({
    galleryActions,
    page,
    problematicFilesSearchLocalReport,
    settingsModalAppBarActions,
    stepLogger,
    utilityProblematicFilesActions,
    utilityRulesActions,
    utilityTabBarActions,
  }, testInfo) => {
    test.setTimeout(performanceTestTimeout(900000));
    expect(process.env.PLAYWRIGHT_ISOLATED_LIBRARY_APP).toBe('1');
    const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
    const nothingFound = tab.nothingFoundText;
    const timings = [];
    let inventory = [];
    let words;

    await stepLogger.step('Read the whole list once, by scrolling it, to choose the search words', async () => {
      await galleryActions.goto('/');
      await utilityProblematicFilesActions.waitForIndexReady();
      await settingsModalAppBarActions.openSettings();
      await utilityProblematicFilesActions.waitForReady({ timeout: 120000, requirePopulated: true });
      inventory = await utilityProblematicFilesActions.readCompleteListItems({ timeout: 300000 });
      expect(inventory).toHaveLength(LIBRARY_ROWS);
      words = chooseProblematicSearchWords(inventory, { pageSize: PAGE_SIZE });
      expect(words.offPage, 'a search only rows beyond the first page show').not.toBe('');
      expect(words.manyPages, 'a word more than one page of rows show').not.toBe('');
      expect(rowsShowingWord(inventory, NOTHING_WORD)).toEqual([]);
      await settingsModalAppBarActions.closeSettings();
    });

    await setProblematicCompleteListHeld(testInfo, true);
    try {
      await stepLogger.step('A fresh Problematic Files opens on its first page alone', async () => {
        await galleryActions.goto('/');
        const requests = recordProblematicRequests(page, PROBLEMATIC_PATHS);
        await settingsModalAppBarActions.openSettings();
        await utilityProblematicFilesActions.waitForReady({ timeout: 120000, requirePopulated: true });
        // Artist rows page on their own (artists=true). The album list asks for its first page once; the pages it
        // reads ahead of the user follow that page's cursor, only as far as the list's own read-ahead extent
        // (the first page that passes it is the last), and never the complete list.
        const albumPages = requests.stop().summary.filter((url) => !url.searchParams.has('artists'));
        const readAheadExtent = await tab.readListReadAheadExtent();
        expect(albumPages.map((url) => url.searchParams.get('limit')), 'pages only, never the complete list')
          .toEqual(albumPages.map(() => String(PAGE_SIZE)));
        expect(albumPages.map((url) => url.searchParams.has('cursor')), 'one first page, then cursor pages')
          .toEqual(albumPages.map((_url, index) => index > 0));
        expect(albumPages.length - 1, 'read-ahead pages stop at the read-ahead extent')
          .toBeLessThanOrEqual(Math.floor(readAheadExtent / PAGE_SIZE));
        expect(albumPages.length * PAGE_SIZE, 'the rows asked for on open stay below the whole list')
          .toBeLessThan(LIBRARY_ROWS);
      });

      let offPageResults = [];
      await stepLogger.step('An off-page word shows all its albums at once, never a part and never "Nothing found"', async () => {
        const expected = rowsShowingWord(inventory, words.offPage).map((item) => item.key);
        const frames = await startProblematicFrameRecorder(tab);
        const startedAt = startClock();
        await utilityProblematicFilesActions.search(words.offPage);
        await utilityProblematicFilesActions.waitForSearchResults(words.offPage);
        timings.push(['cold off-page search', evaluateTimingBudget(performance.now() - startedAt, SEARCH_BUDGET)]);
        await stopClock();
        offPageResults = (await utilityProblematicFilesActions.readVisibleListItems()).map((item) => item.key);
        const recorded = (await frames.finish()).filter((frame) => frame.search === words.offPage);
        expect(offPageResults).toEqual(expect.arrayContaining(expected));
        const settled = offPageResults.join('\n');
        const resultSet = new Set(offPageResults);
        expect(framesWhere(recorded, (frame) => frame.listEmpty.includes(nothingFound)),
          'never "Nothing found" while it searches').toEqual([]);
        expect(framesWhere(recorded, (frame) => frame.keys.length > 0 && frame.keys.length < resultSet.size
          && frame.keys.every((key) => resultSet.has(key))), 'never a part of the matches first').toEqual([]);
        const firstFull = recorded.findIndex((frame) => frame.keys.join('\n') === settled);
        expect(firstFull).toBeGreaterThanOrEqual(0);
        expect(framesWhere(recorded.slice(firstFull), (frame) => frame.keys.join('\n') !== settled),
          'the matches stay as first shown').toEqual([]);
      });

      await stepLogger.step('The same search again shows the same albums, fast', async () => {
        await utilityProblematicFilesActions.clearSearch();
        const startedAt = startClock();
        await utilityProblematicFilesActions.search(words.offPage);
        await utilityProblematicFilesActions.waitForSearchResults(words.offPage);
        timings.push(['repeat off-page search', evaluateTimingBudget(performance.now() - startedAt, SEARCH_BUDGET)]);
        await stopClock();
        expect((await utilityProblematicFilesActions.readVisibleListItems()).map((item) => item.key)).toEqual(offPageResults);
      });

      await stepLogger.step('"attt" says "Nothing found." and stops asking', async () => {
        const frames = await startProblematicFrameRecorder(tab);
        const startedAt = startClock();
        await utilityProblematicFilesActions.search(NOTHING_WORD);
        await utilityProblematicFilesActions.waitForNoSearchResults(NOTHING_WORD);
        timings.push(['no-match search', evaluateTimingBudget(performance.now() - startedAt, SEARCH_BUDGET)]);
        await stopClock();
        const quiet = recordProblematicRequests(page, PROBLEMATIC_PATHS);
        await page.waitForTimeout(QUIET_MS);
        const { summary, detail } = quiet.stop();
        expect([...summary, ...detail].map(String), 'no request after the answer').toEqual([]);
        await expect(tab.listEmptyState).toHaveText(nothingFound);
        const recorded = (await frames.finish()).filter((frame) => frame.search === NOTHING_WORD);
        const answeredAt = recorded.findIndex((frame) => frame.listEmpty.includes(nothingFound));
        expect(answeredAt).toBeGreaterThanOrEqual(0);
        expect(framesWhere(recorded.slice(answeredAt), (frame) => frame.keys.length > 0
          || frame.listEmpty.join() !== nothingFound), 'the answer stays "Nothing found."').toEqual([]);
      });

      await stepLogger.step('Clearing returns to the paged list and scrolling loads page after page ahead of the user', async () => {
        const requests = recordProblematicRequests(page, PROBLEMATIC_PATHS);
        await utilityProblematicFilesActions.clearSearch();
        // The list has already read ahead of its first page (as far as its read-ahead extent): the scroll crosses
        // three more page boundaries at normal speed, then three more fast.
        const loaded = await utilityProblematicFilesActions.readVisibleResultCount();
        const frames = await startProblematicFrameRecorder(tab);
        await utilityProblematicFilesActions.wheelListUntilRowCount(Math.min(LIBRARY_ROWS, loaded + PAGE_SIZE * 3), { speed: 'normal' });
        await utilityProblematicFilesActions.wheelListUntilRowCount(Math.min(LIBRARY_ROWS, loaded + PAGE_SIZE * 6), { speed: 'fast' });
        const recorded = await frames.finish();
        const { summary, summaryResponses } = requests.stop();
        expect(summary.filter((url) => !url.searchParams.has('limit')).map(String), 'never the complete list').toEqual([]);
        expect(framesWhere(recorded, (frame) => new Set(frame.keys).size !== frame.keys.length), 'no row twice')
          .toEqual([]);
        expect(framesWhere(recorded, (frame) => frame.atEnd && frame.keys.length > 0
          && Number(frame.count) < LIBRARY_ROWS && !frame.footer), 'the list end always says more is coming').toEqual([]);
        expect(recorded.filter((frame, index) => index > 0 && frame.scrollTop < recorded[index - 1].scrollTop - 1)
          .map((frame) => frame.scrollTop), 'a new page never moves the list back').toEqual([]);
        const pages = summaryResponses.filter((response) => {
          const params = new URL(response.url()).searchParams;
          return params.has('cursor') && !params.has('q') && !params.has('artists');
        });
        expect(pages.length).toBeGreaterThanOrEqual(3);
        timings.push(['third page fetched while scrolling', evaluateTimingBudget(await readCompletedResponseDurationMs(pages[2]), READY_BUDGET)]);
      });

      await stepLogger.step('Rules to Problematic Files never shows a Rules frame and reloads nothing', async () => {
        const selected = await utilityProblematicFilesActions.selectListItemByIndex(0);
        const detailTitle = (await utilityProblematicFilesActions.readSelectedDetailSummary()).title;
        for (let round = 1; round <= 3; round += 1) {
          await utilityTabBarActions.openTab('rules');
          await utilityRulesActions.waitForReady({ timeout: 120000 });
          const requests = recordProblematicRequests(page, PROBLEMATIC_PATHS);
          const frames = await startProblematicFrameRecorder(tab);
          const enterMs = await measureUtilityTabSwitch(
            'problematic-files',
            utilityTabBarActions,
            (options) => utilityProblematicFilesActions.waitForReady(options),
          );
          timings.push([`Rules to Problematic Files ${round}`, evaluateTimingBudget(enterMs, REENTER_BUDGET)]);
          const recorded = (await frames.finish()).filter((frame) => frame.tab === 'problematic-files');
          const { summary, detail } = requests.stop();
          expect([...summary, ...detail].map(String), 'the loaded list and detail are reused').toEqual([]);
          expect(framesWhere(recorded, (frame) => frame.ruleRows > 0
            || (frame.keys.length === 0 && !frame.listEmpty.some((text) => text.startsWith('Loading')))),
          'every Problematic Files frame shows its own list or its loading state').toEqual([]);
          expect((await utilityProblematicFilesActions.readActiveListItem()).key).toBe(selected.key);
          expect((await utilityProblematicFilesActions.readSelectedDetailSummary()).title).toBe(detailTitle);
        }
      });

      await stepLogger.step('Two filters ticked while pages load answer each click by the next frame and hold through a search', async () => {
        const [first, second] = ['Missing year', 'Missing track number'];
        const frames = await startProblematicFrameRecorder(tab);
        await utilityProblematicFilesActions.clickProblemFilterOption(first);
        await utilityProblematicFilesActions.clickProblemFilterOption(second);
        await utilityProblematicFilesActions.waitForServerQueryAnswered();
        await utilityProblematicFilesActions.closeProblemFilterMenu();
        const recorded = await frames.finish();
        for (const value of [first, second]) {
          const shownAt = recorded.findIndex((frame) => frame.filters.includes(value));
          const clickedAt = recorded.slice(0, shownAt).map((frame) => frame.source).lastIndexOf('click');
          expect(clickedAt, `${value} was clicked`).toBeGreaterThanOrEqual(0);
          expect(recorded.slice(clickedAt + 1, shownAt).filter((frame) => frame.source === 'frame'),
            `${value} is ticked by the next frame`).toEqual([]);
        }
        expect(framesWhere(recorded, (frame) => frame.listEmpty.includes(nothingFound)),
          'a filter never shows an empty list while pages load').toEqual([]);
        const filtered = (await utilityProblematicFilesActions.readCompleteListItems({ timeout: 300000 }))
          .map((item) => item.key);
        const filteredSet = new Set(filtered);
        const word = chooseWordAcrossSubset(inventory, filtered);
        expect(word, 'a word rows inside and outside the filters show').not.toBe('');
        await utilityProblematicFilesActions.search(word);
        await utilityProblematicFilesActions.waitForSearchResults(word);
        expect((await utilityProblematicFilesActions.readSelectedProblemFilters()).sort()).toEqual([first, second].sort());
        expect(await utilityProblematicFilesActions.readFilterButtonLabel()).toBe('Filters (2)');
        const searched = (await utilityProblematicFilesActions.readCompleteListItems({ timeout: 120000 }))
          .map((item) => item.key);
        expect(searched.filter((key) => !filteredSet.has(key)), 'the search keeps to the filters').toEqual([]);
        expect(searched).toEqual(expect.arrayContaining(rowsShowingWord(
          inventory.filter((item) => filteredSet.has(item.key)), word,
        ).map((item) => item.key)));
        await utilityProblematicFilesActions.clearSearch();
        expect((await utilityProblematicFilesActions.readCompleteListItems({ timeout: 300000 })).map((item) => item.key))
          .toEqual(filtered);

        // PF-FILTER-CLICK: opening an entry under the filters reloads nothing and leaves the list as it is.
        const listBefore = (await utilityProblematicFilesActions.readVisibleListItems()).map((item) => item.key);
        const requests = recordProblematicRequests(page, PROBLEMATIC_PATHS);
        const clickFrames = await startProblematicFrameRecorder(tab);
        await utilityProblematicFilesActions.selectListItemByIndex(1);
        const clickRecorded = await clickFrames.finish();
        expect(requests.stop().summary.map(String), 'no list request on the click').toEqual([]);
        expect(framesWhere(clickRecorded, (frame) => frame.keys.join('\n') !== listBefore.join('\n')),
          'the list never changes').toEqual([]);
        await utilityProblematicFilesActions.clearProblemFilter(first);
        await utilityProblematicFilesActions.clearProblemFilter(second);
      });

      await stepLogger.step('A word more than one page of albums show lists all of them as the list scrolls', async () => {
        const expected = rowsShowingWord(inventory, words.manyPages).map((item) => item.key);
        const startedAt = startClock();
        await utilityProblematicFilesActions.search(words.manyPages);
        await utilityProblematicFilesActions.waitForSearchResults(words.manyPages);
        timings.push(['many-page search', evaluateTimingBudget(performance.now() - startedAt, SEARCH_BUDGET)]);
        await stopClock();
        expect(await utilityProblematicFilesActions.scrollListToEnd({ timeout: 120000 })).toBeGreaterThan(PAGE_SIZE);
        const results = (await utilityProblematicFilesActions.readCompleteListItems({ timeout: 300000 }))
          .map((item) => item.key);
        expect(results).toEqual(expect.arrayContaining(expected));
        await utilityProblematicFilesActions.scrollListToEnd({ timeout: 120000 });
        const visible = await utilityProblematicFilesActions.readVisibleListItems();
        expect(visible.at(-1).key, 'the last match is shown').toBe(results.at(-1));
        await utilityProblematicFilesActions.clearSearch();
      });

      await stepLogger.step('Every problem type names its tracks and their values in the open entry', async () => {
        for (const problemType of await utilityProblematicFilesActions.readProblemFilterValues()) {
          await utilityProblematicFilesActions.applySingleProblemFilter(problemType);
          await utilityProblematicFilesActions.selectListItemByIndex(0);
          const detail = await utilityProblematicFilesActions.readSelectedDetailSummary();
          const table = await utilityProblematicFilesActions.readDetectedTrackTable();
          const rows = table.rows.filter((row) => row.reasons.some((reason) => (
            reason === problemType || reason.startsWith(`${problemType}:`))));
          if (ALBUM_LEVEL_TYPES.has(problemType)) {
            expect(detail.problemReasons, `${detail.title}: ${problemType}`).toContain(problemType);
          } else {
            expect(rows.length, `${detail.title} names the tracks with ${problemType}`).toBeGreaterThan(0);
            expect(rows.filter((row) => !row.label || !row.values),
              `${detail.title}: every ${problemType} track shows its value`).toEqual([]);
            expect(table.headers).toEqual(['Track / file', 'Problems', 'Current Value -> Suggested Value']);
          }
          await utilityProblematicFilesActions.clearProblemFilter(problemType);
        }
      });
    } finally {
      await setProblematicCompleteListHeld(testInfo, false);
    }
    // One row a measure, its slowest value, retained before the verdicts so a hard failure keeps its evidence.
    const slowestSearch = slowestTimingOutcome(timings, SEARCH_BUDGET);
    const slowestReenter = slowestTimingOutcome(timings, REENTER_BUDGET);
    problematicFilesSearchLocalReport.setMetricsPayload({
      slowestSearchMs: slowestSearch.actualMs, slowestReenterMs: slowestReenter.actualMs,
    });
    problematicFilesSearchLocalReport.recordTerminalTimingOutcome(SEARCH_BUDGET.metricId, 'searchReadyMs', slowestSearch);
    problematicFilesSearchLocalReport.recordTerminalTimingOutcome(REENTER_BUDGET.metricId, 'cachedReenterMs', slowestReenter);
    problematicFilesSearchLocalReport.recordContractCompletion();
    for (const [label, outcome] of timings) expectTimingBudgetOutcome(expect, outcome, `Problematic Files ${label}`);
  });


  // MusicBrainz Delivery 2, S4: the same readiness budget with about 10,800 stored data
  // corrections. The first open after seeding is "cold" for the corrections (stored counts are
  // read on every request, never cached); the reload that follows is warm.
  // Only listed albums carry the label in the list response; correction-only albums arrive in
  // pages when the filter is chosen.
  test('Problematic Files and the Edits Queue stay ready with 64,000 stored MusicBrainz data corrections', async ({
    galleryActions,
    page,
    problematicFilesFocusedLocalReport,
    settingsModalAppBarActions,
    stepLogger,
    utilityEditsQueueActions,
    utilityProblematicFilesActions,
    utilityTabBarActions,
  }) => {
    expect(process.env.PLAYWRIGHT_ISOLATED_LIBRARY_APP).toBe('1');
    const seeded = await stepLogger.step('Store a full library\'s synthetic data corrections in the isolated database', async () => (
      seedMusicBrainzCorrections({
        listedAlbums: LISTED_FIXTURE_ALBUMS, syntheticAlbums: CORRECTION_ALBUMS - LISTED_FIXTURE_ALBUMS,
      })
    ));
    expect(seeded.albums, 'about 3,900 albums wait for review').toBeGreaterThanOrEqual(WAITING_SYNTHETIC_ALBUMS);
    expect(seeded.albums).toBeLessThanOrEqual(WAITING_SYNTHETIC_ALBUMS + LISTED_FIXTURE_ALBUMS);
    expect(seeded.fixtureAlbums, 'listed fixture albums wait for review too').toBeGreaterThan(0);
    expect(seeded.correctedAlbums, 'about 14,500 albums hold corrections').toBeGreaterThan(14000);
    expect(seeded.appliedAlbums, 'about 11,000 albums have applied rows').toBeGreaterThan(11000);
    expect(seeded.rows, 'about 91,000 stored rows, as in a full library').toBeGreaterThan(88000);
    expect(seeded.waitingRows, 'about 16,000 rows wait for review').toBeGreaterThan(15500);

    const open = async (label) => {
      await galleryActions.goto('/');
      await utilityProblematicFilesActions.waitForIndexReady();
      return stepLogger.step(label, async () => measureProblematicFilesSettingsOpenWithNetworkEvidence(
        page, settingsModalAppBarActions, utilityProblematicFilesActions,
        { timeout: 120000, summaryPathname: SUMMARY_PATHNAME, detailPathname: DETAIL_PATHNAME },
      ));
    };
    const cold = await open('Open Problematic Files cold, with stored corrections');
    // The list now opens on its first page (main's paged Problematic Files); that response carries the counts.
    const complete = await cold.summaryResponse.json();
    const completeBytes = (await cold.summaryResponse.body()).length;
    assertCompactProblematicSummary(complete);
    // The owner's first page counts the albums waiting for review, as stored.
    expect(complete.musicbrainz_correction_album_count).toBe(seeded.albums);
    expect(complete.items.some((item) => item.entity_kind === 'musicbrainz_correction'),
      'correction-only albums never travel in the list response').toBe(false);
    expect(complete.items.some((item) => (item.problem_reasons || []).includes(DATA_CORRECTION_LABEL)),
      'listed albums carry the label').toBe(true);
    await utilityProblematicFilesActions.expectCoreLayoutVisible({ requirePopulated: true });
    const coldOutcome = evaluateTimingBudget(cold.readyMs, READY_BUDGET);

    const warm = await open('Reload and open Problematic Files warm');
    const warmOutcome = evaluateTimingBudget(warm.readyMs, READY_BUDGET);

    const pageRequests = [];
    page.on('request', (request) => {
      if (new URL(request.url()).pathname === CORRECTION_PAGES_PATHNAME) pageRequests.push(request.url());
    });
    const filterMs = await stepLogger.step('Choose Data Correction Needed until page 1 is visible', async () => {
      const startedAt = startClock();
      await utilityProblematicFilesActions.applySingleProblemFilter(DATA_CORRECTION_LABEL);
      await utilityProblematicFilesActions.waitForMusicBrainzCorrectionRows();
      const elapsedMs = performance.now() - startedAt;
      await stopClock();
      return elapsedMs;
    });
    const filterOutcome = evaluateTimingBudget(filterMs, READY_BUDGET);

    // Settings → Edits Queue → Data Correction: one read brings the kinds with each open kind's first page.
    // Each MusicBrainz request's server time is kept as evidence for where the time goes.
    const editsQueueRequests = [];
    page.on('requestfinished', (request) => {
      const { pathname, search } = new URL(request.url());
      if (!pathname.startsWith('/api/musicbrainz/')) return;
      const timing = request.timing();
      editsQueueRequests.push(`${pathname}${search} ${Math.round(timing.responseEnd - timing.requestStart)} ms`);
    });
    const openEditsQueue = async (label) => stepLogger.step(label, async () => {
      const startedAt = startClock();
      await utilityTabBarActions.openTab('edits-queue');
      await utilityEditsQueueActions.waitForUsable('case');
      const elapsedMs = performance.now() - startedAt;
      await stopClock();
      return elapsedMs;
    });
    const editsQueueMs = await openEditsQueue('Open the Edits Queue cold until its kinds and first changes are on screen');
    const editsQueueOutcome = evaluateTimingBudget(editsQueueMs, EDITS_QUEUE_BUDGET);
    const editsQueueReads = editsQueueRequests.filter((line) => line.startsWith('/api/musicbrainz/corrections/edits?'));
    expect(editsQueueReads, 'the queue opens in one read').toHaveLength(1);
    const filled = await stepLogger.step('Every open kind lists its first changes filled in, only near the screen mounted', async () => (
      utilityEditsQueueActions.expectOpenKindsFilledIn({ maxMounted: 200 })
    ));
    await utilityTabBarActions.openTab('problematic-files');
    const editsQueueWarmMs = await openEditsQueue('Open the Edits Queue again, warm, until its first changes are on screen');
    const editsQueueWarmOutcome = evaluateTimingBudget(editsQueueWarmMs, EDITS_QUEUE_BUDGET);
    await utilityEditsQueueActions.expectOpenKindsFilledIn({ maxMounted: 200 });
    expect(pageRequests.map((url) => new URL(url).searchParams.get('offset')), 'page 1 only').toEqual(['0']);
    expect(await utilityProblematicFilesActions.readErrorToastCount()).toBe(0);
    // The controls line stays at the top of the long list as it scrolls (after the timings).
    await stepLogger.step('Scroll the Edits Queue: its controls stay at the top, usable, with no row under them', async () => (
      utilityEditsQueueActions.expectControlsPinnedWhileScrolling()
    ));
    // Loading a kind's next page or opening a kind below never moves the row the user is looking at.
    await stepLogger.step('Scroll into the first kind: its next page and a kind below opening never move the row on screen', async () => (
      utilityEditsQueueActions.expectPlaceKeptWhileLoadingAndExpanding('case')
    ));
    // The look ups once showed only an error while none was stored (every read answered 503).
    await stepLogger.step('With nothing queued the Edits Queue has no look ups section, and no error', async () => (
      utilityEditsQueueActions.expectNoLookUpsWaiting()
    ));
    const queued = await stepLogger.step('Queue one MusicBrainz look up in the isolated database', async () => (
      queueMusicBrainzLookup()
    ));
    await stepLogger.step('On a phone the Edits Queue page keeps its controls at the top the same way', async () => {
      const desktop = page.viewportSize();
      await page.setViewportSize({ width: 390, height: 844 });
      try {
        await galleryActions.goto('/?mobile_page=utilities&utility_tab=edits-queue');
        await utilityEditsQueueActions.openKindFirstPage('case');
        await utilityEditsQueueActions.expectControlsPinnedWhileScrolling();
        // Loaded again, the page's last section lists the look up just queued.
        await utilityEditsQueueActions.expectLookUpWaiting(queued.albumTitle);
      } finally {
        await page.setViewportSize(desktop);
      }
    });

    const metrics = {
      correctionAlbums: seeded.albums,
      labelledFixtureAlbums: seeded.fixtureAlbums,
      coldReadyMs: cold.readyMs,
      warmReadyMs: warm.readyMs,
      filterPageOneVisibleMs: filterMs,
      editsQueueUsableColdMs: editsQueueMs,
      editsQueueUsableWarmMs: editsQueueWarmMs,
      editsQueueOpenKinds: filled.kinds,
      editsQueueMountedRows: filled.mounted,
      editsQueueRequests,
      editsQueueTargetMs: EDITS_QUEUE_BUDGET.targetMaximum,
      editsQueueHardCeilingMs: EDITS_QUEUE_BUDGET.hardCeiling,
      storedCorrectionRows: seeded.rows,
      completeResponseBytes: completeBytes,
      completeResponseItems: complete.items.length,
      correctionPageRequests: pageRequests.length,
      readyTargetMs: READY_TARGET_MS,
      readyGraceMs: READY_GRACE_MS,
      readyHardCeilingMs: READY_TARGET_MS + READY_GRACE_MS,
    };
    for (const [key, label, timingMs] of [
      ['problematic-files-corrections-cold', 'Problematic Files ready, cold, with 10,800 corrections', cold.readyMs],
      ['problematic-files-corrections-warm', 'Problematic Files ready, warm, with 10,800 corrections', warm.readyMs],
      ['problematic-files-corrections-filter', 'Data Correction Needed page 1 visible', filterMs],
      ['edits-queue-corrections-usable-cold', 'Edits Queue usable, cold: kinds and first changes on screen', editsQueueMs],
      ['edits-queue-corrections-usable-warm', 'Edits Queue usable, warm: kinds and first changes on screen', editsQueueWarmMs],
    ]) {
      await problematicFilesFocusedLocalReport.recordTimingCheckpoint({ key, label, timingMs, details: metrics });
    }
    problematicFilesFocusedLocalReport.recordTextCheckpoint({
      key: 'edits-queue-corrections-requests',
      label: `Edits Queue: ${filled.mounted} rows mounted across ${filled.kinds} open kinds; MusicBrainz requests`,
      valueText: editsQueueRequests.join('; '),
    });
    problematicFilesFocusedLocalReport.recordTextCheckpoint({
      key: 'problematic-files-corrections-response-size',
      label: 'Complete Problematic Files response with corrections stored',
      valueText: `${completeBytes} bytes, ${complete.items.length} rows`,
    });
    problematicFilesFocusedLocalReport.setMetricsPayload({
      ...metrics,
      benchmarkValidation: {
        selectedContract: READY_BUDGET.contractName,
        functionalChecksComplete: true,
        nonTimingChecksComplete: true,
        expectedMetricIds: [READY_BUDGET.metricId, EDITS_QUEUE_BUDGET.metricId],
        results: [[READY_BUDGET, 'readyMs', cold.readyMs, coldOutcome], [EDITS_QUEUE_BUDGET, 'editsQueueUsableMs', editsQueueMs, editsQueueOutcome]]
          .map(([budget, key, actual, outcome]) => ({
            key, metricId: budget.metricId, contractName: budget.contractName, units: 'ms',
            actual, targetMaximum: budget.targetMaximum, graceMs: budget.graceMs,
            hardCeiling: budget.hardCeiling, allowedMaximum: budget.hardCeiling,
            performanceStatus: outcome.status, passed: outcome.passed,
          })),
      },
    });
    expectTimingBudgetOutcome(expect, coldOutcome, 'Problematic Files readiness, cold, with corrections');
    expectTimingBudgetOutcome(expect, warmOutcome, 'Problematic Files readiness, warm, with corrections');
    expectTimingBudgetOutcome(expect, filterOutcome, 'Data Correction Needed page 1 visible');
    expectTimingBudgetOutcome(expect, editsQueueOutcome, 'Edits Queue usable, cold');
    expectTimingBudgetOutcome(expect, editsQueueWarmOutcome, 'Edits Queue usable, warm');
  });
});
