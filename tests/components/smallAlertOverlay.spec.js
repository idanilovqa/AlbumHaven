const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');

// Owner (2026-12-09, Cover Look Up for ДДТ "Ремиксы"), in the real Cover Art Look Up Gallery.
const root = path.resolve(__dirname, '../..');
const origin = 'http://small-alert-overlay.test';
const primary = fs.readFileSync(path.join(root, 'music_app/templates/partials/primary-modals.html'), 'utf8');
const lookupMarkup = primary
  .slice(primary.indexOf('  <div class="cover-lookup-modal" id="cover-lookup-modal"'), primary.indexOf('<div class="cover-lookup-delete-confirm-modal"'))
  .replace(/{%[^]*?%}|{{[^]*?}}/g, '');
const MESSAGES = {
  1: 'Album list is out of date',
  2: 'Album identity does not match the resolved track inventory',
  3: 'Some of these covers could not be listed because a folder is busy right now; the list refreshes on its own in a moment.',
};

async function addAlertComponent(page) {
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/alert-components.css') });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/alert-components.js') });
}

// The real Cover Art Look Up Gallery, opened the app's way, with its gallery request failing the way the owner saw.
async function openLookupWithLocalAlert(page, message) {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.route(`${origin}/utilities/**`, (route) => route.fulfill({ contentType: 'application/json', body: '{"ok":true,"items":[]}' }));
  await page.route(`${origin}/`, (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html data-appearance-mode="dark"><body style="margin:0;background:#101a29">${lookupMarkup}</body></html>`,
  }));
  await page.route(`${origin}/utilities/cover-lookup/gallery`, (route) => route.fulfill({
    status: 409, contentType: 'application/json', body: JSON.stringify({ ok: false, error: message }),
  }));
  await page.goto(`${origin}/`);
  for (const file of ['runtime/base-layout.css', 'button-component.css', 'runtime/cover-lookup-modal.css',
    'runtime/cover-lookup-drawer-and-related.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/button-component.js') });
  await page.addScriptTag({ content: `
    function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'); }
    function buildCoverUrl(ref) { return '/cover?path=' + encodeURIComponent(ref); }
    function showToast() {}
    function buildTrackPathSignature(album) { return String(album?.key || ''); }
    function getAlbumPathSignature(album) { return String(album?.key || ''); }
    var state = { coverRefreshTokens: {}, coverLookup: { tasks: [], optimisticAlbumCovers: {}, modal: {
      pastedImages: [], manualImageAttachments: [], localCovers: [], otherArt: [], possibleMatches: [], album: null,
    } } };
  ` });
  await addAlertComponent(page);
  for (const file of ['modal-and-overlay-helpers.js', 'cover-lookup-notification-helpers.js', 'cover-lookup-modal-and-drawer.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime', file) });
  }
  await page.evaluate(async () => {
    console.error = () => {};
    await openCoverLookupModal({ album_id: 41, key: 'ддт::ремиксы', name: 'Ремиксы на песни ДДТ', album_artist: 'ДДТ', year: 2001 });
  });
  await expect(page.locator('.cover-lookup-local-alert')).toHaveAttribute('aria-label', message);
}

// Owner (2026-12-09): "Why so much empty space under the modal header before LOCAL section? it does not match other
// pages." The album lookup's first section starts the dialog's 16px rhythm below the header divider, exactly as the
// same dialog's Custom Collection page does and as the header's own content sits below the dialog's top edge.
test('LOCAL starts as far below the header divider as the Custom Collection page of the same dialog', async ({ page }) => {
  await openLookupWithLocalAlert(page, MESSAGES[2]);
  const gapBelowDivider = () => page.evaluate(() => {
    const header = document.querySelector('.cover-lookup-modal-header').getBoundingClientRect();
    const first = document.querySelector('#cover-lookup-modal-body > *').getBoundingClientRect();
    return first.top - header.bottom;
  });
  const albumGap = await gapBelowDivider();
  // LOCAL itself sits right there: its heading is only as tall as its title or the collapsed alert beside it.
  const heading = await page.evaluate(() => {
    const header = document.querySelector('.cover-lookup-modal-header').getBoundingClientRect();
    const box = document.querySelector('.cover-lookup-section-heading').getBoundingClientRect();
    const title = document.querySelector('.cover-lookup-section-title').getBoundingClientRect();
    return { top: box.top - header.bottom, height: box.height, titleTop: title.top - header.bottom, titleHeight: title.height };
  });
  expect(heading.top).toBeCloseTo(16, 1);
  expect(heading.height).toBeCloseTo(Math.max(30, heading.titleHeight), 1);
  expect(heading.titleTop).toBeCloseTo(16 + (heading.height - heading.titleHeight) / 2, 1);
  const headerInset = await page.evaluate(() => {
    const dialog = document.querySelector('.cover-lookup-modal-dialog').getBoundingClientRect();
    const title = document.querySelector('.cover-lookup-modal-header > div').getBoundingClientRect();
    return title.top - dialog.top - 1;
  });
  await page.evaluate(() => { state.coverLookup.modal.collectionName = 'Night drives'; renderCoverLookupModal(); });
  const collectionGap = await gapBelowDivider();
  expect(albumGap).toBeCloseTo(collectionGap, 1);
  expect(albumGap).toBeCloseTo(16, 1);
  expect(headerInset).toBeCloseTo(16, 1);
});
