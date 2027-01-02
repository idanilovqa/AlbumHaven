const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

// Album Details of an album from New releases, drawn by the page's own builders in the chosen layout.
async function openStoreAlbum(page, { width, layout, title = 'Neverland II', added = false, answer = { ok: true, added: true, can_remove: true } }) {
  await page.setViewportSize({ width, height: 640 });
  await page.route('http://shelf.test/**', route => (route.request().url().includes('/home/releases/')
    ? route.fulfill(!answer ? { status: 500, body: '' } : { json: route.request().method() === 'DELETE' ? { ok: true, added: false } : answer })
    : route.fulfill({ contentType: 'text/html', body: `<!doctype html><html><body style="margin:0;background:#111d2c"><main class="shell-main-surface">
      <header id="mobile-page-header" class="gallery-bar mobile-page-header" data-gallery-bar-layout="mobile-primary"><div class="gallery-bar__context"><h1 class="gallery-bar__title" id="mobile-page-title"></h1></div></header>
      <section id="track-modal"><div class="track-modal-dialog"><div class="track-modal-header"></div><div class="track-modal-body"><div id="track-modal-cover" class="track-modal-cover"><div class="track-modal-cover-shell" style="width:120px;height:120px"></div></div></div></div></section></main></body></html>` })));
  await page.goto('http://shelf.test/');
  await page.addStyleTag({ content: ':root { --text: #edf4fb; --muted: #9aa7b6; --border: #2b3c50; } body { color: var(--text); font-family: sans-serif; } button { font: inherit; }' });
  for (const file of ['button-component.css', 'gallery-main.css', 'runtime/album-details-components.css', 'runtime/track-modal-and-lightbox.css', 'mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  }
  await page.addScriptTag({ content: `function escapeHtml(v){return String(v ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
    function usesMobilePageLayout(){return innerWidth <= 900;} function albumDisplayArtist(a){return a.album_artist;} function showToast(m){window.toast = m;}
    function refreshGalleryAfterReleaseChange(){}
    window.AlbumHavenCapabilities = { allows: () => true };` });
  for (const file of ['button-component.js', 'runtime/gallery-main-components.js', 'runtime/album-details-components.js', 'runtime/home-releases.js', 'runtime/mobile-navigation.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  }
  await page.evaluate(({ layout, title, added }) => {
    window.refreshGalleryAfterReleaseChange = () => {};
    document.documentElement.setAttribute('data-album-details-layout', layout);
    const album = { key: 'home-release:7', name: title, album_artist: 'Ulver', year: '2027' };
    homeReleasesState.inLibrary.set(7, added);
    window.drawHeader = (withShelf) => {
      document.querySelector('.track-modal-header').innerHTML = buildAlbumDetailsHeaderHtml({
        layout, artist: album.album_artist, album: album.name, year: album.year,
        afterTitleHtml: withShelf ? homeReleaseShelfHtml(album.key) : '', actionsHtml: buildAlbumDetailsHeaderActionsHtml({ remoteRelease: true }),
      });
    };
    if (usesMobilePageLayout()) {
      document.getElementById('track-modal').classList.add('is-mobile-page');
      renderMobilePageTitle({ kind: 'album', albumKey: album.key, title });
      document.getElementById('mobile-page-header').hidden = layout !== 'classic_bar';
      syncMobileAlbumComposition(album);
    } else window.drawHeader(true);
    addEventListener('click', handleHomeReleasesClick, true);
  }, { layout, title, added });
}
const shelf = page => page.locator('.ui-shelf:visible');
const nameBox = page => page.evaluate(() => {
  const name = [...document.querySelectorAll('.album-details-header__primary, [data-gallery-context-name]')].find(node => node.getClientRects().length);
  const range = document.createRange();
  range.selectNodeContents(name);
  const text = range.getBoundingClientRect(), box = name.getBoundingClientRect();
  return { right: Math.min(text.right, box.right), top: box.top, bottom: box.bottom };
});

for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
  test(`the ${layout} album window has Add to Library right after the name, in a header no taller than before`, async ({ page }) => {
    await openStoreAlbum(page, { width: 1280, layout });
    const header = page.locator('.track-modal-header');
    const withShelf = (await header.boundingBox()).height;
    const [button, name, close] = [await shelf(page).boundingBox(), await nameBox(page), await page.locator('#track-modal-close').boundingBox()];
    expect(button.x - name.right).toBeGreaterThanOrEqual(6);
    expect(button.x - name.right).toBeLessThanOrEqual(16);
    expect(Math.abs((button.y + button.height / 2) - (name.top + name.bottom) / 2)).toBeLessThanOrEqual(2);
    expect(button.height).toBeLessThanOrEqual(close.height);
    await page.evaluate(() => window.drawHeader(false));
    expect((await header.boundingBox()).height).toBe(withShelf);
  });
}

test('a long name ends in an ellipsis before the shelf, which stays whole beside Close', async ({ page }) => {
  await openStoreAlbum(page, { width: 1000, layout: 'classic_bar', title: 'A very long album name '.repeat(12) });
  const button = await shelf(page).boundingBox();
  expect(button.width).toBe(36);
  expect((await nameBox(page)).right).toBeLessThan(button.x);
  expect(button.x + button.width).toBeLessThan((await page.locator('#track-modal-close').boundingBox()).x);
});

for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
  test(`the phone's ${layout} album page has one shelf, beside the album's name`, async ({ page }) => {
    await openStoreAlbum(page, { width: 390, layout });
    await expect(shelf(page)).toHaveCount(1);
    const [button, name] = [await shelf(page).boundingBox(), await nameBox(page)];
    expect(button.x - name.right).toBeGreaterThanOrEqual(6);
    expect(button.x - name.right).toBeLessThanOrEqual(16);
    expect(Math.abs((button.y + button.height / 2) - (name.top + name.bottom) / 2)).toBeLessThanOrEqual(3);
    // Drawn whole and in its own colours in every header.
    expect((await shelf(page).locator('svg').boundingBox()).width).toBe(36);
    await expect(shelf(page).locator('svg')).toHaveCSS('stroke', 'none');
  });
}

test('pressing the shelf adds the album and puts it in its place, a second press takes it out; a refusal takes it out again', async ({ page }) => {
  await openStoreAlbum(page, { width: 1280, layout: 'classic_bar' });
  // Only the drawing answers the pointer: no box behind it.
  await page.getByRole('button', { name: 'Add to Library' }).hover();
  await expect(page.locator('.ui-shelf')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  await page.getByRole('button', { name: 'Add to Library' }).click();
  await expect(page.locator('.ui-shelf')).toHaveClass(/is-in/);
  await expect(page.locator('.ui-shelf')).toHaveAttribute('title', 'In your library. Remove');
  // The record goes in at the press; the message follows the server's answer.
  await expect.poll(() => page.evaluate(() => window.toast)).toBe('Added to your library.');
  await page.evaluate(() => window.drawHeader(true));
  await expect(page.getByRole('button', { name: 'Add to Library' })).toHaveCount(0);
  // Owner 2027-01-01: the record on the shelf is the way to take the album out again.
  await page.getByRole('button', { name: 'In your library. Remove' }).click();
  await expect(page.locator('.ui-shelf')).not.toHaveClass(/is-in/);
  await expect(page.getByRole('button', { name: 'Add to Library' })).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.toast)).toMatch(/^Removed from your /);

  await openStoreAlbum(page, { width: 1280, layout: 'classic_bar', answer: null });
  await page.getByRole('button', { name: 'Add to Library' }).click();
  await expect.poll(() => page.evaluate(() => window.toast)).toBe('Unable to add this release.');
  await expect(page.locator('.ui-shelf')).not.toHaveClass(/is-in/);
});
