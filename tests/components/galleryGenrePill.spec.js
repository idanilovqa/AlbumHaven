// A genre pill shows only for a real genre, in the gallery header and on gallery cards.
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.join(path.resolve(__dirname, '../..'), 'music_app/static');

async function loadGalleryComponents(page) {
  await page.setContent('<div id="host"></div>');
  await page.addScriptTag({ content: 'window.escapeHtml = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c]));' });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/button-component.js') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/gallery-main-components.js') });
  for (const css of ['css/button-component.css', 'css/runtime/non-album-and-player.css', 'css/gallery-main.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, css) });
  }
}

test('no genre shows no genre pill and no placeholder text in the gallery header or on a card', async ({ page }) => {
  await loadGalleryComponents(page);
  await page.evaluate(() => {
    document.getElementById('host').innerHTML = buildGalleryBarHtml({
      contextKind: 'single-artist', artist: 'Unknown Artist', albumCount: 1,
      artist_musicbrainz: { country: 'Finland', genres: ['Genre unavailable'] },
    }) + buildGalleryCardInfoHtml({ title: 'Kingdom', artist: 'Unknown Artist', year: '2001', trackCount: 9 });
  });
  await expect(page.locator('.ui-metadata-pill--genre')).toHaveCount(0);
  await expect(page.getByText(/genre unavailable/i)).toHaveCount(0);
  await expect(page.locator('.ui-metadata-pill--country')).toHaveText('Finland');
});

test('a real genre still shows its pill in the gallery header and on a card', async ({ page }) => {
  await loadGalleryComponents(page);
  await page.evaluate(() => {
    document.getElementById('host').innerHTML = buildGalleryBarHtml({
      contextKind: 'single-artist', artist: 'Avlen', albumCount: 16,
      artist_musicbrainz: { country: 'Brazil', genres: ['power metal'] },
    }) + buildGalleryCardInfoHtml({ title: 'Amber Cry', artist: 'Avlen', year: '1993', trackCount: 10, genres: ['power metal'] });
  });
  // The bar also renders its phone summary, hidden on desktop; only what shows counts.
  const pills = page.locator('.ui-metadata-pill--genre:visible');
  await expect(pills).toHaveCount(2);
  await expect(pills.first()).toBeVisible();
  await expect(pills.nth(1)).toBeVisible();
  await expect(pills).toHaveText(['power metal', 'power metal']);
});

test('a card\'s genre pill sits on its tracks line, between the track count and the length, and leaves artist and year whole', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await loadGalleryComponents(page);
  await page.evaluate(() => {
    const card = (genre) => `<section class="album-card" data-gallery-display="cards" style="width:252px">${buildGalleryCardInfoHtml({
      title: 'Lanterns Over the Northern Gate', artist: '7 Shades of Ember', year: '2002', trackCount: 11, lengthDisplay: '36m 57s', genres: genre ? [genre] : [] })}</section>`;
    document.getElementById('host').innerHTML = card('heavy metal') + card('');
  });
  const [withGenre, without] = [page.locator('section.album-card').nth(0), page.locator('section.album-card').nth(1)];
  const artist = withGenre.locator('.gallery-card__artist');
  expect(await artist.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await expect(withGenre.locator('.gallery-card__metadata')).toHaveText(/^7 Shades of Ember\s*· 2002$/);
  await expect(withGenre.locator('.album-meta-row .ui-metadata-pill')).toHaveCount(0);
  const [meta, chips, tracks, pill, length] = await Promise.all(['.album-meta-row', '.chip-row', '.track-count', '.ui-metadata-pill--genre', '.album-length']
    .map((selector) => withGenre.locator(selector).boundingBox()));
  // One line under artist and year: the pill sits inside the tracks line, right of the count and left of the length.
  expect(pill.y).toBeGreaterThan(meta.y + meta.height - 1);
  expect(pill.y).toBeGreaterThanOrEqual(chips.y - 1);
  expect(pill.y + pill.height).toBeLessThanOrEqual(chips.y + chips.height + 1);
  expect(pill.x).toBeGreaterThanOrEqual(tracks.x + tracks.width);
  expect(pill.x + pill.width).toBeLessThanOrEqual(length.x);
  // So a card with a genre keeps the height of one without.
  const [cardWith, cardWithout] = await Promise.all([withGenre, without].map((card) => card.boundingBox()));
  expect(cardWith.height).toBe(cardWithout.height);
});
