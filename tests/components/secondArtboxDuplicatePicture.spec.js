const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.join(__dirname, '..', '..');

async function loadArtboxScripts(page) {
  // Both artboxes are the one Cover Look Up (owner 2026-12-11): it chooses the artbox whose covers are judged.
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/cover-lookup-modal-and-drawer.js') });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/album-details-components.js') });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/album-additional-artbox.js') });
}

// Owner 2026-12-07, on cover.jpg and CoversFront.jpg (two files, one picture): "do not count as the same picture?
// why?" The second artbox's Cover Look Up dims every copy of a picture the first artbox uses, whichever file holds
// it and whenever its preview loads; a different picture and the second artbox's own selected image stay
// selectable (owner 2026-12-08: once unselected, that image is dimmed too).
test('the second artbox lookup dims every copy of a first artbox picture once its preview loads', async ({ page }) => {
  await page.setContent('<!doctype html><html><body><div id="body"></div></body></html>');
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/cover-lookup-modal.css') });
  await page.evaluate(() => {
    const draw = (size, paint, type = 'image/png') => { const c = document.createElement('canvas'); c.width = c.height = size; paint(c.getContext('2d'), size); return c.toDataURL(type, 0.8); };
    const sunset = (ctx, s) => { const g = ctx.createLinearGradient(0, 0, s, s); g.addColorStop(0, '#f60'); g.addColorStop(1, '#203'); ctx.fillStyle = g; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc(s * 0.3, s * 0.6, s * 0.18, 0, Math.PI * 2); ctx.fill(); };
    const stripes = (ctx, s) => { for (let i = 0; i < 8; i += 1) { ctx.fillStyle = i % 2 ? '#0a3' : '#ee2'; ctx.fillRect(i * s / 8, 0, s / 8, s); } };
    const shown = draw(480, sunset);
    window.copies = { png: draw(160, sunset), jpeg: draw(160, sunset, 'image/jpeg') };
    window.state = { coverLookup: { modal: { artboxSlot: 1, album: { key: 'a', additional_artworks: [{ slot: 1, cover_ref: 'own' }] } } } };
    window.buildAlbumDisplayCoverUrl = (source) => (source.remote_cover_source === 'artbox' ? 'about:blank' : shown);
    const card = (id, src, key = id, active = false) => `<div class="cover-lookup-art-card${active ? ' is-active' : ''}" id="${id}" role="button" tabindex="0" data-cover-lookup-item-key="local:${key}" data-select-local-cover="${key}"><span class="cover-lookup-art-preview"><span class="cover-lookup-art-preview-fallback"><img src="about:blank" alt="Remote preview unavailable"></span><img class="cover-lookup-art-preview-image" ${src} alt=""></span><span class="cover-lookup-art-action-label">Select</span></div>`;
    document.getElementById('body').innerHTML = card('png-copy', `src="${window.copies.png}"`)
      + card('later-copy', `data-cover-lookup-deferred-src="${window.copies.jpeg}"`)
      + card('own-copy', `src="${window.copies.jpeg}"`, 'own', true)
      + card('different', `src="${draw(160, stripes)}"`);
  });
  await loadArtboxScripts(page);
  expect(await page.evaluate(() => window.copies.png !== window.copies.jpeg)).toBe(true);
  await page.evaluate(() => markOtherArtboxDuplicatePictures(document.getElementById('body')));
  await expect(page.locator('#png-copy')).toHaveClass(/is-disabled/);
  await expect(page.locator('#png-copy')).not.toHaveAttribute('data-select-local-cover', /.*/);
  await expect(page.locator('#png-copy .cover-lookup-art-action-label')).toHaveText('In the first artbox');
  // A preview whose source arrives after the marking ran is still dimmed once it loads.
  await page.evaluate(() => {
    const image = document.querySelector('#later-copy .cover-lookup-art-preview-image');
    image.src = image.getAttribute('data-cover-lookup-deferred-src');
  });
  await expect(page.locator('#later-copy')).toHaveClass(/is-disabled/);
  await expect(page.locator('#later-copy .cover-lookup-art-action-label')).toHaveText('In the first artbox');
  await page.waitForTimeout(200);
  await expect(page.locator('#own-copy')).not.toHaveClass(/is-disabled/);
  await expect(page.locator('#different')).not.toHaveClass(/is-disabled/);
  await expect(page.locator('#different .cover-lookup-art-action-label')).toHaveText('Select');
});

// UI-14 (owner, 11-09): the album cover's own lookup could take the second artbox's picture from another source,
// and saving it emptied the second artbox. That picture is dimmed there too, once the album's saved cover selection
// (which Album Details loads) says which cards are the album cover's own.
test('the album cover lookup dims a picture that matches the second artbox', async ({ page }) => {
  await page.setContent('<!doctype html><html><body><div id="body"></div></body></html>');
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/cover-lookup-modal.css') });
  await page.evaluate(() => {
    const draw = (size, paint) => { const c = document.createElement('canvas'); c.width = c.height = size; paint(c.getContext('2d'), size); return c.toDataURL('image/png'); };
    const back = (ctx, s) => { const g = ctx.createLinearGradient(0, s, s, 0); g.addColorStop(0, '#036'); g.addColorStop(1, '#9cf'); ctx.fillStyle = g; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#c00'; ctx.fillRect(s * 0.55, s * 0.2, s * 0.3, s * 0.5); };
    const stripes = (ctx, s) => { for (let i = 0; i < 8; i += 1) { ctx.fillStyle = i % 2 ? '#0a3' : '#ee2'; ctx.fillRect(i * s / 8, 0, s / 8, s); } };
    const urls = { artbox: draw(500, back), sameSmall: draw(100, back), different: draw(100, stripes) };
    window.state = { coverLookup: { modal: { artboxSlot: 0, album: { key: 'a', selected_covers_loaded: true, selected_covers: [], additional_artworks: [{ slot: 1, remote_cover_url: 'https://img.example/back.jpg' }] } } } };
    window.buildAlbumDisplayCoverUrl = (source) => (source.remote_cover_source === 'artbox' ? urls.artbox : 'about:blank');
    const card = (id, src) => `<div class="cover-lookup-art-card" id="${id}" role="button" tabindex="0" data-select-local-cover="${id}"><span class="cover-lookup-art-preview"><img class="cover-lookup-art-preview-image" src="${src}" alt=""></span><span class="cover-lookup-art-action-label">Select</span></div>`;
    document.getElementById('body').innerHTML = card('same', urls.sameSmall) + card('other', urls.different);
  });
  await loadArtboxScripts(page);
  await page.evaluate(() => markOtherArtboxDuplicatePictures(document.getElementById('body')));
  await expect(page.locator('#same')).toHaveClass(/is-disabled/);
  await expect(page.locator('#same')).not.toHaveAttribute('data-select-local-cover', /.*/);
  await expect(page.locator('#same .cover-lookup-art-action-label')).toHaveText('Same picture as the second artbox');
  await page.waitForTimeout(200);
  await expect(page.locator('#other')).not.toHaveClass(/is-disabled/);

  // A flat red picture is not the flat navy artbox picture: both have the same brightness gradients (an all-zero
  // dHash), so the average color decides. FTC-COVERS-045 found front-scan.jpg wrongly blocked this way.
  await page.evaluate(() => {
    const flat = (color) => { const c = document.createElement('canvas'); c.width = c.height = 120; const ctx = c.getContext('2d'); ctx.fillStyle = color; ctx.fillRect(0, 0, 120, 120); return c.toDataURL('image/png'); };
    const navy = flat('#000080');
    window.buildAlbumDisplayCoverUrl = (source) => (source.remote_cover_source === 'artbox' ? navy : 'about:blank');
    const card = (id, src) => `<div class="cover-lookup-art-card" id="${id}" role="button" tabindex="0" data-select-local-cover="${id}"><span class="cover-lookup-art-preview"><img class="cover-lookup-art-preview-image" src="${src}" alt=""></span><span class="cover-lookup-art-action-label">Select</span></div>`;
    document.getElementById('body').innerHTML = card('flat-same', flat('#000080')) + card('flat-other', flat('#ff0000'));
    markOtherArtboxDuplicatePictures(document.getElementById('body'));
  });
  await expect(page.locator('#flat-same')).toHaveClass(/is-disabled/);
  await page.waitForTimeout(200);
  await expect(page.locator('#flat-other')).not.toHaveClass(/is-disabled/);
});
