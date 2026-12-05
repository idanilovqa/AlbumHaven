const path = require('node:path');
const { test, expect } = require('@playwright/test');

// Owner report 2026-12-05: an album's first artbox holds a saved ordered selection of three covers and its second
// artbox holds one more image. Each artbox's Cover Look Up lists every image; the first artbox shows its saved
// covers numbered 1-3 and greys the rest only because three are selected; the second artbox greys only the first
// artbox's images. An image stored in both artboxes (a migration remnant) is each artbox's own selection.
const root = path.join(__dirname, '..', '..');
const pixel = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=';
const LOCAL = ['cover.jpg', 'cover-existing-1.jpg', 'Covers/Front.jpg', 'Covers/CD.jpg'];
const OTHER_ART = ['Covers/Booklet-2.jpg', 'Covers/Booklet-3.jpg', 'Covers/Booklet.jpg'];
const SAVED = ['cover.jpg', 'cover-existing-1.jpg', 'Covers/Booklet-2.jpg'];

async function openLookup(page, { artboxSlot, secondArtbox }) {
  await page.setContent(`<!doctype html><html><body style="margin:0">
    <section id="cover-lookup-modal"><div id="cover-lookup-modal-body" style="width:460px"></div></section>
  </body></html>`);
  for (const file of ['runtime/base-layout.css', 'runtime/cover-lookup-modal.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ content: `
    var state = { modalReleases: [], modalReleaseIndex: 0, coverLookup: { tasks: [], modal: {} } };
    function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'); }
  ` });
  for (const file of ['cover-lookup-modal-and-drawer.js', 'album-artbox.js', 'album-additional-artbox.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime', file) });
  }
  await page.evaluate(({ artboxSlot, secondArtbox, local, otherArt, saved, pixel }) => {
    const ref = (name) => `ref:${name}`;
    const album = {
      key: 'synthetic-artist::synthetic-album', album_id: 7, cover_ref: ref('cover.jpg'),
      selected_covers_loaded: true, selected_covers_revision: 1,
      selected_covers: saved.map((name, index) => ({ selection_id: `s${index + 1}`, kind: 'local', candidate_cover_ref: ref(name) })),
      additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: ref(secondArtbox) }],
    };
    state.modalReleases = [album];
    Object.assign(state.coverLookup.modal, {
      album, artboxSlot, artboxCleared: false, selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
      activeLocalSelectionRef: artboxSlot ? ref(secondArtbox) : '', localInventoryLoaded: true,
    });
    seedOrderedCoverSelectionFromAlbum(album);
    const card = (name, square) => buildCoverLookupCard({
      candidate_cover_ref: ref(name), relative_path: name, filename: name, preview_url: pixel,
      width: square ? 1000 : 1400, height: 1000, is_squareish: square,
    }, 'local');
    document.getElementById('cover-lookup-modal').hidden = false;
    document.getElementById('cover-lookup-modal-body').innerHTML = `
      <div class="cover-lookup-gallery" id="local">${local.map((name) => card(name, true)).join('')}</div>
      <div class="cover-lookup-gallery" id="other-art">${otherArt.map((name) => card(name, false)).join('')}</div>`;
    syncCoverLookupSelectionUi();
  }, { artboxSlot, secondArtbox, local: LOCAL, otherArt: OTHER_ART, saved: SAVED, pixel });
}

const cardFor = (page, name) => page.locator('.cover-lookup-art-card').filter({
  has: page.locator('.cover-lookup-art-name', { hasText: new RegExp(`^${name.replace(/[.]/g, '\\.')}$`) }),
});

async function expectSelected(page, name, badge, label) {
  const card = cardFor(page, name);
  await expect(card).toBeVisible();
  await expect(card).toHaveClass(/is-active/);
  await expect(card.locator('.cover-lookup-art-check')).toHaveText(badge);
  await expect(card.locator('.cover-lookup-art-action-label')).toHaveText(label);
  await expect(card).toHaveCSS('opacity', '1');
}

async function expectGreyed(page, name, label) {
  const card = cardFor(page, name);
  await expect(card).toBeVisible();
  await expect(card).toHaveCSS('opacity', '0.38');
  await expect(card).toHaveAttribute('aria-disabled', 'true');
  await expect(card.locator('.cover-lookup-art-check')).toHaveCount(0);
  await expect(card.locator('.cover-lookup-art-action-label')).toHaveText(label);
}

async function expectSelectable(page, name) {
  const card = cardFor(page, name);
  await expect(card).toBeVisible();
  await expect(card).toHaveCSS('opacity', '1');
  await expect(card).not.toHaveAttribute('aria-disabled', /.*/);
  await expect(card.locator('.cover-lookup-art-action-label')).toHaveText('Select');
}

test('first artbox: every image shows, the saved covers are numbered 1-3, and only the rest grey at the limit', async ({ page }) => {
  await openLookup(page, { artboxSlot: 0, secondArtbox: 'Covers/Front.jpg' });
  await expect(page.locator('#local .cover-lookup-art-card')).toHaveCount(LOCAL.length);
  await expect(page.locator('#other-art .cover-lookup-art-card')).toHaveCount(OTHER_ART.length);
  await expectSelected(page, 'cover.jpg', '1', 'Selected 1');
  await expectSelected(page, 'cover-existing-1.jpg', '2', 'Selected 2');
  await expectSelected(page, 'Covers/Booklet-2.jpg', '3', 'Selected 3');
  await expectGreyed(page, 'Covers/Front.jpg', 'In the second artbox');
  for (const name of ['Covers/CD.jpg', 'Covers/Booklet-3.jpg', 'Covers/Booklet.jpg']) await expectGreyed(page, name, 'Select');
});

test('second artbox: only the first artbox images grey; its own image is selected and every other image is selectable', async ({ page }) => {
  await openLookup(page, { artboxSlot: 1, secondArtbox: 'Covers/Front.jpg' });
  await expect(page.locator('.cover-lookup-art-card')).toHaveCount(LOCAL.length + OTHER_ART.length);
  for (const name of SAVED) await expectGreyed(page, name, 'In the first artbox');
  await expectSelected(page, 'Covers/Front.jpg', '1', 'Selected');
  for (const name of ['Covers/CD.jpg', 'Covers/Booklet-3.jpg', 'Covers/Booklet.jpg']) await expectSelectable(page, name);
});

test('an image stored in both artboxes is selected in each with that artbox own number, never greyed', async ({ page }) => {
  await openLookup(page, { artboxSlot: 0, secondArtbox: 'cover-existing-1.jpg' });
  await expectSelected(page, 'cover.jpg', '1', 'Selected 1');
  await expectSelected(page, 'cover-existing-1.jpg', '2', 'Selected 2');
  await expectSelected(page, 'Covers/Booklet-2.jpg', '3', 'Selected 3');
  for (const name of ['Covers/Front.jpg', 'Covers/CD.jpg', 'Covers/Booklet-3.jpg', 'Covers/Booklet.jpg']) await expectGreyed(page, name, 'Select');

  await openLookup(page, { artboxSlot: 1, secondArtbox: 'cover-existing-1.jpg' });
  await expectSelected(page, 'cover-existing-1.jpg', '1', 'Selected');
  await expectGreyed(page, 'cover.jpg', 'In the first artbox');
  await expectGreyed(page, 'Covers/Booklet-2.jpg', 'In the first artbox');
  for (const name of ['Covers/Front.jpg', 'Covers/CD.jpg', 'Covers/Booklet-3.jpg', 'Covers/Booklet.jpg']) await expectSelectable(page, name);
});
