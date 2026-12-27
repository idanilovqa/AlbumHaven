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

// On the web the cover warning is the same glyph at rest. Under the pointer, or with keyboard focus on the card, it
// grows its frame, fill and name out from itself and shrinks back; the glyph does not move.
async function mountDesktopCard(page) {
  await page.setViewportSize({ width: 1200, height: 700 });
  await page.setContent(`<html data-library-source-icons="true"><body style="margin:40px;background:#000;color:#fff;--panel:#1b1b1b;--muted:#999">
    <main id="gallery-fixture" style="width:240px"></main></body></html>`);
  for (const file of ['runtime/alert-components.css', 'runtime/non-album-and-player.css', 'runtime/album-artbox-and-gallery-card.css', 'gallery-main.css', 'button-component.css']) {
    await page.addStyleTag({ path: css(file) });
  }
  await page.evaluate(() => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.usesMobilePageLayout = () => false;
  });
  await page.addScriptTag({ path: js('button-component.js') });
  for (const file of ['alert-components.js', 'album-artbox.js', 'gallery-main-components.js', 'gallery-card-component.js']) {
    await page.addScriptTag({ path: js(`runtime/${file}`) });
  }
  await page.evaluate(() => {
    document.getElementById('gallery-fixture').innerHTML = buildGalleryCardHtml({
      identity: 'card-0', renderKey: 'card-0', albumKey: 'album-0', albumVersionKey: 'version-0', albumFallback: '{}',
      title: 'The Quiet Hours', artist: 'Northlight', year: '2020', trackCount: 9, lengthDisplay: '41m 12s', displayMode: 'cards',
      sourceCategories: ['main', 'hoard'], hasDuplicateFiles: true,
      artboxHtml: '<span class="album-artbox album-artbox--ready" style="display:block;width:100%;aspect-ratio:1;background:#ddd"></span>' });
  });
  return page.locator('.album-card');
}

function readBadge(badge) {
  return badge.evaluate((element) => {
    const box = (node) => { const { left, right, top, bottom, width, height } = node.getBoundingClientRect(); return { left, right, top, bottom, width, height }; };
    const style = getComputedStyle(element);
    const text = element.querySelector('.small-alert__text');
    const clear = (color) => /^rgba\(.*, 0\)$|^transparent$/.test(color);
    return {
      box: box(element), glyph: box(element.querySelector('svg')), text: box(text),
      framed: /inset/.test(style.boxShadow) && !/^rgba\(0, 0, 0, 0\)[^,]*inset/.test(style.boxShadow), shadow: style.boxShadow, filled: !clear(style.backgroundColor),
      halo: getComputedStyle(element.querySelector('.small-alert__icon')).filter,
      textColor: getComputedStyle(text).color, fill: style.backgroundColor,
      transition: [style.transitionProperty, style.transitionDuration],
    };
  });
}
const settled = async (badge, width) => expect.poll(async () => width((await readBadge(badge)).box.width), { timeout: 3000 }).toBe(true);

for (const [name, label, anchoredEdge] of [['the cover warning', 'Duplicate files', 'right']]) {
  test(`on the web ${name} is its glyph alone at rest and grows its frame, fill and name under the pointer`, async ({ page }) => {
    const card = await mountDesktopCard(page);
    const badge = card.getByRole('button', { name: label, exact: true });
    await card.locator('.album-title-button').hover();
    await expect(badge).toHaveClass(/small-alert--glyph/);
    const rest = await readBadge(badge);
    // At rest: no frame, no fill, the phone's glyph size, the dark halo.
    expect(rest).toMatchObject({ framed: false, filled: false });
    expect([Math.round(rest.box.width), Math.round(rest.box.height)]).toEqual([24, 24]);
    expect([Math.round(rest.glyph.width), Math.round(rest.glyph.height)]).toEqual([14, 14]);
    expect(rest.halo).toContain('drop-shadow');
    // One motion for the width, the frame and the fill.
    expect(rest.transition[0]).toMatch(/max-width.*background-color.*box-shadow/);
    expect(rest.transition[1]).toMatch(/^0\.18s/);

    await badge.hover();
    await settled(badge, (width) => width > 60);
    await expect.poll(async () => (await readBadge(badge)).framed).toBe(true);
    const open = await readBadge(badge);
    expect(open).toMatchObject({ framed: true, filled: true });
    // The name is whole inside the frame and is not the fill's colour.
    await expect(badge.locator('.small-alert__text')).toHaveText(label);
    expect(open.text.left).toBeGreaterThanOrEqual(open.box.left);
    expect(open.text.right).toBeLessThanOrEqual(open.box.right);
    expect(open.textColor).not.toBe(open.fill);
    // The glyph kept its size and place; the frame grew from it, away from the edge the card anchors.
    expect(Math.abs(open.glyph.left - rest.glyph.left)).toBeLessThanOrEqual(1);
    expect(Math.abs(open.glyph.top - rest.glyph.top)).toBeLessThanOrEqual(1);
    expect(Math.round(open.glyph.width)).toBe(14);
    expect(Math.abs(open.box[anchoredEdge] - rest.box[anchoredEdge])).toBeLessThanOrEqual(1);
    expect(Math.round(open.box.height)).toBe(24);

    // Away again: the glyph alone, where it was.
    await card.locator('.album-title-button').hover();
    await settled(badge, (width) => Math.round(width) === 24);
    await expect.poll(async () => (await readBadge(badge)).framed).toBe(false);
    const back = await readBadge(badge);
    expect(back).toMatchObject({ framed: false, filled: false });
    expect(Math.abs(back.glyph.left - rest.glyph.left)).toBeLessThanOrEqual(1);
  });
}

test('on the web a press does not pin a glyph open, keyboard focus on the card opens it, and reduced motion keeps both states without animation', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const card = await mountDesktopCard(page);
  const badge = card.getByRole('button', { name: 'Duplicate files', exact: true });
  await card.locator('.album-title-button').hover();
  const rest = await readBadge(badge);
  expect(rest.transition[1]).toMatch(/^0s/);
  expect(rest).toMatchObject({ framed: false, filled: false });
  await card.locator('.album-card__artbox-trigger').focus();
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.press('Tab');
  await expect(card.locator('.album-card__artbox-trigger')).toBeFocused();
  const focused = await readBadge(badge);
  expect(focused).toMatchObject({ framed: true, filled: true });
  expect(focused.box.width).toBeGreaterThan(60);
  expect(Math.abs(focused.glyph.left - rest.glyph.left)).toBeLessThanOrEqual(1);
  await badge.dispatchEvent('click');
  await expect(badge).not.toHaveClass(/is-expanded/);
});
