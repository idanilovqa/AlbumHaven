const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const origin = 'http://album-details-front-cover.test';
// A 2x2 opaque PNG: every cover answers with real, decodable bytes.
const coverPng = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGP4z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg==',
  'base64',
);

async function mountAlbumDetails(page, pageOrigin = origin) {
  await page.setViewportSize({ width: 1100, height: 800 });
  // Anything the runtime asks for besides the page and its covers (live events, settings) is simply absent.
  await page.route(`${pageOrigin}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(`${pageOrigin}/`, (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html><head></head><body>
      <div id="albums-scroll"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>
      <div class="track-modal" id="track-modal" hidden>
        <div class="track-modal-dialog" role="dialog" aria-modal="true" aria-labelledby="track-modal-title">
          <div class="track-modal-header">
            <div class="track-modal-title-wrap"><h3 id="track-modal-title">Album</h3><div class="track-modal-subtitle" id="track-modal-subtitle"></div></div>
          </div>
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
  await page.goto(`${pageOrigin}/`);
}

// The front cover the owner saw as an empty box (2026-11-18, 2026-11-21): the details answer, already cached, arrived
// while the loading shell's card cover was still downloading, and Album Details reused that image unfinished.
async function loadRuntime(page) {
  for (const css of [
    'css/button-component.css',
    'css/runtime/base-layout.css',
    'css/runtime/album-artbox-and-gallery-card.css',
    'css/runtime/album-details-components.css',
    'css/runtime/track-modal-and-lightbox.css',
    'css/runtime/cover-lookup-modal.css',
  ]) await page.addStyleTag({ path: path.join(staticRoot, css) });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/button-component.js') });
  // The real runtime bundle: its start-up needs only the gallery scroller above; its later requests get 404s.
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime-bundle.js') });
}

const selectedCovers = ['first', 'second', 'third'].map((name) => ({
  selectionId: `selection-${name}`,
  kind: 'local',
  imageUrl: `/cover/selected-${name}`,
}));
const cardAlbum = {
  key: 'dragonland::holy-war',
  name: 'Holy War',
  album_artist: 'Dragonland',
  year: '2002',
  cover_ref: 'front-ref',
  track_count: 2,
  tracks: [],
  selected_covers_loaded: true,
  selected_covers: selectedCovers,
};
const detailsAlbum = {
  ...cardAlbum,
  tracks: [
    { path_ref: 'track-1', title: 'Hundred Years Have Passed', track_number: 1, duration: 144 },
    { path_ref: 'track-2', title: 'Majesty of The Mithrill Mountains', track_number: 2, duration: 328 },
  ],
};

// Holds every request for the album's own card cover until released, so the shell's image is still loading.
async function holdCardCover(page) {
  const held = [];
  await page.route(`${origin}/cover/**`, (route) => {
    const fulfil = () => route.fulfill({ contentType: 'image/png', body: coverPng, headers: { 'cache-control': 'no-store' } });
    if (new URL(route.request().url()).pathname.includes('front-ref')) held.push(fulfil);
    else fulfil();
  });
  return {
    async release() {
      await expect.poll(() => held.length).toBeGreaterThan(0);
      held.splice(0).forEach((fulfil) => fulfil());
    },
  };
}

// The shell shows the card's cover; the cached details render before that image has arrived. Each open uses a new
// cover revision, so the browser cannot answer the card cover from its memory cache.
async function openWithCachedDetails(page, coverRevision) {
  await page.evaluate(({ card, details }) => {
    openTrackModalShell(card);
    openTrackModal(details);
  }, {
    card: { ...cardAlbum, cover_revision: coverRevision },
    details: { ...detailsAlbum, cover_revision: coverRevision },
  });
}

async function expectFrontCoverShown(page) {
  const front = page.locator('#track-modal-cover .album-details-cover-stack__front .track-modal-cover-visual');
  const image = front.locator('img');
  await expect(image).toHaveCount(1);
  await expect(front).not.toHaveClass(/\bis-loading\b/);
  await expect(image).toBeVisible();
  await expect(front.locator('.cover-placeholder')).toBeHidden();
  // Decoded, painted, and the topmost thing at the cover's centre.
  await expect.poll(() => image.evaluate(async (element) => {
    await element.decode();
    const style = getComputedStyle(element);
    const bounds = element.getBoundingClientRect();
    const atCentre = document.elementFromPoint(bounds.left + bounds.width / 2, bounds.top + bounds.height / 2);
    return element.complete && element.naturalWidth > 0 && style.visibility === 'visible'
      && Number(style.opacity) > 0 && atCentre === element;
  })).toBe(true);
}

test('the front cover of a 3-cover stack shows on first open, after reopening and after shuffling', async ({ page }) => {
  await mountAlbumDetails(page);
  await loadRuntime(page);
  const cardCover = await holdCardCover(page);

  await openWithCachedDetails(page, '7');
  await expect(page.locator('#track-modal-cover .album-details-cover-stack__rear img')).toHaveCount(2);
  await cardCover.release();
  await expectFrontCoverShown(page);

  await page.evaluate(() => closeTrackModal());
  await expect(page.locator('#track-modal')).toBeHidden();
  await openWithCachedDetails(page, '8');
  await cardCover.release();
  await expectFrontCoverShown(page);

  await page.locator('.album-details-cover-nav--next').click();
  await expect(page.locator('.album-details-cover-stack')).toHaveAttribute('data-album-details-cover-active-index', '1');
  await expect(page.locator('.album-details-cover-stack')).not.toHaveClass(/\bis-shuffling\b/, { timeout: 5000 });
  await expectFrontCoverShown(page);

  await page.locator('.album-details-cover-nav--previous').click();
  await expect(page.locator('.album-details-cover-stack')).toHaveAttribute('data-album-details-cover-active-index', '0');
  await expect(page.locator('.album-details-cover-stack')).not.toHaveClass(/\bis-shuffling\b/, { timeout: 5000 });
  await expectFrontCoverShown(page);
});

// FTC-COVERS-014 (PR Gates run 53194559757): an album opened before its details were ready asked for its cover again.
// The gallery card already shows the picture, as the preview cache's object URL; Album Details draws that one while the
// details load. Cache Storage, which the preview cache uses, needs a secure context: a localhost name is one.
const secureOrigin = 'http://album-details-front-cover.localhost';
const singleCard = { ...cardAlbum, selected_covers: [], cover_revision: 'r1' };
const singleDetails = { ...detailsAlbum, selected_covers: [], cover_revision: 'r1' };

// The page with its gallery card (or none), its details answer held back until release().
async function mountWithHeldDetails(page, { cardShown }) {
  const requests = [];
  page.on('request', (request) => requests.push(request.url()));
  let release;
  const released = new Promise((resolve) => { release = resolve; });
  await mountAlbumDetails(page, secureOrigin);
  await page.route((url) => url.origin === secureOrigin && url.pathname.startsWith('/cover/'), (route) => (
    route.fulfill({ contentType: 'image/png', body: coverPng })
  ));
  await page.route((url) => url.origin === secureOrigin && url.pathname === '/album-details', async (route) => {
    await released;
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ok: true, album: singleDetails }) });
  });
  await loadRuntime(page);
  const coverAddress = await page.evaluate(async ({ card, shown }) => {
    const address = buildAlbumDisplayCoverUrl(card);
    if (shown) {
      const image = new Image();
      image.id = 'gallery-card-cover';
      document.body.append(image);
      await loadGalleryCoverPreviewImage(image, address);
      await image.decode();
    }
    return new URL(address, window.location.href).href;
  }, { card: singleCard, shown: cardShown });
  return { release, coverRequests: () => requests.filter((url) => url === coverAddress).length, coverAddress };
}

// Opens the album and reads its front cover in every frame from the first one on.
async function openAndWatchFrontCover(page) {
  await page.evaluate((card) => {
    const frames = [];
    window.frontCoverFrames = frames;
    const read = () => {
      const image = document.querySelector('#track-modal-cover .track-modal-cover-visual img');
      frames.push({
        loading: document.getElementById('track-modal-list').textContent.includes('Loading album details...'),
        drawn: Boolean(image?.complete && image.naturalWidth > 0
          && !image.closest('.track-modal-cover-visual').classList.contains('is-loading')
          && getComputedStyle(image).visibility === 'visible'),
      });
      requestAnimationFrame(read);
    };
    openTrackModal(card);
    requestAnimationFrame(read);
  }, singleCard);
  await expect(page.locator('#track-modal-list')).toContainText('Loading album details...');
}
const frontImage = (page) => page.locator('#track-modal-cover .track-modal-cover-visual img');
const framesSeen = (page, loading) => page.evaluate((wanted) => (
  window.frontCoverFrames.filter((frame) => frame.loading === wanted).length), loading);

test('an album opened before its details are ready draws the card\'s picture and asks for no cover again', async ({ page }) => {
  const held = await mountWithHeldDetails(page, { cardShown: true });
  expect(held.coverRequests()).toBe(1);
  const cardPicture = await page.locator('#gallery-card-cover').getAttribute('src');
  expect(cardPicture).toMatch(/^blob:/u);

  await openAndWatchFrontCover(page);
  await expect(frontImage(page)).toHaveAttribute('src', cardPicture);
  await expect.poll(() => framesSeen(page, true)).toBeGreaterThan(3);
  const shown = await frontImage(page).elementHandle();

  held.release();
  await expect(page.locator('#track-modal-list')).toContainText('Hundred Years Have Passed');
  await expect.poll(() => framesSeen(page, false)).toBeGreaterThan(3);
  const frames = await page.evaluate(() => window.frontCoverFrames);
  expect(frames.filter((frame) => !frame.drawn)).toEqual([]);
  expect(await frontImage(page).evaluate((image, before) => image === before, shown)).toBe(true);
  expect(held.coverRequests()).toBe(1);
  // Only the card still holds the cache's copy, so the cache can drop it later.
  expect(await page.evaluate((url) => galleryCoverPreviewCache.objectUrlConsumerCounts.get(url), cardPicture)).toBe(1);
});

test('with no picture on hand the cover is asked for once and stays when the details arrive', async ({ page }) => {
  const held = await mountWithHeldDetails(page, { cardShown: false });
  expect(held.coverRequests()).toBe(0);

  await openAndWatchFrontCover(page);
  await expect.poll(() => page.evaluate(() => window.frontCoverFrames.at(-1).drawn)).toBe(true);
  expect(held.coverRequests()).toBe(1);
  const drawnFrom = await page.evaluate(() => window.frontCoverFrames.findIndex((frame) => frame.drawn));

  held.release();
  await expect(page.locator('#track-modal-list')).toContainText('Hundred Years Have Passed');
  await expect.poll(() => framesSeen(page, false)).toBeGreaterThan(3);
  const frames = await page.evaluate(() => window.frontCoverFrames);
  expect(frames.slice(drawnFrom).filter((frame) => !frame.drawn)).toEqual([]);
  expect(held.coverRequests()).toBe(1);
});

test('on a dense screen the picture drawn while loading still takes the sharp one', async ({ page }) => {
  const held = await mountWithHeldDetails(page, { cardShown: true });
  await page.evaluate(() => Object.defineProperty(window, 'devicePixelRatio', { configurable: true, value: 3 }));
  await openAndWatchFrontCover(page);
  held.release();
  await expect(page.locator('#track-modal-list')).toContainText('Hundred Years Have Passed');
  await expect(frontImage(page)).toHaveAttribute('src', /[?&]size=1000(?:&|$)/u);
  expect(held.coverRequests()).toBe(1);
});

test('the phone page header draws the picture on hand, and the address only when there is none', async ({ page }) => {
  const held = await mountWithHeldDetails(page, { cardShown: true });
  await page.setViewportSize({ width: 390, height: 800 });
  const shown = await page.evaluate((card) => {
    document.body.insertAdjacentHTML('beforeend', `<header id="mobile-page-header">
      <img id="mobile-page-cover" alt="" hidden><span id="mobile-page-collection-artwork"></span>
      <div class="gallery-bar__context"></div></header>`);
    // The album's own cover has scrolled above the page's top edge.
    document.getElementById('track-modal').hidden = false;
    document.getElementById('track-modal-cover').getBoundingClientRect = () => ({ bottom: -10 });
    const outlet = document.createElement('div');
    outlet.id = 'mobile-page-outlet';
    outlet.getBoundingClientRect = () => ({ top: 0 });
    document.body.append(outlet);
    const thumbnail = document.getElementById('mobile-page-cover');
    const cardPicture = document.getElementById('gallery-card-cover').getAttribute('src');
    const show = (album) => {
      mobilePageState.pages = album ? [{ kind: 'album', coverSrc: buildAlbumDisplayCoverUrl(album) }] : [];
      syncMobileAlbumHeader();
      syncMobileAlbumHeader();
      return {
        hidden: thumbnail.hidden, src: thumbnail.getAttribute('src'), named: thumbnail.getAttribute('data-production-cover-src'),
        held: galleryCoverPreviewCache.imageObjectUrls.get(thumbnail) || '',
        holders: galleryCoverPreviewCache.objectUrlConsumerCounts.get(cardPicture),
      };
    };
    return {
      onHand: show(card), other: show({ ...card, cover_ref: 'another-ref' }), again: show(card), closed: show(null),
    };
  }, singleCard);
  expect(shown.onHand.hidden).toBe(false);
  expect(shown.onHand.src).toBe(await page.locator('#gallery-card-cover').getAttribute('src'));
  expect(new URL(shown.onHand.named, secureOrigin).href).toBe(held.coverAddress);
  expect(shown.onHand).toMatchObject({ held: shown.onHand.src, holders: 2 });
  // Another album's cover by its address, and no cover at all: only the card still holds the picture.
  expect(shown.other.src).toContain('another-ref');
  expect(shown.other).toMatchObject({ held: '', holders: 1 });
  expect(shown.again).toMatchObject({ src: shown.onHand.src, holders: 2 });
  expect(shown.closed).toEqual({ hidden: true, src: null, named: null, held: '', holders: 1 });
  expect(held.coverRequests()).toBe(1);
});
