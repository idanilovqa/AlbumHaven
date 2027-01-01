const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'music_app/static/js/runtime/virtual-artist-grid.js'), 'utf8');
const galleryAlbumTypes = path.join(root, 'music_app/static/js/runtime/gallery-album-types.js');
const galleryMainState = path.join(root, 'music_app/static/js/runtime/gallery-main-state.js');

// Component fixture: the real grid class, row CSS and browser ResizeObserver in a full-width gallery, so a
// viewport change reaches the grid the way docking DevTools or resizing the window does in the app.
async function mountGallery(page, width) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent('<style>body{margin:0}</style><div id="albums-scroll" style="height:900px;overflow:auto;overflow-anchor:none"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>');
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/non-album-and-player.css') });
  await page.addScriptTag({ path: galleryAlbumTypes });
  await page.addScriptTag({ path: galleryMainState });
  await page.addScriptTag({ content: `${source.slice(0, source.indexOf('const virtualGrid ='))}; window.Grid = VirtualArtistGrid;` });
  await page.evaluate(async () => {
    window.state = { view: {}, gallery: { mainState: { view: 'cards' } } };
    window.escapeHtml = value => String(value);
    window.buildDisplayGroups = groups => groups;
    window.getAlbumIdentity = album => album.key;
    window.getAlbumRequestKey = album => album.key;
    window.resolveGalleryRendererMode = () => state.gallery.mainState.view;
    window.scheduleBrowserAnimationFrame = callback => requestAnimationFrame(callback);
    window.cancelBrowserAnimationFrame = id => cancelAnimationFrame(id);
    window.clearBrowserTimeout = id => clearTimeout(id);
    window.scheduleBrowserTimeout = (callback, delay) => setTimeout(callback, delay);
    const grid = new window.Grid();
    for (const method of ['activateGalleryCoverImages', 'scheduleSelectedFamilyCoverPrefetch', 'primeVisibleCoverImages', 'prewarmVisibleAlbumDetails']) grid[method] = () => {};
    const groups = [{ artist: 'Dragonland', albums: Array.from({ length: 24 }, (_, index) => ({ key: `album-${index}`, name: `Album ${index}` })) }];
    grid.setGroups([], [], groups, { showArtistSectionHeaders: false }, {
      mode: 'cards', cardMinWidth: 240,
      renderAlbumHtml: album => `<article class="album-card" style="aspect-ratio:1"><button data-open-tracklist="1" data-album-key="${album.key}" data-album='${JSON.stringify(album)}'>${album.name}</button></article>`,
    });
    window.galleryGrid = grid;
  });
  await settleFrames(page);
}

async function settleFrames(page) {
  await page.evaluate(async () => {
    for (let i = 0; i < 4; i += 1) await new Promise(resolve => requestAnimationFrame(resolve));
  });
}

function readCardLayout(page) {
  return page.evaluate(() => {
    const cards = [...document.querySelectorAll('.album-card')];
    const firstTop = cards[0].getBoundingClientRect().top;
    return {
      galleryWidth: document.getElementById('albums-scroll').clientWidth,
      columns: cards.filter(card => Math.abs(card.getBoundingClientRect().top - firstTop) < 1).length,
      cardWidth: Math.round(cards[0].getBoundingClientRect().width * 1000) / 1000,
    };
  });
}

// Owner 2026-12-07 (Sandbox1): with DevTools docked the gallery showed four upscaled ~295px cards until the side
// panel was folded and expanded again.
for (const [from, to] of [[1900, 1220], [1220, 1900], [1600, 1200]]) {
  test(`a viewport resize from ${from}px to ${to}px draws the cards a fresh load and a side-panel toggle draw at ${to}px`, async ({ page }) => {
    await mountGallery(page, to);
    const fresh = await readCardLayout(page);
    // Folding and expanding the side panel ends in this settlement at an unchanged width.
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('album-haven:artist-tree-settled', { detail: { folded: false } })));
    await settleFrames(page);
    expect(await readCardLayout(page)).toEqual(fresh);

    await mountGallery(page, from);
    const before = await readCardLayout(page);
    await page.setViewportSize({ width: to, height: 900 });
    await settleFrames(page);
    const resized = await readCardLayout(page);

    expect(before.galleryWidth).not.toBe(fresh.galleryWidth);
    expect(resized).toEqual(fresh);
    expect(fresh.cardWidth, 'a full row keeps cards within 94% of the selected 240px and one shared column').toBeGreaterThanOrEqual(240 * 0.94);
    expect(fresh.cardWidth).toBeLessThan((240 * 0.94 + 14) * (fresh.columns + 1) / fresh.columns - 14);
    await page.evaluate(() => window.galleryGrid.destroy());
  });
}
