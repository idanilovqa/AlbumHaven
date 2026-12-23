const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner (sandbox2, 11-29): a pasted image saved as the cover leaves PASTED IMAGES, and a kept pasted image is never
// shown as a broken card. The lookup runs as the app runs it: real modal markup, its gallery and kept-images
// requests, a real click on the pasted card and on Save, and a reopen while that save is still running.
const root = path.resolve(__dirname, '../..');
const origin = 'http://cover-pasted-after-save.test';
const primary = fs.readFileSync(path.join(root, 'music_app/templates/partials/primary-modals.html'), 'utf8');
const modalMarkup = primary
  .slice(primary.indexOf('  <div class="cover-lookup-modal" id="cover-lookup-modal"'), primary.indexOf('<div class="cover-lookup-delete-confirm-modal"'))
  .replace(/{%[^]*?%}|{{[^]*?}}/g, '');
const ALBUM = { album_id: 41, key: 'artist::album', name: 'Album', album_artist: 'Artist', cover_ref: 'cover-ref' };

function pngBytes(seed) {
  // A 64x64 PNG with its own pattern per seed (a flat picture would look like any other flat picture).
  const side = 64;
  const rows = [];
  for (let y = 0; y < side; y += 1) {
    const row = [0];
    for (let x = 0; x < side; x += 1) {
      const wave = Math.round(127 + 127 * Math.sin((x * (seed % 5 + 1) + y * (seed % 3 + 2)) / 6));
      row.push(wave, (x * 4 + seed * 31) % 256, (y * 4 + seed * 57) % 256);
    }
    rows.push(Buffer.from(row));
  }
  const pixel = Buffer.concat(rows);
  const crc = (buffer) => {
    let value = ~0;
    for (const byte of buffer) {
      value ^= byte;
      for (let bit = 0; bit < 8; bit += 1) value = (value >>> 1) ^ (0xedb88320 & -(value & 1));
    }
    return (~value) >>> 0;
  };
  const chunk = (type, data) => {
    const length = Buffer.alloc(4); length.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(type), data]);
    const sum = Buffer.alloc(4); sum.writeUInt32BE(crc(body));
    return Buffer.concat([length, body, sum]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(64, 0); header.writeUInt32BE(64, 4); header[8] = 8; header[9] = 2;
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', header),
    chunk('IDAT', require('node:zlib').deflateSync(pixel)),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

// The kept-images server as it ran: a save deletes its kept image only when the save finishes.
function server({ kept = [], unreadable = [], saveDelayMs = 0 } = {}) {
  const rows = new Map(kept.map((bytes) => [crypto.createHash('sha256').update(bytes).digest('hex'), bytes]));
  unreadable.forEach((id) => rows.set(id, null));
  return {
    rows,
    async install(page) {
      await page.route(`${origin}/utilities/**`, (route) => route.fulfill({ contentType: 'application/json', body: '{"ok":true}' }));
      await page.route(`${origin}/`, (route) => route.fulfill({
        contentType: 'text/html',
        body: `<!doctype html><html data-appearance-mode="dark"><body style="margin:0;background:#101a29">${modalMarkup}</body></html>`,
      }));
      await page.route(`${origin}/cover**`, (route) => route.fulfill({ contentType: 'image/png', body: pngBytes(200) }));
      await page.route(`${origin}/utilities/cover-lookup/gallery`, (route) => route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true, local_inventory_complete: true, local_inventory_available: true,
          local_covers: [{ candidate_cover_ref: 'cover-ref', filename: 'cover.jpg', width: 1, height: 1, is_active: true }],
          other_art: [], task: null, candidate_snapshot: null,
        }),
      }));
      await page.route(`${origin}/utilities/cover-lookup/pasted-images**`, (route) => {
        const url = new URL(route.request().url());
        const json = (status, body) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
        if (route.request().method() === 'GET') {
          const bytes = rows.get(url.pathname.split('/').pop());
          return bytes ? route.fulfill({ contentType: 'image/png', body: bytes }) : json(404, { ok: false });
        }
        if (url.pathname.endsWith('/list')) {
          return json(200, { ok: true, items: [...rows.keys()].map((id) => ({ id, filename: 'image.png', width: 1, height: 1, mime_type: 'image/png' })) });
        }
        if (url.pathname.endsWith('/delete')) {
          const deleted = rows.delete(route.request().postDataJSON().image_id);
          return json(200, { ok: true, deleted });
        }
        return json(200, { ok: true, deleted: false });
      });
      await page.route(`${origin}/utilities/cover-lookup/pasted-image-save`, async (route) => {
        const { pasted_image_id: id } = route.request().postDataJSON();
        await new Promise((resolve) => setTimeout(resolve, saveDelayMs));
        rows.delete(id);
        route.fulfill({ contentType: 'application/json', body: JSON.stringify({
          ok: true, selected_cover_path: 'cover-ref', cover_revision: 'saved', updated_albums: [ALBUM], updated_album: ALBUM,
          notification_action_taken_task_ids: [],
        }) });
      });
    },
  };
}

async function openRealLookup(page, keptServer) {
  await page.setViewportSize({ width: 1280, height: 720 });
  await keptServer.install(page);
  await page.goto(`${origin}/`);
  for (const file of ['runtime/base-layout.css', 'button-component.css', 'runtime/alert-components.css',
    'runtime/cover-lookup-modal.css', 'runtime/cover-lookup-drawer-and-related.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/button-component.js') });
  await page.addScriptTag({ content: `
    function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'); }
    function buildCoverUrl(ref) { return '/cover?path=' + encodeURIComponent(ref); }
    function showToast() {}
    function buildTrackPathSignature(album) { return String(album?.key || ''); }
    function getAlbumPathSignature(album) { return String(album?.key || ''); }
    // Album artwork outside the lookup is not part of this page.
    function getUpdatedAlbumForTrackPaths() { return null; }
    function updateTrackModalIfStillShowingAlbum() {}
    function refreshRenderedAlbumCoverOnly() {}
    function patchVisibleAlbumsByTrackPath() {}
    function getAlbumTrackPaths() {}
    var state = { coverRefreshTokens: {}, coverLookup: { tasks: [], optimisticAlbumCovers: {}, modal: {
      pastedImages: [], manualImageAttachments: [], localCovers: [], otherArt: [], possibleMatches: [], album: null,
    } } };
  ` });
  for (const file of ['view-value-helpers.js', 'alert-components.js', 'modal-and-overlay-helpers.js',
    'cover-lookup-notification-helpers.js', 'cover-lookup-modal-and-drawer.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime', file) });
  }
  page.on('pageerror', (error) => { throw error; });
  await page.evaluate(() => {
    // The app's click handler sends these clicks straight to the lookup's own functions.
    document.addEventListener('click', (event) => {
      const pasted = event.target.closest('[data-select-pasted-cover]');
      if (pasted) selectPastedCoverFromLookup(pasted.getAttribute('data-select-pasted-cover'));
      if (event.target.closest('[data-save-cover-lookup-remote="1"]')) saveCoverFromLookup();
    });
  });
  await reopen(page);
}

async function reopen(page) {
  await page.evaluate(async (album) => { await openCoverLookupModal({ ...album }); }, ALBUM);
}

// Let the kept-images list and its pictures settle.
async function settle(page) {
  await page.waitForTimeout(800);
}

test('a kept pasted image whose picture the server no longer has never shows as a card', async ({ page }) => {
  const keptServer = server({ kept: [pngBytes(1)], unreadable: ['f'.repeat(64)] });
  await openRealLookup(page, keptServer);
  await settle(page);

  const cards = page.locator('[data-select-pasted-cover]');
  await expect(cards).toHaveCount(1);
  await expect(cards.locator('.cover-lookup-art-preview')).not.toHaveClass(/has-load-error/);
  await expect(cards.locator('img.cover-lookup-art-preview-image')).toHaveJSProperty('naturalWidth', 64);
});

test('after saving a kept pasted image as the cover, reopening shows no PASTED card', async ({ page }) => {
  const keptServer = server({ kept: [pngBytes(1)], saveDelayMs: 1500 });
  await openRealLookup(page, keptServer);
  await settle(page);
  await expect(page.locator('[data-select-pasted-cover]')).toHaveCount(1);

  await page.locator('[data-select-pasted-cover]').click();
  await page.locator('[data-save-cover-lookup-remote="1"]').click();
  // Reopened while the save still runs: the server still lists the image it is about to remove.
  await reopen(page);
  await settle(page);
  await expect(page.locator('[data-select-pasted-cover]')).toHaveCount(0);

  await expect.poll(() => keptServer.rows.size).toBe(0);
  await reopen(page);
  await settle(page);
  await expect(page.locator('[data-select-pasted-cover]')).toHaveCount(0);
  await expect(page.locator('.cover-lookup-subsection-title', { hasText: 'PASTED IMAGES' })).toHaveCount(0);
});

test('a kept pasted image that is already one of the album LOCAL images never shows and is forgotten', async ({ page }) => {
  // The album's cover.jpg is the pasted picture (pngBytes(200) is what /cover serves).
  const keptServer = server({ kept: [pngBytes(200), pngBytes(1)] });
  await openRealLookup(page, keptServer);
  await settle(page);

  const cards = page.locator('[data-select-pasted-cover]');
  await expect(cards).toHaveCount(1);
  await expect(cards.locator('img.cover-lookup-art-preview-image')).toHaveAttribute('src', new RegExp(
    crypto.createHash('sha256').update(pngBytes(1)).digest('hex'),
  ));
  await expect.poll(() => keptServer.rows.size).toBe(1);
});
