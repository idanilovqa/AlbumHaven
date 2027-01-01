const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'music_app/static/js/runtime/virtual-artist-grid.js'), 'utf8');
const galleryAlbumTypes = path.join(root, 'music_app/static/js/runtime/gallery-album-types.js');
const galleryMainState = path.join(root, 'music_app/static/js/runtime/gallery-main-state.js');

const ALBUMS_PER_PAGE = 50;
const ARTIST_COUNT = 200;

// The real grid, row CSS and browser layout over a root gallery loaded in pages of 50, with album titles of uneven
// length so measured rows differ from the estimate.
async function mountPagedGallery(page) {
  await page.setViewportSize({ width: 1180, height: 820 });
  await page.setContent('<style>body{margin:0}</style><div id="albums-scroll" style="height:754px;overflow:auto;overflow-anchor:none"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>');
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/non-album-and-player.css') });
  await page.addScriptTag({ path: galleryAlbumTypes });
  await page.addScriptTag({ path: galleryMainState });
  await page.addScriptTag({ content: `${source.slice(0, source.indexOf('const virtualGrid ='))}; window.Grid = VirtualArtistGrid;` });
  await page.evaluate(({ albumsPerPage, artistCount }) => {
    window.state = { view: {}, gallery: { mainState: { view: 'cards' } } };
    window.escapeHtml = value => String(value);
    window.buildDisplayGroups = groups => groups;
    window.getAlbumIdentity = album => album.key;
    window.getAlbumRequestKey = album => album.key;
    window.resolveGalleryRendererMode = () => state.gallery.mainState.view;
    window.buildFamilyArtistHeaderHtml = ({ artist }) => `<div class="artist-name" style="height:42px">${artist}</div>`;
    window.galleryGroupCardArtistNames = () => '';
    window.getGalleryArtistMusicBrainzStatus = () => ({});
    window.galleryGroupCardArtistNames = () => '';
    window.scheduleBrowserAnimationFrame = callback => requestAnimationFrame(callback);
    window.cancelBrowserAnimationFrame = id => cancelAnimationFrame(id);
    window.clearBrowserTimeout = id => clearTimeout(id);
    window.scheduleBrowserTimeout = (callback, delay) => setTimeout(callback, delay);
    // Artist n has 2 to 6 albums; one in three titles wraps over several lines.
    const albums = [];
    for (let artist = 0; artist < artistCount; artist += 1) {
      const name = `Artist ${String(artist).padStart(4, '0')}`;
      for (let index = 0; index < (artist % 9 === 4 ? 30 : 2 + (artist * 7) % 5); index += 1) {
        const long = (artist + index) % 3 === 0;
        albums.push({ artist: name, key: `${name}::album ${index}`, name: long ? `Album ${index} ${'with a much longer title '.repeat(3)}` : `Album ${index}` });
      }
    }
    const pageGroups = (pageIndex) => {
      const groups = [];
      for (const album of albums.slice(pageIndex * albumsPerPage, (pageIndex + 1) * albumsPerPage)) {
        if (groups.at(-1)?.artist !== album.artist) groups.push({ artist: album.artist, albums: [] });
        groups.at(-1).albums.push(album);
      }
      return groups;
    };
    window.pagedGallery = { pageCount: Math.ceil(albums.length / albumsPerPage), pageGroups, loaded: [] };
    const grid = new window.Grid();
    for (const method of ['activateGalleryCoverImages', 'scheduleSelectedFamilyCoverPrefetch', 'primeVisibleCoverImages', 'prewarmVisibleAlbumDetails', 'scheduleVisibleAlbumDetailPrewarm']) grid[method] = () => {};
    window.galleryGrid = grid;
    window.renderAlbumHtml = album => `<article class="album-card"><button class="album-card__artbox-trigger" data-open-tracklist="1" data-album-key="${album.key}" data-album='${JSON.stringify({ name: album.name })}'><div style="aspect-ratio:1"></div></button><div class="album-card__title" style="font:14px/18px sans-serif">${album.name}</div></article>`;
  }, { albumsPerPage: ALBUMS_PER_PAGE, artistCount: ARTIST_COUNT });
}

// Loads the next page the way loadNextRootGalleryPage does: an artist split across the boundary replaces the last section.
function appendNextPage(page) {
  return page.evaluate(() => {
    const { loaded, pageGroups } = window.pagedGallery;
    const next = pageGroups(window.pagedGallery.nextPage++);
    const last = loaded.at(-1);
    if (last && next[0]?.artist === last.artist) {
      const merged = { artist: last.artist, albums: [...last.albums, ...next.shift().albums] };
      loaded.splice(-1, 1, merged, ...next);
      return window.galleryGrid.appendGroups([merged, ...next], [last]);
    }
    loaded.push(...next);
    return window.galleryGrid.appendGroups(next, []);
  });
}

async function frames(page, count = 4) {
  await page.evaluate(async (n) => {
    for (let i = 0; i < n; i += 1) await new Promise(resolve => requestAnimationFrame(resolve));
  }, count);
}

// The first card whose box reaches the viewport, and where the page draws it.
function readTopCard(page) {
  return page.evaluate(() => {
    const scroll = document.getElementById('albums-scroll');
    const top = scroll.getBoundingClientRect().top;
    const card = [...document.querySelectorAll('.album-card')]
      .find(element => element.getBoundingClientRect().bottom >= top + 1);
    return {
      key: card?.querySelector('[data-album-key]')?.getAttribute('data-album-key') ?? null,
      offset: card ? Math.round(card.getBoundingClientRect().top - top) : null,
      scrollTop: scroll.scrollTop,
    };
  });
}

// FTC-GALLERY-NAV-036 (run 49045729908): at scrollTop 61513, showing artist 0125, the gallery narrowed by one
// pixel (layout width 1061 to 1060, four columns, cards 254.75 to 254.5 px). The layout dropped every measured row
// height for that sub-pixel change, laid the rows above out again at the 420 px estimate, and the gallery showed
// artist 0085, 40 artists back, at 41986. A width change that keeps the columns keeps the top card where it is.
for (const settled of [true, false]) {
  test(`a one-pixel resize ${settled ? 'after' : 'during'} a deep wheel scroll keeps the top card in place`, async ({ page }) => {
    await mountPagedGallery(page);
    await page.evaluate(() => {
      const { pageGroups } = window.pagedGallery;
      window.pagedGallery.loaded = pageGroups(0);
      window.pagedGallery.nextPage = 1;
      window.galleryGrid.setGroups([], [], window.pagedGallery.loaded, { showArtistSectionHeaders: true }, {
        mode: 'cards', cardMinWidth: 240, renderAlbumHtml: window.renderAlbumHtml,
      });
    });
    await frames(page);
    // The grid's own scroll and wheel handlers mark a scroll unsettled; a listener added after them records that it
    // was seen. Polling for the unsettled state could miss it: under load it can be over in one 96 ms settle.
    await page.evaluate(() => {
      window.sawUnsettledScroll = false;
      const record = () => { if (!window.galleryGrid.isScrollSettled) window.sawUnsettledScroll = true; };
      for (const type of ['wheel', 'scroll']) document.getElementById('albums-scroll').addEventListener(type, record, { passive: true });
    });
    const scroll = page.locator('#albums-scroll');
    // Traverse with wheel steps, measuring every row on the way, loading pages near the loaded end.
    for (let step = 0; step < 60; step += 1) {
      const nearEnd = await page.evaluate(() => {
        const element = document.getElementById('albums-scroll');
        return element.scrollTop >= element.scrollHeight - element.clientHeight * 2.5;
      });
      if (nearEnd && await page.evaluate(() => window.pagedGallery.nextPage < window.pagedGallery.pageCount)) {
        expect(await appendNextPage(page)).toBe(true);
        await frames(page);
      }
      await scroll.hover();
      await page.evaluate(() => { window.sawUnsettledScroll = false; });
      await page.mouse.wheel(0, 566);
      await page.waitForFunction(() => window.sawUnsettledScroll);
      await page.waitForFunction(() => window.galleryGrid.isScrollSettled);
      await frames(page);
    }
    const geometry = () => page.evaluate(() => ({ columns: window.galleryGrid.columns, cardTrackWidth: window.galleryGrid.cardTrackWidth }));
    const before = await readTopCard(page);
    const geometryBefore = await geometry();
    expect(before.scrollTop).toBeGreaterThan(15000);

    if (!settled) {
      await page.mouse.wheel(0, 566);
      await page.waitForFunction(() => window.galleryGrid.isScrollSettled === false);
    }
    const width = await page.evaluate(() => document.getElementById('albums-scroll').clientWidth);
    await page.evaluate((next) => { document.getElementById('albums-scroll').style.width = `${next}px`; }, width - 1);
    if (!settled) await page.waitForFunction(() => window.galleryGrid.isScrollSettled);
    await frames(page, 6);
    const after = await readTopCard(page);
    const geometryAfter = await geometry();

    expect(geometryAfter.columns).toBe(geometryBefore.columns);
    expect(geometryAfter.cardTrackWidth).toBeLessThan(geometryBefore.cardTrackWidth);
    if (settled) {
      expect(after.key).toBe(before.key);
      expect(Math.abs(after.offset - before.offset)).toBeLessThanOrEqual(1);
    }
    // A one-pixel narrower gallery moves the scroll offset by at most its rows' sub-pixel change, plus the wheel.
    expect(after.scrollTop - before.scrollTop).toBeGreaterThan(settled ? -60 : 566 - 60);
    expect(after.scrollTop - before.scrollTop).toBeLessThan(settled ? 60 : 566 + 60);
  });
}
