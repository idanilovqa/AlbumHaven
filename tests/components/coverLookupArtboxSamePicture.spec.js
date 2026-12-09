const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');

// Owner 2026-12-08: one picture, judged by eye, is never in both artboxes, whatever file, name, size or format holds
// it; a genuinely different picture (a back cover) is never dimmed. Exception: an album whose picture was saved in
// both artboxes before the second artbox existed (Dragonland - Holy Wars) keeps that proven saved choice: the first
// artbox's Cover Look Up numbers all three of its covers and the second artbox shows its picture selected. Once the
// user unselects that picture in either artbox, the rule applies: it cannot be selected there again.
// Every picture is drawn here or comes from tests/fixtures/picture-signature (synthetic drawings).
const root = path.join(__dirname, '..', '..');
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/picture-signature/synthetic-covers.json'), 'utf8')).images;
const dataUrl = (name) => `data:${fixture[name].mime};base64,${fixture[name].base64}`;

async function loadLookup(page) {
  await page.setContent(`<!doctype html><html><body style="margin:0">
    <section id="cover-lookup-modal"><div id="cover-lookup-modal-body" style="width:460px"></div></section>
  </body></html>`);
  for (const file of ['runtime/base-layout.css', 'runtime/cover-lookup-modal.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/button-component.js') });
  await page.addScriptTag({ content: `
    var state = { modalReleases: [], modalReleaseIndex: 0, coverLookup: { tasks: [], modal: {} } };
    function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'); }
  ` });
  for (const file of ['album-details-components.js', 'cover-lookup-modal-and-drawer.js', 'album-artbox.js', 'album-additional-artbox.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime', file) });
  }
}

// Holy Wars, synthetic: its first artbox saved Front, Booklet-2 and CD (numbered 1-3); the migration left Booklet-2
// in the second artbox too. Other files: cover.jpg (Front's picture), Scans/booklet.png (Booklet-2's picture at
// another size and format), Scans/front.png (Front's picture again) and Covers/Back.jpg, a different picture.
async function openHolyWars(page, { artboxSlot, secondArtbox = 'Covers/Booklet-2.jpg' }) {
  await loadLookup(page);
  await page.evaluate(async ({ artboxSlot, secondArtbox }) => {
    const draw = (size, paint, type = 'image/png') => {
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = size;
      paint(canvas.getContext('2d'), size);
      return canvas.toDataURL(type, 0.7);
    };
    const front = (ctx, s) => { ctx.fillStyle = '#1a1030'; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#d4a017'; ctx.beginPath(); ctx.arc(s / 2, s * 0.45, s * 0.25, 0, Math.PI * 2); ctx.fill(); ctx.fillStyle = '#fff'; ctx.fillRect(s * 0.1, s * 0.8, s * 0.7, s * 0.06); };
    const booklet = (ctx, s) => { const g = ctx.createLinearGradient(0, 0, s, s); g.addColorStop(0, '#f60'); g.addColorStop(1, '#203'); ctx.fillStyle = g; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc(s * 0.3, s * 0.6, s * 0.18, 0, Math.PI * 2); ctx.fill(); };
    const cd = (ctx, s) => { ctx.fillStyle = '#ccc'; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#333'; ctx.beginPath(); ctx.arc(s / 2, s / 2, s * 0.4, 0, Math.PI * 2); ctx.fill(); ctx.fillStyle = '#ccc'; ctx.beginPath(); ctx.arc(s / 2, s / 2, s * 0.08, 0, Math.PI * 2); ctx.fill(); };
    // The back cover: Front's background with a track list where the art was.
    const back = (ctx, s) => { ctx.fillStyle = '#1a1030'; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#fff'; for (let row = 0; row < 10; row += 1) ctx.fillRect(s * 0.12, s * (0.1 + row * 0.075), s * (0.4 + (row % 4) * 0.1), s * 0.035); };
    const files = {
      'Covers/Front.jpg': draw(600, front, 'image/jpeg'),
      'Covers/Booklet-2.jpg': draw(600, booklet, 'image/jpeg'),
      'Covers/CD.jpg': draw(600, cd, 'image/jpeg'),
      'cover.jpg': draw(500, front, 'image/jpeg'),
      'Scans/booklet.png': draw(240, booklet),
      'Scans/front.png': draw(300, front),
      'Covers/Back.jpg': draw(600, back, 'image/jpeg'),
    };
    // What the inventory stores for each file: its signature, as text.
    const stored = async (url) => {
      const image = new Image();
      image.src = url;
      await image.decode();
      const { width, height, pixels } = computePictureSignature(image);
      return `v1:${width}:${height}:${btoa(String.fromCharCode(...pixels))}`;
    };
    const ref = (name) => `ref:${name}`;
    const localCovers = [];
    for (const [name, url] of Object.entries(files)) {
      localCovers.push({
        candidate_cover_ref: ref(name), relative_path: name, filename: name, preview_url: url,
        width: 600, height: 600, is_squareish: true, picture_signature: await stored(url),
      });
    }
    const album = {
      key: 'dragonland::holy wars', album_id: 7, cover_ref: ref('cover.jpg'),
      selected_covers_loaded: true, selected_covers_revision: 3,
      selected_covers: ['Covers/Front.jpg', 'Covers/Booklet-2.jpg', 'Covers/CD.jpg']
        .map((name, index) => ({ selection_id: `s${index + 1}`, kind: 'local', candidate_cover_ref: ref(name) })),
      additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: ref(secondArtbox) }],
    };
    state.modalReleases = [album];
    Object.assign(state.coverLookup.modal, {
      album, artboxSlot, artboxCleared: false, selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
      activeLocalSelectionRef: artboxSlot ? ref(secondArtbox) : '', localInventoryLoaded: true, localCovers,
    });
    seedOrderedCoverSelectionFromAlbum(album);
    document.getElementById('cover-lookup-modal').hidden = false;
    const body = document.getElementById('cover-lookup-modal-body');
    body.innerHTML = `<div class="cover-lookup-gallery">${localCovers.map((item) => buildCoverLookupCard(item, 'local')).join('')}</div>`;
    syncCoverLookupSelectionUi();
    markOtherArtboxDuplicatePictures(body);
  }, { artboxSlot, secondArtbox });
}

const cardFor = (page, name) => page.locator('.cover-lookup-art-card').filter({
  has: page.locator('.cover-lookup-art-name', { hasText: new RegExp(`^${name.replace(/[.]/g, '\\.')}$`) }),
});

async function expectSelected(page, name, badge, label) {
  const card = cardFor(page, name);
  await expect(card).toHaveClass(/is-active/);
  await expect(card).not.toHaveClass(/is-disabled/);
  await expect(card.locator('.cover-lookup-art-check')).toHaveText(badge);
  await expect(card.locator('.cover-lookup-art-action-label')).toHaveText(label);
  await expect(card).toHaveCSS('opacity', '1');
}

async function expectBlocked(page, name, label) {
  const card = cardFor(page, name);
  await expect(card).toHaveClass(/is-disabled/);
  await expect(card).not.toHaveClass(/is-active/);
  await expect(card).toHaveCSS('opacity', '0.38');
  await expect(card).toHaveAttribute('aria-disabled', 'true');
  await expect(card).not.toHaveAttribute('data-select-local-cover', /.*/);
  await expect(card).not.toHaveAttribute('data-cover-selection-key', /.*/);
  await expect(card.locator('.cover-lookup-art-check')).toHaveCount(0);
  await expect(card.locator('.cover-lookup-art-action-label')).toHaveText(label);
}

async function expectSelectable(page, name) {
  const card = cardFor(page, name);
  await expect(card).not.toHaveClass(/is-disabled/);
  await expect(card).toHaveCSS('opacity', '1');
  await expect(card).not.toHaveAttribute('aria-disabled', /.*/);
  await expect(card).toHaveAttribute('data-select-local-cover', /.+/);
  await expect(card.locator('.cover-lookup-art-action-label')).toHaveText('Select');
}

test('Holy Wars: the first artbox numbers its three saved covers and dims every other copy of the shared picture', async ({ page }) => {
  await openHolyWars(page, { artboxSlot: 0 });
  await expectSelected(page, 'Covers/Front.jpg', '1', 'Selected 1');
  await expectSelected(page, 'Covers/Booklet-2.jpg', '2', 'Selected 2');
  await expectSelected(page, 'Covers/CD.jpg', '3', 'Selected 3');
  await expectBlocked(page, 'Scans/booklet.png', 'Same picture as the second artbox');
});

test('Holy Wars: the second artbox shows its saved picture selected and dims every copy of the first artbox pictures', async ({ page }) => {
  await openHolyWars(page, { artboxSlot: 1 });
  await expectSelected(page, 'Covers/Booklet-2.jpg', '1', 'Selected');
  for (const name of ['Covers/Front.jpg', 'Covers/CD.jpg', 'cover.jpg']) await expectBlocked(page, name, 'In the first artbox');
  // Other files of the first artbox's pictures, at another size and format and under other names.
  await expectBlocked(page, 'Scans/front.png', 'In the first artbox');
  await expectBlocked(page, 'Scans/booklet.png', 'In the first artbox');
  // The back cover shares Front's background but is a different picture.
  await expectSelectable(page, 'Covers/Back.jpg');
});

test('Holy Wars: once the shared picture is unselected in the first artbox it cannot be selected there again', async ({ page }) => {
  await openHolyWars(page, { artboxSlot: 0 });
  await page.evaluate(() => selectLocalCoverFromLookup('ref:Covers/Booklet-2.jpg'));
  await expectBlocked(page, 'Covers/Booklet-2.jpg', 'Same picture as the second artbox');
  await expectSelected(page, 'Covers/Front.jpg', '1', 'Selected 1');
  await expectSelected(page, 'Covers/CD.jpg', '2', 'Selected 2');
  expect(await page.evaluate(() => state.coverLookup.modal.orderedCoverSelections.map((entry) => entry.key)))
    .toEqual(['local:ref:Covers/Front.jpg', 'local:ref:Covers/CD.jpg']);
  await expectSelectable(page, 'Covers/Back.jpg');
});

test('Holy Wars: once the shared picture is unselected in the second artbox it cannot be selected there again', async ({ page }) => {
  await openHolyWars(page, { artboxSlot: 1 });
  await page.evaluate(() => selectLocalCoverFromLookup('ref:Covers/Booklet-2.jpg'));
  await expectBlocked(page, 'Covers/Booklet-2.jpg', 'In the first artbox');
  expect(await page.evaluate(() => state.coverLookup.modal.artboxCleared)).toBe(true);
  await expectSelectable(page, 'Covers/Back.jpg');
});

// Dragonland - Holy War (2002) as Sandbox1 stores it (owner report 2026-12-09): the first artbox saved cover.jpg,
// cover-existing-1.jpg and Covers/Booklet-2.jpg, numbered 1-3; the second artbox holds cover-existing-1.jpg, the
// earlier cover a later download kept as its backup. The album payload lists saved covers by selection only
// (ordered_cover_presentation.py), so which card each one is becomes known only when /albums/<id>/selected-covers
// answers, after Cover Look Up first renders, exactly as openCoverLookupModal orders it. Other files:
// Covers/Front.jpg (cover.jpg's picture), Scans/old-cover.png (cover-existing-1's picture at another size and
// format) and Covers/Back.jpg, a different picture.
const STORED_HOLY_WAR = ['cover.jpg', 'cover-existing-1.jpg', 'Covers/Booklet-2.jpg'];

async function openHolyWarAsStored(page, { artboxSlot }) {
  await loadLookup(page);
  await page.evaluate(async ({ artboxSlot, saved }) => {
    const draw = (size, paint, type = 'image/png') => {
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = size;
      paint(canvas.getContext('2d'), size);
      return canvas.toDataURL(type, 0.7);
    };
    const front = (ctx, s) => { ctx.fillStyle = '#1a1030'; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#d4a017'; ctx.beginPath(); ctx.arc(s / 2, s * 0.45, s * 0.25, 0, Math.PI * 2); ctx.fill(); };
    const oldFront = (ctx, s) => { ctx.fillStyle = '#0e4a3a'; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#eee'; ctx.fillRect(s * 0.15, s * 0.15, s * 0.5, s * 0.5); };
    const booklet = (ctx, s) => { const g = ctx.createLinearGradient(0, 0, s, s); g.addColorStop(0, '#f60'); g.addColorStop(1, '#203'); ctx.fillStyle = g; ctx.fillRect(0, 0, s, s); };
    const back = (ctx, s) => { ctx.fillStyle = '#1a1030'; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#fff'; for (let row = 0; row < 10; row += 1) ctx.fillRect(s * 0.12, s * (0.1 + row * 0.075), s * (0.4 + (row % 4) * 0.1), s * 0.035); };
    const files = {
      'cover.jpg': draw(600, front, 'image/jpeg'),
      'cover-existing-1.jpg': draw(600, oldFront, 'image/jpeg'),
      'Covers/Front.jpg': draw(500, front, 'image/jpeg'),
      'Covers/Booklet-2.jpg': draw(600, booklet, 'image/jpeg'),
      'Scans/old-cover.png': draw(300, oldFront),
      'Covers/Back.jpg': draw(600, back, 'image/jpeg'),
    };
    const stored = async (url) => {
      const image = new Image();
      image.src = url;
      await image.decode();
      const { width, height, pixels } = computePictureSignature(image);
      return `v1:${width}:${height}:${btoa(String.fromCharCode(...pixels))}`;
    };
    const ref = (name) => `ref:${name}`;
    const localCovers = [];
    for (const [name, url] of Object.entries(files)) {
      localCovers.push({
        candidate_cover_ref: ref(name), relative_path: name, filename: name, preview_url: url,
        width: 600, height: 600, is_squareish: true, picture_signature: await stored(url),
      });
    }
    const album = {
      key: 'dragonland::holy war::year::2002', album_id: 9, cover_ref: ref('cover.jpg'),
      selected_covers_loaded: true, selected_covers_revision: 1, selected_covers_library_id: 1, selected_covers_album_id: 9,
      selected_covers: saved.map((_name, index) => ({
        selection_id: `s${index + 1}`, kind: 'local', image_url: `/cover?library_id=1&album_id=9&selection_id=s${index + 1}`,
      })),
      additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: ref('cover-existing-1.jpg') }],
    };
    let answer;
    const answered = new Promise((resolve) => { answer = resolve; });
    window.answerSelectedCovers = () => answer();
    window.fetch = async (url) => {
      if (url !== '/albums/9/selected-covers') return { ok: false, json: async () => ({}) };
      await answered;
      return {
        ok: true,
        json: async () => ({
          ok: true, selected_covers_revision: 1,
          selected_covers: saved.map((name, index) => ({ selection_id: `s${index + 1}`, kind: 'local', candidate_cover_ref: ref(name) })),
        }),
      };
    };
    state.modalReleases = [album];
    Object.assign(state.coverLookup.modal, {
      album, artboxSlot, artboxCleared: false, selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
      activeLocalSelectionRef: artboxSlot ? ref('cover-existing-1.jpg') : '', localInventoryLoaded: true, localCovers,
      otherArt: [], pastedImages: [], manualImageAttachments: [], possibleMatches: [],
    });
    seedOrderedCoverSelectionFromAlbum(album);
    document.getElementById('cover-lookup-modal').hidden = false;
    window.savedCoversRead = loadOrderedCoverSelectionForAlbum(album);
    renderCoverLookupModal();
  }, { artboxSlot, saved: STORED_HOLY_WAR });
}

async function answerSavedCovers(page) {
  await page.evaluate(async () => {
    window.answerSelectedCovers();
    await window.savedCoversRead;
  });
}

test('Holy War as stored: the first artbox numbers all three saved covers once the saved selection is read', async ({ page }) => {
  await openHolyWarAsStored(page, { artboxSlot: 0 });
  // Before the saved selection names its cards, the shared picture is not judged: it may be a kept choice.
  const shared = cardFor(page, 'cover-existing-1.jpg');
  await expect(shared).not.toHaveClass(/is-disabled/);
  await expect(shared.locator('.cover-lookup-art-action-label')).not.toHaveText('In the second artbox');
  await answerSavedCovers(page);
  await expectSelected(page, 'cover.jpg', '1', 'Selected 1');
  await expectSelected(page, 'cover-existing-1.jpg', '2', 'Selected 2');
  await expectSelected(page, 'Covers/Booklet-2.jpg', '3', 'Selected 3');
  await expectBlocked(page, 'Scans/old-cover.png', 'Same picture as the second artbox');
  await expect(cardFor(page, 'Covers/Back.jpg')).not.toHaveClass(/is-disabled/);
  expect(await page.evaluate(() => state.coverLookup.modal.orderedCoverSelections.map((entry) => entry.key)))
    .toEqual(['local:ref:cover.jpg', 'local:ref:cover-existing-1.jpg', 'local:ref:Covers/Booklet-2.jpg']);
});

test('Holy War as stored: once its shared picture is unselected in the first artbox it cannot be selected there again', async ({ page }) => {
  await openHolyWarAsStored(page, { artboxSlot: 0 });
  await answerSavedCovers(page);
  await page.evaluate(() => selectLocalCoverFromLookup('ref:cover-existing-1.jpg'));
  await expectBlocked(page, 'cover-existing-1.jpg', 'Same picture as the second artbox');
  await expectSelected(page, 'cover.jpg', '1', 'Selected 1');
  await expectSelected(page, 'Covers/Booklet-2.jpg', '2', 'Selected 2');
});

test('Holy War as stored: the second artbox shows its picture selected and dims every first artbox picture', async ({ page }) => {
  await openHolyWarAsStored(page, { artboxSlot: 1 });
  await answerSavedCovers(page);
  await expectSelected(page, 'cover-existing-1.jpg', '1', 'Selected');
  // Only the saved file itself is kept: another copy of the shared picture is dimmed too.
  for (const name of ['cover.jpg', 'Covers/Booklet-2.jpg', 'Covers/Front.jpg', 'Scans/old-cover.png']) {
    await expectBlocked(page, name, 'In the first artbox');
  }
  await expectSelectable(page, 'Covers/Back.jpg');
});

test('a picture that is in only one artbox is never kept selectable in the other by being selected there', async ({ page }) => {
  // Without the migration remnant, the second artbox holds Back.jpg; the first artbox lists it dimmed, and a copy of
  // the first artbox's Front stays dimmed in the second artbox even though nothing there is shared.
  await openHolyWars(page, { artboxSlot: 0, secondArtbox: 'Covers/Back.jpg' });
  await expectBlocked(page, 'Covers/Back.jpg', 'In the second artbox');
  await openHolyWars(page, { artboxSlot: 1, secondArtbox: 'Covers/Back.jpg' });
  await expectSelected(page, 'Covers/Back.jpg', '1', 'Selected');
  await expectBlocked(page, 'Covers/Booklet-2.jpg', 'In the first artbox');
  await expectBlocked(page, 'Scans/booklet.png', 'In the first artbox');
});

// A remote preview has no stored signature: the browser signs it as it loads and compares it with the stored
// signatures of the first artbox's files. The stored values here are exactly what the index writes (pinned by
// tests/py/test_picture_signature.py), so this also proves the browser and the server agree.
test('a remote preview of a first artbox picture is dimmed in the second artbox; a different picture is not', async ({ page }) => {
  await loadLookup(page);
  await page.evaluate(({ front, frontCopy, back, frontSignature, backSignature }) => {
    const ref = (name) => `ref:${name}`;
    const localCovers = [
      { candidate_cover_ref: ref('Front.png'), filename: 'Front.png', relative_path: 'Front.png', preview_url: front, width: 240, height: 240, is_squareish: true, picture_signature: frontSignature },
      { candidate_cover_ref: ref('Back.png'), filename: 'Back.png', relative_path: 'Back.png', preview_url: back, width: 240, height: 240, is_squareish: true, picture_signature: backSignature },
    ];
    const album = {
      key: 'synthetic::remote', album_id: 8, cover_ref: ref('Front.png'), selected_covers_loaded: true, selected_covers: [],
      additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: ref('Back.png') }],
    };
    state.modalReleases = [album];
    Object.assign(state.coverLookup.modal, {
      album, artboxSlot: 1, artboxCleared: false, selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
      activeLocalSelectionRef: ref('Back.png'), localInventoryLoaded: true, localCovers,
    });
    const remote = (id, src) => `<div class="cover-lookup-art-card" id="${id}" role="button" tabindex="0" data-cover-lookup-item-key="remote:${id}" data-select-remote-cover="${id}" data-cover-selection-key="remote:${id}"><span class="cover-lookup-art-preview"><img class="cover-lookup-art-preview-image" src="${src}" alt=""></span><span class="cover-lookup-art-action-label">Select</span></div>`;
    document.getElementById('cover-lookup-modal').hidden = false;
    const body = document.getElementById('cover-lookup-modal-body');
    body.innerHTML = remote('front-copy', frontCopy) + remote('back-copy', back);
    markOtherArtboxDuplicatePictures(body);
  }, {
    front: dataUrl('front.png'), frontCopy: dataUrl('front-copy.jpg'), back: dataUrl('back.png'),
    frontSignature: fixture['front.png'].picture_signature, backSignature: fixture['back.png'].picture_signature,
  });
  await expect(page.locator('#front-copy')).toHaveClass(/is-disabled/);
  await expect(page.locator('#front-copy')).not.toHaveAttribute('data-select-remote-cover', /.*/);
  await expect(page.locator('#front-copy .cover-lookup-art-action-label')).toHaveText('In the first artbox');
  // The back's preview is the second artbox's own picture, which is not in the first artbox.
  await page.waitForTimeout(300);
  await expect(page.locator('#back-copy')).not.toHaveClass(/is-disabled/);
  await expect(page.locator('#back-copy .cover-lookup-art-action-label')).toHaveText('Select');
  expect(await page.evaluate(({ frontSignature, backSignature }) => [
    isSamePicture(parsePictureSignature(frontSignature), parsePictureSignature(frontSignature)),
    isSamePicture(parsePictureSignature(frontSignature), parsePictureSignature(backSignature)),
  ], { frontSignature: fixture['front.png'].picture_signature, backSignature: fixture['back.png'].picture_signature }))
    .toEqual([true, false]);
});
