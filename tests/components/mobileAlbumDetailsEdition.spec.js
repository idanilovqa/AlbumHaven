const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const origin = 'http://mobile-album-edition.test';
const styles = ['button-component.css', 'gallery-main.css', 'runtime/alert-components.css', 'runtime/album-details-components.css',
  'runtime/track-modal-and-lightbox.css', 'mobile-layout.css'];
const LONG_EDITION = '30th Anniversary Super Deluxe Collector Edition Remastered From The Original Tapes';

// The real runtime bundle on a page of its own: its start-up needs the gallery scroller, its later requests get 404s.
async function openPage(page, body) {
  await page.route(`${origin}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(`${origin}/`, (route) => route.fulfill({ contentType: 'text/html', body: `<!doctype html><html><head>
    <style>body{margin:0;--muted:rgb(150, 150, 150);color:rgb(255, 255, 255);background:#000;font-family:sans-serif}</style></head><body>
    <div id="albums-scroll" hidden><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>${body}</body></html>` }));
  await page.goto(`${origin}/`);
  for (const file of styles) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  for (const file of ['button-component.js', 'runtime-bundle.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
}

// The album as an unwritten correction sends it: the tag's title still has the edition, the shown one does not.
async function openAlbum(page, layout, edition, title = 'Quiet Harbour') {
  await openPage(page, `<main class="shell-main-surface" id="shell-main-surface">
      <header class="gallery-bar mobile-page-header" id="mobile-page-header"><button id="mobile-settings-button" hidden></button>
        <button class="mobile-bar-action" id="mobile-back-button">Back</button>
        <div class="gallery-bar__context"><h1 class="gallery-bar__title" id="mobile-page-title"></h1><p class="gallery-bar__summary" id="mobile-page-summary"></p></div>
        <div class="gallery-bar__actions" id="mobile-settings-actions" hidden></div></header>
      <div class="mobile-page-outlet" id="mobile-page-outlet"><section id="track-modal" class="track-modal is-mobile-page"><div class="track-modal-dialog">
        <div class="track-modal-header"></div><div class="track-modal-body"><div id="track-modal-cover" class="track-modal-cover">
          <div class="track-modal-cover-shell" style="width:100px;height:100px;background:#345"></div></div><div id="track-modal-list"></div></div></div></section></div>
    </main><button id="mobile-library-button" hidden></button>`);
  await page.evaluate(({ layout, edition, title }) => {
    document.documentElement.setAttribute('data-album-details-layout', layout);
    const album = { key: 'quiet', name: `${title} (${edition})`, display_title: title, display_edition: edition,
      album_artist: 'Example Band', year: '1994', total_duration_display: '41m 12s', tracks: [] };
    mobilePageState.pages = [mobilePageDescriptor('album', album)];
    syncMobilePageShell();
    syncMobileAlbumComposition(album);
  }, { layout, edition, title });
  // Classic names the album in the page's header, the other layouts beside or under the cover.
  return page.locator(layout === 'classic_bar' ? '#mobile-page-title' : '#mobile-album-identity-title');
}

for (const width of [320, 390]) for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
  test(`mobile ${layout} shows the edition dimmed after the album title at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    const title = await openAlbum(page, layout, 'Deluxe Edition');
    await expect(title).toBeVisible();
    await expect(title).toHaveText('Quiet Harbour (Deluxe Edition)');
    const edition = title.locator('.album-details-header__edition');
    await expect(edition).toHaveText('(Deluxe Edition)');
    await expect(edition).toHaveCSS('color', 'rgb(150, 150, 150)');
    await expect(title).toHaveCSS('color', 'rgb(255, 255, 255)');
    expect(await edition.evaluate((node) => getComputedStyle(node).fontWeight))
      .toBe(await title.evaluate((node) => getComputedStyle(node).fontWeight));
  });

  test(`mobile ${layout} wraps or ends a long edition in an ellipsis at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    const title = await openAlbum(page, layout, LONG_EDITION);
    await expect(title).toHaveText(`Quiet Harbour (${LONG_EDITION})`);
    const box = await title.evaluate((node) => {
      const style = getComputedStyle(node);
      const range = document.createRange(); range.selectNodeContents(node);
      const text = range.getBoundingClientRect(); const own = node.getBoundingClientRect();
      const [name, edition] = ['name', 'edition'].map((part) => node.querySelector(`.album-details-header__${part}`));
      const ends = (part) => part.scrollWidth > part.clientWidth && getComputedStyle(part).textOverflow === 'ellipsis';
      return { wraps: style.whiteSpace === 'normal', cut: node.scrollWidth > node.clientWidth, editionEnds: ends(edition), nameWidth: name.getBoundingClientRect().width,
        editionShare: edition.getBoundingClientRect().width / own.width, lines: Math.round(own.height / parseFloat(style.lineHeight)),
        textRight: text.right, right: own.right, textBottom: text.bottom, bottom: own.bottom, pageCut: document.documentElement.scrollWidth > innerWidth };
    });
    expect(box.pageCut).toBe(false);
    expect(box.right).toBeLessThanOrEqual(width);
    if (layout !== 'classic_bar') {
      // Beside or under the cover the title wraps and nothing is cut.
      expect(box).toMatchObject({ wraps: true, cut: false });
      expect(box.textRight).toBeLessThanOrEqual(box.right + 1);
      expect(box.textBottom).toBeLessThanOrEqual(box.bottom + 1);
    } else {
      // The page's header is one line: the edition ends in an ellipsis and leaves the title its room.
      expect(box).toMatchObject({ wraps: false, cut: false, editionEnds: true, lines: 1 });
      expect(box.editionShare).toBeGreaterThan(0.5);
      expect(box.nameWidth).toBeGreaterThan(40);
    }
  });
}

// Centered cover: where the edition starts, and how many lines it and the title take.
for (const [name, title, edition, expected] of [
  ['starts under a one-line title', 'Quiet Harbour', 'Deluxe Edition', { titleLines: 1, editionLines: 1, sameLine: false }],
  ['takes further lines when it is long', 'Quiet Harbour', LONG_EDITION, { titleLines: 1, editionLines: 3, sameLine: false }],
  ['follows a wrapped title whose last line has room', 'Lanterns Over the Northern Gate and the Sea', 'Deluxe Edition', { titleLines: 2, editionLines: 1, sameLine: true }],
  ['starts under a wrapped title whose last line has no room', 'Lanterns Over the Northern Gate and the Slow Cold Sea', '30th Anniversary Edition', { titleLines: 2, editionLines: 1, sameLine: false }],
]) {
  test(`mobile editorial_canvas edition ${name}`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 720 });
    const heading = await openAlbum(page, 'editorial_canvas', edition, title);
    const box = await heading.evaluate((node) => {
      const rects = (part) => { const range = document.createRange(); range.selectNodeContents(node.querySelector(`.album-details-header__${part}`)); return [...range.getClientRects()]; };
      const [title, edition] = [rects('name'), rects('edition')]; const page = node.getBoundingClientRect();
      const tops = (list) => new Set(list.map((rect) => Math.round(rect.top))).size;
      const line = edition.at(-1);
      return { titleLines: tops(title), editionLines: tops(edition), sameLine: Math.abs(edition[0].top - title.at(-1).top) < 2,
        below: edition[0].top >= title.at(-1).top - 1, centred: Math.abs((line.left + line.right) / 2 - (page.left + page.right) / 2), cut: node.scrollWidth > node.clientWidth };
    });
    expect(box).toMatchObject({ ...expected, below: true, cut: false });
    if (!expected.sameLine) expect(box.centred).toBeLessThan(2);
  });
}

test('a phone list row shortens a long title before its edition', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 });
  await openPage(page, '<main id="list"></main>');
  await page.evaluate(() => {
    document.getElementById('list').innerHTML = buildGalleryCardHtml({ identity: 'c', renderKey: 'c', albumKey: 'a', albumVersionKey: 'v', albumFallback: '{}',
      title: 'Lanterns Over the Northern Gate and the Slow Cold Sea', edition: 'Deluxe Edition', artist: 'Example Band', year: '1994', trackCount: 9,
      lengthDisplay: '36m 12s', displayMode: 'list', artboxHtml: '' });
  });
  const [name, edition] = [page.locator('.gallery-card__title-name'), page.locator('.gallery-card__edition')];
  await expect(edition).toHaveText('(Deluxe Edition)');
  const cut = (locator) => locator.evaluate((node) => node.scrollWidth > node.clientWidth);
  expect(await cut(name)).toBe(true);
  expect(await cut(edition)).toBe(false);
  const [left, right] = [await name.boundingBox(), await edition.boundingBox()];
  expect(Math.abs(left.y - right.y)).toBeLessThan(2);
  expect(right.x + right.width).toBeLessThanOrEqual(390);
});
