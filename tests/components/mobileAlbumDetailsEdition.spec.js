const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const origin = 'http://mobile-album-edition.test';
const styles = ['button-component.css', 'gallery-main.css', 'runtime/alert-components.css', 'runtime/album-details-components.css',
  'runtime/track-modal-and-lightbox.css', 'mobile-layout.css'];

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
        <div class="track-modal-header"></div><div class="track-modal-tabs" id="track-modal-tabs" hidden></div><div class="track-modal-body"><div id="track-modal-cover" class="track-modal-cover">
          <div class="track-modal-cover-shell" style="width:100px;height:100px;background:#345"></div></div><div id="track-modal-list"></div></div></div></section></div>
    </main><button id="mobile-library-button" hidden></button>`);
  await page.evaluate(({ layout, edition, title }) => {
    document.documentElement.setAttribute('data-album-details-layout', layout);
    const album = { key: 'quiet', name: `${title} (${edition})`, display_title: title, display_edition: edition,
      album_artist: 'Example Band', year: '1994', total_duration_display: '41m 12s', tracks: [] };
    mobilePageState.pages = [mobilePageDescriptor('album', album)];
    syncMobilePageShell();
    syncMobileAlbumComposition(album);
    state.modalReleases = [album];
    state.modalReleaseIndex = 0;
    renderTrackModalTabs({ tabs: document.getElementById('track-modal-tabs') });
  }, { layout, edition, title });
  // Classic names the album in the page's header, the other layouts beside or under the cover.
  return page.locator(layout === 'classic_bar' ? '#mobile-page-title' : '#mobile-album-identity-title');
}

// The edition is named by the album's tab, so the title never names it again.
for (const width of [320, 390]) for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
  test(`mobile ${layout} names the album without its edition, and its one tab names the edition, at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    const title = await openAlbum(page, layout, 'Deluxe Edition');
    await expect(title).toBeVisible();
    await expect(title).toHaveText('Quiet Harbour');
    await expect(page.locator('#mobile-page-header, .mobile-album-identity').filter({ hasText: 'Deluxe' })).toHaveCount(0);
    const tabs = page.locator('#track-modal-tabs [role="tab"]');
    await expect(tabs).toHaveText(['Deluxe Edition - 1994']);
    await expect(tabs).toBeVisible();
    await expect(tabs).toHaveAttribute('aria-selected', 'true');
    const box = await tabs.evaluate((tab) => {
      const own = tab.getBoundingClientRect(); const list = tab.parentElement;
      return { left: own.left, right: own.right, sideways: list.scrollWidth - list.clientWidth, pageCut: document.documentElement.scrollWidth > innerWidth };
    });
    expect(box.left, 'the tab starts inside the screen').toBeGreaterThanOrEqual(0);
    expect(box.right, 'the tab ends inside the screen').toBeLessThanOrEqual(width);
    expect(box.sideways, 'nothing of the tab is reached only by scrolling sideways').toBeLessThanOrEqual(0);
    expect(box.pageCut).toBe(false);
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
