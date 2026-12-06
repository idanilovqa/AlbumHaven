const path = require('node:path');
const { test, expect } = require('@playwright/test');

// Owner 2026-12-05 (replacing UI-14's 11-08 look-alike rule for this lookup): the second artbox's Cover Look Up
// dims only the files the first artbox uses; a picture that merely looks like the album cover stays selectable.
const root = path.join(__dirname, '..', '..');

test('the second artbox lookup keeps a picture that looks like the album cover selectable', async ({ page }) => {
  await page.setContent('<!doctype html><html><body><div id="body"></div></body></html>');
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/cover-lookup-modal.css') });
  await page.evaluate(() => {
    const draw = (size, paint) => { const c = document.createElement('canvas'); c.width = c.height = size; paint(c.getContext('2d'), size); return c.toDataURL('image/png'); };
    const sunset = (ctx, s) => { const g = ctx.createLinearGradient(0, 0, s, s); g.addColorStop(0, '#f60'); g.addColorStop(1, '#203'); ctx.fillStyle = g; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc(s * 0.3, s * 0.6, s * 0.18, 0, Math.PI * 2); ctx.fill(); };
    const cover = draw(600, sunset);
    window.state = { coverLookup: { modal: { artboxSlot: 1, album: { key: 'a' } } } };
    window.buildAlbumDisplayCoverUrl = () => cover;
    document.getElementById('body').innerHTML = `<div class="cover-lookup-art-card" id="same" role="button" tabindex="0" data-select-remote-cover="same"><span class="cover-lookup-art-preview"><img src="${draw(120, sunset)}" alt=""></span><span class="cover-lookup-art-action-label">Select</span></div>`;
  });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/album-additional-artbox.js') });
  await page.evaluate(() => markOtherArtboxDuplicatePictures(document.getElementById('body')));
  await page.waitForTimeout(300);
  await expect(page.locator('#same')).not.toHaveClass(/is-disabled/);
  await expect(page.locator('#same')).toHaveAttribute('data-select-remote-cover', 'same');
  await expect(page.locator('#same .cover-lookup-art-action-label')).toHaveText('Select');
});

// UI-14 (owner, 11-09): the album cover's own lookup could take the second artbox's picture from another source,
// and saving it emptied the second artbox. That picture is dimmed there too.
test('the album cover lookup dims a picture that matches the second artbox', async ({ page }) => {
  await page.setContent('<!doctype html><html><body><div id="body"></div></body></html>');
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/cover-lookup-modal.css') });
  await page.evaluate(() => {
    const draw = (size, paint) => { const c = document.createElement('canvas'); c.width = c.height = size; paint(c.getContext('2d'), size); return c.toDataURL('image/png'); };
    const back = (ctx, s) => { const g = ctx.createLinearGradient(0, s, s, 0); g.addColorStop(0, '#036'); g.addColorStop(1, '#9cf'); ctx.fillStyle = g; ctx.fillRect(0, 0, s, s); ctx.fillStyle = '#c00'; ctx.fillRect(s * 0.55, s * 0.2, s * 0.3, s * 0.5); };
    const stripes = (ctx, s) => { for (let i = 0; i < 8; i += 1) { ctx.fillStyle = i % 2 ? '#0a3' : '#ee2'; ctx.fillRect(i * s / 8, 0, s / 8, s); } };
    const urls = { artbox: draw(500, back), sameSmall: draw(100, back), different: draw(100, stripes) };
    window.state = { coverLookup: { modal: { artboxSlot: 0, album: { key: 'a', additional_artworks: [{ slot: 1, remote_cover_url: 'https://img.example/back.jpg' }] } } } };
    window.buildAlbumDisplayCoverUrl = (source) => (source.remote_cover_source === 'artbox' ? urls.artbox : 'about:blank');
    const card = (id, src) => `<div class="cover-lookup-art-card" id="${id}" role="button" tabindex="0" data-select-local-cover="${id}"><span class="cover-lookup-art-preview"><img src="${src}" alt=""></span><span class="cover-lookup-art-action-label">Select</span></div>`;
    document.getElementById('body').innerHTML = card('same', urls.sameSmall) + card('other', urls.different);
  });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/album-additional-artbox.js') });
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
    const card = (id, src) => `<div class="cover-lookup-art-card" id="${id}" role="button" tabindex="0" data-select-local-cover="${id}"><span class="cover-lookup-art-preview"><img src="${src}" alt=""></span><span class="cover-lookup-art-action-label">Select</span></div>`;
    document.getElementById('body').innerHTML = card('flat-same', flat('#000080')) + card('flat-other', flat('#ff0000'));
    markOtherArtboxDuplicatePictures(document.getElementById('body'));
  });
  await expect(page.locator('#flat-same')).toHaveClass(/is-disabled/);
  await page.waitForTimeout(200);
  await expect(page.locator('#flat-other')).not.toHaveClass(/is-disabled/);
});
