// Genre pill lists. A card shows whole compact labels, the last with the number of the others, "folk metal +5", never
// a number alone and with no "…" pill: one beside its tracks, or a genre line for its whole row of cards. A phone's grid
// cards follow the same rule with one line of labels; its list row fills the line it has, or shows none. On a desktop, hover, focus or a press on the counted label lists every
// genre above it, inside the card.
// The Album Details header shows every one that fits, then a "…" pill for the others, which opens them below without
// moving or growing anything. Phone cards line their genres up.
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
    const more = event.target.closest('[data-metadata-pill-more], [data-metadata-pill-counted]');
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

// Every label a card draws is whole and inside the line, and the card has no "…" or popover.
async function expectWholePillsOnly(card) {
  const list = card.locator('.ui-metadata-pill-list');
  await expect(list.locator('[data-metadata-pill-more]')).toHaveCount(0);
  await expect(card.locator('.ui-metadata-pill-popover')).toHaveCount(0);
  await expect(card.getByText('…', { exact: true })).toHaveCount(0);
  const line = await box(list);
  for (const pill of await list.locator('> .ui-metadata-pill:visible').all()) {
    const b = await box(pill);
    expect(b.x).toBeGreaterThanOrEqual(line.x - 0.5);
    expect(b.right).toBeLessThanOrEqual(line.right + 0.5);
    expect(await pill.evaluate((node) => node.scrollWidth <= node.clientWidth), 'never cut or ellipsized').toBe(true);
  }
}

const GENRE_LABEL = '.ui-metadata-pill-list > .ui-metadata-pill--genre:visible';

test('a card shows its first genre and the number of the others in one label on its tracks line, keeping its height', async ({ page }) => {
  await mount(page, { width: 1440 });
  await mountCards(page, [
    { title: 'Debut', artist: 'Avlen', year: '1993', genres: ['folk metal', ...GENRES.slice(0, 5)] },
    { title: 'Utopia', artist: 'Avlen', year: '2017', genres: ['art pop'] },
    { title: 'Vespertine', artist: 'Avlen', year: '2001' },
  ], { columns: 3, cardWidth: 226, align: 'start' });
  const [debut, utopia, plain] = [0, 1, 2].map((index) => page.locator('section.album-card').nth(index));
  await expect(debut.locator(GENRE_LABEL)).toHaveText(['folk metal +5']);
  await expect(utopia.locator(GENRE_LABEL), 'one genre has no number').toHaveText(['art pop']);
  await expect(plain.locator('.ui-metadata-pill')).toHaveCount(0);
  await expectWholePillsOnly(debut);
  await expectWholePillsOnly(utopia);
  // The number stands a word space after the name, inside the same label.
  const [name, count, label] = await Promise.all(['.ui-metadata-pill__name', '.ui-metadata-pill__count', '.ui-metadata-pill--genre']
    .map((selector) => box(debut.locator(selector))));
  expect(count.x - name.right).toBeGreaterThanOrEqual(3);
  expect(count.x - name.right).toBeLessThanOrEqual(5);
  expect(count.right).toBeLessThan(label.right);
  expect(Math.abs(count.y + count.h / 2 - (name.y + name.h / 2))).toBeLessThanOrEqual(0.5);
  // The desktop card's label size.
  expect(label.h).toBe(17);
  expect(await debut.locator('.ui-metadata-pill--genre').evaluate((node) => parseFloat(getComputedStyle(node).fontSize))).toBeCloseTo(10.88, 1);
  // U17: the genres sit on the tracks line, between the track count and the length, so the card keeps the height
  // of a card without genres and nothing stands above them.
  const [tracks, length, line] = await Promise.all(['.track-count', '.album-length', '.gallery-card__genre']
    .map((selector) => box(debut.locator(selector))));
  expect(Math.abs(label.y + label.h / 2 - (tracks.y + tracks.h / 2))).toBeLessThanOrEqual(1);
  expect(line.x).toBeGreaterThan(tracks.right);
  expect(line.right).toBeLessThan(length.x);
  const infoHeight = async (card) => (await box(card.locator('.gallery-card-info'))).h;
  expect(Math.abs(await infoHeight(debut) - await infoHeight(plain))).toBeLessThanOrEqual(0.5);
  expect(Math.abs((await box(debut)).h - (await box(plain)).h), 'the same card height, to the pixel').toBeLessThanOrEqual(0.5);
});

// The tracks line is as high as its text, and that height differs by font: the label is taller than the line in some.
for (const [font, size] of [['Arial', 16], ['Times New Roman', 16], ['Segoe UI', 16], ['Arial', 13]]) {
  for (const phone of [false, true]) {
    test(`a ${phone ? 'phone card grows by no more than its genre label needs' : 'desktop card keeps its no-genre height'} in ${font} at ${size} px, as a card and as a list row`, async ({ page }) => {
      await mount(page, phone ? { width: 390, height: 844, phone } : { width: 1440 });
      await page.addStyleTag({ content: `html { font-size: ${size}px; } body { font-family: "${font}"; }` });
      for (const displayMode of ['cards', 'list']) {
        await mountCards(page, [{ genres: ['folk', 'idm'] }, {}].map((config) => (
          { title: 'Debut', artist: 'Avlen', year: '1993', displayMode, ...config })), { columns: 1, cardWidth: 300, align: 'start' });
        const [withGenres, plain] = [0, 1].map((index) => page.locator('section.album-card').nth(index));
        // A phone fills its line with every genre that fits; a desktop card's tracks line has one label.
        await expect(withGenres.locator(GENRE_LABEL)).toHaveText(phone ? ['folk', 'idm'] : ['folk +1']);
        await expectWholePillsOnly(withGenres);
        // A phone card's line is as high as its label where the text beside it is lower.
        const label = await box(withGenres.locator(GENRE_LABEL).first());
        const grows = phone && displayMode === 'cards' ? Math.max(0, label.h - (await box(plain.locator('.track-count'))).h) : 0;
        for (const [part, more] of [['.gallery-card-info', grows], ['.chip-row', 0]]) {
          const [one, other] = [await box(withGenres.locator(part)), await box(plain.locator(part))];
          expect(Math.abs(one.h - other.h - more), `${displayMode}: ${part}`).toBeLessThanOrEqual(0.5);
        }
        expect(Math.abs((await box(withGenres)).h - (await box(plain)).h - grows), `${displayMode}: the card`).toBeLessThanOrEqual(0.5);
      }
    });
  }
}

// The number is part of the gold label in every theme, as readable as the name.
for (const [mode, palette] of [['dark', 'solid-black'], ['dark', null], ['light', 'solid-white'], ['light', null]]) {
  test(`the number has the label's own readable colour (${mode}, ${palette || 'no palette'})`, async ({ page }) => {
    await mount(page, { width: 1440 });
    await page.evaluate(({ mode, palette }) => {
      document.documentElement.dataset.appearanceMode = mode;
      if (palette) document.documentElement.dataset.appearancePalette = palette;
      else delete document.documentElement.dataset.appearancePalette;
    }, { mode, palette });
    await mountCards(page, [{ title: 'Debut', artist: 'Avlen', year: '1993', genres: ['folk metal', 'idm'] }], { columns: 1, cardWidth: 252 });
    const look = await page.locator('.ui-metadata-pill__count').evaluate((node) => {
      const rgb = (value) => value.match(/[\d.]+/g).slice(0, 3).map(Number);
      const light = (value) => { const [r, g, b] = rgb(value).map((c) => { const v = c / 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
        return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
      const [label, count] = [getComputedStyle(node.parentElement), getComputedStyle(node)];
      const [a, b] = [light(count.color), light(label.backgroundColor)].sort((x, y) => y - x);
      return { count: count.color, label: label.color, contrast: (a + 0.05) / (b + 0.05) };
    });
    expect(look.count).toBe(look.label);
    expect(look.contrast).toBeGreaterThanOrEqual(4.5);
  });
}

// A card's genres are decided for its whole row (fitGalleryCardGenres): beside the tracks where the first genre and
// its number fit there on every card, else on a line of their own on every card.
const ROW = {
  short: { title: 'Debut', artist: 'Avlen', year: '1993', rating: 4, genres: ['folk', 'idm', 'house'] },
  plain: { title: 'Post', artist: 'Avlen', year: '1995', rating: 4 },
  long: { title: 'Homogenic', artist: 'Avlen', year: '1997', rating: 4, genres: ['atmospheric black metal', 'folk', 'idm', 'house', 'pop', 'rock'] },
  tall: { title: 'A Title Of Many Words That Certainly Takes Two Lines', artist: 'Avlen', year: '2001', rating: 4, genres: ['folk', 'idm'] },
  wide: { title: 'Volta', artist: 'Avlen', year: '2007', rating: 4, genres: ['progressive atmospheric post-black metal with folk elements', 'idm'] },
};

// Each card as drawn: whether its genres have their own line, its pills by line, and the boxes that must not move.
const readRow = (page) => page.locator('section.album-card').evaluateAll((cards) => cards.map((card) => {
  const rect = (node) => { const { x, y, right, bottom, height } = node.getBoundingClientRect(); return { x, y, right, bottom, height }; };
  const info = card.querySelector('.gallery-card-info');
  const pills = [...card.querySelectorAll('[data-metadata-pill-list] > .ui-metadata-pill')];
  const tops = [...new Set(pills.map((pill) => rect(pill).y))];
  return {
    card: rect(card), stars: card.querySelector('.rating-row') && rect(card.querySelector('.rating-row')), tracks: rect(card.querySelector('.track-count')),
    chips: rect(card.querySelector('.chip-row')), length: rect(card.querySelector('.album-length')),
    room: rect(info).bottom - parseFloat(getComputedStyle(info).paddingBottom),
    own: card.querySelector('.chip-row').hasAttribute('data-gallery-genre-line'),
    lines: tops.map((top) => pills.filter((pill) => rect(pill).y === top).map((pill) => pill.textContent)),
    pills: pills.map((pill) => ({ ...rect(pill), text: pill.textContent, opens: pill.matches('button'),
      whole: [pill, ...pill.children].every((node) => node.scrollWidth <= node.clientWidth || getComputedStyle(node).display === 'inline') })),
  };
}));

// What holds in every row: the tracks line right under the stars, pills inside the card, all but the last whole names.
function expectRowRules(row) {
  const gaps = row.filter(({ stars }) => stars).map(({ stars, chips }) => chips.y - stars.bottom);
  gaps.forEach((gap) => expect(gap, 'the tracks line follows the stars, free space is below').toBeCloseTo(6, 0));
  expect(new Set(row.map(({ card }) => card.height)).size, 'one height for the row').toBe(1);
  for (const { chips, room, pills, lines, own, tracks } of row) {
    pills.forEach((pill) => {
      expect(pill.x).toBeGreaterThanOrEqual(chips.x - 0.5);
      expect(pill.right).toBeLessThanOrEqual(chips.right + 0.5);
      if (own) {
        expect(pill.y).toBeGreaterThanOrEqual(tracks.bottom);
        expect(pill.bottom).toBeLessThanOrEqual(room + 0.5);
      }
    });
    pills.slice(0, -1).forEach((pill) => expect(pill.text).not.toMatch(/\+\d+$/));
    if (!own) expect(lines.flat().length).toBeLessThanOrEqual(1);
  }
}

test('a row whose first genres all fit keeps them on the tracks line, a two-line title beside them or not', async ({ page }) => {
  await mount(page, { width: 1440 });
  await mountCards(page, [ROW.short, ROW.plain, ROW.tall], { columns: 3, cardWidth: 240 });
  const row = await readRow(page);
  expectRowRules(row);
  expect(row.map(({ own }) => own)).toEqual([false, false, false]);
  expect(row.map(({ lines }) => lines.flat())).toEqual([['folk +2'], [], ['folk +1']]);
  for (const { pills, tracks } of [row[0], row[2]]) {
    expect(Math.abs(pills[0].y + pills[0].height / 2 - (tracks.y + tracks.height / 2))).toBeLessThanOrEqual(1);
  }
});

test('one card whose tracks line cannot hold its genre and number gives the whole row a genre line', async ({ page }) => {
  await mount(page, { width: 1440 });
  await mountCards(page, [ROW.short, ROW.plain, ROW.long], { columns: 3, cardWidth: 240 });
  const row = await readRow(page);
  expectRowRules(row);
  expect(row[0].own && row[2].own).toBe(true);
  expect(row[0].lines, 'every genre that fits, one name each').toEqual([['folk', 'idm', 'house']]);
  expect(row[1].pills, 'a card without genres shows none').toEqual([]);
  expect(row[2].lines, 'one line of whole pills').toHaveLength(1);
  const shown = row[2].lines[0];
  expect(shown).toEqual([...ROW.long.genres.slice(0, shown.length - 1), `${ROW.long.genres[shown.length - 1]} +${ROW.long.genres.length - shown.length}`]);
  expect(row[2].pills.every(({ whole }) => whole)).toBe(true);
  expect(row[0].pills[0].y).toBeCloseTo(row[2].pills[0].y, 0);
  // The length stays at the right of the tracks line, not under it.
  for (const { length, tracks } of row) expect(length.y).toBeLessThan(tracks.bottom);

  // Genres alone add one genre line to the row, however many there are.
  const { pills: [pill] } = row[0];
  await mountCards(page, [ROW.plain, ROW.plain, ROW.plain], { columns: 3, cardWidth: 240 });
  expect(row[0].card.height - (await readRow(page))[0].card.height).toBeCloseTo(5 + pill.height, 0);
});

// The name alone would fit: the number decides, so the width is taken from the label's own.
test('a tracks line with room for the name but not for its number takes the genre line', async ({ page }) => {
  await mount(page, { width: 1440 });
  const own = async (cardWidth) => { await mountCards(page, [ROW.long], { columns: 1, cardWidth }); return (await readRow(page))[0].own; };
  await mountCards(page, [ROW.long], { columns: 1, cardWidth: 400 });
  const { pills: [label], length } = (await readRow(page))[0];
  const slack = length.x - 8 - label.right;
  expect(slack).toBeGreaterThan(4);
  expect(await own(400 - Math.floor(slack) + 1)).toBe(false);
  expect(await own(400 - Math.ceil(slack) - 2)).toBe(true);
});

test('a card shorter than its row fills it with further lines of genres and never makes the row higher', async ({ page }) => {
  await mount(page, { width: 1440 });
  // The app's base layout sizes every box by its border (runtime/base-layout.css): heights are compared here.
  await page.addStyleTag({ content: '* { box-sizing: border-box; }' });
  // Without stars and with a one-line title a card has room for another line; a title one line shorter alone has not.
  await mountCards(page, [{ ...ROW.long, rating: 0 }, ROW.tall, ROW.long], { columns: 3, cardWidth: 240 });
  const row = await readRow(page);
  expectRowRules(row);
  expect(row.map(({ lines }) => lines.length)).toEqual([2, 1, 1]);
  expect(row[0].lines.flat().length).toBeGreaterThan(2);
  // The row is as high as its two-line card with one genre line: the same card alone is no shorter.
  await mountCards(page, [ROW.tall, ROW.long], { columns: 2, cardWidth: 240, align: 'start' });
  const alone = await readRow(page);
  expect(alone[0].own).toBe(true);
  expect(row[0].card.height).toBeCloseTo(alone[0].card.height, 0);
});

test('a genre wider than its card is shortened before its number, and its pill still lists every genre', async ({ page }) => {
  await mount(page, { width: 1440 });
  await mountCards(page, [ROW.wide, ROW.short], { columns: 2, cardWidth: 240 });
  const row = await readRow(page);
  expectRowRules(row);
  expect(row[0].pills).toHaveLength(1);
  const pill = page.locator('section.album-card').first().locator('[data-metadata-pill-counted]');
  await expect(pill.locator('.ui-metadata-pill__count')).toHaveText('+1');
  expect(await pill.evaluate((node) => {
    const [name, count] = node.children;
    return { cut: name.scrollWidth > name.clientWidth, style: getComputedStyle(name).textOverflow,
      count: count.getBoundingClientRect().right < node.getBoundingClientRect().right };
  })).toEqual({ cut: true, style: 'ellipsis', count: true });
  await pill.hover();
  await expect(page.locator('.ui-metadata-pill-popover .ui-metadata-pill')).toHaveText(ROW.wide.genres);
});

test('a row is decided again after a resize and when a card joins or leaves it, and its list still opens', async ({ page }) => {
  await mount(page, { width: 1440 });
  await mountCards(page, [ROW.long, ROW.tall, ROW.short], { columns: 3, cardWidth: 400 });
  const wide = await readRow(page);
  expectRowRules(wide);
  expect(wide.map(({ own }) => own)).toEqual([false, false, false]);
  const resize = (cardWidth) => page.evaluate((width) => {
    host.style.gridTemplateColumns = `repeat(3, ${width}px)`;
    fitMetadataPillLists(host);
  }, cardWidth);
  await resize(240);
  const narrow = await readRow(page);
  expectRowRules(narrow);
  expect(narrow.map(({ own }) => own)).toEqual([true, true, true]);
  await mountCards(page, [ROW.long, ROW.tall, ROW.short], { columns: 3, cardWidth: 240 });
  expect(narrow, 'as a row drawn at that width').toEqual(await readRow(page));
  await page.locator('[data-metadata-pill-counted]').first().hover();
  await expect(page.locator('.ui-metadata-pill-popover .ui-metadata-pill')).toHaveText(ROW.long.genres);
  await page.mouse.move(1200, 850);
  await expect(page.locator('.ui-metadata-pill-popover')).toHaveCount(0);

  // The card that needed the genre line leaves: the others return to their tracks line. It comes back: so does the line.
  await page.evaluate(() => { window.left = host.firstElementChild; left.remove(); fitMetadataPillLists(host); });
  expect((await readRow(page)).map(({ own }) => own)).toEqual([false, false]);
  await page.evaluate(() => { host.prepend(left); fitMetadataPillLists(host); });
  expect(await readRow(page)).toEqual(narrow);
  await resize(400);
  expect(await readRow(page)).toEqual(wide);
});

// A scroll draws the window again and again: a row already fitted writes nothing, and a new row of known names adds
// no measurement of its own.
test('a fitted row is not written again, and genre names are measured once', async ({ page }) => {
  await mount(page, { width: 1440 });
  await mountCards(page, [ROW.long, ROW.tall, ROW.short], { columns: 3, cardWidth: 240 });
  const count = await page.evaluate(async () => {
    const records = [];
    const observer = new MutationObserver((list) => records.push(...list));
    observer.observe(host, { subtree: true, childList: true, attributes: true });
    fitMetadataPillLists(host);
    await Promise.resolve();
    const again = records.length;
    const next = host.cloneNode(true);
    next.querySelectorAll('[data-metadata-pill-shown]').forEach((list) => list.removeAttribute('data-metadata-pill-shown'));
    observer.disconnect();
    document.body.append(next);
    const probes = [];
    const append = Element.prototype.append;
    Element.prototype.append = function appendCounted(...nodes) { probes.push(...nodes); return append.apply(this, nodes); };
    try { fitMetadataPillLists(next); } finally { Element.prototype.append = append; }
    return { again, probes: probes.length };
  });
  expect(count).toEqual({ again: 0, probes: 0 });
});

// A card's genre list, open: where it stands against its label, its card and the window, and that nothing moved.
const COUNTED = ['folk metal', ...GENRES];
async function mountCountedCards(page, { width = 1440, height = 900, topLayer = true } = {}) {
  await mount(page, { width, height });
  // A browser without the top layer has no showPopover.
  if (!topLayer) await page.evaluate(() => { HTMLElement.prototype.showPopover = undefined; });
  const one = { artist: 'Avlen', year: '1993', genres: ['art pop'] };
  await mountCards(page, [{ title: 'Debut', artist: 'Avlen', year: '1993', genres: COUNTED }, { title: 'Utopia', ...one },
    { title: 'Below', ...one }, { title: 'Beside', ...one }], { columns: 2, cardWidth: 226, align: 'start' });
  await page.evaluate(() => {
    window.pressed = [];
    document.addEventListener('click', (event) => {
      const card = event.target.closest('section.album-card');
      window.pressed.push(event.target.closest('.ui-metadata-pill-popover') ? 'list' : card ? card.querySelector('.album-title').textContent.trim() : 'page');
    }, true);
  });
  const card = page.locator('section.album-card').first();
  return { card, below: page.locator('section.album-card').nth(2), popover: card.locator('.ui-metadata-pill-popover'),
    label: card.getByRole('button', { name: `folk metal +${GENRES.length}, show all ${COUNTED.length} genres` }) };
}
const apart = (a, b) => a.right <= b.x || b.right <= a.x || a.bottom <= b.y || b.bottom <= a.y;
const placeOf = async (page, { card, label, popover }) => ({ card: await box(card), label: await box(label), list: await box(popover),
  scroll: await page.evaluate(() => [window.scrollX, window.scrollY]),
  details: await card.locator('.album-title, .album-subtitle, .track-count, .album-length, .album-artbox').evaluateAll((nodes) => nodes
    .map((node) => { const r = node.getBoundingClientRect(); return { x: r.x, y: r.y, right: r.right, bottom: r.bottom }; })) });
// On top where it is drawn: not under the artwork, its own card's text or another card.
const everyGenreInSight = (popover) => popover.evaluate((node) => [...node.children].every((pill) => {
  const r = pill.getBoundingClientRect();
  return pill.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
}));

// A card clips what leaves it, and a list above its label covers the card's own title and artwork. The list is drawn
// in the top layer instead: under its label, over the next row, still the label's own list.
test('a card\'s counted genre lists every genre under its label, over the next row, covering none of its own details and moving nothing', async ({ page }) => {
  const cards = await mountCountedCards(page);
  const { card, below, label, popover } = cards;
  await expect(label).toHaveText(`folk metal +${GENRES.length}`);
  await expect(page.locator('section.album-card').nth(1).locator('[data-metadata-pill-counted]'), 'one genre has nothing more to list').toHaveCount(0);
  const before = { card: await box(card), label: await box(label), scroll: [0, 0] };
  const expectOpen = async () => {
    await expect(popover.locator('.ui-metadata-pill--genre')).toHaveText(COUNTED);
    const at = await placeOf(page, cards);
    expect({ card: at.card, label: at.label, scroll: at.scroll }, 'nothing moves').toEqual(before);
    expect(at.list.y, 'under the label').toBeGreaterThanOrEqual(at.label.bottom);
    expect(at.list.y - at.label.bottom, 'and next to it').toBeLessThanOrEqual(5);
    expect(at.list.x, 'its left edge at the label\'s').toBeCloseTo(at.label.x, 0);
    for (const detail of at.details) expect(apart(at.list, detail), 'covers none of the card\'s own details').toBe(true);
    expect(at.list.bottom, 'it leaves the card, which cannot clip it').toBeGreaterThan(at.card.bottom);
    expect(apart(at.list, await box(below)), 'and stands over the next row\'s card').toBe(false);
    expect(await everyGenreInSight(popover), 'every genre is in sight').toBe(true);
    await expect(label).toHaveAttribute('aria-expanded', 'true');
    expect(await popover.evaluate((node) => node.parentElement.matches('[data-metadata-pill-list]')), 'the list stays its label\'s own').toBe(true);
  };
  await label.hover();
  await expectOpen();
  // The pointer may go down into the list, across the gap, and on over the next row's card.
  const at = await placeOf(page, cards);
  await page.mouse.move(at.label.x + 10, (at.label.bottom + at.list.y) / 2);
  await page.mouse.move(at.list.x + 12, at.list.y + 8);
  const overNextRow = [at.list.x + 12, at.list.bottom - 8];
  expect(overNextRow[1], 'that point is on the next row\'s card').toBeGreaterThan((await box(below)).y);
  await page.mouse.move(...overNextRow);
  await expect(popover).toHaveCount(1);
  // A press there is the list's: the card under it is not pressed through.
  await page.mouse.click(...overNextRow);
  expect(await page.evaluate(() => window.pressed)).toEqual(['list']);
  await expect(popover).toHaveCount(1);
  await page.mouse.move(900, 800);
  await expect(popover).toHaveCount(0);
  await expect(label).toHaveAttribute('aria-expanded', 'false');
  // From the card's artwork the keyboard's next stop is its genre label. (Tab alone would start from the press
  // above, which was on the list.)
  await card.locator('.album-card__artbox-trigger').focus();
  await page.keyboard.press('Tab');
  await expect(label).toBeFocused();
  await expectOpen();
  await page.keyboard.press('Escape');
  await expect(popover).toHaveCount(0);
  await expect(label, 'Escape leaves the focus where it was').toBeFocused();
  await label.click();
  await page.mouse.move(900, 800);
  await expectOpen();
  await page.mouse.click(900, 800);
  await expect(popover).toHaveCount(0);
});

test('a card\'s genre list follows its label when the page scrolls, and opens above it only where there is no room below', async ({ page }) => {
  const cards = await mountCountedCards(page);
  const { label, popover } = cards;
  // The app's owner of panels that follow their trigger: it places an open list again when the page scrolls.
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/trigger-anchor.js') });
  await page.evaluate(() => { document.body.style.paddingBottom = '900px'; });
  await label.click();
  const open = await placeOf(page, cards);
  await page.evaluate(() => window.scrollTo(0, 60));
  await expect.poll(async () => (await placeOf(page, cards)).list.y - (await box(label)).bottom, 'the list went with its label').toBeCloseTo(open.list.y - open.label.bottom, 1);
  expect((await box(label)).y).toBeCloseTo(open.label.y - 60, 1);
  expect((await box(popover)).y, 'and is placed where the label now is').toBeCloseTo(open.list.y - 60, 1);
  await page.keyboard.press('Escape');
  await page.evaluate(() => window.scrollTo(0, 0));
  // A window that ends just under the label has no room for the list below it.
  await page.setViewportSize({ width: 1440, height: Math.ceil(open.label.bottom + 30) });
  await label.click();
  await expect(popover.locator('.ui-metadata-pill--genre')).toHaveText(COUNTED);
  const above = await placeOf(page, cards);
  expect(above.list.bottom, 'above the label').toBeLessThanOrEqual(above.label.y);
  expect(above.list.y, 'inside the window').toBeGreaterThanOrEqual(0);
  expect(await everyGenreInSight(popover)).toBe(true);
});

test('a card on the last row above the player opens its genre list clear of the player', async ({ page }) => {
  const cards = await mountCountedCards(page);
  const { label, popover } = cards;
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/gallery-main-interactions.js') });
  const labelBox = await box(label);
  // The player's top edge stands a little under the card: the window has room for the list there, the page has not.
  await page.evaluate((top) => {
    const player = document.createElement('div');
    player.dataset.shellSlot = 'bottom_player';
    player.style.cssText = `position:fixed;left:0;right:0;top:${top}px;bottom:0;background:#222`;
    document.body.append(player);
  }, Math.ceil(labelBox.bottom + 40));
  const player = await box(page.locator('[data-shell-slot="bottom_player"]'));
  expect(player.h, 'the window goes on far under the player\'s top edge').toBeGreaterThan(300);
  for (const open of [() => label.hover(), () => label.click()]) {
    await open();
    await expect(popover.locator('.ui-metadata-pill--genre')).toHaveText(COUNTED);
    const at = await placeOf(page, cards);
    expect(at.list.h, 'the list is taller than the room above the player').toBeGreaterThan(player.y - at.label.bottom);
    expect(apart(at.list, player), 'clear of the player').toBe(true);
    expect(at.list.bottom, 'above the label').toBeLessThanOrEqual(at.label.y);
    expect(await everyGenreInSight(popover)).toBe(true);
    await page.keyboard.press('Escape');
    await expect(popover).toHaveCount(0);
    await page.mouse.move(900, 20);
  }
  // With the player gone the same list opens under its label again.
  await page.evaluate(() => document.querySelector('[data-shell-slot="bottom_player"]').remove());
  await label.click();
  await expect(popover.locator('.ui-metadata-pill--genre')).toHaveText(COUNTED);
  const free = await placeOf(page, cards);
  expect(free.list.y, 'under the label').toBeGreaterThanOrEqual(free.label.bottom);
});

test('near the window\'s right edge a card\'s genre list opens leftwards and stays inside the window', async ({ page }) => {
  await mount(page, { width: 390, height: 844 });
  await mountCards(page, [{ title: 'Utopia', artist: 'Avlen', year: '2017', genres: ['art pop'] }, { title: 'Debut', artist: 'Avlen', year: '1993', genres: COUNTED }],
    { columns: 2, cardWidth: 170, align: 'start' });
  const label = page.locator('[data-metadata-pill-counted]');
  const popover = page.locator('.ui-metadata-pill-popover');
  await label.click();
  await expect(popover.locator('.ui-metadata-pill--genre')).toHaveText(COUNTED);
  const [list, labelBox] = [await box(popover), await box(label)];
  expect(labelBox.x + list.w, 'the list does not fit rightwards from its label').toBeGreaterThan(390 - 8);
  expect(list.x).toBeGreaterThanOrEqual(8);
  expect(list.right).toBeLessThanOrEqual(390 - 8);
  expect(list.y, 'under the label').toBeGreaterThanOrEqual(labelBox.bottom);
  expect(await everyGenreInSight(popover)).toBe(true);
});

// Without the top layer the list opens as it did: above its label, inside the card, which clips.
test('in a browser without the top layer a card\'s genre list still opens, above its label and inside the card', async ({ page }) => {
  const cards = await mountCountedCards(page, { topLayer: false });
  const { label, popover } = cards;
  const before = { card: await box(cards.card), label: await box(label) };
  for (const open of [() => label.hover(), () => label.click()]) {
    await open();
    await expect(popover.locator('.ui-metadata-pill--genre')).toHaveText(COUNTED);
    await expect(popover).not.toHaveAttribute('popover');
    const at = await placeOf(page, cards);
    expect({ card: at.card, label: at.label }, 'nothing moves').toEqual(before);
    expect(at.list.bottom, 'above the label').toBeLessThanOrEqual(at.label.y);
    expect(at.list.x).toBeGreaterThanOrEqual(at.card.x);
    expect(at.list.right).toBeLessThanOrEqual(at.card.right);
    expect(at.list.y).toBeGreaterThanOrEqual(at.card.y);
    expect(await everyGenreInSight(popover), 'every genre is in sight').toBe(true);
    await page.keyboard.press('Escape');
    await expect(popover).toHaveCount(0);
    await page.mouse.move(900, 800);
  }
});

test('a card whose genre line cannot hold the number keeps the name, which still lists every genre, and a phone card\'s label is text', async ({ page }) => {
  await mount(page, { width: 1440 });
  const genres = ['folk metal', 'idm', 'house'];
  await mountCards(page, [{ title: 'Debut', artist: 'Avlen', year: '1993', genres }], { columns: 1, cardWidth: 226 });
  await page.evaluate((genres) => {
    host.innerHTML = buildGalleryCardHtml({ trackCount: 1, lengthDisplay: '46m', title: 'Debut', artist: 'Avlen', year: '1993', genres,
      artboxHtml: '<span class="album-artbox album-artbox--ready" style="display:block;aspect-ratio:1"></span>' });
    // The card is as wide as the name's label and a little: too narrow for its number on any line.
    const [name, label] = ['.ui-metadata-pill__name', '.ui-metadata-pill'].map((part) => host.querySelector(part).getBoundingClientRect());
    const { paddingLeft } = getComputedStyle(host.querySelector('.gallery-card-info'));
    host.style.gridTemplateColumns = `${name.right - label.left + 10 + 2 * parseFloat(paddingLeft) + 2}px`;
    fitMetadataPillLists(host);
  }, genres);
  const label = page.locator('[data-metadata-pill-counted]');
  await expect(label).toHaveText('folk metal');
  await label.hover();
  await expect(page.locator('.ui-metadata-pill-popover .ui-metadata-pill--genre')).toHaveText(genres);

  await page.evaluate((genres) => {
    window.usesMobilePageLayout = () => true;
    host.innerHTML = buildGalleryCardHtml({ trackCount: 1, lengthDisplay: '46m', title: 'Debut', artist: 'Avlen', year: '1993', genres, artboxHtml: '' });
    fitMetadataPillLists(host);
  }, genres);
  await expect(page.locator('.ui-metadata-pill-list button')).toHaveCount(0);
  await page.locator(GENRE_LABEL).first().click();
  await expect(page.locator('.ui-metadata-pill-popover')).toHaveCount(0);
});

test('the Album Details header keeps its genres on one line; "…" opens the rest below without moving it', async ({ page }) => {
  await mount(page, { width: 1440 });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/album-details-components.js') });
  await page.evaluate((genres) => {
    host.style.cssText = 'width:820px;background:var(--panel)';
    host.innerHTML = `${buildAlbumDetailsHeaderHtml({ layout: 'classic_bar', artist: 'Avlen', album: 'Medulla', year: '2004', releaseType: 'Album', genres })}<p id="below">Tracks</p>`;
    fitMetadataPillLists(host);
  }, GENRES);
  const header = page.locator('.album-details-header');
  const list = page.locator('.album-details-header__genres');
  const middles = await list.locator('> .ui-metadata-pill:visible').evaluateAll((pills) => pills.map((pill) => {
    const r = pill.getBoundingClientRect(); return r.top + r.height / 2; }));
  expect(middles.length).toBeGreaterThanOrEqual(4);
  expect(Math.max(...middles) - Math.min(...middles)).toBeLessThanOrEqual(1);
  const shown = await list.locator('.ui-metadata-pill--genre:visible').count();
  const [headerBefore, belowBefore] = [await box(header), await box(page.locator('#below'))];
  await page.getByRole('button', { name: `Show all ${GENRES.length} genres` }).click();
  const popover = list.locator('.ui-metadata-pill-popover');
  await expect(popover.locator('.ui-metadata-pill--genre')).toHaveText(GENRES.slice(shown));
  expect((await box(popover)).y).toBeGreaterThan((await box(list)).bottom);
  expect(await box(header)).toEqual(headerBefore);
  expect(await box(page.locator('#below'))).toEqual(belowBefore);
});

test('the "…" pill keeps its own colours on hover in a palette', async ({ page }) => {
  await mount(page, { width: 1440 });
  await page.evaluate((genres) => {
    host.innerHTML = `<div style="width:400px">${buildMetadataPillListHtml(genres)}</div>`;
    fitMetadataPillLists(host);
  }, GENRES.slice(0, 8));
  const more = page.locator('[data-metadata-pill-more]');
  const rest = await more.evaluate((node) => getComputedStyle(node).backgroundColor);
  await more.hover();
  await expect.poll(() => more.evaluate((node) => getComputedStyle(node).backgroundColor)).toBe(rest);
});

// Phone grid cards. Each card as drawn: its genre labels, the boxes of everything else it shows, and what is cut.
const readPhoneCards = (page) => page.locator('section.album-card').evaluateAll((cards) => cards.map((card) => {
  const rect = (node) => { const { x, y, right, bottom, height } = node.getBoundingClientRect(); return { x, y, right, bottom, height }; };
  const fits = (node) => node.scrollWidth <= node.clientWidth;
  const drawn = (selector) => [...card.querySelectorAll(selector)].filter((node) => node.getClientRects().length);
  const info = card.querySelector('.gallery-card-info');
  const { paddingLeft, paddingRight } = getComputedStyle(info);
  const inside = rect(info);
  return {
    height: rect(card).height,
    line: { x: inside.x + parseFloat(paddingLeft), right: inside.right - parseFloat(paddingRight) },
    own: card.querySelector('.chip-row').hasAttribute('data-gallery-genre-line'),
    title: rect(card.querySelector('.album-title')), meta: rect(card.querySelector('.album-meta-row')),
    rating: drawn('.rating-text').map(rect)[0] || null, tracks: rect(card.querySelector('.track-count')), length: rect(card.querySelector('.album-length')),
    whole: drawn('.track-count, .album-length').every(fits),
    pills: drawn('[data-metadata-pill-list] > .ui-metadata-pill').map((pill) => ({
      ...rect(pill), text: pill.textContent, whole: [pill, ...pill.children].every(fits) })),
  };
}));

// What holds on every phone grid card with genres: at least one whole label, inside the card, over nothing, 6 px below
// the rating label and the tracks line where it stands below them.
function expectPhoneGenres(card, says) {
  expect(card.pills.length, `${says}: a genre shows`).toBeGreaterThan(0);
  expect(card.whole, `${says}: the track count and the length are whole`).toBe(true);
  const others = Object.entries({ title: card.title, meta: card.meta, rating: card.rating, tracks: card.tracks, length: card.length }).filter(([, at]) => at);
  for (const pill of card.pills) {
    expect(pill.whole, `${says}: "${pill.text}" is not cut`).toBe(true);
    expect(pill.x, `${says}: "${pill.text}" starts in the card`).toBeGreaterThanOrEqual(card.line.x - 0.5);
    expect(pill.right, `${says}: "${pill.text}" ends in the card`).toBeLessThanOrEqual(card.line.right + 0.5);
    for (const [name, at] of others) {
      const apart = pill.right <= at.x + 0.5 || at.right <= pill.x + 0.5 || pill.bottom <= at.y + 0.5 || at.bottom <= pill.y + 0.5;
      expect(apart, `${says}: "${pill.text}" and the ${name}`).toBe(true);
    }
    const above = others.map(([, at]) => at.bottom).filter((bottom) => bottom <= pill.y + 0.5);
    if (pill.y >= card.tracks.bottom) expect(pill.y - Math.max(...above), `${says}: air above "${pill.text}"`).toBeCloseTo(6, 0);
  }
  expect(new Set(card.pills.map(({ y }) => y)).size, `${says}: one line of labels`).toBe(1);
}

const PHONE_ROW = {
  short: { title: 'Debut', artist: 'Avlen', year: '1993', rating: 4, genres: ['folk', 'idm', 'house'] },
  one: { title: 'Post', artist: 'Avlen', year: '1995', genres: ['metal'] },
  plain: { title: 'Volta', artist: 'Avlen', year: '2007', rating: 9 },
  long: { title: 'A Title Of Many Words That Takes Two Lines', artist: 'Avlen', year: '1997', rating: 10, genres: ['dark ambient', 'folk', 'idm'] },
  bare: { title: 'Medulla', artist: 'Avlen', year: '2004', genres: ['dark ambient', 'folk', 'idm'] },
};
// The app's phone grid: 14 px between cards (this page has 20 px beside them).
const phoneCardWidth = (width, columns) => Math.floor((width - 40 - (columns - 1) * 14) / columns);

for (const width of [360, 390, 412]) {
  test(`at ${width} px every phone card with genres shows one whole, clear of its other lines, after a wider window too`, async ({ page }) => {
    const resize = async (viewport, columns) => {
      await page.setViewportSize({ width: viewport, height: 844 });
      await page.evaluate((cardWidth) => {
        host.style.gridTemplateColumns = `repeat(3, ${cardWidth}px)`;
        fitMetadataPillLists(host);
      }, phoneCardWidth(viewport, columns));
    };
    for (const [name, row] of Object.entries({
      long: [PHONE_ROW.long, PHONE_ROW.short, PHONE_ROW.bare], mixed: [PHONE_ROW.plain, PHONE_ROW.bare, PHONE_ROW.one],
      short: [PHONE_ROW.short, PHONE_ROW.one, PHONE_ROW.plain],
    })) {
      await mount(page, { width, height: 844, phone: true });
      await mountCards(page, row, { columns: 3, cardWidth: phoneCardWidth(width, 3) });
      const fresh = await readPhoneCards(page);
      fresh.forEach((card, index) => {
        if (row[index].genres) expectPhoneGenres(card, `${name} row, card ${index}`);
        else expect(card.pills).toEqual([]);
      });
      expect(new Set(fresh.map(({ height }) => height)).size, `${name}: one height for the row`).toBe(1);
      const withGenres = fresh.filter((_card, index) => row[index].genres);
      expect(new Set(withGenres.map(({ own }) => own)).size, `${name}: one place for the row's genres`).toBe(1);
      expect(new Set(withGenres.map(({ pills }) => Math.round(pills[0].y))).size, `${name}: one level`).toBe(1);

      // Drawn in a wide window, which then becomes narrower with the cards in place.
      await mount(page, { width: 860, height: 844, phone: true });
      await mountCards(page, row, { columns: 3, cardWidth: phoneCardWidth(860, 3) });
      (await readPhoneCards(page)).forEach((card, index) => {
        if (row[index].genres) expectPhoneGenres(card, `${name} row at 860 px, card ${index}`);
      });
      await resize(width, 3);
      expect(await readPhoneCards(page), `${name}: as drawn at that width`).toEqual(fresh);
      // Two cards in a row instead, and three again.
      await resize(width, 2);
      (await readPhoneCards(page)).forEach((card, index) => {
        if (row[index].genres) expectPhoneGenres(card, `${name} row, wider card ${index}`);
      });
      await resize(width, 3);
      expect(await readPhoneCards(page), `${name}: three in a row again`).toEqual(fresh);
      if (name === 'long') {
        expect(withGenres[0].own, 'a first genre with no room beside the length has its own line').toBe(true);
        await page.screenshot({ path: `test-results/phone-card-genres-${width}.png` });
      }
    }
  });
}

test('a phone card made narrower before its next fit ends its genre in "…" and never cuts it', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  const genres = ['symphonic metal'];
  await mountCards(page, [{ ...PHONE_ROW.bare, genres }], { columns: 1, cardWidth: 260 });
  await expect(page.locator(GENRE_LABEL)).toHaveText(genres);
  const look = await page.evaluate(() => {
    host.style.gridTemplateColumns = '112px';
    const name = host.querySelector('.ui-metadata-pill__name');
    const pill = host.querySelector('.ui-metadata-pill').getBoundingClientRect();
    const length = host.querySelector('.album-length').getBoundingClientRect();
    return { squeezed: Boolean(name) && name.scrollWidth > name.clientWidth, end: name && getComputedStyle(name).textOverflow,
      clear: pill.right <= length.x + 0.5 || pill.y >= length.bottom - 0.5 };
  });
  expect(look).toEqual({ squeezed: true, end: 'ellipsis', clear: true });
});

for (const cardWidth of [112, 170]) {
  test(`a ${cardWidth} px phone card with many genres keeps its other lines whole and grows by no more than a genre line`, async ({ page }) => {
    await mount(page, { width: 390, height: 844, phone: true });
    const twins = [{ rating: 4 }, { sourceCategories: ['hoard'] }, {}];
    for (const [index, config] of twins.entries()) {
      const album = { title: `Album ${index}`, artist: 'Avlen', year: '1993', ...config };
      await mountCards(page, [{ ...album, genres: GENRES }], { columns: 1, cardWidth, align: 'start' });
      const [withGenres] = await readPhoneCards(page);
      expectPhoneGenres(withGenres, `twin ${index}`);
      await mountCards(page, [album], { columns: 1, cardWidth, align: 'start' });
      const [plain] = await readPhoneCards(page);
      const grown = withGenres.height - plain.height;
      expect(grown, `twin ${index}: no lower`).toBeGreaterThanOrEqual(-0.5);
      expect(grown, `twin ${index}: at most the label and its 6 px`).toBeLessThanOrEqual(withGenres.pills[0].height + 6 + 0.5);
    }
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

test('a phone list row fills the room beside its track count with genres and never covers the count', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  for (const cardWidth of [220, 260, 300, 350]) {
    await mountCards(page, [{ title: 'Debut', artist: 'Avlen', year: '1993', rating: 4, displayMode: 'list', genres: GENRES }], { columns: 1, cardWidth });
    const card = page.locator('section.album-card');
    await expectWholePillsOnly(card);
    const textRight = await card.locator('.track-count').evaluate((node) => {
      const range = document.createRange();
      range.selectNodeContents(node);
      return range.getBoundingClientRect().right;
    });
    const pills = await card.locator(GENRE_LABEL).all();
    if (pills.length) expect((await box(pills[0])).x, `${cardWidth} px`).toBeGreaterThanOrEqual(textRight + 5);
    if (cardWidth === 350) expect(pills.length).toBeGreaterThan(0);
  }
});

// Each line's width comes from the label's own measured widths, so the case says the same in any font.
test('at 390 px a list row whose line cannot hold the whole label gives up the number, then the name, and never cuts it', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  const NAME = 'atmospheric black metal';
  const six = [NAME, ...GENRES.slice(0, 5)];
  // The drawn width of a label nothing limits.
  const widthOf = (genres) => page.evaluate((names) => {
    const probe = document.createElement('div');
    probe.style.cssText = 'position:absolute;width:1000px';
    probe.innerHTML = buildMetadataPillListHtml(names, { countRest: true });
    document.body.append(probe);
    const { width } = probe.querySelector('.ui-metadata-pill').getBoundingClientRect();
    probe.remove();
    return width;
  }, genres);
  const [whole, name, bareNumber] = [await widthOf(six), await widthOf([NAME]), await widthOf(['+6'])];
  expect(whole).toBeGreaterThan(name + 4);
  expect(name).toBeGreaterThan(bareNumber + 9);
  for (const [genres, lineWidth, shown] of [
    [six, whole + 1, [`${NAME} +5`]], [six, whole - 1, [NAME]],
    // Room for a number alone shows nothing: "+6" says no genre.
    [six, name + 1, [NAME]], [six, name - 1, []], [six, bareNumber + 6, []],
    [[NAME], name + 1, [NAME]], [[NAME], name - 1, []],
  ]) {
    await page.evaluate(({ genres, lineWidth }) => {
      host.style.cssText = 'width:350px';
      host.innerHTML = buildGalleryCardHtml({ trackCount: 1, lengthDisplay: '46m', title: 'Debut', artist: 'Avlen', year: '2010', displayMode: 'list', genres, artboxHtml: '' });
      host.querySelector('.gallery-card__genre').style.maxWidth = `${lineWidth}px`;
      fitMetadataPillLists(host);
    }, { genres, lineWidth });
    const card = page.locator('section.album-card');
    const says = `${genres.length} genres in ${lineWidth} px`;
    expect((await box(card.locator('.ui-metadata-pill-list'))).w, says).toBeLessThanOrEqual(lineWidth + 0.5);
    await expect(card.locator(GENRE_LABEL), says).toHaveText(shown);
    await expectWholePillsOnly(card);
    if (shown.length) expect((await box(card.locator(GENRE_LABEL))).h, 'the phone keeps its label size').toBe(15);
  }
});

test('in Album Details a genre wider than its line ellipsizes inside its pill, and "…" lists its full name', async ({ page }) => {
  const LONG = 'atmospheric black metal and post-black metal';
  await mount(page, { width: 390, height: 844, phone: true });
  await page.evaluate((long) => {
    host.innerHTML = [[long], [long, 'black metal', 'folk']]
      .map((genres) => `<div style="width:170px;background:var(--panel)">${buildMetadataPillListHtml(genres)}</div>`).join('');
    fitMetadataPillLists(host);
  }, LONG);
  for (const [index, rest] of [[0, [LONG]], [1, [LONG, 'black metal', 'folk']]]) {
    const list = page.locator('.ui-metadata-pill-list').nth(index);
    const first = list.locator('> .ui-metadata-pill--genre').first();
    const more = list.locator('[data-metadata-pill-more]');
    await expect(first).toBeVisible();
    await expect(more).toBeVisible();
    const [listBox, firstBox, moreBox] = [await box(list), await box(first), await box(more)];
    // Whole pill borders inside the line: the name is cut by an ellipsis, never by the line's edge.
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

// The Album Details header's labels are one size: a genre label and "…" have the "Album" label's box and type.
async function mountHeader(page, { width, genres, hostWidth = 820, layout = 'classic_bar', tags = [] }) {
  await mount(page, { width, height: 844, phone: width < 600 });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/album-details-components.js') });
  // The app's base layout sizes every box by its border (runtime/base-layout.css).
  await page.addStyleTag({ content: '* { box-sizing: border-box; }' });
  await page.evaluate(({ genres, hostWidth, layout, tags }) => {
    host.style.cssText = `width:${hostWidth}px;max-width:100%;background:var(--panel);overflow:hidden auto;height:400px`;
    host.setAttribute('role', 'dialog');
    host.innerHTML = `${buildAlbumDetailsHeaderHtml({ layout, artist: 'Avlen', album: 'Medulla', year: '2004', releaseType: 'Album', tags, genres })}<p id="below" tabindex="0">Tracks</p>`;
    fitMetadataPillLists(host);
  }, { genres, hostWidth, layout, tags });
}

const labelLook = (locator) => locator.evaluate((node) => {
  const style = getComputedStyle(node);
  const rect = node.getBoundingClientRect();
  return { height: rect.height, middle: rect.top + rect.height / 2, fontSize: style.fontSize, fontWeight: style.fontWeight,
    padding: `${style.paddingTop} ${style.paddingRight} ${style.paddingBottom} ${style.paddingLeft}`, radius: style.borderTopLeftRadius };
});

for (const width of [1440, 390]) {
  test(`at ${width} px every label in the Album Details header has the "Album" label's size, "…" included`, async ({ page }) => {
    await mountHeader(page, { width, genres: GENRES, hostWidth: width < 600 ? 350 : 820 });
    const type = await labelLook(page.locator('.album-details-header__release-type'));
    const genre = page.locator('.album-details-header__genres > .ui-metadata-pill--genre:visible').first();
    await expect(genre).toBeVisible();
    const genreLook = await labelLook(genre);
    const moreLook = await labelLook(page.locator('.album-details-header__genres > [data-metadata-pill-more]'));
    expect(type.height).toBeGreaterThanOrEqual(24);
    // A window narrower than 720 px gives the genres the next line of the header, one 8 px gap below; a wider one keeps
    // every label on the type label's line.
    const line = type.middle + (width < 720 ? type.height + 8 : 0);
    for (const [name, look] of [['a genre label', genreLook], ['the "…" label', moreLook]]) {
      expect(look.height, `${name}: height`).toBe(type.height);
      expect(Math.abs(look.middle - line), `${name}: on the labels' line`).toBeLessThanOrEqual(0.5);
      expect(look.radius, `${name}: radius`).toBe(type.radius);
    }
    expect({ fontSize: genreLook.fontSize, fontWeight: genreLook.fontWeight, padding: genreLook.padding })
      .toEqual({ fontSize: type.fontSize, fontWeight: type.fontWeight, padding: type.padding });
    // Its own colours stay: the gold tone, not the type label's accent.
    const colours = (locator) => locator.evaluate((node) => getComputedStyle(node).color);
    expect(await colours(genre)).not.toBe(await colours(page.locator('.album-details-header__release-type')));
    // A card's pills keep their compact size.
    await page.evaluate(() => host.insertAdjacentHTML('beforeend', `<div style="width:300px">${buildMetadataPillListHtml(['folk'], { countRest: true })}</div>`));
    expect((await labelLook(page.locator('[data-metadata-pill-fit="count"] .ui-metadata-pill'))).height).toBeLessThan(type.height);
  });

  test(`at ${width} px the rest opens under "…", as wide as its labels, inside its dialog`, async ({ page }) => {
    await mountHeader(page, { width, genres: GENRES, hostWidth: width < 600 ? 350 : 820 });
    const list = page.locator('.album-details-header__genres');
    const more = list.locator('[data-metadata-pill-more]');
    await more.click();
    const popover = list.locator('.ui-metadata-pill-popover');
    await expect(popover).toBeVisible();
    const [moreBox, popBox, hostBox] = [await box(more), await box(popover), await box(page.locator('#host'))];
    // Anchored to the pill: left edges together, or right edges together where it would leave the dialog.
    const flipped = moreBox.x + popBox.w > hostBox.right - 8;
    if (flipped) expect(Math.abs(popBox.right - moreBox.right), 'right edges together').toBeLessThanOrEqual(Math.max(2, hostBox.x + 8 - (moreBox.right - popBox.w)));
    else expect(Math.abs(popBox.x - moreBox.x), 'left edges together').toBeLessThanOrEqual(2);
    expect(popBox.y).toBeGreaterThanOrEqual(moreBox.bottom);
    expect(popBox.y - moreBox.bottom).toBeLessThanOrEqual(8);
    expect(popBox.x).toBeGreaterThanOrEqual(hostBox.x);
    expect(popBox.right).toBeLessThanOrEqual(hostBox.right);
    // No dead space: as wide as its own labels and padding, up to its widest allowed line.
    const content = await popover.evaluate((node) => {
      const pills = [...node.querySelectorAll('.ui-metadata-pill')].map((pill) => pill.getBoundingClientRect());
      const style = getComputedStyle(node);
      const rows = new Set(pills.map((rect) => Math.round(rect.top))).size;
      return { rows, right: Math.max(...pills.map((rect) => rect.right)), left: Math.min(...pills.map((rect) => rect.left)),
        padding: parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) + parseFloat(style.borderLeftWidth) + parseFloat(style.borderRightWidth) };
    });
    if (content.rows === 1) expect(Math.abs(popBox.w - (content.right - content.left + content.padding))).toBeLessThanOrEqual(1);
    expect(popBox.w).toBeLessThanOrEqual(320);
  });
}

// The genres' line as drawn: the names shown, whether "…" is, and whether each stands whole inside the header.
const readGenreLine = (page) => page.locator('.album-details-header__genres, .album-details-genres > .ui-metadata-pill-list').evaluate((list) => {
  const pills = [...list.children].filter((pill) => pill.matches('.ui-metadata-pill') && !pill.hidden);
  const edge = list.closest('.album-details-header, .album-details-genres').getBoundingClientRect().right;
  return { names: pills.filter((pill) => !pill.matches('[data-metadata-pill-more]')).map((pill) => pill.textContent),
    more: pills.some((pill) => pill.matches('[data-metadata-pill-more]')),
    whole: pills.every((pill) => pill.scrollWidth <= pill.clientWidth && pill.getBoundingClientRect().right <= edge + 0.5),
    lines: new Set(pills.map((pill) => Math.round(pill.getBoundingClientRect().top))).size };
});

const SIX = ['experimental', 'electronic', 'art pop', 'beatboxing', 'ambient', 'indie rock'];

test('a header wide enough shows all six genres and no "…"; narrower it shows whole ones and "…", and widening brings them back', async ({ page }) => {
  await mountHeader(page, { width: 1440, hostWidth: 1100, genres: SIX });
  const wide = { names: SIX, more: false, whole: true, lines: 1 };
  expect(await readGenreLine(page)).toEqual(wide);
  const resize = (width) => page.evaluate((next) => { host.style.width = `${next}px`; }, width);
  await resize(440);
  await expect.poll(async () => (await readGenreLine(page)).more).toBe(true);
  const narrow = await readGenreLine(page);
  expect(narrow.names.length).toBeGreaterThan(0);
  expect(narrow.names).toEqual(SIX.slice(0, narrow.names.length));
  expect(narrow).toMatchObject({ whole: true, lines: 1 });
  // An open list of the rest stays as it is while the window widens, and the line is fitted when it closes.
  const more = page.locator('[data-metadata-pill-more]');
  const popover = page.locator('.ui-metadata-pill-popover');
  await more.click();
  await expect(popover.locator('.ui-metadata-pill')).toHaveText(SIX.slice(narrow.names.length));
  await resize(1100);
  await page.evaluate(() => new Promise((resolve) => { requestAnimationFrame(() => requestAnimationFrame(resolve)); }));
  await expect(popover.locator('.ui-metadata-pill')).toHaveText(SIX.slice(narrow.names.length));
  expect((await readGenreLine(page)).names).toEqual(narrow.names);
  await page.keyboard.press('Escape');
  await expect(popover).toHaveCount(0);
  expect(await readGenreLine(page)).toEqual(wide);
});

// The width alone decides: the narrowest header that holds all six has no "…", one 2 px narrower has it.
test('the last genre gives way to "…" only when the line is too narrow for it', async ({ page }) => {
  await mountHeader(page, { width: 1440, hostWidth: 1100, genres: SIX });
  const slack = await page.evaluate(() => {
    const last = [...document.querySelectorAll('.album-details-header__genres > .ui-metadata-pill--genre')].at(-1);
    return document.querySelector('.album-details-header').getBoundingClientRect().right - last.getBoundingClientRect().right;
  });
  // What stands right of the genres (the header's buttons or its empty subtitle, and the gap before it) keeps its place.
  const beside = await page.evaluate(() => {
    const header = document.querySelector('.album-details-header');
    const gap = parseFloat(getComputedStyle(header).columnGap);
    return [...header.children].slice(1).filter((part) => part.getClientRects().length)
      .reduce((total, part) => total + gap + part.getBoundingClientRect().width, 0);
  });
  const exact = 1100 - Math.floor(slack - beside);
  await page.evaluate((width) => { host.style.width = `${width}px`; }, exact - 3);
  await expect.poll(async () => (await readGenreLine(page)).more).toBe(true);
  expect(await readGenreLine(page)).toMatchObject({ whole: true, lines: 1 });
  await page.evaluate((width) => { host.style.width = `${width}px`; }, exact + 1);
  await expect.poll(() => readGenreLine(page)).toEqual({ names: SIX, more: false, whole: true, lines: 1 });
});

test('the phone\'s genre block shows every genre its line holds, and whole ones with "…" where it does not', async ({ page }) => {
  await mountHeader(page, { width: 390, hostWidth: 350, genres: [] });
  for (const [genres, all] of [[['folk', 'idm', 'pop', 'jazz', 'rock'], true], [GENRES, false]]) {
    await page.evaluate((names) => {
      host.innerHTML = buildAlbumDetailsGenresHtml({ musicbrainz_genres: names });
      fitMetadataPillLists(host);
    }, genres);
    const line = await readGenreLine(page);
    expect(line.names).toEqual(all ? genres : genres.slice(0, line.names.length));
    expect(line.names.length).toBeGreaterThan(0);
    expect(line).toMatchObject({ more: !all, whole: true, lines: 1 });
  }
});

test('a list near the dialog\'s right edge opens its rest leftwards, right edges together', async ({ page }) => {
  await mount(page, { width: 1440 });
  await page.evaluate((genres) => {
    host.style.cssText = 'width:420px;height:300px;overflow:hidden auto;background:var(--panel);display:flex;justify-content:flex-end';
    host.innerHTML = `<div style="width:150px">${buildMetadataPillListHtml(genres, { size: 'label' })}</div>`;
    fitMetadataPillLists(host);
  }, GENRES.slice(0, 9));
  const more = page.locator('[data-metadata-pill-more]');
  await more.click();
  const [moreBox, popBox, hostBox] = [await box(more), await box(page.locator('.ui-metadata-pill-popover')), await box(page.locator('#host'))];
  expect(popBox.w).toBeGreaterThan(hostBox.right - moreBox.x, 'it would not fit to the right');
  expect(Math.abs(popBox.right - moreBox.right)).toBeLessThanOrEqual(2);
  expect(popBox.x).toBeGreaterThanOrEqual(hostBox.x);
});

// The open rest lies over the middle of the line under the header, as a popup does: the pointer goes to that line's
// free start.
async function lineStartClearOfTheRest(page) {
  const [below, rest] = [await box(page.locator('#below')), await box(page.locator('.ui-metadata-pill-popover'))];
  expect(rest.x, 'the line starts left of the open rest').toBeGreaterThan(below.x + 20);
  return { x: 10, y: below.h / 2 };
}

test('hover and keyboard focus reveal the rest; leaving closes it; a press keeps it open', async ({ page }) => {
  await mountHeader(page, { width: 1440, genres: GENRES });
  const more = page.locator('[data-metadata-pill-more]');
  const popover = page.locator('.ui-metadata-pill-popover');
  await more.hover();
  await expect(popover).toBeVisible();
  await expect(more).toHaveAttribute('aria-expanded', 'true');
  // The pointer crosses to the rest without closing it, then leaves.
  await popover.locator('.ui-metadata-pill').first().hover();
  await expect(popover).toBeVisible();
  await page.locator('#below').hover({ position: await lineStartClearOfTheRest(page) });
  await expect(popover).toHaveCount(0);
  // Keyboard focus reveals it; moving on closes it.
  for (let presses = 0; presses < 8 && !(await more.evaluate((node) => node === document.activeElement)); presses += 1) {
    await page.keyboard.press('Tab');
  }
  await expect(more).toBeFocused();
  await expect(popover).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(popover).toHaveCount(0);
  // A press on "…" keeps open what hover revealed, though the pointer leaves.
  await more.click();
  await page.locator('#below').hover({ position: await lineStartClearOfTheRest(page) });
  await expect(popover).toBeVisible();
  await more.click();
  await expect(popover).toHaveCount(0);
});

test('a press outside and Escape close the open rest at once, and Escape leaves the dialog open', async ({ page }) => {
  await mountHeader(page, { width: 1440, genres: GENRES });
  // The dialog's own Escape handler, as Album Details has one in the capture phase of the document.
  await page.evaluate(() => {
    window.dialogClosed = 0;
    window.pressed = 0;
    document.addEventListener('keydown', (event) => { if (event.key === 'Escape') { window.dialogClosed += 1; host.hidden = true; } }, true);
    document.getElementById('below').addEventListener('click', () => { window.pressed += 1; });
  });
  const more = page.locator('[data-metadata-pill-more]');
  const open = () => page.evaluate(() => Boolean(document.querySelector('.ui-metadata-pill-popover')));
  await more.click();
  expect(await open()).toBe(true);
  // Read in the same task as the press: no timer, frame or transition stands between the press and the close.
  const afterPress = await page.evaluate(() => {
    const target = document.getElementById('below');
    target.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, isPrimary: true, button: 0 }));
    return Boolean(document.querySelector('.ui-metadata-pill-popover'));
  });
  expect(afterPress, 'gone within the press itself').toBe(false);
  await more.click();
  expect(await open()).toBe(true);
  await page.locator('#below').click({ position: await lineStartClearOfTheRest(page) });
  expect(await open(), 'gone right after a real click outside, with no wait').toBe(false);
  expect(await page.evaluate(() => window.pressed), 'the press still acts where it landed').toBe(1);

  await more.click();
  expect(await open()).toBe(true);
  await page.keyboard.press('Escape');
  expect(await open(), 'gone right after Escape, with no wait').toBe(false);
  expect(await page.evaluate(() => window.dialogClosed), 'the dialog did not get that Escape').toBe(0);
  await expect(page.locator('#host')).toBeVisible();
  await page.keyboard.press('Escape');
  expect(await page.evaluate(() => window.dialogClosed), 'the next Escape is the dialog\'s').toBe(1);
});

// One line: the year's text and every label (type, edition, genres, "…") share a vertical centre, and every label
// is as tall as the type label. Labels that wrap share their own line's centre.
const readHeaderLine = (page) => page.evaluate(() => {
  const line = document.querySelector('.album-details-header__secondary, .album-details-header__tags');
  const textBox = (node) => { const range = document.createRange(); range.selectNodeContents(node); return range.getBoundingClientRect(); };
  const read = (node, kind) => {
    const box = node.getBoundingClientRect();
    const text = textBox(node);
    return { kind, top: box.top, height: box.height, centre: box.top + box.height / 2, textCentre: text.top + text.height / 2 };
  };
  const items = [];
  for (const node of line.children) {
    if (node.matches('[data-metadata-pill-list]')) {
      for (const pill of node.querySelectorAll(':scope > .ui-metadata-pill:not([hidden])')) items.push(read(pill, pill.matches('[data-metadata-pill-more]') ? 'more' : 'genre'));
    } else if (node.matches('.album-details-header__release-type')) items.push(read(node, 'type'));
    else if (node.matches('.album-details-header__tag')) items.push(read(node, 'edition'));
    else if (!node.className) items.push(read(node, 'year'));
  }
  return items;
});

function expectOneCentrePerLine(items) {
  const labels = items.filter((item) => item.kind !== 'year');
  const type = labels.find((item) => item.kind === 'type');
  for (const label of labels) expect(label.height, `${label.kind}: the type label's height`).toBe(type.height);
  // A line's members: those whose boxes overlap its first member's.
  const lines = [];
  for (const item of items) {
    const line = lines.find((members) => Math.abs(members[0].centre - item.centre) < type.height / 2);
    if (line) line.push(item); else lines.push([item]);
  }
  for (const members of lines) {
    // A label's text sits on its box's centre; the year has no box of its own, so its text is what is compared.
    const centres = members.flatMap((item) => (item.kind === 'year' ? [item.textCentre] : [item.centre, item.textCentre]));
    expect(Math.max(...centres) - Math.min(...centres), `one centre on a line (${members.map((item) => item.kind).join(', ')})`).toBeLessThanOrEqual(1);
  }
  return lines;
}

for (const width of [1440, 390]) {
  test(`at ${width} px the year and the type, edition, genre and "…" labels share one centre and one height`, async ({ page }) => {
    await mountHeader(page, { width, genres: GENRES, hostWidth: width < 600 ? 350 : 820, layout: 'stacked_bar', tags: ['Boxed Anniversary Edition'] });
    const items = await readHeaderLine(page);
    const kinds = items.map((item) => item.kind);
    expect(kinds.slice(0, 3)).toEqual(['year', 'type', 'edition']);
    if (width >= 600) {
      expect(kinds.filter((kind) => kind === 'genre').length).toBeGreaterThanOrEqual(2);
      expect(kinds.at(-1)).toBe('more');
    }
    expect(expectOneCentrePerLine(items)).toHaveLength(1);
    // The edition is a secondary label: grey where the type label is blue and a genre gold, its text the full muted grey
    // and its outline three quarters of it.
    const look = (selector) => page.locator(selector).first().evaluate((node) => {
      const style = getComputedStyle(node); return { color: style.color, border: style.borderTopColor }; });
    const [type, edition, genre] = [await look('.album-details-header__release-type'), await look('.album-details-header__tag'), await look('.album-details-header__genres .ui-metadata-pill--genre')];
    expect(edition.color).not.toBe(type.color);
    expect(edition.border).not.toBe(type.border);
    expect(edition.color).not.toBe(genre.color);
    // A computed colour is "rgb(r, g, b)", "rgba(r, g, b, a)" or "color(srgb r g b / a)" with shares of one.
    const channels = (value) => { const parts = value.replace(/^color\(srgb/, '').match(/[\d.]+/g).map(Number);
      const scale = value.startsWith('color(') ? 255 : 1; return { rgb: parts.slice(0, 3).map((part) => part * scale), alpha: parts[3] ?? 1 }; };
    const spread = (value) => Math.max(...channels(value).rgb) - Math.min(...channels(value).rgb);
    const light = (value) => channels(value).rgb.reduce((sum, part) => sum + part, 0) / 3;
    expect(spread(edition.color), 'grey text: its channels lie close together').toBeLessThan(60);
    expect(spread(edition.border), 'a grey outline').toBeLessThan(60);
    expect(spread(type.color), 'the type label stays coloured').toBeGreaterThan(100);
    const muted = await page.evaluate(() => {
      const probe = document.querySelector('.album-details-header').appendChild(document.createElement('i'));
      probe.style.color = 'var(--appearance-muted, #9aa7b6)';
      const { color } = getComputedStyle(probe); probe.remove(); return color; });
    expect(channels(edition.color).rgb.map(Math.round), 'text of the full muted grey').toEqual(channels(muted).rgb.map(Math.round));
    expect(channels(edition.color).alpha).toBe(1);
    expect(channels(edition.border).alpha, 'an outline of three quarters').toBeCloseTo(0.75, 2);
    expect(light(edition.color), 'text that reads on the dark panel').toBeGreaterThan(125);
    await page.evaluate(() => document.querySelector('.album-details-header__tag').insertAdjacentHTML('afterend', '<span class="album-details-header__tag album-details-header__tag--missing">Missing</span>'));
    expect((await look('.album-details-header__tag--missing')).color, 'Missing keeps its warning colour').not.toBe(edition.color);
  });
}

test('labels that wrap to a second line keep one height, and one centre on each line', async ({ page }) => {
  // The header's own line gives way before it wraps (the genres, then the edition, end in "…"), so the labels are
  // wrapped here by a line that lets none of them shrink.
  await mountHeader(page, { width: 390, genres: GENRES, hostWidth: 350, layout: 'stacked_bar', tags: ['Boxed Anniversary Edition'] });
  await page.addStyleTag({ content: `.album-details-header__secondary { flex-wrap: wrap; width: 230px; }
    .album-details-header__secondary > *, .album-details-header__secondary .ui-metadata-pill { flex: none; }
    .album-details-header__secondary .ui-metadata-pill-list { flex-wrap: wrap; row-gap: 8px; }` });
  const items = await readHeaderLine(page);
  expect(items.map((item) => item.kind)).toEqual(expect.arrayContaining(['year', 'type', 'edition', 'genre', 'more']));
  expect(expectOneCentrePerLine(items).length).toBeGreaterThanOrEqual(2);
});
