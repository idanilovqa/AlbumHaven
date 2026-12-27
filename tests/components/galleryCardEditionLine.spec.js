const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const path = require('node:path');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const STYLES = ['runtime/base-layout.css', 'runtime/non-album-and-player.css', 'runtime/album-artbox-and-gallery-card.css', 'gallery-main.css', 'button-component.css'];
const LONG = 'Lanterns Over the Northern Gate and the Slow Cold Sea';
const ALBUMS = [
  { key: 'third', name: LONG, card_edition: 'Anniversary Edition' },
  { key: 'second', name: 'Amber Cedar', card_edition: 'Northern Version' },
  { key: 'after', name: 'Paper Lamps', card_edition: 'Mono' },
  { key: 'after-two-lines', name: 'Lanterns Over the Northern Gate', card_edition: 'Mono' },
  { key: 'plain', name: LONG },
].map((album) => ({ album_artist: 'Example Band', year: '1994', track_count_preview: 9, total_duration_display: '36m 12s', ...album }));

// Real cards from the runtime bundle in the gallery's own row, fitted by the step the gallery runs as it renders.
async function mountCards(page, cardWidth) {
  await page.setContent(`<body style="margin:0;font-family:Arial,sans-serif">
    <div id="albums-scroll" hidden><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>
    <div class="artist-rows"><div id="cards" class="album-row" style="grid-template-columns:repeat(${ALBUMS.length}, ${cardWidth}px);justify-content:start;"></div></div></body>`);
  for (const file of STYLES) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  for (const file of ['button-component.js', 'runtime-bundle.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  await page.evaluate((albums) => {
    document.getElementById('cards').innerHTML = albums.map((album) => albumCardHtml(album, { displayMode: 'cards' })).join('');
    fitGalleryCardEditions(document);
  }, ALBUMS);
}

function readCards(page) {
  return page.evaluate(() => Object.fromEntries([...document.querySelectorAll('#cards .album-card')].map((card) => {
    const button = card.querySelector('.album-title-button');
    const name = card.querySelector('.gallery-card__title-name') || button.querySelector('[data-gallery-metadata-text]');
    const edition = card.querySelector('.gallery-card__edition');
    const text = document.createRange();
    text.selectNodeContents(name);
    const cut = Math.min(name.getBoundingClientRect().bottom, button.getBoundingClientRect().bottom);
    const tops = [...new Set([...text.getClientRects()].map((line) => Math.round(line.top)))];
    const nameLines = tops.filter((top) => top < cut - 2);
    const box = edition?.getBoundingClientRect();
    return [card.getAttribute('data-gallery-card-key'), {
      height: button.getBoundingClientRect().height,
      nameLines: nameLines.length,
      nameLinesNeeded: tops.length,
      // The edition's line counted from the title's first line, and whether all of it shows inside the title.
      editionLine: box ? 1 + Math.round((box.top - nameLines[0]) / parseFloat(getComputedStyle(button).lineHeight)) : null,
      editionWhole: box ? box.bottom <= button.getBoundingClientRect().bottom + 1 && box.right <= button.getBoundingClientRect().right + 1 && edition.scrollWidth <= edition.clientWidth + 1 : null,
      editionPieces: edition ? edition.getClientRects().length : 0,
      editionAtLineStart: box ? Math.abs(box.left - button.getBoundingClientRect().left) < 1.5 : null,
    }];
  })));
}

test('a card keeps its title\'s two lines and shows the edition whole: after the title, on the next line, or on a third', async ({ page }) => {
  await page.setViewportSize({ width: 1200, height: 700 });
  await mountCards(page, 200);
  const cards = await readCards(page);

  // A title longer than two lines: both lines stay, and the edition takes a third line of its own.
  expect(cards.third).toMatchObject({ nameLines: 2, editionLine: 3, editionWhole: true, editionPieces: 1, editionAtLineStart: true });
  expect(cards.third.nameLinesNeeded).toBeGreaterThan(2);
  // The same title without an edition is cut the same way, and its title is one line shorter.
  expect(cards.plain.nameLines).toBe(2);
  expect(cards.third.height - cards.plain.height).toBeGreaterThan(15);
  expect(cards.third.height - cards.plain.height).toBeLessThan(30);
  // A one-line title with no room beside it: the edition starts the second line.
  expect(cards.second).toMatchObject({ nameLines: 1, editionLine: 2, editionWhole: true, editionPieces: 1, editionAtLineStart: true });
  // Room on the title's last line, of a one-line and of a two-line title: the edition follows it there.
  expect(cards.after).toMatchObject({ nameLines: 1, editionLine: 1, editionWhole: true, editionPieces: 1, editionAtLineStart: false });
  expect(cards['after-two-lines']).toMatchObject({ nameLines: 2, editionLine: 2, editionWhole: true, editionPieces: 1, editionAtLineStart: false });
  // A title with its edition within two lines is no taller than a two-line title.
  expect(cards.second.height).toBe(cards.plain.height);
  expect(cards['after-two-lines'].height).toBe(cards.plain.height);
});

test('a card whose width changes places its edition again', async ({ page }) => {
  await page.setViewportSize({ width: 2600, height: 700 });
  await mountCards(page, 200);
  expect((await readCards(page)).third.editionLine).toBe(3);
  // Wide enough for the whole title and its edition within two lines: the third line goes.
  await page.evaluate((count) => {
    document.getElementById('cards').style.gridTemplateColumns = `repeat(${count}, 480px)`;
    fitGalleryCardEditions(document);
  }, ALBUMS.length);
  const wide = await readCards(page);
  expect(wide.third).toMatchObject({ editionWhole: true, editionPieces: 1 });
  expect(wide.third.editionLine).toBeLessThanOrEqual(2);
  expect(wide.third.nameLines).toBe(wide.third.nameLinesNeeded);
  // Narrow again: the third line returns.
  await page.evaluate((count) => {
    document.getElementById('cards').style.gridTemplateColumns = `repeat(${count}, 200px)`;
    fitGalleryCardEditions(document);
  }, ALBUMS.length);
  expect((await readCards(page)).third).toMatchObject({ nameLines: 2, editionLine: 3, editionWhole: true });
});

test('a phone card with its edition on a third line still fills both lines of its cut title', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 760 });
  await page.setContent('<!doctype html><html><body><main class="fixture"></main></body></html>');
  for (const file of ['runtime/base-layout.css', 'runtime/running-line.css', 'runtime/non-album-and-player.css', 'gallery-main.css', 'mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  }
  await page.addStyleTag({ content: '.fixture { margin: 16px; display: grid; grid-template-columns: repeat(3, 110px); gap: 12px; }' });
  for (const file of ['markup-format-helpers.js', 'gallery-main-components.js', 'running-line.js', 'compact-player-helpers.js', 'mobile-navigation.js', 'gallery-card-component.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
  }
  await page.evaluate((title) => {
    const root = document.querySelector('.fixture');
    root.innerHTML = [{ edition: 'Mono' }, {}].map((extra, index) => buildGalleryCardHtml({
      identity: `phone-${index}`, albumKey: `phone-${index}`, displayMode: 'cards',
      title, artist: 'Example Band', year: '1994', trackCount: 9, lengthDisplay: '36m 12s', ...extra,
    })).join('');
    // The order the gallery runs them in as it renders.
    fitGalleryCardEditions(root);
    syncGalleryCardMetadataMotion(root);
  }, LONG);
  const read = (index) => page.locator('.fixture .album-card').nth(index).locator('.album-title-button').evaluate((button) => {
    const name = button.querySelector('.gallery-card__title-name') || button.querySelector('[data-gallery-metadata-text]');
    const edition = button.querySelector('.gallery-card__edition');
    const range = document.createRange();
    range.selectNodeContents(name);
    const cut = Math.min(name.getBoundingClientRect().bottom, button.getBoundingClientRect().bottom);
    const rows = [];
    for (const rect of range.getClientRects()) {
      if (rect.top >= cut - 2) continue;
      const row = rows.find((item) => Math.abs(item.top - rect.top) < 2);
      if (row) row.right = Math.max(row.right, rect.right); else rows.push({ top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right });
    }
    const box = edition?.getBoundingClientRect();
    return {
      width: button.clientWidth, rows: rows.map((row) => row.right - row.left), clamped: button.classList.contains('gallery-card__title--clamped'),
      editionBelowTitle: box ? box.top >= rows.at(-1).bottom - 2 : null,
      editionWhole: box ? box.bottom <= button.getBoundingClientRect().bottom + 1 && edition.scrollWidth <= edition.clientWidth + 1 : null,
    };
  });
  await expect.poll(async () => (await read(0)).clamped).toBe(true);
  await expect.poll(async () => (await read(1)).clamped).toBe(true);
  const [withEdition, plain] = [await read(0), await read(1)];
  // The same two filled lines with and without the edition; the edition whole on the line below them.
  expect(withEdition.rows).toHaveLength(2);
  expect(withEdition.rows[0]).toBeGreaterThan(withEdition.width * 0.85);
  expect(withEdition.rows[1]).toBeGreaterThan(withEdition.width * 0.85);
  expect(withEdition.rows.map(Math.round)).toEqual(plain.rows.map(Math.round));
  expect(withEdition).toMatchObject({ editionBelowTitle: true, editionWhole: true });
});
