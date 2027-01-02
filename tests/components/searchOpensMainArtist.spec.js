const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountPageRuntime } = require('./helpers/pageRuntime.js');

// Owner (2027-01-01): "Neal Morse" opened Custom Collections and Loose Tracks, because their answers came long before
// the albums'. Whatever answers first, an artist the library holds is where the search opens.
const CATEGORIES = ['main_library', 'new_arrivals', 'hoard'];
const tracks = [{ path: 'Loose/somber.mp3', title: 'Somber Days', artist: 'Neal Morse', duration_seconds: 180, custom_collection: 'Training' }];
const album = { key: 'neal morse::one', name: 'One', album_artist: 'Neal Morse', year: 2004, library_category: 'main_library', track_count: 1, tracks: [] };
const found = {
  ok: true, surface: { active: 'albums' }, query: 'neal morse', selected_artist: 'Neal Morse', album_count: 1, artist_count: 1,
  artists_sidebar: [{ artist: 'Neal Morse', artist_display: 'Neal Morse', count: 1 }], visible_library_categories: CATEGORIES,
  artist_groups: [{ artist: 'Neal Morse', albums: [album] }], primary_artist_groups: [{ artist: 'Neal Morse', albums: [album] }],
};

// The page may have been opened at the search's own address: its view names the search while its albums are on their way.
for (const opened of ['', 'neal morse', 'collections']) {
  test(`a search opens the library's artist although loose tracks and collections answer first, from ${{ '': 'Home', 'neal morse': 'its own address', collections: 'a collection' }[opened]}`, async ({ page }) => {
    const answers = [];
    await mountPageRuntime(page, async ({ path }) => {
      if (path === '/library/loose-tracks') return { ok: true, library_non_album_tracks: tracks, loose_tracks_revision: 'loose.1' };
      if (path === '/library/custom-collections') return { ok: true, custom_collections: [{ name: 'Training', count: 1 }], loose_tracks_count: 1 };
      if (path === '/view-data') { await new Promise((resolve) => answers.push(resolve)); return found; }
      return null;
    });
    // The side bar's list: its redraw is what chooses a collection for a search.
    await page.evaluate(() => document.body.insertAdjacentHTML('beforeend', '<aside id="artist-tree-expanded"><div id="sidebar-list"></div></aside>'));
    // The web app's start: Home, which holds no albums.
    await page.evaluate((query) => Object.assign(state.view, { surface: { active: 'home' }, query, selected_artist: '', album_count: 0, artist_groups: [], artists_sidebar: [] }), opened === 'collections' ? '' : opened);
    if (opened === 'collections') {
      await page.evaluate(async () => { await setLibraryNavigationMode('custom-collections'); openLooseTracksPage({ collectionName: 'Training' }); });
      await page.clock.runFor(1500);
    }
    const loose = page.locator('#non-album-modal');
    for (let at = 0; at < 2; at += 1) {
      await page.evaluate(() => commitGallerySearchQuery('neal morse'));
      await page.clock.runFor(1500);
      await page.evaluate(() => pollStatus());
      await expect(loose).toBeHidden();
    }
    // A cover that changed meanwhile makes the page drop this answer and ask once more.
    await page.evaluate(() => { state.ui.albumCoverMutationRevision = Number(state.ui.albumCoverMutationRevision || 0) + 1; });
    const asked = answers.length;
    answers.forEach((answer) => answer());
    await expect.poll(() => answers.length).toBeGreaterThan(asked);
    await page.clock.runFor(1500);
    await expect(loose).toBeHidden();
    answers.forEach((answer) => answer());
    await expect.poll(() => page.evaluate(() => state.view.selected_artist)).toBe('Neal Morse');
    await expect(loose).toBeHidden();
    expect(await page.evaluate(() => state.ui.libraryNavigationMode || 'artists')).toBe('artists');
  });
}

// Owner (2027-01-02): "i searched and Custom Collection opened instead of artist". Sandbox 5 was so busy that the
// albums took 46 seconds and the health check 5: the page gave the albums up as unreachable and asked again once
// the server answered. The collections and loose tracks answered meanwhile, and the empty view of the given-up
// request was read as "no artist matches", which opens the best collection or Loose Tracks.
test('a search the server is too busy to answer opens no collection and no loose tracks; its artist opens once the answer comes', async ({ page }) => {
  let busy = true;
  const asked = [];
  const held = { others: [], albums: [] };
  await mountPageRuntime(page, async ({ path }) => {
    asked.push(path);
    if (busy && (path === '/view-data' || path === '/health')) await new Promise(() => {});
    if (path === '/library/loose-tracks' || path === '/library/custom-collections') await new Promise((resolve) => held.others.push(resolve));
    if (path === '/library/loose-tracks') return { ok: true, library_non_album_tracks: tracks, loose_tracks_revision: 'loose.1' };
    if (path === '/library/custom-collections') return { ok: true, custom_collections: [{ name: 'Training', count: 1 }], loose_tracks_count: 1 };
    if (path === '/view-data') { await new Promise((resolve) => held.albums.push(resolve)); return found; }
    return null;
  });
  await page.evaluate(() => Object.assign(state.view, { surface: { active: 'home' }, query: '', selected_artist: '', album_count: 0, artist_groups: [], artists_sidebar: [] }));
  // The side bar's list: its redraw is what chooses a collection for a search.
  await page.evaluate(() => document.body.insertAdjacentHTML('beforeend', '<aside id="artist-tree-expanded"><div id="sidebar-list"></div></aside>'));
  await page.evaluate(() => { commitGallerySearchQuery('neal morse'); });
  await page.clock.runFor(1500);
  expect(asked).toContain('/view-data');
  // The albums get ten seconds, the last two of them a health check.
  await page.clock.runFor(10500);
  await expect(page.locator('body[data-gallery-view-unreachable]')).toHaveCount(1);
  // The collections and the loose tracks answer while the page says the server cannot be reached.
  held.others.forEach((answer) => answer());
  await page.clock.runFor(1500);
  await page.evaluate(() => pollStatus());
  await page.clock.runFor(1500);
  const loose = page.locator('#non-album-modal');
  await expect(loose).toBeHidden();
  expect(await page.evaluate(() => state.ui.libraryNavigationMode || 'artists')).toBe('artists');
  // The server answers again: the page asks for the albums once more.
  busy = false;
  await page.clock.runFor(30000);
  await expect.poll(() => held.albums.length).toBeGreaterThan(0);
  await page.evaluate(() => pollStatus());
  await page.clock.runFor(1500);
  await expect(loose).toBeHidden();
  held.albums.forEach((answer) => answer());
  await expect.poll(() => page.evaluate(() => state.view.selected_artist)).toBe('Neal Morse');
  await page.clock.runFor(1500);
  await expect(loose).toBeHidden();
  expect(await page.evaluate(() => state.ui.libraryNavigationMode || 'artists')).toBe('artists');
});
