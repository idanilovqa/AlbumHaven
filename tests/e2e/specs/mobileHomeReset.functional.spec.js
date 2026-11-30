import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { observeNavigationWork } from '../helpers/navigationWorkTrace.js';

// Read-only sidebar fixtures at the top of the fixture's alphabetical Problematic Files list.
const PROBLEMATIC_ALBUMS = ['Comfortably Numb Sidebar Fixture 01', 'Comfortably Numb Sidebar Fixture 02'];
// Library-wide background work that runs on every page whatever was tapped: the status and playback
// pollers, and the Sources totals prefetch's bounded startup retry. Everything else after Home is Home's own.
const isLibraryBackgroundRequest = ({ path, url }) => path === '/status' || path === '/playback/state'
  || url === '/home-data?source_totals=1';

// DIAGNOSTIC ONLY (throwaway branch): DOM nodes created per cycle, by who created them.
const NODE_TRACKER = () => {
  const counts = { inserted: {}, parsed: {} };
  const countNodes = (root) => {
    let n = 0;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ALL);
    while (walker.nextNode()) n += 1;
    return n;
  };
  const sig = el => (el && el.nodeType === 1
    ? `${el.tagName.toLowerCase()}${el.id ? `#${el.id}` : ''}${el.classList?.[0] ? `.${el.classList[0]}` : ''}` : (el?.nodeName || '?'));
  const owner = (el) => {
    for (let node = el; node; node = node.parentElement) if (node.id) return `#${node.id}`;
    return '(none)';
  };
  const stackKey = () => String(new Error().stack || '').split('\n').slice(3, 7)
    .map(line => line.trim().replace(/^at /, '').replace(/\(?https?:\/\/[^/]+\/static\/([^?]+)\?v=[^:]+:(\d+):\d+\)?/, '$1:$2')).join(' <- ');
  const add = (bucket, key, n) => { counts[bucket][key] = (counts[bucket][key] || 0) + n; };
  const wrapSetter = (proto, prop) => {
    const desc = Object.getOwnPropertyDescriptor(proto, prop);
    Object.defineProperty(proto, prop, { ...desc, set(value) {
      desc.set.call(this, value);
      const n = prop === 'outerHTML' ? 0 : countNodes(this);
      add('parsed', `${prop} on ${sig(this)} in ${this.isConnected ? owner(this) : 'DETACHED'} :: ${stackKey()}`, n);
    } });
  };
  wrapSetter(Element.prototype, 'innerHTML');
  wrapSetter(Element.prototype, 'outerHTML');
  const insertAdjacentHTML = Element.prototype.insertAdjacentHTML;
  Element.prototype.insertAdjacentHTML = function (where, html) {
    const before = countNodes(this.parentNode || this);
    insertAdjacentHTML.call(this, where, html);
    add('parsed', `insertAdjacentHTML on ${sig(this)} in ${this.isConnected ? owner(this) : 'DETACHED'} :: ${stackKey()}`, countNodes(this.parentNode || this) - before);
  };
  const createContextualFragment = Range.prototype.createContextualFragment;
  Range.prototype.createContextualFragment = function (html) {
    const fragment = createContextualFragment.call(this, html);
    add('parsed', `createContextualFragment :: ${stackKey()}`, countNodes(fragment));
    return fragment;
  };
  const parseFromString = DOMParser.prototype.parseFromString;
  DOMParser.prototype.parseFromString = function (...args) {
    const doc = parseFromString.apply(this, args);
    add('parsed', `DOMParser :: ${stackKey()}`, countNodes(doc));
    return doc;
  };
  const start = () => new MutationObserver((records) => {
    for (const record of records) {
      for (const node of record.addedNodes) {
        add('inserted', `${sig(node)} into ${owner(record.target)}`, 1 + (node.nodeType === 1 ? countNodes(node) : 0));
      }
    }
  }).observe(document, { childList: true, subtree: true });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
  window.__diagNodes = () => {
    const snapshot = JSON.parse(JSON.stringify(counts));
    counts.inserted = {}; counts.parsed = {};
    return snapshot;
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
    await page.addInitScript(NODE_TRACKER);
    const report = (label, data) => {
      for (const bucket of ['inserted', 'parsed']) {
        const rows = Object.entries(data[bucket]).sort((a, b) => b[1] - a[1]);
        const total = rows.reduce((sum, [, n]) => sum + n, 0);
        console.log(`[DIAG-NODES] ${label} ${bucket} total ${total}`);
        for (const [key, n] of rows.slice(0, 40)) console.log(`[DIAG-NODES] ${label} ${bucket} ${n} ${key}`);
      }
    };

    for (const [cycle, title] of PROBLEMATIC_ALBUMS.entries()) {
      await stepLogger.step(`Cycle ${cycle + 1}: open ${title} Album Details from Problematic Files`, async () => {
        if (cycle === 0) {
          await galleryActions.goto('/');
          await expect(mobileLayout.home).toBeVisible();
        }
        if (cycle === 1) await page.evaluate(() => window.__diagNodes());
        await mobileLayout.openProblematicAlbumDetails(title);
        if (cycle === 1) report('cycle2-open', await page.evaluate(() => window.__diagNodes()));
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
        if (cycle === 1) report('cycle2-home', await page.evaluate(() => window.__diagNodes()));
      });
    }

    await stepLogger.step('Repeating the path leaves no Problematic Files or Album Details work behind', async () => {
      const [first, second] = cycles;
      expect(second.listeners, 'event listeners after the second Home').toBeLessThanOrEqual(first.listeners + 10);
      expect(second.nodes, 'DOM nodes after the second Home').toBeLessThanOrEqual(first.nodes * 1.02 + 50);
    });
  });
});
