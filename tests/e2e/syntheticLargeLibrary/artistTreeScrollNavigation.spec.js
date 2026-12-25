import { expect, test } from '../support/performanceFixtures.js';
import { GalleryRegressions } from '../poms/galleryRegressions.js';
import {
  waitForLibraryStartupEntryVisible,
  waitForPostgresBrowseWarmRoot,
} from '../helpers/realAppBenchmarkHelpers.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import {
  evaluateTimingBudget,
  expectTimingBudgetOutcome,
  formatTimingBudgetOutcome,
  performanceTimingBudget,
} from '../helpers/timingBudget.js';

const ROOT_HTML_BUDGET = performanceTimingBudget('artist-tree-scroll-navigation.rootHtmlResponseMs');
const ROOT_HTML_AFTER_BROWSING_BUDGET = performanceTimingBudget('artist-tree-scroll-navigation.rootHtmlAfterBrowsingMs');
const JUMP_ALIGNED_BUDGET = performanceTimingBudget('artist-tree-scroll-navigation.jumpAlignedMs');
const CONTINUATION_COMMITTED_BUDGET = performanceTimingBudget(
  'artist-tree-scroll-navigation.continuationCommittedMs',
);

// The case's judged timings as report rows, after its last judgement: [key, label, budget, timingMs].
async function publishJudgedTimings(report, rows) {
  report.setMetricsPayload(Object.fromEntries(rows.map(([key, , , timingMs]) => [key, timingMs])));
  for (const [key, label, budget, timingMs] of rows) {
    await report.recordTimingCheckpoint({ key, label, timingMs });
    report.recordTerminalTimingOutcome(budget.metricId, key, evaluateTimingBudget(timingMs, budget));
  }
  report.recordContractCompletion();
}

async function openContextMenuForArtist(ui, artist) {
  await ui.openArtistTreeContextMenu(artist);
  await expect(ui.scrollToArtistAction).toBeVisible();
  await expect(ui.artistTreeContextMenu).toHaveAttribute('data-artist', artist);
}

async function jumpToArtist(ui, artist, { expectLoader = null, onTiming = null } = {}) {
  const loaderObservation = expectLoader === false ? await ui.observeLoaderVisibility() : null;
  await openContextMenuForArtist(ui, artist);
  const jumpStartedEpoch = await ui.readBrowserEpoch();
  const jumpStartedAt = performance.now();
  await ui.scrollToArtistAction.click();
  await expect.poll(
    () => ui.readArtistJumpPlacement(artist),
    {
      message: `Expected ${artist} to render exactly at the gallery top`,
      // Keep observation delay below the timing grace; default backoff reaches one second.
      intervals: [50],
    },
  ).toEqual({
    rendered: true,
    chromeMatches: true,
    rowsAligned: true,
    firstCardUncut: true,
  }).catch(async error => {
    const evidence = await ui.readArtistJumpOwnership(artist);
    await test.info().attach('failed-artist-jump-ownership', {
      body: JSON.stringify(evidence, null, 2),
      contentType: 'application/json',
    });
    throw error;
  });
  const timing = evaluateTimingBudget(performance.now() - jumpStartedAt, JUMP_ALIGNED_BUDGET);
  onTiming?.(timing.actualMs);
  const resourceTimings = await ui.readArtistJumpResourceTimings(artist, jumpStartedEpoch);
  await test.info().attach('artist-jump-timing', {
    body: JSON.stringify({ artist, ...timing, resourceTimings }, null, 2),
    contentType: 'application/json',
  });
  console.log(formatTimingBudgetOutcome(`Artist jump to ${artist}`, timing));
  expectTimingBudgetOutcome(expect, timing, `Artist jump to ${artist}`);
  if (loaderObservation) expect(await ui.finishLoaderVisibility(loaderObservation)).toBe(false);
}
async function resolveRenderedAnchorArtist(page, artist, visited = new Set()) {
  if (visited.has(artist)) {
    throw new Error(`Anchor resolution cycle for ${[...visited, artist].join(' -> ')}`);
  }
  visited.add(artist);
  // parity-check: allow-read-only-measurement-evaluate -- build the production root-anchor URL
  const url = await page.evaluate(targetArtist => buildApiUrl({
    ...state.view,
    surface_request: 'albums',
    query: '',
    selected_artist: '',
    all_artists_active: true,
    related_filter_artists: [],
    primary_filter_active: false,
  }, { galleryAnchorArtist: targetArtist }), artist);
  const response = await authenticatedPageGet(page, new URL(url, page.url()).href, {
    headers: { Accept: 'application/json' },
  });
  const body = await response.text();
  // No retry: without a cursor this page answers 409 only for an album deleted while it was read, and nothing
  // in this setup deletes one.
  expect(
    response.ok(),
    `Expected an anchor page for ${artist}; received ${response.status()}: ${body.slice(0, 300)}`,
  ).toBe(true);
  const payload = JSON.parse(body);
  const renderedArtist = String(payload.gallery_page?.anchor_group_artist || '').trim();
  expect(renderedArtist, `Expected ${artist} to resolve to a rendered gallery group`).not.toBe('');
  return renderedArtist === artist
    ? renderedArtist
    : resolveRenderedAnchorArtist(page, renderedArtist, visited);
}
async function resolveDistinctFarTargets(page, artists, fractions) {
  const targets = [];
  const seen = new Set();
  for (const fraction of fractions) {
    const center = Math.floor(artists.length * fraction);
    for (let delta = 0; delta < Math.min(40, artists.length); delta += 1) {
      const index = Math.min(artists.length - 1, center + delta);
      const renderedArtist = await resolveRenderedAnchorArtist(page, artists[index]);
      if (seen.has(renderedArtist)) continue;
      seen.add(renderedArtist);
      targets.push(renderedArtist);
      break;
    }
  }
  return targets;
}

async function waitForSyntheticRoot(
  page, galleryActions, navigationPanelActions, label = 'Root HTML response',
  { budget = ROOT_HTML_BUDGET, onTiming = null } = {},
) {
  const [response] = await Promise.all([
    page.waitForResponse(response =>
      response.request().isNavigationRequest()
      && response.request().frame() === page.mainFrame()
      && new URL(response.url()).pathname === '/'),
    galleryActions.goto('/'),
  ]);
  expect(response.status()).toBe(200);
  expect(await response.finished()).toBeNull();
  const htmlTiming = evaluateTimingBudget(response.request().timing().responseEnd, budget);
  onTiming?.(htmlTiming.actualMs);
  await test.info().attach('root-html-response-timing', {
    body: JSON.stringify({ label, ...htmlTiming }, null, 2), contentType: 'application/json',
  });
  console.log(formatTimingBudgetOutcome(label, htmlTiming));
  await waitForLibraryStartupEntryVisible(page, galleryActions, navigationPanelActions, {
    timeout: 120000,
  });
  await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions, {
    timeout: 120000,
  });
  return htmlTiming;
}

test.describe('FTC-GALLERY-NAV-032 synthetic-large Artist Tree scroll navigation', () => {
  test('far, consecutive, nearby, and reverse jumps retain exact artist ownership and complete groups', async ({
    artistTreeJumpsLocalReport,
    galleryActions,
    navigationPanelActions,
    page,
  }, testInfo) => {
    const ui = new GalleryRegressions(page);
    // Each judged timing is noted the moment it is measured, so a run that fails a judgement keeps its numbers.
    const jumpTimings = [];
    const noteJump = (timingMs) => {
      jumpTimings.push(timingMs);
      artistTreeJumpsLocalReport.recordMeasuredTiming(JUMP_ALIGNED_BUDGET, 'jumpAlignedMaximumMs', Math.max(...jumpTimings));
    };
    const htmlTiming = await waitForSyntheticRoot(page, galleryActions, navigationPanelActions, 'Root HTML response', {
      onTiming: (timingMs) => artistTreeJumpsLocalReport.recordMeasuredTiming(ROOT_HTML_BUDGET, 'rootHtmlResponseMs', timingMs),
    });
    const artists = await navigationPanelActions.readRuntimeSidebarArtistNames();
    expect(artists.length).toBeGreaterThan(1000);

    const farTargets = await resolveDistinctFarTargets(
      page,
      artists,
      [0.1, 0.72, 0.24, 0.9, 0.16],
    );
    expect(farTargets).toHaveLength(5);
    for (const [index, artist] of farTargets.entries()) {
      await jumpToArtist(ui, artist, { onTiming: noteJump });
      if (index !== 0) continue;
      const ownership = await ui.readArtistJumpOwnership(artist);
      const renderedArtist = ownership.anchorGroupArtist || artist;
      const observation = await ui.startArtistJumpPlacementObservation(renderedArtist);
      let samples;
      try {
        // Observe delayed refresh and layout work; this delay is not a readiness condition.
        await page.waitForTimeout(15000);
      } finally {
        samples = await observation.finish();
        await testInfo.attach('first-artist-jump-delayed-stability', {
          body: JSON.stringify({ requestedArtist: artist, renderedArtist, samples }),
          contentType: 'application/json',
        });
      }
      expect(samples.length).toBeGreaterThan(30);
      expect(samples.filter(sample => !sample.stable)).toEqual([]);
    }

    const consecutiveTargets = [farTargets[1], farTargets[2]];
    await jumpToArtist(ui, consecutiveTargets[0], { onTiming: noteJump });
    await jumpToArtist(ui, consecutiveTargets[1], { onTiming: noteJump });

    // parity-check: allow-read-only-measurement-evaluate -- select adjacent mounted artist groups
    const nearbyTargets = await ui.readMountedArtistsNearCenter();
    expect(nearbyTargets).toHaveLength(3);
    for (const artist of nearbyTargets) await jumpToArtist(ui, artist, { expectLoader: false, onTiming: noteJump });

    let stableAnchorComparisons = 0;
    const upwardArtists = new Set();
    for (let step = 0; step < 200 && upwardArtists.size < 20; step += 1) {
      // parity-check: allow-read-only-measurement-evaluate -- capture a visible card across slow native wheel input
      const before = await ui.captureVisibleCardAnchor();
      const diagnosticsBefore = await galleryActions.readVirtualGridDiagnostics();
      const diagnosticSequenceBefore = Math.max(
        0,
        ...(diagnosticsBefore?.events || []).map(event => Number(event.sequence || 0)),
      );
      const box = await ui.galleryScroll.boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.wheel(0, -160);
      await page.waitForTimeout(80);
      // parity-check: allow-read-only-measurement-evaluate -- reject reverse-scroll prepend jumps
      const continuity = await ui.readVisibleCardAnchorContinuity(before);
      await before.dispose();
      const diagnosticsAfter = await galleryActions.readVirtualGridDiagnostics();
      const renderGenerationChanged = Number(diagnosticsAfter?.latestRender?.renderGeneration || 0)
        !== Number(diagnosticsBefore?.latestRender?.renderGeneration || 0);
      const gridEvents = (diagnosticsAfter?.events || []).filter(
        event => Number(event.sequence || 0) > diagnosticSequenceBefore,
      );
      const coordinateRestore = gridEvents
        .filter(event => event.type === 'scroll-restore-settled')
        .at(-1) || null;
      const restoredWheelDelta = coordinateRestore
        ? Number(diagnosticsAfter?.latestScroll?.scrollTop || 0)
          - Number(coordinateRestore.scrollTop || 0)
        : null;
      const visibleDrift = Math.abs(Number(continuity.delta) - 160);
    if (
      !continuity.connected
        || visibleDrift !== 0
    ) {
      await testInfo.attach('reverse-scroll-displacement', {
        body: JSON.stringify({
          step,
          wheelDeltaY: -160,
          continuity,
          renderGenerationChanged,
            coordinateRestore,
            restoredWheelDelta,
            gridEvents,
          latestScroll: diagnosticsAfter?.latestScroll || null,
          latestRender: diagnosticsAfter?.latestRender || null,
          latestMeasurement: diagnosticsAfter?.latestMeasurement || null,
        }),
        contentType: 'application/json',
      });
      }
    expect(continuity.connected).toBe(true);
    expect(visibleDrift).toBe(0);
    stableAnchorComparisons += 1;
      upwardArtists.add(await ui.galleryContextName.textContent());
    }
    // parity-check: allow-read-only-measurement-evaluate -- diagnose reverse-page ownership and boundary state
    const reverseState = await page.evaluate(() => {
      const scroll = document.getElementById('albums-scroll');
      return {
        artists: (state.view.artist_groups || []).map(group => String(group.artist || '')),
        busy: Boolean(state.busy),
        hasPrevious: Boolean(state.view.gallery_page?.has_previous),
        pendingSidebarNavigation: Boolean(hasPendingSidebarNavigation()),
        previousCursor: String(state.view.gallery_page?.previous_cursor || ''),
        rootRequestPending: Boolean(rootGalleryPageRequest),
        scrollTop: Number(scroll?.scrollTop || 0),
        viewport: Number(scroll?.clientHeight || 0),
      };
    });
    expect(
      upwardArtists.size,
      `Expected 15 reverse-scrolled artists: ${JSON.stringify(reverseState)}`,
    ).toBeGreaterThanOrEqual(15);
    expect(stableAnchorComparisons).toBeGreaterThanOrEqual(10);

    // parity-check: allow-read-only-measurement-evaluate -- prove two preceding rendered groups are complete
    const precedingGroups = await ui.readPrecedingRenderedGroupCompleteness();
    expect(precedingGroups).toHaveLength(2);
    for (const group of precedingGroups) {
      expect(group.artist).not.toBe('');
      expect(group.loadedAlbums).toBe(group.authoritativeAlbums);
      await jumpToArtist(ui, group.artist, { expectLoader: false, onTiming: noteJump });
      expect(await ui.readRenderedArtistAlbumCount(group.artist)).toBe(group.authoritativeAlbums);
    }
    const reloadTiming = await waitForSyntheticRoot(
      page, galleryActions, navigationPanelActions, 'Root HTML after browsing', { budget: ROOT_HTML_AFTER_BROWSING_BUDGET,
        onTiming: (timingMs) => artistTreeJumpsLocalReport.recordMeasuredTiming(
          ROOT_HTML_AFTER_BROWSING_BUDGET, 'rootHtmlAfterBrowsingMs', timingMs) });
    expectTimingBudgetOutcome(expect, htmlTiming, 'Root HTML response');
    expectTimingBudgetOutcome(expect, reloadTiming, 'Root HTML after browsing');
    await publishJudgedTimings(artistTreeJumpsLocalReport, [
      ['rootHtmlResponseMs', 'Root HTML response at first load', ROOT_HTML_BUDGET, htmlTiming.actualMs],
      ['rootHtmlAfterBrowsingMs', 'Root HTML response after browsing', ROOT_HTML_AFTER_BROWSING_BUDGET, reloadTiming.actualMs],
      ['jumpAlignedMaximumMs', 'Slowest artist jump of the case (maximum of its jumps)', JUMP_ALIGNED_BUDGET, Math.max(...jumpTimings)],
    ]);
  });

  test('root continuation starts eight viewports early and never reaches a hard stop during its real request', async ({
    artistTreeContinuationLocalReport,
    galleryActions,
    navigationPanelActions,
    page,
  }) => {
    const ui = new GalleryRegressions(page);
    const htmlTiming = await waitForSyntheticRoot(page, galleryActions, navigationPanelActions, 'Root HTML response', {
      onTiming: (timingMs) => artistTreeContinuationLocalReport.recordMeasuredTiming(ROOT_HTML_BUDGET, 'rootHtmlResponseMs', timingMs),
    });

    let requestGeometry = null;
    // parity-check: allow-read-only-measurement-evaluate -- distinguish appended albums from the initial page
    const initialAlbumKeys = new Set(await page.evaluate(() => (
      (state.view.artist_groups || []).flatMap(group => (group.albums || []).map(album => album.key))
    )));
    let continuationPending = false;
    let continuationRequest = null;
    let continuationCompletion = null;
    let continuationError = null;
    let appendedAlbumKey = null;
    let continuationStartedAt = 0;
    let continuationDuration = null;
    let minimumRemaining = Number.POSITIVE_INFINITY;
    page.on('request', request => {
      const url = new URL(request.url());
      if (!url.searchParams.has('gallery_cursor') || continuationRequest) return;
      continuationRequest = request;
      continuationPending = true;
      continuationStartedAt = performance.now();
      if (!requestGeometry) requestGeometry = ui.readContinuationGeometry();
    });
    page.on('response', response => {
      if (response.request() !== continuationRequest) return;
      continuationCompletion = (async () => {
        expect(response.ok()).toBe(true);
        const payload = await response.json();
        appendedAlbumKey = (payload.artist_groups || [])
          .flatMap(group => group.albums || [])
          .map(album => album.key)
          .find(key => key && !initialAlbumKeys.has(key));
        expect(appendedAlbumKey, 'continuation must return a new album').toBeTruthy();
        // parity-check: allow-read-only-measurement-evaluate -- time production application of the page, not response headers
        await expect.poll(() => page.evaluate(key => (
          (state.view.artist_groups || []).some(group => (group.albums || []).some(album => album.key === key))
        ), appendedAlbumKey), { timeout: 3000 }).toBe(true);
        continuationDuration = performance.now() - continuationStartedAt;
      })().catch(error => { continuationError = error; }).finally(() => { continuationPending = false; });
    });
    for (let step = 0; step < 30; step += 1) {
      const box = await ui.galleryScroll.boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.wheel(0, 240);
      // Paces the wheel steps, as a person scrolling does, while the distance is sampled.
      await page.waitForTimeout(80);
      if (continuationPending) {
        // parity-check: allow-read-only-measurement-evaluate -- sample distance to the old hard boundary
        const geometry = await ui.readContinuationGeometry();
        minimumRemaining = Math.min(minimumRemaining, geometry.remaining);
      }
      if (requestGeometry && !continuationPending) break;
    }
    expect(continuationCompletion, 'native scrolling must request the next page').not.toBeNull();
    await continuationCompletion;
    if (continuationError) throw continuationError;
    const geometry = await requestGeometry;
    expect(geometry.remaining).toBeGreaterThanOrEqual(geometry.viewport * 6);
    if (Number.isFinite(minimumRemaining)) expect(minimumRemaining).toBeGreaterThan(0);
    expect(continuationDuration).not.toBeNull();
    const continuationTiming = evaluateTimingBudget(
      continuationDuration,
      CONTINUATION_COMMITTED_BUDGET,
    );
    artistTreeContinuationLocalReport.recordMeasuredTiming(CONTINUATION_COMMITTED_BUDGET, 'continuationCommittedMs', continuationDuration);
    await test.info().attach('root-gallery-continuation-timing', {
      body: JSON.stringify({ requestGeometry: geometry, ...continuationTiming }, null, 2),
      contentType: 'application/json',
    });
    console.log(formatTimingBudgetOutcome('Root gallery continuation commit', continuationTiming));
    expectTimingBudgetOutcome(expect, continuationTiming, 'Root gallery continuation commit');
    const appendedCard = ui.albumCardByKey(appendedAlbumKey);
    let crossedBoundary = false;
    for (let step = 0; step < 100; step += 1) {
      const viewport = await ui.galleryScroll.boundingBox();
      const card = await appendedCard.count() ? await appendedCard.boundingBox() : null;
      if (card && card.y < viewport.y + viewport.height && card.y + card.height > viewport.y) {
        crossedBoundary = true;
        break;
      }
      await page.mouse.move(viewport.x + viewport.width / 2, viewport.y + viewport.height / 2);
      await page.mouse.wheel(0, 240);
      await page.waitForTimeout(80);
    }
    expect(crossedBoundary, 'continued native scrolling must reach a newly appended album').toBe(true);
    await expect(appendedCard).toBeInViewport();
    expectTimingBudgetOutcome(expect, htmlTiming, 'Root HTML response');
    await publishJudgedTimings(artistTreeContinuationLocalReport, [
      ['rootHtmlResponseMs', 'Root HTML response at first load', ROOT_HTML_BUDGET, htmlTiming.actualMs],
      ['continuationCommittedMs', 'Root gallery continuation commit', CONTINUATION_COMMITTED_BUDGET, continuationTiming.actualMs],
    ]);
  });

  test('clearing a search keeps a deep selected artist revealed in the restored virtual tree', async ({
    galleryActions,
    navigationPanelActions,
    page,
    searchToolbarActions,
  }) => {
    await waitForSyntheticRoot(page, galleryActions, navigationPanelActions);
    const artists = await navigationPanelActions.readRuntimeSidebarArtistNames();
    // Deep rows magnify any per-row drift between the virtual extent and the rendered rows.
    expect(artists.length).toBeGreaterThan(1000);
    const artist = artists[Math.floor(artists.length * 0.9)];

    await searchToolbarActions.search(artist, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(artist, { timeout: 120000 });
    if (await navigationPanelActions.readActiveSidebarArtistName() !== artist) {
      await navigationPanelActions.selectSidebarArtistByName(artist);
    }
    await navigationPanelActions.waitForSidebarSelection(artist, { timeout: 120000 });

    await searchToolbarActions.clearSearch({ submitWithEnter: true });
    await searchToolbarActions.waitForQuery('', { timeout: 120000 });
    await searchToolbarActions.waitForUrlWithoutQueryParameter('q');
    await navigationPanelActions.waitForAllArtistsVisibility(true, { timeout: 120000 });
    await navigationPanelActions.waitForSidebarSelection(artist, { timeout: 120000 });
    await galleryActions.waitForSelectedArtistGallery(artist, { timeout: 120000 });
    await navigationPanelActions.waitForActiveSelectionInViewport({ timeout: 10000 }).catch(async error => {
      const geometry = await navigationPanelActions.navigationPanel.readActiveSelectionRevealGeometry();
      await test.info().attach('failed-search-clear-reveal-geometry', {
        body: JSON.stringify(geometry, null, 2),
        contentType: 'application/json',
      });
      throw error;
    });
    // Observe the follow-up virtual-window render; this delay is not a readiness condition.
    await page.waitForTimeout(1500);
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(artist);
    await navigationPanelActions.waitForActiveSelectionInViewport({ timeout: 100 });
  });
});

// 0374: the root tree is held a window at a time. A person scrolling or selecting anywhere in it sees the
// tree's exact rows at their rank, never a gap, and the page never reads the whole tree.
const ARTIST_TREE_WINDOW_LIMIT = 200;

async function expectContiguousViewportRows(navigationPanelActions, names, targetRank, label) {
  let snapshot = null;
  await expect.poll(async () => {
    snapshot = await navigationPanelActions.readSidebarViewportRows();
    const rows = snapshot?.rows || [];
    if (!rows.length) return 'no rows';
    const first = rows[0];
    const last = rows.at(-1);
    const expected = names.slice(first.rank, first.rank + rows.length);
    return {
      // The rows shown are the tree's rows at their rank, consecutive and in order.
      ranksConsecutive: rows.every((row, index) => row.rank === first.rank + index),
      namesAtRank: rows.map(row => row.artist).join('\n') === expected.join('\n'),
      // No blank band: rows reach both edges of the unobscured viewport.
      coversTop: first.top <= snapshot.viewport.top + 1,
      coversBottom: last.bottom >= snapshot.viewport.bottom - 1 || last.rank === names.length - 1,
      // The scroll landed where the person scrolled.
      nearTarget: Math.abs(first.rank - targetRank) <= rows.length + 1,
    };
  }, { message: `${label}: the scrolled tree shows its rows at rank ${targetRank} without a gap`, timeout: 15000 })
    .toEqual({ ranksConsecutive: true, namesAtRank: true, coversTop: true, coversBottom: true, nearTarget: true });
  return snapshot;
}

test.describe('FTC-GALLERY-NAV-052 synthetic-large Artist Tree windows', () => {
  test('a deep tree scrolls, selects and reloads by window without reading the whole tree', async ({
    artistTreeWindowsLocalReport,
    galleryActions,
    navigationPanelActions,
    page,
  }) => {
    const ui = new GalleryRegressions(page);
    const htmlTiming = await waitForSyntheticRoot(page, galleryActions, navigationPanelActions, 'Root HTML response', {
      onTiming: (timingMs) => artistTreeWindowsLocalReport.recordMeasuredTiming(ROOT_HTML_BUDGET, 'rootHtmlResponseMs', timingMs),
    });
    // parity-check: allow-read-only-measurement-evaluate -- the tree total the root view carries
    const artistCount = await page.evaluate(() => Number(state.view.artist_count || 0));
    expect(artistCount).toBeGreaterThan(ARTIST_TREE_WINDOW_LIMIT * 5);
    // All artists shows the whole tree's count, not the held window's.
    await navigationPanelActions.waitForAllArtistsVisibleCount(artistCount, { timeout: 30000 });
    const names = await navigationPanelActions.readRuntimeSidebarArtistNames({ field: 'artist' });
    expect(names).toHaveLength(artistCount);
    expect(new Set(names).size).toBe(artistCount);

    // From here on the page reads the tree only by window: no response carries more than one window of it.
    const treeResponses = [];
    const failures = [];
    const onResponse = response => {
      const url = new URL(response.url());
      if (!['/library/artist-tree', '/view-data', '/home-data'].includes(url.pathname)) return;
      const entry = { path: url.pathname, search: url.search, status: response.status() };
      treeResponses.push(entry);
      entry.read = response.json().then(payload => {
        entry.rows = url.pathname === '/library/artist-tree'
          ? (payload.artists || []).length
          : (Array.isArray(payload.artists_sidebar) ? payload.artists_sidebar.length : 0);
        if (entry.rows > ARTIST_TREE_WINDOW_LIMIT) failures.push(entry);
      }, error => {
        entry.error = String(error?.message || error);
        failures.push(entry);
      });
    };
    page.on('response', onResponse);
    try {
      for (const fraction of [0.5, 0.92, 0.27, 0.999]) {
        const targetRank = Math.min(artistCount - 1, Math.floor(artistCount * fraction));
        await navigationPanelActions.scrollArtistTreeToRank(targetRank);
        await expectContiguousViewportRows(navigationPanelActions, names, targetRank, `Scroll to ${fraction}`);
      }
      const treeWindowReads = treeResponses.filter(entry => entry.path === '/library/artist-tree');
      expect(treeWindowReads.length, 'deep rows are read from the artist tree route').toBeGreaterThan(0);
      expect(treeResponses.filter(entry => entry.path !== '/library/artist-tree'),
        'scrolling the tree never reloads the view').toEqual([]);

      // Select an artist deep in the tree: the gallery shows it in its chrome and the row stays in view.
      const deepRank = Math.floor(artistCount * 0.8);
      await navigationPanelActions.scrollArtistTreeToRank(deepRank);
      const shown = await expectContiguousViewportRows(navigationPanelActions, names, deepRank, 'Scroll to select');
      const target = shown.rows[Math.floor(shown.rows.length / 2)];
      expect(await navigationPanelActions.readArtistTreeRank(target.artist)).toBe(target.rank);
      await navigationPanelActions.clickVisibleSidebarArtistByName(target.artist);
      await navigationPanelActions.waitForSidebarSelection(target.artist);
      await galleryActions.waitForSelectedArtistGallery(target.artist, { requireArtistQuery: true, timeout: 30000 });
      await expect(ui.galleryContextName).toHaveText(target.artist);
      await navigationPanelActions.waitForActiveSelectionInViewport();

      // A reload on that artist reveals its row at its rank, whole and unobscured, with the tree's total.
      const selectedUrl = new URL(page.url());
      await galleryActions.goto(`${selectedUrl.pathname}${selectedUrl.search}`);
      await waitForLibraryStartupEntryVisible(page, galleryActions, navigationPanelActions, { timeout: 120000 });
      await navigationPanelActions.waitForSidebarSelection(target.artist, { timeout: 60000 });
      await galleryActions.waitForSelectedArtistGallery(target.artist, { requireArtistQuery: true, timeout: 60000 });
      await expect(ui.galleryContextName).toHaveText(target.artist);
      await navigationPanelActions.waitForActiveSelectionInViewport({ timeout: 30000 });
      const revealed = await expectContiguousViewportRows(navigationPanelActions, names, target.rank, 'Reload');
      expect(revealed.rows.map(row => row.artist)).toContain(target.artist);
      await navigationPanelActions.waitForAllArtistsVisibleCount(artistCount, { timeout: 30000 });
      await Promise.all(treeResponses.map(entry => entry.read));
      expect(failures, 'no response carries more than one window of the tree').toEqual([]);
    } finally {
      page.off('response', onResponse);
    }
    expectTimingBudgetOutcome(expect, htmlTiming, 'Root HTML response');
    await publishJudgedTimings(artistTreeWindowsLocalReport, [
      ['rootHtmlResponseMs', 'Root HTML response at first load', ROOT_HTML_BUDGET, htmlTiming.actualMs],
    ]);
  });
});
