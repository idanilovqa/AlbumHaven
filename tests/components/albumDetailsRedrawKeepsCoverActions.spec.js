const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// FTC-COVERS-019P: after a save the library poll draws the open album again. The redraw replaced the cover's buttons
// under the pointer: they faded out and in again, and a press on Cover Look Up met a button that had just gone. A
// redraw that builds the same buttons leaves them on the page throughout; the cover still follows the album.
// The page's own bundle runs here: the album opens, redraws (refreshOpenTrackModalVersionState, the poll's last step)
// and answers clicks through its real owners. Only the actions the buttons start are replaced, to record their album.

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const origin = 'http://album-details-cover-actions.test';
const COVER = '#track-modal-cover';
const LOOKUP = '#track-modal [data-open-track-modal-cover-lookup]';
const FETCH = '#track-modal [data-track-modal-fast-cover-fetch]';
const ACTIONS = '#track-modal .album-artbox__overlay';
const FRONT = `${COVER} .track-modal-cover-visual img`;
const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1100, height: 900 };
const card = {
  key: 'fixture artist a::fixture album a',
  album_id: 41,
  name: 'Fixture Album A',
  album_artist: 'Fixture Artist A',
  year: '2002',
  track_count: 1,
  tracks: [{ path: 'track-1', title: 'Fixture Track', track_number: 1, duration: 144 }],
  track_rows: [],
  cover_ref: 'before',
};
const stacked = {
  ...card,
  selected_covers_loaded: true,
  selected_covers: ['one', 'two', 'three'].map((name) => ({ selection_id: name, image_url: `/art/${name}`, preview_url: `/art/${name}` })),
};

async function openAlbum(page, album = card, { layout = 'classic_bar', phone = false } = {}) {
  await page.setViewportSize(phone ? PHONE : DESKTOP);
  await page.route(`${origin}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(/\/(?:cover|art)[/?]/u, (route) => route.fulfill({
    contentType: 'image/svg+xml',
    body: '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="480"><rect width="480" height="480" fill="#2e86c1"/></svg>',
  }));
  await page.route(`${origin}/`, (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html data-album-details-layout="${layout}"><head></head><body>
      <div id="albums-scroll"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>
      <div class="track-modal${phone ? ' is-mobile-page' : ''}" id="track-modal" hidden>
        <div class="track-modal-dialog" role="dialog" aria-modal="true" aria-labelledby="track-modal-title">
          <div class="track-modal-header"></div>
          <div class="track-modal-tabs" id="track-modal-tabs" hidden></div>
          <div class="track-modal-body">
            <div class="track-modal-cover" id="track-modal-cover"></div>
            <div class="track-modal-main">
              <div class="track-modal-missing-warning" id="track-modal-missing-warning" hidden></div>
              <div class="track-modal-duplicate-warning" id="track-modal-duplicate-warning" hidden></div>
              <div class="track-modal-duplicate-tabs" id="track-modal-duplicate-tabs" hidden></div>
              <div class="track-modal-list" id="track-modal-list"></div>
              <div class="track-modal-footer" id="track-modal-footer"></div>
            </div>
          </div>
        </div>
      </div>
    </body></html>`,
  }));
  await page.goto(`${origin}/`);
  for (const css of ['button-component.css', 'runtime/base-layout.css', 'runtime/album-artbox-and-gallery-card.css',
    'runtime/album-details-components.css', 'runtime/track-modal-and-lightbox.css', 'mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', css) });
  }
  await page.addScriptTag({ path: path.join(staticRoot, 'js/button-component.js') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime-bundle.js') });
  await page.evaluate((opened) => {
    // The phone page's shell is not on this page; its album layout is.
    presentMobileAlbumPage = () => {};
    window.lookups = [];
    window.fetches = [];
    openCoverLookupModal = (shown) => { window.lookups.push(shown.album_id); };
    startCoverLookupForAlbum = (shown) => { window.fetches.push(shown.album_id); };
    window.redraw = (shown) => refreshOpenTrackModalVersionState(shown.key, shown);
    openTrackModal(opened);
  }, album);
  await expect(page.locator(LOOKUP)).toHaveCount(1);
  await expect.poll(() => page.locator(FRONT).evaluate((image) => image.complete && image.naturalWidth > 0)).toBe(true);
}

// Remembers the shown buttons and every moment one of them left the page, even within one redraw.
const watchActions = (page) => page.evaluate(({ actions, lookup, fetch }) => {
  const shown = [actions, lookup, fetch].map((selector) => document.querySelector(selector));
  window.watched = { shown, left: 0 };
  new MutationObserver((records) => records.forEach((record) => record.removedNodes.forEach((node) => {
    if (shown.some((element) => node === element || node.contains(element))) window.watched.left += 1;
  }))).observe(document.getElementById('track-modal'), { childList: true, subtree: true });
}, { actions: ACTIONS, lookup: LOOKUP, fetch: FETCH });

const readActions = (page) => page.evaluate(async ({ actions, lookup, fetch }) => {
  await new Promise(requestAnimationFrame);
  return {
    same: [actions, lookup, fetch].map((selector, index) => document.querySelector(selector) === window.watched.shown[index]),
    count: document.querySelectorAll(actions).length,
    left: window.watched.left,
  };
}, { actions: ACTIONS, lookup: LOOKUP, fetch: FETCH });
const KEPT = { same: [true, true, true], count: 1, left: 0 };

const redraw = (page, album) => page.evaluate((shown) => window.redraw(shown), album);

async function pressAcrossRedraw(page, selector, album) {
  const box = await page.locator(selector).boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await redraw(page, album);
  await page.mouse.up();
}

test('a redraw with the same buttons keeps them on the page, hovered and fully shown', async ({ page }) => {
  await openAlbum(page);
  // The buttons take the pointer only while the cover is hovered.
  await page.locator(COVER).hover();
  await page.locator(LOOKUP).hover();
  await expect(page.locator(ACTIONS)).toHaveCSS('opacity', '1');
  await watchActions(page);
  const lowestOpacity = await page.evaluate(async ({ album, actions }) => {
    window.redraw(album);
    let lowest = 1;
    const until = performance.now() + 400;
    while (performance.now() < until) {
      lowest = Math.min(lowest, Number(getComputedStyle(document.querySelector(actions)).opacity));
      await new Promise(requestAnimationFrame);
    }
    return lowest;
  }, { album: { ...card, cover_revision: 7 }, actions: ACTIONS });
  expect(await readActions(page)).toEqual(KEPT);
  expect(lowestOpacity).toBe(1);
});

test('a press held across a redraw lands once, on the album as it is after the save', async ({ page }) => {
  await openAlbum(page);
  await page.locator(COVER).hover();
  await watchActions(page);
  // The save gave the album a new id under the same key: the kept button must not act on the old release.
  await pressAcrossRedraw(page, LOOKUP, { ...card, album_id: 42 });
  await expect.poll(() => page.evaluate(() => window.lookups)).toEqual([42]);
  await expect(page.locator(LOOKUP)).toBeFocused();
  await pressAcrossRedraw(page, FETCH, { ...card, album_id: 43 });
  await expect.poll(() => page.evaluate(() => window.fetches)).toEqual([43]);
  await expect(page.locator(FETCH)).toBeFocused();
  expect(await readActions(page)).toEqual(KEPT);
});

test('a really changed cover is shown, with the buttons kept', async ({ page }) => {
  await openAlbum(page);
  await watchActions(page);
  await redraw(page, { ...card, cover_ref: 'after', cover_revision: 8 });
  await expect.poll(() => page.locator(FRONT).evaluate((image) => (
    image.complete && image.naturalWidth > 0 && (image.getAttribute('data-production-cover-src') || image.src)
  ))).toContain('after');
  await expect(page.locator(FRONT)).toHaveCount(1);
  expect(await readActions(page)).toEqual(KEPT);
});

test('an album whose cover goes keeps its buttons over the empty artbox', async ({ page }) => {
  await openAlbum(page);
  await watchActions(page);
  await redraw(page, { ...card, cover_ref: '' });
  await expect(page.locator(FRONT)).toHaveCount(0);
  await expect(page.locator(`${COVER} .album-artbox`)).toHaveAttribute('data-album-artbox-state', 'empty');
  expect(await readActions(page)).toEqual(KEPT);
});

test('a new automatic cover is announced on the button, again after the last one was seen', async ({ page }) => {
  const unseen = { ...card, cover_candidate_snapshot: { search_kind: 'automatic', has_unseen_automatic_improvement: true } };
  await openAlbum(page);
  await redraw(page, unseen);
  await expect(page.locator(LOOKUP)).toHaveCount(1);
  await expect(page.locator(LOOKUP)).toHaveClass(/has-unseen-automatic-improvement/u);
  // What seeing it changes on the page (markCoverLookupCandidateImprovementSeen).
  await page.locator(LOOKUP).evaluate((button) => {
    button.classList.remove('has-unseen-automatic-improvement');
    button.setAttribute('aria-label', 'Open cover art look up gallery');
  });
  await redraw(page, unseen);
  await expect(page.locator(LOOKUP)).toHaveClass(/has-unseen-automatic-improvement/u);
  await expect(page.locator(LOOKUP)).toHaveAttribute('aria-label', /new automatic cover candidate/u);
});

test('another album gets its own buttons', async ({ page }) => {
  await openAlbum(page);
  const other = { ...card, key: 'fixture artist a::fixture album b', album_id: 50, name: 'Fixture Album B' };
  await redraw(page, other);
  await expect(page.locator(ACTIONS)).toHaveCount(1);
  await expect(page.locator(LOOKUP)).toHaveAttribute('data-album-key', other.key);
  await page.locator(COVER).hover();
  await page.locator(LOOKUP).click();
  await expect.poll(() => page.evaluate(() => window.lookups)).toEqual([50]);
});

test('a stack of covers keeps the buttons, and its arrow still moves one cover a click', async ({ page }) => {
  await openAlbum(page, stacked);
  await watchActions(page);
  await redraw(page, { ...stacked, cover_revision: 7 });
  await redraw(page, { ...stacked, cover_revision: 8 });
  expect(await readActions(page)).toEqual(KEPT);
  const rears = () => page.locator(`${COVER} [data-album-details-cover-index]`)
    .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-album-details-cover-index')).sort());
  expect(await rears()).toEqual(['1', '2']);
  await page.locator(COVER).hover();
  await page.locator(`${COVER} [data-album-details-cover-step="1"]`).click();
  await expect.poll(rears).toEqual(['0', '2']);
  await expect(page.locator(ACTIONS)).toHaveCount(1);
});

test('one cover that becomes a stack, and a stack that becomes one cover, show one set of buttons', async ({ page }) => {
  await openAlbum(page);
  await redraw(page, stacked);
  await expect(page.locator(`${COVER} [data-album-details-cover-index]`)).toHaveCount(2);
  await expect(page.locator(ACTIONS)).toHaveCount(1);
  await redraw(page, { ...card, selected_covers_loaded: true, selected_covers: [] });
  await expect(page.locator(`${COVER} [data-album-details-cover-index]`)).toHaveCount(0);
  await expect(page.locator(ACTIONS)).toHaveCount(1);
  await page.locator(COVER).hover();
  await page.locator(LOOKUP).click();
  await expect.poll(() => page.evaluate(() => window.lookups)).toEqual([41]);
});

for (const [name, options] of [
  ['on the desktop', {}],
  ['in the phone classic layout', { phone: true, layout: 'classic_bar' }],
  ['in the phone compact layout', { phone: true, layout: 'stacked_bar' }],
  ['in the phone centered layout', { phone: true, layout: 'editorial_canvas' }],
]) {
  const inline = options.phone && options.layout !== 'classic_bar';
  const place = inline ? '.mobile-album-overview > .album-artbox__overlay.mobile-album-actions' : `${COVER} .album-artbox > .album-artbox__overlay`;

  if (options.phone) test(`a press held across a redraw lands once ${name}`, async ({ page }) => {
    await openAlbum(page, card, options);
    await expect(page.locator(place)).toHaveCount(1);
    if (!inline) await page.locator(COVER).hover();
    await watchActions(page);
    await pressAcrossRedraw(page, LOOKUP, { ...card, album_id: 42 });
    await expect.poll(() => page.evaluate(() => window.lookups)).toEqual([42]);
    await expect(page.locator(LOOKUP)).toBeFocused();
    expect(await readActions(page)).toEqual(KEPT);
    await expect(page.locator(place)).toHaveCount(1);
  });

  test(`an album that turns missing loses its buttons and gets them back ${name}`, async ({ page }) => {
    await openAlbum(page, card, options);
    await redraw(page, { ...card, inventory_status: 'missing' });
    await expect(page.locator(ACTIONS)).toHaveCount(0);
    await expect(page.locator(LOOKUP)).toHaveCount(0);
    await redraw(page, card);
    await expect(page.locator(place)).toHaveCount(1);
    await expect(page.locator(ACTIONS)).toHaveCount(1);
  });
}

for (const layout of ['stacked_bar', 'editorial_canvas']) {
  test(`the buttons follow a switch between the phone ${layout} layout and the desktop`, async ({ page }) => {
    const inArt = page.locator(`${COVER} .album-artbox > .album-artbox__overlay:not(.mobile-album-actions)`);
    const inOverview = page.locator('.mobile-album-overview > .mobile-album-actions');
    // The layout switch itself moves the buttons, as before; a redraw in either place then keeps them there.
    const switchTo = async (viewport) => {
      await page.setViewportSize(viewport);
      await page.evaluate(() => syncMobileAlbumComposition(getCurrentTrackModalAlbum()));
      await expect(page.locator(ACTIONS)).toHaveCount(1);
    };
    await openAlbum(page, card, { phone: true, layout });
    await expect(inOverview).toHaveCount(1);
    for (const [viewport, place] of [[DESKTOP, inArt], [PHONE, inOverview]]) {
      await switchTo(viewport);
      await expect(place).toHaveCount(1);
      await watchActions(page);
      await redraw(page, { ...card, cover_revision: viewport.width });
      expect(await readActions(page)).toEqual(KEPT);
      await expect(place).toHaveCount(1);
    }
    await page.locator(LOOKUP).click();
    await expect.poll(() => page.evaluate(() => window.lookups)).toEqual([41]);
  });
}
