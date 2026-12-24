const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const repositoryRoot = path.join(__dirname, '..', '..');
const css = (file) => path.join(repositoryRoot, 'music_app/static/css', file);
const js = (file) => path.join(repositoryRoot, 'music_app/static/js', file);

// Desktop cards put the album's and the artist's Latin forms in dimmed parentheses after
// the original, and a title or artist line cut off by the card shows the app's HoverLabel instead of the browser's
// native tooltip.
const ALBUMS = [
  { title: '星の庭', titleLatin: 'Hoshi no niwa', artist: '月影', artistRomanized: 'Tsukikage', year: '2004' },
  { title: '冬の港に灯る、小さな窓の明かり', titleLatin: 'Fuyu no minato ni tomoru, chiisana mado no akari', artist: '月影', artistRomanized: 'Tsukikage', year: '2004' },
  { title: 'Kiss', titleLatin: '', artist: 'Northlight', artistRomanized: '', year: '2010' },
];

async function mountCards(page, { width = 1440, mobile = false } = {}) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<html><body style="margin:24px;background:#000;color:#eee;--panel:#1b1b1b;--muted:#999;--border:#444">
    <main id="artist-groups" style="display:grid;grid-template-columns:repeat(4, 240px);gap:24px"></main></body></html>`);
  for (const file of ['runtime/base-layout.css', 'runtime/alert-components.css', 'runtime/non-album-and-player.css', 'runtime/album-artbox-and-gallery-card.css',
    'gallery-main.css', 'button-component.css', 'mobile-layout.css', 'runtime/hover-label.css']) {
    await page.addStyleTag({ path: css(file) });
  }
  await page.evaluate((mobile) => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.usesMobilePageLayout = () => mobile;
  }, mobile);
  await page.addScriptTag({ path: js('button-component.js') });
  for (const file of ['alert-components.js', 'album-artbox.js', 'gallery-main-components.js', 'gallery-card-component.js', 'hover-label.js']) {
    await page.addScriptTag({ path: js(`runtime/${file}`) });
  }
  await page.evaluate((albums) => {
    document.getElementById('artist-groups').innerHTML = albums.map((album, index) => buildGalleryCardHtml({
      ...album, titleLatinLanguage: 'jpn', identity: `card-${index}`, renderKey: `card-${index}`, albumKey: `album-${index}`,
      albumVersionKey: `version-${index}`, albumFallback: '{}', trackCount: 9, lengthDisplay: '41m 12s', displayMode: 'cards',
      artboxHtml: '<span class="album-artbox album-artbox--ready" style="display:block;aspect-ratio:1;background:#345"></span>' })).join('');
  }, ALBUMS);
  return page.locator('#artist-groups .album-card');
}

const label = (page) => page.locator('.hover-label');

test('desktop cards show both Latin forms in parentheses and no native tooltip', async ({ page }) => {
  const cards = await mountCards(page);
  await expect(cards.nth(0).locator('.album-title')).toHaveText('星の庭 (Hoshi no niwa)');
  await expect(cards.nth(0).locator('.gallery-card__artist')).toHaveText('月影 (Tsukikage)');
  await expect(cards.nth(0).locator('.gallery-card__year')).toHaveText('· 2004');
  await expect(cards.nth(0).locator('.gallery-card__romanized')).toBeVisible();
  await expect(cards.nth(0).locator('.gallery-card__title-latin-inline')).toBeVisible();
  await expect(cards.nth(2).locator('.album-title')).toHaveText('Kiss');
  await expect(cards.locator('[title]')).toHaveCount(0);
  // Dimmed like the artist's Latin name.
  const [latin, title] = await cards.nth(0).locator('.album-title-button').evaluate((button) => [
    getComputedStyle(button.querySelector('.gallery-card__title-latin-inline')).color, getComputedStyle(button).color]);
  expect(latin).not.toBe(title);
});

test('a cut-off title shows the app-styled HoverLabel under it; a title that fits shows none', async ({ page }) => {
  const cards = await mountCards(page);
  const cut = cards.nth(1).locator('.album-title-button');
  expect(await cut.evaluate((node) => node.scrollHeight > node.clientHeight + 1)).toBe(true);
  await cut.hover();
  await expect(label(page)).toBeVisible();
  await expect(label(page)).toHaveText('冬の港に灯る、小さな窓の明かり (Fuyu no minato ni tomoru, chiisana mado no akari)');
  await expect(label(page)).toHaveAttribute('role', 'tooltip');
  const [titleBox, labelBox] = await Promise.all([cut.boundingBox(), label(page).boundingBox()]);
  expect(labelBox.y).toBeGreaterThanOrEqual(titleBox.y + titleBox.height);
  expect(labelBox.y - (titleBox.y + titleBox.height)).toBeLessThanOrEqual(8);
  expect(labelBox.x + labelBox.width).toBeLessThanOrEqual(1440);
  const look = await label(page).evaluate((node) => { const style = getComputedStyle(node);
    return { radius: style.borderTopLeftRadius, background: style.backgroundColor, size: style.fontSize, events: style.pointerEvents }; });
  expect(look).toEqual({ radius: '6px', background: expect.not.stringMatching(/rgba\(0, 0, 0, 0\)/), size: '11px', events: 'none' });
  await page.screenshot({ path: test.info().outputPath('u1-desktop-hover.png'), clip: { x: 0, y: 0, width: 1100, height: 560 } });

  await page.mouse.move(5, 5);
  await expect(label(page)).toBeHidden();
  await cards.nth(0).locator('.album-title-button').hover();
  await expect(label(page)).toBeHidden();
  await cards.nth(2).locator('.album-title-button').hover();
  await expect(label(page)).toBeHidden();
});

test('Settings "Exclude languages" hides the title\'s Latin form; a phone card shows none in its title', async ({ page }) => {
  let cards = await mountCards(page);
  await page.evaluate(() => document.documentElement.setAttribute('data-excluded-latin-languages', 'jpn'));
  await expect(cards.nth(0).locator('.album-title')).toHaveText('星の庭 (Hoshi no niwa)'); // text stays, it is only hidden
  await expect(cards.nth(0).locator('.gallery-card__title-latin-inline')).toBeHidden();
  cards = await mountCards(page, { width: 390, mobile: true });
  await expect(cards.nth(0).locator('.gallery-card__title-latin-inline')).toBeHidden();
});
