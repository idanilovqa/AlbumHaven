// Instant return in an ordinary browser (IAR-W cases): the server answers first; the copy kept on
// the device answers only when the server cannot be reached. Every case runs with the app's
// service worker allowed, through the real UI and the real server.
import { expect, test } from '../support/baseFixtures.js';
import { defineTimingBudget, expectTimingBudget } from '../helpers/timingBudget.js';
import { GalleryActions } from '../actions/index.js';
import { GalleryPage } from '../poms/index.js';
import {
  albumNeverRequested, failedStaticRequests, primeCopy, keptPages, keptStaticPaths, requestedAlbumKeys,
  slowConnection, visibleAlbumNames, workerReady, LIBRARY_PATH,
} from '../helpers/instantReturnHelpers.js';
import { startNetworkRelay } from '../helpers/networkRelay.js';

test.use({ serviceWorkers: 'allow' });

// The approved target: an unreachable server shows the saved view within 1000 ms (+400 ms grace).
const UNREACHABLE_VIEW_BUDGET = defineTimingBudget({ metricId: 'instant-return.unreachableSavedViewMs', targetMaximum: 1000, graceMs: 400 });

test('FTC-IAR-W01 a browser loads the library from the server and keeps a copy without file paths', {
  tag: '@area:gallery-search',
}, async ({ page, galleryActions }) => {
  await primeCopy(page, galleryActions);

  await expect(galleryActions.galleryPage.appCopyOfflineNotice).toBeHidden();
  const [kept] = (await keptPages(page)).filter(entry => entry.key === LIBRARY_PATH);
  expect(kept.html).toContain('content="cache"');
  expect(kept.html).not.toMatch(/(?<![A-Za-z])[A-Za-z]:[\\/]|\/cover\?path=|"music_dir":\s*"[^"]|"cover_path":\s*"[^"]/);
});

test('FTC-IAR-W05 offline, the saved library appears at once, read-only, and recovers without a reload', {
  tag: '@area:gallery-search',
}, async ({ page, context, galleryActions, appBarActions }) => {
  const { galleryPage } = galleryActions;
  const scanControl = appBarActions.appBar.scanIndicator;
  await primeCopy(page, galleryActions);
  const albumsOnline = await visibleAlbumNames(galleryPage);
  expect(albumsOnline.length).toBeGreaterThan(0);
  // The library's scan control, one of the changes the read-only view hides.
  await expect(scanControl).toBeVisible();

  await context.setOffline(true);
  const failedAssets = failedStaticRequests(page);
  const started = Date.now();
  await page.goto(LIBRARY_PATH);
  await galleryActions.waitForGalleryReady();
  expectTimingBudget(expect, Date.now() - started, UNREACHABLE_VIEW_BUDGET, 'saved library view with the server unreachable');
  // Every stylesheet and script the page loads comes from the copy, Settings' and Account's
  // included, so those screens are styled offline too.
  await page.waitForLoadState('load');
  expect(failedAssets, 'page assets that failed offline').toEqual([]);
  expect(await galleryPage.readUnloadedStylesheets(), 'page stylesheets without rules offline').toEqual([]);

  await expect(galleryPage.appCopyMarker).toHaveAttribute('content', 'cache');
  await expect(galleryPage.appCopyOfflineNotice).toBeVisible();
  await expect(galleryPage.appCopyOfflineNotice).toContainText('Offline');
  // The same albums in the same order; the notice above them may push the last ones below the fold.
  const albumsOffline = await visibleAlbumNames(galleryPage);
  expect(albumsOffline.length).toBeGreaterThan(0);
  expect(albumsOffline).toEqual(albumsOnline.slice(0, albumsOffline.length));
  // Changes are off while the server cannot be reached.
  await expect(scanControl).toBeHidden();

  // Back online: the notice goes and the same page stays (no reload).
  const navigations = [];
  page.on('framenavigated', (frame) => { if (frame === page.mainFrame()) navigations.push(frame.url()); });
  await context.setOffline(false);
  await expect(galleryPage.appCopyOfflineNotice).toBeHidden({ timeout: 35_000 });
  expect(navigations).toEqual([]);
  expect(await visibleAlbumNames(galleryPage)).toEqual(albumsOnline);
  await expect(scanControl).toBeVisible();
});

// The Offline notice never flashes while the network is on. A connection slower than the
// old 1.5 s wait, still online, loads the server's page; the notice is never shown at any moment.
test('FTC-IAR-W11 a slow connection that is still online never shows the Offline notice while the library loads', {
  tag: '@area:gallery-search',
}, async ({ page, galleryActions }) => {
  const { galleryPage } = galleryActions;
  await primeCopy(page, galleryActions);

  const restore = await slowConnection(page, 2000);
  const shown = [];
  let samples = 0;
  let loading = true;
  const sampling = (async () => {
    while (loading) {
      samples += 1;
      if (await galleryPage.appCopyOfflineNotice.isVisible()) shown.push(Date.now());
    }
  })();
  try {
    await page.reload();
    await galleryActions.waitForGalleryReady();
    // Long enough for any account check started by the load to have answered through the delay.
    await page.waitForTimeout(5000);
  } finally {
    loading = false;
    await sampling;
    await restore();
  }

  expect(samples, 'the notice was sampled throughout the load').toBeGreaterThan(50);
  expect(shown, 'moments the Offline notice was visible').toEqual([]);
  await expect(galleryPage.appCopyMarker).toHaveAttribute('content', 'network');
  expect((await visibleAlbumNames(galleryPage)).length).toBeGreaterThan(0);
});

// The first visit with the copy on, then airplane mode without leaving the
// tab (so it is never hidden while online), then a new tab to the site's address.
test('FTC-IAR-W09 after the first visit, a new tab opened offline shows the saved library, never a connection error', {
  tag: '@area:gallery-search',
}, async ({ page, context, galleryActions }, testInfo) => {
  await galleryActions.goto(LIBRARY_PATH);
  await galleryActions.waitForGalleryReady();
  await workerReady(page);
  const albumsOnline = await visibleAlbumNames(galleryActions.galleryPage);
  expect(albumsOnline.length).toBeGreaterThan(0);
  // The worker keeps the view and Home on its own once it is running; nothing hides the tab.
  await expect.poll(async () => (await keptPages(page)).map(kept => kept.key), { timeout: 15_000 }).toContain('/');

  await context.setOffline(true);
  // A second tab in the test's own guarded context, so it shares the worker and the offline state.
  const tab = await page.context().newPage();
  const tabGallery = new GalleryActions(new GalleryPage(tab, testInfo));
  const started = Date.now();
  await tab.goto('/');
  await tabGallery.waitForGalleryReady();
  expectTimingBudget(expect, Date.now() - started, UNREACHABLE_VIEW_BUDGET, 'saved library in a new offline tab');

  await expect(tabGallery.galleryPage.appCopyMarker).toHaveAttribute('content', 'cache');
  await expect(tabGallery.galleryPage.appCopyOfflineNotice).toBeVisible();
  await expect(tabGallery.galleryPage.appCopyOfflineNotice).toContainText('Offline');
  expect((await visibleAlbumNames(tabGallery.galleryPage)).length).toBeGreaterThan(0);
});

// Reloading, offline, an artist opened in the app after the last save: that address was never kept
// as a page. Its data was (FTC-IAR-W20), so it opens from the device. An artist never opened has no
// data on the device: the page never lands on another kept view; it names the artist asked
// for and says the server cannot be reached.
test(`FTC-IAR-W10 offline, reloading an artist opened online shows that artist's kept albums, and an artist never opened names that artist and shows 'Offline. Can't load <artist>, check your network or try again later'`, {
  tag: '@area:gallery-search',
}, async ({ page, context, galleryActions, navigationPanelActions }, testInfo) => {
  await primeCopy(page, galleryActions);
  const { galleryPage } = galleryActions;
  const artist = await navigationPanelActions.selectSidebarArtistAt(0);
  await expect.poll(() => new URL(page.url()).search).not.toBe(new URL(LIBRARY_PATH, page.url()).search);
  await expect.poll(async () => (await visibleAlbumNames(galleryPage)).length).toBeGreaterThan(0);
  const albumsOnline = await visibleAlbumNames(galleryPage);
  const artistUrl = new URL(page.url());
  expect((await keptPages(page)).map(kept => kept.key)).not.toContain(`${artistUrl.pathname}${artistUrl.search}`);
  // An artist never opened and never shown in the gallery: the last in the tree, at its own address.
  const artists = await navigationPanelActions.readSidebarArtistNames();
  const unseen = artists[artists.length - 1];
  const unseenUrl = new URL(artistUrl.href);
  unseenUrl.searchParams.set('artist', unseen);

  await context.setOffline(true);
  // TEMPORARY W10 DIAGNOSIS: CPU profiles of each measured load, in the test's output folder.
  const DIAG = new URL('../../../test-results/playwright-artifacts/w10-profiles', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1');
  (await import('node:fs')).mkdirSync(DIAG, { recursive: true });
  const profiled = async (target, name, action) => {
    if (!/repeat-1-|reload-kept|goto-unseen-new-tab/.test(name)) { const t = Date.now(); await action(); console.log(`[W10-DIAG] ${name} took ${Date.now() - t} ms`); return; }
    const cdp = await target.context().newCDPSession(target);
    const events = [];
    cdp.on('Tracing.dataCollected', ({ value }) => events.push(...value));
    const traced = new Promise(resolve => cdp.once('Tracing.tracingComplete', resolve));
    await cdp.send('Tracing.start', {
      transferMode: 'ReportEvents',
      traceConfig: { includedCategories: ['devtools.timeline', 'v8', 'v8.execute', 'disabled-by-default-v8.compile', 'blink.user_timing', 'loading', 'toplevel', 'fonts', 'disabled-by-default-devtools.timeline.stack'] },
    });
    const t = Date.now();
    await action();
    const took = Date.now() - t;
    await cdp.send('Tracing.end');
    await traced;
    (await import('node:fs')).writeFileSync(`${DIAG}/${name}.trace.json`, JSON.stringify(events));
    const profile = {};
    const nav = await target.evaluate(() => JSON.stringify(performance.getEntriesByType('navigation')[0]));
    (await import('node:fs')).writeFileSync(`${DIAG}/${name}.nav.json`, JSON.stringify({ took, nav: JSON.parse(nav) }));
    console.log(`[W10-DIAG] ${name} took ${took} ms`);
  };
  const started = Date.now();
  // The whole page finishes loading, not only its first paint: nothing it asks for may hang.
  await profiled(page, 'reload-kept', () => page.reload({ waitUntil: 'load' }));
  expectTimingBudget(expect.soft, Date.now() - started, UNREACHABLE_VIEW_BUDGET, `page load after reloading ${artist} offline`);
  await expect(page).toHaveURL(artistUrl.href);
  await expect(galleryPage.galleryContextName).toHaveText(artist);
  await expect.poll(async () => (await visibleAlbumNames(galleryPage)).length).toBeGreaterThan(0);
  // The artist's own albums, as seen online.
  expect((await visibleAlbumNames(galleryPage)).filter(name => !albumsOnline.includes(name))).toEqual([]);
  await expect(galleryPage.unreachable).toHaveCount(0);
  await expect(galleryPage.appCopyOfflineNotice).toBeVisible();

  // TEMPORARY W10 DIAGNOSIS: the first layout of the unseen artist's name (CJK font fallback?).
  const fontLayoutMs = await page.evaluate((name) => {
    const probe = document.createElement('div');
    probe.textContent = name;
    probe.style.cssText = 'position:absolute;left:0;top:0;font:inherit';
    document.body.append(probe);
    const started = performance.now();
    probe.getBoundingClientRect();
    const took = performance.now() - started;
    probe.remove();
    const again = document.createElement('div');
    again.textContent = name;
    again.style.cssText = 'position:absolute;left:0;top:0;font:inherit';
    document.body.append(again);
    const second = performance.now();
    again.getBoundingClientRect();
    const secondTook = performance.now() - second;
    again.remove();
    return { first: took, second: secondTook };
  }, unseen);
  console.log(`[W10-DIAG] first layout of ${unseen}: ${fontLayoutMs.first.toFixed(1)} ms, again ${fontLayoutMs.second.toFixed(1)} ms`);
  // TEMPORARY W10 DIAGNOSIS: the unseen artist's load, repeated in the same tab.
  for (let repeat = 1; repeat <= 6; repeat += 1) {
    await profiled(page, `repeat-${repeat}-goto-unseen-same-tab`, () => page.goto(unseenUrl.href, { waitUntil: 'load' }));
    await profiled(page, `repeat-${repeat}-goto-kept-artist`, () => page.goto(artistUrl.href, { waitUntil: 'load' }));
  }
  // The artist never opened, reloaded at its address and in a new tab, says Offline by name.
  for (const target of [page, await page.context().newPage()]) {
    const targetStarted = Date.now();
    await profiled(target, target === page ? 'goto-unseen-same-tab' : 'goto-unseen-new-tab', () => target.goto(unseenUrl.href, { waitUntil: 'load' }));
    expectTimingBudget(expect.soft, Date.now() - targetStarted, UNREACHABLE_VIEW_BUDGET, `page load of ${unseen} offline`);
    const targetGallery = new GalleryPage(target, testInfo);
    await expect(targetGallery.unreachable).toBeVisible();
    await expect(targetGallery.galleryContextName).toHaveText(unseen);
    await expect(targetGallery.unreachableTitle).toHaveText('Offline');
    await expect(targetGallery.unreachableDetail).toHaveText(`Can't load ${unseen}, check your network or try again later`);
    await expect(targetGallery.appCopyMarker).toHaveAttribute('content', 'cache');
    // One message only: the kept-library notice does not show above the artist's own.
    await expect(targetGallery.appCopyOfflineNotice).toBeHidden();
    expect(await visibleAlbumNames(targetGallery), 'no other view stands in for the artist').toEqual([]);
  }
});

// Server down: an album's details spun forever and tree entries quietly kept the view
// on screen. Offline in an open tab, each says the server cannot be reached and stops loading.
test(`FTC-IAR-W13 offline, album details show 'Offline. Can't load the details, check your network or try again later' and an artist that cannot load shows 'Offline. Can't load <artist>, …' instead of loading forever`, {
  tag: '@area:gallery-search',
}, async ({ page, context, galleryActions, navigationPanelActions, trackModalActions }) => {
  const requested = requestedAlbumKeys(page);
  await primeCopy(page, galleryActions);
  const { galleryPage } = galleryActions;
  // Album Details was never opened online; its close X (a CSS mask image) is kept by the save alone.
  await expect.poll(() => keptStaticPaths(page), { timeout: 15_000 }).toContain('/static/images/icons/tabler-x.svg');
  await context.setOffline(true);
  // Details already asked for (a prewarm included) are kept and open offline (FTC-IAR-W20); chosen
  // once offline, so no prewarm can still keep the album's details.
  const album = await albumNeverRequested(galleryActions, requested);
  const failedAssets = failedStaticRequests(page);

  await galleryActions.clickAlbumDetailsByAlbumName(album);
  const { trackModal } = trackModalActions;
  await expect(trackModal.unreachableNotice).toBeVisible();
  await expect(trackModal.unreachableTitle).toHaveText('Offline');
  await expect(trackModal.unreachableDetail).toHaveText("Can't load the details, check your network or try again later");
  await expect(trackModal.offlineArtbox, 'the artbox shows the offline cloud').toBeVisible();
  await expect(trackModal.loadingRow).toHaveCount(0);
  await expect(trackModal.title).toContainText(album);
  // The close button shows its X and works offline (it was an empty square).
  await expect(trackModal.closeButton).toBeVisible();
  await expect(trackModal.closeButton).toBeEnabled();
  expect(failedAssets, 'Album Details assets that failed offline, the close X included').toEqual([]);
  await trackModalActions.close();
  await expect(trackModal.dialog, 'the close button closes Album Details offline').toBeHidden();

  // An artist further down the tree than the loaded albums: nothing on the device shows it.
  await navigationPanelActions.openArtistTree();
  const rendered = await navigationPanelActions.navigationPanel.sidebarArtists.count();
  const artist = await navigationPanelActions.selectSidebarArtistAt(rendered - 1);
  await expect(galleryPage.unreachable).toBeVisible();
  await expect(galleryPage.galleryContextName).toHaveText(artist);
  await expect(galleryPage.unreachableTitle).toHaveText('Offline');
  await expect(galleryPage.unreachableDetail).toHaveText(`Can't load ${artist}, check your network or try again later`);
  expect(await visibleAlbumNames(galleryPage), 'the previous view is never left on screen').toEqual([]);
  expect(new URL(page.url()).searchParams.get('artist')).toBe(artist);

  // Back online, the same artist loads as usual and the alert is gone.
  await context.setOffline(false);
  await navigationPanelActions.selectSidebarArtistByName(artist);
  await expect(galleryPage.unreachable).toHaveCount(0);
  await expect.poll(async () => (await visibleAlbumNames(galleryPage)).length).toBeGreaterThan(0);
});

// No answer for 10 s: a tunnel held the first request after its server stopped for
// 20-60 s and the new tab stayed blank. With no answer for 10 s the saved library shows with the
// Offline line, never sooner; when the held answer finally arrives the page goes live in place.
const NO_ANSWER_WAIT_MS = 10_000;

test('FTC-IAR-W14 a navigation with no answer shows the saved library with the Offline line after 10 s, never sooner, and goes live in place when the answer comes', {
  tag: '@area:gallery-search',
}, async ({ page, galleryActions }, testInfo) => {
  // The browser reaches the app through a real relay that then holds every connection, as the tunnel did.
  const relay = await startNetworkRelay(Number(new URL(testInfo.project.use.baseURL).port));
  try {
    await primeCopy(page, galleryActions, relay.origin);
    await relay.hang();
    const tab = await page.context().newPage();
    const library = new GalleryActions(new GalleryPage(tab, testInfo));
    const { galleryPage } = library;
    const started = Date.now();
    const navigation = tab.goto(`${relay.origin}${LIBRARY_PATH}`);

    // Before the wait ends the tab is still waiting for the server: no copy, no Offline line.
    // A locator query here would itself wait for the pending navigation to commit, so the absence
    // is proven from the settled page below.
    await expect.poll(() => Date.now() - started, { timeout: NO_ANSWER_WAIT_MS }).toBeGreaterThanOrEqual(NO_ANSWER_WAIT_MS - 1500);
    expect(tab.url(), 'nothing shown before the wait ends').toBe('about:blank');

    await navigation;
    const shownAfter = Date.now() - started;
    expect(shownAfter, 'the saved library waits the full 10 s').toBeGreaterThanOrEqual(NO_ANSWER_WAIT_MS - 100);
    // The Offline line is part of the saved library's page, which the tab began receiving only once
    // the wait ended: it was never on screen sooner.
    expect(await galleryPage.readDocumentReceivedAt() - started, 'no Offline line before the wait ends').toBeGreaterThanOrEqual(NO_ANSWER_WAIT_MS - 100);
    expectTimingBudget(expect, shownAfter - NO_ANSWER_WAIT_MS, UNREACHABLE_VIEW_BUDGET, 'saved library once 10 s passed with no answer');
    await library.waitForGalleryReady();
    await expect(galleryPage.appCopyMarker).toHaveAttribute('content', 'cache');
    await expect(galleryPage.appCopyOfflineNotice).toBeVisible();
    await expect(galleryPage.appCopyOfflineNotice).toContainText('Offline');
    expect((await visibleAlbumNames(galleryPage)).length).toBeGreaterThan(0);

    // The held answer arrives: live again in place, with no reload.
    const navigations = [];
    tab.on('framenavigated', (frame) => { if (frame === tab.mainFrame()) navigations.push(frame.url()); });
    await relay.restore();
    await expect(galleryPage.appCopyOfflineNotice).toBeHidden({ timeout: 35_000 });
    expect(navigations).toEqual([]);
    expect((await visibleAlbumNames(galleryPage)).length).toBeGreaterThan(0);
  } finally {
    await relay.restore();
    relay.close();
  }
});
