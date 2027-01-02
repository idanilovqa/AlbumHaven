import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { expect, test } from '../support/baseFixtures.js';
import { GalleryRegressions } from '../poms/galleryRegressions.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { parseProductionBootstrapPayloadScriptSources } from '../poms/basePage.js';
import { PERFORMANCE_AUTH_USERNAME, PERFORMANCE_AUTH_PASSWORD } from '../support/performanceAuthentication.js';

const CASE = 'FTC-GALLERY-STARTUP-006 preserves authoritative root metadata and mounted cards across a native page continuation';
const occurrences = view => (view.artist_groups || []).flatMap(group =>
  (group.albums || []).map(album => `${group.artist}\u0000${album.key}`));

// The first page must fill more than eight screens, so no idle continuation runs before the test scrolls.
// 028f63352 widened the window by the library rail's 80 px to keep main's gallery width (two cards a row).
// a4088f5d1 (one size per width) lets a full row shrink cards to 94% of 240 px, so a 728 px gallery takes three
// short cards and the first page no longer filled eight screens. The gallery is the window less 376 px; two
// cards a row need 467-708 px; a 964 px window gives 588 px, mid-band (cards about 286 px). Those cards are shorter
// than main's, so a 420 px window (214 px of gallery) keeps the first page about 1.6 screens above eight.
test.use({ reuseAuthentication: false, viewport: { width: 964, height: 420 } });

test(CASE, { tag: '@area:gallery-search' }, async ({ page, galleryActions, testArtifacts }) => {
  const ui = new GalleryRegressions(page);
  const manifest = JSON.parse(await readFile(path.join(process.env.ALBUM_HAVEN_FIXTURE_ROOT, 'manifest.json'), 'utf8'));
  const fixture = manifest.profiles['functional-core'];
  expect(fixture.namedScenarioAssertions.ddt.albumCount).toBeGreaterThan(58);
  const errors = [];
  const requests = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname === '/view-data') requests.push(url.search);
  });
  await page.goto('/login');
  await page.getByLabel('Username').fill(PERFORMANCE_AUTH_USERNAME);
  await page.getByLabel('Password', { exact: true }).fill(PERFORMANCE_AUTH_PASSWORD);
  const documentResponse = page.waitForResponse(response => response.request().isNavigationRequest()
    && new URL(response.url()).pathname === '/' && response.ok());
  await page.getByRole('button', { name: 'Sign in' }).click();
  const html = await (await documentResponse).text();
  const bootstrap = parseProductionBootstrapPayloadScriptSources(
    [...html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)].map(match => match[1]),
  );
  const initial = bootstrap.initial_view;
  expect(initial.gallery_page.page_size).toBe(8);
  expect(initial.gallery_page.has_more).toBe(true);
  expect(occurrences(initial)).toHaveLength(8);
  expect(initial.artist_count).toBe(initial.artists_sidebar.length);
  expect(initial.album_count).toBeGreaterThan(58);
  expect(initial.initial_view_partial).toBe(false);
  const summary = `${initial.artist_count} artists · ${initial.album_count} albums`;
  expect(html).toContain(`data-gallery-context-summary>${summary}`);
  // Home is the root page (owner, 2026-12-26): the gallery is read from All Artists.
  await galleryActions.switchToAllArtistsFromHome();
  await galleryActions.waitForGalleryReady();
  await galleryActions.waitForInitialRefreshCompleted();
  await expect(ui.summary).toHaveText(summary);
  await expect(ui.rootArtistCount).toHaveText(String(initial.artist_count));
  const sidebar = ui.sidebarArtists;
  await expect(sidebar).toHaveCount(initial.artists_sidebar.length);
  // parity-check: allow-read-only-measurement-evaluate -- read rendered artist identity attributes
  expect(await sidebar.evaluateAll(items => items.map(item => item.getAttribute('data-sidebar-artist'))))
    .toEqual(initial.artists_sidebar.map(item => item.artist));

  // parity-check: allow-read-only-measurement-evaluate -- inspect the live loaded occurrence inventory without changing runtime state
  const readLoaded = () => page.evaluate(headingSelector => ({
    groups: state.view.artist_groups.map(group => ({ artist: group.artist, keys: group.albums.map(album => album.key) })),
    artistCount: state.view.artist_count, albumCount: state.view.album_count,
    hasMore: state.view.gallery_page.has_more,
    displayed: getFilteredGalleryMainModel().groups.map(group => ({
      artist: group.artist, label: group.artist_display || group.artist, keys: group.albums.map(album => album.key),
    })),
    headings: [...document.querySelectorAll(headingSelector)]
      .map(heading => heading.getAttribute('data-scroll-artist')),
  }), ui.artistHeadingSelector);
  const expectCanonicalDisplay = snapshot => {
    expect(snapshot.displayed.map(({ artist, keys }) => ({ artist, keys }))).toEqual(snapshot.groups);
    expect(snapshot.groups.map(group => group.artist))
      .toEqual(initial.artists_sidebar.slice(0, snapshot.groups.length).map(item => item.artist));
    const labels = snapshot.displayed.map(group => group.label);
    const headingPositions = snapshot.headings.map(heading => labels.indexOf(heading));
    expect(headingPositions.every(position => position >= 0)).toBe(true);
    expect(headingPositions).toEqual([...new Set(headingPositions)].sort((left, right) => left - right));
  };
  const before = await readLoaded();
  expectCanonicalDisplay(before);
  expect(before.groups.flatMap(group => group.keys)).toHaveLength(8);
  const geometry = await galleryActions.readGalleryScrollState();
  expect(geometry.maxScrollTop, 'The initial fixture must have a scrollable gallery').toBeGreaterThan(0);
  // Observe the continuation before native input, then retain a visible card at
  // its request boundary. A pre-scroll buffer card may legitimately virtualize out.
  const nextResponse = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/view-data' && url.searchParams.get('gallery_cursor') === initial.gallery_page.next_cursor;
  }, { timeout: 30000 });
  const anchorPromise = ui.captureVisibleGalleryAnchorOnNextScroll();
  await galleryActions.scrollGalleryBy(geometry.maxScrollTop);
  const anchor = await anchorPromise;
  // parity-check: allow-read-only-measurement-evaluate -- prove the retained visible card predates the continuation merge
  expect(await anchor.evaluate(saved => ({ visible: Boolean(saved.element), loadedCount: saved.loadedCount })))
    .toEqual({ visible: true, loadedCount: 8 });
  const response = await nextResponse;
  expect(response.status()).toBe(200);
  const continuation = await response.json();
  expect(continuation.gallery_page.page_size).toBe(50);
  expect(occurrences(continuation)).toHaveLength(50);
  expect(continuation.artists_sidebar).toBeUndefined();
  await expect.poll(async () => (await readLoaded()).groups.flatMap(group => group.keys).length)
    .toBeGreaterThanOrEqual(58);
  const after = await readLoaded();
  expectCanonicalDisplay(after);
  const actual = after.groups.flatMap(group => group.keys.map(key => `${group.artist}\u0000${key}`));
  const requiredPrefix = [...occurrences(initial), ...occurrences(continuation)];
  expect(actual.slice(0, requiredPrefix.length)).toEqual(requiredPrefix);
  expect(new Set(actual).size).toBe(actual.length);
  const artistOrder = [...new Set(after.groups.map(group => group.artist))];
  expect(artistOrder).toEqual(initial.artists_sidebar.slice(0, artistOrder.length).map(item => item.artist));
  const continuity = await ui.readGalleryAnchorContinuity(anchor);
  await anchor.dispose();
  expect(continuity.connected).toBe(true);
  expect(Math.abs(continuity.drift)).toBeLessThanOrEqual(2);
  expect(after.artistCount).toBe(initial.artist_count);
  expect(after.albumCount).toBe(initial.album_count);
  await expect(ui.rootArtistCount).toHaveText(String(initial.artist_count));
  // The sticky bar intentionally describes the visible artist while scrolled.
  // Returning to the root must restore the authoritative whole-library totals.
  await galleryActions.scrollGalleryBy(-(await galleryActions.readGalleryScrollState()).scrollTop);
  await expect(ui.summary).toHaveText(summary);
  expect(requests.every(query => new URLSearchParams(query).has('gallery_cursor'))).toBe(true);
  // Compare the native journey to the root API's own pages, read after it. The root has no
  // whole-library reply (audit 2026-12-09 H1), so the oracle walks every page by cursor. These
  // requests cannot hydrate the browser view.
  const pages = [];
  for (let cursor = ''; pages.length === 0 || cursor;) {
    const query = cursor ? `&gallery_cursor=${encodeURIComponent(cursor)}` : '';
    const pageResponse = await authenticatedPageGet(page, `/view-data?surface=albums&gallery_page_size=50${query}`);
    expect(pageResponse.ok()).toBe(true);
    pages.push(await pageResponse.json());
    const { has_more: hasMore, next_cursor: nextCursor } = pages.at(-1).gallery_page;
    expect(pages.length, 'The oracle must finish within the fixture-derived page bound')
      .toBeLessThanOrEqual(Math.ceil(initial.album_count / 50) + 1);
    cursor = hasMore ? nextCursor : '';
  }
  const full = { ...pages[0], artist_groups: pages.flatMap(pageView => pageView.artist_groups || []) };
  expect(initial.album_count).toBe(full.album_count);
  expect(initial.artist_count).toBe(full.artist_count);
  expect(initial.artists_sidebar).toEqual(full.artists_sidebar);
  expect(initial.album_count).toBeGreaterThanOrEqual(fixture.namedScenarioAssertions.ddt.albumCount);
  expect(initial.artists_sidebar.map(item => item.artist)).toEqual(expect.arrayContaining([
    fixture.namedScenarioAssertions.joseph.artist,
    fixture.namedScenarioAssertions.mastodon.artist,
  ]));
  expect(actual).toEqual(occurrences(full).slice(0, actual.length));
  // Continue through every canonical artist, rather than proving only a long
  // first artist's prefix. Native wheel input remains the continuation trigger.
  let complete = after;
  let crossedArtistBoundary = after.groups.length > before.groups.length;
  let continuationCount = Math.max(1, requests.length);
  const maximumContinuations = Math.ceil(occurrences(full).length / 50) + 1;
  for (; complete.hasMore && continuationCount <= maximumContinuations; continuationCount += 1) {
    const prior = complete;
    const priorCount = prior.groups.reduce((count, group) => count + group.keys.length, 0);
    // A page joins the data at once but is drawn only once the wheel's scroll has settled, so the next wheel
    // waits until that page lies below the viewport.
    let loadedGeometry;
    await expect.poll(async () => {
      loadedGeometry = await galleryActions.readGalleryScrollState();
      return loadedGeometry.maxScrollTop - loadedGeometry.scrollTop;
    }, { message: 'the loaded page should be drawn below the viewport' }).toBeGreaterThanOrEqual(1);
    await galleryActions.scrollGalleryBy(loadedGeometry.maxScrollTop - loadedGeometry.scrollTop);
    // Room below can appear while the loaded page is still held back. Drawn after the wheel, that page
    // leaves the viewport a page above the end, beyond the prefetch distance, so nothing more is due:
    // as a user would, wheel on to the bottom. At the bottom no wheel is sent.
    let settledGeometry;
    try {
      await expect.poll(async () => {
        complete = await readLoaded();
        const count = complete.groups.reduce((total, group) => total + group.keys.length, 0);
        if (count > priorCount) return count;
        settledGeometry = await galleryActions.readGalleryScrollState();
        const room = settledGeometry.maxScrollTop - settledGeometry.scrollTop;
        if (room >= 1) await galleryActions.scrollGalleryBy(room);
        return count;
      }, { timeout: 30000 }).toBeGreaterThan(priorCount);
    } catch (error) {
      // What the gallery held when no further page came.
      const { scrollTop, clientHeight, maxScrollTop, hasMore, pageCursor } = settledGeometry || {};
      error.message += `\nGallery at timeout: ${JSON.stringify({
        priorCount, scrollTop, clientHeight, maxScrollTop, hasMore, pageCursor,
        lastHeading: complete.headings.at(-1), cursorRequests: requests.length, lastRequest: requests.at(-1),
      })}`;
      throw error;
    }
    expectCanonicalDisplay(complete);
    crossedArtistBoundary ||= complete.groups.length > prior.groups.length;
  }
  expect(complete.hasMore, 'Native traversal must finish within the fixture-derived page bound').toBe(false);
  expect(crossedArtistBoundary, 'Native continuation must cross a canonical artist boundary').toBe(true);
  expect(complete.groups.length).toBeGreaterThan(1);
  expect(complete.displayed.map(group => group.artist)).toEqual(initial.artists_sidebar.map(item => item.artist));
  expect(complete.displayed.flatMap(group => group.keys.map(key => `${group.artist}\u0000${key}`)))
    .toEqual(occurrences(full));
  expect(complete.artistCount).toBe(initial.artist_count);
  expect(complete.albumCount).toBe(initial.album_count);
  expect(errors).toEqual([]);
  testArtifacts.queueJsonAttachment('root-gallery-pagination.json', { initialOccurrences: occurrences(initial), continuationOccurrences: occurrences(continuation), artistOrder, continuity, requests, continuationCount, finalDisplayArtists: complete.displayed.map(group => group.artist) });
  const screenshot = testArtifacts.outputPath('root-gallery-pagination.png');
  await page.screenshot({ path: screenshot });
  testArtifacts.queuePathAttachment('root-gallery-pagination.png', screenshot, 'image/png');
});

test('FTC-GALLERY-STARTUP-006M mobile native scrolling prefetches before and advances beyond the first full-page boundary', { tag: '@area:gallery-search' }, async ({ page, galleryActions, navigationPanelActions, testArtifacts }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const mobile = new MobileLayoutPage(page);
  const navigation = navigationPanelActions.navigationPanel;
  const requests = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname === '/view-data' && url.searchParams.has('gallery_cursor')) {
      requests.push(url.searchParams.get('gallery_cursor'));
    }
  });

  await page.goto('/login');
  await page.getByLabel('Username').fill(PERFORMANCE_AUTH_USERNAME);
  await page.getByLabel('Password', { exact: true }).fill(PERFORMANCE_AUTH_PASSWORD);
  const documentResponse = page.waitForResponse(response => response.request().isNavigationRequest()
    && new URL(response.url()).pathname === '/' && response.ok());
  await page.getByRole('button', { name: 'Sign in' }).click();
  await documentResponse;
  await mobile.libraryButton.click();
  await expect(mobile.artistRail).toHaveAttribute('aria-hidden', 'false');
  const artistsModeButton = mobile.artistRail.getByRole('button', { name: 'Artists', exact: true });
  await expect(artistsModeButton).toHaveAttribute('aria-pressed', 'true');
  await expect(artistsModeButton).toHaveClass(/is-active/);
  const libraryViewsBar = navigation.libraryViewsBar;
  const libraryViewsAnchor = mobile.artistRail.getByRole('button', { name: 'Show library views' });
  await expect(libraryViewsBar).toBeVisible();
  await page.waitForTimeout(3800);
  await expect(libraryViewsBar).toBeVisible();
  await expect(libraryViewsAnchor).toBeHidden();
  const navigationGeometry = await navigation.readLibraryViewsBarGeometry();
  expect(navigationGeometry.direction).toBe('row');
  expect(navigationGeometry.justify).toBe('flex-start');
  expect(navigationGeometry.separatorImage).toContain('linear-gradient');
  // The phone rail is at most 75% of the screen (owner, 2026-12-07): 292.5 px at 390 px.
  expect(navigationGeometry.railWidth).toBeCloseTo(Math.min(320, 390 * 0.75), 0);
  expect(navigationGeometry.listBottom).toBeLessThanOrEqual(navigationGeometry.top);
  expect(navigationGeometry.left).toBeGreaterThanOrEqual(navigationGeometry.railLeft);
  expect(navigationGeometry.right).toBeLessThanOrEqual(navigationGeometry.railRight);
  expect(navigationGeometry.bottom).toBeLessThanOrEqual(navigationGeometry.railBottom);
  await mobile.allArtists.click();
  await expect(mobile.home).toBeHidden();
  await galleryActions.waitForGalleryReady();
  await galleryActions.waitForInitialRefreshCompleted();

  // parity-check: allow-read-only-measurement-evaluate -- read the production gallery pagination state
  const readLoaded = () => page.evaluate(() => ({
    count: state.view.artist_groups.reduce((total, group) => total + group.albums.length, 0),
    groups: state.view.artist_groups.map(group => ({
      artist: group.artist,
      keys: group.albums.map(album => album.key),
    })),
    page: { ...state.view.gallery_page },
  }));
  const scrollIncrementallyUntilRequest = async (cursor, maximumSteps = 80) => {
    const samples = [];
    for (let step = 0; step < maximumSteps && !requests.includes(cursor); step += 1) {
      const before = await galleryActions.readGalleryScrollState();
      await galleryActions.scrollGalleryBy(Math.max(160, Math.floor(before.clientHeight * 0.7)));
      await page.waitForTimeout(25);
      const after = await galleryActions.readGalleryScrollState();
      samples.push({ before, after });
    }
    expect(requests, `Expected native mobile scrolling to request cursor ${cursor}.`).toContain(cursor);
    return samples;
  };

  const firstFullPage = await readLoaded();
  expect(firstFullPage.count).toBe(50);
  const reportedBoundaryArtist = firstFullPage.groups.at(-1).artist;
  const oldExtent = await galleryActions.readGalleryScrollState();
  const secondCursor = firstFullPage.page.next_cursor;
  expect(secondCursor).toBeTruthy();
  const secondResponsePromise = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/view-data' && url.searchParams.get('gallery_cursor') === secondCursor;
  });
  const approachSamples = await scrollIncrementallyUntilRequest(secondCursor);
  expect(approachSamples.length).toBeGreaterThan(0);
  // The request event and a local response can both settle inside one browser turn.
  // Derive the old-extent boundary from the geometry immediately before the
  // triggering fixed-size native wheel so a fast response cannot inflate it.
  const requestBoundary = approachSamples.at(-1).before;
  const triggeringDelta = Math.max(160, Math.floor(requestBoundary.clientHeight * 0.7));
  const remainingAtRequest = Math.max(
    0,
    requestBoundary.maxScrollTop - requestBoundary.scrollTop - triggeringDelta,
  );
  expect(
    remainingAtRequest,
    `Mobile continuation after ${reportedBoundaryArtist} must begin with at least three viewports of travel remaining.`,
  ).toBeGreaterThanOrEqual(requestBoundary.clientHeight * 3);

  let stationaryOldMaximum = false;
  for (let step = 0; step < 24; step += 1) {
    const before = await galleryActions.readGalleryScrollState();
    if (before.maxScrollTop > oldExtent.maxScrollTop + 2) break;
    await galleryActions.scrollGalleryBy(Math.max(160, Math.floor(before.clientHeight * 0.7)));
    await page.waitForTimeout(25);
    const after = await galleryActions.readGalleryScrollState();
    stationaryOldMaximum ||= before.scrollTop >= before.maxScrollTop - 2
      && after.scrollTop === before.scrollTop
      && after.maxScrollTop === before.maxScrollTop;
  }
  const secondResponse = await secondResponsePromise;
  expect(secondResponse.status()).toBe(200);
  const secondPage = await secondResponse.json();
  await expect.poll(async () => (await readLoaded()).count).toBeGreaterThan(50);
  expect(stationaryOldMaximum, `Mobile scrolling stopped at the old ${reportedBoundaryArtist} extent.`).toBe(false);

  let finalScroll = await galleryActions.readGalleryScrollState();
  for (let step = 0; step < 24 && finalScroll.scrollTop <= oldExtent.maxScrollTop + 2; step += 1) {
    await galleryActions.scrollGalleryBy(Math.max(160, Math.floor(finalScroll.clientHeight * 0.7)));
    await page.waitForTimeout(25);
    finalScroll = await galleryActions.readGalleryScrollState();
  }
  expect(finalScroll.maxScrollTop).toBeGreaterThan(oldExtent.maxScrollTop);
  expect(finalScroll.scrollTop, `Expected native scrolling to advance beyond ${reportedBoundaryArtist}.`)
    .toBeGreaterThan(oldExtent.maxScrollTop + 2);
  const appendedKeys = new Set(occurrences(secondPage).map(item => item.split('\u0000')[1]));
  // parity-check: allow-read-only-measurement-evaluate -- prove newly appended production cards reached the mobile viewport
  const mountedKeys = await galleryActions.galleryPage.albumCard.cards
    .evaluateAll(cards => cards.map(card => card.getAttribute('data-gallery-card-key')));
  expect(mountedKeys.some(key => appendedKeys.has(key))).toBe(true);

  testArtifacts.queueJsonAttachment('root-gallery-pagination-mobile.json', {
    reportedBoundaryArtist,
    remainingAtRequest,
    requestBoundary,
    oldExtent,
    finalScroll,
    requests,
  });
});

// FTC-GALLERY-NAV-031 diagnosis only (no assertion reads it): the drift sampler runs until this long after the
// prepend grows artist_groups (the drift poll's 10 s plus a margin), or at most the hard cap.
const PREPEND_DRIFT_SAMPLE_AFTER_PREPEND_MS = 11_000;
const PREPEND_DRIFT_SAMPLE_CAP_MS = 45_000;
const PREPEND_DRIFT_MAX_SAMPLES = 1200;

// What the drift dump adds for an event: which anchor a restore followed, and which rows a measurement resized.
function prependDriftEventDetails(event) {
  if (event?.type === 'scroll-anchor-restored') {
    const { albumKey, sectionOccurrenceKey, offsetTop, capturedScrollTop, from, caller } = event;
    return { sequence: event.sequence, albumKey, sectionOccurrenceKey, offsetTop, capturedScrollTop, from, caller };
  }
  if (event?.type === 'measure-completed') {
    return {
      sequence: event.sequence,
      changed: event.changed,
      // The grid resizes a row when its measured height is at least 1/64 px off the modeled one.
      changedRowMeasurements: (event.rowMeasurements || []).filter(row => row.measuredHeight > 0
        && Math.abs(row.measuredHeight - row.modeledHeight) >= 1 / 64),
    };
  }
  return undefined;
}

// The frames where the topmost card, its top, the render generation or artist_groups changed.
function prependDriftTransitions(samples) {
  const transitions = [];
  let previous = null;
  for (const sample of samples || []) {
    if (!previous
      || sample.renderGeneration !== previous.renderGeneration
      || sample.artistGroups !== previous.artistGroups
      || sample.topmost?.cardKey !== previous.topmost?.cardKey
      || Math.abs(Number(sample.topmost?.top ?? 0) - Number(previous.topmost?.top ?? 0)) > 2) {
      transitions.push(sample);
    }
    previous = sample;
  }
  return transitions;
}

async function openArtistTreeContextMenu(ui, artist) {
  const rows = ui.sidebarArtists;
  // parity-check: allow-read-only-measurement-evaluate -- find the owned Artist Tree locator index
  const rowIndex = await rows.evaluateAll((items, targetArtist) => (
    items.findIndex(candidate => candidate.getAttribute('data-sidebar-artist') === targetArtist)
  ), artist);
  expect(rowIndex, `Expected Artist Tree row for ${artist}`).toBeGreaterThanOrEqual(0);
  const row = rows.nth(rowIndex);
  await row.scrollIntoViewIfNeeded();
  await row.click({ button: 'right' });
  await expect(ui.scrollToArtistAction).toBeVisible();
}

test('FTC-GALLERY-NAV-031 Artist Tree jump stays local when mounted and supports complete backward traversal',
  { tag: '@area:gallery-search' },
  async ({ page, galleryActions, testArtifacts }) => {
    const ui = new GalleryRegressions(page);
    const requests = [];
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname === '/view-data') requests.push(url.search);
    });

    await page.goto('/login');
    await page.getByLabel('Username').fill(PERFORMANCE_AUTH_USERNAME);
    await page.getByLabel('Password', { exact: true }).fill(PERFORMANCE_AUTH_PASSWORD);
    const navigation = page.waitForResponse(response => (
      response.request().isNavigationRequest() && new URL(response.url()).pathname === '/' && response.ok()
    ));
    await page.getByRole('button', { name: /sign in/i }).click();
    await navigation;
    // Home is the root page (owner, 2026-12-26): the gallery is read from All Artists.
    await galleryActions.switchToAllArtistsFromHome();
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForInitialRefreshCompleted();

    // parity-check: allow-read-only-measurement-evaluate -- choose a mounted artist below the gallery top
    const localTarget = await page.evaluate(({ scrollSelector, sidebarSelector, headingSelector }) => {
      const scroll = document.querySelector(scrollSelector);
      const sidebarArtists = new Set(
        [...document.querySelectorAll(sidebarSelector)]
          .map(item => item.getAttribute('data-sidebar-artist')),
      );
      return [...document.querySelectorAll(headingSelector)]
        .map(header => ({
          artist: header.getAttribute('data-scroll-artist'),
          top: header.getBoundingClientRect().top,
        }))
        .filter(item => sidebarArtists.has(item.artist))
        .sort((left, right) => right.top - left.top)
        .find(item => item.top > scroll.getBoundingClientRect().top + 24)?.artist || '';
    }, {
      scrollSelector: '#albums-scroll',
      sidebarSelector: ui.sidebarArtistSelector,
      headingSelector: ui.artistHeadingSelector,
    });
    expect(localTarget, 'Fixture needs a mounted artist below the gallery top').not.toBe('');

    const localUrl = page.url();
    const loaderObservation = await ui.observeLoaderVisibility();
    const requestCountBeforeLocalJump = requests.length;
    await openArtistTreeContextMenu(ui, localTarget);
    await ui.scrollToArtistAction.click();

    await expect.poll(() => ui.readArtistJumpPlacement(localTarget)).toEqual({
      rendered: true,
      chromeMatches: true,
      rowsAligned: true,
      firstCardUncut: true,
    });
    expect(page.url()).toBe(localUrl);
    expect(requests.slice(requestCountBeforeLocalJump).some(query => (
      new URLSearchParams(query).has('gallery_anchor_artist')
    ))).toBe(false);
    expect(await ui.finishLoaderVisibility(loaderObservation)).toBe(false);

    // parity-check: allow-read-only-measurement-evaluate -- read native gallery position before wheel input
    const localScrollBeforeWheel = await ui.galleryScroll.evaluate(element => element.scrollTop);
    const scrollBox = await ui.galleryScroll.boundingBox();
    await page.mouse.move(scrollBox.x + scrollBox.width / 2, scrollBox.y + scrollBox.height / 2);
    await page.mouse.wheel(0, -Math.max(320, Math.floor(scrollBox.height * 0.8)));
    await expect.poll(() => {
      // parity-check: allow-read-only-measurement-evaluate -- confirm native wheel movement
      return ui.galleryScroll.evaluate(element => element.scrollTop);
    })
      .toBeLessThan(localScrollBeforeWheel);

    const selectedArtistResponse = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === '/view-data'
        && url.searchParams.get('artist') === localTarget
        && response.ok();
    });
    // parity-check: allow-read-only-measurement-evaluate -- locate the selected artist in the rendered sidebar
    const localSidebarIndex = await ui.sidebarArtists.evaluateAll((items, artist) => (
      items.findIndex(candidate => candidate.getAttribute('data-sidebar-artist') === artist)
    ), localTarget);
    expect(localSidebarIndex, 'Mounted artist must remain available in Artist Tree').toBeGreaterThanOrEqual(0);
    await ui.sidebarArtists.nth(localSidebarIndex).click();
    await selectedArtistResponse;
    await galleryActions.waitForSelectedArtistGallery(localTarget);

    // A selected gallery has mounted albums too, but cannot satisfy a root jump.
    const sameArtistAnchorResponse = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === '/view-data'
        && url.searchParams.get('gallery_anchor_artist') === localTarget
        && !url.searchParams.has('artist')
        && !url.searchParams.has('q')
        && response.ok();
    });
    await openArtistTreeContextMenu(ui, localTarget);
    await ui.scrollToArtistAction.click();
    await sameArtistAnchorResponse;
    await expect.poll(() => ui.readArtistJumpPlacement(localTarget)).toEqual({
      rendered: true,
      chromeMatches: true,
      rowsAligned: true,
      firstCardUncut: true,
    });
    expect(new URL(page.url()).searchParams.has('artist')).toBe(false);
    expect(new URL(page.url()).searchParams.has('q')).toBe(false);

    // parity-check: allow-read-only-measurement-evaluate -- choose a sidebar artist outside the loaded model
    const remoteTarget = await page.evaluate(sidebarSelector => {
      const loaded = new Set((state.view.artist_groups || []).map(group => String(group.artist || '')));
      const rendered = [...document.querySelectorAll(sidebarSelector)]
        .map(item => String(item.getAttribute('data-sidebar-artist') || ''));
      return rendered.reverse().find(artist => artist && !loaded.has(artist)) || '';
    }, ui.sidebarArtistSelector);
    expect(remoteTarget, 'Fixture needs a rendered Artist Tree row outside the loaded gallery page').not.toBe('');
    const anchorResponse = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === '/view-data'
        && url.searchParams.get('gallery_anchor_artist') === remoteTarget
        && response.ok();
    });
    await openArtistTreeContextMenu(ui, remoteTarget);
    await ui.scrollToArtistAction.click();
    await anchorResponse;
    await page.waitForFunction(
      () => !new URL(window.location.href).searchParams.has('artist'),
      null,
      { timeout: 10_000 },
    );

    await expect.poll(() => ui.readArtistJumpPlacement(remoteTarget)).toEqual({
      rendered: true,
      chromeMatches: true,
      rowsAligned: true,
      firstCardUncut: true,
    });

    // parity-check: allow-read-only-measurement-evaluate -- compare anchored group sizes with sidebar totals
    const leading = await page.evaluate(artist => {
      const groups = state.view.artist_groups || [];
      const targetIndex = groups.findIndex(group => String(group.artist || '') === artist);
      const group = targetIndex > 0 ? groups[targetIndex - 1] : null;
      const sidebar = group
        ? (state.view.artists_sidebar || []).find(item => String(item.artist || '') === String(group.artist || ''))
        : null;
      return {
        artist: String(group?.artist || ''),
        loadedAlbums: group?.albums?.length || 0,
        authoritativeAlbums: Number(sidebar?.count || 0),
        hasPrevious: Boolean(state.view.gallery_page?.has_previous),
      };
    }, remoteTarget);
    expect(leading.artist, 'Anchored page must include an artist above the target').not.toBe('');
    expect(leading.loadedAlbums).toBe(leading.authoritativeAlbums);
    expect(leading.hasPrevious, 'Fixture target must leave earlier pages for upward traversal').toBe(true);

    let resolvePrependAnchor;
    let rejectPrependAnchor;
    const prependAnchorAtResponse = new Promise((resolve, reject) => {
      resolvePrependAnchor = resolve;
      rejectPrependAnchor = reject;
    });
    const capturePrependAnchor = async response => {
      const url = new URL(response.url());
      if (url.pathname !== '/view-data'
        || url.searchParams.get('gallery_page_direction') !== 'previous'
        || !response.ok()) return;
      // parity-check: allow-read-only-measurement-evaluate -- headers follow wheel settlement and precede prepend rendering
      const anchor = await page.evaluate(({ scrollSelector, cardSelector }) => {
        const scroll = document.querySelector(scrollSelector);
        const scrollTop = scroll.getBoundingClientRect().top;
        const visible = [...document.querySelectorAll(cardSelector)]
          .map(card => ({
            cardKey: card.getAttribute('data-gallery-card-key'),
            sectionKey: card.closest('[data-virtual-section-key]')
              ?.getAttribute('data-virtual-section-key') || '',
            top: card.getBoundingClientRect().top - scrollTop,
            bottom: card.getBoundingClientRect().bottom - scrollTop,
          }))
          // The grid's own anchor rule (VirtualArtistGrid.captureScrollAnchor): the first card in DOM order whose
          // bottom is at least 1 px into view. A card showing less is one the grid does not hold.
          .find(item => item.cardKey && item.sectionKey && item.bottom >= 1 && item.top < scroll.clientHeight);
        if (!visible) return null;
        return {
          cardKey: visible.cardKey,
          sectionKey: visible.sectionKey,
          top: visible.top,
        };
      }, { scrollSelector: '#albums-scroll', cardSelector: '.album-card[data-gallery-card-key]' });
      resolvePrependAnchor(anchor);
    };
    page.on('response', capturePrependAnchor);
    const prependTimeout = setTimeout(() => {
      rejectPrependAnchor(new Error('Timed out waiting for a previous-page request'));
    }, 20_000);
    let retainedAnchor;
    let prependDriftSampling = Promise.resolve(null);
    // The sampler is page work inside the drift check, so it runs only on a diagnostic rerun: the functional
    // harness's once-only retry of a failed case (ALBUM_HAVEN_E2E_TRACE_RERUN, which never clears the failure)
    // or a Playwright retry. A first attempt measures exactly as it did without it.
    const samplePrependDrift = process.env.ALBUM_HAVEN_E2E_TRACE_RERUN === '1' || test.info().retry > 0;
    try {
      const previousResponse = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === '/view-data'
        && url.searchParams.get('gallery_page_direction') === 'previous'
        && response.ok();
    }, { timeout: 20_000 });
    // FTC-GALLERY-NAV-031 diagnosis only, on a diagnostic rerun: from the prepend wheels through the drift poll,
    // read the topmost visible card, the latest completed render generation and artist_groups once per frame. It
    // keeps its samples in its own closure and resolves on its own; only a failed drift poll awaits it.
    // parity-check: allow-read-only-measurement-evaluate -- per-frame read of the topmost card and render generation
    if (samplePrependDrift) prependDriftSampling = page.evaluate(({ scrollSelector, cardSelector, afterPrependMs, capMs, maxSamples }) => (
      new Promise(resolve => {
        const samples = [];
        let dropped = 0;
        let startGroups = null;
        let prependAt = null;
        const startedAt = performance.now();
        const sample = () => {
          const now = performance.now();
          const scroll = document.querySelector(scrollSelector);
          const groups = typeof state === 'undefined' ? null : (state.view?.artist_groups?.length ?? null);
          startGroups ??= groups;
          if (prependAt === null && groups !== null && startGroups !== null && groups > startGroups) prependAt = now;
          if (scroll) {
            const viewTop = scroll.getBoundingClientRect().top;
            let topmost = null;
            for (const card of document.querySelectorAll(cardSelector)) {
              const cardKey = card.getAttribute('data-gallery-card-key');
              const sectionKey = card.closest('[data-virtual-section-key]')
                ?.getAttribute('data-virtual-section-key') || '';
              const rect = card.getBoundingClientRect();
              const top = rect.top - viewTop;
              if (cardKey && sectionKey && rect.bottom - viewTop > 0 && top < scroll.clientHeight
                && (!topmost || top < topmost.top)) {
                topmost = { cardKey, sectionKey, top };
              }
            }
            samples.push({
              t: Math.round(now - startedAt),
              scrollTop: scroll.scrollTop,
              renderGeneration: globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__?.latestRender?.renderGeneration ?? null,
              artistGroups: groups,
              topmost,
            });
            if (samples.length > maxSamples) {
              samples.shift();
              dropped += 1;
            }
          }
          if (now - startedAt >= capMs || (prependAt !== null && now - prependAt >= afterPrependMs)) {
            resolve({ startGroups, prependAtMs: prependAt === null ? null : Math.round(prependAt - startedAt), dropped, samples });
            return;
          }
          requestAnimationFrame(sample);
        };
        requestAnimationFrame(sample);
      })
    ), {
      scrollSelector: '#albums-scroll',
      cardSelector: '.album-card[data-gallery-card-key]',
      afterPrependMs: PREPEND_DRIFT_SAMPLE_AFTER_PREPEND_MS,
      capMs: PREPEND_DRIFT_SAMPLE_CAP_MS,
      maxSamples: PREPEND_DRIFT_MAX_SAMPLES,
    }).catch(error => ({ samplerError: String(error?.message || error) }));
    // The response below records the album that must not move, so no wheel may land once its page is requested.
    [retainedAnchor] = await Promise.all([
      prependAnchorAtResponse, previousResponse, galleryActions.galleryPage.wheelUpUntilPreviousPageRequested(),
    ]);
    } finally {
      clearTimeout(prependTimeout);
      page.off('response', capturePrependAnchor);
    }
    expect(retainedAnchor?.cardKey, 'Previous-page request must retain a visible album anchor').toBeTruthy();
    expect(retainedAnchor?.sectionKey, 'Previous-page anchor must identify its exact artist occurrence').toBeTruthy();
    let prependDriftFailure = null;
    try {
      await expect.poll(() => {
        // parity-check: allow-read-only-measurement-evaluate -- prepend must not visibly jump the retained album
        return page.evaluate(({
          cardKey,
          sectionKey,
          expectedTop,
          scrollSelector,
          cardSelector,
        }) => {
          const scroll = document.querySelector(scrollSelector);
          const card = [...document.querySelectorAll(cardSelector)].find(item => (
            item.getAttribute('data-gallery-card-key') === cardKey
            && item.closest('[data-virtual-section-key]')
              ?.getAttribute('data-virtual-section-key') === sectionKey
          ));
          if (!card) return 9999;
          const currentTop = card.getBoundingClientRect().top - scroll.getBoundingClientRect().top;
          return Math.abs(currentTop - expectedTop);
        }, {
          cardKey: retainedAnchor.cardKey,
          sectionKey: retainedAnchor.sectionKey,
          expectedTop: retainedAnchor.top,
          scrollSelector: '#albums-scroll',
          cardSelector: '.album-card[data-gallery-card-key]',
        });
      }).toBeLessThanOrEqual(2);
    } catch (error) {
      prependDriftFailure = error;
    }
    if (prependDriftFailure) {
      const prependDrift = await prependDriftSampling;
      const gridDiagnostics = await galleryActions.readVirtualGridDiagnostics();
      const transitions = prependDriftTransitions(prependDrift?.samples);
      testArtifacts.queueJsonAttachment('nav-031-prepend-drift.json', {
        retainedAnchor,
        samplerRan: samplePrependDrift,
        sampler: prependDrift,
        transitions,
        virtualGridDiagnostics: gridDiagnostics,
      });
      console.log(`[FTC-GALLERY-NAV-031 prepend drift] ${JSON.stringify({
        retainedAnchor,
        sampleCount: prependDrift?.samples?.length ?? 0,
        droppedSamples: prependDrift?.dropped ?? 0,
        prependAtMs: prependDrift?.prependAtMs ?? null,
        samplerError: prependDrift?.samplerError,
        transitions: transitions.slice(-80),
        virtualGridEvents: (gridDiagnostics?.events || []).slice(-40).map(event => ({
          type: event.type,
          sequence: event.sequence,
          renderGeneration: event.renderGeneration,
          scrollTop: event.scrollTop,
          viewportTop: event.viewportTop,
          ...prependDriftEventDetails(event),
        })),
        // The latest of each, in case a burst has turned the bounded event list over.
        latestAnchorRestore: prependDriftEventDetails(gridDiagnostics?.lastByType?.['scroll-anchor-restored']),
        latestMeasurement: prependDriftEventDetails(gridDiagnostics?.lastByType?.['measure-completed']),
      })}`);
      throw prependDriftFailure;
    }

    await expect.poll(() => {
      // parity-check: allow-read-only-measurement-evaluate -- wait for complete prepended leading artist data
      return page.evaluate(() => {
      const groups = state.view.artist_groups || [];
      const first = groups[0];
      const sidebar = (state.view.artists_sidebar || [])
        .find(item => String(item.artist || '') === String(first?.artist || ''));
      return {
        artist: String(first?.artist || ''),
        loadedAlbums: first?.albums?.length || 0,
        authoritativeAlbums: Number(sidebar?.count || 0),
      };
      });
    }).toEqual(expect.objectContaining({
      loadedAlbums: expect.any(Number),
      authoritativeAlbums: expect.any(Number),
    }));
    // parity-check: allow-read-only-measurement-evaluate -- capture final leading artist completeness evidence
    const firstLoaded = await page.evaluate(() => {
      const first = (state.view.artist_groups || [])[0];
      const sidebar = (state.view.artists_sidebar || [])
        .find(item => String(item.artist || '') === String(first?.artist || ''));
      return {
        artist: String(first?.artist || ''),
        loadedAlbums: first?.albums?.length || 0,
        authoritativeAlbums: Number(sidebar?.count || 0),
      };
    });
    expect(firstLoaded.artist).not.toBe('');
    expect(firstLoaded.loadedAlbums).toBe(firstLoaded.authoritativeAlbums);

    testArtifacts.queueJsonAttachment('artist-tree-scroll-jump.json', {
      localTarget,
      remoteTarget,
      leading,
      firstLoaded,
      requests,
    });
  });
