const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Text the app shows is ordinary text: a mouse drag highlights it and it copies. Rows that a press, hold or drag
// also selects (Loose Tracks, the Edits Queue) keep those gestures where the press starts off the text.
const root = path.join(__dirname, '..', '..');
const url = 'http://selectable-text.test/';
const css = ['runtime/base-layout.css', 'button-component.css', 'runtime/compact-data-table.css',
  'runtime/album-track-table.css', 'runtime/album-details-components.css', 'runtime/track-modal-and-lightbox.css',
  'runtime/trigger-anchor.css'];
const js = ['runtime/browser-scheduling-helpers.js', 'button-component.js', 'runtime/compact-data-table.js', 'runtime/player-track-source.js',
  'runtime/album-track-table.js', 'runtime/trigger-anchor.js'];

async function mount(page, { controller = false, tableConfig = {} } = {}) {
  await page.setViewportSize({ width: 960, height: 720 });
  await page.route(url, (route) => route.fulfill({
    contentType: 'text/html; charset=utf-8',
    body: `<!doctype html><html><head><style>
      body { margin: 0; padding: 32px; background: #080d16; color: #f3f6fa; font: 14px Arial, sans-serif; }
    </style></head><body>
      <div class="track-modal-dialog" role="dialog" aria-labelledby="album-title">
        <header class="track-modal-header"><div class="album-details-header">
          <div class="album-details-header__identity">
            <h2 id="album-title" class="album-details-header__primary">Fixture Harbour Lights</h2>
            <div class="album-details-header__secondary">Fixture Duo · 2009 · ALBUM</div>
          </div>
        </div></header>
        <div class="track-modal-body"><main class="track-modal-main"><div class="track-modal-list" id="table-host"></div></main></div>
      </div>
    </body></html>`,
  }));
  await page.goto(url);
  for (const file of css) await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  await page.addScriptTag({ content: `function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'); }` });
  for (const file of js) await page.addScriptTag({ path: path.join(root, 'music_app/static/js', file) });
  await page.evaluate(({ withController, config }) => {
    installPanelSelectionBoundary();
    const host = document.getElementById('table-host');
    // Loose Tracks is a page, not a dialog: at the dialog's width its File path column is hidden.
    if (config.showPath) document.body.append(host);
    host.innerHTML = buildAlbumTrackTableHtml({
      groups: [{ discNumber: 1, tracks: [
        { path: 'one.flac', title: 'Lantern Overture', trackNumber: 1, duration: '8:11', secondaryArtist: 'Fixture Folk Band' },
        { path: 'two.flac', title: 'Second Harbour', trackNumber: 2, duration: '5:11' },
        { path: 'three.flac', title: 'Third Harbour', trackNumber: 3, duration: '5:29' },
        { path: 'four.flac', title: 'Fourth Harbour', trackNumber: 4, duration: '5:43' },
      ] }],
      totalLength: '24m',
      ...config,
    });
    window.rowClicks = 0;
    host.querySelectorAll('[data-track-row-path]').forEach(row => row.addEventListener('click', () => { window.rowClicks += 1; }));
    if (withController) window.controller = new TrackSelectionController(host);
  }, { withController: controller, config: tableConfig });
}

// Drags from the first character of `text` to its last, inside `locator`, with real mouse events.
async function dragAcross(page, locator, text) {
  const box = await locator.evaluate((element, wanted) => {
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const start = node.data.indexOf(wanted);
      if (start < 0) continue;
      const range = document.createRange();
      range.setStart(node, start); range.setEnd(node, start + 1);
      const first = range.getBoundingClientRect();
      range.setStart(node, start + wanted.length - 1); range.setEnd(node, start + wanted.length);
      const last = range.getBoundingClientRect();
      return { x0: first.left + 1, x1: last.right - 0.5, y: (first.top + first.bottom) / 2 };
    }
    return null;
  }, text);
  expect(box, `"${text}" is drawn`).not.toBeNull();
  await page.mouse.move(box.x0, box.y);
  await page.mouse.down();
  for (let step = 1; step <= 6; step += 1) await page.mouse.move(box.x0 + ((box.x1 - box.x0) * step) / 6, box.y);
  await page.mouse.up();
}

const selectedText = page => page.evaluate(() => String(document.getSelection()).trim());

test('Album Details header and track cells highlight with the mouse and copy their text', async ({ page }) => {
  await mount(page);
  await dragAcross(page, page.locator('.album-details-header__secondary'), 'Fixture Duo');
  expect(await selectedText(page)).toBe('Fixture Duo');

  const firstRow = page.locator('[data-track-row-path="one.flac"]');
  for (const text of ['Lantern Overture', 'Fixture Folk Band', '8:11']) {
    await dragAcross(page, firstRow, text);
    expect(await selectedText(page)).toBe(text);
  }
  // Ctrl+C copies it: the browser's copy carries the highlighted text.
  await page.evaluate(() => document.addEventListener('copy', () => { window.copied = String(document.getSelection()); }));
  await page.keyboard.press('Control+C');
  expect(await page.evaluate(() => window.copied?.trim())).toBe('8:11');
});

test('a selectable-row table highlights cell text without selecting or clicking the row', async ({ page }) => {
  await mount(page, { controller: true });
  const row = page.locator('[data-track-row-path="two.flac"]');
  await dragAcross(page, row, 'Second Harbour');
  expect(await selectedText(page)).toBe('Second Harbour');
  await expect(page.locator('.album-track-table__row--selected')).toHaveCount(0);
  expect(await page.evaluate(() => window.rowClicks)).toBe(0);

  // Text across rows, started on text, is a text selection too.
  const from = page.locator('[data-track-row-path="three.flac"] .album-track-table__title');
  const to = page.locator('[data-track-row-path="four.flac"] .album-track-table__title');
  const a = await from.boundingBox();
  const b = await to.boundingBox();
  await page.mouse.move(a.x + 2, a.y + a.height / 2);
  await page.mouse.down();
  await page.mouse.move(b.x + 20, b.y + b.height / 2, { steps: 8 });
  await page.mouse.up();
  expect(await selectedText(page)).toMatch(/^Third Harbour[\s\S]*Fo/);
  await expect(page.locator('.album-track-table__row--selected')).toHaveCount(0);
});

test('a selectable-row table still clicks, holds and drags rows from off the text', async ({ page }) => {
  await mount(page, { controller: true });
  const rows = page.locator('[data-track-row-path]');
  const blankOf = async (index) => {
    const box = await rows.nth(index).boundingBox();
    const title = await rows.nth(index).locator('.album-track-table__title').boundingBox();
    return { x: title.x + title.width + 12, y: box.y + box.height / 2 };
  };

  // A plain click reaches the row.
  const second = await blankOf(1);
  await page.mouse.click(second.x, second.y);
  expect(await page.evaluate(() => window.rowClicks)).toBe(1);
  // A plain click on the row's text reaches the row too.
  const title = await rows.nth(2).locator('.album-track-table__title').boundingBox();
  await page.mouse.click(title.x + 4, title.y + title.height / 2);
  expect(await page.evaluate(() => window.rowClicks)).toBe(2);
  await expect(page.locator('.album-track-table__row--selected')).toHaveCount(0);

  // Holding a row selects it; then a click on another row adds it, its text or not.
  await page.mouse.move(second.x, second.y);
  await page.mouse.down();
  await page.waitForTimeout(700);
  await page.mouse.up();
  await expect(rows.nth(1)).toHaveClass(/album-track-table__row--selected/);
  await page.mouse.click(title.x + 4, title.y + title.height / 2);
  await expect(rows.nth(2)).toHaveClass(/album-track-table__row--selected/);
  await page.evaluate(() => window.controller.clear());

  // A drag that starts off the text selects the rows it crosses and highlights no text.
  const first = await blankOf(0);
  const fourth = await blankOf(3);
  await page.mouse.move(first.x, first.y);
  await page.mouse.down();
  await page.mouse.move(fourth.x, fourth.y, { steps: 8 });
  await page.mouse.up();
  await expect(page.locator('.album-track-table__row--selected')).toHaveCount(4);
  expect(await selectedText(page)).toBe('');
});

test('once a row is selected, a drag that starts on text selects the rows it crosses, one from a selected row unselects them, and no text highlights', async ({ page }) => {
  await mount(page, { controller: true });
  const rows = page.locator('[data-track-row-path]');
  const selected = page.locator('.album-track-table__row--selected');
  const onTitle = async (index) => {
    const title = await rows.nth(index).locator('.album-track-table__title').boundingBox();
    return { x: title.x + 4, y: title.y + title.height / 2 };
  };
  const drag = async (from, to) => {
    const [a, b] = [await onTitle(from), await onTitle(to)];
    await page.mouse.move(a.x, a.y);
    await page.mouse.down();
    await page.mouse.move(b.x, b.y, { steps: 8 });
    await page.mouse.up();
  };
  // Selection starts with a hold.
  const first = await onTitle(0);
  await page.mouse.move(first.x, first.y);
  await page.mouse.down();
  await page.waitForTimeout(700);
  await page.mouse.up();
  await expect(selected).toHaveCount(1);

  await drag(1, 3);
  await expect(selected).toHaveCount(4);
  expect(await selectedText(page)).toBe('');
  await drag(3, 2);
  await expect(selected).toHaveCount(2);
  await expect(rows.nth(0)).toHaveClass(/album-track-table__row--selected/);
  await expect(rows.nth(1)).toHaveClass(/album-track-table__row--selected/);
  expect(await selectedText(page)).toBe('');

  // With nothing selected a press on text highlights text again.
  await page.evaluate(() => window.controller.clear());
  await dragAcross(page, rows.nth(1), 'Second Harbour');
  expect(await selectedText(page)).toBe('Second Harbour');
  await expect(selected).toHaveCount(0);
});

// The Loose Tracks table: a two-line title cell (title, dimmed credit) beside the File path column.
const LONG_TITLE = 'An Intentionally Long Fixture Harbour Title That Its Own Column Has To Cut Off '.repeat(3).trim();
const looseTracksTable = titles => ({
  showPath: true,
  density: 'default',
  groups: [{ discNumber: 1, tracks: titles.map((title, index) => ({
    path: `loose-${index}.flac`, displayPath: `Fixture Duo\\Fixture Harbour Lights\\0${index + 1} - Fixture Harbour Track ${index + 1}.flac`,
    title, trackNumber: index + 1, duration: '3:00', secondaryArtist: 'Fixture Duo',
  })) }],
});

test('a Loose Tracks row drag starts on the blank space beside the title, and on a title or a path it highlights text', async ({ page }) => {
  await mount(page, { controller: true, tableConfig: looseTracksTable(['First Harbour', 'Second Harbour', 'Third Harbour']) });
  const rows = page.locator('[data-track-row-path]');
  const selected = page.locator('.album-track-table__row--selected');
  const middle = async (index) => { const box = await rows.nth(index).boundingBox(); return box.y + box.height / 2; };
  const drag = async (x) => {
    await page.mouse.move(x, await middle(0));
    await page.mouse.down();
    await page.mouse.move(x, await middle(2), { steps: 8 });
    await page.mouse.up();
  };
  const cell = await rows.nth(0).locator('.album-track-table__title').boundingBox();
  await drag(cell.x + cell.width - 20);
  await expect(selected).toHaveCount(3);
  expect(await selectedText(page)).toBe('');
  await page.evaluate(() => window.controller.clear());

  const filePath = await rows.nth(0).locator('.album-track-table__path').boundingBox();
  await drag(filePath.x + 12);
  await expect(selected).toHaveCount(0);
  expect(await selectedText(page)).toContain('Fixture Harbour Track 2');
});

test('a Loose Tracks row drag starts in the space between a cut-off title and its path', async ({ page }) => {
  await mount(page, { controller: true, tableConfig: looseTracksTable([LONG_TITLE, LONG_TITLE, LONG_TITLE]) });
  const rows = page.locator('[data-track-row-path]');
  const title = rows.nth(0).locator('.album-track-table__title');
  expect(await title.evaluate(element => element.scrollWidth > element.clientWidth)).toBe(true);
  const cell = await title.boundingBox();
  const filePath = await rows.nth(0).locator('.album-track-table__path').boundingBox();
  const x = (cell.x + cell.width + filePath.x) / 2;
  const last = await rows.nth(2).boundingBox();
  // On the title's own line, where its hidden characters would continue.
  await page.mouse.move(x, cell.y + 8);
  await page.mouse.down();
  await page.mouse.move(x, last.y + last.height / 2, { steps: 8 });
  await page.mouse.up();
  await expect(page.locator('.album-track-table__row--selected')).toHaveCount(3);
  expect(await selectedText(page)).toBe('');
});

// A gallery card's title, artist and track count highlight; a click on the title still opens the album, and the
// release of a text drag opens nothing (the library's click owner sits on the document, after the selection guard).
async function mountGalleryCard(page) {
  await page.setViewportSize({ width: 960, height: 720 });
  await page.route(url, (route) => route.fulfill({ contentType: 'text/html; charset=utf-8',
    body: '<!doctype html><html><body style="margin:32px;background:#080d16;color:#f3f6fa;font:14px Arial,sans-serif"><div id="artist-groups"><div class="album-row" id="cards"></div></div></body></html>' }));
  await page.goto(url);
  for (const file of ['runtime/base-layout.css', 'button-component.css', 'runtime/album-artbox-and-gallery-card.css',
    'runtime/non-album-and-player.css', 'gallery-main.css', 'runtime/trigger-anchor.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ content: `function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'); }` });
  for (const file of ['button-component.js', 'runtime/alert-components.js', 'runtime/album-artbox.js',
    'runtime/gallery-main-components.js', 'runtime/gallery-card-component.js', 'runtime/trigger-anchor.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', file) });
  }
  await page.evaluate(() => {
    installPanelSelectionBoundary();
    document.getElementById('cards').innerHTML = buildGalleryCardHtml({
      identity: 'card-0', renderKey: 'card-0', albumKey: 'album-0', albumVersionKey: 'version-0', albumFallback: '{}',
      title: 'Fixture Harbour Lights', artist: 'Fixture Duo', year: '2009', trackCount: 9, lengthDisplay: '41m',
      artboxHtml: '<div class="album-artbox">Cover</div>',
    });
    window.opened = 0;
    document.addEventListener('click', (event) => { if (event.target.closest('[data-open-tracklist="1"]')) window.opened += 1; });
  });
}

test('a gallery card title and metadata highlight, and only a click opens the album', async ({ page }) => {
  await mountGalleryCard(page);
  const card = page.locator('.album-card');
  await dragAcross(page, card.locator('.album-title'), 'Harbour Lights');
  expect(await selectedText(page)).toBe('Harbour Lights');
  await dragAcross(page, card, 'Fixture Duo');
  expect(await selectedText(page)).toBe('Fixture Duo');
  await dragAcross(page, card, '9 tracks');
  expect(await selectedText(page)).toBe('9 tracks');
  expect(await page.evaluate(() => window.opened)).toBe(0);

  await card.locator('.album-title-button').click();
  expect(await page.evaluate(() => window.opened)).toBe(1);
});
