import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { observeNavigationWork } from '../helpers/navigationWorkTrace.js';

// Read-only sidebar fixtures at the top of the fixture's alphabetical Problematic Files list.
const PROBLEMATIC_ALBUMS = ['Comfortably Numb Sidebar Fixture 01', 'Comfortably Numb Sidebar Fixture 02'];
// Library-wide background work that runs on every page whatever was tapped: the status and playback
// pollers, and the Sources totals prefetch's bounded startup retry. Everything else after Home is Home's own.
const isLibraryBackgroundRequest = ({ path, url }) => path === '/status' || path === '/playback/state'
  || url === '/home-data?source_totals=1';

// DIAGNOSTIC ONLY (throwaway branch): live listener registrations by target, type and caller.
const LISTENER_TRACKER = () => {
  const live = new Map();
  const proto = EventTarget.prototype;
  const add = proto.addEventListener;
  const remove = proto.removeEventListener;
  const ids = new WeakMap();
  let next = 0;
  const idOf = (value) => {
    if (!value || (typeof value !== 'object' && typeof value !== 'function')) return String(value);
    if (!ids.has(value)) ids.set(value, ++next);
    return ids.get(value);
  };
  const capture = options => Boolean(typeof options === 'boolean' ? options : options?.capture);
  const label = (target) => {
    if (target === window) return 'window';
    if (target === document) return 'document';
    if (target?.nodeType === 1) return `${target.tagName.toLowerCase()}${target.id ? `#${target.id}` : ''}${target.classList?.[0] ? `.${target.classList[0]}` : ''}`;
    return target?.constructor?.name || 'unknown';
  };
  proto.addEventListener = function (type, listener, options) {
    if (listener && !(typeof options === 'object' && options?.once)) {
      const key = `${idOf(this)}|${type}|${idOf(listener)}|${capture(options)}`;
      if (!live.has(key)) {
        const stack = String(new Error().stack || '').split('\n').slice(2, 5).map(line => line.trim()).join(' <- ');
        live.set(key, { target: this, type, stack });
        options?.signal?.addEventListener?.('abort', () => live.delete(key));
      }
    }
    return add.call(this, type, listener, options);
  };
  proto.removeEventListener = function (type, listener, options) {
    live.delete(`${idOf(this)}|${type}|${idOf(listener)}|${capture(options)}`);
    return remove.call(this, type, listener, options);
  };
  window.__diagListeners = () => {
    const groups = {};
    for (const { target, type, stack } of live.values()) {
      const connected = target?.nodeType ? (target.isConnected ? 'attached' : 'DETACHED') : 'object';
      const key = `${label(target)} [${connected}] ${type} :: ${stack}`;
      groups[key] = (groups[key] || 0) + 1;
    }
    return { total: live.size, groups };
  };
};
const HOME_SETTLE_MS = 3000;
// Main-thread task time from the Home tap until Home settles: target plus grace is the hard ceiling.
const HOME_MAIN_THREAD = { targetMs: 1000, graceMs: 400 };

test.describe('mobile Home reset', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-MOBILE-HOME-001 mobile Home clears an active search and resets the Artists tree', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    let fullTree = [];
    let target = '';

    await stepLogger.step('Select an artist low in the full Artists tree', async () => {
      await galleryActions.goto('/?surface=albums');
      await mobileLayout.libraryButton.click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
      await mobileLayout.allArtists.click();
      await galleryActions.waitForGalleryReady();
      await mobileLayout.libraryButton.click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
      fullTree = await mobileLayout.readTreeArtistNames();
      expect(fullTree.length).toBeGreaterThan(3);
      target = fullTree.at(-1);
      await mobileLayout.artist(target).scrollIntoViewIfNeeded();
      await mobileLayout.artist(target).click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'true');
      await expect(mobileLayout.currentTreeEntries).toHaveAttribute('data-sidebar-artist', target);
    });

    await stepLogger.step('Search filters the tree and marks Artists with the results dot', async () => {
      await mobileLayout.search(target);
      await searchToolbarActions.waitForQuery(target);
      await expect(mobileLayout.libraryButton).toHaveAttribute('data-search-results', 'true');
      await expect.poll(() => mobileLayout.readTreeArtistNames()).not.toContain(fullTree[0]);
    });

    await stepLogger.step('Home clears the search and resets the tree', async () => {
      await mobileLayout.homeLink.click();
      await expect(mobileLayout.home).toBeVisible();
      await expect(mobileLayout.searchInput).toHaveValue('');
      await expect(mobileLayout.searchButton).toHaveAttribute('data-has-query', 'false');
      await expect(mobileLayout.libraryButton).not.toHaveAttribute('data-search-results', /.*/);
      await expect(mobileLayout.galleryContextMetadata).toBeHidden();
      await expect(mobileLayout.galleryContextMetadata).toBeEmpty();
      await expect.poll(() => new URL(page.url()).searchParams.get('q') || '').toBe('');
      await expect.poll(() => mobileLayout.readTreeArtistNames()).toEqual(fullTree);

      await mobileLayout.libraryButton.click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
      await expect(mobileLayout.currentTreeEntries).toHaveCount(0);
      const first = mobileLayout.artist(fullTree[0]);
      await expect(first).toBeVisible();
      await expect(first).toBeInViewport();
      const [railBox, firstBox] = await Promise.all([mobileLayout.artistRail.boundingBox(), first.boundingBox()]);
      expect(firstBox.y).toBeGreaterThanOrEqual(railBox.y);
    });
  });

  test('FTC-MOBILE-HOME-002 mobile Home closes Loose Tracks and renders Home', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    const nonAlbumPage = mobileLayout.nonAlbumPage;

    await stepLogger.step('Open library-wide Loose Tracks as a retained mobile page', async () => {
      await galleryActions.goto('/');
      await mobileLayout.openLooseTracksFromDrawer();
      await expect(page).toHaveURL(/\/loose-tracks(?:\?|$)/);
      await expect(nonAlbumPage).toBeVisible();
      await expect(mobileLayout.pageTitle).toHaveText('Loose Tracks');
    });

    await stepLogger.step('The app brand synchronously retires Loose Tracks and owns Home', async () => {
      await mobileLayout.homeLink.click();
      await expect.poll(() => new URL(page.url()).pathname).toBe('/');
      await expect(mobileLayout.home).toBeVisible();
      await expect(nonAlbumPage).toBeHidden();
      await expect(mobileLayout.outletNonAlbumPage).toHaveCount(0);
      await expect(page.getByRole('heading', { name: 'Loose Tracks', exact: true })).toBeHidden();
    });
  });

  test('FTC-MOBILE-HOME-003 mobile Home from Problematic Files Album Details loads only Home, once', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    const cycles = [];
    const diag = [];
    await page.addInitScript(LISTENER_TRACKER);

    for (const [cycle, title] of PROBLEMATIC_ALBUMS.entries()) {
      await stepLogger.step(`Cycle ${cycle + 1}: open ${title} Album Details from Problematic Files`, async () => {
        if (cycle === 0) {
          await galleryActions.goto('/');
          await expect(mobileLayout.home).toBeVisible();
        }
        await mobileLayout.openProblematicAlbumDetails(title);
      });

      await stepLogger.step(`Cycle ${cycle + 1}: the app brand retires Album Details and Problematic Files and shows Home`, async () => {
        const trace = await observeNavigationWork(page);
        await mobileLayout.homeLink.tap();
        await expect.poll(() => new URL(page.url()).pathname).toBe('/');
        await expect(mobileLayout.home).toBeVisible();
        await expect(mobileLayout.albumPage).toHaveCount(0);
        await expect(mobileLayout.utilitiesPage).toHaveCount(0);
        await expect(mobileLayout.albumDetails).toBeHidden();
        await expect(mobileLayout.utilities).toBeHidden();
        await expect(mobileLayout.pageTitle).toBeHidden();
        await expect.poll(() => trace.requests.filter(request => !isLibraryBackgroundRequest(request)
          && request.path === '/home-data').length).toBe(1);
        // Nothing Problematic Files or Album Details started may reload or reopen after Home renders.
        await page.waitForTimeout(HOME_SETTLE_MS);
        await expect(mobileLayout.home).toBeVisible();
        await expect(mobileLayout.albumDetails).toBeHidden();
        const work = await trace.finish();
        const ownRequests = work.requests.filter(request => !isLibraryBackgroundRequest(request));
        expect(ownRequests.map(request => `${request.method} ${request.path}`), JSON.stringify(work.requests))
          .toEqual(['GET /home-data']);
        const verdict = work.mainThreadMs <= HOME_MAIN_THREAD.targetMs ? 'target-met'
          : work.mainThreadMs <= HOME_MAIN_THREAD.targetMs + HOME_MAIN_THREAD.graceMs ? 'grace-used' : 'hard-fail';
        console.log(`[FTC-MOBILE-HOME-003] cycle ${cycle + 1} Home main thread ${work.mainThreadMs} ms (${verdict}); nodes ${work.nodes}; listeners ${work.listeners}`);
        expect(verdict, `Home main-thread task time ${work.mainThreadMs} ms`).not.toBe('hard-fail');
        cycles.push(work);
        const cdp = await page.context().newCDPSession(page);
        await cdp.send('Performance.enable');
        await cdp.send('HeapProfiler.enable');
        await cdp.send('HeapProfiler.collectGarbage');
        await cdp.send('HeapProfiler.collectGarbage');
        const metrics = Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map(({ name, value }) => [name, value]));
        await cdp.detach();
        const tracked = await page.evaluate(() => window.__diagListeners());
        diag.push(tracked);
        console.log(`[DIAG-HOME-003] cycle ${cycle + 1} after GC: nodes ${metrics.Nodes}; listeners ${metrics.JSEventListeners}; documents ${metrics.Documents}; tracked live registrations ${tracked.total}`);
        if (cycle === 1) {
          const [a, b] = diag;
          for (const key of new Set([...Object.keys(a.groups), ...Object.keys(b.groups)])) {
            const delta = (b.groups[key] || 0) - (a.groups[key] || 0);
            if (delta !== 0) console.log(`[DIAG-HOME-003] delta ${delta > 0 ? '+' : ''}${delta} (now ${b.groups[key] || 0}) ${key}`);
          }
          const detached = Object.entries(b.groups).filter(([key]) => key.includes('DETACHED'));
          for (const [key, count] of detached) console.log(`[DIAG-HOME-003] detached ${count} ${key}`);
        }
      });
    }

    await stepLogger.step('Repeating the path leaves no Problematic Files or Album Details work behind', async () => {
      const [first, second] = cycles;
      expect(second.listeners, 'event listeners after the second Home').toBeLessThanOrEqual(first.listeners + 10);
      expect(second.nodes, 'DOM nodes after the second Home').toBeLessThanOrEqual(first.nodes * 1.02 + 50);
    });
  });
});
