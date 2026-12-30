const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'music_app/static/js/runtime/virtual-artist-grid.js'), 'utf8');
const galleryAlbumTypes = path.join(root, 'music_app/static/js/runtime/gallery-album-types.js');
const galleryMainState = path.join(root, 'music_app/static/js/runtime/gallery-main-state.js');

// FTC-GALLERY-NAV-031 tracks the card the grid holds through a previous-page prepend. The grid holds the first
// card in DOM order whose bottom is at least 1 px into view; a top row showing less is never the anchor
// (item 25: a test that tracked such a card saw it move by a re-paired row's height, 25.8125 px).
test('a prepend holds the first card at least 1 px into view, not a top row showing less', async ({ page }) => {
  await page.setContent('<div id="albums-scroll" style="height:300px;width:340px;overflow:auto;overflow-anchor:none"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>');
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/non-album-and-player.css') });
  await page.addScriptTag({ path: galleryAlbumTypes });
  await page.addScriptTag({ path: galleryMainState });
  await page.addScriptTag({ content: `${source.slice(0, source.indexOf('const virtualGrid ='))}; window.Grid = VirtualArtistGrid;` });
  const result = await page.evaluate(async () => {
    window.state = { view: {}, gallery: { mainState: { view: 'cards' } } };
    window.escapeHtml = value => String(value);
    window.buildDisplayGroups = groups => groups;
    window.getAlbumIdentity = album => album.key;
    window.getAlbumRequestKey = album => album.key;
    window.resolveGalleryRendererMode = () => 'cards';
    window.scheduleBrowserAnimationFrame = callback => requestAnimationFrame(callback);
    window.cancelBrowserAnimationFrame = id => cancelAnimationFrame(id);
    window.clearBrowserTimeout = id => clearTimeout(id);
    window.scheduleBrowserTimeout = (callback, delay) => setTimeout(callback, delay);
    const frames = count => new Promise(resolve => {
      const step = left => (left ? requestAnimationFrame(() => step(left - 1)) : resolve());
      step(count);
    });
    const grid = new window.Grid();
    for (const method of ['activateGalleryCoverImages', 'scheduleSelectedFamilyCoverPrefetch', 'primeVisibleCoverImages', 'prewarmVisibleAlbumDetails']) grid[method] = () => {};
    grid.overscanPx = 200;
    const layout = {
      mode: 'cards', cardMinWidth: 150,
      renderAlbumHtml: album => `<article class="album-card" data-gallery-card-key="${album.key}" style="height:${album.height}px"><button data-open-tracklist="1" data-album-key="${album.key}" data-album='${JSON.stringify(album)}' style="display:block;height:100%;width:100%;padding:0;border:0">${album.name}</button></article>`,
    };
    // Two columns; every third card has a second title line, so a reflow re-pairs rows of different heights.
    const album = (artist, index) => ({
      key: `${artist}-${String(index).padStart(2, '0')}`, name: `${artist}-${index}`, height: index % 3 === 0 ? 115.8125 : 90.375,
    });
    const group = (artist, from, to) => ({ artist, albums: Array.from({ length: to - from }, (_, offset) => album(artist, from + offset)) });
    const options = { showArtistSectionHeaders: false };
    grid.setGroups([], [], [group('B', 5, 25), group('C', 0, 10)], options, layout);
    await frames(3);
    const scroll = grid.scrollEl;
    const viewTop = () => scroll.getBoundingClientRect().top;
    const cards = () => [...document.querySelectorAll('.album-card[data-gallery-card-key]')];
    // The first whole-pixel scroll offset that leaves a card's bottom under 1 px into view.
    let offset = 200;
    for (; offset < 900; offset += 1) {
      scroll.scrollTop = offset;
      grid.render(true);
      if (cards().some(card => {
        const bottom = card.getBoundingClientRect().bottom - viewTop();
        return bottom > 0 && bottom < 1;
      })) break;
    }
    await frames(3);
    const topOf = key => document.querySelector(`.album-card[data-gallery-card-key="${key}"]`).getBoundingClientRect().top - viewTop();
    const sliver = cards().find(card => {
      const bottom = card.getBoundingClientRect().bottom - viewTop();
      return bottom > 0 && bottom < 1;
    })?.getAttribute('data-gallery-card-key') || null;
    const firstInView = cards().find(card => card.getBoundingClientRect().bottom - viewTop() >= 1).getAttribute('data-gallery-card-key');
    const held = grid.captureScrollAnchor().albumKey;
    const heldTop = topOf(held);
    // Earlier albums of the same artist arrive: its rows reflow above and around the held card.
    grid.setGroups([], [], [group('A', 0, 6), group('B', 0, 25), group('C', 0, 10)], { ...options, preserveScroll: true }, layout);
    const heldTops = [];
    for (let frame = 0; frame < 8; frame += 1) {
      await frames(1);
      heldTops.push(topOf(held) - heldTop);
    }
    grid.destroy();
    return { offset, sliver, firstInView, held, heldTops };
  });
  expect(result.sliver, 'the layout leaves a row under 1 px into view').not.toBeNull();
  expect(result.held).toBe(result.firstInView);
  expect(result.held).not.toBe(result.sliver);
  expect(result.heldTops).toEqual(result.heldTops.map(() => 0));
});
