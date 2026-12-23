const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const IPAD_USER_AGENT = 'Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1';

// Owner decision (2026-11-28): Edit Tags and the folder button are hidden in the phone layout only (900 px and
// narrower, live with the window). A desktop or wide-tablet window always shows them, whatever device profile
// the page classified at load. (The server capability policy still decides whether a client may edit at all.)
async function renderAlbumDetailsHeader(page) {
  await page.setContent(`<meta name="viewport" content="width=device-width, initial-scale=1"><style>body{margin:0}</style>
    <script id="client-layout-preferences-bootstrap" type="application/json">{"account_id":1,"profiles":{}}</script>
    <section id="track-modal" class="track-modal"><div class="track-modal-dialog"><div class="track-modal-header"></div></div></section>`);
  for (const file of ['runtime/album-details-components.css', 'runtime/track-modal-and-lightbox.css', 'mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  }
  await page.addScriptTag({ content: 'function escapeHtml(v){return String(v || "");}' });
  // The real load-time classification sets html[data-client-profile].
  await page.addScriptTag({ path: path.join(staticRoot, 'js', 'client-device-preferences.js') });
  for (const file of ['button-component.js', 'runtime/gallery-main-components.js', 'runtime/album-details-components.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  }
  await page.evaluate(() => {
    document.querySelector('.track-modal-header').innerHTML = buildAlbumDetailsHeaderHtml({
      layout: 'classic_bar', album: 'Testimony', artist: 'Neal Morse', releaseType: 'ALBUM',
      actionsHtml: buildAlbumDetailsHeaderActionsHtml({}),
    });
    window.editTagsClicks = 0;
    document.addEventListener('click', (event) => {
      if (event.target.closest('[data-open-track-modal-editor="1"]')) window.editTagsClicks += 1;
    });
  });
}

async function expectEditTagsUsable(page) {
  const editTags = page.locator('#track-modal-edit-tags');
  await expect(editTags).toBeVisible();
  await expect(editTags).toBeInViewport({ ratio: 1 });
  await expect(page.locator('#track-modal-folder')).toBeVisible();
  await editTags.click();
  await expect.poll(() => page.evaluate(() => window.editTagsClicks)).toBe(1);
}

test('a desktop window shows and opens Edit Tags on Album Details', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await renderAlbumDetailsHeader(page);
  await expect(page.locator('html')).toHaveAttribute('data-client-profile', 'web_desktop');
  await expectEditTagsUsable(page);
});

test('a page loaded at 800 px hides Edit Tags, and widening it to 1440 px shows and opens it', async ({ page }) => {
  await page.setViewportSize({ width: 800, height: 900 });
  await renderAlbumDetailsHeader(page);
  await expect(page.locator('#track-modal-edit-tags')).toBeHidden();
  await expect(page.locator('#track-modal-folder')).toBeHidden();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expectEditTagsUsable(page);
});

test.describe('touch tablet and phone', () => {
  test.use({ hasTouch: true, isMobile: true, userAgent: IPAD_USER_AGENT });

  test('the phone-layout rule leaves Edit Tags shown and usable in a wide touch tablet window', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await renderAlbumDetailsHeader(page);
    await expect(page.locator('html')).toHaveAttribute('data-client-profile', 'mobile');
    await expectEditTagsUsable(page);
  });

  test('the phone layout hides Edit Tags and the folder button', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await renderAlbumDetailsHeader(page);
    await expect(page.locator('#track-modal-close')).toBeVisible();
    await expect(page.locator('#track-modal-edit-tags')).toBeHidden();
    await expect(page.locator('#track-modal-folder')).toBeHidden();
  });
});
