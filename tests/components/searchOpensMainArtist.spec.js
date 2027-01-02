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
      if (path === '/library/custom-collections') return { ok: true, collections: [{ name: 'Training', count: 1 }], track_count: 1 };
      if (path === '/view-data') { await new Promise((resolve) => answers.push(resolve)); return found; }
      return null;
    });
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
