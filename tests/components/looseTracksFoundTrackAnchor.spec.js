const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountLooseTracksShell } = require('./helpers/looseTracksShell.js');

// LOOSE-SEARCH-CLEAR-01: clearing a search on Loose Tracks shows the whole list scrolled to the track the search
// found. Rows not drawn yet take an estimated height (61 px for a two-line row that is 45 px once drawn). The
// rows near the top of the list are drawn only after the scroll to the found track, the list above it gets
// shorter (5,160 to 4,327 px in the hosted sample) and the track ended above the list's top edge, in 7 of 10
// runs at this size. One run of the steps can pass by luck, so the first test repeats them.
const TRACKS = Array.from({ length: 90 }, (_, index) => ({
  path: `loose-${index}.flac`, filename: `loose-${index}.flac`, title: `Loose ${index}`, artist: 'Artist', duration: '3:00',
}));
const FOUND = TRACKS[70];
const REPEATS = 8;

test.use({ viewport: { width: 1280, height: 800 } });

async function mount(page) {
  const errors = await mountLooseTracksShell(page, TRACKS);
  await page.evaluate((tracks) => {
    // A search's answer, as the page receives it: the matching tracks become the library-wide list.
    window.showLooseTracks = (query) => {
      const shown = query ? tracks.filter(track => track.title === query) : tracks;
      state.view = { ...state.view, query, library_non_album_tracks: shown };
      state.view.library_non_album_tracks_hydrated_scope = getLibraryNonAlbumScopeKey(state.view);
      libraryNonAlbumHydrationCache = { tracks: shown, listKey: getLibraryLooseTracksListKey() };
      openNonAlbumModal({ libraryWide: true, syncNavigation: false });
    };
  }, TRACKS);
  return errors;
}

// The list's scroll position and height and the found row's box, once they have held for twelve frames in a row.
async function settledLayout(page) {
  return page.evaluate(async (foundPath) => {
    const read = () => {
      const row = document.querySelector(`[data-track-row-path="${foundPath}"]`);
      const list = document.querySelector('#non-album-modal .non-album-modal-table-wrap');
      const [box, view] = [row.getBoundingClientRect(), list.getBoundingClientRect()];
      const at = (y) => row.contains(document.elementFromPoint(box.left + 1, y));
      return {
        scrollTop: list.scrollTop, scrollHeight: list.scrollHeight, listTop: view.top, listBottom: view.bottom,
        rowTop: box.top, rowBottom: box.bottom, topEdgeShows: at(box.top + 1), bottomEdgeShows: at(box.bottom - 1),
      };
    };
    let last = '';
    let same = 0;
    for (let frame = 0; frame < 600 && same < 12; frame += 1) {
      await new Promise(resolve => requestAnimationFrame(resolve));
      const now = JSON.stringify(read());
      same = now === last ? same + 1 : 0;
      last = now;
    }
    if (same < 12) throw new Error(`the list never settled: ${last}`);
    return read();
  }, FOUND.path);
}

async function searchThenClear(page) {
  const rows = page.locator('#non-album-modal [data-track-row-path]');
  await page.evaluate(title => showLooseTracks(title), FOUND.title);
  await expect(rows).toHaveCount(1);
  await settledLayout(page);
  await page.evaluate(() => showLooseTracks(''));
  await expect(rows).toHaveCount(TRACKS.length);
  return settledLayout(page);
}

test('a cleared search leaves the found loose track whole inside the list, every time', async ({ page }) => {
  const errors = await mount(page);
  const found = page.locator(`#non-album-modal [data-track-row-path="${FOUND.path}"]`);
  for (let repeat = 1; repeat <= REPEATS; repeat += 1) {
    const seen = await searchThenClear(page);
    const where = `repeat ${repeat}: ${JSON.stringify(seen)}`;
    await expect(page.locator('#non-album-modal-header'), where).toContainText('Loose Tracks');
    await expect(found.locator('.album-track-table__title'), where).toContainText(FOUND.title);
    await expect(found, where).toBeInViewport({ ratio: 1 });
    expect(seen.rowTop, `the row starts at or below the list's top edge, ${where}`).toBeGreaterThanOrEqual(seen.listTop);
    expect(seen.rowBottom, `the row ends at or above the list's bottom edge, ${where}`).toBeLessThanOrEqual(seen.listBottom);
    expect(seen.topEdgeShows, `nothing covers the row's top edge, ${where}`).toBe(true);
    expect(seen.bottomEdgeShows, `nothing covers the row's bottom edge, ${where}`).toBe(true);
  }
  expect(errors).toEqual([]);
});

// The late layout, forced: the browser does not move the list itself when content above the found track changes
// height (overflow-anchor: none, which is how an engine without scroll anchoring behaves), and every row is drawn
// at its real height once the found track has been revealed and flashes. At least forty of the seventy rows above
// it still have their estimated height then, 16 px more each: far more than the half list between the track and
// the list's top edge.
test('rows above the found track drawn after its reveal leave it whole inside the list', async ({ page }) => {
  const errors = await mount(page);
  await page.addStyleTag({ content: '#non-album-modal .non-album-modal-table-wrap { overflow-anchor: none; }' });
  const rows = page.locator('#non-album-modal [data-track-row-path]');
  const found = page.locator(`#non-album-modal [data-track-row-path="${FOUND.path}"]`);
  await page.evaluate(title => showLooseTracks(title), FOUND.title);
  await expect(rows).toHaveCount(1);
  await settledLayout(page);
  await page.evaluate(() => showLooseTracks(''));
  await expect(rows).toHaveCount(TRACKS.length);
  await expect(found).toHaveClass(/album-track-table__row--found/);
  await page.addStyleTag({ content: '[data-track-row-path] { content-visibility: visible !important; }' });
  const seen = await settledLayout(page);
  const where = JSON.stringify(seen);

  await expect(page.locator('#non-album-modal-header'), where).toContainText('Loose Tracks');
  await expect(found.locator('.album-track-table__title'), where).toContainText(FOUND.title);
  await expect(found, where).toBeInViewport({ ratio: 1 });
  expect(seen.rowTop, `the row starts at or below the list's top edge, ${where}`).toBeGreaterThanOrEqual(seen.listTop);
  expect(seen.rowBottom, `the row ends at or above the list's bottom edge, ${where}`).toBeLessThanOrEqual(seen.listBottom);
  expect(seen.topEdgeShows, `nothing covers the row's top edge, ${where}`).toBe(true);
  expect(seen.bottomEdgeShows, `nothing covers the row's bottom edge, ${where}`).toBe(true);
  expect(errors).toEqual([]);
});

test('the user scrolling away from the found track is not brought back when the list is laid out later', async ({ page }) => {
  const errors = await mount(page);
  const found = page.locator(`#non-album-modal [data-track-row-path="${FOUND.path}"]`);
  const list = page.locator('#non-album-modal .non-album-modal-table-wrap');
  await searchThenClear(page);
  await expect(found).toBeInViewport({ ratio: 1 });

  await list.hover();
  await page.mouse.wheel(0, -100000);
  await expect.poll(() => list.evaluate(node => node.scrollTop)).toBe(0);
  // Every row drawn at once changes the list's height while the found track still flashes.
  await page.addStyleTag({ content: '[data-track-row-path] { content-visibility: visible !important; }' });
  const seen = await settledLayout(page);

  expect(seen.scrollTop, JSON.stringify(seen)).toBe(0);
  await expect(page.locator(`#non-album-modal [data-track-row-path="${TRACKS[0].path}"]`)).toBeInViewport();
  await expect(found).not.toBeInViewport();
  expect(errors).toEqual([]);
});
