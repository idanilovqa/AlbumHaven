const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountPageRuntime } = require('./helpers/pageRuntime.js');

// A search that found nothing (or only a loose track) went back to "Searching" at a later status poll and stayed
// there. The page's own search read, status poll and loader run here; the server is a stand-in.
async function openSearch(page, { tracks = [] } = {}) {
  const server = { revision: 'loose.1', preparing: false, looseReads: 0 };
  const errors = await mountPageRuntime(page, ({ path }) => {
    if (path === '/status') return { ok: true, scan_in_progress: false, loose_tracks_revision: server.revision };
    if (path !== '/library/loose-tracks') return null;
    server.looseReads += 1;
    return { ok: true, library_non_album_tracks: server.preparing ? [] : tracks, loose_tracks_revision: server.revision,
      ...(server.preparing ? { non_album_tracks_deferred: true } : {}) };
  });
  // The gallery's answer to the search: no album. The first status poll has not run yet.
  await page.evaluate(() => {
    Object.assign(state.view, { surface_request: 'albums', query: 'Needle', selected_artist: '', album_count: 0, artist_groups: [] });
    state.ui.looseOnlySearchSubmittedQuery = 'Needle';
    renderLibraryLoader(state.status);
  });
  await expect(page.getByRole('heading', { name: 'Searching', exact: true })).toBeVisible();
  await page.evaluate(() => hydrateDeferredNonAlbumTracks({ libraryWide: true }));
  return { server, errors };
}

const poll = (page) => page.evaluate(() => pollStatus());

test('a search that found nothing keeps saying Nothing found across status polls', async ({ page }) => {
  const { server, errors } = await openSearch(page);
  const nothingFound = page.getByRole('heading', { name: 'Nothing found', exact: true });
  const searching = page.getByRole('heading', { name: 'Searching', exact: true });
  await expect(nothingFound).toBeVisible();

  // The first poll names the revision that answer was for; the next one names a newer list.
  for (const revision of ['loose.1', 'loose.1', 'loose.2', 'loose.2']) {
    server.revision = revision;
    await poll(page);
    await expect(nothingFound).toBeVisible();
    await expect(searching).toHaveCount(0);
  }
  expect(server.looseReads, 'one read for the search and one for the newer list').toBe(2);

  // The server prepares the list again: the wait is bounded, however many polls arrive during it.
  Object.assign(server, { revision: 'loose.3', preparing: true });
  await poll(page);
  await expect(searching).toBeVisible();
  for (let wait = 0; wait < 8; wait += 1) {
    const reads = server.looseReads;
    await page.clock.runFor(2000);
    await expect.poll(() => server.looseReads).toBeGreaterThan(reads);
    await poll(page);
  }
  await expect(nothingFound).toBeVisible();
  await expect(searching).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('a search whose only match is a loose track keeps showing it across status polls', async ({ page }) => {
  const { server, errors } = await openSearch(page, {
    tracks: [{ path: 'Loose/needle.flac', title: 'Needle song', artist: 'Loose Artist', duration_seconds: 180 }],
  });
  const row = page.locator('#non-album-modal').getByRole('cell').filter({ hasText: 'Needle song' });
  await expect(row).toBeVisible();
  for (const revision of ['loose.1', 'loose.2', 'loose.2']) {
    server.revision = revision;
    await poll(page);
    await expect(row).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Searching', exact: true })).toHaveCount(0);
  }
  expect(errors).toEqual([]);
});
