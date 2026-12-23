const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner (sandbox2, 11-28): in the real lookup, extracting a picture the lookup already shows — a PASTED IMAGES
// card or a LOCAL image — must add no card and must scroll to that card with the green glow. The lookup is opened
// the way the app opens it (gallery request, kept pasted images request), with the paste and the Extract click
// going through the app's own handlers.
const root = path.resolve(__dirname, '../..');
const origin = 'http://cover-paste-real.test';
const primary = fs.readFileSync(path.join(root, 'music_app/templates/partials/primary-modals.html'), 'utf8');
const modalMarkup = primary
  .slice(primary.indexOf('  <div class="cover-lookup-modal" id="cover-lookup-modal"'), primary.indexOf('<div class="cover-lookup-delete-confirm-modal"'))
  .replace(/{%[^]*?%}|{{[^]*?}}/g, '');

async function openRealLookup(page, { keptImages }) {
  await page.setViewportSize({ width: 1280, height: 720 });
  // Routes match last-registered first: the catch-all for other lookup requests goes in first.
  await page.route(`${origin}/utilities/**`, (route) => route.fulfill({ contentType: 'application/json', body: '{"ok":true}' }));
  await page.route(`${origin}/`, (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html data-appearance-mode="dark"><body style="margin:0;background:#101a29">${modalMarkup}</body></html>`,
  }));
  // The album's one local cover is a detailed 3000 px picture; /cover serves its smoothly resized 480 px JPEG
  // preview, as the app's Pillow resize does.
  await page.route(`${origin}/cover**`, async (route) => {
    const jpeg = await page.evaluate(() => resizedPicture(paintPicture('detail', 3000), 480).toDataURL('image/jpeg', 0.85));
    route.fulfill({ contentType: 'image/jpeg', body: Buffer.from(jpeg.split(',')[1], 'base64') });
  });
  await page.route(`${origin}/utilities/cover-lookup/gallery`, (route) => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify({
      ok: true, local_inventory_complete: true, local_inventory_available: true,
      local_covers: [{ candidate_cover_ref: 'x-ref', filename: 'cover.jpg', width: 480, height: 480, is_active: true }],
      other_art: [], task: null, candidate_snapshot: null,
    }),
  }));
  await page.route(`${origin}/utilities/cover-lookup/pasted-images**`, keptImages.handle);
  await page.goto(`${origin}/`);
  for (const file of ['runtime/base-layout.css', 'button-component.css', 'runtime/alert-components.css',
    'runtime/cover-lookup-modal.css', 'runtime/cover-lookup-drawer-and-related.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/button-component.js') });
  await page.addScriptTag({ content: `
    function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'); }
    function paintPicture(kind, size) {
      const canvas = document.createElement('canvas');
      canvas.width = size; canvas.height = size;
      const g = canvas.getContext('2d');
      if (kind === 'detail' || kind === 'other-detail') {
        // A real cover's fine detail (lettering, texture): many thin strokes from a fixed seed.
        let seed = kind === 'detail' ? 7 : 11;
        const random = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
        g.fillStyle = '#20304a'; g.fillRect(0, 0, size, size);
        for (let line = 0; line < 900; line += 1) {
          g.strokeStyle = 'hsl(' + Math.floor(random() * 360) + ', 70%, ' + Math.floor(30 + random() * 60) + '%)';
          g.lineWidth = Math.max(1, size / 900);
          g.beginPath(); g.moveTo(random() * size, random() * size); g.lineTo(random() * size, random() * size); g.stroke();
        }
        return canvas;
      }
      const gradient = g.createLinearGradient(0, 0, size, size);
      gradient.addColorStop(0, kind === 'x' ? '#1d3557' : '#e9c46a');
      gradient.addColorStop(1, kind === 'x' ? '#e63946' : '#264653');
      g.fillStyle = gradient; g.fillRect(0, 0, size, size);
      g.fillStyle = kind === 'x' ? '#f1faee' : '#2a9d8f';
      g.beginPath(); g.arc(size * (kind === 'x' ? 0.35 : 0.65), size * 0.4, size * 0.22, 0, Math.PI * 2); g.fill();
      g.fillRect(size * 0.1, size * (kind === 'x' ? 0.75 : 0.15), size * 0.8, size * 0.08);
      return canvas;
    }
    function resizedPicture(picture, side) {
      let source = picture;
      while (source.width > side * 2) {
        const half = document.createElement('canvas');
        half.width = half.height = Math.round(source.width / 2);
        const g = half.getContext('2d'); g.imageSmoothingQuality = 'high'; g.drawImage(source, 0, 0, half.width, half.height);
        source = half;
      }
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = side;
      const g = canvas.getContext('2d'); g.imageSmoothingQuality = 'high'; g.drawImage(source, 0, 0, side, side);
      return canvas;
    }
    function buildCoverUrl(ref) { return '/cover?path=' + encodeURIComponent(ref); }
    function showToast() {}
    function buildTrackPathSignature(album) { return String(album?.key || ''); }
    function getAlbumPathSignature(album) { return String(album?.key || ''); }
    var state = { coverRefreshTokens: {}, coverLookup: { tasks: [], optimisticAlbumCovers: {}, modal: {
      pastedImages: [], manualImageAttachments: [], localCovers: [], otherArt: [], possibleMatches: [], album: null,
    } } };
  ` });
  for (const file of ['alert-components.js', 'modal-and-overlay-helpers.js', 'cover-lookup-notification-helpers.js',
    'cover-lookup-modal-and-drawer.js', 'bootstrap-utility-event-handlers.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime', file) });
  }
  await page.evaluate(async () => {
    // The app's click handler sends Extract straight to addRemoteCoverLinksFromLookup.
    document.addEventListener('click', (event) => {
      if (event.target.closest('[data-add-cover-lookup-remote="1"]')) addRemoteCoverLinksFromLookup();
    });
    document.addEventListener('paste', (event) => handleUtilityBootstrapPaste(event));
    await openCoverLookupModal({ album_id: 41, key: 'artist::album', name: 'Album', album_artist: 'Artist', cover_ref: 'x-ref' });
    await Promise.all([...document.querySelectorAll('#cover-lookup-modal img.cover-lookup-art-preview-image')]
      .map((image) => image.decode().catch(() => {})));
  });
  await expect(page.locator('[data-select-local-cover="x-ref"] img.cover-lookup-art-preview-image'))
    .toHaveJSProperty('complete', true);
}

// The kept-pasted-images API: working with full privileges, or failing as sandbox2 did while its app role could
// not delete (every list and keep answered 500).
function keptImagesServer(working) {
  const kept = [];
  return {
    kept,
    handle: (route) => {
      const request = route.request();
      const json = (status, body) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
      if (!working) return json(500, { ok: false, error: 'permission denied for table cover_lookup_pasted_images' });
      const url = new URL(request.url());
      if (url.pathname.endsWith('/list')) return json(200, { ok: true, items: [] });
      const [, data] = /^data:[^;]+;base64,(.+)$/.exec(request.postDataJSON().data_url);
      const id = crypto.createHash('sha256').update(Buffer.from(data, 'base64')).digest('hex');
      if (!kept.includes(id)) kept.push(id);
      return json(200, { ok: true, item: { id }, evicted_ids: [] });
    },
  };
}

// A real paste into the Extract box, then a real click on Extract.
async function pasteAndExtract(page, kind, size) {
  await page.evaluate(async ({ kind, size }) => {
    const blob = await new Promise((resolve) => paintPicture(kind, size).toBlob(resolve, 'image/png'));
    const data = new DataTransfer();
    data.items.add(new File([blob], `${kind}.png`, { type: 'image/png' }));
    const zone = document.querySelector('[data-cover-lookup-drop-zone="1"]');
    zone.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
  }, { kind, size });
  await expect(page.locator('[data-cover-lookup-pending-attachment]')).toHaveCount(1);
  await page.locator('[data-add-cover-lookup-remote="1"]').click();
  await expect(page.locator('[data-cover-lookup-pending-attachment]')).toHaveCount(0);
}

function cardInsideBody(page, selector) {
  return page.evaluate((cardSelector) => {
    const body = document.getElementById('cover-lookup-modal-body').getBoundingClientRect();
    const card = document.querySelector(cardSelector).getBoundingClientRect();
    return card.top >= body.top - 0.5 && card.bottom <= body.bottom + 0.5;
  }, selector);
}

async function scrollToExtract(page) {
  await page.locator('#cover-lookup-modal-body').evaluate((body) => { body.scrollTop = body.scrollHeight; });
}

async function expectRevealedAndGlowing(page, selector) {
  const card = page.locator(selector);
  await expect(card).toHaveClass(/is-suggested/);
  await expect.poll(() => cardInsideBody(page, selector)).toBe(true);
  await page.waitForTimeout(600);
  expect(await cardInsideBody(page, selector)).toBe(true);
  await expect(card).toHaveClass(/is-suggested/);
}

for (const [server, working] of [['a failing', false], ['a working', true]]) {
  test(`extracting the same picture again in the real lookup keeps one PASTED card, scrolled to and glowing, with ${server} kept-images server`, async ({ page }) => {
    const keptImages = keptImagesServer(working);
    await openRealLookup(page, { keptImages });
    await page.addStyleTag({ content: '#cover-lookup-modal-body { max-height: 320px; overflow-y: auto; }' });
    await pasteAndExtract(page, 'other-detail', 3000);
    await expect(page.locator('[data-select-pasted-cover]')).toHaveCount(1);
    await page.locator('[data-select-pasted-cover] img.cover-lookup-art-preview-image').evaluate((image) => image.decode());
    await scrollToExtract(page);

    await pasteAndExtract(page, 'other-detail', 3000);

    await page.waitForTimeout(600);
    await expect(page.locator('[data-select-pasted-cover]')).toHaveCount(1);
    await expectRevealedAndGlowing(page, '[data-select-pasted-cover]');
    expect(keptImages.kept).toHaveLength(working ? 1 : 0);
  });

  test(`extracting a copy of a LOCAL image in the real lookup adds no card and glows on the LOCAL card, with ${server} kept-images server`, async ({ page }) => {
    const keptImages = keptImagesServer(working);
    await openRealLookup(page, { keptImages });
    await page.addStyleTag({ content: '#cover-lookup-modal-body { max-height: 320px; overflow-y: auto; }' });
    await scrollToExtract(page);

    await pasteAndExtract(page, 'detail', 3000);

    await page.waitForTimeout(600);
    await expect(page.locator('[data-select-pasted-cover]')).toHaveCount(0);
    await expectRevealedAndGlowing(page, '[data-select-local-cover="x-ref"]');
    expect(keptImages.kept).toHaveLength(0);
  });
}

test('a pasted image the server cannot keep stays on screen and says it will not be kept', async ({ page }) => {
  await openRealLookup(page, { keptImages: keptImagesServer(false) });
  await pasteAndExtract(page, 'other-detail', 3000);
  await expect(page.locator('[data-select-pasted-cover]')).toHaveCount(1);
  const status = page.locator('.cover-lookup-manual-status');
  await expect(status).toHaveText("This pasted image couldn't be kept for later openings.");
  await expect(status).toHaveAttribute('role', 'alert');
});
