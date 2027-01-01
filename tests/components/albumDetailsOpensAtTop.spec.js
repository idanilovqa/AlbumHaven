// Album Details opened after another one was scrolled down starts at its first song. A hidden window keeps the place its
// lists were scrolled to, so the next album would open where the last one was left.
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const origin = 'http://album-details-opens-at-top.test';
const album = (number, extra = {}) => ({
  key: `sample artist::sample album ${number}`,
  album_id: 40 + number,
  name: `Sample Album ${number}`,
  album_artist: 'Sample Artist',
  year: '2002',
  track_count: 60,
  tracks: Array.from({ length: 60 }, (_, index) => ({
    path: `album-${number}-track-${index + 1}`, title: `Album ${number} Song ${index + 1}`, track_number: index + 1, duration: 144,
  })),
  ...extra,
});

async function openPage(page) {
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  await page.setViewportSize({ width: 1100, height: 800 });
  await page.route(`${origin}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(`${origin}/album-details?**`, async (route) => {
    const details = await held;
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ok: true, album: details }) });
  });
  await page.route(`${origin}/`, (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html data-album-details-layout="classic_bar"><head></head><body>
      <div id="albums-scroll"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>
      <div class="track-modal" id="track-modal" hidden>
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
    'runtime/album-details-components.css', 'runtime/album-track-table.css', 'runtime/track-modal-and-lightbox.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', css) });
  }
  await page.addScriptTag({ path: path.join(staticRoot, 'js/button-component.js') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime-bundle.js') });
  return { answer: release };
}

// The window's scrollers, whichever of them this layout scrolls, and where the named song stands in the window.
const places = (page, song) => page.evaluate((title) => {
  const dialog = document.querySelector('#track-modal .track-modal-dialog');
  const list = document.getElementById('track-modal-list');
  const row = [...list.querySelectorAll('.album-track-table__row')].find((one) => one.textContent.includes(title));
  const [box, view, frame] = [row?.getBoundingClientRect(), list.getBoundingClientRect(), dialog.getBoundingClientRect()];
  return {
    scrolled: [dialog, list, document.getElementById('track-modal-cover')].map((scroller) => Math.round(scroller.scrollTop)),
    songInView: Boolean(box) && box.top >= Math.max(view.top, frame.top) - 1 && box.bottom <= Math.min(view.bottom, frame.bottom) + 1,
  };
}, song);

async function scrollTheSongsDown(page) {
  const list = page.locator('#track-modal-list');
  await expect(list).toContainText('Song 60');
  const box = await list.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + Math.min(box.height, 400) / 2);
  await page.mouse.wheel(0, 900);
  await expect.poll(async () => Math.max(...(await places(page, 'Album 1 Song 1')).scrolled), 'the wheel scrolled the songs').toBeGreaterThan(300);
  await expect(list.locator('.album-track-table__row').first(), 'the songs are rows this test can find').toContainText('Album 1 Song 1');
  expect((await places(page, 'Album 1 Song 1')).songInView, 'the first song is scrolled out of view').toBe(false);
}

for (const [name, next, shows] of [
  ['whose songs are already known', album(2), 'Album 2 Song 1'],
  // Without its songs it opens on a loading view, and its songs come with the details' answer. That view is short,
  // and a list emptied for it cannot stay scrolled: this case holds without any reset and only checks the opening.
  // On a phone the songs scroll with the page, and going back takes the album out of the page's scroller, which is
  // then empty (as read in mobile-navigation.js; no case here runs it).
  ['that first shows its loading view', album(2, { preview_only: true, tracks: [] }), 'Album 2 Song 1'],
]) {
  test(`after an album scrolled down was closed, an album ${name} opens at its first song`, async ({ page }) => {
    const details = await openPage(page);
    await page.evaluate((opened) => openTrackModal(opened), album(1));
    await scrollTheSongsDown(page);

    await page.evaluate(() => closeTrackModal());
    await expect(page.locator('#track-modal')).toBeHidden();
    await page.evaluate((opened) => openTrackModal(opened), next);
    await expect(page.locator('#track-modal')).toBeVisible();
    expect((await places(page, shows)).scrolled, 'nothing of the window is scrolled when it opens').toEqual([0, 0, 0]);
    details.answer(album(2));

    await expect(page.locator('#track-modal-list')).toContainText(shows);
    await expect(page.locator('#track-modal-title')).toContainText('Sample Album 2');
    expect(await places(page, shows), 'the first song is in view, nothing scrolled').toEqual({ scrolled: [0, 0, 0], songInView: true });
  });
}

test('the open album keeps the place its songs were scrolled to when its details answer', async ({ page }) => {
  const details = await openPage(page);
  await page.evaluate((opened) => openTrackModal(opened), album(1));
  await scrollTheSongsDown(page);
  const before = await places(page, 'Album 1 Song 1');

  await page.evaluate(() => { window.redraws = 0; const redraw = renderTrackModalRelease; renderTrackModalRelease = (...args) => { redraw(...args); window.redraws += 1; }; });
  details.answer(album(1, { musicbrainz_genres: ['art rock'] }));
  await expect.poll(() => page.evaluate(() => window.redraws), 'the details drew the window again').toBeGreaterThan(0);

  expect(await places(page, 'Album 1 Song 1'), 'the songs stay where they were scrolled to').toEqual(before);
});

// A window made smaller, or a screen turned, draws the open album again: that is no opening.
test('the open album keeps the place its songs were scrolled to when the window changes its size', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 760 });
  await openPage(page);
  await page.evaluate((opened) => openTrackModal(opened), album(1));
  await scrollTheSongsDown(page);
  const before = (await places(page, 'Album 1 Song 1')).scrolled;

  for (const size of [{ width: 1100, height: 640 }, { width: 960, height: 1100 }]) {
    await page.setViewportSize(size);
    // Two frames: whatever a resize draws again has drawn.
    await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    const now = (await places(page, 'Album 1 Song 1')).scrolled;
    expect(Math.max(...now), `${size.width}x${size.height}: the songs are still scrolled down`).toBeGreaterThan(300);
    expect(now, `${size.width}x${size.height}: every scroller where it was`).toEqual(before);
  }
});
