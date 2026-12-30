const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'music_app/static/js/runtime/virtual-artist-grid.js'), 'utf8');
const galleryAlbumTypes = path.join(root, 'music_app/static/js/runtime/gallery-album-types.js');
const galleryMainState = path.join(root, 'music_app/static/js/runtime/gallery-main-state.js');

// FTC-GALLERY-NAV-031 saw a previous page arrive with no further scroll and move the gallery 25.8125 px. Wheel
// steps faster than the 96 ms settle climb into rows the grid models taller than they are drawn; the scroll that
// reaches the top buffer asks for the previous page, and the card the user sees when it arrives must not move.
test('a previous page that arrives with no further scroll keeps the card the user sees', async ({ page }) => {
  await page.setContent('<div id="albums-scroll" style="height:214px;width:340px;overflow:auto;overflow-anchor:none"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>');
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/non-album-and-player.css') });
  await page.addScriptTag({ path: galleryAlbumTypes });
  await page.addScriptTag({ path: galleryMainState });
  await page.addScriptTag({ content: `${source.slice(0, source.indexOf('const virtualGrid ='))}; window.Grid = VirtualArtistGrid;` });
  await page.evaluate(() => {
    window.state = { view: { gallery_page: { has_previous: true } }, gallery: { mainState: { view: 'cards' } } };
    window.escapeHtml = value => String(value);
    window.buildDisplayGroups = groups => groups;
    window.getAlbumIdentity = album => album.key;
    window.getAlbumRequestKey = album => album.key;
    window.resolveGalleryRendererMode = () => 'cards';
    window.isPagedRootGallery = () => true;
    window.scheduleBrowserAnimationFrame = callback => requestAnimationFrame(callback);
    window.cancelBrowserAnimationFrame = id => cancelAnimationFrame(id);
    window.clearBrowserTimeout = id => clearTimeout(id);
    window.scheduleBrowserTimeout = (callback, delay) => setTimeout(callback, delay);
    const grid = new window.Grid();
    window.virtualGrid = grid;
    for (const method of ['activateGalleryCoverImages', 'scheduleSelectedFamilyCoverPrefetch', 'primeVisibleCoverImages', 'prewarmVisibleAlbumDetails']) grid[method] = () => {};
    window.layout = {
      mode: 'cards', cardMinWidth: 150,
      renderAlbumHtml: album => `<article class="album-card" data-gallery-card-key="${album.key}" style="height:${album.height}"><button data-open-tracklist="1" data-album-key="${album.key}" data-album='${JSON.stringify(album)}' style="display:block;height:100%;width:100%;padding:0;border:0">${album.name}</button></article>`,
    };
    // Every card measures 420 px first; the later artists' cards then settle at 407.09375 px (a cover or font
    // arriving), as in run 50972950176. Rows measured before that keep 420 in the model, and so does every row
    // that took their height as its estimate.
    const group = (artist, count, height) => ({
      artist,
      albums: Array.from({ length: count }, (_, index) => ({ key: `${artist}-${String(index).padStart(2, '0')}`, name: `${artist}-${index}`, height })),
    });
    window.groups = { earlier: group('A', 12, '420px'), climbed: group('D', 80, 'var(--late-card-height, 420px)'), after: group('E', 20, 'var(--late-card-height, 420px)') };
    window.options = { showArtistSectionHeaders: false };
    // The production previous-page loader's gate and capture (gallery-refresh-and-status.js), recorded instead of fetched.
    window.previousPageRequest = null;
    window.loadNextRootGalleryPage = () => {};
    window.loadPreviousRootGalleryPage = () => {
      const scroll = document.getElementById('albums-scroll');
      if (!window.armed || window.previousPageRequest
        || scroll.scrollTop - Number(grid.leadingExtent || 0) > scroll.clientHeight * 8) return;
      window.previousPageRequest = {
        semanticScrollAnchor: grid.captureScrollAnchor(),
        semanticScrollOwnerGeneration: grid.getUserScrollIntentGeneration(),
      };
    };
    const { climbed, after } = window.groups;
    grid.setGroups([], [], [climbed, after], window.options, window.layout);
  });
  const frames = count => page.evaluate(count => new Promise(resolve => {
    const step = left => (left ? requestAnimationFrame(() => step(left - 1)) : resolve());
    step(count);
  }), count);
  await frames(3);
  await page.waitForTimeout(200);
  await page.evaluate(() => document.documentElement.style.setProperty('--late-card-height', '407.09375px'));
  await frames(2);
  // Land deep in the climbed artist and climb at once, a wheel step 40 ms after each frame: no 96 ms settle measures
  // its rows on the way, so they keep the 420 px estimate until drawn.
  const climb = await page.evaluate(landing => new Promise(resolve => {
    const scroll = document.getElementById('albums-scroll');
    scroll.scrollTop = scroll.scrollHeight - scroll.clientHeight - landing;
    window.armed = true;
    const modeled = () => [...new Set(window.virtualGrid.sections.find(section => section.group?.artist === 'D')?.blockHeights || [])];
    const startModeled = modeled();
    let steps = 0;
    const step = () => {
      if (window.previousPageRequest || steps >= 60) {
        resolve({ steps, startModeled });
        return;
      }
      steps += 1;
      scroll.dispatchEvent(new WheelEvent('wheel', { deltaY: -500, bubbles: true }));
      scroll.scrollTop -= 500;
      // The next step waits for this scroll's frame, which may ask for the previous page: a starved main thread
      // must not let the climb run on to the top, where a prepend keeps the top instead of the card.
      requestAnimationFrame(() => setTimeout(step, 40));
    };
    setTimeout(step, 40);
  }), 1400);
  // The page arrives once the scroll's frames have drawn: read the card the user sees then, as NAV-031 does.
  await frames(2);
  const seen = await page.evaluate(() => {
    const scroll = document.getElementById('albums-scroll');
    const viewTop = scroll.getBoundingClientRect().top;
    const card = [...document.querySelectorAll('.album-card[data-gallery-card-key]')]
      .map(item => ({ key: item.getAttribute('data-gallery-card-key'), top: item.getBoundingClientRect().top - viewTop, bottom: item.getBoundingClientRect().bottom - viewTop }))
      .filter(item => item.bottom >= 1 && item.top < scroll.clientHeight)
      .sort((left, right) => left.top - right.top)[0];
    return { card, requested: Boolean(window.previousPageRequest) };
  });
  await page.evaluate(() => {
    const { earlier, climbed, after } = window.groups;
    window.virtualGrid.setGroups([], [], [earlier, climbed, after], {
      ...window.options,
      preserveScroll: true,
      preserveMountedGalleryChildren: true,
      ...window.previousPageRequest,
    }, window.layout);
  });
  await page.waitForTimeout(400);
  await frames(4);
  const after = await page.evaluate(key => {
    const scroll = document.getElementById('albums-scroll');
    const card = document.querySelector(`.album-card[data-gallery-card-key="${key}"]`);
    return card ? card.getBoundingClientRect().top - scroll.getBoundingClientRect().top : null;
  }, seen.card?.key);
  expect(climb.startModeled, 'the climbed rows are modeled at the 420 px they first measured').toEqual([420]);
  expect(seen.requested, 'the climb reaches the previous-page buffer').toBe(true);
  expect(after).not.toBeNull();
  expect(Math.abs(after - seen.card.top), 'the card the user saw stays where it was').toBeLessThanOrEqual(2);
});
