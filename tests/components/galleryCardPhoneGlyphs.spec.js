const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const repositoryRoot = path.join(__dirname, '..', '..');
const css = (file) => path.join(repositoryRoot, 'music_app/static/css', file);
const js = (file) => path.join(repositoryRoot, 'music_app/static/js', file);

// D2 rows 38 and 39: on a phone card or list row the library source is its glyph alone over
// the cover's top-left corner and the cover warning its triangle alone at the cover's bottom-right, smaller, with no
// frame, fill or outline; nothing of either stays in the card's text.
async function mountPhoneCards(page, mode, { missing = false } = {}) {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.setContent(`<html data-library-source-icons="true"><body style="margin:8px;background:#000;color:#fff;--panel:#1b1b1b;--muted:#999">
    <main id="gallery-fixture" style="width:${mode === 'cards' ? 118 : 374}px"></main></body></html>`);
  for (const file of ['runtime/alert-components.css', 'runtime/non-album-and-player.css', 'runtime/album-artbox-and-gallery-card.css', 'gallery-main.css', 'button-component.css', 'mobile-layout.css']) {
    await page.addStyleTag({ path: css(file) });
  }
  await page.evaluate(() => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.usesMobilePageLayout = () => true;
  });
  await page.addScriptTag({ path: js('button-component.js') });
  for (const file of ['alert-components.js', 'album-artbox.js', 'gallery-main-components.js', 'gallery-card-component.js']) {
    await page.addScriptTag({ path: js(`runtime/${file}`) });
  }
  await page.evaluate(([displayMode, missing]) => {
    const artboxHtml = missing
      ? buildAlbumArtboxHtml({ state: 'missing', label: 'The Quiet Hours artwork unavailable. Album not found.',
        actionHtml: buildSmallAlertHtml({ severity: 'error', message: 'Album not found' }) })
      : '<span class="album-artbox album-artbox--ready" style="display:block;width:100%;height:100%;background:#ddd"></span>';
    document.getElementById('gallery-fixture').innerHTML = buildGalleryCardHtml({
      identity: 'card-0', renderKey: 'card-0', albumKey: 'album-0', albumVersionKey: 'version-0', albumFallback: '{}',
      title: 'The Quiet Hours', artist: 'Northlight', year: '2020', trackCount: 9, lengthDisplay: '41m 12s', displayMode,
      ratingHtml: '<div class="rating-row" data-rating-value="4"><span class="rating-text">4/10</span></div>',
      sourceCategories: ['main', 'hoard'], hasDuplicateFiles: true,
      artboxHtml });
  }, [mode, missing]);
  return page.locator('.album-card');
}

const frame = (locator) => locator.evaluate((node) => {
  const style = getComputedStyle(node);
  const icon = node.querySelector('.small-alert__icon').getBoundingClientRect();
  // The drawing fills its 14px icon box, so it sits in the glyph's exact center.
  const svg = node.querySelector('svg').getBoundingClientRect();
  return { border: style.borderTopWidth, background: style.backgroundColor, shadow: style.boxShadow, icon: Math.round(icon.width), svg: Math.round(svg.width) };
});

for (const mode of ['cards', 'list']) {
  test(`phone ${mode}: the source is a frameless glyph at the cover's top-left, the warning a bare triangle at its bottom-right`, async ({ page }) => {
    const card = await mountPhoneCards(page, mode);
    const hoard = card.getByRole('button', { name: 'Hoard', exact: true });
    const warning = card.getByRole('button', { name: 'Duplicate files', exact: true });
    await expect(hoard).toHaveCount(1);
    await expect(hoard).toBeVisible();
    await expect(warning).toBeVisible();
    // Nothing of the source or the warning stays in the card's text.
    await expect(card.locator('.gallery-card-info .gallery-source-action')).toHaveCount(0);

    const cover = await card.locator('.album-card__artbox-trigger').boundingBox();
    const glyph = await hoard.boundingBox();
    const triangle = await warning.boundingBox();
    expect(glyph.x - cover.x).toBeGreaterThanOrEqual(0);
    expect(glyph.x - cover.x).toBeLessThanOrEqual(4);
    expect(glyph.y - cover.y).toBeGreaterThanOrEqual(0);
    expect(glyph.y - cover.y).toBeLessThanOrEqual(4);
    expect(cover.x + cover.width - (triangle.x + triangle.width)).toBeGreaterThanOrEqual(0);
    expect(cover.x + cover.width - (triangle.x + triangle.width)).toBeLessThanOrEqual(4);
    expect(cover.y + cover.height - (triangle.y + triangle.height)).toBeGreaterThanOrEqual(0);
    expect(cover.y + cover.height - (triangle.y + triangle.height)).toBeLessThanOrEqual(4);

    for (const marker of [hoard, warning]) {
      expect(await frame(marker)).toEqual({ border: '0px', background: 'rgba(0, 0, 0, 0)', shadow: 'none', icon: 14, svg: 14 });
      const box = await marker.boundingBox();
      expect([Math.round(box.width), Math.round(box.height)]).toEqual([24, 24]);
    }
    await page.screenshot({ path: test.info().outputPath(`r38-39-${mode}.png`), clip: { x: 0, y: 0, width: 390, height: Math.ceil((await card.boundingBox()).height + 16) } });
  });
}

for (const mode of ['cards', 'list']) {
  test(`phone ${mode}: a missing album's triangle sits right above its "Album not found" alert, inside the cover`, async ({ page }) => {
    const card = await mountPhoneCards(page, mode, { missing: true });
    const [cover, triangle, notFound] = await Promise.all([card.locator('.album-card__artbox-trigger').boundingBox(),
      card.getByRole('button', { name: 'Duplicate files', exact: true }).boundingBox(), card.locator('.album-artbox__action .small-alert').boundingBox()]);
    expect(triangle.y).toBeGreaterThanOrEqual(cover.y);
    expect(triangle.y + triangle.height).toBeLessThanOrEqual(notFound.y);
    expect(cover.x + cover.width - (triangle.x + triangle.width)).toBeLessThanOrEqual(4);
  });
}

test('desktop cards keep the framed SmallAlert badge, shown on hover', async ({ page }) => {
  await page.setContent('<main id="gallery-fixture" style="width:240px"></main>');
  await page.addStyleTag({ path: css('runtime/alert-components.css') });
  await page.evaluate(() => { window.escapeHtml = (value) => String(value ?? ''); window.usesMobilePageLayout = () => false; });
  for (const file of ['alert-components.js', 'gallery-main-components.js', 'gallery-card-component.js']) {
    await page.addScriptTag({ path: js(`runtime/${file}`) });
  }
  await page.evaluate(() => {
    document.getElementById('gallery-fixture').innerHTML = buildGalleryCardHtml({ title: 'Desk', albumKey: 'a', sourceCategories: ['hoard'],
      hasDuplicateFiles: true, artboxHtml: '<span></span>' });
  });
  await expect(page.locator('.gallery-source-action.small-alert--glyph')).toHaveCount(0);
});
