const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner (2026-12-09, Cover Look Up for ДДТ "Ремиксы"): a SmallAlert that expands never moves anything on the page,
// and it opens straight to its final size: it never opens on one line and then unfolds onto a second.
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

// A second host: a SmallAlert in an ordinary text flow between a heading and a paragraph.
async function openTextFlowHost(page, message) {
  await page.setViewportSize({ width: 900, height: 600 });
  await page.setContent(`<!doctype html><html><body style="margin:0;padding:24px;background:#101a29;color:#eef3fa;font:16px system-ui">
    <header id="host-header" style="padding:12px;border-bottom:1px solid #345"><h3 style="margin:0">Library status</h3></header>
    <section id="host-section"><p id="host-before" style="margin:12px 0 4px">Scan result</p>
      <div id="host-feedback"></div>
      <p id="host-after" style="margin:4px 0">Next scan in 5 minutes</p></section></body></html>`);
  await addAlertComponent(page);
  await page.evaluate((text) => {
    document.getElementById('host-feedback').innerHTML = buildSmallAlertHtml({ severity: 'warning', message: text, focusable: true });
  }, message);
}

const HOSTS = {
  'Cover Look Up LOCAL heading': {
    open: openLookupWithLocalAlert,
    alert: '.cover-lookup-local-alert',
    still: ['.cover-lookup-modal-header', '.cover-lookup-modal-title', '.cover-lookup-section-heading',
      '.cover-lookup-section-title', '.cover-lookup-section', '.cover-lookup-gallery', '.cover-lookup-empty',
      '.cover-lookup-results', '.cover-lookup-results .cover-lookup-section-title', '.cover-lookup-modal-body',
      '.cover-lookup-modal-actions'],
  },
  'text flow': {
    open: openTextFlowHost,
    alert: '#host-feedback .small-alert',
    still: ['#host-header', '#host-section', '#host-before', '#host-feedback', '#host-after'],
  },
};

// Every frame from the expand intent until the alert settles: the alert's own box and every listed box.
async function sampleExpansion(page, alertSelector, stillSelectors, expand) {
  await page.evaluate(({ alertSelector, stillSelectors }) => {
    const rect = (node) => { const box = node.getBoundingClientRect(); return [box.x, box.y, box.width, box.height]; };
    const alert = document.querySelector(alertSelector);
    const text = alert.querySelector('.small-alert__text');
    window.__alertFrames = [];
    const sample = () => window.__alertFrames.push({
      alert: rect(alert),
      text: rect(text),
      still: stillSelectors.map((selector) => [selector, ...rect(document.querySelector(selector))]),
    });
    sample();
    const started = performance.now();
    const tick = () => { sample(); if (performance.now() - started < 500) requestAnimationFrame(tick); };
    requestAnimationFrame(tick);
  }, { alertSelector, stillSelectors });
  await expand();
  await page.waitForTimeout(650);
  return page.evaluate(() => window.__alertFrames);
}

for (const [hostName, host] of Object.entries(HOSTS)) {
  for (const lines of [1, 2, 3]) {
    test(`${hostName}: a ${lines}-line SmallAlert overlays the page and opens straight to its final size`, async ({ page }) => {
      await host.open(page, MESSAGES[lines]);
      const alert = page.locator(host.alert);
      const hoverFrames = await sampleExpansion(page, host.alert, host.still, () => alert.hover());
      const settled = hoverFrames.at(-1);
      const lineHeight = await alert.locator('.small-alert__text').evaluate((node) => parseFloat(getComputedStyle(node).lineHeight));
      const textLines = Math.round((settled.text[3] - 12) / lineHeight);
      expect(textLines, `${MESSAGES[lines]} wraps onto ${lines} line(s)`).toBe(lines);
      // The open alert holds its whole text, and nothing more.
      expect(settled.alert[3]).toBeGreaterThanOrEqual(Math.max(30, settled.text[3] + 2) - 0.01);
      expect(settled.alert[3]).toBeLessThanOrEqual(Math.max(30, settled.text[3] + 3));

      for (const [index, frame] of hoverFrames.entries()) {
        // Nothing else on the page moves, on any frame.
        expect(frame.still, `frame ${index}`).toEqual(hoverFrames[0].still);
        // Its text is laid out at its final lines from the first frame: no one-line step before it unfolds.
        expect(frame.text[2], `text width, frame ${index}`).toBeCloseTo(settled.text[2], 1);
        expect(frame.text[3], `text height, frame ${index}`).toBeCloseTo(settled.text[3], 1);
      }
      // The alert itself: collapsed, then at once its final box; the reveal draws it out without resizing it again.
      const heights = [...new Set(hoverFrames.map((frame) => frame.alert[3].toFixed(2)))];
      expect(heights.length, `alert heights ${heights.join(', ')}`).toBeLessThanOrEqual(2);
      expect(Number(heights.at(-1))).toBeCloseTo(settled.alert[3], 1);
      await expect(page).toHaveScreenshot(`${hostName.replaceAll(' ', '-').toLowerCase()}-${lines}-line.png`, {
        clip: await page.evaluate((selector) => {
          const box = document.querySelector(selector).getBoundingClientRect();
          return { x: Math.max(0, box.x - 40), y: Math.max(0, box.y - 40), width: 440, height: 180 };
        }, host.alert),
        animations: 'disabled',
      });

      // Collapsing moves nothing either.
      const leaveFrames = await sampleExpansion(page, host.alert, host.still, () => page.mouse.move(2, 2));
      for (const [index, frame] of leaveFrames.entries()) expect(frame.still, `collapse frame ${index}`).toEqual(hoverFrames[0].still);
      expect(leaveFrames.at(-1).alert[2]).toBeCloseTo(30, 0);
      expect(leaveFrames.at(-1).alert[3]).toBeCloseTo(30, 0);
    });
  }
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

test('an alert whose open box would end on the border of the box that cuts it opens upward, whole', async ({ page }) => {
  await openTextFlowHost(page, MESSAGES[3]);
  const alert = page.locator(HOSTS['text flow'].alert);
  await page.evaluate(() => {
    const cut = document.getElementById('host-feedback');
    Object.assign(cut.style, { boxSizing: 'border-box', width: '320px', border: '4px solid #345', overflow: 'hidden', paddingTop: '120px', height: '400px' });
  });
  await alert.focus();
  const [top, height] = await alert.evaluate((node) => [node.getBoundingClientRect().top, node.getBoundingClientRect().height]);
  await alert.evaluate((node) => node.blur());
  // The cutting box now ends, its border included, exactly where the open alert does.
  await page.evaluate((bottom) => {
    const cut = document.getElementById('host-feedback');
    cut.style.height = `${bottom - cut.getBoundingClientRect().top}px`;
  }, top + height);
  await alert.focus();
  await page.waitForTimeout(300);
  const seen = await alert.evaluate((node) => {
    const box = node.getBoundingClientRect(), cut = document.getElementById('host-feedback');
    const inner = cut.getBoundingClientRect().top + cut.clientTop;
    return { height: box.height, top: box.top >= inner, bottom: box.bottom <= inner + cut.clientHeight };
  });
  expect(seen).toEqual({ height, top: true, bottom: true });
});

test('keyboard focus opens the alert the same way without moving the LOCAL heading or the cards', async ({ page }) => {
  await openLookupWithLocalAlert(page, MESSAGES[2]);
  const host = HOSTS['Cover Look Up LOCAL heading'];
  const frames = await sampleExpansion(page, host.alert, host.still, () => page.locator(host.alert).focus());
  for (const frame of frames) expect(frame.still).toEqual(frames[0].still);
  expect(frames.at(-1).alert[2]).toBeGreaterThan(200);
});
