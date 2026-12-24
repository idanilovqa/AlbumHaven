// Genre pill lists (cards, Album Details): compact whole pills on one line, at most four, then a "…" pill that
// opens the rest over the surface without moving or growing anything; phone cards line their genres up.
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.join(path.resolve(__dirname, '../..'), 'music_app/static');
const GENRES = ['electronic', 'art pop', 'house', 'dance-pop', 'experimental', 'pop', 'alternative dance', 'diva house',
  'downtempo', 'electro', 'leftfield', 'tribal house', 'deep house', 'idm', 'rock', 'synth-pop', 'trip hop'];

async function mount(page, { width, height = 900, phone = false }) {
  await page.setViewportSize({ width, height });
  const url = 'http://metadata-pill-list.test/';
  await page.route(url, (route) => route.fulfill({ contentType: 'text/html', body: `<!doctype html>
    <html data-appearance-mode="dark" data-appearance-palette="solid-black" data-library-source-icons="true">
    <body style="margin:20px;--panel:#141414;--text:#eee;--muted:#999;--border:#333;background:#000"><main id="host"></main></body></html>` }));
  await page.goto(url);
  const css = ['runtime/alert-components.css', 'runtime/non-album-and-player.css', 'runtime/album-artbox-and-gallery-card.css',
    'gallery-main.css', 'button-component.css', 'appearance-backgrounds.css', 'runtime/album-details-components.css'];
  if (phone) css.push('mobile-layout.css');
  for (const file of css) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  await page.addScriptTag({ content: `window.escapeHtml = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c]));
    window.usesMobilePageLayout = () => ${phone};` });
  for (const file of ['alert-components.js', 'album-artbox.js', 'gallery-main-components.js', 'gallery-card-component.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
  }
  // The app's document click handler owns this delegation (bootstrap-gallery-event-handlers.js).
  await page.evaluate(() => document.addEventListener('click', (event) => {
    const more = event.target.closest('[data-metadata-pill-more]');
    if (more) toggleMetadataPillPopover(more);
  }));
}

async function mountCards(page, cards, { columns, cardWidth, align = 'stretch' }) {
  await page.evaluate(({ cards, columns, cardWidth, align }) => {
    const cardHtml = (config) => buildGalleryCardHtml({ trackCount: 11, lengthDisplay: '46m 10s',
      artboxHtml: '<span class="album-artbox album-artbox--ready" style="display:block;aspect-ratio:1"></span>', ...config });
    host.style.cssText = `display:grid;grid-template-columns:repeat(${columns}, ${cardWidth}px);gap:12px;align-items:${align}`;
    host.innerHTML = cards.map(({ rating, ...config }) => cardHtml({ ...config, ratingHtml: rating ? buildGalleryRatingHtml({ value: rating }) : '' })).join('');
    // Natural heights, as the virtual grid measures a card before giving its row one height.
    if (align === 'start') host.querySelectorAll('section.album-card').forEach((card) => { card.style.height = 'auto'; });
    fitMetadataPillLists(host);
  }, { cards, columns, cardWidth, align });
}

const box = (locator) => locator.evaluate((node) => { const r = node.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height, right: r.right, bottom: r.bottom }; });

test('a card shows whole compact genre pills on its tracks line, at most four, then "…", keeping its height', async ({ page }) => {
  await mount(page, { width: 1440 });
  await mountCards(page, [
    { title: 'Debut', artist: 'Avlen', year: '1993', genres: GENRES },
    { title: 'Utopia', artist: 'Avlen', year: '2017', genres: ['art pop', 'electronic'] },
    { title: 'Vespertine', artist: 'Avlen', year: '2001' },
  ], { columns: 3, cardWidth: 252, align: 'start' });
  const [debut, utopia, plain] = [0, 1, 2].map((index) => page.locator('section.album-card').nth(index));
  const shown = debut.locator('.ui-metadata-pill--genre:visible');
  const count = await shown.count();
  // The tracks line leaves room for one or two whole pills beside the count and the length.
  expect(count).toBeGreaterThanOrEqual(1);
  expect(count).toBeLessThanOrEqual(4);
  const more = debut.getByRole('button', { name: 'Show all 17 genres' });
  await expect(more).toBeVisible();
  const list = await box(debut.locator('.ui-metadata-pill-list'));
  for (const pill of [...await shown.all(), more]) {
    const b = await box(pill);
    expect(Math.abs(b.y + b.h / 2 - (list.y + list.h / 2))).toBeLessThanOrEqual(1);
    expect(b.right).toBeLessThanOrEqual(list.right + 0.5);
    expect(await pill.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
    expect(b.h).toBeLessThanOrEqual(15);
  }
  await expect(utopia.locator('.ui-metadata-pill--genre:visible')).toHaveText(['art pop', 'electronic']);
  await expect(utopia.locator('[data-metadata-pill-more]')).toBeHidden();
  // U17: the genres sit on the tracks line, between the track count and the length, so the card keeps the height
  // of a card without genres and nothing stands above them.
  const [count_, length, line] = await Promise.all(['.track-count', '.album-length', '.gallery-card__genre']
    .map((selector) => box(debut.locator(selector))));
  expect(Math.abs(line.y + line.h / 2 - (count_.y + count_.h / 2))).toBeLessThanOrEqual(1);
  expect(line.x).toBeGreaterThan(count_.right);
  expect(line.right).toBeLessThan(length.x);
  expect(line.h).toBeLessThanOrEqual(15);
  const infoHeight = async (card) => (await box(card.locator('.gallery-card-info'))).h;
  expect(Math.abs(await infoHeight(debut) - await infoHeight(plain))).toBeLessThanOrEqual(0.5);
  expect(Math.abs((await box(debut)).h - (await box(plain)).h), 'the same card height, to the pixel').toBeLessThanOrEqual(0.5);
});

test('cards in a row line their genre lines up at the bottom, a taller card beside them or not', async ({ page }) => {
  await mount(page, { width: 1440 });
  await mountCards(page, [
    { title: 'Debut', artist: 'Avlen', year: '1993', genres: GENRES, rating: 4 },
    { title: 'Post', artist: 'Avlen', year: '1995', genres: GENRES.slice(0, 3), sourceCategories: ['hoard'] },
  ], { columns: 2, cardWidth: 252 });
  const lines = page.locator('.gallery-card__genre');
  const [first, second] = [await box(lines.nth(0)), await box(lines.nth(1))];
  expect(Math.abs(first.y - second.y)).toBeLessThanOrEqual(0.5);
});

test('"…" opens the rest over the card in its own colour, and no card moves or grows', async ({ page }) => {
  await mount(page, { width: 1440 });
  await mountCards(page, [
    { title: 'Debut', artist: 'Avlen', year: '1993', genres: GENRES },
    { title: 'Post', artist: 'Avlen', year: '1995', genres: GENRES.slice(0, 6) },
  ], { columns: 2, cardWidth: 252 });
  const cards = page.locator('section.album-card');
  const before = await Promise.all([0, 1].map((index) => box(cards.nth(index))));
  const debut = cards.nth(0);
  const shownCount = await debut.locator('.ui-metadata-pill-list > .ui-metadata-pill--genre:visible').count();
  const more = debut.getByRole('button', { name: 'Show all 17 genres' });
  await more.click();
  const popover = debut.locator('.ui-metadata-pill-popover');
  await expect(popover).toBeVisible();
  await expect(more).toHaveAttribute('aria-expanded', 'true');
  await expect(popover.locator('.ui-metadata-pill--genre')).toHaveText(GENRES.slice(shownCount));
  expect(await Promise.all([0, 1].map((index) => box(cards.nth(index))))).toEqual(before);
  const [cardBox, popoverBox] = [await box(debut), await box(popover)];
  expect(popoverBox.x).toBeGreaterThanOrEqual(cardBox.x);
  expect(popoverBox.right).toBeLessThanOrEqual(cardBox.right);
  expect(popoverBox.y).toBeGreaterThanOrEqual(cardBox.y);
  expect(popoverBox.bottom).toBeLessThanOrEqual((await box(more)).y);
  expect(await popover.evaluate((node) => getComputedStyle(node).backgroundColor))
    .toBe(await debut.evaluate((node) => getComputedStyle(node).backgroundColor));
  await more.click();
  await expect(popover).toHaveCount(0);
  await expect(more).toHaveAttribute('aria-expanded', 'false');
});

test('the Album Details header keeps its genres on one line; "…" opens the rest below without moving it', async ({ page }) => {
  await mount(page, { width: 1440 });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/album-details-components.js') });
  await page.evaluate((genres) => {
    host.style.cssText = 'width:820px;background:var(--panel)';
    host.innerHTML = `${buildAlbumDetailsHeaderHtml({ layout: 'classic_bar', artist: 'Avlen', album: 'Medulla', year: '2004', releaseType: 'Album', genres })}<p id="below">Tracks</p>`;
    fitMetadataPillLists(host);
  }, GENRES.slice(0, 11));
  const header = page.locator('.album-details-header');
  const list = page.locator('.album-details-header__genres');
  const middles = await list.locator('> .ui-metadata-pill:visible').evaluateAll((pills) => pills.map((pill) => {
    const r = pill.getBoundingClientRect(); return r.top + r.height / 2; }));
  expect(middles.length).toBeGreaterThanOrEqual(4);
  expect(Math.max(...middles) - Math.min(...middles)).toBeLessThanOrEqual(1);
  expect(await list.locator('.ui-metadata-pill--genre:visible').count()).toBe(4);
  const [headerBefore, belowBefore] = [await box(header), await box(page.locator('#below'))];
  await page.getByRole('button', { name: 'Show all 11 genres' }).click();
  const popover = list.locator('.ui-metadata-pill-popover');
  await expect(popover.locator('.ui-metadata-pill--genre')).toHaveCount(7);
  expect((await box(popover)).y).toBeGreaterThan((await box(list)).bottom);
  expect(await box(header)).toEqual(headerBefore);
  expect(await box(page.locator('#below'))).toEqual(belowBefore);
});

test('the "…" pill keeps its own colours on hover in a palette', async ({ page }) => {
  await mount(page, { width: 1440 });
  await page.evaluate((genres) => {
    host.innerHTML = `<div style="width:400px">${buildMetadataPillListHtml(genres, { side: 'below' })}</div>`;
    fitMetadataPillLists(host);
  }, GENRES.slice(0, 8));
  const more = page.locator('[data-metadata-pill-more]');
  const rest = await more.evaluate((node) => getComputedStyle(node).backgroundColor);
  await more.hover();
  await expect.poll(() => more.evaluate((node) => getComputedStyle(node).backgroundColor)).toBe(rest);
});

// U17 on a phone grid: the genres sit on the card's bottom line, beside the length, so a card with genres is as tall
// as the same card without, to the pixel; the pill gives way first, never the track count, the length or the icon.
for (const cardWidth of [112, 170]) {
  test(`a ${cardWidth} px phone card keeps its no-genre height with its genres on its bottom line`, async ({ page }) => {
    await mount(page, { width: 390, height: 844, phone: true });
    const twins = [{ rating: 4 }, { sourceCategories: ['hoard'] }, {}];
    await mountCards(page, twins.flatMap((config, index) => [
      { title: `Genres ${index}`, artist: 'Avlen', year: '1993', genres: GENRES, ...config },
      { title: `Plain ${index}`, artist: 'Avlen', year: '1993', ...config },
    ]), { columns: 2, cardWidth, align: 'start' });
    const cards = page.locator('section.album-card');
    for (let index = 0; index < twins.length; index += 1) {
      const [withGenres, plain] = [cards.nth(index * 2), cards.nth(index * 2 + 1)];
      expect(Math.abs((await box(withGenres)).h - (await box(plain)).h), `twin ${index}: same height`).toBeLessThanOrEqual(0.5);
      const [line, length, tracks] = await Promise.all(['.gallery-card__genre', '.album-length', '.track-count']
        .map((selector) => box(withGenres.locator(selector))));
      // The pills rise from the line's bottom edge, which the length sits on.
      expect(Math.abs(line.bottom - length.bottom), `twin ${index}: on the length line`).toBeLessThanOrEqual(1);
      expect(line.right, `twin ${index}: left of the length`).toBeLessThanOrEqual(length.x + 0.5);
      // Track count and length keep their whole text.
      for (const text of [withGenres.locator('.album-length'), withGenres.locator('.track-count')]) {
        expect(await text.evaluate((node) => node.scrollWidth <= node.clientWidth + 0.5)).toBe(true);
      }
      expect(tracks.w).toBeGreaterThan(0);
      const icon = withGenres.locator('.gallery-card__source-actions--details');
      if (await icon.count()) expect(line.x).toBeGreaterThanOrEqual((await box(icon)).right - 0.5);
      // Whatever of the list is drawn stays inside the line.
      for (const pill of await withGenres.locator('.ui-metadata-pill-list > .ui-metadata-pill:visible').all()) {
        const pillBox = await box(pill);
        expect(pillBox.x).toBeGreaterThanOrEqual(line.x - 0.5);
        expect(pillBox.right).toBeLessThanOrEqual(line.right + 0.5);
      }
    }
    await page.screenshot({ path: `test-results/metadata-pill-list-phone-cards-${cardWidth}.png` });
  });
}

test('phone cards in a row keep their genres at the same level (row 32)', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  await mountCards(page, [
    { title: 'Debut With A Title Long Enough To Wrap', artist: 'Avlen', year: '1993', genres: GENRES, rating: 4 },
    { title: 'Post', artist: 'Avlen', year: '1995', genres: GENRES.slice(0, 14), sourceCategories: ['hoard'] },
    { title: 'Homogenic', artist: 'Avlen', year: '1997', genres: ['electronic'] },
  ], { columns: 3, cardWidth: 112 });
  const cards = page.locator('section.album-card');
  const bottoms = await Promise.all([0, 1, 2].map(async (index) => {
    const line = await box(cards.nth(index).locator('.gallery-card__genre'));
    return Math.round(line.bottom);
  }));
  expect(new Set(bottoms).size).toBe(1);
});

test('on a phone card taller than its card, "…" keeps the rest inside the card and lets it scroll to the last genre', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  await mountCards(page, [
    { title: 'Debut', artist: 'Avlen', year: '1993', genres: GENRES, rating: 4 },
    { title: 'Post', artist: 'Avlen', year: '1995', genres: GENRES.slice(0, 3), sourceCategories: ['hoard'] },
  ], { columns: 3, cardWidth: 112 });
  const debut = page.locator('section.album-card').nth(0);
  await debut.getByRole('button', { name: 'Show all 17 genres' }).click();
  const popover = debut.locator('.ui-metadata-pill-popover');
  await expect(popover).toBeVisible();
  const [card, open] = [await box(debut), await box(popover)];
  // As wide as the card's text block, though the line left the list only its "…".
  expect(open.w).toBeGreaterThanOrEqual(card.w - 2);
  expect(open.y).toBeGreaterThanOrEqual(card.y);
  expect(open.bottom).toBeLessThanOrEqual(card.bottom);
  // Every genre not on the line is in the popover, and the last one can be scrolled into view inside the card.
  const shown = Number(await debut.locator('[data-metadata-pill-list]').getAttribute('data-metadata-pill-shown'));
  await expect(popover.locator('.ui-metadata-pill')).toHaveCount(GENRES.length - shown);
  const last = popover.locator('.ui-metadata-pill').last();
  await last.scrollIntoViewIfNeeded();
  const lastBox = await box(last);
  expect(lastBox.y).toBeGreaterThanOrEqual(card.y);
  expect(lastBox.bottom).toBeLessThanOrEqual(card.bottom);
});

test('a genre wider than its card ellipsizes inside its pill, and "…" lists its full name', async ({ page }) => {
  const LONG = 'atmospheric black metal and post-black metal';
  await mount(page, { width: 390, height: 844, phone: true });
  await mountCards(page, [
    { title: 'Only One', artist: 'Avlen', year: '2010', genres: [LONG] },
    { title: 'Long First', artist: 'Avlen', year: '2012', genres: [LONG, 'black metal', 'folk'] },
  ], { columns: 2, cardWidth: 170, align: 'start' });
  for (const [index, rest] of [[0, [LONG]], [1, [LONG, 'black metal', 'folk']]]) {
    const card = page.locator('section.album-card').nth(index);
    const list = card.locator('.ui-metadata-pill-list');
    const first = list.locator('> .ui-metadata-pill--genre').first();
    const more = list.locator('[data-metadata-pill-more]');
    await expect(first).toBeVisible();
    await expect(more).toBeVisible();
    const [listBox, firstBox, moreBox] = [await box(list), await box(first), await box(more)];
    // Whole pill borders inside the line: the name is cut by an ellipsis, never by the card's edge.
    expect(firstBox.right).toBeLessThanOrEqual(moreBox.x);
    expect(moreBox.right).toBeLessThanOrEqual(listBox.right + 0.5);
    expect(await first.evaluate((node) => node.scrollWidth > node.clientWidth && getComputedStyle(node).textOverflow === 'ellipsis')).toBe(true);
    // An ellipsis draws only in a block container: a flex pill clips its name at the border with no "…".
    expect(await first.evaluate((node) => getComputedStyle(node).display)).toBe('block');
    await more.click();
    await expect(list.locator('.ui-metadata-pill-popover .ui-metadata-pill--genre')).toHaveText(rest);
    await more.click();
  }
});
