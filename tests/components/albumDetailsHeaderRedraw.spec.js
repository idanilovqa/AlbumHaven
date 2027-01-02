// Album Details opens from the gallery's copy and is drawn again when its details answer. An unchanged header keeps
// its elements (Close stays under the pointer), and a "…" genre list the user opened stays open, in place.
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const origin = 'http://album-details-header-redraw.test';
// More than the header's line holds.
const GENRES = ['art rock', 'dream pop', 'electronic', 'folk', 'house', 'jazz', 'krautrock', 'noise pop', 'alternative dance',
  'progressive electronic', 'psychedelic rock', 'neoclassical darkwave', 'atmospheric black metal', 'experimental rock',
  'symphonic metal', 'traditional folk', 'chamber pop', 'drum and bass'];
const card = {
  key: 'sample artist::sample album',
  album_id: 41,
  name: 'Sample Album',
  album_artist: 'Sample Artist',
  year: '2002',
  track_count: 1,
  tracks: [{ path: 'track-1', title: 'Sample Track', track_number: 1, duration: 144 }],
  musicbrainz_genres: GENRES,
};

// Opens the album from its card and holds the details request; `answer` lets it through with these details.
async function openFromCard(page, album = card) {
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
    'runtime/album-details-components.css', 'runtime/track-modal-and-lightbox.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', css) });
  }
  await page.addScriptTag({ path: path.join(staticRoot, 'js/button-component.js') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime-bundle.js') });
  await page.evaluate((opened) => {
    window.redraws = 0;
    const redraw = renderTrackModalRelease;
    renderTrackModalRelease = (...args) => { redraw(...args); window.redraws += 1; };
    openTrackModal(opened);
  }, album);
  const header = page.locator('#track-modal .album-details-header');
  return {
    close: header.locator('#track-modal-close'),
    list: header.locator('.album-details-header__genres'),
    more: header.locator('[data-metadata-pill-more]'),
    popover: header.locator('.ui-metadata-pill-popover'),
    title: header.locator('#track-modal-title'),
    async answer(changes = {}) {
      const redraws = await page.evaluate(() => window.redraws);
      release({ ...card, library_root_category: album.library_root_category, ...changes });
      await expect.poll(() => page.evaluate(() => window.redraws)).toBe(redraws + 1);
    },
  };
}

// How many genres the header's line shows: at least one, and not all.
async function shownGenres(details) {
  const count = await details.list.locator(':scope > .ui-metadata-pill--genre:visible').count();
  expect(count).toBeGreaterThan(0);
  expect(count).toBeLessThan(GENRES.length);
  return count;
}

const boxes = (details) => Promise.all([details.list.boundingBox(), details.popover.boundingBox()]);

test('an unchanged header with genres keeps Close and an open genre list when the details answer', async ({ page }) => {
  const details = await openFromCard(page);
  const close = await details.close.elementHandle();
  await details.more.click();
  const rest = await details.popover.locator('.ui-metadata-pill').allTextContents();
  expect(rest).toEqual(GENRES.slice(await shownGenres(details)));
  const before = await boxes(details);

  await details.answer();

  await expect(details.popover).toBeVisible();
  expect(await details.popover.locator('.ui-metadata-pill').allTextContents()).toEqual(rest);
  expect(await boxes(details)).toEqual(before);
  await expect(details.more).toBeFocused();
  expect(await close.evaluate((element) => element.isConnected), 'Close keeps its element').toBe(true);
  await details.more.click();
  await expect(details.popover).toHaveCount(0);
});

for (const [name, album, changes, title] of [
  // As wide as the old year: the genres follow the title on its line, so a longer title would move them.
  ['whose year changed', card, { year: '2003' }, '2003'],
  // Its source badge is drawn in the header and moved onto the art, so its header is always rebuilt.
  // A card without its tracks opens on a loading header.
  ['after the loading header', { ...card, preview_only: true, tracks: [] }, {}, 'Sample Album'],
  ['of a Hoard album', { ...card, library_root_category: 'hoard' }, {}, 'Sample Album'],
]) {
  test(`the rebuilt header ${name} keeps the open genre list, its place and its focus`, async ({ page }) => {
    const details = await openFromCard(page, album);
    const shownTitle = await details.title.elementHandle();
    await details.more.click();
    const before = await boxes(details);

    await details.answer(changes);

    await expect(details.title).toContainText(title);
    expect(await shownTitle.evaluate((element) => element.isConnected), 'the header was rebuilt').toBe(false);
    await expect(details.popover).toBeVisible();
    expect(await details.popover.locator('.ui-metadata-pill').allTextContents()).toEqual(GENRES.slice(await shownGenres(details)));
    expect(await boxes(details)).toEqual(before);
    await expect(details.more).toBeFocused();
    await details.more.click();
    await expect(details.popover).toHaveCount(0);
  });
}

// A title too long ends after a whole word, with "…" a
// space apart, and hovering it shows all of it. A redraw with the same details keeps Close, and another width fits it again.
test('a long title ends after a whole word, shows itself whole on hover, and its edition is a tab', async ({ page }) => {
  const name = 'Songs of the Quiet Harbour and Its Lantern Keepers in the Long Winter of the Northern Lights, Volume Two';
  const album = { ...card, display_title: name, display_edition: '20th Anniversary Edition Remix' };
  const details = await openFromCard(page, album);
  await details.answer({ display_title: name, display_edition: album.display_edition });
  // One edition alone: one tab that names it, selected, and no label for it in the header.
  await expect(page.locator('#track-modal-tabs [role="tab"]')).toHaveText(['20th Anniversary Edition Remix - 2002']);
  await expect(page.locator('#track-modal-tabs [role="tab"]')).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('#track-modal .album-details-header__tag')).toHaveCount(0);
  await expect(page.locator('#track-modal .album-details-header')).not.toContainText('Anniversary');
  const whole = `Sample Artist • ${name} • 2002`;
  await expect(details.title).toHaveText(whole);
  const cut = () => details.title.evaluate((title) => {
    const rest = title.querySelector('.album-details-header__rest');
    if (!rest) return null;
    const range = document.createRange();
    range.setStart(title, 0);
    range.setEndBefore(rest);
    const shown = range.toString();
    const last = range.getBoundingClientRect().right;
    const dots = rest.getBoundingClientRect();
    return { shown, gap: parseFloat(getComputedStyle(rest, '::before').marginInlineStart), dotsEnd: dots.right, last,
      end: title.getBoundingClientRect().right, overflow: title.scrollWidth - title.clientWidth };
  });
  const first = await cut();
  expect(whole.startsWith(first.shown)).toBe(true);
  expect(whole[first.shown.length], 'cut after a whole word').toBe(' ');
  expect(first.gap).toBeGreaterThanOrEqual(4);
  expect(first.dotsEnd).toBeLessThanOrEqual(first.end + 0.5);
  expect(first.overflow).toBeLessThanOrEqual(1);
  await details.title.hover();
  await expect(page.locator('.hover-label')).toHaveText(whole);

  const close = await details.close.elementHandle();
  await page.evaluate(() => renderTrackModalRelease(state.modalReleases[state.modalReleaseIndex || 0]));
  expect(await close.evaluate((element) => element.isConnected), 'the same header was rebuilt').toBe(true);
  expect((await cut()).shown).toBe(first.shown);

  await page.setViewportSize({ width: 700, height: 800 });
  await expect.poll(async () => (await cut()).shown.length).toBeLessThan(first.shown.length);
  await page.setViewportSize({ width: 1100, height: 800 });
  await expect.poll(async () => (await cut()).shown).toBe(first.shown);
});

test('details with other genres draw the list again, closed', async ({ page }) => {
  const details = await openFromCard(page);
  await details.more.click();
  await expect(details.popover).toBeVisible();

  const genres = ['ambient', ...GENRES];
  await details.answer({ musicbrainz_genres: genres });

  await expect(details.popover).toHaveCount(0);
  const shown = await shownGenres(details);
  await expect(details.list.locator('.ui-metadata-pill--genre:visible')).toHaveText(genres.slice(0, shown));
  await details.more.click();
  await expect(details.popover.locator('.ui-metadata-pill')).toHaveText(genres.slice(shown));
});
